"""make check-all: every way an install, upgrade or uninstall can go, each measured on disk, in the registry and among
the running processes (installer/checks/matrix.py). make check is the quick end-to-end proof; this is the long one.

  python matrix.py [--only NAME[,NAME...]] [--visible]

Silent scenarios show nothing on screen: /VERYSILENT, no desktop icon, the app started offscreen. The --visible ones
(wizard, interactive uninstall, a running window) put windows on the desktop: run them only when nobody is using the PC.
Every scenario starts with nothing installed and ends with nothing installed; a test install it made is removed even
when a step fails. TEMP and TMP point into the run folder, on the drive the test installs go to (beside the build;
make.py), as Windows' temp folder for Setup and its uninstaller; the installed app uses its own (installer/README.md).
Report: <build>/tests/matrix_<time>/report.json.
"""
import argparse
import ctypes
import datetime
import glob
import hashlib
import json
import os
import re
import shutil
import threading
import stat
import string
import subprocess
import sys
import time
import traceback
import winreg
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import make  # noqa: E402
from checks import lifecycle as L  # noqa: E402
from checks import test_lock  # noqa: E402

SILENT = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/MERGETASKS=!desktopicon']
STAGE = os.path.normpath(os.path.join(make.BUILD_ROOT, 'stage'))
REAL_TEMP = os.environ.get('TEMP', '')
VC_REDIST = re.compile(r'^(msvcp|vcruntime|concrt|vcomp|vccorlib|msvcr)\d', re.I)   # not msvcp_win.dll: that is Windows'
EXTRAS = {'unins000.exe', 'unins000.dat', 'fftcalculator_config.json', 'README.md'}


# --------------------------------------------------------------------------------------------------- helpers

class Matrix(L.Check):
	def __init__(self, out):
		super().__init__(out)
		self.scenario = ''

	def step(self, name, ok, **detail):
		return super().step(f'{self.scenario}: {name}', ok, **detail)

	def note(self, text, **detail):
		super().note(f'{self.scenario}: {text}', **detail)

	def finding(self, text, **detail):
		"""A behaviour that is not a crash but is wrong or worth deciding on; recorded with the steps."""
		self.notes.append({'finding': f'{self.scenario}: {text}', **detail})
		print(f'  [FINDING] {self.scenario}: {text}', flush=True)


FLAT_LAYOUT_BEFORE = (2026, 11, 30)     # Setups older than this put python\\, app\\, setup\\ in the folder itself


def setup_key(p):
	return tuple(int(x) for x in make.setup_version(p).split('.'))


def setups():
	"""(the newest Setup of the earlier, flat layout, which the upgrade scenario starts from; the newest Setup), in the
	build's output folder. Not simply the one before the newest: s_upgrade moves the flat layout's settings file."""
	found = sorted(glob.glob(os.path.join(make.BUILD_ROOT, 'output', 'FFTCalculator-Setup-*.exe')), key=setup_key)
	flat = [p for p in found if setup_key(p) < FLAT_LAYOUT_BEFORE]
	return (flat[-1] if flat else None), found[-1]


SAFE_ROOT = None        # the run folder: no test may install anywhere else (main sets it)


def run_setup(exe, *args, log=None, env=None, cwd=None, silent=True, timeout=300):
	# Without /DIR, Setup takes the registered install's folder, or else its default under %LOCALAPPDATA% on C:.
	# A test only ever omits /DIR on purpose, over a test install of this run.
	if not any(str(a).upper().startswith('/DIR=') for a in args):
		info = make.installed()
		if not info or not SAFE_ROOT or not os.path.normcase(info['location']).startswith(os.path.normcase(SAFE_ROOT)):
			raise RuntimeError(f'refusing to run Setup without /DIR: it would install into {info and info["location"] or "the default folder on C:"}')
	cmd = [exe, *(SILENT if silent else []), *args] + ([f'/LOG={log}'] if log else [])
	p = subprocess.Popen(cmd, env=env, cwd=cwd)
	try:
		rc = p.wait(timeout)
	except subprocess.TimeoutExpired:
		subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)], capture_output=True)   # Setup and all it started
		rc = 'timeout'
	if ENV_START is not None:                              # what this Setup run did to the global environment
		changed = env_changes(ENV_START, environment())
		if changed:
			ENV_SEEN.append({'setup': ' '.join(str(a) for a in cmd)[:400], 'rc': rc, 'changed': changed})
	return rc


def refusal_reason(log):
	"""The text of the message box a silent Setup suppressed (Inno logs it on the line after 'suppressed message box')."""
	if not os.path.exists(log):
		return ''
	with open(log, encoding='utf-8', errors='replace') as fh:
		lines = fh.read().splitlines()
	return ' '.join(lines[i + 1].strip() for i, x in enumerate(lines[:-1]) if 'suppressed message box' in x)


def log_problems(log):
	"""Lines of an Inno log that report a problem (file names are not counted), and whether it says it succeeded."""
	if not log or not os.path.exists(log):
		return ['(no log)'], False
	with open(log, encoding='utf-8-sig', errors='replace') as fh:
		lines = fh.read().splitlines()
	words = ('error', 'failed', 'exception', 'abort', 'cannot', 'could not', 'access is denied', 'rolling back',
	         'message box')
	bad = [ln for ln in lines if any(w in re.split(r'[A-Za-z]:\\', ln, 1)[0].lower() for w in words)]
	return bad[:20], any('Installation process succeeded' in ln for ln in lines)


def tree(root, hashes=False):
	out = {}
	for d, _s, names in os.walk(root):
		for n in names:
			p = os.path.join(d, n)
			rel = os.path.relpath(p, root)
			if hashes:
				h = hashlib.sha256()
				with open(p, 'rb') as fh:
					for b in iter(lambda: fh.read(1 << 20), b''):
						h.update(b)
				out[rel] = h.hexdigest()
			else:
				out[rel] = os.path.getsize(p)
	return out


def compare_with_stage(app, hashes):
	"""(missing from the install, differing, extra in the install) against the build's stage."""
	a, b = tree(STAGE, hashes), tree(app, hashes)
	# tmp\ and cache\ are what the running app writes (its temporary files, library caches), like the settings file;
	# data\ is the database when it is kept in the main folder (the default).
	b = {k: v for k, v in b.items() if k.split(os.sep)[0].lower() not in ('tmp', 'cache', 'data')}
	missing = sorted(set(a) - set(b))
	differ = sorted(k for k in set(a) & set(b) if a[k] != b[k])
	extra = sorted(set(b) - set(a))
	return missing, differ, extra


def readme_facts(app):
	"""(ok, facts) for the README Setup copies when its box is ticked: <app>\\README.md is byte for byte the build's copy
	(stage\\README.md, which the build copies from the repo) and holds every section heading of the repo's README."""
	def read(p):
		try:
			with open(p, 'rb') as fh:
				return fh.read()
		except OSError:
			return None

	def sections(b):
		return [x.strip() for x in b.decode('utf-8', 'replace').splitlines() if x.startswith('#')] if b else []
	got, built, repo = (read(p) for p in (os.path.join(app, 'README.md'), os.path.join(STAGE, 'README.md'),
	                                      os.path.join(make.REPO, 'README.md')))
	lost = [s for s in sections(repo) if s not in sections(got)]
	facts = {'bytes': got and len(got), 'same_as_build': got is not None and got == built,
	         'same_as_repo_now': got is not None and got == repo, 'sections': sections(got), 'sections_missing': lost}
	return bool(got) and got == built and repo is not None and not lost, facts


def entry_values():
	try:
		with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf'{make.UNINSTALL_KEY}\{make.app_id()}_is1') as k:
			out, i = {}, 0
			while True:
				try:
					n, v, _t = winreg.EnumValue(k, i)
				except OSError:
					return out
				out[n] = v
				i += 1
	except OSError:
		return None


def data_root_value():
	try:
		with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\FFTCalculator') as k:
			return winreg.QueryValueEx(k, 'DataRoot')[0]
	except OSError:
		return None


def read_settings(app):
	with open(L.settings_of(app), encoding='utf-8') as fh:
		return json.load(fh)


def write_settings(app, cfg):
	with open(L.settings_of(app), 'w', encoding='utf-8') as fh:
		json.dump(cfg, fh, indent=1)


def fwd(p):
	return p.replace('\\', '/')


def lnk_raw(path):
	"""What a .lnk file stores, read from its bytes: the Unicode target in the EnvironmentVariableDataBlock (present
	when the shell will expand %VARIABLES% in the target), or None."""
	if not os.path.exists(path):
		return None
	data = open(path, 'rb').read()
	sig = (0xA0000001).to_bytes(4, 'little')
	i = data.find(sig)
	if i < 4:
		return {'env_block': None}
	block = data[i - 4:i - 4 + 0x314]
	uni = block[8 + 260:8 + 260 + 520].decode('utf-16-le', 'replace').split('\0')[0]
	return {'env_block': uni}


def gone_facts(app, data=None, data_before=None):
	"""What an uninstall must leave, measured: (a) no file under the program folder, (b) no shortcut, (c) neither
	registry key, (d) no process from the folder, (e) the data folder unchanged."""
	lnk = L.shortcuts() or {}
	facts = {
		'folder_gone': not os.path.exists(app),
		'left_in_folder': sorted(os.listdir(app))[:20] if os.path.isdir(app) else [],
		'shortcuts_gone': not lnk.get('start') and not lnk.get('desktop'),
		'entry_gone': make.installed() is None,
		'hkcu_gone': not L.hkcu_exists(r'Software\FFTCalculator'),
		'no_process': not L.processes_under(app),
	}
	if data is not None:
		facts['data_unchanged'] = L.snapshot(data) == data_before
	return facts


def launch_probe(m, app, name, env=None, seconds=4.0):
	"""The installed launcher started offscreen through launch_probe.pyw; returns its record (or {})."""
	work = os.path.join(m.out, 'probes', name)
	os.makedirs(work, exist_ok=True)
	probe = os.path.join(work, 'launch_probe.pyw')
	shutil.copy2(os.path.join(HERE, 'launch_probe.pyw'), probe)
	result = os.path.join(work, 'result.json')
	# A PC user's own site-packages (what 'pip install --user' fills), planted in a fake profile: a module and a .pth
	# file that leaves a marker if Python runs it. The installed app must see neither.
	fake = os.path.join(work, 'fake_profile')
	user_site = os.path.join(fake, 'Python', 'Python312', 'site-packages')
	os.makedirs(user_site, exist_ok=True)
	with open(os.path.join(user_site, 'planted_user_module.py'), 'w') as fh:
		fh.write('PLANTED = True\n')
	with open(os.path.join(user_site, 'zz_planted.pth'), 'w') as fh:
		fh.write(f'import pathlib; pathlib.Path({os.path.join(fake, "pth_ran.txt")!r}).write_text("ran")\n')
	# The user's profile is a fake one too, so whatever the app (or a library it imports) writes there shows; on this PC
	# the real one already holds .matplotlib, .spacepy and .astropy from the venv, which would hide a new write.
	home = os.path.join(work, 'fake_home')
	os.makedirs(home, exist_ok=True)
	run_env = dict(env or os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=fake, USERPROFILE=home,
	               HOMEDRIVE=os.path.splitdrive(home)[0], HOMEPATH=os.path.splitdrive(home)[1])
	t = time.monotonic()
	try:
		rc = subprocess.run([L.prog(app, 'python', 'pythonw.exe'), '-I', probe, app, result, str(seconds)],  # as the shortcut
		                    cwd=L.prog(app, 'app'), env=run_env, timeout=180).returncode
	except subprocess.TimeoutExpired:
		rc = 'timeout'
		for line in L.processes_under(app):
			subprocess.run(['taskkill', '/F', '/PID', line.split()[0]], capture_output=True)
	rec = {}
	if os.path.exists(result):
		with open(result, encoding='utf-8') as fh:
			rec = json.load(fh)
	rec['rc'], rec['seconds'] = rc, round(time.monotonic() - t, 1)
	rec['user_site_pth_ran'] = os.path.exists(os.path.join(fake, 'pth_ran.txt'))
	rec['home_after'] = sorted(os.path.relpath(os.path.join(d, n), home) for d, ds, ns in os.walk(home) for n in ds + ns)
	return rec


def judge_probe(m, app, rec, label):
	"""Steps from a launch-probe record: the window, exit 0, modules and DLLs from the install (or Windows)."""
	appn = os.path.normcase(os.path.normpath(app))
	windir = os.path.normcase(os.environ.get('SystemRoot') or os.environ.get('windir', ''))
	m.step(f'{label}: window "{L.WINDOW_TITLE}" up, exit 0', rec.get('titles') == [L.WINDOW_TITLE] and rec.get('rc') == 0,
	       titles=rec.get('titles'), rc=rec.get('rc'), error=rec.get('probe_error'), seconds=rec.get('seconds'))
	mods = [p for p in rec.get('modules', []) if not os.path.normcase(p).startswith(appn)
	        and not os.path.basename(p).startswith('launch_probe')]
	m.step(f'{label}: every imported module from the install', bool(rec.get('modules')) and not mods,
	       modules=len(rec.get('modules', [])), outside=mods[:10])
	dlls = rec.get('dlls', [])
	vc = [d for d in dlls if VC_REDIST.match(os.path.basename(d)) and not os.path.normcase(d).startswith(appn)]
	foreign = [d for d in dlls if not os.path.normcase(d).startswith((appn, windir))]
	pythons = [d for d in foreign if any(s in d.lower() for s in ('python', '.venv', 'conda', 'qt5', 'qt6'))]
	m.step(f'{label}: DLLs from the install or Windows; VC runtime from the install', bool(dlls) and not vc and not pythons,
	       dlls=len(dlls), vc_outside=vc, python_or_qt_outside=pythons)
	if foreign and not pythons:
		m.note(f'{label}: DLLs injected from outside both (not ours: e.g. drivers, security software)', dlls=foreign[:10])
	m.step(f"{label}: the window's Output explorer button starts output_explorer.py, still running 8 s later",
	       rec.get('explorer_button') and any(n.lower() in ('pythonw.exe', 'python.exe') for n in rec.get('explorer_running_after_8s', [])),
	       explorer=rec.get('explorer_running_after_8s'))
	core = rec.get('core', {})
	default = {'inspect': 0, 'optimize': 0, 'utf8_mode': 0, 'dev_mode': False, 'warnoptions': [], 'fs_encoding': 'utf-8',
	           'pycache_prefix': None, 'verbose': 0}
	m.step(f"{label}: the PC's PYTHON* variables have no say (default interpreter flags, none passed on)",
	       bool(core) and all(core.get(k) == v for k, v in default.items()) and rec.get('python_vars_left') == [],
	       differ={k: core.get(k) for k in default if core.get(k) != default[k]}, passed_on=rec.get('python_vars_left'))
	t = rec.get('temp') or {}
	want = os.path.normcase(os.path.normpath(os.path.join(app, 'tmp')))
	seen = [*(t.get('env') or {}).values(), t.get('tempfile'), t.get('made'), t.get('GetTempPathW'), t.get('qt'),
	        *(t.get('child') or [])]
	m.step(f"{label}: temporary files go to the program folder's tmp, on its drive (TMPDIR/TEMP/TMP, tempfile, "
	       "GetTempPathW, Qt, a process it starts)",
	       len(seen) == 9 and all(x and os.path.normcase(os.path.normpath(x)) == want for x in seen),
	       want=want, seen=seen, error=rec.get('temp_error'))
	cache = os.path.normcase(os.path.normpath(os.path.join(app, 'cache')))
	# spacepy (and astropy through it) only where the install ships it: not since 2026-12-16 (the app never imports it).
	in_cache = lambda p: os.path.normcase(p or '').startswith(cache)       # noqa: E731
	m.step(f"{label}: Anti: nothing written into the user's profile (matplotlib, and spacepy/astropy when shipped, use "
	       "the program folder's cache)", rec.get('home_after') == [] and not rec.get('import_error')
	       and in_cache(rec.get('mpl_cachedir')) and (rec.get('spacepy_shipped') is False or in_cache(rec.get('spacepy_dir'))),
	       home=rec.get('home_after', [])[:8], mpl=rec.get('mpl_cachedir'), spacepy_dir=rec.get('spacepy_dir'),
	       spacepy_shipped=rec.get('spacepy_shipped'), error=rec.get('import_error'))
	paths = [os.path.normcase(p) for p in rec.get('sys_path', [])]
	bad_paths = [p for p in paths if p and not p.startswith(appn) and not os.path.basename(p).startswith('launch_probe')
	             and 'probes' not in p]
	m.step(f'{label}: sys.path only the install; environment ignored', paths and not bad_paths
	       and rec.get('ignore_environment') == 1, outside=bad_paths, flags=[rec.get('isolated'), rec.get('ignore_environment')])
	planted = [p for p in rec.get('modules', []) if 'planted_user_module' in p]
	m.step(f"{label}: the PC user's own site-packages stays out (no module, no .pth run)",
	       not planted and not rec.get('user_site_pth_ran') and 'fake_profile' not in ' '.join(paths),
	       pth_ran=rec.get('user_site_pth_ran'), planted=planted)


def install_checks(m, setup, app, data, version, log, full_hash=False):
	"""The usual measurements of a fresh silent install; data: the database folder given to Setup."""
	data = L.db_folder(data)               # used exactly as given (2026-12-10)
	problems, ok = log_problems(log)
	m.step('Inno log: succeeded, no error lines', ok and not problems, problems=problems)
	missing, differ, extra = compare_with_stage(app, full_hash)
	m.step(f'installed files equal the stage ({"sha256" if full_hash else "sizes"})', not missing and not differ,
	       missing=missing[:10], differ=differ[:10], files=len(tree(STAGE)))
	made = [x for x in extra if x not in EXTRAS and x.endswith('.pyc') and '__pycache__' in x]
	m.step('nothing extra but unins000.exe/.dat, the settings file and bytecode Python wrote',
	       set(extra) <= EXTRAS | set(made), extra=[x for x in extra if x not in EXTRAS][:10])
	if made:
		m.note(f'{len(made)} .pyc file(s) compiled at install time by write_settings.py', files=made[:5])
	cfg = read_settings(app)
	m.step('settings data_root / cdf_dir', cfg.get('data_root') == fwd(data) and cfg.get('cdf_dir') == fwd(data) + '/pydata',
	       got=[cfg.get('data_root'), cfg.get('cdf_dir')])
	m.step('data folder (as given) and pydata made', os.path.isdir(os.path.join(data, 'pydata')))
	m.step("the database folder holds this install's ID, the one the registry remembers",
	       bool(L.install_id()) and L.id_in(data) == L.install_id(), registry=L.install_id(), folder=L.id_in(data))
	m.step('the layout: program\\ (python, app, setup, launcher), settings, README in the main folder',
	       all(os.path.exists(L.prog(app, *p)) for p in (('python', 'pythonw.exe'), ('app', 'event_ui.py'),
	                                                       ('setup', 'write_settings.py'), ('FFTCalculator.pyw',)))
	       and os.path.isfile(L.settings_of(app)) and os.path.isfile(os.path.join(app, 'README.md'))
	       and not any(os.path.exists(os.path.join(app, x)) for x in ('python', 'app', 'setup', 'FFTCalculator.pyw')),
	       top=sorted(os.listdir(app)))
	lnk = (L.shortcuts() or {}).get('start') or {}
	m.step('Start-menu shortcut: pythonw, launcher, working dir',
	       os.path.normcase(lnk.get('target', '')) == os.path.normcase(L.prog(app, 'python', 'pythonw.exe'))
	       and lnk.get('args', '').strip() == f'-I "{L.prog(app, "FFTCalculator.pyw")}"'
	       and os.path.normcase(lnk.get('dir', '')) == os.path.normcase(L.prog(app, 'app')), shortcut=lnk)
	m.step('no desktop shortcut (task left out)', not (L.shortcuts() or {}).get('desktop'))
	e = entry_values() or {}
	icon = re.sub(r',-?\d+$', '', str(e.get('DisplayIcon', ''))).strip('"')    # 'path,index': only a numeric tail
	m.step('uninstall entry: version, location, strings, icon, no modify/repair',
	       e.get('DisplayVersion') == version and os.path.normcase(e.get('InstallLocation', '').rstrip('\\')) == os.path.normcase(app)
	       and os.path.normcase(e.get('UninstallString', '').strip('"')) == os.path.normcase(os.path.join(app, 'unins000.exe'))
	       and '/SILENT' in e.get('QuietUninstallString', '') and os.path.exists(icon)
	       and e.get('NoModify') == 1 and e.get('NoRepair') == 1,
	       entry={k: e.get(k) for k in ('DisplayName', 'DisplayVersion', 'Publisher', 'InstallLocation', 'UninstallString',
	                                    'QuietUninstallString', 'DisplayIcon', 'NoModify', 'NoRepair', 'EstimatedSize')})
	m.step('HKCU\\Software\\FFTCalculator DataRoot', data_root_value() == fwd(data), got=data_root_value())


def uninstaller_copies():
	"""The uninstaller's copies of itself (is-*-uninstall.tmp) in Windows' temp folder, which is the run's TEMP."""
	temp = os.environ.get('TEMP', '')
	return set(glob.glob(os.path.join(glob.escape(temp), 'is-*-uninstall.tmp'))) if temp else set()


def uninstaller_copy_gone(before, wait=20):
	"""The copy an uninstall made is gone (its hidden helper deletes it once the uninstaller has ended)."""
	t = time.monotonic()
	while time.monotonic() - t < wait and uninstaller_copies() - before:
		time.sleep(0.5)
	return not (uninstaller_copies() - before)


def uninstall_log(m):
	"""A new log file for one uninstall (Inno's uninstaller takes /LOG= too), so a failed one can be read."""
	folder = os.path.join(m.out, 'uninstall_logs')
	os.makedirs(folder, exist_ok=True)
	return os.path.join(folder, f'{time.strftime("%H%M%S")}_{len(os.listdir(folder)):03d}.log')


def uninstall_and_measure(m, app, data=None, data_before=None, cwd=None, extra=()):
	info = make.installed()
	if not info:
		m.step('uninstall: something to uninstall', False)
		return {}
	copies_before = uninstaller_copies()
	log = uninstall_log(m)
	t = time.monotonic()
	finished = None
	if cwd:
		p = subprocess.Popen([info['uninstall'], '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/LOG={log}', *extra],
		                     cwd=cwd)
		rc = p.wait()
		kids = make.children_of(p.pid)
		make.wait_pids([int(k.split()[0]) for k in kids], 600)
		time.sleep(3)
	else:
		rc, finished, _kids = make.run_uninstaller(info, silent=True, timeout=600, extra=(f'/LOG={log}', *extra))
	facts = gone_facts(app, data, data_before)
	facts['rc'], facts['seconds'], facts['finished'], facts['log'] = rc, round(time.monotonic() - t, 1), finished, log
	facts['uninstaller_copy_gone'] = uninstaller_copy_gone(copies_before)
	return facts


def ensure_clean(m, out):
	"""After a scenario: whatever it installed under `out` is removed (by the registered uninstaller, then any
	unins000.exe left in a folder under out), and the shortcuts and key it left are gone."""
	info = make.installed()
	ran = []
	if info and os.path.normcase(info['location']).startswith(os.path.normcase(out)):
		log = uninstall_log(m)
		ran.append([info['location'], log, make.run_uninstaller(info, silent=True, timeout=600, extra=(f'/LOG={log}',))[:2]])
	for u in glob.glob(os.path.join(glob.escape(out), '**', 'unins000.exe'), recursive=True):
		log = uninstall_log(m)
		p = subprocess.Popen([u, '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/LOG={log}'])
		ran.append([u, log, p.wait()])
		make.wait_pids([int(k.split()[0]) for k in make.children_of(p.pid)], 600)
	time.sleep(2)
	left = {'installed': (make.installed() or {}).get('location'), 'key': L.hkcu_exists(r'Software\FFTCalculator'),
	        'shortcuts': {k: v for k, v in (L.shortcuts() or {}).items() if v}}
	clean = not left['installed'] and not left['key'] and not left['shortcuts']
	m.step('clean afterwards (nothing installed, no key, no shortcut)', clean, **left, uninstalls_run=ran,
	       registered_at_start=info and info.get('location'))
	return clean


class Watchdog(threading.Thread):
	"""During the silent scenarios nothing may appear on screen. Every 0.3 s: the visible top-level windows of any
	process whose program lives in the run folder (test installs, Setup's .tmp and the uninstaller's copy, both made
	under the run's TEMP) or in the build's output folder (the Setup exes). Each one is recorded and closed at once.
	Also, record only (never closed: they may be the user's own): a new window of a console host or Windows Terminal,
	or one whose title names a hidden helper, which is where a hidden console program (Setup's settings step, the
	uninstaller's cleanup) would show if Windows handed it to a terminal."""

	CONSOLE_PROGRAMS = ('windowsterminal.exe', 'openconsole.exe', 'conhost.exe', 'cmd.exe')
	HELPER_TITLES = ('cmd.exe', 'python.exe', 'ping.exe')

	def __init__(self, roots):
		super().__init__(daemon=True)
		self.roots = tuple(os.path.normcase(os.path.normpath(r)) for r in roots)
		self.stop, self.seen, self._paths = threading.Event(), [], {}
		self.hidden, self.hidden_seen = [], set()           # 'visible' windows of no size: recorded, never touched
		self.consoles, self._console_seen, self._console_before = [], set(), set()
		self.k32 = ctypes.WinDLL('kernel32', use_last_error=True)
		self.k32.OpenProcess.restype = wintypes.HANDLE
		self.k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
		self.k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
		                                                 ctypes.POINTER(wintypes.DWORD)]
		self.k32.CloseHandle.argtypes = [wintypes.HANDLE]

	@staticmethod
	def buttons(hwnd):
		u, out = L.user32, []

		@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
		def kid(h, _l):
			c = ctypes.create_unicode_buffer(64)
			u.GetClassNameW(h, c, 64)
			if c.value == 'Button':
				b = ctypes.create_unicode_buffer(128)
				u.GetWindowTextW(h, b, 128)
				out.append((h, b.value))
			return True

		u.EnumChildWindows(hwnd, kid, 0)
		return out

	def path_of(self, pid):
		if pid not in self._paths:
			h = self.k32.OpenProcess(0x1000, False, pid)
			buf, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
			ok = h and self.k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
			if h:
				self.k32.CloseHandle(h)
			self._paths[pid] = os.path.normcase(buf.value) if ok else ''
		return self._paths[pid]

	def console_windows(self):
		"""{hwnd: (program, title)} of the visible top-level windows of a console host or Windows Terminal."""
		u, found = L.user32, {}

		@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
		def each(hwnd, _l):
			if u.IsWindowVisible(hwnd):
				pid = wintypes.DWORD()
				u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
				prog = self.path_of(pid.value)
				if os.path.basename(prog) in self.CONSOLE_PROGRAMS:
					t = ctypes.create_unicode_buffer(512)
					u.GetWindowTextW(hwnd, t, 512)
					found[hwnd] = (prog, t.value)
			return True

		u.EnumWindows(each, 0)
		return found

	def record_consoles(self):
		for hwnd, (prog, title) in self.console_windows().items():
			helper = any(x in title.lower() for x in self.HELPER_TITLES)
			if (hwnd not in self._console_before or helper) and (hwnd, title) not in self._console_seen \
					and self.on_screen(hwnd)[0]:
				self._console_seen.add((hwnd, title))
				self.consoles.append({'when': time.strftime('%H:%M:%S'), 'program': prog, 'title': title})

	@staticmethod
	def system_error_boxes():
		"""Windows' own 'X.exe - System Error' / 'Application Error' boxes (shown by csrss for a program that cannot
		start): none may appear during the silent scenarios."""
		u, found = L.user32, []

		@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
		def each(hwnd, _l):
			if u.IsWindowVisible(hwnd):
				t = ctypes.create_unicode_buffer(512)
				u.GetWindowTextW(hwnd, t, 512)
				if t.value.endswith(('- System Error', '- Application Error')):
					found.append(hwnd)
			return True

		u.EnumWindows(each, 0)
		return found

	@staticmethod
	def on_screen(hwnd):
		"""(really on screen, facts): visible, not minimised, not cloaked by the window manager, and at least 2 x 2
		pixels. Delphi programs such as Inno Setup keep a 'visible' application window of no size: that is not shown."""
		u = L.user32
		rect = wintypes.RECT()
		u.GetWindowRect(hwnd, ctypes.byref(rect))
		cloaked = wintypes.DWORD()
		ctypes.WinDLL('dwmapi').DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)   # DWMWA_CLOAKED
		cls = ctypes.create_unicode_buffer(256)
		u.GetClassNameW(hwnd, cls, 256)
		w, h = rect.right - rect.left, rect.bottom - rect.top
		facts = {'class': cls.value, 'rect': [rect.left, rect.top, w, h], 'minimised': bool(u.IsIconic(hwnd)),
		         'cloaked': bool(cloaked.value)}
		return (w >= 2 and h >= 2 and not facts['minimised'] and not facts['cloaked']), facts

	def run(self):
		u = L.user32
		self._console_before = set(self.console_windows())
		while not self.stop.wait(0.3):
			self.record_consoles()
			hits = []

			@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
			def each(hwnd, _l):
				if u.IsWindowVisible(hwnd):
					pid = wintypes.DWORD()
					u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
					if self.path_of(pid.value).startswith(self.roots):
						hits.append((hwnd, pid.value))
				return True

			u.EnumWindows(each, 0)
			hits += [(h, 0) for h in self.system_error_boxes()]
			for hwnd, pid in hits:
				shown, facts = self.on_screen(hwnd)
				if not shown:
					key = (pid, facts['class'])
					if key not in self.hidden_seen:
						self.hidden_seen.add(key)
						self.hidden.append({'program': self.path_of(pid), **facts})
					continue
				title = ctypes.create_unicode_buffer(512)
				u.GetWindowTextW(hwnd, title, 512)
				texts = []

				@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
				def kid(h, _l):
					b = ctypes.create_unicode_buffer(512)
					u.GetWindowTextW(h, b, 512)
					if b.value:
						texts.append(b.value)
					return True

				u.EnumChildWindows(hwnd, kid, 0)
				self.seen.append({'when': time.strftime('%H:%M:%S'), 'program': self.path_of(pid) if pid else '(Windows)', 'title': title.value,
				                  'texts': texts[:8], **facts})
				for kid_h, kid_text in self.buttons(hwnd):         # a box: press its OK / No / Cancel
					if kid_text.replace('&', '') in ('OK', 'No', 'Cancel'):
						u.PostMessageW(kid_h, 0x00F5, 0, 0)          # BM_CLICK
						break
				else:
					u.PostMessageW(hwnd, 0x0010, 0, 0)              # WM_CLOSE
				time.sleep(0.2)
				if u.IsWindowVisible(hwnd):                        # a Yes/No box ignores WM_CLOSE: press No
					u.PostMessageW(hwnd, 0x0111, 7, 0)


# --------------------------------------------------------------------------------------------------- footprint

def footprint():
	"""What the PC holds outside the test folders that an install could touch: the HKCU keys Python and file types
	live in, every HKCU line naming FFTCalculator or the AppId, and the top level of the profile folders."""
	def dump(root, sub):
		out = {}
		try:
			k = winreg.OpenKey(root, sub)
		except OSError:
			return None
		with k:
			i = 0
			while True:
				try:
					n, v, _t = winreg.EnumValue(k, i)
					out[n] = str(v)
					i += 1
				except OSError:
					break
			i = 0
			while True:
				try:
					s = winreg.EnumKey(k, i)
					out[s + '\\'] = dump(root, sub + '\\' + s)
					i += 1
				except OSError:
					break
		return out

	hk = winreg.HKEY_CURRENT_USER
	keys = {s: dump(hk, s) for s in (r'Environment', r'Software\Python', r'Software\Classes\.py', r'Software\Classes\.pyw',
	                                 r'Software\Classes\Python.File', r'Software\Classes\Python.NoConFile')}
	tmp = os.path.join(os.environ['TEMP'], 'hkcu.reg')
	subprocess.run(['reg', 'export', 'HKCU', tmp, '/y'], capture_output=True)
	mention, guid = [], make.app_id().lower().strip('{}')
	with open(tmp, encoding='utf-16', errors='replace') as fh:
		key = ''
		for line in fh:
			if line.startswith('['):
				key = line.strip()
			low = line.lower()
			if 'fftcalculator' in low or guid in low:
				mention.append(f'{key} {line.strip()[:200]}' if not line.startswith('[') else key)
	os.remove(tmp)
	folders = {}
	for name in ('APPDATA', 'LOCALAPPDATA', 'USERPROFILE'):
		base = os.environ.get(name, '')
		folders[name] = sorted(os.listdir(base)) if os.path.isdir(base) else []
	folders['REAL_TEMP'] = sorted(n for n in os.listdir(REAL_TEMP) if n.lower().startswith(('is-', '_unins', '_iu'))) \
		if os.path.isdir(REAL_TEMP) else []
	folders['programs'] = sorted(os.listdir(os.path.join(os.environ['LOCALAPPDATA'], 'Programs')))
	return {'keys': keys, 'hkcu_mentions': sorted(set(mention)), 'folders': folders}


def footprint_grown(before, after):
	"""What `after` holds at the top of the profile folders, Programs and the real TEMP that `before` did not."""
	return {k: sorted(set(after['folders'][k]) - set(before['folders'].get(k, []))) for k in after['folders']}


# Windows' own, not FFTCalculator's: what Windows adds to a new profile on its own clock in its first minutes, seen in the
# vmlab win11 run of 2026-12-16. OneDrive's first-run setup made %USERPROFILE%\OneDrive and set HKCU\Environment\OneDrive
# to it (19:47:52); Windows' contacts and mail store made %LOCALAPPDATA%\Comms (20:03:02). Neither Setup, the uninstaller
# nor the app names OneDrive or writes HKCU\Environment (Setup's SetEnvironmentVariable is its own process's, for what it
# starts). They are set aside only while nothing in them names FFTCalculator and the value points into the profile's own
# OneDrive folder.
WINDOWS_FOLDERS = {'USERPROFILE': ('OneDrive',), 'LOCALAPPDATA': ('Comms',)}
WINDOWS_ENVIRONMENT = ('OneDrive', 'OneDriveConsumer', 'OneDriveCommercial')


def windows_own(before, after):
	"""Windows' first-run items in `after` that `before` lacked: {'environment': {name: value}, 'folders': {(group,
	name): path}} set aside, and the list of those refused because they name FFTCalculator or THEMIS (or, for an
	Environment value, point outside the profile's OneDrive folder)."""
	aside, refused = {'environment': {}, 'folders': {}}, []
	onedrive = os.path.normcase(os.path.join(os.environ.get('USERPROFILE', ''), 'OneDrive'))
	env_b, env_a = before['keys'].get('Environment') or {}, after['keys'].get('Environment') or {}
	for n in WINDOWS_ENVIRONMENT:
		if n in env_a and env_a[n] != env_b.get(n):
			if os.path.normcase(env_a[n]).startswith(onedrive):
				aside['environment'][n] = env_a[n]
			else:
				refused.append(f'HKCU\\Environment\\{n} = {env_a[n]}')
	grown = footprint_grown(before, after)
	for group, names in WINDOWS_FOLDERS.items():
		for n in names:
			if n not in grown.get(group, []):
				continue
			top = os.path.join(os.environ.get(group, ''), n)
			ours = [os.path.join(d, x) for d, ds, fs in os.walk(top) for x in ds + fs
			        if 'fftcalculator' in x.lower() or 'themis' in x.lower()]
			if ours:
				refused.extend(ours[:5])
			else:
				aside['folders'][(group, n)] = top
	return aside, refused


# The global environment every newly started program gets (Graham, 2026-12-18: "check global PATH ... if it's updated
# during the course of the installation, the changes should be undone on uninstallation"): the user's and the machine's
# values, as stored. ENV_START is the run's at its start; ENV_SEEN, the Setup runs of the current scenario that left it
# changed (run_setup records them).
ENV_KEYS = {'user': (winreg.HKEY_CURRENT_USER, r'Environment'),
            'machine': (winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment')}
ENV_START = None
ENV_SEEN = []


def environment():
	"""{'user': {name: value}, 'machine': {...}}, each value as stored (unexpanded, as Windows keeps %SystemRoot% in
	Path): a new program's PATH is the machine's Path, then the user's."""
	out = {}
	for scope, (root, sub) in ENV_KEYS.items():
		vals = {}
		with winreg.OpenKey(root, sub) as k:
			i = 0
			while True:
				try:
					n, v, _t = winreg.EnumValue(k, i)
				except OSError:
					break
				vals[n] = v if isinstance(v, str) else repr(v)
				i += 1
		out[scope] = vals
	return out


def env_changes(before, after):
	"""{scope: {name: [before, after]}} for every global environment value that differs (None: absent), Windows' own
	OneDrive value set aside (windows_own's rule: new, or moved, and pointing into the profile's OneDrive folder)."""
	onedrive = os.path.normcase(os.path.join(os.environ.get('USERPROFILE', ''), 'OneDrive'))
	windows = lambda n, v: n in WINDOWS_ENVIRONMENT and v is not None and \
		(os.path.normcase(v) + os.sep).startswith(onedrive + os.sep)
	out = {}
	for scope in after:
		b, a = before.get(scope) or {}, after[scope]
		d = {n: [b.get(n), a.get(n)] for n in sorted(set(b) | set(a)) if b.get(n) != a.get(n)
		     and not (scope == 'user' and windows(n, a.get(n)) and (b.get(n) is None or windows(n, b.get(n))))}
		if d:
			out[scope] = d
	return out


def leftovers(out):
	"""What says the PC is not clean before a scenario: an install still registered, the FFTCalculator key, a shortcut,
	an earlier scenario's program files under `out` (an uninstaller, the program's Python), or a global environment
	value not as at the run's start. {} when clean."""
	found = []
	for pat in ('unins*.exe', os.path.join('program', 'python', 'python.exe')):
		found += glob.glob(os.path.join(glob.escape(out), '**', pat), recursive=True)
	left = {'installed': (make.installed() or {}).get('location'), 'key': L.hkcu_exists(r'Software\FFTCalculator'),
	        'shortcuts': {k: v for k, v in (L.shortcuts() or {}).items() if v}, 'program_files': sorted(found)[:10],
	        'environment': env_changes(ENV_START, environment()) if ENV_START is not None else {}}
	return {k: v for k, v in left.items() if v}


def guarded_state():
	"""Graham's things no test may change: the archive, the top of his data folder (above the CDF folder), the venv's
	site-packages listing."""
	def st(p):
		return [os.path.getsize(p), os.path.getmtime(p)] if os.path.exists(p) else None
	db = f'{make.CDF_DIR}/mms_preprocessed.sqlite'
	venv = os.path.join(os.path.dirname(make.REPO), '.venv', 'Lib', 'site-packages')
	wal = st(db + '-wal')
	# The database file's size and time, and the WAL's size: a write shows in them. Not the WAL's time: every reader
	# that closes the database (the parity day reads it) resets the empty WAL file, which changes nothing in it.
	return {'archive': st(db), 'archive_wal_bytes': wal and wal[0],
	        'data_home': sorted(os.listdir(make.DATA_HOME)), 'venv_site': len(os.listdir(venv)),
	        'spacepy_init': st(os.path.join(venv, 'spacepy', '__init__.py'))}


# --------------------------------------------------------------------------------------------------- scenarios

def s_static(m, ctx):
	"""The Setup file itself."""
	new = ctx['new']
	k32 = ctypes.WinDLL('kernel32', use_last_error=True)
	k32.LoadLibraryExW.restype = wintypes.HMODULE
	k32.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
	k32.FindResourceW.restype = wintypes.HANDLE
	k32.FindResourceW.argtypes = [wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p]
	k32.LoadResource.restype = wintypes.HANDLE
	k32.LoadResource.argtypes = [wintypes.HMODULE, wintypes.HANDLE]
	k32.LockResource.restype = ctypes.c_void_p
	k32.LockResource.argtypes = [wintypes.HANDLE]
	k32.SizeofResource.argtypes = [wintypes.HMODULE, wintypes.HANDLE]
	k32.FreeLibrary.argtypes = [wintypes.HMODULE]
	h = k32.LoadLibraryExW(new, None, 0x2 | 0x20)              # as datafile, as image resource
	res = k32.FindResourceW(h, ctypes.c_void_p(1), ctypes.c_void_p(24))
	manifest = ctypes.string_at(k32.LockResource(k32.LoadResource(h, res)), k32.SizeofResource(h, res)).decode('utf-8', 'replace') if res else ''
	k32.FreeLibrary(h)
	m.step('manifest asks for asInvoker (no UAC prompt)', 'level="asInvoker"' in manifest,
	       manifest_level=[ln.strip() for ln in manifest.splitlines() if 'requestedExecutionLevel' in ln])
	ver = ctypes.WinDLL('version')
	size = ver.GetFileVersionInfoSizeW(new, None)
	buf = ctypes.create_string_buffer(size)
	ver.GetFileVersionInfoW(new, 0, size, buf)
	p, n = ctypes.c_void_p(), wintypes.UINT()
	ver.VerQueryValueW(buf, '\\', ctypes.byref(p), ctypes.byref(n))
	ffi = ctypes.cast(p, ctypes.POINTER(wintypes.DWORD * 13)).contents
	got = f'{ffi[2] >> 16}.{ffi[2] & 0xFFFF}.{ffi[3] >> 16}.{ffi[3] & 0xFFFF}'
	want = tuple(int(x) for x in ctx['new_version'].split('.'))
	m.step('version resource = the Setup version', tuple(int(x) for x in got.split('.'))[:len(want)] == want,
	       file_version=got, setup_version=ctx['new_version'])
	mp = os.path.join(os.environ.get('ProgramW6432') or os.environ.get('ProgramFiles', ''), 'Windows Defender', 'MpCmdRun.exe')
	if os.path.exists(mp):
		r = subprocess.run([mp, '-Scan', '-ScanType', '3', '-File', os.path.normpath(new), '-DisableRemediation'],
		                   capture_output=True, text=True, errors='replace')
		m.step('Microsoft Defender scan: no threat', r.returncode == 0 and 'found no threats' in r.stdout.lower(),
		       rc=r.returncode, out=r.stdout.strip()[-300:])
	bad = [os.path.relpath(os.path.join(d, f), STAGE) for d, _s, fs in os.walk(STAGE) for f in fs
	       if f.lower().endswith(('.sqlite', '.sqlite-wal', '.cdf'))
	       or (f.lower().endswith(('.pkl', '.pickle')) and 'site-packages' not in d)     # packages' own test fixtures
	       or f.lower() in ('fftcalculator_config.json', 'sdc_pacer.json', 'corrupted.txt')]
	m.step('Anti: no database, CDF, pickle or settings file in what ships', not bad, found=bad[:10])
	sig = subprocess.run(['powershell.exe', '-NoProfile', '-Command', f'(Get-AuthenticodeSignature -LiteralPath $env:F).Status'],
	                     capture_output=True, text=True, env=dict(os.environ, F=new)).stdout.strip()
	m.note(f'Authenticode: {sig} (code signing is not set up yet)')


def s_baseline(m, ctx):
	"""P1: a fresh install; everything about it measured; then the reinstall variants and the uninstall."""
	out = os.path.join(m.out, 'p1')
	app, data = os.path.join(out, 'p1 space é', L.FOLDER), os.path.join(out, 'p1 data é')
	log = os.path.join(out, 'install.log')
	os.makedirs(out)
	t = time.monotonic()
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=log)
	m.step('silent install rc 0', rc == 0, rc=rc, seconds=round(time.monotonic() - t, 1))
	if rc != 0:
		return
	install_checks(m, ctx['new'], app, data, ctx['new_version'], log, full_hash=True)
	m.ctx_keys = ctx['footprint_before']['keys']
	m.step('Anti: Python, file-type and Environment keys unchanged by the install',
	       footprint()['keys'] == ctx['footprint_before']['keys'])
	rec = launch_probe(m, app, 'p1')
	judge_probe(m, app, rec, 'launch')
	cfg = read_settings(app)
	m.step('the app saved its window settings on close', bool(cfg.get('event_ui')), keys=sorted(cfg))

	# P10: Setup again with no /DIR and no /DATAROOT: the folder and data folder of the install are reused
	before = read_settings(app)
	rc = run_setup(ctx['new'], log=os.path.join(out, 'reinstall_noargs.log'))
	info = make.installed() or {}
	m.step('reinstall with no /DIR or /DATAROOT: same folder, settings unchanged',
	       rc == 0 and os.path.normcase(info.get('location', '')) == os.path.normcase(app) and read_settings(app) == before,
	       rc=rc, location=info.get('location'))

	# P9a: a new data folder; cdf_dir was the old one's pydata, so it follows
	data2 = os.path.join(out, 'p1 data two')
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data2}', log=os.path.join(out, 'reinstall_data2.log'))
	cfg = read_settings(app)
	db2 = fwd(L.db_folder(data2))
	m.step('new data folder: data_root and the default cdf_dir follow it; other settings kept',
	       rc == 0 and cfg['data_root'] == db2 and cfg['cdf_dir'] == db2 + '/pydata'
	       and cfg.get('event_ui') == before.get('event_ui') and data_root_value() == db2,
	       rc=rc, got=[cfg['data_root'], cfg['cdf_dir'], data_root_value()])

	# P9b: a cdf_dir set by hand stays where it is
	custom = fwd(os.path.join(out, 'my own cdfs'))
	cfg['cdf_dir'] = custom
	cfg['unknown_key_from_a_newer_version'] = {'x': 1}
	write_settings(app, cfg)
	data3 = os.path.join(out, 'p1 data three')
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data3}', log=os.path.join(out, 'reinstall_data3.log'))
	cfg = read_settings(app)
	m.step('new data folder: a hand-set cdf_dir and an unknown key are kept',
	       rc == 0 and cfg['data_root'] == fwd(L.db_folder(data3)) and cfg['cdf_dir'] == custom
	       and cfg.get('unknown_key_from_a_newer_version') == {'x': 1}, rc=rc, got=[cfg['data_root'], cfg['cdf_dir']])

	# P12: a settings file that is not JSON
	path = L.settings_of(app)
	with open(path, 'w') as fh:
		fh.write('{ this is not json')
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data3}', log=os.path.join(out, 'reinstall_corrupt.log'))
	try:
		cfg = read_settings(app)
		readable = True
	except ValueError:
		cfg, readable = {}, False
	kept = glob.glob(glob.escape(path) + '.unreadable-*')
	m.step('corrupt settings file: a valid one written, the unreadable one kept beside it', rc == 0 and readable
	       and cfg.get('data_root') == fwd(L.db_folder(data3)) and len(kept) == 1
	       and open(kept[0]).read() == '{ this is not json',
	       rc=rc, got=cfg.get('data_root'), kept=kept)

	# H2: the settings cannot be written (read-only file): does a silent Setup say so?
	os.chmod(path, stat.S_IREAD)
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'reinstall_readonly.log'))
	cfg = read_settings(app)
	os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
	m.step('read-only settings file: made writable and written, rc 0', rc == 0
	       and cfg.get('data_root') == fwd(L.db_folder(data)) and data_root_value() == fwd(L.db_folder(data)),
	       rc=rc, data_root_now=cfg.get('data_root'), registry=data_root_value())
	blocked = os.path.join(out, 'p1 data blocked')
	os.makedirs(L.db_folder(blocked))
	with open(os.path.join(L.db_folder(blocked), L.ID_FILE), 'w') as fh:     # an FFTCalculator database folder (Setup takes it)
		fh.write('0' * 32)
	open(os.path.join(L.db_folder(blocked), 'pydata'), 'w').close()           # a file where the CDF folder must go
	before_cfg, before_reg = read_settings(app), data_root_value()
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={blocked}', log=os.path.join(out, 'reinstall_blocked.log'))
	m.step('settings that cannot be written: silent Setup exits 10, settings and registry unchanged',
	       rc == 10 and read_settings(app) == before_cfg and data_root_value() == before_reg,
	       rc=rc, registry=data_root_value())

	# U: a user file in the program folder, the app's own files, and an uninstaller started from inside the folder
	with open(os.path.join(app, 'notes.txt'), 'w') as fh:
		fh.write('a file the user put here')
	for d in (data, data2, data3):
		with open(os.path.join(L.db_folder(d), 'pydata', 'sentinel.txt'), 'w') as fh:
			fh.write('must survive')
	before = {d: L.snapshot(d) for d in (data, data2, data3)}
	facts = uninstall_and_measure(m, app, cwd=app)
	facts['data_unchanged'] = all(L.snapshot(d) == before[d] for d in before)
	m.step('uninstall (started from inside the folder): entry, key, shortcuts gone, no process, data untouched',
	       facts.get('entry_gone') and facts.get('hkcu_gone') and facts.get('shortcuts_gone') and facts.get('no_process')
	       and facts.get('data_unchanged'), **facts)
	m.step('uninstall leaves only the user\'s own file in the program folder', facts.get('left_in_folder') == ['notes.txt'],
	       left=facts.get('left_in_folder'))
	ctx['user_file_left'] = facts.get('left_in_folder')


def path_scenario(m, ctx, key, folder, data_folder, env=None, probe_env=None, keep=False):
	out = os.path.join(m.out, key)
	app, data = os.path.join(out, folder, L.FOLDER), os.path.join(out, data_folder)
	os.makedirs(out, exist_ok=True)
	log = os.path.join(out, 'install.log')
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=log, env=env)
	m.step(f'install into "{folder}" rc 0', rc == 0, rc=rc)
	if rc != 0:
		return out, app, data
	install_checks(m, ctx['new'], app, data, ctx['new_version'], log)
	rec = launch_probe(m, app, key, env=probe_env)
	judge_probe(m, app, rec, 'launch')
	if keep:
		return out, app, data
	before = L.snapshot(data)
	facts = uninstall_and_measure(m, app, data, before)
	m.step('uninstall: everything gone, data untouched', all(v for k, v in facts.items() if k not in ('rc', 'seconds', 'left_in_folder')),
	       **facts)
	return out, app, data


def parity_day(m, app, label, day='2017-03-15'):
	"""One real day of the event window's Run under the installed pythonw (FFT workers and all), byte-compared with
	the 11-23 baseline. Reads Graham's archive, never writes it."""
	if not os.path.isdir(L.BASELINE):
		m.note(f'{label}: parity skipped, no baseline on this PC')
		return
	po = os.path.join(m.out, 'parity', label)
	home = os.path.join(po, 'fake_home')                 # whatever the Run writes into the user's profile shows here
	os.makedirs(home, exist_ok=True)
	env = dict(os.environ, USERPROFILE=home, HOMEDRIVE=os.path.splitdrive(home)[0], HOMEPATH=os.path.splitdrive(home)[1])
	rc = subprocess.run([L.prog(app, 'python', 'pythonw.exe'), os.path.join(HERE, 'runpy_wrapper.pyw'),
	                     os.path.join(HERE, 'parity_check.py'), app, po, day], cwd=m.out, env=env, timeout=900).returncode
	rep = {}
	if os.path.exists(os.path.join(po, 'report.json')):
		with open(os.path.join(po, 'report.json'), encoding='utf-8') as fh:
			rep = json.load(fh)
	c = rep.get('compare', {})
	m.step(f'{label}: a real Run of {day} (FFT workers) byte-identical to the baseline',
	       rc == 0 and rep.get('all_equal') and rep.get('archive_rows_before') == rep.get('archive_rows_after'),
	       rc=rc, files=f'{c.get("run_files")} of {c.get("baseline_files")}', differ=c.get('differ', [])[:5])
	t = rep.get('temp', {})
	tmp = os.path.normcase(os.path.normpath(os.path.join(app, 'tmp')))
	in_home = sorted(os.path.relpath(os.path.join(d, n), home) for d, ds, ns in os.walk(home) for n in ds + ns)
	m.step(f"{label}: the Run's temporary files in the program folder's tmp (window process and an FFT worker), "
	       "spacepy (when shipped) in its cache, nothing in the user's profile",
	       all(os.path.normcase(os.path.normpath(t.get(k) or '')) == tmp for k in ('main', 'worker'))
	       and (t.get('spacepy_shipped') is False
	            or os.path.normcase(t.get('spacepy_dir') or '').startswith(os.path.normcase(os.path.join(app, 'cache'))))
	       and not in_home, temp=t, home=in_home[:8])


def s_unicode(m, ctx):
	"""P2: Greek, CJK and an emoji in both folders; the window, the output explorer and a real Run from there."""
	out, app, data = path_scenario(m, ctx, 'p2', 'p2 Ωμέγα 数据 😀', 'p2 データ 😀 data', keep=True)
	if os.path.exists(L.prog(app, 'FFTCalculator.pyw')):
		parity_day(m, app, 'p2')
		facts = uninstall_and_measure(m, app)
		m.step('uninstall: everything gone', facts.get('folder_gone') and facts.get('entry_gone'), **facts)


def s_punctuation(m, ctx):
	"""P3: an apostrophe, an ampersand, parentheses, a comma, plus and equals (and a semicolon in the data folder)."""
	path_scenario(m, ctx, 'p3', "p3 O'Brien & Co (x86) a,b+c=d", "p3 data O'Neil & (y);z")


def s_percent(m, ctx):
	"""P4: %TEMP% in the data folder's name (allowed: it is only text in the settings) and in the program folder's
	(refused: a shortcut would expand it)."""
	out = os.path.join(m.out, 'p4')
	os.makedirs(out)
	refused = os.path.join(out, 'refused.log')
	rc = run_setup(ctx['new'], f'/DIR={os.path.join(out, "p4 %TEMP% 100%", L.FOLDER)}', f'/DATAROOT={os.path.join(out, "d")}',
	               log=refused)
	said = refusal_reason(refused)
	m.step('program folder named with %TEMP%: refused for the percent sign, nothing installed', rc != 0
	       and make.installed() is None and 'percent sign' in said, rc=rc, said=said[:160])
	app, data = os.path.join(out, 'p4 app', L.FOLDER), os.path.join(out, 'p4 data %TEMP% 100%')
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'install.log'))
	m.step('data folder named with %TEMP%: installs; settings keep the name literally',
	       rc == 0 and read_settings(app).get('data_root') == fwd(L.db_folder(data)), rc=rc)
	if rc == 0:
		lnk_path = os.path.join(os.environ['APPDATA'], r'Microsoft\Windows\Start Menu\Programs\FFTCalculator.lnk')
		raw = lnk_raw(lnk_path)
		start = (L.shortcuts() or {}).get('start') or {}
		literal = os.path.normcase(start.get('target', '')) == os.path.normcase(L.prog(app, 'python', 'pythonw.exe'))
		m.step('shortcut target is the literal folder (not %TEMP% expanded)', literal and not (raw or {}).get('env_block'),
		       target=start.get('target'), env_block=(raw or {}).get('env_block'))
		rec = launch_probe(m, app, 'p4')
		judge_probe(m, app, rec, 'launch')
		facts = uninstall_and_measure(m, app)
		m.step('uninstall: everything gone', facts.get('folder_gone') and facts.get('entry_gone'), **facts)


def s_long_path(m, ctx):
	"""P5: the program folder at the longest the Setup allows, and one character longer."""
	longest = ctx['longest_rel']
	out = os.path.join(m.out, 'p5')
	os.makedirs(out)
	base = os.path.join(out, 'L')
	# AddBackslash(dir) + longest must stay under 260; dir ends in THEMIS-FFT-CALCULATOR (Setup would add it otherwise)
	room = 259 - longest - 1 - len(base) - 1 - len(L.FOLDER)
	ok_dir = os.path.join(base + 'x' * room, L.FOLDER)
	too_long = os.path.join(base + 'x' * (room + 1), L.FOLDER)
	data = os.path.join(out, 'p5 data')
	rc = run_setup(ctx['new'], f'/DIR={too_long}', f'/DATAROOT={data}', log=os.path.join(out, 'too_long.log'))
	said = refusal_reason(os.path.join(out, 'too_long.log'))
	m.step(f'program folder of {len(too_long)} characters refused ("too long")', rc != 0 and make.installed() is None
	       and not os.path.exists(too_long) and 'too long' in said, rc=rc, said=said[:160])
	log = os.path.join(out, 'install.log')
	rc = run_setup(ctx['new'], f'/DIR={ok_dir}', f'/DATAROOT={data}', log=log)
	m.step(f'program folder of {len(ok_dir)} characters (deepest file {len(ok_dir) + 1 + longest}) installs', rc == 0, rc=rc)
	if rc == 0:
		missing, differ, _extra = compare_with_stage(ok_dir, False)
		m.step('every file there, including the deepest', not missing and not differ, missing=missing[:5])
		judge_probe(m, ok_dir, launch_probe(m, ok_dir, 'p5'), 'launch')
		facts = uninstall_and_measure(m, ok_dir)
		m.step('uninstall: everything gone', facts.get('folder_gone') and facts.get('entry_gone'), **facts)


def s_refusals(m, ctx):
	"""P6: inputs Setup must refuse. Each: rc != 0, nothing installed, the inputs' own files untouched."""
	out = os.path.join(m.out, 'p6')
	os.makedirs(out)
	bad = next(f'{d}:' for d in reversed(string.ascii_uppercase[3:]) if not os.path.exists(f'{d}:\\'))
	foreign = os.path.join(out, 'foreign', L.FOLDER)       # named so, else Setup would add the name and go below it
	os.makedirs(foreign)
	with open(os.path.join(foreign, 'their file.txt'), 'w') as fh:
		fh.write('not ours')
	theirs = os.path.join(out, 'their data')             # a folder of the user's own, picked as the database folder
	os.makedirs(theirs)
	with open(os.path.join(theirs, 'their notes.txt'), 'w') as fh:
		fh.write('not ours')
	a_file = os.path.join(out, 'a file not a folder')
	with open(a_file, 'w') as fh:
		fh.write('x')
	locked = os.path.join(out, 'locked data')
	os.makedirs(locked)
	user = os.environ['USERNAME']
	subprocess.run(['icacls', locked, '/deny', f'{user}:(OI)(CI)(W,AD,WD)'], capture_output=True)
	app_ok = os.path.join(out, 'app', L.FOLDER)
	inside, unwritable, no_drive = "cannot be inside the program's own files", 'cannot be created or written to', 'does not exist'
	holds_prog, whole, other_files = "holds the program's folder", 'whole drive', 'for the database'
	cases = [
		('foreign program folder', foreign, os.path.join(out, 'd1'), 'already holds other files'),
		('data on a missing drive', app_ok, bad + r'\nope\FFTCalculator', no_drive),
		('database inside program\\', app_ok, L.prog(app_ok, 'data'), inside),
		('database = program\\', app_ok, L.prog(app_ok), inside),
		('database inside tmp\\', app_ok, os.path.join(app_ok, 'tmp', 'db'), inside),
		('database inside cache\\', app_ok, os.path.join(app_ok, 'cache'), inside),
		('data is a file', app_ok, a_file, unwritable),
		('data not writable', app_ok, locked, unwritable),
		('program folder with a semicolon', os.path.join(out, 'semi;colon', L.FOLDER), os.path.join(out, 'd5'), 'semicolon'),
		('program folder with %TEMP%', os.path.join(out, 'pct %TEMP%', L.FOLDER), os.path.join(out, 'd6'), 'percent sign'),
		('program folder on a missing drive', bad + r'\FFTCalculator', os.path.join(out, 'd3'), no_drive),
		('database inside program\\, other letter case', app_ok, os.path.join(app_ok.upper(), 'PROGRAM', 'Data'), inside),
		('database inside program\\, forward slashes', app_ok, fwd(L.prog(app_ok, 'data')), inside),
		('database inside program\\, through ..', app_ok, os.path.join(out, 'app', 'x', '..', L.FOLDER, 'program', 'd'), inside),
		# The data folder is used as chosen (Graham, 2026-12-10), so Setup takes only one it may delete whole.
		('database = the main folder', app_ok, app_ok, holds_prog),
		('database above the main folder', app_ok, os.path.join(out, 'app'), holds_prog),
		('database on a whole drive', app_ok, os.path.splitdrive(out)[0] + '\\', whole),
		("database in a folder of the user's own files", app_ok, theirs, other_files),
	]
	try:
		for name, d, root, reason in cases:
			drive = os.path.splitdrive(out)[0] + '\\'          # a relative /DATAROOT must not land at its top
			e_before = sorted(os.listdir(drive))
			log = os.path.join(out, name.replace('\\', '').replace('/', '').replace(' ', '_') + '.log')   # a file, not a folder
			rc = run_setup(ctx['new'], f'/DIR={d}', f'/DATAROOT={root}', log=log, cwd=out)
			nothing = make.installed() is None and not os.path.exists(L.prog(app_ok, 'FFTCalculator.pyw')) \
				and sorted(os.listdir(drive)) == e_before and not os.path.exists(os.path.join(out, 'relative')) \
				and not os.path.exists(os.path.join(out, 'semi;colon', L.FOLDER, 'program')) \
				and not os.path.exists(os.path.join(out, 'pct %TEMP%', L.FOLDER, 'program'))
			said = refusal_reason(log)
			m.step(f'refused: {name} ("{reason}")', rc != 0 and nothing and reason in said, rc=rc, said=said[:160])
			if make.installed():
				ensure_clean(m, out)
		m.step('foreign folder untouched', os.listdir(foreign) == ['their file.txt'])
		m.step("the user's own data folder untouched", os.listdir(theirs) == ['their notes.txt'])
		# The database in the main folder's data\\ (the default). A silent uninstall keeps it, and Setup again into the
		# folder, with no /DATAROOT, accepts the folder and finds the database (F15).
		for label, root in (('its data\\ folder', os.path.join(app_ok, 'data')),):
			tag = 'data'
			rc = run_setup(ctx['new'], f'/DIR={app_ok}', f'/DATAROOT={root}', log=os.path.join(out, f'db_{tag}.log'))
			got = read_settings(app_ok).get('data_root') if rc == 0 else None
			m.step(f'database = {label}: installs, settings name it', rc == 0 and got == fwd(root), rc=rc, data_root=got)
			ensure_clean(m, out)
			kept = sorted(os.listdir(app_ok)) if os.path.isdir(app_ok) else None
			log = os.path.join(out, f'db_{tag}_again.log')
			rc = run_setup(ctx['new'], f'/DIR={app_ok}', log=log)
			got = read_settings(app_ok).get('data_root') if rc == 0 else None
			m.step(f'database = {label}, kept by the uninstall: Setup again accepts the folder and finds the database',
			       rc == 0 and got == fwd(root), rc=rc, kept=kept, data_root=got, said=refusal_reason(log)[:160])
			ensure_clean(m, out)
			if os.path.isdir(app_ok):
				shutil.rmtree(app_ok)                      # the next case starts from no folder
		m.step('the file stayed a file', os.path.isfile(a_file))
		left = [p for p in glob.glob(os.path.join(glob.escape(out), '**', '.fftcalculator_write_test'), recursive=True)]
		m.step('no write-test file left anywhere', not left, left=left)
		made = [p for p in ('d1', 'd2', 'd3') if os.path.exists(os.path.join(out, p))]
		m.note(f'data folders created by a refused Setup (the data page made them before the program folder was '
		       f'refused?): {made}')
		# a relative program folder: command-line style, resolved against the folder Setup was started from
		rc = run_setup(ctx['new'], rf'/DIR=relative\{L.FOLDER}', f'/DATAROOT={os.path.join(out, "d2")}',
		               log=os.path.join(out, 'relative_dir.log'), cwd=out)
		info = make.installed() or {}
		m.step('relative program folder: refused, or resolved against the folder Setup ran in',
		       rc != 0 or os.path.normcase(info.get('location', '')) == os.path.normcase(os.path.join(out, 'relative', L.FOLDER)),
		       rc=rc, location=info.get('location'))
		if info:
			facts = uninstall_and_measure(m, info['location'])
			m.step('relative program folder: its uninstall removes everything', facts.get('folder_gone')
			       and facts.get('entry_gone') and facts.get('hkcu_gone') and facts.get('shortcuts_gone'), **facts)
		# a relative data folder
		rel_app = os.path.join(out, 'relapp', L.FOLDER)
		rc = run_setup(ctx['new'], f'/DIR={rel_app}', r'/DATAROOT=relative data', log=os.path.join(out, 'relative_data.log'),
		               cwd=out)
		got = read_settings(rel_app).get('data_root') if rc == 0 else None
		m.step('relative data folder: refused, or made absolute', rc != 0 or (got and os.path.isabs(got)), rc=rc, data_root=got)
		if rc == 0:
			m.note('a relative /DATAROOT is resolved against the folder Setup was started from, as /DIR is',
			       data_root=got)
			facts = uninstall_and_measure(m, rel_app)
			m.step('relative data folder: its uninstall removes everything', facts.get('folder_gone')
			       and facts.get('entry_gone') and facts.get('hkcu_gone') and facts.get('shortcuts_gone'), **facts)
	finally:
		subprocess.run(['icacls', locked, '/remove:d', user], capture_output=True)


def s_upgrade(m, ctx):
	"""P7/P8/H3: the older Setup, then the newest over it (upgrade), the older again (downgrade), then the newest into
	a second folder (the first install's fate recorded)."""
	if not ctx['old']:
		m.step('an older Setup to upgrade from', False)
		return
	out = os.path.join(m.out, 'p7')
	app, data = os.path.join(out, 'up é', L.FOLDER), os.path.join(out, 'up data')
	os.makedirs(out)
	rc = run_setup(ctx['old'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'old.log'))
	m.step(f'install {ctx["old_version"]}', rc == 0, rc=rc)
	if rc != 0:
		return
	legacy_settings = os.path.join(app, 'app', 'fftcalculator_config.json')     # the earlier layout kept it in app\\
	with open(legacy_settings, encoding='utf-8') as fh:
		cfg = json.load(fh)
	cfg['archive'] = {'enabled': True, 'delete_cdfs': False, 'verify_each_request': True, 'verify_on_launch': False}
	cfg['event_ui'] = {'probes': [1, 3], 'note': 'set by the matrix'}
	cfg['future_setting'] = [1, 2, 3]
	with open(legacy_settings, 'w', encoding='utf-8') as fh:
		json.dump(cfg, fh, indent=1)
	stale = [os.path.join(app, 'app', 'old_removed_module.py'), os.path.join(app, 'app', 'src', 'gone', 'x.py'),
	         os.path.join(app, 'python', 'stale.txt'), os.path.join(app, 'app', '__pycache__', 'old.cpython-312.pyc')]
	for p in stale:
		os.makedirs(os.path.dirname(p), exist_ok=True)
		with open(p, 'w') as fh:
			fh.write('from the older version')
	with open(os.path.join(app, 'notes.txt'), 'w') as fh:
		fh.write("the user's own file")
	rc = run_setup(ctx['new'], f'/DIR={app}', log=os.path.join(out, 'upgrade.log'))
	info = make.installed() or {}
	m.step(f'upgrade to {ctx["new_version"]}: rc 0, entry version', rc == 0 and info.get('version') == ctx['new_version'],
	       rc=rc, version=info.get('version'))
	m.step('upgrade keeps every setting, unknown ones too (the file moved up to the main folder)',
	       os.path.isfile(L.settings_of(app)) and read_settings(app) == cfg)
	m.step('upgrade from the flat layout: python\\, app\\, setup\\ and the launcher gone from the main folder',
	       not any(os.path.exists(os.path.join(app, x)) for x in ('python', 'app', 'setup', 'FFTCalculator.pyw')),
	       top=sorted(os.listdir(app)))
	m.step('upgrade removes the older version\'s stale files', not any(os.path.exists(p) for p in stale),
	       left=[p for p in stale if os.path.exists(p)])
	missing, differ, extra = compare_with_stage(app, True)
	extra = [x for x in extra if not (x.endswith('.pyc') and '__pycache__' in x)]    # bytecode Python wrote at install
	m.step('upgraded files equal the new stage (sha256)', not missing and not differ
	       and set(extra) <= EXTRAS | {'notes.txt'}, missing=missing[:5], differ=differ[:5], extra=extra[:5])
	# The earlier Setup wrote no install ID, and its database folder already held its pydata\\: this Setup uses it but
	# does not take it as its own (2026-12-10), so no uninstall will ever delete it whole.
	m.step("upgrade: the database folder the earlier install chose is kept as it is, used, and not taken (no ID written)",
	       read_settings(app).get('data_root') == fwd(data) and L.install_id() is None and L.id_in(data) is None,
	       data_root=read_settings(app).get('data_root'), registry=L.install_id(), folder=L.id_in(data))
	judge_probe(m, app, launch_probe(m, app, 'p7_upgraded'), 'launch after upgrade')
	cfg = read_settings(app)          # the window saved its own settings (event_ui) when the probe closed it

	# An older build has no downgrade guard (it came later): what it does is recorded, not judged. The 11-25 Setup knows
	# only the flat layout, so it puts its own python\\, app\\, setup\\ and launcher beside program\\.
	rc = run_setup(ctx['old'], f'/DIR={app}', log=os.path.join(out, 'downgrade.log'))
	info = make.installed() or {}
	if rc == 0:
		m.note(f'the {ctx["old_version"]} Setup replaced {ctx["new_version"]} without a question (it predates the '
		       'downgrade guard), adding its flat layout beside program\\', version=info.get('version'),
		       top=sorted(os.listdir(app)))
	rc = run_setup(ctx['new'], f'/DIR={app}', log=os.path.join(out, 'back_up.log'))
	missing, differ, _x = compare_with_stage(app, False)
	m.step('Setup again after that: the flat items gone, the install whole, the settings as they were', rc == 0
	       and not missing and not differ and read_settings(app) == cfg
	       and not any(os.path.exists(os.path.join(app, x)) for x in ('python', 'app', 'setup', 'FFTCalculator.pyw')),
	       rc=rc, top=sorted(os.listdir(app)), missing=missing[:5], differ=differ[:5])
	# The guard in this build: an install marked newer than this Setup.
	with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf'{make.UNINSTALL_KEY}\{make.app_id()}_is1', 0, winreg.KEY_SET_VALUE) as k:
		winreg.SetValueEx(k, 'DisplayVersion', 0, winreg.REG_SZ, '2099.1.1')
	rc = run_setup(ctx['new'], f'/DIR={app}', log=os.path.join(out, 'guard.log'))
	missing, _d, _x = compare_with_stage(app, False)
	with open(os.path.join(out, 'guard.log'), encoding='utf-8', errors='replace') as fh:
		guard_said = 'not replaced without /ALLOWDOWNGRADE' in fh.read()
	m.step('downgrade guard: a silent Setup leaves a newer install alone, and says why in its log', rc != 0
	       and (entry_values() or {}).get('DisplayVersion') == '2099.1.1' and not missing and guard_said, rc=rc)
	rc = run_setup(ctx['new'], f'/DIR={app}', '/ALLOWDOWNGRADE', log=os.path.join(out, 'guard_allowed.log'))
	m.step('downgrade guard: /ALLOWDOWNGRADE lets it through', rc == 0
	       and (entry_values() or {}).get('DisplayVersion') == ctx['new_version'], rc=rc)

	second = os.path.join(out, 'second folder', L.FOLDER)
	rc = run_setup(ctx['new'], f'/DIR={second}', log=os.path.join(out, 'second.log'))
	info = make.installed() or {}
	first_left = os.path.exists(L.prog(app, 'FFTCalculator.pyw'))
	said = refusal_reason(os.path.join(out, 'second.log'))
	m.step('install into a second folder while installed: refused ("already installed"), the first still registered and whole',
	       rc != 0 and first_left and os.path.normcase(info.get('location', '')) == os.path.normcase(app)
	       and not os.path.exists(L.prog(second, 'python')) and 'is already installed in' in said,
	       rc=rc, entry_now=info.get('location'), said=said[:160])
	if rc == 0 and first_left:
		m.finding('installing into a second folder leaves the first install behind with no uninstall entry '
		          '(an orphan: it stays on disk until its unins000.exe is run by hand)', first=app, second=second)
		facts = uninstall_and_measure(m, second)
		m.step('the second install uninstalls', facts.get('folder_gone') and facts.get('entry_gone'), **facts)
		p = subprocess.Popen([os.path.join(app, 'unins000.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'])
		p.wait()
		make.wait_pids([int(k.split()[0]) for k in make.children_of(p.pid)], 600)
		time.sleep(3)
		m.step("the orphan's own uninstaller removes it (leaving the user's notes.txt)",
		       sorted(os.listdir(app)) == ['notes.txt'] if os.path.isdir(app) else False,
		       left=sorted(os.listdir(app)) if os.path.isdir(app) else None)
	else:
		facts = uninstall_and_measure(m, app)
		m.step('uninstall after the upgrades', facts.get('entry_gone'), **facts)


def s_partial(m, ctx):
	"""U5/U6: python\\ deleted by hand, then the whole folder deleted by hand (a stale entry)."""
	out = os.path.join(m.out, 'u5')
	app, data = os.path.join(out, 'partial', L.FOLDER), os.path.join(out, 'data')
	os.makedirs(out)
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'install.log'))
	m.step('install', rc == 0, rc=rc)
	shutil.rmtree(L.prog(app, 'python'))
	facts = uninstall_and_measure(m, app)
	m.step('program\\python\\ deleted by hand: the uninstall still removes everything', facts.get('folder_gone')
	       and facts.get('entry_gone') and facts.get('hkcu_gone') and facts.get('shortcuts_gone'), **facts)

	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'install2.log'))
	shutil.rmtree(app)
	m.step('folder deleted by hand: the entry is now stale', make.installed() is not None)
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'over_stale.log'))
	info = make.installed() or {}
	m.step('Setup over a stale entry installs again', rc == 0 and os.path.exists(L.prog(app, 'FFTCalculator.pyw')),
	       rc=rc, location=info.get('location'))
	shutil.rmtree(app)                                  # stale again, for make uninstall
	import io
	import contextlib
	buf = io.StringIO()
	try:
		with contextlib.redirect_stdout(buf):
			urc = make.t_uninstall([])
		crashed = None
	except Exception:  # noqa: BLE001
		urc, crashed = None, traceback.format_exc()[-600:]
	lnk = L.shortcuts() or {}
	m.step('make uninstall on a stale entry: no traceback; entry, key and shortcuts removed', crashed is None and urc == 0
	       and make.installed() is None and not L.hkcu_exists(r'Software\FFTCalculator') and not any(lnk.values()),
	       rc=urc, said=buf.getvalue().strip()[-400:], crash=crashed)


def s_environment(m, ctx):
	"""P13/P14: a non-ASCII TEMP (as under a user called José), and a PC whose environment points at other Pythons
	and other Qts, both while installing and while running."""
	temp = os.path.join(m.out, 'p13', 'tëmp José 数据')
	os.makedirs(temp)
	venv_scripts = os.path.join(os.path.dirname(make.REPO), '.venv', 'Scripts')
	prefix = os.path.join(m.out, 'p13', 'pycache prefix')
	nowhere = next(f'{d}:' for d in reversed(string.ascii_uppercase[3:]) if not os.path.exists(f'{d}:\\'))
	hostile = dict(os.environ, TEMP=temp, TMP=temp, PYTHONPATH=nowhere + r'\nowhere\pythonpath;' + make.REPO,
	               PYTHONHOME=nowhere + r'\nowhere\home', PYTHONSTARTUP=nowhere + r'\nowhere\startup.py', PYTHONINSPECT='1', PYTHONIOENCODING='bogus',
	               PYTHONUTF8='1', PYTHONNOUSERSITE='', PYTHONOPTIMIZE='2', PYTHONWARNINGS='error', PYTHONDEVMODE='1',
	               PYTHONLEGACYWINDOWSFSENCODING='1', PYTHONPYCACHEPREFIX=prefix, PYTHONVERBOSE='1',
	               QT_PLUGIN_PATH=nowhere + r'\other\qt\plugins',
	               QT_QPA_PLATFORM_PLUGIN_PATH=nowhere + r'\other\qt\platforms', QML2_IMPORT_PATH=nowhere + r'\other\qml',
	               PATH=venv_scripts + ';' + os.environ.get('PATH', ''))
	path_scenario(m, ctx, 'p13', 'p13 env', 'p13 data', env=hostile, probe_env=hostile)
	m.step('nothing written under PYTHONPYCACHEPREFIX', not os.path.exists(prefix) or not os.listdir(prefix))
	stray = [n for n in os.listdir(temp)]
	m.note(f'left in the non-ASCII TEMP by Setup, the app and the uninstaller: {stray[:10]}')


def s_nested(m, ctx):
	"""The program folder inside the database folder: refused since the data folder is used as chosen (Graham,
	2026-12-10), as deleting the database would delete the program with it. The database folder stays as it was."""
	out = os.path.join(m.out, 'p15')
	data = os.path.join(out, 'nest db')
	app = os.path.join(data, 'apps', L.FOLDER)
	os.makedirs(os.path.join(data, 'pydata'))
	with open(os.path.join(data, 'pydata', 'sentinel.txt'), 'w') as fh:
		fh.write('must survive')
	before = L.snapshot(data)
	log = os.path.join(out, 'install.log')
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=log)
	said = refusal_reason(log)
	m.step('program folder inside the database folder: refused ("holds the program\'s folder"), nothing installed',
	       rc != 0 and make.installed() is None and "holds the program's folder" in said, rc=rc, said=said[:160])
	m.step('the database folder as it was', L.snapshot(data) == before, now=sorted(L.snapshot(data))[:10])
	if make.installed():
		ensure_clean(m, out)


def kill_after_files(p, log, n, timeout=300):
	"""Kill Setup `p` (the whole tree) once its log shows `n` files copied. Seconds it took, or None when Setup ended
	first (then the case tested nothing, and says so)."""
	t = time.monotonic()
	while time.monotonic() - t < timeout and p.poll() is None:
		try:
			with open(log, encoding='utf-8', errors='replace') as fh:
				if fh.read().count('Dest filename:') >= n:
					break
		except OSError:
			pass
		time.sleep(0.2)
	if p.poll() is not None:
		return None
	subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)], capture_output=True)
	p.wait()
	time.sleep(2)
	return round(time.monotonic() - t, 1)


def s_killed(m, ctx):
	"""A Setup killed halfway (power cut, Task Manager), through a reinstall and through a first install: Setup again
	must repair it, and the uninstall must leave nothing."""
	out = os.path.join(m.out, 'p16')
	app, data = os.path.join(out, 'killed', L.FOLDER), os.path.join(out, 'killed data')
	os.makedirs(out)
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'install.log'))
	m.step('install', rc == 0, rc=rc)
	log = os.path.join(out, 'killed.log')
	p = subprocess.Popen([ctx['new'], *SILENT, f'/DIR={app}', f'/LOG={log}'])
	secs = kill_after_files(p, log, 3000)               # [InstallDelete] has emptied program\; 3,000 files back
	missing, _d, _x = compare_with_stage(app, False)
	m.step('Setup killed partway through a reinstall (the install now broken)', secs is not None and len(missing) > 1000,
	       seconds=secs, missing=len(missing))
	rc = run_setup(ctx['new'], f'/DIR={app}', log=os.path.join(out, 'repair.log'))
	missing, differ, extra = compare_with_stage(app, False)
	m.step('Setup again over the broken install repairs it', rc == 0 and not missing and not differ, rc=rc,
	       missing=len(missing), extra=[x for x in extra if not x.endswith('.pyc')][:5])
	if rc != 0:
		m.finding('after a Setup was killed mid-reinstall, Setup refuses the folder as "holds other files", so it cannot '
		          'repair it')
	facts = uninstall_and_measure(m, app)
	m.step('uninstall then leaves nothing (no is-*.tmp)', facts.get('folder_gone') and facts.get('entry_gone'), **facts)

	# Killed during the FIRST install: no uninstall entry yet and no launcher (the last file), only part of python\.
	# Setup again into the same folder must recognise its own half-copied files and finish the install.
	first, first_data = os.path.join(out, 'killed first', L.FOLDER), os.path.join(out, 'killed first data')
	log = os.path.join(out, 'killed_first.log')
	p = subprocess.Popen([ctx['new'], *SILENT, f'/DIR={first}', f'/DATAROOT={first_data}', f'/LOG={log}'])
	secs = kill_after_files(p, log, 3000)
	m.step('Setup killed partway through a first install (nothing registered, no launcher)', secs is not None
	       and make.installed() is None and not os.path.exists(L.prog(first, 'FFTCalculator.pyw')), seconds=secs,
	       files=sum(len(f) for _r, _d, f in os.walk(first)))
	log = os.path.join(out, 'repair_first.log')
	rc = run_setup(ctx['new'], f'/DIR={first}', f'/DATAROOT={first_data}', log=log)
	missing, differ, _extra = compare_with_stage(first, False)
	uninstallers = sorted(os.path.basename(u) for u in glob.glob(os.path.join(glob.escape(first), 'unins???.*')))
	m.step('Setup again over a killed first install finishes it, with one uninstaller (unins000)', rc == 0 and not missing
	       and not differ and uninstallers == ['unins000.dat', 'unins000.exe'], rc=rc, missing=len(missing),
	       uninstallers=uninstallers, said=refusal_reason(log)[:160])
	if make.installed():
		facts = uninstall_and_measure(m, first)
		m.step('and its uninstall leaves nothing', facts.get('folder_gone') and facts.get('entry_gone'), **facts)


class _ProcessEntry(ctypes.Structure):
	_fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
	            ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
	            ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD),
	            ('szExeFile', ctypes.c_wchar * 260)]


def child_pids(pid):
	"""Pids of the running processes that `pid` started, from a Toolhelp snapshot: milliseconds, where
	make.children_of asks PowerShell (2.5-5 s in the VM on 2026-12-18, about as long as the whole trimmed uninstall)."""
	k32 = ctypes.WinDLL('kernel32', use_last_error=True)
	k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
	k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
	k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
	k32.CloseHandle.argtypes = [wintypes.HANDLE]
	snap = k32.CreateToolhelp32Snapshot(0x2, 0)                     # TH32CS_SNAPPROCESS
	if not snap or snap == wintypes.HANDLE(-1).value:
		return []
	e = _ProcessEntry()
	e.dwSize = ctypes.sizeof(e)
	out = []
	try:
		ok = k32.Process32FirstW(snap, ctypes.byref(e))
		while ok:
			if e.th32ParentProcessID == pid and e.th32ProcessID != pid:
				out.append(e.th32ProcessID)
			ok = k32.Process32NextW(snap, ctypes.byref(e))
	finally:
		k32.CloseHandle(snap)
	return out


def s_uninstall_killed(m, ctx):
	"""An uninstall killed partway (power cut, Task Manager): Setup again must make the install whole, and after a
	second killed uninstall, running the uninstaller again must finish the job."""
	out = os.path.join(m.out, 'p17')
	app, data = os.path.join(out, 'unkilled', L.FOLDER), os.path.join(out, 'unkilled data')
	os.makedirs(out)

	def count():
		return sum(len(f) for _r, _d, f in os.walk(app))

	def kill_uninstall(label, install_log):
		# Counting every file takes longer than the whole uninstall, so the trigger is 40 files spread along the install
		# order (the Setup log's own list). The trimmed install (about 6,700 files) is gone in a few seconds, so the
		# uninstaller's _unins.tmp copy is found first (a process snapshot, milliseconds: PowerShell took as long as the
		# uninstall, 2026-12-18), and the kill comes as soon as the first of the 40 has stayed gone for 0.2 s. Before
		# deleting anything the uninstaller renames each top-level item and puts it straight back (the in-use check,
		# CanRename in FFTCalculator.iss), so a sample missing for an instant is not yet deleted: on 2026-12-19 both kills
		# fired on that blink, with all 6,729 files still there.
		with open(install_log, encoding='utf-8', errors='replace') as fh:
			dests = [ln.split('Dest filename: ', 1)[1].strip() for ln in fh if 'Dest filename: ' in ln]
		samples = dests[::max(1, len(dests) // 40)]
		total = count()
		# unins000.exe waits for its _unins.tmp copy until the end, so it is not waited for: the files are watched while
		# it runs, and then the whole tree dies at once, as in a power cut.
		p = subprocess.Popen([make.installed()['uninstall'], '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'])
		t = time.monotonic()
		kids = []
		while time.monotonic() - t < 120 and p.poll() is None and not kids:
			kids = child_pids(p.pid)                                    # the _unins.tmp copy doing the work
			time.sleep(0.01)
		found_s = round(time.monotonic() - t, 2)
		missing_since, blinks = {}, 0                                     # sample -> when it was first seen missing
		while time.monotonic() - t < 120 and p.poll() is None:
			now = time.monotonic()
			for x in samples:
				if os.path.exists(x):
					blinks += missing_since.pop(x, None) is not None        # missing, then back: the rename probe
				else:
					missing_since.setdefault(x, now)
			if any(now - s >= 0.2 for s in missing_since.values()):
				break
			time.sleep(0.02)
		alive = p.poll() is None
		gone_at_kill = sum(not os.path.exists(x) for x in samples)
		subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)], capture_output=True)
		p.wait()
		make.wait_pids(kids, 60)
		time.sleep(2)
		left = count()
		# The uninstall log must be left too: Inno deletes unins000.dat just before unins000.exe, and a lone unins000.exe
		# cannot run again (exit 1, 2026-12-18), so a kill that late tests nothing of the recovery and fails here.
		dat_left = os.path.exists(os.path.join(app, 'unins000.dat'))
		m.step(f'{label}: uninstall killed partway (some files gone, some left, the uninstall log among them)',
		       alive and bool(kids) and 0 < left < total and dat_left,
		       total=total, left=left, unins000_dat_left=dat_left, kids=kids, copy_found_after_s=found_s, samples=len(samples),
		       samples_gone_at_kill=gone_at_kill, samples_back_after_missing=blinks, seconds=round(time.monotonic() - t, 2),
		       still_registered=make.installed() is not None,
		       unins000_left=os.path.exists(os.path.join(app, 'unins000.exe')))

	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'install.log'))
	m.step('install', rc == 0, rc=rc)
	if rc != 0:
		return
	kill_uninstall('first', os.path.join(out, 'install.log'))
	log = os.path.join(out, 'repair.log')
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=log)
	missing, differ, _x = compare_with_stage(app, False)
	m.step('Setup again over a half-uninstalled install makes it whole', rc == 0 and not missing and not differ,
	       rc=rc, missing=len(missing), said=refusal_reason(log)[:160])
	if rc != 0:
		return
	kill_uninstall('second', log)
	info, u = make.installed(), os.path.join(app, 'unins000.exe')
	how = ('the registered uninstaller, run again,' if info else
	       'unins000.exe from the folder, run again,' if os.path.exists(u) else 'nothing left to run, and the killed one')
	if info:
		facts = uninstall_and_measure(m, app)
	else:
		if os.path.exists(u):
			p = subprocess.Popen([u, '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'])
			p.wait()
			make.wait_pids([int(k.split()[0]) for k in make.children_of(p.pid)], 600)
			time.sleep(3)
		facts = gone_facts(app)
	m.step(f'after a second killed uninstall: {how} finishes the job', facts.get('folder_gone')
	       and facts.get('entry_gone') and facts.get('hkcu_gone') and facts.get('shortcuts_gone'), how=how, **facts)


def s_corrupt_log(m, ctx):
	"""A damaged uninstall log (unins000.dat), truncated or with its header overwritten: the uninstaller refuses it and
	removes nothing; Setup again must leave a log the uninstaller can use (one uninstaller, unins000), and the
	uninstall must then remove everything."""
	out = os.path.join(m.out, 'p18')
	os.makedirs(out)
	for label in ('truncated', 'header overwritten'):
		app, data = os.path.join(out, label, L.FOLDER), os.path.join(out, label + ' data')
		rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, f'{label} install.log'))
		m.step(f'{label}: install', rc == 0, rc=rc)
		if rc != 0:
			continue
		with open(os.path.join(app, 'unins000.dat'), 'r+b') as fh:
			if label == 'truncated':
				fh.truncate(1000)
			else:
				fh.write(b'\0' * 64)
		ulog = os.path.join(out, f'{label} refused uninstall.log')
		p = subprocess.Popen([os.path.join(app, 'unins000.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/LOG={ulog}'])
		rc_u = p.wait()
		make.wait_pids([int(k.split()[0]) for k in make.children_of(p.pid)], 120)
		time.sleep(2)
		said = refusal_reason(ulog)
		missing, _d, _x = compare_with_stage(app, False)
		# A truncated log is refused by the uninstaller's copy, which logs "... file is corrupted. Cannot uninstall". A
		# log whose header is not Inno's is refused by unins000.exe itself, before the copy that writes /LOG starts
		# (build 15 and 16: no log at all), so there the refusal shows only in its exit code.
		refused = 'Cannot uninstall' in said or (not os.path.exists(ulog) and rc_u not in (0, None))
		m.step(f'{label}: the uninstaller refuses the damaged log (logged "Cannot uninstall", or exits non-zero before '
		       'logging) and removes nothing', refused and make.installed() is not None and not missing,
		       rc=rc_u, log_written=os.path.exists(ulog), said=said[:160], missing=len(missing))
		rc = run_setup(ctx['new'], f'/DIR={app}', log=os.path.join(out, f'{label} repair.log'))
		uninstallers = sorted(os.path.basename(u) for u in glob.glob(os.path.join(glob.escape(app), 'unins???.*')))
		m.step(f'{label}: Setup again leaves one uninstaller (unins000)', rc == 0
		       and uninstallers == ['unins000.dat', 'unins000.exe'], rc=rc, uninstallers=uninstallers)
		facts = uninstall_and_measure(m, app)
		m.step(f'{label}: then the uninstall removes everything', facts.get('folder_gone') and facts.get('entry_gone')
		       and facts.get('hkcu_gone') and facts.get('shortcuts_gone'), **facts)


def s_layout(m, ctx):
	"""Graham's layout (2026-11-30): the program always in a folder named THEMIS-FFT-CALCULATOR, on any drive; the
	database optional, by default the main folder's data\\; the README behind a checkbox; the uninstaller keeps the
	database unless told (/DELETEDATABASE silently), and then deletes only the app's own items in it."""
	out = os.path.join(m.out, 'p19')
	os.makedirs(out)
	quiet = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART']
	no_readme, readme = '/MERGETASKS=!desktopicon,!readme', '/MERGETASKS=!desktopicon,readme'
	chosen = os.path.join(out, 'Some Folder')
	app = os.path.join(chosen, L.FOLDER)
	db = os.path.join(app, 'data')

	def location():
		return os.path.normcase((make.installed() or {}).get('location', '').rstrip('\\'))

	def uninstall(*extra):
		copies = uninstaller_copies()
		rc, fin, _kids = make.run_uninstaller(make.installed(), silent=True, timeout=600, extra=extra)
		facts = gone_facts(app)
		facts['rc'], facts['finished'], facts['uninstaller_copy_gone'] = rc, fin, uninstaller_copy_gone(copies)
		return facts

	# A folder called anything else: the name is added. No /DATAROOT and nothing remembered: the database is its data\.
	rc = run_setup(ctx['new'], *quiet, no_readme, f'/DIR={chosen}', log=os.path.join(out, 'named.log'), silent=False)
	cfg = read_settings(app) if rc == 0 else {}
	m.step('a folder named otherwise: installed into <it>\\THEMIS-FFT-CALCULATOR', rc == 0
		   and location() == os.path.normcase(app) and os.path.isfile(L.prog(app, 'FFTCalculator.pyw')),
		   rc=rc, location=(make.installed() or {}).get('location'))
	if rc != 0:
		return
	m.step('no database folder given: the main folder\'s data\\, with its pydata, in the settings and the registry',
		   cfg.get('data_root') == fwd(db) and cfg.get('cdf_dir') == fwd(db) + '/pydata'
		   and os.path.isdir(os.path.join(db, 'pydata')) and data_root_value() == fwd(db),
		   got=[cfg.get('data_root'), cfg.get('cdf_dir'), data_root_value()])
	m.step('README box unticked: no README', not os.path.exists(os.path.join(app, 'README.md')))
	rc = run_setup(ctx['new'], *quiet, readme, f'/DIR={app}', log=os.path.join(out, 'readme_on.log'), silent=False)
	ok, facts = readme_facts(app)
	m.step("README box ticked on a reinstall: the repo's README in the main folder, byte for byte the build's copy",
	       rc == 0 and ok, rc=rc, **facts)
	rc = run_setup(ctx['new'], *quiet, no_readme, f'/DIR={app}', log=os.path.join(out, 'readme_off.log'), silent=False)
	m.step('README box unticked on a reinstall: the README goes', rc == 0 and not os.path.exists(os.path.join(app, 'README.md')),
	       rc=rc)
	rc = run_setup(ctx['new'], f'/DIR={app}', log=os.path.join(out, 'readme_remembered.log'))
	m.step('a reinstall with no task switches keeps the last choice (Inno remembers the boxes): still no README',
	       rc == 0 and not os.path.exists(os.path.join(app, 'README.md')), rc=rc)
	judge_probe(m, app, launch_probe(m, app, 'p19'), 'launch')

	# Uninstall, silently, without /DELETEDATABASE: the database inside the main folder stays, nothing else does.
	with open(os.path.join(db, 'pydata', 'sentinel.txt'), 'w') as fh:
		fh.write('must survive')
	before = L.snapshot(db)
	facts = uninstall()
	m.step('uninstall: the program, settings, tmp\\, cache\\ and the entry go; the database in data\\ stays untouched',
		   facts.get('entry_gone') and facts.get('hkcu_gone') and facts.get('shortcuts_gone') and facts.get('no_process')
		   and sorted(os.listdir(app)) == ['data'] and L.snapshot(db) == before, left=sorted(os.listdir(app)), **facts)
	m.step("uninstall: the uninstaller's own copy in Windows' temp folder is cleaned up", facts.get('uninstaller_copy_gone'))
	# Setup again into the folder that now holds only the database: accepted, and the database is found again. The
	# uninstall took the registry's install ID, so this install has a new one and writes it into the database folder
	# (19e: a database takes the ID of the install that uses it); every other file in it stays untouched.
	rc = run_setup(ctx['new'], f'/DIR={app}', log=os.path.join(out, 'over_kept.log'))
	after = L.snapshot(db)
	m.step("Setup again over a kept database: accepted, settings point at it, its files untouched, this install's ID "
		   "in it", rc == 0 and read_settings(app).get('data_root') == fwd(db)
		   and {k: v for k, v in after.items() if k != L.ID_FILE} == {k: v for k, v in before.items() if k != L.ID_FILE}
		   and bool(L.install_id()) and L.id_in(db) == L.install_id(), rc=rc,
		   said=refusal_reason(os.path.join(out, 'over_kept.log'))[:160],
		   changed=sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k)))
	facts = uninstall('/DELETEDATABASE')
	m.step('uninstall /DELETEDATABASE with the database inside: the whole folder goes', facts.get('folder_gone')
		   and facts.get('entry_gone') and not os.path.exists(chosen + os.sep + L.FOLDER), left=facts.get('left_in_folder'))

	# A database folder chosen elsewhere is used exactly as chosen (Graham, 2026-12-10), with this install's ID in it,
	# and /DELETEDATABASE takes that folder whole (Graham, 2026-12-09: "All files in the DB folder, including the
	# corrupted.txt should also be deleted"): a file the user put in it later, a read-only corrupted.txt, a path past
	# 260 characters; what lies beside it stays. The folder above it, holding the user's file, is refused.
	other = os.path.join(out, 'database elsewhere')
	odb = os.path.join(other, 'fft db')
	os.makedirs(other)
	with open(os.path.join(other, 'beside.txt'), 'w') as fh:
		fh.write("the user's own, beside the database folder")
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={other}', log=os.path.join(out, 'elsewhere_refused.log'))
	said = refusal_reason(os.path.join(out, 'elsewhere_refused.log'))
	m.step("a database folder holding the user's own file: refused, the file untouched", rc != 0
	       and make.installed() is None and 'already holds other files' in said
	       and sorted(os.listdir(other)) == ['beside.txt'], rc=rc, said=said[:160])
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={odb}', log=os.path.join(out, 'elsewhere.log'))
	m.step('a new database folder chosen elsewhere: used as given; settings, registry and ID agree',
		   rc == 0 and read_settings(app).get('data_root') == fwd(odb) and data_root_value() == fwd(odb)
		   and bool(L.install_id()) and L.id_in(odb) == L.install_id(), rc=rc,
		   data_root=read_settings(app).get('data_root') if rc == 0 else None, registry=data_root_value())
	if rc != 0:
		return
	with open(os.path.join(odb, 'my notes.txt'), 'w') as fh:
		fh.write("the user's own, in the database folder")
	os.makedirs(os.path.join(odb, '.serialized', 'x'))
	ro = os.path.join(odb, 'corrupted.txt')
	open(ro, 'w').close()
	os.chmod(ro, stat.S_IREAD)
	deep = '\\\\?\\' + os.path.join(odb, 'pydata', *(['d' * 60] * 4), 'deep.cdf')
	os.makedirs(os.path.dirname(deep))
	with open(deep, 'w') as fh:
		fh.write('past 260 characters')
	facts = uninstall('/DELETEDATABASE')
	m.step('uninstall /DELETEDATABASE: the database folder goes whole (the user\'s file in it, a read-only '
		   f'corrupted.txt, a path of {len(deep) - 4} characters); what is beside it stays',
		   facts.get('rc') == 0 and facts.get('folder_gone') and not os.path.exists(odb)
		   and sorted(os.listdir(other)) == ['beside.txt'],
		   left=sorted(os.listdir(odb)) if os.path.isdir(odb) else None, beside=sorted(os.listdir(other)), **facts)

	# A whole drive (a substituted letter, a folder of this run): the program goes into <drive>\THEMIS-FFT-CALCULATOR.
	letter = next((f'{d}:' for d in reversed(string.ascii_uppercase[3:]) if not os.path.exists(f'{d}:\\')), None)
	root = os.path.join(out, 'a whole drive')
	os.makedirs(root)
	if letter and subprocess.run(['subst', letter, root], capture_output=True).returncode == 0:
		try:
			rc = run_setup(ctx['new'], f'/DIR={letter}\\', log=os.path.join(out, 'drive_root.log'))
			m.step(f'a whole drive ({letter}\\): installed into {letter}\\THEMIS-FFT-CALCULATOR', rc == 0
				   and location() == os.path.normcase(f'{letter}\\{L.FOLDER}')
				   and os.path.isfile(L.prog(os.path.join(root, L.FOLDER), 'FFTCalculator.pyw')), rc=rc, location=location())
			if make.installed():
				facts = uninstall('/DELETEDATABASE')
				m.step('and it uninstalls, leaving the drive as it was', facts.get('entry_gone') and os.listdir(root) == [],
					   left=os.listdir(root))
		finally:
			ensure_clean(m, out)
			subprocess.run(['subst', letter, '/d'], capture_output=True)
	else:
		m.note('no free drive letter to substitute: the whole-drive case was not run')


def hold(path, how='file'):
	"""Another process holding path: a file open ('file'), a folder as its working folder ('cwd'), or an sqlite3
	connection to a database ('sqlite', as a database browser would). Returns it; release(p) lets go."""
	code = {'file': f'import sys; f = open({path!r}, "rb"); print("held", flush=True); sys.stdin.read()',
	        'sqlite': (f'import sqlite3, sys; c = sqlite3.connect({path!r}); '
	                   'c.execute("select count(*) from sqlite_master").fetchall(); print("held", flush=True); sys.stdin.read()'),
	        'cwd': 'import sys; print("held", flush=True); sys.stdin.read()'}[how]
	p = subprocess.Popen([sys.executable, '-I', '-c', code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
	                     cwd=path if how == 'cwd' else None)
	p.stdout.readline()
	return p


def release(p):
	p.stdin.close()
	p.wait(60)
	time.sleep(1)


def s_held(m, ctx):
	"""A file held open by another program (Graham, 2026-12-09: "throw an error pop up explaining what has happened and
	what you can tell is the reason ... Same thing with the archive"): Setup and the uninstaller refuse, change nothing,
	and name the file and the program; once it is let go they work. And the install ID: kept through a reinstall, and a
	database folder without it is kept by /DELETEDATABASE."""
	out = os.path.join(m.out, 'p20')
	app, chosen = os.path.join(out, 'held é', L.FOLDER), os.path.join(out, 'held data')
	db = L.db_folder(chosen)
	os.makedirs(out)
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={chosen}', log=os.path.join(out, 'install.log'))
	m.step('install', rc == 0, rc=rc)
	if rc != 0:
		return
	first = L.install_id()
	rc = run_setup(ctx['new'], f'/DIR={app}', log=os.path.join(out, 'reinstall.log'))
	m.step('a reinstall keeps the install ID, in the registry and the database folder', rc == 0 and bool(first)
	       and L.install_id() == first and L.id_in(db) == first, rc=rc, before=first, after=L.install_id())

	def uninstall_refused(label, want, *extra):
		before = (L.snapshot(app), L.snapshot(db))
		log = uninstall_log(m)
		rc, _fin, _kids = make.run_uninstaller(make.installed(), silent=True, timeout=600, extra=(f'/LOG={log}', *extra))
		said = refusal_reason(log)
		m.step(f'{label}: the uninstall refuses (rc not 0), still registered, nothing changed; the reason names '
		       + ' and '.join(f'"{w}"' for w in want), rc not in (0, None) and make.installed() is not None
		       and (L.snapshot(app), L.snapshot(db)) == before and all(w in said for w in want), rc=rc, said=said[:400])

	# A file in tmp\ held open by another program.
	held = os.path.join(app, 'tmp', 'held by another program.txt')
	os.makedirs(os.path.dirname(held), exist_ok=True)
	with open(held, 'w') as fh:
		fh.write('x')
	p = hold(held)
	try:
		uninstall_refused('a file in tmp\\ held open', [held, 'is open in', 'Python (process'])
	finally:
		release(p)
	# A folder that is another program's working folder.
	cwd = os.path.join(app, 'cache', 'somebody works here')
	os.makedirs(cwd, exist_ok=True)
	p = hold(cwd, 'cwd')
	try:
		uninstall_refused("a folder in cache\\ that is a program's working folder", [cwd, 'working folder'])
	finally:
		release(p)
	# Setup over the install while a file of program\ is held: refused at its start (InitializeSetup, exit code 1);
	# PrepareToInstall checks again before the first file (exit code 7), for a file held after the start.
	py = L.prog(app, 'app', 'event_ui.py')
	p = hold(py)
	try:
		log = os.path.join(out, 'setup_held.log')
		missing_before = compare_with_stage(app, False)[0]
		rc = run_setup(ctx['new'], f'/DIR={app}', log=log)
		said = refusal_reason(log)
		m.step('Setup with a file of program\\ held open: refused (rc 1, before the wizard), the install whole, the '
		       'reason names the file and the program', rc == 1 and compare_with_stage(app, False)[0] == missing_before
		       and py in said and 'Python (process' in said, rc=rc, said=said[:400])
	finally:
		release(p)
	# The archive held by another program (a database browser): /DELETEDATABASE refuses; a plain uninstall would not
	# touch it, so only the database's own delete waits for it.
	archive = os.path.join(db, 'pydata', 'mms_preprocessed.sqlite')
	import sqlite3
	con = sqlite3.connect(archive)
	con.execute('create table if not exists t (x)')
	con.commit()
	con.close()
	p = hold(archive, 'sqlite')
	try:
		uninstall_refused('the archive held by another program, /DELETEDATABASE',
		                  ["The database's archive", archive, 'is open in'], '/DELETEDATABASE')
	finally:
		release(p)
	# A database folder that does not hold this install's ID (another install's, or a drive that now has its letter):
	# /DELETEDATABASE keeps it, and says why in the log.
	with open(os.path.join(db, L.ID_FILE), 'w') as fh:
		fh.write('0' * 32)
	before = L.snapshot(db)
	log = uninstall_log(m)
	rc, _fin, _kids = make.run_uninstaller(make.installed(), silent=True, timeout=600, extra=(f'/LOG={log}', '/DELETEDATABASE'))
	with open(log, encoding='utf-8', errors='replace') as fh:
		said = "does not hold this install's ID" in fh.read()
	m.step("a database folder with another ID: /DELETEDATABASE uninstalls the program and keeps the database, saying why",
	       rc == 0 and make.installed() is None and L.snapshot(db) == before and said, rc=rc, logged=said)
	# Installed again over it: the folder takes this install's ID, and /DELETEDATABASE then deletes it.
	rc = run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={db}', log=os.path.join(out, 'again.log'))
	m.step("installed again over that database: it takes this install's ID", rc == 0 and bool(L.install_id())
	       and L.id_in(db) == L.install_id() and L.install_id() != '0' * 32, rc=rc)
	facts = uninstall_and_measure(m, app, extra=('/DELETEDATABASE',))
	m.step('/DELETEDATABASE then deletes the database folder whole', facts.get('rc') == 0 and facts.get('folder_gone')
	       and not os.path.exists(db) and os.path.isdir(out), **facts)


SILENT_SCENARIOS = {'static': s_static, 'baseline': s_baseline, 'unicode': s_unicode, 'punctuation': s_punctuation,
                    'percent': s_percent, 'long_path': s_long_path, 'refusals': s_refusals, 'upgrade': s_upgrade,
                    'partial': s_partial, 'environment': s_environment, 'nested': s_nested,
                    'killed': s_killed, 'uninstall_killed': s_uninstall_killed, 'corrupt_log': s_corrupt_log,
                    'layout': s_layout, 'held': s_held}


# --------------------------------------------------------------------------------------------------- main

def main(argv=()):
	"""Under the install-test lock (test_lock.py): a leftover test copy is uninstalled first, the real install is set
	aside and put back afterwards from the newest Setup without a test failure, and the results go in the ledger."""
	sess = test_lock.Session('make check-all')
	refusal = sess.start()
	if refusal:
		print(refusal)
		return 1
	try:
		return _main(argv, sess)
	finally:
		sess.finish()


def _main(argv, sess):
	ap = argparse.ArgumentParser()
	ap.add_argument('--only', default='')
	ap.add_argument('--visible', action='store_true', help='also the scenarios that show windows (visible.py)')
	args = ap.parse_args(argv)
	old, new = setups()
	refusal = L.why_not_now()
	if refusal:
		print(refusal)
		return 1
	out = os.path.normpath(os.path.join(make.BUILD_ROOT, 'tests', 'matrix_' + datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S')))
	os.makedirs(os.path.join(out, 'tmp'))
	global SAFE_ROOT
	SAFE_ROOT = out
	os.environ['TEMP'] = os.environ['TMP'] = os.path.join(out, 'tmp')
	os.environ.pop('TMPDIR', None)
	# Programs started from here inherit this: no "System Error" box when one cannot load a DLL, no crash dialog.
	ctypes.WinDLL('kernel32').SetErrorMode(0x0001 | 0x0002 | 0x8000)
	m = Matrix(out)
	with open(os.path.join(make.BUILD_ROOT, 'build_report.json'), encoding='utf-8') as fh:
		rep = json.load(fh)
	ctx = {'old': old, 'new': new, 'new_version': make.setup_version(new),
	       'old_version': make.setup_version(old) if old else None,
	       'longest_rel': len(rep['longest_path']['relative']), 'guarded_before': guarded_state(),
	       'footprint_before': footprint()}
	if rep.get('version') != ctx['new_version']:
		print(f'The stage is from build {rep.get("version")}, the newest Setup is {ctx["new_version"]}: run make installer.')
		return 1
	global ENV_START
	ENV_START = ctx['env_before'] = environment()
	chosen = [s for s in args.only.split(',') if s] or list(SILENT_SCENARIOS)
	scenarios = [(n, SILENT_SCENARIOS[n]) for n in chosen if n in SILENT_SCENARIOS]
	if args.visible:
		from checks import visible
		scenarios += [(n, f) for n, f in visible.SCENARIOS.items() if not args.only or n in chosen]
	print(f'make check-all: {os.path.basename(new)} (older: {os.path.basename(old) if old else "none"}) -> {out}', flush=True)
	dog = Watchdog([out, os.path.join(make.BUILD_ROOT, 'output')])
	L.user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
	dog.start()
	t_all = time.monotonic()
	for name, fn in scenarios:
		m.scenario = name
		print(f'\n== {name}: {(fn.__doc__ or "").strip().splitlines()[0]}', flush=True)
		# A scenario starts only on a clean PC: one run on an earlier scenario's leftovers would pass or fail for them.
		# (Upgrades and reinstalls put their earlier version in place themselves, inside the scenario.)
		left = leftovers(out)
		m.step('clean before it starts: nothing installed or registered, no FFTCalculator key, shortcut or program file, '
		       'the global environment (PATH included) as at the run\'s start' + ('' if not left else
		       ' -- NOT clean, so the scenario did not run'), not left, **left)
		if left:
			m.save(setup=new, older=old)
			continue
		ENV_SEEN.clear()
		t = time.monotonic()
		shown, consoles = len(dog.seen), len(dog.consoles)
		silent = name in SILENT_SCENARIOS
		try:
			if not silent:
				dog.stop.set()                                     # the visible scenarios show windows on purpose
			fn(m, ctx)
		except Exception:  # noqa: BLE001 -- a crash is a failed step, and the next scenario still runs
			m.step('ran to the end', False, error=traceback.format_exc()[-2500:])
		finally:
			if name != 'static':
				at_end = env_changes(ENV_START, environment())     # before the cleanup: what is still installed
				ensure_clean(m, out)
				m.step('Anti: no install changed the global environment, PATH included (Setup writes none)',
				       not ENV_SEEN and not at_end, by_setup_runs=ENV_SEEN[:5], at_scenario_end=at_end)
				undone = env_changes(ENV_START, environment())
				m.step('the global environment (user and machine, PATH included) as at the run\'s start once uninstalled',
				       not undone, changed=undone)
			if silent:
				m.step('Anti: nothing appeared on screen (watchdog)', len(dog.seen) == shown, windows=dog.seen[shown:])
				m.step('Anti: no console or Terminal window appeared (the hidden settings step and uninstaller cleanup)',
				       len(dog.consoles) == consoles, windows=dog.consoles[consoles:])
				if dog.hidden:
					m.note('windows flagged visible but with no area on screen (not shown; left alone)', windows=dog.hidden[:5])
					dog.hidden = []
			m.note(f'took {time.monotonic() - t:.0f} s')
			m.save(setup=new, older=old)
	m.scenario = 'footprint'
	after = footprint()
	before = ctx['footprint_before']
	aside, refused = windows_own(before, after)
	if aside['environment'] or aside['folders']:
		m.note("set aside as Windows' own (its first-run setup of the profile, made while the tests ran)",
		       environment=aside['environment'], folders=sorted(aside['folders'].values()))
	m.step('Anti: nothing of FFTCalculator in what Windows added meanwhile (OneDrive, Comms)', not refused, found=refused)

	def keys_of(fp):
		k = dict(fp['keys'])
		k['Environment'] = {n: v for n, v in (k.get('Environment') or {}).items() if n not in aside['environment']}
		return k
	m.step("Anti: Python, file-type and Environment keys the same as before the run (Windows' OneDrive value aside)",
	       keys_of(after) == keys_of(before),
	       changed={s: [before['keys'].get(s), after['keys'].get(s)] for s in after['keys']
	                if keys_of(after)[s] != keys_of(before)[s]})
	new_mentions = sorted(set(after['hkcu_mentions']) - set(before['hkcu_mentions']))
	# Ours: our own keys. Windows' records of the installs (AppListBackup: an entry per install, update and uninstall of
	# any app; MuiCache, UserAssist) belong to Windows and stay, as for every program.
	key_of = lambda x: x.split(']')[0].lower()
	ours = [x for x in new_mentions if key_of(x).endswith((r'\software\fftcalculator', f'\\uninstall\\{make.app_id().lower()}_is1'))
	        or '\\software\\fftcalculator\\' in key_of(x)]
	m.step('Anti: no FFTCalculator key or uninstall entry left in HKCU', not ours, ours=ours[:10])
	if new_mentions:
		m.note('new HKCU lines naming FFTCalculator (Windows\' own records of programs run)', lines=new_mentions[:15])
	grown = footprint_grown(before, after)
	windows = set(aside['folders'])
	old_left = ctx.get('old_left') or {}
	by_old = {k: [n for n in v if n in old_left.get(k, []) and (k, n) not in windows] for k, v in grown.items()}
	if any(by_old.values()):
		m.note(f'left by the older version ({ctx["old_version"]}), added by its install and first start in "running" '
		       '(not by this version)', items={k: v for k, v in by_old.items() if v})
	unexplained = {k: [n for n in v if (k, n) not in windows and n not in by_old[k]] for k, v in grown.items()}
	m.step("Anti: nothing new at the top of the profile folders, Programs or the real TEMP (Windows' own and the older "
	       "version's set aside, noted above)", not any(unexplained.values()),
	       new={k: v for k, v in unexplained.items() if v})
	m.scenario = 'guarded'
	g = guarded_state()
	m.step("Anti: Graham's archive, his data folder and the venv unchanged", g == ctx['guarded_before'],
	       before=ctx['guarded_before'], after=g)
	m.save(setup=new, older=old, seconds=round(time.monotonic() - t_all, 1))
	sess.results = ('check-all', new, m.steps, test_lock.matrix_scenario, os.path.join(out, 'report.json'))
	n = sum(s['ok'] for s in m.steps)
	findings = [x for x in m.notes if 'finding' in x]
	print(f'\nmake check-all: {n} of {len(m.steps)} steps passed, {len(findings)} finding(s), '
	      f'{time.monotonic() - t_all:.0f} s; report: {os.path.join(out, "report.json")}')
	for f in findings:
		print('  FINDING ' + f['finding'])
	return 0 if n == len(m.steps) else 1


if __name__ == '__main__':
	sys.exit(main(sys.argv[1:]))
