"""Post-process verification: every request's CSVs checked by an independent process.

While the app acquires a request's data, the verifier downloads its own copies of the CDFs. Once the app has
written a day's events it recomputes their CSVs from those copies, compares them with the app's, and deletes its
CSVs and CDFs again. Differing CSVs are stored in batches, in one folder per request, with the request's report.

How a request goes (the event window is the caller; Session is its side):

  Find events   Session(rng, fields, probes) starts the verifier as its own process. It lists CDAWeb and downloads
                the request's B/E burst CDFs itself (post_verify_fetch: no code shared with the app's downloads)
                into a staging folder of its own, <cdf_dir>/_post_verify/<id>/stage, day by day in time order, at
                most max_staged_gb ahead. The app's archive never sees these files.
  Run           begin_run(top_dir, lpf_hz, events) names the request folder and the events; event_done() reports
                each event as the app writes it; finish() when the Run ends.
  verifying     a day is checked once every event that starts on it has been written: post_verify_method writes
                the verifier's own CSV for every event, every row recomputed (full verification, the only mode),
                and compares it with the app's
  clean-up      then the day's verifier CSVs and the CDFs no later day needs are deleted

The verifier stops and deletes its job folder when the request is abandoned (a new Find, or the window closed
before Run). If the app closes during the Run, the Run counts as cancelled and the verifier finishes what it has.

Per request, <top_dir>/verification/ (VERIFY_DIR) holds only:
  report.json     the request's one report, rewritten as it goes (output_explorer.py reads it while the request
                  runs): state, every event's verdict, the conflicts with their groups of differing rows (first and
                  last times), totals, and the verifier's log
  differing/      only when something differs: one folder per differing event with the app's CSV (app.csv), the
                  verifier's (verifier.csv) and the CDFs it was computed from, written a day's batch at a time.
                  The CDFs are moved there when it is on the CDF folder's drive; otherwise they stay in
                  <cdf_dir>/_post_verify/<id>/kept/ and the report says where
A differing event never stops a request.

Settings (app_config 'post_verify'): enabled, max_staged_gb.

Usage:
    python post_verify.py run <job dir>       the verifier process (Session starts it)
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta

PROJECT = os.path.dirname(os.path.abspath(__file__))
VERIFY_DIR = 'verification'
REPORT = 'report.json'
DIFFERING = 'differing'


def evidence_folder(key):
	"""A differing event's folder under differing/: probe, field and the event's start in digits
	(MMS1_B_20180403120000.50), short so the kept CDFs' paths stay under Windows' 260 characters."""
	parts = key.split('/')
	if len(parts) == 3:
		digits = ''.join(ch for ch in parts[2].split('_')[0] if ch.isdigit() or ch == '.')
		if digits:
			return f'{parts[0]}_{parts[1]}_{digits}'
	return key.replace('/', '_').replace(':', '-')      # a Windows file name cannot hold ':' (an event tag has one)
JOBS_DIR = '_post_verify'
POLL_S = 0.5
EVENT_TIME = '%Y-%m-%dT%H:%M:%S.%f'

# Event states, as report.json and the explorer show them.
WAITING, EXPORTED, NOT_EXPORTED = 'waiting', 'exported', 'not exported'
CHECKED, MATCHES, DIFFERS = 'checked', 'matches', 'differs'          # from post_verify_method.verify_day
UNVERIFIABLE, NO_CSV, ERROR = 'unverifiable', 'no csv', 'error'


def settings(cfg=None):
	"""The 'post_verify' settings over their defaults; cfg None reads the saved settings."""
	import app_config
	cfg = app_config.load() if cfg is None else cfg
	options = {**app_config.DEFAULTS.get('post_verify', {}), **(cfg.get('post_verify') or {})}
	options['coverage'] = 'full'                  # full verification is the only mode
	return options


def enabled(cfg=None):
	return bool(settings(cfg).get('enabled'))


# ---------------------------------------------------------------------------- small file helpers

def write_json(path, obj):
	"""Atomic: a reader (the explorer) sees the earlier file or the new one, never half of one."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	tmp_path = f'{path}.{os.getpid()}.tmp'
	with open(tmp_path, 'w', encoding='utf-8') as fh:
		json.dump(obj, fh, indent=1, default=str)
	for attempt in range(20):
		try:
			os.replace(tmp_path, path)
			return
		except PermissionError:          # Windows: the explorer has the file open for a moment
			time.sleep(0.05)
	os.replace(tmp_path, path)                # a last try, which raises if the file is still held


def read_json(path, default=None):
	try:
		with open(path, encoding='utf-8') as fh:
			return json.load(fh)
	except (OSError, ValueError):
		return default


def _alive(pid):
	"""Whether process pid is still running (True when there is no pid to check). On Windows os.kill(pid, 0)
	would end the process, so the process handle is waited on instead."""
	if not pid:
		return True
	if os.name == 'nt':
		import ctypes
		kernel32 = ctypes.windll.kernel32
		handle = kernel32.OpenProcess(0x00100000, False, int(pid))       # SYNCHRONIZE
		if not handle:
			return False
		try:
			return kernel32.WaitForSingleObject(handle, 0) == 0x102      # WAIT_TIMEOUT: still running
		finally:
			kernel32.CloseHandle(handle)
	try:
		os.kill(int(pid), 0)
		return True
	except ProcessLookupError:
		return False
	except PermissionError:            # it exists, but belongs to another user
		return True


def _event_json(ev, top_dir):
	"""One event as run.json holds it, with the path of the CSV the app writes for it."""
	import event_export as ee
	return {'probe': ev.probe, 'field': ev.field, 'start': ev.start.strftime(EVENT_TIME),
	        'end': ev.end.strftime(EVENT_TIME), 'clipped_start': bool(ev.clipped_start),
	        'clipped_end': bool(ev.clipped_end), 'csv': os.path.join(ee.event_dir(top_dir, ev), ee.CSV_NAME)}


# ---------------------------------------------------------------------------- the app's side

class Session:
	"""One request's verifier, from Find events (acquisition) to the end of its Run."""

	def __init__(self, rng, fields, probes, cfg=None, log=print, spawn=True, job_extra=None):
		"""spawn=False: the caller runs Verifier(job_dir) itself (the census, in a thread). job_extra: the
		census's options -- all_days (download every day, events or not) and gap_modes ([[field, mode]] also
		downloaded, for its day hook only)."""
		import app_config
		from ffttest import field_burst
		cfg = app_config.load() if cfg is None else cfg
		options = settings(cfg)
		self.key = (rng.start, rng.end, tuple(fields), tuple(probes))
		self.log = log
		self.used = False
		self.job_id = f'{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}'
		self.job_dir = os.path.join(app_config.cdf_dir(cfg), JOBS_DIR, self.job_id)
		os.makedirs(self.job_dir, exist_ok=True)
		bursts = {}
		for field in fields:
			instrument, mode, sample_rate = field_burst(field)
			bursts[field] = [instrument, mode, float(sample_rate)]
		import event_export as ee
		# job.json holds everything the verifier needs; parent_pid lets it notice the app closing
		write_json(os.path.join(self.job_dir, 'job.json'), {
			'id': self.job_id, 'parent_pid': os.getpid(), 'start': rng.start.strftime(EVENT_TIME),
			'end': rng.end.strftime(EVENT_TIME), 'fields': list(fields), 'probes': list(probes), 'bursts': bursts,
			'pad': ee.PAD, 'step': ee.STEP, 'num_bins': ee.NUM_BINS, 'coverage': options['coverage'],
			'max_staged_gb': float(options.get('max_staged_gb', 20)),
			'concurrent': app_config.download_concurrent(cfg), **(job_extra or {})})
		self.proc = None
		if spawn:
			# No output file: the verifier logs to run.log, and an open file could not be deleted with its job folder
			# on Windows. A crash before its log is open goes to crash.txt.
			creation_flags = 0x08000000 if os.name == 'nt' else 0                # CREATE_NO_WINDOW
			self.proc = subprocess.Popen([sys.executable, os.path.join(PROJECT, 'post_verify.py'), 'run',
			                              self.job_dir], cwd=PROJECT, stdout=subprocess.DEVNULL,
			                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
			                             creationflags=creation_flags)
		log(f'Post-process verification: started; it downloads its own copies of the CDFs into {self.job_dir}')

	def matches(self, rng, fields, probes):
		"""Whether this session, not yet used by a Run, was started for the same request."""
		return not self.used and self.key == (rng.start, rng.end, tuple(fields), tuple(probes))

	def begin_run(self, top_dir, lpf_hz, events):
		"""The Run's request folder and its events; event_done(i, ...) indexes this list, in whatever order the Run
		finishes them."""
		self.used = True
		self.top_dir = top_dir
		write_json(os.path.join(self.job_dir, 'run.json'), {
			'top_dir': top_dir, 'verify_dir': os.path.join(top_dir, VERIFY_DIR), 'lpf_hz': lpf_hz,
			'events': [_event_json(ev, top_dir) for ev in events]})
		self.log(f'Post-process verification: results in {os.path.join(top_dir, VERIFY_DIR)}')

	def event_done(self, i, outcome):
		"""Append event i's outcome to done.jsonl, which the verifier reads as it grows."""
		import event_export as ee
		written = outcome in (ee.WRITTEN, ee.WRITTEN_NO_FCE)
		with open(os.path.join(self.job_dir, 'done.jsonl'), 'ab') as fh:
			fh.write((json.dumps({'i': i, 'outcome': 'written' if written else str(outcome)}) + '\n').encode('utf-8'))

	def finish(self, cancelled=False):
		"""Tell the verifier the Run has ended."""
		write_json(os.path.join(self.job_dir, 'finished.json'), {'cancelled': bool(cancelled)})

	def abandon(self):
		"""The request went no further (a new Find, or the window closed before Run): the verifier stops and
		deletes its job folder. No effect once a Run has used the session."""
		if not self.used:
			open(os.path.join(self.job_dir, 'abandon'), 'w').close()


# ---------------------------------------------------------------------------- the verifier process

class Verifier:
	"""The verifier process: reads the app's messages from the job folder, downloads in a thread of its own, and
	checks the request's days in order."""

	def __init__(self, job_dir, day_hook=None):
		"""day_hook(day, files): called once per day, after its check and before its CDFs are deleted, with the
		day's downloaded files [(probe, field, mode, path)] -- the census reads its gap rows from them."""
		self.job_dir = job_dir
		self.day_hook = day_hook
		self.job = read_json(os.path.join(job_dir, 'job.json'))
		self.stage = os.path.join(job_dir, 'stage')
		self.kept_dir = os.path.join(job_dir, 'kept')
		self.start = datetime.strptime(self.job['start'], EVENT_TIME)
		self.end = datetime.strptime(self.job['end'], EVENT_TIME)
		last_day = (self.end - timedelta(microseconds=1)).date()   # a request ending at midnight ends the day before
		self.days = []
		day = self.start.date()
		while day <= last_day:
			self.days.append(day)
			day += timedelta(days=1)
		self.lock = threading.Lock()
		self.log_lines = []
		self.log_path = os.path.join(job_dir, 'run.log')
		self.run = None                    # run.json, once the Run has begun
		self.verify_dir = None
		self.done = {}                     # event index -> outcome
		self.done_pos = 0                  # bytes of done.jsonl read so far
		self.finished = None               # finished.json, once the Run has ended
		self.day_state = {day.isoformat(): 'queued' for day in self.days}
		self.units = {}                    # day -> [(url, staged path, size)]: the files its check needs
		self.staged = set()                # staged paths on disk
		self.keep = set()                  # staged paths kept as evidence of a differing event
		self.pending_keep = []             # (staged path, where it is kept), moved once no later day needs it
		self.evidence_names = {}           # event key -> its folder name under differing/, one name per key
		self.processed = set()             # days checked or passed over
		self.events_status = {}
		self.conflicts = []
		self.batches = 0
		self.day_errors = {}
		self.totals = {'days_checked': 0, 'csvs': 0, 'rows': 0, 'rows_recomputed': 0, 'events_recomputed': 0,
		               'differing_events': 0, 'differing_rows': 0, 'unverifiable': 0, 'downloaded_bytes': 0,
		               'download_failures': 0, 'max_rel_err': 0.0}
		self.state = 'acquiring'
		self.message = ''
		self.stop = threading.Event()

	# -- logging and status

	def log(self, msg):
		line = f'{datetime.now():%Y-%m-%d %H:%M:%S} {msg}'
		with self.lock:
			self.log_lines.append(line)
			path = self.log_path
		with open(path, 'a', encoding='utf-8') as fh:
			fh.write(line + '\n')
		print(line, flush=True)                   # after run.log: the log has the line whatever the console does

	def staged_bytes(self):
		total = 0
		for path in list(self.staged):         # a copy: the download thread adds to the set
			try:
				total += os.path.getsize(path)
			except OSError:
				pass
		return total

	def write_status(self):
		"""The request's one report: in its verification folder once Run has named it, in the job folder before."""
		write_json(os.path.join(self.verify_dir or self.job_dir, REPORT), self._status())

	def _status(self):
		with self.lock:
			return {'state': self.state, 'message': self.message, 'updated': datetime.now().isoformat(timespec='seconds'),
			        'job_dir': self.job_dir, 'coverage': self.job['coverage'], 'range': [self.job['start'], self.job['end']],
			        'days': dict(self.day_state), 'staged_gb': round(self.staged_bytes() / 1e9, 2),
			        'events': dict(self.events_status), 'totals': dict(self.totals),
			        'conflicts': list(self.conflicts), 'batches': self.batches, 'day_errors': dict(self.day_errors),
			        'log': list(self.log_lines)}

	# -- the app's messages

	def poll_app(self):
		"""Read what the app has written since the last poll: run.json, new lines of done.jsonl, finished.json."""
		if self.run is None:
			run = read_json(os.path.join(self.job_dir, 'run.json'))
			if run:
				self.run = run
				for event in run['events']:
					event['start_dt'] = datetime.strptime(event['start'], EVENT_TIME)
					event['end_dt'] = datetime.strptime(event['end'], EVENT_TIME)
				self.verify_dir = run['verify_dir']
				os.makedirs(self.verify_dir, exist_ok=True)
				try:
					os.remove(os.path.join(self.job_dir, REPORT))     # the report moves to verify_dir
				except OSError:
					pass
				import post_verify_method as m
				with self.lock:
					for event in run['events']:
						key = m.event_key({**event}, run['top_dir'])
						event['key'] = key
						self.events_status[key] = {'state': WAITING, 'probe': event['probe'], 'field': event['field'],
						                           'start': event['start'], 'end': event['end']}
				days_with_events = {event['start_dt'].date() for event in run['events']}
				for d in self.days:
					if (d not in days_with_events and d.isoformat() not in self.processed
					        and not self.job.get('all_days')):
						self.day_state[d.isoformat()] = 'no events'
				self.extend_units()
				self.log(f'run: {len(run["events"])} event(s) into {run["top_dir"]}')
		if self.run is not None:
			path = os.path.join(self.job_dir, 'done.jsonl')
			try:
				with open(path, 'rb') as fh:                   # bytes: the offset must be a byte offset
					fh.seek(self.done_pos)
					chunk = fh.read()
			except OSError:
				chunk = b''
			if chunk:
				complete = chunk[:chunk.rfind(b'\n') + 1]     # a line still being written waits for the next poll
				self.done_pos += len(complete)
				for line in complete.decode('utf-8').splitlines():
					if not line.strip():
						continue
					d = json.loads(line)
					self.done[d['i']] = d['outcome']
					event = self.run['events'][d['i']]
					with self.lock:
						self.events_status[event['key']]['state'] = EXPORTED if d['outcome'] == 'written' else NO_CSV
			if self.finished is None:
				self.finished = read_json(os.path.join(self.job_dir, 'finished.json'))

	def abandoned(self):
		"""Why the verifier must stop now, or None. An app that closed during the Run only ends the Run: the days it
		wrote are still checked."""
		if os.path.exists(os.path.join(self.job_dir, 'abandon')):
			return 'abandoned by the app'
		if not _alive(self.job.get('parent_pid')):
			if self.run is None:
				return 'the app closed before Run'
			if self.finished is None:
				self.finished = {'cancelled': True, 'why': 'the app closed during the Run'}
		return None

	# -- what to download

	def list_files(self):
		"""List every (probe, field, mode) on CDAWeb, from a day before the request to a day after it."""
		self.listings = {}
		list_start, list_end = self.start - timedelta(days=1), self.end + timedelta(days=1)
		import post_verify_fetch as pf
		field_modes = [(field, self.job['bursts'][field][1]) for field in self.job['fields']]
		field_modes += [tuple(pair) for pair in self.job.get('gap_modes', []) if tuple(pair) not in field_modes]
		for probe in self.job['probes']:
			for field, mode in field_modes:
				files = pf.listing(probe, field, mode, list_start, list_end)
				self.listings[(probe, field, mode)] = files
				self.log(f'listed MMS{probe} {field} ({pf.INSTRUMENT[field]}/{mode}): {len(files)} file(s), '
				         f'{sum(entry["size"] for entry in files) / 1e9:.2f} GB from {list_start:%Y-%m-%d} to '
				         f'{list_end:%Y-%m-%d}')
		self.extend_units()

	def extend_units(self):
		"""Each day's files: those starting inside the request on that day, until the day ends (or its last event
		ends), plus the two files before and the one after, so every file has its neighbours."""
		if not hasattr(self, 'listings'):
			return
		import post_verify_fetch as pf
		with self.lock:
			for day_date in self.days:
				day_start = datetime.combine(day_date, datetime.min.time())
				day_end = min(day_start + timedelta(days=1), self.end)
				day_start = max(day_start, self.start)
				if self.run is not None:
					event_ends = [event['end_dt'] for event in self.run['events']
					              if event['start_dt'].date() == day_date]
					day_end = max([day_end] + event_ends)
				unit = []
				for (probe, field, mode), files in self.listings.items():
					indices = [i for i, listed in enumerate(files) if day_start <= listed['stamp'] < day_end]
					if not indices:
						before = [i for i, listed in enumerate(files) if listed['stamp'] < day_start]
						after = [i for i, listed in enumerate(files) if listed['stamp'] >= day_end]
						indices = before[-2:] + after[:1]           # a request inside one file: it and its neighbours
					else:
						indices = list(range(max(indices[0] - 2, 0), min(indices[-1] + 2, len(files))))
					for i in indices:
						entry = files[i]
						unit.append((entry['url'], pf.local_path(self.stage, probe, field, mode, entry), entry['size']))
				self.units[day_date.isoformat()] = unit

	def needs_download(self, day):
		"""Whether the day (an ISO date) still needs its files: False once it is known to have no events, or has
		been checked or skipped."""
		return self.day_state.get(day) not in ('no events', 'verified', 'skipped')

	# -- the download thread

	def downloader(self):
		"""Stage each day's files in day order, staying under max_staged_gb ahead of the checks."""
		import post_verify_fetch as pf
		cap_bytes = self.job['max_staged_gb'] * 1e9
		for day_date in self.days:
			day = day_date.isoformat()
			while not self.stop.is_set():
				if not self.needs_download(day):
					break
				with self.lock:
					unit = list(self.units.get(day, []))
				unstaged = [job for job in unit if job[1] not in self.staged]
				need_bytes = sum(job[2] for job in unstaged)
				earliest_day = min((other.isoformat() for other in self.days if other.isoformat() not in self.processed
				                    and self.needs_download(other.isoformat())), default=day)
				# the earliest unchecked day downloads whatever the cap, so the cap can never stall the checks
				if day == earliest_day or self.staged_bytes() + need_bytes <= cap_bytes:
					break
				time.sleep(POLL_S)
			if self.stop.is_set():
				return
			if not self.needs_download(day):
				continue
			with self.lock:
				unit = list(self.units.get(day, []))
				self.day_state[day] = 'downloading'
			failed = pf.download(unit, concurrent=self.job.get('concurrent', 8), cancelled=self.stop.is_set,
			                     log=self.log)
			new_bytes = 0
			for _url, path, size in unit:
				if path not in failed and os.path.exists(path):
					if path not in self.staged:
						new_bytes += size
					self.staged.add(path)
			with self.lock:
				self.totals['downloaded_bytes'] += new_bytes
				self.totals['download_failures'] += len(failed)
				if self.day_state[day] == 'downloading':
					self.day_state[day] = 'download failed' if failed else 'staged'
			self.log(f'{day}: {len(unit)} file(s) staged ({new_bytes / 1e9:.2f} GB new), {len(failed)} failed')

	# -- checking a day

	def day_ready(self, day):
		"""Whether the day can be checked now: its files are staged (or failed) and every event starting on it is
		reported, or the Run has ended. Downloads any files the day gained once the Run named its events."""
		if self.run is None or self.day_state.get(day) not in ('staged', 'download failed'):
			return False
		event_indices = [i for i, event in enumerate(self.run['events']) if event['start_dt'].date().isoformat() == day]
		if not (all(i in self.done for i in event_indices) or self.finished is not None):
			return False
		with self.lock:
			missing = [job for job in self.units.get(day, []) if job[1] not in self.staged]
		if missing and self.day_state[day] == 'staged':
			# the day's files grew once the Run named its events (an event running past midnight)
			import post_verify_fetch as pf
			failed = pf.download(missing, concurrent=self.job.get('concurrent', 8), log=self.log)
			for _url, path, size in missing:
				if path not in failed and os.path.exists(path):
					self.staged.add(path)
					self.totals['downloaded_bytes'] += size
			if failed:
				self.day_state[day] = 'download failed'
		return True

	def check_day(self, day):
		"""Check the events starting on the day (post_verify_method.verify_day) and record their verdicts."""
		import post_verify_method as m
		run = self.run
		day_events = []
		for i, event in enumerate(run['events']):
			if event['start_dt'].date().isoformat() != day:
				continue
			if i not in self.done:
				with self.lock:
					self.events_status[event['key']]['state'] = NOT_EXPORTED
				continue
			day_events.append({'key': event['key'], 'probe': event['probe'], 'field': event['field'],
			                   'start': event['start_dt'], 'end': event['end_dt'],
			                   'clipped_start': event['clipped_start'], 'clipped_end': event['clipped_end'],
			                   'outcome': self.done[i], 'csv': event['csv'] if self.done[i] == 'written' else None})
		if self.day_state[day] == 'download failed':
			with self.lock:
				for event in day_events:
					status = self.events_status[event['key']]
					status['state'] = UNVERIFIABLE if event['csv'] else NO_CSV
					status['issues'] = ['its CDFs could not all be downloaded for the check']
				self.totals['unverifiable'] += sum(1 for event in day_events if event['csv'])
				self.day_state[day] = 'verified'
			self.log(f'{day}: not checked, some of its CDFs could not be downloaded; {len(day_events)} event(s) '
			         f'unverifiable')
			return
		with self.lock:
			self.day_state[day] = 'verifying'
		self.write_status()
		work_dir = os.path.join(self.job_dir, 'work', day)
		bursts = {field: tuple(burst) for field, burst in self.job['bursts'].items()}
		try:
			report = m.verify_day(day, day_events, run['top_dir'], self.stage, run['lpf_hz'], (self.start, self.end),
			                      pad=self.job['pad'], step=self.job['step'], num_bins=self.job['num_bins'],
			                      bursts=bursts, mode=self.job['coverage'], work_dir=work_dir)
		except Exception:
			tb = traceback.format_exc()
			self.log(f'{day}: the check itself raised; its events are left unjudged\n{tb}')
			with self.lock:
				self.day_state[day] = 'error'
				for event in day_events:
					self.events_status[event['key']]['state'] = ERROR
				self.day_errors[day] = tb.strip().splitlines()[-1]
			shutil.rmtree(work_dir, ignore_errors=True)
			return
		differing = {key: result for key, result in report['events'].items() if result['state'] == DIFFERS}
		if differing:
			self.store_batch(day, report, differing)
		with self.lock:
			for key, result in report['events'].items():
				status = self.events_status.setdefault(key, {})
				status.update(state=result['state'])
				if 'compare' in result:
					status['rows_compared'] = result['compare']['rows_compared']
					status['differing_rows'] = result['compare']['differing']
				if result.get('issues'):
					status['issues'] = result['issues']
			self.totals['days_checked'] += 1
			self.totals['csvs'] += report['csvs']
			self.totals['rows'] += report['rows']
			self.totals['rows_recomputed'] += report['rows_recomputed']
			self.totals['events_recomputed'] += len(report['sampled'])
			self.totals['unverifiable'] += len(report['unverifiable'])
			self.totals['max_rel_err'] = max(self.totals['max_rel_err'], report['max_rel_err'])
			self.totals['differing_events'] += len(differing)
			self.totals['differing_rows'] += sum(result.get('compare', {}).get('differing', 0)
			                                     for result in differing.values())
			self.day_state[day] = 'verified'
		shutil.rmtree(work_dir, ignore_errors=True)
		self.log(f'{day}: {report["csvs"]} CSV(s), {len(report["sampled"])} recomputed '
		         f'({report["rows_recomputed"]} rows), {len(differing)} differing, {len(report["unverifiable"])} '
		         f'unverifiable, max relative error {report["max_rel_err"]:.2e}, {report["seconds"]} s')

	def run_hook(self, day):
		"""Call the day hook with the day's staged files; an error in it is logged and kept, not raised."""
		if self.day_hook is None:
			return
		import post_verify_fetch as pf
		files = []
		with self.lock:
			unit = list(self.units.get(day, []))
		for (probe, field, mode), listed in self.listings.items():
			for entry in listed:
				path = pf.local_path(self.stage, probe, field, mode, entry)
				if any(path == job[1] for job in unit) and path in self.staged:
					files.append((probe, field, mode, path))
		try:
			self.day_hook(day, files)
		except Exception:
			tb = traceback.format_exc()
			self.log(f'{day}: the day hook raised\n{tb}')
			with self.lock:
				self.day_errors[day] = 'day hook: ' + tb.strip().splitlines()[-1]

	def store_batch(self, day, rep, differing):
		"""A checked day's differing events, as one batch: each one's two CSVs and its CDFs into
		verification/differing/<event>/, and its groups of differing rows into the report."""
		self.batches += 1
		same_drive = (os.path.splitdrive(os.path.abspath(self.verify_dir))[0].lower()
		              == os.path.splitdrive(os.path.abspath(self.stage))[0].lower())
		entries = []
		for key, result in differing.items():
			# one flat folder per event key
			if key not in self.evidence_names:
				name, taken, n = evidence_folder(key), set(self.evidence_names.values()), 2
				unique = name
				while unique in taken:
					unique, n = f'{name}_{n}', n + 1
				self.evidence_names[key] = unique
			event_dir = os.path.join(self.verify_dir, DIFFERING, self.evidence_names[key])
			os.makedirs(event_dir, exist_ok=True)
			if result.get('csv') and os.path.exists(result['csv']):
				shutil.copy2(result['csv'], os.path.join(event_dir, 'app.csv'))
			if result.get('verifier_csv') and os.path.exists(result['verifier_csv']):
				shutil.move(result['verifier_csv'], os.path.join(event_dir, 'verifier.csv'))
			kept = []
			for cdf_path in result.get('cdfs', []):
				self.keep.add(cdf_path)
				kept_path = (os.path.join(event_dir, os.path.basename(cdf_path)) if same_drive
				             else os.path.join(self.kept_dir, os.path.basename(cdf_path)))
				kept.append(kept_path)
				self.pending_keep.append((cdf_path, kept_path))
			entries.append({'event': key, 'day': day, 'batch': self.batches,
			                'folder': os.path.relpath(event_dir, self.verify_dir).replace('\\', '/'),
			                'groups': result.get('compare', {}).get('groups', []), 'issues': result.get('issues', []),
			                'rows_compared': result.get('compare', {}).get('rows_compared'), 'cdfs': kept})
		with self.lock:
			self.conflicts.extend(entries)
		self.log(f'{day}: batch {self.batches}: {len(entries)} differing event(s) stored in '
		         f'{os.path.join(self.verify_dir, DIFFERING)}')

	def clean(self, final=False):
		"""Delete the staged CDFs no later day needs; move kept ones to their batch."""
		with self.lock:
			needed = set()
			if not final:
				for day_date in self.days:
					day = day_date.isoformat()
					if day not in self.processed and self.needs_download(day):
						needed.update(j[1] for j in self.units.get(day, []))
		for src, dst in self.pending_keep:
			if src in needed or not os.path.exists(src):
				continue
			os.makedirs(os.path.dirname(dst), exist_ok=True)
			shutil.move(src, dst)
			self.staged.discard(src)
		self.pending_keep = [(staged_path, kept_path) for staged_path, kept_path in self.pending_keep
		                     if os.path.exists(staged_path)]
		for path in list(self.staged):
			if path in needed or path in self.keep:
				continue
			try:
				os.remove(path)
			except OSError:
				pass
			self.staged.discard(path)
		if final:
			shutil.rmtree(self.stage, ignore_errors=True)

	# -- the loop

	def run_safely(self):
		"""main(), but a verifier that breaks says so where the explorer looks, and gives the space back."""
		try:
			return self.main()
		except Exception:
			tb = traceback.format_exc()
			self.stop.set()
			try:
				self.log(f'the verifier stopped on an error; its staging is deleted\n{tb}')
				with self.lock:
					self.state, self.message = ERROR, tb.strip().splitlines()[-1]
				self.write_status()
			finally:
				shutil.rmtree(self.stage, ignore_errors=True)
				shutil.rmtree(os.path.join(self.job_dir, 'work'), ignore_errors=True)
			return 1

	def main(self):
		"""The verifier's loop: poll the app, check each day once it is ready, then clean up. Returns 0."""
		self.log(f'post-process verification {self.job["id"]}: {self.job["start"]} to {self.job["end"]}, '
		         f'{"".join(self.job["fields"])}, MMS{",".join(map(str, self.job["probes"]))}, every row, '
		         f'at most {self.job["max_staged_gb"]:g} GB staged')
		try:
			self.list_files()
		except Exception as exc:  # noqa: BLE001
			self.state, self.message = ERROR, f'CDAWeb listing failed: {exc}'
			self.log(self.message)
		download_thread = threading.Thread(target=self.downloader, daemon=True) if self.state != ERROR else None
		if download_thread:
			download_thread.start()
		while True:
			stop_reason = self.abandoned()
			if stop_reason:
				self.log(f'stopped: {stop_reason}; staging deleted')
				self.stop.set()
				if download_thread:
					download_thread.join(timeout=60)
				shutil.rmtree(self.job_dir, ignore_errors=True)
				return 0
			self.poll_app()
			if self.state == ERROR:
				# nothing can be checked: keep the error in the request's report until the Run ends
				if self.run is not None:
					self.write_status()
					if self.finished is not None:
						break
				time.sleep(POLL_S)
				continue
			checked_a_day = False
			for day_date in self.days:
				day = day_date.isoformat()
				if day in self.processed:
					continue
				if not self.needs_download(day):
					self.processed.add(day)
					self.clean()
					continue
				if self.day_ready(day):
					self.state = 'verifying'
					self.check_day(day)
					self.run_hook(day)
					self.processed.add(day)
					self.clean()
					checked_a_day = True
				break                             # days are checked in order
			if self.run is not None:
				days_left = [day_date for day_date in self.days if day_date.isoformat() not in self.processed]
				if not days_left and self.finished is not None:
					break
				if not checked_a_day:
					self.state = 'verifying' if any(self.day_state[day_date.isoformat()] in ('staged', 'verifying')
					                                 for day_date in days_left) else 'acquiring'
			else:
				self.state = 'acquiring (waiting for Run)'
			self.write_status()
			if not checked_a_day:
				time.sleep(POLL_S)
		self.stop.set()
		if download_thread:
			download_thread.join(timeout=60)
		self.clean(final=True)
		with self.lock:
			for status in self.events_status.values():
				if status.get('state') in (WAITING, EXPORTED):
					status['state'] = ERROR if self.state == ERROR else NOT_EXPORTED
			self.state = 'done' if self.state != ERROR else ERROR
			totals = self.totals
			self.message = (f'{totals["days_checked"]} day(s) checked: {totals["csvs"]} CSV(s), '
			                f'{totals["events_recomputed"]} event(s) recomputed, '
			                f'{totals["differing_events"]} differing')
		self.log(f'done: {self.message}')
		self.write_status()
		shutil.rmtree(os.path.join(self.job_dir, 'work'), ignore_errors=True)
		if os.path.isdir(self.kept_dir):           # evidence that could not go to the request's drive stays here
			for name in os.listdir(self.job_dir):
				if name != 'kept':
					path = os.path.join(self.job_dir, name)
					shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else os.remove(path)
		else:
			shutil.rmtree(self.job_dir, ignore_errors=True)
		return 0


def main(argv):
	if len(argv) == 3 and argv[1] == 'run':
		# The window starts this with stdout on DEVNULL, which Python opens in the ANSI code page (cp1252 on an
		# English Windows). A path outside that code page (a CJK user name) would make print() raise, so such
		# characters print as \uXXXX escapes instead.
		for stream in (sys.stdout, sys.stderr):
			if stream is not None and hasattr(stream, 'reconfigure'):
				stream.reconfigure(errors='backslashreplace')
		sys.path.insert(0, PROJECT)
		try:
			verifier = Verifier(argv[2])
		except Exception:
			with open(os.path.join(argv[2], 'crash.txt'), 'w', encoding='utf-8') as fh:
				fh.write(traceback.format_exc())
			return 1
		return verifier.run_safely()
	print(__doc__)
	return 2


if __name__ == '__main__':
	import instance_lock
	instance_lock.take_or_exit('FFTCalculator verifier')   # the window's lock when the window started it, else its own
	sys.exit(main(sys.argv))
