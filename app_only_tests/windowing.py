"""Driving the real event window offscreen: its questions answered from a script, its folder picker answered with
a test folder, and helpers to wait for its background steps."""
import time

from PyQt5.QtCore import QDate
from PyQt5.QtWidgets import QApplication, QMessageBox

import event_window as ew


class Dialogs:
	"""Stands in for the window's dialogs. Each QMessageBox it would show is recorded; answers come from `answers`
	(button texts for the box-with-buttons questions, in order; 'Yes'/'No' for QMessageBox.question). The folder
	picker returns `folder`."""

	def __init__(self, monkeypatch, folder=''):
		self.folder = folder
		self.answers = []
		self.shown = []                  # (kind, title, text)
		mp = monkeypatch
		dialogs = self

		def exec_(box):
			dialogs.shown.append(('box', box.windowTitle(), box.text()))
			buttons = {b.text().replace('&', ''): b for b in box.buttons()}
			want = dialogs.answers.pop(0) if dialogs.answers and dialogs.answers[0] in buttons else None
			button = buttons.get(want) or box.button(QMessageBox.Ok) or box.buttons()[-1]
			button.click()
			return 0

		def question(parent, title, text, *a, **k):
			dialogs.shown.append(('question', title, text))
			answer = dialogs.answers.pop(0) if dialogs.answers else 'No'
			return QMessageBox.Yes if answer == 'Yes' else QMessageBox.No

		def note(kind):
			def show(parent, title, text, *a, **k):
				dialogs.shown.append((kind, title, text))
				return QMessageBox.Ok
			return show

		mp.setattr(QMessageBox, 'exec_', exec_)
		mp.setattr(QMessageBox, 'question', staticmethod(question))
		mp.setattr(QMessageBox, 'critical', staticmethod(note('critical')))
		mp.setattr(QMessageBox, 'warning', staticmethod(note('warning')))
		mp.setattr(ew.QFileDialog, 'getExistingDirectory', staticmethod(lambda *a, **k: dialogs.folder))
		mp.setattr(ew.QDesktopServices, 'openUrl', staticmethod(lambda *a, **k: True))

	def titles(self):
		return [t for _k, t, _x in self.shown]

	def texts(self, title):
		return [x for _k, t, x in self.shown if t == title]


def wait_idle(window, timeout=180):
	"""Process events until the window's background step (and any step it chains) has ended."""
	app = QApplication.instance()
	deadline = time.monotonic() + timeout
	idle_since = None
	while time.monotonic() < deadline:
		app.processEvents()
		if window._busy:
			idle_since = None
		elif idle_since is None:
			idle_since = time.monotonic()
		elif time.monotonic() - idle_since > 0.3:      # a chained step starts from the event loop
			return
		time.sleep(0.01)
	raise AssertionError(f'the window was still busy after {timeout} s: {window.status_label.text()}')


def ask(window, day, fields=('B', 'E'), probes=(1, 2), start='', end=''):
	"""Fill in the Events tab's request."""
	d = QDate(day.year, day.month, day.day)
	window.start_date.setDate(d)
	window.end_date.setDate(d)
	window.start_time.setText(start)
	window.end_time.setText(end)
	for f, cb in window.field_boxes.items():
		cb.setChecked(f in fields)
	for p, cb in window.probe_boxes.items():
		cb.setChecked(p in probes)


def find(window, timeout=180):
	assert window.find_btn.isEnabled(), window.status_label.text()
	window.find_btn.click()
	wait_idle(window, timeout)


def run(window, timeout=300):
	"""Select every listed event and Run. Returns the events Run was given: the request folder is named after them."""
	window.select_all_btn.click()
	events = window._selected_events()
	assert window.run_btn.isEnabled(), window.status_label.text()
	window.run_btn.click()
	wait_idle(window, timeout)
	return events


def rows(window):
	"""The table as text, row by row."""
	t = window.table
	return [[t.item(r, c).text() if t.item(r, c) else '' for c in range(t.columnCount())] for r in range(t.rowCount())]
