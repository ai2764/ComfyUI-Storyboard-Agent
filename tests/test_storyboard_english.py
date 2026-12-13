from pathlib import Path
import re
import unittest


class StoryboardEnglishTests(unittest.TestCase):
    def test_node_builtin_copy_is_english(self):
        root=Path(__file__).resolve().parents[1]
        for name in ('web/storyboard.js','storyboard_node.py','storyboard_agent.py','storyboard_routes.py','storyboard_runner.py'):
            with self.subTest(file=name):
                self.assertIsNone(re.search(r'[\u4e00-\u9fff]',(root/name).read_text(encoding='utf-8')),f'{name} still contains built-in Chinese copy.')
