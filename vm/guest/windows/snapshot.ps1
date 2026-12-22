<#
A snapshot of what a program can leave behind for this user, for vm/uninstall_test.py's before/after audit. Run on
the test user's desktop (the same logon, so the same HKCU hive the uninstaller saw).

  powershell -File snapshot.ps1 -Out <folder> [-Roots '<path>|<path>...']

Writes, UTF-8 (CJK names intact):
  files.tsv    every file and folder under the profile and each root: kind, path, size, attributes, last write (UTC
               ticks); read through \\?\ so paths past 260 characters are seen; links are listed and not followed
  errors.tsv   every folder that could not be read (the audit fails on any under the profile or the roots)
  hkcu.reg     reg export HKCU (UTF-16, as reg writes it)
  hklm.reg     reg export of HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall
  pending.txt  HKLM\...\Session Manager\PendingFileRenameOperations (delete-on-reboot), one per line
  tasks.txt    the scheduled tasks visible to this user
#>
param([Parameter(Mandatory)][string]$Out, [string]$Roots = '')
$ErrorActionPreference = 'Stop'
[IO.Directory]::CreateDirectory($Out) | Out-Null
$files = New-Object System.Collections.Generic.List[string]
$errs = New-Object System.Collections.Generic.List[string]
$REPARSE = [IO.FileAttributes]::ReparsePoint

function Long([string]$p) { if ($p.StartsWith('\\?\')) { $p } else { '\\?\' + $p } }
function Walk([string]$dir) {
    $stack = New-Object System.Collections.Generic.Stack[string]
    $stack.Push($dir)
    while ($stack.Count) {
        $d = $stack.Pop()
        try { $entries = [IO.Directory]::GetFileSystemEntries((Long $d)) }
        catch { $errs.Add("$d`t$($_.Exception.Message)"); continue }
        foreach ($e in $entries) {
            $p = $e.Substring(4)
            try {
                $attr = [IO.File]::GetAttributes($e)
                $isDir = ($attr -band [IO.FileAttributes]::Directory) -ne 0
                $isLink = ($attr -band $REPARSE) -ne 0
                if ($isDir) {
                    $files.Add("$(if ($isLink) { 'L' } else { 'D' })`t$p`t0`t$([int]$attr)`t$([IO.Directory]::GetLastWriteTimeUtc($e).Ticks)")
                    if (-not $isLink) { $stack.Push($p) }
                } else {
                    $fi = New-Object IO.FileInfo $e
                    $files.Add("$(if ($isLink) { 'l' } else { 'F' })`t$p`t$($fi.Length)`t$([int]$attr)`t$($fi.LastWriteTimeUtc.Ticks)")
                }
            } catch { $errs.Add("$p`t$($_.Exception.Message)") }
        }
    }
}

Walk $env:USERPROFILE
foreach ($r in ($Roots -split '\|' | Where-Object { $_ })) { if (Test-Path -LiteralPath $r) { Walk $r } }
[IO.File]::WriteAllLines((Join-Path $Out 'files.tsv'), $files, (New-Object Text.UTF8Encoding $false))
[IO.File]::WriteAllLines((Join-Path $Out 'errors.tsv'), $errs, (New-Object Text.UTF8Encoding $false))
& reg.exe export HKCU (Join-Path $Out 'hkcu.reg') /y | Out-Null
& reg.exe export 'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall' (Join-Path $Out 'hklm.reg') /y | Out-Null
$pend = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager' -Name PendingFileRenameOperations -ErrorAction SilentlyContinue).PendingFileRenameOperations
[IO.File]::WriteAllLines((Join-Path $Out 'pending.txt'), [string[]]@($pend | Where-Object { $_ }), (New-Object Text.UTF8Encoding $false))
$tasks = @(& schtasks.exe /query /fo csv /nh 2>$null | ForEach-Object { ($_ -split '","')[0].Trim('"') } | Where-Object { $_ -notlike '\vmlab-*' })
[IO.File]::WriteAllLines((Join-Path $Out 'tasks.txt'), [string[]]$tasks, (New-Object Text.UTF8Encoding $false))
Write-Output "files $($files.Count) errors $($errs.Count)"
