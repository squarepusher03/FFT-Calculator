"""The event window, the real one, offscreen: Find events, the list, selection, Run, its questions, Cancel, the
Settings tab and the settings it saves on close."""
import json
import os

import apptest

apptest.importorskip('PyQt5')

import conftest
import event_export as ee
import exporting as X
import mmsdata
import windowing as W
from mmsdata import BurstFile, Segment

apptestmark = apptest.mark.window


@apptest.fixture
def window(qapp, settings, monkeypatch, out_dir):
	import event_window as ew
	dialogs = W.Dialogs(monkeypatch, folder=out_dir)
	w = ew.EventWindow()
	w.dialogs = dialogs
	w.show()
	yield w
	W.wait_idle(w)
	w.close()
	w.deleteLater()
	qapp.processEvents()


def test_opens_with_two_tabs_and_the_log(window):
	assert window.windowTitle() == 'FFT Calculator'
	assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == ['Events', 'Settings']
	assert not window.run_btn.isEnabled()
	assert 'Press Find events' in window.status_label.text()


def test_find_lists_every_event(window, standard):
	day, _rng = standard
	W.ask(window, day)
	W.find(window)
	table = W.rows(window)
	assert len(table) == 6
	assert [r[0] for r in table].count('MMS1') == 3 and [r[1] for r in table].count('B') == 4
	assert all(r[2] == '● 100%' for r in table), 'FGM covers every event'
	assert table[0][3] == f'{day:%Y-%m-%d} 12:00:00.00' and table[0][5] == '8.00'
	assert window.events_status.text().startswith('6 event(s).')


def test_warning_rows_name_what_is_missing(window, day):
	mmsdata.write_all([BurstFile('scm', 1, day.replace(hour=12), [Segment(0, 3)]),
	                   BurstFile('scm', 2, day.replace(hour=12), [Segment(0, 3, False)])], conftest.CDF_DIR)
	window.dialogs.answers = ["Don't download", 'Run with what is on disk']
	W.ask(window, day, fields=('B',), probes=(1, 2, 3))
	W.find(window)
	text = [r[0] for r in W.rows(window)]
	assert any('MMS2 B (SCM): 1 file(s), but no quality-good data' in t for t in text)
	assert any('MMS3 B (SCM): no local data files' in t for t in text)
	assert window.dialogs.titles()[:2] == ['Missing data', 'Missing data']


def test_declining_both_questions_lists_nothing(window, day):
	window.dialogs.answers = ["Don't download", 'Cancel']
	W.ask(window, day, fields=('B',), probes=(4,))
	W.find(window)
	assert window.table.rowCount() == 0 and not window._listed


def test_missing_data_is_downloaded_and_listed(window, day, fake):
	files = mmsdata.standard_day((1,), day)
	fake.add(files)
	window.dialogs.answers = ['Download']
	W.ask(window, day, probes=(1,))
	W.find(window)
	for f in files:
		assert os.path.exists(f.path(conftest.CDF_DIR))
	assert len(W.rows(window)) == 3


def test_grouping_and_leaving_probes_out_need_no_new_search(window, standard, monkeypatch):
	day, _rng = standard
	W.ask(window, day)
	W.find(window)
	calls = []
	monkeypatch.setattr(ee, 'find_events', lambda *a, **k: calls.append(1) or [])
	window.group_box.setChecked(True)
	table = W.rows(window)
	assert len(table) == 3 and window.table.horizontalHeaderItem(0).text() == 'Probes'
	assert all(r[0] == '1, 2' for r in table)
	window.group_box.setChecked(False)
	window.include_boxes[2].setChecked(False)
	assert {r[0] for r in W.rows(window)} == {'MMS1'}
	assert calls == []


def test_changing_the_request_clears_the_list(window, standard):
	day, _rng = standard
	W.ask(window, day)
	W.find(window)
	window.probe_boxes[3].setChecked(True)
	assert window.table.rowCount() == 0
	assert 'press Find events' in window.events_status.text()


def test_run_writes_the_request_folder(window, standard, out_dir):
	day, rng = standard
	W.ask(window, day)
	W.find(window)
	W.run(window)
	top = os.path.join(out_dir, ee.top_folder_name(rng, ('B', 'E'), window.lpf.value(), window._fce_on()))
	files = X.files_under(top)
	assert len([f for f in files if f.endswith('ffts.csv')]) == 6
	assert len([f for f in files if f.endswith('graph.png')]) == 6
	assert len([f for f in files if f.startswith('event_images/')]) == 3
	(summary,) = window.dialogs.texts('Export finished')
	assert summary.startswith('6 of 6 event folder(s) written to:')
	assert '3 of 3 event image(s) drawn' in summary


def test_run_output_equals_the_backend(window, standard, out_dir):
	"""What the window writes is what event_export writes for the same request."""
	day, rng = standard
	W.ask(window, day)
	W.find(window)
	window.graph_box.setChecked(False)
	W.run(window)
	top = os.path.join(out_dir, ee.top_folder_name(rng, ('B', 'E'), window.lpf.value(), False))
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **X.QUIET)
	s = ee.ExportSettings(root=os.path.join(out_dir, 'backend'), rng=rng, fields=('B', 'E'),
	                      lpf_hz=window.lpf.value(), fce=False, graph=False)
	X.run(s, events)
	ours = {os.path.relpath(p, top): open(p, 'rb').read() for p in X.event_csvs(top)}
	theirs = {os.path.relpath(p, s.top_dir): open(p, 'rb').read() for p in X.event_csvs(s.top_dir)}
	assert ours == theirs and len(ours) == 6


def test_run_output_obeys_parseval(window, day, out_dir):
	"""Through the window: each row's power summed over frequency is the signal's mean square (test_parseval)."""
	import numpy as np
	seg = Segment(0, 6.0, tones=[(600.0, 1.0), (2500.0, 0.5)])
	mmsdata.write_all([BurstFile('scm', 1, day.replace(hour=12), [seg]),
	                   BurstFile('fgm', 1, day.replace(hour=12), [Segment(0, 7.0)])], conftest.CDF_DIR)
	W.ask(window, day, fields=('B',), probes=(1,))
	W.find(window)
	window.lpf.setValue(window.lpf.maximum())
	window.graph_box.setChecked(False)
	W.run(window)
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	top = os.path.join(out_dir, ee.top_folder_name(rng, ('B',), window.lpf.value(), False))
	(csv,) = X.event_csvs(top)
	power = X.integrated_power(X.read_tall(csv)[1], X.edges(top, 'B'))
	assert len(power) > 50
	np.testing.assert_allclose(power, seg.mean_square(), rtol=0.01)


def test_grouped_run_writes_every_probe_over_the_group_window(window, standard, out_dir):
	day, rng = standard
	W.ask(window, day, fields=('B',))
	W.find(window)
	window.group_box.setChecked(True)
	W.run(window)
	top = os.path.join(out_dir, ee.top_folder_name(rng, ('B',), window.lpf.value(), window._fce_on()))
	names = sorted(os.path.basename(os.path.dirname(p)) for p in X.event_csvs(top))
	assert len(names) == 4 and names[0] == names[1] and names[2] == names[3], 'one folder name per group, per probe'


def test_existing_folder_asks_first(window, standard, out_dir):
	day, rng = standard
	W.ask(window, day, fields=('B',), probes=(1,))
	W.find(window)
	W.run(window)
	csv = X.event_csvs(os.path.join(out_dir, ee.top_folder_name(rng, ('B',), window.lpf.value(), window._fce_on())))[0]
	open(csv, 'w').write('mine')
	window.dialogs.answers = ['No']
	W.run(window)
	assert 'Folder already exists' in window.dialogs.titles()
	assert open(csv).read() == 'mine'
	window.dialogs.answers = ['Yes']
	W.run(window)
	assert open(csv).read() != 'mine'


def test_no_save_folder_means_no_run(window, standard, out_dir):
	day, _rng = standard
	W.ask(window, day)
	W.find(window)
	window.dialogs.folder = ''
	W.run(window)
	assert os.listdir(out_dir) == []


def test_cancel_mid_run_keeps_what_was_finished(window, standard, out_dir, monkeypatch):
	day, rng = standard
	W.ask(window, day, fields=('B',))
	W.find(window)
	window.graph_box.setChecked(False)
	real = ee.export_event
	count = []

	def export_then_cancel(*a, **k):
		out = real(*a, **k)
		count.append(1)
		if len(count) == 2:
			window._cancel_clicked()               # Cancel, pressed while the second event is being written
		return out

	monkeypatch.setattr(ee, 'export_event', export_then_cancel)
	W.run(window)
	top = os.path.join(out_dir, ee.top_folder_name(rng, ('B',), window.lpf.value(), False))
	assert len(X.event_csvs(top)) == 2
	(summary,) = window.dialogs.texts('Export finished')
	assert 'Cancelled: 2 event(s) not written' in summary
	assert not [f for f in X.files_under(top) if f.endswith(ee.PARTIAL)]


def test_bad_inputs_block_find_and_run(window, standard):
	day, _rng = standard
	W.ask(window, day, start='25:00')
	assert not window.find_btn.isEnabled()
	W.ask(window, day)
	for cb in window.field_boxes.values():
		cb.setChecked(False)
	assert not window.find_btn.isEnabled() and 'Tick B and/or E.' in window.status_label.text()
	W.ask(window, day)
	W.find(window)
	window.select_all_btn.click()
	assert window.run_btn.isEnabled()
	window.power_edits['B'][0].setText('abc')
	window._refresh_state()
	assert not window.run_btn.isEnabled() and 'B power range' in window.status_label.text()
	window.graph_box.setChecked(False)                 # a colour range blocks only a run that draws
	assert window.run_btn.isEnabled()
	window.csv_box.setChecked(False)
	assert not window.run_btn.isEnabled() and 'Tick CSV and/or Graphs.' in window.status_label.text()


def test_frequency_ceiling_snaps_to_the_grid(window):
	window.lpf.setValue(1001)
	window._snap_lpf()
	assert window.lpf.value() % 2 == 0
	assert (window.lpf.minimum(), window.lpf.maximum()) == ee.lpf_bounds()


def test_settings_are_saved_on_close_and_come_back(qapp, settings, monkeypatch, out_dir, standard):
	import event_window as ew
	day, _rng = standard
	W.Dialogs(monkeypatch, folder=out_dir)
	w = ew.EventWindow()
	W.ask(w, day, fields=('E',), probes=(2, 3), start='12:00', end='13:30:00.5')
	w.lpf.setValue(2000)
	w.wide.setChecked(True)
	w.group_box.setChecked(True)
	w.download_concurrent.setValue(3)
	w.archive_boxes['verify_each_request'].setChecked(True)
	w.close()
	with open(conftest.CONFIG, encoding='utf-8') as fh:
		saved = json.load(fh)
	ui = saved['event_ui']
	assert ui['start_date'] == f'{day:%Y-%m-%d}' and ui['start_time'] == '12:00' and ui['end_time'] == '13:30:00.5'
	assert ui['fields'] == {'B': False, 'E': True} and ui['probes'] == {'1': False, '2': True, '3': True, '4': False}
	assert (ui['lpf_hz'], ui['layout'], ui['group']) == (2000, 'wide', True)
	assert saved['download']['concurrent'] == 3 and saved['archive']['verify_each_request'] is True
	again = ew.EventWindow()
	assert again.lpf.value() == 2000 and again.wide.isChecked() and again.end_time.text() == '13:30:00.5'
	assert again.download_concurrent.value() == 3
	again.close()


def test_log_box_is_off_by_default_applies_at_once_and_is_saved(qapp, settings, monkeypatch, tmp_path):
	import app_log
	import event_window as ew
	dialogs = W.Dialogs(monkeypatch)
	w = ew.EventWindow()
	try:
		assert not w.log_enabled.isChecked() and not app_log._enabled
		assert os.path.normcase(w.log_folder.text()) == os.path.normcase(app_log.default_folder())
		assert w.log_enabled in w._inputs and w.log_choose in w._inputs, 'held still while a step runs'
		chosen = os.path.join(str(tmp_path), 'my logs')
		dialogs.folder = chosen
		w.log_choose.click()
		assert w.log_folder.text() == os.path.normpath(chosen)
		w.log_enabled.setChecked(True)                      # at once, no restart
		written = app_log.log('from the window')               # today's file, in the folder chosen
		assert written == os.path.join(os.path.normpath(chosen), app_log.file_name())
		w.close()
		with open(conftest.CONFIG, encoding='utf-8') as fh:
			assert json.load(fh)['log'] == {'enabled': True, 'folder': os.path.normpath(chosen)}
		again = ew.EventWindow()
		assert again.log_enabled.isChecked() and again.log_folder.text() == os.path.normpath(chosen)
		dialogs.folder = app_log.default_folder()            # the default folder chosen again is saved as ''
		again.log_choose.click()
		again.log_enabled.setChecked(False)
		assert app_log.log('off') is None
		again.close()
		with open(conftest.CONFIG, encoding='utf-8') as fh:
			assert json.load(fh)['log'] == {'enabled': False, 'folder': ''}
	finally:
		app_log.configure(False, None)
	assert not os.path.exists(app_log.default_folder())


def test_saved_settings_that_no_longer_fit_are_ignored(qapp, settings, monkeypatch, out_dir):
	import event_window as ew
	settings.update('event_ui', {'lpf_hz': 99999, 'layout': 'diagonal', 'start_date': 'not a date',
	                             'fields': {'B': 'yes'}, 'power': {'B': [1, 2]}})
	W.Dialogs(monkeypatch, folder=out_dir)
	w = ew.EventWindow()
	assert w.lpf.minimum() <= w.lpf.value() <= w.lpf.maximum()
	assert w.tall.isChecked()
	w.close()


def test_output_explorer_button_starts_its_own_process(window, monkeypatch):
	import event_window as ew
	started = []
	monkeypatch.setattr(ew.subprocess, 'Popen', lambda args, **k: started.append(args))
	window.explorer_btn.click()
	(args,) = started
	assert args[1].endswith('output_explorer.py')


def test_a_failing_step_says_so(window, standard, monkeypatch):
	day, _rng = standard
	monkeypatch.setattr(ee, 'check_coverage', lambda *a, **k: 1 / 0)
	W.ask(window, day)
	W.find(window)
	assert window.dialogs.shown[-1][0] == 'critical'
	assert 'ZeroDivisionError' in window.dialogs.shown[-1][2]
	assert window.find_btn.isEnabled(), 'the window is usable again'


@apptest.mark.slow
def test_run_with_verification_on(window, day, out_dir, fake):
	"""Find starts the verifier as its own process; it downloads its own copies (from the fake), and once Run has
	written the CSVs it recomputes every row: all match."""
	import time
	import post_verify
	files = mmsdata.standard_day((1, 2), day)
	mmsdata.write_all(files, conftest.CDF_DIR)
	fake.add([f for f in files if f.inst != 'fgm'])
	window.verify_enabled.setChecked(True)
	W.ask(window, day)
	W.find(window)
	assert window._verify is not None and window._verify.proc is not None
	proc = window._verify.proc
	W.run(window)
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	top = os.path.join(out_dir, ee.top_folder_name(rng, ('B', 'E'), window.lpf.value(), window._fce_on()))
	report = os.path.join(top, post_verify.VERIFY_DIR, post_verify.REPORT)
	deadline = time.monotonic() + 240
	while proc.poll() is None and time.monotonic() < deadline:
		time.sleep(0.2)
	assert proc.returncode == 0, f'the verifier exited {proc.returncode}:\n{conftest.child_log(proc.pid)}'.rstrip()
	rep = post_verify.read_json(report)
	assert rep['state'] == 'done', rep.get('message')
	assert len(rep['events']) == 6 and {e['state'] for e in rep['events'].values()} == {post_verify.MATCHES}
