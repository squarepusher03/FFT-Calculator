"""The event window as the installed app starts it (event_ui.py's steps: freeze_support, the lock, event_window.main),
in a process of its own, driven through one scenario. A test runs it and reads the JSON it writes.

    python drive_window.py <scenario> <result.json> [YYYY-MM-DD output_folder]

Scenarios
  launch        the window opens with its log wired; it is closed at once: exit code 0
  run           Find, select all, Run to the end
  quit_busy     Find, Run, and quit (answering Yes) once the FFT step is under way: the window must wait for the
                step to stop and then close itself; exit code 0
  force_quit    the same, then close it again (Yes to "Force quit now?"): exit code 1
Dialogs are answered here (no box is ever shown); every one is recorded in the result.
"""
import json
import multiprocessing
import os
import sys
import time

if __name__ == '__main__':
	os.environ.setdefault('MPLBACKEND', 'Agg')
	multiprocessing.freeze_support()
	scenario, result_path = sys.argv[1], sys.argv[2]
	day = sys.argv[3] if len(sys.argv) > 3 else None
	folder = sys.argv[4] if len(sys.argv) > 4 else ''
	import instance_lock
	instance_lock.take_or_exit()
	from PyQt5.QtCore import QDate, QTimer
	from PyQt5.QtWidgets import QApplication, QMessageBox
	import app_config
	import event_window as ew
	if folder:
		app_config.update('output', {'folder': folder})     # the Settings tab's output folder, where Run writes

	result = {'scenario': scenario, 'dialogs': [], 'events': []}

	def save():
		with open(result_path, 'w', encoding='utf-8') as fh:
			json.dump(result, fh, indent=1, default=str)

	def mark(what, **kw):
		result['events'].append({'t': time.monotonic(), 'what': what, **kw})
		save()

	def exec_(box):
		result['dialogs'].append([box.windowTitle(), box.text()])
		buttons = {b.text().replace('&', ''): b for b in box.buttons()}
		(buttons.get('Download') or box.button(QMessageBox.Ok) or box.buttons()[-1]).click()
		return 0

	def question(parent, title, text, *a, **k):
		result['dialogs'].append([title, text])
		mark('question', title=title)
		return QMessageBox.Yes

	QMessageBox.exec_ = exec_
	QMessageBox.question = staticmethod(question)
	QMessageBox.critical = staticmethod(lambda p, t, x, *a, **k: result['dialogs'].append([t, x]) or QMessageBox.Ok)
	ew.QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: folder)
	ew.QDesktopServices.openUrl = staticmethod(lambda *a, **k: True)

	def drive(w):
		app = QApplication.instance()

		def until(cond, timeout=240):
			end = time.monotonic() + timeout
			while time.monotonic() < end:
				app.processEvents()
				if cond():
					return True
				time.sleep(0.01)
			return False

		mark('shown', tabs=[w.tabs.tabText(i) for i in range(w.tabs.count())], log_wired=sys.stdout is w.stdout_stream)
		if scenario == 'launch':
			w.close()
			return
		y, m, d = map(int, day.split('-'))
		for edit in (w.start_date, w.end_date):
			edit.setDate(QDate(y, m, d))
		w.start_time.setText('')
		w.end_time.setText('')
		w.find_btn.click()
		until(lambda: w._listed and not w._busy)
		mark('found', rows=w.table.rowCount())
		w.select_all_btn.click()
		w.run_btn.click()
		if scenario == 'run':
			until(lambda: not w._busy and any(t == 'Export finished' for t, _x in result['dialogs']), 600)
			mark('ran')
			w.close()
			return
		until(lambda: 'Computing FFTs:' in w.status_label.text())
		until(lambda: bool(multiprocessing.active_children()), 60)   # spawned workers take a moment to start on Windows
		mark('fft_step', status=w.status_label.text(), children=len(multiprocessing.active_children()))
		w.close()                                   # "Quit anyway?" -> Yes: the step is cancelled, the window waits
		mark('quit_asked', busy=w._busy, visible=w.isVisible())
		if scenario == 'force_quit':
			until(lambda: bool(multiprocessing.active_children()), 5)
			mark('force_quit_asked', children=len(multiprocessing.active_children()))
			w.close()                               # "Force quit now?" -> Yes: os._exit(1)
			mark('still_here')

	real_show = ew.EventWindow.show

	def show(self):
		real_show(self)
		QTimer.singleShot(0, lambda: drive(self))

	ew.EventWindow.show = show
	rc = ew.main()
	mark('closed', rc=rc, children=len(multiprocessing.active_children()))
	sys.exit(rc)
