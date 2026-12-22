"""installer/make.py <target> in a slow vmlab VM: the installer check suites' time limits multiplied by FACTOR, nothing
else changed (no pass criterion, no step). Run by vm/installer_test.py `suite --slow FACTOR` with the harness Python.

  python -I -X utf8 slow_suite.py <repo> <factor> <make target> [make args...]

Why (2026-12-15): the suites' limits were set on Graham's PC. In the win11 VM (2 vCPUs, Defender scanning each of the
24,485 files) a silent install takes 400-600 s, and matrix.run_setup kills Setup after 300 s, so check-all failed its
baseline install with rc 'timeout' and every later scenario would have killed installs mid-copy. Scaled here:
  matrix.run_setup and matrix.kill_after_files (their default timeouts), make.run_uninstaller (its timeout),
  subprocess.Popen.wait / communicate (every subprocess limit, subprocess.run's too), and visible.py's window and
  wizard waits (Driver.wait/box/wizard, wait_on_page, app_window defaults).
Not scaled: a few fixed loops in the suites (e.g. matrix's 120 s wait for a third of the files to go in
uninstall_killed); a failure there in the VM is read with that in mind.
"""
import functools
import os
import subprocess
import sys


def scaled_defaults(fn, factor, names):
	"""fn with its default values for `names` multiplied by factor (keyword-only and positional defaults)."""
	code = fn.__code__
	args = code.co_varnames[:code.co_argcount]
	if fn.__defaults__:
		first = len(args) - len(fn.__defaults__)
		fn.__defaults__ = tuple(v * factor if args[first + i] in names and isinstance(v, (int, float)) else v
		                        for i, v in enumerate(fn.__defaults__))
	if fn.__kwdefaults__:
		fn.__kwdefaults__ = {k: (v * factor if k in names and isinstance(v, (int, float)) else v)
		                     for k, v in fn.__kwdefaults__.items()}


def main():
	repo, factor, argv = sys.argv[1], float(sys.argv[2]), sys.argv[3:]
	os.chdir(repo)
	sys.path.insert(0, os.path.join(repo, 'installer'))
	import make
	from checks import matrix, visible

	wait0, comm0 = subprocess.Popen.wait, subprocess.Popen.communicate

	def wait(self, timeout=None):
		return wait0(self, None if timeout is None else timeout * factor)

	def communicate(self, input=None, timeout=None):
		return comm0(self, input, None if timeout is None else timeout * factor)
	subprocess.Popen.wait, subprocess.Popen.communicate = wait, communicate

	run_unins0 = make.run_uninstaller

	@functools.wraps(run_unins0)
	def run_uninstaller(info, silent=False, timeout=1800, extra=()):
		return run_unins0(info, silent=silent, timeout=timeout * factor, extra=extra)
	make.run_uninstaller = run_uninstaller

	scaled_defaults(matrix.run_setup, factor, {'timeout'})
	scaled_defaults(matrix.kill_after_files, factor, {'timeout'})
	for fn in (visible.Driver.wait, visible.Driver.box, visible.Driver.wizard, visible.wait_on_page, visible.app_window):
		scaled_defaults(fn, factor, {'timeout'})
	print(f'slow_suite: every time limit x{factor:g} (run_setup {matrix.run_setup.__kwdefaults__["timeout"]:g} s)', flush=True)
	return make.main(argv)


if __name__ == '__main__':
	sys.exit(main())
