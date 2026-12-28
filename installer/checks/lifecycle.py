"""make check: the newest Setup, proven end to end in a fresh test folder beside the build, then removed again.

Steps (each recorded in <build>/tests/check_<time>/report.json; exit 0 only if every one passed):
  refusals   a data folder on a missing drive, and one inside the program folder: Setup refuses, installs nothing
  install    silent, into a folder whose path has a space and an e-acute; settings, shortcuts, uninstall entry
  window     the Start-menu shortcut's command opens the window "FFT Calculator"; a picture of THAT window only (by
             its handle: PrintWindow, never the screen; a note, not pass/fail); WM_CLOSE; exit 0
  failure    the launcher's failure path (message box replaced, nothing on screen): log written, exit 1
  parity     five real days under the installed pythonw, fresh data folder: 208 of 208 files byte-identical to the
             2026-11-23 baseline, archive rows unchanged (skipped, and said so, on a PC without that baseline)
  reinstall  Setup again over the install: the settings file kept, python\\ replaced
  uninstall  silent: program, shortcuts and registry keys gone; the data folder untouched; no process left

It refuses to run while FFTCalculator is installed for this user: a test install shares the AppId, so it would take over
that install's shortcuts and uninstall entry. Whatever happens, a test install it made is uninstalled at the end.
"""
import ctypes
import datetime
import json
import os
import shutil
import string
import struct
import subprocess
import sys
import time
import winreg
import zlib
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import make  # noqa: E402
from checks import test_lock  # noqa: E402

BASELINE = f'{make.DATA_HOME}/bin_in_worker_check_2026-11-23/baseline'
# The install's own folder name (Setup adds it to whatever folder was chosen), and where things sit inside it.
FOLDER = 'THEMIS-FFT-CALCULATOR'


def prog(app, *parts):
	"""A path inside the install's program\\ (python\\, app\\, setup\\, the launcher)."""
	return os.path.join(app, 'program', *parts)


def settings_of(app):
	return os.path.join(app, 'fftcalculator_config.json')


ID_FILE = '.fftcalculator_install_id'


def db_folder(chosen):
	"""The database folder Setup uses for a chosen one: that folder, exactly (Graham, 2026-12-10: the program folder
	and the data folder are the only two paths; until then Setup added a THEMIS-FFT-CALCULATOR of its own)."""
	return os.path.abspath(chosen.replace('/', '\\'))


def install_id():
	"""The install ID the registry remembers (HKCU\\Software\\FFTCalculator InstallId), or None."""
	import winreg
	try:
		with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\FFTCalculator') as k:
			return winreg.QueryValueEx(k, 'InstallId')[0]
	except OSError:
		return None


def id_in(folder):
	"""The install ID a database folder holds, or None."""
	try:
		with open(os.path.join(folder, ID_FILE), encoding='ascii') as fh:
			return fh.read().strip()
	except OSError:
		return None
WINDOW_TITLE = 'FFT Calculator'
SILENT = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART']


class Check:
	def __init__(self, out):
		self.out, self.steps, self.notes = out, [], []

	def step(self, name, ok, **detail):
		self.steps.append({'step': name, 'ok': bool(ok), **detail})
		print(f'  [{"pass" if ok else "FAIL"}] {name}' + (f'  {detail}' if detail and not ok else ''), flush=True)
		return ok

	def note(self, text, **detail):
		"""Recorded and shown, never a failure."""
		self.notes.append({'note': text, **detail})
		print(f'  [note] {text}', flush=True)

	def save(self, **extra):
		with open(os.path.join(self.out, 'report.json'), 'w', encoding='utf-8') as fh:
			json.dump({**extra, 'steps': self.steps, 'notes': self.notes,
			           'all_passed': all(s['ok'] for s in self.steps)}, fh, indent=1)


def run_setup(setup, *args):
	return subprocess.run([setup, *SILENT, *args]).returncode


def ps_json(script, **env):
	"""Run a PowerShell snippet that prints one JSON value (UTF-8), with inputs passed as environment variables."""
	pre = '[Console]::OutputEncoding = [Text.Encoding]::UTF8; $ErrorActionPreference = "Stop"; '
	got = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', pre + script],
	                     capture_output=True, env={**os.environ, **env})
	return json.loads(got.stdout.decode('utf-8-sig') or 'null')


def shortcuts():
	# Shell.Application's link object, not WScript.Shell's: WScript.Shell returns the paths through the ANSI code page,
	# so a target in Greek or CJK comes back as '?' whatever the .lnk holds.
	return ps_json(
		'$r = @{}; $sh = New-Object -ComObject Shell.Application;'
		'foreach ($p in @("start", "desktop")) {'
		' $d = if ($p -eq "start") { "$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs" }'
		'      else { [Environment]::GetFolderPath("Desktop") };'
		' $f = Join-Path $d "FFTCalculator.lnk";'
		' if (Test-Path -LiteralPath $f) { $s = $sh.Namespace($d).ParseName("FFTCalculator.lnk").GetLink;'
		'  $r[$p] = @{target = $s.Path; args = $s.Arguments; dir = $s.WorkingDirectory; file = $f} } else { $r[$p] = $null } };'
		'$r | ConvertTo-Json -Compress')


def processes_under(folder):
	"""['<pid> <exe path>'] of the processes whose program lies under `folder`."""
	got = ps_json('@(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and '
	              '$_.ExecutablePath.StartsWith($env:UNDER, "OrdinalIgnoreCase") } | '
	              'ForEach-Object { "$($_.ProcessId) $($_.ExecutablePath)" }) | ConvertTo-Json -Compress',
	              UNDER=folder) or []
	return [got] if isinstance(got, str) else got                 # ConvertTo-Json writes one item as a bare string


def hkcu_exists(sub):
	try:
		winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub))
		return True
	except OSError:
		return False


def snapshot(folder):
	out = {}
	for d, _s, names in os.walk(folder):
		for n in names:
			p = os.path.join(d, n)
			st = os.stat(p)
			out[os.path.relpath(p, folder)] = (st.st_size, st.st_mtime_ns)
	return out


# --------------------------------------------------------------------------------------------------- the window

user32 = ctypes.WinDLL('user32', use_last_error=True)
gdi32 = ctypes.WinDLL('gdi32')
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                       wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
for _f in ('GetDC', 'GetWindowDC'):
	getattr(user32, _f).argtypes = [wintypes.HWND]
	getattr(user32, _f).restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                            ctypes.c_void_p, wintypes.UINT]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]


def windows_of(pid):
	"""[(hwnd, title)] of the visible top-level windows that process `pid` owns."""
	found = []

	@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
	def each(hwnd, _l):
		owner = wintypes.DWORD()
		user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
		if owner.value == pid and user32.IsWindowVisible(hwnd):
			buf = ctypes.create_unicode_buffer(512)
			user32.GetWindowTextW(hwnd, buf, 512)
			found.append((hwnd, buf.value))
		return True

	user32.EnumWindows(each, 0)
	return found


def capture_window(hwnd, path):
	"""A PNG of one window's own content, asked of the window itself (PrintWindow, PW_RENDERFULLCONTENT): whatever
	else is on the screen, in front of it or not, is never read."""
	rect = wintypes.RECT()
	user32.GetWindowRect(hwnd, ctypes.byref(rect))
	w, h = rect.right - rect.left, rect.bottom - rect.top
	wdc = user32.GetWindowDC(hwnd)
	mdc = gdi32.CreateCompatibleDC(wdc)
	bmp = gdi32.CreateCompatibleBitmap(wdc, w, h)
	old = gdi32.SelectObject(mdc, bmp)
	ok = user32.PrintWindow(hwnd, mdc, 2)
	header = struct.pack('<IiiHHIIiiII', 40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)   # BITMAPINFOHEADER, top-down BGRA
	buf = ctypes.create_string_buffer(w * h * 4)
	got = gdi32.GetDIBits(mdc, bmp, 0, h, buf, header, 0)
	gdi32.SelectObject(mdc, old)
	gdi32.DeleteObject(bmp)
	gdi32.DeleteDC(mdc)
	user32.ReleaseDC(hwnd, wdc)
	if not ok or got != h:
		return None
	raw = bytearray()
	data = buf.raw
	for y in range(h):
		row = data[y * w * 4:(y + 1) * w * 4]
		rgb = bytearray(w * 3)
		rgb[0::3], rgb[1::3], rgb[2::3] = row[2::4], row[1::4], row[0::4]   # BGRA -> RGB
		raw += b'\0' + rgb
	chunk = lambda t, b: struct.pack('>I', len(b)) + t + b + struct.pack('>I', zlib.crc32(t + b) & 0xFFFFFFFF)
	with open(path, 'wb') as fh:
		fh.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
		         + chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))
	blank = len(set(data[i:i + 3] for i in range(0, min(len(data), 400000), 4))) <= 2
	return {'path': path, 'size': [w, h], 'looks_blank': blank}


def window_step(chk, app, start_lnk):
	t0 = time.monotonic()
	p = subprocess.Popen(f'"{start_lnk["target"]}" {start_lnk["args"]}', cwd=start_lnk['dir'])   # the shortcut's own command line
	hwnd = title = None
	while time.monotonic() - t0 < 90 and p.poll() is None:
		hits = [(h, t) for h, t in windows_of(p.pid) if t]
		if hits:
			hwnd, title = hits[0]
			break
		time.sleep(0.5)
	took = round(time.monotonic() - t0, 1)
	chk.step('window opens from the Start-menu command', title == WINDOW_TITLE, title=title, seconds=took)
	if hwnd is None:
		if p.poll() is None:
			p.kill()
		return
	time.sleep(3)                       # let it finish painting
	# A picture of that window only, for a person to look at. Not a pass/fail step: on a locked screen or over
	# remote desktop PrintWindow gives a blank image while the app itself is fine.
	pic = capture_window(hwnd, os.path.join(chk.out, 'window.png'))
	if pic and not pic['looks_blank']:
		chk.note(f'window picture: {pic["path"]} ({pic["size"][0]} x {pic["size"][1]}, that window only)', picture=pic)
	else:
		chk.note('window picture blank or not taken (locked screen or remote desktop?)', picture=pic)
	res = ctypes.c_size_t()
	user32.SendMessageTimeoutW(hwnd, 0x0010, 0, 0, 0x0002, 5000, ctypes.byref(res))   # WM_CLOSE, abort if hung
	try:
		rc = p.wait(60)
	except subprocess.TimeoutExpired:
		p.kill()
		rc = 'killed after 60 s'
	chk.step('window closes with exit 0', rc == 0, exit_code=rc)
	time.sleep(2)
	chk.step('no process left after closing', not processes_under(app), left=processes_under(app))
	chk.step('no startup-error.log', not os.path.exists(os.path.join(app, 'startup-error.log')))


# --------------------------------------------------------------------------------------------------- main

def why_not_now():
	"""Why make check must not run now (it would take over something of a real install), or None.
	A test copy installs under the same AppId, writes HKCU\\Software\\FFTCalculator and the FFTCalculator shortcuts, and
	removes them all when it is uninstalled."""
	info = make.installed()
	if info:
		tests = os.path.normcase(os.path.normpath(os.path.join(make.BUILD_ROOT, 'tests')))
		if os.path.normcase(info['location']).startswith(tests):
			return (f'A test copy from an interrupted make check is still installed ({info["location"]}).\n'
			        'Remove it with  make uninstall , then run  make check  again.')
		return (f'FFTCalculator {info["version"]} is installed for this user in {info["location"]}.\n'
		        'make check installs a test copy under the same AppId, which would take over that install. '
		        'Run  make uninstall  first (your data folder stays), then  make check  again.')
	left = []
	if hkcu_exists(r'Software\FFTCalculator'):
		left.append('the registry key HKCU\\Software\\FFTCalculator (the remembered data folder)')
	lnk = shortcuts() or {}
	left += [f'an FFTCalculator shortcut on the {"Start menu" if k == "start" else "desktop"}' for k in ('start', 'desktop')
	         if lnk.get(k)]
	if left:
		return ('FFTCalculator is not installed, but ' + ' and '.join(left) + ' exists. make check would overwrite it '
		        'and then delete it. Remove it (or rename it) first, then run  make check  again.')
	return None


def main(argv=()):
	"""Under the install-test lock (test_lock.py): a leftover test copy is uninstalled first, the real install is set
	aside and put back afterwards from the newest Setup without a test failure, and the result goes in the ledger."""
	sess = test_lock.Session('make check')
	refusal = sess.start()
	if refusal:
		print(refusal)
		return 1
	try:
		return _main(argv, sess)
	finally:
		sess.finish()


def _main(_argv, sess):
	setup = make.newest_setup()
	if not setup:
		print('No Setup built yet: run  make installer')
		return 1
	refusal = why_not_now()
	if refusal:
		print(refusal)
		return 1
	version = make.setup_version(setup)
	# One spelling for every path (backslashes): the paths are compared with what Windows reports.
	out = os.path.normpath(os.path.join(make.BUILD_ROOT, 'tests',
	                                    'check_' + datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S')))
	app, chosen = os.path.join(out, 'test install é', FOLDER), os.path.join(out, 'test data é')
	data = db_folder(chosen)            # the chosen database folder, used as given
	os.makedirs(out)
	# Windows' temp folder, for Setup's loader and the uninstaller's copy of itself (the two things that do not use the
	# program folder's tmp), is the run's own, on the drive the test installs to, as in check-all.
	os.makedirs(os.path.join(out, 'tmp'))
	os.environ['TEMP'] = os.environ['TMP'] = os.path.join(out, 'tmp')
	os.environ.pop('TMPDIR', None)
	chk = Check(os.path.normpath(out))
	print(f'make check: {os.path.basename(setup)} -> {out}', flush=True)
	t_all = time.monotonic()

	try:
		# refusals, while nothing is installed
		bad = next(f'{d}:\\' for d in reversed(string.ascii_uppercase[3:]) if not os.path.exists(f'{d}:\\'))
		for name, d, root in (('bad drive', os.path.join(out, 'refused_bad_drive', FOLDER), bad + 'nope\\FFTCalculator'),
		                      ('database inside the program files', os.path.join(out, 'refused_inside', FOLDER),
		                       os.path.join(out, 'refused_inside', FOLDER, 'program', 'data'))):
			rc = run_setup(setup, f'/DIR={d}', f'/DATAROOT={root}', f'/LOG={d}.log')
			chk.step(f'refused: {name}', rc != 0 and not os.path.exists(prog(d, 'FFTCalculator.pyw'))
			         and make.installed() is None, rc=rc)

		t = time.monotonic()
		rc = run_setup(setup, f'/DIR={app}', f'/DATAROOT={chosen}', f'/LOG={os.path.join(out, "install.log")}')
		chk.step('silent install', rc == 0 and os.path.exists(prog(app, 'FFTCalculator.pyw')), rc=rc,
		         seconds=round(time.monotonic() - t, 1))
		if rc != 0:
			return 1
		with open(settings_of(app), encoding='utf-8') as fh:
			cfg = json.load(fh)
		want = data.replace('\\', '/')
		chk.step('settings: data_root', cfg.get('data_root') == want, got=cfg.get('data_root'))
		chk.step('settings: cdf_dir = data_root/pydata', cfg.get('cdf_dir') == want + '/pydata', got=cfg.get('cdf_dir'))
		chk.step('data folder made as chosen, with its pydata', os.path.isdir(os.path.join(data, 'pydata')))
		chk.step("the database folder holds this install's ID, the one the registry remembers",
		         bool(install_id()) and id_in(data) == install_id(), registry=install_id(), folder=id_in(data))
		chk.step('README installed (its box is ticked by default)', os.path.isfile(os.path.join(app, 'README.md')))
		lnk = shortcuts()
		pyw = prog(app, 'python', 'pythonw.exe')
		start = lnk.get('start') or {}
		chk.step('Start-menu shortcut -> installed pythonw + launcher',
		         os.path.normcase(start.get('target', '')) == os.path.normcase(pyw)
		         and start.get('args', '').strip() == f'-I "{prog(app, "FFTCalculator.pyw")}"', shortcut=start)
		chk.step('desktop shortcut', bool(lnk.get('desktop')))
		info = make.installed() or {}
		chk.step('uninstall entry, version ' + version, info.get('version') == version, entry=info)
		with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\FFTCalculator') as k:
			chk.step('HKCU\\Software\\FFTCalculator DataRoot', winreg.QueryValueEx(k, 'DataRoot')[0] == want)

		window_step(chk, app, start)

		lf = os.path.join(out, 'launcher_failure', 'program')     # a copy of program\\ whose event_ui.py cannot import
		os.makedirs(os.path.join(lf, 'app'))
		shutil.copy2(prog(app, 'FFTCalculator.pyw'), lf)
		with open(os.path.join(lf, 'app', 'event_ui.py'), 'w') as fh:
			fh.write('"""Broken on purpose by make check."""\nimport module_that_does_not_exist\n')
		subprocess.run([prog(app, 'python', 'python.exe'), os.path.join(HERE, 'launcher_failure.py'), lf])
		with open(os.path.join(lf, 'result.json'), encoding='utf-8') as fh:
			r = json.load(fh)
		chk.step('launcher failure: exit 1, log written, box text names the error',
		         r['exit_code'] == 1 and r['log_written'] and r['box_shown']
		         and 'module_that_does_not_exist' in r['box_shown'][0][0] and r['qt_plugin_path_ours'], result=r)

		if os.path.isdir(BASELINE):
			t = time.monotonic()
			po = os.path.join(out, 'parity')
			rc = subprocess.run([pyw, os.path.join(HERE, 'runpy_wrapper.pyw'), os.path.join(HERE, 'parity_check.py'),
			                     app, po], cwd=out).returncode
			rep = {}
			if os.path.exists(os.path.join(po, 'report.json')):
				with open(os.path.join(po, 'report.json'), encoding='utf-8') as fh:
					rep = json.load(fh)
			cmp_ = rep.get('compare', {})
			chk.step('parity: every file byte-identical to the 11-23 baseline', rc == 0 and rep.get('all_equal'),
			         rc=rc, files=f'{cmp_.get("run_files")} of {cmp_.get("baseline_files")}',
			         differ=cmp_.get('differ', [])[:10], seconds=round(time.monotonic() - t, 1))
			chk.step('parity: archive rows unchanged',
			         rep and rep.get('archive_rows_before') == rep.get('archive_rows_after'),
			         rows=[rep.get('archive_rows_before'), rep.get('archive_rows_after')])
			chk.step('parity: no FFT scratch left', rep and not rep.get('scratch_left_anywhere'))
		else:
			chk.step('parity: skipped, no baseline on this PC', True, baseline=BASELINE)

		cfg_path = settings_of(app)
		with open(cfg_path, 'rb') as fh:
			before = fh.read()
		marker = prog(app, 'python', 'left_by_make_check.txt')
		with open(marker, 'w') as fh:
			fh.write('must be gone after a reinstall')
		rc = run_setup(setup, f'/DIR={app}', f'/LOG={os.path.join(out, "reinstall.log")}')
		with open(cfg_path, 'rb') as fh:
			after = fh.read()
		chk.step('reinstall: rc 0, settings file unchanged', rc == 0 and before == after, rc=rc)
		chk.step('reinstall: program\\ replaced whole', not os.path.exists(marker))

		sentinel = os.path.join(data, 'pydata', 'sentinel_must_survive.txt')
		with open(sentinel, 'w') as fh:
			fh.write('make check: the uninstaller must leave this')
		data_before = snapshot(data)
		t = time.monotonic()
		rc, gone, copy = make.run_uninstaller(make.installed(), silent=True)
		chk.step('uninstall: rc 0, finished (its _unins.tmp copy exited; entry and unins000.exe gone)', rc == 0 and gone,
		         rc=rc, uninstaller_copy=copy, seconds=round(time.monotonic() - t, 1))
		chk.step('uninstall: program folder gone', not os.path.exists(app),
		         left=os.listdir(app) if os.path.exists(app) else [])
		lnk = shortcuts()
		chk.step('uninstall: shortcuts gone', not lnk.get('start') and not lnk.get('desktop'))
		chk.step('uninstall: HKCU\\Software\\FFTCalculator gone', not hkcu_exists(r'Software\FFTCalculator'))
		chk.step('uninstall: data folder untouched', snapshot(data) == data_before, files=len(data_before))
		chk.step('no process left from the test install', not processes_under(os.path.dirname(app)))
	except Exception as exc:  # noqa: BLE001 -- a crash in the check is a failed check, recorded
		import traceback
		chk.step('check ran to the end', False, error=traceback.format_exc()[-2000:])
	finally:
		info = make.installed()
		if info and os.path.normcase(info['location']).startswith(os.path.normcase(os.path.normpath(out))):
			_rc, gone, _copy = make.run_uninstaller(info, silent=True)
			chk.step('cleanup: test install removed after a failure', gone and make.installed() is None
			         and not os.path.exists(info['location']), location=info['location'])
		chk.save(setup=setup, version=version, seconds=round(time.monotonic() - t_all, 1))
		sess.results = ('check', setup, chk.steps, lambda _step: 'check', os.path.join(out, 'report.json'))
	passed = all(s['ok'] for s in chk.steps)
	n = sum(s['ok'] for s in chk.steps)
	print(f'\nmake check: {n} of {len(chk.steps)} passed ({"ALL PASSED" if passed else "FAILED"}) in '
	      f'{time.monotonic() - t_all:.0f} s; report: {os.path.join(out, "report.json")}')
	return 0 if passed else 1
