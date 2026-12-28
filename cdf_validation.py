"""The validation database: what the pipeline already knows about every CDF.

One row per CDF, in one sqlite file at the cache root, holding the facts that
would otherwise have to be rediscovered by opening the file again:

  status    'pass' or 'fail': the result of validating it, failures included,
            so a file's validity is looked up by name before it is opened.
  attempts  how many times in a row this file has failed to come down intact.
            Reset to zero when it passes: it describes a CURRENT corruption,
            not a lifetime tally.
  sidecar   whether this file's segment sidecar has been computed.

Every lookup answers from the database and a stat. Nothing here ever OPENS a
CDF: a validated open (the reader checks the whole file) is the cost this
module exists to avoid paying more than once per file version.
ffttest._CHECKED_CDFS remembers answers only in memory, so every new process
and pool worker would pay again; this database keeps them across processes and
runs.

The key is the basename plus the field letter. The field is in it because
_check_cdf reads different variables per field (B: scm acb + qf; E: edp epoch +
dce + quality; F: fgm b), so "this file is good" only means something for the
field it was read as.

status and sidecar also carry the (mtime_ns, size) the file had when they were
recorded, and count only while both still match. That stat costs microseconds
and catches a truncated download landing under a name that already passed.
attempts does NOT check it: it counts failures across refetches, so a counter
reset by every new mtime would never reach the limit, and it has to keep
answering after the file is deleted.

The redownload rule: a file that fails validation is deleted at once (no
corrupt file outlives its detection, and the deletion is what makes the
redownload loop fetch it again), and the failure is counted here against its
name. Once a name has failed `GIVE_UP_AFTER` times the loop stops asking for
it, and its name goes in the interval manifest's corrupted section, so the
record of what is missing outlives the file. A copy some other download brings
back is validated like any file before anything reads it: bad, it is deleted
and counted; intact, the record clears.

BASENAME, never the absolute path: the same file is 'E:/...' under Windows and
'/mnt/e/...' under WSL, and one database serves both. MMS burst names carry
probe, instrument, mode, date, time and data version, so a basename is unique
across the tree, and v2.2.0 / v2.2.1 are separate rows.

Readers NEVER create the database: a pool of workers each creating and locking
a fresh sqlite file would cost more than the checks they avoid, and a reader
has nothing to record.

Every failure degrades to "not known", never an exception. A wrong "no" costs
one validated open; a raise would break the pipeline.

sqlite3 rather than a text file: at mission scale (~1.1 M CDFs) a text registry
would be read whole by every worker and rewritten on every check, where this is
one indexed lookup per open, and readers can read while the parent writes.
"""

import os
import sqlite3
import threading
from contextlib import contextmanager

# Name of the database inside the cache root. One file, at the root, not one per
# directory: it is a record of what has been done, not a derived per-CDF
# artifact (a segment sidecar is the latter and lives beside its CDF's place in
# the tree).
REGISTRY_NAME = 'cdf_validation.sqlite'

# Failed validations of one name before the file is given up on and deleted.
GIVE_UP_AFTER = 5

PASS = 'pass'
FAIL = 'fail'

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS touched (
	name     TEXT    NOT NULL,
	field    TEXT    NOT NULL,
	mtime_ns INTEGER NOT NULL DEFAULT 0,
	size     INTEGER NOT NULL DEFAULT 0,
	status   TEXT,
	sidecar  INTEGER NOT NULL DEFAULT 0,
	attempts INTEGER NOT NULL DEFAULT 0,
	PRIMARY KEY (name, field)
)
'''

# Three different scopes in one row, and the CASEs below are what keep them apart:
#
#   status   scoped to the version. New bytes under the same name -> unknown
#            again, never stale-good. This is the truncated-refetch guard.
#   sidecar  scoped to the version, and also cleared on fail -> pass, since a
#            file that now passes is not the file that did not.
#   attempts NOT scoped to the version, and reset only by a pass. It counts
#            CONSECUTIVE failed redownloads of a corrupted file, not a lifetime
#            tally, and it must survive both a refetch and a deletion.
_UPSERT = '''
INSERT INTO touched (name, field, mtime_ns, size, status, sidecar, attempts)
VALUES (:name, :field, :mtime_ns, :size, :status, :sidecar, :bump)
ON CONFLICT(name, field) DO UPDATE SET
	status   = CASE WHEN :status IS NOT NULL                              THEN :status
	                WHEN touched.mtime_ns = :mtime_ns
	                 AND touched.size     = :size                         THEN touched.status
	                ELSE NULL END,
	sidecar  = CASE WHEN :sidecar = 1                                     THEN 1
	                WHEN touched.mtime_ns <> :mtime_ns
	                  OR touched.size     <> :size                        THEN 0
	                WHEN :status = 'pass' AND touched.status = 'fail'     THEN 0
	                ELSE touched.sidecar END,
	attempts = CASE WHEN :status = 'pass'                                 THEN 0
	                ELSE touched.attempts + :bump END,
	mtime_ns = :mtime_ns,
	size     = :size
'''


def registry_path(pickle_root=None):
	"""{pickle_root}/cdf_validation.sqlite.

	pickle_root=None falls back to data_paths.PICKLE_ROOT: the readers that need
	this most (_cdf_to_df, cdf_time_bounds, _scm_good_segments,
	_edp_good_segments, fgm_runs) are handed no pickle_root by their callers, so
	they cannot pass one. Imported lazily so a test can drive every function with
	an explicit path and never touch the real data folder.

	READS may take this default. WRITES may not -- see _write. A caller that
	forgot to pass a root would otherwise silently record into the real data
	folder.
	"""
	if pickle_root is None:
		from data_paths import PICKLE_ROOT
		pickle_root = PICKLE_ROOT
	return os.path.join(pickle_root, REGISTRY_NAME)


def _file_version(cdf_path):
	"""(basename, mtime_ns, size). Zeroes when the file cannot be stat'ed, so a
	failure can still be recorded against a name whose file is already gone.

	Readers must NOT use the zero fallback to compare versions: (0, 0) matches
	itself, so a row written for an absent file would read back as current. They
	call _present_version instead."""
	name = os.path.basename(cdf_path)
	try:
		file_stat = os.stat(cdf_path)
	except OSError:
		return name, 0, 0
	return name, file_stat.st_mtime_ns, file_stat.st_size


def _present_version(cdf_path):
	"""(mtime_ns, size) of a file that is actually there, or None.

	None is the reader's answer for "there is nothing to be valid": a file that
	is missing cannot be passed and cannot have a current sidecar, whatever the
	database happens to say about its name.
	"""
	try:
		file_stat = os.stat(cdf_path)
	except OSError:
		return None
	return file_stat.st_mtime_ns, file_stat.st_size


def _connect(path, create):
	"""A connection to the database, or None.

	create=False returns None when the file is not there, so a reader never
	brings one into existence. busy_timeout makes a concurrent writer something
	to wait out rather than an error to handle; WAL is what lets a worker read
	while the parent writes, and is skipped quietly on a filesystem that will not
	grant it.
	"""
	if not create and not os.path.exists(path):
		return None
	try:
		if create:
			parent = os.path.dirname(path)
			if parent:
				os.makedirs(parent, exist_ok=True)
		conn = sqlite3.connect(path, timeout=5.0)
		conn.execute('PRAGMA busy_timeout = 5000')
		try:
			conn.execute('PRAGMA journal_mode = WAL')
		except sqlite3.Error:
			pass
		if create:
			conn.execute(_SCHEMA)
			conn.commit()
		return conn
	except (sqlite3.Error, OSError):
		return None


def _row(cdf_path, field, pickle_root, registry):
	"""(status, sidecar, attempts, mtime_ns, size) for this basename+field, or
	None.

	Answers for a file that has left the disk too, which the redownload counter
	needs, so it does NOT compare the version: callers that want a
	version-scoped fact compare (mtime_ns, size) themselves. Opens nothing but
	the database, never the CDF.
	"""
	name = os.path.basename(cdf_path)
	conn = _connect(registry or registry_path(pickle_root), create=False)
	if conn is None:
		return None
	try:
		return conn.execute(
			'SELECT status, sidecar, attempts, mtime_ns, size'
			' FROM touched WHERE name = ? AND field = ?',
			(name, field[0]),
		).fetchone()
	except sqlite3.Error:
		return None
	finally:
		conn.close()


def _write(jobs, status, sidecar, bump, pickle_root, registry):
	"""Apply one fact to each (cdf_path, field), in a single transaction.

	One transaction for a batch is one fsync rather than one per file, which is
	the difference that matters when a day is 62 CDFs and a mission is a million.
	Returns how many rows were written; 0 on any failure, because the only cost
	of a lost write is that the next run redoes the work. A file that is already
	gone still gets its row -- that is why the counter survives deletion.
	"""
	# No implicit root on the WRITE path. registry_path()'s fallback exists for
	# readers that are handed no pickle_root; letting a write take it would let
	# any caller that forgets one record into data_paths.PICKLE_ROOT, the real
	# data folder. Recording nothing is the same degradation every other failure
	# here takes: the next run redoes the work.
	if registry is None and pickle_root is None:
		return 0
	rows = []
	for cdf_path, field in jobs:
		name, mtime_ns, size = _file_version(cdf_path)
		rows.append({'name': name, 'field': field[0], 'mtime_ns': mtime_ns, 'size': size,
		             'status': status, 'sidecar': 1 if sidecar else 0,
		             'bump': 1 if bump else 0})
	if not rows:
		return 0
	conn = _connect(registry or registry_path(pickle_root), create=True)
	if conn is None:
		return 0
	try:
		conn.executemany(_UPSERT, rows)
		conn.commit()
		return len(rows)
	except sqlite3.Error:
		return 0
	finally:
		conn.close()


# ---------------------------------------------------------------------------
# status -- has this exact file been validated, and what was the answer?
# ---------------------------------------------------------------------------

def status(cdf_path, field, pickle_root=None, registry=None):
	"""'pass', 'fail', or None when this exact file has never been validated.

	None means "validate it, and pay for a validated open". It is also the answer
	when the file's (mtime_ns, size) differ from what was recorded (different
	bytes under the same name: the truncated-refetch case) and on every failure
	path, so a reader never has to handle an error, only a cache miss.
	"""
	version = _present_version(cdf_path)
	if version is None:
		return None                      # no file, nothing to be valid
	row = _row(cdf_path, field, pickle_root, registry)
	if row is None or (row[3], row[4]) != version:
		return None                      # never seen, or different bytes same name
	return row[0] if row[0] in (PASS, FAIL) else None


def passed(cdf_path, field, pickle_root=None, registry=None):
	"""True when this exact version validated clean, so the next open of it can
	skip the library's file check. This is the question every reader asks."""
	return status(cdf_path, field, pickle_root, registry) == PASS


def failed(cdf_path, field, pickle_root=None, registry=None):
	"""True when this exact version is known bad, so it need not be opened at
	all -- it belongs in the redownload loop, or past give_up()."""
	return status(cdf_path, field, pickle_root, registry) == FAIL


def record_pass(cdf_path, field, pickle_root=None, registry=None):
	"""Record that this file validated clean, after it has actually been opened
	with validation on and passed.

	Zeroes the failed-redownload counter -- it counts a CURRENT corruption, not
	history -- and clears the sidecar flag if the file had been failing, since a
	file that now passes is different bytes from the one that did not."""
	return _write([(cdf_path, field)], PASS, False, False, pickle_root, registry) == 1


def record_passes(jobs, pickle_root=None, registry=None):
	"""record_pass() over an iterable of (cdf_path, field), one transaction."""
	return _write(jobs, PASS, False, False, pickle_root, registry)


# Other names for record_pass() and record_passes(), still called (by the tests,
# among others).
record = record_pass
record_many = record_passes


def record_failure(cdf_path, field, pickle_root=None, registry=None):
	"""Record that this file failed validation and count the attempt.

	Returns the name's new total attempt count, or None if it could not be
	written. The count is what the redownload loop consults through give_up().
	"""
	if _write([(cdf_path, field)], FAIL, False, True, pickle_root, registry) != 1:
		return None
	return attempts(cdf_path, field, pickle_root, registry)


def attempts(cdf_path, field, pickle_root=None, registry=None):
	"""How many times in a row this NAME has failed to come down intact, whatever
	its bytes look like each time. 0 when unknown, and 0 again as soon as it
	passes. Survives the file being deleted, which it must: at the limit the
	file is gone and the count is all that is left of it."""
	row = _row(cdf_path, field, pickle_root, registry)
	return 0 if row is None else int(row[2])


def give_up(cdf_path, field, pickle_root=None, registry=None, limit=GIVE_UP_AFTER):
	"""True once this name has failed validation `limit` times.

	The redownload loop's stopping condition: below the limit, a bad file is left
	for the loop to refetch; at it, the file is deleted and its name recorded in
	the interval manifest's corrupted section, so what is missing outlives it.
	"""
	return attempts(cdf_path, field, pickle_root, registry) >= limit


def corrupted_names(field=None, pickle_root=None, registry=None, limit=GIVE_UP_AFTER):
	"""Sorted basenames that have been given up on, for the manifest's corrupted
	section. field=None covers every field."""
	conn = _connect(registry or registry_path(pickle_root), create=False)
	if conn is None:
		return []
	try:
		if field is None:
			rows = conn.execute(
				'SELECT DISTINCT name FROM touched WHERE attempts >= ? ORDER BY name',
				(limit,),
			).fetchall()
		else:
			rows = conn.execute(
				'SELECT DISTINCT name FROM touched'
				' WHERE attempts >= ? AND field = ? ORDER BY name',
				(limit, field[0]),
			).fetchall()
	except sqlite3.Error:
		return []
	finally:
		conn.close()
	return [row[0] for row in rows]


# ---------------------------------------------------------------------------
# sidecar -- is this the first touch?
# ---------------------------------------------------------------------------

def sidecar_done(cdf_path, field, pickle_root=None, registry=None):
	"""True when this exact file's segment sidecar has been computed.

	False means compute it: the file has never been touched, or its bytes have
	changed since, in which case the sidecar on disk describes data that is gone.
	The rule: compute each CDF's sidecar on its first touch, recompute it for a
	re-downloaded CDF, and never on a later touch.

	Why ask here rather than stat the sidecar: at mission scale (~1.1 M CDFs) the
	existence check plus the staleness compare _segments_via_sidecar does is two
	filesystem round trips per file, against one indexed lookup in a database the
	process has open anyway.
	"""
	version = _present_version(cdf_path)
	if version is None:
		return False
	row = _row(cdf_path, field, pickle_root, registry)
	return row is not None and (row[3], row[4]) == version and bool(row[1])


def record_sidecar(cdf_path, field, pickle_root=None, registry=None):
	"""Record that this version's segment sidecar now exists."""
	return _write([(cdf_path, field)], None, True, False, pickle_root, registry) == 1


def record_sidecars(jobs, pickle_root=None, registry=None):
	"""record_sidecar() over an iterable of (cdf_path, field), one transaction."""
	return _write(jobs, None, True, False, pickle_root, registry)


# ---------------------------------------------------------------------------
# the library's validation mode
# ---------------------------------------------------------------------------

# The mode is global to a process and applies at OPEN time, and threads share it
# (short_interval.plot_from_fft_data runs a ThreadPoolExecutor), so
# "set mode -> open -> restore" has to be one critical section or one thread's
# unvalidated open turns another's validated open off.
_MODE_LOCK = threading.RLock()


@contextmanager
def validation(on):
	"""Hold the file-validation mode at `on` for the block, then restore whatever
	it was.

	The mode is cdf_file's: on, an open verifies the file's MD5 checksum. Yields
	the mode in force on entry, as an int (1 on, 0 off), or None when the reader
	could not be reached -- in which case the block still runs, just without the
	guarantee, because failing to toggle a speed optimisation must never stop a
	read.

	NOTE: this only governs opens made INSIDE the block. The mode is
	process-global, so any open elsewhere while a thread holds it off will also
	be unvalidated. Every reader open has to go through here, not most of them.
	"""
	try:
		import cdf_file
	except Exception:
		yield None
		return
	with _MODE_LOCK:
		previous = cdf_file.set_validate(on)
		try:
			yield int(previous)
		finally:
			cdf_file.set_validate(previous)


def get_mode():
	"""1 when an open validates the file, 0 when it does not, None when the reader
	cannot be reached. Reads the mode; changes nothing."""
	try:
		import cdf_file
		return int(cdf_file.get_validate())
	except Exception:
		return None
