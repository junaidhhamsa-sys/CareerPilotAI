import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from careerpilot.discovery import Job
from careerpilot.storage import JobStore


class JobStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "jobs.sqlite3"
        self.job = Job(
            company="Example Co",
            title="Junior Python Developer",
            location="Dubai, UAE",
            application_url="https://jobs.example.test/apply/123",
            job_url="https://jobs.example.test/jobs/123",
            description="Python role",
            posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
            source="greenhouse",
            application_url_verified=True,
        )
        self.store = JobStore(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_saves_a_job_and_ignores_duplicate_listing(self):
        self.assertEqual(self.store.save_jobs([self.job]), 1)
        self.assertEqual(self.store.save_jobs([self.job]), 0)
        self.assertEqual(len(self.store.list_jobs()), 1)

    def test_allows_only_one_application_record_per_job(self):
        self.store.save_jobs([self.job])
        job_id = self.store.list_jobs()[0]["id"]
        self.assertTrue(self.store.create_application_record(job_id))
        self.assertFalse(self.store.create_application_record(job_id))

    def test_saves_and_retrieves_analysis_for_a_job(self):
        self.store.save_jobs([self.job])
        job_id = self.store.list_jobs()[0]["id"]
        self.store.save_analysis(job_id, {
            "match_score": 88,
            "matches": ["Python"],
            "gaps": ["cloud"],
            "summary": "Good fit",
            "priority_recent": True,
        })
        analysis = self.store.get_analysis(job_id)
        self.assertEqual(analysis["match_score"], 88)
        self.assertEqual(analysis["matches"], ["Python"])
        self.assertTrue(analysis["priority_recent"])

    def test_records_approval_without_changing_application_to_submitted(self):
        self.store.save_jobs([self.job])
        job_id = self.store.list_jobs()[0]["id"]
        self.store.create_application_record(job_id, "ready_for_review")
        self.assertTrue(self.store.record_approval(job_id, "manual-approval-1"))
        self.assertEqual(self.store.application_status(job_id), "approved")
        self.assertNotEqual(self.store.application_status(job_id), "submitted")

    def test_gets_job_by_id(self):
        self.store.save_jobs([self.job])
        job_id = self.store.list_jobs()[0]["id"]
        self.assertEqual(self.store.get_job(job_id)["title"], "Junior Python Developer")

    def test_saves_cover_letter_and_form_draft(self):
        self.store.save_jobs([self.job])
        job_id = self.store.list_jobs()[0]["id"]
        self.assertTrue(self.store.save_cover_letter(job_id, "Dear Acme"))
        self.assertTrue(self.store.save_form_draft(job_id, {
            "enabled": False, "fields": {}, "status": "disabled",
        }))
        self.assertEqual(self.store.get_cover_letter(job_id), "Dear Acme")
        draft = self.store.get_form_draft(job_id)
        self.assertFalse(draft["enabled"])
        self.assertEqual(draft["fields"], {})

    def test_prunes_expired_jobs_with_related_rows(self):
        old = Job(
            company="Old Co", title="Junior Data Analyst", location="Sharjah, UAE",
            application_url="https://jobs.example.test/apply/old",
            job_url="https://jobs.example.test/job/old", description="Graduate role",
            posted_at=datetime(2026, 6, 1, tzinfo=timezone.utc), source="greenhouse",
            application_url_verified=True,
        )
        self.store.save_jobs([self.job, old])
        old_id = next(row["id"] for row in self.store.list_jobs() if row["company"] == "Old Co")
        self.store.create_application_record(old_id)
        self.store.save_analysis(old_id, {"match_score": 80})
        removed = self.store.prune_expired_jobs(
            now=datetime(2026, 11, 26, tzinfo=timezone.utc), max_age_days=30,
        )
        self.assertEqual(removed, 1)
        self.assertEqual([row["company"] for row in self.store.list_jobs()], ["Example Co"])
        self.assertIsNone(self.store.get_analysis(old_id))
        self.assertIsNone(self.store.application_status(old_id))


if __name__ == "__main__":
    unittest.main()
