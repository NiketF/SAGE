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
            CleanupSuggestion(r'C:\App', 'Editor', 'Registered app', 42, False, 'uninstall:sample'),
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

    def test_shift_shows_mentions_and_ctrl_v_pastes_normally(self):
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
        QTest.keyPress(composer, Qt.Key.Key_Shift)
        QTest.qWait(70)
        self.assertTrue(composer._popup.isVisible())
        QTest.keyRelease(composer, Qt.Key.Key_Shift)
        parent.close()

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
