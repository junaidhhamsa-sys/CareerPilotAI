import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from careerpilot.discovery import Job
from careerpilot.storage import JobStore
from careerpilot.cli import (
    run_discovery, run_extract, run_import_links, run_list_sources, run_prepare,
    run_prepare_all, run_report, run_verify_sources,
)


class DiscoveryCliTests(unittest.TestCase):
    def test_persists_discovered_results_without_submitting_applications(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "sources.json"
            config.write_text('{"sources": [], "max_age_days": 7}', encoding="utf-8")
            db_path = root / "jobs.sqlite3"
            job = Job(
                company="Example",
                title="Junior Python Developer",
                location="Dubai, UAE",
                application_url="https://jobs.example.test/apply/1",
                job_url="https://jobs.example.test/job/1",
                description="Graduate role",
                posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
                source="lever",
                application_url_verified=True,
            )
            output = io.StringIO()
            with patch("careerpilot.cli.discover_jobs", return_value=([job], [])):
                with redirect_stdout(output):
                    inserted = run_discovery(config, db_path, verify_links=True)
            self.assertEqual(inserted, 1)
            store = JobStore(db_path)
            self.assertEqual(len(store.list_jobs()), 1)
            self.assertEqual(store.application_status(1), None)
            self.assertIn("applications submitted: 0", output.getvalue().lower())

    def test_run_report_writes_daily_markdown(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db_path = root / "jobs.sqlite3"
            store = JobStore(db_path)
            store.save_jobs([Job(
                company="Acme",
                title="Junior AI Engineer",
                location="Dubai, UAE",
                application_url="https://jobs.example.test/apply/1",
                job_url="https://jobs.example.test/job/1",
                description="Graduate AI role",
                posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
                source="greenhouse",
                application_url_verified=True,
            )])
            path = run_report(db_path, root / "reports", report_date=date(2026, 11, 26))
            self.assertEqual(path.name, "2026-11-26.md")
            self.assertIn("Applications submitted: 0", path.read_text(encoding="utf-8"))


    def test_run_prepare_reads_cv_and_calls_workflow(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cv_path = root / "cv.txt"
            cv_path.write_text("Python, SQL", encoding="utf-8")
            fake_assets = {
                "job_id": 1,
                "analysis": {"match_score": 88},
                "cover_letter": "Dear Acme",
                "form_draft": {"enabled": False},
                "application_status": "ready_for_review",
            }
            output = io.StringIO()
            with patch("careerpilot.cli.prepare_job_assets", return_value=fake_assets) as mocked:
                with redirect_stdout(output):
                    result = run_prepare(root / "jobs.sqlite3", 1, cv_path)
            self.assertEqual(result, fake_assets)
            self.assertEqual(mocked.call_args.args[2], "Python, SQL")
            self.assertIn("applications submitted: 0", output.getvalue().lower())


    def test_run_extract_writes_cv_text_and_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pdf_path = root / "cv.pdf"
            pdf_path.write_bytes(b"%PDF-placeholder")
            cv_text = "Alex Sample\nAI Engineer | Sharjah, UAE\nalex@example.com"
            output = io.StringIO()
            with patch("careerpilot.cli.extract_pdf_text", return_value=cv_text):
                with redirect_stdout(output):
                    profile = run_extract(pdf_path, root / "cv.txt", root / "profile.json")
            self.assertEqual(profile["full_name"], "Alex Sample")
            self.assertEqual((root / "cv.txt").read_text(encoding="utf-8"), cv_text)
            self.assertEqual(json.loads((root / "profile.json").read_text(encoding="utf-8"))["email"], "alex@example.com")


    def test_run_prepare_all_scores_and_prepares_from_cv_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cv_path = root / "cv.txt"
            cv_path.write_text("Python, SQL", encoding="utf-8")
            profile_path = root / "profile.json"
            profile_path.write_text(json.dumps({"full_name": "Test User"}), encoding="utf-8")
            fake = {"scored": 3, "prepared": 1, "applications_submitted": 0}
            output = io.StringIO()
            with patch("careerpilot.cli.prepare_suitable_jobs", return_value=fake) as mocked:
                with redirect_stdout(output):
                    result = run_prepare_all(root / "jobs.sqlite3", cv_path, profile_path, min_score=75)
            self.assertEqual(result, fake)
            self.assertEqual(mocked.call_args.kwargs["min_score"], 75)
            self.assertEqual(mocked.call_args.args[2]["full_name"], "Test User")
            self.assertIn("applications submitted: 0", output.getvalue().lower())


    def test_import_links_reads_json_records_without_fabrication(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            links = root / "links.json"
            links.write_text(json.dumps([{
                "url": "https://example.com/jobs/33", "company": "Example",
                "title": "Graduate AI Engineer", "location": "Dubai, UAE",
                "description": "Graduate AI role with Python.",
            }]), encoding="utf-8")
            output = io.StringIO()
            with patch("careerpilot.manual.verify_application_url", return_value=True):
                with redirect_stdout(output):
                    result = run_import_links(root / "jobs.sqlite3", links)
            self.assertEqual(result["imported"], 1)
            self.assertIn("applications submitted: 0", output.getvalue().lower())
            self.assertEqual(len(JobStore(root / "jobs.sqlite3").list_jobs()), 1)

    def test_list_sources_and_verify_sources_report_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "sources.json"
            config.write_text(json.dumps({"sources": [
                {"name": "Board", "type": "greenhouse", "board": "b", "company": "Acme"},
            ]}), encoding="utf-8")
            output = io.StringIO()
            with redirect_stdout(output):
                run_list_sources(config)
            self.assertIn("Board", output.getvalue())
            verification = {"summary": {"configured": 1, "verified": 1, "failed": 0, "manual": 0}, "sources": []}
            output = io.StringIO()
            with patch("careerpilot.cli.verify_sources", return_value=verification):
                with redirect_stdout(output):
                    run_verify_sources(config, root / "verification.json")
            self.assertIn("verified", output.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
