"""Source registry helpers for the configured public feeds and manual portals.

The registry never replaces existing configuration. It only normalizes each
source with display/management metadata so the dashboard, CLI and discovery
pipeline can treat automatic and manual sources consistently.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable


AUTOMATIC_TYPES = frozenset({
    "arbeitnow", "jobicy", "greenhouse", "lever", "ashby", "workable",
    "recruitee", "smartrecruiters", "rss", "teamtailor",
})
DEFAULT_CATEGORY_BY_TYPE = {
    "arbeitnow": "portal", "jobicy": "portal", "manual": "portal",
}


def load_sources(config_path: str | Path) -> list[dict[str, Any]]:
    """Read source config and add missing management fields in place."""
    config = json.loads(Path(config_path).expanduser().read_text(encoding="utf-8"))
    sources = [dict(source) for source in config.get("sources", []) if isinstance(source, dict)]
    for source in sources:
        source.setdefault("company", "")
        source.setdefault("url", "")
        source.setdefault("notes", "")
        source.setdefault("verified_at", "")
        source.setdefault("mode", source_mode(source))
        source.setdefault("category", DEFAULT_CATEGORY_BY_TYPE.get(
            str(source.get("type") or "").lower(), "company",
        ))
        source.setdefault("enabled", True)
        source["enabled"] = bool(source["enabled"])
    return sources


def source_mode(source: dict[str, Any]) -> str:
    """Return 'manual' for sources that must be opened by a human."""
    kind = str(source.get("type") or "").lower()
    if kind == "manual" or str(source.get("mode") or "").lower() == "manual":
        return "manual"
    return "automatic"


def apply_enabled_overrides(
    sources: Iterable[dict[str, Any]], overrides: dict[str, bool],
) -> list[dict[str, Any]]:
    """Apply stored user settings without mutating the loaded config objects."""
    result = []
    for source in sources:
        updated = dict(source)
        name = str(updated.get("name") or "")
        if name in overrides:
            updated["enabled"] = bool(overrides[name])
        result.append(updated)
    return result


def summarize_sources(sources: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Count configured, automatic, manual and enabled sources."""
    items = list(sources)
    automatic = [source for source in items if source_mode(source) == "automatic"]
    manual = [source for source in items if source_mode(source) == "manual"]
    enabled = [source for source in items if source.get("enabled", True)]
    return {
        "total": len(items),
        "automatic": len(automatic),
        "manual": len(manual),
        "enabled": len(enabled),
        "enabled_automatic": sum(1 for source in enabled if source_mode(source) == "automatic"),
        "disabled": len(items) - len(enabled),
    }


def _feed_key(source: dict[str, Any]) -> tuple[str, str] | None:
    kind = str(source.get("type") or "").lower()
    if kind == "manual":
        return None
    token = (
        source.get("board") or source.get("site") or source.get("org")
        or source.get("account") or source.get("url") or ""
    )
    return (kind, str(token).strip().casefold().rstrip("/"))


def validate_sources(sources: Iterable[dict[str, Any]]) -> list[str]:
    """Report duplicate names or duplicated automatic feed tokens."""
    errors: list[str] = []
    names: set[str] = set()
    keys: set[tuple[str, str]] = set()
    for source in sources:
        name = str(source.get("name") or "").strip()
        if not name:
            errors.append("source without a name")
            continue
        if name.casefold() in names:
            errors.append(f"duplicate source name: {name}")
        names.add(name.casefold())
        key = _feed_key(source)
        if key is not None and key in keys:
            errors.append(f"duplicate {key[0]} board/token: {key[1]}")
        if key is not None:
            keys.add(key)
    return errors
