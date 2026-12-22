"""Post-process verification: an independent process downloads its own copies of the request's CDFs (here from
the fake CDAWeb), recomputes every row of every CSV the Run writes and compares; report.json says what it found,
differing/ keeps the evidence, and its staged copies are deleted at the end."""
import csv
import os
import threading

import apptest

import conftest
import event_export as ee
import exporting as X
import post_verify
from verifying import request as _request, run_with_verifier as _run_with_verifier


@apptest.fixture
def verify_on(settings, fake):
	settings.update('post_verify', {'enabled': True, 'max_staged_gb': 1})
	yield fake


def test_every_csv_matches_the_independent_recomputation(day, out_dir, verify_on):
	rng = _request(day, verify_on)
	events, s, rep, job_dir = _run_with_verifier(rng, out_dir)
	assert rep['state'] == 'done', rep.get('message')
	assert len(rep['events']) == len(events) == 6
	assert {e['state'] for e in rep['events'].values()} == {post_verify.MATCHES}
	assert rep['totals']['differing_events'] == 0 and rep['totals']['csvs'] == 6
	assert rep['totals']['rows_recomputed'] > 0
	assert rep['conflicts'] == []
	assert not os.path.exists(os.path.join(s.top_dir, post_verify.VERIFY_DIR, post_verify.DIFFERING))
	assert not os.path.exists(job_dir), 'its staged copies and job folder are deleted at the end'
	assert any('/files/' in p for p, _s in verify_on.requests), 'it downloaded its own copies'


def test_a_wrong_csv_is_caught_and_kept(day, out_dir, verify_on):
	rng = _request(day, verify_on)

	def tamper(s):                                        # the strongest cell of one row of one event, doubled
		path = X.event_csvs(s.top_dir)[0]
		rows = list(csv.reader(open(path, newline='')))
		cells = [float(x) for x in rows[5][1:]]
		col = 1 + cells.index(max(cells))
		rows[5][col] = f'{cells[col - 1] * 2:.6e}'
		with open(path, 'w', newline='') as fh:
			csv.writer(fh).writerows(rows)

	events, s, rep, _job = _run_with_verifier(rng, out_dir, tamper=tamper)
	states = [e['state'] for e in rep['events'].values()]
	assert states.count(post_verify.DIFFERS) == 1 and states.count(post_verify.MATCHES) == 5
	assert rep['totals']['differing_events'] == 1
	(conflict,) = rep['conflicts']
	kept = os.path.join(s.top_dir, post_verify.VERIFY_DIR, conflict['folder'])
	names = os.listdir(kept)
	assert 'app.csv' in names and 'verifier.csv' in names
	assert any(n.endswith('.cdf') for n in names), 'the CDFs it was computed from are kept as evidence'
	assert conflict['groups'], 'the differing rows are reported'


@apptest.mark.slow
def test_the_verifier_as_its_own_process(day, out_dir, verify_on):
	"""As the window starts it: python post_verify.py run <job dir>, a separate process with its own downloads."""
	rng = _request(day, verify_on)
	events, _s, rep, job_dir = _run_with_verifier(rng, out_dir, spawn=True)
	assert rep['state'] == 'done'
	assert {e['state'] for e in rep['events'].values()} == {post_verify.MATCHES}
	assert not os.path.exists(job_dir)


def test_an_abandoned_request_deletes_its_verifier(day, verify_on):
	rng = _request(day, verify_on)
	session = post_verify.Session(rng, ('B',), (1,), log=lambda *a: None, spawn=False)
	worker = threading.Thread(target=post_verify.Verifier(session.job_dir).run_safely, daemon=True)
	worker.start()
	session.abandon()
	worker.join(60)
	assert not worker.is_alive()
	assert not os.path.exists(session.job_dir)


def test_disabled_means_no_verifier(settings):
	assert not post_verify.enabled()
	settings.update('post_verify', {'enabled': True})
	assert post_verify.enabled()
	assert post_verify.settings()['coverage'] == 'full'
