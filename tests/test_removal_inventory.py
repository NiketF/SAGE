"""Removal inventory: Windows refusals are recorded; registered installs can be deleted."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sage.models import FileRecord, VolumeInfo
from sage.services.cleanup import CleanupSuggestion
from sage.services.conversation import DriveAssistant
from sage.services.hierarchy import build_scan_result, calculate_directory_sizes
from sage.services.local_ai import OllamaClient
from sage.services.local_database import DriveIndex
from sage.services.removal_inventory import RemovalReport, inventory_report, requests_removal_inventory
from sage.services.retrieval import ScanEvidence
from sage.services.sensitive_store import SensitiveStore


def scan(names, drive="E:"):
    records = {5: FileRecord(5, 5, ".", 16)}
    paths = {"": 5}
    for name, size in names.items():
        parts = name.rstrip("/").split("/")
        for index, part in enumerate(parts):
            path = "/".join(parts[: index + 1])
            if path in paths:
                continue
            identity = len(paths) + 5
            folder = index < len(parts) - 1 or name.endswith("/")
            paths[path] = identity
            records[identity] = FileRecord(
                identity, paths["/".join(parts[:index])], part, 16 if folder else 0,
                size, size, size_ready=not folder, modified=100,
            )
        if name.endswith("/"):
            records[paths[name.rstrip("/")]].attributes |= 0
    result = build_scan_result(VolumeInfo(drive, "Synthetic", "NTFS"), records)
    calculate_directory_sizes(result)
    return result


def allow(_path):
    return None


class RemovalInventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SensitiveStore(str(Path(self.tmp.name) / "sensitive.sqlite3"))

    def tearDown(self):
        self.tmp.cleanup()

    def report(self, names, scope, **kwargs):
        evidence = ScanEvidence(scan(names))
        return inventory_report(
            evidence, scope, self.store, probe_path=kwargs.pop("probe_path", allow),
            apps=kwargs.pop("apps", []), packages=kwargs.pop("packages", []),
            personal=kwargs.pop("personal", ()), **kwargs,
        )

    def test_question_classes(self):
        self.assertTrue(requests_removal_inventory("what can i delete in program files?"))
        self.assertTrue(requests_removal_inventory("Which folders should I remove from this drive?"))
        self.assertTrue(requests_removal_inventory("Can I delete this folder?"))
        self.assertTrue(requests_removal_inventory("delete it"))
        self.assertFalse(requests_removal_inventory("What would deleting that folder affect?"))
        self.assertFalse(requests_removal_inventory("What would I lose if I remove it?"))
        self.assertFalse(requests_removal_inventory("Find presentations and explain the consequences of deleting them"))

    def test_container_offers_registered_children_not_itself(self):
        apps = [
            {"name": "Editor", "location": r"E:\Apps\Editor"},
            {"name": "Player", "location": r"E:\Apps\Player"},
        ]
        report = self.report(
            {"Apps/Editor/app.exe": 30, "Apps/Player/app.exe": 10, "Apps/Notes/readme.txt": 5},
            r"E:\Apps", apps=apps,
        )
        paths = [item.path for item in report.suggestions]
        self.assertEqual(paths, [r"E:\Apps\Editor", r"E:\Apps\Player"])
        self.assertTrue(all(item.action == "delete_allowed" for item in report.suggestions))
        self.assertNotIn(r"E:\Apps", paths)
        self.assertIsNone(self.store.get(r"E:\Apps\Editor"))

    def test_named_install_is_offered_and_a_windows_refusal_is_stored(self):
        def probe(path):
            if path.endswith("Locked"):
                return {"path": path, "name": "Locked", "source": "access_denied", "reason": "Windows denied delete access.",
                        "owner": "NT SERVICE\\TrustedInstaller", "win_error": 5, "attributes": 0}
            return None
        apps = [
            {"name": "Editor", "location": r"E:\Apps\Editor"},
            {"name": "Locked", "location": r"E:\Apps\Locked"},
            {"name": "Runtime", "location": r"E:\Apps\Runtime", "system_component": True},
        ]
        report = self.report(
            {"Apps/Editor/app.exe": 30, "Apps/Locked/app.exe": 20, "Apps/Runtime/app.exe": 15},
            r"E:\Apps", apps=apps, probe_path=probe,
        )
        self.assertEqual([item.path for item in report.suggestions], [r"E:\Apps\Editor"])
        refused = self.store.get(r"E:\Apps\Locked")
        self.assertEqual(refused["source"], "access_denied")
        self.assertEqual(refused["owner"], "NT SERVICE\\TrustedInstaller")
        self.assertEqual(refused["name"], "Locked")
        self.assertEqual(self.store.get(r"E:\Apps\Runtime")["source"], "install_policy")
        self.assertIn("Windows denied delete access", report.text)
        self.assertIn("system component", report.text)

    def test_vendor_folder_offers_the_registered_install_inside_it(self):
        apps = [{"name": "Editor", "location": r"E:\Apps\Vendor\Editor"}]
        report = self.report({"Apps/Vendor/Editor/app.exe": 40, "Apps/Vendor/license.txt": 1}, r"E:\Apps", apps=apps)
        self.assertEqual([item.path for item in report.suggestions], [r"E:\Apps\Vendor\Editor"])

    def test_nested_install_keeps_the_outer_folder(self):
        apps = [
            {"name": "Suite", "location": r"E:\Apps\Suite"},
            {"name": "Suite Tool", "location": r"E:\Apps\Suite\Tool"},
        ]
        report = self.report({"Apps/Suite/Tool/app.exe": 12}, r"E:\Apps", apps=apps)
        self.assertEqual([item.path for item in report.suggestions], [r"E:\Apps\Suite"])

    def test_personal_files_are_not_offered_but_an_install_there_is(self):
        apps = [{"name": "Portable", "location": r"E:\People\Downloads\Portable"}]
        report = self.report(
            {"People/Downloads/Portable/app.exe": 8, "People/Downloads/photo.jpg": 9, "People/Documents/letter.txt": 2},
            r"E:\People", apps=apps, personal=(r"E:\People\Downloads", r"E:\People\Documents"),
        )
        self.assertEqual([item.path for item in report.suggestions], [r"E:\People\Downloads\Portable"])
        documents = self.report(
            {"People/Documents/letter.txt": 2}, r"E:\People\Documents", personal=(r"E:\People\Documents",),
        )
        self.assertEqual(documents.suggestions, [])
        self.assertIn("personal files", documents.text)

    def test_in_use_item_is_not_offered_until_windows_allows_it(self):
        state = {"block": True}

        def probe(path):
            if state["block"]:
                return {"path": path, "name": "Editor", "source": "sharing", "reason": "Windows reported this item in use.",
                        "owner": None, "win_error": 32, "attributes": None}
            return None
        apps = [{"name": "Editor", "location": r"E:\Apps\Editor"}]
        names = {"Apps/Editor/app.exe": 10}
        first = self.report(names, r"E:\Apps", apps=apps, probe_path=probe)
        self.assertEqual(first.suggestions, [])
        self.assertEqual(self.store.get(r"E:\Apps\Editor")["source"], "sharing")
        state["block"] = False
        second = self.report(names, r"E:\Apps", apps=apps, probe_path=probe)
        self.assertEqual([item.path for item in second.suggestions], [r"E:\Apps\Editor"])
        self.assertIsNone(self.store.get(r"E:\Apps\Editor"))

    def test_reparse_and_drive_root_are_not_delete_buttons(self):
        result = scan({"Apps/Editor/app.exe": 10})
        editor = next(record for record in result.records.values() if record.name == "Editor")
        editor.attributes |= 0x400
        apps = [{"name": "Editor", "location": r"E:\Apps\Editor"}, {"name": "Drive", "location": r"E:\\"}]
        report = inventory_report(ScanEvidence(result), r"E:\\", self.store, probe_path=allow, apps=apps, packages=[], personal=())
        self.assertEqual(report.suggestions, [])

    def test_package_registration_and_manifest_are_installations(self):
        from sage.services.removal_inventory import _has_package_manifest
        root = Path(self.tmp.name) / "pkg"
        root.mkdir()
        item = {"path": str(root), "kind": "folder", "is_reparse_point": False}
        self.assertFalse(_has_package_manifest(item))
        (root / "AppxManifest.xml").write_text("<Package></Package>", encoding="utf-8")
        self.assertTrue(_has_package_manifest(item))
        report = self.report({"Pkg/payload.bin": 4}, r"E:\\", packages=[{"name": "Widget", "location": r"E:\Pkg"}])
        self.assertEqual([item.title for item in report.suggestions], ["Widget"])

    def test_ask_lists_the_inventory_and_keeps_a_delete_action(self):
        result = scan({"Apps/Editor/app.exe": 20})
        calls = []

        def transport(_payload):
            calls.append(1)
            return {"message": {"content": json.dumps({"goal": "advice", "scope": "Apps", "scope_kind": "folder"})}}

        suggestion = CleanupSuggestion(r"E:\Apps\Editor", "Editor", "Registered installation.", 20, False, "delete_allowed")
        with tempfile.TemporaryDirectory() as directory, patch(
            "sage.services.conversation.inventory_report",
            return_value=RemovalReport("Editor can be deleted.", [suggestion]),
        ):
            assistant = DriveAssistant(result, OllamaClient(transport=transport), DriveIndex(str(Path(directory) / "index.sqlite3")))
            reply = assistant.ask("What can I delete in Apps?")
        self.assertIn("Editor can be deleted", reply)
        self.assertEqual(calls, [1])
        self.assertEqual(assistant.last_suggestions, [suggestion])
        self.assertEqual(assistant.last_timings["status"], "removal_inventory")

    def _users(self):
        return scan({
            "Users/sagde/Editor/app.exe": 20,
            "Other/users/readme.txt": 5,
            "Cache/users/notes.txt": 4,
        })

    def _ask_users(self, result, payload):
        calls = []

        def transport(_payload):
            calls.append(1)
            return {"message": {"content": json.dumps(payload)}}

        suggestion = CleanupSuggestion(r"E:\Users\sagde\Editor", "Editor", "Registered installation.", 20, False, "delete_allowed")
        return calls, suggestion, transport

    def test_choosing_the_shallow_folder_continues_the_removal_question(self):
        result = self._users()
        calls, suggestion, transport = self._ask_users(result, {
            "goal": "advice", "scope": "Users", "subject": "Users", "scope_kind": "folder",
        })
        areas = []

        def report(_evidence, scope, _store, **_kwargs):
            areas.append(scope)
            return RemovalReport("Editor can be deleted.", [suggestion])

        with tempfile.TemporaryDirectory() as directory, patch("sage.services.conversation.inventory_report", report):
            assistant = DriveAssistant(result, OllamaClient(transport=transport), DriveIndex(str(Path(directory) / "index.sqlite3")))
            first = assistant.ask("What can I delete in Users?")
            self.assertIn("Which item do you mean?", first)
            self.assertLess(first.index("`E:\\Users`"), first.index("`E:\\Other\\users`"))
            self.assertLess(first.index("`E:\\Users`"), first.index("`E:\\Cache\\users`"))
            second = assistant.ask("1")
        self.assertIn("Editor can be deleted", second)
        self.assertNotIn("Which item do you mean?", second)
        self.assertEqual(areas, [r"E:\Users"])
        self.assertEqual(calls, [1])
        self.assertEqual(assistant.last_timings["status"], "removal_inventory")
        self.assertEqual(assistant.last_suggestions, [suggestion])

    def test_subject_choice_also_runs_inventory(self):
        result = self._users()
        calls, suggestion, transport = self._ask_users(result, {"goal": "advice", "subject": "Users"})
        areas = []

        def report(_evidence, scope, _store, **_kwargs):
            areas.append(scope)
            return RemovalReport("Editor can be deleted.", [suggestion])

        with tempfile.TemporaryDirectory() as directory, patch("sage.services.conversation.inventory_report", report):
            assistant = DriveAssistant(result, OllamaClient(transport=transport), DriveIndex(str(Path(directory) / "index.sqlite3")))
            assistant.ask("which files can I remove in users")
            reply = assistant.ask("1")
        self.assertIn("Editor can be deleted", reply)
        self.assertEqual(areas, [r"E:\Users"])
        self.assertEqual(calls, [1])
        self.assertEqual(assistant.last_timings["status"], "removal_inventory")

    def test_a_different_name_is_not_replaced_by_the_chosen_folder(self):
        result = self._users()
        calls = []

        def transport(_payload):
            calls.append(1)
            return {"message": {"content": json.dumps({
                "goal": "advice", "scope": "Users", "subject": "Notes", "scope_kind": "folder",
            })}}

        with tempfile.TemporaryDirectory() as directory, patch(
            "sage.services.conversation.inventory_report",
            side_effect=AssertionError("inventory must wait until Notes is resolved"),
        ):
            assistant = DriveAssistant(result, OllamaClient(transport=transport), DriveIndex(str(Path(directory) / "index.sqlite3")))
            first = assistant.ask("Can I delete Notes in Users?")
            reply = assistant.ask("1")
        self.assertIn("Which item do you mean?", first)
        self.assertIn("No verified match", reply)
        self.assertNotEqual(assistant.last_timings.get("status"), "removal_inventory")
        self.assertEqual(calls, [1])

    def test_a_typed_verified_path_skips_the_ambiguous_name(self):
        result = self._users()
        suggestion = CleanupSuggestion(r"E:\Users\sagde\Editor", "Editor", "Registered installation.", 20, False, "delete_allowed")

        def transport(_payload):
            raise AssertionError("a verified path does not need another interpretation")

        with tempfile.TemporaryDirectory() as directory, patch(
            "sage.services.conversation.inventory_report",
            return_value=RemovalReport("Editor can be deleted.", [suggestion]),
        ):
            assistant = DriveAssistant(result, OllamaClient(transport=transport), DriveIndex(str(Path(directory) / "index.sqlite3")))
            reply = assistant.ask(r"What can I delete in E:\Users?")
        self.assertIn("Editor can be deleted", reply)
        self.assertEqual(assistant.last_timings["status"], "removal_inventory")
        self.assertEqual(assistant.last_suggestions, [suggestion])

    def test_unregistered_folder_explains_the_missing_registration(self):
        report = self.report({
            "Users/sagde/.cursor/extensions/ext.bin": 20,
            "Users/sagde/.cursor/projects/notes.txt": 8,
        }, r"E:\Users\sagde\.cursor")
        self.assertEqual(report.suggestions, [])
        self.assertIn("not offered for deletion", report.text)
        self.assertIn("no installed program or packaged app registered", report.text)
        self.assertIn(r"`E:\Users\sagde`", report.text)
        self.assertIn("extensions", report.text.casefold())
        self.assertNotIn("passed that check", report.text)
        self.assertNotIn("remove accounts", report.text)
        self.assertNotIn("not treated as safe to delete.", report.text)

    def test_a_known_app_folder_uses_that_location(self):
        report = self.report(
            {"Users/sagde/AppData/Roaming/Example/state.json": 3},
            r"E:\Users\sagde\AppData\Roaming\Example",
        )
        self.assertIn("Settings, data and caches of one application", report.text)
        self.assertIn("not offered for deletion", report.text)
        self.assertNotIn("passed that check", report.text)

    def test_the_folder_itself_explains_a_system_component(self):
        apps = [{"name": "Runtime", "location": r"E:\Apps\Runtime", "system_component": True}]
        report = self.report({"Apps/Runtime/app.exe": 15}, r"E:\Apps\Runtime", apps=apps)
        self.assertEqual(report.suggestions, [])
        self.assertIn("system component", report.text)
        self.assertIn("not offered for deletion", report.text)
        self.assertEqual(self.store.get(r"E:\Apps\Runtime")["source"], "install_policy")

    def test_a_container_says_only_the_registered_item_is_deleted(self):
        apps = [{"name": "Editor", "location": r"E:\Apps\Editor"}]
        report = self.report(
            {"Apps/Editor/app.exe": 30, "Apps/Notes/readme.txt": 5},
            r"E:\Apps", apps=apps,
        )
        self.assertIn("itself is not deleted", report.text)
        self.assertIn(r"E:\Apps\Editor", report.text)
        self.assertNotIn("passed that check", report.text)

    def test_an_ordinary_file_is_not_an_uninstall(self):
        report = self.report({"Notes/readme.txt": 4}, r"E:\Notes\readme.txt")
        self.assertEqual(report.suggestions, [])
        self.assertIn("This is a file.", report.text)
        self.assertIn("ordinary file", report.text)
        self.assertNotIn("passed that check", report.text)

    def test_an_empty_folder_says_it_is_empty(self):
        report = self.report({"Keep/": 0}, r"E:\Keep")
        self.assertIn("no direct items", report.text)
        self.assertIn("no installed program", report.text)
        self.assertEqual(report.suggestions, [])

    def test_the_drive_itself_is_not_deleted(self):
        report = self.report({"Apps/readme.txt": 4}, r"E:\\")
        self.assertIn("drive itself", report.text)
        self.assertIn("does not delete a drive", report.text)
        self.assertEqual(report.suggestions, [])

    def test_incomplete_sizes_say_cleanup_was_not_checked(self):
        evidence = ScanEvidence(scan({"Data/file.txt": 4}))
        evidence.result.sizes_complete = False
        report = inventory_report(
            evidence, r"E:\Data", self.store, probe_path=allow, apps=[], packages=[], personal=(),
        )
        self.assertIn("still being measured", report.text)
        self.assertIn("Cleanup locations were not checked", report.text)

    def test_a_link_inside_is_named_as_a_link(self):
        result = scan({"Apps/Editor/app.exe": 10, "Apps/Link/": 0})
        link = next(record for record in result.records.values() if record.name == "Link")
        link.attributes |= 0x400
        report = inventory_report(
            ScanEvidence(result), r"E:\Apps", self.store, probe_path=allow, apps=[], packages=[], personal=(),
        )
        self.assertIn("link", report.text)
        self.assertEqual(report.suggestions, [])

    def test_shared_storage_says_deletion_may_free_nothing(self):
        result = scan({"Apps/Alias/file.txt": 9})
        alias = next(record for record in result.records.values() if record.name == "Alias")
        alias.link_count = 2
        alias.hardlink_to = 5
        report = inventory_report(
            ScanEvidence(result), r"E:\Apps\Alias", self.store, probe_path=allow, apps=[], packages=[], personal=(),
        )
        self.assertIn("may free no space", report.text)
        self.assertEqual(report.suggestions, [])


if __name__ == "__main__":
    unittest.main()
