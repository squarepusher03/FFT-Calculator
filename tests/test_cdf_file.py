"""cdf_file (cdflib) reads what pycdf read, the same values, dtypes and shapes, from any path (2026-12-14).

The CDFs are written with spacepy, as the other tests write theirs; every read form the app uses is compared with
pycdf's own read of the same file. The real-data check is _wsl_scratch/cdflib_parity_venv.py (every variable the
app reads, on real B, E, FGM and schb files) and _wsl_scratch/cdflib_pipeline_venv.py (old and new app, byte for
byte).
"""
import datetime
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pycdf = pytest.importorskip('spacepy.pycdf')
pytest.importorskip('cdflib')
import cdf_file  # noqa: E402

# 2015-06-30 23:59:60 (a leap second) starts here in TT2000; 2016-12-31's ends at LEAP_2017
LEAP_2015 = 488980867184000000
LEAP_2017 = 536500869184000000


def write(path, n=50, checksum=False):
	rng = np.random.default_rng(3)
	raw = int(pycdf.lib.datetime_to_tt2000(datetime.datetime(2017, 3, 15, 13, 0, 7))) + 45_175 \
		+ np.arange(n, dtype=np.int64) * 122_072
	pycdf.lib.set_backward(False)
	with pycdf.CDF(path, '') as cdf:
		cdf.new('Epoch', type=pycdf.const.CDF_TIME_TT2000)
		cdf.raw_var('Epoch')[:] = raw
		cdf.new('xyz', data=rng.normal(size=(n, 3)).astype(np.float32), type=pycdf.const.CDF_FLOAT)
		cdf.new('r4', data=rng.normal(size=(n, 4)).astype(np.float32), type=pycdf.const.CDF_REAL4)
		cdf.new('d8', data=rng.normal(size=n), type=pycdf.const.CDF_DOUBLE)
		cdf.new('qf', data=np.where(np.arange(n) % 3, 'GGG', 'ZZZ'), type=pycdf.const.CDF_CHAR)
		cdf.new('quality', data=(np.arange(n) % 4).astype(np.uint8), type=pycdf.const.CDF_UINT1)
		cdf.new('i2', data=(np.arange(n) - 20).astype(np.int16), type=pycdf.const.CDF_INT2)
		cdf.new('empty', type=pycdf.const.CDF_FLOAT, dims=[3])
		if checksum:
			cdf.checksum(True)
	return path


def same(a, b):
	if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
		a, b = np.asarray(a), np.asarray(b)
		if a.dtype.kind == 'O' or b.dtype.kind == 'O':
			return a.shape == b.shape and list(a.ravel()) == list(b.ravel())
		return a.dtype == b.dtype and a.shape == b.shape and a.tobytes() == b.tobytes()
	return type(a) is type(b) and a == b


@pytest.mark.parametrize('name', ['Epoch', 'xyz', 'r4', 'd8', 'qf', 'quality', 'i2', 'empty'])
def test_every_read_form_equals_pycdf(tmp_path, name):
	path = write(str(tmp_path / 'a.cdf'))
	with pycdf.CDF(path) as p, cdf_file.open_cdf(path) as c:
		for raw in (False, True):
			pv = p.raw_var(name) if raw else p[name]
			cv = c.raw_var(name) if raw else c[name]
			n = len(pv)
			assert len(cv) == n
			keys = [Ellipsis, slice(0, 1), slice(5, 9), slice(n - 1, n), slice(7, 7)] if n else [Ellipsis]
			for key in keys:
				assert same(cv[key], pv[key]), (name, raw, key)
			for i in ((0, 7, n - 1, -1) if n else ()):
				assert same(cv[i], pv[i]), (name, raw, i)


def test_char_dtypes_as_pycdf(tmp_path):
	path = write(str(tmp_path / 'a.cdf'))
	with cdf_file.open_cdf(path) as c:
		assert c.raw_var('qf')[...].dtype == np.dtype('S3')
		assert c['qf'][...].dtype == np.dtype('U3')
		assert c.raw_var('qf')[1] == b'GGG' and c['qf'][0] == 'ZZZ'


def test_a_path_outside_the_ansi_code_page(tmp_path):
	"""The 2026-12-14 bug: under 张伟 the C library found no file at all."""
	folder = tmp_path / '张伟 Test' / 'Zoë Ω'
	folder.mkdir(parents=True)
	path = str(folder / 'mms1_scm_brst_l2_scb_20170315130007_v2.2.0.cdf')
	# written at a plain path and moved: on Windows spacepy cannot create a file there either
	os.replace(write(str(tmp_path / 'plain.cdf'), checksum=True), path)
	with cdf_file.open_cdf(path) as c:
		assert len(c['xyz']) == 50 and c['xyz'][...].dtype == np.float32
	os.remove(path)                          # closed: Windows lets it go at once


def test_checksum_checked_when_validation_is_on(tmp_path):
	path = write(str(tmp_path / 'a.cdf'), checksum=True)
	with cdf_file.open_cdf(path, validate=True) as c:
		assert len(c['Epoch']) == 50
	data = bytearray(open(path, 'rb').read())
	data[len(data) // 2] ^= 0x10             # one bit, in the middle of the records
	open(path, 'wb').write(bytes(data))
	with pytest.raises(cdf_file.CdfError):
		cdf_file.open_cdf(path, validate=True)
	os.remove(path)                          # the failed open left no handle
	path = write(str(tmp_path / 'b.cdf'), checksum=True)
	data = bytearray(open(path, 'rb').read())
	data[len(data) // 2] ^= 0x10
	open(path, 'wb').write(bytes(data))
	cdf_file.open_cdf(path, validate=False).close()   # off: not checked


def test_validation_mode_is_the_default_for_an_open(tmp_path):
	path = write(str(tmp_path / 'a.cdf'), checksum=True)
	data = bytearray(open(path, 'rb').read())
	data[len(data) // 2] ^= 0x10
	open(path, 'wb').write(bytes(data))
	previous = cdf_file.set_validate(False)
	try:
		cdf_file.open_cdf(path).close()
		cdf_file.set_validate(True)
		with pytest.raises(cdf_file.CdfError):
			cdf_file.open_cdf(path)
	finally:
		cdf_file.set_validate(previous)


def test_not_a_cdf_raises_cdf_error_and_frees_the_file(tmp_path):
	path = tmp_path / 'x.cdf'
	path.write_bytes(b'HTTP/1.1 429 Too Many Requests\r\nRetry-After: 300\r\n')
	with pytest.raises(cdf_file.CdfError):
		cdf_file.open_cdf(str(path))
	os.remove(path)


def test_tt2000_to_datetime_equals_pycdf():
	"""Rounding half up to the microsecond, midnights, both sides of two leap seconds, fill, extremes."""
	points = [LEAP_2015, LEAP_2015 + 10**9, LEAP_2017 - 10**9, LEAP_2017,
	          int(pycdf.lib.datetime_to_tt2000(datetime.datetime(2035, 6, 1))),
	          int(pycdf.lib.datetime_to_tt2000(datetime.datetime(2017, 3, 15, 13, 0, 7)))]
	values = [p + off for p in points for off in (-1_500_000_000, -1_000_000_001, -1_000_000_000, -500_001, -500,
	                                              -499, -1, 0, 1, 499, 500, 999_999_499, 999_999_500, 600_000_000)]
	values += [np.iinfo(np.int64).min, np.iinfo(np.int64).min + 1, np.iinfo(np.int64).max, -2**62, 2**62, 0]
	got = cdf_file.tt2000_to_datetime(np.array(values, dtype=np.int64))
	want = [pycdf.lib.tt2000_to_datetime(int(v)) for v in values]
	bad = [(v, g, w) for v, g, w in zip(values, got, want) if g != w]
	assert not bad, bad[:5]
	assert cdf_file.tt2000_to_datetime(LEAP_2015) == pycdf.lib.tt2000_to_datetime(LEAP_2015)


def test_validation_guard_switches_cdf_file():
	import cdf_validation
	before = cdf_file.get_validate()
	with cdf_validation.validation(False) as previous:
		assert previous == int(before) and cdf_file.get_validate() is False
	assert cdf_file.get_validate() is before
