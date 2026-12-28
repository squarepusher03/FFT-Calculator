"""The uninstaller's untested paths (2026-12-07): what make check-all's scenarios do not reach, each measured on disk, in the
registry and among the running processes. Silent only: nothing appears on the desktop.

  python uninstall_gaps.py [--only NAME[,NAME...]] [--setup PATH]

Scenarios:
  junctions    junctions in cache\\, tmp\\, program\\app\\ and the database (one of them batches\\ itself), pointing at
               folders outside: an uninstall with /DELETEDATABASE must leave what they point at untouched
  junctionroot cache\\, tmp\\ and pydata\\ each itself a junction to a folder outside (build 19d's rd /s /q):
               what they point at must stay untouched; then the database folder itself a junction: its contents go,
               the link goes, the folder it pointed at stays empty, nothing beside it touched
  readonly     read-only files in tmp\\, cache\\, program\\ and the database
  locked       a file held open (no delete sharing) in tmp\\ and an installed file in program\\app\\, by a process that
               lives outside the install: refused, the program named; then the way back
  running      the app running (offscreen) during a silent uninstall: the one lock refuses it
  concurrent   two silent uninstallers started together: one takes the lock, the other refuses
  temp         the uninstaller's temp copy and its hidden cleanup (cmd ... rd /s /q) under a TEMP named with cmd's
               special characters, and under one with a percent sign; nothing else in that TEMP may go
  dataroot     /DELETEDATABASE when the registry's DataRoot is missing, names a folder that is gone, or disagrees with the
               settings file (data_root edited, cdf_dir set by hand); user items named like the app's; extra registry
               values
  subst        the database on a substituted drive that is gone by the time of the uninstall; the drive's root as
               the database folder: refused (a whole drive)
  nested       the program inside the database folder (a plain name and one with cmd's specials) or the database folder
               being the program's own: refused; registered so by an older Setup: taken on an upgrade, kept by the
               uninstaller; a user file in data\\
  appdata      every kind of item the app makes in its database (archive with -wal/-shm, verifier staging, FFT scratch,
               sidecars, manifests, batches), some past 260 characters: kept whole without /DELETEDATABASE, all gone with it
  letter       a drive root as the database folder: refused; registered so by an older Setup: kept, even holding this
               install's ID; a database on a letter later another drive's (with its own THEMIS-FFT-CALCULATOR folder,
               and a copy of the first drive)
  archive      /DELETEDATABASE while a program other than FFTCalculator has the archive open: refused, the program named
  longapp      paths past 260 characters in cache\\ and tmp\\
  plainlock    only a user's file held open (tmp\\held.txt): refused, the program named; released, all goes
  datafolder   build 2026.12.10's database folder: used exactly as chosen, whatever its name; a new or empty folder or
               an FFTCalculator database taken, a folder of other files (THEMIS-FFT-CALCULATOR too) or one inside program\\,
               tmp\\, cache\\ refused; /DELETEDATABASE deletes it whole when it holds this install's ID; a registered
               folder of other files taken again on an upgrade (recorded)
  archivelock  a program using the database (the installed preproc_archive._connect) holds the one lock until it
               exits: the uninstall refuses and changes nothing, still after its connection closed; ended, all goes
  idcheck      build 19e's install ID (database folder and registry): missing, foreign or unrecorded keeps the database;
               kept through Setup again, new after an uninstall that kept the database; spaces around it still count
  cwdheld      a program's working folder in tmp\\ or in the database: refused, the folder named
  race         a file opened just after the in-use check passed: in tmp\\ "Not removed:" and "Why:", in the database
               (with /DELETEDATABASE) the database kept whole
  oddnames     CON, nul.txt, aux.cdf, a trailing dot or space, a WSL colon in tmp\\, cache\\ and the database
  applink      the program folder moved and a junction left in its place, uninstalled through it silently and as
               Settings > Apps runs it, on a desktop of its own: how far Inno's uninstaller gets under RedirectionGuard

Build 2026.12.10 (Graham, 2026-12-10): the database folder is used exactly as chosen (no THEMIS-FFT-CALCULATOR added,
no name rule in the uninstaller); Setup refuses a whole drive, a folder holding the program's folder, and an existing
folder of other files that is not an FFTCalculator database (setup_refuses); /DELETEDATABASE deletes the whole database
folder when it holds this install's ID (since 19e); any file held open, by any program, makes the uninstall refuse with
nothing changed (locked, plainlock, archive, cwdheld); after every scenario nothing may be left under the in-use
check's temporary name.

Runs as one test_lock.Session (the install-test lock every test runner shares): start() takes the lock and uninstalls
whatever holds the slot (a test copy, or the real install, never with /DELETEDATABASE); finish() records the steps in
<build>/test_state/ledger.json (suite 'gaps'), puts the real install back from the newest Setup without test failures,
and releases the lock. Report: <build>/tests/ug_<time>/report.json.
"""
import argparse
import ctypes
import datetime
import fnmatch
import glob
import json
import os
import shutil
import stat
import string
import subprocess
import sys
import threading
import time
import traceback
import winreg
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import make  # noqa: E402
from checks import lifecycle as L  # noqa: E402
from checks import matrix as M  # noqa: E402
from checks import test_lock  # noqa: E402
import _winapi  # noqa: E402

QUIET = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART']
KEY = r'Software\FFTCalculator'


# --------------------------------------------------------------------------------------------------- helpers

def lx(p):
	"""A path Windows takes past 260 characters."""
	p = os.path.abspath(p)
	return p if p.startswith('\\\\?\\') else '\\\\?\\' + p


def walk(root):
	"""{relative path: size} of every file under root, long paths included; folders as 'dir/'."""
	out = {}
	if not os.path.isdir(lx(root)):
		return out
	for d, ds, fs in os.walk(lx(root)):
		inner = [n for n in ds if os.path.isjunction(os.path.join(d, n)) or os.path.islink(os.path.join(d, n))]
		for n in inner:
			out[os.path.relpath(os.path.join(d, n), lx(root)) + os.sep + '(link)'] = 0
		ds[:] = [n for n in ds if n not in inner]
		for n in fs:
			p = os.path.join(d, n)
			out[os.path.relpath(p, lx(root))] = os.path.getsize(p)
		for n in ds:
			out[os.path.relpath(os.path.join(d, n), lx(root)) + os.sep] = 0
	return out


def plant(root, files):
	"""Write files (relative path -> text) under root."""
	for rel, text in files.items():
		p = lx(os.path.join(root, rel))
		os.makedirs(os.path.dirname(p), exist_ok=True)
		with open(p, 'w', encoding='utf-8') as fh:
			fh.write(text)


def outside_tree(root, tag):
	plant(root, {f'{tag} 1.txt': 'must survive', os.path.join('sub', f'{tag} 2.txt'): 'must survive too'})
	return walk(root)


def install(m, ctx, out, app, data=None, *extra, env=None, cwd=None):
	log = os.path.join(out, f'install_{len(glob.glob(os.path.join(glob.escape(out), "install_*.log"))):02d}.log')
	args = [f'/DIR={app}'] + ([f'/DATAROOT={data}'] if data else []) + list(extra)
	rc = M.run_setup(ctx['new'], *args, log=log, env=env, cwd=cwd)
	ok = rc == 0 and os.path.isfile(L.prog(app, 'FFTCalculator.pyw')) and make.installed() is not None
	m.step(f'install into {os.path.relpath(app, m.out)} rc 0', ok, rc=rc, said=M.refusal_reason(log)[:200])
	return ok


def uninstall_log_problems(log):
	if not log or not os.path.exists(log):
		return ['(no log)']
	with open(log, encoding='utf-8-sig', errors='replace') as fh:
		lines = fh.read().splitlines()
	words = ('error', 'failed', 'exception', 'cannot', 'could not', 'access is denied', 'not be removed',
	         'message box', 'in use', 'removed all? no')
	# A deleted file's own name (errors.py, _exceptions.py) is not a problem, and "Will retry later" is Inno's normal
	# first try at a folder that still holds files it deletes next.
	return [ln for ln in lines if any(w in ln.lower() for w in words) and 'Deleting file:' not in ln and
	        'Deleting directory:' not in ln and 'Will retry later' not in ln][:30]


def uninstall(m, extra=(), env=None, timeout=600):
	"""The registered uninstaller, silently; waits for its copy. Returns facts."""
	info = make.installed()
	if not info:
		return {'ran': False}
	log = M.uninstall_log(m)
	temp = (env or os.environ).get('TEMP', '')
	before = set(glob.glob(os.path.join(glob.escape(temp), 'is-*-uninstall.tmp')))
	t = time.monotonic()
	p = subprocess.Popen([info['uninstall'], *QUIET, f'/LOG={log}', *extra], env=env)
	try:
		rc = p.wait(timeout)
	except subprocess.TimeoutExpired:
		rc = 'timeout'
	kids = make.children_of(p.pid)
	finished = make.wait_pids([int(k.split()[0]) for k in kids], timeout) if kids else None
	if rc == 'timeout' or finished is False:
		for pid in [p.pid] + [int(k.split()[0]) for k in kids]:
			subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)], capture_output=True)
	t1 = time.monotonic()
	while time.monotonic() - t1 < 10 and (make.installed() is not None or os.path.exists(info['uninstall'])):
		time.sleep(0.5)
	app = info['location']
	facts = M.gone_facts(app)
	facts.update(rc=rc, finished=finished, seconds=round(time.monotonic() - t, 1), log=log,
	             log_problems=uninstall_log_problems(log), unins_exe_left=os.path.exists(info['uninstall']))
	t2 = time.monotonic()
	while time.monotonic() - t2 < 20 and set(glob.glob(os.path.join(glob.escape(temp), 'is-*-uninstall.tmp'))) - before:
		time.sleep(0.5)
	facts['copy_left'] = sorted(set(glob.glob(os.path.join(glob.escape(temp), 'is-*-uninstall.tmp'))) - before)
	facts['left_files'] = sorted(walk(app))[:40] if os.path.isdir(app) else []
	return facts


def clean_ok(f):
	return bool(f.get('rc') == 0 and f.get('folder_gone') and f.get('entry_gone') and f.get('hkcu_gone')
	            and f.get('shortcuts_gone') and f.get('no_process') and not f.get('copy_left'))


def kill_under(folder):
	for line in L.processes_under(folder):
		subprocess.run(['taskkill', '/F', '/T', '/PID', line.split()[0]], capture_output=True)


def named(out, *parts):
	"""A new database folder under one named THEMIS-FFT-CALCULATOR. Since build 2026.12.10 any folder is used exactly as
	chosen; the name stays so the layouts are those of the earlier runs."""
	return os.path.join(out, L.FOLDER, *parts)


def setup_refuses(m, ctx, label, out, app, data, phrase, watch=(), absent=()):
	"""Setup given this database folder: refused (rc not 0) with phrase (or one of a tuple of them) in the box it shows,
	nothing installed, no program folder made, each folder in watch as it was, nothing at the paths in absent. An install
	that should not have happened is cleared."""
	phrases = (phrase,) if isinstance(phrase, str) else tuple(phrase)
	before = {w: walk(w) for w in watch}
	log = os.path.join(out, f'refused_{len(glob.glob(os.path.join(glob.escape(out), "refused_*.log"))):02d}.log')
	rc = M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=log)
	said = M.refusal_reason(log)
	changed = [w for w in watch if walk(w) != before[w]] + [a for a in absent if os.path.lexists(a)]
	ok = (rc not in (0, None) and make.installed() is None and not os.path.exists(app)
	      and any(p.lower() in said.lower() for p in phrases) and not changed)
	shown = '" or "'.join(phrases)
	m.step(f'{label}: Setup refuses ("{shown}"), installs nothing and changes nothing', ok, rc=rc, said=said[:300],
	       changed=changed, registry=M.data_root_value())
	if make.installed() is not None:
		M.ensure_clean(m, out)
	return ok


def log_text(path):
	if not path or not os.path.exists(path):
		return ''
	with open(path, encoding='utf-8-sig', errors='replace') as fh:
		return fh.read()


def same_path(a, b):
	"""a and b name one folder (case, slashes and a trailing backslash aside)."""
	def norm(p):
		return os.path.normcase(os.path.normpath(p.replace('/', '\\')))
	return bool(a) and bool(b) and norm(a) == norm(b)


def write_text(p, text):
	with open(p, 'w', encoding='utf-8', newline='') as fh:
		fh.write(text)


def wait_gone(path, seconds=30):
	"""The hidden helpers that remove what the uninstaller cannot itself (its own copy; the emptied folders up to a
	database folder that held the program) run after it ends: give them time."""
	t = time.monotonic()
	while os.path.exists(lx(path)) and time.monotonic() - t < seconds:
		time.sleep(0.5)
	return not os.path.exists(lx(path))


def renamed_left(root):
	"""Items the in-use check (build 19e: rename each item, put it straight back) left under its temporary name."""
	return [k for k in walk(root) if '.fftcalculator-check-' in k][:10]


def installed_lock(app):
	"""The installed copy's instance_lock module (standard library only), loaded into this process for its NAME."""
	import importlib.util
	spec = importlib.util.spec_from_file_location('installed_instance_lock', L.prog(app, 'app', 'instance_lock.py'))
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


def mutex_exists(name):
	k32 = ctypes.WinDLL('kernel32', use_last_error=True)
	k32.OpenMutexW.restype = wintypes.HANDLE
	k32.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
	h = k32.OpenMutexW(0x00100000, False, name)          # SYNCHRONIZE
	if h:
		k32.CloseHandle(wintypes.HANDLE(h))
	return bool(h)


def refused_ok(m, label, f, app, prog_before, data, data_before, reason, holder_pid=None):
	"""Steps for an uninstall that had to refuse: nothing changed, it says why (reason: part of the "Refused:" line, any
	case; holder_pid: the process the line must name), the box went to the log, and it ends like any other."""
	text = log_text(f.get('log'))
	prog_after = L.snapshot(L.prog(app))
	diff = {'missing': sorted(set(prog_before) - set(prog_after))[:10], 'added': sorted(set(prog_after) - set(prog_before))[:10],
	        'changed': sorted(k for k in set(prog_before) & set(prog_after) if prog_before[k] != prog_after[k])[:10]}
	m.step(f'{label}: the uninstall refuses: still registered, the program whole', not f.get('entry_gone')
	       and not f.get('hkcu_gone') and prog_after == prog_before, program_diff=diff,
	       **{k: f.get(k) for k in ('rc', 'entry_gone', 'hkcu_gone', 'folder_gone')})
	m.step(f'{label}: the database untouched', walk(data) == data_before, after=sorted(walk(data))[:10])
	refused = [ln.split('Refused: ', 1)[1] for ln in text.splitlines() if 'Refused: ' in ln]
	m.step(f'{label}: the log says why ("Refused: ...{reason}...")', any(reason.lower() in r.lower() for r in refused),
	       refused=refused[:3])
	if holder_pid is not None:
		m.step(f'{label}: the reason names the program that holds it (process {holder_pid})',
		       any(f'(process {holder_pid}' in r for r in refused), refused=refused[:3])
	m.step(f'{label}: the box saying so was raised (suppressed by /SUPPRESSMSGBOXES, so in the log)',
	       'suppressed message box' in text.lower())
	m.step(f'{label}: rc non-zero, so a script sees the refusal', f.get('rc') not in (0, None, 'timeout'), rc=f.get('rc'))
	m.step(f'{label}: the uninstaller\'s TEMP copy cleaned up all the same', not f.get('copy_left'), copy_left=f.get('copy_left'))


def set_reg(name, value=None, delete=False):
	with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as k:
		if delete:
			try:
				winreg.DeleteValue(k, name)
			except OSError:
				pass
		else:
			winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)


# --------------------------------------------------------------------------------------------------- scenarios

def g_junctions(m, ctx):
	"""Junctions inside what the uninstaller deletes, pointing at folders outside, and one in the database pointing at
	the folder above it (a loop): never followed; since build 19e /DELETEDATABASE takes the whole database folder."""
	out = os.path.join(m.out, 'j')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	links = {'cache': os.path.join(app, 'cache', 'jc'), 'tmp': os.path.join(app, 'tmp', 'jt'),
	         'program': L.prog(app, 'app', 'jp'), 'pydata': os.path.join(data, 'pydata', 'jd'),
	         'batches': os.path.join(data, 'batches'), 'database': os.path.join(data, 'jroot')}
	targets, before, made = {}, {}, {}
	for name, link in links.items():
		targets[name] = os.path.join(out, 'outside', name)
		before[name] = outside_tree(targets[name], name)
		os.makedirs(os.path.dirname(link), exist_ok=True)
		try:
			_winapi.CreateJunction(targets[name], link)
			made[name] = os.path.isdir(link) and os.listdir(link) == os.listdir(targets[name])
		except OSError as e:
			made[name] = repr(e)
	# The loop: followed, it would reach everything beside the database folder (and the database itself, again).
	above = os.path.dirname(data)
	plant(above, {'beside the database.txt': 'must survive', os.path.join('beside', 'x.txt'): 'must survive'})
	loop = os.path.join(data, 'pydata', 'loop')
	try:
		_winapi.CreateJunction(above, loop)
		made['loop'] = os.path.isdir(os.path.join(loop, 'beside'))
	except OSError as e:
		made['loop'] = repr(e)
	m.step('seven junctions made (cache, tmp, program\\app, pydata, batches itself, the database folder, the loop)',
	       all(v is True for v in made.values()), made=made)
	# A file symbolic link too, where Windows allows it (Developer Mode or the privilege); recorded either way.
	sym_target = os.path.join(out, 'outside', 'symfile.txt')
	plant(os.path.dirname(sym_target), {'symfile.txt': 'must survive'})
	sym = os.path.join(app, 'cache', 'symfile.txt')
	try:
		os.symlink(sym_target, sym)
		has_sym = True
	except OSError as e:
		has_sym = False
		m.note(f'file symbolic link not made ({e.winerror}): no privilege; the junctions stand for it')
	f = uninstall(m, ['/DELETEDATABASE'])
	for n in targets:
		after = walk(targets[n])
		m.step(f'Anti: the junction in {n} not followed: what it points at is untouched', made[n] is True and after == before[n],
		       before=sorted(before[n]), after=sorted(after))
	beside = [os.path.join(above, 'beside the database.txt'), os.path.join(above, 'beside', 'x.txt')]
	m.step('Anti: the loop (a junction in the database to the folder above it) not followed: what lies beside the '
	       'database untouched', made['loop'] is True and all(os.path.isfile(p) for p in beside),
	       above=sorted(walk(above))[:10])
	if has_sym:
		m.step('Anti: the file symbolic link in cache\\ not followed: its target untouched',
		       os.path.isfile(sym_target) and open(sym_target).read() == 'must survive')
	m.step('uninstall /DELETEDATABASE with junctions: everything of the install gone', clean_ok(f), **f)
	m.step('the junctions themselves gone, and the database folder with them',
	       not any(os.path.lexists(x) for x in list(links.values()) + [loop]) and not os.path.exists(data),
	       left=[n for n, x in links.items() if os.path.lexists(x)], data_left=sorted(walk(data)) if os.path.isdir(data) else None)


def g_junction_root(m, ctx):
	"""cache\\, tmp\\ and the database's pydata\\ each itself a junction to a folder outside (a user moving them to
	another drive). Build 19d's RemoveLongTree (RemoveLongPathLeftovers since 2026-12-28) runs rd /s /q on
	\\\\?\\<app>\\cache and tmp after Inno's own [UninstallDelete]: what they point at must stay untouched."""
	out = os.path.join(m.out, 'jr')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	links = {'cache': os.path.join(app, 'cache'), 'tmp': os.path.join(app, 'tmp'), 'pydata': os.path.join(data, 'pydata')}
	targets, before, made = {}, {}, {}
	for name, link in links.items():
		targets[name] = os.path.join(out, 'outside', name)
		before[name] = outside_tree(targets[name], name)
		try:
			if os.path.isdir(link):
				shutil.rmtree(link)
			os.makedirs(os.path.dirname(link), exist_ok=True)
			_winapi.CreateJunction(targets[name], link)
			made[name] = os.path.isjunction(link) and os.listdir(link) == os.listdir(targets[name])
		except OSError as e:
			made[name] = repr(e)
	m.step('three folders made junctions themselves (cache, tmp, pydata)', all(v is True for v in made.values()), made=made)
	f = uninstall(m, ['/DELETEDATABASE'])
	for n in targets:
		after = walk(targets[n])
		m.step(f'Anti: {n}\\ itself a junction: what it points at is untouched', made[n] is True and after == before[n],
		       before=sorted(before[n]), after=sorted(after))
	m.step('uninstall /DELETEDATABASE: everything of the install gone', clean_ok(f), **f)
	m.step('the junctions themselves gone, and the database folder', not any(os.path.lexists(l) for l in links.values())
	       and not os.path.exists(data), left=[n for n, l in links.items() if os.path.lexists(l)])
	log = log_text(f.get('log'))
	m.note('RemoveLongPathLeftovers in the log', lines=[ln.strip() for ln in log.splitlines() if 'rd, long paths' in ln
	                                                    or 'Not removed (not a program' in ln][:6])
	M.ensure_clean(m, out)
	# The database folder itself a junction (the database kept on another drive through a link). Intended in 19e
	# (fftcalculator-96, 2026-12-09): its contents are the database and go; the link goes; the folder it pointed at stays,
	# empty; links inside are removed, never followed; nothing beside that folder is touched. But Inno 6.7's Setup and
	# uninstaller turn on Windows' RedirectionGuard by default ("blocks traversal of NTFS junctions and symbolic links
	# created by unprivileged users", Inno's whatsnew), and the .iss leaves RedirectionGuard alone, so a junction made
	# without elevation is not gone through (2026-12-09 probe: DirExists yes, SaveStringToFile no; with
	# /NOREDIRECTIONGUARD yes). First what Setup says when given one; then one made after the install (the user moving
	# the database to another drive), uninstalled with /DELETEDATABASE.
	where = os.path.join(out, 'other drive')
	target, link = os.path.join(where, 'the database'), named(out, 'db link')
	os.makedirs(target)
	plant(where, {'beside the target.txt': 'must survive'})
	os.makedirs(os.path.dirname(link), exist_ok=True)
	_winapi.CreateJunction(target, link)
	log = os.path.join(out, 'junction_db.log')
	rc = M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={link}', log=log)
	guard = [ln[24:].strip() for ln in log_text(log).splitlines() if 'RedirectionGuard' in ln][:2]
	said = M.refusal_reason(log)
	m.step('a junction made without elevation chosen as the database folder: Setup refuses and names the link '
	       '(RedirectionGuard), not "cannot be created or written to"', rc not in (0, None) and make.installed() is None
	       and 'link' in said.lower() and 'cannot be created or written to' not in said, rc=rc, said=said[:300],
	       guard=guard)
	M.ensure_clean(m, out)
	if os.path.lexists(link):
		os.rmdir(link)                                     # the junction only; the folder it points at stays
	# The way a user gets there: the database installed in a plain folder, later moved to another drive and a junction
	# left in its place.
	if not install(m, ctx, out, app, link):
		return
	reg = M.data_root_value()
	plant(link, {os.path.join('pydata', 'x.cdf'): 'cdf', 'corrupted.txt': '', 'my notes.txt': "the user's"})
	for name in os.listdir(link):
		shutil.move(os.path.join(link, name), os.path.join(target, name))
	os.rmdir(link)
	_winapi.CreateJunction(target, link)
	inner_target = os.path.join(out, 'outside', 'linked from inside')
	inner_before = outside_tree(inner_target, 'inner')
	_winapi.CreateJunction(inner_target, os.path.join(link, 'pydata', 'jin'))
	m.step("the database moved to another folder and a junction left in its place, still holding this install's ID",
	       same_path(reg, link) and os.path.isjunction(link) and L.id_in(link) == L.install_id(), registry=reg,
	       moved=sorted(walk(target))[:10])
	target_before = walk(target)
	f = uninstall(m, ['/DELETEDATABASE'])
	kept = [ln[24:].strip() for ln in log_text(f.get('log')).splitlines() if 'The database is kept' in ln][:2]
	m.step('database folder a junction, /DELETEDATABASE: the program side removed, the database kept whole behind the '
	       'link, and the log names the link', clean_ok(f) and walk(target) == target_before
	       and any('link' in k.lower() for k in kept), gone=sorted(set(target_before) - set(walk(target)))[:10],
	       link_left=os.path.lexists(link), kept=kept, **{k: f.get(k) for k in ('rc', 'left_files', 'log_problems')})
	if os.path.lexists(link):
		os.rmdir(link)                                     # the junction only
	m.step('Anti: database folder a junction: the file beside the folder it pointed at, and what a link inside pointed at, '
	       'untouched', os.path.isfile(os.path.join(where, 'beside the target.txt')) and walk(inner_target) == inner_before,
	       inner_after=sorted(walk(inner_target)))
	# The program folder reached through a junction made without elevation (a user's own shortcut folder, mklink /J):
	# what Setup does under RedirectionGuard, and that a refusal leaves nothing behind.
	M.ensure_clean(m, out)
	real = os.path.join(out, 'real programs')
	os.makedirs(real)
	jprog = os.path.join(out, 'programs link')
	_winapi.CreateJunction(real, jprog)
	log = os.path.join(out, 'junction_app.log')
	rc = M.run_setup(ctx['new'], f'/DIR={os.path.join(jprog, L.FOLDER)}', f'/DATAROOT={named(out, "d4")}', log=log)
	said = M.refusal_reason(log)
	m.step('program folder under a junction made without elevation: Setup refuses before installing, names the link, '
	       'and leaves nothing', rc not in (0, None) and make.installed() is None and not walk(real)
	       and 'link' in said.lower(), rc=rc, said=said[:300], left=sorted(walk(real))[:10],
	       problems=M.log_problems(log)[0][:6])


def g_readonly(m, ctx):
	"""Read-only files (as a user's copy tool or an archive extractor leaves them), hidden+system ones, a read-only
	folder and a read-only database folder: everything the uninstall clears goes, the database folder too with
	/DELETEDATABASE."""
	out = os.path.join(m.out, 'r')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	files = [os.path.join(app, 'tmp', 'ro.txt'), os.path.join(app, 'cache', 'ro', 'ro.txt'), L.prog(app, 'app', 'ro_user.txt'),
	         os.path.join(data, 'pydata', 'ro.cdf'), os.path.join(data, '.serialized', 'ro.pkl'),
	         os.path.join(data, 'corrupted.txt'), os.path.join(data, 'my notes.txt')]
	for p in files:
		os.makedirs(os.path.dirname(p), exist_ok=True)
		write_text(p, 'read-only')
		os.chmod(p, stat.S_IREAD)
	hidden = [os.path.join(app, 'tmp', 'hs.txt'), os.path.join(data, 'pydata', 'hs.cdf')]
	for p in hidden:
		write_text(p, 'hidden, system')
		subprocess.run(['attrib', '+H', '+S', p], capture_output=True)
	# An installed file made read-only, a read-only folder attribute, and the database folder itself read-only.
	inst = L.prog(app, 'app', 'event_ui.py')
	os.chmod(inst, stat.S_IREAD)
	for d in (os.path.join(app, 'cache', 'ro'), data):
		subprocess.run(['attrib', '+R', d], capture_output=True)
	f = uninstall(m, ['/DELETEDATABASE'])
	left = [p for p in files + hidden + [inst] if os.path.exists(p)]
	app_left = [os.path.relpath(p, out) for p in left if p.startswith(app + os.sep)]
	data_left = [os.path.relpath(p, out) for p in left if p.startswith(data + os.sep)]
	m.step('read-only and hidden+system files in tmp\\, cache\\, program\\ (one installed) all removed',
	       clean_ok(f) and not app_left, left=app_left, **f)
	m.step('read-only and hidden+system files in the database, and the read-only database folder, removed by '
	       '/DELETEDATABASE', not data_left and not os.path.exists(data), left=data_left,
	       data_left=sorted(walk(data)) if os.path.isdir(data) else None)
	for p in left:
		subprocess.run(['attrib', '-R', '-H', '-S', p], capture_output=True)


HOLDER = (
	'import os, sys, time\n'
	'stop = sys.argv[1]\n'
	'open(stop + ".pid", "w").write(str(os.getpid()))\n'
	'held = [open(p, "rb") for p in sys.argv[2:]]\n'
	'open(stop + ".ready", "w").close()\n'
	'while not os.path.exists(stop):\n'
	'    time.sleep(0.2)\n')


def hold(m, out, paths):
	"""A process outside the install that holds `paths` open without delete sharing (Python's open does that)."""
	stop = os.path.join(out, f'stop_{len(glob.glob(os.path.join(glob.escape(out), "stop_*")))}')
	p = subprocess.Popen([sys.executable, '-I', '-c', HOLDER, stop, *paths])
	t = time.monotonic()
	while not os.path.exists(stop + '.ready') and time.monotonic() - t < 30 and p.poll() is None:
		time.sleep(0.2)
	return p, stop


def own_pid(stop, fallback=None):
	"""A holder's own process id, which it writes to <stop>.pid: the venv's python.exe is a launcher that runs the base
	interpreter as its child, so Popen's pid is not the process that holds the file."""
	try:
		with open(stop + '.pid', encoding='utf-8') as fh:
			return int(fh.read().strip())
	except (OSError, ValueError):
		return fallback


def release(p, stop):
	open(stop, 'w').close()
	try:
		p.wait(15)
	except subprocess.TimeoutExpired:
		p.kill()


def g_locked(m, ctx):
	"""A file held open in tmp\\ (a viewer) and an installed file in program\\app\\ (an editor), by a process outside
	the install: since build 19e the uninstall refuses, names the program and changes nothing; released, the uninstaller
	run again removes everything."""
	out = os.path.join(m.out, 'l')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	user_file = os.path.join(app, 'tmp', 'held.txt')
	write_text(user_file, 'held')
	inst = L.prog(app, 'app', 'event_ui.py')
	data_before = walk(data)
	prog_before = L.snapshot(L.prog(app))
	f = {}
	p, stop = hold(m, out, [user_file, inst])
	try:
		m.step('holder process has both files open', os.path.exists(stop + '.ready') and p.poll() is None)
		f = uninstall(m, timeout=900)
		refused_ok(m, 'two files held open', f, app, prog_before, data, data_before, ' is open in ', holder_pid=own_pid(stop, p.pid))
		m.step('two files held open: tmp\\held.txt still there', os.path.isfile(user_file))
	finally:
		release(p, stop)
	if f.get('entry_gone') and not f.get('folder_gone'):
		m.finding('an uninstall that meets a file in use removes the uninstall entry and leaves files behind: an orphan '
		          'folder nothing will remove (Settings no longer lists FFTCalculator)', left=f.get('left_files'),
		          rc=f.get('rc'), log=f.get('log_problems'))
	time.sleep(1)
	if make.installed():
		g = uninstall(m)
		m.step('files released: the uninstaller run again removes everything', clean_ok(g), **g)


def g_running(m, ctx):
	"""The app running (offscreen, so nothing shows) while a silent uninstall runs: the one lock refuses it."""
	out = os.path.join(m.out, 'u')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	_running_case(m, ctx, out, app, data, 'app running')
	M.ensure_clean(m, out)


def _running_case(m, ctx, out, app, data, label):
	home = os.path.join(out, 'home')
	os.makedirs(home)
	for sub in ('Roaming', 'Local'):
		os.makedirs(os.path.join(home, sub))
	env = dict(os.environ, QT_QPA_PLATFORM='offscreen', USERPROFILE=home, HOMEDRIVE=os.path.splitdrive(home)[0],
	           HOMEPATH=os.path.splitdrive(home)[1], APPDATA=os.path.join(home, 'Roaming'),
	           LOCALAPPDATA=os.path.join(home, 'Local'))
	data_before = walk(data)
	p = subprocess.Popen([L.prog(app, 'python', 'pythonw.exe'), '-I', L.prog(app, 'FFTCalculator.pyw')],
	                     cwd=L.prog(app, 'app'), env=env)
	t = time.monotonic()
	while time.monotonic() - t < 60 and not os.path.isdir(os.path.join(app, 'cache')):
		time.sleep(0.5)
	time.sleep(15)                                         # the window up, Qt and the libraries loaded
	running = L.processes_under(app)
	m.step(f'{label}: the app is running from the install (offscreen)', bool(running) and p.poll() is None,
	       processes=running)
	try:
		py_name = installed_lock(app).NAME
	except Exception as e:  # noqa: BLE001
		py_name = repr(e)
	m.step(f'{label}: the app holds the one lock (the installed instance_lock.NAME)', mutex_exists(py_name),
	       lock=py_name)
	prog_before = L.snapshot(L.prog(app))                  # the app and the import above have written their .pyc by now
	f = uninstall(m, timeout=900)
	still = L.processes_under(app)
	m.note(f'{label}: uninstall while the app runs: what happened', app_exit=p.poll(), processes_after=still,
	       **{k: f.get(k) for k in ('rc', 'finished', 'seconds', 'entry_gone', 'folder_gone', 'left_files',
	                                'log_problems', 'copy_left')})
	refused_ok(m, label, f, app, prog_before, data, data_before, 'Another FFTCalculator program is running')
	m.step(f'{label}: the app still running after the refusal', p.poll() is None and bool(still), processes_after=still)
	if f.get('entry_gone') and not f.get('folder_gone'):
		m.finding(f'{label}: uninstalling while the app runs removes the entry but leaves files (an orphan folder)',
		          left=(f.get('left_files') or [])[:15], rc=f.get('rc'), app_exit=p.poll())
	kill_under(app)
	try:
		p.wait(10)
	except subprocess.TimeoutExpired:
		p.kill()
	time.sleep(2)
	m.step(f'{label}: the app closed, the lock gone', not mutex_exists(py_name))
	if make.installed():
		g = uninstall(m)
		m.step(f'{label}: app closed: the uninstaller again removes everything', clean_ok(g), **g)
	elif os.path.isdir(app):
		rc = M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'over_orphan.log'))
		g = uninstall(m) if rc == 0 else {}
		m.step(f'{label}: app closed: Setup again over the leftover, then uninstall, removes everything',
		       rc == 0 and clean_ok(g), rc=rc, **g)


def g_concurrent(m, ctx):
	"""Two silent uninstallers started at once (a double click in Settings, a script run twice)."""
	out = os.path.join(m.out, 'c')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	info = make.installed()
	data_before = L.snapshot(data)
	logs = [M.uninstall_log(m), M.uninstall_log(m) + '.b']
	ps = [subprocess.Popen([info['uninstall'], *QUIET, f'/LOG={lg}']) for lg in logs]
	rcs = []
	for p in ps:
		try:
			rcs.append(p.wait(600))
		except subprocess.TimeoutExpired:
			subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)], capture_output=True)
			rcs.append('timeout')
	kids = [k for p in ps for k in make.children_of(p.pid)]
	make.wait_pids([int(k.split()[0]) for k in kids], 600)
	time.sleep(5)
	f = M.gone_facts(app, data, data_before)
	f.update(rcs=rcs, log_problems=[uninstall_log_problems(lg) for lg in logs], left=sorted(walk(app))[:20])
	m.step('two uninstallers at once: everything gone, database untouched, no process left',
	       f['folder_gone'] and f['entry_gone'] and f['hkcu_gone'] and f['shortcuts_gone'] and f['no_process']
	       and f['data_unchanged'], **f)
	refused = ['Refused: Another FFTCalculator program is running' in log_text(lg) for lg in logs]
	m.note('two uninstallers at once: exit codes, and which one refused (the one lock)', rcs=rcs, refused=refused)


def g_temp(m, ctx):
	"""The uninstaller runs from a copy of itself in TEMP, and a hidden cmd deletes that copy (rd /s /q) after it ends.
	A TEMP named with cmd's special characters must still see the copy go and nothing else; one with % keeps the copy
	(the cleanup is skipped on purpose) and loses nothing."""
	out = os.path.join(m.out, 't')
	os.makedirs(out)
	cases = [('specials', "t & (x) ^!,;=' é 😀", True), ('percent', 't %TEMP% 100%', False)]
	for label, name, expect_gone in cases:
		app, data = os.path.join(out, label, L.FOLDER), os.path.join(out, f'{label} d')
		if not install(m, ctx, out, app, data):
			continue
		temp = os.path.join(out, name)
		plant(temp, {'keep.txt': 'x', os.path.join('keep dir', 'a.txt'): 'x',
		             os.path.join('is-KEEPME-uninstall.tmp.bak', 'b.txt'): 'x', os.path.join('is-x', 'c.txt'): 'x',
		             os.path.join('is-OTHER-uninstall.tmp', 'another program.txt'): 'x'})
		plant(out, {f'beside {label}.txt': 'x'})
		before = walk(temp)
		parent_before = {k: v for k, v in walk(out).items() if not k.startswith(name + os.sep)}
		env = dict(os.environ, TEMP=temp, TMP=temp)
		f = uninstall(m, env=env)
		copies = f.get('copy_left') or []
		log_text = open(f['log'], encoding='utf-8-sig', errors='replace').read() if os.path.exists(f.get('log', '')) else ''
		started = f'Started the cleanup of {temp}\\is-' in log_text
		m.step(f'TEMP "{name}": uninstall removes everything', f.get('folder_gone') and f.get('entry_gone')
		       and f.get('hkcu_gone') and f.get('rc') == 0, **{k: f.get(k) for k in ('rc', 'folder_gone', 'entry_gone',
		                                                                            'left_files', 'log_problems')})
		if expect_gone:
			m.step(f'TEMP "{name}": the uninstaller ran from a copy in it and started its cleanup (log), and the copy is gone',
			       started and not copies, copies=copies, started=started)
		else:
			m.step(f'TEMP "{name}": no cleanup started (log), the copy is left, as documented', not started
			       and len(copies) == 1, copies=copies, started=started)
			for c in copies:
				shutil.rmtree(c, ignore_errors=True)
		mine = {os.path.basename(c) for c in copies}
		after = {k: v for k, v in walk(temp).items() if k.split(os.sep)[0] not in mine}
		m.step(f'Anti: TEMP "{name}": nothing else in it deleted (another program\'s copy included)', after == before,
		       before=sorted(before), after=sorted(after))
		parent_after = {k: v for k, v in walk(out).items() if not k.startswith(name + os.sep)
		                and not k.startswith((label + os.sep, f'{label} d'))}
		parent_before = {k: v for k, v in parent_before.items() if not k.startswith((label + os.sep, f'{label} d'))}
		m.step(f'Anti: TEMP "{name}": nothing beside it deleted', parent_after == parent_before,
		       missing=sorted(set(parent_before) - set(parent_after))[:10])
		M.ensure_clean(m, out)


def g_dataroot(m, ctx):
	"""/DELETEDATABASE when the registry's DataRoot and the settings file say different things."""
	out = os.path.join(m.out, 'd')
	os.makedirs(out)
	app = os.path.join(out, 'a', L.FOLDER)
	items = {os.path.join('pydata', 'x.cdf'): 'cdf', os.path.join('pydata', 'mms_preprocessed.sqlite'): 'archive',
	         os.path.join('.serialized', 'y.pkl'): 'p', 'corrupted.txt': ''}

	# (a) DataRoot names a folder that is gone; (b) no DataRoot value at all.
	for label in ('gone', 'novalue'):
		data = named(out, f'{label} d')
		if not install(m, ctx, out, app, data):
			return
		plant(data, items)
		before = walk(data)
		missing = os.path.join(out, f'{label} not there')
		if label == 'gone':
			set_reg('DataRoot', M.fwd(missing))
		else:
			set_reg('DataRoot', delete=True)
		f = uninstall(m, ['/DELETEDATABASE'])
		m.step(f'DataRoot {"names a missing folder" if label == "gone" else "removed"}: /DELETEDATABASE uninstalls, rc 0, '
		       'the real database untouched, nothing made', clean_ok(f) and walk(data) == before
		       and not os.path.exists(missing), **{k: f.get(k) for k in ('rc', 'folder_gone', 'entry_gone', 'hkcu_gone',
		                                                                  'left_files', 'log_problems')})

	# (c) cdf_dir set by hand to a folder outside data_root (a supported setting: Setup keeps it, baseline P9b).
	data = named(out, 'c d')
	mine = os.path.join(out, 'my cdfs')
	if install(m, ctx, out, app, data):
		plant(data, items)
		plant(mine, {'mms_preprocessed.sqlite': 'archive', os.path.join('mms1', 'z.cdf'): 'cdf'})
		cfg = M.read_settings(app)
		cfg['cdf_dir'] = M.fwd(mine)
		M.write_settings(app, cfg)
		mine_before = walk(mine)
		f = uninstall(m, ['/DELETEDATABASE'])
		m.step('cdf_dir set by hand: /DELETEDATABASE uninstalls, the data_root folder goes', clean_ok(f)
		       and not os.path.exists(data), data_left=sorted(walk(data)))
		if walk(mine) == mine_before:
			m.finding('/DELETEDATABASE (and "Also delete the database?" Yes) does not delete a cdf_dir set outside '
			          'data_root: the CDFs and the preprocessed archive there stay, though the question says the folder '
			          '"holds the downloaded CDF files and the preprocessed archive"', cdf_dir=M.fwd(mine),
			          kept=sorted(mine_before))
		m.step('Anti: nothing in a hand-set cdf_dir outside data_root deleted', walk(mine) == mine_before,
		       left=sorted(walk(mine)))

	# (d) data_root edited in the settings file after the install; the registry still names the first folder.
	first, second = named(out, 'first d'), named(out, 'second d')
	if install(m, ctx, out, app, first):
		plant(first, items)
		plant(second, items)
		cfg = M.read_settings(app)
		cfg['data_root'], cfg['cdf_dir'] = M.fwd(second), M.fwd(second) + '/pydata'
		M.write_settings(app, cfg)
		b1, b2 = walk(first), walk(second)
		f = uninstall(m, ['/DELETEDATABASE'])
		a1, a2 = walk(first), walk(second)
		m.step('data_root edited by hand: the uninstall completes', clean_ok(f), **{k: f.get(k) for k in ('rc', 'left_files')})
		m.note('data_root edited by hand, registry left: which database /DELETEDATABASE deleted',
		       first_deleted=a1 != b1, second_deleted=a2 != b2, first_left=sorted(a1), second_left=sorted(a2))
		if a1 != b1 and a2 == b2:
			m.finding('the uninstaller deletes the database the registry remembers (the folder chosen in Setup), not the '
			          'one the settings file names: after data_root is edited by hand, "delete the database" deletes the '
			          'old folder and keeps the one in use', registry=M.fwd(first), settings=M.fwd(second))

	# (e) the database folder holds the user's own items named like the app's, and extra registry values.
	shared = named(out, 'shared d')
	if install(m, ctx, out, app, shared):
		plant(shared, {os.path.join('batches', 'my batch plan.txt'): "the user's", 'my notes.txt': "the user's"})
		set_reg('Extra', 'x')
		with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY + r'\Sub') as k:
			winreg.SetValueEx(k, 'v', 0, winreg.REG_SZ, 'y')
		f = uninstall(m, ['/DELETEDATABASE'])
		left = sorted(walk(shared))
		m.step('extra values and a subkey under HKCU\\Software\\FFTCalculator: removed with the key', f.get('hkcu_gone'),
		       hkcu_gone=f.get('hkcu_gone'))
		m.step("the database folder deleted whole, the user's own files in it too (Graham, 2026-12-09: all files in the "
		       "DB folder)", not os.path.exists(shared), left=left)


def g_subst(m, ctx):
	"""The database on a substituted drive (standing in for a USB drive) that is gone at uninstall time; and that drive's
	root chosen as the database folder, which Setup refuses since 2026.12.10 (a whole drive)."""
	out = os.path.join(m.out, 's')
	os.makedirs(out)
	letter = next((f'{d}:' for d in reversed(string.ascii_uppercase[3:]) if not os.path.exists(f'{d}:\\')), None)
	under = os.path.join(out, 'drive')
	os.makedirs(under)
	if not letter or subprocess.run(['subst', letter, under], capture_output=True).returncode != 0:
		m.note('no free letter to substitute: subst case not run')
		return
	try:
		app = os.path.join(out, 'a', L.FOLDER)
		setup_refuses(m, ctx, f'{letter}\\ (a substituted drive\'s root) as the database folder', out, app, f'{letter}\\',
		              'cannot be a whole drive', watch=[under])
		if not install(m, ctx, out, app, f'{letter}\\db'):
			return
		m.step(f'Setup\'s database folder is {letter}\\db, exactly as chosen',
		       same_path(M.data_root_value(), f'{letter}\\db'), registry=M.data_root_value())
		plant(os.path.join(under, 'db'), {os.path.join('pydata', 'x.cdf'): 'cdf'})
		before = walk(under)
	finally:
		subprocess.run(['subst', letter, '/d'], capture_output=True)
	f = uninstall(m, ['/DELETEDATABASE'])
	m.step(f'database on {letter}\\ gone at uninstall: rc 0, everything else removed', clean_ok(f),
	       **{k: f.get(k) for k in ('rc', 'folder_gone', 'entry_gone', 'hkcu_gone', 'left_files', 'log_problems')})
	m.step('the folder behind the drive untouched', walk(under) == before)


def g_nested(m, ctx):
	"""The program and the database inside each other. Since 2026.12.10 Setup refuses a database folder that holds the
	program's folder (also under a name with cmd's special characters) or is that folder. One an earlier install
	registered is taken again on an upgrade, and the uninstaller keeps it ("holds the program's folder"). A user file in
	the default data\\: /DELETEDATABASE deletes data\\ whole."""
	out = os.path.join(m.out, 'n')
	os.makedirs(out)
	for label, dbname in (('plain', 'db'), ('specials', "db & (x) ^!,=' é 😀")):
		data = named(out, dbname)
		app = os.path.join(data, L.FOLDER)
		plant(os.path.dirname(data), {f'beside {label}.txt': 'must survive'})
		setup_refuses(m, ctx, f'the program inside the database folder ({label})', out, app, data,
		              "holds the program's folder", watch=[os.path.dirname(data)])
	# The default data\ holding the user's own file: the whole of data\ goes (Graham, 2026-12-09), and the main folder.
	app2 = os.path.join(out, 'b', L.FOLDER)
	if install(m, ctx, out, app2):
		plant(os.path.join(app2, 'data'), {'mine.txt': "the user's", os.path.join('pydata', 'x.cdf'): 'cdf'})
		f = uninstall(m, ['/DELETEDATABASE'])
		m.step("default data\\ with the user's own file, /DELETEDATABASE: data\\ deleted whole, the main folder gone",
		       clean_ok(f) and wait_gone(app2), left=sorted(walk(app2))[:10], rc=f.get('rc'))
	# The database folder being the program's own folder.
	app3 = os.path.join(out, 'c', L.FOLDER)
	setup_refuses(m, ctx, "the database folder = the program's own folder", out, app3, app3,
	              "holds the program's folder")
	# Registered so by an earlier install (a Setup before 2026.12.10 took such a folder): an upgrade takes it again, and
	# the uninstaller keeps it even holding this install's ID.
	holder = os.path.join(out, 'r')
	app4 = os.path.join(holder, L.FOLDER)
	if not install(m, ctx, out, app4):
		return
	set_reg('DataRoot', M.fwd(holder))
	# An older Setup that took the holder never made the program folder's own data\: its ID file goes to the holder.
	shutil.move(os.path.join(app4, 'data', L.ID_FILE), os.path.join(holder, L.ID_FILE))
	shutil.rmtree(os.path.join(app4, 'data'))
	plant(holder, {os.path.join('pydata', 'x.cdf'): 'cdf', 'mine.txt': "the user's"})
	log = os.path.join(out, 'registered_holder.log')
	rc = M.run_setup(ctx['new'], f'/DIR={app4}', log=log)
	m.step("a registered database folder holding the program's folder: Setup again (an upgrade) takes it as it is",
	       rc == 0 and same_path(M.data_root_value(), holder), rc=rc, said=M.refusal_reason(log)[:300],
	       registry=M.data_root_value())

	def own(tree):
		return {k: v for k, v in tree.items() if k.split(os.sep)[0] != L.FOLDER}

	before = own(walk(holder))
	f = uninstall(m, ['/DELETEDATABASE'])
	after = own(walk(holder))
	kept = [ln[24:].strip() for ln in log_text(f.get('log')).splitlines() if 'The database is kept' in ln][:2]
	m.step("a registered database folder holding the program's folder, /DELETEDATABASE: the program removed, the "
	       "folder's own files kept, and the log says why", clean_ok(f) and after == before
	       and any("holds the program's folder" in k for k in kept), kept=kept,
	       gone=sorted(set(before) - set(after))[:10], **{k: f.get(k) for k in ('rc', 'left_files', 'log_problems')})


def g_appdata(m, ctx):
	"""Every item the app makes in its database, some past 260 characters, kept whole without /DELETEDATABASE (byte for
	byte, times too) and gone with it."""
	out = os.path.join(m.out, 'p')
	os.makedirs(out)
	app = os.path.join(out, 'a', L.FOLDER)
	base = named(out, 'database ')
	# 119 characters (120 with its backslash): build 19d refuses a database folder past 124 (DataNeed 135)
	data = base + 'x' * max(1, 119 - len(base))
	if not install(m, ctx, out, app, data):
		return
	deep = os.path.join('pydata', 'mms1', 'scm', 'brst', 'l2', 'scb', '2017', '03', '15', 'y' * 40, 'z' * 40)
	items = {
		os.path.join('pydata', 'mms_preprocessed.sqlite'): 'a', os.path.join('pydata', 'mms_preprocessed.sqlite-wal'): '',
		os.path.join('pydata', 'mms_preprocessed.sqlite-shm'): 's',
		os.path.join('pydata', '_post_verify', '42', 'stage', 'mms1_scm_brst_l2_scb_20170315.cdf'): 'c',
		os.path.join('pydata', 'x.cdf.part'): 'p', os.path.join(deep, 'mms1_scm_brst_l2_scb_20170315130000_v2.2.0.cdf'): 'deep',
		os.path.join('.serialized', 'fft_scratch', 'nt-123-456', 'x.pkl'): 'f', os.path.join('.serialized', 'sdc_pacer.json'): '{}',
		os.path.join('.serialized', 'mms', 'mms1', 'scm', 'scb', 'good', 'gap1500000000ns', 'a.json'): 'g',
		os.path.join('.manifest', 'm.json'): 'm', os.path.join('.binning', 'b.npz'): 'b',
		os.path.join('batches', '2017-03-15_120000', 'run.log'): 'r', 'corrupted.txt': 'x.cdf\n'}
	plant(data, items)
	longest = max(len(os.path.join(data, k)) for k in items)
	m.step(f'database items planted, the longest path {longest} characters (past 260), the folder {len(data)}', longest > 260,
	       longest=longest, folder=len(data))
	before = {k: os.stat(lx(os.path.join(data, k))) for k in walk(data) if not k.endswith(os.sep)}
	f = uninstall(m)
	after = {k: os.stat(lx(os.path.join(data, k))) for k in walk(data) if not k.endswith(os.sep)}
	same = set(before) == set(after) and all((before[k].st_size, before[k].st_mtime_ns) == (after[k].st_size, after[k].st_mtime_ns)
	                                         for k in before)
	m.step('uninstall without /DELETEDATABASE: every database item kept (sizes and times)', clean_ok(f) and same,
	       missing=sorted(set(before) - set(after))[:10], rc=f.get('rc'))
	if not install(m, ctx, out, app, data):
		return
	f = uninstall(m, ['/DELETEDATABASE'])
	left = walk(data)
	m.step('uninstall /DELETEDATABASE: every item gone, past 260 characters too, and the folder', clean_ok(f)
	       and not os.path.exists(lx(data)), left=sorted(left)[:15], longest=longest, log=f.get('log_problems'))


# ------------------------------------------------------------------ second round (after the 12-08 audit)

def free_letter():
	return next((f'{d}:' for d in reversed(string.ascii_uppercase[3:]) if not os.path.exists(f'{d}:\\')), None)


def g_letter(m, ctx):
	"""A database on a drive letter. (root) since 2026.12.10 Setup refuses a whole drive; one an older Setup registered
	is kept by the uninstaller even holding this install's ID ("is a whole drive"). The letter later another drive's:
	(named) it has a THEMIS-FFT-CALCULATOR folder of its own (another user's stick): nothing of it may go; (clone) it is
	a copy of the first drive, the ID included: recorded."""
	out = os.path.join(m.out, 'g')
	drive = os.path.join(out, 'the drive')
	os.makedirs(drive)
	letter = free_letter()
	if not letter or subprocess.run(['subst', letter, drive], capture_output=True).returncode != 0:
		m.note('root: no free letter to substitute: root case not run')
	else:
		try:
			app = os.path.join(out, 'a', L.FOLDER)
			setup_refuses(m, ctx, f'root: {letter}\\ as the database folder', out, app, f'{letter}\\',
			              'cannot be a whole drive', watch=[drive])
			if install(m, ctx, out, app, f'{letter}\\db'):
				set_reg('DataRoot', M.fwd(f'{letter}\\'))
				shutil.copy(os.path.join(drive, 'db', L.ID_FILE), os.path.join(drive, L.ID_FILE))
				plant(drive, {os.path.join('pydata', 'mms1', 'x.cdf'): "the drive's CDF",
				              os.path.join('batches', 'plan.txt'): "the drive's batch plan", 'theirs.txt': "the drive's own"})
				before = walk(drive)
				f = uninstall(m, ['/DELETEDATABASE'])
				kept = [ln[24:].strip() for ln in log_text(f.get('log')).splitlines() if 'The database is kept' in ln][:2]
				m.step(f"root: a registered whole drive ({letter}\\, holding this install's ID), /DELETEDATABASE: the "
				       "program removed, nothing on the drive deleted, and the log says why", clean_ok(f)
				       and walk(drive) == before and any('is a whole drive' in k for k in kept), kept=kept,
				       gone=sorted(set(before) - set(walk(drive)))[:10],
				       **{k: f.get(k) for k in ('rc', 'left_files', 'log_problems')})
		finally:
			subprocess.run(['subst', letter, '/d'], capture_output=True)
		M.ensure_clean(m, out)
	for case in ('named', 'clone'):
		out = os.path.join(m.out, {'named': 'g2', 'clone': 'g3'}[case])
		first, second = os.path.join(out, 'first drive'), os.path.join(out, 'second drive')
		os.makedirs(first)
		os.makedirs(second)
		letter = free_letter()
		if not letter or subprocess.run(['subst', letter, first], capture_output=True).returncode != 0:
			m.note(f'{case}: no free letter to substitute: letter case not run')
			return
		chosen = f'{letter}\\{L.FOLDER}'
		ours = os.path.join(first, L.FOLDER)
		try:
			app = os.path.join(out, 'a', L.FOLDER)
			if not install(m, ctx, out, app, chosen):
				continue
			reg = M.data_root_value()
			m.step(f'{case}: Setup\'s database folder is {chosen}, exactly as chosen', same_path(reg, chosen), registry=reg)
			plant(ours, {os.path.join('pydata', 'x.cdf'): 'ours'})
			first_before = walk(first)
		finally:
			subprocess.run(['subst', letter, '/d'], capture_output=True)
		if case == 'clone':
			shutil.copytree(ours, os.path.join(second, L.FOLDER))
		else:
			plant(os.path.join(second, L.FOLDER), {os.path.join('pydata', 'mms1', 'their.cdf'): "another drive's CDF",
			                                       os.path.join('batches', 'plan.txt'): "another drive's batch plan"})
		plant(second, {'theirs.txt': 'theirs'})
		if subprocess.run(['subst', letter, second], capture_output=True).returncode != 0:
			m.note(f'{letter} could not be given to the second drive: letter case cut short')
			uninstall(m)
			continue
		try:
			before = walk(second)
			f = uninstall(m, ['/DELETEDATABASE'])
			after = walk(second)
		finally:
			subprocess.run(['subst', letter, '/d'], capture_output=True)
		gone = sorted(set(before) - set(after))
		kept = [ln.split('The database is kept', 1)[1] for ln in log_text(f.get('log')).splitlines()
		        if 'The database is kept' in ln][:2]
		m.step(f'{case}: {letter} now another drive: the uninstall completes', clean_ok(f),
		       **{k: f.get(k) for k in ('rc', 'folder_gone', 'entry_gone', 'left_files', 'log_problems')})
		if case == 'clone':
			m.note(f'clone: {letter} now a copy of the first drive, this install\'s ID included: what /DELETEDATABASE '
			       f'deleted there', gone=gone, kept=kept)
		else:
			m.step(f'Anti: {case}: {letter}\\ now another drive: nothing of that drive deleted by /DELETEDATABASE',
			       not gone, gone=gone, kept=kept)
			m.step('named: the log says the folder there is not this install\'s ("does not hold this install\'s ID")',
			       any("does not hold this install's ID" in k for k in kept), kept=kept)
		m.note(f'{case}: the first drive (not attached at uninstall) afterwards', unchanged=walk(first) == first_before)
		M.ensure_clean(m, out)


ARCHIVE_HOLDER = (
	'import os, sqlite3, sys, time\n'
	'db, stop = sys.argv[1], sys.argv[2]\n'
	'open(stop + ".pid", "w").write(str(os.getpid()))\n'
	'con = sqlite3.connect(db, isolation_level=None)\n'
	'con.execute("PRAGMA journal_mode=WAL")\n'
	'con.execute("CREATE TABLE IF NOT EXISTS t (x)")\n'
	'con.execute("BEGIN")\n'
	'con.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(500)])\n'
	'con.execute("COMMIT")\n'
	'con.execute("BEGIN")\n'
	'con.execute("SELECT count(*) FROM t").fetchone()\n'
	'open(stop + ".ready", "w").close()\n'
	'while not os.path.exists(stop):\n'
	'    time.sleep(0.2)\n'
	'try:\n'
	'    con.execute("COMMIT"); con.close()\n'
	'except Exception:\n'
	'    pass\n')


def g_archive_open(m, ctx):
	"""A program other than FFTCalculator (plain sqlite3, so no mutex) with the archive open (WAL mode, a read under way):
	since build 19e /DELETEDATABASE refuses and names it, changing nothing; an uninstall that keeps the database goes
	ahead; released, the archive is whole and /DELETEDATABASE removes everything. The app's own code: see archivelock."""
	out = os.path.join(m.out, 'o')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	db = os.path.join(data, 'pydata', 'mms_preprocessed.sqlite')
	plant(data, {os.path.join('pydata', 'mms1', 'x.cdf'): 'cdf', os.path.join('.serialized', 'y.pkl'): 'p',
	             os.path.join('batches', 'b', 'run.log'): 'r', 'corrupted.txt': 'x'})
	stop = os.path.join(out, 'stop_archive')
	p = subprocess.Popen([sys.executable, '-I', '-c', ARCHIVE_HOLDER, db, stop])
	t = time.monotonic()
	while not os.path.exists(stop + '.ready') and time.monotonic() - t < 120 and p.poll() is None:
		time.sleep(0.2)
	trio = [db, db + '-wal', db + '-shm']
	m.step('the archive open in WAL mode, a read under way', os.path.exists(stop + '.ready') and all(map(os.path.exists, trio)),
	       present=[os.path.exists(x) for x in trio])
	try:
		prog_before, data_before = L.snapshot(L.prog(app)), walk(data)
		f = uninstall(m, ['/DELETEDATABASE'])
		refused_ok(m, 'archive open in another program, /DELETEDATABASE', f, app, prog_before, data, data_before,
		           "The database's archive, ", holder_pid=own_pid(stop, p.pid))
		g = uninstall(m)
		m.step('archive open in another program, an uninstall that keeps the database: the program removed, the '
		       'database whole', clean_ok(g) and walk(data) == data_before,
		       **{k: g.get(k) for k in ('rc', 'left_files', 'log_problems')})
	finally:
		open(stop, 'w').close()
		try:
			p.wait(15)
		except subprocess.TimeoutExpired:
			p.kill()
	whole = None
	try:
		import sqlite3
		con = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
		whole = [con.execute('PRAGMA integrity_check').fetchone()[0], con.execute('SELECT count(*) FROM t').fetchone()[0]]
		con.close()
	except Exception as e:  # noqa: BLE001
		whole = repr(e)
	m.step('released: the archive whole (integrity_check ok, its 500 rows)', whole == ['ok', 500], check=whole)
	if install(m, ctx, out, app, data):
		f = uninstall(m, ['/DELETEDATABASE'])
		m.step('installed again, /DELETEDATABASE: everything gone, the database folder too', clean_ok(f)
		       and not os.path.exists(data), left=sorted(walk(data))[:10], **{k: f.get(k) for k in ('rc', 'log_problems')})


def g_longapp(m, ctx):
	"""Paths past 260 characters inside the main folder's cache\\ and tmp\\ (which the app writes): does
	[UninstallDelete] filesandordirs remove them?"""
	out = os.path.join(m.out, 'h')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	deep = os.path.join(*(['q' * 50] * 5))
	plant(app, {os.path.join('cache', deep, 'x.pkl'): 'c', os.path.join('tmp', deep, 'y.tmp'): 't'})
	longest = len(os.path.join(app, 'cache', deep, 'x.pkl'))
	f = uninstall(m)
	removed_all = None
	if f.get('log') and os.path.exists(f['log']):
		with open(f['log'], encoding='utf-8-sig', errors='replace') as fh:
			removed_all = next((ln.split('Removed all?')[1].strip() for ln in fh if 'Removed all?' in ln), None)
	m.step(f'paths of {longest} characters in cache\\ and tmp\\: the uninstall removes everything', clean_ok(f),
	       removed_all=removed_all, **{k: f.get(k) for k in ('rc', 'entry_gone', 'folder_gone', 'left_files')})
	if f.get('entry_gone') and not f.get('folder_gone'):
		m.finding('paths past 260 characters in cache\\ or tmp\\ stay after the uninstall, with the entry removed: an '
		          'orphan folder', removed_all_in_log=removed_all, left=(f.get('left_files') or [])[:10])


def g_plainlock(m, ctx):
	"""Only a user's file held open (tmp\\held.txt), none of FFTCalculator's: since build 19e the uninstall refuses and
	names it, so no orphan folder is left for Setup to refuse; released, the uninstaller removes everything."""
	out = os.path.join(m.out, 'k')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	held = os.path.join(app, 'tmp', 'held.txt')
	write_text(held, 'held')
	data_before = walk(data)
	prog_before = L.snapshot(L.prog(app))
	f = {}
	p, stop = hold(m, out, [held])
	try:
		m.step('holder process has tmp\\held.txt open', os.path.exists(stop + '.ready') and p.poll() is None)
		f = uninstall(m)
		refused_ok(m, 'tmp\\held.txt held', f, app, prog_before, data, data_before, 'held.txt is open in ', holder_pid=own_pid(stop, p.pid))
	finally:
		release(p, stop)
	if make.installed():
		g = uninstall(m)
		m.step('file released: the uninstaller again removes everything', clean_ok(g), **g)
	elif os.path.isdir(app):
		m.finding('only tmp\\held.txt held: the uninstall went ahead and left an orphan folder',
		          left=(f.get('left_files') or [])[:10], rc=f.get('rc'))


# ------------------------------------------------------------------ third round (build 19, 2026-12-08)

def g_datafolder(m, ctx):
	"""Build 2026.12.10's database folder (Graham, 2026-12-10: the program folder and the data folder are the only two
	paths): used exactly as chosen, whatever its name. Setup takes a new or empty folder or an FFTCalculator database
	already (its ID file, or an older install's pydata\\); it refuses a folder holding other files (a
	THEMIS-FFT-CALCULATOR folder of the user's own too), one inside program\\, tmp\\ or cache\\, and a path in device
	form. /DELETEDATABASE deletes the folder whole when it holds this install's ID, whatever its name, and the files
	beside it stay. Setup writes this install's ID only into a folder new or empty when chosen, or one already holding
	an ID file and nothing but the app's items; any other folder it uses without taking it as this install's, and the
	uninstaller keeps it: a registered folder of other files (as a Setup before 19e took it) on an upgrade, a kept
	database (pydata\\, no ID) holding the user's file too, one holding only the app's names (pyspedas' own folder is
	also called pydata), and one with an ID file and the user's file (a copied folder)."""
	out = os.path.join(m.out, 'e')
	os.makedirs(out)
	app = os.path.join(out, 'a', L.FOLDER)
	items = {os.path.join('pydata', 'mms1', 'x.cdf'): 'cdf', os.path.join('batches', 'b', 'run.log'): 'r',
	         os.path.join('.serialized', 'y.pkl'): 'p', 'corrupted.txt': ''}
	theirs = {'thesis.docx': "the user's, from before", os.path.join('figures', 'f1.png'): "the user's"}
	# (a) Taken as chosen, whatever the name (the 19e name rule's cases), and deleted whole.
	os.makedirs(os.path.join(out, 'empty d'))
	cases = (('plain', os.path.join(out, 'plain d')),
	         ('suffix', os.path.join(out, L.FOLDER + '-old', 'd')),
	         ('prefix', os.path.join(out, 'my ' + L.FOLDER, 'd')),
	         ('lower case', os.path.join(out, L.FOLDER.lower(), 'd')),
	         ('itself', os.path.join(out, 'x', L.FOLDER)),
	         ('empty, existing', os.path.join(out, 'empty d')))
	for label, chosen in cases:
		beside = os.path.dirname(chosen)
		plant(beside, {'mine.txt': "the user's"})
		if not install(m, ctx, out, app, chosen):
			M.ensure_clean(m, out)
			continue
		reg = M.data_root_value()
		m.step(f'{label} ({os.path.relpath(chosen, out)}): the database folder is that folder exactly, holding this '
		       'install\'s ID', same_path(reg, chosen) and L.id_in(chosen) == L.install_id(),
		       registry=reg, folder_id=L.id_in(chosen), registry_id=L.install_id())
		plant(chosen, items)
		f = uninstall(m, ['/DELETEDATABASE'])
		m.step(f'{label}: /DELETEDATABASE: the program side removed, the database folder gone, the file beside it kept',
		       clean_ok(f) and not os.path.exists(chosen) and os.path.isfile(os.path.join(beside, 'mine.txt')),
		       left=sorted(walk(chosen))[:10], beside=sorted(walk(beside))[:10],
		       **{k: f.get(k) for k in ('rc', 'folder_gone', 'entry_gone', 'left_files', 'log_problems')})
		M.ensure_clean(m, out)
	# (b) Refused: a folder holding the user's own files, under any name; one inside the program's own folders.
	mine = os.path.join(out, 'my files')
	plant(mine, theirs)
	setup_refuses(m, ctx, "a folder holding the user's own files", out, app, mine, 'already holds other files',
	              watch=[mine])
	adopted = os.path.join(out, 'mine', L.FOLDER)
	plant(adopted, theirs)
	setup_refuses(m, ctx, "a THEMIS-FFT-CALCULATOR folder of the user's own files", out, app, adopted,
	              'already holds other files', watch=[adopted])
	for sub in ('program', 'tmp', 'cache'):
		setup_refuses(m, ctx, f'a folder inside the program\'s {sub}\\', out, app, os.path.join(app, sub, 'db'),
		              "inside the program's own files")
	device = os.path.join(out, 'device d')
	for prefix in ('\\\\?\\', '\\\\.\\'):
		# Inno's own folder-name check on the data page refuses these before the script's "device form" check runs.
		setup_refuses(m, ctx, f'the database folder in device form ({prefix}...)', out, app, prefix + device,
		              ('device form', 'cannot include any of the following characters', 'folder name is not valid'),
		              absent=[device])
	# (c) The registry's DataRoot edited to another folder holding this install's ID: the ID decides, not the name.
	data, other = named(out, 'n d'), os.path.join(out, 'edited d')
	if install(m, ctx, out, app, data):
		plant(other, items)
		shutil.copy(os.path.join(data, L.ID_FILE), os.path.join(other, L.ID_FILE))
		set_reg('DataRoot', M.fwd(other))
		f = uninstall(m, ['/DELETEDATABASE'])
		m.step("the registry's DataRoot edited to another folder holding this install's ID: that folder deleted whole, "
		       'the one Setup chose (no longer registered) kept', clean_ok(f) and not os.path.exists(other)
		       and os.path.isdir(data), left=sorted(walk(other))[:10], **{k: f.get(k) for k in ('rc', 'left_files')})
		M.ensure_clean(m, out)
	# (d) A registered folder holding other files and no ID, as a Setup before 19e took it: an upgrade uses it, does not
	# take it as this install's, and the uninstaller keeps it.
	def not_taken(label, log, folder, before):
		text = log_text(log)
		said = [ln[24:].strip() for ln in text.splitlines() if "not taken as this install's" in ln][:2]
		m.step(f"{label}: not taken as this install's: no ID written to it, none in the registry, and Setup's log says "
		       'which item is not FFTCalculator\'s', not L.id_in(folder) and not L.install_id() and bool(said)
		       and "which is not FFTCalculator's" in ' '.join(said), said=said, folder_id=L.id_in(folder),
		       registry_id=L.install_id())
		f = uninstall(m, ['/DELETEDATABASE'])
		kept = [ln[24:].strip() for ln in log_text(f.get('log')).splitlines() if 'The database is kept' in ln][:2]
		m.step(f'{label}: /DELETEDATABASE: the program removed, the folder kept whole, and the log says why ("no install '
		       'ID was recorded")', clean_ok(f) and walk(folder) == before
		       and any('no install ID was recorded' in k for k in kept), kept=kept,
		       gone=sorted(set(before) - set(walk(folder)))[:10], **{k: f.get(k) for k in ('rc', 'left_files')})
		M.ensure_clean(m, out)

	legacy = os.path.join(out, 'chosen by an older Setup')
	plant(legacy, theirs)
	if install(m, ctx, out, app, named(out, 'u d')):
		set_reg('DataRoot', M.fwd(legacy))
		set_reg('InstallId', delete=True)
		before = walk(legacy)
		log = os.path.join(out, 'upgrade_legacy.log')
		rc = M.run_setup(ctx['new'], f'/DIR={app}', log=log)
		reg = M.data_root_value()
		m.step("a registered database folder holding other files (as a Setup before 19e took it): Setup again (an "
		       'upgrade) uses it', rc == 0 and same_path(reg, legacy), rc=rc, registry=reg,
		       said=M.refusal_reason(log)[:300])
		used = walk(legacy)
		made = sorted(set(used) - set(before))
		m.step("that registered folder: Setup's only change is the database's empty pydata\\ (the app's cdf_dir), the "
		       "user's files as they were", made in ([], ['pydata' + os.sep])
		       and all(used.get(k) == v for k, v in before.items()), made=made,
		       gone=sorted(set(before) - set(used))[:10])
		not_taken('that registered folder', log, legacy, used)
	# (e) A database kept from before (pydata\, no ID) that also holds the user's own file, chosen in Setup: taken (a
	# FFTCalculator database), not as this install's.
	mixed = os.path.join(out, 'kept db with my file')
	plant(mixed, {os.path.join('pydata', 'mms1', 'old.cdf'): "an older install's", 'my notes.txt': "the user's"})
	before = walk(mixed)
	log = os.path.join(out, 'mixed.log')
	rc = M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={mixed}', log=log)
	m.step("a kept database (pydata\\, no ID) holding the user's own file too: Setup uses it", rc == 0
	       and make.installed() is not None and same_path(M.data_root_value(), mixed), rc=rc,
	       registry=M.data_root_value(), said=M.refusal_reason(log)[:300])
	if make.installed() is not None:
		not_taken('that kept database', log, mixed, before)
	# (f) Folders that held something when chosen and have no ID file, or an ID file beside the user's own: used, not
	# taken (only the app's names, no ID: pyspedas' default folder is also called pydata; an ID file and the user's file:
	# a copied or reused folder).
	app_own = {os.path.join('pydata', 'mms1', 'old.cdf'): "an older install's", os.path.join('.serialized', 'x.pkl'): 'p',
	           os.path.join('.manifest', 'm.json'): 'm', os.path.join('.binning', 'b.npz'): 'b',
	           os.path.join('batches', 'b', 'run.log'): 'r', 'corrupted.txt': ''}
	for label, name, files in (("only the app's names, no ID", 'app names d', app_own),
	                           ('only pydata\\, no ID', 'pydata only d', {os.path.join('pydata', 'mms1', 'x.cdf'): 'cdf'}),
	                           ("an ID file and the user's own file", 'copied d',
	                            {L.ID_FILE: 'e' * 32, os.path.join('pydata', 'x.cdf'): 'cdf', 'my notes.txt': "the user's"})):
		folder = os.path.join(out, name)
		plant(folder, files)
		before = walk(folder)
		log = os.path.join(out, f'{name}.log')
		rc = M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={folder}', log=log)
		m.step(f'a folder holding {label}: Setup uses it', rc == 0 and make.installed() is not None
		       and same_path(M.data_root_value(), folder), rc=rc, registry=M.data_root_value(),
		       said=M.refusal_reason(log)[:300])
		if make.installed() is None:
			continue
		if L.ID_FILE in files:
			# not_taken expects no ID file; this one keeps the foreign ID it came with.
			text = log_text(log)
			said = [ln[24:].strip() for ln in text.splitlines() if "not taken as this install's" in ln][:2]
			m.step(f"a folder holding {label}: not taken as this install's: its ID file as it was, none in the registry, "
			       "and Setup's log says so", L.id_in(folder) == 'e' * 32 and not L.install_id() and bool(said),
			       said=said, folder_id=L.id_in(folder), registry_id=L.install_id())
			f = uninstall(m, ['/DELETEDATABASE'])
			kept = [ln[24:].strip() for ln in log_text(f.get('log')).splitlines() if 'The database is kept' in ln][:2]
			m.step(f'a folder holding {label}: /DELETEDATABASE keeps it whole ("no install ID was recorded")', clean_ok(f)
			       and walk(folder) == before and any('no install ID was recorded' in k for k in kept), kept=kept,
			       gone=sorted(set(before) - set(walk(folder)))[:10], **{k: f.get(k) for k in ('rc', 'left_files')})
			M.ensure_clean(m, out)
		else:
			not_taken(f'a folder holding {label}', log, folder, before)


ARCHIVE_APP_HOLDER = (
	'import os, sys, time, traceback\n'
	'db, stop = sys.argv[1], sys.argv[2]\n'
	'open(stop + ".pid", "w").write(str(os.getpid()))\n'
	'try:\n'
	'    import instance_lock, preproc_archive\n'
	'    con = preproc_archive._connect(db, create=True)\n'
	'    con.execute("SELECT count(*) FROM sqlite_master").fetchone()\n'
	'    with open(stop + ".ready", "w", encoding="utf-8") as fh:\n'
	'        fh.write(instance_lock.NAME)\n'
	'except BaseException:\n'
	'    with open(stop + ".error", "w", encoding="utf-8") as fh:\n'
	'        fh.write(traceback.format_exc())\n'
	'    raise\n'
	'while not os.path.exists(stop + ".close"):\n'
	'    time.sleep(0.2)\n'
	'con.close()\n'
	'open(stop + ".closed", "w").close()\n'
	'while not os.path.exists(stop):\n'
	'    time.sleep(0.2)\n')


def wait_file(path, p, timeout=120):
	t = time.monotonic()
	while not os.path.exists(path) and p.poll() is None and time.monotonic() - t < timeout:
		time.sleep(0.2)
	return os.path.exists(path)


def g_archivelock(m, ctx):
	"""A program using the database (the installed app's own preproc_archive._connect, under the installed pythonw,
	outside the window) holds the one lock from its first connection until it exits: the uninstall refuses and changes
	nothing, with or without /DELETEDATABASE, while the connection is open and still after it closed (no file of the
	database open then: the lock lasts until the program exits, and the uninstaller asks it first, so the refusal is the
	lock's); the holder ended, /DELETEDATABASE removes everything."""
	out = os.path.join(m.out, 'x')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	db = os.path.join(data, 'pydata', 'mms_preprocessed.sqlite')
	plant(data, {os.path.join('pydata', 'mms1', 'x.cdf'): 'cdf', os.path.join('batches', 'b', 'run.log'): 'r'})
	stop = os.path.join(out, 'stop_archive')
	env = dict(os.environ, FFTCALCULATOR_CONFIG=os.path.join(app, 'fftcalculator_config.json'), MPLBACKEND='Agg')
	env.pop('FFTCALCULATOR_LOCK', None)
	p = subprocess.Popen([L.prog(app, 'python', 'pythonw.exe'), '-I', '-c', ARCHIVE_APP_HOLDER, db, stop],
	                     cwd=L.prog(app, 'app'), env=env)
	wait_file(stop + '.ready', p)
	name = log_text(stop + '.ready').strip()
	m.step('the installed app\'s preproc_archive holds the archive open', bool(name) and p.poll() is None,
	       error=log_text(stop + '.error')[-1500:], exit=p.poll())
	m.step('it holds the one lock', bool(name) and mutex_exists(name), lock=name)
	try:
		prog_before = L.snapshot(L.prog(app))
		for extra in ([], ['/DELETEDATABASE']):
			data_before = walk(data)
			f = uninstall(m, extra)
			label = 'the archive open in another program, uninstall' + (' /DELETEDATABASE' if extra else '')
			refused_ok(m, label, f, app, prog_before, data, data_before, 'Another FFTCalculator program is running')
		open(stop + '.close', 'w').close()
		closed = wait_file(stop + '.closed', p, 30)
		m.step('its connection closed, the program still running: the lock still held', closed and p.poll() is None
		       and mutex_exists(name), exit=p.poll())
		data_before = walk(data)
		f = uninstall(m, ['/DELETEDATABASE'])
		refused_ok(m, 'no file of the database open, the program still running, uninstall /DELETEDATABASE', f, app,
		           prog_before, data, data_before, 'Another FFTCalculator program is running')
	finally:
		open(stop, 'w').close()
		try:
			p.wait(15)
		except subprocess.TimeoutExpired:
			p.kill()
	time.sleep(1)
	m.step('the holder ended: the lock gone', not mutex_exists(name) if name else False)
	f = uninstall(m, ['/DELETEDATABASE'])
	m.step('released: /DELETEDATABASE removes everything, the database folder too', clean_ok(f)
	       and not os.path.exists(data), left=sorted(walk(data))[:10], **{k: f.get(k) for k in ('rc', 'log_problems')})


def g_idcheck(m, ctx):
	"""Build 19e's install ID: Setup writes it to the database folder (.fftcalculator_install_id) and the registry
	(InstallId), and /DELETEDATABASE deletes a database folder only when the two agree. The file gone, another install's
	ID, or none recorded: kept, and the log says why. Kept through Setup again; installed again over a kept database
	without its ID file: none (2026.12.10), with it: a new one; spaces and a line end around it still count."""
	out = os.path.join(m.out, 'i')
	os.makedirs(out)
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	id_file = os.path.join(data, L.ID_FILE)
	# Only the app's own items: since 2026.12.10 a folder without an ID that holds anything else is used but not taken as
	# this install's (datafolder (e)), and "installed again over the kept database" would get no ID.
	items = {os.path.join('pydata', 'mms1', 'x.cdf'): 'cdf', 'corrupted.txt': '', os.path.join('batches', 'b', 'run.log'): 'r'}
	if not install(m, ctx, out, app, data):
		return
	first = L.install_id()
	m.step('after Setup: an install ID of 32 hex digits in the registry, the same in the database folder',
	       bool(first) and len(first) == 32 and all(c in string.hexdigits for c in first) and L.id_in(data) == first,
	       registry=first, folder=L.id_in(data))
	rc = M.run_setup(ctx['new'], f'/DIR={app}', f'/DATAROOT={data}', log=os.path.join(out, 'again.log'))
	m.step('Setup again over the install: the same ID kept', rc == 0 and L.install_id() == first and L.id_in(data) == first,
	       rc=rc, registry=L.install_id(), folder=L.id_in(data))

	def kept_case(label, change, why):
		plant(data, items)
		change()
		before = walk(data)
		f = uninstall(m, ['/DELETEDATABASE'])
		kept = [ln.split('The database is kept', 1)[1] for ln in log_text(f.get('log')).splitlines()
		        if 'The database is kept' in ln][:2]
		m.step(f'{label}: /DELETEDATABASE uninstalls the program and keeps the database whole', clean_ok(f)
		       and walk(data) == before, gone=sorted(set(before) - set(walk(data)))[:10],
		       **{k: f.get(k) for k in ('rc', 'left_files')})
		m.step(f'{label}: the log says why ("{why}")', any(why in k for k in kept), kept=kept)

	kept_case('the ID file deleted', lambda: os.remove(id_file), "does not hold this install's ID")
	# Installed again over that kept database, its ID file gone: since 2026.12.10 a folder that held files and has no ID
	# file is used, not taken as this install's.
	if not install(m, ctx, out, app, data):
		return
	m.step('installed again over the kept database without its ID file: used, no ID written and none in the registry',
	       not L.install_id() and not L.id_in(data), registry=L.install_id(), folder=L.id_in(data))
	kept_case('that install (no ID recorded)', lambda: None, 'no install ID was recorded')
	# A kept database still holding an earlier install's ID file and only the app's items (as an uninstall that kept
	# the database leaves it): installed again, a new ID in both places.
	write_text(id_file, first)
	if not install(m, ctx, out, app, data):
		return
	second = L.install_id()
	m.step("installed again over a kept database holding an earlier install's ID file: a new ID, in the registry and "
	       'the folder', bool(second) and second != first and L.id_in(data) == second, registry=second,
	       folder=L.id_in(data))
	kept_case("another install's ID in the folder", lambda: write_text(id_file, 'f' * 32), "does not hold this install's ID")
	if not install(m, ctx, out, app, data):
		return
	kept_case('no ID in the registry (as a Setup older than the ID left it)', lambda: set_reg('InstallId', delete=True),
	          'no install ID was recorded')
	if not install(m, ctx, out, app, data):
		return
	write_text(id_file, f'  {L.install_id()}\r\n')
	plant(data, items)
	f = uninstall(m, ['/DELETEDATABASE'])
	m.step('the ID file with spaces and a line end around the ID: still this install\'s, the whole folder deleted',
	       clean_ok(f) and not os.path.exists(data), left=sorted(walk(data))[:10], rc=f.get('rc'))


CWD_HOLDER = (
	'import os, sys, time\n'
	'os.chdir(sys.argv[1])\n'
	'stop = sys.argv[2]\n'
	'open(stop + ".pid", "w").write(str(os.getpid()))\n'
	'open(stop + ".ready", "w").close()\n'
	'while not os.path.exists(stop):\n'
	'    time.sleep(0.2)\n')


def cwd_hold(out, folder, tag):
	"""A process outside the install whose working folder is `folder` (a console left there, a viewer's)."""
	stop = os.path.join(out, f'stop_cwd_{tag}')
	p = subprocess.Popen([sys.executable, '-I', '-c', CWD_HOLDER, folder, stop])
	t = time.monotonic()
	while not os.path.exists(stop + '.ready') and time.monotonic() - t < 30 and p.poll() is None:
		time.sleep(0.2)
	return p, stop


def g_cwdheld(m, ctx):
	"""A program whose working folder lies in what the uninstall removes: build 19e refuses and names the folder. A
	working folder in the database stops only an uninstall that deletes the database."""
	out = os.path.join(m.out, 'w')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	sub, inner = os.path.join(app, 'tmp', 'sub'), os.path.join(data, 'pydata', 'mms1')
	plant(sub, {'f.txt': 'x'})
	plant(inner, {'x.cdf': 'cdf'})
	prog_before, data_before = L.snapshot(L.prog(app)), walk(data)
	p, stop = cwd_hold(out, sub, 'tmp')
	try:
		m.step('a process has tmp\\sub as its working folder', os.path.exists(stop + '.ready') and p.poll() is None)
		f = uninstall(m)
		refused_ok(m, 'working folder in tmp\\', f, app, prog_before, data, data_before, f'The folder {sub} is in use')
	finally:
		release(p, stop)
	p, stop = cwd_hold(out, inner, 'db')
	try:
		m.step('a process has the database\'s pydata\\mms1 as its working folder', os.path.exists(stop + '.ready')
		       and p.poll() is None)
		f = uninstall(m)
		m.step('working folder in the database, an uninstall that keeps it: the program removed, the database whole, the '
		       'process untouched', clean_ok(f) and walk(data) == data_before and p.poll() is None,
		       **{k: f.get(k) for k in ('rc', 'left_files', 'log_problems')})
		if install(m, ctx, out, app, data):
			prog_before, data_before = L.snapshot(L.prog(app)), walk(data)
			f = uninstall(m, ['/DELETEDATABASE'])
			refused_ok(m, 'working folder in the database, /DELETEDATABASE', f, app, prog_before, data, data_before,
			           f'The folder {inner} is in use')
	finally:
		release(p, stop)
	f = uninstall(m, ['/DELETEDATABASE'])
	m.step('released: /DELETEDATABASE removes everything, the database folder too', clean_ok(f)
	       and not os.path.exists(data), left=sorted(walk(data))[:10], **{k: f.get(k) for k in ('rc', 'log_problems')})


RACE_HOLDER = (
	'import os, sys, time\n'
	'trigger, stop = sys.argv[1], sys.argv[2]\n'
	'open(stop + ".pid", "w").write(str(os.getpid()))\n'
	't = time.monotonic()\n'
	'gone_since = None\n'
	'while time.monotonic() - t < 600:\n'
	'    if os.path.exists(trigger):\n'
	'        gone_since = None\n'
	'    elif gone_since is None:\n'
	'        gone_since = time.monotonic()\n'
	'    elif time.monotonic() - gone_since > 0.3:\n'
	'        break\n'
	'    time.sleep(0.02)\n'
	'held = []\n'
	'for p in sys.argv[3:]:\n'
	'    for _ in range(50):\n'
	'        try:\n'
	'            held.append(open(p, "rb"))\n'
	'            break\n'
	'        except OSError:\n'
	'            time.sleep(0.02)\n'
	'with open(stop + ".ready", "w") as fh:\n'
	'    fh.write(str(len(held)))\n'
	'while not os.path.exists(stop):\n'
	'    time.sleep(0.2)\n')


def g_race(m, ctx):
	"""A program that opens a file just after the uninstall's check found nothing held (it waits for program\\'s
	launcher to stay gone, the first file the uninstall deletes): in tmp\\, the uninstall finishes and says what it could
	not remove and which program holds it; in the database with /DELETEDATABASE, the database is kept whole, and the log
	and the box say why."""
	out = os.path.join(m.out, 'z')
	os.makedirs(out)
	for label, extra in (('tmp', []), ('database', ['/DELETEDATABASE'])):
		app, data = os.path.join(out, label, L.FOLDER), named(out, f'{label} d')
		if not install(m, ctx, out, app, data):
			M.ensure_clean(m, out)
			continue
		target = os.path.join(app, 'tmp', 'race.txt') if label == 'tmp' else os.path.join(data, 'pydata', 'race.cdf')
		plant(os.path.dirname(target), {os.path.basename(target): 'race'})
		plant(data, {os.path.join('pydata', 'mms1', 'x.cdf'): 'cdf'})
		data_before = walk(data)
		stop = os.path.join(out, f'stop_race_{label}')
		p = subprocess.Popen([sys.executable, '-I', '-c', RACE_HOLDER, L.prog(app, 'FFTCalculator.pyw'), stop, target])
		f, opened = {}, ''
		try:
			f = uninstall(m, extra, timeout=900)
			opened = log_text(stop + '.ready').strip()
		finally:
			release(p, stop)
		text = log_text(f.get('log'))
		pid = own_pid(stop, p.pid)
		lines = [ln[24:].strip() if len(ln) > 24 else ln for ln in text.splitlines()]
		m.step(f'race in {label}: the file was opened after the check found nothing held', opened == '1'
		       and any(ln.startswith('In-use check passed') for ln in lines), opened=opened)
		if label == 'tmp':
			why = [ln for ln in lines if ln.startswith('Why: ')]
			not_removed = [ln for ln in lines if ln.startswith('Not removed: ')]
			m.step('race in tmp: the program uninstalled, and the log says what was not removed and which program holds it',
			       bool(f.get('entry_gone')) and bool(not_removed) and any(f'(process {pid}' in w for w in why),
			       not_removed=not_removed[:5], why=why[:2])
			m.step('race in tmp: the box saying so was raised (suppressed, so in the log)',
			       'did not delete everything' in text and 'suppressed message box' in text.lower())
			m.note('race in tmp: what was left, and the exit code', rc=f.get('rc'), left=f.get('left_files'))
			shutil.rmtree(lx(app), ignore_errors=True)        # the user's part: what is left, once nothing holds it
		else:
			kept = [ln for ln in lines if ln.startswith('The database is kept, in use since the uninstall began')]
			m.step('race in the database: the program uninstalled, the database kept whole', clean_ok(f)
			       and walk(data) == data_before, gone=sorted(set(data_before) - set(walk(data)))[:10], rc=f.get('rc'))
			m.step('race in the database: the log says why, naming the program that holds it',
			       any(f'(process {pid}' in k for k in kept), kept=kept[:2], pid=pid)
			m.step('race in the database: the box saying so was raised (suppressed, so in the log)',
			       'its database in' in text and 'suppressed message box' in text.lower())
		M.ensure_clean(m, out)


def g_oddnames(m, ctx):
	"""Names Windows' usual calls refuse but \\\\?\\ paths allow (CON, nul.txt, aux.cdf, a trailing dot or space; WSL
	makes such names on a Windows drive), and a WSL-style colon, in tmp\\, cache\\ and the database: the in-use check
	and the uninstall handle them, all go with /DELETEDATABASE, and nothing beside the database."""
	out = os.path.join(m.out, 'q')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	odd = ('CON', 'nul.txt', 'aux.cdf', 'trail.', 'trail ', 'wsl\uf03acolon.cdf')
	made, paths = {}, []
	for base in (os.path.join(app, 'tmp'), os.path.join(app, 'cache'), os.path.join(data, 'pydata')):
		raw = '\\\\?\\' + os.path.abspath(base)
		folder = raw + '\\dir.'
		try:
			os.makedirs(raw, exist_ok=True)
			os.mkdir(folder)
			write_text(folder + '\\inner.txt', 'x')
			for n in odd:
				write_text(raw + '\\' + n, 'x')
			made[os.path.relpath(base, out)] = sorted((set(odd) | {'dir.'}) - set(os.listdir(raw))) == []
		except OSError as e:
			made[os.path.relpath(base, out)] = repr(e)
		paths += [raw + '\\' + n for n in odd] + [folder]
	m.step('odd names made in tmp\\, cache\\ and the database (CON, nul.txt, aux.cdf, "trail.", "trail ", a WSL colon, '
	       '"dir.")', all(v is True for v in made.values()), made=made)
	above = os.path.dirname(data)
	plant(above, {'beside.txt': 'must survive'})
	f = uninstall(m, ['/DELETEDATABASE'])
	left = [x[4:] for x in paths if os.path.lexists(x)]
	m.step('uninstall /DELETEDATABASE: every odd name gone, the database folder too, everything of the install',
	       clean_ok(f) and not left and not os.path.exists(data), left=left,
	       **{k: f.get(k) for k in ('rc', 'left_files', 'log_problems')})
	m.step('Anti: the file beside the database untouched', os.path.isfile(os.path.join(above, 'beside.txt')))

class _StartupInfo(ctypes.Structure):
	_fields_ = [('cb', wintypes.DWORD), ('lpReserved', wintypes.LPWSTR), ('lpDesktop', wintypes.LPWSTR),
	            ('lpTitle', wintypes.LPWSTR), ('dwX', wintypes.DWORD), ('dwY', wintypes.DWORD),
	            ('dwXSize', wintypes.DWORD), ('dwYSize', wintypes.DWORD), ('dwXCountChars', wintypes.DWORD),
	            ('dwYCountChars', wintypes.DWORD), ('dwFillAttribute', wintypes.DWORD), ('dwFlags', wintypes.DWORD),
	            ('wShowWindow', wintypes.WORD), ('cbReserved2', wintypes.WORD), ('lpReserved2', ctypes.c_void_p),
	            ('hStdInput', wintypes.HANDLE), ('hStdOutput', wintypes.HANDLE), ('hStdError', wintypes.HANDLE)]


class _ProcessInfo(ctypes.Structure):
	_fields_ = [('hProcess', wintypes.HANDLE), ('hThread', wintypes.HANDLE), ('dwProcessId', wintypes.DWORD),
	            ('dwThreadId', wintypes.DWORD)]


def _alive(pid):
	k32 = ctypes.WinDLL('kernel32', use_last_error=True)
	k32.OpenProcess.restype = wintypes.HANDLE
	k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
	k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
	k32.CloseHandle.argtypes = (wintypes.HANDLE,)
	h = k32.OpenProcess(0x1000, False, pid)                  # PROCESS_QUERY_LIMITED_INFORMATION
	if not h:
		return False
	code = wintypes.DWORD()
	k32.GetExitCodeProcess(h, ctypes.byref(code))
	k32.CloseHandle(h)
	return code.value == 259                                 # STILL_ACTIVE


def desktop_windows(hdesk):
	"""The visible top-level windows on desktop `hdesk`: process, title and the texts of its controls (a message box's
	text is one). Read from a thread set to that desktop, since window messages do not cross desktops."""
	found = []

	def work():
		u32 = ctypes.WinDLL('user32', use_last_error=True)
		u32.SetThreadDesktop.argtypes = (wintypes.HANDLE,)
		if not u32.SetThreadDesktop(hdesk):
			found.append({'error': f'SetThreadDesktop failed ({ctypes.get_last_error()})'})
			return
		proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
		u32.EnumDesktopWindows.argtypes = (wintypes.HANDLE, proc, wintypes.LPARAM)
		u32.EnumChildWindows.argtypes = (wintypes.HWND, proc, wintypes.LPARAM)
		u32.IsWindowVisible.argtypes = (wintypes.HWND,)
		u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
		u32.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
		                                    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))

		def text(h):
			buf = ctypes.create_unicode_buffer(4096)
			res = ctypes.c_size_t()
			u32.SendMessageTimeoutW(h, 0x000D, 4096, ctypes.addressof(buf), 0x0002, 2000, ctypes.byref(res))  # WM_GETTEXT
			return buf.value

		def top(h, _):
			if u32.IsWindowVisible(h):
				pid = wintypes.DWORD()
				u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
				texts = []

				def child(c, _):
					s = text(c)
					if s.strip():
						texts.append(s.strip())
					return True
				cb = proc(child)
				u32.EnumChildWindows(h, cb, 0)
				found.append({'pid': pid.value, 'title': text(h), 'texts': texts[:10]})
			return True
		cb_top = proc(top)
		u32.EnumDesktopWindows(hdesk, cb_top, 0)

	th = threading.Thread(target=work, daemon=True)
	th.start()
	th.join(60)
	return found


def hidden_desktop_run(cmd, timeout):
	"""Run `cmd` on a desktop of its own, which nobody sees (a box it raises cannot reach the screen); wait until it and
	the processes it starts have exited, or `timeout` s. Then the visible windows on that desktop, and whatever still
	runs is ended (with the uninstaller's TEMP copies it made). Returns {rc, seconds, tree, windows, ended}."""
	u32 = ctypes.WinDLL('user32', use_last_error=True)
	k32 = ctypes.WinDLL('kernel32', use_last_error=True)
	u32.CreateDesktopW.restype = wintypes.HANDLE
	u32.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD,
	                               wintypes.DWORD, ctypes.c_void_p)
	u32.CloseDesktop.argtypes = (wintypes.HANDLE,)
	k32.CreateProcessW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
	                               wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(_StartupInfo),
	                               ctypes.POINTER(_ProcessInfo))
	k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
	k32.CloseHandle.argtypes = (wintypes.HANDLE,)
	name = f'fftcalculator-gaps-{os.getpid()}-{int(time.time() * 1000) % 10 ** 9}'
	hdesk = u32.CreateDesktopW(name, None, None, 0, 0x10000000, None)       # GENERIC_ALL
	if not hdesk:
		return {'error': f'CreateDesktopW failed ({ctypes.get_last_error()})'}
	temp = os.environ.get('TEMP', '')
	copies_before = set(glob.glob(os.path.join(glob.escape(temp), 'is-*.tmp')))
	si = _StartupInfo()
	si.cb = ctypes.sizeof(si)
	si.lpDesktop = 'WinSta0\\' + name
	pi = _ProcessInfo()
	line = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd))
	if not k32.CreateProcessW(None, line, None, None, False, 0, None, None, ctypes.byref(si), ctypes.byref(pi)):
		err = ctypes.get_last_error()
		u32.CloseDesktop(hdesk)
		return {'error': f'CreateProcessW failed ({err})'}
	k32.CloseHandle(pi.hThread)
	t = time.monotonic()
	tree = [pi.dwProcessId]
	while time.monotonic() - t < timeout:
		for q in list(tree):
			for k in make.children_of(q):
				c = int(k.split()[0])
				if c not in tree:
					tree.append(c)
		if not any(_alive(q) for q in tree):
			break
		time.sleep(0.5)
	still = [q for q in tree if _alive(q)]
	windows = desktop_windows(hdesk) if still else []
	for q in still:
		subprocess.run(['taskkill', '/F', '/T', '/PID', str(q)], capture_output=True)
	code = wintypes.DWORD()
	k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
	k32.CloseHandle(pi.hProcess)
	time.sleep(2)
	u32.CloseDesktop(hdesk)
	copies = sorted(set(glob.glob(os.path.join(glob.escape(temp), 'is-*.tmp'))) - copies_before)
	for c in copies:
		shutil.rmtree(c, ignore_errors=True)
	return {'rc': code.value, 'seconds': round(time.monotonic() - t, 1), 'tree': tree, 'windows': windows,
	        'ended': still, 'temp_copies': [os.path.basename(c) for c in copies]}


def g_applink(m, ctx):
	"""The program folder moved elsewhere and a junction (made without elevation) left in its place, then uninstalled
	the usual way, through the link: as Settings > Apps runs it and silently. Inno 6.7's uninstaller turns on
	RedirectionGuard: does it reach the script's InitializeUninstall, or fail first on unins000.dat (fftcalculator-96's
	question, 2026-12-09)? Each run on a desktop of its own, so a box cannot reach the screen. Then the folder is put
	back and uninstalled."""
	out = os.path.join(m.out, 'al')
	app, data = os.path.join(out, 'a', L.FOLDER), named(out, 'd')
	os.makedirs(out)
	if not install(m, ctx, out, app, data):
		return
	plant(data, {os.path.join('pydata', 'x.cdf'): 'cdf'})
	info = make.installed()
	moved = os.path.join(out, 'moved', L.FOLDER)
	os.makedirs(os.path.dirname(moved))
	os.rename(app, moved)
	_winapi.CreateJunction(moved, app)
	m.step('the program folder moved, a junction left in its place (the registered uninstaller reached through it)',
	       os.path.isjunction(app) and os.path.isfile(info['uninstall']), uninstall=info['uninstall'])
	prog_before, data_before = L.snapshot(L.prog(moved)), walk(data)
	ours = ('Refused:', 'In-use check', 'The database', 'Not removed', 'Why:', 'Started the removal')
	for label, args, wait in (('as Settings > Apps runs it', [], 45), ('silently', QUIET, 120)):
		if not make.installed():
			m.note(f'program folder a junction, uninstalled {label}: not run, nothing registered any more')
			continue
		log = M.uninstall_log(m)
		r = hidden_desktop_run([info['uninstall'], *args, f'/LOG={log}'], wait)
		lines = [ln[24:].strip() if len(ln) > 24 else ln.strip() for ln in log_text(log).splitlines()]
		m.note(f'program folder a junction, uninstalled {label}: how far it got', **r,
		       script_lines=[ln for ln in lines if ln.startswith(ours)][:4],
		       error_448=[ln for ln in lines if '448' in ln][:4], log_tail=lines[-14:])
		m.step(f'program folder a junction, uninstalled {label}: the program, the database and the registration as '
		       'they were (nothing half done)', make.installed() is not None and L.snapshot(L.prog(moved)) == prog_before
		       and walk(data) == data_before, registered=make.installed() is not None,
		       data_gone=sorted(set(data_before) - set(walk(data)))[:5])
		m.step(f'program folder a junction, uninstalled {label}: nothing left running', not r.get('error')
		       and not any(_alive(q) for q in r.get('tree', [])), error=r.get('error'))
		refused = [ln.split('Refused: ', 1)[1] for ln in lines if 'Refused: ' in ln]
		m.step(f'program folder a junction, uninstalled {label}: refused, the log naming the link',
		       any('link' in x.lower() for x in refused), refused=refused[:2])
		if not args:
			seen = ' '.join(t for w in r.get('windows', []) for t in w.get('texts', []))
			m.step('program folder a junction, as Settings > Apps runs it: the box the user sees is the refusal, not '
			       '"Are you sure ...?"', 'link' in seen.lower() and 'are you sure' not in seen.lower(), seen=seen[:400])
	# Setup over it (a reinstall or an upgrade into the linked folder): refused at InitializeSetup, the link named.
	if make.installed() and os.path.isjunction(app):
		log = os.path.join(out, 'setup_over_link.log')
		rc = M.run_setup(ctx['new'], f'/DIR={app}', log=log)
		said = M.refusal_reason(log)
		m.step('program folder a junction: Setup over it refuses (rc 1) and names the link, the install untouched',
		       rc == 1 and 'link' in said.lower() and make.installed() is not None
		       and L.snapshot(L.prog(moved)) == prog_before, rc=rc, said=said[:300])
	# Put back: the junction removed (only the link), the folder moved home, then the usual uninstall.
	if os.path.isjunction(app):
		os.rmdir(app)
	if os.path.isdir(moved) and not os.path.exists(app):
		os.makedirs(os.path.dirname(app), exist_ok=True)     # the uninstall may have removed the parent with the link
		os.rename(moved, app)
	if make.installed():
		f = uninstall(m, ['/DELETEDATABASE'])
		m.step('put back: the uninstall removes everything', clean_ok(f), **{k: f.get(k) for k in ('rc', 'left_files')})
	else:
		m.note('put back: nothing registered any more, so the folder is an orphan; removed by hand',
		       files=len(walk(app)))
		shutil.rmtree(lx(app), ignore_errors=True)


SCENARIOS = {'junctions': g_junctions, 'readonly': g_readonly, 'locked': g_locked, 'running': g_running,
             'concurrent': g_concurrent, 'temp': g_temp, 'dataroot': g_dataroot, 'subst': g_subst, 'nested': g_nested,
             'appdata': g_appdata, 'letter': g_letter, 'archive': g_archive_open, 'longapp': g_longapp,
             'plainlock': g_plainlock, 'datafolder': g_datafolder, 'archivelock': g_archivelock,
             'junctionroot': g_junction_root, 'idcheck': g_idcheck, 'cwdheld': g_cwdheld, 'race': g_race,
             'oddnames': g_oddnames, 'applink': g_applink}


# --------------------------------------------------------------------------------------------------- main

def main(argv=()):
	ap = argparse.ArgumentParser()
	ap.add_argument('--only', default='')
	ap.add_argument('--setup', default='')
	ap.add_argument('--who', default='uninstall_gaps.py')
	args = ap.parse_args(argv)
	sess = test_lock.Session(args.who)
	why = sess.start()
	if why:
		print(why)
		return 3
	try:
		refusal = L.why_not_now()  # after start() cleared the slot: only a stray key or shortcut is left to refuse
		if refusal:
			print(refusal)
			return 1
		new = args.setup or make.newest_setup()
		out = os.path.normpath(os.path.join(make.BUILD_ROOT, 'tests', 'ug_' + datetime.datetime.now().strftime('%m%d_%H%M%S')))
		os.makedirs(os.path.join(out, 'tmp'))
		M.SAFE_ROOT = out
		os.environ['TEMP'] = os.environ['TMP'] = os.path.join(out, 'tmp')
		os.environ.pop('TMPDIR', None)
		ctypes.WinDLL('kernel32').SetErrorMode(0x0001 | 0x0002 | 0x8000)
		m = M.Matrix(out)
		ctx = {'new': new, 'new_version': make.setup_version(new)}
		guarded = M.guarded_state()
		chosen = [s for s in args.only.split(',') if s] or list(SCENARIOS)
		print(f'uninstall gaps: {os.path.basename(new)} -> {out}', flush=True)
		dog = M.Watchdog([out, os.path.join(make.BUILD_ROOT, 'output')])
		L.user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
		dog.start()
		t_all = time.monotonic()
		for name in chosen:
			fn = SCENARIOS[name]
			m.scenario = name
			print(f'\n== {name}: {fn.__doc__.strip().splitlines()[0]}', flush=True)
			t = time.monotonic()
			shown, consoles = len(dog.seen), len(dog.consoles)
			try:
				fn(m, ctx)
			except Exception:  # noqa: BLE001
				m.step('ran to the end', False, error=traceback.format_exc()[-2500:])
			finally:
				kill_under(os.path.join(out, ''))  # anything still running from the run folder (the app, a stuck copy)
				M.ensure_clean(m, out)
				left = renamed_left(out)
				m.step('Anti: nothing left under a temporary name by the in-use check (*.fftcalculator-check-*)', not left,
				       left=left)
				m.step('Anti: nothing appeared on screen (watchdog)', len(dog.seen) == shown, windows=dog.seen[shown:])
				m.step('Anti: no console or Terminal window appeared', len(dog.consoles) == consoles,
				       windows=dog.consoles[consoles:])
				dog.hidden = []
				m.note(f'took {time.monotonic() - t:.0f} s')
				m.save(setup=new)
		m.scenario = 'guarded'
		g = M.guarded_state()
		m.step("Anti: Graham's archive, his data folder and the venv unchanged", g == guarded, before=guarded, after=g)
		m.save(setup=new, seconds=round(time.monotonic() - t_all, 1))
		n = sum(s['ok'] for s in m.steps)
		findings = [x for x in m.notes if 'finding' in x]
		print(f'\nuninstall gaps: {n} of {len(m.steps)} steps passed, {len(findings)} finding(s), '
		      f'{time.monotonic() - t_all:.0f} s; report: {os.path.join(out, "report.json")}')
		for x in findings:
			print('  FINDING ' + x['finding'])
		sess.results = ('gaps', new, m.steps, test_lock.matrix_scenario, os.path.join(out, 'report.json'))
		return 0 if n == len(m.steps) else 1
	finally:
		sess.finish()


if __name__ == '__main__':
	sys.exit(main(sys.argv[1:]))
