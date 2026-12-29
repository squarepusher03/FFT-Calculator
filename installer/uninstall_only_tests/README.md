# Uninstaller-only tests

**This suite tests the uninstaller (`unins000.exe`) that FFTCalculator's Setup installs, and nothing else.** When the job
is "test the uninstaller", this is the suite to run, and the only one. (Graham, 2026-12-21: "Remember how I told you to
only test the installer and make it's own test suite? Now do that for the uninstaller.") The installer's own suite is
`installer/setup_only_tests/`.

```
installer/uninstall_only_tests/run                      # every case, about 40 minutes
installer/uninstall_only_tests/run --cases quick        # a default uninstall, every refusal, every reason to keep the database: about 12
installer/uninstall_only_tests/run --cases kept,wizard  # some cases
```

The report is `<lab>/runs/uninstall-only-<time>/report.md`, rewritten after every case, with each case's logs and
pictures of the boxes in a folder beside it. Exit codes: 0 all passed, 1 a check failed, 2 the run was stopped,
3 nothing failed but a case could not be set up.

## Rules for whoever edits this

- **In:** what the uninstaller does, from its first check to the removal of its own temporary copy: refusals, what it
  removes, what it must keep, its boxes and exit codes, being killed, damaged installs.
- **Out:** what Setup does, what the app does once open, the archive, `make` targets. Do not add them here. The older,
  wider tests are `installer/checks/` and `vm/*_test.py`; this suite imports nothing from them.
- **A failed install is never an uninstaller failure.** Setup is only how a case gets something to uninstall. When
  that goes wrong the script throws `SETUP: ...`, and the report lists the case under "Not tested".
- **Only in the VM.** `guest_cases.ps1` refuses to run outside a vmlab VM. Never uninstall anything on Graham's PC to
  test it.
- **One VM at a time.** `run.py` stops if another VM is running or memory is short.
- **A hung guest is rerun once.** A case in which the guest sends no heartbeat for 5 minutes (`vmlab.GuestHung`, by
  its own VBox.log) says nothing about the uninstaller. Its screen, stall signs and VBox.log go to `hang-<case>/`, and
  that case runs once more on a VM reset clean; `report.md` lists it under "Rerun after a guest hang".
- **Between cases an install is wiped by hand** (`Wipe`), never by the uninstaller. What a case makes outside the
  install is named `sot*`, on Q: or R:, so the next wipe finds it.
- **A refusal** must give its own reason in the uninstaller's log and change nothing: files, database, registry,
  shortcuts. **A kept database** must be the same byte for byte. Told to delete it, the uninstaller must say why it did
  not; otherwise it says nothing of it (Graham, 2026-12-21: "It should only mention the DB's presence if it was supposed
  to delete the DB and didn't for some reason").
- **FFTCalculator's own programs are kept out by the lock** (`instance_lock.py`), so that is what `lock` and `refuse`
  test. A stand-in program that never takes the lock proves nothing about it.
- **The lock comes first** (Graham, 2026-12-21: "Mutex should always come first, uninstaller shouldn't make anything
  unless it's absolutely sure the mutex is unlocked"). A refused program ends at once and leaves its message to Windows.
  Inno opens `unins000.dat` for itself alone before the uninstaller's own code runs, so one that waited in a box would
  be in the way of the program that has the lock. All Inno makes before that code runs is its temporary copy in Windows'
  temp folder (and the log `/LOG` asks for).

## Real and light installs

Cases about removing everything run Setup for real. Cases about a decision (a refusal, a reason to keep the database, an
answer in a box) use a *light* install: Setup's own `unins000.exe`, `unins000.dat`, registry entries, shortcuts, `app\`
and settings, put aside from one real install and put back by hand, without `program\python\` (about 6,000 files that
the uninstaller only has to delete). The uninstaller and its log are the real ones, byte for byte.

## The cases

| Case | Install | What it proves |
|---|---|---|
| `default` | real | The registered quiet command, started from the install's own folder, removes a used install and keeps the database; nothing new is left on the PC |
| `lock` | real | With the lock held it says so and ends, holding nothing, so Setup can run with the message still up; the app started while it is open makes nothing and is not in its way |
| `refuse` | light | The lock, each kind of file held open, a working folder, a link in place of the folder, a held CDF or archive: it stops, says why, changes nothing |
| `kept` | light | Told to delete the database, every reason it must not; and two controls where it must |
| `database` | real | `/DELETEDATABASE`: read-only and hidden files, paths over 260 characters, links whose targets must survive |
| `elsewhere` | real | The longest Unicode program folder, the database on exFAT, and the folders Setup made for the program |
| `mine` | real | The user's files, a database folder Setup used but did not take, a folder that was there before |
| `left` | light | A file it may not delete, files opened after it began, two uninstallers at once |
| `damaged` | light | `unins000.dat` missing, cut short or empty; an install half deleted by hand; an odd temp folder |
| `killed` | real | Killed partway: running it again finishes, and so does Setup again followed by an uninstall |
| `upgrade` | real | Installed by 2026.12.28, upgraded, uninstalled |
| `wizard` | both | Every box by hand, its default button and its answers; the real app open, then closed |
