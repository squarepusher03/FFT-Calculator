# Installer-only tests

**This suite tests `FFTCalculator-Setup-<version>.exe` and nothing else.** When the job is "test the installer", this is
the suite to run, and the only one. (Graham, 2026-12-20: "write a new test suite exclusively for the installer and work
with that. It should be apparent to other agents that it's exclusively for the installer.")

```
installer/setup_only_tests/run                  # every case, about 45 minutes
installer/setup_only_tests/run --cases quick    # the file, every refusal, one default install: about 15 minutes
installer/setup_only_tests/run --cases wizard   # one case, or several: refuse,wizard
```

The report is `<lab>/runs/setup-only-<time>/report.md`, with Setup's own logs and pictures of the wizard beside it.

## Rules for whoever edits this

- **In:** what Setup does, from its first check to its exit: refusals, the wizard, the files, settings, registry entries
  and shortcuts it writes, reinstalls, upgrades, being killed, and starting the app from its last page.
- **Out:** the uninstaller, what the app does once open, the archive, downloads, FFTs, `make` targets. Do not add them
  here. The older, wider tests are `installer/checks/` and `vm/*_test.py`; this suite imports nothing from them.
- **Only in the VM.** `guest_cases.ps1` refuses to run outside a vmlab VM. Never run Setup on Graham's PC to test it.
- **One VM at a time.** `run.py` stops if another VM is running or memory is short.
- **A hung guest is rerun once.** A guest that sends no heartbeat for 5 minutes has hung, by its own VBox.log
  (`vmlab.GuestHung`); that says nothing about Setup. Its screen, stall signs and VBox.log go to `hang-run/`, and the
  whole run is made once more from a clean reset; `report.md` says so.
- **No uninstaller between cases.** A case starts by wiping FFTCalculator by hand (`Wipe`), so a fault in the uninstaller
  can neither break nor hide an installer result.
- A refusal must give its own reason in Setup's log and write nothing. An install is compared file by file (SHA-256)
  with the build's `stage/`.

## The cases

| Case | What it proves |
|---|---|
| `file` | The exe is the built one, carries its version, starts without admin rights |
| `refuse` | Every folder Setup must refuse, for the program and for the database; the lock held; a newer version installed |
| `fresh` | A default install: every file, settings, registry, shortcuts, Python and packages; a second Setup at once is refused |
| `time` | In a time zone whose date is not UTC's: every time a user sees is local; the bytecode stays valid as the PC changes zone; the longest database path |
| `held` | Over an install: a file held open, a second folder, the lock. Nothing changes |
| `reinstall` | Settings that cannot be written (exit 10); then a used install keeps its settings and database |
| `unicode` | Greek, CJK, emoji and punctuation at the longest length; a kept database on exFAT |
| `killed` | Setup killed in a first install and in a reinstall; running it again finishes both |
| `upgrade` | From 2026.12.28, with an unreadable settings file and the user's own file in the database folder |
| `legacy` | Over the first, flat folder layout, with the program on exFAT |
| `wizard` | The pages by hand: mistakes, Back, Cancel, Cancel while copying, Finish and the app starting |
