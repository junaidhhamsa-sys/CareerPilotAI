import tempfile
import unittest
from pathlib import Path

from careerpilot.resume import build_profile, extract_pdf_text


class FakePage:
    def __init__(self, text):
        self.text = text

    def extract_text(self):
        return self.text


class FakeReader:
    def __init__(self, pages):
        self.pages = pages


class ResumeTests(unittest.TestCase):
    def test_extract_pdf_text_joins_pages_in_order(self):
        reader_factory = lambda _path: FakeReader([FakePage("page one"), FakePage("page two")])
        text = extract_pdf_text("cv.pdf", reader_factory=reader_factory)
        self.assertEqual(text, "page one\npage two")

    def test_build_profile_extracts_only_real_cv_details(self):
        cv_text = (
            "Alex Sample\n"
            "AI & Data Science Engineer | Full-Stack & Generative AI Developer\n"
            "Sharjah, UAE | +971 50 000 0000 | alex@example.com\n"
            "LinkedIn: linkedin.com/in/alex-sample | GitHub: github.com/alex-sample\n"
            "Professional Summary\n"
            "AI & Full-Stack Engineer with hands-on experience.\n"
            "Skills\n"
            "Languages: Python, JavaScript, SQL\n"
            "Education\n"
            "B.Tech - Artificial Intelligence & Data Science\n"
            "Example College of Engineering | May 2026\n"
        )
        profile = build_profile(cv_text)
        self.assertEqual(profile["full_name"], "Alex Sample")
        self.assertEqual(profile["email"], "alex@example.com")
        self.assertEqual(profile["phone"], "+971 50 000 0000")
        self.assertEqual(profile["location"], "Sharjah, UAE")
        self.assertEqual(profile["headline"], "AI & Data Science Engineer | Full-Stack & Generative AI Developer")
        self.assertIn("Python", profile["skills"])
        self.assertNotIn("invented", str(profile))

    def test_build_profile_leaves_missing_fields_empty(self):
        profile = build_profile("Some candidate\nNo contact details here\n")
        self.assertEqual(profile["email"], "")
        self.assertEqual(profile["phone"], "")


if __name__ == "__main__":
    unittest.main()
