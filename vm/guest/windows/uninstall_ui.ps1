<#
The uninstall test's hands in the VM (vm/uninstall_test.py): runs on the test user's own desktop (a vmlab desktop task),
so it sees the windows a user sees and holds the same session as the app's mutexes. Win32 calls and .NET only: nothing
is installed. A message box's controls are plain Win32 Button and Static windows, read with WM_GETTEXT and pressed with
WM_COMMAND (UI Automation, tried first, showed them as unnamed panes in the VM's session).

  powershell -File uninstall_ui.ps1 -Plan <plan.json> -Out <result.json>

The plan is a list of steps, run in order; the result records every one, every dialog seen (title, text, buttons, the
button pressed, a PNG of it) and the state probes:

  {"op": "start_app", "app": <THEMIS-FFT-CALCULATOR folder>}
      starts the app as its shortcut does (pythonw -I FFTCalculator.pyw from program\app) and waits for its window
  {"op": "probe", "tag": <name>, "app": <folder>}
      the uninstall entry, program\, unins000.exe, the shortcuts, the app's processes
  {"op": "run", "tag": <name>, "file": <exe, or null to attach to a running uninstaller>, "args": [...], "rules": [...], "hold": <file or null>,
   "app": <folder>, "timeout_s": 900}
      starts <file> and answers the uninstaller's dialogs until it and its temp copy have ended. rules: in order, the
      first whose "match" (a regex on the dialog's text) fits and whose "times" is not used up is applied:
      {"id": ..., "match": ..., "press": "Yes|No|OK|Retry|Cancel", "action": "close_app|release_hold|null",
       "required": true|false, "times": 1}
      A dialog no rule fits is pressed out (Cancel, No or OK) and counted as unexpected. "hold": a separate PowerShell
      process opens this file with FileShare None before <file> starts and keeps it until release_hold.
#>
param([Parameter(Mandatory)][string]$Plan, [Parameter(Mandatory)][string]$Out)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class Wins {
    delegate bool EnumProc(IntPtr h, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr p);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr h);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] public static extern IntPtr GetParent(IntPtr h);
    // A dialog button clicked as Windows does it: WM_COMMAND (BN_CLICKED, the button's ID) posted to its dialog, so
    // nothing here waits while the click opens the uninstaller's next box.
    public static bool Click(long button) {
        IntPtr b = new IntPtr(button); int id = GetDlgCtrlID(b); IntPtr dlg = GetParent(b);
        if (id == 0 || dlg == IntPtr.Zero) return false;
        return PostMessage(dlg, 0x0111, new IntPtr(id & 0xFFFF), b);
    }
    public class W { public long Handle; public string Class; public string Title; public uint Pid; }
    public class Ctl { public long Handle; public string Class; public string Text; }
    delegate bool ChildProc(IntPtr h, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent, ChildProc f, IntPtr p);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, StringBuilder l, uint flags, uint ms, out IntPtr r);
    [DllImport("user32.dll")] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, IntPtr l, uint flags, uint ms, out IntPtr r);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    // A control's text from another process: WM_GETTEXT, given up after 2 s (SMTO_ABORTIFHUNG) rather than waited on.
    public static string Text(IntPtr h) {
        IntPtr n;
        if (SendMessageTimeout(h, 0x000E, IntPtr.Zero, IntPtr.Zero, 2, 2000, out n) == IntPtr.Zero) return "";
        var b = new StringBuilder(n.ToInt32() + 1); IntPtr got;
        if (SendMessageTimeout(h, 0x000D, new IntPtr(b.Capacity), b, 2, 2000, out got) == IntPtr.Zero) return "";
        return b.ToString();
    }
    public static List<Ctl> Children(long parent) {
        var r = new List<Ctl>();
        EnumChildWindows(new IntPtr(parent), (h, p) => {
            if (!IsWindowVisible(h)) return true;
            var c = new StringBuilder(256); GetClassName(h, c, 256);
            r.Add(new Ctl { Handle = h.ToInt64(), Class = c.ToString(), Text = Text(h) });
            return true;
        }, IntPtr.Zero);
        return r;
    }
    public static List<W> Top() {
        var r = new List<W>();
        EnumWindows((h, p) => {
            if (!IsWindowVisible(h)) return true;
            var c = new StringBuilder(256); GetClassName(h, c, 256);
            var t = new StringBuilder(512); GetWindowText(h, t, 512);
            uint pid; GetWindowThreadProcessId(h, out pid);
            r.Add(new W { Handle = h.ToInt64(), Class = c.ToString(), Title = t.ToString(), Pid = pid });
            return true;
        }, IntPtr.Zero);
        return r;
    }
}
'@

$planData = Get-Content -LiteralPath $Plan -Raw -Encoding UTF8 | ConvertFrom-Json   # not $plan: names ignore case, and [string]$Plan would make it a string
$shots = Join-Path (Split-Path -Parent $Out) 'dialogs'
[IO.Directory]::CreateDirectory($shots) | Out-Null
$result = [ordered]@{ steps = @(); dialogs = @(); unexpected = 0; errors = @() }
$t0 = Get-Date
function Now { [math]::Round(((Get-Date) - $t0).TotalSeconds, 1) }
function Save { $result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $Out -Encoding UTF8 }

function ProcName([uint32]$id) {
    try { $p = Get-Process -Id $id -ErrorAction Stop; return $p.ProcessName } catch { return '' }
}
function IsUninstaller([string]$name) { return $name -match '^(unins\d{3}|_unins|_iu)' }
function UninstallerProcs {
    @(Get-Process | Where-Object { IsUninstaller $_.ProcessName } | ForEach-Object { "$($_.Id) $($_.ProcessName)" })
}
# The app's own processes: those running from <install>\program (its Python). Not every process from the install
# folder: unins000.exe is there too, and waiting for it to end while it waits for the uninstall made a closed app look
# hung for 300 s (2026-12-15).
function AppProcs([string]$app) {
    $prog = (Join-Path $app 'program') + '\'
    @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and
        $_.ExecutablePath.StartsWith($prog, [StringComparison]::OrdinalIgnoreCase) })
}

# A message box's controls: its Button and Static child windows.
function DialogInfo($w) {
    $kids = @([Wins]::Children([long]$w.Handle))
    $texts = @($kids | Where-Object { $_.Class -eq 'Static' -and $_.Text } | ForEach-Object { $_.Text })
    $buttons = @($kids | Where-Object { $_.Class -eq 'Button' })
    return @{ text = ($texts -join "`n"); buttons = $buttons; names = @($buttons | ForEach-Object { $_.Text.Replace('&', '') }) }
}

function Shot($w, [string]$name) {
    try {
        $r = New-Object Wins+RECT
        if (-not [Wins]::GetWindowRect([IntPtr]$w.Handle, [ref]$r)) { return $null }
        $wd = $r.Right - $r.Left; $ht = $r.Bottom - $r.Top
        if ($wd -lt 1 -or $ht -lt 1) { return $null }
        $bmp = New-Object System.Drawing.Bitmap $wd, $ht
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.CopyFromScreen($r.Left, $r.Top, 0, 0, $bmp.Size)
        $p = Join-Path $shots $name
        $bmp.Save($p, [System.Drawing.Imaging.ImageFormat]::Png); $g.Dispose(); $bmp.Dispose()
        return (Split-Path -Leaf $p)
    } catch { return $null }
}

function Press($info, [string]$want) {
    foreach ($b in $info.buttons) {
        if ($b.Text.Replace('&', '') -eq $want) { return [Wins]::Click([long]$b.Handle) }
    }
    return $false
}

# As a user closes it: WM_CLOSE to each of the app's windows (the X button). If it is still running 15 s later, what
# its visible windows say is recorded (a question it asks), then up to 300 s in all; only then is it ended.
function CloseApp([string]$app) {
    $pids = @(AppProcs $app | ForEach-Object { [uint32]$_.ProcessId })
    if (-not $pids) { return 'no app process' }
    $wins = @([Wins]::Top() | Where-Object { $pids -contains $_.Pid -and $_.Title -and $_.Class -notmatch 'IME|MSCTFIME' })
    foreach ($w in $wins) { [Wins]::PostMessage([IntPtr]$w.Handle, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null }
    $sent = ($wins | ForEach-Object { "'$($_.Title)' ($($_.Class))" }) -join ', '
    $t = Get-Date
    while ((AppProcs $app) -and ((Get-Date) - $t).TotalSeconds -lt 15) { Start-Sleep -Milliseconds 300 }
    if (-not (AppProcs $app)) { return "closed by WM_CLOSE to $sent in $([math]::Round(((Get-Date) - $t).TotalSeconds, 1)) s" }
    $asked = @([Wins]::Top() | Where-Object { $pids -contains $_.Pid -and $_.Title } | ForEach-Object {
        try { $i = DialogInfo $_; "'$($_.Title)' ($($_.Class)): $($i.text) [$($i.names -join '/')]" } catch { "'$($_.Title)' (gone)" } }) -join ' | '
    while ((AppProcs $app) -and ((Get-Date) - $t).TotalSeconds -lt 300) { Start-Sleep -Milliseconds 300 }
    if (AppProcs $app) {
        AppProcs $app | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        return "NOT CLOSED by WM_CLOSE to $sent in 300 s; its windows at 15 s: $asked; ended with Stop-Process"
    }
    return "closed by WM_CLOSE to $sent after $([math]::Round(((Get-Date) - $t).TotalSeconds, 1)) s; its windows at 15 s: $asked"
}

function StartHolder([string]$file, [string]$tag) {
    $ready = Join-Path (Split-Path -Parent $Out) "$tag.hold.ready"; $release = Join-Path (Split-Path -Parent $Out) "$tag.hold.release"
    Remove-Item -LiteralPath $ready, $release -Force -ErrorAction SilentlyContinue
    $q = { param($s) "'" + $s.Replace("'", "''") + "'" }
    $cmd = "`$f = [IO.File]::Open($(& $q $file), 'Open', 'ReadWrite', 'None'); Set-Content -LiteralPath $(& $q $ready) -Value `$PID; " +
           "while (-not (Test-Path -LiteralPath $(& $q $release))) { Start-Sleep -Milliseconds 200 }; `$f.Close()"
    $enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd))
    $p = Start-Process -FilePath powershell.exe -ArgumentList '-NoProfile', '-WindowStyle', 'Hidden', '-EncodedCommand', $enc -PassThru
    $deadline = (Get-Date).AddSeconds(30)
    while (-not (Test-Path -LiteralPath $ready) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 200 }
    return @{ process = $p; release = $release; ready = (Test-Path -LiteralPath $ready); pid = $p.Id }
}

function Probe([string]$tag, [string]$app) {
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{22763021-5EF8-4BED-B50A-31408F38F271}_is1'
    $sm = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\FFTCalculator.lnk'
    $dt = Join-Path ([Environment]::GetFolderPath('Desktop')) 'FFTCalculator.lnk'
    return [ordered]@{ op = 'probe'; tag = $tag; t = (Now); entry = (Test-Path -LiteralPath $key);
        program = (Test-Path -LiteralPath (Join-Path $app 'program')); unins = (Test-Path -LiteralPath (Join-Path $app 'unins000.exe'));
        settings = (Test-Path -LiteralPath (Join-Path $app 'fftcalculator_config.json'));
        start_menu_lnk = (Test-Path -LiteralPath $sm); desktop_lnk = (Test-Path -LiteralPath $dt);
        hkcu_fftcalculator = (Test-Path 'HKCU:\Software\FFTCalculator');
        app_processes = @(AppProcs $app | ForEach-Object { "$($_.ProcessId) $($_.ExecutablePath)" }) }
}

function RunStep($s) {
    $rec = [ordered]@{ op = 'run'; tag = $s.tag; file = $s.file; args = @($s.args); t_start = (Now); dialogs = @();
                       unexpected = 0; missing_required = @(); holder = $null }
    $holder = $null
    if ($s.hold) {
        $holder = StartHolder $s.hold $s.tag
        $rec.holder = @{ file = $s.hold; pid = $holder.pid; ready = $holder.ready }
    }
    $used = @{}
    foreach ($r in $s.rules) { $used[$r.id] = 0 }
    $a = @($s.args | Where-Object { $_ })
    # No file: attach to an uninstaller already running (its dialogs answered the same way).
    $p = if (-not $s.file) { $null } elseif ($a.Count) { Start-Process -FilePath $s.file -ArgumentList $a -PassThru } else { Start-Process -FilePath $s.file -PassThru }
    $seen = @{}
    $deadline = (Get-Date).AddSeconds([int]$s.timeout_s)
    $quiet = $null
    while ($true) {
        if ((Get-Date) -gt $deadline) { $rec.timed_out = $true; break }
        $upids = @(Get-Process | Where-Object { IsUninstaller $_.ProcessName } | ForEach-Object { [uint32]$_.Id })
        $dlgs = @(if ($upids.Count) { [Wins]::Top() | Where-Object { $_.Class -eq '#32770' -and $upids -contains $_.Pid } })
        foreach ($w in $dlgs) {
            Start-Sleep -Milliseconds 400                       # let the box finish drawing
            # A box can close between the listing and the reading: it is skipped here, and read on the next pass if
            # it is still there.
            try { $info = DialogInfo $w } catch { continue }
            if (-not $info.names) { continue }                  # not a box yet (no buttons)
            $key = "$($w.Handle)|$($info.text)"
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = 1
            $n = $result.dialogs.Count + $rec.dialogs.Count + 1
            $d = [ordered]@{ n = $n; t = (Now); process = (ProcName $w.Pid); title = $w.Title; text = $info.text;
                             buttons = $info.names; shot = (Shot $w ("{0:D2}_{1}.png" -f $n, $s.tag)) }
            $rule = $null
            foreach ($r in $s.rules) {
                $times = if ($r.times) { [int]$r.times } else { 1 }
                if ($used[$r.id] -lt $times -and $info.text -match $r.match) { $rule = $r; break }
            }
            if ($rule) {
                $used[$rule.id]++
                $d.rule = $rule.id
                if ($rule.action -eq 'close_app') { $d.action = 'close_app'; $d.action_result = CloseApp $s.app }
                elseif ($rule.action -eq 'release_hold' -and $holder) {
                    Set-Content -LiteralPath $holder.release -Value 1
                    $d.action = 'release_hold'
                    $d.action_result = if ($holder.process.WaitForExit(30000)) { 'holder ended, file closed' } else { 'HOLDER STILL RUNNING' }
                }
                $d.pressed = $rule.press
                $d.press_ok = Press $info $rule.press
            } else {
                $rec.unexpected++
                $d.rule = 'UNEXPECTED'
                foreach ($b in 'Cancel', 'No', 'OK') { if ($info.names -contains $b) { $d.pressed = $b; $d.press_ok = Press $info $b; break } }
            }
            $rec.dialogs += $d
            Save
        }
        $running = ($p -and -not $p.HasExited) -or (UninstallerProcs).Count -gt 0
        if (-not $running) {
            if (-not $quiet) { $quiet = Get-Date }
            elseif (((Get-Date) - $quiet).TotalSeconds -ge 3) { break }
        } else { $quiet = $null }
        Start-Sleep -Milliseconds 300
    }
    if ($holder -and -not $holder.process.HasExited) {
        Set-Content -LiteralPath $holder.release -Value 1
        $holder.process.WaitForExit(30000) | Out-Null
        $rec.holder.released_at_end = $true
    }
    $rec.exit_code = if ($p -and $p.HasExited) { $p.ExitCode } else { $null }
    $rec.t_end = (Now)
    $rec.uninstaller_left = @(UninstallerProcs)
    foreach ($r in $s.rules) {
        if ($r.required -and $used[$r.id] -lt 1) { $rec.missing_required += $r.id }
    }
    $result.unexpected += $rec.unexpected
    $result.dialogs += $rec.dialogs
    return $rec
}

try {
    foreach ($s in $planData.steps) {
        switch ($s.op) {
            'start_app' {
                $prog = Join-Path $s.app 'program'
                # With "probe": through app_close_probe.py, which runs the launcher the same way and logs its threads
                $a = if ($s.probe) { @('-I', ('"' + $s.probe + '"'), ('"' + $s.app + '"'), ('"' + $s.probe_out + '"')) }
                     else { @('-I', ('"' + (Join-Path $prog 'FFTCalculator.pyw') + '"')) }
                $p = Start-Process -FilePath (Join-Path $prog 'python\pythonw.exe') -ArgumentList $a -WorkingDirectory (Join-Path $prog 'app') -PassThru
                $deadline = (Get-Date).AddSeconds(240); $win = $null
                while ((Get-Date) -lt $deadline -and -not $win) {
                    $pids = @(AppProcs $s.app | ForEach-Object { [uint32]$_.ProcessId })
                    $win = [Wins]::Top() | Where-Object { $pids -contains $_.Pid -and $_.Title } | Select-Object -First 1
                    if (-not $win) { Start-Sleep -Milliseconds 500 }
                }
                $result.steps += [ordered]@{ op = 'start_app'; t = (Now); pid = $p.Id; window = $(if ($win) { $win.Title } else { $null });
                                             window_class = $(if ($win) { $win.Class } else { $null });
                                             shot = $(if ($win -and $s.shot -ne $false) { Shot $win 'app_window.png' } else { $null }) }
            }
            'probe' { $result.steps += (Probe $s.tag $s.app) }
            'close_app' { $result.steps += [ordered]@{ op = 'close_app'; t = (Now); result = (CloseApp $s.app); t_end = (Now) } }
            'run' { $result.steps += (RunStep $s) }
            default { throw "unknown op $($s.op)" }
        }
        Save
    }
} catch {
    $result.errors += "$_ | $($_.ScriptStackTrace)"
}
$result.seconds = (Now)
Save
if ($result.errors.Count) { exit 3 }
exit 0
