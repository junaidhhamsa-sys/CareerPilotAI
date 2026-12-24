import tempfile
import unittest
import base64
import json
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

from careerpilot.cli import run_import_links
from careerpilot.storage import JobStore


class ChannelTests(unittest.TestCase):
    def test_authorized_gmail_raw_export_uses_same_offline_import_path(self):
        msg = EmailMessage()
        msg.set_content('Title: Data Analyst\nCompany: Example\nLocation: Dubai\nURL: https://www.indeed.com/viewjob?jk=abc123\n')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            export = root / 'authorized-export.json'
            export.write_text(json.dumps({'raw': base64.urlsafe_b64encode(msg.as_bytes()).decode().rstrip('=')}))
            with patch('socket.getaddrinfo') as network:
                result = run_import_links(root / 'test.sqlite3', export, gmail_export=True)
            network.assert_not_called()
        self.assertEqual(result['imported'], 1)

    def test_ai_application_graduate_title_and_student_only_requirement(self):
        from careerpilot.discovery import Job, assess_job

        url = 'https://example.test/job/1'
        title = 'AI Application Development Engineer Graduate'
        row = Job('Employer', title, 'Dubai', url, url, 'New graduates are welcome.', None, 'feed')
        self.assertEqual(assess_job(row)['eligibility'], 'A')
        student = Job('Employer', 'Data Analyst Intern', 'Dubai', url, url,
                      'Minimum Qualifications: Currently pursuing a Bachelor’s degree.', None, 'feed')
        self.assertEqual(assess_job(student)['eligibility'], 'D')

    def test_source_diagnostics_counts_location_role_and_early_career_separately(self):
        from datetime import datetime, timezone
        from careerpilot.discovery import discover_jobs

        now = datetime(2026, 11, 28, tzinfo=timezone.utc)
        candidates = [{'title': title, 'location': {'name': city}, 'first_published': '2026-11-25',
                       'absolute_url': f'https://job-boards.greenhouse.io/example/jobs/{i}'}
                      for i, (title, city) in enumerate([('Data Analyst Intern', 'Dubai'),
                                                         ('Recruiter', 'Dubai'), ('Software Engineer', 'London')])]
        stats = {}
        with patch('careerpilot.discovery.fetch_source', return_value=candidates):
            discover_jobs([{'name': 'Example', 'type': 'greenhouse', 'company': 'Example'}], now=now,
                          source_stats=stats, verify_links=False, advanced=True)
        self.assertEqual(stats['Example']['coverage'], {'uae': 2, 'uae_technical': 1, 'early_career': 1})
        self.assertEqual(stats['Example']['pagination'], 'provider board response')

    def test_current_recruitee_payload_keeps_direct_link_and_posted_date(self):
        from careerpilot.discovery import assess_job, parse_recruitee_job

        row = {'title': 'AI & Digital Innovation Intern (Hospitality)', 'city': 'Dubai',
               'published_at': '2026-11-25 11:44:07 UTC', 'careers_url': 'https://example.test/o/intern',
               'careers_apply_url': 'https://example.test/o/intern/c/new',
               'requirements': '<p>Currently pursuing or recently completed a degree.</p>'}
        job = parse_recruitee_job(row, company='Example')
        self.assertEqual(job.application_url, row['careers_apply_url'])
        self.assertEqual(job.posted_at.date().isoformat(), '2026-11-25')
        self.assertEqual(assess_job(job, now=job.posted_at)['eligibility'], 'A')

    def test_eml_import_is_local_and_does_not_invent_posting_date(self):
        msg = EmailMessage()
        msg['Date'] = 'Sat, 28 Nov 2026 09:00:00 +0000'
        msg['From'] = 'Private Sender <private@example.test>'
        msg.set_content('Title: Data Analyst\nCompany: Acme\nLocation: Dubai, UAE\nURL: https://www.linkedin.com/jobs/view/123/?recipient=private\n\n')
        msg.add_attachment(b'Title: Attachments are ignored', maintype='text', subtype='plain', filename='private.txt')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'alert.eml'
            db = Path(temp) / 'jobs.sqlite3'
            path.write_bytes(msg.as_bytes())
            with patch('careerpilot.manual.verify_application_url') as fetch:
                result = run_import_links(db, path)
            fetch.assert_not_called()
            self.assertEqual(result['imported'], 1)
            row, = JobStore(db).list_jobs()
            self.assertEqual((row['eligibility'], row['posted_at'], row['source']), ('B', '', 'Email alert'))
            self.assertEqual(row['application_url'], 'https://www.linkedin.com/jobs/view/123/')
            self.assertEqual(row['verification_status'], '')
            self.assertNotIn('private', str(row).casefold())

    def test_html_alert_does_not_activate_tracking_links(self):
        from careerpilot.alerts import parse_eml
        msg = EmailMessage()
        msg.set_content('<p>Title: Software Engineer</p><p>Company: Acme</p><p>Location: Dubai</p>'
                        '<p><a href="https://www.indeed.com/viewjob?jk=abc123&amp;rid=secret">Apply</a></p>'
                        '<img src="https://tracker.example.test/pixel">', subtype='html')
        results = parse_eml(msg.as_bytes())
        self.assertEqual(results[0]['url'], 'https://www.indeed.com/viewjob?jk=abc123')
        self.assertNotIn('secret', str(results))
