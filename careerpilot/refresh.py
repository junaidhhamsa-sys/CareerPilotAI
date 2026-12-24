"""One-step local refresh used by the Streamlit dashboard.

Discovery saves jobs independently of optional local CV scoring.
This module never fills or submits an application.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .cli import DEFAULT_CONFIG, DEFAULT_DATABASE
from .dashboard import load_dashboard_summary
from .discovery import assess_job, discover_jobs, normalize_apply_url
from .sources import apply_enabled_overrides, load_sources, source_mode, summarize_sources
from .storage import JobStore
from .workflow import score_new_jobs

HIGH_MATCH_MIN = 70


def score_stored_jobs(
    database_path: str | Path, cv_path: str | Path, *, limit: int = 10,
    priority_window_days: int = 15,
) -> int:
    """Run a bounded scoring batch without fetching jobs or preparing applications."""
    if limit <= 0:
        return 0
    return score_new_jobs(
        JobStore(database_path), Path(cv_path).expanduser().read_text(encoding="utf-8"),
        limit=limit, priority_window_days=priority_window_days,
    )


def _write_state(path: Path, outcome: dict[str, Any]) -> None:
    # Avoid leaving truncated state if a reader reruns during the write.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".refresh-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(outcome, stream, indent=2, ensure_ascii=False)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def refresh_jobs(
    config_path: str | Path | None = None,
    database_path: str | Path | None = None,
    cv_path: str | Path | None = None,
    *,
    max_jobs_to_score: int = 10,
    progress_callback: Any | None = None,
    source_stats: dict[str, dict[str, Any]] | None = None,
    verify_links: bool = True,
    discovery_runner: Any | None = None,
) -> dict[str, Any]:
    """Discover and store broad UAE IT vacancies; CV scoring is optional."""
    config_file = Path(config_path or DEFAULT_CONFIG).expanduser()
    config = json.loads(config_file.read_text(encoding="utf-8"))
    max_age_days = int(config.get("max_age_days", 30))
    priority_days = int(config.get("priority_age_days", 15))
    database_file = Path(database_path or DEFAULT_DATABASE).expanduser()
    store = JobStore(database_file)

    configured = load_sources(config_file)
    store.upsert_sources(configured)
    sources = apply_enabled_overrides(configured, store.source_enabled_overrides())
    automatic = [source for source in sources if source_mode(source) == "automatic" and source["enabled"]]
    summary = summarize_sources(sources)

    stats = source_stats if source_stats is not None else {}
    for source in sources:
        mode = source_mode(source)
        if not source["enabled"] or mode == "manual":
            stats[str(source["name"])] = {
                "fetched": 0, "eligible": 0, "verified": 0, "error": None,
                "status": "manual" if mode == "manual" else "disabled",
                "reason": "manual_only" if mode == "manual" else "disabled",
                "mode": mode,
            }

    def progress(update: dict[str, Any]) -> None:
        if progress_callback is None:
            return
        payload = dict(update)
        total = max(1, int(payload.get("total") or len(automatic)))
        if "fraction" not in payload:
            payload["fraction"] = round(min(1.0, int(payload.get("index") or 0) / total), 3)
        try:
            progress_callback(payload)
        except Exception:
            pass

    progress({"name": "start", "index": 0, "total": len(automatic), "status": "start"})
    jobs, errors = (discovery_runner or discover_jobs)(
        automatic, max_age_days=max_age_days, verify_links=verify_links, advanced=True, broad_it=True,
        source_stats=stats, progress_callback=progress,
    )
    source_counts = {
        name: int(details.get("accepted", details.get("eligible", 0))) for name, details in stats.items()
    }
    if not source_counts:
        source_counts = dict(Counter(str(job.source) for job in jobs))
    store.record_source_runs(stats)
    assessed = []
    for job in jobs:
        if not job.category:
            # Allow injected runners to return bare Job records; the production
            # runner already assesses and annotates them using source evidence.
            decision = assess_job(job, broad_it=True,
                                  official_active=job.verification_status in {"ats_listed", "verified"})
            job = replace(job, **{key: decision[key] for key in ("category", "eligibility", "experience")})
        assessed.append(job)
    inserted = store.save_jobs(assessed)
    # Age and absence from a feed do not prove a stored vacancy has closed.
    current_urls = {normalize_apply_url(job.application_url) for job in jobs}
    expired = store.mark_confirmed_expired(
        url for detail in stats.values() for url in detail.get("confirmed_expired", [])
        if normalize_apply_url(url) not in current_urls
    )

    rejections: Counter[str] = Counter()
    source_status_counts = dict.fromkeys(("ok", "empty", "blocked", "error", "partial", "manual", "disabled"), 0)
    for details in stats.values():
        rejections.update(details.get("rejections") or {})
        status = details.get("status")
        if status in source_status_counts:
            source_status_counts[status] += 1

    scored = 0
    cv_file = Path(cv_path).expanduser() if cv_path else None
    if cv_file is not None and cv_file.is_file() and max_jobs_to_score > 0:
        try:
            scored = score_new_jobs(
                store, cv_file.read_text(encoding="utf-8"),
                limit=max_jobs_to_score, priority_window_days=priority_days,
            )
        except Exception as exc:  # a local model outage must not hide discovered jobs
            errors.append(f"local scoring: {type(exc).__name__}: {exc}")

    refreshed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    metrics = load_dashboard_summary(
        store, state={"eligible_jobs": len(jobs), "new_jobs": inserted},
    )
    urgent = sum(1 for job in jobs if job.is_priority_recent(priority_days=priority_days))
    outcome: dict[str, Any] = {
        "eligible_jobs": len(jobs),
        "priority_jobs": urgent,
        "new_jobs": inserted,
        "expired_removed": expired,
        "scored": scored,
        "errors": errors,
        "source_counts": source_counts,
        "source_stats": stats,
        "source_status_counts": source_status_counts,
        "rejections": dict(rejections),
        "raw_records": sum(int(details.get("raw_records", details.get("fetched", 0))) for details in stats.values()),
        "sources_empty": source_status_counts["empty"],
        "refreshed_at": refreshed_at,
        "applications_submitted": 0,
        "sources_configured": summary["total"],
        "sources_enabled": summary["enabled"],
        "sources_manual": summary["manual"],
        "sources_automatic": summary["automatic"],
        "sources_active": sum(source_status_counts[key] for key in ("ok", "empty", "partial")),
        "sources_failed": source_status_counts["error"],
        "sources_blocked": source_status_counts["blocked"],
        "sources_partial": source_status_counts["partial"],
        "jobs_15_days": urgent,
        "high_match_jobs": metrics["high_match_jobs"],
        "discovered_today": metrics["discovered_today"],
        "total_jobs": metrics["total_jobs"],
    }
    progress({"name": "done", "index": len(automatic), "total": len(automatic), "status": "done", "fraction": 1.0})
    state_path = database_file.parent / "last_refresh.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    _write_state(state_path, outcome)
    return outcome
