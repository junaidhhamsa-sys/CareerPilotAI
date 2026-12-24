from datetime import date
import csv
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from careerpilot.discovery import Job
from careerpilot.storage import JobStore


class TrackerTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'jobs.sqlite3'
        self.store = JobStore(self.db)
        for number, title in enumerate(('Data Engineer', 'Software Engineer'), 1):
            url = f'https://jobs.lever.co/fixture/{number}'
            self.store.save_jobs([Job('Example Employer', title, 'Dubai', url, url, '', None, 'fixture')])
        self.a, self.b = sorted(row['id'] for row in self.store.list_jobs())

    def service(self):
        from careerpilot.application_tracker import ApplicationTracker
        return ApplicationTracker(JobStore(self.db))

    def test_manual_tracking_history_and_legacy_updates_persist_without_duplicate_events(self):
        s = self.service()
        self.store.record_tracking_stage(self.a, 'Form Filled')
        with self.assertRaises(ValueError):
            s.update(self.a, status='Applied')
        s.update(self.a, status='Applied', confirmed_submission=True, application_date='2026-11-25', method='Employer website')
        s.update(self.a, status='Under Review')
        s.update(self.a, status='Under Review', notes='Follow up with the team')
        s = self.service()
        self.assertEqual(s.get(self.a)['status'], 'Under Review')
        self.assertEqual(s.get(self.a)['application_date'], '2026-11-25')
        self.assertEqual([r['status'] for r in s.history(self.a)], ['Under Review', 'Applied', 'Preparing'])
        self.assertEqual(self.store.tracking_stage(self.a), 'Under Review')
        self.assertTrue(all(r['recorded_at'] for r in s.history(self.a)))
        self.assertEqual(s.summary()['submitted_applications'], 1)

    def test_version_binding_and_follow_up_lifecycle(self):
        s = self.service()
        other_version = self.store.add_resume_version(self.b, 'Synthetic resume', [])
        with self.assertRaises(ValueError):
            s.update(self.a, resume_ref=f"resume:{other_version['id']}")
        own = self.store.add_resume_version(self.a, 'Synthetic resume', [])
        s.update(self.a, status='Applied', confirmed_submission=True, application_date='2026-11-25',
                 resume_ref=f"resume:{own['id']}", method='Employer website')
        s.update(self.a, followup_date='2026-12-02')
        self.assertEqual(s.followup_suggestion(self.a), '2026-12-02')
        self.assertIn('Data Engineer', s.followup_draft(self.a))
        self.assertEqual(s.get(self.a)['resume_version'], 'Resume v1')
        self.assertEqual(len(s.followups(today=date(2026, 12, 2))), 1)
        with patch('careerpilot.application_tracker._today', return_value=date(2026, 12, 2)):
            s.complete_followup(self.a, completed_on='2026-12-02')
        self.assertEqual(s.followups(today=date(2026, 12, 3)), [])
        self.assertEqual(s.get(self.a)['status'], 'Applied')

    def test_csv_exports_safe_text_and_literal_fields(self):
        s = self.service()
        s.update(self.a, status='Preparing', notes='  =1+1')
        exported = list(csv.DictReader(StringIO(s.export_csv([self.a]))))
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]['job_id'], str(self.a))
        self.assertEqual(exported[0]['status'], 'Preparing')
        self.assertEqual(exported[0]['notes'], "'=1+1")
        self.assertEqual(exported[0]['company'], 'Example Employer')

    def test_recruitment_link_requires_confirmation_and_never_marks_applied(self):
        s = self.service()
        with self.store._connection() as db:
            db.execute("INSERT INTO gmail_processed VALUES('synthetic-key','2026-11-30','acknowledgement','Fixture',0)")
        with self.assertRaises(ValueError):
            s.link_recruitment('synthetic-key', self.a, apply_status=True)
        self.assertIsNone(self.store.application_status(self.a))
        s.link_recruitment('synthetic-key', self.a, apply_status=True, confirmed=True)
        self.assertEqual(s.get(self.a)['status'], 'Under Review')
        self.assertEqual(s.get(self.a)['recruiter_communications'], 1)
        self.assertEqual(s.summary()['submitted_applications'], 0)
        with self.assertRaises(ValueError):
            s.link_recruitment('synthetic-key', self.b, confirmed=True)


    def test_migration_backfills_current_legacy_state_without_overwriting_it(self):
        with self.store._connection() as db:
            db.execute('DROP TRIGGER track_application_insert')
            db.execute('DROP TRIGGER track_application_update')
            db.execute('DROP TABLE application_status_history')
            db.execute("INSERT INTO applications(job_id,status,tracking_stage,updated_at) VALUES(?, 'draft','Form Filled','2026-01-10 10:00:00')", (self.a,))
        s = self.service()
        self.assertEqual(self.store.tracking_stage(self.a), 'Form Filled')
        history = s.history(self.a)
        self.assertEqual([(item['origin'], item['status']) for item in history], [('Baseline snapshot', 'Preparing')])
        self.assertEqual(history[0]['recorded_at'], '2026-01-10T10:00:00.000Z')
        self.assertEqual(len(self.service().history(self.a)), 1)

    def test_browser_review_cannot_overwrite_new_tracker_outcomes(self):
        s = self.service()
        s.update(self.a, status='Interview Completed', interview_date='2026-11-25')
        self.store.record_browser_review(self.a, 'Form Filled', {'completed': ['Email address']})
        self.assertEqual(s.get(self.a)['status'], 'Interview Completed')
        self.assertEqual(len(s.history(self.a)), 1)
        s.update(self.a, status='Offer Received')
        summary = s.summary()
        self.assertEqual((summary['interviews'], summary['offers'], summary['submitted_applications']), (1, 1, 0))
