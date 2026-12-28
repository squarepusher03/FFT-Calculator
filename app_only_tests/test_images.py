"""Event images: one PNG per group of events starting within 5 s, every requested probe stacked on one time axis;
a much longer event gets its own image too; a probe with nothing there gets a 'No data' row."""
import os
from datetime import datetime, timedelta

import conftest
import event_export as ee
import event_images
import exporting as X
import mmsdata
from mmsdata import BurstFile, Segment

T = datetime(2020, 5, 5, 12)


def _ev(probe, start_s, dur_s, field='B'):
	return ee.Event(probe, field, T + timedelta(seconds=start_s), T + timedelta(seconds=start_s + dur_s), False, False)


def test_events_starting_within_five_seconds_share_an_image():
	plans = event_images.plan_images([_ev(1, 0, 3), _ev(2, 4, 3), _ev(3, 9, 3)])
	assert [(p.kind, [m.probe for m in p.members]) for p in plans] == [('group', [1, 2]), ('group', [3])]
	assert plans[0].end == T + timedelta(seconds=7)
	assert plans[0].name == 'MMS1_2020-05-05-12H-00M-00.00S.png'


def test_a_long_event_gets_its_own_image_as_well():
	long, short = _ev(1, 0, 10), _ev(2, 1, 4)
	plans = event_images.plan_images([long, short])
	kinds = {p.kind: p for p in plans}
	assert set(kinds) == {'long', 'group'}
	assert kinds['long'].anchor == long and (kinds['long'].start, kinds['long'].end) == (long.start, long.end)
	assert kinds['group'].anchor == short and kinds['group'].name != kinds['long'].name


def test_fields_are_planned_apart():
	plans = event_images.plan_images([_ev(1, 0, 3, 'E'), _ev(1, 0, 3, 'B')])
	assert [p.field for p in plans] == ['B', 'E']


def test_every_probe_gets_the_image_windows():
	plans = event_images.plan_images([_ev(1, 0, 3)])
	assert set(event_images.fft_windows(plans, (1, 2, 3))) == {('B', 1), ('B', 2), ('B', 3)}


def test_a_probe_without_data_still_gets_its_row(day, out_dir):
	mmsdata.write_all([BurstFile('scm', 1, day.replace(hour=12), [Segment(0, 3)])], conftest.CDF_DIR)
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	events = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	s = ee.ExportSettings(root=out_dir, rng=rng, fields=('B',), lpf_hz=3000, fce=False, span=ee.events_span(events))
	_outcomes, drawn = X.run(s, events, probes=(1, 2, 3))
	(plan, path), = drawn
	assert path and os.path.exists(path)
	assert os.path.dirname(path) == os.path.join(s.top_dir, event_images.IMAGES_DIR, 'B')
	from PIL import Image
	one = os.path.join(out_dir, 'one')
	s1 = ee.ExportSettings(root=one, rng=rng, fields=('B',), lpf_hz=3000, fce=False, span=ee.events_span(events))
	(_p, path1), = X.run(s1, events, probes=(1,))[1]
	assert Image.open(path).size[1] > 2 * Image.open(path1).size[1]          # three rows, not one


def test_cancel_before_an_image_writes_none(standard, out_dir):
	_day, rng = standard
	events = ee.find_events(rng, ('B',), (1, 2), **X.QUIET)
	s = ee.ExportSettings(root=out_dir, rng=rng, fields=('B',), lpf_hz=3000, fce=False, span=ee.events_span(events))
	plans = event_images.plan_images(events)
	binned = ee.prepare_export(s, events, extra_windows=event_images.fft_windows(plans, (1, 2)), **X.QUIET)
	assert event_images.write_event_images(s, plans, (1, 2), cancelled=lambda: True, binned=binned, **X.QUIET) == []
	ee.forget_prepared()
	assert not os.path.exists(os.path.join(s.top_dir, event_images.IMAGES_DIR, 'B')) or \
		os.listdir(os.path.join(s.top_dir, event_images.IMAGES_DIR, 'B')) == []
