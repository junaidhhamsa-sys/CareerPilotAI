from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from careerpilot.gmail_sync import GmailClient, parse_message, sync_gmail
from careerpilot.storage import JobStore
from test_gmail_sync import NOW, URL, message


class GmailRegressionTests(TestCase):
    def test_nested_html_cards_with_duplicate_anchors_and_portal_id(self):
        html = '''<div><div><h3><a href="https://www.linkedin.com/comm/jobs/view/123/?trk=private">Data Engineer</a></h3>
        <div>Acme · Dubai, United Arab Emirates</div><div>Full-time</div>
        <a href="https://www.linkedin.com/jobs/view/123/">View job</a></div>
        <div><h3><a href="https://ae.indeed.com/rc/clk?jk=abcdef1234&tk=private">Software Engineer</a></h3>
        <div>Beta</div><div>Abu Dhabi</div><div>Posted: 2026-11-27</div></div></div>'''
        with patch('socket.getaddrinfo', side_effect=AssertionError('must not resolve links')):
            result = parse_message(message('Top job picks', html, subtype='html'))
        self.assertEqual({job['title']: job['company'] for job in result['jobs']},
                         {'Data Engineer': 'Acme', 'Software Engineer': 'Beta'})
        indeed = next(job for job in result['jobs'] if job['company'] == 'Beta')
        self.assertEqual(indeed['url'], 'https://ae.indeed.com/viewjob?jk=abcdef1234')
        self.assertEqual(indeed['posted_at'], '2026-11-27')

    def test_plain_text_starts_each_listing_and_accepts_standalone_link(self):
        raw = ('Job title: Data Analyst\nCompany: Acme\nLocation: Dubai\n' + URL +
               '\nJob title: Infrastructure Engineer\nCompany: Beta\nLocation: Abu Dhabi\n' + URL + '2')
        parsed = parse_message(message('New vacancies', raw))
        self.assertEqual([item['title'] for item in parsed['jobs']], ['Data Analyst', 'Infrastructure Engineer'])

    def test_private_diagnostics_and_idempotent_reprocessing(self):
        alert = message('Job alert', 'Title: Software Engineer\nCompany: Acme\nLocation: Dubai\nURL: ' + URL)
        non_uae = message('Job alert', 'Title: Senior Data Analyst\nCompany: Example\nLocation: London\nURL: ' + URL + '2')
        unsupported = message('Job alert', 'weekly picks without structured details https://tracking.example.test/click')
        recruiter = message('Quick chat', 'I am a talent acquisition specialist and would like to speak with you.')
        messages = dict(zip(('1', '2', '3', '4'), (alert, non_uae, unsupported, recruiter)))

        class Client:
            def account_key(self): return 'synthetic'
            def messages(self, cutoff):
                self.days = (NOW - cutoff).days
                return iter([*messages, '1'])
            def message(self, mid): return messages[mid]

        client = Client()
        with TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / 'db.sqlite3')
            first = sync_gmail(store, client, now=NOW, days=60)
            self.assertEqual(client.days, 60)
            self.assertEqual([first[k] for k in ('matching_emails', 'examined', 'job_alert_emails', 'vacancies_extracted',
                                                'unsupported_formats', 'recruiter_messages', 'new_jobs')], [4, 4, 3, 2, 1, 1, 1])
            self.assertEqual(first['rejected_reasons'], {'non_uae': 1})
            self.assertEqual(first['parse_reasons'], {'no_supported_vacancy_link': 1})
            self.assertNotIn('tracking.example', str(store.gmail_history()))
            prior_id = store.list_jobs()[0]['id']
            from careerpilot.tailored_resume import generate_resume
            from test_tailored_resume import Selector
            selector = Selector()
            selector.keyword = 'Python'
            resume = generate_resume(store, prior_id, {'full_name': 'Synthetic Candidate',
                                     'projects': 'Built a Python inventory app.'}, client=selector)
            self.assertIn('Built a Python inventory app.', resume['content'])
            second = sync_gmail(store, client, now=NOW, days=7, reprocess=True)
            self.assertEqual((second['examined'], second['new_jobs'], second['duplicates']), (4, 0, 1))
            self.assertEqual([row['id'] for row in store.list_jobs()], [prior_id])
            self.assertEqual(len(store.gmail_jobs()), 1)
            self.assertEqual(len(store.gmail_messages()), 4)
            self.assertEqual(store.get_resume_version(resume['id']), resume)

    def test_query_reaches_body_language_for_unknown_hr_senders(self):
        from urllib.parse import parse_qs, urlsplit
        with patch('careerpilot.gmail_sync.request_json', return_value={}) as request:
            list(GmailClient('synthetic').messages(NOW))
        query = parse_qs(urlsplit(request.call_args.args[0]).query)['q'][0]
        self.assertIn('"talent acquisition"', query)
        self.assertIn('"interview availability"', query)
        self.assertIn('from:naukrigulf.com', query)
        self.assertNotIn('in:inbox', query)

    def test_direct_hr_posting_can_be_both_recruiter_message_and_vacancy(self):
        raw = ('I am a talent acquisition specialist.\n\nTitle: Security Engineer\nCompany: Acme\n'
               'Location: Dubai\nURL: ' + URL)
        parsed = parse_message(message('Quick chat', raw, sender='hr@acme.example'))
        self.assertEqual(parsed['classification'], 'recruiter')
        self.assertEqual(parsed['jobs'][0]['title'], 'Security Engineer')
