"""Run by an INSTALLED FFTCalculator's own Python in a vmlab VM (vm/installer_test.py, S7): where the app, started the way
its launcher starts it, finds its settings file, its data folder and its CDF folder, as JSON in <out>.

  <install>\\program\\python\\python.exe -I settings_probe.py <install> <out.json>
"""
import json
import os
import runpy
import sys

install, out = sys.argv[1], sys.argv[2]
program = os.path.join(install, 'program')
runpy.run_path(os.path.join(program, 'FFTCalculator.pyw'), run_name='launcher')['prepare_environment'](program)
import app_config  # noqa: E402
import data_paths  # noqa: E402

p = app_config.path()
r = {'settings_path': p, 'settings_exists': os.path.exists(p), 'data_root': app_config.data_root(),
     'cdf_dir': app_config.cdf_dir(), 'DATA_ROOT': data_paths.DATA_ROOT, 'DATA_DIR': data_paths.DATA_DIR,
     'temp': os.environ.get('TEMP'), 'archive': app_config.load().get('archive'),
     'download': app_config.load().get('download')}
with open(out, 'w', encoding='utf-8') as fh:
	json.dump(r, fh, indent=1, ensure_ascii=False)
