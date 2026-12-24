"""Prepare analysis, cover letter, and form draft for one stored job.

Nothing here submits an application. All generated artifacts are stored
locally for human review, and the review record is created without changing
the application status to submitted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .analysis import JobAnalyzer, PRIORITY_WINDOW_DAYS
from .approval import ApprovalGate
from .cover_letter import CoverLetterWriter
from .forms import FormPreparer
from .ollama import OllamaClient
from .storage import JobStore


def prepare_job_assets(
    store: JobStore,
    job_id: int,
    cv_text: str,
    profile: dict[str, Any] | None = None,
    *,
    analyzer: Any | None = None,
    writer: Any | None = None,
    form_preparer: Any | None = None,
    approval_gate: Any | None = None,
    model_config: str | Path | None = None,
    policy_path: str | Path | None = None,
) -> dict[str, Any]:
    job = store.get_job(job_id)
    if job is None:
        raise ValueError(f"No stored job with id {job_id}")

    client = OllamaClient(model_config) if analyzer is None or writer is None else None
    analyzer = analyzer or JobAnalyzer(client)
    writer = writer or CoverLetterWriter(client)
    form_preparer = form_preparer or FormPreparer(policy_path)
    gate = approval_gate or ApprovalGate(store, policy_path)

    analysis = analyzer.analyze_job(cv_text, job)
    store.save_analysis(job_id, analysis)

    letter = writer.draft(cv_text, job, analysis)
    store.save_cover_letter(job_id, letter)

    form_draft = form_preparer.prepare(
        job,
        profile,
        cover_letter=letter,
        application_url=str(job.get("application_url") or ""),
    )
    store.save_form_draft(job_id, form_draft)

    gate.prepare(job_id)
    return {
        "job_id": job_id,
        "analysis": analysis,
        "cover_letter": letter,
        "form_draft": form_draft,
        "application_status": store.application_status(job_id),
    }


class _FixedAnalyzer:
    def __init__(self, analysis: dict[str, Any]):
        self.analysis = analysis

    def analyze_job(self, cv_text: str, job: dict[str, Any], now=None) -> dict[str, Any]:
        return self.analysis


def score_new_jobs(
    store: JobStore,
    cv_text: str,
    *,
    analyzer: Any | None = None,
    limit: int = 10,
    priority_window_days: int = PRIORITY_WINDOW_DAYS,
) -> int:
    """Score stored jobs that have no analysis yet, using the local model only."""
    if limit <= 0:
        return 0
    analyzer = analyzer or JobAnalyzer(OllamaClient(), priority_window_days=priority_window_days)
    scored = 0
    for job in store.list_jobs():
        if job.get("verification_status") == "confirmed_expired":
            continue
        job_id = int(job["id"])
        if store.get_analysis(job_id) is not None:
            continue
        store.save_analysis(job_id, analyzer.analyze_job(cv_text, job))
        scored += 1
        if scored >= limit:
            break
    return scored


def prepare_suitable_jobs(
    store: JobStore,
    cv_text: str,
    profile: dict[str, Any] | None = None,
    *,
    min_score: int = 70,
    analyzer: Any | None = None,
    writer: Any | None = None,
    form_preparer: Any | None = None,
    approval_gate: Any | None = None,
    model_config: str | Path | None = None,
    policy_path: str | Path | None = None,
    priority_window_days: int = PRIORITY_WINDOW_DAYS,
) -> dict[str, Any]:
    """Score every stored job locally; prepare materials only above min_score."""
    client = OllamaClient(model_config) if analyzer is None or writer is None else None
    analyzer = analyzer or JobAnalyzer(client, priority_window_days=priority_window_days)
    writer = writer or CoverLetterWriter(client)
    form_preparer = form_preparer or FormPreparer(policy_path)
    gate = approval_gate or ApprovalGate(store, policy_path)

    scored = 0
    prepared = 0
    skipped: list[dict[str, Any]] = []
    prepared_jobs: list[dict[str, Any]] = []

    for job in store.list_jobs():
        job_id = int(job["id"])
        status = store.application_status(job_id)
        if status in {"ready_for_review", "approved", "submitted"}:
            skipped.append({"job_id": job_id, "title": job["title"], "reason": f"status={status}"})
            continue
        analysis = analyzer.analyze_job(cv_text, job)
        store.save_analysis(job_id, analysis)
        scored += 1
        score = int(analysis.get("match_score", 0))
        if score < min_score:
            skipped.append({"job_id": job_id, "title": job["title"], "reason": f"score={score}"})
            continue
        assets = prepare_job_assets(
            store,
            job_id,
            cv_text,
            profile,
            analyzer=_FixedAnalyzer(analysis),
            writer=writer,
            form_preparer=form_preparer,
            approval_gate=gate,
        )
        prepared_jobs.append({"job_id": job_id, "title": job["title"], "score": score})
        prepared += 1

    return {
        "scored": scored,
        "prepared": prepared,
        "prepared_jobs": prepared_jobs,
        "skipped": skipped,
        "applications_submitted": 0,
    }
