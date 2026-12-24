import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from careerpilot.approval import ApprovalGate
from careerpilot.discovery import Job
from careerpilot.storage import JobStore


class ApprovalGateTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.policy_path = root / "application_policy.json"
        self.policy_path.write_text(json.dumps({
            "automatic_submission": False,
            "approval_required_before_submission": True,
            "testing_mode": True,
            "form_filling_enabled": False,
        }), encoding="utf-8")
        self.store = JobStore(root / "jobs.sqlite3")
        self.store.save_jobs([Job(
            company="Acme",
            title="Junior AI Engineer",
            location="Dubai, UAE",
            application_url="https://jobs.example.test/apply/1",
            job_url="https://jobs.example.test/job/1",
            description="Graduate AI role",
            posted_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
            source="greenhouse",
            application_url_verified=True,
        )])
        self.job_id = self.store.list_jobs()[0]["id"]
        self.gate = ApprovalGate(self.store, self.policy_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_prepare_creates_one_review_record(self):
        self.assertTrue(self.gate.prepare(self.job_id))
        self.assertFalse(self.gate.prepare(self.job_id))
        self.assertEqual(self.store.application_status(self.job_id), "ready_for_review")

    def test_approve_requires_explicit_reference(self):
        with self.assertRaises(ValueError):
            self.gate.approve(self.job_id, "  ")

    def test_approve_records_human_approval(self):
        self.gate.prepare(self.job_id)
        self.assertTrue(self.gate.approve(self.job_id, "approved-by-user"))
        self.assertTrue(self.store.is_approved(self.job_id))
        self.assertEqual(self.store.application_status(self.job_id), "approved")

    def test_submit_is_always_disabled(self):
        self.gate.prepare(self.job_id)
        self.gate.approve(self.job_id, "approved-by-user")
        with self.assertRaises(PermissionError):
            self.gate.submit(self.job_id)


if __name__ == "__main__":
    unittest.main()
