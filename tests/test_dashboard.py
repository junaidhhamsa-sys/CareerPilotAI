import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from careerpilot.dashboard import load_dashboard_rows
from careerpilot.discovery import Job
from careerpilot.storage import JobStore


class DashboardDataTests(unittest.TestCase):
    def test_load_dashboard_rows_joins_jobs_scores_and_status(self):
        with tempfile.TemporaryDirectory() as temp:
            store = JobStore(Path(temp) / "jobs.sqlite3")
            store.save_jobs([
                Job(
                    company="Acme", title="Junior Python Developer", location="Dubai, UAE",
                    application_url="https://jobs.example.test/apply/1",
                    job_url="https://jobs.example.test/job/1", description="Python role",
                    posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
                    source="greenhouse", application_url_verified=True,
                ),
                Job(
                    company="Beta", title="Junior Data Analyst", location="Sharjah, UAE",
                    application_url="https://jobs.example.test/apply/2",
                    job_url="https://jobs.example.test/job/2", description="SQL role",
                    posted_at=datetime(2026, 11, 24, tzinfo=timezone.utc),
                    source="ashby", application_url_verified=True,
                ),
            ])
            store.save_analysis(1, {"match_score": 91, "matches": ["Python"], "gaps": [], "summary": "Strong", "priority_recent": True})
            store.save_analysis(2, {"match_score": 68, "matches": ["SQL"], "gaps": [], "summary": "Fair", "priority_recent": False})
            store.save_cover_letter(1, "Dear Acme")
            store.create_application_record(1, "ready_for_review")
            store.record_approval(2, "manual")

            rows = load_dashboard_rows(store)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["company"], "Acme")
            self.assertEqual(rows[0]["match_score"], 91)
            self.assertEqual(rows[0]["application_status"], "ready_for_review")
            self.assertEqual(rows[0]["cover_letter"], "Dear Acme")
            self.assertEqual(rows[1]["application_status"], None)
            self.assertTrue(rows[1]["approved"])


    def test_priority_experience_and_age_are_derived_from_posting_data(self):
        with tempfile.TemporaryDirectory() as temp:
            store = JobStore(Path(temp) / "jobs.sqlite3")
            store.save_jobs([
                Job(
                    company="Acme", title="Junior Python Developer", location="Dubai, UAE",
                    application_url="https://jobs.example.test/apply/10",
                    job_url="https://jobs.example.test/job/10", description="1 year experience preferred",
                    posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
                    source="greenhouse", application_url_verified=True,
                ),
                Job(
                    company="Beta", title="Data Analyst - Intern", location="Sharjah, UAE",
                    application_url="https://jobs.example.test/apply/11",
                    job_url="https://jobs.example.test/job/11", description="Graduate SQL role",
                    posted_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
                    source="ashby", application_url_verified=True,
                ),
            ])
            # A stale flag from an earlier 7-day analysis must be ignored.
            store.save_analysis(1, {"match_score": 60, "priority_recent": False})
            store.save_analysis(2, {"match_score": 90, "priority_recent": True})

            rows = load_dashboard_rows(store, now=datetime(2026, 11, 26, tzinfo=timezone.utc))
            self.assertTrue(rows[0]["priority_recent"])
            self.assertFalse(rows[1]["priority_recent"])
            self.assertEqual(rows[0]["days_since_posting"], 1)
            self.assertEqual(rows[1]["days_since_posting"], 25)
            self.assertEqual(rows[0]["experience_category"], "1 year")
            self.assertIn("1 year", rows[0]["experience_requirement"])
            self.assertEqual(rows[1]["experience_category"], "Internship")


if __name__ == "__main__":
    unittest.main()
