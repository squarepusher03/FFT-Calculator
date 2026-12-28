"""The app started as its Start-menu launcher starts it, watched (vm/uninstall_test.py, 2026-12-15). Run by the INSTALLED Python:

  <install>\\program\\python\\pythonw.exe -I app_close_probe.py <install> <out dir>

Starts the app as its Start-menu launcher does (runpy of program\\FFTCalculator.pyw as __main__), with faulthandler
writing every thread's stack to <out>\\threads.txt every 15 s, and a log of when exec_ returned and what threads
are alive from then on (<out>\\exit.txt)."""
import faulthandler
import os
import sys
import threading
import time

install, out = sys.argv[1], sys.argv[2]
os.makedirs(out, exist_ok=True)
dump = open(os.path.join(out, 'threads.txt'), 'w', encoding='utf-8', buffering=1)
faulthandler.dump_traceback_later(15, repeat=True, file=dump)
log = open(os.path.join(out, 'exit.txt'), 'w', encoding='utf-8', buffering=1)


def note(msg):
	log.write(f'{time.strftime("%H:%M:%S")} {msg}\n')


def watch():
	"""Once the main thread is past the app, what is still alive, every 5 s."""
	while threading.main_thread().is_alive():
		time.sleep(1)
	while True:
		note('main thread ended; alive: ' + ', '.join(f'{t.name}(daemon={t.daemon})' for t in threading.enumerate()))
		time.sleep(5)


import atexit                                     # noqa: E402
atexit.register(lambda: note('atexit ran (this one registered first, so it runs last)'))
threading.Thread(target=watch, name='probe-watch', daemon=True).start()
program = os.path.join(install, 'program')
sys.argv = [os.path.join(program, 'FFTCalculator.pyw')]
note('starting the app')
import runpy                                      # noqa: E402
try:
	runpy.run_path(os.path.join(program, 'FFTCalculator.pyw'), run_name='__main__')
except SystemExit as e:
	note(f'the app returned (SystemExit {e.code}); alive: ' +
	     ', '.join(f'{t.name}(daemon={t.daemon})' for t in threading.enumerate()))
	raise
