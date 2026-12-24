"""Job-description analysis and CV matching orchestration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any, Protocol

from .discovery import PRIORITY_AGE_DAYS
from .resume import KNOWN_SKILL_TOKENS


PRIORITY_WINDOW_DAYS = PRIORITY_AGE_DAYS
SCORING_CRITERIA_SUMMARY = (
    "Scoring criteria: local-model judgement, capped by verified CV/job skill overlap: "
    "40 points baseline for an eligible early-career UAE role + up to 55 points "
    "for job skills literally present in the CV. The model supplies the qualitative "
    "matches, gaps and summary; no skill is credited unless it appears in the CV."
)


class AnalyzerClient(Protocol):
    def analyze(self, cv_text: str, title: str, location: str, description: str = "") -> dict[str, Any]: ...


def _parse_posted_at(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


DESCRIPTION_STOPWORDS = {
    "and", "for", "with", "from", "role", "team", "years", "year", "experience",
    "required", "preferred", "ability", "knowledge", "skills", "strong", "working",
    "candidate", "join", "details", "must", "have", "our", "the", "you", "will",
}


def _contains_skill(token: str, text: str) -> bool:
    pattern = r"(?<![\w+#.])" + re.escape(token) + r"(?![\w+#.])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def score_evidence(cv_text: str, title: str, description: str) -> dict[str, Any]:
    """Compute a deterministic, auditable ceiling from literal CV/job skill overlap."""
    job_text = f"{title} {description}"
    job_skills = [token for token in KNOWN_SKILL_TOKENS if _contains_skill(token, job_text)]
    cv_skills = [token for token in KNOWN_SKILL_TOKENS if _contains_skill(token, cv_text)]
    verified = [token for token in job_skills if token in cv_skills]
    if not job_skills or not cv_skills:
        return {
            "verified_skills": [], "job_skills": job_skills, "coverage": None,
            "evidence_score": None, "ceiling": None,
        }
    coverage = round(100 * len(verified) / len(job_skills))
    return {
        "verified_skills": verified,
        "job_skills": job_skills,
        "coverage": coverage,
        "evidence_score": coverage,
        "ceiling": min(100, 40 + round(55 * coverage / 100)),
    }


def _score_criteria(
    evidence: dict[str, Any], model_score: int, final_score: int, adjusted: bool,
) -> str:
    parts = [SCORING_CRITERIA_SUMMARY]
    if evidence["ceiling"] is None:
        parts.append(
            "No verifiable skill tokens were available in both texts, so the "
            f"local-model score {model_score} was retained (no cap applied)."
        )
    else:
        parts.append(
            "Verified skills: "
            + (", ".join(evidence["verified_skills"]) or "none")
            + f" ({len(evidence['verified_skills'])}/{len(evidence['job_skills'])} "
            f"recognized job skills; {evidence['coverage']}% coverage)."
        )
        parts.append(
            f"Evidence cap {evidence['ceiling']}/100; local-model score {model_score} "
            f"-> final {final_score}"
            + (" (capped: the model overstated verified evidence)." if adjusted
               else " (no cap needed).")
        )
    return " ".join(parts)


def _gap_quotes_cv(gap: str, cv_lower: str) -> bool:
    """Detect gaps that merely restate CV text (small models often do this)."""
    words = [
        token for token in re.findall(r"[A-Za-z0-9+#./-]{4,}", gap.casefold())
        if token not in DESCRIPTION_STOPWORDS
    ]
    if not words:
        return False
    hits = sum(1 for token in words if token in cv_lower)
    return hits / len(words) >= 0.6


def _filter_gaps(gaps: Any, cv_text: str, job_description: str) -> list[str]:
    cv_lower = cv_text.casefold()
    present = [token for token in KNOWN_SKILL_TOKENS if token.casefold() in cv_lower]
    description_tokens = {
        token.casefold()
        for token in re.findall(r"[A-Za-z0-9+#./-]{3,}", job_description)
        if token.casefold() not in DESCRIPTION_STOPWORDS
    }
    cleaned: list[str] = []
    seen: set[str] = set()
    for gap in list(gaps or []):
        text = str(gap)
        lower = text.casefold()
        if any(token.casefold() in lower for token in present):
            continue
        if _gap_quotes_cv(lower, cv_lower):
            continue
        if description_tokens and not any(token in lower for token in description_tokens):
            continue
        if lower in seen:
            continue
        cleaned.append(text)
        seen.add(lower)
    return cleaned


def _safe_summary(
    model_summary: str,
    matches: list[str],
    gaps: list[str],
    removed_gaps: list[str],
) -> str:
    removed_tokens = {
        token.casefold()
        for gap in removed_gaps
        for token in re.findall(r"[A-Za-z0-9+#./-]{4,}", str(gap))
        if token.casefold() not in DESCRIPTION_STOPWORDS
    }
    summary = str(model_summary or "")
    if removed_tokens and any(token in summary.casefold() for token in removed_tokens):
        shown_matches = ", ".join(matches[:5]) if matches else "none listed"
        if gaps:
            shown_gaps = ", ".join(gaps[:5])
            return f"CV matches: {shown_matches}. Job-relevant gaps: {shown_gaps}."
        return f"CV matches: {shown_matches}. No job-relevant gaps detected."
    return summary


class JobAnalyzer:
    def __init__(self, client: AnalyzerClient, *, priority_window_days: int = PRIORITY_WINDOW_DAYS):
        self.client = client
        self.priority_window_days = priority_window_days

    def analyze_job(
        self,
        cv_text: str,
        job: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        title = str(job.get("title") or "")
        location = str(job.get("location") or "")
        description = str(job.get("description") or "")
        model_result = self.client.analyze(cv_text, title, location, description)
        try:
            model_score = max(0, min(100, int(model_result.get("match_score", 0))))
        except (TypeError, ValueError):
            model_score = 0
        evidence = score_evidence(cv_text, title, description)
        ceiling = evidence["ceiling"]
        score = min(model_score, ceiling) if ceiling is not None else model_score
        adjusted = ceiling is not None and score < model_score
        criteria = _score_criteria(evidence, model_score, score, adjusted)
        raw_gaps = list(model_result.get("gaps") or [])
        matches = list(model_result.get("matches") or [])
        gaps = _filter_gaps(raw_gaps, cv_text, description)
        removed_gaps = [gap for gap in raw_gaps if str(gap) not in gaps]
        posted_at = _parse_posted_at(job.get("posted_at"))
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        age = now.astimezone(timezone.utc) - posted_at if posted_at else None
        priority_recent = bool(
            age is not None and timedelta(0) <= age <= timedelta(days=self.priority_window_days)
        )
        return {
            "company": str(job.get("company") or ""),
            "title": title,
            "location": location,
            "match_score": score,
            "matches": matches,
            "gaps": gaps,
            "summary": _safe_summary(str(model_result.get("summary") or ""), matches, gaps, removed_gaps),
            "priority_recent": priority_recent,
            "evidence_score": evidence["evidence_score"],
            "verified_skills": evidence["verified_skills"],
            "score_adjusted": adjusted,
            "score_criteria": criteria,
        }
