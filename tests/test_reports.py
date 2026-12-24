import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from careerpilot.discovery import Job
from careerpilot.reports import DailyReport
from careerpilot.storage import JobStore


class DailyReportTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.store = JobStore(self.root / "jobs.sqlite3")
        self.store.save_jobs([
            Job(
                company="Acme",
                title="Junior AI Engineer",
                location="Dubai, UAE",
                application_url="https://jobs.example.test/apply/1",
                job_url="https://jobs.example.test/job/1",
                description="Graduate AI role",
                posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
                source="greenhouse",
                application_url_verified=True,
            ),
            Job(
                company="Beta",
                title="Entry Level Data Analyst",
                location="Abu Dhabi, UAE",
                application_url="https://jobs.example.test/apply/2",
                job_url="https://jobs.example.test/job/2",
                description="Graduate analyst role",
                posted_at=datetime(2026, 11, 10, tzinfo=timezone.utc),
                source="lever",
                application_url_verified=True,
            ),
        ])
        jobs = self.store.list_jobs()
        self.store.save_analysis(jobs[0]["id"], {
            "match_score": 90, "matches": ["Python"], "gaps": [],
            "summary": "Strong fit", "priority_recent": True,
        })
        self.store.save_analysis(jobs[1]["id"], {
            "match_score": 70, "matches": ["SQL"], "gaps": [],
            "summary": "Reasonable fit", "priority_recent": False,
        })
        self.store.create_application_record(jobs[0]["id"], "ready_for_review")
        self.store.record_approval(jobs[0]["id"], "manual-approval")
        self.report = DailyReport(self.store, self.root / "reports")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_report_includes_counts_and_zero_submissions(self):
        path = self.report.generate(report_date=date(2026, 11, 26))
        text = path.read_text(encoding="utf-8")
        self.assertIn("2026-11-26", text)
        self.assertIn("Discovered jobs: 2", text)
        self.assertIn("Priority jobs (last 15 days): 1", text)
        self.assertIn("Applications submitted: 0", text)
        self.assertIn("Approved: 1", text)

    def test_report_ranks_jobs_by_match_score(self):
        text = self.report.generate(report_date=date(2026, 11, 26)).read_text(encoding="utf-8")
        self.assertLess(text.index("Junior AI Engineer"), text.index("Entry Level Data Analyst"))


    def test_report_includes_source_metrics_when_state_is_available(self):
        import json
        state_path = self.root / "last_refresh.json"
        state_path.write_text(json.dumps({
            "sources_configured": 93, "sources_active": 25, "sources_failed": 0,
            "sources_manual": 68, "high_match_jobs": 1,
            "source_counts": {"Board A": 2, "Board B": 0},
        }), encoding="utf-8")
        report = DailyReport(self.store, self.root / "reports", state_path=state_path)
        text = report.generate(report_date=date(2026, 11, 26)).read_text(encoding="utf-8")
        self.assertIn("Sources configured: 93", text)
        self.assertIn("Active sources: 25", text)
        self.assertIn("Manual-only sources: 68", text)
        self.assertIn("High-match jobs: 1", text)
        self.assertIn("Board A: 2", text)


if __name__ == "__main__":
    unittest.main()
