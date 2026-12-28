"""Parseval: the power a CSV row holds, summed over frequency (mean PSD x channel width), equals the signal's mean
square, i.e. the variance of |field| in that row's window. The synthetic signals are known exactly, so this is a
check against physics, not against the code: a wrong window normalisation, a one-sided spectrum counted once or
twice, a bin edge off by one, a channel width wrong or a window shifted shows up as power that does not add up.

Every row is checked, not only the mean: each one is a full window (the app fills a window or drops it)."""
import os

import numpy as np

import apptest

import conftest
import event_export as ee
import exporting as X
import mmsdata
from mmsdata import BurstFile, Segment

NYQUIST = {'B': 4096, 'E': 4096}            # scb and dce: 8192 samples/s


def _day_of(day, field, segment, seconds=6.0):
	inst = 'scm' if field == 'B' else 'edp'
	mmsdata.write_all([BurstFile(inst, 1, day.replace(hour=12), [segment]),
	                   BurstFile('fgm', 1, day.replace(hour=12), [Segment(0, seconds + 1)])], conftest.CDF_DIR)
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	(ev,) = ee.find_events(rng, (field,), (1,), **X.QUIET)
	return rng, ev


def _rows(out_dir, rng, ev, field, lpf_hz):
	"""Each row's spectrum (rows, channels) and the bin edges."""
	s = ee.ExportSettings(root=out_dir, rng=rng, fields=(field,), lpf_hz=lpf_hz, fce=False, graph=False,
	                      span=ee.events_span([ev]))
	outcomes, _ = X.run(s, [ev], images=False)
	assert outcomes[ev] == ee.WRITTEN, outcomes[ev]
	(csv,) = X.event_csvs(s.top_dir)
	_labels, values = X.read_tall(csv)
	return values, X.edges(s.top_dir, field)


def _power(values, edge_list):
	return X.integrated_power(values, edge_list)


def _band(values, edge_list, freq_hz, halfwidth=1):
	"""The power in the channel holding freq_hz and `halfwidth` channels on each side (a Hann window spreads a tone
	over neighbouring frequencies, which can sit in the next channel)."""
	widths = np.diff([0] + list(edge_list))
	c = X.channel_of(freq_hz, edge_list)
	lo, hi = max(c - halfwidth, 2), min(c + halfwidth + 1, len(edge_list))
	return (values[:, lo:hi] * widths[lo:hi]).sum(axis=1)


@apptest.mark.parametrize('freq, amp', [(180.0, 0.5), (500.0, 1.0), (1300.0, 3.0), (3000.0, 1.0)])
def test_one_tone_every_row(day, out_dir, freq, amp):
	seg = Segment(0, 6.0, True, freq, amp)
	rng, ev = _day_of(day, 'B', seg)
	values, edge_list = _rows(out_dir, rng, ev, 'B', NYQUIST['B'])
	power = _power(values, edge_list)
	assert len(power) > 50
	np.testing.assert_allclose(power, seg.mean_square(), rtol=0.01)
	assert np.all(_band(values, edge_list, freq) > 0.98 * power), 'the power sits at the tone'


def test_one_tone_in_e(day, out_dir):
	seg = Segment(0, 6.0, True, 800.0, 2.0)
	rng, ev = _day_of(day, 'E', seg)
	values, edge_list = _rows(out_dir, rng, ev, 'E', NYQUIST['E'])
	np.testing.assert_allclose(_power(values, edge_list), seg.mean_square(), rtol=0.01)


def test_power_scales_as_the_square_of_the_amplitude(day, out_dir):
	powers = []
	for k, amp in enumerate((1.0, 2.0, 4.0)):
		d = day.replace(hour=12 + k)
		mmsdata.write_all([BurstFile('scm', 1, d, [Segment(0, 6.0, True, 700.0, amp)]),
		                   BurstFile('fgm', 1, d, [Segment(0, 7.0)])], conftest.CDF_DIR)
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	events = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	assert len(events) == 3
	s = ee.ExportSettings(root=out_dir, rng=rng, fields=('B',), lpf_hz=4096, fce=False, graph=False,
	                      span=ee.events_span(events))
	X.run(s, events, images=False)
	for csv in X.event_csvs(s.top_dir):
		powers.append(_power(X.read_tall(csv)[1], X.edges(s.top_dir, 'B')).mean())
	np.testing.assert_allclose(np.array(powers) / powers[0], [1, 4, 16], rtol=0.01)


def test_two_tones_add_and_stay_apart(day, out_dir):
	seg = Segment(0, 6.0, tones=[(300.0, 1.0), (2000.0, 2.0)])
	rng, ev = _day_of(day, 'B', seg)
	values, edge_list = _rows(out_dir, rng, ev, 'B', NYQUIST['B'])
	np.testing.assert_allclose(_power(values, edge_list), 0.5 + 2.0, rtol=0.01)
	np.testing.assert_allclose(_band(values, edge_list, 300.0), 0.5, rtol=0.02)
	np.testing.assert_allclose(_band(values, edge_list, 2000.0), 2.0, rtol=0.02)


def test_white_noise_integrates_to_its_variance(day, out_dir):
	"""Broadband: the spectrum's integral is the variance whatever its shape, if the PSD is normalised for power
	(a tone alone would pass with a normalisation that is right only for tones)."""
	seg = Segment(0, 8.0, noise=0.5, tones=[], seed=7)
	rng, ev = _day_of(day, 'B', seg, seconds=8.0)
	values, edge_list = _rows(out_dir, rng, ev, 'B', NYQUIST['B'])
	power = _power(values, edge_list)
	lost = edge_list[1] / NYQUIST['B']                  # the two lowest channels are left out of the sum
	assert abs(power.mean() / (seg.noise ** 2 * (1 - lost)) - 1) < 0.02, power.mean()
	assert np.all(np.abs(power / power.mean() - 1) < 0.15), 'every row near the mean (4096 samples a window)'


def test_the_ceiling_keeps_out_what_is_above_it(day, out_dir):
	"""Noise with lpf at half the Nyquist frequency: half the variance; a tone above lpf: none of it."""
	seg = Segment(0, 8.0, noise=0.5, tones=[(3000.0, 2.0)], seed=11)
	rng, ev = _day_of(day, 'B', seg, seconds=8.0)
	values, edge_list = _rows(out_dir, rng, ev, 'B', 2048)
	assert edge_list[-1] == 2048
	lost = edge_list[1] / NYQUIST['B']
	assert abs(_power(values, edge_list).mean() / (seg.noise ** 2 * (0.5 - lost)) - 1) < 0.03


def test_parseval_holds_through_the_archive(day, out_dir, settings):
	"""The archive keeps float32 |field| instead of the CDF's x, y, z: the power must not change."""
	settings.update('archive', {'enabled': True, 'delete_cdfs': True})
	seg = Segment(0, 6.0, tones=[(450.0, 1.5), (1800.0, 0.5)], noise=0.1, seed=3)
	scm = BurstFile('scm', 1, day.replace(hour=12), [seg])
	mmsdata.write_all([scm, BurstFile('fgm', 1, day.replace(hour=12), [Segment(0, 7.0)])], conftest.CDF_DIR)
	rng = ee.resolve_range(day.date(), None, day.date(), None)
	ee.check_coverage(rng, ('B', 'F'), (1,))                     # acquisition archives the CDF and deletes it
	import preproc_archive
	assert not os.path.exists(scm.path(conftest.CDF_DIR)) and preproc_archive.archived_only(scm.path(conftest.CDF_DIR))
	(ev,) = ee.find_events(rng, ('B',), (1,), **X.QUIET)
	values, edge_list = _rows(out_dir, rng, ev, 'B', NYQUIST['B'])
	lost = edge_list[1] / NYQUIST['B']
	expected = 1.5 ** 2 / 2 + 0.5 ** 2 / 2 + 0.1 ** 2 * (1 - lost)
	np.testing.assert_allclose(_power(values, edge_list).mean(), expected, rtol=0.01)
