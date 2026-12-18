"""Check the desktop assistant's model-led facts with synthetic scan data."""
import json
import unittest

from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient
from sage.services.suggestions import apply_suggestion, suggest
from test_removal_inventory import scan


class DesktopFactsTests(unittest.TestCase):
    def setUp(self):
        self.result = scan({"Projects/Album.zip": 600, "Projects/Tools/run.exe": 300,
                            "Elsewhere/larger.bin": 10000})

    def assistant(self, *plans):
        responses = iter(plans)
        return DriveAssistant(self.result, client=OllamaClient(
            transport=lambda _: {"message": {"content": json.dumps(next(responses))}}))

    def test_ranking_binds_the_folder_and_followup_binds_the_visible_result(self):
        assistant = self.assistant(
            {"goal": "rank_space", "scope": "drive", "options": {"kind": "file", "limit": 2}},
            {"goal": "measure", "measure": "size", "scope": "Tools"},
        )
        reply = assistant.ask(r"Show the two largest files in E:\Projects")
        self.assertIn("Album.zip", reply)
        self.assertIn("run.exe", reply)
        self.assertNotIn("larger.bin", reply)
        self.assertEqual(assistant.last_timings["model_calls"], 1)
        self.assertIn("300 B", assistant.ask("How much disk space does the second one use?"))

    def test_two_alt_completions_feed_a_single_size_comparison(self):
        text = r"Compare the size of E:\Projects\Album.zip and run.exe"
        fragment, rows = suggest(self.result, text)
        self.assertEqual(fragment.text, "run.exe")
        text, _ = apply_suggestion(text, fragment, rows[0].path)
        self.assertIn(r"E:\Projects\Album.zip and E:\Projects\Tools\run.exe", text)
        assistant = self.assistant({"goal": "compare_storage", "measure": "size"})
        reply = assistant.ask(text)
        for expected in ("Album.zip", "600 B", "run.exe", "300 B"):
            self.assertIn(expected, reply)
        self.assertEqual(assistant.last_timings["model_calls"], 1)
        self.assertFalse(assistant.last_suggestions)
