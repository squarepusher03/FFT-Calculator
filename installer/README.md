# FFTCalculator installer

`FFTCalculator-Setup-<version>.exe` installs the event window on any 64-bit Windows 10/11 PC. It needs no Python, no
internet and no admin rights. It carries its own Python and every package, at the exact versions the development
venv runs.

## The commands

From the repo folder in WSL (or Git Bash): `make <target>`. In cmd or PowerShell, where there is no make:
`make.cmd <target>` (`.\make <target>` in PowerShell). Both run `installer/make.py` with the venv's Python
(`../.venv`; another one: `make installer VENV=D:/x/.venv`, or `set VENV=...` for make.cmd).

| Command | What it does |
|---|---|
| `make` | Lists the commands. |
| `make installer` | Builds `<data>/installer_build/output/FFTCalculator-Setup-<yyyy.mm.dd>.exe` (all of "Build" below). `<data>` is the folder above `cdf_dir` in the repo's settings file (`E:/FFTCalculator` on Graham's PC); no drive is written into the tooling. |
| `make install` | Opens the newest Setup's wizard: a first install, or an upgrade of the one you have. |
| `make uninstall` | Runs the installed copy's own uninstaller and waits until it has finished. It asks about the database; No (the default) keeps it. |
| `make check` | Proves the newest Setup end to end in a fresh test folder, then removes it (see below). About 6 minutes. |
| `make check-all` | Every install, upgrade and uninstall case, silently (about 45 minutes; see below). `make check-all VISIBLE=1` adds the cases that put windows on the desktop. |
| `make clean` | Deletes the build's `stage\`, `tmp\` and `tests\` folders. Keeps the Setups in `output\` and the download cache. |

**`make check`** (`installer/checks/lifecycle.py`) runs every step of the 2026-11-25 tests. Each step is recorded in
`installer_build/tests/check_<time>/report.json`, and it exits 0 only if every step passed:
- Setup refuses a database folder on a missing drive, and one inside the program's own files (`program\`).
- A silent install into a path with a space and an `é` gets the right settings, shortcuts and uninstall entry.
- The Start-menu command opens the window "FFT Calculator". The check takes a picture of that window alone, by its
  window handle (`window.png`); the rest of the screen is never read. The picture is a note, not a pass/fail step,
  because on a locked screen or over remote desktop it comes out blank. Then it closes the window, and the app must
  exit 0.
- The launcher's failure path writes its log and exits 1. The message box is replaced, so nothing pops up.
- Five real days run under the installed `pythonw.exe` and give 208 of 208 files identical to the 11-23 baseline
  (skipped on a PC without that baseline).
- A reinstall keeps the settings file.
- The uninstall (silent, so the database stays) leaves the database folder untouched and no process running.

The FFTCalculator window and its desktop icon appear for a few seconds during the run.

The test copy has the same AppId as a real install. It writes `HKCU\Software\FFTCalculator` and the FFTCalculator shortcuts,
and removes them all when it uninstalls. So `make check` won't run while any of these exist for your user:
- an install, which it would take over. Run `make uninstall` first; a test copy left by an interrupted check is named
  as one;
- a leftover `HKCU\Software\FFTCalculator` key;
- a leftover FFTCalculator shortcut.

If a step fails, the test copy is uninstalled anyway.

**`make check-all`** (`installer/checks/matrix.py`, plus `visible.py` for `VISIBLE=1`). Each case starts and ends with
nothing installed, and every outcome is measured on disk, in the registry and among the running processes. The report
is `installer_build/tests/matrix_<time>/report.json`. The cases:
- the Setup file itself: no UAC prompt, its version, a Defender scan, no database or settings inside;
- a fresh install checked file by file (sha256) against what the build staged;
- the app started from its own launcher offscreen, three ways:
  - every module and DLL it loads comes from the install (the Visual C++ runtime too);
  - a planted user site-packages is ignored;
  - its Output explorer button starts the explorer;
- reinstalls: with no options, with a new data folder, over a hand-set `cdf_dir`, a corrupt settings file, a
  read-only one, and settings that cannot be written;
- program and data folders with Greek, CJK and emoji characters, punctuation, `%TEMP%` in the name, and a path one
  character short of, and one over, the length limit. Under the Greek/CJK/emoji folder it also does a real Run of one
  parity day;
- every input Setup must refuse;
- upgrade from the older Setup, the downgrade guard, a second program folder, a Setup killed halfway through a
  reinstall and through a first install, an uninstall killed halfway (twice: Setup again, then the uninstaller
  again, must each recover), and a damaged uninstall log (truncated, header overwritten);
- partial and stale installs, the program folder inside the data folder, and a hostile environment: another Python
  and Qt, a non-ASCII TEMP, and every `PYTHON*` variable above;
- the layout: a folder named otherwise gets THEMIS-FFT-CALCULATOR added (a whole drive too, on a substituted letter);
  the default database is the main folder's `data\`; the README box ticked, unticked and remembered; an uninstall that
  keeps the database (Setup again finds it), and `/DELETEDATABASE` with the database inside the folder and elsewhere
  (the user's own file there stays); the uninstaller's copy of itself gone from the temp folder afterwards;
- the PC's registry and profile folders before and after, and Graham's archive, untouched.

Every refusal has to give its own reason, read from the Setup log. Nothing is meant to appear on screen in the silent part. A watchdog closes any window a test process shows (and
Windows' own "System Error" boxes) within 0.3 s, and records it as a failed step. It also records, without closing
it, any new console or Windows Terminal window: Setup's settings step and the uninstaller's cleanup run hidden console
programs, and on a PC whose default terminal is Windows Terminal those must stay hidden too. The `VISIBLE=1` part covers:
- the wizard page by page (`make install`), its refusals, Back and Cancel, and a Cancel during the copy (rollback);
- the wizard over an installed older version: the folder page shows the installed folder, another folder is refused,
  and the upgrade completes;
- `make uninstall` answered Yes and answered No, and the registered quiet-uninstall command;
- an upgrade and an uninstall while the window is open;
- a truncated Setup, a corrupt `unins000.dat`, and two Setups at once;
- drive roots;
- the real window started from its shortcut in a Greek/CJK/emoji folder.

Leave the PC alone while it runs: clicks or keys go to its windows.

`make uninstall` waits for the uninstall to really finish. Inno's uninstaller hands the work to a copy of itself in
`%TEMP%` (`_unins.tmp`) and exits at once; the copy takes about 40 s. So the wait follows that copy by its process ID,
then requires the uninstall entry and `unins000.exe` to be gone. It never waits by name on `unins000.exe`, which every
Inno-installed app has. Then it reports what is really on disk:
- the folder gone;
- or the files still in it that FFTCalculator did not install: the user's own, or a program still using the folder.

**The folder chosen for the program** (2026-12-16, Graham: "Make the uninstaller delete the folder chosen for install,
ONLY if it was created by the installer"): when it did not exist, Setup notes the top folder it makes
(`HKCU\Software\FFTCalculator` `MadeFolder`), and the uninstaller removes it, and any folder below it on the way to
`THEMIS-FFT-CALCULATOR`, each only once empty. An existing folder is never removed; a kept database or a file of the
user's keeps the folder that holds it. An upgrade keeps the first install's note.

If the program folder was deleted by hand (so the registered uninstaller is gone), `make uninstall` removes what
still points there: the uninstall entry, `HKCU\Software\FFTCalculator`, and the shortcuts into that folder.

## What an install puts where

The layout is Graham's (2026-11-30). The program always goes into a folder named **THEMIS-FFT-CALCULATOR**, in any
folder on any drive the user picks: Setup adds the name when the chosen folder is called anything else, so picking
`D:\Apps` gives `D:\Apps\THEMIS-FFT-CALCULATOR`, and picking a whole drive, `X:\`, gives `X:\THEMIS-FFT-CALCULATOR`.
Each part can be on a different drive: the program on one, the database on another. No drive letter is written into
the installer or what it installs.

| Where | What |
|---|---|
| `THEMIS-FFT-CALCULATOR\program\` (default under Windows' per-user programs folder, `%LOCALAPPDATA%\Programs`) | What never changes after an install: `python\` (python.org's Python 3.12.10 plus the 25 packages of `requirements.lock.txt`, with their DLLs), `app\` (the app's own `.py` files), `setup\write_settings.py`, and the launcher `FFTCalculator.pyw`. An upgrade replaces it whole; the uninstaller removes it. |
| `THEMIS-FFT-CALCULATOR\data\`, or the database folder chosen in the wizard (optional; `/DATAROOT`) | The database: written into the settings as `data_root`. CDFs go to `<data_root>/pydata` (`cdf_dir`), with the archive `mms_preprocessed.sqlite` there too; FFT scratch, manifests, sidecars and the validation registry go under `data_root`. The default is `data\` inside the main folder, or the folder an earlier install chose. |
| `THEMIS-FFT-CALCULATOR\fftcalculator_config.json` | The settings file, outside `program\` so an upgrade keeps it (the launcher points the app at it with `FFTCALCULATOR_CONFIG`). An install of the earlier, flat layout has its settings moved up here and its old folders removed. |
| `THEMIS-FFT-CALCULATOR\tmp\` and `cache\` | Every temporary file, on the drive the app was installed to: the launcher sets `TMPDIR`, `TEMP` and `TMP` to `tmp\` (Python's tempfile, SQLite's and Qt's temporary files, the FFT workers, the output explorer and the verifier all follow), and Setup does the same for its settings step. `cache\` (made by the launcher at the first start, not by Setup) holds what matplotlib (`MPLCONFIGDIR`), and spacepy (`SPACEPY`) and astropy (`XDG_CONFIG_HOME`/`XDG_CACHE_HOME`) where installed, would otherwise write into the user's profile (`~\.matplotlib`, `~\.spacepy`, `~\.astropy`, measured) and leave there after an uninstall. The uninstaller removes both; a reinstall empties `tmp\`. |
| `THEMIS-FFT-CALCULATOR\README.md` | The repo's README, when its box is ticked (it is by default; `/MERGETASKS=!readme` leaves it out). Unticking it on a reinstall removes it. |
| `THEMIS-FFT-CALCULATOR\unins000.exe`, `.dat` | The uninstaller. |
| Start menu, and optionally the desktop | An **FFTCalculator** shortcut: `pythonw.exe FFTCalculator.pyw` in `program\`. If the window cannot start, a message box shows why, and the traceback goes to `startup-error.log` in the main folder. |
| `HKCU\Software\FFTCalculator` | `DataRoot`, so a reinstall offers the same database folder (and the uninstaller knows it). Plus the usual uninstall entry in *Apps & features*. |

**Temporary files Setup cannot move.** Inno Setup's loader unpacks itself (about 4.4 MB, plus small helper files in
`is-*.tmp\_isetup`) into Windows' temp folder before any folder is chosen, and the uninstaller copies itself there
(`is-*-uninstall.tmp\_unins.tmp`, 4.4 MB) to be able to delete the program folder. Both follow whatever `TMP`/`TEMP`
the program that starts them has (Windows' own setting, normally `%LOCALAPPDATA%\Temp`); Inno has no switch for it.
Setup's copy goes when Setup ends. Inno leaves the uninstaller's last copy until the next Inno uninstall (measured
2026-11-30), so the uninstaller starts a hidden helper at its end that deletes its copy once it has exited (it tries
for up to four minutes). Windows' own records of an install (Start-menu shortcut, uninstall entry, its app-list
backup) are Windows' and live in the profile.

The Python in `program\python\` has a `python312._pth` file. It does three things:
- the runtime ignores the PC's `PYTHONPATH` and `PYTHONHOME`;
- it reads no user site-packages. There is no `import site` line: with one, Python would put
  `%APPDATA%\Python\Python312\site-packages`, where `pip install --user` puts packages, ahead of the app's pinned
  ones, and run that folder's `.pth` files. The build fails if a planted user package is seen;
- it puts `app\` on the path of every process the app starts: the window, its FFT workers, the output explorer and the
  post-process verifier.

The `._pth` file does not shut out every `PYTHON*` variable. Python reads the ones that set up the interpreter itself
before it reads the `._pth`:
- `PYTHONIOENCODING`: a bad value stops Python before it starts;
- `PYTHONUTF8`: the default file encoding;
- `PYTHONOPTIMIZE`: drops asserts;
- `PYTHONWARNINGS=error`: warnings become crashes;
- `PYTHONLEGACYWINDOWSFSENCODING`, `PYTHONPYCACHEPREFIX`, `PYTHONINSPECT` (waits for input after the script).

So every command that starts the runtime passes `-I`, which Python reads before any variable: the shortcuts, the
Finish-page launch, and the step that writes the settings. The launcher also removes the `PYTHON*` variables from what
the window passes on to the processes it starts.

The launcher gives Qt its plugin folder (`QT_PLUGIN_PATH`, `QT_QPA_PLATFORM_PLUGIN_PATH`), and the processes the
window starts inherit it. Qt works its own folder out through an ANSI Windows call, which turns a folder name with
characters outside the PC's code page (Greek, CJK, emoji: a user name like 张伟 in the default folder) into `?????`.
Without this, the window could not start ("no Qt platform plugin could be initialized").

## Install

- **Wizard:** run the Setup. It asks three things:
  - the program folder. It must be:
    - named THEMIS-FFT-CALCULATOR (Setup adds the name to any other folder, or to a whole drive);
    - empty, or the folder of this user's FFTCalculator (or one holding only a database an uninstall kept). A Setup stopped
      halfway (a crash, a power cut, Task Manager) is finished by running Setup again into the same folder, on a first
      install too: `program\setup\` is the first file copied,
      and Setup recognises a folder holding it. It also removes the uninstaller files the stopped Setup left
      (`unins000.exe` and an empty `unins000.dat`), so the install keeps one uninstaller;
    - short enough that no file passes Windows' 260-character path limit;
    - free of `;` (Windows' DLL search path is split at `;`, so python.exe could not load its own DLL) and of `%`
      (a shortcut would read `%TEMP%` in it as the variable).

    While FFTCalculator is installed, its own folder is the only one accepted. To move it, uninstall first (keeping the
    database). Installing into a second folder would otherwise leave the first on disk with nothing to uninstall it;
  - the database folder (optional): by default the main folder's `data\`; any folder on any drive, the main folder
    itself included, that can be written to and is not inside `program\`, `tmp\` or `cache\`;
  - whether to add a desktop shortcut, and whether to copy the README.
- **SmartScreen, antivirus, locked-down PCs:** the Setup is not code-signed. Windows SmartScreen may say "Windows
  protected your PC" (choose *More info → Run anyway*). A PC with AppLocker rules against programs in
  `%LOCALAPPDATA%` needs a program folder the rules allow.
- **Silent:** `FFTCalculator-Setup-<v>.exe /VERYSILENT /DIR="D:\Apps" [/DATAROOT="E:\FFT database"] [/MERGETASKS=!readme]`
  (installs into `D:\Apps\THEMIS-FFT-CALCULATOR`; without `/DATAROOT` the database is its `data\`)
  (`/CURRENTUSER` is implied; `/LOG="file"` writes Inno Setup's log). Relative paths are taken from the folder Setup
  was started in. Exit codes:

  | Code | Meaning |
  |---|---|
  | 0 | Installed. |
  | 1 | Refused before installing anything: a folder breaks a rule above, or a newer FFTCalculator is installed (pass `/ALLOWDOWNGRADE` to replace it with this older version). |
  | 5 | Stopped during the install (for example, the disk filled up). The changes are rolled back. |
  | 10 | Installed, but the settings could not be written. The registry then keeps the old data folder too, so the two agree; run Setup again once the cause is fixed. |
- **Reinstall or upgrade:** run a newer Setup over the old install. `program\` is replaced whole, so no file of the
  old version stays; the database is not touched. The settings file keeps every setting, unknown ones too. `cdf_dir`
  follows a new data folder only if it was the old data folder's `pydata`. Two cases:
  - A read-only settings file is made writable.
  - An unreadable one (not JSON) is kept beside the new one as `fftcalculator_config.json.unreadable-<time>`.

  An older Setup over a newer install asks first; a silent one refuses (see `/ALLOWDOWNGRADE`). Setups built before
  2026-11-30 have no such check.
- **Uninstall log:** every install writes a fresh `unins000.dat` (`UninstallLogMode=overwrite`). Added to a damaged log,
  Setup used to bring the files back while the uninstaller still stopped ("unins000.dat file is corrupted. Cannot
  uninstall"). Now running Setup again over a damaged log makes the install removable again. A fresh log forgets only
  what an older version alone installed; `[InstallDelete]` and `[UninstallDelete]` take `program\` whole, so nothing
  is left out.
- **An interrupted uninstall** (a power cut, Task Manager): Inno's uninstaller removes the uninstall entry first and the
  files after it, so FFTCalculator leaves Settings, Apps at once while files remain. Run Setup again into the same
  folder (it recognises the half-removed folder and makes the install whole), then uninstall as usual; or run
  `unins000.exe` from the program folder. Both measured by `make check-all` (uninstall_killed).
- **Time stamps:** files keep their exact time stamps (`TimeStampRounding=0`). Inno's default 2-second rounding made
  3,323 of the 7,528 shipped `.pyc` files stale on arrival. Setup stores them in UTC (`TimeStampsInUTC=yes`,
  2026-12-20), so they are right in every time zone; Inno's default made 1,996 of 2,030 stale on a PC three hours west
  of the build PC. Windows still shows every file's time in the PC's own time zone, and so does everything Setup shows.

## Uninstall

Every install has its own uninstaller: Setup writes `unins000.exe` (and its `.dat` list) into the program folder and
registers it with Windows. Run it any of three ways:
- *Settings → Apps → Installed apps → FFTCalculator → Uninstall*;
- `make uninstall`;
- `"<THEMIS-FFT-CALCULATOR>\unins000.exe" /VERYSILENT [/DELETEDATABASE]`.

It removes `program\` (runtime, app, bytecode), the settings file, `tmp\`, `cache\`, the README, the shortcuts, the
uninstall entry and `HKCU\Software\FFTCalculator`. **The database stays unless the user says otherwise**: the uninstaller
asks (No is the default); a silent one deletes it only with `/DELETEDATABASE`. Deleting takes only what the app puts in
the database folder (`pydata\`, `.serialized\`, `.manifest`, `.binning`, `batches\`, `corrupted.txt`), then the
folder if that empties it, so a database folder that is a whole drive, or holds the user's own files, keeps them.
A kept database inside the main folder keeps `THEMIS-FFT-CALCULATOR\data\` (or `pydata\` and the rest at the top,
when the database was the main folder itself); Setup again into that folder accepts it and finds the database again.

## Build

On the build PC (Windows, Inno Setup 6 installed: `winget install JRSoftware.InnoSetup`), from the repo root:
`make installer`. That is `<venv>\Scripts\python.exe -I installer\build_installer.py [--version 2026.11.25]`.

The build does these steps, and any failed check stops it (`<data>/installer_build/build_report.json` says why):

1. **Runtime.** Downloads the NuGet package `python` 3.12.10, checks it against NuGet's SHA-512, and requires a valid
   Python Software Foundation Authenticode signature on `python.exe`.
2. **Packages.** Downloads wheels only (`--only-binary=:all:`, never building an sdist) and installs them `--no-deps`
   from the lock. Then:
   - `pip check` must pass;
   - every package file must have the same SHA-256 as the venv's copy (`--compare-venv`, on when the venv is there).

   **Trim** (2026-12-16, Graham: "an install should not take 10 minutes here, the binary should be small and there
   shouldn't be that many libraries required"). The lock holds only the 25 packages the window and the two programs it
   starts import, with what they require; the 51 others of the venv (pyspedas and the 24 packages its import brings,
   and 26 nothing imports) are gone, and the SDC is reached through `sdc.py`. Then the build removes what nothing
   installed loads: every package's `tests\`/`test\` folders, `.pyi` stubs, pip, the C headers and import libraries,
   and the parts of PyQt5 a widgets app never loads (QML, translations, 3D, multimedia, SQL and other plugins, their Qt
   DLLs and modules). A Setup's time is its file count: 2026.12.14 wrote 24,486 files at about 59 a second in the
   win11 VM. The checks below run on the trimmed runtime.
3. **App.** Copies only the files the app imports (an `ast` scan from `event_ui.py`, `output_explorer.py` and
   `post_verify.py`). Then:
   - the staged runtime must import them;
   - it must ignore a bogus `PYTHONPATH`/`PYTHONHOME`;
   - every DLL a `.pyd`/`.dll` needs must resolve inside the runtime, or be a Windows DLL in System32. The Visual
     C++ runtime never counts as found in System32, because only PCs that installed the redistributable have it
     there. The report lists separately the dependencies of Qt plugins for parts the wheel doesn't ship (3D,
     WebEngine, the PostgreSQL driver), which a QtWidgets app never loads, and PyTables' spare `libblosc2.dll`;
   - the longest path must stay under 260 characters in the default folder.
4. **Compile.** `FFTCalculator.iss` goes through Inno Setup's `ISCC.exe`, giving `<data>/installer_build/output/FFTCalculator-Setup-<v>.exe`.

Downloads are kept in `<cdf_dir>/_installer_downloads/` and reused, so a second build downloads nothing. Staging and
output go to `<data>/installer_build/` (both from the repo's settings file; `E:/FFTCalculator/...` on Graham's PC).

**Graham's own spacepy file** (shipped while spacepy was in the lock, until 2026-12-16; the build copies it only when spacepy is). His venv's `spacepy/__init__.py` (0.7.0) has
[spacepy PR #855](https://github.com/spacepy/spacepy/pull/855) applied by hand (2026-12-01; the PR is not merged
upstream, and nothing was sent to spacepy). It fixes `_write_defaults`, which spacepy runs on every import. Without
the fix, the first import leaves `spacepy.rc` without its `[spacepy]` header, a user's settings are wiped from the file,
a longer old file keeps a stray tail, and a header with trailing whitespace or no final newline stops `import spacepy`
with `UnboundLocalError`. The PR replaces the one-line fix of 2026-04-15 (`nextsec = len(rclines)`), which stopped that
error but not the corruption. `_wsl_scratch/spacepy_rc_fix_check_venv.py` checks the file and runs the PR's tests, with
evidence in `E:/FFTCalculator/spacepy_rc_fix_check_2026-12-01/`.

- It is plain Python source, which the interpreter reads as it is. spacepy's compiled parts (`dllcdf.dll`, NASA's
  CDF library that `pycdf` calls, and the MinGW runtime DLLs in `spacepy/libs`) are untouched.
- The build copies Graham's file from the venv (`HAND_EDITED` in `build_installer.py`) over the wheel's copy, and
  deletes the bytecode pip compiled from the wheel's version.
- `build_report.json` records the file's sha256 and how many lines differ from the wheel.
- The build stops if the venv's file has become the same as the wheel's: the hand edit is gone, perhaps because the
  venv was rebuilt. Put the edit back, or take the file out of `HAND_EDITED` to ship the wheel's version on purpose.
- A package file that differs from the venv but isn't listed in `HAND_EDITED` stops the build. pip's `Scripts\*.exe` launchers are removed: they hold the staging folder's path,
and the app doesn't use them.

`hapiclient` 0.2.6 exists on PyPI only as source. Its wheel must be in `_installer_downloads/wheels/` before a
build. The one there is the wheel pip built for the venv, copied from pip's cache, so its files match the venv's.

## Changing what ships

- **A package version:** change it in the venv, then in `requirements.lock.txt`. The venv comparison will catch a mismatch.
- **App code:** nothing to do. The next build copies whatever the entry scripts import.
- **A new script the app starts as a process of its own:** add it to `ENTRY_SCRIPTS` in `build_installer.py`, and call `instance_lock.take_or_exit()` first in its main guard. Started by the window it shares the window's lock; started alone it holds its own, so no other FFTCalculator program changes files while it runs.

## Code signing (not set up)

The Setup isn't signed yet, so SmartScreen warns about it. The rules since 2023:
- the signing key must live on hardware: a USB token or a cloud HSM;
- since 2026-03-01 a certificate lasts at most 460 days;
- an EV certificate no longer skips SmartScreen's warning on its own.

The usual routes for one person:
- **Azure Artifact Signing** (formerly Trusted Signing). $9.99/month, and Microsoft holds the key. Individuals in the
  USA and Canada only, and it needs a paid Azure subscription (not free, trial or sponsored).
- **An OV certificate from a CA** (SSL.com, Sectigo, DigiCert, Certum...). Roughly $200–500 a year, with a token or
  the CA's cloud signing.
- **SignPath Foundation.** Free for OSI-licensed open-source projects with a public repository; the certificate is in
  the Foundation's name.
- **The university or employer's own signing service.** Ask IT; then the Setup is signed in the organisation's name.

Once there is a certificate, signing slots into `make installer`: Inno Setup's `SignTool=` plus `SignedUninstaller`
signs both the Setup and its uninstaller, using `signtool.exe` from the Windows SDK and a timestamp server.

## What has been proven, and where

The 2026-11-25 build is checked in `E:/FFTCalculator/installer_build/` (`build_report.json`, `tests/`). It was installed
silently into a folder whose path has a space and an `é`, launched from its Start-menu shortcut, and run on five real
days. That run used the installed `pythonw.exe` and a fresh data folder, and gave the same 208 files, byte for byte, as
the event window's baseline. It was then uninstalled. Identical output is proven on this PC. Another PC runs the same
code and the same package files; whether a different CPU's floating-point paths can change a last digit has not been
tested.
