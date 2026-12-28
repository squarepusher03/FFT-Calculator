r"""Start-menu launcher of an installed FFTCalculator: runs app/event_ui.py as `python event_ui.py` would.

It runs under pythonw.exe, which has no console, so a failure before the window opens would show nothing. This
catches it, writes the traceback to startup-error.log in the main folder (the parent of program\, where this file
is) and shows it in a message box.

Only the stdlib is imported at the top: on Windows every FFT worker re-imports the launching script, and runpy makes
event_ui.py that script, so the workers never run this file's body.
"""
import os
import sys

def prepare_environment(here):
	r"""Set the app's environment in this process, so every process it starts inherits it. The test suites call
	this too, so a test Run with FFT workers gets the same environment.

	here is program\ (this file's folder), the part of the install that does not change; main_dir, its parent
	(THEMIS-FFT-CALCULATOR), holds what does: the settings file, tmp\, cache\ and, by default, data\."""
	main_dir = os.path.dirname(here)
	# The settings file sits in the main folder, outside the program files an upgrade replaces.
	os.environ['FFTCALCULATOR_CONFIG'] = os.path.join(main_dir, 'fftcalculator_config.json')
	# The shortcut starts Python with -I, so the PC's PYTHON* variables do not affect it. The processes the window
	# starts (output explorer, post-process verifier) run without -I, so the variables are removed for them.
	for name in [n for n in os.environ if n.upper().startswith('PYTHON')]:
		os.environ.pop(name, None)
	# Another program's Qt settings (Anaconda, QGIS, ...) would load its plugins into this Qt.
	for name in ('QML2_IMPORT_PATH', 'QML_IMPORT_PATH', 'QT_API'):
		os.environ.pop(name, None)
	# Qt finds its plugins through an ANSI Windows call: under a folder name outside the PC's code page (Greek,
	# Cyrillic, CJK, emoji) it reads 'qt ?????', finds no platform plugin and the window cannot start. These
	# variables, which Qt reads first, give it the path in Unicode.
	plugins_dir = os.path.join(here, 'python', 'Lib', 'site-packages', 'PyQt5', 'Qt5', 'plugins')
	os.environ['QT_PLUGIN_PATH'] = plugins_dir
	os.environ['QT_QPA_PLATFORM_PLUGIN_PATH'] = os.path.join(plugins_dir, 'platforms')
	# Temporary files go to the main folder's tmp\, on the drive the user installed to, not Windows' temp folder on
	# C:. Python's tempfile reads TMPDIR, TEMP, TMP; Windows' GetTempPath (SQLite temp files, Qt) reads TMP, then
	# TEMP. Setup may have made the folder already; the uninstaller removes it. If it cannot be made, the window
	# does not start and says why (below) rather than quietly using another drive.
	tmp_dir = os.path.join(main_dir, 'tmp')
	os.makedirs(tmp_dir, exist_ok=True)
	for name in ('TMPDIR', 'TEMP', 'TMP'):
		os.environ[name] = tmp_dir
	# Library caches that would otherwise go into the user's profile (usually C:) and stay after an uninstall:
	# matplotlib's font list (~\.matplotlib), spacepy's settings and leap-second table (~\.spacepy) and astropy's
	# config (~\.astropy, through spacepy). They go to the main folder's cache\. astropy uses XDG_*_HOME only when
	# its own folder already exists, so those are made here.
	cache_dir = os.path.join(main_dir, 'cache')
	for sub in ('matplotlib', os.path.join('xdg-config', 'astropy'), os.path.join('xdg-cache', 'astropy')):
		os.makedirs(os.path.join(cache_dir, sub), exist_ok=True)
	os.environ['MPLCONFIGDIR'] = os.path.join(cache_dir, 'matplotlib')
	os.environ['SPACEPY'] = cache_dir                               # spacepy uses <SPACEPY>\.spacepy
	os.environ['XDG_CONFIG_HOME'] = os.path.join(cache_dir, 'xdg-config')
	os.environ['XDG_CACHE_HOME'] = os.path.join(cache_dir, 'xdg-cache')


if __name__ == '__main__':
	# The single-instance lock comes before anything else: so far only os and sys are imported. While another
	# FFTCalculator program holds the lock, take_or_exit says so and this exits having written nothing, not even a
	# .pyc. event_ui.py's own take_or_exit later finds the lock already held by this process.
	bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
	locked = False
	try:
		import instance_lock
		instance_lock.take_or_exit()
		locked = True
		sys.dont_write_bytecode = bytecode
		import runpy
		here = os.path.dirname(os.path.abspath(__file__))
		prepare_environment(here)
		runpy.run_path(os.path.join(here, 'app', 'event_ui.py'), run_name='__main__')
	except SystemExit:
		raise
	except BaseException:  # noqa: BLE001 -- anything that stops the window from opening is reported
		import traceback
		text = traceback.format_exc()
		# startup-error.log only with the lock held: without it, this program writes nothing.
		log = None
		if locked:
			log = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'startup-error.log')
		try:
			if log:
				with open(log, 'w', encoding='utf-8') as fh:
					fh.write(text)
		except OSError:
			log = None
		try:
			import ctypes
			ctypes.windll.user32.MessageBoxW(
				None, f'FFTCalculator could not start.\n\n{text[-1800:]}' + (f'\nFull text: {log}' if log else ''),
				'FFTCalculator', 0x10)
		except Exception:  # noqa: BLE001
			pass
		sys.exit(1)
