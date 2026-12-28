"""The event window in a process of its own, started the way the app starts (drive_window.py): launch, a whole
Run, quitting while a Run is busy (it waits, then closes itself) and force quit (no worker left behind)."""
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import timedelta

import apptest

apptest.importorskip('PyQt5')

import conftest
import event_export as ee
import exporting as X
import mmsdata
import procs
from mmsdata import BurstFile, Segment

apptestmark = [apptest.mark.window, apptest.mark.slow]
DRIVER = os.path.join(conftest.HERE, 'drive_window.py')


def _drive(scenario, tmp_path, day=None, folder='', timeout=600, workers=2):
	result = str(tmp_path / 'driver-result.json')
	tag = uuid.uuid4().hex
	env = {**os.environ, 'FFTCALCULATOR_TEST_TAG': tag, 'PLASMA_MAX_WORKERS': str(workers)}
	args = [sys.executable, DRIVER, scenario, result] + ([f'{day:%Y-%m-%d}', folder] if day else [])
	since = procs.now()
	proc = subprocess.Popen(args, cwd=conftest.ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                        text=True, encoding='utf-8', errors='replace')
	try:
		_stdout, stderr = proc.communicate(timeout=timeout)
	except subprocess.TimeoutExpired:
		proc.kill()
		_stdout, stderr = proc.communicate()
		apptest.fail(f'the window driver ({scenario}) was still running after {timeout} s: {stderr[-2000:]}')
	with open(result, encoding='utf-8') as fh:
		out = json.load(fh)
	out['rc'] = proc.returncode
	out['stderr'] = stderr[-3000:]
	out['left'] = procs.left_behind(proc.pid, since, tag=tag)
	return out


def _events(out, what):
	return [e for e in out['events'] if e['what'] == what]


def _heavy_day(day, seconds=120):
	"""Enough work that a Run's FFT step lasts several seconds: four probes, B and E, two long files each."""
	files = []
	for p in (1, 2, 3, 4):
		t = day.replace(hour=12)
		for k in range(2):
			files.append(BurstFile('scm', p, t + timedelta(seconds=k * (seconds + 10)), [Segment(0, seconds)]))
			files.append(BurstFile('edp', p, t + timedelta(seconds=k * (seconds + 10)), [Segment(0, seconds)]))
		files.append(BurstFile('fgm', p, t, [Segment(0, 2 * seconds + 20)]))
	mmsdata.write_all(files, conftest.CDF_DIR)


def test_launch(tmp_path, settings):
	out = _drive('launch', tmp_path)
	assert out['rc'] == 0, out['stderr']
	(shown,) = _events(out, 'shown')
	assert shown['tabs'] == ['Events', 'Settings'] and shown['log_wired']
	assert out['left'] == []


def test_a_whole_run(tmp_path, settings, standard):
	day, rng = standard
	out_dir = str(tmp_path / 'save')
	os.makedirs(out_dir)
	settings.update('event_ui', {'fields': {'B': True, 'E': True}, 'probes': {'1': True, '2': True, '3': False, '4': False}})
	out = _drive('run', tmp_path, day, out_dir)
	assert out['rc'] == 0, out['stderr']
	assert _events(out, 'found')[0]['rows'] == 6
	top = os.path.join(out_dir, os.listdir(out_dir)[0])
	assert len(X.event_csvs(top)) == 6
	assert out['left'] == [], 'no FFT worker outlives the window'


def test_quit_while_busy_waits_then_closes(tmp_path, settings, day):
	out_dir = str(tmp_path / 'save')
	os.makedirs(out_dir)
	_heavy_day(day)
	settings.update('event_ui', {'fields': {'B': True, 'E': True}, 'probes': {str(p): True for p in (1, 2, 3, 4)}})
	out = _drive('quit_busy', tmp_path, day, out_dir)
	assert out['rc'] == 0, out['stderr']
	(fft,) = _events(out, 'fft_step')
	assert fft['children'] > 0, 'the quit came while FFT workers were running'
	(quit_,) = _events(out, 'quit_asked')
	assert quit_['busy'] and quit_['visible'], 'the window stays open while the step stops'
	assert 'Still working' in [t for t, _x in out['dialogs']]
	(closed,) = _events(out, 'closed')
	assert closed['t'] - quit_['t'] < 60
	assert out['left'] == []
	parts = [f for f in X.files_under(out_dir) if f.endswith(ee.PARTIAL)]
	assert parts == []
	scratch = os.path.join(ee.PICKLE_ROOT, 'fft_scratch')
	assert not os.path.isdir(scratch) or not any(files for _d, _s, files in os.walk(scratch))


def test_force_quit_ends_the_workers(tmp_path, settings, day):
	out_dir = str(tmp_path / 'save')
	os.makedirs(out_dir)
	_heavy_day(day)
	settings.update('event_ui', {'fields': {'B': True, 'E': True}, 'probes': {str(p): True for p in (1, 2, 3, 4)}})
	out = _drive('force_quit', tmp_path, day, out_dir)
	assert out['rc'] == 1, out['stderr']
	(asked,) = _events(out, 'force_quit_asked')
	assert asked['children'] > 0, 'workers were running when force quit came'
	assert 'Still stopping' in [t for t, _x in out['dialogs']]
	assert not _events(out, 'still_here') and not _events(out, 'closed')
	assert out['left'] == [], 'force quit leaves no worker running'
	assert [f for f in X.files_under(out_dir) if f.endswith(ee.PARTIAL)] == []
