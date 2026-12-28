"""Runs a script the way the installed launcher (installer/payload/FFTCalculator.pyw) runs event_ui.py: under pythonw.exe
(no console, no stdout), through runpy.run_path(..., run_name='__main__'), so a spawned worker re-imports the target
as __mp_main__.   pythonw.exe runpy_wrapper.pyw <script> <args...>"""
import os
import sys

if __name__ == '__main__':
	import runpy
	target = os.path.abspath(sys.argv[1])
	sys.argv = [target] + sys.argv[2:]
	runpy.run_path(target, run_name='__main__')
