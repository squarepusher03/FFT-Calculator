# INSTALLER ONLY. Tests FFTCalculator-Setup-<version>.exe and nothing else: not the uninstaller, not the app's behaviour,
# not the archive. Read README.md beside this file before adding a case.
#
# Runs INSIDE a vmlab Windows VM, on the test user's desktop, started by run.py. It refuses to run anywhere else.
#
#   powershell -File guest_cases.ps1 -Cases file,refuse,fresh
#
# Its folder holds what run.py put there: setup.exe (under test), older.exe (the version to upgrade from), manifest.tsv
# (every file Setup should install: path, size, sha256, UTC time) and facts.json. It leaves results.jsonl, logs\ and shots\.
# Between cases it wipes an install by hand (Wipe) and never runs the uninstaller, so a fault in the uninstaller can
# neither break nor hide an installer result.
param([Parameter(Mandatory)][string]$Cases)
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not (Test-Path 'C:\vmlab-io') -or $env:COMPUTERNAME -notlike '*-LAB') { Write-Output 'REFUSED: not a vmlab VM'; exit 9 }
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System; using System.Collections.Generic; using System.IO; using System.Runtime.InteropServices;
using System.Security.Cryptography; using System.Text;
public static class T {
    delegate bool EnumProc(IntPtr h, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent, EnumProc f, IntPtr p);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, StringBuilder l, uint f, uint ms, out IntPtr r);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, string l, uint f, uint ms, out IntPtr r);
    [DllImport("user32.dll")] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, IntPtr l, uint f, uint ms, out IntPtr r);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    public class Win { public long H; public string Class; public string Text; public int Pid; public bool Enabled; public bool Seen; }
    public static string Text(IntPtr h) {
        IntPtr n; if (SendMessageTimeout(h, 0x000E, IntPtr.Zero, IntPtr.Zero, 2, 2000, out n) == IntPtr.Zero) return "";
        var b = new StringBuilder(n.ToInt32() + 1); IntPtr got;
        SendMessageTimeout(h, 0x000D, new IntPtr(b.Capacity), b, 2, 2000, out got); return b.ToString();
    }
    static Win Make(IntPtr h) {
        var c = new StringBuilder(256); GetClassName(h, c, 256); uint pid; GetWindowThreadProcessId(h, out pid); RECT q;      // Seen: has a size (Inno's TWindowDisabler helper has none)
        return new Win { H = h.ToInt64(), Class = c.ToString(), Text = Text(h), Pid = (int)pid, Enabled = IsWindowEnabled(h), Seen = GetWindowRect(h, out q) && q.Right > q.Left && q.Bottom > q.Top };
    }
    public static Win[] Top() { var r = new List<Win>(); EnumWindows((h, p) => { if (IsWindowVisible(h)) r.Add(Make(h)); return true; }, IntPtr.Zero); return r.ToArray(); }
    public static Win[] Kids(long parent) { var r = new List<Win>(); EnumChildWindows(new IntPtr(parent), (h, p) => { if (IsWindowVisible(h)) r.Add(Make(h)); return true; }, IntPtr.Zero); return r.ToArray(); }
    public static void Click(long h) { PostMessage(new IntPtr(h), 0x00F5, IntPtr.Zero, IntPtr.Zero); }
    public static void Close(long h) { PostMessage(new IntPtr(h), 0x0010, IntPtr.Zero, IntPtr.Zero); }
    public static void SetText(long h, string s) { IntPtr r; SendMessageTimeout(new IntPtr(h), 0x000C, IntPtr.Zero, s, 2, 5000, out r); }
    // The dialog's default button (what Enter presses), or -1.
    public static int DefId(long dlg) { IntPtr r; if (SendMessageTimeout(new IntPtr(dlg), 0x0400, IntPtr.Zero, IntPtr.Zero, 2, 2000, out r) == IntPtr.Zero) return -1; long v = r.ToInt64(); return ((v >> 16) & 0xFFFF) == 0x534B ? (int)(v & 0xFFFF) : -1; }
    [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr h);
    // Every file below dir: relative path -> "size sha256".
    public static Dictionary<string, string> Tree(string dir) {
        var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (!Directory.Exists(dir)) return d;
        using (var sha = SHA256.Create())
            foreach (var f in Directory.EnumerateFiles(dir, "*", SearchOption.AllDirectories))
                using (var s = new FileStream(f, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                    d[f.Substring(dir.Length).TrimStart('\\')] = s.Length + " " + BitConverter.ToString(sha.ComputeHash(s)).Replace("-", "").ToLowerInvariant();
        return d;
    }
    // .pyc files Python will not use: the source's time or size is not the one recorded in them. [total, stale, first...]
    public static string[] StalePyc(string dir) {
        int total = 0; var bad = new List<string>(); var epoch = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);
        foreach (var f in Directory.EnumerateFiles(dir, "*.cpython-312.pyc", SearchOption.AllDirectories)) {
            var src = Path.Combine(Path.GetDirectoryName(Path.GetDirectoryName(f)), Path.GetFileName(f).Replace(".cpython-312.pyc", ".py"));
            if (!File.Exists(src)) continue;
            var b = new byte[16]; using (var s = File.OpenRead(f)) if (s.Read(b, 0, 16) < 16) { bad.Add(f + " (short)"); continue; }
            if (BitConverter.ToUInt32(b, 4) != 0) continue;
            total++; var i = new FileInfo(src); long mt = (long)Math.Floor((i.LastWriteTimeUtc - epoch).TotalSeconds);
            long diff = mt - BitConverter.ToUInt32(b, 8);
            if (diff != 0 || (uint)i.Length != BitConverter.ToUInt32(b, 12)) bad.Add(f.Substring(dir.Length + 1) + " (source " + diff + " s off)");
        }
        var r = new List<string> { total.ToString(), bad.Count.ToString() }; r.AddRange(bad.GetRange(0, Math.Min(3, bad.Count))); return r.ToArray();
    }
}
'@

$Setup = Join-Path $Here 'setup.exe'; $Older = Join-Path $Here 'older.exe'
$Facts = Get-Content -LiteralPath (Join-Path $Here 'facts.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$Name = 'THEMIS-FFT-CALCULATOR'; $Lock = "$Name.lock"; $IdFile = '.fftcalculator_install_id'
$UnKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{22763021-5EF8-4BED-B50A-31408F38F271}_is1'
$Key = 'HKCU:\Software\FFTCalculator'
$StartLnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'FFTCalculator.lnk'
$DeskLnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'FFTCalculator.lnk'
$DefaultApp = Join-Path $env:LOCALAPPDATA "Programs\$Name"
$Logs = Join-Path $Here 'logs'; $Shots = Join-Path $Here 'shots'
[IO.Directory]::CreateDirectory($Logs) | Out-Null; [IO.Directory]::CreateDirectory($Shots) | Out-Null
$Results = Join-Path $Here 'results.jsonl'
$script:Case = ''; $script:Mine = @{}; $script:N = 0
$Manifest = @{}; $Mtime = @{}
foreach ($l in [IO.File]::ReadAllLines((Join-Path $Here 'manifest.tsv'))) { $f = $l.Split("`t"); $Manifest[$f[0]] = "$($f[1]) $($f[2])"; $Mtime[$f[0]] = $f[3] }

# ------------------------------------------------------------------------------------------------------------ helpers
function Emit($o) { [IO.File]::AppendAllText($Results, (($o | ConvertTo-Json -Compress -Depth 5) + "`n"), (New-Object Text.UTF8Encoding $false)) }
function Check([string]$what, $ok, $detail = '') {
    $ok = [bool]$ok; $d = (@($detail) -join '; '); if ($d.Length -gt 900) { $d = $d.Substring(0, 900) + '...' }
    $script:Out.Add(("  {0} {1}{2}" -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $what, $(if (-not $ok -and $d) { "  <- $d" }))) | Out-Null
    Emit ([ordered]@{ case = $script:Case; check = $what; ok = $ok; detail = $d })
}
$script:Out = New-Object System.Collections.ArrayList
function Val($path, $name) { try { (Get-ItemProperty -LiteralPath $path -ErrorAction Stop).$name } catch { $null } }
function LockHeld { $m = $null; if ([Threading.Mutex]::TryOpenExisting($Lock, [ref]$m)) { $m.Dispose(); $true } else { $false } }
function Procs { @(Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(setup|older)\.(exe|tmp)$' -or ($_.ExecutablePath -and $_.ExecutablePath -match "\\is-[^\\]+\.tmp\\|\\$Name\\") }) }
function KillAll { for ($i = 0; $i -lt 20; $i++) { $p = @(Procs); if (-not $p.Count) { return }; $p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Start-Sleep -Milliseconds 300 } }
function Own([string]$p) { $script:Mine[$p] = 1 }              # a folder this suite may delete when it wipes
function NewDir([string]$p) { [IO.Directory]::CreateDirectory($p) | Out-Null }
function Put([string]$p, [string]$text) { NewDir (Split-Path -Parent $p); [IO.File]::WriteAllText($p, $text, (New-Object Text.UTF8Encoding $false)) }
function Read1([string]$p) {                                   # also while its writer has it open (Setup's log)
    if (-not [IO.File]::Exists($p)) { return $null }
    $s = [IO.File]::Open($p, 'Open', 'Read', 'ReadWrite, Delete'); try { (New-Object IO.StreamReader $s).ReadToEnd() } finally { $s.Close() }
}
function Slash([string]$p) { $p.Replace('\', '/') }

# Back to a PC without FFTCalculator, by hand.
function Wipe {
    KillAll
    foreach ($p in @($script:Mine.Keys) + $DefaultApp) {
        if ((Get-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue).Attributes -band [IO.FileAttributes]::ReparsePoint) { [IO.Directory]::Delete($p); continue }
        for ($i = 0; $i -lt 10 -and [IO.Directory]::Exists($p); $i++) { & cmd.exe /d /c "rd /s /q `"\\?\$p`"" 2>&1 | Out-Null; if ([IO.Directory]::Exists($p)) { Start-Sleep -Milliseconds 500 } }
        if ([IO.Directory]::Exists($p)) { throw "could not wipe $p" }
    }
    $script:Mine = @{}
    Remove-Item -LiteralPath $UnKey, $Key -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $StartLnk, $DeskLnk -Force -ErrorAction SilentlyContinue
    $t = Traces; if ($t) { throw "not clean after a wipe: $t" }
}
function Traces([string]$app = $DefaultApp) {
    $r = @()
    if (Test-Path -LiteralPath $UnKey) { $r += 'uninstall entry' }
    if (Test-Path -LiteralPath $Key) { $r += 'HKCU\Software\FFTCalculator' }
    if (Test-Path -LiteralPath $StartLnk) { $r += 'Start-menu shortcut' }
    if (Test-Path -LiteralPath $DeskLnk) { $r += 'desktop shortcut' }
    if (Test-Path -LiteralPath $app) { $r += "folder $app" }
    $r -join ', '
}
function TempLeft { @(Get-ChildItem -LiteralPath $env:TEMP -Force | Where-Object { $_.Name -match '^is-' } | ForEach-Object { $_.Name }) }
function EnvNow {
    $o = @()
    foreach ($k in 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment', 'HKCU:\Environment') {
        $i = Get-Item -LiteralPath $k; foreach ($n in $i.GetValueNames() | Sort-Object) { if ($n -notlike 'OneDrive*') { $o += "$k|$n=$($i.GetValue($n, $null, 'DoNotExpandEnvironmentNames'))" } } }
    $o -join "`n"
}

# Setup, silently. Returns its exit code, its log and any window it showed (there must be none).
function StartSilent([string]$tag, [string]$more, [string]$exe = $Setup) {
    $script:N++; $log = Join-Path $Logs ("{0:D2}-{1}-{2}.log" -f $script:N, $script:Case, ($tag -replace '[^\w ,.-]', ''))
    $p = Start-Process -FilePath $exe -ArgumentList "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=`"$log`" $more" -PassThru
    $null = $p.Handle; @{ p = $p; log = $log; t = Get-Date }
}
function EndSilent($r, [int]$timeout = 2400) {
    $shown = @{}
    while (-not $r.p.HasExited -and ((Get-Date) - $r.t).TotalSeconds -lt $timeout) {
        $ids = @(Get-Process -Name 'setup*', 'older*', 'python*' -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
        foreach ($w in [T]::Top()) { if ($ids -contains $w.Pid -and $w.Text -and $w.Seen) { $shown["$($w.Class): $($w.Text)"] = 1 } }
        Start-Sleep -Milliseconds 400
    }
    $rc = $(if ($r.p.HasExited) { $r.p.ExitCode } else { KillAll; 'timeout' })
    $txt = $(if (Test-Path -LiteralPath $r.log) { [IO.File]::ReadAllText($r.log) } else { '' })
    @{ rc = $rc; log = $txt; windows = @($shown.Keys); seconds = [int]((Get-Date) - $r.t).TotalSeconds }
}
function Silent([string]$tag, [string]$more, [string]$exe = $Setup) { EndSilent (StartSilent $tag $more $exe) }

# A silent run that must refuse, for the reason in $why, and write nothing.
function Refused([string]$tag, [string]$more, [string]$why, [string]$app = $DefaultApp) {
    $r = Silent $tag $more
    Check "refuses: $tag" ($r.rc -ne 0 -and $r.rc -ne 'timeout') "exit $($r.rc)"
    Check "  gives its own reason" ($r.log -match $why) ("wanted /$why/; log ends: " + ($r.log.TrimEnd() -split "`n" | Select-Object -Last 9))
    if ($r.windows) { Check '  shows no window' $false $r.windows }
    if ($app) { $t = Traces $app; Check '  writes nothing' (-not $t) $t }
    return
}

# Everything an install must have put in place.
function CheckInstall([string]$app, [string]$data, [bool]$desk = $true, [bool]$readme = $true) {
    $prog = Join-Path $app 'program'
    $st = [T]::StalePyc($prog)      # first: any Python that runs would rewrite them
    Check 'shipped bytecode is valid (Python will use it)' ($st[1] -eq '0') "$($st[1]) of $($st[0]) .pyc out of date, e.g. $($st[2..4])"
    $tree = [T]::Tree($prog); $missing = @(); $differ = @(); $extra = @()
    foreach ($k in $Manifest.Keys) { if (-not $tree.ContainsKey($k)) { $missing += $k } elseif ($tree[$k] -ne $Manifest[$k]) { $differ += $k } }
    foreach ($k in $tree.Keys) { if (-not $Manifest.ContainsKey($k) -and $k -notlike '*__pycache__\*.pyc') { $extra += $k } }
    Check "every file is there ($($Manifest.Count))" (-not $missing) (@("$($missing.Count) missing") + $missing[0..4])
    Check 'every file has the built content' (-not $differ) (@("$($differ.Count) differ") + $differ[0..4])
    Check 'no other file in program\' (-not $extra) (@("$($extra.Count) extra") + $extra[0..4])
    $un = @(Get-ChildItem -LiteralPath $app -Force | Where-Object { $_.Name -match '^unins' } | ForEach-Object { $_.Name } | Sort-Object)
    Check 'one uninstaller, unins000' (($un -join ' ') -eq 'unins000.dat unins000.exe') $un
    Check 'README as its box says' ((Test-Path -LiteralPath (Join-Path $app 'README.md')) -eq $readme)
    $cfg = $null; try { $cfg = Read1 (Join-Path $app 'fftcalculator_config.json') | ConvertFrom-Json } catch { }
    Check 'settings name the database folder' ($cfg -and $cfg.data_root -eq (Slash $data)) "data_root=$($cfg.data_root), wanted $(Slash $data)"
    Check 'registry names the same folder' ((Val $Key 'DataRoot') -eq (Slash $data)) (Val $Key 'DataRoot')
    Check 'the database folder and its pydata exist' (Test-Path -LiteralPath (Join-Path $data 'pydata'))
    Check 'uninstall entry: version, folder, name' ((Val $UnKey 'DisplayVersion') -eq $Facts.version -and (Val $UnKey 'Inno Setup: App Path') -eq $app -and (Val $UnKey 'DisplayName') -eq 'FFTCalculator') "$(Val $UnKey 'DisplayVersion') $(Val $UnKey 'Inno Setup: App Path')"
    $exe = "$(Val $UnKey 'UninstallString')".Trim('"'); $ico = "$(Val $UnKey 'DisplayIcon')" -replace ',0$', ''
    Check 'uninstall entry points at real files' ($exe -and (Test-Path -LiteralPath $exe) -and $ico -and (Test-Path -LiteralPath $ico)) "$exe | $ico"
    $want = @($StartLnk); if ($desk) { $want += $DeskLnk } else { Check 'no desktop shortcut' (-not (Test-Path -LiteralPath $DeskLnk)) }
    foreach ($l in $want) {
        $o = $null; if (Test-Path -LiteralPath $l) { $sh = New-Object -ComObject Shell.Application; $o = $sh.Namespace((Split-Path -Parent $l)).ParseName((Split-Path -Leaf $l)).GetLink }
        $ok = $o -and $o.Path -eq "$prog\python\pythonw.exe" -and $o.Arguments -eq "-I `"$prog\FFTCalculator.pyw`"" -and $o.WorkingDirectory -eq "$prog\app"
        Check "shortcut is right: $(Split-Path -Leaf (Split-Path -Parent $l))" $ok "$($o.Path) | $($o.Arguments) | $($o.WorkingDirectory)"
    }
    Check 'the lock is let go' (-not (LockHeld))
    $py = Join-Path $Here 'probe.py'
    Put $py @'
import json, sys, importlib
mods = json.loads(open(sys.argv[1], encoding='utf-8').read())['imports']
bad, outside = [], []
for m in mods:
    try:
        f = getattr(importlib.import_module(m), '__file__', None) or ''
        if f and not f.lower().startswith(sys.argv[2].lower()): outside.append(m + ' ' + f)
    except BaseException as e: bad.append('%s: %r' % (m, e))
bad += ['path ' + p for p in sys.path if p and not p.lower().startswith(sys.argv[2].lower())]
open(sys.argv[3], 'w', encoding='utf-8').write(json.dumps({'bad': bad + outside, 'n': len(mods), 'version': sys.version.split()[0]}))
'@
    $o = Join-Path $Here 'probe.json'; Remove-Item -LiteralPath $o -Force -ErrorAction SilentlyContinue
    $env:QT_QPA_PLATFORM = 'offscreen'; $env:MPLCONFIGDIR = Join-Path $Here 'mpl'
    $p = Start-Process -FilePath "$prog\python\python.exe" -ArgumentList "-I -B `"$py`" `"$Here\facts.json`" `"$prog`" `"$o`"" -WindowStyle Hidden -PassThru -Wait
    Remove-Item Env:QT_QPA_PLATFORM, Env:MPLCONFIGDIR
    $j = $null; try { $j = Read1 $o | ConvertFrom-Json } catch { }
    Check "installed Python $($j.version) imports the app's $($j.n) main modules, only from the install" ($j -and -not $j.bad) $(if ($j) { $j.bad } else { "python exit $($p.ExitCode)" })
}
function CheckId([string]$data) { $i = Read1 (Join-Path $data $IdFile); Check 'install ID: same in the database folder and the registry' ($i -and $i.Trim() -eq (Val $Key 'InstallId')) "file=$i registry=$(Val $Key 'InstallId')" }
function MustInstall([string]$tag, [string]$more, [string]$exe = $Setup) {
    $r = Silent $tag $more $exe
    Check "installs ($tag): exit 0" ($r.rc -eq 0) ("exit $($r.rc) after $($r.seconds) s; " + ($r.log.TrimEnd() -split "`n" | Select-Object -Last 3))
    Write-Host "    ($($r.seconds) s)"; Emit ([ordered]@{ case = $script:Case; timing = $tag; seconds = $r.seconds })
    Check '  shows no window' (-not $r.windows) $r.windows
    if ($r.rc -ne 0) { throw "Setup did not install ($tag)" }
    return $r
}
function HaveInstall { if (-not (Test-Path -LiteralPath "$DefaultApp\program\FFTCalculator.pyw")) { Wipe; $null = MustInstall 'base' '' } }

# ------------------------------------------------------------------------------------------------- the wizard's hands
$script:Shot = 0
function Snap($w, [string]$what) {
    try { $r = New-Object T+RECT; [T]::GetWindowRect([IntPtr]$w.H, [ref]$r) | Out-Null
        $b = New-Object Drawing.Bitmap ($r.Right - $r.Left), ($r.Bottom - $r.Top); $g = [Drawing.Graphics]::FromImage($b); $g.CopyFromScreen($r.Left, $r.Top, 0, 0, $b.Size)
        $script:Shot++; $b.Save((Join-Path $Shots ("{0:D2}-{1}.png" -f $script:Shot, $what))); $g.Dispose(); $b.Dispose() } catch { }
}
# Its own variables have long names: the block runs inside this function and would see them instead of its caller's.
function WaitFor([scriptblock]$waitBlock, [int]$waitSeconds = 60) { $waitEnd = (Get-Date).AddSeconds($waitSeconds); while ((Get-Date) -lt $waitEnd) { $waitGot = & $waitBlock; if ($waitGot) { return $waitGot }; Start-Sleep -Milliseconds 250 }; return $null }
function SetupIds { @(Get-Process -Name 'setup*' -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }) }
function Form { $i = SetupIds; [T]::Top() | Where-Object { $_.Class -eq 'TWizardForm' -and $i -contains $_.Pid } | Select-Object -First 1 }
function Box { $i = SetupIds; [T]::Top() | Where-Object { $_.Class -eq '#32770' -and $i -contains $_.Pid } | Select-Object -First 1 }
function KidsText($w) { (@([T]::Kids($w.H) | ForEach-Object { $_.Text }) -join "`n").Replace('&', '') }
function Btn($w, [string]$label) { [T]::Kids($w.H) | Where-Object { $_.Class -match 'Button' -and $_.Text.Replace('&', '') -match "^$label" } | Select-Object -First 1 }
function Press([string]$label) { $b = WaitFor { $f = Form; if ($f) { $x = Btn $f $label; if ($x -and $x.Enabled) { $x } } } 30; if (-not $b) { throw "the wizard has no '$label' button to press" }; [T]::Click($b.H); Start-Sleep -Milliseconds 700 }
function Answer([string]$label) { $w = WaitFor { Box } 30; if (-not $w) { return $null }; Start-Sleep -Milliseconds 300; $t = KidsText $w; Snap $w "box-$label"
    $def = [T]::Kids($w.H) | Where-Object { $_.Class -eq 'Button' -and [T]::GetDlgCtrlID([IntPtr]$_.H) -eq [T]::DefId($w.H) } | Select-Object -First 1
    [T]::Click((Btn $w $label).H); $null = WaitFor { $b = Box; -not $b -or $b.H -ne $w.H } 20; @{ text = $t; default = $(if ($def) { $def.Text.Replace('&', '') }) } }
function Edit { $f = Form; [T]::Kids($f.H) | Where-Object { $_.Class -match 'Edit' } | Select-Object -First 1 }
function OnPage([string]$rx, [int]$s = 30) { WaitFor { $f = Form; if ($f) { $t = KidsText $f; if ($t -match $rx) { $t } } } $s }
function OpenWizard([string]$tag) { $script:N++; $script:WLog = Join-Path $Logs ("{0:D2}-wizard-{1}.log" -f $script:N, $tag); $script:WP = Start-Process -FilePath $Setup -ArgumentList "/LOG=`"$($script:WLog)`"" -PassThru; $null = $script:WP.Handle }
function EndWizard([int]$s = 120) { if (-not $script:WP.WaitForExit($s * 1000)) { KillAll; return 'timeout' }; $script:WP.ExitCode }

# --------------------------------------------------------------------------------------------------------------- cases
function Case-file {
    $v = (Get-Item -LiteralPath $Setup).VersionInfo
    Check 'the exe carries its version' ("$($v.FileVersion)".Trim() -match $Facts.version_rx) $v.FileVersion
    Check 'the exe is the built one' ((Get-FileHash -LiteralPath $Setup -Algorithm SHA256).Hash -eq $Facts.sha256)
    $r = StartSilent 'asks-no-admin' '/DIR="Q:\a;b"'; $null = EndSilent $r
    Check 'a standard user can start it (no UAC prompt)' ($r.p.HasExited -and $r.p.ExitCode -ne 740 -and (Test-Path -LiteralPath $r.log))
}

function Case-refuse {
    Wipe; $need = [int]$Facts.longest
    # -- the program's folder
    Refused 'program folder with a semicolon' '/DIR="Q:\a;b"' 'cannot contain a semicolon' "Q:\a;b"
    Refused 'program folder with a percent sign' '/DIR="Q:\%TEMP% x"' 'cannot contain a percent sign' 'Q:\%TEMP% x'
    Refused 'program folder on a drive that is not there' '/DIR="Y:\Apps"' '(?i)drive|does not exist|not accessible' 'Y:\Apps'
    $pad = { param($n) 'Q:\' + ('p' * ($n - 4 - $Name.Length)) + "\$Name" }     # a program folder path of exactly $n characters
    $long = & $pad 159; Refused 'program folder path too long' "/DIR=`"$long`"" 'program folder path is too long' $long
    $said = [regex]::Match([IO.File]::ReadAllText((Get-ChildItem $Logs -Filter '*too long.log' | Select-Object -Last 1).FullName), 'at most (\d+) characters').Groups[1].Value
    if ($said) {
        $p = & $pad ([int]$said); $r = Silent 'longest length the message offers' "/DIR=`"$p`" /DATAROOT=Q:\"
        Check "the message offers the longest length that fits ($($(258 - $need)))" ([int]$said -eq 258 - $need) "it says $said"
        Refused 'program folder one longer than the message offers' "/DIR=`"$(& $pad ([int]$said + 1))`"" 'program folder path is too long' (& $pad ([int]$said + 1))
        Check "the longest length the message offers ($said) is accepted" ($r.log -notmatch 'path is too long') 'refused as too long at the very length the message says is allowed'
    }
    Own 'Q:\sot'; Put "Q:\sot\full\$Name\mine.txt" 'keep me'
    Refused 'program folder that holds other files' '/DIR="Q:\sot\full"' 'already holds other files' ''
    Check '  the other files are untouched' ((Read1 "Q:\sot\full\$Name\mine.txt") -eq 'keep me' -and @(Get-ChildItem -LiteralPath "Q:\sot\full\$Name" -Force).Count -eq 1)
    NewDir 'Q:\sot\real'; & cmd.exe /d /c 'mklink /J Q:\sot\link Q:\sot\real' | Out-Null
    Refused 'program folder through a link' '/DIR="Q:\sot\link\Apps"' '(?s)RedirectionGuard' 'Q:\sot\real\Apps'
    # -- the database folder
    $a = '/DIR="Q:\sot\app"'; $in = "Q:\sot\app\$Name"
    Refused 'database: a whole drive' "$a /DATAROOT=R:\" 'cannot be a whole drive' $in
    Refused 'database: a device path' "$a /DATAROOT=`"\\?\Q:\sot\d`"" '(?i)device form|cannot include any of the following characters' $in      # Inno's own rule comes first
    foreach ($s in 'program', 'tmp', 'cache', 'logs') { Refused "database: inside $s" "$a /DATAROOT=`"$in\$s\db`"" "inside the program's own files" $in }
    Refused 'database: holds the program folder' "$a /DATAROOT=`"Q:\sot\app`"" "holds the program's folder" $in
    Refused 'database: holds other files' "$a /DATAROOT=`"Q:\sot\full`"" 'already holds other files' $in
    Refused 'database: path too long' "$a /DATAROOT=`"Q:\sot\$('d' * 117)`"" 'database folder path is too long' $in
    Refused 'database: through a link' "$a /DATAROOT=`"Q:\sot\link\db`"" 'RedirectionGuard' $in
    Refused 'database: on a drive that is not there' "$a /DATAROOT=`"Y:\db`"" '(?i)cannot be created or written to|drive or UNC share .* does not exist' $in
    # -- the PC's state
    $m = New-Object Threading.Mutex $false, $Lock
    Refused 'another FFTCalculator program holds the lock' '' 'Another FFTCalculator program is running'
    $m.Dispose()
    New-Item -Path $UnKey -Force | Out-Null; Set-ItemProperty -LiteralPath $UnKey -Name DisplayVersion -Value '2099.1.1'
    Refused 'a newer version is installed' '' 'newer than this Setup' ''
    Check '  the newer entry is untouched' ((Val $UnKey 'DisplayVersion') -eq '2099.1.1' -and -not (Test-Path -LiteralPath $DefaultApp))
    Wipe
}

function Case-fresh {
    Wipe; $e = EnvNow; $t = TempLeft
    $r = StartSilent 'default' ''
    $null = WaitFor { (Read1 $r.log) -match 'Dest filename' } 300
    Check 'the first Setup is copying files' (-not $r.p.HasExited)
    $two = Silent 'second Setup at once' ''
    Check 'a second Setup is refused while one runs' ($two.rc -ne 0 -and $two.log -match 'Another FFTCalculator program is running') "exit $($two.rc)"
    $a = EndSilent $r
    Check 'installs with no options: exit 0' ($a.rc -eq 0) ("exit $($a.rc); " + ($a.log.TrimEnd() -split "`n" | Select-Object -Last 3))
    Emit ([ordered]@{ case = 'fresh'; timing = 'default'; seconds = $a.seconds }); Write-Host "    ($($a.seconds) s)"
    Check '  shows no window' (-not $a.windows) $a.windows
    if ($a.rc -ne 0) { throw 'no install' }
    CheckInstall $DefaultApp "$DefaultApp\data"; CheckId "$DefaultApp\data"
    Check 'nothing machine-wide' (-not (Test-Path 'HKLM:\Software\FFTCalculator') -and -not (Test-Path ($UnKey -replace '^HKCU', 'HKLM')))
    Check 'global environment and PATH unchanged' ((EnvNow) -eq $e)
    $left = @(TempLeft | Where-Object { $t -notcontains $_ }); Check 'no temporary files left' (-not $left) $left
    # what it is worth: the window's modules loaded with valid bytecode, then with every source 3 h off as before
    $load = { $w = [Diagnostics.Stopwatch]::StartNew(); Start-Process -FilePath "$DefaultApp\program\python\python.exe" -ArgumentList '-I -B -c "import event_window"' -WindowStyle Hidden -Wait; [math]::Round($w.Elapsed.TotalSeconds, 1) }
    $null = & $load; $good = & $load
    foreach ($f in [IO.Directory]::EnumerateFiles("$DefaultApp\program", '*.py', 'AllDirectories')) { [IO.File]::SetLastWriteTimeUtc($f, [IO.File]::GetLastWriteTimeUtc($f).AddHours(-3)) }
    $null = & $load; $bad = & $load
    Check "loading the window's modules is quicker with valid bytecode ($good s) than 3 hours off ($bad s)" ($good -lt $bad)
}

function Case-held {
    HaveInstall; $before = [T]::Tree($DefaultApp)
    $f = [IO.File]::Open("$DefaultApp\program\app\event_window.py", 'Open', 'Read', 'Read')
    Refused 'a program holds one of its files open' '' '(?s)event_window\.py is open in .*powershell' ''
    $f.Close()
    Refused 'a second program folder' '/DIR="Q:\sot-second"' 'already installed in' ''
    Check '  nothing is written there' (-not (Test-Path -LiteralPath 'Q:\sot-second'))
    $m = New-Object Threading.Mutex $false, $Lock
    Refused 'the lock is held' '' 'Another FFTCalculator program is running' ''
    $m.Dispose()
    $now = [T]::Tree($DefaultApp); $ch = @($before.Keys | Where-Object { $now[$_] -ne $before[$_] })
    Check 'after the refusals the install is unchanged' (-not $ch -and $now.Count -eq $before.Count) $ch[0..4]
}

function Case-reinstall {
    HaveInstall; $cfgPath = "$DefaultApp\fftcalculator_config.json"
    # settings that cannot be written: exit 10, and the registry keeps the old folder
    Own 'Q:\sot-new'; $keep = Read1 $cfgPath; Remove-Item -LiteralPath $cfgPath -Force; NewDir "$cfgPath\x"
    $r = Silent 'settings blocked' '/DATAROOT="Q:\sot-new"'
    Check 'settings that cannot be written: exit 10' ($r.rc -eq 10) "exit $($r.rc)"
    Check '  the registry does not name the new folder' ((Val $Key 'DataRoot') -eq (Slash "$DefaultApp\data")) (Val $Key 'DataRoot')
    [IO.Directory]::Delete($cfgPath, $true); Put $cfgPath $keep
    # a used install, then Setup again
    $c = $keep | ConvertFrom-Json; $c.download.concurrent = 3; $c.cdf_dir = 'R:/my cdfs'; $c.event_ui | Add-Member -NotePropertyName sot_marker -NotePropertyValue 'kept Ω 数据' -Force; Own 'R:\my cdfs'
    Put $cfgPath ($c | ConvertTo-Json -Depth 8); (Get-Item -LiteralPath $cfgPath).IsReadOnly = $true
    Put "$DefaultApp\data\pydata\mms_preprocessed.sqlite" 'pretend archive'; Put "$DefaultApp\data\batches\b.csv" '1,2'
    Put "$DefaultApp\program\app\stale_module.py" 'x = 1'; Put "$DefaultApp\tmp\left.tmp" 'x'; Put "$DefaultApp\cache\matplotlib\f.json" '{}'
    $id = Val $Key 'InstallId'; $db = [T]::Tree("$DefaultApp\data")
    Set-ItemProperty -LiteralPath $UnKey -Name DisplayVersion -Value '2099.1.1'
    Remove-Item -LiteralPath $DeskLnk -Force        # Setup leaves an icon it made earlier; it must not make a new one
    $null = MustInstall 'again, with /ALLOWDOWNGRADE and no README or desktop icon' '/ALLOWDOWNGRADE /MERGETASKS="!readme,!desktopicon"'
    CheckInstall $DefaultApp "$DefaultApp\data" $false $false; CheckId "$DefaultApp\data"
    $n = $null; try { $n = Read1 $cfgPath | ConvertFrom-Json } catch { }
    Check 'the user''s settings are kept (from a read-only file)' ($n.download.concurrent -eq 3 -and $n.event_ui.sot_marker -eq 'kept Ω 数据' -and $n.cdf_dir -eq 'R:/my cdfs') "$($n.download.concurrent) $($n.event_ui.sot_marker) $($n.cdf_dir)"
    $now = [T]::Tree("$DefaultApp\data"); $lost = @($db.Keys | Where-Object { $now[$_] -ne $db[$_] })
    Check 'the database is untouched' (-not $lost) $lost
    Check 'the install ID is the same' ($id -and (Val $Key 'InstallId') -eq $id)
    Check 'an old file in program\ is gone' (-not (Test-Path -LiteralPath "$DefaultApp\program\app\stale_module.py"))
    Check 'tmp\ is emptied' (-not (Test-Path -LiteralPath "$DefaultApp\tmp\left.tmp"))
    Wipe
}

function Case-unicode {
    Wipe; $limit = 258 - [int]$Facts.longest            # the longest program folder path Setup's own check takes
    $top = 'Q:\Ω 数据 😀 it''s (a) & b, ' ; $top += 'x' * ($limit - $top.Length - 1 - $Name.Length)
    $data = 'R:\Δ 测试 db'; Own $top; Own $data
    Put "$data\$IdFile" '0123456789ABCDEF0123456789ABCDEF'; Put "$data\pydata\mms1\old.cdf" 'kept from before'      # a database kept from an earlier install
    $null = MustInstall 'Unicode folder at the longest length, kept database on exFAT' "/DIR=`"$top`" /DATAROOT=`"$data`""
    $app = "$top\$Name"; Check "  the program folder is $limit characters" ($app.Length -eq $limit) $app.Length
    CheckInstall $app $data; CheckId $data
    Check 'the kept database takes this install''s ID' ((Read1 "$data\$IdFile").Trim() -ne '0123456789ABCDEF0123456789ABCDEF')
    Check 'the kept database is untouched' ((Read1 "$data\pydata\mms1\old.cdf") -eq 'kept from before')
    Check 'the folder Setup made is noted' ((Val $Key 'MadeFolder') -eq $top) (Val $Key 'MadeFolder')
    Wipe
}

function KillMidway([string]$tag, [int]$files) {
    $r = StartSilent $tag ''; $n = 0
    while (-not $r.p.HasExited -and $n -lt $files) { Start-Sleep -Milliseconds 200; $n = [regex]::Matches("$(Read1 $r.log)", 'Dest filename:').Count }
    $alive = -not $r.p.HasExited; KillAll
    Check "$tag was killed partway ($n files in)" ($alive -and -not (Test-Path -LiteralPath "$DefaultApp\program\FFTCalculator.pyw"))
    Check '  Windows let the lock go with it' (WaitFor { -not (LockHeld) } 10)
}
function Case-killed {
    Wipe; KillMidway 'a first install' 2500
    $null = MustInstall 'again after a killed first install' ''
    CheckInstall $DefaultApp "$DefaultApp\data"; CheckId "$DefaultApp\data"
    Put "$DefaultApp\data\pydata\k.cdf" 'mine'
    KillMidway 'a reinstall' 2500
    Check '  the database is untouched' ((Read1 "$DefaultApp\data\pydata\k.cdf") -eq 'mine')
    $null = MustInstall 'again after a killed reinstall' ''
    CheckInstall $DefaultApp "$DefaultApp\data"; CheckId "$DefaultApp\data"
    Wipe
}

function Case-upgrade {
    Wipe; Own 'Q:\sot-up'; $data = 'Q:\sot-up\db'
    $null = MustInstall "older $($Facts.older_version)" "/DIR=`"Q:\sot-up\apps`" /DATAROOT=`"$data`"" $Older
    $app = "Q:\sot-up\apps\$Name"; Check '  the older one is registered' ((Val $UnKey 'DisplayVersion') -eq $Facts.older_version)
    Put "$app\fftcalculator_config.json" '{ this is not json'
    Remove-Item -LiteralPath "$data\$IdFile" -Force; Put "$data\notes.txt" 'the user''s own'          # no longer only FFTCalculator's folder
    $null = MustInstall 'upgrade, no options' ''
    CheckInstall $app $data
    Check 'the unreadable settings are kept beside the new ones' (@(Get-ChildItem -LiteralPath $app -Filter 'fftcalculator_config.json.unreadable-*').Count -eq 1)
    Check 'a database folder with the user''s files is not marked for deletion' ($null -eq (Val $Key 'InstallId') -and -not (Test-Path -LiteralPath "$data\$IdFile")) (Val $Key 'InstallId')
    Check 'the user''s file is untouched' ((Read1 "$data\notes.txt") -eq 'the user''s own')
    Wipe
}

function Case-legacy {
    # on exFAT, the one case with the program there: Windows rounds its file times up to 2 s (measured 2026-12-20)
    Wipe; Own 'R:\sot-old'; $app = "R:\sot-old\$Name"; $data = 'Q:\sot-old-db'; Own $data; NewDir "$data\pydata"
    foreach ($f in 'FFTCalculator.pyw', 'app\event_ui.py', 'setup\write_settings.py', 'python\python.exe') { Put "$app\$f" 'old' }
    Put "$app\app\fftcalculator_config.json" ('{"data_root": "' + (Slash $data) + '", "cdf_dir": "' + (Slash $data) + '/pydata", "event_ui": {"sot_marker": "old layout"}}')
    New-Item -Path $Key -Force | Out-Null; Set-ItemProperty -LiteralPath $Key -Name DataRoot -Value (Slash $data)
    $null = MustInstall 'over the first, flat layout' "/DIR=`"$app`""
    CheckInstall $app $data
    Check 'the old layout''s files are gone' (-not (@('FFTCalculator.pyw', 'app', 'setup', 'python') | Where-Object { Test-Path -LiteralPath "$app\$_" }))
    $n = $null; try { $n = Read1 "$app\fftcalculator_config.json" | ConvertFrom-Json } catch { }
    Check 'its settings carried over' ($n.event_ui.sot_marker -eq 'old layout')
    Wipe
}

# Times: UTC only inside Setup and on disk; everything a user can see is in the PC's own time zone (Graham, 2026-12-20).
function SetZone([string]$id) { & tzutil.exe /s $id; [TimeZoneInfo]::ClearCachedData(); [Globalization.CultureInfo]::CurrentCulture.ClearCachedData() }
function Shown([string]$file) {              # File Explorer's "Date modified" column, as it shows it (to the minute)
    $sh = New-Object -ComObject Shell.Application; $d = $sh.Namespace((Split-Path -Parent $file)); $t = $d.GetDetailsOf($d.ParseName((Split-Path -Leaf $file)), 3)
    [DateTime]::Parse(($t -replace '[\u200e\u200f\u202a-\u202e]', '' -replace '\u202f', ' '))
}
function TimesNow([string]$app, [string]$zone) {
    $f = "$app\program\app\event_window.py"; $rel = 'app\event_window.py'
    $utc = ([DateTime]'1970-01-01').AddSeconds([double]$Mtime[$rel]); $want = $utc + [TimeZoneInfo]::FindSystemTimeZoneById($zone).GetUtcOffset([DateTime]::SpecifyKind($utc, 'Utc'))
    $got = Shown $f; Check "$zone`: Explorer shows a file's time in local time" ([math]::Abs(($got - $want).TotalMinutes) -lt 1.1) "shows $got, wanted $want (UTC $utc)"
    $o = Join-Path $Here 'times.json'; Remove-Item -LiteralPath $o -Force -ErrorAction SilentlyContinue
    Start-Process -FilePath "$app\program\python\python.exe" -ArgumentList "-I -B `"$Here\times.py`" `"$app\program`" `"$Here\manifest.tsv`" `"$o`"" -WindowStyle Hidden -Wait
    $j = $null; try { $j = Read1 $o | ConvertFrom-Json } catch { }
    Check "$zone`: the installed Python finds none of its bytecode out of date" ($j -and $j.total -gt 1900 -and $j.stale -eq 0) "$($j.stale) of $($j.total)"
    Check "$zone`: every file has the time it was built with" ($j -and $j.moved -eq 0) "$($j.moved) of $($j.files) differ, by up to $($j.worst) s"
}
function Case-time {
    Wipe
    Put (Join-Path $Here 'times.py') @'
import json, os, struct, sys
prog, man, out = sys.argv[1:4]
r = dict(total=0, stale=0, files=0, moved=0, worst=0)
for ln in open(man, encoding='utf-8'):
    rel, _size, _sha, mt = ln.rstrip('\n').split('\t')
    d = abs(int(os.stat(os.path.join(prog, rel)).st_mtime) - int(mt)); r['files'] += 1; r['moved'] += d > 0; r['worst'] = max(r['worst'], d)
for d, _s, names in os.walk(prog):
    for n in names:
        if n.endswith('.cpython-312.pyc'):
            src = os.path.join(os.path.dirname(d), n.replace('.cpython-312.pyc', '.py'))
            if os.path.exists(src):
                b = open(os.path.join(d, n), 'rb').read(16); st = os.stat(src); flags, mt, size = struct.unpack('<III', b[4:16])
                r['total'] += 1; r['stale'] += flags == 0 and (mt, size) != (int(st.st_mtime) & 0xffffffff, st.st_size & 0xffffffff)
open(out, 'w', encoding='utf-8').write(json.dumps(r))
'@
    # A zone where today's local date is not the UTC date, so neither a time nor a date can pass for the other.
    $first = (Get-TimeZone).Id; $zone = $(if ([DateTime]::UtcNow.Hour -ge 10) { 'Line Islands Standard Time' } else { 'Hawaiian Standard Time' })
    try {
        SetZone $zone; Check "the PC is set to $zone, where the local date is not the UTC date" ((Get-TimeZone).Id -eq $zone -and (Get-Date).Date -ne [DateTime]::UtcNow.Date)
        # the longest database folder its message offers, and one more
        Own 'Q:\sot-db'; $db = { param($n) 'Q:\sot-db\' + ('d' * ($n - 10)) }; $dir = 'Q:\sot-time'; Own $dir; $app = "$dir\$Name"
        $r = Silent 'database path too long' "/DIR=`"$dir`" /DATAROOT=`"$(& $db 200)`""; $said = [regex]::Match($r.log, 'at most (\d+) characters').Groups[1].Value
        Check 'the database length message names a length' $said; $n = [int]$said
        Refused 'database folder one longer than the message offers' "/DIR=`"$dir`" /DATAROOT=`"$(& $db ($n + 1))`"" 'database folder path is too long' $app
        # an unreadable settings file, whose kept copy is named by the time
        Put "$app\fftcalculator_config.json" '{ not json'; $t0 = (Get-Date).AddSeconds(-2)
        $r = MustInstall "database folder of $n characters" "/DIR=`"$dir`" /DATAROOT=`"$(& $db $n)`""; $t1 = (Get-Date).AddSeconds(2)
        CheckInstall $app (& $db $n)
        $h = [regex]::Match($r.log, '^\W*(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)'); $h = $(if ($h.Success) { [DateTime]$h.Groups[1].Value })
        Check 'Setup''s log is in local time' ($h -ge $t0 -and $h -le $t1) "log starts $h; Setup ran $t0 to $t1"
        $k = @(Get-ChildItem -LiteralPath $app -Filter 'fftcalculator_config.json.unreadable-*')[0].Name; $kt = $null; try { $kt = [DateTime]::ParseExact(($k -replace '.*unreadable-', ''), 'yyyyMMdd-HHmmss', $null) } catch { }
        Check 'the kept settings file is named with the local time' ($kt -ge $t0 -and $kt -le $t1) $k
        $d = Val $UnKey 'InstallDate'; Check 'Windows'' app list has the local date' ($d -eq $t0.ToString('yyyyMMdd') -or $d -eq $t1.ToString('yyyyMMdd')) "InstallDate $d; local $($t1.ToString('yyyyMMdd')), UTC $([DateTime]::UtcNow.ToString('yyyyMMdd'))"
        # the PC moves: other offsets, a half-hour one, and one where summer time is on now
        foreach ($z in $zone, 'Pacific Standard Time', 'India Standard Time', 'AUS Eastern Standard Time', 'UTC') { SetZone $z; TimesNow $app $z }
    } finally { SetZone $first }
    Wipe
}

function Case-wizard {
    Wipe
    # the lock: Retry waits, and Setup goes on once it is free
    $m = New-Object Threading.Mutex $false, $Lock; OpenWizard 'lock'; $b = Answer 'Retry'
    Check 'lock held: a box offers Retry' ($b -and $b.text -match 'Another FFTCalculator program is running') $b.text
    $again = WaitFor { Box } 15; Check '  Retry while it is still held asks again' $again
    $m.Dispose(); $null = Answer 'Retry'; Check '  Retry once it is free opens the wizard' (OnPage 'Browse')
    # Cancel before anything is installed
    Press 'Cancel'; $b = Answer 'Yes'; $rc = EndWizard; Check 'Cancel on the first page: exit 2, nothing written' ($rc -eq 2 -and -not (Traces)) "exit $rc; $(Traces)"
    # a newer version: No is the default
    New-Item -Path $UnKey -Force | Out-Null; Set-ItemProperty -LiteralPath $UnKey -Name DisplayVersion -Value '2099.1.1'
    OpenWizard 'newer'; $b = Answer 'No'; $rc = EndWizard; Check 'newer version installed: asks, No by default, No stops' ($b.text -match 'newer than this Setup' -and $b.default -eq 'No' -and $rc -ne 0) "default=$($b.default) exit=$rc"
    Wipe
    # the pages, with a mistake on each folder page, Back, then a Cancel while files are copied
    Own 'Q:\sot-wiz'; Put "Q:\sot-wiz\full\$Name\mine.txt" 'x'
    OpenWizard 'walk'; $t = OnPage 'Browse' 60; Snap (Form) 'folder'
    Check 'folder page offers the per-user programs folder' ((Edit).Text -eq $DefaultApp) (Edit).Text
    [T]::SetText((Edit).H, 'Q:\sot-wiz\full'); Press 'Next'; $b = Answer 'OK'
    Check 'a full folder is refused and the page stays' ($b.text -match 'already holds other files' -and (Edit).Text -match 'full') $b.text
    [T]::SetText((Edit).H, 'Q:\'); Press 'Next'; $t = OnPage 'Database folder'; Snap (Form) 'database'
    Check 'a whole drive becomes a folder of its own; the database goes inside it' ((Edit).Text -eq "Q:\$Name\data") (Edit).Text
    Press 'Back'; [T]::SetText((Edit).H, 'Q:\sot-wiz\apps'); Press 'Next'; $null = OnPage 'Database folder'
    Check 'after Back, the database follows the new folder' ((Edit).Text -eq "Q:\sot-wiz\apps\$Name\data") (Edit).Text
    [T]::SetText((Edit).H, 'Q:\'); Press 'Next'; $b = Answer 'OK'; Check 'a whole drive as database is refused' ($b.text -match 'cannot be a whole drive') $b.text
    [T]::SetText((Edit).H, 'Q:\sot-wiz\db'); Press 'Next'; $t = OnPage 'Additional Tasks'; Snap (Form) 'tasks'; Check 'the tasks page is shown' $t
    Press 'Next'; $t = OnPage 'Ready to Install'; Snap (Form) 'ready'
    Check 'the summary names both folders' ($t -match [regex]::Escape("Q:\sot-wiz\apps\$Name") -and $t -match [regex]::Escape('Q:\sot-wiz\db')) $t
    Press 'Install'; $null = WaitFor { Test-Path -LiteralPath "Q:\sot-wiz\apps\$Name\program\python\python.exe" } 300; Start-Sleep 5; Snap (Form) 'installing'
    Press 'Cancel'; $b = Answer 'Yes'; $rc = EndWizard 300
    Check 'Cancel while copying: exit 5' ($rc -eq 5) "exit $rc; box: $($b.text)"
    $left = Traces "Q:\sot-wiz\apps\$Name"; Check '  everything is rolled back' (-not $left) $left
    # to the end, and the app started from the Finish page
    OpenWizard 'finish'; $null = OnPage 'Browse' 60; [T]::SetText((Edit).H, 'Q:\sot-wiz\apps'); Press 'Next'; $null = OnPage 'Database folder'; [T]::SetText((Edit).H, 'Q:\sot-wiz\db'); Press 'Next'
    $null = OnPage 'Additional Tasks'; Press 'Next'; $null = OnPage 'Ready to Install'; Press 'Install'
    $f = WaitFor { $f = Form; if ($f -and (Btn $f 'Finish')) { $f } } 2400; if ($f) { Snap $f 'finished' }; Check 'the wizard reaches Finish' $f
    if ($f) {
        Check '  and offers to start FFTCalculator' ((KidsText $f) -match 'Completing' )
        Press 'Finish'; $rc = EndWizard; Check '  exit 0' ($rc -eq 0) "exit $rc"
        $w = WaitFor { $i = @(Get-Process pythonw -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }); [T]::Top() | Where-Object { $i -contains $_.Pid -and $_.Text } | Select-Object -First 1 } 400
        if ($w) { Start-Sleep 2; Snap $w 'started' }
        Check 'the app opens from the Finish page (Setup let the lock go)' ($w -and $w.Text -eq 'FFT Calculator') $w.Text
        if ($w) { [T]::Close($w.H); $null = WaitFor { -not @(Get-Process pythonw -ErrorAction SilentlyContinue).Count } 120 }
        CheckInstall "Q:\sot-wiz\apps\$Name" 'Q:\sot-wiz\db'; CheckId 'Q:\sot-wiz\db'
    }
    Wipe
}

# ---------------------------------------------------------------------------------------------------------------- main
Emit ([ordered]@{ start = (Get-Date).ToString('s'); os = (Get-CimInstance Win32_OperatingSystem).Caption; zone = (Get-TimeZone).Id; user = $env:USERNAME; version = $Facts.version })
foreach ($c in $Cases.Split(',')) {
    $script:Case = $c; $t = Get-Date; "== $c"; $script:Out.Clear()
    try { & "Case-$c" | Out-Null } catch { Check "case ran to its end" $false "$_ $($_.InvocationInfo.PositionMessage)" }
    $script:Out; Emit ([ordered]@{ case = $c; timing = 'whole case'; seconds = [int]((Get-Date) - $t).TotalSeconds })
}
KillAll; Emit ([ordered]@{ end = (Get-Date).ToString('s') }); exit 0
