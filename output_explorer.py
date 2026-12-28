"""The output explorer: the request folders as a file tree, with each event's post-process verification beside it.

  tree    the folder as a tree, filled as folders are opened, the opened ones refreshed every REFRESH_MS. The
          Verification column shows each event folder's state from its request's verification/report.json
          (post_verify.py), and each probe and field folder a count; the request folder shows the verifier's state
  pane    the differing files only: one entry per differing CSV, opening to its groups of differing rows with
          their first and last times, and any event-level issue. Hidden until a file differs, and closeable.
          Closed, it comes back when a new differing file appears; the Differing files button opens it meanwhile

It only reads, so it can stay open while the app runs requests. Double-click opens a file, a conflict's batch
folder, or a group's app CSV.

    python output_explorer.py [folder]
"""
import os
import sys
from datetime import datetime

from PyQt5.QtCore import QTimer, QUrl, Qt
from PyQt5.QtGui import QBrush, QColor, QDesktopServices
from PyQt5.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow,
                             QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import post_verify as pv

REFRESH_MS = 2000
PATH_ROLE = Qt.UserRole
KIND_ROLE = Qt.UserRole + 1
DUMMY = '…'          # placeholder child, so an unread folder still shows its expand arrow

# state -> (text, colour). 'downloading' and 'computing' are what event_state shows for a queued event.
LOOK = {
	pv.WAITING: ('waiting for export', '#777777'),
	pv.EXPORTED: ('queued', '#555555'),
	'downloading': ('downloading CDFs', '#1F5FA8'),
	'computing': ('computing', '#1F5FA8'),
	pv.CHECKED: ('✔ structure checked', '#2E7D32'),
	pv.MATCHES: ('✔ matches', '#1B5E20'),
	pv.DIFFERS: ('✖ differs', '#B71C1C'),
	pv.UNVERIFIABLE: ('⚠ unverifiable', '#9A5B00'),
	pv.NO_CSV: ('— no CSV', '#777777'),
	pv.NOT_EXPORTED: ('not exported', '#777777'),
	pv.ERROR: ('⚠ check failed', '#9A5B00'),
}
DONE_STATES = (pv.CHECKED, pv.MATCHES, pv.DIFFERS, pv.UNVERIFIABLE, pv.NO_CSV, pv.NOT_EXPORTED, pv.ERROR)


def human(n):
	"""A byte count as text: '512 B', '1.5 MB'."""
	for unit in ('B', 'KB', 'MB', 'GB'):
		if n < 1024 or unit == 'GB':
			return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
		n /= 1024


class Statuses:
	"""Each request folder's verification/report.json, re-read only when its mtime changes."""

	def __init__(self):
		self._cache = {}

	def of(self, request_dir):
		path = os.path.join(request_dir, pv.VERIFY_DIR, pv.REPORT)
		try:
			mtime_ns = os.stat(path).st_mtime_ns
		except OSError:
			return None
		cached = self._cache.get(path)
		if cached and cached[0] == mtime_ns:
			return cached[1]
		status = pv.read_json(path)
		if status is None:                    # being replaced this instant: keep the last one
			return cached[1] if cached else None
		self._cache[path] = (mtime_ns, status)
		return status


def request_of(path, root):
	"""The request folder holding path (the nearest folder at or above it with a verification folder), or None."""
	folder = os.path.abspath(path)
	root_dir = os.path.abspath(root)
	while True:
		if os.path.isdir(os.path.join(folder, pv.VERIFY_DIR)):
			return folder
		if folder == root_dir or os.path.dirname(folder) == folder:
			return None
		folder = os.path.dirname(folder)


def event_state(status, key):
	"""An event's state as shown: a queued event shows its day's download or check while that runs."""
	entry = (status.get('events') or {}).get(key)
	if not entry:
		return None
	state = entry.get('state')
	if state == pv.EXPORTED:
		day = (entry.get('start') or '')[:10]
		day_state = (status.get('days') or {}).get(day)
		if day_state == 'downloading':
			return 'downloading'
		if day_state == 'verifying':
			return 'computing'
	return state


class Explorer(QMainWindow):
	def __init__(self, folder=''):
		super().__init__()
		self.setWindowTitle('Output explorer')
		self.resize(1300, 800)
		self.statuses = Statuses()
		self.root = ''
		central = QWidget()
		self.setCentralWidget(central)
		layout = QVBoxLayout(central)
		top_bar = QHBoxLayout()
		self.path_edit = QLineEdit()
		self.path_edit.setReadOnly(True)
		browse_btn = QPushButton('Choose folder ...')
		browse_btn.clicked.connect(self._browse)
		self.pane_btn = QPushButton('')
		self.pane_btn.setStyleSheet('color: #B71C1C;')
		self.pane_btn.clicked.connect(self._show_pane)
		self.pane_btn.hide()
		top_bar.addWidget(QLabel('Folder'))
		top_bar.addWidget(self.path_edit, 1)
		top_bar.addWidget(browse_btn)
		top_bar.addWidget(self.pane_btn)
		layout.addLayout(top_bar)
		self.summary = QLabel('')
		self.summary.setWordWrap(True)
		layout.addWidget(self.summary)

		splitter = QSplitter(Qt.Horizontal)
		self.tree = QTreeWidget()
		self.tree.setHeaderLabels(['Name', 'Verification', 'Size', 'Modified'])
		self.tree.header().setSectionResizeMode(0, QHeaderView.Interactive)
		self.tree.setColumnWidth(0, 430)
		self.tree.setColumnWidth(1, 210)
		self.tree.itemExpanded.connect(self._expanded)
		self.tree.itemDoubleClicked.connect(self._open_item)
		splitter.addWidget(self.tree)
		pane = QWidget()
		pane_layout = QVBoxLayout(pane)
		pane_layout.setContentsMargins(0, 0, 0, 0)
		pane_header = QHBoxLayout()
		self.conflict_label = QLabel('Differing files')
		close_btn = QPushButton('\u2715')
		close_btn.setFixedWidth(28)
		close_btn.setToolTip('Close this pane. It opens again when another file differs, or from the Differing files '
		                     'button.')
		close_btn.clicked.connect(self._close_pane)
		pane_header.addWidget(self.conflict_label, 1)
		pane_header.addWidget(close_btn)
		pane_layout.addLayout(pane_header)
		self.conflicts = QTreeWidget()
		self.conflicts.setHeaderLabels(['Differing CSV / rows', 'Rows', 'Detail'])
		self.conflicts.setColumnWidth(0, 330)
		self.conflicts.setColumnWidth(1, 50)
		self.conflicts.itemDoubleClicked.connect(self._open_conflict)
		pane_layout.addWidget(self.conflicts, 1)
		splitter.addWidget(pane)
		splitter.setSizes([800, 500])
		layout.addWidget(splitter, 1)
		self.pane = pane
		self.pane.hide()
		self._n_conflicts_when_closed = None   # set when the pane is closed; it reopens only past this count
		self._n_conflicts = 0
		self._conflict_signature = None        # the conflicts the pane lists; None forces a rebuild
		self.timer = QTimer(self)
		self.timer.timeout.connect(self.refresh)
		self.timer.start(REFRESH_MS)
		if folder:
			self.set_root(folder)

	# -- the tree

	def _browse(self):
		path = QFileDialog.getExistingDirectory(self, 'Choose a request folder, or the folder that holds them',
		                                        self.root or os.path.expanduser('~'))
		if path:
			self.set_root(path)

	def set_root(self, folder):
		self.root = os.path.normpath(folder)
		self.path_edit.setText(self.root)
		self.tree.clear()
		self._conflict_signature = None
		top = self._make_item(self.tree.invisibleRootItem(), self.root, os.path.basename(self.root) or self.root)
		top.setExpanded(True)
		self.refresh()

	def _make_item(self, parent, path, name):
		item = QTreeWidgetItem([name, '', '', ''])
		item.setData(0, PATH_ROLE, path)
		is_dir = os.path.isdir(path)
		item.setData(0, KIND_ROLE, 'dir' if is_dir else 'file')
		if is_dir:
			item.addChild(QTreeWidgetItem([DUMMY]))
		parent.addChild(item)
		return item

	def _expanded(self, item):
		self._sync_children(item)

	def _sync_children(self, item):
		"""Make a folder item's children match the folder on disk: folders first, then files, by name."""
		path = item.data(0, PATH_ROLE)
		try:
			entries = sorted(os.scandir(path), key=lambda entry: (not entry.is_dir(), entry.name.lower()))
		except OSError:
			entries = []
		shown = {}
		for i in range(item.childCount() - 1, -1, -1):
			child = item.child(i)
			child_path = child.data(0, PATH_ROLE)
			if child_path is None:
				item.removeChild(child)              # the placeholder
				continue
			shown[child_path] = child
		on_disk = {entry.path: entry for entry in entries}
		for child_path, child in list(shown.items()):
			if child_path not in on_disk:
				item.removeChild(child)
		for entry in entries:
			child = shown.get(entry.path) or self._make_item(item, entry.path, entry.name)
			if not entry.is_dir():
				try:
					stat = entry.stat()
					child.setText(2, human(stat.st_size))
					child.setText(3, datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S'))
				except OSError:
					pass
		item.sortChildren(0, Qt.AscendingOrder)

	def _walk_open(self, item, items):
		"""Append item and, if it is expanded, every item below it that is showing."""
		items.append(item)
		if item.isExpanded():
			for i in range(item.childCount()):
				self._walk_open(item.child(i), items)

	def refresh(self):
		if not self.root:
			return
		top = self.tree.topLevelItem(0)
		if top is None:
			return
		items = []
		self._walk_open(top, items)
		for item in items:
			if item.isExpanded() and item.data(0, KIND_ROLE) == 'dir':
				self._sync_children(item)
		# Walk again: the sync may have added or removed items.
		items = []
		self._walk_open(top, items)
		for item in items:
			self._label(item)
		self._refresh_conflicts()

	def _label(self, item):
		"""Fill a folder's Verification column: the request's state, an event's state, or a count of the events
		below it."""
		path = item.data(0, PATH_ROLE)
		if not path or item.data(0, KIND_ROLE) != 'dir':
			return
		request_dir = request_of(path, self.root)
		status = self.statuses.of(request_dir) if request_dir else None
		if status is None:
			item.setText(1, '')
			return
		rel_path = os.path.relpath(path, request_dir).replace('\\', '/')
		if rel_path == '.':
			text = status.get('state', '')
			events = status.get('events') or {}
			n_done = sum(1 for key in events if event_state(status, key) in DONE_STATES)
			n_differ = sum(1 for key in events if event_state(status, key) == pv.DIFFERS)
			text = f'{text}: {n_done}/{len(events)} done' + (f', {n_differ} differ' if n_differ else '')
			colour = '#B71C1C' if n_differ else ('#1B5E20' if status.get('state') == 'done' else '#1F5FA8')
			self._paint(item, text, colour)
			return
		events = status.get('events') or {}
		if rel_path in events:
			state = event_state(status, rel_path)
			text, colour = LOOK.get(state, (state or '', '#555555'))
			n_rows = events[rel_path].get('differing_rows')
			if state == pv.DIFFERS and n_rows:
				text += f' ({n_rows} rows)'
			self._paint(item, text, colour)
			return
		events_below = [key for key in events if key.startswith(rel_path + '/')]
		if events_below:
			n_done = sum(1 for key in events_below if event_state(status, key) in DONE_STATES)
			n_differ = sum(1 for key in events_below if event_state(status, key) == pv.DIFFERS)
			self._paint(item, f'{n_done}/{len(events_below)} done' + (f', {n_differ} differ' if n_differ else ''),
			            '#B71C1C' if n_differ else ('#1B5E20' if n_done == len(events_below) else '#555555'))
		else:
			item.setText(1, '')

	@staticmethod
	def _paint(item, text, colour):
		if item.text(1) != text:
			item.setText(1, text)
		item.setForeground(1, QBrush(QColor(colour)))

	# -- conflicts

	def _requests(self):
		"""Every request folder at or below the root, one level of nesting deep (root, or root/<request>)."""
		request_dirs = []
		if os.path.isdir(os.path.join(self.root, pv.VERIFY_DIR)):
			request_dirs.append(self.root)
		try:
			for entry in os.scandir(self.root):
				if entry.is_dir() and os.path.isdir(os.path.join(entry.path, pv.VERIFY_DIR)):
					request_dirs.append(entry.path)
		except OSError:
			pass
		return request_dirs

	def _refresh_conflicts(self):
		"""Rewrite the summary line per request and, when the conflicts have changed, the differing-files pane."""
		request_dirs = self._requests()
		conflict_rows, summary_lines = [], []
		for request_dir in request_dirs:
			status = self.statuses.of(request_dir)
			if not status:
				continue
			totals = status.get('totals') or {}
			summary_lines.append(
				f'{os.path.basename(request_dir)}: {status.get("state")}. {totals.get("days_checked", 0)} day(s) '
				f'checked, {totals.get("csvs", 0)} CSV(s), {totals.get("rows_recomputed", 0):,} rows recomputed, '
				f'{totals.get("differing_events", 0)} differing; {status.get("staged_gb", 0):.2f} GB staged '
				f'(updated {status.get("updated", "")[11:]})')
			for conflict in status.get('conflicts') or []:
				conflict_rows.append((request_dir, conflict))
		self.summary.setText('\n'.join(summary_lines) if summary_lines
		                     else 'No post-process verification in this folder.')
		self._n_conflicts = len(conflict_rows)
		self._place_pane()
		# Rebuild the list only when the conflicts change: a rebuild collapses every entry the user opened.
		signature = tuple((request_dir, conflict['event'], conflict.get('batch'))
		                  for request_dir, conflict in conflict_rows)
		if signature == self._conflict_signature:
			return
		self._conflict_signature = signature
		self.conflicts.clear()
		self.conflict_label.setText(f'Differing files: {len(conflict_rows)}')
		for request_dir, conflict in conflict_rows:
			event_status = (self.statuses.of(request_dir).get('events') or {}).get(conflict['event'], {})
			name = (f'MMS{event_status.get("probe", "?")} {event_status.get("field", "?")}  '
			        f'{conflict["event"].rsplit("/", 1)[-1]}')
			n_rows = sum(group['rows'] for group in conflict.get('groups', []))
			csv_item = QTreeWidgetItem([name, str(n_rows), f'day {conflict.get("day", "")}'])
			csv_item.setData(0, PATH_ROLE, os.path.join(request_dir, pv.VERIFY_DIR, conflict['folder']))
			csv_item.setForeground(0, QBrush(QColor('#B71C1C')))
			self.conflicts.addTopLevelItem(csv_item)
			for group in conflict.get('groups', []):
				kinds = ', '.join(f'{group[kind]} {kind}' for kind in ('values', 'missing', 'extra') if group.get(kind))
				detail = kinds + (f'; max relative error {group["max_rel_err"]:.2e}' if group.get('max_rel_err')
				                  else '')
				child = QTreeWidgetItem([f'{group["start"]}  →  {group["stop"]}', str(group['rows']), detail])
				child.setData(0, PATH_ROLE, os.path.join(request_dir, pv.VERIFY_DIR, conflict['folder'], 'app.csv'))
				csv_item.addChild(child)
			for issue in conflict.get('issues', []):
				child = QTreeWidgetItem(['event issue', '', issue])
				child.setData(0, PATH_ROLE, os.path.join(request_dir, pv.VERIFY_DIR, pv.REPORT))
				csv_item.addChild(child)

	# -- the pane

	def _place_pane(self):
		"""Shown only while a differing file exists; once closed, it stays closed until another one appears."""
		n_conflicts = self._n_conflicts
		if n_conflicts == 0:
			self.pane.hide()
			self._n_conflicts_when_closed = None
		elif self._n_conflicts_when_closed is None or n_conflicts > self._n_conflicts_when_closed:
			self._n_conflicts_when_closed = None
			self.pane.show()
		self.pane_btn.setText(f'Differing files ({n_conflicts})')
		self.pane_btn.setVisible(n_conflicts > 0 and not self.pane.isVisible())

	def _close_pane(self):
		self._n_conflicts_when_closed = self._n_conflicts
		self.pane.hide()
		self._place_pane()

	def _show_pane(self):
		self._n_conflicts_when_closed = None
		self._place_pane()

	# -- opening things

	def _open_item(self, item, _col):
		path = item.data(0, PATH_ROLE)
		if path and item.data(0, KIND_ROLE) == 'file':
			QDesktopServices.openUrl(QUrl.fromLocalFile(path))

	def _open_conflict(self, item, _col):
		path = item.data(0, PATH_ROLE)
		if path and os.path.exists(path):
			QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def main(argv):
	QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
	app = QApplication(argv)
	window = Explorer(argv[1] if len(argv) > 1 else '')
	window.show()
	if len(argv) < 2:
		window._browse()
	return app.exec_()


if __name__ == '__main__':
	import instance_lock
	instance_lock.take_or_exit('FFTCalculator output explorer')   # shares the window's lock when the window started it
	sys.exit(main(sys.argv))
