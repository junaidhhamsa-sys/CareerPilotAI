import json
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from careerpilot import refresh
from careerpilot.cli import main
from careerpilot.discovery import Job, assess_job
from careerpilot.storage import JobStore


class AdvancedRefreshTests(unittest.TestCase):
    def test_specific_junior_programmer_is_in_scope_but_student_only_is_not(self):
        url = 'https://example.test/jobs/one'
        qualified = Job('Company', 'Junior Programmer', 'Dubai', url, url, 'Basic Python.', None, 'Feed')
        student_only = Job('Company', 'AI Engineer Intern', 'Dubai', url, url,
                           'To be eligible, you must be currently enrolled in a post-secondary program.', None, 'Feed')
        self.assertEqual(assess_job(qualified)['eligibility'], 'A')
        self.assertEqual(assess_job(qualified)['category'], 'Software')
        self.assertEqual(assess_job(student_only)['eligibility'], 'D')

    def test_refresh_preserves_old_rows_and_persists_category_for_new_jobs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'sources.json'
            config.write_text(json.dumps({'sources': []}))
            db = root / 'jobs.sqlite3'
            store = JobStore(db)
            now = datetime.now(timezone.utc)
            def job(number, posted):
                url = f'https://example.test/jobs/{number}'
                return Job('Company', 'Data Analyst Intern', 'Dubai', url, url, 'Python', posted, 'Public feed')
            store.save_jobs([job(1, now - timedelta(days=35))])
            with patch.object(refresh, 'discover_jobs', return_value=([job(2, now)], [])):
                refresh.refresh_jobs(config, db)
            new, old = store.list_jobs()
            self.assertEqual(old['id'], 1)
            self.assertEqual(new['eligibility'], 'A')
            self.assertTrue(new['category'])

    def test_cli_scoring_dispatches_without_discovery(self):
        with patch.object(refresh, 'score_stored_jobs', return_value=2) as score, \
             redirect_stdout(io.StringIO()):
            self.assertEqual(main(['--score-jobs', '--cv', 'fixture.txt', '--score-limit', '2']), 0)
        self.assertEqual(score.call_args.kwargs['limit'], 2)

    def test_cli_discovery_uses_advanced_refresh_and_records_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'sources.json'
            config.write_text(json.dumps({'sources': []}))
            with patch('careerpilot.cli.discover_jobs', return_value=([], [])) as discover, \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--config', str(config), '--database', str(root / 'jobs.sqlite3')]), 0)
            self.assertTrue(discover.call_args.kwargs['advanced'])
            self.assertEqual(json.loads((root / 'last_refresh.json').read_text())['raw_records'], 0)

    def test_refresh_saves_reconciled_rejections_without_calling_model(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'sources.json'
            config.write_text(json.dumps({'sources': []}))
            database = root / 'jobs.sqlite3'

            def fake_discovery(sources, *, source_stats, **kwargs):
                self.assertTrue(kwargs['advanced'])
                source_stats['Feed'] = {
                    'status': 'ok', 'raw_records': 4, 'fetched': 3, 'eligible': 0,
                    'verified': 0, 'rejections': {'location_mismatch': 3, 'posting_date': 1},
                }
                source_stats['Blank'] = {'status': 'empty', 'raw_records': 0}
                return [], []

            with patch.object(refresh, 'discover_jobs', side_effect=fake_discovery), \
                 patch.object(refresh, 'score_new_jobs') as score:
                result = refresh.refresh_jobs(config, database)
            score.assert_not_called()
            self.assertEqual(result['raw_records'], 4)
            self.assertEqual(result['sources_empty'], 1)
            self.assertEqual(result['rejections'], {'location_mismatch': 3, 'posting_date': 1})
            self.assertEqual(json.loads((root / 'last_refresh.json').read_text()), result)

    def test_scoring_can_run_by_itself_without_discovery(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cv = root / 'cv.txt'
            cv.write_text('Synthetic CV fixture')
            database = root / 'jobs.sqlite3'
            JobStore(database)
            with patch.object(refresh, 'score_new_jobs', return_value=2) as score, \
                 patch.object(refresh, 'discover_jobs') as discover:
                self.assertEqual(refresh.score_stored_jobs(database, cv, limit=2), 2)
            discover.assert_not_called()
            self.assertEqual(score.call_args.args[1], 'Synthetic CV fixture')
            self.assertEqual(score.call_args.kwargs['limit'], 2)
