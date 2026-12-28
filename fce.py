"""
Electron cyclotron frequency (f_ce) overlay + export for the SCM spectrograms.

Optional companion to spike_biggest_burst_fft.py: imported only when CALC_FCE is
True, so the plotting path never depends on it.

Physics
-------
f_ce = (e / 2π m_e) · |B|  ≈  27.99 Hz/nT · |B[nT]|

The spectrogram is built from SCM (search-coil, AC-coupled) data, which carries
only the wave *fluctuations* and is mean-subtracted, so it has no DC content. The
gyrofrequency depends on the *background* field magnitude |B|, which only the
fluxgate magnetometer (FGM) measures. So f_ce is sourced from FGM burst data, on
FGM's own native time grid (~128 Hz), which differs from the FFT window grid --
hence its own sheet (append_fce_sheets) rather than sharing the FFT columns.

Streaming
---------
stream_fgm_bmag() yields one FGM file's (time, |B|) at a time, as
ffttest.gen_fft does, so peak memory is a single FGM file. f_ce is far smaller
than the FFTs, so collect_fce() concatenates the result for the overlay/export.

Requires openpyxl only when export_fce_to_excel is used.
"""

from datetime import timedelta

import numpy as np
import pandas as pd

from ffttest import (find_cdf_files, find_data_pickles, ensure_data_pickle,
                     check_cdfs, cdf_check, find_local_cdfs, read_burst_data)

# e / (2π m_e):  1.602176634e-19 / (2π · 9.1093837015e-31)
#   = 2.79924902e10 Hz/T  =  27.9924902 Hz per nT of |B|
FCE_HZ_PER_NT = 27.992_490_2

# FGM key 'F' routes ffttest._cdf_to_df (through read_burst_data) to the FGM
# branch, which keeps a single 'Bmag' column. FGM CDFs have no mode subdir, so
# discovery uses mode=''. _FGM_PKL_MODE is the mode name ensure_data_pickle
# files FGM pickles under; nothing in this module reads those pickles.
_FGM_INST = 'fgm'
_FGM_PKL_MODE = 'brst'
_FGM_KEY = 'F'


def fce_from_bmag(bmag_nt):
    """Electron cyclotron frequency (Hz) from |B| in nT. Scalar or array."""
    return FCE_HZ_PER_NT * np.asarray(bmag_nt, dtype=float)


def stream_fgm_bmag(data_dir, pickle_root, st, ts, corrupted_log=None, probe=1, download=True):
    """Yield (times_ns, bmag) per FGM file over [st, ts], one file at a time.

    Read straight from the FGM CDFs (ffttest.read_burst_data), the way the
    SCM/EDP path reads its files. A CDF that cannot be read is deleted and
    logged by ffttest.check_cdfs. Each yielded chunk is filtered to the [st, ts]
    window.

    download=False: forwarded to find_cdf_files -- for callers (e.g.
    plot_biggest_spikes.py) that already ran their own dedicated download
    pass and need this to never trigger a surprise network call.
    """
    # Files are validated as discovered (ffttest.cdf_check). The check needs
    # pickle_root to record its verdicts: a bad file then counts toward the
    # give-up limit, and a good one is validated only once.
    cdf_checker = cdf_check(_FGM_KEY, probe, pickle_root=pickle_root, corrupted_log=corrupted_log)
    find_cdf_files(data_dir, _FGM_INST, '', st, ts, probe=probe, download=download, check=cdf_checker)

    start64 = np.datetime64(st, 'ns')
    end64 = np.datetime64(ts, 'ns')
    for file_time, cdf_path in find_local_cdfs(data_dir, _FGM_INST, '', st, ts, probe=probe,
                                               pickle_root=pickle_root, check=cdf_checker):
        fgm_data = read_burst_data(cdf_path, _FGM_KEY, probe=probe)
        if fgm_data.empty:
            continue
        times = fgm_data['time'].values.astype('datetime64[ns]')
        in_window = (times >= start64) & (times <= end64)
        if not in_window.any():
            continue
        yield times[in_window], fgm_data['Bmag'].values[in_window]


def collect_fce(data_dir, pickle_root, st, ts, corrupted_log=None, probe=1, download=True):
    """Drain stream_fgm_bmag into (times_ns, fce_hz) arrays. Empty -> (empty, empty).

    download=False: forwarded to stream_fgm_bmag -- see its docstring."""
    time_chunks, bmag_chunks = [], []
    for time_chunk, bmag_chunk in stream_fgm_bmag(data_dir, pickle_root, st, ts,
                                                  corrupted_log=corrupted_log, probe=probe,
                                                  download=download):
        time_chunks.append(time_chunk)
        bmag_chunks.append(bmag_chunk)
    if not time_chunks:
        empty_times = np.array([], dtype='datetime64[ns]')
        return empty_times, np.array([], dtype=float)
    times_ns = np.concatenate(time_chunks)
    fce_hz = fce_from_bmag(np.concatenate(bmag_chunks))
    return times_ns, fce_hz


def _frac_channel(fce_hz, bins):
    """Map frequencies (Hz) to fractional log-bin channel positions.

    The spectrogram y-axis is the channelize() integer index; channel i has
    upper edge bins[i]. Interpolating in log10-frequency against channel index
    places f_ce smoothly *between* bin centers so the overlay is a continuous
    curve rather than a staircase. Values outside the bin range clamp to the
    nearest edge (np.interp behavior).
    """
    edges = np.asarray(bins, dtype=float)
    log_edges = np.log10(edges)
    channel_index = np.arange(len(edges), dtype=float)
    return np.interp(np.log10(np.asarray(fce_hz, dtype=float)), log_edges, channel_index)


def _gap_segments(x, gap_factor):
    """Yield (start, stop) index ranges of contiguous f_ce runs, split at FGM gaps.

    FGM bursts are separate intervals; collect_fce concatenates them, so one plotted
    line would bridge the data-less gap between bursts with a straight segment. Rather
    than insert NaNs into the full array (a week is millions of samples), which would
    force a full-size copy just to mark a handful of breaks, this only yields the slice
    bounds. The caller plots each run as its own segment from views of the arrays, so
    the pen lifts across gaps while peak memory stays the size of the data. A gap is
    spacing above gap_factor x the median cadence (~8 ms at 128 Hz); intra-burst jitter
    stays well under it."""
    n_samples = x.size
    if n_samples <= 1:
        yield 0, n_samples
        return
    spacing = np.diff(x)
    positive_spacing = spacing[spacing > 0]
    if positive_spacing.size == 0:
        yield 0, n_samples
        return
    cuts = np.flatnonzero(spacing > gap_factor * np.median(positive_spacing)) + 1   # run boundaries
    run_start = 0
    for cut in cuts:
        yield run_start, int(cut)
        run_start = int(cut)
    yield run_start, n_samples


def overlay_fce(ax, st, bins, times_ns, fce_hz, color='white',
                lw=4.0, ls='-', label=r'$f_{ce}$', gap_factor=8.0, time_div=1.0):
    """Draw f_ce as a curve on a channelized spectrogram Axes.

    x = (seconds since st) / time_div -- time_div rescales to the spectrogram's x-axis
    unit (s/min/hours/days) so the curve stays aligned with the pcolormesh. y =
    fractional log-bin channel (matches the pcolormesh y-axis). The line is drawn with
    a dark stroke so it reads on the jet colormap,
    and `label` is placed inline just above the curve's midpoint (no legend).
    Draws onto the given Axes; never creates a figure. Returns the first Line2D.

    The curve is drawn as one stroked segment per contiguous FGM run (see
    _gap_segments), so it breaks across intervals with no FGM data instead of
    interpolating a straight line over them.
    """
    if times_ns.size == 0:
        return None
    import matplotlib.patheffects as pe

    start_ns = np.datetime64(st, 'ns').astype('int64')
    x = (times_ns.astype('int64') - start_ns) / 1e9 / time_div
    y = _frac_channel(fce_hz, bins)

    stroke = [pe.withStroke(linewidth=lw + 1.8, foreground='black')]
    first_line = None
    for run_start, run_stop in _gap_segments(x, gap_factor):
        if run_stop - run_start < 1:
            continue
        # The slices are views; matplotlib copies only this run's points into the
        # Line2D, so total memory matches the data, not twice it.
        (line,) = ax.plot(x[run_start:run_stop], y[run_start:run_stop], color=color, lw=lw,
                          ls=ls, zorder=5, path_effects=stroke)
        if first_line is None:
            first_line = line

    if label and x.size:
        # Inline label just above the curve at its midpoint, with its own dark
        # stroke so it reads on the jet colormap. A small fixed offset keeps it on
        # the line instead of floating up like a title; clipping keeps it inside
        # the Axes.
        mid = x.size // 2
        text_stroke = [pe.withStroke(linewidth=3, foreground='black')]
        ax.annotate(label, xy=(x[mid], y[mid]), xytext=(0, 8),
                    textcoords='offset points', va='bottom', ha='center',
                    color=color, fontsize=13, fontweight='bold', zorder=6,
                    path_effects=text_stroke, clip_on=True, annotation_clip=True)
    return first_line


# Excel datetime format with milliseconds. FGM is ~128 Hz (~8 ms between
# samples), and Excel's default datetime format hides the fraction, so every
# sample in the same second would look identical. '.000' keeps each sample's
# time distinct.
_FCE_TIME_FMT = 'yyyy-mm-dd hh:mm:ss.000'


def _write_fce_sheet(writer, sheet_name, times_ns, fce_hz):
    """Write a time_utc + f_ce_Hz sheet into an open ExcelWriter, with the time
    column formatted to millisecond precision and both columns widened to fit."""
    sheet_data = pd.DataFrame({
        'time_utc': pd.to_datetime(times_ns),
        'f_ce_Hz':  np.asarray(fce_hz, dtype=float),
    })
    sheet_data.to_excel(writer, sheet_name=sheet_name, index=False)
    worksheet = writer.sheets[sheet_name]
    for cell in worksheet['A'][1:]:          # column A = time_utc, skip header
        cell.number_format = _FCE_TIME_FMT
    for cell in worksheet['B'][1:]:          # column B = f_ce_Hz, skip header
        cell.number_format = '0.00'          # display at most 2 decimals
    # Width must exceed the rendered string length or Excel shows '######'. The
    # formatted timestamp 'yyyy-mm-dd hh:mm:ss.000' is 23 chars; +1 for margin.
    worksheet.column_dimensions['A'].width = len(_FCE_TIME_FMT) + 1
    worksheet.column_dimensions['B'].width = 12
    return worksheet


def append_fce_sheets(xlsx_path, fce_data, probe_order):
    """Append one MMS<p>_fce sheet per probe to an existing FFT workbook.

    f_ce lives on FGM's native ~128 Hz time grid, not the FFT window grid, so it
    gets its own sheet (time_utc + f_ce_Hz) rather than sharing the FFT columns,
    but in the same workbook as the FFTs instead of a separate file.

    fce_data: {probe: (times_ns, fce_hz)}. Probes absent from fce_data OR with no
    samples are skipped (no empty sheet). Returns the list of probes written; if
    that is empty the workbook is left untouched.
    """
    # As fft_excel_export does: strip pandas' default header styling so pandas
    # 2.3.3 (the Windows install) and pandas 3.0 produce the same plain sheet.
    from pandas.io.formats.excel import ExcelFormatter
    ExcelFormatter.header_style = None

    probes_to_write = [ordered_probe for ordered_probe in probe_order
                       if ordered_probe in fce_data and fce_data[ordered_probe][0].size > 0]
    if not probes_to_write:
        return []

    try:
        with pd.ExcelWriter(xlsx_path, engine='openpyxl', mode='a',
                            if_sheet_exists='replace') as writer:
            for probe in probes_to_write:
                times_ns, fce_hz = fce_data[probe]
                _write_fce_sheet(writer, f'MMS{probe}_fce', times_ns, fce_hz)
    except (ImportError, ModuleNotFoundError) as exc:
        raise RuntimeError(
            'f_ce Excel export needs openpyxl — install it with `pip install openpyxl`.'
        ) from exc
    return probes_to_write


def export_fce_to_csv(csv_dir, stamp, fce_data, probe_order):
    """Write one tall CSV per probe (time_utc, f_ce_Hz) -- the CSV companion to
    append_fce_sheets, used when the FFT export switches to CSV for long windows.

    Same skip rule as append_fce_sheets (probes absent or with no samples are
    skipped). f_ce is rounded to 2 decimals to match the spreadsheet display. No
    openpyxl needed. Returns the list of probes written.

    time_utc is written as 'YYYY-MM-DD HH:MM:SS.mmm' (date then time, millisecond
    precision), the same precision as the Excel f_ce sheet. Without explicit
    formatting, to_csv prints the raw datetime64[ns] with 9 fractional-second digits
    (e.g. 11:07:33.131269289); FGM is ~128 Hz, so milliseconds already separate
    every sample.

    All probes from this call land in the same make_batch_dir(csv_dir, stamp)
    subfolder export_ffts_to_csv uses for this stamp, so the FFT CSVs and their
    f_ce companions from one run stay grouped together.
    """
    import os

    from fft_excel_export import make_batch_dir
    batch_dir = make_batch_dir(csv_dir, stamp)
    written = []
    for probe in probe_order:
        if probe not in fce_data or fce_data[probe][0].size == 0:
            continue
        times_ns, fce_hz = fce_data[probe]
        # %f is microseconds (6 digits); drop the last 3 to get milliseconds.
        time_utc = pd.to_datetime(times_ns).strftime('%Y-%m-%d %H:%M:%S.%f').str[:-3]
        table = pd.DataFrame({
            'time_utc': time_utc,
            'f_ce_Hz':  np.round(np.asarray(fce_hz, dtype=float), 2),
        })
        csv_path = os.path.join(batch_dir, f'fce_{stamp}_MMS{probe}.csv')
        table.to_csv(csv_path, index=False)
        written.append(probe)
    return written
