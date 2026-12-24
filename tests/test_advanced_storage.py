import hashlib
import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from careerpilot.discovery import Job
from careerpilot.storage import JobStore


class AdvancedStorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "jobs.sqlite3"

    def job(self, **changes):
        return replace(Job(
            company="Acme", title="Developer", location="Dubai", source="portal-a",
            posted_at=datetime(2026, 11, 15, tzinfo=timezone.utc),
            application_url="https://portal-a.example/42", job_url="https://portal-a.example/jobs/42",
            description="Public posting",
        ), **changes)

    def test_distinct_posting_urls_do_not_merge_same_title_and_date_across_portals(self):
        store = JobStore(self.path)
        first = self.job()
        second = self.job(source="portal-b", application_url="https://portal-b.example/20")
        duplicate = self.job(source="portal-c", application_url="https://portal-a.example/42?utm_source=c")
        self.assertEqual(store.save_jobs([first, second, duplicate]), 2)
        self.assertEqual(store.save_jobs([duplicate, second]), 0)
        self.assertEqual({job["source"] for job in store.list_jobs()}, {"portal-a", "portal-b"})

    def test_optional_discovery_metadata_round_trips_without_erasing_on_rediscovery(self):
        store = JobStore(self.path)
        old_job = SimpleNamespace(**{
            key: value for key, value in vars(self.job()).items()
            if key not in {"salary", "verification_status", "last_verified_at", "required_skills"}
        })
        self.assertEqual(store.save_jobs([old_job]), 1)
        self.assertEqual(store.list_jobs()[0]["required_skills"], [])
        job = SimpleNamespace(**vars(old_job), salary="AED 8,000 monthly", verification_status="verified",
                              last_verified_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
                              required_skills=("Python", "SQL"))
        unchecked = SimpleNamespace(**vars(old_job), verification_status="not_checked")
        self.assertEqual(store.save_jobs([job, old_job, unchecked]), 0)
        row = store.list_jobs()[0]
        self.assertEqual(row["salary"], "AED 8,000 monthly")
        self.assertEqual(row["verification_status"], "verified")
        self.assertEqual(row["last_verified_at"], "2026-11-20T00:00:00+00:00")
        self.assertEqual(row["required_skills"], ["Python", "SQL"])
        self.assertEqual(store.get_job(row["id"]), row)

    def test_saved_and_computed_fields_are_independent_of_application_status(self):
        store = JobStore(self.path)
        store.save_jobs([self.job()])
        job_id = store.list_jobs()[0]["id"]
        self.assertTrue(store.create_application_record(job_id, "withdrawn"))
        self.assertTrue(store.update_job_details(job_id, category="IT", eligibility="Eligible", experience="0–2 years"))
        self.assertTrue(store.set_job_saved(job_id, True))
        reopened = JobStore(self.path)
        self.assertEqual(reopened.save_jobs([self.job()]), 0)
        row = reopened.get_job(job_id)
        self.assertEqual((row["category"], row["eligibility"], row["experience"], row["saved"]),
                         ("IT", "Eligible", "0–2 years", True))
        self.assertTrue(reopened.set_job_saved(job_id, False))
        self.assertFalse(store.get_job(job_id)["saved"])
        self.assertEqual(store.application_status(job_id), "withdrawn")
        self.assertFalse(store.set_job_saved(job_id + 1, True))
        self.assertFalse(store.update_job_details(job_id + 1, category="", eligibility="", experience=""))

    def test_prune_keeps_unknown_dates(self):
        store = JobStore(self.path)
        store.save_jobs([self.job(posted_at=None), self.job(application_url="https://example.test/malformed")])
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("UPDATE jobs SET posted_at = 'bad date' WHERE application_url LIKE '%malformed'")
        self.assertEqual(store.prune_expired_jobs(now=datetime(2026, 11, 28, tzinfo=timezone.utc)), 0)
        self.assertEqual(len(store.list_jobs()), 2)

    def test_prune_keeps_saved_postings_and_application_history(self):
        store = JobStore(self.path)
        old_date = datetime(2026, 6, 1, tzinfo=timezone.utc)
        store.save_jobs([
            self.job(title=title, posted_at=old_date, application_url=f"https://example.test/{title}")
            for title in ("saved", "submitted", "draft", "untracked")
        ])
        ids = {row["title"]: row["id"] for row in store.list_jobs()}
        store.set_job_saved(ids["saved"], True)
        store.create_application_record(ids["submitted"], "submitted")
        store.create_application_record(ids["draft"])
        self.assertEqual(store.prune_expired_jobs(now=datetime(2026, 11, 28, tzinfo=timezone.utc)), 2)
        self.assertEqual({row["title"] for row in store.list_jobs()}, {"saved", "submitted"})
        self.assertEqual(store.application_status(ids["submitted"]), "submitted")

    def test_additive_upgrade_backs_up_wal_rows_before_schema_writes(self):
        fingerprint = hashlib.sha256(b"acme|developer|dubai|unknown").hexdigest()
        with closing(sqlite3.connect(self.path)) as legacy:
            legacy.execute("PRAGMA journal_mode = WAL")
            legacy.executescript("""
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE,
                    company TEXT NOT NULL, title TEXT NOT NULL, location TEXT NOT NULL,
                    application_url TEXT NOT NULL, job_url TEXT NOT NULL,
                    description TEXT NOT NULL, posted_at TEXT NOT NULL, source TEXT NOT NULL,
                    employment_type TEXT NOT NULL DEFAULT '',
                    application_url_verified INTEGER NOT NULL DEFAULT 0,
                    discovered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE applications (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    status TEXT NOT NULL CHECK(status IN ('draft','submitted'))
                );
                CREATE TABLE analyses (
                    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    match_score INTEGER NOT NULL, matches_json TEXT NOT NULL DEFAULT '[]',
                    gaps_json TEXT NOT NULL DEFAULT '[]', summary TEXT NOT NULL DEFAULT '',
                    priority_recent INTEGER NOT NULL DEFAULT 0,
                    analyzed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                INSERT INTO analyses (job_id, match_score) VALUES (42, 88);
                INSERT INTO applications VALUES (42, 'submitted');
            """)
            legacy.execute("""INSERT INTO jobs (
                id, fingerprint, company, title, location, application_url, job_url,
                description, posted_at, source
            ) VALUES (42, ?, 'Acme', 'Developer', 'Dubai',
                'https://example.test/42?utm_source=a', '', '', '', 'legacy')""", (fingerprint,))
            legacy.commit()

            store = JobStore(self.path)
            backups = list(self.path.parent.glob("jobs.sqlite3.pre-migration-*.sqlite3"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
            with closing(sqlite3.connect(backups[0])) as backup:
                self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                self.assertEqual(backup.execute("SELECT fingerprint FROM jobs").fetchone(), (fingerprint,))
                self.assertEqual(backup.execute("SELECT status FROM applications").fetchone(), ("submitted",))
                self.assertNotIn("saved", {row[1] for row in backup.execute("PRAGMA table_info(jobs)")})
                self.assertIsNone(backup.execute("SELECT name FROM sqlite_master WHERE name = 'sources'").fetchone())

            self.assertEqual(store.get_job(42)["fingerprint"], fingerprint)
            self.assertEqual(store.get_job(42)["url_key"], "https://example.test/42")
            self.assertFalse(store.get_job(42)["saved"])
            self.assertEqual(store.get_analysis(42)["match_score"], 88)
            self.assertEqual(store.application_status(42), "submitted")
            with self.assertRaises(sqlite3.IntegrityError):
                legacy.execute("INSERT INTO applications (job_id, status) VALUES (42, 'draft')")
            with self.assertRaises(sqlite3.IntegrityError):
                legacy.execute("UPDATE applications SET status = 'invalid' WHERE job_id = 42")
            legacy.rollback()

            JobStore(self.path)
            self.assertEqual(list(self.path.parent.glob("jobs.sqlite3.pre-migration-*.sqlite3")), backups)

    def test_migration_does_not_write_schema_if_backup_cannot_be_created(self):
        with closing(sqlite3.connect(self.path)) as legacy, legacy:
            legacy.executescript("CREATE TABLE retained (value TEXT); INSERT INTO retained VALUES ('keep');")
        with patch("careerpilot.storage.tempfile.mkstemp", side_effect=PermissionError("backup unavailable")):
            with self.assertRaisesRegex(PermissionError, "backup unavailable"):
                JobStore(self.path)
        with closing(sqlite3.connect(self.path)) as legacy:
            self.assertEqual(legacy.execute("SELECT name FROM sqlite_master").fetchall(), [("retained",)])
            self.assertEqual(legacy.execute("SELECT value FROM retained").fetchall(), [("keep",)])

    def test_new_database_does_not_make_a_migration_backup(self):
        self.assertEqual(JobStore(self.path).list_jobs(), [])
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
