"""
The event CSVs are written by event_export._write_csv, not DataFrame.to_csv (2026-12-28, Graham: "Go for it"):
pandas formats one value at a time and was half of export_event's time. These tests hold it to the bytes pandas
writes, df.to_csv(path, float_format='%.6e', index=...), for both layouts, awkward values and text, the Windows line
ending, and the frames it hands back to pandas.

    python -m pytest -q tests/test_direct_csv.py
"""
import os
import sys
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('MPLBACKEND', 'Agg')

import event_export as ee
from fft_excel_export import _probe_dataframe

SPECIALS = [np.nan, np.inf, -np.inf, 0.0, -0.0, 5e-324, 1.7976931348623157e308, 1e-17, 9.9999995e-5, 0.5, 1.0]


def _values(rng, shape):
	"""Powers across the whole float range, both signs, with NaN, infinities, signed zero and the extremes mixed in."""
	values = 10.0 ** rng.uniform(-320, 308, size=shape) * rng.choice([-1, 1], size=shape)
	flat = values.reshape(-1)
	where = rng.choice(flat.size, size=min(flat.size, 200), replace=False)
	flat[where] = rng.choice(SPECIALS, size=where.size)
	return values


def _same_bytes_as_pandas(tmp_path, name, df, index):
	by_pandas, by_writer = tmp_path / f'{name}_pandas.csv', tmp_path / f'{name}_writer.csv'
	df.to_csv(by_pandas, float_format='%.6e', index=index)
	ee._write_csv(df, str(by_writer), index=index)
	return by_pandas.read_bytes() == by_writer.read_bytes()


@pytest.mark.parametrize('layout', ['tall', 'wide'])
@pytest.mark.parametrize('n_time,n_chan', [(0, 25), (1, 25), (300, 25), (40, 1)])
def test_an_event_table_is_written_as_pandas_writes_it(tmp_path, layout, n_time, n_chan):
	rng = np.random.default_rng(n_time * 31 + n_chan)
	counts = rng.integers(0, 3, size=(n_time, n_chan))
	df = _probe_dataframe(np.arange(n_time + 1) * 0.05, _values(rng, (n_time, n_chan)), counts,
	                      datetime(2022, 8, 19), n_chan, with_date=True, layout=layout)
	assert _same_bytes_as_pandas(tmp_path, 'event', df, index=(layout == 'wide'))


@pytest.mark.parametrize('linesep', ['\n', '\r\n'])
def test_both_line_endings_are_the_ones_pandas_writes(tmp_path, monkeypatch, linesep):
	"""pandas ends lines with os.linesep, '\\r\\n' on Windows; so does the writer, read when it is called."""
	monkeypatch.setattr(os, 'linesep', linesep)
	rng = np.random.default_rng(3)
	df = _probe_dataframe(np.arange(11) * 0.05, _values(rng, (10, 4)), np.ones((10, 4)), datetime(2022, 8, 19), 4,
	                      with_date=True, layout='tall')
	assert _same_bytes_as_pandas(tmp_path, 'lines', df, index=False)
	written = (tmp_path / 'lines_writer.csv').read_bytes()
	assert written.count(linesep.encode()) == len(df) + 1
	if linesep == '\n':
		assert b'\r' not in written


def test_text_floats_in_text_columns_and_missing_values_are_written_as_pandas_writes_them(tmp_path):
	rng = np.random.default_rng(5)
	df = pd.DataFrame({
		'text':      ['a', 'b,c', 'd"e', 'f\ng', 'h\ri', '', None, np.nan, ' lead', 'tr ', '\u00fc\u20ac', 'x'],
		'obj_float': pd.Series([1.5, np.nan, 1e-20, 3, 'q', None, 2.0, -0.0, np.inf, 0.1, 1 / 3, 7], dtype=object),
		'ints':      np.arange(12),
		'power':     _values(rng, 12),
	})
	assert _same_bytes_as_pandas(tmp_path, 'odd', df, index=False)
	assert _same_bytes_as_pandas(tmp_path, 'odd_text_index', df.set_index('text'), index=True)
	assert _same_bytes_as_pandas(tmp_path, 'odd_named_index', df.rename_axis('named,index'), index=True)
	assert _same_bytes_as_pandas(tmp_path, 'quoted_labels',
	                             pd.DataFrame(_values(rng, (3, 3)), columns=['a,b', 'c"d', 'e f']), index=True)
	assert _same_bytes_as_pandas(tmp_path, 'one_empty_field', pd.DataFrame({'text': ['', 'a']}), index=False)
	assert _same_bytes_as_pandas(tmp_path, 'string_dtype',
	                             pd.DataFrame({'s': pd.array(['a', None, 'c,d'], dtype='string'),
	                                           'power': _values(rng, 3)}), index=False)


def test_frames_it_does_not_format_itself_go_to_pandas(tmp_path, monkeypatch):
	rng = np.random.default_rng(9)
	handed_over = []
	real_to_csv = pd.DataFrame.to_csv

	def counting_to_csv(self, *args, **kwargs):
		handed_over.append(self.shape)
		return real_to_csv(self, *args, **kwargs)

	frames = {
		'dates':       (pd.DataFrame({'t': pd.date_range('2022-08-19', periods=4, freq='50ms'),
		                              'power': _values(rng, 4)}), False),
		'float_index': (pd.DataFrame({'power': _values(rng, 5)}, index=_values(rng, 5)), True),
		'multiindex':  (pd.DataFrame({'power': _values(rng, 4)},
		                             index=pd.MultiIndex.from_product([[1, 2], ['a', 'b']])), True),
		'int_labels':  (pd.DataFrame(_values(rng, (2, 2))), True),
	}
	for name, (df, index) in frames.items():
		by_pandas = tmp_path / f'{name}_pandas.csv'
		df.to_csv(by_pandas, float_format='%.6e', index=index)
		monkeypatch.setattr(pd.DataFrame, 'to_csv', counting_to_csv)
		ee._write_csv(df, str(tmp_path / f'{name}_writer.csv'), index=index)
		monkeypatch.setattr(pd.DataFrame, 'to_csv', real_to_csv)
		assert by_pandas.read_bytes() == (tmp_path / f'{name}_writer.csv').read_bytes(), name
	assert len(handed_over) == len(frames)


def test_an_event_table_is_written_without_pandas_formatter(tmp_path, monkeypatch):
	def no_to_csv(*args, **kwargs):
		raise AssertionError('the event table went to DataFrame.to_csv')

	rng = np.random.default_rng(11)
	for layout in ('tall', 'wide'):
		df = _probe_dataframe(np.arange(21) * 0.05, _values(rng, (20, 25)), np.ones((20, 25)),
		                      datetime(2022, 8, 19), 25, with_date=True, layout=layout)
		monkeypatch.setattr(pd.DataFrame, 'to_csv', no_to_csv)
		ee._write_csv(df, str(tmp_path / f'{layout}.csv'), index=(layout == 'wide'))
		monkeypatch.undo()


@pytest.mark.parametrize('layout', ['tall', 'wide'])
def test_write_event_csv_writes_what_pandas_wrote(tmp_path, monkeypatch, layout):
	"""The whole of write_event_csv, labels and dropped empty rows included, against itself with pandas writing."""
	rng = np.random.default_rng(13)
	n_time, n_chan = 400, 25
	mean_g = _values(rng, (n_time, n_chan))
	mean_g[rng.random(n_time) < 0.3] = ee.empty_fill_for('B')         # whole empty time bins, dropped from the CSV
	time_bins = np.arange(n_time + 1) * 0.05
	start = datetime(2022, 8, 19, 0, 19, 23, 10000)
	ee.write_event_csv(str(tmp_path / 'writer.csv'), start, time_bins, mean_g, 'B', n_chan, layout)
	monkeypatch.setattr(ee, '_write_csv', lambda df, path, index: df.to_csv(path, float_format='%.6e', index=index))
	ee.write_event_csv(str(tmp_path / 'pandas.csv'), start, time_bins, mean_g, 'B', n_chan, layout)
	assert (tmp_path / 'writer.csv').read_bytes() == (tmp_path / 'pandas.csv').read_bytes()
