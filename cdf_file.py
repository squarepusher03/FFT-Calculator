"""CDF files read through cdflib, a pure-Python reader, so any path Windows can hold works, CJK included.

Why (2026-12-14): spacepy's pycdf hands the path to NASA's CDF C library as UTF-8 bytes, and the library opens it
through the Windows ANSI code page. A folder name outside that code page (Setup's default folder under a user
called 张伟, and even "Zoë", whose UTF-8 bytes cp1252 reads as two other characters) made every CDF "not found":
the vmlab dry run's app deleted every download as corrupt and found nothing. Graham: "If it needs to deal with the
crazy CJK characters, just use cdflib, but mind the size of the format they give you and possible changes in bit
width per field."

What the app used of pycdf, and nothing more:

    with open_cdf(path) as cdf:
        len(cdf[name]); cdf[name][...]; cdf[name][a:b]; cdf[name][i]        values as pycdf gives them
        cdf.raw_var(name)[...]                                               raw values

Sizes and widths are kept as pycdf gave them, checked variable by variable on real B, E, FGM and schb files
(_wsl_scratch/cdflib_parity_venv.py): every array in native byte order with pycdf's dtype (REAL4/FLOAT float32,
UINT1 uint8, TT2000 int64 raw), shape (records, *dims) even for one record, an integer index giving the record
itself. A TT2000 variable gives datetime.datetime objects, made exactly as pycdf.lib.tt2000_to_datetime makes them
(tt2000_to_datetime below); raw, the int64 TT2000. A CHAR variable gives str ('<U<n>'); raw, bytes ('S<n>').

Validation: with validation on (the default, as it was the C library's), opening a CDF that carries an MD5
checksum verifies it, as the C library did (both reject a file with one bit flipped: 2026-12-14). The mode is
per process, switched by cdf_validation.validation() and acquisition.skip_validation_on_open(), as before.
open_cdf(path, validate=...) overrides it for one open.

The file is closed when the `with` block ends and when the open fails, so a CDF found bad can be deleted at once
on Windows (cdflib itself closes only when its object is collected).
"""
import datetime
import hashlib
import os

import cdflib
import numpy as np

TT2000_FILL = np.iinfo(np.int64).min

# pycdf's dtypes for the CDF types; a variable with no records still answers with these.
_DTYPES = {'CDF_BYTE': np.int8, 'CDF_INT1': np.int8, 'CDF_UINT1': np.uint8, 'CDF_INT2': np.int16,
           'CDF_UINT2': np.uint16, 'CDF_INT4': np.int32, 'CDF_UINT4': np.uint32, 'CDF_INT8': np.int64,
           'CDF_REAL4': np.float32, 'CDF_FLOAT': np.float32, 'CDF_REAL8': np.float64, 'CDF_DOUBLE': np.float64,
           'CDF_TIME_TT2000': np.int64, 'CDF_EPOCH': np.float64}

_validate = True          # the C library's default: validate on open


def set_validate(on):
	"""Validation on open for this process, on or off; the previous setting."""
	global _validate
	previous, _validate = _validate, bool(on)
	return previous


def get_validate():
	return _validate


class CdfError(OSError):
	"""A CDF that cannot be opened or read."""


def _md5_ok(path):
	"""cdflib's own test, on a handle this function closes: the MD5 of everything but the last 16 bytes equals
	the last 16 bytes."""
	md5 = hashlib.md5()
	with open(path, 'rb') as fh:
		fh.seek(-16, os.SEEK_END)
		remaining = fh.tell()
		stored = fh.read(16)
		fh.seek(0)
		while remaining > 0:
			block = fh.read(min(1 << 20, remaining))
			if not block:
				return False
			md5.update(block)
			remaining -= len(block)
	return md5.digest() == stored


def open_cdf(path, validate=None):
	return CdfFile(path, validate)


def _char_as_bytes(read_data):
	"""cdflib's _read_data, except that a CHAR variable of one string per record comes back as its bytes ('S<n>'),
	what pycdf's raw read gave. cdflib decodes such a variable string by string in a Python loop: 0.39 s for
	SCM's 1M quality flags, plus 0.2 s back to bytes, where pycdf's raw read took 9 ms (measured 2026-12-14). Any
	other CHAR shape, and every other type, goes through cdflib's own code."""
	def wrapped(byte_stream, data_type, num_recs, num_elems, dimensions=None):
		if data_type in (51, 52) and dimensions is not None and len(dimensions) == 0:
			return np.frombuffer(byte_stream, dtype=f'S{num_elems}', count=num_recs)
		return read_data(byte_stream, data_type, num_recs, num_elems, dimensions)
	return wrapped


class CdfFile:
	def __init__(self, path, validate=None):
		self.path = os.fspath(path)
		failure = None
		try:
			self._c = cdflib.CDF(self.path, validate=False)
		except Exception as exc:              # noqa: BLE001 -- re-raised below, once cdflib's handle is gone
			failure = f'{type(exc).__name__}: {exc}'
		if failure is not None:
			# The half-made cdflib object (and its open file) went with the exception's traceback above; the
			# error raised here holds neither, so the caller can delete the file straight away.
			raise CdfError(f'cannot open {os.path.basename(self.path)}: {failure}')
		self._c._read_data = _char_as_bytes(self._c._read_data)     # cdflib 1.3.6 (pinned): see _char_as_bytes
		self._info = {}
		try:
			if (_validate if validate is None else validate) and self._c.cdf_info().Checksum:
				if not _md5_ok(self.path):
					raise CdfError(f'{os.path.basename(self.path)} fails its MD5 checksum')
		except BaseException:
			self.close()
			raise

	def close(self):
		f = getattr(getattr(self, '_c', None), '_f', None)
		if f is not None and hasattr(f, 'close'):
			f.close()

	def __enter__(self):
		return self

	def __exit__(self, *exc):
		self.close()

	def keys(self):
		info = self._c.cdf_info()
		return list(info.zVariables) + list(info.rVariables)

	def __contains__(self, name):
		return name in self.keys()

	def __getitem__(self, name):
		return Var(self, name, raw=False)

	def raw_var(self, name):
		return Var(self, name, raw=True)

	def _inq(self, name):
		if name not in self._info:
			self._info[name] = self._c.varinq(name)
		return self._info[name]


class Var:
	"""One variable: len() and reads by [...], [a:b] (unit step) or [i]."""

	def __init__(self, cdf, name, raw):
		self._cdf, self.name, self._raw = cdf, name, raw
		vi = cdf._inq(name)
		self._type = vi.Data_Type_Description
		self._dims = tuple(int(d) for d in (vi.Dim_Sizes or ()))
		self._elems = int(vi.Num_Elements or 1)
		self._n = int(vi.Last_Rec) + 1

	def __len__(self):
		return self._n

	def __getitem__(self, key):
		n = self._n
		if key is Ellipsis:
			lo, hi, one = 0, n, False
		elif isinstance(key, slice):
			lo, hi, step = key.indices(n)
			if step != 1:
				raise ValueError('only unit-step slices are supported')
			hi, one = max(lo, hi), False
		elif isinstance(key, (int, np.integer)):
			i = int(key) + (n if key < 0 else 0)
			if not 0 <= i < n:
				raise IndexError(f'record {key} of {n} in {self.name}')
			lo, hi, one = i, i + 1, True
		else:
			raise TypeError(f'unsupported index {key!r}')
		a = self._convert(self._read(lo, hi))
		if not one:
			return a
		r = a[0]
		return r.item() if isinstance(r, np.generic) else r     # one value: a Python scalar, as pycdf gives

	def _read(self, lo, hi):
		shape = (hi - lo,) + self._dims
		if hi <= lo:
			if self._type == 'CDF_CHAR' or self._type == 'CDF_UCHAR':
				return np.empty(shape, dtype=f'U{self._elems}')
			return np.empty(shape, dtype=_DTYPES[self._type])
		try:
			a = self._cdf._c.varget(self.name, startrec=lo, endrec=hi - 1)
		except Exception as exc:          # noqa: BLE001 -- one error type for every unreadable variable
			raise CdfError(f'{os.path.basename(self._cdf.path)}: {self.name} records {lo}..{hi - 1}: '
			               f'{type(exc).__name__}: {exc}') from None
		a = np.asarray(a)
		if a.shape != shape:
			a = a.reshape(shape)
		if not a.dtype.isnative:
			a = a.astype(a.dtype.newbyteorder('='))
		want = _DTYPES.get(self._type)
		if want is not None and a.dtype != want:
			raise CdfError(f'{self.name}: cdflib gave {a.dtype} for {self._type}, not {np.dtype(want)}')
		return a

	def _convert(self, a):
		if self._type == 'CDF_TIME_TT2000':
			return a if self._raw else tt2000_to_datetime(a)
		if self._type in ('CDF_CHAR', 'CDF_UCHAR'):
			want = f'S{self._elems}' if self._raw else f'U{self._elems}'
			return a if a.dtype == np.dtype(want) else a.astype(want)
		return a


# --------------------------------------------------------------------------------------------------- TT2000 -> UTC

def _days_from_civil(y, m, d):
	"""Days since 1970-01-01 of proleptic Gregorian dates (integer arrays): H. Hinnant's days_from_civil."""
	y = y - (m <= 2)
	era = np.floor_divide(y, 400)
	yoe = y - era * 400
	doy = (153 * (m + np.where(m > 2, -3, 9)) + 2) // 5 + d - 1
	doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
	return era * 146097 + doe - 719468


_LEAPS = None


def _leap_seconds():
	"""[(start, end, day)] of every leap second: TT2000 [start, end) of 23:59:60 at the end of `day` (a date), from
	cdflib's own table (its whole-second steps from 1972 on: the end is that table date's midnight)."""
	global _LEAPS
	if _LEAPS is None:
		rows, out = cdflib.cdfepoch.LTS, []
		for prev, row in zip(rows, rows[1:]):
			y, m, d = int(row[0]), int(row[1]), int(row[2])
			if y >= 1972 and float(row[3]) - float(prev[3]) == 1.0:
				end = int(np.asarray(cdflib.cdfepoch.compute_tt2000([y, m, d, 0, 0, 0, 0, 0, 0])).ravel()[0])
				out.append((end - 1_000_000_000, end, datetime.date(y, m, d) - datetime.timedelta(days=1)))
		_LEAPS = out
	return _LEAPS


def tt2000_to_datetime(tt2000):
	"""datetime.datetime of each TT2000 value (an int gives one datetime, an array an object array), exactly as
	spacepy's pycdf.lib.tt2000_to_datetime: the breakdown into UTC fields (cdflib's, with its leap second table),
	then the sub-second rounded half up to the microsecond, int(ms*1000 + us + ns/1000 + 0.5); a time inside a leap
	second gives 23:59:59.999999 of the day it ends; a year <= 0 (the fill value) gives 9999-12-13
	23:59:59.999999; a carry past year 9999 gives datetime.max. Checked against pycdf on every sample of the
	parity corpus and on values around the 2015 and 2016 leap seconds (_wsl_scratch/cdflib_parity_venv.py)."""
	scalar = np.ndim(tt2000) == 0
	raw = np.atleast_1d(np.asarray(tt2000, dtype=np.int64))
	out = np.empty(raw.shape, dtype=object)
	if raw.size == 0:
		return out
	b = np.asarray(cdflib.cdfepoch.breakdown_tt2000(raw), dtype=np.int64).reshape(raw.size, 9)
	y, mo, d, h, mi, s, ms, us, ns = (b[:, k] for k in range(9))
	micro = ms * 1000 + us + (ns >= 500)
	bad_year = y <= 0
	# cdflib 1.3.6 writes the first second of a day as minute 60 of the day before (2035-06-01 00:00:00 is
	# [2035, 5, 31, 23, 60, 0, ...]; the sum below carries it into the right day), and a leap second the same
	# way, so its breakdown cannot tell 23:59:60.6 from the 00:00:00.6 after it. Leap seconds are found from
	# cdflib's own table instead; pycdf gives 23:59:59.999999 for them.
	leap = np.zeros(raw.shape, dtype=bool)
	leap_day = {}
	for start, end, day in _leap_seconds():
		inside = (raw >= start) & (raw < end)
		if inside.any():
			leap |= inside
			leap_day.update((int(i), day) for i in np.flatnonzero(inside))
	leap &= ~bad_year
	ok = ~bad_year & ~leap
	days = _days_from_civil(np.where(ok, y, 1970), np.where(ok, mo, 1), np.where(ok, d, 1))
	us_epoch = ((days * 86400 + h * 3600 + mi * 60 + s) * 1_000_000 + micro)
	flat = out.reshape(-1)
	if ok.any():
		top = np.datetime64('9999-12-31T23:59:59.999999', 'us').astype(np.int64)
		vals = us_epoch[ok]
		over = vals > top
		dt = np.where(over, top, vals).astype('datetime64[us]').astype(object)
		dt[over] = datetime.datetime.max
		flat[np.flatnonzero(ok)] = dt
	for i in np.flatnonzero(leap):
		day = leap_day[int(i)]
		flat[i] = datetime.datetime(day.year, day.month, day.day, 23, 59, 59, 999999)
	for i in np.flatnonzero(bad_year):
		flat[i] = datetime.datetime(9999, 12, 13, 23, 59, 59, 999999)
	return flat[0] if scalar else out
