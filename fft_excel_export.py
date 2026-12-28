"""
Excel, CSV and bin-README writers for binned FFT power.

spike_biggest_burst_fft imports this only when its EXPORT_EXCEL flag is True, so
its plotting path does not need openpyxl. The app's event export builds its CSVs
with _probe_dataframe, and short_interval uses the per-day CSV helpers and
write_bins_readme. The writers take the same binned grid the plot draws, so a
spreadsheet and its spectrogram show the same power.

Files written by the spike_biggest_burst_fft path:
  fft_<field>_<window>.xlsx          one workbook, one sheet per probe (MMS1..MMS4)
                                     columns = window timestamps (absolute UTC),
                                     rows    = log-bin (channel) index,
                                     cells   = mean power; blank where no FFT data
  fft_<field>_<window>_bins_README.md   bin-index -> frequency-range map, written
                                         each run because the bins depend on NUM_BINS.

Requires openpyxl (pandas' Excel engine) for the Excel writer only.
"""

import os
import warnings
from datetime import timedelta

import numpy as np
import pandas as pd
from pandas.io.formats.excel import ExcelFormatter

# pandas < 3.0 bolds and boxes the header row and index column in to_excel. Only
# the fitted column widths are wanted, so headers are written as plain text.
# pandas 3.0 has no default header style, so there this changes nothing.
ExcelFormatter.header_style = None


def _fmt_ts(dt, with_date=False):
    """Absolute UTC timestamp to tenths of a second (HH:MM:SS.d).
    with_date=True puts the calendar date in front, so multi-day windows are
    unambiguous; both the Excel and CSV writers set it."""
    stem = f'{dt:%Y-%m-%d %H:%M:%S}' if with_date else f'{dt:%H:%M:%S}'
    return f'{stem}.{dt.microsecond // 100000}'


def _probe_dataframe(t_bins, mean, p_cnt, st, n_chan, with_date=False,
                     layout='wide', drop_empty=True):
    """The power table every CSV and Excel writer here shares, so all of them
    have the same shape.

    t_bins holds the time-cell edges in seconds since st; mean and p_cnt are
    (n_time, n_chan) grids of mean power and FFT-point count per cell.

    layout='wide' (default): rows = bin_index 0..n_chan-1, columns = window
        timestamps, then max_power / min_power columns.
    layout='tall': rows = window timestamps (a time_utc column), columns = bin_0..
        bin_{n_chan-1}, then two summary rows, max_power and min_power. pandas
        writes this direction much faster: a long window in 'wide' has millions
        of time columns.

    drop_empty=True: leave out time cells where no channel has a point (p_cnt all
        0). Burst data leaves most of a multi-day window empty, so this is the
        main saving in size and write time, in either layout. A gap then shows as
        missing timestamps.

    cells = mean power; blank (NaN) where no FFT points landed (p_cnt == 0).
    """
    n_time = mean.shape[0]
    left_edges_s = t_bins[:n_time]       # t_bins holds n_time+1 edges; use left edges
    keep = (p_cnt > 0).any(axis=1) if drop_empty else np.ones(n_time, dtype=bool)
    counts = p_cnt[keep]
    power = mean[keep].astype(float)     # (n_kept, n_chan): row=time, col=bin
    power[counts == 0] = np.nan          # blank cells with no measurement
    time_labels = [_fmt_ts(st + timedelta(seconds=float(offset_s)), with_date) for offset_s in left_edges_s[keep]]

    # Per-bin extremes over the kept rows, ignoring blank cells. nanmax/nanmin warn
    # and return NaN on an all-NaN bin, which is the blank wanted here.
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        bin_max = np.nanmax(power, axis=0) if power.shape[0] else np.full(n_chan, np.nan)
        bin_min = np.nanmin(power, axis=0) if power.shape[0] else np.full(n_chan, np.nan)

    if layout == 'tall':
        df = pd.DataFrame(power, columns=[f'bin_{i}' for i in range(n_chan)])
        df.insert(0, 'time_utc', time_labels)
        # per-bin extremes as two labelled rows at the end (wide has them as columns)
        summary = pd.DataFrame([['max_power', *bin_max], ['min_power', *bin_min]],
                               columns=df.columns)
        return pd.concat([df, summary], ignore_index=True)

    # wide: transpose to (bin_index x timestamp), append per-bin extreme columns
    df = pd.DataFrame(power.T, index=np.arange(n_chan), columns=time_labels)
    df.index.name = 'bin_index'
    df['max_power'] = bin_max
    df['min_power'] = bin_min
    return df


def _bin_index_ranges(bins, n_chan):
    """Map each grid bin index -> (lo_hz, hi_hz, label), by the same rule as channelize().

    channelize() puts a frequency f in:
      index 0                  when f == bins[0]            (the lowest edge)
      index i (1..len(bins)-1) when bins[i-1] < f <= bins[i]
    Normally n_chan == len(bins), so the second loop adds nothing; it labels the
    extra indices when a caller passes a larger n_chan.
    """
    ranges = {0: (bins[0], bins[0], f'= {bins[0]} Hz')}
    for i in range(1, len(bins)):
        ranges[i] = (bins[i - 1], bins[i], f'({bins[i - 1]}, {bins[i]}] Hz')
    for i in range(len(bins), n_chan):
        ranges[i] = (None, None, 'unused / overflow channel')
    return ranges


def _fit_column_widths(ws):
    """Set each column to the width of its widest displayed cell.

    openpyxl has no autofit, so the width is the longest shown string in the
    column. A cell in scientific format counts as shown (e.g. '1.85E-02'), not
    as the full float underneath.
    """
    for column in ws.columns:
        widest = 0
        for cell in column:
            if cell.value is None:
                continue
            if isinstance(cell.value, (int, float)) and cell.number_format == '0.00E+00':
                shown = f'{cell.value:.2E}'
            else:
                shown = str(cell.value)
            widest = max(widest, len(shown))
        ws.column_dimensions[column[0].column_letter].width = widest + 1


def export_ffts_to_excel(xlsx_path, probe_matrices, st, n_chan, probe_order,
                         layout='wide', drop_empty=True):
    """Write one workbook with a sheet per probe.

    probe_matrices: {probe: (t_bins, mean, p_cnt)}, or {probe: None} when a probe
    had no data for the window. Cells with no FFT points (p_cnt == 0) are left
    blank, not written as the plot's VMIN floor, so the sheet holds only real
    measurements. layout / drop_empty are passed to _probe_dataframe.
    """
    try:
        writer = pd.ExcelWriter(xlsx_path, engine='openpyxl')
    except (ImportError, ModuleNotFoundError) as exc:
        raise RuntimeError(
            'Excel export needs openpyxl — install it with `pip install openpyxl`.'
        ) from exc

    with writer:
        for probe in probe_order:
            sheet = f'MMS{probe}'
            grid = probe_matrices.get(probe)
            if grid is None:
                pd.DataFrame({'note': ['no burst data for this window']}).to_excel(
                    writer, sheet_name=sheet, index=False)
                _fit_column_widths(writer.sheets[sheet])
                continue

            t_bins, mean, p_cnt = grid
            df = _probe_dataframe(t_bins, mean, p_cnt, st, n_chan, with_date=True,
                                  layout=layout, drop_empty=drop_empty)
            # wide's index is the bin_index column; tall's index carries nothing.
            df.to_excel(writer, sheet_name=sheet, index=(layout == 'wide'))

            # Show every power cell in scientific notation with a 2-decimal
            # mantissa (e.g. 1.85E-02); the full-precision value is kept underneath.
            worksheet = writer.sheets[sheet]
            for row_cells in worksheet.iter_rows(min_row=2, min_col=2):
                for cell in row_cells:
                    cell.number_format = '0.00E+00'
            _fit_column_widths(worksheet)


def make_batch_dir(csv_dir, stamp):
    """Create (if needed) and return csv_dir/stamp, the folder that keeps the
    CSVs of one export call together, named by that batch's start-end stamp.
    Without it, CSVs from different runs would sit side by side in csv_dir,
    told apart only by a filename prefix."""
    batch_dir = os.path.join(csv_dir, stamp)
    os.makedirs(batch_dir, exist_ok=True)
    return batch_dir


def export_cell_to_csv(batch_csv_dir, key, probe, start, end, time_bins, mean_g, vmi, n_chan,
                       layout='wide'):
    """Write one power CSV for one (interval, probe) spectrogram cell, for
    ShortIntervalPlotter.plot_from_fft_data's export_csv_dir option.
    batch_csv_dir is the batch folder (see make_batch_dir); this builds the
    cell's filename and writes it. Returns the path written.

    Uses _probe_dataframe, so the CSV has export_ffts_to_csv's layout. The
    plotter keeps only mean_g, not the point counts, so p_cnt is rebuilt as
    `mean_g != vmi`. That is exact: vmi is the floor value the plotter's
    binning puts in every cell no FFT row landed in.

    layout: 'wide' (default) or 'tall'; see _probe_dataframe for the
    difference.
    """
    p_cnt = (mean_g != vmi).astype(int)
    start_stamp = f'{start:%Y%m%dT%H%M%S}'
    end_stamp   = f'{end:%Y%m%dT%H%M%S}' if start.date() != end.date() else f'{end:%H%M%S}'
    file_name = f'fft_{key}_{start_stamp}-{end_stamp}_MMS{probe}.csv'
    csv_path = os.path.join(batch_csv_dir, file_name)
    df = _probe_dataframe(time_bins, mean_g, p_cnt, start, n_chan, with_date=True, layout=layout)
    df.to_csv(csv_path, float_format='%.6e', index=(layout == 'wide'))
    return csv_path


def split_rows_by_day(start, t_left_s, mean_g, p_cnt):
    """Split one spectrogram block's rows into groups by UTC calendar day.

    Yields (day_midnight, offsets_from_midnight_s, mean_block, cnt_block), one
    entry per UTC day the block touches, in ascending day order. Concatenated,
    the entries' rows are exactly the input rows: nothing is dropped, repeated
    or re-binned at midnight, so day N+1's file starts exactly where day N's
    ends.

    Offsets are given from that day's own midnight so each day's CSV stands
    alone: _probe_dataframe(st=day_midnight) then gives the same absolute UTC
    timestamps the unsplit block would have.
    """
    n_time = mean_g.shape[0]
    left_edges_s = np.asarray(t_left_s[:n_time], dtype=float)
    if n_time == 0:
        return

    abs_times = pd.DatetimeIndex(pd.to_datetime(start) + pd.to_timedelta(left_edges_s, unit='s'))
    row_days = abs_times.normalize()
    for day in row_days.unique().sort_values():
        on_day = np.asarray(row_days == day)
        offsets_s = np.asarray((abs_times[on_day] - day).total_seconds(), dtype=float)
        yield day, offsets_s, mean_g[on_day], p_cnt[on_day]


def day_csv_path(request_csv_dir, key, day, probe):
    """The per-day CSV path inside one request's folder."""
    return os.path.join(request_csv_dir, f'fft_{key}_{day:%Y%m%d}_MMS{probe}.csv')


def export_day_to_csv(request_csv_dir, key, probe, day, offsets_s, mean_block,
                      cnt_block, n_chan, layout='wide'):
    """Write one calendar day's rows for one probe as one complete file.

    Shaped by _probe_dataframe like every other writer here, so a per-day CSV
    has the same columns as the matching slice of a single-file export; only
    the rows differ. Its max_power / min_power summary is therefore that day's.

    Always a whole-file write, never an append: the summary rows (and, in
    'wide', the timestamp column headers) depend on the whole day's rows. A
    caller that receives a day in several blocks must collect the day and write
    it once, as ShortIntervalPlotter.plot_good_chunks does when the day changes
    (its chunk stream arrives in time order).
    """
    os.makedirs(request_csv_dir, exist_ok=True)
    csv_path = day_csv_path(request_csv_dir, key, day, probe)
    df = _probe_dataframe(offsets_s, mean_block, cnt_block, day, n_chan,
                          with_date=True, layout=layout)
    df.to_csv(csv_path, float_format='%.6e', index=(layout == 'wide'))
    return csv_path


def export_ffts_to_csv(csv_dir, stamp, probe_matrices, st, n_chan, probe_order,
                       layout='wide', drop_empty=True):
    """Write one CSV per probe in the same layout as the Excel sheet, for windows
    too long for a workbook.

    Built by _probe_dataframe, so layout / drop_empty mean the same as there:
    'wide' = bin rows x timestamp columns; 'tall' = timestamp rows x bin
    columns. Excel stops at 16,384 columns, and a week of 0.1 s cells is
    millions, so a long window needs a CSV. drop_empty leaves out timestamps
    with no data, which keeps even a wide CSV quick to write. Power is written
    as %.6e.

    All probes of one call go into one make_batch_dir(csv_dir, stamp) folder.
    Returns the paths written.
    """
    batch_dir = make_batch_dir(csv_dir, stamp)
    paths = []
    for probe in probe_order:
        csv_path = os.path.join(batch_dir, f'fft_{stamp}_MMS{probe}.csv')
        grid = probe_matrices.get(probe)
        if grid is None:
            pd.DataFrame({'note': ['no burst data for this window']}).to_csv(csv_path, index=False)
            paths.append(csv_path)
            continue

        t_bins, mean, p_cnt = grid
        df = _probe_dataframe(t_bins, mean, p_cnt, st, n_chan, with_date=True,
                              layout=layout, drop_empty=drop_empty)
        # wide's index is the bin_index column; tall's index carries nothing.
        df.to_csv(csv_path, float_format='%.6e', index=(layout == 'wide'))
        paths.append(csv_path)
    return paths


def write_bins_readme(path, bins, n_chan, meta):
    """Write the bin-index -> frequency-range README for this binning.

    meta['start'] / meta['end'] may be None: the per-request CSV folders are
    already named for their span, so the README there leaves it out. The rest
    of the README depends only on the binning (pad, lpf_lim, num_bins), not on
    the data, so it can be written for a request whose probes had no data.
    """
    ranges = _bin_index_ranges(bins, n_chan)

    if meta.get('start') is not None and meta.get('end') is not None:
        window_line = (f"- Window: {meta['start']:%Y-%m-%d %H:%M:%S}"
                       f"–{meta['end']:%Y-%m-%d %H:%M:%S} UTC")
    else:
        window_line = '- Window: (see the containing folder name)'

    lines = [
        f"# FFT bin index map — |{meta['field']}| ({meta['inst']})",
        '',
        window_line,
        f"- Window length: {2 * meta['pad']:g} s  ->  Δf = {meta['df']:g} Hz",
        f"- Time cell (column) width: {meta['display_dt']:g} s",
        f"- LPF_LIM: {meta['lpf_lim']} Hz   NUM_BINS: {meta['num_bins']}",
        f"- Channels: {n_chan} (bin indices 0–{n_chan - 1})",
        f"- Bin edges (Hz): {bins}",
        '',
        'Each spreadsheet row index is a log-frequency channel; the table below '
        'gives the frequency range that channel covers. This file is regenerated '
        'every run, so it always matches the current NUM_BINS / LPF_LIM.',
        '',
        '## What the number in each cell is',
        '',
        'The **arithmetic mean of the linear PSD values that fall inside the cell** '
        '— not a median, not a peak, and not a mean of logarithms (averaging in '
        'linear power and displaying on a log scale are different things, and this '
        'is the former).',
        '',
        'The mean pools two axes at once:',
        '',
        f"- every Δf = {meta['df']:g} Hz FFT row whose frequency lands in that "
        'channel. Channels are log-spaced, so a high channel averages many more '
        'rows than a low one — see the table below for how wide each is;',
        f"- every FFT window whose centre lands in that {meta['display_dt']:g} s "
        'time cell.',
        '',
        'Power and counts are summed separately and divided only at the end, so the '
        'result does not depend on how the rows happened to be split across files.',
        '',
        'Two things that are easy to misread:',
        '',
        '- A cell no FFT row landed in is **not** blank. It is filled with the '
        "field's floor value (`vmi` in short_interval._FftGrid, which is also the "
        'bottom of the colour scale), so a real measurement that happens to equal '
        'the floor cannot be told apart from missing data.',
        '- DC (0 Hz) is folded into the 1 Hz channel before binning.',
        '',
        '| bin_index | frequency range |',
        '| --- | --- |',
    ]
    for i in range(n_chan):
        _, _, label = ranges[i]
        lines.append(f'| {i} | {label} |')
    lines.append('')

    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines))
