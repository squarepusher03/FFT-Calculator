"""The installer's tasks, behind the repo's Makefile (WSL, Git Bash) and make.cmd (cmd, PowerShell):

  make               this list
  make installer     build <data>/installer_build/output/FFTCalculator-Setup-<yyyy.mm.dd>.exe
  make install       open the newest Setup's wizard (install or upgrade for this Windows user)
  make uninstall     run the installed FFTCalculator's own uninstaller (it asks about the database; No keeps it)
  make check         prove the newest Setup end to end in a test folder, then remove it (installer/checks/)
  make check-all     every install, upgrade and uninstall case, silently (about 30 min; make check-all VISIBLE=1 adds the wizard,
                     interactive uninstall and running-window cases, which put windows on the desktop)
  make clean        delete the build's staging, temp and test folders (keeps the Setups and the downloads)

Runs under the Windows venv Python (make passes it). Standard library only.

No drive is written into this file. <data> is the folder above the CDF folder in the app's own settings file
(app_config's cdf_dir, E:/FFTCalculator/pydata on Graham's PC): the build, its downloads and the test installs go
there, on whatever drive the data was put on. Setup and the installed app choose their own temp folders (see
installer/README.md); nothing here overrides TEMP.
"""
import functools
import glob
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)



def _cdf_dir():
	"""The CDF folder the app's settings file names (app_config.cdf_dir), in the Windows form 'X:/...'."""
	if REPO not in sys.path:
		sys.path.append(REPO)
	import app_config
	return app_config.native_path(app_config.cdf_dir(), nt=True).rstrip('/')


CDF_DIR = _cdf_dir()
DATA_HOME = CDF_DIR.rsplit('/', 1)[0]                   # E:/FFTCalculator on Graham's PC
BUILD_ROOT = f'{DATA_HOME}/installer_build'
DOWNLOADS = f'{CDF_DIR}/_installer_downloads'
UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall'


@functools.lru_cache(maxsize=None)
def app_id():
	"""The AppId FFTCalculator.iss installs under (one source of truth), without Inno's doubled leading brace."""
	with open(os.path.join(HERE, 'FFTCalculator.iss'), encoding='utf-8') as fh:
		m = re.search(r'^AppId=\{(\{[0-9A-F-]+\})', fh.read(), re.M | re.I)
	return m.group(1)


def installed():
	"""{'location', 'uninstall', 'version'} of FFTCalculator installed for this user, or None."""
	import winreg
	try:
		with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf'{UNINSTALL_KEY}\{app_id()}_is1') as k:
			get = lambda n: winreg.QueryValueEx(k, n)[0]
			return {'location': get('InstallLocation').rstrip('\\'), 'uninstall': get('UninstallString').strip('"'),
			        'version': get('DisplayVersion')}
	except OSError:
		return None


def newest_setup(build_root=BUILD_ROOT):
	found = glob.glob(os.path.join(build_root, 'output', 'FFTCalculator-Setup-*.exe'))
	return max(found, key=os.path.getmtime) if found else None


def setup_version(setup):
	return re.match(r'FFTCalculator-Setup-(.+)\.exe$', os.path.basename(setup)).group(1)


def _running_images():
	out = subprocess.run(['tasklist', '/FO', 'CSV', '/NH'], capture_output=True, text=True, errors='replace').stdout
	return [line.split('","')[0].strip('"').lower() for line in out.splitlines() if line]


def children_of(pid):
	"""['<pid> <image name>'] of the processes `pid` started that are still running."""
	out = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
	                      f'Get-CimInstance Win32_Process -Filter "ParentProcessId={int(pid)}" | '
	                      'ForEach-Object { "$($_.ProcessId) $($_.Name)" }'],
	                     capture_output=True, text=True, errors='replace').stdout
	return [line.strip() for line in out.splitlines() if line.strip()[:1].isdigit()]


def wait_pids(pids, timeout):
	"""Wait until every process in `pids` has exited; False if the timeout came first."""
	import ctypes
	from ctypes import wintypes
	k32 = ctypes.WinDLL('kernel32', use_last_error=True)
	k32.OpenProcess.restype = wintypes.HANDLE
	k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
	k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
	k32.CloseHandle.argtypes = [wintypes.HANDLE]
	deadline = time.monotonic() + timeout
	for pid in pids:
		h = k32.OpenProcess(0x00100000, False, pid)            # SYNCHRONIZE; no handle = already gone
		if not h:
			continue
		try:
			if k32.WaitForSingleObject(h, int(max(0.0, deadline - time.monotonic()) * 1000)) != 0:
				return False
		finally:
			k32.CloseHandle(h)
	return True


def run_uninstaller(info, silent=False, timeout=1800, extra=()):
	"""Run the install's unins000.exe and wait until the uninstall has really finished. Inno's uninstaller starts a
	copy of itself from %TEMP% (_unins.tmp); the copy removes the uninstall entry first, then the files, and finally
	unins000.exe (about 22 s for this app, measured 2026-11-30; silently, the first process waits for the copy). So:
	wait for the processes the first one started, by PID (not by name: every Inno app's uninstaller is unins000.exe),
	then require the entry and unins000.exe to be gone.
	The timeout covers an interactive run where the confirmation stays unanswered.
	Returns (first process's exit code, finished, ['<pid> <name>'] of the copy it started)."""
	args = [info['uninstall']] + (['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'] if silent else []) + list(extra)
	p = subprocess.Popen(args)
	rc = p.wait()
	kids = children_of(p.pid)
	t0 = time.monotonic()
	if kids:
		if not wait_pids([int(k.split()[0]) for k in kids], timeout):
			return rc, False, kids
	else:
		# Fallback, should the copy not show as the first process's child: wait while a process with the copy's own
		# name runs (_unins.tmp in Inno 6; _iu*.tmp in older versions), never any *.tmp or any unins000.exe.
		while time.monotonic() - t0 < timeout and any(
				n == '_unins.tmp' or (n.startswith('_iu') and n.endswith('.tmp')) for n in _running_images()):
			time.sleep(1)
		kids = ['(not found as a child; waited by name)']
	t1 = time.monotonic()
	while time.monotonic() - t1 < 10:                          # the file system catching up with the last delete
		if installed() is None and not os.path.exists(info['uninstall']):
			return rc, True, kids
		time.sleep(0.5)
	return rc, False, kids


# --------------------------------------------------------------------------------------------------- targets

def t_help(_args):
	print(__doc__.split('\n\n')[1].rstrip())
	return 0


def t_installer(args):
	import build_installer
	rc = build_installer.main(args)
	setup = newest_setup()
	if rc == 0 and setup:
		print(f'\nBuilt {setup} ({os.path.getsize(setup) / 1e6:.1f} MB). Next: make check, or make install.')
	return rc


def t_install(_args):
	setup = newest_setup()
	if not setup:
		print('No Setup built yet: run  make installer')
		return 1
	now = installed()
	print(f'Opening {os.path.basename(setup)}' + (f' (upgrades {now["version"]} in {now["location"]})' if now else ''))
	rc = subprocess.run([setup]).returncode
	after = installed()
	print(f'Installed {after["version"]} in {after["location"]}' if after and rc == 0 else f'Setup exited {rc}; '
	      + ('FFTCalculator is installed.' if after else 'nothing is installed.'))
	return rc


def t_uninstall(_args):
	info = installed()
	if not info:
		print('FFTCalculator is not installed for this Windows user; nothing to remove.')
		return 0
	if not os.path.exists(info['uninstall']):
		return forget_stale(info)
	print(f'Uninstalling FFTCalculator {info["version"]} from {info["location"]} (it asks about the database; No keeps it)...')
	rc, gone, _seen = run_uninstaller(info)
	if not gone:
		print(f'Not uninstalled (cancelled, or the uninstaller exited {rc}).')
		return 1
	# What is really left, measured: the uninstaller's own bookkeeping (entry and unins000.exe gone) is not the verdict.
	left = sorted(os.listdir(info['location'])) if os.path.isdir(info['location']) else []
	if not left and not os.path.exists(info['location']):
		print(f'Uninstalled; {info["location"]} is gone.')
	else:
		print(f'Uninstalled, but {info["location"]} is still there, holding: {", ".join(left[:10]) or "nothing"}.\n'
		      'These are files FFTCalculator did not install (yours, or a program still using the folder); '
		      'delete the folder by hand once you have checked them.')
	return 0


def forget_stale(info):
	"""The uninstall entry names a folder whose uninstaller is gone (deleted by hand): nothing is left to run, so the
	entry, the remembered data folder and shortcuts pointing into that folder are removed, as the uninstall would."""
	import winreg
	print(f'FFTCalculator {info["version"]} is registered in {info["location"]}, but its uninstaller is gone '
	      '(the folder was deleted by hand). Removing what still points there:')
	for sub in (rf'{UNINSTALL_KEY}\{app_id()}_is1', r'Software\FFTCalculator'):
		try:
			winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
			print(f'  registry key HKCU\\{sub}')
		except OSError:
			pass
	from checks import lifecycle
	where = os.path.normcase(os.path.join(info['location'], ''))
	for place, lnk in (lifecycle.shortcuts() or {}).items():
		if lnk and os.path.normcase(lnk['target']).startswith(where):
			os.remove(lnk['file'])
			print(f'  shortcut {lnk["file"]}')
	print('Done; the database was not touched.')
	return 0


def t_check(args):
	from checks import lifecycle
	return lifecycle.main(args)


def t_clean(args):
	root = os.path.abspath(args[0] if args else BUILD_ROOT)
	# Only a folder a build made is cleaned: never a drive root, never a folder without the build's output\ or report.
	if os.path.dirname(root) == root or not (os.path.isdir(os.path.join(root, 'output'))
	                                         or os.path.isfile(os.path.join(root, 'build_report.json'))):
		print(f'{root} does not look like the installer build folder (no output\\ or build_report.json); '
		      'nothing deleted.')
		return 1
	total = 0
	for name in ('stage', 'tmp', 'tests'):
		p = os.path.join(root, name)
		if os.path.isdir(p):
			size = sum(os.path.getsize(os.path.join(d, f)) for d, _s, fs in os.walk(p) for f in fs)
			shutil.rmtree(p)
			total += size
			print(f'deleted {p} ({size / 1e6:.1f} MB)')
	print(f'freed {total / 1e6:.1f} MB; kept {os.path.join(root, "output")} and the download cache')
	return 0


def t_check_all(args):
	from checks import matrix
	return matrix.main(args)


TARGETS = {'help': t_help, 'installer': t_installer, 'install': t_install, 'uninstall': t_uninstall,
           'check': t_check, 'check-all': t_check_all, 'clean': t_clean}


def main(argv):
	if os.name != 'nt':
		sys.exit('make.py runs under the Windows venv Python (the Makefile passes it).')
	if os.getcwd().startswith('\\\\'):
		sys.exit('Run make from the repo on a Windows drive (e.g. /mnt/c/...), not from a \\\\wsl$ path.')
	name = argv[0] if argv else 'help'
	if name not in TARGETS:
		print(f'unknown target {name!r}\n')
		t_help([])
		return 2
	if name in ('installer', 'install', 'uninstall', 'clean'):
		# A build rewrites the stage the tests compare against, and these change the install or tests\ under a
		# running test: they wait for no one, they refuse while a test holds the install-test lock (checks/test_lock.py).
		from checks import test_lock
		sess = test_lock.Session(f'make {name}', clear=False)
		refusal = sess.start()
		if refusal:
			print(refusal)
			return 1
		try:
			return TARGETS[name](argv[1:])
		finally:
			sess.finish()
	return TARGETS[name](argv[1:])


if __name__ == '__main__':
	sys.exit(main(sys.argv[1:]))
