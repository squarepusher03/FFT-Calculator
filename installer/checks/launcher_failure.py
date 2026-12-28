"""The launcher's failure path, with no box on screen: run by the INSTALLED python.exe on a copy of the launcher
whose app/event_ui.py cannot import. MessageBoxW is replaced, so the text it would show is recorded instead.

  <install>\\program\\python\\python.exe launcher_failure.py <a program\\ folder holding FFTCalculator.pyw and app\\event_ui.py>

Writes <folder>/result.json: exit code, the box's text, whether startup-error.log was written (in the folder above, the
main folder, as the launcher does), QT_PLUGIN_PATH ours.
"""
import ctypes
import json
import os
import runpy
import sys

if __name__ == '__main__':
	here = os.path.abspath(sys.argv[1])
	shown = []
	ctypes.windll.user32.MessageBoxW = lambda hwnd, text, title, flags: shown.append([text, title, flags]) or 1
	nowhere = next(f'{d}:' for d in 'ZYXWVUTSRQPONMLKJIHGFED' if not os.path.exists(f'{d}:\\'))
	os.environ['QT_PLUGIN_PATH'] = nowhere + r'\some\other\qt\plugins'     # another program's Qt, on no real drive
	code = None
	try:
		runpy.run_path(os.path.join(here, 'FFTCalculator.pyw'), run_name='__main__')
	except SystemExit as exc:
		code = exc.code
	log = os.path.join(os.path.dirname(here), 'startup-error.log')
	with open(os.path.join(here, 'result.json'), 'w', encoding='utf-8') as fh:
		json.dump({'exit_code': code, 'box_shown': shown, 'log_written': os.path.exists(log),
		           'log_tail': open(log, encoding='utf-8').read()[-300:] if os.path.exists(log) else None,
		           # another program's Qt plugin folder replaced by the install's own
		           'qt_plugin_path_ours': os.environ.get('QT_PLUGIN_PATH', '').startswith(here)}, fh, indent=1)
