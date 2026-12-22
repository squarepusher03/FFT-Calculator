"""Run by Setup after the files are in place: puts the chosen data folder into the installed app's settings file.

  python.exe write_settings.py --data-root "D:/Lab/PlasmaCoop"

It goes through the app's own app_config (load, then save: a temporary file moved into place), so the file has the
shape the app writes itself. Every other setting already in the file is kept. cdf_dir follows the data folder
(<data_root>/pydata) on a new install, and on a reinstall only when it was still the old data folder's pydata; a
cdf_dir set to somewhere else stays. The data folder and its pydata folder are created, which also proves they can be
written to; exit 2 if they cannot. A read-only settings file is made writable first. An unreadable one (not JSON) is
kept beside the new one as plasmacoop_config.json.unreadable-<time>. Any other failure exits non-zero, and Setup then
says so (exit code 10 from a silent Setup).
"""
import argparse
import json
import os
import shutil
import stat
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'app'))

import app_config  # noqa: E402


def _same(a, b):
	return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def main(argv=None):
	parser = argparse.ArgumentParser()
	parser.add_argument('--data-root', required=True)
	args = parser.parse_args(argv)
	base = args.data_root.replace('\\', '/').rstrip('/')
	# A drive root is written 'D:/' ('D:' alone means that drive's current folder); its pydata is 'D:/pydata'.
	root = base + '/' if base.endswith(':') else base
	path = app_config.path()
	existed = os.path.exists(path)
	if existed:
		# A settings file that is not readable JSON: the app would start from the defaults and overwrite it at its next
		# close. Its content is kept beside it, so nothing the user set is lost without a trace.
		try:
			with open(path, encoding='utf-8') as fh:
				json.load(fh)
		except (OSError, ValueError) as exc:
			keep = f'{path}.unreadable-{time.strftime("%Y%m%d-%H%M%S")}'
			shutil.copy2(path, keep)
			print(f'The settings file could not be read ({exc}); kept as {keep}', file=sys.stderr)
		# A read-only settings file cannot be replaced; it is the app's own file, written by it at every close.
		if not os.access(path, os.W_OK):
			os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
	cfg = app_config.load()
	# What the app resolves now (a setting left out follows the other; app_config), not the raw value.
	old_cdf = f"{app_config.data_root(cfg).rstrip('/')}/pydata"
	cfg['data_root'] = root
	if not existed or not cfg.get('cdf_dir') or _same(app_config.cdf_dir(cfg), old_cdf):
		cfg['cdf_dir'] = f'{base}/pydata'
	try:
		os.makedirs(app_config.native_path(cfg['cdf_dir']), exist_ok=True)
		os.makedirs(app_config.native_path(root), exist_ok=True)
	except OSError as exc:
		print(f'Cannot create the data folder: {exc}', file=sys.stderr)
		return 2
	app_config.save(cfg)
	print(f"data_root={cfg['data_root']} cdf_dir={cfg['cdf_dir']} settings={app_config.path()}")
	return 0


if __name__ == '__main__':
	sys.exit(main())
