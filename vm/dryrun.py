"""A dry run of FFTCalculator in a vmlab Windows VM, as a user would do it: install with the newest Setup (silently, to
Setup's own default folder), do FFT work in the installed app, uninstall; every step checked inside the VM.

  vm/vmlab-dryrun win11 [--day 2017-03-15 ...] [--dir Q:\\FFTCalculator] [--no-reset] [--keep]
                                                                         (WSL; in cmd: vm\\vmlab-dryrun.cmd)

  1. reset    the VM back to its clean 'base' snapshot (--no-reset: as it is, started)
  1b. isolation  nothing of this PC is visible in the VM: no shared folder, no network drive, this PC's localhost
              (10.0.2.2) unreachable; the internet (CDAWeb) is
  2. stage    only the newest Setup goes in, to the test user's Downloads, as a user would have downloaded it
  3. install  Setup /VERYSILENT on the test user's desktop, no /DIR (Setup's default: the user's Programs folder;
              --dir gives one)
  4. fft      the installed app's own Python runs guest/windows/fft_dryrun.py: one day (default 2017-03-15) through
              the event window's steps for the probes the baseline has, the CDFs downloaded from CDAWeb in the VM
              into the install's own data folder; the output copied out and compared here, byte for byte, with the
              reference (REFERENCE below; --baseline gives another)
  5. uninstall  unins000.exe /VERYSILENT; waits for Inno's _unins.tmp copy, then checks what is gone and what stays
  6. pull     the logs, the FFT output and report.json to <lab>\\runs\\<profile>-dryrun-<time>\\

Exit 0 only if every check passed. --keep leaves the VM running afterwards (default: shut down).
Runs under the Windows venv's Python, as vmlab does, through vmlab's guest control only (copyto/copyfrom/run). The
test's own files (the FFT script, the logs) live in the VM's C:\\vmlab-io and leave with the next reset.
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

APP_KEY = r'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{22763021-5EF8-4BED-B50A-31408F38F271}_is1'
# The FFT step's reference (2026-12-14): 2017-03-15, MMS1-4, B and E with f_ce, made on this PC by fft_dryrun.run_day
# from CDFs downloaded fresh from CDAWeb (so with FGM, as the VM's app downloads it), byte-identical between the code
# before and after the switch to cdflib (_wsl_scratch/cdflib_pipeline_venv.py). The 11-23 baseline it replaces was
# made on a PC with no FGM for that day, so it had no f_ce line.
REFERENCE = 'vmlab_fft_reference_2026-12-14'
SILENT = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART']


class Steps:
	def __init__(self):
		self.steps = []

	def check(self, name, ok, **detail):
		self.steps.append({'step': name, 'ok': bool(ok), **detail})
		say(f'  [{"PASS" if ok else "FAIL"}] {name}' + (f'  {json.dumps(detail, ensure_ascii=False)[:300]}' if detail else ''))
		return bool(ok)


def guest_json(g, body, admin=False, timeout=300):
	"""Run PowerShell that leaves its answer in $r; return it as Python (base64 of UTF-8 JSON, so CJK survives)."""
	rc, out = g.script(body + '\r\n$j = $r | ConvertTo-Json -Depth 6 -Compress\r\n'
	                   'Write-Output ("B64:" + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($j)))\r\n'
	                   'Write-Output "VMLAB-EXIT 0"', admin=admin, timeout=timeout, host_timeout=timeout + 120)
	m = re.search(r'B64:([A-Za-z0-9+/=]+)', out)
	if rc != 0 or not m:
		raise Fail(f'guest probe failed (rc {rc}): {out.strip()[-1500:]}')
	return json.loads(base64.b64decode(m.group(1)).decode('utf-8'))


def state(g, app=None):
	"""What is installed, from the uninstall entry and the files (app: the folder to look at, else the entry's)."""
	return guest_json(g, f"""
$r = @{{}}
$e = Get-ItemProperty -LiteralPath {_ps_quote(APP_KEY)} -ErrorAction SilentlyContinue
if ($e) {{ $r.entry = @{{ location = "$($e.InstallLocation)".TrimEnd('\\'); uninstall = "$($e.UninstallString)".Trim('"');
                         version = "$($e.DisplayVersion)"; name = "$($e.DisplayName)" }} }} else {{ $r.entry = $null }}
$app = {_ps_quote(app or '')}
if (-not $app -and $r.entry) {{ $app = $r.entry.location }}
$r.app = $app
$r.hkcu_fftcalculator = Test-Path 'HKCU:\\Software\\FFTCalculator'
if (Test-Path 'HKCU:\\Software\\FFTCalculator') {{ $r.data_root_reg = (Get-ItemProperty 'HKCU:\\Software\\FFTCalculator').DataRoot }}
if ($app) {{
  $r.app_exists = Test-Path -LiteralPath $app
  $r.pythonw = Test-Path -LiteralPath (Join-Path $app 'program\\python\\pythonw.exe')
  $r.launcher = Test-Path -LiteralPath (Join-Path $app 'program\\FFTCalculator.pyw')
  $r.program_exists = Test-Path -LiteralPath (Join-Path $app 'program')
  $r.unins = Test-Path -LiteralPath (Join-Path $app 'unins000.exe')
  $cfg = Join-Path $app 'fftcalculator_config.json'
  $r.settings_exists = Test-Path -LiteralPath $cfg
  if ($r.settings_exists) {{ $r.settings = Get-Content -LiteralPath $cfg -Raw -Encoding UTF8 | ConvertFrom-Json }}
  $r.data_exists = Test-Path -LiteralPath (Join-Path $app 'data')
  if ($r.app_exists) {{ $r.top = @(Get-ChildItem -LiteralPath $app -Force | ForEach-Object {{ $_.Name }}) }}
  $r.processes = @(Get-CimInstance Win32_Process | Where-Object {{ $_.ExecutablePath -and
                   $_.ExecutablePath.StartsWith($app, 'OrdinalIgnoreCase') }} | ForEach-Object {{ "$($_.ProcessId) $($_.ExecutablePath)" }})
}}
$sm = Join-Path $env:APPDATA 'Microsoft\\Windows\\Start Menu\\Programs\\FFTCalculator.lnk'
$dt = Join-Path ([Environment]::GetFolderPath('Desktop')) 'FFTCalculator.lnk'
$r.start_menu_lnk = Test-Path -LiteralPath $sm
$r.desktop_lnk = Test-Path -LiteralPath $dt
$r.user = [Environment]::UserName
$r.profile = $env:USERPROFILE
""")


def isolation(g):
	"""What the VM can reach of this PC and of the internet, asked as the test user."""
	return guest_json(g, r"""
$r = @{}
# Guest Additions 7.2 put VBoxControl.exe in System32; older ones in their own folder.
$vbc = @("$env:SystemRoot\System32\VBoxControl.exe", (Join-Path $env:ProgramFiles 'Oracle\VirtualBox Guest Additions\VBoxControl.exe')) |
	Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
$sf = if ($vbc) { (& $vbc -nologo sharedfolder list 2>&1 | Out-String).Trim() } else { 'no VBoxControl' }
$r.shared_folders_raw = $sf
$m = [regex]::Match($sf, 'mappings \((\d+)\)')
$r.shared_folders = if ($m.Success) { [int]$m.Groups[1].Value } else { $null }
$r.network_drives = @(Get-WmiObject Win32_LogicalDisk -Filter 'DriveType=4' | ForEach-Object { $_.DeviceID })
$c = New-Object System.Net.Sockets.TcpClient
try { $a = $c.BeginConnect('10.0.2.2', 445, $null, $null); $r.host_loopback_445 = ($a.AsyncWaitHandle.WaitOne(3000) -and $c.Connected) }
catch { $r.host_loopback_445 = $false } finally { $c.Close() }
try { $r.cdaweb_ips = @([Net.Dns]::GetHostAddresses('cdaweb.gsfc.nasa.gov') | ForEach-Object { "$_" }) }
catch { $r.cdaweb_ips = @(); $r.dns_error = "$_" }
""")


def baseline_probes(baseline, days):
	"""The MMS probes the baseline's files for these days come from (their MMS<n> folders and image names)."""
	found = set()
	for d in days:
		for root, _dirs, names in os.walk(os.path.join(baseline, d)):
			for n in [*names, os.path.basename(root)]:
				m = re.match(r'MMS(\d)(?:_|$)', n)
				if m:
					found.add(int(m.group(1)))
	return sorted(found) or [1, 2, 3, 4]


def compare(baseline, run_root, days):
	"""The run's files against the baseline's, byte for byte, for the given days."""
	def tree(root):
		out = {}
		for d, _s, names in os.walk(root):
			for n in names:
				out[os.path.relpath(os.path.join(d, n), root).replace('\\', '/')] = os.path.join(d, n)
		return out
	a = {k: v for k, v in tree(baseline).items() if k.split('/')[0] in days}
	b = tree(run_root) if os.path.isdir(run_root) else {}
	differ = []
	for rel in sorted(set(a) & set(b)):
		with open(a[rel], 'rb') as fa, open(b[rel], 'rb') as fb:
			if fa.read() != fb.read():
				differ.append(rel)
	return {'baseline_files': len(a), 'run_files': len(b), 'equal': len(set(a) & set(b)) - len(differ),
	        'only_baseline': sorted(set(a) - set(b)), 'only_run': sorted(set(b) - set(a)), 'differ': differ,
	        'all_equal': bool(a) and not differ and set(a) == set(b)}


def run_desktop(g, argv, timeout=None, cwd=None):
	t = time.monotonic()
	rc = g.run(argv, desktop=True, timeout=timeout, cwd=cwd)
	return rc, round(time.monotonic() - t, 1)


def main(argv):
	ap = argparse.ArgumentParser(prog='vmlab-dryrun', description=__doc__.split('\n\n')[0])
	ap.add_argument('profile')
	ap.add_argument('--day', action='append', help='a day to run (YYYY-MM-DD); default 2017-03-15')
	ap.add_argument('--no-reset', action='store_true')
	ap.add_argument('--keep', action='store_true', help='leave the VM running afterwards')
	ap.add_argument('--dir', help='install into this folder in the VM (Setup /DIR=...) instead of Setup\'s default')
	ap.add_argument('--baseline', help=f'the FFT output to compare with (<folder>\\<day>\\...); default '
	                                   f'<data home>\\{REFERENCE}')
	ap.add_argument('--setup', help='this FFTCalculator-Setup-*.exe (on this PC) instead of the newest build')
	ap.add_argument('--lab')
	args = ap.parse_args(argv)
	days = args.day or ['2017-03-15']
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	if p['os'] != 'windows':
		raise Fail('FFTCalculator\'s Setup is Windows-only: a dry run needs a Windows profile.')
	make = vmlab._installer_make()
	baseline = args.baseline or os.path.join(make.DATA_HOME, REFERENCE)
	for d in days:
		if not os.path.isdir(os.path.join(baseline, d)):
			raise Fail(f'No baseline for {d} in {baseline}: the FFT step compares against it.')
	stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
	dest = os.path.join(lab.runs, f'{p["name"]}-dryrun-{stamp}')
	os.makedirs(dest)
	s = Steps()
	t_all = time.monotonic()
	g = work = None
	report = {'profile': p['name'], 'vm': vmlab.vm_name(p), 'days': days, 'started': stamp, 'steps': s.steps}
	try:
		say(f'1. {"Starting" if args.no_reset else "Resetting"} {vmlab.vm_name(p)}...')
		g = vmlab.bring_up(lab, p) if args.no_reset else vmlab.reset(lab, p)
		before = state(g)
		s.check('reset: nothing installed', before.get('entry') is None and not before.get('hkcu_fftcalculator'),
		        user=before.get('user'), profile=before.get('profile'))
		iso = isolation(g)
		report['isolation'] = iso
		s.check('isolation: no host shared folder (VBoxControl)', iso.get('shared_folders') == 0, got=iso.get('shared_folders_raw'))
		s.check('isolation: no network drive', not iso.get('network_drives'), drives=iso.get('network_drives'))
		s.check('isolation: this PC\'s localhost (10.0.2.2:445) unreachable', iso.get('host_loopback_445') is False)
		s.check('isolation: internet reachable (cdaweb.gsfc.nasa.gov resolves)', bool(iso.get('cdaweb_ips')),
		        ips=iso.get('cdaweb_ips'), error=iso.get('dns_error'))

		setup_host = args.setup or make.newest_setup()
		if not setup_host or not os.path.isfile(setup_host):
			raise Fail(f'No Setup at {setup_host!r}: build one (make installer) or give --setup.')
		say(f'2. Copying only {os.path.basename(setup_host)} into the test user\'s Downloads...')
		downloads = before['profile'] + r'\Downloads'
		g.push(setup_host, downloads)
		setup = downloads + '\\' + os.path.basename(setup_host)
		report['setup'] = os.path.basename(setup_host)
		work = vmlab.GUEST_IO + r'\dryrun'
		g.push(os.path.join(HERE, 'guest', 'windows', 'fft_dryrun.py'), work)
		host_sha = vmlab._sha256(setup_host)
		got = guest_json(g, f'$r = @{{ sha = (Get-FileHash -LiteralPath {_ps_quote(setup)} -Algorithm SHA256).Hash }}')
		s.check('stage: Setup in the VM equals the host\'s (sha256)', got['sha'].lower() == host_sha.lower(),
		        setup=setup, sha256=host_sha)

		say(f'3. Installing (silent, {"into " + args.dir if args.dir else "Setup" + chr(39) + "s default folder"}) '
		    'on the test user\'s desktop...')
		rc, secs = run_desktop(g, [setup, *SILENT, *([f'/DIR={args.dir}'] if args.dir else []),
		                           f'/LOG={work}\\install.log'], timeout=1800)
		after = state(g)
		app = (after.get('entry') or {}).get('location')
		report['install'] = {'rc': rc, 'seconds': secs, 'state': after, 'dir': args.dir}
		s.check('install: Setup exit code 0', rc == 0, rc=rc, seconds=secs)
		s.check('install: uninstall entry, version ' + make.setup_version(setup_host),
		        (after.get('entry') or {}).get('version') == make.setup_version(setup_host), entry=after.get('entry'))
		if args.dir:
			want = args.dir.rstrip('\\').lower()
			s.check('install: in the folder given (/DIR)',
			        bool(app) and (app.lower() == want or app.lower().startswith(want + '\\')), app=app, dir=args.dir)
		else:
			s.check('install: in Setup\'s default folder under the user\'s profile',
			        bool(app) and app.lower().startswith(after['profile'].lower() + '\\appdata\\local\\programs\\')
			        and app.endswith('\\THEMIS-FFT-CALCULATOR'), app=app)
		s.check('install: program\\python\\pythonw.exe and the launcher', after.get('pythonw') and after.get('launcher'))
		cfg = after.get('settings') or {}
		want_root = (app or '').replace('\\', '/') + '/data'
		s.check('install: settings data_root = <install>\\data', cfg.get('data_root') == want_root,
		        data_root=cfg.get('data_root'), cdf_dir=cfg.get('cdf_dir'))
		s.check('install: Start-menu and desktop shortcuts', after.get('start_menu_lnk') and after.get('desktop_lnk'))
		if rc != 0 or not app:
			raise Fail('Setup did not install; stopping here (its log is pulled below).')

		# The probes the baseline has for these days (the 2026-12-14 reference: MMS1-4; the 11-23 baseline: MMS1
		# only): an event image draws every probe with data, so the VM runs the same probes.
		probes = baseline_probes(baseline, days)
		report['probes'] = probes
		say(f'4. FFT work: {", ".join(days)}, MMS{",".join(map(str, probes))}, in the installed app '
		    '(downloads from CDAWeb inside the VM)...')
		out = after['profile'] + r'\Documents\FFTCalculator dry run'
		py = app + r'\program\python\python.exe'
		rc, secs = run_desktop(g, [py, '-I', '-X', 'utf8', work + r'\fft_dryrun.py', app, out,
		                           '--probes=' + ','.join(map(str, probes)), *days], timeout=6 * 3600)
		g.pull(out, os.path.join(dest, 'fft'))
		with open(os.path.join(dest, 'fft', 'FFTCalculator dry run', 'report.json'), encoding='utf-8') as fh:
			fft = json.load(fh)
		report['fft'] = {k: v for k, v in fft.items() if k != 'days'} | {'days': fft.get('days'), 'rc': rc, 'seconds': secs}
		s.check('fft: ran under the installed Python, app code from the install', fft.get('app_code_from_install'),
		        executable=fft.get('executable'), app_code=fft.get('event_export_from'))
		dl = sum((d.get('downloaded_bytes') or 0) for d in (fft.get('days') or {}).values())
		s.check('fft: CDFs downloaded from CDAWeb into the install\'s data folder', dl > 0,
		        megabytes=round(dl / 1e6, 1), cdf_dir=fft.get('cdf_dir'))
		ev = sum((d.get('events') or 0) for d in (fft.get('days') or {}).values())
		s.check('fft: events found', ev > 0, events=ev)
		c = report['compare'] = compare(baseline, os.path.join(dest, 'fft', 'FFTCalculator dry run', 'run'), days)
		s.check(f'fft: every output file byte-identical to {os.path.basename(baseline.rstrip(os.sep))} (compared '
		        'on this PC)', c['all_equal'],
		        equal=f'{c["equal"]} of {c["baseline_files"]}', differ=c['differ'], only_baseline=c['only_baseline'],
		        only_run=c['only_run'], error=(fft.get('error') or '')[-600:])
		s.check('fft: no FFT scratch left', fft.get('scratch_left_anywhere') is False)
		s.check('fft: exit code 0', rc == 0, rc=rc, seconds=secs)

		say('5. Uninstalling (silent)...')
		unins = after['entry']['uninstall']
		# unins000.exe starts its copy (_unins.tmp) from %TEMP% and, silently, waits for it; then the file system
		# catching up: wait until the entry and unins000.exe are gone (make.run_uninstaller's rule), up to 5 min.
		rc, secs = run_desktop(g, [vmlab.PS_EXE, '-NoProfile', '-Command',
		                           f'$p = Start-Process -FilePath {_ps_quote(unins)} -ArgumentList '
		                           f'{",".join(_ps_quote(a) for a in SILENT + [f"/LOG={work}" + chr(92) + "uninstall.log"])} '
		                           '-PassThru -Wait; $c = $p.ExitCode; $t = Get-Date; '
		                           f'while (((Test-Path -LiteralPath {_ps_quote(APP_KEY)}) -or (Test-Path -LiteralPath {_ps_quote(unins)})'
		                           " -or (Get-Process | Where-Object { $_.ProcessName -like '_unins*' -or $_.ProcessName -like '_iu*' }))"
		                           ' -and ((Get-Date) - $t).TotalSeconds -lt 300)'
		                           ' { Start-Sleep -Milliseconds 500 }; exit $c'], timeout=1800)
		gone = state(g, app)
		report['uninstall'] = {'rc': rc, 'seconds': secs, 'state': gone}
		s.check('uninstall: exit code 0', rc == 0, rc=rc, seconds=secs)
		s.check('uninstall: uninstall entry gone', gone.get('entry') is None)
		s.check('uninstall: program\\ and unins000.exe gone', not gone.get('program_exists') and not gone.get('unins'),
		        left=gone.get('top'))
		s.check('uninstall: HKCU\\Software\\FFTCalculator gone', not gone.get('hkcu_fftcalculator'))
		s.check('uninstall: shortcuts gone', not gone.get('start_menu_lnk') and not gone.get('desktop_lnk'))
		s.check('uninstall: no process left from the install folder', not gone.get('processes'), left=gone.get('processes'))
		s.check('uninstall: the database (data\\) kept, as a plain uninstall does', gone.get('data_exists'),
		        left=gone.get('top'))
	except Fail as e:
		s.check('dry run ran to the end', False, error=str(e)[-1500:])
	except Exception:  # noqa: BLE001 -- a crash in the dry run is a failed step, recorded
		import traceback
		s.check('dry run ran to the end', False, error=traceback.format_exc()[-2000:])
	finally:
		if g is not None and work:
			for f in ('install.log', 'uninstall.log'):
				try:
					g.pull(work + '\\' + f, os.path.join(dest, 'logs'))
				except Exception as e:  # noqa: BLE001 -- a log that is not there is reported, not fatal
					say(f'  (no {f}: {str(e)[:200]})')
		report['seconds'] = round(time.monotonic() - t_all, 1)
		report['all_passed'] = bool(s.steps) and all(x['ok'] for x in s.steps)
		with open(os.path.join(dest, 'report.json'), 'w', encoding='utf-8') as fh:
			json.dump(report, fh, indent=1, ensure_ascii=False)
		if not args.keep and vmlab.running(vmlab.vm_name(p)):
			vmlab.power_off(vmlab.vm_name(p), gracefully=True)
	n_ok = sum(x['ok'] for x in s.steps)
	say(f'Dry run: {n_ok} of {len(s.steps)} checks passed in {report["seconds"] / 60:.1f} min; report {dest}\\report.json')
	return 0 if report['all_passed'] else 1


if __name__ == '__main__':
	if os.name != 'nt':
		sys.exit('vmlab-dryrun runs under a Windows Python (vm/vmlab-dryrun from WSL).')
	try:
		sys.exit(main(sys.argv[1:]))
	except Fail as e:
		print(f'vmlab-dryrun: {e}', file=sys.stderr)
		sys.exit(2)
