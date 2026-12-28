"""The app's log, one file a day, off unless the Settings tab turns it on.

The window's log pane is what the user reads. This file is for what the user need not read but someone finding out
why something happened does: an exception's type, message and traceback, and the values a decision was made from.

    import app_log
    app_log.log('Bad CDF, deleting:', name)                   # as print(): the values joined by sep
    app_log.log('Bad CDF, deleting', path=cdf_path, size=n)   # named values, written key=value after the text
    app_log.exception(exc, 'check_cdfs rejected', name)       # the exception's type, message and traceback
    app_log.exception("ValueError: Variable 'x' not found.")  # or a string taken from an exception, as it is

log() takes what print() takes (end, file and flush are accepted and ignored), so it can stand in for the log=print
callables the app hands around (error and traceback are the two names a value cannot have). An entry is the local
time to the millisecond, the text, the named values; the text's further lines and an exception's lines follow,
indented:

    2026-12-28 14:02:11.123  Bad CDF, deleting: x.cdf (attempt 1/5)  size=26903241 missing=mms4_edp_dce_gse_brst_l2
        ValueError: Variable name 'mms4_edp_dce_gse_brst_l2' not found.

Settings (app_config, section log): enabled (default off) and folder ('' = default_folder(): logs beside the
settings file, so <install>\\logs). They are read at the first entry; configure() changes them in this process at
once (the Settings tab calls it). Each day has its own file, fftcalculator-YYYY-MM-DD.log (the local date): the day's
first entry makes it, or adds to it when it is there already, and an entry after midnight goes to the next day's.
Off, log() costs one comparison. On, the day's file is kept open, and each entry is one write and one flush, about
what a print costs. Writing never raises: a folder that cannot be made or written drops the entries until
configure() is called again, with one warning printed. The FFT workers write nothing to it; two processes that both
have it on (the window and download.py, say) append to the same day's file, and on Windows their entries may then
interleave.

Only stdlib here, besides app_config (stdlib too).
"""
import datetime
import os
import threading
import traceback as _traceback

import app_config

_lock = threading.Lock()
_enabled = None     # None until the settings are read
_folder = ''
_file = None        # the open log file, from the first entry on
_day = None         # the day _file is for
_now = datetime.datetime.now     # the clock: the entries' times and the file's day
_broken = False     # the folder could not be written: entries are dropped until configure()


def default_folder():
	"""logs beside the settings file: <install>\\logs in an installed app."""
	return os.path.join(os.path.dirname(os.path.abspath(app_config.path())), 'logs')


def settings(cfg=None):
	"""(enabled, folder) as the settings file has them; its folder '' is default_folder()."""
	section = (cfg or app_config.load()).get('log') or {}
	chosen = str(section.get('folder') or '')
	return bool(section.get('enabled')), (app_config.native_path(chosen) if chosen else default_folder())


def configure(enabled=None, folder=None):
	"""Turn the log on or off and set its folder in this process, from the next entry on; None takes the settings
	file's value. The open file is closed."""
	global _enabled, _folder, _file, _broken
	if enabled is None or folder is None:
		saved_enabled, saved_folder = settings()
		enabled = saved_enabled if enabled is None else enabled
		folder = saved_folder if folder is None else folder
	with _lock:
		if _file is not None:
			_file.close()
			_file = None
		_enabled, _folder, _broken = bool(enabled), folder, False


def file_name(day=None):
	"""The log file of a day, today when none is given: fftcalculator-YYYY-MM-DD.log."""
	return f'fftcalculator-{day or _now():%Y-%m-%d}.log'


def path():
	"""Today's log file in the log folder."""
	if _enabled is None:
		configure()
	return os.path.join(_folder, file_name())


def log(*values, sep=' ', end=None, file=None, flush=False, error=None, traceback=True, **fields):
	"""Write one entry: the values joined as print() joins them, then the named values, then, when error is given,
	what exception() writes. The file's path, or None when the log is off or the entry was dropped."""
	if not _enabled:
		if _enabled is not None:
			return None
		configure()
		if not _enabled:
			return None
	detail = ''
	if isinstance(error, BaseException):
		detail = ''.join(_traceback.format_exception(type(error), error, error.__traceback__) if traceback
		                 else _traceback.format_exception_only(type(error), error))
	elif error is not None:
		detail = str(error)
	return _write(sep.join(map(str, values)), fields, detail)


def exception(error, *values, sep=' ', traceback=True, **fields):
	"""Write one entry about an exception: the values and named values as log() writes them, then the exception's
	traceback (when traceback is true and it has one) and its type and message. error may be a string, written as
	it is. The file's path, or None."""
	return log(*values, sep=sep, error=error, traceback=traceback, **fields)


def _write(text, fields, detail):
	global _file, _day, _broken
	now = _now()
	head, *more = text.split('\n')
	entry = now.isoformat(' ', 'milliseconds') + '  ' + head
	if fields:
		entry += '  ' + ' '.join(f'{key}={value}' for key, value in fields.items())
	entry += '\n' + ''.join(f'    {line}\n' for line in more + detail.splitlines())
	with _lock:
		if not _enabled or _broken:       # switched off, or the folder failed, since log() looked
			return None
		try:
			if _file is None or _day != now.date():         # the first entry, or the first of a new day
				if _file is not None:
					_file.close()
					_file = None
				os.makedirs(_folder, exist_ok=True)
				_file = open(os.path.join(_folder, file_name(now)), 'a', encoding='utf-8', errors='backslashreplace')
				_day = now.date()
			_file.write(entry)
			_file.flush()
			return _file.name
		except Exception as exc:      # noqa: BLE001 -- a log that cannot be written must not stop the work
			if _file is not None:
				try:
					_file.close()
				except Exception:     # noqa: BLE001
					pass
				_file = None
			_broken, reason = True, exc
	print(f'The log cannot be written in {_folder} ({reason}); its entries are dropped.')
	return None
