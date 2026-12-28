"""Read one row of a SQLite table straight from the drive, past the Windows file cache.

Bytes read through the Windows cache can come back wrong while the drive holds the right ones. The preprocessed
archive replaces the CDFs it was made from, so before a CDF is deleted its archive row must be checked against what
the DRIVE holds, not a cached copy. Python's sqlite3 always reads through the cache, so this module reads the row's
pages itself: the table's b-tree from its root page down to the row's leaf cell, then the cell's overflow chain, then
the record's columns, all as SQLite's documented file format defines them (https://www.sqlite.org/fileformat2.html).

Only a native Windows Python can read past the cache (FILE_FLAG_NO_BUFFERING through ctypes). WSL reaches a Windows
drive through the Windows cache whatever it asks for (O_DIRECT on /mnt/<drive> is accepted but still served from the
cache), so off Windows this reads the file plainly: the walk is the same, the bytes may be cached ones.

CALLER RULES
  - The database must hold the row in its MAIN file: in WAL mode, checkpoint first. Only the main file is read.
  - Keep a SQLite connection to the file open while calling. Opening an uncached handle while nothing else holds the
    file open makes Windows drop the WHOLE file from its cache; with a cached handle open it drops nothing.
  - The root page comes from the caller's SQL, through the cache. If it were wrong, the walk could not end at a row
    holding the expected bytes, so a wrong root cannot make a bad row pass.

Stdlib only.
"""
import os
import struct

ALIGN = 4096                     # whole sectors on a 512-byte or a 4 KiB-sector drive alike
LOCK_BYTE = 0x40000000           # SQLite's lock-byte page holds no data; Windows locks bytes in it, refusing reads


class DriveFile:
	"""A file read past the Windows file cache (FILE_FLAG_NO_BUFFERING): each read is widened to whole sectors and
	read into page-aligned memory, as that flag requires. Off Windows it reads plainly."""

	def __init__(self, path):
		self.path = path
		if os.name != 'nt':
			self.fh = open(path, 'rb')
			return
		import ctypes
		from ctypes import wintypes
		self.ctypes, self.wintypes = ctypes, wintypes
		k32 = self.k32 = ctypes.WinDLL('kernel32', use_last_error=True)
		k32.CreateFileW.restype = wintypes.HANDLE
		k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
		                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
		k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong),
		                                 wintypes.DWORD]
		k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
		                         wintypes.LPVOID]
		k32.VirtualAlloc.restype = wintypes.LPVOID
		k32.VirtualAlloc.argtypes = [wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
		k32.VirtualFree.argtypes = [wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD]
		k32.CloseHandle.argtypes = [wintypes.HANDLE]
		# GENERIC_READ; share read, write and delete (SQLite keeps the file open); OPEN_EXISTING; FILE_FLAG_NO_BUFFERING
		self.h = k32.CreateFileW(path, 0x80000000, 0x7, None, 3, 0x20000000, None)
		if self.h in (None, wintypes.HANDLE(-1).value):
			raise OSError(ctypes.get_last_error(), 'CreateFileW failed', path)

	def read(self, offset, length):
		if os.name != 'nt':
			self.fh.seek(offset)
			return self.fh.read(length)
		ctypes, k32 = self.ctypes, self.k32
		start = offset - offset % ALIGN
		size = -(-(offset + length - start) // ALIGN) * ALIGN
		buf = k32.VirtualAlloc(None, size, 0x3000, 0x04)       # commit + reserve, read/write: page aligned
		if not buf:
			raise MemoryError(f'VirtualAlloc of {size} bytes failed')
		try:
			if not k32.SetFilePointerEx(self.h, start, None, 0):
				raise OSError(ctypes.get_last_error(), 'SetFilePointerEx failed', self.path)
			got, total = self.wintypes.DWORD(0), 0
			while total < size:
				want = min(size - total, 1 << 30)
				if not k32.ReadFile(self.h, buf + total, want, ctypes.byref(got), None):
					raise OSError(ctypes.get_last_error(), 'ReadFile failed', self.path)
				total += got.value
				if got.value < want:                              # the end of the file
					break
			data = ctypes.string_at(buf, total)
		finally:
			k32.VirtualFree(buf, 0, 0x8000)                       # release
		return data[offset - start:offset - start + length]

	def close(self):
		if os.name != 'nt':
			self.fh.close()
		else:
			self.k32.CloseHandle(self.h)

	def __enter__(self):
		return self

	def __exit__(self, *exc):
		self.close()


# ---------------------------------------------------------------------------
# the SQLite file format, as far as one row of a table needs it
# ---------------------------------------------------------------------------

def _varint(b, i):
	"""(value, next index) of the varint at b[i]: 7 bits a byte, the high bit set on all but the last; a ninth byte
	gives all 8 of its bits."""
	value = 0
	for k in range(8):
		byte = b[i + k]
		value = (value << 7) | (byte & 0x7F)
		if byte < 0x80:
			return value, i + k + 1
	return (value << 8) | b[i + 8], i + 9


def _u16(b, i):
	return (b[i] << 8) | b[i + 1]


def _u32(b, i):
	return int.from_bytes(b[i:i + 4], 'big')


def _key(p, ptr, interior):
	"""The rowid of the cell the cell pointer at p[ptr] points to: an interior cell is (left child, rowid), a leaf cell
	(payload size, rowid, payload)."""
	off = _u16(p, ptr)
	if interior:
		return _varint(p, off + 4)[0]
	return _varint(p, _varint(p, off)[1])[0]


def _first_at_or_above(p, first, ncell, rowid, interior):
	"""Index of the first cell whose rowid is >= rowid, or ncell: a page keeps its cells in rowid order."""
	lo, hi = 0, ncell
	while lo < hi:
		mid = (lo + hi) // 2
		if _key(p, first + 2 * mid, interior) < rowid:
			lo = mid + 1
		else:
			hi = mid
	return lo


def _record(payload):
	"""The column values of a record, in the table's column order: its header (its own length, then a serial type per
	column), then the values. Serial types: 0 NULL; 1-6 big-endian signed ints of 1, 2, 3, 4, 6 or 8 bytes; 7 a
	big-endian float64; 8 and 9 the integers 0 and 1; even N >= 12 a blob of (N - 12) / 2 bytes; odd N >= 13 UTF-8
	text of (N - 13) / 2 bytes."""
	header_end, offset = _varint(payload, 0)
	serial_types = []
	while offset < header_end:
		serial_type, offset = _varint(payload, offset)
		serial_types.append(serial_type)
	values, value_at = [], header_end
	for serial_type in serial_types:
		if serial_type == 0:
			values.append(None)
		elif serial_type <= 6:
			width = (0, 1, 2, 3, 4, 6, 8)[serial_type]
			values.append(int.from_bytes(payload[value_at:value_at + width], 'big', signed=True))
			value_at += width
		elif serial_type == 7:
			values.append(struct.unpack('>d', payload[value_at:value_at + 8])[0])
			value_at += 8
		elif serial_type in (8, 9):
			values.append(serial_type - 8)
		elif serial_type >= 12:
			width = (serial_type - 12) >> 1
			raw = bytes(payload[value_at:value_at + width])
			values.append(raw if serial_type % 2 == 0 else raw.decode('utf-8'))
			value_at += width
		else:
			raise ValueError(f'serial type {serial_type} is reserved')
	if value_at != len(payload):
		raise ValueError(f'the record holds {value_at} bytes, its cell says {len(payload)}')
	return values


class _Db:
	"""The pages of one database file, read through f."""

	def __init__(self, f):
		# the 100-byte file header: page size at 16 (1 means 65536), bytes reserved at each page's end at 20, text
		# encoding at 56 (1 is UTF-8)
		head = f.read(0, 100)
		if head[:16] != b'SQLite format 3\x00':
			raise ValueError(f'{f.path} is not a SQLite database')
		if _u32(head, 56) not in (0, 1):
			raise ValueError(f'{f.path} does not keep its text as UTF-8')
		size = _u16(head, 16)
		self.f, self.size = f, 65536 if size == 1 else size
		self.usable = self.size - head[20]                       # less the bytes reserved at each page's end
		self.lock_page = LOCK_BYTE // self.size + 1

	def pages(self, n, count=1):
		"""count pages from page n, but never into the lock-byte page."""
		if n < self.lock_page < n + count:
			count = self.lock_page - n
		return self.f.read((n - 1) * self.size, count * self.size)

	def payload(self, p, off):
		"""A table leaf cell's payload: the part kept on its page, then its overflow pages, each the next one's number
		and usable - 4 bytes. The overflow pages are read in runs: a row written at the end of the file has them one
		after another, so its whole chain is usually one read."""
		total, payload_at = _varint(p, off)
		payload_at = _varint(p, payload_at)[1]                   # past the rowid
		# How much of the payload stays on the leaf page, as the file format defines it: all of it when it fits in
		# max_local; else fill_local when that fits (it leaves every overflow page full), else min_local.
		usable = self.usable
		max_local = usable - 35
		if total <= max_local:
			return p[payload_at:payload_at + total]
		min_local = (usable - 12) * 32 // 255 - 23
		fill_local = min_local + (total - min_local) % (usable - 4)
		local = fill_local if fill_local <= max_local else min_local
		parts, left, next_page = [p[payload_at:payload_at + local]], total - local, _u32(p, payload_at + local)
		run_first_page, run_bytes = 0, b''
		for _ in range(left // (usable - 4) + 1):
			if next_page == 0:
				raise ValueError('the overflow chain ends before the payload does')
			i = next_page - run_first_page
			if not (run_bytes and 0 <= i < len(run_bytes) // self.size):
				run_first_page, i, run_bytes = next_page, 0, self.pages(next_page, -(-left // (usable - 4)))
			page = run_bytes[i * self.size:(i + 1) * self.size]
			take = min(left, usable - 4)
			parts.append(page[4:4 + take])
			left -= take
			next_page = _u32(page, 0)
			if left == 0:
				break
		if left or next_page:
			raise ValueError('the overflow chain does not end where the payload does')
		return b''.join(parts)

	def row(self, root, rowid):
		"""The column values of rowid's row in the table b-tree whose root is page root.

		A b-tree page header: its type at byte 0 (0x0D a table leaf, 0x05 a table interior page), its cell count at
		3, and on an interior page the right-most child's page number at 8. The cell pointers follow the header,
		which is 8 bytes on a leaf and 12 on an interior page."""
		page_no = root
		for _ in range(64):
			page = self.pages(page_no)
			header_at = 100 if page_no == 1 else 0               # page 1 starts with the file header
			kind, n_cells = page[header_at], _u16(page, header_at + 3)
			if kind == 0x0D:
				i = _first_at_or_above(page, header_at + 8, n_cells, rowid, False)
				if i == n_cells or _key(page, header_at + 8 + 2 * i, False) != rowid:
					raise KeyError(f'rowid {rowid} is not on its leaf page {page_no}')
				return _record(self.payload(page, _u16(page, header_at + 8 + 2 * i)))
			if kind != 0x05:
				raise ValueError(f'page {page_no} is not a table b-tree page (type {kind:#x})')
			# an interior page: go down the left child of the first key >= rowid, else the right-most child
			i = _first_at_or_above(page, header_at + 12, n_cells, rowid, True)
			page_no = (_u32(page, header_at + 8) if i == n_cells
			           else _u32(page, _u16(page, header_at + 12 + 2 * i)))
		raise ValueError('the b-tree is more than 64 pages deep')


def root_page(conn, table):
	"""The root page of a table, from SQL. The schema table is rooted at page 1 and not listed."""
	if table == 'sqlite_master':
		return 1
	return conn.execute("SELECT rootpage FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()[0]


def row(db_path, root, rowid):
	"""The column values (table column order) of rowid's row in the table rooted at page root, as the drive holds the
	database's main file. Raises KeyError when the main file has no such row, ValueError when its pages do not parse.
	See CALLER RULES above."""
	with DriveFile(db_path) as fh:
		return _Db(fh).row(root, rowid)


def rows(db_path, root, rowids):
	"""row() for several rows of one table through ONE uncached handle (for the archive's batched store):
	{rowid: column values, or the KeyError / ValueError / OSError that reading that row raised}. Each row is walked
	from the root and read from the drive by itself, exactly as row() reads it; only the open and the file header are
	shared. Raises OSError when the file cannot be opened or its header read, ValueError when the header is not
	SQLite's. Same CALLER RULES."""
	by_rowid = {}
	with DriveFile(db_path) as fh:
		db = _Db(fh)
		for rowid in rowids:
			try:
				by_rowid[rowid] = db.row(root, rowid)
			except (KeyError, ValueError, OSError) as exc:
				by_rowid[rowid] = exc
	return by_rowid
