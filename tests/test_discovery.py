import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from careerpilot.discovery import (
    EXPERIENCE_CATEGORIES,
    PRIORITY_AGE_DAYS,
    Job,
    classify_experience,
    days_since_posting,
    discover_jobs,
    extract_experience_requirement,
    is_eligible,
    is_priority_posting,
    parse_arbeitnow_job,
    parse_ashby_job,
    parse_greenhouse_job,
    parse_jobicy_job,
    parse_lever_job,
    parse_workable_job,
    verify_application_url,
)


NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)


class ParseGreenhouseJobTests(unittest.TestCase):
    def test_maps_public_greenhouse_job_to_candidate(self):
        raw = {
            "id": 42,
            "title": "Junior AI Engineer",
            "location": {"name": "Dubai, United Arab Emirates"},
            "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
            "updated_at": "2026-11-24T10:00:00-05:00",
            "content": "Build AI prototypes with Python.",
        }
        job = parse_greenhouse_job(raw, company="Acme")
        self.assertEqual(job.company, "Acme")
        self.assertEqual(job.title, "Junior AI Engineer")
        self.assertEqual(job.location, "Dubai, United Arab Emirates")
        self.assertEqual(job.application_url, raw["absolute_url"])
        self.assertEqual(job.source, "greenhouse")


class ParseLeverJobTests(unittest.TestCase):
    def test_maps_public_lever_posting_to_candidate(self):
        raw = {
            "id": "abc",
            "text": "Python Developer Intern",
            "categories": {"location": "Abu Dhabi, UAE", "team": "Engineering"},
            "hostedUrl": "https://jobs.lever.co/acme/abc",
            "applyUrl": "https://jobs.lever.co/acme/abc/apply",
            "createdAt": 1795600000000,
            "descriptionPlain": "Recent graduates welcome. Python required.",
        }
        job = parse_lever_job(raw, company="Acme")
        self.assertEqual(job.title, "Python Developer Intern")
        self.assertEqual(job.location, "Abu Dhabi, UAE")
        self.assertEqual(job.application_url, raw["applyUrl"])
        self.assertEqual(job.source, "lever")


class EligibilityTests(unittest.TestCase):
    def test_keeps_recent_entry_level_uae_it_role(self):
        job = parse_lever_job(
            {
                "text": "Junior Data Analyst",
                "categories": {"location": "Dubai, UAE"},
                "hostedUrl": "https://jobs.lever.co/acme/1",
                "applyUrl": "https://jobs.lever.co/acme/1/apply",
                "createdAt": 1795600000000,
                "descriptionPlain": "0-2 years experience. SQL and dashboards.",
            },
            company="Acme",
        )
        self.assertTrue(is_eligible(job, now=NOW, max_age_days=7))

    def test_rejects_senior_or_non_uae_roles(self):
        senior = parse_lever_job(
            {
                "text": "Senior Machine Learning Engineer",
                "categories": {"location": "Dubai, UAE"},
                "hostedUrl": "https://jobs.lever.co/acme/2",
                "applyUrl": "https://jobs.lever.co/acme/2/apply",
                "createdAt": 1795600000000,
                "descriptionPlain": "Senior role; 8 years required.",
            },
            company="Acme",
        )
        overseas = parse_lever_job(
            {
                "text": "Junior Python Developer",
                "categories": {"location": "Berlin, Germany"},
                "hostedUrl": "https://jobs.lever.co/acme/3",
                "applyUrl": "https://jobs.lever.co/acme/3/apply",
                "createdAt": 1795600000000,
                "descriptionPlain": "Junior role.",
            },
            company="Acme",
        )
        self.assertFalse(is_eligible(senior, now=NOW, max_age_days=7))
        self.assertFalse(is_eligible(overseas, now=NOW, max_age_days=7))

    def test_rejects_jobs_older_than_configured_window(self):
        old = parse_lever_job(
            {
                "text": "Entry Level Software Engineer",
                "categories": {"location": "Dubai, UAE"},
                "hostedUrl": "https://jobs.lever.co/acme/4",
                "applyUrl": "https://jobs.lever.co/acme/4/apply",
                "createdAt": 1794000000000,
                "descriptionPlain": "Graduate role.",
            },
            company="Acme",
        )
        self.assertFalse(is_eligible(old, now=NOW, max_age_days=7))


class ParseAshbyJobTests(unittest.TestCase):
    def test_maps_public_ashby_posting_to_candidate(self):
        raw = {
            "title": "Junior AI Engineer",
            "location": "Dubai",
            "jobUrl": "https://jobs.ashbyhq.com/acme/abc",
            "applyUrl": "https://jobs.ashbyhq.com/acme/abc/application",
            "publishedAt": "2026-11-25T10:00:00+00:00",
            "descriptionPlain": "Graduate role building Python AI agents.",
            "employmentType": "FullTime",
        }
        job = parse_ashby_job(raw, company="Acme")
        self.assertEqual(job.title, "Junior AI Engineer")
        self.assertEqual(job.location, "Dubai")
        self.assertEqual(job.application_url, raw["applyUrl"])
        self.assertEqual(job.source, "ashby")


class RequestedRoleFamilyTests(unittest.TestCase):
    def test_all_requested_role_families_are_eligible(self):
        titles = [
            "AI Engineer", "ML Engineer", "NLP Engineer", "Generative AI Engineer",
            "Python Developer", "Data Scientist", "Data Analyst", "Business Analyst",
            "Software Engineer", "Software Tester", "IT Support Specialist",
        ]
        for title in titles:
            job = parse_lever_job(
                {
                    "text": f"Junior {title}",
                    "categories": {"location": "Dubai, UAE"},
                    "hostedUrl": "https://jobs.lever.co/acme/x",
                    "applyUrl": "https://jobs.lever.co/acme/x/apply",
                    "createdAt": 1795600000000,
                    "descriptionPlain": "Entry level role.",
                },
                company="Acme",
            )
            self.assertTrue(is_eligible(job, now=NOW, max_age_days=7), title)

    def test_all_target_uae_cities_are_recognized(self):
        for city in ("Dubai", "Sharjah", "Abu Dhabi", "Ajman", "Fujairah", "Ras Al Khaimah"):
            job = parse_lever_job(
                {
                    "text": "Junior Data Analyst",
                    "categories": {"location": city},
                    "hostedUrl": "https://jobs.lever.co/acme/x",
                    "applyUrl": "https://jobs.lever.co/acme/x/apply",
                    "createdAt": 1795600000000,
                    "descriptionPlain": "Graduate role.",
                },
                company="Acme",
            )
            self.assertTrue(is_eligible(job, now=NOW, max_age_days=7), city)


class ApplicationLinkTests(unittest.TestCase):
    def test_rejects_non_http_and_local_application_links(self):
        self.assertFalse(verify_application_url("javascript:alert(1)"))
        self.assertFalse(verify_application_url("http://127.0.0.1/apply"))
        self.assertFalse(verify_application_url("file:///etc/passwd"))


class WorkableSourceTests(unittest.TestCase):
    def test_parses_official_workable_job_detail(self):
        raw = {
            "title": "Data Analyst - Intern",
            "company": "Bayut | dubizzle",
            "location": "Dubai, United Arab Emirates",
            "employment_type": "Full-time",
            "posted_at": "2026-11-10",
            "description": "Graduate role using SQL and Python.",
            "detail_url": "https://apply.workable.com/bayutdubizzle/jobs/view/7FDAFEBBEE.md",
            "apply_url": "https://apply.workable.com/bayutdubizzle/j/7FDAFEBBEE/apply",
        }
        job = parse_workable_job(raw)
        self.assertEqual(job.title, "Data Analyst - Intern")
        self.assertEqual(job.company, "Bayut | dubizzle")
        self.assertEqual(job.location, "Dubai, United Arab Emirates")
        self.assertEqual(job.employment_type, "Full-time")
        self.assertEqual(job.source, "workable")
        self.assertEqual(job.application_url, raw["apply_url"])
        self.assertEqual(job.posted_at.isoformat(), "2026-11-10T00:00:00+00:00")

    def test_machine_learning_intern_is_a_requested_role_family(self):
        job = Job(
            company="Bayut | dubizzle", title="Machine Learning - Intern",
            location="Dubai, United Arab Emirates",
            application_url="https://apply.workable.com/bayutdubizzle/j/222E77A4D9/apply",
            job_url="https://apply.workable.com/bayutdubizzle/j/222E77A4D9",
            description="Internship in machine learning.",
            posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc), source="workable",
        )
        self.assertTrue(is_eligible(job, now=NOW, max_age_days=7))


class DiscoveryDeduplicationTests(unittest.TestCase):
    def test_same_listing_from_two_boards_is_reported_once(self):
        raw = {
            "title": "Junior Python Developer",
            "location": {"name": "Dubai, UAE"},
            "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
            "updated_at": "2026-11-25T10:00:00+00:00",
            "content": "Graduate Python role.",
        }
        sources = [
            {"name": "board one", "type": "greenhouse", "board": "one", "company": "Acme"},
            {"name": "board two", "type": "greenhouse", "board": "two", "company": "Acme"},
        ]
        with patch("careerpilot.discovery.fetch_source", return_value=[raw]) as mocked:
            jobs, errors = discover_jobs(sources, now=NOW, verify_links=False)
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(errors, [])
        self.assertEqual(len(jobs), 1)


class PriorityWindowTests(unittest.TestCase):
    def test_priority_window_is_fifteen_days(self):
        self.assertEqual(PRIORITY_AGE_DAYS, 15)

    def test_priority_boundary_includes_day_fifteen_and_excludes_day_sixteen(self):
        at_15 = (NOW - timedelta(days=15)).isoformat()
        at_16 = (NOW - timedelta(days=16)).isoformat()
        self.assertTrue(is_priority_posting(at_15, now=NOW))
        self.assertFalse(is_priority_posting(at_16, now=NOW))
        self.assertEqual(days_since_posting(at_15, now=NOW), 15)

    def test_job_priority_flag_uses_the_same_window(self):
        recent = Job(
            company="Acme", title="Junior AI Engineer", location="Dubai, UAE",
            application_url="https://jobs.example.test/apply/recent",
            job_url="https://jobs.example.test/job/recent", description="Graduate role",
            posted_at=NOW - timedelta(days=15), source="lever",
        )
        older = Job(
            company="Acme", title="Junior AI Engineer", location="Dubai, UAE",
            application_url="https://jobs.example.test/apply/old",
            job_url="https://jobs.example.test/job/old", description="Graduate role",
            posted_at=NOW - timedelta(days=16), source="lever",
        )
        self.assertTrue(recent.is_priority_recent(now=NOW))
        self.assertFalse(older.is_priority_recent(now=NOW))


class EarlyCareerExperienceTests(unittest.TestCase):
    def _job(self, title: str, description: str) -> Job:
        return Job(
            company="Acme", title=title, location="Dubai, UAE",
            application_url="https://jobs.example.test/apply/x",
            job_url="https://jobs.example.test/job/x", description=description,
            posted_at=NOW - timedelta(days=2), source="lever",
        )

    def test_freshers_graduates_internships_trainees_and_junior_roles_are_eligible(self):
        titles = [
            "Fresher Software Engineer",
            "Fresh Graduate Data Analyst",
            "New Grad Python Developer",
            "Software Engineering Intern",
            "Machine Learning Trainee",
            "Junior Business Analyst",
        ]
        for title in titles:
            with self.subTest(title=title):
                self.assertTrue(is_eligible(self._job(title, "Join our engineering team."), now=NOW))

    def test_zero_to_one_year_and_one_year_roles_are_eligible(self):
        descriptions = [
            "0-1 years of experience required",
            "1 year of experience preferred",
            "one year of experience required",
            "1+ year experience",
            "No prior experience necessary",
        ]
        for description in descriptions:
            with self.subTest(description=description):
                job = self._job("AI Engineer", description)
                self.assertTrue(is_eligible(job, now=NOW))
                self.assertIn(classify_experience(job.title, job.description), EXPERIENCE_CATEGORIES)

    def test_senior_and_managerial_roles_stay_excluded(self):
        for title in (
            "Senior AI Engineer", "Lead Data Analyst", "Engineering Manager",
            "Principal Python Developer", "Head of Data Science",
        ):
            with self.subTest(title=title):
                self.assertFalse(is_eligible(self._job(title, "1 year experience preferred"), now=NOW))

    def test_experience_requirement_is_reported_for_display(self):
        self.assertEqual(
            extract_experience_requirement("1 year of experience preferred"),
            "1 year of experience preferred",
        )
        self.assertEqual(classify_experience("Data Analyst - Intern", ""), "Internship")
        self.assertEqual(classify_experience("Graduate AI Engineer", ""), "Fresher / graduate")
        self.assertEqual(classify_experience("AI Engineer", "0-1 years experience"), "0-1 years")
        self.assertEqual(classify_experience("AI Engineer", ""), "Not specified")


class DiscoverySourceStatsTests(unittest.TestCase):
    def test_reports_jobs_found_per_source(self):
        raw = {
            "title": "Junior Python Developer",
            "location": {"name": "Dubai, UAE"},
            "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
            "updated_at": "2026-11-25T10:00:00+00:00",
            "content": "Graduate Python role.",
        }
        sources = [
            {"name": "board one", "type": "greenhouse", "board": "one", "company": "Acme"},
            {"name": "board two", "type": "greenhouse", "board": "two", "company": "Acme"},
        ]
        stats: dict = {}
        with patch("careerpilot.discovery.fetch_source", side_effect=[[raw], ValueError("offline")]):
            jobs, errors = discover_jobs(
                sources, now=NOW, verify_links=False, source_stats=stats,
            )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(stats["board one"]["fetched"], 1)
        self.assertEqual(stats["board one"]["eligible"], 1)
        self.assertEqual(stats["board two"]["eligible"], 0)
        self.assertIn("offline", stats["board two"]["error"])
        self.assertEqual(len(errors), 1)


if __name__ == "__main__":
    unittest.main()
