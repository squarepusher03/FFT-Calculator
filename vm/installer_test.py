"""The installer in a vmlab Windows VM (2026-12-15, Graham: "extensively test the installer").

  vm/vmlab-installer-test inventory win11 [--tag <name>]   what the VM holds now (installs, test traces), as it is
  vm/vmlab-installer-test clean win11                      reset to 'base', then prove nothing of FFTCalculator's is there
  vm/vmlab-installer-test run win11 [--only S1,S2] [--keep]   the scenarios below, from a clean reset
  vm/vmlab-installer-test suite win11 check|check-all [--visible] [--only=...]   installer/make.py's own suites in the VM
  vm/vmlab-installer-test clone|unclone win11 [--suffix b]  a linked clone of 'base' (run --clone b; vm/on_clone.py)
  vm/vmlab-installer-test firststart win11 [--setup <exe>]  why Setup and the first start take as long as they do

One VM at a time (Graham, 2026-12-15: the PC has 32 GB): a clone is for when Graham says two may run at once.

The installer and the parts of the run it touches (launch, the one lock, instance locks, the settings file),
checked on a machine unlike the build PC (no E:, a CJK user name, an exFAT drive):

  S1  the Setup file: FFTCalculator-Setup-<version>.exe, no admin rights asked (manifest asInvoker), no database inside
  S2  install as a standard user to the default folder: no elevation, nothing machine-wide (HKLM, Program Files,
      ProgramData), the layout <..>\\THEMIS-FFT-CALCULATOR\\{program,data,tmp,cache}, settings, README, uninstaller
  S3  its own Python: the PC has none; the install's runs 3.12.10 under -I, ignores a planted user site, and every
      package is the version requirements.lock.txt pins; no database, CDF, archive or settings shipped
  S4  no drive letter from the build PC anywhere in what was installed (settings, registry, shortcuts, app code)
  S5  the event window from the Start-menu shortcut: the window "FFT Calculator" opens, holds the one lock (a silent
      Setup and a silent uninstall both refuse: another FFTCalculator program is running), closes cleanly
  S6  a program using the database (preproc_archive._connect) holds the one lock: Setup and the uninstaller refuse
  S7  the settings file: missing -> defaults, the app starts; unreadable -> kept as .unreadable-<time> on reinstall
  S8  other places: Q:\\ (NTFS, Greek/CJK folder), R:\\ (exFAT, a whole drive) with the database elsewhere; each gets
      THEMIS-FFT-CALCULATOR added, its own data folder, and the app starts from there
  S9  the uninstaller wizard's "Also delete the database?" has No as its default button, and No keeps the database
  S10 upgrade from the previous Setup keeps settings and database; the older Setup over the newer one refuses
  S11 the end: every scenario uninstalled; nothing of FFTCalculator's left (inventory)
  S12 the folder chosen for the install (Graham, 2026-12-16): the uninstaller removes it only when Setup made it,
      and only once empty (an existing folder stays; a user's file or a kept database keeps the folder holding it)
  firststart: Setup's time and file count, and the window's first start measured five ways (see cmd_firststart)

Report: <lab>\\runs\\<profile>-installer-<time>\\report.json (+ logs\\, ui\\). Exit 0 only if every check passed.
Runs under the Windows venv's Python, through vmlab's guest control only (the VM sees nothing of this PC).
"""
import argparse
import base64
import datetime
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vmlab  # noqa: E402
from vmlab import Fail, _ps_quote, say  # noqa: E402

GUEST_WIN = os.path.join(HERE, 'guest', 'windows')


def ps_file(g, path, prelude='', admin=False, timeout=900):
	"""Run one of guest/windows/*.ps1 in the VM (its text sent as a script, after `prelude`); return (rc, output)."""
	with open(path, encoding='utf-8-sig') as fh:
		body = fh.read()
	return g.script(prelude + body, admin=admin, timeout=timeout, host_timeout=timeout + 120)


def b64json(out):
	m = re.search(r'B64:([A-Za-z0-9+/=]+)', out)
	if not m:
		raise Fail(f'no answer from the guest: {out.strip()[-1500:]}')
	return json.loads(base64.b64decode(m.group(1)).decode('utf-8'))


def inventory(g):
	rc, out = ps_file(g, os.path.join(GUEST_WIN, 'inventory.ps1'))
	return b64json(out)


def clean_problems(inv):
	"""What in an inventory says the VM is not clean: an install, a trace of one, or a test's leftovers."""
	bad = {}
	for k in ('uninstall_entries', 'named_hits', 'shortcuts', 'processes', 'vmlab_tasks', 'temp_inno', 'python_on_path',
	          'vmlab_harness', 'documents'):
		if inv.get(k):
			bad[k] = inv[k]
	for k in ('hkcu_fftcalculator', 'hklm_fftcalculator', 'user_site'):
		if inv.get(k):
			bad[k] = True
	# This process's own guest scripts aside: run-<pid>-<8 hex>.ps1 delete themselves as their first line, but one copied
	# in while the VM was still booting (bring_up's readiness probe) never ran and stays (2026-12-18, the first
	# pre-run inventory). Being this process's, it was made after the reset; anything else in C:\vmlab-io still counts.
	own = re.compile(rf'run-{os.getpid()}-[0-9a-f]{{8}}\.ps1$')
	io = [n for n in inv.get('vmlab_io') or [] if not own.fullmatch(n)]
	if io:
		bad['vmlab_io'] = io
	if inv.get('downloads'):
		bad['downloads'] = [n for n in inv['downloads'] if n.lower() != 'desktop.ini'] or None
		if not bad['downloads']:
			del bad['downloads']
	for k in ('q_root', 'r_root'):
		if inv.get(k):
			bad[k] = inv[k]
	env = env_problems(inv)
	if env:
		bad['environment'] = env
	return bad


# Windows 11's own global environment, each value as Windows stores it (unexpanded): the machine's (HKLM\SYSTEM\
# CurrentControlSet\Control\Session Manager\Environment) and the user's (HKCU\Environment). Graham, 2026-12-18: "check
# global PATH. Make sure the global environment variables are default". Default: each name here with this value (case
# aside), each Path exactly these entries in this order (an empty entry or a trailing \ aside), and no other name but
# Windows' own: the hardware's (ENV_ANY, any value) and OneDrive's first-run value (WINDOWS_ONEDRIVE), pointing into
# the profile's own OneDrive folder. Neither Setup, the uninstaller nor the app writes any of these: Setup's
# SetEnvironmentVariableW calls (TEMP, TMP, TMPDIR, FFTCALCULATOR_CONFIG) change only its own process's.
ENV_DEFAULT = {
	'machine': {'ComSpec': r'%SystemRoot%\system32\cmd.exe', 'DriverData': r'C:\Windows\System32\Drivers\DriverData',
	            'OS': 'Windows_NT', 'PATHEXT': '.COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC',
	            'PROCESSOR_ARCHITECTURE': 'AMD64',
	            'PSModulePath': r'%ProgramFiles%\WindowsPowerShell\Modules;%SystemRoot%\system32\WindowsPowerShell\v1.0\Modules',
	            'TEMP': r'%SystemRoot%\TEMP', 'TMP': r'%SystemRoot%\TEMP', 'USERNAME': 'SYSTEM', 'windir': '%SystemRoot%',
	            'Path': [r'%SystemRoot%\system32', r'%SystemRoot%', r'%SystemRoot%\System32\Wbem',
	                     r'%SYSTEMROOT%\System32\WindowsPowerShell\v1.0', r'%SYSTEMROOT%\System32\OpenSSH']},
	'user': {'TEMP': r'%USERPROFILE%\AppData\Local\Temp', 'TMP': r'%USERPROFILE%\AppData\Local\Temp',
	         'Path': [r'%USERPROFILE%\AppData\Local\Microsoft\WindowsApps']},
}
ENV_ANY = {'machine': ('NUMBER_OF_PROCESSORS', 'PROCESSOR_IDENTIFIER', 'PROCESSOR_LEVEL', 'PROCESSOR_REVISION'), 'user': ()}
WINDOWS_ONEDRIVE = ('OneDrive', 'OneDriveConsumer', 'OneDriveCommercial')
ENV_SCOPES = (('machine', 'env_machine'), ('user', 'env_user'))


def path_entries(value):
	return [x.rstrip('\\').casefold() for x in (value or '').split(';') if x.strip()]


def _windows_onedrive(inv, name, value):
	home = ((inv.get('profile') or '') + '\\OneDrive').casefold()
	return name in WINDOWS_ONEDRIVE and bool(value) and (value.casefold() + '\\').startswith(home + '\\')


def env_problems(inv):
	"""How an inventory's global environment differs from Windows' own (ENV_DEFAULT): {scope: [what differs]}, {} when
	it is the default."""
	bad = {}
	for scope, key in ENV_SCOPES:
		have = inv.get(key)
		if not isinstance(have, dict):
			bad[scope] = ['not read']
			continue
		want = ENV_DEFAULT[scope]
		got = {n.casefold(): (n, v) for n, v in have.items()}
		probs = []
		for n, v in want.items():
			if n.casefold() not in got:
				probs.append(f'{n} missing')
				continue
			name, value = got[n.casefold()]
			same = path_entries(value) == [x.casefold() for x in v] if n == 'Path' else (value or '').casefold() == v.casefold()
			if not same:
				probs.append(f'{name} = {value!r}, Windows\' is {";".join(v) if n == "Path" else v!r}')
		known = {x.casefold() for x in list(want) + list(ENV_ANY[scope])}
		for low, (name, value) in sorted(got.items()):
			if low not in known and not (scope == 'user' and _windows_onedrive(inv, name, value)):
				probs.append(f'{name} = {value!r}, not one of Windows\' own')
		if probs:
			bad[scope] = probs
	return bad


def env_changed(before, after):
	"""{scope: {name: [before, after]}}: the global environment values two inventories differ in (None: absent),
	Windows' OneDrive value set aside when it is new or moved within the profile's OneDrive folder."""
	out = {}
	for scope, key in ENV_SCOPES:
		b, a = before.get(key) or {}, after.get(key) or {}
		d = {n: [b.get(n), a.get(n)] for n in sorted(set(b) | set(a)) if b.get(n) != a.get(n)
		     and not (_windows_onedrive(after, n, a.get(n)) and (b.get(n) is None or _windows_onedrive(before, n, b.get(n))))}
		if d:
			out[scope] = d
	return out


def cmd_inventory(args):
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	g = vmlab.bring_up(lab, p)
	inv = inventory(g)
	print(json.dumps(inv, indent=1, ensure_ascii=False))
	if args.tag:
		dest = os.path.join(lab.runs, f'{p["name"]}-inventory-{args.tag}-{datetime.datetime.now():%Y%m%d-%H%M%S}.json')
		with open(dest, 'w', encoding='utf-8') as fh:
			json.dump(inv, fh, indent=1, ensure_ascii=False)
		say(f'saved {dest}')
	bad = clean_problems(inv)
	say('clean' if not bad else 'NOT clean: ' + json.dumps(bad, ensure_ascii=False)[:2000])
	return 0 if not bad else 1


def cmd_clean(args):
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	say(f'Resetting {vmlab.vm_name(p)} to {vmlab.BASE!r}...')
	g = vmlab.reset(lab, p)
	g.wait_desktop()
	inv = inventory(g)
	dest = os.path.join(lab.runs, f'{p["name"]}-inventory-after-clean-{datetime.datetime.now():%Y%m%d-%H%M%S}.json')
	with open(dest, 'w', encoding='utf-8') as fh:
		json.dump(inv, fh, indent=1, ensure_ascii=False)
	print(json.dumps(inv, indent=1, ensure_ascii=False))
	bad = clean_problems(inv)
	say(('clean: nothing of FFTCalculator or the tests in the VM' if not bad else 'NOT clean: ' + json.dumps(bad, ensure_ascii=False)[:2000])
	    + f'\nsaved {dest}')
	if not args.keep:
		vmlab.power_off(vmlab.vm_name(p), gracefully=True)
	return 0 if not bad else 1


def cmd_suite(args):
	"""The installer's own suites (installer/make.py check | check-all [--visible] [--only ...]) in the VM, from a
	clean reset, as `vmlab check` does, plus what check-all needs that `vmlab check` leaves out: the build's stage (the
	file-by-file comparison) and the flat-layout Setup the upgrade scenario starts from (--older). The VM keeps no
	trace: the next reset takes the harness Python and the staged files away."""
	import uninstall_test  # noqa: F401 -- its retry of a guest session that could not start (2026-12-15: a poll of the
	                       # desktop task hit "Error starting guest session" after 6 h of check-all and lost the run)
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	make = vmlab._installer_make()
	say(f'Resetting {vmlab.vm_name(p)}...')
	g = vmlab.reset(lab, p)
	stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
	dest = os.path.join(lab.runs, f'{p["name"]}-{args.target}-{stamp}')
	os.makedirs(dest, exist_ok=True)
	# Proved before anything goes in, not taken on trust from the snapshot (Graham, 2026-12-18: "every time you test the
	# installer, you make sure there's no installed files related to the program before the installation"; "Make sure
	# the global environment variables are default"): nothing of FFTCalculator's anywhere, no test's traces, no Python but
	# Windows' Store aliases, and the machine's and the user's environment, PATH included, Windows' own.
	g.wait_desktop()                                       # as `clean` and `run` do: the test user logged on
	inv0 = inventory(g)
	with open(os.path.join(dest, 'inventory_before.json'), 'w', encoding='utf-8') as fh:
		json.dump(inv0, fh, indent=1, ensure_ascii=False)
	bad = clean_problems(inv0)
	if bad:
		say(f'NOT clean before the run, so make.py {args.target} was not started: ' + json.dumps(bad, ensure_ascii=False)[:3000]
		    + f'\ninventory in {dest}')
		if not args.keep:
			vmlab.power_off(vmlab.vm_name(p), gracefully=True)
		return 1
	say('clean before the run: nothing of FFTCalculator or of the tests, no Python but the Store aliases, the global '
	    'environment (PATH included) Windows\' own')
	where = vmlab.stage(lab, p, with_stage=args.target == 'check-all')
	older = args.older
	if older is None and args.target == 'check-all':
		flat = [x for x in sorted(os.listdir(os.path.join(make.BUILD_ROOT, 'output'))) if re.match(r'FFTCalculator-Setup-2026\.11\.25\.exe$', x)]
		older = os.path.join(make.BUILD_ROOT, 'output', flat[0]) if flat else None
	if older:
		say(f'  {os.path.basename(older)} (the older Setup) -> {where["data"]}\\installer_build\\output')
		g.push(older, where['data'] + r'\installer_build\output')
	# The suites read the development venv beside the repo (<repo>\..\.venv): matrix.guarded_state lists its
	# site-packages (to prove no test changes it) and s_environment puts its Scripts\ on PATH as "another Python". A
	# fresh PC has none, and guarded_state stopped check-all before its first scenario (2026-12-15). So the harness
	# Python makes a real, empty venv there: the folder to guard, and a foreign python.exe on PATH, as on Graham's PC.
	# Likewise matrix.footprint lists %LOCALAPPDATA%\Programs, which a fresh profile lacks until its first per-user
	# install (Setup makes it then: installer_test run's S2 installed into it on a fresh profile, 2026-12-15).
	venv = where['repo'].rsplit('\\', 1)[0] + r'\.venv'
	rc, out = g.script('[IO.Directory]::CreateDirectory((Join-Path $env:LOCALAPPDATA "Programs")) | Out-Null\r\n'
	                   f'if (-not (Test-Path -LiteralPath {_ps_quote(venv)})) {{ & {_ps_quote(vmlab.GUEST_PYTHON + chr(92) + "python.exe")} '
	                   f'-I -m venv --without-pip {_ps_quote(venv)} 2>&1 | ForEach-Object {{ "$_" }} }}\r\n'
	                   f'[IO.Directory]::CreateDirectory({_ps_quote(venv + chr(92) + "Lib" + chr(92) + "site-packages")}) | Out-Null\r\n'
	                   f'Write-Output ("venv python: " + (Test-Path -LiteralPath {_ps_quote(venv + chr(92) + "Scripts" + chr(92) + "python.exe")}))\r\n'
	                   'Write-Output "VMLAB-EXIT 0"', timeout=600, host_timeout=720)
	say(f'  a stand-in development venv -> {venv} ({out.strip()[-200:]})')
	argv =[vmlab.GUEST_PYTHON + r'\python.exe', '-I', '-X', 'utf8', r'installer\make.py', args.target, *args.extra]
	if args.slow:
		# The suites' time limits were set on Graham's PC: guest/windows/slow_suite.py multiplies them, nothing else.
		g.push(os.path.join(GUEST_WIN, 'slow_suite.py'), vmlab.GUEST_IO)
		argv = [vmlab.GUEST_PYTHON + r'\python.exe', '-I', '-X', 'utf8', vmlab.GUEST_IO + r'\slow_suite.py', where['repo'],
		        str(args.slow), args.target, *args.extra]
	say(f'Running make.py {args.target} {" ".join(args.extra)} in {vmlab.vm_name(p)} on the desktop of {p["user"]["name"]}...')
	t = time.monotonic()
	rc = g.run(argv, desktop=True, cwd=where['repo'])
	say(f'make.py {args.target} exited {rc} after {(time.monotonic() - t) / 60:.1f} min')
	try:
		g.pull(where['data'] + r'\installer_build\tests', dest)
		g.pull(where['data'] + r'\installer_build\test_state', os.path.join(dest, 'test_state'))
	except Fail as e:
		say(f'  (pull: {str(e)[:300]})')
	inv = inventory(g)
	with open(os.path.join(dest, 'inventory_after.json'), 'w', encoding='utf-8') as fh:
		json.dump(inv, fh, indent=1, ensure_ascii=False)
	changed = env_changed(inv0, inv)
	say('the global environment (PATH included) the same as before the run' if not changed else
	    'the global environment CHANGED during the run: ' + json.dumps(changed, ensure_ascii=False)[:3000])
	say(f'reports in {dest}')
	if not args.keep:
		vmlab.power_off(vmlab.vm_name(p), gracefully=True)
	return rc or (1 if changed else 0)


def cmd_attach(args):
	"""Rejoin a suite still running in the VM after this PC's side was lost: wait for its desktop task's exit code
	(C:\\vmlab-io\\desk-*.rc), then pull the reports and the inventory as `suite` does, and power the VM off."""
	import uninstall_test  # noqa: F401 -- guest-session retry
	from dryrun import guest_json
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	g = vmlab.bring_up(lab, p)
	make = vmlab._installer_make()
	home, data = vmlab._guest_paths(lab, p, g)
	t0 = time.monotonic()
	while True:
		st = guest_json(g, "$r = @{ rc = @(Get-ChildItem C:\\vmlab-io -Filter 'desk-*.rc' | ForEach-Object { $_.Name + '=' + "
		                   "([IO.File]::ReadAllText($_.FullName)).Trim() }); out = @(Get-ChildItem C:\\vmlab-io -Filter 'desk-*.out' | "
		                   "ForEach-Object { $_.FullName }); py = @(Get-Process python -ErrorAction SilentlyContinue).Count }")
		if st.get('rc') or (not st.get('py') and not st.get('out')):
			break
		if time.monotonic() - t0 > args.wait * 3600:
			raise Fail(f'still running after {args.wait} h: {st}')
		time.sleep(60)
	say(f'the suite in the VM ended: {st}')
	stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
	dest = os.path.join(lab.runs, f'{p["name"]}-attach-{stamp}')
	for out in st.get('out') or []:
		try:
			g.pull(out, dest)
		except Fail as e:
			say(f'  (pull {out}: {str(e)[:200]})')
	for src, sub in ((data + r'\installer_build\tests', None), (data + r'\installer_build\test_state', 'test_state')):
		try:
			g.pull(src, os.path.join(dest, sub) if sub else dest)
		except Fail as e:
			say(f'  (pull {src}: {str(e)[:200]})')
	with open(os.path.join(dest, 'inventory_after.json'), 'w', encoding='utf-8') as fh:
		json.dump(inventory(g), fh, indent=1, ensure_ascii=False)
	say(f'reports in {dest}')
	vmlab.power_off(vmlab.vm_name(p), gracefully=True)
	return 0


# --------------------------------------------------------------------------------------------- the scenarios (run)

LOCK_NAME = re.compile(r'^([A-Za-z0-9_.\-]+)==(\S+)')
START_LNK = r'Microsoft\Windows\Start Menu\Programs\FFTCalculator.lnk'
WINDOW_TITLE = 'FFT Calculator'
RULES_DEFAULT_NO = [
	{'id': 'confirm', 'match': '(?i)completely remove', 'press': 'Yes'},
	{'id': 'db_default', 'match': '(?i)also delete the database', 'press': 'DEFAULT'},   # Enter: whatever the default is
	{'id': 'done', 'match': '(?i)successfully removed', 'press': 'OK'},
]


def lock_pins():
	pins = {}
	with open(os.path.join(vmlab.REPO, 'installer', 'requirements.lock.txt'), encoding='utf-8') as fh:
		for line in fh:
			m = LOCK_NAME.match(line.strip())
			if m:
				pins[norm(m.group(1))] = m.group(2)
	return pins


def norm(name):
	return re.sub(r'[-_.]+', '-', name).lower()


def put_text(g, path, text):
	"""A small text file into the VM (UTF-8, no BOM), through a script: no zip for a plan or a probe."""
	b = base64.b64encode(text.encode('utf-8')).decode('ascii')
	rc, out = g.script(f'[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName({_ps_quote(path)})) | Out-Null\r\n'
	                   f'[IO.File]::WriteAllBytes({_ps_quote(path)}, [Convert]::FromBase64String({_ps_quote(b)}))\r\n'
	                   'Write-Output "VMLAB-EXIT 0"', timeout=120, host_timeout=240)
	if rc != 0:
		raise Fail(f'could not write {path} in the VM: {out.strip()[-500:]}')


def gjson(g, path):
	"""A JSON file in the VM, read back (None when it is not there)."""
	import uninstall_test
	t = uninstall_test.read_text(g, path)
	return json.loads(t.lstrip('\ufeff')) if t else None


class Run:
	"""One `run`: the VM, the steps, where things go."""

	def __init__(self, lab, p, dest, s):
		self.lab, self.p, self.dest, self.s = lab, p, dest, s
		self.g = None
		self.work = vmlab.GUEST_IO + r'\it'
		self.n_ui = 0

	def ui(self, tag, steps, timeout=3600):
		"""installer_ui.ps1 on the test user's desktop with these steps; its result (shots pulled to dest\\ui_<tag>)."""
		import uninstall_test
		plan = f'{self.work}\\plan_{tag}.json'
		put_text(self.g, plan, json.dumps({'steps': steps}, ensure_ascii=False))
		out_dir = f'{self.work}\\ui_{tag}'
		rc, _secs = uninstall_test.desktop_ps(self.g, self.work + r'\installer_ui.ps1', '-Plan', plan, '-Out',
		                                      out_dir + r'\result.json', timeout=timeout)
		try:
			self.g.pull(out_dir, self.dest)
		except Fail as e:
			say(f'   (pull {out_dir}: {str(e)[:200]})')
		res = gjson(self.g, out_dir + r'\result.json') or {}
		self.s.check(f'{tag}: the desktop driver ran without an error', rc == 0 and not res.get('errors'), rc=rc,
		             errors=(res.get('errors') or [])[:2])
		for st in res.get('steps') or []:
			for d in st.get('dialogs') or []:
				say(f'     dialog {d.get("n")} {d.get("title")!r}: {(d.get("text") or "")[:140]!r} buttons {d.get("buttons")} '
				    f'default {d.get("default_button")!r} -> {d.get("pressed")} ({d.get("rule")})')
		return res

	def step(self, res, op, tag=None):
		return next((x for x in res.get('steps') or [] if x.get('op') == op and (tag is None or x.get('tag') == tag)), {})

	def log(self, name):
		import uninstall_test
		return uninstall_test.read_text(self.g, f'{self.work}\\{name}')

	def setup_silent(self, setup, tag, *extra, timeout=2400):
		"""Setup /VERYSILENT on the desktop (as the test user), its log in work\\<tag>.log; (rc, seconds, log text)."""
		from dryrun import SILENT, run_desktop
		rc, secs = run_desktop(self.g, [setup, *SILENT, *extra, f'/LOG={self.work}\\{tag}.log'], timeout=timeout)
		return rc, secs, self.log(f'{tag}.log')

	def uninstall_silent(self, unins, tag, *extra):
		import uninstall_test
		rc, secs = uninstall_test.silent_uninstall(self.g, unins, f'{self.work}\\{tag}.log', extra)
		return rc, secs, self.log(f'{tag}.log')

	def py(self, app, script, *args, isolated=True, env=None, timeout=600, must=True):
		"""The INSTALLED python.exe runs one of guest/windows/*.py (pushed into work\\); returns its JSON out file
		(must=False: {'failed': <its output>} when it wrote none, instead of stopping the test)."""
		out = f'{self.work}\\{os.path.splitext(os.path.basename(script))[0]}-{time.time_ns()}.json'
		py = app + r'\program\python\python.exe'
		env_ps = ''.join(f'$env:{k} = {_ps_quote(v)}\r\n' for k, v in (env or {}).items())
		argv = [py, *(['-I'] if isolated else []), f'{self.work}\\{os.path.basename(script)}', *args, out]
		rc, text = self.g.script(env_ps + '& ' + ' '.join(_ps_quote(a) for a in argv) + ' 2>&1 | ForEach-Object { "$_" }\r\n'
		                         'Write-Output ("VMLAB-EXIT " + $LASTEXITCODE)', timeout=timeout, host_timeout=timeout + 120)
		got = gjson(self.g, out)
		if got is None:
			if not must:
				return {'failed': f'rc {rc}: {text.strip()[-1500:]}'}
			raise Fail(f'{script} wrote nothing (rc {rc}): {text.strip()[-1500:]}')
		return got

	def reg(self):
		"""Every value of HKCU\\Software\\FFTCalculator and of the uninstall entry."""
		from dryrun import APP_KEY, guest_json
		return guest_json(self.g, f"""
$r = @{{}}
foreach ($k in @('HKCU:\\Software\\FFTCalculator', {_ps_quote(APP_KEY)})) {{
  $i = Get-Item -LiteralPath $k -ErrorAction SilentlyContinue
  if ($i) {{ $v = @{{}}; foreach ($n in $i.GetValueNames()) {{ $v[$n] = "$($i.GetValue($n))" }}; $r[$k] = $v }}
}}
""")

	def tree(self, root):
		"""Top-level names, program\\'s names, and any .sqlite/.cdf/settings-like file anywhere below root."""
		from dryrun import guest_json
		return guest_json(self.g, f"""
$root = {_ps_quote(root)}
$r = @{{ exists = (Test-Path -LiteralPath $root) }}
if ($r.exists) {{
  $r.top = @(Get-ChildItem -LiteralPath $root -Force | ForEach-Object {{ $_.Name }} | Sort-Object)
  $r.program = @(if (Test-Path -LiteralPath (Join-Path $root 'program')) {{ Get-ChildItem -LiteralPath (Join-Path $root 'program') -Force | ForEach-Object {{ $_.Name }} | Sort-Object }})
  $r.data = @(if (Test-Path -LiteralPath (Join-Path $root 'data')) {{ Get-ChildItem -LiteralPath (Join-Path $root 'data') -Force -Recurse | ForEach-Object {{ $_.FullName.Substring($root.Length) }} }})
  $all = @([IO.Directory]::EnumerateFiles('\\\\?\\' + $root, '*', 'AllDirectories'))
  $r.files = $all.Count
  $r.suspect = @($all | Where-Object {{ $_ -match '\\.(sqlite|sqlite-wal|sqlite-shm|cdf|part|partial)$|mms_preprocessed|sdc_pacer\\.json|corrupted\\.txt|cdf_validation\\.sqlite' }} | ForEach-Object {{ $_.Substring(4) }})
  $r.configs = @($all | Where-Object {{ $_ -match 'fftcalculator_config\\.json' }} | ForEach-Object {{ $_.Substring(4) }})
  $r.text_with_build_pc = @($all | Where-Object {{ $_ -match '\\.(json|txt|md|cfg|ini|pth|rc)$' -and $_ -notmatch '\\\\program\\\\python\\\\' }} | Where-Object {{
      $t = [IO.File]::ReadAllText($_); $t -match '(?i)\\bE:[\\\\/]FFTCalculator|gramb|C:[\\\\/]Users[\\\\/]gramb' }} | ForEach-Object {{ $_.Substring(4) }})
}}
""", timeout=900)


def drive_letters_in(values, allowed):
	"""Path-like strings whose drive is not one of `allowed` (upper-case letters)."""
	bad = []
	for v in values:
		for m in re.finditer(r'(?<![A-Za-z])([A-Za-z]):[\\/]', str(v)):
			if m.group(1).upper() not in allowed:
				bad.append(str(v)[:200])
	return bad


def cmd_run(args):
	import dryrun
	import uninstall_test  # noqa: F401 -- its guest-session retry applies to every guest command here
	from dryrun import APP_KEY, Steps, guest_json, isolation, state
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	if args.clone:
		p = clone_profile(p, args.clone)
		vmlab._require_vm(p)
	make = vmlab._installer_make()
	new_host = args.setup or make.newest_setup()
	out_dir = os.path.join(make.BUILD_ROOT, 'output')
	older_host = args.older
	if not older_host:
		found = sorted(x for x in os.listdir(out_dir) if re.match(r'FFTCalculator-Setup-\d{4}\.\d\d\.\d\d\.exe$', x))
		earlier = [x for x in found if x < os.path.basename(new_host)]
		older_host = os.path.join(out_dir, earlier[-1]) if earlier else None
	only = set(x.strip().upper() for x in (args.only or '').split(',') if x.strip())
	want = lambda name: not only or name in only    # noqa: E731
	stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
	dest = os.path.join(lab.runs, f'{p["name"]}-installer-{stamp}')
	os.makedirs(dest)
	s = Steps()
	R = Run(lab, p, dest, s)
	new_v, old_v = make.setup_version(new_host), (make.setup_version(older_host) if older_host else None)
	report = {'profile': p['name'], 'vm': vmlab.vm_name(p), 'setup': os.path.basename(new_host),
	          'older': older_host and os.path.basename(older_host), 'started': stamp, 'steps': s.steps}
	t_all = time.monotonic()
	try:
		# ---------------------------------------------------------------------------------- S1: the Setup file
		if want('S1'):
			say('S1. The Setup file (on this PC)')
			name = os.path.basename(new_host)
			s.check('S1: named FFTCalculator-Setup-<yyyy.mm.dd>.exe, the version in its name equals its version resource',
			        re.fullmatch(r'FFTCalculator-Setup-(\d{4}\.\d\d\.\d\d)\.exe', name) is not None
			        and name[len('FFTCalculator-Setup-'):-4] == new_v, file=name, version=new_v)
			with open(new_host, 'rb') as fh:
				head = fh.read(8 * 1024 * 1024)
			lv = re.search(rb'requestedExecutionLevel\s+level="(\w+)"', head)
			s.check('S1: its manifest asks for no admin rights (requestedExecutionLevel asInvoker)',
			        bool(lv) and lv.group(1) == b'asInvoker', level=lv and lv.group(1).decode())
			iss = open(os.path.join(vmlab.REPO, 'installer', 'FFTCalculator.iss'), encoding='utf-8').read()
			s.check('S1: the script installs per user (PrivilegesRequired=lowest), 64-bit, Windows 10 and later',
			        all(x in iss for x in ('PrivilegesRequired=lowest', 'ArchitecturesAllowed=x64compatible', 'MinVersion=10.0')))
			stage_bad = [os.path.join(d, f) for d, _s, fs in os.walk(os.path.join(make.BUILD_ROOT, 'stage')) for f in fs
			             if re.search(r'\.(sqlite|cdf)$|^fftcalculator_config\.json|^\.fftcalculator_install_id$|^corrupted\.txt$', f, re.I)]
			s.check('S1: what the build packed (stage\\) holds no database, archive, CDF, settings file or install ID',
			        not stage_bad, found=stage_bad[:5])

		# ---------------------------------------------------------------------------------- the clean VM
		say(f'0. Resetting {vmlab.vm_name(p)}...')
		R.g = g = vmlab.reset(lab, p)
		g.wait_desktop()
		inv0 = inventory(g)
		report['inventory_before'] = inv0
		s.check('0: the VM is clean (nothing of FFTCalculator, no test traces, no Python but Windows\' Store aliases, the '
		        'global environment, PATH included, Windows\' own)', not clean_problems(inv0), problems=clean_problems(inv0))
		iso = isolation(g)
		s.check('0: isolated (no shared folder, no network drive, this PC\'s localhost unreachable)',
		        iso.get('shared_folders') == 0 and not iso.get('network_drives') and iso.get('host_loopback_445') is False,
		        isolation={k: iso.get(k) for k in ('shared_folders', 'network_drives', 'host_loopback_445')})
		who = guest_json(g, '$r = @{ admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('
		                    '[Security.Principal.WindowsBuiltInRole]::Administrator); groups = @(whoami /groups /fo csv | ConvertFrom-Csv | '
		                    'Where-Object { $_."Group Name" -match "Administrators" } | ForEach-Object { $_."Group Name" + " " + $_.Attributes }) }')
		s.check('0: the test user is a standard user (not an administrator)', who.get('admin') is False, who=who)
		downloads = inv0['profile'] + r'\Downloads'
		g.push(new_host, downloads)
		setup = downloads + '\\' + os.path.basename(new_host)
		older = None
		if older_host:
			g.push(older_host, downloads)
			older = downloads + '\\' + os.path.basename(older_host)
		for f in ('installer_ui.ps1', 'installed_probe.py', 'settings_probe.py'):
			g.push(os.path.join(GUEST_WIN, f), R.work)
		sha = guest_json(g, f'$r = @{{ sha = (Get-FileHash -LiteralPath {_ps_quote(setup)} -Algorithm SHA256).Hash }}')['sha']
		s.check('0: only the Setups go in, sha256 equal to this PC\'s', sha.lower() == vmlab._sha256(new_host).lower(),
		        setups=[os.path.basename(new_host), older_host and os.path.basename(older_host)])
		profile_dir = inv0['profile']
		default_app = profile_dir + r'\AppData\Local\Programs\THEMIS-FFT-CALCULATOR'
		start_lnk = profile_dir + r'\AppData\Roaming' + '\\' + START_LNK

		# ---------------------------------------------------------------------------------- S2: default install
		say('S2. Install as a standard user to Setup\'s default folder')
		rc, secs, log = R.setup_silent(setup, 'S2_install')
		st = state(g)
		app = (st.get('entry') or {}).get('location')
		report['S2'] = {'rc': rc, 'seconds': secs, 'state': st}
		s.check('S2: Setup exit 0 as a standard user, no elevation asked', rc == 0, rc=rc, seconds=secs)
		s.check('S2: in Setup\'s default folder %LOCALAPPDATA%\\Programs\\THEMIS-FFT-CALCULATOR', app == default_app, app=app)
		if not app:
			raise Fail('S2: nothing installed; stopping.')
		t = R.tree(app)
		report['S2']['tree'] = t
		# The layout: <any>\\THEMIS-FFT-CALCULATOR\\{program,data,tmp,cache}. Setup makes program\\, data\\ and tmp\\ (its
		# settings step runs with TEMP there); cache\\ is the launcher's, made at the app's first start (checked in S5).
		s.check('S2: after Setup: THEMIS-FFT-CALCULATOR\\{program,data,tmp} + settings, README, uninstaller (cache\\ at first start)',
		        set(t.get('top') or []) - {'cache'} == {'program', 'data', 'tmp', 'fftcalculator_config.json', 'README.md',
		                                                'unins000.exe', 'unins000.dat'}, top=t.get('top'))
		report['S2']['cache_after_setup'] = 'cache' in (t.get('top') or [])
		s.check('S2: program\\ holds python\\, app\\, setup\\ and the launcher FFTCalculator.pyw',
		        set(t.get('program') or []) == {'python', 'app', 'setup', 'FFTCalculator.pyw'}, program=t.get('program'))
		cfg = st.get('settings') or {}
		want_root = app.replace('\\', '/') + '/data'
		s.check('S2: settings data_root = <main>/data, cdf_dir = <main>/data/pydata',
		        cfg.get('data_root') == want_root and cfg.get('cdf_dir') == want_root + '/pydata',
		        data_root=cfg.get('data_root'), cdf_dir=cfg.get('cdf_dir'))
		s.check('S2: the uninstall entry: FFTCalculator ' + new_v, (st.get('entry') or {}).get('name') == 'FFTCalculator'
		        and (st.get('entry') or {}).get('version') == new_v, entry=st.get('entry'))
		s.check('S2: Start-menu and desktop shortcuts made', st.get('start_menu_lnk') and st.get('desktop_lnk'))
		inv = inventory(g)
		s.check('S2: nothing machine-wide: no HKLM key or uninstall entry, nothing in ProgramData or Public',
		        not inv.get('hklm_fftcalculator') and not [e for e in inv.get('uninstall_entries') or [] if e.upper().startswith('HKEY_LOCAL_MACHINE')]
		        and not [h for h in inv.get('named_hits') or [] if h.lower().startswith(('c:\\programdata', 'c:\\users\\public'))],
		        entries=inv.get('uninstall_entries'), hits=[h for h in inv.get('named_hits') or [] if not h.lower().startswith(app.lower())])
		pf = guest_json(g, "$r = @{ pf = @(Get-ChildItem -LiteralPath $env:ProgramFiles, ${env:ProgramFiles(x86)} -Force -ErrorAction SilentlyContinue | "
		                   "Where-Object { $_.Name -match 'FFTCalculator|THEMIS|Python' } | ForEach-Object { $_.FullName }) }")
		s.check('S2: nothing in Program Files', not pf.get('pf'), found=pf.get('pf'))
		s.check('S2: no Setup or uninstaller window left, no process left from Setup', not [x for x in inv.get('processes') or []
		        if re.search(r'Setup|unins|_iu', x, re.I)], processes=inv.get('processes'))

		# ---------------------------------------------------------------------------------- S3: its own Python
		say('S3. Its own Python, the pinned packages, nothing of the build PC\'s data')
		s.check('S3: before the install the PC offered no Python (only Windows\' Store aliases)',
		        not inv0.get('python_on_path') and not inv0.get('user_site'), store_aliases=inv0.get('python_store_aliases'))
		pr = R.py(app, 'installed_probe.py')
		report['S3'] = {'isolated': {k: v for k, v in pr.items() if k != 'dists'}}
		s.check('S3: the install\'s runtime is Python 3.12.10, run from program\\python', pr.get('version') == '3.12.10'
		        and pr.get('executable', '').lower().startswith((app + r'\program\python').lower()), version=pr.get('version'),
		        executable=pr.get('executable'))
		pins, got = lock_pins(), {norm(k): v for k, v in (pr.get('dists') or {}).items()}
		wrong = {k: (v, got.get(k)) for k, v in pins.items() if got.get(k) != v}
		extra = sorted(k for k in got if k not in pins)
		report['S3']['dists'] = pr.get('dists')
		s.check(f'S3: every one of the {len(pins)} packages of requirements.lock.txt installed at its pinned version',
		        bool(pins) and not wrong, wrong=wrong)
		s.check('S3: no package beyond the lock but the runtime\'s own pip', set(extra) <= {'pip'}, extra=extra)
		s.check('S3: every package from the install\'s own site-packages',
		        all(x.lower().startswith((app + r'\program\python').lower()) for x in pr.get('dist_paths') or []) and bool(pr.get('dist_paths')),
		        paths=pr.get('dist_paths'))
		# A hostile PC: a module in the user's site-packages (pip install --user) and one on PYTHONPATH; the runtime
		# started WITHOUT -I, as someone might by hand.
		appdata_site = profile_dir + r'\AppData\Roaming\Python\Python312\site-packages'
		bogus = R.work + r'\bogus_path'
		put_text(g, appdata_site + r'\fftcalculator_planted_user_site.py', 'PLANTED = True\n')
		put_text(g, appdata_site + r'\numpy\__init__.py', 'raise ImportError("planted numpy in the user site")\n')
		put_text(g, bogus + r'\fftcalculator_planted_pythonpath.py', 'PLANTED = True\n')
		put_text(g, bogus + r'\numpy\__init__.py', 'raise ImportError("planted numpy on PYTHONPATH")\n')
		hostile = R.py(app, 'installed_probe.py', isolated=False, env={'PYTHONPATH': bogus, 'PYTHONHOME': bogus}, must=False)
		report['S3']['hostile'] = {k: v for k, v in hostile.items() if k != 'dists'}
		s.check('S3: without -I, a planted user site-packages and PYTHONPATH/PYTHONHOME are ignored (numpy from the install)',
		        hostile.get('fftcalculator_planted_user_site') is None and hostile.get('fftcalculator_planted_pythonpath') is None
		        and (hostile.get('numpy_file') or '').lower().startswith(app.lower()),
		        user_site=hostile.get('fftcalculator_planted_user_site'), pythonpath=hostile.get('fftcalculator_planted_pythonpath'),
		        numpy=hostile.get('numpy_file') or hostile.get('numpy_error'), failed=hostile.get('failed'))
		g.script(f'Remove-Item -LiteralPath {_ps_quote(profile_dir + chr(92) + "AppData" + chr(92) + "Roaming" + chr(92) + "Python")}, '
		         f'{_ps_quote(bogus)} -Recurse -Force -ErrorAction SilentlyContinue', timeout=120, host_timeout=240)
		s.check('S3: no database, archive, CDF or validation file shipped: the install holds none after Setup',
		        not t.get('suspect'), found=t.get('suspect'))
		s.check('S3: the data folder holds only what Setup makes (its install ID and an empty pydata\\)',
		        set(t.get('data') or []) <= {r'\data\.fftcalculator_install_id', r'\data\pydata'}, data=t.get('data'))
		s.check('S3: the settings are a fresh file (archive off, as the code\'s default; not the build PC\'s)',
		        not ((cfg.get('archive') or {}).get('enabled')) and len(t.get('configs') or []) == 1,
		        archive=cfg.get('archive'), configs=t.get('configs'))

		# ---------------------------------------------------------------------------------- S4: no drive letters
		say('S4. No drive letter of the build PC in what was installed')
		regv = R.reg()
		report['S4'] = {'registry': regv}
		values = [*json.dumps(cfg, ensure_ascii=False).split('"'), *(v for d in regv.values() for v in d.values())]
		s.check('S4: settings and registry name only the install\'s own drive (C:)', not drive_letters_in(values, {'C'}),
		        other=drive_letters_in(values, {'C'}))
		s.check('S4: no text file of the install names the build PC (E:/FFTCalculator, its user)', not t.get('text_with_build_pc'),
		        found=t.get('text_with_build_pc'))

		# ---------------------------------------------------------------------------------- S5 + S6: locks
		if want('S5') or want('S6'):
			say('S5/S6. The window from the Start-menu shortcut; the one lock, held by the app and by a program using the database, against Setup and the uninstaller')
			unins = app + r'\unins000.exe'
			archive = app + r'\data\pydata\mms_preprocessed.sqlite'
			res = R.ui('S5S6', [
				{'op': 'start_lnk', 'tag': 'S5', 'lnk': start_lnk, 'app': app, 'title': WINDOW_TITLE, 'shot': 'S5_window.png'},
				{'op': 'silent', 'tag': 'S5_setup', 'file': setup, 'timeout_s': 600,
				 'args': ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/LOG={R.work}\\S5_setup.log']},
				{'op': 'silent', 'tag': 'S5_unins', 'file': unins, 'timeout_s': 600,
				 'args': ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/LOG={R.work}\\S5_unins.log']},
				{'op': 'close_app', 'app': app},
				{'op': 'hold_archive', 'tag': 'S6', 'app': app, 'db': archive},
				{'op': 'silent', 'tag': 'S6_setup', 'file': setup, 'timeout_s': 600,
				 'args': ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/LOG={R.work}\\S6_setup.log']},
				{'op': 'silent', 'tag': 'S6_unins', 'file': unins, 'timeout_s': 600,
				 'args': ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/LOG={R.work}\\S6_unins.log']},
				{'op': 'release', 'tag': 'S6'},
			])
			report['S5S6'] = res
			w = R.step(res, 'start_lnk')
			s.check('S5: the Start-menu shortcut runs the install\'s pythonw.exe -I FFTCalculator.pyw',
			        (w.get('target') or '').lower() == (app + r'\program\python\pythonw.exe').lower()
			        and '-I' in (w.get('arguments') or '') and 'FFTCalculator.pyw' in (w.get('arguments') or ''),
			        target=w.get('target'), arguments=w.get('arguments'), workdir=w.get('workdir'))
			s.check(f'S5: opened from the shortcut, the window "{WINDOW_TITLE}" appears (no error box)',
			        bool(w.get('window')) and not w.get('other_windows'), window=w.get('window'), seconds=w.get('seconds'),
			        other=w.get('other_windows'), shot=w.get('shot'))
			a, b = R.step(res, 'silent', 'S5_setup'), R.step(res, 'silent', 'S5_unins')
			la, lb = R.log('S5_setup.log'), R.log('S5_unins.log')
			s.check('S5: Setup while the window is open refuses (exit 1): the one lock, another FFTCalculator program running',
			        a.get('exit_code') == 1 and 'Refused: Another FFTCalculator program is running' in la, exit_code=a.get('exit_code'),
			        log=[x for x in la.splitlines() if 'Refused' in x][:2])
			s.check('S5: the uninstaller while the window is open refuses: the one lock, another FFTCalculator program running',
			        'Refused: Another FFTCalculator program is running' in lb, exit_code=b.get('exit_code'),
			        log=[x for x in lb.splitlines() if 'Refused' in x][:2])
			s.check('S5: the silent runs showed no window', not a.get('inno_windows_left') and not b.get('inno_windows_left'),
			        left=[a.get('inno_windows_left'), b.get('inno_windows_left')])
			top5 = R.tree(app).get('top') or []
			s.check('S5: after the first start the layout is complete: {program,data,tmp,cache}',
			        {'program', 'data', 'tmp', 'cache'} <= set(top5), top=top5,
			        cache_after_setup=report['S2'].get('cache_after_setup'))
			c = R.step(res, 'close_app')
			s.check('S5: the window closes as a user closes it (WM_CLOSE), the app exits 0', c.get('closed') and c.get('exit_code') == 0
			        and not c.get('killed'), close=c)
			h = R.step(res, 'hold_archive')
			s.check('S6: a program using the database (the app\'s own preproc_archive._connect) holds the one lock',
			        h.get('ready') and 'held=True' in (h.get('said') or ''), holder=h)
			a, b = R.step(res, 'silent', 'S6_setup'), R.step(res, 'silent', 'S6_unins')
			la, lb = R.log('S6_setup.log'), R.log('S6_unins.log')
			s.check('S6: Setup while a program uses the database refuses (exit 1): the one lock',
			        a.get('exit_code') == 1 and 'Refused: Another FFTCalculator program is running' in la, exit_code=a.get('exit_code'),
			        log=[x for x in la.splitlines() if 'Refused' in x][:2])
			s.check('S6: the uninstaller while a program uses the database refuses: the one lock',
			        'Refused: Another FFTCalculator program is running' in lb, exit_code=b.get('exit_code'),
			        log=[x for x in lb.splitlines() if 'Refused' in x][:2])
			after = state(g)
			s.check('S5/S6: after the four refusals the install is whole (entry, program\\, uninstaller, settings, shortcuts, key)',
			        after.get('entry') and after.get('program_exists') and after.get('unins') and after.get('settings_exists')
			        and after.get('start_menu_lnk') and after.get('hkcu_fftcalculator'), after={k: after.get(k) for k in
			        ('program_exists', 'unins', 'settings_exists', 'start_menu_lnk', 'desktop_lnk', 'hkcu_fftcalculator')})

		# ---------------------------------------------------------------------------------- S7: the settings file
		if want('S7'):
			say('S7. The settings file: missing, then unreadable')
			cfgp = app + r'\fftcalculator_config.json'
			g.script(f'Move-Item -LiteralPath {_ps_quote(cfgp)} -Destination {_ps_quote(R.work + chr(92) + "settings_saved.json")} -Force',
			         timeout=60, host_timeout=180)
			res = R.ui('S7a', [
				{'op': 'start_lnk', 'tag': 'S7a', 'lnk': start_lnk, 'app': app, 'title': WINDOW_TITLE, 'shot': 'S7a_window.png'},
				{'op': 'close_app', 'app': app},
			])
			w, c = R.step(res, 'start_lnk'), R.step(res, 'close_app')
			s.check('S7: with no settings file the window opens on the defaults (no error box) and closes, exit 0',
			        bool(w.get('window')) and not w.get('other_windows') and c.get('closed') and c.get('exit_code') == 0,
			        window=w.get('window'), other=w.get('other_windows'), close=c)
			sp = R.py(app, 'settings_probe.py', app)
			report['S7'] = {'missing': sp}
			s.check('S7: the defaults put the data folder in <main>\\data (data_root unset: beside the settings file)',
			        (sp.get('data_root') or '').replace('\\', '/').rstrip('/').lower() == (app.replace('\\', '/') + '/data').lower(),
			        probe=sp)
			s.check('S7: the window saved its settings on close (the file exists again)', sp.get('settings_exists'),
			        settings=sp.get('settings_path'))
			put_text(g, cfgp, '{ this is not JSON, FFTCalculator')
			res = R.ui('S7u', [
				{'op': 'start_lnk', 'tag': 'S7u', 'lnk': start_lnk, 'app': app, 'title': WINDOW_TITLE, 'shot': 'S7u_window.png'},
				{'op': 'close_app', 'app': app},
			])
			w, c = R.step(res, 'start_lnk'), R.step(res, 'close_app')
			s.check('S7: with an unreadable settings file the window opens on the defaults (no error box) and closes, exit 0',
			        bool(w.get('window')) and not w.get('other_windows') and c.get('closed') and c.get('exit_code') == 0,
			        window=w.get('window'), other=w.get('other_windows'), close=c)
			after_app = guest_json(g, f'$r = @{{ t = [IO.File]::ReadAllText({_ps_quote(cfgp)}) }}').get('t') or ''
			report['S7']['unreadable_after_app'] = after_app[:400]
			put_text(g, cfgp, '{ this is not JSON, FFTCalculator')        # Setup's turn: the same unreadable file
			rc, secs, log = R.setup_silent(setup, 'S7b_reinstall')
			st7 = state(g)
			un = guest_json(g, f"$r = @{{ u = @(Get-ChildItem -LiteralPath {_ps_quote(app)} -Force -Filter 'fftcalculator_config.json.unreadable-*' | "
			                   "ForEach-Object { $_.Name + '|' + [IO.File]::ReadAllText($_.FullName) }) }")
			report['S7']['unreadable'] = {'rc': rc, 'kept': un.get('u'), 'settings': st7.get('settings')}
			s.check('S7: Setup again over an unreadable settings file: exit 0, the file kept as .unreadable-<time>',
			        rc == 0 and any(x.endswith('|{ this is not JSON, FFTCalculator') for x in un.get('u') or []), rc=rc, kept=un.get('u'))
			s.check('S7: ... and a new, valid settings file with the data folder',
			        (st7.get('settings') or {}).get('data_root') == want_root, settings=st7.get('settings'))

		# ---------------------------------------------------------------------------------- S9: the database question
		if want('S9'):
			say('S9. The uninstaller wizard: the database question\'s default button')
			put_text(g, app + r'\data\pydata\mms1\keep_me.bin', 'a downloaded file the default answer must keep\n')
			db_before = uninstall_test.census(g, app + r'\data')
			res = R.ui('S9', [{'op': 'wizard', 'tag': 'S9', 'file': app + r'\unins000.exe',
			                   'args': [f'/LOG={R.work}\\S9_unins.log'], 'rules': RULES_DEFAULT_NO, 'timeout_s': 900}])
			wz = R.step(res, 'wizard')
			report['S9'] = wz
			d = next((x for x in wz.get('dialogs') or [] if x.get('rule') == 'db_default'), None)
			s.check('S9: the wizard asks "Also delete the database?" with Yes and No', bool(d) and set(d.get('buttons') or []) == {'Yes', 'No'},
			        text=(d or {}).get('text'), buttons=(d or {}).get('buttons'), shot=(d or {}).get('shot'))
			s.check('S9: its default button (what Enter presses) is No', bool(d) and d.get('default_button') == 'No' and d.get('default_id') == 7,
			        default=(d or {}).get('default_button'), default_id=(d or {}).get('default_id'), styled=(d or {}).get('defpush_style'))
			s.check('S9: confirm, the question (answered by the default) and "successfully removed", nothing unexpected',
			        wz.get('unexpected') == 0 and {x.get('rule') for x in wz.get('dialogs') or []} == {'confirm', 'db_default', 'done'}
			        and all(x.get('press_ok') for x in wz.get('dialogs') or []), dialogs=[(x.get('rule'), x.get('pressed'), x.get('press_ok')) for x in wz.get('dialogs') or []])
			gone = state(g, app)
			db_after = uninstall_test.census(g, app + r'\data')
			s.check('S9: the default answer kept the database whole (same files and bytes, the planted file, the archive)',
			        db_after.get('exists') and db_after.get('files') == db_before.get('files') and db_after.get('bytes') == db_before.get('bytes'),
			        before={k: db_before.get(k) for k in ('files', 'bytes')}, after={k: db_after.get(k) for k in ('files', 'bytes')})
			s.check('S9: program\\, settings, uninstaller, entry, shortcuts and HKCU\\Software\\FFTCalculator gone',
			        not gone.get('entry') and not gone.get('program_exists') and not gone.get('unins') and not gone.get('settings_exists')
			        and not gone.get('start_menu_lnk') and not gone.get('desktop_lnk') and not gone.get('hkcu_fftcalculator'),
			        left=gone.get('top'))
			s.check('S9: only the kept database stays in the main folder', set(gone.get('top') or []) == {'data'}, left=gone.get('top'))

		# ---------------------------------------------------------------------------------- S10: upgrade, downgrade
		if want('S10') and older:
			say(f'S10. Upgrade {old_v} -> {new_v}; {old_v} over {new_v} refused')
			rc, secs, log = R.setup_silent(older, 'S10_older')
			st = state(g)
			s.check(f'S10: {old_v} installs into the default folder and takes up the kept database', rc == 0
			        and (st.get('entry') or {}).get('version') == old_v and (st.get('settings') or {}).get('data_root') == want_root,
			        rc=rc, entry=st.get('entry'), data_root=(st.get('settings') or {}).get('data_root'))
			cfgp = app + r'\fftcalculator_config.json'
			g.script(f'$p = {_ps_quote(cfgp)}; $j = Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json\r\n'
			         '$j | Add-Member -NotePropertyName installer_test_marker -NotePropertyValue "kept across the upgrade" -Force\r\n'
			         '$j.download.concurrent = 3\r\n'
			         '[IO.File]::WriteAllText($p, ($j | ConvertTo-Json -Depth 8), (New-Object Text.UTF8Encoding $false))',
			         timeout=60, host_timeout=180)
			db_before = uninstall_test.census(g, app + r'\data')
			rc, secs, log = R.setup_silent(setup, 'S10_upgrade')
			st = state(g)
			db_after = uninstall_test.census(g, app + r'\data')
			cf = st.get('settings') or {}
			report['S10'] = {'upgrade_rc': rc, 'settings': cf, 'db_before': db_before, 'db_after': db_after}
			s.check(f'S10: {new_v} over {old_v}: exit 0, the entry says {new_v}', rc == 0 and (st.get('entry') or {}).get('version') == new_v,
			        rc=rc, entry=st.get('entry'))
			s.check('S10: the upgrade kept every setting, unknown ones too', cf.get('installer_test_marker') == 'kept across the upgrade'
			        and (cf.get('download') or {}).get('concurrent') == 3 and cf.get('data_root') == want_root,
			        marker=cf.get('installer_test_marker'), download=cf.get('download'))
			s.check('S10: the upgrade left the database\'s files alone, and the install ID file equals the registry\'s',
			        db_after.get('files') == db_before.get('files') and db_after.get('bytes') == db_before.get('bytes')
			        and db_after.get('id_file') and db_after.get('id_file') == db_after.get('id_reg'),
			        before={k: db_before.get(k) for k in ('files', 'bytes')}, after={k: db_after.get(k) for k in ('files', 'bytes', 'id_file', 'id_reg')})
			rc, secs, log = R.setup_silent(older, 'S10_downgrade')
			st = state(g)
			s.check(f'S10: the older Setup over {new_v}, silent, refuses (exit 1), its log saying a newer one is installed',
			        rc == 1 and 'newer' in log.lower(), rc=rc, log=[x for x in log.splitlines() if 'newer' in x.lower() or 'Refused' in x][:3])
			s.check(f'S10: after the refusal {new_v} is installed and whole', (st.get('entry') or {}).get('version') == new_v
			        and st.get('program_exists') and st.get('unins'), entry=st.get('entry'))
			res = R.ui('S10w', [{'op': 'start_lnk', 'tag': 'S10w', 'lnk': start_lnk, 'app': app, 'title': WINDOW_TITLE,
			                     'shot': 'S10_window.png'}, {'op': 'close_app', 'app': app}])
			w, c = R.step(res, 'start_lnk'), R.step(res, 'close_app')
			s.check('S10: the upgraded app opens its window from the shortcut and closes, exit 0',
			        bool(w.get('window')) and not w.get('other_windows') and c.get('closed') and c.get('exit_code') == 0,
			        window=w.get('window'), other=w.get('other_windows'), close=c)

		# The default install goes, database too (silent /DELETEDATABASE)
		st = state(g)
		if st.get('entry'):
			say('   uninstalling the default install with /DELETEDATABASE')
			rc, secs, log = R.uninstall_silent(st['entry']['uninstall'], 'default_unins_delete', '/DELETEDATABASE')
			gone = state(g, app)
			s.check('S11: silent /DELETEDATABASE of the default install: exit 0, the main folder gone, database included',
			        rc == 0 and not gone.get('app_exists') and not gone.get('entry'), rc=rc, left=gone.get('top'))

		# ---------------------------------------------------------------------------------- S8: other drives
		if want('S8'):
			for tag, folder, dataroot, fs in (('S8q', 'Q:\\Programme \u03a9 \u7a0b\u5e8f', None, 'NTFS, Greek/CJK folder'),
			                                   ('S8r', 'R:\\', 'Q:\\FFT Datenbank \u03a9', 'exFAT, a whole drive; database on Q:')):
				say(f'S8. Install to {folder} ({fs})')
				extra = [f'/DIR={folder}'] + ([f'/DATAROOT={dataroot}'] if dataroot else [])
				rc, secs, log = R.setup_silent(setup, f'{tag}_install', *extra)
				st = state(g)
				where = (st.get('entry') or {}).get('location')
				want_app = folder.rstrip('\\') + '\\THEMIS-FFT-CALCULATOR'
				want_db = (dataroot or (want_app + '\\data'))
				cf = st.get('settings') or {}
				s.check(f'S8: {folder}: Setup exit 0, the program in {want_app} (the name added)', rc == 0 and where == want_app,
				        rc=rc, location=where, seconds=secs)
				if not where:
					continue
				tt = R.tree(where)
				s.check(f'S8: {folder}: program\\, tmp\\ and the settings there (cache\\ at first start); the database where chosen',
				        {'program', 'tmp', 'fftcalculator_config.json'} <= set(tt.get('top') or [])
				        and ('data' in (tt.get('top') or [])) == (dataroot is None)
				        and cf.get('data_root') == want_db.replace('\\', '/') and cf.get('cdf_dir') == want_db.replace('\\', '/') + '/pydata',
				        top=tt.get('top'), data_root=cf.get('data_root'), cdf_dir=cf.get('cdf_dir'))
				drives = {want_app[0].upper(), want_db[0].upper()}
				rv = R.reg()
				vals = [*json.dumps(cf, ensure_ascii=False).split('"'), *(v for d in rv.values() for v in d.values())]
				s.check(f'S8: {folder}: settings and registry name only {"/".join(sorted(drives))}: (and C: for Windows\' own)',
				        not drive_letters_in(vals, drives | {'C'}) and not [v for v in vals if re.search(r'(?i)Local\\Programs\\THEMIS', str(v))],
				        other=drive_letters_in(vals, drives | {'C'}))
				res = R.ui(tag, [{'op': 'start_lnk', 'tag': tag, 'lnk': start_lnk, 'app': where, 'title': WINDOW_TITLE,
				                  'shot': f'{tag}_window.png'}, {'op': 'close_app', 'app': where}])
				w, c = R.step(res, 'start_lnk'), R.step(res, 'close_app')
				s.check(f'S8: {folder}: the window opens from the shortcut and closes, exit 0',
				        bool(w.get('window')) and not w.get('other_windows') and c.get('closed') and c.get('exit_code') == 0,
				        window=w.get('window'), other=w.get('other_windows'), target=w.get('target'), close=c)
				top8 = R.tree(where).get('top') or []
				s.check(f'S8: {folder}: after the first start cache\\ is there too', 'cache' in top8, top=top8)
				sp = R.py(where, 'settings_probe.py', where)
				s.check(f'S8: {folder}: the app\'s temp folder is the install\'s tmp\\ on {want_app[0]}:',
				        (sp.get('temp') or '').lower() == (want_app + '\\tmp').lower(), temp=sp.get('temp'))
				rc, secs, log = R.uninstall_silent(st['entry']['uninstall'], f'{tag}_unins', '/DELETEDATABASE')
				gone = state(g, where)
				left_db = guest_json(g, f'$r = @{{ db = (Test-Path -LiteralPath {_ps_quote(want_db)}); app = (Test-Path -LiteralPath {_ps_quote(want_app)});'
				                        f' parent = @(if (Test-Path -LiteralPath {_ps_quote(folder)}) {{ Get-ChildItem -LiteralPath {_ps_quote(folder)} -Force | '
				                        "Where-Object { $_.Name -notmatch '^(System Volume Information|\\$RECYCLE\\.BIN)$' } | ForEach-Object { $_.Name } }) }")
				s.check(f'S8: {folder}: silent /DELETEDATABASE exit 0; the program folder and the database gone',
				        rc == 0 and not left_db.get('db') and not left_db.get('app') and not gone.get('entry'), rc=rc, left=left_db)
				s.check(f'S8: {folder}: nothing of FFTCalculator\'s left in the folder chosen', not left_db.get('parent'),
				        holds=left_db.get('parent'))
				still = guest_json(g, f'$r = @{{ e = (Test-Path -LiteralPath {_ps_quote(folder)}) }}').get('e')
				if folder.endswith('\\'):
					s.check(f'S8: {folder}: the drive itself stays', still is True)
				else:
					# Graham, 2026-12-16: "Make the uninstaller delete the folder chosen for install, ONLY if it was
					# created by the installer". Setup made this one (the VM is fresh), so it goes, once empty.
					s.check(f'S8: {folder}: Setup made the folder chosen, so the uninstaller removed it (empty)', still is False,
					        exists=still, made_folder=(rv.get('HKCU:\\Software\\FFTCalculator') or {}).get('MadeFolder'))
					s.check(f'S8: {folder}: Setup noted it made the folder (HKCU\\Software\\FFTCalculator MadeFolder)',
					        ((rv.get('HKCU:\\Software\\FFTCalculator') or {}).get('MadeFolder') or '').lower() == folder.lower(),
					        made_folder=(rv.get('HKCU:\\Software\\FFTCalculator') or {}).get('MadeFolder'))

			# ---------------------------------------------------------------------------------- S12: the folder chosen
			if want('S12'):
				# Graham, 2026-12-16: the uninstaller deletes the folder chosen for install ONLY if Setup created it. An
				# existing folder stays; folders Setup made go once empty; a file of the user's (or a kept database)
				# keeps the folder that holds it.
				say('S12. The folder chosen for the install: removed only when Setup made it, and only once empty')
				cases = [
					# tag, folder chosen, made by the test beforehand, a user file put in (folder) before the uninstall,
					# uninstall switches, what must exist after, what must be gone after
					('S12a', 'Q:\\Vorhanden \u03a9', 'Q:\\Vorhanden \u03a9', None, ['/DELETEDATABASE'],
					 ['Q:\\Vorhanden \u03a9'], ['Q:\\Vorhanden \u03a9\\THEMIS-FFT-CALCULATOR']),
					('S12b', 'Q:\\Neu \u03a9\\Tiefer \u7a0b\u5e8f', None, 'Q:\\Neu \u03a9', ['/DELETEDATABASE'],
					 ['Q:\\Neu \u03a9\\mine.txt'], ['Q:\\Neu \u03a9\\Tiefer \u7a0b\u5e8f']),
					('S12c', 'Q:\\Behalten \u03a9', None, None, [],
					 ['Q:\\Behalten \u03a9\\THEMIS-FFT-CALCULATOR\\data'], ['Q:\\Behalten \u03a9\\THEMIS-FFT-CALCULATOR\\program']),
					('S12d', 'Q:\\Leer \u03a9\\Tiefer', None, None, ['/DELETEDATABASE'], [], ['Q:\\Leer \u03a9']),
				]
				for tag, folder, premade, user_in, unins_extra, must_exist, must_be_gone in cases:
					if premade:
						g.script(f'[IO.Directory]::CreateDirectory({_ps_quote(premade)}) | Out-Null', timeout=60, host_timeout=120)
					rc, secs, log = R.setup_silent(setup, f'{tag}_install', f'/DIR={folder}')
					st = state(g)
					where = (st.get('entry') or {}).get('location')
					made = (R.reg().get('HKCU:\\Software\\FFTCalculator') or {}).get('MadeFolder')
					s.check(f'{tag}: {folder}: installed ({"existing folder" if premade else "a new folder"}), exit 0',
					        rc == 0 and where == folder + '\\THEMIS-FFT-CALCULATOR', rc=rc, location=where, made_folder=made)
					if not where:
						continue
					want_made = None if premade else (user_in or folder.split('\\')[0] + '\\' + folder.split('\\')[1])
					s.check(f'{tag}: Setup noted {"no folder of its own" if premade else want_made + " as the top folder it made"}',
					        (made or None) == want_made, made_folder=made)
					if user_in:
						put_text(g, user_in + '\\mine.txt', 'the user\'s own file, put here after the install\n')
					rc, secs, log = R.uninstall_silent(st['entry']['uninstall'], f'{tag}_unins', *unins_extra)
					ex = guest_json(g, '$r = @{ ' + '; '.join(f'p{i} = (Test-Path -LiteralPath {_ps_quote(x)})'
					                                         for i, x in enumerate(must_exist + must_be_gone)) + ' }')
					exists = {x: ex.get(f'p{i}') for i, x in enumerate(must_exist + must_be_gone)}
					s.check(f'{tag}: after the uninstall {" ".join(unins_extra) or "(database kept)"}: '
					        f'{", ".join(must_exist) or "-"} still there; {", ".join(must_be_gone)} gone',
					        rc == 0 and all(exists[x] for x in must_exist) and not any(exists[x] for x in must_be_gone),
					        rc=rc, exists=exists, log_lines=[x for x in (log or '').splitlines() if 'folder Setup made' in x or 'Kept, not empty' in x][:6])
					# The VM keeps no trace for the next case: the test's own leftovers go.
					top = premade or user_in or folder.split('\\')[0] + '\\' + folder.split('\\')[1]
					g.script(f'Remove-Item -LiteralPath {_ps_quote(top)} -Recurse -Force -ErrorAction SilentlyContinue',
					         timeout=300, host_timeout=420)

		# ---------------------------------------------------------------------------------- S11: the end
		say('S11. The end: nothing of FFTCalculator\'s left')
		inv1 = inventory(g)
		report['inventory_after'] = inv1
		s.check('S11: the global environment (machine and user, PATH included) as before the first install, and Windows\' own',
		        not env_changed(inv0, inv1) and not env_problems(inv1), changed=env_changed(inv0, inv1),
		        not_default=env_problems(inv1))
		ours = {k: v for k, v in clean_problems(inv1).items() if k not in ('vmlab_io', 'downloads', 'environment')}
		if 'named_hits' in ours:          # the Setups the test put in Downloads, and its own work folder
			ours['named_hits'] = [h for h in ours['named_hits'] if not h.lower().startswith((downloads.lower() + '\\', 'c:\\vmlab-io'))]
			if not ours['named_hits']:
				del ours['named_hits']
		s.check('S11: nothing of FFTCalculator\'s left: no entry, key, shortcut, process, folder or file named for it '
		        '(the test\'s own C:\\vmlab-io and the Setups in Downloads apart)', not ours, left=ours)
		s.check('S11: Inno left nothing in %TEMP% (is-*.tmp, _iu*)', not inv1.get('temp_inno'), left=inv1.get('temp_inno'))
	except Fail as e:
		s.check('the test ran to the end', False, error=str(e)[-1500:])
	except Exception:  # noqa: BLE001 -- a crash is a failed step, recorded
		import traceback
		s.check('the test ran to the end', False, error=traceback.format_exc()[-2500:])
	finally:
		if R.g is not None:
			try:
				R.g.pull(R.work, os.path.join(dest, 'guest'))
			except Exception as e:  # noqa: BLE001 -- reported, not fatal
				say(f'  (pull of the guest work folder: {str(e)[:200]})')
		report['seconds'] = round(time.monotonic() - t_all, 1)
		report['all_passed'] = bool(s.steps) and all(x['ok'] for x in s.steps)
		with open(os.path.join(dest, 'report.json'), 'w', encoding='utf-8') as fh:
			json.dump(report, fh, indent=1, ensure_ascii=False)
		if not args.keep and vmlab.running(vmlab.vm_name(p)):
			vmlab.power_off(vmlab.vm_name(p), gracefully=True)
	n_ok = sum(x['ok'] for x in s.steps)
	say(f'Installer test: {n_ok} of {len(s.steps)} checks passed in {report["seconds"] / 60:.1f} min; report {dest}\\report.json')
	for x in s.steps:
		if not x['ok']:
			say(f'  FAIL {x["step"]}')
	return 0 if report['all_passed'] else 1


# ------------------------------------------------------------------------- this PC's load, and the VM's own stalls

STALL = re.compile(r'Giving up catch-up|Not bothering to attempt catching up|AHCI#\d: Port \d reset|Guest seems to be unresponsive|Guest is alive|Guru Meditation')


def vbox_stalls(log_path):
	"""The stall signs in a VBox.log, each with this PC's local time: the VM's clock lagging a minute ("Giving up
	catch-up"), the guest resetting a disk port after a request took over 30 s, a missed heartbeat. On 2026-12-15/16
	both check-all freezes came after such signs, and at power-off the VM's own timers had not run for an hour."""
	out, t0 = [], None
	try:
		fh = open(log_path, encoding='utf-8', errors='replace')
	except OSError:
		return out
	with fh:
		for line in fh:
			m = re.match(r'(\d+):(\d\d):(\d\d)\.\d+ (.*)', line.rstrip('\n'))
			if not m:
				continue
			if t0 is None and 'Log opened ' in m[4]:
				t0 = datetime.datetime.fromisoformat(m[4].split('Log opened ')[1][:19]).replace(tzinfo=datetime.timezone.utc)
			if t0 and STALL.search(m[4]) and 'Guest Log' not in m[4]:
				when = t0 + datetime.timedelta(hours=int(m[1]), minutes=int(m[2]), seconds=int(m[3]))
				out.append(f'{when.astimezone():%m-%d %H:%M:%S} {m[4][:160]}')
	return out


class HostWatch:
	"""While a test runs: this PC's load every 5 s (typeperf: CPU, free memory, paging, each disk's latency and queue,
	VirtualBox's own CPU and memory) into <dest>\\host_load.csv; at the end, the VM's VBox.log copied beside it and its
	stall signs listed. Graham, 2026-12-16: his PC was under heavy load at some point, which might explain the freezes;
	this puts the two side by side."""

	COUNTERS = [r'\Processor(_Total)\% Processor Time', r'\Memory\Available MBytes', r'\Memory\Pages/sec',
	            r'\PhysicalDisk(*)\Avg. Disk sec/Transfer', r'\PhysicalDisk(*)\Current Disk Queue Length',
	            r'\Process(VBoxHeadless*)\% Processor Time', r'\Process(VBoxHeadless*)\Working Set']

	# typeperf takes a process's counters only if it runs when typeperf starts, and the VM's starts later: VirtualBox's
	# own process is sampled here instead, every 5 s (working set, private bytes, CPU seconds, page faults so far).
	VBOX_SAMPLER = (
		"$o = OUT; 'time,pid,ws_mb,private_mb,cpu_s,page_faults' | Set-Content -LiteralPath $o -Encoding ASCII; "
		"while ($true) { foreach ($p in @(Get-CimInstance Win32_Process -Filter \"Name='VBoxHeadless.exe'\")) { "
		"'{0},{1},{2},{3},{4},{5}' -f (Get-Date -Format 'MM-dd HH:mm:ss'), $p.ProcessId, [int]($p.WorkingSetSize/1MB), "
		"[int]($p.PrivatePageCount/1MB), [int](($p.KernelModeTime + $p.UserModeTime)/1e7), $p.PageFaults | "
		"Add-Content -LiteralPath $o -Encoding ASCII }; Start-Sleep -Seconds 5 }")

	def __init__(self, lab, p, dest):
		self.lab, self.p, self.dest, self.procs = lab, p, dest, []

	def __enter__(self):
		import subprocess
		try:
			self.procs.append(subprocess.Popen(['typeperf', *self.COUNTERS, '-si', '5', '-f', 'CSV', '-y',
			                                    '-o', os.path.join(self.dest, 'host_load.csv')],
			                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
			self.procs.append(subprocess.Popen(['powershell', '-NoProfile', '-Command', self.VBOX_SAMPLER.replace(
			                                        'OUT', _ps_quote(os.path.join(self.dest, 'vbox_process.csv')))],
			                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
		except OSError as e:
			say(f'  (no host load record: {e})')
		return self

	def __exit__(self, *exc):
		import shutil
		for proc in self.procs:
			proc.terminate()
			try:
				proc.wait(30)
			except Exception:  # noqa: BLE001
				pass
		log = os.path.join(self.lab.vms, vmlab.vm_name(self.p), 'Logs', 'VBox.log')
		if os.path.isfile(log):
			shutil.copy2(log, os.path.join(self.dest, 'VBox.log'))
		self.stalls = vbox_stalls(os.path.join(self.dest, 'VBox.log'))
		with open(os.path.join(self.dest, 'vm_stalls.txt'), 'w', encoding='utf-8') as fh:
			fh.write('\n'.join(self.stalls) + '\n')
		say(f'  VM stall signs in VBox.log: {len(self.stalls)}' + ''.join(f'\n    {x}' for x in self.stalls[:12]))
		return False


# ------------------------------------------------------------------------------- the first start, measured (Graham)

def importtime_top(text, n=25):
	"""-X importtime's stderr: the total, and the n slowest top-level imports (cumulative seconds)."""
	rows = []
	for line in text.splitlines():
		m = re.match(r'import time:\s+(\d+) \|\s+(\d+) \|( *)(\S+)', line)
		if m:
			rows.append((int(m[2]) / 1e6, len(m[3]) // 2, m[4], int(m[1]) / 1e6))
	top = [r for r in rows if r[1] == 0]
	return {'total_s': round(sum(r[0] for r in top), 2), 'modules': len(rows),
	        'slowest_top_level': [(name, round(c, 2)) for c, _d, name, _s in sorted(top, reverse=True)[:n]],
	        'slowest_self': [(name, round(s_, 2)) for _c, _d, name, s_ in sorted(rows, key=lambda r: -r[3])[:n]]}


def cmd_firststart(args):
	"""Why the window's first start takes ~70 s in the VM, and why Setup takes minutes (Graham, 2026-12-16). From a
	clean reset: Setup silently into the default folder (timed, files counted); then the window started five ways,
	each timed until "FFT Calculator" is up, then closed: 1 cold, by the installed python.exe -X importtime (the
	import times into a file); 2 the same again (warm); 3 with matplotlib's font list deleted (its rebuild alone);
	4 the real Start-menu shortcut (warm); 5 the shortcut after a VM restart (the disk cache cold again, Windows
	Defender's verdicts kept). Bytecode files are counted before and after the first start (any written then?)."""
	import uninstall_test  # noqa: F401 -- guest-session retry
	from dryrun import Steps, guest_json, state
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	make = vmlab._installer_make()
	setup_host = args.setup or make.newest_setup()
	stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
	dest = os.path.join(lab.runs, f'{p["name"]}-firststart-{stamp}')
	os.makedirs(dest)
	s = Steps()
	R = Run(lab, p, dest, s)
	rep = {'setup': os.path.basename(setup_host), 'setup_bytes': os.path.getsize(setup_host), 'started': stamp}
	t_all = time.monotonic()

	def files_and_pyc(app):
		return guest_json(R.g, f"""
$all = @([IO.Directory]::EnumerateFiles('\\\\?\\' + {_ps_quote(app + chr(92) + 'program')}, '*', 'AllDirectories'))
$pyc = @($all | Where-Object {{ $_.EndsWith('.pyc') }})
$r = @{{ files = $all.Count; pyc = $pyc.Count; bytes = [long]($all | ForEach-Object {{ (New-Object IO.FileInfo $_).Length }} | Measure-Object -Sum).Sum;
        newest_pyc = $(if ($pyc) {{ ($pyc | ForEach-Object {{ [IO.File]::GetLastWriteTimeUtc($_) }} | Sort-Object | Select-Object -Last 1).ToString('o') }}) }}
""", timeout=900)

	def cache_tree(app):
		return guest_json(R.g, f"""
$c = {_ps_quote(app + chr(92) + 'cache')}
$r = @{{ items = @(if (Test-Path -LiteralPath $c) {{ Get-ChildItem -LiteralPath $c -Recurse -Force -File | ForEach-Object {{
    $_.FullName.Substring($c.Length) + ' ' + $_.Length + ' ' + $_.LastWriteTimeUtc.ToString('o') }} }}) }}
""")

	try:
		with HostWatch(lab, p, dest):
			say(f'Resetting {vmlab.vm_name(p)}...')
			R.g = g = vmlab.reset(lab, p)
			g.wait_desktop()
			inv0 = inventory(g)
			s.check('0: the VM is clean', not clean_problems(inv0), problems=clean_problems(inv0))
			downloads = inv0['profile'] + r'\Downloads'
			g.push(setup_host, downloads)
			setup = downloads + '\\' + os.path.basename(setup_host)
			g.push(os.path.join(GUEST_WIN, 'installer_ui.ps1'), R.work)
			start_lnk = inv0['profile'] + r'\AppData\Roaming' + '\\' + START_LNK

			say(f'1. Setup {os.path.basename(setup_host)} silently into the default folder')
			rc, secs, log = R.setup_silent(setup, 'install')
			app = (state(g).get('entry') or {}).get('location')
			n_files = len(re.findall(r'^\S+ \S+\s+Dest filename:', log or '', re.M))
			stamps = re.findall(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\s+Dest filename:', log or '', re.M)
			copy_s = None
			if len(stamps) > 1:
				f = lambda x: datetime.datetime.strptime(x, '%Y-%m-%d %H:%M:%S.%f')  # noqa: E731
				copy_s = round((f(stamps[-1]) - f(stamps[0])).total_seconds(), 1)
			rep['install'] = {'rc': rc, 'seconds': secs, 'files_in_log': n_files, 'copy_seconds': copy_s,
			                  'files_per_s': round(n_files / copy_s, 1) if copy_s else None}
			s.check('1: Setup exit 0', rc == 0 and bool(app), rc=rc, seconds=secs, app=app)
			if not app:
				raise Fail('nothing installed')
			rep['before_first_start'] = files_and_pyc(app)
			say(f'   {secs} s; {n_files} files copied in {copy_s} s; program\\: {rep["before_first_start"]}')

			py = app + r'\program\python\python.exe'
			launcher = app + r'\program\FFTCalculator.pyw'
			cwd = app + r'\program\app'
			runs = []

			def start(tag, how):
				if how == 'importtime':
					step = {'op': 'start_cmd', 'tag': tag, 'file': py, 'args': ['-I', '-X', 'importtime', launcher], 'cwd': cwd,
					        'stderr': f'{R.work}\\{tag}_importtime.txt', 'app': app, 'title': WINDOW_TITLE, 'shot': f'{tag}.png'}
				else:
					step = {'op': 'start_lnk', 'tag': tag, 'lnk': start_lnk, 'app': app, 'title': WINDOW_TITLE, 'shot': f'{tag}.png'}
				res = R.ui(tag, [step, {'op': 'close_app', 'app': app}])
				w = R.step(res, step['op'])
				rec = {'tag': tag, 'how': how, 'seconds': w.get('seconds'), 'window': w.get('window'), 'cpu': w.get('cpu')}
				if how == 'importtime':
					rec['imports'] = importtime_top(R.log(f'{tag}_importtime.txt') or '')
				runs.append(rec)
				say(f'   {tag}: window after {rec["seconds"]} s (cpu {rec["cpu"]})' + (f'; imports {rec["imports"]["total_s"]} s, slowest '
				    f'{rec["imports"]["slowest_top_level"][:6]}' if 'imports' in rec else ''))
				s.check(f'{tag}: the window opened', bool(w.get('window')), seconds=w.get('seconds'))
				return rec

			say('2. The window, five ways')
			start('1_cold_importtime', 'importtime')
			rep['after_first_start'] = files_and_pyc(app)
			rep['cache_after_first_start'] = cache_tree(app)
			start('2_warm_importtime', 'importtime')
			g.script(f'Remove-Item -Path {_ps_quote(app + chr(92) + "cache" + chr(92) + "matplotlib" + chr(92) + "fontlist-*.json")} -Force',
			         timeout=60, host_timeout=120)
			start('3_no_fontlist_importtime', 'importtime')
			start('4_warm_shortcut', 'shortcut')
			say('   restarting the VM (disk cache cold)...')
			vmlab.power_off(vmlab.vm_name(p), gracefully=True)
			R.g = g = vmlab.bring_up(lab, p)
			g.wait_desktop()
			start('5_after_restart_shortcut', 'shortcut')
			rep['runs'] = runs
	except Fail as e:
		s.check('the measurement ran to the end', False, error=str(e)[-1500:])
	except Exception:  # noqa: BLE001
		import traceback
		s.check('the measurement ran to the end', False, error=traceback.format_exc()[-2500:])
	finally:
		if R.g is not None:
			try:
				R.g.pull(R.work, os.path.join(dest, 'guest'))
			except Exception as e:  # noqa: BLE001
				say(f'  (pull of the guest work folder: {str(e)[:200]})')
		rep['seconds'] = round(time.monotonic() - t_all, 1)
		rep['steps'] = s.steps
		with open(os.path.join(dest, 'report.json'), 'w', encoding='utf-8') as fh:
			json.dump(rep, fh, indent=1, ensure_ascii=False)
		if not args.keep and vmlab.running(vmlab.vm_name(p)):
			vmlab.power_off(vmlab.vm_name(p), gracefully=True)
	say(f'first start measured; report {dest}\\report.json')
	return 0 if all(x['ok'] for x in s.steps) else 1


# ---------------------------------------------------------------------------------------- a linked clone of 'base'

def clone_profile(p, suffix):
	"""The profile of a linked clone: the same machine (same user, drives, locale), VM name vmlab-<profile><suffix>."""
	q = dict(p)
	q['name'] = p['name'] + suffix
	return q


def cmd_clone(args):
	"""A linked clone of the profile's clean 'base' snapshot, with its own 'base': a second, identical clean machine
	for running two tests at once (differencing disks, so it costs little). Isolated as vmlab's own VMs are."""
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	src, q = vmlab._require_vm(p), clone_profile(p, args.suffix)
	dst = vmlab.vm_name(q)
	if vmlab.registered(dst):
		say(f'{dst} exists already (snapshots: {", ".join(vmlab.snapshots(dst)) or "none"}).')
		return 0
	vmlab.vbm('clonevm', src, '--snapshot', vmlab.BASE, '--options', 'link', '--name', dst, '--basefolder', lab.vms,
	          '--register', timeout=1800)
	vmlab.isolate(dst)
	leaks = vmlab.isolation_leaks(lab, dst)
	if leaks:
		raise Fail(f'{dst} could reach this PC: {leaks}')
	vmlab.vbm('snapshot', dst, 'take', vmlab.BASE, timeout=900)
	say(f'{dst}: linked clone of {src}\'s {vmlab.BASE!r}, its own {vmlab.BASE!r} taken. '
	    f'vm/vmlab-installer-test run {p["name"]} --clone {args.suffix} uses it; unclone removes it.')
	return 0


def cmd_unclone(args):
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	q = clone_profile(p, args.suffix)
	vmlab.destroy(lab, q)
	say(f'{vmlab.vm_name(q)} deleted.')
	return 0


def main(argv):
	ap = argparse.ArgumentParser(prog='vmlab-installer-test', description=__doc__.split('\n\n')[0])
	ap.add_argument('--lab')
	sub = ap.add_subparsers(dest='cmd', required=True)
	s = sub.add_parser('suite'); s.add_argument('profile'); s.add_argument('target', choices=('check', 'check-all'))
	s.add_argument('extra', nargs='*', help='passed to make.py (e.g. --visible, --only=static,layout)')
	s.add_argument('--older', help='the older Setup to put beside the newest (default for check-all: 2026.11.25)')
	s.add_argument('--slow', type=float, help='multiply the suites\' time limits by this (guest/windows/slow_suite.py)')
	s.add_argument('--keep', action='store_true'); s.set_defaults(fn=cmd_suite)
	s = sub.add_parser('inventory'); s.add_argument('profile'); s.add_argument('--tag'); s.set_defaults(fn=cmd_inventory)
	s = sub.add_parser('clean'); s.add_argument('profile'); s.add_argument('--keep', action='store_true'); s.set_defaults(fn=cmd_clean)
	s = sub.add_parser('run'); s.add_argument('profile'); s.add_argument('--only', help='S1,S5,... (S2-S4 and S11 always run)')
	s.add_argument('--setup', help='this Setup instead of the newest build'); s.add_argument('--older', help='the Setup to upgrade from (default: the build before)')
	s.add_argument('--clone', metavar='SUFFIX', help='run on the linked clone vmlab-<profile><SUFFIX> (see clone)')
	s.add_argument('--keep', action='store_true'); s.set_defaults(fn=cmd_run)
	s = sub.add_parser('attach'); s.add_argument('profile'); s.add_argument('--wait', type=float, default=12, help='hours'); s.set_defaults(fn=cmd_attach)
	s = sub.add_parser('firststart'); s.add_argument('profile'); s.add_argument('--setup', help='this Setup instead of the newest build')
	s.add_argument('--keep', action='store_true'); s.set_defaults(fn=cmd_firststart)
	for n, fn in (('clone', cmd_clone), ('unclone', cmd_unclone)):
		s = sub.add_parser(n); s.add_argument('profile'); s.add_argument('--suffix', default='b'); s.set_defaults(fn=fn)
	args, unknown = ap.parse_known_args(argv)
	if unknown:
		if args.cmd != 'suite':
			ap.error('unrecognised arguments: ' + ' '.join(unknown))
		args.extra = [*args.extra, *unknown]           # make.py's own options (--visible, --only=...)
	return args.fn(args)


if __name__ == '__main__':
	if os.name != 'nt':
		sys.exit('vmlab-installer-test runs under a Windows Python (vm/vmlab-installer-test from WSL).')
	try:
		sys.exit(main(sys.argv[1:]))
	except Fail as e:
		print(f'vmlab-installer-test: {e}', file=sys.stderr)
		sys.exit(2)
