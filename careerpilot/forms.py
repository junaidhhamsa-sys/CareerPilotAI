"""Prepare application form drafts only when explicitly permitted by policy.

This module never submits anything. It only builds a whitelisted set of fields
for a human to review. Sensitive keys from a profile are ignored.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_POLICY = Path(__file__).resolve().parents[1] / "config" / "application_policy.json"
PROFILE_FIELDS = ("full_name", "email", "phone", "linkedin", "portfolio", "location", "nationality")


class FormPreparer:
    def __init__(self, policy_path: str | Path | None = None):
        self.policy = json.loads(Path(policy_path or DEFAULT_POLICY).expanduser().read_text(encoding="utf-8"))

    def prepare(
        self,
        job: dict[str, Any],
        profile: dict[str, Any] | None = None,
        *,
        cover_letter: str = "",
        application_url: str = "",
    ) -> dict[str, Any]:
        if not self.policy.get("form_filling_enabled", False):
            return {
                "enabled": False,
                "reason": "form_filling_enabled=false in application_policy.json",
                "fields": {},
                "status": "disabled",
            }
        fields: dict[str, Any] = {
            "job_title": str(job.get("title") or ""),
            "company": str(job.get("company") or ""),
            "job_location": str(job.get("location") or ""),
            "application_url": str(application_url or job.get("application_url") or ""),
            "cover_letter": cover_letter,
        }
        retain_profile = bool(self.policy.get("retain_sensitive_fields_in_database", False))
        for key in PROFILE_FIELDS:
            value = (profile or {}).get(key)
            if value not in (None, ""):
                fields[key] = value if retain_profile else "[REQUIRED]"
        return {
            "enabled": True,
            "reason": "form draft prepared for human review; submission disabled",
            "fields": fields,
            "status": "draft",
        }
