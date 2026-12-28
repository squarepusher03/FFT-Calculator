r"""The suite's two fences, in the test process and in every Python process it starts (FFT workers, the verifier,
the output explorer, a window driven in a subprocess): _site/sitecustomize.py installs this at interpreter start,
conftest installs it again in the runner's process (idempotent).

  1. Nothing is written inside the fenced folders (APPTEST_FENCE, os.pathsep between them; conftest fences the
     FFTCalculator install under test) but in the ones it allows (APPTEST_FENCE_ALLOW: the install's tmp\ and cache\,
     which the shipped launcher gives the app for its temporary files and library caches): an audit hook refuses every open for writing, mkdir, rename, replace, remove,
     rmdir, rmtree, chmod and SQLite connection there. Reading the app's files is fine. The install's own settings
     file (APPTEST_REAL_CONFIGS) is refused even for reading: a test that reaches it is not isolated.
  2. No network but loopback: socket connects to anything but 127.0.0.1 / ::1 / a Unix socket are refused, so a
     test can never reach CDAWeb or the SDC, although the VM has internet. The fake CDAWeb listens on 127.0.0.1.

Every child of this same interpreter is started through childboot.py, which installs this guard before the child's
own code runs (the installed Python's ._pth turns off site and PYTHONPATH, so nothing else reaches a child).

A refusal raises PermissionError where it happens and is also written to FFTCALCULATOR_TEST_GUARD_LOG, so a refusal
the app catches and swallows still fails the session (conftest reads the log at the end).

When FFTCALCULATOR_TEST_CDAWEB is set (http://127.0.0.1:<port>), the two CDAWeb listing URLs (cdaweb.ORIG_DATA and
post_verify_fetch.LIST_URL) are pointed at it as their modules load, so a subprocess the app starts (the verifier)
downloads from the fake too. Only test code here; the app's files are never changed.
"""
import os
import socket
import sys

_installed = False
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _norm(p):
	return os.path.normcase(os.path.realpath(p))


def _list(var):
	return [_norm(p) for p in os.environ.get(var, '').split(os.pathsep) if p]


_FENCE = []
_ALLOW = []           # inside a fenced folder but the app's own to write (the install's tmp\ and cache\)
_REAL_CONFIGS = []


def _record(what):
	log = os.environ.get('FFTCALCULATOR_TEST_GUARD_LOG')
	if log:
		try:
			with open(log, 'a', encoding='utf-8') as fh:
				fh.write(f'{os.getpid()} {what}\n')
		except OSError:
			pass


def _under(p, roots):
	return any(p == root or p.startswith(root.rstrip(os.sep) + os.sep) for root in roots)


def _bytecode(p):
	"""Python's own cache: <...>\\__pycache__\\<module>.cpython-312.pyc, the temporary file it writes first
	(<that>.<number>), or the __pycache__ folder itself. The installed Python ignores PYTHONDONTWRITEBYTECODE (its
	._pth makes it isolated) and tries to write one for every module Setup shipped without one. That is not the app
	writing into its install: it is still refused (Python takes a failed write silently, so the install stays as it
	was), but logged apart (FFTCALCULATOR_TEST_PYC_LOG) and reported as a note, not a failure."""
	parts = p.split(os.sep)
	return parts[-1] == '__pycache__' or (len(parts) > 1 and parts[-2] == '__pycache__' and '.pyc' in parts[-1])


def _inside(p):
	return _under(p, _FENCE) and not _under(p, _ALLOW)


def _refuse_pyc(p):
	log = os.environ.get('FFTCALCULATOR_TEST_PYC_LOG')
	if log:
		try:
			with open(log, 'a', encoding='utf-8') as fh:
				fh.write(p + '\n')
		except OSError:
			pass
	raise PermissionError(f'app_only_tests guard: bytecode in a fenced folder: {p}')


def _fenced(path, dir_fd=None):
	"""Whether path (relative to dir_fd when given: rmtree deletes by name inside an open folder) is fenced."""
	if isinstance(path, int) or path is None:
		return False
	try:
		p = os.fsdecode(path)
		if isinstance(dir_fd, int) and not os.path.isabs(p) and os.path.isdir('/proc/self/fd'):
			p = os.path.join(os.readlink(f'/proc/self/fd/{dir_fd}'), p)
		p = _norm(p)
	except (TypeError, ValueError, OSError):
		return False
	return _inside(p)


def _dir_fd(args, i):
	return args[i] if len(args) > i and isinstance(args[i], int) else None


def _refuse(what):
	_record(what)
	raise PermissionError(f'app_only_tests guard: {what}')


def _hook(event, args):
	if event == 'open':
		path, mode, flags = (tuple(args) + (None, None, None))[:3]
		if isinstance(path, int) or path is None:
			return
		try:
			p = _norm(os.fsdecode(path))
		except (TypeError, ValueError, OSError):
			return
		if p in _REAL_CONFIGS:
			_refuse(f'the real settings file was opened: {p}')
		writing = (isinstance(mode, str) and any(c in mode for c in 'wax+')) or \
		          (isinstance(flags, int) and flags & _WRITE_FLAGS and mode is None)
		if writing and _inside(p):
			if _bytecode(p):
				_refuse_pyc(p)
			_refuse(f'write in a fenced folder: {p} ({mode or flags})')
	elif event in ('os.remove', 'os.rmdir', 'shutil.rmtree'):           # (path, dir_fd)
		if args and _fenced(args[0], _dir_fd(args, 1)):
			_refuse(f'{event} in a fenced folder: {args[0]}')
	elif event == 'os.mkdir':                                            # (path, mode, dir_fd)
		if args and _fenced(args[0], _dir_fd(args, 2)):
			if _bytecode(_norm(os.fsdecode(args[0]))):
				_refuse_pyc(_norm(os.fsdecode(args[0])))
			_refuse(f'{event} in a fenced folder: {args[0]}')
	elif event in ('os.truncate', 'os.chmod', 'os.utime', 'os.symlink', 'os.link'):
		if args and _fenced(args[0]):
			_refuse(f'{event} in a fenced folder: {args[0]}')
	elif event in ('os.rename', 'os.replace'):                           # (src, dst, src_dir_fd, dst_dir_fd)
		if _fenced(args[0], _dir_fd(args, 2)) or _fenced(args[1], _dir_fd(args, 3)):
			_refuse(f'{event} in a fenced folder: {args[:2]}')
	elif event == 'sqlite3.connect':
		db = args[0] if args else None
		if isinstance(db, (str, bytes, os.PathLike)) and _fenced(db):
			_refuse(f'sqlite3.connect in a fenced folder: {db}')


def _loopback(address):
	if isinstance(address, (str, bytes)):          # AF_UNIX
		return True
	host = str(address[0]) if address else ''
	return host in ('127.0.0.1', '::1', 'localhost') or host.startswith('127.')


def _guard_sockets():
	connect, connect_ex = socket.socket.connect, socket.socket.connect_ex

	def guarded_connect(self, address):
		if self.family in (socket.AF_INET, socket.AF_INET6) and not _loopback(address):
			_refuse(f'network connection to {address}')
		return connect(self, address)

	def guarded_connect_ex(self, address):
		if self.family in (socket.AF_INET, socket.AF_INET6) and not _loopback(address):
			_refuse(f'network connection to {address}')
		return connect_ex(self, address)

	socket.socket.connect = guarded_connect
	socket.socket.connect_ex = guarded_connect_ex


class _Redirect:
	"""A meta-path finder that, after cdaweb or post_verify_fetch loads, points its listing URL at the fake."""
	TARGETS = {'cdaweb': 'ORIG_DATA', 'post_verify_fetch': 'LIST_URL'}

	def find_spec(self, name, path=None, target=None):
		if name not in self.TARGETS:
			return None
		for finder in sys.meta_path:
			if finder is self:
				continue
			spec = getattr(finder, 'find_spec', lambda *a: None)(name, path, target)
			if spec is not None:
				break
		else:
			return None
		loader = spec.loader
		attr = self.TARGETS[name]
		orig_exec = loader.exec_module

		def exec_module(module):
			orig_exec(module)
			setattr(module, attr, listing_url())

		loader.exec_module = exec_module
		return spec


BOOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'childboot.py')


def _same_python(exe):
	try:
		exe = os.path.normcase(os.path.abspath(os.fsdecode(exe)))
	except (TypeError, ValueError):
		return False
	me = os.path.normcase(os.path.abspath(sys.executable))
	return exe == me or (os.path.dirname(exe) == os.path.dirname(me) and
	                     os.path.basename(exe) in ('python.exe', 'pythonw.exe', 'python', 'python3'))


def boot_args(args):
	"""[python, flags..., what...] -> [python, flags..., childboot.py, what...]; anything else as it is."""
	if not isinstance(args, (list, tuple)) or not args or not _same_python(args[0]):
		return args
	args = [os.fsdecode(a) if isinstance(a, bytes) else a for a in args]
	i = 1
	while i < len(args) and isinstance(args[i], str) and args[i].startswith('-') and args[i] not in ('-c', '-m', '-'):
		i += 2 if args[i] in ('-X', '-W') else 1
	if i >= len(args) or args[i] == '-' or os.path.normcase(str(args[i])) == os.path.normcase(BOOT):
		return list(args)
	return list(args[:i]) + [BOOT] + list(args[i:])


def _guard_launches():
	import subprocess
	init = subprocess.Popen.__init__

	def guarded_init(self, args, *a, **k):
		if k.get('executable') is None:
			args = boot_args(args)
		init(self, args, *a, **k)

	subprocess.Popen.__init__ = guarded_init
	import multiprocessing.spawn as spawn
	get = spawn.get_command_line

	def guarded_command_line(**kwds):
		return boot_args(get(**kwds))

	spawn.get_command_line = guarded_command_line


def probe_write(folder):
	"""For the isolation tests (run in an FFT-style worker): what writing a file into folder gives."""
	try:
		with open(os.path.join(folder, 'worker_should_not_write.txt'), 'w'):
			pass
	except PermissionError:
		return 'refused'
	return 'written'


def listing_url(base=None):
	base = (base or os.environ.get('FFTCALCULATOR_TEST_CDAWEB', '')).rstrip('/')
	return base + '/WS/cdasr/1/dataviews/sp_phys/datasets/{ds}/orig_data/{t0},{t1}'


def install():
	"""Install the fences once per process (re-reading the fenced folders from the environment on every call);
	point the listing URLs at the fake whenever its address is known (conftest learns it after sitecustomize ran)."""
	global _installed
	_FENCE[:] = _list('APPTEST_FENCE')
	_ALLOW[:] = _list('APPTEST_FENCE_ALLOW')
	_REAL_CONFIGS[:] = _list('APPTEST_REAL_CONFIGS')
	if not _installed:
		_installed = True
		sys.addaudithook(_hook)
		_guard_sockets()
		_guard_launches()
	if os.environ.get('FFTCALCULATOR_TEST_CDAWEB'):
		if not any(isinstance(f, _Redirect) for f in sys.meta_path):
			sys.meta_path.insert(0, _Redirect())
		for name, attr in _Redirect.TARGETS.items():
			if name in sys.modules:
				setattr(sys.modules[name], attr, listing_url())
