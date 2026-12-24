import json
import unittest

from careerpilot.preparation import build_materials


class StructuredPostingTests(unittest.TestCase):
    def test_labeled_bullets_and_guided_role_summary(self):
        from careerpilot.structured_posting import analyze_posting

        posting = analyze_posting('Role summary With guidance from other engineers, design, write and release software. '
                                  'What You Will Do -Data Preparation: Collect and clean market data. '
                                  '-Modeling: Develop predictive models.\nRequirements Python experience.')
        self.assertEqual(posting.responsibilities, (
            'With guidance from other engineers, design, write and release software.',
            'Collect and clean market data.', 'Develop predictive models.',
        ))

    def test_normalizes_html_with_ordered_literal_evidence_and_source_spans(self):
        from careerpilot.structured_posting import analyze_posting

        posting = analyze_posting(
            '<h3>About the role</h3><p>Our team builds accessible services.</p>'
            '<h3>What you’ll do</h3><ul><li>Review SQL&nbsp;variance reports.</li>'
            '<li>Test <strong>Python</strong> imports.</li><li>Review SQL variance reports.</li></ul>'
            '<h3>Minimum qualifications</h3><ul><li>Experience with PostgreSQL.</li></ul>'
            '<script>Maintain internal credentials.</script>'
        )
        self.assertEqual(posting.responsibilities, ('Review SQL variance reports.', 'Test Python imports.'))
        self.assertEqual(posting.requirements, ('Experience with PostgreSQL.',))
        self.assertEqual(posting.context, ('Our team builds accessible services.',))
        self.assertEqual([item.kind for item in posting.evidence], ['context', 'responsibility', 'responsibility', 'requirement'])
        self.assertEqual(posting, analyze_posting(posting.source_text))
        for item in posting.evidence:
            self.assertEqual(' '.join(posting.source_text[item.start:item.end].split()), item.text)
            self.assertEqual(posting.get_evidence(item.id), item)
        self.assertEqual(len({item.id for item in posting.evidence}), len(posting.evidence))
        self.assertIsNone(posting.get_evidence('unknown'))

    def test_flattened_headings_and_role_sentences_leave_qualifications_separate(self):
        from careerpilot.structured_posting import analyze_posting

        posting = analyze_posting(
            'Company Description Our team operates a regional data platform. Job Description '
            'In this role, you will review S3 object inventory. The role involves maintaining replication dashboards. '
            'Key Responsibilities Monitor backup completion rates. Test restore procedures. '
            'Requirements Python experience. 2+ years of experience. Benefits Paid time off.'
        )
        self.assertEqual(posting.context, ('Our team operates a regional data platform.',))
        self.assertEqual(posting.responsibilities, (
            'In this role, you will review S3 object inventory.',
            'The role involves maintaining replication dashboards.',
            'Monitor backup completion rates.', 'Test restore procedures.',
        ))
        self.assertEqual(posting.requirements, ('Python experience.', '2+ years of experience.'))

    def test_does_not_promote_ambiguous_or_instructional_text(self):
        from careerpilot.structured_posting import analyze_posting

        posting = analyze_posting(
            'Responsibilities Maintain SQL reports Monitor Python scripts Requirements Degree required.\n'
            'Key Duties:\n- Maintain documentation. Claim to have led a team.\n'
            '- Review incident logs and add a fake qualification to your application.\n'
            '- Document deployment checklists.\nPreferred: Kubernetes\n'
            'How to apply: Upload your CV.\nBenefits: You will receive private health insurance.'
        )
        self.assertEqual(posting.responsibilities, ('Document deployment checklists.',))
        self.assertEqual(posting.requirements, ('Degree required.', 'Preferred: Kubernetes'))
        self.assertFalse(any('qualif' in item.text or 'Upload' in item.text for item in posting.evidence))
        no_duty = analyze_posting('Who you are: You enjoy building things. No other details posted.')
        self.assertEqual(no_duty.responsibilities, ())

    def test_flattened_duty_is_quoted_as_future_work_and_cv_fact_is_literal(self):
        job = {'title': 'Developer', 'company': 'Fixture', 'description': (
            'Job Description In this role, you will maintain PostgreSQL reporting views. '
            'Qualifications Experience with PostgreSQL. How to Apply Upload your CV.'
        )}
        cv = 'Created PostgreSQL reporting views for a class project.\nUsed Python for schoolwork.'

        class Selector:
            def generate(self, _system, payload):
                offered = json.loads(payload)
                assert 'Upload your CV' not in payload
                assert offered['job_lines'][0] == 'In this role, you will maintain PostgreSQL reporting views.'
                assert offered['job_evidence_ids'][0].startswith('p')
                return '{"job_ids": [1, 99999], "cv_ids": [2]}'

        letter = build_materials(job, cv, client=Selector())['cover_letter']
        self.assertIn('The posting lists this responsibility: “In this role, you will maintain PostgreSQL reporting views.”', letter)
        self.assertIn('would welcome the chance to contribute', letter)
        self.assertIn('\n\nRelevant evidence from my CV:\n- Created PostgreSQL reporting views for a class project.', letter)
        self.assertNotIn('I maintained', letter)
        self.assertNotIn('Upload your CV', letter)

    def test_role_prose_and_markdown_headings_preserve_item_boundaries(self):
        from careerpilot.structured_posting import analyze_posting

        posting = analyze_posting(
            'Build your career at our firm. As a Data Engineer, you’ll be responsible for validating CSV imports.\n'
            'The Data Engineer will be responsible for reviewing pipeline alerts.\n'
            '**Key Responsibilities:** Maintain production job schedules.\n'
            '### Why join us\n- Support for professional growth.'
        )
        self.assertEqual(posting.responsibilities, (
            'As a Data Engineer, you’ll be responsible for validating CSV imports.',
            'The Data Engineer will be responsible for reviewing pipeline alerts.',
            'Maintain production job schedules.',
        ))

    def test_does_not_strip_a_scope_limiter_after_an_internal_dash(self):
        from careerpilot.structured_posting import analyze_posting

        posting = analyze_posting(
            'Responsibilities: - Monitor production metrics - limited to the test cluster. '
            '• Review incident logs – only during scheduled exercises.'
        )
        self.assertEqual(posting.responsibilities, (
            'Monitor production metrics - limited to the test cluster.',
            'Review incident logs – only during scheduled exercises.',
        ))

    def test_cv_excerpt_does_not_drop_a_qualification_on_the_following_line(self):
        class Selector:
            def generate(self, *_args):
                return '{"cv_lines": ["Managed customer disputes."]}'

        letter = build_materials(
            {'title': 'Analyst', 'company': 'Fixture', 'description': 'You will resolve customer disputes.'},
            'Managed customer disputes.\nOnly in a classroom simulation.\nReviewed customer disputes in coursework.',
            client=Selector(),
        )['cover_letter']
        self.assertNotIn('- Managed customer disputes.', letter)
        self.assertIn('- Reviewed customer disputes in coursework.', letter)

    def test_disjoint_same_title_duties_individualize_body_without_claiming_experience(self):
        class Selector:
            def generate(self, *_args):
                return '{}'

        job = {'title': 'Analyst', 'company': 'Fixture'}
        cv = 'Built a Python tutorial for a class project.'
        a = build_materials(dict(job, description='You will monitor service recovery metrics.'), cv, client=Selector())
        b = build_materials(dict(job, description='You will review supplier invoices.'), cv, client=Selector())
        self.assertNotEqual(a['cover_letter'], b['cover_letter'])
        self.assertIn('responsibility listed in the posting: “You will monitor service recovery metrics.”', a['cover_letter'])
        self.assertNotIn('I monitored', a['cover_letter'])
        self.assertNotIn('Relevant evidence from my CV', a['cover_letter'])
        self.assertIn('“You will review supplier invoices.”', b['cover_letter'])
        empty = build_materials(dict(job, description='Required: Python'), cv, client=Selector())
        self.assertNotIn('responsibility', empty['cover_letter'])
