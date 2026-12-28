# Install FFTCalculator from a Setup in the VM, silently, with Setup's own defaults: the user's own install folder and
# a desktop shortcut (vm/manual.py prepare). Run on the test user's desktop, as the installer suites run Setup.
#   powershell -NoProfile -ExecutionPolicy Bypass -File manual_install.ps1 -Setup <setup.exe> -Log <setup.log>
# Exit 0 when the install is registered, has its Python and put its shortcut on the desktop.
param([Parameter(Mandatory = $true)][string]$Setup, [Parameter(Mandatory = $true)][string]$Log)
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{22763021-5EF8-4BED-B50A-31408F38F271}_is1'
$p = Start-Process -FilePath $Setup -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', ('/LOG="{0}"' -f $Log)) -Wait -PassThru
if ($p.ExitCode -ne 0) { Write-Output "Setup exited $($p.ExitCode)"; exit 11 }
if (-not (Test-Path $uninstallKey)) { Write-Output 'no FFTCalculator install registered after Setup'; exit 12 }
$loc = (Get-ItemProperty $uninstallKey).InstallLocation.TrimEnd('\')
if (-not (Test-Path -LiteralPath (Join-Path $loc 'program\python\python.exe'))) { Write-Output "no Python in $loc"; exit 13 }
$link = Join-Path ([Environment]::GetFolderPath('Desktop')) 'FFTCalculator.lnk'
if (-not (Test-Path -LiteralPath $link)) { Write-Output "no shortcut at $link"; exit 14 }
Write-Output "installed in $loc"
exit 0
