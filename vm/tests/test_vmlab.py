"""Offline tests for vmlab: the seed CD writer, the answer files it carries, and the profiles.
No VirtualBox, no network: `pytest vm/tests` (Windows venv or WSL)."""
import base64
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

VM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, VM)
import isofs  # noqa: E402
import seeds  # noqa: E402
import vmlab  # noqa: E402

NS = {'u': 'urn:schemas-microsoft-com:unattend'}


def test_iso_round_trip_keeps_names_case_and_bytes(tmp_path):
	files = {'user-data': b'#cloud-config\n', 'meta-data': b'instance-id: x\n', 'autounattend.xml': 'é张Ω'.encode() * 3000,
	         'empty.txt': b'', 'exactly-one-sector.bin': b'\x01' * 2048, 'Mixed Case Name.ps1': b'x' * 5000}
	iso = tmp_path / 'seed.iso'
	isofs.write_iso(str(iso), files, 'cidata')
	r = isofs.read_iso(str(iso))
	assert r['joliet'] == files
	assert r['volume_id'] == 'CIDATA'
	assert all(n.endswith(';1') and n == n.upper() for n in r['plain'])
	assert sorted(r['plain'].values(), key=len) == sorted(files.values(), key=len)
	assert iso.stat().st_size % 2048 == 0


def test_iso_many_files_span_directory_sectors(tmp_path):
	files = {f'file-{i:03d}-with-a-rather-long-name.txt': bytes([i % 256]) * i for i in range(150)}
	iso = tmp_path / 'many.iso'
	isofs.write_iso(str(iso), files)
	r = isofs.read_iso(str(iso))
	assert r['joliet'] == files
	assert len(set(r['plain'])) == 150                 # 8.3 names made unique


def test_iso_files_from_disk(tmp_path):
	src = tmp_path / 'big.msu'
	src.write_bytes(os.urandom(3 * 1024 * 1024 + 17))
	iso = tmp_path / 'disk.iso'
	isofs.write_iso(str(iso), {'big.msu': str(src), 'a.txt': b'a'})
	assert isofs.read_iso(str(iso))['joliet']['big.msu'] == src.read_bytes()


@pytest.mark.parametrize('bad', ['x' * 65, 'a:b', 'semi;colon'])
def test_iso_refuses_names_joliet_cannot_hold(tmp_path, bad):
	with pytest.raises(ValueError):
		isofs.write_iso(str(tmp_path / 'x.iso'), {bad: b''})


def test_iso_refuses_names_differing_only_by_case(tmp_path):
	with pytest.raises(ValueError):
		isofs.write_iso(str(tmp_path / 'x.iso'), {'A.txt': b'', 'a.txt': b''})


@pytest.mark.skipif(not shutil.which('blkid'), reason='blkid (util-linux) not here')
def test_linux_sees_the_cidata_label(tmp_path):
	iso = tmp_path / 'seed.iso'
	isofs.write_iso(str(iso), {'user-data': b'', 'meta-data': b''}, 'cidata')
	out = subprocess.run(['blkid', str(iso)], capture_output=True, text=True).stdout
	assert 'LABEL="cidata"' in out and 'TYPE="iso9660"' in out


# ---------------------------------------------------------------------------------------------------------- profiles

def test_every_profile_loads_and_is_consistent():
	profiles = vmlab.load_profiles()
	assert {'win11', 'win10', 'win7', 'ubuntu2604', 'ubuntu2404'} <= set(profiles)
	for name in profiles:
		p = vmlab.profile(name)                        # raises on clashing sizes or letters
		assert p['os'] in ('windows', 'linux')
		assert p['name'] == name and p['cpus'] >= 1 and p['memory_mb'] >= 2048


def test_no_profile_uses_the_dev_pcs_data_drives():
	for name, p in vmlab.load_profiles().items():
		if p['os'] == 'windows':
			letters = {d['letter'] for d in p.get('disks', [])} | set(p['cdrom_letters']) | {p.get('network_drive')}
			assert not letters & {'E', 'F'}, name


def test_profile_with_equal_disk_sizes_is_refused(monkeypatch):
	real = vmlab.load_profiles()
	bad = dict(real['win11'], disks=[dict(real['win11']['disks'][0]), dict(real['win11']['disks'][0], letter='S')])
	monkeypatch.setattr(vmlab, 'load_profiles', lambda: {'win11': bad})
	with pytest.raises(vmlab.Fail, match='sizes must all differ'):
		vmlab.profile('win11')


# ------------------------------------------------------------------------------------------------------------ Windows

def _answer(name):
	return ET.fromstring(seeds.autounattend(vmlab.profile(name), 'Pw\'<&>"1'))


def test_windows_answer_files_are_well_formed_with_three_passes():
	for name in ('win11', 'win10', 'win7'):
		root = _answer(name)
		assert [s.get('pass') for s in root.findall('u:settings', NS)] == ['windowsPE', 'specialize', 'oobeSystem']


def test_password_with_xml_specials_survives():
	vals = [e.text for e in _answer('win11').iter('{urn:schemas-microsoft-com:unattend}Value')]
	assert 'Pw\'<&>"1' in vals


def test_uefi_and_bios_partitioning():
	efi = ET.tostring(_answer('win11'), encoding='unicode')
	bios = ET.tostring(_answer('win10'), encoding='unicode')
	assert '>EFI<' in efi and '>MSR<' in efi and '<ns0:PartitionID>3</ns0:PartitionID></ns0:InstallTo>' in efi
	assert '>EFI<' not in bios and '<ns0:Active>true</ns0:Active>' in bios
	assert '<ns0:PartitionID>2</ns0:PartitionID></ns0:InstallTo>' in bios


def test_windows_7_gets_only_settings_its_schema_knows():
	w7 = ET.tostring(_answer('win7'), encoding='unicode')
	w11 = ET.tostring(_answer('win11'), encoding='unicode')
	for newer in ('HideOnlineAccountScreens', 'HideWirelessSetupInOOBE', 'HideLocalAccountScreen', 'BypassNRO'):
		assert newer not in w7 and newer in w11
	assert 'SkipMachineOOBE' in w7 and 'SkipMachineOOBE' not in w11


def test_windows_11_hardware_checks_bypassed_and_locales_set():
	text = ET.tostring(_answer('win11'), encoding='unicode')
	for check in ('BypassTPMCheck', 'BypassSecureBootCheck', 'BypassRAMCheck', 'BypassCPUCheck'):
		assert check in text
	w10 = ET.tostring(_answer('win10'), encoding='unicode')
	assert '<ns0:SystemLocale>de-DE</ns0:SystemLocale>' in w10 and '<ns0:UILanguage>en-US</ns0:UILanguage>' in w10


def test_first_logon_finds_the_seed_by_its_marker(tmp_path):
	p = vmlab.profile('win11')
	iso = tmp_path / 'seed.iso'
	seeds.windows_seed(p, 'pw', str(iso))
	r = isofs.read_iso(str(iso))['joliet']
	assert set(r) == {'autounattend.xml', 'provision.cmd', 'provision.ps1', 'vmlab-config.ps1', 'vmlab-seed.txt'}
	assert b'vmlab-seed.txt call %d:\\provision.cmd' in r['autounattend.xml']
	assert r['provision.ps1'].startswith(b'\xef\xbb\xbf') and b'\r\n' in r['provision.ps1']      # PS 2.0 reads UTF-8 by BOM
	assert b'\n' not in r['provision.cmd'].replace(b'\r\n', b'')                               # cmd wants CRLF
	assert '张伟 Test'.encode() in r['vmlab-config.ps1']


def test_powershell_literals():
	assert seeds._ps("it's") == "'it''s'"
	assert seeds._ps(True) == '$true' and seeds._ps(3) == '3'
	assert seeds._ps({'A': ['x', 1]}) == "@{ A = @('x', 1) }"


@pytest.mark.skipif(not shutil.which('powershell.exe'), reason='needs Windows PowerShell')
def test_generated_config_loads_in_powershell(tmp_path):
	cfg = tmp_path / 'vmlab-config.ps1'
	cfg.write_bytes(b'\xef\xbb\xbf' + seeds.windows_config(vmlab.profile('win10'), "p'w").encode('utf-8'))
	where = str(cfg) if os.name == 'nt' else subprocess.run(['wslpath', '-w', str(cfg)], capture_output=True, text=True).stdout.strip()
	out = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command',
	                      f'. "{where}"; [Console]::OutputEncoding = [Text.Encoding]::UTF8; '
	                      '$c = $VmlabConfig; $c.Password + "|" + $c.Disks[1].Fs + "|" + $c.Disks.Count + "|" + $c.TestUser'],
	                     capture_output=True).stdout.decode('utf-8', 'replace').strip()
	assert out == "p'w|FAT32|2|Zoë Ångström"


# -------------------------------------------------------------------------------------------------------------- Linux

def test_cloud_config_is_json_yaml_with_both_users():
	ud = seeds.user_data(vmlab.profile('ubuntu2604'), 'pw', 'ssh-ed25519 AAAA test')
	head, body = ud.split('\n', 1)
	assert head == '#cloud-config'
	cfg = json.loads(body)
	assert [u['name'] for u in cfg['users']] == ['vmlab', 'tester']
	assert cfg['users'][1]['homedir'] == '/home/Zoë Ångström'
	assert 'ubuntu-desktop-minimal' in cfg['packages']
	assert cfg['runcmd'] == [['bash', '/opt/vmlab/provision.sh']] and cfg['power_state']['mode'] == 'poweroff'


@pytest.mark.skipif(not shutil.which('bash') or os.name == 'nt', reason='needs a POSIX bash')
def test_linux_config_sources_with_spaces_and_unicode(tmp_path):
	ud = json.loads(seeds.user_data(vmlab.profile('ubuntu2604'), 'pw', 'k').split('\n', 1)[1])
	conf = base64.b64decode(ud['write_files'][1]['content'])
	(tmp_path / 'config.sh').write_bytes(conf)
	out = subprocess.run(['bash', '-c', f'. "{tmp_path}/config.sh"; printf "%s|" "${{DISK_MOUNTS[@]}}" "$TEST_USER" "${{#DISK_SIZES[@]}}"'],
	                     capture_output=True).stdout.decode()
	assert out == '/mnt/Data Ω|/media/USB STICK|tester|2|'
	assert subprocess.run(['bash', '-n', os.path.join(VM, 'guest', 'linux', 'provision.sh')]).returncode == 0


# -------------------------------------------------------------------------------------------------- the command line

def test_flags_before_the_double_dash_stay_vmlabs():
	a = vmlab.parse(['run', 'win11', '--admin', '--desktop', '--cwd', 'C:\\x y', '--', 'cmd', '/c', '--admin', 'dir'])
	assert (a.admin, a.desktop, a.cwd) == (True, True, 'C:\\x y')
	assert a.command == ['cmd', '/c', '--admin', 'dir']        # the command's own options untouched


def test_pull_never_overwrites(tmp_path):
	(tmp_path / 'results').mkdir()
	with pytest.raises(vmlab.Fail, match='already exists'):
		vmlab._refuse_overwrite(str(tmp_path), ['new', 'results'])
	vmlab._refuse_overwrite(str(tmp_path), ['new'])               # a fresh name is fine
	vmlab._refuse_overwrite(str(tmp_path / 'not-there-yet'), ['results'])


def test_windows_7_updates_get_short_names_servicing_stack_first(tmp_path):
	folder = tmp_path / 'isos' / 'win7-updates'
	folder.mkdir(parents=True)
	catalog = ['windows6.1-kb4474419-v3-x64_b5614c6cea5cb4e198717789633dca16308ef79c.msu',
	           'windows6.1-kb4490628-x64_d3de52d6987f7c8bdc2c015dca69eac96047c76e.msu']
	for n in catalog:
		(folder / n).write_bytes(b'msu')
	lab = type('L', (), {'isos': str(tmp_path / 'isos')})()
	got = vmlab._windows_updates(lab, vmlab.profile('win7'))
	assert [n for n, _ in got] == ['01-kb4490628.msu', '02-kb4474419.msu']
	iso = tmp_path / 'seed.iso'
	seeds.windows_seed(vmlab.profile('win7'), 'pw', str(iso), got)         # 72-character names would not fit
	assert {'01-kb4490628.msu', '02-kb4474419.msu'} <= set(isofs.read_iso(str(iso))['joliet'])
