"""
Single-threaded spectrogram plotter for short time intervals (seconds to ~10 minutes).

For short intervals you typically have only one or two CDF files, so the overhead
of ProcessPoolExecutor (used by gen_fft) far outweighs any parallel speedup.
This module runs everything synchronously on the calling thread: CDF reads,
FFT computation, and drawing all happen in one shot.

The one exception is plot_from_fft_data: its per-(interval, probe) cell compute
+ CSV export step is independent per cell (no shared mutable state, no
matplotlib calls), so it runs on a ThreadPoolExecutor -- see that method's
Phase 1/Phase 2 split. Drawing itself stays strictly single-threaded (main
thread only), since matplotlib is not safe to call concurrently against a
shared Figure/Axes.

The event export (event_export.py) reuses this module's binning: _FftGrid, the
fixed-size accumulator for one window, and _bin_fft_job, the process-pool
worker that bins one file's FFTs into every window that file feeds.
"""

from datetime import datetime, timedelta

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, FixedLocator

from ffttest import (
	SAMPLE_RATE,
	field_burst,
	find_cdf_files,
	ensure_data_pickle,
	find_data_pickles,
	check_cdfs,
	cdf_check,
	find_local_cdfs,
	pair_with_next_cdf,
	_file_windows,
	cdf_time_bounds,
	get_or_compute_fft,
	_fft_pickle_path, collect_fft_data,
)

from acquisition import acquire

try:
	from spectro.data_intervals import write_request_manifest, merge_bursts, DataInterval
	from spectro.specs import BinSpec, PowerScale, empty_fill_for
except ImportError:
	from src.spectro.data_intervals import write_request_manifest, merge_bursts, DataInterval
	from src.spectro.specs import BinSpec, PowerScale, empty_fill_for

# Cap on display columns for one (probe, interval) cell. At native `step`
# resolution a long request (days) would build a columns x channels grid too big
# for memory, so the display column is widened until the grid fits under this
# cap. Same safeguard as spike_biggest_burst_fft.py's MAX_DISPLAY_COLS. It never
# binds at seconds-to-minutes scale.
MAX_DISPLAY_COLS = 200_000

# _bin_fft_dataframe builds its (time-bin, channel) histogram this many FFT rows
# at a time. One long good-data burst can be tens of millions of rows per probe,
# and binning it in one pass needs ~1 GB of per-row temporaries. Counts are
# exact either way; power sums differ from a single pass only by float64
# rounding, which the log colour scale cannot show. Tests shrink it to check
# that the block size does not change the result. MAX_DISPLAY_COLS bounds the
# grid itself; this bounds the per-row arrays.
FFT_BIN_BLOCK_ROWS = 2_000_000

# Figure width (inches) for plot_good_chunks' per-chunk images. The 5 inches the
# other plots use is a per-column width, made for grids with several intervals
# side by side. A chunk image has exactly one column (one burst) and one row per
# probe, so at 5 inches the time axis -- the one a burst is read along -- would
# be the short side.
CHUNK_FIG_W = 16.0


class _FftGrid:
	"""Fixed-geometry (time-bin x channel) power accumulator for ONE cell.

	Rows are folded in one FRAME (one file's FFT rows) at a time and each frame
	is released immediately, so peak memory is one file's FFT rows plus the
	grid, whatever the width of the window. Holding every file's rows until the
	window is complete would grow with the window: one long quality-good burst
	is tens of millions of rows for a single probe.

	Geometry is fixed at construction from (start, end, pad, lpf_lim,
	num_bins, display_dt) rather than from the data, because an accumulator
	cannot wait for the last frame to learn how big it should have been. That
	is the one behavioural difference from _bin_fft_dataframe, which sizes its
	time axis to the data's own min/max: this spans the full requested window.
	Where the window IS the data extent (a qf-good chunk), they agree.

	Folding is additive -- per-bin sums and counts -- so the result is
	independent of how the rows were split across frames.
	"""

	def __init__(self, key, pad, start, end, binning, step,
	             bins, n_chan, scale=None):
		self.key = key
		self.pad = pad
		self.start = start
		self.bins = bins
		self.n_chan = n_chan
		# The FFT pickles hold the full spectrum up to Nyquist, so the frequency
		# ceiling is applied here, as rows come in. It must be: _channelize
		# returns 0 for a frequency above the top bin edge, so an unmasked
		# above-ceiling row would land in the lowest channel instead of being
		# dropped.
		self.lpf_lim = binning.lpf_lim

		span_s = (end - start).total_seconds()
		display_dt = binning.display_dt
		if display_dt is None:
			display_dt = step
		elif display_dt < step:
			# Never finer than the FFT step -- see _bin_fft_dataframe.
			print(f'display_dt {display_dt} s is finer than the FFT step {step} s; '
			      f'using {step} s so every column has an FFT')
			display_dt = step
		if span_s > 0:
			display_dt = max(display_dt, span_s / MAX_DISPLAY_COLS)
		self.display_dt = display_dt

		# Colour-scale limits. Purely visual, so they are the caller's to pick;
		# scale=None uses the per-field defaults.
		scale = scale if scale is not None else PowerScale.for_field(key)
		self.vmi, self.vma = scale.as_tuple()
		# What a cell with no FFT rows holds. Kept apart from self.vmi so that a
		# display choice (the colour scale) never decides which CSV cells count
		# as no data.
		self.empty_fill = empty_fill_for(key)
		self.n_time = int(np.floor(span_s / display_dt + 1e-9)) + 1

		self.st_ns = np.datetime64(start, 'ns').astype(np.int64)
		self.start_ns64 = np.datetime64(start, 'ns')
		self.end_ns64 = np.datetime64(end, 'ns')

		# Allocated by the first add_partial: a grid built only to compute partials (an FFT pool worker's, see
		# _bin_fft_job) never holds the full window's sums.
		self.p_sum = None
		self.p_cnt = None
		self.saw_data = False
		self._channel_cache = {}      # window length -> (bin_index, channels), see _channels_of

	@property
	def usable(self):
		return self.n_time >= 1

	def add(self, fdf):
		"""Fold one FFT frame (columns time/frequency/power) into the grid."""
		self.add_partial(self.partial(fdf))

	def add_partial(self, part):
		"""Fold one frame's partial (see partial) into the grid. Folding partials in file order gives exactly the
		grid add() would build."""
		if part is None:
			return
		first_col, power_sums, counts = part
		if self.p_sum is None:
			self.p_sum = np.zeros((self.n_time, self.n_chan), dtype=np.float64)
			self.p_cnt = np.zeros((self.n_time, self.n_chan), dtype=np.int64)
		stop_col = first_col + power_sums.shape[0]
		self.p_sum[first_col:stop_col] += power_sums
		self.p_cnt[first_col:stop_col] += counts
		self.saw_data = True

	def partial(self, fdf):
		"""One FFT frame's contribution to this grid, without touching it: (first_col, power_sums, counts), the
		per-cell power sums and counts over the frame's own column span starting at column first_col, or None
		when nothing lands. The FFT pool workers return these instead of the frame, so a file's spectra never
		leave its worker, only the cells they fall in."""
		if fdf is None or fdf.empty:
			return None
		fdf = fdf[(fdf['time'] >= self.start_ns64) & (fdf['time'] <= self.end_ns64)
		          & (fdf['frequency'] <= self.lpf_lim)]
		if fdf.empty:
			return None

		fdf = fdf.copy()
		# The DC bin (0 Hz) is counted at 1 Hz, since log bins cannot hold 0.
		fdf.loc[fdf['frequency'] == 0, 'frequency'] = 1

		channel_map = {freq: ShortIntervalPlotter._channelize(freq, self.bins)
		               for freq in fdf['frequency'].unique()}
		channels = fdf['frequency'].map(channel_map).values.astype(int)

		seconds = (fdf['time'].values.astype('datetime64[ns]').astype(np.int64)
		           - self.st_ns) / 1e9
		columns = np.floor(seconds / self.display_dt + 1e-9).astype(int)

		valid = (columns >= 0) & (columns < self.n_time) & (channels >= 0) & (channels < self.n_chan)
		valid_columns, valid_channels = columns[valid], channels[valid]
		if valid_columns.size == 0:
			return None
		power = fdf['power'].values[valid]

		# Bincount only over this frame's column span; add_partial adds it into
		# the grid slice, so the temporary never grows to the full window (same
		# approach as spike_biggest_burst_fft.stream_probe_matrix).
		first_col, last_col = int(valid_columns.min()), int(valid_columns.max())
		n_cols = last_col - first_col + 1
		flat_index = (valid_columns - first_col) * self.n_chan + valid_channels
		return (first_col,
		        np.bincount(flat_index, weights=power, minlength=n_cols * self.n_chan).reshape(n_cols, self.n_chan),
		        np.bincount(flat_index, minlength=n_cols * self.n_chan).reshape(n_cols, self.n_chan))

	def partial_from_windows(self, windows):
		"""partial(windows.frame()) computed from the windows themselves (ffttest.FileWindows), without the frame:
		the same cells and the same np.bincount over the same (cell, power) sequence, so the same partial bit for
		bit. Each window's rows share one column, so the column, the time test and the channels (one map per
		window length) are worked out per window rather than per row."""
		if not len(windows):
			return None
		times = windows.centres_ns.astype('datetime64[ns]')
		inside = np.nonzero((times >= self.start_ns64) & (times <= self.end_ns64))[0]
		if inside.size == 0:
			return None
		seconds = (windows.centres_ns[inside] - self.st_ns) / 1e9
		columns = np.floor(seconds / self.display_dt + 1e-9).astype(int)
		cell_columns, cell_channels, cell_power = [], [], []
		for window, column in zip(inside, columns):
			if column < 0 or column >= self.n_time:
				continue
			bin_index, channels = self._channels_of(windows.lengths[window])
			if channels.size:
				cell_columns.append(column)
				cell_channels.append(channels)
				cell_power.append(windows.power[window][bin_index])
		if not cell_columns:
			return None
		first_col = min(cell_columns)
		n_cols = max(cell_columns) - first_col + 1
		flat_index = np.concatenate([(column - first_col) * self.n_chan + channels
		                             for column, channels in zip(cell_columns, cell_channels)])
		power = np.concatenate(cell_power)
		return (first_col,
		        np.bincount(flat_index, weights=power, minlength=n_cols * self.n_chan).reshape(n_cols, self.n_chan),
		        np.bincount(flat_index, minlength=n_cols * self.n_chan).reshape(n_cols, self.n_chan))

	def _channels_of(self, length):
		"""(bin_index, channels) for windows of one ffttest._WindowLength: which of its kept bins this grid takes,
		and the channel of each -- partial()'s ceiling, its DC-at-1-Hz rule, _channelize and its channel test."""
		found = self._channel_cache.get(length.n_samples)
		if found is None:
			freqs = length.kept_freqs
			under_ceiling = np.nonzero(freqs <= self.lpf_lim)[0]
			kept = freqs[under_ceiling].copy()
			kept[kept == 0] = 1                     # the DC bin is counted at 1 Hz, as in partial()
			channel_of = {freq: ShortIntervalPlotter._channelize(freq, self.bins) for freq in np.unique(kept)}
			channels = np.array([channel_of[freq] for freq in kept], dtype=int)
			valid = (channels >= 0) & (channels < self.n_chan)
			found = self._channel_cache[length.n_samples] = (under_ceiling[valid], channels[valid])
		return found

	def result(self):
		"""The same 8-tuple _bin_fft_dataframe returns, or None if nothing landed."""
		if not self.saw_data:
			return None
		mean_g = np.full((self.n_time, self.n_chan), self.empty_fill)
		filled = self.p_cnt > 0
		mean_g[filled] = self.p_sum[filled] / self.p_cnt[filled]
		time_bins = np.arange(self.n_time + 1) * self.display_dt
		channel_edges = np.arange(self.n_chan + 1)
		return (mean_g, time_bins, channel_edges, self.bins, self.n_chan,
		        self.vmi, self.vma, self.display_dt)


def _bin_fft_job(job):
	"""FFT pool worker (event_export.prepare_export): one file's FFTs, binned into every window that file feeds.

	job is (fft_job, targets): fft_job the tuple ffttest._plan_fft_jobs builds (the one _compute_fft_job takes),
	targets [(target_id, (key, pad, start, end, binning, step)), ...]. The file's spectra are computed in memory by
	ffttest._file_windows, and each target gets _FftGrid.partial_from_windows of them -- the cells they fall in,
	which the parent folds into that window's grid. Nothing is written to disk. Returns {target_id: partial} for
	the targets anything landed in."""
	fft_job, targets = job
	file_args, key, instrument, mode, sample_rate, pad, n_expected, Df, step, _stream = fft_job
	# file_args[4] is the FFT pickle path, which this in-memory path never writes.
	curr_path, next_path, file_time, next_file_time = file_args[:4]
	prev_path, prev_file_time = file_args[5:7] if len(file_args) >= 7 else (None, None)
	spectra = _file_windows(curr_path, next_path, key, instrument, mode, sample_rate, pad, n_expected, Df,
	                        file_time, next_file_time, step, prev_path=prev_path, prev_file_time=prev_file_time)
	partials = {}
	for target_id, (target_key, target_pad, start, end, binning, target_step) in targets:
		bins, n_chan = ShortIntervalPlotter._analytic_log_bins(target_pad, binning.lpf_lim, binning.num_bins)
		target_partial = _FftGrid(target_key, target_pad, start, end, binning, target_step,
		                          bins, n_chan).partial_from_windows(spectra)
		if target_partial is not None:
			partials[target_id] = target_partial
	return partials


class ShortIntervalPlotter:
	"""
	Computes and plots log-binned power spectrograms for short time windows.

	Supports single-probe single-window via plot(...) and multi-probe x multi-window
	stacked grids via plot_probes(...).
	"""

	def __init__(self, data_dir: str, pickle_root: str, manifest_dir: str = None):
		self.data_dir    = data_dir
		self.pickle_root = pickle_root
		# None -> collect_fft_data/write_request_manifest write manifests under
		# pickle_root. Pass data_paths.INTERVAL_MANIFEST to keep them in their own
		# folder, apart from the pickle cache.
		self.manifest_dir = manifest_dir

	# ------------------------------------------------------------------
	# Public API
	# ------------------------------------------------------------------

	def plot(
		self,
		key:        str,
		pad:        float,
		start:      datetime,
		end:        datetime,
		lpf_lim:    float = 1000,
		num_bins:   int   = 40,
		display_dt: float = None,
		step:       float = 0.05,
		save_dir:   str   = None,
		download:   bool  = True,
	):
		"""Single-probe (MMS1) single-window wrapper around plot_probes.

		If `save_dir` is given, the figure is saved there instead of shown
		(see plot_probes for the filename convention) and the saved path is returned.
		"""
		return self.plot_probes(
			probes=[1], key=key, start=start, end=end,
			pad=pad, lpf_lim=lpf_lim, num_bins=num_bins,
			display_dt=display_dt, step=step, save_dir=save_dir,
			download=download,
		)

	def plot_batch(
		self,
		intervals: list,
		keys:      list = ('B', 'E'),
		save_dir:  str  = './out/spectrograms',
		probes:    list = None,
		**plot_kwargs,
	):
		"""
		One saved file PER FIELD (not per interval). Within each field's figure,
		every requested interval is its own chart laid out left to right, and
		every probe is its own chart laid out top to bottom -- see plot_intervals.

		intervals : list of (start, end) datetime pairs, in the order columns
		            should appear left to right
		keys      : field codes, one saved file per key, e.g. ('B', 'E')
		save_dir  : directory saved figures are written to
		probes    : probe numbers to include as rows (default [1])
		plot_kwargs : forwarded to plot_intervals (pad or df, lpf_lim, num_bins, display_dt, step)

		Returns the list of saved file paths, one per field.
		"""
		probes = probes if probes is not None else [1]
		paths = []
		for key in keys:
			path = self.plot_intervals(
				intervals=intervals, key=key, probes=probes,
				save_dir=save_dir, **plot_kwargs,
			)
			paths.append(path)
		return paths

	def plot_intervals(
		self,
		intervals: list,
		key:       str,
		probes:    list  = None,
		pad:       float = None,
		df:        float = None,
		lpf_lim:   float = 1000,
		num_bins:  int   = 40,
		display_dt       = None,
		step             = 0.05,
		save_dir:  str   = None,
		download:  bool  = True,
	):
		"""
		Draw ONE grid for a single field: columns = requested intervals, left to
		right in request order; rows = probes, top to bottom. One FFT window size
		(pad or df) is shared across every interval so the columns stay comparable.

		If `save_dir` is given, the figure is saved as one file covering every
		interval and probe for this field, and the saved path is returned.
		Otherwise the figure is shown interactively and None is returned.

		download=True: the acquisition phase runs first (see _acquire) for these
		probes over these intervals, and every cell then computes from what it
		left on disk, downloading nothing. download=False: set by callers (see
		plot_biggest_spikes.py) that already ran their own dedicated
		download/prewarm pass, so this never triggers a surprise real network
		call per (probe, interval) cell.
		"""
		if (pad is None) == (df is None):
			raise ValueError("Exactly one of `pad` or `df` must be provided.")
		pad = float(pad) if pad is not None else 1.0 / (2.0 * float(df))

		probes = probes if probes is not None else [1]
		if download:
			self._acquire(key, probes, intervals)
		n_rows = len(probes)
		n_cols = len(intervals)

		field = key[0]
		units = (
			r'\frac{\text{nT}^2}{\text{Hz}}'
			if field == 'B'
			else r'\frac{\text{mV}^2}{\text{m}^2 \cdot \text{Hz}}'
		)

		fig, axes = plt.subplots(
			nrows=n_rows, ncols=n_cols,
			figsize=(5 * n_cols, 4.0 * n_rows),
			squeeze=False, constrained_layout=True,
		)

		last_mappable = None
		for col, (start, end) in enumerate(intervals):
			for row, probe in enumerate(probes):
				ax = axes[row][col]
				result = self._compute_binned(
					key=key, pad=pad, start=start, end=end,
					binning=BinSpec(lpf_lim=lpf_lim, num_bins=num_bins,
					                display_dt=display_dt),
					step=step, probe=probe,
					download=False,       # acquired above, or by the caller
				)
				if result is None:
					ax.text(
						0.5, 0.5, f'No data\nMMS{probe}',
						ha='center', va='center', transform=ax.transAxes,
					)
					ax.set_xticks([])
					ax.set_yticks([])
					if row == 0:
						ax.set_title(f'{start:%Y-%m-%d %H:%M:%S}')
					if col == 0:
						ax.set_ylabel(f'MMS{probe}')
					continue

				mean_g, time_bins, channel_edges, bins, n_chan, vmi, vma, display_dt_used = result
				mappable = self._draw_onto(
					ax=ax, mean_g=mean_g, time_bins=time_bins, ye=channel_edges,
					bins=bins, n_chan=n_chan, vmi=vmi, vma=vma,
					key=key, pad=pad, start=start, display_dt=display_dt_used,
					is_top_row=False,  # column header is the date (set below), not the window size
					is_bottom_row=(row == n_rows - 1),
					is_left_col=(col == 0),
					probe=probe,
				)
				last_mappable = mappable
				if row == 0:
					ax.set_title(f'{start:%Y-%m-%d %H:%M:%S}')

				# Free the big binned array ref held locally (matplotlib keeps its own copy inside pcolormesh)
				del mean_g, time_bins, channel_edges, bins, result

		fig.suptitle(
			fr'$|{field}|$ vs. Frequency vs. Time  $\left[{units}\right]$   '
			fr'({pad * 2:.3g} s window, $\Delta f = {int(1 / (pad * 2))}$ Hz)'
		)

		if last_mappable is not None:
			cbar = fig.colorbar(last_mappable, ax=axes, location='right', shrink=0.9)
			# Colour bar ticks are labelled with the power's log10 exponent.
			cbar.formatter = FuncFormatter(lambda x, pos: f'{int(np.log10(x))}')

		if save_dir is not None:
			os.makedirs(save_dir, exist_ok=True)
			# min/max over every interval's start AND end, so the filename covers
			# the true span even when columns are not in chronological order.
			span_start = min(interval[0] for interval in intervals)
			span_end   = max(interval[1] for interval in intervals)
			fname = (
				f'{key}_{span_start:%Y%m%d}_to_{span_end:%Y%m%d}'
				f'_n{len(intervals)}.png'
			)
			path = os.path.join(save_dir, fname)
			fig.savefig(path, dpi=150, bbox_inches='tight')
			plt.close(fig)
			return path

		plt.show()
		return None

	def plot_from_fft_data(
		self,
		fft_by_probe: dict,
		intervals:    list,
		key:          str,
		probes:       list  = None,
		pad:          float = None,
		df:           float = None,
		lpf_lim:      float = 1000,
		num_bins:     int   = 40,
		display_dt          = None,
		step                = 0.05,
		save_dir:     str   = None,
		fce_by_col_probe: dict = None,
		separate_files: bool = False,
		export_csv_dir: str = None,
		bins_readme_dir: str = None,
		csv_layout: str = 'wide',
		max_workers: int = 8,
	):
		"""
		STREAMED pipeline: draw the same columns-are-intervals/rows-are-probes
		grid plot_intervals draws, but from FFT data already computed in this
		process -- e.g. a caller that just called ffttest.prewarm() and has
		its {(key, probe): dataframe} return value in hand.

		Reading pickles from an earlier run is plot_intervals/_compute_binned's
		job (collect_fft_data). For 'stream' columns (the default) this method
		does no file I/O at all.

		fft_by_probe: {probe: dataframe}, already the correct field's data --
		the caller picks it out of prewarm's {(key, probe): df} return value,
		e.g. `{p: fft_data[(sig_key, p)] for p in probes}`. Each dataframe may
		span more than one interval's window: _bin_fft_dataframe filters each
		cell to its own time range, so only the timestamps in the data matter.

		intervals: list of (start, end) or (start, end, 'full') triples.
		Plain (start, end) (or an explicit 'stream' third element) draws that
		column from fft_by_probe -- built for narrow windows such as a spike
		search's WINDOW_S-second result. (start, end, 'full') instead draws the
		column via _stream_binned, which reads per-file FFT pickles off disk
		and bins as it goes. That is the only path in this class safe for a
		wide span (hours to months): fft_by_probe and _bin_fft_dataframe need
		the whole span's FFT rows in memory first, which runs out of memory
		for anything much wider than WINDOW_S. 'full' columns ignore
		fft_by_probe and read the on-disk pickle cache (download=False --
		callers that wide have already run their own prewarm pass).

		fce_by_col_probe: optional {(col_index, probe): (times_ns, fce_hz)}
		-- f_ce (electron cyclotron frequency) curve data, one entry per
		drawn column/probe cell, already scoped to that column's own
		[start, end] (see fce.collect_fce). This method does no FGM I/O of
		its own: the caller (e.g. plot_biggest_spikes.py) fetches it after
		its download pass and hands it in here. col_index is the index into
		`intervals`, whatever separate_files is -- see below.

		separate_files: False (default) -- one combined figure (rows =
		probes, columns = every interval) saved to (or shown as) a single
		file, and this method returns that one path (or None if save_dir is
		None). True instead saves ONE file PER INTERVAL (rows = probes,
		single column), named from that interval's own [start, end], and
		returns a LIST of paths (one per interval, in `intervals` order;
		with save_dir None each figure is shown and the list holds None per
		interval). col_index in fce_by_col_probe is never reset per output
		file, so the same f_ce data works in both modes.

		Intervals on which EVERY probe came back empty are dropped before
		drawing: no panel, no file, and no entry in the returned list (so a
		separate_files call can return fewer paths than there are intervals,
		or an empty list). An all-'No data' figure is noise, and no CSV was
		written for it either.

		export_csv_dir: optional. When given, this is this run's batch folder,
		and each drawn interval gets its own subfolder under
		export_csv_dir/csv/{key}/{start}-{end}/, holding one power CSV per
		calendar day per probe ('fft_{key}_{YYYYMMDD}_MMS{probe}.csv'). Per
		request so a run's intervals never share a folder, and per day so a
		'full' column spanning weeks does not become one unopenable file;
		plot_good_chunks writes the same layout. An interval crossing
		midnight is split at the boundary with no row dropped or duplicated
		(see fft_excel_export.split_rows_by_day). The 'csv/{key}' level keeps
		|B| and |E| apart; the caller makes a fresh batch folder per run (see
		plot_biggest_spikes.make_batch_run_dir), so runs never mix. None
		(default) writes no CSVs.

		bins_readme_dir: optional. When given, also writes ONE bin-index ->
		frequency-range README for this call (not per cell), with
		fft_excel_export.write_bins_readme, the same file
		spike_biggest_burst_fft.py writes. The bins come from the first cell
		that has data, in `intervals`/`probes` order; if no cell has data
		they are derived from (pad, lpf_lim, num_bins), which fully determine
		them anyway. One README per call is enough because every cell of a
		call shares pad, lpf_lim and num_bins. Named from the call's overall
		span (min/max across `intervals`), like the combined PNG. None
		(default) writes nothing.

		csv_layout: 'wide' (default) or 'tall' (~3x faster to_csv on a long
		window -- see fft_excel_export._probe_dataframe). Only matters when
		export_csv_dir is given.

		max_workers: thread count for the per-cell compute+CSV-export pass
		(Phase 1 below). Drawing (Phase 2) always runs single-threaded on
		the calling thread regardless of this value.

		Same grid/draw/save contract as plot_intervals (when separate_files
		is False).
		"""
		if (pad is None) == (df is None):
			raise ValueError("Exactly one of `pad` or `df` must be provided.")
		pad = float(pad) if pad is not None else 1.0 / (2.0 * float(df))

		probes = probes if probes is not None else [1]
		n_rows = len(probes)

		field = key[0]
		units = (
			r'\frac{\text{nT}^2}{\text{Hz}}'
			if field == 'B'
			else r'\frac{\text{mV}^2}{\text{m}^2 \cdot \text{Hz}}'
		)
		title = (
			fr'$|{field}|$ vs. Frequency vs. Time  $\left[{units}\right]$   '
			fr'({pad * 2:.3g} s window, $\Delta f = {int(1 / (pad * 2))}$ Hz)'
		)

		empty_fft = pd.DataFrame(columns=['time', 'frequency', 'power'])

		span_start = min(span[0] for span in intervals)
		span_end   = max(span[1] for span in intervals)

		# export_csv_dir is this run's batch folder, made fresh by the caller
		# (see plot_biggest_spikes.make_batch_run_dir). Each field gets its own
		# subfolder so |B| and |E| CSVs never mix:
		#   <batch>/csv/<field>/<start>-<end>/fft_<field>_<YYYYMMDD>_MMS<probe>.csv
		batch_csv_dir = None
		if export_csv_dir is not None:
			batch_csv_dir = os.path.join(export_csv_dir, 'csv', key)
			os.makedirs(batch_csv_dir, exist_ok=True)
			print(f'[CSV export] {key} CSV dir: {batch_csv_dir}', flush=True)
		if bins_readme_dir is not None:
			os.makedirs(bins_readme_dir, exist_ok=True)

		# 'full' cells go through _stream_binned, whose get_or_compute_fft
		# writes an FFT pickle when one is missing, with no lock of its own: two
		# writers racing on one pickle is the hazard ffttest.prewarm's per-file
		# dedup avoids. Callers normally prewarm the whole span first, so these
		# are cache reads, but nothing here enforces that, so 'full' cells take
		# one lock in turn. 'stream' cells never touch disk and run fully
		# parallel.
		full_mode_io_lock = threading.Lock()

		def _compute_cell(col, interval, probe):
			"""Compute one (interval, probe) cell's binned result and, if
			export_csv_dir was given, write its CSV. No matplotlib calls and
			no shared mutable state beyond the disk-write lock above, so this
			is safe to run from a thread pool (see Phase 1 below). Returns
			the same 8-tuple _stream_binned/_bin_fft_dataframe return, or
			None if there's no data for this cell."""
			start, end = interval[0], interval[1]
			column_mode = interval[2] if len(interval) > 2 else 'stream'
			if column_mode == 'full':
				with full_mode_io_lock:
					result = self._stream_binned(
						key=key, pad=pad, start=start, end=end,
						binning=BinSpec(lpf_lim=lpf_lim, num_bins=num_bins,
						                display_dt=display_dt),
						step=step, probe=probe,
						download=False,
					)
			else:
				probe_spectra = fft_by_probe.get(probe)
				if probe_spectra is None:
					probe_spectra = empty_fft
				result = self._bin_fft_dataframe(
					probe_spectra, key, pad, start, end,
					BinSpec(lpf_lim=lpf_lim, num_bins=num_bins, display_dt=display_dt), step)

			if result is None or batch_csv_dir is None:
				return result

			mean_g, time_bins, channel_edges, bins, n_chan, vmi, vma, display_dt_used = result
			from fft_excel_export import split_rows_by_day, export_day_to_csv
			# This request gets its own folder, and within it one file per
			# calendar day -- the layout plot_good_chunks writes, so a 'full'
			# column spanning weeks does not become one unopenable file.
			request_dir = os.path.join(
				batch_csv_dir, f'{start:%Y%m%dT%H%M%S}-{end:%Y%m%dT%H%M%S}')
			# 1 where a cell has data. With the default colour scale, vmi equals
			# the fill an empty cell holds (specs.EMPTY_FILL), so this marks
			# exactly the cells that had FFT rows.
			has_data = (mean_g != vmi).astype(int)
			for day, offsets, mean_block, count_block in split_rows_by_day(
					start, time_bins, mean_g, has_data):
				csv_path = export_day_to_csv(
					request_dir, key, probe, day, offsets, mean_block, count_block,
					n_chan, layout=csv_layout)
				print(f'[CSV export] wrote {csv_path}', flush=True)
			return result

		def _draw_cell(col, interval, probe, ax, is_left_col, is_bottom_row, result):
			"""Draw one already-computed (interval, probe) cell onto `ax`.
			col is always the GLOBAL index into `intervals` (for the
			fce_by_col_probe lookup) regardless of which figure/column ax
			physically sits in -- see separate_files docs above. Matplotlib
			is not safe to call concurrently against a shared Figure/Axes,
			so this (Phase 2) stays on the calling thread -- see
			_compute_cell for the parallel half. Returns the mappable, or
			None if there was no data to draw."""
			start = interval[0]
			if result is None:
				ax.text(
					0.5, 0.5, f'No data\nMMS{probe}',
					ha='center', va='center', transform=ax.transAxes,
				)
				ax.set_xticks([])
				ax.set_yticks([])
				if is_left_col:
					ax.set_ylabel(f'MMS{probe}')
				return None

			mean_g, time_bins, channel_edges, bins, n_chan, vmi, vma, display_dt_used = result
			fce_curve = fce_by_col_probe.get((col, probe)) if fce_by_col_probe else None
			mappable = self._draw_onto(
				ax=ax, mean_g=mean_g, time_bins=time_bins, ye=channel_edges,
				bins=bins, n_chan=n_chan, vmi=vmi, vma=vma,
				key=key, pad=pad, start=start, display_dt=display_dt_used,
				is_top_row=False,
				is_bottom_row=is_bottom_row,
				is_left_col=is_left_col,
				probe=probe,
				fce=fce_curve,
			)
			return mappable

		# Phase 1 (parallel): compute every (interval, probe) cell's binned
		# result and export its CSV. Each cell is independent (the one shared
		# resource is the 'full'-mode disk lock), so the per-cell cost -- FFT
		# binning plus to_csv, the slow part for a long 'full' column -- is
		# spread across max_workers threads. numpy/pandas and file I/O release
		# the GIL for most of this work, so threads give a real speed-up.
		cells = [
			(col, interval, probe)
			for col, interval in enumerate(intervals)
			for probe in probes
		]
		with ThreadPoolExecutor(max_workers=max_workers) as pool:
			futures = {
				(col, probe): pool.submit(_compute_cell, col, interval, probe)
				for col, interval, probe in cells
			}
			cell_results = {cell_key: future.result() for cell_key, future in futures.items()}

		# bins_readme_dir: written once, from the first cell with data in
		# `intervals`/`probes` order. Chosen here, after Phase 1, so the order
		# the threads finish in cannot change which cell's bins are documented.
		if bins_readme_dir is not None:
			first_result = None
			for col, _interval in enumerate(intervals):
				for probe in probes:
					cell_result = cell_results.get((col, probe))
					if cell_result is not None:
						first_result = cell_result
						break
				if first_result is not None:
					break
			# No cell had data -> bins/n_chan/display_dt_used stay None and
			# _write_bins_readme_for derives them from the settings, so every
			# field gets its README even when it has no data in the window.
			bins = n_chan = display_dt_used = None
			if first_result is not None:
				_, _, _, bins, n_chan, _, _, display_dt_used = first_result
			self._write_bins_readme_for(
				bins_readme_dir, key=key, pad=pad, lpf_lim=lpf_lim,
				num_bins=num_bins, span_start=span_start, span_end=span_end,
				bins=bins, n_chan=n_chan, display_dt=display_dt_used, step=step,
			)

		# Intervals where EVERY probe came back empty are dropped before any
		# drawing: an all-'No data' panel is noise, not a result, and it has no
		# CSV behind it either. Kept as (original_col, interval) pairs because
		# `col` is the key into fce_by_col_probe and cell_results -- renumbering
		# would pair columns with the wrong f_ce overlay.
		drawable = [
			(col, interval) for col, interval in enumerate(intervals)
			if any(cell_results.get((col, probe)) is not None for probe in probes)
		]
		n_skipped = len(intervals) - len(drawable)
		if n_skipped:
			print(f'[{key}] skipping {n_skipped} interval(s) with no data on any probe', flush=True)
		if not drawable:
			return [] if separate_files else None

		# Phase 2 (sequential, main thread): draw every cell from its
		# already-computed result -- see _draw_cell for why this can't run
		# on the thread pool too.
		if not separate_files:
			n_cols = len(drawable)
			fig, axes = plt.subplots(
				nrows=n_rows, ncols=n_cols,
				figsize=(5 * n_cols, 4.0 * n_rows),
				squeeze=False, constrained_layout=True,
			)

			last_mappable = None
			for grid_col, (col, interval) in enumerate(drawable):
				start = interval[0]
				for row, probe in enumerate(probes):
					mappable = _draw_cell(
						col, interval, probe, axes[row][grid_col],
						is_left_col=(grid_col == 0), is_bottom_row=(row == n_rows - 1),
						result=cell_results.pop((col, probe), None),
					)
					if mappable is not None:
						last_mappable = mappable
					if row == 0:
						ax = axes[row][grid_col]
						ax.set_title(f'{start:%Y-%m-%d %H:%M:%S}')

			fig.suptitle(title)
			if last_mappable is not None:
				cbar = fig.colorbar(last_mappable, ax=axes, location='right', shrink=0.9)
				cbar.formatter = FuncFormatter(lambda x, pos: f'{int(np.log10(x))}')

			if save_dir is not None:
				os.makedirs(save_dir, exist_ok=True)
				span_start = min(span[0] for _c, span in drawable)
				span_end   = max(span[1] for _c, span in drawable)
				fname = (
					f'{key}_{span_start:%Y%m%d}_to_{span_end:%Y%m%d}'
					f'_n{len(drawable)}.png'
				)
				path = os.path.join(save_dir, fname)
				fig.savefig(path, dpi=150, bbox_inches='tight')
				plt.close(fig)
				return path

			plt.show()
			return None

		# separate_files: one small (probes-tall, 1-wide) figure per interval,
		# each saved (or shown) on its own -- see docstring.
		results = []
		if save_dir is not None:
			os.makedirs(save_dir, exist_ok=True)
		for col, interval in drawable:
			start, end = interval[0], interval[1]
			fig, axes = plt.subplots(
				nrows=n_rows, ncols=1,
				figsize=(5, 4.0 * n_rows),
				squeeze=False, constrained_layout=True,
			)

			last_mappable = None
			for row, probe in enumerate(probes):
				mappable = _draw_cell(
					col, interval, probe, axes[row][0],
					is_left_col=True, is_bottom_row=(row == n_rows - 1),
					result=cell_results.pop((col, probe), None),
				)
				if mappable is not None:
					last_mappable = mappable
				if row == 0:
					axes[row][0].set_title(f'{start:%Y-%m-%d %H:%M:%S}')

			fig.suptitle(title)
			if last_mappable is not None:
				cbar = fig.colorbar(last_mappable, ax=axes, location='right', shrink=0.9)
				cbar.formatter = FuncFormatter(lambda x, pos: f'{int(np.log10(x))}')

			if save_dir is not None:
				fname = f'{key}_{start:%Y%m%dT%H%M%S}_{end:%Y%m%dT%H%M%S}.png'
				path = os.path.join(save_dir, fname)
				fig.savefig(path, dpi=150, bbox_inches='tight')
				plt.close(fig)
				results.append(path)
			else:
				plt.show()
				results.append(None)

		return results

	def plot_good_chunks(
		self,
		chunk_stream,
		key:       str,
		probes:    list,
		pad:       float = None,
		df:        float = None,
		lpf_lim:   float = 1000,
		num_bins:  int   = 40,
		display_dt       = None,
		step             = 0.05,
		save_dir:  str   = None,
		export_csv_dir: str = None,
		csv_layout: str = 'wide',
		bins_readme_dir: str = None,
	):
		"""STREAMED per-qf-chunk plotter: draw ONE figure per qf-good data
		chunk yielded by `chunk_stream` -- (chunk_start, chunk_end,
		{probe: [fft_pickle_path, ...]}, n_files) groups, exactly as
		ffttest.stream_good_chunk_ffts produces them. Probes are rows; every row shares the chunk's
		[chunk_start, chunk_end] window with t=0 pinned at chunk_start (the
		earliest good-qf start across the probes in the chunk), so a probe whose
		good data starts later simply begins further right. A probe with no data
		in the chunk draws a 'No data' row.

		This READS the FFT pickles the producer already wrote, one file at a
		time, via _bin_fft_files -- it does not receive the rows in memory. A
		single long quality-good burst is far too large to hold (tens of
		millions of rows for one probe). Paths cost nothing to pass and the
		accumulator folds each file in and drops it, so memory is flat in burst
		length. Styling goes through the shared _draw_onto, so a per-chunk
		image looks like every other spectrogram in this module. The stream
		overlaps FFT compute with drawing (stream_good_chunk_ffts keeps a
		process pool computing later files while this draws the current
		chunk), so each savefig runs while the next chunk's FFTs are being
		computed.

		A chunk on which EVERY probe binned to nothing is skipped entirely --
		no figure, no file, no entry in the returned list. An all-'No data'
		image is noise, and there is no CSV behind it either.

		save_dir given -> one PNG per drawn chunk under a per-date subfolder,
		save_dir/<YYYY-MM-DD>/{key}_{start}_{end}.png (grouped by the chunk's
		own start date), and returns the list of saved paths. save_dir None ->
		shows each and returns [None, ...].

		export_csv_dir given -> ALSO writes this request's power CSVs there, ONE
		FILE PER CALENDAR DAY PER PROBE (fft_{key}_{YYYYMMDD}_MMS{probe}.csv).
		Per-day rather than per-chunk because a chunks request routinely spans
		weeks: one file for the whole span would be unopenable, while one file
		per chunk would scatter hundreds of tiny files with no natural way to
		scan a date. A burst that crosses midnight is split at the boundary and
		contributes to BOTH days' files, with day N+1 continuing exactly where
		day N stopped -- no row is dropped, duplicated, or re-binned across the
		seam (see fft_excel_export.split_rows_by_day).

		Rows are buffered per (day, probe) and flushed when the stream moves
		past that day, so each file is written once, complete, with its own
		max_power/min_power summary. That is safe precisely because
		stream_good_chunk_ffts yields in strictly ascending chunk_start order:
		once a chunk from a later day arrives, no earlier day can gain rows.
		Buffering is cheap: each chunk's grid spans only its own burst, so a day
		holds only the minutes that recorded burst data, not 24 h of grid.

		bins_readme_dir given -> writes this request's bin-index -> frequency
		map alongside, so the CSVs' bin_N columns are interpretable. Derived
		from lpf_lim/num_bins/pad alone, so it is written even for a request
		whose probes turn out to have no data at all.
		"""
		if (pad is None) == (df is None):
			raise ValueError("Exactly one of `pad` or `df` must be provided.")
		pad = float(pad) if pad is not None else 1.0 / (2.0 * float(df))

		probes = probes if probes is not None else [1]
		n_rows = len(probes)

		field = key[0]
		units = (
			r'\frac{\text{nT}^2}{\text{Hz}}'
			if field == 'B'
			else r'\frac{\text{mV}^2}{\text{m}^2 \cdot \text{Hz}}'
		)
		title = (
			fr'$|{field}|$ vs. Frequency vs. Time  $\left[{units}\right]$   '
			fr'({pad * 2:.3g} s window, $\Delta f = {int(1 / (pad * 2))}$ Hz)'
		)

		if save_dir is not None:
			os.makedirs(save_dir, exist_ok=True)
		if export_csv_dir is not None:
			os.makedirs(export_csv_dir, exist_ok=True)

		# Per-(day, probe) row buffers awaiting flush, plus the newest day the
		# stream has reached. See the docstring for why buffer-then-flush is
		# both safe (strictly ascending stream) and cheap.
		day_rows = {}         # (day_midnight, probe) -> [(offsets_s, mean, cnt)]
		day_n_chan = {}       # (day_midnight, probe) -> n_chan for that buffer
		newest_day = None

		def _flush_days(before_day=None):
			"""Write out every buffered day strictly older than `before_day`
			(all of them when None -- the end-of-stream drain)."""
			if export_csv_dir is None:
				return
			from fft_excel_export import export_day_to_csv
			for day_key in sorted([k for k in day_rows if before_day is None or k[0] < before_day]):
				blocks = day_rows.pop(day_key)
				day, probe = day_key
				n_channels = day_n_chan.pop(day_key)
				offsets = np.concatenate([block[0] for block in blocks])
				means   = np.vstack([block[1] for block in blocks])
				counts  = np.vstack([block[2] for block in blocks])
				# Chunks arrive in ascending order, but a day can still collect
				# blocks from several of them -- sort so the file's rows read
				# in time order regardless.
				order = np.argsort(offsets, kind='stable')
				csv_path = export_day_to_csv(
					export_csv_dir, key, probe, day,
					offsets[order], means[order], counts[order], n_channels,
					layout=csv_layout,
				)
				print(f'[CSV export] wrote {csv_path}', flush=True)

		results = []
		for chunk_start, chunk_end, probe_paths, _n_files in chunk_stream:
			# A chunk every probe came back empty on is not drawn -- see the
			# same rule in plot_from_fft_data. Binning is what decides "empty"
			# (a probe can appear in `probe_paths` and still bin to nothing), so this
			# is resolved below, after the per-probe pass, by discarding the
			# figure rather than by not creating it.
			fig, axes = plt.subplots(
				nrows=n_rows, ncols=1,
				figsize=(CHUNK_FIG_W, 4.0 * n_rows),
				squeeze=False, constrained_layout=True,
			)
			chunk_span_s = (chunk_end - chunk_start).total_seconds()

			last_mappable = None
			for row, probe in enumerate(probes):
				ax = axes[row][0]
				fft_paths = probe_paths.get(probe)
				result = (
					self._bin_fft_files(fft_paths, key, pad, chunk_start, chunk_end,
					                    BinSpec(lpf_lim=lpf_lim, num_bins=num_bins,
					                            display_dt=display_dt), step)
					if fft_paths else None
				)
				if result is None:
					ax.text(
						0.5, 0.5, f'No data\nMMS{probe}',
						ha='center', va='center', transform=ax.transAxes,
					)
					ax.set_xticks([])
					ax.set_yticks([])
					ax.set_ylabel(f'MMS{probe}')
					continue

				mean_g, time_bins, channel_edges, bins, n_chan, vmi, vma, display_dt_used = result

				# Buffer this probe's rows into their calendar days. has_data is
				# 1 where a cell has data: with the default colour scale, vmi
				# equals the fill an empty cell holds (specs.EMPTY_FILL), so
				# (mean_g != vmi) marks exactly the cells that had FFT rows.
				if export_csv_dir is not None:
					from fft_excel_export import split_rows_by_day
					has_data = (mean_g != vmi).astype(int)
					for day, offsets, mean_block, count_block in split_rows_by_day(
							chunk_start, time_bins, mean_g, has_data):
						day_key = (day, probe)
						day_rows.setdefault(day_key, []).append((offsets, mean_block, count_block))
						day_n_chan[day_key] = n_chan
						if newest_day is None or day > newest_day:
							newest_day = day

				mappable = self._draw_onto(
					ax=ax, mean_g=mean_g, time_bins=time_bins, ye=channel_edges,
					bins=bins, n_chan=n_chan, vmi=vmi, vma=vma,
					key=key, pad=pad, start=chunk_start, display_dt=display_dt_used,
					is_top_row=False,
					is_bottom_row=(row == n_rows - 1),
					is_left_col=True,
					probe=probe,
				)
				# Pin every row to the chunk's shared [0, chunk_span_s] window so
				# the per-probe start offsets stay visible and comparable (a probe
				# whose good data begins later sits further right). _draw_onto
				# sets ylim, not xlim; pcolormesh alone would autoscale x to each
				# row's own data extent and hide that offset.
				if chunk_span_s > 0:
					ax.set_xlim(0, chunk_span_s)
				last_mappable = mappable

			# last_mappable stays None only when NO probe produced a drawable
			# grid for this chunk -- an all-'No data' figure. Drop it.
			if last_mappable is None:
				plt.close(fig)
				print(f'Skipped (no data on any probe): {key} '
				      f'{chunk_start:%Y-%m-%d %H:%M:%S}-{chunk_end:%H:%M:%S}', flush=True)
				continue

			fig.suptitle(
				f'{title}\n{chunk_start:%Y-%m-%d %H:%M:%S} – {chunk_end:%H:%M:%S}'
			)
			cbar = fig.colorbar(last_mappable, ax=axes, location='right', shrink=0.9)
			cbar.formatter = FuncFormatter(lambda x, pos: f'{int(np.log10(x))}')

			if save_dir is not None:
				# One subfolder per calendar day (the chunk's own start date),
				# so a multi-day request's chunks group by date instead of
				# piling every day's images into one flat directory.
				day_dir = os.path.join(save_dir, f'{chunk_start:%Y-%m-%d}')
				os.makedirs(day_dir, exist_ok=True)
				fname = f'{key}_{chunk_start:%Y%m%d-T%H%M%S}_{chunk_end:%Y%m%d-T%H%M%S}.png'
				path = os.path.join(day_dir, fname)
				fig.savefig(path, dpi=150, bbox_inches='tight')
				plt.close(fig)
				results.append(path)
				print(f'Saved: {path}', flush=True)
			else:
				plt.show()
				results.append(None)

			# Every day older than the one this chunk reached is now complete
			# (the stream only moves forward), so write those files and free
			# their buffers before the next chunk's rows arrive.
			_flush_days(before_day=newest_day)

		# End of stream: whatever is still buffered is the final day (or days,
		# if the last chunk straddled midnight).
		_flush_days()

		# Written from lpf_lim/num_bins/pad alone, so a request whose probes
		# had no data at all still documents the binning its (empty) CSVs
		# would have used -- see the same fallback in plot_from_fft_data.
		if bins_readme_dir is not None:
			self._write_bins_readme_for(
				bins_readme_dir, key=key, pad=pad, lpf_lim=lpf_lim,
				num_bins=num_bins, display_dt=display_dt, step=step,
			)

		return results

	def plot_probes(
		self,
		probes:     list,
		key:        str,
		start:      datetime,
		end:        datetime,
		pad:        float = None,
		df:         float = None,
		lpf_lim:    float = 1000,
		num_bins:   int   = 40,
		display_dt = None,
		step            = 0.05,
		save_dir:   str  = None,
		download:   bool = True,
	):
		"""
		Draw a grid of spectrograms: rows = probes, columns = window choices.

		Exactly one of `pad` or `df` must be supplied (scalar or list). If `df`
		is given, internally pad = 1 / (2 * df) elementwise.

		Memory: per-cell compute -> channelize -> bin -> draw -> discard. Only
		the small binned mean_g persists (inside the pcolormesh).

		If `save_dir` is given, the figure is saved to
		`{save_dir}/{field}_{start}_{end}.png` (field-and-date differentiated so
		repeat requests never collide) instead of being shown, and the saved path
		is returned. Otherwise the figure is shown interactively and None is returned.

		download=True: the acquisition phase runs first (see _acquire) for these
		probes over [start, end]; every cell then computes without downloading.
		download=False: the caller already acquired -- see plot_intervals for why
		a caller with its own prewarm/download pass needs this.
		"""
		# --- Validate pad/df exclusivity ---
		if (pad is None) == (df is None):
			raise ValueError("Exactly one of `pad` or `df` must be provided.")

		def _as_list(value):
			if isinstance(value, (list, tuple, np.ndarray)):
				return list(value)
			return [value]

		if pad is not None:
			pads = [float(pad_value) for pad_value in _as_list(pad)]
		else:
			pads = [1.0 / (2.0 * float(resolution)) for resolution in _as_list(df)]

		n_cols = len(pads)

		# Broadcast step
		steps = _as_list(step)
		if len(steps) == 1:
			steps = steps * n_cols
		elif len(steps) != n_cols:
			raise ValueError(f"step length {len(steps)} must match pad/df length {n_cols}.")

		# Broadcast display_dt
		if display_dt is None:
			display_dts = [None] * n_cols
		else:
			given_display_dts = _as_list(display_dt)
			if len(given_display_dts) == 1:
				display_dts = given_display_dts * n_cols
			elif len(given_display_dts) != n_cols:
				raise ValueError(f"display_dt length {len(given_display_dts)} must match pad/df length {n_cols}.")
			else:
				display_dts = given_display_dts

		if download:
			self._acquire(key, probes, [(start, end)])
		n_rows = len(probes)

		field = key[0]
		units = (
			r'\frac{\text{nT}^2}{\text{Hz}}'
			if field == 'B'
			else r'\frac{\text{mV}^2}{\text{m}^2 \cdot \text{Hz}}'
		)

		fig, axes = plt.subplots(
			nrows=n_rows, ncols=n_cols,
			figsize=(5 * n_cols, 4.0 * n_rows),
			squeeze=False, sharex='col', constrained_layout=True,
		)

		last_mappable = None
		for col, (col_pad, col_step, col_display_dt) in enumerate(zip(pads, steps, display_dts)):
			for row, probe in enumerate(probes):
				ax = axes[row][col]
				result = self._compute_binned(
					key=key, pad=col_pad, start=start, end=end,
					binning=BinSpec(lpf_lim=lpf_lim, num_bins=num_bins, display_dt=col_display_dt),
					step=col_step, probe=probe,
					download=False,       # acquired above, or by the caller
				)
				if result is None:
					ax.text(
						0.5, 0.5, f'No data\nMMS{probe}',
						ha='center', va='center', transform=ax.transAxes,
					)
					ax.set_xticks([])
					ax.set_yticks([])
					if row == 0:
						ax.set_title(fr'$\Delta f = {int(1 / (col_pad * 2))}$ Hz')
					if col == 0:
						ax.set_ylabel(f'MMS{probe}')
					continue

				mean_g, time_bins, channel_edges, bins, n_chan, vmi, vma, display_dt_used = result
				mappable = self._draw_onto(
					ax=ax, mean_g=mean_g, time_bins=time_bins, ye=channel_edges,
					bins=bins, n_chan=n_chan, vmi=vmi, vma=vma,
					key=key, pad=col_pad, start=start, display_dt=display_dt_used,
					is_top_row=(row == 0),
					is_bottom_row=(row == n_rows - 1),
					is_left_col=(col == 0),
					probe=probe,
				)
				last_mappable = mappable

				# Free the big binned array ref held locally (matplotlib keeps its own copy inside pcolormesh)
				del mean_g, time_bins, channel_edges, bins, result

		fig.suptitle(fr'$|{field}|$ vs. Frequency vs. Time  $\left[{units}\right]$')

		if last_mappable is not None:
			cbar = fig.colorbar(last_mappable, ax=axes, location='right', shrink=0.9)
			cbar.formatter = FuncFormatter(lambda x, pos: f'{int(np.log10(x))}')

		if save_dir is not None:
			os.makedirs(save_dir, exist_ok=True)
			fname = f'{key}_{start:%Y%m%dT%H%M%S}_{end:%Y%m%dT%H%M%S}.png'
			path = os.path.join(save_dir, fname)
			fig.savefig(path, dpi=150, bbox_inches='tight')
			plt.close(fig)
			return path

		plt.show()
		return None

	# ------------------------------------------------------------------
	# Compute / draw helpers
	# ------------------------------------------------------------------

	def _bin_fft_dataframe(
		self,
		fdf,
		key:        str,
		pad:        float,
		start:      datetime,
		end:        datetime,
		binning:    BinSpec,
		step:       float,
		scale=None,
	):
		"""
		Bin an already-computed FFT DataFrame (columns time/frequency/power)
		into a display-ready channel/time grid for one (probe, pad) cell.
		Returns (mean_g, time_bins, ye, bins, n_chan, vmi, vma,
		display_dt_used), or None if no rows fall in [start, end]:

			mean_g           (n_time, n_chan) mean power per cell; empty cells
			                 hold specs.EMPTY_FILL for the field
			time_bins        n_time + 1 column edges, seconds since start
			ye               n_chan + 1 row edges: channel numbers 0..n_chan
			bins             upper frequency edge (Hz) of each channel
			n_chan           number of log-frequency channels
			vmi, vma         colour-scale limits
			display_dt_used  column width in seconds, after the widening below

		Every other binning path in this class returns the same 8-tuple.

		Pure binning math -- no file I/O, no CDF/pickle knowledge. `fdf` can
		span more than [start, end] (this does its own final time-filter),
		so a caller holding a broader already-computed range doesn't need to
		pre-slice precisely -- only real timestamps matter, not ordering.

		Shared by both data-gathering pipelines: _compute_binned (reads/
		computes via collect_fft_data) and plot_from_fft_data (data computed
		earlier in this process, no file access at all).
		"""
		display_dt = binning.display_dt
		if display_dt is None:
			display_dt = step
		elif display_dt < step:
			# A display column narrower than the FFT step leaves most columns with
			# no FFT centre in them (at 0.02 s over a 0.05 s step, 3 of every 5
			# columns would be no-data stripes). Only a smaller step gives finer
			# time resolution, so the column widens to the step instead.
			print(f'display_dt {display_dt} s is finer than the FFT step {step} s; '
			      f'using {step} s so every column has an FFT')
			display_dt = step
		span_s = (end - start).total_seconds()
		if span_s > 0:
			display_dt = max(display_dt, span_s / MAX_DISPLAY_COLS)

		scale = scale if scale is not None else PowerScale.for_field(key)
		vmi, vma = scale.as_tuple()
		empty_fill = empty_fill_for(key)   # no-data marker; independent of the scale
		bin_factor = binning.bin_factor

		# The frequency mask here is not cosmetic. The bin EDGES below are built
		# from the frequencies actually present in fdf, so an unmasked
		# full-spectrum frame would push the top edge out to Nyquist and
		# rescale the entire y-axis. Masking first reproduces exactly the edges
		# _analytic_log_bins derives from (pad, lpf_lim, num_bins).
		fdf = fdf[
			(fdf['time'] >= np.datetime64(start, 'ns')) &
			(fdf['time'] <= np.datetime64(end, 'ns')) &
			(fdf['frequency'] <= binning.lpf_lim)
		]
		if fdf.empty:
			return None

		fdf = fdf.copy()
		# The DC bin (0 Hz) is counted at 1 Hz, since log bins cannot hold 0.
		fdf.loc[fdf['frequency'] == 0, 'frequency'] = 1

		# Build log-frequency bins and channelize
		bins   = self._make_log_bins(fdf['frequency'].unique(), bin_factor, pad)
		n_chan = len(bins)

		channel_map  = {freq: self._channelize(freq, bins) for freq in fdf['frequency'].unique()}
		fdf['channel'] = fdf['frequency'].map(channel_map)

		start_ns = np.datetime64(start, 'ns').astype(np.int64)
		channel_edges = np.arange(n_chan + 1)

		# Time-bin range from the column's min/max directly, so no full-length
		# seconds array is built just to take its min/max (the per-row seconds
		# are computed block by block below). The transform is monotonic, so
		# the bin edges are the same either way.
		first_ns = int(fdf['time'].min().value)
		last_ns = int(fdf['time'].max().value)
		first_s = (first_ns - start_ns) / 1e9 + 1e-12
		last_s = (last_ns - start_ns) / 1e9 + 1e-12

		# Offset by display_dt/2 so the FFT times sit at bin centres
		time_bins    = np.arange(first_s - display_dt / 2, last_s + display_dt, display_dt)
		if len(time_bins) < 2:
			return None

		n_time = len(time_bins) - 1

		# Accumulate the (time-bin, channel) histogram in row blocks rather than
		# building full-length per-row index arrays for the whole chunk at once
		# -- see FFT_BIN_BLOCK_ROWS.
		row_times    = fdf['time'].values      # datetime64[ns] view -- sliced per block
		row_channels = fdf['channel'].values
		row_power    = fdf['power'].values
		n_rows       = len(fdf)
		sum_flat     = np.zeros(n_time * n_chan, dtype=np.float64)
		count_flat   = np.zeros(n_time * n_chan, dtype=np.int64)
		for block_start in range(0, n_rows, FFT_BIN_BLOCK_ROWS):
			block_end = min(block_start + FFT_BIN_BLOCK_ROWS, n_rows)
			block_seconds = (row_times[block_start:block_end].astype(np.int64) - start_ns) / 1e9 + 1e-12
			block_columns = np.digitize(block_seconds, time_bins) - 1
			block_channels = row_channels[block_start:block_end].astype(int)
			in_grid = ((block_columns >= 0) & (block_columns < n_time)
			           & (block_channels >= 0) & (block_channels < n_chan))
			flat_index = block_columns[in_grid] * n_chan + block_channels[in_grid]
			sum_flat += np.bincount(flat_index, weights=row_power[block_start:block_end][in_grid],
			                        minlength=n_time * n_chan)
			count_flat += np.bincount(flat_index, minlength=n_time * n_chan)

		sum_grid   = sum_flat.reshape(n_time, n_chan)
		count_grid = count_flat.reshape(n_time, n_chan)
		mean_g     = np.full((n_time, n_chan), empty_fill)
		filled     = count_grid > 0
		mean_g[filled] = sum_grid[filled] / count_grid[filled]

		# Drop the big intermediate DataFrame before returning
		del fdf, sum_flat, count_flat, sum_grid, count_grid, row_times, row_channels, row_power, channel_map, filled

		return (mean_g, time_bins, channel_edges, bins, n_chan, vmi, vma, display_dt)

	def _acquire(self, key, probes, intervals):
		"""The acquisition phase for a grid (acquisition.acquire), run before any
		cell is computed: every CDF the cells can open is downloaded, validated
		and, if corrupt, fetched again, so the computation after it never
		downloads, never validates and never meets a corrupt file.

		Only the probes asked for are requested, each in its own request.
		Intervals that overlap are acquired once, as one span -- merged by the
		same merge_bursts the manifests use -- so no file is fetched twice;
		intervals that don't are acquired apart, so the time between them is
		never downloaded."""
		for span in merge_bursts([DataInterval(start, end, None) for start, end in intervals]):
			acquire(key, probes, span.start, span.end, data_dir=self.data_dir, pickle_root=self.pickle_root)

	def _compute_binned(
		self,
		key:        str,
		pad:        float,
		start:      datetime,
		end:        datetime,
		binning:    BinSpec,
		step:       float,
		probe:      int,
		download:   bool = True,
	):
		"""
		READ-PICKLES pipeline for one (probe, pad) cell: fetch FFT data via
		ffttest.collect_fft_data (reads already-cached pickles, computes only
		what's missing) and bin it. Returns (mean_g, time_bins, ye, bins,
		n_chan, vmi, vma, display_dt_used) or None if no data found.

		Data gathering (CDF discovery, pickling, FFT computation/caching) is
		NOT this method's job -- that's collect_fft_data's. A plotting class
		has no business finding CDFs, writing pickles, or running FFT math
		itself.

		download=False: forwarded through to collect_fft_data's own
		find_cdf_files call -- see plot_intervals.
		"""
		spectra = collect_fft_data(
			self.data_dir, self.pickle_root, key, pad, start, end,
			lpf_lim=binning.lpf_lim, step=step, probe=probe, download=download,
			manifest_dir=self.manifest_dir,
		)
		return self._bin_fft_dataframe(spectra, key, pad, start, end, binning, step)

	def _stream_binned(
		self,
		key:        str,
		pad:        float,
		start:      datetime,
		end:        datetime,
		binning:    BinSpec,
		step:       float,
		probe:      int,
		download:   bool = False,
	):
		"""
		STREAMING pipeline for one (probe, pad) cell, safe for a span of any
		width (hours to months): bins one file's FFT rows into the display
		grid at a time, so peak memory is one file's FFT rows plus the grid
		-- flat in the length of [start, end], a week bins the same as a
		second. Bins the way stream_probe_matrix in spike_biggest_burst_fft.py
		does, but returns this class's 8-tuple so it feeds the same _draw_onto
		every other compute path here uses. _compute_binned (collect_fft_data)
		and _bin_fft_dataframe's fft_by_probe path both hold all of
		[start, end]'s FFT rows in memory before binning, which is fine at
		WINDOW_S (spike-search) scale but runs out of memory for a wide window.

		Unlike stream_probe_matrix (which drives ffttest.gen_fft), this reads
		per-file FFT pickles via get_or_compute_fft in this process, as
		collect_fft_data does. gen_fft starts its own process pools and a
		multiprocessing.Manager() on every call, and this method runs once per
		(interval, probe) cell (e.g. 2 fields x 4 probes x N 'full'
		intervals), so going through gen_fft would pay that start-up per cell
		-- slow, above all on Windows, where starting a process is expensive.
		Callers (plot_biggest_spikes.py) prewarm every FFT pickle first in one
		batched parallel pass, so every file here is a cache hit.

		It writes no interval manifest: a caller wide enough to need
		streaming has already written one in its prewarm pass.

		Returns the same 8-tuple _bin_fft_dataframe does, or None if no data.
		"""
		instrument, mode, sample_rate = field_burst('B' if key[0] == 'B' else 'E')   # E never follows B's selection

		n_expected = int(sample_rate * (pad * 2))
		Df         = 1.0 / (pad * 2)

		span_s = (end - start).total_seconds()
		display_dt = binning.display_dt
		if display_dt is None:
			display_dt = step
		if span_s > 0:
			display_dt = max(display_dt, span_s / MAX_DISPLAY_COLS)

		scale = PowerScale.for_field(key)

		# Bin edges built analytically -- unlike _bin_fft_dataframe, which
		# derives them from the frequencies in the data, streaming must size
		# the accumulator before the first file arrives. See _analytic_log_bins
		# (shared with the bin README).
		bins, n_chan = self._analytic_log_bins(pad, binning.lpf_lim, binning.num_bins)

		n_time = int(np.floor(span_s / display_dt + 1e-9)) + 1
		if n_time < 1:
			return None

		# Validated as discovered, seam neighbours included -- see ffttest.cdf_check.
		cdf_checker = cdf_check(key, probe, pickle_root=self.pickle_root)
		cdf_files = find_cdf_files(self.data_dir, instrument, mode, start, end, probe=probe, download=download,
		                           check=cdf_checker)
		if not cdf_files:
			return None

		data_files = find_local_cdfs(self.data_dir, instrument, mode, start, end, probe=probe,
		                             pickle_root=self.pickle_root, check=cdf_checker)
		if not data_files:
			return None

		grid = _FftGrid(key, pad, start, end, binning, step,
		                bins, n_chan, scale=scale)

		# Each file's neighbours come from disk, even at the request's ends, so
		# a window near a file seam borrows the same samples whatever the
		# request -- see pair_with_next_cdf.
		for (file_time, curr_path, prev_file_time, prev_path,
		     next_file_time, next_path) in pair_with_next_cdf(
				data_files, self.data_dir, instrument, mode, probe, check=cdf_checker):
			pickle_path = _fft_pickle_path(self.pickle_root, instrument, mode, pad, file_time, probe=probe,
			                               step=step)
			spectra = get_or_compute_fft(
				(curr_path, next_path, file_time, next_file_time, pickle_path,
				 prev_path, prev_file_time),
				key=key, inst=instrument, mode=mode, fs=sample_rate, pad=pad,
				n_expected=n_expected, Df=Df, step=step,
			)
			# No ceiling filter needed here: _FftGrid.add masks every frame to
			# the grid's lpf_lim on the way in.
			grid.add(spectra)
			del spectra

		return grid.result()

	def _bin_fft_files(
		self,
		fft_paths,
		key:        str,
		pad:        float,
		start:      datetime,
		end:        datetime,
		binning:    BinSpec,
		step:       float,
		scale=None,
	):
		"""Bin ALREADY-COMPUTED FFT pickles into the display grid, reading one
		file at a time. Same 8-tuple contract as _bin_fft_dataframe.

		The chunk path's counterpart to _stream_binned: identical accumulation
		(both drive _FftGrid), but the frames come from paths a producer has
		already computed rather than being computed here. That is why
		stream_good_chunk_ffts hands back paths instead of DataFrames -- the
		rows for one long burst do not fit in the parent process, and they are
		already on disk.

		A path that cannot be read is skipped rather than failing the whole
		chunk: one unreadable file should cost its own rows, not the image.
		"""
		bins, n_chan = self._analytic_log_bins(pad, binning.lpf_lim, binning.num_bins)
		grid = _FftGrid(key, pad, start, end, binning, step,
		                bins, n_chan, scale=scale)
		if not grid.usable:
			return None

		for pickle_path in fft_paths or ():
			try:
				spectra = pd.read_pickle(pickle_path)
			except Exception as exc:
				print(f'[bin] skipping unreadable FFT pickle {pickle_path}: '
				      f'{type(exc).__name__}: {exc}', flush=True)
				continue
			grid.add(spectra)
			del spectra

		return grid.result()

	def _draw_onto(
		self,
		ax,
		mean_g, time_bins, ye, bins, n_chan, vmi, vma,
		key, pad, start, display_dt,
		is_top_row: bool, is_bottom_row: bool, is_left_col: bool,
		probe: int,
		fce=None,
	):
		"""Draw one spectrogram cell onto `ax`. Returns the mappable for colorbar.

		fce: optional (times_ns, fce_hz) pair (see fce.collect_fce), already
		scoped to this cell's own [start, end] by the caller -- drawn as a
		curve on top of the pcolormesh via fce.overlay_fce. None/empty draws
		nothing. Imported lazily, only when actually overlaying, so this
		module does not depend on fce.py (an optional companion -- see its
		module docstring).
		"""
		norm = mpl.colors.LogNorm(vmin=vmi, vmax=vma)
		# Anything the mesh does not cover shows the colour of the scale's floor.
		ax.set_facecolor(plt.cm.jet(norm(vmi)))

		mappable = ax.pcolormesh(time_bins, ye, mean_g.T, norm=norm, cmap='jet')

		if fce is not None and fce[0].size:
			from fce import overlay_fce
			overlay_fce(ax, start, bins, fce[0], fce[1])

		# Y-axis: show 10, 100, 1000 Hz ticks where they fall within the bins,
		# and start the view at the 10 Hz channel. Set AFTER pcolormesh/overlay:
		# ax.plot() (the overlay) autoscales the view when added, which would
		# widen it back out to the full [0, n_chan] extent.
		tick_freqs = [freq for freq in [10, 100, 1000] if freq <= bins[-1]]
		tick_channels = [self._channelize(freq, bins) for freq in tick_freqs]
		ax.set_ylim(bottom=self._channelize(10, bins), top=n_chan)
		ax.yaxis.set_major_locator(FixedLocator(tick_channels))
		ax.set_yticklabels([str(freq) for freq in tick_freqs])

		if is_left_col:
			ax.set_ylabel(f'MMS{probe}\nFrequency (Hz)')
		if is_bottom_row:
			ax.set_xlabel('Time (s)')
		if is_top_row:
			ax.set_title(
				fr'{pad * 2:.3g} s window, '
				fr'$\Delta f = {int(1 / (pad * 2))}$ Hz'
			)

		return mappable

	# ------------------------------------------------------------------
	# Private helpers
	# ------------------------------------------------------------------

	@classmethod
	def _analytic_log_bins(cls, pad: float, lpf_lim: float, num_bins: int):
		"""(bins, n_chan) derived from the settings alone -- no FFT data required.

		The FFT grid's frequencies are multiples of Df = 1/(2*pad) up to
		lpf_lim, so the log-bin edges are fully determined by (pad, lpf_lim,
		num_bins) before a single sample is read. _stream_binned needs that to
		size its accumulator before the first file arrives; the bin README
		needs it because it describes the binning, which exists whether or not
		any probe has data in the window. Shared so both get the same edges.
		"""
		Df = 1.0 / (pad * 2)
		bin_factor = lpf_lim ** (1 / num_bins)
		grid_freqs = np.unique((np.round(np.arange(0, lpf_lim / Df + 1)) * Df).astype(int))
		grid_freqs = grid_freqs[(grid_freqs >= 0) & (grid_freqs <= lpf_lim)]
		grid_freqs[grid_freqs == 0] = 1
		bins = cls._make_log_bins(grid_freqs, bin_factor, pad)
		return bins, len(bins)

	def _write_bins_readme_for(self, bins_readme_dir, key, pad, lpf_lim, num_bins,
	                           span_start=None, span_end=None,
	                           bins=None, n_chan=None, display_dt=None, step=0.05):
		"""Write this request's bin-index -> frequency-range README.

		bins/n_chan/display_dt come from an actually-computed cell when there
		was one (so the file reports the exact grid that was drawn/exported);
		otherwise they are derived from the settings via _analytic_log_bins,
		so a field whose probes had no data in the window still gets its
		README.

		Filename carries the span when given; callers writing into a folder
		already named for the request (the per-request CSV folders) omit it.
		"""
		os.makedirs(bins_readme_dir, exist_ok=True)
		if bins is None or n_chan is None:
			bins, n_chan = self._analytic_log_bins(pad, lpf_lim, num_bins)
		from fft_excel_export import write_bins_readme
		meta = {
			'field': key,
			'inst': 'scm' if key[0] == 'B' else 'edp',
			'day': span_start,
			'start': span_start, 'end': span_end, 'pad': pad,
			'df': 1.0 / (2 * pad), 'lpf_lim': lpf_lim, 'num_bins': num_bins,
			'display_dt': display_dt if display_dt is not None else step,
		}
		if span_start is not None and span_end is not None:
			name = f'{key}_{span_start:%Y%m%d}_to_{span_end:%Y%m%d}_bins_README.md'
		else:
			name = f'{key}_bins_README.md'
		path = os.path.join(bins_readme_dir, name)
		write_bins_readme(path, bins, n_chan, meta)
		return path

	@staticmethod
	def _make_log_bins(freqs, bin_factor: float, pad: float) -> list:
		"""Build logarithmically-spaced frequency bin edges from unique frequency values.

		freqs is sorted ascending first: the index walk below assumes freqs[-1] is
		the top frequency. pandas' .unique() returns values in order of appearance,
		not sorted, so passing it unsorted would make the top edge some arbitrary
		mid-band frequency (non-monotonic edges that never reach lpf_lim).

		The walk starts at the top frequency and divides the INDEX by bin_factor
		for each next edge down. The frequencies are evenly spaced (multiples of
		Df), so that divides the frequency too, giving log-spaced edges. The
		lowest frequency is always the bottom edge. Returns the edges ascending,
		as ints (Hz)."""
		freqs = np.unique(np.asarray(freqs))
		Df = 1 / (pad * 2)
		edge_index = len(freqs) - 1
		edges = []
		while freqs[edge_index] >= Df and edge_index > 0:
			edges.append(int(freqs[edge_index]))
			edge_index = int(edge_index // bin_factor)
		edges.append(int(freqs[0]))
		edges.reverse()
		return edges

	@staticmethod
	def _channelize(x, bins: list) -> int:
		"""Map a frequency value to its log-bin channel index: channel i holds
		(bins[i-1], bins[i]] and channel 0 holds bins[0]. A frequency outside
		the edges maps to 0."""
		if x == bins[0]:
			return 0
		for i in range(1, len(bins)):
			if bins[i - 1] < x <= bins[i]:
				return i
		if x == bins[-1]:
			return len(bins) - 1
		return 0
