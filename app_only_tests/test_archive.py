"""The preprocessed archive: with it on, acquisition stores every validated B/E CDF in one SQLite file and deletes
the CDF; every reader then takes the archive's row, and the output is the same byte for byte."""
import os
import sqlite3
from datetime import timedelta

import apptest

import cdaweb
import conftest
import event_export as ee
import exporting as X
import mmsdata
import preproc_archive


@apptest.fixture
def archive_on(settings):
	settings.update('archive', {'enabled': True, 'delete_cdfs': True, 'verify_each_request': False,
	                            'verify_on_launch': False})
	yield settings


def _export(rng, root):
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **X.QUIET)
	s = ee.ExportSettings(root=root, rng=rng, fields=('B', 'E'), lpf_hz=3000, fce=True, graph=False,
	                      span=ee.events_span(events))
	X.run(s, events)
	return events, {os.path.relpath(p, s.top_dir): open(p, 'rb').read() for p in X.event_csvs(s.top_dir)}


def test_archived_output_is_identical_to_the_cdfs(standard, out_dir, settings):
	day, rng = standard
	paths = {f.inst: f.path(conftest.CDF_DIR) for f in mmsdata.standard_day((1,), day)}
	events_cdf, csv_cdf = _export(rng, os.path.join(out_dir, 'cdf'))
	settings.update('archive', {'enabled': True, 'delete_cdfs': True, 'verify_on_launch': False})
	ee.check_coverage(rng, ('B', 'E', 'F'), (1, 2))               # acquisition archives and deletes B and E
	assert not os.path.exists(paths['scm']) and not os.path.exists(paths['edp'])
	assert os.path.exists(paths['fgm']), 'FGM is never archived'
	assert os.path.exists(preproc_archive.db_path(conftest.CDF_DIR))
	assert preproc_archive.archived_only(paths['scm'])
	events_arc, csv_arc = _export(rng, os.path.join(out_dir, 'archive'))
	assert events_arc == events_cdf
	assert csv_arc == csv_cdf and csv_arc


def test_keep_cdfs_setting(day, archive_on):
	archive_on.update('archive', {'delete_cdfs': False})
	(scm, *_rest) = conftest.write_day(day, (1,))
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	ee.check_coverage(rng, ('B',), (1,))
	assert os.path.exists(scm)
	assert preproc_archive.current(scm)


def test_archived_file_is_not_downloaded_again(day, archive_on, fake):
	files = [f for f in mmsdata.standard_day((1,), day) if f.inst == 'scm']
	fake.add(files)
	assert cdaweb.download('scm', 'scb', (1,), day, day + timedelta(days=1), conftest.CDF_DIR,
	                       log=lambda *a: None) == cdaweb.OK
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	ee.check_coverage(rng, ('B',), (1,))
	assert not os.path.exists(files[0].path(conftest.CDF_DIR))
	n = len(fake.downloads())
	assert cdaweb.download('scm', 'scb', (1,), day, day + timedelta(days=1), conftest.CDF_DIR,
	                       log=lambda *a: None) == cdaweb.OK
	assert len(fake.downloads()) == n


def test_a_damaged_row_is_caught_and_dropped(day, archive_on):
	(scm, *_rest) = conftest.write_day(day, (1,))
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	ee.check_coverage(rng, ('B',), (1,))
	name = os.path.basename(scm)
	db = preproc_archive.db_path(conftest.CDF_DIR)
	con = sqlite3.connect(db)
	table = preproc_archive.table()
	(blob,) = con.execute(f'SELECT signal_blob FROM {table} WHERE name = ?', (name,)).fetchone()
	damaged = bytes(blob[:20]) + bytes([blob[20] ^ 0xFF]) + bytes(blob[21:])
	con.execute(f'UPDATE {table} SET signal_blob = ? WHERE name = ?', (damaged, name))
	con.commit()
	con.close()
	# A request's check skips rows already checked this session (each row is checked when stored); the scan
	# re-reads every row, as the background scan does lap after lap.
	assert preproc_archive.verify_request([scm], log=lambda *a: None)['deleted_names'] == []
	out = preproc_archive.verify_archive(conftest.CDF_DIR, log=lambda *a: None, pause=False)
	assert name in out['deleted_names']
	assert not preproc_archive.current(scm)
	assert not os.path.exists(scm)                     # so its range counts as missing: Find events offers it
	assert ee.check_coverage(rng, ('B',), (1,))[(1, 'B')] == 0


def test_forget_drops_rows(day, archive_on):
	(scm, *_rest) = conftest.write_day(day, (1,))
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	ee.check_coverage(rng, ('B',), (1,))
	assert preproc_archive.current(scm)
	preproc_archive.forget(conftest.CDF_DIR, [os.path.basename(scm)], log=lambda *a: None)
	assert not preproc_archive.current(scm)


def test_archive_off_ignores_the_archive(day, settings):
	assert not preproc_archive.enabled()
	assert preproc_archive.scan(conftest.CDF_DIR, 'scm', 'scb', 1) == []
