"""Command-line entry point for job discovery and SQLite ingestion."""

from __future__ import annotations

import argparse
import csv
import json
from datetime import date
from pathlib import Path
from typing import Any

from .discovery import discover_jobs
from .manual import import_manual_jobs, parse_alert_text
from .reports import DailyReport
from .resume import build_profile, extract_pdf_text
from .sources import load_sources
from .storage import JobStore
from .verify import verify_sources
from .workflow import prepare_job_assets, prepare_suitable_jobs

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "sources.json"
DEFAULT_DATABASE = PROJECT_ROOT / "data" / "careerpilot.sqlite3"
DEFAULT_REPORT_DIR = PROJECT_ROOT / "reports"


def run_discovery(config_path: str | Path, database_path: str | Path, *, verify_links: bool = True) -> int:
    from .refresh import refresh_jobs

    result = refresh_jobs(
        config_path, database_path, verify_links=verify_links, discovery_runner=discover_jobs,
    )
    print(f"Raw source records: {result['raw_records']}")
    print(f"Eligible jobs found: {result['eligible_jobs']}")
    print(f"Priority jobs: {result['priority_jobs']}")
    print(f"New jobs stored: {result['new_jobs']}")
    print(f"Expired jobs removed: {result['expired_removed']}")
    print("Applications submitted: 0")
    print("Jobs found per source:")
    for name, count in sorted(result["source_counts"].items(), key=lambda pair: -pair[1]):
        if count:
            print(f"- {name}: {count}")
    print("Rejections by reason:")
    for reason, count in sorted(result["rejections"].items(), key=lambda pair: -pair[1]):
        print(f"- {reason}: {count}")
    for error in result["errors"]:
        print(f"Source warning: {error}")
    return result["new_jobs"]


def run_report(
    database_path: str | Path,
    report_dir: str | Path | None = None,
    *,
    report_date: date | None = None,
) -> Path:
    path = DailyReport(
        JobStore(database_path), report_dir or DEFAULT_REPORT_DIR,
        state_path=(Path(database_path).expanduser().parent / "last_refresh.json"),
    ).generate(report_date)
    print(f"Daily report: {path}")
    return path


def run_extract(
    cv_pdf: str | Path,
    cv_text_path: str | Path | None = None,
    profile_path: str | Path | None = None,
) -> dict[str, Any]:
    pdf_path = Path(cv_pdf).expanduser()
    text = extract_pdf_text(pdf_path)
    text_path = Path(cv_text_path).expanduser() if cv_text_path else pdf_path.with_suffix(".txt")
    text_path.parent.mkdir(parents=True, exist_ok=True)
    text_path.write_text(text, encoding="utf-8")

    profile = build_profile(text)
    profile_file = Path(profile_path).expanduser() if profile_path else pdf_path.parent / "profile.json"
    profile_file.parent.mkdir(parents=True, exist_ok=True)
    profile_file.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"CV text: {text_path}")
    print(f"Profile: {profile_file}")
    print(f"Candidate: {profile['full_name'] or 'not found'}")
    return profile


def run_prepare_all(
    database_path: str | Path,
    cv_path: str | Path,
    profile_path: str | Path | None = None,
    *,
    min_score: int = 70,
) -> dict[str, Any]:
    cv_file = Path(cv_path).expanduser()
    cv_text = extract_pdf_text(cv_file) if cv_file.suffix.lower() == ".pdf" else cv_file.read_text(encoding="utf-8")
    profile = {}
    if profile_path:
        profile = json.loads(Path(profile_path).expanduser().read_text(encoding="utf-8"))
    priority_days = int(
        json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8")).get("priority_age_days", 15)
    )
    result = prepare_suitable_jobs(
        JobStore(database_path), cv_text, profile, min_score=min_score,
        priority_window_days=priority_days,
    )
    print(f"Jobs scored locally: {result['scored']}")
    print(f"Material packs prepared: {result['prepared']}")
    print("Applications submitted: 0")
    return result


def run_prepare(
    database_path: str | Path,
    job_id: int,
    cv_path: str | Path,
    profile_path: str | Path | None = None,
    *,
    model_config: str | Path | None = None,
    policy_path: str | Path | None = None,
) -> dict[str, Any]:
    cv_text = Path(cv_path).expanduser().read_text(encoding="utf-8")
    profile = {}
    if profile_path:
        profile = json.loads(Path(profile_path).expanduser().read_text(encoding="utf-8"))
    assets = prepare_job_assets(
        JobStore(database_path),
        int(job_id),
        cv_text,
        profile,
        model_config=model_config,
        policy_path=policy_path,
    )
    print(f"Prepared assets for job {job_id}; match score: {assets['analysis'].get('match_score', 0)}/100")
    print(f"Application status: {assets['application_status']}")
    print("Applications submitted: 0")
    return assets


def run_import_links(database_path: str | Path, links_path: str | Path, *, web: bool = False,
                     gmail_export: bool = False) -> dict[str, Any]:
    """Import user-supplied job links from JSON, CSV or a plain-text alert file."""
    path = Path(links_path).expanduser()
    suffix = path.suffix.lower()
    source = "Web research" if web else "manual"
    if gmail_export:
        from .alerts import MAX_GMAIL_EXPORT_BYTES, parse_gmail_export

        with path.open("rb") as stream:
            records = parse_gmail_export(stream.read(MAX_GMAIL_EXPORT_BYTES + 1))
        source = "Email alert"
    elif suffix == ".eml":
        from .alerts import MAX_EMAIL_BYTES, parse_eml

        if web:
            raise ValueError("Web imports require a structured vacancy file, not email")
        with path.open("rb") as stream:
            records = parse_eml(stream.read(MAX_EMAIL_BYTES + 1))
        source = "Email alert"
    elif suffix == ".json":
        text = path.read_text(encoding="utf-8")
        payload = json.loads(text)
        records = payload.get("jobs", []) if isinstance(payload, dict) else payload
    elif suffix == ".csv":
        text = path.read_text(encoding="utf-8")
        records = list(csv.DictReader(text.splitlines()))
    else:
        records = parse_alert_text(path.read_text(encoding="utf-8"))
    result = import_manual_jobs(JobStore(database_path), records, source=source)
    print(f"Manual jobs imported: {result['imported']}")
    for problem in result["errors"] + result["skipped"]:
        print(f"Manual import skipped: {problem}")
    print("Applications submitted: 0")
    return result


def run_list_sources(config_path: str | Path) -> int:
    sources = load_sources(config_path)
    for source in sources:
        mode = "manual" if str(source.get("type")).lower() == "manual" else "automatic"
        print(f"- {source['name']} | {mode} | {source.get('type')} | "
              f"enabled={source['enabled']}")
    print(f"Configured sources: {len(sources)}")
    return len(sources)


def run_verify_sources(
    config_path: str | Path, output_path: str | Path | None = None,
) -> dict[str, Any]:
    path = Path(output_path).expanduser() if output_path else PROJECT_ROOT / "data" / "source_verification.json"
    result = verify_sources(config_path, path)
    summary = result["summary"]
    print(f"Sources configured: {summary['configured']}")
    print(f"Verified automatic feeds: {summary['verified']}")
    print(f"Failed automatic feeds: {summary['failed']}")
    print(f"Manual-only sources: {summary['manual']}")
    print(f"Verification record: {path}")
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Discover fresh entry-level IT/AI jobs in the UAE.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="JSON source configuration")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE, help="SQLite database path")
    parser.add_argument(
        "--no-verify-links",
        action="store_true",
        help="Skip application URL checks (offline tests only; never use for normal discovery)",
    )
    parser.add_argument("--report", action="store_true", help="Generate the daily report instead of discovering jobs")
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORT_DIR, help="Directory for daily reports")
    parser.add_argument("--prepare-job", type=int, help="Job ID whose assets should be prepared locally")
    parser.add_argument("--cv", type=Path, help="Plain-text CV used with --prepare-job")
    parser.add_argument("--profile", type=Path, help="Optional JSON profile used with --prepare-job")
    parser.add_argument("--extract-cv", type=Path, help="Extract text and profile from a local CV PDF")
    parser.add_argument("--cv-text", type=Path, help="Output path for extracted CV text")
    parser.add_argument("--prepare-all", action="store_true", help="Score all stored jobs and prepare suitable material packs")
    parser.add_argument("--score-jobs", action="store_true", help="Score a bounded batch locally without discovery or drafting")
    parser.add_argument("--score-limit", type=int, default=10, help="Maximum jobs scored per batch (default: 10)")
    parser.add_argument("--min-score", type=int, default=70, help="Minimum match score for --prepare-all")
    parser.add_argument("--import-links", type=Path, help="Import user-supplied job links (JSON, CSV or alert text)")
    parser.add_argument("--import-alerts", type=Path, help="Import a local .eml or text alert without reading an inbox")
    parser.add_argument("--import-web", type=Path, help="Import individually researched official vacancy URLs from JSON or CSV")
    parser.add_argument("--import-gmail-export", type=Path, help="Import local Gmail raw-message JSON without accessing Gmail")
    parser.add_argument("--list-sources", action="store_true", help="List configured sources and access modes")
    parser.add_argument("--verify-sources", action="store_true", help="Probe configured public feeds once and record status")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.import_gmail_export is not None:
        run_import_links(args.database, args.import_gmail_export, gmail_export=True)
    elif args.import_web is not None:
        run_import_links(args.database, args.import_web, web=True)
    elif args.import_links is not None or args.import_alerts is not None:
        run_import_links(args.database, args.import_links or args.import_alerts)
    elif args.list_sources:
        run_list_sources(args.config)
    elif args.verify_sources:
        run_verify_sources(args.config)
    elif args.extract_cv is not None:
        run_extract(args.extract_cv, args.cv_text, args.profile)
    elif args.score_jobs:
        from .refresh import score_stored_jobs

        if not args.cv:
            raise SystemExit("--cv is required with --score-jobs")
        if args.score_limit < 1:
            raise SystemExit("--score-limit must be positive")
        priority_days = int(json.loads(args.config.read_text(encoding="utf-8")).get("priority_age_days", 15))
        scored = score_stored_jobs(args.database, args.cv, limit=args.score_limit, priority_window_days=priority_days)
        print(f"Jobs scored locally: {scored}")
        print("Applications submitted: 0")
    elif args.prepare_all:
        if not args.cv:
            raise SystemExit("--cv is required with --prepare-all")
        run_prepare_all(args.database, args.cv, args.profile, min_score=args.min_score)
    elif args.prepare_job is not None:
        if not args.cv:
            raise SystemExit("--cv is required with --prepare-job")
        run_prepare(args.database, args.prepare_job, args.cv, args.profile)
    elif args.report:
        run_report(args.database, args.report_dir)
    else:
        run_discovery(args.config, args.database, verify_links=not args.no_verify_links)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
