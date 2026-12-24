import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from careerpilot.discovery import Job
from careerpilot.refresh import refresh_jobs
from careerpilot.storage import JobStore


class RefreshTests(unittest.TestCase):
    def test_refresh_discovers_stores_scores_and_never_submits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "sources.json"
            config.write_text(json.dumps({"sources": [], "max_age_days": 30}), encoding="utf-8")
            cv = root / "cv.txt"
            cv.write_text("Python, SQL", encoding="utf-8")
            job = Job(
                company="Bayut | dubizzle", title="Data Analyst - Intern",
                location="Dubai, United Arab Emirates",
                application_url="https://apply.workable.com/bayutdubizzle/j/7FDAFEBBEE/apply",
                job_url="https://apply.workable.com/bayutdubizzle/j/7FDAFEBBEE",
                description="Graduate SQL role",
                posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
                source="workable", application_url_verified=True,
            )
            with patch("careerpilot.refresh.discover_jobs", return_value=([job], ["one source failed"])):
                with patch("careerpilot.refresh.score_new_jobs", return_value=1) as scored:
                    result = refresh_jobs(config, root / "jobs.sqlite3", cv)

            self.assertEqual(result["eligible_jobs"], 1)
            self.assertEqual(result["new_jobs"], 1)
            self.assertEqual(result["expired_removed"], 0)
            self.assertEqual(result["scored"], 1)
            self.assertEqual(result["errors"], ["one source failed"])
            self.assertEqual(result["applications_submitted"], 0)
            scored.assert_called_once()
            store = JobStore(root / "jobs.sqlite3")
            self.assertEqual(len(store.list_jobs()), 1)
            self.assertIsNone(store.application_status(1))
            state = json.loads((root / "last_refresh.json").read_text(encoding="utf-8"))
            self.assertTrue(state["refreshed_at"])
            self.assertEqual(state["source_counts"], {"workable": 1})
            self.assertEqual(state["errors"], ["one source failed"])
            self.assertEqual(state["applications_submitted"], 0)

    def test_refresh_uses_configured_fifteen_day_priority_window(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "sources.json"
            config.write_text(
                json.dumps({"sources": [], "max_age_days": 30, "priority_age_days": 15}),
                encoding="utf-8",
            )
            cv = root / "cv.txt"
            cv.write_text("Python, SQL", encoding="utf-8")
            with patch("careerpilot.refresh.discover_jobs", return_value=([], [])):
                with patch("careerpilot.refresh.score_new_jobs", return_value=0) as scored:
                    refresh_jobs(config, root / "jobs.sqlite3", cv)
            self.assertEqual(scored.call_args.kwargs["priority_window_days"], 15)


if __name__ == "__main__":
    unittest.main()
