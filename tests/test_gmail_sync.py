import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from careerpilot.discovery import Job
from careerpilot.storage import JobStore


NOW = datetime(2026, 11, 29, 20, tzinfo=timezone.utc)
URL = 'https://jobs.lever.co/acme/abcd'


def message(subject, body, *, subtype='plain', sender='alerts@linkedin.com'):
    return {'internalDate': str(int((NOW - timedelta(days=1)).timestamp() * 1000)), 'payload': {
        'headers': [{'name': 'Subject', 'value': subject}, {'name': 'From', 'value': sender}],
        'mimeType': 'multipart/mixed', 'parts': [
            {'mimeType': f'text/{subtype}', 'body': {'data': base64.urlsafe_b64encode(body.encode()).decode()}},
            {'mimeType': 'text/plain', 'filename': 'private.txt', 'body': {'attachmentId': 'never-fetch'}},
        ],
    }}


class GmailTests(TestCase):
    def test_recruitment_categories_and_rejected_attachment_and_links(self):
        from careerpilot.gmail_sync import parse_message, safe_vacancy

        for subject, expected in [('Job offer', 'offer'), ('Application was rejected', 'rejection'),
                                  ('Application received', 'acknowledgement'),
                                  ('Additional information', 'information_request'), ('Recruiter inquiry', 'recruiter')]:
            with self.subTest(subject=subject):
                self.assertEqual(parse_message(message(subject, 'Please check Gmail.'))['classification'], expected)
        alert = message('Job alert', 'Title: Data Analyst\nCompany: Acme\nLocation: Dubai\nDate: 2026-11-28\nURL: ' + URL)
        attachment = alert['payload']['parts'][1]
        attachment['body']['data'] = base64.urlsafe_b64encode(b'Pay a recruitment fee').decode()
        parsed = parse_message(alert)
        self.assertNotIn('posted_at', parsed['jobs'][0])
        self.assertEqual(parsed['classification'], 'job_alert')
        for url in ('https://jobs.lever.co@evil.test/a/b', 'https://jobs.lever.co/a/%2e%2e/redirect',
                    'https://jobs.lever.co/a/%2563lick', 'http://jobs.lever.co/a/b',
                    'https://jobs.lever.co.evil.test/a/b'):
            self.assertEqual(safe_vacancy(url), '')

    def test_google_api_paginates_and_never_requests_attachments(self):
        from careerpilot.gmail_sync import GmailClient
        from urllib.parse import parse_qs, urlsplit
        pages = [{'emailAddress': 'private@example.test'}, {'messages': [{'id': '1'}], 'nextPageToken': 'next'},
                 {'messages': [{'id': '2'}]}, message('Job alert', 'No vacancy')]
        with patch('careerpilot.gmail_sync.request_json', side_effect=pages) as request:
            client = GmailClient('synthetic')
            self.assertNotIn('@', client.account_key())
            self.assertEqual(list(client.messages(NOW)), ['1', '2'])
            client.message('2')
            with self.assertRaises(ValueError):
                client.message('2/attachments/x')
        calls = [urlsplit(c.args[0]) for c in request.call_args_list]
        self.assertEqual([url.path.rsplit('/', 1)[-1] for url in calls], ['profile', 'messages', 'messages', '2'])
        self.assertEqual(parse_qs(calls[2].query)['pageToken'], ['next'])
        self.assertTrue(all(c.netloc == 'gmail.googleapis.com' for c in calls))

    def test_loopback_validates_state_and_exchanges_pkce_locally(self):
        from threading import Thread
        from urllib.parse import urlencode, urlsplit, parse_qs
        from urllib.request import urlopen
        from urllib.error import HTTPError
        import hashlib
        from careerpilot.gmail_auth import GmailAuth, SCOPE

        results, threads, auth_query = [], [], {}
        def open_browser(url):
            auth_query.update(parse_qs(urlsplit(url).query))
            callback = auth_query['redirect_uri'][0]
            def send():
                for state in ('wrong', auth_query['state'][0]):
                    try:
                        with urlopen(callback + '?' + urlencode({'state': state, 'code': 'synthetic'}), timeout=3) as response:
                            results.append(response.status)
                    except HTTPError as exc:
                        with exc:
                            results.append(exc.code)
            threads.append(Thread(target=send))
            threads[0].start()
            return True

        with TemporaryDirectory() as tmp:
            auth = GmailAuth(Path(tmp) / 'auth')
            auth._save(auth.client_path, {'client_id': 'test-id', 'client_secret': 'test-secret'})
            with patch('careerpilot.gmail_auth.webbrowser.open', side_effect=open_browser), patch(
                    'careerpilot.gmail_auth.request_json', return_value={'scope': SCOPE, 'refresh_token': 'synthetic'}) as exchange:
                auth.connect()
            threads[0].join(4)
            self.assertEqual(results, [400, 200])
            self.assertEqual(auth_query['scope'], [SCOPE])
            verifier = exchange.call_args.kwargs['form']['code_verifier']
            self.assertEqual(auth_query['code_challenge'][0], base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('='))
            self.assertTrue(auth.connected())


    def test_scoped_sync_deduplicates_without_cv_or_link_visits(self):
        from careerpilot.gmail_sync import sync_gmail

        alert = ('Title: Senior SAP Consultant\nCompany: Acme\nLocation: Dubai\nExperience: 6 years\n'
                 'Employment type: Full-time\nDescription: Work on SAP integrations.\nURL: ' + URL + '?utm_source=mail')
        interview = message('Interview Invitation', 'Please confirm your interview availability.', sender='hiring@employer.test')
        mails = {'1': message('Job alert', alert), '2': interview,
                 '3': message('Job offer', 'Pay a recruitment fee to proceed.'),
                 '4': message('Job alert', alert.replace('abcd', 'efgh'))}

        class Client:
            gets = []
            def account_key(self): return 'account-a'
            def messages(self, cutoff):
                self.cutoff = cutoff
                yield from mails
            def message(self, mid):
                self.gets.append(mid)
                return mails[mid]

        client = Client()
        with TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / 'jobs.sqlite3')
            store.save_jobs([Job('Acme', 'Senior SAP Consultant', 'Dubai', URL + '/apply', URL, '', None, 'lever')])
            with patch('socket.getaddrinfo', side_effect=AssertionError('must not visit mail links')):
                run = sync_gmail(store, client, now=NOW)
                second = sync_gmail(store, client, now=NOW)
            self.assertEqual(client.cutoff, NOW - timedelta(days=30))
            self.assertEqual((run['new_jobs'], run['duplicates'], second['already_seen']), (1, 1, 4))
            self.assertEqual(client.gets, list(mails))
            rows = store.gmail_jobs()
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(not row['posted_at'] and row['received_at'].startswith('2026-11-28') for row in rows))
            self.assertEqual({r['classification'] for r in store.gmail_messages()}, {'job_alert', 'interview', 'suspicious'})
            self.assertNotIn('Please confirm', str(store.gmail_messages()))
            self.assertEqual(len(store.gmail_history()), 2)

    def test_html_cards_keep_facts_and_reject_unsafe_url(self):
        from careerpilot.gmail_sync import parse_message
        item = parse_message(message('Job alert', '''<article><a href="https://www.linkedin.com/jobs/view/12345/?trackingId=secret">Senior Data Engineer</a>
            <div>Acme</div><div>Dubai, United Arab Emirates</div></article>
            <article><a href="https://jobs.lever.co.evil.test/acme/efg">Software Engineer</a><div>Other</div><div>Dubai</div></article>''', subtype='html'))
        self.assertEqual(len(item['jobs']), 1)
        self.assertEqual(item['jobs'][0]['url'], 'https://www.linkedin.com/jobs/view/12345/')
        self.assertEqual(item['jobs'][0]['company'], 'Acme')
        self.assertGreater(item['unsafe_links'], 0)

    def test_oauth_private_storage_and_scope_rejection(self):
        from careerpilot.gmail_auth import GmailAuth, SCOPE
        with TemporaryDirectory() as tmp:
            auth = GmailAuth(Path(tmp) / 'oauth')
            auth._save(auth.token_path, {'scope': SCOPE, 'refresh_token': 'synthetic'})
            self.assertEqual(auth.token_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(auth.token_path.parent.stat().st_mode & 0o777, 0o700)
            self.assertTrue(auth.connected())
            auth._save(auth.token_path, {'scope': SCOPE + ' https://www.googleapis.com/auth/gmail.modify', 'refresh_token': 'synthetic'})
            self.assertFalse(auth.connected())
            with self.assertRaises(ValueError):
                auth.token()
            auth.disconnect(revoke=False)
            self.assertFalse(auth.token_path.exists())
