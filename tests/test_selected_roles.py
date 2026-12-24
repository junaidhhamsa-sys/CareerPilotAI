import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from careerpilot.discovery import Job, assess_job
from careerpilot.dashboard import load_dashboard_rows
from careerpilot.storage import JobStore


class SelectedRolesTests(unittest.TestCase):
    def test_confirmed_expiry_hides_job_without_erasing_existing_history(self):
        from careerpilot.refresh import refresh_jobs

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = JobStore(root / 'test.sqlite3')
            url = 'https://example.com/jobs/42'
            store.save_jobs([Job('Example', 'IT Assistant', 'Dubai', url, url, '', None, 'feed')])
            store.save_analysis(1, {'match_score': 20})
            config = root / 'sources.json'
            config.write_text('{"sources": []}', encoding='utf-8')

            def discovery(sources, *, source_stats, **kwargs):
                source_stats['Example'] = {'confirmed_expired': [url], 'status': 'ok'}
                return [], []

            result = refresh_jobs(config, store.path, discovery_runner=discovery)
            self.assertEqual(result['expired_removed'], 1)
            self.assertEqual(load_dashboard_rows(store), [])
            self.assertIsNotNone(store.get_analysis(1))
            self.assertIsNotNone(store.get_job(1))

    def test_registry_roles_are_independently_searchable_and_classified_without_cv(self):
        from careerpilot.roles import SELECTED_ROLES, search_queries

        titles = [title for group in SELECTED_ROLES.values() for title in group]
        self.assertEqual(len(titles), 78)
        queries = list(search_queries(['Sharjah', 'Dubai']))
        self.assertEqual(len(queries), len(titles) * 2)
        for title in titles:
            with self.subTest(title=title):
                job = Job('Example', 'Associate ' + title, 'Sharjah', 'https://example.com/jobs/42',
                          'https://example.com/jobs/42', '', None, 'feed')
                result = assess_job(job)
                self.assertIn(result['eligibility'], {'A', 'B'})
                self.assertNotEqual(result['category'], 'Other')
                self.assertTrue(any(f'"{title}"' in q and 'Sharjah' in q for q in queries))

    def test_compound_selected_titles_and_irrelevant_titles(self):
        for title, eligible in [('Junior Claude AI Developer', True), ('Entry-Level RAG Developer', True),
                                ('IT Graduate Trainee', True), ('AWS Cloud Engineer', True),
                                ('IT Assistant Manager', False), ('Executive Assistant', False)]:
            with self.subTest(title=title):
                job = Job('Example', title, 'Ajman', 'https://example.com/jobs/42',
                          'https://example.com/jobs/42', '', None, 'feed')
                self.assertEqual(assess_job(job)['eligible'], eligible)

    def test_real_zero_is_distinct_from_pending_and_scores_sort_first(self):
        from streamlit.testing.v1 import AppTest

        with TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / 'test.sqlite3')
            for n in range(1, 4):
                url = f'https://example.com/jobs/{n}'
                posted = datetime.now(timezone.utc) - timedelta(days=1) if n == 1 else None
                store.save_jobs([Job('Example', f'QA Engineer {n}', 'Dubai', url, url, '', posted, 'feed')])
            store.save_analysis(1, {'match_score': 0})
            store.save_analysis(2, {'match_score': 80})
            rows = load_dashboard_rows(store)
            self.assertEqual({r['id']: r['match_score'] for r in rows}, {1: 0, 2: 80, 3: None})
            with patch.dict('os.environ', {'CAREEPILOT_DB': str(store.path)}):
                app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'dashboard/streamlit_app.py')).run()
            self.assertEqual(len(app.exception), 0)
            table = next(d.value for d in app.dataframe if 'CV analysis' in d.value.columns)
            self.assertEqual(list(table['Title']), ['QA Engineer 2', 'QA Engineer 1', 'QA Engineer 3'])
            self.assertEqual(list(table['CV analysis']), ['Analysed', 'Analysed', 'Not Analysed'])
            self.assertTrue(next(x for x in app.sidebar.slider if x.label == 'Minimum match score').disabled)
