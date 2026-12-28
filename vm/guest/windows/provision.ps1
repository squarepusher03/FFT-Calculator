# vmlab: makes a fresh Windows install into an FFTCalculator test machine. Written for PowerShell 2.0 (Windows 7) and up.
#
# Windows Setup runs provision.cmd from the seed CD at the first logon (autounattend.xml, FirstLogonCommands); it copies
# this script and vmlab-config.ps1 to C:\vmlab and starts phase 1. Every later step runs as SYSTEM from the startup
# task 'vmlab-provision', one step per boot, the step to do next kept in C:\vmlab\state.txt:
#   phase 1 (first logon) Windows 7 SHA-2 updates if any were given, register the startup task, reboot
#   main                  Guest Additions, DVD letters, extra disks, the test user, power and update policy, autologon
#   verify                wait for the test user's desktop, check every drive and the user, report, shut down
# Progress goes to C:\vmlab\provision.log and, line by line, to COM1, which the host writes to a file: vmlab reads
# 'VMLAB DONE ok' there and takes the VM's 'base' snapshot once the VM has shut down.
param([string]$Phase = 'task')

$ErrorActionPreference = 'Continue'
$Here = 'C:\vmlab'
. (Join-Path $Here 'vmlab-config.ps1')
$C = $VmlabConfig

function Say([string]$msg) {
	$line = 'VMLAB ' + (Get-Date -Format 'yyyy-MM-ddTHH:mm:ss') + ' ' + $msg
	Add-Content -Path (Join-Path $Here 'provision.log') -Value $line -Encoding UTF8
	try {
		$port = New-Object System.IO.Ports.SerialPort 'COM1', 115200, 'None', 8, 'One'
		$port.Encoding = [System.Text.Encoding]::UTF8
		$port.Open(); $port.Write($line + "`r`n"); $port.Close()
	} catch { }
}

function Set-State([string]$s) { Set-Content -Path (Join-Path $Here 'state.txt') -Value $s -Encoding ASCII }

function Get-State {
	$f = Join-Path $Here 'state.txt'
	if (Test-Path $f) { return (Get-Content $f | Select-Object -First 1).Trim() }
	return ''
}

function Reboot([string]$why) { Say "reboot: $why"; & shutdown.exe /r /t 5 /f | Out-Null; exit 0 }

function Run-Exe([string]$exe, [string[]]$arguments) {
	$p = Start-Process -FilePath $exe -ArgumentList $arguments -Wait -PassThru -WindowStyle Hidden
	return $p.ExitCode
}

function Group-Name([string]$sid) {
	$id = New-Object System.Security.Principal.SecurityIdentifier($sid)
	return $id.Translate([System.Security.Principal.NTAccount]).Value.Split('\')[1]
}

# ------------------------------------------------------------------------------------------------------------ phase 1

function Phase-One {
	Say ('phase 1 on ' + (Get-WmiObject Win32_OperatingSystem).Caption)
	& schtasks.exe /create /tn 'vmlab-provision' /ru SYSTEM /sc onstart /rl HIGHEST /f /tr `
		'powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\vmlab\provision.ps1' | Out-Null
	if ($LASTEXITCODE -ne 0) { & schtasks.exe /create /tn 'vmlab-provision' /ru SYSTEM /sc onstart /f /tr `
		'powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\vmlab\provision.ps1' | Out-Null }
	$msus = @(Get-ChildItem -Path $Here -Filter '*.msu' -ErrorAction SilentlyContinue | Sort-Object Name)
	foreach ($m in $msus) {
		Say "installing update $($m.Name)"
		$rc = Run-Exe 'wusa.exe' @("`"$($m.FullName)`"", '/quiet', '/norestart')
		if (@(0, 3010, 2359302) -contains $rc) { Say "update $($m.Name): installed (exit $rc)" }
		else { Say "FAIL update $($m.Name): wusa exit $rc (not applicable to this ISO?)" }
	}
	Set-State 'main'
	Reboot 'phase 1 done'
}

# --------------------------------------------------------------------------------------------------------------- main

function Find-GA {
	foreach ($d in [System.IO.DriveInfo]::GetDrives()) {
		if ($d.DriveType -eq 'CDRom' -and $d.IsReady -and (Test-Path (Join-Path $d.RootDirectory.FullName 'VBoxWindowsAdditions.exe'))) {
			return $d.RootDirectory.FullName
		}
	}
	return $null
}

function Install-GA {
	$ga = Find-GA
	if (-not $ga) { Say 'FAIL no Guest Additions CD found'; return }
	$cert = Join-Path $ga 'cert'
	$util = Join-Path $cert 'VBoxCertUtil.exe'
	if (Test-Path $util) {
		foreach ($cer in @(Get-ChildItem -Path $cert -Filter 'vbox*.cer')) {
			$rc = Run-Exe $util @('add-trusted-publisher', "`"$($cer.FullName)`"", '--root', "`"$($cer.FullName)`"")
			Say "trusted $($cer.Name): exit $rc"
		}
	}
	$rc = Run-Exe (Join-Path $ga 'VBoxWindowsAdditions.exe') @('/S')
	Say "Guest Additions installer exit $rc"
}

function Move-CdromLetters {
	$wanted = @($C.CdromLetters)
	$cds = @(Get-WmiObject Win32_Volume -Filter 'DriveType=5' | Where-Object { $_.DriveLetter } | Sort-Object DriveLetter)
	for ($i = 0; $i -lt $cds.Count -and $i -lt $wanted.Count; $i++) {
		$old = $cds[$i].DriveLetter
		$new = $wanted[$i] + ':'
		if ($old -ne $new) {
			$cds[$i].DriveLetter = $new
			try { $cds[$i].Put() | Out-Null; Say "DVD drive $old is now $new" } catch { Say "FAIL moving DVD drive $old to ${new}: $_" }
		}
	}
}

function Prepare-Disks {
	$disks = @(Get-WmiObject Win32_DiskDrive | Where-Object { $_.Index -ne 0 -and $_.Partitions -eq 0 })
	$taken = @{}
	foreach ($want in @($C.Disks)) {
		$bytes = [double]$want.SizeGB * 1GB
		$best = $null; $bestDiff = [double]::MaxValue
		foreach ($d in $disks) {
			if ($taken.ContainsKey([string]$d.Index)) { continue }
			$diff = [math]::Abs([double]$d.Size - $bytes)
			if ($diff -lt $bestDiff) { $best = $d; $bestDiff = $diff }
		}
		if (-not $best -or $bestDiff -gt 0.5GB) { Say "FAIL no blank $($want.SizeGB) GB disk for $($want.Letter):"; continue }
		$taken[[string]$best.Index] = $true
		$asciiLabel = ($want.Label -replace '[^A-Za-z0-9 _-]', '').Trim()
		if (-not $asciiLabel) { $asciiLabel = 'DATA' }
		if ($want.Fs -eq 'FAT32' -and $asciiLabel.Length -gt 11) { $asciiLabel = $asciiLabel.Substring(0, 11) }
		$script = @(
			"select disk $($best.Index)",
			'attributes disk clear readonly noerr',
			'online disk noerr',
			'clean',
			'convert mbr noerr',
			'create partition primary',
			"format fs=$($want.Fs.ToLower()) label=`"$asciiLabel`" quick",
			"assign letter=$($want.Letter)"
		)
		$file = Join-Path $Here ("diskpart-" + $want.Letter + '.txt')
		Set-Content -Path $file -Value $script -Encoding ASCII
		$out = & diskpart.exe /s $file 2>&1
		Add-Content -Path (Join-Path $Here 'provision.log') -Value $out -Encoding UTF8
		Say "disk $($best.Index) ($([math]::Round($best.Size / 1GB, 1)) GB) -> $($want.Letter): $($want.Fs), diskpart exit $LASTEXITCODE"
		if ($want.Label -ne $asciiLabel) {
			$v = Get-WmiObject Win32_Volume -Filter ("DriveLetter='" + $want.Letter + ":'")
			if ($v) {
				$v.Label = $want.Label
				try { $v.Put() | Out-Null; Say "label of $($want.Letter): set" } catch { Say "label of $($want.Letter): kept '$asciiLabel' ($_)" }
			}
		}
	}
}

function Add-TestUser {
	$computer = [ADSI]("WinNT://" + $env:COMPUTERNAME + ",computer")
	$name = $C.TestUser
	$exists = $false
	try { $exists = [ADSI]::Exists("WinNT://$env:COMPUTERNAME/$name,user") } catch { }
	if (-not $exists) {
		$u = $computer.Create('User', $name)
		$u.SetPassword($C.Password)
		$u.SetInfo()
		$u.Put('FullName', $C.TestFullName)
		$u.SetInfo()
		$u.Put('UserFlags', ([int]$u.Get('UserFlags')) -bor 0x10000)   # keep the account's flags; password never expires
		$u.SetInfo()
	}
	$groups = @('S-1-5-32-545')                          # Users
	if ($C.TestUserAdmin) { $groups += 'S-1-5-32-544' }  # Administrators
	foreach ($sid in $groups) {
		$g = [ADSI]("WinNT://$env:COMPUTERNAME/" + (Group-Name $sid) + ",group")
		try { $g.Add("WinNT://$env:COMPUTERNAME/$name,user") } catch { }
	}
	& net.exe accounts /maxpwage:unlimited | Out-Null
	Say ("test user created" + $(if ($C.TestUserAdmin) { ' (administrator)' } else { ' (standard user)' }))
}

function Set-Machine {
	foreach ($a in @('monitor-timeout-ac', 'standby-timeout-ac', 'hibernate-timeout-ac', 'disk-timeout-ac')) {
		& powercfg.exe -change -$a 0 | Out-Null
	}
	& powercfg.exe -h off | Out-Null
	$au = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
	New-Item -Path $au -Force | Out-Null
	Set-ItemProperty -Path $au -Name 'NoAutoUpdate' -Value 1 -Type DWord
	Set-ItemProperty -Path $au -Name 'NoAutoRebootWithLoggedOnUsers' -Value 1 -Type DWord
	$pers = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\Personalization'
	New-Item -Path $pers -Force | Out-Null
	Set-ItemProperty -Path $pers -Name 'NoLockScreen' -Value 1 -Type DWord
	# A new user's first sign-in on Windows 10 1809+ and 11 opens a full-screen "Choose privacy settings" page, and the
	# snapshot would keep it there for every test; the first-logon animation only costs time.
	$oobe = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\OOBE'
	New-Item -Path $oobe -Force | Out-Null
	Set-ItemProperty -Path $oobe -Name 'DisablePrivacyExperience' -Value 1 -Type DWord
	$sys = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
	New-Item -Path $sys -Force | Out-Null
	Set-ItemProperty -Path $sys -Name 'EnableFirstLogonAnimation' -Value 0 -Type DWord
	# Where vmlab puts the checks' Python: writable by the test user (a Guest Additions logon is never elevated).
	New-Item -ItemType Directory -Force -Path 'C:\vmlab-harness' | Out-Null
	& icacls.exe 'C:\vmlab-harness' /grant '*S-1-5-32-545:(OI)(CI)M' | Out-Null
	# vmlab's own folder in the VM (vmlab.GUEST_IO): its scripts and file transfers arrive here by guest control, since
	# nothing on the host is shared with the VM. Writable by the test user and the (unelevated) administrator alike.
	New-Item -ItemType Directory -Force -Path 'C:\vmlab-io' | Out-Null
	& icacls.exe 'C:\vmlab-io' /grant '*S-1-5-32-545:(OI)(CI)M' | Out-Null
	$wl = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
	Set-ItemProperty -Path $wl -Name 'AutoAdminLogon' -Value '1'
	Set-ItemProperty -Path $wl -Name 'DefaultUserName' -Value $C.TestUser
	Set-ItemProperty -Path $wl -Name 'DefaultPassword' -Value $C.Password
	Set-ItemProperty -Path $wl -Name 'DefaultDomainName' -Value $env:COMPUTERNAME
	Remove-ItemProperty -Path $wl -Name 'AutoLogonCount' -ErrorAction SilentlyContinue
	Say 'power: never sleep; Windows Update: no automatic updates; autologon: the test user'
}

function Phase-Main {
	Say 'main step'
	Install-GA
	Move-CdromLetters
	Prepare-Disks
	Add-TestUser
	Set-Machine
	Set-State 'verify'
	Reboot 'main step done'
}

# ------------------------------------------------------------------------------------------------------------- verify

function Phase-Verify {
	Say 'verify step'
	$fail = @()
	# The Guest Additions service carries run, push and pull (guest control); nothing of the host is shared with the VM.
	$deadline = (Get-Date).AddMinutes(5)
	while ((Get-Date) -lt $deadline -and -not (Get-Service -Name 'VBoxService' -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq 'Running' })) { Start-Sleep 5 }
	$gaKey = Get-ItemProperty 'HKLM:\SOFTWARE\Oracle\VirtualBox Guest Additions' -ErrorAction SilentlyContinue
	if ($gaKey) { Say "REPORT guest_additions=$($gaKey.Version)" } else { $fail += 'no Guest Additions' }
	if (Test-Path 'C:\vmlab-io') { Say 'REPORT vmlab_io=C:\vmlab-io' } else { $fail += 'no C:\vmlab-io' }
	# Isolation (Graham, 2026-12-14: the VM is a fresh machine, linked to nothing of the host): no shared folder and
	# no network drive.
	# Guest Additions 7.2 put VBoxControl.exe in System32 (2026-12-14), older ones in their own folder.
	$vbc = @("$env:SystemRoot\System32\VBoxControl.exe", (Join-Path $env:ProgramFiles 'Oracle\VirtualBox Guest Additions\VBoxControl.exe')) |
		Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
	$sf = if ($vbc) { (& $vbc -nologo sharedfolder list 2>&1 | Out-String) } else { 'no VBoxControl.exe' }
	$m = [regex]::Match($sf, 'mappings \((\d+)\)')
	if ($m.Success -and [int]$m.Groups[1].Value -eq 0) { Say 'REPORT host_shared_folders=0' }
	elseif ($m.Success) { $fail += "host shared folders visible: $($m.Groups[1].Value)" }
	else { $fail += "host shared folders unknown: $($sf.Trim())" }   # not knowing is not a pass
	$net = @(Get-WmiObject Win32_LogicalDisk -Filter 'DriveType=4')
	if ($net.Count -eq 0) { Say 'REPORT network_drives=0' } else { $fail += ('network drives: ' + (($net | ForEach-Object { $_.DeviceID }) -join ' ')) }

	# The test user's desktop: autologon must bring explorer.exe up under that user.
	$deadline = (Get-Date).AddMinutes(10)
	$onDesktop = $false
	while ((Get-Date) -lt $deadline -and -not $onDesktop) {
		foreach ($p in @(Get-WmiObject Win32_Process -Filter "Name='explorer.exe'")) {
			$o = $p.GetOwner()
			if ($o.User -eq $C.TestUser) { $onDesktop = $true }
		}
		if (-not $onDesktop) { Start-Sleep 5 }
	}
	if ($onDesktop) { Say 'REPORT desktop_user=logged on' } else { $fail += 'test user not logged on' }
	$sid = (New-Object System.Security.Principal.NTAccount($C.TestUser)).Translate([System.Security.Principal.SecurityIdentifier]).Value
	$prof = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$sid" -ErrorAction SilentlyContinue).ProfileImagePath
	if ($prof) { Say "REPORT profile=$prof" } else { $fail += 'no profile folder for the test user' }

	$os = Get-WmiObject Win32_OperatingSystem
	Say "REPORT os=$($os.Caption) $($os.Version) build $($os.BuildNumber)"
	Say "REPORT locale=$((Get-WmiObject Win32_OperatingSystem).Locale) codepage=$([System.Text.Encoding]::Default.CodePage)"
	foreach ($ld in @(Get-WmiObject Win32_LogicalDisk | Sort-Object DeviceID)) {
		$size = if ($ld.Size) { [math]::Round($ld.Size / 1GB, 1) } else { 0 }
		Say "REPORT drive $($ld.DeviceID) type=$($ld.DriveType) fs=$($ld.FileSystem) label=$($ld.VolumeName) size_gb=$size"
	}
	foreach ($want in @($C.Disks)) {
		$ld = Get-WmiObject Win32_LogicalDisk -Filter ("DeviceID='" + $want.Letter + ":'")
		if (-not $ld -or $ld.FileSystem -ne $want.Fs) { $fail += "disk $($want.Letter): missing or not $($want.Fs)" }
	}
	foreach ($l in @($C.CdromLetters)) {
		$ld = Get-WmiObject Win32_LogicalDisk -Filter ("DeviceID='" + $l + ":'")
		if (-not $ld -or $ld.DriveType -ne 5) { $fail += "DVD drive $($l): missing" }
	}

	& schtasks.exe /delete /tn 'vmlab-provision' /f | Out-Null
	if ($fail.Count -eq 0) { Set-State 'done'; Say 'DONE ok' } else { Set-State 'failed'; Say ('DONE fail: ' + ($fail -join '; ')) }
	& shutdown.exe /s /t 10 /f | Out-Null
}

# --------------------------------------------------------------------------------------------------------------- main

try {
	if ($Phase -eq '1') { Phase-One; exit 0 }
	switch (Get-State) {
		'main' { Phase-Main }
		'verify' { Phase-Verify }
		default { }
	}
} catch {
	Say ("FAIL unexpected error: " + $_ + ' at ' + $_.InvocationInfo.PositionMessage)
	# Stop here for good: a boot to inspect the VM must not run the step again.
	& schtasks.exe /delete /tn 'vmlab-provision' /f 2>&1 | Out-Null
	Set-State 'failed'
	Say 'DONE fail: provisioning script error'
	& shutdown.exe /s /t 30 /f | Out-Null
}
