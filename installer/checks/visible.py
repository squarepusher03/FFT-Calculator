"""make check-all VISIBLE=1: the cases that put windows on the desktop, driven by window messages (no mouse, no
keyboard, no screen reading). The Setup wizard, the uninstaller's questions and the FFTCalculator window appear for a few
seconds each. Run only when nobody is using the PC: a click or a keypress into one of these windows changes the test.

Window pictures are taken of each window by its own handle (PrintWindow), never of the screen.
"""
import ctypes
import os
import shlex
import shutil
import string
import subprocess
import sys
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import make  # noqa: E402
from checks import lifecycle as L  # noqa: E402
from checks import matrix as M  # noqa: E402

user32 = ctypes.WinDLL('user32', use_last_error=True)
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p, wintypes.UINT,
                                       wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
user32.GetDlgCtrlID.argtypes = [wintypes.HWND]
WM_SETTEXT, WM_GETTEXT, WM_GETTEXTLENGTH, WM_CLOSE, WM_COMMAND, BM_CLICK = 0x0C, 0x0D, 0x0E, 0x10, 0x111, 0xF5
TDM_CLICK_BUTTON = 0x0400 + 102


# --------------------------------------------------------------------------------------------------- processes

class PROCESSENTRY32W(ctypes.Structure):
	_fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
	            ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
	            ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD),
	            ('szExeFile', ctypes.c_wchar * 260)]


class MODULEENTRY32W(ctypes.Structure):
	_fields_ = [('dwSize', wintypes.DWORD), ('th32ModuleID', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
	            ('GlblcntUsage', wintypes.DWORD), ('ProccntUsage', wintypes.DWORD), ('modBaseAddr', ctypes.c_void_p),
	            ('modBaseSize', wintypes.DWORD), ('hModule', wintypes.HMODULE), ('szModule', ctypes.c_wchar * 256),
	            ('szExePath', ctypes.c_wchar * 260)]


k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Module32FirstW.argtypes = k32.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.OpenMutexW.restype = wintypes.HANDLE
k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]


def processes():
	"""{pid: (parent pid, exe name)} of every process."""
	snap = k32.CreateToolhelp32Snapshot(0x2, 0)
	e = PROCESSENTRY32W()
	e.dwSize = ctypes.sizeof(e)
	out = {}
	ok = k32.Process32FirstW(snap, ctypes.byref(e))
	while ok:
		out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
		ok = k32.Process32NextW(snap, ctypes.byref(e))
	k32.CloseHandle(snap)
	return out


def tree(root, known=None):
	"""`root` and every process descended from it that is running now (known: pids seen earlier, kept as roots so
	a descendant whose parent already exited is still found)."""
	procs = processes()
	found = {p for p in (known or set()) | {root} if p in procs}
	grew = True
	while grew:
		grew = False
		for pid, (ppid, _n) in procs.items():
			if ppid in found and pid not in found:
				found.add(pid)
				grew = True
	return found


def modules_of(pid):
	"""Full paths of the DLLs and EXE loaded in process `pid`. Not through Toolhelp: Windows keeps its module paths
	in ANSI, so a folder named in Greek, CJK or emoji comes back as '?'. EnumProcessModulesEx + GetModuleFileNameExW
	give the real Unicode path."""
	psapi = ctypes.WinDLL('psapi')
	k32.OpenProcess.restype = wintypes.HANDLE
	h = k32.OpenProcess(0x0400 | 0x0010, False, pid)               # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
	if not h:
		return []
	try:
		need = wintypes.DWORD()
		mods = (wintypes.HMODULE * 4096)()
		if not psapi.EnumProcessModulesEx(wintypes.HANDLE(h), mods, ctypes.sizeof(mods), ctypes.byref(need), 0x03):
			return []
		out, buf = [], ctypes.create_unicode_buffer(32768)
		for i in range(min(need.value // ctypes.sizeof(wintypes.HMODULE), 4096)):
			if psapi.GetModuleFileNameExW(wintypes.HANDLE(h), wintypes.HMODULE(mods[i]), buf, 32768):
				out.append(buf.value[4:] if buf.value.startswith('\\\\?\\') else buf.value)
		return out
	finally:
		k32.CloseHandle(wintypes.HANDLE(h))


# --------------------------------------------------------------------------------------------------- windows

def text_of(hwnd):
	n = ctypes.c_size_t()
	user32.SendMessageTimeoutW(hwnd, WM_GETTEXTLENGTH, 0, None, 0x2, 2000, ctypes.byref(n))
	buf = ctypes.create_unicode_buffer(n.value + 2)
	user32.SendMessageTimeoutW(hwnd, WM_GETTEXT, n.value + 1, ctypes.cast(buf, ctypes.c_void_p), 0x2, 2000,
	                           ctypes.byref(n))
	return buf.value


def class_of(hwnd):
	buf = ctypes.create_unicode_buffer(256)
	user32.GetClassNameW(hwnd, buf, 256)
	return buf.value


def top_windows(pids):
	found = []

	@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
	def each(hwnd, _l):
		owner = wintypes.DWORD()
		user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
		if owner.value in pids and user32.IsWindowVisible(hwnd):
			found.append(hwnd)
		return True

	user32.EnumWindows(each, 0)
	return found


def children(hwnd):
	"""[(hwnd, class, text, control id, visible, enabled)] of every descendant control."""
	out = []

	@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
	def each(h, _l):
		out.append((h, class_of(h), text_of(h), user32.GetDlgCtrlID(h), bool(user32.IsWindowVisible(h)),
		            bool(user32.IsWindowEnabled(h))))
		return True

	user32.EnumChildWindows(hwnd, each, 0)
	return out


def click(hwnd):
	user32.PostMessageW(hwnd, BM_CLICK, 0, 0)                  # posted: a modal box it opens does not block us


def set_text(hwnd, value):
	buf = ctypes.create_unicode_buffer(value)
	n = ctypes.c_size_t()
	user32.SendMessageTimeoutW(hwnd, WM_SETTEXT, 0, ctypes.cast(buf, ctypes.c_void_p), 0x2, 2000, ctypes.byref(n))
	return text_of(hwnd) == value


class Driver:
	"""The windows of one process tree (Setup and its .tmp, or an uninstaller and its _unins.tmp)."""

	def __init__(self, m, proc, name):
		self.m, self.proc, self.name, self.pids = m, proc, name, {proc.pid}
		self.shots = 0

	def windows(self):
		self.pids = tree(self.proc.pid, self.pids)
		return top_windows(self.pids)

	def wait(self, test, timeout=120, step=0.3):
		t = time.monotonic()
		while time.monotonic() - t < timeout:
			for w in self.windows():
				got = test(w)
				if got:
					return got
			time.sleep(step)
		return None

	def box(self, timeout=30):
		"""A message box of this tree: (hwnd, its text)."""
		def test(w):
			if class_of(w) == '#32770':
				texts = [c[2] for c in children(w) if c[1] in ('Static', 'DirectUIHWND') and c[2]]
				return w, ' | '.join(texts) or text_of(w)
			return None
		return self.wait(test, timeout)

	def answer(self, box, labels, ids, timeout=30):
		"""Press the box button whose text is one of `labels` (or the dialog button id), then wait until the box has
		closed. The press is posted (a box it opens must not block the test), so without the wait a box still closing
		was found again by the next box() and taken for the next question (the 2026-12-18 VM runs)."""
		pressed = None
		for h, cls, text, cid, vis, _en in children(box):
			if cls == 'Button' and text.replace('&', '') in labels:
				click(h)
				pressed = text
				break
		if pressed is None:
			for i in ids:                                       # a task dialog: no Button children
				user32.PostMessageW(box, TDM_CLICK_BUTTON, i, 0)
			pressed = f'id {ids}'
		t = time.monotonic()
		while user32.IsWindow(box) and user32.IsWindowVisible(box):
			if time.monotonic() - t > timeout:
				self.m.note(f'{self.name}: the box was still open {timeout} s after pressing {pressed}', box=text_of(box))
				break
			time.sleep(0.1)
		return pressed

	def wizard(self, timeout=120):
		return self.wait(lambda w: w if class_of(w) == 'TWizardForm' else None, timeout)

	def page(self, wiz):
		"""The visible controls of the current wizard page."""
		return [c for c in children(wiz) if c[4]]

	def button(self, wiz, *labels):
		"""The visible, enabled button whose caption is one of `labels`. Inno 6.7's modern wizard says "Next" and "Back"
		where older ones said "Next >" and "< Back": the arrows and accelerators are ignored."""
		bare = lambda t: t.replace('&', '').replace('>', '').replace('<', '').strip()
		want = {bare(x) for x in labels}
		for h, cls, text, _cid, vis, en in children(wiz):
			if vis and en and 'Button' in cls and bare(text) in want:
				return h
		return None

	def shot(self, w, label):
		self.shots += 1
		pic = L.capture_window(w, os.path.join(self.m.out, f'{self.name}_{self.shots:02d}_{label}.png'))
		return pic and pic['path']


def statics(controls):
	return [c[2] for c in controls if 'Static' in c[1] and c[2]]


def edits(controls):
	"""The single-line text boxes among `controls` (Inno's class names change between versions: TEdit, TNewEdit, ...)."""
	return [c for c in controls if 'edit' in c[1].lower() and not any(w in c[1].lower() for w in ('rich', 'memo'))]


def wait_on_page(drv, wiz, words, timeout=60):
	t = time.monotonic()
	while time.monotonic() - t < timeout:
		texts = ' '.join(statics(drv.page(wiz)))
		if any(w in texts for w in words):
			return texts
		time.sleep(0.3)
	return None


def app_window(app, timeout=90):
	"""(pid, hwnd) of the "FFT Calculator" window of a process running from `app`."""
	t = time.monotonic()
	appn = os.path.normcase(app)
	while time.monotonic() - t < timeout:
		for line in L.processes_under(appn):
			pid = int(line.split()[0])
			for h, title in L.windows_of(pid):
				if title == L.WINDOW_TITLE:
					return pid, h
		time.sleep(0.5)
	return None, None


def close_app(pid, hwnd):
	res = ctypes.c_size_t()
	user32.SendMessageTimeoutW(hwnd, WM_CLOSE, 0, None, 0x2, 5000, ctypes.byref(res))
	return make.wait_pids([pid], 60)


def judge_dlls(m, app, dlls, label):
	appn = os.path.normcase(app)
	windir = os.path.normcase(os.environ.get('SystemRoot') or os.environ.get('windir', ''))
	vc = [d for d in dlls if M.VC_REDIST.match(os.path.basename(d)) and not os.path.normcase(d).startswith(appn)]
	pythons = [d for d in dlls if not os.path.normcase(d).startswith((appn, windir))
	           and any(s in d.lower() for s in ('python', '.venv', 'conda', 'qt5', 'qt6'))]
	m.step(f'{label}: the real window\'s DLLs from the install or Windows (qwindows.dll from the install)',
	       bool(dlls) and not vc and not pythons and any(d.lower().endswith('qwindows.dll') and os.path.normcase(d).startswith(appn) for d in dlls),
	       dlls=len(dlls), vc_outside=vc, outside=pythons)


def start_app(app):
	lnk = (L.shortcuts() or {}).get('start') or {}
	p = subprocess.Popen(f'"{lnk["target"]}" {lnk["args"]}', cwd=lnk['dir'])          # the shortcut's own command line
	pid, hwnd = app_window(app)
	return p, pid, hwnd


def kill_under(app):
	for line in L.processes_under(app):
		subprocess.run(['taskkill', '/F', '/T', '/PID', line.split()[0]], capture_output=True)


# --------------------------------------------------------------------------------------------------- scenarios

def v_make_install(m, ctx):
	"""make install (the wizard), driven page by page; validation; Ready memo; finish-page launch; make uninstall."""
	out = os.path.join(m.out, 'v1')
	app, data = os.path.join(out, 'wizard é', L.FOLDER), os.path.join(out, 'wizard data é')
	os.makedirs(out)
	proc = subprocess.Popen([sys.executable, '-I', '-X', 'utf8', os.path.join(os.path.dirname(HERE), 'make.py'), 'install'],
	                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
	drv = Driver(m, proc, 'make_install')
	wiz = drv.wizard()
	m.step('make install opens the wizard', wiz is not None)
	if not wiz:
		proc.kill()
		return
	texts = wait_on_page(drv, wiz, ['Select Destination Location', 'Where should FFTCalculator be installed'])
	drv.shot(wiz, 'dir')
	ed = edits(drv.page(wiz))
	default_dir = ed[0][2] if ed else None
	m.step('page 1: program folder, default <Windows\' per-user programs folder>\\THEMIS-FFT-CALCULATOR',
	       texts and default_dir and os.path.normcase(default_dir) ==
	       os.path.normcase(os.path.join(os.environ['LOCALAPPDATA'], 'Programs', L.FOLDER)), default=default_dir)
	if not m.step('page 1: set the test folder', ed and set_text(ed[0][0], app)):
		click(drv.button(wiz, 'Cancel'))                # never let the wizard go on to its default folder on C:
		b = drv.box(20)
		if b:
			drv.answer(b[0], ('Yes',), (6,))
		proc.wait(60)
		return
	click(drv.button(wiz, 'Next >'))
	texts = wait_on_page(drv, wiz, ['Database folder', 'Where should the database be stored'])
	drv.shot(wiz, 'data')
	ed = edits(drv.page(wiz))
	default_data = ed[0][2] if ed else None
	# Nothing installed before: the database defaults to the data folder inside the program's folder chosen on page 1
	# (Graham, 2026-11-30), never a drive written into Setup.
	want = os.path.join(app, 'data')
	m.step('page 2: database folder (optional), default the chosen folder\'s data\\',
	       bool(texts) and default_data is not None and os.path.normcase(default_data) == os.path.normcase(want),
	       default=default_data, want=want)
	set_text(ed[0][0], L.prog(app, 'inside'))
	click(drv.button(wiz, 'Next >'))
	b = drv.box(20)
	if b:
		drv.shot(b[0], 'refusal')
		drv.answer(b[0], ('OK',), (1, 2))
	still = wait_on_page(drv, wiz, ['Database folder', 'Where should the database be stored'], 10)
	m.step("page 2: a database inside the program's own files (program\\) is refused, the page stays",
	       b is not None and "inside the program's own files" in b[1] and bool(still), box=b and b[1])
	if not set_text(ed[0][0], data):                    # never let it go on with a real folder
		m.step('page 2: set the test data folder', False)
		click(drv.button(wiz, 'Cancel'))
		b = drv.box(20)
		if b:
			drv.answer(b[0], ('Yes',), (6,))
		proc.wait(60)
		return
	click(drv.button(wiz, 'Next >'))
	texts = wait_on_page(drv, wiz, ['Select Additional Tasks'])
	drv.shot(wiz, 'tasks')
	# The task boxes are items of one owner-drawn list, not windows, so their captions cannot be read off this page. The
	# Ready page lists every ticked task by its caption, and after the install the README itself is checked.
	m.step('page 3: the additional tasks page', bool(texts), shown=texts and texts[:200])
	click(drv.button(wiz, '< Back'))
	back = wait_on_page(drv, wiz, ['Database folder', 'Where should the database be stored'], 15)
	ed = edits(drv.page(wiz))
	m.step('Back returns to the data page with the folder kept as typed', bool(back) and ed
	       and os.path.normcase(ed[0][2]) == os.path.normcase(L.db_folder(data)), shown=ed and ed[0][2])
	click(drv.button(wiz, 'Next >'))
	wait_on_page(drv, wiz, ['Select Additional Tasks'])
	click(drv.button(wiz, 'Next >'))
	texts = wait_on_page(drv, wiz, ['Ready to Install'])
	drv.shot(wiz, 'ready')
	memo = ' '.join(c[2] for c in drv.page(wiz) if 'Memo' in c[1] or 'Rich' in c[1] or c[1] in ('TNewMemo',))
	m.step('Ready page lists the program folder and the database folder', app in memo and data in memo, memo=memo[:400])
	m.step('Ready page lists both tasks ticked by default: the desktop shortcut and the README',
	       'Create a desktop shortcut' in memo and "Copy the README (README.md) into the program's folder" in memo,
	       tasks=memo[memo.find('Additional tasks'):][:300] if 'Additional tasks' in memo else None)
	click(drv.button(wiz, 'Install'))
	texts = wait_on_page(drv, wiz, ['Completing the FFTCalculator Setup Wizard', 'Setup has finished'], 600)
	drv.shot(wiz, 'finished')
	m.step('the install finished', bool(texts))
	ok, facts = M.readme_facts(app)
	m.step("the README box's work: README.md in the main folder, byte for byte the build's copy of the repo's README, "
	       'with every section of it', ok, **facts)
	click(drv.button(wiz, 'Finish'))
	pid, hwnd = app_window(app)
	m.step('Finish starts FFTCalculator ("Start FFTCalculator" ticked by default)', hwnd is not None)
	try:
		said = proc.communicate(timeout=120)[0]
	except subprocess.TimeoutExpired:
		proc.kill()
		said = '(make install did not return)'
	m.step('make install reports the install', 'Installed 20' in said and app in said, said=said.strip()[-300:])
	if hwnd:
		time.sleep(3)
		pic = L.capture_window(hwnd, os.path.join(m.out, 'v1_window.png'))
		judge_dlls(m, app, modules_of(pid), 'finish-page launch')
		m.step('the window closes, exit 0', close_app(pid, hwnd))
		if pic:
			m.note(f'window picture {pic["path"]}')
	lnk = L.shortcuts() or {}
	m.step('desktop shortcut made (the task is ticked by default)', bool(lnk.get('desktop')))
	ctx['v1'] = (app, data)

	# interactive uninstall answered No, then make uninstall answered Yes
	info = make.installed()
	p = subprocess.Popen([info['uninstall']])
	drv = Driver(m, p, 'uninstall_no')
	b = drv.box(60)
	if b:
		drv.shot(b[0], 'confirm')
		drv.answer(b[0], ('No',), (7,))
	time.sleep(5)
	m.step('uninstall answered No: nothing removed', b is not None and make.installed() is not None
	       and os.path.exists(L.prog(app, 'FFTCalculator.pyw')), box=b and b[1])
	proc = subprocess.Popen([sys.executable, '-I', '-X', 'utf8', os.path.join(os.path.dirname(HERE), 'make.py'), 'uninstall'],
	                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
	drv = Driver(m, proc, 'make_uninstall')
	b = drv.box(60)
	m.step('make uninstall asks "remove FFTCalculator?"', b is not None and 'FFTCalculator' in b[1], box=b and b[1])
	if b:
		drv.answer(b[0], ('Yes',), (6,))
	# Then the database question (No, the default, keeps it), then "removed".
	asked, b2 = None, None
	for _ in range(3):
		got = drv.box(180)
		if not got:
			break
		if 'Also delete the database' in got[1]:
			asked = got[1]
			drv.shot(got[0], 'database')
			drv.answer(got[0], ('No',), (7,))
			continue
		b2 = got
		drv.shot(b2[0], 'removed')
		drv.answer(b2[0], ('OK',), (1, 2))
		break
	m.step('the uninstaller asks about the database, and No keeps it', asked is not None
	       and os.path.isdir(os.path.join(L.db_folder(data), 'pydata')), question=asked)
	try:
		said = proc.communicate(timeout=300)[0]
	except subprocess.TimeoutExpired:
		proc.kill()
		said = '(make uninstall did not return)'
	facts = M.gone_facts(app)
	m.step('make uninstall: removed, and make says so', 'Uninstalled' in said and facts['folder_gone'] and facts['entry_gone']
	       and facts['shortcuts_gone'] and facts['hkcu_gone'], said=said.strip()[-300:], final_box=b2 and b2[1], **facts)


def v_cancel(m, ctx):
	"""Cancel on the first page, and Cancel while files are being copied (the rollback)."""
	out = os.path.join(m.out, 'v2')
	app, data = os.path.join(out, 'cancel', L.FOLDER), os.path.join(out, 'cancel data')
	os.makedirs(out)
	p = subprocess.Popen([ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', f'/LOG={os.path.join(out, "cancel1.log")}'])
	drv = Driver(m, p, 'cancel1')
	wiz = drv.wizard()
	click(drv.button(wiz, 'Cancel'))
	b = drv.box(20)
	if b:
		drv.answer(b[0], ('Yes',), (6,))
	rc = p.wait(60)
	m.step('Cancel on page 1: Setup exits, nothing installed or created',
	       make.installed() is None and not os.path.exists(app) and not os.path.exists(data), rc=rc, box=b and b[1])

	p = subprocess.Popen([ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', '/MERGETASKS=!desktopicon',
	                      f'/LOG={os.path.join(out, "cancel2.log")}'])
	drv = Driver(m, p, 'cancel2')
	wiz = drv.wizard()
	for words in (['Select Destination Location'], ['Database folder'], ['Select Additional Tasks'], ['Ready to Install']):
		wait_on_page(drv, wiz, words)
		click(drv.button(wiz, 'Next >', 'Install'))
		time.sleep(0.5)
	log2 = os.path.join(out, 'cancel2.log')

	def copied():
		try:
			with open(log2, encoding='utf-8', errors='replace') as fh:
				return fh.read().count('Dest filename:')
		except OSError:
			return 0

	t = time.monotonic()
	while time.monotonic() - t < 120 and copied() < 2000:
		time.sleep(0.2)
	before = copied()                                   # the copying must really be under way, or this tests nothing
	click(drv.button(wiz, 'Cancel'))
	b = drv.box(20)
	if b:
		drv.answer(b[0], ('Yes',), (6,))
	rc = p.wait(300)
	time.sleep(2)
	m.step('Cancel while copying files (after 2,000 of them): rolled back, nothing installed', before >= 2000
	       and make.installed() is None and not os.path.exists(L.prog(app, 'python'))
	       and not any((L.shortcuts() or {}).values()), files_copied_before_cancel=before, rc=rc,
	       left=os.listdir(app) if os.path.isdir(app) else None, box=b and b[1])
	m.note(f'after the rollback the data folder {"is still there (made by the data page)" if os.path.exists(data) else "is gone"}')


def v_quiet_string(m, ctx):
	"""The uninstall command Windows has registered as QuietUninstallString, exactly as registered."""
	out = os.path.join(m.out, 'v3')
	app, data = os.path.join(out, 'quiet', L.FOLDER), os.path.join(out, 'quiet data')
	os.makedirs(out)
	M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}')
	cmd = (M.entry_values() or {}).get('QuietUninstallString', '')
	if not cmd:
		m.step('a QuietUninstallString is registered', False)
		return
	p = subprocess.Popen(cmd)                            # the registered command line itself, as Windows runs it
	p.wait()
	make.wait_pids([int(k.split()[0]) for k in make.children_of(p.pid)], 600)
	time.sleep(3)
	facts = M.gone_facts(app)
	m.step('QuietUninstallString removes everything', facts['folder_gone'] and facts['entry_gone'] and facts['hkcu_gone']
	       and facts['shortcuts_gone'], command=cmd, **facts)


def installed_files(app):
	"""Every installed file of `app` with its hash, leaving out what the running app writes (tmp\\, cache\\, data\\)."""
	return {k: v for k, v in M.tree(app, True).items() if k.split(os.sep)[0].lower() not in ('tmp', 'cache', 'data')}


def v_running(m, ctx):
	"""Setup and the uninstaller while the FFTCalculator window is open: Setup refuses and leaves the install as it was (since
	build 19 it never replaces a program that is running); with the window closed it upgrades; the uninstaller removes all
	or nothing."""
	out = os.path.join(m.out, 'v4')
	app, data = os.path.join(out, 'running', L.FOLDER), os.path.join(out, 'running data')
	os.makedirs(out)
	# What the older version's install and first start add outside the test folders (a test-only before and after), so
	# the footprint at the end of the run can tell them from what this version leaves.
	before = M.footprint() if ctx['old'] else None
	M.run_setup(ctx['old'] or ctx['new'], f'/DIR={app}', f'/DATAROOT={data}')
	for label, extra in (('Setup, default', []), ('Setup, /NOCLOSEAPPLICATIONS', ['/NOCLOSEAPPLICATIONS'])):
		p, pid, hwnd = start_app(app)
		m.step(f'{label}: window open before Setup runs', hwnd is not None)
		if before is not None and 'old_left' not in ctx:
			ctx['old_left'] = M.footprint_grown(before, M.footprint())
			m.note(f'appeared outside the test folders during the older version\'s ({ctx["old_version"]}) install and first start',
			       added={k: v for k, v in ctx['old_left'].items() if v})
		was = installed_files(app)
		log = os.path.join(out, label.split(',')[1].strip(' /') + '.log')
		t = time.monotonic()
		rc = M.run_setup(ctx['new'], f'/DIR={app}', *extra, log=log, timeout=600)
		running = bool(L.processes_under(app))
		try:
			with open(log, encoding='utf-8', errors='replace') as fh:
				why = [x.split('Refused:', 1)[1].strip() for x in fh if 'Refused:' in x]
		except OSError:
			why = []
		m.step(f'{label}: Setup refuses while the app runs, and its log says why', rc not in (0, 'timeout') and bool(why),
		       rc=rc, reason=why[:1], seconds=round(time.monotonic() - t))
		now = installed_files(app)
		changed = sorted(k for k in set(was) | set(now) if was.get(k) != now.get(k))
		m.step(f'{label}: the install as it was (no file added, changed or removed), the window still open',
		       not changed and running, changed=changed[:5], files=len(now), app_still_running=running)
		kill_under(app)
	# The window closed, the same Setup upgrades.
	rc = M.run_setup(ctx['new'], f'/DIR={app}', log=os.path.join(out, 'closed.log'), timeout=600)
	missing, differ, _extra = M.compare_with_stage(app, False)
	m.step('window closed: the same Setup upgrades, every file of the new version in place', rc == 0 and not missing
	       and not differ, rc=rc, missing=missing[:5], differ=differ[:5])
	p, pid, hwnd = start_app(app)
	facts = M.uninstall_and_measure(m, app)
	running = bool(L.processes_under(app))
	m.step('uninstall while the window is open: never half-removed (either all gone, or refused with everything intact)',
	       (facts.get('folder_gone') and facts.get('entry_gone')) or
	       (not facts.get('entry_gone') and not M.compare_with_stage(app, False)[0]), app_still_running=running, **facts)
	kill_under(app)


def v_damaged(m, ctx):
	"""A truncated Setup, a corrupt unins000.dat, two Setups at once."""
	out = os.path.join(m.out, 'v5')
	os.makedirs(out)
	half = os.path.join(out, 'FFTCalculator-Setup-truncated.exe')
	with open(ctx['new'], 'rb') as src, open(half, 'wb') as dst:
		dst.write(src.read(os.path.getsize(ctx['new']) // 2))
	app = os.path.join(out, 'trunc', L.FOLDER)
	p = subprocess.Popen([half, *M.SILENT, f'/DIR={app}', f'/DATAROOT={os.path.join(out, "d")}'])
	drv = Driver(m, p, 'truncated')
	b = drv.box(60)
	if b:
		drv.shot(b[0], 'box')
		drv.answer(b[0], ('OK',), (1, 2))
	try:
		rc = p.wait(120)
	except subprocess.TimeoutExpired:
		subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)], capture_output=True)
		rc = 'hung'
	m.step('truncated Setup: refuses, nothing installed', rc not in (0, 'hung') and make.installed() is None
	       and not os.path.exists(L.prog(app, 'FFTCalculator.pyw')), rc=rc, box=b and b[1])

	app = os.path.join(out, 'dat', L.FOLDER)
	M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={os.path.join(out, "d2")}')
	with open(os.path.join(app, 'unins000.dat'), 'r+b') as fh:
		fh.truncate(1000)
	p = subprocess.Popen([os.path.join(app, 'unins000.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES'])
	drv = Driver(m, p, 'corrupt_dat')
	b = drv.box(60)
	if b:
		drv.shot(b[0], 'box')
		drv.answer(b[0], ('OK',), (1, 2))
	time.sleep(5)
	m.step('corrupt unins000.dat: the uninstaller stops with a message, removes nothing',
	       make.installed() is not None and os.path.exists(L.prog(app, 'FFTCalculator.pyw')), box=b and b[1])
	rc = M.run_setup(ctx['new'], f'/DIR={app}')
	facts = M.uninstall_and_measure(m, app)
	m.step('recovery: Setup again over it, then uninstall, removes everything', rc == 0 and facts.get('folder_gone')
	       and facts.get('entry_gone'), setup_rc=rc, **facts)

	app = os.path.join(out, 'twice', L.FOLDER)
	a = subprocess.Popen([ctx['new'], *M.SILENT, f'/DIR={app}', f'/DATAROOT={os.path.join(out, "d3")}',
	                      f'/LOG={os.path.join(out, "twice_a.log")}'])
	time.sleep(4)
	bproc = subprocess.Popen([ctx['new'], *M.SILENT, f'/DIR={app}', f'/DATAROOT={os.path.join(out, "d3")}',
	                          f'/LOG={os.path.join(out, "twice_b.log")}'])
	boxes = []
	t = time.monotonic()
	while time.monotonic() - t < 600 and (a.poll() is None or bproc.poll() is None):
		for proc, name in ((a, 'a'), (bproc, 'b')):
			if proc.poll() is None:
				got = Driver(m, proc, f'twice_{name}').box(1)
				if got:
					boxes.append(got[1])
					Driver(m, proc, f'twice_{name}').answer(got[0], ('OK', 'Abort', 'Cancel'), (1, 2, 3))
		time.sleep(1)
	missing, differ, _x = M.compare_with_stage(app, False)
	m.step('two Setups at once: the install ends whole', make.installed() is not None and not missing and not differ,
	       rc=[a.returncode, bproc.returncode], boxes=boxes, missing=missing[:5], differ=differ[:5])
	if boxes:
		m.finding('two Setups at once show error boxes even with /SUPPRESSMSGBOXES', boxes=boxes[:5])


def v_drive_root(m, ctx):
	"""A drive root as program folder and as data folder, on a substituted drive letter (a folder of the run, never a
	real drive)."""
	out = os.path.join(m.out, 'v6')
	fake = os.path.join(out, 'fake root')
	os.makedirs(fake)
	letter = next(f'{d}:' for d in reversed(string.ascii_uppercase[3:]) if not os.path.exists(f'{d}:\\'))
	subprocess.run(['subst', letter, fake], check=True)
	try:
		rc = M.run_setup(ctx['new'], f'/DIR={letter}\\', f'/DATAROOT={os.path.join(out, "d")}', log=os.path.join(out, 'root_dir.log'))
		m.step('a drive root as program folder: installs into <drive>\\THEMIS-FFT-CALCULATOR', rc == 0
		       and os.path.isfile(L.prog(os.path.join(fake, L.FOLDER), 'FFTCalculator.pyw')), rc=rc,
		       said=M.refusal_reason(os.path.join(out, 'root_dir.log'))[:160])
		if make.installed():
			M.uninstall_and_measure(m, os.path.join(fake, L.FOLDER))
		app = os.path.join(out, 'app', L.FOLDER)
		rc = M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={letter}\\', log=os.path.join(out, 'root_data.log'))
		said = M.refusal_reason(os.path.join(out, 'root_data.log'))
		m.step('a drive root as data folder: refused ("a whole drive"), nothing installed, nothing written there',
		       rc != 0 and make.installed() is None and os.listdir(fake) == [] and 'whole drive' in said,
		       rc=rc, said=said[:160], left=os.listdir(fake))
		if make.installed():
			M.uninstall_and_measure(m, app)
	finally:
		subprocess.run(['subst', letter, '/D'], capture_output=True)


def v_unicode_window(m, ctx):
	"""The real window (Windows' own platform plugin, on screen) started from a folder named in Greek, CJK and emoji:
	the case Qt could not start in before the launcher gave it its plugin folder in Unicode."""
	out = os.path.join(m.out, 'v7')
	app, data = os.path.join(out, 'v7 Ωμέγα 数据 😀', L.FOLDER), os.path.join(out, 'v7 data')
	os.makedirs(out)
	rc = M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}')
	m.step('install into a Greek/CJK/emoji folder', rc == 0, rc=rc)
	if rc != 0:
		return
	lnk = (L.shortcuts() or {}).get('start') or {}
	m.step('the Start-menu shortcut holds the Unicode folder', os.path.normcase(lnk.get('target', '')) ==
	       os.path.normcase(L.prog(app, 'python', 'pythonw.exe')), shortcut=lnk)
	os.startfile(lnk['file'])                       # what a click on the Start-menu entry does: the shell opens the .lnk
	pid, hwnd = app_window(app)
	m.step('the window opens from the Start-menu shortcut itself', hwnd is not None)
	if hwnd:
		time.sleep(3)
		pic = L.capture_window(hwnd, os.path.join(m.out, 'v7_window.png'))
		judge_dlls(m, app, modules_of(pid), 'Greek/CJK/emoji folder')
		m.step('the window closes', close_app(pid, hwnd))
		if pic:
			m.note(f'window picture {pic["path"]}')
	else:
		kill_under(app)
	m.step('no startup-error.log', not os.path.exists(os.path.join(app, 'startup-error.log')))
	facts = M.uninstall_and_measure(m, app)
	m.step('uninstall: everything gone', facts.get('folder_gone') and facts.get('entry_gone'), **facts)


def v_wizard_upgrade(m, ctx):
	"""The wizard over an existing install (the older version), as someone upgrading from a new Setup file: the folder
	page shows the installed folder, another folder is refused (one install per user), and Next with the shown folders
	upgrades it."""
	out = os.path.join(m.out, 'v8')
	app, data = os.path.join(out, 'upgrade é', L.FOLDER), os.path.join(out, 'upgrade data')
	os.makedirs(out)
	rc = M.run_setup(ctx['old'] or ctx['new'], f'/DIR={app}', f'/DATAROOT={data}')
	m.step('installed first, silently', rc == 0, rc=rc, version=(make.installed() or {}).get('version'))
	if rc != 0:
		return
	proc = subprocess.Popen([ctx['new'], '/MERGETASKS=!desktopicon', f'/LOG={os.path.join(out, "wizard_upgrade.log")}'])
	drv = Driver(m, proc, 'wizard_upgrade')

	def cancel():                                       # never let the wizard go on with folders the test did not choose
		click(drv.button(wiz, 'Cancel'))
		b = drv.box(20)
		if b:
			drv.answer(b[0], ('Yes',), (6,))
		proc.wait(60)

	wiz = drv.wizard()
	m.step('the wizard opens', wiz is not None)
	if not wiz:
		proc.kill()
		return
	texts = wait_on_page(drv, wiz, ['Select Destination Location', 'Where should FFTCalculator be installed'])
	drv.shot(wiz, 'dir')
	ed = edits(drv.page(wiz))
	shown = ed[0][2] if ed else None
	ok = bool(texts) and bool(shown) and os.path.normcase(shown) == os.path.normcase(app)
	m.step('the folder page is shown on an upgrade, holding the installed folder', ok, shown=shown)
	if not ok:
		cancel()
		return
	set_text(ed[0][0], os.path.join(out, 'another', L.FOLDER))
	click(drv.button(wiz, 'Next >'))
	b = drv.box(20)
	if b:
		drv.shot(b[0], 'refusal')
		drv.answer(b[0], ('OK',), (1, 2))
	still = wait_on_page(drv, wiz, ['Select Destination Location', 'Where should FFTCalculator be installed'], 10)
	m.step('another folder while installed: refused by a box naming the installed folder; the page stays',
	       b is not None and 'already installed in' in b[1] and bool(still), box=b and b[1])
	if not set_text(ed[0][0], app):
		m.step('folder page: set back to the installed folder', False)
		cancel()
		return
	click(drv.button(wiz, 'Next >'))
	texts = wait_on_page(drv, wiz, ['Database folder', 'Where should the database be stored'])
	ed = edits(drv.page(wiz))
	shown = ed[0][2] if ed else None
	ok = bool(texts) and bool(shown) and os.path.normcase(shown) == os.path.normcase(data)
	m.step("the data page holds the install's data folder", ok, shown=shown)
	if not ok:
		cancel()
		return
	click(drv.button(wiz, 'Next >'))
	wait_on_page(drv, wiz, ['Select Additional Tasks'])
	click(drv.button(wiz, 'Next >'))
	wait_on_page(drv, wiz, ['Ready to Install'])
	drv.shot(wiz, 'ready')
	click(drv.button(wiz, 'Install'))
	texts = wait_on_page(drv, wiz, ['Completing the FFTCalculator Setup Wizard', 'Setup has finished'], 600)
	m.step('the upgrade finished', bool(texts))
	click(drv.button(wiz, 'Finish'))
	pid, hwnd = app_window(app)
	if hwnd:
		close_app(pid, hwnd)
	else:
		kill_under(app)
	proc.wait(60)
	missing, differ, _extra = M.compare_with_stage(app, False)
	cfg = M.read_settings(app)
	m.step('upgraded: the new version registered, every file of it in place, the data folder kept',
	       (make.installed() or {}).get('version') == ctx['new_version'] and not missing and not differ
	       and cfg.get('data_root') == M.fwd(data if ctx['old'] else L.db_folder(data)),   # the first install's, kept
	       version=(make.installed() or {}).get('version'), missing=len(missing))
	facts = M.uninstall_and_measure(m, app)
	m.step('uninstall: everything gone', facts.get('folder_gone') and facts.get('entry_gone'), **facts)


def installed_lock(app):
	"""The installed copy's instance_lock module (standard library only): its NAME and BUSY_EXIT."""
	import importlib.util
	spec = importlib.util.spec_from_file_location('installed_instance_lock', L.prog(app, 'app', 'instance_lock.py'))
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


def lock_held(name):
	h = k32.OpenMutexW(0x00100000, False, name)                 # SYNCHRONIZE
	if h:
		k32.CloseHandle(h)
	return bool(h)


def app_windows(app):
	"""(pid, hwnd) of every "FFT Calculator" window of the processes running from `app`."""
	return [(int(line.split()[0]), h) for line in L.processes_under(os.path.normcase(app))
	        for h, title in L.windows_of(int(line.split()[0])) if title == L.WINDOW_TITLE]


def v_one_lock(m, ctx):
	"""The one lock (instance_lock.py; Graham, 2026-12-20: of the programs that change the program or database files,
	only one runs at a time). While the window is open, a second start from the shortcut is refused (its box, its exit
	code, no second window), and so is a program opening a database (instance_lock.Busy, nothing made). While a Setup
	wizard waits on its first page, and while the uninstaller waits at "Also delete the database?" (neither has changed
	anything yet), the app started from the shortcut is refused the same way. Each holder ended, the lock is gone."""
	out = os.path.join(m.out, 'v9')
	app, data = os.path.join(out, 'lock', L.FOLDER), os.path.join(out, 'lock data')
	os.makedirs(out)
	rc = M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}')
	m.step('installed, silently', rc == 0, rc=rc)
	if rc != 0:
		return
	lock = installed_lock(app)
	m.step('no FFTCalculator program holds the lock before the scenario', not lock_held(lock.NAME), lock=lock.NAME)

	def refused_start(label):
		lnk = (L.shortcuts() or {}).get('start') or {}
		p = subprocess.Popen(f'"{lnk["target"]}" {lnk["args"]}', cwd=lnk['dir'])        # the shortcut's own command line
		drv = Driver(m, p, 'one_lock_' + label.split(':')[0].replace(' ', '_'))
		b = drv.box(90)
		own = [h for h, title in L.windows_of(p.pid) if title == L.WINDOW_TITLE]
		if b:
			drv.shot(b[0], 'refused')
			drv.answer(b[0], ('OK',), (1,))
		try:
			code = p.wait(60)
		except subprocess.TimeoutExpired:
			code = 'timeout'
			subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)], capture_output=True)
		m.step(f'{label}: the app started from the shortcut is refused (its box: another FFTCalculator program is running; '
		       f'exit {lock.BUSY_EXIT}; no window of its own)', b is not None and 'Another FFTCalculator program is running'
		       in b[1] and code == lock.BUSY_EXIT and not own, box=b and b[1][:200], exit=code, windows=len(own))

	# 1. The window open.
	p0, pid, hwnd = start_app(app)
	m.step('the window open: it holds the lock', hwnd is not None and lock_held(lock.NAME))
	if hwnd is None:
		kill_under(app)
		return
	refused_start('window open: a second start')
	m.step('window open: still one window', len(app_windows(app)) == 1, windows=len(app_windows(app)))
	db = os.path.join(out, 'other program.sqlite')
	code = ('import sys\nimport instance_lock, preproc_archive\ntry:\n    preproc_archive._connect(sys.argv[1], create=True)\n'
	        '    print("connected")\nexcept instance_lock.Busy:\n    print("busy")\n')
	env = dict(os.environ, FFTCALCULATOR_CONFIG=os.path.join(app, 'fftcalculator_config.json'), MPLBACKEND='Agg')
	env.pop(lock.ENV, None)
	r = subprocess.run([L.prog(app, 'python', 'python.exe'), '-I', '-c', code, db], cwd=L.prog(app, 'app'), env=env,
	                   capture_output=True, text=True, timeout=180, creationflags=0x08000000)    # CREATE_NO_WINDOW
	m.step('window open: a program opening a database is refused (instance_lock.Busy), the database not made',
	       r.stdout.strip() == 'busy' and not os.path.exists(db), said=r.stdout.strip(), err=r.stderr[-600:])
	m.step('the window closed: the lock gone', close_app(pid, hwnd) and not lock_held(lock.NAME))

	# 2. A Setup wizard on its first page.
	was = installed_files(app)
	proc = subprocess.Popen([ctx['new'], f'/LOG={os.path.join(out, "one_lock_setup.log")}'])
	drv = Driver(m, proc, 'one_lock_setup')
	wiz = drv.wizard()
	m.step('a Setup wizard open on its first page holds the lock', wiz is not None and lock_held(lock.NAME))
	if wiz:
		drv.shot(wiz, 'first_page')
		refused_start('Setup wizard open')
		click(drv.button(wiz, 'Cancel'))
		b = drv.box(20)
		if b:
			drv.answer(b[0], ('Yes',), (6,))
	try:
		proc.wait(60)
	except subprocess.TimeoutExpired:
		subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], capture_output=True)
	make.wait_pids(drv.pids, 60)
	now = installed_files(app)
	m.step('the wizard cancelled: the lock gone, the install as it was', not lock_held(lock.NAME) and now == was,
	       changed=sorted(k for k in set(was) | set(now) if was.get(k) != now.get(k))[:5])

	# 3. The uninstaller waiting at "Also delete the database?".
	info = make.installed() or {}
	proc = subprocess.Popen([info['uninstall'], f'/LOG={os.path.join(out, "one_lock_uninstall.log")}'])
	drv = Driver(m, proc, 'one_lock_uninstall')
	b = drv.box(60)
	sure = b is not None and 'completely remove' in b[1]
	if sure:
		drv.answer(b[0], ('Yes',), (6,))
	b = drv.box(120) if sure else None
	asked = b is not None and 'Also delete the database' in b[1]
	missing = M.compare_with_stage(app, False)[0]
	m.step('the uninstaller waiting at "Also delete the database?" holds the lock, nothing removed yet',
	       asked and lock_held(lock.NAME) and not missing, box=b and b[1][:160], missing=missing[:5])
	if asked:
		drv.shot(b[0], 'database_question')
		refused_start('uninstaller waiting')
		drv.answer(b[0], ('No',), (7,))
		done = drv.box(300)
		if done:
			drv.answer(done[0], ('OK',), (1,))
	try:
		proc.wait(120)
	except subprocess.TimeoutExpired:
		subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], capture_output=True)
	make.wait_pids(drv.pids, 120)
	time.sleep(2)
	m.step('answered No: the uninstall finishes (everything gone, the database kept), the lock gone',
	       make.installed() is None and not os.path.exists(L.prog(app)) and os.path.isdir(data)
	       and not lock_held(lock.NAME), registered=make.installed() is not None, program_left=os.path.exists(L.prog(app)))
	if make.installed():
		M.uninstall_and_measure(m, app)


SCENARIOS = {'make_install': v_make_install, 'wizard_upgrade': v_wizard_upgrade, 'unicode_window': v_unicode_window, 'cancel': v_cancel, 'quiet_string': v_quiet_string, 'running': v_running,
             'damaged': v_damaged, 'drive_root': v_drive_root, 'one_lock': v_one_lock}
