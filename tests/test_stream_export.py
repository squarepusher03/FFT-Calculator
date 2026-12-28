"""
The streamed Run (2026-12-28, Graham: "You should be producing the FFTs, then the artifacts, then dropping the
outputted FFTs from memory", and a cancelled Run keeps "the requested artifacts for the FFTs produced thus far").

run_export writes each event and event image as soon as its windows' FFTs are complete, then drops their grids.
These tests hold it to what prepare_export + export_event + write_event_images wrote, byte for byte, and check
the order, the drops and the cancel. Synthetic CDFs in tmp_path, on the real pool.

    python -m pytest -q tests/test_stream_export.py
"""
import multiprocessing
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('MPLBACKEND', 'Agg')

import event_export as ee
import event_images as ei
import ffttest

PROBES = (1, 2)


@pytest.fixture(autouse=True)
def fresh_registries(monkeypatch):
	monkeypatch.setattr(ffttest, '_fft_scratch_roots', set())
	monkeypatch.setattr(ffttest, '_fft_scratch_users', {})
	monkeypatch.setattr(ee, '_writing', set())


@pytest.fixture
def request_data(tmp_path, monkeypatch):
	"""MMS1 B files at 0 s, 4 s and 20 s and an MMS2 B file at 0 s; three events, two event images. The first
	image's MMS1 window is the first event's own window, so the two share one grid."""
	pytest.importorskip('spacepy.pycdf')
	from test_direct_cdf import T, write_cdf
	data = str(tmp_path / 'pydata')
	write_cdf(data, 'B', '20210223100000', T(0), 32800)
	write_cdf(data, 'B', '20210223100004', T(0), 32736, first=32800)
	write_cdf(data, 'B', '20210223100020', T(20), 32800)
	write_cdf(data, 'B', '20210223100000', T(0), 32800, probe=2)
	monkeypatch.setattr(ee, 'DATA_DIR', data)
	monkeypatch.setattr(ee, 'PICKLE_ROOT', str(tmp_path / 'cache'))
	monkeypatch.setattr(ffttest, 'MAX_POOL_WORKERS', 2)
	events = [ee.Event(1, 'B', T(0.5), T(3.5), False, False), ee.Event(1, 'B', T(20.5), T(23.5), False, False),
	          ee.Event(2, 'B', T(1), T(3), False, False)]
	plans = ei.plan_images(events)
	assert [(plan.start, plan.end) for plan in plans] == [(T(0.5), T(3.5)), (T(20.5), T(23.5))]
	return events, plans


def _settings(root, events):
	rng = ee.RequestRange(events[0].start.replace(second=0, microsecond=0), events[1].end.replace(minute=59))
	return ee.ExportSettings(root=str(root), rng=rng, fields=('B',), lpf_hz=3000, fce=False,
	                         span=ee.events_span(events))


def _tree(top):
	out = {}
	for folder, _dirs, names in os.walk(top):
		for name in names:
			with open(os.path.join(folder, name), 'rb') as fh:
				out[os.path.relpath(os.path.join(folder, name), top)] = fh.read()
	return out


def _quiet(*_args, **_kw):
	pass


def test_the_streamed_run_writes_what_the_batch_path_wrote(tmp_path, request_data):
	events, plans = request_data
	old = _settings(tmp_path / 'old', events)
	store = ee.prepare_export(old, events, log=_quiet, extra_windows=ei.fft_windows(plans, PROBES))
	for event in events:
		ee.export_event(old, event, log=_quiet, binned=store)
	ei.write_event_images(old, plans, PROBES, log=_quiet, binned=store)
	ee.forget_prepared()

	new = _settings(tmp_path / 'new', events)
	result = ee.run_export(new, events, plans=plans, probes=PROBES, log=_quiet)
	assert result.complete and not result.discarded
	assert set(result.outcomes) == set(events) and len(result.images) == 2
	old_tree, new_tree = _tree(old.top_dir), _tree(new.top_dir)
	assert sum(name.endswith(ee.CSV_NAME) for name in new_tree) == 3
	assert sum(name.endswith('.png') for name in new_tree) == 5          # 3 graphs + 2 event images
	assert new_tree == old_tree
	assert multiprocessing.active_children() == []


def test_the_file_jobs_run_in_time_order_across_probes(tmp_path, request_data, monkeypatch):
	events, plans = request_data
	order = []
	real_imap = ffttest._pool_imap

	def spy(fn, jobs, *args, **kw):
		jobs = list(jobs)
		order.extend((job[1][0][1][0], job[0][0][2]) for job in jobs)       # (field, file time) per job
		return real_imap(fn, jobs, *args, **kw)

	monkeypatch.setattr(ffttest, '_pool_imap', spy)
	ee.run_export(_settings(tmp_path, events), events, plans=plans, probes=PROBES, log=_quiet)
	times = [file_time for _field, file_time in order]
	assert len(times) == 3 and times == sorted(times)      # MMS1 and MMS2 at 0 s, then MMS1 at 20 s


def test_an_event_is_written_while_later_files_are_still_to_come(tmp_path, request_data):
	events, plans = request_data
	seen = []
	ee.run_export(_settings(tmp_path, events), events, plans=plans, probes=PROBES, log=_quiet,
	              progress=lambda files_done, n_files, n_written, n_artifacts: seen.append(
		              (files_done, n_files, n_written, n_artifacts)))
	first_written = next(entry for entry in seen if entry[2] >= 1)
	assert first_written[0] < first_written[1] == 3        # written before the last of the 3 files was in
	assert seen[-1] == (3, 3, 5, 5)


def test_each_grid_is_dropped_once_everything_that_reads_it_is_written(tmp_path, request_data, monkeypatch):
	events, plans = request_data
	log = []
	stores = []
	real_drop, real_export, real_images = ee.BinnedFfts.drop, ee.export_event, ei.write_event_images

	def drop(self, *key):
		stores.append(self)
		log.append(('drop', key))
		real_drop(self, *key)

	def export(settings, event, **kw):
		log.append(('event', (event.field, event.probe, event.start, event.end)))
		return real_export(settings, event, **kw)

	def images(settings, image_plans, probes, **kw):
		(plan,) = image_plans
		keys = [(plan.field, probe, plan.start, plan.end) for probe in probes]
		assert all(kw['binned'].has(*key) for key in keys)    # every probe's window is complete before it is drawn
		log.append(('image', tuple(keys)))
		return real_images(settings, image_plans, probes, **kw)

	monkeypatch.setattr(ee.BinnedFfts, 'drop', drop)
	monkeypatch.setattr(ee, 'export_event', export)
	monkeypatch.setattr(ei, 'write_event_images', images)
	ee.run_export(_settings(tmp_path, events), events, plans=plans, probes=PROBES, log=_quiet)

	store = stores[0]
	assert len(store) == 0                                  # nothing is held once the Run ends
	dropped = [key for kind, key in log if kind == 'drop']
	reads = {key for kind, keys in log if kind == 'image' for key in keys} | \
	        {key for kind, key in log if kind == 'event'}
	assert sorted(dropped) == sorted(reads) and len(dropped) == len(set(dropped))
	# The first event's window is the first image's MMS1 window: dropped only after both are written.
	shared = (events[0].field, 1, events[0].start, events[0].end)
	drop_at = log.index(('drop', shared))
	assert log.index(('event', shared)) < drop_at
	assert next(n for n, (kind, keys) in enumerate(log) if kind == 'image' and shared in keys) < drop_at


def test_a_cancel_during_the_ffts_keeps_what_was_written(tmp_path, request_data):
	events, plans = request_data
	cancel = threading.Event()
	done = []

	def event_done(i, outcome):
		done.append(i)
		cancel.set()                                       # the cancel comes once the first event is written

	settings = _settings(tmp_path, events)
	seen = []
	result = ee.run_export(settings, events, plans=plans, probes=PROBES, log=_quiet, cancelled=cancel.is_set,
	                       event_done=event_done, progress=lambda *counts: seen.append(counts))
	assert done == [0] and list(result.outcomes) == [events[0]]
	assert not result.complete and not result.discarded and result.images == []
	tree = _tree(settings.top_dir)
	first = os.path.relpath(ee.event_dir(settings.top_dir, events[0]), settings.top_dir)
	assert sorted(name for name in tree if not name.endswith('_README.md')) == \
	       sorted([os.path.join(first, ee.CSV_NAME), os.path.join(first, ee.PNG_NAME)])
	assert not any(name.endswith(ee.PARTIAL) for name in tree)
	assert max(files_done for files_done, *_rest in seen) < 3           # the last file was never folded in
	assert multiprocessing.active_children() == []


def test_the_event_being_written_when_the_cancel_comes_is_deleted(tmp_path, request_data, monkeypatch):
	events, plans = request_data
	cancel = threading.Event()
	real_csv = ee.write_event_csv
	calls = []

	def write_csv(*args, **kw):
		calls.append(args[1])
		path = real_csv(*args, **kw)
		if len(calls) == 2:
			cancel.set()                                   # while the second event is being written
		return path

	monkeypatch.setattr(ee, 'write_event_csv', write_csv)
	settings = _settings(tmp_path, events)
	result = ee.run_export(settings, events, plans=plans, probes=PROBES, log=_quiet, cancelled=cancel.is_set)
	second = next(event for event in events if event.start == calls[1])
	assert result.discarded == [second] and list(result.outcomes) == [events[0]]
	assert os.listdir(ee.event_dir(settings.top_dir, second)) == []       # its partials were deleted
	assert sorted(os.listdir(ee.event_dir(settings.top_dir, events[0]))) == [ee.CSV_NAME, ee.PNG_NAME]
	assert not result.complete
