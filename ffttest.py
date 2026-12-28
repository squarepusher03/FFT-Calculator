"""The FFT engine and burst-CDF plumbing for MMS SCM (B) and EDP (E) burst data.

Finds the CDFs covering a time range (downloading gaps when asked), validates
them, reads their quality-good samples (or the preprocessed archive's copy),
keeps good-run boundaries in small per-CDF sidecars, writes the interval
manifests, and computes sliding Hann-windowed one-sided PSDs per file, borrowing
samples across file seams so every window is full. FFT pickles live in a
per-process scratch folder that is deleted when the request ends.
"""
from datetime import datetime, timedelta

import os
import glob
import re
import shutil
import threading
import multiprocessing
import atexit
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from functools import partial, lru_cache
from multiprocessing import Manager

import cdf_validation          # the per-CDF validation database (pass/fail, refetch count, sidecar)

_corrupted_log_lock = threading.Lock()

# Serializes attempt_download for callers that trigger downloads directly
# (fce.py, short_interval.py, spike_biggest_burst_fft.py). Callers that route
# every download through one worker thread (plot_biggest_spikes.py) never
# contend on it.
_download_lock = threading.Lock()

# Time limit on one SDC download call, in seconds: after it, sdc.download starts
# no new file and returns FAILED (the files it got stay). It bounds how long one
# call can hold _download_lock.
DOWNLOAD_TIMEOUT_S = 900

# When repairing a gap at the `start` boundary, the download asks for a little
# earlier than `start`: a burst can begin just before `start` and run across
# it, and a query starting exactly at `start` would miss it. Only the download
# request is widened; anchor selection and the manifest still clip to the
# requested `start` (cdf_data_intervals' clip_start).
GAP_FILL_LOOKBACK = timedelta(minutes=1)

# Cache versions, per instrument. A pickle whose version sidecar does not match
# (or that has no sidecar) is deleted and rebuilt the next time it is touched
# (_invalidate_if_stale). The source file's mtime is checked first, so changed
# input data is caught without these numbers; bump an instrument's version only
# when the code that builds its pickles changes what they hold (a filter, a
# column, a unit, the window-fill rule, a sample rate). Keyed by instrument so
# that a change to one instrument rebuilds only that instrument's cache.
DATA_PICKLE_VERSION = {   # raw per-file CDF->DataFrame conversion (_cdf_to_df)
	'scm': 2,
	'edp': 4,
	'fgm': 2,
}
FFT_PICKLE_VERSION = {    # per-file FFT computation (_compute_file_ffts)
	'scm': 4,
	'edp': 5,
	'fgm': 3,
}

# Lowest EDP quality tier accepted as real data. EDP Data Products Guide v1.3,
# Table 4: 3 good / 2 OK, use with some caution / 1 bad, use with caution /
# 0 very bad or no data.
#
# 2, not 3: per Table 5 of that guide only two conditions force tier 2, bit 6
# "ASPOC is emitting non-zero current" and bit 8 "asymmetric probe
# configuration (e.g. MMS4 after 2016-06-12)". Neither corrupts a sample.
# ASPOC is the ion emitter that controls spacecraft charging, so it biases the
# DC spacecraft-potential baseline, not AC wave content at hundreds of Hz.
# ASPOC can run for a whole day (bitmask 64 on every sample), and a tier-3-only
# rule would then leave nearly every EDP file empty. Every tier-1 cause is a
# real defect (bad bias settings, saturation from low density, probe in the
# ADP boom shadow, bias sweeps, a maneuver) and tier 0 is disabled or
# saturated probes, so 1 and 0 stay excluded.
#
# SCM needs no such setting: its qf is only 'GGG' or 'ZZZ', and 'ZZZ' samples
# are all-zero readings from the L1B->L2 filter's zero-padded convolution
# edge, so qf == 'GGG' already means good.
EDP_MIN_QUALITY = 2

import numpy as np
import pandas as pd

# Heavy libraries (matplotlib, scipy) are imported inside the functions that
# use them, never at module scope. Windows process pools use the 'spawn' start
# method, so every worker re-imports this module and its imports before its
# first job: a module-scope heavy import costs each worker its memory whether
# or not the worker uses it. With too small a pagefile the workers die during
# import ("The paging file is too small"), which the parent sees only as
# BrokenProcessPool.
#
# The burst sample rates, in Hz, come from spectro/instrument_spec.py (see the
# note there for why 8192 and not the 8191.887 the timestamps step at). A light
# import (dataclasses, enum, numpy).
try:
	from spectro.instrument_spec import B_BURST, BurstRate, E_SAMPLE_RATE, SAMPLE_RATE, field_burst
except ImportError:
	from src.spectro.instrument_spec import B_BURST, BurstRate, E_SAMPLE_RATE, SAMPLE_RATE, field_burst

# Worker count for every process pool in this module. Each worker is a fresh
# interpreter that re-imports numpy and pandas (and whatever the entry point
# imports), so this multiplies memory as well as CPU. Windows defaults lower
# because 'spawn' pays that import cost per process. PLASMA_MAX_WORKERS
# overrides it; lower it if you see BrokenProcessPool.
MAX_POOL_WORKERS = int(os.environ.get('PLASMA_MAX_WORKERS', 4 if os.name == 'nt' else 8))


def _pool_map(fn, jobs, max_workers, what):
	"""ProcessPoolExecutor.map, returned as a list, with a readable failure.

	A worker that dies during its own import (see the import note above) reaches
	the parent only as BrokenProcessPool, which names neither the cause nor the
	fix. This turns it into an error that does.
	"""
	try:
		with ProcessPoolExecutor(max_workers=max_workers) as pool:
			return list(pool.map(fn, jobs))
	except BrokenProcessPool as exc:
		raise RuntimeError(
			f'{what}: a worker process died before returning a result '
			f'(max_workers={max_workers}). The usual cause is memory: each worker '
			f'is a separate interpreter that re-imports this module tree, so N '
			f'workers cost roughly N times one process. Retry with a smaller pool '
			f'(PLASMA_MAX_WORKERS=2) or raise the Windows pagefile.'
		) from exc


def _pool_imap(fn, jobs, max_workers, what, cancelled=None, ahead=None, poll_s=0.25):
	"""Yield fn(job) for each job, in job order, computed on a process pool that a cancel can stop.

	At most `ahead` jobs (default two per worker) are handed to the pool beyond the one being waited for, so the
	results waiting in this process stay bounded however many jobs there are. cancelled() is asked between
	results and every poll_s while one is awaited; once it is true nothing more is submitted, the jobs not yet
	started are cancelled, the ones a worker already holds are waited for (their results dropped), and the
	generator returns. The pool is always shut down and its workers joined before this returns or raises, so no
	worker outlives the call. A worker that dies is reported as _pool_map reports it."""
	from collections import deque
	from concurrent.futures import wait as _wait
	ahead = ahead or 2 * max_workers
	jobs = iter(jobs)
	pending = deque()
	pool = ProcessPoolExecutor(max_workers=max_workers)
	try:
		def fill():
			# Submit the next jobs until `ahead` are pending or the jobs run out.
			while len(pending) < ahead:
				for job in jobs:
					pending.append(pool.submit(fn, job))
					break
				else:
					return
		fill()
		while pending:
			oldest = pending[0]
			while True:
				if cancelled is not None and cancelled():
					return
				if oldest.done():
					break
				_wait((oldest,), timeout=poll_s)
			pending.popleft()
			result = oldest.result()
			fill()
			yield result
	except BrokenProcessPool as exc:
		raise RuntimeError(
			f'{what}: a worker process died before returning a result (max_workers={max_workers}). The usual '
			f'cause is memory -- see _pool_map. Retry with a smaller pool (PLASMA_MAX_WORKERS=2) or raise the '
			f'Windows pagefile.') from exc
	finally:
		pool.shutdown(wait=True, cancel_futures=True)


def _bounds_key(inst):
	"""Map a discovery instrument name to the key cdf_time_bounds expects."""
	return 'E' if inst == 'edp' else ('F' if inst == 'fgm' else 'B')


def _do_download(inst, mode, probe, trange, data_dir):
	"""Download one instrument's burst files over trange with pyspedas, into data_dir.

	Run in its own subprocess (acquisition's SDC path) so that a stalled call
	can be killed on timeout. A top-level function, so that it pickles for
	multiprocessing.Process under Windows' 'spawn' start method.
	"""
	import time as _time_mod  # for the timing lines printed below
	import_t0 = _time_mod.monotonic()
	try:
		try:
			from pyspedas import mms          # pyspedas < ~2.x: mms at the top level
		except ImportError:
			from pyspedas.projects import mms  # pyspedas >= ~2.x: moved under .projects
		try:
			from pytplot import del_data      # older releases: separate pytplot package
		except ImportError:
			from pyspedas import del_data      # newer releases: bundled into pyspedas itself
	except ImportError:
		return
	print(f'[_do_download] {inst} {trange} -- pyspedas/pytplot import took {_time_mod.monotonic() - import_t0:.2f}s', flush=True)

	# pyspedas saves to its own mms_config.CONFIG['local_data_dir'], which
	# defaults to the relative path 'pydata' under this subprocess's working
	# directory. Discovery scans the absolute data_dir, so a download left
	# there would never be found. Point pyspedas at data_dir before downloading.
	try:
		try:
			from pyspedas.mms_config import CONFIG as mms_cfg  # pyspedas < ~2.x
		except ImportError:
			from pyspedas.projects.mms.mms_config import CONFIG as mms_cfg  # pyspedas >= ~2.x
		mms_cfg['local_data_dir'] = data_dir
	except Exception:
		pass  # best-effort; a failed override still leaves the download attempt itself intact

	call_t0 = _time_mod.monotonic()
	try:
		# datatype=mode asks for the mode discovery scans
		# (mms{probe}/{inst}/brst/l2/{mode}). Without it pyspedas uses its own
		# default, which for SCM burst data is schb (16384 Hz), not scb.
		#
		# probe is a list of probe-number strings, even for one probe:
		# pyspedas logs in once per call and loops over the probes in that
		# session, so one call for N probes costs one login.
		if inst == 'edp':
			mms.edp(probe=probe, trange=trange, time_clip=True, data_rate='brst', datatype=mode, latest_version=True, no_update=False)
		elif inst == 'fgm':
			mms.fgm(probe=probe, trange=trange, time_clip=True, data_rate='brst', datatype=mode, latest_version=True, no_update=False)
		else:
			mms.scm(probe=probe, trange=trange, time_clip=True, data_rate='brst', datatype=mode, latest_version=True, no_update=False)
		del_data()
	except Exception as exc:
		print(f'Download attempt for {inst} {trange} failed: {type(exc).__name__}: {exc}')
	print(f'[_do_download] {inst} {trange} -- mms.{inst}()+del_data() took {_time_mod.monotonic() - call_t0:.2f}s', flush=True)


def attempt_download(inst, mode, probe, start, end, data_dir):
	"""Best-effort download of [start, end] for one instrument and one or more probes.

	data_dir must be the absolute path the caller scans afterward (e.g.
	find_cdf_files' data_dir): the files are saved there.

	`probe` is one probe (int or str) or a list of probes.

	Only one download runs at a time in the process (_download_lock, taken in
	acquisition._fetch), whichever thread asks. Concurrent downloads were not
	faster, and pyspedas loads into a global tplot store that two threads must
	not share. Callers get concurrency by overlapping one download with other
	work in another thread.

	Failures, including pyspedas not being installed, are swallowed: the
	caller scans the disk again and treats "nothing new arrived" as no data.

	Public so that callers can prefetch a range in a background thread before
	find_cdf_files would block on it (plot_biggest_spikes.py).
	"""
	import time as _time_mod  # for the timing line printed at the end
	call_t0 = _time_mod.monotonic()
	probe_list = [str(probe_number) for probe_number in probe] if isinstance(probe, (list, tuple)) else [str(probe)]
	trange = [start.strftime('%Y-%m-%d/%H:%M:%S'), end.strftime('%Y-%m-%d/%H:%M:%S')]

	# Every download goes through acquisition._fetch: it takes _download_lock,
	# waits out the shared SDC pacer's gap, repeats a refused listing, and lets
	# what arrived set the next gap. A 429 page that arrived under a CDF's name
	# is deleted here, uncounted, as acquire() deletes one. One call per probe,
	# as acquire() makes them. Imported here because acquisition imports this
	# module.
	import acquisition
	lock_t0 = _time_mod.monotonic()
	field_letter = {'scm': 'B', 'edp': 'E', 'fgm': 'F'}.get(inst, inst)
	for probe_number in probe_list:
		result = acquisition.Acquired(field_letter, (int(probe_number),), start, end)
		# The download source comes from the settings file: CDAWeb (8 files at a time) unless it says 'sdc'.
		_status, arrived = acquisition._fetch(acquisition._default_downloader(), inst, mode, (int(probe_number),),
		                                      start, end,
		                                      data_dir, result, lambda: False, print)
		for path in sorted(arrived_path for paths in arrived.values() for arrived_path in paths):
			if acquisition._is_rate_limit_page(acquisition._head(path)):
				acquisition._remove(path, 'an SDC rate-limit (429) page, not counted', print)
	print(f'[attempt_download] {inst} {trange} -- lock wait {lock_t0 - call_t0:.2f}s, spawn+run {_time_mod.monotonic() - lock_t0:.2f}s, total {_time_mod.monotonic() - call_t0:.2f}s', flush=True)


# ---------------------------------------------------------------------------
# the preprocessed archive (preproc_archive): every reader of a B or E burst CDF asks it first
# ---------------------------------------------------------------------------
#
# An archived CDF keeps its path (preproc_archive.virtual_path): _scan_cdf_files lists it where it was, and
# each reader below takes the archive's row when the archive is on and holds one for that path, whether or not
# the CDF is still on disk. The row holds exactly what the CDF readers take from the file (every record's time,
# the quality-good mask, and |field| at each good record), so a reader gives the same values either way. With
# the archive off (the default) none of this opens anything and every reader reads the CDF.

def _archive_on():
	"""True when the settings turn the preprocessed archive on."""
	import preproc_archive
	return preproc_archive.enabled()


def _archived_row(path, key, signal=False):
	"""preproc_archive.Archived for this B or E burst CDF path, or None: the archive off, a data pickle, FGM, or
	no verified current row for the path."""
	if key[0] not in ('B', 'E') or str(path).endswith('.pkl') or not _archive_on():
		return None
	import preproc_archive
	return preproc_archive.load(path, signal=signal)


def _archived_only(path, key):
	"""True for a B or E burst CDF path the archive stands for while the CDF itself is gone."""
	if key[0] not in ('B', 'E') or not _archive_on() or os.path.exists(path):
		return False
	import preproc_archive
	return preproc_archive.archived_only(path) is not None


@lru_cache(maxsize=1)
def _pydatetime_unit():
	"""The unit pd.to_datetime gives a column of Python datetimes in this pandas ('us' in pandas 3, 'ns'
	before): _epoch_datetime64's unit, so times built from the archive match the CDF readers' exactly."""
	return pd.to_datetime(np.array([datetime(2015, 9, 1)])).unit


def _archive_time_index(ns):
	"""int64 ns times as the DatetimeIndex _epoch_datetime64 returns for the same samples."""
	return pd.DatetimeIndex(np.asarray(ns, dtype=np.int64).view('datetime64[ns]')).as_unit(_pydatetime_unit())


def _source_mtime(src):
	"""os.path.getmtime(src); for a burst CDF deleted after archiving, the mtime it had when it was archived, so a
	cache built from it goes stale exactly as it would with the CDF on disk. Raises OSError when neither is there."""
	try:
		return os.path.getmtime(src)
	except OSError:
		if not _archive_on():
			raise
		import preproc_archive
		meta = preproc_archive.archived_only(src)
		if meta is None:
			raise
		return meta['cdf_mtime_ns'] / 1e9


def _scan_cdf_files(data_dir, inst, mode, probe):
	"""Sorted [(start_time, path)] for every CDF matching inst/mode/probe: on disk, and -- when the archive is
	on -- every B or E file the archive holds, at the path it had (preproc_archive.virtual_path). A name both on
	disk and archived is listed once, at its on-disk path."""
	pattern = os.path.join(data_dir, f'mms{probe}/{inst}/brst/l2/{mode}/**/*.cdf')
	files = []
	for path in glob.glob(pattern, recursive=True):
		stamp = re.search(r'_(\d{14})_', path)
		if stamp:
			ftime = datetime.strptime(stamp.group(1), '%Y%m%d%H%M%S')
			files.append((ftime, path))
	archived = []
	if inst in ('scm', 'edp') and _archive_on():
		import preproc_archive
		on_disk = {os.path.basename(listed_path) for _t, listed_path in files}
		archived = [(listed_time, listed_path)
		            for listed_time, listed_path in preproc_archive.scan(data_dir, inst, mode, probe)
		            if os.path.basename(listed_path) not in on_disk]
	if archived:
		# Sorted on the name, not the whole path: an archived path and an on-disk one may join their folders with
		# different separators on Windows, and the later data version of a stamp must still sort last.
		files += archived
		files.sort(key=lambda fp: (fp[0], os.path.basename(fp[1])))
	else:
		files.sort()
	return files


def _anchor_index(files, start):
	"""Index of the rightmost file whose filename timestamp is <= start, or None."""
	for i in range(len(files) - 1, -1, -1):
		if files[i][0] <= start:
			return i
	return None


def _fall_forward(files, start):
	"""Index of the leftmost file whose filename timestamp is > start, or None.

	The fallback when _anchor_index finds nothing <= start, shared by the
	verified (_resolve_anchor, download=True) and cheap (_pick_start_anchor,
	download=False) paths so they agree. `start` before a day's first file
	(e.g. a midnight request whose first burst begins hours later) is not
	missing data: the data simply starts after `start`."""
	return next((i for i, (ftime, _) in enumerate(files) if ftime > start), None)


def _resolve_anchor(scan, start, bounds_resolver, repair=None):
	"""
	Anchor selection shared by CDF discovery (which can repair a gap by
	downloading) and pickle-cache discovery (local only, no repair).

	scan()             -> fresh sorted [(ftime, path), ...]
	bounds_resolver(p) -> (real_start, real_end) or (None, None) if unreadable
	repair(gap_start)  -> optional; tries to fill data from gap_start through
	                       the caller's own end (e.g. attempt_download over the
	                       rest of the request). Called at most once. Given only
	                       the start of the gap, not a narrower guess: a local
	                       scan cannot tell whether more gaps lie further in, so
	                       the whole remaining span is requested (files already
	                       on disk are skipped by the downloader).

	A filename timestamp alone does not prove a file's data reaches `start`:
	the naive anchor (rightmost file with ftime <= start) may be the last file
	before a long gap. This checks the anchor's real recorded end against
	`start` via bounds_resolver; if it falls short and `repair` is given, it
	repairs once and scans again. A gap that remains falls forward to the next
	file after `start`.

	Returns (anchor_index_or_None, files) using the latest scan.
	"""
	files = scan()
	if not files:
		return None, files

	def _verified(scanned):
		# The naive anchor's index if its recorded data reaches `start`, else None.
		anchor = _anchor_index(scanned, start)
		real_end = bounds_resolver(scanned[anchor][1])[1] if anchor is not None else None
		return anchor if (anchor is not None and real_end is not None and real_end >= start) else None

	anchor = _verified(files)
	if anchor is not None:
		return anchor, files

	if repair is not None:
		repair(start)
		files = scan()
		anchor = _verified(files)
		if anchor is not None:
			return anchor, files

	# Confirmed gap (or no repair possible): fall forward to the next real file after `start`.
	return _fall_forward(files, start), files


def _pick_start_anchor(data_dir, inst, mode, probe, start, end, download, check=None):
	"""
	Decide which CDF anchors coverage of `start`: _resolve_anchor with the CDF
	scan, cdf_time_bounds as the bounds resolver and, only when `download` is
	True, a repair that downloads from the gap (less GAP_FILL_LOOKBACK) through
	the request's `end`. Without `download` the naive anchor is used as is.

	check: see find_cdf_files. The anchor's bounds are read only once it has
	validated; one that does not is deleted and answers "no data", so the repair
	refetches it, or, still bad, the anchor falls forward past it.

	Returns (anchor_index_or_None, files).
	"""
	scan = lambda: _scan_cdf_files(data_dir, inst, mode, probe)
	if not download:
		files = scan()
		anchor = _anchor_index(files, start)
		if anchor is None:
			anchor = _fall_forward(files, start)
		return anchor, files

	key = _bounds_key(inst)
	bounds_resolver = lambda p: (cdf_time_bounds(p, key=key, probe=probe)
	                             if check is None or check([p]) else (None, None))

	def repair(gap_start):
		attempt_download(inst, mode, probe, gap_start - GAP_FILL_LOOKBACK, end, data_dir)

	return _resolve_anchor(scan, start, bounds_resolver, repair=repair)


def find_cdf_files(data_dir, inst, mode, start, end, probe: int = 1, download: bool = True,
                   check=None):
	"""
	Return a sorted list of CDF paths under data_dir/mms{probe}/{inst}/brst/l2/{mode}
	covering [start, end].

	Scans all files, sorts by timestamp, then anchors to the rightmost file whose
	start time is <= start (see _pick_start_anchor). All files from that anchor up
	through end are returned. When `download` is True (the default), a matching
	check runs at the `end` boundary too: if the last included file's true
	recorded data falls short of `end`, one targeted download is tried for
	exactly that gap before accepting whatever is on disk.

	check: a cdf_check(...). Given one, discovery opens nothing it has not
	validated -- the anchor and end-boundary bounds reads included -- and returns
	only files that validated, the rejected ones deleted, logged and counted. Every
	pipeline caller passes one; None keeps the plain filename listing, which opens
	nothing when download is False.
	"""
	def validated(pairs):
		if check is None or not pairs:
			return pairs
		passed = set(check([path for _ftime, path in pairs]))
		return [(ftime, path) for ftime, path in pairs if path in passed]

	if download:
		attempt_download(inst, mode, probe, start, end, data_dir)

	anchor, all_files = _pick_start_anchor(data_dir, inst, mode, probe, start, end, download,
	                                       check=check)
	if anchor is None:
		return []

	# Validated before the end check below reads the last file's bounds.
	in_range = validated([(ftime, path) for ftime, path in all_files[anchor:] if ftime <= end])

	if download and in_range:
		key = _bounds_key(inst)
		last_ftime, last_path = in_range[-1]
		last_end = cdf_time_bounds(last_path, key=key, probe=probe)[1]
		first_after_end = next(((ftime, path) for ftime, path in all_files if ftime > end), None)
		if last_end is not None and last_end < end and first_after_end is not None:
			attempt_download(inst, mode, probe, last_end, first_after_end[0], data_dir)
			all_files = _scan_cdf_files(data_dir, inst, mode, probe)
			anchor = _anchor_index(all_files, start)
			if anchor is not None:
				in_range = validated([(ftime, path) for ftime, path in all_files[anchor:] if ftime <= end])

	return [path for ftime, path in in_range]


def read_data_pickle(path):
	"""Load a per-file data pickle, normalizing 'time' to datetime64[ns].

	Some pandas versions write 'time' as datetime64[us]. Downstream code
	(_compute_file_ffts) casts the column to int64 and reads it as
	nanoseconds, which on a [us] column gives times 1000x too small.
	"""
	df = pd.read_pickle(path)
	if not df.empty and df['time'].dtype != 'datetime64[ns]':
		df['time'] = df['time'].astype('datetime64[ns]')
	return df


def _pickle_time_bounds(path):
	"""(first, last) timestamp in a data pickle's 'time' column, or (None, None)
	if unreadable or empty."""
	try:
		df = read_data_pickle(path)
		if df.empty:
			return None, None
		times = df['time']
		return times.iloc[0].to_pydatetime(), times.iloc[-1].to_pydatetime()
	except Exception:
		return None, None


def _segments_from_pickle(pickle_path, fs, gap_factor=None):
	"""Contiguous good-data runs [(start, end), ...] from a data pickle, without
	opening the CDF: the cached counterpart of _scm_good_segments /
	_edp_good_segments.

	Data pickles hold only quality-good samples (SCM qf == 'GGG', EDP
	quality >= EDP_MIN_QUALITY; see _cdf_to_df): bad stretches are simply
	absent. So a run ends wherever consecutive timestamps are further apart
	than one sample period at the sample rate `fs`.

	`gap_factor` (default GOOD_RUN_GAP_FACTOR) is the margin on that 1/fs
	threshold: large enough for timestamp jitter, small enough that one
	missing sample (a 2/fs spacing) still breaks the run.
	"""
	try:
		df = read_data_pickle(pickle_path)
	except Exception:
		return []
	if df.empty:
		return []

	times_ns = df['time'].values.astype(np.int64)
	if len(times_ns) == 1:
		only = pd.Timestamp(times_ns[0])
		return [(only, only)]

	gap_factor = GOOD_RUN_GAP_FACTOR if gap_factor is None else gap_factor
	max_contiguous_ns = gap_factor * 1e9 / fs
	dt = np.diff(times_ns)
	breaks = np.flatnonzero(dt > max_contiguous_ns)
	starts = np.concatenate(([0], breaks + 1))
	ends   = np.concatenate((breaks, [len(times_ns) - 1]))
	return [(pd.Timestamp(times_ns[start_index]), pd.Timestamp(times_ns[end_index]))
	        for start_index, end_index in zip(starts, ends)]


def find_data_pickles(pickle_root, inst, mode, start, end, probe: int = 1, verify: bool = True):
	"""
	find_cdf_files' discovery for per-file data pickles: _resolve_anchor with a
	pickle scan, _pickle_time_bounds as the bounds resolver, and no repair (a
	gap falls forward to the next data on disk).

	Returns a sorted list of (file_start_time, path) pairs. Pickle paths end
	in {YYYY}/{MM}/{DD}/{HHMMSS}.pkl.

	The scan covers every pickle cached for this probe/inst/mode, possibly
	years of them. verify=True (the default) checks that the anchor's data
	really reaches `start`, so a pickle left from a much earlier request is
	not taken as covering it.
	"""
	def scan():
		pattern = os.path.join(pickle_root, f'mms/{probe}/{inst}/{mode}/*/*/*/*.pkl')
		files = []
		for path in glob.glob(pattern):
			stamp = re.search(r'(\d{4})[/\\](\d{2})[/\\](\d{2})[/\\](\d{6})\.pkl$', path)
			if stamp:
				ftime = datetime.strptime(''.join(stamp.groups()), '%Y%m%d%H%M%S')
				files.append((ftime, path))
		files.sort()
		return files

	if verify:
		anchor, all_files = _resolve_anchor(scan, start, _pickle_time_bounds)
	else:
		all_files = scan()
		anchor = _anchor_index(all_files, start)

	if anchor is None:
		return []

	return [(ftime, path) for ftime, path in all_files[anchor:] if ftime <= end]


# TT2000 counts nanoseconds from J2000 in TT. Between leap seconds, UTC is that
# count plus a constant: this instant -- 2000-01-01T11:58:55.816 UTC, J2000 when
# TAI-UTC was 32 s -- in Unix nanoseconds, less 1 s per leap second since.
_J2000_UTC_NS = 946_727_935_816_000_000


def _epoch_datetime64(cdf, epoch_var):
	"""pd.to_datetime(cdf[epoch_var][:]) -- same values, same dtype and unit --
	without building one Python datetime per sample.

	Building a datetime per sample is slow (one library call each). Between
	leap seconds TT2000 -> UTC is one constant offset, so the column converts
	with an integer add, rounded to the microsecond exactly as the per-sample
	conversion rounds (nsec/1000 + 0.5; truncating would differ on about half
	the samples).

	Only the first and last samples go through the full conversion: they give
	the offset and the datetime unit this pandas produces. The full conversion
	of every sample runs instead when the column is empty, holds the TT2000
	fill value, or its two ends disagree on the offset (a leap second inside
	the file).
	"""
	raw = np.asarray(cdf.raw_var(epoch_var)[:], dtype=np.int64)   # TT2000 ns
	if raw.size == 0 or raw.min() == np.iinfo(np.int64).min:
		return pd.to_datetime(cdf[epoch_var][:])
	epoch = cdf[epoch_var]
	ends = pd.to_datetime(np.concatenate([np.asarray(epoch[0:1]), np.asarray(epoch[raw.size - 1:raw.size])]))
	# Whole leap seconds between TT2000 and UTC, from each end; one value unless a leap second falls inside.
	offsets = {int(round((int(end_utc_ns) - int(end_tt2000) - _J2000_UTC_NS) / 1e9))
	           for end_utc_ns, end_tt2000 in zip(ends.as_unit('ns').asi8, raw[[0, -1]])}
	if len(offsets) != 1:
		return pd.to_datetime(cdf[epoch_var][:])
	utc_ns = raw + (_J2000_UTC_NS + offsets.pop() * 1_000_000_000)
	utc_ns = ((utc_ns + 500) // 1000) * 1000
	out = pd.DatetimeIndex(utc_ns.view('datetime64[ns]')).as_unit(ends.unit)
	if out[0] != ends[0] or out[-1] != ends[-1]:
		return pd.to_datetime(cdf[epoch_var][:])
	return out


def _cdf_to_df(cdf_path, key, probe: int = 1, n_records=None):
	"""Load a single CDF file into a DataFrame.

	B/E: columns time, {f}x, {f}y, {f}z (vector field for the FFT path).
	F (FGM background field): columns time, Bmag -- the |B| magnitude the
	electron cyclotron frequency depends on. FGM stores [Bx, By, Bz, |B|] in
	the gse vector; we keep only column 3 (the precomputed magnitude, nT).

	SCM (B) quality: the CDF's `..._qf_scm123_...` variable ("Quality Factor")
	flags each sample per antenna 'G' good, or 'Z'/'S'/'X'/'B' for
	convolution-boundary/saturated/out-of-range/fill-value data. Non-'GGG'
	samples are all-zero Bx/By/Bz readings, typically the first ~16384-32768
	samples after a burst-trigger boundary: the L1B->L2 frequency filter's
	zero-padded convolution edge (the CDF's FREQUENCY_FILTER global attribute).
	They are dropped so no FFT window is computed over them.

	EDP (E) quality: the `..._edp_quality_...` variable, kept where
	>= EDP_MIN_QUALITY, the same test _edp_good_segments applies. So a data
	pickle holds only good samples for either field, and its good runs can be
	recovered from the time column alone (_segments_from_pickle).

	n_records: read only the file's first n_records records, every variable
	alike -- read_burst_data's seam read. None reads the whole file.
	"""
	from cdf_file import open_cdf
	field = key[0]
	with open_cdf(cdf_path) as cdf:
		if n_records is not None:
			cdf = _CdfRecords(cdf, 0, n_records)
		if field == 'F':
			var  = cdf[f'mms{probe}_fgm_b_gse_brst_l2'][:]   # (N, 4): Bx,By,Bz,|B| (nT)
			time = _epoch_datetime64(cdf, 'Epoch')
			return pd.DataFrame({'time': time, 'Bmag': var[:, 3].copy()})
		time, var, good = _burst_records(cdf, cdf_path, key, probe)
		var, time = var[good], time[good]
	return pd.DataFrame({
		'time': time,
		f'{field}x': var[:, 0].copy(),
		f'{field}y': var[:, 1].copy(),
		f'{field}z': var[:, 2].copy(),
	})


def _burst_records(cdf, cdf_path, key, probe):
	"""(time, var, good) of EVERY record of an open B or E burst CDF, before the
	quality filter: the epoch times, the (N, 3) field vectors and the quality-good
	mask. _cdf_to_df keeps var[good], time[good]; preproc_archive.preprocess takes
	all three from this one read, so the variables read and the quality test live
	here alone."""
	if key[0] == 'B':
		mode = _scm_mode(cdf_path)
		var  = cdf[f'mms{probe}_scm_acb_gse_{mode}_brst_l2'][:]
		time = _epoch_datetime64(cdf, 'Epoch')
		qf_var = f'mms{probe}_scm_qf_scm123_{mode}_brst_l2'
		try:
			# raw_var compares the flag bytes without decoding a str per
			# record (see _qf_good_mask); the decoded comparison is the fallback.
			good = _qf_good_mask(cdf.raw_var(qf_var)[:])
		except Exception:
			quality_flags = np.asarray(cdf[qf_var][:])
			good = quality_flags == 'GGG'
	else:
		var  = cdf[f'mms{probe}_edp_dce_gse_brst_l2'][:]
		time = _epoch_datetime64(cdf, f'mms{probe}_edp_epoch_brst_l2')
		# quality is numeric (CDF_UINT1), not CDF_CHAR like SCM's qf, so a
		# plain read is already cheap.
		quality = np.asarray(cdf[f'mms{probe}_edp_quality_brst_l2'][:])
		good = quality >= EDP_MIN_QUALITY
	return time, var, good


def cdf_time_bounds(cdf_path, key='B', probe: int = 1):
	"""Return (first, last) recorded sample times of a CDF as Timestamps.

	Reads only the first and last Epoch records, so it is cheap. This is the
	true end of a file's data: the filename does not give it, because burst
	files are not contiguous and the next file's start overestimates the end.
	Returns (None, None) if empty.
	"""
	from cdf_file import open_cdf
	field = key[0]
	row = _archived_row(cdf_path, key)
	if row is not None:
		if row.recorded.size == 0:
			return None, None
		ends = _archive_time_index(row.recorded[[0, -1]])
		return ends[0], ends[1]
	epoch_var = 'Epoch' if field in ('B', 'F') else f'mms{probe}_edp_epoch_brst_l2'
	with open_cdf(cdf_path) as cdf:
		epoch = cdf[epoch_var]
		n_records = len(epoch)
		if n_records == 0:
			return None, None
		first = pd.to_datetime(epoch[0])
		last  = pd.to_datetime(epoch[n_records - 1])
	return first, last


def _qf_good_mask(raw):
	"""True where a raw (undecoded) qf record reads 'GGG'.

	raw_var() returns a CDF_CHAR variable without decoding each record to a
	Python str, so this compares byte codes, vectorized, where qf == 'GGG'
	needs one str per record built first.

	Accepts the two shapes undecoded CDF_CHAR data can take (byte-string
	elements, or one int column per character). Anything else raises
	ValueError, so the caller falls back to the decoded comparison rather
	than compute a wrong mask."""
	arr = np.asarray(raw)
	if arr.ndim == 1 and arr.dtype.kind == 'S':
		return arr == b'GGG'
	if arr.ndim == 2 and arr.dtype.kind in 'iu':
		return (arr == 71).all(axis=1)   # 'G' == 71 (ASCII); one int column per char
	raise ValueError(f'unrecognized raw qf shape/dtype: {arr.shape} {arr.dtype}')


def _record_runs(time, good):
	"""[(start, end)] of each run of consecutive quality-good RECORDS (record index, not time gaps), as times:
	what _scm_good_segments and _edp_good_segments return, from a CDF or from the archive alike."""
	if not good.any():
		return []
	padded = np.concatenate(([False], good, [False]))
	diffs  = np.diff(padded.astype(np.int8))
	run_starts = np.flatnonzero(diffs == 1)
	run_ends   = np.flatnonzero(diffs == -1) - 1
	return [(time[start_index], time[end_index]) for start_index, end_index in zip(run_starts, run_ends)]


@lru_cache(maxsize=None)
def _scm_good_segments(cdf_path, probe):
	"""List of (start, end) Timestamp pairs, one per contiguous run of
	quality-good samples in an SCM (B) CDF file. Uses the same qf == 'GGG'
	test as _cdf_to_df, so the interval manifest reports exactly the spans
	the FFTs use, not the file's raw Epoch span. A convolution edge at either
	end trims the span; a bad stretch inside the file (saturation, fill
	values) splits it into separate segments, which become gaps in the
	manifest (cdf_data_intervals, merge_bursts).

	Empty list if the file is empty or has no good samples.

	Cached per (cdf_path, probe) for the life of the process, because
	plot_intervals and collect_fft_data call it once per (interval, probe)
	with no cache of their own. A file rewritten on disk mid-run is not seen
	until the process restarts.
	"""
	row = _archived_row(cdf_path, 'B')
	if row is not None:
		return _record_runs(_archive_time_index(row.recorded), row.good) if row.recorded.size else []
	from cdf_file import open_cdf
	import time as _time_mod  # for the timing lines printed below
	with open_cdf(cdf_path) as cdf:
		n_records = len(cdf['Epoch'])
		if n_records == 0:
			return []
		time = _epoch_datetime64(cdf, 'Epoch')
		qf_var = f'mms{probe}_scm_qf_scm123_{_scm_mode(cdf_path)}_brst_l2'
		qf_t0 = _time_mod.monotonic()
		try:
			# raw_var compares byte codes without decoding a str per record (see _qf_good_mask).
			print(f'[_scm_good_segments] {cdf_path} -- reading qf ({n_records} samples) via raw_var...', flush=True)
			good = _qf_good_mask(cdf.raw_var(qf_var)[:])
			print(f'[_scm_good_segments] {cdf_path} qf read+compared (raw_var path) in {_time_mod.monotonic() - qf_t0:.2f}s', flush=True)
		except Exception as exc:
			# Anything unexpected (no raw_var, a shape _qf_good_mask does not
			# know) falls back to the decoded string comparison rather than
			# risk a wrong mask.
			print(f'[_scm_good_segments] {cdf_path} raw_var qf path failed ({type(exc).__name__}: {exc}) -- falling back to string decode', flush=True)
			qf_t0 = _time_mod.monotonic()
			quality_flags = np.asarray(cdf[qf_var][:])
			good = (quality_flags == 'GGG')
			print(f'[_scm_good_segments] {cdf_path} qf read+compared (string fallback) in {_time_mod.monotonic() - qf_t0:.2f}s', flush=True)
	return _record_runs(time, good)


def _scm_good_segments_job(job):
	cdf_path, probe = job
	try:
		return cdf_path, _scm_good_segments(cdf_path, probe)
	except Exception:
		return cdf_path, []


def _scm_good_segments_batch(jobs, max_workers=MAX_POOL_WORKERS):
	"""_scm_good_segments for many (cdf_path, probe) jobs on one process pool.
	Each job opens only its own CDF, so no shared state or lock is needed.

	jobs is deduplicated, so a path pulled in by two overlapping windows is
	opened once. Returns {cdf_path: [(start, end), ...]}; a job whose CDF read
	raised maps to []."""
	jobs = list({job for job in jobs})
	if not jobs:
		return {}
	return dict(_pool_map(_scm_good_segments_job, jobs, max_workers,
	                      'SCM quality-segment scan'))


@lru_cache(maxsize=None)
def _edp_good_segments(cdf_path, probe):
	"""List of (start, end) Timestamp pairs, one per contiguous run of
	quality-good samples in an EDP (E) CDF file: the EDP counterpart of
	_scm_good_segments.

	mms{probe}_edp_quality_brst_l2 is "Quality indicator (3 good), (2 ok data,
	use with some caution), (1 bad data, use with caution), (0 Really bad data
	or no data at all)". Good means quality >= EDP_MIN_QUALITY, the same test
	_cdf_to_df applies to the FFT input; see that constant for why tier 2
	counts. The two instruments' flags are not equally strict on purpose:
	SCM's 'ZZZ' marks all-zero non-data, while EDP tier 2 marks valid samples
	with a documented caveat. The per-bit meanings of
	mms{probe}_edp_bitmask_brst_l2 are in the EDP Data Products Guide v1.3,
	Table 5, not in the CDF itself.

	quality is numeric (CDF_UINT1), so it needs none of the raw_var handling
	SCM's CDF_CHAR qf gets.

	Empty list if the file is empty or has no sample at or above EDP_MIN_QUALITY.
	"""
	row = _archived_row(cdf_path, 'E')
	if row is not None:
		return _record_runs(_archive_time_index(row.recorded), row.good) if row.recorded.size else []
	from cdf_file import open_cdf
	epoch_var = f'mms{probe}_edp_epoch_brst_l2'
	with open_cdf(cdf_path) as cdf:
		if len(cdf[epoch_var]) == 0:
			return []
		time = _epoch_datetime64(cdf, epoch_var)
		quality = np.asarray(cdf[f'mms{probe}_edp_quality_brst_l2'][:])
	good = quality >= EDP_MIN_QUALITY
	return _record_runs(time, good)


def _edp_good_segments_job(job):
	cdf_path, probe = job
	try:
		return cdf_path, _edp_good_segments(cdf_path, probe)
	except Exception:
		return cdf_path, []


def _edp_good_segments_batch(jobs, max_workers=MAX_POOL_WORKERS):
	"""_edp_good_segments for many (cdf_path, probe) jobs on one process pool,
	as _scm_good_segments_batch does for SCM."""
	jobs = list({job for job in jobs})
	if not jobs:
		return {}
	return dict(_pool_map(_edp_good_segments_job, jobs, max_workers,
	                      'EDP quality-segment scan'))


def _version_path(pickle_path):
	return pickle_path + '.ver'


def _read_version(pickle_path):
	"""Stored version for pickle_path, from its small '.ver' sidecar file, or None if missing or unreadable."""
	try:
		with open(_version_path(pickle_path)) as fh:
			return int(fh.read().strip())
	except (OSError, ValueError):
		return None


def _write_version(pickle_path, version):
	with open(_version_path(pickle_path), 'w') as fh:
		fh.write(str(version))


def _invalidate_if_stale(pickle_path, expected_version, source_paths=()):
	"""Delete pickle_path and its version sidecar if it is stale by either of
	two signals, checked in this order:

	1. Source mtime: a path in `source_paths` newer than the pickle means the
	   input changed on disk (e.g. a CDF downloaded again over its old path),
	   so the pickle is wrong whatever version wrote it.
	2. Version: the code that builds it changed (DATA_PICKLE_VERSION /
	   FFT_PICKLE_VERSION).

	The mtime comparison is strict (`>`): a pickle written in the same second
	as its source is not stale, so coarse filesystem timestamps cannot make
	the check thrash.

	The check carries down the chain: a CDF newer than its data pickle
	rebuilds that pickle, which is then newer than every FFT pickle made from
	it, so those rebuild too.

	The stale file is deleted rather than left for the rebuild to overwrite,
	so it is never readable under a wrong version if the rebuild fails.
	"""
	if not os.path.exists(pickle_path):
		return

	stale = False
	try:
		pickle_mtime = os.path.getmtime(pickle_path)
	except OSError:
		pickle_mtime = None
	if pickle_mtime is not None:
		for src in source_paths:
			if not src:
				continue
			try:
				if _source_mtime(src) > pickle_mtime:     # an archived CDF's mtime from its row
					stale = True
					break
			except OSError:
				# A missing source is no evidence the pickle is wrong; keep
				# it and let the version decide.
				continue

	if not stale and _read_version(pickle_path) != expected_version:
		stale = True

	if not stale:
		return

	try:
		os.remove(pickle_path)
	except OSError:
		pass
	try:
		os.remove(_version_path(pickle_path))
	except OSError:
		pass


def ensure_data_pickle(cdf_path, pickle_root, key, corrupted_log=None, lock=None, probe: int = 1):
	"""
	Ensure a per-file data pickle exists for cdf_path, converting the CDF if not.
	Pickle path: {pickle_root}/mms/{probe}/{inst}/{mode}/{YYYY}/{MM}/{DD}/{HHMMSS}.pkl
	Returns the pickle path, or None for a CDF that could not be read (it is
	deleted and, given corrupted_log, appended to that file).
	"""
	stamp = re.search(r'_(\d{4})(\d{2})(\d{2})(\d{6})_', cdf_path)
	if not stamp:
		raise ValueError(f'Cannot parse timestamp from CDF path: {cdf_path}')
	timestamp = stamp.group(4)

	f = key[0]
	if f == 'F':                       # FGM background field (for f_ce)
		inst, mode = 'fgm', 'brst'
	elif f == 'B':
		inst, mode = 'scm', _scm_mode(cdf_path)
	else:
		inst, mode = 'edp', 'dce'

	pickle_path = os.path.join(pickle_root,
	                           f'mms/{probe}/{inst}/{mode}/{stamp.group(1)}/{stamp.group(2)}/{stamp.group(3)}/{timestamp}.pkl')

	# The source is the CDF this pickle was converted from: a replaced CDF
	# under the same name rebuilds the pickle.
	_invalidate_if_stale(pickle_path, DATA_PICKLE_VERSION[inst], source_paths=(cdf_path,))

	if not os.path.exists(pickle_path):
		print(f'Generating data pickle from {os.path.basename(cdf_path)}...')
		try:
			df = _cdf_to_df(cdf_path, key, probe=probe)
		except Exception as exc:
			size = os.path.getsize(cdf_path)
			print(f'Bad CDF, deleting: {os.path.basename(cdf_path)} — {size} bytes, {type(exc).__name__}: {exc}')
			try:
				os.remove(cdf_path)
			except PermissionError:
				print(f'Cannot delete locked file: {os.path.basename(cdf_path)}')
			if corrupted_log:
				with (lock or _corrupted_log_lock):
					with open(corrupted_log, 'a') as f:
						f.write(cdf_path + '\n')
			return None
		os.makedirs(os.path.dirname(pickle_path), exist_ok=True)
		df.to_pickle(pickle_path)
		_write_version(pickle_path, DATA_PICKLE_VERSION[inst])
		print(f'Saved: {pickle_path}')

	return pickle_path


# ---------------------------------------------------------------------------
# Reading burst CDFs directly
#
# Every reader below takes the CDF itself (or its archive row); converting to
# data pickles first cost more time than it saved. Good-run boundaries are kept
# between runs as a sidecar of boundaries only (_segments_via_sidecar). The
# data-pickle helpers above stay defined for other tools.
# ---------------------------------------------------------------------------

# mms{probe}_{inst}_brst_l2_[{mode}_]{YYYYMMDDHHMMSS}_v... -- FGM names carry no mode.
_BURST_CDF_NAME = re.compile(r'mms(\d)_([a-z]+)_brst_l2_(?:([a-z]+)_)?(\d{14})_')

# The one gap threshold, in seconds, for where data stops being one event. It
# applies the same inside a file and across a file seam, since both are a gap
# between two good runs.
#
# Burst data shows two kinds of gap that do not overlap: EDP quality dropouts
# inside one continuous burst, up to about 650 ms (inside files and across
# seams, as an EDP file's first and last samples are often quality-trimmed),
# and real losses, a burst segment never recorded, of 4 s or more. 1.5 s sits
# near the geometric centre of that empty band.
#
# In seconds, not sample periods, because the question is physical ("is this the
# same burst?") and must not change meaning with the rate: scb/dce at 8192 Hz
# and schb at 16384 Hz get the same 1.5 s.
SEGMENT_GAP_SECONDS = 1.5


def segment_gap_factor(fs):
	"""SEGMENT_GAP_SECONDS expressed in sample periods, the unit _good_run_bounds
	and the sidecar path speak -- for a caller that wants runs cut at the event
	threshold itself rather than at GOOD_RUN_GAP_FACTOR."""
	return SEGMENT_GAP_SECONDS * fs


def segment_gap_tol(fs):
	"""The event threshold as a timedelta: merge_bursts' tol when a manifest groups
	good runs into physical events. The same rule judges a hole inside a file and a
	seam between two files, since both are just a gap between two good runs."""
	return timedelta(seconds=SEGMENT_GAP_SECONDS)


# The sidecar covers all good data, while the manifest groups it into continuous
# events. So a good run ends wherever a good sample is missing: the next one sits
# more than 1.5 sample periods on, which timestamp jitter never reaches (neighbours
# are 122000 or 123000 ns apart) and a single dropped sample (2 periods) always
# does. Grouping the runs into events is the manifest's job, at SEGMENT_GAP_SECONDS
# (segment_gap_tol). Same number as CADENCE_JITTER_FACTOR below, but a different
# question (see there), so each keeps its own name.
GOOD_RUN_GAP_FACTOR = 1.5


# A good run of fewer samples than this is no part of any event: the FFT math
# needs continuous data. find_events, every manifest's used table and the plot's
# chunks drop such runs before grouping runs at SEGMENT_GAP_SECONDS. The sidecars
# still hold them, since they cover all good data, and no FFT window holds one: a
# window is filled by ~4095 good samples in a row. post_verify_method.MIN_RUN_SAMPLES
# must match: it checks the output independently.
MIN_GOOD_RUN_SAMPLES = 10


def good_run_rule(fs):
	"""MIN_GOOD_RUN_SAMPLES as data_intervals.drop_short_runs takes it at rate fs:
	{'min_run', 'run_gap'}. A run of n samples spans n - 1 periods, so the cut sits
	half a period below MIN_GOOD_RUN_SAMPLES - 1 (8.5 periods: 9 samples span 8, 10
	span 9, whatever the microsecond rounding of their times). Rows chain into one
	run across up to GOOD_RUN_GAP_FACTOR periods -- the sidecar's own split -- so a
	run a file boundary cuts in two counts whole."""
	return {'min_run': timedelta(seconds=(MIN_GOOD_RUN_SAMPLES - 1.5) / fs),
	        'run_gap': timedelta(seconds=GOOD_RUN_GAP_FACTOR / fs)}


# Not the segment threshold, and not to be tied to it. In _compute_file_ffts it
# answers "is this gap between two consecutive timestamps real, or the
# microsecond quantisation of a 122072 ns period?", so that a hole stays out of
# the mean sample period that sizes a full window (see n_full). At
# SEGMENT_GAP_SECONDS instead, EDP dropouts would count as normal spacing,
# lengthen the period and so shrink n_full, letting windows that are missing
# real samples pass the fill test. 1.5 periods because adjacent samples are
# 122000 or 123000 ns apart and nothing legitimate is wider.
CADENCE_JITTER_FACTOR = 1.5

# Version of the good-run sidecars (_segments_via_sidecar). Bump it when the
# quality test or the run rule changes. A changed CDF is caught by its mtime, and
# a different rate or gap factor by the sidecar's directory (_segments_sidecar_path).
SEGMENTS_VERSION = 1

# Version of the recorded-run sidecars (_segments_via_sidecar(..., recorded=True)):
# every run of samples a CDF holds, whatever their quality, for the manifest's
# recorded table. Bump it when the run rule changes; the quality test does not
# touch these.
RECORDED_VERSION = 1


def _burst_cdf_name(cdf_path):
	"""(probe, inst, mode, file_time) from a burst CDF's filename; mode is ''
	for FGM, whose files carry none."""
	name_match = _BURST_CDF_NAME.search(os.path.basename(cdf_path))
	if not name_match:
		raise ValueError(f'Not a burst CDF filename: {cdf_path}')
	return (int(name_match.group(1)), name_match.group(2), name_match.group(3) or '',
	        datetime.strptime(name_match.group(4), '%Y%m%d%H%M%S'))


def _scm_mode(cdf_path):
	"""'scb' or 'schb' for an SCM burst CDF, from its own name: a file is read with
	the variable names of the mode it is, whichever mode B_BURST selects. B_BURST's
	own mode when the name does not carry one (a scratch copy, say)."""
	name_match = _BURST_CDF_NAME.search(os.path.basename(cdf_path))
	return name_match.group(3) if name_match and name_match.group(3) else B_BURST.mode


class _CdfRecords:
	"""An open CDF (cdf_file) seen through records [start, stop) of every variable.

	Covers exactly what _cdf_to_df and _epoch_datetime64 do with a CDF --
	cdf[name] and cdf.raw_var(name), then len() and slices of those -- so both
	run unchanged on part of a file."""

	def __init__(self, cdf, start, stop):
		self._cdf, self._start, self._stop = cdf, start, stop

	def raw_var(self, name):
		return _VarRecords(self._cdf.raw_var(name), self._start, self._stop)

	def __getitem__(self, name):
		return _VarRecords(self._cdf[name], self._start, self._stop)


class _VarRecords:
	"""One CDF variable (cdf_file) seen through records [start, stop). Slices only."""

	def __init__(self, var, start, stop):
		self._var, self._start, self._stop = var, start, stop

	def __len__(self):
		return self._stop - self._start

	def __getitem__(self, key):
		lo, hi, step = key.indices(len(self))
		if step != 1:
			raise ValueError('only unit-step slices are supported')
		return self._var[self._start + lo:self._start + max(lo, hi)]


def _records_before(cdf_path, key, probe, until_ns, fs):
	"""How many leading records of a CDF certainly hold every sample earlier
	than until_ns (int ns), or None when the answer is the whole file.

	Sized from the file's own first sample, not its filename stamp: many files
	begin more than a second before their stamp. At the nominal rate fs that
	many records reach until_ns, a gap only stretches them further in time, and a
	quarter second more is margin. The last record's time is checked all the same;
	a head that still stops short means the whole file."""
	from cdf_file import open_cdf
	epoch_var = 'Epoch' if key[0] in ('B', 'F') else f'mms{probe}_edp_epoch_brst_l2'
	with open_cdf(cdf_path) as cdf:
		n_records = len(cdf[epoch_var])
		if n_records == 0:
			return None
		first_ns = int(_epoch_datetime64(_CdfRecords(cdf, 0, 1), epoch_var).as_unit('ns').asi8[0])
		n_head = int(np.ceil(max(until_ns - first_ns, 0) / 1e9 * fs)) + int(0.25 * fs)
		if n_head >= n_records:
			return None
		last_ns = int(_epoch_datetime64(_CdfRecords(cdf, n_head - 1, n_head), epoch_var).as_unit('ns').asi8[0])
	return n_head if last_ns >= until_ns else None


def read_burst_data(path, key, probe=None, until_ns=None, fs=None):
	"""One burst file's quality-good samples as the FFT code reads them: time
	(datetime64[ns]) plus the field's columns -- _cdf_to_df's frame.

	path      a burst CDF. A .pkl is read through read_data_pickle, so data
	          pickles (and tests built on them) still work.
	probe     taken from the CDF's filename when not given.
	until_ns  (int ns) the caller needs only samples earlier than this. The FFT
	          worker reads the NEXT file for exactly that: a window borrows from
	          it only once it reaches past the current file, and every borrowed
	          sample is earlier than next_file_time + pad (see
	          _compute_file_ffts). Then only the leading records are read
	          (_records_before). They hold every sample before until_ns, in the
	          same rows a whole read gives, so the FFTs are identical. Ignored
	          for a pickle.
	fs        the nominal rate that sizes that head.

	'time' is normalised to datetime64[ns] for the reason read_data_pickle
	gives: _compute_file_ffts casts it straight to int64 nanoseconds, and pandas 3
	builds this column in microseconds.
	"""
	if path.endswith('.pkl'):
		return read_data_pickle(path)
	if probe is None:
		probe = _burst_cdf_name(path)[0]
	if fs is None:
		# The field's own rate (E never takes B's selection). FGM uses B's rate
		# here: it only sizes a head read, where more records is the safe side.
		fs = field_burst(key)[2] if key[0] in ('B', 'E') else SAMPLE_RATE
	n_records = None if until_ns is None else _records_before(path, key, probe, until_ns, fs)
	df = _cdf_to_df(path, key, probe=probe, n_records=n_records)
	if df['time'].dtype != 'datetime64[ns]':
		df['time'] = df['time'].astype('datetime64[ns]')
	return df


def read_burst_signal(path, key, probe=None, until_ns=None, fs=None):
	"""(t, s) of one B or E burst file's quality-good samples: t int64 ns, s the FFT input |field| at each,
	sqrt(z**2 + y**2 + x**2), computed once for the whole file. Every operation in it is elementwise and
	correctly rounded, so a window's slice of s is bit for bit what the same expression gives on that
	window's own x, y and z. The terms are added z, y, x; that order is part of the result.

	From the archive when it holds the file (preproc_archive stores exactly this s, float32, and t), else
	from read_burst_data, whose arguments these are; until_ns only shortens a CDF read."""
	row = _archived_row(path, key, signal=True)
	if row is not None:
		return row.times, row.signal
	df = read_burst_data(path, key, probe=probe, until_ns=until_ns, fs=fs)
	field = key[0]
	x, y, z = df[field + 'x'].values, df[field + 'y'].values, df[field + 'z'].values
	return df['time'].values.astype(np.int64), np.sqrt(z**2 + y**2 + x**2)


def _good_sample_times(cdf_path, key, probe):
	"""int64 ns times of a B or E CDF's quality-good samples -- the time column
	_cdf_to_df keeps -- read from the time and quality variables only. The data
	variable, most of the file, is never touched. Raises when unreadable. The
	archive's row, when it holds this file."""
	row = _archived_row(cdf_path, key)
	if row is not None:
		return row.times
	from cdf_file import open_cdf
	with open_cdf(cdf_path) as cdf:
		if key[0] == 'B':
			time = _epoch_datetime64(cdf, 'Epoch')
			qf_var = f'mms{probe}_scm_qf_scm123_{_scm_mode(cdf_path)}_brst_l2'
			try:
				good = _qf_good_mask(cdf.raw_var(qf_var)[:])      # same fast path and fallback as _cdf_to_df
			except Exception:
				good = np.asarray(cdf[qf_var][:]) == 'GGG'
		else:
			time = _epoch_datetime64(cdf, f'mms{probe}_edp_epoch_brst_l2')
			good = np.asarray(cdf[f'mms{probe}_edp_quality_brst_l2'][:]) >= EDP_MIN_QUALITY
	return time.as_unit('ns').asi8[good]


def _recorded_sample_times(cdf_path, key, probe):
	"""int64 ns times of EVERY sample a B or E CDF holds, whatever its quality --
	where the instrument recorded, which the manifest's recorded table reports
	beside the good data. The time variable alone is read.
	Raises when unreadable. The archive's row, when it holds this file."""
	row = _archived_row(cdf_path, key)
	if row is not None:
		return row.recorded
	from cdf_file import open_cdf
	epoch_var = 'Epoch' if key[0] == 'B' else f'mms{probe}_edp_epoch_brst_l2'
	with open_cdf(cdf_path) as cdf:
		return _epoch_datetime64(cdf, epoch_var).as_unit('ns').asi8


def _good_run_bounds(t, fs, gap_factor=None):
	"""(n, 2) int64 ns [start, end] of each contiguous run of sorted sample
	times t, split wherever neighbours sit more than gap_factor sample periods
	apart -- _segments_from_pickle's rule. A lone sample is a run of its own."""
	if len(t) == 0:
		return np.empty((0, 2), dtype=np.int64)
	gap_factor = GOOD_RUN_GAP_FACTOR if gap_factor is None else gap_factor
	breaks = np.flatnonzero(np.diff(t) > gap_factor * 1e9 / fs)
	starts = np.concatenate(([0], breaks + 1))
	ends   = np.concatenate((breaks, [len(t) - 1]))
	return np.stack([t[starts], t[ends]], axis=1).astype(np.int64)


def _as_segments(runs):
	"""int64 ns (start, end) rows as a list of (Timestamp, Timestamp) pairs."""
	return [(pd.Timestamp(run_start), pd.Timestamp(run_end)) for run_start, run_end in runs]


def _segments_from_cdf(cdf_path, key, fs, probe, gap_factor=None):
	"""_segments_from_pickle's answer for the data pickle this CDF would have
	become -- its quality-good runs [(start, end), ...] -- read from the CDF's
	time and quality variables alone. [] when the file has no good sample or
	cannot be read, as _segments_from_pickle answers for an unreadable pickle."""
	if key[0] not in ('B', 'E'):
		raise ValueError(f'quality-good runs exist for B and E, not {key!r}')
	try:
		times_ns = _good_sample_times(cdf_path, key, probe)
	except Exception:
		return []
	return _as_segments(_good_run_bounds(times_ns, fs, gap_factor))


def _segments_sidecar_path(pickle_root, cdf_path, fs, gap_factor=None, kind='segments'):
	"""{pickle_root}/mms/{probe}/{inst}/{mode}/{kind}/gap{N}ns/{YYYY}/{MM}/{DD}/{HHMMSS}.npy

	kind is 'segments' for the good runs and 'recorded' for every recorded run
	(see _segments_via_sidecar); the two never share a file.

	N is the split threshold in whole nanoseconds, floor(gap_factor * 1e9 / fs):
	183105 at 8192 Hz for the default GOOD_RUN_GAP_FACTOR, one missing sample.
	Sample times are whole nanoseconds, so N decides every split, and a different
	threshold gets its own directory rather than reusing runs cut at another one
	(neither staleness signal of _invalidate_if_stale would see the change).
	Probe, instrument and mode come from the CDF's own name, so an scb file and
	an schb file never share an entry."""
	probe, inst, mode, file_time = _burst_cdf_name(cdf_path)
	gap_factor = GOOD_RUN_GAP_FACTOR if gap_factor is None else gap_factor
	gap_ns = int(np.floor(gap_factor * 1e9 / fs))
	return os.path.join(pickle_root, f'mms/{probe}/{inst}/{mode}/{kind}/gap{gap_ns}ns',
	                    file_time.strftime('%Y/%m/%d/%H%M%S.npy'))


def _segments_via_sidecar(cdf_path, key, fs, probe, pickle_root, gap_factor=None, recorded=False):
	"""_segments_from_cdf, remembered per CDF in a tiny .npy under pickle_root:
	each run's start and end as int64 ns, shape (n, 2), and nothing else.

	It covers ALL of the file's good data: one run per stretch of good samples,
	split wherever one is missing (GOOD_RUN_GAP_FACTOR). It does not decide what
	a physical event is -- a manifest groups these runs, clipped to its request,
	at the event threshold (segment_gap_tol), so `recorded` counts good data
	only and `event` spans the whole event.

	It saves rereading every CDF's time and quality variables on a repeat run.
	It goes stale the way every cache here does (_invalidate_if_stale): a CDF
	newer than it, or a SEGMENTS_VERSION it was not written under.

	Nothing is remembered for a file that cannot be read right now -- a CDF held
	open by another process must not be recorded as holding no good data. A failed
	write costs only the next call's time, so it is not raised.

	recorded=True answers the manifest's other question, where the instrument
	recorded whatever the quality: every run of samples the file holds, from its
	time variable alone (_recorded_sample_times), split by the same rule. Those
	runs have their own sidecar (kind 'recorded') and RECORDED_VERSION."""
	if key[0] not in ('B', 'E'):
		raise ValueError(f'quality-good runs exist for B and E, not {key!r}')
	version = RECORDED_VERSION if recorded else SEGMENTS_VERSION
	path = _segments_sidecar_path(pickle_root, cdf_path, fs, gap_factor,
	                              kind='recorded' if recorded else 'segments')
	_invalidate_if_stale(path, version, source_paths=(cdf_path,))
	if os.path.exists(path):
		try:
			return _as_segments(np.load(path))
		except (OSError, ValueError):
			pass                                    # unreadable sidecar: rebuilt below
	try:
		times_ns = (_recorded_sample_times if recorded else _good_sample_times)(cdf_path, key, probe)
	except Exception:
		return []
	runs = _good_run_bounds(times_ns, fs, gap_factor)
	# Written to a per-process temporary name, then renamed, so a reader never sees a half-written file.
	tmp_path = f'{path}.{os.getpid()}.tmp'
	try:
		os.makedirs(os.path.dirname(path), exist_ok=True)
		with open(tmp_path, 'wb') as fh:
			np.save(fh, runs)
		os.replace(tmp_path, path)
		_write_version(path, version)
	except OSError:
		try:
			os.remove(tmp_path)
		except OSError:
			pass
	return _as_segments(runs)


def _good_time_bounds(cdf_path, key, probe, pickle_root=None, fs=None):
	"""(first, last) quality-good sample time of a CDF as datetimes, or
	(None, None) when it has none or cannot be read -- what _pickle_time_bounds
	gave for the data pickle made from it, which held only good samples.

	_resolve_anchor needs these rather than cdf_time_bounds' raw ones: a file whose
	raw data reaches `start` while its good data stops short contributes nothing
	there, so it must not anchor the request.

	B and E: the first run's start and the last run's end, from the sidecar when
	pickle_root is given. F (FGM) has no quality filter, so its good bounds are
	its raw first and last records. fs defaults to the field's own rate: E's
	sidecar never takes B's selection (find_local_cdfs calls this for both)."""
	try:
		if key[0] == 'F':
			first, last = cdf_time_bounds(cdf_path, key='F', probe=probe)
			return (None, None) if first is None else (first.to_pydatetime(), last.to_pydatetime())
		if fs is None:
			fs = field_burst(key)[2]
		segments = (_segments_via_sidecar(cdf_path, key, fs, probe, pickle_root) if pickle_root is not None
		            else _segments_from_cdf(cdf_path, key, fs, probe))
	except Exception:
		return None, None
	if not segments:
		return None, None
	return segments[0][0].to_pydatetime(), segments[-1][1].to_pydatetime()


def find_local_cdfs(data_dir, inst, mode, start, end, probe: int = 1, verify: bool = True, pickle_root=None,
                    check=None):
	"""find_data_pickles over the CDFs themselves: sorted [(file_time, cdf_path)]
	for the local burst CDFs covering [start, end], picked by the same shared
	_resolve_anchor rule with the same bounds -- the naive anchor's GOOD sample
	bounds (_good_time_bounds), which are exactly the bounds its data pickle had.
	Local only: nothing is downloaded, and a confirmed gap falls forward to the
	next real file.

	One file per filename stamp, as data pickles are keyed: when two versions of
	one CDF are on disk (v2.2.0 and v2.2.1), the later one in sort order stands
	for it.

	pickle_root: where the good-run sidecars live (see _segments_via_sidecar);
	None reads the anchor's time and quality variables instead.

	check: see find_cdf_files. The anchor is probed only once it has validated --
	when the naive anchor was rejected upstream, the next one back is a file
	nothing has checked yet -- and the files returned are validated before the
	one-per-stamp pick, so a rejected v2.2.1 leaves its good v2.2.0 standing."""
	key = _bounds_key(inst)
	scan = lambda: _scan_cdf_files(data_dir, inst, mode, probe)
	if verify:
		anchor, all_files = _resolve_anchor(
			scan, start, lambda p: (_good_time_bounds(p, key, probe, pickle_root=pickle_root)
			                        if check is None or check([p]) else (None, None)))
	else:
		all_files = scan()
		anchor = _anchor_index(all_files, start)
	if anchor is None:
		return []
	candidates = [(ftime, path) for ftime, path in all_files[anchor:] if ftime <= end]
	if check is not None:
		passed = set(check([path for _ftime, path in candidates]))
		candidates = [(ftime, path) for ftime, path in candidates if path in passed]
	by_time = {}
	for ftime, path in candidates:
		by_time[ftime] = path
	return sorted(by_time.items())


def pair_with_next_cdf(data_files, data_dir, inst, mode, probe: int = 1, check=None):
	"""Pair each discovered file with its predecessor and successor, taking the
	first file's predecessor and the last file's successor from the CDFs on
	disk rather than from the request.

	A file's FFTs must not depend on which request computed them. A window
	near a file's end borrows samples from the next file, and one near its
	start from the previous file (see _compute_file_ffts). If the neighbours
	came from the request, the first or last file of a narrow request would
	lose the seam samples a wider request borrows.

	Filename stamps only, no CDF opens. The successor is picked by
	_fall_forward (leftmost file whose stamp is > this one), the predecessor
	by _anchor_index. One file per stamp, later in sort order winning, as in
	find_local_cdfs. A neighbour nowhere near the seam is harmless:
	_compute_file_ffts borrows only when its time falls inside a window.

	check: see find_cdf_files. These two neighbours come off disk, so nothing
	upstream has validated them, and the FFT worker reads them. Each is
	validated before it is handed on; a rejected one is deleted and the next
	file out takes its place. That file is not adjacent, so it lends no samples
	and the windows it would have filled are dropped, as at any gap. When the
	neighbour is fetched again, its new mtime marks the FFTs stale
	(get_or_compute_fft's source_paths).

	Returns [(file_time, path, prev_file_time, prev_path, next_file_time, next_path)]."""
	if not data_files:
		return []

	by_time = {}
	for ftime, path in _scan_cdf_files(data_dir, inst, mode, probe):
		by_time[ftime] = path
	on_disk = sorted(by_time.items())

	def usable(index):
		return check is None or bool(check([on_disk[index][1]]))

	first_time = data_files[0][0]
	# Rightmost file on disk strictly before this one -- _anchor_index' rule,
	# nudged off the boundary because it is inclusive. Stamps are whole seconds,
	# so a microsecond cannot skip a real neighbour.
	prev_index = _anchor_index(on_disk, first_time - timedelta(microseconds=1))
	while prev_index is not None and not usable(prev_index):
		prev_index = prev_index - 1 if prev_index > 0 else None
	before_first = on_disk[prev_index] if prev_index is not None else (None, None)

	last_time, last_path = data_files[-1]
	next_index = _fall_forward(on_disk, last_time)
	while next_index is not None and not usable(next_index):
		next_index = next_index + 1 if next_index + 1 < len(on_disk) else None
	after_last = on_disk[next_index] if next_index is not None else (None, None)

	paired = []
	for pos, (file_time, file_path) in enumerate(data_files):
		prev_pair = before_first if pos == 0 else data_files[pos - 1]
		next_pair = after_last if pos == len(data_files) - 1 else data_files[pos + 1]
		paired.append((file_time, file_path) + tuple(prev_pair) + tuple(next_pair))
	return paired


class MissingVariables(ValueError):
	"""A CDF that opens but lacks a variable the app reads: not a damaged download, a file of another make. MMS4's
	EDP burst files from 2023-07-04 on are such files: they hold the 2-D spin-plane field (Ex, Ey in DSL,
	mms4_edp_dce_dsl2d_brst_l2) and no mms4_edp_dce_gse_brst_l2 or any other 3-D E. missing: the names asked for
	and not there; present: every variable the file holds."""

	def __init__(self, cdf_path, missing, present):
		self.missing, self.present = tuple(missing), tuple(present)
		super().__init__(f'{os.path.basename(cdf_path)} has no {", ".join(self.missing)}; '
		                 f'it holds {", ".join(self.present)}')


def _check_cdf(cdf_path, key, probe):
	"""Raise unless the first and last record of every variable _cdf_to_df
	reads from this CDF can be read; MissingVariables when one is not there."""
	from cdf_file import open_cdf
	field = key[0]
	if field == 'F':
		names = ('Epoch', f'mms{probe}_fgm_b_gse_brst_l2')
	elif field == 'B':
		mode = _scm_mode(cdf_path)
		names = ('Epoch', f'mms{probe}_scm_acb_gse_{mode}_brst_l2', f'mms{probe}_scm_qf_scm123_{mode}_brst_l2')
	else:
		names = (f'mms{probe}_edp_epoch_brst_l2', f'mms{probe}_edp_dce_gse_brst_l2',
		         f'mms{probe}_edp_quality_brst_l2')
	with open_cdf(cdf_path) as cdf:
		present = cdf.keys()
		missing = [name for name in names if name not in present]
		if missing:
			raise MissingVariables(cdf_path, missing, present)
		n_records = len(cdf[names[0]])
		for name in names:
			var = cdf.raw_var(name)
			if n_records:
				var[0], var[n_records - 1]     # reading them is the check: a damaged record raises


# Every CDF version check_cdfs has passed in this process: (path, field letter,
# mtime_ns, size). Each check opens the CDF (most of the cost is the CDF library
# validating the file), so a file version is checked once per process. A file
# downloaded again has a new mtime and size, so it is checked again.
_CHECKED_CDFS = set()


def check_cdfs(jobs, corrupted_log=None, pickle_root=None):
	"""Check every (cdf_path, key, probe) job's CDF can be read, deleting and
	logging any that cannot with the same messages and corrupted_log line as
	ensure_data_pickle. Returns the paths in job order, None where a file was bad.

	Reading the first and last record of each variable _cdf_to_df needs catches
	the bad files downloads leave (an HTML error page saved as .cdf, a truncated
	file) at the cost of a few records. Runs in this process: a check is cheaper
	than starting a worker pool. Each file version is checked once per process
	(_CHECKED_CDFS) and once ever across runs (cdf_validation). The database is
	asked before the file is opened, because most of an open's cost is the CDF
	library validating the file.

	A file that fails is deleted and logged (that is how the acquisition phase
	refetches it), and the failure is first counted in the database, keyed on
	the name so the count survives the deletion. Once a name has failed
	GIVE_UP_AFTER times, the acquisition phase stops refetching it and the name
	goes into the interval manifest's corrupted section instead.

	No corrupt file outlives its detection. Bytes already recorded bad, still
	here only because the last delete failed (a locked file), are deleted now
	without being opened again, and logged again so the re-download loop
	retries them, but not counted again: a failed delete is not a failed
	download."""
	checked = []
	newly_passed = []
	for cdf_path, key, probe in jobs:
		if _archived_only(cdf_path, key):
			# The archive holds it and the CDF is gone: verified when archived, nothing to open.
			checked.append(cdf_path)
			continue
		try:
			file_stat = os.stat(cdf_path)
			version = (cdf_path, key[0], file_stat.st_mtime_ns, file_stat.st_size)
		except OSError:
			version = None
		if version in _CHECKED_CDFS:
			checked.append(cdf_path)
			continue
		# Asked before the open, which is the expensive part.
		if cdf_validation.passed(cdf_path, key, pickle_root=pickle_root):
			if version is not None:
				_CHECKED_CDFS.add(version)
			checked.append(cdf_path)
			continue
		if cdf_validation.failed(cdf_path, key, pickle_root=pickle_root):
			# These exact bytes are already known bad; opening them again would give the same answer.
			_delete_bad_cdf(cdf_path, 'already recorded bad', corrupted_log)
			checked.append(None)
			continue
		try:
			_check_cdf(cdf_path, key, probe)
		except Exception as exc:
			import acquisition       # here, not at the top: acquisition imports this module
			if acquisition._is_rate_limit_page(acquisition._head(cdf_path)):
				# Not a download that came down wrong: the SDC refused (429) and its
				# reply was saved under the CDF's name. Deleted and logged for the
				# re-download loop like any bad file, but not counted, as acquisition
				# treats a 429 page.
				_delete_bad_cdf(cdf_path, 'an SDC rate-limit (429) page, not counted', corrupted_log)
				checked.append(None)
				continue
			n_failures = cdf_validation.record_failure(cdf_path, key, pickle_root=pickle_root)
			attempt = (f'attempt {n_failures}/{cdf_validation.GIVE_UP_AFTER}' if n_failures
			           else 'attempt uncounted')
			if isinstance(exc, MissingVariables):
				_reject_missing_variables(cdf_path, key, probe, exc, attempt, corrupted_log)
			else:
				_delete_bad_cdf(cdf_path, f'{attempt}, {type(exc).__name__}: {exc}', corrupted_log)
			checked.append(None)
			continue
		if version is not None:
			_CHECKED_CDFS.add(version)
		newly_passed.append((cdf_path, key))
		checked.append(cdf_path)
	# One transaction for the batch rather than one fsync per file.
	if newly_passed:
		cdf_validation.record_passes(newly_passed, pickle_root=pickle_root)
	return checked


def _reject_missing_variables(cdf_path, key, probe, error, attempt, corrupted_log=None):
	"""_delete_bad_cdf for a CDF that lacks a variable the app reads (MissingVariables): the window gets one short
	line saying the file holds no MMS data the app can use, and the log file (app_log) the error itself, with what
	the file holds. Deleted, counted and handed to the re-download loop like any rejected file; the error itself
	goes to the log, not the window."""
	import app_log
	name = os.path.basename(cdf_path)
	size = os.path.getsize(cdf_path) if os.path.exists(cdf_path) else 0
	logged = app_log.exception(error, f'Bad CDF, deleting: {name} ({attempt})', path=cdf_path, size=size,
	                           missing=','.join(error.missing))
	if key[0] == 'E' and f'mms{probe}_edp_dce_dsl2d_brst_l2' in error.present:
		why = f'this MMS{probe} E file holds only the 2-D spin-plane field; the app needs 3-D E'
	else:
		why = 'the file lacks a variable the app reads'
	print(f'{name}: no MMS data usable here ({why}). Deleted ({attempt})'
	      + (f'; details in {logged}' if logged else ''))
	_delete_bad_cdf(cdf_path, attempt, corrupted_log, announce=False)


def _delete_bad_cdf(cdf_path, why, corrupted_log=None, announce=True):
	"""Delete a CDF check_cdfs has rejected and, given a log, hand it to the
	re-download loop, with the same messages and log line as ensure_data_pickle.
	announce=False leaves out the 'Bad CDF, deleting' line, for a caller that has
	said why in its own words."""
	size = os.path.getsize(cdf_path) if os.path.exists(cdf_path) else 0
	if announce:
		print(f'Bad CDF, deleting: {os.path.basename(cdf_path)} — {size} bytes, {why}')
	try:
		os.remove(cdf_path)
	except PermissionError:
		print(f'Cannot delete locked file: {os.path.basename(cdf_path)}')
	except FileNotFoundError:
		pass
	if corrupted_log:
		with _corrupted_log_lock:
			with open(corrupted_log, 'a') as fh:
				fh.write(cdf_path + '\n')


def cdf_check(key, probe, pickle_root=None, corrupted_log=None):
	"""check_cdfs bound to one field and probe: check(paths) -> the paths that
	validated, in order, every rejected one deleted, logged and counted.

	Discovery takes this as `check` (find_cdf_files, find_local_cdfs,
	pair_with_next_cdf) and calls it before it opens a file and on everything it
	hands back, so nothing downstream of discovery ever meets a file validation
	has not passed. A file already passed in this process costs a stat and a set
	lookup."""
	def check(paths):
		# A path missing from disk was already rejected (and counted) or has
		# gone; either way there is nothing to validate, and check_cdfs would
		# count it again. An archived CDF gone from disk can still be read
		# (preproc_archive).
		paths = [path for path in paths if os.path.exists(path) or _archived_only(path, key)]
		if not paths:
			return []
		results = check_cdfs([(path, key, probe) for path in paths], corrupted_log=corrupted_log,
		                     pickle_root=pickle_root)
		return [path for path in results if path is not None]
	return check


# ---------------------------------------------------------------- FFT scratch: no FFT cache across requests
#
# FFTs are cheap enough to compute per request, and a cache of them grows to several times the CDF bytes, so FFT
# pickles are not kept between requests. They live in a scratch folder per process,
#     <pickle_root>/fft_scratch/<os.name>-<pid>-<stamp>/mms/<probe>/<inst>/<mode>/fft/...
# deleted when the last fft_scratch_scope on the root ends (the event window's Run), by drop_fft_scratch (a census
# day), at interpreter exit, and -- for a process that died without cleaning -- by the next process to use the root.
# Within one request the pickles are how the worker pool hands spectra to the export and image steps, so they are
# kept until the request ends; a second request computes its FFTs again.
FFT_SCRATCH_DIR = 'fft_scratch'
FFT_SCRATCH_ENV = 'FFTCALCULATOR_FFT_SCRATCH_TAG'
_fft_scratch_lock = threading.Lock()
_fft_tag_lock = threading.Lock()   # its own lock: fft_scratch_dir asks for the tag while holding _fft_scratch_lock
_fft_scratch_tag = None
_fft_scratch_roots = set()     # normalised roots this process has handed a scratch path under
_fft_scratch_users = {}        # normalised root -> open fft_scratch_scope count


def _scratch_tag():
	"""<os.name>-<pid>-<stamp>, one per process. A multiprocessing worker takes its parent's from the environment, so
	any path it computes names the parent's folder. Any other program that inherits the variable (a subprocess the
	app starts) ignores it and makes its own."""
	global _fft_scratch_tag
	if _fft_scratch_tag is None:
		with _fft_tag_lock:            # two threads asking first must not make two tags a second apart
			if _fft_scratch_tag is None:
				inherited = os.environ.get(FFT_SCRATCH_ENV)
				if inherited and multiprocessing.parent_process() is not None:
					_fft_scratch_tag = inherited
				else:
					_fft_scratch_tag = f'{os.name}-{os.getpid()}-{datetime.now():%Y%m%dT%H%M%S}'
					os.environ[FFT_SCRATCH_ENV] = _fft_scratch_tag
	return _fft_scratch_tag


def _scratch_owner(tag):
	"""(os.name, pid) a scratch folder name was made by, or (None, None) for a name that is not a scratch tag."""
	parts = tag.split('-')
	try:
		return parts[0], int(parts[1])
	except (IndexError, ValueError):
		return None, None


def _owns_fft_scratch():
	"""True in the process that made this process's tag; False in a multiprocessing worker, which never deletes."""
	return _scratch_owner(_scratch_tag()) == (os.name, os.getpid())


def _rmtree_quiet(path):
	"""Delete a folder tree without ever raising, and return the bytes removed. A file another process still holds
	open (Windows) stays, and so does its folder; the next sweep or drop takes it."""
	freed = 0
	for dirpath, _dirs, names in os.walk(path, topdown=False):
		for name in names:
			file_path = os.path.join(dirpath, name)
			try:
				size = os.path.getsize(file_path)
				os.remove(file_path)
				freed += size
			except OSError:
				pass
		try:
			os.rmdir(dirpath)
		except OSError:
			pass
	return freed


def _sweep_dead_fft_scratch(root):
	"""Delete the scratch folders of processes that ended without cleaning (a crash, a kill): made on this OS, by a
	pid that is not running. post_verify._alive is the liveness check (OpenProcess on Windows, where os.kill(pid, 0)
	would end the process). A WSL folder and a Windows folder on the same drive never judge each other, since their
	pids come from different systems. A pid reused by a new process keeps its folder until that one ends too, which
	only delays the delete."""
	base = os.path.join(root, FFT_SCRATCH_DIR)
	try:
		names = os.listdir(base)
	except OSError:
		return
	from post_verify import _alive
	for name in names:
		owner_os, pid = _scratch_owner(name)
		if owner_os != os.name or pid is None or pid == os.getpid():
			continue
		if not _alive(pid):
			_rmtree_quiet(os.path.join(base, name))


def fft_scratch_dir(pickle_root):
	"""This process's FFT scratch folder under pickle_root. Creates nothing (the writer makes the folders it needs).
	The first call for a root registers it for deletion at exit and sweeps dead processes' scratch from it."""
	key = os.path.normpath(pickle_root)
	if key not in _fft_scratch_roots:
		with _fft_scratch_lock:
			if key not in _fft_scratch_roots:
				_fft_scratch_roots.add(key)
				if _owns_fft_scratch():
					_sweep_dead_fft_scratch(pickle_root)
	return os.path.join(pickle_root, FFT_SCRATCH_DIR, _scratch_tag())


def drop_fft_scratch(pickle_root, force=False):
	"""Delete this process's FFT scratch under pickle_root now and return the bytes freed. Only the process that owns
	it deletes (a multiprocessing worker gets 0). While a fft_scratch_scope is open on the root nothing is deleted
	(0): that request is still reading its pickles, and the scope deletes when it ends. force: delete regardless
	(exit only)."""
	if not _owns_fft_scratch():
		return 0
	if not force and _fft_scratch_users.get(os.path.normpath(pickle_root), 0) > 0:
		return 0
	# The empty fft_scratch parent stays: removing it could race another process making its first folder there.
	return _rmtree_quiet(os.path.join(pickle_root, FFT_SCRATCH_DIR, _scratch_tag()))


@contextmanager
def fft_scratch_scope(pickle_root):
	"""One request's use of the FFT scratch (the event window's Run). The scratch is deleted when the last open scope
	on the root ends, so two requests overlapping in one process never delete each other's FFTs. Yields a dict whose
	'freed' is the bytes deleted at the end (0 when another scope was still open)."""
	key = os.path.normpath(pickle_root)
	result = {'freed': 0}
	with _fft_scratch_lock:
		_fft_scratch_users[key] = _fft_scratch_users.get(key, 0) + 1
	try:
		yield result
	finally:
		with _fft_scratch_lock:
			_fft_scratch_users[key] -= 1
			last = _fft_scratch_users[key] == 0
		if last:
			result['freed'] = drop_fft_scratch(pickle_root)


def _drop_all_fft_scratch():
	"""At exit: delete this process's scratch under every root it used, open scopes or not."""
	for key in list(_fft_scratch_roots):
		try:
			drop_fft_scratch(key, force=True)
		except Exception:
			pass


atexit.register(_drop_all_fft_scratch)


def _fft_pickle_path(pickle_root, inst, mode, pad, file_time, probe: int = 1, step: float = 0.05):
	"""
	Path for the per-file FFT result pickle.
	{scratch}/mms/{probe}/{inst}/{mode}/fft/pad{pad:.3f}[_step{step:.3f}]_full/{YYYY}/{MM}/{DD}/{HHMMSS}.pkl
	where {scratch} is this process's fft_scratch_dir(pickle_root), deleted when the request ends (see the FFT
	scratch block above). Each pad value gets its own subdirectory since it determines frequency resolution.

	step is in the key too, whenever it is not 0.05, because the rows sit one window
	centre per step. A pickle built at one step and read at another hands the binner
	FFTs at the wrong spacing: a 0.05 s grid over 0.10 s rows leaves every other column
	empty, and a 0.10 s grid over 0.05 s rows averages two FFTs into each column. Either
	way it breaks the rule that every display column holds exactly one FFT.
	spike_biggest_burst_fft uses step 0.10, plot_biggest_spikes and event_export 0.05.

	The pickles hold the whole one-sided spectrum to Nyquist, so the frequency
	ceiling (lpf_lim) is not in the key: it is applied where the rows are binned
	(_FftGrid.add and _bin_fft_dataframe in short_interval.py). The '_full' suffix
	sets these apart from pad-only pickles that were truncated at a ceiling.
	"""
	sub = f'pad{pad:.3f}_full' if f'{step:.3f}' == '0.050' else f'pad{pad:.3f}_step{step:.3f}_full'
	return os.path.join(
		fft_scratch_dir(pickle_root),
		f'mms/{probe}/{inst}/{mode}/fft/{sub}',
		file_time.strftime('%Y/%m/%d/%H%M%S.pkl'),
	)


# Whether _adopt_legacy_fft_pickle may move a pad-only FFT pickle into an
# lpf-keyed path instead of recomputing it. Off: such a pickle was truncated at
# some frequency ceiling and must never stand in for a full-spectrum one.
ADOPT_LEGACY_FFT_CACHE = False


def _legacy_fft_path(fft_pkl):
	"""The pad-only path corresponding to an lpf-keyed one (a 'padX_lpfY' directory), or None.

	Works on the finished path's pad directory, because callers hold only the
	path, not the (pickle_root, inst, mode, pad, file_time, probe) it was built from.
	"""
	head, tail = os.path.split(fft_pkl)                       # .../HHMMSS.pkl
	rest, dd   = os.path.split(head)
	rest, mm   = os.path.split(rest)
	rest, yyyy = os.path.split(rest)
	base, sub  = os.path.split(rest)                           # sub = padX_lpfY
	if '_lpf' not in sub:
		return None
	return os.path.join(base, sub.split('_lpf')[0], yyyy, mm, dd, tail)


def _adopt_legacy_fft_pickle(fft_pkl, pad, lpf_lim):
	"""Move a pad-only FFT pickle into its lpf-keyed path when its content was
	computed at this ceiling, instead of recomputing it. Returns True if moved.
	Does nothing while ADOPT_LEGACY_FFT_CACHE is off.

	Adoptable in exactly two cases:
	  * non-empty and its max frequency equals the top grid frequency for this
	    (pad, lpf_lim): proof it was built at this ceiling, since a pickle
	    truncated at lpf_lim holds every grid bin up to it (Nyquist, 4096 Hz at
	    SAMPLE_RATE, is above every ceiling in use, so the mask and not the data
	    decides the top bin);
	  * empty: an empty result is empty at any ceiling. It means no window in
	    that file could be filled, a property of the data, not of lpf_lim.

	Anything else is left where it is for the normal compute path to rebuild.
	The file is moved, not copied (these run to gigabytes), and a non-matching
	one stays readable at its old path.
	"""
	if not ADOPT_LEGACY_FFT_CACHE:
		return False
	legacy = _legacy_fft_path(fft_pkl)
	if not legacy or not os.path.exists(legacy):
		return False

	Df = 1.0 / (pad * 2)
	expected_max = int(np.floor(lpf_lim / Df) * Df)
	try:
		legacy_df = pd.read_pickle(legacy)
		if not legacy_df.empty and int(legacy_df['frequency'].max()) != expected_max:
			return False
	except Exception:
		return False

	os.makedirs(os.path.dirname(fft_pkl), exist_ok=True)
	try:
		os.replace(legacy, fft_pkl)
	except OSError:
		return False
	try:
		os.replace(_version_path(legacy), _version_path(fft_pkl))
	except OSError:
		pass
	return True


class _WindowLength:
	"""What every FFT window of n_samples samples shares, built once per length per file rather than once per
	window (np.hanning alone cost twice the FFT): the Hann window and its mean square (its power loss), the bins
	kept, their frequencies snapped to the Df grid, and where the one-sided doubling stops."""

	def __init__(self, n_samples, fs, Df, freq_top):
		self.n_samples = n_samples
		self.hann = np.hanning(n_samples)
		self.hann_mean_square = np.mean(self.hann**2)
		snapped = (np.round(np.fft.rfftfreq(n_samples, d=1/fs) / Df) * Df).astype(int)
		# Keep the entire one-sided spectrum; the frequency ceiling is applied when rows are binned. The upper
		# bound is the grid's own top bin, freq_top.
		self.kept = (snapped >= 0) & (snapped <= freq_top)
		self.kept_freqs = snapped[self.kept].astype(np.int16)
		# One-sided correction: double each bin that has a negative-frequency twin. DC never does, and neither
		# does the Nyquist bin (n/2) of an even-length window. Odd n has no Nyquist bin.
		n_bins = n_samples // 2 + 1
		self.twin_end = n_bins - 1 if n_samples % 2 == 0 else n_bins


class FileWindows:
	"""One file's FFT windows (_file_windows), in centre order: centres_ns[i] is window i's centre (int64 ns),
	lengths[i] its _WindowLength, power[i] its one-sided PSD over lengths[i].kept_freqs, as float32."""

	def __init__(self, centres_ns, lengths, power):
		self.centres_ns = np.asarray(centres_ns, dtype=np.int64)
		self.lengths = lengths
		self.power = power

	def __len__(self):
		return len(self.power)

	def frame(self):
		"""The windows as a DataFrame of rows (time, frequency, power): one row per kept frequency bin of each
		window, time the window centre, frequency snapped to the Df grid (int Hz), power the one-sided PSD."""
		if not self.power:
			return pd.DataFrame(columns=['time', 'frequency', 'power'])
		n_kept = [length.kept_freqs.size for length in self.lengths]
		return pd.DataFrame({
			'time':      np.repeat(self.centres_ns.astype('datetime64[ns]'), n_kept),
			'frequency': np.concatenate([length.kept_freqs for length in self.lengths]),
			'power':     np.concatenate(self.power),
		})


def _compute_file_ffts(curr_path, next_path, key, inst, mode, fs, pad, n_expected, Df, file_time, next_file_time, step=0.05, jitter_factor=None, prev_path=None, prev_file_time=None):
	"""The FFT windows of _file_windows, whose centers lie in [file_time, next_file_time), as a DataFrame of rows
	(time, frequency, power): one row per kept frequency bin of each window, time the window centre, frequency
	snapped to the Df grid (int Hz), power the one-sided PSD."""
	return _file_windows(curr_path, next_path, key, inst, mode, fs, pad, n_expected, Df, file_time, next_file_time,
	                     step=step, jitter_factor=jitter_factor, prev_path=prev_path,
	                     prev_file_time=prev_file_time).frame()


def _file_windows(curr_path, next_path, key, inst, mode, fs, pad, n_expected, Df, file_time, next_file_time,
                  step=0.05, jitter_factor=None, prev_path=None, prev_file_time=None):
	"""
	Compute FFT windows whose centers lie in [file_time, next_file_time).

	Returns a FileWindows: each window's centre and its kept one-sided PSD.

	Three files are in play and the middle one owns the centres: curr_path
	supplies the samples, and prev_path and next_path are opened on demand only
	when a window overhangs one end of curr or the other. All three are burst
	CDFs read by read_burst_signal -- |field| per sample, from the preprocessed
	archive when it holds the file (a data pickle still works). Only the two
	neighbours are ever needed: a window is at most 2*pad wide and files are far
	longer, so it can never reach past the file next door.

	The next file is read only as far as next_file_time + pad, so no borrowed
	sample is later than the centre range. The previous file is read whole,
	because read_burst_data can stop a read early but cannot start one late; it
	is read at most once per file and only when a window actually reaches back.

	Window-fill rule: a window is computed only when real samples fill it, and
	it borrows across a file seam in both directions to fill it:
	  n == 0                          skip entirely (no data in window)
	  window starts before curr's first sample -> borrow curr's head from prev
	  window ends after curr's last sample     -> borrow curr's tail from next
	    combined n >= n_full          compute FFT with frequency snapping
	    combined n <  n_full          skip
	A window can be short at both ends at once (a file shorter than 2*pad), so
	both borrows run, back first then forward. Every row therefore stands for a
	full 2*pad window, wherever it sits.

	n_full, not the n_expected argument, is what "filled" means: n_expected
	comes from the nominal sample rate, which is ~14 ppm faster than the clock
	that wrote the timestamps, so it overstates a gap-free window's sample count
	by one in some windows. n_full is derived from this file's own timestamps
	(see below). jitter_factor is the sample-period margin that tells a real
	hole from timestamp jitter, deliberately not the segment threshold (see
	CADENCE_JITTER_FACTOR).
	"""
	# |field| per sample, once per file (read_burst_signal): from the archive when it holds the file.
	curr_time_ns, curr_signal = read_burst_signal(curr_path, key, fs=fs)
	if curr_time_ns.size == 0:
		return FileWindows([], [], [])

	next_read         = False
	next_time_ns      = None
	next_signal       = None

	prev_time_ns      = None
	prev_signal       = None
	prev_tried        = False         # a prev that turns out empty must not be reread

	step_ns           = int(step * 1e9)
	pad_ns            = int(pad  * 1e9)
	file_time_ns      = np.datetime64(file_time, 'ns').astype(np.int64).item()
	# int(...) makes curr_time_ns[0] a plain Python int: under numpy 2.x,
	# np.datetime64(x, 'ns') raises for a numpy.int64 scalar. start_ns seeds
	# center_ns, which every np.datetime64() call in the loop below uses, so it
	# must be a plain int whichever side of max() wins.
	start_ns          = max(file_time_ns, int(curr_time_ns[0]) - pad_ns)
	next_file_time_ns = (np.datetime64(next_file_time, 'ns').astype(np.int64).item()
	                     if next_file_time is not None else None)
	data_end_ns = int(curr_time_ns[-1]) + pad_ns + step_ns
	end_ns      = min(next_file_time_ns, data_end_ns) if next_file_time_ns is not None else data_end_ns

	# How many samples a gap-free 2*pad window holds, from this file's own
	# timestamps rather than the nominal rate.
	#
	# n_expected is int(fs * 2 * pad) -- 4096 at fs=8192, pad=0.25 -- with fs
	# the nominal 8192. The spacecraft clock runs ~14 ppm slow, so the real
	# period is 122072 ns (8191.887 Hz; see the SAMPLE_RATE comment) and a 5e8 ns
	# window is 4095.94 periods wide: it holds 4095 or 4096 samples depending on
	# where its edges fall between two samples. Testing against the nominal 4096
	# would drop gap-free windows that happen to hold 4095.
	#
	# Mean, not median: Epoch times are quantised to whole microseconds, so the
	# 122072 ns period arrives as a mix of mostly 122000 and some 123000 ns
	# steps. The median (122000) implies 4098 samples per window and would drop
	# every window; the mean recovers ~122072 and implies 4095.
	#
	# Spacings wider than CADENCE_JITTER_FACTOR periods are holes and are left
	# out, so a hole cannot lengthen the period. min() keeps the count from
	# rising above the nominal one, so a mis-estimated period can only make the
	# test more permissive. A real hole is thousands of samples wide and cannot
	# hide inside the one-sample spread between 4095 and 4096.
	n_full = n_expected
	if curr_time_ns.size > 1:
		spacings_ns = np.diff(curr_time_ns)
		jitter      = CADENCE_JITTER_FACTOR if jitter_factor is None else jitter_factor
		spacings_ns = spacings_ns[spacings_ns <= jitter * 1e9 / fs]
		if spacings_ns.size:
			n_full = min(n_expected, int((2 * pad_ns) // spacings_ns.mean()))

	# The whole one-sided grid, DC to Nyquist, with no ceiling applied: its top bin bounds the bins kept.
	freq_top = (np.round(np.arange(0, (fs / 2) / Df + 1)) * Df).astype(int)[-1]
	by_length = {}                    # n_samples -> _WindowLength
	centres_ns, lengths, powers = [], [], []

	center_ns = start_ns
	print(f'Computing FFTs for {file_time}...')

	while center_ns < end_ns:
		fft_start_ns = center_ns - pad_ns
		fft_end_ns   = center_ns + pad_ns

		lo  = np.searchsorted(curr_time_ns, fft_start_ns, side='left')
		hi  = np.searchsorted(curr_time_ns, fft_end_ns,   side='right')
		n_samples = hi - lo

		if n_samples == 0:
			center_ns += step_ns
			continue

		if n_samples < n_full:
			# Head of the window: does it start before this file's first sample?
			# Only then is there anything for the previous file to supply.
			back_in_window = (prev_path is not None and fft_start_ns < int(curr_time_ns[0]))

			if back_in_window:
				if not prev_tried:
					prev_tried = True
					read_times_ns, read_signal = read_burst_signal(prev_path, key, fs=fs)
					if read_times_ns.size:
						prev_time_ns, prev_signal = read_times_ns, read_signal
				if prev_time_ns is not None:
					first_time_ns = int(curr_time_ns[lo])
					n_needed  = n_full - n_samples
					prev_lo = np.searchsorted(prev_time_ns, fft_start_ns,  side='left')
					prev_hi = np.searchsorted(prev_time_ns, first_time_ns, side='left')
					# Take the samples nearest the seam, so what is borrowed is
					# contiguous with curr's head rather than a detached lump
					# from the far side of a hole in the previous file.
					prev_lo_clipped = max(prev_lo, prev_hi - n_needed)
					if prev_lo_clipped < prev_hi:
						window_signal = np.concatenate([prev_signal[prev_lo_clipped:prev_hi], curr_signal[lo:hi]])
						n_samples = len(window_signal)

			# Tail of the window, on whatever the head borrow left short. A file
			# shorter than 2*pad is short at both ends, so this is not an elif.
			next_in_window = (next_file_time_ns is not None and next_file_time_ns <= fft_end_ns)

			if n_samples < n_full and next_in_window:
				if not next_read:
					next_read = True
					next_time_ns, next_signal = read_burst_signal(next_path, key, until_ns=next_file_time_ns + pad_ns,
					                                              fs=fs)   # seam only: nothing later is borrowed
				last_time_ns = curr_time_ns[hi - 1]
				n_needed     = n_full - n_samples
				next_lo = np.searchsorted(next_time_ns, last_time_ns, side='right')
				next_hi = np.searchsorted(next_time_ns, fft_end_ns,   side='right')
				next_hi_clipped = min(next_lo + n_needed, next_hi)
				if next_lo < next_hi_clipped:
					# head is whatever the backward borrow produced, if any
					head_signal = window_signal if n_samples != hi - lo else curr_signal[lo:hi]
					window_signal = np.concatenate([head_signal, next_signal[next_lo:next_hi_clipped]])
					n_samples = len(window_signal)

			if n_samples < n_full:
				# Still short after reaching both ways: either the burst
				# starts or ends here, or the shortfall is a gap inside this
				# file. Either way the window cannot be filled with real
				# samples, so it is not computed.
				center_ns += step_ns
				continue

		if n_samples == hi - lo:  # no concatenation happened, use a direct slice
			window_signal = curr_signal[lo:hi]
		length = by_length.get(n_samples)
		if length is None:
			length = by_length[n_samples] = _WindowLength(n_samples, fs, Df, freq_top)
		signal = window_signal - np.mean(window_signal)

		signal_fft      = np.fft.rfft(signal * length.hann)
		# One-sided PSD with the Hann window's power loss divided out. With the
		# doubling below, Parseval holds exactly:
		#   sum(signal_psd) * fs / n_samples == mean((signal * hann)**2) / u
		signal_psd     = (np.abs(signal_fft)**2) / (fs * length.hann_mean_square * n_samples)
		signal_psd[1:length.twin_end] = signal_psd[1:length.twin_end] * 2

		centres_ns.append(center_ns)
		lengths.append(length)
		powers.append(signal_psd[length.kept].astype(np.float32))

		center_ns += step_ns

	return FileWindows(centres_ns, lengths, powers)


def _compute_and_save_fft(file_args, key, inst, mode, fs, pad, n_expected, Df, step=0.05):
	"""
	Worker function for parallel FFT computation.
	file_args: (curr_path, next_path, file_time, next_file_time, fft_pkl,
	            prev_path, prev_file_time) -- the last two optional

	Always writes fft_pkl (+ version sidecar), even when the result has zero
	rows: an empty pickle on disk marks "already computed, no FFT windows
	here". Short files and burst edges produce zero rows because windows that
	cannot be filled are skipped (see _compute_file_ffts). Returns fft_pkl;
	callers read it and skip empty DataFrames themselves (e.g. gen_fft's
	`if file_fdf.empty: continue`).
	"""
	curr_path, next_path, file_time, next_file_time, fft_path = file_args[:5]
	# A 5-element file_args (no prev) still works and gets no backward borrow.
	# See pair_with_next_cdf for the full shape.
	prev_path, prev_file_time = file_args[5:7] if len(file_args) >= 7 else (None, None)

	# The sources are all three burst CDFs this FFT reads: its own file, the
	# next one (whose leading samples fill this file's trailing windows) and the
	# previous one (whose trailing samples fill its leading windows). So a
	# neighbour that arrives or changes makes this file's FFTs stale.
	_invalidate_if_stale(fft_path, FFT_PICKLE_VERSION[inst],
	                     source_paths=tuple(
	                         source_path for source_path in (curr_path, next_path, prev_path) if source_path))

	if os.path.exists(fft_path):
		return fft_path
	file_fdf = _compute_file_ffts(
		curr_path, next_path, key, inst, mode, fs,
		pad, n_expected, Df, file_time, next_file_time, step,
		prev_path=prev_path, prev_file_time=prev_file_time
	)
	os.makedirs(os.path.dirname(fft_path), exist_ok=True)
	file_fdf.to_pickle(fft_path)
	_write_version(fft_path, FFT_PICKLE_VERSION[inst])
	if not file_fdf.empty:
		print(f'Saved FFT pickle: {fft_path}')
	return fft_path


def get_or_compute_fft(file_args, key, inst, mode, fs, pad, n_expected, Df, step=0.05):
	"""_compute_and_save_fft for the single-process path (short_interval.py):
	returns the FFT DataFrame itself instead of the pickle path.

	_compute_and_save_fft returns a path because it runs in pool workers
	(compute_ffts, gen_fft, prewarm), whose DataFrame would have to cross
	processes anyway. Here the computed DataFrame is already in memory, so it
	is returned directly; the pickle is still written for later calls. A
	pickle already on disk is read.
	"""
	curr_path, next_path, file_time, next_file_time, fft_path = file_args[:5]
	# A 5-element file_args (no prev) still works and gets no backward borrow.
	# See pair_with_next_cdf for the full shape.
	prev_path, prev_file_time = file_args[5:7] if len(file_args) >= 7 else (None, None)

	# All three CDFs this FFT reads are its sources (see _compute_and_save_fft).
	_invalidate_if_stale(fft_path, FFT_PICKLE_VERSION[inst],
	                     source_paths=tuple(
	                         source_path for source_path in (curr_path, next_path, prev_path) if source_path))

	if os.path.exists(fft_path):
		return pd.read_pickle(fft_path)

	file_fdf = _compute_file_ffts(
		curr_path, next_path, key, inst, mode, fs,
		pad, n_expected, Df, file_time, next_file_time, step,
		prev_path=prev_path, prev_file_time=prev_file_time
	)
	os.makedirs(os.path.dirname(fft_path), exist_ok=True)
	file_fdf.to_pickle(fft_path)
	_write_version(fft_path, FFT_PICKLE_VERSION[inst])
	if not file_fdf.empty:
		print(f'Saved FFT pickle: {fft_path}')
	return file_fdf


def _parse_cdf_time(path):
	"""14-digit filename timestamp embedded in a burst CDF path, as a datetime."""
	stamp = re.search(r'_(\d{14})_', path)
	return datetime.strptime(stamp.group(1), '%Y%m%d%H%M%S')


def slice_cdf_files(cdf_files, start, end):
	"""Slice an already-discovered cdf_files list (e.g. the other half of
	prewarm()'s return value) down to the files relevant to [start, end],
	using the filename-timestamp anchor (_parse_cdf_time + _anchor_index):
	no rescan, no CDF opens. Manifest writing still clips to the exact window,
	but slicing first avoids opening and checking files far outside it that
	belonged to a wider prewarmed request."""
	timed = sorted((_parse_cdf_time(path), path) for path in cdf_files)
	anchor = _anchor_index(timed, start)
	if anchor is None:
		return [path for _, path in timed]
	return [path for ftime, path in timed[anchor:] if ftime <= end]


def _ensure_data_pickle_job(job, pickle_root, corrupted_log, lock):
	cdf_path, key, probe = job
	return ensure_data_pickle(cdf_path, pickle_root, key, corrupted_log=corrupted_log, lock=lock, probe=probe)


def ensure_data_pickles(jobs, pickle_root, corrupted_log=None, max_workers=MAX_POOL_WORKERS):
	"""ensure_data_pickle for every (cdf_path, key, probe) job on one process pool.

	Callers must deduplicate `jobs` first: two workers must never write the
	same pickle at once, and this function does not deduplicate.

	Returns pickle paths in the same order as jobs (None where the source
	CDF was corrupt)."""
	with Manager() as manager:
		lock = manager.Lock()
		ensure_one = partial(_ensure_data_pickle_job, pickle_root=pickle_root, corrupted_log=corrupted_log, lock=lock)
		return _pool_map(ensure_one, jobs, max_workers, 'CDF -> data pickle conversion')


def _compute_fft_job(job):
	"""One compute_ffts job: (file_time, DataFrame) when the job's stream flag is set, else (file_time, None)."""
	file_args, key, inst, mode, fs, pad, n_expected, Df, step, stream = job
	file_time = file_args[2]
	if stream:
		df = get_or_compute_fft(file_args, key=key, inst=inst, mode=mode, fs=fs,
		                        pad=pad, n_expected=n_expected, Df=Df, step=step)
		return file_time, df
	# No window wants this file's rows back: the FFT pickle is still written,
	# but None is returned, so a possibly huge DataFrame is neither sent over
	# the process boundary nor piled up in the parent with every other file's.
	_compute_and_save_fft(file_args, key=key, inst=inst, mode=mode, fs=fs,
	                      pad=pad, n_expected=n_expected, Df=Df, step=step)
	return file_time, None


def compute_ffts(jobs, max_workers=MAX_POOL_WORKERS):
	"""get_or_compute_fft for every FFT job on one process pool. Each job is
	(file_args, key, inst, mode, fs, pad, n_expected, Df, step, stream).

	Returns [(file_time, dataframe_or_None), ...] in job order. A job whose
	`stream` flag is True returns its DataFrame (it crosses the process
	boundary once, so the caller need not read the pickle back). With `stream`
	False the FFT pickle is still written but None is returned, so large
	results do not pile up in this process.

	Callers spanning overlapping requests must deduplicate jobs by the fft_pkl
	path inside file_args first (see prewarm); this function does not."""
	return _pool_map(_compute_fft_job, jobs, max_workers, 'FFT computation')


def stream_ffts(jobs, max_workers=MAX_POOL_WORKERS):
	"""compute_ffts as a generator: yields each (file_time, dataframe_or_None)
	in job order as soon as it is ready, instead of returning the whole list.

	ProcessPoolExecutor.map submits every job at once and hands results back
	in job order, so a consumer can draw one chunk while the pool computes the
	next files. The per-good-chunk plotting path (plot_good_chunks in
	short_interval.py) relies on that: drawing is far slower than the FFTs.
	Job order (not completion order) means a caller that submits a burst's
	files in time order gets them back in time order.

	Memory: map submits everything up front, so finished results pile up if
	the consumer lags. Fine for per-chunk mode, which draws and discards each
	chunk and is meant for a handful of bursts; for hundreds of files, batch
	the job list over one pool instead."""
	try:
		with ProcessPoolExecutor(max_workers=max_workers) as pool:
			yield from pool.map(_compute_fft_job, jobs)
	except BrokenProcessPool as exc:
		# _pool_map's failure message; that helper collects results, so it cannot be used here.
		raise RuntimeError(
			f'streamed FFT computation: a worker process died before returning '
			f'a result (max_workers={max_workers}). See _pool_map for the usual '
			f'cause and fix (PLASMA_MAX_WORKERS, or the Windows pagefile).'
		) from exc


def _cluster_good_segments(segs, tol):
	"""Cluster (good_start, good_end, file_time, probe) qf-good segments into
	bursts by TIME-SPAN OVERLAP within `tol`, across every probe and file --
	the robust "same burst" test when per-probe file start times differ. MMS
	commands all four probes over the same interval, so their good-data spans
	overlap even when the individual start stamps don't; distinct bursts sit
	far apart in time, so nothing false-merges. A later segment joins the
	running cluster when it starts no more than `tol` after the cluster's
	current end; a gap larger than `tol` starts a new cluster. There is NO
	reference probe -- the cluster is defined purely by which spans touch.

	Returns a list of (cluster_start, cluster_end, needs):
	  cluster_start -- earliest good start in the cluster (the image's t=0 origin)
	  cluster_end   -- latest good end in the cluster
	  needs         -- set of (file_time, probe) whose FFT DataFrame the cluster's
	                   image is drawn from (a file split into two qf runs by a bad
	                   stretch wider than `tol` appears in two adjacent clusters)."""
	clusters = []
	cluster_start = cluster_end = None
	needs = set()
	for seg_start, seg_end, file_time, probe in sorted(segs, key=lambda s: s[0]):
		if cluster_end is not None and seg_start <= cluster_end + tol:
			cluster_end = max(cluster_end, seg_end)
			needs.add((file_time, probe))
		else:
			if cluster_end is not None:
				clusters.append((cluster_start, cluster_end, needs))
			cluster_start, cluster_end, needs = seg_start, seg_end, {(file_time, probe)}
	if cluster_end is not None:
		clusters.append((cluster_start, cluster_end, needs))
	return clusters


def _plan_fft_jobs(data_dir, pickle_root, specs, step=0.05, max_workers=MAX_POOL_WORKERS,
                   corrupted_log=None, download=False):
	"""Discovery + CDF checks + per-file FFT job construction, shared by prewarm
	(batch compute) and stream_good_chunk_ffts (streamed compute). Each spec is
	(key, probe, pad, lpf_lim, windows), windows an iterable of (st, ts, stream)
	(window start, window end, whether to return the rows): find_cdf_files across
	every spec, validating as it discovers (see cdf_check -- an unreadable CDF is
	deleted and logged before any job is planned on it, and before the manifest
	step sees the lists returned here), then find_local_cdfs per window and one
	FFT job per unique file, its seam neighbours validated too. Jobs carry CDF
	paths: the FFT workers read the CDFs directly, and no data pickle is written.
	pickle_root is where the FFT pickles and good-run sidecars live. max_workers
	is unused (the checks run in this process) and kept for callers.

	Returns (fft_jobs, fft_owner, manifest_specs):
	  fft_jobs       {fft_pkl: job_tuple}    -- deduped across overlapping
	                                            windows/specs (same file -> one job)
	  fft_owner      {fft_pkl: (key, probe)} -- to regroup flat results afterward
	  manifest_specs [(key, inst, mode, probe, pad, fs, window_files), ...]
	                                         -- carries the discovered cdf lists
	                                            for the manifest / qf-segment step
	A job's `stream` flag is the OR across every window that needs the file."""
	any_files = False
	per_spec = []             # (key, probe, pad, lpf_lim, inst, mode, fs, windows, window_files, check)

	for key, probe, pad, lpf_lim, windows in specs:
		inst, mode, fs = field_burst('B' if key[0] == 'B' else 'E')   # E never follows B's selection

		check = cdf_check(key, probe, pickle_root=pickle_root, corrupted_log=corrupted_log)
		window_files = []
		for st, ts, stream in windows:
			files = find_cdf_files(data_dir, inst, mode, st, ts, probe=probe, download=download,
			                       check=check)
			window_files.append((st, ts, stream, files))
			any_files = any_files or bool(files)

		per_spec.append((key, probe, pad, lpf_lim, inst, mode, fs, windows, window_files, check))

	if not any_files:
		return {}, {}, []

	fft_jobs = {}             # fft_pkl -> job tuple, dict so re-adding the same key is a no-op dedup
	fft_owner = {}            # fft_pkl -> (key, probe), to regroup compute_ffts' flat results afterward
	manifest_specs = []       # (key, inst, mode, probe, pad, fs, window_files)

	for key, probe, pad, lpf_lim, inst, mode, fs, windows, window_files, check in per_spec:
		# A later window's discovery can reject a file an earlier window already
		# listed (two windows sharing an anchor), so the lists handed to the
		# manifest step are cut back to what is still on disk and has passed.
		window_files = [(st, ts, stream, check(files)) for st, ts, stream, files in window_files]
		n_expected = int(fs * (pad * 2))
		Df = 1 / (pad * 2)

		# Verified discovery per window, as gen_fft does it. find_cdf_files with
		# download=False does not verify its anchor and can include a distant
		# file whose data never reaches the window (see _pick_start_anchor);
		# find_local_cdfs checks the anchor's good bounds and falls forward past
		# it, so such a file gets no FFT job.
		data_by_time = {}
		stream_by_time = {}   # file_time -> True if ANY window needing this file wants it streamed back
		for st, ts, stream, files in window_files:
			for ftime, path in find_local_cdfs(data_dir, inst, mode, st, ts, probe=probe, pickle_root=pickle_root,
			                                   check=check):
				data_by_time[ftime] = path
				stream_by_time[ftime] = stream_by_time.get(ftime, False) or stream
		data_files = sorted(data_by_time.items())
		if not data_files:
			continue

		# The neighbours at either end come from disk, not from this request, so
		# the FFTs do not depend on where the request starts or ends.
		for (file_time, file_path, prev_file_time, prev_path,
		     next_file_time, next_path) in pair_with_next_cdf(
				data_files, data_dir, inst, mode, probe, check=check):
			fft_path = _fft_pickle_path(pickle_root, inst, mode, pad, file_time, probe=probe, step=step)
			file_args = (file_path, next_path, file_time, next_file_time, fft_path,
			             prev_path, prev_file_time)
			fft_jobs.setdefault(fft_path, (file_args, key, inst, mode, fs, pad, n_expected, Df, step,
			                               stream_by_time[file_time]))
			fft_owner.setdefault(fft_path, (key, probe))

		manifest_specs.append((key, inst, mode, probe, pad, fs, window_files))

	return fft_jobs, fft_owner, manifest_specs


def stream_good_chunk_ffts(data_dir, pickle_root, key, probes, pad, start, end,
                           lpf_lim=1000, step=0.05, merge_tol=None,
                           download=False, max_workers=MAX_POOL_WORKERS,
                           trust_good_pickles=False, segments_sink=None, recorded_sink=None):
	"""Discover every CDF file covering [start, end] across `probes`, then
	stream back one group per quality-good data chunk: a contiguous good run
	by the CDF's own quality flag (SCM qf == 'GGG' for B, EDP quality >=
	EDP_MIN_QUALITY for E). Built for the per-chunk image mode (one PNG per
	chunk, probes as rows) -- see plot_good_chunks in short_interval.py.

	Yields (chunk_start, chunk_end, {probe: [fft_pickle_path, ...]}, n_files) per
	good chunk, in strictly ascending chunk_start order:
	  chunk_start -- the EARLIEST qf-good start among the probes observing this
	                 chunk. There is NO reference probe: chunk_start is the only
	                 anchor, and the plotter makes every probe row's x-axis
	                 relative to it, so a probe whose good data starts later
	                 simply begins further right.
	  chunk_end   -- the latest qf-good end among those probes.
	  {probe: paths} -- each probe with good data in this chunk maps to its
	                 FFT pickle paths, in file-time order. PATHS, not frames:
	                 the consumer folds them into its display grid one file at
	                 a time (see plot_good_chunks), which is what keeps memory
	                 flat in burst length. A probe with no good data here isn't
	                 a key (the plotter draws a 'No data' row).
	  n_files     -- how many distinct source files (counted per probe, so the
	                 same burst seen by 4 probes counts 4) fed this chunk. The
	                 driver records it in the run's interval manifest, which
	                 reports coverage as start/end/n_files.

	Identifying "the same burst" across probes whose files start at different
	times is done by TIME-SPAN OVERLAP, not by matching start stamps (see
	_cluster_good_segments) -- overlapping good-data spans are the same burst
	regardless of start jitter, and `merge_tol` (default one FFT window, 2*pad)
	bridges a small edge gap between two probes' good runs of the same burst.

	Uses the shared pipeline:
	  * find_cdf_files -> check_cdfs (one pass over every probe's files) ->
	    find_local_cdfs for discovery, all inside _plan_fft_jobs.
	  * _scm_good_segments_batch / _edp_good_segments_batch (the segment
	    finders prewarm's manifest step uses) for chunk boundaries. The CDF
	    filename's 14-digit stamp is the job's file_time (see
	    find_local_cdfs), so a segment joins its streamed FFT by file_time.
	  * stream_ffts for the compute/plot overlap.

	download=False by default: the driver (plot_biggest_spikes.py) runs its own
	download worker up front, so discovery here is a local scan.

	trust_good_pickles: where the good-run boundaries come from (the name
	dates from when they came off data pickles).
	  False (default) -- the CDFs' own quality variables, read on every run
	    via seg_batch.
	  True -- each CDF's good-run sidecar (_segments_via_sidecar): the same
	    quality test, computed once and remembered, and recomputed whenever
	    the CDF is newer than its sidecar. It saves a full Epoch + quality
	    read per file per probe, the main cost of a wide chunks request.
	    Boundaries come from each (field, probe, file)'s own contents, so B
	    and E are found independently and share an image only when their
	    good spans overlap in time (_cluster_good_segments).
	"""
	seg_batch = _scm_good_segments_batch if key[0] == 'B' else _edp_good_segments_batch
	if merge_tol is None:
		# One FFT window bridges two probes' edges of the same burst (see the
		# docstring). The sidecar holds every good run, so a dropout inside a
		# burst is a gap here too; the event threshold keeps it inside the
		# chunk, as a manifest keeps it inside the event.
		merge_tol = max(timedelta(seconds=2 * pad), segment_gap_tol(SAMPLE_RATE))

	# Discovery + CDF checks + per-file FFT jobs via _plan_fft_jobs, one
	# window per probe. stream=False: the workers write each FFT pickle and
	# return None instead of the DataFrame (see _compute_fft_job). A long
	# good burst can reach tens of millions of rows for one probe, too much to
	# send back and concatenate in this process, so the consumer reads the
	# pickles one at a time instead (see plot_good_chunks).
	specs = [(key, probe, pad, lpf_lim, [(start, end, False)]) for probe in probes]
	fft_jobs, fft_owner, manifest_specs = _plan_fft_jobs(
		data_dir, pickle_root, specs, step=step, max_workers=max_workers, download=download)
	if not fft_jobs:
		return

	# Index the verified jobs by (file_time, probe): a job tuple's file_args[2]
	# is the file_time, fft_owner gives the probe. A stale anchor find_cdf_files
	# surfaced never reached fft_jobs (find_local_cdfs dropped it), so this is
	# the file set the good segments are filtered against.
	job_by_file_probe = {}
	for fft_path, job in fft_jobs.items():
		job_by_file_probe[(job[0][2], fft_owner[fft_path][1])] = job

	# Good-chunk boundaries from the quality flag, joined to the jobs by
	# file_time (the CDF's filename stamp). window_files (the discovered CDF
	# lists) come from _plan_fft_jobs. With trust_good_pickles the batch, which
	# opens every CDF, is skipped.
	if trust_good_pickles:
		seg_by_cdf = {}
	else:
		seg_jobs = {
			(cdf_path, probe)
			for _key, _inst, _mode, probe, _pad, _fs, window_files in manifest_specs
			for _st, _ts, _stream, files in window_files
			for cdf_path in files
		}
		seg_by_cdf = seg_batch(seg_jobs) if seg_jobs else {}
	all_segs = []
	recorded_seen = set()
	for _key, _inst, _mode, probe, _pad, fs, window_files in manifest_specs:
		for _st, _ts, _stream, files in window_files:
			for cdf_path in files:
				file_time = _parse_cdf_time(cdf_path)
				if file_time is None or (file_time, probe) not in job_by_file_probe:
					continue
				if trust_good_pickles:
					# job[0] is file_args; file_args[0] is this file's CDF, as
					# verified by discovery (see _plan_fft_jobs). key is this
					# call's own field, so B and E runs never mix. fs comes from
					# the manifest spec the FFT jobs were built from, so the gap
					# threshold matches the rate this file is computed at.
					segments = _segments_via_sidecar(job_by_file_probe[(file_time, probe)][0][0], key, fs, probe,
					                                 pickle_root)
				else:
					segments = seg_by_cdf.get(cdf_path, [])
				for seg_start, seg_end in segments:
					all_segs.append((seg_start, seg_end, file_time, probe))
				# recorded_sink: the same files' recorded runs, whatever their
				# quality, for the chunk manifest's recorded table. Once per
				# file, from the CDF discovery verified.
				if recorded_sink is not None and (file_time, probe) not in recorded_seen:
					recorded_seen.add((file_time, probe))
					for rec_start, rec_end in _segments_via_sidecar(job_by_file_probe[(file_time, probe)][0][0], key,
					                                                fs, probe, pickle_root, recorded=True):
						recorded_sink.setdefault(probe, []).append((rec_start, rec_end, file_time))
	# A good run of fewer than MIN_GOOD_RUN_SAMPLES samples is no part of any
	# chunk, counted per probe, across file boundaries.
	try:
		from spectro.data_intervals import drop_short_runs
	except ImportError:
		from src.spectro.data_intervals import drop_short_runs
	all_segs = [seg for probe in sorted({segment[3] for segment in all_segs})
	            for seg in drop_short_runs(sorted((segment for segment in all_segs if segment[3] == probe),
	                                              key=lambda segment: segment[0]),
	                                       **good_run_rule(field_burst(key)[2]))]
	# Per-probe view for the caller's manifest. The clusters built below span
	# probes (a drawn chunk is one PNG with the probes stacked as rows), so their
	# bounds are the union across probes and cannot say when one probe started
	# and stopped. These per-probe segments can, and they are the numbers the
	# clustering consumes, so the manifest describes exactly the streamed data.
	if segments_sink is not None:
		for seg_start, seg_end, file_time, probe in all_segs:
			segments_sink.setdefault(probe, []).append((seg_start, seg_end, file_time))
	if not all_segs:
		return

	# --- Identify bursts (global overlap clustering) -----------------------
	clusters = _cluster_good_segments(all_segs, merge_tol)

	# Stream only the files the clusters draw from, in file_time order so bursts
	# close promptly.
	needed = sorted({file_probe for _x0, _x1, needs in clusters for file_probe in needs})
	jobs = [job_by_file_probe[file_probe] for file_probe in needed]
	job_meta = needed

	# Reverse index (file_time, probe) -> clusters still waiting on it, plus a
	# per-cluster remaining-need counter, so a cluster emits the instant its
	# last file's FFT arrives (a file feeding two clusters decrements both).
	waiting = {}
	remaining = [len(needs) for _x0, _x1, needs in clusters]
	for cluster_index, (_x0, _x1, needs) in enumerate(clusters):
		for file_probe in needs:
			waiting.setdefault(file_probe, set()).add(cluster_index)

	# (file_time, probe) -> the FFT pickle that file's rows live in. file_args[4]
	# is that path (see _plan_fft_jobs); by the time a cluster completes below,
	# every one of its files has been written by a worker.
	fft_path_by_file_probe = {file_probe: job[0][4] for file_probe, job in job_by_file_probe.items()}

	# --- Stream compute; emit each burst as it completes -------------------
	# Nothing is retained here: the loop tracks only completion counts, so the
	# parent's memory is independent of how long a burst runs.
	for (file_time, probe), _result in zip(job_meta, stream_ffts(jobs, max_workers=max_workers)):
		# sorted: one file can complete two clusters at once, and iterating the
		# waiting set directly would emit them in arbitrary order. Emission must
		# be strictly ascending: the per-day CSV writer downstream takes a
		# calendar day as finished once a later day appears.
		for cluster_index in sorted(waiting.get((file_time, probe), ())):
			remaining[cluster_index] -= 1
			if remaining[cluster_index] > 0:
				continue
			cluster_start, cluster_end, needs = clusters[cluster_index]
			probe_paths = {}
			# sorted so each probe's paths come out in file-time order, which
			# is the order the consumer folds them into its grid.
			for file_probe in sorted(needs):
				probe_paths.setdefault(file_probe[1], []).append(fft_path_by_file_probe[file_probe])
			yield cluster_start, cluster_end, probe_paths, len(needs)


def prewarm(data_dir, pickle_root, specs, corrupted_log=None, manifest_dir=None,
           write_manifest=True, resolve_bounds=True, step=0.05, max_workers=MAX_POOL_WORKERS,
           manifest_batch_dir=None, trust_good_pickles=False, manifest_duration_copy=False,
           event_gap_s=None):
	"""Compute the FFT pickles for several (key, probe) combinations, each over
	several possibly overlapping [st, ts] windows, on one shared FFT job pool
	(compute_ffts), so each file is computed exactly once however many windows
	or (field, probe) combinations need it.

	Deduplicating at the file-job level is also what keeps concurrent workers
	safe: request windows can overlap, and two workers computing the same file
	at once would race on _compute_and_save_fft's unlocked check-then-write.
	Each file is one job, submitted once, into one pool.

	specs: iterable of (key, probe, pad, lpf_lim, windows), windows itself an
	       iterable of (st, ts, stream) triples. stream=True means the
	       window's files' DataFrames come back in the returned dict;
	       stream=False means the FFT pickles are written but the rows stay
	       in the worker. A file needed by both a stream=True and a
	       stream=False window of the same spec is streamed.

	Returns {(key, probe): dataframe}: one concatenated, time-sorted
	DataFrame per (key, probe), covering every streamed window in that spec,
	deduplicated by fft_pkl (a file shared by two windows contributes its rows
	once). A (key, probe) whose windows were all stream=False maps to an empty
	DataFrame. These are the computed rows themselves, already sent back from
	the workers, so a caller plotting a window nested inside one of these
	(e.g. a spike found in plot_biggest_spikes.py) can time-filter this
	DataFrame instead of reading files.

	trust_good_pickles: as in stream_good_chunk_ffts -- read the manifest's
	good spans from each CDF's good-run sidecar (_segments_via_sidecar) rather
	than from every CDF's quality variable. Matters only when write_manifest is
	on (the manifest step is the only quality reader here; the FFT input is
	quality-filtered by _cdf_to_df).

	manifest_dir: root of the cross-run manifest cache (data_paths.
	INTERVAL_MANIFEST). Entries are nested by probe/inst/mode and their
	filenames carry _v<MANIFEST_VERSION>, so a stale one is detectable. A
	rerun whose cached entry is newer than every source CDF recomputes nothing.

	manifest_batch_dir: this run's <batch>/intervals. Each cached manifest is
	copied here as <st>-<ts>/<field>_mms<probe>.txt -- one folder per request,
	at most 4 probes x 2 fields = 8 files inside it, and no version in the name
	(the batch folder's run stamp already identifies it). None -> cache only.

	event_gap_s: gap threshold (seconds) below which two intervals are the same
	physical event and merge into one manifest row. None uses the event
	threshold, SEGMENT_GAP_SECONDS (segment_gap_tol).

	manifest_duration_copy: also write the duration-only view
	(<field>_mms<probe>.duration.txt) beside each batch copy. Off by default:
	write_burst_manifest's format already carries start, end and duration.
	"""
	# Discovery + CDF checks + per-file FFT job construction, shared with
	# stream_good_chunk_ffts via _plan_fft_jobs (which submits the same job
	# tuples to stream_ffts instead of compute_ffts).
	fft_jobs, fft_owner, manifest_specs = _plan_fft_jobs(
		data_dir, pickle_root, specs, step=step, max_workers=max_workers,
		corrupted_log=corrupted_log, download=False)

	empty_fft = pd.DataFrame(columns=['time', 'frequency', 'power'])

	combined = {}   # (key, probe) -> concatenated, time-sorted DataFrame
	if fft_jobs:
		results = compute_ffts(list(fft_jobs.values()), max_workers=max_workers)
		rows_by_owner = {}   # (key, probe) -> [(file_time, df), ...]
		for fft_path, (file_time, df) in zip(fft_jobs.keys(), results):
			rows_by_owner.setdefault(fft_owner[fft_path], []).append((file_time, df))
		for owner, rows in rows_by_owner.items():
			rows.sort(key=lambda r: r[0])
			frames = [df for _, df in rows if df is not None and not df.empty]
			combined[owner] = pd.concat(frames, ignore_index=True) if frames else empty_fft

	if write_manifest:
		try:
			from spectro.data_intervals import (
				write_request_manifest, write_burst_manifest_readable, read_burst_manifest,
			)
		except ImportError:
			from src.spectro.data_intervals import (
				write_request_manifest, write_burst_manifest_readable, read_burst_manifest,
			)

		# Cached across the whole prewarm call, not per window: a file in the
		# overlap of two windows would otherwise be opened once per window. A
		# path belongs to one probe/inst/mode (its directory says so), so the
		# path alone is a safe key.
		bounds_cache       = {}   # F (FGM) only:  path -> (start, end)
		segments_cache     = {}   # B/SCM only:    path -> [(start, end), ...]
		edp_segments_cache = {}   # E/EDP only:    path -> [(start, end), ...]

		def _cached_bounds(cdf_path, _key, _probe):
			if cdf_path not in bounds_cache:
				try:
					bounds_cache[cdf_path] = cdf_time_bounds(cdf_path, key=_key, probe=_probe)
				except Exception:
					bounds_cache[cdf_path] = (None, None)
			return bounds_cache[cdf_path]

		# trust_good_pickles: map a CDF path to the verified CDF discovery kept
		# for it, so the segment finders below read its good spans from its
		# sidecar (_segments_via_sidecar) instead of the CDF quality pools.
		# _plan_fft_jobs carries that path for every file that survived
		# discovery; a stale anchor that did not gets no segments.
		#
		# Keyed by (file_time, probe, field): SCM and EDP files of the same burst
		# share the same 14-digit filename stamp, so without the field letter a
		# call carrying both B and E specs would map both instruments to one entry.
		verified_cdfs = {}
		if trust_good_pickles:
			verified_cdfs = {
				(job[0][2], fft_owner[fft_path][1], fft_owner[fft_path][0][0]): job[0][0]
				for fft_path, job in fft_jobs.items()
			}

		def _pickle_segments(cdf_path, _probe, _fs, _field):
			# Good runs from the sidecar of the verified CDF for this path, or [] if discovery dropped it.
			file_time = _parse_cdf_time(cdf_path)
			verified_path = verified_cdfs.get((file_time, _probe, _field)) if file_time is not None else None
			return (_segments_via_sidecar(verified_path, _field, _fs, _probe, pickle_root)
			        if verified_path is not None else [])

		def _cached_segments(cdf_path, _probe, _fs):
			if cdf_path not in segments_cache:
				try:
					segments_cache[cdf_path] = (
						_pickle_segments(cdf_path, _probe, _fs, 'B') if trust_good_pickles
						else _scm_good_segments(cdf_path, _probe)
					)
				except Exception:
					segments_cache[cdf_path] = []
			return segments_cache[cdf_path]

		def _cached_edp_segments(cdf_path, _probe, _fs):
			if cdf_path not in edp_segments_cache:
				try:
					edp_segments_cache[cdf_path] = (
						_pickle_segments(cdf_path, _probe, _fs, 'E') if trust_good_pickles
						else _edp_good_segments(cdf_path, _probe)
					)
				except Exception:
					edp_segments_cache[cdf_path] = []
			return edp_segments_cache[cdf_path]

		recorded_cache = {}

		def _cached_recorded(cdf_path, _probe, _fs, _field):
			"""Every recorded run of cdf_path, whatever its quality, for the manifest's
			recorded table -- read from the same CDF the used table's runs come
			from, through its own sidecar."""
			if (cdf_path, _field) not in recorded_cache:
				if trust_good_pickles:
					file_time = _parse_cdf_time(cdf_path)
					verified_path = verified_cdfs.get((file_time, _probe, _field)) if file_time is not None else None
				else:
					verified_path = cdf_path
				try:
					recorded_cache[(cdf_path, _field)] = (
						_segments_via_sidecar(verified_path, _field, _fs, _probe, pickle_root, recorded=True)
						if verified_path is not None else [])
				except Exception:
					recorded_cache[(cdf_path, _field)] = []
			return recorded_cache[(cdf_path, _field)]

		# Fetch every B and E file's segments in one parallel pass per field
		# rather than one CDF open at a time in the per-window loop below; the
		# _cached_* functions above still fill in anything a pass missed. Both
		# passes open every CDF, so trust_good_pickles skips them and the
		# _cached_* functions read each file's sidecar lazily instead.
		if not trust_good_pickles:
			segment_jobs = {
				(cdf_path, probe)
				for key, inst, mode, probe, pad, fs, window_files in manifest_specs
				if key[0] == 'B'
				for st, ts, stream, files in window_files
				for cdf_path in files
			}
			if segment_jobs:
				segments_cache.update(_scm_good_segments_batch(segment_jobs))

			edp_segment_jobs = {
				(cdf_path, probe)
				for key, inst, mode, probe, pad, fs, window_files in manifest_specs
				if key[0] == 'E'
				for st, ts, stream, files in window_files
				for cdf_path in files
			}
			if edp_segment_jobs:
				edp_segments_cache.update(_edp_good_segments_batch(edp_segment_jobs))

		for key, inst, mode, probe, pad, fs, window_files in manifest_specs:
			if not resolve_bounds:
				bounds_resolver, seg_resolver = None, None
			elif key[0] == 'B':
				# Only the quality-good runs (_scm_good_segments): the FFT input
				# drops the bad samples too (_cdf_to_df), so the manifest shows a
				# gap wherever data existed but was not used, not only between files.
				bounds_resolver, seg_resolver = None, (lambda p, _probe=probe, _fs=fs: _cached_segments(p, _probe, _fs))
			elif key[0] == 'E':
				# Likewise for EDP (_edp_good_segments, quality >= EDP_MIN_QUALITY,
				# the same test _cdf_to_df applies), so a gap here is a span no E
				# FFT window was computed over.
				bounds_resolver, seg_resolver = None, (lambda p, _probe=probe, _fs=fs: _cached_edp_segments(p, _probe, _fs))
			else:
				# F (FGM): plain whole-file bounds. prewarm's callers do not ask for it.
				bounds_resolver, seg_resolver = (lambda p, _key=key, _probe=probe: _cached_bounds(p, _key, _probe)), None
			# The recorded table: every recorded run, whatever its quality, from the
			# same CDFs. Whole-file bounds rows already are that.
			rec_resolver = ((lambda p, _probe=probe, _fs=fs, _field=key[0]: _cached_recorded(p, _probe, _fs, _field))
			                if seg_resolver is not None else None)
			# Two destinations, and only one of them carries a version.
			#
			# 1. The cache, under manifest_dir:
			#      .manifest/mms/<probe>/<inst>/<mode>/intervals/
			#         <key>_<st>_<ts>_pad<pad>_v<MANIFEST_VERSION>.txt
			#    The path is stable for a given request, so a rerun that finds it
			#    newer than every source CDF skips the work (see
			#    write_request_manifest). The version in the name is the
			#    staleness mechanism: a format or logic change bumps it, which
			#    changes the filename, so an entry of another version is never
			#    read.
			#
			# 2. The batch copy, under manifest_batch_dir:
			#      <batch>/intervals/<st>-<ts>/<field>_mms<probe>.txt
			#    One folder per request, one file per (probe, field) inside it --
			#    4 x 2 = 8 at most, since the probes are the only thing whose
			#    data start/stop times differ within a request. No version in the
			#    name: the run stamp in the batch folder already says which run
			#    produced it.
			for st, ts, _stream, files in window_files:
				# Rows are physical events: gaps narrower than the threshold are
				# dropouts inside one burst, wider ones are real boundaries.
				manifest_path = write_request_manifest(
					manifest_dir or pickle_root, files, key, inst, mode, probe, pad, st, ts,
					fallback_end=ts, bounds_resolver=bounds_resolver, segments_resolver=seg_resolver,
					tol=(timedelta(seconds=event_gap_s) if event_gap_s is not None
					     else segment_gap_tol(fs)),
					corrupted=cdf_validation.corrupted_names(key, pickle_root=pickle_root),
					recorded_resolver=rec_resolver, **good_run_rule(fs),
				)
				if manifest_batch_dir:
					req_dir = os.path.join(manifest_batch_dir,
					                       f'{st:%Y%m%dT%H%M%S}-{ts:%Y%m%dT%H%M%S}')
					os.makedirs(req_dir, exist_ok=True)
					shutil.copy2(manifest_path, os.path.join(req_dir, f'{key[0]}_mms{probe}.txt'))
					# Duration-only view (start + duration, no end column), for
					# readers of that shape. Derived from the cached manifest so it
					# matches it exactly.
					if manifest_duration_copy:
						write_burst_manifest_readable(
							os.path.join(req_dir, f'{key[0]}_mms{probe}.duration.txt'),
							read_burst_manifest(manifest_path),
						)

	return combined


def collect_fft_data(data_dir, pickle_root, key, pad, st, ts, lpf_lim=1000, corrupted_log=None, step=0.05, probe: int = 1, manifest_dir=None, write_manifest=True, resolve_bounds=True, download=True):
	"""Single-process counterpart of gen_fft for short intervals: discovery,
	manifest and FFTs for ShortIntervalPlotter (short_interval.py), which only
	draws the result.

	No process pool: for a handful of files the pool costs more than it saves,
	and in one process get_or_compute_fft hands back each computed DataFrame
	directly.

	Returns one concatenated DataFrame (columns time/frequency/power) over
	[st, ts] and up to lpf_lim. Empty (0-row, same columns) if no data.
	"""
	inst, mode, fs = field_burst('B' if key[0] == 'B' else 'E')   # E never follows B's selection

	n_expected = int(fs * (pad * 2))
	Df         = 1 / (pad * 2)

	empty = pd.DataFrame(columns=['time', 'frequency', 'power'])

	# Validation comes first and travels with discovery, so every file below --
	# the manifest's, the FFT's and their seam neighbours -- has already passed
	# (see cdf_check).
	check = cdf_check(key, probe, pickle_root=pickle_root, corrupted_log=corrupted_log)
	cdf_files = find_cdf_files(data_dir, inst, mode, st, ts, probe=probe, download=download,
	                           check=check)
	if not cdf_files:
		return empty

	if write_manifest:
		try:
			from spectro.data_intervals import write_request_manifest
		except ImportError:
			from src.spectro.data_intervals import write_request_manifest

		rec_resolver = None
		if not resolve_bounds:
			bounds_resolver, seg_resolver = None, None
		elif key[0] in ('B', 'E'):
			# Every good run from each CDF's sidecar (all its good data), which
			# write_request_manifest clips to [st, ts] and groups into events at
			# the event threshold below. Same rows prewarm writes. The recorded
			# table gets every recorded run the same way.
			bounds_resolver, seg_resolver = None, (lambda p: _segments_via_sidecar(p, key, fs, probe, pickle_root))
			rec_resolver = lambda p: _segments_via_sidecar(p, key, fs, probe, pickle_root, recorded=True)
		else:
			bounds_resolver, seg_resolver = (lambda p: cdf_time_bounds(p, key=key, probe=probe)), None
		write_request_manifest(
			manifest_dir or pickle_root, cdf_files, key, inst, mode, probe, pad, st, ts,
			fallback_end=ts, bounds_resolver=bounds_resolver, segments_resolver=seg_resolver,
			tol=segment_gap_tol(fs),
			# Names given up on after GIVE_UP_AFTER failed refetches: their data is
			# absent from the rows, and nothing else on disk still records that.
			corrupted=cdf_validation.corrupted_names(key, pickle_root=pickle_root),
			recorded_resolver=rec_resolver, **good_run_rule(fs),
		)

	data_files = find_local_cdfs(data_dir, inst, mode, st, ts, probe=probe, pickle_root=pickle_root,
	                             check=check)
	if not data_files:
		return empty

	frames = []
	# Neighbours from disk at both ends -- see pair_with_next_cdf.
	for (file_time, curr_path, prev_file_time, prev_path,
	     next_file_time, next_path) in pair_with_next_cdf(
			data_files, data_dir, inst, mode, probe, check=check):
		fft_path = _fft_pickle_path(pickle_root, inst, mode, pad, file_time, probe=probe, step=step)
		fdf = get_or_compute_fft(
			(curr_path, next_path, file_time, next_file_time, fft_path,
			 prev_path, prev_file_time),
			key=key, inst=inst, mode=mode, fs=fs, pad=pad,
			n_expected=n_expected, Df=Df, step=step,
		)
		# The pickle spans DC to Nyquist; the frequency ceiling is applied here.
		fdf = fdf[
			(fdf['time'] >= np.datetime64(st, 'ns')) &
			(fdf['time'] <= np.datetime64(ts, 'ns')) &
			(fdf['frequency'] <= lpf_lim)
		]
		if not fdf.empty:
			frames.append(fdf)

	if not frames:
		return empty
	return pd.concat(frames, ignore_index=True)


def gen_fft(data_dir, pickle_root, key, pad, st, ts, lpf_lim=1000, corrupted_log=None, step=0.05, probe: int = 1, manifest_dir=None, write_manifest=True, resolve_bounds=True, download=True):
	"""
	Compute a sliding-window PSD spectrogram over [st, ts].

	Parameters
	----------
	data_dir    : str      Root data directory, e.g. './pydata'
	pickle_root : str      Root cache directory, e.g. './.serialized'
	key         : str      Field prefix: 'B' for magnetic (SCM/SCB), 'E' for electric (EDP/DCE)
	pad         : float    Half-window in seconds; full window = 2*pad s, Df = 1/(2*pad) Hz
	st          : datetime Start time (inclusive)
	ts          : datetime End time (inclusive)
	lpf_lim     : float    Upper frequency cutoff (Hz)
	download    : bool     Forwarded to find_cdf_files. Set False when a caller
	                       has its own dedicated download pipeline and needs a
	                       hard guarantee that gen_fft will never itself trigger
	                       a download (see plot_biggest_spikes.py).

	Returns
	-------
	Generator of pd.DataFrames, one per raw data file, in time order, with columns:
	    time      (datetime64[ns])  absolute timestamp (window centre)
	    frequency (int16)           Hz, snapped to nearest Df multiple
	    power     (float32)         nT²/Hz (or mV²/m²/Hz for E-field)

	Caching
	-------
	Raw data: not cached -- each CDF is read directly (read_burst_data). Only a
	    file's quality-good run boundaries are kept (_segments_via_sidecar).
	    Path: {pickle_root}/mms/{probe}/{inst}/{mode}/segments/gap{N}ns/{YYYY}/{MM}/{DD}/{HHMMSS}.npy

	FFT results: one pickle per raw data file in this process's FFT scratch
	    (_fft_pickle_path), deleted when the request ends.
	    Filtered to [st, ts] and lpf_lim on load.
	"""
	inst, mode, fs = field_burst('B' if key[0] == 'B' else 'E')   # E never follows B's selection

	n_expected = int(fs * (pad * 2))
	Df         = 1 / (pad * 2)

	# Validation first, carried by discovery -- see collect_fft_data. So the
	# manifest below never reports a span from a file check_cdfs then deletes.
	check = cdf_check(key, probe, pickle_root=pickle_root, corrupted_log=corrupted_log)
	cdf_files = find_cdf_files(data_dir, inst, mode, st, ts, probe=probe, download=download,
	                           check=check)
	if not cdf_files:
		raise FileNotFoundError(
			f'No CDF files found under {data_dir}/mms{probe}/{inst}/brst/l2/{mode} '
			f'for the range {st} to {ts}.'
		)

	# Request-scoped burst manifest: the physical events this request draws on,
	# written before any FFT work. With resolve_bounds (default), B and E rows
	# are every good run from each CDF's sidecar, clipped to [st, ts] and grouped
	# at the event threshold -- the same rows collect_fft_data and prewarm write.
	# F has no quality flag, so it keeps each file's first/last record.
	if write_manifest:
		try:
			from spectro.data_intervals import write_request_manifest
		except ImportError:
			from src.spectro.data_intervals import write_request_manifest
		def _safe_bounds(p):
			try:
				return cdf_time_bounds(p, key=key, probe=probe)
			except Exception:
				return None, None   # corrupt/unreadable: fall back to filename bounds
		bounds_resolver = _safe_bounds if resolve_bounds else None
		seg_resolver = ((lambda p: _segments_via_sidecar(p, key, fs, probe, pickle_root))
		                if resolve_bounds and key[0] in ('B', 'E') else None)
		# The recorded table: every recorded run, whatever its quality. F has no
		# quality flag, so its rows already are that.
		rec_resolver = ((lambda p: _segments_via_sidecar(p, key, fs, probe, pickle_root, recorded=True))
		                if seg_resolver is not None else None)
		write_request_manifest(
			manifest_dir or pickle_root, cdf_files, key, inst, mode, probe, pad, st, ts,
			fallback_end=ts, bounds_resolver=bounds_resolver, segments_resolver=seg_resolver,
			tol=segment_gap_tol(fs),
			# Names given up on after GIVE_UP_AFTER failed refetches: their data is
			# absent from the rows, and nothing else on disk still records that.
			corrupted=cdf_validation.corrupted_names(key, pickle_root=pickle_root),
			recorded_resolver=rec_resolver, **good_run_rule(fs),
		)

	data_files = find_local_cdfs(data_dir, inst, mode, st, ts, probe=probe, pickle_root=pickle_root,
	                             check=check)
	if not data_files:
		return

	# Neighbours from disk at both ends -- see pair_with_next_cdf.
	file_args = [
		(file_path, next_path, file_time, next_file_time,
		 _fft_pickle_path(pickle_root, inst, mode, pad, file_time, probe=probe, step=step),
		 prev_path, prev_file_time)
		for file_time, file_path, prev_file_time, prev_path, next_file_time, next_path
		in pair_with_next_cdf(data_files, data_dir, inst, mode, probe, check=check)
	]

	worker = partial(_compute_and_save_fft, key=key, inst=inst, mode=mode, fs=fs,
	                 pad=pad, n_expected=n_expected, Df=Df, step=step)

	with ProcessPoolExecutor(max_workers=MAX_POOL_WORKERS) as pool:
		for fft_path in pool.map(worker, file_args):
			if not fft_path:
				continue

			file_fdf = pd.read_pickle(fft_path)
			# The pickle spans DC to Nyquist; the frequency ceiling is applied on read.
			file_fdf = file_fdf[
				(file_fdf['time'] >= np.datetime64(st, 'ns')) &
				(file_fdf['time'] <= np.datetime64(ts, 'ns')) &
				(file_fdf['frequency'] <= lpf_lim)
			]

			if file_fdf.empty:
				continue

			# Sorted here rather than relying on pool.map's input order, so
			# callers concatenating the yields always get time order.
			file_fdf = file_fdf.sort_values('time')

			yield file_fdf


# Sample file paths for interactive use.
paper = 'mms_data/mms1/scm/brst/l2/schb/2019/08/16/mms1_scm_brst_l2_schb_20190816093103_v2.2.0.cdf'
pkl_path_p = '.serialized/mms/1/scm/schb/20190816093145.pkl'

paperb = 'pydata/mms1/scm/brst/l2/scb/2019/08/16/mms1_scm_brst_l2_scb_20190816093103_v2.2.1.cdf'
pkl_path_b = '../.serialized/mms/1/scm/scb/20190816093145.pkl'

pkl_path_pr = '.serialized/mms/1/scm/fft/scb/20190816093145.pkl'
if __name__ == "__main__":
	# A standalone script: computes the FFTs over the hard-coded range below
	# (plot = False) or draws a log-binned spectrogram of them (plot = True).
	#
	# Imported here, not at module scope: this block is the only matplotlib
	# user in the file and runs only when ffttest is the entry point. Spawned
	# workers import ffttest as a normal module, so none of this runs in them
	# (see the import note at the top of the file).
	import matplotlib as mpl
	import matplotlib.pyplot as plt
	from matplotlib.ticker import FuncFormatter, FixedLocator
	from math import log

#	rcParams['path.simplify'] = True
#	rcParams['path.simplify_threshold'] = 0.2
	#rcParams['savefig.format'] = 'svg'
	mpl.use('Qt5Agg')

	lpf_lim = 1000
	hpf_lim = 10
	num_bins = 40
	bin_factor = (lpf_lim) ** (1 / num_bins)

	sig_key = 'Bz'
	inst = 'scm' if sig_key[0] == 'B' else 'edp'
	units = r'\frac{\text{nT}^2}{\text{Hz}}' if sig_key[0] == 'B' else r'\frac{\text{mV}^2}{\text{m}^2 \cdot \text{Hz}}'

	if sig_key[0] == 'B':
		cdf_path = f'pydata/mms1/{inst}/brst/l2/scb/2019/08/16/mms1_{inst}_brst_l2_scb_20190816093103_v2.2.1.cdf'
		vmi = 1e-6
		vma = 1e-2
	else:
		cdf_path = f'pydata/mms1/{inst}/brst/l2/dce/2019/08/16/mms1_{inst}_brst_l2_dce_20190816093103_v3.0.1.cdf'
		vmi = 1e-4
		vma = 10

	from data_paths import DATA_DIR as data_dir, PICKLE_ROOT as pickle_root  # per-platform E:/ vs /mnt/e
	save = True
	plot = False

	# all scm caches for graphing all files
	# sfc = glob.glob('mms_data/mms1/scm/brst/l2/schb/2020/09/02/*')
	# pkl_paths = glob.glob('.serialized/scm/schb/*')

	datefmt = '%m/%d/%Y-%H:%M:%S'
	start = datetime.strptime('08/01/2019-00:00:00', datefmt)
	#start = datetime.strptime('08/16/2019-09:31:58.45', datefmt)
	end = datetime.strptime('02/01/2020-00:00:00', datefmt)

	if plot:
		# One axis, kept in a list so the loop below can index it per window size.
		fig, axes = plt.subplots(
			1, 1, figsize=(8, 4), sharex=True, constrained_layout=True
		)
		axes = list([axes,])

	bins = list()

	def make_log_bins(freqs, period):
		"""Log-spaced channel edges (Hz, ascending) picked from the sorted
		frequencies: from the top, each next edge sits at index / bin_factor."""
		idx = len(freqs) - 1
		min_freq = 1 / period

		edges = list()
		while freqs[idx] >= min_freq and idx > 0:
			edges.append(int(freqs[idx]))
			idx = int(idx // bin_factor)

		edges.append(int(freqs[0]))

		edges.reverse()

		return edges

	def channelize(x):
		"""Index of the log channel (bins) frequency x falls in: (bins[i-1], bins[i]] is channel i."""
		global bins

		if x == bins[0]:
			return 0
		else:
			for i in range(1, len(bins)):
				if bins[i - 1] < x <= bins[i]:
					return i

		if x == bins[-1]:
			return len(bins)

		print(f'wtf: {x}')
		return None


#		 def display_logbin_legend(ax: plt.Axes):
#	        lg_lbls = [f'Channel {i}: [{bins[i - 1]} - {bins[i]}) Hz' for i in range(channelize(10), len(bins) - 1)]
#	        lg_lbls.append(f'Channel {len(bins) - 1}: [{bins[len(bins) - 2]} - {lpf_lim}] Hz')
#	        proxies = [Patch(color='none') for _ in range(len(lg_lbls))]
#	        ax.legend(proxies, lg_lbls, handlelength=0, handletextpad=0)


	vfunc = np.vectorize(channelize)

	#clear_fft(date=start) # deletes all pkl files for start date, must be adjusted for other

	name = './out/sheet.xlsx'
	if os.path.exists(name):
		os.remove(name)

# 	writer = pd.ExcelWriter(name, engine='xlsxwriter', mode='w')

# # 	book = writer.book

# 	sci_notate = book.add_format()
#	sci_notate.set_num_format(11)

#	print('open excel')

	f = lambda x: int(x)
	vf = np.vectorize(f)
	logbf = lambda x: log(x, bin_factor)
	vlogbf = np.vectorize(logbf)

	if plot:
		display_dt = 0.10  # seconds per display bin: smaller for more detail, larger for speed

		fig.suptitle(
			fr'$|{sig_key[0]}|$ Frequency vs. Time vs. $|{sig_key[0]}|$ Power ${units}$ starting from {start.hour:02d}:{start.minute:02d}:{start.second:02d}')

		methods = False  # single-instant plot only: True = log-scale spectrum axes, False = linear axes

	for j, i in enumerate([0.1]): #, 0.25, 0.5]):
		print(i*2)

		if not plot:
			a = datetime.now()
			print(f"Started generating FFTs at @ {a.strftime('%H:%M:%S.%f')[:-3]}")

			for _ in gen_fft(data_dir, pickle_root, sig_key, i, start, end, lpf_lim):
				pass
			b = datetime.now()
			print(f"Ended generating FFTs at @ {b.strftime('%H:%M:%S.%f')[:-3]}")
			print(f"Duration {str(b - a)}")
		else:
			ax = axes[j]

			if start == end:
				def make_fft(start, end, method, i, key):
					# method parameter retained for signature compatibility; gen_fft is always used
					fdf = pd.concat(list(gen_fft(data_dir, pickle_root, key, i, start, end, lpf_lim)), ignore_index=True)

					fdf.loc[fdf['frequency'] == 0, 'frequency'] = 1

					print('load')

			#		fq = fdf['frequency'].unique()
					global bins
					bins = make_log_bins(fdf['frequency'].unique(), i * 2)
					print('bins')
					fdf['channel'] = vfunc(fdf['frequency'])
					print('channelize')

					# Convert absolute datetime64[ns] to float seconds since start
					st_ns = np.datetime64(start, 'ns').astype(np.int64)
					fdf['time'] = (fdf['time'].astype(np.int64) - st_ns) / 1e9 + 1e-12
					fdf['frequency'] = fdf['frequency'].astype(float)
					fdf['power'] = fdf['power'].astype(float)

					return fdf

				fdf = make_fft(start, end, gen_fft, i, sig_key)

				if methods:
					ax.plot(fdf['frequency'], fdf['power'], color='red', label='Numpy method')

					ax.xaxis.set_major_locator(FixedLocator([10, 100, 300, 1000]))
					ax.set_xticklabels([r'$10^1$', r'$10^2$', r'$3 \cdot 10^2$', r'$10^3$'])
					ax.set_xlim(left=1, right=300)
					ax.set_yscale('log')
				else:
					ax.plot(fdf['frequency'], fdf['power'], color='red', label='Numpy method')
					ax.tick_params(labelbottom=True)
					ax.ticklabel_format(axis='both', style='sci', scilimits=(-3, -3))
					ax.set_ylim(top=1.2 * 1e-3 + 1e-4)

				ax.grid(linewidth=0.25)
			else:
				st_ns      = np.datetime64(start, 'ns').astype(np.int64)
				norm       = mpl.colors.LogNorm(vmin=vmi, vmax=vma)
				ax.set_facecolor(plt.cm.jet(norm(vmi)))
				cbar_added = False
				n_chan     = None

				for day_fdf in gen_fft(data_dir, pickle_root, sig_key, i, start, end, lpf_lim):
					day_fdf.loc[day_fdf['frequency'] == 0, 'frequency'] = 1

					if n_chan is None:
						bins   = make_log_bins(day_fdf['frequency'].unique(), i * 2)
						n_chan = len(bins) + 1
						ye     = np.arange(n_chan + 1)
						print('load')

					channel_map = {f: channelize(f) for f in day_fdf['frequency'].unique()}
					day_fdf['channel'] = day_fdf['frequency'].map(channel_map)
					t_vals = (day_fdf['time'].values.astype(np.int64) - st_ns) / 1e9 + 1e-12

					t_min = t_vals.min()
					t_max = t_vals.max()
					chunk_time_bins = np.arange(t_min, t_max + display_dt, display_dt)
					if len(chunk_time_bins) < 2:
						continue

					n_time_chunk = len(chunk_time_bins) - 1
					ix    = np.digitize(t_vals, chunk_time_bins) - 1
					iy    = day_fdf['channel'].values.astype(int)
					valid = (ix >= 0) & (ix < n_time_chunk) & (iy >= 0) & (iy < n_chan)
					flat  = ix[valid] * n_chan + iy[valid]

					sum_chunk   = np.bincount(flat, weights=day_fdf['power'].values[valid], minlength=n_time_chunk * n_chan).reshape(n_time_chunk, n_chan)
					count_chunk = np.bincount(flat, minlength=n_time_chunk * n_chan).reshape(n_time_chunk, n_chan)

					mean_chunk = np.full((n_time_chunk, n_chan), vmi)
					mask = count_chunk > 0
					mean_chunk[mask] = sum_chunk[mask] / count_chunk[mask]

					mappable = ax.pcolormesh(chunk_time_bins, ye, mean_chunk.T, norm=norm, cmap='jet')

					if not cbar_added:
						cbar = plt.colorbar(mappable=mappable, ax=ax)
						cbar.formatter = FuncFormatter(lambda x, pos: f'{int(np.log10(x))}')
						cbar_added = True

					print('plot chunk')

				if n_chan is not None:
					ax.set_xlabel('Time (s)')
					ax.set_ylabel('Frequency (Hz)')

					ax.set_ylim(bottom=channelize(10), top=n_chan - 1)
					ax.yaxis.set_major_locator(FixedLocator(vfunc([10, 100, 1000])))
					ax.set_yticklabels(['10','100','1000'])

			ax.set_title(rf'FFT taken with {i * 2} sec window / $\Delta f = {int((i * 2) ** -1)}$')
			print('stylize\n')

	if plot:
		if start == end:
			if methods:
				plt.legend(loc='upper right')
			else:
				plt.xlabel('Scipy method Power')
				plt.ylabel('Numpy method Power')

		pngpth = './out/fft/'
		os.makedirs(os.path.dirname(pngpth), exist_ok=True)
		if save:
			if sig_key[0] == 'B':
				plt.savefig(pngpth + 'bfield.pdf', format='pdf')
			else:
				plt.savefig(pngpth + 'efield.pdf', format='pdf')
		else:
			plt.show()
			print('\nshow')


# \twriter.close()
