"""
Data-interval manifests for one FFT request.

A request over [st, ts] draws from a set of burst CDF files. This module lists
the time intervals those files hold, merges them into bursts (physical events)
and writes them to a plain-text manifest. Interval bounds come from the file
names alone (cheap mode) or from callables the caller passes in, which read
each file's times or good segments (resolver modes).

Stdlib only: no DataFrames and no CDF I/O of its own.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from typing import Callable, Iterable, List, NamedTuple, Optional, Tuple

# Burst CDF filenames embed a 14-digit YYYYMMDDhhmmss start stamp between
# underscores, e.g. mms1_scm_brst_l2_scb_20190816095323_v2.2.1.cdf
_FNAME_RE = re.compile(r'_(\d{14})_')


class DataInterval(NamedTuple):
    start: datetime
    end: Optional[datetime]   # None when the last file's end is unknown
    path: str


class Burst(NamedTuple):
    """One physical event: the merge of intervals with no real gap between.

    ``n_files`` is how many distinct source files the burst was built from,
    the only thing about the sources the manifest reports. The paths are not
    carried: a long request's row would run to thousands of characters, and
    the manifest exists to say WHEN data was recorded and HOW MUCH went into
    each span, not to re-list a directory.

    ``recorded`` is how much of ``end - start`` actually holds the samples the
    row was built from. Once ``merge_bursts`` joins across a sub-threshold gap
    (see its ``tol``), the row spans time that holds none of them (EDP's
    quality flag drops ~2% of a burst in thousands of millisecond-scale holes),
    and ``end - start`` alone would silently claim it. In a manifest's used
    table those samples are the quality-good ones, so ``recorded`` is the good
    time and the file labels that column ``good``; in its recorded table they
    are every sample the instrument recorded, whatever the quality (see
    ``write_burst_manifest``). None means "not tracked", and readers should
    fall back to ``end - start``; use ``recorded_or_span`` rather than testing
    for None at each call site.
    """
    start: datetime
    end: datetime
    n_files: int
    recorded: Optional[timedelta] = None

    @property
    def recorded_or_span(self) -> timedelta:
        return self.recorded if self.recorded is not None else self.end - self.start


def _file_time(path: str) -> Optional[datetime]:
    """The start stamp in a burst CDF's file name, or None if it has none."""
    match = _FNAME_RE.search(os.path.basename(path))
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), '%Y%m%d%H%M%S')
    except ValueError:
        return None


def cdf_data_intervals(
    cdf_paths: Iterable[str],
    fallback_end: Optional[datetime] = None,
    bounds_resolver: Optional[Callable[[str], Tuple[Optional[datetime], Optional[datetime]]]] = None,
    segments_resolver: Optional[Callable[[str], List[Tuple[Optional[datetime], Optional[datetime]]]]] = None,
    clip_start: Optional[datetime] = None,
    clip_end: Optional[datetime] = None,
    min_run: Optional[timedelta] = None,
    run_gap: timedelta = timedelta(0),
) -> list[DataInterval]:
    """Build (start, end, path) intervals for a request's CDF list.

    Each interval spans only recorded, used data:

    * ``start`` is the true first recorded sample E_start(file) (resolver mode)
      or the filename timestamp T(file) (cheap mode).
    * ``end`` is ``min(E(file), start(next))``: the true data end E(file), cut
      over at the next file's TRUE start (bounds mode). Contiguous burst files
      then tile with no dropped data; an overlap (E > start(next)) goes to the
      next file, as in ``_compute_file_ffts``, whose windows stop at the next
      file's start; a real inter-burst gap (E < start(next)) ends at the data
      end E(file), so no part of an interval ever covers a no-data span. (The
      whole-second filename stamp would discard up to ~1 s of real data per
      seam.)
    * ``clip_start`` / ``clip_end`` trim every interval to the requested
      calculation window (e.g. the request's [st, ts]); intervals left empty by
      the trim are dropped. This removes any leading/trailing span that is
      recorded-but-unused (e.g. the anchor file's data before ``st``) so the
      manifest's coverage equals the requested-and-recorded data, with internal
      no-data gaps appearing only *between* intervals, never inside one.

    Accuracy modes:

    * ``bounds_resolver=None`` (cheap: no files opened): ``end`` falls back to
      T(next), which is only an UPPER BOUND on E(file). This does NOT guarantee
      gap-free intervals; use it for an instant first pass only.
    * ``bounds_resolver=fn``: ``fn(path) -> (start, end)`` reads the file's own
      Epoch array (e.g. ``ffttest.cdf_time_bounds``, first/last record only) to
      give the TRUE recorded bounds. Required for the gap-free guarantee above;
      only two records are read per file.
    * ``segments_resolver=fn``: ``fn(path) -> [(start, end), ...]``, one pair
      per contiguous span of data actually USED within that file (e.g.
      ``ffttest._scm_good_segments``: quality-good sample runs). Takes
      precedence over ``bounds_resolver`` when given. Each returned pair
      becomes its own row, so a gap INSIDE a single file (data physically
      recorded but not used, e.g. quality-flagged bad) shows up as a real gap
      in the manifest too, not just gaps *between* files. A path whose
      resolved segment list is empty contributes nothing (the whole file is
      unused). A segment with ``start is None`` is dropped (unresolvable).
      Segments are NOT cut at the next file's start, the way whole-file
      bounds are: every row is a file's own good data, so two overlapping
      files' rows overlap and ``merge_bursts`` takes their union, counting
      shared time once. Cutting at the next row's start (whichever file
      that row came from) would lose good data at an overlapping seam:
      where the newer file's first segment begins before the older file's
      last one, the newer segment would be cut to milliseconds while the
      older one ends with its file, so the newer file's good data after
      that end would be in no interval and the event would split in two.
    * ``min_run`` (segments mode only): segments that belong to a run spanning
      less than ``min_run`` are dropped before anything else -- see
      ``drop_short_runs``, which ``run_gap`` is passed to. None keeps every
      segment.
    """
    if segments_resolver is not None:
        rows = []  # (start, end_or_None, path)
        for cdf_path in cdf_paths:
            for row_start, row_end in segments_resolver(cdf_path):
                if row_start is None:
                    continue
                rows.append((row_start, row_end, cdf_path))
        rows.sort(key=lambda r: r[0])
        if min_run is not None:
            rows = drop_short_runs(rows, min_run, run_gap)
    else:
        stamped = []
        for cdf_path in cdf_paths:
            name_time = _file_time(cdf_path)
            if name_time is not None:
                stamped.append((name_time, cdf_path))
        stamped.sort()

        # Resolve each file's bounds first so the cutover can use the next
        # file's *true* start. Cheap mode keeps the filename stamp (start) and
        # leaves the end unknown (None) -> filled below from the next start.
        rows = []  # (start, end_or_None, path)
        for name_time, cdf_path in stamped:
            if bounds_resolver is not None:
                row_start, row_end = bounds_resolver(cdf_path)
                rows.append((row_start if row_start is not None else name_time, row_end, cdf_path))
            else:
                rows.append((name_time, None, cdf_path))
        rows.sort(key=lambda r: r[0])

    intervals = []
    for i, (start, row_end, cdf_path) in enumerate(rows):
        next_start = rows[i + 1][0] if i + 1 < len(rows) else None
        if row_end is None:
            # cheap mode: end is the next file's start (an upper bound), or fallback.
            end = next_start if next_start is not None else fallback_end
        elif segments_resolver is not None:
            # A segment is its file's own good data, kept whole: an overlap
            # with another file's segment is joined, not cut (see above).
            end = row_end
        elif next_start is not None:
            # Cut over at the next file's TRUE start: contiguous files tile with
            # no dropped data; an overlap (row_end > next_start) goes to the next
            # file; a real gap (row_end < next_start) ends at the data end.
            end = min(row_end, next_start)
        else:
            end = row_end

        # Trim to the requested window: no leading/trailing recorded-but-unused
        # span. Intervals that fall entirely outside the window collapse and drop.
        if clip_start is not None and start is not None and start < clip_start:
            start = clip_start
        if clip_end is not None and (end is None or end > clip_end):
            end = clip_end
        if start is not None and end is not None and start >= end:
            continue

        intervals.append(DataInterval(start, end, cdf_path))
    return intervals


def drop_short_runs(rows: List[tuple], min_run: timedelta, run_gap: timedelta) -> List[tuple]:
    """Keep the rows whose run spans at least ``min_run``; drop the rest.

    ``rows`` are ``(start, end, ...)`` tuples sorted by start, each one stretch
    of contiguous good samples (one per sidecar run). A run is a chain of rows,
    each starting no later than ``run_gap`` after the chain's running end, so a
    run that a file boundary cuts in two, or that two overlapping files both
    hold, is judged whole -- the same threshold inside a file and across a
    seam. A chain holding a row with no end is kept: its length is unknown.

    Callers pass the sample-count rule as a span: a run of n samples spans
    n - 1 sample periods (``ffttest.good_run_rule``). Rows come back in their
    order, unchanged.
    """
    kept: List[tuple] = []
    chain: List[tuple] = []
    chain_end = None

    def close():
        if chain and (chain_end is None or chain_end - chain[0][0] >= min_run):
            kept.extend(chain)

    for row in rows:
        start, end = row[0], row[1]
        if chain and (chain_end is None or start <= chain_end + run_gap):
            chain.append(row)
            chain_end = None if (chain_end is None or end is None) else max(chain_end, end)
        else:
            close()
            chain, chain_end = [row], end
    close()
    return kept


def merge_bursts(intervals: Iterable[DataInterval],
                 tol: timedelta = timedelta(0)) -> List[Burst]:
    """Merge per-file intervals into contiguous bursts: one Burst per recording.

    Time-sorted intervals join into the same burst when the next one starts at
    or before the running end plus ``tol``, i.e. they overlap OR are within
    ``tol`` of touching. Set ``tol`` to a couple of sample periods so the normal
    seam between burst files (the next file starts exactly one sample after the
    previous ends) merges, while a real inter-burst gap (seconds to minutes)
    starts a new burst. With ``tol=0`` only true overlap/touch merges.

    Requires true bounds (build the intervals with a ``bounds_resolver``); cheap
    filename-only ends are upper bounds and will not merge correctly. Intervals
    with a missing start/end are skipped.
    """
    bounded = sorted((interval for interval in intervals
                      if interval.start is not None and interval.end is not None),
                     key=lambda interval: interval.start)
    bursts: List[Burst] = []
    paths_per_burst: List[set] = []          # distinct source paths per burst, for the count
    for interval in bounded:
        if bursts and interval.start <= bursts[-1].end + tol:
            burst = bursts[-1]
            paths_per_burst[-1].add(interval.path)
            # `recorded` accumulates each merged interval's own length, so it
            # counts only real samples; the gap that was just bridged is in
            # (end - start) but not here. Overlapping intervals are clamped to
            # the part past the running end so shared time is not counted twice.
            new_end = max(burst.end, interval.end)
            gained = new_end - burst.end if interval.start < burst.end else interval.end - interval.start
            bursts[-1] = Burst(burst.start, new_end, len(paths_per_burst[-1]),
                               burst.recorded_or_span + max(gained, timedelta(0)))
        else:
            paths_per_burst.append({interval.path})
            bursts.append(Burst(interval.start, interval.end, 1, interval.end - interval.start))
    return bursts


# The two tables a manifest holds, one for used (good) segments and one for
# recorded segments: table name -> (its seconds column, what its rows are). Each
# table opens with a '# table<TAB>name<TAB>what' line so a reader can tell them
# apart; like every header line it starts with '#', so a reader that skips
# comments skips it too.
USED_TABLE = 'used'
RECORDED_TABLE = 'recorded'
_TABLES = {
    USED_TABLE: ('good', 'quality-good segments: the data the FFTs are computed from'),
    RECORDED_TABLE: ('recorded', 'where the instrument recorded, whatever the quality'),
}


def _write_table(fh, table: str, bursts: Iterable[Burst]) -> None:
    column, what = _TABLES[table]
    fh.write(f'# table\t{table}\t{what}\n')
    fh.write(f'# start\tend\tevent\t{column}\tn_files\n')
    for burst in bursts:
        fh.write(f'{burst.start.isoformat(sep=" ")}\t{burst.end.isoformat(sep=" ")}\t'
                 f'{(burst.end - burst.start).total_seconds():.3f}\t'
                 f'{burst.recorded_or_span.total_seconds():.3f}\t{burst.n_files}\n')


def write_burst_manifest(out_path: str, bursts: Iterable[Burst],
                         event_gap: Optional[timedelta] = None,
                         corrupted: Optional[Iterable[str]] = None,
                         recorded: Optional[Iterable[Burst]] = None) -> str:
    """Write a manifest: the used table (``bursts``), then the recorded table
    (``recorded``) when given, each row
    ``start<TAB>end<TAB>event<TAB>seconds<TAB>n_files``.

    Two tables because two different things are worth seeing: where
    good-quality data was used, and where the instrument recorded at all. They
    differ at the edges and inside the bursts: SCM flags the first and last 2 s
    of every burst, and EDP flags thousands of millisecond dropouts. The used
    table's rows are built from good runs and its seconds column is ``good``;
    the recorded table's rows are built from every recorded sample and its
    column is ``recorded``. Both group at the same ``event_gap``.

    ``event`` is ``end - start``: how long the physical event lasted. The
    seconds column is how much of that actually holds the table's samples (see
    ``Burst``). In the used table they are equal for SCM, whose quality flag does
    not chatter inside a burst; for EDP ``good`` runs ~2% lower and the difference
    is the dropouts the row was merged across.

    ``event_gap``, when given, is written into a leading comment naming the
    threshold ``merge_bursts`` used. Without it a reader cannot tell whether
    the gap between two rows is a real boundary or merely wider than the
    threshold, which makes every row ambiguous.

    One row per contiguous burst, carrying start AND end (so the gap between
    consecutive rows can be read straight off the page) AND the duration (so
    "how long was this burst" needs no arithmetic).
    ``write_burst_manifest_readable`` below writes a duration-only view for
    callers that ask for one.

    Timestamps use a space separator rather than ISO's ``T``: these files are
    read by a person first, and ``read_burst_manifest`` parses either.

    ``n_files`` is the count of distinct source files that went into that span,
    and is the only source information written (see ``Burst`` for why the
    paths themselves are not). Plain text (not a pickle), safe to write from any
    platform. Returns out_path.

    ``corrupted``, when given, is written as a trailing ``# corrupted`` section:
    the files that failed to download intact enough times to be given up on. A
    row in this manifest says data IS here; without this section a file that
    never arrived is indistinguishable from data that was never taken, and the
    record of what is missing dies with the deleted file. Written as comments so
    every reader, ``read_burst_manifest`` included, skips it.
    """
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    with open(out_path, 'w') as fh:
        if event_gap is not None:
            fh.write(f'# merged at event_gap = {event_gap.total_seconds():g} s; '
                     f'durations in seconds\n')
        else:
            fh.write('# durations in seconds\n')
        _write_table(fh, USED_TABLE, bursts)
        if recorded is not None:
            _write_table(fh, RECORDED_TABLE, recorded)
        names = sorted(set(corrupted or ()))
        if names:
            fh.write(f'# corrupted: {len(names)} file(s) never downloaded intact, '
                     f'so their data is absent from the rows above\n')
            for name in names:
                fh.write(f'# corrupted\t{name}\n')
    return out_path


def write_burst_manifest_readable(out_path: str, bursts: Iterable[Burst]) -> str:
    """Write bursts human-readably: one row per contiguous burst as
    ``start<TAB>duration<TAB>duration_seconds<TAB>n_files``.

    Companion to ``write_burst_manifest`` for eyeballing a run's coverage:
    each interval as its start time plus how long it lasted, rather than
    start and end. ``duration`` is ``H:MM:SS(.ffffff)`` (the ``timedelta`` str
    form); ``duration_seconds`` repeats it as a plain float for quick
    summing/sorting, and ``n_files`` carries the same count the main manifest
    reports. Returns out_path.
    """
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    with open(out_path, 'w') as fh:
        fh.write('# start\tduration\tduration_seconds\tn_files\n')
        for burst in bursts:
            duration = burst.end - burst.start
            fh.write(f'{burst.start.isoformat(sep=" ")}\t{duration}\t'
                     f'{duration.total_seconds():.3f}\t{burst.n_files}\n')
    return out_path


def read_corrupted_names(path: str) -> List[str]:
    """The basenames in a manifest's trailing ``# corrupted`` section, in file
    order, or ``[]`` when it has none or cannot be read.

    The counterpart to ``write_burst_manifest``'s ``corrupted`` argument. Kept
    separate from ``read_burst_manifest`` so a caller that only wants coverage
    is unaffected.
    """
    names = []
    try:
        with open(path) as fh:
            for line in fh:
                parts = line.rstrip('\n').split('\t')
                if len(parts) == 2 and parts[0] == '# corrupted':
                    names.append(parts[1])
    except OSError:
        return []
    return names


def read_burst_manifest(path: str, table: str = USED_TABLE) -> List[Burst]:
    """Parse one table of a burst manifest (as written by
    ``write_burst_manifest``) back into ``Burst`` objects: the inverse of that
    writer. ``table`` is ``'used'`` (the default, and the only table of a
    one-table file) or ``'recorded'``; a file without that table gives [].

    Lets the duration-only view (``write_burst_manifest_readable``) be built
    from an already-written manifest without recomputing intervals. Blank
    lines and ``#`` header/comment lines are skipped; a ``# table`` line
    switches which table the rows below it belong to.

    Reads every manifest shape, so files of earlier format versions still on
    disk parse alongside current ones:

    * v5 and later (current): two tables, each
      ``start end event seconds n_files``.
    * v4: ``start end event recorded n_files``: count is the 5th column;
      ``recorded`` (the good time) is kept, ``event`` is derived and
      ignored. Its rows are the used table: they were built from good runs.
    * v3: ``start end duration_s n_files``: count is the 4th column;
      ``recorded`` comes back None (that format did not track it).
    * v1/v2: ``start end n_files``: count is the 3rd column.

    Discriminated on column count, not on the header, so a headerless fragment
    still round-trips. A row missing its count entirely (or carrying a
    non-numeric one) yields a burst with a count of 0.
    """
    bursts: List[Burst] = []
    current_table = USED_TABLE    # rows before any '# table' line: one-table (pre-v5) files
    with open(path) as fh:
        for line in fh:
            line = line.rstrip('\n')
            if line.startswith('# table\t'):
                current_table = line.split('\t')[1]
                continue
            if not line or line.startswith('#') or current_table != table:
                continue
            parts = line.split('\t')
            if len(parts) < 2:
                continue
            start = datetime.fromisoformat(parts[0])
            end = datetime.fromisoformat(parts[1])
            # 5+ -> v4 (event[2], recorded[3], count[4]); 4 -> v3 (count[3]);
            # 3 -> v1/v2 (count[2]).
            count_col = 4 if len(parts) > 4 else (3 if len(parts) > 3 else 2)
            try:
                n_files = int(parts[count_col]) if len(parts) > count_col else 0
            except ValueError:
                n_files = 0
            recorded = None
            if len(parts) > 4:
                try:
                    recorded = timedelta(seconds=float(parts[3]))
                except ValueError:
                    recorded = None
            bursts.append(Burst(start, end, n_files, recorded))
    return bursts


# The manifest format version, part of every manifest's file name. A bump gives
# each request a new path, so a file written under an earlier version is never
# read as current; the mtime check in write_request_manifest only sees new CDFs,
# not a change of format or logic. Needed whenever the manifest's shape or
# content changes, including a change to how cdf_data_intervals or merge_bursts
# build the rows.
MANIFEST_VERSION = 7


def write_request_manifest(
    manifest_root: str,
    cdf_paths: Iterable[str],
    key: str,
    inst: str,
    mode: str,
    probe: int,
    pad: float,
    st: datetime,
    ts: datetime,
    fallback_end: Optional[datetime] = None,
    bounds_resolver: Optional[Callable[[str], Tuple[Optional[datetime], Optional[datetime]]]] = None,
    segments_resolver: Optional[Callable[[str], List[Tuple[Optional[datetime], Optional[datetime]]]]] = None,
    tol: timedelta = timedelta(0),
    corrupted: Optional[Iterable[str]] = None,
    recorded_resolver: Optional[Callable[[str], List[Tuple[Optional[datetime], Optional[datetime]]]]] = None,
    min_run: Optional[timedelta] = None,
    run_gap: timedelta = timedelta(0),
) -> str:
    """Compute + write the burst manifest for one FFT request -- UNLESS an
    up-to-date one already exists, in which case this is a no-op that just
    returns the existing path. The FFT paths (long-interval ``gen_fft`` and
    short-interval ``ShortIntervalPlotter``) call it once per request, so a
    manifest always exists, in the same place, in the same shape.

    Nested by probe and field (``inst``/``mode``) so requests for different
    fields or probes never collide on disk. The filename is STABLE for a
    given (key, st, ts, pad, MANIFEST_VERSION), with no per-call timestamp, so
    re-running the same request is a cheap no-op unless one of:

    * MANIFEST_VERSION changed -- see its own comment. A version bump is a
      new filename, so this never confuses an old-format file for current.
    * new data landed on disk for this range since the existing manifest
      was written. Detected cheaply via mtime: if any path in `cdf_paths`
      (whatever THIS call's caller just discovered) is newer than the
      existing manifest file, something was added/changed since, so this
      recomputes. A freshly downloaded CDF always has a fresh mtime, so
      this needs no content diffing or stored file-list comparison.

    ``segments_resolver``, when given, takes precedence over
    ``bounds_resolver`` (see ``cdf_data_intervals``), so the manifest can
    report sub-file gaps (e.g. quality-bad spans) instead of only gaps
    between files.

    ``recorded_resolver`` is the same kind of callable for the recorded table:
    every run of recorded samples in a file, whatever their quality. Its rows
    are clipped and grouped exactly as the used table's are. Without it the
    recorded table is written only when no quality filter was applied
    (``segments_resolver`` None: whole-file bounds, where what was used IS what
    was recorded); otherwise the file has the used table alone.

    ``min_run`` / ``run_gap`` go to the used table's ``cdf_data_intervals``
    only: a run too short to count is no part of an event, but the recorded
    table reports where the instrument recorded, whatever came of it.

    This is the cached copy, and the version in the filename is what keeps it
    safe -- see MANIFEST_VERSION. A caller that also wants a per-run copy
    (e.g. a batch bundle filed by request) copies the returned path rather
    than writing here twice: a batch snapshot has nothing to be stale against,
    so it carries no version.

    Path: ``{manifest_root}/mms/{probe}/{inst}/{mode}/intervals/
    {key}_{st}_{ts}_pad{pad:g}_v{MANIFEST_VERSION}.txt``
    """
    cdf_paths = list(cdf_paths)
    out_dir = os.path.join(manifest_root, 'mms', str(probe), inst, mode, 'intervals')
    file_name = (f'{key}_{st:%Y%m%dT%H%M%S}_{ts:%Y%m%dT%H%M%S}_pad{pad:g}'
                 f'_v{MANIFEST_VERSION}.txt')
    out_path = os.path.join(out_dir, file_name)

    if os.path.exists(out_path):
        manifest_mtime = os.path.getmtime(out_path)
        newest_cdf_mtime = max(
            (os.path.getmtime(cdf_path) for cdf_path in cdf_paths if os.path.exists(cdf_path)),
            default=0.0,
        )
        if newest_cdf_mtime <= manifest_mtime:
            return out_path

    intervals = cdf_data_intervals(cdf_paths, fallback_end=fallback_end,
                                   bounds_resolver=bounds_resolver, segments_resolver=segments_resolver,
                                   clip_start=st, clip_end=ts, min_run=min_run, run_gap=run_gap)
    bursts = merge_bursts(intervals, tol=tol)
    if recorded_resolver is not None:
        recorded = merge_bursts(cdf_data_intervals(cdf_paths, fallback_end=fallback_end,
                                                   segments_resolver=recorded_resolver,
                                                   clip_start=st, clip_end=ts), tol=tol)
    elif segments_resolver is None:
        recorded = bursts
    else:
        recorded = None
    # tol IS the event gap -- pass it on so the file names the threshold it was
    # merged at rather than leaving the reader to guess.
    return write_burst_manifest(out_path, bursts, event_gap=tol, corrupted=corrupted, recorded=recorded)
