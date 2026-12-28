"""CDF files read through cdflib, a pure-Python reader, so any path Windows can hold works, CJK included.

Why not spacepy's pycdf: it hands the path to NASA's CDF C library as UTF-8 bytes, and the library opens it
through the Windows ANSI code page. A folder name outside that code page (a user folder called 张伟, or even
"Zoë", whose UTF-8 bytes cp1252 reads as two other characters) makes every CDF "not found".

This module gives the part of pycdf's interface the app uses, and nothing more:

    with open_cdf(path) as cdf:
        len(cdf[name]); cdf[name][...]; cdf[name][a:b]; cdf[name][i]        values as pycdf gives them
        cdf.raw_var(name)[...]                                               raw values

Values come back with pycdf's sizes and bit widths: every array in native byte order with pycdf's dtype
(REAL4/FLOAT float32, UINT1 uint8, TT2000 int64 raw), shape (records, *dims) even for one record, an integer index
giving the record itself. A TT2000 variable gives datetime.datetime objects, made exactly as
pycdf.lib.tt2000_to_datetime makes them (tt2000_to_datetime below); raw, the int64 TT2000. A CHAR variable gives
str ('<U<n>'); raw, bytes ('S<n>').

Validation: with validation on (the default, as it is the C library's), opening a CDF that carries an MD5
checksum verifies it, as the C library does. The mode is per process, switched by cdf_validation.validation() and
acquisition.skip_validation_on_open(). open_cdf(path, validate=...) overrides it for one open.

The file is closed when the `with` block ends and when the open fails, so a CDF found bad can be deleted at once
on Windows (cdflib itself closes only when its object is collected).
"""
import datetime
import hashlib
import os

import cdflib
import numpy as np

TT2000_FILL = np.iinfo(np.int64).min        # the TT2000 fill value (-2**63)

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
	"""Whether this process validates a CDF's MD5 checksum on open."""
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
	"""Open a CDF for reading (a context manager). validate=None follows the process setting (set_validate)."""
	return CdfFile(path, validate)


def _char_as_bytes(read_data):
	"""cdflib's _read_data, except that a CHAR variable of one string per record comes back as its bytes ('S<n>'),
	what pycdf's raw read gives. cdflib decodes such a variable string by string in a Python loop, which takes most
	of a second for SCM's million quality flags, where a raw read takes milliseconds. Any other CHAR shape, and every
	other type, goes through cdflib's own code."""
	def wrapped(byte_stream, data_type, num_recs, num_elems, dimensions=None):
		# 51 and 52 are the CDF type codes of CDF_CHAR and CDF_UCHAR; no dimensions means one string per record
		if data_type in (51, 52) and dimensions is not None and len(dimensions) == 0:
			return np.frombuffer(byte_stream, dtype=f'S{num_elems}', count=num_recs)
		return read_data(byte_stream, data_type, num_recs, num_elems, dimensions)
	return wrapped


class CdfFile:
	"""An open CDF: cdf[name] and cdf.raw_var(name) give a Var; close() or the end of a `with` closes the file."""

	def __init__(self, path, validate=None):
		self.path = os.fspath(path)
		failure = None
		try:
			# cdflib's reader, its own checksum test off: _md5_ok below runs that test when validation is on.
			self._c = cdflib.CDF(self.path, validate=False)
		except Exception as exc:              # noqa: BLE001 -- re-raised below, once cdflib's handle is gone
			failure = f'{type(exc).__name__}: {exc}'
		if failure is not None:
			# The half-made cdflib object (and its open file) went with the exception's traceback above; the
			# error raised here holds neither, so the caller can delete the file straight away.
			raise CdfError(f'cannot open {os.path.basename(self.path)}: {failure}')
		# Replaces a private cdflib method, so it depends on cdflib 1.3.6, the pinned version: see _char_as_bytes.
		self._c._read_data = _char_as_bytes(self._c._read_data)
		self._var_info = {}                   # variable name -> cdflib's varinq() answer, asked once
		try:
			if (_validate if validate is None else validate) and self._c.cdf_info().Checksum:
				if not _md5_ok(self.path):
					raise CdfError(f'{os.path.basename(self.path)} fails its MD5 checksum')
		except BaseException:
			self.close()
			raise

	def close(self):
		# cdflib keeps its open file in the private attribute _f
		fh = getattr(getattr(self, '_c', None), '_f', None)
		if fh is not None and hasattr(fh, 'close'):
			fh.close()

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
		if name not in self._var_info:
			self._var_info[name] = self._c.varinq(name)
		return self._var_info[name]


class Var:
	"""One variable: len() and reads by [...], [a:b] (unit step) or [i]. raw=True gives TT2000 as int64 and CHAR
	as bytes, as pycdf's raw_var does."""

	def __init__(self, cdf, name, raw):
		self._cdf, self.name, self._raw = cdf, name, raw
		var_info = cdf._inq(name)
		self._cdf_type = var_info.Data_Type_Description          # e.g. 'CDF_REAL4', 'CDF_TIME_TT2000'
		self._dims = tuple(int(dim_size) for dim_size in (var_info.Dim_Sizes or ()))
		self._n_elements = int(var_info.Num_Elements or 1)      # characters per string of a CHAR variable
		self._n = int(var_info.Last_Rec) + 1                    # number of records

	def __len__(self):
		return self._n

	def __getitem__(self, key):
		n_records = self._n
		# lo, hi: the records to read, [lo, hi); single: an integer index, so one record is returned, not an array
		if key is Ellipsis:
			lo, hi, single = 0, n_records, False
		elif isinstance(key, slice):
			lo, hi, step = key.indices(n_records)
			if step != 1:
				raise ValueError('only unit-step slices are supported')
			hi, single = max(lo, hi), False
		elif isinstance(key, (int, np.integer)):
			i = int(key) + (n_records if key < 0 else 0)
			if not 0 <= i < n_records:
				raise IndexError(f'record {key} of {n_records} in {self.name}')
			lo, hi, single = i, i + 1, True
		else:
			raise TypeError(f'unsupported index {key!r}')
		values = self._convert(self._read(lo, hi))
		if not single:
			return values
		record = values[0]
		# one value: a Python scalar, as pycdf gives
		return record.item() if isinstance(record, np.generic) else record

	def _read(self, lo, hi):
		"""Records [lo, hi) as an array of shape (hi - lo, *dims) in native byte order with pycdf's dtype."""
		shape = (hi - lo,) + self._dims
		if hi <= lo:
			if self._cdf_type == 'CDF_CHAR' or self._cdf_type == 'CDF_UCHAR':
				return np.empty(shape, dtype=f'U{self._n_elements}')
			return np.empty(shape, dtype=_DTYPES[self._cdf_type])
		try:
			values = self._cdf._c.varget(self.name, startrec=lo, endrec=hi - 1)
		except Exception as exc:          # noqa: BLE001 -- one error type for every unreadable variable
			raise CdfError(f'{os.path.basename(self._cdf.path)}: {self.name} records {lo}..{hi - 1}: '
			               f'{type(exc).__name__}: {exc}') from None
		values = np.asarray(values)
		if values.shape != shape:
			values = values.reshape(shape)
		if not values.dtype.isnative:
			values = values.astype(values.dtype.newbyteorder('='))
		expected_dtype = _DTYPES.get(self._cdf_type)
		if expected_dtype is not None and values.dtype != expected_dtype:
			raise CdfError(f'{self.name}: cdflib gave {values.dtype} for {self._cdf_type}, '
			               f'not {np.dtype(expected_dtype)}')
		return values

	def _convert(self, a):
		"""TT2000 to datetimes and CHAR to str, unless raw (then CHAR as bytes); other types as they are."""
		if self._cdf_type == 'CDF_TIME_TT2000':
			return a if self._raw else tt2000_to_datetime(a)
		if self._cdf_type in ('CDF_CHAR', 'CDF_UCHAR'):
			string_dtype = f'S{self._n_elements}' if self._raw else f'U{self._n_elements}'
			return a if a.dtype == np.dtype(string_dtype) else a.astype(string_dtype)
		return a


# --------------------------------------------------------------------------------------------------- TT2000 -> UTC

def _days_from_civil(y, m, d):
	"""Days since 1970-01-01 of proleptic Gregorian dates (integer arrays): H. Hinnant's days_from_civil.

	The year is counted from March, so a leap day falls at its end; an era is 400 years (146097 days). Names as in
	Hinnant: yoe year of era, doy day of the March-based year, doe day of era; 719468 is 1970-01-01's day number."""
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
		# LTS rows: year, month, day, TAI-UTC in seconds from that date on, then the pre-1972 drift terms
		rows, leaps = cdflib.cdfepoch.LTS, []
		for prev, row in zip(rows, rows[1:]):
			year, month, day_of_month = int(row[0]), int(row[1]), int(row[2])
			if year >= 1972 and float(row[3]) - float(prev[3]) == 1.0:
				end = int(np.asarray(cdflib.cdfepoch.compute_tt2000([year, month, day_of_month, 0, 0, 0, 0, 0, 0]))
				          .ravel()[0])
				leaps.append((end - 1_000_000_000, end,
				              datetime.date(year, month, day_of_month) - datetime.timedelta(days=1)))
		_LEAPS = leaps
	return _LEAPS


def tt2000_to_datetime(tt2000):
	"""datetime.datetime of each TT2000 value (an int gives one datetime, an array an object array), exactly as
	spacepy's pycdf.lib.tt2000_to_datetime: the breakdown into UTC fields (cdflib's, with its leap second table),
	then the sub-second rounded half up to the microsecond, int(ms*1000 + us + ns/1000 + 0.5); a time inside a leap
	second gives 23:59:59.999999 of the day it ends; a year <= 0 (the fill value) gives 9999-12-13
	23:59:59.999999; a carry past year 9999 gives datetime.max."""
	scalar = np.ndim(tt2000) == 0
	raw = np.atleast_1d(np.asarray(tt2000, dtype=np.int64))
	out = np.empty(raw.shape, dtype=object)
	if raw.size == 0:
		return out
	fields = np.asarray(cdflib.cdfepoch.breakdown_tt2000(raw), dtype=np.int64).reshape(raw.size, 9)
	year, month, day_of_month, hour, minute, second, milli, micro, nano = (fields[:, k] for k in range(9))
	sub_second_us = milli * 1000 + micro + (nano >= 500)          # rounded half up to the microsecond
	bad_year = year <= 0
	# cdflib 1.3.6 writes the first second of a day as minute 60 of the day before (00:00:00 on 1 June 2035 is
	# [2035, 5, 31, 23, 60, 0, ...]; the sum below carries it into the right day), and a leap second the same
	# way, so its breakdown cannot tell 23:59:60.6 from the 00:00:00.6 after it. Leap seconds are found from
	# cdflib's own table instead; pycdf gives 23:59:59.999999 for them.
	in_leap = np.zeros(raw.shape, dtype=bool)
	leap_day = {}
	for start, end, day in _leap_seconds():
		inside = (raw >= start) & (raw < end)
		if inside.any():
			in_leap |= inside
			leap_day.update((int(i), day) for i in np.flatnonzero(inside))
	in_leap &= ~bad_year
	regular = ~bad_year & ~in_leap
	days = _days_from_civil(np.where(regular, year, 1970), np.where(regular, month, 1),
	                        np.where(regular, day_of_month, 1))
	# microseconds since 1970
	us_epoch = ((days * 86400 + hour * 3600 + minute * 60 + second) * 1_000_000 + sub_second_us)
	flat = out.reshape(-1)
	if regular.any():
		max_us = np.datetime64('9999-12-31T23:59:59.999999', 'us').astype(np.int64)
		regular_us = us_epoch[regular]
		past_max = regular_us > max_us
		datetimes = np.where(past_max, max_us, regular_us).astype('datetime64[us]').astype(object)
		datetimes[past_max] = datetime.datetime.max
		flat[np.flatnonzero(regular)] = datetimes
	for i in np.flatnonzero(in_leap):
		day = leap_day[int(i)]
		flat[i] = datetime.datetime(day.year, day.month, day.day, 23, 59, 59, 999999)
	for i in np.flatnonzero(bad_year):
		flat[i] = datetime.datetime(9999, 12, 13, 23, 59, 59, 999999)
	return flat[0] if scalar else out
