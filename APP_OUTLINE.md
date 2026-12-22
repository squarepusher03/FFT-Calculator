# PlasmaCoop: runtime and feature outline

A broad map of the application: the steps a run goes through, then each feature, what it's for and what it does. Rules Graham has set are marked with a bracketed number, like [4]. The number points to the source in [References](#references), which holds the detail, the reasoning and the date of the decision. You only need to follow a reference when you need that depth.

The app turns NASA MMS burst-mode CDF files into per-event power-spectrum CSVs and spectrogram images. It uses the search-coil magnetic field (SCM, |B|) and the double-probe electric field (EDP, |E|). The main program is the **event window**. Everything else either feeds it, checks it, ships it or comes from before it existed.

---

## Part 1: What happens in a run

The event window is started with `python event_ui.py` or from the installed app's shortcut.

### 1. Launch

- `event_ui.py` is a near-empty launcher. On Windows, every FFT worker process re-imports the script that started the program, so the window and the pipeline are only imported inside its main guard [26].
- The settings file is read once per process. A missing or unreadable file falls back to the defaults [24].
- The process takes PlasmaCoop's one lock, a Windows mutex. While another PlasmaCoop program holds it (the app, its Setup or uninstaller, or a program using the database), the app says so and does not start [25].
- The log is wired into the window. If the archive's background scan is switched on, it starts and runs for as long as the window stays open. Requests always go first [2][M6].

### 2. Describe the request (Events tab)

- Pick a UTC date range, with optional times. Pick the fields (B, E) and the probes (MMS1 to MMS4).
- Pick the frequency ceiling and the outputs: the CSV, the graphs, or both.

### 3. Find events

1. **The verifier starts.** If post-process verification is on, an independent verifier process starts now. It begins downloading its own copies of the request's data [3][20].
2. **Coverage check.** Acquisition validates, without downloading, every local file for B, E and FGM over the range. FGM feeds the f_ce line and the FGM coverage column [9][13].
3. **Missing or corrupt data.** If any probe and field pair has no data, or lost a file to validation, the window offers to download it. The download goes through the configured source, CDAWeb by default with 8 files at a time [10]. If the download is declined, the window asks whether to continue with what is on disk.
4. **Events are found.** Events are built from the quality-good segments of each CDF, read from the per-CDF sidecars or the archive. Good runs shorter than 10 samples are dropped [6]. Zeros never count as good data [M3]. The remaining segments are merged across gaps shorter than 1.5 s, and a gap of 2 s or more always splits two events [8]. Overlapping files are joined as a union at their seams [M16].
5. **FGM coverage.** FGM coverage is measured once per probe, for the event list's FGM column.

### 4. Review and select

- The list shows one row per event: probe, field, FGM coverage, start, end and duration. Warning rows name any probe and field pair that has no files, or has files but no good data.
- Unticking a probe drops it from the list without searching again.
- *Group probes* merges events on different probes that start within 2 s of each other into one row.
- Select the events to run, or use *Select all events*.

### 5. Run

1. **Save folder.** Choose where the request folder goes. If that folder already exists, the window asks before continuing. Events that are run again are overwritten, and everything else in the folder is left alone.
2. **FFT step.** The work is planned as one job per CDF. A worker pool computes each file's FFTs in memory and bins them in the worker. The parent process folds the partial results into each event's grid. No FFT file is written to disk, and nothing is cached between requests [4][M19]. The step can be stopped: on Cancel, it waits for the files the workers already hold, then shuts the pool down [4].
3. **Write events.** For each selected event, `ffts.csv` and `graph.png` are written to `MMS<n>/<field>/<event>/`. Each file is written as a `.partial` and moved into place only once it is complete [5]. The verifier is told about each event as it finishes.
4. **Event images.** Every requested probe is stacked on one time axis, one image per group of events that start close together [19].
5. **Summary.** The window reports how many event folders were written and lists any unusual outcomes.

### 6. Verification (in parallel with the Run)

- Each day is checked once every event that starts on that day has been written. The verifier recomputes every row from its own CDFs, compares the result with the app's CSV, and then deletes its own copies [3][20][22].
- The request folder's `verification/report.json` is rewritten as the check goes. Files that differ are kept under `verification/differing/`. A difference never stops a request [3].
- The **Output explorer** shows all of this live, as a file tree [23].

### 7. Cancel, quit, force quit

- A cancel deletes only two things: downloads still under way (`.part` files) and the event or image being written (`.partial` files). Everything already finished stays [5][M9].
- Quitting while busy sets the cancel flag and waits. The window closes itself once the task has ended. Closing it a second time offers *Force quit now?*, which ends the workers, deletes what is still partial and exits [4][5].

---

## Part 2: Features

### Event window (`event_window.py`, launched by `event_ui.py`)

- **What:** the app's PyQt5 window. It has two tabs, *Events* and *Settings*, with the log below both [10].
- **For:** finding events in a time range and exporting the ones you pick.
- **Does:**
  - The *Events* tab holds the request, the data choice, the frequency ceiling, files per event, the event table, and the Run, Cancel and Output explorer buttons.
  - The *Settings* tab holds the PAD, the bins, f_ce, the CSV layout (tall or wide), the colour range, and the archive, verification and download settings.
  - Settings are saved when the window closes [24].
  - PAD and the bin count are shown but fixed, because the graphing is built around them.

### Settings file (`app_config.py`, `plasmacoop_config.json`)

- **What:** one JSON file holding the CDF folder (`cdf_dir`) and every saved setting [10][24].
- **For:** keeping the data location and the user's last choices between sessions.
- **Does:**
  - Each setting the file leaves out takes its default.
  - Saves are atomic: the file is written to a temporary copy, then moved into place.
  - `PLASMACOOP_CONFIG` points the program at another file. The tests use this so they never touch the real one [10].
  - Paths never hard-code a drive [M10][M11].

### Acquisition phase (`acquisition.py`)

- **What:** the step that runs before any computation and makes sure every CDF the request needs is present and valid [9][13].
- **For:** making sure nothing after this step ever opens a corrupt file [M1].
- **Does:**
  - Downloads one call per requested probe, then validates every file it delivered and every local file the request would open.
  - Retries the files that failed, on their own, up to 5 downloads in total. After that, the file is deleted and noted in the manifest [13][M1].
  - A file it cannot delete is listed, and the list is deleted as acquisition's last step [9].
  - Find events runs a validate-only version of this step.

### Downloads (`cdaweb.py`; SDC through pyspedas)

- **What:** the download source. It is CDAWeb by default, 8 files at a time. The SDC is kept as the alternative source `sdc` [10][14].
- **For:** fetching MMS burst CDFs quickly. CDAWeb measured about 20 MB/s, against 0.3 to 0.9 MB/s from the SDC [14].
- **Does:**
  - Selects the same files pyspedas would and saves them in the same folder layout.
  - Writes each file as `.part` and renames it only after checking its size and its CDF magic bytes [10].
  - On the SDC, a 429 rate-limit page saved under a CDF's name is deleted and not counted as an attempt. Calls are paced at 300 s after a 429, halved for each CDF that arrives, and never below 30 s [11].
  - Every download, tests included, goes to the configured CDF folder [M10].

### Validation database (`cdf_validation.py`)

- **What:** one SQLite row per CDF, holding its pass/fail status, its count of consecutive failed downloads and whether its sidecar exists [15].
- **For:** validating each version of a file once, instead of paying 50 to 90 ms to validate it on every open [15].
- **Does:** answers "has this file been validated?" by name, without opening the file.

### Preprocessed archive (`preproc_archive.py`, `drive_read.py`)

- **What:** one SQLite database, `<cdf_dir>/mms_preprocessed.sqlite`. It holds each B and E burst CDF's record times, quality bits and float32 |field| [2][16].
- **For:** replacing the CDFs at about a tenth of their size, while staying indexable and filterable [M7].
- **Does:**
  - Every reader takes a file's archive row before its CDF.
  - Each row is read back and compared when it is stored. After that, the CDF can be deleted [2].
  - An optional per-request check (off by default) and an optional endless background scan verify rows from the drive itself, past the Windows cache. The per-request check always takes precedence over the scan [2][M6][17].
  - Settings: `enabled`, `delete_cdfs`, `verify_each_request`, `verify_on_launch`. Changes take effect at the next start.
- **Rules:**
  - All data stays inside SQLite, with no side files or pack files [M7].
  - `PREPROC_VERSION` changes only for a schema change or a redesign [M8].

### Sidecars and manifests (`ffttest.py`, `src/spectro/data_intervals.py`)

- **What:**
  - Each CDF has its own sidecars: one of all its good data, and one of the times it recorded at any quality.
  - Each request has manifests with two tables: **used** (quality-good) and **recorded** (any quality) [7][M2].
- **For:** computing segments once per CDF and reusing them for every later request that touches that CDF [M2].
- **Does:** gives event finding and the plots their good segments, without opening the CDF again.

### Event finding and grouping (`event_export.py`)

- **What:** the list of quality-good events in the request range [18].
- **For:** treating physical wave events as units, as opposed to file or recording boundaries [8].
- **Does:**
  - Merges good segments across gaps under 1.5 s, and always splits at 2 s or more [8].
  - Drops runs shorter than 10 samples [6].
  - Flags events that the request range cuts.
  - Optionally groups events on different probes that start within 2 s of each other.

### FFT engine (`ffttest.py`, `short_interval.py`)

- **What:** sliding Hann-windowed FFTs of the field magnitude, with a one-sided PSD and frequencies snapped to the bin grid.
  - The FFT of |B| is intentional, not a bug [M15].
  - Rates come from one setting: B can be 8192 Hz (SCB) or 16384 Hz (SCHB) through `B_BURST`. E is fixed at 8192 Hz [1][M21].
- **For:** the power spectra behind every CSV and image.
- **Does:**
  - A window is used only if it is full of data. The one exception is a window that borrows data across a file seam [M17].
  - A window that spans a one-sample hole is acceptable and counts [M4].
  - FFTs are computed per request, binned in the workers, and never cached [4][M19].

### Log-frequency binning and plotting rules

- **What:** maps frequencies to log-spaced channels (`bin_factor = lpf_lim ** (1/num_bins)`, `channelize()`), with 25 bins by default.
- **For:** a readable frequency axis on the plots and a fixed set of CSV columns.
- **Does:** each spectrogram column holds one FFT. Columns get coarser only when there are too many FFTs to show, and never finer than the FFT step [M5].

### f_ce overlay (`fce.py`)

- **What:** the electron cyclotron frequency, f_ce ≈ 27.99 Hz/nT × |B|, taken from FGM data on FGM's own 128 Hz time grid [30].
- **For:** a physical reference line on the spectrograms, since chorus waves sit relative to f_ce.
- **Does:** draws the line wherever FGM has data. The event table shows each event's FGM coverage. Nothing is drawn where FGM is missing.

### Event export: CSVs and graphs (`event_export.py`)

- **What:** one folder per event under `<request folder>/MMS<n>/<field>/<event>/`, holding `ffts.csv` (binned power) and `graph.png`, plus a `<field>_bins_README.md` for each requested field [18].
- **For:** the deliverable: per-event spectra that can be analysed and checked.
- **Does:**
  - The request folder's name carries the range, the fields, the PAD, the bin count, the frequency ceiling and f_ce.
  - Either output can be switched off.
  - Each file is written as a partial and moved into place only when complete [5].

### Event images (`event_images.py`)

- **What:** PNGs that stack every requested probe on one time axis, one per group of events starting within 5 s of each other, written to `event_images/<B|E>/` [19].
- **For:** comparing all four spacecraft at a glance.
- **Does:** an event lasting at least twice as long as the next longest event also gets its own image. A probe with no data in the window gets a *No data* row [19].

### Post-process verification (`post_verify.py`, `post_verify_fetch.py`, `post_verify_method.py`)

- **What:** an independent process that recomputes every row of every CSV a request writes. It uses its own downloads, with no code shared with the app's downloader [3][20][21].
- **For:** proving the output is correct, without trusting the code path that produced it [22].
- **Does:**
  - Starts at Find events and keeps its own copies in a staging folder, at most `max_staged_gb` ahead [3].
  - Checks each day once that day's events are written.
  - Writes `verification/report.json` for the request, plus `differing/<event>/` holding the app's CSV, the verifier's CSV and the CDFs, but only when a file differs [3][20].
  - Seam rows that borrow data across files are checked for presence, not recomputed [3].
- **Rule:** full verification only; every row is checked [3].

### Output explorer (`output_explorer.py`)

- **What:** a read-only file tree of the request folders, with each event's verification state shown beside it [23].
- **For:** watching outputs and verification while requests run.
- **Does:**
  - Refreshes the folders that are open.
  - A pane of differing files stays hidden until a file differs, and it can be closed.
  - Double-clicking opens the file [23].
  - Started from the window's *Output explorer* button, or with `python output_explorer.py [folder]`.

### FFT scratch and cancel handling (`ffttest.fft_scratch_scope`, `cdaweb`, `event_export`)

- **What:** the per-process scratch folder that the older tools use for FFT pickles, together with the rules for what a stop deletes [4][5].
- **For:** making sure no request leaves stale computation behind, while finished work always survives a stop.
- **Does:**
  - Scratch is deleted when the request ends.
  - Folders left by dead processes are swept on the next use.
  - Leftover `.part` and `.partial` files are swept the next time their folder is used [5].
  - The legacy tools' scratch is not to be optimised further [M9].

### Instance locks (`instance_lock.py`)

- **What:** one named Windows mutex, the lock, held by every program that changes PlasmaCoop's program or database files [25].
- **For:** letting only one of those programs run at a time, so none of them changes files another is using (Graham, 2026-12-20).
- **Does:**
  - Setup and the uninstaller hold it from start to end, every program the app runs as from start to exit, and any program using the archive from its first connection.
  - A process started by a holder (the window's output explorer and verifier, the FFT workers) shares its lock.
  - Every other program is refused until the holder ends; Windows frees the lock however the holder ends.

### Installer (`installer/`)

- **What:** an Inno Setup installer, `PlasmaCoop-Setup-<version>.exe`, for a per-user install that needs no admin rights, carries its own Python and pins every package version [27][M18].
- **For:** running the event window on any 64-bit Windows 10/11 PC.
- **Does:**
  - `make installer | install | uninstall | check | check-all | clean`.
  - The uninstaller asks about the database. *No*, the default, keeps it.
  - The install layout is `<any>\THEMIS-FFT-CALCULATOR\{program,data,tmp,cache}`.
  - Drive letters never appear in the tooling [27][M11].
  - Never ship the database [M18].

### Test VM lab (`vm/`)

- **What:** `vmlab`, a set of VirtualBox test machines laid out unlike the development PC [28].
- **For:** trying the app, Setup and the uninstaller with no E: drive, unusual user names, FAT32/exFAT or network drives, and other locales.
- **Does:**
  - Builds each VM unattended from `profiles.toml` and takes a snapshot.
  - `reset` returns a VM to the clean snapshot, `check` runs the installer checks on the VM, and `run`, `push` and `pull` drive it [28].

### Census tools (`_wsl_scratch/census_export.py` and related)

- **What:** whole-mission batch runs through the app's own export, CSVs only, with every day verified [29][M20].
- **For:** producing and proving outputs at mission scale.
- **Does:**
  - Runs Find events and then Run for each day, using the window's defaults.
  - Stops the census at the first differing CSV (exit 5).
  - Forgets each chunk's archive rows once the chunk is done [3].
  - A restart is Graham's call [M20].

### Legacy and standalone tools

The working code that came before the event window. It is kept and still runs.

- **`main.py` with `short_interval.py`:** short-interval spectrograms, from seconds up to about 10 minutes, computed single-threaded [31].
- **`plot_biggest_spikes.py`:** computes a whole request's FFTs and finds the whistler-band spike window. The event window reads its PAD, bins and event gap, so the two cannot drift apart [18][31].
- **`spike_biggest_burst_fft.py` with `fft_excel_export.py`:** stacked B/E spectrograms, with an optional Excel export (`EXPORT_EXCEL`, needs `openpyxl`).
- **`ffttest.gen_fft`:** the parallel long-interval FFT path.
- **`download.py`:** downloads a range directly.
- **`burst_times.py`:** lists burst segment times from CDF filenames.

### Tests and checks

- **What:**
  - `tests/`, run with `python -m pytest tests` (the last recorded full run: 659 passed, 1 skipped) [4].
  - The real-window and real-data scripts in `_wsl_scratch/*_venv.py`, each named in the CLAUDE.md bullet it proves.
- **For:** making sure a change leaves the output byte-identical unless a change was intended.
- **Rules:**
  - Changes to existing files need Graham's approval, with evidence that output is unchanged [M13].
  - Unused-looking symbols are never deleted [M14].
  - Implementation choices are decided by end-to-end runtime [M12].

---

## References

**In the repository.** `HANDOFF_*.md`, `MEMORY/` and `_wsl_scratch/` are git-ignored, but they exist in the working folder.

1. `CLAUDE.md`, *Key constants*, first bullet: burst modes and `B_BURST`; also `src/spectro/instrument_spec.py`.
2. `CLAUDE.md`, *Preprocessed archive* bullet.
3. `CLAUDE.md`, *Post-process verification* bullet.
4. `CLAUDE.md`, *No FFT cache between requests* bullet.
5. `CLAUDE.md`, *What a cancel deletes* bullet; tests in `tests/test_cancel_keeps_finished.py`.
6. `CLAUDE.md`, *Short runs never count* bullet; tests in `tests/test_short_runs.py`.
7. `CLAUDE.md`, *Manifests* bullet.
8. `CLAUDE.md`, *One event gap everywhere* bullet; tests in `tests/test_event_gap_splits.py`.
9. `CLAUDE.md`, *The acquisition phase* bullet.
10. `CLAUDE.md`, *Downloads come from CDAWeb* bullet (also covers the settings file and the two tabs).
11. `CLAUDE.md`, *SDC rate limit* bullet.
12. `CLAUDE.md`, *Git and README versions*.
13. `acquisition.py`, module docstring; `DESIGN_acquisition-phase.md` §6.
14. `cdaweb.py`, module docstring.
15. `cdf_validation.py`, module docstring.
16. `preproc_archive.py`, module docstring; `HANDOFF_preprocessed-archive_PROMPT.md` (Graham's original brief) and `HANDOFF_preprocessed-archive.md`.
17. `drive_read.py`, module docstring.
18. `event_export.py`, module docstring.
19. `event_images.py`, module docstring.
20. `post_verify.py`, module docstring.
21. `post_verify_fetch.py`, module docstring.
22. `post_verify_method.py`, module docstring.
23. `output_explorer.py`, module docstring.
24. `app_config.py`, module docstring.
25. `instance_lock.py`, module docstring.
26. `event_ui.py`, module docstring.
27. `installer/README.md`.
28. `vm/README.md`.
29. `_wsl_scratch/census_export.py`, module docstring.
30. `fce.py`, module docstring.
31. `short_interval.py` and `plot_biggest_spikes.py`, module docstrings.

**Claude Code memory.** These files live outside the repository, in `~/.claude/projects/-mnt-c-Users-gramb-Documents-COOP-PlasmaCoop/memory/` on Graham's WSL. Each one quotes Graham's decision and gives the reason for it.

- M1. `feedback_validate_once_acquisition_phase.md`: validate once, up front; 5 downloads, then delete.
- M2. `feedback_sidecars_per_cdf.md`: one sidecar per CDF, reused across requests.
- M3. `feedback_zeros_never_good_data.md`: a stretch of zeros is never good data.
- M4. `feedback_one_sample_hole_ok.md`: a window across a one-sample hole counts.
- M5. `feedback_one_fft_per_column.md`: one FFT per spectrogram column; only ever coarser.
- M6. `feedback_verify_archive_once.md`: verify at write; the per-request check is optional and off by default.
- M7. `feedback_archive_data_in_sqlite.md`: archive data stays in SQLite.
- M8. `feedback_bump_preproc_version.md`: when `PREPROC_VERSION` changes.
- M9. `feedback_cancel_keeps_finished_work.md`: a cancel deletes only in-flight files; leave the legacy scratch alone.
- M10. `feedback_e_drive_default.md`: downloads go only to the configured CDF folder.
- M11. `feedback_no_hardcoded_drive.md`: no drive letter is hard-coded; temp files follow the app folder.
- M12. `feedback_time_first_decisions.md`: runtime decides; size comes second.
- M13. `feedback_existing_code_permission.md`: ask before editing existing code; prove the output is unchanged.
- M14. `feedback_no_unilateral_cleanup.md`: never delete symbols that look unused.
- M15. `project_fft_magnitude_bug.md`: the FFT of |B| is intended.
- M16. `project_seam_overlap_data_loss.md`: overlapping file seams are joined as a union (fixed 2026-11-07).
- M17. `project_fft_seam_history_dependence.md`: fill the window or drop it; seam borrowing is the only exception.
- M18. `project_installer.md`: installer layout, the checks, and never shipping the database.
- M19. `project_fft_cache_storage_question.md`: no persistent FFT store.
- M20. `project_csv_census.md`: the CSV census and its stop rule.
- M21. `project_mms_sample_rates.md`: sample rates for scb, dce, schb and FGM.
