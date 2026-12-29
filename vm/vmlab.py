"""vmlab: FFTCalculator's test VMs, built and driven from the command line (VirtualBox).

  vmlab init [folder]               make the lab, where the VMs and results live (default: the folder above the
                                    settings' cdf_dir, plus \\vmlab; any folder on any drive with 100+ GB free)
  vmlab list                        the profiles in vm/profiles.toml and the state of each VM
  vmlab fetch <profile>             Ubuntu: download the cloud image and check it against Ubuntu's SHA256SUMS
                                    Windows: say which ISO to put where
  vmlab iso-info <iso>              what VirtualBox sees in a Windows ISO (version, editions)
  vmlab build <profile> [--gui]     make the VM from nothing: install, provision, snapshot 'base' (unattended)
  vmlab up|down <profile> [--gui]   start (and wait until it answers) / shut down
  vmlab reset <profile>             back to the 'base' snapshot and up: a clean machine for each test
  vmlab snapshot <profile> <name>   save the VM's state under a name (reset --to <name> goes back to it)
  vmlab run <profile> [--admin] [--desktop] [--cwd DIR] -- <command...>
                                    run a command in the VM as the test user, print its output, exit with its code;
                                    --desktop runs it on the test user's visible desktop
  vmlab push <profile> <host path> <guest folder>     copy a file or folder into the VM
  vmlab pull <profile> <guest path> <host folder>     copy a file or folder out of the VM
  vmlab stage <profile>             Windows: put the newest Setup, the installer checks and a Python into the VM;
                                    Ubuntu: the app's source in the test user's home
  vmlab check <profile> [target]    reset, stage, then run `make.py <target>` (check, check-all...) in the VM on its
                                    desktop and copy its reports to <lab>/runs (Windows 7: Setup run silently)
  vmlab screenshot <profile> [png]  a picture of the VM's screen (watch a headless build)
  vmlab destroy <profile>           delete the VM and its disks

Runs under a Windows Python 3.11+ (the repo's venv: vm/vmlab.cmd in cmd or PowerShell, vm/vmlab in WSL).
Standard library only. Nothing here names a drive: the lab folder is chosen with `vmlab init`.
"""
import argparse
import base64
import codecs
import datetime
import glob
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import string
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import seeds  # noqa: E402

PROFILES = os.path.join(HERE, 'profiles.toml')
POINTER = os.path.join(HERE, 'vmlab.local.json')         # {"lab": "<folder>"}: this checkout's lab (not tracked)
# The VM's own folder for vmlab's scripts and file transfers (provisioning makes it, writable by Users). Nothing on this
# PC is linked into a VM: no shared folder, no network drive, no clipboard (Graham, 2026-12-14: "The VM should not be
# linked up to any external resources, as the point of it is to simulate a fresh environment"). Files cross only by
# guestcontrol copyto/copyfrom, one zip at a time.
GUEST_IO = r'C:\vmlab-io'
BASE = 'base'
MANUAL_VM = 'vmlab-win11-manual'                    # the VM for use by hand (vm/manual.py)
PS_EXE = r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
GUEST_PYTHON = r'C:\vmlab-harness\python'           # the folder provisioning opens to the Users group


class Fail(Exception):
	pass


class GuestHung(Fail):
	"""The guest stopped answering by its own VBox.log (see _Nudge.watch_log), not because of what it was asked to
	run. A suite keeps the evidence (keep_hang_evidence) and reruns once from a clean reset."""


HUNG_EXIT = 75                                      # `vmlab run`'s exit code when the guest hung (app_only_tests/run)


def say(msg):
	print(msg, flush=True)


# ------------------------------------------------------------------------------------------------------------ the lab

def settings_paths():
	"""(cdf_dir, the folder above it) from the repo's settings file, Windows form: where downloads and the default lab
	go, as installer/make.py derives its build and download folders. No drive is assumed."""
	if REPO not in sys.path:
		sys.path.append(REPO)
	import app_config
	cdf = app_config.native_path(app_config.cdf_dir(), nt=True).rstrip('/')
	return cdf, cdf.rsplit('/', 1)[0]


class Lab:
	"""<lab>/vms (VM disks, serial logs, build reports), share (unused since 2026-12-14: no VM links to this PC), keys,
	runs (check results, screenshots), cache (also each Windows VM's io-<profile> staging for copyto/copyfrom). Downloads (Ubuntu images; Windows ISOs, put there by hand) live in
	<cdf_dir>/_vmlab_downloads/{images,isos}, beside the installer build's _installer_downloads."""

	def __init__(self, home):
		self.home = home
		with open(os.path.join(home, 'vmlab.json'), encoding='utf-8') as fh:
			self.cfg = json.load(fh)
		self.password = self.cfg['password']
		for sub in ('vms', 'share', 'keys', 'runs', 'cache'):
			setattr(self, sub, os.path.join(home, sub))
		self.downloads = self.cfg.get('downloads') or os.path.join(home, 'downloads')
		self.isos = os.path.join(self.downloads, 'isos')
		self.images = os.path.join(self.downloads, 'images')
		self.key = os.path.join(self.keys, 'vmlab_ed25519')
		self.password_file = os.path.join(self.keys, 'password.txt')

	def public_key(self):
		with open(self.key + '.pub', encoding='ascii') as fh:
			return fh.read().strip()


def find_lab(arg):
	home = arg or os.environ.get('VMLAB_HOME')
	if not home and os.path.exists(POINTER):
		with open(POINTER, encoding='utf-8') as fh:
			home = json.load(fh)['lab']
	if not home:
		raise Fail('No lab yet: run  vmlab init  (or  vmlab init <folder>, any folder with 100+ GB free).')
	if not os.path.exists(os.path.join(home, 'vmlab.json')):
		raise Fail(f'{home} is not a vmlab lab (no vmlab.json): run  vmlab init {home}')
	return Lab(home)


def cmd_init(args):
	cdf, data_home = settings_paths()
	home = os.path.abspath(args.folder or os.path.join(data_home, 'vmlab'))
	os.makedirs(home, exist_ok=True)
	conf = os.path.join(home, 'vmlab.json')
	if os.path.exists(conf):
		say(f'{home} is already a lab; keeping its password and key.')
	else:
		alphabet = string.ascii_letters + string.digits
		cfg = {'password': ''.join(secrets.choice(alphabet) for _ in range(16)),
		       'created': datetime.datetime.now().isoformat(timespec='seconds'),
		       'downloads': os.path.normpath(os.path.join(cdf, '_vmlab_downloads'))}
		with open(conf, 'w', encoding='utf-8') as fh:
			json.dump(cfg, fh, indent=1)
	lab = Lab(home)
	for sub in ('isos', 'images', 'vms', 'share', 'keys', 'runs', 'cache'):
		os.makedirs(getattr(lab, sub), exist_ok=True)
	with open(lab.password_file, 'w', encoding='ascii', newline='') as fh:
		fh.write(lab.password)
	if not os.path.exists(lab.key):
		keygen = shutil.which('ssh-keygen') or os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'OpenSSH', 'ssh-keygen.exe')
		subprocess.run([keygen, '-q', '-t', 'ed25519', '-N', '', '-C', 'vmlab', '-f', lab.key], check=True)
	# Windows' ssh refuses a private key others can read.
	subprocess.run(['icacls', lab.key, '/inheritance:r', '/grant:r', f'{os.environ["USERNAME"]}:F'],
	               capture_output=True, check=True)
	with open(POINTER, 'w', encoding='utf-8') as fh:
		json.dump({'lab': home}, fh)
	free = shutil.disk_usage(home).free / 1e9
	say(f'Lab ready in {home} ({free:.0f} GB free). Windows ISOs go in {lab.isos}; then  vmlab build <profile>.')
	if free < 100:
		say(f'Warning: {free:.0f} GB free. A Windows VM takes 20-40 GB once installed, Ubuntu with its desktop about 10.')
	return 0


# ------------------------------------------------------------------------------------------------------- the profiles

def load_profiles():
	with open(PROFILES, 'rb') as fh:
		raw = tomllib.load(fh)
	defaults = raw.pop('defaults', {})
	return {name: {**defaults, **p, 'name': name} for name, p in raw.items()}


def profile(name):
	profiles = load_profiles()
	if name not in profiles:
		raise Fail(f'No profile {name!r} in {PROFILES}; there are: {", ".join(profiles)}')
	p = profiles[name]
	sizes = [p.get('os_disk_gb', 0)] + [d['size_gb'] for d in p.get('disks', [])]
	if len(set(sizes)) != len(sizes):
		raise Fail(f'{name}: disk sizes must all differ (the guest tells its disks apart by size): {sizes}')
	if p['os'] == 'windows':
		letters = [d['letter'].upper() for d in p.get('disks', [])] + [c.upper() for c in p['cdrom_letters']]
		if p.get('network_drive'):
			letters.append(p['network_drive'].upper())
		if len(set(letters)) != len(letters) or 'C' in letters:
			raise Fail(f'{name}: drive letters must differ from each other and from C: {letters}')
		if len(p['cdrom_letters']) < 3:
			raise Fail(f'{name}: needs three cdrom_letters (the Windows ISO, the seed and the Guest Additions drive)')
	return p


def vm_name(p):
	return f'vmlab-{p["name"]}'


# --------------------------------------------------------------------------------------------------------- VirtualBox

def vbox_dir():
	"""VirtualBox's folder: the environment's VBOX_MSI_INSTALL_PATH / VBOX_INSTALL_PATH when VBoxManage.exe is there,
	else the registry's InstallDir. A shell started before an upgrade keeps the old variable (WSL takes Windows'
	environment once, at its start): 7.2.22 went to D:\\Program Files while the variable still named C: (2026-12-14)."""
	for env in ('VBOX_MSI_INSTALL_PATH', 'VBOX_INSTALL_PATH'):
		for d in (os.environ.get(env) or '').split(';'):
			if d and os.path.isfile(os.path.join(d, 'VBoxManage.exe')):
				return d
	import winreg
	try:
		with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Oracle\VirtualBox') as k:
			return winreg.QueryValueEx(k, 'InstallDir')[0]
	except OSError:
		raise Fail('VirtualBox is not installed (no HKLM\\SOFTWARE\\Oracle\\VirtualBox). See vm/README.md.')


WEDGED = ("VirtualBox 7.0.0's service can wedge (measured here 2026-12-09: a VM's session stays locked and "
          "showvminfo never returns). With no VM running, end VBoxSVC.exe in Task Manager and run the command again; "
          "a current VirtualBox fixes it (vm/README.md).")


def vbm(*args, check=True, quiet=False, timeout=180):
	"""Run VBoxManage; its stdout (str). Fail with its error when check and it fails, and when it does not answer."""
	exe = os.path.join(vbox_dir(), 'VBoxManage.exe')
	what = ' '.join(str(a) for a in args[:3])
	for attempt in range(10):
		try:
			r = subprocess.run([exe] + [str(a) for a in args], capture_output=True, text=True, encoding='utf-8',
			                   errors='replace', timeout=timeout)
		except subprocess.TimeoutExpired:
			raise Fail(f'VBoxManage {what} ... did not answer in {timeout} s. {WEDGED}')
		# A VM that has just left `list runningvms` can still be "Stopping" for a few seconds.
		if r.returncode == 0 or 'while it is changing the state' not in r.stderr:
			break
		time.sleep(2)
	if check and r.returncode != 0:
		raise Fail(f'VBoxManage {what} ... failed ({r.returncode}):\n{r.stderr.strip()}')
	if not quiet and r.returncode == 0 and os.environ.get('VMLAB_DEBUG'):
		say(f'  VBoxManage {" ".join(str(a) for a in args)}')
	return r.stdout if r.returncode == 0 else ''


def vbox_version():
	m = re.match(r'(\d+)\.(\d+)', vbm('--version'))
	return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


# State comes from `list vms` / `list runningvms`, never from showvminfo, which 7.0.0 can hang on (WEDGED).
def _listed(what, name):
	return any(line.startswith(f'"{name}" ') for line in vbm('list', what, quiet=True).splitlines())


def registered(name):
	return _listed('vms', name)


def running(name):
	return _listed('runningvms', name)


def vm_state(name):
	"""'running', 'off', or None when no such VM is registered."""
	if not registered(name):
		return None
	return 'running' if running(name) else 'off'


def snapshots(name):
	out = vbm('snapshot', name, 'list', '--machinereadable', check=False, quiet=True)
	return re.findall(r'^SnapshotName[-\d]*="(.*)"$', out, re.M)


def wait_off(name, timeout):
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if not running(name):
			return True
		time.sleep(2)
	return False


# VirtualBox #1003 (https://github.com/VirtualBox/virtualbox/issues/1003, open): under Hyper-V (NEM) VirtualBox 7.2.22
# runs every timer of a VM on its last vCPU's thread, and that thread can stay in one hypervisor call for minutes while
# the guest keeps that vCPU busy. No timer fires meanwhile: Windows' clock tick (the HPET) stops and the guest hangs on
# every wait, guest control included. Measured 2026-12-16 21:21: the last vCPU's longest run 183.3 s, exactly
# /TM/VirtualSync/GivenUp; the other three never over 0.95 s; a debugger request brought the guest back. So while this
# process holds a VM up (bring_up to power_off), a thread asks for the last vCPU's instruction pointer once a second
# (50-65 ms each), which takes that thread out of the hypervisor: a stall lasts about a second. `vmlab run`, `push` and
# `pull` nudge for as long as each of them runs, so a suite made of separate vmlab commands (app_only_tests/run) is
# nudged while a command works in the guest. `vmlab up` ends at once, so a VM it leaves running is not nudged.
NUDGE_EVERY = 1.0
_nudges = {}

# A guest that has really hung. VirtualBox writes "Guest seems to be unresponsive" to VBox.log 4 s after the guest's
# last heartbeat, and "Guest is alive" when one comes again. A busy guest is late by seconds; the 12-28 12:38 freeze
# (the app suite, un-nudged) sent none for 13 min, nor did the 12-18 Windows hang. HUNG_AFTER of silence is a hang.
HUNG_AFTER = 300
SILENT, ALIVE = 'Guest seems to be unresponsive', 'Guest is alive'
STALL_SIGNS = re.compile(r'Guest seems to be unresponsive|Guest is alive|AHCI#\d: Port \d reset|Giving up catch-up|'
                         r'Guru Meditation')


class _Nudge:
	def __init__(self, name):
		info = vbm('showvminfo', name, '--machinereadable', quiet=True, timeout=60)
		cpus = re.search(r'^cpus=(\d+)', info, re.M)
		logs = re.search(r'^LogFldr="(.*)"', info, re.M)
		self.name, self.cpu = name, int(cpus.group(1)) - 1 if cpus else 0
		self.log = os.path.join(logs.group(1).replace('\\\\', '\\'), 'VBox.log') if logs else None
		self.stop, self.calls, self.slow = threading.Event(), 0, 0
		self.hung, self.silent_since, self.signs = threading.Event(), None, []
		try:
			self.log_read = os.path.getsize(self.log) if self.log else 0      # only what this run's VM writes from now
		except OSError:
			self.log_read = 0
		self.thread = threading.Thread(target=self._run, name=f'nudge {name}', daemon=True)
		self.thread.start()

	def _run(self):
		argv = [os.path.join(vbox_dir(), 'VBoxManage.exe'), 'debugvm', self.name, 'getregisters', f'--cpu={self.cpu}', 'rip']
		while not self.stop.wait(NUDGE_EVERY):
			t = time.monotonic()
			try:
				r = subprocess.run(argv, capture_output=True, timeout=30)
			except subprocess.TimeoutExpired:
				r = None
			self.calls += 1
			if time.monotonic() - t > 5:
				self.slow += 1
				say(f'  nudge: {self.name} vCPU {self.cpu} took {time.monotonic() - t:.0f} s to answer')
			if r is not None and r.returncode != 0 and not running(self.name):
				return                       # the guest shut itself down
			if self.calls % 10 == 0:
				self.watch_log()

	def watch_log(self):
		"""Read what VBox.log gained since the last look: keep its stall signs, and set `hung` once the guest has sent
		no heartbeat for HUNG_AFTER seconds."""
		try:
			size = os.path.getsize(self.log)
			if size < self.log_read:         # a new VBox.log (the VM was started again)
				self.log_read = 0
			with open(self.log, 'rb') as fh:
				fh.seek(self.log_read)
				added = fh.read(size - self.log_read)
		except (OSError, TypeError):
			return
		end = added.rfind(b'\n') + 1        # a line still being written is read next time
		self.log_read += end
		for line in added[:end].decode('utf-8', 'replace').splitlines():
			if STALL_SIGNS.search(line) and len(self.signs) < 40:
				self.signs.append(f'{datetime.datetime.now():%H:%M:%S} {line.strip()[:160]}')
			if SILENT in line and self.silent_since is None:
				self.silent_since = time.monotonic()
			elif ALIVE in line:
				self.silent_since = None
		if self.silent_since is not None and not self.hung.is_set() and time.monotonic() - self.silent_since > HUNG_AFTER:
			self.hung.set()
			say(f'  {self.name}: no heartbeat from the guest for {HUNG_AFTER // 60} min; it has hung.')

	def report(self):
		"""What the guest's clock lost to stalls over 60 s (/TM/VirtualSync/GivenUp) and the last vCPU's longest
		single run, read before the VM goes off: with the nudge working, 0 s and about a second."""
		out = vbm('debugvm', self.name, 'statistics', f'--pattern=/TM/VirtualSync/GivenUp|/PROF/CPU{self.cpu}/EM/NEMExec',
		          check=False, quiet=True, timeout=60)
		run = re.search(r'cTicksMax="(\d+)"', out)
		if not run:
			return say(f'  nudge: {self.calls} nudges; the VM\'s counters did not answer')
		lost = re.search(r'val="(\d+)"[^>]*GivenUp', out)
		hz = None
		try:
			with open(self.log, encoding='utf-8', errors='replace') as fh:
				hz = re.search(r'u64CpuHz=([\d ]+) \(', fh.read())
		except (OSError, TypeError):
			pass
		longest = f'{int(run.group(1)) / int(hz.group(1).replace(" ", "")):.2f} s' if hz else f'{run.group(1)} TSC ticks'
		say(f'  nudge: {self.calls} nudges ({self.slow} slow); vCPU {self.cpu} longest run {longest}; '
		    f'guest clock lost {int(lost.group(1)) / 1e9 if lost else 0:.1f} s')

	def end(self):
		self.stop.set()
		self.thread.join(40)


def nudge(name):
	"""Keep VM `name`'s timer vCPU nudged while this process runs (see _Nudge)."""
	n = _nudges.get(name)
	if n is None or not n.thread.is_alive():
		_nudges[name] = _Nudge(name)


def guest_hung(name, now_silent=False):
	"""Whether VM `name` has hung by its VBox.log: no heartbeat for HUNG_AFTER s, or (now_silent) none right now."""
	n = _nudges.get(name)
	if n is None:
		return False
	n.watch_log()
	return n.hung.is_set() or (now_silent and n.silent_since is not None)


def keep_hang_evidence(name, dest):
	"""A hung VM's screen, its stall signs and its VBox.log, into `dest`, before it is switched off; the folder."""
	os.makedirs(dest, exist_ok=True)
	vbm('controlvm', name, 'screenshotpng', os.path.join(dest, 'screen.png'), check=False, quiet=True, timeout=60)
	n = _nudges.get(name)
	if n is not None:
		with open(os.path.join(dest, 'stall_signs.txt'), 'w', encoding='utf-8') as fh:
			fh.write('\n'.join(n.signs) + '\n')
		if n.log and os.path.exists(n.log):
			shutil.copyfile(n.log, os.path.join(dest, 'VBox.log'))
	return dest


def power_off(name, gracefully=True):
	n = _nudges.pop(name, None)
	if n is not None and running(name):
		n.report()
	if gracefully and running(name):
		vbm('controlvm', name, 'acpipowerbutton', check=False)
		if wait_off(name, 120):
			if n is not None:
				n.end()
			return
	if n is not None:
		n.end()                              # before poweroff: no debugger request while the VM powers down
	# Always, even when `list runningvms` leaves it out: a VM in Guru Meditation (seen 2026-12-09 after a live snapshot
	# under Hyper-V) is not "running" yet holds its session, and only poweroff ends it. On an off VM it is a no-op.
	vbm('controlvm', name, 'poweroff', check=False, quiet=True, timeout=120)
	if not wait_off(name, 60):
		raise Fail(f'{name} does not power off. {WEDGED}')


# ---------------------------------------------------------------------------------------------------------- building

def find_iso(lab, p, explicit=None):
	if explicit:
		if not os.path.exists(explicit):
			raise Fail(f'No ISO at {explicit}')
		return os.path.abspath(explicit)
	found = sorted(glob.glob(os.path.join(lab.isos, p['iso'])), key=os.path.getmtime)
	if not found:
		raise Fail(f'{p["name"]}: no ISO matching {p["iso"]!r} in {lab.isos}. Put one there (vm/README.md says where '
		           'to get it), or pass --iso <file>.')
	return found[-1]


def _image_paths(lab, p):
	release = p['image_base'].rstrip('/').split('/')[-2]
	folder = os.path.join(lab.images, f'ubuntu-{release}')
	return folder, os.path.join(folder, p['image_file'])


def _download(url, dest):
	tmp = dest + '.part'
	req = urllib.request.Request(url, headers={'User-Agent': 'vmlab'})
	with urllib.request.urlopen(req, timeout=60) as r, open(tmp, 'wb') as out:
		total = int(r.headers.get('Content-Length') or 0)
		done, last = 0, 0.0
		while chunk := r.read(1 << 20):
			out.write(chunk)
			done += len(chunk)
			if time.monotonic() - last > 5:
				last = time.monotonic()
				say(f'  {done / 1e6:,.0f} of {total / 1e6:,.0f} MB')
	os.replace(tmp, dest)


def cmd_fetch(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	if p['os'] == 'windows':
		say(f'{p["name"]} installs from a Windows ISO you supply: put it in {lab.isos} with a name matching '
		    f'{p["iso"]!r}. vm/README.md lists where each one comes from.')
		return 0
	folder, image = _image_paths(lab, p)
	os.makedirs(folder, exist_ok=True)
	sums = os.path.join(folder, 'SHA256SUMS')
	say(f'Fetching {p["image_base"]}SHA256SUMS')
	_download(p['image_base'] + 'SHA256SUMS', sums)
	with open(sums, encoding='utf-8') as fh:
		want = dict((ln.split()[1].lstrip('*'), ln.split()[0]) for ln in fh if len(ln.split()) == 2).get(p['image_file'])
	if not want:
		raise Fail(f'{p["image_file"]} is not listed in {p["image_base"]}SHA256SUMS')
	if not (os.path.exists(image) and _sha256(image) == want):
		say(f'Fetching {p["image_base"]}{p["image_file"]}')
		_download(p['image_base'] + p['image_file'], image)
	got = _sha256(image)
	if got != want:
		os.remove(image)
		raise Fail(f'{p["image_file"]}: sha256 {got} is not the {want} Ubuntu lists; deleted.')
	say(f'{image}: sha256 matches Ubuntu\'s SHA256SUMS ({want[:16]}...)')
	return 0


def _sha256(path):
	h = hashlib.sha256()
	with open(path, 'rb') as fh:
		while chunk := fh.read(1 << 20):
			h.update(chunk)
	return h.hexdigest()


def _windows_updates(lab, p):
	"""[(name on the seed CD, .msu file)] from <isos>/<updates_dir>, in the profile's `updates` order (KB numbers):
	the servicing stack first. The Update Catalog's names (69-72 characters) become '01-kb4490628.msu'."""
	if not p.get('updates_dir'):
		return []
	folder = os.path.join(lab.isos, p['updates_dir'])
	order = [k.lower() for k in p.get('updates', [])]
	def rank(path):
		low = os.path.basename(path).lower()
		hits = [i for i, k in enumerate(order) if k in low]
		return (hits[0] if hits else len(order), low)
	files = sorted(glob.glob(os.path.join(folder, '*.msu')), key=rank)
	out = []
	for i, f in enumerate(files, 1):
		kb = re.search(r'kb\d+', os.path.basename(f).lower())
		out.append((f'{i:02d}-{kb.group(0) if kb else "update"}.msu', f))
	say(f'  {len(out)} update(s) from {folder} go in first: ' + ', '.join(n for n, _ in out) if out else
	    f'  no updates in {folder} (Guest Additions need SHA-2 support; see vm/README.md)')
	return out


def _modifyvm_args(p, serial):
	windows = p['os'] == 'windows'
	graphics = p.get('graphics') or ('vboxsvga' if windows else 'vmsvga')
	args = ['--memory', p['memory_mb'], '--cpus', p['cpus'], '--vram', p['vram_mb'], '--graphicscontroller', graphics,
	        '--firmware', p.get('firmware', 'bios'), '--ioapic', 'on', '--rtc-use-utc', 'off' if windows else 'on',
	        '--nic1', 'nat', '--nic-type1', '82540EM', '--usb-ohci', 'on', '--mouse', 'usbtablet', *ISOLATION_ARGS,
	        '--uart1', '0x3F8', '4', '--uart-mode1', 'file', serial,
	        '--boot1', 'dvd' if windows else 'disk', '--boot2', 'disk' if windows else 'none', '--boot3', 'none', '--boot4', 'none']
	args += ['--audio-enabled', 'off'] if vbox_version() >= (7, 1) else ['--audio', 'none']
	if windows:            # without an HPET, Windows 11 26H2's setup bugchecked 0x5C HAL_INITIALIZATION_FAILED (2026-12-14)
		args += ['--hpet', 'on']
	if p.get('tpm'):
		args += ['--tpm-type', p['tpm']]
	if not windows:
		args += ['--nat-pf1', f'ssh,tcp,127.0.0.1,{p["ssh_port"]},,22']
	return args


# Nothing from this PC (Graham, 2026-12-14): no clipboard, no drag and drop, and NAT does not reach this PC's localhost.
ISOLATION_ARGS = ['--clipboard-mode', 'disabled', '--drag-and-drop', 'disabled', '--nat-localhostreachable1', 'off']
_LEAKS = {'NAT reaches this PC\'s localhost': r'<NAT\b[^>]*\blocalhost-reachable="true"',
          'a shared folder': r'<SharedFolder\b',
          'clipboard or drag and drop on': r'<(?:Clipboard|DragAndDrop)\b[^>]*\bmode="(?!Disabled")'}


def isolate(name):
	"""Set the isolation settings again on a VM that is off. VirtualBox 7.2.22 rewrites a snapshot's stored NAT as
	`localhost-reachable="true"` at a later settings save (2026-12-14: 'base' was `<NAT/>` when taken and "true" after
	one reset and run), so a restored 'base' can reach this PC's localhost again; every start (bring_up) and every
	snapshot of 'base' sets these first. The dry run's isolation check probes it live (10.0.2.2:445)."""
	vbm('modifyvm', name, *ISOLATION_ARGS)


def isolation_leaks(lab, name):
	"""What of this PC the VM's settings file (its current state and every snapshot) would let it reach."""
	with open(os.path.join(lab.vms, name, name + '.vbox'), encoding='utf-8') as fh:
		xml = fh.read()
	return [what for what, rx in _LEAKS.items() if re.search(rx, xml)]


def _attach(name, port, kind, medium):
	vbm('storageattach', name, '--storagectl', 'SATA', '--port', port, '--device', 0, '--type', kind, '--medium', medium)


def cmd_build(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	name = vm_name(p)
	if registered(name):
		if not args.force:
			raise Fail(f'{name} exists. `vmlab reset {p["name"]}` gives a clean copy; `vmlab build {p["name"]} --force` '
			           'deletes it and builds it again.')
		destroy(lab, p)
	windows = p['os'] == 'windows'
	iso = find_iso(lab, p, args.iso) if windows and not args.define_only else None
	if not windows:
		_folder, image = _image_paths(lab, p)
		if not os.path.exists(image):
			cmd_fetch(argparse.Namespace(lab=args.lab, profile=p['name']))
	started = datetime.datetime.now()
	folder = os.path.join(lab.vms, name)
	if os.path.exists(folder):                     # left by a build that failed before registering anything
		shutil.rmtree(folder)
	# The seed first: anything wrong with it stops the build before a VM exists.
	seed_tmp = os.path.join(lab.cache, f'seed-{p["name"]}.iso')
	try:
		if windows:
			seeds.windows_seed(p, lab.password, seed_tmp, _windows_updates(lab, p))
		else:
			seeds.linux_seed(p, lab.password, lab.public_key(), seed_tmp, f'{name}-{started:%Y%m%d%H%M%S}')
	except (OSError, ValueError) as e:
		raise Fail(f'could not write the seed CD for {p["name"]}: {e}')
	say(f'Creating {name}: {p["title"]}')
	vbm('createvm', '--name', name, '--ostype', p['vbox_ostype'], '--basefolder', lab.vms, '--register')
	serial = os.path.join(folder, 'serial.log')
	vbm('modifyvm', name, *_modifyvm_args(p, serial))
	vbm('storagectl', name, '--name', 'SATA', '--add', 'sata', '--controller', 'IntelAhci', '--portcount', 8,
	    '--hostiocache', 'on', '--bootable', 'on')

	os_disk = os.path.join(folder, f'{name}-os.vdi')
	if windows:
		vbm('createmedium', 'disk', '--filename', os_disk, '--size', p['os_disk_gb'] * 1024, '--format', 'VDI')
	else:
		vbm('clonemedium', 'disk', image, os_disk, '--format', 'VDI', timeout=3600)
		vbm('closemedium', 'disk', image, check=False)
		vbm('modifymedium', 'disk', os_disk, '--resize', p['os_disk_gb'] * 1024)
	_attach(name, 0, 'hdd', os_disk)
	port = 1
	for i, d in enumerate(p.get('disks', []), 1):
		disk = os.path.join(folder, f'{name}-disk{i}.vdi')
		vbm('createmedium', 'disk', '--filename', disk, '--size', d['size_gb'] * 1024, '--format', 'VDI')
		_attach(name, port, 'hdd', disk)
		port += 1

	seed = os.path.join(folder, 'seed.iso')
	shutil.move(seed_tmp, seed)
	if windows:
		install_port = port
		_attach(name, port, 'dvddrive', iso or 'emptydrive')
		_attach(name, port + 1, 'dvddrive', seed)
		_attach(name, port + 2, 'dvddrive', os.path.join(vbox_dir(), 'VBoxGuestAdditions.iso'))
		# No shared folders: nothing on this PC is visible from the VM (vmlab talks to it through guest control only).
	else:
		install_port = port
		_attach(name, port, 'dvddrive', seed)
		known = os.path.join(lab.keys, f'known_hosts_{p["name"]}')
		if os.path.exists(known):
			os.remove(known)
	if args.define_only:
		say(f'{name} defined (not started): {folder}')
		return 0

	open(serial, 'w').close()
	vbm('startvm', name, '--type', 'gui' if args.gui else 'headless')
	if windows:
		# A Windows ISO's UEFI loader waits for a key ("Press any key to boot from CD or DVD"): give it spaces.
		for _ in range(40):
			vbm('controlvm', name, 'keyboardputscancode', '39', 'b9', check=False, quiet=True)
			time.sleep(0.5)
	say(f'Installing; progress follows (the whole log: {serial}). Watch it: vmlab screenshot {p["name"]}')
	lines = _follow_serial(name, serial, timeout=args.timeout * 60)
	done = [ln for ln in lines if ' DONE ' in ln]
	result = done[-1].split(' DONE ', 1)[1].strip() if done else None
	report = {'profile': p['name'], 'vm': name, 'started': started.isoformat(timespec='seconds'),
	          'finished': datetime.datetime.now().isoformat(timespec='seconds'), 'virtualbox': vbm('--version').strip(),
	          'iso': iso and {'file': iso, 'bytes': os.path.getsize(iso)}, 'result': result, 'log': lines}
	with open(os.path.join(folder, 'build_report.json'), 'w', encoding='utf-8') as fh:
		json.dump(report, fh, indent=1, ensure_ascii=False)
	if result != 'ok':
		raise Fail(f'{name} did not finish provisioning ({result or "no DONE line: timed out or stopped"}). '
		           f'The VM is kept as it is for a look: vmlab up {p["name"]} --gui; the log is {serial}.')
	if running(name):                                  # media and snapshots change only on a stopped VM
		power_off(name, gracefully=True)
	# The ISO, the seed and the Guest Additions CD come out, so the snapshot holds nothing from this PC; the drives stay
	# (their letters). The serial port, which wrote the build's progress to a file here, is switched off too.
	_attach(name, install_port, 'dvddrive', 'emptydrive')
	if windows:
		_attach(name, install_port + 1, 'dvddrive', 'emptydrive')
		_attach(name, install_port + 2, 'dvddrive', 'emptydrive')
	vbm('modifyvm', name, '--uart1', 'off')
	isolate(name)
	vbm('snapshot', name, 'take', BASE, '--description', f'vmlab build of {p["name"]}, {started:%Y-%m-%d %H:%M}')
	leaks = isolation_leaks(lab, name)
	if leaks:
		raise Fail(f'{name}\'s snapshot {BASE!r} is not isolated from this PC: {", ".join(leaks)}.')
	mins = (datetime.datetime.now() - started).total_seconds() / 60
	say(f'{name} built in {mins:.0f} min and saved as snapshot {BASE!r}. Next: vmlab up {p["name"]}')
	return 0


def _follow_serial(name, serial, timeout, grace=300):
	"""Print the VMLAB lines the guest writes to its serial port until the VM powers off (or, `grace` seconds after
	its DONE line, is shut down from here); all of them."""
	seen, pos, buf, done_at = [], 0, b'', None
	deadline = time.monotonic() + timeout
	while True:
		state = 'running' if running(name) else 'off'
		try:
			with open(serial, 'rb') as fh:
				fh.seek(pos)
				data = fh.read()
		except OSError:                                  # VirtualBox holding the file: read it next round
			data = b''
		pos += len(data)
		buf += data
		*complete, buf = buf.split(b'\n')
		if state == 'off' and buf:
			complete, buf = complete + [buf], b''
		for raw in complete:
			text = raw.decode('utf-8', errors='replace').strip()
			i = text.find('VMLAB ')
			if i >= 0:
				line = text[i:]
				seen.append(line)
				say('  ' + line[6:])
		if state == 'off':
			return seen
		if done_at is None and any(' DONE ' in ln for ln in seen):
			done_at = time.monotonic()
		if done_at is not None and time.monotonic() - done_at > grace:
			# The guest said it is done and began shutting down, but is still on. Seen 2026-12-09 on VirtualBox 7.0.0
			# under Hyper-V: Ubuntu reached poweroff.target (file systems unmounted), then its halted vCPU never woke
			# for 3.6 h. So the host ends it: the ACPI button first, then the switch.
			say(f'  the guest is done but still on after {grace // 60:.0f} min; vmlab shuts it down')
			power_off(name, gracefully=True)
			return seen
		if time.monotonic() > deadline:
			say(f'  timed out after {timeout / 60:.0f} min')
			return seen
		time.sleep(3)


def cmd_define(args):
	args.define_only = True
	return cmd_build(args)


# ------------------------------------------------------------------------------------------------- talking to the VM

def _ps_quote(s):
	return "'" + str(s).replace("'", "''") + "'"


class WindowsGuest:
	"""Commands and files through the Guest Additions' guest control and nothing else: no shared folder, no network
	drive, no clipboard, so the VM sees nothing of this PC (Graham, 2026-12-14). Each command is a PowerShell script
	copied into the VM's own GUEST_IO folder (guestcontrol copyto) and run from there, so no argument goes through two
	layers of quoting; files cross as one zip each way (copyto / copyfrom), which keeps Unicode names."""

	def __init__(self, lab, p):
		self.lab, self.p, self.name = lab, p, vm_name(p)
		self.local = os.path.join(lab.cache, f'io-{p["name"]}')       # this PC's side of the transfers
		os.makedirs(self.local, exist_ok=True)

	def _user(self, admin):
		return seeds.ADMIN if admin else self.p['user']['name']

	def _gc(self, sub, *args, admin=False, timeout=600):
		"""One guestcontrol command as the test user (or the administrator): (returncode, stdout, stderr)."""
		cmd = [os.path.join(vbox_dir(), 'VBoxManage.exe'), 'guestcontrol', self.name, sub, '--username', self._user(admin),
		       '--passwordfile', self.lab.password_file, *args]
		if guest_hung(self.name):
			raise GuestHung(f'{self.name} has hung (no heartbeat for {HUNG_AFTER // 60} min); not asked to {sub}.')
		proc = subprocess.Popen([str(a) for a in cmd], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
		                        stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')
		started = time.monotonic()
		while True:
			try:
				out, err = proc.communicate(timeout=5)
				return proc.returncode, out, err
			except subprocess.TimeoutExpired:
				pass
			late = timeout is not None and time.monotonic() - started > timeout
			if guest_hung(self.name, now_silent=late):
				proc.kill()
				proc.communicate()
				raise GuestHung(f'{self.name} has hung: no heartbeat from the guest while it ran a guest command ({sub}).')
			if late:
				proc.kill()
				proc.communicate()
				raise Fail(f'{self.name} did not answer a guest command in {timeout} s. {WEDGED}')

	def _copy_in(self, host_file, admin=False, timeout=3600):
		"""host_file -> GUEST_IO\\<its name>; returns the guest path."""
		# The destination is named in full: VirtualBox 7.2 refuses `--target-directory=C:\vmlab-io` for one file
		# ("Destination ... already exists and is a directory"; 2026-12-14), which 7.0 took.
		guest_path = GUEST_IO + '\\' + os.path.basename(host_file)
		rc, out, err = self._gc('copyto', host_file, guest_path, admin=admin, timeout=timeout)
		if rc != 0:                       # a VM provisioned before GUEST_IO existed: make it (as this user) and try once more
			self._gc('mkdir', '--parents', GUEST_IO, admin=admin, timeout=120)
			rc, out, err = self._gc('copyto', host_file, guest_path, admin=admin, timeout=timeout)
		if rc != 0:
			raise Fail(f'could not copy {os.path.basename(host_file)} into {self.name}:{GUEST_IO}: {(err or out).strip()[-600:]}')
		return guest_path

	def _copy_out(self, guest_file, host_dir, admin=False, timeout=3600):
		"""guest_file -> host_dir\\<its name>; returns the host path."""
		os.makedirs(host_dir, exist_ok=True)
		host_path = os.path.join(host_dir, guest_file.rsplit('\\', 1)[1])
		rc, out, err = self._gc('copyfrom', guest_file, host_path, admin=admin, timeout=timeout)   # named in full: see _copy_in
		if rc != 0:
			raise Fail(f'could not copy {self.name}:{guest_file} out: {(err or out).strip()[-600:]}')
		return host_path

	def _write_script(self, tag, text):
		"""The script file here, UTF-8 with a BOM (PowerShell 5 reads CJK and accented paths right only then)."""
		path = os.path.join(self.local, tag + '.ps1')
		with open(path, 'w', encoding='utf-8-sig', newline='\r\n') as fh:
			fh.write(text)
		return path

	def script(self, body, admin=False, timeout=None, host_timeout=600):
		"""Run a PowerShell script (text) in the VM; (exit code, output). `timeout` ends the guest process; `host_timeout`
		ends the wait here too, since a wedged VirtualBox service never answers (None: wait as long as it runs)."""
		tag = f'run-{os.getpid()}-{secrets.token_hex(4)}'
		guest_path = GUEST_IO + '\\' + tag + '.ps1'
		# PowerShell has read the whole file before the first line runs, so the script removes its own copy at once.
		local = self._write_script(tag, f'Remove-Item -LiteralPath {_ps_quote(guest_path)} -Force -ErrorAction SilentlyContinue\r\n'
		                                '$ErrorActionPreference = "Continue"\r\n'
		                                'try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }\r\n' + body + '\r\n')
		try:
			self._copy_in(local, admin=admin, timeout=host_timeout or 3600)
		finally:
			os.remove(local)
		args = ['--exe', PS_EXE, '--wait-stdout', '--wait-stderr']
		if timeout:
			args += ['--timeout', int(timeout * 1000)]
		args += ['--', 'powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', guest_path]
		rc, out, err = self._gc('run', *args, admin=admin, timeout=host_timeout)
		m = re.search(r'^VMLAB-EXIT (-?\d+)\s*$', out, re.M)
		code = int(m.group(1)) if m else (rc or 0)
		if m:
			out = out[:m.start()]
		if not m and rc != 0:
			out += err
		return code, out

	def ready(self):
		try:
			rc, out = self.script('Write-Output ready', admin=False, timeout=60, host_timeout=120)
		except Fail:
			return False
		return rc == 0 and 'ready' in out

	def wait_desktop(self, timeout=300):
		"""Until the test user's desktop is up (autologon done): explorer.exe running as that user."""
		body = ('$me = [Environment]::UserName\r\n'
		        '$n = @(Get-WmiObject Win32_Process -Filter "Name=\'explorer.exe\'" | Where-Object { $_.GetOwner().User -eq $me }).Count\r\n'
		        'if ($n -gt 0) { Write-Output "VMLAB-EXIT 0" } else { Write-Output "VMLAB-EXIT 3" }')
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			if self.script(body, timeout=60, host_timeout=120)[0] == 0:
				return
			time.sleep(5)
		raise Fail(f'{self.p["user"]["name"]} has no desktop in {self.name} after {timeout // 60} min (autologon?). '
		           f'vmlab screenshot {self.p["name"]} shows the screen.')

	def run(self, argv, admin=False, desktop=False, cwd=None, timeout=None):
		call = '& ' + ' '.join(_ps_quote(a) for a in argv)
		where = f'Set-Location -LiteralPath {_ps_quote(cwd)}\r\n' if cwd else ''
		if not desktop:
			body = (where + _BEFORE + call + ' 2>&1 | ForEach-Object { "$_" }\r\n' + _AFTER
			        + 'Write-Output ("VMLAB-EXIT " + $rc)\r\nexit $rc')
			rc, out = self.script(body, admin=admin, timeout=timeout, host_timeout=timeout and timeout + 120)
			sys.stdout.write(out)
			return rc
		if admin:
			raise Fail('--desktop runs as the test user (the one logged on to the desktop); drop --admin')
		return self._run_on_desktop(where, call, timeout)

	def _run_on_desktop(self, where, call, timeout):
		"""On the logged-on test user's own desktop: a one-off scheduled task that the test user registers for itself,
		'run only when the user is logged on' (schtasks /IT, no stored password), so it starts in the autologon session.
		Its script, output and exit code are files in GUEST_IO, read from here through guest control. (A task for
		another user would need an elevated administrator, which a Guest Additions logon under UAC is not.)"""
		self.wait_desktop()
		tag = f'desk-{os.getpid()}-{secrets.token_hex(4)}'
		g = GUEST_IO + '\\' + tag
		local = self._write_script(tag, f'Set-Content -Path {_ps_quote(g + ".started")} -Value 1 -Encoding ASCII\r\n'
		                                'try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }\r\n'
		                                + where + _BEFORE
		                                + call + f' 2>&1 | ForEach-Object {{ "$_" }} | Out-File -FilePath {_ps_quote(g + ".out")} -Encoding UTF8\r\n'
		                                + _AFTER + f'Set-Content -Path {_ps_quote(g + ".rc")} -Value $rc -Encoding ASCII\r\n')
		try:
			self._copy_in(local)
		finally:
			os.remove(local)
		task = f'vmlab-{tag}'
		tr = f'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File {g}.ps1'
		# A one-off trigger already in the past (00:00) never fires by itself: only /run starts it, once.
		create = (f'& schtasks.exe /create /tn {_ps_quote(task)} /tr {_ps_quote(tr)} /sc once /st 00:00 /it /f 2>&1 | ForEach-Object {{ "$_" }}\r\n'
		          'if ($LASTEXITCODE -ne 0) { Write-Output ("VMLAB-EXIT " + $LASTEXITCODE); exit 1 }\r\n'
		          f'& schtasks.exe /run /tn {_ps_quote(task)} 2>&1 | ForEach-Object {{ "$_" }}\r\nWrite-Output ("VMLAB-EXIT " + $LASTEXITCODE)')
		dec = codecs.getincrementaldecoder('utf-8')(errors='replace')
		shown = 0

		def poll():
			"""(started, exit code text or '', new output bytes) in one guest call; the exit code is read before the
			output, so once it is there the output read with it is complete."""
			body = (f'$s = Test-Path -LiteralPath {_ps_quote(g + ".started")}\r\n'
			        f'$r = if (Test-Path -LiteralPath {_ps_quote(g + ".rc")}) {{ "$(Get-Content -LiteralPath {_ps_quote(g + ".rc")} -Raw)".Trim() }} else {{ "" }}\r\n'
			        '$b = ""\r\n'
			        f'if (Test-Path -LiteralPath {_ps_quote(g + ".out")}) {{\r\n'
			        f' $fs = [IO.File]::Open({_ps_quote(g + ".out")}, "Open", "Read", "ReadWrite")\r\n'
			        f' try {{ $n = $fs.Length - {shown}; if ($n -gt 0) {{ $fs.Seek({shown}, "Begin") | Out-Null; $buf = New-Object byte[] $n;'
			        ' $k = $fs.Read($buf, 0, $n); $b = [Convert]::ToBase64String($buf, 0, $k) } } finally { $fs.Close() }\r\n}\r\n'
			        'Write-Output "S:$s"\r\nWrite-Output "R:$r"\r\nWrite-Output "B:$b"\r\nWrite-Output "VMLAB-EXIT 0"')
			_rc, out = self.script(body, timeout=60, host_timeout=180)
			s = re.search(r'^S:(\w+)', out, re.M)
			r = re.search(r'^R:(.*)$', out, re.M)
			b = re.search(r'^B:([A-Za-z0-9+/=]*)', out, re.M)
			return (bool(s) and s.group(1) == 'True', (r.group(1).strip().lstrip('\ufeff') if r else ''),
			        base64.b64decode(b.group(1)) if b and b.group(1) else b'')

		def show(chunk):
			nonlocal shown
			shown += len(chunk)
			sys.stdout.write(dec.decode(chunk).replace('\ufeff', ''))
			sys.stdout.flush()

		try:
			rc, out = self.script(create, timeout=60, host_timeout=120)
			if rc != 0:
				raise Fail(f'could not start the task on the desktop: {out.strip()}')
			waited = time.monotonic()
			while not poll()[0]:
				if time.monotonic() - waited > 90:
					raise Fail(f'the task {task} did not start on the desktop in 90 s (schtasks said: {out.strip()})')
				time.sleep(2)
			deadline = time.monotonic() + (timeout or 24 * 3600)
			while True:
				_started, code, chunk = poll()
				if chunk:
					show(chunk)
				if code:
					return int(code)
				if time.monotonic() > deadline:
					raise Fail(f'timed out after {timeout} s; the task {task} may still be running in the VM')
				time.sleep(3)
		finally:
			self.script(f'& schtasks.exe /delete /tn {_ps_quote(task)} /f 2>&1 | Out-Null\r\n'
			            f'Remove-Item -Path {_ps_quote(g + ".*")} -Force -ErrorAction SilentlyContinue', timeout=60, host_timeout=120)

	def push(self, src, dest_dir, admin=False):
		"""A file or folder here -> dest_dir in the VM (a folder lands as dest_dir\\<its name>), as one zip."""
		tag = f'in-{secrets.token_hex(4)}'
		z = os.path.join(self.local, tag + '.zip')
		src = os.path.normpath(src)
		top = os.path.dirname(src)
		try:
			with zipfile.ZipFile(z, 'w', zipfile.ZIP_DEFLATED) as zf:         # non-ASCII names get the UTF-8 flag
				if os.path.isdir(src):
					for d, dirs, files in os.walk(src):
						dirs[:] = [x for x in dirs if x != '__pycache__']
						rel = os.path.relpath(d, top).replace(os.sep, '/')
						zf.writestr(rel + '/', b'')
						for f in files:
							if not f.endswith('.pyc'):
								zf.write(os.path.join(d, f), rel + '/' + f)
				else:
					zf.write(src, os.path.basename(src))
			gz = self._copy_in(z, admin=admin)
		finally:
			if os.path.exists(z):
				os.remove(z)
		body = ('Add-Type -AssemblyName System.IO.Compression.FileSystem\r\n'
		        f'$z = {_ps_quote(gz)}; $d = {_ps_quote(dest_dir)}\r\n'
		        '[IO.Directory]::CreateDirectory($d) | Out-Null\r\n'
		        '$a = [IO.Compression.ZipFile]::OpenRead($z)\r\n'
		        'try { foreach ($e in $a.Entries) { $t = [IO.Path]::Combine($d, $e.FullName.Replace("/", "\\"))\r\n'
		        '  if ($e.FullName.EndsWith("/")) { [IO.Directory]::CreateDirectory($t) | Out-Null }\r\n'
		        '  else { [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($t)) | Out-Null;'
		        ' [IO.Compression.ZipFileExtensions]::ExtractToFile($e, $t, $true) } } ; $ok = $true }\r\n'
		        'catch { Write-Output "$_"; $ok = $false } finally { $a.Dispose(); Remove-Item -LiteralPath $z -Force }\r\n'
		        'if ($ok) { Write-Output "VMLAB-EXIT 0" } else { Write-Output "VMLAB-EXIT 1" }')
		rc, out = self.script(body, admin=admin, host_timeout=3600)
		if rc != 0:
			raise Fail(f'push {src} -> {dest_dir} failed: {out.strip()}')

	def pull(self, src, host_dir, admin=False):
		"""A file or folder in the VM -> host_dir here (never replacing anything already there), as one zip."""
		tag = f'out-{secrets.token_hex(4)}'
		gz = GUEST_IO + '\\' + tag + '.zip'
		body = ('Add-Type -AssemblyName System.IO.Compression.FileSystem\r\n'
		        f'$s = {_ps_quote(src)}; $z = {_ps_quote(gz)}\r\n'
		        'try {\r\n'
		        ' if ([IO.Directory]::Exists($s)) { [IO.Compression.ZipFile]::CreateFromDirectory($s, $z, "Optimal", $true) }\r\n'
		        ' elseif ([IO.File]::Exists($s)) { $a = [IO.Compression.ZipFile]::Open($z, "Create")\r\n'
		        '  try { [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($a, $s, [IO.Path]::GetFileName($s)) | Out-Null } finally { $a.Dispose() } }\r\n'
		        ' else { throw "no such file or folder: $s" }\r\n'
		        ' Write-Output "VMLAB-EXIT 0" } catch { Write-Output "$_"; Write-Output "VMLAB-EXIT 1" }')
		rc, out = self.script(body, admin=admin, host_timeout=3600)
		if rc != 0:
			raise Fail(f'pull {src} failed: {out.strip()}')
		stage = os.path.join(self.local, tag)
		try:
			z = self._copy_out(gz, self.local, admin=admin)
			with zipfile.ZipFile(z) as zf:
				zf.extractall(stage)
			os.remove(z)
			names = os.listdir(stage)
			_refuse_overwrite(host_dir, names)
			os.makedirs(host_dir, exist_ok=True)
			for n in names:
				shutil.move(os.path.join(stage, n), os.path.join(host_dir, n))
		finally:
			shutil.rmtree(stage, ignore_errors=True)
			self.script(f'Remove-Item -LiteralPath {_ps_quote(gz)} -Force -ErrorAction SilentlyContinue', admin=admin,
			            timeout=60, host_timeout=120)


class LinuxGuest:
	"""Commands and files over ssh to 127.0.0.1:<ssh_port> (VirtualBox forwards it to the VM's port 22)."""

	def __init__(self, lab, p):
		self.lab, self.p, self.name = lab, p, vm_name(p)

	def _ssh_base(self, tool='ssh'):
		exe = shutil.which(tool) or os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'OpenSSH', tool + '.exe')
		port_flag = '-p' if tool == 'ssh' else '-P'
		return [exe, '-i', self.lab.key, port_flag, str(self.p['ssh_port']), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
		        '-o', 'StrictHostKeyChecking=accept-new',
		        '-o', f'UserKnownHostsFile={os.path.join(self.lab.keys, "known_hosts_" + self.p["name"])}']

	def _user(self, admin):
		return seeds.ADMIN if admin else self.p['user']['name']

	def shell(self, command, admin=False, capture=False, timeout=None):
		args = self._ssh_base() + [f'{self._user(admin)}@127.0.0.1', command]
		if capture:
			r = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
			return r.returncode, r.stdout + r.stderr
		return subprocess.run(args, timeout=timeout).returncode, ''

	def ready(self):
		try:
			rc, out = self.shell('echo ready', capture=True, timeout=30)
		except subprocess.TimeoutExpired:
			return False
		return rc == 0 and 'ready' in out

	def run(self, argv, admin=False, desktop=False, cwd=None, timeout=None):
		prefix = ''
		if desktop:
			# The logged-on session's own display variables, from its systemd user manager: Wayland (WAYLAND_DISPLAY)
			# with Xwayland (DISPLAY, XAUTHORITY) on Ubuntu 26.04, whose GNOME has no X11 session; X11 on older ones.
			prefix = ('eval "$(systemctl --user show-environment | grep -E \'^(DISPLAY|WAYLAND_DISPLAY|XAUTHORITY|'
			          'DBUS_SESSION_BUS_ADDRESS|XDG_SESSION_TYPE)=\' | sed \'s/^/export /\')"; ')
		if cwd:
			prefix += f'cd {shlex.quote(cwd)} && '
		rc, _ = self.shell(prefix + shlex.join(argv), admin=admin, timeout=timeout)
		return rc

	def push(self, src, dest_dir, admin=False):
		rc, out = self.shell(f'mkdir -p -- {shlex.quote(dest_dir)}', admin=admin, capture=True)
		if rc != 0:
			raise Fail(f'cannot make {dest_dir}: {out.strip()}')
		r = subprocess.run(self._ssh_base('scp') + ['-q', '-r', src, f'{self._user(admin)}@127.0.0.1:{_scp_remote(dest_dir + "/")}'])
		if r.returncode != 0:
			raise Fail(f'push {src} -> {dest_dir} failed (scp exit {r.returncode})')

	def pull(self, src, host_dir, admin=False):
		_refuse_overwrite(host_dir, [src.rstrip('/').rsplit('/', 1)[-1]])
		os.makedirs(host_dir, exist_ok=True)
		r = subprocess.run(self._ssh_base('scp') + ['-q', '-r', f'{self._user(admin)}@127.0.0.1:{_scp_remote(src)}', host_dir])
		if r.returncode != 0:
			raise Fail(f'pull {src} failed (scp exit {r.returncode})')


def _refuse_overwrite(host_dir, names):
	"""pull adds to a folder and never replaces what is there."""
	clash = [n for n in names if os.path.lexists(os.path.join(host_dir, n))]
	if clash:
		raise Fail(f'{os.path.join(host_dir, clash[0])} already exists; pull into another folder (nothing was overwritten)')


_SCP_SFTP = None


def _scp_remote(path):
	"""A remote path for scp. OpenSSH 9+ (Windows 11's) speaks SFTP and takes it as it is; an older scp hands it to the
	remote shell, which would split it at a space."""
	global _SCP_SFTP
	if _SCP_SFTP is None:
		exe = shutil.which('ssh') or os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'OpenSSH', 'ssh.exe')
		v = subprocess.run([exe, '-V'], capture_output=True, text=True, errors='replace').stderr
		m = re.search(r'OpenSSH\S*?_(\d+)\.', v)
		_SCP_SFTP = bool(m and int(m.group(1)) >= 9)
	return path if _SCP_SFTP else shlex.quote(path)


# A command's exit code: a program's own, or 1 when a cmdlet failed.
_BEFORE = '$global:LASTEXITCODE = $null\r\n$e0 = $Error.Count\r\n'
_AFTER = 'if ($LASTEXITCODE -ne $null) { $rc = $LASTEXITCODE } elseif ($Error.Count -gt $e0) { $rc = 1 } else { $rc = 0 }\r\n'


def guest(lab, p):
	return WindowsGuest(lab, p) if p['os'] == 'windows' else LinuxGuest(lab, p)


def _require_vm(p):
	name = vm_name(p)
	if not registered(name):
		raise Fail(f'{name} does not exist yet: vmlab build {p["name"]}')
	return name


def refuse_beside_manual(name):
	"""One VM at a time (a 32 GB PC): no other VM starts while the one for use by hand runs (vm/manual.py)."""
	if name != MANUAL_VM and running(MANUAL_VM):
		raise Fail(f'{MANUAL_VM}, the VM for use by hand, is running. One VM at a time: shut it down first '
		           '(vm/vmlab-manual close, or its own Start menu).')


def bring_up(lab, p, gui=False, timeout=900):
	"""Start the VM if it is off and wait until it answers. A VM this call started that has not answered after
	`retry_after` is restarted once: VirtualBox 7.0.0 under Hyper-V sometimes stalls a boot for good (measured
	2026-12-09: one boot in seven sat with "soft lockup - CPU#1 stuck for 559s"), and a fresh boot holds nothing yet."""
	name = _require_vm(p)
	started_here = not running(name)
	if started_here:
		refuse_beside_manual(name)
		isolate(name)
		vbm('startvm', name, '--type', 'gui' if gui else 'headless')
	nudge(name)
	g = guest(lab, p)
	retry_after = 600 if p['os'] == 'windows' else 300
	t0 = time.monotonic()
	retried = False
	while time.monotonic() - t0 < timeout:
		if g.ready():
			return g
		if started_here and not retried and time.monotonic() - t0 > retry_after:
			say(f'{name} has not answered in {retry_after // 60} min (a stalled boot?); restarting it once.')
			vbm('controlvm', name, 'reset', check=False)
			retried, t0 = True, time.monotonic()
		time.sleep(10)
	raise Fail(f'{name} is running but does not answer after {timeout // 60} min. vmlab screenshot {p["name"]} shows its screen.')


def cmd_up(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	bring_up(lab, p, gui=args.gui)
	say(f'{vm_name(p)} is up.')
	return 0


def cmd_down(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	power_off(_require_vm(p))
	say(f'{vm_name(p)} is off.')
	return 0


def reset(lab, p, to=BASE, gui=False):
	name = _require_vm(p)
	if to not in snapshots(name):
		raise Fail(f'{name} has no snapshot {to!r} (it has: {", ".join(snapshots(name)) or "none"})')
	refuse_beside_manual(name)
	power_off(name, gracefully=False)
	vbm('snapshot', name, 'restore', to, timeout=900)
	return bring_up(lab, p, gui=gui)


def cmd_reset(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	reset(lab, p, to=args.to, gui=args.gui)
	say(f'{vm_name(p)} is back at snapshot {args.to!r} and up.')
	return 0


def cmd_snapshot(args):
	"""An offline snapshot: the VM is shut down first. VirtualBox cannot save a running VM's state while Hyper-V is on
	(measured 2026-12-09 on 7.0.0: a live snapshot failed with E_FAIL and switched the VM off), so `reset --to <name>`
	boots the saved disks afresh, as it does for 'base'."""
	lab, p = find_lab(args.lab), profile(args.profile)
	name = _require_vm(p)
	if running(name):
		say(f'Shutting {name} down for the snapshot...')
		power_off(name, gracefully=True)
	vbm('snapshot', name, 'take', args.name, timeout=1800)
	say(f'{name}: snapshot {args.name!r} taken; vmlab reset {p["name"]} --to {args.name} returns to it.')
	return 0


def cmd_run(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	argv = args.command
	if not argv:
		raise Fail('Nothing to run: vmlab run <profile> -- <command...>')
	name = _require_vm(p)
	if running(name):
		nudge(name)
	try:
		return guest(lab, p).run(argv, admin=args.admin, desktop=args.desktop, cwd=args.cwd, timeout=args.timeout)
	except GuestHung:
		if args.hang_evidence:
			say(f'Its screen, stall signs and VBox.log: {keep_hang_evidence(name, args.hang_evidence)}')
		raise


def cmd_push(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	if running(_require_vm(p)):
		nudge(vm_name(p))
	guest(lab, p).push(os.path.abspath(args.src), args.dest, admin=args.admin)
	say(f'{args.src} -> {vm_name(p)}:{args.dest}')
	return 0


def cmd_pull(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	if running(_require_vm(p)):
		nudge(vm_name(p))
	guest(lab, p).pull(args.src, os.path.abspath(args.dest), admin=args.admin)
	say(f'{vm_name(p)}:{args.src} -> {args.dest}')
	return 0


def cmd_screenshot(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	name = _require_vm(p)
	out = os.path.abspath(args.png or os.path.join(lab.runs, f'{p["name"]}-screen-{datetime.datetime.now():%Y%m%d-%H%M%S}.png'))
	os.makedirs(os.path.dirname(out), exist_ok=True)
	vbm('controlvm', name, 'screenshotpng', out)
	say(out)
	return 0


def destroy(lab, p):
	name = vm_name(p)
	if registered(name):
		power_off(name, gracefully=False)
		vbm('unregistervm', name, '--delete', timeout=900)
		if registered(name):
			raise Fail(f'{name} is still registered; its folder is left alone. {WEDGED}')
	folder = os.path.join(lab.vms, name)
	if os.path.isdir(folder):
		shutil.rmtree(folder)


def cmd_destroy(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	destroy(lab, p)
	say(f'{vm_name(p)} deleted.')
	return 0


# --------------------------------------------------------------------------------------- staging FFTCalculator's tests

REPO_FILES = ('app_config.py', 'data_paths.py', 'instance_lock.py', 'README.md', 'make.cmd', 'Makefile')
SOURCE_SKIP = {'.git', '.idea', '.claude', 'CLAUDE.md', 'REFACTOR_STAGES.md', '.venv', '.pytest_cache', '__pycache__', '_wsl_scratch', 'MEMORY', 'Plans', 'out',
               'slop', 'user-saved-folder', 'vm'}


def _installer_make():
	"""installer/make.py, for where the build keeps its Setups and downloads (one source of truth)."""
	sys.path.insert(0, os.path.join(REPO, 'installer'))
	import make
	return make


def _guest_python(lab):
	"""<cache>/python-<v>/python: the NuGet 'python' package the installer build downloaded and checked against
	NuGet's SHA-512 (its tools/ folder), unpacked once. Pushed whole, it lands as C:\\vmlab\\python."""
	with open(os.path.join(REPO, 'installer', 'build_installer.py'), encoding='utf-8') as fh:
		version = re.search(r"^PYTHON_VERSION = '([\d.]+)'", fh.read(), re.M).group(1)
	target = os.path.join(lab.cache, f'python-{version}', 'python')
	if not os.path.exists(os.path.join(target, 'python.exe')):
		nupkg = os.path.join(_installer_make().DOWNLOADS, 'python', f'python.{version}.nupkg')
		if not os.path.exists(nupkg):
			raise Fail(f'No {nupkg}: run  make installer  once (it downloads and checks the runtime).')
		tmp = target + '.part'
		shutil.rmtree(tmp, ignore_errors=True)
		with zipfile.ZipFile(nupkg) as z:
			for info in z.infolist():
				if info.filename.startswith('tools/') and not info.is_dir():
					dest = os.path.join(tmp, *info.filename[len('tools/'):].split('/'))
					os.makedirs(os.path.dirname(dest), exist_ok=True)
					with z.open(info) as src, open(dest, 'wb') as out:
						shutil.copyfileobj(src, out)
		os.replace(tmp, target)
	return target


def _guest_paths(lab, p, g):
	"""(the test user's profile folder, the FFTCalculator data folder on the profile's first extra disk)."""
	user = _ps_quote(p['user']['name'])
	rc, out = g.script(f'$sid = (New-Object System.Security.Principal.NTAccount({user})).Translate('
	                   '[System.Security.Principal.SecurityIdentifier]).Value\r\n'
	                   '$p = (Get-ItemProperty "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\ProfileList\\$sid").ProfileImagePath\r\n'
	                   # base64 of the UTF-8 bytes: a console code page would turn 张伟 into ?? on the way out
	                   'Write-Output ("B64:" + [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($p)))',
	                   admin=True)
	m = re.search(r'B64:([A-Za-z0-9+/=]+)', out)
	home = base64.b64decode(m.group(1)).decode('utf-8') if rc == 0 and m else None
	if not home or ':' not in home:
		raise Fail(f'could not read the test user\'s profile folder: {out.strip()}')
	letter = p['disks'][0]['letter'] if p.get('disks') else 'C'
	return home, f'{letter}:\\FFTCalculator'


def stage(lab, p, with_stage=False):
	g = guest(lab, p)
	if p['os'] != 'windows':
		home = p['user'].get('home', f'/home/{p["user"]["name"]}')
		src = os.path.join(lab.cache, f'source-{p["name"]}', 'FFTCalculator')
		shutil.rmtree(os.path.dirname(src), ignore_errors=True)
		shutil.copytree(REPO, src, ignore=lambda d, names: [n for n in names if n in SOURCE_SKIP or n.endswith(('.pyc', '.swp'))
		                                                     or n.startswith('HANDOFF_') or n == 'fftcalculator_config.json'])
		g.push(src, home)
		say(f'The app\'s source is in {home}/FFTCalculator (no Linux installer exists yet).')
		return {'repo': f'{home}/FFTCalculator'}
	make = _installer_make()
	setup = make.newest_setup()
	if not setup:
		raise Fail('No Setup built yet: run  make installer')
	home, data = _guest_paths(lab, p, g)
	repo = home + '\\FFTCalculator'
	work = os.path.join(lab.cache, f'stage-{p["name"]}')
	shutil.rmtree(work, ignore_errors=True)
	r = os.path.join(work, 'FFTCalculator')
	shutil.copytree(os.path.join(REPO, 'installer'), os.path.join(r, 'installer'), ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
	for f in REPO_FILES:
		if os.path.exists(os.path.join(REPO, f)):
			shutil.copy2(os.path.join(REPO, f), r)
	with open(os.path.join(r, 'fftcalculator_config.json'), 'w', encoding='utf-8') as fh:
		json.dump({'version': 1, 'cdf_dir': data.replace('\\', '/') + '/pydata'}, fh, indent=1)
	out = os.path.join(work, 'FFTCalculator-data', 'installer_build')
	os.makedirs(os.path.join(out, 'output'))
	shutil.copy2(setup, os.path.join(out, 'output'))
	report = os.path.join(make.BUILD_ROOT, 'build_report.json')
	if os.path.exists(report):
		shutil.copy2(report, out)
	if with_stage:
		shutil.copytree(os.path.join(make.BUILD_ROOT, 'stage'), os.path.join(out, 'stage'))
	if p.get('harness_python'):
		say(f'  Python for the checks -> {GUEST_PYTHON}')
		g.push(_guest_python(lab), os.path.dirname(GUEST_PYTHON))
	say(f'  repo files -> {repo}')
	g.push(r, home)
	say(f'  {os.path.basename(setup)} -> {data}\\installer_build\\output')
	g.push(out, data)
	shutil.rmtree(work, ignore_errors=True)
	return {'repo': repo, 'data': data, 'setup': f'{data}\\installer_build\\output\\{os.path.basename(setup)}'}


def cmd_stage(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	bring_up(lab, p)
	where = stage(lab, p, with_stage=args.with_stage)
	say('Staged: ' + ', '.join(f'{k} {v}' for k, v in where.items()))
	return 0


def cmd_check(args):
	lab, p = find_lab(args.lab), profile(args.profile)
	if p['os'] != 'windows':
		raise Fail('FFTCalculator has no Linux installer yet: vmlab stage puts the source in the VM; vmlab run runs it.')
	g = bring_up(lab, p) if args.no_reset else reset(lab, p)
	where = stage(lab, p, with_stage=args.with_stage)
	stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
	dest = os.path.join(lab.runs, f'{p["name"]}-{args.target}-{stamp}')
	if p.get('harness_python'):
		argv = [GUEST_PYTHON + r'\python.exe', '-I', '-X', 'utf8', r'installer\make.py', args.target]
		say(f'Running make.py {args.target} in {vm_name(p)} on the desktop of {p["user"]["name"]}...')
		rc = g.run(argv, desktop=True, cwd=where['repo'])
		g.pull(where['data'] + r'\installer_build\tests', dest)
	else:
		log = where['data'] + r'\setup.log'
		say(f'Running Setup silently in {vm_name(p)} (no Python for the checks on this Windows)...')
		rc = g.run([where['setup'], '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/LOG={log}'], desktop=True)
		g.pull(log, dest)
	say(f'make.py {args.target} exited {rc}; reports in {dest}')
	return rc


# -------------------------------------------------------------------------------------------------------- list, info

def cmd_list(args):
	try:
		lab = find_lab(args.lab)
	except Fail:
		lab = None
	for name, p in load_profiles().items():
		vm = vm_name(p)
		state = vm_state(vm) if lab else None
		snaps = snapshots(vm) if state else []
		say(f'{name:12} {state or "not built":12} {("snapshots: " + ", ".join(snaps)) if snaps else "":32} {p.get("title", "")}')
	if not lab:
		say('\n(no lab yet: vmlab init)')
	return 0


def cmd_iso_info(args):
	sys.stdout.write(vbm('unattended', 'detect', f'--iso={os.path.abspath(args.iso)}', '--machine-readable'))
	return 0


# ------------------------------------------------------------------------------------------------------------- main

def parse(argv):
	ap = argparse.ArgumentParser(prog='vmlab', description=__doc__.split('\n\n')[0],
	                             formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument('--lab', help='the lab folder (default: VMLAB_HOME, or the one vmlab init chose)')
	sub = ap.add_subparsers(dest='cmd', required=True)
	s = sub.add_parser('init'); s.add_argument('folder', nargs='?', help='default: <the folder above cdf_dir>/vmlab')
	s.set_defaults(fn=cmd_init)
	s = sub.add_parser('list'); s.set_defaults(fn=cmd_list)
	s = sub.add_parser('fetch'); s.add_argument('profile'); s.set_defaults(fn=cmd_fetch)
	s = sub.add_parser('iso-info'); s.add_argument('iso'); s.set_defaults(fn=cmd_iso_info)
	s = sub.add_parser('build'); s.add_argument('profile'); s.add_argument('--iso'); s.add_argument('--gui', action='store_true')
	s.add_argument('--force', action='store_true'); s.add_argument('--define-only', action='store_true')
	s.add_argument('--timeout', type=int, default=240, help='minutes (default 240)'); s.set_defaults(fn=cmd_build)
	for n, fn in (('up', cmd_up), ('down', cmd_down)):
		s = sub.add_parser(n); s.add_argument('profile'); s.add_argument('--gui', action='store_true'); s.set_defaults(fn=fn)
	s = sub.add_parser('reset'); s.add_argument('profile'); s.add_argument('--to', default=BASE)
	s.add_argument('--gui', action='store_true'); s.set_defaults(fn=cmd_reset)
	s = sub.add_parser('snapshot'); s.add_argument('profile'); s.add_argument('name'); s.set_defaults(fn=cmd_snapshot)
	s = sub.add_parser('run'); s.add_argument('profile'); s.add_argument('--admin', action='store_true')
	s.add_argument('--desktop', action='store_true'); s.add_argument('--cwd'); s.add_argument('--timeout', type=float)
	s.add_argument('--hang-evidence', metavar='DIR', help='if the guest hangs, keep its screen and VBox.log here')
	s.add_argument('command', nargs='*'); s.set_defaults(fn=cmd_run)
	for n, fn in (('push', cmd_push), ('pull', cmd_pull)):
		s = sub.add_parser(n); s.add_argument('profile'); s.add_argument('src'); s.add_argument('dest')
		s.add_argument('--admin', action='store_true'); s.set_defaults(fn=fn)
	s = sub.add_parser('stage'); s.add_argument('profile'); s.add_argument('--with-stage', action='store_true'); s.set_defaults(fn=cmd_stage)
	s = sub.add_parser('check'); s.add_argument('profile'); s.add_argument('target', nargs='?', default='check')
	s.add_argument('--no-reset', action='store_true'); s.add_argument('--with-stage', action='store_true'); s.set_defaults(fn=cmd_check)
	s = sub.add_parser('screenshot'); s.add_argument('profile'); s.add_argument('png', nargs='?'); s.set_defaults(fn=cmd_screenshot)
	s = sub.add_parser('destroy'); s.add_argument('profile'); s.set_defaults(fn=cmd_destroy)
	# The command to run in a VM follows `--`: split it off first, so its own options (and vmlab's before it) are
	# never mixed up (argparse's REMAINDER would swallow --admin, --desktop and --cwd).
	tail = None
	if '--' in argv:
		i = argv.index('--')
		argv, tail = argv[:i], argv[i + 1:]
	args = ap.parse_args(argv)
	if tail is not None:
		args.command = list(getattr(args, 'command', None) or []) + tail
	return args


def main(argv):
	args = parse(argv)
	if os.name != 'nt':
		sys.exit('vmlab runs under a Windows Python (vm/vmlab.cmd, or vm/vmlab from WSL).')
	try:
		return args.fn(args)
	except Fail as e:
		print(f'vmlab: {e}', file=sys.stderr)
		return HUNG_EXIT if isinstance(e, GuestHung) else 1


if __name__ == '__main__':
	sys.exit(main(sys.argv[1:]))
