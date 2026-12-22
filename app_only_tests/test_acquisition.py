"""The acquisition phase as Find events runs it (validate only, no download): every CDF the range can open is
checked once; a corrupt one is deleted and counted before anything reads it, and the window is told to fetch it."""
import os

import apptest

import cdf_validation
import conftest
import event_export as ee
import mmsdata
from mmsdata import BurstFile, Segment


def _whole(day):
	return ee.resolve_range(day.date(), None, day.date(), None)


def _scm(day, probe=1, seconds=0):
	from datetime import timedelta
	return BurstFile('scm', probe, day.replace(hour=12) + timedelta(seconds=seconds), [Segment(0, 3)])


def test_coverage_counts_files_per_probe_and_field(standard):
	_day, rng = standard
	cov = ee.check_coverage(rng, ('B', 'E', 'F'), (1, 2, 3))
	assert {k: v for k, v in cov.items() if v} == {(p, f): 1 for p in (1, 2) for f in 'BEF'}
	assert cov[(3, 'B')] == 0 and not cov.refetch


def test_valid_file_is_recorded_as_passed(day):
	(path,) = mmsdata.write_all([_scm(day)], conftest.CDF_DIR)
	ee.check_coverage(_whole(day), ('B',), (1,))
	assert cdf_validation.passed(path, 'B', pickle_root=ee.PICKLE_ROOT)


@apptest.mark.parametrize('damage', ['garbage', 'html_page', 'truncated', 'bit_flip', 'rate_limit_page'])
def test_corrupt_file_is_deleted_and_offered_again(day, damage):
	good = _scm(day, seconds=0)
	bad = _scm(day, seconds=600)
	good_path, bad_path = mmsdata.write_all([good, bad], conftest.CDF_DIR)
	data = open(bad_path, 'rb').read()
	if damage == 'garbage':
		data = os.urandom(4096)
	elif damage == 'html_page':
		data = b'<!DOCTYPE html><html><body>Service unavailable</body></html>'
	elif damage == 'truncated':
		data = data[:len(data) // 3]
	elif damage == 'bit_flip':                   # the MD5 checksum catches one flipped bit
		i = len(data) // 2
		data = data[:i] + bytes([data[i] ^ 0x01]) + data[i + 1:]
	else:
		data = b'HTTP/1.1 429 Too Many Requests\r\nRetry-After: 300\r\n\r\n'
	with open(bad_path, 'wb') as fh:
		fh.write(data)
	cov = ee.check_coverage(_whole(day), ('B',), (1,))
	assert not os.path.exists(bad_path), 'a corrupt CDF must not outlive its detection'
	assert os.path.exists(good_path)
	assert (1, 'B') in cov.refetch
	assert cov[(1, 'B')] == 1
	if damage == 'rate_limit_page':
		assert cdf_validation.attempts(bad_path, 'B', pickle_root=ee.PICKLE_ROOT) == 0     # a 429 page is not counted
	else:
		assert cdf_validation.attempts(bad_path, 'B', pickle_root=ee.PICKLE_ROOT) == 1


def test_corrupt_file_never_reaches_event_finding(day):
	(path,) = mmsdata.write_all([_scm(day)], conftest.CDF_DIR)
	with open(path, 'r+b') as fh:
		fh.truncate(1000)
	rng = _whole(day)
	ee.check_coverage(rng, ('B',), (1,))
	assert ee.find_events(rng, ('B',), (1,), log=lambda *a: None) == []
