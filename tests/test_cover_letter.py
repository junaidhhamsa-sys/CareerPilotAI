import unittest

from careerpilot.cover_letter import CoverLetterWriter


class FakeClient:
    def __init__(self, letter: str):
        self.letter = letter
        self.calls = []

    def generate(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.letter


class CoverLetterWriterTests(unittest.TestCase):
    def test_draft_returns_model_letter_text(self):
        client = FakeClient("Dear Acme hiring team, I am excited about the Junior Python Developer role.")
        writer = CoverLetterWriter(client)
        letter = writer.draft(
            cv_text="Python, SQL, Dubai",
            job={"company": "Acme", "title": "Junior Python Developer", "description": "Graduate Python role"},
            match={"matches": ["Python"], "gaps": []},
        )
        self.assertIn("Junior Python Developer", letter)
        self.assertIn("Acme", letter)
        self.assertEqual(len(client.calls), 1)


if __name__ == "__main__":
    unittest.main()
