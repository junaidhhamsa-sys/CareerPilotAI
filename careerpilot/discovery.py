"""Fetch, normalize, screen, and verify UAE IT job listings.

Only public job feeds, official ATS APIs, and official job boards are used
here. A configured source can be Arbeitnow, Jobicy, Greenhouse, Lever, Ashby,
or Workable. Broad discovery keeps all IT seniority levels and verifies older
vacancies against official ATS evidence. Legacy early-career modes remain available.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import ipaddress
import json
import re
import socket
import time
import xml.etree.ElementTree as ET
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .sources import source_mode


USER_AGENT = "CareerPilotAI/0.1 (personal job discovery; contact: local user)"
DEFAULT_MAX_AGE_DAYS = 30
PRIORITY_AGE_DAYS = 15
DEFAULT_REQUEST_TIMEOUT = 12.0
DEFAULT_RETRIES = 2
MAX_FEED_BYTES = 16 * 1024 * 1024
MIN_REQUEST_INTERVAL = 0.2  # polite per-host rate limit, seconds

UAE_LOCATION_RE = re.compile(
    r"\b(?:UAE|U\.A\.E\.|United Arab Emirates|Dubai|Abu Dhabi|Sharjah|"
    r"Ajman|Fujairah|Ras Al Khaimah|RAK|Umm Al Quwain|UAQ|Al Ain)\b",
    re.IGNORECASE,
)
ROLE_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bAI\s+(?:Engineer|Developer|Specialist)\b",
        r"\bArtificial Intelligence\b",
        r"\b(?:Machine Learning|ML)\s+(?:Engineer|Developer|Specialist)\b",
        r"\bMachine Learning\b|\bAI\s*/\s*ML\b|\bAI\s+and\s+ML\b",
        r"\bGenerative AI\b|\bGenAI\b|\bNLP\b|\bNatural Language Processing\b|\bLLM\b",
        r"\bAI\s+Agent\b|\bAI\s+Automation\b|\bComputer Vision\b|\bPrompt Engineer\b",
        r"\bData Scientist\b|\bData Science\b|\bData Engineer\b|\bData Engineering\b",
        r"\bData Analyst\b|\bBusiness Analyst\b|\bBusiness Systems Analyst\b",
        r"\bPython Developer\b|\bPython Engineer\b",
        r"\bSoftware Engineer\b|\bSoftware Engineering\b|\bSoftware Developer\b",
        r"\bBackend Developer\b|\bBack[- ]End Engineer\b|\bFull[ -]?Stack (?:Developer|Engineer)\b",
        r"\bCloud Engineer\b|\bDevOps Engineer\b|\bPlatform Engineer\b",
        r"\bSoftware Tester\b|\bQA (?:Tester|Engineer|Analyst)\b|\bTest Engineer\b",
        r"\bIT Support\b|\bHelp ?desk\b|\bDesktop Support\b|\bIT Technician\b",
        r"\bGraduate (?:technology|engineering|digital|IT)\s+"
        r"(?:programme|program|scheme)\b|\bTechnology Graduate\b",
    )
)
# Listings that are closed, restricted to people who cannot apply, or carry
# scam-style recruitment signals are dropped before any scoring.
EXPIRED_RE = re.compile(
    r"\b(?:position|role|vacancy|job)\s+(?:has\s+)?(?:been\s+)?"
    r"(?:closed|expired|filled)\b|\bno longer (?:available|accepting)\b"
    r"|\b(applications? closed|this job has ended)\b",
    re.IGNORECASE,
)
_POSTING_CLOSED = re.compile(
    r"\b(?:this (?:job|position|vacancy|role|posting) (?:is no longer available|"
    r"has been (?:filled|closed)|is (?:closed|filled)|has expired)|"
    r"(?:we are )?no longer accepting applications(?: for this (?:job|position|vacancy|role))?|"
    r"applications? (?:for this (?:job|position|vacancy|role) )?(?:are|is|have been) closed)\b", re.I,
)
NATIONALITY_RESTRICTION_RE = re.compile(
    r"\b(?:UAE|Emirati) nationals? only\b|\b(?:locals?|citizens?) only\b"
    r"|\b(?:male|female) candidates? only\b|\bonly (?:male|female) applicants\b"
    r"|\bmust be a (?:UAE|Emirati) national\b",
    re.IGNORECASE,
)
SUSPICIOUS_RE = re.compile(
    r"\b(?:recruitment|processing|placement|registration|training)\s+fee\b"
    r"|\bpay (?:a|the|to) (?:fee|work|agent)\b|\bguaranteed (?:job|placement)\b"
    r"|\bsend money\b|\bwhatsapp only\b|\btelegram only\b"
    r"|\bno cv required\b|\bwithout an interview\b",
    re.IGNORECASE,
)
EXPERIENCE_YEARS_RE = re.compile(
    r"\b(?:(?:minimum|at least|more than)\s+)?(\d{1,2})\s*\+?\s*"
    r"(?:years?|yrs?)\s+(?:of\s+)?"
    r"(?:relevant\s+|professional\s+|work\s+|prior\s+|minimum\s+|preferred\s+)?experience\b",
    re.IGNORECASE,
)


class ManualSourceError(RuntimeError):
    """Raised for registered portals that require human access."""


class _SourceBlocked(URLError):
    """A local policy decision or an observed access barrier, never a retry signal."""


class _FeedTooLarge(ValueError):
    pass


def _source_failure(exc: Exception) -> tuple[str, str]:
    """Classify with fixed labels, without exporting exception or response text."""
    if isinstance(exc, _SourceBlocked):
        return "blocked", exc.reason
    if isinstance(exc, HTTPError):
        if exc.headers and exc.headers.get("cf-mitigated", "").lower() == "challenge":
            return "blocked", "bot_challenge"
        reason = {401: "authentication_required", 403: "access_denied", 407: "authentication_required",
                  429: "rate_limited", 451: "access_denied"}.get(exc.code)
        if reason:
            return "blocked", reason
        return "error", ("server_error" if exc.code >= 500 else
                         "endpoint_not_found" if exc.code in {404, 410} else "http_error")
    if isinstance(exc, TimeoutError) or (isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError)):
        return "error", "timeout"
    if isinstance(exc, OSError):
        return "error", "transport_error"
    if isinstance(exc, _FeedTooLarge):
        return "error", "response_too_large"
    if isinstance(exc, (ValueError, TypeError, AttributeError, KeyError)):
        return "error", "invalid_response"
    return "error", "source_error"


EXPERIENCE_CATEGORIES = (
    "Internship", "Trainee", "0-1 years", "1 year",
    "Fresher / graduate", "Junior", "Entry level", "Not specified",
)
INTERNSHIP_RE = re.compile(r"\bintern(?:ship|s)?\b", re.IGNORECASE)
TRAINEE_RE = re.compile(r"\b(?:trainee|apprentice)(?:ship)?s?\b", re.IGNORECASE)
ZERO_TO_ONE_YEAR_RE = re.compile(
    r"\b0\s*(?:-|–|to)\s*1\s*\+?\s*(?:years?|yrs?)"
    r"(?:\s+of\s+experience)?(?:\s+(?:preferred|required|minimum))?\b",
    re.IGNORECASE,
)
ONE_YEAR_RE = re.compile(
    r"\b(?:1|one)\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?"
    r"(?:relevant\s+|professional\s+|work\s+|prior\s+)?experience"
    r"(?:\s+(?:preferred|required|minimum))?\b"
    r"|\b(?:1|one)\s*(?:-|to)\s*(?:2|two)\s+years?\b",
    re.IGNORECASE,
)
FRESHER_RE = re.compile(
    r"\bfreshers?\b|\bfresh\s+grad(?:uate)?s?\b|\bnew\s+grad(?:uate)?s?\b"
    r"|\brecent(?:ly)?\s+graduat\w*\b|\bgraduates?\b"
    r"|\bno\s+(?:prior\s+|previous\s+)?experience\b"
    r"|\bexperience\s+not\s+required\b",
    re.IGNORECASE,
)
JUNIOR_RE = re.compile(r"\b(?:junior|jr\.?|early[ -]career)\b", re.IGNORECASE)
ENTRY_RE = re.compile(r"\b(?:entry[ -]level|associate|graduate\s+program(?:me)?)\b", re.IGNORECASE)
ENTRY_LEVEL_RE = re.compile(
    r"\b(?:junior|jr\.?|graduate|fresh\s+graduate|entry[ -]level|intern(?:ship)?|"
    r"trainee|apprentice(?:ship)?|early[ -]career|associate|freshers?|new\s+grad)\b|"
    r"\b0\s*(?:-|to)\s*[123]\s+years?\b|"
    r"\b[0-3]\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?experience\b|"
    r"\b(?:one|1)\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?experience\b|"
    r"\brecent(?:ly)?\s+graduat\w*\b|"
    r"\bno\s+(?:prior\s+|previous\s+)?experience\b",
    re.IGNORECASE,
)
SENIOR_TITLE_RE = re.compile(
    r"\b(?:senior|sr\.?|lead|principal|staff|director|manager|head of|chief)\b",
    re.IGNORECASE,
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in {"script", "style", "template"}:
            self.hidden.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()

    def handle_data(self, data: str) -> None:
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def _plain_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    parser = _TextExtractor()
    try:
        parser.feed(text)
        text = " ".join(parser.parts)
    except Exception:
        pass
    return re.sub(r"\s+", " ", text).strip()


def _parse_datetime(value: Any, *, milliseconds: bool = False) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
            stamp = float(value)
            if milliseconds or stamp > 10_000_000_000:
                stamp /= 1000
            return datetime.fromtimestamp(stamp, tz=timezone.utc)
        if isinstance(value, datetime):
            parsed = value
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (OverflowError, OSError, TypeError, ValueError):
        return None


def _normalize_now(now: datetime | None) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def days_since_posting(value: Any, *, now: datetime | None = None) -> int | None:
    """Return whole days since a posting date, or None when the date is unusable."""
    posted = value if isinstance(value, datetime) else _parse_datetime(value)
    if posted is None:
        return None
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=timezone.utc)
    return max(0, (_normalize_now(now) - posted.astimezone(timezone.utc)).days)


def is_priority_posting(
    value: Any, *, now: datetime | None = None, priority_days: int = PRIORITY_AGE_DAYS,
) -> bool:
    """True for postings inside the priority window (inclusive lower bound)."""
    posted = value if isinstance(value, datetime) else _parse_datetime(value)
    if posted is None:
        return False
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=timezone.utc)
    age = _normalize_now(now) - posted.astimezone(timezone.utc)
    return timedelta(0) <= age <= timedelta(days=priority_days)


def extract_experience_requirement(text: str) -> str:
    """Return the clearest stated experience requirement, for display only."""
    text = str(text or "")
    for pattern in (
        ZERO_TO_ONE_YEAR_RE, ONE_YEAR_RE, INTERNSHIP_RE, TRAINEE_RE,
        FRESHER_RE, JUNIOR_RE, ENTRY_RE,
    ):
        match = pattern.search(text)
        if match:
            return re.sub(r"\s+", " ", match.group(0)).strip()
    return "Not specified"


def classify_experience(title: str, description: str = "") -> str:
    """Map a posting to one stable early-career category for dashboard filtering."""
    text = f"{title} {description}"
    if INTERNSHIP_RE.search(text):
        return "Internship"
    if TRAINEE_RE.search(text):
        return "Trainee"
    if ZERO_TO_ONE_YEAR_RE.search(text):
        return "0-1 years"
    if ONE_YEAR_RE.search(text):
        return "1 year"
    if FRESHER_RE.search(text):
        return "Fresher / graduate"
    if JUNIOR_RE.search(text):
        return "Junior"
    if ENTRY_RE.search(text):
        return "Entry level"
    return "Not specified"


def exceeds_entry_experience(text: str) -> bool:
    """True when a stated minimum experience requirement is above 2 years."""
    for match in EXPERIENCE_YEARS_RE.finditer(str(text or "")):
        try:
            years = int(match.group(1))
        except (TypeError, ValueError):
            continue
        if years >= 3:
            return True
    return False


def normalize_apply_url(url: str) -> str:
    """Canonical form used to deduplicate the same vacancy across portals."""
    parts = urlsplit(str(url or "").strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return str(url or "").strip().casefold()
    host = parts.hostname.casefold()
    if host.startswith("www."):
        host = host[4:]
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/")
    query = [
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=False)
        if not key.casefold().startswith(("utm_", "fbclid", "gclid", "ref", "source"))
    ]
    return urlunsplit((parts.scheme.casefold(), host, path, urlencode(sorted(query)), ""))


@dataclass(frozen=True)
class Job:
    company: str
    title: str
    location: str
    application_url: str
    job_url: str
    description: str
    posted_at: datetime | None
    source: str
    employment_type: str = ""
    application_url_verified: bool = False
    salary: str = ""
    verification_status: str = "not_checked"
    last_verified_at: datetime | None = None
    required_skills: tuple[str, ...] = ()
    category: str = ""
    eligibility: str = ""
    experience: str = ""
    publicly_listed: bool = True

    def is_priority_recent(
        self, *, now: datetime | None = None, priority_days: int = PRIORITY_AGE_DAYS,
    ) -> bool:
        return is_priority_posting(self.posted_at, now=now, priority_days=priority_days)


def parse_greenhouse_job(raw: dict[str, Any], *, company: str) -> Job:
    location = raw.get("location") or {}
    if isinstance(location, dict):
        location = location.get("name", "")
    job_url = raw.get("absolute_url") or ""
    return Job(
        company=company or str(raw.get("company_name") or ""),
        title=str(raw.get("title") or "").strip(),
        location=str(location).strip(),
        application_url=job_url,
        job_url=job_url,
        description=_plain_text(raw.get("content") or raw.get("description")),
        posted_at=_parse_datetime(raw.get("updated_at") or raw.get("created_at")),
        source="greenhouse",
        employment_type=str(raw.get("employment_type") or ""),
    )


def parse_lever_job(raw: dict[str, Any], *, company: str) -> Job:
    categories = raw.get("categories") or {}
    return Job(
        company=company or str(raw.get("company") or ""),
        title=str(raw.get("text") or raw.get("title") or "").strip(),
        location=str(categories.get("location") or raw.get("location") or "").strip(),
        application_url=str(raw.get("applyUrl") or raw.get("hostedUrl") or raw.get("url") or ""),
        job_url=str(raw.get("hostedUrl") or raw.get("url") or ""),
        description=_plain_text(raw.get("descriptionPlain") or raw.get("description")),
        posted_at=_parse_datetime(raw.get("createdAt") or raw.get("created_at"), milliseconds=True),
        source="lever",
        employment_type=str(categories.get("commitment") or ""),
    )


def parse_arbeitnow_job(raw: dict[str, Any]) -> Job:
    location = str(raw.get("location") or "")
    if raw.get("remote") and "remote" not in location.lower():
        location = f"{location}, Remote".strip(", ")
    job_url = str(raw.get("url") or "")
    return Job(
        company=str(raw.get("company_name") or raw.get("company") or ""),
        title=str(raw.get("title") or "").strip(),
        location=location,
        application_url=str(raw.get("apply_url") or raw.get("applyUrl") or job_url),
        job_url=job_url,
        description=_plain_text(raw.get("description") or raw.get("jobDescription")),
        posted_at=_parse_datetime(raw.get("created_at")),
        source="arbeitnow",
        employment_type=str(raw.get("job_types") or raw.get("job_type") or ""),
    )


def parse_jobicy_job(raw: dict[str, Any]) -> Job:
    job_url = str(raw.get("url") or "")
    return Job(
        company=str(raw.get("companyName") or raw.get("company") or ""),
        title=str(raw.get("jobTitle") or raw.get("title") or "").strip(),
        location=str(raw.get("jobGeo") or raw.get("location") or "").strip(),
        application_url=str(raw.get("applyUrl") or job_url),
        job_url=job_url,
        description=_plain_text(raw.get("jobDescription") or raw.get("jobExcerpt") or raw.get("description")),
        posted_at=_parse_datetime(raw.get("pubDate") or raw.get("postedAt")),
        source="jobicy",
        employment_type=", ".join(raw.get("jobType") or []) if isinstance(raw.get("jobType"), list) else str(raw.get("jobType") or ""),
    )


def parse_ashby_job(raw: dict[str, Any], *, company: str) -> Job:
    job_url = str(raw.get("jobUrl") or raw.get("job_url") or "")
    location = str(raw.get("location") or "").strip()
    if raw.get("isRemote") and "remote" not in location.lower():
        location = f"{location}, Remote".strip(", ")
    return Job(
        company=company or str(raw.get("company") or ""),
        title=str(raw.get("title") or "").strip(),
        location=location,
        application_url=str(raw.get("applyUrl") or raw.get("applicationUrl") or job_url),
        job_url=job_url,
        description=_plain_text(raw.get("descriptionPlain") or raw.get("descriptionHtml")),
        posted_at=_parse_datetime(raw.get("publishedAt") or raw.get("published_at")),
        source="ashby",
        employment_type=str(raw.get("employmentType") or ""),
    )


def parse_workable_job(raw: dict[str, Any]) -> Job:
    """Map a Workable job-detail record from the public ATS markdown feed."""
    detail_url = str(raw.get("detail_url") or "")
    return Job(
        company=str(raw.get("company") or "").strip(),
        title=str(raw.get("title") or "").strip(),
        location=str(raw.get("location") or "").strip(),
        application_url=str(raw.get("apply_url") or "").strip(),
        job_url=str(raw.get("job_url") or detail_url).strip(),
        description=str(raw.get("description") or "").strip(),
        posted_at=_parse_datetime(raw.get("posted_at")),
        source="workable",
        employment_type=str(raw.get("employment_type") or "").strip(),
    )


def _parse_publication_date(value: Any) -> datetime | None:
    """Parse ISO timestamps and RFC 822 dates used by public job feeds."""
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)? UTC", value):
        value = value.removesuffix(" UTC") + "+00:00"
    parsed = _parse_datetime(value)
    if parsed is not None:
        return parsed
    try:
        parsed = parsedate_to_datetime(str(value))
    except (TypeError, ValueError, IndexError):
        return None
    if parsed is None:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def parse_recruitee_job(raw: dict[str, Any], *, company: str) -> Job:
    """Map a public Recruitee offer to a candidate listing."""
    job_url = str(raw.get("careers_url") or raw.get("url") or raw.get("careersUrl") or "")
    location = raw.get("location") or raw.get("city") or ""
    description = raw.get("description_html") or raw.get("descriptionHtml") or raw.get("description")
    return Job(
        company=company or str(raw.get("company") or ""),
        title=str(raw.get("title") or "").strip(),
        location=str(location).strip(),
        application_url=str(raw.get("careers_apply_url") or job_url),
        job_url=job_url,
        description=" ".join(filter(None, (_plain_text(description), _plain_text(raw.get("requirements"))))),
        posted_at=_parse_publication_date(raw.get("published_at") or raw.get("publishedAt") or raw.get("created_at")),
        source="recruitee",
        employment_type=str(raw.get("employment_type") or raw.get("employmentType") or raw.get("employment_type_code") or ""),
    )


def parse_smartrecruiters_job(raw: dict[str, Any], *, company: str) -> Job:
    """Map a public SmartRecruiters posting to a candidate listing."""
    location = _smartrecruiters_location(raw.get("location"))
    job_url = str(
        raw.get("applyUrl") or raw.get("postingUrl") or raw.get("publicUrl")
        or raw.get("url") or ""
    )
    company_record = raw.get("company") or {}
    employer = company if company else str(
        company_record.get("name") if isinstance(company_record, dict) else company_record or ""
    )
    description = raw.get("description") or raw.get("description_text") or raw.get("descriptionHtml")
    if not description:
        sections = (raw.get("jobAd") or {}).get("sections") or {}
        description = " ".join(
            str((section or {}).get("text") or "")
            for section in sections.values()
        ).strip()
    return Job(
        company=employer,
        title=str(raw.get("name") or raw.get("title") or "").strip(),
        location=str(location).strip(),
        application_url=job_url,
        job_url=str(raw.get("postingUrl") or raw.get("publicUrl") or job_url),
        description=_plain_text(description),
        posted_at=_parse_publication_date(
            raw.get("releasedDate") or raw.get("postedOn") or raw.get("posted_at")
        ),
        source="smartrecruiters",
        employment_type=str(raw.get("typeOfEmployment") or raw.get("employmentType") or ""),
    )


def _smartrecruiters_location(location: Any) -> str:
    if not isinstance(location, dict):
        return str(location or "").strip()
    country = str(location.get("country") or "").strip()
    if country.casefold() == "ae":
        country = "United Arab Emirates"
    full = str(location.get("fullLocation") or "").strip()
    if full:
        return f"{full}, {country}" if country and country.casefold() not in full.casefold() else full
    return ", ".join(filter(None, (str(location.get("city") or "").strip(),
                                   str(location.get("state") or "").strip(), country)))


def parse_generic_feed_job(
    raw: dict[str, Any], *, source_name: str, company: str, feed_type: str,
) -> Job:
    """Map an item from a public RSS/Atom careers feed without inventing data."""
    job_url = str(raw.get("link") or raw.get("url") or raw.get("guid") or "")
    return Job(
        company=company or str(raw.get("company") or ""),
        title=str(raw.get("title") or "").strip(),
        location=str(raw.get("location") or "").strip(),
        application_url=job_url,
        job_url=job_url,
        description=_plain_text(raw.get("description") or raw.get("summary") or raw.get("content")),
        posted_at=_parse_publication_date(
            raw.get("pubDate") or raw.get("published") or raw.get("updated") or raw.get("date")
        ),
        source=feed_type,
        employment_type=str(raw.get("employment_type") or ""),
    )


_UAE_ADVANCED = re.compile(
    r"\b(?:U\.?A\.?E\.?|United Arab Emirates|Dubai|Abu[ -]Dhabi|Abudhabi|"
    r"Sharjah|Ajman|Fujairah|Ras[ -]Al[ -]Khaimah|RAK|Umm[ -]Al[ -]Quwain|UAQ|"
    r"Al[ -]Ain|Jebel Ali|DIFC|DMCC|JLT|JAFZA|DAFZA|ADGM|Khalifa City|Masdar City|"
    r"Dubai Internet City|Dubai Silicon Oasis|Dubai Media City|Dubai Knowledge Park|Al Barsha|Dubai Marina|Business Bay|"
    r"مدينة دبي|دبي|أبو ظبي|أبوظبي|الشارقة|الإمارات(?: العربية المتحدة)?)\b",
    re.IGNORECASE,
)
_REMOTE_ONLY_LOCATION = re.compile(r"\s*(?:remote|hybrid|on[ -]?site|unspecified|n/?a|[-–—])?\s*", re.I)
_LOCATED_DESCRIPTION = re.compile(
    rf"(?:\b(?:based in|located in|work from|work in|location\s*:|job location\s*[:–-])\s*"
    rf"(?:the\s+)?(?:{_UAE_ADVANCED.pattern})|(?:{_UAE_ADVANCED.pattern})[ -]based\b)", re.I,
)
_ADDITIONAL_ROLES = re.compile(
    r"\b(?:AI|ML|Data|Analytics|Software|Technology|Technical|IT|Digital|Cyber(?:security)?|QA|"
    r"Quality Assurance|Cloud|DevOps|Python|Machine Learning)\s+"
    r"(?:Intern(?:ship)?|Trainee|Graduate|Analyst|Support|Technician|Developer|Engineer(?:ing)?|"
    r"Research(?:er|\s+Assistant)?|Automation|Associate|Specialist)\b|"
    r"\b(?:Applied (?:AI )?Scientist|Research (?:Engineer|Scientist)|MLOps|AIOps|RPA|Robotic Process Automation|"
    r"Business Intelligence|BI (?:Developer|Analyst|Engineer)|Data Analytics|Data Quality (?:Analyst|Engineer)|"
    r"Application Support|Service Desk|Technical Support|Systems? (?:Analyst|Engineer|Administrator)|"
    r"Network (?:Support|Engineer|Administrator)|Information Security (?:Analyst|Engineer)|"
    r"Frontend (?:Developer|Engineer)|Front[- ]End (?:Developer|Engineer)|Back[- ]End (?:Developer|Engineer)|"
    r"Web (?:Developer|Engineer)|Mobile (?:Developer|Engineer)|QA Automation|"
    r"Test Automation|Quality Assurance (?:Engineer|Analyst|Tester)|(?:Junior )?Programmer|"
    r"(?:API|FastAPI|Application|Automation) Developer|(?:Power BI|Reporting|MIS|Data Operations) (?:Developer|Analyst)|"
    r"IT Assistant|IT Executive|IT Coordinator|AI Research Intern|AI\s*(?:&|and)\s*Digital Innovation|"
    r"AI Application Development Engineer|Intelligent Automation Developer|"
    r"Graduate (?:AI|Data|Analytics|Software|Technology|Technical|IT|Digital|Cyber(?:security)?|QA|Cloud|DevOps))\b", re.I,
)
_ADVANCED_RESTRICTION = re.compile(
    r"\b(?:Emirati(?:s| nationals?)|UAE (?:nationals?|citizens?))\s*(?:only|required|mandatory)\b|"
    r"\b(?:restricted to|exclusive(?:ly)?(?: to| for)?|open only to|only (?:for|open to)|"
    r"must (?:be|hold))\s+(?:an?\s+)?(?:UAE national(?:s|ity)?|UAE citizenship|Emirati(?:s| nationals?)?)\b|"
    r"\b(?:must (?:already )?(?:hold|have)|requires?)\s+(?:an?\s+)?(?:active\s+)?security clearance\b|"
    r"\b(?:Emirat(?:i[sz]ation|isation)(?: role| hire| program(?:me)?)|(?:UAE National|Emirati)\s+Talent)\b", re.I,
)
_ADVANCED_SENIOR = re.compile(
    r"\b(?:mid(?:dle)?[ -](?:level|senior)|architect|supervisor|vice president|VP|level\s+(?:III|IV|V|[3-9]))\b|"
    r"\b(?:engineer|developer|analyst|scientist)\s+(?:III|IV|V|[3-9])\b", re.I,
)
_REQUIRES_ENROLLMENT = re.compile(
    r"\b(?:must (?:be|remain)|required to be)\s+(?:currently\s+)?(?:enrolled|pursuing)\b|"
    r"\bcurrent (?:university|college) enrollment (?:is )?required\b|"
    r"\bcurrently\s+(?:pursuing|enrolled in|in the final year of)\s+(?:an?\s+)?"
    r"(?:undergraduate|bachelor|master|ph\.?d|university|college|degree|post-secondary)", re.I,
)
_EXPLICIT_ENTRY = re.compile(
    r"\b(?:entry[ -]level|early[ -]career|fresh(?:ers?|\s+grad(?:uate)?s?)|new\s+grad(?:uate)?s?|"
    r"recent(?:ly)?\s+graduat\w*|graduates?\s+(?:welcome|encouraged)|"
    r"graduate\s+(?:hiring|program(?:me)?|scheme|trainee)|"
    r"no\s+(?:prior\s+|previous\s+|work\s+|professional\s+)*experience\s+(?:is\s+)?(?:needed|required|necessary)|"
    r"experience\s+(?:is\s+)?not\s+(?:needed|required|necessary))\b", re.I,
)
_YEAR_WORDS = {word: number for number, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split()
)}
_YEAR_NUMBER = r"(?:\d{1,2}(?:\.\d+)?|" + "|".join(_YEAR_WORDS) + ")"
_ADVANCED_YEARS = re.compile(
    rf"\b(?:(?P<prefix>minimum(?: of)?|at least|more than|over|up to|maximum(?: of)?|at most)\s+)?"
    rf"(?P<minimum>{_YEAR_NUMBER})(?:\s*(?:[-–—]|\bto\b)\s*(?P<maximum>{_YEAR_NUMBER}))?"
    rf"\s*\+?\s*(?:years?|yrs?)\b", re.I,
)
_PREFERENCE = r"\b(?:preferred|desirable|nice[ -]to[ -]have|optional|not (?:strictly )?required|a plus|an advantage|a bonus)\b"
_MID_IT_LEVEL = re.compile(r"\b(?:mid(?:dle)?[ -](?:level|career)|intermediate|"
                           r"(?:engineer|developer|analyst|scientist|level)\s+(?:II|2))\b", re.I)
_FRESH_IT_DESCRIPTION = re.compile(r"\b(?:fresh|new|recent)\s+grad(?:uate)?s?\s+(?:are\s+)?"
                                    r"(?:welcome|encouraged|eligible)|\b(?:for|open to)\s+"
                                    r"(?:fresh|new|recent)\s+grad(?:uate)?s?\b", re.I)
_NO_EXPERIENCE = re.compile(r"\bno\s+(?:prior\s+|previous\s+|work\s+|professional\s+)*experience\s+"
                            r"(?:is\s+)?(?:needed|required|necessary)|\bexperience\s+(?:is\s+)?not\s+"
                            r"(?:needed|required|necessary)\b", re.I)


def _experience_evidence(description: str) -> tuple[float | None, str]:
    """Return strongest numeric minimum and literal evidence; ignore optional requirements."""
    result: tuple[float | None, str] = (None, "")
    for match in _ADVANCED_YEARS.finditer(description):
        prefix = (match['prefix'] or '').lower()
        before = re.split(r"[.!?;•]", description[max(0, match.start() - 90):match.start()])[-1]
        after = re.split(r"[.!?;•]", description[match.end():match.end() + 115], maxsplit=1)[0]
        if not (prefix or re.search(r"\b(?:experience|requirements?|qualifications?)\b", before, re.I)
                or re.match(r"\s*(?:of\b|in\b|experience\b|[a-z]+ing\b)", after, re.I)
                or re.search(r"^\s*(?:\S+\s+){0,4}experience\b", after, re.I)):
            continue
        if re.match(r"\s*(?:of\s+)?(?:age|study|education|degree|school|history|service anniversary)\b", after, re.I):
            continue
        if (re.match(r"^\s*[:,(-]?\s*(?:(?:of|in)\s+)?(?:[\w/-]+\s+){0,5}" + _PREFERENCE, after, re.I)
                or re.search(_PREFERENCE + r"\s*[:–-]\s*$", before, re.I)):
            continue
        raw = match['minimum'].lower()
        minimum = float(_YEAR_WORDS[raw]) if raw in _YEAR_WORDS else float(raw)
        if prefix in {"more than", "over"}:
            minimum += 0.001  # distinguish a strict lower bound at 2
        if prefix in {"up to", "maximum", "maximum of", "at most"}:
            minimum = 0
        if result[0] is None or minimum > result[0]:
            tail = re.match(r"\s+(?:(?:of\s+)?(?:[\w-]+\s+){0,4}experience\b|in\s+[\w/-]+)", after, re.I)
            result = (minimum, (match.group(0) + (tail.group(0) if tail else '')).strip())
    return result


IT_EXPERIENCE_CATEGORIES = (
    "Internships", "Fresh graduate", "Entry level", "0–1 year experience",
    "1–2 years experience", "Mid-level", "Senior level", "Experience unspecified",
)


def it_experience(title: str, description: str, employment_type: str = '') -> str:
    """Classify vacancy-side experience without deciding who can apply."""
    title = _plain_text(title)
    description = _plain_text(description)
    return _it_experience(title, description, _plain_text(employment_type),
                          *_it_experience_evidence(title, description))


def _it_experience_evidence(title: str, description: str) -> tuple[float | None, str]:
    minimum, evidence = _experience_evidence(description)
    if minimum is not None:
        return minimum, evidence
    # Standalone requirement fields and a parenthesized title suffix can omit
    # the word “experience” without being incidental mentions of time.
    title_suffix = re.search(r"\(([^()]*)\)\s*$", title)
    for candidate in (description.rstrip('. '), title_suffix[1] if title_suffix else ''):
        if _ADVANCED_YEARS.fullmatch(candidate):
            return _experience_evidence(f"Experience: {candidate}")
    return minimum, evidence


def _it_experience(title: str, description: str, employment_type: str,
                   minimum: float | None, evidence: str) -> str:
    role = re.sub(r"[–—_]", "-", f"{title} {employment_type}")
    if INTERNSHIP_RE.search(role):
        return "Internships"
    if SENIOR_TITLE_RE.search(role) or re.search(r"\b(?:architect|supervisor|vice president|vp|"
                                                 r"(?:level|engineer|developer|analyst)\s+(?:IV|V|[4-9]))\b", role, re.I):
        return "Senior level"
    if re.search(r"\b(?:this internship|as an intern,? you will)\b", description, re.I):
        return "Internships"
    if minimum is not None:
        if minimum >= 5:
            return "Senior level"
        if minimum > 2:
            return "Mid-level"
    if _MID_IT_LEVEL.search(role) or _ADVANCED_SENIOR.search(role):
        return "Mid-level"
    if re.search(r"\b(?:graduates?|freshers?|new grad)\b", role, re.I) or _FRESH_IT_DESCRIPTION.search(description):
        return "Fresh graduate"
    if minimum is not None:
        # An exact one-year requirement belongs to 0–1; a 1–2 range or 1+
        # belongs to 1–2. A maximum-only statement is not a minimum.
        years = _ADVANCED_YEARS.search(evidence)
        if years and years['prefix'] and years['prefix'].lower() in {'at most', 'up to', 'maximum', 'maximum of'}:
            raw = (years['maximum'] or years['minimum']).lower()
            ceiling = _YEAR_WORDS.get(raw, raw)
            if float(ceiling) > 1:
                return "1–2 years experience" if float(ceiling) <= 2 else "Experience unspecified"
        if minimum < 1 or (minimum == 1 and years and not years['maximum'] and '+' not in years.group(0)):
            return "0–1 year experience"
        return "1–2 years experience"
    if _NO_EXPERIENCE.search(description):
        return "0–1 year experience"
    if (JUNIOR_RE.search(role) or ENTRY_RE.search(role) or TRAINEE_RE.search(role)
            or re.search(r"\b(?:entry[ -]level|early[ -]career) (?:role|position|opportunity)\b", description, re.I)):
        return "Entry level"
    return "Experience unspecified"


def _advanced_role(title: str) -> bool:
    from .roles import selected_family

    if selected_family(title):
        return True
    title = re.sub(r"(?<=\w)[-–—](?=\w)", " ", title)
    return bool(_ADDITIONAL_ROLES.search(title) or any(pattern.search(title) for pattern in ROLE_PATTERNS))


_ROLE_FAMILIES = tuple((category, re.compile(pattern, re.I)) for category, pattern in (
    ("AI", r"\b(?:AI|ML|NLP|LLM|GenAI|MLOps|AIOps|Artificial Intelligence|Machine Learning|"
     r"Natural Language Processing|Computer Vision|Prompt Engineer|Applied Scientist)\b"),
    ("QA", r"\b(?:QA|Quality Assurance|Tester|Test Engineer|Test Automation)\b"),
    ("Cybersecurity", r"\b(?:Cyber(?:security)?|Information Security)\b"),
    ("Cloud / DevOps", r"\b(?:Cloud|DevOps|Platform Engineer)\b"),
    ("Business Analysis", r"\b(?:Business (?:Systems? )?Analyst|Business Analysis)\b"),
    ("Data", r"\b(?:Data|Analytics|Business Intelligence|BI)\b"),
    ("IT Support", r"\b(?:Support|Help ?desk|Service Desk|IT Technician|Administrator|Network Engineer)\b"),
    ("Software", r"\b(?:Software|Python|Developer|Programmer|Back\W?end|Front\W?end|Full\W?Stack|Web|Mobile|RPA)\b"),
))


def _role_family(title: str) -> str:
    from .roles import selected_family

    selected = selected_family(title)
    if selected and selected != "Graduate / Internship":
        return selected
    if not _advanced_role(title):
        return "Other"
    return next((category for category, pattern in _ROLE_FAMILIES if pattern.search(title)), selected or "Technology")


def _advanced_location(location: str, description: str = "") -> bool:
    return location.strip().casefold() == "ae" or bool(_UAE_ADVANCED.search(location) or (
        _REMOTE_ONLY_LOCATION.fullmatch(location) and _LOCATED_DESCRIPTION.search(description)
    ))


def _age_details(value: Any, now: datetime, max_age_days: int) -> tuple[str, str | None]:
    posted = _parse_datetime(value)
    if posted is None:
        return "unknown", None
    age = now - posted
    if age < timedelta(0):
        return "future", "future_date"
    band = next((label for limit, label in ((7, "0-7"), (15, "8-15"), (30, "16-30"))
                 if age <= timedelta(days=limit)), "31+")
    return band, "stale" if age > timedelta(days=max_age_days) else None


def assess_job(
    job: Job, *, now: datetime | None = None, max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    broad_it: bool = False, official_active: bool = False,
) -> dict[str, Any]:
    """Screen a vacancy using public listing text only; unknown dates are allowed.

    The result has category (job family), eligibility (A/B/C/D), eligible
    (boolean), experience (literal evidence or Not specified), reason (stable
    decision key), experience_category (display label), and age_band. C is a
    stretch, not a confirmed match. With broad_it=True, experience is descriptive
    only; vacancies over 30 days require explicit official_active evidence.
    """
    title, description = _plain_text(job.title), _plain_text(job.description)
    text = f"{title} {description}"
    band, age_rejection = _age_details(job.posted_at, _normalize_now(now),
                                       DEFAULT_MAX_AGE_DAYS if broad_it else max_age_days)
    minimum, evidence = (_it_experience_evidence(title, description) if broad_it
                         else _experience_evidence(description))

    if broad_it:
        from .roles import it_role_family

        family = it_role_family(title, description, required_skills=job.required_skills)
        level = _it_experience(title, description, _plain_text(job.employment_type), minimum, evidence)
        # Preserve compatibility with consumers of the legacy metadata without
        # using this bucket as an applicant eligibility decision.
        bucket = ('A' if level in IT_EXPERIENCE_CATEGORIES[:4] else
                  'C' if level == IT_EXPERIENCE_CATEGORIES[4] else 'B')
        reason = ('incomplete' if not all(str(field or "").strip() for field in
                                         (job.company, title, job.application_url, job.job_url)) else
                  'non_uae' if not _advanced_location(job.location, description) else
                  'role_mismatch' if not family else
                  'closed' if _POSTING_CLOSED.search(description) else
                  age_rejection if age_rejection and not (age_rejection == 'stale' and official_active) else
                  'official_active_older' if age_rejection == 'stale' else 'it_vacancy')
        eligible = reason in {'it_vacancy', 'official_active_older'}
        return dict(category=family or 'Other', eligibility=bucket if eligible else 'D', eligible=eligible,
                    experience=evidence or 'Not specified', reason=reason, age_band=band,
                    experience_category=level)

    def decision(bucket: str, experience_category: str, reason: str) -> dict[str, Any]:
        return dict(category=_role_family(title), eligibility=bucket, eligible=bucket != "D",
                    experience=evidence or "Not specified", reason=reason, age_band=band,
                    experience_category=experience_category)

    if not all(str(field or "").strip() for field in (job.company, title, job.application_url, job.job_url)):
        return decision("D", "Excluded", "incomplete")
    if not _advanced_location(job.location, description):
        return decision("D", "Excluded", "non_uae")
    if not _advanced_role(title):
        return decision("D", "Excluded", "role_mismatch")
    if EXPIRED_RE.search(text):
        return decision("D", "Excluded", "closed")
    # Remove common anti-fraud disclaimers before considering fee signals.
    scam_text = re.sub(r"\b(?:no|never (?:ask for|charge)|do(?:es)? not charge)\s+"
                       r"(?:any\s+)?(?:recruitment|processing|placement|registration|training) fees?\b", "", text, flags=re.I)
    if SUSPICIOUS_RE.search(scam_text):
        return decision("D", "Excluded", "suspicious")
    if (NATIONALITY_RESTRICTION_RE.search(text) or _ADVANCED_RESTRICTION.search(text)
            or re.search(r"\b(?:UAE Nationals?|Emirati(?:s| Nationals?)?)\b", title, re.I)):
        return decision("D", "Excluded", "restricted")
    if (_REQUIRES_ENROLLMENT.search(text)
            and not re.search(r"\bor (?:(?:have )?(?:recently )?graduated|recent graduates?|recently completed)\b", text, re.I)):
        return decision("D", "Excluded", "student_enrollment_required")
    if SENIOR_TITLE_RE.search(title) or _ADVANCED_SENIOR.search(title):
        return decision("D", "Excluded", "senior_title")
    if minimum is not None and minimum > 2:
        return decision("D", "Excluded", "experience_above_two")
    if age_rejection:
        return decision("D", "Excluded", age_rejection)
    if minimum == 1 and re.match(r"^(?:1|one)(?:\s*(?:[-–—]|to)\s*(?:1|one))?\s+(?:years?|yrs?)\b", evidence, re.I):
        return decision("A", "1 year", "explicit_early_career")
    if minimum is not None and minimum >= 1:
        return decision("C", "1–2 years", "experience_1_to_2")
    for pattern, category, scope in (
        (INTERNSHIP_RE, "Internship", f"{title} {job.employment_type}"),
        (TRAINEE_RE, "Trainee", f"{title} {job.employment_type}"),
        (re.compile(r"\b(?:graduate|new grad|fresh grad)\b", re.I), "Fresher / graduate", title),
        (JUNIOR_RE, "Junior", title),
        (_EXPLICIT_ENTRY, "Entry level", text),
    ):
        match = pattern.search(scope)
        if match:
            evidence = evidence or match.group(0)
            return decision("A", category, "explicit_early_career")
    if minimum is not None:
        return decision("A", "0-1 years", "explicit_early_career")
    return decision("B", "Not specified", "ambiguous_experience")


def is_eligible(
    job: Job, *, now: datetime | None = None, max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    require_posted_at: bool = True,
) -> bool:
    """Return True only for a recent, entry-level UAE posting in requested roles."""
    if not (job.company and job.title and job.application_url and job.job_url):
        return False
    screening_text = f"{job.title} {job.description}"
    if EXPIRED_RE.search(screening_text) or SUSPICIOUS_RE.search(screening_text):
        return False
    if NATIONALITY_RESTRICTION_RE.search(screening_text):
        return False
    if exceeds_entry_experience(screening_text):
        return False
    if not any(pattern.search(job.title) for pattern in ROLE_PATTERNS):
        return False
    if SENIOR_TITLE_RE.search(job.title):
        return False
    if not ENTRY_LEVEL_RE.search(job.title + " " + job.description):
        return False
    location_text = job.location
    if not UAE_LOCATION_RE.search(location_text):
        # Blank or remote locations qualify only when the listing itself names the UAE.
        mentions_uae = bool(UAE_LOCATION_RE.search(job.description))
        is_remote_or_blank = not location_text.strip() or bool(
            re.search(r"\bremote\b", location_text, re.IGNORECASE)
        )
        if not (mentions_uae and is_remote_or_blank):
            return False
    if job.posted_at is None:
        return not require_posted_at
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    age = now.astimezone(timezone.utc) - job.posted_at
    return timedelta(0) <= age <= timedelta(days=max_age_days)


_last_request_by_host: dict[str, float] = {}


def _polite_delay(url: str) -> None:
    """Keep a small gap between requests to the same host."""
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return
    now = time.monotonic()
    wait = MIN_REQUEST_INTERVAL - (now - _last_request_by_host.get(host, 0.0))
    if wait > 0:
        time.sleep(wait)
    _last_request_by_host[host] = time.monotonic()


def _open_public(request: Request, *, timeout: float, retries: int = DEFAULT_RETRIES):
    """Open a public URL with bounded retries for transient failures only."""
    opener = build_opener(_PublicRedirectHandler())
    for attempt in range(retries + 1):
        _polite_delay(request.full_url)
        try:
            return opener.open(request, timeout=timeout)
        except _SourceBlocked:
            raise
        except HTTPError as exc:
            if (_source_failure(exc)[0] == "blocked" or exc.code not in {500, 502, 503, 504}
                    or attempt >= retries):
                raise
            delay = min(2 ** attempt, 4)
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            try:
                delay = min(max(float(retry_after), delay), 10)
            except (TypeError, ValueError):
                pass
            time.sleep(delay)
        except (URLError, TimeoutError, OSError):
            if attempt >= retries:
                raise
            time.sleep(min(2 ** attempt, 4))
    raise URLError("request retries exhausted")


def _public_url_host(url: str) -> str | None:
    """Reject non-web URLs and literal internal addresses without resolving DNS."""
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
            return None
        host = parts.hostname.rstrip(".").lower()
        if not host or host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".localhost")):
            return None
        try:
            return host if ipaddress.ip_address(host).is_global else None
        except ValueError:
            return host if "." in host and not host.replace(".", "").isdigit() else None
    except (TypeError, ValueError):
        return None


def _is_public_http_url(url: str) -> bool:
    host = _public_url_host(url)
    if not host:
        return False
    try:
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            addresses = [ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]
        return bool(addresses) and all(address.is_global for address in addresses)
    except (OSError, ValueError, TypeError):
        return False


class _PublicRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_feed_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_MANUAL_DOMAINS = frozenset({"linkedin.com", "indeed.com", "glassdoor.com", "bayt.com",
                             "gulftalent.com", "naukrigulf.com", "founditgulf.com", "wellfound.com",
                             "dubizzle.com", "laimoon.com", "dubaicareers.ae", "dhr.gov.ae",
                             "tamm.abudhabi", "classifieds.gulfnews.com"})


def _manual_host(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    except ValueError:
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in _MANUAL_DOMAINS)


def _check_feed_url(url: str) -> None:
    if _manual_host(url):
        raise _SourceBlocked("manual_host")
    if not _public_url_host(url):
        raise _SourceBlocked("non_public_url")
    path = urlsplit(url).path.lower().strip("/").split("/")
    if any(segment in {"login", "log-in", "signin", "sign-in", "sso", "authenticate"} for segment in path):
        raise _SourceBlocked("authentication_required")
    if any(segment in {"challenge", "captcha"} for segment in path):
        raise _SourceBlocked("bot_challenge")
    if not _is_public_http_url(url):
        raise _SourceBlocked("public_url_unverified")


def _specific_url(url: str) -> bool:
    try:
        if not _public_url_host(url):
            return False
        parts = urlsplit(url)
        path = parts.path.strip("/").casefold().split("/")
        if any(segment in {"login", "log-in", "signin", "sign-in", "captcha", "challenge"} for segment in path):
            return False
        if any(key.casefold() in {"jobid", "job_id", "gh_jid", "postingid", "vacancyid", "requisitionid", "jk"}
               and value for key, value in parse_qsl(parts.query)):
            return True
        host = parts.hostname.casefold()
        if len(path) < 2 and any(host == provider or host.endswith(f".{provider}") for provider in (
            "greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com", "workable.com"
        )):
            return False
        generic = {"jobs", "careers", "career", "openings", "vacancies", "search", "index", "home", "opportunities", "apply"}
        return bool((path[-1] and path[-1].split(".", 1)[0] not in generic)
                    or (path[-1] == "apply" and len(path) >= 3 and path[-2] not in generic))
    except ValueError:
        return False


def verify_application_url(url: str, *, timeout: float = 8.0, result: dict[str, str] | None = None) -> bool:
    """Check that an application URL resolves publicly and returns a usable HTTP response."""
    if _manual_host(url) or not _is_public_http_url(url):
        if result is not None:
            result["status"] = "link_failed"
        return False
    if result is not None:
        request = Request(url, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-32767"})
        try:
            with _open_public(request, timeout=timeout, retries=0) as response:
                landing = response.geturl()
                if response.status not in {200, 206} or not _is_public_http_url(landing):
                    result["status"] = "uncertain"
                    return False
                if not _specific_url(landing):
                    result["status"] = "uncertain" if re.search(r"login|sign.?in|challenge|captcha", landing, re.I) else "generic_landing"
                    return False
                sample = response.read(32768).decode("utf-8", "replace")
                text = _plain_text(sample)
                if re.search(r"\b(?:verify (?:that )?you are human|checking your browser|access denied|just a moment)\b", text, re.I):
                    result["status"] = "uncertain"
                    return False
                # Only a strong vacancy-specific statement permits cleanup; a 404 or a generic landing does not.
                if re.search(r"\b(?:this (?:job|position|vacancy) (?:is no longer available|has been (?:filled|closed)|has expired)|"
                             r"no longer accepting applications for this (?:job|position|vacancy))\b", text, re.I):
                    result["status"] = "confirmed_expired"
                    return False
                result["status"] = "reachable"
                return True
        except HTTPError as exc:
            result["status"] = {404: "not_found", 410: "confirmed_expired"}.get(exc.code, "uncertain")
            if exc.code == 410 and not _specific_url(exc.geturl()):
                result["status"] = "generic_landing"
        except (URLError, TimeoutError, OSError, ValueError):
            result["status"] = "uncertain"
        return False
    for method in ("HEAD", "GET"):
        request = Request(url, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"}, method=method)
        try:
            with _open_public(request, timeout=timeout, retries=1) as response:
                return 200 <= response.status < 400 and _is_public_http_url(response.geturl())
        except HTTPError as exc:
            if exc.code in {403, 405, 501} and method == "HEAD":
                continue
            return False
        except (URLError, TimeoutError, OSError, ValueError):
            return False
    return False


def _read_feed(response: Any) -> bytes:
    body = response.read(MAX_FEED_BYTES + 1)
    if len(body) > MAX_FEED_BYTES:
        raise _FeedTooLarge("Public feed exceeds the configured response-size limit")
    sample = body[:16384].decode("utf-8-sig", "replace").lstrip()
    if re.match(r"(?:<!doctype\s+html\b|<html\b|<head\b|<body\b|<title\b|<form\b)", sample, re.I):
        if re.search(r"checking your browser|verify (?:that )?you are human|just a moment|"
                     r"_Incapsula_Resource|cf-chl-", sample, re.I):
            raise _SourceBlocked("bot_challenge")
        if re.search(r"<input\b[^>]*\btype\s*=\s*['\"]?password\b|"
                     r"<title>\s*(?:sign[ -]?in|log[ -]?in)\b", sample, re.I):
            raise _SourceBlocked("authentication_required")
        if re.search(r"<title>\s*(?:access denied|forbidden)\b", sample, re.I):
            raise _SourceBlocked("access_denied")
        raise ValueError("Expected a publicly structured feed, received HTML")
    return body


def _fetch_text(url: str, *, timeout: float) -> str:
    """Fetch a public plain-text/markdown feed from an official ATS."""
    _check_feed_url(url)
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/plain, text/markdown, application/rss+xml, application/xml, text/xml"})
    with _open_public(request, timeout=timeout) as response:
        return _read_feed(response).decode("utf-8", "replace")


def _fetch_json(url: str, *, timeout: float) -> Any:
    """Fetch a public JSON document from an official ATS endpoint."""
    _check_feed_url(url)
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with _open_public(request, timeout=timeout) as response:
        return json.loads(_read_feed(response).decode("utf-8"))


def _parse_workable_index(text: str, *, strict: bool = False) -> list[dict[str, str]]:
    """Parse Workable's public jobs.md table into simple records."""
    records: list[dict[str, str]] = []
    has_header = False
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 7:
            continue
        if cells[0].casefold() == "title":
            has_header = True
            continue
        if set(cells[0]) <= {"-", " "} or (strict and not has_header):
            continue
        detail_match = re.search(r"\((https?://[^)]+)\)", cells[6])
        if not detail_match and not strict:
            continue
        records.append({
            "title": cells[0],
            "department": cells[1],
            "location": cells[2],
            "employment_type": cells[3],
            "posted_at": cells[5],
            "detail_url": detail_match.group(1) if detail_match else "",
        })
    if strict and not has_header and not re.search(
        r"\bno (?:current(?:ly)? |open |available )*(?:jobs?|positions?|vacancies|openings)\b", text, re.I
    ):
        raise ValueError("Unexpected Workable index format")
    return records


def _workable_index(url: str, *, timeout: float, strict: bool) -> list[dict[str, str]]:
    text = _fetch_text(url, timeout=timeout)
    # Some larger boards return a public search guide instead of a listing.
    # Use the documented country parameter once, on the exact same ATS endpoint.
    if (re.fullmatch(r'https://apply\.workable\.com/[a-zA-Z0-9_-]+/jobs\.md', url)
            and '## How to Search' in text and 'location[0][country]' in text
            and 'Use the search endpoint to filter results.' in text):
        text = _fetch_text(url + '?' + urlencode({'location[0][country]': 'United Arab Emirates'}), timeout=timeout)
        strict = True
    return _parse_workable_index(text, strict=strict)


def _extract_workable_detail(text: str) -> dict[str, str]:
    """Extract title, employer, description and apply URL from a job .md page."""
    title_match = re.search(r"^#\s+(.+?)\s*$", text, re.MULTILINE)
    meta_match = re.search(r"^>\s*(.+?)\s*·", text, re.MULTILINE)
    apply_match = re.search(
        r"\[Apply[^\]]*\]\((https://apply\.workable\.com/[^)]+/apply/?)\)",
        text,
        re.IGNORECASE,
    )
    sections = re.split(r"^##\s+([^\n]+)\n", text, flags=re.M)
    description = "\n".join(f"{header.strip()}:\n{body.strip()}"
                            for header, body in zip(sections[1::2], sections[2::2])
                            if re.search(r"description|requirements|qualifications|responsibilities|experience|skills", header, re.I))
    return {
        "title": title_match.group(1) if title_match else "",
        "company": meta_match.group(1).strip() if meta_match else "",
        "description": description or text.strip(),
        "apply_url": apply_match.group(1) if apply_match else "",
    }


def _fetch_workable_records(
    source: dict[str, Any], *, timeout: float, now: datetime,
) -> list[dict[str, Any]]:
    """Read a Workable employer career page and expand only relevant recent rows."""
    account = str(source.get("account") or "")
    url = str(source.get("url") or f"https://apply.workable.com/{account}/jobs.md")
    index = _workable_index(url, timeout=timeout, strict=False)
    fallback_company = str(source.get("company") or account)
    max_details = int(source.get("max_details", 30))
    records: list[dict[str, Any]] = []
    for row in index:
        if not UAE_LOCATION_RE.search(row["location"]):
            continue
        if not any(pattern.search(row["title"]) for pattern in ROLE_PATTERNS):
            continue
        posted = _parse_datetime(row["posted_at"])
        if posted is None or now - posted > timedelta(days=DEFAULT_MAX_AGE_DAYS):
            continue
        if len(records) >= max_details:
            break
        detail_url = row["detail_url"]
        if not _is_public_http_url(detail_url):
            continue
        detail = _extract_workable_detail(_fetch_text(detail_url, timeout=timeout))
        if not detail["apply_url"]:
            continue
        records.append({
            "title": detail["title"] or row["title"],
            "company": detail["company"] or fallback_company,
            "location": row["location"],
            "employment_type": row["employment_type"],
            "posted_at": row["posted_at"],
            "description": detail["description"],
            "detail_url": detail_url,
            "job_url": re.sub(r"\.md$", "", detail_url),
            "apply_url": detail["apply_url"],
        })
    return records


def _parse_public_feed(text: str) -> list[dict[str, str]]:
    """Parse RSS 2.0 / Atom items from an official public careers feed."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError("Invalid public careers feed XML") from exc
    root_name = root.tag.rsplit("}", 1)[-1].casefold()
    if root_name not in {"rss", "feed"} or (
        root_name == "rss" and not any(child.tag.rsplit("}", 1)[-1].casefold() == "channel" for child in root)
    ):
        raise ValueError("Expected an RSS or Atom document")
    records: list[dict[str, str]] = []
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1].casefold()
        if tag not in {"item", "entry"}:
            continue
        record: dict[str, str] = {}
        for child in element:
            key = child.tag.rsplit("}", 1)[-1].casefold()
            text_value = (child.text or "").strip()
            if key in {"location", "locations"} and len(child):
                # Teamtailor uses structured vacancy locations, not a flat
                # location string. Namespace prefixes differ across publishers.
                names = [node.text.strip() for node in child.iter() if node.text and node.text.strip()
                         and node.tag.rsplit("}", 1)[-1].casefold() in
                         {"city", "region", "country", "country-code", "country_code", "countrycode", "name"}]
                text_value = ", ".join(dict.fromkeys(
                    "United Arab Emirates" if label.upper() == "AE" else label for label in names
                )) or text_value
                key = "location"
            if key == "link" and not text_value:
                text_value = str(child.attrib.get("href") or "")
            if key in {"description", "summary", "content"}:
                text_value = _plain_text(text_value)
            if key == "pubdate":
                key = "pubDate"
            record[key] = " ".join(filter(None, (record.get(key, ""), text_value))).strip()
        records.append(record)
    return records


def _expand_smartrecruiters_records(
    source: dict[str, Any], records: list[dict[str, Any]], *,
    timeout: float, now: datetime,
) -> list[dict[str, Any]]:
    """SmartRecruiters lists omit URLs and text; fetch details for relevant rows only."""
    expanded: list[dict[str, Any]] = []
    max_details = int(source.get("max_details", 30))
    account = str(source.get("account") or "")
    for item in records:
        if len(expanded) >= max_details:
            break
        title = str(item.get("name") or item.get("title") or "")
        if not any(pattern.search(title) for pattern in ROLE_PATTERNS):
            continue
        location = item.get("location") or {}
        location_text = (
            str(location.get("fullLocation") or "") if isinstance(location, dict) else str(location)
        )
        if not UAE_LOCATION_RE.search(location_text):
            continue
        posted = _parse_publication_date(item.get("releasedDate") or item.get("postedOn"))
        if posted is None or now - posted > timedelta(days=DEFAULT_MAX_AGE_DAYS):
            continue
        identifier = str(item.get("id") or "")
        if not identifier:
            continue
        detail_url = f"https://api.smartrecruiters.com/v1/companies/{account}/postings/{identifier}"
        try:
            detail = _fetch_json(detail_url, timeout=timeout)
        except Exception as exc:  # a single detail outage must not fail the board
            if _source_failure(exc)[0] == "blocked":
                raise
            continue
        sections = (detail.get("jobAd") or {}).get("sections") or {}
        description = " ".join(
            str((section or {}).get("text") or "") for section in sections.values()
        ).strip()
        merged = dict(item)
        merged.update({
            "applyUrl": detail.get("applyUrl") or detail.get("postingUrl") or "",
            "postingUrl": detail.get("postingUrl") or "",
            "description_text": description,
        })
        if detail.get("company"):
            merged["company"] = detail["company"]
        expanded.append(merged)
    return expanded


def _count_rejection(stats: dict[str, Any], reason: str) -> None:
    counts = stats.setdefault("rejections", {})
    counts[reason] = counts.get(reason, 0) + 1


def _count_market(stats: dict[str, Any], title: str, location: str, description: str = "", *,
                  broad_it: bool = False, required_skills: tuple[str, ...] = ()) -> None:
    if _advanced_location(location, description):
        from .roles import it_role_family

        counts = stats["coverage"]
        counts["uae"] += 1
        counts["uae_technical"] += int(bool(it_role_family(title, description, required_skills=required_skills))
                                       if broad_it else _advanced_role(title))


def _bounded(value: Any, default: int, maximum: int, *, minimum: int = 1) -> int:
    try:
        return min(maximum, max(minimum, int(value))) if value is not None else default
    except (TypeError, ValueError, OverflowError):
        return default


def _detail_prefilter(title: str, location: str, posted: Any, *, now: datetime, max_age_days: int,
                      broad_it: bool = False) -> str | None:
    if not title.strip():
        return "incomplete"
    if not (_advanced_location(location) or _REMOTE_ONLY_LOCATION.fullmatch(location)):
        return "non_uae"
    if broad_it:
        from .roles import may_be_it_role

        if not may_be_it_role(title):
            return "role_mismatch"
        # Unknown dates and older postings may be valid. The official detail
        # response and application identity are checked after expansion.
        return "future_date" if _age_details(posted, now, DEFAULT_MAX_AGE_DAYS)[1] == "future_date" else None
    if not _advanced_role(title):
        return "role_mismatch"
    if SENIOR_TITLE_RE.search(title) or _ADVANCED_SENIOR.search(title):
        return "senior_title"
    return _age_details(posted, now, max_age_days)[1]


def _advanced_detail_records(
    source: dict[str, Any], rows: list[dict[str, Any]], *, timeout: float, now: datetime,
    max_age_days: int, stats: dict[str, Any], smartrecruiters: bool, broad_it: bool = False,
) -> list[dict[str, Any]]:
    """Assess index fields before spending a bounded budget on official details."""
    budget = _bounded(source.get("max_details"), 30, 100, minimum=0)
    account = str(source.get("account") or "")
    candidates: list[tuple[datetime | None, dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            _count_rejection(stats, "invalid_record")
            continue
        title = str(row.get("name") or row.get("title") or "")
        location = _smartrecruiters_location(row.get("location")) if smartrecruiters else row["location"]
        if not broad_it:
            _count_market(stats, title, location)
        posted = _parse_publication_date(row.get("releasedDate") or row.get("postedOn") or row.get("posted_at"))
        reason = _detail_prefilter(title, location, posted, now=now, max_age_days=max_age_days, broad_it=broad_it)
        if reason:
            if broad_it:
                _count_market(stats, title, location, broad_it=True)
            _count_rejection(stats, reason)
        else:
            candidates.append((posted, row))
    candidates.sort(key=lambda item: (
        not broad_it or item[0] is None or now - item[0] <= timedelta(days=DEFAULT_MAX_AGE_DAYS),
        item[0] or datetime.min.replace(tzinfo=timezone.utc),
    ), reverse=True)
    expanded: list[dict[str, Any]] = []
    attempts = 0
    blocked = stats.get("pagination_status") == "blocked"
    for _, row in candidates:
        if blocked:
            _count_rejection(stats, "detail_not_attempted")
            continue
        if smartrecruiters:
            identifier = str(row.get("id") or row.get("uuid") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
                _count_rejection(stats, "invalid_detail_url")
                continue
            detail_url = (f"https://api.smartrecruiters.com/v1/companies/{quote(account, safe='')}/"
                          f"postings/{quote(identifier, safe='')}")
        else:
            detail_url = row["detail_url"]
            try:
                parts = urlsplit(detail_url)
                valid = (parts.scheme == "https" and parts.hostname == "apply.workable.com"
                         and parts.path.startswith(f"/{account}/") and parts.path.endswith(".md"))
            except ValueError:
                valid = False
            if not valid:
                _count_rejection(stats, "invalid_detail_url")
                continue
        if attempts >= budget:
            _count_rejection(stats, "detail_limit")
            continue
        attempts += 1
        try:
            if smartrecruiters:
                detail = _fetch_json(detail_url, timeout=timeout)
                if not isinstance(detail, dict):
                    raise ValueError("Invalid SmartRecruiters detail")
                merged = {**row, **{key: value for key, value in detail.items() if value}}
                if isinstance(row.get("location"), dict) and isinstance(detail.get("location"), dict):
                    merged["location"] = {**row["location"], **detail["location"]}
            else:
                detail = _extract_workable_detail(_fetch_text(detail_url, timeout=timeout))
                merged = {**row, "company": str(source.get("company") or account), **{
                    key: value for key, value in detail.items() if value
                }, "job_url": detail_url.removesuffix(".md")}
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            status, reason = _source_failure(exc)
            blocked = status == "blocked"
            if blocked or "detail_error" not in stats:
                stats.update(detail_status=status, detail_error=reason)
            _count_rejection(stats, "detail_blocked" if blocked else "detail_failed")
            continue
        expanded.append(merged)
    stats["detail_requests"] = attempts
    return expanded


def _smartrecruiters_pages(url: str, source: dict[str, Any], *, timeout: float, stats: dict[str, Any]) -> list:
    """Use public Posting API pagination, not employer site scraping."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "api.smartrecruiters.com":
        raise ValueError("SmartRecruiters pagination requires the official HTTPS Posting API")
    query = dict(parse_qsl(parts.query))
    limit = _bounded(source.get("page_size", query.get("limit")), 100, 100)
    pages = _bounded(source.get("max_pages"), 8, 20)
    query.update(country="ae", limit=str(limit), destination="PUBLIC")
    offset = 0
    rows: list = []
    for page in range(pages):
        query["offset"] = str(offset)
        try:
            payload = _fetch_json(urlunsplit(parts._replace(query=urlencode(query), fragment="")), timeout=timeout)
            if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
                raise ValueError("Invalid SmartRecruiters postings page")
        except (OSError, ValueError) as exc:
            if not page:
                raise
            status, reason = _source_failure(exc)
            stats.update(truncated=True, pagination_status=status, pagination_error=reason)
            break
        items = payload["content"]
        rows.extend(items)
        stats.update(raw_records=len(rows), pages_fetched=page + 1)
        try:
            total = int(payload["totalFound"])
        except (KeyError, TypeError, ValueError):
            total = None
        if total is not None:
            stats["provider_total"] = total
        step = _bounded(payload.get("limit"), limit, 100)
        offset += step
        if not items or (total is not None and offset >= total) or (total is None and len(items) < step):
            break
    else:
        stats["truncated"] = True
    return rows


def fetch_source(
    source: dict[str, Any], *, timeout: float = 15.0, now: datetime | None = None,
    advanced: bool = False, max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    stats: dict[str, Any] | None = None, broad_it: bool = False,
) -> list[dict[str, Any]]:
    """Fetch one supported free feed or public ATS board endpoint."""
    kind = str(source.get("type") or "").lower()
    if source_mode(source) == "manual":
        raise ManualSourceError(
            f"{source.get('name') or 'source'} requires manual access; no automated fetch is permitted"
        )
    if (advanced or broad_it) and kind in {"workable", "smartrecruiters"}:
        metrics = stats if stats is not None else {}
        account = str(source.get("account") or "")
        if kind == "workable":
            url = str(source.get("url") or f"https://apply.workable.com/{account}/jobs.md")
            rows = _workable_index(url, timeout=timeout, strict=broad_it)
        else:
            url = str(source.get("url") or f"https://api.smartrecruiters.com/v1/companies/{quote(account, safe='')}/postings")
            rows = _smartrecruiters_pages(url, source, timeout=timeout, stats=metrics)
        metrics["raw_records"] = len(rows)
        metrics.setdefault("coverage", {"uae": 0, "uae_technical": 0, "early_career": 0})
        metrics["market_counted_at_index"] = not broad_it
        return _advanced_detail_records(source, rows, timeout=timeout, now=_normalize_now(now),
                                        max_age_days=max_age_days, stats=metrics,
                                        smartrecruiters=kind == "smartrecruiters", broad_it=broad_it)
    if kind == "workable":
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return _fetch_workable_records(source, timeout=timeout, now=now)
    if kind in {"rss", "teamtailor"}:
        url = str(source.get("url") or "")
        if not url:
            raise ValueError(f"RSS source {source.get('name')} has no public feed URL")
        return _parse_public_feed(_fetch_text(url, timeout=timeout))
    if kind == "arbeitnow":
        url = source.get("url") or "https://www.arbeitnow.com/api/job-board-api"
    elif kind == "jobicy":
        params = {"count": _bounded(source.get("count"), 50, 100), "geo": source.get("geo", "united-arab-emirates")}
        tags = source.get("tags")
        if tags:
            params["tag"] = ",".join(tags) if isinstance(tags, list) else str(tags)
        url = source.get("url") or "https://jobicy.com/api/v2/remote-jobs?" + urlencode(params)
    elif kind == "greenhouse":
        board = str(source["board"])
        url = source.get("url") or f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
    elif kind == "lever":
        site = str(source["site"])
        url = source.get("url") or f"https://api.lever.co/v0/postings/{site}?mode=json"
    elif kind == "ashby":
        org = str(source["org"])
        url = source.get("url") or f"https://api.ashbyhq.com/posting-api/job-board/{org}?includeCompensation=true"
    elif kind == "recruitee":
        org = str(source.get("org") or source.get("account") or "")
        url = source.get("url") or f"https://{org}.recruitee.com/api/offers/"
    elif kind == "smartrecruiters":
        account = str(source.get("account") or "")
        url = source.get("url") or f"https://api.smartrecruiters.com/v1/companies/{account}/postings"
    else:
        raise ValueError(f"Unsupported source type: {kind!r}")

    payload = _fetch_json(url, timeout=timeout)
    field = {"arbeitnow": "data", "recruitee": "offers", "smartrecruiters": "content",
             "lever": None}.get(kind, "jobs")
    rows = payload if field is None else payload.get(field) if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Unexpected public feed response shape")
    if kind == "smartrecruiters":
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return _expand_smartrecruiters_records(source, rows, timeout=timeout, now=now)
    return rows


def normalize_source_records(source: dict[str, Any], records: Iterable[dict[str, Any]]) -> list[Job]:
    kind = str(source.get("type") or "").lower()
    company = str(source.get("company") or "")
    if kind == "greenhouse":
        return [parse_greenhouse_job(record, company=company) for record in records]
    if kind == "lever":
        return [parse_lever_job(record, company=company) for record in records]
    if kind == "arbeitnow":
        return [parse_arbeitnow_job(record) for record in records]
    if kind == "jobicy":
        return [parse_jobicy_job(record) for record in records]
    if kind == "ashby":
        return [parse_ashby_job(record, company=company) for record in records]
    if kind == "workable":
        return [parse_workable_job(record) for record in records]
    if kind == "recruitee":
        return [parse_recruitee_job(record, company=company) for record in records]
    if kind == "smartrecruiters":
        return [parse_smartrecruiters_job(record, company=company) for record in records]
    if kind in {"rss", "teamtailor"}:
        return [
            parse_generic_feed_job(
                record,
                source_name=str(source.get("name") or kind),
                company=company,
                feed_type=kind,
            )
            for record in records
        ]
    raise ValueError(f"Unsupported source type: {kind!r}")


_ATS_HOSTS = {
    "greenhouse": ("greenhouse.io", r"/jobs/[^/]+"),
    "lever": ("lever.co", r"/[^/]+/[^/]+"),
    "ashby": ("ashbyhq.com", r"/[^/]+/[^/]+"),
    "workable": ("workable.com", r"/(?:j|jobs/view)/[^/]+"),
    "recruitee": ("recruitee.com", r"/o/[^/]+"),
    "smartrecruiters": ("smartrecruiters.com", r"/[^/]+/\d[^/]*"),
}


def _advanced_job_metadata(job: Job, record: dict[str, Any]) -> Job:
    salary = record.get("salary") or record.get("salaryRange") or ""
    compensation = record.get("compensation")
    if not salary and isinstance(compensation, dict):
        salary = compensation.get("compensationTierSummary") or ""
    skills = record.get("requiredSkills") or record.get("required_skills") or ()
    if isinstance(skills, str):
        skills = (skills,)
    if not isinstance(skills, (list, tuple)):
        skills = ()
    posted = job.posted_at
    if job.source == "greenhouse":
        # updated_at is modification time, not evidence of publication time.
        posted = _parse_publication_date(record.get("first_published") or record.get("published_at")
                                         or record.get("created_at"))
    return replace(job, posted_at=posted, publicly_listed=record.get("isListed") is not False,
                   salary=_plain_text(salary) if isinstance(salary, str) else "",
                   required_skills=tuple(dict.fromkeys(_plain_text(skill) for skill in skills
                                                     if isinstance(skill, str) and skill.strip())))


def _official_posting(source: dict[str, Any], url: str) -> bool:
    kind = str(source.get("type") or "").lower()
    if kind not in _ATS_HOSTS or not _specific_url(url):
        return False
    domain, path_pattern = _ATS_HOSTS[kind]
    parts = urlsplit(url)
    try:
        configured_host = (urlsplit(str(source.get("url") or "")).hostname or "").lower()
    except ValueError:
        return False
    if configured_host and not (configured_host == domain or configured_host.endswith(f".{domain}")):
        return False
    host = (parts.hostname or "").lower()
    return (parts.scheme == "https" and host.endswith(f".{domain}")
            and bool(re.search(path_pattern, parts.path)))


def discover_jobs(
    sources: Iterable[dict[str, Any]],
    *,
    now: datetime | None = None,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    verify_links: bool = True,
    timeout: float = 15.0,
    source_stats: dict[str, dict[str, Any]] | None = None,
    progress_callback: Any | None = None,
    advanced: bool = False,
    broad_it: bool = False,
) -> tuple[list[Job], list[str]]:
    """Discover and rank candidates; return jobs plus per-source error messages.

    Listings inside the 15-day priority window are ranked first. Listings up to
    max_age_days remain available as a fallback, and every included application
    URL is checked unless verify_links=False (intended for offline tests only).
    Manual sources are reported but never fetched. A failure in one source never
    stops the remaining sources. source_stats and progress_callback expose the
    per-source state used by the dashboard progress indicator. Advanced stats
    distinguish raw_records, fetched (normalized), eligible (before duplicate
    and link checks), accepted (returned) and verified (official + reachable).
    rejections records the first failure per rejected record; confirmed_expired
    contains original application URLs only. With broad_it=True, use the advanced
    connector path, but keep all UAE IT seniority levels, including unknown
    dates; older jobs require a current official ATS posting. No stored rows are touched.
    """
    source_list = list(sources)
    collected: list[Job] = []
    errors: list[str] = []
    now = _normalize_now(now)
    advanced = advanced or broad_it
    seen_listings: set[tuple[str, str, str, str]] = set()
    seen_apply_urls: set[str] = set()
    stats = source_stats if source_stats is not None else {}

    def report(name: str, **fields: Any) -> None:
        if progress_callback is None:
            return
        payload = {"name": name, "index": 0, "total": len(source_list), "status": "ok"}
        payload.update(fields)
        try:
            progress_callback(payload)
        except Exception:
            pass

    for index, source in enumerate(source_list, start=1):
        name = str(source.get("name") or source.get("type") or "source")
        mode = source_mode(source)
        source_stat = {
                "fetched": 0, "eligible": 0, "verified": 0, "error": None,
                "status": "ok", "mode": mode, "reason": None,
        }
        if advanced:
            kind = str(source.get("type")).lower()
            pagination = {
                "smartrecruiters": "UAE offset pagination; up to 8 pages by default; detail cap 30",
                "workable": "one public employer index; detail cap 30 by default",
                "arbeitnow": "first page only",
                "jobicy": f"bounded remote feed (count={source.get('count', 50)})",
                "rss": "publisher RSS window; no history pagination",
                "teamtailor": "publisher RSS window; no history pagination",
            }.get(kind, "provider board response")
            source_stat.update(accepted=0, rejections={}, confirmed_expired=[], categories={},
                               age_bands={}, verification_counts={}, pagination=pagination,
                               coverage={"uae": 0, "uae_technical": 0, "early_career": 0})
            if broad_it:
                source_stat["experience_categories"] = {}
        stats[name] = source_stat
        if mode == "manual" or not source.get("enabled", True):
            status = "manual" if mode == "manual" else "disabled"
            reason = "manual_only" if mode == "manual" else "disabled"
            source_stat.update(status=status, reason=reason)
            if advanced:
                source_stat["raw_records"] = 0
            report(name, index=index, status=status, reason=reason)
            continue
        try:
            if advanced:
                records = fetch_source(source, timeout=timeout, now=now, advanced=True,
                                       max_age_days=max_age_days, stats=source_stat,
                                       **({"broad_it": True} if broad_it else {}))
                source_stat.setdefault("raw_records", len(records))
                jobs = []
                for record in records:
                    try:
                        jobs.extend(_advanced_job_metadata(job, record)
                                    for job in normalize_source_records(source, (record,)))
                    except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
                        _count_rejection(source_stat, "invalid_record")
            else:
                jobs = normalize_source_records(source, fetch_source(source, timeout=timeout, now=now))
        except Exception as exc:  # one source outage must not stop other feeds
            status, reason = _source_failure(exc)
            message = f"{name}: {reason}" if advanced or status == "blocked" else f"{name}: {type(exc).__name__}: {exc}"
            errors.append(message)
            if advanced:
                source_stat.setdefault("raw_records", 0)
            source_stat.update(error=message, status=status, reason=reason)
            report(name, index=index, status=status, reason=reason, error=message)
            continue
        source_stat["fetched"] = len(jobs)
        blocked_at_detail = source_stat.get("detail_status") == "blocked"
        source_blocked = blocked_at_detail or source_stat.get("pagination_status") == "blocked"
        partial_reason = (source_stat.get("detail_error") if blocked_at_detail else
                          source_stat.get("pagination_error") or source_stat.get("detail_error"))
        if partial_reason:
            message = f"{name}: partial results: {partial_reason}"
            source_stat.update(status="partial", reason=partial_reason, error=message)
            errors.append(message)
        elif not source_stat.get("raw_records", len(jobs)):
            source_stat.update(status="empty", reason="no_records")
        for job in jobs:
            official = advanced and _official_posting(source, job.job_url)
            official_active = official and job.publicly_listed
            if advanced:
                if not source_stat.get("market_counted_at_index") or not _advanced_location(job.location):
                    _count_market(source_stat, job.title, job.location, job.description,
                                  broad_it=broad_it, required_skills=job.required_skills)
                assessment = assess_job(job, now=now, max_age_days=max_age_days,
                                        **({"broad_it": True, "official_active": official_active} if broad_it else {}))
                if not assessment["eligible"]:
                    _count_rejection(source_stat, assessment["reason"])
                    if (assessment["reason"] == "closed" and official
                            and _specific_url(job.application_url) and not _manual_host(job.application_url)):
                        source_stat["confirmed_expired"].append(job.application_url)
                    continue
                for key, value in (("categories", assessment["eligibility"]), ("age_bands", assessment["age_band"])):
                    counts = source_stat[key]
                    counts[value] = counts.get(value, 0) + 1
                source_stat["coverage"]["early_career"] += int(assessment["eligibility"] == "A")
                if broad_it:
                    job = replace(job, **{key: assessment[key] for key in ("category", "eligibility", "experience")})
            elif not is_eligible(job, now=now, max_age_days=max_age_days):
                continue
            source_stat["eligible"] += 1
            if advanced and not _specific_url(job.application_url):
                _count_rejection(source_stat, "generic_url")
                continue
            if advanced and _manual_host(job.application_url):
                _count_rejection(source_stat, "manual_url")
                continue
            posted = _parse_datetime(job.posted_at)
            posted_day = posted.date().isoformat() if posted else "unknown"
            listing_key = (
                job.company.casefold(), job.title.casefold(), job.location.casefold(), posted_day,
            )
            apply_key = normalize_apply_url(job.application_url)
            if listing_key in seen_listings or (apply_key and apply_key in seen_apply_urls):
                if advanced:
                    _count_rejection(source_stat, "duplicate")
                continue
            checked_at, status = None, "ats_listed" if broad_it and official_active else "not_checked"
            verified = False
            if verify_links and not source_blocked:
                details: dict[str, str] = {}
                kwargs: dict[str, Any] = {"timeout": min(timeout, 8.0)}
                if advanced:
                    kwargs["result"] = details
                verified = verify_application_url(job.application_url, **kwargs)
                checked_at = now
                if verified:
                    status = "verified" if (official_active if broad_it else official) else "http_only"
                elif broad_it:
                    reason = details.get("status", "uncertain")
                    if reason in {"confirmed_expired", "link_failed"}:
                        _count_rejection(source_stat, reason)
                        if reason == "confirmed_expired":
                            source_stat["confirmed_expired"].append(job.application_url)
                        continue
                    # HTTP issues are not closure or proof of availability.
                    status = "ats_listed" if official_active else reason
                elif official and details.get("status") == "uncertain" and _official_posting(source, job.application_url):
                    status = "ats_listed"
                else:
                    if advanced:
                        reason = details.get("status", "link_failed")
                        _count_rejection(source_stat, reason)
                        if reason == "confirmed_expired":
                            source_stat["confirmed_expired"].append(job.application_url)
                    continue
            seen_listings.add(listing_key)
            seen_apply_urls.add(apply_key)
            if advanced:
                source_stat["accepted"] += 1
                source_stat["verified"] += status == "verified"
                counts = source_stat["verification_counts"]
                counts[status] = counts.get(status, 0) + 1
                if broad_it:
                    experience = assessment["experience_category"]
                    counts = source_stat["experience_categories"]
                    counts[experience] = counts.get(experience, 0) + 1
            else:
                source_stat["verified"] += 1
            collected.append(replace(job, application_url_verified=verified,
                                     verification_status=status, last_verified_at=checked_at))
        report(name, index=index, status=source_stat["status"], reason=source_stat["reason"],
               fetched=source_stat["fetched"], eligible=source_stat["eligible"],
               **({key: source_stat[key] for key in ("raw_records", "accepted", "verified", "rejections")} if advanced else {}))
    collected.sort(
        key=lambda job: (
            is_priority_posting(job.posted_at, now=now),
            _parse_datetime(job.posted_at) or datetime.min.replace(tzinfo=timezone.utc),
        ),
        reverse=True,
    )
    return collected, errors
