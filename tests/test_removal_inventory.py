"""Removal inventory: Windows refusals are recorded; registered installs can be deleted."""

import json
import os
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
from sage.services.removal_inventory import inventory_report, requests_removal_inventory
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

    def test_target_verdict_separates_access_and_consequences_from_cleanup_actions(self):
        names = {"Games/Portable/bin/launcher.exe": 30, "Games/Portable/windows.dll": 10}
        for target, consequence in (
            (r"E:\Games\Portable", "Software launched from here may stop working"),
            (r"E:\Games\Portable\windows.dll", "software that loads it"),
        ):
            with self.subTest(target=target):
                report = self.report(names, target, assess_target=True, dependencies=lambda _: ([], True))
                self.assertIn("safety is unconfirmed", report.text)
                self.assertIn(consequence, report.text)
                self.assertFalse(report.suggestions)

    def test_service_dependency_and_unchecked_access_get_distinct_verdicts(self):
        names = {"Vendor/Device/driver.sys": 30}
        path = r"E:\Vendor\Device"
        service = self.report(names, path, assess_target=True, dependencies=lambda _: (["DeviceService"], True))
        self.assertIn("Windows registers services or drivers", service.text)
        self.assertIn("DeviceService", service.text)
        with_registration = self.report(
            names, r"E:\Vendor", apps=[{"name": "Device", "location": path}],
            dependencies=lambda _: (["DeviceService"], True))
        self.assertFalse(with_registration.suggestions)
        self.assertIn("DeviceService", with_registration.text)
        unchecked = self.report(names, path, assess_target=True, probe_path=lambda p: {
            "path": p, "source": "unchecked", "reason": "The path could not be checked.",
        })
        self.assertIn("couldn't verify", unchecked.text)
        self.assertIsNone(self.store.get(path))

    def test_removal_asks_for_the_target_drive_without_calling_model(self):
        def unexpected(_payload):
            self.fail("The unscanned drive should be identified before calling the model")
        for result in (None, scan({"App/file.txt": 10})):
            assistant = DriveAssistant(result, client=OllamaClient(transport=unexpected))
            self.assertIn("Scan F: first", assistant.ask(r'Can I delete "F:\Apps\Editor"?'))
            self.assertEqual(assistant.last_timings["status"], "needs_scan")

    def test_ask_uses_verified_target_for_a_nonregistered_app_outside_c(self):
        def respond(payload):
            if payload['format']['required'] == ['goal']:
                data = {'goal': 'remove_item'}
            else:
                rules = payload['messages'][0]['content']
                evidence = json.loads(payload['messages'][-1]['content'])['scan_evidence']
                self.assertIn('practical effect if the target is removed', rules)
                self.assertEqual(evidence['hierarchy']['parents'][0]['path'], r'E:\Games')
                self.assertEqual(evidence['hierarchy']['files_observed'], 1)
                data = {'purpose': 'The launcher suggests this folder holds a portable game.',
                        'impact': 'Removing it can stop the game from opening through that launcher.'}
            return {'message': {'content': json.dumps(data)}}

        assistant = DriveAssistant(scan({"Games/Portable/launcher.exe": 30}), OllamaClient(transport=respond))
        with patch.object(assistant, "_sensitive_store", return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            answer = assistant.ask(r'Can I delete "E:\Games\Portable"?')
        self.assertTrue(answer.startswith("**No, I can't recommend deleting it yet.**"))
        self.assertIn('stop the game from opening through that launcher', answer)
        self.assertEqual(assistant.last_timings["model_calls"], 2)
        details = assistant.ask('show deletion details')
        self.assertIn("safety is unconfirmed", details)
        self.assertIn("Software launched from here may stop working", details)

    def test_typo_in_cleanup_inventory_uses_the_verified_folder(self):
        prompt = r"what can i deelete in C:\Program Files"
        assistant = DriveAssistant(
            scan({"Program Files/Editor/editor.exe": 30}, drive="C:"),
            client=OllamaClient(transport=lambda _: {"message": {"content": '{"goal":"cleanup_inventory"}'}}),
        )
        apps = [{"name": "Editor", "location": r"C:\Program Files\Editor",
                 "uninstall_available": True, "uninstall_string": "test", "location_verified": True}]
        with patch.object(assistant.evidence, "_installed_applications", return_value=apps):
            answer = assistant.ask(prompt)
        self.assertIn(r"C:\Program Files\Editor", answer)
        self.assertEqual(assistant.last_timings["status"], "removal_inventory")
        self.assertEqual(assistant.last_timings["model_calls"], 1)

    def test_service_app_is_separate_from_uninstall_options_on_each_drive(self):
        for drive in ("C:", "E:"):
            result = scan({"Vendor/Editor/core.exe": 20, "Vendor/Device/core.sys": 15}, drive)
            assistant = DriveAssistant(result, OllamaClient(transport=lambda _: {"message": {
                "content": '{"goal":"cleanup_inventory"}'}}))
            apps = [{"name": name, "location": drive + "\\Vendor\\" + name,
                     "location_verified": True, "uninstall_available": True, "uninstall_string": "test"}
                    for name in ("Editor", "Device")]
            with patch.object(assistant.evidence, "_installed_applications", return_value=apps), \
                 patch("sage.services.tool_registry.registered_service_images",
                       return_value=([(drive + r"\Vendor\Device\core.sys", "DeviceService")], True)), \
                 patch("sage.services.deletion_review.registered_service_images",
                       return_value=([(drive + r"\Vendor\Device\core.sys", "DeviceService")], True)):
                reply = assistant.ask(f"What could go from {drive}\\Vendor?")
                details = assistant.ask("show folder review")
            if drive == "C:":
                self.assertIn("**Editor**", reply)
            else:
                self.assertNotIn("**Editor**", reply)
                self.assertIn("installed software", details)
            self.assertNotIn("DeviceService", reply)
            self.assertIn("DeviceService", details)
            self.assertFalse(assistant.last_suggestions)

    def test_missing_install_location_requires_two_matching_scanned_programs(self):
        result = scan({"Apps/Good/app.exe": 20, "Apps/Good/remove.exe": 4,
                       "Apps/Other/app.exe": 7}, drive="C:")
        rows = [{"name": name, "location": fr"C:\Apps\{name}", "display_icon": fr"C:\Apps\{name}\app.exe",
                 "uninstall_string": fr'"C:\Apps\{name}\remove.exe" /u'} for name in ("Good", "Other")]
        evidence = ScanEvidence(result)
        with patch("sage.services.profile.installed_apps", return_value=rows):
            apps = evidence._installed_applications(full=True)
        self.assertEqual([app['name'] for app in apps if app['location_verified']], ['Good'])

    def test_nested_scope_explains_its_registered_owner(self):
        assistant = DriveAssistant(scan({"Tools/Editor/bin/app.exe": 20}, drive="F:"))
        records = [{"name": "Editor", "location": r"F:\Tools\Editor", "location_verified": True}]
        with patch.object(assistant.evidence, "_installed_applications", return_value=records):
            reply = assistant._removal_report(r"F:\Tools\Editor\bin", contents=True)
        self.assertIn("inside the registered installation of **Editor**", reply)
        self.assertNotIn("Apps to review for uninstall", reply)
        self.assertFalse(assistant.last_suggestions)

    def test_nested_unregistered_programs_explain_impact_without_delete_actions(self):
        result = scan({"Collection/Studio/live/editor.exe": 20, "Collection/Build/scripts/start.cmd": 5,
                       "Other/private.exe": 50}, drive="G:")
        assistant = DriveAssistant(result)
        with patch.object(assistant.evidence, "_installed_applications", return_value=[]):
            reply = assistant._removal_report(r"G:\Collection", contents=True)
        self.assertIn(r"G:\Collection\Studio\live\editor.exe", reply)
        self.assertIn(r"G:\Collection\Build\scripts\start.cmd", reply)
        self.assertNotIn("private.exe", reply)
        self.assertNotIn("Apps to review for uninstall", reply)
        self.assertFalse(assistant.last_suggestions)

    def test_drive_assessment_shows_apps_before_model_explanation(self):
        result = scan({"Apps/Editor/app.exe": 25}, drive="C:")
        assistant = DriveAssistant(result)
        records = [{"name": "Editor", "location": r"C:\Apps\Editor",
                    "location_verified": True, "uninstall_available": True, "uninstall_string": "unused"}]
        with patch.object(assistant.evidence, "_installed_applications", return_value=records):
            assessment = assistant.tools.drive_assessment()
        self.assertIn("Verified findings", assessment['summary'])
        self.assertIn("**Editor**", assessment['summary'])
        self.assertEqual(assessment['evidence']['cleanup']['registered_review_count'], 1)

    def test_managed_registration_with_shared_root_takes_priority(self):
        result = scan({"Program Files/Vendor/main.dll": 20}, drive="C:")
        location = r"C:\Program Files\Vendor"
        common = {"location": location, "location_verified": True, "uninstall_available": True,
                  "uninstall_string": "unused"}
        records = [dict(common, name="Editor"), dict(common, name="Runtime", system_component=True)]
        assistant = DriveAssistant(result)
        with patch.object(assistant.evidence, "_installed_applications", return_value=records):
            self.assertNotIn("Apps to review for uninstall",
                             assistant._removal_report(r"C:\Program Files", contents=True))
            self.assertIn("Keep these managed files", assistant._removal_report(location, contents=False))
            self.assertFalse(assistant.last_suggestions)

    def test_offline_choice_finishes_without_a_second_model_request(self):
        def timeout(_):
            raise RuntimeError('The local model timed out.')
        assistant = DriveAssistant(scan({"Program Files/Tool/a.exe": 20}, drive="C:"),
                                   OllamaClient(transport=timeout))
        for selection, expected in (("1", "No. Keep this in place."), ("Review cleanup inside", "No, I found no verified removal option here.")):
            reply = assistant.ask(r"What can I deelete in C:\Program Files?")
            self.assertIn("Choose 1", reply)
            self.assertEqual(len(assistant.reply_actions), 2)
            self.assertIn(expected, assistant.ask(selection))
            self.assertEqual(assistant.last_timings["model_calls"], 0)
            self.assertFalse(assistant.last_suggestions)

    def test_explicit_container_does_not_replace_the_named_child(self):
        result = scan({"Tools/Editor/main.exe": 20, "Other/Editor/extra.exe": 5})
        model = OllamaClient(transport=lambda _: {"message": {"content": json.dumps({
            "goal": "remove_item", "subject": "Editor", "scope": "path:1"})}})
        assistant = DriveAssistant(result, model)
        with patch.object(assistant, "_removal_report", return_value="Reviewed the child") as report:
            assistant.ask(r"Could I get rid of Editor inside E:\Tools?")
        report.assert_called_once_with(r"E:\Tools\Editor", contents=False)

    def test_registered_system_apps_never_become_cleanup_actions(self):
        from sage.services.removal_inventory import confirm_removable
        shell = r"C:\Windows\SystemApps\ShellExperienceHost"
        editor = r"C:\Tools\Editor"
        evidence = ScanEvidence(scan({
            "Windows/SystemApps/ShellExperienceHost/app.exe": 35,
            "Tools/Editor/editor.exe": 25,
        }, drive="C:"))
        packages = [{"name": "Shell", "location": shell}, {"name": "Editor", "location": editor}]
        options = dict(apps=[], packages=packages, personal=(), probe_path=allow)
        with patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}):
            scoped = inventory_report(evidence, r"C:\Windows", self.store, **options)
            wide = inventory_report(evidence, "C:\\", self.store, dependencies=lambda _: ([], True), **options)
            self.assertIn("Cleanup recommendations", scoped.text)
            self.assertEqual(scoped.suggestions, [])
            self.assertEqual([item.path for item in wide.suggestions], [editor])
            self.assertIsNone(confirm_removable(evidence, shell, self.store, **options))

    def test_provisioned_app_request_is_read_only_and_needs_no_scan(self):
        def unexpected(_payload):
            self.fail("Provisioned package names must come from Windows")
        assistant = DriveAssistant(client=OllamaClient(transport=unexpected))
        with patch("sage.services.conversation.provisioned_app_names", return_value=["Microsoft.WindowsCalculator"]):
            reply = assistant.ask("List preinstalled Windows apps")
        self.assertIn("Apps provisioned for new users (1)", reply)
        self.assertIn("Microsoft.WindowsCalculator", reply)
        self.assertEqual(assistant.last_suggestions, [])
        with patch("sage.services.conversation.provisioned_app_names", side_effect=PermissionError):
            reply = assistant.ask("Show me Windows provisioned packages")
        self.assertIn("administrator access", reply)
        self.assertEqual(assistant.last_suggestions, [])

    def test_inventory_formats_separate_rows_with_title_and_path(self):
        locations = [r"E:\Tools\Editor", r"E:\Tools\Viewer"]
        report = self.report(
            {"Tools/Editor/app.exe": 35, "Tools/Viewer/app.exe": 25}, r"E:\Tools",
            apps=[{"name": name, "location": path} for name, path in zip(("Editor", "Viewer"), locations)],
            dependencies=lambda _: ([], True),
        )
        self.assertIn("1. **Editor** (35 B)\n`E:\\Tools\\Editor`\n", report.text)
        self.assertIn("\n\n2. **Viewer**", report.text)

    def test_question_classes(self):
        self.assertTrue(requests_removal_inventory("what can i delete in program files?"))
        self.assertTrue(requests_removal_inventory("Which folders should I remove from this drive?"))
        self.assertTrue(requests_removal_inventory("Can I delete this folder?"))
        self.assertTrue(requests_removal_inventory("Can this folder be deleted?"))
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

    def test_natural_cleanup_phrasing_and_typos_use_one_inventory(self):
        assistant = DriveAssistant(
            scan({"Apps/Editor/app.exe": 20, "Apps/Cache/data.bin": 20}),
            OllamaClient(transport=lambda _: {"message": {"content": json.dumps(
                {"goal": "cleanup_inventory", "scope": "Apps"})}}),
        )
        apps = [{"name": "Editor", "path": r"E:\Apps\Editor"}]
        cleanup = [CleanupSuggestion(r"E:\Apps\Cache", "Cache", "App cache.", 20),
                   CleanupSuggestion(r"E:\Apps\Missing", "Missing", "Unscanned cache.", 50)]
        for prompt in (r"What can I get rid of in E:\Apps?", r"What can I deelete in E:\Apps?"):
            with self.subTest(prompt=prompt), \
                 patch.object(assistant.tools, "_optional_applications", return_value=apps) as app_query, \
                 patch.object(assistant.tools, "cleanup_suggestions", return_value=cleanup):
                reply = assistant.ask(prompt)
                app_query.assert_not_called()
                self.assertNotIn("**Editor**", reply)
                self.assertIn("App cache", reply)
                self.assertNotIn(r"E:\Apps\Missing", reply)
                self.assertEqual(assistant.last_suggestions, [])

    def test_large_app_inventory_is_scoped_to_each_folder_and_subfolder(self):
        names = {f"Apps/Vendor/App{i}/main.exe": 100 + i for i in range(14)}
        names.update({"Apps/RootTool/main.exe": 150, "Other/Outside/main.exe": 99,
                      "Windows/SystemApps/BuiltIn/main.exe": 99})
        result = scan(names, drive="C:")
        records = [{"name": "ReviewApp" + str(i), "location": path,
                    "location_verified": True, "uninstall_available": True, "uninstall_string": "test.exe"}
                   for i, path in enumerate([*(fr"C:\Apps\Vendor\App{n}" for n in range(14)),
                                              r"C:\Apps\RootTool", r"C:\Other\Outside",
                                              r"C:\Windows\SystemApps\BuiltIn"])]
        with patch.dict("os.environ", {"SystemRoot": r"C:\Windows"}):
            for scope, listed, omitted in (
                (r"C:\Apps", (0, 13, 14), (15, 16)),
                (r"C:\Apps\Vendor", (0, 13), (14, 15, 16)),
                (r"C:\Other", (15,), (0, 14, 16)),
                ("C:\\", (0, 13, 14, 15), (16,)),
            ):
                with self.subTest(scope=scope):
                    assistant = DriveAssistant(result, OllamaClient(transport=lambda _: {"message": {
                        "content": json.dumps({"goal": "cleanup_inventory"})}}))
                    with patch.object(assistant.evidence, "_installed_applications", return_value=records) as query:
                        reply = assistant.ask(f'Which things here could I get rid of in "{scope}"?')
                    query.assert_called_once_with(full=True)
                    self.assertTrue(reply.startswith('**Yes, there are options to review.**'))
                    if any(action['question'] == 'show more cleanup candidates' for action in assistant.reply_actions):
                        reply += assistant.ask('show more cleanup candidates')
                    for number in listed:
                        self.assertIn(f"**ReviewApp{number}**", reply)
                    for number in omitted:
                        self.assertNotIn(f"**ReviewApp{number}**", reply)

    def test_numbered_folder_choice_preserves_model_removal_intent(self):
        result = scan({"Apps/Editor/app.exe": 20, "Other/Apps/notes.txt": 5})
        assistant = DriveAssistant(
            result, OllamaClient(transport=lambda _: {"message": {"content": json.dumps(
                {"goal": "cleanup_inventory", "scope": "Apps"})}}),
        )
        answer = assistant.ask("Is there anything here I could get rid of in Apps?")
        self.assertIn("Which item do you mean?", answer)
        with patch.object(assistant, "_removal_report", return_value="Removal options") as report:
            self.assertEqual(assistant.ask("1"), "Removal options")
            report.assert_called_once_with(r"E:\Apps", contents=True)
        self.assertEqual(assistant.last_timings["model_calls"], 0)

    def test_windows_and_recycle_bin_get_distinct_removal_answers(self):
        names = {"Windows/System32/test.dll": 100, "$RECYCLE.BIN/USER/trash.txt": 20}
        with patch.dict("os.environ", {"SystemRoot": r"C:\Windows"}):
            for prompt, goal, expected in (
                (r"What can I clear out of C:\Windows?", "cleanup_inventory", "Use Windows Storage cleanup for the contents"),
                (r"Can I deelete C:\Windows?", "remove_item", "No. Keep this in place."),
                (r"Can I get rid of C:\$RECYCLE.BIN?", "remove_item", "Keep the Recycle Bin folder"),
            ):
                with self.subTest(prompt=prompt):
                    assistant = DriveAssistant(
                        scan(names, drive="C:"),
                        OllamaClient(transport=lambda _: {"message": {"content": json.dumps({"goal": goal})}}),
                    )
                    answer = assistant.ask(prompt)
                    self.assertIn(expected, answer)
                    self.assertNotIn("Windows allowed delete access", answer)
                    self.assertFalse(any(s.action == "delete_allowed" for s in assistant.last_suggestions))

    def test_model_can_choose_verified_path_without_trailing_prose(self):
        assistant = DriveAssistant(
            scan({"$RECYCLE.BIN/User/trash.txt": 50}, drive="C:"),
            OllamaClient(transport=lambda _: {"message": {"content": json.dumps(
                {"goal": "remove_item", "subject": "path:2"})}}),
        )
        reply = assistant.ask(r"Could I get rid of C:\$RECYCLE.BIN entirely?")
        self.assertIn("Keep the Recycle Bin folder", reply)

    def test_windows_managed_locations_do_not_reach_direct_delete(self):
        from sage.platform.windows.file_operations import delete_permanently
        with patch.dict("os.environ", {"SystemRoot": r"C:\Windows"}), \
             patch("sage.platform.windows.file_operations._cleanup_path") as open_path:
            for path in (r"C:\Windows\SystemApps", r"C:\$RECYCLE.BIN"):
                with self.subTest(path=path), self.assertRaises(PermissionError):
                    delete_permanently(path)
            open_path.assert_not_called()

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
