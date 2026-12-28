"""app_log, the app's log: off by default, one file a day, where it goes, what an entry looks like, exceptions, the
settings it reads and that it never raises."""
import datetime
import os
import re

import apptest

import app_config
import app_log
import conftest

STAMP = r'2026-12-28 14:02:11\.123'
DAY = 'fftcalculator-2026-12-28.log'


class Clock:
	"""app_log's clock, set by the test: 2026-12-28 14:02:11.123 until moved."""
	def __init__(self):
		self.now = datetime.datetime(2026, 12, 28, 14, 2, 11, 123000)

	def __call__(self):
		return self.now


@apptest.fixture
def clock(monkeypatch):
	c = Clock()
	monkeypatch.setattr(app_log, '_now', c)
	return c


@apptest.fixture
def log_dir(tmp_path, clock):
	"""The log on, in a folder of the test's own (not made yet), on 2026-12-28; off again, as the settings have it,
	afterwards."""
	folder = os.path.join(str(tmp_path), 'logs here')
	app_log.configure(True, folder)
	yield folder
	app_log.configure()


def _text(folder, name=DAY):
	"""A log file's text, its line ends as '\\n' (it is written in text mode: '\\r\\n' on Windows)."""
	with open(os.path.join(folder, name), 'rb') as fh:
		return fh.read().decode('utf-8').replace(os.linesep, '\n')


def test_off_by_default_writes_nothing_and_makes_no_folder():
	assert app_config.DEFAULTS['log'] == {'enabled': False, 'folder': ''}
	app_log.configure()
	assert app_log.log('nothing') is None
	assert app_log.exception(ValueError('nothing'), 'nothing') is None
	assert not os.path.exists(app_log.default_folder())


def test_default_folder_is_logs_beside_the_settings_file(clock):
	app_log.configure()
	want = os.path.join(os.path.dirname(conftest.CONFIG), 'logs', DAY)
	assert os.path.normcase(app_log.path()) == os.path.normcase(want)


def test_the_settings_file_turns_it_on(settings, tmp_path, clock):
	folder = os.path.join(str(tmp_path), 'chosen')
	settings.update('log', {'enabled': True, 'folder': folder})
	try:
		app_log.configure()
		written = app_log.log('from the settings')
		assert os.path.normcase(written) == os.path.normcase(os.path.join(folder, DAY))
		settings.update('log', {'enabled': True, 'folder': ''})
		app_log.configure()
		assert os.path.normcase(app_log.path()) == os.path.normcase(
			os.path.join(app_log.default_folder(), DAY))
	finally:
		settings.update('log', {'enabled': False, 'folder': ''})
		app_log.configure()
	assert _text(folder).rstrip('\n').endswith('  from the settings')


def test_first_entry_makes_the_folder_and_the_file_stays_open(log_dir):
	assert not os.path.exists(log_dir)
	assert app_log.log('one') == os.path.join(log_dir, DAY)
	held = app_log._file
	assert _text(log_dir).rstrip('\n').endswith('  one'), 'each entry is on disk when log() returns'
	app_log.log('two')
	assert app_log._file is held and not held.closed, 'one open file for every entry'


def test_a_day_s_file_is_named_by_its_date():
	assert app_log.file_name(datetime.date(2026, 1, 5)) == 'fftcalculator-2026-01-05.log'
	assert app_log.file_name(datetime.datetime(2026, 12, 31, 23, 59, 59)) == 'fftcalculator-2026-12-31.log'


def test_the_day_s_file_is_added_to_when_it_is_there_already(log_dir):
	os.makedirs(log_dir)
	with open(os.path.join(log_dir, DAY), 'w', encoding='utf-8') as fh:
		fh.write('earlier today\n')
	app_log.log('later')
	lines = _text(log_dir).splitlines()
	assert lines[0] == 'earlier today' and lines[1].endswith('  later') and len(lines) == 2


def test_an_entry_after_midnight_goes_to_the_next_day_s_file(log_dir, clock):
	clock.now = datetime.datetime(2026, 12, 28, 23, 59, 59, 999000)
	app_log.log('before midnight')
	old = app_log._file
	clock.now = datetime.datetime(2026, 12, 29, 0, 0, 0, 1000)
	assert app_log.log('after midnight') == os.path.join(log_dir, 'fftcalculator-2026-12-29.log')
	assert old.closed, 'the old day\'s file is let go'
	assert _text(log_dir).splitlines() == ['2026-12-28 23:59:59.999  before midnight']
	assert _text(log_dir, 'fftcalculator-2026-12-29.log').splitlines() == ['2026-12-29 00:00:00.001  after midnight']
	assert sorted(os.listdir(log_dir)) == [DAY, 'fftcalculator-2026-12-29.log']


def test_lines_end_as_the_platform_ends_them(log_dir):
	app_log.log('line-end', 'a\nb')
	with open(os.path.join(log_dir, DAY), 'rb') as fh:
		raw = fh.read()
	sep = os.linesep.encode()
	assert raw.endswith(b'  line-end a' + sep + b'    b' + sep), raw


def test_entry_is_stamp_text_then_named_values(log_dir, capsys):
	app_log.log('entry-shape', 1, 2.5, path='C:\\a b', size=3)
	assert re.fullmatch(STAMP + r'  entry-shape 1 2\.5  path=C:\\a b size=3\n', _text(log_dir)), _text(log_dir)
	assert capsys.readouterr().out == '', 'the log must not print to the window'


def test_sep_and_print_keywords(log_dir):
	app_log.log('sep', 'a', 'b', sep='|')
	app_log.log('print-keywords', end='', flush=True, file=None)
	lines = _text(log_dir).splitlines()
	assert lines[0].endswith('  sep|a|b') and lines[1].endswith('  print-keywords')
	assert 'end=' not in lines[1] and 'flush=' not in lines[1] and 'file=' not in lines[1]


def test_further_lines_of_the_text_are_indented(log_dir):
	app_log.log('first line\nsecond line\nthird line', k='v')
	lines = _text(log_dir).splitlines()
	assert lines[0].endswith('  first line  k=v')
	assert lines[1:] == ['    second line', '    third line']


def test_exception_writes_its_traceback_type_and_message(log_dir):
	try:
		raise ValueError("Variable name 'x' not found.")
	except ValueError as exc:
		app_log.exception(exc, 'while checking', 'f.cdf', attempt='1/5')
	lines = _text(log_dir).splitlines()
	assert lines[0].endswith('  while checking f.cdf  attempt=1/5')
	assert lines[1] == '    Traceback (most recent call last):'
	assert lines[-1] == "    ValueError: Variable name 'x' not found."
	assert all(line.startswith('    ') for line in lines[1:])


def test_exception_without_traceback_or_from_a_string(log_dir):
	app_log.exception(KeyError('k'), 'no-traceback')                 # never raised: it has no traceback
	app_log.exception(OSError('disk'), 'switched off', traceback=False)
	app_log.exception("ValueError: Variable name 'y' not found.", 'from a string')
	lines = _text(log_dir).splitlines()
	assert lines[0].endswith('  no-traceback') and lines[1] == "    KeyError: 'k'"
	assert lines[2].endswith('  switched off') and lines[3] == '    OSError: disk'
	assert lines[4].endswith('  from a string') and lines[5] == "    ValueError: Variable name 'y' not found."
	assert len(lines) == 6


def test_non_ascii_text_is_written_as_utf8(log_dir):
	app_log.log('名前 Zoë', where='数据')
	assert _text(log_dir).rstrip('\n').endswith('  名前 Zoë  where=数据')


def test_a_new_folder_closes_the_old_file(log_dir, tmp_path):
	app_log.log('old')
	old = app_log._file
	other = os.path.join(str(tmp_path), 'other')
	app_log.configure(True, other)
	assert old.closed
	app_log.log('new')
	assert _text(other).rstrip('\n').endswith('  new') and 'new' not in _text(log_dir)


def test_a_log_that_cannot_be_written_drops_entries_warns_once_and_does_not_raise(tmp_path, capsys, clock):
	blocker = os.path.join(str(tmp_path), 'a file')
	with open(blocker, 'w') as fh:
		fh.write('x')
	app_log.configure(True, os.path.join(blocker, 'logs'))          # a folder under a file cannot be made
	try:
		assert app_log.log('dropped') is None
		assert app_log.exception(ValueError('dropped'), 'dropped') is None
	finally:
		app_log.configure()
	out = capsys.readouterr().out
	assert out.count('The log cannot be written in') == 1, out
