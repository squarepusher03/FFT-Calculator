"""The uninstaller, tested the way users meet it, in a vmlab Windows VM (2026-12-15, Graham: "Test the uninstaller on the
dry-run"). On the clean VM, in the test user's real desktop session (not a hidden desktop, as the host's tests use),
with only the Setup and this test's scripts put in:

  vm/vmlab-uninstall-test win11 [--setup <exe>] [--keep] [--no-fft]   (WSL; vm/uninstall_test.py says more)

  0. reset, isolation (as the dry run), canaries (user files next to the install and the database), the BEFORE snapshot
     (every file of the profile, Q: and R:, HKCU, the HKLM uninstall keys, delete-on-reboot, scheduled tasks)
  A. install silently to Setup's default folder; the dry run's FFT day fills the database (the download > 0 is the
     control for D's 0)
  B. the app running: a silent uninstall must refuse (its log says the app runs), the install stays whole
  C. the wizard, app still running: confirm Yes; the "is running" box: close the app through its window, Retry;
     "Also delete the database?" No; "successfully removed" OK. Program, entry, shortcuts and key go; data\\ stays whole
  D. install again: the kept database is used (data_root, its ID in the registry, the FFT day downloads 0 bytes, output
     byte-identical to the reference)
  E. the wizard with a database file held open by another program (FileShare None): Yes to delete; the box names the
     holder; the file released, Retry; everything goes, and no delete-on-reboot is queued
  F. install with /DATAROOT on Q: (a Greek and CJK folder name); the database gets a read-only corrupted.txt, a path
     past 260 characters, a CJK file name, a hidden file and a junction to a folder outside it; silent /DELETEDATABASE:
     the database goes, the junction's target survives
  G. Inno's temp copy cleaned up; the AFTER snapshot compared with BEFORE: nothing of FFTCalculator's, Python's, Qt's,
     matplotlib's or Inno's may be left (Windows' own records of what ran are listed apart); canaries unchanged

Every dialog is answered by vm/guest/windows/uninstall_ui.ps1 through UI Automation, by a rule on its text; each is
recorded (title, text, buttons, the button pressed, a PNG of it). A dialog no rule fits fails the scenario.
Report: <lab>\\runs\\<profile>-uninstall-<time>\\ (report.json, audit.json, ui_*\\ with the dialog PNGs, logs\\).
Exit 0 only if every check passed.
"""
import argparse
import codecs
import datetime
import hashlib
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dryrun  # noqa: E402
import vmlab  # noqa: E402
from dryrun import APP_KEY, REFERENCE, SILENT, Steps, compare, guest_json, isolation, run_desktop, state  # noqa: E402
from vmlab import Fail, _ps_quote, say  # noqa: E402

_GC = vmlab.WindowsGuest._gc


def _gc_retrying(self, sub, *args, admin=False, timeout=600):
	"""vmlab's guest command, tried again when VirtualBox could not start the guest session (seen 2026-12-15 while
	Setup loaded the VM: "Error starting guest session (current status is: starting)"). The command did not run then,
	so running it again is safe. Here, not in vmlab.py, which is left as Graham approved it."""
	for attempt in range(5):
		rc, out, err = _GC(self, sub, *args, admin=admin, timeout=timeout)
		if rc == 0 or 'Error starting guest session' not in (err or '') + (out or '') or attempt == 4:
			return rc, out, err
		say(f'   (guest control could not start a session; again in 20 s: {(err or out).strip()[-100:]})')
		time.sleep(20)


vmlab.WindowsGuest._gc = _gc_retrying
DAY = '2017-03-15'
DB_Q = 'Q:\\Datenbank \u03a9 \u6570\u636e'                 # Q:\Datenbank Ω 数据
OUTSIDE = 'Q:\\outside target \u03a9'                      # the junction's target, outside the database
CANARY_NAMES = ('Programs\\Other App\\notes.txt', 'Q:\\FFTCalculator notes \u03a9\\keep.txt',
                'Documents\\THEMIS-FFT-CALCULATOR results\\keep.txt')
RULE = {
	'confirm': {'id': 'confirm', 'match': '(?i)completely remove', 'press': 'Yes', 'required': True},
	'running': {'id': 'running', 'match': '(?i)another fftcalculator program is running', 'press': 'Retry', 'action': 'close_app', 'required': True},
	'keep': {'id': 'db_no', 'match': '(?i)also delete the database', 'press': 'No', 'required': True},
	'delete': {'id': 'db_yes', 'match': '(?i)also delete the database', 'press': 'Yes', 'required': True},
	'held': {'id': 'held', 'match': '(?i)cannot be deleted now', 'press': 'Retry', 'action': 'release_hold', 'required': True},
	'done': {'id': 'done', 'match': '(?i)successfully removed', 'press': 'OK', 'required': True},
}
# What a leftover of this app looks like, in a path, a registry key, a value's name or data.
OURS = re.compile(r'fftcalculator|themis|unins\d{3}|\\_unins|\\_iu[^\\]*\.tmp|\\is-[0-9a-z]{4,}[0-9a-z-]*\.tmp|pythonw?\b|'
                  r'python3|\.pyc\b|__pycache__|matplotlib|spacepy|astropy|pyspedas|pytplot|cdflib|cdaweb|numpy|scipy|'
                  r'pandas|hdf5|pyqt|qt5|qtproject|trolltech|datenbank \u03c9|\\pip\\|setup-20\d\d', re.I)
# Windows' own bookkeeping of what ran or was opened: listed, not counted as the uninstaller's.
WINDOWS_RECORDS = re.compile(r'\\(UserAssist|MuiCache|AppCompatFlags|Compatibility Assistant|RecentDocs|ComDlg32|'
                             r'FeatureUsage|BagMRU|Bags|TypedPaths|RunMRU|CloudStore|Notifications|TaskManager|'
                             r'SearchSettings|ShellNoRoam|Shell\\MuiCache|StartPage2|Explorer\\SessionInfo|'
                             r'UFH\\SHC)\b|'          # UFH\SHC: the shell's history of Start-menu shortcuts made (Start's
                                                      # "Recently added"); written by Windows, not by Setup (2026-12-15)
                             r'\\Microsoft\\Windows\\(Recent|Explorer|Caches|WebCache|Notifications|INetCache)\\', re.I)


def desktop_ps(g, script, *args, timeout=3600):
	return run_desktop(g, [vmlab.PS_EXE, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', script, *args], timeout=timeout)


def silent_uninstall(g, unins, log, extra=()):
	"""As the dry run: unins000.exe started on the desktop, then waited for until its temp copy, the entry and
	unins000.exe are gone (or 5 min). Returns (exit code, seconds)."""
	args = ','.join(_ps_quote(a) for a in [*SILENT, *extra, f'/LOG={log}'])
	return run_desktop(g, [vmlab.PS_EXE, '-NoProfile', '-Command',
	                       f'$p = Start-Process -FilePath {_ps_quote(unins)} -ArgumentList {args} -PassThru -Wait; '
	                       '$c = $p.ExitCode; $t = Get-Date; '
	                       f'while (((Test-Path -LiteralPath {_ps_quote(APP_KEY)}) -or (Test-Path -LiteralPath {_ps_quote(unins)})'
	                       " -or (Get-Process | Where-Object { $_.ProcessName -like '_unins*' -or $_.ProcessName -like '_iu*' }))"
	                       ' -and ((Get-Date) - $t).TotalSeconds -lt 300) { Start-Sleep -Milliseconds 500 }; exit $c'],
	                   timeout=1800)


def read_text(g, path):
	# [IO.File], not Get-Content: Windows PowerShell's Get-Content strings carry note properties (PSPath...) that
	# ConvertTo-Json writes out as an object.
	r = guest_json(g, f'$r = @{{ t = $(if (Test-Path -LiteralPath {_ps_quote(path)}) {{ [IO.File]::ReadAllText('
	                  f'{_ps_quote(path)}) }} else {{ $null }}) }}')
	return r.get('t') or ''


def census(g, root):
	"""Files and bytes under a database folder, the CDFs among them, its install ID, and the registry's."""
	return guest_json(g, f"""
$root = {_ps_quote(root)}
$r = @{{ exists = (Test-Path -LiteralPath $root) }}
if ($r.exists) {{
  $all = @([IO.Directory]::EnumerateFiles('\\\\?\\' + $root, '*', 'AllDirectories'))
  $r.files = $all.Count
  $r.bytes = ($all | ForEach-Object {{ (New-Object IO.FileInfo $_).Length }} | Measure-Object -Sum).Sum
  $cdf = @($all | Where-Object {{ $_ -like '*.cdf' }})
  $r.cdfs = $cdf.Count
  $r.cdf_bytes = ($cdf | ForEach-Object {{ (New-Object IO.FileInfo $_).Length }} | Measure-Object -Sum).Sum
  $r.first_cdf = $(if ($cdf) {{ ($cdf | Sort-Object | Select-Object -First 1).Substring(4) }} else {{ $null }})
  $id = Join-Path $root '.fftcalculator_install_id'
  $r.id_file = $(if (Test-Path -LiteralPath $id) {{ (Get-Content -LiteralPath $id -Raw).Trim() }} else {{ $null }})
}}
$r.id_reg = (Get-ItemProperty 'HKCU:\\Software\\FFTCalculator' -ErrorAction SilentlyContinue).InstallId
$r.data_root_reg = (Get-ItemProperty 'HKCU:\\Software\\FFTCalculator' -ErrorAction SilentlyContinue).DataRoot
""", timeout=900)


def pending(g):
	return guest_json(g, "$r = @{ p = @((Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Session Manager' "
	                     "-Name PendingFileRenameOperations -ErrorAction SilentlyContinue).PendingFileRenameOperations | "
	                     "Where-Object { $_ }) }").get('p') or []


def canaries(g, profile, make=False):
	"""User files a careless uninstall could take: next to the install, next to the database, and a folder in
	Documents named after the app. {path: sha256 or None}."""
	paths = [os.path.join(profile, 'AppData', 'Local', n) if n.startswith('Programs') else
	         n if n[1:3] == ':\\' else os.path.join(profile, n) for n in CANARY_NAMES]
	body = '$r = @{}\r\n'
	for i, p in enumerate(paths):
		if make:
			body += (f'[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName({_ps_quote(p)})) | Out-Null\r\n'
			         f'[IO.File]::WriteAllText({_ps_quote(p)}, "canary {i}: a user file the uninstaller must leave alone")\r\n')
		body += (f'$r[{_ps_quote(p)}] = $(if (Test-Path -LiteralPath {_ps_quote(p)}) {{ (Get-FileHash -LiteralPath '
		         f'{_ps_quote(p)} -Algorithm SHA256).Hash }} else {{ $null }})\r\n')
	return guest_json(g, body)


def ui(g, s, dest, work, tag, steps, timeout=3600):
	"""One run of the UI driver on the desktop; its result (pulled with the dialog PNGs to dest\\ui_<tag>)."""
	local = os.path.join(dest, f'plan_{tag}.json')
	with open(local, 'w', encoding='utf-8') as fh:
		json.dump({'steps': steps}, fh, ensure_ascii=False, indent=1)
	g.push(local, work)
	out_dir = f'{work}\\ui_{tag}'
	rc, secs = desktop_ps(g, work + '\\uninstall_ui.ps1', '-Plan', f'{work}\\plan_{tag}.json', '-Out', out_dir + '\\result.json',
	                      timeout=timeout)
	g.pull(out_dir, dest)
	with open(os.path.join(dest, f'ui_{tag}', 'result.json'), encoding='utf-8-sig') as fh:
		res = json.load(fh)
	s.check(f'{tag}: the UI driver ran without an error', rc == 0 and not res.get('errors'), rc=rc,
	        errors=(res.get('errors') or [])[:2])
	for d in res.get('dialogs') or []:
		say(f'     dialog {d.get("n")} [{d.get("process")}] {d.get("title")!r}: {(d.get("text") or "")[:160]!r} '
		    f'-> {d.get("pressed")} ({d.get("rule")}{", " + d["action_result"] if d.get("action_result") else ""})')
	return res


def run_of(res, tag):
	return next((x for x in res.get('steps') or [] if x.get('op') == 'run' and x.get('tag') == tag), {})


def probe_of(res, tag):
	return next((x for x in res.get('steps') or [] if x.get('op') == 'probe' and x.get('tag') == tag), {})


def dialog(run, rule):
	return next((d for d in run.get('dialogs') or [] if d.get('rule') == rule), None)


# --------------------------------------------------------------------------------------------------------- audit

def load_files(folder):
	out = {}
	with open(os.path.join(folder, 'files.tsv'), encoding='utf-8-sig') as fh:
		for line in fh:
			parts = line.rstrip('\r\n').split('\t')
			if len(parts) == 5:
				out[parts[1]] = (parts[0], int(parts[2] or 0), int(parts[3] or 0), parts[4])
	return out


def load_lines(folder, name):
	p = os.path.join(folder, name)
	if not os.path.exists(p):
		return []
	with open(p, encoding='utf-8-sig') as fh:
		return [x.rstrip('\r\n') for x in fh if x.strip()]


def _hex_text(data):
	"""A .reg hex value's bytes as text (UTF-16 strings), for the token search."""
	m = re.match(r'hex(?:\([0-9a-f]+\))?:(.*)', data, re.I)
	if not m:
		return data
	try:
		b = bytes(int(x, 16) for x in m.group(1).replace('\\', '').split(',') if x.strip())
		return b.decode('utf-16-le', errors='ignore') + ' ' + b.decode('latin-1')
	except ValueError:
		return data


def load_reg(path):
	"""{key: {value line}} of a reg export (continuation lines joined)."""
	keys, key, pending = {}, None, ''
	with open(path, encoding='utf-16') as fh:
		for raw in fh:
			part = raw.rstrip('\r\n')
			line = pending + (part.strip() if pending else part)
			if line.endswith('\\') and not line.startswith('['):
				pending = line[:-1]               # a value continued on the next line
				continue
			pending = ''
			if line.startswith('[') and line.endswith(']'):
				key = line[1:-1]
				keys.setdefault(key, set())
			elif key and line.strip():
				keys[key].add(line.strip())
	return keys


def reg_text(key, line):
	"""What a leftover search looks at: the key, the value's name (ROT13 under UserAssist) and its data as text."""
	m = re.match(r'("(?:[^"\\]|\\.)*"|@)=(.*)', line)
	name, data = (m.group(1), m.group(2)) if m else (line, '')
	if 'userassist' in key.lower():
		name = codecs.decode(name, 'rot13')
	return f'{key}\\{name}={_hex_text(data)}'


def audit(before_dir, after_dir, allow):
	"""The AFTER snapshot against BEFORE: what is new, what went, sorted into ours / Windows' records / other."""
	fb, fa = load_files(before_dir), load_files(after_dir)
	added = sorted(set(fa) - set(fb))
	removed = sorted(set(fb) - set(fa))
	allowed = [p for p in added if any(p.lower().startswith(a.lower()) for a in allow)]
	added = [p for p in added if p not in allowed]
	ours = [p for p in added if OURS.search(p) and not WINDOWS_RECORDS.search(p)]
	ours_records = [p for p in added if OURS.search(p) and WINDOWS_RECORDS.search(p)]
	ours_removed = [p for p in removed if OURS.search(p) and not WINDOWS_RECORDS.search(p)]
	other = [p for p in added if not OURS.search(p)]
	by_top = {}
	for p in other:
		parts = p.split('\\')
		k = '\\'.join(parts[:6])
		by_top[k] = by_top.get(k, 0) + 1

	rb, ra = load_reg(os.path.join(before_dir, 'hkcu.reg')), load_reg(os.path.join(after_dir, 'hkcu.reg'))
	new_keys = sorted(set(ra) - set(rb))
	new_vals = [(k, v) for k in ra for v in ra[k] - rb.get(k, set())]
	reg_ours = sorted({k for k in new_keys if OURS.search(k) and not WINDOWS_RECORDS.search(k)} |
	                  {reg_text(k, v) for k, v in new_vals if OURS.search(reg_text(k, v)) and not WINDOWS_RECORDS.search(k)})
	reg_records = sorted({reg_text(k, v) for k, v in new_vals if OURS.search(reg_text(k, v)) and WINDOWS_RECORDS.search(k)} |
	                     {k for k in new_keys if OURS.search(k) and WINDOWS_RECORDS.search(k)})
	hb, ha = load_reg(os.path.join(before_dir, 'hklm.reg')), load_reg(os.path.join(after_dir, 'hklm.reg'))
	hklm_new = sorted(k for k in set(ha) - set(hb) if OURS.search(k))
	hklm_new_other = sorted(k for k in set(ha) - set(hb) if not OURS.search(k))
	eb, ea = set(load_lines(before_dir, 'errors.tsv')), set(load_lines(after_dir, 'errors.tsv'))
	pend = [x for x in load_lines(after_dir, 'pending.txt') if OURS.search(x)]
	tasks_all = sorted(set(load_lines(after_dir, 'tasks.txt')) - set(load_lines(before_dir, 'tasks.txt')))
	tasks_new = [t for t in tasks_all if OURS.search(t)]                 # Windows and OneDrive add their own meanwhile
	return {'files_before': len(fb), 'files_after': len(fa), 'added': len(added) + len(allowed), 'removed': len(removed),
	        'allowed': allowed, 'ours_left': ours, 'ours_windows_records': ours_records, 'ours_removed': ours_removed,
	        'other_added_by_folder': dict(sorted(by_top.items(), key=lambda x: -x[1])[:40]), 'other_added_count': len(other),
	        'hkcu_new_keys': len(new_keys), 'hkcu_new_values': len(new_vals), 'hkcu_ours_left': reg_ours,
	        'hkcu_windows_records': reg_records, 'hklm_uninstall_new_keys': hklm_new, 'hklm_uninstall_new_other': hklm_new_other,
	        'tasks_new_other': [t for t in tasks_all if not OURS.search(t)],
	        'errors_before': len(eb), 'errors_after': len(ea), 'errors_new': sorted(ea - eb)[:40],
	        'pending_ours': pend, 'tasks_new': tasks_new}


def snapshot(g, s, dest, work, tag, roots):
	rc, secs = desktop_ps(g, work + '\\snapshot.ps1', '-Out', f'{work}\\snap_{tag}', '-Roots', '|'.join(roots), timeout=3600)
	g.pull(f'{work}\\snap_{tag}', dest)
	n = len(load_lines(os.path.join(dest, f'snap_{tag}'), 'files.tsv'))
	s.check(f'snapshot {tag}: profile, {", ".join(roots)}, HKCU taken', rc == 0 and n > 1000 and
	        os.path.getsize(os.path.join(dest, f'snap_{tag}', 'hkcu.reg')) > 100_000, rc=rc, entries=n, seconds=secs)
	return os.path.join(dest, f'snap_{tag}')


# ---------------------------------------------------------------------------------------------------------- main

def main(argv):
	ap = argparse.ArgumentParser(prog='vmlab-uninstall-test', description=__doc__.split('\n\n')[0])
	ap.add_argument('profile')
	ap.add_argument('--setup', help='this FFTCalculator-Setup-*.exe (on this PC) instead of the newest build')
	ap.add_argument('--keep', action='store_true', help='leave the VM running afterwards')
	ap.add_argument('--no-fft', action='store_true',
	                help='no FFT day (CDAWeb unreachable): the database gets stand-in CDF files, and D checks only that '
	                     'the kept database is registered again (its download/output proof needs the FFT day)')
	ap.add_argument('--lab')
	args = ap.parse_args(argv)
	lab, p = vmlab.find_lab(args.lab), vmlab.profile(args.profile)
	if p['os'] != 'windows':
		raise Fail('FFTCalculator\'s Setup is Windows-only.')
	make = vmlab._installer_make()
	baseline = os.path.join(make.DATA_HOME, REFERENCE)
	setup_host = args.setup or make.newest_setup()
	if not setup_host or not os.path.isfile(setup_host):
		raise Fail(f'No Setup at {setup_host!r}: build one (make installer) or give --setup.')
	stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
	dest = os.path.join(lab.runs, f'{p["name"]}-uninstall-{stamp}')
	os.makedirs(dest)
	s = Steps()
	t_all = time.monotonic()
	g = work = None
	report = {'profile': p['name'], 'vm': vmlab.vm_name(p), 'setup': os.path.basename(setup_host), 'started': stamp,
	          'no_fft': args.no_fft, 'steps': s.steps}
	probes = dryrun.baseline_probes(baseline, [DAY])
	logs = []
	try:
		# ---------------------------------------------------------------------------------------------- 0. clean
		say(f'0. Resetting {vmlab.vm_name(p)}; isolation; canaries; the BEFORE snapshot...')
		g = vmlab.reset(lab, p)
		before = state(g)
		profile = before['profile']
		s.check('0: nothing installed', before.get('entry') is None and not before.get('hkcu_fftcalculator'),
		        user=before.get('user'), profile=profile)
		iso = report['isolation'] = isolation(g)
		s.check('0: isolated (no shared folder, no network drive, this PC\'s localhost unreachable)',
		        iso.get('shared_folders') == 0 and not iso.get('network_drives') and iso.get('host_loopback_445') is False,
		        shared=iso.get('shared_folders_raw'), drives=iso.get('network_drives'))
		work = vmlab.GUEST_IO + r'\uninstall'
		downloads = profile + r'\Downloads'
		g.push(setup_host, downloads)
		setup = downloads + '\\' + os.path.basename(setup_host)
		for f in ('uninstall_ui.ps1', 'snapshot.ps1', 'fft_dryrun.py'):
			g.push(os.path.join(HERE, 'guest', 'windows', f), work)
		got = guest_json(g, f'$r = @{{ sha = (Get-FileHash -LiteralPath {_ps_quote(setup)} -Algorithm SHA256).Hash }}')
		s.check('0: only the Setup goes in (sha256 equal); the test\'s own scripts in C:\\vmlab-io',
		        got['sha'].lower() == vmlab._sha256(setup_host).lower(), setup=setup)
		canary0 = report['canaries_before'] = canaries(g, profile, make=True)
		s.check('0: canaries made (next to the install, next to the database, Documents)', all(canary0.values()),
		        canaries=list(canary0))
		roots = ['Q:\\', 'R:\\']
		snap_before = snapshot(g, s, dest, work, 'before', roots)
		app = profile + r'\AppData\Local\Programs\THEMIS-FFT-CALCULATOR'
		data = app + r'\data'
		unins = app + r'\unins000.exe'

		# ----------------------------------------------------------------------------------- A. install, fill it
		say('A. Installing (silent, Setup\'s default folder); the FFT day fills the database...')
		rc, secs = run_desktop(g, [setup, *SILENT, f'/LOG={work}\\A_install.log'], timeout=1800)
		logs.append('A_install.log')
		st = state(g)
		s.check('A: Setup exit 0, in the default folder', rc == 0 and (st.get('entry') or {}).get('location') == app,
		        rc=rc, seconds=secs, app=(st.get('entry') or {}).get('location'))
		if rc != 0:
			raise Fail('Setup did not install; stopping.')
		if args.no_fft:
			say('   (--no-fft: stand-in CDF files in the database instead of the FFT day)')
			dl_a = 0
			day_dir = data + r'\pydata\mms1\scm\brst\l2\scb\2017\03\15'
			guest_json(g, f"""
$d = {_ps_quote(day_dir)}
[IO.Directory]::CreateDirectory($d) | Out-Null
$rng = New-Object Random 7
foreach ($t in '130007', '131547', '133007') {{ $b = New-Object byte[] 4194304; $rng.NextBytes($b)
  [IO.File]::WriteAllBytes("$d\\mms1_scm_brst_l2_scb_20170315$($t)_v2.2.0.cdf", $b) }}
$r = @{{ ok = $true }}
""")
		else:
			rc, secs = run_desktop(g, [app + r'\program\python\python.exe', '-I', '-X', 'utf8', work + r'\fft_dryrun.py', app,
			                           work + r'\fft_A', '--probes=' + ','.join(map(str, probes)), DAY], timeout=6 * 3600)
			g.pull(work + r'\fft_A\report.json', os.path.join(dest, 'fft_A'))
			with open(os.path.join(dest, 'fft_A', 'report.json'), encoding='utf-8') as fh:
				fa = json.load(fh)
			dl_a = sum((d.get('downloaded_bytes') or 0) for d in (fa.get('days') or {}).values())
			ev_a = sum((d.get('events') or 0) for d in (fa.get('days') or {}).values())
			s.check('A: the FFT day downloaded CDFs into the database (the control for D) and found events',
			        rc == 0 and dl_a > 0 and ev_a > 0, rc=rc, megabytes=round(dl_a / 1e6, 1), events=ev_a, seconds=secs)
		db_a = report['db_after_A'] = census(g, data)
		s.check('A: the database holds the CDFs and this install\'s ID (file = registry)',
		        db_a.get('cdfs', 0) > 0 and db_a.get('id_file') and db_a.get('id_file') == db_a.get('id_reg'),
		        files=db_a.get('files'), cdfs=db_a.get('cdfs'), gb=round((db_a.get('bytes') or 0) / 1e9, 2))

		# ------------------------------------------------- B + C. app running: silent refuses; the wizard, keep it
		say('B. The app running: a silent uninstall must refuse. C. The wizard: Retry once the app is closed, keep the database...')
		res = ui(g, s, dest, work, 'BC', [
			{'op': 'start_app', 'app': app},
			{'op': 'probe', 'tag': 'B_before', 'app': app},
			{'op': 'run', 'tag': 'B_silent', 'file': unins, 'args': [*SILENT, f'/LOG={work}\\B_uninstall.log'],
			 'rules': [], 'app': app, 'timeout_s': 600},
			{'op': 'probe', 'tag': 'B_after', 'app': app},
			{'op': 'run', 'tag': 'C_wizard', 'file': unins, 'args': [f'/LOG={work}\\C_uninstall.log'],
			 'rules': [RULE['confirm'], RULE['running'], RULE['keep'], RULE['done']], 'app': app, 'timeout_s': 900},
			{'op': 'probe', 'tag': 'C_after', 'app': app},
		])
		logs += ['B_uninstall.log', 'C_uninstall.log']
		start = next((x for x in res.get('steps') or [] if x.get('op') == 'start_app'), {})
		pb, pa = probe_of(res, 'B_before'), probe_of(res, 'B_after')
		s.check('B: the app is running (its window up, from the install)', bool(start.get('window')) and bool(pb.get('app_processes')),
		        window=start.get('window'), processes=pb.get('app_processes'))
		rb = run_of(res, 'B_silent')
		b_log = read_text(g, f'{work}\\B_uninstall.log')
		s.check('B: the silent uninstall refused: the one lock, another FFTCalculator program running',
		        'Refused: Another FFTCalculator program is running' in b_log, exit_code=rb.get('exit_code'),
		        log=[x for x in b_log.splitlines() if 'Refused' in x][:2])
		s.check('B: after the refusal the install is whole (entry, program\\, unins000.exe, settings, shortcuts, key)',
		        all(pa.get(k) for k in ('entry', 'program', 'unins', 'settings', 'start_menu_lnk', 'desktop_lnk', 'hkcu_fftcalculator')),
		        after=pa)
		s.check('B: no dialog in the silent run, nothing left running of the uninstaller',
		        not rb.get('dialogs') and not rb.get('uninstaller_left'), dialogs=rb.get('dialogs'), left=rb.get('uninstaller_left'))
		rc_ = run_of(res, 'C_wizard')
		for rid, what in (('confirm', 'asked to confirm; Yes'), ('running', 'said the app is running; the app closed, Retry'),
		                  ('db_no', 'asked "Also delete the database?"; No'), ('done', 'said "successfully removed"; OK')):
			d = dialog(rc_, rid)
			ok = bool(d) and d.get('press_ok')
			if rid == 'running':                 # closed as a user closes it (its X: WM_CLOSE), not ended by force
				ok = ok and (d.get('action_result') or '').startswith('closed')
			s.check(f'C: the wizard {what}', ok, text=(d or {}).get('text'),
			        action=(d or {}).get('action_result'), shot=(d or {}).get('shot'))
		s.check('C: no unexpected dialog, none missing', rc_.get('unexpected') == 0 and not rc_.get('missing_required')
		        and not rc_.get('timed_out'), unexpected=rc_.get('unexpected'), missing=rc_.get('missing_required'))
		gone = state(g, app)
		s.check('C: entry, program\\, unins000.exe, settings, shortcuts and HKCU\\Software\\FFTCalculator gone',
		        gone.get('entry') is None and not gone.get('program_exists') and not gone.get('unins') and
		        not gone.get('settings_exists') and not gone.get('start_menu_lnk') and not gone.get('desktop_lnk') and
		        not gone.get('hkcu_fftcalculator'), top=gone.get('top'))
		s.check('C: no process left from the install folder', not gone.get('processes'), left=gone.get('processes'))
		db_c = report['db_after_C'] = census(g, data)
		s.check('C: the database kept whole: same files, bytes and ID', db_c.get('exists') and
		        (db_c.get('cdfs'), db_c.get('cdf_bytes'), db_c.get('id_file')) == (db_a.get('cdfs'), db_a.get('cdf_bytes'), db_a.get('id_file')),
		        before={k: db_a.get(k) for k in ('cdfs', 'cdf_bytes', 'id_file')},
		        after={k: db_c.get(k) for k in ('cdfs', 'cdf_bytes', 'id_file')})

		# --------------------------------------------------------------------------- D. install again, reuse it
		say('D. Installing again: the kept database must be used...')
		rc, secs = run_desktop(g, [setup, *SILENT, f'/LOG={work}\\D_install.log'], timeout=1800)
		logs.append('D_install.log')
		st = state(g)
		cfg = st.get('settings') or {}
		db_d = census(g, data)
		s.check('D: Setup exit 0; settings data_root is the kept folder', rc == 0 and cfg.get('data_root') == data.replace('\\', '/'),
		        rc=rc, seconds=secs, data_root=cfg.get('data_root'))
		s.check('D: the registry\'s install ID is the kept database\'s', bool(db_d.get('id_reg')) and db_d.get('id_reg') == db_d.get('id_file'),
		        id_reg=db_d.get('id_reg'), id_file=db_d.get('id_file'), id_before=db_a.get('id_file'))
		# Setup gives a kept database that holds only the app's own items a new ID (WriteInstallId), so the ID
		# changes by design; the data must not.
		s.check('D: the kept database\'s data unchanged by the reinstall (same CDFs and bytes)',
		        (db_d.get('cdfs'), db_d.get('cdf_bytes')) == (db_a.get('cdfs'), db_a.get('cdf_bytes')),
		        after={k: db_d.get(k) for k in ('cdfs', 'cdf_bytes', 'id_file')}, id_before=db_a.get('id_file'))
		if args.no_fft:
			say('   (--no-fft: D\'s FFT day, the 0-byte download and the output comparison, not run)')
		else:
			rc, secs = run_desktop(g, [app + r'\program\python\python.exe', '-I', '-X', 'utf8', work + r'\fft_dryrun.py', app,
			                           work + r'\fft_D', '--probes=' + ','.join(map(str, probes)), DAY], timeout=6 * 3600)
			g.pull(work + r'\fft_D', dest)
			with open(os.path.join(dest, 'fft_D', 'report.json'), encoding='utf-8') as fh:
				fd = json.load(fh)
			dl_d = sum((d.get('downloaded_bytes') or 0) for d in (fd.get('days') or {}).values())
			s.check('D: the FFT day downloaded 0 bytes (A downloaded the same day): the kept CDFs were used',
			        rc == 0 and dl_d == 0 and dl_a > 0, rc=rc, downloaded=dl_d, control_A=dl_a, seconds=secs)
			c = report['compare_D'] = compare(baseline, os.path.join(dest, 'fft_D', 'run'), [DAY])
			s.check(f'D: the output byte-identical to {REFERENCE}', c['all_equal'], equal=f'{c["equal"]} of {c["baseline_files"]}',
			        differ=c['differ'], only_run=c['only_run'], only_baseline=c['only_baseline'])

		# ------------------------------------------------------------------ E. the wizard, delete it, a file held
		held = census(g, data).get('first_cdf')
		say(f'E. The wizard, delete the database, with {held} held open by another program...')
		res = ui(g, s, dest, work, 'E', [
			{'op': 'run', 'tag': 'E_wizard', 'file': unins, 'args': [f'/LOG={work}\\E_uninstall.log'], 'hold': held,
			 'rules': [RULE['confirm'], RULE['delete'], RULE['held'], RULE['done']], 'app': app, 'timeout_s': 900},
		])
		logs.append('E_uninstall.log')
		re_ = run_of(res, 'E_wizard')
		s.check('E: the held file was held by a separate process before the wizard started',
		        bool((re_.get('holder') or {}).get('ready')), holder=re_.get('holder'))
		for rid, what in (('confirm', 'asked to confirm; Yes'), ('db_yes', 'asked "Also delete the database?"; Yes'),
		                  ('held', 'said the database cannot be deleted now, naming the holder; released, Retry'),
		                  ('done', 'said "successfully removed"; OK')):
			d = dialog(re_, rid)
			ok = bool(d) and d.get('press_ok')
			if rid == 'held':
				ok = ok and 'powershell' in (d.get('text') or '').lower() and 'holder ended' in (d.get('action_result') or '')
			s.check(f'E: the wizard {what}', ok, text=(d or {}).get('text'), action=(d or {}).get('action_result'),
			        shot=(d or {}).get('shot'))
		s.check('E: no unexpected dialog, none missing', re_.get('unexpected') == 0 and not re_.get('missing_required')
		        and not re_.get('timed_out'), unexpected=re_.get('unexpected'), missing=re_.get('missing_required'))
		gone = guest_json(g, f'$r = @{{ app = (Test-Path -LiteralPath {_ps_quote(app)}); held = [IO.File]::Exists({_ps_quote(held)});'
		                     f' entry = (Test-Path -LiteralPath {_ps_quote(APP_KEY)}); key = (Test-Path "HKCU:\\Software\\FFTCalculator") }}')
		s.check('E: the held file and the whole THEMIS-FFT-CALCULATOR folder are gone; entry and key too',
		        not any(gone.values()), left=gone)
		pend = [x for x in pending(g) if OURS.search(x)]
		s.check('E: no delete-on-reboot queued for anything of FFTCalculator\'s', not pend, pending=pend[:5])

		# ---------------------------------------------- F. a database on Q:, odd files and a link; /DELETEDATABASE
		say(f'F. Installing with the database in {DB_Q}; odd files and a junction; silent /DELETEDATABASE...')
		rc, secs = run_desktop(g, [setup, *SILENT, f'/DATAROOT={DB_Q}', f'/LOG={work}\\F_install.log'], timeout=1800)
		logs.append('F_install.log')
		st = state(g)
		db_f = census(g, DB_Q)
		s.check(f'F: Setup exit 0; the database in {DB_Q}, holding this install\'s ID',
		        rc == 0 and (st.get('settings') or {}).get('data_root') == DB_Q.replace('\\', '/') and
		        bool(db_f.get('id_file')) and db_f.get('id_file') == db_f.get('id_reg'),
		        rc=rc, data_root=(st.get('settings') or {}).get('data_root'), id=db_f.get('id_file'), app_data=st.get('data_exists'))
		deep = DB_Q + r'\pydata\deep' + ''.join(f'\\level_{i:02d}_abcdefghijklmnopqrstuvwxyz' for i in range(9))
		seed = guest_json(g, f"""
$db = {_ps_quote(DB_Q)}; $out = {_ps_quote(OUTSIDE)}; $deep = {_ps_quote(deep)}
[IO.Directory]::CreateDirectory("$db\\pydata") | Out-Null
Set-Content -LiteralPath "$db\\corrupted.txt" -Value 'a file the app lists bad CDFs in' -Encoding UTF8
[IO.File]::SetAttributes("$db\\corrupted.txt", 'ReadOnly')
[IO.Directory]::CreateDirectory('\\\\?\\' + $deep) | Out-Null
[IO.File]::WriteAllText('\\\\?\\' + $deep + '\\deep_file.cdf', 'deep')
[IO.File]::WriteAllText("$db\\pydata\\\u6570\u636e_\u0444\u0430\u0439\u043b.cdf", 'cjk')
[IO.File]::WriteAllText("$db\\pydata\\hidden.bin", 'hidden'); [IO.File]::SetAttributes("$db\\pydata\\hidden.bin", 'Hidden')
[IO.Directory]::CreateDirectory($out) | Out-Null
[IO.File]::WriteAllText("$out\\sentinel.txt", 'outside the database: must survive')
New-Item -ItemType Junction -Path "$db\\link_out" -Target $out | Out-Null
$r = @{{ readonly = (([IO.File]::GetAttributes("$db\\corrupted.txt") -band 1) -eq 1); deep_len = ($deep + '\\deep_file.cdf').Length;
        deep = [IO.File]::Exists('\\\\?\\' + $deep + '\\deep_file.cdf'); cjk = [IO.File]::Exists("$db\\pydata\\\u6570\u636e_\u0444\u0430\u0439\u043b.cdf");
        hidden = [IO.File]::Exists("$db\\pydata\\hidden.bin");
        junction = (((Get-Item -LiteralPath "$db\\link_out" -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0);
        through_link = [IO.File]::Exists("$db\\link_out\\sentinel.txt");
        sentinel = (Get-FileHash -LiteralPath "$out\\sentinel.txt" -Algorithm SHA256).Hash }}
""")
		s.check('F: the database holds a read-only file, a path past 260 characters, a CJK name, a hidden file and a '
		        'junction to a folder outside it', seed.get('readonly') and seed.get('deep') and seed.get('deep_len', 0) > 260
		        and seed.get('cjk') and seed.get('hidden') and seed.get('junction') and seed.get('through_link'), seed=seed)
		rc, secs = silent_uninstall(g, unins, f'{work}\\F_uninstall.log', extra=['/DELETEDATABASE'])
		logs.append('F_uninstall.log')
		after_f = guest_json(g, f"""
$r = @{{ db = (Test-Path -LiteralPath {_ps_quote(DB_Q)}); app = (Test-Path -LiteralPath {_ps_quote(app)});
        entry = (Test-Path -LiteralPath {_ps_quote(APP_KEY)}); key = (Test-Path 'HKCU:\\Software\\FFTCalculator');
        outside = (Test-Path -LiteralPath {_ps_quote(OUTSIDE + chr(92) + 'sentinel.txt')}) }}
if ($r.outside) {{ $r.sentinel = (Get-FileHash -LiteralPath {_ps_quote(OUTSIDE + chr(92) + 'sentinel.txt')} -Algorithm SHA256).Hash }}
""")
		f_log = read_text(g, f'{work}\\F_uninstall.log')
		s.check(f'F: silent /DELETEDATABASE exit 0; {DB_Q} gone, every odd file with it', rc == 0 and not after_f.get('db'),
		        rc=rc, seconds=secs, left=after_f, log=[x for x in f_log.splitlines() if 'database' in x.lower()][:4])
		s.check('F: the junction\'s target outside the database survives, its file unchanged',
		        after_f.get('outside') and after_f.get('sentinel') == seed.get('sentinel'), after=after_f.get('sentinel'))
		s.check('F: the install folder, entry and key gone', not after_f.get('app') and not after_f.get('entry')
		        and not after_f.get('key'), left=after_f)

		# --------------------------------------------------------------------------------------- G. the audit
		say('G. Waiting for Inno\'s temp copy to be cleaned up; the AFTER snapshot; the audit...')
		t = time.monotonic()
		while True:
			tmp = guest_json(g, "$r = @{ left = @(Get-ChildItem -LiteralPath $env:TEMP -Force -ErrorAction SilentlyContinue | "
			                    "Where-Object { $_.Name -like 'is-*.tmp' -or $_.Name -like '_iu*' } | ForEach-Object { $_.Name }) }")
			if not tmp.get('left') or time.monotonic() - t > 360:
				break
			time.sleep(15)
		s.check('G: %TEMP% holds no is-*.tmp / _iu* folder of Setup or the uninstaller', not tmp.get('left'),
		        left=tmp.get('left'), waited_s=round(time.monotonic() - t))
		snap_after = snapshot(g, s, dest, work, 'after', roots)
		a = report['audit'] = audit(snap_before, snap_after, allow=[OUTSIDE])
		with open(os.path.join(dest, 'audit.json'), 'w', encoding='utf-8') as fh:
			json.dump(a, fh, indent=1, ensure_ascii=False)
		s.check('G: no file or folder of FFTCalculator\'s, Python\'s, Qt\'s, matplotlib\'s or Inno\'s left (profile, Q:, R:)',
		        not a['ours_left'], left=a['ours_left'][:20], added=a['added'], files_before=a['files_before'])
		s.check('G: no HKCU key or value of FFTCalculator\'s, Python\'s or Qt\'s left (Windows\' run records apart)',
		        not a['hkcu_ours_left'], left=a['hkcu_ours_left'][:20], windows_records=a['hkcu_windows_records'][:12])
		s.check('G: no HKLM uninstall key, scheduled task or delete-on-reboot entry of FFTCalculator\'s, Python\'s or Inno\'s',
		        not a['hklm_uninstall_new_keys'] and not a['tasks_new'] and not a['pending_ours'],
		        hklm=a['hklm_uninstall_new_keys'], tasks=a['tasks_new'], pending=a['pending_ours'],
		        windows_meanwhile={'hklm': a['hklm_uninstall_new_other'], 'tasks': a['tasks_new_other']})
		s.check('G: the audit read everything it read before (no new unreadable folder)', not a['errors_new'],
		        errors_new=a['errors_new'][:10], errors_before=a['errors_before'])
		s.check('G: nothing of the user\'s that existed before was removed (by name)', not a['ours_removed'],
		        removed=a['ours_removed'][:10])
		canary1 = report['canaries_after'] = canaries(g, profile)
		s.check('G: every canary user file unchanged', canary1 == canary0, before=canary0, after=canary1)
	except Fail as e:
		s.check('the test ran to the end', False, error=str(e)[-1500:])
	except Exception:  # noqa: BLE001 -- a crash is a failed step, recorded
		import traceback
		s.check('the test ran to the end', False, error=traceback.format_exc()[-2000:])
	finally:
		if g is not None and work:
			for f in logs:
				try:
					g.pull(work + '\\' + f, os.path.join(dest, 'logs'))
				except Exception as e:  # noqa: BLE001 -- a log that is not there is reported, not fatal
					say(f'  (no {f}: {str(e)[:200]})')
		report['seconds'] = round(time.monotonic() - t_all, 1)
		report['all_passed'] = bool(s.steps) and all(x['ok'] for x in s.steps)
		with open(os.path.join(dest, 'report.json'), 'w', encoding='utf-8') as fh:
			json.dump(report, fh, indent=1, ensure_ascii=False, default=str)
		if not args.keep and vmlab.running(vmlab.vm_name(p)):
			vmlab.power_off(vmlab.vm_name(p), gracefully=True)
	n_ok = sum(x['ok'] for x in s.steps)
	say(f'Uninstall test: {n_ok} of {len(s.steps)} checks passed in {report["seconds"] / 60:.1f} min; report {dest}\\report.json')
	return 0 if report['all_passed'] else 1


if __name__ == '__main__':
	if os.name != 'nt':
		sys.exit('vmlab-uninstall-test runs under a Windows Python (vm/vmlab-uninstall-test from WSL).')
	try:
		sys.exit(main(sys.argv[1:]))
	except Fail as e:
		print(f'vmlab-uninstall-test: {e}', file=sys.stderr)
		sys.exit(2)
