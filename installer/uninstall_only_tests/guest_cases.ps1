# UNINSTALLER ONLY. Tests the unins000.exe that FFTCalculator's Setup installs, and nothing else: not Setup, not the app's
# behaviour, not the archive. Read README.md beside this file before adding a case.
#
# Runs INSIDE a vmlab Windows VM, on the test user's desktop, started by run.py. It refuses to run anywhere else.
#
#   powershell -File guest_cases.ps1 -Case refuse        (one case per process)
#
# Its folder holds what run.py put there: setup.exe, older.exe (the version `upgrade` starts from) and facts.json. A case
# leaves out\<case>\: results.jsonl, logs\ and shots\.
# Setup is only how a case gets something to uninstall: when it fails, the case is reported as "could not set up", never
# as an uninstaller failure. Between cases an install is wiped by hand (Wipe), never by the uninstaller.
param([Parameter(Mandatory)][string]$Case)
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not (Test-Path 'C:\vmlab-io') -or $env:COMPUTERNAME -notlike '*-LAB') { Write-Output 'REFUSED: not a vmlab VM'; exit 9 }
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System; using System.Collections.Generic; using System.Diagnostics; using System.IO; using System.Runtime.InteropServices;
using System.Security.Cryptography; using System.Text; using System.Threading; using Microsoft.Win32.SafeHandles;
public static class T {
    // ---- windows
    delegate bool EnumProc(IntPtr h, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent, EnumProc f, IntPtr p);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, StringBuilder l, uint f, uint ms, out IntPtr r);
    [DllImport("user32.dll")] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, IntPtr l, uint f, uint ms, out IntPtr r);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    public class Win { public long H; public string Class; public string Text; public int Pid; public bool Seen; }
    static string Text(IntPtr h) {
        IntPtr n; if (SendMessageTimeout(h, 0x000E, IntPtr.Zero, IntPtr.Zero, 2, 2000, out n) == IntPtr.Zero) return "";
        var b = new StringBuilder(n.ToInt32() + 1); IntPtr got;
        SendMessageTimeout(h, 0x000D, new IntPtr(b.Capacity), b, 2, 2000, out got); return b.ToString();
    }
    static Win Make(IntPtr h) {
        var c = new StringBuilder(256); GetClassName(h, c, 256); uint pid; GetWindowThreadProcessId(h, out pid); RECT q;
        return new Win { H = h.ToInt64(), Class = c.ToString(), Text = Text(h), Pid = (int)pid, Seen = GetWindowRect(h, out q) && q.Right > q.Left && q.Bottom > q.Top };
    }
    public static Win[] Top() { var r = new List<Win>(); EnumWindows((h, p) => { if (IsWindowVisible(h)) r.Add(Make(h)); return true; }, IntPtr.Zero); return r.ToArray(); }
    public static Win[] Kids(long parent) { var r = new List<Win>(); EnumChildWindows(new IntPtr(parent), (h, p) => { if (IsWindowVisible(h)) r.Add(Make(h)); return true; }, IntPtr.Zero); return r.ToArray(); }
    public static void Click(long h) { PostMessage(new IntPtr(h), 0x00F5, IntPtr.Zero, IntPtr.Zero); }
    public static void Close(long h) { PostMessage(new IntPtr(h), 0x0010, IntPtr.Zero, IntPtr.Zero); }
    public static int DefId(long dlg) { IntPtr r; if (SendMessageTimeout(new IntPtr(dlg), 0x0400, IntPtr.Zero, IntPtr.Zero, 2, 2000, out r) == IntPtr.Zero) return -1; long v = r.ToInt64(); return ((v >> 16) & 0xFFFF) == 0x534B ? (int)(v & 0xFFFF) : -1; }
    [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr h);

    // ---- files at any path length (\\?\), links seen but never followed
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] struct FD {
        public uint Attr; public uint C1, C2, A1, A2, W1, W2; public uint SizeHigh, SizeLow, R0, R1;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string Name; [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string Alt; }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern IntPtr FindFirstFileW(string n, out FD d);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool FindNextFileW(IntPtr h, out FD d);
    [DllImport("kernel32.dll")] static extern bool FindClose(IntPtr h);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern uint GetFileAttributesW(string n);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool SetFileAttributesW(string n, uint a);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool CreateDirectoryW(string n, IntPtr s);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern SafeFileHandle CreateFileW(string n, uint access, uint share, IntPtr s, uint how, uint flags, IntPtr t);
    static string L(string p) { return p.StartsWith(@"\\?\") ? p : @"\\?\" + p; }
    public static bool Exists(string p) { return GetFileAttributesW(L(p)) != 0xFFFFFFFF; }
    public static void Attr(string p, uint a) { if (!SetFileAttributesW(L(p), a)) throw new IOException("attributes of " + p + ": error " + Marshal.GetLastWin32Error()); }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool DeleteFileW(string n);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool RemoveDirectoryW(string n);
    // p and all in it, links not followed; no cmd.exe, which would expand a %TEMP% in a folder's name.
    public static void Rd(string p) {
        uint a = GetFileAttributesW(L(p)); if (a == 0xFFFFFFFF) return; if ((a & 0x400) == 0) SetFileAttributesW(L(p), 0x80);
        if ((a & 0x10) == 0) { DeleteFileW(L(p)); return; }
        if ((a & 0x400) == 0) { FD d; IntPtr h = FindFirstFileW(L(p) + "\\*", out d); if (h != new IntPtr(-1)) { try { do { if (d.Name != "." && d.Name != "..") Rd(p + "\\" + d.Name); } while (FindNextFileW(h, out d)); } finally { FindClose(h); } } }
        RemoveDirectoryW(L(p));
    }
    public static void MkDir(string p) {
        if (p.Length <= 3 || Exists(p)) return; MkDir(p.Substring(0, p.LastIndexOf('\\')));
        if (!CreateDirectoryW(L(p), IntPtr.Zero)) throw new IOException("could not make " + p + ": error " + Marshal.GetLastWin32Error());
    }
    static FileStream Open(string p, uint access, uint share, uint how, FileAccess fa) {
        var h = CreateFileW(L(p), access, share, IntPtr.Zero, how, 0, IntPtr.Zero);
        if (h.IsInvalid) throw new IOException("could not open " + p + ": error " + Marshal.GetLastWin32Error()); return new FileStream(h, fa);
    }
    public static void Put(string p, string text) { MkDir(p.Substring(0, p.LastIndexOf('\\'))); using (var s = Open(p, 0x40000000, 0, 2, FileAccess.Write)) { var b = new UTF8Encoding(false).GetBytes(text); s.Write(b, 0, b.Length); } }
    // Keeps p open: share 0 = nobody else may, 1 = others may read, 7 = everything is allowed, deleting too.
    public static FileStream Hold(string p, uint share) { return Open(p, 0x80000000, share, 3, FileAccess.Read); }
    // Everything below dir: relative path -> what it is (files: size, time, attributes and, when asked, SHA-256).
    public static Dictionary<string, string> List(string dir, bool hash) { var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase); Walk(dir, "", hash, d); return d; }
    static void Walk(string top, string rel, bool hash, Dictionary<string, string> into) {
        FD d; string at = rel == "" ? top.TrimEnd('\\') : top.TrimEnd('\\') + "\\" + rel; IntPtr h = FindFirstFileW(L(at) + "\\*", out d); if (h == new IntPtr(-1)) return;
        try { do {
            if (d.Name == "." || d.Name == "..") continue; string r = rel == "" ? d.Name : rel + "\\" + d.Name; uint a = d.Attr & 0x417;
            if ((a & 0x400) != 0) { into[r] = "link"; continue; }
            if ((a & 0x10) != 0) { into[r] = "folder " + a; Walk(top, r, hash, into); continue; }
            string v = "file " + a + " " + (((ulong)d.SizeHigh << 32) + d.SizeLow) + " " + d.W2 + ":" + d.W1;
            if (hash) try { using (var s = Open(top.TrimEnd('\\') + "\\" + r, 0x80000000, 7, 3, FileAccess.Read)) using (var sha = SHA256.Create()) v += " " + BitConverter.ToString(sha.ComputeHash(s)).Replace("-", ""); } catch (IOException) { v += " (held)"; }
            into[r] = v;
        } while (FindNextFileW(h, out d)); } finally { FindClose(h); }
    }
    public static string[] Diff(Dictionary<string, string> a, Dictionary<string, string> b) {
        var r = new List<string>(); string v;
        foreach (var k in a) if (!b.TryGetValue(k.Key, out v)) r.Add("gone: " + k.Key); else if (v != k.Value) r.Add("changed: " + k.Key + " (" + k.Value + " -> " + v + ")");
        foreach (var k in b) if (!a.ContainsKey(k.Key)) r.Add("new: " + k.Key); return r.ToArray();
    }
    // ---- processes
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] public struct PE { public uint Size, Usage, Pid; public IntPtr Heap; public uint Module, Threads, Parent; public int Pri; public uint Flags; [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string Exe; }
    [DllImport("kernel32.dll")] static extern IntPtr CreateToolhelp32Snapshot(uint f, uint pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool Process32FirstW(IntPtr h, ref PE e);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool Process32NextW(IntPtr h, ref PE e);
    [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")] public static extern IntPtr OpenProcess(uint a, bool i, int pid);
    [DllImport("kernel32.dll")] public static extern uint WaitForSingleObject(IntPtr h, uint ms);
    [DllImport("kernel32.dll")] public static extern bool GetExitCodeProcess(IntPtr h, out int rc);
    [DllImport("kernel32.dll")] public static extern bool TerminateProcess(IntPtr h, uint rc);
    public static int Child(int parent, string start) {
        IntPtr s = CreateToolhelp32Snapshot(2, 0); var e = new PE(); e.Size = (uint)Marshal.SizeOf(typeof(PE));
        try { for (bool ok = Process32FirstW(s, ref e); ok; ok = Process32NextW(s, ref e)) if (e.Parent == parent && e.Exe.StartsWith(start, StringComparison.OrdinalIgnoreCase)) return (int)e.Pid; } finally { CloseHandle(s); } return 0;
    }
}
// One run of the uninstaller: unins000.exe (what the caller started, Rc1) and the copy of itself in the temp folder that
// does the work (_unins.tmp, Rc2). Both are followed by handle, so neither a quick end nor a reused id is missed.
public class Un {
    public int Pid1, Pid2, Rc1 = -99, Rc2 = -99; public bool Done, Fired; public string Trouble = ""; public double Seconds;
    Process p; IntPtr h2; string log; List<FileStream> held = new List<FileStream>(); Stopwatch clock = Stopwatch.StartNew();
    public Un(string exe, string args, string cwd, string log, string[] env) {
        this.log = log; var i = new ProcessStartInfo(exe, args) { UseShellExecute = false, WorkingDirectory = cwd };
        for (int k = 0; k + 1 < env.Length; k += 2) i.EnvironmentVariables[env[k]] = env[k + 1];
        p = Process.Start(i); Pid1 = p.Id; var t = new Thread(Follow); t.IsBackground = true; t.Start();
    }
    bool Find() { int c = T.Child(Pid1, "_un"); if (c == 0) return false; var h = T.OpenProcess(0x101001, false, c); if (h == IntPtr.Zero) return false; h2 = h; Pid2 = c; return true; }
    void Follow() {
        try {
            while (true) {
                if (h2 == IntPtr.Zero) Find();
                bool first = T.WaitForSingleObject(p.Handle, 0) == 0;
                if (h2 != IntPtr.Zero ? first && T.WaitForSingleObject(h2, 0) == 0 : first && !Find()) break;
                Thread.Sleep(15);
            }
            T.GetExitCodeProcess(p.Handle, out Rc1); if (h2 != IntPtr.Zero) T.GetExitCodeProcess(h2, out Rc2);
        } catch (Exception e) { Trouble = e.ToString(); }
        Seconds = clock.Elapsed.TotalSeconds; Done = true;
    }
    // Once the log holds `needle` `count` times: kill the uninstaller (hold == null), or open these files and keep them.
    public void At(string needle, int count, string[] hold) { var t = new Thread(() => Watch(needle, count, hold)); t.IsBackground = true; t.Start(); }
    void Watch(string needle, int count, string[] hold) {
        try {
            var b = new byte[1 << 16]; string tail = ""; int n = 0; long at = 0;
            while (!Done) {
                if (File.Exists(log)) using (var s = new FileStream(log, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
                    s.Seek(at, SeekOrigin.Begin); int k;
                    while ((k = s.Read(b, 0, b.Length)) > 0) {
                        at += k; string x = tail + Encoding.ASCII.GetString(b, 0, k); int i = -1; int last = 0;
                        while ((i = x.IndexOf(needle, i + 1, StringComparison.Ordinal)) >= 0) { n++; last = i + needle.Length; }
                        tail = x.Substring(Math.Max(last, x.Length - needle.Length + 1));
                    }
                }
                if (n >= count && h2 != IntPtr.Zero) {
                    if (hold == null) T.TerminateProcess(h2, 99); else foreach (var f in hold) lock (held) held.Add(T.Hold(f, 0));
                    Fired = true; return;
                }
                Thread.Sleep(5);
            }
        } catch (Exception e) { Trouble = e.ToString(); }
    }
    public void LetGo() { lock (held) { foreach (var s in held) s.Close(); held.Clear(); } }
}
'@

$Facts = Get-Content -LiteralPath (Join-Path $Here 'facts.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$Name = 'THEMIS-FFT-CALCULATOR'; $Lock = "$Name.lock"; $IdFile = '.fftcalculator_install_id'
$UnReg = 'HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\{22763021-5EF8-4BED-B50A-31408F38F271}_is1'; $UnKey = $UnReg -replace '^HKCU', 'HKCU:'
$Key = 'HKCU:\Software\FFTCalculator'
$StartLnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'FFTCalculator.lnk'
$DeskLnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'FFTCalculator.lnk'
$App = Join-Path $env:LOCALAPPDATA "Programs\$Name"; $Data = "$App\data"      # the default install
$Out = Join-Path $Here "out\$Case"; $Logs = "$Out\logs"; $Shots = "$Out\shots"; $Light = Join-Path $Here 'light'
[IO.Directory]::CreateDirectory($Logs) | Out-Null; [IO.Directory]::CreateDirectory($Shots) | Out-Null
$Items = 'pydata', '.serialized', '.manifest', '.binning', 'batches', 'corrupted.txt', $IdFile       # what Fill puts in a database
$Results = "$Out\results.jsonl"; $script:N = 0; $script:Shot = 0; $script:Holds = @()

# ------------------------------------------------------------------------------------------------------------ helpers
function Emit($o) { [IO.File]::AppendAllText($Results, (($o | ConvertTo-Json -Compress -Depth 5) + "`n"), (New-Object Text.UTF8Encoding $false)) }
function Check([string]$what, $ok, $detail = '') {
    $ok = [bool]$ok; $d = (@($detail) -join '; '); if ($d.Length -gt 900) { $d = $d.Substring(0, 900) + '...' }
    Write-Host ("  {0} {1}{2}" -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $what, $(if (-not $ok -and $d) { "  <- $d" }))
    Emit ([ordered]@{ case = $Case; check = $what; ok = $ok; detail = $d })
}
function Val($path, $name) { try { (Get-ItemProperty -LiteralPath $path -ErrorAction Stop).$name } catch { $null } }
function LockHeld { $m = $null; if ([Threading.Mutex]::TryOpenExisting($Lock, [ref]$m)) { $m.Dispose(); $true } else { $false } }
function Procs { @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -match "\\is-[^\\]+\.tmp\\|\\$Name\\" -or $_.ExecutablePath.StartsWith("$Here\")) }) }
function KillAll { for ($i = 0; $i -lt 20; $i++) { $p = @(Procs); if (-not $p.Count) { return }; $p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Start-Sleep -Milliseconds 300 } }
function Read1([string]$p) { if (-not [IO.File]::Exists($p)) { return $null }; $s = [IO.File]::Open($p, 'Open', 'Read', 'ReadWrite, Delete'); try { (New-Object IO.StreamReader $s).ReadToEnd() } finally { $s.Close() } }
function Slash([string]$p) { $p.Replace('\', '/') }
function Hold([string]$p, [int]$share = 1) { $script:Holds += [T]::Hold($p, $share) }
function LetGo { $script:Holds | ForEach-Object { $_.Dispose() }; $script:Holds = @() }
function HoldLock { $script:Holds += New-Object Threading.Mutex $false, $Lock }
function Junction([string]$link, [string]$to) { [T]::MkDir((Split-Path -Parent $link)); & cmd.exe /d /c "mklink /J `"$link`" `"$to`"" | Out-Null; if (-not [T]::Exists($link)) { throw "SETUP: no junction $link" } }
# Its own variables have long names: the block runs inside this function and would see them instead of its caller's.
function WaitFor([scriptblock]$waitBlock, [int]$waitSeconds = 60) { $waitEnd = (Get-Date).AddSeconds($waitSeconds); while ((Get-Date) -lt $waitEnd) { $waitGot = & $waitBlock; if ($waitGot) { return $waitGot }; Start-Sleep -Milliseconds 200 }; return $null }

# Back to a PC without FFTCalculator, by hand. Everything the cases make outside the install is named sot* (Q:, R:).
function Wipe {
    LetGo; KillAll
    $all = @($App) + @(Get-ChildItem -Path 'Q:\', 'R:\', "$env:LOCALAPPDATA\Programs" -Directory -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'sot*' } | ForEach-Object { $_.FullName })
    foreach ($p in $all) {
        for ($i = 0; $i -lt 10 -and [T]::Exists($p); $i++) { [T]::Rd($p); if ([T]::Exists($p)) { Start-Sleep -Milliseconds 500 } }
        if ([T]::Exists($p)) { throw "SETUP: could not wipe $p" }
    }
    Remove-Item -LiteralPath $UnKey, $Key -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $StartLnk, $DeskLnk -Force -ErrorAction SilentlyContinue
    Get-ChildItem -LiteralPath $env:TEMP -Force | Where-Object { $_.Name -match '^is-' } | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

# A real install by Setup, silently. Anything wrong here is "could not set up".
function Install([string]$tag, [string]$more = '', [string]$exe = 'setup.exe') {
    $script:N++; $log = Join-Path $Logs ('{0:D2}-setup-{1}.log' -f $script:N, $tag); $t = Get-Date
    $p = Start-Process -FilePath (Join-Path $Here $exe) -ArgumentList "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=`"$log`" $more" -PassThru; $null = $p.Handle
    if (-not $p.WaitForExit(2400000)) { KillAll; throw "SETUP: Setup did not end ($tag)" }
    if ($p.ExitCode -ne 0) { throw "SETUP: Setup exit $($p.ExitCode) ($tag): $((Read1 $log).TrimEnd() -split "`n" | Select-Object -Last 4)" }
    $at = Val $UnKey 'Inno Setup: App Path'; $n = [T]::List("$at\program", $false).Count
    if (-not $at -or -not (Test-Path -LiteralPath "$at\unins000.exe") -or ($exe -eq 'setup.exe' -and $n -lt $Facts.files)) { throw "SETUP: the install is not whole ($tag): '$at', $n items in program\" }
    $s = [int]((Get-Date) - $t).TotalSeconds; Write-Host "    (installed in $s s)"; Emit ([ordered]@{ case = $Case; timing = "Setup: $tag"; seconds = $s })
}
# What Setup wrote for a default install, but for python\ (6,000 files the uninstaller only has to delete): put aside
# once, and put back by hand wherever a case is about a decision the uninstaller makes, not about removing it all.
function Capture {
    if (Test-Path -LiteralPath "$Light\ok") { return }
    foreach ($d in 'program\app', 'program\setup') { & robocopy.exe "$App\$d" "$Light\app\$d" /E /COPY:DAT /NFL /NDL /NJH /NJS | Out-Null }
    foreach ($f in 'program\FFTCalculator.pyw', 'unins000.exe', 'unins000.dat', 'fftcalculator_config.json', 'README.md') { Copy-Item -LiteralPath "$App\$f" -Destination "$Light\app\$f" }
    & cmd.exe /d /c "reg export `"$UnReg`" `"$Light\un.reg`" /y >nul 2>&1 & reg export HKCU\Software\FFTCalculator `"$Light\key.reg`" /y >nul 2>&1"
    Copy-Item -LiteralPath $StartLnk -Destination "$Light\start.lnk"; Copy-Item -LiteralPath $DeskLnk -Destination "$Light\desk.lnk"
    if (-not (Test-Path "$Light\un.reg") -or -not (Test-Path "$Light\key.reg")) { throw 'SETUP: the registry entries could not be put aside' }
    [T]::Put("$Light\ok", '1')
}
function Light {
    Wipe
    if (-not (Test-Path -LiteralPath "$Light\ok")) { Install 'base'; Capture; Wipe }
    & robocopy.exe "$Light\app" $App /E /COPY:DAT /NFL /NDL /NJH /NJS | Out-Null
    & cmd.exe /d /c "reg import `"$Light\un.reg`" >nul 2>&1 & reg import `"$Light\key.reg`" >nul 2>&1"
    Copy-Item -LiteralPath "$Light\start.lnk" -Destination $StartLnk; Copy-Item -LiteralPath "$Light\desk.lnk" -Destination $DeskLnk
    if (-not (Val $UnKey 'UninstallString') -or -not (Val $Key 'InstallId')) { throw 'SETUP: the registry entries did not come back' }
    Fill $Data; Use
}
# A database as the app leaves it, with this install's ID.
function Fill([string]$d) {
    [T]::Put("$d\$IdFile", "$(Val $Key 'InstallId')")
    foreach ($f in 'pydata\mms1\scm\brst\l2\scb\2017\03\15\a.cdf', 'pydata\mms_preprocessed.sqlite', '.serialized\validation.json', '.manifest\m.pkl', '.binning\b.pkl', 'batches\2017\one.csv', 'corrupted.txt') { [T]::Put("$d\$f", "sample $f") }
}
# What the app and a stopped Setup leave in the program's folder.
function Use([string]$a = $App) {
    foreach ($f in 'program\app\__pycache__\used.cpython-312.pyc', 'tmp\left.tmp', 'cache\matplotlib\fontlist.json', 'logs\fftcalculator.log', 'startup-error.log', 'fftcalculator_config.json.unreadable-20261221-010203', 'is-AB12C.tmp\part.bin') { [T]::Put("$a\$f", "sample $f") }
}
function DbAt([string]$d, [string]$written = '') {                   # the database somewhere else than data\
    [T]::Rd($Data); Set-ItemProperty -LiteralPath $Key -Name DataRoot -Value $(if ($written) { $written } else { Slash $d }); Fill $d
}

# ------------------------------------------------------------------------------------------------------ the uninstaller
# Inno's folders in the temp folder. A killed uninstaller cannot remove its own scratch folder (is-*.tmp, not the copy of
# itself), and no later run does: KillMidway names those, and they are noted, not counted against the next run.
$script:Killed = @()
function TempLeft([string]$t = $env:TEMP) { @(Get-ChildItem -LiteralPath $t -Force | Where-Object { $_.Name -match '^is-' -and $script:Killed -notcontains $_.Name } | ForEach-Object { $_.Name }) }
function StartUn([string]$tag, [string]$more, [string]$exe = "$App\unins000.exe", [string]$cwd = $env:SystemRoot, [string[]]$env2 = @()) {
    $script:N++; $script:ULog = Join-Path $Logs ('{0:D2}-{1}.log' -f $script:N, ($tag -replace '[^\w ,.-]', '')); $script:Before = @{}
    foreach ($w in [T]::Top()) { $script:Before[$w.H] = 1 }
    [Un]::new($exe, "/NORESTART /LOG=`"$($script:ULog)`" $more", $cwd, $script:ULog, $env2)
}
# Until both of its processes have ended and its temporary copy is gone. A box nobody was meant to answer is read,
# recorded and closed, so a run never hangs on one.
function EndUn($u, [int]$timeout = 900, [string]$temp = $env:TEMP) {
    $shown = [ordered]@{}; $wasHeld = $false; $t = Get-Date; $seen = @{}; $late = $false; $log = $script:ULog
    while (-not $u.Done) {
        if (LockHeld) { $wasHeld = $true }
        foreach ($w in [T]::Top()) {
            $mine = $w.Pid -eq $u.Pid1 -or ($u.Pid2 -and $w.Pid -eq $u.Pid2)
            if (-not $w.Seen -or -not ($mine -or ($w.Class -match '^ConsoleWindowClass$|^CASCADIA' -and -not $script:Before.ContainsKey($w.H)))) { continue }
            if ($w.Class -eq '#32770') { $x = KidsText $w; if ($x) { $shown["box: $x"] = 1; $seen[$w.H]++; if ($seen[$w.H] -eq 3) { Snap $w 'unexpected-or-silent-box'; [T]::Close($w.H) } } }
            elseif ($w.Text -or -not $mine) { $shown["$($w.Class): $($w.Text)"] = 1 }
        }
        if (((Get-Date) - $t).TotalSeconds -gt $timeout) { $late = $true; KillAll; $null = WaitFor { $u.Done } 20; break }
        Start-Sleep -Milliseconds 100
    }
    if ($u.Rc2 -ne 99) { $null = WaitFor { -not (TempLeft $temp) } 60 }                  # 99: killed by At, so nothing cleans up
    @{ rc = $(if ($late) { 'timeout' } else { $u.Rc1 }); rc2 = $u.Rc2; log = "$(Read1 $log)"; windows = @($shown.Keys); lock = $wasHeld; seconds = [math]::Round($u.Seconds, 1); trouble = $u.Trouble }
}
$Quiet = '/VERYSILENT /SUPPRESSMSGBOXES'
function Uninstall([string]$tag, [string]$more = '', [string]$exe = "$App\unins000.exe") {
    $r = EndUn (StartUn $tag "$Quiet $more" $exe)
    Check "$tag`: exit 0" ($r.rc -eq 0 -and $r.rc2 -eq 0) ("exit $($r.rc), its copy $($r.rc2), $($r.trouble); log ends: " + ($r.log.TrimEnd() -split "`n" | Select-Object -Last 5))
    Check '  shows no window' (-not $r.windows.Count) $r.windows
    Emit ([ordered]@{ case = $Case; timing = $tag; seconds = $r.seconds }); $r
}
# An uninstalled PC: nothing registered, and in the program's folder nothing but $left (names).
function Gone([string]$a = $App, [string[]]$left = @()) {
    Check '  uninstall entry gone' (-not (Test-Path -LiteralPath $UnKey))
    Check '  HKCU\Software\FFTCalculator gone' (-not (Test-Path -LiteralPath $Key))
    Check '  shortcuts gone' (-not (Test-Path -LiteralPath $StartLnk) -and -not (Test-Path -LiteralPath $DeskLnk))
    $now = @(Get-ChildItem -LiteralPath $a -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.Name } | Sort-Object)
    if ($left.Count) { Check "  in the program's folder only: $($left -join ', ')" (($now -join '|') -eq (($left | Sort-Object) -join '|')) $now } else { Check "  the program's folder is gone" (-not [T]::Exists($a)) $now }
    $t = TempLeft; Check '  its temporary copy is gone' (-not $t.Count) $t
    $p = @(Procs | ForEach-Object { $_.Name }); Check '  no process left, the lock let go' (-not $p.Count -and -not (LockHeld)) $p
}
# Graham, 2026-12-21: "It should only mention the DB's presence if it was supposed to delete the DB and didn't for some
# reason." Told to delete it, the log must say why it did not ($NotDel); otherwise nothing is said of a database that stays.
$NotDel = 'The database (is kept|will not be deleted): '
# Case-sensitive: the log's command line holds the case's name ("... the database is to stay.log"), the messages begin "The".
function Unsaid($r) { Check '  nothing is said of the database that stays' ("$($r.log)`n$($r.windows)" -cnotmatch 'The database (is|in|was|will) ') @("$($r.log)" -split "`n" | Where-Object { $_ -cmatch 'The database (is|in|was|will) ' }) }
function Same([string]$what, $a, $b) { $d = [T]::Diff($a, $b); Check $what (-not $d.Count) (@("$($d.Count) differences") + $d[0..4]) }
# The install and its database, registry entries and shortcuts, to compare before and after.
function State([string]$db = $Data) {
    $s = [T]::List($App, $false); foreach ($k in [T]::List($db, $true).GetEnumerator()) { $s["<database>\$($k.Key)"] = $k.Value }
    foreach ($k in $UnKey, $Key) { $i = Get-Item -LiteralPath $k -ErrorAction SilentlyContinue; if ($i) { foreach ($v in $i.GetValueNames()) { $s["<registry>\$($i.PSChildName)\$v"] = "$($i.GetValue($v))" } } }
    foreach ($l in $StartLnk, $DeskLnk) { $s["<shortcut>\$l"] = "$([IO.File]::Exists($l))" }; $s
}
# A run that must refuse, for the reason in $why, and change nothing.
function Refused([string]$tag, [string]$more, [string]$why, [string]$db = $Data, [string]$args2 = $Quiet) {
    $b = State $db; $r = EndUn (StartUn $tag "$args2 $more"); $now = State $db
    Check "refuses: $tag" ($r.rc -ne 0 -and $r.rc -ne 'timeout') "exit $($r.rc), its copy $($r.rc2)"
    Check '  gives its own reason' ($r.log -match $why) ("wanted /$why/; log ends: " + ($r.log.TrimEnd() -split "`n" | Select-Object -Last 6))
    if ($args2 -eq $Quiet) { Check '  shows no window' (-not $r.windows.Count) $r.windows } else { if ("$($r.windows)" -notmatch $why -and $why -match '^Another FFTCalculator') { $r.windows += Told 'refused' 10; OkMessage }; Check '  shows the reason in a box' ("$($r.windows)" -match $why) $r.windows }
    Same '  changes nothing' $b $now
    $t = TempLeft; Check '  its temporary copy is gone' (-not $t.Count) $t
}
function EnvNow {
    $o = @()
    foreach ($k in 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment', 'HKCU:\Environment') {
        $i = Get-Item -LiteralPath $k; foreach ($n in $i.GetValueNames() | Sort-Object) { if ($n -notlike 'OneDrive*') { $o += "$k|$n=$($i.GetValue($n, $null, 'DoNotExpandEnvironmentNames'))" } } }
    $o -join "`n"
}
# The names at every place an install or the app could leave something. Windows' own first-logon items are set aside.
function Footprint {
    $d = New-Object 'Collections.Generic.Dictionary[string,string]' ([StringComparer]::OrdinalIgnoreCase)
    foreach ($k in 'HKCU:\Software', 'HKCU:\Software\Classes', 'HKCU:\Software\Python', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths') { Get-ChildItem -LiteralPath $k -ErrorAction SilentlyContinue | ForEach-Object { $d["$k\$($_.PSChildName)"] = 'key' } }
    foreach ($v in @(Get-Item 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -ErrorAction SilentlyContinue | ForEach-Object { $_.GetValueNames() })) { $d["Run\$v"] = 'value' }
    foreach ($p in $env:USERPROFILE, $env:LOCALAPPDATA, "$env:LOCALAPPDATA\Programs", $env:APPDATA, "$env:USERPROFILE\Documents", [Environment]::GetFolderPath('Desktop'), 'Q:\', 'R:\', $env:ProgramData) { Get-ChildItem -LiteralPath $p -Force -ErrorAction SilentlyContinue | ForEach-Object { $d["$p\$($_.Name)"] = 'item' } }
    Get-ChildItem -LiteralPath ([Environment]::GetFolderPath('Programs')) -Recurse -Force | ForEach-Object { $d[$_.FullName] = 'item' }
    foreach ($k in @($d.Keys)) { if ($k -match 'OneDrive|\\Comms$|\\System Volume Information$|\\ConnectedDevicesPlatform$|\\D3DSCache$|\\PeerDistRepub$|\\ntuser|\\Programs$') { $null = $d.Remove($k) } }; $d
}
function SameFootprint($before) { $d = @([T]::Diff($before, (Footprint)) | Where-Object { $_ -like 'new:*' })
    # Windows registers its own file types, and its Store apps' App Paths (ms-teams.exe, olk.exe; 2026-12-21), while a
    # test runs; one of ours would name Python or the program.
    $win = @($d | Where-Object { $_ -match '\\Software\\Classes\\|\\App Paths\\' -and $_ -notmatch 'plasma|themis|python|\.py' }); $d = @($d | Where-Object { $win -notcontains $_ })
    if ($win) { Emit ([ordered]@{ case = $Case; note = "$($win.Count) file types and App Paths Windows registered meanwhile were set aside: $($win -join '; ')" }) }; Check 'the PC has nothing it did not have before the install' (-not $d.Count) $d }

# ------------------------------------------------------------------------------------------------- the wizard's hands
function Snap($w, [string]$what) {
    try { $r = New-Object T+RECT; [T]::GetWindowRect([IntPtr]$w.H, [ref]$r) | Out-Null
        $b = New-Object Drawing.Bitmap ($r.Right - $r.Left), ($r.Bottom - $r.Top); $g = [Drawing.Graphics]::FromImage($b); $g.CopyFromScreen($r.Left, $r.Top, 0, 0, $b.Size)
        $script:Shot++; $b.Save((Join-Path $Shots ("{0:D2}-{1}.png" -f $script:Shot, $what))); $g.Dispose(); $b.Dispose() } catch { }
}
function KidsText($w) { (@([T]::Kids($w.H) | ForEach-Object { $_.Text }) -join "`n").Replace('&', '').Trim() }
function Box { $u = $script:U; [T]::Top() | Where-Object { $_.Class -eq '#32770' -and ($_.Pid -eq $u.Pid1 -or $_.Pid -eq $u.Pid2) } | Select-Object -First 1 }
# A message that the lock is held: the program's own box, or one Windows shows for a program that has ended already.
function Message { [T]::Top() | Where-Object { $_.Class -eq '#32770' -and (KidsText $_) -match 'Another FFTCalculator program is running' } | Select-Object -First 1 }
# Reads that message, and presses OK in one that Windows shows (it shows one at a time).
function Told([string]$what, [int]$s = 30) { $m = WaitFor { Message } $s; if ($m) { Snap $m $what; KidsText $m } else { '(no message)' } }
function OkMessage { $m = Message; if ($m) { $k = [T]::Kids($m.H) | Where-Object { $_.Class -eq 'Button' } | Select-Object -First 1; if ($k) { [T]::Click($k.H) }; if (-not (WaitFor { -not (Message) } 5)) { Emit ([ordered]@{ case = $Case; note = 'a message Windows shows could not be closed from here' }) } } }
# Reads the next box, presses $label, waits for it to close; what it said and which button Enter would have pressed.
function Answer([string]$label, [int]$s = 60) {
    $w = WaitFor { if ($script:U.Done) { 'ended' } else { Box } } $s; if (-not $w -or $w -eq 'ended') { return @{ text = '(no box)'; default = '' } }
    Start-Sleep -Milliseconds 300; $t = KidsText $w; Snap $w "box-$label"; $kids = [T]::Kids($w.H) | Where-Object { $_.Class -eq 'Button' }
    $def = $kids | Where-Object { [T]::GetDlgCtrlID([IntPtr]$_.H) -eq [T]::DefId($w.H) } | Select-Object -First 1
    $b = $kids | Where-Object { $_.Text.Replace('&', '') -eq $label } | Select-Object -First 1; if (-not $b) { return @{ text = "(no '$label' button) $t"; default = '' } }
    [T]::Click($b.H); $null = WaitFor { $b2 = Box; -not $b2 -or $b2.H -ne $w.H } 30
    @{ text = $t; default = $(if ($def) { $def.Text.Replace('&', '') }) }
}
# As Windows' Settings starts it: the registered command, no options.
function OpenUn([string]$tag) { $script:U = StartUn "wizard-$tag" '' "$(Val $UnKey 'UninstallString')".Trim('"') }
$Sure = 'completely remove FFTCalculator'; $Asks = 'Also delete the database'; $Ended = 'successfully removed'

# --------------------------------------------------------------------------------------------------------------- cases
function Case-default {
    Wipe; $e = EnvNow; $f = Footprint; Install 'default'; Capture
    $q = "$(Val $UnKey 'QuietUninstallString')"; $m = [regex]::Match($q, '^"([^"]+)"\s+(.+)$')
    Check 'the registered commands name this uninstaller' ($m.Success -and $m.Groups[1].Value -eq "$App\unins000.exe" -and "$(Val $UnKey 'UninstallString')".Trim('"') -eq "$App\unins000.exe") $q
    Fill $Data; Use; (Get-Item -LiteralPath "$App\fftcalculator_config.json").IsReadOnly = $true; $db = [T]::List($Data, $true)
    # the quiet command as registered, started from its own folder, as a double-click there would
    $r = EndUn (StartUn 'the registered quiet command' $m.Groups[2].Value $m.Groups[1].Value $App)
    Check 'the registered quiet command: exit 0' ($r.rc -eq 0 -and $r.rc2 -eq 0) "exit $($r.rc), its copy $($r.rc2) $($r.trouble)"
    Emit ([ordered]@{ case = $Case; timing = 'uninstall'; seconds = $r.seconds })
    Check '  asks nothing' (-not @($r.windows | Where-Object { $_ -notmatch '^TUninstallProgressForm' }).Count) $r.windows
    Check '  holds the lock while it runs' $r.lock
    Gone $App 'data'; Same '  the database is kept, byte for byte' $db ([T]::List($Data, $true))
    Unsaid $r
    Check 'global environment and PATH unchanged' ((EnvNow) -eq $e)
    [T]::Rd($App); SameFootprint $f
}

function Case-database {
    Wipe; $f = Footprint; Install 'default'; Fill $Data; Use
    # the user's own folder, reached by links from inside the install: the links go, what they point at stays
    $o = 'Q:\sot-outside'; [T]::Put("$o\mine.txt", 'mine'); [T]::Put("$o\deep\two.txt", 'two'); $keep = [T]::List($o, $true)
    foreach ($l in "$Data\pydata\link", "$App\cache\link", "$App\tmp\link", "$App\program\app\link") { Junction $l $o }
    $long = ('n' * 60 + '\') * 4 + 'deep.bin'                    # over 260 characters below any folder
    foreach ($d in "$Data\pydata", "$App\cache", "$App\tmp", "$App\program\python\Lib") { [T]::Put("$d\$long", 'x') }
    [T]::Put("$Data\Ω 数据 😀\my own notes.txt", 'in the database folder'); [T]::MkDir("$Data\empty\folder")
    [T]::Attr("$Data\corrupted.txt", 1); [T]::Attr("$Data\pydata\mms_preprocessed.sqlite", 7); [T]::Attr("$Data\batches", 3); [T]::Attr("$App\program\app\event_window.py", 7); [T]::Attr("$App\cache\matplotlib\fontlist.json", 1)
    $r = Uninstall 'everything, database too' '/DELETEDATABASE'; Gone
    Check '  the log says the database goes' ($r.log -match 'The database will be deleted')
    Check '  the log reports nothing left' ($r.log -notmatch 'Not (removed|deleted): ')
    Same 'what the links pointed at is untouched' $keep ([T]::List($o, $true))
    Wipe; SameFootprint $f
}

function Case-elsewhere {
    Wipe; $f = Footprint; $limit = 258 - [int]$Facts.longest; $top = 'Q:\sot made'
    $dir = "$top\Ω 数据 😀 it's (a) & b, "; $dir += 'x' * ($limit - $dir.Length - 1 - $Name.Length); $a = "$dir\$Name"
    $db = "R:\sot Δ db's & co; 100%TEMP%\db"; [T]::Put("$(Split-Path -Parent $db)\neighbour.txt", 'mine')
    Install 'longest-unicode' "/DIR=`"$dir`" /DATAROOT=`"$db`""; Fill $db; Use $a
    if ($a.Length -ne $limit -or -not (Test-Path -LiteralPath "$a\unins000.exe")) { throw "SETUP: not installed at the longest length ($($a.Length))" }
    $null = Uninstall "a $limit-character Unicode folder, database on another drive" '/DELETEDATABASE' "$a\unins000.exe"; Gone $a
    Check '  every folder Setup made for the program is gone' (-not [T]::Exists($top)) @([T]::List($top, $false).Keys)
    Check '  the database folder is gone' (-not [T]::Exists($db)) @([T]::List($db, $false).Keys)
    Check '  the file beside it is kept' ((Read1 "$(Split-Path -Parent $db)\neighbour.txt") -eq 'mine')
    Wipe; SameFootprint $f
}

function Case-mine {
    # a folder that was there before, a database Setup used but did not take (it held files and no ID), the user's files
    Wipe; $dir = 'Q:\sot-mine\chosen'; $db = 'Q:\sot-mine\db'; [T]::MkDir($dir); [T]::Put("$db\pydata\old.cdf", 'from before'); [T]::Put("$db\notes.txt", 'mine')
    Install 'existing-folder' "/DIR=`"$dir`" /DATAROOT=`"$db`""; $a = "$dir\$Name"; Use $a
    if (Val $Key 'InstallId') { throw 'SETUP: Setup took a database folder that already held files' }
    [T]::Put("$a\notes.txt", 'mine'); [T]::Put("$a\my folder\a.txt", 'mine'); $b = [T]::List($db, $true)
    $r = Uninstall "the user's files beside everything" '/DELETEDATABASE' "$a\unins000.exe"; Gone $a @('my folder', 'notes.txt')
    Check "  the user's files are intact" ((Read1 "$a\notes.txt") -eq 'mine' -and (Read1 "$a\my folder\a.txt") -eq 'mine')
    Same '  a database Setup did not take is kept' $b ([T]::List($db, $true)); Check '  and the log says why' ($r.log -match "${NotDel}no install ID was recorded")
    # the same folder, with nothing of the user's: the program's folder goes, the one that was there before stays
    Wipe; [T]::MkDir($dir); Install 'existing-empty-folder' "/DIR=`"$dir`""
    $null = Uninstall 'a folder that was there before' '/DELETEDATABASE' "$a\unins000.exe"; Gone $a
    Check '  the folder that was there before is kept, empty' ([T]::Exists($dir) -and -not [T]::List($dir, $false).Count)
}

function Case-refuse {
    Light; $py = "$App\program\app\event_window.py"
    HoldLock; Refused 'another FFTCalculator program holds the lock' '' 'Another FFTCalculator program is running'
    Refused 'the lock, without /SUPPRESSMSGBOXES' '' 'Another FFTCalculator program is running' $Data '/VERYSILENT'; LetGo
    $n = 0; foreach ($f in 'program\app\event_window.py', 'tmp\left.tmp', 'cache\matplotlib\fontlist.json', 'logs\fftcalculator.log', 'README.md', 'fftcalculator_config.json', 'startup-error.log', 'is-AB12C.tmp\part.bin') {
        $n++; Hold "$App\$f" $(if ($n % 2) { 1 } else { 0 }); Refused "open in another program: $f" '' ('Refused: ' + [regex]::Escape("$App\$f") + ' is open in .*powershell'); LetGo }
    Hold $py 7; Refused 'open, but shared for deletion' '' 'The folder .*\\program\\app is in use'; LetGo      # Windows renames such a file, but not its folder
    Hold $py; Refused 'a file open, without /SUPPRESSMSGBOXES' '' 'event_window\.py is open in .*powershell' $Data '/SILENT'; LetGo
    $p = Start-Process cmd.exe '/k' -WorkingDirectory "$App\program\app" -WindowStyle Hidden -PassThru
    Refused "a program's working folder" '' 'The folder .*\\program\\app is in use'; Stop-Process -Id $p.Id -Force
    Hold "$Data\pydata\mms1\scm\brst\l2\scb\2017\03\15\a.cdf"; Refused 'a CDF is open, told to delete the database' '/DELETEDATABASE' 'a\.cdf is open in .*powershell'; LetGo
    Hold "$Data\pydata\mms_preprocessed.sqlite" 3; Refused 'the archive is open, told to delete the database' '/DELETEDATABASE' "The database's archive, .*mms_preprocessed\.sqlite, is open in .*powershell"
    # (shared for reading and writing, as SQLite opens it) the same open archive must not stop an uninstall that keeps the database
    $db = [T]::List($Data, $true); $r = Uninstall 'the archive is open, the database is to stay'; LetGo; Unsaid $r; Gone $App 'data'; Same '  the database is kept' $db ([T]::List($Data, $true))
    # the program's folder moved away, a link in its place
    Light; [T]::MkDir('Q:\sot-moved'); & robocopy.exe $App 'Q:\sot-moved' /E /MOVE /NFL /NDL /NJH /NJS | Out-Null; if ([T]::Exists($App)) { [IO.Directory]::Delete($App, $true) }
    Junction $App 'Q:\sot-moved'; $b = [T]::List('Q:\sot-moved', $true); Refused "the program's folder is a link" '' 'is a link|reached through'
    Same '  what the link points at is untouched' $b ([T]::List('Q:\sot-moved', $true)); [IO.Directory]::Delete($App)
}

# Told to delete the database, the uninstaller must keep $db, for the reason in $why, and still remove the program.
function Theirs([string]$db) {            # the database's files, without the program's own when its folder is inside $db
    $l = [T]::List($db, $true)
    foreach ($k in @($l.Keys)) { if ($(if ($db -eq $App) { $Items -notcontains $k.Split('\')[0] } else { $db -ne $Data -and "$db\$k\" -like "$App\*" })) { $null = $l.Remove($k) } }; $l
}
function Kept([string]$what, [string]$db, [string]$why, [string[]]$left = @()) {
    $b = Theirs $db; if (-not $b.Count) { throw "SETUP: nothing in $db to keep" }; $r = Uninstall $what '/DELETEDATABASE'; Same '  every file of it is kept' $b (Theirs $db)
    if ($why) { Check '  the log says why' ($r.log -match "$NotDel.*$why") (@($r.log -split "`n" | Where-Object { $_ -match 'database' })) }; Gone $App $left
}
function Case-kept {
    $noId = 'does not hold this install''s ID'
    Light; [T]::Put("$Data\$IdFile", '0123456789ABCDEF0123456789ABCDEF'); Kept 'the folder holds another install''s ID' $Data $noId 'data'
    Light; [IO.File]::Delete("$Data\$IdFile"); Kept 'the folder holds no ID' $Data $noId 'data'
    Light; Remove-ItemProperty -LiteralPath $Key -Name InstallId; Kept 'no ID is registered' $Data 'no install ID was recorded' 'data'
    Light; Set-ItemProperty -LiteralPath $Key -Name InstallId -Value ''; [T]::Put("$Data\$IdFile", ''); Kept 'both IDs are empty' $Data 'no install ID was recorded' 'data'
    Light; DbAt 'Q:\sot-docs' ; [IO.File]::Delete("Q:\sot-docs\$IdFile"); [T]::Put('Q:\sot-docs\thesis.docx', 'mine'); Kept 'the registry names a folder of the user''s' 'Q:\sot-docs' $noId
    Light; [T]::Put('R:\sot-file.txt', 'mine'); DbAt 'R:' 'R:/'
    try { Kept 'the database is a whole drive' 'R:\' 'is a whole drive' } finally { foreach ($x in $Items + 'sot-file.txt') { [T]::Rd("R:\$x") } }
    Light; DbAt $App; Kept 'the database is the program''s folder' $App 'holds the program''s folder' $Items
    $up = Split-Path -Parent $App; Light; [T]::Put("$up\sot-neighbour\other.txt", 'mine'); DbAt $up
    try { Kept 'the database holds the program''s folder' $up 'holds the program''s folder' } finally { foreach ($x in $Items) { [T]::Rd("$up\$x") } }
    Light; DbAt 'Q:\sot-real\db'; Junction 'Q:\sot-link' 'Q:\sot-real'; Set-ItemProperty -LiteralPath $Key -Name DataRoot -Value 'Q:/sot-link/db'
    Kept 'the database is reached through a link' 'Q:\sot-real' 'reached through Q:\\sot-link, a link'
    # a database it cannot find: the uninstall goes through, and the log says the database was not deleted
    Light; Set-ItemProperty -LiteralPath $Key -Name DataRoot -Value 'Y:/db'; Kept 'the database''s drive is gone' $Data 'Y:\\db is not there' 'data'
    Light; [T]::Rd($Data); $null = Uninstall 'the database folder was deleted by hand' '/DELETEDATABASE'; Gone
    Light; Remove-Item -LiteralPath $Key -Recurse; Kept 'HKCU\Software\FFTCalculator is missing' $Data 'the registry does not say where it is' 'data'
    # controls: the deletion does work, with the path written another way, and takes nothing outside the folder
    Light; DbAt 'Q:\sot-db' 'q:/SOT-db/'; [T]::Put('R:\sot-cdfs\mms1\a.cdf', 'mine'); [T]::Put('Q:\sot-db2\x.txt', 'mine')
    $c = Read1 "$App\fftcalculator_config.json" | ConvertFrom-Json; $c.cdf_dir = 'R:/sot-cdfs'; [T]::Put("$App\fftcalculator_config.json", ($c | ConvertTo-Json -Depth 8))
    $null = Uninstall 'control: its own database, written q:/SOT-db/' '/DELETEDATABASE'; Gone; Check '  is deleted' (-not [T]::Exists('Q:\sot-db')) @([T]::List('Q:\sot-db', $false).Keys)
    Check '  a CDF folder outside the database, and a folder named alike, are untouched' ((Read1 'R:\sot-cdfs\mms1\a.cdf') -eq 'mine' -and (Read1 'Q:\sot-db2\x.txt') -eq 'mine')
}

# A file the user may not delete: its own permissions forbid it, and its folder's.
function Forbid([string]$file) { $me = '*' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; & icacls.exe $file /deny "${me}:(DE)" | Out-Null; & icacls.exe (Split-Path -Parent $file) /deny "${me}:(DC)" | Out-Null }
function Allow([string]$file) { $me = '*' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; foreach ($p in (Split-Path -Parent $file), $file) { & icacls.exe $p /remove:d $me | Out-Null } }
function Pad([int]$n) { for ($i = 0; $i -lt $n; $i++) { [IO.File]::WriteAllText("$App\program\app\pad$i.txt", 'x') } }      # gives the uninstaller seconds of work
function Case-left {
    Light; $x = "$App\cache\matplotlib\fontlist.json"; Forbid $x
    try { $r = Uninstall 'a file the user may not delete' ''
        Check '  the log names what is left, and why' ($r.log -match 'Not removed: .*\\cache' -and $r.log -match 'Why: Nothing holds them open now') (@($r.log -split "`n" | Where-Object { $_ -match 'Not removed|Why:' }))
        Check '  only that is left' ((@(Get-ChildItem -LiteralPath $App -Force | ForEach-Object { $_.Name } | Sort-Object) -join '|') -eq 'cache|data') } finally { Allow $x }
    # another program opens the database, and a file in cache\, after the uninstall began
    Light; Pad 3000; $db = [T]::List($Data, $true); $u = StartUn 'files opened after it began' "$Quiet /DELETEDATABASE"
    $u.At('The database will be deleted', 1, @("$Data\pydata\mms1\scm\brst\l2\scb\2017\03\15\a.cdf", "$App\cache\matplotlib\fontlist.json")); $r = EndUn $u; $u.LetGo()
    if (-not $u.Fired) { throw "SETUP: the files were not opened in time ($($u.Trouble))" }
    Same 'files opened after it began: the database is kept whole' $db ([T]::List($Data, $true))
    Check '  the log says why' ($r.log -match 'The database is kept, in use since the uninstall began: .*a\.cdf is open in .*powershell')
    Check '  and names the other file and its holder' ($r.log -match 'Not removed: .*\\cache' -and $r.log -match 'Why: .*(fontlist\.json|cache).*powershell') (@($r.log -split "`n" | Where-Object { $_ -match 'Not removed|Why:' }))
    Check '  everything else is gone' ((@(Get-ChildItem -LiteralPath $App -Force | ForEach-Object { $_.Name } | Sort-Object) -join '|') -eq 'cache|data')
    # two uninstallers at once
    Light; Pad 6000; $a = StartUn 'the first of two' $Quiet; $al = $script:ULog; $null = WaitFor { (Read1 $al) -match 'The lock is held' } 30
    $b = StartUn 'the second of two' $Quiet; $over = -not $a.Done; $rb = EndUn $b; $script:ULog = $al; $ra = EndUn $a
    if (-not $over) { throw 'SETUP: the first uninstaller had ended before the second started' }
    Check 'two at once: the second stops, saying nothing on screen' ($rb.rc -ne 0 -and -not $rb.windows.Count) "exit $($rb.rc); $($rb.windows)"
    Check '  the first finishes: exit 0' ($ra.rc -eq 0 -and $ra.rc2 -eq 0) "exit $($ra.rc), its copy $($ra.rc2)"; Gone $App 'data'
}

function Case-damaged {
    Light; $dat = "$App\unins000.dat"; $bytes = [IO.File]::ReadAllBytes($dat)
    foreach ($d in @('missing', 0), @('cut short', 1000), @('empty', 0)) {
        if ($d[0] -eq 'missing') { [IO.File]::Delete($dat) } else { [IO.File]::WriteAllBytes($dat, [byte[]]@($bytes | Select-Object -First $d[1])) }
        $b = State; $r = EndUn (StartUn "unins000.dat $($d[0])" $Quiet)
        Check "unins000.dat $($d[0]): stops, exit not 0" ($r.rc -ne 0 -and $r.rc -ne 'timeout') "exit $($r.rc), its copy $($r.rc2); showed: $($r.windows)"
        Same '  changes nothing' $b (State); Emit ([ordered]@{ case = $Case; note = "unins000.dat $($d[0]): on screen: $($r.windows -join ' | ')" })
    }
    # most of it already deleted by hand
    Light; [T]::Rd("$App\program"); Remove-Item -LiteralPath $StartLnk, $DeskLnk, "$App\README.md", "$App\fftcalculator_config.json" -Force
    $null = Uninstall 'program\, shortcuts, settings already deleted by hand' '/DELETEDATABASE'; Gone
    # a temp folder with every character cmd.exe minds but %
    Light; $t = "Q:\sot tmp Ω 数据 & (x) ^ 'y'! ,;="; [T]::MkDir($t); $r = EndUn (StartUn 'odd TEMP' $Quiet "$App\unins000.exe" $env:SystemRoot @('TEMP', $t, 'TMP', $t)) 900 $t
    Check 'an odd temp folder: exit 0' ($r.rc -eq 0 -and $r.rc2 -eq 0) "exit $($r.rc), its copy $($r.rc2)"; $l = @([T]::List($t, $false).Keys); Check '  and nothing is left in it' (-not $l.Count) $l; Gone $App 'data'
}

function KillMidway([string]$tag, [string]$more, [string]$a) {
    $all = [T]::List("$a\program", $false).Count; $u = StartUn $tag "$Quiet $more" "$a\unins000.exe"; $u.At('Deleting file: ', 2000, $null); $r = EndUn $u
    $now = [T]::List("$a\program", $false).Count
    if (-not $u.Fired -or $now -ge $all -or -not (Test-Path -LiteralPath "$a\unins000.dat")) { throw "SETUP: not killed partway ($now of $all left, fired $($u.Fired)) $($u.Trouble)" }
    $script:Killed = @(TempLeft | Where-Object { $_ -notlike '*-uninstall.tmp' }); $kb = [math]::Round((@($script:Killed | ForEach-Object { Get-ChildItem -LiteralPath "$env:TEMP\$_" -Recurse -File -Force }) | Measure-Object Length -Sum).Sum / 1KB)
    Emit ([ordered]@{ case = $Case; note = "the killed uninstaller leaves its scratch folder in the temp folder: $($script:Killed -join ', ') ($kb KB)" })
    Write-Host "    (killed with $now of $all items of program\ left)"; Emit ([ordered]@{ case = $Case; note = "$tag`: killed with $now of $all items of program\ left; entry $(Test-Path -LiteralPath $UnKey), key $(Test-Path -LiteralPath $Key)" })
    Check "$tag`: Windows let the lock go" (WaitFor { -not (LockHeld) } 10)
}
function Case-killed {
    Wipe; $a = "Q:\sot-kill\$Name"; $db = 'Q:\sot-kill-db'; Install 'to-kill' "/DIR=`"$a`" /DATAROOT=`"$db`""; Fill $db; Use $a; $b = [T]::List($db, $true)
    KillMidway 'killed partway' '/DELETEDATABASE' $a; Same '  the database is not touched yet' $b ([T]::List($db, $true))
    $r = Uninstall 'run again' '/DELETEDATABASE' "$a\unins000.exe"; Gone $a
    $there = [T]::Exists($db); Check '  the database: deleted as told, or the log says it is kept' (-not $there -or $r.log -match $NotDel) "the folder is there: $there; the log on it: $(@($r.log -split "`n" | Where-Object { $_ -match 'database' }))"
    if ($there) { Same '  what is kept is whole' $b ([T]::List($db, $true)) }
    Check '  the folder Setup made is gone' (-not [T]::Exists('Q:\sot-kill'))
    # the other way back: Setup again, then uninstall as usual
    Wipe; Install 'default'; Fill $Data; $b = [T]::List($Data, $true); KillMidway 'killed again' '' $App
    Install 'over-the-half-removed'; $b.Remove($IdFile) | Out-Null; $now = [T]::List($Data, $true); $null = $now.Remove($IdFile); Same '  Setup again finds the database whole' $b $now
    $null = Uninstall 'uninstall after Setup again' '/DELETEDATABASE'; Gone
}

function Case-upgrade {
    # a folder made by the older Setup, two deep, with a file of the user's in the upper one
    Wipe; $dir = 'Q:\sot-up\new\deeper'; [T]::MkDir('Q:\sot-up'); Install "older-$($Facts.older_version)" "/DIR=`"$dir`"" 'older.exe'; $a = "$dir\$Name"
    if ((Val $UnKey 'DisplayVersion') -ne $Facts.older_version) { throw 'SETUP: the older version is not the one registered' }
    Use $a; [T]::Put("$a\program\app\only_in_the_old_one.py", 'x'); Install 'upgrade'; Fill "$a\data"; [T]::Put('Q:\sot-up\new\mine.txt', 'mine')
    $null = Uninstall 'after an upgrade' '/DELETEDATABASE' "$a\unins000.exe"; Gone $a
    Check '  the folder Setup made goes, the one with the user''s file stays' (-not [T]::Exists($dir) -and (Read1 'Q:\sot-up\new\mine.txt') -eq 'mine') @([T]::List('Q:\sot-up', $false).Keys)
}

# Graham, 2026-12-21: "Mutex should always come first, uninstaller shouldn't make anything unless it's absolutely sure the
# mutex is unlocked." Inno opens unins000.dat for itself alone before the uninstaller's own code runs, so a refused
# uninstaller that stays open is in the way of the program that has the lock: it must end, not wait in a box.
function Case-lock {
    Wipe; Install 'default'; Capture; Fill $Data; $s = State; HoldLock; OpenUn 'lock-held'; $m = Told 'lock-held'
    Check 'lock held: a message says why' ($m -match 'Another FFTCalculator program is running') $m
    Check '  with that message up, the uninstaller has ended' (WaitFor { $script:U.Done } 15); Check '  its exit code is not 0' ($script:U.Rc1 -ne 0) $script:U.Rc1
    $why = ''; try { [T]::Hold("$App\unins000.dat", 0).Close() } catch { $why = "$_" }; Check '  and unins000.dat is not held' (-not $why) $why
    Same '  nothing is changed' $s (State); LetGo
    # Setup installs again, that message still up
    $script:N++; $log = Join-Path $Logs ('{0:D2}-setup-meanwhile.log' -f $script:N); $p = Start-Process -FilePath (Join-Path $Here 'setup.exe') -ArgumentList "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=`"$log`"" -PassThru; $null = $p.Handle
    if (-not $p.WaitForExit(600000)) { KillAll }; Check 'Setup runs with that message up: exit 0' ($p.ExitCode -eq 0) "exit $($p.ExitCode): $((Read1 $log).TrimEnd() -split "`n" | Select-Object -Last 4)"
    $n = @(Get-ChildItem -LiteralPath $App -Filter 'unins*' | ForEach-Object { $_.Name } | Sort-Object) -join ', '; Check '  one uninstaller in the folder, as before' ($n -eq 'unins000.dat, unins000.exe') $n
    Check '  and it is the registered one' ("$(Val $UnKey 'UninstallString')".Trim('"') -eq "$App\unins000.exe") (Val $UnKey 'UninstallString')
    if ($script:U.Done) { OkMessage; $null = Uninstall 'an uninstall afterwards' } else { foreach ($a in 'Retry', 'Yes', 'No', 'OK') { $null = Answer $a }; $null = EndUn $script:U }
    Gone $App 'data'
    # the app, started from its shortcut while the uninstaller asks its first question
    Wipe; Install 'for-the-app'; Fill $Data; [T]::Rd("$App\tmp"); [T]::Rd("$App\cache"); OpenUn 'app-started'; $null = WaitFor { Box } 30; $s = State
    Start-Process -FilePath $StartLnk; $null = WaitFor { @(Get-Process pythonw -ErrorAction SilentlyContinue).Count } 20; $m = Told 'app-started'
    Check 'the app started while the uninstaller is open: a message says why not' ($m -match 'Another FFTCalculator program is running') $m
    Check '  with that message up, the app has ended' (WaitFor { -not @(Get-Process pythonw -ErrorAction SilentlyContinue).Count } 15)
    Same '  it made nothing and changed nothing' $s (State)
    $null = Answer 'Yes'; $null = Answer 'No'; $null = Finish 'the uninstall goes on, that message still up'; Gone $App 'data'; OkMessage
}

function Finish([string]$tag) { $b = Answer 'OK' 300; $r = EndUn $script:U; Check "$tag`: ends by saying it is removed, exit 0" ($b.text -match $Ended -and $r.rc -eq 0 -and $r.rc2 -eq 0) "exit $($r.rc), its copy $($r.rc2); box: $($b.text)"; $r }
function Case-wizard {
    $cdf = "$Data\pydata\mms1\scm\brst\l2\scb\2017\03\15\a.cdf"; $py = "$App\program\app\event_window.py"
    # No to the first question (the lock held: Case-lock)
    Light; $s = State; OpenUn 'no'; $b = Answer 'No'; Check 'it asks "Are you sure" first' ($b.text -match $Sure) $b.text
    Check '  whose default is No' ($b.default -eq 'No') $b.default; $r = EndUn $script:U; Check '  No stops it' ($r.rc -ne 0) "exit $($r.rc)"; Same '  and nothing is changed' $s (State)
    # a file open, closed on Retry; the database question answered No
    Hold $py; $db = [T]::List($Data, $true); OpenUn 'held'; $b = Answer 'Retry'; Check 'a file open: the box names it and the program' ($b.text -match 'event_window\.py is open in .*powershell') $b.text
    $null = WaitFor { Box } 30; LetGo; $null = Answer 'Retry'; $b = Answer 'Yes'; Check '  closed, Retry goes on' ($b.text -match $Sure) $b.text
    $b = Answer 'No'; Check 'it asks about the database, naming its folder' ($b.text -match $Asks -and $b.text -match [regex]::Escape($Data)) $b.text; Check '  No is the default' ($b.default -eq 'No') $b.default
    $r = Finish 'database No'; Unsaid $r; Gone $App 'data'; Same '  the database is kept' $db ([T]::List($Data, $true))
    # Yes, but one of its files is open: Retry asks again, Cancel keeps the database
    Light; $db = [T]::List($Data, $true); Hold $cdf; OpenUn 'database-held'; $null = Answer 'Yes'; $null = Answer 'Yes'
    $b = Answer 'Retry'; Check 'database Yes, a CDF open: the box names it' ($b.text -match 'cannot be deleted now' -and $b.text -match 'a\.cdf is open in .*powershell') $b.text
    $b = Answer 'Cancel'; Check '  Retry while it is open asks again' ($b.text -match 'cannot be deleted now') $b.text; $null = Finish 'then Cancel'; LetGo; Gone $App 'data'; Same '  the database is kept' $db ([T]::List($Data, $true))
    Light; Hold $cdf; OpenUn 'database-freed'; $null = Answer 'Yes'; $null = Answer 'Yes'; $null = WaitFor { Box } 30; LetGo; $null = Answer 'Retry'; $null = Finish 'database Yes, the CDF closed, Retry'; Gone
    # a database it will not delete: not asked, and nothing said of it; the next box is the last one
    Light; [T]::Put("$Data\$IdFile", '0123456789ABCDEF0123456789ABCDEF'); $db = [T]::List($Data, $true); OpenUn 'not-ours'; $null = Answer 'Yes'
    $r = Finish 'not this install''s database: no question, no box about it'; Unsaid $r; Gone $App 'data'; Same '  the database is kept' $db ([T]::List($Data, $true))
    Light; DbAt 'Q:\sot-real\db'; Junction 'Q:\sot-link' 'Q:\sot-real'; Set-ItemProperty -LiteralPath $Key -Name DataRoot -Value 'Q:/sot-link/db'; $db = [T]::List('Q:\sot-real', $true)
    OpenUn 'link'; $null = Answer 'Yes'; $r = Finish 'the database is reached through a link: no question, no box about it'; Unsaid $r; Gone; Same '  the database is kept' $db ([T]::List('Q:\sot-real', $true))
    # something it cannot delete
    Light; $x = "$App\cache\matplotlib\fontlist.json"; Forbid $x; OpenUn 'left'; $null = Answer 'Yes'; $null = Answer 'No'
    $b = Answer 'OK' 120; Check 'a file it cannot delete: a box names what is left' ($b.text -match 'did not delete everything' -and $b.text -match '\\cache') $b.text; $b = Answer 'OK' 60; $null = EndUn $script:U; Allow $x
    Emit ([ordered]@{ case = $Case; note = "after leaving a file, its last box says: $($b.text)" })
    # the real app open, started from its shortcut, then closed; the database deleted
    Wipe; $f = Footprint; Install 'default'; Start-Process -FilePath $StartLnk
    $w = WaitFor { $i = @(Get-Process pythonw -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }); [T]::Top() | Where-Object { $i -contains $_.Pid -and $_.Text -eq 'FFT Calculator' } | Select-Object -First 1 } 600
    if (-not $w) { throw 'SETUP: the app did not open' }
    OpenUn 'app-open'; $m = Told 'app-open'; Check 'FFTCalculator itself is open: it says so' ($m -match 'Another FFTCalculator program is running') $m; $r = EndUn $script:U; Check '  and ends' ($r.rc -ne 0 -and $r.rc -ne 'timeout') "exit $($r.rc)"; OkMessage
    Check '  and the app is still running, its files in place' (@(Get-Process pythonw -ErrorAction SilentlyContinue).Count -and (Test-Path -LiteralPath $py))
    [T]::Close($w.H); if (-not (WaitFor { -not @(Get-Process pythonw -ErrorAction SilentlyContinue).Count } 120)) { throw 'SETUP: the app did not close' }
    OpenUn 'app-closed'; $b = Answer 'Yes'; Check '  closed, the uninstaller goes on' ($b.text -match $Sure) $b.text; $b = Answer 'Yes'; Check '  it asks about the database' ($b.text -match $Asks) $b.text
    $null = Finish 'after the app was used'; Gone; SameFootprint $f
}

# ---------------------------------------------------------------------------------------------------------------- main
Emit ([ordered]@{ case = $Case; start = (Get-Date).ToString('s'); os = (Get-CimInstance Win32_OperatingSystem).Caption; user = $env:USERNAME }); $t = Get-Date; Write-Host "== $Case"
try { & "Case-$Case" | Out-Null } catch {
    if ("$_" -like 'SETUP: *') { Write-Host "  COULD NOT SET UP: $_"; Emit ([ordered]@{ case = $Case; notrun = "$_".Substring(7) }) } else { Check 'case ran to its end' $false "$_ $($_.InvocationInfo.PositionMessage)" }
}
try { Wipe } catch { Write-Host "  $_" }
Emit ([ordered]@{ case = $Case; timing = 'whole case'; seconds = [int]((Get-Date) - $t).TotalSeconds }); Emit ([ordered]@{ case = $Case; end = (Get-Date).ToString('s') }); exit 0
