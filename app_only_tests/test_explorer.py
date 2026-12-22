"""The output explorer: a read-only tree of request folders with each event's verification state, and a pane of
differing files that shows only while one exists."""
import csv
import os

import apptest

apptest.importorskip('PyQt5')

import exporting as X
import post_verify
from verifying import request, run_with_verifier

apptestmark = apptest.mark.window


@apptest.fixture
def verified(settings, fake):
	settings.update('post_verify', {'enabled': True, 'max_staged_gb': 1})
	return fake


def _explorer(qapp, folder, monkeypatch):
	import output_explorer as oe
	opened = []
	monkeypatch.setattr(oe.QDesktopServices, 'openUrl', staticmethod(lambda url: opened.append(url.toLocalFile())))
	ex = oe.Explorer(folder)
	ex.timer.stop()
	ex.show()
	ex.opened = opened
	return ex


def _item(parent, name):
	for i in range(parent.childCount()):
		if parent.child(i).text(0) == name:
			return parent.child(i)
	raise AssertionError(f'{name} not in {[parent.child(i).text(0) for i in range(parent.childCount())]}')


def _snapshot(folder):
	return {os.path.join(d, n): os.stat(os.path.join(d, n)).st_mtime_ns for d, _s, ns in os.walk(folder) for n in ns}


def test_a_verified_request_reads_done(qapp, monkeypatch, day, out_dir, verified):
	events, s, rep, _job = run_with_verifier(request(day, verified), out_dir)
	before = _snapshot(out_dir)
	ex = _explorer(qapp, out_dir, monkeypatch)
	top = ex.tree.topLevelItem(0)
	req = _item(top, os.path.basename(s.top_dir))
	req.setExpanded(True)
	ex.refresh()
	assert req.text(1) == 'done: 6/6 done'
	mms1 = _item(req, 'MMS1')
	mms1.setExpanded(True)
	ex.refresh()
	assert mms1.text(1) == '3/3 done'
	assert '6 CSV(s)' in ex.summary.text() and '0 differing' in ex.summary.text()
	assert ex.pane.isHidden() and ex.pane_btn.isHidden()
	assert _snapshot(out_dir) == before, 'the explorer only reads'
	ex.close()


def test_differing_files_open_the_pane(qapp, monkeypatch, day, out_dir, verified):
	def tamper(s):
		path = X.event_csvs(s.top_dir)[0]
		rows = list(csv.reader(open(path, newline='')))
		cells = [float(x) for x in rows[3][1:]]
		col = 1 + cells.index(max(cells))
		rows[3][col] = f'{cells[col - 1] * 3:.6e}'
		with open(path, 'w', newline='') as fh:
			csv.writer(fh).writerows(rows)

	run_with_verifier(request(day, verified), out_dir, tamper=tamper)
	ex = _explorer(qapp, out_dir, monkeypatch)
	assert ex.pane.isVisible()
	assert ex.conflict_label.text() == 'Differing files: 1'
	conflict = ex.conflicts.topLevelItem(0)
	assert conflict.text(0).startswith('MMS') and int(conflict.text(1)) >= 1
	ex._close_pane()
	assert ex.pane.isHidden() and ex.pane_btn.isVisible() and ex.pane_btn.text() == 'Differing files (1)'
	ex.refresh()
	assert ex.pane.isHidden(), 'a closed pane stays closed until another file differs'
	ex.pane_btn.click()
	assert ex.pane.isVisible()
	ex._open_conflict(conflict, 0)
	assert ex.opened and os.path.isdir(ex.opened[-1])
	ex.close()


def test_a_folder_without_verification(qapp, monkeypatch, tmp_path):
	(tmp_path / 'something').mkdir()
	(tmp_path / 'something' / 'file.txt').write_text('x')
	ex = _explorer(qapp, str(tmp_path), monkeypatch)
	assert ex.summary.text() == 'No post-process verification in this folder.'
	top = ex.tree.topLevelItem(0)
	sub = _item(top, 'something')
	sub.setExpanded(True)
	ex.refresh()
	f = _item(sub, 'file.txt')
	assert f.text(2) == '1 B'
	ex._open_item(f, 0)
	assert [os.path.normcase(os.path.normpath(p)) for p in ex.opened] == \
	       [os.path.normcase(str(tmp_path / 'something' / 'file.txt'))]
	ex.close()


def test_states_follow_the_report(tmp_path):
	import output_explorer as oe
	status = {'events': {'a': {'state': post_verify.EXPORTED, 'start': '2020-01-01T00:00:00.000000'}},
	          'days': {'2020-01-01': 'verifying'}}
	assert oe.event_state(status, 'a') == 'computing'
	status['days']['2020-01-01'] = 'downloading'
	assert oe.event_state(status, 'a') == 'downloading'
	assert oe.event_state(status, 'missing') is None
