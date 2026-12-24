import unittest
from datetime import datetime, timezone

from careerpilot.analysis import PRIORITY_WINDOW_DAYS, JobAnalyzer


class FakeAnalyzerClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def analyze(self, cv_text: str, title: str, location: str, description: str = ""):
        self.calls.append((cv_text, title, location, description))
        return self.result


class JobAnalyzerTests(unittest.TestCase):
    def test_normalizes_model_analysis_fields(self):
        client = FakeAnalyzerClient({
            "match_score": 82,
            "matches": ["Python", "SQL"],
            "gaps": ["no cloud experience"],
            "summary": "Good fit",
        })
        result = JobAnalyzer(client).analyze_job(
            "CV text",
            {
                "company": "Acme",
                "title": "Junior Data Analyst",
                "location": "Dubai, UAE",
                "description": "SQL role with cloud",
            },
        )
        self.assertEqual(result["match_score"], 82)
        self.assertEqual(result["matches"], ["Python", "SQL"])
        self.assertEqual(result["gaps"], ["no cloud experience"])
        self.assertEqual(result["summary"], "Good fit")

    def test_filters_gaps_that_are_actually_present_in_cv(self):
        client = FakeAnalyzerClient({
            "match_score": 80,
            "matches": ["Python"],
            "gaps": ["Experience with FastAPI", "No cloud experience"],
            "summary": "Mostly good",
        })
        result = JobAnalyzer(client).analyze_job(
            "Python, FastAPI, Docker, CI/CD",
            {"title": "Junior AI Engineer", "description": "FastAPI and cloud"},
        )
        self.assertEqual(result["gaps"], ["No cloud experience"])

    def test_keeps_only_unique_job_relevant_gaps(self):
        client = FakeAnalyzerClient({
            "match_score": 70,
            "matches": [],
            "gaps": ["Experience with SQL", "Experience with Agile", "Experience with SQL"],
            "summary": "Okay",
        })
        result = JobAnalyzer(client).analyze_job(
            "Python only",
            {"title": "Junior Data Analyst", "description": "SQL dashboards"},
        )
        self.assertEqual(result["gaps"], ["Experience with SQL"])

    def test_summary_ignores_model_claims_about_filtered_gaps(self):
        client = FakeAnalyzerClient({
            "match_score": 85,
            "matches": ["Python"],
            "gaps": ["Experience with Docker"],
            "summary": "The CV lacks Docker, which is required.",
        })
        result = JobAnalyzer(client).analyze_job(
            "Python, Docker",
            {"title": "Junior AI Engineer", "description": "Python role"},
        )
        self.assertNotIn("lacks Docker", result["summary"])
        self.assertIn("No job-relevant gaps detected", result["summary"])

    def test_filters_gaps_that_quote_cv_text(self):
        client = FakeAnalyzerClient({
            "match_score": 40,
            "matches": ["Python"],
            "gaps": ["AI-powered content processing workflows", "no cloud experience"],
            "summary": "Some fit",
        })
        result = JobAnalyzer(client).analyze_job(
            "Built AI-powered content processing workflows and reports with Python",
            {
                "title": "Junior Data Analyst",
                "description": "Python, content processing workflows and cloud required",
            },
        )
        self.assertEqual(result["gaps"], ["no cloud experience"])

    def test_marks_postings_within_fifteen_days_as_priority(self):
        self.assertEqual(PRIORITY_WINDOW_DAYS, 15)
        client = FakeAnalyzerClient({"match_score": 70, "matches": [], "gaps": [], "summary": "OK"})
        now = datetime(2026, 11, 26, tzinfo=timezone.utc)
        recent = JobAnalyzer(client).analyze_job(
            "CV",
            {"title": "Junior AI Engineer", "posted_at": "2026-11-12T00:00:00+00:00"},
            now=now,
        )
        boundary = JobAnalyzer(client).analyze_job(
            "CV",
            {"title": "Junior AI Engineer", "posted_at": "2026-11-11T00:00:00+00:00"},
            now=now,
        )
        older = JobAnalyzer(client).analyze_job(
            "CV",
            {"title": "Junior AI Engineer", "posted_at": "2026-11-10T00:00:00+00:00"},
            now=now,
        )
        self.assertTrue(recent["priority_recent"])
        self.assertTrue(boundary["priority_recent"])
        self.assertFalse(older["priority_recent"])


class ScoringEvidenceTests(unittest.TestCase):
    def test_inflated_model_score_is_capped_by_verified_skill_overlap(self):
        cv_text = "Python, SQL, Pandas"
        description = "Python, SQL, Pandas, FastAPI, Docker, React.js required"
        client = FakeAnalyzerClient({
            "match_score": 98,
            "matches": ["Python", "SQL", "Kubernetes"],
            "gaps": [],
            "summary": "Excellent fit",
        })
        result = JobAnalyzer(client).analyze_job(
            cv_text,
            {"title": "Junior Data Analyst", "description": description},
        )
        self.assertLess(result["match_score"], 98)
        self.assertTrue(result["score_adjusted"])
        self.assertLessEqual(result["evidence_score"], result["match_score"])
        self.assertIn("Python", result["score_criteria"])
        self.assertIn("verified", result["score_criteria"].casefold())

    def test_score_criteria_explains_full_evidence_without_capping(self):
        cv_text = "Python, SQL"
        description = "Python and SQL required"
        client = FakeAnalyzerClient({
            "match_score": 80, "matches": ["Python", "SQL"], "gaps": [], "summary": "",
        })
        result = JobAnalyzer(client).analyze_job(
            cv_text, {"title": "Junior Data Analyst", "description": description},
        )
        self.assertEqual(result["match_score"], 80)
        self.assertFalse(result["score_adjusted"])
        self.assertIn("criteria", result["score_criteria"].casefold())


if __name__ == "__main__":
    unittest.main()
