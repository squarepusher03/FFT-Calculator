"""Builds FFTCalculator-Setup-<version>.exe: an offline, per-user Windows installer of the event window.

  <venv>\\Scripts\\python.exe -I installer\\build_installer.py [--version 2026.11.25] [--no-compile]
      [--compare-venv DIR]

Windows only (Inno Setup's compiler and the Authenticode check). Standard library only. Steps, each one checked:

  1. runtime   python.org's own Python 3.12.10 build (the NuGet package "python", published by the Python Software
               Foundation), checked against NuGet's SHA-512, unpacked to <build>/stage/python. python.exe must carry a
               valid Authenticode signature of the Python Software Foundation. A python312._pth file makes it ignore
               the PC's PYTHONPATH/PYTHONHOME and puts the app folder on sys.path.
  2. packages  every wheel of requirements.lock.txt (binary only, never an sdist build), installed with --no-deps
               into the staged runtime; 'pip check' must pass. With --compare-venv (default: the dev venv, .venv in
               the folder above the repo, when it is there), every package file must have the same sha256 as that
               venv's copy.
  3. app       the files the app imports (an ast scan from event_ui.py, output_explorer.py and post_verify.py, which
               the window starts as processes of their own), copied from the repo; then imported by the staged
               runtime; then every DLL that any .pyd/.dll needs must resolve inside the runtime or in System32.
  4. compile   installer/FFTCalculator.iss with Inno Setup 6's ISCC.exe.

Files edited by hand in third-party packages (HAND_EDITED: spacepy/__init__.py) are copied from that venv.
Usually run through the repo's Makefile: make installer (make help lists the rest).

Downloads go to <CDF folder>/_installer_downloads (kept and reused: a second build downloads nothing); staging, the
report and the Setup exe go to <data>/installer_build, beside the CDF folder the app's settings name (make.py
works both out; no drive is written here). Both can be changed with options.
"""
import argparse
import ast
import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import string
import struct
import subprocess
import sys
import urllib.request
import zipfile

INSTALLER_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(INSTALLER_DIR)

PYTHON_VERSION = '3.12.10'
PYTHON_NUPKG_URL = f'https://api.nuget.org/v3-flatcontainer/python/{PYTHON_VERSION}/python.{PYTHON_VERSION}.nupkg'
# The package's SHA-512 (base64), from NuGet's catalog entry for it (packageHash):
# https://api.nuget.org/v3/catalog0/data/2025.04.08.14.01.15/python.3.12.10.json
PYTHON_NUPKG_SHA512 = 'u9pNz2iKlCEbYtUJaKkbOPMF0LjR7NkCafdKhvigpPzrt8oWKgdTpHaR6z3wyWQAm9PYGUxv0Zr66NX9AeHMDw=='
PYTHON_SIGNER = 'Python Software Foundation'

# The scripts the app runs as programs: the window, and the two it starts as processes of their own
# (event_window: output_explorer.py; post_verify.Session: post_verify.py run <job>).
ENTRY_SCRIPTS = ('event_ui.py', 'output_explorer.py', 'post_verify.py')
SMOKE_IMPORTS = ('event_window', 'output_explorer', 'post_verify', 'event_export', 'event_images', 'preproc_archive',
                 'cdaweb', 'acquisition', 'post_verify_method', 'post_verify_fetch', 'PyQt5.QtWidgets',
                 'matplotlib.pyplot', 'matplotlib.backends.backend_qtagg', 'scipy.signal', 'pandas', 'requests',
                 'cdf_file',          # the CDF reader (cdflib, which opens any path, CJK included)
                 'sdc')               # downloads from the SDC, without pyspedas

# The longest path an install may create stays under Windows' 260: the default folder is Windows' per-user programs
# folder, <drive>:\Users\<name>\AppData\Local\Programs\THEMIS-FFT-CALCULATOR\ (the user name: 20 allowed). Only its
# length matters here; the drive is whatever Windows uses.
INSTALL_FOLDER_NAME = 'THEMIS-FFT-CALCULATOR'
DEFAULT_INSTALL_DIR_CHARS = len('X:\\Users\\') + 20 + len(f'\\AppData\\Local\\Programs\\{INSTALL_FOLDER_NAME}\\')

# DLLs Windows itself provides (a fresh Windows 10/11 has them in System32). Anything else an extension module
# needs must be inside the runtime.
_API_SET_DLL = re.compile(r'^(api|ext)-ms-', re.I)
# The Visual C++ runtime is in System32 only where some program installed the redistributable, so it never counts as
# found there: a binary needing it must find it inside the runtime (python.exe's own vcruntime140*.dll, a wheel's
# .libs folder).
_VC_RUNTIME_DLL = re.compile(r'^(msvcp|vcruntime|concrt|vcomp|vccorlib|msvcr)\d', re.I)
# Binaries whose missing dependencies cannot matter, reported but not failed:
#  - Qt plugins and QML modules for Qt parts the PyQt5-Qt5 wheel does not ship (3D, WebEngine, the PostgreSQL SQL
#    driver, QML multimedia). Qt loads a plugin only when that feature is used; a QtWidgets app never does.
#  - tables/libblosc2.dll: PyTables tries it, fails on its missing compressors, and loads the self-contained copy in
#    tables.libs instead ('tables' is in SMOKE_IMPORTS to prove it).
_OPTIONAL_BINARY = re.compile(
	r'(PyQt5\\Qt5\\(plugins\\(geometryloaders|renderers|sceneparsers|sqldrivers|webview)|qml)\\'
	r'|site-packages\\tables\\libblosc2\.dll$)', re.I)


def log(*a):
	print(*a, flush=True)


class BuildError(RuntimeError):
	pass


def _run_checked(cmd, **kw):
	log('  $ ' + ' '.join(cmd))
	completed = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', **kw)
	if completed.returncode:
		raise BuildError(
			f'{cmd[0]} exited {completed.returncode}:\n{completed.stdout[-4000:]}\n{completed.stderr[-4000:]}')
	return completed.stdout


def _build_env(temp):
	"""The environment build commands run in: temporary files in the build folder, no PYTHON* variables, no pip
	config."""
	env = {name: value for name, value in os.environ.items() if not name.upper().startswith(('PYTHON', 'PIP_'))}
	os.makedirs(temp, exist_ok=True)
	env.update(TEMP=temp, TMP=temp, PIP_DISABLE_PIP_VERSION_CHECK='1', PIP_NO_INPUT='1', PYTHONIOENCODING='utf-8',
	           PYTHONUTF8='1')
	return env


# --------------------------------------------------------------------------------------------------- 1. runtime

def fetch_runtime(downloads_dir):
	os.makedirs(downloads_dir, exist_ok=True)
	dest = os.path.join(downloads_dir, f'python.{PYTHON_VERSION}.nupkg')
	if not os.path.exists(dest):
		log(f'  downloading {PYTHON_NUPKG_URL}')
		part = dest + '.part'
		with urllib.request.urlopen(PYTHON_NUPKG_URL, timeout=300) as response, open(part, 'wb') as fh:
			shutil.copyfileobj(response, fh, 1 << 20)
		os.replace(part, dest)
	with open(dest, 'rb') as fh:
		actual_sha512 = base64.b64encode(hashlib.sha512(fh.read()).digest()).decode()
	if actual_sha512 != PYTHON_NUPKG_SHA512:
		raise BuildError(f'{dest}: SHA-512 {actual_sha512} is not NuGet\'s {PYTHON_NUPKG_SHA512}')
	log(f'  {os.path.basename(dest)}: SHA-512 matches NuGet\'s catalog')
	return dest


def authenticode_signature(path):
	"""(status, signer subject) of a file's Authenticode signature, from Windows itself."""
	script = ('$s = Get-AuthenticodeSignature -LiteralPath $env:SIGNED_FILE; '
	          '"$($s.Status)|$($s.SignerCertificate.Subject)"')
	output = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
	                        capture_output=True, text=True, env=dict(os.environ, SIGNED_FILE=path)).stdout.strip()
	status, _, subject = output.partition('|')
	return status, subject


# The ._pth pip runs under while the build installs the packages (pip needs the site module).
PTH_FOR_PIP = """\
..\\app
python312.zip
DLLs
Lib
import site
"""
# The ._pth that ships: the same folders plus site-packages, and NO 'import site'. With 'import site', Python adds the
# PC user's own site-packages (%APPDATA%\\Python\\Python312\\site-packages, where 'pip install --user' puts packages)
# AHEAD of the app's pinned packages and runs that folder's .pth files: a ._pth sets isolated mode but leaves the user
# site on. The packages ship no .pth file of their own, so site has nothing else to do here.
PTH_SHIPPED = """\
..\\app
python312.zip
DLLs
Lib
Lib\\site-packages
"""


def stage_runtime(nupkg_path, python_dir):
	with zipfile.ZipFile(nupkg_path) as archive:
		for info in archive.infolist():
			if not info.filename.startswith('tools/') or info.is_dir():
				continue
			target = os.path.join(python_dir, *info.filename[len('tools/'):].split('/'))
			os.makedirs(os.path.dirname(target), exist_ok=True)
			with archive.open(info) as src, open(target, 'wb') as dst:
				shutil.copyfileobj(src, dst, 1 << 20)
	exe = os.path.join(python_dir, 'python.exe')
	status, subject = authenticode_signature(exe)
	if status != 'Valid' or PYTHON_SIGNER not in subject:
		raise BuildError(f'{exe}: Authenticode {status!r} by {subject!r}, not a valid {PYTHON_SIGNER} signature')
	log(f'  python.exe: Authenticode {status}, {subject.split(",")[0]}')
	# A ._pth file beside python.exe: the PC's PYTHONPATH and PYTHONHOME are ignored, and the app folder is on sys.path
	# for every process the app starts (the window, its FFT workers, output_explorer.py and post_verify.py), wherever
	# they were started from. This one is for pip; write_shipped_pth writes the one that ships.
	with open(os.path.join(python_dir, 'python312._pth'), 'w', newline='\r\n') as fh:
		fh.write(PTH_FOR_PIP)
	return exe


def write_shipped_pth(python_dir):
	"""After pip: the ._pth that ships (no site module, so no user site-packages). A .pth file in site-packages would
	no longer be read, so there must be none."""
	site = os.path.join(python_dir, 'Lib', 'site-packages')
	pth_files = [name for name in os.listdir(site) if name.endswith('.pth')]
	if pth_files:
		raise BuildError(
			f'site-packages holds .pth files, which the shipped runtime (no site module) would not read: {pth_files}')
	with open(os.path.join(python_dir, 'python312._pth'), 'w', newline='\r\n') as fh:
		fh.write(PTH_SHIPPED)
	log('  python312._pth: no site module (the user\'s own site-packages stays out)')


# --------------------------------------------------------------------------------------------------- 2. packages

def read_lock_entries(lock_path):
	entries = []
	with open(lock_path, encoding='utf-8') as fh:
		for line in fh:
			line = line.strip()
			if line and not line.startswith('#'):
				name, _, version = line.partition('==')
				entries.append((name, version))
	return entries


# Pinned versions PyPI has no wheel of: their wheel must already be in the wheels folder (pip download takes it from
# there through --find-links). hapiclient 0.2.6 is source-only; the wheel pip built from it for the dev venv is in
# pip's cache (AppData/Local/pip/cache/wheels/.../hapiclient-0.2.6-py3-none-any.whl), and copying that is what keeps
# the installed files identical to the venv's (the --compare-venv check proves it). Building it afresh would also do.
SOURCE_ONLY_WHEELS = ('hapiclient-0.2.6-py3-none-any.whl',)


def install_packages(python_exe, lock_path, wheels_dir, env):
	os.makedirs(wheels_dir, exist_ok=True)
	locked = {_normalized_name(name) for name, _version in read_lock_entries(lock_path)}
	absent = [wheel for wheel in SOURCE_ONLY_WHEELS
	          if _normalized_name(wheel.split('-')[0]) in locked
	          and not os.path.exists(os.path.join(wheels_dir, wheel))]
	if absent:
		raise BuildError(f'put these wheels in {wheels_dir} first (see SOURCE_ONLY_WHEELS in build_installer.py): '
		                 f'{absent}')
	# --no-cache-dir: pip's cache sits in the user profile; the build keeps its downloads in its own folder.
	_run_checked([python_exe, '-m', 'pip', '--isolated', 'download', '--no-cache-dir', '--only-binary=:all:',
	              '--no-deps', '--find-links', wheels_dir, '-r', lock_path, '-d', wheels_dir], env=env)
	_run_checked([python_exe, '-m', 'pip', '--isolated', 'install', '--no-cache-dir', '--no-index', '--find-links',
	              wheels_dir, '--no-deps', '--no-warn-script-location', '-r', lock_path], env=env)
	output = _run_checked([python_exe, '-m', 'pip', '--isolated', 'check'], env=env)
	log('  pip check: ' + output.strip())
	return output.strip()


# Third-party source files edited by hand in the dev venv. The build ships the venv's file: it is copied from the venv
# over the wheel's copy (they are plain .py source, which Python reads as it is; nothing to compile).
#   spacepy/__init__.py (0.7.0), _write_defaults: the fix of spacepy PR #855 (github.com/spacepy/spacepy/pull/855),
#   applied by hand to the wheel's file. Without it, spacepy's settings file loses its [spacepy] header the first
#   time spacepy is imported, and the user's spacepy settings are wiped.
# A file listed here that no longer differs from the wheel stops the build (the edit is gone from the venv; a fresh
# venv would otherwise ship the unfixed file without a word). A package file that differs from the venv but is NOT
# listed here stops it too (see compare_with_venv).
HAND_EDITED = ('spacepy/__init__.py',)


def copy_hand_edited(site, venv_site):
	"""Copy each HAND_EDITED file from the venv into the staged site-packages; drop the bytecode pip compiled from
	the wheel's copy, so only the venv's source ships. Returns what the report records about each file."""
	import difflib
	if not venv_site:
		raise BuildError(f'HAND_EDITED files come from the venv, but no venv was given (--compare-venv)')
	copied = []
	for rel in HAND_EDITED:
		if not os.path.isdir(os.path.join(site, rel.split('/')[0])):
			log(f'  {rel}: its package is not shipped (not in the lock), so neither is the edit')
			continue
		src, dst = os.path.join(venv_site, *rel.split('/')), os.path.join(site, *rel.split('/'))
		if not os.path.exists(src) or not os.path.exists(dst):
			raise BuildError(f'{rel}: missing in the {"venv" if not os.path.exists(src) else "staged runtime"}')
		with open(dst, encoding='utf-8', errors='replace') as fh:
			wheel_lines = fh.readlines()
		with open(src, encoding='utf-8', errors='replace') as fh:
			venv_lines = fh.readlines()
		changed = sum(1 for line in difflib.ndiff(wheel_lines, venv_lines) if line[:1] in '+-')
		wheel_sha = _file_record_hash(dst)
		shutil.copy2(src, dst)
		pycache = os.path.join(os.path.dirname(dst), '__pycache__')
		stem = os.path.splitext(os.path.basename(dst))[0] + '.'
		dropped = [name for name in (os.listdir(pycache) if os.path.isdir(pycache) else ())
		           if name.startswith(stem) and name.endswith('.pyc')]
		for name in dropped:
			os.remove(os.path.join(pycache, name))
		entry = {'file': rel, 'sha256': _file_record_hash(dst), 'wheel_sha256': wheel_sha, 'lines_changed': changed,
		         'bytecode_dropped': dropped}
		copied.append(entry)
		if not changed:
			raise BuildError(f'{rel}: the venv\'s file is the same as the wheel\'s, so the hand edit is gone from the '
			                 f'venv. Put it back, or remove {rel} from HAND_EDITED to ship the wheel\'s file.')
		log(f'  {rel}: Graham\'s file from the venv ({changed} line(s) differ from the wheel)')
	return copied


def drop_pip_launchers(python_dir):
	"""pip's Scripts/*.exe launchers carry the absolute path of the python.exe that installed them -- the staging
	folder's -- so on an installed PC they point nowhere. The app never uses them; 'python -m <tool>' still works."""
	scripts = os.path.join(python_dir, 'Scripts')
	count = len(os.listdir(scripts)) if os.path.isdir(scripts) else 0
	if count:
		shutil.rmtree(scripts)
	log(f'  removed {count} pip launcher scripts (they point at the staging folder)')
	return count


def _normalized_name(name):
	return re.sub(r'[-_.]+', '-', name).lower()


def _record_digests(site):
	"""{normalised dist name: {relative path: sha256 record}} from every RECORD under a site-packages folder."""
	records = {}
	for entry in os.listdir(site):
		if not entry.endswith('.dist-info'):
			continue
		meta = os.path.join(site, entry, 'METADATA')
		name = None
		with open(meta, encoding='utf-8', errors='replace') as fh:
			for line in fh:
				if line.startswith('Name:'):
					name = _normalized_name(line.split(':', 1)[1].strip())
					break
		digests = {}
		with open(os.path.join(site, entry, 'RECORD'), encoding='utf-8', errors='replace') as fh:
			for line in fh:
				parts = line.rstrip('\n').rsplit(',', 2)
				if len(parts) == 3 and parts[1]:
					digests[parts[0].replace('\\', '/')] = parts[1]
		records[name] = digests
	return records


def _file_record_hash(path):
	hasher = hashlib.sha256()
	with open(path, 'rb') as fh:
		for block in iter(lambda: fh.read(1 << 20), b''):
			hasher.update(block)
	return 'sha256=' + base64.urlsafe_b64encode(hasher.digest()).rstrip(b'=').decode()


def compare_with_venv(site, venv_site, locked_packages):
	"""Every package file of the lock, staged vs the venv: the same sha256, both read from disk. Left out: compiled
	bytecode, the .dist-info folders, and ../../Scripts (made at install time with the interpreter's own path).
	A file whose bytes are the same in both but not what its RECORD says is noted, not counted: two packages ship it
	(tests/__init__.py) or it was edited by hand (HAND_EDITED)."""
	staged, venv = _record_digests(site), _record_digests(venv_site)
	problems, noted, compared = [], [], 0
	for name, _ver in locked_packages:
		key = _normalized_name(name)
		if key not in staged or key not in venv:
			problems.append(f'{name}: missing ({"staged" if key not in staged else "venv"})')
			continue
		for rel, digest in staged[key].items():
			if rel.endswith('.pyc') or '.dist-info/' in rel or rel.startswith('../'):
				continue
			staged_sha = _file_record_hash(os.path.join(site, rel))
			venv_path = os.path.join(venv_site, rel)
			venv_sha = _file_record_hash(venv_path) if os.path.exists(venv_path) else None
			compared += 1
			if staged_sha != venv_sha:
				problems.append(f'{name}: {rel} differs (staged {staged_sha}, venv {venv_sha}); '
				                f'if the venv file was edited on purpose, add it to HAND_EDITED')
			elif staged_sha != digest:
				noted.append(f'{name}: {rel} is the same in both but not what RECORD says')
	log(f'  {compared} package files compared with the venv: {len(problems)} differ, {len(noted)} noted')
	return compared, problems, noted


# --------------------------------------------------------------------------------------------------- 2b. trim

# What the window never loads, taken out of the staged runtime once the venv comparison has passed, so that the
# Setup is small and installs quickly. A Setup's time is mostly its file count (Windows Defender scans each new file),
# and the packages' own test suites alone are a large share of the files. The smoke imports, the isolation probe
# and the DLL audit run after the trim, on what ships, and so do the installer checks.
TRIM_RUNTIME_FOLDERS = ('include', 'libs')  # C headers and import libraries: only for building extensions
TRIM_SITE_PACKAGES = ('pip',)                # the runtime's own pip: the build used it; nothing installed runs it
# The window and matplotlib's Qt backend use QtCore, QtGui and QtWidgets (event_window.py, output_explorer.py,
# matplotlib.backends.qt_compat); QtSvg and QtPrintSupport stay for Qt's own SVG icons and printing. The rest of
# the PyQt5-Qt5 wheel is Qt for other kinds of programs: QML and Quick, 3D, multimedia, positioning, web view, SQL,
# Bluetooth, the designer tools, 195 translation files (the app never loads a translator).
QT_KEEP_MODULES = {'QtCore', 'QtGui', 'QtWidgets', 'QtSvg', 'QtPrintSupport', 'sip'}
QT_KEEP_DLLS = re.compile(r'^(Qt5(Core|Gui|Widgets|Svg|PrintSupport)\.dll|msvcp140(_\d)?\.dll|vcruntime140(_\d)?\.dll|'
                          r'concrt140\.dll|d3dcompiler_47\.dll|libEGL\.dll|libGLESv2\.dll|opengl32sw\.dll)$', re.I)
QT_KEEP_PLUGINS = {'platforms', 'styles', 'imageformats', 'iconengines', 'printsupport'}
# Plugins of those folders for other systems or remote use, which need Qt DLLs dropped above (the build's DLL audit
# found them): the WebGL streaming platform (Quick, Network, WebSockets). generic\ (TUIO touch over the network) and
# platformthemes\ (a Linux desktop portal, DBus) go whole.
QT_DROP_FILES = {'qwebgl.dll'}


def _is_unused_qt_part(rel, is_dir):
	"""rel (under site-packages, '/'-separated) is a part of PyQt5 the window never loads: a folder (is_dir) taken
	whole, or a file."""
	parts = rel.split('/')
	if parts[0] != 'PyQt5':
		return False
	if is_dir:
		return ((len(parts) == 2 and parts[1] in ('bindings', 'uic'))          # .sip interface files; the .ui compiler
		        or (len(parts) == 3 and parts[1] == 'Qt5' and parts[2] in ('qml', 'translations', 'qsci'))
		        or (len(parts) == 4 and parts[1:3] == ['Qt5', 'plugins'] and parts[3] not in QT_KEEP_PLUGINS))
	if len(parts) == 2:                                       # PyQt5\<module>.pyd / .pyi
		return parts[1].endswith(('.pyd', '.pyi')) and parts[1].split('.')[0] not in QT_KEEP_MODULES
	if len(parts) == 5 and parts[1:3] == ['Qt5', 'plugins']:
		return parts[4].lower() in QT_DROP_FILES
	return len(parts) == 4 and parts[1:3] == ['Qt5', 'bin'] and not QT_KEEP_DLLS.match(parts[3])


def trim_stage(python_dir):
	"""Remove from the staged runtime what nothing installed ever loads: every package's tests/ and test/ folders,
	typing stubs (.pyi), the parts of PyQt5 above, pip, the C headers and import libraries. Returns counts."""
	site = os.path.join(python_dir, 'Lib', 'site-packages')
	removed = {'tests': 0, 'stubs': 0, 'qt': 0, 'pip': 0, 'runtime': 0}
	removed_bytes = 0

	def drop(path, kind):
		nonlocal removed_bytes
		if os.path.isdir(path):
			for folder, _subdirs, names in os.walk(path):
				for file_name in names:
					removed_bytes += os.path.getsize(os.path.join(folder, file_name))
					removed[kind] += 1
			shutil.rmtree(path)
		elif os.path.exists(path):
			removed_bytes += os.path.getsize(path)
			removed[kind] += 1
			os.remove(path)

	for name in TRIM_RUNTIME_FOLDERS:
		drop(os.path.join(python_dir, name), 'runtime')
	for entry in os.listdir(site):
		if entry in TRIM_SITE_PACKAGES or any(entry.lower().startswith(package + '-') and entry.endswith('.dist-info')
		                                      for package in TRIM_SITE_PACKAGES):
			drop(os.path.join(site, entry), 'pip')
	for folder, subdirs, names in os.walk(site, topdown=True):
		rel_folder = os.path.relpath(folder, site).replace(os.sep, '/')
		for subdir in list(subdirs):
			rel = subdir if rel_folder == '.' else f'{rel_folder}/{subdir}'
			if subdir in ('tests', 'test') and rel_folder != '.':
				drop(os.path.join(folder, subdir), 'tests')
				subdirs.remove(subdir)
			elif _is_unused_qt_part(rel, True):
				drop(os.path.join(folder, subdir), 'qt')
				subdirs.remove(subdir)
		for file_name in names:
			rel = file_name if rel_folder == '.' else f'{rel_folder}/{file_name}'
			if _is_unused_qt_part(rel, False):
				drop(os.path.join(folder, file_name), 'qt')
			elif file_name.endswith('.pyi'):
				drop(os.path.join(folder, file_name), 'stubs')
	left = sum(len(names) for _d, _subdirs, names in os.walk(python_dir))
	log(f'  trimmed: {removed} files ({removed_bytes / 1e6:.0f} MB); {left} files left in the runtime')
	return {'removed': removed, 'removed_mb': round(removed_bytes / 1e6, 1), 'runtime_files_left': left}


# --------------------------------------------------------------------------------------------------- 3. app

def _repo_module_path(name):
	"""The repo file a dotted module name is, or None when it is not the repo's (stdlib, a package, a name that is
	an attribute rather than a module). A folder without __init__.py is a namespace package (src/)."""
	base = os.path.join(REPO_DIR, *name.split('.'))
	if os.path.isfile(base + '.py'):
		return base + '.py'
	if os.path.isfile(os.path.join(base, '__init__.py')):
		return os.path.join(base, '__init__.py')
	if os.path.isdir(base) and name.split('.')[0] not in ('tests', '_wsl_scratch'):
		return base                                        # namespace package: a folder, no file of its own
	return None


def _imported_module_names(path, module):
	"""Every module name a file imports, at the top or inside a function, relative imports made absolute; for
	'from a import b' both 'a' and 'a.b' (b may be a module)."""
	with open(path, encoding='utf-8') as fh:
		tree = ast.parse(fh.read(), path)
	package = module if path.endswith('__init__.py') else module.rpartition('.')[0]
	names = []
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			names.extend(alias.name for alias in node.names)
		elif isinstance(node, ast.ImportFrom):
			if node.level:
				parts = package.split('.') if package else []
				parts = parts[:len(parts) - (node.level - 1)] if node.level > 1 else parts
				base = '.'.join(parts + ([node.module] if node.module else []))
			else:
				base = node.module
			if base:
				names.append(base)
				names.extend(f'{base}.{alias.name}' for alias in node.names if alias.name != '*')
	return names


def app_files():
	"""Repo-relative paths of every repo module the entry scripts import, directly or through each other, at the
	top or inside a function (an ast scan of the repo's own files; third-party packages ship whole)."""
	files, seen = set(), set()
	todo = [(os.path.join(REPO_DIR, script), os.path.splitext(script)[0]) for script in ENTRY_SCRIPTS]
	while todo:
		path, module = todo.pop()
		if path in seen:
			continue
		seen.add(path)
		if os.path.isfile(path):
			files.add(os.path.relpath(path, REPO_DIR).replace('\\', '/'))
			for name in _imported_module_names(path, module):
				parts = name.split('.')
				for i in range(1, len(parts) + 1):            # every package on the way, and the module itself
					found = _repo_module_path('.'.join(parts[:i]))
					if found:
						todo.append((found, '.'.join(parts[:i])))
	bad = sorted(rel_path for rel_path in files if rel_path.startswith(('tests/', '_wsl_scratch/')))
	if bad:
		raise BuildError(f'the app imports test/scratch files: {bad}')
	return sorted(files)


def stage_app(app_dir, files):
	for rel in files:
		dst = os.path.join(app_dir, *rel.split('/'))
		os.makedirs(os.path.dirname(dst), exist_ok=True)
		shutil.copy2(os.path.join(REPO_DIR, *rel.split('/')), dst)


def smoke_import(python_exe, stage, env):
	settings_path = os.path.join(env['TEMP'], 'smoke_settings.json')
	with open(settings_path, 'w') as fh:
		json.dump({'data_root': env['TEMP'].replace('\\', '/') + '/smoke_root'}, fh)
	code = ('import sys; ' + '; '.join(f'import {module}' for module in SMOKE_IMPORTS) +
	        '; import data_paths; print(sys.version.split()[0], data_paths.DATA_ROOT, sys.path[0])')
	output = _run_checked([python_exe, '-c', code], cwd=os.path.join(stage, 'program'),
	                      env=dict(env, FFTCALCULATOR_CONFIG=settings_path, MPLBACKEND='Agg', QT_QPA_PLATFORM='offscreen'))
	log('  imports ok: ' + output.strip())
	return output.strip()


def check_isolation(python_exe, env):
	"""The runtime must ignore a PC's PYTHONPATH and PYTHONHOME (both set to nonsense), and the PC user's own
	site-packages: a fake profile (APPDATA) holds a module and a .pth file; neither may be seen, even after a later
	'import site' (pip and others do that)."""
	fake = os.path.join(env['TEMP'], 'fake_profile')
	user_site = os.path.join(fake, 'Python', 'Python312', 'site-packages')
	os.makedirs(user_site, exist_ok=True)
	marker = os.path.join(fake, 'pth_ran.txt')
	with open(os.path.join(user_site, 'planted_user_module.py'), 'w') as fh:
		fh.write('PLANTED = True\n')
	with open(os.path.join(user_site, 'zz_planted.pth'), 'w') as fh:
		fh.write(f'import pathlib; pathlib.Path({marker!r}).write_text("ran")\n')
	if os.path.exists(marker):
		os.remove(marker)
	# Made-up paths on a drive this PC does not have (no drive letter is written here).
	nowhere = next(f'{letter}:' for letter in reversed(string.ascii_uppercase[3:])
	               if not os.path.exists(f'{letter}:\\'))
	bad_env = dict(env, PYTHONPATH=nowhere + '\\nonexistent\\pythonpath', PYTHONHOME=nowhere + '\\nonexistent\\home',
	               APPDATA=fake)
	code = ('import sys, json, importlib.util; import site; '
	        'print(json.dumps([[p for p in sys.path if "nonexistent" in p or "fake_profile" in p], '
	        'importlib.util.find_spec("planted_user_module") is not None, sys.flags.no_site]))')
	leaked, planted, no_site = json.loads(_run_checked([python_exe, '-B', '-c', code], env=bad_env).strip())
	if leaked or planted or os.path.exists(marker):
		raise BuildError(f'the runtime sees outside paths: sys.path {leaked}, the user-site module importable: '
		                 f'{planted}, the user-site .pth ran: {os.path.exists(marker)}')
	log(f'  PYTHONPATH/PYTHONHOME ignored; the user\'s own site-packages ignored (no_site={no_site})')


def _pe_imported_dlls(path):
	"""Names of the DLLs a PE file imports (normal and delay-load import tables)."""
	with open(path, 'rb') as fh:
		data = fh.read()
	if data[:2] != b'MZ':
		return []
	pe_offset = struct.unpack_from('<I', data, 0x3C)[0]
	if data[pe_offset:pe_offset + 4] != b'PE\0\0':
		return []
	section_count = struct.unpack_from('<H', data, pe_offset + 6)[0]
	opt_size = struct.unpack_from('<H', data, pe_offset + 20)[0]
	optional_header = pe_offset + 24
	magic = struct.unpack_from('<H', data, optional_header)[0]
	data_dirs = optional_header + (112 if magic == 0x20B else 96)
	sections = []
	for i in range(section_count):
		header = optional_header + opt_size + 40 * i
		virtual_size, virtual_address, raw_size, raw_offset = struct.unpack_from('<IIII', data, header + 8)
		sections.append((virtual_address, max(virtual_size, raw_size), raw_offset))

	def off(rva):
		for virtual_address, size, raw_offset in sections:
			if virtual_address <= rva < virtual_address + size:
				return rva - virtual_address + raw_offset
		return None

	def cstr(offset):
		return data[offset:data.index(b'\0', offset)].decode('ascii', 'replace')

	names = []
	# Data directory 1: the imports, in 20-byte descriptors.
	import_rva = struct.unpack_from('<I', data, data_dirs + 8)[0]
	offset = off(import_rva) if import_rva else None
	while offset is not None and offset + 20 <= len(data):
		name_rva = struct.unpack_from('<I', data, offset + 12)[0]
		if not name_rva:
			break
		name_offset = off(name_rva)
		if name_offset is not None:
			names.append(cstr(name_offset))
		offset += 20
	# Data directory 13: the delay-load imports, in 32-byte descriptors.
	delay_rva = struct.unpack_from('<I', data, data_dirs + 13 * 8)[0]
	offset = off(delay_rva) if delay_rva else None
	while offset is not None and offset + 32 <= len(data):
		name_rva = struct.unpack_from('<I', data, offset + 4)[0]
		if not name_rva:
			break
		name_offset = off(name_rva)
		if name_offset is not None:
			names.append(cstr(name_offset))
		offset += 32
	return names


def dll_audit(python_dir):
	"""Every DLL a .pyd/.dll in the runtime imports must be found: beside it, in a .libs/bin folder of the runtime
	(delvewheel and Qt add those to the search path), beside python.exe, or in System32 / an API set. Missing ones are
	what a fresh PC without the Visual C++ redistributable would fail on."""
	system32 = os.path.join(os.environ.get('SystemRoot') or os.environ.get('windir', ''), 'System32')
	# Folders a dependency is searched in besides the binary's own: python.exe's folder, DLLs, the '<pkg>.libs'
	# folders delvewheel adds with os.add_dll_directory, and Qt's bin folder, which PyQt5 adds the same way.
	searched = set()
	for folder, _s, names in os.walk(python_dir):
		if folder == python_dir or folder == os.path.join(python_dir, 'DLLs') or folder.endswith('.libs') \
				or folder.replace('\\', '/').endswith('PyQt5/Qt5/bin'):
			searched.update(name.lower() for name in names)
	missing, optional, from_system = {}, {}, {}
	checked = 0
	for folder, _s, names in os.walk(python_dir):
		here = {name.lower() for name in names}
		for name in names:
			if not name.lower().endswith(('.pyd', '.dll')):
				continue
			checked += 1
			for dep in _pe_imported_dlls(os.path.join(folder, name)):
				dep_lower = dep.lower()
				if _API_SET_DLL.match(dep_lower) or dep_lower in here or dep_lower in searched:
					continue
				if not _VC_RUNTIME_DLL.match(dep_lower) and os.path.exists(os.path.join(system32, dep)):
					from_system.setdefault(dep_lower, 0)
					from_system[dep_lower] += 1
					continue
				binary = os.path.relpath(os.path.join(folder, name), python_dir)
				(optional if _OPTIONAL_BINARY.search(binary) else missing).setdefault(dep_lower, []).append(binary)
	log(f'  DLL audit: {checked} binaries, {len(from_system)} OS DLLs from System32, {len(missing)} missing, '
	    f'{len(optional)} unresolved for optional Qt plugins / the spare libblosc2')
	return checked, from_system, missing, optional


def drop_long_bytecode(stage):
	"""Remove each compiled .pyc whose path is longer than the stage's longest other file, so bytecode never sets the
	program folder's length cap (258 minus the longest path). Only a few .pyc are longer than every other file, so
	leaving them out raises the cap. Python reads the .py beside each instead: it compiles it in
	memory, and writes the .pyc itself where the path allows (Windows refuses a longer one, which Python ignores).
	Returns the removed paths, relative to the stage."""
	files = []
	for folder, _s, names in os.walk(stage):
		for name in names:
			files.append(os.path.relpath(os.path.join(folder, name), stage))
	limit = max(len(rel) for rel in files if not rel.endswith('.pyc'))
	dropped = sorted(rel for rel in files if rel.endswith('.pyc') and len(rel) > limit)
	for rel in dropped:
		os.remove(os.path.join(stage, rel))
	# A __pycache__ folder left empty would still be made by Setup (createallsubdirs), and it is among the deepest
	# folders: at the cap, Setup could not create one (Error 206).
	emptied = sorted({os.path.dirname(rel) for rel in dropped
	                  if not os.listdir(os.path.join(stage, os.path.dirname(rel)))})
	for folder in emptied:
		os.rmdir(os.path.join(stage, folder))
	log(f'  removed {len(dropped)} .pyc longer than the longest other file ({limit} characters), '
	    f'and {len(emptied)} __pycache__ folder(s) that left empty')
	return dropped


# Windows makes a folder only when its path leaves room for an 8.3 file name in it: under 248 characters, 12 fewer
# than a file's 260 (a 248-character folder fails with Error 206, while files of up to 259 characters go in).
DIR_MARGIN = 12


def chars_needed_below(stage):
	"""The characters the stage needs below the program folder: its longest file, or its longest folder plus
	DIR_MARGIN when that is more. The Setup's folder cap is 258 minus this (the backslash between)."""
	need = 0
	for folder, subdirs, names in os.walk(stage):
		for name in names:
			need = max(need, len(os.path.relpath(os.path.join(folder, name), stage)))
		for name in subdirs:
			need = max(need, len(os.path.relpath(os.path.join(folder, name), stage)) + DIR_MARGIN)
	return need


def longest_file_path(stage):
	longest = ''
	for folder, _s, names in os.walk(stage):
		for name in names:
			rel = os.path.relpath(os.path.join(folder, name), stage)
			if len(rel) > len(longest):
				longest = rel
	return longest


# --------------------------------------------------------------------------------------------------- 4. compile

def find_iscc():
	for base in (os.environ.get('LOCALAPPDATA', ''), os.environ.get('ProgramFiles(x86)', ''),
	             os.environ.get('ProgramFiles', '')):
		path = os.path.join(base, 'Programs' if base == os.environ.get('LOCALAPPDATA') else '', 'Inno Setup 6',
		                 'ISCC.exe')
		if base and os.path.exists(path):
			return path
	raise BuildError('Inno Setup 6 (ISCC.exe) not found')


def compile_setup(stage, output_dir, version, env):
	os.makedirs(output_dir, exist_ok=True)
	iscc = find_iscc()
	_run_checked([iscc, '/Q', f'/DAppVersion={version}', f'/DStageDir={stage}', f'/DOutputDir={output_dir}',
	              f'/DLongestRel={chars_needed_below(stage)}', os.path.join(INSTALLER_DIR, 'FFTCalculator.iss')], env=env)
	exe = os.path.join(output_dir, f'FFTCalculator-Setup-{version}.exe')
	if not os.path.exists(exe):
		raise BuildError(f'ISCC ran but {exe} is not there')
	return exe


# --------------------------------------------------------------------------------------------------- main

def main(argv=None):
	if os.name != 'nt':
		sys.exit('Run this with a Windows Python (Inno Setup and the signature check are Windows tools).')
	default_venv = os.path.join(os.path.dirname(REPO_DIR), '.venv', 'Lib', 'site-packages')
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument('--version', default=datetime.date.today().strftime('%Y.%m.%d'))
	import make
	parser.add_argument('--downloads', default=make.DOWNLOADS)
	parser.add_argument('--build', default=make.BUILD_ROOT)
	parser.add_argument('--compare-venv', default=default_venv if os.path.isdir(default_venv) else '',
	                help="a venv's site-packages to compare every package file with ('' to skip)")
	parser.add_argument('--no-compile', action='store_true', help='stage and check only')
	args = parser.parse_args(argv)
	if not re.fullmatch(r'\d+(\.\d+){1,3}', args.version):
		sys.exit(f'--version {args.version!r}: digits and dots, e.g. 2026.11.25')

	stage = os.path.normpath(os.path.join(args.build, 'stage'))
	# program\ is what an install never changes (an upgrade replaces it whole); the main folder above it holds what
	# does.
	program = os.path.join(stage, 'program')
	python_dir, app_dir = os.path.join(program, 'python'), os.path.join(program, 'app')
	env = _build_env(os.path.join(args.build, 'tmp'))
	lock_path = os.path.join(INSTALLER_DIR, 'requirements.lock.txt')
	lock = read_lock_entries(lock_path)
	report = {'version': args.version, 'started': datetime.datetime.now().isoformat(timespec='seconds'),
	          'python': PYTHON_VERSION, 'packages': len(lock)}
	try:
		if os.path.isdir(stage):
			shutil.rmtree(stage)
		log('1. runtime')
		python_exe = stage_runtime(fetch_runtime(os.path.join(args.downloads, 'python')), python_dir)
		log('2. packages')
		report['pip_check'] = install_packages(python_exe, lock_path, os.path.join(args.downloads, 'wheels'), env)
		site = os.path.join(python_dir, 'Lib', 'site-packages')
		report['hand_edited'] = copy_hand_edited(site, args.compare_venv)
		report['scripts_removed'] = drop_pip_launchers(python_dir)
		write_shipped_pth(python_dir)
		if args.compare_venv:
			files, problems, noted = compare_with_venv(site, args.compare_venv, lock)
			report['venv_compare'] = {'venv': args.compare_venv, 'files': files, 'differ': problems, 'noted': noted}
			if problems:
				raise BuildError('package files differ from the venv:\n' + '\n'.join(problems[:40]))
		log('2b. trim')
		report['trim'] = trim_stage(python_dir)
		log('3. app')
		files = app_files()
		stage_app(app_dir, files)
		for name in ('FFTCalculator.pyw',):
			shutil.copy2(os.path.join(INSTALLER_DIR, 'payload', name), os.path.join(program, name))
		os.makedirs(os.path.join(program, 'setup'), exist_ok=True)
		shutil.copy2(os.path.join(INSTALLER_DIR, 'payload', 'write_settings.py'), os.path.join(program, 'setup'))
		# The repo's README, installed into the main folder when its box is ticked.
		shutil.copy2(os.path.join(REPO_DIR, 'README.md'), os.path.join(stage, 'README.md'))
		report['app_files'] = files
		log(f'  {len(files)} app files: ' + ', '.join(files))
		report['imports'] = smoke_import(python_exe, stage, env)
		check_isolation(python_exe, env)
		checked, from_system, missing, optional = dll_audit(python_dir)
		report['dll_audit'] = {'binaries': checked, 'from_system32': from_system, 'missing': missing,
		                       'optional_unresolved': optional}
		if missing:
			raise BuildError(f'DLLs no fresh Windows would have: {json.dumps(missing, indent=1)}')
		report['long_bytecode_removed'] = drop_long_bytecode(stage)
		longest = longest_file_path(stage)
		report['longest_path'] = {'relative': longest, 'with_default_prefix': DEFAULT_INSTALL_DIR_CHARS + len(longest),
		                          'need': chars_needed_below(stage)}
		if DEFAULT_INSTALL_DIR_CHARS + chars_needed_below(stage) >= 260:
			raise BuildError(f'{longest} would pass 260 characters under the default install folder')
		if not args.no_compile:
			log('4. compile')
			exe = compile_setup(stage, os.path.join(args.build, 'output'), args.version, env)
			with open(exe, 'rb') as fh:
				digest = hashlib.file_digest(fh, 'sha256').hexdigest()
			report['setup'] = {'path': exe, 'bytes': os.path.getsize(exe), 'sha256': digest}
			log(f'  {exe} ({os.path.getsize(exe) / 1e6:.1f} MB)')
		report['ok'] = True
	except BuildError as exc:
		report['ok'], report['error'] = False, str(exc)
		log(f'BUILD FAILED: {exc}')
	finally:
		report['finished'] = datetime.datetime.now().isoformat(timespec='seconds')
		os.makedirs(args.build, exist_ok=True)
		with open(os.path.join(args.build, 'build_report.json'), 'w', encoding='utf-8') as fh:
			json.dump(report, fh, indent=1)
	return 0 if report['ok'] else 1


if __name__ == '__main__':
	sys.exit(main())
