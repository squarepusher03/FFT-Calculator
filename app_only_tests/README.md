# app_only_tests: the main application's test suite

These tests cover the FFT Calculator, which is the event window (`event_ui.py`, then `event_window.py`), and everything it drives:
- acquisition and downloads
- event finding
- the CSV, graph and event-image export, checked against physics (Parseval) as well as against itself
- the preprocessed archive
- post-process verification
- the output explorer
- the one-program-at-a-time lock

The suite does not test the installer or uninstaller: it only runs Setup to get the app onto a clean machine. It shares no code with any other suite in this repository.

## Where it runs

It runs only in the test VM (`vmlab-win11`), on what FFTCalculator's Setup installs there and nothing else. It never runs on the dev PC, in WSL, in the venv or on any other installed Python.

```
app_only_tests/run                     # reset the VM, install the newest Setup, every test, VM off
app_only_tests/run --cases quick       # without the slow tests (windows in subprocesses, the verifier process)
app_only_tests/run -k parseval         # only tests whose name holds "parseval" (and / or / not work too)
app_only_tests/run test_export.py      # only these files (file::test works too)
app_only_tests/run --keep ...          # leave the VM running afterwards
app_only_tests/run --again ...         # rerun on the install the VM already has (after --keep)
```

Each run does the following:

1. Resets the VM to its `base` snapshot and copies in two things by guest control: the Setup (newest in `<data>/installer_build/output`, or `--setup`) and this folder. Nothing else enters the VM.
2. `vm_guest.ps1` checks that the machine is clean, and stops with exit 10 if it is not. Clean means:
   - no Python on PATH or in the registry;
   - no Python folder;
   - no `PYTHON*` variables;
   - no FFTCalculator.

   The Store's `python.exe` alias is noted, not counted: it only opens the Store.
3. It then runs the Setup silently from Downloads (`--dir` picks the folder) and finds the install from its uninstall entry.
4. It runs `apptest.py` on the installed `program\python\python.exe` against the installed `program\app`.
5. The results come back to `<lab>/runs/app-tests-<time>/`:
   - `console.log`;
   - `results/report.json` (every test, its outcome, time and failure detail);
   - `results/apptest.log`, `precheck.json`, `install.json`, `setup.log`, `leftover.txt`;
   - the whole session folder when the run failed.

`vm/vmlab` drives VirtualBox from this PC. It runs on the Windows venv's Python, only as a remote control: none of it enters the VM.

Each `vmlab` command nudges the VM while it runs, the suite's own step included (VirtualBox bug #1003, `vm/vmlab.py`). A guest that sends no heartbeat for 5 minutes has hung, by its own VBox.log. That says nothing about the app: `vmlab run` stops with exit 75, its screen, stall signs and VBox.log go to `hang-1/` in the run's folder, and the suite runs once more from a clean reset (`rerun.txt` says so). There is no rerun with `--no-reset` or `--again`.

## The runner

Setup installs no pytest, so the suite brings its own runner. `apptest.py` uses only the standard library and covers the part of pytest the suite uses:
- fixtures (function and session scope, `yield` fixtures);
- `tmp_path`, `monkeypatch` and `capsys`;
- `apptest.mark.parametrize`, `slow` and `window`;
- `apptest.raises`, `importorskip`, `skip` and `fail`;
- `-k`, `-m` and `-x`.

A module attribute named `test_...` that is not a function is reported as an error, never skipped silently. A full run collects 211 cases and `--cases quick` collects 205.

A test still running after 15 minutes has every thread's stack dumped, and the run ends.

The app starts some processes with stderr sent to DEVNULL, the verifier among them. Every child process of the suite therefore keeps its stderr and any uncaught traceback in `children\<pid>.log` in the session folder. A test that sees a child exit non-zero quotes that log.

## What a test may touch

Every Python process of the suite loads `guard.py`, child processes included. The installed Python has a `python312._pth` file, which turns off `site`, `PYTHONPATH` and the script's own folder, so `sitecustomize` never runs there. Instead the guard wraps every launch of that Python (`subprocess.Popen` and the FFT workers' spawn command) so the child starts through `childboot.py`. `childboot.py` installs the guard, then runs the script, `-c` or `-m` exactly as asked, with the `sys.path` the app would have had. It raises `PermissionError` for:
- any write, mkdir, delete, rename or SQLite open inside the install under test, except in its `tmp\` and `cache\` folders (below);
- any open of the install's own settings file;
- any connection that is not to `127.0.0.1`. The VM has internet, and this keeps the suite off it.

CDAWeb is `fakecdaweb.py`, a local server for the same listing and file URLs the app and the verifier use. It can also fail on cue: 429, 404, truncated or HTML bodies, slow transfers.

The suite runs the app in the environment the installed launcher gives it. `conftest.py` calls `prepare_environment` from the install's own `FFTCalculator.pyw`, which does three things:
- it clears `PYTHON*` and Qt variables left by other programs;
- it tells Qt where its plugins are, because Qt's own lookup fails under a CJK folder;
- it puts temporary files in the install's `tmp\` and library caches in its `cache\`.

Temporary files the app leaves in `tmp\` fail the run. The installed Python also tries to write `.pyc` files into the install, for modules Setup ships without one. That is not the app writing. The guard still refuses them, and Python takes a failed write silently. The run lists them as a note and does not fail.

Everything a test writes goes to one session folder, `%LOCALAPPDATA%\Temp\pct-<time>`:
- the settings file, which `FFTCALCULATOR_CONFIG` points to;
- the data folder;
- the output.

That path has the CJK user name in it, so every CDF, SQLite and CSV path exercises non-ASCII paths. It is short on purpose, because Windows paths stop at 260 characters.

At the end, the run fails with `ISOLATION FAILED` if the guard refused anything or if any file of the install appeared, changed or vanished. The guest script also fails the run if any process from the install is still running.

## Parseval

`test_parseval.py` checks that each CSV row's power, summed over frequency (mean PSD × channel width), equals the mean square of the signal, which is known exactly. Every row is checked, not only the mean. The cases:

- one tone at 180, 500, 1300 and 3000 Hz, amplitudes 0.5 to 3: a²/2, with the power at the tone;
- E as well as B;
- power growing as the square of the amplitude;
- two tones that add up and stay apart;
- white noise integrating to its variance, which proves the PSD is normalised for power and not only for tones;
- a ceiling (lpf) at half of Nyquist keeping half the noise and none of a tone above it;
- the same power through the archive.

`test_window.py` repeats the check on a Run made through the real window.

## Data

`mmsdata.py` writes real MMS L2 burst CDFs with the app's own cdflib:
- the real variable names and quality flags;
- the real cadences: 122072 ns for scb/dce, 61036 ns for schb, 128 Hz for FGM;
- the real file names and folder layout.

The signals are tones and noise of known size, so results can be checked against physics as well as against the code. `standard_day` gives 2 B events and 1 E event per probe, all with full FGM coverage.

## What is covered

| File | What it checks |
|---|---|
| `test_isolation.py` | the app and its packages come from the install; writes there, its settings file and outside connections are refused, in child processes too |
| `test_settings.py` | the settings file: defaults, merging, bad files, data folder paths, a missing drive |
| `test_request.py` | time parsing, ranges, folder and event names, the frequency ceiling, export-setting validation |
| `test_events.py` | the 1.5 s event gap, the 2 s split, short runs (<10 samples), quality tiers, ZZZ edges, file seams and overlaps, grouping, FGM coverage |
| `test_acquisition.py` | coverage, validation, and corrupt files (garbage, HTML, truncated, bit flip, 429 page) deleted before any FFT |
| `test_missing_variables.py` | a CDF without a variable the app reads (MMS4's 2-D-only E files from 2023-07-04 on): handled as a corrupt file, one short line in the window, the error in the log file when the log is on |
| `test_app_log.py` | the log file (`app_log`): off by default, one file a day (made by the day's first entry, added to when there already, the next day's after midnight), logs beside the settings file unless another folder is set, one open file, entry layout, named values, exceptions with tracebacks, UTF-8, never raises |
| `test_downloads.py` | CDAWeb downloads: layout, skip same-size files, 404, 429, bad bodies retried, cancel deletes only the `.part` |
| `test_export.py` | tone in its bin, time grid, byte-identical reruns, CSV/graph independence, tall/wide, cancel keeps old files, no FFT files left |
| `test_parseval.py` | see Parseval above |
| `test_images.py` | event-image planning and drawing, the No-data row |
| `test_archive.py` | archived output byte-identical to CDF output, delete or keep CDFs, a damaged row caught and dropped |
| `test_verifier.py` | the independent verifier: all CSVs match; a doubled cell found, with evidence kept; as its own process; abandon |
| `test_window.py` | the real window offscreen: Find, warnings, Download, grouping, Run equal to the backend, Parseval, Run into the Settings tab's output folder without asking (its default, Documents\FFTCalculator, made at the first Run; the Output box chooses, resets and is saved), folder-exists question, cancel, input checks, settings saved and restored (a retired setting is dropped when the window saves), the Log box (off by default, applied at once, saved), verification on |
| `test_window_process.py` | the window as its own process: launch, a whole Run, quit while busy (waits then closes, rc 0), force quit (rc 1); no process of it left behind |
| `test_explorer.py` | the output explorer: states from report.json, differing-files pane, read-only |
| `test_launcher.py` | `event_ui.py` imports nothing heavy; the Windows lock: one program at a time, children share it, a killed holder leaves nothing, the real app refuses to start (exit 3) while another program holds it |

## What is not covered

- The installer and uninstaller themselves (their own suites test them).
- B at 16384 Hz (schb): `B_BURST` is a code constant, not a setting, so the installed app always runs scb.
- The real CDAWeb and SDC servers, and the SDC source.
- The legacy tools (`ffttest.py` plotting, `short_interval.py` plots).
