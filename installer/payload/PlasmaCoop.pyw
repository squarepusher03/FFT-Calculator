r"""The Start-menu entry of an installed PlasmaCoop: runs app/event_ui.py exactly as `python event_ui.py` would.

It runs under pythonw.exe, which has no console, so a failure before the window is up would otherwise show nothing at
all. This catches it, writes the traceback to startup-error.log in the main folder (above program\, where this file
is), and shows it in a message box.

Nothing is imported at the top beyond the stdlib: on Windows every FFT worker re-imports the launching script (see
event_ui.py), and runpy makes event_ui.py that script, so the workers never run this file's body anyway.
"""
import os
import sys

def prepare_environment(here):
	r"""The environment the app runs in, set in this process (and so inherited by every process it starts). Also
	called by installer/checks/parity_check.py, so a test Run with FFT workers gets exactly the same.

	here is program\ (this file's folder), the part of the install that never changes; main, the folder above it
	(THEMIS-FFT-CALCULATOR), holds what does: the settings file, tmp\, cache\ and, by default, data\."""
	main = os.path.dirname(here)
	# The settings file lives in the main folder, outside the program files an upgrade replaces whole.
	os.environ['PLASMACOOP_CONFIG'] = os.path.join(main, 'plasmacoop_config.json')
	# The shortcut starts this runtime with -I, so the PC's PYTHON* variables (PYTHONUTF8, PYTHONOPTIMIZE,
	# PYTHONWARNINGS, PYTHONIOENCODING ...) do not configure it. The processes the window starts itself (output explorer,
	# post-process verifier) are started without -I, so the variables are removed from what they inherit.
	for name in [n for n in os.environ if n.upper().startswith('PYTHON')]:
		os.environ.pop(name, None)
	# Qt settings another program left in the environment (Anaconda, QGIS, ...) would load ITS plugins into this Qt.
	for name in ('QML2_IMPORT_PATH', 'QML_IMPORT_PATH', 'QT_API'):
		os.environ.pop(name, None)
	# Qt's own idea of where its plugins are comes from an ANSI Windows call: under a folder name with characters
	# outside the PC's code page (Greek, Cyrillic, CJK, emoji) it reads 'qt ?????' and finds no platform plugin, and the
	# window cannot start ("no Qt platform plugin could be initialized"; check-all, 2026-11-30). So it is told, in
	# Unicode, through the variables Qt reads first. The processes the window starts (output explorer, verifier)
	# inherit them.
	plugins = os.path.join(here, 'python', 'Lib', 'site-packages', 'PyQt5', 'Qt5', 'plugins')
	os.environ['QT_PLUGIN_PATH'] = plugins
	os.environ['QT_QPA_PLATFORM_PLUGIN_PATH'] = os.path.join(plugins, 'platforms')
	# Temporary files go on the drive the app was installed to, in the main folder's tmp\ (Graham, 2026-11-30:
	# "any temp files should be dealt with on the same drive as where the user selects the app to be stored"), not
	# in Windows' temp folder on C:. Python's tempfile reads TMPDIR, TEMP, TMP; Windows' GetTempPath (SQLite's
	# temporary files, Qt) reads TMP, then TEMP; the FFT workers, the output explorer and the verifier inherit them.
	# It is made here (Setup's settings step may have made it already) and the uninstaller removes it. If it cannot
	# be made, the window does not start and says why (below), rather than quietly using another drive.
	tmp = os.path.join(main, 'tmp')
	os.makedirs(tmp, exist_ok=True)
	for name in ('TMPDIR', 'TEMP', 'TMP'):
		os.environ[name] = tmp
	# Caches the libraries would otherwise write into the user's profile (C: on most PCs) and leave there after an
	# uninstall: matplotlib's font list (~\.matplotlib), spacepy's settings and leap-second table (~\.spacepy) and
	# astropy's config (~\.astropy, through spacepy); measured 2026-11-30 (_wsl_scratch/installer_temp_footprint_venv.py).
	# They go to the main folder's cache\. astropy takes XDG_*_HOME only when its own folder is already there.
	cache = os.path.join(main, 'cache')
	for sub in ('matplotlib', os.path.join('xdg-config', 'astropy'), os.path.join('xdg-cache', 'astropy')):
		os.makedirs(os.path.join(cache, sub), exist_ok=True)
	os.environ['MPLCONFIGDIR'] = os.path.join(cache, 'matplotlib')
	os.environ['SPACEPY'] = cache                                   # spacepy uses <SPACEPY>\.spacepy
	os.environ['XDG_CONFIG_HOME'] = os.path.join(cache, 'xdg-config')
	os.environ['XDG_CACHE_HOME'] = os.path.join(cache, 'xdg-cache')


if __name__ == '__main__':
	# The one lock before anything else (Graham, 2026-12-21: "Place the mutex check before EVERYTHING"). Above this
	# line only os and sys are imported and prepare_environment defined, not run. While another PlasmaCoop program holds
	# the lock, take_or_exit says so and this ends, having made nothing, a .pyc neither. event_ui.py's own take_or_exit
	# then finds the lock held by this process.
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
				None, f'PlasmaCoop could not start.\n\n{text[-1800:]}' + (f'\nFull text: {log}' if log else ''),
				'PlasmaCoop', 0x10)
		except Exception:  # noqa: BLE001
			pass
		sys.exit(1)
