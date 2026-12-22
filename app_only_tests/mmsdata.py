"""Synthetic MMS burst CDFs for the app suite: SCM (B), EDP (E) and FGM files with the variable names, types and
folder layout of the real L2 burst products, written with cdflib (the app reads with cdflib too).

Nothing here comes from the app: the names are the public MMS L2 conventions, so a file the app accepts is one a
real download would also be.

A file is described by its segments: (offset_s, duration_s, quality) runs, each sampled at the instrument's real
step (122072 ns for scb/dce, 61036 ns for schb, 1/128 s for FGM). Signal: a tone of known frequency and amplitude
(the magnitude, which the app FFTs, is amp * (2 + sin 2 pi f t)), so a spectrum can be checked for its peak and its
power.
"""
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
from cdflib import cdfepoch
from cdflib.cdfwrite import CDF

STEP_NS = {'scb': 122072, 'schb': 61036, 'dce': 122072, 'fgm': 7812500}
VERSION = {'scm': 'v2.2.0', 'edp': 'v3.0.0', 'fgm': 'v5.1.0'}


@dataclass
class Segment:
	offset_s: float           # from the file's stamp
	duration_s: float
	good: bool = True         # SCM: 'GGG' vs 'ZZZ' (and zeros); EDP: quality 3 vs 0
	freq_hz: float = 500.0
	amp: float = 1.0
	quality: int = None       # EDP only: the quality value written (default 3 when good, 0 when not)
	samples: int = None       # exactly this many samples, instead of duration_s's worth
	tones: list = None        # [(freq_hz, amp), ...] instead of the one tone: |field| = offset + sum of amp sin(2 pi f t)
	noise: float = 0.0        # white Gaussian noise of this standard deviation added to |field| (seeded, repeatable)
	seed: int = 0

	def mean_square(self):
		"""The variance of |field| (its power without DC): what Parseval says the spectrum integrates to."""
		return sum(a * a / 2 for _f, a in self._tones()) + self.noise ** 2

	def _tones(self):
		return list(self.tones) if self.tones is not None else [(self.freq_hz, self.amp)]

	def magnitude(self, seconds):
		"""|field| at these times (seconds from the file's stamp). The offset keeps it positive (a magnitude below
		zero would fold over and ring at other frequencies)."""
		tones = self._tones()
		offset = 2.0 * sum(a for _f, a in tones) + 6.0 * self.noise
		mag = offset + sum(a * np.sin(2 * np.pi * f * seconds) for f, a in tones)
		if self.noise:
			mag = mag + np.random.default_rng(self.seed).normal(0.0, self.noise, len(seconds))
		return mag


@dataclass
class BurstFile:
	inst: str                 # 'scm', 'edp' or 'fgm'
	probe: int
	stamp: datetime           # the 14-digit name stamp
	segments: list = field(default_factory=list)
	mode: str = ''            # 'scb'/'schb' for scm, 'dce' for edp, '' for fgm

	def __post_init__(self):
		if not self.mode:
			self.mode = {'scm': 'scb', 'edp': 'dce', 'fgm': ''}[self.inst]

	@property
	def name(self):
		mode = f'{self.mode}_' if self.mode else ''
		return f'mms{self.probe}_{self.inst}_brst_l2_{mode}{self.stamp:%Y%m%d%H%M%S}_{VERSION[self.inst]}.cdf'

	def path(self, data_dir):
		parts = [data_dir, f'mms{self.probe}', self.inst, 'brst', 'l2'] + ([self.mode] if self.mode else [])
		return os.path.join(*parts, f'{self.stamp:%Y}', f'{self.stamp:%m}', f'{self.stamp:%d}', self.name)


def tt2000(dt):
	return int(cdfepoch.compute_tt2000([dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second,
	                                    dt.microsecond // 1000, dt.microsecond % 1000, 0]))


def _samples(f):
	"""(tt2000 int64, values (N, 3|4) float32, quality int) of the whole file, segments in time order: quality 3
	for a good sample, 0 for a bad one, or the segment's own EDP quality."""
	step = STEP_NS[f.mode or 'fgm']
	t0 = tt2000(f.stamp)
	ts, vs, gs = [], [], []
	for seg in sorted(f.segments, key=lambda s: s.offset_s):
		n = seg.samples if seg.samples is not None else int(round(seg.duration_s * 1e9 / step))
		k = np.arange(n, dtype=np.int64)
		t = t0 + int(round(seg.offset_s * 1e9)) + k * step
		# |field| = amp * (2 + sin): a clean tone at freq_hz on a DC offset (a bare sine's magnitude would ring at
		# twice the frequency). Split over x and y so both axes carry it.
		mag = seg.magnitude((t - t0) / 1e9)
		v = np.stack([0.6 * mag, 0.8 * mag, np.zeros(n)], axis=1)
		if f.inst == 'fgm':
			mag = np.full(n, 50.0 + seg.amp)
			v = np.stack([mag * 0.6, mag * 0.8, np.zeros(n), mag], axis=1)
		elif not seg.good or (seg.quality is not None and seg.quality < 2):
			v = np.zeros_like(v)          # SCM flags its zeroed convolution edges ZZZ
		ts.append(t)
		vs.append(v.astype(np.float32))
		q = seg.quality if seg.quality is not None else (3 if seg.good else 0)
		gs.append(np.full(n, q))
	return np.concatenate(ts), np.concatenate(vs), np.concatenate(gs)


def write(f, data_dir, checksum=True):
	"""Write the file into data_dir in the download layout; its path."""
	p = f.path(data_dir)
	os.makedirs(os.path.dirname(p), exist_ok=True)
	if os.path.exists(p):
		os.remove(p)
	t, v, good = _samples(f)
	n = len(t)
	cdf = CDF(p, cdf_spec={'Checksum': checksum, 'Majority': 'row_major'})
	cdf.write_globalattrs({'Project': {0: 'MMS'}, 'Source_name': {0: f'MMS{f.probe}'},
	                       'Logical_file_id': {0: f.name[:-4]}})

	def var(name, dtype, data, elems=1, dims=()):
		cdf.write_var({'Variable': name, 'Var_Type': 'zVariable', 'Data_Type': dtype, 'Num_Elements': elems,
		               'Rec_Vary': True, 'Dim_Sizes': list(dims)}, var_attrs={}, var_data=data)

	p_ = f'mms{f.probe}'
	if f.inst == 'scm':
		var('Epoch', CDF.CDF_TIME_TT2000, t)
		var(f'{p_}_scm_acb_gse_{f.mode}_brst_l2', CDF.CDF_REAL4, v, dims=[3])
		var(f'{p_}_scm_qf_scm123_{f.mode}_brst_l2', CDF.CDF_CHAR, np.where(good >= 3, 'GGG', 'ZZZ').tolist(), elems=3)
	elif f.inst == 'edp':
		var(f'{p_}_edp_epoch_brst_l2', CDF.CDF_TIME_TT2000, t)
		var(f'{p_}_edp_dce_gse_brst_l2', CDF.CDF_REAL4, v, dims=[3])
		var(f'{p_}_edp_quality_brst_l2', CDF.CDF_UINT1, good.astype(np.uint8))
		var(f'{p_}_edp_bitmask_brst_l2', CDF.CDF_UINT1, np.zeros(n, dtype=np.uint8))
	else:
		var('Epoch', CDF.CDF_TIME_TT2000, t)
		var(f'{p_}_fgm_b_gse_brst_l2', CDF.CDF_REAL4, v, dims=[4])
	cdf.close()
	return p


def write_all(files, data_dir):
	return [write(f, data_dir) for f in files]


# ---------------------------------------------------------------------------- the standard day

DAY = datetime(2019, 8, 16)


def standard_day(probes=(1, 2), day=DAY):
	"""The suite's reference data: for each probe, one SCM, one EDP and one FGM file at 12:00:00.

	SCM: 0.0-0.5 s ZZZ edge, 0.5-4.5 s good (500 Hz), a 3 s gap, 7.5-10.5 s good (1200 Hz) -> two B events.
	EDP: 0-4 s good (800 Hz), 4-4.5 s quality 0, 4.5-8 s good (800 Hz) -> one E event (the 0.5 s hole < 1.5 s).
	FGM: 0-12 s at 128 Hz -> full FGM coverage of every event.
	Probe 2 starts 1 s later, so grouping the probes joins their events (starts within 2 s)."""
	out = []
	for p in probes:
		t = day.replace(hour=12) + timedelta(seconds=p - 1)
		out.append(BurstFile('scm', p, t, [Segment(0.0, 0.5, False), Segment(0.5, 4.0, True, 500.0),
		                                      Segment(7.5, 3.0, True, 1200.0)]))
		out.append(BurstFile('edp', p, t, [Segment(0.0, 4.0, True, 800.0, 2.0), Segment(4.0, 0.5, False),
		                                      Segment(4.5, 3.5, True, 800.0, 2.0)]))
		out.append(BurstFile('fgm', p, t - timedelta(seconds=1), [Segment(0.0, 13.0, True, amp=0.0)]))
	return out
