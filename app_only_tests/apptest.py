"""apptest: this suite's own test runner, standard library only.

The suite runs in the test VM on the Python that FFTCalculator's Setup installs, with only the packages Setup installs.
pytest is not one of them, so the suite brings its own runner: this file. It understands the part of pytest the suite
uses, under the same names:
  - fixtures (function or session scope, plain or yield, depending on each other), from conftest.py and the module;
  - the built-in fixtures tmp_path, monkeypatch and capsys;
  - apptest.mark.parametrize, apptest.mark.slow / .window, a module's `apptestmark`;
  - apptest.raises, apptest.importorskip, apptest.skip, apptest.fail.

    python apptest.py [--app DIR] [-k EXPR] [-m EXPR] [-x] [--report FILE] [--timeout S] [test_x.py[::name] ...]

--app is the folder holding the app's modules (the install's program\\app); the default is the folder above this one.
-k selects by name and -m by mark: words joined by and/or/not, e.g. -m "not slow". Each test's output is captured and
shown only when it fails. A test still running after --timeout seconds (default 900) has every thread's stack dumped
and the run ends, so a hang is a diagnosis, not a stall. Exit code: 0 when every test passed (and the conftest's
session checks found nothing), 1 otherwise, 2 for a usage error.
"""
import argparse
import faulthandler
import importlib
import inspect
import io
import itertools
import json
import os
import pathlib
import platform
import re
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
KNOWN_MARKS = {'slow', 'window', 'parametrize'}


# ---------------------------------------------------------------------------- the API the tests use

class Skipped(Exception):
	"""The test (or a fixture it needs) does not apply here."""


class Failed(AssertionError):
	"""apptest.fail()."""


def skip(reason=''):
	raise Skipped(reason)


def fail(reason=''):
	raise Failed(reason)


def importorskip(name):
	try:
		return importlib.import_module(name)
	except ImportError as exc:
		raise Skipped(f'{name} cannot be imported: {exc}')


def fixture(fn=None, *, scope='function'):
	if scope not in ('function', 'session'):
		raise ValueError(f'fixture scope {scope!r}: only function and session')

	def mark_it(f):
		f._apptest_fixture = scope
		return f
	return mark_it(fn) if fn is not None else mark_it


class Mark:
	def __init__(self, name, args=(), kwargs=None):
		self.name, self.args, self.kwargs = name, args, kwargs or {}

	def __call__(self, *args, **kwargs):
		"""@mark.slow and @mark.parametrize(names, values) both end here with the test function: a mark that has its
		arguments (or a bare mark given one function) decorates; a bare mark given arguments makes the mark."""
		if len(args) == 1 and not kwargs and inspect.isfunction(args[0]):
			fn = args[0]
			fn._apptest_marks = [self] + list(getattr(fn, '_apptest_marks', []))
			return fn
		if self.args or self.kwargs:
			raise TypeError(f'mark.{self.name}(...) decorates one test function, not {args!r}')
		return Mark(self.name, args, kwargs)

	def __repr__(self):
		return f'mark.{self.name}'


class _Marks:
	def __getattr__(self, name):
		if name not in KNOWN_MARKS:
			raise AttributeError(f'unknown mark {name!r} (known: {", ".join(sorted(KNOWN_MARKS))})')
		return Mark(name)


mark = _Marks()


class raises:
	"""with apptest.raises(Error, match='regex') as info: ...  (info.value is the exception)"""

	def __init__(self, expected, match=None):
		self.expected, self.match, self.value, self.type = expected, match, None, None

	def __enter__(self):
		return self

	def __exit__(self, kind, value, tb):
		if kind is None:
			raise Failed(f'did not raise {getattr(self.expected, "__name__", self.expected)}')
		if not issubclass(kind, self.expected):
			return False
		if self.match is not None and not re.search(self.match, str(value)):
			raise Failed(f'{kind.__name__}({str(value)!r}) does not match {self.match!r}')
		self.type, self.value = kind, value
		return True


_NOTSET = object()


class MonkeyPatch:
	def __init__(self):
		self._undo = []

	def setattr(self, target, name, value):
		old = target.__dict__.get(name, _NOTSET) if inspect.isclass(target) else getattr(target, name, _NOTSET)
		if old is _NOTSET and not hasattr(target, name):
			raise AttributeError(f'{target!r} has no attribute {name!r}')
		self._undo.append(('attr', target, name, old))
		setattr(target, name, value)

	def setitem(self, mapping, key, value):
		self._undo.append(('item', mapping, key, mapping.get(key, _NOTSET)))
		mapping[key] = value

	def setenv(self, name, value):
		self.setitem(os.environ, name, str(value))

	def delenv(self, name, raising=True):
		if name not in os.environ:
			if raising:
				raise KeyError(name)
			return
		self._undo.append(('item', os.environ, name, os.environ[name]))
		del os.environ[name]

	def undo(self):
		for kind, target, name, old in reversed(self._undo):
			if kind == 'attr':
				if old is _NOTSET:
					delattr(target, name)
				else:
					setattr(target, name, old)
			elif old is _NOTSET:
				target.pop(name, None)
			else:
				target[name] = old
		self._undo.clear()


class _Captured:
	def __init__(self, out, err):
		self.out, self.err = out, err


class CapSys:
	def __init__(self, capture):
		self._capture, self._seen = capture, (0, 0)

	def readouterr(self):
		out, err = self._capture.out.getvalue(), self._capture.err.getvalue()
		got = _Captured(out[self._seen[0]:], err[self._seen[1]:])
		self._seen = (len(out), len(err))
		return got


# ---------------------------------------------------------------------------- collecting

class Test:
	def __init__(self, module, fn, params, param_id, marks):
		self.module, self.fn, self.params, self.marks = module, fn, params, marks
		file = os.path.basename(module.__file__)
		self.id = f'{file}::{fn.__name__}' + (f'[{param_id}]' if param_id else '')
		self.mark_names = {m.name for m in marks}


def _ident(value, argname, i):
	if isinstance(value, (str, int, float, bool)) or value is None:
		text = str(value)
		return text if re.fullmatch(r'[\w.\-+:/\\ ]{1,40}', text) else f'{argname}{i}'
	return f'{argname}{i}'


def _expand(module, fn):
	marks = list(getattr(fn, '_apptest_marks', []))
	extra = getattr(module, 'apptestmark', [])
	marks += list(extra) if isinstance(extra, (list, tuple)) else [extra]
	sets = []
	for m in marks:
		if m.name != 'parametrize':
			continue
		names, values = m.args[0], m.args[1]
		names = [n.strip() for n in names.split(',')] if isinstance(names, str) else list(names)
		ids = m.kwargs.get('ids')
		rows = []
		for i, v in enumerate(values):
			v = tuple(v) if len(names) > 1 else (v,)
			pid = ids[i] if ids else '-'.join(_ident(x, n, i) for x, n in zip(v, names))
			rows.append((dict(zip(names, v)), str(pid)))
		sets.append(rows)
	plain = [m for m in marks if m.name != 'parametrize']
	if not sets:
		return [Test(module, fn, {}, '', plain)]
	tests = []
	for combo in itertools.product(*reversed(sets)):          # the decorator nearest the function varies fastest
		params, ids = {}, []
		for p, pid in combo:
			params.update(p)
			ids.append(pid)
		tests.append(Test(module, fn, params, '-'.join(ids), plain))
	return tests


def collect(paths, errors):
	"""[(module path, wanted test name or None)] -> [Test]; import errors go into errors."""
	tests = []
	for path, wanted in paths:
		name = os.path.splitext(os.path.basename(path))[0]
		try:
			module = importlib.import_module(name)
		except Skipped as exc:
			errors.append((os.path.basename(path), f'skipped at import: {exc}', 'skip'))
			continue
		except Exception:                                    # noqa: BLE001 -- reported, the rest still run
			errors.append((os.path.basename(path), traceback.format_exc(), 'error'))
			continue
		for attr, fn in vars(module).items():
			if attr.startswith('test_') and not inspect.isfunction(fn) and not inspect.ismodule(fn):
				errors.append((f'{os.path.basename(path)}::{attr}',          # never dropped without a word
				               f'{attr} is a {type(fn).__name__}, not a test function', 'error'))
				continue
			if attr.startswith('test_') and inspect.isfunction(fn) and fn.__module__ == module.__name__:
				if wanted and attr != wanted.split('[')[0]:
					continue
				for t in _expand(module, fn):
					if not wanted or '[' not in wanted or t.id.endswith('::' + wanted):
						tests.append(t)
	return tests


def _matches(expr, words, haystack=None):
	"""-k / -m: words joined by and, or, not and brackets. A -k word matches inside the test id (any case);
	a -m word is a mark name."""
	tokens = re.findall(r'\(|\)|[^\s()]+', expr)
	out = []
	for tok in tokens:
		if tok in ('and', 'or', 'not', '(', ')'):
			out.append(tok)
		elif haystack is not None:
			out.append(repr(tok.lower() in haystack.lower()))
		else:
			out.append(repr(tok in words))
	return bool(eval(' '.join(out) or 'True', {'__builtins__': {}}, {}))   # noqa: S307 -- our own command line


# ---------------------------------------------------------------------------- running

class Capture:
	def __init__(self):
		self.out, self.err = io.StringIO(), io.StringIO()

	def __enter__(self):
		self._saved = sys.stdout, sys.stderr
		sys.stdout, sys.stderr = self.out, self.err
		return self

	def __exit__(self, *exc):
		sys.stdout, sys.stderr = self._saved
		return False

	def text(self):
		out, err = self.out.getvalue(), self.err.getvalue()
		return (('--- stdout ---\n' + out) if out.strip() else '') + (('--- stderr ---\n' + err) if err.strip() else '')


class Session:
	def __init__(self, conftest, basetemp):
		self.conftest, self.basetemp = conftest, pathlib.Path(basetemp)
		self.session_values, self.session_teardown = {}, []
		self._tmp_names = {}

	def _fixtures(self, module):
		found = {}
		for source in (self.conftest, module):
			for name, fn in vars(source).items() if source else ():
				if inspect.isfunction(fn) and hasattr(fn, '_apptest_fixture'):
					found[name] = fn
		return found

	def _tmp_path(self, test):
		base = re.sub(r'[^\w]+', '_', test.fn.__name__.removeprefix('test_'))[:12]   # short: paths count on Windows
		n = self._tmp_names.get(base, 0)
		self._tmp_names[base] = n + 1
		p = self.basetemp / f'{base}{n}'
		p.mkdir(parents=True, exist_ok=False)
		return p

	def run(self, test, capture):
		fixtures = self._fixtures(test.module)
		values, teardown = dict(test.params), []
		resolving = []

		def get(name):
			if name in values:
				return values[name]
			if name in self.session_values:
				return self.session_values[name]
			if name == 'tmp_path':
				values[name] = self._tmp_path(test)
				return values[name]
			if name == 'monkeypatch':
				mp = MonkeyPatch()
				teardown.append(mp.undo)
				values[name] = mp
				return mp
			if name == 'capsys':
				values[name] = CapSys(capture)
				return values[name]
			if name not in fixtures:
				raise LookupError(f'{test.id} asks for fixture {name!r}, which does not exist')
			if name in resolving:
				raise LookupError(f'fixture loop: {" -> ".join(resolving + [name])}')
			fn = fixtures[name]
			resolving.append(name)
			args = {a: get(a) for a in inspect.signature(fn).parameters}
			resolving.pop()
			scope = fn._apptest_fixture
			result = fn(**args)
			if inspect.isgenerator(result):
				gen = result
				result = next(gen)

				def finish(gen=gen, name=name):
					try:
						next(gen)
					except StopIteration:
						return
					raise RuntimeError(f'fixture {name} yielded twice')
				(self.session_teardown if scope == 'session' else teardown).append(finish)
			(self.session_values if scope == 'session' else values)[name] = result
			return result

		outcome, detail = 'pass', ''
		try:
			args = {a: get(a) for a in inspect.signature(test.fn).parameters}
		except Skipped as exc:
			outcome, detail = 'skip', str(exc)
		except Exception:                                    # noqa: BLE001
			outcome, detail = 'error', 'in setup:\n' + _format(sys.exc_info())
		else:
			try:
				test.fn(**args)
			except Skipped as exc:
				outcome, detail = 'skip', str(exc)
			except Exception:                                # noqa: BLE001 -- AssertionError and everything else
				outcome, detail = 'fail', _format(sys.exc_info())
		for fn in reversed(teardown):
			try:
				fn()
			except Exception:                                # noqa: BLE001
				if outcome == 'pass':
					outcome = 'error'
				detail += '\nin teardown:\n' + _format(sys.exc_info())
		return outcome, detail

	def close(self):
		problems = []
		for fn in reversed(self.session_teardown):
			try:
				fn()
			except Exception:                                # noqa: BLE001
				problems.append('session fixture teardown:\n' + _format(sys.exc_info()))
		return problems


def _format(exc_info):
	"""The traceback, and for an assertion the failing line's locals (the runner has no assert rewriting)."""
	kind, value, tb = exc_info
	text = ''.join(traceback.format_exception(kind, value, tb))
	if isinstance(value, AssertionError):
		frames = [f for f, _ in traceback.walk_tb(tb)]
		mine = [f for f in frames if os.path.dirname(os.path.abspath(f.f_code.co_filename)) == HERE] or frames
		frame = mine[-1]
		lines = []
		for k, v in frame.f_locals.items():
			if k.startswith('__'):
				continue
			try:
				r = repr(v)
			except Exception:                                # noqa: BLE001
				r = f'<{type(v).__name__}>'
			lines.append(f'    {k} = {r[:400]}{"..." if len(r) > 400 else ""}')
		if lines:
			text += f'locals of {frame.f_code.co_name}:\n' + '\n'.join(lines) + '\n'
	return text


# ---------------------------------------------------------------------------- the command line

def _paths(args):
	if not args:
		return [(p, None) for p in sorted(str(x) for x in pathlib.Path(HERE).glob('test_*.py'))]
	out = []
	for a in args:
		file, _sep, name = a.partition('::')
		path = file if os.path.isabs(file) else os.path.join(HERE, os.path.basename(file))
		if not os.path.isfile(path):
			raise SystemExit(f'apptest: no test file {a}')
		out.append((path, name or None))
	return out


def main(argv):
	ap = argparse.ArgumentParser(prog='apptest', description=__doc__.split('\n\n')[0])
	ap.add_argument('tests', nargs='*')
	ap.add_argument('--app', default=os.path.dirname(HERE), help="the folder holding the app's modules")
	ap.add_argument('-k', default='')
	ap.add_argument('-m', default='')
	ap.add_argument('-x', action='store_true', help='stop at the first failure')
	ap.add_argument('--report', help='write the results here as JSON')
	ap.add_argument('--timeout', type=float, default=900.0)
	a = ap.parse_args(argv)
	app = os.path.abspath(a.app)
	if not os.path.isfile(os.path.join(app, 'event_window.py')):
		print(f'apptest: no app in {app} (event_window.py missing)', file=sys.stderr)
		return 2
	os.environ['APPTEST_APP'] = app
	sys.dont_write_bytecode = True
	for p in (app, HERE):
		if p in sys.path:
			sys.path.remove(p)
		sys.path.insert(0, p)
	sys.modules.setdefault('apptest', sys.modules[__name__])         # `import apptest` gets this very module
	t0 = time.monotonic()
	conftest = importlib.import_module('conftest')                   # sets up the session before any app import
	header = conftest.report_header()
	for line in header:
		print(line)
	errors = []
	tests = collect(_paths(a.tests), errors)
	if a.k:
		tests = [t for t in tests if _matches(a.k, None, haystack=t.id)]
	if a.m:
		tests = [t for t in tests if _matches(a.m, t.mark_names)]
	print(f'collected {len(tests)} test(s)' + (f', {len(errors)} file(s) failed to import' if errors else ''))
	session = Session(conftest, conftest.BASETEMP)
	results, counts = [], {'pass': 0, 'fail': 0, 'error': 0, 'skip': 0}
	for file, text, kind in errors:
		counts[kind] += 1
		results.append({'id': file, 'outcome': kind, 'seconds': 0, 'detail': text})
		print(f'{kind.upper():5} {file}\n{text}')
	stopped = False
	for test in tests:
		start = time.monotonic()
		faulthandler.dump_traceback_later(a.timeout, exit=True, file=sys.__stderr__)
		with Capture() as cap:
			outcome, detail = session.run(test, cap)
		faulthandler.cancel_dump_traceback_later()
		took = time.monotonic() - start
		counts[outcome] += 1
		results.append({'id': test.id, 'outcome': outcome, 'seconds': round(took, 3), 'detail': detail,
		                'output': cap.text() if outcome in ('fail', 'error') else ''})
		print(f'{outcome.upper():5} {test.id}  ({took:.2f} s)' + (f'  {detail}' if outcome == 'skip' else ''), flush=True)
		if outcome in ('fail', 'error'):
			print(detail + cap.text(), flush=True)
			if a.x:
				stopped = True
				break
	problems = session.close() + conftest.session_finish()
	total = time.monotonic() - t0
	for p in problems:
		print(p)
	words = {'pass': 'passed', 'fail': 'failed', 'error': 'error(s)', 'skip': 'skipped'}
	summary = ', '.join(f'{n} {words[k]}' for k, n in counts.items() if n)
	ok = counts['fail'] == counts['error'] == 0 and not problems
	print(f'{"=" * 20} {summary or "no tests"} in {total:.1f} s{" (stopped at the first failure)" if stopped else ""}'
	      f'{"" if ok else "  FAILED"}')
	if a.report:
		with open(a.report, 'w', encoding='utf-8') as fh:
			json.dump({'header': header, 'python': sys.executable, 'platform': platform.platform(), 'counts': counts,
			           'seconds': round(total, 1), 'ok': ok, 'session_problems': problems, 'results': results},
			          fh, indent=1)
	return 0 if ok else 1


if __name__ == '__main__':
	sys.exit(main(sys.argv[1:]))
