"""Which processes a program left running after it ended.

Windows (the VM): the processes descended from it, found by parent process id in a Toolhelp snapshot (an orphan
keeps its dead parent's id on Windows) and started after it was (so a reused id never counts). Elsewhere: the
processes carrying its tag in their environment."""
import os
import time


def now():
	"""A start mark for left_behind: FILETIME on Windows, the clock elsewhere."""
	if os.name == 'nt':
		import ctypes
		from ctypes import wintypes
		ft = wintypes.FILETIME()
		ctypes.windll.kernel32.GetSystemTimeAsFileTime(ctypes.byref(ft))
		return ft.dwHighDateTime << 32 | ft.dwLowDateTime
	return time.time()


def _kernel32():
	import ctypes
	from ctypes import wintypes
	k = ctypes.WinDLL('kernel32', use_last_error=True)
	k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
	k.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
	k.OpenProcess.restype = wintypes.HANDLE
	k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
	k.CloseHandle.argtypes = (wintypes.HANDLE,)
	k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
	k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
	return k


def _windows_table():
	"""[(pid, parent pid, exe name)] of every process now."""
	import ctypes
	from ctypes import wintypes

	class PROCESSENTRY32W(ctypes.Structure):
		_fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
		            ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wintypes.DWORD),
		            ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
		            ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD), ('szExeFile', ctypes.c_wchar * 260)]

	k = _kernel32()
	k.Process32FirstW.argtypes = k.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
	snap = k.CreateToolhelp32Snapshot(2, 0)                     # TH32CS_SNAPPROCESS
	if not snap or snap == wintypes.HANDLE(-1).value:
		raise OSError(ctypes.get_last_error(), 'CreateToolhelp32Snapshot failed')
	out = []
	try:
		e = PROCESSENTRY32W()
		e.dwSize = ctypes.sizeof(e)
		ok = k.Process32FirstW(snap, ctypes.byref(e))
		while ok:
			out.append((e.th32ProcessID, e.th32ParentProcessID, e.szExeFile))
			ok = k.Process32NextW(snap, ctypes.byref(e))
	finally:
		k.CloseHandle(snap)
	return out


def _running_since(pid):
	"""The process's creation FILETIME while it still runs, else None."""
	import ctypes
	from ctypes import wintypes
	k = _kernel32()
	h = k.OpenProcess(0x1000, False, pid)                       # PROCESS_QUERY_LIMITED_INFORMATION
	if not h:
		return None
	try:
		code = wintypes.DWORD()
		if not k.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:     # STILL_ACTIVE
			return None
		t = [wintypes.FILETIME() for _ in range(4)]
		if not k.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
			return None
		return t[0].dwHighDateTime << 32 | t[0].dwLowDateTime
	finally:
		k.CloseHandle(h)


def left_behind(root_pid, since, tag=None, settle=0.5):
	"""[(pid, exe)] still running that root_pid started (directly or not) after `since` (from now())."""
	time.sleep(settle)
	if os.name != 'nt':
		return [(pid, '') for pid in _tagged(tag)] if tag else []
	table = _windows_table()
	children = {}
	for pid, ppid, exe in table:
		children.setdefault(ppid, []).append((pid, exe))
	found, todo = [], [root_pid]
	while todo:
		for pid, exe in children.get(todo.pop(), []):
			started = _running_since(pid)
			if pid != root_pid and started is not None and started >= since:
				found.append((pid, exe))
				todo.append(pid)
	return found


def _tagged(tag):
	left = []
	for pid in os.listdir('/proc'):
		if not pid.isdigit():
			continue
		try:
			with open(f'/proc/{pid}/environ', 'rb') as fh:
				if f'FFTCALCULATOR_TEST_TAG={tag}'.encode() in fh.read():
					left.append(int(pid))
		except OSError:
			pass
	return left
