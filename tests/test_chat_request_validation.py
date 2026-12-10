import json
import unittest
from unittest.mock import patch

from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient
from test_drive_conversation import scan


class ChatRequestValidationTests(unittest.TestCase):
    paths = {"Work/Alpha/report.pdf": 10, "Work/Beta/budget.pdf": 20, "Work/D/item.txt": 30}

    def assistant(self, transport=None):
        return DriveAssistant(scan(self.paths, drive="C:"), OllamaClient(transport=transport))

    def test_invalid_input_does_not_invoke_model_or_change_history(self):
        for prompt in (" \t\n ", "find\x00test", "A" * 2001):
            with self.subTest(prompt=repr(prompt[:25])):
                assistant = self.assistant()
                with patch.object(assistant.client, "chat") as ask:
                    self.assertIn("2,000", assistant.ask(prompt))
                    ask.assert_not_called()
                self.assertFalse(assistant.history)
                self.assertEqual(assistant.last_timings["status"], "invalid_request")

    def test_bad_planner_types_do_not_reach_normalization(self):
        assistant = self.assistant()
        with patch.object(assistant.client, "chat", return_value={"content": '{"goal":"advice","subject":7}'}) as call:
            reply = assistant.ask("What would happen if I moved it?")
        call.assert_called_once()
        self.assertEqual(assistant.last_timings["status"], "subject_clarification")
        self.assertIn("could not verify", reply)

    def test_multiple_explicit_folders_do_not_return_partial_search(self):
        assistant = self.assistant()
        plan = {"goal": "search", "scope": "path:1", "types": [".pdf"]}
        with patch.object(assistant.client, "chat", return_value={"content": json.dumps(plan)}), \
             patch.object(assistant.tools, "call") as call:
            reply = assistant.ask(r'List PDFs in "C:\Work\Alpha" and "C:\Work\Beta".')
        call.assert_not_called()
        self.assertIn("one folder or drive", reply)

    def test_move_destination_is_not_subject_or_search_scope(self):
        source = r"C:\Work\Alpha\report.pdf"
        for question, subject, use_focus, goal in (
            ("Would moving it to D: change anything?", "D", True, "advice"),
            (f'If I relocate "{source}" onto D:, what might break?', "D:", False, "remove_item"),
            (f'Can I move "{source}" to drive D: instead?', "path:1", False, "advice"),
        ):
            with self.subTest(question=question):
                requests = []
                def transport(payload):
                    requests.append(payload)
                    content = ({"goal": goal, "subject": subject, "scope": "D:", "scope_kind": "drive",
                                "match": "all", "types": [], "options": {}, "review_removal": False}
                               if len(requests) == 1 else {"calls": None, "description": "This is a PDF file.",
                                                         "consequence": "A link to the old path might stop working.",
                                                         "guidance": "Check any links you still use."})
                    return {"message": {"content": json.dumps(content)}}
                assistant = self.assistant(transport)
                if use_focus:
                    assistant.focus = [source]
                reply = assistant.ask(question)
                self.assertIn("old path might stop working", reply)
                evidence = json.loads(requests[1]["messages"][-1]["content"].split("Verified evidence: ", 1)[1])
                self.assertEqual(evidence["selected_items"][0]["path"], source)
                self.assertEqual(assistant.focus, [source])

    def test_destination_without_source_asks_for_the_item(self):
        assistant = self.assistant()
        plan = {"goal": "advice", "subject": "D:", "scope": "D:", "scope_kind": "drive"}
        with patch.object(assistant.client, "chat", return_value={"content": json.dumps(plan)}) as call:
            self.assertIn("Which item", assistant.ask("Would moving it to D: work?"))
        call.assert_called_once()


if __name__ == "__main__":
    unittest.main()

