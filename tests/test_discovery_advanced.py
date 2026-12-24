from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from careerpilot import discovery as d


NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
BASE = d.Job('Acme', 'Application Support Analyst', 'Jebel Ali',
             'https://example.com/jobs/42', 'https://example.com/jobs/42',
             '', None, 'greenhouse')


class AssessmentTests(unittest.TestCase):
    def test_early_career_classification_and_hard_exclusions(self):
        cases = [
            ('Graduate Technology Programme', '<p>No previous experience required.</p>', 'A'),
            ('Application Support Analyst', 'Work with junior colleagues; graduate degree preferred.', 'B'),
            ('Associate Software Engineer', 'Strong Python skills.', 'B'),
            ('Data Analyst', 'Experience: one to two years in analytics.', 'C'),
            ('Trainee Test Engineer', 'Required Experience: 1 - 1 Years.', 'A'),
            ('Junior Full Stack Developer', 'At least 1 year of relevant experience.', 'C'),
            ('Machine Learning Engineer', 'Requirements: 2+ years of hands-on Python development.', 'C'),
            ('Junior AI Engineer', 'At least 3 years developing models.', 'D'),
            ('Junior AI Engineer', 'At least 2–4 years of work experience.', 'C'),
            ('Junior AI Engineer', 'More than 2 years of experience is required.', 'D'),
            ('Junior AI Engineer', 'Three years of experience preferred, not required.', 'A'),
            ('Senior Quality Assurance Engineer', 'No experience required.', 'D'),
            ('QA Automation Intern', 'This vacancy is restricted to UAE nationals.', 'D'),
            ('Junior AI Engineer', '<script>Vacancy closed</script><p>No recruitment fees.</p>', 'A'),
        ]
        for title, description, bucket in cases:
            with self.subTest(title=title, description=description):
                result = d.assess_job(replace(BASE, title=title, description=description), now=NOW)
                self.assertEqual(result['eligibility'], bucket)
                self.assertEqual(result['eligible'], bucket != 'D')
                self.assertTrue(result['category'])
                self.assertTrue(result['experience'])

    def test_job_category_is_the_role_family_not_the_experience_label(self):
        result = d.assess_job(replace(BASE, title='Junior Data Analyst'), now=NOW)
        self.assertEqual(result['category'], 'Data')
        self.assertEqual(result['experience_category'], 'Junior')

    def test_age_bands_and_unambiguous_vacancy_location(self):
        for age, band in [(7, '0-7'), (9, '8-15'), (16, '16-30'), (31, '31+'), (None, 'unknown')]:
            with self.subTest(age=age):
                posted = NOW - timedelta(days=age) if age is not None else None
                result = d.assess_job(replace(BASE, posted_at=posted), now=NOW)
                self.assertEqual(result['age_band'], band)
                self.assertEqual(result['eligible'], age != 31)
        self.assertEqual(d.assess_job(replace(BASE, posted_at=NOW-timedelta(days=9)), now=NOW,
                                     max_age_days=7)['reason'], 'stale')
        self.assertEqual(d.assess_job(replace(BASE, location='Remote (Germany)',
                                            description='Clients in Dubai.'), now=NOW)['reason'], 'non_uae')
        self.assertTrue(d.assess_job(replace(BASE, location='Remote', description='Based in Dubai.'),
                                     now=NOW)['eligible'])


class AdvancedDiscoveryTests(unittest.TestCase):
    def test_advanced_discovery_reports_outcomes_without_promoting_http_checks(self):
        ats = {'name': 'Acme ATS', 'type': 'greenhouse', 'board': 'acme', 'company': 'Acme'}
        feed = {'name': 'Acme RSS', 'type': 'rss', 'company': 'Acme'}
        ats_jobs = [
            {'title': 'Junior Data Analyst', 'location': {'name': 'Dubai'}, 'id': 42,
             'absolute_url': 'https://boards.greenhouse.io/acme/jobs/42'},
            {'title': 'Data Analyst', 'location': {'name': 'Paris'},
             'absolute_url': 'https://example.com/jobs/2'},
        ]
        feed_jobs = [
            {'title': 'Application Support Analyst', 'location': 'Jebel Ali', 'link': 'https://example.com/jobs/3'},
            {'title': 'Accountant', 'location': 'Dubai', 'link': 'https://example.com/jobs/4'},
            {'title': 'Junior Data Analyst', 'location': 'Dubai', 'link': ats_jobs[0]['absolute_url']},
            {'title': 'Data Engineer', 'location': 'Dubai', 'link': 'https://example.com/jobs/5'},
            {'title': 'Data Engineer', 'location': 'Dubai', 'link': 'https://ae.indeed.com/viewjob?jk=abc'},
        ]
        stats = {}
        with patch.object(d, 'fetch_source', side_effect=[ats_jobs, feed_jobs]), patch.object(
            d, 'verify_application_url', side_effect=[True, True, False],
        ) as checked:
            jobs, errors = d.discover_jobs([ats, feed], now=NOW, advanced=True, source_stats=stats)
        self.assertEqual(errors, [])
        self.assertEqual([job.verification_status for job in jobs], ['verified', 'http_only'])
        self.assertEqual([job.last_verified_at for job in jobs], [NOW, NOW])
        self.assertEqual(checked.call_count, 3)
        self.assertEqual(stats['Acme ATS']['raw_records'], 2)
        self.assertEqual(stats['Acme ATS']['rejections'], {'non_uae': 1})
        self.assertEqual(stats['Acme RSS']['eligible'], 4)
        self.assertEqual(stats['Acme RSS']['accepted'], 1)
        self.assertEqual(stats['Acme RSS']['verified'], 0)
        self.assertEqual(stats['Acme RSS']['rejections'], {
            'role_mismatch': 1, 'duplicate': 1, 'link_failed': 1, 'manual_url': 1,
        })

    def test_smartrecruiters_pages_and_counts_records_before_detail_filter(self):
        source = {'name': 'Acme', 'type': 'smartrecruiters', 'account': 'Acme',
                  'company': 'Acme', 'page_size': 1}
        requests = []

        def fetch(url, *, timeout):
            parts = urlsplit(url)
            if parts.path.endswith('/postings'):
                query = parse_qs(parts.query)
                requests.append(query)
                index = int(query['offset'][0])
                rows = [
                    {'id': '101', 'name': 'Accountant', 'location': {'country': 'ae'}},
                    {'id': '102', 'name': 'Technical Support Analyst', 'location': {'country': 'ae'}},
                ]
                return {'content': [rows[index]], 'limit': 1, 'offset': index, 'totalFound': 2}
            self.assertTrue(parts.path.endswith('/postings/102'))
            return {'postingUrl': 'https://jobs.smartrecruiters.com/Acme/102',
                    'applyUrl': 'https://jobs.smartrecruiters.com/Acme/102/apply',
                    'jobAd': {'sections': {'qualifications': {'text': 'No experience required.'}}}}

        stats = {}
        with patch.object(d, '_fetch_json', side_effect=fetch):
            jobs, errors = d.discover_jobs([source], now=NOW, advanced=True, verify_links=False,
                                           source_stats=stats)
        self.assertEqual(errors, [])
        self.assertEqual([job.title for job in jobs], ['Technical Support Analyst'])
        self.assertEqual([job.verification_status for job in jobs], ['not_checked'])
        self.assertEqual([(q['country'], q['offset'], q['limit']) for q in requests],
                         [(['ae'], ['0'], ['1']), (['ae'], ['1'], ['1'])])
        self.assertEqual(stats['Acme']['raw_records'], 2)
        self.assertEqual(stats['Acme']['fetched'], 1)
        self.assertEqual(stats['Acme']['rejections'], {'role_mismatch': 1})

    def test_closure_hook_excludes_uncertainty_and_reconciles_reasons(self):
        source = {'name': 'Acme', 'type': 'greenhouse', 'board': 'acme', 'company': 'Acme'}
        records = [
            {'title': title, 'location': {'name': 'Dubai'}, 'absolute_url': url}
            for title, url in [
                ('Data Analyst', 'https://job-boards.greenhouse.io/acme/jobs/1'),
                ('Software Engineer', 'https://job-boards.greenhouse.io/acme/jobs/2'),
                ('Data Engineer', 'https://job-boards.greenhouse.io/acme/jobs/3'),
                ('AI Engineer', 'https://acme.example/careers'),
            ]
        ]
        records[2]['id'] = 3
        records[2]['content'] = 'This job has been filled.'

        def checked(url, *, timeout, result):
            result['status'] = 'confirmed_expired' if url.endswith('/1') else 'uncertain'
            return False

        stats = {}
        with patch.object(d, 'fetch_source', return_value=records), patch.object(
            d, 'verify_application_url', side_effect=checked,
        ):
            jobs, errors = d.discover_jobs([source], now=NOW, advanced=True, source_stats=stats)
        self.assertEqual(errors, [])
        self.assertEqual([job.verification_status for job in jobs], ['ats_listed'])
        self.assertFalse(jobs[0].application_url_verified)
        row = stats['Acme']
        self.assertCountEqual(row['confirmed_expired'], [records[0]['absolute_url'], records[2]['absolute_url']])
        self.assertEqual(row['verified'], 0)
        self.assertEqual(row['raw_records'], row['accepted'] + sum(row['rejections'].values()))

    def test_workable_separate_requirements_section_is_screened(self):
        detail = d._extract_workable_detail('''# Junior Software Engineer
> Acme · Dubai, UAE
## Description
Build software.
## Requirements
At least 4 years developing applications.
[Apply](https://apply.workable.com/acme/j/ABCD/apply)
''')
        result = d.assess_job(replace(BASE, title=detail['title'], description=detail['description']), now=NOW)
        self.assertEqual(result['reason'], 'experience_above_two')

    def test_advanced_greenhouse_keeps_unknown_age_and_preserves_explicit_metadata(self):
        source = {'name': 'Acme', 'type': 'greenhouse', 'board': 'acme', 'company': 'Acme'}
        records = [{'title': 'Data Analyst', 'location': {'name': 'Dubai'},
                    'absolute_url': 'https://job-boards.greenhouse.io/acme/jobs/1',
                    'updated_at': NOW.isoformat(), 'salary': 'AED 10,000 per month',
                    'requiredSkills': ['SQL', 'Python']}]
        with patch.object(d, 'fetch_source', return_value=records):
            jobs, errors = d.discover_jobs([source], now=NOW, advanced=True, verify_links=False)
        self.assertEqual(errors, [])
        self.assertEqual(len(jobs), 1)
        self.assertIsNone(jobs[0].posted_at)
        self.assertEqual(jobs[0].salary, 'AED 10,000 per month')
        self.assertEqual(jobs[0].required_skills, ('SQL', 'Python'))
