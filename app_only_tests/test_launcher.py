"""Starting the app: event_ui.py imports nothing heavy at the top (every FFT worker re-imports the script that
started the program), and the one lock (instance_lock: a named Windows mutex) lets exactly one FFTCalculator program
change its files at a time. A program is all its processes: what a holder starts shares its lock. Off Windows the
lock is a no-op, so the lock tests run only on Windows (the VM)."""
import os
import subprocess
import sys
import time
import uuid

import apptest

import conftest
import instance_lock

windows_only = os.name == 'nt'


def _env(**extra):
	"""An environment for a separate program: FFTCALCULATOR_LOCK left out, so it does not share our lock."""
	env = {k: v for k, v in os.environ.items() if k != instance_lock.ENV}
	env.update(extra)
	return env


def _python(code, env=None, timeout=120):
	out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=env or os.environ,
	                     cwd=conftest.ROOT, timeout=timeout)
	assert out.returncode == 0, out.stderr
	return out.stdout.strip().splitlines()[-1]


_HOLD = '''
import os, subprocess, sys
import instance_lock
instance_lock.NAME = {name!r}
print('held' if instance_lock.take() else 'refused', flush=True)
for line in sys.stdin:
    line = line.strip()
    if line == 'child':                    # a process this program starts: it shares the lock
        code = "import instance_lock; instance_lock.NAME = %r; print(instance_lock.take())" % instance_lock.NAME
        print(subprocess.run([sys.executable, '-c', code], capture_output=True, text=True).stdout.strip(), flush=True)
    elif line == 'quit':
        break
'''


def _holder(name):
	p = subprocess.Popen([sys.executable, '-c', _HOLD.format(name=name)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
	                     stderr=subprocess.PIPE, text=True, env=_env(), cwd=conftest.ROOT)
	return p, p.stdout.readline().strip()


def _try(name):
	return _python(f'import instance_lock; instance_lock.NAME = {name!r}; print(instance_lock.take())', env=_env())


def test_importing_the_launcher_imports_neither_qt_nor_the_pipeline():
	assert _python('import sys, event_ui; print(sorted(m for m in ("PyQt5", "event_window", "event_export", '
	               '"ffttest", "numpy") if m in sys.modules))') == '[]'


def test_the_programs_the_window_starts_take_the_lock_too():
	for name in ('event_ui.py', 'output_explorer.py', 'post_verify.py'):
		with open(os.path.join(conftest.PROJECT, name), encoding='utf-8') as fh:
			assert 'instance_lock.take_or_exit' in fh.read(), name


def test_one_program_at_a_time():
	if not windows_only:
		apptest.skip('the lock is a Windows mutex')
	name = f'apptest-lock-{uuid.uuid4().hex}'
	a, said = _holder(name)
	try:
		assert said == 'held'
		assert _try(name) == 'False', 'a second program is refused while the first runs'
		a.stdin.write('child\n')
		a.stdin.flush()
		assert a.stdout.readline().strip() == 'True', 'a process the holder starts shares its lock'
	finally:
		a.stdin.write('quit\n')
		a.stdin.flush()
		a.wait(30)
	assert _try(name) == 'True', 'free again once the holder has ended'


def test_a_killed_holder_leaves_no_lock_behind():
	if not windows_only:
		apptest.skip('the lock is a Windows mutex')
	name = f'apptest-lock-{uuid.uuid4().hex}'
	a, said = _holder(name)
	assert said == 'held'
	a.kill()
	a.wait(30)
	assert _try(name) == 'True'


def test_the_app_refuses_to_start_while_another_program_holds_the_lock():
	"""The real lock and the real start: event_ui.py, as a separate program, while another one holds the lock."""
	if not windows_only:
		apptest.skip('the lock is a Windows mutex')
	a = None
	if instance_lock._handle is None:              # this process does not hold it (yet): a holder of our own
		a, said = _holder(instance_lock.NAME)
		if said != 'held':
			a.kill()
			apptest.fail(f'the real lock is held by something else in the VM ({said})')
	try:
		t0 = time.monotonic()
		out = subprocess.run([sys.executable, os.path.join(conftest.PROJECT, 'event_ui.py')], capture_output=True,
		                     text=True, env=_env(), cwd=conftest.ROOT, timeout=120)
		took = time.monotonic() - t0
	finally:
		if a is not None:
			a.stdin.write('quit\n')
			a.stdin.flush()
			a.wait(30)
	assert out.returncode == instance_lock.BUSY_EXIT, (out.returncode, out.stderr[-2000:])
	assert 'Another FFTCalculator program is running' in out.stderr
	assert took < 60, f'a refused start ends at once, not after {took:.0f} s'
