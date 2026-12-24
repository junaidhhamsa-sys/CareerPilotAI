import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from careerpilot.dashboard import load_dashboard_rows, load_dashboard_summary
from careerpilot.discovery import Job
from careerpilot.manual import build_manual_job, import_manual_jobs, parse_alert_text
from careerpilot.refresh import refresh_jobs
from careerpilot.storage import JobStore


NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def _job(title="Junior Python Developer", url="https://jobs.example.test/apply/1", **overrides):
    values = dict(
        company="Acme", title=title, location="Dubai, UAE",
        application_url=url, job_url=url, description="Graduate Python role.",
        posted_at=NOW - timedelta(days=2), source="greenhouse",
        application_url_verified=True,
    )
    values.update(overrides)
    return Job(**values)


class SourceSettingsTests(unittest.TestCase):
    def test_source_settings_are_persisted_without_touching_config(self):
        with tempfile.TemporaryDirectory() as temp:
            store = JobStore(Path(temp) / "jobs.sqlite3")
            store.upsert_sources([
                {"name": "A board", "type": "greenhouse", "company": "A", "category": "company",
                 "mode": "automatic", "url": "", "verified_at": "2026-11-28", "notes": ""},
                {"name": "LinkedIn Jobs", "type": "manual", "category": "portal",
                 "mode": "manual", "url": "https://www.linkedin.com/jobs/"},
            ])
            self.assertEqual(len(store.list_sources()), 2)
            self.assertTrue(store.get_source("A board")["enabled"])
            store.set_source_enabled("A board", False)
            self.assertFalse(store.get_source("A board")["enabled"])
            self.assertTrue(store.get_source("LinkedIn Jobs")["enabled"])

    def test_source_runs_record_success_and_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            store = JobStore(Path(temp) / "jobs.sqlite3")
            store.record_source_runs({
                "good": {"fetched": 4, "eligible": 1, "verified": 1, "status": "ok", "error": None},
                "bad": {"fetched": 0, "eligible": 0, "verified": 0, "status": "error", "error": "offline"},
            })
            runs = store.list_source_runs()
            self.assertEqual(len(runs), 2)
            bad = next(row for row in runs if row["name"] == "bad")
            self.assertEqual(bad["status"], "error")
            self.assertIn("offline", bad["error"])

    def test_same_application_url_with_tracking_params_is_stored_once(self):
        with tempfile.TemporaryDirectory() as temp:
            store = JobStore(Path(temp) / "jobs.sqlite3")
            first = _job(url="https://jobs.example.test/apply/7?utm_source=portal")
            second = _job(title="Junior Python Developer II", url="https://jobs.example.test/apply/7")
            self.assertEqual(store.save_jobs([first]), 1)
            self.assertEqual(store.save_jobs([second]), 0)
            self.assertEqual(len(store.list_jobs()), 1)


class ManualImportTests(unittest.TestCase):
    def test_manual_job_keeps_only_supplied_details(self):
        job = build_manual_job({
            "url": "https://example.com/jobs/12", "company": "Example",
            "title": "Junior Data Analyst", "location": "Abu Dhabi, UAE",
            "posted_at": "2026-11-26",
        })
        self.assertEqual(job.source, "manual")
        self.assertEqual(job.description, "")
        self.assertEqual(job.posted_at.isoformat(), "2026-11-26T00:00:00+00:00")
        self.assertFalse(job.application_url_verified)

    def test_manual_import_rejects_unsafe_or_senior_links(self):
        with self.assertRaises(ValueError):
            build_manual_job({"url": "javascript:alert(1)", "company": "X",
                              "title": "Junior Role", "location": "Dubai"})
        with tempfile.TemporaryDirectory() as temp:
            store = JobStore(Path(temp) / "jobs.sqlite3")
            result = import_manual_jobs(store, [{
                "url": "https://example.com/jobs/99", "company": "X",
                "title": "Senior AI Engineer", "location": "Dubai, UAE",
                "description": "Graduate role.",
            }], verify=False)
            self.assertEqual(result["imported"], 0)
            self.assertTrue(result["skipped"])

    def test_import_manual_jobs_verifies_links_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as temp:
            store = JobStore(Path(temp) / "jobs.sqlite3")
            record = {"url": "https://example.com/jobs/5", "company": "Example",
                      "title": "Graduate Cloud Engineer", "location": "Dubai, UAE",
                      "description": "Graduate role with Python."}
            with patch("careerpilot.manual.verify_application_url", return_value=True):
                result = import_manual_jobs(store, [record, record], now=NOW)
            self.assertEqual(result["imported"], 1)
            self.assertTrue(store.list_jobs()[0]["application_url_verified"])

    def test_job_alert_text_is_parsed_into_records(self):
        text = """Title: Junior AI Engineer
Company: Example
Location: Dubai, UAE
Posted: 2026-11-27
URL: https://example.com/jobs/ai-1
Description: Graduate Python and machine learning role.

Title: Data Analyst Intern
Company: Example Two
Location: Sharjah, UAE
URL: https://example.com/jobs/da-2
"""
        records = parse_alert_text(text)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["title"], "Junior AI Engineer")
        self.assertEqual(records[0]["posted_at"], "2026-11-27")
        self.assertEqual(records[1]["url"], "https://example.com/jobs/da-2")


class DashboardSummaryTests(unittest.TestCase):
    def test_summary_counts_sources_jobs_and_todays_discoveries(self):
        with tempfile.TemporaryDirectory() as temp:
            store = JobStore(Path(temp) / "jobs.sqlite3")
            store.save_jobs([
                _job(),
                _job(title="Junior Cloud Engineer", url="https://jobs.example.test/apply/2",
                     posted_at=NOW - timedelta(days=20)),
            ])
            store.save_analysis(1, {"match_score": 82})
            store.save_analysis(2, {"match_score": 40})
            with store._connection() as connection:
                connection.execute("UPDATE jobs SET discovered_at = ?", (NOW.isoformat(),))
            store.upsert_sources([
                {"name": "A", "type": "greenhouse", "enabled": True},
                {"name": "B", "type": "manual", "enabled": True},
            ])
            store.record_source_runs({
                "A": {"status": "ok", "error": None, "fetched": 2, "eligible": 1, "verified": 1},
                "B": {"status": "manual", "error": None, "fetched": 0, "eligible": 0, "verified": 0},
            })
            summary = load_dashboard_summary(store, now=NOW, state={"eligible_jobs": 3})
            self.assertEqual(summary["total_sources"], 2)
            self.assertEqual(summary["manual_sources"], 1)
            self.assertEqual(summary["active_sources"], 1)
            self.assertEqual(summary["failed_sources"], 0)
            self.assertEqual(summary["total_jobs"], 2)
            self.assertEqual(summary["jobs_15_days"], 1)
            self.assertEqual(summary["high_match_jobs"], 1)
            self.assertEqual(summary["discovered_today"], 2)
            self.assertEqual(summary["last_run_eligible_jobs"], 3)
            self.assertEqual(len(load_dashboard_rows(store)), 2)


class RefreshSummaryTests(unittest.TestCase):
    def test_refresh_reports_source_and_job_metrics(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "sources.json"
            config.write_text(json.dumps({"sources": [
                {"name": "board", "type": "greenhouse", "board": "board", "company": "Acme"},
                {"name": "portal", "type": "manual", "url": "https://example.test/jobs"},
            ], "max_age_days": 30}), encoding="utf-8")
            cv = root / "cv.txt"
            cv.write_text("Python, SQL", encoding="utf-8")
            stats = {
                "board": {"fetched": 2, "eligible": 1, "verified": 1, "status": "ok", "error": None},
                "portal": {"fetched": 0, "eligible": 0, "verified": 0, "status": "manual", "error": None},
            }
            with patch("careerpilot.refresh.discover_jobs", return_value=([replace(_job(), posted_at=datetime.now(timezone.utc) - timedelta(days=2))], [])) as discover:
                with patch("careerpilot.refresh.score_new_jobs", return_value=0):
                    result = refresh_jobs(config, root / "jobs.sqlite3", cv, source_stats=stats)
            self.assertEqual(result["sources_configured"], 2)
            self.assertEqual(result["sources_enabled"], 2)
            self.assertEqual(result["sources_manual"], 1)
            self.assertEqual(result["sources_active"], 1)
            self.assertEqual(result["sources_failed"], 0)
            self.assertEqual(result["jobs_15_days"], 1)
            self.assertEqual(result["applications_submitted"], 0)
            searched = discover.call_args.args[0]
            self.assertEqual(len(searched), 1)
            self.assertEqual(searched[0]["name"], "board")
            store = JobStore(root / "jobs.sqlite3")
            self.assertEqual(store.get_source("portal")["enabled"], True)

    def test_disabled_source_setting_is_applied_and_progress_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "sources.json"
            config.write_text(json.dumps({"sources": [
                {"name": "board", "type": "greenhouse", "board": "board", "company": "Acme"},
            ], "max_age_days": 30}), encoding="utf-8")
            store = JobStore(root / "jobs.sqlite3")
            store.upsert_sources([{"name": "board", "type": "greenhouse", "enabled": False}])
            updates = []
            with patch("careerpilot.refresh.discover_jobs", return_value=([], [])) as discover:
                result = refresh_jobs(config, root / "jobs.sqlite3", progress_callback=updates.append)
            self.assertEqual(result["sources_enabled"], 0)
            self.assertEqual(discover.call_args.args[0], [])
            self.assertEqual(updates[-1]["fraction"], 1.0)


if __name__ == "__main__":
    unittest.main()
