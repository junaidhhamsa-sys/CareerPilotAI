import importlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from careerpilot.discovery import Job
from careerpilot.storage import JobStore


class Selector:
    def generate_json(self, system, user):
        self.payload = json.loads(user)
        self.system = system
        relevant = [item['id'] for item in self.payload['evidence'] if self.keyword in item['text']]
        return {'evidence_ids': relevant + ['fabricated-id', {'text': '10 years as director'}],
                'summary': '10 years as director', 'gaps': ['fabricated gap']}


class TailoredResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.assertIsNotNone(importlib.util.find_spec('careerpilot.tailored_resume'), 'Tailored resume backend missing')
        self.api = importlib.import_module('careerpilot.tailored_resume')

    def test_master_profile_rejects_nonliteral_profile_values_and_preserves_sources(self):
        cv = self.root / 'cv.txt'
        base = self.root / 'profile.json'
        verified = self.root / 'verified_profile.json'
        cv.write_text('Taylor Example\nSkills\nPython, SQL\nEducation\nBSc, Example University\n', encoding='utf-8')
        base.write_text(json.dumps({'full_name': 'Taylor Example', 'skills': ['Python', 'SQL', 'Java'],
                                    'email': 'fabricated@example.test'}), encoding='utf-8')
        before = cv.read_bytes(), base.read_bytes()
        self.api.save_verified_profile(verified, {'projects': 'Built a local inventory tool'})
        result = self.api.load_master_profile(cv, base, verified)
        self.assertEqual(result['full_name'], 'Taylor Example')
        combined = '\n'.join(result.values())
        self.assertIn('Python', combined)
        self.assertIn('Built a local inventory tool', combined)
        self.assertNotIn('Java', combined)
        self.assertNotIn('fabricated@example.test', combined)
        self.assertEqual((cv.read_bytes(), base.read_bytes()), before)
        self.assertEqual(verified.stat().st_mode & 0o777, 0o600)

    def add_job(self, store, category, required):
        url = f'https://example.test/{category}'
        store.save_jobs([Job(company='Example', title=category, location='Dubai', application_url=url,
                             job_url=url, description=f'Position requires {required}.', posted_at=None,
                             source='fixture', category=category, required_skills=[required, 'Terraform'])])
        return next(job['id'] for job in store.list_jobs() if job['category'] == category)

    def test_missing_original_does_not_make_unverified_json_candidate_evidence(self):
        base = self.root / 'profile.json'
        base.write_text(json.dumps({'full_name': 'Unverified Example'}), encoding='utf-8')
        verified = self.root / 'verified-candidate.json'
        self.api.save_verified_profile(verified, {'skills': 'Python', 'unknown': 'unverified field'})
        result = self.api.load_master_profile(self.root / 'missing.txt', base, verified)
        self.assertEqual(result['full_name'], '')
        self.assertEqual(result['skills'], 'Python')
        self.assertNotIn('unknown', result)

    def test_generation_uses_only_allowed_ids_for_five_synthetic_roles(self):
        self.assertTrue(hasattr(self.api, 'generate_resume'), 'Resume generation missing')
        store = JobStore(self.root / 'jobs.sqlite3')
        cases = {'IT Support': 'Active Directory', 'Software Development': 'Python', 'Data & Analytics': 'SQL',
                 'AI & Machine Learning': 'PyTorch', 'Cybersecurity': 'Wireshark'}
        profile = {'full_name': 'Taylor Example', 'email': 'taylor@example.test',
                   'projects': '\n\n'.join(f'Used {term} in a class project.' for term in cases.values())}
        for category, term in cases.items():
            with self.subTest(category=category):
                client = Selector()
                client.keyword = term
                job_id = self.add_job(store, category, term)
                row = self.api.generate_resume(store, job_id, profile, client=client)
                self.assertIn(f'Used {term} in a class project.', row['content'])
                self.assertIn('Professional Summary', row['content'])
                self.assertIn(f'Project experience relevant to {category}', row['content'])
                for other in set(cases.values()) - {term}:
                    self.assertNotIn(f'Used {other} in a class project.', row['content'])
                self.assertNotIn('10 years as director', row['content'])
                self.assertNotIn('fabricated gap', str(row['gaps']))
                self.assertIn('Terraform', str(row['gaps']))
                self.assertNotIn(term, str(row['gaps']))
                self.assertNotIn('taylor@example.test', json.dumps(client.payload))
                self.assertEqual((row['category'], row['version'], row['approved']), (category, 1, False))
                self.assertEqual(store.get_resume_version(row['id']), row)
                self.assertIsNone(store.application_status(job_id))
        newer = self.api.generate_resume(store, job_id, profile, client=client)
        self.assertEqual([r['version'] for r in store.list_resume_versions(job_id)], [2, 1])
        self.assertNotEqual(newer['id'], row['id'])
        self.assertTrue(newer['created_at'])

    def test_same_verified_evidence_produces_distinct_explicitly_targeted_resumes(self):
        store = JobStore(self.root / 'jobs.sqlite3')
        profile = {'full_name': 'Taylor Example', 'education': 'BSc, Example University'}
        selector = Selector()
        selector.keyword = 'BSc'
        a = self.api.generate_resume(store, self.add_job(store, 'Data Analyst', 'SQL'), profile, client=selector)
        b = self.api.generate_resume(store, self.add_job(store, 'Software Engineer', 'Python'), profile, client=selector)
        self.assertIn('Target role: Data Analyst at Example', a['content'])
        self.assertIn('Target role: Software Engineer at Example', b['content'])
        for resume in (a, b):
            self.assertIn('Education\nBSc, Example University', resume['content'])

    def test_separates_confirmed_internship_and_extracts_only_literal_job_keywords(self):
        store = JobStore(self.root / 'work.sqlite3')
        job_id = self.add_job(store, 'QA', 'Python')

        class Model:
            def generate_json(self, *_):
                return {'evidence_ids': [], 'job_keywords': ['Python', 'Invented AWS requirement']}

        result = self.api.generate_resume(store, job_id, {'full_name': 'Taylor Example', 'skills': 'Python',
                                          'internship_experience': 'Tested an inventory application as an intern'}, client=Model())
        self.assertIn('Internship Experience\nTested an inventory application as an intern', result['content'])
        self.assertNotIn('Invented AWS requirement', str(result))

    def test_approval_stores_readable_private_exports_and_locks_the_edit(self):
        self.assertTrue(hasattr(self.api, 'approve_resume'), 'Resume approval missing')
        from docx import Document
        from pypdf import PdfReader

        store = JobStore(self.root / 'jobs.sqlite3')
        job_id = self.add_job(store, 'Software Development', 'Python')
        draft = store.add_resume_version(job_id, 'Taylor Example\n\nSkills\nPython', [])
        content = 'José Example\n\nSkills\nPython & SQL\n<img src="not-a-local-file">'
        self.api.save_resume_edit(store, draft['id'], content)
        approved = self.api.approve_resume(store, draft['id'])
        self.assertEqual(store.get_resume_version(draft['id']), approved)
        self.assertTrue(approved['approved'])
        self.assertTrue(approved['approved_at'])
        self.assertEqual(approved['content'], content)
        self.assertEqual(store.application_status(job_id), None)
        self.assertFalse(store.is_approved(job_id))
        with self.assertRaises(ValueError):
            self.api.save_resume_edit(store, draft['id'], 'Changed after approval')
        self.assertEqual(self.api.approve_resume(store, draft['id']), approved)
        pdf = Path(approved['pdf_path'])
        docx = Path(approved['docx_path'])
        for path in (pdf, docx):
            self.assertTrue(path.is_relative_to(self.root))
            self.assertEqual(path.stat().st_mode & 0o777, 0o400)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertIn('José Example', PdfReader(pdf).pages[0].extract_text())
        self.assertIn('Python & SQL', PdfReader(pdf).pages[0].extract_text())
        self.assertIn('<img src="not-a-local-file">', PdfReader(pdf).pages[0].extract_text())
        self.assertEqual('\n'.join(p.text for p in Document(docx).paragraphs if p.text),
                         '\n'.join(line for line in content.splitlines() if line))
        self.assertFalse(store.get_resume_version(store.add_resume_version(job_id, content, [])['id'])['approved'])

    def test_pdf_wraps_and_preserves_selectable_text_across_pages(self):
        self.assertTrue(hasattr(self.api, 'render_resume'), 'Resume renderer missing')
        from pypdf import PdfReader

        content = 'Taylor Example\n\nProjects\n' + '\n'.join('Example project line ' + str(i) for i in range(150))
        pages = PdfReader(io.BytesIO(self.api.render_resume(content, 'pdf'))).pages
        self.assertGreater(len(pages), 1)
        self.assertIn('Example project line 149', pages[-1].extract_text())
        with self.assertRaises(ValueError):
            self.api.render_resume(content, 'html')

    def test_export_failure_does_not_approve_or_publish_partial_files(self):
        store = JobStore(self.root / 'jobs.sqlite3')
        job_id = self.add_job(store, 'Software Development', 'Python')
        version = store.add_resume_version(job_id, 'Taylor Example\n\nSkills\nPython', [])
        with patch.object(self.api, 'render_resume', side_effect=[b'first format', OSError('second failed')]):
            with self.assertRaises(OSError):
                self.api.approve_resume(store, version['id'])
        self.assertEqual(store.get_resume_version(version['id']), version)
        self.assertFalse((self.root / 'tailored-resumes').exists())

    def test_resume_history_survives_pruning_an_old_posting(self):
        store = JobStore(self.root / 'jobs.sqlite3')
        job_id = self.add_job(store, 'Software Development', 'Python')
        with store._connection() as db:
            db.execute('UPDATE jobs SET posted_at = ? WHERE id = ?', ('2000-01-01T00:00:00+00:00', job_id))
        version = store.add_resume_version(job_id, 'Taylor Example\n\nSkills\nPython', [])
        self.assertEqual(store.prune_expired_jobs(), 0)
        self.assertEqual(store.get_resume_version(version['id']), version)

    def test_first_opt_in_draft_makes_its_database_owner_only(self):
        database = self.root / 'jobs.sqlite3'
        store = JobStore(database)
        job_id = self.add_job(store, 'Software Development', 'Python')
        database.chmod(0o644)
        self.assertEqual(store.list_resume_versions(), [])
        self.assertEqual(database.stat().st_mode & 0o777, 0o644)
        store.add_resume_version(job_id, 'Taylor Example\n\nSkills\nPython', [])
        self.assertEqual(database.stat().st_mode & 0o777, 0o600)

    def test_additive_migration_preserves_existing_jobs_and_application_records(self):
        database = self.root / 'jobs.sqlite3'
        store = JobStore(database)
        job_id = self.add_job(store, 'Software Development', 'Python')
        store.create_application_record(job_id)
        with store._connection() as db:
            db.execute('DROP TABLE resume_versions')
        migrated = JobStore(database)
        self.assertEqual(migrated.application_status(job_id), 'draft')
        self.assertEqual(migrated.list_resume_versions(job_id), [])
        backups = list(database.parent.glob(f'{database.name}.pre-migration-*.sqlite3'))
        self.assertEqual(len(backups), 1)
        from contextlib import closing
        with closing(sqlite3.connect(backups[0])) as snapshot:
            self.assertEqual(snapshot.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(snapshot.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 1)
