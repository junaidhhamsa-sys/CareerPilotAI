"""Data preparation for the local Streamlit dashboard."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from .discovery import (
    PRIORITY_AGE_DAYS,
    classify_experience,
    extract_experience_requirement,
    it_experience,
    _normalize_now,
    _parse_datetime,
)
from .storage import JobStore
from .roles import it_role_family

POSTING_WINDOWS = (7, 15, 30)


def load_dashboard_rows(
    store: JobStore, *, now: datetime | None = None, priority_days: int = PRIORITY_AGE_DAYS,
    include_drafts: bool = True, include_expired: bool = False,
) -> list[dict[str, Any]]:
    """Join jobs with local analyses and derive live age/experience fields."""
    now = _normalize_now(now)
    windows = [(limit, timedelta(days=limit)) for limit in POSTING_WINDOWS]
    priority_window = timedelta(days=priority_days)
    zero = timedelta(0)
    rows: list[dict[str, Any]] = []
    for job in store.dashboard_jobs(include_drafts=include_drafts, include_expired=include_expired):
        job_id = int(job["id"])
        posted = _parse_datetime(job["posted_at"])
        age = now - posted if posted is not None else None
        has_posted = age is not None and age >= zero
        title = str(job["title"] or "")
        description = str(job["description"] or "")
        verification = str(job.get("verification_status") or "").strip().casefold()
        if verification in {"", "not_checked"} and job.get("application_url_verified"):
            verification = "verified"
        skills = job.get("required_skills") or []
        if isinstance(skills, str):
            try:
                skills = json.loads(skills)
            except ValueError:
                skills = [skill.strip() for skill in skills.split(",")]
        rows.append({
            "id": job_id,
            "company": job["company"],
            "title": title,
            "location": job["location"],
            "posted_at": job["posted_at"],
            "application_url": job["application_url"],
            "job_url": job["job_url"],
            "source": job["source"],
            "discovered_at": job.get("discovered_at", ""),
            "category": str(job.get("category") or ""),
            "eligibility": str(job.get("eligibility") or "").strip().upper(),
            "employment_type": str(job.get("employment_type") or ""),
            "salary": str(job.get("salary") or ""),
            "verification_status": verification or "not_checked",
            "last_verified_at": str(job.get("last_verified_at") or ""),
            "required_skills": [str(skill) for skill in skills if skill] if isinstance(skills, list) else [],
            "saved": bool(job.get("saved")),
            "scored": job["match_score"] is not None,
            "match_score": job["match_score"],
            "priority_recent": has_posted and age <= priority_window,
            "posting_windows": tuple(limit for limit, window in windows if has_posted and age <= window),
            "days_since_posting": max(0, age.days) if age is not None else None,
            "experience_requirement": job.get("experience") or extract_experience_requirement(
                f"{title} {description}"
            ),
            "experience_category": classify_experience(title, description),
            "experience_level": it_experience(title, description, str(job.get("employment_type") or "")),
            "is_it_job": it_role_family(title, description, required_skills=skills if isinstance(skills, list) else ()) is not None,
            "score_criteria": str(job["score_criteria"] or ""),
            "evidence_score": job["evidence_score"],
            "summary": str(job["analysis_summary"] or ""),
            "matches": (json.loads(job["matches_json"]) or []) if job["matches_json"] else [],
            "gaps": (json.loads(job["gaps_json"]) or []) if job["gaps_json"] else [],
            "application_status": job["application_status"],
            "approved": bool(job["approved"]),
            "cover_letter": job.get("letter_text") or "",
            "form_draft": ({"enabled": bool(job["form_enabled"]), "fields": json.loads(job["fields_json"]),
                            "status": job["form_status"], "created_at": job["form_created_at"]}
                           if job.get("form_enabled") is not None else None),
        })
    rows.sort(
        key=lambda row: (
            row["priority_recent"], row["match_score"] if row["match_score"] is not None else -1,
            -(row["days_since_posting"] if row["days_since_posting"] is not None else 10**9),
        ),
        reverse=True,
    )
    return rows


def load_dashboard_summary(
    store: JobStore,
    *,
    now: datetime | None = None,
    priority_days: int = PRIORITY_AGE_DAYS,
    high_match_min: int = 70,
    state: dict[str, Any] | None = None,
    rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the source and job headline metrics shown above the job table."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if rows is None:
        rows = load_dashboard_rows(store, now=now, priority_days=priority_days, include_drafts=False)
    sources = store.list_sources()
    state = state or {}
    latest: dict[str, dict] = {}
    for run in store.list_source_runs():
        latest.setdefault(str(run["name"]), run)
    today = now.astimezone(timezone.utc).date().isoformat()
    discovered_today = sum(
        1 for row in rows if str(row["discovered_at"] or "").startswith(today)
    )
    source_stats = state.get("source_stats") or {}
    return {
        "total_sources": len(sources) or int(state.get("sources_configured") or 0),
        "enabled_sources": sum(1 for source in sources if source["enabled"])
        or int(state.get("sources_enabled") or 0),
        "manual_sources": sum(1 for source in sources if source["mode"] == "manual")
        or int(state.get("sources_manual") or 0),
        "active_sources": sum(1 for run in latest.values() if run["status"] in {"ok", "empty"}),
        "failed_sources": sum(1 for run in latest.values() if run["status"] == "error"),
        "total_jobs": len(rows),
        "discovered_today": discovered_today,
        "jobs_15_days": sum(1 for row in rows if row["priority_recent"]),
        "jobs_7_days": sum(1 for row in rows if 7 in row["posting_windows"]),
        "jobs_30_days": sum(1 for row in rows if 30 in row["posting_windows"]),
        "unknown_date_jobs": sum(1 for row in rows if row["days_since_posting"] is None),
        "verified_jobs": sum(1 for row in rows if row["verification_status"] == "verified"),
        "saved_jobs": sum(1 for row in rows if row["saved"]),
        "application_records": sum(1 for row in rows if row["application_status"]),
        "raw_records": int(state["raw_records"] or 0) if "raw_records" in state else sum(
            int(stat.get("raw_records", stat.get("fetched")) or 0) for stat in source_stats.values()
        ),
        "rejections": state.get("rejections") or {},
        "high_match_jobs": sum(1 for row in rows if row["scored"] and row["match_score"] >= high_match_min),
        "last_run_eligible_jobs": int(state.get("eligible_jobs") or 0),
        "new_jobs_last_run": int(state.get("new_jobs") or 0),
    }
