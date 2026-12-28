<#
vm/installer_test.py's hands in the VM, on the test user's own desktop (a vmlab desktop task): the session a user's
double-click runs in, where the app's and the archive's mutexes (Local\, per session) live. Win32 and .NET only.

  powershell -File installer_ui.ps1 -Plan <plan.json> -Out <result.json>

Steps, in order; each records what it saw:
  {"op": "start_lnk", "lnk": <.lnk>, "app": <THEMIS-FFT-CALCULATOR folder>, "title": <regex>, "shot": <png name>}
      opens the shortcut as a double-click does (ShellExecute) and waits up to 240 s for a window of the app's own
      processes (those from <app>\program) whose title fits
  {"op": "start_cmd", "file": <exe>, "args": [...], "cwd": ..., "stderr": <file>, "app": ..., "title": ..., "shot": ...}
      the same wait (up to timeout_s, 600 s), for a command line of our own; its stderr into a file
  {"op": "hold_archive", "app": ..., "db": <archive file>, "tag": ...}
      the installed Python, hidden, opens the archive through the app's own preproc_archive._connect (which takes the
      one lock) and keeps it open until release
  {"op": "release", "tag": ...}
  {"op": "silent", "tag": ..., "file": <exe>, "args": [...], "timeout_s": 900, "wait_uninstall": <entry key or null>}
      starts it, waits; exit code. With wait_uninstall: also until the entry, the file and Inno's temp copy are gone
  {"op": "close_app", "app": ...}       WM_CLOSE to its windows, as the X does; waits up to 120 s for it to exit
  {"op": "wizard", "tag": ..., "file": <exe>, "args": [...], "rules": [...], "timeout_s": 900}
      answers the dialogs of the program and of Inno's uninstaller copy. Each dialog is recorded with its text, its
      buttons, Windows' default button (DM_GETDEFID: what Enter presses) and a PNG. rules: the first whose "match"
      (regex on the text) fits is applied: {"id", "match", "press": "Yes|No|OK|Retry|Cancel|DEFAULT"}; DEFAULT presses
      the default button, exactly as Enter does. A dialog no rule fits is answered Cancel/No/OK and counted unexpected.
#>
param([Parameter(Mandatory)][string]$Plan, [Parameter(Mandatory)][string]$Out)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class W2 {
    delegate bool EnumProc(IntPtr h, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent, EnumProc f, IntPtr p);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr h);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, StringBuilder l, uint f, uint ms, out IntPtr r);
    [DllImport("user32.dll")] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, IntPtr l, uint f, uint ms, out IntPtr r);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    public class Win { public long Handle; public string Class; public string Title; public uint Pid; }
    public class Ctl { public long Handle; public string Class; public string Text; public int Id; public bool DefStyle; }
    public static string Text(IntPtr h) {
        IntPtr n;
        if (SendMessageTimeout(h, 0x000E, IntPtr.Zero, IntPtr.Zero, 2, 2000, out n) == IntPtr.Zero) return "";
        var b = new StringBuilder(n.ToInt32() + 1); IntPtr got;
        if (SendMessageTimeout(h, 0x000D, new IntPtr(b.Capacity), b, 2, 2000, out got) == IntPtr.Zero) return "";
        return b.ToString();
    }
    // DM_GETDEFID: HIWORD DC_HASDEFID (0x534B), LOWORD the default push button's ID; -1 when the dialog has none.
    public static int DefId(long dlg) {
        IntPtr r;
        if (SendMessageTimeout(new IntPtr(dlg), 0x0400, IntPtr.Zero, IntPtr.Zero, 2, 2000, out r) == IntPtr.Zero) return -1;
        long v = r.ToInt64();
        return ((v >> 16) & 0xFFFF) == 0x534B ? (int)(v & 0xFFFF) : -1;
    }
    public static bool Command(long dlg, int id) { return PostMessage(new IntPtr(dlg), 0x0111, new IntPtr(id & 0xFFFF), IntPtr.Zero); }
    public static List<Ctl> Children(long parent) {
        var r = new List<Ctl>();
        EnumChildWindows(new IntPtr(parent), (h, p) => {
            if (!IsWindowVisible(h)) return true;
            var c = new StringBuilder(256); GetClassName(h, c, 256);
            // BS_DEFPUSHBUTTON (1) in the low nibble of a button's style
            r.Add(new Ctl { Handle = h.ToInt64(), Class = c.ToString(), Text = Text(h), Id = GetDlgCtrlID(h),
                            DefStyle = (GetWindowLong(h, -16) & 0x0F) == 1 });
            return true;
        }, IntPtr.Zero);
        return r;
    }
    public static List<Win> Top() {
        var r = new List<Win>();
        EnumWindows((h, p) => {
            if (!IsWindowVisible(h)) return true;
            var c = new StringBuilder(256); GetClassName(h, c, 256);
            var t = new StringBuilder(512); GetWindowText(h, t, 512);
            uint pid; GetWindowThreadProcessId(h, out pid);
            r.Add(new Win { Handle = h.ToInt64(), Class = c.ToString(), Title = t.ToString(), Pid = pid });
            return true;
        }, IntPtr.Zero);
        return r;
    }
}
'@

$planData = Get-Content -LiteralPath $Plan -Raw -Encoding UTF8 | ConvertFrom-Json
$dir = Split-Path -Parent $Out
$shots = Join-Path $dir 'shots'
[IO.Directory]::CreateDirectory($shots) | Out-Null
$result = [ordered]@{ steps = @(); errors = @() }
$t0 = Get-Date
$holders = @{}
function Now { [math]::Round(((Get-Date) - $t0).TotalSeconds, 1) }
function Save { $result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $Out -Encoding UTF8 }

function AppProcs([string]$app) {
    $prog = (Join-Path $app 'program') + '\'
    @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prog, [StringComparison]::OrdinalIgnoreCase) })
}
function IsInno([string]$name) { return $name -match '^(unins\d{3}|_unins|_iu|FFTCalculator-Setup|is-)' }

function Shot($w, [string]$name) {
    try {
        $r = New-Object W2+RECT
        if (-not [W2]::GetWindowRect([IntPtr]$w.Handle, [ref]$r)) { return $null }
        $wd = $r.Right - $r.Left; $ht = $r.Bottom - $r.Top
        if ($wd -lt 1 -or $ht -lt 1) { return $null }
        $bmp = New-Object System.Drawing.Bitmap $wd, $ht
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.CopyFromScreen($r.Left, $r.Top, 0, 0, $bmp.Size)
        $p = Join-Path $shots $name
        $bmp.Save($p, [System.Drawing.Imaging.ImageFormat]::Png); $g.Dispose(); $bmp.Dispose()
        return $name
    } catch { return $null }
}

function StartLnk($s) {
    $rec = [ordered]@{ op = 'start_lnk'; tag = $s.tag; t = (Now); lnk = $s.lnk; lnk_exists = (Test-Path -LiteralPath $s.lnk) }
    $sh = New-Object -ComObject Shell.Application
    $f = $sh.Namespace((Split-Path -Parent $s.lnk)).ParseName((Split-Path -Leaf $s.lnk))
    if ($f) { $l = $f.GetLink; $rec.target = $l.Path; $rec.arguments = $l.Arguments; $rec.workdir = $l.WorkingDirectory }
    Start-Process -FilePath $s.lnk
    $deadline = (Get-Date).AddSeconds(240); $win = $null
    while ((Get-Date) -lt $deadline -and -not $win) {
        $pids = @(AppProcs $s.app | ForEach-Object { [uint32]$_.ProcessId })
        $win = [W2]::Top() | Where-Object { $pids -contains $_.Pid -and $_.Title -match $s.title } | Select-Object -First 1
        if (-not $win) { Start-Sleep -Milliseconds 500 }
    }
    $rec.seconds = [math]::Round((Now) - $rec.t, 1)
    $rec.window = $(if ($win) { $win.Title } else { $null })
    $rec.window_class = $(if ($win) { $win.Class } else { $null })
    $rec.processes = @(AppProcs $s.app | ForEach-Object { "$($_.ProcessId) $($_.Name) $($_.CommandLine)" })
    if ($win) { Start-Sleep -Seconds 3; $rec.shot = Shot $win $s.shot }
    # Other windows the app shows (an error box from the launcher would be one)
    $rec.other_windows = @([W2]::Top() | Where-Object { $pids -contains $_.Pid -and $_.Title -and ($_.Title -notmatch $s.title) } | ForEach-Object { "$($_.Title) ($($_.Class))" })
    return $rec
}

# CPU seconds used so far by Defender's engine (MsMpEng; perf counters, readable without elevation) and by all CPUs
# busy, for the start's breakdown: Python's own CPU, Defender's, and the rest waiting (2026-12-16).
function CpuNow {
    $procs = @{}
    foreach ($q in @(Get-CimInstance Win32_PerfRawData_PerfProc_Process -ErrorAction SilentlyContinue)) {
        if ($q.Name -ne '_Total' -and $q.Name -ne 'Idle') { $procs["$($q.Name)"] = [double]$q.PercentProcessorTime / 1e7 } }
    $all = Get-CimInstance Win32_PerfRawData_PerfOS_Processor -Filter "Name='_Total'" -ErrorAction SilentlyContinue
    return @{ msmpeng = $procs['MsMpEng']; procs = $procs;
              idle = $(if ($all) { [double]$all.PercentIdleTime / 1e7 } else { $null }); t = (Get-Date) }
}
# The processes that used the most CPU between two CpuNow samples, "name seconds" (a name#2 is a second process).
function TopCpu($a, $b) {
    @($b.procs.Keys | ForEach-Object { [pscustomobject]@{ n = $_; s = $b.procs[$_] - $(if ($a.procs.ContainsKey($_)) { $a.procs[$_] } else { 0 }) } } |
      Sort-Object s -Descending | Select-Object -First 10 | ForEach-Object { "$($_.n) $([math]::Round($_.s, 1))" })
}

function StartCmd($s) {
    # start_lnk's wait, for a command line of our own (2026-12-16, why the first start is slow): e.g. the installed
    # python.exe -X importtime <launcher>, its stderr (the import times) into a file. Each argument is quoted here:
    # Windows PowerShell 5.1 joins -ArgumentList with spaces as they are, and the default folder holds one.
    $rec = [ordered]@{ op = 'start_cmd'; tag = $s.tag; t = (Now); file = $s.file; args = @($s.args) }
    $sp = @{ FilePath = $s.file; ArgumentList = @($s.args | ForEach-Object { '"' + $_ + '"' }); PassThru = $true }
    if ($s.cwd) { $sp.WorkingDirectory = $s.cwd }
    if ($s.stderr) { $sp.RedirectStandardError = $s.stderr; $sp.RedirectStandardOutput = $s.stderr + '.out' }
    $c0 = CpuNow
    $p = Start-Process @sp
    $rec.pid = $p.Id
    $wait = $(if ($s.timeout_s) { [int]$s.timeout_s } else { 600 })
    $deadline = (Get-Date).AddSeconds($wait); $win = $null
    while ((Get-Date) -lt $deadline -and -not $win -and -not $p.HasExited) {
        $pids = @(AppProcs $s.app | ForEach-Object { [uint32]$_.ProcessId })
        $win = [W2]::Top() | Where-Object { $pids -contains $_.Pid -and $_.Title -match $s.title } | Select-Object -First 1
        if (-not $win) { Start-Sleep -Milliseconds 250 }
    }
    $rec.seconds = [math]::Round((Now) - $rec.t, 1)
    $c1 = CpuNow
    $wall = ($c1.t - $c0.t).TotalSeconds
    $rec.cpu = [ordered]@{ wall_s = [math]::Round($wall, 1);
        python_s = $(try { [math]::Round((Get-Process -Id $p.Id).TotalProcessorTime.TotalSeconds, 1) } catch { $null });
        msmpeng_s = $(if ($null -ne $c0.msmpeng -and $null -ne $c1.msmpeng) { [math]::Round($c1.msmpeng - $c0.msmpeng, 1) } else { $null });
        cpus_busy_s = $(if ($null -ne $c0.idle) { [math]::Round([Environment]::ProcessorCount * $wall - ($c1.idle - $c0.idle), 1) } else { $null });
        top = (TopCpu $c0 $c1);
        uptime_s = [math]::Round(((Get-Date) - (Get-CimInstance Win32_OperatingSystem).LastBootUpTime).TotalSeconds) }
    $rec.window = $(if ($win) { $win.Title } else { $null })
    $rec.exited_early = $p.HasExited
    if ($win) { Start-Sleep -Seconds 2; $rec.shot = Shot $win $s.shot }
    return $rec
}

function HoldArchive($s) {
    $ready = Join-Path $dir "$($s.tag).ready"; $release = Join-Path $dir "$($s.tag).release"
    Remove-Item -LiteralPath $ready, $release -Force -ErrorAction SilentlyContinue
    $py = Join-Path $dir "$($s.tag).py"
    $code = @"
import os, sys, time
app, db, ready, release = sys.argv[1:5]
sys.path.insert(0, os.path.join(app, 'program', 'app'))
import preproc_archive
conn = preproc_archive._connect(db, create=True)
conn.execute('SELECT 1').fetchall()
import instance_lock
open(ready, 'w', encoding='utf-8').write(str(os.getpid()) + '\n' + instance_lock.NAME + ' held=' + str(instance_lock._handle is not None))
while not os.path.exists(release):
    time.sleep(0.2)
conn.close()
"@
    [IO.File]::WriteAllText($py, $code, (New-Object Text.UTF8Encoding $false))
    $pyw = Join-Path $s.app 'program\python\pythonw.exe'
    $q = { param($x) '"' + $x + '"' }
    $p = Start-Process -FilePath $pyw -ArgumentList '-I', (& $q $py), (& $q $s.app), (& $q $s.db), (& $q $ready), (& $q $release) -PassThru
    $deadline = (Get-Date).AddSeconds(120)
    while (-not (Test-Path -LiteralPath $ready) -and (Get-Date) -lt $deadline -and -not $p.HasExited) { Start-Sleep -Milliseconds 200 }
    $holders[$s.tag] = @{ p = $p; release = $release }
    return [ordered]@{ op = 'hold_archive'; tag = $s.tag; t = (Now); pid = $p.Id; ready = (Test-Path -LiteralPath $ready);
                       said = $(if (Test-Path -LiteralPath $ready) { [IO.File]::ReadAllText($ready) } else { $null });
                       exited = $p.HasExited; db_exists = (Test-Path -LiteralPath $s.db) }
}

function Release($s) {
    $h = $holders[$s.tag]
    if (-not $h) { return [ordered]@{ op = 'release'; tag = $s.tag; error = 'no such holder' } }
    Set-Content -LiteralPath $h.release -Value 1
    $ok = $h.p.WaitForExit(30000)
    return [ordered]@{ op = 'release'; tag = $s.tag; t = (Now); ended = $ok; exit_code = $(if ($ok) { $h.p.ExitCode } else { $null }) }
}

function Silent($s) {
    $rec = [ordered]@{ op = 'silent'; tag = $s.tag; file = $s.file; args = @($s.args); t = (Now) }
    $a = @($s.args | Where-Object { $_ })
    $p = Start-Process -FilePath $s.file -ArgumentList $a -PassThru
    $done = $p.WaitForExit([int]$s.timeout_s * 1000)
    $rec.exit_code = $(if ($done) { $p.ExitCode } else { $null })
    $rec.timed_out = -not $done
    if ($s.wait_uninstall) {
        $t = Get-Date
        while (((Test-Path -LiteralPath $s.wait_uninstall) -or (Test-Path -LiteralPath $s.file) -or
                (Get-Process | Where-Object { $_.ProcessName -like '_unins*' -or $_.ProcessName -like '_iu*' })) -and
               ((Get-Date) - $t).TotalSeconds -lt 300) { Start-Sleep -Milliseconds 500 }
    }
    $rec.seconds = [math]::Round((Now) - $rec.t, 1)
    # Any window an Inno process shows during a silent run (there should be none with /SUPPRESSMSGBOXES)
    $rec.inno_windows_left = @([W2]::Top() | Where-Object { $pn = $(try { (Get-Process -Id $_.Pid -ErrorAction Stop).ProcessName } catch { '' }); IsInno $pn } | ForEach-Object { "$($_.Title) ($($_.Class))" })
    return $rec
}

function CloseApp($s) {
    $rec = [ordered]@{ op = 'close_app'; t = (Now) }
    $procs = @(AppProcs $s.app)
    $pids = @($procs | ForEach-Object { [uint32]$_.ProcessId })
    if (-not $pids) { $rec.result = 'no app process'; return $rec }
    $main = $procs | Where-Object { $_.Name -eq 'pythonw.exe' } | Select-Object -First 1
    $ph = $(if ($main) { Get-Process -Id $main.ProcessId -ErrorAction SilentlyContinue } else { $null })
    if ($ph) { $null = $ph.Handle }      # opened now, so its exit code can still be read once it has exited
    $wins = @([W2]::Top() | Where-Object { $pids -contains $_.Pid -and $_.Title -and $_.Class -notmatch 'IME|MSCTFIME' })
    foreach ($w in $wins) { [W2]::PostMessage([IntPtr]$w.Handle, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null }
    $rec.sent_to = @($wins | ForEach-Object { "$($_.Title) ($($_.Class))" })
    $t = Get-Date
    while ((AppProcs $s.app) -and ((Get-Date) - $t).TotalSeconds -lt 120) { Start-Sleep -Milliseconds 300 }
    $rec.seconds = [math]::Round(((Get-Date) - $t).TotalSeconds, 1)
    $rec.closed = -not (AppProcs $s.app)
    if ($ph) { try { $ph.WaitForExit(5000) | Out-Null; $rec.exit_code = $ph.ExitCode } catch { $rec.exit_code = $null } }
    if (-not $rec.closed) { AppProcs $s.app | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; $rec.killed = $true }
    return $rec
}

function Wizard($s) {
    $rec = [ordered]@{ op = 'wizard'; tag = $s.tag; t = (Now); dialogs = @(); unexpected = 0 }
    $a = @($s.args | Where-Object { $_ })
    $p = if ($a.Count) { Start-Process -FilePath $s.file -ArgumentList $a -PassThru } else { Start-Process -FilePath $s.file -PassThru }
    $seen = @{}; $quiet = $null
    $deadline = (Get-Date).AddSeconds([int]$s.timeout_s)
    while ((Get-Date) -lt $deadline) {
        $ipids = @(Get-Process | Where-Object { IsInno $_.ProcessName } | ForEach-Object { [uint32]$_.Id })
        $dlgs = @(if ($ipids.Count) { [W2]::Top() | Where-Object { $_.Class -eq '#32770' -and $ipids -contains $_.Pid } })
        foreach ($w in $dlgs) {
            Start-Sleep -Milliseconds 400
            try { $kids = @([W2]::Children([long]$w.Handle)) } catch { continue }
            $buttons = @($kids | Where-Object { $_.Class -eq 'Button' })
            if (-not $buttons) { continue }
            $text = (@($kids | Where-Object { $_.Class -eq 'Static' -and $_.Text } | ForEach-Object { $_.Text }) -join "`n")
            $key = "$($w.Handle)|$text"
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = 1
            $defid = [W2]::DefId([long]$w.Handle)
            $defbtn = $buttons | Where-Object { $_.Id -eq $defid } | Select-Object -First 1
            $n = $rec.dialogs.Count + 1
            $d = [ordered]@{ n = $n; t = (Now); title = $w.Title; text = $text;
                             buttons = @($buttons | ForEach-Object { $_.Text.Replace('&', '') });
                             button_ids = @($buttons | ForEach-Object { $_.Id });
                             default_id = $defid; default_button = $(if ($defbtn) { $defbtn.Text.Replace('&', '') } else { $null });
                             defpush_style = @($buttons | Where-Object { $_.DefStyle } | ForEach-Object { $_.Text.Replace('&', '') });
                             shot = (Shot $w ("{0}_{1:D2}.png" -f $s.tag, $n)) }
            $rule = $null
            foreach ($r in $s.rules) { if ($text -match $r.match) { $rule = $r; break } }
            if ($rule) {
                $d.rule = $rule.id; $d.pressed = $rule.press
                if ($rule.press -eq 'DEFAULT') { $d.press_ok = ($defid -gt 0) -and [W2]::Command([long]$w.Handle, $defid) }
                else {
                    $b = $buttons | Where-Object { $_.Text.Replace('&', '') -eq $rule.press } | Select-Object -First 1
                    $d.press_ok = [bool]$b -and [W2]::Command([long]$w.Handle, $b.Id)
                }
            } else {
                $rec.unexpected++; $d.rule = 'UNEXPECTED'
                foreach ($want in 'Cancel', 'No', 'OK') {
                    $b = $buttons | Where-Object { $_.Text.Replace('&', '') -eq $want } | Select-Object -First 1
                    if ($b) { $d.pressed = $want; $d.press_ok = [W2]::Command([long]$w.Handle, $b.Id); break }
                }
            }
            $rec.dialogs += $d
            Save
        }
        $running = (-not $p.HasExited) -or (@(Get-Process | Where-Object { $_.ProcessName -match '^(_unins|_iu)' }).Count -gt 0)
        if (-not $running) { if (-not $quiet) { $quiet = Get-Date } elseif (((Get-Date) - $quiet).TotalSeconds -ge 3) { break } } else { $quiet = $null }
        Start-Sleep -Milliseconds 300
    }
    $rec.exit_code = $(if ($p.HasExited) { $p.ExitCode } else { $null })
    $rec.timed_out = -not $p.HasExited
    $rec.seconds = [math]::Round((Now) - $rec.t, 1)
    return $rec
}

try {
    foreach ($s in $planData.steps) {
        switch ($s.op) {
            'start_lnk' { $result.steps += (StartLnk $s) }
            'start_cmd' { $result.steps += (StartCmd $s) }
            'hold_archive' { $result.steps += (HoldArchive $s) }
            'release' { $result.steps += (Release $s) }
            'silent' { $result.steps += (Silent $s) }
            'close_app' { $result.steps += (CloseApp $s) }
            'wizard' { $result.steps += (Wizard $s) }
            'sleep' { Start-Sleep -Seconds ([int]$s.seconds); $result.steps += [ordered]@{ op = 'sleep'; seconds = $s.seconds } }
            default { throw "unknown op $($s.op)" }
        }
        Save
    }
} catch {
    $result.errors += "$_ | $($_.ScriptStackTrace)"
}
foreach ($h in $holders.Values) { if (-not $h.p.HasExited) { Set-Content -LiteralPath $h.release -Value 1; $h.p.WaitForExit(30000) | Out-Null } }
$result.seconds = (Now)
Save
if ($result.errors.Count) { exit 3 }
exit 0
