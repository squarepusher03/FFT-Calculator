"""The answers a new VM installs itself from, on a small CD (isofs): one function per guest family.

Windows: autounattend.xml (Windows Setup reads it from the root of any drive) plus provision.cmd, provision.ps1 and
vmlab-config.ps1, which turn the fresh install into the profile's machine (guest/windows/provision.ps1 says how).
Ubuntu: cloud-init's NoCloud seed, user-data and meta-data, on a CD labelled cidata; user-data carries
guest/linux/provision.sh and its settings.

The same answer files work for Windows 7, 10 and 11; where the three differ (the OOBE settings, the hardware checks
Windows 11 makes) the profile's vbox_ostype decides.
"""
import base64
import json
import os
from xml.sax.saxutils import escape

import isofs

HERE = os.path.dirname(os.path.abspath(__file__))
ADMIN = 'vmlab'                                    # the administrator account every VM gets


def _crlf(text):
	return text.replace('\r\n', '\n').replace('\n', '\r\n')


def _read(*parts):
	with open(os.path.join(HERE, 'guest', *parts), encoding='utf-8') as fh:
		return fh.read()


def is_win7(p):
	return p['vbox_ostype'].startswith('Windows7')


# ------------------------------------------------------------------------------------------------------------ Windows

def _comp(name, body):
	return (f'<component name="{name}" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" '
	        f'language="neutral" versionScope="nonSxS" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" '
	        f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">{body}</component>')


def _password(pw):
	return f'<Password><Value>{escape(pw)}</Value><PlainText>true</PlainText></Password>'


def _intl(p, winpe):
	body = (f'<InputLocale>{escape(p["input_locale"])}</InputLocale><SystemLocale>{escape(p["system_locale"])}</SystemLocale>'
	        f'<UILanguage>{escape(p["ui_language"])}</UILanguage><UserLocale>{escape(p["user_locale"])}</UserLocale>')
	if winpe:
		body = f'<SetupUILanguage><UILanguage>{escape(p["ui_language"])}</UILanguage></SetupUILanguage>' + body
	return body


def _disk_configuration(p):
	"""Disk 0 only (the OS disk); provisioning prepares the others. GPT for UEFI, MBR for BIOS."""
	if p['firmware'] == 'efi':
		parts = [('EFI', '<Size>260</Size>'), ('MSR', '<Size>16</Size>'), ('Primary', '<Extend>true</Extend>')]
		mods = ['<Format>FAT32</Format><Label>System</Label>', '', '<Format>NTFS</Format><Label>Windows</Label><Letter>C</Letter>']
	else:
		parts = [('Primary', '<Size>500</Size>'), ('Primary', '<Extend>true</Extend>')]
		mods = ['<Format>NTFS</Format><Label>System Reserved</Label><Active>true</Active>',
		        '<Format>NTFS</Format><Label>Windows</Label><Letter>C</Letter>']
	create = ''.join(f'<CreatePartition wcm:action="add"><Order>{i}</Order><Type>{t}</Type>{extra}</CreatePartition>'
	                 for i, (t, extra) in enumerate(parts, 1))
	modify = ''.join(f'<ModifyPartition wcm:action="add"><Order>{i}</Order><PartitionID>{i}</PartitionID>{m}</ModifyPartition>'
	                 for i, m in enumerate(mods, 1))
	disk = (f'<DiskConfiguration><Disk wcm:action="add"><DiskID>0</DiskID><WillWipeDisk>true</WillWipeDisk>'
	        f'<CreatePartitions>{create}</CreatePartitions><ModifyPartitions>{modify}</ModifyPartitions></Disk>'
	        f'<WillShowUI>OnError</WillShowUI></DiskConfiguration>')
	return disk, len(parts)


def autounattend(p, password):
	disk, os_partition = _disk_configuration(p)
	if p.get('image_name'):
		meta = f'<Key>/IMAGE/NAME</Key><Value>{escape(p["image_name"])}</Value>'
	else:
		meta = f'<Key>/IMAGE/INDEX</Key><Value>{int(p.get("image_index", 1))}</Value>'
	image = (f'<ImageInstall><OSImage><InstallFrom><MetaData wcm:action="add">{meta}</MetaData></InstallFrom>'
	         f'<InstallTo><DiskID>0</DiskID><PartitionID>{os_partition}</PartitionID></InstallTo>'
	         f'<WillShowUI>OnError</WillShowUI></OSImage></ImageInstall>')
	key = (f'<ProductKey><Key>{escape(p["product_key"])}</Key><WillShowUI>Never</WillShowUI></ProductKey>'
	       if p.get('product_key') else '')
	user_data = f'<UserData><AcceptEula>true</AcceptEula><FullName>{ADMIN}</FullName><Organization>{ADMIN}</Organization>{key}</UserData>'
	# Windows 11's hardware checks: the VM has a TPM 2.0 when the profile asks for one, but not Secure Boot.
	labconfig = [f'reg add HKLM\\SYSTEM\\Setup\\LabConfig /v {v} /t REG_DWORD /d 1 /f'
	             for v in ('BypassTPMCheck', 'BypassSecureBootCheck', 'BypassRAMCheck', 'BypassCPUCheck', 'BypassStorageCheck')]
	run = ''.join(f'<RunSynchronousCommand wcm:action="add"><Order>{i}</Order><Path>{escape(c)}</Path></RunSynchronousCommand>'
	              for i, c in enumerate(labconfig, 1))
	windows_pe = (_comp('Microsoft-Windows-International-Core-WinPE', _intl(p, True))
	              + _comp('Microsoft-Windows-Setup', disk + image + user_data + f'<RunSynchronous>{run}</RunSynchronous>'))

	specialize = _comp('Microsoft-Windows-Shell-Setup',
	                   f'<ComputerName>{escape(p["computer_name"])}</ComputerName><TimeZone>{escape(p["time_zone"])}</TimeZone>'
	                   f'<RegisteredOwner>{ADMIN}</RegisteredOwner>')
	if not is_win7(p):                              # Windows 11: no network account demanded in OOBE
		specialize += _comp('Microsoft-Windows-Deployment',
		                    '<RunSynchronous><RunSynchronousCommand wcm:action="add"><Order>1</Order>'
		                    '<Path>reg add HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\OOBE /v BypassNRO /t REG_DWORD /d 1 /f</Path>'
		                    '</RunSynchronousCommand></RunSynchronous>')

	if is_win7(p):
		oobe = ('<OOBE><HideEULAPage>true</HideEULAPage><NetworkLocation>Work</NetworkLocation><ProtectYourPC>3</ProtectYourPC>'
		        '<SkipMachineOOBE>true</SkipMachineOOBE><SkipUserOOBE>true</SkipUserOOBE></OOBE>')
	else:
		oobe = ('<OOBE><HideEULAPage>true</HideEULAPage><HideLocalAccountScreen>true</HideLocalAccountScreen>'
		        '<HideOEMRegistrationScreen>true</HideOEMRegistrationScreen><HideOnlineAccountScreens>true</HideOnlineAccountScreens>'
		        '<HideWirelessSetupInOOBE>true</HideWirelessSetupInOOBE><ProtectYourPC>3</ProtectYourPC></OOBE>')
	# The seed CD's letter is not known in advance: the first logon finds it by its marker file.
	first = ('cmd.exe /c for %d in (D E F G H I J K L M N O P Q R S T U V W X Y Z) do '
	         '@if exist %d:\\vmlab-seed.txt call %d:\\provision.cmd')
	shell = (f'<AutoLogon>{_password(password)}<Enabled>true</Enabled><LogonCount>5</LogonCount><Username>{ADMIN}</Username></AutoLogon>'
	         f'<FirstLogonCommands><SynchronousCommand wcm:action="add"><Order>1</Order><CommandLine>{escape(first)}</CommandLine>'
	         f'<Description>vmlab provisioning</Description><RequiresUserInput>false</RequiresUserInput></SynchronousCommand></FirstLogonCommands>'
	         f'{oobe}'
	         f'<UserAccounts><LocalAccounts><LocalAccount wcm:action="add">{_password(password)}<Description>vmlab administrator</Description>'
	         f'<DisplayName>{ADMIN}</DisplayName><Group>Administrators</Group><Name>{ADMIN}</Name></LocalAccount></LocalAccounts></UserAccounts>')
	oobe_system = _comp('Microsoft-Windows-International-Core', _intl(p, False)) + _comp('Microsoft-Windows-Shell-Setup', shell)

	return ('<?xml version="1.0" encoding="utf-8"?>\r\n<unattend xmlns="urn:schemas-microsoft-com:unattend">'
	        f'<settings pass="windowsPE">{windows_pe}</settings>'
	        f'<settings pass="specialize">{specialize}</settings>'
	        f'<settings pass="oobeSystem">{oobe_system}</settings></unattend>\r\n')


def _ps(value):
	"""A PowerShell literal."""
	if isinstance(value, bool):
		return '$true' if value else '$false'
	if isinstance(value, (int, float)):
		return str(value)
	if isinstance(value, dict):
		return '@{ ' + '; '.join(f'{k} = {_ps(v)}' for k, v in value.items()) + ' }'
	if isinstance(value, (list, tuple)):
		return '@(' + ', '.join(_ps(v) for v in value) + ')'
	return "'" + str(value).replace("'", "''") + "'"


def windows_config(p, password):
	user = p['user']
	cfg = {
		'Profile': p['name'], 'Password': password, 'TestUser': user['name'], 'TestFullName': user.get('full_name', user['name']),
		'TestUserAdmin': bool(user.get('admin', False)), 'CdromLetters': list(p['cdrom_letters']),
		'NetworkDrive': p.get('network_drive', ''),
		'Disks': [{'Letter': d['letter'], 'SizeGB': d['size_gb'], 'Fs': d['fs'], 'Label': d.get('label', 'DATA')}
		          for d in p.get('disks', [])],
	}
	return '# Written by vmlab for this VM; provision.ps1 dot-sources it.\r\n$VmlabConfig = ' + _ps(cfg) + '\r\n'


def windows_seed(p, password, out_path, updates=()):
	"""Write the Windows seed CD; `updates` are (name on the CD, .msu file) pairs, installed first and in name order
	(Windows 7's SHA-2 support). The Update Catalog's own names are too long for a CD (Joliet keeps 64 characters)."""
	bom = b'\xef\xbb\xbf'
	files = {
		'autounattend.xml': autounattend(p, password).encode('utf-8'),
		'provision.cmd': _crlf(_read('windows', 'provision.cmd')).encode('ascii'),
		'provision.ps1': bom + _crlf(_read('windows', 'provision.ps1')).encode('utf-8'),
		'vmlab-config.ps1': bom + windows_config(p, password).encode('utf-8'),
		'vmlab-seed.txt': f'vmlab seed for {p["name"]}\r\n'.encode('ascii'),
	}
	for seed_name, path in updates:
		files[seed_name] = path
	return isofs.write_iso(out_path, files, 'VMLAB')


# -------------------------------------------------------------------------------------------------------------- Linux

def _sh(value):
	return "'" + str(value).replace("'", "'\\''") + "'"


def linux_config(p):
	disks = p.get('disks', [])
	arr = lambda key: '(' + ' '.join(_sh(d.get(key, '')) for d in disks) + ')'
	return '\n'.join([
		'# Written by vmlab for this VM; provision.sh sources it.',
		f'TEST_USER={_sh(p["user"]["name"])}',
		f'DESKTOP={1 if p.get("desktop") else 0}',
		f'DISK_SIZES={arr("size_gb")}',
		f'DISK_MOUNTS={arr("mount")}',
		f'DISK_FS={arr("fs")}',
		f'DISK_LABELS={arr("label")}',
		''])


def user_data(p, password, public_key):
	user = p['user']
	b64 = lambda text: base64.b64encode(text.encode('utf-8')).decode('ascii')
	packages = list(p.get('packages', []))
	if p.get('desktop'):
		packages.append('ubuntu-desktop-minimal')
	cfg = {
		'hostname': p['hostname'],
		'locale': p.get('locale', 'en_US.UTF-8'),
		'timezone': p.get('time_zone', 'UTC'),
		'users': [
			{'name': ADMIN, 'gecos': 'vmlab administrator', 'groups': ['sudo'], 'sudo': 'ALL=(ALL) NOPASSWD:ALL',
			 'shell': '/bin/bash', 'lock_passwd': False, 'plain_text_passwd': password, 'ssh_authorized_keys': [public_key]},
			{'name': user['name'], 'gecos': user.get('full_name', user['name']), 'homedir': user.get('home', f'/home/{user["name"]}'),
			 'shell': '/bin/bash', 'lock_passwd': False, 'plain_text_passwd': password, 'ssh_authorized_keys': [public_key]},
		],
		'ssh_pwauth': False,
		'package_update': True,
		'package_upgrade': False,
		'packages': packages,
		'write_files': [
			{'path': '/opt/vmlab/provision.sh', 'permissions': '0755', 'encoding': 'b64', 'content': b64(_read('linux', 'provision.sh'))},
			{'path': '/opt/vmlab/config.sh', 'permissions': '0644', 'encoding': 'b64', 'content': b64(linux_config(p))},
		],
		'runcmd': [['bash', '/opt/vmlab/provision.sh']],
		'power_state': {'mode': 'poweroff', 'message': 'vmlab: provisioning finished', 'timeout': 120, 'condition': True},
	}
	return '#cloud-config\n' + json.dumps(cfg, indent=1) + '\n'      # JSON is YAML


def linux_seed(p, password, public_key, out_path, instance_id):
	files = {
		'user-data': user_data(p, password, public_key).encode('utf-8'),
		'meta-data': f'instance-id: {instance_id}\nlocal-hostname: {p["hostname"]}\n'.encode('utf-8'),
	}
	return isofs.write_iso(out_path, files, 'cidata')
