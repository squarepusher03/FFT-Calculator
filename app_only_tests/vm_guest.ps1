# The suite's side in the test VM (the run script copies this folder and the Setup into C:\vmlab-io and starts this).
#   1. The VM must be clean: no Python, no Python packages, nothing that could make the app work for the wrong reason
#      (the Microsoft Store's python.exe alias is noted, not counted: it only opens the Store).
#   2. Setup is run silently, as a user would get it (copied to Downloads first).
#   3. The suite runs on the Python Setup installed (program\python), against the app Setup installed (program\app),
#      with nothing else on its path.
# Everything it finds goes into <here>\..\results: precheck.json, setup.log, install.json, apptest.log, report.json,
# leftover.txt and, when the run failed, the session folder. Exit code: the suite's (0 all passed, 1 not),
# 10 the VM was not clean, 11 Setup failed, 12 no install found after Setup.
param(
	[Parameter(Mandatory = $true)][string]$Setup,
	[string]$Dir = '',
	[string]$Cases = 'full',
	[string]$Select = '',
	[string]$Tests = '',
	[switch]$NoInstall
)
$ErrorActionPreference = 'Continue'
$suite = $PSScriptRoot
$io = Split-Path -Parent $suite
$results = Join-Path $io 'results'
New-Item -ItemType Directory -Force -Path $results | Out-Null
function Save-Json($name, $obj) { $obj | ConvertTo-Json -Depth 6 | Out-File -FilePath (Join-Path $results $name) -Encoding utf8 }
function Say($msg) { Write-Output ("[{0:HH:mm:ss}] {1}" -f (Get-Date), $msg) }

# ---------------------------------------------------------------------------- 1. a clean VM
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{22763021-5EF8-4BED-B50A-31408F38F271}_is1'
$found = @()
$notes = @()
foreach ($n in 'python.exe', 'python3.exe', 'pythonw.exe', 'py.exe', 'pip.exe', 'conda.exe') {
	foreach ($c in @(Get-Command $n -All -ErrorAction SilentlyContinue)) {
		if ($c.Source -like '*\Microsoft\WindowsApps\*') { $notes += "Store alias (not a Python): $($c.Source)" }
		else { $found += "on PATH: $($c.Source)" }
	}
}
foreach ($k in 'HKCU:\Software\Python', 'HKLM:\Software\Python', 'HKLM:\Software\WOW6432Node\Python') {
	if (Test-Path $k) { $found += "registry: $k" }
}
$roots = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, "$env:LOCALAPPDATA\Programs", $env:APPDATA, 'C:\', 'C:\vmlab-harness')
foreach ($r in $roots) {
	if (-not $r -or -not (Test-Path $r)) { continue }
	foreach ($d in @(Get-ChildItem -LiteralPath $r -Directory -ErrorAction SilentlyContinue)) {
		if ($d.Name -match '^(Python|Anaconda|Miniconda|miniforge|\.venv|venv)' -or $d.Name -eq 'python') {
			$exe = @(Get-ChildItem -LiteralPath $d.FullName -Filter python.exe -Recurse -Depth 2 -ErrorAction SilentlyContinue)
			if ($exe.Count -gt 0) { $found += "folder with a Python: $($d.FullName)" }
			else { $notes += "empty or Python-less folder: $($d.FullName)" }
		}
	}
}
foreach ($v in 'PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONUSERBASE', 'VIRTUAL_ENV', 'CONDA_PREFIX') {
	if ([Environment]::GetEnvironmentVariable($v)) { $found += "environment: $v" }
}
if (-not $NoInstall -and (Test-Path $uninstallKey)) { $found += "FFTCalculator is installed already: $uninstallKey" }
Save-Json 'precheck.json' @{ clean = ($found.Count -eq 0); found = $found; notes = $notes; user = $env:USERNAME;
	windows = (Get-CimInstance Win32_OperatingSystem).Caption; build = [Environment]::OSVersion.Version.ToString() }
foreach ($n in $notes) { Say "note: $n" }
if ($found.Count -gt 0) {
	foreach ($f in $found) { Say "NOT CLEAN: $f" }
	exit 10
}
Say 'clean VM: no Python, no Python packages, no FFTCalculator'

# ---------------------------------------------------------------------------- 2. Setup, silently
if (-not $NoInstall) {
	$downloads = Join-Path $env:USERPROFILE 'Downloads'
	New-Item -ItemType Directory -Force -Path $downloads | Out-Null
	$exe = Join-Path $downloads (Split-Path -Leaf $Setup)
	Copy-Item -LiteralPath $Setup -Destination $exe -Force
	$setupArgs = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', ('/LOG="{0}"' -f (Join-Path $results 'setup.log')))
	if ($Dir) { $setupArgs += ('/DIR="{0}"' -f $Dir) }
	Say "running $exe $($setupArgs -join ' ')"
	$t0 = Get-Date
	$p = Start-Process -FilePath $exe -ArgumentList $setupArgs -Wait -PassThru
	$took = ((Get-Date) - $t0).TotalSeconds
	Say ("Setup exited {0} after {1:N0} s" -f $p.ExitCode, $took)
	if ($p.ExitCode -ne 0) { exit 11 }
}
if (-not (Test-Path $uninstallKey)) { Say 'no FFTCalculator install registered after Setup'; exit 12 }
$loc = (Get-ItemProperty $uninstallKey).InstallLocation.TrimEnd('\')
$python = Join-Path $loc 'program\python\python.exe'
$app = Join-Path $loc 'program\app'
if (-not (Test-Path -LiteralPath $python) -or -not (Test-Path -LiteralPath (Join-Path $app 'event_window.py'))) {
	Say "the install at $loc has no program\python\python.exe or program\app\event_window.py"; exit 12
}
$files = @(Get-ChildItem -LiteralPath $loc -Recurse -File -Force -ErrorAction SilentlyContinue)
Save-Json 'install.json' @{ location = $loc; python = $python; app = $app; files = $files.Count;
	mb = [math]::Round(($files | Measure-Object Length -Sum).Sum / 1MB, 1);
	version = (Get-ItemProperty $uninstallKey).DisplayVersion; setup_seconds = $took;
	pth = @(Get-ChildItem -LiteralPath (Join-Path $loc 'program\python') -Filter '*._pth' -ErrorAction SilentlyContinue | ForEach-Object Name) }
Say "installed at $loc ($($files.Count) files)"

# ---------------------------------------------------------------------------- 3. the suite, on Setup's Python
# %TEMP% holds the 8.3 short name (C:\Users\TEST~1\...); LOCALAPPDATA has the real one, with the CJK user name in it.
# The name is short: Windows paths stop at 260 characters.
$session = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) ('Temp\pct-' + (Get-Date -Format 'HHmmss'))
foreach ($v in @(Get-ChildItem Env: | Where-Object { $_.Name -like 'PYTHON*' })) { Remove-Item -LiteralPath "Env:$($v.Name)" }
$env:APPTEST_ROOT = $session
$env:APPTEST_INSTALL = $loc
$env:APPTEST_REQUIRE_INSTALL = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONIOENCODING = 'utf-8'
function Q($s) { '"' + ($s -replace '"', '\"') + '"' }
$argv = @('-s', '-X', 'utf8', '-u', (Q (Join-Path $suite 'apptest.py')), '--app', (Q $app), '--report', (Q (Join-Path $results 'report.json')))
if ($Cases -eq 'quick') { $argv += @('-m', (Q 'not slow')) }
if ($Select) { $argv += @('-k', (Q $Select)) }
if ($Tests) { $argv += @($Tests -split ' ' | Where-Object { $_ } | ForEach-Object { Q $_ }) }
$log = Join-Path $results 'apptest.log'
$err = Join-Path $results 'apptest.stderr.log'
Say "running the suite: $python $($argv -join ' ')"
$t0 = Get-Date
$p = Start-Process -FilePath $python -ArgumentList $argv -WorkingDirectory $suite -NoNewWindow -Wait -PassThru `
	-RedirectStandardOutput $log -RedirectStandardError $err
$rc = $p.ExitCode
Say ("the suite exited {0} after {1:N0} s" -f $rc, ((Get-Date) - $t0).TotalSeconds)
Get-Content -LiteralPath $log -Encoding UTF8
if ((Get-Item -LiteralPath $err).Length -gt 0) { Say 'stderr:'; Get-Content -LiteralPath $err -Encoding UTF8 | Select-Object -Last 60 }

# Nothing of the install may still be running once the suite has ended.
Start-Sleep -Seconds 2
$left = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($loc, [StringComparison]::OrdinalIgnoreCase) })
$left | ForEach-Object { "$($_.ProcessId) $($_.ExecutablePath) $($_.CommandLine)" } | Out-File -FilePath (Join-Path $results 'leftover.txt') -Encoding utf8
if ($left.Count -gt 0) { Say "LEFT RUNNING from the install: $($left.Count) process(es)"; if ($rc -eq 0) { $rc = 1 } }
if ($rc -ne 0 -and (Test-Path -LiteralPath $session)) {
	Copy-Item -LiteralPath $session -Destination (Join-Path $results 'session') -Recurse -Force -ErrorAction SilentlyContinue
} elseif (Test-Path -LiteralPath $session) {
	foreach ($n in 'guard.log', 'fftcalculator_config.json') {
		$f = Join-Path $session $n
		if (Test-Path -LiteralPath $f) { Copy-Item -LiteralPath $f -Destination $results }
	}
	Remove-Item -LiteralPath $session -Recurse -Force -ErrorAction SilentlyContinue
}
exit $rc
