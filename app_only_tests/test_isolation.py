"""The suite's own fences hold: the app under test can change nothing of the install it runs from, can read none
of the install's settings, and cannot reach the internet (the VM has it); and it runs on the install's own Python."""
import os
import socket
import sqlite3
import subprocess
import sys

import apptest

import conftest
import guard


def _refusals():
	with open(conftest.GUARD_LOG, encoding='utf-8') as fh:
		return fh.read()


@apptest.fixture
def forgive_refusals():
	"""These tests trip the guard on purpose: their refusals are taken out of the log afterwards."""
	before = _refusals() if os.path.exists(conftest.GUARD_LOG) else ''
	yield
	with open(conftest.GUARD_LOG, 'w', encoding='utf-8') as fh:
		fh.write(before)


def test_the_app_is_the_installed_one():
	import event_window
	assert conftest._under(event_window.__file__, conftest.PROJECT)
	if os.environ.get('APPTEST_REQUIRE_INSTALL'):                # the VM run: Setup's Python, Setup's packages
		assert conftest._under(sys.executable, conftest.INSTALL), sys.executable
		import numpy, PyQt5, cdflib, matplotlib
		for m in (numpy, PyQt5, cdflib, matplotlib):
			assert conftest._under(m.__file__, conftest.INSTALL), m.__file__
		assert not any('site-packages' in p and not conftest._under(p, conftest.INSTALL) for p in sys.path), sys.path


def test_settings_file_is_the_sessions():
	import app_config
	assert os.path.normcase(app_config.path()) == os.path.normcase(conftest.CONFIG)
	assert os.path.normcase(app_config.cdf_dir()) == os.path.normcase(conftest.CDF_DIR)


def test_app_paths_are_in_the_session():
	import data_paths
	for p in (data_paths.DATA_ROOT, data_paths.DATA_DIR, data_paths.PICKLE_ROOT, data_paths.CORRUPTED_LOG):
		assert conftest._under(p, conftest.ROOT), p


def test_writing_in_the_install_is_refused(forgive_refusals):
	target = os.path.join(conftest.INSTALL, 'should_never_exist.txt')
	with apptest.raises(PermissionError):
		open(target, 'w')
	with apptest.raises(PermissionError):
		os.mkdir(os.path.join(conftest.INSTALL, 'should_never_exist'))
	with apptest.raises(PermissionError):
		sqlite3.connect(os.path.join(conftest.INSTALL, 'never.sqlite'))
	with apptest.raises(PermissionError):
		os.remove(os.path.join(conftest.PROJECT, 'event_window.py'))
	assert not os.path.exists(target)
	assert 'write in a fenced folder' in _refusals()


def test_the_installs_settings_file_is_refused(forgive_refusals):
	with apptest.raises(PermissionError):
		open(conftest.REAL_CONFIGS[0])


def test_outside_network_is_refused(forgive_refusals):
	s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
	try:
		with apptest.raises(PermissionError):
			s.connect(('93.184.216.34', 443))
	finally:
		s.close()


def test_loopback_is_allowed(fake):
	import urllib.error
	import urllib.request
	with apptest.raises(urllib.error.HTTPError) as err:
		urllib.request.urlopen(fake.url + '/nothing-here')      # noqa: S310 -- the local fake
	assert err.value.code == 404


def test_a_child_process_is_fenced_too(forgive_refusals):
	code = ("import os, socket\n"
	        "try:\n open(os.path.join(%r, 'x.txt'), 'w')\nexcept PermissionError:\n print('write refused')\n"
	        "try:\n socket.create_connection(('93.184.216.34', 443), timeout=5)\nexcept PermissionError:\n print('net refused')\n"
	        % conftest.INSTALL)
	out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=os.environ, timeout=60)
	assert out.stdout.split() == ['write', 'refused', 'net', 'refused'], out.stderr


def test_an_fft_worker_is_fenced_too(forgive_refusals):
	"""A worker of a process pool (as the FFT step starts them) carries the guard as well."""
	from concurrent.futures import ProcessPoolExecutor
	with ProcessPoolExecutor(max_workers=1) as pool:
		assert pool.submit(guard.probe_write, conftest.INSTALL).result(timeout=120) == 'refused'


def test_a_child_sees_the_paths_the_app_would():
	"""Started through childboot, a child's sys.path is the interpreter's own, with the suite's folder last."""
	code = 'import sys, json; print(json.dumps(sys.path))'
	out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=os.environ, timeout=60)
	import json
	child = json.loads(out.stdout.strip().splitlines()[-1])
	assert os.path.normcase(child[-1]) == os.path.normcase(conftest.HERE), child
	plain = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=os.environ, timeout=60,
	                       executable=sys.executable)                   # executable= is never rewritten: no guard
	assert json.loads(plain.stdout.strip().splitlines()[-1]) == child[:-1]


def test_child_process_points_cdaweb_at_the_fake():
	code = 'import cdaweb, post_verify_fetch; print(cdaweb.ORIG_DATA); print(post_verify_fetch.LIST_URL)'
	out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=os.environ, timeout=120,
	                     cwd=conftest.ROOT)
	lines = [ln for ln in out.stdout.splitlines() if ln.startswith('http')]
	assert lines == [guard.listing_url()] * 2, out.stdout + out.stderr


def test_temp_files_go_where_the_launcher_puts_them():
	"""The shipped launcher's environment: temp files in the install's own tmp\\ (the drive the user chose), library
	caches in its cache\\, Qt told where its plugins are."""
	import tempfile
	if conftest.APP_WRITABLE:
		assert os.path.normcase(tempfile.gettempdir()) == os.path.normcase(os.path.join(conftest.INSTALL, 'tmp'))
		assert conftest._under(os.environ['MPLCONFIGDIR'], os.path.join(conftest.INSTALL, 'cache'))
		assert os.path.isfile(os.path.join(os.environ['QT_QPA_PLATFORM_PLUGIN_PATH'], 'qoffscreen.dll'))
	else:
		assert conftest._under(tempfile.gettempdir(), conftest.ROOT)
