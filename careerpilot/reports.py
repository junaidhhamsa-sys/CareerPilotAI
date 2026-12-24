"""Generate a daily Markdown application report from local SQLite state."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from .discovery import PRIORITY_AGE_DAYS, is_priority_posting
from .storage import JobStore


class DailyReport:
    def __init__(
        self, store: JobStore, report_dir: str | Path,
        state_path: str | Path | None = None,
    ):
        self.store = store
        self.report_dir = Path(report_dir).expanduser()
        self.state_path = Path(state_path).expanduser() if state_path else None

    def generate(self, report_date: date | datetime | None = None) -> Path:
        if report_date is None:
            report_date = datetime.now(timezone.utc)
        if isinstance(report_date, datetime):
            now = report_date
            report_date = report_date.date()
        else:
            now = datetime(
                report_date.year, report_date.month, report_date.day, tzinfo=timezone.utc
            )
        stamp = report_date.isoformat()
        jobs = self.store.list_jobs()

        priority_count = 0
        approved_count = 0
        submitted_count = 0
        rows = []
        for job in jobs:
            analysis = self.store.get_analysis(job["id"]) or {}
            status = self.store.application_status(job["id"]) or "not started"
            priority = is_priority_posting(
                job["posted_at"], now=now, priority_days=PRIORITY_AGE_DAYS
            )
            priority_count += int(priority)
            approved_count += int(self.store.is_approved(job["id"]))
            submitted_count += int(status == "submitted")
            rows.append({
                "score": int(analysis.get("match_score", 0)),
                "priority": priority,
                "status": status,
                "title": job["title"],
                "company": job["company"],
                "location": job["location"],
                "url": job["application_url"],
                "summary": analysis.get("summary", ""),
            })

        rows.sort(key=lambda row: (row["score"], row["priority"]), reverse=True)
        lines = [
            f"# CareerPilotAI daily report — {stamp}",
            "",
            f"Discovered jobs: {len(jobs)}",
            f"Priority jobs (last {PRIORITY_AGE_DAYS} days): {priority_count}",
            f"Applications submitted: {submitted_count}",
            f"Approved: {approved_count}",
            f"Scoring: local model score capped by verified CV/job skill overlap; "
            f"use the dashboard for the full criteria breakdown.",
            "",
        ]
        state: dict = {}
        if self.state_path is not None and self.state_path.is_file():
            try:
                state = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                state = {}
        if state:
            lines.extend([
                f"Sources configured: {state.get('sources_configured', 0)}",
                f"Active sources: {state.get('sources_active', 0)}",
                f"Failed sources: {state.get('sources_failed', 0)}",
                f"Manual-only sources: {state.get('sources_manual', 0)}",
                f"New jobs today: {state.get('discovered_today', 0)}",
                f"High-match jobs: {state.get('high_match_jobs', 0)}",
                "",
                "## Jobs discovered per source",
            ])
            source_counts = state.get("source_counts") or {}
            if source_counts:
                for name, count in sorted(source_counts.items()):
                    lines.append(f"- {name}: {count}")
            else:
                lines.append("No source counts recorded yet.")
            lines.append("")
        lines.append("## Top matches")
        if not rows:
            lines.append("No eligible jobs discovered yet.")
        for index, row in enumerate(rows, start=1):
            marker = "PRIORITY" if row["priority"] else "fallback"
            lines.append(
                f"{index}. {row['score']}/100 | {row['company']} | {row['title']} | "
                f"{row['location']} | {marker} | status: {row['status']}"
            )
            if row["summary"]:
                lines.append(f"   - {row['summary']}")
            lines.append(f"   - Apply: {row['url']}")
        lines.extend([
            "",
            "Submission remains disabled. Approval records do not submit applications.",
            "",
        ])

        self.report_dir.mkdir(parents=True, exist_ok=True)
        path = self.report_dir / f"{stamp}.md"
        path.write_text("\n".join(lines), encoding="utf-8")
        return path
