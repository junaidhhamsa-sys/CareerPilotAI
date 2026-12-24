import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from careerpilot.discovery import Job
from careerpilot.storage import JobStore
from careerpilot.workflow import prepare_job_assets, prepare_suitable_jobs, score_new_jobs


class FakeAnalyzer:
    def analyze_job(self, cv_text, job, now=None):
        return {
            "company": job["company"],
            "title": job["title"],
            "location": job["location"],
            "match_score": 85,
            "matches": ["Python"],
            "gaps": [],
            "summary": "Good fit",
            "priority_recent": True,
        }


class FakeWriter:
    def draft(self, cv_text, job, match):
        return f"Dear {job['company']} hiring team"


class FakeFormPreparer:
    def prepare(self, job, profile=None, cover_letter="", application_url=""):
        return {"enabled": False, "fields": {}, "status": "disabled", "reason": "disabled"}


class FakeGate:
    def prepare(self, job_id):
        return True


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = JobStore(Path(self.temp_dir.name) / "jobs.sqlite3")
        self.store.save_jobs([Job(
            company="Acme",
            title="Junior Python Developer",
            location="Dubai, UAE",
            application_url="https://jobs.example.test/apply/1",
            job_url="https://jobs.example.test/job/1",
            description="Graduate Python role",
            posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
            source="greenhouse",
            application_url_verified=True,
        )])
        self.store.save_jobs([Job(
            company="Beta",
            title="Junior Data Analyst",
            location="Dubai, UAE",
            application_url="https://jobs.example.test/apply/2",
            job_url="https://jobs.example.test/job/2",
            description="Graduate SQL role",
            posted_at=datetime(2026, 11, 24, tzinfo=timezone.utc),
            source="ashby",
            application_url_verified=True,
        )])
        self.job_id = 1

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_prepare_job_assets_stores_analysis_letter_and_form_draft(self):
        assets = prepare_job_assets(
            self.store,
            self.job_id,
            "Python, SQL",
            profile={"full_name": "Test User"},
            analyzer=FakeAnalyzer(),
            writer=FakeWriter(),
            form_preparer=FakeFormPreparer(),
            approval_gate=FakeGate(),
        )
        self.assertEqual(assets["analysis"]["match_score"], 85)
        self.assertEqual(assets["cover_letter"], "Dear Acme hiring team")
        self.assertFalse(assets["form_draft"]["enabled"])
        self.assertEqual(self.store.get_analysis(self.job_id)["match_score"], 85)
        self.assertEqual(self.store.get_cover_letter(self.job_id), "Dear Acme hiring team")
        self.assertIsNotNone(self.store.get_form_draft(self.job_id))
        self.assertNotEqual(self.store.application_status(self.job_id), "submitted")

    def test_prepare_suitable_jobs_only_prepares_above_threshold(self):
        class ReviewGate:
            def __init__(self, store):
                self.store = store

            def prepare(self, job_id):
                return self.store.create_application_record(job_id, "ready_for_review")

        class ThresholdAnalyzer:
            def analyze_job(self, cv_text, job, now=None):
                score = 90 if "Python" in job["title"] else 50
                return {
                    "company": job["company"], "title": job["title"], "location": job["location"],
                    "match_score": score, "matches": [], "gaps": [], "summary": "", "priority_recent": True,
                }

        result = prepare_suitable_jobs(
            self.store,
            "Python CV",
            profile={"full_name": "Test User"},
            min_score=70,
            analyzer=ThresholdAnalyzer(),
            writer=FakeWriter(),
            form_preparer=FakeFormPreparer(),
            approval_gate=ReviewGate(self.store),
        )
        self.assertEqual(result["scored"], 2)
        self.assertEqual(result["prepared"], 1)
        self.assertIsNotNone(self.store.get_cover_letter(1))
        self.assertIsNone(self.store.get_cover_letter(2))
        self.assertEqual(self.store.application_status(1), "ready_for_review")
        self.assertIsNone(self.store.application_status(2))

    def test_score_new_jobs_only_scores_unscored_jobs_up_to_limit(self):
        first = score_new_jobs(self.store, "Python CV", analyzer=FakeAnalyzer(), limit=1)
        self.assertEqual(first, 1)
        self.assertEqual(self.store.get_analysis(1)["match_score"], 85)
        self.assertIsNone(self.store.get_analysis(2))
        second = score_new_jobs(self.store, "Python CV", analyzer=FakeAnalyzer(), limit=1)
        self.assertEqual(second, 1)
        self.assertEqual(self.store.get_analysis(2)["match_score"], 85)
        third = score_new_jobs(self.store, "Python CV", analyzer=FakeAnalyzer(), limit=1)
        self.assertEqual(third, 0)


if __name__ == "__main__":
    unittest.main()
