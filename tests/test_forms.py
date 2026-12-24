import json
import tempfile
import unittest
from pathlib import Path

from careerpilot.forms import FormPreparer


JOB = {
    "company": "Acme",
    "title": "Junior Python Developer",
    "location": "Dubai, UAE",
}


class FormPreparerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.policy_path = Path(self.temp_dir.name) / "application_policy.json"

    def tearDown(self):
        self.temp_dir.cleanup()

    def _write_policy(self, **overrides):
        policy = {
            "automatic_submission": False,
            "approval_required_before_submission": True,
            "testing_mode": True,
            "form_filling_enabled": False,
            "retain_sensitive_fields_in_database": False,
        }
        policy.update(overrides)
        self.policy_path.write_text(json.dumps(policy), encoding="utf-8")

    def test_draft_is_disabled_when_policy_forbids_form_filling(self):
        self._write_policy(form_filling_enabled=False)
        draft = FormPreparer(self.policy_path).prepare(JOB, {"full_name": "Test User"})
        self.assertFalse(draft["enabled"])
        self.assertEqual(draft["fields"], {})
        self.assertIn("form_filling_enabled", draft["reason"])

    def test_draft_contains_only_whitelisted_fields_when_enabled(self):
        self._write_policy(form_filling_enabled=True, retain_sensitive_fields_in_database=True)
        profile = {
            "full_name": "Test User",
            "email": "test@example.com",
            "phone": "+971500000000",
            "password": "must-not-be-copied",
        }
        draft = FormPreparer(self.policy_path).prepare(JOB, profile, cover_letter="Dear Acme")
        fields = draft["fields"]
        self.assertEqual(fields["full_name"], "Test User")
        self.assertEqual(fields["job_title"], "Junior Python Developer")
        self.assertEqual(fields["cover_letter"], "Dear Acme")
        self.assertNotIn("password", fields)
        self.assertNotIn("submitted", draft)

    def test_profile_values_are_placeholders_when_retention_is_disabled(self):
        self._write_policy(form_filling_enabled=True, retain_sensitive_fields_in_database=False)
        draft = FormPreparer(self.policy_path).prepare(
            JOB,
            {"full_name": "Test User", "email": "test@example.com"},
        )
        fields = draft["fields"]
        self.assertEqual(fields["full_name"], "[REQUIRED]")
        self.assertEqual(fields["email"], "[REQUIRED]")


if __name__ == "__main__":
    unittest.main()
