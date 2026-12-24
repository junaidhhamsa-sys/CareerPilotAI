import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from careerpilot.discovery import Job
from careerpilot.storage import JobStore


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.store = JobStore(Path(self.tmp) / 'jobs.sqlite3')
        for i in (1, 2):
            url = f'https://example.test/jobs/{i}'
            self.store.save_jobs([Job('Acme', f'QA Engineer {i}', 'Dubai', url, url,
                                     'Required: Python\nPreferred: Kubernetes', None, 'feed')])

    def test_bundle_uses_only_literal_evidence_and_keeps_user_edits(self):
        from careerpilot.preparation import prepare_materials, MATERIAL_FIELDS

        class Model:
            calls = 0
            def generate(self, system, user):
                self.calls += 1
                assert 'untrusted' in system
                assert 'private@example.test' not in user
                return json.dumps({'cv_lines': ['Built Python test fixtures.', 'Invented ten years as CTO'],
                                   'job_lines': ['Preferred: Kubernetes', 'Made-up requirement'],
                                   'skills': ['Python', 'Kubernetes'], 'job_skills': ['Python', 'Kubernetes', 'Invented']})
        cv = 'private@example.test\nBuilt Python test fixtures.'
        model = Model()
        materials = prepare_materials(self.store, 1, cv, client=model)
        self.assertEqual(set(materials), set(MATERIAL_FIELDS))
        self.assertIn('Built Python test fixtures.', materials['cover_letter'])
        self.assertIn('Preferred: Kubernetes', materials['gaps'])
        self.assertIn('Not found verbatim in the CV: Kubernetes.', materials['gaps'])
        self.assertEqual(materials['technical_skills'], 'Python')
        self.assertNotIn('Invented', str(materials))
        self.assertNotIn('Made-up', str(materials))
        self.assertIsNone(self.store.get_application_materials(2))
        self.assertEqual(self.store.tracking_stage(1), 'Preparing')
        self.store.save_application_materials(1, {**materials, 'application_email': 'My edited email'})
        self.assertEqual(prepare_materials(self.store, 1, cv, client=model)['application_email'], 'My edited email')
        self.assertEqual(model.calls, 1)

    def test_tracking_reuses_one_record_and_only_records_manual_outcomes(self):
        from careerpilot.approval import ApprovalGate
        self.assertEqual(self.store.tracking_stage(1), 'Not Applied')
        for stage in ('Preparing', 'Ready to Apply', 'Applied', 'Interview Scheduled', 'Rejected', 'Offer Received'):
            self.store.record_tracking_stage(1, stage, confirmed_submission=stage == 'Applied')
            self.assertEqual(self.store.tracking_stage(1), stage)
        self.assertFalse(self.store.create_application_record(1))
        with self.assertRaises(PermissionError):
            ApprovalGate(self.store).submit(1)

    def test_local_materials_bound_large_payload_and_accept_only_offered_evidence_ids(self):
        from careerpilot.preparation import build_materials

        def select(_system, user):
            self.assertLessEqual(len(user.encode()), 11000)
            data = json.loads(user)
            index = data['cv_lines'].index('Built Python test fixtures.') + 1
            return {'cv_ids': [index, 99999, True], 'job_ids': [1], 'skills': ['Python']}

        job = self.store.get_job(1)
        cv = 'Built Python test fixtures.\n' + '\n'.join(f'CV line {i}: ' + 'detail ' * 90 for i in range(60))
        with patch('careerpilot.preparation.OllamaClient.generate_json', side_effect=select):
            materials = build_materials(job, cv)
        self.assertIn('Built Python test fixtures.', materials['cover_letter'])
        self.assertNotIn('CV line', materials['cover_letter'])

    def test_dashboard_prepares_selected_unscored_job_and_saves_edits(self):
        from streamlit.testing.v1 import AppTest
        from careerpilot.preparation import MATERIAL_FIELDS

        self.store.save_application_materials(2, {key: label for key, label in MATERIAL_FIELDS.items()})
        with patch.dict('os.environ', {'CAREEPILOT_DB': str(self.store.path)}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'dashboard/streamlit_app.py')).run()
            next(w for w in app.selectbox if w.label == 'Dashboard section').set_value('Application Preparation').run()
            next(w for w in app.selectbox if w.label == 'Vacancy').set_value(2).run()
            next(w for w in app.text_area if w.label == 'Application email').set_value('Reviewed email')
            next(w for w in app.button if w.label == 'Save edits').click().run()
            next(w for w in app.selectbox if w.label == 'Application stage').set_value('Ready to Apply').run()
            next(w for w in app.button if w.label == 'Save application stage').click().run()
            self.assertFalse(app.exception)
            self.assertTrue(app.get('download_button'))
        self.assertEqual(self.store.get_application_materials(2)['application_email'], 'Reviewed email')
        self.assertIsNone(self.store.get_application_materials(1))
        self.assertEqual(self.store.tracking_stage(2), 'Ready to Apply')
