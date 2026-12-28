"""Starts an installed FFTCalculator exactly as its Start-menu entry does (the installed launcher, FFTCalculator.pyw, under
the installed pythonw.exe), but records what the running app is made of before closing it:

  <install>\\program\\python\\pythonw.exe launch_probe.pyw <install> <result.json> [seconds]

With QT_QPA_PLATFORM=offscreen nothing appears on screen. Once the window's event loop has run for [seconds] (default
4), it records the top-level windows' titles, where every imported module and every loaded DLL came from, sys.path,
sys.flags and the user site. Then it presses the window's own "Output explorer" button, which starts output_explorer.py
as a process of its own (with the environment the launcher set), checks 8 s later that it is still running, ends it,
and closes the window the normal way (closeEvent: settings saved, exit 0).
"""
import json
import os
import sys


def _children():
	"""{pid: exe name} of this process's running child processes."""
	import ctypes
	from ctypes import wintypes

	class P(ctypes.Structure):
		_fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('pid', wintypes.DWORD),
		            ('heap', ctypes.c_size_t), ('mod', wintypes.DWORD), ('threads', wintypes.DWORD),
		            ('ppid', wintypes.DWORD), ('prio', ctypes.c_long), ('flags', wintypes.DWORD),
		            ('exe', ctypes.c_wchar * 260)]
	k32 = ctypes.WinDLL('kernel32')
	k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
	snap = k32.CreateToolhelp32Snapshot(0x2, 0)
	e = P()
	e.dwSize = ctypes.sizeof(e)
	out, me = {}, os.getpid()
	ok = k32.Process32FirstW(wintypes.HANDLE(snap), ctypes.byref(e))
	while ok:
		if e.ppid == me:
			out[e.pid] = e.exe
		ok = k32.Process32NextW(wintypes.HANDLE(snap), ctypes.byref(e))
	k32.CloseHandle(wintypes.HANDLE(snap))
	return out


def _dlls():
	import ctypes
	from ctypes import wintypes
	psapi, k32 = ctypes.WinDLL('psapi'), ctypes.WinDLL('kernel32')
	k32.GetCurrentProcess.restype = wintypes.HANDLE
	psapi.EnumProcessModulesEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD,
	                                       ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
	psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
	proc = k32.GetCurrentProcess()
	need = wintypes.DWORD()
	arr = (wintypes.HMODULE * 4096)()
	psapi.EnumProcessModulesEx(proc, arr, ctypes.sizeof(arr), ctypes.byref(need), 3)   # LIST_MODULES_ALL
	out = []
	for i in range(min(need.value // ctypes.sizeof(wintypes.HMODULE), 4096)):
		buf = ctypes.create_unicode_buffer(1024)
		psapi.GetModuleFileNameExW(proc, arr[i], buf, 1024)
		out.append(buf.value)
	return out


if __name__ == '__main__':
	import runpy
	install, result = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
	delay = float(sys.argv[3]) if len(sys.argv) > 3 else 4.0
	record = {'started': True, 'boxes': []}

	def write():
		with open(result, 'w', encoding='utf-8') as fh:
			json.dump(record, fh, indent=1)

	# The launcher reports a failed start in a message box. Nothing may appear on screen: the box's text is recorded
	# instead (and the launcher still exits 1).
	import ctypes
	ctypes.windll.user32.MessageBoxW = lambda hwnd, text, title, flags: (record['boxes'].append(text), write(), 1)[2]
	from PyQt5 import QtCore, QtWidgets
	original = QtWidgets.QApplication.exec_            # static in PyQt5: called with no arguments

	def probe(app):
		try:
			import site
			record.update(
				titles=[w.windowTitle() for w in QtWidgets.QApplication.topLevelWidgets() if w.isVisible()],
				modules=sorted({os.path.abspath(m.__file__) for m in list(sys.modules.values())
				                if getattr(m, '__file__', None)}),
				dlls=_dlls(), sys_path=sys.path, executable=sys.executable,
				isolated=sys.flags.isolated, ignore_environment=sys.flags.ignore_environment,
				user_site_enabled=bool(site.ENABLE_USER_SITE), platform=app.platformName(),
				env_seen={k: os.environ.get(k) for k in ('QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'PYTHONPATH')})
		except Exception as exc:  # noqa: BLE001
			record['probe_error'] = repr(exc)
		f = sys.flags
		record['core'] = {'inspect': f.inspect, 'optimize': f.optimize, 'utf8_mode': f.utf8_mode, 'dev_mode': f.dev_mode,
		                  'warnoptions': list(sys.warnoptions), 'fs_encoding': sys.getfilesystemencoding(),
		                  'pycache_prefix': sys.pycache_prefix, 'verbose': f.verbose}
		record['python_vars_left'] = sorted(n for n in os.environ if n.upper().startswith('PYTHON'))
		# Where temporary files go, as each reader sees it: the variables, Python's tempfile (and a file it really
		# makes), Windows' GetTempPathW (what SQLite and Inno read), Qt, and a process the app starts.
		try:
			import subprocess
			import tempfile
			buf = ctypes.create_unicode_buffer(1024)
			ctypes.windll.kernel32.GetTempPathW(1024, buf)
			with tempfile.NamedTemporaryFile() as fh:
				made = os.path.dirname(fh.name)
			code = ('import ctypes, json, tempfile; b = ctypes.create_unicode_buffer(1024); '
			        'ctypes.windll.kernel32.GetTempPathW(1024, b); print(json.dumps([tempfile.gettempdir(), b.value]))')
			child = subprocess.run([os.path.join(os.path.dirname(sys.executable), 'python.exe'), '-c', code],
			                       capture_output=True, text=True, creationflags=0x08000000, timeout=60)
			record['temp'] = {'env': {k: os.environ.get(k) for k in ('TMPDIR', 'TEMP', 'TMP')},
			                  'tempfile': tempfile.gettempdir(), 'made': made, 'GetTempPathW': buf.value,
			                  'qt': QtCore.QDir.tempPath(),
			                  'child': json.loads(child.stdout) if child.returncode == 0 else [child.stderr[-300:]]}
		except Exception as exc:  # noqa: BLE001
			record['temp_error'] = repr(exc)
		# What a Run imports that keeps files of its own: matplotlib's font list, and spacepy (settings, leap seconds;
		# astropy through it) when the install ships it (not since 2026-12-16: the app does not import it). They must use
		# the program folder's cache, not the user's profile.
		try:
			import importlib.util
			import matplotlib
			import matplotlib.font_manager  # noqa: F401
			record['mpl_cachedir'] = matplotlib.get_cachedir()
			record['spacepy_shipped'] = importlib.util.find_spec('spacepy') is not None
			if record['spacepy_shipped']:
				import spacepy
				import spacepy.pycdf  # noqa: F401
				import spacepy.time  # noqa: F401
				record['spacepy_dir'] = spacepy.DOT_FLN
		except Exception as exc:  # noqa: BLE001
			record['import_error'] = repr(exc)
		before = set(_children())
		buttons = [w for w in QtWidgets.QApplication.allWidgets()
		           if isinstance(w, QtWidgets.QPushButton) and w.text() == 'Output explorer']
		record['explorer_button'] = bool(buttons)
		if buttons:
			buttons[0].click()
		QtCore.QTimer.singleShot(8000, lambda: finish(app, before))

	def finish(app, before):
		import subprocess
		started = {p: n for p, n in _children().items() if p not in before}
		record['explorer_running_after_8s'] = sorted(started.values())
		for pid in started:
			subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)], capture_output=True, creationflags=0x08000000)
		write()
		app.closeAllWindows()                              # the normal close: closeEvent saves the settings
		QtCore.QTimer.singleShot(5000, app.quit)            # should the window refuse to close

	def exec_(app):
		QtCore.QTimer.singleShot(int(delay * 1000), lambda: probe(app))
		return original()

	QtWidgets.QApplication.exec_ = exec_
	sys.argv = [os.path.join(install, 'program', 'FFTCalculator.pyw')]
	runpy.run_path(sys.argv[0], run_name='__main__')
