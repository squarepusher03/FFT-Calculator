"""Every child Python of the suite starts through this file: python [flags] childboot.py <what it was asked to run>.

The installed Python has a python312._pth: sys.path is exactly the folders it lists (..\\app and the runtime's own),
`site` is never imported and PYTHONPATH is ignored, so no sitecustomize or environment variable can bring the guard
into a process the app starts (the FFT workers, the verifier, the output explorer, a window driven in a
subprocess). guard.install() therefore rewrites, in each suite process, every start of this same interpreter
(subprocess.Popen and multiprocessing's spawn command line) to go through here first.

This installs the guard, puts the suite's own folder at the END of sys.path (the app's modules and the standard
library come first, as without it), then runs the child exactly as the interpreter would have: `-c code`, `-m module`
or a script, with the same sys.argv and __name__ == '__main__'. The app's files are untouched."""
import os
import runpy
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))


def log_path(pid):
	"""The file a child's stderr and uncaught traceback go to (APPTEST_CHILD_LOGS), or None."""
	folder = os.environ.get('APPTEST_CHILD_LOGS')
	return os.path.join(folder, f'{pid}.log') if folder else None


class _Tee:
	"""The child's stderr, also kept in its log: the app starts some processes with stderr to DEVNULL, and a test
	that sees one exit non-zero needs to say why."""

	def __init__(self, stream, fh):
		self.stream, self.fh = stream, fh

	def write(self, text):
		try:
			self.fh.write(text)
			self.fh.flush()
		except (OSError, ValueError):
			pass
		return self.stream.write(text) if self.stream is not None else len(text)

	def flush(self):
		if self.stream is not None:
			self.stream.flush()

	def __getattr__(self, name):
		return getattr(self.stream, name)


def _open_log():
	path = log_path(os.getpid())
	if not path:
		return None
	try:
		os.makedirs(os.path.dirname(path), exist_ok=True)
		fh = open(path, 'a', encoding='utf-8')
	except OSError:
		return None
	fh.write(f'argv: {sys.argv[1:]!r}\n')
	fh.flush()
	sys.stderr = _Tee(sys.stderr, fh)
	return fh


def main():
	args = sys.argv[1:]
	if not args:
		raise SystemExit('childboot: nothing to run')
	if not sys.flags.safe_path and sys.path and os.path.normcase(sys.path[0]) == os.path.normcase(HERE):
		# a Python without the ._pth puts the script's folder first: the child's, not this one's
		sys.path[0] = '' if args[0] in ('-c', '-m') else os.path.dirname(os.path.abspath(args[0]))
	if HERE not in sys.path:
		sys.path.append(HERE)
	import guard
	guard.install()
	fh = _open_log()
	try:
		_run(args)
	except SystemExit as exc:
		if fh is not None and exc.code not in (None, 0):
			fh.write(f'exit: {exc.code!r}\n')
		raise
	except BaseException:
		if fh is not None:
			fh.write('uncaught:\n' + traceback.format_exc())
			fh.flush()
		raise


def _run(args):
	if args[0] == '-c':
		import types
		sys.argv = ['-c'] + args[2:]
		module = types.ModuleType('__main__')               # the child's __main__ is its code, not this file
		module.__builtins__ = __builtins__
		sys.modules['__main__'] = module
		exec(compile(args[1], '<string>', 'exec'), module.__dict__)   # noqa: S102 -- what python -c does
	elif args[0] == '-m':
		sys.argv = [args[1]] + args[2:]
		runpy.run_module(args[1], run_name='__main__', alter_sys=True)
	else:
		sys.argv = list(args)
		runpy.run_path(args[0], run_name='__main__')


if __name__ == '__main__':
	main()
