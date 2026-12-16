"""Qt launch and drive-tree regressions, with no desktop or raw volume access."""
import os
import unittest
from unittest.mock import Mock, patch

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, 'Qt unavailable')
class QtRuntimeTests(unittest.TestCase):
    def test_model_loss_recovers_when_idle_and_shutdown_releases_runtime(self):
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        with patch.dict(os.environ, {'QT_QPA_PLATFORM': 'offscreen'}):
            app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai') as warm, \
             patch.object(QtApplication, '_load_volumes'), patch.object(QtApplication, '_bring_to_front'):
            window = QtApplication()
            with patch.object(window._ai_runtime, 'shutdown') as shutdown:
                window._assistant_busy = True
                for _ in range(2):
                    window._events.put(('ai_status', 'Unloaded', None))
                    window._drain_events()
                warm.assert_called_once()
                window._assistant_busy = False
                window._events.put(('ai_status', 'Unloaded', None))
                window._drain_events()
                self.assertEqual(warm.call_count, 2)
                window.close()
                shutdown.assert_called_once()

    def test_explanation_appears_below_its_suggestion_with_existing_actions(self):
        from sage.services.cleanup import CleanupSuggestion
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        with patch.dict(os.environ, {'QT_QPA_PLATFORM': 'offscreen'}):
            app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'), \
                patch.object(QtApplication, '_bring_to_front'):
            window = QtApplication()
            try:
                chat = window.assistant_panel
                first, second = r'E:\First', r'E:\Second'
                chat.add_cleanup_actions(
                    [CleanupSuggestion(path, path, 'Original reason.', 100) for path in (first, second)],
                    Mock(), track_explanations=True)
                chat.show_cleanup_explanation(second, 'Second explanation.')
                chat.show_cleanup_explanation(first, 'First explanation.')
                text = chat.transcript.toPlainText()
                self.assertLess(text.index('First explanation.'), text.index(second))
                self.assertLess(text.index(second), text.index('Second explanation.'))
                self.assertEqual(text.count('Show in Explorer'), 2)
            finally:
                window.close()
                app.processEvents()

    def test_local_ai_standing_by_and_offline_expose_recovery_in_header(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        with patch.dict(os.environ, {'QT_QPA_PLATFORM': 'offscreen'}):
            app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai') as warm, \
             patch.object(QtApplication, '_load_volumes'), patch.object(QtApplication, '_bring_to_front'):
            window = QtApplication()
            window.show()
            app.processEvents()
            chat = window.assistant_panel
            chat.model_status.set('Local AI: Unloaded')
            self.assertEqual(chat.model_status.get(), 'Local AI: Standing by')
            self.assertTrue(chat.start_ai.isVisible())
            self.assertEqual(chat.start_ai.text(), 'Start AI')
            QTest.mouseClick(chat.start_ai, Qt.MouseButton.LeftButton)
            self.assertEqual(warm.call_count, 2)  # Startup and explicit recovery.
            chat.model_status.set('Local AI: Loading')
            self.assertTrue(chat.start_ai.isHidden())
            chat.model_status.set('Local AI: Unloaded')
            chat.set_status('Local AI unavailable: The model did not stay loaded.')
            self.assertEqual(chat.start_ai.text(), 'Retry AI')
            self.assertIn('did not stay loaded', chat.start_ai.toolTip())
            chat.model_status.set('Local AI: Offline')
            self.assertEqual(chat.start_ai.text(), 'Retry AI')
            chat.model_status.set('Local AI: Online')
            self.assertEqual(chat.model_status.get(), 'Local AI: Ready')
            self.assertTrue(chat.start_ai.isHidden())
            window.close()

    def test_cleanup_recommendations_open_review_locations_without_invoking_delete(self):
        from sage.services.cleanup import CleanupSuggestion
        from sage.ui.qt_application import Chat

        panel = Mock()
        delete = Mock()
        suggestions = [
            CleanupSuggestion(r'C:\App\Cache', 'Cache', 'May be rebuilt', 42, True),
            CleanupSuggestion(r'C:\App', 'Editor', 'Registered app', 42, False, 'review_app'),
        ]
        Chat.add_cleanup_actions(panel, suggestions, delete)
        actions = panel._insert_action.call_args_list
        self.assertEqual([call.args[0] for call in actions], ['Show in Explorer', 'Open Installed apps'])
        for call in actions:
            call.args[1]()
        panel.window._reveal_path.assert_called_once_with(r'C:\App\Cache')
        panel.window._open_settings.assert_called_once_with('ms-settings:appsfeatures')
        delete.assert_not_called()

    def test_service_link_reveals_executable_without_opening_it(self):
        from sage.ui.qt_application import Chat

        panel = Mock()
        open_target = Mock()
        path = r'C:\Program Files\Optional\service.exe'
        Chat.add_open_buttons(panel, [{'label': 'Show service', 'reveal_path': path}], open_target)
        action = panel._insert_action.call_args
        self.assertEqual(action.kwargs['path'], path)
        action.args[1]()
        panel.window._reveal_path.assert_called_once_with(path)
        open_target.assert_not_called()

    def test_browser_cache_action_uses_confirmation_callback_for_exact_suggestion(self):
        from sage.services.cleanup import CleanupSuggestion
        from sage.ui.qt_application import Chat

        panel, confirm = Mock(), Mock()
        cache = CleanupSuggestion(r'C:\Users\Ada\AppData\Local\Google\Chrome\User Data\Default\Cache',
                                  'Browser cache', 'Cached copies', 42, True)
        Chat.add_cleanup_actions(panel, [cache], confirm)
        action = panel._insert_action.call_args
        self.assertEqual(action.args[0], 'Permanently clear cache…')
        confirm.assert_not_called()
        action.args[1]()
        confirm.assert_called_once_with(cache)

    def test_scan_prompts_rank_folders_and_submit_the_exact_scope(self):
        from sage.services.conversation import DriveAssistant
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication
        from test_removal_inventory import scan

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'), \
             patch.object(QtApplication, '_bring_to_front'):
            window = QtApplication()
            try:
                chat = window.assistant_panel
                conversation = DriveAssistant(scan({'Large/a': 50, 'Small/b': 8, 'Middle/c': 20}))
                chat.set_scan_prompts(conversation=conversation)
                buttons = [chat._prompt_layout.itemAt(index).widget() for index in range(6)]
                self.assertEqual([button.toolTip().split(' · ')[0] for button in buttons],
                                 [r'E:\Large', r'E:\Large', r'E:\Middle', r'E:\Middle', r'E:\Small', r'E:\Small'])
                chat.set_selected_item(r'E:\Small')
                with patch.object(window, '_answer', return_value='') as answer:
                    buttons[0].click()
                answer.assert_called_once_with('What can I delete in "E:\Large"?', '', use_selection=False)
                self.assertEqual(chat.request_workflow, 'auto')
                self.assertEqual(chat.get_selected_item(), r'E:\Small')
                with patch.object(window._conversation, 'start_indexing', new_callable=Mock) as start_indexing:
                    window._begin_file_index()
                self.assertTrue(start_indexing.call_args.kwargs['build_similarity'])
            finally:
                window.close()

    def test_alt_shows_mentions_and_ctrl_v_pastes_normally(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QWidget
        from sage.services.suggestions import Fragment, Suggestion
        from sage.ui.qt_application import Composer

        with patch.dict(os.environ, {'QT_QPA_PLATFORM': 'offscreen'}):
            app = QApplication.instance() or QApplication([])
        parent = QWidget()
        parent.resize(550, 250)
        suggest = Mock(return_value=(Fragment('Doc', 0, 3), [Suggestion(r'C:\Docs', 'Docs', 'folder')]))
        composer = Composer(parent, Mock(), suggest)
        composer.setGeometry(0, 180, 500, 48)
        parent.show()
        composer.setFocus()
        app.clipboard().setText('Doc')
        QTest.keyClick(composer, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(composer.toPlainText(), 'Doc')
        suggest.assert_not_called()
        self.assertIn('Alt', composer.placeholderText())
        QTest.keyClick(composer, Qt.Key.Key_Shift)
        self.assertTrue(composer._popup.isHidden())
        QTest.keyClick(composer, Qt.Key.Key_Alt)
        self.assertTrue(composer._popup.isVisible())
        QTest.keyClick(composer, Qt.Key.Key_Down)
        QTest.keyClick(composer, Qt.Key.Key_Tab)
        self.assertIn(r'C:\Docs', composer.toPlainText())
        parent.close()

    def test_drive_facts_only_show_during_slow_reply(self):
        from types import SimpleNamespace
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'), \
                patch.object(QtApplication, '_bring_to_front'):
            window = QtApplication()
            try:
                window._result = SimpleNamespace(volume=SimpleNamespace(drive='E:'))
                chat = window.assistant_panel
                provider = Mock(return_value=('The scan found 2 PDFs.', 'Largest measured ZIP file: 4 GB.'))
                chat.begin_reply(facts_provider=provider)
                self.assertTrue(chat._fact_row.isHidden())
                self.assertEqual(chat._fact_timer.interval(), 5000)
                provider.assert_not_called()
                chat._fact_timer.timeout.emit()
                self.assertFalse(chat._fact_row.isHidden())
                self.assertIn('E: scan', chat._fact_text.text())
                self.assertIn('2 PDFs', chat._fact_text.text())
                chat._next_fact.click()
                self.assertIn('4 GB', chat._fact_text.text())
                chat.finish_reply('Done.')
                self.assertTrue(chat._fact_row.isHidden())
                self.assertFalse(chat._fact_timer.isActive())
                self.assertNotIn('2 PDFs', chat.transcript.toPlainText())
            finally:
                window.close()
                app.processEvents()

    def test_normal_launch_uses_qt_without_switch(self):
        from sage import __main__ as startup

        with patch.object(startup, '_log'), patch.object(startup, 'is_admin', return_value=True), \
             patch.object(startup, '_show_fatal_error') as fatal, patch('sys.argv', ['run_sage.py']), \
             patch('sage.ui.qt_application.run', return_value=7) as run, \
             patch.object(startup.os, 'name', 'nt'):
            self.assertEqual(startup.main(), 7)
        run.assert_called_once_with()
        fatal.assert_not_called()

    def test_tree_selects_signed_alias_record(self):
        from sage.models import FileRecord, VolumeInfo
        from sage.services.hierarchy import build_scan_result
        from sage.ui.qt_application import FileTree

        with patch.dict(os.environ, {'QT_QPA_PLATFORM': 'offscreen'}):
            app = QApplication.instance() or QApplication([])
        root = 5 | (0x9000 << 48)
        records = {root: FileRecord(root, root, '.', 0x10),
                   -1: FileRecord(-1, root, 'hard-link.txt', 0)}
        result = build_scan_result(VolumeInfo('C:', 'Synthetic', 'NTFS'), records, 0)
        tree = FileTree(None)
        tree.show_result(result)
        index = tree.files.for_frn(-1, load=True)
        self.assertTrue(index.isValid())
        self.assertEqual(index.data(), 'hard-link.txt')
        self.assertEqual(index.parent().internalPointer().frn, root)
        tree.setCurrentIndex(index)
        self.assertEqual(tree.selected_frns(), [-1])
        tree.close()
        app.processEvents()
