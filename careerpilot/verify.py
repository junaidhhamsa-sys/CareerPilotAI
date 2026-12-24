"""Verify configured sources without scraping restricted pages.

Automatic sources are checked by reading their public feed/ATS endpoint once.
Manual sources are reported as human-access-only; no automated request is made
against portals that gate content behind login, bot checks or site terms.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .discovery import fetch_source
from .sources import load_sources, source_mode


def verify_sources(
    config_path: str | Path,
    output_path: str | Path | None = None,
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Probe every configured source once and write a verification record."""
    sources = load_sources(config_path)
    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results: list[dict[str, Any]] = []
    for source in sources:
        name = str(source.get("name") or "source")
        record: dict[str, Any] = {
            "name": name,
            "type": str(source.get("type") or ""),
            "company": str(source.get("company") or ""),
            "category": str(source.get("category") or "company"),
            "mode": source_mode(source),
            "url": str(source.get("url") or ""),
            "status": "failed",
            "records": 0,
            "reason": "",
            "verified_at": checked_at,
        }
        if record["mode"] == "manual":
            record["status"] = "manual"
            record["reason"] = "Human access only: no permitted public feed or automated access"
            results.append(record)
            continue
        try:
            records = fetch_source(source, timeout=timeout)
            record["records"] = len(records)
            record["status"] = "verified"
        except Exception as exc:
            record["reason"] = f"{type(exc).__name__}: {exc}"
        results.append(record)

    summary = {
        "configured": len(results),
        "verified": sum(1 for item in results if item["status"] == "verified"),
        "failed": sum(1 for item in results if item["status"] == "failed"),
        "manual": sum(1 for item in results if item["status"] == "manual"),
        "checked_at": checked_at,
    }
    output: dict[str, Any] = {"summary": summary, "sources": results}
    if output_path is not None:
        path = Path(output_path).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    return output
