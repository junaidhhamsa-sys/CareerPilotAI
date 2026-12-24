"""SQLite persistence for discovered jobs and duplicate-application guarding."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from contextlib import closing, contextmanager, nullcontext
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Callable, Iterable

from .discovery import Job, normalize_apply_url


APPLICATION_STATUSES = {"draft", "ready_for_review", "approved", "submitted", "rejected", "withdrawn"}
TRACKER_STAGES = ("Not Applied", "Preparing", "Awaiting Review", "Ready to Apply", "Applied", "Under Review",
                  "Interview Scheduled", "Interview Completed", "Rejected", "Offer Received", "Withdrawn")
TRACKING_STAGES = (*TRACKER_STAGES, "Form Filled", "Requires Manual Action", "Ready for Review")
_LEGACY_STAGES = {"draft": "Preparing", "ready_for_review": "Ready to Apply", "approved": "Ready to Apply",
                  "submitted": "Applied", "rejected": "Rejected", "withdrawn": "Withdrawn"}
_APPLICATION_ADDITIONS = {"tracking_stage": "TEXT NOT NULL DEFAULT ''", "browser_review_json": "TEXT NOT NULL DEFAULT ''",
                          "updated_at": "TEXT NOT NULL DEFAULT ''"}
_JOB_ADDITIONS = {
    "url_key": "TEXT NOT NULL DEFAULT ''",
    "category": "TEXT NOT NULL DEFAULT ''",
    "eligibility": "TEXT NOT NULL DEFAULT ''",
    "experience": "TEXT NOT NULL DEFAULT ''",
    "salary": "TEXT NOT NULL DEFAULT ''",
    "verification_status": "TEXT NOT NULL DEFAULT ''",
    "last_verified_at": "TEXT NOT NULL DEFAULT ''",
    "required_skills": "TEXT NOT NULL DEFAULT '[]'",
    "saved": "INTEGER NOT NULL DEFAULT 0 CHECK(saved IN (0, 1))",
}
_ANALYSIS_ADDITIONS = {"score_criteria": "TEXT NOT NULL DEFAULT ''", "evidence_score": "INTEGER"}


def tracker_state_sql(alias: str) -> str:
    """Translate legacy application and browser stages without overwriting them."""
    stage, status = f"{alias}.tracking_stage", f"{alias}.status"
    return f"""CASE
        WHEN {stage} IN ('Applied','Under Review','Interview Scheduled','Interview Completed','Rejected','Offer Received','Withdrawn') THEN {stage}
        WHEN {status}='submitted' THEN 'Applied'
        WHEN {status}='rejected' THEN 'Rejected'
        WHEN {status}='withdrawn' THEN 'Withdrawn'
        WHEN {stage} IN ('Requires Manual Action','Ready for Review') THEN 'Awaiting Review'
        WHEN {stage}='Form Filled' THEN 'Preparing'
        WHEN COALESCE({stage}, '') <> '' THEN {stage}
        WHEN {status}='ready_for_review' THEN 'Awaiting Review'
        WHEN {status}='approved' THEN 'Ready to Apply'
        WHEN {status}='draft' THEN 'Preparing'
        ELSE 'Not Applied' END"""


_SCHEMA_OBJECTS = {
    "jobs", "applications", "analyses", "approvals", "cover_letters", "form_drafts",
    "sources", "source_runs", "source_runs_checked_idx", "jobs_url_key_idx", "application_materials", "resume_versions",
    "gmail_processed", "gmail_job_links", "gmail_sync_runs",
    "application_queue", "job_review", "application_packages", "application_package_tasks", "application_reviews",
    "application_tracking", "application_status_history", "application_recruitment_links", "recruitment_hints",
    "track_application_insert", "track_application_update", "application_history_job_idx",
}


class JobStore:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        schema = """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY,
                    fingerprint TEXT NOT NULL UNIQUE,
                    company TEXT NOT NULL,
                    title TEXT NOT NULL,
                    location TEXT NOT NULL,
                    application_url TEXT NOT NULL,
                    job_url TEXT NOT NULL,
                    description TEXT NOT NULL,
                    posted_at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    employment_type TEXT NOT NULL DEFAULT '',
                    application_url_verified INTEGER NOT NULL DEFAULT 0,
                    discovered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS applications (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    status TEXT NOT NULL DEFAULT 'draft'
                        CHECK(status IN ('draft','ready_for_review','approved','submitted','rejected','withdrawn')),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS analyses (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    match_score INTEGER NOT NULL DEFAULT 0,
                    matches_json TEXT NOT NULL DEFAULT '[]',
                    gaps_json TEXT NOT NULL DEFAULT '[]',
                    summary TEXT NOT NULL DEFAULT '',
                    priority_recent INTEGER NOT NULL DEFAULT 0,
                    analyzed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    reference TEXT NOT NULL,
                    approved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS cover_letters (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    letter_text TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS application_tracking (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE RESTRICT,
                    resume_ref TEXT NOT NULL DEFAULT '', application_date TEXT NOT NULL DEFAULT '',
                    method TEXT NOT NULL DEFAULT '', interview_date TEXT NOT NULL DEFAULT '',
                    followup_date TEXT NOT NULL DEFAULT '', followup_completed TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS application_status_history (
                    id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    previous_status TEXT NOT NULL, status TEXT NOT NULL, recorded_at TEXT NOT NULL,
                    origin TEXT NOT NULL DEFAULT 'Application record'
                );
                CREATE INDEX IF NOT EXISTS application_history_job_idx ON application_status_history(job_id,id);
                CREATE TABLE IF NOT EXISTS application_recruitment_links (
                    message_key TEXT PRIMARY KEY REFERENCES gmail_processed(message_key) ON DELETE CASCADE,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE RESTRICT,
                    classification TEXT NOT NULL, status_applied TEXT NOT NULL DEFAULT '',
                    linked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS recruitment_hints (
                    message_key TEXT PRIMARY KEY REFERENCES gmail_processed(message_key) ON DELETE CASCADE,
                    hints_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS application_materials (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    content_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS application_queue (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    status TEXT NOT NULL DEFAULT 'Queued', priority INTEGER NOT NULL DEFAULT 0,
                    completed_steps INTEGER NOT NULL DEFAULT 0 CHECK(completed_steps BETWEEN 0 AND 4),
                    attempts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS application_packages (
                    id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE RESTRICT,
                    version INTEGER NOT NULL CHECK(version > 0),
                    input_key TEXT NOT NULL, content_json TEXT NOT NULL,
                    pdf BLOB NOT NULL, docx BLOB NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('Draft','Approved','Rejected','Superseded')),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    approved_at TEXT, UNIQUE(job_id, version)
                );
                CREATE TABLE IF NOT EXISTS application_reviews (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE RESTRICT,
                    package_id INTEGER NOT NULL REFERENCES application_packages(id) ON DELETE RESTRICT,
                    destination TEXT NOT NULL, destination_key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0),
                    status TEXT NOT NULL CHECK(status IN ('Draft','Approved for Preview','Reviewed','Rejected','Submitted — Confirmed')),
                    document_scope TEXT NOT NULL DEFAULT '[]', report_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS application_package_tasks (
                    job_id INTEGER PRIMARY KEY REFERENCES application_queue(job_id) ON DELETE CASCADE,
                    input_key TEXT NOT NULL DEFAULT '', base_version INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'Pending', completed_steps INTEGER NOT NULL DEFAULT 0,
                    checkpoint_json TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS job_review (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    verification_json TEXT NOT NULL DEFAULT '{}', eligibility_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS gmail_processed (
                    message_key TEXT PRIMARY KEY, received_at TEXT NOT NULL,
                    classification TEXT NOT NULL, portal TEXT NOT NULL, unsafe_links INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS gmail_job_links (
                    message_key TEXT NOT NULL REFERENCES gmail_processed(message_key) ON DELETE CASCADE,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE, portal TEXT NOT NULL,
                    PRIMARY KEY(message_key, job_id)
                );
                CREATE TABLE IF NOT EXISTS gmail_sync_runs (
                    id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT NOT NULL, summary_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS resume_versions (
                    id INTEGER PRIMARY KEY,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE RESTRICT,
                    category TEXT NOT NULL,
                    company TEXT NOT NULL,
                    title TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version > 0),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    approved_at TEXT,
                    approved INTEGER NOT NULL DEFAULT 0 CHECK(approved IN (0, 1)),
                    content TEXT NOT NULL,
                    gaps_json TEXT NOT NULL,
                    pdf_path TEXT,
                    docx_path TEXT,
                    CHECK ((approved = 0 AND approved_at IS NULL AND pdf_path IS NULL AND docx_path IS NULL)
                        OR (approved = 1 AND approved_at IS NOT NULL AND pdf_path IS NOT NULL AND docx_path IS NOT NULL)),
                    UNIQUE(job_id, version)
                );
                CREATE TABLE IF NOT EXISTS form_drafts (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    fields_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'disabled',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS sources (
                    name TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    company TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'company',
                    mode TEXT NOT NULL DEFAULT 'automatic',
                    url TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    verified_at TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS source_runs (
                    id INTEGER PRIMARY KEY,
                    checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    fetched INTEGER NOT NULL DEFAULT 0,
                    eligible INTEGER NOT NULL DEFAULT 0,
                    verified INTEGER NOT NULL DEFAULT 0,
                    error TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS source_runs_checked_idx ON source_runs(checked_at);
        """
        with self._connection() as connection:
            # Serialize schema inspection, backup and migration against other writers.
            connection.execute("BEGIN IMMEDIATE")
            objects = dict(connection.execute("SELECT name, type FROM sqlite_master"))
            missing = {}
            for table, additions in (("jobs", _JOB_ADDITIONS), ("analyses", _ANALYSIS_ADDITIONS),
                                     ("applications", _APPLICATION_ADDITIONS)):
                columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
                missing[table] = {name: spec for name, spec in additions.items() if name not in columns}
            if _SCHEMA_OBJECTS <= objects.keys() and not any(missing.values()):
                return
            if self._has_existing_rows(connection, objects):
                self._backup_before_migration()

            # executescript() may commit the transaction; execute the static DDL individually.
            for statement in schema.strip().rstrip(";").split(";"):
                connection.execute(statement)
            for table, additions in missing.items():
                actual_columns = {row['name'] for row in connection.execute(f'PRAGMA table_info({table})')}
                for name, spec in additions.items():
                    if name not in actual_columns:
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {spec}")
            if "jobs" in objects and "url_key" in missing["jobs"]:
                for row in connection.execute("SELECT id, application_url FROM jobs").fetchall():
                    connection.execute(
                        "UPDATE jobs SET url_key = ? WHERE id = ?",
                        (normalize_apply_url(str(row["application_url"])), row["id"]),
                    )
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_url_key_idx ON jobs(url_key)")
            previous, current = tracker_state_sql('OLD'), tracker_state_sql('NEW')
            stamp = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
            connection.execute(f"""CREATE TRIGGER IF NOT EXISTS track_application_insert AFTER INSERT ON applications
                WHEN ({current}) <> 'Not Applied' BEGIN
                    INSERT INTO application_status_history(job_id,previous_status,status,recorded_at)
                    VALUES(NEW.job_id,'Not Applied',({current}),{stamp});
                END""")
            connection.execute(f"""CREATE TRIGGER IF NOT EXISTS track_application_update AFTER UPDATE OF status,tracking_stage ON applications
                WHEN ({previous}) <> ({current}) BEGIN
                    INSERT INTO application_status_history(job_id,previous_status,status,recorded_at)
                    VALUES(NEW.job_id,({previous}),({current}),{stamp});
                END""")
            baseline = tracker_state_sql('a')
            connection.execute(f"""INSERT INTO application_status_history(job_id,previous_status,status,recorded_at,origin)
                SELECT a.job_id,'',({baseline}),COALESCE(strftime('%Y-%m-%dT%H:%M:%fZ',a.updated_at),{stamp}),'Baseline snapshot'
                FROM applications a WHERE NOT EXISTS (SELECT 1 FROM application_status_history h WHERE h.job_id=a.job_id)""")

    @staticmethod
    def _has_existing_rows(connection: sqlite3.Connection, objects: dict) -> bool:
        for name, kind in objects.items():
            if kind == "table" and not name.startswith("sqlite_"):
                identifier = '"' + name.replace('"', '""') + '"'
                if connection.execute(f"SELECT 1 FROM {identifier} LIMIT 1").fetchone():
                    return True
        return False

    def _backup_before_migration(self) -> None:
        fd, filename = tempfile.mkstemp(
            dir=self.path.parent, prefix=f"{self.path.name}.pre-migration-", suffix=".sqlite3",
        )
        os.close(fd)
        try:
            # A separate read-only connection sees committed WAL data and avoids backing up
            # from the connection holding the write reservation.
            uri = self.path.absolute().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(filename)) as backup:
                source.backup(backup)
                backup.execute("PRAGMA journal_mode = DELETE")
        except BaseException:
            Path(filename).unlink(missing_ok=True)
            raise

    @staticmethod
    def _legacy_fingerprint(job: Job) -> str:
        posted_day = job.posted_at.astimezone(timezone.utc).date().isoformat() if job.posted_at else "unknown"
        parts = (job.company, job.title, job.location, posted_day)
        canonical = "|".join(" ".join(part.casefold().split()) for part in parts)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def _fingerprint(cls, job: Job) -> str:
        posting_url = normalize_apply_url(job.application_url) or normalize_apply_url(job.job_url)
        identity = ("url", posting_url) if posting_url else ("source", job.source.casefold().strip())
        canonical = json.dumps((cls._legacy_fingerprint(job), identity))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _job_metadata(job: Job) -> tuple[str, str, str, str, str, str, str]:
        verified_at = getattr(job, "last_verified_at", None)
        if isinstance(verified_at, datetime):
            if verified_at.tzinfo is None:
                verified_at = verified_at.replace(tzinfo=timezone.utc)
            verified_at = verified_at.astimezone(timezone.utc).isoformat()
        skills = getattr(job, "required_skills", None) or []
        if isinstance(skills, str):
            skills = [skills]
        verification_status = str(getattr(job, "verification_status", None) or "")
        # The discovery default carries no new evidence. Leave room for the legacy flag
        # to serve as a fallback, and never overwrite an earlier result with this default.
        if verification_status == "not_checked" and not verified_at:
            verification_status = ""
        return (
            str(getattr(job, "salary", None) or ""),
            verification_status,
            str(verified_at or ""),
            json.dumps(list(skills)),
            str(getattr(job, "category", "") or ""),
            str(getattr(job, "eligibility", "") or ""),
            str(getattr(job, "experience", "") or ""),
        )

    def save_jobs(self, jobs: Iterable[Job], *, _transaction: sqlite3.Connection | None = None) -> int:
        """Insert new jobs; refresh supplied metadata on duplicates without changing their IDs."""
        jobs = list(jobs)
        if not jobs:
            return 0
        with (self._connection() if _transaction is None else nullcontext(_transaction)) as connection:
            # Serialize the lookup and insert; url_key is indexed but intentionally not unique.
            if _transaction is None:
                connection.execute("BEGIN IMMEDIATE")
            inserted = 0
            for job in jobs:
                url_key = normalize_apply_url(job.application_url)
                fingerprint = self._fingerprint(job)
                existing = None
                if url_key:
                    existing = connection.execute(
                        "SELECT id FROM jobs WHERE url_key = ? ORDER BY id LIMIT 1", (url_key,),
                    ).fetchone()
                else:
                    legacy = connection.execute(
                        "SELECT id, source, job_url FROM jobs WHERE fingerprint = ? AND url_key = ''",
                        (self._legacy_fingerprint(job),),
                    ).fetchone()
                    if (legacy and legacy["source"].casefold().strip() == job.source.casefold().strip()
                            and normalize_apply_url(legacy["job_url"]) == normalize_apply_url(job.job_url)):
                        existing = legacy
                if existing is None:
                    existing = connection.execute(
                        "SELECT id FROM jobs WHERE fingerprint = ?", (fingerprint,),
                    ).fetchone()
                metadata = self._job_metadata(job)
                if existing is not None:
                    if metadata != ("", "", "", "[]", "", "", ""):
                        connection.execute(
                            """UPDATE jobs SET
                                salary = COALESCE(NULLIF(?, ''), salary),
                                verification_status = COALESCE(NULLIF(?, ''), verification_status),
                                last_verified_at = COALESCE(NULLIF(?, ''), last_verified_at),
                                required_skills = COALESCE(NULLIF(?, '[]'), required_skills),
                                category = COALESCE(NULLIF(?, ''), category),
                                eligibility = COALESCE(NULLIF(?, ''), eligibility),
                                experience = COALESCE(NULLIF(?, ''), experience)
                            WHERE id = ?""",
                            (*metadata, existing["id"]),
                        )
                    continue
                posted_at = job.posted_at.astimezone(timezone.utc).isoformat() if job.posted_at else ""
                inserted += connection.execute(
                    """INSERT INTO jobs (
                        fingerprint, company, title, location, application_url, job_url,
                        description, posted_at, source, employment_type,
                        application_url_verified, url_key, salary, verification_status,
                        last_verified_at, required_skills, category, eligibility, experience
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(fingerprint) DO NOTHING""",
                    (
                        fingerprint, job.company, job.title, job.location,
                        job.application_url, job.job_url, job.description, posted_at,
                        job.source, job.employment_type, int(job.application_url_verified), url_key,
                        *metadata,
                    ),
                ).rowcount
            return inserted

    @staticmethod
    def _job_row(row: sqlite3.Row) -> dict:
        job = dict(row)
        job["required_skills"] = json.loads(job["required_skills"])
        job["saved"] = bool(job["saved"])
        return job

    def list_jobs(self) -> list[dict]:
        with self._connection() as connection:
            rows = connection.execute("SELECT * FROM jobs ORDER BY posted_at DESC, id DESC").fetchall()
            return [self._job_row(row) for row in rows]

    def dashboard_jobs(self, *, include_drafts: bool, include_expired: bool):
        """Stream a consistent dashboard snapshot without per-vacancy queries."""
        draft_columns = ", c.letter_text, f.enabled AS form_enabled, f.fields_json, f.status AS form_status, f.created_at AS form_created_at" if include_drafts else ""
        draft_joins = "LEFT JOIN cover_letters c ON c.job_id = j.id LEFT JOIN form_drafts f ON f.job_id = j.id" if include_drafts else ""
        with self._connection() as connection:
            for row in connection.execute(f"""SELECT j.*, n.match_score, n.summary AS analysis_summary,
                n.matches_json, n.gaps_json, n.score_criteria, n.evidence_score,
                a.status AS application_status, p.job_id IS NOT NULL AS approved {draft_columns}
                FROM jobs j LEFT JOIN analyses n ON n.job_id = j.id
                LEFT JOIN applications a ON a.job_id = j.id LEFT JOIN approvals p ON p.job_id = j.id
                {draft_joins}
                WHERE ? OR j.verification_status <> 'confirmed_expired'
                ORDER BY j.posted_at DESC, j.id DESC""", (include_expired,)):
                yield self._job_row(row)

    def gmail_seen(self, message_key: str) -> bool:
        with self._connection() as connection:
            return bool(connection.execute('SELECT 1 FROM gmail_processed WHERE message_key=?', (message_key,)).fetchone())

    def job_reviews(self) -> dict[int, dict]:
        with self._connection() as connection:
            return {r['job_id']: {'verification': json.loads(r['verification_json']),
                                 'eligibility': json.loads(r['eligibility_json'])}
                    for r in connection.execute('SELECT * FROM job_review')}

    def save_job_review(self, job_id: int, kind: str, result: dict) -> None:
        columns = {'verification': 'verification_json', 'manual_verification': 'verification_json',
                   'eligibility': 'eligibility_json'}
        column = columns[kind]
        with self._connection() as connection:
            if column == 'verification_json':
                connection.execute('BEGIN IMMEDIATE')
                row = connection.execute('SELECT verification_json FROM job_review WHERE job_id=?', (job_id,)).fetchone()
                previous = json.loads(row['verification_json']) if row else {}
                if kind == 'manual_verification':
                    vacancy = connection.execute('SELECT application_url FROM jobs WHERE id=?', (job_id,)).fetchone()
                    if vacancy is None:
                        raise ValueError('Vacancy not found')
                    result = previous | {'manual': result | {'application_url': vacancy['application_url']}}
                elif 'manual' in previous:
                    result = result | {'manual': previous['manual']}
            connection.execute(f'''INSERT INTO job_review(job_id, {column}) VALUES(?, ?)
                ON CONFLICT(job_id) DO UPDATE SET {column}=excluded.{column}''',
                               (job_id, json.dumps(result, ensure_ascii=False)))

    def save_gmail_message(self, message_key: str, summary: dict, candidates: list[tuple[Job, str]], *, link_key, reprocess=False) -> tuple[int, int, bool]:
        """Atomically record a message and its vacancies without replacing existing ATS rows."""
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            values = (message_key, summary['received_at'], summary['classification'], summary['portal'], summary['unsafe_links'])
            if not connection.execute('INSERT OR IGNORE INTO gmail_processed VALUES(?, ?, ?, ?, ?)', values).rowcount:
                if not reprocess:
                    return 0, 0, False
                connection.execute('''UPDATE gmail_processed SET received_at=?, classification=?, portal=?, unsafe_links=?
                    WHERE message_key=?''', (*values[1:], message_key))
            if 'recruitment_hints' in summary:
                from .recruitment_tracking import record_recruitment_hints

                record_recruitment_hints(self, message_key, summary, connection=connection)
            if not candidates:
                return 0, 0, True
            index = {}
            for row in connection.execute('SELECT id, application_url, job_url FROM jobs ORDER BY id'):
                for url in (row['application_url'], row['job_url']):
                    if key := link_key(url):
                        index.setdefault(key, row['id'])
            new = duplicates = 0
            for job, portal in candidates:
                key = link_key(job.application_url)
                job_id = index.get(key)
                if job_id is None:
                    added = self.save_jobs([job], _transaction=connection)
                    job_id = connection.execute('SELECT id FROM jobs WHERE url_key=? ORDER BY id LIMIT 1',
                                                (normalize_apply_url(job.application_url),)).fetchone()[0]
                    index[key] = job_id
                    new += added
                    duplicates += 1 - added
                else:
                    duplicates += 1
                connection.execute('INSERT OR IGNORE INTO gmail_job_links VALUES(?, ?, ?)', (message_key, job_id, portal))
            return new, duplicates, True

    def record_gmail_run(self, started_at: str, finished_at: str, summary: dict) -> None:
        with self._connection() as connection:
            connection.execute('INSERT INTO gmail_sync_runs(started_at,finished_at,summary_json) VALUES(?,?,?)',
                               (started_at, finished_at, json.dumps(summary)))

    def gmail_history(self) -> list[dict]:
        with self._connection() as connection:
            return [{**json.loads(r['summary_json']), 'started_at': r['started_at'], 'finished_at': r['finished_at']}
                    for r in connection.execute('SELECT * FROM gmail_sync_runs ORDER BY id DESC LIMIT 50')]

    def gmail_messages(self) -> list[dict]:
        with self._connection() as connection:
            return [dict(r) for r in connection.execute('''SELECT received_at, classification, portal, unsafe_links
                FROM gmail_processed WHERE classification != 'ignored' ORDER BY received_at DESC LIMIT 300''')]

    def gmail_jobs(self) -> list[dict]:
        with self._connection() as connection:
            return [dict(r) for r in connection.execute('''SELECT j.id, j.posted_at,
                MAX(m.received_at) AS received_at, GROUP_CONCAT(DISTINCT l.portal) AS email_portal
                FROM gmail_job_links l JOIN gmail_processed m USING(message_key) JOIN jobs j ON j.id=l.job_id
                GROUP BY j.id ORDER BY received_at DESC, j.id''')]

    def mark_confirmed_expired(self, urls: Iterable[str]) -> int:
        """Mark an evidenced closure without deleting its job or related history."""
        keys = {key for url in urls if (key := normalize_apply_url(url))}
        if not keys:
            return 0
        checked_at = datetime.now(timezone.utc).isoformat()
        with self._connection() as connection:
            return connection.executemany(
                """UPDATE jobs SET verification_status = 'confirmed_expired',
                   application_url_verified = 0, last_verified_at = ?
                   WHERE url_key = ? AND verification_status != 'confirmed_expired'""",
                ((checked_at, key) for key in keys),
            ).rowcount

    def update_job_details(
        self, job_id: int, *, category: str | None, eligibility: str | None, experience: str | None,
    ) -> bool:
        """Store computed display details for a job; return whether the job exists."""
        details = tuple(str(value) if value is not None else "" for value in (category, eligibility, experience))
        with self._connection() as connection:
            return connection.execute(
                "UPDATE jobs SET category = ?, eligibility = ?, experience = ? WHERE id = ?",
                (*details, job_id),
            ).rowcount > 0

    def set_job_saved(self, job_id: int, saved: bool) -> bool:
        """Set a job's bookmark independently of its application status."""
        with self._connection() as connection:
            return connection.execute(
                "UPDATE jobs SET saved = ? WHERE id = ?", (int(bool(saved)), job_id),
            ).rowcount > 0

    def prune_expired_jobs(
        self, *, now: datetime | None = None, max_age_days: int = 30,
    ) -> int:
        """Prune dated, unsaved postings outside the discovery window without application history."""
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        cutoff = now.astimezone(timezone.utc) - timedelta(days=max_age_days)
        expired_ids: list[int] = []
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for row in connection.execute("""
                SELECT jobs.id, jobs.posted_at FROM jobs
                LEFT JOIN applications ON applications.job_id = jobs.id
                WHERE jobs.saved = 0 AND COALESCE(applications.status, 'draft') = 'draft'
                    AND NOT EXISTS (SELECT 1 FROM resume_versions WHERE resume_versions.job_id = jobs.id)
                    AND NOT EXISTS (SELECT 1 FROM application_packages WHERE application_packages.job_id = jobs.id)
                    AND NOT EXISTS (SELECT 1 FROM application_queue WHERE application_queue.job_id = jobs.id)
                    AND NOT EXISTS (SELECT 1 FROM application_reviews WHERE application_reviews.job_id = jobs.id)
                    AND NOT EXISTS (SELECT 1 FROM application_tracking WHERE application_tracking.job_id = jobs.id)
                    AND NOT EXISTS (SELECT 1 FROM application_status_history h WHERE h.job_id = jobs.id
                                    AND (h.status NOT IN ('Not Applied','Preparing') OR h.previous_status NOT IN ('','Not Applied','Preparing')))
                    AND NOT EXISTS (SELECT 1 FROM application_recruitment_links WHERE application_recruitment_links.job_id = jobs.id)
            """):
                try:
                    posted = datetime.fromisoformat(str(row["posted_at"]).replace("Z", "+00:00"))
                    if posted.tzinfo is None:
                        posted = posted.replace(tzinfo=timezone.utc)
                    if posted.astimezone(timezone.utc) < cutoff:
                        expired_ids.append(int(row["id"]))
                except (OverflowError, ValueError):
                    continue
            connection.executemany(
                "DELETE FROM jobs WHERE id = ?", [(job_id,) for job_id in expired_ids]
            )
        return len(expired_ids)

    def create_application_record(self, job_id: int, status: str = "draft") -> bool:
        """Reserve one application row per job; does not submit anything."""
        if status not in APPLICATION_STATUSES:
            raise ValueError(f"Unsupported application status: {status}")
        with self._connection() as connection:
            before = connection.total_changes
            connection.execute(
                "INSERT INTO applications (job_id, status) VALUES (?, ?) ON CONFLICT(job_id) DO NOTHING",
                (job_id, status),
            )
            return connection.total_changes > before

    def application_status(self, job_id: int) -> str | None:
        with self._connection() as connection:
            row = connection.execute("SELECT status FROM applications WHERE job_id = ?", (job_id,)).fetchone()
            return str(row["status"]) if row else None

    def tracking_stage(self, job_id: int) -> str:
        with self._connection() as connection:
            row = connection.execute("SELECT status, tracking_stage FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        return (row["tracking_stage"] or _LEGACY_STAGES[row["status"]]) if row else "Not Applied"

    def record_tracking_stage(self, job_id: int, stage: str, *, confirmed_submission: bool = False,
                              confirmed_distinct: bool = False) -> None:
        """Record the user's report, without contacting an employer or altering approval."""
        if stage not in TRACKING_STAGES:
            raise ValueError("Unknown application stage")
        if stage == "Applied" and not confirmed_submission and self.tracking_stage(job_id) != "Applied":
            raise ValueError("Confirm that you submitted the application yourself")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if stage == "Applied":
                from .application_tracker import check_submission_overlap

                check_submission_overlap(connection, job_id, confirmed_distinct=confirmed_distinct)
            connection.execute("""INSERT INTO applications(job_id, tracking_stage) VALUES(?, ?)
                ON CONFLICT(job_id) DO UPDATE SET tracking_stage=excluded.tracking_stage,
                updated_at=CURRENT_TIMESTAMP""", (job_id, stage))

    def record_browser_review(self, job_id: int, stage: str, summary: dict) -> None:
        if stage not in {"Preparing", "Form Filled", "Requires Manual Action", "Ready for Review"}:
            raise ValueError("A browser review cannot record submission or an outcome")
        # Store counts and a timestamp, not DOM text, values, names, or paths.
        counts = {key: len(summary.get(key) or []) for key in ("completed", "missing", "manual", "documents", "warnings")}
        counts["checked_at"] = datetime.now(timezone.utc).isoformat()
        with self._connection() as connection:
            connection.execute("""INSERT INTO applications(job_id, tracking_stage, browser_review_json) VALUES(?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET browser_review_json=excluded.browser_review_json,
                tracking_stage=CASE WHEN applications.status IN ('submitted','rejected','withdrawn') OR
                    applications.tracking_stage IN ('Applied','Under Review','Interview Scheduled','Interview Completed','Rejected','Offer Received','Withdrawn')
                    THEN applications.tracking_stage ELSE excluded.tracking_stage END,
                updated_at=CURRENT_TIMESTAMP""", (job_id, stage, json.dumps(counts)))

    def get_browser_review(self, job_id: int) -> dict | None:
        with self._connection() as connection:
            row = connection.execute("SELECT browser_review_json FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def get_application_materials(self, job_id: int) -> dict[str, str] | None:
        with self._connection() as connection:
            row = connection.execute("SELECT content_json FROM application_materials WHERE job_id = ?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _resume_row(row: sqlite3.Row) -> dict:
        resume = dict(row)
        resume['approved'] = bool(resume['approved'])
        if 'gaps_json' in resume:
            resume['gaps'] = json.loads(resume.pop('gaps_json'))
        return resume

    def list_resume_versions(self, job_id: int | None = None, *, include_content: bool = True) -> list[dict]:
        columns = ('*' if include_content else 'id, job_id, category, company, title, version, created_at, '
                   'updated_at, approved_at, approved, pdf_path, docx_path')
        with self._connection() as connection:
            sql, params = f'SELECT {columns} FROM resume_versions', ()
            if job_id is not None:
                sql += ' WHERE job_id = ?'
                params = (job_id,)
            return [self._resume_row(row) for row in connection.execute(sql + ' ORDER BY id DESC', params)]

    def get_resume_version(self, resume_id: int) -> dict | None:
        with self._connection() as connection:
            row = connection.execute('SELECT * FROM resume_versions WHERE id = ?', (resume_id,)).fetchone()
            return self._resume_row(row) if row else None

    def add_resume_version(self, job_id: int, content: str, gaps: list[str]) -> dict:
        # Unlike discovered job data, the opt-in draft can contain candidate information.
        database = self.path.resolve()
        database.chmod(0o600)
        for suffix in ('-journal', '-wal', '-shm'):
            sidecar = database.with_name(database.name + suffix)
            try:
                sidecar.chmod(0o600)
            except FileNotFoundError:
                pass
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            now = datetime.now(timezone.utc).isoformat()
            cursor = connection.execute('''INSERT INTO resume_versions
                (job_id, category, company, title, version, created_at, updated_at, content, gaps_json)
                SELECT id, category, company, title,
                    (SELECT COALESCE(MAX(version), 0) + 1 FROM resume_versions WHERE job_id = jobs.id),
                    ?, ?, ?, ? FROM jobs WHERE id = ?''',
                (now, now, content, json.dumps(gaps, ensure_ascii=False), job_id))
            if cursor.rowcount != 1:
                raise ValueError('Job not found')
            return self._resume_row(connection.execute('SELECT * FROM resume_versions WHERE id = ?',
                                                      (cursor.lastrowid,)).fetchone())

    def update_resume_content(self, resume_id: int, content: str) -> None:
        with self._connection() as connection:
            updated = connection.execute('''UPDATE resume_versions SET content = ?, updated_at = ?
                WHERE id = ? AND approved = 0''', (content, datetime.now(timezone.utc).isoformat(), resume_id))
            if updated.rowcount != 1:
                row = connection.execute('SELECT approved FROM resume_versions WHERE id = ?', (resume_id,)).fetchone()
                raise ValueError('Approved resumes cannot be edited' if row else 'Resume version not found')

    def approve_resume_version(self, resume_id: int, render: Callable[[str, str], bytes]) -> dict:
        # Render before taking the write lock, then verify the rendered snapshot is still current.
        snapshot = self.get_resume_version(resume_id)
        if snapshot is None:
            raise ValueError('Resume version not found')
        if snapshot['approved']:
            return snapshot
        documents = {fmt: render(snapshot['content'], fmt) for fmt in ('pdf', 'docx')}
        export_dir = None
        try:
            with self._connection() as connection:
                connection.execute('BEGIN IMMEDIATE')
                row = connection.execute('SELECT * FROM resume_versions WHERE id = ?', (resume_id,)).fetchone()
                if row is None:
                    raise ValueError('Resume version not found')
                if row['approved']:
                    return self._resume_row(row)
                if row['content'] != snapshot['content']:
                    raise ValueError('Resume changed while rendering; review it and approve again')
                database = self.path.resolve()
                root = database.parent / 'tailored-resumes'
                root.mkdir(mode=0o700, exist_ok=True)
                if root.is_symlink() or root.stat().st_mode & 0o077:
                    raise PermissionError('Resume export directory must be private and not a symlink')
                export_dir = Path(tempfile.mkdtemp(prefix=f'job-{row["job_id"]}-v{row["version"]}-', dir=root))
                paths = {}
                for fmt, data in documents.items():
                    path = export_dir / f'resume.{fmt}'
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, 'wb') as stream:
                        stream.write(data)
                    path.chmod(0o400)
                    paths[fmt] = str(path)
                now = datetime.now(timezone.utc).isoformat()
                connection.execute('''UPDATE resume_versions SET approved = 1, approved_at = ?, updated_at = ?,
                    pdf_path = ?, docx_path = ? WHERE id = ?''', (now, now, paths['pdf'], paths['docx'], resume_id))
                return self._resume_row(connection.execute('SELECT * FROM resume_versions WHERE id = ?',
                                                          (resume_id,)).fetchone())
        except BaseException:
            if export_dir is not None:
                shutil.rmtree(export_dir)
            raise

    def save_application_materials(self, job_id: int, materials: dict[str, str], *, create_only: bool = False) -> None:
        payload = json.dumps(materials, ensure_ascii=False)
        with self._connection() as connection:
            suffix = ("DO NOTHING" if create_only else
                      "DO UPDATE SET content_json=excluded.content_json, updated_at=CURRENT_TIMESTAMP")
            connection.execute("INSERT INTO application_materials(job_id, content_json) VALUES(?, ?) "
                               f"ON CONFLICT(job_id) {suffix}", (job_id, payload))
            connection.execute("""INSERT INTO applications(job_id, tracking_stage) VALUES(?, 'Preparing')
                ON CONFLICT(job_id) DO UPDATE SET tracking_stage='Preparing'
                WHERE applications.tracking_stage='Not Applied' AND applications.status='draft'""", (job_id,))

    def save_analysis(self, job_id: int, analysis: dict) -> bool:
        with self._connection() as connection:
            before = connection.total_changes
            connection.execute(
                """INSERT INTO analyses (
                    job_id, match_score, matches_json, gaps_json, summary, priority_recent,
                    score_criteria, evidence_score
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    match_score=excluded.match_score,
                    matches_json=excluded.matches_json,
                    gaps_json=excluded.gaps_json,
                    summary=excluded.summary,
                    priority_recent=excluded.priority_recent,
                    score_criteria=excluded.score_criteria,
                    evidence_score=excluded.evidence_score,
                    analyzed_at=CURRENT_TIMESTAMP""",
                (
                    job_id,
                    int(analysis.get("match_score", 0)),
                    json.dumps(list(analysis.get("matches") or [])),
                    json.dumps(list(analysis.get("gaps") or [])),
                    str(analysis.get("summary") or ""),
                    int(bool(analysis.get("priority_recent"))),
                    str(analysis.get("score_criteria") or ""),
                    analysis.get("evidence_score"),
                ),
            )
            return connection.total_changes > before

    def get_analysis(self, job_id: int) -> dict | None:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM analyses WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return None
        return {
            "match_score": int(row["match_score"]),
            "matches": json.loads(row["matches_json"]),
            "gaps": json.loads(row["gaps_json"]),
            "summary": str(row["summary"]),
            "priority_recent": bool(row["priority_recent"]),
            "analyzed_at": str(row["analyzed_at"]),
            "score_criteria": str(row["score_criteria"] or ""),
            "evidence_score": row["evidence_score"],
        }

    def record_approval(self, job_id: int, reference: str) -> bool:
        """Record explicit human approval. This never submits an application."""
        with self._connection() as connection:
            before = connection.total_changes
            connection.execute(
                "INSERT INTO approvals (job_id, reference) VALUES (?, ?) ON CONFLICT(job_id) DO NOTHING",
                (job_id, str(reference)),
            )
            connection.execute(
                "UPDATE applications SET status = 'approved', updated_at = CURRENT_TIMESTAMP WHERE job_id = ?",
                (job_id,),
            )
            return connection.total_changes > before

    def is_approved(self, job_id: int) -> bool:
        with self._connection() as connection:
            row = connection.execute("SELECT 1 FROM approvals WHERE job_id = ?", (job_id,)).fetchone()
        return row is not None

    def set_application_status(self, job_id: int, status: str) -> bool:
        if status not in APPLICATION_STATUSES:
            raise ValueError(f"Unsupported application status: {status}")
        with self._connection() as connection:
            before = connection.total_changes
            connection.execute(
                "UPDATE applications SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE job_id = ?",
                (status, job_id),
            )
            return connection.total_changes > before

    def get_job(self, job_id: int) -> dict | None:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job_row(row) if row else None

    def save_cover_letter(self, job_id: int, letter_text: str) -> bool:
        with self._connection() as connection:
            before = connection.total_changes
            connection.execute(
                """INSERT INTO cover_letters (job_id, letter_text) VALUES (?, ?)
                ON CONFLICT(job_id) DO UPDATE SET letter_text = excluded.letter_text,
                    created_at = CURRENT_TIMESTAMP""",
                (job_id, str(letter_text)),
            )
            return connection.total_changes > before

    def get_cover_letter(self, job_id: int) -> str | None:
        with self._connection() as connection:
            row = connection.execute("SELECT letter_text FROM cover_letters WHERE job_id = ?", (job_id,)).fetchone()
        return str(row["letter_text"]) if row else None

    def save_form_draft(self, job_id: int, draft: dict) -> bool:
        with self._connection() as connection:
            before = connection.total_changes
            connection.execute(
                """INSERT INTO form_drafts (job_id, enabled, fields_json, status) VALUES (?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    fields_json = excluded.fields_json,
                    status = excluded.status,
                    created_at = CURRENT_TIMESTAMP""",
                (
                    job_id,
                    int(bool(draft.get("enabled"))),
                    json.dumps(dict(draft.get("fields") or {})),
                    str(draft.get("status") or "draft"),
                ),
            )
            return connection.total_changes > before

    def get_form_draft(self, job_id: int) -> dict | None:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM form_drafts WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return None
        return {
            "enabled": bool(row["enabled"]),
            "fields": json.loads(row["fields_json"]),
            "status": str(row["status"]),
            "created_at": str(row["created_at"]),
        }

    # Source management -------------------------------------------------

    def upsert_sources(self, sources: Iterable[dict]) -> int:
        """Store configured sources; preserve user's enabled setting on updates."""
        values = []
        for source in sources:
            name = str(source.get("name") or "").strip()
            if not name:
                continue
            values.append((
                name,
                str(source.get("type") or ""),
                str(source.get("company") or ""),
                str(source.get("category") or "company"),
                str(source.get("mode") or (
                    "manual" if str(source.get("type") or "").lower() == "manual" else "automatic"
                )),
                str(source.get("url") or ""),
                int(bool(source.get("enabled", True))),
                str(source.get("verified_at") or ""),
                str(source.get("notes") or ""),
            ))
        if not values:
            return 0
        with self._connection() as connection:
            before = connection.total_changes
            existing = {
                str(row["name"]): bool(row["enabled"])
                for row in connection.execute("SELECT name, enabled FROM sources").fetchall()
            }
            values = [
                row[:6] + (int(existing[row[0]]) if row[0] in existing else row[6],) + row[7:]
                for row in values
            ]
            connection.executemany(
                """INSERT INTO sources (
                    name, type, company, category, mode, url, enabled, verified_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    type=excluded.type, company=excluded.company,
                    category=excluded.category, mode=excluded.mode,
                    url=excluded.url, verified_at=excluded.verified_at,
                    notes=excluded.notes, updated_at=CURRENT_TIMESTAMP""",
                values,
            )
            return connection.total_changes - before

    def list_sources(self) -> list[dict]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM sources ORDER BY category, name"
            ).fetchall()
        return [
            {
                "name": str(row["name"]),
                "type": str(row["type"]),
                "company": str(row["company"]),
                "category": str(row["category"]),
                "mode": str(row["mode"]),
                "url": str(row["url"]),
                "enabled": bool(row["enabled"]),
                "verified_at": str(row["verified_at"]),
                "notes": str(row["notes"]),
            }
            for row in rows
        ]

    def get_source(self, name: str) -> dict | None:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM sources WHERE name = ?", (str(name),)).fetchone()
        if not row:
            return None
        return {
            "name": str(row["name"]),
            "type": str(row["type"]),
            "company": str(row["company"]),
            "category": str(row["category"]),
            "mode": str(row["mode"]),
            "url": str(row["url"]),
            "enabled": bool(row["enabled"]),
            "verified_at": str(row["verified_at"]),
            "notes": str(row["notes"]),
        }

    def source_enabled_overrides(self) -> dict[str, bool]:
        return {source["name"]: source["enabled"] for source in self.list_sources()}

    def set_source_enabled(self, name: str, enabled: bool) -> bool:
        with self._connection() as connection:
            before = connection.total_changes
            connection.execute(
                "UPDATE sources SET enabled = ?, updated_at = CURRENT_TIMESTAMP WHERE name = ?",
                (int(bool(enabled)), str(name)),
            )
            return connection.total_changes > before

    def record_source_runs(self, stats: dict[str, dict]) -> int:
        values = [
            (
                str(name),
                str(details.get("status") or ("error" if details.get("error") else "ok")),
                int(details.get("fetched") or 0),
                int(details.get("eligible") or 0),
                int(details.get("verified") or 0),
                str(details.get("error") or ""),
            )
            for name, details in stats.items()
        ]
        if not values:
            return 0
        with self._connection() as connection:
            connection.executemany(
                """INSERT INTO source_runs
                    (name, status, fetched, eligible, verified, error)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                values,
            )
            return len(values)

    def list_source_runs(self, *, limit: int = 200) -> list[dict]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM source_runs ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [{
            "name": str(row["name"]),
            "status": str(row["status"]),
            "checked_at": str(row["checked_at"]),
            "fetched": int(row["fetched"]),
            "eligible": int(row["eligible"]),
            "verified": int(row["verified"]),
            "error": str(row["error"]),
        } for row in rows]
