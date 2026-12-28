"""Describing a request: typed times, the range, the folder and file names, the frequency ceiling, export settings."""
from datetime import date, datetime, time

import os

import apptest

import event_export as ee


@apptest.mark.parametrize('text, expected', [
	('', None), ('   ', None), (None, None),
	('9:05', time(9, 5)), ('09:05:07', time(9, 5, 7)),
	('23:59:59.9', time(23, 59, 59, 900000)), ('00:00:00.05', time(0, 0, 0, 50000)),
])
def test_parse_time_text(text, expected):
	assert ee.parse_time_text(text) == expected


@apptest.mark.parametrize('text', ['24:00', '12:60', '12:00:61', '12', 'noon', '12:00:00.123'])
def test_parse_time_text_refuses(text):
	with apptest.raises(ValueError):
		ee.parse_time_text(text)


def test_blank_end_time_includes_the_whole_end_day():
	rng = ee.resolve_range(date(2021, 2, 23), None, date(2021, 2, 24), None)
	assert rng.start == datetime(2021, 2, 23)
	assert rng.end == datetime(2021, 2, 25)
	assert rng.whole_days and rng.last_day == date(2021, 2, 24)


def test_typed_end_time_is_taken_literally():
	rng = ee.resolve_range(date(2021, 2, 23), time(10), date(2021, 2, 23), time(10, 30))
	assert (rng.start, rng.end) == (datetime(2021, 2, 23, 10), datetime(2021, 2, 23, 10, 30))
	assert not rng.whole_days


def test_end_before_start_is_refused():
	with apptest.raises(ValueError):
		ee.resolve_range(date(2021, 2, 23), time(10), date(2021, 2, 23), time(9))


def _event(probe, start, end, field='B'):
	return ee.Event(probe, field, start, end, False, False)


def test_folder_names():
	# The request folder spans the earliest selected event's start to the latest one's end (Graham, 2026-12-28)
	events = [_event(2, datetime(2021, 2, 23, 22, 0), datetime(2021, 2, 23, 22, 30)),
	          _event(1, datetime(2021, 2, 23, 21, 24, 55, 59999), datetime(2021, 2, 23, 21, 53, 0, 999999)),
	          _event(1, datetime(2021, 2, 24, 1, 0), datetime(2021, 2, 24, 2, 10, 2, 400000), 'E')]
	assert ee.top_folder_name(ee.events_span(events), ('E', 'B'), 3000, True) == \
		'2021-02-23-21H-24M-55.05S_2021-02-24-02H-10M-02.40S_BE_pad0.25s_bins25_lpf3000Hz_fce'
	assert ee.top_folder_name(ee.events_span(events[:1]), ('B',), 2000, False) == \
		'2021-02-23-22H-00M-00.00S_2021-02-23-22H-30M-00.00S_B_pad0.25s_bins25_lpf2000Hz'
	assert ee.event_folder_name(datetime(2021, 2, 23, 21, 24, 55, 59999), datetime(2021, 2, 23, 21, 53, 0, 999999)) == \
		'2021-02-23-21H-24M-55.05S_2021-02-23-21H-53M-00.99S'


def test_timestamps_truncate_to_hundredths():
	assert ee.label_ts(datetime(2021, 2, 23, 1, 2, 3, 999999)) == '2021-02-23 01:02:03.99'


def test_fields_suffix():
	assert ee.fields_suffix(('E', 'B')) == 'BE'
	with apptest.raises(ValueError):
		ee.fields_suffix(())


def test_frequency_ceiling_bounds():
	assert ee.lpf_bounds() == (100, 4096)                   # Nyquist of 8192 Hz on the 2 Hz grid
	assert ee.lpf_bounds(fs=16384) == (100, 8192)


def _settings(**kw):
	rng = ee.resolve_range(date(2021, 2, 23), None, date(2021, 2, 23), None)
	span = (datetime(2021, 2, 23, 21, 24, 55, 59999), datetime(2021, 2, 23, 21, 53, 0, 999999))
	base = dict(root='/tmp/x', rng=rng, fields=('B',), lpf_hz=3000, fce=False, span=span)
	return ee.ExportSettings(**{**base, **kw})


@apptest.mark.parametrize('kw, message', [
	(dict(lpf_hz=50), 'frequency ceiling'), (dict(lpf_hz=5000), 'frequency ceiling'),
	(dict(layout='diagonal'), 'layout'), (dict(csv=False, graph=False), 'CSV, the graph or both'),
	(dict(fields=()), 'at least one field'),
])
def test_export_settings_refuse(kw, message):
	with apptest.raises(ValueError, match=message):
		_settings(**kw).validate()


def test_power_scale_is_validated():
	with apptest.raises(ValueError):
		ee.PowerScale(1e-2, 1e-6)
	_settings(scales={'B': ee.PowerScale(1e-8, 1e-2)}).validate()


def test_top_dir_is_under_the_chosen_root():
	s = _settings()
	assert s.top_dir == os.path.join('/tmp/x', '2021-02-23-21H-24M-55.05S_2021-02-23-21H-53M-00.99S_B_pad0.25s_bins25_'
	                                           'lpf3000Hz')
