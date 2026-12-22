"""
spectro: pure building blocks of the spectrogram pipeline, kept out of ffttest.py.

	instrument_spec   per-instrument constants: burst modes, sample rates, units
	cache_layout      on-disk path schema for pickles and FFT results
	freq_grid         Df grid math and rfft-bin snapping
	specs             parameter groups (FFT, binning, colour scale) passed as one object
	data_intervals    the CDF data intervals a request draws from
"""
