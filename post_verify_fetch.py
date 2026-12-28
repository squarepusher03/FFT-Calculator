"""The post-process verifier's own downloads (used by post_verify.py).

Shares no code with the app's downloader (cdaweb.py, acquisition.py): its own CDAWeb listing, its own choice of
version, its own transfer and checks. So a fault in the app's download path cannot hide itself by giving the
verifier the same wrong file.

  listing   CDAWeb's orig_data web service, one call per dataset and time range; one file per start stamp, the
            latest version, as the app keeps
  download  a few files at a time into a staging folder in the app's own layout
            (mms<p>/<inst>/brst/l2/<mode>/YYYY/MM/DD/<name>), written as .part and renamed only once its size is the
            listed size and it starts with the CDF magic number; up to ATTEMPTS tries per file

The staging folder belongs to post_verify, never to the app's CDF folder, so the app's archive never sees these
files.
"""
import json
import os
import ssl
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

LIST_URL = 'https://cdaweb.gsfc.nasa.gov/WS/cdasr/1/dataviews/sp_phys/datasets/{ds}/orig_data/{t0},{t1}'
USER_AGENT = 'fftcalculator-post-verify'
CDF_MAGIC = b'\xcd\xf3\x00\x01'
ATTEMPTS = 4
RETRY_WAIT_S = 10
INSTRUMENT = {'B': 'scm', 'E': 'edp'}


def _tls_context():
	"""Trust certifi's certificates as well as the system's. On a fresh Windows the system store lacks the root
	CDAWeb's chain needs (Windows fetches roots only for its own TLS), so every listing failed."""
	context = ssl.create_default_context()
	try:
		import certifi
		context.load_verify_locations(certifi.where())
	except (ImportError, OSError):
		pass
	return context


TLS = _tls_context()


def dataset(probe, field, mode):
	"""CDAWeb's dataset id: MMS1_SCM_BRST_L2_SCB, MMS1_SCM_BRST_L2_SCHB, MMS1_EDP_BRST_L2_DCE."""
	return f'MMS{probe}_{INSTRUMENT[field].upper()}_BRST_L2_{mode.upper()}'


def stamp_of(name):
	"""The 14-digit start stamp in a burst file name, as a datetime."""
	for part in name.split('_'):
		if len(part) == 14 and part.isdigit():
			return datetime.strptime(part, '%Y%m%d%H%M%S')
	raise ValueError(f'no start stamp in {name}')


def listing(probe, field, mode, t0, t1, timeout=180):
	"""[{'name', 'url', 'size', 'stamp'}] of the burst files CDAWeb lists between t0 and t1 (datetimes), one per
	start stamp (the latest version), in stamp order."""
	url = LIST_URL.format(ds=dataset(probe, field, mode), t0=t0.strftime('%Y%m%dT%H%M%SZ'),
	                      t1=t1.strftime('%Y%m%dT%H%M%SZ'))
	request = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': USER_AGENT})
	for attempt in range(ATTEMPTS):
		try:
			with urllib.request.urlopen(request, timeout=timeout, context=TLS) as response:
				body = json.load(response)
			break
		except Exception:  # noqa: BLE001 -- retried, then raised
			if attempt == ATTEMPTS - 1:
				raise
			time.sleep(RETRY_WAIT_S)
	latest = {}
	for entry in body.get('FileDescription') or []:
		name = entry['Name'].rsplit('/', 1)[-1]
		if not name.endswith('.cdf'):
			continue
		stamp = stamp_of(name)
		# a stamp listed in several versions: keep the greatest name (the version suffix compared as text)
		if stamp not in latest or name > latest[stamp]['name']:
			latest[stamp] = {'name': name, 'url': entry['Name'], 'size': int(entry['Length']), 'stamp': stamp}
	return [latest[k] for k in sorted(latest)]


def local_path(stage, probe, field, mode, f):
	"""Where the listed file f is staged under the folder stage, in the app's folder layout."""
	stamp = f['stamp']
	return os.path.join(stage, f'mms{probe}', INSTRUMENT[field], 'brst', 'l2', mode, f'{stamp:%Y}', f'{stamp:%m}',
	                    f'{stamp:%d}', f['name'])


def _fetch_one(url, dest_path, size):
	"""Download url to dest_path through a .part file, renamed into place only when its size and magic number are
	right; a bad download is deleted and raises IOError."""
	part_path = dest_path + '.part'
	os.makedirs(os.path.dirname(dest_path), exist_ok=True)
	request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
	with urllib.request.urlopen(request, timeout=600, context=TLS) as response, open(part_path, 'wb') as fh:
		while True:
			chunk = response.read(1 << 20)
			if not chunk:
				break
			fh.write(chunk)
	with open(part_path, 'rb') as fh:
		magic = fh.read(4)
	n_bytes = os.path.getsize(part_path)
	if n_bytes != size or magic != CDF_MAGIC:
		os.remove(part_path)
		raise IOError(f'{os.path.basename(dest_path)}: {n_bytes} bytes against {size} listed, magic {magic!r}')
	os.replace(part_path, dest_path)


def download(jobs, concurrent=8, cancelled=lambda: False, log=print):
	"""jobs: [(url, dest_path, size)]. Each file is fetched unless dest_path already holds the listed size. Returns
	{dest_path: error text} for the files that failed every attempt (or were cancelled)."""
	failed = {}

	def one(job):
		url, dest_path, size = job
		if os.path.exists(dest_path) and os.path.getsize(dest_path) == size:
			return
		for attempt in range(ATTEMPTS):
			if cancelled():
				failed[dest_path] = 'cancelled'
				return
			try:
				_fetch_one(url, dest_path, size)
				return
			except Exception as exc:  # noqa: BLE001 -- retried, then reported
				if attempt == ATTEMPTS - 1:
					failed[dest_path] = f'{type(exc).__name__}: {exc}'
					log(f'download failed after {ATTEMPTS} tries: {os.path.basename(dest_path)} ({exc})')
				else:
					time.sleep(RETRY_WAIT_S)

	with ThreadPoolExecutor(max_workers=max(1, int(concurrent))) as pool:
		list(pool.map(one, jobs))
	return failed
