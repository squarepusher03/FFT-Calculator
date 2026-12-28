"""The app suite's harness: one isolated FFTCalculator session per run, beside the install under test.

The suite runs in the test VM on the installed app (apptest.py --app <install>\\program\\app). Before any app
module is imported (they read the settings file at import), this:
  * makes the session folder (APPTEST_ROOT, or a new temp folder): data/ is the app's data_root, data/pydata its
    CDF folder, out/ where requests are saved, temp/ the temp folder of every process the suite starts
  * writes the session's own settings file and points FFTCALCULATOR_CONFIG at it, so the install's own settings file
    is never read or written
  * fences the install (APPTEST_INSTALL: no write there, its settings file not even read), shuts out the network
    but loopback, and starts the fake CDAWeb on 127.0.0.1; every process the app starts inherits all of it through
    the environment (_site/sitecustomize.py)
At the end, any refusal the guard logged (even one the app swallowed) and any file of the install that appeared,
changed or vanished fails the session.
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta

import apptest

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.environ.get('APPTEST_APP') or os.path.dirname(HERE)        # the app's modules (program\\app)
INSTALL = os.environ.get('APPTEST_INSTALL') or PROJECT                  # the whole install: fenced, must not change


def _under(path, folder):
	path, folder = (os.path.normcase(os.path.realpath(p)) for p in (path, folder))
	return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


# ---------------------------------------------------------------------------- before any app import

ROOT = os.environ.get('APPTEST_ROOT') or tempfile.mkdtemp(prefix='fftcalculator-app-tests-')
if _under(ROOT, INSTALL):
	raise SystemExit(f'the session folder {ROOT} is inside the install under test {INSTALL}')
os.makedirs(ROOT, exist_ok=True)
DATA_ROOT = os.path.join(ROOT, 'data')
CDF_DIR = os.path.join(DATA_ROOT, 'pydata')
OUT = os.path.join(ROOT, 'out')
TEMP = os.path.join(ROOT, 'temp')
BASETEMP = os.path.join(ROOT, 't')
CONFIG = os.path.join(ROOT, 'fftcalculator_config.json')
GUARD_LOG = os.path.join(ROOT, 'guard.log')
PYC_LOG = os.path.join(ROOT, 'pyc_written.log')
for d in (DATA_ROOT, CDF_DIR, OUT, TEMP, BASETEMP):
	os.makedirs(d, exist_ok=True)
REAL_CONFIGS = [os.path.join(INSTALL, 'fftcalculator_config.json'), os.path.join(PROJECT, 'fftcalculator_config.json'),
                os.path.join(os.path.dirname(PROJECT), 'fftcalculator_config.json')]

BASE_SETTINGS = {
	'version': 1, 'data_root': DATA_ROOT, 'cdf_dir': CDF_DIR,
	'download': {'source': 'cdaweb', 'concurrent': 4},
	'archive': {'enabled': False, 'delete_cdfs': True, 'verify_each_request': False, 'verify_on_launch': False},
	'post_verify': {'enabled': False, 'max_staged_gb': 1},
	'event_ui': {},
}
with open(CONFIG, 'w', encoding='utf-8') as fh:
	json.dump(BASE_SETTINGS, fh, indent=1)

# The environment the shipped app runs in: the installed launcher's own prepare_environment (FFTCalculator.pyw, beside
# program\\app), which clears PYTHON*/Qt variables left by other programs, tells Qt where its plugins are (in Unicode:
# Qt's own lookup fails under a CJK folder), and puts temporary files in the install's tmp\\ and library caches in
# its cache\\. Then the session's own settings file instead of the install's.
LAUNCHER = os.path.join(os.path.dirname(PROJECT), 'FFTCalculator.pyw')
APP_WRITABLE = []
if os.path.isfile(LAUNCHER):
	import importlib.util
	sys.dont_write_bytecode = True
	_spec = importlib.util.spec_from_file_location('fftcalculator_launcher', LAUNCHER)
	_launcher = importlib.util.module_from_spec(_spec)
	_spec.loader.exec_module(_launcher)                    # its body runs only under __main__: this defines, no more
	_launcher.prepare_environment(os.path.dirname(LAUNCHER))
	APP_WRITABLE = [os.path.join(INSTALL, 'tmp'), os.path.join(INSTALL, 'cache')]
else:                                                     # no launcher (the source tree): keep it all in the session
	os.environ['MPLCONFIGDIR'] = os.path.join(ROOT, 'matplotlib')
	for var in ('TEMP', 'TMP', 'TMPDIR'):
		os.environ[var] = TEMP
tempfile.tempdir = None
os.environ['FFTCALCULATOR_CONFIG'] = CONFIG
os.environ['FFTCALCULATOR_TEST_GUARD_LOG'] = GUARD_LOG
os.environ['FFTCALCULATOR_TEST_PYC_LOG'] = PYC_LOG
CHILD_LOGS = os.path.join(ROOT, 'children')
os.environ['APPTEST_CHILD_LOGS'] = CHILD_LOGS
os.environ['APPTEST_APP'] = PROJECT
os.environ['APPTEST_INSTALL'] = INSTALL
os.environ['APPTEST_FENCE'] = INSTALL
os.environ['APPTEST_FENCE_ALLOW'] = os.pathsep.join(APP_WRITABLE)
os.environ['APPTEST_REAL_CONFIGS'] = os.pathsep.join(REAL_CONFIGS)
os.environ['MPLBACKEND'] = 'Agg'
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
if os.name != 'nt':
	os.environ['XDG_RUNTIME_DIR'] = os.path.join(ROOT, 'xdg')
	os.makedirs(os.environ['XDG_RUNTIME_DIR'], mode=0o700, exist_ok=True)
sys.dont_write_bytecode = True
for p in (PROJECT, HERE):
	if p not in sys.path:
		sys.path.insert(0, p)

import guard  # noqa: E402
import fakecdaweb  # noqa: E402

FAKE = fakecdaweb.FakeCdaweb(os.path.join(ROOT, 'cdaweb'))
os.environ['FFTCALCULATOR_TEST_CDAWEB'] = FAKE.url
guard.install()

import mmsdata  # noqa: E402


# ---------------------------------------------------------------------------- the install must not change

def _tree(skip=()):
	out = {}
	skip = {os.path.normcase(p) for p in skip}
	for d, dirs, files in os.walk(INSTALL):
		dirs[:] = [x for x in dirs if x != '.git' and os.path.normcase(os.path.join(d, x)) not in skip]
		for name in files:
			p = os.path.join(d, name)
			try:
				st = os.stat(p)
			except OSError:
				continue
			out[p] = (st.st_size, st.st_mtime_ns)
	return out


def child_log(pid):
	"""What a child process of the suite wrote to stderr, and its uncaught traceback (childboot.py), or ''."""
	path = os.path.join(CHILD_LOGS, f'{pid}.log')
	try:
		with open(path, encoding='utf-8', errors='replace') as fh:
			return fh.read()
	except OSError:
		return ''


def _files(folder):
	return {os.path.join(d, n) for d, _s, ns in os.walk(folder) for n in ns}


_BEFORE = _tree(skip=APP_WRITABLE)
_TMP_BEFORE = _files(os.path.join(INSTALL, 'tmp')) if APP_WRITABLE else set()


def report_header():
	import platform
	import numpy, pandas, matplotlib, scipy, cdflib
	try:
		from PyQt5.QtCore import PYQT_VERSION_STR as qt
	except ImportError:
		qt = 'missing'
	return [f'python {sys.version.split()[0]} at {sys.executable} on {platform.platform()}',
	        f'app: {PROJECT}', f'install (fenced, must not change): {INSTALL}',
	        f'session folder: {ROOT}', f'fake CDAWeb: {FAKE.url}',
	        f'numpy {numpy.__version__}, pandas {pandas.__version__}, scipy {scipy.__version__}, '
	        f'matplotlib {matplotlib.__version__}, cdflib {cdflib.__version__}, PyQt5 {qt}']


def session_finish():
	"""The session's own checks; the problems found (none: it prints the all-clear line)."""
	problems = []
	if os.path.exists(GUARD_LOG):
		with open(GUARD_LOG, encoding='utf-8') as fh:
			problems += [f'guard refused: {line.rstrip()}' for line in fh if line.strip()]
	after = _tree(skip=APP_WRITABLE)
	if APP_WRITABLE:                                       # temporary files the app made and did not delete
		left = sorted(_files(os.path.join(INSTALL, 'tmp')) - _TMP_BEFORE)
		problems += [f'left in the install\'s tmp\\: {p}' for p in left]
	problems += [f'install file appeared: {p}' for p in sorted(set(after) - set(_BEFORE))]
	problems += [f'install file changed: {p}' for p in sorted(set(after) & set(_BEFORE)) if after[p] != _BEFORE[p]]
	problems += [f'install file vanished: {p}' for p in sorted(set(_BEFORE) - set(after))]
	FAKE.close()
	if os.path.exists(PYC_LOG):                           # not a failure: Python's own cache (guard._bytecode)
		with open(PYC_LOG, encoding='utf-8') as fh:
			pyc = sorted({line.strip() for line in fh if line.strip()})
		folders = sorted({os.path.relpath(os.path.dirname(os.path.dirname(p)), INSTALL) for p in pyc})
		print(f'note: the guard kept Python from writing {len(pyc)} .pyc file(s) into the install, for modules Setup '
		      'ships without one, in: '
		      + ', '.join(folders[:12]) + (' ...' if len(folders) > 12 else ''))
	if problems:
		return ['ISOLATION FAILED'] + problems[:50]
	print(f'isolation: nothing written in the install, no outside connection, install unchanged ({len(after)} files)')
	return []


# ---------------------------------------------------------------------------- fixtures

_days_used = [0]


@apptest.fixture
def day():
	"""A calendar day no other test uses (files are found by time, so each test's data stays its own)."""
	_days_used[0] += 1
	return datetime(2018, 1, 1) + timedelta(days=_days_used[0])


@apptest.fixture
def fake():
	"""The fake CDAWeb, its faults cleared after the test."""
	yield FAKE
	FAKE.listing_status.clear()
	FAKE.file_status.clear()
	FAKE.truncate.clear()
	FAKE.replace_body.clear()
	FAKE.slow.clear()
	FAKE.requests.clear()


@apptest.fixture
def settings():
	"""app_config with the session's settings restored after the test, whatever it changed."""
	import app_config
	yield app_config
	app_config.save(json.loads(json.dumps(BASE_SETTINGS)))


@apptest.fixture
def out_dir(tmp_path):
	"""A fresh folder Run writes requests into (the Settings tab's output folder)."""
	assert not _under(str(tmp_path), INSTALL)
	return str(tmp_path)


def write_day(day, probes=(1, 2)):
	"""The standard synthetic day's files (mmsdata.standard_day) written into the app's CDF folder."""
	return mmsdata.write_all(mmsdata.standard_day(probes, day), CDF_DIR)


@apptest.fixture
def standard(day):
	"""A day holding the standard files for MMS1 and MMS2, and its whole-day RequestRange."""
	import event_export as ee
	write_day(day)
	return day, ee.resolve_range(day.date(), None, day.date(), None)


@apptest.fixture(scope='session')
def qapp():
	apptest.importorskip('PyQt5')
	from PyQt5.QtWidgets import QApplication
	app = QApplication.instance() or QApplication([])
	yield app
