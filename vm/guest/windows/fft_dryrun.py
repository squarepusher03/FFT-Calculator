"""The FFT part of a VM dry run: an INSTALLED FFTCalculator, its own Python and app code, does what the event window
does for one day (Find events with the download offer accepted, then Run), with the install's own settings file, so
the CDFs come fresh from CDAWeb into the install's own data folder. Nothing from the host is in the VM to compare
with: vm/dryrun.py copies the output out and compares it there, byte for byte, with the 11-23 baseline.

  <install>\\program\\python\\python.exe -I -X utf8 fft_dryrun.py <install> <out dir> [--probes=1,2] [day ...]

<install> is the THEMIS-FFT-CALCULATOR folder. Writes <out dir>/run/<day>/... (the export), <out dir>/log.txt and
<out dir>/report.json (with every output file's size and sha256); exit 0 if the run finished with events, the app's
own code and no FFT scratch left. The steps are the event window's
(_find_clicked → _after_coverage → download → _discover, then Run) as installer/checks/parity_check.py runs them, plus
the download that parity_check, which reads Graham's archive, does not need.
"""
import hashlib
import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta

FIELDS, PROBES = ('B', 'E'), (1, 2, 3, 4)
LOG = []


def log(*a, **_k):
	line = ' '.join(map(str, a))
	LOG.append(f'{datetime.now():%H:%M:%S} {line}')
	print(line, flush=True)


def setup(install):
	"""The launcher's own environment (settings file, tmp\\ and cache\\ in the main folder, PYTHON* and foreign Qt
	variables gone), from the installed launcher itself. Under __main__ only: the FFT workers re-import this file."""
	import runpy
	program = os.path.join(install, 'program')
	assert os.path.normcase(sys.executable).startswith(os.path.normcase(install)), (sys.executable, install)
	runpy.run_path(os.path.join(program, 'FFTCalculator.pyw'), run_name='launcher')['prepare_environment'](program)
	os.environ.setdefault('MPLBACKEND', 'Agg')


def tree(root):
	out = {}
	for d, _s, names in os.walk(root):
		for n in names:
			p = os.path.join(d, n)
			out[os.path.relpath(p, root).replace('\\', '/')] = p
	return out


def size_of(root):
	return sum(os.path.getsize(p) for p in tree(root).values()) if os.path.isdir(root) else 0


def run_day(out, tag, report):
	import event_export as ee
	import event_images as ei
	import ffttest
	from download_progress import download_with_progress
	day = datetime.strptime(tag, '%Y-%m-%d')
	rng = ee.RequestRange(day, day + timedelta(days=1))
	r = report['days'][tag] = {}
	t = time.monotonic()
	cov = ee.check_coverage(rng, FIELDS + ('F',), PROBES)
	r['coverage_before'] = {f'MMS{p} {f}': n for (p, f), n in sorted(cov.items())}
	missing = sorted({k for k, n in cov.items() if n == 0} | set(getattr(cov, 'refetch', ())))
	log(f'{tag}: no local data for {len(missing)} of {len(cov)} probe/field pairs; downloading them')
	cdf_before = size_of(ee.DATA_DIR)
	last = [None]

	def report_progress(done, total, text=''):
		if (done, total) != last[0]:
			last[0] = (done, total)
			log(f'  download {done}/{total} {text}')
	download_with_progress(rng, missing, report=report_progress)
	r['download_s'] = round(time.monotonic() - t, 1)
	r['downloaded_bytes'] = size_of(ee.DATA_DIR) - cdf_before
	cov = ee.check_coverage(rng, FIELDS + ('F',), PROBES)
	r['coverage_after'] = {f'MMS{p} {f}': n for (p, f), n in sorted(cov.items())}
	log(f'{tag}: download took {r["download_s"]} s, {r["downloaded_bytes"] / 1e6:.1f} MB; coverage {r["coverage_after"]}')
	with_p = tuple(p for p in PROBES if any(cov.get((p, f), 0) for f in FIELDS))
	t = time.monotonic()
	events = ee.find_events(rng, FIELDS, with_p, log=log)
	r['events'] = len(events)
	r['events_by_probe_field'] = {}
	for ev in events:
		k = f'MMS{ev.probe} {ev.field}'
		r['events_by_probe_field'][k] = r['events_by_probe_field'].get(k, 0) + 1
	log(f'{tag}: {len(events)} events {r["events_by_probe_field"]} ({time.monotonic() - t:.1f} s)')
	day_out = os.path.join(out, 'run', tag)
	os.makedirs(day_out, exist_ok=True)
	settings = ee.ExportSettings(root=day_out, rng=rng, fields=FIELDS, lpf_hz=ee.DEFAULT_LPF_HZ, fce=True,
	                             layout='tall', scales=None, csv=True, graph=True, span=ee.events_span(events))
	plans = ei.plan_images(events)
	t = time.monotonic()
	ee.prepare_export(settings, events, log=log, extra_windows=ei.fft_windows(plans, with_p))
	r['fft_s'] = round(time.monotonic() - t, 1)
	t = time.monotonic()
	for ev in events:
		ee.export_event(settings, ev, log=log)
	ei.write_event_images(settings, plans, with_p, log=log)
	r['write_s'] = round(time.monotonic() - t, 1)
	scratch = ffttest.fft_scratch_dir(ee.PICKLE_ROOT)
	r['scratch_dropped_bytes'] = ffttest.drop_fft_scratch(ee.PICKLE_ROOT)
	r['scratch_left'] = os.path.isdir(scratch)
	log(f'{tag}: FFTs {r["fft_s"]} s, files written {r["write_s"]} s, scratch left: {r["scratch_left"]}')


def main(argv):
	global PROBES
	install, out = (os.path.abspath(a) for a in argv[1:3])
	rest = argv[3:]
	for a in [a for a in rest if a.startswith('--probes=')]:
		PROBES = tuple(int(x) for x in a.split('=', 1)[1].split(','))
		rest.remove(a)
	days = rest or ['2017-03-15']
	os.makedirs(out, exist_ok=True)
	setup(install)
	import app_config
	import data_paths
	import event_export as ee
	report = {'python': sys.version.split()[0], 'executable': sys.executable, 'install': install,
	          'event_export_from': os.path.abspath(ee.__file__), 'settings': app_config.path(),
	          'data_root': data_paths.DATA_ROOT, 'cdf_dir': ee.DATA_DIR, 'pickle_root': ee.PICKLE_ROOT,
	          'download_source': app_config.load().get('download', {}), 'temp': os.environ.get('TEMP'),
	          'probes': list(PROBES), 'days': {}}
	report['app_code_from_install'] = os.path.normcase(report['event_export_from']).startswith(
		os.path.normcase(os.path.join(install, 'program', 'app')))
	log(f'installed Python {report["python"]} at {sys.executable}; app code from {os.path.dirname(ee.__file__)}')
	log(f'settings {report["settings"]}; CDFs go to {report["cdf_dir"]}')
	t0 = time.monotonic()
	for tag in days:
		run_day(out, tag, report)
	report['run_s'] = round(time.monotonic() - t0, 1)
	files = {}
	for rel, path in sorted(tree(os.path.join(out, 'run')).items()):
		with open(path, 'rb') as fh:
			files[rel] = {'bytes': os.path.getsize(path), 'sha256': hashlib.sha256(fh.read()).hexdigest()}
	report['files'] = files
	report['scratch_left_anywhere'] = any(d['scratch_left'] for d in report['days'].values())
	log(f'{len(files)} output files written')
	return report


if __name__ == '__main__':
	out_dir = os.path.abspath(sys.argv[2])
	os.makedirs(out_dir, exist_ok=True)
	rep, rc = {}, 1
	try:
		rep = main(sys.argv)
		rc = 0 if (rep['files'] and rep['app_code_from_install'] and not rep['scratch_left_anywhere']
		           and all(d.get('events') for d in rep['days'].values())) else 1
	except BaseException:
		rep['error'] = traceback.format_exc()
		log(rep['error'])
	finally:
		rep['exit'] = rc
		with open(os.path.join(out_dir, 'report.json'), 'w', encoding='utf-8') as fh:
			json.dump(rep, fh, indent=1, ensure_ascii=False)
		with open(os.path.join(out_dir, 'log.txt'), 'w', encoding='utf-8') as fh:
			fh.write('\n'.join(LOG) + '\n')
	sys.exit(rc)
