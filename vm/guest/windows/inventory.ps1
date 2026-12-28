# Everything of FFTCalculator's (and of the vmlab tests') a Windows VM holds, as one JSON object on stdout, prefixed
# "B64:" (base64 of UTF-8, so CJK names survive the console). Run as the test user: HKCU and the profile are theirs.
# Used by vm/installer_test.py to prove a VM clean ("nothing installed, no test left") and to audit a scenario's end.
$ErrorActionPreference = 'SilentlyContinue'
$r = [ordered]@{}
$r.user = [Environment]::UserName
$r.profile = $env:USERPROFILE

# Uninstall entries naming FFTCalculator or THEMIS, per user and machine-wide (both views)
$keys = @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
          'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
          'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*')
$r.uninstall_entries = @(foreach ($k in $keys) { Get-ItemProperty -Path $k | Where-Object {
    "$($_.DisplayName) $($_.Publisher) $($_.InstallLocation)" -match 'FFTCalculator|THEMIS' } | ForEach-Object {
    "$($_.PSPath -replace '^.*::','') | $($_.DisplayName) | $($_.DisplayVersion) | $($_.InstallLocation)" } })
$r.hkcu_fftcalculator = Test-Path 'HKCU:\Software\FFTCalculator'
$r.hklm_fftcalculator = Test-Path 'HKLM:\Software\FFTCalculator'

# Folders named THEMIS-FFT-CALCULATOR, and anything named FFTCalculator*, on every fixed drive and in the profile
$roots = @(Get-WmiObject Win32_LogicalDisk -Filter 'DriveType=3' | ForEach-Object { $_.DeviceID + '\' })
$r.drives = $roots
$hits = New-Object System.Collections.ArrayList
foreach ($root in $roots) {
    $base = if ($root -eq ($env:SystemDrive + '\')) { @($env:USERPROFILE, 'C:\vmlab-io', 'C:\vmlab-harness', 'C:\Users\Public', 'C:\ProgramData') } else { @($root) }
    foreach ($b in $base) {
        if (-not (Test-Path -LiteralPath $b)) { continue }
        Get-ChildItem -LiteralPath $b -Recurse -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^THEMIS-FFT-CALCULATOR$|^FFTCalculator|fftcalculator_config|mms_preprocessed|\.fftcalculator_install_id' } |
            ForEach-Object { [void]$hits.Add($_.FullName) }
    }
}
$r.named_hits = @($hits | Sort-Object -Unique)

# Shortcuts
$lnk = @((Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'),
         (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs'),
         [Environment]::GetFolderPath('Desktop'), 'C:\Users\Public\Desktop')
$r.shortcuts = @(foreach ($d in $lnk) { Get-ChildItem -LiteralPath $d -Recurse -Force -Filter '*.lnk' |
    Where-Object { $_.Name -match 'FFTCalculator|THEMIS|FFT' } | ForEach-Object { $_.FullName } })

# Processes that belong to an install, Setup, the uninstaller or a Python
$r.processes = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|pythonw|unins\d+|_unins|_iu|FFTCalculator-Setup)' -or
    ($_.ExecutablePath -and $_.ExecutablePath -match 'THEMIS-FFT-CALCULATOR|is-.*\.tmp') } |
    ForEach-Object { "$($_.ProcessId) $($_.Name) $($_.ExecutablePath)" })

# The tests' own traces
$r.vmlab_io = @(Get-ChildItem -LiteralPath 'C:\vmlab-io' -Force | ForEach-Object { $_.Name })
$r.vmlab_harness = @(if (Test-Path -LiteralPath 'C:\vmlab-harness') { Get-ChildItem -LiteralPath 'C:\vmlab-harness' -Force | ForEach-Object { $_.Name } })
$r.vmlab_tasks = @(schtasks.exe /query /fo csv 2>$null | ConvertFrom-Csv | Where-Object { $_.TaskName -match 'vmlab' } | ForEach-Object { $_.TaskName })
$r.downloads = @(Get-ChildItem -LiteralPath (Join-Path $env:USERPROFILE 'Downloads') -Force | ForEach-Object { $_.Name })
$r.documents = @(Get-ChildItem -LiteralPath ([Environment]::GetFolderPath('MyDocuments')) -Force | Where-Object { $_.Name -notmatch '^(My |desktop\.ini)' } | ForEach-Object { $_.Name })
$r.temp_inno = @(Get-ChildItem -LiteralPath $env:TEMP -Force | Where-Object { $_.Name -match '^is-|^_iu|_unins' } | ForEach-Object { $_.Name })
$r.q_root = @(if (Test-Path 'Q:\') { Get-ChildItem -LiteralPath 'Q:\' -Force | Where-Object { $_.Name -notmatch '^(System Volume Information|\$RECYCLE\.BIN)$' } | ForEach-Object { $_.Name } })
$r.r_root = @(if (Test-Path 'R:\') { Get-ChildItem -LiteralPath 'R:\' -Force | Where-Object { $_.Name -notmatch '^(System Volume Information|\$RECYCLE\.BIN)$' } | ForEach-Object { $_.Name } })

# A Python the PC itself offers (a fresh PC has none: only the Store alias, if that)
# Windows 11's App Execution Aliases (0-byte reparse points under WindowsApps that open the Store) are on every fresh PC
$all = @(Get-Command python, python3, py -All -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
$r.python_store_aliases = @($all | Where-Object { $_ -match '\\Microsoft\\WindowsApps\\' -and (Get-Item -LiteralPath $_ -Force).Length -eq 0 })
$r.python_on_path = @($all | Where-Object { $r.python_store_aliases -notcontains $_ })
$r.user_site = Test-Path -LiteralPath (Join-Path $env:APPDATA 'Python')

# The global environment every newly started program gets, each value as stored (unexpanded): the machine's and the
# user's (a new program's PATH is the machine's Path, then the user's). $null when the key could not be read.
function EnvOf($path) {
    $k = Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
    if (-not $k) { return $null }
    $o = [ordered]@{}
    foreach ($n in $k.GetValueNames()) { $o[$n] = [string]$k.GetValue($n, $null, 'DoNotExpandEnvironmentNames') }
    $o
}
$r.env_machine = EnvOf 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
$r.env_user = EnvOf 'HKCU:\Environment'

$j = $r | ConvertTo-Json -Depth 5 -Compress
Write-Output ('B64:' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($j)))
Write-Output 'VMLAB-EXIT 0'
