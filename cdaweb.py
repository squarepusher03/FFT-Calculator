"""CDAWeb (NASA SPDF) as the download source for MMS burst CDFs (the default; the SDC is sdc.py).

CDAWeb serves the same files as the SDC, byte for byte, many times faster, and several files at once go faster
still; it has no rate limit the app has met.

download() has acquisition's downloader signature and gives its outcomes (OK, RATE_LIMITED, FAILED). It fetches
the files pyspedas would have fetched from the SDC for the same request -- pyspedas' burst rules, reproduced from
pyspedas/projects/mms/mms_load_data.py and mms_files_in_interval.py, which the census's call windows, acquire's
look-back and the refetch tail rely on:

  * the listing runs from the start of t0's day -- from 23:50 the day before when t0 is within 600 s of midnight
    -- to t1 - 0.1 s at whole seconds, by each file's start stamp (listing_window)
  * of the listed files: every one from the last stamped before t0 onward (select)
  * a file already on disk under the same name and listed size is not fetched again
  * files land in pyspedas' layout: <data_dir>/mms<p>/<inst>/brst/l2/[<mode>/]YYYY/MM/DD/<name>

CDAWeb lists a dataset by each file's data span (orig_data, by StartTime/EndTime), the SDC by the stamp in the
file's name, and the two differ: across the MMS burst archive StartTime runs from 3 s before the name's stamp to
463 s after it (a file named 18:10:00 may hold data from 18:10:03 on), so a query over the request's own range can
miss its last file. The query therefore reaches QUERY_MARGIN past both ends, and the answer is cut back to the name
stamps the SDC would list.

Up to `concurrent` files download at once. Each goes to <name>.part beside its destination and is moved into place
only when its size matches the listing and it starts with a CDF's magic number, so a rate-limit or error page can
never land under a .cdf name. A 429 or 503, or any Retry-After, stops new files from starting and makes the call
RATE_LIMITED; files that finished stay, and the retry skips them by their size. A cancel stops the files under way
at their next block and deletes their .part files; the files already downloaded stay. A 404 for a listed file is
logged and left out: it is not there to fetch, so retrying cannot help. Connection errors, timeouts, other 5xx and
bad transfers are retried FILE_TRIES times, then the call is FAILED.
"""
import os
import threading
import time
from bisect import bisect_left
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import app_config

OK, RATE_LIMITED, FAILED = 'ok', 'rate_limited', 'failed'      # acquisition's outcomes, same strings

ORIG_DATA = 'https://cdaweb.gsfc.nasa.gov/WS/cdasr/1/dataviews/sp_phys/datasets/{ds}/orig_data/{t0},{t1}'
DATASETS = {('scm', 'scb'): 'MMS{p}_SCM_BRST_L2_SCB', ('scm', 'schb'): 'MMS{p}_SCM_BRST_L2_SCHB',
            ('edp', 'dce'): 'MMS{p}_EDP_BRST_L2_DCE', ('fgm', ''): 'MMS{p}_FGM_BRST_L2'}
LIMIT_STATUSES = (429, 503)
TIMEOUT = (30, 300)              # connect, read (seconds without a byte)
FILE_TRIES = 3
CHUNK = 1 << 20                  # bytes per read; a cancel is checked between reads
CDF_MAGIC = (b'\xcd\xf3', b'\xcd\xf2')     # a CDF's first bytes (v3, v2); same as acquisition._CDF_MAGIC
REPLACE_TRIES = 5                # a virus scanner or indexer can hold a fresh file for a moment
QUERY_MARGIN = timedelta(days=1)   # far wider than the widest StartTime/name-stamp offset in the archive (463 s)

# One file of a listing: stamp is the start time in its name, url where to fetch it, size its length in bytes.
Listed = namedtuple('Listed', 'stamp name url size')


class _Limited(Exception):
	"""The server refused a request for rate limiting; retry_after is its Retry-After header, if any."""
	def __init__(self, why, retry_after=None):
		super().__init__(why)
		self.retry_after = retry_after


def _session():
	import requests
	return requests.Session()


# Tests swap this for a fake; nothing else in this module touches the network.
session_factory = _session


def _stamp(name):
	"""The start time in an MMS file name: the 14 digits before '_v<version>' (YYYYmmddHHMMSS)."""
	return datetime.strptime(name.rsplit('_v', 1)[0][-14:], '%Y%m%d%H%M%S')


def listing_window(t0, t1):
	"""(first, last) stamp the SDC listing pyspedas asks for would hold, both inclusive.

	pyspedas formats the request range to whole seconds, lists from the start of t0's day (600 s earlier when t0
	is within 600 s of midnight -- its "kludge" for bursts that start the previous evening), and ends the listing
	at t1 - 0.1 s, again at whole seconds."""
	t0, t1 = t0.replace(microsecond=0), t1.replace(microsecond=0)
	day = datetime(t0.year, t0.month, t0.day)
	first = day - timedelta(seconds=600) if (t0 - day).total_seconds() <= 600 else day
	last = (t1 - timedelta(seconds=0.1)).replace(microsecond=0)
	return first, last


def select(listed, t0):
	"""mms_files_in_interval: from the last file stamped before t0 to the end of the listing."""
	listed = sorted(listed)
	idx = bisect_left([listed_file.stamp for listed_file in listed], t0.replace(microsecond=0))
	return listed[max(idx - 1, 0):]


def local_path(data_dir, inst, mode, probe, name):
	"""Where pyspedas puts a burst file (mms_load_data: ..., drate, lvl, dtype, YYYY, MM, DD)."""
	stamp = _stamp(name)
	return os.path.join(data_dir, f'mms{probe}', inst, 'brst', 'l2', *([mode] if mode else []),
	                    f'{stamp:%Y}', f'{stamp:%m}', f'{stamp:%d}', name)


def dataset(inst, mode, probe):
	"""The CDAWeb dataset ID for this burst data and probe, e.g. 'MMS1_SCM_BRST_L2_SCB'."""
	try:
		return DATASETS[(inst, mode)].format(p=probe)
	except KeyError:
		raise ValueError(f'no CDAWeb dataset for {inst} {mode!r}: only SCM scb/schb, EDP dce and FGM burst '
		                 f'are mapped') from None


def list_files(session, ds, first, last):
	"""[Listed] for every file CDAWeb has in `ds` stamped (by name) in [first, last]."""
	url = ORIG_DATA.format(ds=ds, t0=(first - QUERY_MARGIN).strftime('%Y%m%dT%H%M%SZ'),
	                       t1=(last + QUERY_MARGIN).strftime('%Y%m%dT%H%M%SZ'))
	response = session.get(url, headers={'Accept': 'application/json'}, timeout=TIMEOUT)
	if response.status_code in LIMIT_STATUSES or response.headers.get('Retry-After'):
		raise _Limited(f'listing answered HTTP {response.status_code}', response.headers.get('Retry-After'))
	response.raise_for_status()
	files = []
	for entry in response.json().get('FileDescription', []):
		name = entry['Name'].rsplit('/', 1)[-1]          # entry['Name'] is the file's full URL
		try:
			stamp = _stamp(name)
		except ValueError:
			continue
		if first <= stamp <= last:
			files.append(Listed(stamp, name, entry['Name'], int(entry['Length'])))
	return sorted(files)


def _replace(src, dst):
	"""os.replace, retried for a moment while another program holds the new file."""
	for attempt in range(REPLACE_TRIES):
		try:
			os.replace(src, dst)
			return
		except PermissionError:
			if attempt == REPLACE_TRIES - 1:
				raise
			time.sleep(0.2 * (attempt + 1))


def _remove_quietly(path):
	try:
		os.remove(path)
	except OSError:
		pass


# Cancelling: a download under way stops at its next block and its .part is deleted; files already downloaded
# stay. The .part files open now are listed here so a force quit can delete them too (discard_partial_downloads);
# a stale .part in a folder a download uses is deleted then.
_downloading = set()
_downloading_lock = threading.Lock()


def discard_partial_downloads():
	"""Delete every .part a download of this process has open now (force quit). The paths not deleted (a file
	still held open on Windows)."""
	with _downloading_lock:
		paths = list(_downloading)
	not_deleted = []
	for part_path in paths:
		try:
			os.remove(part_path)
		except FileNotFoundError:
			pass
		except OSError:
			not_deleted.append(part_path)
	return not_deleted


def _sweep_stale_parts(folder):
	"""Delete .part files left in `folder` by a process that is gone (a crash or a force quit), not ours open now."""
	try:
		part_names = [n for n in os.listdir(folder) if n.endswith('.part')]
	except OSError:
		return
	with _downloading_lock:
		ours = set(_downloading)
	for part_name in part_names:
		part_path = os.path.join(folder, part_name)
		if part_path not in ours:
			_remove_quietly(part_path)


def _one(session, f, dest, stop, cancelled=lambda: False):
	"""Download one Listed file `f` to the path `dest`, by way of dest + '.part'.

	Returns (outcome, detail): 'ok' (bytes written), 'limited' ((reason, Retry-After or None)), 'not_found',
	'failed' (the last error), 'skipped' (`stop` was set or a cancel came before it started) or 'cancelled' (bytes
	written before the cancel). A rate limit sets `stop`, so the other downloads of the call start nothing new."""
	import requests
	part_path = dest + '.part'
	last_error = ''
	for attempt in range(1, FILE_TRIES + 1):
		if attempt > 1:
			time.sleep(2 * (attempt - 1))
		if stop.is_set() or cancelled():
			return 'skipped', 'stopped before it started'
		try:
			with session.get(f.url, stream=True, timeout=TIMEOUT,
			                 headers={'Accept-Encoding': 'identity'}) as response:
				if response.status_code in LIMIT_STATUSES or response.headers.get('Retry-After'):
					stop.set()
					return 'limited', (f'HTTP {response.status_code}', response.headers.get('Retry-After'))
				if response.status_code == 404:
					return 'not_found', 'HTTP 404'
				if response.status_code != 200:
					last_error = f'HTTP {response.status_code}'
					if response.status_code >= 500:
						continue                 # retried, after the wait at the top
					return 'failed', last_error
				os.makedirs(os.path.dirname(dest), exist_ok=True)
				# first_bytes: the first 4096 bytes, kept to check the CDF magic and to recognise a rate-limit page
				n_bytes, first_bytes, stopped = 0, b'', False
				with _downloading_lock:
					_downloading.add(part_path)
				try:
					with open(part_path, 'wb') as fh:
						for block in response.iter_content(CHUNK):
							if cancelled():
								stopped = True
								break
							if len(first_bytes) < 4096:
								first_bytes += block[:4096 - len(first_bytes)]
							fh.write(block)
							n_bytes += len(block)
					if stopped:
						_remove_quietly(part_path)          # closed above; a partial file never stays
						return 'cancelled', n_bytes
				finally:
					with _downloading_lock:
						_downloading.discard(part_path)
			if first_bytes.startswith(CDF_MAGIC) and n_bytes == f.size:
				_replace(part_path, dest)
				return 'ok', n_bytes
			_remove_quietly(part_path)
			start_text = first_bytes[:512].decode('latin-1').lower()
			if not first_bytes.startswith(CDF_MAGIC) and ('429' in start_text or 'too many requests' in start_text):
				stop.set()
				return 'limited', ('a rate-limit page', None)
			last_error = (f'{n_bytes} bytes, listed {f.size}'
			              + ('' if first_bytes.startswith(CDF_MAGIC) else f', starts {first_bytes[:40]!r}'))
		except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError, OSError) as exc:
			_remove_quietly(part_path)
			last_error = f'{type(exc).__name__}: {str(exc)[:120]}'
	return 'failed', last_error


def _archive_held(data_dir, inst, mode, probe):
	"""{name: CDF size} of the B and E files the preprocessed archive holds (preproc_archive.held): once a CDF is
	archived and deleted, the same name at the same size is not downloaded again. {} while the archive is off."""
	if inst not in ('scm', 'edp'):
		return {}
	import preproc_archive
	return preproc_archive.held(data_dir, inst, mode, probe)


def download(inst, mode, probes, t0, t1, data_dir, *, concurrent=None, cancelled=None, log=print):
	"""Fetch what pyspedas would fetch for [t0, t1], `concurrent` files at a time. OK, RATE_LIMITED or FAILED."""
	app_config.require_drive(data_dir)
	concurrent = concurrent or app_config.download_concurrent()
	cancelled = cancelled or (lambda: False)
	first, last = listing_window(t0, t1)
	limited = failed = False
	for probe in probes:
		dataset_id = dataset(inst, mode, probe)
		session = session_factory()
		try:
			listed = list_files(session, dataset_id, first, last)
		except _Limited as exc:
			log(f'CDAWeb refused the {dataset_id} listing ({exc}); waiting before trying again.')
			return RATE_LIMITED
		except Exception as exc:  # noqa: BLE001 -- no listing, no download; the caller decides what next
			log(f'CDAWeb listing for {dataset_id} failed: {type(exc).__name__}: {str(exc)[:200]}')
			return FAILED
		to_fetch = []
		archived_sizes = _archive_held(data_dir, inst, mode, probe)
		for listed_file in select(listed, t0):
			dest_path = local_path(data_dir, inst, mode, probe, listed_file.name)
			if archived_sizes.get(listed_file.name) == listed_file.size:
				continue                         # the preprocessed archive holds this file at its listed size
			try:
				if os.path.getsize(dest_path) == listed_file.size:
					continue                     # pyspedas' rule: same name, same size -- already here
			except OSError:
				pass
			other_versions = _other_versions(dest_path)
			if other_versions:
				log(f'  {listed_file.name}: other version(s) of this file already on disk: {", ".join(other_versions)}')
			to_fetch.append((listed_file, dest_path))
		if not to_fetch:
			continue
		for folder in {os.path.dirname(path) for _listed_file, path in to_fetch}:
			_sweep_stale_parts(folder)
		total_bytes = sum(queued.size for queued, _path in to_fetch)
		log(f'Downloading {len(to_fetch)} {inst.upper()} file(s) for MMS{probe} from CDAWeb, '
		    f'{total_bytes / 1e6:.0f} MB, {min(concurrent, len(to_fetch))} at a time ...')
		stop = threading.Event()             # set by a rate limit or a cancel: no download starts after it
		per_thread = threading.local()       # one requests session per worker thread

		def work(item):
			if not hasattr(per_thread, 'session'):
				per_thread.session = session_factory()
			return item, _one(per_thread.session, item[0], item[1], stop, cancelled)

		download_started = time.monotonic()
		n_bytes = 0
		with ThreadPoolExecutor(max_workers=min(concurrent, len(to_fetch))) as pool:
			futures = [pool.submit(work, item) for item in to_fetch]
			for future in as_completed(futures):
				(listed_file, dest_path), (outcome, detail) = future.result()
				if outcome == 'ok':
					n_bytes += detail
					log(f'  {listed_file.name} ({detail / 1e6:.1f} MB) -> {os.path.dirname(dest_path)}')
				elif outcome == 'limited':
					limited = True
					log(f'  {listed_file.name}: CDAWeb is limiting requests ({detail[0]}'
					    f'{", Retry-After " + str(detail[1]) if detail[1] else ""}); no new files start.')
				elif outcome == 'not_found':
					log(f'  {listed_file.name}: listed by CDAWeb but not found there (404); left out.')
				elif outcome == 'failed':
					failed = True
					log(f'  {listed_file.name}: download failed after {FILE_TRIES} tries ({detail}).')
				elif outcome == 'cancelled':
					log(f'  {listed_file.name}: stopped by the cancel after {detail / 1e6:.1f} MB; '
					    f'its partial file is deleted.')
				if cancelled() and not stop.is_set():
					stop.set()
					failed = True
					log('Cancelled: no new files start, the ones under way stop and their partial files are deleted; '
					    'the files already downloaded stay.')
		elapsed_s = time.monotonic() - download_started
		log(f'CDAWeb: {n_bytes / 1e6:.0f} MB in {elapsed_s:.0f} s ({n_bytes / 1e6 / max(elapsed_s, 1e-6):.1f} MB/s).')
	if limited:
		return RATE_LIMITED
	return FAILED if failed else OK


def _other_versions(dest):
	"""Names of other versions of dest's file in its folder (same stamp, another _vX.Y.Z)."""
	folder, name = os.path.split(dest)
	stem = name.rsplit('_v', 1)[0]
	try:
		return sorted(n for n in os.listdir(folder) if n != name and n.endswith('.cdf') and n.rsplit('_v', 1)[0] == stem)
	except OSError:
		return []
