"""The LASP MMS SDC as a download source (the 'sdc' setting), with the same two requests pyspedas makes.

pyspedas would do the same job, but importing it pulls in some 25 packages the app never uses (astropy, xarray,
netCDF4, spacepy, ...). The requests are pyspedas' own (pyspedas/projects/mms/mms_load_data.py, 1.7.28, public
access):

  listing  GET {FILE_INFO}?start_date=..&end_date=..&sc_id=mms<p>&instrument_id=<inst>&data_rate_mode=brst
               &data_level=l2[&descriptor=<mode>]          ->  {"files": [{"file_name", "file_size", "timetag"}, ...]}
  file     GET {DOWNLOAD}?file=<file_name>

and so are the rules, which cdaweb.py also reproduces:

  * the window: start_date is t0's day, or 600 s before it when t0 is within 600 s of midnight; end_date is
    t1 - 0.1 s at whole seconds (cdaweb.listing_window; pyspedas' own strings, sdc_dates)
  * the choice from the listing: every file from the last one stamped before t0 on (cdaweb.select, which is
    pyspedas' mms_files_in_interval)
  * the layout, <data_dir>/mms<p>/<inst>/brst/l2/[<mode>/]YYYY/MM/DD/<name>, and the skip: a file already there, or
    held by the preprocessed archive, at the listed size is not fetched again

Each file is fetched by cdaweb._one: it goes to <name>.part and is moved into place only when its size equals the
listing's and it starts with a CDF's magic number, so a rate-limit page never lands under a .cdf name. A 429 or 503,
any Retry-After, or such a page stops new files and makes the call RATE_LIMITED; a cancel stops the file under way
and deletes its .part.

One file at a time: the SDC serves 0.3-0.9 MB/s a file and one rate limit covers its listings and its downloads.
acquisition paces SDC calls with its _PACER. A call stops starting new files after `time_limit` seconds
(ffttest.DOWNLOAD_TIMEOUT_S) and returns FAILED: the files it got stay, and the next attempt skips them by their size.
"""
import os
import threading
import time
from urllib.parse import quote

import app_config
import cdaweb
from cdaweb import FAILED, OK, RATE_LIMITED, Listed, listing_window, local_path, select

BASE = 'https://lasp.colorado.edu/mms/sdc/public/files/api/v1'
FILE_INFO = BASE + '/file_info/science'
DOWNLOAD = BASE + '/download/science'
# The burst data the app downloads, as pyspedas names them: instrument_id, and its datatype as the descriptor.
KINDS = {('scm', 'scb'), ('scm', 'schb'), ('edp', 'dce'), ('fgm', '')}


def _session():
	import requests
	return requests.Session()


# Tests swap this for a fake; nothing else in this module touches the network.
session_factory = _session


def sdc_dates(t0, t1):
	"""(start_date, end_date) exactly as pyspedas writes them: start_date '%Y-%m-%d' (t0's day), or, when t0 is
	within 600 s of midnight, '%Y-%m-%d-%H-%M-%S' of 600 s before it; end_date '%Y-%m-%d-%H-%M-%S' of t1 - 0.1 s.
	(The SDC answers HTTP 400 to times written with colons.)"""
	first, last = listing_window(t0, t1)
	start = f'{first:%Y-%m-%d}' if (first.hour, first.minute, first.second) == (0, 0, 0) else f'{first:%Y-%m-%d-%H-%M-%S}'
	return start, f'{last:%Y-%m-%d-%H-%M-%S}'


def listing_url(inst, mode, probe, t0, t1):
	"""The file_info request pyspedas would send for this burst data and range, its parameters in its order."""
	if (inst, mode) not in KINDS:
		raise ValueError(f'no SDC burst data for {inst} {mode!r}: only SCM scb/schb, EDP dce and FGM')
	start, end = sdc_dates(t0, t1)
	url = (f'{FILE_INFO}?start_date={start}&end_date={end}&sc_id=mms{probe}&instrument_id={inst}'
	       f'&data_rate_mode=brst&data_level=l2')
	return url + (f'&descriptor={mode}' if mode else '')


def list_files(session, inst, mode, probe, t0, t1):
	"""[Listed] for every file the SDC lists for the request (by the stamp in its name), sorted."""
	response = session.get(listing_url(inst, mode, probe, t0, t1), timeout=cdaweb.TIMEOUT)
	if response.status_code in cdaweb.LIMIT_STATUSES or response.headers.get('Retry-After'):
		raise cdaweb._Limited(f'listing answered HTTP {response.status_code}', response.headers.get('Retry-After'))
	response.raise_for_status()
	files = []
	for entry in response.json().get('files', []):
		name = entry.get('file_name') or ''
		try:
			stamp = cdaweb._stamp(name)
		except ValueError:
			continue                     # mms_files_in_interval also keeps only names with a stamp and a version
		files.append(Listed(stamp, name, f'{DOWNLOAD}?file={quote(name)}', int(entry['file_size'])))
	return sorted(files)


def download(inst, mode, probes, t0, t1, data_dir, *, cancelled=None, log=print, time_limit=None):
	"""Fetch from the SDC what pyspedas would fetch for [t0, t1], one file at a time. OK, RATE_LIMITED or FAILED."""
	app_config.require_drive(data_dir)
	cancelled = cancelled or (lambda: False)
	call_started = time.monotonic()
	limited = failed = False
	for probe in probes:
		session = session_factory()
		try:
			listed = list_files(session, inst, mode, probe, t0, t1)
		except cdaweb._Limited as exc:
			log(f'The SDC refused the MMS{probe} {inst.upper()} listing ({exc}); waiting before trying again.')
			return RATE_LIMITED
		except Exception as exc:  # noqa: BLE001 -- no listing, no download; the caller decides what next
			log(f'SDC listing for MMS{probe} {inst.upper()} {mode} failed: {type(exc).__name__}: {str(exc)[:200]}')
			return FAILED
		archived_sizes = cdaweb._archive_held(data_dir, inst, mode, probe)
		to_fetch = []
		for listed_file in select(listed, t0):
			dest_path = local_path(data_dir, inst, mode, probe, listed_file.name)
			if archived_sizes.get(listed_file.name) == listed_file.size:
				continue                         # the preprocessed archive holds this file at its listed size
			try:
				if os.path.getsize(dest_path) == listed_file.size:
					continue                     # pyspedas' rule: same name, same size -- already here
			except OSError:
				pass
			other_versions = cdaweb._other_versions(dest_path)
			if other_versions:
				log(f'  {listed_file.name}: other version(s) of this file already on disk: {", ".join(other_versions)}')
			to_fetch.append((listed_file, dest_path))
		if not to_fetch:
			continue
		for folder in {os.path.dirname(path) for _listed_file, path in to_fetch}:
			cdaweb._sweep_stale_parts(folder)
		log(f'Downloading {len(to_fetch)} {inst.upper()} file(s) for MMS{probe} from the SDC, '
		    f'{sum(queued.size for queued, _path in to_fetch) / 1e6:.0f} MB, one at a time ...')
		# _one stops when this is set; it sets it itself on a rate limit. One file at a time, so nothing else does.
		stop = threading.Event()
		download_started, n_bytes = time.monotonic(), 0
		for listed_file, dest_path in to_fetch:
			if cancelled():
				failed = True
				log('Cancelled: no new files start; the files already downloaded stay.')
				break
			if time_limit is not None and time.monotonic() - call_started > time_limit:
				failed = True
				log(f'This SDC call has run {time_limit:.0f} s: no new files start; the next attempt goes on from here.')
				break
			outcome, detail = cdaweb._one(session, listed_file, dest_path, stop, cancelled)
			if outcome == 'ok':
				n_bytes += detail
				log(f'  {listed_file.name} ({detail / 1e6:.1f} MB) -> {os.path.dirname(dest_path)}')
			elif outcome == 'limited':
				limited = True
				log(f'  {listed_file.name}: the SDC is limiting requests ({detail[0]}'
				    f'{", Retry-After " + str(detail[1]) if detail[1] else ""}); no new files start.')
				break
			elif outcome == 'not_found':
				log(f'  {listed_file.name}: listed by the SDC but not found there (404); left out.')
			elif outcome == 'failed':
				failed = True
				log(f'  {listed_file.name}: download failed after {cdaweb.FILE_TRIES} tries ({detail}).')
			elif outcome == 'cancelled':
				failed = True
				log(f'  {listed_file.name}: stopped by the cancel after {detail / 1e6:.1f} MB; '
				    f'its partial file is deleted.')
				break
		elapsed_s = time.monotonic() - download_started
		log(f'SDC: {n_bytes / 1e6:.0f} MB in {elapsed_s:.0f} s ({n_bytes / 1e6 / max(elapsed_s, 1e-6):.1f} MB/s).')
		# A rate limit, a cancel or the time limit ends the whole call; a file that failed does not stop the next probe.
		if limited or (failed and (cancelled() or (time_limit is not None
		                                           and time.monotonic() - call_started > time_limit))):
			break
	if limited:
		return RATE_LIMITED
	return FAILED if failed else OK
