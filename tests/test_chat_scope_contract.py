import json
import unittest
from unittest.mock import patch

from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient
from test_drive_conversation import scan


class ChatScopeContractTests(unittest.TestCase):
    def setUp(self):
        self.assistant = DriveAssistant(
            scan({"Work/Alpha/a.pdf": 10, "Work/Beta/b.pdf": 20}, drive="C:"),
            OllamaClient(),
        )
        self.assistant.scope = r"C:\Work\Alpha"
        self.assistant.focus = [r"C:\Work\Alpha"]

    def ask_with_search_plan(self, question, selected=(), **plan):
        plan = {"goal": "search", "types": [".pdf"], **plan}
        with patch.object(self.assistant.client, "chat", return_value={"content": json.dumps(plan)}):
            return self.assistant.ask(question, selected)

    def test_wrong_model_scope_cannot_substitute_current_drive(self):
        for question in ("Show the PDFs on D:", "Which PDFs are on the D drive?"):
            with self.subTest(question=question), patch.object(self.assistant.tools, "call") as lookup:
                reply = self.ask_with_search_plan(question, scope="C:", scope_kind="drive")
                lookup.assert_not_called()
                self.assertIn("Scan the requested drive", reply)
                self.assertEqual(self.assistant.last_timings["status"], "scope_clarification")

    def test_explicit_current_drive_beats_inherited_folder(self):
        reply = self.ask_with_search_plan("Show PDFs on C:", scope=r"C:\Work\Alpha", scope_kind="folder")
        self.assertIn(r"C:\Work\Alpha\a.pdf", reply)
        self.assertIn(r"C:\Work\Beta\b.pdf", reply)

    def test_explicit_folder_name_can_narrow_requested_drive(self):
        reply = self.ask_with_search_plan("Show PDFs in Beta on C:", scope="Beta", scope_kind="folder")
        self.assertIn(r"C:\Work\Beta\b.pdf", reply)
        self.assertNotIn(r"C:\Work\Alpha\a.pdf", reply)

    def test_named_selection_beats_plan_and_older_focus_even_when_unchanged(self):
        selected = (r"C:\Work\Beta",)
        self.assistant._last_selection = selected
        reply = self.ask_with_search_plan("Which PDFs are under the selected folder?", selected,
                                         scope=r"C:\Work\Alpha", scope_kind="folder")
        self.assertIn(r"C:\Work\Beta\b.pdf", reply)
        self.assertNotIn(r"C:\Work\Alpha\a.pdf", reply)

    def test_exact_path_beats_selection(self):
        reply = self.ask_with_search_plan(r'List the PDFs in "C:\Work\Alpha", not the selected folder.',
                                         (r"C:\Work\Beta",), scope="path:1", scope_kind="folder")
        self.assertIn(r"C:\Work\Alpha\a.pdf", reply)
        self.assertNotIn(r"C:\Work\Beta\b.pdf", reply)


if __name__ == "__main__":
    unittest.main()

