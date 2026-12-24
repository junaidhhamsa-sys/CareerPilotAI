from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from careerpilot import discovery as d
from careerpilot.manual import import_manual_jobs
from careerpilot.refresh import refresh_jobs
from careerpilot.storage import JobStore

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
BASE = d.Job('Acme', 'Senior Cybersecurity Engineer', 'Dubai',
             'https://job-boards.greenhouse.io/acme/jobs/42',
             'https://job-boards.greenhouse.io/acme/jobs/42',
             'UAE nationals only. Must hold an active security clearance. 8 years of experience.',
             None, 'greenhouse')


class BroadITTests(unittest.TestCase):
    def test_broad_assessment_does_not_screen_candidate_eligibility(self):
        cases = [BASE, replace(BASE, title='Data Engineering Intern',
                              description='Must be currently enrolled in a university.'),
                 replace(BASE, title='SAP Functional Consultant',
                         description='SAP S/4HANA certification and 5 years of experience required.')]
        for job in cases:
            with self.subTest(title=job.title):
                self.assertFalse(d.assess_job(job, now=NOW)['eligible'])
                self.assertTrue(d.assess_job(job, now=NOW, broad_it=True)['eligible'])
        for title, location in [('Hotel Receptionist', 'Dubai'), ('Software Engineer', 'Remote (Germany)'),
                                ('Engineering Graduate Programme', 'Dubai'), ('Business Development Manager', 'Dubai')]:
            with self.subTest(title=title):
                self.assertFalse(d.assess_job(replace(BASE, title=title, location=location),
                                              now=NOW, broad_it=True)['eligible'])
        # Context can distinguish a technical vacancy from a similarly titled one.
        for text, expected in [('Perform software tests and write Selenium test suites.', True),
                               ('Inspect food production for hygiene and labeling compliance.', False)]:
            self.assertEqual(d.assess_job(replace(BASE, title='Quality Assurance Engineer', description=text),
                                          now=NOW, broad_it=True)['eligible'], expected)

    def test_experience_labels_are_descriptive_and_ignore_incidental_words(self):
        classifier = getattr(d, 'it_experience', lambda *_: None)
        for title, text, employment, expected in [
            ('Cloud Engineer', '', 'Internship', 'Internships'),
            ('Graduate Software Engineer', '', '', 'Fresh graduate'),
            ('Junior App Developer', '', '', 'Entry level'),
            ('QA Analyst', 'Experience: 0–1 years.', '', '0–1 year experience'),
            ('QA Analyst', 'Requires one to two years of experience.', '', '1–2 years experience'),
            ('QA Analyst (1–2 years)', '', '', '1–2 years experience'),
            ('QA Analyst', '0–1 years', '', '0–1 year experience'),
            ('Senior Software Engineer', 'We also offer an internship opportunity for students.', '', 'Senior level'),
            ('Data Engineer', 'At least 3 years of experience.', '', 'Mid-level'),
            ('Data Engineer', 'At least 6 years of experience.', '', 'Senior level'),
            ('Lead Developer', 'Mentor interns and work with recent graduates.', '', 'Senior level'),
            ('Data Analyst', 'Work with junior colleagues; graduate degree preferred.', '', 'Experience unspecified'),
        ]:
            with self.subTest(expected=expected, title=title):
                self.assertEqual(classifier(title, text, employment), expected)

    def test_older_requires_current_official_evidence_not_reachability(self):
        ats = {'name': 'ATS', 'type': 'greenhouse', 'board': 'acme', 'company': 'Acme'}
        rss = {'name': 'RSS', 'type': 'rss', 'company': 'Acme'}
        old = (NOW - timedelta(days=31)).isoformat()
        records = [[{'title': 'Security Architect', 'location': {'name': 'Dubai'}, 'first_published': old,
                     'absolute_url': BASE.job_url}], [
            {'title': 'Data Engineer', 'location': 'Dubai', 'published': old, 'link': 'https://example.com/jobs/1'},
            {'title': 'Cloud Engineer', 'location': 'Dubai', 'link': 'https://example.com/jobs/2'},
            {'title': 'Web Developer', 'location': 'Dubai', 'published': (NOW - timedelta(days=30)).isoformat(),
             'link': 'https://example.com/jobs/3'},
        ]]
        stats = {}
        with patch.object(d, 'fetch_source', side_effect=records), patch.object(d, 'verify_application_url', return_value=True):
            jobs, errors = d.discover_jobs([ats, rss], now=NOW, broad_it=True, source_stats=stats)
        self.assertEqual(errors, [])
        self.assertEqual({job.title for job in jobs}, {'Security Architect', 'Cloud Engineer', 'Web Developer'})
        self.assertEqual(stats['RSS']['rejections'], {'stale': 1})

    def test_network_uncertainty_is_not_closure(self):
        ats = {'name': 'ATS', 'type': 'greenhouse', 'board': 'acme', 'company': 'Acme'}
        records = [{'title': title, 'location': {'name': 'Dubai'}, 'absolute_url': url}
                   for title, url in [('Senior Cybersecurity Engineer', BASE.job_url),
                                      ('Software Engineer', BASE.job_url.replace('42', '43'))]]

        def verify(url, *, timeout, result):
            result['status'] = 'confirmed_expired' if url.endswith('42') else 'not_found'
            return False

        stats = {}
        with patch.object(d, 'fetch_source', return_value=records), patch.object(d, 'verify_application_url', side_effect=verify):
            jobs, errors = d.discover_jobs([ats], now=NOW, broad_it=True, source_stats=stats)
        self.assertEqual(errors, [])
        self.assertEqual([job.title for job in jobs], ['Software Engineer'])
        self.assertEqual(stats['ATS']['confirmed_expired'], [BASE.job_url])
        self.assertFalse(jobs[0].application_url_verified)

    def test_production_refresh_uses_broad_mode_and_preserves_history(self):
        records = [
            {'title': BASE.title, 'location': {'name': 'Dubai'}, 'absolute_url': BASE.job_url,
             'content': BASE.description},
            {'title': 'Data Analyst', 'location': {'name': 'Dubai'}, 'content': 'This job has been filled.',
             'absolute_url': BASE.job_url.replace('42', '43')},
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = JobStore(root / 'test.sqlite3')
            closed_url = records[1]['absolute_url']
            store.save_jobs([replace(BASE, title='Data Analyst', application_url=closed_url, job_url=closed_url)])
            store.save_analysis(1, {'match_score': 5})
            config = root / 'sources.json'
            config.write_text('{"sources":[{"name":"Acme","type":"greenhouse","board":"acme","company":"Acme"}]}')
            with patch.object(d, '_fetch_json', return_value={'jobs': records}):
                result = refresh_jobs(config, store.path, verify_links=False)
            self.assertEqual(result['new_jobs'], 1)
            self.assertEqual(result['expired_removed'], 1)
            self.assertEqual(store.get_job(1)['verification_status'], 'confirmed_expired')
            self.assertEqual(store.get_analysis(1)['match_score'], 5)
            self.assertEqual(store.get_job(2)['category'], 'Cybersecurity')
            self.assertEqual(result['applications_submitted'], 0)

    def test_manual_broad_import_is_opt_in_and_does_not_trust_claimed_verification(self):
        record = {'url': BASE.job_url, 'company': BASE.company, 'title': BASE.title,
                  'location': BASE.location, 'description': BASE.description, 'verified': True}
        with TemporaryDirectory() as tmp, patch('careerpilot.manual._is_public_http_url', return_value=True):
            store = JobStore(Path(tmp) / 'test.sqlite3')
            self.assertEqual(import_manual_jobs(store, [record], verify=False, now=NOW)['imported'], 0)
            old = {**record, 'posted_at': (NOW - timedelta(days=31)).isoformat()}
            self.assertEqual(import_manual_jobs(store, [old], verify=False, now=NOW, broad_it=True)['imported'], 0)
            self.assertEqual(import_manual_jobs(store, [record, record], verify=False, now=NOW, broad_it=True)['imported'], 1)
            stored = store.get_job(1)
            self.assertIn(stored['verification_status'], ('', 'not_checked'))
            self.assertFalse(stored['application_url_verified'])

    def test_broad_smartrecruiters_detail_expands_senior_older_and_unknown_rows(self):
        source = {'name': 'ATS', 'type': 'smartrecruiters', 'account': 'Acme', 'company': 'Acme', 'max_details': 2}
        old = (NOW - timedelta(days=60)).isoformat()
        offers = [{'id': '41', 'name': 'Senior Network Engineer', 'releasedDate': old},
                  {'id': '42', 'name': 'ERP Consultant'}, {'id': '43', 'name': 'Accountant'}]
        for offer in offers:
            offer['location'] = {'country': 'ae'}

        def fetch(url, *, timeout):
            if '/postings?' in url:
                return {'content': offers, 'totalFound': len(offers)}
            posting_id = url.rsplit('/', 1)[-1]
            return {'postingUrl': f'https://jobs.smartrecruiters.com/Acme/{posting_id}',
                    'description': 'Certification is mandatory.'}

        stats = {}
        with patch.object(d, '_fetch_json', side_effect=fetch):
            jobs, errors = d.discover_jobs([source], now=NOW, broad_it=True, verify_links=False, source_stats=stats)
        self.assertEqual(errors, [])
        self.assertEqual({job.title for job in jobs}, {'Senior Network Engineer', 'ERP Consultant'})
        self.assertEqual(stats['ATS']['detail_requests'], 2)
        self.assertEqual(stats['ATS']['rejections'], {'role_mismatch': 1})

    def test_broad_discovery_rejects_private_application_urls_even_without_link_probe(self):
        source = {'type': 'rss', 'company': 'Acme'}
        records = [{'title': 'IT Manager', 'location': 'Dubai', 'link': 'http://127.0.0.1/jobs/1'},
                   {'title': 'IT Officer', 'location': 'Dubai', 'link': 'http://some-device.local/jobs/1'}]
        with patch.object(d, 'fetch_source', return_value=records):
            jobs, errors = d.discover_jobs([source], now=NOW, broad_it=True, verify_links=False)
        self.assertEqual(errors, [])
        self.assertEqual(jobs, [])

    def test_older_ats_vacancy_requires_publicly_listed_state(self):
        source = {'name': 'ATS', 'type': 'ashby', 'org': 'Acme', 'company': 'Acme'}
        old = (NOW - timedelta(days=60)).isoformat()
        jobs = [{'title': 'Senior QA Engineer', 'location': 'Dubai', 'publishedAt': old,
                 'jobUrl': 'https://jobs.ashbyhq.com/Acme/41', 'isListed': False},
                {'title': 'Senior Data Engineer', 'location': 'Dubai', 'publishedAt': old,
                 'jobUrl': 'https://jobs.ashbyhq.com/Acme/42', 'isListed': True}]
        stats = {}
        with patch.object(d, 'fetch_source', return_value=jobs):
            accepted, errors = d.discover_jobs([source], now=NOW, broad_it=True, verify_links=False, source_stats=stats)
        self.assertEqual(errors, [])
        self.assertEqual([job.title for job in accepted], ['Senior Data Engineer'])
        self.assertEqual(stats['ATS']['confirmed_expired'], [])
