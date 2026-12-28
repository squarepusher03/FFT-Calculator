"""Run by Setup after the files are in place: puts the chosen data folder into the installed app's settings file.

  python.exe write_settings.py --data-root "D:/Lab/FFTCalculator"

It goes through the app's own app_config (load, then save: a temporary file moved into place), so the file has the
shape the app writes itself. Every other setting already in the file is kept. cdf_dir follows the data folder
(<data_root>/pydata) on a new install, and on a reinstall only when it was still the old data folder's pydata; a
cdf_dir set to somewhere else stays. The data folder and its pydata folder are created, which also proves they can be
written to; exit 2 if they cannot. A read-only settings file is made writable first. An unreadable one (not JSON) is
kept beside the new one as fftcalculator_config.json.unreadable-<time>. Any other failure exits non-zero, and Setup then
says so (exit code 10 from a silent Setup).
"""
import argparse
import json
import os
import shutil
import stat
import sys
import time

SETUP_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(SETUP_DIR), 'app'))

import app_config  # noqa: E402


def _same_path(a, b):
	return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def main(argv=None):
	parser = argparse.ArgumentParser()
	parser.add_argument('--data-root', required=True)
	args = parser.parse_args(argv)
	folder = args.data_root.replace('\\', '/').rstrip('/')
	# A drive root is written 'D:/' ('D:' alone means that drive's current folder); its pydata is 'D:/pydata'.
	data_root = folder + '/' if folder.endswith(':') else folder
	path = app_config.path()
	existed = os.path.exists(path)
	if existed:
		# A settings file that is not readable JSON: the app would start from the defaults and overwrite it at its next
		# close. Its content is kept beside it, so nothing the user set is lost without a trace.
		try:
			with open(path, encoding='utf-8') as fh:
				json.load(fh)
		except (OSError, ValueError) as exc:
			kept_copy = f'{path}.unreadable-{time.strftime("%Y%m%d-%H%M%S")}'
			shutil.copy2(path, kept_copy)
			print(f'The settings file could not be read ({exc}); kept as {kept_copy}', file=sys.stderr)
		# A read-only settings file cannot be replaced; it is the app's own file, written by it at every close.
		if not os.access(path, os.W_OK):
			os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
	settings = app_config.load()
	# What the app resolves now (a setting left out follows the other; app_config), not the raw value.
	old_cdf_dir = f"{app_config.data_root(settings).rstrip('/')}/pydata"
	settings['data_root'] = data_root
	if not existed or not settings.get('cdf_dir') or _same_path(app_config.cdf_dir(settings), old_cdf_dir):
		settings['cdf_dir'] = f'{folder}/pydata'
	try:
		os.makedirs(app_config.native_path(settings['cdf_dir']), exist_ok=True)
		os.makedirs(app_config.native_path(data_root), exist_ok=True)
	except OSError as exc:
		print(f'Cannot create the data folder: {exc}', file=sys.stderr)
		return 2
	app_config.save(settings)
	print(f"data_root={settings['data_root']} cdf_dir={settings['cdf_dir']} settings={app_config.path()}")
	return 0


if __name__ == '__main__':
	sys.exit(main())
