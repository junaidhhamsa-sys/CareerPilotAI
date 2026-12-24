"""Offline Phase 5 source coverage and availability tests."""

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from careerpilot import discovery as d
from careerpilot.refresh import refresh_jobs
from careerpilot.sources import load_sources, source_mode, validate_sources


NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)
REGISTRY = Path(__file__).resolve().parents[1] / 'config' / 'sources.json'
CHALHOUB_FEED = 'https://careers.chalhoubgroup.com/jobs.rss'


class VerifiedCoverageTests(unittest.TestCase):
    def test_teamtailor_nested_locations_keep_all_seniorities_and_unknown_dates(self):
        source = {'name': 'Chalhoub Group', 'company': 'Chalhoub Group',
                  'type': 'teamtailor', 'url': CHALHOUB_FEED}
        rows = [
            ('Cyber Defense Lead', 'Dubai', 'AE', 2),
            ('SAP MM/SD Functional Consultant', 'Dubai', 'AE', 21),
            ('Software Engineer', 'Abu Dhabi', 'AE', None),
            ('Data Analyst', 'Riyadh', 'SA', 2),
            ('QA Engineer', 'Dubai', 'AE', 31),
        ]
        items = []
        for idx, (title, city, country, age) in enumerate(rows):
            date = (f'<pubDate>{(NOW - timedelta(days=age)).isoformat()}</pubDate>'
                    if age is not None else '')
            items.append(f'''<item><title>{title}</title>
                <link>https://careers.chalhoubgroup.com/jobs/{idx}-{title.split()[0]}</link>
                <tt:location><tt:city>{city}</tt:city><tt:country-code>{country}</tt:country-code></tt:location>
                <description>Work with a global team headquartered in Dubai.</description>{date}</item>''')
        feed = '<rss xmlns:tt="urn:synthetic:teamtailor"><channel>' + ''.join(items) + '</channel></rss>'
        stats = {}
        with patch.object(d, '_fetch_text', return_value=feed):
            jobs, errors = d.discover_jobs([source], now=NOW, broad_it=True,
                                           verify_links=False, source_stats=stats)
            legacy_jobs, _ = d.discover_jobs([source], now=NOW, advanced=True, verify_links=False)
        self.assertEqual(errors, [])
        self.assertEqual([job.title for job in jobs], [row[0] for row in rows[:3]])
        self.assertEqual([job.is_priority_recent(now=NOW) for job in jobs], [True, False, False])
        self.assertIsNone(jobs[-1].posted_at)
        self.assertNotIn('Cyber Defense Lead', [job.title for job in legacy_jobs])
        self.assertEqual(stats['Chalhoub Group']['rejections'], {'non_uae': 1, 'stale': 1})

    def test_registry_uses_only_existing_verified_chalhoub_feed(self):
        sources = load_sources(REGISTRY)
        chalhoub, = [row for row in sources if row['company'] == 'Chalhoub Group']
        self.assertEqual(chalhoub['url'], CHALHOUB_FEED)
        self.assertEqual(chalhoub['type'], 'teamtailor')
        self.assertEqual(source_mode(chalhoub), 'automatic')
        self.assertTrue(chalhoub['enabled'])
        self.assertEqual(chalhoub['verified_at'], '2026-11-30')
        self.assertEqual(validate_sources(sources), [])


class SourceAvailabilityTests(unittest.TestCase):
    def test_refresh_distinguishes_blocked_failed_manual_and_genuinely_empty(self):
        rows = [dict(name=name, type='greenhouse', board=name) for name in (
            'auth', 'forbidden', 'rate', 'http_failure', 'timeout', 'malformed', 'empty', 'screened', 'paused',
        )]
        rows[-1]['enabled'] = False
        rows.append(dict(name='manual', type='greenhouse', mode='manual', board='manual'))
        private_marker = 'DO_NOT_PERSIST_SYNTHETIC_TRANSPORT_DETAIL'
        replies = [HTTPError('https://example.com/' + private_marker, code, private_marker, {}, None)
                   for code in (401, 403, 429, 503)]
        replies.extend([URLError(TimeoutError(private_marker)), {'message': private_marker},
                        {'jobs': []}, {'jobs': [{'title': 'Accountant'}]}])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'sources.json'
            config.write_text(json.dumps({'sources': rows}), encoding='utf-8')
            with patch.object(d, '_fetch_json', side_effect=replies) as fetch:
                result = refresh_jobs(config, Path(directory) / 'test.sqlite3', verify_links=False)
            self.assertEqual(fetch.call_count, 8)
            saved = json.loads((Path(directory) / 'last_refresh.json').read_text(encoding='utf-8'))
        self.assertEqual(result, saved)
        self.assertNotIn(private_marker, json.dumps(saved))
        self.assertEqual({name: (item['status'], item['reason']) for name, item in result['source_stats'].items()}, {
            'auth': ('blocked', 'authentication_required'), 'forbidden': ('blocked', 'access_denied'),
            'rate': ('blocked', 'rate_limited'), 'http_failure': ('error', 'server_error'),
            'timeout': ('error', 'timeout'), 'malformed': ('error', 'invalid_response'),
            'empty': ('empty', 'no_records'), 'screened': ('ok', None),
            'paused': ('disabled', 'disabled'), 'manual': ('manual', 'manual_only'),
        })
        self.assertEqual(result['source_status_counts'], {
            'ok': 1, 'empty': 1, 'blocked': 3, 'error': 3, 'partial': 0, 'manual': 1, 'disabled': 1,
        })
        self.assertEqual(result['sources_failed'], 3)
        self.assertEqual(result['sources_blocked'], 3)

    def test_html_barrier_and_non_feed_success_are_not_empty(self):
        sources = [dict(name=name, type='teamtailor', url=f'https://example.com/{name}.rss')
                   for name in ('challenge', 'login', 'html', 'empty')]
        responses = [io.BytesIO(payload) for payload in (
            b'<html><title>Just a moment...</title></html>',
            b'<html><form><input type="password" /></form></html>',
            b'<html><title>Careers</title></html>',
            b'<rss><channel /></rss>',
        )]
        stats = {}
        with patch.object(d, '_is_public_http_url', return_value=True), patch.object(
            d, '_open_public', side_effect=responses,
        ):
            d.discover_jobs(sources, broad_it=True, source_stats=stats, verify_links=False)
        self.assertEqual([(s['status'], s['reason']) for s in stats.values()], [
            ('blocked', 'bot_challenge'), ('blocked', 'authentication_required'),
            ('error', 'invalid_response'), ('empty', 'no_records'),
        ])

    def test_rate_limit_does_not_retry(self):
        denied = HTTPError('https://example.com/feed', 429, 'Too Many Requests', {}, None)
        with patch.object(d, 'build_opener') as build, patch.object(d, '_polite_delay'), patch.object(d.time, 'sleep'):
            opener = build.return_value
            opener.open.side_effect = denied
            with self.assertRaises(HTTPError):
                d._open_public(d.Request('https://example.com/feed'), timeout=1)
        self.assertEqual(opener.open.call_count, 1)

    def test_partial_board_stops_on_pagination_barrier_without_leaking_or_expanding_details(self):
        source = {'name': 'Acme', 'type': 'smartrecruiters', 'account': 'Acme', 'page_size': 1}
        row = {'id': '1', 'name': 'Software Engineer', 'location': {'country': 'ae'}}
        replies = [{'content': [row], 'limit': 1, 'totalFound': 3},
                   HTTPError('https://example.com/SYNTHETIC_SECRET', 403, 'SYNTHETIC_SECRET', {}, None)]
        stats = {}
        with patch.object(d, '_fetch_json', side_effect=replies) as fetch:
            jobs, errors = d.discover_jobs([source], broad_it=True, source_stats=stats, verify_links=False)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(jobs, [])
        self.assertNotIn('SYNTHETIC_SECRET', json.dumps([errors, stats]))
        self.assertEqual(stats['Acme']['status'], 'partial')
        self.assertEqual(stats['Acme']['reason'], 'access_denied')
        self.assertEqual(stats['Acme']['raw_records'], 1)
        self.assertEqual(stats['Acme']['rejections'], {'detail_not_attempted': 1})

    def test_login_redirect_stops_before_resolving_the_destination(self):
        url = 'https://example.com/portal/login'
        request = d.Request('https://example.com/feed.rss')
        with patch.object(d, '_is_public_http_url') as resolve:
            with self.assertRaises(URLError) as raised:
                d._PublicRedirectHandler().redirect_request(request, None, 302, '', {}, url)
        self.assertEqual(d._source_failure(raised.exception), ('blocked', 'authentication_required'))
        resolve.assert_not_called()

    def test_workable_detail_barrier_keeps_prior_candidates_and_stops_remaining_requests(self):
        source = {'name': 'Acme', 'type': 'workable', 'account': 'acme', 'company': 'Acme'}
        index = '| Title | Department | Location | Type | Office | Posted | Detail |\n'
        titles = ['Senior Software Engineer', 'Data Analyst', 'QA Engineer']
        for i, title in enumerate(titles):
            index += (f'| {title} | Tech | Dubai | Full time | Dubai | 2026-12-0{3-i} | '
                      f'[Detail](https://apply.workable.com/acme/j/{i}.md) |\n')
        detail = ('# Senior Software Engineer\n## Description\nSoftware engineering.\n'
                  '[Apply](https://apply.workable.com/acme/j/0/apply)')
        barrier = HTTPError('https://apply.workable.com/acme/j/1.md', 429, 'rate limited', {}, None)
        stats = {}
        with patch.object(d, '_fetch_text', side_effect=[index, detail, barrier]) as fetch, patch.object(
            d, 'verify_application_url', return_value=True,
        ) as verify:
            jobs, _ = d.discover_jobs([source], broad_it=True, now=NOW, source_stats=stats)
        self.assertEqual(fetch.call_count, 3)
        verify.assert_not_called()
        self.assertEqual([job.title for job in jobs], titles[:1])
        self.assertEqual(stats['Acme']['status'], 'partial')
        self.assertEqual(stats['Acme']['reason'], 'rate_limited')
        self.assertEqual(stats['Acme']['rejections'], {'detail_blocked': 1, 'detail_not_attempted': 1})

    def test_workable_unrecognized_text_is_not_an_empty_index(self):
        source = {'name': 'Acme', 'type': 'workable', 'account': 'acme'}
        stats = {}
        with patch.object(d, '_fetch_text', return_value='Unexpected maintenance response'):
            d.discover_jobs([source], broad_it=True, source_stats=stats, verify_links=False)
        self.assertEqual((stats['Acme']['status'], stats['Acme']['reason']), ('error', 'invalid_response'))

    def test_workable_search_guide_uses_documented_country_filter(self):
        source = {'name': 'Acme', 'type': 'workable', 'account': 'acme'}
        guide = ('# Acme — Open Positions\n\n> This company has 38 open positions. Use the search endpoint to filter results.\n'
                 '## How to Search\n/location?location[0][country]=Greece')
        with patch.object(d, '_fetch_text', side_effect=[guide, 'No jobs found']) as fetch:
            self.assertEqual(d.fetch_source(source, broad_it=True), [])
        self.assertEqual(fetch.call_args_list[-1].args[0],
                         'https://apply.workable.com/acme/jobs.md?location%5B0%5D%5Bcountry%5D=United+Arab+Emirates')

    def test_oversized_feed_has_actionable_source_reason(self):
        from io import BytesIO
        with patch.object(d, 'MAX_FEED_BYTES', 8):
            with self.assertRaises(ValueError) as caught:
                d._read_feed(BytesIO(b'123456789'))
        self.assertEqual(d._source_failure(caught.exception), ('error', 'response_too_large'))
