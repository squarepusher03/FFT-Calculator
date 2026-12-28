"""Helpers for the tests that run post-process verification: a request whose CDFs are both in the app's folder and
on the fake CDAWeb (the verifier downloads its own copies), and a Run with its verifier, as the window does it."""
import os
import threading
import time

import apptest

import conftest
import event_export as ee
import exporting as X
import mmsdata
import post_verify


def request(day, fake):
	files = mmsdata.standard_day((1, 2), day)
	mmsdata.write_all(files, conftest.CDF_DIR)
	fake.add([f for f in files if f.inst != 'fgm'])
	return ee.resolve_range(day.date(), None, day.date(), None)


def run_with_verifier(rng, out_dir, spawn=False, tamper=None, timeout=240):
	"""Find, start the verifier, Run (as the window does), finish; the request's report.json."""
	events = ee.find_events(rng, ('B', 'E'), (1, 2), **X.QUIET)
	session = post_verify.Session(rng, ('B', 'E'), (1, 2), log=lambda *a: None, spawn=spawn)
	worker = None
	if not spawn:
		worker = threading.Thread(target=post_verify.Verifier(session.job_dir).run_safely, daemon=True)
		worker.start()
	s = ee.ExportSettings(root=out_dir, rng=rng, fields=('B', 'E'), lpf_hz=3000, fce=True, graph=False,
	                      span=ee.events_span(events))
	session.begin_run(s.top_dir, s.lpf_hz, events)
	outcomes, _ = X.run(s, events)
	if tamper:
		tamper(s)
	for i, ev in enumerate(events):
		session.event_done(i, outcomes[ev])
	session.finish()
	report = os.path.join(s.top_dir, post_verify.VERIFY_DIR, post_verify.REPORT)
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if worker is not None and not worker.is_alive():
			break
		if spawn and session.proc.poll() is not None:
			break
		time.sleep(0.2)
	else:
		apptest.fail(f'the verifier did not finish in {timeout} s')
	if spawn:
		assert session.proc.returncode == 0, \
			f'the verifier exited {session.proc.returncode}:\n{conftest.child_log(session.proc.pid)}'.rstrip()
	return events, s, post_verify.read_json(report), session.job_dir
