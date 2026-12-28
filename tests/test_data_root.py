"""data_root: the app's working-files folder comes from the settings file (Graham, 2026-11-25, for the installer:
other PCs have no E: drive). The default keeps every path exactly as it was when data_paths fixed it."""
import json
import os
import subprocess
import sys

import app_config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PRINT = ('import json, data_paths as d; print(json.dumps([d.DATA_ROOT, d.PICKLE_ROOT, d.CORRUPTED_LOG, '
          'd.INTERVAL_MANIFEST, d.BINNING_DIR, d.BATCH_DIR, d.DATA_DIR]))')


def _paths(config_path):
	"""data_paths as a fresh process sees it with this settings file (data_paths reads it once, at import)."""
	env = dict(os.environ, FFTCALCULATOR_CONFIG=str(config_path))
	out = subprocess.run([sys.executable, '-c', _PRINT], cwd=ROOT, env=env, capture_output=True, text=True,
	                     check=True).stdout
	return json.loads(out)


def test_no_drive_is_assumed():
	"""Graham, 2026-11-30: "I refuse to let you hard code drive letters". Nothing set: data/ beside the settings file."""
	assert app_config.DEFAULTS['data_root'] == '' and app_config.DEFAULTS['cdf_dir'] == ''
	beside = os.path.join(os.path.dirname(os.path.abspath(app_config.path())), 'data').replace('\\', '/')
	assert app_config.data_root() == beside
	assert app_config.cdf_dir() == beside + '/pydata'


def test_no_settings_file_puts_every_folder_beside_it(tmp_path):
	got = _paths(tmp_path / 'none.json')
	root = str(tmp_path / 'data').replace('\\', '/')
	assert got == [root, f'{root}/.serialized', f'{root}/corrupted.txt', f'{root}/.manifest', f'{root}/.binning',
	               f'{root}/batches', f'{root}/pydata']


def test_only_cdf_dir_set_puts_data_root_above_it(tmp_path):
	"""Graham's own settings name only cdf_dir: the paths stay exactly what the old fixed default gave."""
	cfg = tmp_path / 'cfg.json'
	cfg.write_text(json.dumps({'cdf_dir': 'E:/FFTCalculator/pydata'}))
	old = app_config.native_path('E:/FFTCalculator')
	assert _paths(cfg) == [old, f'{old}/.serialized', f'{old}/corrupted.txt', f'{old}/.manifest', f'{old}/.binning',
	                       f'{old}/batches', app_config.native_path('E:/FFTCalculator/pydata')]


def test_a_set_data_root_moves_every_working_folder_and_leaves_cdf_dir_alone(tmp_path):
	cfg = tmp_path / 'cfg.json'
	cfg.write_text(json.dumps({'data_root': 'D:/Lab/PlasmaData'}))
	root = app_config.native_path('D:/Lab/PlasmaData')
	got = _paths(cfg)
	assert got[:6] == [root, f'{root}/.serialized', f'{root}/corrupted.txt', f'{root}/.manifest', f'{root}/.binning',
	                   f'{root}/batches']
	assert got[6] == f'{root}/pydata'                                    # cdf_dir not set: data_root's pydata
	cfg.write_text(json.dumps({'data_root': 'D:/Lab/PlasmaData', 'cdf_dir': 'F:/CDFs'}))
	assert _paths(cfg)[6] == app_config.native_path('F:/CDFs')            # set, it is its own setting


def test_data_root_is_named_the_way_this_platform_names_it():
	cfg = dict(app_config.DEFAULTS, data_root='D:/Lab/PlasmaData')
	assert app_config.data_root(cfg) == app_config.native_path('D:/Lab/PlasmaData')
	assert app_config.native_path('D:/Lab/PlasmaData', nt=False) == '/mnt/d/Lab/PlasmaData'
	assert app_config.native_path('D:/Lab/PlasmaData', nt=True) == 'D:/Lab/PlasmaData'
