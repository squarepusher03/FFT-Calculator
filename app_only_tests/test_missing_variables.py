"""A CDF without a variable the app reads, as acquisition meets it in Find events (validate only, no download).

MMS4's EDP burst files from 2023-07-04 on hold the 2-D spin-plane field (mms4_edp_dce_dsl2d_brst_l2: Ex, Ey in DSL)
and no mms4_edp_dce_gse_brst_l2 (checked on CDAWeb's files, 2026-12-27). Such a file is handled as before -- deleted,
counted, offered again -- but the window gets one short line saying it holds no MMS data the app can use, and the
error itself (no ValueError text in the window) goes to the log file, app_log, when the log is on (Graham,
2026-12-27; off by default, 2026-12-28)."""
import os
from datetime import timedelta

import numpy as np
from cdflib.cdfwrite import CDF

import apptest

import app_config
import app_log
import cdf_validation
import conftest
import event_export as ee
import mmsdata
from mmsdata import BurstFile, Segment

WINDOW_MUST_NOT_SHOW = ('ValueError', 'MissingVariables', 'Traceback', 'not found', 'Bad CDF')


def _whole(day):
	return ee.resolve_range(day.date(), None, day.date(), None)


def _write(f, variables):
	"""Write BurstFile f in the download layout with only `variables`: [(name, CDF type, data, dims)]."""
	p = f.path(conftest.CDF_DIR)
	os.makedirs(os.path.dirname(p), exist_ok=True)
	cdf = CDF(p, cdf_spec={'Checksum': True, 'Majority': 'row_major'})
	cdf.write_globalattrs({'Project': {0: 'MMS'}, 'Logical_file_id': {0: f.name[:-4]}})
	for name, dtype, data, dims in variables:
		elems = 3 if dtype == CDF.CDF_CHAR else 1
		cdf.write_var({'Variable': name, 'Var_Type': 'zVariable', 'Data_Type': dtype, 'Num_Elements': elems,
		               'Rec_Vary': True, 'Dim_Sizes': list(dims)}, var_attrs={}, var_data=data)
	cdf.close()
	return p


def _edp_2d(day, probe=4):
	"""An EDP burst file as MMS4's are from 2023-07-04 on: epoch, dce_dsl2d (2 components), quality, bitmask."""
	f = BurstFile('edp', probe, day.replace(hour=12), [Segment(0, 3)])
	t, v, q = mmsdata._samples(f)
	p_ = f'mms{probe}'
	return _write(f, [(f'{p_}_edp_epoch_brst_l2', CDF.CDF_TIME_TT2000, t, ()),
	                  (f'{p_}_edp_dce_dsl2d_brst_l2', CDF.CDF_REAL4, v[:, :2].copy(), (2,)),
	                  (f'{p_}_edp_quality_brst_l2', CDF.CDF_UINT1, q.astype(np.uint8), ()),
	                  (f'{p_}_edp_bitmask_brst_l2', CDF.CDF_UINT2, np.zeros(len(t), dtype=np.uint16), ())])


@apptest.fixture
def log_on(tmp_path, monkeypatch):
	"""The log on, in the test's own folder, its clock held at one time (no midnight mid-test): the day's file.
	Off again afterwards, as the settings have it."""
	from datetime import datetime
	folder = os.path.join(str(tmp_path), 'logs')
	monkeypatch.setattr(app_log, '_now', lambda: datetime(2026, 12, 28, 14, 2, 11, 123000))
	app_log.configure(True, folder)
	yield os.path.join(folder, 'fftcalculator-2026-12-28.log')
	app_log.configure()


def _read(p):
	with open(p, 'rb') as fh:
		return fh.read().decode('utf-8')


def _short_line(day, capsys):
	"""Check MMS4 E over a day holding one 2-D file: its path, the window's text, the attempt text, the coverage."""
	path = _edp_2d(day)
	capsys.readouterr()
	cov = ee.check_coverage(_whole(day), ('E',), (4,))
	out = capsys.readouterr().out
	attempt = f'attempt 1/{cdf_validation.GIVE_UP_AFTER}'
	lines = [line for line in out.splitlines() if os.path.basename(path) in line]
	assert len(lines) == 1, out
	for text in WINDOW_MUST_NOT_SHOW:
		assert text not in out, f'{text!r} reached the window:\n{out}'
	# the handling is as before: deleted, counted, offered again
	assert not os.path.exists(path)
	assert cdf_validation.attempts(path, 'E', pickle_root=ee.PICKLE_ROOT) == 1
	assert (4, 'E') in cov.refetch and cov[(4, 'E')] == 0          # no file of it is left to count
	return path, lines[0], attempt


def test_2d_mms4_e_file_gets_one_short_line_with_the_log_off(day, capsys):
	app_log.configure()
	assert app_config.DEFAULTS['log']['enabled'] is False
	path, line, attempt = _short_line(day, capsys)
	assert line == (f'{os.path.basename(path)}: no MMS data usable here (this MMS4 E file holds only the 2-D '
	                f'spin-plane field; the app needs 3-D E). Deleted ({attempt})'), line
	assert not os.path.exists(app_log.default_folder()), 'off, no log is written'


def test_2d_mms4_e_file_with_the_log_on_names_the_log_and_the_error_goes_there(day, capsys, log_on):
	path, line, attempt = _short_line(day, capsys)
	name = os.path.basename(path)
	assert line == (f'{name}: no MMS data usable here (this MMS4 E file holds only the 2-D spin-plane field; '
	                f'the app needs 3-D E). Deleted ({attempt}); details in {log_on}'), line
	logged = _read(log_on)
	assert f'Bad CDF, deleting: {name} ({attempt})' in logged and 'missing=mms4_edp_dce_gse_brst_l2' in logged
	assert 'MissingVariables: ' in logged and 'Traceback (most recent call last):' in logged
	assert 'mms4_edp_dce_dsl2d_brst_l2' in logged, 'the log says what the file holds'


def test_a_file_lacking_another_variable_gets_the_general_line(day, capsys, log_on):
	f = BurstFile('scm', 1, day.replace(hour=12), [Segment(0, 3)])
	t, v, _q = mmsdata._samples(f)
	path = _write(f, [('Epoch', CDF.CDF_TIME_TT2000, t, ()),
	                  ('mms1_scm_acb_gse_scb_brst_l2', CDF.CDF_REAL4, v, (3,))])      # no qf variable
	name = os.path.basename(path)
	capsys.readouterr()
	ee.check_coverage(_whole(day), ('B',), (1,))
	out = capsys.readouterr().out
	assert f'{name}: no MMS data usable here (the file lacks a variable the app reads). Deleted (attempt 1/' in out
	for text in WINDOW_MUST_NOT_SHOW:
		assert text not in out, f'{text!r} reached the window:\n{out}'
	assert 'missing=mms1_scm_qf_scm123_scb_brst_l2' in _read(log_on)
	assert not os.path.exists(path)


def test_a_3d_mms4_e_file_still_passes(day, capsys):
	(path,) = mmsdata.write_all([BurstFile('edp', 4, day.replace(hour=12), [Segment(0, 3)])], conftest.CDF_DIR)
	capsys.readouterr()
	cov = ee.check_coverage(_whole(day), ('E',), (4,))
	assert cdf_validation.passed(path, 'E', pickle_root=ee.PICKLE_ROOT)
	assert os.path.exists(path) and cov[(4, 'E')] == 1 and not cov.refetch
	assert 'no MMS data usable' not in capsys.readouterr().out


def test_a_damaged_file_is_still_reported_as_before(day, capsys):
	(path,) = mmsdata.write_all([BurstFile('edp', 4, day.replace(hour=12) + timedelta(seconds=600),
	                                       [Segment(0, 3)])], conftest.CDF_DIR)
	with open(path, 'r+b') as fh:
		fh.truncate(os.path.getsize(path) // 3)
	capsys.readouterr()
	ee.check_coverage(_whole(day), ('E',), (4,))
	out = capsys.readouterr().out
	assert f'Bad CDF, deleting: {os.path.basename(path)}' in out
	assert 'no MMS data usable' not in out
	assert not os.path.exists(path)
