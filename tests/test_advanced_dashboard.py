"""Advanced dashboard regression coverage using only temporary databases."""

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from careerpilot import dashboard
from careerpilot.discovery import Job
from careerpilot.storage import JobStore

APP_PATH = Path(__file__).resolve().parents[1] / "dashboard" / "streamlit_app.py"


def seed(store, title, *, days=3, number=1, verified=True, employment="Full-time"):
    url = f"https://jobs.example.test/{number}"
    store.save_jobs([Job(
        company="Example", title=title, location="Dubai, UAE", application_url=url,
        job_url=url, description="1 year of experience with Python",
        posted_at=datetime.now(timezone.utc) - timedelta(days=days) if days is not None else None,
        source="example", application_url_verified=verified, employment_type=employment,
    )])
    return next(job["id"] for job in store.list_jobs() if job["title"] == title)


class DashboardMetadataTests(unittest.TestCase):
    def test_legacy_verification_and_employment_are_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "jobs.sqlite3")
            seed(store, "Legacy job")
            row, = dashboard.load_dashboard_rows(store)
        self.assertEqual(row.get("employment_type"), "Full-time")
        self.assertEqual(row.get("verification_status"), "verified")
        self.assertEqual(row.get("eligibility"), "")
        self.assertFalse(row.get("saved"))

    def test_dashboard_summary_uses_aggregate_refresh_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "jobs.sqlite3")
            seed(store, "Verified job")
            seed(store, "Undated job", days=None, number=2, verified=False)
            summary = dashboard.load_dashboard_summary(store, state={
                "raw_records": 42, "rejections": {"outside_uae": 5, "duplicate": 2},
            })
        self.assertEqual(summary.get("raw_records"), 42)
        self.assertEqual(summary.get("rejections"), {"outside_uae": 5, "duplicate": 2})
        self.assertEqual(summary.get("unknown_date_jobs"), 1)
        self.assertEqual(summary.get("verified_jobs"), 1)


class AdvancedStreamlitTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = JobStore(self.root / "jobs.sqlite3")
        self.enterContext(patch.dict(os.environ, {"CAREEPILOT_DB": str(self.store.path)}))

    def app(self):
        from streamlit.testing.v1 import AppTest

        return AppTest.from_file(str(APP_PATH)).run()

    def widget(self, widgets, label):
        self.assertIn(label, [widget.label for widget in widgets])
        return next(widget for widget in widgets if widget.label == label)

    def test_recovers_cached_refresh_without_scoring_export(self):
        from careerpilot import refresh

        seed(self.store, "Scorable vacancy")
        original = refresh.score_stored_jobs
        del refresh.score_stored_jobs
        try:
            app = self.app()
            self.assertEqual([exc.value for exc in app.exception], [])
            self.assertFalse(self.widget(app.button, "Score Stored Jobs Locally").disabled)
        finally:
            refresh.score_stored_jobs = original

    def visible_titles(self, app):
        self.assertEqual([exc.value for exc in app.exception], [])
        return list(app.dataframe[-1].value["Title"])

    def test_posting_windows_and_verification_can_be_combined(self):
        seed(self.store, "Recent verified")
        seed(self.store, "Recent unverified", number=2, verified=False)
        seed(self.store, "Older verified", days=18, number=3)
        seed(self.store, "Undated verified", days=None, number=4)
        seed(self.store, "Mid-window verified", days=10, number=5)
        app = self.app()
        self.widget(app.selectbox, "Posting date").set_value("Last 7 days").run()
        self.widget(app.multiselect, "Verification status").set_value(["verified"]).run()
        self.assertEqual(self.visible_titles(app), ["Recent verified"])
        self.widget(app.selectbox, "Posting date").set_value("Last 15 days").run()
        self.assertEqual(set(self.visible_titles(app)), {"Recent verified", "Mid-window verified"})
        self.widget(app.selectbox, "Posting date").set_value("Last 30 days").run()
        self.assertEqual(set(self.visible_titles(app)), {"Recent verified", "Mid-window verified", "Older verified"})
        self.widget(app.selectbox, "Posting date").set_value("Unknown date").run()
        self.assertEqual(self.visible_titles(app), ["Undated verified"])

    def test_eligibility_and_role_sections_are_discoverable(self):
        for number, (grade, title, category) in enumerate([
            ("A", "Machine Learning Intern", "AI"),
            ("B", "Data Analyst", "Data"),
            ("C", "Software Developer", "Software"),
        ], start=1):
            job_id = seed(self.store, title, number=number)
            self.store.update_job_details(job_id, category=category, eligibility=grade, experience="")
        app = self.app()
        for section, title in [
            ("Highly Eligible", "Machine Learning Intern"),
            ("Eligibility Review", "Data Analyst"),
            ("Stretch Opportunities", "Software Developer"),
            ("Data Science and Analytics", "Data Analyst"),
        ]:
            self.widget(app.selectbox, "Dashboard section").set_value(section).run()
            self.assertEqual(self.visible_titles(app), [title])

    def test_history_is_read_only_and_excludes_jobs_without_records(self):
        job_id = seed(self.store, "Prepared vacancy")
        seed(self.store, "Unstarted vacancy", number=2)
        self.store.create_application_record(job_id, "ready_for_review")
        self.store.save_cover_letter(job_id, "PRIVATE COVER LETTER")
        self.store.save_form_draft(job_id, {"fields": {"email": "PRIVATE FORM FIELD"}})
        app = self.app()
        self.widget(app.selectbox, "Dashboard section").set_value("Application History").run()
        self.assertEqual(self.visible_titles(app), ["Prepared vacancy"])
        self.assertEqual(list(app.dataframe[-1].value["Status"]), ["Ready to Apply"])
        self.assertNotIn("PRIVATE COVER LETTER", [item.value for item in app.text])
        self.assertFalse(app.json)
        self.assertEqual(self.store.application_status(job_id), "ready_for_review")

    def test_discovery_diagnostics_shows_rejections_when_there_are_no_jobs(self):
        (self.root / "last_refresh.json").write_text(json.dumps({
            "raw_records": 10, "rejections": {"location_mismatch": 9},
            "source_stats": {"Public board": {"status": "ok", "raw_records": 10, "eligible": 1}},
        }))
        app = self.app()
        self.widget(app.selectbox, "Dashboard section").set_value("Discovery Diagnostics").run()
        self.assertEqual([exc.value for exc in app.exception], [])
        self.assertEqual(self.widget(app.metric, "Raw records on last run").value, "10")
        self.assertEqual(app.dataframe[0].value.to_dict("records"), [{"Reason": "location mismatch", "Records": 9}])
        self.assertEqual(list(app.dataframe[1].value["Source"]), ["Public board"])

    def test_saved_toggle_persists_through_the_saved_jobs_view(self):
        job_id = seed(self.store, "Bookmark this job")
        seed(self.store, "Do not bookmark", number=2)
        app = self.app()
        app.button(key=f"save-job-{job_id}").click().run()
        self.assertTrue(self.store.get_job(job_id)["saved"])
        self.widget(app.selectbox, "Dashboard section").set_value("Saved Jobs").run()
        self.assertEqual(self.visible_titles(app), ["Bookmark this job"])
        app.button(key=f"save-job-{job_id}").click().run()
        self.assertEqual([exc.value for exc in app.exception], [])
        self.assertFalse(self.store.get_job(job_id)["saved"])
        self.assertEqual(self.widget(app.metric, "Showing").value, "0")
        self.assertIsNone(self.store.application_status(job_id))

    def test_category_eligibility_employment_and_job_skills_are_filterable(self):
        for number, (grade, category, employment) in enumerate([
            ("A", "Data", "Full-time"), ("A", "Data", "Internship"),
            ("B", "Data", "Full-time"), ("A", "AI", "Full-time"),
            ("C", "AI", "Full-time"),
        ], start=1):
            job_id = seed(self.store, f"Vacancy {number}", number=number, employment=employment)
            with closing(sqlite3.connect(self.store.path)) as connection, connection:
                connection.execute(
                    "UPDATE jobs SET eligibility = ?, category = ?, required_skills = ? WHERE id = ?",
                    (grade, category, json.dumps(["Python"]), job_id),
                )
        app = self.app()
        self.widget(app.multiselect, "Eligibility").set_value(["A"]).run()
        self.widget(app.multiselect, "Job category").set_value(["Data"]).run()
        self.widget(app.multiselect, "Employment type").set_value(["Full-time"]).run()
        self.widget(app.text_input, "Search title, company, or skill").set_value("python").run()
        self.assertEqual(self.visible_titles(app), ["Vacancy 1"])

    def test_scoring_uses_a_separate_button_and_does_not_discover(self):
        seed(self.store, "Scorable vacancy")
        with patch("careerpilot.refresh.score_stored_jobs", return_value=1) as score, \
             patch("careerpilot.refresh.refresh_jobs") as refresh:
            app = self.app()
            self.widget(app.button, "Score Stored Jobs Locally").click().run()
        self.assertEqual([exc.value for exc in app.exception], [])
        refresh.assert_not_called()
        score.assert_called_once()
        self.assertEqual(score.call_args.args[0], self.store.path)
        self.assertEqual(score.call_args.kwargs["limit"], 10)
        self.assertIn("Scored 1 stored job(s) locally.", [item.value for item in app.success])

    def test_refresh_does_not_request_inline_scoring(self):
        outcome = {"eligible_jobs": 0, "new_jobs": 0, "expired_removed": 0}
        with patch("careerpilot.refresh.score_stored_jobs") as score, \
             patch("careerpilot.refresh.refresh_jobs", return_value=outcome) as refresh:
            app = self.app()
            self.assertEqual(app.sidebar.button[0].label, "Refresh Jobs")
            app.sidebar.button[0].click().run()
        self.assertEqual([exc.value for exc in app.exception], [])
        score.assert_not_called()
        refresh.assert_called_once()
        self.assertEqual(refresh.call_args.args[1:], (self.store.path,))

    def test_priority_and_high_match_views_use_distinct_criteria(self):
        seed(self.store, "Priority vacancy", days=5)
        match_id = seed(self.store, "High-match vacancy", days=20, number=2)
        self.store.save_analysis(match_id, {"match_score": 70})
        app = self.app()
        self.widget(app.selectbox, "Dashboard section").set_value("Priority Jobs").run()
        self.assertEqual(self.visible_titles(app), ["Priority vacancy"])
        self.widget(app.selectbox, "Dashboard section").set_value("High-match Jobs").run()
        self.assertEqual(self.visible_titles(app), ["High-match vacancy"])

    def test_discovery_overview_shows_seven_and_thirty_day_counts(self):
        seed(self.store, "New role")
        seed(self.store, "Older role", days=20, number=2)
        app = self.app()
        self.assertEqual(self.widget(app.metric, "Jobs posted within 7 days").value, "1")
        self.assertEqual(self.widget(app.metric, "Jobs posted within 30 days").value, "2")
