"""Run by an INSTALLED FFTCalculator's own python.exe in a vmlab VM (vm/installer_test.py, S3): what that runtime is and
what it loads, as JSON in <out>.

  <install>\\program\\python\\python.exe [-I] installed_probe.py <out.json>

Records the version, the isolation flags, sys.path, every installed distribution and its version, where numpy comes
from, and whether a planted user site-packages module or a PYTHONPATH module could be imported (neither may be).
"""
import importlib.metadata as md
import json
import os
import sys

out = sys.argv[1]
r = {'version': sys.version.split()[0], 'executable': sys.executable, 'prefix': sys.prefix,
     'isolated': sys.flags.isolated, 'no_user_site': sys.flags.no_user_site, 'path': sys.path,
     'site_imported': 'site' in sys.modules, 'pythonpath_env': os.environ.get('PYTHONPATH')}
r['dists'] = {d.metadata['Name']: d.version for d in md.distributions()}
r['dist_paths'] = sorted({os.path.dirname(str(d._path)) for d in md.distributions() if hasattr(d, '_path')})
for mod in ('fftcalculator_planted_user_site', 'fftcalculator_planted_pythonpath'):
	try:
		__import__(mod)
		r[mod] = 'IMPORTED from ' + sys.modules[mod].__file__
	except ImportError:
		r[mod] = None
try:
	import numpy
	r['numpy_file'] = numpy.__file__
	r['numpy_version'] = numpy.__version__
except Exception as e:  # noqa: BLE001 -- recorded
	r['numpy_error'] = repr(e)
try:
	import PyQt5.QtCore as qc
	r['qt_version'] = qc.QT_VERSION_STR
	r['pyqt_file'] = qc.__file__
except Exception as e:  # noqa: BLE001 -- recorded
	r['pyqt_error'] = repr(e)
with open(out, 'w', encoding='utf-8') as fh:
	json.dump(r, fh, indent=1, ensure_ascii=False)
