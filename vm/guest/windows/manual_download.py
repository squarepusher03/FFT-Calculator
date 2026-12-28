"""Download a stretch of MMS data into an INSTALLED FFTCalculator, as its event window's Find events does, so that a
Find events over that stretch later downloads nothing (vm/manual.py prepare: the VM for a presentation).

  <install>\\program\\python\\python.exe -I -X utf8 manual_download.py <install> <first day> <days> <probe> <log> <min free GB>

<install> is the THEMIS-FFT-CALCULATOR folder. The steps are the window's: check_coverage for B, E and FGM (F, which
the f_ce line needs), download_with_progress for every probe/field pair with no local data, then check_coverage again,
which must find nothing missing. Then find_events over the stretch once, as a rehearsal of what the presentation
will do. Exit 0 when nothing is left to download; 3 when the data drive is short of space; 4 when something is still
missing after the download.
"""
import os
import runpy
import shutil
import sys
import time
import traceback
from datetime import datetime, timedelta

FIELDS = ('B', 'E', 'F')
LOG = []


def log(*parts, **_ignored):
	line = f'{datetime.now():%H:%M:%S} ' + ' '.join(map(str, parts))
	LOG.append(line)
	print(line, flush=True)


def missing_pairs(ee, rng, probes):
	coverage = ee.check_coverage(rng, FIELDS, probes)
	missing = sorted({pair for pair, count in coverage.items() if count == 0} | set(getattr(coverage, 'refetch', ())))
	return coverage, missing


def main(argv):
	install = os.path.abspath(argv[1])
	first_day = datetime.strptime(argv[2], '%Y-%m-%d')
	days, probe, log_path, min_free_gb = int(argv[3]), int(argv[4]), argv[5], float(argv[6])
	program = os.path.join(install, 'program')
	runpy.run_path(os.path.join(program, 'FFTCalculator.pyw'), run_name='launcher')['prepare_environment'](program)
	os.environ.setdefault('MPLBACKEND', 'Agg')
	try:
		import app_config
		import event_export as ee
		from download_progress import download_with_progress
		log(f'Python {sys.version.split()[0]} at {sys.executable}; app code from {os.path.dirname(ee.__file__)}')
		log(f'settings {app_config.path()}; CDFs go to {ee.DATA_DIR}')
		os.makedirs(ee.DATA_DIR, exist_ok=True)
		free_gb = shutil.disk_usage(ee.DATA_DIR).free / 1e9
		log(f'{free_gb:.1f} GB free on the data drive')
		if free_gb < min_free_gb:
			log(f'Not enough room: {min_free_gb:.0f} GB wanted.')
			return 3
		rng = ee.RequestRange(first_day, first_day + timedelta(days=days))
		probes = (probe,)
		coverage, missing = missing_pairs(ee, rng, probes)
		log(f'{first_day:%Y-%m-%d} + {days} days, MMS{probe}: files on disk before {dict(coverage)}; '
		    f'downloading {missing}')
		last = [None]

		def report(done, total, text=''):
			if (done, total) != last[0]:
				last[0] = (done, total)
				log(f'  download {done}/{total} {text}')
		started = time.monotonic()
		if missing:
			download_with_progress(rng, missing, report=report)
		log(f'download took {time.monotonic() - started:.0f} s')
		coverage, missing = missing_pairs(ee, rng, probes)
		log(f'files on disk after {dict(coverage)}; still missing {missing}')
		if missing:
			return 4
		started = time.monotonic()
		events = ee.find_events(rng, ('B', 'E'), probes, log=log)
		log(f'rehearsal: Find events found {len(events)} events in {time.monotonic() - started:.0f} s')
		return 0
	except Exception:
		log(traceback.format_exc())
		return 1
	finally:
		with open(log_path, 'w', encoding='utf-8') as fh:
			fh.write('\n'.join(LOG) + '\n')


if __name__ == '__main__':
	sys.exit(main(sys.argv))
