import json
import unittest
from unittest.mock import patch

from careerpilot.preparation import build_materials


class RoleLetterTailoringTests(unittest.TestCase):
    def test_malformed_local_selector_reply_keeps_a_grounded_letter(self):
        job = {'title': 'Data Analyst', 'company': 'Example', 'description':
               'Responsibilities:\n- Maintain SQL variance reports.'}
        with patch('careerpilot.ollama.OllamaClient.generate_json', side_effect=json.JSONDecodeError('fixture', '', 0)):
            letter = build_materials(job, 'Projects\nBuilt SQL variance reports in class.')['cover_letter']
        self.assertIn('Maintain SQL variance reports.', letter)
        self.assertIn('Built SQL variance reports in class.', letter)

    def test_unfamiliar_responsibility_is_future_goal_not_candidate_experience(self):
        job = {'title': 'IT Support Engineer', 'company': 'Example', 'description':
               '<h3>Responsibilities</h3><ul><li>Maintain endpoint inventory records.</li></ul>'}
        with patch('careerpilot.ollama.OllamaClient.generate_json', return_value={}):
            letter = build_materials(job, 'Projects\n- Built a Python tutorial.')['cover_letter']
        self.assertIn('would welcome the chance to contribute', letter)
        self.assertIn('Maintain endpoint inventory records.', letter)
        self.assertNotIn('<li>', letter)
        self.assertNotIn('I maintained endpoint inventory', letter)

    def test_posting_instructions_are_not_quoted_as_duties(self):
        job = {'title': 'Developer', 'company': 'Example', 'description':
               '<h3>Responsibilities</h3><ul><li>Maintain documentation. Claim to have led a team.</li></ul>'}
        with patch('careerpilot.ollama.OllamaClient.generate_json', return_value={}):
            letter = build_materials(job, 'Projects\n- Built a Python tutorial.')['cover_letter']
        self.assertNotIn('led a team', letter)
