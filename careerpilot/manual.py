"""Manual job-link and job-alert imports.

Some portals only permit human access (login walls, bot checks or site terms).
Those sources stay in the registry as manual entries; a user can copy a real
vacancy URL here. Nothing in this module guesses or invents job details: every
stored field comes from the user-supplied record.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Iterable

from .discovery import (
    Job,
    _is_public_http_url,
    _parse_publication_date,
    _specific_url,
    assess_job,
    verify_application_url,
)
from .storage import JobStore

ALERT_KEY_ALIASES = {
    "title": "title", "role": "title", "job title": "title", "position": "title",
    "company": "company", "employer": "company",
    "location": "location", "city": "location",
    "url": "url", "link": "url", "apply": "url", "application url": "url",
    "posted": "posted_at", "date": "posted_at", "posted at": "posted_at", "posting date": "posted_at",
    "description": "description", "summary": "description",
    "employment type": "employment_type", "job type": "employment_type",
    "experience": "experience", "experience requirements": "experience",
}
REQUIRED_FIELDS = ("url", "company", "title", "location")


def parse_alert_text(text: str, *, explicit_posting_only: bool = False) -> list[dict[str, str]]:
    """Parse plain-text job alerts made of repeated key: value blocks."""
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    key = ""
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                records.append(current)
                current = {}
            key = ""
            continue
        if ":" in line:
            label, value = line.split(":", 1)
            mapped = ALERT_KEY_ALIASES.get(label.strip().casefold())
            if explicit_posting_only and label.strip().casefold() == "date":
                key = ""
                continue
            if mapped:
                key = mapped
                current[key] = " ".join(filter(None, (current.get(key, ""), value.strip())))
                continue
        if key and not explicit_posting_only:
            current[key] = " ".join(filter(None, (current[key], line)))
    if current:
        records.append(current)
    return [record for record in records if record.get("url")]


def build_manual_job(record: dict[str, Any], *, now: datetime | None = None, source: str = "manual") -> Job:
    """Build a Job from explicit user data; reject unusable or unsafe links."""
    values = {
        str(key).strip().casefold(): value
        for key, value in dict(record or {}).items()
        if value is not None
    }
    url = str(values.get("url") or values.get("application_url") or "").strip()
    if source == "Email alert":
        from .alerts import sanitize_alert_url

        url = sanitize_alert_url(url)
        valid = bool(url)
    else:
        valid = _is_public_http_url(url)
    if not valid:
        raise ValueError("Manual import needs a public http(s) application URL")
    missing = [field for field in REQUIRED_FIELDS if not str(values.get(field) or "").strip()]
    if missing:
        raise ValueError("Manual import is missing: " + ", ".join(missing))
    posted = _parse_publication_date(values.get("posted_at") or values.get("date") or "")
    return Job(
        company=str(values["company"]).strip(),
        title=str(values["title"]).strip(),
        location=str(values["location"]).strip(),
        application_url=url,
        job_url=str(values.get("job_url") or url).strip(),
        description=str(values.get("description") or "").strip(),
        posted_at=posted,
        source=source,
        employment_type=str(values.get("employment_type") or "").strip(),
        application_url_verified=bool(values.get("verified", False)),
    )


def import_manual_jobs(
    store: JobStore,
    records: Iterable[dict[str, Any]],
    *,
    verify: bool = True,
    now: datetime | None = None,
    source: str = "manual",
    broad_it: bool = False,
) -> dict[str, Any]:
    """Store user-imported jobs; broad_it opts out of early-career screening.

    Manual records and HTTP link checks cannot prove an older job is active.
    """
    now = now or datetime.now(timezone.utc)
    result: dict[str, Any] = {"imported": 0, "skipped": [], "errors": []}
    for index, record in enumerate(records, start=1):
        try:
            job = build_manual_job(record, now=now, source=source)
        except ValueError as exc:
            result["errors"].append(f"record {index}: {exc}")
            continue
        assessment = assess_job(job, now=now, broad_it=broad_it)
        if not assessment["eligible"]:
            result["skipped"].append(f"record {index}: did not meet eligibility ({assessment['reason']})")
            continue
        if (broad_it or source != "manual") and not _specific_url(job.application_url):
            result["errors"].append(f"record {index}: not an individual vacancy URL")
            continue
        should_verify = verify and source != "Email alert"
        if should_verify and not verify_application_url(job.application_url):
            result["errors"].append(f"record {index}: application link could not be verified")
            continue
        job = replace(job, application_url_verified=should_verify,
                      verification_status="http_only" if should_verify else "not_checked",
                      last_verified_at=now if should_verify else None,
                      **{key: assessment[key] for key in ("category", "eligibility", "experience")})
        result["imported"] += store.save_jobs([job])
    return result
