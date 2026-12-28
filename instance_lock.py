r"""The single-instance lock: a named Windows mutex held by every program that changes FFTCalculator's program or
database files, so that only one of them runs at a time.

Held from start to exit by Setup and the uninstaller (installer/FFTCalculator.iss, TakeLock), by every program the app
runs as (event_ui.py, output_explorer.py, post_verify.py: build_installer.ENTRY_SCRIPTS; take_or_exit), and by any
process that opens the preprocessed archive (preproc_archive._connect; require). Whichever takes it first runs; every
other is refused until it ends. The name is the same wherever the app or its database is, so there is nothing to
compute or agree on.

A program is all of its processes. A holder names itself in its environment (FFTCALCULATOR_LOCK: its process id and
creation time), which every process it starts inherits: the window's output explorer and verifier, the FFT workers,
and whatever they start. Such a process opens the mutex and then checks that the holder is still running, so the
mutex it opened is the holder's; it then holds it too, for as long as it runs, and names itself for what it starts.
When the holder has ended, it takes the lock as any program does. Setup and the uninstaller never share the lock:
started by a holder, they would change the files it runs from. They do not name themselves either; Setup releases
the lock when its work is done, before it starts the app (the Finish page's "Start FFTCalculator").

Held means the mutex exists. CreateMutexW makes it, or reports that it already existed, in one step, so two programs
never both take it; and Windows closes a process's handles when it ends, however it ends (closed, crashed, killed),
so the lock is never left behind.

Standard library only, since the FFT workers re-import event_ui.py. Safe to call from any thread. Windows only:
elsewhere every call succeeds and nothing is held.
"""
import os
import threading

NAME = 'THEMIS-FFT-CALCULATOR.lock'
ENV = 'FFTCALCULATOR_LOCK'
BUSY = ('Another FFTCalculator program is running: FFTCalculator itself (its window, output explorer or verifier), '
        'its Setup or uninstaller, or a program using its database. Only one of them may change its files at a time.')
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
	kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
	kernel32.CreateMutexW.restype = kernel32.OpenMutexW.restype = kernel32.OpenProcess.restype = wintypes.HANDLE
	kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
	kernel32.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
	kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
	kernel32.GetCurrentProcess.restype = wintypes.HANDLE
	kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
	kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
	kernel32.WaitForSingleObject.restype = wintypes.DWORD
	kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
	return kernel32


def _created(kernel32, process):
	"""The process's creation time (FILETIME, as one integer), or None."""
	import ctypes
	from ctypes import wintypes
	times = [wintypes.FILETIME() for _ in range(4)]          # creation, exit, kernel, user
	if not kernel32.GetProcessTimes(process, *(ctypes.byref(filetime) for filetime in times)):
		return None
	return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime


def _holders_mutex(kernel32):
	"""A handle to the mutex held by the process named in FFTCALCULATOR_LOCK, if that process is still running; else
	None."""
	try:
		pid, created = os.environ.get(ENV, '').split(':')
		pid, created = int(pid), int(created, 16)
	except ValueError:
		return None
	if pid == os.getpid():
		return None
	process = kernel32.OpenProcess(_SYNCHRONIZE | _QUERY_LIMITED, False, pid)
	if not process:
		return None
	try:
		if _created(kernel32, process) != created:      # the id now belongs to another process
			return None
		mutex = kernel32.OpenMutexW(_SYNCHRONIZE, False, NAME)
		if not mutex:
			return None
		# Still running after the open: it held the mutex all along, so this is its mutex, not a later holder's.
		if kernel32.WaitForSingleObject(process, 0) == _WAIT_TIMEOUT:
			return mutex
		kernel32.CloseHandle(mutex)
		return None
	finally:
		kernel32.CloseHandle(process)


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
		kernel32 = _kernel32()
		handle = _holders_mutex(kernel32)
		if handle is None:
			handle = kernel32.CreateMutexW(None, False, NAME)
			already_existed = ctypes.get_last_error() == _ALREADY_EXISTS
			if handle and already_existed:
				kernel32.CloseHandle(handle)
			if not handle or already_existed:
				return False
		os.environ[ENV] = f'{os.getpid()}:{_created(kernel32, kernel32.GetCurrentProcess()) or 0:016x}'
		_handle = handle
		return True


def require():
	"""take(), raising Busy while another program holds the lock."""
	if not take():
		raise Busy(BUSY)


def _say(title, text):
	"""Show a message box that Windows displays by itself (the app has no console), so this program can exit at once:
	a program waiting for the box's OK would keep program\\python open, and an uninstall running meanwhile would leave
	that folder behind. Falls back to an ordinary message box only if Windows will not show it."""
	import ctypes
	from ctypes import wintypes
	style, answer = 0x10, wintypes.DWORD()                           # MB_ICONERROR
	try:
		send_message = ctypes.WinDLL('wtsapi32').WTSSendMessageW
		send_message.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR,
		                         wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
		                         wintypes.BOOL)
		send_message.restype = wintypes.BOOL
		if send_message(None, 0xFFFFFFFF, title, len(title.encode('utf-16-le')), text, len(text.encode('utf-16-le')),
		                style, 0, ctypes.byref(answer), False):    # this session; no time limit; do not wait
			return
	except OSError:
		pass
	ctypes.windll.user32.MessageBoxW(None, text, title, style)


def take_or_exit(title='FFTCalculator'):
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
