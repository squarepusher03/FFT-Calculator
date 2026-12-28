"""Helpers for the export tests: run a request the way the window's Run does (event_export.run_export, inside one
FFT scratch scope) and read what it wrote."""
import glob
import os
import re

import numpy as np
import pandas as pd

import event_export as ee
import event_images
import ffttest

QUIET = dict(log=lambda *a: None)


def run(settings, events, probes=None, images=True, cancelled=None):
	"""{event: outcome}, [(plan, path)] -- what the window's Run computes and writes. An event deleted because the
	cancel came while it was being written has the outcome DISCARDED; one the Run never reached is left out."""
	plans = event_images.plan_images(events) if (images and settings.graph) else []
	probes = probes or tuple(sorted({e.probe for e in events}))
	with ffttest.fft_scratch_scope(ee.PICKLE_ROOT):
		result = ee.run_export(settings, events, plans=plans, probes=probes, cancelled=cancelled, **QUIET)
	outcomes = dict(result.outcomes)
	outcomes.update((item, ee.DISCARDED) for item in result.discarded if isinstance(item, ee.Event))
	return outcomes, result.images


def files_under(folder):
	"""Every file below folder, as relative paths with / between the parts (on Windows too)."""
	return sorted(os.path.relpath(os.path.join(d, n), folder).replace(os.sep, '/')
	              for d, _s, ns in os.walk(folder) for n in ns)


def read_tall(path):
	"""(labels, values (rows, channels)) of a tall ffts.csv, without its max_power/min_power rows."""
	df = pd.read_csv(path)
	body = df[~df['time_utc'].isin(['max_power', 'min_power'])]
	return list(body['time_utc']), body.drop(columns=['time_utc']).astype(float).to_numpy()


def edges(top_dir, field):
	with open(os.path.join(top_dir, f'{field}_bins_README.md'), encoding='utf-8') as fh:
		m = re.search(r'Bin edges \(Hz\): \[([\d, ]+)\]', fh.read())
	return [int(x) for x in m.group(1).split(',')]


def channel_of(freq_hz, edge_list):
	"""The CSV column (bin index) whose (lower, upper] range holds freq_hz."""
	return int(np.searchsorted(edge_list, freq_hz))


def integrated_power(values, edge_list, skip=2):
	"""Sum over channels of mean PSD x channel width (Hz): the row's power, DC and the lowest channels left out."""
	widths = np.diff([0] + list(edge_list))
	return (values[:, skip:] * widths[skip:]).sum(axis=1)


def event_csvs(top_dir):
	return sorted(glob.glob(os.path.join(top_dir, 'MMS*', '*', '*', ee.CSV_NAME)))
