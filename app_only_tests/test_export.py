"""Run's output: per-event ffts.csv and graph.png, the bins READMEs, the event images. The spectra are checked
against the synthetic signal itself (the tone's bin, Parseval), and the files against each other (repeatable,
independent of the colour scale and of which outputs were asked for)."""
import os
from datetime import datetime, timedelta

import numpy as np
import apptest

import conftest
import event_export as ee
import exporting as X
import ffttest
import mmsdata
from mmsdata import BurstFile, Segment


def _whole(day):
	return ee.resolve_range(day.date(), None, day.date(), None)


def _settings(root, rng, events, **kw):
	return ee.ExportSettings(**{**dict(root=root, rng=rng, fields=('B', 'E'), lpf_hz=3000, fce=True,
	                                   span=ee.events_span(events)), **kw})


def _tone_day(day, field='B', freq=500.0, amp=1.0, seconds=6.0):
	inst = 'scm' if field == 'B' else 'edp'
	mmsdata.write_all([BurstFile(inst, 1, day.replace(hour=12), [Segment(0, seconds, True, freq, amp)]),
	                   BurstFile('fgm', 1, day.replace(hour=12), [Segment(0, seconds + 1)])], conftest.CDF_DIR)
	rng = _whole(day)
	return rng, ee.find_events(rng, (field,), (1,), **X.QUIET)


def test_request_folder_layout(standard, out_dir):
	_day, rng = standard
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **X.QUIET)
	s = _settings(out_dir, rng, events)
	outcomes, drawn = X.run(s, events)
	assert set(outcomes.values()) == {ee.WRITTEN}
	files = X.files_under(s.top_dir)
	assert 'B_bins_README.md' in files and 'E_bins_README.md' in files
	for ev in events:
		rel = os.path.relpath(ee.event_dir(s.top_dir, ev), s.top_dir).replace(os.sep, '/')
		assert rel.startswith(f'MMS{ev.probe}/{ev.field}/')
		assert f'{rel}/ffts.csv' in files and f'{rel}/graph.png' in files
	images = [f for f in files if f.startswith('event_images/')]
	assert len(images) == len(drawn) == 3 and all(f.endswith('.png') for f in images)
	# named after the events, not the day Find searched (Graham, 2026-12-28)
	start, end = min(ev.start for ev in events), max(ev.end for ev in events)
	assert os.path.basename(s.top_dir) == f'{ee.name_ts(start)}_{ee.name_ts(end)}_BE_pad0.25s_bins25_lpf3000Hz_fce'
	assert not [f for f in files if f.endswith(ee.PARTIAL)]


@apptest.mark.parametrize('field', ['B', 'E'])
@apptest.mark.parametrize('freq', [180.0, 500.0, 1300.0])
def test_tone_lands_in_its_bin(day, out_dir, field, freq):
	rng, (ev,) = _tone_day(day, field, freq)
	s = _settings(out_dir, rng, [ev], fields=(field,), graph=False)
	X.run(s, [ev])
	_labels, v = X.read_tall(X.event_csvs(s.top_dir)[0])
	want = X.channel_of(freq, X.edges(s.top_dir, field))
	assert (v[:, 2:].argmax(axis=1) + 2 == want).all()


@apptest.mark.parametrize('amp', [1.0, 3.0])
def test_power_obeys_parseval(day, out_dir, amp):
	"""|B| = amp (2 + sin): its variance is amp^2 / 2, and the CSV's power summed over frequency must give it."""
	rng, (ev,) = _tone_day(day, 'B', 500.0, amp)
	s = _settings(out_dir, rng, [ev], fields=('B',), lpf_hz=4096, graph=False)
	X.run(s, [ev])
	_labels, v = X.read_tall(X.event_csvs(s.top_dir)[0])
	total = X.integrated_power(v, X.edges(s.top_dir, 'B'))
	assert np.allclose(total, amp ** 2 / 2, rtol=0.01)


def test_rows_step_every_twentieth_of_a_second_inside_the_event(day, out_dir):
	rng, (ev,) = _tone_day(day)
	s = _settings(out_dir, rng, [ev], fields=('B',), graph=False)
	X.run(s, [ev])
	labels, v = X.read_tall(X.event_csvs(s.top_dir)[0])
	times = [datetime.strptime(label, '%Y-%m-%d %H:%M:%S.%f') for label in labels]
	steps = {round((b - a).total_seconds(), 2) for a, b in zip(times, times[1:])}
	assert steps == {0.05}
	assert times[0] >= ev.start - timedelta(seconds=0.05) and times[-1] <= ev.end
	assert v.shape[1] == len(X.edges(s.top_dir, 'B'))
	# a 0.5 s window needs 0.25 s of data on each side: the first centre is 0.25 s in
	assert abs((times[0] - ev.start).total_seconds() - 0.25) <= 0.05


def test_output_is_repeatable_byte_for_byte(standard, out_dir):
	_day, rng = standard
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **X.QUIET)
	a, b = (_settings(os.path.join(out_dir, n), rng, events) for n in 'ab')
	X.run(a, events)
	X.run(b, events)
	files = X.files_under(a.top_dir)
	assert files == X.files_under(b.top_dir)
	for f in files:
		if f.endswith(('.csv', '.md')):
			assert open(os.path.join(a.top_dir, f), 'rb').read() == open(os.path.join(b.top_dir, f), 'rb').read(), f


def test_csv_does_not_depend_on_graphs_or_colour_scale(standard, out_dir):
	_day, rng = standard
	events = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	both = _settings(os.path.join(out_dir, 'both'), rng, events, fields=('B',))
	only = _settings(os.path.join(out_dir, 'only'), rng, events, fields=('B',), graph=False)
	scaled = _settings(os.path.join(out_dir, 'scaled'), rng, events, fields=('B',),
	                   scales={'B': ee.PowerScale(1e-9, 1e-1)})
	for s in (both, only, scaled):
		X.run(s, events)
	ref = [open(p, 'rb').read() for p in X.event_csvs(both.top_dir)]
	for s in (only, scaled):
		assert [open(p, 'rb').read() for p in X.event_csvs(s.top_dir)] == ref


def test_csv_only_and_graph_only(standard, out_dir):
	_day, rng = standard
	events = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	csv_only = _settings(os.path.join(out_dir, 'c'), rng, events, fields=('B',), graph=False)
	graph_only = _settings(os.path.join(out_dir, 'g'), rng, events, fields=('B',), csv=False)
	X.run(csv_only, events)
	X.run(graph_only, events)
	c, g = X.files_under(csv_only.top_dir), X.files_under(graph_only.top_dir)
	assert not [f for f in c if f.endswith('.png')]
	assert not [f for f in g if f.endswith('ffts.csv')]
	assert len([f for f in g if f.endswith('graph.png')]) == len(events)


def test_wide_layout_is_the_tall_one_turned(standard, out_dir):
	import pandas as pd
	_day, rng = standard
	events = ee.find_events(rng, ('B',), (1,), **X.QUIET)[:1]
	tall = _settings(os.path.join(out_dir, 't'), rng, events, fields=('B',), graph=False)
	wide = _settings(os.path.join(out_dir, 'w'), rng, events, fields=('B',), graph=False, layout='wide')
	X.run(tall, events)
	X.run(wide, events)
	labels, v = X.read_tall(X.event_csvs(tall.top_dir)[0])
	w = pd.read_csv(X.event_csvs(wide.top_dir)[0], index_col=0)
	assert list(w.columns[:len(labels)]) == labels
	assert np.array_equal(w.iloc[:, :len(labels)].to_numpy(dtype=float).T, v)


def test_frequency_ceiling_sets_the_bins(day, out_dir):
	rng, (ev,) = _tone_day(day)
	s = _settings(out_dir, rng, [ev], fields=('B',), lpf_hz=1000, graph=False)
	X.run(s, [ev])
	e = X.edges(s.top_dir, 'B')
	assert e[-1] == 1000
	_labels, v = X.read_tall(X.event_csvs(s.top_dir)[0])
	assert v.shape[1] == len(e)


def test_event_shorter_than_a_window_writes_nothing(day, out_dir):
	mmsdata.write_all([BurstFile('scm', 1, day.replace(hour=12), [Segment(0, 0.3)])], conftest.CDF_DIR)
	rng = _whole(day)
	(ev,) = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	s = _settings(out_dir, rng, [ev], fields=('B',))
	outcomes, _ = X.run(s, [ev], images=False)
	assert outcomes[ev] == ee.NO_FFT_ROWS
	assert not os.path.exists(ee.event_dir(s.top_dir, ev))


def test_fce_without_fgm_is_said(day, out_dir):
	mmsdata.write_all([BurstFile('scm', 1, day.replace(hour=12), [Segment(0, 3)])], conftest.CDF_DIR)
	rng = _whole(day)
	(ev,) = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	outcomes, _ = X.run(_settings(out_dir, rng, [ev], fields=('B',)), [ev], images=False)
	assert outcomes[ev] == ee.WRITTEN_NO_FCE


def test_rerun_overwrites_its_events_and_leaves_the_rest(standard, out_dir):
	_day, rng = standard
	events = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	s = _settings(out_dir, rng, events, fields=('B',), graph=False)
	X.run(s, events)
	mine = os.path.join(s.top_dir, 'my_notes.txt')
	open(mine, 'w').write('keep me')
	csv = X.event_csvs(s.top_dir)[0]
	open(csv, 'w').write('stale')
	X.run(s, events[:1])
	assert open(mine).read() == 'keep me'
	assert open(csv).read() != 'stale'


def test_cancel_while_writing_keeps_the_old_files(standard, out_dir):
	_day, rng = standard
	(ev, *_rest) = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	s = _settings(out_dir, rng, [ev], fields=('B',))
	X.run(s, [ev], images=False)
	folder = ee.event_dir(s.top_dir, ev)
	before = {n: open(os.path.join(folder, n), 'rb').read() for n in os.listdir(folder)}
	calls = []

	def cancelled():                        # false through the FFTs, true once the event's CSV is staged
		calls.append(1)
		return any(n.endswith(ee.PARTIAL) for n in os.listdir(folder))

	binned = ee.prepare_export(s, [ev], **X.QUIET)
	assert ee.export_event(s, ev, binned=binned, cancelled=cancelled, **X.QUIET) == ee.DISCARDED
	ee.forget_prepared()
	assert {n: open(os.path.join(folder, n), 'rb').read() for n in os.listdir(folder)} == before
	assert ee.discard_partial_outputs() == []


def test_partials_left_by_a_crash_are_swept(standard, out_dir):
	_day, rng = standard
	events = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	s = _settings(out_dir, rng, events, fields=('B',), graph=False)
	stale = os.path.join(s.top_dir, 'MMS1', 'B', 'old', 'ffts.csv' + ee.PARTIAL)
	os.makedirs(os.path.dirname(stale))
	open(stale, 'w').write('half')
	X.run(s, events)
	assert not os.path.exists(stale)


def test_no_fft_file_is_left_on_disk(standard, out_dir):
	_day, rng = standard
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **X.QUIET)
	X.run(_settings(out_dir, rng, events), events)
	scratch = os.path.join(ee.PICKLE_ROOT, ffttest.FFT_SCRATCH_DIR)
	left = [os.path.join(d, n) for d, _s, ns in os.walk(scratch) for n in ns] if os.path.isdir(scratch) else []
	assert left == []
	assert not [os.path.join(d, n) for d, _s, ns in os.walk(ee.PICKLE_ROOT) for n in ns
	            if os.sep + 'fft' + os.sep in os.path.join(d, n)]


def test_a_cancel_before_any_fft_writes_no_event(standard, out_dir):
	_day, rng = standard
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **X.QUIET)
	s = _settings(out_dir, rng, events)
	result = ee.run_export(s, events, cancelled=lambda: True, **X.QUIET)
	assert result.complete is False and result.outcomes == {}
	assert X.event_csvs(s.top_dir) == []


def test_a_cancel_during_the_ffts_keeps_the_events_written_before_it(standard, out_dir):
	# Graham, 2026-12-28: a cancelled Run keeps "the requested artifacts for the FFTs produced thus far"
	_day, rng = standard
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **X.QUIET)
	s = _settings(out_dir, rng, events)
	written = []
	result = ee.run_export(s, events, cancelled=lambda: bool(written), event_done=lambda i, outcome: written.append(i),
	                       **X.QUIET)
	assert len(written) == 1 and list(result.outcomes) == [events[written[0]]]
	assert X.event_csvs(s.top_dir) == [os.path.join(ee.event_dir(s.top_dir, events[written[0]]), ee.CSV_NAME)]
	assert not [f for f in X.files_under(s.top_dir) if f.endswith(ee.PARTIAL)]
