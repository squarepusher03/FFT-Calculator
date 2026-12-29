"""The app's settings file: the CDF folder, the download source and the settings the app saves when it closes.

One JSON file, fftcalculator_config.json beside this module; the FFTCALCULATOR_CONFIG environment variable points
somewhere else (the tests do, so they never read or write the real one). Anything the file leaves out takes the
default below, so an older file keeps working as settings are added. Reading never raises: a missing or
unreadable file gives the defaults (an unreadable one with a printed warning). Saving writes a temporary file and
moves it into place, so a crash mid-save never leaves half a file. Each process reads the file once and keeps it in
memory; save() keeps that copy current, so a hand edit made while the app runs takes effect at the next start.

  data_root  the folder the app keeps its working files in (FFT scratch, manifests, sidecars, the validation
             registry), written the Windows way ('D:/Lab/FFTCalculator'); data_paths builds its folders from it.
             The installer writes it.
  cdf_dir    the folder CDFs are downloaded to and read from, written the Windows way ('D:/Lab/FFTCalculator/pydata').
             WSL reads the same folder as /mnt/d/Lab/FFTCalculator/pydata: native_path() makes the swap.
             No drive is assumed: left out, they follow each other (data_root is the folder above cdf_dir, cdf_dir
             is data_root/pydata), and with neither, data_root is data/ beside the settings file (an installed
             app's main folder).
  download   source: 'cdaweb' (NASA SPDF's CDAWeb, the default) or 'sdc' (the LASP SDC, through sdc.py);
             concurrent: how many files CDAWeb downloads at once.
  archive    the preprocessed archive: enabled (default off), delete_cdfs, verify_each_request, verify_on_launch
             (the endless background scan). preproc_archive reads them; the window's Settings tab edits them.
  post_verify  post-process verification (post_verify.py): enabled, and max_staged_gb, how far ahead its own
             downloads may run.
  log        the log (app_log.py, one file a day): enabled (default off) and folder ('' = logs beside this file, the
             install's own logs folder); the window's Settings tab edits them.
  event_ui   the event window's settings as they were when it last closed (event_window saves them).

Only stdlib here: data_paths imports this, and every FFT worker process imports data_paths.
"""
import copy
import json
import os
import re

VERSION = 1

DEFAULTS = {
	'version': VERSION,
	'data_root': '',                 # '' = not set: see data_root()
	'cdf_dir': '',                   # '' = not set: see cdf_dir()
	'download': {'source': 'cdaweb', 'concurrent': 8},
	# The preprocessed archive (preproc_archive), off unless turned on. verify_each_request checks a request's rows
	# from the drive before use; verify_on_launch scans the whole archive in the background without end, yielding to
	# requests.
	'archive': {'enabled': False, 'delete_cdfs': True, 'verify_each_request': False, 'verify_on_launch': True},
	# Post-process verification (post_verify.py): every request's CSVs checked, every row, by an independent process
	# with its own downloads; max_staged_gb: how far ahead its downloads may run.
	'post_verify': {'enabled': True, 'max_staged_gb': 20},
	# Where Run writes each request's folder (event_window); folder '' is FFTCalculator in the user's Documents folder,
	# made at the first Run.
	'output': {'folder': ''},
	# The log file (app_log): off unless turned on; folder '' is logs beside this settings file.
	'log': {'enabled': False, 'folder': ''},
	'event_ui': {},
}

SOURCES = ('cdaweb', 'sdc')

_DRIVE = re.compile(r'^([A-Za-z]):[\\/](.*)$')        # 'E:/x' or 'E:\x'
_WSL = re.compile(r'^/mnt/([a-z])(?:/(.*))?$')         # '/mnt/e/x'


def path():
	"""Where the settings file is."""
	return os.environ.get('FFTCALCULATOR_CONFIG') or os.path.join(os.path.dirname(os.path.abspath(__file__)),
	                                                           'fftcalculator_config.json')


def _merge(base, over):
	"""A deep copy of `base` with `over` laid over it; nested dicts are merged key by key."""
	merged = copy.deepcopy(base)
	for key, value in over.items():
		if isinstance(value, dict) and isinstance(merged.get(key), dict):
			merged[key] = _merge(merged[key], value)
		else:
			merged[key] = value
	return merged


_loaded = {}       # settings file path -> its settings, read once per process


def load():
	"""The settings: the file over the defaults. Never raises. The file is read once per process and kept in memory;
	save() keeps that copy current, and each caller gets a copy of its own to change."""
	settings_path = path()
	if settings_path not in _loaded:
		_loaded[settings_path] = _read(settings_path)
	return copy.deepcopy(_loaded[settings_path])


def _read(p):
	"""The settings file at `p` over the defaults; the defaults alone if it is missing or unreadable."""
	try:
		with open(p, encoding='utf-8') as fh:
			saved = json.load(fh)
		if not isinstance(saved, dict):
			raise ValueError('not a JSON object')
	except FileNotFoundError:
		return copy.deepcopy(DEFAULTS)
	except (OSError, ValueError) as exc:
		print(f'Settings file {p} could not be read ({exc}); using the defaults.')
		return copy.deepcopy(DEFAULTS)
	return _merge(DEFAULTS, saved)


def save(cfg):
	"""Write the settings: a temporary file, then a move into place."""
	settings_path = path()
	tmp_path = settings_path + '.tmp'
	with open(tmp_path, 'w', encoding='utf-8') as fh:
		json.dump(cfg, fh, indent=1, sort_keys=True)
		fh.write('\n')
	os.replace(tmp_path, settings_path)
	_loaded[settings_path] = _merge(DEFAULTS, cfg)


def update(section, values):
	"""Merge `values` into one section of the file and save it. Returns the new settings."""
	cfg = load()
	current = cfg.get(section)
	cfg[section] = _merge(current, values) if isinstance(current, dict) and isinstance(values, dict) else values
	save(cfg)
	return cfg


def forget(section, keys):
	"""Remove `keys` from one section of the file, saving it only when one of them was there. Returns the settings."""
	cfg = load()
	values = cfg.get(section)
	if isinstance(values, dict) and any(key in values for key in keys):
		for key in keys:
			values.pop(key, None)
		save(cfg)
	return cfg


def native_path(p, nt=None):
	"""The same folder as this platform names it: 'E:/x' <-> '/mnt/e/x'. Other paths come back as they are."""
	nt = (os.name == 'nt') if nt is None else nt
	if nt:
		path_match = _WSL.match(p.replace('\\', '/'))
		return f'{path_match.group(1).upper()}:/{path_match.group(2) or ""}' if path_match else p
	path_match = _DRIVE.match(p)
	# chr(92) is a backslash (an f-string expression may not contain one).
	return (f'/mnt/{path_match.group(1).lower()}/{path_match.group(2).replace(chr(92), "/")}'.rstrip('/')
	        if path_match else p)


def data_root(cfg=None):
	"""The app's working-files folder, as this platform names it. Not set: the folder above cdf_dir if that is set,
	else data/ beside the settings file. No drive is assumed."""
	cfg = cfg or load()
	if cfg.get('data_root'):
		return native_path(cfg['data_root'])
	if cfg.get('cdf_dir'):
		return native_path(str(cfg['cdf_dir']).replace('\\', '/').rstrip('/').rsplit('/', 1)[0])
	return os.path.join(os.path.dirname(os.path.abspath(path())), 'data').replace('\\', '/')


def cdf_dir(cfg=None):
	"""The CDF download folder, as this platform names it. Not set: data_root's pydata."""
	cfg = cfg or load()
	if cfg.get('cdf_dir'):
		return native_path(cfg['cdf_dir'])
	return data_root(cfg).rstrip('/') + '/pydata'


def download_source(cfg=None):
	"""'cdaweb' or 'sdc'; raises ValueError for anything else in the file."""
	source = str((cfg or load())['download'].get('source', 'cdaweb')).lower()
	if source not in SOURCES:
		raise ValueError(f'download source {source!r} in {path()} is not one of {SOURCES}')
	return source


def download_concurrent(cfg=None):
	"""How many CDAWeb downloads run at once (at least 1)."""
	return max(1, int((cfg or load())['download'].get('concurrent', 8)))


def require_drive(folder):
	"""Raise unless the drive `folder` is on is there. On WSL an unmounted /mnt/<x> is a plain folder inside
	WSL's own disk image (on C:), so creating CDF folders under it would fill C: instead of failing."""
	path_match = _WSL.match(folder.replace('\\', '/'))
	if os.name != 'nt' and path_match:
		mount = f'/mnt/{path_match.group(1)}'
		if not os.path.ismount(mount):
			raise OSError(f'{mount} is not mounted; the CDF folder {folder} would land inside WSL (on C:)')
	path_match = _DRIVE.match(folder)
	if os.name == 'nt' and path_match and not os.path.exists(f'{path_match.group(1)}:/'):
		raise OSError(f'Drive {path_match.group(1)}: is not there; the CDF folder is {folder}')
