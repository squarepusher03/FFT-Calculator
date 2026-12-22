"""The SDC downloader without pyspedas (sdc.py, 2026-12-16) against a fake SDC: pyspedas' two requests to the letter,
pyspedas' file choice and layout, nothing but a whole CDF ever under a .cdf name, limits, one file at a time, the
time limit, cancel; and acquisition's 'sdc' source going through it."""
import os
import threading
from datetime import datetime, timedelta
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

import acquisition
import cdaweb
import ffttest
import sdc
from test_cdaweb import Resp, body, names, on_disk


class FakeSdc:
	"""files: (probe, inst, mode) -> {name: bytes}. The listing gives every file whose name stamp lies in
	[start_date, end_date], as the SDC lists by time tag."""

	def __init__(self, files, behaviour=None, listing_status=200):
		self.files, self.behaviour, self.listing_status = files, behaviour or {}, listing_status
		self.listings, self.gets, self.lock = [], [], threading.Lock()
		self.in_flight = self.max_in_flight = 0

	def session(self):
		server = self

		class Session:
			def get(self, url, **kw):
				return server.get(url, **kw)
		return Session()

	@staticmethod
	def _when(s):
		return datetime.strptime(s, '%Y-%m-%d') if len(s) == 10 else datetime.strptime(s, '%Y-%m-%d-%H-%M-%S')

	def get(self, url, stream=False, **kw):
		if url.startswith(sdc.FILE_INFO):
			self.listings.append(url)
			if self.listing_status != 200:
				return Resp(self.listing_status, headers={'Retry-After': '300'} if self.listing_status == 429 else {})
			q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
			start, end = self._when(q['start_date']), self._when(q['end_date'])
			key = (q['sc_id'][3:], q['instrument_id'], q.get('descriptor', ''))
			out = [{'file_name': n, 'file_size': len(d), 'timetag': cdaweb._stamp(n).strftime('%Y-%m-%dT%H:%M:%S')}
			       for n, d in self.files.get(key, {}).items() if start <= cdaweb._stamp(n) <= end]
			return Resp(json_data={'files': out})
		assert url.startswith(sdc.DOWNLOAD + '?file=')
		name = unquote(url.split('?file=', 1)[1])
		with self.lock:
			self.gets.append(name)
			self.in_flight += 1
			self.max_in_flight = max(self.max_in_flight, self.in_flight)
		step = self.behaviour.get(name)
		resp = step if isinstance(step, Resp) else Resp(content=next(d[name] for d in self.files.values() if name in d))
		resp.on_close = self._closed
		return resp

	def _closed(self):
		with self.lock:
			self.in_flight -= 1


def use(monkeypatch, server):
	monkeypatch.setattr(sdc, 'session_factory', server.session)


def scb(stamps, probe=1):
	return {(str(probe), 'scm', 'scb'): {n: body(n) for n in names(probe, 'scb', stamps)}}


T0, T1 = datetime(2017, 3, 15, 13, 10), datetime(2017, 3, 15, 13, 20)
STAMPS = ['20170315130000', '20170315130800', '20170315131200', '20170315131600', '20170315132500']


# ---------------------------------------------------------------------------
# pyspedas' requests, to the letter (mms_load_data.py, 1.7.28)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('t0, t1, start, end', [
	(datetime(2017, 3, 15, 13, 10), datetime(2017, 3, 15, 13, 20), '2017-03-15', '2017-03-15-13-19-59'),
	(datetime(2017, 3, 15, 0, 9, 59), datetime(2017, 3, 15, 0, 30), '2017-03-14-23-50-00', '2017-03-15-00-29-59'),
	(datetime(2017, 3, 15, 0, 10, 1), datetime(2017, 3, 15, 0, 30), '2017-03-15', '2017-03-15-00-29-59'),
	(datetime(2017, 3, 15), datetime(2017, 3, 16), '2017-03-14-23-50-00', '2017-03-15-23-59-59'),
	(datetime(2017, 3, 15, 13, 10, 0, 700000), datetime(2017, 3, 15, 13, 20, 0, 50000), '2017-03-15', '2017-03-15-13-19-59'),
])
def test_the_dates_are_the_strings_pyspedas_sends(t0, t1, start, end):
	assert sdc.sdc_dates(t0, t1) == (start, end)


def test_the_listing_url_is_pyspedas_own():
	assert sdc.listing_url('scm', 'scb', '1', T0, T1) == (
		'https://lasp.colorado.edu/mms/sdc/public/files/api/v1/file_info/science?start_date=2017-03-15'
		'&end_date=2017-03-15-13-19-59&sc_id=mms1&instrument_id=scm&data_rate_mode=brst&data_level=l2&descriptor=scb')
	assert sdc.listing_url('fgm', '', '4', T0, T1).endswith('&sc_id=mms4&instrument_id=fgm&data_rate_mode=brst&data_level=l2')
	with pytest.raises(ValueError):
		sdc.listing_url('fpi', 'des', '1', T0, T1)


# ---------------------------------------------------------------------------
# what it fetches, where it puts it
# ---------------------------------------------------------------------------

def test_it_fetches_what_pyspedas_would_and_nothing_else(tmp_path, monkeypatch):
	server = FakeSdc(scb(STAMPS))
	use(monkeypatch, server)
	assert sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None) == sdc.OK
	want = names(1, 'scb', STAMPS[1:4])          # the last one before 13:10 on; 13:25 is past the listing
	assert sorted(server.gets) == sorted(want)
	assert on_disk(tmp_path) == {f'mms1/scm/brst/l2/scb/2017/03/15/{n}' for n in want}
	for n in want:
		with open(tmp_path / 'mms1/scm/brst/l2/scb/2017/03/15' / n, 'rb') as fh:
			assert fh.read() == body(n)


def test_fgm_has_no_descriptor_and_its_own_folder(tmp_path, monkeypatch):
	files = {('2', 'fgm', ''): {n: body(n) for n in names(2, 'fgm', ['20170315131200'])}}
	server = FakeSdc(files)
	use(monkeypatch, server)
	assert sdc.download('fgm', '', ['2'], T0, T1, str(tmp_path), log=lambda m: None) == sdc.OK
	assert 'descriptor' not in server.listings[0]
	assert on_disk(tmp_path) == {f'mms2/fgm/brst/l2/2017/03/15/{names(2, "fgm", ["20170315131200"])[0]}'}


def test_a_same_size_file_is_not_fetched_again_but_a_different_size_is(tmp_path, monkeypatch):
	server = FakeSdc(scb(STAMPS))
	use(monkeypatch, server)
	a, b = names(1, 'scb', STAMPS[1:3])
	folder = tmp_path / 'mms1/scm/brst/l2/scb/2017/03/15'
	folder.mkdir(parents=True)
	(folder / a).write_bytes(body(a))
	(folder / b).write_bytes(b'short')
	assert sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None) == sdc.OK
	assert a not in server.gets and b in server.gets
	assert (folder / b).read_bytes() == body(b)


def test_a_file_the_archive_holds_at_its_size_is_not_fetched(tmp_path, monkeypatch):
	server = FakeSdc(scb(STAMPS))
	use(monkeypatch, server)
	held = names(1, 'scb', STAMPS[2:3])[0]
	monkeypatch.setattr(cdaweb, '_archive_held', lambda *a: {held: len(body(held))})
	assert sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None) == sdc.OK
	assert held not in server.gets and len(server.gets) == 2


def test_one_file_at_a_time(tmp_path, monkeypatch):
	server = FakeSdc(scb(STAMPS))
	use(monkeypatch, server)
	sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None)
	assert server.max_in_flight == 1 and len(server.gets) == 3


# ---------------------------------------------------------------------------
# limits and failures: nothing but a whole CDF under a .cdf name
# ---------------------------------------------------------------------------

def test_a_429_stops_new_files_keeps_the_finished_one_and_writes_nothing_for_it(tmp_path, monkeypatch):
	second = names(1, 'scb', STAMPS[2:3])[0]
	server = FakeSdc(scb(STAMPS), behaviour={second: Resp(429, headers={'Retry-After': '300'})})
	use(monkeypatch, server)
	assert sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None) == sdc.RATE_LIMITED
	assert server.gets == names(1, 'scb', STAMPS[1:3])            # the third never started
	assert on_disk(tmp_path) == {f'mms1/scm/brst/l2/scb/2017/03/15/{names(1, "scb", STAMPS[1:2])[0]}'}


@pytest.mark.parametrize('page', [b'HTTP/1.1 429 Too Many Requests\r\nContent-Type: text/html\r\nRetry-After: 300\r\n',
                                  b'<html><body>Too Many Requests</body></html>'])
def test_a_rate_limit_page_sent_as_200_never_lands_under_a_cdf_name(tmp_path, monkeypatch, page):
	first = names(1, 'scb', STAMPS[1:2])[0]
	server = FakeSdc(scb(STAMPS), behaviour={first: Resp(content=page)})
	use(monkeypatch, server)
	assert sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None) == sdc.RATE_LIMITED
	assert on_disk(tmp_path) == set()


@pytest.mark.parametrize('status, outcome', [(429, sdc.RATE_LIMITED), (503, sdc.RATE_LIMITED), (500, sdc.FAILED)])
def test_a_refused_listing(tmp_path, monkeypatch, status, outcome):
	server = FakeSdc(scb(STAMPS), listing_status=status)
	use(monkeypatch, server)
	assert sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None) == outcome
	assert server.gets == [] and on_disk(tmp_path) == set()


def test_a_short_transfer_is_retried_then_failed_and_nothing_is_written(tmp_path, monkeypatch):
	monkeypatch.setattr(cdaweb.time, 'sleep', lambda s: None)
	first = names(1, 'scb', STAMPS[1:2])[0]
	server = FakeSdc(scb(STAMPS), behaviour={first: Resp(content=body(first)[:1000])})
	use(monkeypatch, server)
	assert sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None) == sdc.FAILED
	assert server.gets.count(first) == cdaweb.FILE_TRIES
	assert not any(p.endswith(first) or p.endswith('.part') for p in on_disk(tmp_path))


def test_the_time_limit_stops_new_files_and_keeps_what_came(tmp_path, monkeypatch):
	server = FakeSdc(scb(STAMPS))
	use(monkeypatch, server)
	# The clock reads 1000 s once the first file has been asked for: the second must not start.
	monkeypatch.setattr(sdc.time, 'monotonic', lambda: 1000.0 if server.gets else 0.0)
	assert sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None, time_limit=900) == sdc.FAILED
	assert server.gets == names(1, 'scb', STAMPS[1:2])
	assert len(on_disk(tmp_path)) == 1


def test_a_cancel_starts_nothing_more(tmp_path, monkeypatch):
	server = FakeSdc(scb(STAMPS))
	use(monkeypatch, server)
	calls = []

	def cancelled():
		calls.append(1)
		return len(server.gets) >= 1 and server.in_flight == 0
	assert sdc.download('scm', 'scb', ['1'], T0, T1, str(tmp_path), log=lambda m: None, cancelled=cancelled) == sdc.FAILED
	assert server.gets == names(1, 'scb', STAMPS[1:2])
	assert not any(p.endswith('.part') for p in on_disk(tmp_path))


# ---------------------------------------------------------------------------
# acquisition's 'sdc' source
# ---------------------------------------------------------------------------

def test_acquisition_sdc_source_goes_through_sdc_py(tmp_path, monkeypatch):
	seen = {}

	def fake(inst, mode, probes, t0, t1, data_dir, **kw):
		seen.update(inst=inst, mode=mode, probes=probes, t0=t0, t1=t1, data_dir=data_dir, **kw)
		return sdc.OK
	monkeypatch.setattr(sdc, 'download', fake)
	got = acquisition._sdc_download('scm', 'scb', [1, 2], T0, T1, str(tmp_path), cancelled=lambda: False, log=print)
	assert got == sdc.OK
	assert seen['probes'] == ['1', '2'] and seen['time_limit'] == ffttest.DOWNLOAD_TIMEOUT_S
	assert acquisition._sdc_download.wants_context
	assert acquisition._pacer_for(acquisition._sdc_download) is acquisition._PACER


def test_acquisition_with_the_sdc_never_imports_pyspedas(tmp_path, monkeypatch):
	import sys
	server = FakeSdc(scb(STAMPS))
	use(monkeypatch, server)
	monkeypatch.setitem(sys.modules, 'pyspedas', None)        # any import of it would raise ImportError
	assert acquisition._sdc_download('scm', 'scb', [1], T0, T1, str(tmp_path), log=lambda m: None) == sdc.OK
	assert len(server.gets) == 3


def test_near_midnight_the_listing_reaches_into_the_previous_evening(tmp_path, monkeypatch):
	files = scb(['20170314235200', '20170315000300'])
	server = FakeSdc(files)
	use(monkeypatch, server)
	t0 = datetime(2017, 3, 15, 0, 2)            # the 23:52 file is the last one stamped before it
	assert sdc.download('scm', 'scb', ['1'], t0, t0 + timedelta(minutes=5), str(tmp_path), log=lambda m: None) == sdc.OK
	assert 'start_date=2017-03-14-23-50-00' in server.listings[0]
	assert sorted(server.gets) == names(1, 'scb', ['20170314235200', '20170315000300'])
	assert os.path.isfile(tmp_path / 'mms1/scm/brst/l2/scb/2017/03/14' / names(1, 'scb', ['20170314235200'])[0])
