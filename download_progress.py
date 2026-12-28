"""
Progress of a running download, read from the disk.

event_export.download_missing (through acquisition.acquire) reports nothing
while it fetches, but it leaves files behind: each CDF is written under another
name and appears in pydata/mms<probe>/<inst>/brst/l2/<mode>/YYYY/MM/DD/ only
once it is complete. Watching those directories gives progress without asking
the server anything more, which matters because the SDC rate-limits hard
(HTTP 429).

The metric is time covered: for each (field, probe) being fetched, how many
minutes of the request lie at or before the newest file that has landed (CDF
names carry their start stamp). Downloads go probe by probe and, within a
probe, in the file listing's time order, so that newest stamp is how far
through the request it has got. When files start landing for a later
(field, probe), every earlier one is finished. The total bytes are not known
here in advance, so MB and file counts go in the status text instead.

No Qt in here: the window passes task.progress.emit as `report`.
"""
import math
import os
import re
import threading
import time
from collections import namedtuple
from datetime import timedelta

import app_config
import event_export as ee

# Seconds between reports while a download runs.
POLL_S = 3.0

DATA_NAMES = {'B': 'B (SCM)', 'E': 'E (EDP)', 'F': 'FGM'}
_STAMP_RE = re.compile(r'_(\d{14})_')

Progress = namedtuple('Progress', 'done total text')

# What the window calls each download source (the settings file's download.source): a short name for the
# progress line, a long one for the Missing data dialog.
SOURCE_NAMES = {'cdaweb': ('CDAWeb', 'CDAWeb (NASA SPDF)'),
                'sdc': ('the SDC', 'the MMS Science Data Center (SDC)')}


def source_names():
	"""(short, long) names of the source downloads use: the one acquisition._default_downloader picks."""
	return SOURCE_NAMES[app_config.download_source()]


def _day_dirs(data_dir, inst, mode, probe, start, end):
	"""The day directories a download of [start, end) can write to.

	Starts a day early: for burst data the download also fetches the last 10
	minutes of the previous day when the request begins within 10 minutes of
	midnight. FGM has no mode directory (its mode is '')."""
	mode_dir = os.path.join(data_dir, f'mms{probe}', inst, 'brst', 'l2', *([mode] if mode else []))
	day, last_day = (start - timedelta(days=1)).date(), end.date()
	while day <= last_day:
		yield os.path.join(mode_dir, f'{day:%Y}', f'{day:%m}', f'{day:%d}')
		day += timedelta(days=1)


def _listing(dirs):
	"""{path: (size, mtime_ns)} for every .cdf directly inside `dirs`."""
	listing = {}
	for dir_path in dirs:
		try:
			entries = os.scandir(dir_path)
		except OSError:
			continue
		with entries:
			for entry in entries:
				if entry.name.endswith('.cdf') and entry.is_file():
					stat = entry.stat()
					listing[entry.path] = (stat.st_size, stat.st_mtime_ns)
	return listing


def _elapsed(seconds):
	"""'m:ss', or 'h:mm:ss' from an hour on."""
	minutes, secs = divmod(int(seconds), 60)
	hours, minutes = divmod(minutes, 60)
	return f'{hours}:{minutes:02d}:{secs:02d}' if hours else f'{minutes}:{secs:02d}'


class LandingWatcher:
	"""Tracks a download_missing(rng, missing) call by the CDFs it lands.

	Build it BEFORE the download starts: it snapshots what is already on disk,
	and only files that are new (or rewritten) after that count."""

	def __init__(self, rng, missing, data_dir=None, clock=time.monotonic):
		self.rng = rng
		self._clock = clock
		self._source = source_names()[0]
		data_dir = data_dir or ee.DATA_DIR
		probes_by_field = {}
		for probe, field in missing:
			probes_by_field.setdefault(field, set()).add(probe)
		# The order the work happens in: download_missing goes field by field
		# (sorted), and each field's download goes probe by probe (sorted).
		self.pairs = [(field, probe) for field in sorted(probes_by_field) for probe in sorted(probes_by_field[field])]
		self._dirs = {}
		for field, probe in self.pairs:
			instrument, mode = ee.INSTRUMENTS[field]
			self._dirs[(field, probe)] = list(_day_dirs(data_dir, instrument, mode, probe, rng.start, rng.end))
		self._before = {pair: _listing(dirs) for pair, dirs in self._dirs.items()}
		self.span_min = max(1, math.ceil((rng.end - rng.start).total_seconds() / 60))
		self._t0 = clock()

	def _landed(self, pair):
		"""[(stamp, size)] for files that appeared or changed since the snapshot."""
		before = self._before[pair]
		landed = []
		for path, (size, mtime_ns) in _listing(self._dirs[pair]).items():
			if before.get(path) == (size, mtime_ns):
				continue
			match = _STAMP_RE.search(os.path.basename(path))
			if match:
				landed.append((ee.datetime.strptime(match.group(1), '%Y%m%d%H%M%S'), size))
		return landed

	def _covered(self, stamp):
		"""Whole minutes of the request at or before `stamp`, clamped to [0, span_min]."""
		minutes = (stamp - self.rng.start).total_seconds() // 60
		return int(min(max(minutes, 0), self.span_min))

	def poll(self, finished=False):
		"""Progress(done, total, text), in request minutes over every pair."""
		landed = {pair: self._landed(pair) for pair in self.pairs}
		# The last pair with any file landed is the one being fetched; every pair before it is done.
		active = max((i for i, pair in enumerate(self.pairs) if landed[pair]), default=-1)
		done = 0
		for i, pair in enumerate(self.pairs):
			if finished or i < active:
				done += self.span_min
			elif landed[pair]:
				done += self._covered(max(stamp for stamp, _size in landed[pair]))
		total = self.span_min * len(self.pairs)
		n_files = sum(len(files) for files in landed.values())
		landed_mb = sum(size for files in landed.values() for _stamp, size in files) / 1e6
		elapsed = _elapsed(self._clock() - self._t0)
		if finished:
			text = f'Download finished: {n_files} file(s), {landed_mb:.1f} MB in {elapsed}'
		elif active < 0:
			text = f'Downloading from {self._source}: waiting for the first file ...   {elapsed} elapsed'
		else:
			field, probe = self.pairs[active]
			newest = max(stamp for stamp, _size in landed[(field, probe)])
			through = max(newest, self.rng.start)
			text = (f'Downloading from {self._source}: {n_files} file(s), {landed_mb:.1f} MB   '
			        f'MMS{probe} {DATA_NAMES[field]} through {ee.label_ts(through)[:16]} UTC   '
			        f'{elapsed} elapsed')
		return Progress(done, total, text)


def download_with_progress(rng, missing, report, poll_s=POLL_S, download=None, data_dir=None,
                           cancelled=None):
	"""Run download(rng, missing) -- event_export.download_missing by default --
	and call report(done, total, text) straight away, every `poll_s` seconds
	while it runs, and once more when it returns. Returns the final Progress.

	The download runs on a helper thread and this function waits on it, so it
	blocks exactly as long as a plain download_missing call would; an exception
	the download raises is re-raised here. `cancelled`, when given, is handed to
	the download, which stops once it returns True."""
	download = download or ee.download_missing
	watcher = LandingWatcher(rng, missing, data_dir=data_dir)
	failure = []

	def run():
		try:
			if cancelled is None:
				download(rng, missing)
			else:
				download(rng, missing, cancelled=cancelled)
		except BaseException as exc:
			failure.append(exc)

	worker = threading.Thread(target=run, name='sdc-download', daemon=True)
	report(*watcher.poll())
	worker.start()
	while True:
		worker.join(poll_s)
		if not worker.is_alive():
			break
		report(*watcher.poll())
	if failure:
		raise failure[0]
	final = watcher.poll(finished=True)
	report(*final)
	return final
