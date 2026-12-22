"""Find events: quality-good segments of each CDF, merged across short gaps, never across long ones; short runs,
quality-bad samples and zeroed edges never count; the range clips; overlapping files join at their seam; probes
group; FGM coverage."""
from datetime import datetime, timedelta

import apptest

import conftest
import event_export as ee
import mmsdata
from mmsdata import BurstFile, Segment

QUIET = dict(log=lambda *a: None)


def _write(*files):
	return mmsdata.write_all(files, conftest.CDF_DIR)


def _whole(day):
	return ee.resolve_range(day.date(), None, day.date(), None)


def _spans(events):
	return [((e.start - e.start.replace(hour=12, minute=0, second=0, microsecond=0)).total_seconds(),
	         round(e.duration_s, 2)) for e in events]


def test_standard_day_events(standard):
	day, rng = standard
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **QUIET)
	b1 = [e for e in events if e.probe == 1 and e.field == 'B']
	e1 = [e for e in events if e.probe == 1 and e.field == 'E']
	assert len(events) == 6
	# B: the ZZZ edge (0-0.5 s) is not data; the 3 s gap splits two events
	assert [round(s, 2) for s, _d in _spans(b1)] == [0.5, 7.5]
	assert [d for _s, d in _spans(b1)] == [4.0, 3.0]
	# E: the 0.5 s quality-0 hole is inside one event
	assert len(e1) == 1 and _spans(e1)[0] == (0.0, 8.0)
	assert all(not e.clipped_start and not e.clipped_end for e in events)
	assert events == sorted(events, key=lambda e: (e.start, e.probe, e.field))


@apptest.mark.parametrize('gap_s, n_events', [(0.2, 1), (1.0, 1), (2.0, 2), (5.0, 2)])
def test_event_gap(day, gap_s, n_events):
	t = day.replace(hour=12)
	_write(BurstFile('scm', 1, t, [Segment(0, 3), Segment(3 + gap_s, 3)]))
	events = ee.find_events(_whole(day), ('B',), (1,), **QUIET)
	assert len(events) == n_events


def test_gap_of_two_seconds_always_splits_e_too(day):
	t = day.replace(hour=12)
	_write(BurstFile('edp', 1, t, [Segment(0, 3), Segment(3, 2.0, False), Segment(5, 3)]))
	assert len(ee.find_events(_whole(day), ('E',), (1,), **QUIET)) == 2


@apptest.mark.parametrize('n, counts', [(9, False), (10, True), (40, True)])
def test_short_runs_never_count(day, n, counts):
	t = day.replace(hour=12)
	_write(BurstFile('scm', 1, t, [Segment(0, 3), Segment(10, 0, samples=n)]))
	events = ee.find_events(_whole(day), ('B',), (1,), **QUIET)
	assert len(events) == (2 if counts else 1)


def test_a_lone_sample_does_not_move_an_event_edge(day):
	t = day.replace(hour=12)
	_write(BurstFile('scm', 1, t, [Segment(0.0, 0, samples=3), Segment(0.5, 3)]))
	(ev,) = ee.find_events(_whole(day), ('B',), (1,), **QUIET)
	assert ev.start == t + timedelta(seconds=0.5)


@apptest.mark.parametrize('quality, counts', [(3, True), (2, True), (1, False), (0, False)])
def test_edp_quality_tiers(day, quality, counts):
	t = day.replace(hour=12)
	_write(BurstFile('edp', 1, t, [Segment(0, 3, quality=quality)]))
	assert bool(ee.find_events(_whole(day), ('E',), (1,), **QUIET)) is counts


def test_zzz_flagged_data_is_never_good(day):
	t = day.replace(hour=12)
	_write(BurstFile('scm', 1, t, [Segment(0, 3, False)]))
	assert ee.find_events(_whole(day), ('B',), (1,), **QUIET) == []


def test_range_cuts_an_event_and_flags_it(standard):
	day, _ = standard
	rng = ee.resolve_range(day.date(), ee.parse_time_text('12:00:02'), day.date(), ee.parse_time_text('12:00:03'))
	(ev,) = ee.find_events(rng, ('B',), (1,), **QUIET)
	assert (ev.start, ev.end) == (rng.start, rng.end)
	assert ev.clipped_start and ev.clipped_end


def test_events_outside_the_range_are_left_out(standard):
	day, _ = standard
	rng = ee.resolve_range(day.date(), ee.parse_time_text('12:00:05'), day.date(), ee.parse_time_text('12:00:07'))
	assert ee.find_events(rng, ('B',), (1,), **QUIET) == []


def test_overlapping_files_join_as_a_union(day):
	"""A later file whose data starts before the earlier one's ends: the event runs to the later file's end."""
	t = day.replace(hour=12)
	_write(BurstFile('scm', 1, t, [Segment(0, 10)]), BurstFile('scm', 1, t + timedelta(seconds=6), [Segment(0, 14)]))
	(ev,) = ee.find_events(_whole(day), ('B',), (1,), **QUIET)
	assert ev.start == t
	assert abs((ev.end - (t + timedelta(seconds=20))).total_seconds()) < 0.01


def test_event_spanning_two_files(day):
	t = day.replace(hour=12)
	_write(BurstFile('scm', 1, t, [Segment(0, 5)]), BurstFile('scm', 1, t + timedelta(seconds=5.5), [Segment(0, 5)]))
	(ev,) = ee.find_events(_whole(day), ('B',), (1,), **QUIET)
	assert round(ev.duration_s, 1) == 10.5


def test_a_file_from_before_the_range_counts_when_its_data_reaches_in(day):
	t = day.replace(hour=23, minute=59, second=55)
	_write(BurstFile('scm', 1, t, [Segment(0, 10)]))
	nxt = day + timedelta(days=1)
	rng = ee.resolve_range(nxt.date(), None, nxt.date(), None)
	(ev,) = ee.find_events(rng, ('B',), (1,), **QUIET)
	assert ev.start == nxt and ev.clipped_start


def test_no_files_no_events(day):
	assert ee.find_events(_whole(day), ('B', 'E'), (3,), **QUIET) == []


def test_without_probes_and_grouping(standard):
	_day, rng = standard
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **QUIET)
	assert {e.probe for e in ee.without_probes(events, {2})} == {1}
	groups = ee.group_events(events)
	assert [(g.field, g.probes) for g in groups] == [('E', (1, 2)), ('B', (1, 2)), ('B', (1, 2))]
	g = groups[1]
	assert g.start == min(m.start for m in g.members) and g.end == max(m.end for m in g.members)
	per_probe = g.as_events()
	assert [e.probe for e in per_probe] == [1, 2]
	assert all((e.start, e.end) == (g.start, g.end) for e in per_probe)


def test_grouping_does_not_creep_along_a_chain():
	t = datetime(2020, 1, 1)
	evs = [ee.Event(p, 'B', t + timedelta(seconds=1.5 * i), t + timedelta(seconds=10), False, False)
	       for i, p in enumerate((1, 2, 3))]
	groups = ee.group_events(evs)
	assert [g.probes for g in groups] == [(1, 2), (3,)]


def test_fgm_coverage_full_partial_none(day):
	t = day.replace(hour=12)
	_write(BurstFile('scm', 1, t, [Segment(0, 10)]), BurstFile('fgm', 1, t, [Segment(0, 12)]),
	       BurstFile('scm', 2, t, [Segment(0, 10)]), BurstFile('fgm', 2, t, [Segment(0, 4), Segment(7, 5)]),
	       BurstFile('scm', 3, t, [Segment(0, 10)]))
	rng = _whole(day)
	events = ee.find_events(rng, ('B',), (1, 2, 3), **QUIET)
	cov = {e.probe: c for e, c in ee.fgm_coverage(events, rng, **QUIET).items()}
	assert cov[1].state == ee.FGM_FULL and cov[1].percent == 100
	assert cov[2].state == ee.FGM_PARTIAL and 60 <= cov[2].percent <= 75 and len(cov[2].gaps) == 1
	assert cov[3].state == ee.FGM_NONE and cov[3].percent == 0


def test_fgm_gap_shorter_than_the_event_gap_does_not_count():
	t = datetime(2020, 1, 1)
	runs = [(t, t + timedelta(seconds=4)), (t + timedelta(seconds=5), t + timedelta(seconds=10))]
	assert ee.coverage_of(t, t + timedelta(seconds=10), runs).state == ee.FGM_FULL
