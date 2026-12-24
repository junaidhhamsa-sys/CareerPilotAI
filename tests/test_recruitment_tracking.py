"""Synthetic SQLite tests for Gmail-to-tracker suggestions."""
import hashlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from careerpilot.discovery import Job
from careerpilot.gmail_sync import sync_gmail, vacancy_key
from careerpilot.recruitment_tracking import list_suggestions
from careerpilot.storage import JobStore
from test_gmail_sync import NOW, message


class SyntheticClient:
    def __init__(self, messages):
        self.items = messages

    def account_key(self):
        return 'synthetic'

    def messages(self, cutoff):
        return iter(self.items)

    def message(self, mid):
        return self.items[mid]


class RecruitmentTrackingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = JobStore(Path(temp.name) / 'test.sqlite3')

    def save_job(self, posting, *, title='Software Engineer', company='Acme', city='Dubai', apply=None):
        self.store.save_jobs([Job(company, title, city, apply or posting, posting, '', None, 'Synthetic ATS')])
        return next(job['id'] for job in self.store.list_jobs() if job['job_url'] == posting)

    def save_message(self, classification, *, suffix='', received_at='2026-11-20T08:00:00+00:00', candidates=()):
        key = hashlib.sha256(f'synthetic:{classification}:{suffix}'.encode()).hexdigest()
        self.store.save_gmail_message(key, {
            'classification': classification, 'received_at': received_at,
            'portal': 'Employer / agency / other', 'unsafe_links': 2,
            'subject': 'private synthetic subject', 'body': 'private synthetic body',
            'sender': 'private@example.test',
        }, list(candidates), link_key=vacancy_key)
        return key

    def test_historical_message_requires_manual_selection_and_never_writes(self):
        key = self.save_message('acknowledgement')
        before = self.store.path.read_bytes()
        rows = list_suggestions(self.store)
        self.assertEqual(rows, [{
            'message_key': key, 'received_at': '2026-11-20T08:00:00+00:00',
            'classification': 'acknowledgement', 'proposed_status': 'Under Review',
            'candidate_job_ids': [], 'confidence': 'none',
            'reason': 'No vacancy link is recorded; select the job manually.',
        }])
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_matching_hint_write_failure_does_not_mark_message_processed(self):
        key = hashlib.sha256(b'synthetic:atomic').hexdigest()
        with self.store._connection() as conn:
            conn.execute("""CREATE TRIGGER reject_hints BEFORE INSERT ON recruitment_hints
                BEGIN SELECT RAISE(ABORT, 'synthetic hint write failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'synthetic hint write failure'):
            self.store.save_gmail_message(key, {
                'classification': 'interview', 'received_at': NOW.isoformat(),
                'portal': 'Employer / agency / other', 'unsafe_links': 0,
                'recruitment_hints': {'field_hashes': ['a' * 64]},
            }, [], link_key=vacancy_key)
        self.assertFalse(self.store.gmail_seen(key))

    def test_direct_canonical_link_matches_saved_posting_without_persisting_mail(self):
        job_id = self.save_job('https://www.linkedin.com/jobs/view/12345/',
                               apply='https://jobs.lever.co/acme/alternate')
        self.save_job('https://www.linkedin.com/jobs/view/54321/')
        item = message('Application received: private synthetic subject',
                       'Private synthetic mail https://www.linkedin.com/comm/jobs/view/software-engineer-12345/?trackingId=secret',
                       sender='private@example.test')
        result = sync_gmail(self.store, SyntheticClient({'private-raw-id': item}), now=NOW)
        self.assertEqual(result['new_jobs'], 0)
        with self.store._connection() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM applications').fetchone()[0], 0)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM gmail_job_links').fetchone()[0], 0)
        row, = list_suggestions(self.store)
        self.assertEqual((row['candidate_job_ids'], row['confidence']), ([job_id], 'high'))
        self.assertEqual(row['message_key'], hashlib.sha256(b'synthetic:private-raw-id').hexdigest())
        for secret in (b'private-raw-id', b'private@example.test', b'private synthetic subject', b'Private synthetic mail',
                       b'software-engineer-12345', b'trackingId=secret'):
            self.assertNotIn(secret, self.store.path.read_bytes())

    def test_full_explicit_fields_match_but_title_alone_does_not(self):
        expected = self.save_job('https://jobs.lever.co/acme/first', company='Acme Private Ltd')
        self.save_job('https://jobs.lever.co/acme/second', company='Acme Private Ltd', city='Abu Dhabi')
        self.save_job('https://jobs.lever.co/other/one', company='Other Ltd')
        items = {
            'fields': message('Additional information', '<div>Title: SOFTWARE Engineer</div><div>Employer: ACME PRIVATE LTD</div>'
                              '<div>Location: Dubai</div>', subtype='html'),
            'title': message('Interview invitation', 'Title: Software Engineer'),
        }
        sync_gmail(self.store, SyntheticClient(items), now=NOW)
        rows = {row['classification']: row for row in list_suggestions(self.store)}
        self.assertEqual((rows['information_request']['candidate_job_ids'], rows['information_request']['confidence']),
                         ([expected], 'medium'))
        self.assertEqual((rows['interview']['candidate_job_ids'], rows['interview']['confidence']), ([], 'none'))
        with self.store._connection() as conn:
            hints, = conn.execute('SELECT hints_json FROM recruitment_hints').fetchone()
        self.assertNotIn('ACME PRIVATE LTD', hints)
        self.assertNotIn('Software Engineer', hints)

    def test_link_only_recruitment_and_suspicious_items_never_propose_status(self):
        job_id = self.save_job('https://jobs.lever.co/acme/first')
        items = {
            'recruiter': message('Recruiter inquiry', 'Details at https://jobs.lever.co/acme/first'),
            'info': message('Additional information', 'Check https://jobs.lever.co/acme/first'),
            'suspicious': message('Job offer', 'Pay a recruitment fee at https://jobs.lever.co/acme/first'),
        }
        sync_gmail(self.store, SyntheticClient(items), now=NOW)
        self.save_message('ignored')
        self.save_message('job_alert')
        rows = {row['classification']: row for row in list_suggestions(self.store)}
        self.assertEqual(set(rows), {'recruiter', 'information_request', 'suspicious'})
        self.assertTrue(all(row['proposed_status'] == '' for row in rows.values()))
        self.assertEqual(rows['information_request']['candidate_job_ids'], [job_id])
        self.assertEqual(rows['suspicious']['candidate_job_ids'], [])
        with self.store._connection() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM recruitment_hints').fetchone()[0], 2)

    def test_ambiguous_canonical_links_win_over_matching_fields(self):
        first = self.save_job('https://jobs.lever.co/acme/first')
        second = self.save_job('https://jobs.lever.co/acme/second', title='Security Engineer')
        body = ('Title: Software Engineer\nCompany: Acme\nLocation: Dubai\n'
                'https://jobs.lever.co/acme/second\nhttps://jobs.lever.co/acme/first')
        sync_gmail(self.store, SyntheticClient({'one': message('Job offer', body)}), now=NOW)
        row, = list_suggestions(self.store)
        self.assertEqual((row['candidate_job_ids'], row['confidence']), (sorted([first, second]), 'ambiguous'))

    def test_reprocess_removes_stale_hints_without_following_tracking_wrapper(self):
        job_id = self.save_job('https://jobs.lever.co/acme/first')
        items = {'one': message('Application was rejected', 'See https://jobs.lever.co/acme/first')}
        client = SyntheticClient(items)
        sync_gmail(self.store, client, now=NOW)
        self.assertEqual(list_suggestions(self.store)[0]['candidate_job_ids'], [job_id])
        items['one'] = message('Application was rejected', 'See https://mail.example.test/click?url=https://jobs.lever.co/acme/first')
        skipped = sync_gmail(self.store, client, now=NOW)
        self.assertEqual(skipped['already_seen'], 1)
        sync_gmail(self.store, client, now=NOW, reprocess=True)
        self.assertEqual(list_suggestions(self.store)[0]['candidate_job_ids'], [])
        with self.store._connection() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM recruitment_hints').fetchone()[0], 0)

    def test_falls_back_to_historical_gmail_job_link_without_refetch(self):
        posting = 'https://jobs.lever.co/acme/first'
        job_id = self.save_job(posting)
        job = Job('Acme', 'Software Engineer', 'Dubai', posting, posting, '', None, 'Email alert')
        key = self.save_message('interview', candidates=[(job, 'Lever')])
        row, = list_suggestions(self.store)
        self.assertEqual((row['message_key'], row['candidate_job_ids'], row['proposed_status']),
                         (key, [job_id], 'Interview Scheduled'))
