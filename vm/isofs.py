"""A small ISO 9660 image with Joliet names, written and read with the standard library only.

vmlab hands each new VM its answers on a CD: Windows Setup looks for autounattend.xml at the root of every drive,
and Ubuntu's cloud-init reads user-data and meta-data from a volume labelled CIDATA. Both read the Joliet names, which
keep case, hyphens and long names; the plain ISO 9660 names beside them are 8.3 fallbacks.

Only a flat root folder is supported: that is all a seed needs.
"""
import datetime
import os
import struct

SECTOR = 2048


def _both16(n):
	return struct.pack('<H', n) + struct.pack('>H', n)


def _both32(n):
	return struct.pack('<I', n) + struct.pack('>I', n)


def _dir_date(t):
	return bytes([t.year - 1900, t.month, t.day, t.hour, t.minute, t.second, 0])


def _vol_date(t):
	return t.strftime('%Y%m%d%H%M%S').encode('ascii') + b'00\x00'


_NO_DATE = b'0' * 16 + b'\x00'


def _record(ident, extent, size, is_dir, t):
	length = 33 + len(ident)
	pad = b'\x00' if length % 2 else b''
	length += len(pad)
	return (bytes([length, 0]) + _both32(extent) + _both32(size) + _dir_date(t)
	        + bytes([2 if is_dir else 0, 0, 0]) + _both16(1) + bytes([len(ident)]) + ident + pad)


def _plain_names(names):
	"""ISO 9660 names (upper case 8.3, d-characters, ';1'), unique, in the order given."""
	out, used = [], set()
	for name in names:
		stem, dot, ext = name.upper().rpartition('.')
		if not dot:
			stem, ext = ext, ''
		clean = lambda s, n: ''.join(c if c.isascii() and (c.isalnum() or c == '_') else '_' for c in s)[:n]
		stem, ext = clean(stem, 8) or '_', clean(ext, 3)
		cand, i = stem, 1
		while f'{cand}.{ext}' in used:
			suffix = f'~{i}'
			cand, i = stem[:8 - len(suffix)] + suffix, i + 1
		used.add(f'{cand}.{ext}')
		out.append(f'{cand}.{ext};1'.encode('ascii'))
	return out


def _joliet_name(name):
	if len(name) > 64:
		raise ValueError(f'{name!r}: Joliet names are at most 64 characters')
	if any(ord(c) > 0xFFFF for c in name) or any(c in '*/:;?\\' for c in name):
		raise ValueError(f'{name!r}: not a valid Joliet name')
	return name.encode('utf-16-be')


def _dir_sectors(records):
	"""Sectors a directory needs: a record never spans two sectors."""
	sectors, used = 1, 0
	for r in records:
		if used + len(r) > SECTOR:
			sectors, used = sectors + 1, 0
		used += len(r)
	return sectors


def _dir_bytes(records, sectors):
	out, cur = bytearray(), bytearray()
	for r in records:
		if len(cur) + len(r) > SECTOR:
			out += cur.ljust(SECTOR, b'\x00')
			cur = bytearray()
		cur += r
	out += cur.ljust(SECTOR, b'\x00')
	return bytes(out).ljust(sectors * SECTOR, b'\x00')


def _descriptor(kind, volume_id, total, root, l_table, m_table, t):
	joliet = kind == 2
	d = bytearray(SECTOR)
	d[0], d[1:6], d[6] = kind, b'CD001', 1
	if joliet:
		text = lambda s, n: (s.encode('utf-16-be') + ' '.encode('utf-16-be') * n)[:n]
	else:
		text = lambda s, n: s.upper().encode('ascii').ljust(n, b' ')[:n]
	d[8:40] = text('', 32)
	d[40:72] = text(volume_id, 32)
	d[80:88] = _both32(total)
	if joliet:
		d[88:91] = b'%/E'                                  # UCS-2 level 3
	d[120:124] = _both16(1)
	d[124:128] = _both16(1)
	d[128:132] = _both16(SECTOR)
	d[132:140] = _both32(10)                               # path table: the root alone
	d[140:144] = struct.pack('<I', l_table)
	d[148:152] = struct.pack('>I', m_table)
	d[156:190] = root
	d[190:318] = text('', 128)
	d[318:446] = text('', 128)
	d[446:574] = text('', 128)
	d[574:702] = text('VMLAB', 128)
	d[702:813] = b' ' * 111
	d[813:830] = _vol_date(t)
	d[830:847] = _vol_date(t)
	d[847:864] = _NO_DATE
	d[864:881] = _NO_DATE
	d[881] = 1
	return bytes(d)


def _path_table(extent, big_endian):
	fmt = '>' if big_endian else '<'
	return (bytes([1, 0]) + struct.pack(fmt + 'I', extent) + struct.pack(fmt + 'H', 1) + b'\x00\x00').ljust(SECTOR, b'\x00')


def write_iso(path, files, volume_id='VMLAB'):
	"""Write `files` ({name: bytes, or a path on disk}) to the ISO image `path`, all in its root folder."""
	t = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
	names = sorted(files)
	sizes = {n: (len(files[n]) if isinstance(files[n], (bytes, bytearray)) else os.path.getsize(files[n]))
	         for n in names}
	plain = dict(zip(names, _plain_names(names)))
	joliet = {n: _joliet_name(n) for n in names}
	if len(set(n.lower() for n in names)) != len(names):
		raise ValueError('two names differ only by case')

	# Directory sizes depend only on the names, so the layout can be fixed before any extent is known.
	dummy = lambda ident: _record(ident, 0, 0, False, t)
	p_order = sorted(names, key=lambda n: plain[n])
	j_order = sorted(names, key=lambda n: joliet[n])
	p_sectors = _dir_sectors([dummy(b'\x00'), dummy(b'\x01')] + [dummy(plain[n]) for n in p_order])
	j_sectors = _dir_sectors([dummy(b'\x00'), dummy(b'\x01')] + [dummy(joliet[n]) for n in j_order])
	p_root, j_root = 23, 23 + p_sectors
	extent, nxt = {}, j_root + j_sectors
	for n in names:
		extent[n] = nxt
		nxt += max(1, -(-sizes[n] // SECTOR))
	total = nxt

	def directory(root, order, ident, sectors):
		recs = [_record(b'\x00', root, sectors * SECTOR, True, t), _record(b'\x01', root, sectors * SECTOR, True, t)]
		recs += [_record(ident[n], extent[n], sizes[n], False, t) for n in order]
		return _dir_bytes(recs, sectors)

	p_root_rec = _record(b'\x00', p_root, p_sectors * SECTOR, True, t)
	j_root_rec = _record(b'\x00', j_root, j_sectors * SECTOR, True, t)
	terminator = (bytes([255]) + b'CD001' + bytes([1])).ljust(SECTOR, b'\x00')
	with open(path, 'wb') as out:
		out.write(b'\x00' * 16 * SECTOR)
		out.write(_descriptor(1, volume_id, total, p_root_rec, 19, 20, t))
		out.write(_descriptor(2, volume_id, total, j_root_rec, 21, 22, t))
		out.write(terminator)
		for root in (p_root, j_root):
			out.write(_path_table(root, False))
			out.write(_path_table(root, True))
		out.write(directory(p_root, p_order, plain, p_sectors))
		out.write(directory(j_root, j_order, joliet, j_sectors))
		for n in names:
			src = files[n]
			if isinstance(src, (bytes, bytearray)):
				out.write(src)
			else:
				with open(src, 'rb') as fh:
					while chunk := fh.read(1 << 20):
						out.write(chunk)
			pad = -sizes[n] % SECTOR or (SECTOR if sizes[n] == 0 else 0)
			out.write(b'\x00' * pad)
	return path


def read_iso(path):
	"""{'volume_id', 'plain': {name: bytes}, 'joliet': {name: bytes}} of an image write_iso made (root folder only)."""
	with open(path, 'rb') as fh:
		data = fh.read()

	def root_files(vd_sector, decode):
		vd = data[vd_sector * SECTOR:(vd_sector + 1) * SECTOR]
		root = vd[156:190]
		ext, size = struct.unpack('<I', root[2:6])[0], struct.unpack('<I', root[10:14])[0]
		out, pos, end = {}, ext * SECTOR, ext * SECTOR + size
		while pos < end:
			length = data[pos]
			if length == 0:                                # rest of the sector is padding
				pos = (pos // SECTOR + 1) * SECTOR
				continue
			rec = data[pos:pos + length]
			ident = rec[33:33 + rec[32]]
			if ident not in (b'\x00', b'\x01'):
				fext, fsize = struct.unpack('<I', rec[2:6])[0], struct.unpack('<I', rec[10:14])[0]
				out[decode(ident)] = data[fext * SECTOR:fext * SECTOR + fsize]
			pos += length
		return out, vd

	plain, pvd = root_files(16, lambda b: b.decode('ascii'))
	joliet, svd = root_files(17, lambda b: b.decode('utf-16-be'))
	if pvd[1:6] != b'CD001' or svd[0] != 2 or svd[88:91] != b'%/E':
		raise ValueError(f'{path}: not an ISO 9660 image with Joliet names')
	return {'volume_id': pvd[40:72].decode('ascii').rstrip(), 'plain': plain, 'joliet': joliet}
