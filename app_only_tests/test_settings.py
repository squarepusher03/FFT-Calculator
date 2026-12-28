"""The settings file (app_config): defaults, merging, atomic saves, paths named the way this platform names them."""
import json
import os

import apptest

import app_config
import conftest


def test_missing_keys_take_their_defaults(settings):
	cfg = settings.load()
	for key in ('download', 'archive', 'post_verify', 'event_ui'):
		assert key in cfg
	assert cfg['download']['concurrent'] == 4                 # the session's own value
	assert app_config.DEFAULTS['download'] == {'source': 'cdaweb', 'concurrent': 8}


def test_update_merges_one_section_and_keeps_the_rest(settings):
	settings.update('download', {'concurrent': 2})
	with open(conftest.CONFIG, encoding='utf-8') as fh:
		on_disk = json.load(fh)
	assert on_disk['download'] == {'source': 'cdaweb', 'concurrent': 2}
	assert on_disk['cdf_dir'] == conftest.CDF_DIR
	assert settings.download_concurrent() == 2


def test_save_leaves_no_temporary_file(settings):
	settings.update('event_ui', {'lpf_hz': 2000})
	assert not os.path.exists(conftest.CONFIG + '.tmp')
	assert settings.load()['event_ui']['lpf_hz'] == 2000


def test_loaded_copies_are_independent(settings):
	a = settings.load()
	a['download']['concurrent'] = 99
	assert settings.load()['download']['concurrent'] != 99


def test_unreadable_file_gives_defaults(tmp_path, monkeypatch, capsys):
	bad = tmp_path / 'bad.json'
	bad.write_text('{ not json')
	monkeypatch.setenv('FFTCALCULATOR_CONFIG', str(bad))
	cfg = app_config._read(str(bad))
	assert cfg == app_config.DEFAULTS
	assert 'could not be read' in capsys.readouterr().out


def test_non_object_file_gives_defaults(tmp_path):
	p = tmp_path / 'list.json'
	p.write_text('[1, 2]')
	assert app_config._read(str(p)) == app_config.DEFAULTS


@apptest.mark.parametrize('given, nt, expected', [
	('E:/FFTCalculator/pydata', False, '/mnt/e/FFTCalculator/pydata'),
	('D:\\Lab\\x', False, '/mnt/d/Lab/x'),
	('/mnt/e/FFTCalculator/pydata', True, 'E:/FFTCalculator/pydata'),
	('/mnt/d', True, 'D:/'),
	('/home/user/data', False, '/home/user/data'),
	('relative/path', True, 'relative/path'),
])
def test_native_path(given, nt, expected):
	assert app_config.native_path(given, nt=nt) == expected


def test_folders_follow_each_other():
	assert app_config.data_root({'cdf_dir': '/srv/x/pydata'}) == '/srv/x'
	assert app_config.cdf_dir({'data_root': '/srv/y'}) == '/srv/y/pydata'
	assert app_config.cdf_dir({'data_root': '/srv/y', 'cdf_dir': '/elsewhere'}) == '/elsewhere'


def test_neither_folder_set_means_data_beside_the_settings_file(monkeypatch, tmp_path):
	monkeypatch.setenv('FFTCALCULATOR_CONFIG', str(tmp_path / 'cfg.json'))
	same = lambda a, b: os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))
	assert same(app_config.data_root({}), str(tmp_path / 'data'))
	assert same(app_config.cdf_dir({}), str(tmp_path / 'data' / 'pydata'))


def test_download_source_is_checked():
	assert app_config.download_source({'download': {'source': 'SDC'}}) == 'sdc'
	with apptest.raises(ValueError):
		app_config.download_source({'download': {'source': 'ftp'}})
	assert app_config.download_concurrent({'download': {'concurrent': 0}}) == 1


def test_a_missing_drive_is_refused():
	if os.name == 'nt':
		import string
		missing = next(c for c in reversed(string.ascii_uppercase) if not os.path.exists(f'{c}:/'))
		with apptest.raises(OSError, match='is not there'):
			app_config.require_drive(f'{missing}:/FFTCalculator/pydata')
	else:
		with apptest.raises(OSError, match='not mounted'):
			app_config.require_drive('/mnt/q/FFTCalculator/pydata')
	app_config.require_drive(conftest.CDF_DIR)                # the session's own folder is fine
