"""
The faster FFT worker (2026-12-28, Graham: "Implement the fix and test it").

ffttest._file_windows builds each window length's Hann window and snapped frequencies once, not once per window, and
_FftGrid.partial_from_windows bins the windows without the (time, frequency, power) frame. These tests hold the new
path to the old one bit for bit: partial_from_windows(windows) against partial(windows.frame()), on the export's own
file jobs over synthetic CDFs with a seam and a gap, and check the per-length work is done once.

    python -m pytest -q tests/test_fast_worker.py
"""
import os
import sys
from datetime import timedelta

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('MPLBACKEND', 'Agg')

import event_export as ee
import ffttest
import short_interval
from short_interval import ShortIntervalPlotter, _FftGrid


@pytest.fixture
def jobs_for(tmp_path, monkeypatch):
	"""jobs_for(windows, lpf): the (fft_job, targets) pairs the export would hand its pool for these B windows."""
	pytest.importorskip('spacepy.pycdf')
	from test_direct_cdf import T, write_cdf
	data = str(tmp_path / 'pydata')
	write_cdf(data, 'B', '20210223100000', T(0), 32800)
	write_cdf(data, 'B', '20210223100004', T(0), 32736, first=32800)           # a seam the windows borrow across
	write_cdf(data, 'B', '20210223100010', T(10), 16000)
	write_cdf(data, 'B', '20210223100013', T(13.5), 20000)                      # 1.5 s after the last one ends
	monkeypatch.setattr(ee, 'DATA_DIR', data)
	monkeypatch.setattr(ee, 'PICKLE_ROOT', str(tmp_path / 'cache'))

	def jobs_for(windows, lpf):
		captured = []

		def capture(fn, jobs, *args, **kw):
			captured.extend(jobs)
			return iter(())

		real_pool_imap = ffttest._pool_imap
		ffttest._pool_imap = capture
		try:
			rng = ee.RequestRange(T(0), T(20))
			settings = ee.ExportSettings(root=str(tmp_path / 'out'), rng=rng, fields=('B',), lpf_hz=lpf, fce=False,
			                             span=(T(0), T(20)))
			ee._bin_windows(settings, {('B', 1): [(T(a), T(b), False) for a, b in windows]}, ee.BinnedFfts())
		finally:
			ffttest._pool_imap = real_pool_imap
		return captured

	return jobs_for


WINDOWS = [(0.5, 7.5), (0.3, 2.71), (3.9, 4.4), (10, 16), (12, 14), (12.3, 12.31), (20.0, 25.0), (0, 18)]


def _file_windows_of(fft_job):
	file_args, key, instrument, mode, fs, pad, n_expected, Df, step, _stream = fft_job
	return ffttest._file_windows(file_args[0], file_args[1], key, instrument, mode, fs, pad, n_expected, Df,
	                             file_args[2], file_args[3], step, prev_path=file_args[5],
	                             prev_file_time=file_args[6])


def _grid(geometry):
	key, pad, start, end, binning, step = geometry
	bins, n_chan = ShortIntervalPlotter._analytic_log_bins(pad, binning.lpf_lim, binning.num_bins)
	return _FftGrid(key, pad, start, end, binning, step, bins, n_chan)


def _same_partial(old, new):
	assert (old is None) == (new is None)
	if old is not None:
		assert old[0] == new[0]
		for a, b in zip(old[1:], new[1:]):
			assert a.dtype == b.dtype and np.array_equal(a, b)


@pytest.mark.parametrize('lpf', [3000, 4096, 100])
def test_partial_from_windows_is_partial_of_the_frame_bit_for_bit(jobs_for, lpf):
	jobs = jobs_for(WINDOWS, lpf)
	assert len(jobs) == 4
	n_landed = 0
	for fft_job, targets in jobs:
		windows = _file_windows_of(fft_job)
		frame = windows.frame()
		assert len(windows) > 0
		for _target_id, geometry in targets:
			old, new = _grid(geometry).partial(frame), _grid(geometry).partial_from_windows(windows)
			_same_partial(old, new)
			n_landed += old is not None
	assert n_landed >= 8


def test_columns_holding_several_windows_sum_them_in_the_same_order(jobs_for, monkeypatch):
	monkeypatch.setattr(short_interval, 'MAX_DISPLAY_COLS', 7)            # several windows per column
	for fft_job, targets in jobs_for(WINDOWS, 3000):
		windows = _file_windows_of(fft_job)
		frame = windows.frame()
		for _target_id, geometry in targets:
			grid = _grid(geometry)
			if (geometry[3] - geometry[2]).total_seconds() > 1:
				assert grid.display_dt > 2 * ee.STEP                      # several windows fall in one column
			_same_partial(_grid(geometry).partial(frame), grid.partial_from_windows(windows))


def test_the_worker_returns_what_partial_of_the_frame_gave(jobs_for):
	for job in jobs_for(WINDOWS, 3000):
		frame = _file_windows_of(job[0]).frame()
		want = {target_id: _grid(geometry).partial(frame) for target_id, geometry in job[1]}
		got = short_interval._bin_fft_job(job)
		assert set(got) == {target_id for target_id, part in want.items() if part is not None}
		for target_id, part in got.items():
			_same_partial(want[target_id], part)


def test_the_hann_window_is_built_once_per_window_length(jobs_for, monkeypatch):
	(fft_job, _targets), *_rest = jobs_for(WINDOWS, 3000)
	calls = []
	real_hanning = np.hanning

	def counting_hanning(n):
		calls.append(n)
		return real_hanning(n)

	monkeypatch.setattr(ffttest.np, 'hanning', counting_hanning)
	windows = _file_windows_of(fft_job)
	assert len(windows) > 50
	assert sorted(calls) == sorted(set(calls)) == sorted({length.n_samples for length in windows.lengths})


def test_the_frame_keeps_its_column_types_and_an_empty_one_its_columns():
	from datetime import datetime
	length = ffttest._WindowLength(4096, 8192.0, 2.0, 4096)
	centre = np.datetime64(datetime(2021, 2, 23, 10), 'ns').astype(np.int64)
	power = np.arange(length.kept_freqs.size, dtype=np.float32)
	frame = ffttest.FileWindows([centre, centre + 50_000_000], [length, length], [power, power]).frame()
	assert [str(dtype) for dtype in frame.dtypes] == ['datetime64[ns]', 'int16', 'float32']
	assert len(frame) == 2 * 2049 and frame['frequency'].iloc[-1] == 4096
	assert (frame['time'].iloc[2049] - frame['time'].iloc[0]) == timedelta(seconds=0.05)
	empty = ffttest.FileWindows([], [], []).frame()
	assert list(empty.columns) == ['time', 'frequency', 'power'] and empty.empty


def test_every_window_inside_its_file_is_the_per_window_formula_bit_for_bit(jobs_for):
	"""The window loop against the formula it had before (2026-12-28), written out here once per window: np.hanning
	built for the window, the one-sided PSD, the snapped bins. Covers what the tests above cannot, since they read
	the same FileWindows twice: a window whose samples all come from its own file must come out bit for bit."""
	n_checked = 0
	for fft_job, _targets in jobs_for(WINDOWS, 3000):
		file_args, key, _instrument, _mode, fs, pad, n_expected, Df, _step, _stream = fft_job
		time_ns, signal = ffttest.read_burst_signal(file_args[0], key, fs=fs)
		windows = _file_windows_of(fft_job)
		pad_ns = int(pad * 1e9)
		freq_top = (np.round(np.arange(0, (fs / 2) / Df + 1)) * Df).astype(int)[-1]
		for centre, length, power in zip(windows.centres_ns, windows.lengths, windows.power):
			lo = np.searchsorted(time_ns, centre - pad_ns, side='left')
			hi = np.searchsorted(time_ns, centre + pad_ns, side='right')
			if centre - pad_ns < time_ns[0] or centre + pad_ns > time_ns[-1] or hi - lo != length.n_samples:
				continue                                  # a window that borrows from a neighbour
			window_signal = signal[lo:hi]
			n_samples = hi - lo
			hann = np.hanning(n_samples)
			spectrum = np.fft.rfft((window_signal - np.mean(window_signal)) * hann)
			psd = np.abs(spectrum)**2 / (fs * np.mean(hann**2) * n_samples)
			n_bins = n_samples // 2 + 1
			twin_end = n_bins - 1 if n_samples % 2 == 0 else n_bins
			psd[1:twin_end] = psd[1:twin_end] * 2
			freqs = (np.round(np.fft.rfftfreq(n_samples, d=1/fs) / Df) * Df).astype(int)
			kept = (freqs >= 0) & (freqs <= freq_top)
			assert np.array_equal(length.kept_freqs, freqs[kept].astype(np.int16))
			assert power.dtype == np.float32 and np.array_equal(power, psd[kept].astype(np.float32))
			n_checked += 1
	assert n_checked > 150
