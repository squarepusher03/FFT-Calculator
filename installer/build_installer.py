"""Builds PlasmaCoop-Setup-<version>.exe: an offline, per-user Windows installer of the event window.

  <venv>\\Scripts\\python.exe -I installer\\build_installer.py [--version 2026.11.25] [--no-compile] [--compare-venv DIR]

Windows only (Inno Setup's compiler and the Authenticode check). Standard library only. Steps, each one checked:

  1. runtime   python.org's own Python 3.12.10 build (the NuGet package "python", published by the Python Software
               Foundation), checked against NuGet's SHA-512, unpacked to <build>/stage/python. python.exe must carry a
               valid Authenticode signature of the Python Software Foundation. A python312._pth file makes it ignore
               the PC's PYTHONPATH/PYTHONHOME and puts the app folder on sys.path.
  2. packages  every wheel of requirements.lock.txt (binary only, never an sdist build), installed with --no-deps
               into the staged runtime; 'pip check' must pass. With --compare-venv (default: Graham's venv when it is
               there), every package file must have the same sha256 as that venv's copy.
  3. app       the files the app imports (an ast scan from event_ui.py, output_explorer.py and post_verify.py, which
               the window starts as processes of their own), copied from the repo; then imported by the staged
               runtime; then every DLL that any .pyd/.dll needs must resolve inside the runtime or in System32.
  4. compile   installer/PlasmaCoop.iss with Inno Setup 6's ISCC.exe.

Files Graham edited by hand in third-party packages (HAND_EDITED: spacepy/__init__.py) are copied from his venv.
Usually run through the repo's Makefile: make installer (make help lists the rest).

Downloads go to <CDF folder>/_installer_downloads (kept and reused: a second build downloads nothing); staging, the
report and the Setup exe go to <data>/installer_build, beside the CDF folder the app's settings name (make.py:
E:/PlasmaCoop/... on Graham's PC, no drive written here). Both are options.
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

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

PY_VERSION = '3.12.10'
PY_NUPKG_URL = f'https://api.nuget.org/v3-flatcontainer/python/{PY_VERSION}/python.{PY_VERSION}.nupkg'
# NuGet's catalog entry for the package (packageHash, SHA512, base64), read 2026-11-25 from
# https://api.nuget.org/v3/catalog0/data/2025.04.08.14.01.15/python.3.12.10.json
PY_NUPKG_SHA512 = 'u9pNz2iKlCEbYtUJaKkbOPMF0LjR7NkCafdKhvigpPzrt8oWKgdTpHaR6z3wyWQAm9PYGUxv0Zr66NX9AeHMDw=='
PY_SIGNER = 'Python Software Foundation'

# The scripts the app runs as programs: the window, and the two it starts as processes of their own
# (event_window: output_explorer.py; post_verify.Session: post_verify.py run <job>).
ENTRY_SCRIPTS = ('event_ui.py', 'output_explorer.py', 'post_verify.py')
SMOKE_IMPORTS = ('event_window', 'output_explorer', 'post_verify', 'event_export', 'event_images', 'preproc_archive',
                 'cdaweb', 'acquisition', 'post_verify_method', 'post_verify_fetch', 'PyQt5.QtWidgets',
                 'matplotlib.pyplot', 'matplotlib.backends.backend_qtagg', 'scipy.signal', 'pandas', 'requests',
                 'cdf_file',          # the CDF reader since 2026-12-14 (cdflib: any path, CJK included)
                 'sdc')               # the SDC without pyspedas (2026-12-16)

# The longest path an install may create stays under Windows' 260: the default folder is Windows' per-user programs
# folder, <drive>:\Users\<name>\AppData\Local\Programs\THEMIS-FFT-CALCULATOR\ (the user name: 20 allowed). Only its
# length matters here; the drive is whatever Windows uses.
FOLDER = 'THEMIS-FFT-CALCULATOR'
DEFAULT_PREFIX_LEN = len('X:\\Users\\') + 20 + len(f'\\AppData\\Local\\Programs\\{FOLDER}\\')

# DLLs Windows itself provides (a fresh Windows 10/11 has them in System32). Anything else an extension module
# needs must be inside the runtime.
_API_SET = re.compile(r'^(api|ext)-ms-', re.I)
# The Visual C++ runtime is in System32 only where some program installed the redistributable, so it never counts as
# found there: a binary needing it must find it inside the runtime (python.exe's own vcruntime140*.dll, a wheel's
# .libs folder).
_VC_REDIST = re.compile(r'^(msvcp|vcruntime|concrt|vcomp|vccorlib|msvcr)\d', re.I)
# Binaries whose missing dependencies cannot matter, reported but not failed:
#  - Qt plugins and QML modules for Qt parts the PyQt5-Qt5 wheel does not ship (3D, WebEngine, the PostgreSQL SQL
#    driver, QML multimedia). Qt loads a plugin only when that feature is used; a QtWidgets app never does.
#  - tables/libblosc2.dll: PyTables tries it, fails on its missing compressors, and loads the self-contained copy in
#    tables.libs instead ('tables' is in SMOKE_IMPORTS to prove it).
_OPTIONAL = re.compile(r'(PyQt5\\Qt5\\(plugins\\(geometryloaders|renderers|sceneparsers|sqldrivers|webview)|qml)\\'
                       r'|site-packages\\tables\\libblosc2\.dll$)', re.I)


def log(*a):
	print(*a, flush=True)


class BuildError(RuntimeError):
	pass


def _run(cmd, **kw):
	log('  $ ' + ' '.join(cmd))
	got = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', **kw)
	if got.returncode:
		raise BuildError(f'{cmd[0]} exited {got.returncode}:\n{got.stdout[-4000:]}\n{got.stderr[-4000:]}')
	return got.stdout


def _env(temp):
	"""The environment build commands run in: temporary files in the build folder, no PYTHON* variables, no pip config."""
	env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('PYTHON', 'PIP_'))}
	os.makedirs(temp, exist_ok=True)
	env.update(TEMP=temp, TMP=temp, PIP_DISABLE_PIP_VERSION_CHECK='1', PIP_NO_INPUT='1', PYTHONIOENCODING='utf-8',
	           PYTHONUTF8='1')
	return env


# --------------------------------------------------------------------------------------------------- 1. runtime

def fetch_runtime(downloads):
	os.makedirs(downloads, exist_ok=True)
	dest = os.path.join(downloads, f'python.{PY_VERSION}.nupkg')
	if not os.path.exists(dest):
		log(f'  downloading {PY_NUPKG_URL}')
		part = dest + '.part'
		with urllib.request.urlopen(PY_NUPKG_URL, timeout=300) as r, open(part, 'wb') as fh:
			shutil.copyfileobj(r, fh, 1 << 20)
		os.replace(part, dest)
	with open(dest, 'rb') as fh:
		got = base64.b64encode(hashlib.sha512(fh.read()).digest()).decode()
	if got != PY_NUPKG_SHA512:
		raise BuildError(f'{dest}: SHA-512 {got} is not NuGet\'s {PY_NUPKG_SHA512}')
	log(f'  {os.path.basename(dest)}: SHA-512 matches NuGet\'s catalog')
	return dest


def authenticode(path):
	"""(status, signer subject) of a file's Authenticode signature, from Windows itself."""
	ps = ('$s = Get-AuthenticodeSignature -LiteralPath $env:SIGNED_FILE; '
	      '"$($s.Status)|$($s.SignerCertificate.Subject)"')
	out = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', ps], capture_output=True,
	                     text=True, env=dict(os.environ, SIGNED_FILE=path)).stdout.strip()
	status, _, subject = out.partition('|')
	return status, subject


# The ._pth pip runs under while the build installs the packages (pip needs the site module).
PTH_BUILD = """\
..\\app
python312.zip
DLLs
Lib
import site
"""
# The ._pth that ships: the same folders plus site-packages, and NO 'import site'. With 'import site', Python adds the
# PC user's own site-packages (%APPDATA%\\Python\\Python312\\site-packages, where 'pip install --user' puts packages)
# AHEAD of the app's pinned packages and runs that folder's .pth files: a ._pth sets isolated mode but leaves the user
# site on (check-all, 2026-11-30). The packages ship no .pth file of their own, so site has nothing else to do here.
PTH = """\
..\\app
python312.zip
DLLs
Lib
Lib\\site-packages
"""


def stage_runtime(nupkg, python_dir):
	with zipfile.ZipFile(nupkg) as z:
		for info in z.infolist():
			if not info.filename.startswith('tools/') or info.is_dir():
				continue
			target = os.path.join(python_dir, *info.filename[len('tools/'):].split('/'))
			os.makedirs(os.path.dirname(target), exist_ok=True)
			with z.open(info) as src, open(target, 'wb') as dst:
				shutil.copyfileobj(src, dst, 1 << 20)
	exe = os.path.join(python_dir, 'python.exe')
	status, subject = authenticode(exe)
	if status != 'Valid' or PY_SIGNER not in subject:
		raise BuildError(f'{exe}: Authenticode {status!r} by {subject!r}, not a valid {PY_SIGNER} signature')
	log(f'  python.exe: Authenticode {status}, {subject.split(",")[0]}')
	# A ._pth file beside python.exe: the PC's PYTHONPATH and PYTHONHOME are ignored, and the app folder is on sys.path
	# for every process the app starts (the window, its FFT workers, output_explorer.py and post_verify.py), wherever
	# they were started from. This one is for pip; finalize_pth writes the one that ships.
	with open(os.path.join(python_dir, 'python312._pth'), 'w', newline='\r\n') as fh:
		fh.write(PTH_BUILD)
	return exe


def finalize_pth(python_dir):
	"""After pip: the ._pth that ships (no site module, so no user site-packages). A .pth file in site-packages would
	no longer be read, so there must be none."""
	site = os.path.join(python_dir, 'Lib', 'site-packages')
	pths = [n for n in os.listdir(site) if n.endswith('.pth')]
	if pths:
		raise BuildError(f'site-packages holds .pth files, which the shipped runtime (no site module) would not read: {pths}')
	with open(os.path.join(python_dir, 'python312._pth'), 'w', newline='\r\n') as fh:
		fh.write(PTH)
	log('  python312._pth: no site module (the user\'s own site-packages stays out)')


# --------------------------------------------------------------------------------------------------- 2. packages

def lock_entries(lock):
	out = []
	with open(lock, encoding='utf-8') as fh:
		for line in fh:
			line = line.strip()
			if line and not line.startswith('#'):
				name, _, ver = line.partition('==')
				out.append((name, ver))
	return out


# Pinned versions PyPI has no wheel of: their wheel must already be in the wheels folder (pip download takes it from
# there through --find-links). hapiclient 0.2.6 is source-only; the wheel pip built from it for Graham's venv is in
# pip's cache (AppData/Local/pip/cache/wheels/.../hapiclient-0.2.6-py3-none-any.whl), and copying that is what keeps
# the installed files identical to the venv's (the --compare-venv check proves it). Building it afresh would also do.
SOURCE_ONLY = ('hapiclient-0.2.6-py3-none-any.whl',)


def install_packages(py, lock, wheels, env):
	os.makedirs(wheels, exist_ok=True)
	locked = {_norm(n) for n, _v in lock_entries(lock)}
	absent = [w for w in SOURCE_ONLY if _norm(w.split('-')[0]) in locked and not os.path.exists(os.path.join(wheels, w))]
	if absent:
		raise BuildError(f'put these wheels in {wheels} first (see SOURCE_ONLY in build_installer.py): {absent}')
	# --no-cache-dir: pip's cache sits in the user profile; the build keeps its downloads in its own folder.
	_run([py, '-m', 'pip', '--isolated', 'download', '--no-cache-dir', '--only-binary=:all:', '--no-deps',
	      '--find-links', wheels, '-r', lock, '-d', wheels], env=env)
	_run([py, '-m', 'pip', '--isolated', 'install', '--no-cache-dir', '--no-index', '--find-links', wheels,
	      '--no-deps', '--no-warn-script-location', '-r', lock], env=env)
	out = _run([py, '-m', 'pip', '--isolated', 'check'], env=env)
	log('  pip check: ' + out.strip())
	return out.strip()


# Third-party source files Graham edited by hand in his venv. The build ships HIS file: it is copied from the venv
# over the wheel's copy (they are plain .py source, which Python reads as it is; nothing to compile).
#   spacepy/__init__.py (0.7.0), _write_defaults: spacepy PR #855 (github.com/spacepy/spacepy/pull/855), applied by
#   hand on 2026-12-01 to the wheel's file. It replaces the one-line default of 2026-04-15 (nextsec = len(rclines)),
#   which stopped the UnboundLocalError but left the corruption: the file lost its [spacepy] header on first import
#   and user settings were wiped. Checked by _wsl_scratch/spacepy_rc_fix_check_venv.py (it pins the file's sha256).
# A file listed here that no longer differs from the wheel stops the build (the edit is gone from the venv; a fresh
# venv would otherwise ship the unfixed file without a word). A package file that differs from the venv but is NOT
# listed here stops it too (see compare_with_venv).
HAND_EDITED = ('spacepy/__init__.py',)


def copy_hand_edited(site, venv_site):
	"""Copy each HAND_EDITED file from the venv into the staged site-packages; drop the bytecode pip compiled from
	the wheel's copy, so only Graham's source ships. Returns what the report records about each file."""
	import difflib
	if not venv_site:
		raise BuildError(f'HAND_EDITED files come from the venv, but no venv was given (--compare-venv)')
	done = []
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
			mine = fh.readlines()
		changed = sum(1 for d in difflib.ndiff(wheel_lines, mine) if d[:1] in '+-')
		wheel_sha = _file_sha256(dst)
		shutil.copy2(src, dst)
		cache = os.path.join(os.path.dirname(dst), '__pycache__')
		stem = os.path.splitext(os.path.basename(dst))[0] + '.'
		dropped = [n for n in (os.listdir(cache) if os.path.isdir(cache) else ()) if n.startswith(stem) and n.endswith('.pyc')]
		for n in dropped:
			os.remove(os.path.join(cache, n))
		entry = {'file': rel, 'sha256': _file_sha256(dst), 'wheel_sha256': wheel_sha, 'lines_changed': changed,
		         'bytecode_dropped': dropped}
		done.append(entry)
		if not changed:
			raise BuildError(f'{rel}: the venv\'s file is the same as the wheel\'s, so the hand edit is gone from the '
			                 f'venv. Put it back, or remove {rel} from HAND_EDITED to ship the wheel\'s file.')
		log(f'  {rel}: Graham\'s file from the venv ({changed} line(s) differ from the wheel)')
	return done


def drop_scripts(python_dir):
	"""pip's Scripts/*.exe launchers carry the absolute path of the python.exe that installed them -- the staging
	folder's -- so on an installed PC they point nowhere. The app never uses them; 'python -m <tool>' still works."""
	scripts = os.path.join(python_dir, 'Scripts')
	n = len(os.listdir(scripts)) if os.path.isdir(scripts) else 0
	if n:
		shutil.rmtree(scripts)
	log(f'  removed {n} pip launcher scripts (they point at the staging folder)')
	return n


def _norm(name):
	return re.sub(r'[-_.]+', '-', name).lower()


def _records(site):
	"""{normalised dist name: {relative path: sha256 record}} from every RECORD under a site-packages folder."""
	out = {}
	for entry in os.listdir(site):
		if not entry.endswith('.dist-info'):
			continue
		meta = os.path.join(site, entry, 'METADATA')
		name = None
		with open(meta, encoding='utf-8', errors='replace') as fh:
			for line in fh:
				if line.startswith('Name:'):
					name = _norm(line.split(':', 1)[1].strip())
					break
		rec = {}
		with open(os.path.join(site, entry, 'RECORD'), encoding='utf-8', errors='replace') as fh:
			for line in fh:
				parts = line.rstrip('\n').rsplit(',', 2)
				if len(parts) == 3 and parts[1]:
					rec[parts[0].replace('\\', '/')] = parts[1]
		out[name] = rec
	return out


def _file_sha256(path):
	h = hashlib.sha256()
	with open(path, 'rb') as fh:
		for block in iter(lambda: fh.read(1 << 20), b''):
			h.update(block)
	return 'sha256=' + base64.urlsafe_b64encode(h.digest()).rstrip(b'=').decode()


def compare_with_venv(site, venv_site, lock):
	"""Every package file of the lock, staged vs the venv: the same sha256, both read from disk. Left out: compiled
	bytecode, the .dist-info folders, and ../../Scripts (made at install time with the interpreter's own path).
	A file whose bytes are the same in both but not what its RECORD says is noted, not counted: two packages ship it
	(tests/__init__.py) or Graham edited it by hand (HAND_EDITED)."""
	staged, venv = _records(site), _records(venv_site)
	problems, noted, files = [], [], 0
	for name, _ver in lock:
		key = _norm(name)
		if key not in staged or key not in venv:
			problems.append(f'{name}: missing ({"staged" if key not in staged else "venv"})')
			continue
		for rel, digest in staged[key].items():
			if rel.endswith('.pyc') or '.dist-info/' in rel or rel.startswith('../'):
				continue
			a = _file_sha256(os.path.join(site, rel))
			b_path = os.path.join(venv_site, rel)
			b = _file_sha256(b_path) if os.path.exists(b_path) else None
			files += 1
			if a != b:
				problems.append(f'{name}: {rel} differs (staged {a}, venv {b}); if the venv file was edited on '
				                f'purpose, add it to HAND_EDITED')
			elif a != digest:
				noted.append(f'{name}: {rel} is the same in both but not what RECORD says')
	log(f'  {files} package files compared with the venv: {len(problems)} differ, {len(noted)} noted')
	return files, problems, noted


# --------------------------------------------------------------------------------------------------- 2b. trim

# What the window never loads, taken out of the staged runtime once the venv comparison has passed (Graham, 2026-12-16:
# "an install should not take 10 minutes here, the binary should be small and there shouldn't be that many libraries
# required"). A Setup's time is its file count: Setup 2026.12.14 wrote 24,486 files at about 59 a second in the win11
# VM, 413 of its 421 s (Defender scans each new file), and 6,304 of them were packages' own test suites. The smoke
# imports, the isolation probe and the DLL audit run after the trim, on what ships, and so do the installer checks.
TRIM_RUNTIME = ('include', 'libs')          # C headers and import libraries: only for building extensions
TRIM_SITE = ('pip',)                        # the runtime's own pip: the build used it; nothing installed runs it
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


def _qt_drop(rel, is_dir):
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
	gone = {'tests': 0, 'stubs': 0, 'qt': 0, 'pip': 0, 'runtime': 0}
	removed_bytes = 0

	def drop(path, kind):
		nonlocal removed_bytes
		if os.path.isdir(path):
			for d, _s, names in os.walk(path):
				for n in names:
					removed_bytes += os.path.getsize(os.path.join(d, n))
					gone[kind] += 1
			shutil.rmtree(path)
		elif os.path.exists(path):
			removed_bytes += os.path.getsize(path)
			gone[kind] += 1
			os.remove(path)

	for name in TRIM_RUNTIME:
		drop(os.path.join(python_dir, name), 'runtime')
	for entry in os.listdir(site):
		if entry in TRIM_SITE or any(entry.lower().startswith(n + '-') and entry.endswith('.dist-info') for n in TRIM_SITE):
			drop(os.path.join(site, entry), 'pip')
	for d, subdirs, names in os.walk(site, topdown=True):
		rel_d = os.path.relpath(d, site).replace(os.sep, '/')
		for s in list(subdirs):
			rel = s if rel_d == '.' else f'{rel_d}/{s}'
			if s in ('tests', 'test') and rel_d != '.':
				drop(os.path.join(d, s), 'tests')
				subdirs.remove(s)
			elif _qt_drop(rel, True):
				drop(os.path.join(d, s), 'qt')
				subdirs.remove(s)
		for n in names:
			rel = n if rel_d == '.' else f'{rel_d}/{n}'
			if _qt_drop(rel, False):
				drop(os.path.join(d, n), 'qt')
			elif n.endswith('.pyi'):
				drop(os.path.join(d, n), 'stubs')
	left = sum(len(names) for _d, _s, names in os.walk(python_dir))
	log(f'  trimmed: {gone} files ({removed_bytes / 1e6:.0f} MB); {left} files left in the runtime')
	return {'removed': gone, 'removed_mb': round(removed_bytes / 1e6, 1), 'runtime_files_left': left}


# --------------------------------------------------------------------------------------------------- 3. app

def _resolve(name):
	"""The repo file a dotted module name is, or None when it is not the repo's (stdlib, a package, a name that is
	an attribute rather than a module). A folder without __init__.py is a namespace package (src/)."""
	base = os.path.join(REPO, *name.split('.'))
	if os.path.isfile(base + '.py'):
		return base + '.py'
	if os.path.isfile(os.path.join(base, '__init__.py')):
		return os.path.join(base, '__init__.py')
	if os.path.isdir(base) and name.split('.')[0] not in ('tests', '_wsl_scratch'):
		return base                                        # namespace package: a folder, no file of its own
	return None


def _imports(path, module):
	"""Every module name a file imports, at the top or inside a function, relative imports made absolute; for
	'from a import b' both 'a' and 'a.b' (b may be a module)."""
	with open(path, encoding='utf-8') as fh:
		tree = ast.parse(fh.read(), path)
	package = module if path.endswith('__init__.py') else module.rpartition('.')[0]
	names = []
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			names.extend(a.name for a in node.names)
		elif isinstance(node, ast.ImportFrom):
			if node.level:
				parts = package.split('.') if package else []
				parts = parts[:len(parts) - (node.level - 1)] if node.level > 1 else parts
				base = '.'.join(parts + ([node.module] if node.module else []))
			else:
				base = node.module
			if base:
				names.append(base)
				names.extend(f'{base}.{a.name}' for a in node.names if a.name != '*')
	return names


def app_files():
	"""Repo-relative paths of every repo module the entry scripts import, directly or through each other, at the
	top or inside a function (an ast scan of the repo's own files; third-party packages ship whole)."""
	rel, seen = set(), set()
	todo = [(os.path.join(REPO, s), os.path.splitext(s)[0]) for s in ENTRY_SCRIPTS]
	while todo:
		path, module = todo.pop()
		if path in seen:
			continue
		seen.add(path)
		if os.path.isfile(path):
			rel.add(os.path.relpath(path, REPO).replace('\\', '/'))
			for name in _imports(path, module):
				parts = name.split('.')
				for i in range(1, len(parts) + 1):            # every package on the way, and the module itself
					found = _resolve('.'.join(parts[:i]))
					if found:
						todo.append((found, '.'.join(parts[:i])))
	bad = sorted(r for r in rel if r.startswith(('tests/', '_wsl_scratch/')))
	if bad:
		raise BuildError(f'the app imports test/scratch files: {bad}')
	return sorted(rel)


def stage_app(app_dir, files):
	for rel in files:
		dst = os.path.join(app_dir, *rel.split('/'))
		os.makedirs(os.path.dirname(dst), exist_ok=True)
		shutil.copy2(os.path.join(REPO, *rel.split('/')), dst)


def smoke_import(py, stage, env):
	cfg = os.path.join(env['TEMP'], 'smoke_settings.json')
	with open(cfg, 'w') as fh:
		json.dump({'data_root': env['TEMP'].replace('\\', '/') + '/smoke_root'}, fh)
	code = ('import sys; ' + '; '.join(f'import {m}' for m in SMOKE_IMPORTS) +
	        '; import data_paths; print(sys.version.split()[0], data_paths.DATA_ROOT, sys.path[0])')
	out = _run([py, '-c', code], cwd=os.path.join(stage, 'program'), env=dict(env, PLASMACOOP_CONFIG=cfg, MPLBACKEND='Agg',
	                                                 QT_QPA_PLATFORM='offscreen'))
	log('  imports ok: ' + out.strip())
	return out.strip()


def isolation_probe(py, env):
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
	nowhere = next(f'{d}:' for d in reversed(string.ascii_uppercase[3:]) if not os.path.exists(f'{d}:\\'))
	bogus = dict(env, PYTHONPATH=nowhere + '\\nonexistent\\pythonpath', PYTHONHOME=nowhere + '\\nonexistent\\home', APPDATA=fake)
	code = ('import sys, json, importlib.util; import site; '
	        'print(json.dumps([[p for p in sys.path if "nonexistent" in p or "fake_profile" in p], '
	        'importlib.util.find_spec("planted_user_module") is not None, sys.flags.no_site]))')
	leaked, planted, no_site = json.loads(_run([py, '-B', '-c', code], env=bogus).strip())
	if leaked or planted or os.path.exists(marker):
		raise BuildError(f'the runtime sees outside paths: sys.path {leaked}, the user-site module importable: {planted}, '
		                 f'the user-site .pth ran: {os.path.exists(marker)}')
	log(f'  PYTHONPATH/PYTHONHOME ignored; the user\'s own site-packages ignored (no_site={no_site})')


def _pe_imports(path):
	"""Names of the DLLs a PE file imports (normal and delay-load import tables)."""
	with open(path, 'rb') as fh:
		data = fh.read()
	if data[:2] != b'MZ':
		return []
	pe = struct.unpack_from('<I', data, 0x3C)[0]
	if data[pe:pe + 4] != b'PE\0\0':
		return []
	nsec = struct.unpack_from('<H', data, pe + 6)[0]
	opt_size = struct.unpack_from('<H', data, pe + 20)[0]
	opt = pe + 24
	magic = struct.unpack_from('<H', data, opt)[0]
	dd = opt + (112 if magic == 0x20B else 96)
	sections = []
	for i in range(nsec):
		s = opt + opt_size + 40 * i
		vsize, va, rsize, rptr = struct.unpack_from('<IIII', data, s + 8)
		sections.append((va, max(vsize, rsize), rptr))

	def off(rva):
		for va, size, rptr in sections:
			if va <= rva < va + size:
				return rva - va + rptr
		return None

	def cstr(o):
		return data[o:data.index(b'\0', o)].decode('ascii', 'replace')

	names = []
	imp_rva = struct.unpack_from('<I', data, dd + 8)[0]          # directory 1: imports, 20-byte descriptors
	o = off(imp_rva) if imp_rva else None
	while o is not None and o + 20 <= len(data):
		name_rva = struct.unpack_from('<I', data, o + 12)[0]
		if not name_rva:
			break
		no = off(name_rva)
		if no is not None:
			names.append(cstr(no))
		o += 20
	dl_rva = struct.unpack_from('<I', data, dd + 13 * 8)[0]      # directory 13: delay imports, 32-byte descriptors
	o = off(dl_rva) if dl_rva else None
	while o is not None and o + 32 <= len(data):
		name_rva = struct.unpack_from('<I', data, o + 4)[0]
		if not name_rva:
			break
		no = off(name_rva)
		if no is not None:
			names.append(cstr(no))
		o += 32
	return names


def dll_audit(python_dir):
	"""Every DLL a .pyd/.dll in the runtime imports must be found: beside it, in a .libs/bin folder of the runtime
	(delvewheel and Qt add those to the search path), beside python.exe, or in System32 / an API set. Missing ones are
	what a fresh PC without the Visual C++ redistributable would fail on."""
	system32 = os.path.join(os.environ.get('SystemRoot') or os.environ.get('windir', ''), 'System32')
	# Folders a dependency is searched in besides the binary's own: python.exe's folder, DLLs, the '<pkg>.libs'
	# folders delvewheel adds with os.add_dll_directory, and Qt's bin folder, which PyQt5 adds the same way.
	searched = set()
	for d, _s, names in os.walk(python_dir):
		if d == python_dir or d == os.path.join(python_dir, 'DLLs') or d.endswith('.libs') \
				or d.replace('\\', '/').endswith('PyQt5/Qt5/bin'):
			searched.update(n.lower() for n in names)
	missing, optional, from_system = {}, {}, {}
	checked = 0
	for d, _s, names in os.walk(python_dir):
		here = {n.lower() for n in names}
		for n in names:
			if not n.lower().endswith(('.pyd', '.dll')):
				continue
			checked += 1
			for dep in _pe_imports(os.path.join(d, n)):
				low = dep.lower()
				if _API_SET.match(low) or low in here or low in searched:
					continue
				if not _VC_REDIST.match(low) and os.path.exists(os.path.join(system32, dep)):
					from_system.setdefault(low, 0)
					from_system[low] += 1
					continue
				user = os.path.relpath(os.path.join(d, n), python_dir)
				(optional if _OPTIONAL.search(user) else missing).setdefault(low, []).append(user)
	log(f'  DLL audit: {checked} binaries, {len(from_system)} OS DLLs from System32, {len(missing)} missing, '
	    f'{len(optional)} unresolved for optional Qt plugins / the spare libblosc2')
	return checked, from_system, missing, optional


def drop_long_bytecode(stage):
	"""Remove each compiled .pyc whose path is longer than the stage's longest other file, so bytecode never sets the
	program folder's length cap (258 - the longest path; Graham, 2026-12-08: "Fix the path length issue as good as
	you can"). Build 18: 40 such files (21 astropy, 18 pyspedas, 1 scipy), the longest 147 characters against 125 for
	everything else, so the cap goes from 112 to 134. Python reads the .py beside each instead: it compiles it in
	memory, and writes the .pyc itself where the path allows (Windows refuses a longer one, which Python ignores).
	Returns the removed paths, relative to the stage."""
	files = []
	for d, _s, names in os.walk(stage):
		for n in names:
			files.append(os.path.relpath(os.path.join(d, n), stage))
	limit = max(len(r) for r in files if not r.endswith('.pyc'))
	dropped = sorted(r for r in files if r.endswith('.pyc') and len(r) > limit)
	for r in dropped:
		os.remove(os.path.join(stage, r))
	# A __pycache__ folder left empty would still be made by Setup (createallsubdirs), and it is among the deepest
	# folders: at the cap, Setup could not create one (Error 206, 2026-12-08).
	emptied = sorted({os.path.dirname(r) for r in dropped if not os.listdir(os.path.join(stage, os.path.dirname(r)))})
	for d in emptied:
		os.rmdir(os.path.join(stage, d))
	log(f'  removed {len(dropped)} .pyc longer than the longest other file ({limit} characters), '
	    f'and {len(emptied)} __pycache__ folder(s) that left empty')
	return dropped


# Windows makes a folder only when its path leaves room for an 8.3 file name in it: under 248 characters, 12 fewer
# than a file's 260 (Setup, 2026-12-08: a 248-character folder failed with Error 206 while 259-character files went in).
DIR_MARGIN = 12


def path_need(stage):
	"""The characters the stage needs below the program folder: its longest file, or its longest folder plus
	DIR_MARGIN when that is more. The Setup's folder cap is 258 minus this (the backslash between)."""
	need = 0
	for d, subdirs, names in os.walk(stage):
		for n in names:
			need = max(need, len(os.path.relpath(os.path.join(d, n), stage)))
		for n in subdirs:
			need = max(need, len(os.path.relpath(os.path.join(d, n), stage)) + DIR_MARGIN)
	return need


def longest_path(stage):
	longest = ''
	for d, _s, names in os.walk(stage):
		for n in names:
			rel = os.path.relpath(os.path.join(d, n), stage)
			if len(rel) > len(longest):
				longest = rel
	return longest


# --------------------------------------------------------------------------------------------------- 4. compile

def find_iscc():
	for base in (os.environ.get('LOCALAPPDATA', ''), os.environ.get('ProgramFiles(x86)', ''),
	             os.environ.get('ProgramFiles', '')):
		p = os.path.join(base, 'Programs' if base == os.environ.get('LOCALAPPDATA') else '', 'Inno Setup 6',
		                 'ISCC.exe')
		if base and os.path.exists(p):
			return p
	raise BuildError('Inno Setup 6 (ISCC.exe) not found')


def compile_setup(stage, output, version, env):
	os.makedirs(output, exist_ok=True)
	iscc = find_iscc()
	_run([iscc, '/Q', f'/DAppVersion={version}', f'/DStageDir={stage}', f'/DOutputDir={output}',
	      f'/DLongestRel={path_need(stage)}',
	      os.path.join(HERE, 'PlasmaCoop.iss')], env=env)
	exe = os.path.join(output, f'PlasmaCoop-Setup-{version}.exe')
	if not os.path.exists(exe):
		raise BuildError(f'ISCC ran but {exe} is not there')
	return exe


# --------------------------------------------------------------------------------------------------- main

def main(argv=None):
	if os.name != 'nt':
		sys.exit('Run this with a Windows Python (Inno Setup and the signature check are Windows tools).')
	default_venv = os.path.join(os.path.dirname(REPO), '.venv', 'Lib', 'site-packages')
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument('--version', default=datetime.date.today().strftime('%Y.%m.%d'))
	import make
	ap.add_argument('--downloads', default=make.DOWNLOADS)
	ap.add_argument('--build', default=make.BUILD_ROOT)
	ap.add_argument('--compare-venv', default=default_venv if os.path.isdir(default_venv) else '',
	                help="a venv's site-packages to compare every package file with ('' to skip)")
	ap.add_argument('--no-compile', action='store_true', help='stage and check only')
	args = ap.parse_args(argv)
	if not re.fullmatch(r'\d+(\.\d+){1,3}', args.version):
		sys.exit(f'--version {args.version!r}: digits and dots, e.g. 2026.11.25')

	stage = os.path.normpath(os.path.join(args.build, 'stage'))
	# program\ is what an install never changes (an upgrade replaces it whole); the main folder above it holds what does.
	program = os.path.join(stage, 'program')
	python_dir, app_dir = os.path.join(program, 'python'), os.path.join(program, 'app')
	env = _env(os.path.join(args.build, 'tmp'))
	lock_path = os.path.join(HERE, 'requirements.lock.txt')
	lock = lock_entries(lock_path)
	report = {'version': args.version, 'started': datetime.datetime.now().isoformat(timespec='seconds'),
	          'python': PY_VERSION, 'packages': len(lock)}
	try:
		if os.path.isdir(stage):
			shutil.rmtree(stage)
		log('1. runtime')
		py = stage_runtime(fetch_runtime(os.path.join(args.downloads, 'python')), python_dir)
		log('2. packages')
		report['pip_check'] = install_packages(py, lock_path, os.path.join(args.downloads, 'wheels'), env)
		site = os.path.join(python_dir, 'Lib', 'site-packages')
		report['hand_edited'] = copy_hand_edited(site, args.compare_venv)
		report['scripts_removed'] = drop_scripts(python_dir)
		finalize_pth(python_dir)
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
		for name in ('PlasmaCoop.pyw',):
			shutil.copy2(os.path.join(HERE, 'payload', name), os.path.join(program, name))
		os.makedirs(os.path.join(program, 'setup'), exist_ok=True)
		shutil.copy2(os.path.join(HERE, 'payload', 'write_settings.py'), os.path.join(program, 'setup'))
		# The repo's README, installed into the main folder when its box is ticked (Graham, 2026-11-30).
		shutil.copy2(os.path.join(REPO, 'README.md'), os.path.join(stage, 'README.md'))
		report['app_files'] = files
		log(f'  {len(files)} app files: ' + ', '.join(files))
		report['imports'] = smoke_import(py, stage, env)
		isolation_probe(py, env)
		checked, from_system, missing, optional = dll_audit(python_dir)
		report['dll_audit'] = {'binaries': checked, 'from_system32': from_system, 'missing': missing,
		                       'optional_unresolved': optional}
		if missing:
			raise BuildError(f'DLLs no fresh Windows would have: {json.dumps(missing, indent=1)}')
		report['long_bytecode_removed'] = drop_long_bytecode(stage)
		longest = longest_path(stage)
		report['longest_path'] = {'relative': longest, 'with_default_prefix': DEFAULT_PREFIX_LEN + len(longest),
		                          'need': path_need(stage)}
		if DEFAULT_PREFIX_LEN + path_need(stage) >= 260:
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
