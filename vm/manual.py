"""vmlab-manual: a VM for Graham to use by hand, kept apart from the VM the automated tests use.

  vmlab-manual create                 a linked clone of vmlab-win11's clean 'base', named vmlab-win11-manual, with its
                                      own snapshot 'clean' (seconds: it shares vmlab-win11's disk)
  vmlab-manual prepare <setup.exe>    from 'clean': install that Setup, download a week of MMS data in the VM with the
          [--start 2019-08-12]        app's own acquisition (B, E and FGM for one probe), then shut down and take the
          [--days 7] [--probe 1]      snapshot 'ready'. The Setup's copy stays in the user's Downloads for a live install
  vmlab-manual open [--at clean|ready] [--confirm]
                                      (back to that snapshot first, if given; --confirm asks first) start the VM in a
                                      window on this desktop and keep it nudged until it is shut down; this command
                                      returns once it is up
  vmlab-manual shortcuts              put two shortcuts on this PC's desktop and in its Start menu: "FFTCalculator
                                      manual VM" (open) and "... - back to ready" (open --at ready --confirm)
  vmlab-manual close                  shut it down (Windows' own shutdown inside the VM does the same)
  vmlab-manual status                 its state, its snapshots and whether its nudge runs
  vmlab-manual destroy                delete it (vmlab-win11 is not touched)

The two methods:
  automated   vm/vmlab, installer/setup_only_tests/run, installer/uninstall_only_tests/run, app_only_tests/run: they
              use vmlab-win11, reset it to 'base' for every run and never open a window. Nobody uses it by hand.
  manual      this file: vmlab-win11-manual, opened in a window, changed freely, back to 'clean' or 'ready' at will.

One VM at a time (a 32 GB PC): open and prepare refuse while any other vmlab VM runs, and vmlab.bring_up and
vmlab.reset refuse while this one runs. Either VM is nudged while it runs (VirtualBox #1003, vmlab.py's _Nudge): here
by a process of its own, started by open, that ends when the VM is off. Open the VM with `vmlab-manual open`, not
VirtualBox Manager: a VM started there is not nudged and can stall for minutes.

Nothing of this PC reaches the VM (no shared folder, clipboard or drag and drop): the Setup is copied in by guest
control, and the VM downloads its own MMS data from CDAWeb.

vmlab-win11-manual is a linked clone, so it needs vmlab-win11's 'base' snapshot: delete or retake 'base' only after
`vmlab-manual destroy`.

Closing the VM's window shuts Windows down in it (VirtualBox's own choice there, set by create and open); saving the
machine state is not offered, since saving a running VM's state failed under Hyper-V (measured 2026-12-09, vmlab.py's
cmd_snapshot).

Runs under the repo's Windows venv: vm/vmlab-manual in WSL, vm\\vmlab-manual.cmd in cmd or PowerShell.
"""
import argparse
import datetime
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vmlab  # noqa: E402
from vmlab import Fail, say  # noqa: E402

SOURCE_PROFILE = 'win11'
SHORTCUT = 'FFTCalculator manual VM'
CLEAN, READY = 'clean', 'ready'
REPORT_EVERY = 600                       # seconds between the nudge process's reports on the guest clock
MIN_FREE_GB = 20                         # what the week's download needs on the guest's data drive, with room to spare
UNINSTALL_KEY = r'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{22763021-5EF8-4BED-B50A-31408F38F271}_is1'


def manual_profile():
	"""vmlab-win11's profile (same user, drives, locale) under the name win11-manual: VM vmlab-win11-manual."""
	p = dict(vmlab.profile(SOURCE_PROFILE))
	p['name'] = vmlab.MANUAL_VM[len('vmlab-'):]
	return p


def other_running_vms():
	"""The vmlab VMs other than this one that are running."""
	out = vmlab.vbm('list', 'runningvms', quiet=True, timeout=60)
	names = [line.split('"')[1] for line in out.splitlines() if line.count('"') >= 2]
	return [n for n in names if n.startswith('vmlab-') and n != vmlab.MANUAL_VM]


def refuse_beside_others():
	others = other_running_vms()
	if others:
		raise Fail(f'{", ".join(others)} is running (an automated test?). One VM at a time: wait until it is off.')


# ------------------------------------------------------------------------------------------------------------- nudge

def nudge_pid_file(lab):
	return os.path.join(lab.cache, 'manual-nudge.pid')


def nudge_running(lab):
	"""The pid of the nudge process this file started, while it still runs; else None."""
	try:
		with open(nudge_pid_file(lab), encoding='ascii') as fh:
			pid = int(fh.read().strip())
	except (OSError, ValueError):
		return None
	out = subprocess.run(['tasklist', '/FI', f'PID eq {pid}', '/FO', 'CSV', '/NH'], capture_output=True, text=True,
	                     errors='replace', timeout=60).stdout
	return pid if f'"{pid}"' in out else None


def start_nudge(lab):
	"""Start `manual.py nudge` as a process of its own: no window, not ended by closing a console or a WSL shell.
	It logs to <lab>/runs/manual-nudge-<time>.log and ends when the VM is off."""
	if nudge_running(lab):
		return
	log = os.path.join(lab.runs, f'manual-nudge-{datetime.datetime.now():%Y%m%d-%H%M%S}.log')
	flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
	argv = [sys.executable, '-u', '-I', '-X', 'utf8', os.path.abspath(__file__), 'nudge']
	if lab.home != os.environ.get('VMLAB_HOME'):
		argv[-1:-1] = ['--lab', lab.home]
	with open(log, 'w', encoding='utf-8') as out:
		try:                             # out of WSL's job too, when Windows allows it
			proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
			                        creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
		except OSError:
			proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
			                        creationflags=flags, close_fds=True)
	with open(nudge_pid_file(lab), 'w', encoding='ascii') as fh:
		fh.write(str(proc.pid))
	say(f'Nudging {vmlab.MANUAL_VM} until it is off (process {proc.pid}, log {log}).')


def cmd_nudge(args):
	"""The nudge process itself: vmlab's _Nudge on this VM, a report on the guest clock every REPORT_EVERY s."""
	lab, name = vmlab.find_lab(args.lab), vmlab.MANUAL_VM
	say(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S} nudging {name}')
	nudger = vmlab._Nudge(name)
	last_report = time.monotonic()
	while nudger.thread.is_alive() and vmlab.running(name):
		nudger.thread.join(30)
		if time.monotonic() - last_report >= REPORT_EVERY and vmlab.running(name):
			nudger.report()
			last_report = time.monotonic()
	nudger.end()
	say(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {name} is off; {nudger.calls} nudges ({nudger.slow} slow)')
	try:
		os.remove(nudge_pid_file(lab))
	except OSError:
		pass
	return 0


# -------------------------------------------------------------------------------------------------------- the VM

def cmd_create(args):
	lab, p = vmlab.find_lab(args.lab), manual_profile()
	source = vmlab._require_vm(vmlab.profile(SOURCE_PROFILE))
	name = vmlab.vm_name(p)
	if vmlab.registered(name):
		say(f'{name} exists already (snapshots: {", ".join(vmlab.snapshots(name)) or "none"}); nothing changed.')
		return 0
	vmlab.vbm('clonevm', source, '--snapshot', vmlab.BASE, '--options', 'link', '--name', name,
	          '--basefolder', lab.vms, '--register', timeout=1800)
	vmlab.isolate(name)
	leaks = vmlab.isolation_leaks(lab, name)
	if leaks:
		raise Fail(f'{name} could reach this PC: {leaks}')
	window_close_shuts_down(name)
	vmlab.vbm('snapshot', name, 'take', CLEAN, timeout=900)
	say(f'{name}: a linked clone of {source}\'s {vmlab.BASE!r}, with its own snapshot {CLEAN!r}. '
	    f'Next: vmlab-manual prepare <setup.exe>, or vmlab-manual open.')
	return 0


def window_close_shuts_down(name):
	"""VirtualBox's window: closing it shuts Windows down in the VM (the default), and never saves the machine state."""
	vmlab.vbm('setextradata', name, 'GUI/DefaultCloseAction', 'Shutdown', quiet=True)
	vmlab.vbm('setextradata', name, 'GUI/RestrictedCloseActions', 'SaveState', quiet=True)


def restore(lab, p, snapshot):
	"""Power the VM off and go back to `snapshot`."""
	name = vmlab._require_vm(p)
	if snapshot not in vmlab.snapshots(name):
		raise Fail(f'{name} has no snapshot {snapshot!r} (it has: {", ".join(vmlab.snapshots(name)) or "none"})')
	vmlab.power_off(name, gracefully=False)
	vmlab.vbm('snapshot', name, 'restore', snapshot, timeout=900)


def cmd_open(args):
	lab, p = vmlab.find_lab(args.lab), manual_profile()
	name = vmlab._require_vm(p)
	refuse_beside_others()
	window_close_shuts_down(name)
	if args.at and args.confirm:
		answer = input(f'Go back to {name}\'s snapshot {args.at!r}? Everything done in the VM since then is lost. [y/N] ')
		if answer.strip().lower() not in ('y', 'yes'):
			say('Nothing changed.')
			return 1
	if args.at:
		restore(lab, p, args.at)
	elif vmlab.running(name):
		start_nudge(lab)
		say(f'{name} is open already.')
		return 0
	guest = vmlab.bring_up(lab, p, gui=True)        # nudged by this process while it boots
	start_nudge(lab)
	vmlab._nudges.pop(name).end()                    # the nudge process carries on alone
	guest.wait_desktop()
	say(f'{name} is open on this desktop{f" at {args.at!r}" if args.at else ""}. Shut it down from its Start menu or '
	    f'with vmlab-manual close; vmlab-manual open --at {READY} goes back to the prepared state.')
	return 0


def cmd_shortcuts(args):
	"""Two shortcuts to vmlab-manual.cmd, on this PC's desktop and in its Start menu: one opens the VM as it is, one
	goes back to 'ready' first (asking). Each is one double-click, or Start, its name, Enter."""
	cmd_file = os.path.join(HERE, 'vmlab-manual.cmd')
	icon = os.path.join(vmlab.vbox_dir(), 'VirtualBox.exe') + ',0'
	links = [(SHORTCUT, '', 'Open the VM for use by hand, as it is'),
	         (f'{SHORTCUT} - back to ready', f'open --at {READY} --confirm',
	          f'Open the VM for use by hand at its {READY!r} snapshot (asks first)')]
	q = vmlab._ps_quote
	body = ['$shell = New-Object -ComObject WScript.Shell',
	        '$folders = @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))',
	        'foreach ($folder in $folders) {']
	for title, arguments, description in links:
		body += [f'	$link = $shell.CreateShortcut((Join-Path $folder {q(title + ".lnk")}))',
		         f'	$link.TargetPath = {q(cmd_file)}', f'	$link.Arguments = {q(arguments)}',
		         f'	$link.WorkingDirectory = {q(HERE)}', f'	$link.IconLocation = {q(icon)}',
		         f'	$link.Description = {q(description)}', '	$link.Save()',
		         '	Write-Output $link.FullName']
	body.append('}')
	r = subprocess.run([vmlab.PS_EXE, '-NoProfile', '-NonInteractive', '-Command', '\n'.join(body)], capture_output=True,
	                   text=True, encoding='utf-8', errors='replace', timeout=120)
	if r.returncode != 0:
		raise Fail(f'the shortcuts were not made: {(r.stderr or r.stdout).strip()[-600:]}')
	for line in r.stdout.splitlines():
		say(f'  {line}')
	say(f'Double-click "{SHORTCUT}" (or Start, type "manual VM", Enter) to open the VM. Run this again if the repo moves.')
	return 0


def cmd_close(args):
	lab, p = vmlab.find_lab(args.lab), manual_profile()
	vmlab.power_off(vmlab._require_vm(p))
	say(f'{vmlab.MANUAL_VM} is off.')
	return 0


def cmd_status(args):
	lab, name = vmlab.find_lab(args.lab), vmlab.MANUAL_VM
	state = vmlab.vm_state(name)
	if state is None:
		say(f'{name} does not exist: vmlab-manual create')
		return 0
	pid = nudge_running(lab)
	say(f'{name}: {state}; snapshots: {", ".join(vmlab.snapshots(name)) or "none"}; '
	    f'nudge: {f"process {pid}" if pid else "not running"}')
	return 0


def cmd_destroy(args):
	lab, p = vmlab.find_lab(args.lab), manual_profile()
	vmlab.destroy(lab, p)
	say(f'{vmlab.MANUAL_VM} deleted; vmlab-win11 is as it was.')
	return 0


# ----------------------------------------------------------------------------------------------------------- prepare

def cmd_prepare(args):
	lab, p = vmlab.find_lab(args.lab), manual_profile()
	name = vmlab._require_vm(p)
	setup = os.path.abspath(args.setup)
	if not os.path.isfile(setup):
		raise Fail(f'No Setup at {setup}')
	start = datetime.date.fromisoformat(args.start)
	refuse_beside_others()
	run_dir = os.path.join(lab.runs, f'manual-prepare-{datetime.datetime.now():%Y%m%d-%H%M%S}')
	os.makedirs(run_dir)
	say(f'Preparing {name} from {CLEAN!r}: {os.path.basename(setup)}, then MMS{args.probe} B, E and FGM for '
	    f'{start} and the {args.days - 1} days after. Results: {run_dir}')
	restore(lab, p, CLEAN)
	guest = vmlab.bring_up(lab, p)                    # headless, nudged by this process
	guest.wait_desktop()

	rc, out = guest.script('Write-Output ([Environment]::GetFolderPath("UserProfile"))', timeout=60, host_timeout=120)
	downloads = out.strip().splitlines()[-1] + '\\Downloads'
	guest.push(setup, downloads)
	setup_guest = downloads + '\\' + os.path.basename(setup)
	guest.push(os.path.join(HERE, 'guest', 'windows', 'manual_install.ps1'), vmlab.GUEST_IO)
	rc = guest.run([vmlab.PS_EXE, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', vmlab.GUEST_IO + '\\manual_install.ps1',
	                '-Setup', setup_guest, '-Log', vmlab.GUEST_IO + '\\setup.log'], desktop=True, timeout=1800)
	if rc != 0:
		raise Fail(f'Setup did not install in {name} (exit {rc}); the VM is left running.')
	rc, out = guest.script(f'Write-Output ("VMLAB-INSTALL " + (Get-ItemProperty {vmlab._ps_quote(UNINSTALL_KEY)}).InstallLocation)',
	                       timeout=60, host_timeout=120)
	install = [line[len('VMLAB-INSTALL '):].strip().rstrip('\\') for line in out.splitlines() if line.startswith('VMLAB-INSTALL ')]
	if not install or not install[0]:
		raise Fail(f'Setup finished, but {name} has no install folder registered: {out.strip()[-300:]}')
	install = install[0]
	say(f'Installed in {install}; the Setup stays at {setup_guest}.')

	guest.push(os.path.join(HERE, 'guest', 'windows', 'manual_download.py'), vmlab.GUEST_IO)
	python = install + '\\program\\python\\python.exe'
	log_guest = vmlab.GUEST_IO + '\\manual_download.log'
	rc = guest.run([python, '-I', '-X', 'utf8', vmlab.GUEST_IO + '\\manual_download.py', install, start.isoformat(),
	                str(args.days), str(args.probe), log_guest, str(MIN_FREE_GB)], timeout=6 * 3600)
	for guest_file in (log_guest, vmlab.GUEST_IO + '\\setup.log'):
		try:
			guest._copy_out(guest_file, run_dir)
		except Fail as exc:
			say(f'  not copied out: {exc}')
	if rc != 0:
		raise Fail(f'The download in {name} ended with exit {rc}; {run_dir} has its log. The VM is left running.')

	say(f'Shutting {name} down for the snapshot {READY!r}...')
	vmlab.power_off(name, gracefully=True)
	if READY in vmlab.snapshots(name):
		vmlab.vbm('snapshot', name, 'delete', READY, timeout=1800)
	vmlab.vbm('snapshot', name, 'take', READY, '--description',
	          f'{os.path.basename(setup)} installed; MMS{args.probe} B, E, FGM {start} + {args.days} days', timeout=1800)
	say(f'{name}: snapshot {READY!r} taken. vmlab-manual open --at {READY} opens it.')
	return 0


def parse(argv):
	ap = argparse.ArgumentParser(prog='vmlab-manual', description=__doc__.split('\n\n')[0],
	                             formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
	ap.add_argument('--lab')
	sub = ap.add_subparsers(dest='cmd', required=True)
	for name, fn in (('create', cmd_create), ('close', cmd_close), ('status', cmd_status), ('destroy', cmd_destroy),
	                 ('nudge', cmd_nudge), ('shortcuts', cmd_shortcuts)):
		sub.add_parser(name).set_defaults(fn=fn)
	s = sub.add_parser('open')
	s.add_argument('--at', choices=(CLEAN, READY))
	s.add_argument('--confirm', action='store_true', help='with --at: ask before going back to the snapshot')
	s.set_defaults(fn=cmd_open)
	s = sub.add_parser('prepare')
	s.add_argument('setup')
	s.add_argument('--start', default='2019-08-12')
	s.add_argument('--days', type=int, default=7)
	s.add_argument('--probe', type=int, choices=(1, 2, 3, 4), default=1)
	s.set_defaults(fn=cmd_prepare)
	return ap.parse_args(argv)


def main(argv):
	args = parse(argv)
	try:
		return args.fn(args)
	except Fail as exc:
		print(f'vmlab-manual: {exc}', file=sys.stderr)
		return 2


if __name__ == '__main__':
	sys.exit(main(sys.argv[1:]))
