"""INSTALLER ONLY: tests FFTCalculator-Setup-<version>.exe in a vmlab Windows VM, and nothing else.

  installer/setup_only_tests/run                      every case (about 45 minutes)
  installer/setup_only_tests/run --cases quick        the Setup file, every refusal, one default install (about 15)
  installer/setup_only_tests/run --cases refuse,wizard
  installer/setup_only_tests/run --setup <exe>        another Setup than the newest build

Not here, on purpose: the uninstaller, the app's behaviour, the archive, the make targets (README.md says where those
are). guest_cases.ps1 holds the cases; this file only brings the VM up clean (snapshot 'base'), copies in the Setup and
that script, runs it on the test user's desktop and writes <lab>/runs/setup-only-<time>/report.md.

Never runs Setup on this PC. One VM at a time: it stops if another is running, or if memory is short.
Runs under the Windows venv's Python (the `run` script beside it, from WSL). Standard library only.
"""
import argparse
import ctypes
import datetime
import hashlib
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, 'vm'))
import vmlab  # noqa: E402

ALL = ['file', 'refuse', 'fresh', 'time', 'held', 'reinstall', 'unicode', 'killed', 'upgrade', 'legacy', 'wizard']
QUICK = ['file', 'refuse', 'fresh']
OLDER = '2026.12.28'                 # the version `upgrade` starts from
FOLDER = 'setup-only'                # C:\vmlab-io\setup-only in the VM
NEED_GB = 10                         # free commit wanted before a 6 GB VM starts
# Every package the installed app needs, and the app's own entry modules (imported, not run).
IMPORTS = ['numpy', 'scipy.signal', 'pandas', 'matplotlib.backends.backend_qtagg', 'PyQt5.QtWidgets', 'cdflib', 'requests',
           'sqlite3', 'ssl', 'event_window', 'output_explorer', 'post_verify']


def sha(path):
	h = hashlib.sha256()
	with open(path, 'rb') as fh:
		for b in iter(lambda: fh.read(1 << 20), b''):
			h.update(b)
	return h.hexdigest()


def free_commit_gb():
	class M(ctypes.Structure):
		_fields_ = [('n', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [(k, ctypes.c_ulonglong) for k in 'abcdefg']
	m = M()
	m.n = ctypes.sizeof(m)
	ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
	return m.d / 2**30                # ullAvailPageFile


def preflight(name):
	others = [ln for ln in vmlab.vbm('list', 'runningvms').splitlines() if ln.strip()]
	if others:
		raise vmlab.Fail(f'a VM is already running ({", ".join(others)}): one at a time')
	if free_commit_gb() < NEED_GB:
		raise vmlab.Fail(f'only {free_commit_gb():.1f} GB of memory (commit) free; the VM needs {NEED_GB}')
	vmlab._require_vm(name)


def older_setup(rep):
	"""The Setup `upgrade` starts from: FFTCalculator-Setup-<OLDER>.exe beside the newest build."""
	older = os.path.join(os.path.dirname(rep['setup']['path']), f'FFTCalculator-Setup-{OLDER}.exe')
	if not os.path.exists(older):
		raise vmlab.Fail(f'upgrade starts from {older}, which is not there. Set OLDER to the version of an older '
		                 'FFTCalculator Setup in that folder, or leave upgrade out')
	return older


def prepare(lab, setup, cases):
	"""The folder that goes into the VM: the Setups, the script, and what the build says Setup should install. The
	older Setup goes in only when `upgrade` runs, since no other case uses it."""
	build = os.path.join(vmlab.settings_paths()[1], 'installer_build')
	with open(os.path.join(build, 'build_report.json'), encoding='utf-8') as fh:
		rep = json.load(fh)
	setup = os.path.abspath(setup or rep['setup']['path'])
	digest = sha(setup)
	if digest != rep['setup']['sha256']:
		raise vmlab.Fail(f'{setup} is not the Setup built from {build}\\stage, so its files cannot be checked against it')
	older = older_setup(rep) if 'upgrade' in cases else None
	out = os.path.join(lab.cache, FOLDER)
	shutil.rmtree(out, ignore_errors=True)
	os.makedirs(out)
	shutil.copyfile(setup, os.path.join(out, 'setup.exe'))
	if older:
		shutil.copyfile(older, os.path.join(out, 'older.exe'))
	with open(os.path.join(HERE, 'guest_cases.ps1'), encoding='utf-8-sig') as fh:
		script = fh.read()
	with open(os.path.join(out, 'guest_cases.ps1'), 'w', encoding='utf-8-sig', newline='\r\n') as fh:   # PowerShell 5 needs the BOM
		fh.write(script)
	prog = os.path.join(build, 'stage', 'program')
	rows = []
	for d, _dirs, files in os.walk(prog):
		for f in files:
			p = os.path.join(d, f)
			rows.append(f'{os.path.relpath(p, prog)}\t{os.path.getsize(p)}\t{sha(p)}\t{int(os.stat(p).st_mtime)}')
	with open(os.path.join(out, 'manifest.tsv'), 'w', encoding='utf-8', newline='\n') as fh:
		fh.write('\n'.join(rows))
	v = rep['version']
	facts = {'version': v, 'version_rx': '^' + r'\.'.join(f'0*{int(x)}' for x in v.split('.')), 'sha256': digest,
	         'longest': rep['longest_path']['need'], 'older_version': OLDER, 'imports': IMPORTS}
	with open(os.path.join(out, 'facts.json'), 'w', encoding='utf-8') as fh:
		json.dump(facts, fh)
	return out, facts, len(rows)


def keep_hang(run, p, what, err):
	"""The guest hung while `what` ran (vmlab.GuestHung): its screen, stall signs and VBox.log into <run>/hang-<what>/,
	the VM switched off, and the report's note returned. The caller reruns `what` once, from a clean reset."""
	name = vmlab.vm_name(p)
	dest = vmlab.keep_hang_evidence(name, os.path.join(run, f'hang-{what}'))
	vmlab.power_off(name, gracefully=False)
	vmlab.say(f'{err} Rerunning {what} once from a clean reset. The evidence: {dest}')
	return (f'{what} was rerun once: the guest hung in the first attempt ({err}). Its screen, stall signs and VBox.log '
	        f'are in hang-{what}/.')


def report(run, facts, cases, rerun=None):
	"""report.md from results.jsonl; the number of failed checks (None: the run did not reach its end). `rerun`: the
	note keep_hang returned, when the run was rerun."""
	rows, times, start, ended = [], [], {}, False
	path = os.path.join(run, 'results.jsonl')
	for ln in (open(path, encoding='utf-8') if os.path.exists(path) else ()):
		r = json.loads(ln)
		if 'check' in r:
			rows.append(r)
		elif 'timing' in r:
			times.append(r)
		elif 'start' in r:
			start = r
		ended |= 'end' in r
	bad = [r for r in rows if not r['ok']]
	out = [f'# Installer-only tests: FFTCalculator-Setup-{facts["version"]}.exe', '',
	       f'{len(rows) - len(bad)} of {len(rows)} checks passed; {len(bad)} failed.' + ('' if ended else ' **The run stopped before its end.**'),
	       '', f'{start.get("os")}, time zone {start.get("zone")}, user {start.get("user")}, started {start.get("start")}. SHA-256 {facts["sha256"]}.', '']
	if rerun:
		out += [f'**Rerun:** {rerun}', '']
	if bad:
		out += ['## Failed', ''] + [f'- **{r["case"]}**: {r["check"].strip()}. {r["detail"]}' for r in bad] + ['']
	for c in cases:
		mine = [r for r in rows if r['case'] == c]
		t = ', '.join(f'{x["timing"]} {x["seconds"]} s' for x in times if x['case'] == c)
		out += [f'## {c}', '', t, ''] + [f'- {"pass" if r["ok"] else "**FAIL**"}: {r["check"].strip()}' for r in mine] + ['']
	with open(os.path.join(run, 'report.md'), 'w', encoding='utf-8') as fh:
		fh.write('\n'.join(out))
	return len(bad) if ended else None


def run_cases(lab, p, folder, cases, run):
	"""The VM reset to 'base', the folder copied in, the cases run on its desktop, their results copied out to `run`."""
	guest_dir = vmlab.GUEST_IO + '\\' + FOLDER
	g = vmlab.reset(lab, p)
	g.push(folder, vmlab.GUEST_IO)
	vmlab.say('Copied in. Running on the VM\'s desktop (each case prints when it ends).')
	try:
		rc = g.run([vmlab.PS_EXE, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', guest_dir + '\\guest_cases.ps1',
		            '-Cases', ','.join(cases)], desktop=True)
		vmlab.say(f'The guest script ended: {rc}')
	finally:
		for f in ('results.jsonl', 'logs', 'shots'):
			try:
				g.pull(guest_dir + '\\' + f, run)
			except vmlab.Fail as e:
				vmlab.say(f'  not copied out: {f}: {e}')


def main(argv=None):
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument('--cases', default='all', help='all, quick, or names: ' + ','.join(ALL))
	ap.add_argument('--setup')
	ap.add_argument('--profile', default='win11')
	ap.add_argument('--lab')
	a = ap.parse_args(argv)
	cases = {'all': ALL, 'quick': QUICK}.get(a.cases) or a.cases.split(',')
	if set(cases) - set(ALL):
		ap.error(f'no such case: {", ".join(sorted(set(cases) - set(ALL)))}; there are: {", ".join(ALL)}')
	lab, p = vmlab.find_lab(a.lab), vmlab.profile(a.profile)
	preflight(p)
	run = os.path.join(lab.runs, 'setup-only-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
	os.makedirs(run)
	vmlab.say(f'Installer-only tests: {", ".join(cases)}. Results: {run}')
	folder, facts, n = prepare(lab, a.setup, cases)
	vmlab.say(f'Setup {facts["version"]}, {n} files expected. Bringing the VM up clean...')
	rerun = None
	try:
		for attempt in (1, 2):
			try:
				run_cases(lab, p, folder, cases, run)
				break
			except vmlab.GuestHung as e:
				if attempt == 2:
					vmlab.keep_hang_evidence(vmlab.vm_name(p), os.path.join(run, 'hang-run-again'))
					raise
				rerun = keep_hang(run, p, 'run', e)
	finally:
		vmlab.power_off(vmlab.vm_name(p), gracefully=False)
		shutil.rmtree(folder, ignore_errors=True)
	bad = report(run, facts, cases, rerun)
	vmlab.say(f'{"The run stopped before its end" if bad is None else f"{bad} failed"}. {os.path.join(run, "report.md")}')
	return 0 if bad == 0 else 1


if __name__ == '__main__':
	try:
		sys.exit(main())
	except vmlab.Fail as e:
		print(f'STOPPED: {e}', file=sys.stderr)
		sys.exit(2)
