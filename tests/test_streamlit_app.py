"""Streamlit dashboard smoke tests using Streamlit's AppTest harness."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from careerpilot.discovery import Job
from careerpilot.storage import JobStore

APP_PATH = Path(__file__).resolve().parents[1] / "dashboard" / "streamlit_app.py"


class StreamlitDashboardTests(unittest.TestCase):
    def _seed(self, root: Path) -> JobStore:
        store = JobStore(root / "jobs.sqlite3")
        store.save_jobs([Job(
            company="Acme",
            title="Junior Python Developer",
            location="Dubai, UAE",
            application_url="https://jobs.example.test/apply/1",
            job_url="https://jobs.example.test/job/1",
            description="1 year experience preferred",
            posted_at=datetime.now(timezone.utc) - timedelta(days=3),
            source="greenhouse",
            application_url_verified=True,
        )])
        store.save_analysis(1, {
            "match_score": 72,
            "matches": ["Python"],
            "gaps": [],
            "summary": "Good fit",
            "score_criteria": "Scoring criteria: verified Python skill.",
        })
        store.upsert_sources([
            {"name": "Careers board", "type": "greenhouse", "company": "Acme",
             "category": "company", "mode": "automatic", "enabled": True},
            {"name": "LinkedIn Jobs", "type": "manual", "category": "portal",
             "mode": "manual", "url": "https://www.linkedin.com/jobs/", "enabled": True},
        ])
        (root / "last_refresh.json").write_text(json.dumps({
            "refreshed_at": "2026-11-27T08:00:00+00:00",
            "source_counts": {"Workable": 1},
            "errors": ["one source failed"],
            "applications_submitted": 0,
            "sources_configured": 2,
            "eligible_jobs": 1,
        }), encoding="utf-8")
        return store

    def test_dashboard_renders_filters_status_and_links(self):
        from streamlit.testing.v1 import AppTest

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._seed(root)
            with patch.dict(os.environ, {"CAREEPILOT_DB": str(root / "jobs.sqlite3")}):
                app = AppTest.from_file(str(APP_PATH), default_timeout=60).run()
            self.assertEqual([str(exc.value) for exc in app.exception], [])
            self.assertIn(
                "Priority jobs only (last 15 days)",
                [widget.label for widget in app.checkbox],
            )
            self.assertIn("Experience requirement", [widget.label for widget in app.multiselect])
            self.assertIn("Refresh Jobs", [button.label for button in app.button])
            captions = [caption.value for caption in app.caption]
            self.assertTrue(any("Last refreshed:" in text for text in captions))
            self.assertTrue(any("one source failed" in text for text in captions))
            self.assertEqual(len(app.dataframe), 2)
            self.assertGreaterEqual(len(app.metric), 12)

    def test_dashboard_shows_source_metrics_filters_and_management(self):
        from streamlit.testing.v1 import AppTest

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._seed(root)
            with patch.dict(os.environ, {"CAREEPILOT_DB": str(root / "jobs.sqlite3")}):
                app = AppTest.from_file(str(APP_PATH), default_timeout=60).run()
            self.assertEqual([str(exc.value) for exc in app.exception], [])
            metric_labels = [metric.label for metric in app.metric]
            for expected in (
                "Total sources configured", "Active sources", "Failed sources",
                "Total jobs discovered", "New jobs today", "Jobs posted within 15 days",
            ):
                self.assertIn(expected, metric_labels)
            self.assertTrue(any(label.startswith("High-match jobs") for label in metric_labels))
            multiselects = [widget.label for widget in app.multiselect]
            self.assertIn("Company", multiselects)
            self.assertIn("Job portal", multiselects)
            self.assertIn("Experience requirement", multiselects)
            checkbox_labels = [widget.label for widget in app.checkbox]
            self.assertIn("Careers board", checkbox_labels)
            self.assertIn("LinkedIn Jobs", checkbox_labels)
            self.assertIn("Manual application URL", [item.label for item in app.text_input])

    def test_manual_import_saves_a_verified_link(self):
        from streamlit.testing.v1 import AppTest

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._seed(root)
            with patch.dict(os.environ, {"CAREEPILOT_DB": str(root / "jobs.sqlite3")}):
                with patch("careerpilot.manual.verify_application_url", return_value=True):
                    app = AppTest.from_file(str(APP_PATH), default_timeout=60).run()
                    inputs = {item.label: item for item in app.text_input}
                    inputs["Manual application URL"].set_value("https://example.com/jobs/21").run()
                    inputs = {item.label: item for item in app.text_input}
                    inputs["Company"].set_value("Example").run()
                    inputs = {item.label: item for item in app.text_input}
                    inputs["Job title"].set_value("Graduate Python Developer").run()
                    inputs = {item.label: item for item in app.text_input}
                    inputs["Location"].set_value("Dubai, UAE").run()
                    buttons = [button.label for button in app.button]
                    self.assertIn("Import job link", buttons)
                    app.button[buttons.index("Import job link")].click().run()
            self.assertEqual([str(exc.value) for exc in app.exception], [])
            self.assertEqual(len(JobStore(root / "jobs.sqlite3").list_jobs()), 2)

    def test_refresh_button_invokes_local_refresh(self):
        from streamlit.testing.v1 import AppTest

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._seed(root)
            outcome = {
                "eligible_jobs": 2, "new_jobs": 1, "expired_removed": 0, "scored": 1,
                "errors": [], "source_counts": {"Workable": 2},
                "refreshed_at": "2026-11-27T09:00:00+00:00", "applications_submitted": 0,
            }
            with patch.dict(os.environ, {"CAREEPILOT_DB": str(root / "jobs.sqlite3")}):
                with patch("careerpilot.refresh.refresh_jobs", return_value=outcome) as mocked:
                    app = AppTest.from_file(str(APP_PATH), default_timeout=60).run()
                    buttons = [button.label for button in app.button]
                    app.button[buttons.index("Refresh Jobs")].click().run()
            mocked.assert_called_once()
            self.assertEqual([str(exc.value) for exc in app.exception], [])


    def test_dashboard_recovers_from_a_stale_cached_dashboard_module(self):
        import builtins
        from streamlit.testing.v1 import AppTest

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._seed(root)
            real_import = builtins.__import__
            attempts = {"count": 0}

            def flaky_import(name, globals=None, locals=None, fromlist=(), level=0):
                if (
                    name == "careerpilot.dashboard"
                    and "load_dashboard_summary" in (fromlist or ())
                ):
                    attempts["count"] += 1
                    if attempts["count"] == 1:
                        raise ImportError("simulated stale module without load_dashboard_summary")
                return real_import(name, globals, locals, fromlist, level)

            with patch.dict(os.environ, {"CAREEPILOT_DB": str(root / "jobs.sqlite3")}):
                with patch("builtins.__import__", side_effect=flaky_import):
                    app = AppTest.from_file(str(APP_PATH), default_timeout=60).run()
            self.assertGreaterEqual(attempts["count"], 2)
            self.assertEqual([str(exc.value) for exc in app.exception], [])
            self.assertTrue(any(metric.label == "Total sources configured" for metric in app.metric))


if __name__ == "__main__":
    unittest.main()
