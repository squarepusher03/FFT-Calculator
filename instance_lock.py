r"""The one lock: a named Windows mutex held by every program that changes PlasmaCoop's program or database files.

Graham, 2026-12-20: "I speak of the single mutex as it prevents race conditions between file changes of program and DB
files, and if there's an application that actively makes those changes, it should be the only one running out of all
of the programs that make those changes. The mutex catches all cases of each program interfering with the files in such
a manner." It replaces the app, archive and installer mutexes of 2026-12-08.

Held from start to exit by Setup and the uninstaller (installer/PlasmaCoop.iss, TakeLock), by every program the app runs
as (event_ui.py, output_explorer.py, post_verify.py: build_installer.ENTRY_SCRIPTS; take_or_exit), and by any process
that opens the preprocessed archive (preproc_archive._connect; require). Whichever takes it first runs; every other is
refused until it ends. One name, wherever the app or its database is: the lock is the one source of truth, so there is
nothing to compute or to agree on.

A program is all of its processes. A holder names itself in its environment (PLASMACOOP_LOCK: its process id and
creation time), which every process it starts inherits: the window's output explorer and verifier, the FFT workers,
and whatever they start. Such a process opens the mutex and then confirms that the holder is still running, so the
mutex it opened is the holder's; it then holds it too, for as long as it runs, and names itself for what it starts.
When the holder has ended, it takes the lock as any program does. Setup and the uninstaller are programs of their own
and never share: started by a holder, they would change the files it runs from. They do not name themselves either;
Setup lets go of the lock when its work is done, before it starts the app (the Finish page's "Start PlasmaCoop").

Held means the mutex exists. CreateMutexW makes it, or reports that it was already there, in one step, so two programs
never both take it; and Windows closes a process's handles when it ends, however it ends (closed, crashed, killed), so
the lock is never left behind.

Only the standard library (the FFT workers re-import event_ui.py). Safe to call from any thread. Windows only: elsewhere every call succeeds and
nothing is held.
"""
import os
import threading

NAME = 'THEMIS-FFT-CALCULATOR.lock'
ENV = 'PLASMACOOP_LOCK'
BUSY = ('Another PlasmaCoop program is running: PlasmaCoop itself (its window, output explorer or verifier), its Setup '
        'or uninstaller, or a program using its database. Only one of them may change its files at a time.')
BUSY_EXIT = 3                    # take_or_exit's exit code

_SYNCHRONIZE = 0x00100000
_QUERY_LIMITED = 0x1000          # PROCESS_QUERY_LIMITED_INFORMATION
_ALREADY_EXISTS = 183
_WAIT_TIMEOUT = 0x102

_handle = None                   # the mutex handle this process holds, open until it exits
_taking = threading.Lock()       # two threads' first archive connections must not both try to make it


class Busy(RuntimeError):
	"""Another program holds the lock."""


def _kernel32():
	import ctypes
	from ctypes import wintypes
	k = ctypes.WinDLL('kernel32', use_last_error=True)
	k.CreateMutexW.restype = k.OpenMutexW.restype = k.OpenProcess.restype = wintypes.HANDLE
	k.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
	k.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
	k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
	k.GetCurrentProcess.restype = wintypes.HANDLE
	k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
	k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
	k.WaitForSingleObject.restype = wintypes.DWORD
	k.CloseHandle.argtypes = (wintypes.HANDLE,)
	return k


def _created(k, process):
	"""The process's creation time (FILETIME, as one integer), or None."""
	import ctypes
	from ctypes import wintypes
	t = [wintypes.FILETIME() for _ in range(4)]
	if not k.GetProcessTimes(process, *(ctypes.byref(x) for x in t)):
		return None
	return t[0].dwHighDateTime << 32 | t[0].dwLowDateTime


def _holders_mutex(k):
	"""A handle to the mutex the process named in PLASMACOOP_LOCK holds, when that process is still running; else
	None."""
	try:
		pid, created = os.environ.get(ENV, '').split(':')
		pid, created = int(pid), int(created, 16)
	except ValueError:
		return None
	if pid == os.getpid():
		return None
	process = k.OpenProcess(_SYNCHRONIZE | _QUERY_LIMITED, False, pid)
	if not process:
		return None
	try:
		if _created(k, process) != created:             # that id is another process's now
			return None
		mutex = k.OpenMutexW(_SYNCHRONIZE, False, NAME)
		if not mutex:
			return None
		# Still running after the open: it held the mutex all along, so this is its mutex, not a later holder's.
		if k.WaitForSingleObject(process, 0) == _WAIT_TIMEOUT:
			return mutex
		k.CloseHandle(mutex)
		return None
	finally:
		k.CloseHandle(process)


def take():
	"""Hold the lock until this process exits. True when this process holds it (already, by sharing the holder's that
	started it, or by taking it now); False while another program holds it."""
	global _handle
	if os.name != 'nt' or _handle is not None:
		return True
	import ctypes
	with _taking:
		if _handle is not None:
			return True
		k = _kernel32()
		handle = _holders_mutex(k)
		if handle is None:
			handle = k.CreateMutexW(None, False, NAME)
			already = ctypes.get_last_error() == _ALREADY_EXISTS
			if handle and already:
				k.CloseHandle(handle)
			if not handle or already:
				return False
		os.environ[ENV] = f'{os.getpid()}:{_created(k, k.GetCurrentProcess()) or 0:016x}'
		_handle = handle
		return True


def require():
	"""take(), raising Busy while another program holds the lock."""
	if not take():
		raise Busy(BUSY)


def _say(title, text):
	"""A message box Windows shows by itself (the app runs without a console), so this program ends at once: one waiting
	for its OK would keep program\\python open, and an uninstall going on meanwhile would leave it behind (2026-12-21). A
	box of its own only if Windows will not show it."""
	import ctypes
	from ctypes import wintypes
	style, answer = 0x10, wintypes.DWORD()                           # MB_ICONERROR
	try:
		send = ctypes.WinDLL('wtsapi32').WTSSendMessageW
		send.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR,
		                 wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL)
		send.restype = wintypes.BOOL
		if send(None, 0xFFFFFFFF, title, len(title.encode('utf-16-le')), text, len(text.encode('utf-16-le')), style, 0,
		        ctypes.byref(answer), False):                      # this session; no time limit; do not wait
			return
	except OSError:
		pass
	ctypes.windll.user32.MessageBoxW(None, text, title, style)


def take_or_exit(title='PlasmaCoop'):
	"""take() at a program's start; while another program holds the lock, say so and exit with BUSY_EXIT."""
	if take():
		return
	import sys
	try:
		if sys.stderr:
			print(f'{title}: {BUSY}', file=sys.stderr)
		_say(title, BUSY + '\n\nClose it or let it finish, then start this again.')
	except Exception:  # noqa: BLE001 -- the exit code says it too
		pass
	raise SystemExit(BUSY_EXIT)
