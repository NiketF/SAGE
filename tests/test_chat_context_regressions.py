"""Synthetic conversation regressions; no real scan, files, or model required."""
import unittest
from unittest.mock import patch

from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient
from sage.services.scan_changes import ScanChanges
from test_drive_conversation import scan


class ChatContextRegressions(unittest.TestCase):
    def assistant(self, paths):
        return DriveAssistant(scan(paths, drive="C:"), OllamaClient())

    def test_exact_filename_inherits_scope(self):
        assistant = self.assistant({"Work/A/same.txt": 1, "Work/B/same.txt": 2})
        assistant.scope = r"C:\Work\A"
        with patch.object(assistant.client, "chat", side_effect=AssertionError("Unexpected model call")):
            reply = assistant.ask("Find same.txt")
        self.assertIn(r"C:\Work\A\same.txt", reply)
        self.assertNotIn(r"C:\Work\B\same.txt", reply)

    def test_exact_results_support_ordinal_and_paraphrased_paging(self):
        assistant = self.assistant({f"Work/Item{i:02d}/same.txt": i for i in range(25)})
        assistant.ask("Find same.txt")
        with patch.object(assistant.client, "chat", side_effect=AssertionError("Unexpected model call")):
            self.assertIn(r"C:\Work\Item00\same.txt", assistant.ask("What is the first result?"))
        with patch.object(assistant.client, "chat", return_value={"content": '{"goal":"search","operation":"next"}'}) as chat:
            second = assistant.ask("Could you continue that list?")
        self.assertIn(r"C:\Work\Item24\same.txt", second)
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(len(assistant.listed), 5)

    def test_exact_paging_requires_current_scan(self):
        assistant = self.assistant({f"Work/Item{i:02d}/same.txt": i for i in range(25)})
        assistant.ask("Find same.txt")
        changes = ScanChanges()
        changes.record({r"C:\Work\Item00\same.txt": (1, 1, False)}, {r"C:\Work\Item00\same.txt": False})
        assistant.tools.scan_changes = changes
        reply = assistant.ask("Show more")
        self.assertNotIn(r"C:\Work\Item24\same.txt", reply)
        self.assertEqual(assistant.last_timings["status"], "search_clarification")

    def test_opening_question_does_not_take_removal_cache(self):
        assistant = self.assistant({"Work/A/same.txt": 1})
        assistant.focus = [r"C:\Work\A\same.txt"]
        with patch.object(assistant, "_cached_removal_reply", return_value="Removal answer") as removal, \
                patch.object(assistant.client, "chat", side_effect=ValueError("Stop after entering planner")):
            reply = assistant.ask("What would happen if I opened it?")
        removal.assert_not_called()
        self.assertNotIn("Removal answer", reply)



    def test_exact_search_context_uses_compact_saved_state(self):
        assistant = self.assistant({f"Work/{'p' * 65}{i:02d}/same.txt": i for i in range(25)})
        assistant.ask("Find same.txt")
        with patch.object(assistant.client, "chat", return_value={"content": '{"goal":"search","operation":"next"}'}) as chat:
            assistant.ask("Could you continue that list?")
        prompt = chat.call_args.args[0][-1]["content"]
        packed_context, _, _ = prompt.partition("\nCurrent request: ")
        import json

        state = json.loads(packed_context)["last_search"]
        self.assertEqual(state["lookup"], "exact")
        self.assertNotIn("paths", state)
        self.assertGreater(state["next_offset"], 0)



    def test_oversize_required_context_does_not_silently_discard_scope(self):
        relative = "/".join(f"{i}{'p' * 225}" for i in range(5))
        assistant = self.assistant({f"{relative}/file.txt": 1})
        assistant.scope = "C:\\" + relative.replace("/", "\\")
        with patch.object(assistant.client, "chat", side_effect=AssertionError("The mandatory scope cannot be omitted")):
            reply = assistant.ask("Explain this location.", workflow="explain")
        self.assertIn("too large", reply)
        self.assertEqual(assistant.last_timings["status"], "context_clarification")

    def test_extension_usage_uses_one_plan_and_preserves_scope(self):
        cases = (
            ("Break down the space used by each extension.", {"goal": "extension_usage"}, r"C:\Work\A"),
            (
                r'Which extensions use the most space inside "C:\Work\B"?',
                {"goal": "extension_usage", "scope": "path:1", "options": {"limit": 3}},
                r"C:\Work\B",
            ),
        )
        import json

        for question, plan, expected_scope in cases:
            with self.subTest(question=question):
                assistant = self.assistant({"Work/A/photo.jpg": 2, "Work/B/report.txt": 1})
                assistant.scope = r"C:\Work\A"
                with patch.object(assistant.client, "chat", return_value={"content": json.dumps(plan)}) as chat, \
                        patch.object(assistant.tools, "call", return_value={"answer": "Measured grouping", "groups": []}) as lookup:
                    reply = assistant.ask(question)
                self.assertEqual(reply, "Measured grouping")
                chat.assert_called_once()
                lookup.assert_called_once_with("query_drive", {
                    "group_by": "extension", "aggregate": "allocated_bytes", "scope": expected_scope,
                    "limit": plan.get("options", {}).get("limit", 10),
                })
                self.assertEqual(assistant.last_timings["status"], "verified_fact")



    def test_exact_absolute_filename_does_not_widen_the_active_scope(self):
        assistant = self.assistant({"Work/A/same.txt": 1, "Work/B/same.txt": 2})
        assistant.scope = r"C:\Work\A"
        with patch.object(assistant.client, "chat", side_effect=AssertionError("Unexpected model call")):
            direct = assistant.ask(r"Find C:\Work\B\same.txt")
            self.assertIn(r"C:\Work\B\same.txt", direct)
            self.assertEqual(assistant.scope, r"C:\Work\A")
            reply = assistant.ask("Find same.txt")
        self.assertIn(r"C:\Work\A\same.txt", reply)
        self.assertNotIn(r"C:\Work\B\same.txt", reply)



    def test_parent_of_numbered_result_remains_available_after_analytics(self):
        assistant = self.assistant({"Work/A.pdf": 7, "Other/B.pdf": 13})
        assistant.scope = r"C:\Work"
        assistant.ask("Find A.pdf")
        plans = [
            {"content": '{"goal":"extension_usage"}'},
            {"content": '{"goal":"extension_usage"}'},
            {"content": '{"goal":"result_location","result_number":1}'},
        ]
        with patch.object(assistant.client, "chat", side_effect=plans) as chat, \
                patch.object(assistant.tools, "call", return_value={"answer": "Measured grouping", "groups": []}) as lookup:
            self.assertEqual(assistant.ask("Rank filename extensions by disk allocation."), "Measured grouping")
            self.assertEqual(assistant.ask("Break the used space down by suffix."), "Measured grouping")
            reply = assistant.ask("Which folder was the first search result in?")
        self.assertEqual(chat.call_count, 3)
        self.assertEqual(lookup.call_count, 2)
        self.assertIn(r"C:\Work\A.pdf", reply)
        self.assertIn(r"C:\Work", reply)
        self.assertEqual(assistant.last_context["parent_path"], r"C:\Work")
        self.assertEqual(assistant.last_timings["status"], "verified_fact")


    def test_general_plan_cannot_discard_explicit_numbered_result_location(self):
        assistant = self.assistant({"Work/A.pdf": 7, "Other/A.pdf": 13})
        assistant.scope = r"C:\Work"
        assistant.ask("Find A.pdf")
        for question in ("Which folder was the first search result in?",
                         "Where does result 1 live?"):
            with self.subTest(question=question), \
                    patch.object(assistant.client, "chat", return_value={"content": '{"goal":"general","scope":null,"result_number":1}'}) as chat:
                reply = assistant.ask(question)
                self.assertIn(r"C:\Work\A.pdf", reply)
                self.assertNotIn(r"C:\Other", reply)
                self.assertEqual(assistant.last_context["parent_path"], r"C:\Work")
                self.assertEqual(assistant.last_timings["status"], "verified_fact")
                chat.assert_called_once()
