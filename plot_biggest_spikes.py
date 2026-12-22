"""
Batch driver: FFTs, spectrogram images, CSVs and interval manifests for the
requests in REQUESTS. The app's event export imports its PAD, NUM_BINS,
EVENT_GAP_S, TRUST_GOOD_PICKLES and probes, so those settings are shared.

Every request has its whole [start, end] computed into FFTs, for every field and
probe, by ffttest's parallel long-interval path, whatever its mode. A request can
span a few seconds or more than a week. The mode decides what is drawn:

  ('spike', start, end)     Also find the whistler-band spike in [start, end]:
                             a WINDOW_S-second window slides across the span,
                             scored by total FFT power in WHISTLER_BAND, and
                             the best window becomes one column of the saved
                             spectrogram grid. Searched separately for each
                             field, in that field's own data: B's column shows
                             B's biggest spike and E's shows E's, which may be
                             far apart in time. The search only picks what to
                             draw; it never limits what is computed. The column
                             is drawn from FFTs streamed back in Phase 2 (a
                             short WINDOW_S-second span). A field with no burst
                             data in [start, end] gets no column at all, not an
                             empty one.

  ('full', start, end)      A graph column of the whole [start, end] span.
                             Streaming a wide span back the way 'spike' does
                             runs out of memory, so these columns are drawn by
                             ShortIntervalPlotter._stream_binned, which bins the
                             FFT pickles Phase 1 wrote one file at a time;
                             memory stays flat whatever the span.

  ('calculate', start, end) Only the full-interval FFTs and the interval
                             manifest: no spike search, no graph column.

  ('chunks', start, end)     One image per quality-good chunk in [start, end],
                             not a grid column. A chunk is a contiguous run of
                             data the CDF's own quality flag marks good (SCM
                             qf=='GGG', EDP quality>=2); files whose good spans
                             overlap in time are the same burst even when their
                             start stamps differ across probes. Chunks are found
                             separately for each field from its own quality
                             flag, so an E burst with no B counterpart still
                             gets its images and CSVs, and neither field is
                             drawn over the other's intervals. Each chunk is
                             one PNG with the probes stacked as rows; t=0 is the
                             earliest good start in the chunk, so a probe that
                             starts later sits further right. The FFT pool keeps
                             computing later files while a chunk is drawn (see
                             ffttest.stream_good_chunk_ffts and
                             ShortIntervalPlotter.plot_good_chunks). 'chunks'
                             requests have their own streaming pass and are not
                             part of the grid or the Phase 1 prewarm.
                             Output: <batch>/images/<field>/<YYYY-MM-DD>/
                             <field>_<start>_<end>.png  (in this run's batch
                             folder, one subfolder per calendar day, beside
                             csv/, intervals/ and the bins README; not ./out)
                             Its manifests are per probe like every other
                             request's (see WRITE_MANIFEST), not per chunk: a
                             chunk spans probes, so it cannot say when one
                             probe started or stopped.

Every entry also takes an optional trailing show_fce bool (True when left out),
e.g. ('spike', start, end, False). It controls only whether that request's
columns get the f_ce overlay (see fce.py). FGM is downloaded for every request
either way, because the download pass does not know what will be drawn; False
just skips that request's collect_fce slice and the overlay.

Run: python plot_biggest_spikes.py
Output: ./out/spectrograms/B_..._nN.png and E_..._nN.png (N = number of
'spike' + 'full' requests; 'calculate' requests contribute no plot column).
"""
import os
import queue
import threading
from datetime import datetime, timedelta

import numpy as np

from short_interval import ShortIntervalPlotter
from spike_biggest_burst_fft import find_whistler_spike, field_spec
from ffttest import prewarm, find_cdf_files, stream_good_chunk_ffts, field_burst, SEGMENT_GAP_SECONDS
from acquisition import acquire
from fce import collect_fce
from data_paths import DATA_DIR, PICKLE_ROOT, INTERVAL_MANIFEST, BATCH_DIR
try:
	from spectro.data_intervals import (
		write_burst_manifest, write_burst_manifest_readable, merge_bursts, DataInterval)
except ImportError:
	from src.spectro.data_intervals import (
		write_burst_manifest, write_burst_manifest_readable, merge_bursts, DataInterval)

REF_FIELD     = 'B'              # only feeds ref_spec below, which nothing reads: each field's spike search uses its own data (see main)
WHISTLER_BAND = (150, 500)       # Hz — where whistler-mode tones typically show up
PAD           = 0.25             # half-window (s); matches spike_biggest_burst_fft's burst PAD
WINDOW_S      = 10.0             # length (s) of the sliding spike-search window
NUM_BINS      = 25               # fewer log-frequency channels than the 40 default -> readable y-axis
SAVE_DIR      = './out/spectrograms'
# Interval manifests. In this run's batch folder:
#   <batch>/intervals/<start>-<end>/<field>_mms<probe>.txt
# One folder per request ('chunks' requests too), holding at most 4 probes x 2
# fields = 8 files: within a request, only the probes differ in when their data
# start and stop. Rows are start / end / duration_s / n_files. These names have
# no version: a batch is one run's snapshot, so it cannot go stale.
#
# Grid ('spike'/'full'/'calculate') manifests are computed into the cross-run
# cache at data_paths.INTERVAL_MANIFEST and copied here. Only the cache names
# carry _v<MANIFEST_VERSION>: a rerun whose cache entry is newer than every
# source CDF skips recomputing it, and a version bump changes the name, so an
# entry in an older format is never taken for current. 'chunks' manifests are
# written straight here with no cache entry: their segments come out of the
# streaming pass that runs anyway, so a cache would save nothing.
WRITE_MANIFEST = True
# Recorded intervals closer than this (s) are one physical event and share one
# manifest row. It is ffttest.SEGMENT_GAP_SECONDS, the event gap every path uses.
# Good scb and dce data has no gaps between about 0.65 s and 4 s, inside files or
# between them, so any value in that band groups them the same way. The shorter
# gaps are EDP's quality flag flickering inside a burst; real burst boundaries
# are 10 s or more, mostly minutes. schb records in short snippets and does have
# good gaps of 1.5-2 s, which split here. The 3-5 s holes in B are SCM's zeroed
# convolution edges (flag 'ZZZ', 2 s each side of a processing boundary), never
# good data. The value is written into each manifest's header, so a reader can
# tell a real boundary from a gap below the threshold.
EVENT_GAP_S = SEGMENT_GAP_SECONDS
# Also write <field>_mms<probe>.duration.txt beside each manifest: start and
# duration, no end column. The manifest itself already has start, end and
# duration.
MANIFEST_DURATION_COPY = False
SEPARATE_INTERVAL_FILES = True # True -> one file per interval instead of one combined grid per field
EXPORT_CSV    = True  # write this run's power CSVs into its batch folder: one folder per request under csv/<field>/, one CSV per calendar day per probe inside it -- see make_batch_run_dir
CSV_LAYOUT    = 'wide'           # 'wide' (default, timestamp columns) or 'tall' (much faster to write on a long window) -- see fft_excel_export._probe_dataframe
EXPORT_BINNING = True            # write the bin-index -> frequency-range README alongside the plot -- see plot_from_fft_data's bins_readme_dir

# Where the quality-good data boundaries come from (SCM qf=='GGG', EDP
# quality>=2: the same test ffttest._cdf_to_df applies to the FFT input).
# Despite the name, no data pickles are involved; the CDFs are read directly.
#   False -- read each CDF's quality variable every run, through
#            _scm_good_segments / _edp_good_segments. Use it to rule out a fault
#            in the sidecar code.
#   True  -- read them from each CDF's good-run sidecar
#            (ffttest._segments_via_sidecar): run boundaries only, computed from
#            the CDF's time and quality variables the first time and kept.
#            Skips a full Epoch and quality-array read per file and probe on
#            every later run, the main cost of a wide 'chunks' request.
#
# True is safe when data has changed: ffttest._invalidate_if_stale checks every
# sidecar against its CDF's mtime before anything reads it, so a re-downloaded
# CDF gets its runs recomputed (and the FFT pickles from that CDF are checked
# against the same mtime) whatever this flag says. That stat per file is cheap;
# the quality-array read it saves is not.
TRUST_GOOD_PICKLES = True

# Per-field frequency ceiling (Hz). EDP's useful ceiling is lower than SCM's (see
# main.py); the commented-out line is that lower setting.
#FIELD_LPF_LIM = {'B': 1000, 'E': 500}
FIELD_LPF_LIM = {'B': 3000, 'E': 3000}

probes = [1, 2, 3, 4]
ref_probe = probes[0]
ref_spec  = field_spec(REF_FIELD)   # nothing reads this (see REF_FIELD). ref_probe is used: each field's spike search scores on that probe.

# spike for plotting biggest spike in interval, full for plotting the entire
# interval, calculate for the whole thing with no graph column, chunks for one
# image per good-data chunk. Optional trailing show_fce bool per entry
# (default True) -- see module docstring.
REQUESTS = [
	('spike', datetime(2021, 2, 23), datetime(2021, 2, 24)),
	('spike', datetime(2021, 3, 2),  datetime(2021, 3, 3)),
	('chunks', datetime(2021, 2, 23, 11, 7, 33), datetime(2021, 3, 2, 11, 7, 33))
]


def _missing_instruments(start, end):
	"""Which of this request's instruments (scm, edp, fgm) have no local CDF for
	at least one probe. Local only, no network. Returns the (inst, mode) pairs
	still needed; empty when every instrument has some local data for every probe.

	Per instrument, not one answer for the whole request: a request missing only
	fgm must not download scm and edp again, since each already-local instrument
	would cost a network round trip for no new data. FGM is checked like B and E
	because collect_fce (fce.py) needs it for the f_ce overlay."""
	import time as _time_mod  # for the timing prints below
	missing = []
	for instrument, mode in (field_burst('B')[:2], field_burst('E')[:2], ('fgm', '')):   # B: scb or schb
		started = _time_mod.monotonic()
		instrument_missing = any(
			not find_cdf_files(DATA_DIR, instrument, mode, start, end, probe=probe, download=False)
			for probe in probes
		)
		if instrument_missing:
			missing.append((instrument, mode))
			print(f'[_missing_instruments] {instrument} missing after {_time_mod.monotonic() - started:.2f}s', flush=True)  # timing diagnostic
		else:
			print(f'[_missing_instruments] {instrument} existence-check ({len(probes)} probes) took {_time_mod.monotonic() - started:.2f}s', flush=True)  # timing diagnostic
	return missing


# The acquisition phase's field letter for each instrument.
_LETTER = {'scm': 'B', 'edp': 'E', 'fgm': 'F'}


def _validate_present(start, end, missing):
	"""The acquisition phase's validation for the instruments this request already
	has on disk (acquisition.acquire, download=False): every CDF the request can
	open is checked once, before anything reads it. One that fails is deleted and
	counted, and its instrument joins `missing`, so the download worker fetches it
	again, up to the 5 downloads acquire allows. Returns `missing`."""
	for instrument, mode in (field_burst('B')[:2], field_burst('E')[:2], ('fgm', '')):   # B: scb or schb
		if (instrument, mode) in missing:
			continue
		acquired = acquire(_LETTER[instrument], probes, start, end, data_dir=DATA_DIR, pickle_root=PICKLE_ROOT,
		                   download=False)
		if acquired.unresolved:
			missing.append((instrument, mode))
	return missing


def _download_request(start, end, missing):
	"""Acquire only the instruments _missing_instruments or _validate_present
	marked missing for this request (see _missing_instruments for why).
	acquisition.acquire downloads each one for every probe, validates every CDF
	it can open and fetches a corrupt one again, before the request reaches the
	compute queue."""
	import time as _time_mod  # for the timing print below
	for instrument, mode in missing:
		started = _time_mod.monotonic()
		acquire(_LETTER[instrument], probes, start, end, data_dir=DATA_DIR, pickle_root=PICKLE_ROOT)
		print(f'[_download_request] {instrument} acquire took {_time_mod.monotonic() - started:.2f}s', flush=True)  # timing diagnostic


def _download_worker(download_queue, compute_queue):
	"""The only thread that downloads. Takes jobs one at a time off
	download_queue, so downloads never overlap, and nothing else in this script
	calls acquire(download=True), so no lock is needed. When a request's
	download is done, it goes on compute_queue for the main thread."""
	while True:
		job = download_queue.get()
		if job is None:
			return
		index, mode, start, end, show_fce, missing = job
		_download_request(start, end, missing)
		compute_queue.put((index, mode, start, end, show_fce))


def _tee_chunk_bounds(stream, sink):
	"""Not called anywhere.

	Passes a stream_good_chunk_ffts stream on to the plotter while recording
	each chunk's (start, end, n_files) in `sink`. A chunk spans the probes (one
	PNG with the probes stacked as rows), so its bounds are a union that cannot
	say when one probe started; the per-probe manifest is built from
	stream_good_chunk_ffts' segments_sink instead. This records what was drawn
	rather than what was recorded.
	"""
	for chunk_start, chunk_end, probe_df, n_files in stream:
		sink.append((chunk_start, chunk_end, n_files))
		yield chunk_start, chunk_end, probe_df, n_files


def make_batch_run_dir():
	"""Create and return this run's batch folder, data_paths.BATCH_DIR/<launch
	time stamp>/. It is named by launch time, not by the data span, so running
	the same REQUESTS again makes a new folder and never overwrites an earlier
	batch. All of this run's outputs go under it:
	  <batch>/csv/<field>/<request-span>/fft_<field>_<YYYYMMDD>_MMS<probe>.csv
	                                    (one folder per request, one CSV per
	                                     calendar day per probe inside it; a
	                                     'chunks' request's folder also holds
	                                     its own <field>_bins_README.md)
	  <batch>/intervals/<start>-<end>/<field>_mms<probe>.txt
	                                    (one folder per request, one manifest
	                                     per probe per field inside it, names
	                                     unversioned -- grid requests' copies
	                                     come from the cross-run cache at
	                                     data_paths.INTERVAL_MANIFEST, which is
	                                     the only place a version appears)
	  <batch>/<field>_<span>_bins_README.md               (grid requests)"""
	batch_dir = os.path.join(BATCH_DIR, f'{datetime.now():%Y%m%dT%H%M%S}')
	os.makedirs(batch_dir, exist_ok=True)
	return batch_dir


def main():
	plotter = ShortIntervalPlotter(data_dir=DATA_DIR, pickle_root=PICKLE_ROOT)

	# One batch folder for the whole run, made first so the manifest copies
	# (prewarm, below) and the CSV/README export (plot_from_fft_data, further
	# down) all go in the same place.
	batch_dir = make_batch_run_dir()
	manifest_batch_dir = os.path.join(batch_dir, 'intervals')
	print(f'[batch] this run -> {batch_dir}', flush=True)

	download_queue = queue.Queue()
	compute_queue = queue.Queue()
	worker = threading.Thread(target=_download_worker, args=(download_queue, compute_queue), daemon=True)
	worker.start()

	# Pass 1: one quick sweep over the requests, in order. Each request goes on
	# exactly one queue: straight to compute when every instrument it needs is
	# local, otherwise to the download worker with the list of missing
	# instruments. Neither blocks. show_fce is True when an entry leaves it out.
	for index, request in enumerate(REQUESTS):
		mode, start, end = request[0], request[1], request[2]
		show_fce = request[3] if len(request) > 3 else True
		missing = _validate_present(start, end, _missing_instruments(start, end))
		if not missing:
			compute_queue.put((index, mode, start, end, show_fce))
		else:
			download_queue.put((index, mode, start, end, show_fce, missing))

	# Pass 2: collect the compute jobs as they become ready, in completion order,
	# which need not be REQUESTS order (a later request needing no download can be
	# ready before an earlier one that is still downloading). When this returns,
	# every request's data is local; nothing has been computed yet.
	pending = [compute_queue.get() for _ in range(len(REQUESTS))]

	download_queue.put(None)  # stop signal
	worker.join()

	# 'chunks' requests have their own streaming pass (end of main), so drawing
	# overlaps their FFT computation; they are not in the grid or the Phase 1
	# prewarm below.
	chunk_pending = [job for job in pending if job[1] == 'chunks']
	grid_pending  = [job for job in pending if job[1] != 'chunks']

	# Phase 1: compute every grid request's window, for every field and probe, in
	# shared job pools (see ffttest.prewarm). Requests may overlap; jobs are
	# deduplicated per file, so no CDF or FFT pickle is submitted twice however
	# many requests need it.
	#
	# Every window is stream=False, 'spike' windows too: this pass writes every
	# file's FFT pickle and returns nothing. A 'spike' window is a whole day only
	# so find_whistler_spike (below) has room to search; that search reads the
	# per-file pickles itself, and only a WINDOW_S-second slice is plotted.
	# Streaming whole days back over IPC for every probe and field runs out of
	# memory.
	warm_windows = [(start, end, False) for _, _, start, end, _ in grid_pending]
	warm_specs = [
		(field_spec(field)['sig_key'], probe, PAD, FIELD_LPF_LIM[field], warm_windows)
		for field in ['B', 'E']
		for probe in probes
	]
	prewarm(DATA_DIR, PICKLE_ROOT, warm_specs, manifest_dir=INTERVAL_MANIFEST,
	        manifest_batch_dir=manifest_batch_dir if WRITE_MANIFEST else None,
	        write_manifest=WRITE_MANIFEST, manifest_duration_copy=MANIFEST_DURATION_COPY,
	        event_gap_s=EVENT_GAP_S, trust_good_pickles=TRUST_GOOD_PICKLES)

	for _index, mode, _start, _end, _show_fce in grid_pending:
		if mode not in ('spike', 'full', 'calculate'):
			raise ValueError(f"REQUESTS entry has unknown mode {mode!r} (expected 'spike', 'full', or 'calculate')")

	# Every grid request's FFT pickles now exist, so the spike searches below
	# read them instead of computing.
	#
	# From here on everything is per field. B and E are separate instruments
	# whose bursts need not coincide: an E burst can be minutes from the nearest B
	# burst, or on a day with no B burst at all. So each field has its own spike
	# search over its own data, and its own intervals, f_ce slices, plots and
	# CSVs. A field's intervals are never taken from the other field; the two
	# share only the Phase 1 computation above.
	paths = []
	for field in ['B', 'E']:
		spec    = field_spec(field)
		sig_key = spec['sig_key']

		results = [None] * len(REQUESTS)
		for index, mode, start, end, show_fce in grid_pending:
			if mode == 'spike':
				# Searched in this field's data, scored on this field's power.
				try:
					# lpf_lim does not change the result: the FFT pickles hold the
					# full spectrum and only WHISTLER_BAND is scored.
					spike_start, spike_end, _power = find_whistler_spike(
						ref_probe, sig_key, start, end, spec,
						band=WHISTLER_BAND, pad=PAD, window_s=WINDOW_S, download=False,
						lpf_lim=FIELD_LPF_LIM[field],
					)
				except FileNotFoundError as exc:
					# No burst files, or no band power, for this field in this
					# request's span: normal for a field that was not recording.
					# The interval is dropped rather than drawn as an empty panel.
					print(f'[{field}] no spike window in '
					      f'{start:%Y-%m-%d %H:%M:%S}-{end:%Y-%m-%d %H:%M:%S}: {exc}', flush=True)
					continue
				results[index] = (spike_start, spike_end, 'spike', show_fce)
			elif mode == 'full':
				results[index] = (start, end, 'full', show_fce)

		intervals = [entry for entry in results if entry is not None]
		if not intervals:
			print(f'[{field}] no intervals with data -- nothing drawn', flush=True)
			continue

		# Phase 2: stream back only the short 'spike' windows about to be
		# plotted, for fft_by_probe. 'full' columns are not streamed: a whole
		# [start, end] span through this in-memory path runs out of memory, so
		# ShortIntervalPlotter.plot_from_fft_data draws them with _stream_binned,
		# which bins Phase 1's pickles one file at a time. Phase 1 already wrote
		# every file these windows need, so this reads pickles rather than
		# computing, and WINDOW_S x len(intervals) is small enough to hold.
		plot_windows = [(col_start, col_end, True) for col_start, col_end, kind, _show_fce in intervals if kind == 'spike']
		fft_data = {}
		if plot_windows:
			# This field only: the windows were found in this field's data.
			plot_specs = [
				(sig_key, probe, PAD, FIELD_LPF_LIM[field], plot_windows)
				for probe in probes
			]
			# write_manifest=False: this pass reads the same files Phase 1
			# recorded, clipped to the plotted window, so its manifest would add
			# nothing the request's own manifest lacks. Which window was plotted
			# is already in the PNG and CSV names.
			fft_data = prewarm(DATA_DIR, PICKLE_ROOT, plot_specs, write_manifest=False,
			                   trust_good_pickles=TRUST_GOOD_PICKLES)

		# f_ce (electron cyclotron frequency) overlay data. Its source is FGM, not
		# B or E, but the windows are this field's own intervals, so it is sliced
		# per field.
		#
		# One collect_fce call per probe over the union of the show_fce intervals,
		# then sliced in memory per column. Separate calls per column would each
		# pick their own start file cheaply (download=False, no bounds check; see
		# ffttest._pick_start_anchor), and a pick that lands on a stale file at a
		# column's edge leaves that column empty while a wider call finds the data.
		# One read per probe means every column of that probe sees the same data.
		#
		# A column whose request has show_fce=False adds nothing to the union and
		# gets no entry, so plot_from_fft_data's fce_by_col_probe.get((col, probe))
		# misses and the cell has no overlay (see ShortIntervalPlotter._draw_onto).
		fce_cols = [
			(col, start, end)
			for col, (start, end, _kind, show_fce) in enumerate(intervals)
			if show_fce
		]
		fce_by_col_probe = {}
		if fce_cols:
			union_start = min(col_start for _, col_start, _ in fce_cols)
			union_end   = max(col_end for _, _, col_end in fce_cols)
			for probe in probes:
				times_ns, fce_hz = collect_fce(DATA_DIR, PICKLE_ROOT, union_start, union_end,
				                               probe=probe, download=False)
				for col, start, end in fce_cols:
					in_col = (times_ns >= np.datetime64(start, 'ns')) & (times_ns <= np.datetime64(end, 'ns'))
					fce_by_col_probe[(col, probe)] = (times_ns[in_col], fce_hz[in_col])

		fft_by_probe = {probe: fft_data.get((sig_key, probe)) for probe in probes}
		result = plotter.plot_from_fft_data(
			fft_by_probe=fft_by_probe, intervals=intervals, key=field, probes=probes,
			pad=PAD, lpf_lim=FIELD_LPF_LIM[field], num_bins=NUM_BINS,
			save_dir=SAVE_DIR, fce_by_col_probe=fce_by_col_probe,
			separate_files=SEPARATE_INTERVAL_FILES,
			export_csv_dir=batch_dir if EXPORT_CSV else None,
			csv_layout=CSV_LAYOUT,
			bins_readme_dir=batch_dir if EXPORT_BINNING else None,
		)
		# With SEPARATE_INTERVAL_FILES, plot_from_fft_data returns a list of
		# paths (one per interval) instead of one path; both are flattened here.
		# An interval whose probes all came back empty is not drawn, so the list
		# can be shorter than `intervals`, or empty.
		saved = [path for path in (result if SEPARATE_INTERVAL_FILES else [result]) if path is not None]
		paths.extend(saved)
		for path in saved:
				print(f'Saved: {path}')

	# 'chunks' requests: one PNG per quality-good chunk, probes as rows, each
	# drawn as its FFTs come back from the pool, so drawing overlaps computation.
	# Each request computes its own FFTs through stream_good_chunk_ffts, which is
	# why chunk_pending is not in the Phase 1 prewarm. Their downloads already ran
	# through the download worker, so discovery here is download=False.
	for index, mode, start, end, show_fce in chunk_pending:
		for field in ['B', 'E']:
			sig_key   = field_spec(field)['sig_key']
			chunk_dir = os.path.join(batch_dir, 'images', field)
			# segments_sink is filled with this field's good spans per probe before
			# the first chunk is yielded (see stream_good_chunk_ffts). The manifest
			# is built from it, not from the chunk bounds: a chunk spans the probes
			# (one PNG, probes stacked as rows), so its bounds are a union and
			# cannot show when each probe's data starts and stops.
			probe_segments = {}
			probe_recorded = {}      # the same files' recorded runs, for the manifest's recorded table
			stream = stream_good_chunk_ffts(
				DATA_DIR, PICKLE_ROOT, sig_key, probes, PAD, start, end,
				lpf_lim=FIELD_LPF_LIM[field], download=False,
				trust_good_pickles=TRUST_GOOD_PICKLES,
				segments_sink=probe_segments, recorded_sink=probe_recorded,
			)
			# This request's CSV folder, named for the request span, with one CSV
			# per calendar day inside it (see plot_good_chunks). The bin README
			# goes in the same folder, beside the CSVs whose bin_N columns it
			# explains.
			request_csv_dir = os.path.join(
				batch_dir, 'csv', field,
				f'chunks_{start:%Y%m%dT%H%M%S}-{end:%Y%m%dT%H%M%S}')
			saved = plotter.plot_good_chunks(
				stream,
				key=field, probes=probes, pad=PAD,
				lpf_lim=FIELD_LPF_LIM[field], num_bins=NUM_BINS,
				save_dir=chunk_dir,
				export_csv_dir=request_csv_dir if EXPORT_CSV else None,
				csv_layout=CSV_LAYOUT,
				bins_readme_dir=request_csv_dir if EXPORT_BINNING else None,
			)
			for path in saved:
				print(f'Saved (chunk): {path}')
			# The same layout as every other request's manifests: one folder named
			# for the request span, one file per (probe, field) inside it.
			if WRITE_MANIFEST and probe_segments:
				request_manifest_dir = os.path.join(
					manifest_batch_dir,
					f'{start:%Y%m%dT%H%M%S}-{end:%Y%m%dT%H%M%S}')
				os.makedirs(request_manifest_dir, exist_ok=True)
				for probe in sorted(probe_segments):
					# Clip to the request window and merge this probe's own
					# segments into contiguous bursts. merge_bursts counts distinct
					# source files for n_files, so n_files means this probe's files,
					# as in a grid request's manifest, not a total across probes.
					def _clipped(runs):
						clipped = []
						for run_start, run_end, file_time in runs:
							run_start = max(run_start, start)
							run_end = min(run_end, end)
							if run_start < run_end:
								clipped.append(DataInterval(run_start, run_end, str(file_time)))
						return clipped
					good_intervals = _clipped(probe_segments[probe])
					if not good_intervals:
						continue
					gap = timedelta(seconds=EVENT_GAP_S)
					bursts = merge_bursts(good_intervals, tol=gap)
					# Second table: where the instrument recorded, whatever the
					# quality, grouped the same way.
					recorded = merge_bursts(_clipped(probe_recorded.get(probe, [])), tol=gap)
					manifest_path = os.path.join(request_manifest_dir, f'{field}_mms{probe}.txt')
					write_burst_manifest(manifest_path, bursts, event_gap=gap, recorded=recorded)
					if MANIFEST_DURATION_COPY:
						write_burst_manifest_readable(
							os.path.join(request_manifest_dir, f'{field}_mms{probe}.duration.txt'),
							bursts)
					print(f'Saved (chunk manifest): {manifest_path}')


# On Windows, multiprocessing's 'spawn' start method (used by the FFT process
# pools) re-imports this script in every worker process. Without this guard,
# each worker would run the whole request loop, starting pools of its own,
# instead of only the task it was given.
if __name__ == '__main__':
	main()
