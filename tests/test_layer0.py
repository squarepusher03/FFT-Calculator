"""
Tests of instrument_spec, and of the cache-path and frequency-grid helpers defined
below. The app does not use those helpers; they live here because only these
tests do.

Runs as a plain script — no pytest dependency:

    python tests/test_layer0.py
"""
from __future__ import annotations

import os
import re
import sys
from datetime import datetime

import numpy as np

# `import spectro...` works from the project root or from inside tests/.
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, '..', 'src'))

from spectro.instrument_spec import SPECS, BurstRate, SAMPLE_RATE, get_spec, InstrumentSpec


# ---------------------------------------------------------------------------
# Cache paths
# ---------------------------------------------------------------------------

_CDF_TS_RE = re.compile(r'_(\d{14})_')
_PICKLE_TS_RE = re.compile(r'(\d{4})[/\\](\d{2})[/\\](\d{2})[/\\](\d{6})\.pkl$')


def cdf_glob_pattern(data_dir: str, spec: InstrumentSpec, probe: int) -> str:
	return os.path.join(data_dir, f'mms{probe}/{spec.inst}/brst/l2/{spec.mode}/**/*.cdf')


def parse_cdf_ts(cdf_path: str) -> datetime:
	m = _CDF_TS_RE.search(cdf_path)
	if not m:
		raise ValueError(f'No timestamp in CDF path: {cdf_path}')
	return datetime.strptime(m.group(1), '%Y%m%d%H%M%S')


def _dated_pkl(file_ts: datetime) -> list[str]:
	return [file_ts.strftime('%Y'), file_ts.strftime('%m'), file_ts.strftime('%d'), file_ts.strftime('%H%M%S') + '.pkl']


def pickle_path(pickle_root: str, spec: InstrumentSpec, probe: int, file_ts: datetime) -> str:
	return os.path.join(pickle_root, 'mms', str(probe), spec.inst, spec.mode, *_dated_pkl(file_ts))


def pickle_glob_pattern(pickle_root: str, spec: InstrumentSpec, probe: int) -> str:
	return os.path.join(pickle_root, f'mms/{probe}/{spec.inst}/{spec.mode}/*/*/*/*.pkl')


def parse_pickle_ts(path: str) -> datetime:
	m = _PICKLE_TS_RE.search(path)
	if not m:
		raise ValueError(f'Not a pickle path: {path}')
	return datetime.strptime(''.join(m.groups()), '%Y%m%d%H%M%S')


def fft_path(pickle_root: str, spec: InstrumentSpec, probe: int, pad: float, file_ts: datetime,
             lpf_lim: float | None = None) -> str:
	sub = f'pad{pad:.3f}' if lpf_lim is None else f'pad{pad:.3f}_lpf{lpf_lim:g}'
	return os.path.join(pickle_root, 'mms', str(probe), spec.inst, spec.mode, 'fft', sub, *_dated_pkl(file_ts))


def fft_glob_pattern(pickle_root: str, spec: InstrumentSpec, probe: int, pad: float) -> str:
	return os.path.join(pickle_root, f'mms/{probe}/{spec.inst}/{spec.mode}/fft/pad{pad:.3f}/*/*/*/*.pkl')


# ---------------------------------------------------------------------------
# Frequency grid
# ---------------------------------------------------------------------------

def df(pad: float) -> float:
	return 1.0 / (2.0 * pad)


def n_window(pad: float, fs: int) -> int:
	return int(fs * (pad * 2))


def make_grid(pad: float, lpf_lim: float) -> np.ndarray:
	d = df(pad)
	return (np.round(np.arange(0, lpf_lim / d + 1)) * d).astype(np.int32)


def snap(rfft_freqs: np.ndarray, pad: float) -> np.ndarray:
	d = df(pad)
	return (np.round(rfft_freqs / d) * d).astype(np.int32)


# ---------------------------------------------------------------------------
# instrument_spec
# ---------------------------------------------------------------------------

def test_specs_have_expected_dispatch():
	assert SPECS['B'].inst == 'scm' and SPECS['B'].mode == 'scb'
	assert SPECS['E'].inst == 'edp' and SPECS['E'].mode == 'dce'
	assert SPECS['B'].fs == SAMPLE_RATE
	assert SPECS['B'].field == 'B'
	assert SPECS['E'].field == 'E'


def test_get_spec_resolves_short_and_long_keys():
	assert get_spec('B') is SPECS['B']
	assert get_spec('Bz') is SPECS['B']
	assert get_spec('E') is SPECS['E']
	assert get_spec('Ex') is SPECS['E']


def test_instrument_spec_is_frozen():
	# dataclass(frozen=True) — must raise on attribute assignment
	spec = SPECS['B']
	try:
		spec.fs = 1
	except Exception as e:
		assert 'frozen' in str(e).lower() or 'cannot assign' in str(e).lower()
	else:
		raise AssertionError('InstrumentSpec must be frozen')


def test_var_template_formats_with_probe():
	assert SPECS['B'].var_template.format(probe=1) == 'mms1_scm_acb_gse_scb_brst_l2'
	assert SPECS['E'].var_template.format(probe=2) == 'mms2_edp_dce_gse_brst_l2'
	assert SPECS['B'].epoch_template.format(probe=3) == 'Epoch'
	assert SPECS['E'].epoch_template.format(probe=4) == 'mms4_edp_epoch_brst_l2'


# ---------------------------------------------------------------------------
# Cache paths: CDF source
# ---------------------------------------------------------------------------

def test_cdf_glob_matches_ffttest_pattern():
	pat = cdf_glob_pattern('./pydata', SPECS['B'], probe=1).replace('\\', '/')
	assert pat == './pydata/mms1/scm/brst/l2/scb/**/*.cdf'

	pat_e = cdf_glob_pattern('E:/FFTCalculator/pydata', SPECS['E'], probe=2).replace('\\', '/')
	assert pat_e.endswith('mms2/edp/brst/l2/dce/**/*.cdf')


def test_parse_cdf_ts_matches_ffttest_regex():
	path = 'mms1_scm_brst_l2_scb_20190816093103_v2.2.1.cdf'
	assert parse_cdf_ts(path) == datetime(2019, 8, 16, 9, 31, 3)


def test_parse_cdf_ts_raises_on_missing_timestamp():
	try:
		parse_cdf_ts('not_a_cdf_filename.cdf')
	except ValueError:
		pass
	else:
		raise AssertionError('parse_cdf_ts must raise ValueError')


# ---------------------------------------------------------------------------
# Cache paths: data pickle round-trip
# ---------------------------------------------------------------------------

def test_pickle_path_format_matches_ffttest():
	ts = datetime(2019, 8, 16, 9, 31, 3)
	p = pickle_path('/cache', SPECS['B'], probe=1, file_ts=ts).replace('\\', '/')
	assert p == '/cache/mms/1/scm/scb/2019/08/16/093103.pkl'


def test_pickle_path_roundtrips():
	for ts in [
		datetime(2019, 8, 16, 9, 31, 3),
		datetime(2020, 1, 1, 0, 0, 0),
		datetime(2026, 12, 31, 23, 59, 59),
	]:
		for probe in (1, 2, 3, 4):
			for spec in (SPECS['B'], SPECS['E']):
				p = pickle_path('/cache', spec, probe=probe, file_ts=ts)
				assert parse_pickle_ts(p) == ts


def test_pickle_glob_matches_ffttest_pattern():
	pat = pickle_glob_pattern('/cache', SPECS['B'], probe=1).replace('\\', '/')
	assert pat == '/cache/mms/1/scm/scb/*/*/*/*.pkl'


def test_parse_pickle_ts_rejects_non_pickle():
	try:
		parse_pickle_ts('/cache/mms/1/scm/scb/something_else.txt')
	except ValueError:
		pass
	else:
		raise AssertionError('parse_pickle_ts must raise ValueError on non-pickle paths')


# ---------------------------------------------------------------------------
# Cache paths: FFT pickle
# ---------------------------------------------------------------------------

def test_fft_path_includes_pad_dir():
	ts = datetime(2019, 8, 16, 9, 31, 3)
	p = fft_path('/cache', SPECS['B'], probe=1, pad=0.1, file_ts=ts).replace('\\', '/')
	assert p == '/cache/mms/1/scm/scb/fft/pad0.100/2019/08/16/093103.pkl'


def test_fft_path_distinct_per_pad():
	ts = datetime(2019, 8, 16, 9, 31, 3)
	p1 = fft_path('/cache', SPECS['B'], probe=1, pad=0.1, file_ts=ts)
	p2 = fft_path('/cache', SPECS['B'], probe=1, pad=0.5, file_ts=ts)
	assert p1 != p2
	assert 'pad0.100' in p1.replace('\\', '/')
	assert 'pad0.500' in p2.replace('\\', '/')


def test_fft_glob_matches_pattern():
	pat = fft_glob_pattern('/cache', SPECS['E'], probe=2, pad=0.25).replace('\\', '/')
	assert pat == '/cache/mms/2/edp/dce/fft/pad0.250/*/*/*/*.pkl'


# ---------------------------------------------------------------------------
# Frequency grid
# ---------------------------------------------------------------------------

def test_df_matches_inline_formula():
	for pad in (0.1, 0.25, 0.5, 1.0):
		assert df(pad) == 1.0 / (pad * 2)


def test_n_window_matches_inline_formula():
	for pad in (0.1, 0.25, 0.5):
		for fs in (BurstRate.SCB, BurstRate.SCHB):
			assert n_window(pad, fs) == int(fs * (pad * 2))


def test_make_grid_matches_ffttest_inline():
	for pad, lpf in [(0.1, 1000), (0.25, 1000), (0.5, 500)]:
		d_ref    = 1.0 / (pad * 2)
		expected = (np.round(np.arange(0, lpf / d_ref + 1)) * d_ref).astype(np.int32)
		got      = make_grid(pad, lpf)
		assert np.array_equal(got, expected), f'mismatch at pad={pad}, lpf={lpf}'


def test_snap_matches_ffttest_inline():
	for pad in (0.1, 0.25):
		fs       = SAMPLE_RATE
		n        = n_window(pad, fs)
		d_ref    = 1.0 / (pad * 2)
		freqs    = np.fft.rfftfreq(n, d=1.0 / fs)
		expected = (np.round(freqs / d_ref) * d_ref).astype(np.int32)
		got      = snap(freqs, pad)
		assert np.array_equal(got, expected), f'mismatch at pad={pad}'


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def main() -> int:
	tests = sorted(
		((name, fn) for name, fn in globals().items()
		 if name.startswith('test_') and callable(fn)),
		key=lambda kv: kv[0],
	)
	failed = 0
	for name, fn in tests:
		try:
			fn()
			print(f'  PASS  {name}')
		except Exception as e:
			failed += 1
			print(f'  FAIL  {name}: {type(e).__name__}: {e}')
	total = len(tests)
	print(f'\n{total - failed}/{total} passed' + (', 0 failed.' if not failed else f', {failed} FAILED.'))
	return 0 if failed == 0 else 1


if __name__ == '__main__':
	sys.exit(main())
