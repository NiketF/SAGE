import os
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from sage.platform.windows.file_operations import clear_verified_browser_cache
from sage.services.cleanup import CleanupExplanation, CleanupSuggestion, chat_cache_delete_allowed
from sage.services.deletion_review import _cleanup_route_locations, deletion_item_text
from sage.services.retrieval import ScanEvidence
from sage.services.tool_registry import removal_options
from sage.ui.application import SageController
from test_drive_conversation import scan


LOCAL = r'C:\Users\Example\AppData\Local'
CACHE = LOCAL + r'\Google\Chrome\User Data\Default\Cache'


class ScopedChatCleanupTests(TestCase):
    def suggestion(self, path=CACHE):
        return CleanupSuggestion(path, 'Browser disk cache', 'Cache', 32 * 1024**2,
                                 explanation=CleanupExplanation('Role', 'Rule match', 'Rebuild'))

    def test_action_only_for_verified_cache_under_current_profile(self):
        with patch.dict(os.environ, {'LOCALAPPDATA': LOCAL}):
            self.assertFalse(chat_cache_delete_allowed(self.suggestion(CACHE.replace('Example', 'Other'))))
            self.assertFalse(chat_cache_delete_allowed(self.suggestion(CACHE.replace(r'\Cache', r'\Code Cache'))))
            self.assertFalse(chat_cache_delete_allowed(replace(self.suggestion(), explanation=None)))
            [row] = removal_options([], [self.suggestion()])
            self.assertEqual(row['cache_action'].action, 'confirm_cache_delete')
            row['verdict'] = 'Removable with conditions'
            self.assertNotIn('What it does', deletion_item_text(row))
            self.assertEqual(removal_options([], [self.suggestion()], protected_paths=[CACHE]), [])

    def test_nested_route_candidates_stay_inside_exact_scope(self):
        evidence = ScanEvidence(scan({'Work/vendor/a/steamapps/common/One/one.exe': 100,
                                      'Else/vendor/b/steamapps/common/Two/two.exe': 200}))
        scope = evidence.inspect(r'E:\Work')
        rows = _cleanup_route_locations(evidence, scope['frn'])
        self.assertEqual([path for _, path in rows], [r'E:\Work\vendor\a\steamapps\common\One'])
        self.assertIsNone(evidence.cleanup_route_locations)

    def test_cancel_has_no_file_operation(self):
        controller = Mock()
        controller.tree_panel.changes.affected.return_value = False
        controller._file_operation_running = False
        controller._messages.askyesno.return_value = False
        with patch.dict(os.environ, {'LOCALAPPDATA': LOCAL}):
            SageController._delete_suggestion(controller, replace(self.suggestion(), action='confirm_cache_delete'))
        controller._messages.askyesno.assert_called_once()
        controller._run_file_operation.assert_not_called()

    def test_worker_does_not_unlink_unknown_linked_or_changed_files(self):
        data = os.path.join(CACHE, 'Cache_Data')
        one = SimpleNamespace(st_dev=1, st_ino=1, st_size=5, st_mtime_ns=2, st_mode=0o100666, st_nlink=1)
        link = SimpleNamespace(**{**one.__dict__, 'st_file_attributes': 0x400})
        changed = SimpleNamespace(**{**one.__dict__, 'st_ino': 55})

        def entry(name, snapshot):
            return Mock(**{'path': os.path.join(data, name), 'stat.return_value': snapshot})

        regular = entry('0123456789abcdef_0', one); regular.name = '0123456789abcdef_0'
        modified = entry('fedcba9876543210_0', one); modified.name = 'fedcba9876543210_0'
        junction = entry('1111111111111111_0', link); junction.name = '1111111111111111_0'
        notes = entry('notes.txt', one); notes.name = 'notes.txt'
        with patch.dict(os.environ, {'LOCALAPPDATA': LOCAL}), \
             patch('sage.platform.windows.file_operations.windows_system_path', return_value=False), \
             patch('sage.platform.windows.delete_access.registered_service_images', return_value=([], True)), \
             patch('sage.services.driver_protection.driver_snapshot', return_value=([], [], True)), \
             patch('sage.services.sensitive_store.SensitiveStore'), \
             patch('sage.services.deletion_review.catalog_snapshot', return_value=([], True)), \
             patch('sage.platform.windows.file_operations._cleanup_path', return_value=nullcontext()), \
             patch('sage.platform.windows.file_operations.os.scandir',
                   return_value=nullcontext([regular, modified, junction, notes])), \
             patch('sage.platform.windows.file_operations.os.lstat', side_effect=[one, changed]), \
             patch('sage.platform.windows.file_operations.os.unlink') as unlink:
            rejected = []
            self.assertEqual(clear_verified_browser_cache(CACHE, rejected), 1)
        unlink.assert_called_once_with(regular.path)
        self.assertEqual([path for path, _ in rejected], [modified.path])

    def test_selected_scope_excludes_windows_managed_cleanup_without_model(self):
        from sage.services.conversation import DriveAssistant
        from sage.services.local_ai import OllamaClient

        result = scan({'Windows/System32/driver.sys': 100 * 1024**2,
                       'Windows/SoftwareDistribution/Download/update.bin': 40 * 1024**2,
                       'Else/Vendor/Unknown/cache.bin': 250 * 1024**2}, drive='C:')
        model = Mock(side_effect=AssertionError('Selected cleanup must not call the model.'))
        assistant = DriveAssistant(result, OllamaClient(transport=model))
        with patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)), \
             patch('sage.services.tool_registry.registered_service_images', return_value=([], True)):
            reply = assistant.ask('Review selected folder', selected_paths=(r'C:\Windows',),
                                  workflow='cleanup_selected')
            unknown = assistant.ask('Review selected folder', selected_paths=(r'C:\Else',),
                                    workflow='cleanup_selected')
        self.assertNotIn(r'SoftwareDistribution\Download', reply)
        self.assertNotIn(r'System32\driver.sys', reply)
        self.assertNotIn(r'Else\Vendor', reply)
        self.assertIn('did not find anything I can recommend deleting directly', unknown)
        self.assertNotIn('Unknown/cache.bin', unknown)
        self.assertEqual(assistant.last_suggestions, [])
        self.assertIn('cleanup_review_seconds', assistant.last_timings)
        model.assert_not_called()

    def test_strict_inventory_rejects_out_of_scope_or_unverified_rows(self):
        from sage.services.conversation import DriveAssistant

        assistant = DriveAssistant(scan({'Project/keep.dat': 100, 'Neighbor/data': 100}))
        report = {'scope': r'E:\Project', 'target': {'kind': 'folder'}, 'items': [],
                  'strict_cleanup_inventory': True, 'removal_options': [
                      {'path': r'E:\Project\keep.dat', 'name': 'Unverified', 'allocated': 100},
                      {'path': r'E:\Neighbor\data', 'name': 'Outside folder', 'allocated': 100,
                       'cleanup_details': {'purpose': 'Outside scope'},
                       'review_route': 'Use Settings > System > Storage'},
                  ]}
        self.assertEqual(assistant._deletion_rows(report, contents=True), [])
        self.assertEqual(report['uninstall_guidance'], [])

    def test_qt_cleanup_button_starts_the_typed_workflow(self):
        from sage.ui.qt_application import QtApplication, QApplication

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), \
             patch.object(QtApplication, '_load_volumes'), \
             patch.object(QtApplication, '_bring_to_front'):
            window = QtApplication()
        try:
            window.assistant_panel.set_selected_item(r'C:\Windows')
            with patch.object(window, '_answer', return_value=None) as answer:
                window.assistant_panel.review_selected_cleanup.click()
                self.assertEqual(window.assistant_panel.request_workflow, 'cleanup_selected')
                answer.assert_called_once()
            window.assistant_panel.clear_selected_item()
            self.assertTrue(window.assistant_panel.review_selected_cleanup.isHidden())
        finally:
            window.close()

    def test_direct_intent_explains_only_real_cache_tree_entries(self):
        import json
        from contextlib import ExitStack
        from sage.services.conversation import DriveAssistant
        from sage.services.local_ai import OllamaClient

        mib = 1024**2
        prefix = 'Users/Example/AppData/Local/'
        chrome = prefix + 'Google/Chrome/User Data/Default/Cache'
        edge = prefix + 'Microsoft/Edge/User Data/Default/Cache'
        result = scan({chrome + '/Cache_Data/0123456789abcdef_0': 25*mib,
                       chrome + '/Cache_Data/data_0': 15*mib,
                       chrome + '/Cache_Data/notes.txt': 90*mib,
                       edge + '/Cache_Data/random.bin': 800*mib,
                       'Windows/SoftwareDistribution/Download/data': 500*mib,
                       'Program Files (x86)/Vendor/Cache/random.bin': 900*mib}, drive='C:')
        prompts = ('What can I delete directly within Local?', 'Which contents in Local could I erase myself?')
        for question in prompts:
            with self.subTest(question=question), ExitStack() as stack:
                transport = Mock(return_value={'message': {'content': json.dumps(
                    {'goal': 'cleanup_direct', 'scope': 'Local'})}})
                ai = DriveAssistant(result, OllamaClient(transport=transport))
                stack.enter_context(patch.dict(os.environ, {'LOCALAPPDATA': LOCAL}))
                stack.enter_context(patch.object(ai.evidence, '_installed_applications',
                                                side_effect=AssertionError('Direct mode must not enumerate apps')))
                stack.enter_context(patch('sage.services.tool_registry.review_service_snapshot', return_value=([], True)))
                stack.enter_context(patch('sage.services.tool_registry.driver_snapshot', return_value=([], [], True)))
                stack.enter_context(patch('sage.services.tool_registry.catalog_snapshot', return_value=([], False)))
                stack.enter_context(patch('sage.services.sensitive_store.SensitiveStore'))
                answer = ai.ask(question)
                self.assertIn('2 recognized cache files', answer)
                self.assertIn('40.0 MB in the scan', answer)
                self.assertIn('Cache_Data', answer)
                for label in ('Keep', 'verified cleanup', 'Inspect', 'CAUTION', 'notes.txt', 'random.bin', 'Installed apps'):
                    self.assertNotIn(label, answer)
                self.assertEqual([(row.path, row.action) for row in ai.last_suggestions],
                                 [(CACHE, 'confirm_cache_delete')])
                transport.assert_called_once()

    def test_unrelated_scope_does_not_probe_windows_inventory(self):
        from sage.services.conversation import DriveAssistant

        ai = DriveAssistant(scan({'Program Files (x86)/Vendor/Cache/large.bin': 200*1024**2}, drive='C:'))
        with patch.dict(os.environ, {'LOCALAPPDATA': LOCAL}), \
             patch.object(ai.tools, 'cleanup_suggestions', side_effect=AssertionError('Out-of-scope inventory')):
            self.assertEqual(ai.tools.directly_deletable_contents(r'C:\Program Files (x86)'), [])

    def test_direct_scope_refuses_a_catalog_protected_ancestor(self):
        from sage.services.conversation import DriveAssistant
        result = scan({'Users/Example/AppData/Local/Google/Chrome/User Data/Default/Cache/Cache_Data/data_0':
                       70*1024**2}, drive='C:')
        ai = DriveAssistant(result)
        with patch.dict(os.environ, {'LOCALAPPDATA': LOCAL}), \
             patch('sage.services.tool_registry.review_service_snapshot', return_value=([], True)), \
             patch('sage.services.tool_registry.driver_snapshot', return_value=([], [], True)), \
             patch('sage.services.sensitive_store.SensitiveStore'), \
             patch('sage.services.tool_registry.catalog_snapshot', return_value=([{'path': LOCAL}], True)):
            self.assertEqual(ai.tools.directly_deletable_contents(LOCAL), [])
