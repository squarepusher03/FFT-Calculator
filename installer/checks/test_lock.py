r"""The install-test lock, the leftover cleanup and the one real install (2026-12-09).

Graham, 2026-12-09: "maybe have a lock for both and uninstall previous installations if they're not being observed,
tested, or are in use"; "an uninstaller should delete the database, but an automatic cleanup should not"; "Leave one
real install, keep it up to date with latest working version (no test failures). Wire the shared lock and cleanup into
the test stuff".

The lock. <build>\tests\_install_lock, one folder shared by every Claude session and every installer test or build
(make check, make check-all, the locks suite, uninstall_gaps.py, make installer/install/uninstall/clean). It is made
whole or not at all: a folder holding owner.txt is renamed into place, and a rename onto an existing folder fails.
owner.txt: "<who> <time> pid <Windows pid> created <the process's creation time, FILETIME> token <hex>". The holder
is live while a process with that pid AND that creation time runs (OpenProcess, GetExitCodeProcess == 259,
GetProcessTimes), so a reused pid is not mistaken for the holder. An abandoned lock (its holder gone) is moved aside
and taken; one whose holder cannot be checked (no creation time: made by hand, or by an older script) counts as live
and is never taken. The same process, or a child given the token in FFTCALCULATOR_TEST_LOCK, runs inside the lock it
holds (nested) without taking or releasing it.

The slot. Setup installs per user under one AppId, so one install is registered at a time, and a test install takes
the place of any other. With the lock, a test run first clears the slot:
  * a test copy (InstallLocation under <build>\tests) is uninstalled;
  * the real install (anywhere else) is recorded (folder, database folder, tasks, settings file) in
    <build>\test_state\real_install.json and uninstalled; when the run ends it is installed again in the same folder
    over the same database, from the newest Setup without a test failure (newest_working_setup), and its settings
    file is put back. So it is kept up to date with the latest working version.
Never: while another live session holds the lock (observed or tested); while it is in use (a process runs from its
folder, or an FFTCalculator program holds the one lock, instance_lock.NAME; its own uninstaller also refuses then); when
its program folder or database folder is a link or is reached through one (an older build's uninstaller would go
through it and orphan the files, ug_1209_131826); never with /DELETEDATABASE: the database folder stays, and its path
is logged.

The ledger. <build>\test_state\ledger.json: per Setup file (sha256), per suite, per scenario, the latest result. A
Setup works when check-all has run every one of its silent scenarios on it and no scenario of any suite has its latest
run failing (working()). <build>\test_state is outside tests\, which make clean deletes.

  python installer/checks/test_lock.py status | restore | install-real --dir D [--dataroot X] [--tasks T]
                                       | record --suite S --report R
"""
import argparse
import ctypes
import datetime
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
import winreg
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import make  # noqa: E402

if make.REPO not in sys.path:
	sys.path.append(make.REPO)
import instance_lock  # noqa: E402  -- the one lock's name (instance_lock.NAME)

TESTS = os.path.normpath(os.path.join(make.BUILD_ROOT, 'tests'))
LOCK = os.path.join(TESTS, '_install_lock')
STATE = os.path.normpath(os.path.join(make.BUILD_ROOT, 'test_state'))
LEDGER = os.path.join(STATE, 'ledger.json')
REAL = os.path.join(STATE, 'real_install.json')
REAL_SETTINGS = os.path.join(STATE, 'real_settings.json')
ENV = 'FFTCALCULATOR_TEST_LOCK'
SETTINGS = 'fftcalculator_config.json'
KEY = r'Software\FFTCalculator'
QUIET = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART']
STILL_ACTIVE = 259

# --------------------------------------------------------------------------------------------------- Windows

_k32 = ctypes.WinDLL('kernel32', use_last_error=True)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
_k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
_k32.CloseHandle.argtypes = (wintypes.HANDLE,)
_k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                            ctypes.POINTER(wintypes.DWORD))
_k32.K32EnumProcesses.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
_k32.OpenMutexW.restype = wintypes.HANDLE
_k32.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
_k32.GetFileAttributesW.restype = wintypes.DWORD
_k32.GetFileAttributesW.argtypes = (wintypes.LPCWSTR,)
_k32.QueryDosDeviceW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
QUERY_LIMITED = 0x1000
INVALID_ATTRIBUTES = 0xFFFFFFFF
REPARSE_POINT = 0x400


def process_created(pid):
	"""The creation time (FILETIME as an int) of the running process pid, or None when no such process runs."""
	h = _k32.OpenProcess(QUERY_LIMITED, False, int(pid))
	if not h:
		return None
	try:
		code = wintypes.DWORD()
		if not _k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != STILL_ACTIVE:
			return None
		times = [wintypes.FILETIME() for _ in range(4)]
		if not _k32.GetProcessTimes(h, *[ctypes.byref(t) for t in times]):
			return None
		return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
	finally:
		_k32.CloseHandle(h)


def process_images():
	"""{pid: full image path} of the processes this user can query."""
	n = 4096
	while True:
		pids = (wintypes.DWORD * n)()
		got = wintypes.DWORD()
		if not _k32.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(got)):
			return {}
		if got.value < ctypes.sizeof(pids):
			break
		n *= 2
	out = {}
	for pid in pids[:got.value // ctypes.sizeof(wintypes.DWORD)]:
		h = _k32.OpenProcess(QUERY_LIMITED, False, pid)
		if not h:
			continue
		try:
			buf = ctypes.create_unicode_buffer(32768)
			size = wintypes.DWORD(len(buf))
			if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
				out[pid] = buf.value
		finally:
			_k32.CloseHandle(h)
	return out


def mutex_held(name):
	h = _k32.OpenMutexW(0x00100000, False, name)          # SYNCHRONIZE
	if h:
		_k32.CloseHandle(h)
		return True
	return False


def long_form(path):
	p = os.path.abspath(path)
	if p.startswith('\\\\?\\'):
		return p
	return '\\\\?\\UNC\\' + p[2:] if p.startswith('\\\\') else '\\\\?\\' + p


def links_on(path):
	"""The folders on path (from the drive down to path itself) that are links (junctions, symbolic links)."""
	if not path:
		return []
	p = os.path.abspath(path)
	drive = os.path.splitdrive(p)[0]
	parts = [x for x in p[len(drive):].split('\\') if x]
	found, cur = [], drive + '\\'
	for part in parts:
		cur = os.path.join(cur, part)
		attrs = _k32.GetFileAttributesW(long_form(cur))
		if attrs == INVALID_ATTRIBUTES:
			break
		if attrs & REPARSE_POINT:
			found.append(cur)
	return found


def subst_target(path):
	"""Where path really is when its drive letter is a subst drive (QueryDosDevice gives \\??\\<folder>), else None."""
	drive = os.path.splitdrive(os.path.abspath(path or ''))[0]
	if len(drive) != 2:
		return None
	buf = ctypes.create_unicode_buffer(4096)
	if not _k32.QueryDosDeviceW(drive, buf, len(buf)) or not buf.value.startswith('\\??\\'):
		return None
	return buf.value[4:].rstrip('\\') + os.path.abspath(path)[2:]


def is_test_copy(location):
	"""An install the tests made: in <build>\\tests, directly or through a subst drive letter (the drive-root cases)."""
	return under(location, TESTS) or under(subst_target(location) or location, TESTS)


def under(path, folder):
	p, f = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
	return p == f or p.startswith(f.rstrip('\\') + '\\')


# --------------------------------------------------------------------------------------------------- the lock

def _read_owner(folder=LOCK):
	try:
		with open(os.path.join(folder, 'owner.txt'), encoding='utf-8') as fh:
			return fh.read().strip()
	except FileNotFoundError:
		return None if not os.path.isdir(folder) else ''
	except OSError:
		return ''


def parse_owner(text):
	words = (text or '').split()
	def after(key):
		for i, w in enumerate(words[:-1]):
			if w == key:
				return words[i + 1]
		return None
	pid, created = after('pid'), after('created')
	return {'text': text or '(no owner.txt)', 'pid': int(pid) if (pid or '').isdigit() else None,
	        'created': int(created) if (created or '').isdigit() else None, 'token': after('token')}


_ME = (os.getpid(), process_created(os.getpid()))


def holder_state(owner):
	"""'mine' (this process, or the token this process was given), 'live', 'abandoned', or 'unknown' (cannot be
	checked: counts as live)."""
	if owner['token'] and owner['token'] == os.environ.get(ENV):
		return 'mine'
	if owner['pid'] is None or owner['created'] is None:
		return 'unknown'
	if (owner['pid'], owner['created']) == _ME:
		return 'mine'
	return 'live' if process_created(owner['pid']) == owner['created'] else 'abandoned'


class Lock:
	def __init__(self, who):
		self.who, self.token, self.took, self.nested = who, None, False, False
		self.messages = []

	def _create(self):
		token = uuid.uuid4().hex
		tmp = f'{LOCK}.new-{os.getpid()}-{token[:8]}'
		os.mkdir(tmp)
		with open(os.path.join(tmp, 'owner.txt'), 'w', encoding='utf-8') as fh:
			fh.write(f'{self.who} {datetime.datetime.now().isoformat(timespec="seconds")} pid {_ME[0]} '
			         f'created {_ME[1]} token {token}\n')
		try:
			os.rename(tmp, LOCK)
		except OSError:                                       # it exists: someone holds it
			shutil.rmtree(tmp, ignore_errors=True)
			return False
		self.token, self.took = token, True
		os.environ[ENV] = token
		return True

	def _take_over(self, text):
		"""Move the abandoned lock aside, if it is still the one read (text); True when moved."""
		aside = f'{LOCK}.abandoned-{datetime.datetime.now():%m%d_%H%M%S}-{os.getpid()}'
		try:
			os.rename(LOCK, aside)
		except OSError:
			return False
		if _read_owner(aside) != text:                        # another session took it meanwhile: put it back
			try:
				os.rename(aside, LOCK)
			except OSError:
				pass
			return False
		self.messages.append(f'Took over an abandoned install-test lock (its holder no longer runs): {text}')
		shutil.rmtree(aside, ignore_errors=True)
		return True

	def take(self):
		"""None once held (or nested in this process's own lock), else why not."""
		os.makedirs(TESTS, exist_ok=True)
		for _ in range(5):
			if self._create():
				return None
			text = _read_owner()
			if text is None:                                  # released meanwhile
				continue
			owner = parse_owner(text)
			state = holder_state(owner)
			if state == 'mine':
				self.nested, self.token = True, owner['token']
				return None
			if state == 'abandoned':
				self._take_over(text)
				continue
			if state == 'unknown':
				return (f'The install-test lock {LOCK} is held, and its holder cannot be checked (no process creation '
				        f'time in owner.txt): {owner["text"]}. If no session uses it, delete that folder by hand.')
			return f'The install-test lock is held by a running session: {owner["text"]}'
		return f'Could not take the install-test lock {LOCK} (it kept changing hands).'

	def release(self):
		if not self.took:
			return
		self.took = False
		owner = parse_owner(_read_owner())
		if owner['token'] != self.token:
			return                                            # not ours any more (taken over): leave it
		aside = f'{LOCK}.released-{os.getpid()}-{self.token[:8]}'
		try:
			os.rename(LOCK, aside)
			shutil.rmtree(aside, ignore_errors=True)
		except OSError:
			pass
		if os.environ.get(ENV) == self.token:
			os.environ.pop(ENV, None)


# --------------------------------------------------------------------------------------------------- the slot

def _hkcu(name, key=KEY):
	try:
		with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
			return winreg.QueryValueEx(k, name)[0]
	except OSError:
		return None


def _entry(name):
	return _hkcu(name, rf'{make.UNINSTALL_KEY}\{make.app_id()}_is1')


def _settings(location):
	try:
		with open(os.path.join(location, SETTINGS), encoding='utf-8') as fh:
			return json.load(fh)
	except (OSError, ValueError):
		return None


def in_use(location):
	"""Why the install in location is in use, or ''."""
	folder = os.path.normcase(os.path.abspath(location)).rstrip('\\') + '\\'
	running = sorted(f'{os.path.basename(img)} (process {pid})' for pid, img in process_images().items()
	                 if os.path.normcase(img).startswith(folder))
	if running:
		return f'it is in use: {", ".join(running)} runs from {location}'
	if mutex_held(instance_lock.NAME):
		return ('it is in use: an FFTCalculator program holds the lock (the app, its Setup or uninstaller, or a program '
		        'using its database)')
	return ''


def _quiet_temp():
	"""Setup's loader and the uninstaller's copy of itself go to %TEMP%: point it into test_state, on the build's drive."""
	tmp = os.path.join(STATE, 'tmp')
	os.makedirs(tmp, exist_ok=True)
	env = dict(os.environ)
	env['TEMP'] = env['TMP'] = tmp
	env.pop('TMPDIR', None)
	return env


def _uninstall(info, log_path):
	saved = {k: os.environ.get(k) for k in ('TEMP', 'TMP', 'TMPDIR')}
	os.environ.update({k: v for k, v in _quiet_temp().items() if k in ('TEMP', 'TMP')})
	os.environ.pop('TMPDIR', None)
	try:
		return make.run_uninstaller(info, silent=True, timeout=900, extra=(f'/LOG={log_path}',))
	finally:
		for k, v in saved.items():
			if v is None:
				os.environ.pop(k, None)
			else:
				os.environ[k] = v


def _stamp():
	return datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S')


def clear_slot(log=print):
	"""Uninstall what is registered (a test copy, or the real install after recording it), never its database.
	None when the slot is free, else why it was left."""
	info = make.installed()
	if not info:
		return None
	loc = info['location']
	data_root = _hkcu('DataRoot')
	test = is_test_copy(loc)
	what = 'A test copy' if test else 'The real install'
	head = f'{what} of FFTCalculator {info["version"]} is installed in {loc}'
	links = links_on(loc) + (links_on(data_root.replace('/', '\\')) if data_root else [])
	if links:
		return (f'{head}, and it is not uninstalled automatically: {", ".join(links)} is a link (junction or symbolic '
		        'link). Put the folder back in place of the link, or uninstall it by hand.')
	busy = in_use(loc)
	if busy:
		return f'{head}, and {busy}; close it, then run this again.'
	if not os.path.exists(info['uninstall']):
		return f'{head}, but its uninstaller is gone: run  make uninstall  (it forgets the stale entry).'
	os.makedirs(STATE, exist_ok=True)
	if not test:
		if os.path.exists(REAL):
			return (f'{head}, and {REAL} already records a real install to put back; '
			        'look at both before running this again.')
		record = {'location': loc, 'data_root': data_root, 'version': info['version'],
		          'tasks': _entry('Inno Setup: Selected Tasks') or '', 'saved': _stamp()}
		settings = _settings(loc)
		if settings is not None:
			with open(REAL_SETTINGS, 'w', encoding='utf-8') as fh:
				json.dump(settings, fh, indent=1, sort_keys=True)
		record['settings'] = REAL_SETTINGS if settings is not None else None
		_write_json(REAL, record)
	log_path = os.path.join(STATE, f'cleanup_{_stamp()}.log')
	log(f'{head}; uninstalling it (database kept) before the tests. Log: {log_path}')
	rc, finished, _kids = _uninstall(info, log_path)
	if not finished or make.installed() is not None:
		return (f'{head}; its uninstall did not finish (rc {rc}). Log: {log_path}'
		        + ('' if test else f'. Its record stays in {REAL}.'))
	real = subst_target(data_root) if data_root else None
	log(f'Uninstalled. Its database folder stays: {data_root or "(none recorded)"}'
	    + (f' (that drive letter is a subst drive for {real})' if real else ''))
	return None


def _write_json(path, obj):
	tmp = f'{path}.tmp-{os.getpid()}'
	with open(tmp, 'w', encoding='utf-8') as fh:
		json.dump(obj, fh, indent=1, sort_keys=True)
	os.replace(tmp, path)


def real_record():
	try:
		with open(REAL, encoding='utf-8') as fh:
			return json.load(fh)
	except (OSError, ValueError):
		return None


def install_real(setup, location, data_root=None, tasks=None, log=print):
	"""Install setup as the real install in location (silently). (rc, log path)."""
	os.makedirs(STATE, exist_ok=True)
	log_path = os.path.join(STATE, f'real_install_{_stamp()}.log')
	args = [setup, *QUIET, f'/DIR={location}', f'/LOG={log_path}']
	default_db = os.path.join(location, 'data')
	if data_root and os.path.normcase(os.path.normpath(data_root)) != os.path.normcase(default_db):
		args.append(f'/DATAROOT={os.path.normpath(data_root)}')
	if tasks is not None:
		args.append(f'/TASKS={tasks}')
	log(f'Installing {os.path.basename(setup)} as the real install in {location}. Log: {log_path}')
	p = subprocess.Popen(args, env=_quiet_temp())
	try:
		rc = p.wait(900)
	except subprocess.TimeoutExpired:
		subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)], capture_output=True)
		rc = 'timeout'
	return rc, log_path


def restore_real(log=print):
	"""Put the recorded real install back from the newest working Setup. A message, or None when nothing was due."""
	rec = real_record()
	if not rec:
		return None
	now = make.installed()
	if now:
		if os.path.normcase(now['location']) == os.path.normcase(rec['location']):
			os.remove(REAL)
			return f'The real install in {rec["location"]} is still installed; nothing to put back.'
		return (f'The real install was not put back: {now["location"]} is installed now. Its record stays in {REAL}; '
		        'run  python installer/checks/test_lock.py restore  once the slot is free.')
	setup, why = newest_working_setup()
	if not setup:
		return f'The real install was not put back: {why}. Its record stays in {REAL}.'
	rc, log_path = install_real(setup, rec['location'], rec.get('data_root'), rec.get('tasks'), log)
	info = make.installed()
	if rc != 0 or not info or os.path.normcase(info['location']) != os.path.normcase(rec['location']):
		return f'Putting the real install back failed (rc {rc}). Its record stays in {REAL}. Log: {log_path}'
	if rec.get('settings') and os.path.exists(rec['settings']):
		with open(rec['settings'], encoding='utf-8') as fh:
			saved = json.load(fh)
		path = os.path.join(rec['location'], SETTINGS)
		merged = _settings(rec['location']) or {}
		merged.update(saved)
		_write_json(path, merged)
		os.remove(rec['settings'])
	os.remove(REAL)
	return f'Real install back: FFTCalculator {info["version"]} in {rec["location"]} (was {rec["version"]}).'


# --------------------------------------------------------------------------------------------------- the ledger

def setup_sha(path):
	h = hashlib.sha256()
	with open(path, 'rb') as fh:
		for block in iter(lambda: fh.read(1 << 20), b''):
			h.update(block)
	return h.hexdigest()


def _ledger():
	try:
		with open(LEDGER, encoding='utf-8') as fh:
			return json.load(fh)
	except (OSError, ValueError):
		return {}


def matrix_scenario(step_name):
	return step_name.split(': ', 1)[0]


def record(suite, setup, steps, scenario_of=matrix_scenario, report=None):
	"""The latest result of each scenario these steps belong to, for this Setup file."""
	if not setup or not steps:
		return
	os.makedirs(STATE, exist_ok=True)
	led = _ledger()
	entry = led.setdefault(setup_sha(setup), {'version': make.setup_version(setup), 'file': os.path.basename(setup),
	                                          'suites': {}})
	scen = entry['suites'].setdefault(suite, {})
	groups = {}
	for s in steps:
		groups.setdefault(scenario_of(s['step']), []).append(s)
	for name, group in groups.items():
		scen[name] = {'ok': all(s['ok'] for s in group), 'steps': len(group),
		              'failed': [s['step'] for s in group if not s['ok']][:20], 'report': report, 'time': _stamp()}
	_write_json(LEDGER, led)


def required():
	"""{suite: scenarios a Setup must have passed}: every silent scenario of check-all, and its closing checks."""
	from checks import matrix
	return {'check-all': set(matrix.SILENT_SCENARIOS) | {'footprint', 'guarded'}}


def working(setup):
	"""(True, '') when setup has no test failure: check-all ran all of its silent scenarios on it, and the latest run of
	every scenario of every suite on it passed. Else (False, why)."""
	entry = _ledger().get(setup_sha(setup))
	name = os.path.basename(setup)
	if not entry:
		return False, f'{name} was never tested'
	for suite, need in required().items():
		missing = sorted(need - set(entry['suites'].get(suite, {})))
		if missing:
			return False, f'{name}: {suite} has not run {", ".join(missing)}'
	failed = [f'{suite}/{sc}' for suite, scs in entry['suites'].items() for sc, r in scs.items() if not r['ok']]
	if failed:
		return False, f'{name} has failing tests: {", ".join(sorted(failed)[:8])}'
	return True, ''


def newest_working_setup():
	"""(the newest Setup in output\\ without a test failure, '') or (None, why)."""
	found = glob.glob(os.path.join(make.BUILD_ROOT, 'output', 'FFTCalculator-Setup-*.exe'))
	found.sort(key=lambda p: tuple(int(x) for x in make.setup_version(p).split('.')), reverse=True)
	whys = []
	for p in found:
		ok, why = working(p)
		if ok:
			return p, ''
		whys.append(why)
	return None, 'no Setup without test failures (' + ('; '.join(whys[:3]) or 'none built') + ')'


# --------------------------------------------------------------------------------------------------- a session

class Session:
	"""One test run (or build) under the lock. start() takes the lock and, with clear, empties the slot; finish()
	records the results, puts the real install back, and releases the lock. Nested in a lock this process already
	holds, it neither clears, restores nor releases."""

	def __init__(self, who, clear=True, log=print):
		self.lock, self.clear, self.log = Lock(who), clear, log
		self.results = None                                   # (suite, setup, steps, scenario_of, report)

	def start(self):
		why = self.lock.take()
		for msg in self.lock.messages:
			self.log(msg)
		if why:
			return why
		if self.lock.nested or not self.clear:
			return None
		why = clear_slot(self.log)
		if why:
			self.finish()
		return why

	def finish(self):
		try:
			if self.results:
				suite, setup, steps, scenario_of, report = self.results
				record(suite, setup, steps, scenario_of, report)
				ok, why = working(setup)
				self.log(f'{os.path.basename(setup)}: ' + ('no test failures recorded.' if ok else why))
		finally:
			try:
				if self.lock.took and self.clear:
					now = make.installed()
					if now and is_test_copy(now['location']) and real_record():
						why = clear_slot(self.log)                # this run's own copy, left by a crash
						if why:
							self.log(why)
					msg = restore_real(self.log)
					if msg:
						self.log(msg)
			finally:
				self.lock.release()


# --------------------------------------------------------------------------------------------------- command line

def main(argv=()):
	ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
	sub = ap.add_subparsers(dest='cmd', required=True)
	sub.add_parser('status')
	sub.add_parser('restore')
	p = sub.add_parser('install-real')
	p.add_argument('--dir', required=True)
	p.add_argument('--dataroot', default=None)
	p.add_argument('--tasks', default=None)
	p = sub.add_parser('record')
	p.add_argument('--suite', required=True)
	p.add_argument('--report', required=True)
	p.add_argument('--whole', action='store_true', help='one scenario for the whole report (make check)')
	args = ap.parse_args(argv)

	if args.cmd == 'status':
		text = _read_owner()
		print('lock:', 'free' if text is None else f'{holder_state(parse_owner(text))}: {text}')
		print('installed:', make.installed())
		print('real install record:', real_record())
		setup, why = newest_working_setup()
		print('newest working Setup:', setup or why)
		return 0

	sess = Session(f'test_lock.py {args.cmd}', clear=False)
	why = sess.start()
	if why:
		print(why)
		return 3
	try:
		if args.cmd == 'restore':
			print(restore_real() or 'No real install recorded; nothing to put back.')
			return 0
		if args.cmd == 'record':
			with open(args.report, encoding='utf-8') as fh:
				rep = json.load(fh)
			setup = os.path.normpath(rep['setup'])
			st = os.stat(args.report)
			if os.path.getmtime(setup) > getattr(st, 'st_birthtime', st.st_ctime):
				print(f'{setup} was rebuilt after {args.report} was made: not recorded.')
				return 1
			record(args.suite, setup, rep['steps'], (lambda _s: args.suite) if args.whole else matrix_scenario,
			       args.report)
			print(f'recorded {args.suite} from {args.report};', working(setup))
			return 0
		if args.cmd == 'install-real':
			setup, why = newest_working_setup()
			if not setup:
				print(why)
				return 1
			now = make.installed()
			if now and not is_test_copy(now['location']):
				print(f'A real install is already there: {now["location"]} ({now["version"]}); it stays.')
				return 1
			if now:
				why = clear_slot()
				if why:
					print(why)
					return 1
			if real_record():
				print(f'{REAL} records a real install already; restore it instead.')
				return 1
			rc, log_path = install_real(setup, os.path.abspath(args.dir), args.dataroot, args.tasks)
			print(f'rc {rc}; installed: {make.installed()}; log {log_path}')
			return 0 if rc == 0 else 1
	finally:
		sess.finish()
	return 0


if __name__ == '__main__':
	sys.exit(main(sys.argv[1:]))
