import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from careerpilot.discovery import (
    Job,
    ManualSourceError,
    discover_jobs,
    exceeds_entry_experience,
    is_eligible,
    normalize_apply_url,
    parse_generic_feed_job,
    parse_recruitee_job,
    parse_smartrecruiters_job,
)


NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def _job(title="Junior AI Engineer", description="Graduate role with Python.", **overrides):
    values = dict(
        company="Acme", title=title, location="Dubai, UAE",
        application_url="https://jobs.example.test/apply/1",
        job_url="https://jobs.example.test/job/1",
        description=description, posted_at=NOW - timedelta(days=3), source="greenhouse",
    )
    values.update(overrides)
    return Job(**values)


class RequestedRoleExpansionTests(unittest.TestCase):
    def test_new_requested_role_titles_are_eligible(self):
        titles = [
            "AI Agent Developer", "AI Automation Engineer", "LLM Engineer",
            "Computer Vision Engineer", "Backend Developer", "Full Stack Developer",
            "Cloud Engineer", "Graduate Technology Programme", "Machine Learning Engineer",
            "Generative AI Engineer", "NLP Engineer", "Data Engineer", "QA Engineer",
            "Software Tester", "IT Support Engineer", "Data Analyst", "Business Analyst",
            "Software Engineer", "Data Scientist", "Python Developer",
        ]
        for title in titles:
            with self.subTest(title=title):
                self.assertTrue(is_eligible(_job("Junior " + title), now=NOW))

    def test_all_new_uae_locations_are_recognized(self):
        for location in ("Ajman, UAE", "Ras Al Khaimah", "RAK, UAE", "Fujairah, UAE",
                         "Umm Al Quwain", "UAQ, UAE", "Al Ain, UAE", "Sharjah"):
            with self.subTest(location=location):
                self.assertTrue(is_eligible(_job(location=location), now=NOW))


class ExclusionTests(unittest.TestCase):
    def test_explicitly_expired_or_suspicious_listings_are_excluded(self):
        for description in (
            "This position has been closed.",
            "Job expired - no longer accepting applications.",
            "Candidate must pay a recruitment fee before joining.",
            "Send money via WhatsApp only to secure the role.",
            "This role is for UAE nationals only.",
        ):
            with self.subTest(description=description):
                self.assertFalse(is_eligible(_job(description=description), now=NOW))

    def test_experience_above_two_years_is_excluded(self):
        for text in ("5+ years of experience required", "3 years minimum experience",
                     "minimum 4 years of relevant experience"):
            with self.subTest(text=text):
                self.assertTrue(exceeds_entry_experience(text))
                self.assertFalse(is_eligible(_job(description=text), now=NOW))

    def test_entry_level_experience_phrasing_is_not_excluded(self):
        for text in ("0-1 years of experience", "1 year of experience preferred",
                     "2 years of experience", "No prior experience required"):
            with self.subTest(text=text):
                self.assertFalse(exceeds_entry_experience(text))

    def test_priority_window_is_respected_with_fallback(self):
        self.assertTrue(is_eligible(_job(posted_at=NOW - timedelta(days=15)), now=NOW, max_age_days=30))
        self.assertFalse(is_eligible(_job(posted_at=NOW - timedelta(days=16)), now=NOW, max_age_days=15))


class NewFeedParserTests(unittest.TestCase):
    def test_recruitee_offer_is_parsed_without_invented_fields(self):
        job = parse_recruitee_job({
            "title": "Junior Python Developer", "location": "Dubai, UAE",
            "url": "https://acme.recruitee.com/o/junior-python",
            "created_at": "2026-11-25T10:00:00Z", "description_html": "<p>Graduate Python role.</p>",
        }, company="Acme")
        self.assertEqual(job.company, "Acme")
        self.assertEqual(job.title, "Junior Python Developer")
        self.assertEqual(job.source, "recruitee")
        self.assertIn("Graduate Python role", job.description)

    def test_smartrecruiters_posting_is_parsed(self):
        job = parse_smartrecruiters_job({
            "name": "Machine Learning Intern",
            "location": {"city": "Dubai", "country": "United Arab Emirates"},
            "publicUrl": "https://jobs.smartrecruiters.com/Acme/123",
            "postedOn": "2026-11-26T08:00:00Z",
            "description": "Internship with Python and ML.",
        }, company="Acme")
        self.assertEqual(job.title, "Machine Learning Intern")
        self.assertIn("Dubai", job.location)
        self.assertEqual(job.source, "smartrecruiters")

    def test_smartrecruiters_list_record_uses_released_date_and_full_location(self):
        job = parse_smartrecruiters_job({
            "name": "Graduate Data Analyst", "id": "123",
            "location": {"fullLocation": "Dubai, United Arab Emirates"},
            "releasedDate": "2026-11-27T10:00:00.000Z",
            "company": {"name": "Acme"},
            "applyUrl": "https://jobs.smartrecruiters.com/Acme/123",
        }, company="Acme")
        self.assertEqual(job.company, "Acme")
        self.assertIn("Dubai", job.location)
        self.assertEqual(job.posted_at.date().isoformat(), "2026-11-27")
        self.assertEqual(job.application_url, "https://jobs.smartrecruiters.com/Acme/123")

    def test_smartrecruiters_fetches_details_for_relevant_listings_only(self):
        from careerpilot.discovery import fetch_source
        listing = {
            "name": "Graduate Data Analyst", "id": "123",
            "location": {"fullLocation": "Dubai, United Arab Emirates"},
            "releasedDate": "2026-11-27T10:00:00.000Z",
        }
        detail = {
            "applyUrl": "https://jobs.smartrecruiters.com/Acme/123?oga=true",
            "postingUrl": "https://jobs.smartrecruiters.com/Acme/123",
            "jobAd": {"sections": {"jobDescription": {"text": "<p>Graduate SQL role.</p>"}}},
        }
        source = {"name": "Acme SmartRecruiters", "type": "smartrecruiters",
                  "account": "Acme", "company": "Acme"}
        def fake_fetch(url, *, timeout):
            return {"content": [listing]} if url.endswith("/postings") else detail

        with patch("careerpilot.discovery._fetch_json", side_effect=fake_fetch) as mocked:
            records = fetch_source(source, timeout=5, now=NOW)
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(len(records), 1)
        self.assertIn("oga=true", records[0]["applyUrl"])
        self.assertIn("Graduate SQL role", records[0]["description_text"])

    def test_generic_public_feed_item_is_parsed(self):
        job = parse_generic_feed_job({
            "title": "Junior Data Analyst", "link": "https://careers.example.test/jobs/1",
            "pubDate": "Thu, 26 Nov 2026 08:00:00 +0000",
            "description": "Graduate SQL role in Abu Dhabi.",
        }, source_name="Example careers RSS", company="Example", feed_type="rss")
        self.assertEqual(job.source, "rss")
        self.assertEqual(job.company, "Example")
        self.assertIsNotNone(job.posted_at)


class DiscoveryRobustnessTests(unittest.TestCase):
    def test_manual_sources_are_skipped_without_network_access(self):
        stats = {}
        with patch("careerpilot.discovery.fetch_source") as fetch:
            jobs, errors = discover_jobs(
                [{"name": "LinkedIn Jobs", "type": "manual", "url": "https://www.linkedin.com/jobs/"}],
                now=NOW, verify_links=False, source_stats=stats,
            )
        fetch.assert_not_called()
        self.assertEqual(jobs, [])
        self.assertEqual(errors, [])
        self.assertEqual(stats["LinkedIn Jobs"]["status"], "manual")

    def test_manual_fetch_raises_a_dedicated_error(self):
        with self.assertRaises(ManualSourceError):
            from careerpilot.discovery import fetch_source
            fetch_source({"name": "manual", "type": "manual"})

    def test_duplicate_application_links_with_tracking_params_are_removed(self):
        self.assertEqual(
            normalize_apply_url("https://Jobs.Example.test/apply/42/?utm_source=portal#top"),
            normalize_apply_url("https://jobs.example.test/apply/42"),
        )

    def test_progress_callback_reports_each_source(self):
        updates = []
        raw = {
            "title": "Junior Python Developer", "location": {"name": "Dubai, UAE"},
            "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
            "updated_at": "2026-11-25T10:00:00+00:00", "content": "Graduate Python role.",
        }
        sources = [
            {"name": "one", "type": "greenhouse", "board": "one", "company": "Acme"},
            {"name": "two", "type": "manual"},
        ]
        with patch("careerpilot.discovery.fetch_source", return_value=[raw]):
            discover_jobs(sources, now=NOW, verify_links=False, progress_callback=updates.append)
        self.assertEqual([update["name"] for update in updates], ["one", "two"])
        self.assertEqual(updates[0]["status"], "ok")
        self.assertEqual(updates[1]["status"], "manual")
        self.assertEqual(updates[0]["total"], 2)

    def test_one_failing_source_does_not_stop_later_sources(self):
        raw = {
            "title": "Junior Python Developer", "location": {"name": "Dubai, UAE"},
            "absolute_url": "https://boards.greenhouse.io/acme/jobs/99",
            "updated_at": "2026-11-27T10:00:00+00:00", "content": "Graduate Python role.",
        }
        sources = [
            {"name": "broken", "type": "greenhouse", "board": "broken", "company": "Acme"},
            {"name": "healthy", "type": "greenhouse", "board": "healthy", "company": "Acme"},
        ]
        with patch("careerpilot.discovery.fetch_source", side_effect=[ValueError("offline"), [raw]]):
            jobs, errors = discover_jobs(sources, now=NOW, verify_links=False)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(errors), 1)


if __name__ == "__main__":
    unittest.main()
