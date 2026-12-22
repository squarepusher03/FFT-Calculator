"""Run a vm/ test (dryrun.py, uninstall_test.py) on a linked clone of a profile's VM instead of the VM itself, unchanged:
vmlab.profile(name) is pointed at the clone (same machine, VM name vmlab-<profile><suffix>) for this process only.

  <venv python> -u -I -X utf8 vm\\on_clone.py <suffix> <dryrun|uninstall_test> <the test's own arguments...>

The clone comes from `vm/vmlab-installer-test clone <profile> --suffix <suffix>` (installer_test.py), which takes it
from the profile's clean 'base' and gives it its own 'base'. Two tests can then run at once, one per VM.
"""
import importlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vmlab  # noqa: E402
from installer_test import clone_profile  # noqa: E402

if __name__ == '__main__':
	if len(sys.argv) < 3 or sys.argv[2] not in ('dryrun', 'uninstall_test'):
		sys.exit(__doc__)
	suffix, module = sys.argv[1], sys.argv[2]
	real = vmlab.profile
	vmlab.profile = lambda name: clone_profile(real(name), suffix)
	m = importlib.import_module(module)
	m.vmlab.profile = vmlab.profile
	try:
		sys.exit(m.main(sys.argv[3:]))
	except vmlab.Fail as e:
		print(f'{module} on clone {suffix}: {e}', file=sys.stderr)
		sys.exit(2)
