from contextlib import closing
import sqlite3
import unittest

from careerpilot.application_duplicates import duplicate_matches as matches


class ApplicationDuplicateTests(unittest.TestCase):
    @staticmethod
    def job(**fields):
        return {'company': 'Acme Inc.', 'title': 'DevOps Engineer', 'location': 'Dubai, UAE'} | fields

    def test_specific_url_uses_existing_tracking_normalization(self):
        result = matches(
            {'id': 1, 'application_url': 'https://www.example.com/careers/jobs/platform-engineer-14/?utm_medium=email#details'},
            [{'id': 2, 'job_url': 'https://example.com/careers/jobs/platform-engineer-14'}],
        )
        self.assertEqual(result, [{'job_id': 2, 'confidence': 'definite', 'reason': 'Same specific vacancy URL.'}])

    def test_equivalent_portal_vacancy_routes(self):
        pairs = [
            ('https://job-boards.greenhouse.io/acme/jobs/123',
             'https://boards.greenhouse.io/embed/job_app?for=acme&token=123'),
            ('https://jobs.lever.co/acme/c61a7e9e-8020-440a-8880-9b25eebeab43',
             'https://jobs.lever.co/acme/c61a7e9e-8020-440a-8880-9b25eebeab43/apply?lever-source=email'),
            ('https://jobs.ashbyhq.com/acme/10fb6884-e0ba-434a-9a59-fb56f1fabccd',
             'https://jobs.ashbyhq.com/acme/10fb6884-e0ba-434a-9a59-fb56f1fabccd/application'),
            ('https://jobs.smartrecruiters.com/Acme/744000013991010-title-a',
             'https://jobs.smartrecruiters.com/Acme/744000013991010-title-b/apply'),
            ('https://acme.wd1.myworkdayjobs.com/en-US/External/job/Dubai/Old-Title_R01234',
             'https://acme.wd1.myworkdayjobs.com/External/job/Abu-Dhabi/New-Title_R01234/apply'),
            ('https://ae.linkedin.com/comm/jobs/view/devops-engineer-123456789',
             'https://www.linkedin.com/jobs/view/123456789/?trk=alert'),
            ('https://www.indeed.com/viewjob?jk=abcdef1234567890',
             'https://ae.indeed.com/rc/clk?jk=abcdef1234567890&from=email'),
        ]
        for first, second in pairs:
            with self.subTest(first=first):
                result = matches({'application_url': first}, [{'id': 9, 'job_url': second}])
                self.assertEqual([(r['job_id'], r['confidence']) for r in result], [(9, 'definite')])

    def test_unrelated_tenants_do_not_match_equal_portal_ids(self):
        pairs = [
            ('https://boards.greenhouse.io/acme/jobs/123', 'https://boards.greenhouse.io/other/jobs/123'),
            ('https://jobs.lever.co/acme/synthetic-id', 'https://jobs.lever.co/other/synthetic-id'),
            ('https://acme.wd1.myworkdayjobs.com/External/job/Dubai/Title_R01234',
             'https://other.wd1.myworkdayjobs.com/External/job/Dubai/Title_R01234'),
        ]
        for first, second in pairs:
            with self.subTest(first=first):
                self.assertEqual(matches({'job_url': first}, [{'id': 2, 'job_url': second}]), [])

    def test_metadata_is_review_only_across_sources(self):
        job = self.job(id=1, source='linkedin', job_url='https://www.linkedin.com/jobs/view/111')
        candidates = [self.job(id=1), self.job(id=2, source='indeed', title='  DEVOPS — Engineer ',
                      location='Dubai UAE', job_url='https://www.indeed.com/viewjob?jk=abcdef1234567890'),
                      self.job(id=3, location='Abu Dhabi'), self.job(id=4, location='Not specified'), self.job()]
        self.assertEqual(matches(job, iter(candidates)), [
            {'job_id': 2, 'confidence': 'possible', 'reason': 'Same company, normalized title and location; verify manually.'},
        ])

    def test_explicit_employer_id_cross_posts(self):
        job = self.job(id=1, employer_vacancy_id='ENG-149', source='lever')
        candidates = [self.job(id=2, location='', vacancy_id='ENG-149', source='linkedin'),
                      self.job(id=3, company='Different Employer', vacancy_id='ENG-149'),
                      self.job(id=4, vacancy_id='ENG-150')]
        self.assertEqual(matches(job, candidates), [
            {'job_id': 2, 'confidence': 'definite', 'reason': 'Same employer vacancy or requisition ID.'},
        ])

    def test_workday_requisition_matches_explicit_employer_requisition(self):
        job = self.job(job_url='https://acme.wd1.myworkdayjobs.com/External/job/Dubai/Engineer_R01234')
        result = matches(job, [self.job(id=8, requisition_id='R01234', title='Different title')])
        self.assertEqual([(r['job_id'], r['confidence']) for r in result], [(8, 'definite')])

    def test_distinct_authoritative_ids_override_matching_text_and_url(self):
        shared = 'https://example.com/jobs/platform-engineer'
        with self.subTest('distinct employer IDs'):
            self.assertEqual(matches(self.job(job_url=shared, employer_vacancy_id='ENG-149'), [
                self.job(id=2, job_url=shared, employer_vacancy_id='ENG-150'),
            ]), [])
        with self.subTest('distinct IDs from same portal namespace'):
            self.assertEqual(matches(self.job(job_url=shared, application_url='https://www.linkedin.com/jobs/view/111'), [
                self.job(id=2, job_url=shared, application_url='https://www.linkedin.com/jobs/view/222'),
            ]), [])

    def test_conflicting_same_scope_urls_do_not_produce_definite(self):
        job = self.job(job_url='https://www.linkedin.com/jobs/view/111',
                       application_url='https://www.linkedin.com/jobs/view/222')
        result = matches(job, [self.job(id=8, job_url='https://www.linkedin.com/jobs/view/111')])
        self.assertEqual([(r['job_id'], r['confidence']) for r in result], [(8, 'possible')])

    def test_unsafe_listing_and_ambiguous_urls_are_not_strong_evidence(self):
        urls = (
            'https://example.com/',
            'https://example.com/careers/jobs/search',
            'https://example.com/jobs/about',
            'https://example.com/jobs/search?jobId=123',
            'https://example.com/jobs?jobId=123&JobID=456',
            'https://example.com/jobs/engineer?redirect=https://elsewhere.example',
            'https://example.com/jobs/%2e%2e/jobs/engineer',
            'https://example.com/jobs%2Fengineer',
            'https://example.com/jobs/engineer%00',
            'https://user@example.com/jobs/engineer',
            'https://example.com:444/jobs/engineer',
            'https://127.0.0.1/jobs/engineer',
            'https://example.com/jobs/engineer\n',
            'https://jobs.lever.co/acme/open-positions',
            'https://www.linkedin.com/x/jobs/view/123/extra',
            'https://www.indeed.com/jobs/support?jk=abcdef1234567890',
            'https://www.indeed.com/viewjob?jk=abcdef1234567890&JK=other',
            'https://www.linkedin.com/jobs/view/123?next=https://elsewhere.example',
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(matches({'job_url': url}, [{'id': 1, 'job_url': url}]), [])

    def test_unfamiliar_query_fields_that_can_identify_vacancy_are_not_dropped(self):
        shared = 'https://example.com/jobs/platform-engineer?referenceId='
        self.assertEqual(matches({'job_url': shared + '1'}, [{'id': 1, 'job_url': shared + '2'}]), [])

    def test_greenhouse_board_token_and_job_application_route(self):
        job = {'job_url': 'https://job-boards.greenhouse.io/acme?gh_jid=123'}
        result = matches(job, [{'id': 8, 'application_url': 'https://boards.greenhouse.io/acme/jobs/123/apply'}])
        self.assertEqual([(r['job_id'], r['confidence']) for r in result], [(8, 'definite')])

    def test_unrelated_encoded_query_values_do_not_collapse(self):
        base = 'https://example.com/jobs/platform-engineer?referenceId='
        self.assertEqual(matches({'job_url': base + '%FE'}, [{'id': 1, 'job_url': base + '%FF'}]), [])

    def test_contradictory_greenhouse_selector_is_not_definite(self):
        url = 'https://boards.greenhouse.io/acme/jobs/123?gh_jid=456'
        self.assertEqual(matches({'job_url': url}, [{'id': 2, 'job_url': url}]), [])

    def test_distinct_scoped_query_ids_do_not_trigger_review(self):
        url = 'https://example.com/jobs?jobId='
        self.assertEqual(matches(self.job(job_url=url + '123'), [self.job(id=2, job_url=url + '456')]), [])

    def test_jobstore_style_sqlite_rows_are_supported(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            candidate = db.execute('SELECT 2 AS id, ? AS job_url', ('https://example.com/jobs/engineer',)).fetchone()
            result = matches({'id': 1, 'job_url': candidate['job_url']}, [candidate])
        self.assertEqual([(r['job_id'], r['confidence']) for r in result], [(2, 'definite')])
