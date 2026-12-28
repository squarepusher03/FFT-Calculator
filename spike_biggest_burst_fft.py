"""
Stacked FFT spectrograms of the SCM |B| and/or EDP |E| field, as one PDF.

An older plotting script. The app's event export imports field_spec from it,
and plot_biggest_spikes imports find_whistler_spike.

Set FIELDS in the config below: ['B'] (SCM magnetic), ['E'] (EDP electric, dce
mode), or ['B', 'E'] for both side by side, B in the left column and E in the
right. B's burst mode (scb 8192 Hz or schb 16384 Hz) follows ffttest's B_BURST; E
is always dce at 8192 Hz. The FFT window, Df and log bins depend only on PAD and
LPF_LIM, so they are the same for either field; only field_spec() (signal key,
units, colour range, instrument label) differs. B and E have different units, so
each column has its own LogNorm and colorbar. The f_ce overlay comes from FGM, not
from the plotted field, and is drawn on every column.

Each field column has one spectrogram row per spacecraft (first probe at the top),
sharing a time axis. The y-axis uses the log bins of make_log_bins / channelize
(the same scheme as ffttest.py) up to LPF_LIM. Each FFT point is put in one log
channel and drawn as a pcolormesh cell.

FIXED_WINDOW sets the window; with FIXED_WINDOW = None the "biggest burst" of DAY
(largest RMS of the mean-removed |field| on REF_PROBE) is used instead. Every probe
is plotted over the same window, and a probe with no data gets an empty, labelled
panel. Output PDFs are named spectro_{FIELDS}_... (spectro_B_, spectro_E_,
spectro_BE_), so different field selections never overwrite each other.

Data folders come from data_paths, so this runs on Windows or WSL/Linux.
Needs matplotlib, and openpyxl for the Excel export.
"""

from datetime import datetime, timedelta

import os
import numpy as np
import pandas as pd
import matplotlib as mpl

from ffttest import (find_cdf_files, find_data_pickles, ensure_data_pickle, gen_fft,
                     SAMPLE_RATE, field_burst, _compute_and_save_fft, _fft_pickle_path,
                     check_cdfs, cdf_check, find_local_cdfs, read_burst_data,
                     read_burst_signal, _archived_row)
from acquisition import acquire

# ---------------------------------------------------------------- config
# Data folders for this platform (Windows or WSL); see data_paths.
import data_paths
data_dir      = data_paths.DATA_DIR
pickle_root   = data_paths.PICKLE_ROOT
corrupted_log = data_paths.CORRUPTED_LOG

DAY        = datetime(2021, 2, 23)
# Optional explicit (start, end). When set, this exact window is plotted and the
# biggest-burst search is skipped; None picks DAY's largest-RMS burst file.
# The multi-day span here exercises the long-interval FFT path, not just a
# single burst.
FIXED_WINDOW = (datetime(2021, 2, 23, 11, 7, 33),
                datetime(2021, 3, 2, 11, 7, 33))
PROBES     = [1, 2, 3]
REF_PROBE  = PROBES[0]            # the probe the biggest-burst search runs on

# Fields to draw, left to right as figure columns: 'B' = SCM magnetic, 'E' = EDP
# electric (dce). One entry gives a single-column figure; two give B in the left
# column and E in the right, sharing the time axis and the f_ce overlay.
FIELDS = ['E']


def field_spec(field):
    """Per-field display settings: signal key, instrument label, RMS unit, power
    units and LogNorm range. The key's first letter selects the instrument in
    ffttest ('B' -> scm, 'E' -> edp/dce). Each field has its own colour range, so
    a two-field figure needs one norm and colorbar per column (B is nT^2/Hz, E is
    mV^2/m^2/Hz; they cannot share a scale)."""
    if field == 'B':
        return {'sig_key': 'Bz', 'inst': 'SCM/SCB', 'rms_unit': 'nT',
                'units': r'\frac{\text{nT}^2}{\text{Hz}}',
                'vmin': 1e-6, 'vmax': 1e-2}   # LogNorm power range (nT^2/Hz)
    return {'sig_key': 'Ez', 'inst': 'EDP/DCE', 'rms_unit': 'mV/m',
            'units': r'\frac{\text{mV}^2}{\text{m}^2 \cdot \text{Hz}}',
            'vmin': 1e-4, 'vmax': 1e1}        # LogNorm power range (mV^2/m^2/Hz)

PAD        = 0.25         # half-window (s); full window = 0.5 s, Df = 2 Hz
STEP       = 0.10         # window-center stride (s); 0.5 s window -> 80% overlap
LPF_LIM    = 3000         # Hz, top of the frequency range / top cell
NUM_BINS   = 40           # sets log-bin density via BIN_FACTOR (actual channel count ~30)
BIN_FACTOR = LPF_LIM ** (1 / NUM_BINS)  # ~1.22; fine log bins (ffttest scheme), not octaves
DISPLAY_DT = 0.10         # spectrogram column width (s); equal to STEP, so one FFT per
                          # column. This is the time-axis cell, not the FFT window
                          # length (2*PAD), which PAD alone sets.
# Cap on display columns. At DISPLAY_DT a week is ~6M columns x ~32 channels, and
# each of the three grids (p_sum, p_cnt, mean) would be ~1.44 GiB, with matplotlib
# needing as much again to colour them at savefig: out of memory. An 11-inch figure
# shows only a few thousand columns anyway. Past the cap the column is widened so
# the grid stays bounded; binning averages every FFT in a column, so a wider column
# just averages more FFT steps. Only the display time axis changes; the FFT window
# (2*PAD) does not. 200k columns x 32 channels keeps the grids ~150 MB and keeps
# 0.1 s columns for windows up to ~5.5 h (a week gets ~3 s columns). The cells are
# rasterized, so their count does not grow the PDF.
MAX_DISPLAY_COLS = 200_000

SAVE_DIR   = './out/fft'  # output filename is built per-window in main()

# Burst-interval manifest: gen_fft writes one row per contiguous recorded burst
# (start/end from each CDF's Epoch, clipped to the request) under
# data_paths.INTERVAL_MANIFEST. False skips the per-file Epoch reads it needs.
WRITE_MANIFEST = True

# Also write the binned FFTs to a workbook or CSVs (one sheet or file per probe;
# columns = window timestamps, rows = log-bin index) plus a bin README. See
# fft_excel_export; Excel needs openpyxl.
EXPORT_EXCEL = True
EXPORT_DIR   = SAVE_DIR    # where the export + bin README are written

# Export format. Each display time cell is a column, so a long window at fine time
# steps exceeds Excel's 16,384-column limit (a week is millions of columns). CSV
# has the same layout and no column limit, so it is the long-window fallback.
# One file per probe.
#   'auto'  -> Excel for short windows, CSV once the window exceeds CSV_OVER_MIN
#   'excel' -> always Excel
#   'csv'   -> always CSV
EXPORT_FORMAT = 'auto'
CSV_OVER_MIN  = 30         # in 'auto', windows longer than this (minutes) -> CSV

# Export layout, for both the Excel sheets and the CSVs:
#   'wide' -> bin index as rows, timestamps as columns
#   'tall' -> timestamps as rows, bin_0..bin_N as columns (much faster to write
#             when a long window has millions of time cells)
# DROP_EMPTY leaves out time cells with no data in any channel. Burst data leaves
# most of a multi-day window empty, so this is the main saving in size and write
# time, in either layout; a gap then shows as missing timestamps.
EXPORT_LAYOUT = 'wide'
DROP_EMPTY    = True

# Electron cyclotron frequency (f_ce) from the FGM background |B|. Three switches:
#   CALC_FCE   -- load FGM and compute f_ce(t). The two below need it.
#   PLOT_FCE   -- draw the f_ce curve on each spectrogram.
#   EXPORT_FCE -- add f_ce to the FFT export: MMS<p>_fce sheets in the workbook,
#                 or f_ce CSVs (needs EXPORT_EXCEL too).
# f_ce comes from FGM (the DC field) at FGM's own cadence, not the spectrogram's,
# hence its own sheet. See fce.py.
CALC_FCE   = True
PLOT_FCE   = True
EXPORT_FCE = True

# Bin edges (Hz) channelize() reads; main() fills it, as ffttest does.
bins = []


# ---------------------------------------------------------------- log-binning (same scheme as ffttest)
def make_log_bins(freqs, period):
    """Log-spaced channel edges (int Hz) from the sorted FFT frequencies.

    Walks down from the top frequency, dividing the index by BIN_FACTOR each step,
    so neighbouring edges are about BIN_FACTOR apart. It stops when the frequency
    falls below 1/period (Df) or the index reaches 0; freqs[0] is always the lowest
    edge."""
    index = len(freqs) - 1
    resolution_hz = 1 / period

    edges = list()
    while freqs[index] >= resolution_hz and index > 0:
        edges.append(int(freqs[index]))
        index = int(index // BIN_FACTOR)

    edges.append(int(freqs[0]))
    edges.reverse()
    return edges


def channelize(x):
    """Index of the log channel holding frequency x (Hz): 0 when x == bins[0],
    i when bins[i-1] < x <= bins[i]. Prints and returns None for x outside the bins."""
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


# ---------------------------------------------------------------- display grid sizing
def effective_display_dt(st, ts):
    """Time-cell width (s) used for the plotted grid.

    DISPLAY_DT (== STEP) is the finest column: one FFT per column. A long span
    would have too many columns for memory and for the figure (a week at 0.1 s is
    ~6M), so the column is widened until there are at most MAX_DISPLAY_COLS.
    Binning averages every FFT in a column, so a wider column just averages more of
    them. Short spans keep DISPLAY_DT. The FFT window length (2*PAD) is not
    affected."""
    span_s = (ts - st).total_seconds()
    if span_s <= 0:
        return DISPLAY_DT
    return max(DISPLAY_DT, span_s / MAX_DISPLAY_COLS)


def downsample_matrix(mtx, dt_target, vmin):
    """Average a full-resolution (t_bins, mean, p_cnt) grid into wider time cells
    of dt_target seconds for plotting, without recomputing any FFTs.

    The export writes the full-resolution grid; only the plot uses this coarser
    copy (see MAX_DISPLAY_COLS). Power and counts are summed over the full columns
    that fall in each wide column, so a plotted cell is the mean power of every FFT
    inside it, the same average the binning makes. The sums go one channel at a
    time, so the only temporary is one column, never a second full grid. Empty
    wide cells get vmin.

    Returns the input unchanged when no widening is needed (dt_target is no wider
    than the grid's own columns), and None for a missing probe (mtx None)."""
    if mtx is None:
        return None
    t_bins, mean, p_cnt = mtx
    n_full, n_chan = mean.shape
    full_dt = t_bins[1] - t_bins[0]
    if dt_target <= full_dt * (1 + 1e-9):
        return mtx

    # Each full column's centre decides which wide column it goes in. The +0.5 moves
    # from a column's left edge to its centre.
    centers = (np.arange(n_full) + 0.5) * full_dt
    wide_col = np.floor(centers / dt_target + 1e-9).astype(int)
    n_wide = int(wide_col[-1]) + 1

    new_sum = np.zeros((n_wide, n_chan))
    new_cnt = np.zeros((n_wide, n_chan))
    for channel in range(n_chan):
        col_cnt = p_cnt[:, channel].astype(float)
        col_sum = mean[:, channel] * col_cnt    # empty cells have count 0, so add nothing
        new_sum[:, channel] = np.bincount(wide_col, weights=col_sum, minlength=n_wide)
        new_cnt[:, channel] = np.bincount(wide_col, weights=col_cnt, minlength=n_wide)

    new_mean = np.full((n_wide, n_chan), vmin)
    has_data = new_cnt > 0
    new_mean[has_data] = new_sum[has_data] / new_cnt[has_data]
    t_bins_new = np.arange(n_wide + 1) * dt_target
    return t_bins_new, new_mean, new_cnt.astype(np.int64)


# ---------------------------------------------------------------- burst selection
def ensure_range_pickles(probe, key, start, end, download=True):
    """Sorted [(time, cdf_path)] of the probe's local burst CDFs covering [start, end).

    Despite the name, no pickles are made: the CDFs are read directly. This
    validates them (ffttest.cdf_check deletes and logs one that cannot be read)
    and returns the ones that passed (ffttest.find_local_cdfs).

    download=False skips find_cdf_files' network lookup. Callers that have
    already downloaded everything (main's acquisition phase, plot_biggest_spikes'
    download pass) set it, so this never makes a network call of its own."""
    instrument, mode = field_burst('B' if key[0] == 'B' else 'E')[:2]   # B: scb or schb
    # pickle_root is where cdf_check counts failed checks, so a bad file counts
    # toward the limit of downloads per file.
    check = cdf_check(key, probe, pickle_root=pickle_root, corrupted_log=corrupted_log)
    find_cdf_files(data_dir, instrument, mode, start, end, probe=probe, download=download, check=check)
    return find_local_cdfs(data_dir, instrument, mode, start, end, probe=probe, pickle_root=pickle_root,
                           check=check)


def ensure_day_pickles(probe, key, day, download=True):
    """Sorted [(time, cdf_path)] of the probe's local burst CDFs for `day` -- see ensure_range_pickles."""
    return ensure_range_pickles(probe, key, day, day + timedelta(days=1), download=download)


def segment_rms(pkl_path, key):
    """RMS of one burst file's mean-removed |field|. pkl_path is a burst CDF path
    (a data pickle also works)."""
    archived = _archived_row(pkl_path, key, signal=True)
    if archived is not None:
        # The archive stores |field| with the squares added in z, y, x order (the
        # FFT's order), not x, y, z as below. That differs by at most 1 ulp per
        # sample, ~1e-7 relative in the RMS: too small to change which file wins.
        magnitude = archived.signal
        if magnitude.size == 0:
            return 0.0
    else:
        df = read_burst_data(pkl_path, key)
        if df.empty:
            return 0.0
        field = key[0]
        magnitude = np.sqrt(df[field + 'x'].values ** 2 + df[field + 'y'].values ** 2 + df[field + 'z'].values ** 2)
    magnitude = magnitude - magnitude.mean()
    return float(np.sqrt(np.mean(magnitude ** 2)))


def find_biggest_burst(probe, key, day, spec):
    """Return (start_dt, end_dt, rms) for the burst file of `day` on `probe` with the
    highest |field| RMS; start and end are that file's first and last good sample."""
    day_cdfs = ensure_day_pickles(probe, key, day, download=False)   # acquired up front in main()
    if not day_cdfs:
        raise FileNotFoundError(f'No {spec["inst"]} burst files for MMS{probe} on {day:%Y-%m-%d}.')

    scored = [(segment_rms(cdf_path, key), file_time, cdf_path) for file_time, cdf_path in day_cdfs]
    rms, file_time, cdf_path = max(scored, key=lambda entry: entry[0])

    times_ns, _magnitude = read_burst_signal(cdf_path, key)   # the archive's row when it holds the file
    burst_start = pd.Timestamp(int(times_ns.min())).to_pydatetime()
    burst_end = pd.Timestamp(int(times_ns.max())).to_pydatetime()
    print(f'Biggest burst (MMS{probe}): {burst_start:%H:%M:%S}-{burst_end:%H:%M:%S}  '
          f'RMS|{key[0]}|={rms:.3g} {spec["rms_unit"]}')
    return burst_start, burst_end, rms


def find_whistler_spike(probe, key, start, end, spec, band=(150, 500), pad=0.25, step=0.05,
                        window_s=10.0, lpf_lim=1000, download=True):
    """Return (start_dt, end_dt, band_power) of the `window_s`-second window in
    [start, end] with the highest total FFT power in `band` (Hz), where
    whistler-mode tones usually appear (~150-500 Hz).

    The window slides one FFT step at a time within each burst file; [start, end]
    may be a few seconds or more than a week. Unlike find_biggest_burst (broadband
    RMS of the time series), this scores FFT power in the band only, so the window
    sits where the spectrogram lights up in that band, not where the field is
    noisiest overall. A window never spans two files.

    FFTs are computed per file at the given pad and step, into the same pickle
    layout gen_fft uses; a pickle that already exists is read instead. lpf_lim is
    not used: the pickles hold the full spectrum.

    download=False is passed on to ensure_range_pickles, for callers that have
    already downloaded everything (plot_biggest_spikes).
    """
    instrument, mode, sample_rate = field_burst('B' if key[0] == 'B' else 'E')   # B: scb or schb; E never follows it
    n_expected = int(sample_rate * pad * 2)
    Df = 1 / (pad * 2)

    range_cdfs = ensure_range_pickles(probe, key, start, end, download=download)
    if not range_cdfs:
        raise FileNotFoundError(
            f'No {spec["inst"]} burst files for MMS{probe} in {start:%Y-%m-%d %H:%M:%S}'
            f'-{end:%Y-%m-%d %H:%M:%S}.'
        )

    start_ns = np.datetime64(start, 'ns')
    end_ns   = np.datetime64(end, 'ns')

    best = None  # (band_power_sum, start_dt, end_dt)
    for i, (file_time, cdf_path) in enumerate(range_cdfs):
        # The next file lets the FFT windows at this file's end borrow samples across the seam.
        next_path      = range_cdfs[i + 1][1] if i + 1 < len(range_cdfs) else None
        next_file_time = range_cdfs[i + 1][0] if i + 1 < len(range_cdfs) else None

        fft_path = _fft_pickle_path(pickle_root, instrument, mode, pad, file_time, probe=probe, step=step)
        fft_path = _compute_and_save_fft(
            (cdf_path, next_path, file_time, next_file_time, fft_path),
            key, instrument, mode, sample_rate, pad, n_expected, Df, step,
        )
        if not fft_path:
            continue

        fft_rows = pd.read_pickle(fft_path)
        # Clip to the requested range, so a short request searches only its own
        # stretch, not the rest of the file it falls in.
        fft_rows = fft_rows[(fft_rows['time'] >= start_ns) & (fft_rows['time'] <= end_ns)]
        band_rows = fft_rows[(fft_rows['frequency'] >= band[0]) & (fft_rows['frequency'] <= band[1])]
        if band_rows.empty:
            continue

        # One value per FFT time step: total power inside the band.
        band_power_by_time = band_rows.groupby('time')['power'].sum().sort_index()
        times = band_power_by_time.index.values
        power = band_power_by_time.values

        n_window_steps = max(1, int(round(window_s / step)))
        n_window_steps = min(n_window_steps, len(power))

        # Sum over every run of n_window_steps consecutive FFT steps, from a cumulative sum.
        cumulative = np.concatenate(([0.0], np.cumsum(power)))
        window_sums = cumulative[n_window_steps:] - cumulative[:-n_window_steps]
        best_step = int(np.argmax(window_sums))

        win_start = pd.Timestamp(times[best_step]).to_pydatetime()
        win_end   = pd.Timestamp(times[min(best_step + n_window_steps - 1, len(times) - 1)]).to_pydatetime()
        win_power = float(window_sums[best_step])

        if best is None or win_power > best[0]:
            best = (win_power, win_start, win_end)

    if best is None:
        raise FileNotFoundError(
            f'No FFT power found in the {band[0]}-{band[1]} Hz band for MMS{probe} in '
            f'{start:%Y-%m-%d %H:%M:%S}-{end:%Y-%m-%d %H:%M:%S}.'
        )

    band_power, spike_start, spike_end = best
    print(f'Whistler-band spike (MMS{probe}): {spike_start:%Y-%m-%d %H:%M:%S}-{spike_end:%Y-%m-%d %H:%M:%S}  '
          f'{band[0]}-{band[1]} Hz power sum={band_power:.3g}')
    return spike_start, spike_end, band_power


# ---------------------------------------------------------------- per-probe spectrogram
def stream_probe_matrix(probe, key, st, ts, n_chan, vmin):
    """Bin a probe's FFTs, as gen_fft yields them, into the (time x channel) grid the
    plot draws.

    gen_fft yields one DataFrame per burst file; each is added into the grid and
    dropped, so peak memory is one file's FFT rows plus the grid, whatever the
    length of [st, ts].

    Returns (t_bins, mean, p_cnt), or None when the probe has no data in the window:
      t_bins  - (n_time+1,) display-column edges in seconds since `st`
      mean    - (n_time, n_chan) mean power per cell; empty cells = vmin
      p_cnt   - (n_time, n_chan) FFT-point count per cell (0 => no data there)
    The plot (draw_probe) and the export both use this one grid, so they agree.

    The time grid starts at `st` and is sized from the window length, not from the
    data, because the data's extent is not known until the last file is read; the
    x-axis is labelled in time since st. Gaps in the window, including any stretch
    at either end the data does not reach, are drawn as the vmin background.
    """
    span_s = (ts - st).total_seconds()
    dt = DISPLAY_DT   # full-resolution grid (one column per FFT step) for the export; the
                      # plot draws a downsampled copy (see downsample_matrix)
    n_time = int(np.floor(span_s / dt + 1e-9)) + 1
    if n_time < 1:
        return None

    st_ns = np.datetime64(st, 'ns').astype(np.int64)
    p_sum = np.zeros((n_time, n_chan), dtype=np.float64)
    p_cnt = np.zeros((n_time, n_chan), dtype=np.int64)
    saw_data = False

    try:
        file_frames = gen_fft(data_dir, pickle_root, key, PAD, st, ts, LPF_LIM,
                              corrupted_log=corrupted_log, step=STEP, probe=probe,
                              write_manifest=WRITE_MANIFEST, manifest_dir=data_paths.INTERVAL_MANIFEST,
                              download=False)       # acquired up front in main()
    except FileNotFoundError:
        return None

    for fft_rows in file_frames:
        if fft_rows.empty:
            continue
        # DC (0 Hz) carries no real power; fold it into the lowest channel. Changed in
        # place: gen_fft built this frame and nothing else holds it.
        fft_rows.loc[fft_rows['frequency'] == 0, 'frequency'] = 1

        channel_of_frequency = {freq: channelize(freq) for freq in fft_rows['frequency'].unique()}
        channel = fft_rows['frequency'].map(channel_of_frequency).values.astype(int)

        # Floor division into display columns, not np.digitize against arange edges:
        # arange edges carry float error (0.1*3 -> 0.30000000000000004) that would put
        # a 0.2999999... centre one column early. The 1e-9 nudge absorbs that error.
        offset_s = (fft_rows['time'].values.astype('datetime64[ns]').astype(np.int64) - st_ns) / 1e9
        column = np.floor(offset_s / dt + 1e-9).astype(int)

        valid = (column >= 0) & (column < n_time) & (channel >= 0) & (channel < n_chan)
        valid_cols, valid_chans = column[valid], channel[valid]
        if valid_cols.size == 0:
            continue
        valid_power = fft_rows['power'].values[valid]

        # Bincount over this file's columns only, then add into that slice of the grid,
        # so the temporary arrays stay one file's size.
        first_col, last_col = int(valid_cols.min()), int(valid_cols.max())
        n_cols = last_col - first_col + 1
        flat_index = (valid_cols - first_col) * n_chan + valid_chans
        p_sum[first_col:last_col + 1] += np.bincount(flat_index, weights=valid_power,
                                                     minlength=n_cols * n_chan).reshape(n_cols, n_chan)
        p_cnt[first_col:last_col + 1] += np.bincount(flat_index,
                                                     minlength=n_cols * n_chan).reshape(n_cols, n_chan)
        saw_data = True

    if not saw_data:
        return None

    mean = np.full((n_time, n_chan), vmin)
    has_data = p_cnt > 0
    mean[has_data] = p_sum[has_data] / p_cnt[has_data]
    t_bins = np.arange(n_time + 1) * dt
    return t_bins, mean, p_cnt


def time_axis_unit(span_s):
    """Pick a readable x-axis time unit from the window length (s).

    Returns (divisor_seconds, label). t_bins are in seconds; dividing by the divisor
    keeps the axis readable at any scale: a 15 s burst in 's', a week in 'days'
    rather than '604800 s'."""
    if span_s < 180:          # < 3 min
        return 1.0, 's'
    if span_s < 3 * 3600:     # < 3 h
        return 60.0, 'min'
    if span_s < 3 * 86400:    # < 3 days
        return 3600.0, 'hours'
    return 86400.0, 'days'    # >= 3 days


def window_stamp(st, ts):
    """Filename-safe start-end stamp. Has the end date too when the window spans more
    than one calendar day, so multi-day outputs are unambiguous; a same-day window
    gets the short start-date + end-time form.
        same day : 20210223_110733-110748
        multi-day: 20210223_110733-20210302_110733
    """
    start = f'{st:%Y%m%d_%H%M%S}'
    end   = f'{ts:%Y%m%d_%H%M%S}' if st.date() != ts.date() else f'{ts:%H%M%S}'
    return f'{start}-{end}'


def draw_probe(ax, probe, mtx, st, norm, n_chan, x_div, inst, vmin):
    """Draw one probe's spectrogram cells into ax from its (t_bins, mean, p_cnt)
    grid. x_div converts the time axis from seconds to the unit time_axis_unit
    chose. `inst` / `vmin` are the field's instrument label and LogNorm floor (the
    empty-cell colour). Returns the pcolormesh, or None for a probe with no data."""
    if mtx is None:
        ax.set_facecolor('0.9')
        ax.text(0.5, 0.5, f'MMS{probe}: no {inst} burst data for {DAY:%Y-%m-%d}',
                ha='center', va='center', transform=ax.transAxes, fontsize=10)
        return None

    t_bins, mean, _ = mtx

    ax.set_facecolor(mpl.cm.jet(norm(vmin)))
    channel_edges = np.arange(n_chan + 1)
    # rasterized: the cells go into the PDF as one image, not one vector quad each,
    # so the file stays small.
    return ax.pcolormesh(t_bins / x_div, channel_edges, mean.T, norm=norm, cmap='jet',
                         rasterized=True)


# ---------------------------------------------------------------- main
def acquire_inputs():
    """The acquisition phase (acquisition.acquire), before anything reads a CDF.
    Every file this run can open (the fixed window, or the whole DAY the biggest
    burst is picked from, for each field and probe, plus FGM for f_ce) is
    downloaded, validated, and fetched again if corrupt. Everything after this
    reads with download=False."""
    span = FIXED_WINDOW if FIXED_WINDOW is not None else (DAY, DAY + timedelta(days=1))
    for letter in list(FIELDS) + (['F'] if CALC_FCE else []):
        acquire(letter, PROBES, *span, data_dir=data_dir, pickle_root=pickle_root)


def main():
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter, FixedLocator

    global bins

    # The biggest-burst search uses the first field.
    ref_spec = field_spec(FIELDS[0])
    acquire_inputs()
    if FIXED_WINDOW is not None:
        st, ts = FIXED_WINDOW
        print(f'Fixed window: {st:%Y-%m-%d %H:%M:%S} – {ts:%Y-%m-%d %H:%M:%S}')
    else:
        st, ts, _ = find_biggest_burst(REF_PROBE, ref_spec['sig_key'], DAY, ref_spec)

    # The frequency channels follow from the config alone and are the same for both
    # fields: the FFT gives multiples of Df (= 1/(2*PAD)) from 0 to LPF_LIM. So the
    # log-bin edges are built here before any FFT is read, which lets each probe's
    # FFTs be binned file by file instead of first loading the whole interval to see
    # which frequencies occur.
    Df         = 1.0 / (2 * PAD)
    grid_freqs = (np.round(np.arange(0, LPF_LIM / Df + 1)) * Df).astype(int)
    grid_freqs = grid_freqs[(grid_freqs >= 0) & (grid_freqs <= LPF_LIM)]
    grid_freqs[grid_freqs == 0] = 1   # DC folds into the lowest channel (no power at 0 Hz)
    bins = make_log_bins(np.unique(grid_freqs), PAD * 2)
    n_chan = len(bins)
    print(f'octave bin edges (Hz): {bins}')

    # f_ce from the FGM background |B|, read one FGM file at a time. It does not
    # depend on the plotted field, so it is collected once here and used for every
    # field's overlay and export.
    fce_by_probe = {}
    if CALC_FCE:
        from fce import collect_fce, overlay_fce
        for probe in PROBES:
            times_ns, fce_hz = collect_fce(data_dir, pickle_root, st, ts,
                                           corrupted_log=corrupted_log, probe=probe, download=False)
            fce_by_probe[probe] = (times_ns, fce_hz)
            print(f'f_ce (MMS{probe}): {fce_hz.size} FGM samples'
                  + (f', {fce_hz.min():.0f}-{fce_hz.max():.0f} Hz' if fce_hz.size else ''))
            # Coverage diagnostic: when the f_ce line stops short of the window's
            # end, this shows whether FGM data reaches ts. The lead and tail gaps
            # are the seconds at each end of [st, ts] with no FGM sample.
            if times_ns.size:
                first = pd.Timestamp(times_ns.min())
                last  = pd.Timestamp(times_ns.max())
                lead  = (first - pd.Timestamp(st)).total_seconds()
                tail  = (pd.Timestamp(ts) - last).total_seconds()
                print(f'  FGM coverage: {first:%H:%M:%S.%f}–{last:%H:%M:%S.%f} '
                      f'(lead gap {lead:+.3f}s, tail gap {tail:+.3f}s vs window)')

    # The time-axis unit and the plotted column width depend only on the window
    # length, so they are worked out once for every column.
    plot_dt       = effective_display_dt(st, ts)
    x_div, x_unit = time_axis_unit((ts - st).total_seconds())

    # Build, export and downsample one field at a time, so peak memory is one
    # field's full-resolution grids: they are dropped as soon as their small plot
    # copy exists. Only the downsampled grids and the norms reach the drawing loop.
    plot_grids = {}   # field -> {probe -> downsampled grid (or None)}
    norms    = {}   # field -> LogNorm
    for field in FIELDS:
        spec = field_spec(field)
        print(f'--- {field}-field ({spec["inst"]}) ---')

        # Each probe's FFTs binned into its (time x channel) grid, one file at a time.
        grids = {probe: stream_probe_matrix(probe, spec['sig_key'], st, ts, n_chan, spec['vmin'])
                 for probe in PROBES}
        field_empty = all(grid is None for grid in grids.values())
        if field_empty:
            print(f'No {spec["inst"]} FFT data for any probe — {field} column drawn empty.')

        # The field's FFT and FGM's f_ce are separate sources. A probe missing only
        # the FFT is already labelled by draw_probe; one missing both is reported here.
        if CALC_FCE:
            for probe in PROBES:
                scm_missing = grids[probe] is None
                fgm_missing = not (probe in fce_by_probe and fce_by_probe[probe][0].size > 0)
                if scm_missing and fgm_missing:
                    print(f'MMS{probe}: required data MISSING — no {spec["inst"]} FFT and '
                          f'no FGM f_ce for {st:%H:%M:%S}-{ts:%H:%M:%S}.')

        # Export and bin README for this field, named with the field letter (fft_B_...,
        # fft_E_...) so the two do not overwrite each other. With CALC_FCE and
        # EXPORT_FCE, f_ce goes into the same workbook or CSV folder, for probes with
        # FFT data. Skipped when the field has no data at all.
        if EXPORT_EXCEL and not field_empty:
            from fft_excel_export import (export_ffts_to_excel, export_ffts_to_csv,
                                          write_bins_readme)
            meta = {'field': field, 'inst': spec['inst'], 'units': spec['units'],
                    'day': DAY, 'start': st, 'end': ts, 'pad': PAD,
                    'df': 1.0 / (2 * PAD), 'lpf_lim': LPF_LIM, 'num_bins': NUM_BINS,
                    'display_dt': DISPLAY_DT}
            stamp        = f'{field}_{window_stamp(st, ts)}'
            readme_path  = os.path.join(EXPORT_DIR, f'fft_{stamp}_bins_README.md')
            os.makedirs(EXPORT_DIR, exist_ok=True)
            write_bins_readme(readme_path, bins, n_chan, meta)
            print(f'Wrote bin README -> {readme_path}')

            window_min = (ts - st).total_seconds() / 60.0
            use_csv = EXPORT_FORMAT == 'csv' or (
                EXPORT_FORMAT == 'auto' and window_min > CSV_OVER_MIN)
            fce_probes = [probe for probe in PROBES if grids[probe] is not None]

            if use_csv:
                why = 'forced' if EXPORT_FORMAT == 'csv' else \
                      f'{window_min:.1f} min > {CSV_OVER_MIN} min'
                paths = export_ffts_to_csv(EXPORT_DIR, stamp, grids, st, n_chan, PROBES,
                                           layout=EXPORT_LAYOUT, drop_empty=DROP_EMPTY)
                print(f'Exported CSV ({why}) -> {len(paths)} file(s) in {EXPORT_DIR}')
                if CALC_FCE and EXPORT_FCE:
                    from fce import export_fce_to_csv
                    written = export_fce_to_csv(EXPORT_DIR, stamp, fce_by_probe, fce_probes)
                    if written:
                        tags = ', '.join(f'MMS{probe}' for probe in written)
                        print(f'Exported f_ce CSV ({tags}) -> {EXPORT_DIR}')
                    else:
                        print('No f_ce CSV written (no probe had both SCM FFT and FGM f_ce).')
            else:
                xlsx_path = os.path.join(EXPORT_DIR, f'fft_{stamp}.xlsx')
                export_ffts_to_excel(xlsx_path, grids, st, n_chan, PROBES,
                                      layout=EXPORT_LAYOUT, drop_empty=DROP_EMPTY)
                print(f'Exported Excel -> {xlsx_path}')
                if CALC_FCE and EXPORT_FCE:
                    from fce import append_fce_sheets
                    written = append_fce_sheets(xlsx_path, fce_by_probe, fce_probes)
                    if written:
                        tags = ', '.join(f'MMS{probe}' for probe in written)
                        print(f'Appended f_ce sheets ({tags}) -> {xlsx_path}')
                    else:
                        print('No f_ce sheets written (no probe had both SCM FFT and FGM f_ce).')
        elif EXPORT_EXCEL and field_empty:
            print(f'No {field} data — export skipped.')
        elif CALC_FCE and EXPORT_FCE:
            print('EXPORT_FCE is set but EXPORT_EXCEL is off; f_ce ships inside the FFT '
                  'export, so nothing was written. Enable EXPORT_EXCEL.')

        # The export used the full-resolution grids; the plot needs only a copy with
        # at most MAX_DISPLAY_COLS columns. Make the copies, then drop the full grids
        # before the next field.
        plot_grids[field] = {probe: downsample_matrix(grids[probe], plot_dt, spec['vmin'])
                             for probe in PROBES}
        norms[field]    = mpl.colors.LogNorm(vmin=spec['vmin'], vmax=spec['vmax'])
        del grids

    if plot_dt > DISPLAY_DT:
        print(f'Plot downsampled: {DISPLAY_DT:g} s -> {plot_dt:.3g} s cells '
              f'({MAX_DISPLAY_COLS} col cap); CSV/Excel keep full {DISPLAY_DT:g} s.')
    if all(plot_grids[field_key][probe] is None for field_key in FIELDS for probe in PROBES):
        raise RuntimeError('No FFT data for any field/probe in the window — nothing to plot.')

    # Figure grid: one row per probe (first probe at the top), one column per field
    # (B left, E right). squeeze=False keeps `axes` 2-D even for one probe or one
    # field, so axes[row][col] always works.
    n_rows, n_cols = len(PROBES), len(FIELDS)
    fig, axes = plt.subplots(n_rows, n_cols, figsize=(11 * n_cols, 6 * n_rows),
                             sharex=True, squeeze=False, constrained_layout=True)

    for col, field in enumerate(FIELDS):
        spec = field_spec(field)
        norm = norms[field]
        for row, probe in enumerate(PROBES):
            ax = axes[row][col]
            mesh = draw_probe(ax, probe, plot_grids[field][probe], st, norm, n_chan, x_div,
                              spec['inst'], spec['vmin'])

            # The f_ce curve (the same FGM curve on every column), drawn on the channel
            # y-axis by fce.overlay_fce. Skipped when the panel has no spectrogram or
            # the probe has no FGM samples.
            if PLOT_FCE and mesh is not None and probe in fce_by_probe and fce_by_probe[probe][0].size:
                times_ns, fce_hz = fce_by_probe[probe]
                overlay_fce(ax, st, bins, times_ns, fce_hz, time_div=x_div)

            # Probe label only on the leftmost column; frequency ticks on every column.
            ax.set_ylabel(f'MMS{probe}\nFreq (Hz)' if col == 0 else 'Freq (Hz)')
            # pcolormesh cell edges run 0..n_chan, so the top channel (2454-3000 Hz)
            # and its 3000 Hz tick at channelize(3000)+1 == n_chan show only when the
            # y-limit reaches n_chan.
            ax.set_ylim(channelize(10), n_chan)
            # Decade ticks only (plus the 3000 Hz top); a label per bin would be unreadable.
            ax.yaxis.set_major_locator(FixedLocator(
                [channelize(10), channelize(100), channelize(1000), channelize(3000) + 1]))
            ax.set_yticklabels(['10', '100', '1000', '3000'])
            ax.tick_params(labelsize=8)
            if row == 0:
                ax.set_title(rf'$|{field}|$ ({spec["inst"]})')

        # The start time in the axis label includes the date for spans of hours or days.
        anchor = f'{st:%Y-%m-%d %H:%M:%S}' if x_div >= 3600.0 else f'{st:%H:%M:%S}'
        axes[-1][col].set_xlabel(f'Time ({x_unit}) since {anchor} UTC')

        # One colorbar per column: B and E have different units and ranges.
        mappable = mpl.cm.ScalarMappable(norm=norm, cmap='jet')
        mappable.set_array([])
        cbar = fig.colorbar(mappable, ax=[axes[row][col] for row in range(n_rows)], pad=0.01)
        cbar.formatter = FuncFormatter(lambda x, pos: f'{int(np.log10(x))}')
        cbar.update_ticks()
        cbar.set_label(rf'$\log_{{10}}$ $|{field}|$ power $\;{spec["units"]}$')

    fields_label = ' & '.join(f'$|{field_key}|$' for field_key in FIELDS)
    fig.suptitle(
        rf'{fields_label} power spectrograms — {DAY:%Y-%m-%d} '
        rf'({st:%H:%M:%S}–{ts:%H:%M:%S} UTC),  {PAD * 2:g}s window / '
        rf'$\Delta f = {int((PAD * 2) ** -1)}$ Hz')

    save_path = os.path.join(SAVE_DIR,
                             f'spectro_{"".join(FIELDS)}_{window_stamp(st, ts)}.pdf')
    os.makedirs(os.path.dirname(save_path), exist_ok=True)
    plt.savefig(save_path, format='pdf')
    print(f'Saved {save_path}')
    plt.show()


if __name__ == '__main__':
    mpl.use('Qt5Agg')
    main()
