# vmlab: FFTCalculator's test VMs

`vmlab` builds and drives test machines that are laid out unlike the development PC, so the app, its Setup and its
uninstaller can be tried where nothing matches this PC: no E: or F: drive, DVD drives moved off D:, user names with
spaces and non-ASCII characters, a FAT32 or exFAT drive, and other locales, code pages and time zones. Each VM installs
itself unattended from a profile in `profiles.toml`. A snapshot then lets every test start from the same clean machine.

**Nothing of this PC is linked into a VM** (Graham, 2026-12-14: "The VM should not be linked up to any external
resources, as the point of it is to simulate a fresh environment to install the app on"): no shared folder, no network
drive, no clipboard or drag and drop, NAT without this PC's localhost, and after the build no CD from here and no serial
port. A VM has the internet through NAT, as a fresh PC on a home network does. vmlab drives it through the Guest
Additions' guest control only.

It uses VirtualBox. This PC runs Windows 11 Home, which has neither Hyper-V Manager nor Windows Sandbox, and
VirtualBox is already installed. VirtualBox is free and scriptable, runs Windows 7, 10 and 11 and Ubuntu guests, and
takes snapshots. Nothing else needs installing: the tool is standard-library Python under the repo's venv, and the ssh
it uses is the copy Windows ships with.

## Quick start

From the repo, in cmd or PowerShell (`vm\vmlab ...`) or in WSL (`vm/vmlab ...`):

```
vm/vmlab init                  # once: the lab goes in <the folder above cdf_dir>\vmlab (or: vm/vmlab init D:\anywhere)
vm/vmlab build ubuntu2604      # downloads Ubuntu's cloud image (checked against Ubuntu's SHA256SUMS), installs, snapshots
vm/vmlab build win11           # after putting a Windows 11 ISO in <cdf_dir>\_vmlab_downloads\isos (see below)

vm/vmlab reset win11           # back to the clean 'base' snapshot, started; do this before each test
vm/vmlab check win11           # reset, copy in the newest Setup + installer checks, run `make.py check` on the VM's desktop
vm/vmlab check win11 check-all # ... any make.py target; the reports land in <lab>\runs\
vm/vmlab-dryrun win11          # reset, Setup only into Downloads, install, one day of FFT work, uninstall (below)
vm/vmlab run win11 -- cmd /c dir Q:\              # any command, as the test user (--admin, --desktop, --cwd)
vm/vmlab push win11 dist\thing.exe "C:\Users\Public"   # files in
vm/vmlab pull win11 "Q:\FFTCalculator\installer_build\tests" .\results   # files out
vm/vmlab up win11 --gui        # see the test VM's screen (to use a VM by hand: vm/vmlab-manual, below)
vm/vmlab list                  # every profile, whether its VM exists, its snapshots
```

`vm/vmlab.py` documents every command. Builds and runs are headless unless `--gui` is given, so nothing appears on
the desktop. `vmlab screenshot <profile>` shows what a headless VM is doing.

## Two VMs: the automated tests' and one for use by hand

Graham, 2026-12-28: "I suggest making a method of doing your own automated testing and another of allowing me to
manually test".

| | automated | by hand |
|---|---|---|
| VM | `vmlab-win11` | `vmlab-win11-manual`, a linked clone of `vmlab-win11`'s `base` |
| used by | `vm/vmlab`, `installer/setup_only_tests/run`, `installer/uninstall_only_tests/run`, `app_only_tests/run` | Graham, in a window on this desktop |
| state | back to `base` before every run; nothing kept | `clean` (fresh Windows) and `ready` (Setup installed, a week of MMS data downloaded); changed freely in between |
| window | none (headless) | VirtualBox's window |
| nudged (VirtualBox #1003) | by the test's own process while it runs | by a process of its own, started by `open`, until the VM is off |

```
vm/vmlab-manual create                     # once: the clone and its 'clean' snapshot (seconds)
vm/vmlab-manual prepare <setup.exe>        # from 'clean': install, download MMS1 B, E and FGM for 2019-08-12..18
                                           #   (--start, --days, --probe), shut down, snapshot 'ready'
vm/vmlab-manual open --at ready            # back to 'ready' and open it in a window; plain `open` keeps its state
vm/vmlab-manual close                      # shut it down (its own Start menu does the same)
vm/vmlab-manual status                     # off or running, snapshots, nudge
vm/vmlab-manual shortcuts                  # once: the two shortcuts below on this PC's desktop and Start menu
```

**To open it: double-click "FFTCalculator manual VM" on the desktop** (or Start, type "manual VM", Enter). Its window closes by itself once the VM is open and stays open only on an error. "FFTCalculator manual VM - back to ready" goes back to 'ready' first and asks before it does. Closing the VM's window shuts Windows down in it; saving the machine state is not offered. The shortcuts point into the repo: run `shortcuts` again after the repo folder moves. Double-clicking `vm\vmlab-manual.cmd` runs `open` too. Open the manual VM this way, not from VirtualBox Manager: a VM
started there is not nudged and can stall for minutes. One VM at a time: `open` and `prepare` refuse while another
vmlab VM runs, and every automated test refuses to start while the manual VM runs (`vmlab.refuse_beside_manual`).
The clone shares `vmlab-win11`'s `base` disk: run `vm/vmlab-manual destroy` before deleting or retaking `base`.
`prepare` downloads in the VM as the event window's Find events does (`guest/windows/manual_download.py`), then runs
Find events over the week once, so the presentation's Find events downloads nothing.

## The machines

| Profile | OS | Test user (profile folder) | Drives and paths | Locale |
|---|---|---|---|---|
| `win11` | Windows 11, UEFI, TPM 2.0 | `张伟 Test` (`C:\Users\张伟 Test`), standard user | `C:` system; `Q:` NTFS "Daten Ω"; `R:` exFAT "USB STICK"; DVDs at `T:` `U:` `V:` | en-US, code page 1252, Pacific time |
| `win10` | Windows 10, BIOS | `Zoë Ångström`, standard user | `C:`; `D:` NTFS; `M:` FAT32 (no ACLs, 2-second time stamps); DVDs at `W:` `X:` `Y:` | de-DE (decimal comma), W. Europe time |
| `win7` | Windows 7 SP1, BIOS | `Test User`, standard user | `C:`; `G:` NTFS; DVDs at `Y:` `Z:` `X:` | en-GB, GMT |
| `ubuntu2604` | Ubuntu 26.04 LTS + GNOME (Wayland; X11 apps via Xwayland) | `tester`, home `/home/Zoë Ångström` | `/mnt/Data Ω` ext4; `/media/USB STICK` FAT32 | de_DE.UTF-8, Berlin time |
| `ubuntu2404` | Ubuntu 24.04 LTS + GNOME (X11) | `tester`, home `/home/tester` | `/data` ext4 | en_US.UTF-8, New York time |

Every VM also has an administrator, `vmlab`. Both accounts use the lab's password (`<lab>\vmlab.json`). The test user
logs on to the desktop automatically, so `--desktop` runs and `check` happen on a real, visible desktop. A guest
process started any other way runs in a session with no desktop. On Windows, `run --admin` runs as `vmlab` but not
elevated: a Guest Additions logon under UAC gets the filtered token, as a double-clicked program would. FFTCalculator's
Setup is per-user and needs no elevation.

`vmlab snapshot` shuts the VM down first and saves its disks. VirtualBox cannot save a running VM's memory while
Hyper-V is on: a live snapshot crashed the VM on 2026-12-09. `vmlab pull` adds to the host folder and never replaces
anything already there.

To change a machine, edit its table in `profiles.toml` and `vmlab build <profile> --force`. Each disk must have its own size: the guest
tells its disks apart by size.

## Where each OS comes from

Downloads go in `<cdf_dir>\_vmlab_downloads\`, beside the installer build's `_installer_downloads`
(`E:\FFTCalculator\pydata\_vmlab_downloads` on Graham's PC). Windows ISOs are put in its `isos\` folder by hand. The file
name has to match the profile's `iso` pattern (`*Win*11*.iso`, `*Win*10*.iso`, `*Win*7*.iso`), or pass
`vmlab build <profile> --iso <file>`.

| OS | Source | Notes |
|---|---|---|
| Windows 11 | [Microsoft Evaluation Center, Windows 11 Enterprise](https://www.microsoft.com/en-us/evalcenter/evaluate-windows-11-enterprise) (90-day evaluation, no key) or [Microsoft's Windows 11 download page](https://www.microsoft.com/software-download/windows11) | The evaluation ISO holds one edition: `image_index = 1` and no key, as the profile has them. The consumer ISO holds several: `vmlab iso-info <iso>` shows what VirtualBox sees, then set `image_index` to the edition (Pro is usually 6) and `product_key` to Microsoft's generic install key for it (Pro: `VK7JG-NPHTM-C97JM-9MPGT-3V66T`; it installs but does not activate). |
| Windows 10 | [Microsoft's Windows 10 download page](https://www.microsoft.com/software-download/windows10) or the Evaluation Center's Windows 10 Enterprise LTSC | As for Windows 11. Windows 10 is out of support since 2025-10-14, but many lab PCs still run it. |
| Windows 7 | Your own SP1 ISO. Microsoft no longer offers one. | Guest Additions (which carry `run`, `push` and `pull`) need SHA-2 code signing. Use an ISO with updates built in, or put KB4490628 and KB4474419 (`.msu`, from the [Microsoft Update Catalog](https://www.catalog.update.microsoft.com/)) in `isos\win7-updates\`, and the build installs them first. |
| Ubuntu | `vmlab fetch <profile>` (or the first build): Ubuntu's official cloud image from cloud-images.ubuntu.com | Checked against Ubuntu's SHA256SUMS. The build installs `ubuntu-desktop-minimal` on it, so it needs the internet (about 15-30 minutes). |

Unactivated Windows works for testing: it shows a watermark and locks the personalisation settings.

## What the results will say on each OS

- **Windows 10 and 11** are what Setup supports (`MinVersion=10.0`, 64-bit). `vmlab check` runs the same
  `installer/make.py` targets as on this PC, under the Python the installer build downloaded (NuGet's `python`
  3.12.10, already checked against NuGet's SHA-512), with the repo's `installer\` copied into the test user's profile
  and `cdf_dir` on the VM's first extra disk (`Q:\FFTCalculator\pydata` on `win11`). Checks that need Graham's archive or
  the 11-23 parity baseline skip themselves, as on any other PC. `--with-stage` also copies the build's `stage\`
  (750 MB), for the matrix's file-by-file comparison.
- **Windows 7** cannot run Setup: it says `MinVersion=10.0`, and Python 3.12 does not run on Windows 7. `vmlab check
  win7` runs Setup silently with a log and copies the log back, which shows what a Windows 7 user meets.
- **Ubuntu**: FFTCalculator has no Linux installer yet. `vmlab stage ubuntu2604` copies the app's source to the test
  user's home, and `vmlab run` runs it. The VMs are ready for a Linux package when one exists.

## macOS

There is no macOS VM in this lab, for a legal reason. Apple's macOS licence allows virtual machines only on
Apple-branded hardware, so a macOS VM on this Windows PC would break it. The ways to test on macOS:

- **A Mac** (any Apple silicon Mac). [Tart](https://tart.run) (`brew install cirruslabs/cli/tart`) runs macOS VMs
  from ready-made images over ssh, the same model vmlab uses for Ubuntu. [UTM](https://mac.getutm.app) is the
  free graphical choice.
- **GitHub Actions' macOS runners**, free for public repositories and billed per minute for private ones.
- **A rented cloud Mac** (AWS EC2 Mac, MacStadium, Scaleway), billed by the hour or day.

FFTCalculator has no macOS build yet either: Setup is Windows-only, and the app has not been run on macOS.

## How a build works

1. `vmlab build` creates the VM in `<lab>\vms\vmlab-<profile>` with its OS disk, the profile's extra disks (each its own
   size) and a serial port written to `serial.log`.
2. It writes a **seed CD** (`seed.iso`; `isofs.py` writes ISO 9660 with Joliet names, standard library only):
   - Windows: `autounattend.xml` (Windows Setup reads it from any drive) plus `provision.ps1`;
   - Ubuntu: cloud-init's `user-data` and `meta-data` on a CD labelled `cidata`.
3. Windows installs itself from the ISO. At the first logon `guest/windows/provision.ps1` (PowerShell 2.0 and up, so
   Windows 7 too) does the rest, as SYSTEM, one step per boot:
   - Windows 7's updates, if any were given;
   - Guest Additions, then the DVD letters and the extra disks (diskpart);
   - the test user, as a standard user;
   - power settings (never sleep), Windows Update off, and autologon for the test user;
   - `C:\vmlab-io`, vmlab's own folder in the VM (writable by Users), where its scripts and transfers land;
   - a final check of every drive, the user's profile folder and the Guest Additions, and that the VM sees no host
     shared folder (`VBoxControl sharedfolder list`) and no network drive.

   Ubuntu boots the cloud image; cloud-init makes the users, installs the packages, and runs
   `guest/linux/provision.sh` (disks, GDM autologin, no screen lock).
4. Progress lines (`VMLAB ...`) go to the serial port, and the build prints them as they come. The last is
   `VMLAB DONE ok` (or `DONE fail: <reasons>`); then the guest powers off.
5. The installer ISO, the seed and the Guest Additions CD come out (the DVD drives stay, keeping their letters), the
   serial port is switched off, and the VM is saved as snapshot `base`. `<lab>\vms\vmlab-<profile>\build_report.json` keeps every progress line.

Windows Update is off in the built machines, so a VM stays exactly as it was built. Rebuild (`--force`) to get a
newer Windows. Ubuntu's unattended upgrades are off and cloud-init is disabled once provisioned, for the same reason.

## Talking to a VM

- **Windows:** through the Guest Additions' guest control only (since 2026-12-14; before, a shared folder). Each
  command is a PowerShell script (UTF-8, so CJK and accented paths survive) copied into the VM's `C:\vmlab-io`
  (`guestcontrol copyto`) and run there; it deletes itself as it starts. Files cross as one zip each way (`copyto` /
  `copyfrom`, staged in `<lab>\cache\io-<profile>`), which keeps Unicode names. `--desktop` runs the command as a
  one-off scheduled task, "only when the user is logged on", which puts it on the test user's visible desktop; its
  output and exit code are files in `C:\vmlab-io`, read from here by guest control.
- **Ubuntu:** ssh with the lab's key to `127.0.0.1:<ssh_port>` (VirtualBox forwards it to the VM; it is reachable
  from this PC only). `--desktop` takes the logged-on session's own `DISPLAY`, `WAYLAND_DISPLAY` and `XAUTHORITY`
  from its systemd user manager. On 26.04 that is Wayland plus Xwayland on `:0`; 26.04's GNOME has no X11 session.

## Resources

A Windows VM takes 20-40 GB of disk once built, plus whatever its snapshots add, and Ubuntu with its desktop about
10 GB. They need 3-6 GB of RAM each while running. On this 32 GB PC, run one or two at a time. Because WSL2 keeps Hyper-V
on, VirtualBox runs VMs through the Windows Hypervisor Platform (its turtle icon). This works, a little slower than
VirtualBox's own engine.

## Known problems

VirtualBox (7.0.0 here until 2026-12-14, the first 7.0 release, October 2022; now 7.2.22) runs these VMs through the
Windows Hypervisor Platform, because WSL2 keeps Hyper-V on. On 2026-12-09 that backend misbehaved in four ways. vmlab
works around each one:

| Seen | vmlab's workaround |
|---|---|
| `showvminfo` straight after a change never returned, and left the VM's session locked | state comes only from `list vms` / `list runningvms`; every VBoxManage call has a time limit and a clear message |
| A boot stalled for good ("soft lockup - CPU#1 stuck for 559s"): 2 of 10 boots with 2 vCPUs. With 1 vCPU, 4 of 4 boots never answered | a VM vmlab started is restarted once if it has not answered (5 min Linux, 10 min Windows); this recovered the second stall in 335 s |
| A guest that had finished shutting down never switched off (its halted vCPU slept 3.6 h) | 5 minutes after the guest's `DONE`, vmlab presses ACPI, then switches it off |
| A live snapshot crashed the VM (Guru Meditation, `VERR_IEM_INSTR_NOT_IMPLEMENTED`) | `vmlab snapshot` shuts the VM down and saves its disks; `power_off` always ends a crashed session |
| (2026-12-14) Windows 11 26H2's setup bugchecked 7.5 s into boot, `HAL_INITIALIZATION_FAILED` (0x5C), seen in VBox.log as "Guest indicates a fatal condition" | Windows VMs get `--hpet on` |
| (2026-12-14) With HPET on, Windows 11 on 7.0.0 was not usable: two installs hung for good (one vCPU at a fixed RIP with interrupts off, the other halted); with `--paravirt-provider none` the guest stalled for minutes (VBox.log "TM: Giving up catch-up attempt at a 544 s lag") until a host call into the VM (a screenshot) woke it; and with frequent host calls VBoxHeadless died three times with 0xC0000409 | none in vmlab: Graham chose to upgrade VirtualBox to 7.2.22 (evidence: `<lab>\runs\win11-attempt*-2026-12-14\`) |

To clear a wedged VirtualBox by hand: with no VM running, end `VBoxSVC.exe` in Task Manager.

VirtualBox was updated to **7.2.22** on 2026-12-14; Windows 11 then built in 26-28 minutes with no stall, crash or
bugcheck. The workarounds above stay. 7.2 brought its own differences:

| Seen on 7.2.22 (2026-12-14) | vmlab's answer |
|---|---|
| The upgrade stopped at "Removing applications", asking for 7.0.0's package: Windows had lost its cached copy (`C:\Windows\Installer\*.msi`) | Oracle's 7.0.0 installer, checked against Oracle's SHA256SUMS; its MSI taken out of the .exe without running it, named as Windows asked, and given at the prompt |
| `guestcontrol copyto --target-directory=C:\vmlab-io <file>` fails: "Destination ... already exists and is a directory" (copyfrom too). 7.0 took it | `_copy_in`/`_copy_out` name the destination file in full |
| The Guest Additions put `VBoxControl.exe` in `System32`, no longer in their own folder, so the shared-folder check found nothing ("unknown") | provisioning and the dry run look in both places; not knowing now fails the build's verify step |
| `base` had NAT's localhost access on (`<NAT localhost-reachable="true"/>`, VBox.log `LocalhostReachable 1`) although the build set it off: 7.2.22 rewrites a snapshot's stored NAT as "true" at a later settings save (a fresh `base` was `<NAT/>`, and "true" after one reset and run), and the dry run found this PC's localhost (10.0.2.2:445) reachable | `isolate()` sets clipboard, drag and drop and NAT localhost off again before every start (all go through `bring_up`) and before `base` is taken; the build reads the `.vbox` after taking `base` and fails if anything of this PC is reachable; the dry run probes it live |
| A shell started before the upgrade keeps the old `VBOX_MSI_INSTALL_PATH` (WSL takes Windows' environment when it starts), which vmlab read before the registry | `vbox_dir()` takes an environment path only when `VBoxManage.exe` is there, else the registry's `InstallDir` (2026-12-14; checked from a shell still holding 7.0.0's `C:\` path) |

Other notes:
- The Windows answer file holds the lab password in plain text, and Windows keeps a copy in `C:\Windows\Panther`.
  These are test machines on VirtualBox's private NAT network. Don't reuse the password.
- The two `<inaccessible>` entries in VirtualBox's list predate vmlab; vmlab leaves them alone.

## What has been proven, and where

2026-12-09/10, on this PC (VirtualBox 7.0.0, Windows 11 Home 25H2 host):
- **`ubuntu2604`, end to end:**
  - built unattended in 8 minutes from Ubuntu's cloud image, its sha256 checked against Ubuntu's list;
  - the seed CD was read by cloud-init (`DataSourceNoCloud [seed=/dev/sr0]`);
  - the home folder is `/home/Zoë Ångström`, the locale `de_DE.UTF-8`, `/mnt/Data Ω` ext4 and `/media/USB STICK` FAT32;
  - the GNOME 50.1 desktop was reached from `--desktop` (Wayland, Xwayland on `:0`).
- **Daily commands on `ubuntu2604`:**
  - `up`, `run` (exit code passed through, `--admin`, `--cwd`, `--desktop`), `push` and `pull` (a 3 MB file
    and Unicode folder and file names, sha256 equal);
  - `pull`'s refusal to overwrite, `screenshot`, `snapshot` (offline), and `reset` (to `base` and to a snapshot,
    the VM clean afterwards);
  - `stage` (source copied, no settings file), `down`, `destroy` (inside `build --force`).
- **Windows:**
  - every profile's answer file parses, and the PowerShell provisioning script parses;
  - the generated settings load in PowerShell with accented names intact;
  - VBoxManage accepts the `win11` VM definition (UEFI, TPM 2.0, three disks, three DVD drives, serial port:
    `build --define-only`).
- `pytest vm/tests`: 24 offline tests (the ISO writer, answer files, cloud-init, profiles, the command line).

2026-12-14, on this PC (VirtualBox 7.2.22 from 16:21; Windows 11 Enterprise Evaluation 26H2 build 26300.9457 guest):
- **`win11` built unattended**, twice: `DONE ok` in 26 and 28 minutes, snapshot `base`; Guest Additions 7.2.22; the
  test user `张伟 Test` (standard user, autologon), `Q:` NTFS "Daten Ω", `R:` exFAT "USB STICK", DVDs at `T:` `U:` `V:`.
- **Isolated** (Graham's rule, above): provisioning reports `host_shared_folders=0` and `network_drives=0`; the dry run
  probes from inside the VM: VBoxControl "Shared Folder mappings (0)", no network drive, this PC's localhost
  (10.0.2.2:445) unreachable, CDAWeb reachable. The `.vbox` has no shared folder, clipboard and drag and drop off.
- **Guest control only**: `run` (`whoami` = `w11-lab\张伟 test`), the transfers of `push`/`pull` (zip through
  `copyto`/`copyfrom`, CJK names intact), desktop runs (scheduled task, output polled).
- **Two dry runs** (`<lab>\runs\win11-dryrun-20261214-170434\` and `-191210\`):
  - Setup 2026.12.10 copied into Downloads (sha256 equal), installed silently (exit 0; 7.3 and 5.7 min), uninstalled
    silently (exit 0; entry, `program\`, `unins000.exe`, HKCU key, shortcuts and processes gone; `data\` kept).
  - **Setup's default folder under a CJK profile: the app cannot read any CDF.** Every file it downloaded into
    `C:\Users\张伟 Test\AppData\Local\Programs\THEMIS-FFT-CALCULATOR\data\pydata` failed validation with
    `CDFError: NO_SUCH_CDF` and was deleted after 5 attempts; 0 events. NASA's CDF library (under spacepy) opens
    files through the ANSI code page (1252 here); the same CDF reads through its 8.3 short path
    (`cjk_path_cdf_test.txt` in the first run's folder). Fixed the same day: the app now reads CDFs with cdflib
    (`cdf_file.py`), below.
  - **Installed in `Q:\FFTCalculator` (`--dir`)**: the app downloaded 502 MB from CDAWeb itself, found the baseline's 2
    events (MMS1 B and E), and both `ffts.csv` are byte-identical to the 11-23 baseline, as are the two bins READMEs.
    The four PNGs differ only on the f_ce curve and its label (0 differing pixels farther than 3 px from it): the VM
    downloaded FGM, and this PC's E: has no MMS1 FGM for that day, so the baseline has no f_ce line. 24 of 25 checks.
- **The CJK fix, proven in the default folder** (`<lab>\runs\win11-dryrun-20261214-204921\`, **25 of 25 checks**,
  29.2 min): Setup 2026.12.14 (the app reading CDFs with cdflib) installed silently into
  `C:\Users\张伟 Test\AppData\Local\Programs\THEMIS-FFT-CALCULATOR` (12.3 min, with this PC busy). The app downloaded
  1,521.5 MB from CDAWeb into its own `data\pydata` there and found 6 events (MMS1, 3, 4, B and E). All 16 output
  files, PNGs with f_ce included, are byte-identical to the 2026-12-14 reference. The uninstall checks all pass.

## A dry run: install, FFT work, uninstall

`vm/vmlab-dryrun <profile> [--day YYYY-MM-DD ...] [--dir Q:\FFTCalculator] [--setup <exe>] [--baseline <folder>] [--no-reset] [--keep]` (`vm/dryrun.py`) does what a user on a fresh
PC would: the VM is reset to `base`; its isolation is checked (no host shared folder, no network drive, this PC's
localhost unreachable, CDAWeb reachable); only the newest Setup goes in, to the test user's `Downloads`; Setup runs
silently on the test user's desktop to its default folder; the installed app's own Python runs one day (default
2017-03-15) through the event window's steps (`guest/windows/fft_dryrun.py`: coverage, download from CDAWeb inside the
VM, find events, Run), with the install's own settings; the output is copied out and compared here, byte for byte,
with the reference; the uninstaller runs silently, and what must be gone (program, entry, registry, shortcuts,
processes) and what must stay (the database folder) is checked. The report goes to `<lab>\runs\<profile>-dryrun-<time>\`.
`--dir` installs into a folder of your choice instead (Setup puts `THEMIS-FFT-CALCULATOR` inside it); `--setup` puts in
that Setup instead of the newest build.

The reference (`<data home>\vmlab_fft_reference_2026-12-14`, `REFERENCE` in `dryrun.py`; `--baseline` gives another) is
`fft_dryrun.run_day` run on this PC for 2017-03-15, MMS1-4, from CDFs downloaded fresh from CDAWeb, FGM included, so its
graphs carry the f_ce line the VM's will. It was made by the code before and after the switch to cdflib, byte-identical
(`_wsl_scratch/cdflib_pipeline_venv.py`). The FFT step runs the probes the reference has for the day, so the inputs
match. The 11-23 baseline it replaced had MMS1 only and no FGM, so no f_ce line.

## The uninstaller test

`vm/vmlab-uninstall-test <profile> [--setup <exe>] [--keep] [--no-fft]` (`vm/uninstall_test.py`, 2026-12-15) runs every uninstall
path a user can take, in the test user's real desktop session (the host's installer checks use a hidden desktop):

- **0.** reset, isolation, canaries (user files next to the install, the database and in Documents), then the BEFORE snapshot.
- **A.** install to the default folder; the dry run's FFT day fills the database.
- **B.** a silent uninstall while the app runs must refuse (the lock: another FFTCalculator program is running), and leave the install whole.
- **C.** the wizard with the app running: confirm, the "is running" box (the app closed through its window, Retry),
  "Also delete the database?" No, "successfully removed".
- **D.** reinstall: the kept database is used (data_root, its CDFs and bytes; the registry ID equals the database's ID
  file, a new one, since Setup writes a new ID into a kept database by design; a 0-byte download where A downloaded,
  output byte-identical to the reference).
- **E.** the wizard with a database file held by another program: Yes to delete, the box names the holder, release, Retry;
  everything gone, no delete-on-reboot.
- **F.** `/DATAROOT` on `Q:\Datenbank Ω 数据` with a read-only file, a path past 260 characters, a CJK name, a hidden file
  and a junction out; silent `/DELETEDATABASE`; the junction's target survives.
- **G.** Inno's temp copy cleaned up; the AFTER snapshot against BEFORE (profile, `Q:`, `R:`, HKCU, HKLM uninstall keys,
  scheduled tasks, delete-on-reboot): nothing of FFTCalculator's, Python's, Qt's, matplotlib's or Inno's left. Windows'
  own records of what ran (UserAssist, MuiCache, Recent, `UFH\SHC`...) are listed apart, and so are the keys and tasks
  Windows and OneDrive add meanwhile.

`--no-fft` puts three 4 MB stand-in CDFs in the database in place of the FFT day (for when CDAWeb is down) and skips
D's download and output checks.

**Proven 2026-12-15** on Setup 2026.12.14 in the win11 VM: `win11-uninstall-20261215-081529`, 45 of 45 checks, 36.0
min, from a clean reset, `--no-fft` (CDAWeb answered nothing from 04:20 to past 08:15). All four wizard boxes of C and
E answered by their rules, with PNGs; the held-file box names `Windows PowerShell (process 616, ...)`; F's odd files
and junction gone, the junction's target unchanged; the audit finds nothing of ours on 2,186 → 6,962 entries (the rest
is Windows and OneDrive). Still to run: the same without `--no-fft`, for D's 0-byte download and output proofs.

Dialogs are answered by `guest/windows/uninstall_ui.ps1` (Win32 calls only, by a rule on the text). Each is
recorded with its text and a PNG. A dialog no rule fits fails the scenario. The snapshot is `guest/windows/snapshot.ps1`,
which reads through `\\?\`. Report: `<lab>\runs\<profile>-uninstall-<time>\`: `report.json`, `audit.json`, `ui_*\dialogs\`,
`snap_*\`, `logs\`.

## Files

| File | What it is |
|---|---|
| `vmlab.py` | the command line (VirtualBox, guests, staging FFTCalculator's checks) |
| `vmlab.cmd`, `vmlab` | run it with the repo's venv from cmd/PowerShell, or from WSL (WSL paths are translated) |
| `profiles.toml` | the machines |
| `seeds.py` | `autounattend.xml`, the Windows provisioning settings, cloud-init's `user-data` |
| `isofs.py` | the seed CD writer and reader (ISO 9660 + Joliet) |
| `guest/windows/provision.cmd`, `provision.ps1` | Windows' first-logon provisioning |
| `guest/linux/provision.sh` | Ubuntu's provisioning |
| `dryrun.py`, `vmlab-dryrun`, `vmlab-dryrun.cmd` | the dry run (install, FFT work, uninstall) in a Windows VM |
| `guest/windows/fft_dryrun.py` | the dry run's FFT step, run by the installed app's own Python in the VM |
| `uninstall_test.py`, `vmlab-uninstall-test`, `vmlab-uninstall-test.cmd` | the uninstaller test (scenarios A-G above) |
| `guest/windows/uninstall_ui.ps1`, `snapshot.ps1` | its dialog driver (Win32: WM_GETTEXT, WM_COMMAND) and its before/after snapshot |
| `guest/windows/app_close_probe.py` | starts the installed app as its launcher does, logging its threads and exit (a `start_app` option, for diagnosis) |
| `manual.py`, `vmlab-manual`, `vmlab-manual.cmd` | the VM for use by hand (above) |
| `guest/windows/manual_install.ps1`, `manual_download.py` | its Setup step and its week of MMS data, run in the VM |
| `tests/test_vmlab.py` | offline tests: the CD writer, the seeds, the profiles (`pytest vm/tests`) |
