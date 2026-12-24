import json
import unittest

from careerpilot.tailored_resume import build_resume


ROLE_CASES = (
    ('IT Support', 'Active Directory', 'Account Lab', 'Reset Active Directory accounts in a lab.'),
    ('Software Development', 'FastAPI', 'Service Lab', 'Built a FastAPI inventory endpoint.'),
    ('Data & Analytics', 'Power BI', 'Metrics Lab', 'Created a Power BI dashboard for sample shipments.'),
    ('AI & Machine Learning', 'PyTorch', 'Vision Lab', 'Tested a PyTorch image classifier on practice data.'),
    ('Cybersecurity', 'Wireshark', 'Packet Lab', 'Reviewed a Wireshark packet capture in class.'),
)


def make_profile():
    return {
        'full_name': 'Taylor Fixture', 'headline': 'Computing Graduate',
        'email': 'taylor@example.test', 'summary': 'Computing graduate with classroom projects.',
        'skills': 'Tools: Photoshop, Excel, ' + ', '.join(
            f'{skill} (class labs only)' for _, skill, _, _ in ROLE_CASES),
        'experience': 'Assistant\nSample Library\n2024–2025\n- Archived posters.\n- Logged helpdesk tickets.\n'
                      'Clerk\nSample Shop\n2022–2023\n- Filed invoices.',
        'internship_experience': 'Intern\nSample Records Office\n2021\n- Checked records.',
        'projects': '\n\n'.join(f'{project}\n- Wrote routine classroom notes.\n- {duty}\n'
                                + '\n'.join('- ' + ('Recorded sample observations for the course. ' * 3).strip()
                                            for _ in range(4))
                                for _, _, project, duty in ROLE_CASES),
        'education': 'BSc Computing, Example University',
    }


def make_job(case):
    category, term, _, _ = case
    return {'title': f'Junior {category} Associate', 'company': 'Fixture Employer', 'category': category,
            'description': f'Responsibilities:\nUse {term} in day-to-day assignments.\n'
                           'Benefits:\nWe value computing graduates and classroom projects.',
            'required_skills': []}


class Selector:
    def __init__(self, reply=None):
        self.reply = reply

    def generate_json(self, system, payload):
        self.raw = payload
        self.prompt = json.loads(payload)
        return self.reply(self.prompt) if callable(self.reply) else self.reply


def section(content, label):
    return content.partition(f'\n\n{label}\n')[2].split('\n\n', 1)[0]


class ResumeRoleTailoringTests(unittest.TestCase):
    def test_pdf_extracted_project_headers_allow_whole_project_reordering(self):
        inventory = ('Inventory App | Python, FastAPI, SQL\n'
                     'Built a FastAPI inventory endpoint for a class. No production deployment.')
        vision = ('Vision Lab | Python, PyTorch, OpenCV\n'
                  'Tested a PyTorch image classifier on practice data.')
        profile = {'projects': inventory + '\n' + vision}
        ai, _ = build_resume(make_job(ROLE_CASES[3]), profile, client=Selector())
        developer, _ = build_resume(make_job(ROLE_CASES[1]), profile, client=Selector())
        self.assertTrue(ai.partition('\n\nProjects\n')[2].startswith(vision))
        self.assertTrue(developer.partition('\n\nProjects\n')[2].startswith(inventory))

    def test_description_drives_summary_from_complete_duty_inside_long_project_for_five_roles(self):
        profile = make_profile()
        for case in ROLE_CASES:
            with self.subTest(role=case[0]):
                _, _, project, duty = case
                content, _ = build_resume(make_job(case), profile, client=Selector())
                summary = section(content, 'Professional Summary')
                self.assertIn(project, summary)
                self.assertIn(duty, summary)
                self.assertNotIn('Wrote routine classroom notes.', summary)
                for other in ROLE_CASES:
                    if other != case:
                        self.assertNotIn(other[3], content)
                self.assertIn(f'{project}\n- {duty}\n- Wrote routine classroom notes.', content)
                for label in ('Experience', 'Internship Experience', 'Education'):
                    self.assertTrue(section(content, label))

    def test_visible_responsibilities_outrank_html_metadata_and_benefits(self):
        job = make_job(ROLE_CASES[0]) | {'description': (
            '<p data-debug="Wireshark packet capture">Overview</p><script>PyTorch image classifier</script>'
            '<h2>Responsibilities</h2><ul><li>Reset Active <strong>Directory</strong> accounts &amp; track tickets.</li></ul>'
            '<h2>Benefits</h2><p>FastAPI inventory endpoint workshops</p>')}
        selector = Selector()
        content, _ = build_resume(job, make_profile(), client=selector)
        self.assertIn('Reset Active Directory accounts & track tickets.', selector.prompt['job_description'])
        for incidental in ('Wireshark', 'PyTorch', 'FastAPI', '<strong>', 'data-debug'):
            self.assertNotIn(incidental, selector.prompt['job_description'])
        self.assertIn(ROLE_CASES[0][3], section(content, 'Professional Summary'))
        self.assertNotIn(ROLE_CASES[1][3], content)

    def test_headline_and_grouped_skill_priority_retain_complete_qualifiers(self):
        profile = make_profile() | {'skills': 'Office: Outlook, Excel\n'
                                               'Development: C#, Node.js, FastAPI (class labs only, beginner)\n'
                                               'Different tools: Java, Rust; no work experience with either.'}
        content, _ = build_resume(make_job(ROLE_CASES[1]), profile, client=Selector())
        header = content.split('\n\n', 1)[0]
        self.assertIn('Computing Graduate', header)
        self.assertIn('FastAPI (class labs only, beginner)', header)
        self.assertNotIn('Rust', header)
        self.assertIn('Office: Outlook, Excel\n'
                      'Development: FastAPI (class labs only, beginner), C#, Node.js\n'
                      'Different tools: Java, Rust; no work experience with either.', content)
        skills_only, _ = build_resume(make_job(ROLE_CASES[1]), {'skills': profile['skills']}, client=Selector())
        summary = section(skills_only, 'Professional Summary')
        self.assertIn('FastAPI (class labs only, beginner)', summary)
        self.assertNotIn('Outlook', summary)
        self.assertNotIn('C#', summary)

    def test_work_summary_retains_full_role_employer_dates_and_nested_qualification(self):
        profile = {
            'experience': 'Helpdesk Associate\nExample Library\n2024–2025\n- Filed archived posters.\n'
                          '- Reset Active Directory accounts.\n  - In the training tenant only.\n\n'
                          'Office Clerk\nExample Shop\n2022–2023\n- Filed invoices.',
            'internship_experience': 'IT Intern\nExample Department\n2021\n- Monitored spare inventory.',
            'education': 'BSc Computing\nExample University\n2021',
        }
        content, _ = build_resume(make_job(ROLE_CASES[0]), profile, client=Selector())
        context = 'Helpdesk Associate\nExample Library\n2024–2025\n- Reset Active Directory accounts.\n' \
                  '  - In the training tenant only.'
        self.assertIn(context, section(content, 'Professional Summary'))
        self.assertNotIn('Example Shop', section(content, 'Professional Summary'))
        self.assertIn(f'{context}\n- Filed archived posters.\n\nOffice Clerk\nExample Shop\n2022–2023', content)
        self.assertIn(profile['internship_experience'], content)
        self.assertIn(profile['education'], content)

    def test_model_can_choose_between_equally_relevant_literal_duties(self):
        job = {'title': 'Platform Intern', 'category': 'Platforms', 'description': 'Operate Kafka message pipelines.'}
        profile = {'projects': 'Earlier Lab\n- Processed Kafka messages.\n- Documented classroom notes.\n\n'
                               'Later Lab\n- Reviewed Kafka messages.\n- Attached classroom notes.\n\n'
                               'Image Lab\n- Altered archive images.'}

        def reply(prompt):
            later = next(row for row in prompt['evidence'] if 'Reviewed Kafka messages.' in row['text'])
            self.assertIn('Later Lab', later['text'])
            self.assertNotIn('Attached classroom notes.', later['text'])
            self.assertFalse(any('Altered archive images.' in row['text'] for row in prompt['evidence']))
            return {'evidence_ids': ['not-offered', later['id'], later['id'], {'text': 'AWS architect'}],
                    'summary': 'AWS architect', 'job_keywords': ['operate', 'invented', 'pipelines']}

        fallback, fallback_gaps = build_resume(job, profile, client=Selector())
        chosen, gaps = build_resume(job, profile, client=Selector(reply))
        self.assertIn('Earlier Lab', section(fallback, 'Professional Summary'))
        self.assertIn('Later Lab', section(chosen, 'Professional Summary'))
        self.assertTrue(section(chosen, 'Projects').startswith('Later Lab'))
        self.assertNotIn('AWS architect', chosen)
        self.assertEqual(gaps, fallback_gaps)

    def test_negative_or_partial_skill_mentions_cannot_clear_structured_gaps(self):
        job = {'title': 'Developer', 'description': 'Develop with AWS, C, and Kafka.',
               'required_skills': ['AWS', 'C', 'Kafka']}
        profile = {'skills': 'Languages: C++, HTML\nAWS (not hands-on)\nKafka (no production exposure)',
                   'experience': 'Technical Assistant | Sample Office | 2024-2025\n'
                                 '- Wrote archive notes.\n- Did not deploy AWS workloads.',
                   'education': 'Example College'}
        content, gaps = build_resume(job, profile, client=Selector())
        self.assertEqual(gaps, [f'No literal candidate evidence found for listed skill: {skill}'
                                for skill in job['required_skills']])
        self.assertNotIn('Relevant listed skills:', content)
        self.assertNotIn('Did not deploy', section(content, 'Professional Summary'))
        self.assertIn(profile['skills'], content)
        self.assertIn(profile['experience'], content)

    def test_available_fallback_is_identical_when_local_inference_is_unavailable(self):
        def unavailable(_prompt):
            raise ConnectionRefusedError('synthetic transport unavailable')

        job, profile = make_job(ROLE_CASES[0]), make_profile()
        self.assertEqual(build_resume(job, profile, client=Selector()),
                         build_resume(job, profile, client=Selector(unavailable)))

    def test_bulleted_skill_section_keeps_its_group_level_scope(self):
        profile = {'skills': 'Introductory exposure only:\n- Photoshop\n- FastAPI (class labs, no deployments)',
                   'education': 'Example College'}
        content, _ = build_resume(make_job(ROLE_CASES[1]), profile, client=Selector())
        self.assertIn(profile['skills'], content)
        self.assertNotIn('FastAPI', content.split('\n\n', 1)[0])
        profile['skills'] = 'Introductory exposure only:\n- Photoshop\n- FastAPI (class labs)'
        content, _ = build_resume(make_job(ROLE_CASES[1]), profile, client=Selector())
        self.assertIn('Introductory exposure only: FastAPI (class labs)', content.split('\n\n', 1)[0])
        self.assertIn('Introductory exposure only:\n- FastAPI (class labs)\n- Photoshop', content)

    def test_unindented_scope_continuation_cannot_be_detached_from_its_duty(self):
        profile = {'experience': 'Support Intern | Example Co | 2024-2025\n- Filed reports.\n'
                                 '- Tested Active Directory accounts.\nOnly in a sandbox under supervision.\n'
                                 'Clerk | Example Shop | 2023\n- Filed invoices.'}
        content, _ = build_resume(make_job(ROLE_CASES[0]), profile, client=Selector())
        summary = section(content, 'Professional Summary')
        self.assertIn('Support Intern | Example Co | 2024-2025', summary)
        self.assertIn('Tested Active Directory accounts.\nOnly in a sandbox under supervision.', summary)
        self.assertNotIn('Clerk', summary)
        self.assertIn('- Tested Active Directory accounts.\nOnly in a sandbox under supervision.\n- Filed reports.', content)

    def test_verified_skill_headline_requires_full_term_not_shared_token(self):
        job = make_job(ROLE_CASES[2]) | {'description': 'Build Power BI dashboards and analyse shipments.'}
        profile = {'skills': 'Tools: Power Automate for BI, Power BI (introductory)'}
        content, _ = build_resume(job, profile, client=Selector())
        self.assertIn('Power BI (introductory)', content.split('\n\n', 1)[0])
        self.assertNotIn('Power Automate', content.split('\n\n', 1)[0])
        self.assertIn('Tools: Power BI (introductory), Power Automate for BI', content)
        self.assertNotIn('Power Automate', section(content, 'Professional Summary'))

    def test_project_scope_after_blank_line_is_not_omitted_or_used_standalone(self):
        job = make_job(ROLE_CASES[1])
        profile = {'projects': 'API Training\n- Traced a FastAPI endpoint.\n\n'
                               'Only in a course sandbox, not in production.\n\n'
                               'Image Training\n- Cropped archive images.'}
        content, _ = build_resume(job, profile, client=Selector())
        self.assertIn('API Training\n- Traced a FastAPI endpoint.\n\nOnly in a course sandbox, not in production.', content)
        self.assertNotIn('Traced a FastAPI endpoint.', section(content, 'Professional Summary'))
        self.assertNotIn('Only in a course sandbox', section(content, 'Professional Summary'))

    def test_bulleted_role_headers_remain_in_source_chronology(self):
        profile = {'experience': '- Assistant | Example Library | 2024–2025\n  - Archived posters.\n'
                                 '- Clerk | Example Office | 2022–2023\n  - Reset Active Directory accounts.',
                   'internship_experience': 'Intern | Example Store | 2021'}
        content, _ = build_resume(make_job(ROLE_CASES[0]), profile, client=Selector())
        self.assertIn(profile['experience'], content)
        summary = section(content, 'Professional Summary')
        self.assertIn('Clerk | Example Office | 2022–2023', summary)
        self.assertIn('Reset Active Directory accounts.', summary)
        self.assertNotIn('Example Library', summary)
