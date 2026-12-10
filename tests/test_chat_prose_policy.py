"""Verify how SAGE plans and renders explanations on a synthetic scan."""
import json
import unittest

from sage.services.conversation import DriveAssistant, description_only
from sage.services.local_ai import OllamaClient
from test_drive_conversation import scan


class ChatProsePolicyTests(unittest.TestCase):
    def test_description_keeps_paragraphs_while_filtering_advice(self):
        text = (
            "This folder groups editor settings and logs. You can delete this folder.\n\n"
            "The scan shows a settings file and a separate log. A final unconfirmed clause"
        )
        safe = (
            "This folder groups editor settings and logs.\n\n"
            "The scan shows a settings file and a separate log."
        )
        self.assertEqual(description_only(text, streaming=True), safe)
        self.assertEqual(description_only(text), safe + " A final unconfirmed clause")

    def test_prose_depth_sets_headroom_and_keeps_evidence_first(self):
        target = r"C:\Work\Editor"
        brief = "This folder appears to group settings and logs for the editor."
        detailed = (
            "This folder appears to group the editor's working files. The settings file can hold configuration "
            "such as preferences, but the scan does not show its contents.\n\n"
            "A separate log folder holds activity records. Logs can help diagnose problems, but their names do not "
            "identify what the editor recorded."
        )

        def run(depth, question, expected):
            requests = []
            shown = []

            def respond(payload):
                requests.append(payload)
                if len(requests) == 1:
                    self.assertIn(depth, payload["format"]["properties"]["depth"]["enum"])
                    reply = {"goal": "overview", "subject": "path:1", "depth": depth}
                else:
                    reply = {"calls": None, "description": expected}
                return {"message": {"content": json.dumps(reply)}}

            result = scan({"Work/Editor/settings.json": 7, "Work/Editor/Logs/startup.log": 13}, drive="C:")
            assistant = DriveAssistant(result, OllamaClient(transport=respond))
            reply = assistant.ask(f'{question} "{target}"', on_token=shown.append)
            self.assertEqual(assistant.last_timings["status"], "model_answer")
            self.assertEqual(len(requests), 2)
            self.assertEqual("".join(shown), reply)
            self.assertIn(target, shown[0])
            self.assertTrue(reply.endswith(expected))
            evidence = json.loads(requests[1]["messages"][-1]["content"].split("Verified evidence: ", 1)[1])
            self.assertEqual(evidence["selected_items"][0]["path"], target)
            if depth == "detailed":
                self.assertIn("settings.json", json.dumps(evidence["representative_contents"]))
            else:
                self.assertNotIn("representative_contents", evidence)
            return requests[1]["options"]["num_predict"], requests[1]["messages"][0]["content"]

        brief_budget, brief_rules = run("brief", "Briefly explain", brief)
        detailed_budget, detailed_rules = run("detailed", "Walk me through how this location is used:", detailed)
        self.assertLess(brief_budget, detailed_budget)
        self.assertIn("short paragraph", brief_rules)
        self.assertIn("short paragraphs", detailed_rules)

    def test_exact_file_lookup_does_not_request_prose(self):
        def unexpected_model(_):
            raise AssertionError("The exact lookup should not call the model")

        assistant = DriveAssistant(scan({"Docs/manual.pdf": 8}, drive="C:"), OllamaClient(transport=unexpected_model))
        self.assertEqual(assistant.ask("Find manual.pdf"), r"1. `C:\Docs\manual.pdf`")
        self.assertEqual(assistant.last_timings["model_calls"], 0)



    def test_planner_reports_native_token_counts_without_prompt_text(self):
        def respond(_):
            return {
                "message": {"content": '{"goal":"measure","subject":"manual.pdf","measure":"size"}'},
                "prompt_eval_count": 321,
                "eval_count": 17,
            }

        assistant = DriveAssistant(scan({"Docs/manual.pdf": 8}, drive="C:"), OllamaClient(transport=respond))
        reply = assistant.ask("How much room is taken up by manual.pdf?")
        self.assertIn("8 B", reply)
        timings = assistant.last_timings
        self.assertEqual(timings["status"], "verified_fact")
        self.assertEqual(timings["planner_prompt_tokens"], 321)
        self.assertEqual(timings["planner_output_tokens"], 17)
        self.assertGreaterEqual(timings["planner_model_seconds"], 0)
        self.assertNotIn("manual.pdf", json.dumps(timings))



    def test_verified_positive_inventory_blocks_contradictory_empty_claim(self):
        for depth in ("brief", "standard"):
            with self.subTest(depth=depth):
                payloads, shown = [], []
                def respond(payload):
                    payloads.append(payload)
                    if len(payloads) == 1:
                        reply = {"goal": "overview", "subject": "path:1", "depth": depth}
                    else:
                        reply = {"calls": None, "description": (
                            "The folder contains no direct children. This folder is empty. "
                            "The scan shows settings and log files here. There are no direct subfolders."
                        )}
                    return {"message": {"content": json.dumps(reply)}}

                result = scan({"Work/Editor/settings.json": 7, "Work/Editor/run.log": 13,
                               "Work/Editor/config.txt": 5}, drive="C:")
                assistant = DriveAssistant(result, OllamaClient(transport=respond))
                reply = assistant.ask(r'Explain "C:\Work\Editor"', on_token=shown.append)
                self.assertNotIn("no direct children", reply)
                self.assertNotIn("folder is empty", reply)
                self.assertNotIn("no direct children", "".join(shown))
                self.assertNotIn("folder is empty", "".join(shown))
                self.assertIn("The scan shows settings and log files here.", reply)
                self.assertIn("There are no direct subfolders.", reply)
                self.assertEqual("".join(shown), reply)
                self.assertEqual(len(payloads), 2)
                evidence = json.loads(payloads[1]["messages"][-1]["content"].split("Verified evidence: ", 1)[1])
                self.assertEqual(evidence["selected_items"][0]["direct_contents"],
                                 {"direct_files": 3, "direct_folders": 0})

