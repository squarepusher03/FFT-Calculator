"""A local stand-in for CDAWeb's orig_data web service, on 127.0.0.1, serving synthetic CDFs.

  GET /WS/cdasr/1/dataviews/sp_phys/datasets/<DATASET>/orig_data/<t0>,<t1>
        {"FileDescription": [{"Name": <file url>, "Length": <bytes>, "StartTime": ..., "EndTime": ...}, ...]}
        every file of the dataset whose name stamp lies in [t0, t1]
  GET /files/<DATASET>/<name>   the file's bytes

The files are mmsdata.BurstFile objects written once into the server's own folder. Faults, per test:
  listing_status  {dataset: status}            the listing answers that status (e.g. 429)
  file_status     {name: status}               the file answers that status (404, 500, 429)
  truncate        {name: n}                    send only the first n bytes (the listed Length stays)
  replace_body    {name: bytes}                send these bytes instead (an HTML page, say)
  slow            {name: seconds per 64 KiB}   trickle the file, so a cancel can land mid-download
Every request is logged in .requests as (path, status).
"""
import json
import os
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import mmsdata

DATASET = {'scm': 'MMS{p}_SCM_BRST_L2_{m}', 'edp': 'MMS{p}_EDP_BRST_L2_DCE', 'fgm': 'MMS{p}_FGM_BRST_L2'}


def dataset_of(f):
	return DATASET[f.inst].format(p=f.probe, m=f.mode.upper())


class FakeCdaweb:
	def __init__(self, folder):
		self.folder = folder
		os.makedirs(folder, exist_ok=True)
		self.files = {}            # dataset -> {name: path}
		self.listing_status = {}
		self.file_status = {}
		self.truncate = {}
		self.replace_body = {}
		self.slow = {}
		self.requests = []
		self._lock = threading.Lock()
		server = self

		class Handler(BaseHTTPRequestHandler):
			def log_message(self, *a):
				pass

			def do_GET(self):
				server._get(self)

		self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
		self.httpd.daemon_threads = True
		self.url = f'http://127.0.0.1:{self.httpd.server_address[1]}'
		self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
		self._thread.start()

	def add(self, files):
		for f in files:
			path = mmsdata.write(f, self.folder)
			self.files.setdefault(dataset_of(f), {})[f.name] = path
		return self

	def file_url(self, ds, name):
		return f'{self.url}/files/{ds}/{name}'

	def close(self):
		self.httpd.shutdown()
		self.httpd.server_close()

	def _log(self, path, status):
		with self._lock:
			self.requests.append((path, status))

	def downloads(self):
		"""Names of files fetched with status 200."""
		return [p.rsplit('/', 1)[-1] for p, s in self.requests if p.startswith('/files/') and s == 200]

	def _send(self, h, status, body=b'', ctype='application/octet-stream', headers=()):
		h.send_response(status)
		h.send_header('Content-Type', ctype)
		h.send_header('Content-Length', str(len(body)))
		for k, v in headers:
			h.send_header(k, v)
		h.end_headers()
		if body:
			h.wfile.write(body)

	def _get(self, h):
		path = h.path.split('?', 1)[0]
		parts = path.strip('/').split('/')
		if path.startswith('/WS/cdasr/1/dataviews/sp_phys/datasets/') and len(parts) == 9:
			ds, (t0, t1) = parts[6], parts[8].split(',')
			status = self.listing_status.get(ds, 200)
			self._log(path, status)
			if status != 200:
				return self._send(h, status, b'refused', 'text/plain',
				                  [('Retry-After', '1')] if status in (429, 503) else [])
			lo, hi = (datetime.strptime(t, '%Y%m%dT%H%M%SZ') for t in (t0, t1))
			out = []
			for name, p in sorted(self.files.get(ds, {}).items()):
				stamp = datetime.strptime(name.split('_v')[0][-14:], '%Y%m%d%H%M%S')
				if lo <= stamp <= hi:
					out.append({'Name': self.file_url(ds, name), 'Length': os.path.getsize(p),
					            'StartTime': stamp.strftime('%Y-%m-%dT%H:%M:%S.000Z'),
					            'EndTime': stamp.strftime('%Y-%m-%dT%H:%M:%S.000Z')})
			return self._send(h, 200, json.dumps({'FileDescription': out}).encode(), 'application/json')
		if path.startswith('/files/') and len(parts) == 3:
			ds, name = parts[1], parts[2]
			p = self.files.get(ds, {}).get(name)
			status = self.file_status.get(name, 200 if p else 404)
			self._log(path, status)
			if status != 200:
				return self._send(h, status, b'error page', 'text/html',
				                  [('Retry-After', '1')] if status in (429, 503) else [])
			with open(p, 'rb') as fh:
				body = fh.read()
			body = self.replace_body.get(name, body)
			if name in self.truncate:
				body = body[:self.truncate[name]]
			h.send_response(200)
			h.send_header('Content-Type', 'application/x-cdf')
			h.send_header('Content-Length', str(len(body)))
			h.end_headers()
			delay = self.slow.get(name)
			try:
				for i in range(0, len(body), 1 << 16):
					h.wfile.write(body[i:i + (1 << 16)])
					if delay:
						h.wfile.flush()
						time.sleep(delay)
			except (BrokenPipeError, ConnectionResetError):
				pass
			return None
		self._log(path, 404)
		return self._send(h, 404, b'not found', 'text/plain')
