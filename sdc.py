"""The LASP MMS SDC as a download source, without pyspedas.

Graham, 2026-12-16: "look for another way to access SDC without using pyspedas, if we're really not using pyspedas
for anything." The app used pyspedas for nothing else: acquisition._sdc_download ran its MMS loaders in a process of
their own, and `import pyspedas` alone brings 25 packages the window never uses (astropy, xarray, netCDF4, spacepy,
hapiclient, viresclient, PyWavelets ...: its package imports every mission it supports). The download itself is two
requests pyspedas makes with `requests` (pyspedas/projects/mms/mms_load_data.py, 1.7.28, public access):

  listing  GET {FILE_INFO}?start_date=..&end_date=..&sc_id=mms<p>&instrument_id=<inst>&data_rate_mode=brst
               &data_level=l2[&descriptor=<mode>]          ->  {"files": [{"file_name", "file_size", "timetag"}, ...]}
  file     GET {DOWNLOAD}?file=<file_name>

This module makes the same two requests and keeps pyspedas' rules, the ones cdaweb.py already reproduces and tests:

  * the same window: start_date is t0's day, or 600 s before it when t0 is within 600 s of midnight; end_date is
    t1 - 0.1 s at whole seconds (cdaweb.listing_window; pyspedas' own strings, sdc_dates)
  * the same choice from the listing: every file from the last one stamped before t0 on (cdaweb.select, which is
    mms_files_in_interval)
  * the same layout, <data_dir>/mms<p>/<inst>/brst/l2/[<mode>/]YYYY/MM/DD/<name>, and the same skip: a file already
    there, or held by the preprocessed archive, at the listed size is not fetched again

and cdaweb.py's careful download (cdaweb._one): each file goes to <name>.part and is moved into place only when its
size equals the listing's and it starts with a CDF's magic number, so a rate-limit page never lands under a .cdf name
(pyspedas wrote those pages as CDFs: 1,040 of them on E:, deleted 2026-10-01); a 429 or 503, any Retry-After, or such
a page stops new files and makes the call RATE_LIMITED; a cancel stops the file under way and deletes its .part.

One file at a time, as pyspedas: the SDC serves 0.3-0.9 MB/s a file and one rate limit covers its listings and its
downloads (2026-09-13). acquisition paces SDC calls with its _PACER as before. A call stops starting new files after
`time_limit` seconds (ffttest.DOWNLOAD_TIMEOUT_S, as pyspedas' process was stopped after it) and returns FAILED: the
files it got stay, and the next attempt skips them by their size.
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
	(Colons in them get HTTP 400, 2026-10-02.)"""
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
	r = session.get(listing_url(inst, mode, probe, t0, t1), timeout=cdaweb.TIMEOUT)
	if r.status_code in cdaweb.LIMIT_STATUSES or r.headers.get('Retry-After'):
		raise cdaweb._Limited(f'listing answered HTTP {r.status_code}', r.headers.get('Retry-After'))
	r.raise_for_status()
	out = []
	for f in r.json().get('files', []):
		name = f.get('file_name') or ''
		try:
			stamp = cdaweb._stamp(name)
		except ValueError:
			continue                     # mms_files_in_interval also keeps only names with a stamp and a version
		out.append(Listed(stamp, name, f'{DOWNLOAD}?file={quote(name)}', int(f['file_size'])))
	return sorted(out)


def download(inst, mode, probes, t0, t1, data_dir, *, cancelled=None, log=print, time_limit=None):
	"""Fetch from the SDC what pyspedas would fetch for [t0, t1], one file at a time. OK, RATE_LIMITED or FAILED."""
	app_config.require_drive(data_dir)
	cancelled = cancelled or (lambda: False)
	t_call = time.monotonic()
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
		held = cdaweb._archive_held(data_dir, inst, mode, probe)
		todo = []
		for f in select(listed, t0):
			dest = local_path(data_dir, inst, mode, probe, f.name)
			if held.get(f.name) == f.size:
				continue                         # the preprocessed archive holds this file at its listed size
			try:
				if os.path.getsize(dest) == f.size:
					continue                     # pyspedas' rule: same name, same size -- already here
			except OSError:
				pass
			others = cdaweb._other_versions(dest)
			if others:
				log(f'  {f.name}: other version(s) of this file already on disk: {", ".join(others)}')
			todo.append((f, dest))
		if not todo:
			continue
		for folder in {os.path.dirname(d) for _f, d in todo}:
			cdaweb._sweep_stale_parts(folder)
		log(f'Downloading {len(todo)} {inst.upper()} file(s) for MMS{probe} from the SDC, '
		    f'{sum(f.size for f, _d in todo) / 1e6:.0f} MB, one at a time ...')
		stop = threading.Event()
		t_start, got = time.monotonic(), 0
		for f, dest in todo:
			if cancelled():
				failed = True
				log('Cancelled: no new files start; the files already downloaded stay.')
				break
			if time_limit is not None and time.monotonic() - t_call > time_limit:
				failed = True
				log(f'This SDC call has run {time_limit:.0f} s: no new files start; the next attempt goes on from here.')
				break
			outcome, detail = cdaweb._one(session, f, dest, stop, cancelled)
			if outcome == 'ok':
				got += detail
				log(f'  {f.name} ({detail / 1e6:.1f} MB) -> {os.path.dirname(dest)}')
			elif outcome == 'limited':
				limited = True
				log(f'  {f.name}: the SDC is limiting requests ({detail[0]}'
				    f'{", Retry-After " + str(detail[1]) if detail[1] else ""}); no new files start.')
				break
			elif outcome == 'not_found':
				log(f'  {f.name}: listed by the SDC but not found there (404); left out.')
			elif outcome == 'failed':
				failed = True
				log(f'  {f.name}: download failed after {cdaweb.FILE_TRIES} tries ({detail}).')
			elif outcome == 'cancelled':
				failed = True
				log(f'  {f.name}: stopped by the cancel after {detail / 1e6:.1f} MB; its partial file is deleted.')
				break
		el = time.monotonic() - t_start
		log(f'SDC: {got / 1e6:.0f} MB in {el:.0f} s ({got / 1e6 / max(el, 1e-6):.1f} MB/s).')
		if limited or (failed and (cancelled() or (time_limit is not None and time.monotonic() - t_call > time_limit))):
			break
	if limited:
		return RATE_LIMITED
	return FAILED if failed else OK
