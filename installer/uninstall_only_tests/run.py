"""UNINSTALLER ONLY: tests the unins000.exe that FFTCalculator's Setup installs, in a vmlab Windows VM, and nothing else.

  installer/uninstall_only_tests/run                      every case (about 40 minutes)
  installer/uninstall_only_tests/run --cases quick        a default uninstall, every refusal, every reason to keep the database (about 12)
  installer/uninstall_only_tests/run --cases kept,wizard
  installer/uninstall_only_tests/run --setup <exe>        the uninstaller of another Setup than the newest build

Not here, on purpose: what Setup does (that is installer/setup_only_tests), the app's behaviour, the archive, the make
targets. A case Setup could not install for is reported as "could not set up", never as an uninstaller failure.
guest_cases.ps1 holds the cases; this file brings the VM up clean (snapshot 'base'), copies in the Setup and that script,
runs it on the test user's desktop, one process per case, and copies each case's results out as soon as it ends, to
<lab>/runs/uninstall-only-<time>/ (report.md is rewritten after every case).

Never uninstalls or installs anything on this PC. One VM at a time: it stops if another is running, or if memory is short.
Runs under the Windows venv's Python (the `run` script beside it, from WSL). Standard library only.
"""
import argparse
import datetime
import importlib.util
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, 'vm'))
import vmlab  # noqa: E402

# The installer suite's host side has the VM check, the hash and the older Setup's path already; nothing else of it
# is used.
sys.dont_write_bytecode = True       # leave no __pycache__ in that suite's folder
_spec = importlib.util.spec_from_file_location('setup_only_run', os.path.join(os.path.dirname(HERE), 'setup_only_tests', 'run.py'))
setup_only = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(setup_only)

ALL = ['default', 'lock', 'refuse', 'kept', 'database', 'elsewhere', 'mine', 'left', 'damaged', 'killed', 'upgrade', 'wizard']
QUICK = ['default', 'refuse', 'kept']
FOLDER = 'uninstall-only'            # C:\vmlab-io\uninstall-only in the VM
CASE_LIMIT = 3600                    # seconds; a case takes minutes, so one that takes this long is stuck


def prepare(lab, setup, cases):
	"""The folder that goes into the VM: the Setups, the script, and what it needs to know about them. The older Setup
	goes in only when `upgrade` runs, since no other case uses it."""
	build = os.path.join(vmlab.settings_paths()[1], 'installer_build')
	with open(os.path.join(build, 'build_report.json'), encoding='utf-8') as fh:
		rep = json.load(fh)
	setup = os.path.abspath(setup or rep['setup']['path'])
	digest = setup_only.sha(setup)
	newest = digest == rep['setup']['sha256']
	older = setup_only.older_setup(rep) if 'upgrade' in cases else None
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
	# How many files an install must have before its uninstall means anything (known only for the newest build).
	files = sum(len(f) for _d, _s, f in os.walk(os.path.join(build, 'stage', 'program'))) if newest else 1
	facts = {'setup': os.path.basename(setup), 'sha256': digest, 'files': files, 'longest': rep['longest_path']['need'],
	         'older_version': setup_only.OLDER}
	with open(os.path.join(out, 'facts.json'), 'w', encoding='utf-8') as fh:
		json.dump(facts, fh)
	return out, facts


def report(run, facts, cases, reruns=()):
	"""report.md from every case's results.jsonl so far: (failed checks, cases not set up or not finished). `reruns`:
	the notes setup_only.keep_hang returned, one per case rerun after a guest hang."""
	parts, bad, undone, total, start = [], [], [], 0, {}
	for c in cases:
		path = os.path.join(run, c, 'results.jsonl')
		rows = []
		if os.path.exists(path):
			with open(path, encoding='utf-8') as fh:
				rows = [json.loads(ln) for ln in fh if ln.strip()]
		start = start or next((r for r in rows if 'start' in r), {})
		checks = [r for r in rows if 'check' in r]
		total += len(checks)
		bad += [r for r in checks if not r['ok']]
		why = next((r['notrun'] for r in rows if 'notrun' in r), None)
		if why:
			undone.append((c, 'could not set up: ' + why))
		elif not any('end' in r for r in rows):
			undone.append((c, 'did not finish' if rows else 'did not run'))
		times = ', '.join(f'{r["timing"]} {r["seconds"]} s' for r in rows if 'timing' in r)
		parts += [f'## {c}', '', times, ''] + [f'- {"pass" if r["ok"] else "**FAIL**"}: {r["check"].strip()}' for r in checks]
		parts += [f'- note: {r["note"]}' for r in rows if 'note' in r] + ['']
	out = [f'# Uninstaller-only tests: the uninstaller of {facts["setup"]}', '', f'{total - len(bad)} of {total} checks passed; {len(bad)} failed.', '',
	       f'{start.get("os")}, user {start.get("user")}, started {start.get("start")}. Setup\'s SHA-256: {facts["sha256"]}.', '']
	if bad:
		out += ['## Failed', ''] + [f'- **{r["case"]}**: {r["check"].strip()}. {r["detail"]}' for r in bad] + ['']
	if undone:
		out += ['## Not tested (says nothing about the uninstaller)', ''] + [f'- **{c}**: {w}' for c, w in undone] + ['']
	if reruns:
		out += ['## Rerun after a guest hang', ''] + [f'- {note}' for note in reruns] + ['']
	with open(os.path.join(run, 'report.md'), 'w', encoding='utf-8') as fh:
		fh.write('\n'.join(out + parts))
	return len(bad), len(undone)


def run_case(g, c, run, facts, cases, reruns):
	"""One case on the VM's desktop, its results copied out to <run>/<c> and the report rewritten."""
	guest_dir = vmlab.GUEST_IO + '\\' + FOLDER
	try:
		g.run([vmlab.PS_EXE, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', guest_dir + '\\guest_cases.ps1', '-Case', c],
		      desktop=True, timeout=CASE_LIMIT)
	finally:
		try:
			g.pull(f'{guest_dir}\\out\\{c}', run)
		except vmlab.Fail as e:
			vmlab.say(f'  {c}: results not copied out: {e}')
		report(run, facts, cases, reruns)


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
	setup_only.preflight(p)
	run = os.path.join(lab.runs, 'uninstall-only-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
	os.makedirs(run)
	vmlab.say(f'Uninstaller-only tests: {", ".join(cases)}. Results: {run}')
	folder, facts = prepare(lab, a.setup, cases)
	vmlab.say(f'The uninstaller of {facts["setup"]}. Bringing the VM up clean...')
	reruns = []
	try:
		g = vmlab.reset(lab, p)
		g.push(folder, vmlab.GUEST_IO)
		vmlab.say('Copied in. Running on the VM\'s desktop.')
		for c in cases:
			for attempt in (1, 2):           # a case the guest hangs in is rerun once, on a VM reset clean
				try:
					run_case(g, c, run, facts, cases, reruns)
					break
				except vmlab.GuestHung as e:
					if attempt == 2:
						vmlab.keep_hang_evidence(vmlab.vm_name(p), os.path.join(run, f'hang-{c}-again'))
						raise
					reruns.append(setup_only.keep_hang(run, p, c, e))
					g = vmlab.reset(lab, p)
					g.push(folder, vmlab.GUEST_IO)
	finally:
		vmlab.power_off(vmlab.vm_name(p), gracefully=False)
		shutil.rmtree(folder, ignore_errors=True)
	bad, undone = report(run, facts, cases, reruns)
	vmlab.say(f'{bad} failed, {undone} not tested. {os.path.join(run, "report.md")}')
	return 1 if bad else 3 if undone else 0


if __name__ == '__main__':
	try:
		sys.exit(main())
	except vmlab.Fail as e:
		print(f'STOPPED: {e}', file=sys.stderr)
		sys.exit(2)
