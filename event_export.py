"""
Backend for the event-export UI (event_ui.py): list the quality-good events a
request range holds, and export the ones the user picks -- one folder per
event, holding that event's FFT CSV and spectrogram.

No Qt in here: plain functions over plain data, so every step can be driven
(and tested) without a window.

Output tree for one request:
  <root>/<request folder>/
      B_bins_README.md, E_bins_README.md    one per requested field
      MMS<probe>/<field>/<event folder>/
          ffts.csv                           binned power, this event only
          graph.png                          spectrogram, this event only
Names: see top_folder_name / event_folder_name. Either file can be left out
(ExportSettings.csv / .graph); both are written by default.

Composed from pieces the pipeline already has, not re-derived:
  * Events are the rows plot_biggest_spikes' interval manifests hold --
    quality-good segments (ffttest._segments_via_sidecar, or the CDF quality
    readers when TRUST_GOOD_PICKLES is off) merged by data_intervals.
    merge_bursts at EVENT_GAP_S. One difference: the merge runs BEFORE the
    range clip (the manifest clips first), so an event the range cuts through
    always starts/ends exactly on the range edge and is flagged as clipped,
    even when the edge falls inside one of its sub-EVENT_GAP_S dropouts.
    A good run of fewer than ffttest.MIN_GOOD_RUN_SAMPLES samples is no part
    of an event, as in the manifests.
  * FFTs are planned as ffttest.prewarm plans them (one job per file) and
    binned in the pool workers, so no FFT pickle is written. run_export (the
    window's Run) writes each event and event image the moment its FFTs are
    complete and then drops them; prepare_export computes them all first.
    Binning, panel drawing and CSV shaping are the pieces plot_good_chunks
    uses (short_interval._FftGrid, ShortIntervalPlotter._draw_onto,
    fft_excel_export._probe_dataframe), assembled here for one probe and one
    event. Only the figure frame (title, colorbar, x-limits) is repeated here.
  * PAD, NUM_BINS, EVENT_GAP_S, TRUST_GOOD_PICKLES and the probe list are read
    from plot_biggest_spikes, so the UI and the driver cannot drift apart.

All times are UTC: MMS Epoch is TT2000, converted to UTC by cdf_file the same
way pycdf converts it.
"""
import csv
import os
import re
import threading
import time as _time
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Mapping, Optional, Tuple

import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter

import plot_biggest_spikes as driver
from acquisition import acquire
from data_paths import DATA_DIR, PICKLE_ROOT
from fce import collect_fce
from fft_excel_export import _probe_dataframe
from ffttest import (
	SAMPLE_RATE, cdf_check, cdf_time_bounds, field_burst, find_data_pickles, find_local_cdfs, prewarm,
	_bounds_key, _edp_good_segments, _fft_pickle_path, _parse_cdf_time,
	_plan_fft_jobs, _scan_cdf_files, _scm_good_segments, _segments_from_pickle,
	_segments_via_sidecar, good_run_rule,
)
from short_interval import CHUNK_FIG_W, ShortIntervalPlotter
from spike_biggest_burst_fft import field_spec
try:
	from spectro.data_intervals import cdf_data_intervals, merge_bursts
	from spectro.specs import BinSpec, PowerScale, empty_fill_for
except ImportError:
	from src.spectro.data_intervals import cdf_data_intervals, merge_bursts
	from src.spectro.specs import BinSpec, PowerScale, empty_fill_for

PAD                = driver.PAD
NUM_BINS           = driver.NUM_BINS
EVENT_GAP_S        = driver.EVENT_GAP_S
TRUST_GOOD_PICKLES = driver.TRUST_GOOD_PICKLES
PROBES             = tuple(driver.probes)
FIELDS             = ('B', 'E')
# Window-centre stride in seconds: ffttest's default, which every call the
# driver makes leaves in place.
STEP               = 0.05
DEFAULT_LPF_HZ     = 3000
MIN_LPF_HZ         = 100
CSV_NAME           = 'ffts.csv'
PNG_NAME           = 'graph.png'
LAYOUTS            = ('tall', 'wide')

# (instrument, mode) behind each data letter. B's mode follows its burst selection
# (scb or schb, instrument_spec.B_BURST); E is always dce. F is FGM -- needed only for f_ce.
INSTRUMENTS = {'B': field_burst('B')[:2], 'E': field_burst('E')[:2], 'F': ('fgm', '')}

# What export_event returns -- exactly one outcome per event.
WRITTEN        = 'written'
WRITTEN_NO_FCE = 'written without the f_ce line: no FGM samples in the event'
NO_FFT_ROWS    = f'skipped: no FFT rows fell inside the event (e.g. shorter than one {2 * PAD:g} s window)'
DISCARDED      = 'cancelled while it was being written: its new files were deleted'   # only with `cancelled`

# Output is written whole or not at all. Each file is written as <name>.partial and moved into place only once its
# event (or event image) is complete; a cancel before then deletes the partials, so the event's old files, if any,
# stay as they were, and finished files are never touched. Partials open now are listed in _writing so a force quit
# can delete them (discard_partial_outputs); prepare_export sweeps any left by a dead process.
PARTIAL = '.partial'
_writing = set()
_writing_lock = threading.Lock()
_commit_lock = threading.Lock()       # held while an event's partials are moved into place; never cancelled midway


def _partial(path):
	"""The .partial path to write `path` through, listed as being written."""
	partial_path = path + PARTIAL
	with _writing_lock:
		_writing.add(partial_path)
	return partial_path


def _drop_partials(paths):
	"""Delete these partials (missing ones are fine) and unlist them."""
	for path in paths:
		try:
			os.remove(path)
		except OSError:
			pass
		with _writing_lock:
			_writing.discard(path)


def _commit_partials(pairs):
	"""Move each (partial, final) into place, all of them, with no cancel check in between."""
	with _commit_lock:
		for partial_path, final_path in pairs:
			for attempt in range(5):           # a virus scanner or indexer can hold a fresh file for a moment
				try:
					os.replace(partial_path, final_path)
					break
				except PermissionError:
					if attempt == 4:
						raise
					_time.sleep(0.2 * (attempt + 1))
			with _writing_lock:
				_writing.discard(partial_path)


def discard_partial_outputs(wait_s=5.0):
	"""Force quit: wait (bounded) for a commit under way, then delete every partial still listed. Returns the paths
	not deleted (a file still held open by its writer on Windows)."""
	acquired = _commit_lock.acquire(timeout=wait_s)
	try:
		with _writing_lock:
			paths = list(_writing)
		not_deleted = []
		for path in paths:
			try:
				os.remove(path)
			except FileNotFoundError:
				pass
			except OSError:
				not_deleted.append(path)
		return not_deleted
	finally:
		if acquired:
			_commit_lock.release()


def sweep_partials(top_dir):
	"""Delete *.partial files under a request folder that no write of this process holds (left by a crash or a
	force quit). Returns how many were deleted."""
	with _writing_lock:
		ours = set(_writing)
	n_deleted = 0
	for dir_path, _subdirs, names in os.walk(top_dir):
		for name in names:
			path = os.path.join(dir_path, name)
			if name.endswith(PARTIAL) and path not in ours:
				try:
					os.remove(path)
					n_deleted += 1
				except OSError:
					pass
	return n_deleted


class Cancelled(Exception):
	"""Raised between units of work once the user has pressed Cancel."""


# --------------------------------------------------------------------------
# Request range and names
# --------------------------------------------------------------------------

_TIME_RE = re.compile(r'^\s*(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d{1,2}))?)?\s*$')


def parse_time_text(text):
	"""Optional typed time -> datetime.time, or None when blank (= whole day).

	Accepts H:MM, HH:MM, HH:MM:SS, HH:MM:SS.f and HH:MM:SS.ff -- seconds and
	fractions are optional and fractions stop at hundredths, the finest a
	request can be named at.
	"""
	if text is None or not text.strip():
		return None
	match = _TIME_RE.match(text)
	if not match:
		raise ValueError(f'"{text.strip()}" is not a time -- use HH:MM, HH:MM:SS or HH:MM:SS.ff')
	hour, minute = int(match.group(1)), int(match.group(2))
	second = int(match.group(3)) if match.group(3) else 0
	hundredths = match.group(4) or ''
	if hour > 23 or minute > 59 or second > 59:
		raise ValueError(f'"{text.strip()}" is out of range (00:00 to 23:59:59.99)')
	# '.5' means 50 hundredths; one hundredth is 10 000 microseconds.
	return time(hour, minute, second, int(hundredths.ljust(2, '0')) * 10_000 if hundredths else 0)


@dataclass(frozen=True)
class RequestRange:
	"""[start, end) in UTC: start is included, end is the first instant NOT
	included.

	A blank end time stores 00:00:00 of the day AFTER the chosen end date, so
	the chosen date is included in full: Feb 23 -> Feb 24 stores an end of
	Feb 25 00:00:00.
	"""
	start: datetime
	end: datetime

	@property
	def whole_days(self):
		"""Starts at 00:00:00 and ends at 00:00:00 of the day after its last
		included day -- i.e. covers whole calendar days."""
		return self.start.time() == time(0) and self.end.time() == time(0)

	@property
	def last_day(self):
		"""Last calendar day with any time inside the request."""
		return (self.end - timedelta(microseconds=1)).date()


def resolve_range(start_date, start_time, end_date, end_time):
	"""Turn the pickers into a RequestRange.

	A blank start time starts at 00:00:00 of the start date. A blank end time
	includes the whole end date: the stored end is 00:00:00 of the NEXT day,
	the first instant after it (the last instant inside the day would need a
	never-ending fraction). A typed end time is taken literally, so a typed
	00:00 on the end date stops where that date begins.
	"""
	start = datetime.combine(start_date, start_time or time(0))
	if end_time is None:
		end = datetime.combine(end_date + timedelta(days=1), time(0))
	else:
		end = datetime.combine(end_date, end_time)
	if end <= start:
		raise ValueError('The end must be after the start.')
	return RequestRange(start, end)


def name_ts(dt):
	"""Filename timestamp: 2021-02-23-21H-24M-55.05S. Every place zero-padded;
	the fraction is truncated (not rounded) to hundredths."""
	return f'{dt:%Y-%m-%d-%H}H-{dt:%M}M-{dt:%S}.{dt.microsecond // 10_000:02d}S'


def label_ts(dt):
	"""Human timestamp for plot labels and CSV headers: 2021-02-23 21:24:55.05
	(truncated to hundredths, like name_ts)."""
	return f'{dt:%Y-%m-%d %H:%M:%S}.{dt.microsecond // 10_000:02d}'


def fields_suffix(fields):
	"""'B', 'E' or 'BE' -- always in that order, whatever order `fields` is in."""
	suffix = ''.join(field for field in FIELDS if field in fields)
	if not suffix:
		raise ValueError('Select at least one field.')
	return suffix


def events_span(events):
	"""(earliest start, latest end) of the events: the span a request folder is named after."""
	if not events:
		raise ValueError('A request folder is named after its events: there are none.')
	return min(event.start for event in events), max(event.end for event in events)


def top_folder_name(span, fields, lpf_hz, fce, pad=PAD, num_bins=NUM_BINS):
	"""Folder for one request, named after the events it holds: span is
	events_span(events), the earliest selected event's start and the latest
	one's end (Graham, 2026-12-28), whatever range Find events searched:
	2021-02-23-21H-24M-55.05S_2021-02-23-23H-10M-02.40S_BE_pad0.25s_bins25_lpf3000Hz.
	Settings that hold for every event and probe follow; _fce is last.
	"""
	start, end = span
	name = f'{name_ts(start)}_{name_ts(end)}_{fields_suffix(fields)}_pad{pad:g}s_bins{num_bins}_lpf{int(lpf_hz)}Hz'
	return f'{name}_fce' if fce else name


def event_folder_name(start, end):
	"""<start>_<end> of the (clipped) event, e.g.
	2021-02-23-21H-24M-55.05S_2021-02-23-21H-53M-00.99S."""
	return f'{name_ts(start)}_{name_ts(end)}'


def lpf_bounds(pad=PAD, fs=SAMPLE_RATE):
	"""(lowest, highest) frequency ceiling the UI allows, in Hz.

	The highest is the Nyquist row itself. _compute_file_ffts snaps every rfft
	bin onto the Df = 1/(2*pad) grid, which puts an even window's Nyquist bin at
	round((fs/2)/Df)*Df -- 4096 Hz at BurstRate.SCB = 8192 and 8192 Hz at BurstRate.SCHB =
	16384, both at pad = 0.25.

	The Nyquist row is ordinary, correctly normalised data: in the one-sided PSD
	neither DC nor Nyquist is doubled. The instrument's anti-alias filter
	attenuates it just like the rows beneath it (the SCM CDFs' FREQUENCY_FILTER
	attribute reads `Fsamp>8192Hz ... Fmax>4096.0000Hz (=Fsamp/2=Fnyquist)`).
	"""
	df = 1.0 / (2.0 * pad)
	return MIN_LPF_HZ, int(round((fs / 2.0) / df) * df)


# --------------------------------------------------------------------------
# Local data coverage and downloads
# --------------------------------------------------------------------------

def count_local_files(letter, probe, start, end):
	"""How many local CDFs hold data inside [start, end) for one probe and one
	of B / E / F.

	Files stamped inside the range count directly. The last file stamped
	before `start` counts only when its own recorded data reaches `start`.
	(find_cdf_files with download=False takes that file on its name alone, so
	a stale file from any earlier date would look like coverage -- which is
	why this check does not use it.)
	"""
	inst, mode = INSTRUMENTS[letter]
	files = _scan_cdf_files(data_dir=DATA_DIR, inst=inst, mode=mode, probe=probe)
	n_files = sum(1 for file_time, _path in files if start <= file_time < end)
	stamped_before = [path for file_time, path in files if file_time < start]
	if stamped_before:
		# Validated before its bounds are read (ffttest.cdf_check): a bad one is
		# deleted and counted, and holds no data here. check() returns the files
		# that passed.
		check = cdf_check(_bounds_key(inst=inst), probe, pickle_root=PICKLE_ROOT)
		try:
			data_end = (cdf_time_bounds(stamped_before[-1], key=_bounds_key(inst=inst), probe=probe)[1]
			            if check([stamped_before[-1]]) else None)
		except Exception:
			data_end = None
		if data_end is not None and data_end >= start:
			n_files += 1
	return n_files


class Coverage(dict):
	"""check_coverage's {(probe, letter): local file count}. `refetch` holds the
	(probe, letter) pairs whose validation deleted a corrupt file: the window offers
	to download those too, even when other files still cover the range."""
	refetch = frozenset()


def check_coverage(rng, letters, probes, cancelled=None):
	"""{(probe, letter): local file count} for every requested combination, as a
	Coverage.

	The acquisition phase's validation runs first (acquisition.acquire with
	download=False): every CDF the range can open is checked once, and a corrupt
	one is deleted and counted before anything here counts or reads it. Nothing
	after it validates or deletes."""
	refetch = set()
	for letter in letters:
		acquired = acquire(letter, probes, rng.start, rng.end, data_dir=DATA_DIR, pickle_root=PICKLE_ROOT,
		                   download=False, cancelled=cancelled)
		for name in acquired.unresolved:                # CDF names: mms<probe>_...
			match = re.match(r'mms(\d)_', name)
			if match:
				refetch.add((int(match.group(1)), letter))
	coverage = Coverage({(probe, letter): count_local_files(letter, probe, rng.start, rng.end)
	                     for probe in probes for letter in letters})
	coverage.refetch = frozenset(refetch)
	return coverage


def download_missing(rng, missing, log=print, cancelled=None):
	"""Download the CDFs for each (probe, letter) in `missing` over the range,
	through the acquisition phase: one acquisition.acquire per instrument, which
	requests each probe in its own paced call, validates everything it can open,
	and fetches a corrupt file again, up to 5 downloads. This is the only place
	the export downloads anything (from the source the settings name: CDAWeb or
	the SDC). `cancelled` is checked between calls and while waiting out the gap
	between them."""
	by_letter = {}
	for probe, letter in missing:
		by_letter.setdefault(letter, set()).add(probe)
	for letter in sorted(by_letter):
		acquire(letter, sorted(by_letter[letter]), rng.start, rng.end, data_dir=DATA_DIR,
		        pickle_root=PICKLE_ROOT, cancelled=cancelled, log=log)


# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Event:
	probe: int
	field: str             # 'B' or 'E'
	start: datetime        # clipped to the request range
	end: datetime
	clipped_start: bool    # the physical event began before the range
	clipped_end: bool      # ... or ran past it

	@property
	def duration_s(self):
		return (self.end - self.start).total_seconds()


def _py(t):
	"""A datetime64, Timestamp or int64 ns as a Python datetime (sub-microsecond digits dropped)."""
	return pd.Timestamp(t).to_pydatetime(warn=False)


def clip_bursts(bursts, rng, probe, field):
	"""Clip merged bursts to the range -> Events. A burst wholly outside is
	dropped; one the range cuts is kept up to the edge and flagged."""
	events = []
	for burst in bursts:
		burst_start, burst_end = _py(burst.start), _py(burst.end)
		start, end = max(burst_start, rng.start), min(burst_end, rng.end)
		if start < end:
			events.append(Event(probe, field, start, end, burst_start < rng.start, burst_end > rng.end))
	return events


def find_events(rng, fields, probes, cancelled=lambda: False, log=print):
	"""Every quality-good event in the range for each (probe, field), sorted by
	start. Checks the CDFs it finds (an unreadable one is deleted and logged, as
	the driver does) and reads their good runs from the per-CDF sidecars;
	computes no FFTs."""
	specs = [(field_spec(field)['sig_key'], probe, PAD, DEFAULT_LPF_HZ, [(rng.start, rng.end, False)])
	         for field in fields for probe in probes]
	if not specs:
		return []
	log(f'Finding events: {len(fields)} field(s) x {len(probes)} probe(s) ...')
	fft_jobs, fft_owner, manifest_specs = _plan_fft_jobs(
		data_dir=DATA_DIR, pickle_root=PICKLE_ROOT, specs=specs, download=False)
	if cancelled():
		raise Cancelled
	# (file_time, probe, field) -> CDF, for every file that survived discovery's
	# stale-anchor check. The field letter is part of the key for the reason
	# prewarm documents: SCM and EDP files share filename stamps.
	cdf_by_stamp = {(job[0][2], fft_owner[pickle_path][1], fft_owner[pickle_path][0][0]): job[0][0]
	                for pickle_path, job in fft_jobs.items()}

	events = []
	for key, inst, _mode, probe, _pad, fs, window_files in manifest_specs:
		fld = key[0]
		cdf_paths = [cdf_path for _st, _ts, _stream, files in window_files for cdf_path in files
		             if (_parse_cdf_time(path=cdf_path), probe, fld) in cdf_by_stamp]

		# The segments resolver for one CDF path. The defaults bind this
		# iteration's values, not the loop variables.
		def segments(cdf, probe=probe, fs=fs, fld=fld, inst=inst):
			if cancelled():
				raise Cancelled
			if TRUST_GOOD_PICKLES:
				return _segments_via_sidecar(
					cdf_path=cdf_by_stamp[(_parse_cdf_time(path=cdf), probe, fld)], key=fld, fs=fs,
					probe=probe, pickle_root=PICKLE_ROOT)
			good_segments = _scm_good_segments if inst == 'scm' else _edp_good_segments
			return good_segments(cdf, probe)

		bursts = merge_bursts(cdf_data_intervals(cdf_paths, segments_resolver=segments, **good_run_rule(fs)),
		                      tol=timedelta(seconds=EVENT_GAP_S))
		found = clip_bursts(bursts, rng, probe, fld)
		log(f'  MMS{probe} {fld}: {len(cdf_paths)} file(s), {len(found)} event(s)')
		events.extend(found)
	events.sort(key=lambda event: (event.start, event.probe, event.field))
	return events


# --------------------------------------------------------------------------
# FGM coverage of an event
# --------------------------------------------------------------------------

FGM_FULL, FGM_PARTIAL, FGM_NONE = 'full', 'partial', 'none'


@dataclass(frozen=True)
class FgmCoverage:
	"""How much of one event the probe's FGM data covers (FGM feeds f_ce)."""
	state: str                      # FGM_FULL, FGM_PARTIAL or FGM_NONE
	fraction: float                 # 0..1 of the event; exactly 1.0 when full, 0.0 when none
	gaps: Tuple[Tuple[datetime, datetime], ...] = ()    # the uncovered stretches that count

	@property
	def percent(self):
		"""Whole percent for display. Partial never reads 0 or 100, which would
		look like the other two states."""
		if self.state != FGM_PARTIAL:
			return 100 if self.state == FGM_FULL else 0
		return min(99, max(1, int(self.fraction * 100)))


def fgm_runs(probe, rng, tol_s=EVENT_GAP_S, log=print):
	"""Contiguous FGM runs [(start, end), ...] for one probe over the range,
	from the local FGM burst CDFs' own sample times, merged across gaps shorter
	than tol_s -- the same rule that merges segments into events.

	Reads every local FGM file stamped inside the range, plus the last one
	stamped before it (its data may run into the range). FGM files are small
	(1-4 MB), and _epoch_datetime64 reads their times without a datetime object
	per sample, so this needs no cache. An unreadable file is logged and skipped."""
	from cdf_file import open_cdf
	from ffttest import _epoch_datetime64
	inst, mode = INSTRUMENTS['F']
	files = _scan_cdf_files(data_dir=DATA_DIR, inst=inst, mode=mode, probe=probe)
	i_before = [i for i, (file_time, _path) in enumerate(files) if file_time < rng.start]
	wanted = [path for file_time, path in files[i_before[-1] if i_before else 0:] if file_time < rng.end]
	# Validated before any is opened (ffttest.cdf_check): a bad one is deleted and
	# counted toward its 5 download attempts, never opened.
	usable = cdf_check('F', probe, pickle_root=PICKLE_ROOT)(wanted)
	time_chunks = []
	for path in usable:
		try:
			with open_cdf(path) as cdf:
				times_ns = _epoch_datetime64(cdf, 'Epoch').as_unit('ns').asi8
		except Exception as exc:
			log(f'  MMS{probe} FGM: cannot read {os.path.basename(path)} ({type(exc).__name__}: {exc}) -- skipped')
			continue
		if len(times_ns):
			time_chunks.append(times_ns)
	if not time_chunks:
		return []
	times_ns = np.sort(np.concatenate(time_chunks))
	# A run ends before every step of tol_s or more.
	breaks = np.flatnonzero(np.diff(times_ns) >= tol_s * 1e9)
	starts = np.concatenate(([0], breaks + 1))
	ends = np.concatenate((breaks, [len(times_ns) - 1]))
	return [(_py(times_ns[first]), _py(times_ns[last])) for first, last in zip(starts, ends)]


def coverage_of(start, end, runs, tol_s=EVENT_GAP_S):
	"""FgmCoverage of [start, end) by FGM `runs`.

	An uncovered stretch shorter than tol_s does not count against the event --
	at either edge or inside -- because runs are merged over gaps that short
	anyway. Full: no uncovered stretch of tol_s or more. None: no overlap at all.
	Partial: anything between, with `fraction` the share left after the
	uncovered stretches that count."""
	span_s = (end - start).total_seconds()
	overlapping = sorted((max(run_start, start), min(run_end, end)) for run_start, run_end in runs
	                     if run_start < end and run_end > start)
	if span_s <= 0 or not overlapping:
		return FgmCoverage(FGM_NONE, 0.0)
	gaps, cursor = [], start
	for run_start, run_end in overlapping:
		if run_start > cursor:
			gaps.append((cursor, run_start))
		cursor = max(cursor, run_end)
	if cursor < end:
		gaps.append((cursor, end))
	counted = tuple(gap for gap in gaps if (gap[1] - gap[0]).total_seconds() >= tol_s)
	if not counted:
		return FgmCoverage(FGM_FULL, 1.0)
	missing_s = sum((gap_end - gap_start).total_seconds() for gap_start, gap_end in counted)
	return FgmCoverage(FGM_PARTIAL, max(0.0, 1.0 - missing_s / span_s), counted)


def fgm_coverage(events, rng, runs_for=None, log=print):
	"""{event: FgmCoverage} -- FGM runs are read once per probe, not per event."""
	runs_for = runs_for or (lambda probe: fgm_runs(probe, rng, log=log))
	runs_by_probe = {probe: runs_for(probe) for probe in sorted({event.probe for event in events})}
	return {event: coverage_of(event.start, event.end, runs_by_probe[event.probe]) for event in events}


# --------------------------------------------------------------------------
# Grouping probes across events, and leaving probes out
# --------------------------------------------------------------------------

GROUP_START_S = 2.0      # events on different probes starting this close form one grouped event


@dataclass(frozen=True)
class EventGroup:
	"""Events of one field whose starts lie within GROUP_START_S of the first
	one's. The group runs from that first start to the latest end."""
	field: str
	members: Tuple[Event, ...]          # in start order

	@property
	def probes(self):
		return tuple(sorted({member.probe for member in self.members}))

	@property
	def start(self):
		return self.members[0].start

	@property
	def end(self):
		return max(member.end for member in self.members)

	@property
	def duration_s(self):
		return (self.end - self.start).total_seconds()

	def as_events(self):
		"""One Event per probe over the whole group window -- what Run writes for
		a grouped row, so every probe's files line up in time.

		The probe whose event starts the group comes first. event_images names an
		image after the first event at its start time, and every probe here shares
		that start, so this order is what keeps a grouped run naming its images
		after the same probe an ungrouped run does."""
		clipped_start = any(member.clipped_start for member in self.members)
		clipped_end = any(member.clipped_end for member in self.members)
		first_probe = self.members[0].probe
		probe_order = [first_probe] + [probe for probe in self.probes if probe != first_probe]
		return [Event(probe, self.field, self.start, self.end, clipped_start, clipped_end) for probe in probe_order]


def without_probes(events, excluded):
	"""The events, minus every one on an excluded probe."""
	excluded = set(excluded)
	return [event for event in events if event.probe not in excluded]


def group_events(events, tol_s=GROUP_START_S):
	"""EventGroups, per field. Events are taken in start order, and one joins
	the current group when it starts within tol_s of that group's FIRST start --
	not of its latest member, so a group cannot creep along a chain of starts.
	Leaving a probe out and regrouping recalculates each group's start and end
	from the members that remain."""
	groups = []
	for field in FIELDS:
		current = []
		for event in sorted((event for event in events if event.field == field),
		                    key=lambda event: (event.start, event.probe)):
			if current and (event.start - current[0].start).total_seconds() <= tol_s:
				current.append(event)
				continue
			if current:
				groups.append(EventGroup(field, tuple(current)))
			current = [event]
		if current:
			groups.append(EventGroup(field, tuple(current)))
	groups.sort(key=lambda group: (group.start, FIELDS.index(group.field)))
	return groups


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ExportSettings:
	root: str                  # folder the user chose
	rng: RequestRange
	fields: Tuple[str, ...]
	lpf_hz: int
	fce: bool
	layout: str = 'tall'       # 'tall' or 'wide' -- see _probe_dataframe
	# Colour-scale limits, one PowerScale per field. Purely visual: they change
	# graph.png and nothing else -- ffts.csv is byte-identical whatever they are.
	# That is why they are NOT part of top_dir: re-running a request at a
	# different scale overwrites the previous PNGs in place.
	scales: Optional[Mapping[str, 'PowerScale']] = None
	# Which of the two files each event folder gets: both by default, at least
	# one. They choose files only: a file's content is the same either way.
	csv: bool = True
	graph: bool = True
	# (earliest start, latest end) of the events being written, events_span(events): what top_dir is named after.
	span: Optional[Tuple[datetime, datetime]] = None

	@property
	def top_dir(self):
		if self.span is None:
			raise ValueError('ExportSettings.span is not set: the request folder is named after the events it holds '
			                 '(span=events_span(events))')
		return os.path.join(self.root, top_folder_name(self.span, self.fields, self.lpf_hz, self.fce))

	def scale_for(self, field):
		"""The colour scale for one field: the caller's, or that field's default."""
		if self.scales and field in self.scales:
			return self.scales[field]
		return PowerScale.for_field(field)

	def validate(self):
		lo, hi = lpf_bounds()
		if not lo <= self.lpf_hz <= hi:
			raise ValueError(f'The frequency ceiling must be between {lo} and {hi} Hz.')
		if self.layout not in LAYOUTS:
			raise ValueError(f'The CSV layout must be one of {LAYOUTS}.')
		if not (self.csv or self.graph):
			raise ValueError('Choose the CSV, the graph or both.')
		for field in self.fields:
			self.scale_for(field)      # PowerScale validates itself on construction
		fields_suffix(self.fields)


def event_dir(top_dir, ev):
	"""<top_dir>/MMS<probe>/<field>/<event folder>."""
	return os.path.join(top_dir, f'MMS{ev.probe}', ev.field, event_folder_name(ev.start, ev.end))


def _csv_cells(values, is_float):
	"""One row's or column's cells as DataFrame.to_csv(float_format='%.6e') hands them to csv.writer: a float column's
	value through '%.6e', any other column's value as it is (csv.writer str()s it), and '' for a missing value."""
	if is_float:
		return ['' if value != value else '%.6e' % value for value in values]
	return ['' if pd.isna(value) else value for value in values]


def _write_csv(df, path, index):
	"""df.to_csv(path, float_format='%.6e', index=index), the same bytes, written without pandas' formatter, which
	formats one value at a time through several calls and was half of export_event's time (2026-12-28).

	The cells go to csv.writer with pandas' own settings (delimiter ',', QUOTE_MINIMAL, the line ending os.linesep,
	UTF-8), so quoting and line endings are the csv module's, as they are under pandas. Only the formatting is done
	here: '%.6e' for a float column (float_format does not reach floats held in an object column), the value itself
	for an object or integer column, '' for a missing value. Any other frame -- a MultiIndex, a column label that is
	not a str, a datetime, category or other column type -- is written by pandas."""
	kinds = [dtype.kind for dtype in df.dtypes]
	simple = (not isinstance(df.columns, pd.MultiIndex) and not isinstance(df.index, pd.MultiIndex)
	          and all(isinstance(label, str) for label in df.columns)
	          and all(kind in 'fiO' for kind in kinds)
	          and (not index or df.index.dtype.kind in 'iO'))
	if not simple:
		df.to_csv(path, float_format='%.6e', index=index)
		return
	header = list(df.columns)
	if all(kind == 'f' for kind in kinds):
		row_cells = [_csv_cells(row, True) for row in df.to_numpy().tolist()]   # plain Python floats
	else:
		is_float = [kind == 'f' for kind in kinds]
		columns = [_csv_cells(df.iloc[:, i].tolist(), is_float[i]) for i in range(df.shape[1])]
		row_cells = [list(row) for row in zip(*columns)]
	if index:
		header = ['' if df.index.name is None else df.index.name] + header
		labels = _csv_cells(df.index.tolist(), False)
		row_cells = [[label] + cells for label, cells in zip(labels, row_cells)]
	with open(path, 'w', encoding='utf-8', newline='') as handle:
		writer = csv.writer(handle, lineterminator=os.linesep, delimiter=',', quotechar='"',
		                    quoting=csv.QUOTE_MINIMAL, doublequote=True)
		writer.writerow(header)
		writer.writerows(row_cells)


def write_event_csv(path, start, time_bins, mean_g, field, n_chan, layout):
	"""One CSV for one event and probe: _probe_dataframe's exact shape, but with
	time headers to hundredths. _probe_dataframe prints tenths while cells are
	0.05 s apart, so every header would appear twice.

	mean_g is the event's binned grid (time bin x channel) of mean power and
	time_bins its time-bin edges in seconds from `start`.

	Emptiness is decided against the fixed no-data marker, NOT against the
	colour-scale floor: comparing to a user-chosen floor would change which rows
	the CSV drops every time someone re-scaled a plot."""
	has_data = (mean_g != empty_fill_for(field)).astype(int)
	df = _probe_dataframe(t_bins=time_bins, mean=mean_g, p_cnt=has_data, st=start, n_chan=n_chan,
	                      with_date=True, layout=layout)
	keep = (has_data > 0).any(axis=1)               # the drop_empty mask _probe_dataframe applies
	kept_starts_s = np.asarray(time_bins[:mean_g.shape[0]], dtype=float)[keep]
	labels = [label_ts(start + timedelta(seconds=float(offset_s))) for offset_s in kept_starts_s]
	if layout == 'wide':
		if df.shape[1] - 2 != len(labels):          # trailing max_power / min_power columns
			raise RuntimeError('CSV time columns do not match the grid -- _probe_dataframe changed shape')
		df.columns = labels + list(df.columns[-2:])
	else:
		if len(df) - 2 != len(labels):             # trailing max_power / min_power rows
			raise RuntimeError('CSV time rows do not match the grid -- _probe_dataframe changed shape')
		df.iloc[:len(labels), df.columns.get_loc('time_utc')] = labels
	_write_csv(df, path, index=(layout == 'wide'))
	return path


def _figure_title(fld):
	"""First title line of a spectrogram: the field magnitude, its PSD units and the FFT window."""
	units =(r'\frac{\text{nT}^2}{\text{Hz}}' if fld == 'B'
	         else r'\frac{\text{mV}^2}{\text{m}^2 \cdot \text{Hz}}')
	return (fr'$|{fld}|$ vs. Frequency vs. Time  $\left[{units}\right]$   '
	        fr'({PAD * 2:.3g} s window, $\Delta f = {int(1 / (PAD * 2))}$ Hz)')


def draw_event_png(path, plotter, ev, binned, fce=None):
	"""One probe, one event. The panel is _draw_onto -- the look every other
	spectrogram here has; only the frame around it lives here. Built on a bare
	Figure (no pyplot), so it is safe off the main thread. binned: the event's
	8-tuple grid (see BinnedFfts)."""
	mean_g, time_bins, channel_edges, bins, n_chan, vmin, vmax, display_dt = binned
	fig = Figure(figsize=(CHUNK_FIG_W, 4.0), layout='constrained')
	FigureCanvasAgg(fig)
	ax = fig.subplots()
	mappable = plotter._draw_onto(
		ax=ax, mean_g=mean_g, time_bins=time_bins, ye=channel_edges, bins=bins, n_chan=n_chan,
		vmi=vmin, vma=vmax, key=ev.field, pad=PAD, start=ev.start, display_dt=display_dt,
		is_top_row=False, is_bottom_row=True, is_left_col=True, probe=ev.probe, fce=fce,
	)
	if ev.duration_s > 0:
		ax.set_xlim(0, ev.duration_s)
	ax.set_xlabel(f'Seconds since {label_ts(ev.start)} UTC')
	# The end label drops its date when the event ends on the day it starts.
	end_label = label_ts(ev.end) if ev.end.date() != ev.start.date() else label_ts(ev.end)[11:]
	fig.suptitle(f'{_figure_title(ev.field)}\n{label_ts(ev.start)} – {end_label} UTC')
	colorbar = fig.colorbar(mappable, ax=ax, location='right', shrink=0.9)
	colorbar.formatter = FuncFormatter(lambda x, pos: f'{int(np.log10(x))}')     # ticks show log10(power)
	fig.savefig(path, dpi=150, bbox_inches='tight', format='png')     # format: path may be a .partial
	return path


class BinnedFfts:
	"""The binned FFT grids of one request's windows, keyed by (field, probe, start, end): every window's, as
	prepare_export leaves it; under run_export, only the complete windows not yet written. Each grid is the 8-tuple ShortIntervalPlotter._bin_fft_files returns
	(mean_g: mean power per time bin x channel; time_bins: time-bin edges in s; ye: channel edges;
	bins: the channels' upper edges in Hz; n_chan; vmi, vma: colour limits; display_dt: time-bin
	width in s), or None when no FFT rows fell in the window. `complete` is False when the
	computation was cancelled part way."""

	def __init__(self):
		self._grids = {}
		self.complete = True

	def put(self, field, probe, start, end, binned):
		self._grids[(field, probe, start, end)] = binned

	def has(self, field, probe, start, end):
		return (field, probe, start, end) in self._grids

	def drop(self, field, probe, start, end):
		"""Release one window's grid (run_export, once everything that reads it is written)."""
		self._grids.pop((field, probe, start, end), None)

	def get(self, field, probe, start, end):
		try:
			return self._grids[(field, probe, start, end)]
		except KeyError:
			raise RuntimeError(f'no FFTs were prepared for MMS{probe} {field} {start} - {end}: '
			                   f'prepare_export must be given this window') from None

	def __len__(self):
		return len(self._grids)


_prepared = None      # the last prepare_export's BinnedFfts; export_event and event_images default to it


def forget_prepared():
	"""Drop the last request's grids (the event window's Run calls this when it ends)."""
	global _prepared
	_prepared = None


def prepared_ffts(binned=None):
	"""`binned`, or the last prepare_export's grids."""
	store = binned if binned is not None else _prepared
	if store is None:
		raise RuntimeError('no FFTs prepared: call prepare_export first')
	return store


def prepare_export(settings, events, log=print, extra_windows=None, cancelled=None, progress=None):
	"""Everything the events share, done once before any of them is written:
	check the settings, create the request folder and its bins READMEs, and
	compute every event's FFTs in ONE worker pool -- files shared between
	events are computed once and never raced (the file-level dedup prewarm
	exists for; its job planning is the one used here).

	The FFTs are binned in the workers: each file's spectra stay in its
	worker, which returns only the cells they fall in for each window the file
	feeds (_bin_fft_job), and those are folded here, in each window's file
	order, into the same grid _bin_fft_files builds from the files' pickles.
	Nothing is written to disk. Returns the BinnedFfts (also kept for
	export_event / event_images).

	extra_windows: optional {(field, probe): [(start, end, False), ...]} computed
	in that same call -- the event images' windows (event_images.fft_windows),
	which reach probes and times the selected events alone do not. One call
	means one worker pool, which matters on Windows where every pool start
	re-imports the pipeline in each worker.

	cancelled: optional callable; once true, no further file is started, the
	files the workers hold are waited for and their results dropped, and this
	returns with BinnedFfts.complete False. progress: optional
	progress(files_done, files_total)."""
	global _prepared
	_prepared = None
	_open_request_folder(settings, log)
	windows = {}
	for event in events:
		windows.setdefault((event.field, event.probe), []).append((event.start, event.end, False))
	for field_probe, more_windows in (extra_windows or {}).items():
		windows.setdefault(field_probe, []).extend(more_windows)
	store = BinnedFfts()
	if windows:
		log(f'Computing FFTs for {len(events)} event(s) ...')
		_bin_windows(settings, windows, store, cancelled=cancelled, progress=progress)
	_prepared = store
	return store


def _open_request_folder(settings, log):
	"""Check the settings, make the request folder, delete the partials a stopped earlier Run left in it, and write
	its bins READMEs."""
	settings.validate()
	os.makedirs(settings.top_dir, exist_ok=True)
	swept = sweep_partials(settings.top_dir)
	if swept:
		log(f'Deleted {swept} partial file(s) a stopped earlier Run left in {settings.top_dir}.')
	plotter = ShortIntervalPlotter(data_dir=DATA_DIR, pickle_root=PICKLE_ROOT)
	for field in fields_suffix(settings.fields):
		plotter._write_bins_readme_for(bins_readme_dir=settings.top_dir, key=field, pad=PAD,
		                               lpf_lim=settings.lpf_hz, num_bins=NUM_BINS, step=STEP)


def _bin_windows(settings, windows, store, cancelled=None, progress=None, on_complete=None):
	"""prepare_export's FFT step: plan the file jobs (prewarm's planning), give each job the windows its file
	feeds, run them on a stoppable pool and fold the partials into one _FftGrid per window.

	on_complete: optional on_complete(field, probe, start, end), called as each window's grid is put in the store
	(run_export writes what reads it there and then)."""
	from ffttest import MAX_POOL_WORKERS, _pool_imap
	from short_interval import _FftGrid, _bin_fft_job
	fft_jobs, _owner, _specs = _plan_fft_jobs(
		DATA_DIR, PICKLE_ROOT,
		[(field_spec(field)['sig_key'], probe, PAD, settings.lpf_hz, field_windows)
		 for (field, probe), field_windows in windows.items()],
		step=STEP, download=False)
	binning = BinSpec(lpf_lim=settings.lpf_hz, num_bins=NUM_BINS, display_dt=None)
	bins, n_chan = ShortIntervalPlotter._analytic_log_bins(PAD, binning.lpf_lim, binning.num_bins)
	# Per target id: its grid, its files in fold order, how many of them are folded in so far, and the
	# partials that arrived ahead of their turn. target_ids maps a window to its id.
	grids, file_order, n_folded, pending, target_ids = {}, {}, {}, {}, {}
	targets = []                       # [(field, probe, start, end)], the target ids are indexes into it
	for (field, probe), field_windows in windows.items():
		for start, end, _stream in field_windows:
			target = (field, probe, start, end)
			if target in target_ids:
				continue
			target_ids[target] = target_id = len(targets)
			targets.append(target)
			# The window's own files in discovery order (the order _bin_fft_files folds them in), each one
			# a job of this request
			file_order[target_id] = [fft_path for fft_path in _window_fft_paths(field, probe, start, end)
			                         if fft_path in fft_jobs]
			grids[target_id] = _FftGrid(field, PAD, start, end, binning, STEP, bins, n_chan,
			                            scale=settings.scale_for(field))
			n_folded[target_id], pending[target_id] = 0, {}
	job_targets = {}
	for target_id, fft_paths in file_order.items():
		field, probe, start, end = targets[target_id]
		for fft_path in fft_paths:
			job_targets.setdefault(fft_path, []).append((target_id, (field, PAD, start, end, binning, STEP)))

	def finish(target_id):
		store.put(*targets[target_id], grids.pop(target_id).result())
		if on_complete is not None:
			on_complete(*targets[target_id])

	for target_id in list(file_order):
		if not file_order[target_id]:
			finish(target_id)
	# By file time across every field and probe, so the windows complete in time order while the later files are
	# still being computed. sorted() is stable: files of one time keep their planning order.
	job_paths = sorted((fft_path for fft_path in fft_jobs if fft_path in job_targets),
	                   key=lambda fft_path: fft_jobs[fft_path][0][2])
	n_jobs, n_done = len(job_paths), 0
	if progress is not None:
		progress(0, n_jobs)
	results = _pool_imap(_bin_fft_job, ((fft_jobs[fft_path], job_targets[fft_path]) for fft_path in job_paths),
	                     MAX_POOL_WORKERS, 'FFT computation', cancelled=cancelled)
	# Results come in job order, which need not be a window's file order. Floating-point sums depend on the
	# order they are added in, so each window folds its partials strictly in its own file order: one that
	# arrives early waits in `pending` until every file before it is folded.
	try:
		for fft_path, partials in zip(job_paths, results):
			for target_id, _geometry in job_targets[fft_path]:
				pending[target_id][fft_path] = partials.get(target_id)
				fft_paths = file_order[target_id]
				while n_folded[target_id] < len(fft_paths) and fft_paths[n_folded[target_id]] in pending[target_id]:
					grids[target_id].add_partial(pending[target_id].pop(fft_paths[n_folded[target_id]]))
					n_folded[target_id] += 1
				if n_folded[target_id] == len(fft_paths):
					finish(target_id)
			n_done += 1
			if progress is not None:
				progress(n_done, n_jobs)
	finally:
		# An on_complete that raises still shuts the pool down now, not when the traceback is let go.
		close = getattr(results, 'close', None)
		if close is not None:
			close()
	store.complete = n_done == n_jobs
	return store


def _window_fft_paths(field, probe, start, end):
	"""The FFT pickle path of every file covering [start, end] for (field, probe), in discovery order -- what
	identifies a file's job in prewarm's planning (_plan_fft_jobs keys its jobs by it); none need exist."""
	inst, mode = INSTRUMENTS[field]
	return [_fft_pickle_path(pickle_root=PICKLE_ROOT, inst=inst, mode=mode, pad=PAD, file_time=file_time,
	                         probe=probe, step=STEP)
	        for file_time, _cdf_path in find_local_cdfs(DATA_DIR, inst, mode, start, end, probe=probe,
	                                                    pickle_root=PICKLE_ROOT,
	                                                    check=cdf_check(field, probe, pickle_root=PICKLE_ROOT))]


def _event_fft_paths(ev):
	"""The FFT pickles on disk that cover this event.

	The pickles hold the full spectrum and the frequency ceiling is applied
	where the rows are binned, so one pickle serves every ceiling. The export
	itself reads no pickles (prepare_export bins in the workers); this is for
	the scripts that do.
	"""
	return [fft_path for fft_path in _window_fft_paths(ev.field, ev.probe, ev.start, ev.end)
	        if os.path.exists(fft_path)]


def export_event(settings, ev, log=print, binned=None, cancelled=None):
	"""Write and draw one event whose FFTs prepare_export has computed and
	binned: ffts.csv when settings.csv, graph.png when settings.graph (f_ce is
	read only for the graph). binned: that call's BinnedFfts (default: the last
	one). Returns the event's outcome: WRITTEN, WRITTEN_NO_FCE or NO_FFT_ROWS
	(in which case nothing is written), or DISCARDED. Files of an event run
	again are overwritten; nothing else is touched.

	Each file is written as a .partial and moved into place once the event is
	complete. cancelled: optional callable checked after each file; once true,
	the event's partials are deleted (its old files, if any, stay) and this
	returns DISCARDED. Without it (the census) an event is always finished."""
	plotter = ShortIntervalPlotter(data_dir=DATA_DIR, pickle_root=PICKLE_ROOT)
	tag = f'MMS{ev.probe} {ev.field} {label_ts(ev.start)}'
	binned = prepared_ffts(binned).get(ev.field, ev.probe, ev.start, ev.end)
	if binned is None:
		log(f'  {tag}: {NO_FFT_ROWS}')
		return NO_FFT_ROWS
	out_dir = event_dir(settings.top_dir, ev)
	os.makedirs(out_dir, exist_ok=True)
	# vmi/vma are DISPLAY limits, so the CSV cannot use them to tell an empty
	# cell from a real one -- it is handed the field instead.
	mean_g, time_bins, _channel_edges, _bins, n_chan, _vmin, _vmax, _display_dt = binned
	stop = cancelled or (lambda: False)
	staged = []                        # [(partial path, final path)]
	try:
		if settings.csv:
			final_path = os.path.join(out_dir, CSV_NAME)
			staged.append((_partial(final_path), final_path))
			write_event_csv(staged[-1][0], ev.start, time_bins, mean_g, ev.field, n_chan, settings.layout)
		fce = None
		if settings.graph and not stop():
			if settings.fce:
				fce = collect_fce(DATA_DIR, PICKLE_ROOT, ev.start, ev.end, probe=ev.probe, download=False)
			final_path = os.path.join(out_dir, PNG_NAME)
			staged.append((_partial(final_path), final_path))
			draw_event_png(staged[-1][0], plotter, ev, binned, fce)
		if stop():
			_drop_partials([partial_path for partial_path, _final_path in staged])
			log(f'  {tag}: {DISCARDED}')
			return DISCARDED
		_commit_partials(staged)
	except BaseException:
		_drop_partials([partial_path for partial_path, _final_path in staged])
		raise
	# fce is (times_ns, fce_hz); no times means the event had no FGM samples.
	outcome = WRITTEN_NO_FCE if settings.graph and settings.fce and fce[0].size == 0 else WRITTEN
	log(f'  {tag}: {outcome} -> {out_dir}')
	return outcome


@dataclass
class ExportResult:
	"""What run_export did. outcomes: {event: outcome} of every event it finished, DISCARDED ones left out;
	images: [(plan, path or None)] of every event image it finished; discarded: the events and image plans deleted
	because the cancel came while they were being written; complete: False when a cancel stopped the Run."""
	outcomes: dict
	images: list
	discarded: list
	complete: bool


def run_export(settings, events, plans=(), probes=(), log=print, cancelled=None, progress=None, event_done=None):
	"""A whole Run: the FFTs of every event and event image, each written the moment its FFTs are complete.

	The file jobs run on one pool in time order (prepare_export's planning and binning, _bin_windows). Once every
	file of an event's window is folded in, the event's CSV and PNG are written (export_event); an event image is
	drawn once the windows of all its probes are complete (event_images.write_event_images). A window's grid is
	dropped as soon as the last artifact that reads it is written, so only the windows still waiting for files, or
	for another probe's window, are held.

	cancelled: optional callable. Once true, no further file is started and nothing more is written; the artifact
	being written when it comes is deleted, and everything written before it stays. progress: optional
	progress(files_done, n_files, n_written, n_artifacts). event_done: optional event_done(i, outcome), called as
	event i of `events` is finished (the verifier's hook)."""
	import event_images                # here, not at the top: event_images imports this module
	stop = cancelled or (lambda: False)
	_open_request_folder(settings, log)
	windows = {}
	artifacts = []                     # (event index or image plan, the window keys it reads), events first
	for i, event in enumerate(events):
		windows.setdefault((event.field, event.probe), []).append((event.start, event.end, False))
		artifacts.append((i, {(event.field, event.probe, event.start, event.end)}))
	for plan in plans:
		for field_probe, image_windows in event_images.fft_windows([plan], probes).items():
			windows.setdefault(field_probe, []).extend(image_windows)
		artifacts.append((plan, {(plan.field, probe, plan.start, plan.end) for probe in probes}))
	waiting = {}                       # window key -> indexes into artifacts still waiting for it
	readers = {}                       # window key -> how many unwritten artifacts read it
	n_missing = []                     # per artifact: how many of its windows are not complete yet
	for n, (_what, keys) in enumerate(artifacts):
		n_missing.append(len(keys))
		for key in keys:
			waiting.setdefault(key, []).append(n)
			readers[key] = readers.get(key, 0) + 1
	store = BinnedFfts()
	result = ExportResult(outcomes={}, images=[], discarded=[], complete=True)
	counts = {'files_done': 0, 'n_files': 0, 'written': 0}

	def report():
		if progress is not None:
			progress(counts['files_done'], counts['n_files'], counts['written'], len(artifacts))

	def files_progress(files_done, n_files):
		counts['files_done'], counts['n_files'] = files_done, n_files
		report()

	def write(n):
		what, keys = artifacts[n]
		if isinstance(what, int):
			event = events[what]
			outcome = export_event(settings, event, log=log, binned=store, cancelled=stop)
			if outcome == DISCARDED:
				result.discarded.append(event)
				return
			result.outcomes[event] = outcome
			if event_done is not None:
				event_done(what, outcome)
		else:
			finished = event_images.write_event_images(settings, [what], probes, cancelled=stop, log=log,
			                                           binned=store)
			if not finished:           # the cancel came while it was being drawn: deleted
				result.discarded.append(what)
				return
			result.images.extend(finished)
		counts['written'] += 1
		report()
		for key in keys:
			readers[key] -= 1
			if readers[key] == 0:
				store.drop(*key)

	def on_complete(*key):
		for n in waiting.pop(key, ()):
			n_missing[n] -= 1
			if n_missing[n] == 0 and not stop():
				write(n)

	if windows:
		log(f'Computing FFTs for {len(events)} event(s) ...')
		_bin_windows(settings, windows, store, cancelled=stop, progress=files_progress, on_complete=on_complete)
	# An image of probes that hold no window at all (none requested) reads nothing, so nothing above wrote it.
	for n, missing in enumerate(n_missing):
		if missing == 0 and not stop() and not artifacts[n][1]:
			write(n)
	result.complete = store.complete and not stop()
	return result
