"""Human approval gate for application preparation.

Submission is intentionally disabled. This module only records review state
and explicit approval; even an approved application stays unsubmitted.
"""

from __future__ import annotations

import json
from pathlib import Path

from .storage import JobStore

DEFAULT_POLICY = Path(__file__).resolve().parents[1] / "config" / "application_policy.json"


class ApprovalGate:
    def __init__(self, store: JobStore, policy_path: str | Path | None = None):
        self.store = store
        self.policy = json.loads(Path(policy_path or DEFAULT_POLICY).expanduser().read_text(encoding="utf-8"))

    def prepare(self, job_id: int) -> bool:
        """Create or advance the local review record without submitting."""
        current = self.store.application_status(job_id)
        if current is None:
            return self.store.create_application_record(job_id, "ready_for_review")
        if current == "ready_for_review":
            return False
        return self.store.set_application_status(job_id, "ready_for_review")

    def approve(self, job_id: int, reference: str) -> bool:
        """Record an explicit human approval reference."""
        clean = str(reference or "").strip()
        if not clean:
            raise ValueError("An explicit approval reference is required")
        return self.store.record_approval(job_id, clean)

    def submit(self, job_id: int) -> None:
        """Intentionally unavailable during testing."""
        raise PermissionError("Application submission is disabled in CareerPilotAI testing mode")
