"""The installed app against the 11-23 baseline: the event window's Run (the same steps as
bin_in_worker_check_venv.run_day) on the five seam days, run by an INSTALLED FFTCalculator's own Python and app code,
with a FRESH data_root (no sidecars, manifests or validation registry from Graham's data folder) and Graham's CDF
folder and archive (as the repo's settings file names them). Every file must be byte-identical to
<data folder>/bin_in_worker_check_2026-11-23/baseline.

  <install>\\python\\python.exe installer\\checks\\parity_check.py <install> <out dir> 2017-03-15 ...

Run it under pythonw.exe through runpy_wrapper.pyw to be launched the way the Start-menu entry launches
the app. Writes <out dir>/settings.json (the run's own settings file), <out dir>/run/<day>/..., <out dir>/report.json.
Also: the archive's row count before and after (must not change), and no FFT scratch left.
"""
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta

FIELDS, PROBES = ('B', 'E'), (1, 2, 3, 4)
# Graham's CDF folder, read from the repo's own settings file (fftcalculator_config.json beside app_config.py; make.py
# reads the same one). Not imported: this process must load the INSTALLED app's app_config, not the repo's.
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       'fftcalculator_config.json'), encoding='utf-8') as _fh:
	CDF_DIR = json.load(_fh)['cdf_dir'].replace('\\', '/').rstrip('/')
BASELINE = CDF_DIR.rsplit('/', 1)[0] + '/bin_in_worker_check_2026-11-23/baseline'
INSTALL = OUT = APP = None
DAYS = []


def setup():
	"""Everything with a side effect happens here, under __main__ only: run under pythonw through runpy (as the
	installed launcher runs event_ui.py), the FFT workers re-import this file as __mp_main__ and must do nothing."""
	global INSTALL, OUT, APP, DAYS
	INSTALL, OUT = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
	DAYS = sys.argv[3:] or ['2017-03-15', '2017-03-18', '2017-03-22', '2017-03-26', '2017-03-28']
	APP = os.path.join(INSTALL, 'program', 'app')
	assert os.path.normcase(sys.executable).startswith(os.path.normcase(INSTALL)), (sys.executable, INSTALL)
	os.makedirs(OUT, exist_ok=True)
	# The environment the installed launcher gives the app (settings file, temporary files and library caches in the
	# main folder, PYTHON* and foreign Qt variables gone), from the installed launcher itself; then this run's own
	# settings file over it, with a fresh data_root.
	import runpy
	program = os.path.join(INSTALL, 'program')
	runpy.run_path(os.path.join(program, 'FFTCalculator.pyw'), run_name='launcher')['prepare_environment'](program)
	settings = os.path.join(OUT, 'settings.json')
	with open(settings, 'w') as fh:
		json.dump({'data_root': OUT.replace('\\', '/') + '/fresh_data_root', 'cdf_dir': CDF_DIR,
		           'archive': {'enabled': True, 'delete_cdfs': True, 'verify_each_request': False,
		                       'verify_on_launch': False}}, fh, indent=1)
	os.environ['FFTCALCULATOR_CONFIG'] = settings
	os.environ.pop('FFTCALCULATOR_ARCHIVE', None)
	os.environ.setdefault('MPLBACKEND', 'Agg')


def archive_rows():
	db = f'file:{CDF_DIR}/mms_preprocessed.sqlite?mode=ro'
	with sqlite3.connect(db, uri=True) as conn:
		return conn.execute('SELECT COUNT(*) FROM preproc_v2').fetchone()[0]


def run_day(tag):
	import event_export as ee
	import event_images as ei
	import ffttest
	day = datetime.strptime(tag, '%Y-%m-%d')
	out = os.path.join(OUT, 'run', tag)
	os.makedirs(out, exist_ok=True)
	rng = ee.RequestRange(day, day + timedelta(days=1))
	lines = []

	def log(*a, **_k):
		lines.append(' '.join(map(str, a)))

	cov = ee.check_coverage(rng, FIELDS, PROBES)
	with_p = tuple(p for p in PROBES if any(cov.get((p, f), 0) for f in FIELDS))
	events = ee.find_events(rng, FIELDS, with_p, log=log)
	settings = ee.ExportSettings(root=out, rng=rng, fields=FIELDS, lpf_hz=ee.DEFAULT_LPF_HZ, fce=True, layout='tall',
	                             scales=None, csv=True, graph=True, span=ee.events_span(events))
	plans = ei.plan_images(events)
	ee.prepare_export(settings, events, log=log, extra_windows=ei.fft_windows(plans, with_p))
	for ev in events:
		ee.export_event(settings, ev, log=log)
	ei.write_event_images(settings, plans, with_p, log=log)
	scratch = ffttest.fft_scratch_dir(ee.PICKLE_ROOT)
	freed = ffttest.drop_fft_scratch(ee.PICKLE_ROOT)
	return {'events': len(events), 'plans': len(plans), 'scratch_dropped_bytes': freed,
	        'scratch_left': os.path.isdir(scratch)}


def listing(root):
	out = {}
	for d, _s, names in os.walk(root):
		for n in names:
			p = os.path.join(d, n)
			out[os.path.relpath(p, root).replace('\\', '/')] = p
	return out


def main():
	setup()
	import app_config
	import data_paths
	import event_export as ee
	report = {'python': sys.version.split()[0], 'executable': sys.executable, 'stdout_is_none': sys.__stdout__ is None,
	          'event_export_from': os.path.abspath(ee.__file__), 'data_root': data_paths.DATA_ROOT,
	          'pickle_root': ee.PICKLE_ROOT, 'cdf_dir': ee.DATA_DIR, 'settings': app_config.path(), 'days': {}}
	assert os.path.normcase(report['event_export_from']).startswith(os.path.normcase(APP)), report
	report['archive_rows_before'] = archive_rows()
	import multiprocessing
	import tempfile
	with multiprocessing.get_context('spawn').Pool(1) as pool:         # as the FFT workers are started
		report['temp'] = {'main': tempfile.gettempdir(), 'worker': pool.apply(tempfile.gettempdir)}
	t0 = time.monotonic()
	for tag in DAYS:
		t = time.monotonic()
		report['days'][tag] = r = run_day(tag)
		r['took_s'] = round(time.monotonic() - t, 1)
		print(f'{tag}: {r}', flush=True)
	report['run_s'] = round(time.monotonic() - t0, 1)
	import importlib.util
	report['temp']['spacepy_shipped'] = importlib.util.find_spec('spacepy') is not None     # not since 2026-12-16
	if report['temp']['spacepy_shipped']:
		import spacepy
		report['temp']['spacepy_dir'] = spacepy.DOT_FLN
	report['archive_rows_after'] = archive_rows()
	a, b = listing(BASELINE), listing(os.path.join(OUT, 'run'))
	a = {k: v for k, v in a.items() if k.split('/')[0] in DAYS}
	differ = []
	for rel in sorted(set(a) & set(b)):
		with open(a[rel], 'rb') as fa, open(b[rel], 'rb') as fb:
			if fa.read() != fb.read():
				differ.append(rel)
	report['compare'] = {'baseline_files': len(a), 'run_files': len(b), 'only_baseline': sorted(set(a) - set(b)),
	                     'only_run': sorted(set(b) - set(a)), 'differ': differ}
	report['all_equal'] = bool(a) and not differ and set(a) == set(b)
	report['scratch_left_anywhere'] = any(d['scratch_left'] for d in report['days'].values())
	with open(os.path.join(OUT, 'report.json'), 'w') as fh:
		json.dump(report, fh, indent=1)
	print(json.dumps({k: v for k, v in report.items() if k != 'days'}, indent=1))
	return 0 if report['all_equal'] and report['archive_rows_before'] == report['archive_rows_after'] else 1


if __name__ == '__main__':
	try:
		sys.exit(main())
	except SystemExit:
		raise
	except BaseException:
		import traceback
		with open(os.path.join(os.path.abspath(sys.argv[2]), 'error.txt'), 'w') as fh:
			fh.write(traceback.format_exc())
		raise
