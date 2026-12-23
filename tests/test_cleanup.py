import json
import os
import tempfile
import unittest

from sage.config import FILE_ATTRIBUTE_DIRECTORY
from sage.models import FileRecord, VolumeInfo
from sage.platform.windows.delete_access import windows_system_path
from sage.platform.windows.file_operations import delete_permanently
from sage.services.cleanup import find_cleanup_suggestions
from sage.services.hierarchy import build_scan_result, calculate_directory_sizes
from sage.services.local_ai import ConversationAssistant, OllamaClient

MB = 1024 * 1024
D = FILE_ATTRIBUTE_DIRECTORY


def cleanup_scan():
    folders = [
        (10, 5, "Users"), (11, 10, "hp"), (12, 11, "AppData"), (13, 12, "Local"),
        (14, 13, "Temp"), (15, 13, "Google"), (16, 15, "Chrome"), (17, 16, "User Data"),
        (18, 17, "Default"), (19, 18, "Cache"), (20, 5, "Windows"), (21, 20, "SoftwareDistribution"),
        (22, 21, "Download"), (23, 11, "Projects"), (24, 23, "site"), (25, 24, "node_modules"),
        (26, 25, "node_modules"), (27, 11, "Documents"), (28, 11, "Downloads"),
        (29, 5, "Program Files"), (30, 5, "Program Files (x86)"), (31, 30, "Steam"), (32, 30, "Zoom"),
        (33, 5, "Tools"), (34, 33, "resources"), (35, 34, "app"), (36, 35, "node_modules"),
        (37, 23, "loose"), (38, 37, "node_modules"),
    ]
    records = {5: FileRecord(5, 5, ".", D)}
    records.update({frn: FileRecord(frn, parent, name, D) for frn, parent, name in folders})
    files = [
        (100, 14, "setup.log", 300), (101, 19, "data_1", 900), (102, 22, "kb.cab", 1200),
        (103, 26, "lib.js", 400), (104, 27, "thesis.docx", 5000), (105, 28, "tool-setup.exe", 250),
        (106, 28, "photo.png", 800), (107, 14, "tiny.tmp", 1),
        (108, 31, "game.pak", 9000), (109, 32, "zoom.exe", 300), (110, 29, "app.exe", 50),
        (111, 24, "package.json", 0), (112, 36, "bundled.js", 500), (113, 35, "package.json", 0),
        (114, 38, "orphan.js", 600),
    ]
    records.update({
        frn: FileRecord(frn, parent, name, 0, size * MB, size * MB, size_ready=True)
        for frn, parent, name, size in files
    })
    result = build_scan_result(VolumeInfo("C:", "Windows", "NTFS"), records)
    calculate_directory_sizes(result)
    return result


class CleanupSuggestionTests(unittest.TestCase):
    def test_cache_scan_includes_small_supported_caches_without_treating_all_names_as_safe(self):
        from unittest.mock import patch
        from sage.services.cleanup import direct_cache_allowed
        from test_removal_inventory import scan

        result = scan({
            'Users/Ada/AppData/Local/BraveSoftware/Brave-Browser/User Data/Default/Cache/data': 8000,
            'Users/Ada/AppData/Local/NVIDIA/DXCache/shader.bin': 20000,
            'Users/Bob/AppData/Local/go-build/artifact': 4000,
            'Windows/SoftwareDistribution/Download/update.cab': 30000,
            'Users/Ada/AppData/Local/BraveSoftware/Brave-Browser/User Data/Default/Service Worker/CacheStorage/site': 7000,
            'Users/Ada/AppData/Local/BraveSoftware/Brave-Browser/User Data/Default/Code Cache/login data': 5000,
            'Users/Ada/Projects/Cache/work.bin': 9000000,
        }, drive='C:')
        with patch.dict(os.environ, {'SystemRoot': r'C:\Windows'}):
            rows = find_cleanup_suggestions(result, limit=None, minimum=1, cache_only=True)
        self.assertEqual([item.allocated for item in rows], [30000, 20000, 8000, 7000, 4000])
        self.assertEqual(rows[0].action, 'windows_cache')
        self.assertEqual([direct_cache_allowed(item) for item in rows], [False, False, True, False, True])

    def test_scan_display_broadens_caches_without_expanding_cleanup_actions(self):
        from unittest.mock import patch
        from sage.services.cleanup import direct_cache_allowed
        from test_removal_inventory import scan

        result = scan({
            'Users/Ada/AppData/Local/Temp/scratch.tmp': 12000,
            'Windows/Temp/update.tmp': 10000,
            'Users/Ada/AppData/Local/ExampleEditor/Shared/Cache/data.bin': 9000,
            'Users/Ada/AppData/Roaming/ExampleApp/Workspace/WebCache/data.bin': 8000,
            'Users/Ada/AppData/LocalLow/ExampleGame/Cache/item': 7000,
            'Users/Ada/AppData/Local/Google/Chrome/User Data/Default/Cache/data': 6000,
            'Users/Ada/AppData/Local/ExampleService/Cache/data.bin': 5000,
            'Users/Ada/AppData/Local/ExampleProgram/Cache/worker.exe': 4000,
            'Users/Ada/AppData/Local/NVIDIA/Example/Cache/blob': 3500,
            'Users/Ada/AppData/Local/ExampleDriver/Cache/driver.sys': 3000,
            'Users/Ada/AppData/Local/ExampleCredentials/Cache/.env': 2900,
            'Users/Ada/AppData/Local/Microsoft/Windows/Foo/Cache/state': 2800,
            'Users/Ada/Projects/Cache/notes.txt': 2700,
            'Backup/Users/Ada/AppData/Local/Example/Cache/notes': 2690,
            'Windows/System32/Cache/system.bin': 2600,
            'Program Files/Tool/Cache/file': 2500,
            'Users/Bob/AppData/Local/Temp/driver.sys': 2400,
        }, drive='C:')
        blocked = (r'C:\Users\Ada\AppData\Local\ExampleService\Cache\data.bin',)
        with patch.dict(os.environ, {'SystemRoot': r'C:\Windows'}):
            rows = find_cleanup_suggestions(result, limit=None, minimum=1, cache_only=True,
                                            blocked_paths=blocked)
            normal = find_cleanup_suggestions(result, limit=None, minimum=1, blocked_paths=blocked)
        self.assertEqual([item.allocated for item in rows], [12000, 10000, 9000, 8000, 7000, 6000])
        self.assertEqual([item.action for item in rows[1:5]], ['windows_cache', 'review', 'review', 'review'])
        self.assertEqual([item.allocated for item in rows if direct_cache_allowed(item)], [6000])
        self.assertEqual([item.allocated for item in normal], [12000, 6000])

    def test_new_possible_parent_does_not_hide_the_existing_browser_cache(self):
        from unittest.mock import patch
        from sage.services.cleanup import direct_cache_allowed
        from test_removal_inventory import scan

        result = scan({
            'Users/Ada/AppData/Local/Microsoft/Edge/User Data/ShaderCache/GPUCache/shader': 9500,
            'Users/Ada/AppData/Local/Microsoft/Edge/User Data/ShaderCache/cache-index': 500,
            'Users/Ada/AppData/Local/ExampleApp/Shared/Cache/blob': 8000,
        }, drive='C:')
        with patch.dict(os.environ, {'SystemRoot': r'C:\Windows'}):
            rows = find_cleanup_suggestions(result, limit=None, minimum=1, cache_only=True)
        self.assertEqual([item.allocated for item in rows], [9500, 8000])
        self.assertTrue(rows[0].path.endswith(r'ShaderCache\GPUCache'))
        self.assertTrue(direct_cache_allowed(rows[0]))
        self.assertFalse(direct_cache_allowed(rows[1]))

    def test_secondary_scope_keeps_clean_cache_and_excludes_programs_and_registered_services(self):
        from unittest.mock import patch
        from sage.services.conversation import DriveAssistant
        from test_removal_inventory import scan

        names = {
            'Users/Clean/AppData/Local/Temp/cache.bin': 64 * MB,
            'Users/Program/AppData/Local/Temp/worker.exe': 256 * MB,
            'Users/Service/AppData/Local/Temp/background.dat': 128 * MB,
            'Users/Registered/AppData/Local/Temp/data.bin': 192 * MB,
        }
        result = scan(names, drive='E:')
        assistant = DriveAssistant(result)
        service = (r'E:\Users\Service\AppData\Local\Temp\background.dat', 'ExampleService')
        app = {'location': r'E:\Users\Registered\AppData\Local\Temp'}
        with patch.dict(os.environ, {'SystemRoot': r'C:\Windows'}), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[app]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([service], True)) as read:
            root = assistant.tools.cleanup_suggestions()
            scoped = assistant.tools.cleanup_suggestions(r'E:\Users', limit=1)
            assistant.tools.cleanup_suggestions(r'E:\Users', limit=8)
        self.assertEqual([item.path for item in root], [r'E:\Users\Clean\AppData\Local\Temp'])
        self.assertEqual(scoped, root)
        read.assert_called_once()

    def test_large_candidates_stay_ranked_without_nested_or_unrelated_entries(self):
        result = cleanup_scan()
        gb = 1024 ** 3
        extra = [FileRecord(200, 28, 'LARGE.MSI', 0, 50*gb, 50*gb, size_ready=True),
                 FileRecord(201, 14, 'installer.exe', 0, 1024*gb, 1024*gb, size_ready=True),
                 FileRecord(202, 5, 'Cache', D),
                 FileRecord(203, 202, 'large.bin', 0, 2000*gb, 2000*gb, size_ready=True)]
        for record in extra:
            result.records[record.frn] = record
            result.children.setdefault(record.parent_frn, []).append(record.frn)
        calculate_directory_sizes(result)
        suggestions = find_cleanup_suggestions(result)
        self.assertEqual([s.path for s in suggestions], [
            r'C:\Users\hp\AppData\Local\Temp',
            r'C:\Users\hp\AppData\Local\Google\Chrome\User Data\Default\Cache',
            r'C:\Users\hp\Projects\site\node_modules'])
        self.assertEqual([s.allocated for s in suggestions],
                         sorted((s.allocated for s in suggestions), reverse=True))
        self.assertTrue(suggestions[0].contents_only)

    def test_size_threshold_and_result_limit_remain_unchanged(self):
        result = cleanup_scan()
        self.assertEqual([s.path for s in find_cleanup_suggestions(result, minimum=500*MB)], [
            r'C:\Users\hp\AppData\Local\Google\Chrome\User Data\Default\Cache'])
        self.assertEqual([s.path for s in find_cleanup_suggestions(result, limit=1)],
                         [r'C:\Users\hp\AppData\Local\Google\Chrome\User Data\Default\Cache'])
        self.assertEqual(find_cleanup_suggestions(result, minimum=10000*MB), [])

    def test_lists_specific_regenerable_items_largest_first(self):
        suggestions = find_cleanup_suggestions(cleanup_scan())
        paths = [s.path for s in suggestions]
        self.assertEqual(paths, [
            "C:\\Users\\hp\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Cache",
            "C:\\Users\\hp\\Projects\\site\\node_modules",
            "C:\\Users\\hp\\AppData\\Local\\Temp",
        ])
        self.assertTrue(suggestions[0].contents_only)
        self.assertFalse(suggestions[1].contents_only)
        self.assertNotIn("thesis.docx", " ".join(paths))
        self.assertNotIn("photo.png", " ".join(paths))
        self.assertNotIn("C:\\Tools\\resources\\app\\node_modules", paths)
        self.assertNotIn("C:\\Users\\hp\\Projects\\loose\\node_modules", paths)

    def test_active_windows_paths_are_blocked_before_file_operations(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {"SystemRoot": r"C:\OiS"}):
            self.assertTrue(windows_system_path(r"C:\OiS\SystemApps"))
            self.assertTrue(windows_system_path(r"\\?\C:\OiS\SystemApps"))
            self.assertFalse(windows_system_path(r"C:\OiS-Backup\SystemApps"))
            self.assertFalse(windows_system_path(r"E:\OiS\SystemApps"))
            if os.name == "nt":
                with patch("sage.platform.windows.file_operations._cleanup_path") as open_path:
                    with self.assertRaises(PermissionError):
                        delete_permanently(r"C:\OiS\SystemApps")
                    open_path.assert_not_called()

    def test_cleanup_question_answers_without_model_and_returns_buttons(self):
        def forbidden(_payload):
            self.fail("Cleanup lists come from rules, not the model")

        assistant = ConversationAssistant(cleanup_scan(), OllamaClient(transport=forbidden))
        answer = assistant.answer("I want to clear some space in c drive, which files are safe to delete")
        self.assertIn("Review these", answer)
        self.assertEqual(len(assistant.last_suggestions), 3)

    def test_active_windows_cache_is_referred_to_windows_cleanup(self):
        def forbidden(_payload):
            self.fail("Windows removal advice should not be delegated to the model")

        assistant = ConversationAssistant(cleanup_scan(), OllamaClient(transport=forbidden))
        answer = assistant.answer(r"Can I delete C:\Windows\SoftwareDistribution\Download?")
        self.assertIn("Cleanup recommendations", answer)
        self.assertEqual(assistant.last_suggestions, [])


class ScopedQuestionTests(unittest.TestCase):
    def _assistant(self):
        payloads = []

        def fake(payload):
            payloads.append(payload)
            return {"message": {"content": "Steam uses 8.8 GB; uninstall it from Settings if unused."}}

        return ConversationAssistant(cleanup_scan(), OllamaClient(transport=fake)), payloads

    @staticmethod
    def _context(payload):
        return json.loads(payload["messages"][-1]["content"].split("(JSON): ")[1])

    def test_named_folder_question_is_scoped_not_the_drive_wide_list(self):
        assistant, payloads = self._assistant()
        answer = assistant.answer("what can i delete in program files (x86)?")
        self.assertEqual(payloads, [])
        self.assertNotIn("You can free about", answer)
        self.assertIn("C:\\Program Files (x86)", answer)
        self.assertIn("Decision: do not delete", answer)
        self.assertIn("Steam", answer)
        self.assertNotIn("Name a child folder", answer)

    def test_different_folders_get_different_evidence(self):
        assistant, payloads = self._assistant()
        downloads = assistant.answer("what is inside Downloads?")
        documents = assistant.answer("what is inside Documents?")
        self.assertEqual(payloads, [])
        self.assertIn("C:\\Users\\hp\\Downloads", downloads)
        self.assertNotIn("Documents", downloads)
        self.assertIn("C:\\Users\\hp\\Documents", documents)
        self.assertNotIn("Downloads", documents)

    def test_quoted_windows_suggestion_cannot_restore_a_delete_button(self):
        assistant, payloads = self._assistant()
        quote = r"1. 1.2 GB C:\Windows\SoftwareDistribution\Download"
        answer = assistant.answer("Is this safe to delete?", quoted=quote)
        self.assertIn("Cleanup recommendations", answer)
        self.assertEqual(payloads, [])
        self.assertEqual(assistant.last_suggestions, [])

    def test_quoted_suggestion_ignores_protected_tree_selection(self):
        assistant, payloads = self._assistant()
        quote = r"2. 750 MB C:\Users\hp\AppData\Local\Google\Chrome\User Data\Default\Cache Browser cache."
        answer = assistant.answer("Is this really safe to delete?", ("C:\\Program Files",), quoted=quote)
        self.assertNotIn("Do not directly delete", answer)
        context = self._context(payloads[0])
        self.assertEqual(context["selected_items"], [])
        self.assertIn("Browser cache", context["matched_items"][0]["verified_cleanup"])

    def test_downloaded_installer_is_not_a_cleanup_suggestion(self):
        assistant, _ = self._assistant()
        self.assertFalse(any('\\Downloads\\' in row.path for row in assistant.cleanup_suggestions()))


class PermanentDeleteTests(unittest.TestCase):
    def test_contents_only_keeps_folder_and_full_delete_removes_it(self):
        with tempfile.TemporaryDirectory() as root:
            cache = os.path.join(root, "Cache")
            os.makedirs(os.path.join(cache, "nested"))
            for name in ("a.bin", os.path.join("nested", "b.bin")):
                with open(os.path.join(cache, name), "wb") as stream:
                    stream.write(b"x")
            os.chmod(os.path.join(cache, "a.bin"), 0o444)
            self.assertEqual(delete_permanently(cache, contents_only=True), 0)
            self.assertEqual(os.listdir(cache), [])
            self.assertEqual(delete_permanently(cache), 0)
            self.assertFalse(os.path.exists(cache))

    def test_refuses_drive_root(self):
        with self.assertRaises(ValueError):
            delete_permanently(os.path.abspath(os.sep))

    def test_verified_cache_clear_leaves_new_files_in_place(self):
        with tempfile.TemporaryDirectory() as root:
            cache = os.path.join(root, 'cache')
            folder = os.path.join(cache, 'nested')
            os.makedirs(folder)
            known = os.path.join(folder, 'known.data')
            new = os.path.join(folder, 'new.data')
            with open(known, 'wb') as stream:
                stream.write(b'verified cache data')

            def validate():
                verified = {path: os.lstat(path).st_ino for path in (folder, known)}
                with open(new, 'wb') as stream:
                    stream.write(b'file added after validation')
                return verified

            self.assertEqual(delete_permanently(cache, contents_only=True, validate=validate), 1)
            self.assertFalse(os.path.exists(known))
            self.assertTrue(os.path.isfile(new))


if __name__ == "__main__":
    unittest.main()
