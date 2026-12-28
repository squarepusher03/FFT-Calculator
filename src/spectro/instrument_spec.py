"""
Per-instrument constants for the two burst fields, B (SCM) and E (EDP):
burst modes, sample rates, CDF variable names and plot units.

Each InstrumentSpec also carries a NoiseFloor. Every spec holds a
ConstantNoiseFloor placeholder for now; other implementations (fitted
curves, model evaluations) can replace it without changing any caller of
`spec.noise_floor.psd_at(freqs)`.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Protocol

import numpy as np


class BurstRate(IntEnum):
	"""MMS burst sample rates, in Hz. Both SCM burst (scb) and EDP burst (dce)
	run at 8192 S/s. Two independent sources agree:
	  * the SCM CDFs say so themselves -- the FREQUENCY_FILTER global attribute
	    reads "Fsamp>8192Hz ... Fmax>4096.0000Hz (=Fsamp/2=Fnyquist)";
	  * NASA's dataset metadata gives the cadence as PT0.0001220703125S (= 1/8192)
	    for EDP burst DCE, PT0.0078125S (= 1/128) for FGM burst, and titles the
	    SCM products "8192 Sample/s" (burst) and "16384 Sample/s" (high burst).
	The rates are nominal. Real timestamps step 122072 ns = 8191.887 Hz for both
	scm/scb and edp/dce: the spacecraft clock runs ~14 ppm slow. That is 0.06 Hz
	at the top of the band, far inside the Df = 2 Hz grid, so every bin snaps to
	the same place either way. The nominal rate also puts the snapped Nyquist row
	exactly at 4096 Hz.
	"""
	SCB  = 8_192     # SCM burst; EDP burst (dce) runs at this rate too
	SCHB = 16_384    # SCM high burst; timestamps step 61036 ns = 16383.8 Hz

	@property
	def mode(self):
		"""The mode's name in MMS folders, file names, CDF variable names and the SDC
		datatype: 'scb' or 'schb' (e.g. mms1_scm_acb_gse_schb_brst_l2,
		mms1_scm_qf_scm123_schb_brst_l2)."""
		return self.name.lower()


# The burst modes each field can run in. EDP has no high-burst mode, so E's one
# option is SCB, and it is not a setting.
FIELD_BURST_OPTIONS = {'B': (BurstRate.SCB, BurstRate.SCHB), 'E': (BurstRate.SCB,)}

# B's selection -- SCB or SCHB. B's rate and its 'scb'/'schb' names (folders, file
# names, CDF variables, the SDC datatype) all follow it; nothing else names either.
B_BURST = BurstRate.SCB
# E's: its only option, permanently selected.
E_BURST = FIELD_BURST_OPTIONS['E'][0]


def field_burst(key, burst=None):
	"""(inst, mode, fs) for a field key ('B', 'Bz', 'E', 'Ex', ...) at that field's
	selected burst mode, or at `burst` when given. fs is a plain int. Raises for a
	mode the field does not have -- E has no SCHB."""
	field = key[0]
	if field not in FIELD_BURST_OPTIONS:
		raise ValueError(f'no burst modes for field {key!r}; B and E have them')
	if burst is None:
		burst = B_BURST if field == 'B' else E_BURST
	if burst not in FIELD_BURST_OPTIONS[field]:
		raise ValueError(f'{field} has no {burst.name} mode; its only options: '
		                 f'{", ".join(option.name for option in FIELD_BURST_OPTIONS[field])}')
	if field == 'B':
		return 'scm', burst.mode, int(burst.value)
	return 'edp', 'dce', int(burst.value)


field_burst('B')                         # fail at import on a B_BURST that is not an option

# Each field's sample rate in Hz, a plain int rather than the enum, so cache paths
# and pickles built from it hold a plain number. E's never follows B's selection.
# SAMPLE_RATE is B's rate (the SCM rate); E code reads E_SAMPLE_RATE.
B_SAMPLE_RATE = field_burst('B')[2]
E_SAMPLE_RATE = field_burst('E')[2]
SAMPLE_RATE = B_SAMPLE_RATE


# ---------------------------------------------------------------------------
# Noise floor
# ---------------------------------------------------------------------------

class NoiseFloor(Protocol):
	"""Returns the instrument's noise-floor PSD at the requested frequencies.

	Implementations may be flat constants, fitted curves, or model
	evaluations. Consumers (plotter, diagnostics) only depend on this
	single method; how the floor is computed can change freely.
	"""
	def psd_at(self, freqs: np.ndarray) -> np.ndarray: ...


@dataclass(frozen=True)
class ConstantNoiseFloor:
	"""Placeholder NoiseFloor: same PSD value at every frequency.

	Use NaN to mark "real floor not yet known": the plotter can branch on
	np.isnan(...) to skip the overlay rather than draw a meaningless line.
	"""
	value: float

	def psd_at(self, freqs: np.ndarray) -> np.ndarray:
		return np.full(freqs.shape, self.value, dtype=np.float64)


# ---------------------------------------------------------------------------
# Instrument descriptor: pure data, no behaviour
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class InstrumentSpec:
	field:          str          # 'B' (magnetic, SCM) or 'E' (electric, EDP)
	inst:           str          # 'scm' / 'edp'
	mode:           str          # 'scb' or 'schb' for B, 'dce' for E
	fs:             int          # sample rate (Hz)
	var_template:   str          # CDF variable name; .format(probe=...)
	epoch_template: str          # CDF epoch column;  .format(probe=...)
	units:          str          # signal units: 'nT' for B, 'mV/m' for E
	psd_units:      str          # PSD units / colorbar label
	noise_floor:    NoiseFloor   # see NoiseFloor Protocol above


# E's fs is the SCB rate because EDP burst (dce) really runs at 8192 Hz: NASA's
# dataset metadata gives it a cadence of PT0.0001220703125S (= 1/8192), and its
# timestamps step 122072 ns like scm/scb's (see BurstRate).
SPECS: dict[str, InstrumentSpec] = {
	'B': InstrumentSpec(
		field='B', inst='scm', mode=B_BURST.mode, fs=B_SAMPLE_RATE,
		var_template='mms{probe}_scm_acb_gse_' + B_BURST.mode + '_brst_l2',
		epoch_template='Epoch',
		units='nT',
		psd_units='nT^2/Hz',
		noise_floor=ConstantNoiseFloor(value=float('nan')),
	),
	'E': InstrumentSpec(
		field='E', inst='edp', mode='dce', fs=E_SAMPLE_RATE,
		var_template='mms{probe}_edp_dce_gse_brst_l2',
		epoch_template='mms{probe}_edp_epoch_brst_l2',
		units='mV/m',
		psd_units='(mV/m)^2/Hz',
		noise_floor=ConstantNoiseFloor(value=float('nan')),
	),
}


def get_spec(key: str) -> InstrumentSpec:
	"""Resolve a key like 'B', 'Bz', 'E', 'Ex' to its InstrumentSpec."""
	return SPECS[key[0]]
