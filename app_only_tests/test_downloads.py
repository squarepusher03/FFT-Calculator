"""Downloads from CDAWeb (here, the local fake): the files pyspedas would fetch, in its folder layout, each written
as .part and moved into place only when its size and CDF magic check out; skips, 404s, rate limits, bad transfers
and cancels."""
import os
import threading
import time
from datetime import timedelta

import apptest

import cdaweb
import conftest
import event_export as ee
from mmsdata import BurstFile, Segment

QUIET = dict(log=print)          # the log shows in a failure's report


def _files(day, probe=1):
	t = day.replace(hour=12)
	return [BurstFile('scm', probe, t, [Segment(0, 3)]), BurstFile('scm', probe, t + timedelta(hours=1), [Segment(0, 3)]),
	        BurstFile('edp', probe, t, [Segment(0, 3)]), BurstFile('fgm', probe, t, [Segment(0, 4)])]


def _no_parts(folder=conftest.CDF_DIR):
	return [os.path.join(d, n) for d, _s, ns in os.walk(folder) for n in ns if n.endswith(('.part', '.partial'))]


def _rng(day):
	return ee.resolve_range(day.date(), None, day.date(), None)


def test_listing_url_is_the_fake():
	assert cdaweb.ORIG_DATA.startswith(conftest.FAKE.url)


def test_download_missing_fetches_every_field_into_the_layout(day, fake):
	files = _files(day)
	fake.add(files)
	rng = _rng(day)
	ee.download_missing(rng, [(1, 'B'), (1, 'E'), (1, 'F')], **QUIET)
	for f in files:
		p = f.path(conftest.CDF_DIR)
		assert os.path.exists(p), p
		assert open(p, 'rb').read() == open(next(d[f.name] for d in fake.files.values() if f.name in d), 'rb').read()
	assert _no_parts() == []
	cov = ee.check_coverage(rng, ('B', 'E', 'F'), (1,))
	assert (cov[(1, 'B')], cov[(1, 'E')], cov[(1, 'F')]) == (2, 1, 1)


def test_a_file_already_here_is_not_fetched_again(day, fake):
	fake.add(_files(day))
	assert cdaweb_download(day) == cdaweb.OK
	first = len(fake.downloads())
	assert first == 2
	assert cdaweb_download(day) == cdaweb.OK
	assert len(fake.downloads()) == first


def cdaweb_download(day, **kw):
	return cdaweb.download('scm', 'scb', (1,), day, day + timedelta(days=1), conftest.CDF_DIR, **QUIET, **kw)


def test_only_the_requested_probe_is_fetched(day, fake):
	fake.add(_files(day, 1) + _files(day, 2))
	cdaweb_download(day)
	assert all(n.startswith('mms1_') for n in fake.downloads())


def test_listed_but_missing_file_is_left_out(day, fake):
	files = _files(day)
	fake.add(files)
	fake.file_status[files[1].name] = 404
	assert cdaweb_download(day) == cdaweb.OK
	assert os.path.exists(files[0].path(conftest.CDF_DIR))
	assert not os.path.exists(files[1].path(conftest.CDF_DIR))


def test_rate_limited_listing(day, fake):
	fake.add(_files(day))
	fake.listing_status['MMS1_SCM_BRST_L2_SCB'] = 429
	assert cdaweb_download(day) == cdaweb.RATE_LIMITED
	assert fake.downloads() == []


def test_rate_limited_file_stops_new_files(day, fake):
	files = _files(day)
	fake.add(files)
	fake.file_status[files[0].name] = 429
	assert cdaweb_download(day, concurrent=1) == cdaweb.RATE_LIMITED
	assert not os.path.exists(files[0].path(conftest.CDF_DIR))
	assert _no_parts() == []


@apptest.mark.parametrize('fault', ['truncate', 'html'])
def test_bad_transfer_never_lands_as_a_cdf(day, fake, fault):
	files = _files(day)
	fake.add(files)
	name = files[0].name
	if fault == 'truncate':
		fake.truncate[name] = 5000
	else:
		size = os.path.getsize(fake.files['MMS1_SCM_BRST_L2_SCB'][name])
		fake.replace_body[name] = (b'<html>oops</html>' + b' ' * size)[:size]
	assert cdaweb_download(day) == cdaweb.FAILED
	assert not os.path.exists(files[0].path(conftest.CDF_DIR))
	assert os.path.exists(files[1].path(conftest.CDF_DIR)), 'the other file still arrives'
	assert _no_parts() == []
	tries = [p for p, _s in fake.requests if p.endswith(name)]
	assert len(tries) == cdaweb.FILE_TRIES


def test_cancel_stops_the_download_under_way_and_keeps_finished_files(day, fake):
	files = _files(day)
	fake.add(files)
	fake.slow[files[1].name] = 0.5                   # ~6 s for this one; the other arrives at once
	stop = threading.Event()
	result = []
	th = threading.Thread(target=lambda: result.append(cdaweb_download(day, concurrent=2, cancelled=stop.is_set)))
	th.start()
	part = files[1].path(conftest.CDF_DIR) + '.part'
	deadline = time.monotonic() + 20
	while not os.path.exists(part) and time.monotonic() < deadline:
		time.sleep(0.05)
	assert os.path.exists(part), 'the slow file should be under way'
	stop.set()
	th.join(30)
	assert not th.is_alive()
	assert result == [cdaweb.FAILED]
	assert os.path.exists(files[0].path(conftest.CDF_DIR)), 'a finished download stays'
	assert not os.path.exists(files[1].path(conftest.CDF_DIR))
	assert not os.path.exists(part), 'the download under way is deleted'


def test_a_stale_part_file_is_swept(day, fake):
	files = _files(day)
	fake.add(files)
	stale = files[0].path(conftest.CDF_DIR) + '.part'
	os.makedirs(os.path.dirname(stale), exist_ok=True)
	open(stale, 'wb').write(b'left by a crash')
	cdaweb_download(day)
	assert not os.path.exists(stale)
	assert os.path.exists(files[0].path(conftest.CDF_DIR))


def test_listing_window_follows_pyspedas():
	from datetime import datetime
	first, last = cdaweb.listing_window(datetime(2020, 1, 1, 0, 5), datetime(2020, 1, 1, 6))
	assert first == datetime(2019, 12, 31, 23, 50)
	assert last == datetime(2020, 1, 1, 5, 59, 59)
	first, _ = cdaweb.listing_window(datetime(2020, 1, 1, 9), datetime(2020, 1, 1, 10))
	assert first == datetime(2020, 1, 1)


def test_download_with_progress_reports(day, fake):
	from download_progress import download_with_progress
	fake.add(_files(day))
	reports = []
	final = download_with_progress(_rng(day), [(1, 'B')], report=lambda *a: reports.append(a), poll_s=0.05)
	assert reports and final == reports[-1]
	done, total, _text = final
	assert done == total
