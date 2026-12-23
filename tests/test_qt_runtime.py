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
        self.assertEqual([call.args[0] for call in actions], ['Show in Explorer', 'Open Installed apps', 'Show in tree'])
        for call in actions[:2]:
            call.args[1]()
        actions[2].args[1]()
        panel.window._select_tree_path.assert_called_once_with(r'C:\App')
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

    def test_tree_defaults_to_measured_space_in_descending_order(self):
        from sage.ui.qt_application import FileTree
        from test_removal_inventory import scan

        app = QApplication.instance() or QApplication([])
        tree = FileTree(None)
        result = scan({"Folder/small.dat": 20, "big.dat": 80})
        tree.show_result(result)
        root = tree.files.index(0, 0)
        if tree.files.canFetchMore(root):
            tree.files.fetchMore(root)
        self.assertEqual(tree.files.index(0, 0, root).data(), "big.dat")

    def test_scan_cleanup_is_inline_ranked_and_clears_stale_actions(self):
        from sage.ui.qt_application import QApplication, Chat
        from sage.services.cleanup import CleanupSuggestion
        from unittest.mock import Mock
        from PySide6.QtWidgets import QWidget

        app = QApplication.instance() or QApplication([])
        from PySide6.QtCore import QUrl
        from types import SimpleNamespace

        class Window(QWidget):
            _conversation = None
            _messages = Mock()
            tree_panel = SimpleNamespace(changes=SimpleNamespace(affected=lambda path: False))
            _warm_ai = _cancel_answer = _path_suggestions = lambda *args: None

        window = Window()
        panel = Chat(window)
        chosen = Mock()
        small = CleanupSuggestion(r'C:\Small', 'Small cache', 'Temporary', 20, action='review_cache')
        large = CleanupSuggestion(r'C:\Users\Ada\AppData\Local\Go-build', 'Large cache', 'Temporary', 50)
        panel.show_scan_caches([small, large], chosen)
        text = panel.transcript.toPlainText()
        self.assertLess(text.index('Large cache'), text.index('Small cache'))
        direct, = panel._chat_actions
        self.assertIn("No direct delete", text)
        self.assertNotIn("Review cleanup", text)
        panel._activate_chat_action(QUrl(direct))
        chosen.assert_called_once_with(large)
        window._messages.showinfo.assert_not_called()
        panel.clear_scan_actions()
        self.assertFalse(panel._chat_actions)

    def test_scan_cache_view_more_keeps_order_and_skips_changed_rows(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtWidgets import QWidget
        from types import SimpleNamespace
        from sage.services.cleanup import CleanupSuggestion
        from sage.ui.qt_application import Chat

        app = QApplication.instance() or QApplication([])
        class Window(QWidget):
            _conversation = object()
            _messages = Mock()
            _warm_ai = _cancel_answer = _path_suggestions = lambda *args: None

        window = Window()
        window.tree_panel = SimpleNamespace(changes=SimpleNamespace(affected=lambda path: path == r'C:\cache-2'))
        window._open_settings = Mock()
        panel = Chat(window)
        chosen = Mock()
        rows = [CleanupSuggestion(fr'C:\cache-{n}', f'Test cache {n:02}', 'Review only',
                                  n, action='review_cache') for n in range(1, 11)]
        rows[0] = CleanupSuggestion(r'C:\cache-1', 'Windows example', 'Use Storage', 1, action='windows_cache')
        panel.show_scan_caches(rows, chosen)
        first = panel.transcript.toPlainText()
        self.assertIn('Showing 1-8 of 10', first)
        self.assertIn('Browser locations: 0 | Other cache and temporary locations: 10', first)
        self.assertLess(first.index('Test cache 10'), first.index('Test cache 03'))
        self.assertNotIn('Test cache 02', first)
        more, = panel._chat_actions
        panel._activate_chat_action(QUrl(more))
        panel._activate_chat_action(QUrl(more))
        second = panel.transcript.toPlainText()
        self.assertEqual(second.count('Windows example'), 1)
        self.assertNotIn('Test cache 02', second)
        self.assertNotIn('Delete cache contents', second)
        chosen.assert_not_called()
        storage, = panel._chat_actions
        panel._activate_chat_action(QUrl(storage))
        window._open_settings.assert_called_once_with('ms-settings:storagesense')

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

    def test_ask_about_same_item_rebinds_next_typed_request(self):
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'), \
             patch.object(QtApplication, '_bring_to_front'):
            window = QtApplication()
            chat = window.assistant_panel
            path = r'E:\One\Work'
            try:
                with patch.object(window._conversation, 'ask', return_value='Fixture reply') as ask, \
                     patch('sage.ui.application.threading.Thread') as worker, \
                     patch('sage.ui.application.lower_current_thread_priority'):
                    for repick in (True, False, True):
                        if repick:
                            window._on_tree_ask_sage(path)
                        chat.question.setPlainText('What is inside this folder?')
                        chat.submit()
                        worker.call_args.kwargs['target']()
                        self.assertEqual(ask.call_args.args, ('What is inside this folder?', (path,)))
                        self.assertEqual(ask.call_args.kwargs.get('fresh_selection', False), repick)
                        window._drain_events()
            finally:
                window.close()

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
                self.assertEqual(chat._prompt_layout.count(), 3)
                buttons = [chat._prompt_layout.itemAt(index).widget() for index in range(3)]
                self.assertEqual([button.toolTip().split(' · ')[0] for button in buttons],
                                 [r'E:\Large', r'E:\Middle', r'E:\Small'])
                chat.set_selected_item(r'E:\Small')
                with patch.object(window, '_answer', return_value='') as answer:
                    buttons[0].click()
                answer.assert_called_once_with('What can I delete in "E:\Large"?', '', use_selection=False)
                self.assertEqual(chat.request_workflow, 'auto')
                self.assertEqual(chat.get_selected_item(), r'E:\Small')
                before = {button.toolTip() for button in buttons}
                chat.finish_reply('')
                self.assertEqual(chat._prompt_layout.count(), 3)
                after = {chat._prompt_layout.itemAt(i).widget().toolTip() for i in range(3)}
                self.assertFalse(before & after)
                with patch.object(window._conversation, 'start_indexing', new_callable=Mock) as start_indexing:
                    window._begin_file_index()
                self.assertTrue(start_indexing.call_args.kwargs['build_similarity'])
            finally:
                window.close()

    def test_header_drive_capacity_is_read_only_and_tree_requires_current_scan(self):
        from sage.models import VolumeInfo
        from sage.services.conversation import DriveAssistant
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication
        from test_removal_inventory import scan

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'):
            window = QtApplication()
        try:
            c = VolumeInfo('C:', 'Windows', 'NTFS')
            e = VolumeInfo('E:', 'Data', 'NTFS')
            window._set_volumes([c, e])
            window._drive_capacity = {'C:': (120, 90, 30), 'E:': (100, 50, 50)}
            window._render_drive_space()
            cards = window._drive_capacity_strip._cards
            self.assertEqual(tuple(cards), ('C:', 'E:'))
            self.assertIn('Free: 50 B\nTotal: 100 B', cards['E:'][0].toolTip())
            self.assertFalse(hasattr(cards['E:'][0], 'clicked'))
            self.assertEqual(window.tree_stack.currentWidget(), window._empty_tree)
            self.assertFalse(hasattr(window, 'retained_tree'))

            result = scan({'Users/A/file': 5}, drive='C:')
            window._set_volumes([result.volume, e])
            window._result = result
            window._conversation = DriveAssistant(result)
            window.tree_panel.show_result(result)
            window._sync_browser()
            self.assertIs(window.tree_stack.currentWidget(), window.tree_panel)
            window.drive_var.set(e.display_name)
            self.assertIs(window.tree_stack.currentWidget(), window._empty_tree)
            window.drive_var.set(result.volume.display_name)
            self.assertIs(window.tree_stack.currentWidget(), window.tree_panel)
        finally:
            window.close()

    def test_dark_theme_preference_survives_restart_and_matches_system_dark(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from PySide6.QtCore import QSettings, Qt
        from PySide6.QtGui import QGuiApplication, QPalette
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as directory, \
             patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'), \
             patch('sage.ui.qt_application.QSettings',
                   side_effect=lambda *args: QSettings(str(Path(directory) / 'appearance.ini'), QSettings.Format.IniFormat)):
            first = QtApplication()
            first.theme_box.setCurrentText('Dark')
            first._theme_settings.sync()
            first.close()
            second = QtApplication()
            try:
                self.assertEqual(second.theme_box.currentText(), 'Dark')
                explicit = second.assistant_panel.transcript.palette().color(QPalette.ColorRole.Base)
                hints = Mock()
                hints.colorScheme.return_value = Qt.ColorScheme.Dark
                with patch.object(QGuiApplication, 'styleHints', return_value=hints):
                    second._theme('System')
                self.assertEqual(second.assistant_panel.transcript.palette().color(QPalette.ColorRole.Base), explicit)
            finally:
                second._theme('System')
                second.close()

    def test_large_folder_orders_off_thread_and_preserves_order(self):
        from threading import Event
        from PySide6.QtCore import QTimer
        from PySide6.QtTest import QTest
        from sage.ui.qt_application import FileTree
        from test_removal_inventory import scan

        app = QApplication.instance() or QApplication([])
        tree = FileTree(None)
        model = tree.files
        model.ASYNC_FOLDER_SIZE = 3
        started, release = Event(), Event()
        prepare = model._prepare_rows

        def gated(*args):
            started.set()
            if not release.wait(3):
                raise RuntimeError("Sort did not leave the Qt thread")
            return prepare(*args)

        try:
            with patch.object(model, '_prepare_rows', side_effect=gated):
                tree.show_result(scan({"smaller": 1, "biggest": 99, "middle": 54}))
                root = model.index(0, 0)
                if model.canFetchMore(root):
                    model.fetchMore(root)
                self.assertTrue(started.wait(1))
                self.assertEqual(model.rowCount(root), 0)
                ticks = []
                QTimer.singleShot(0, lambda: ticks.append(True))
                QTest.qWait(20)
                self.assertTrue(ticks)
                release.set()
                for _ in range(50):
                    if model.rowCount(root):
                        break
                    QTest.qWait(10)
                self.assertEqual([model.index(row, 0, root).data() for row in range(3)],
                                 ['biggest', 'middle', 'smaller'])
        finally:
            release.set()
            model.stop_row_workers()
            tree.close()

    def test_app_actions_are_inline_and_generic_footer_is_suppressed(self):
        from sage.services.cleanup import CleanupSuggestion
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'):
            window = QtApplication()
        try:
            paths = (r'C:\Apps\One', r'C:\Apps\Two')
            chat = window.assistant_panel
            chat.begin_reply()
            chat.finish_reply(f"1. **One** · \x60{paths[0]}\x60 (200 MB)\n\nFirst app impact.\n\n"
                              f"2. **Two** · \x60{paths[1]}\x60 (100 MB)\n\nSecond app impact.")
            suggestions = [CleanupSuggestion(path, name, "Impact", size, False, "review_app")
                           for path, name, size in zip(paths, ("One", "Two"), (200, 100))]
            on_delete = Mock()
            open_settings = Mock()
            chat.add_cleanup_actions(suggestions, on_delete, show_details=False)
            chat.add_open_buttons([{"label": "Open Installed apps", "target": "ms-settings:appsfeatures"}], open_settings)
            text = chat.transcript.toPlainText()
            self.assertEqual(text.count("Open Installed apps"), 2)
            self.assertIn("(200 MB)  ·  Open Installed apps", text)
            self.assertTrue(text.rstrip().endswith("Second app impact."))
            self.assertIn("(200 MB)  ·  Open Installed apps  ·  Show in tree", text)
            self.assertIn("(100 MB)  ·  Open Installed apps  ·  Show in tree", text)
            self.assertEqual([record[1] for record in chat._chat_actions.values()], [paths[0], paths[0], paths[1], paths[1]])
            from PySide6.QtCore import QUrl
            tree_actions = list(chat._chat_actions)[1::2]
            with patch.object(window, '_select_tree_path') as reveal:
                for key in tree_actions:
                    chat._activate_chat_action(QUrl(key))
                self.assertEqual([call.args[0] for call in reveal.call_args_list], list(paths))
            chat.set_reply_context(None, [{"question": "show more deletion items", "label": "View more"}])
            self.assertEqual(chat.actions.count(), 0)
            self.assertTrue(chat.transcript.toPlainText().rstrip().endswith("View more"))
            from PySide6.QtCore import QUrl

            with patch.object(chat, 'submit') as submit:
                chat._activate_chat_action(QUrl(chat._pagination_action))
            submit.assert_called_once_with("show more deletion items", "auto")
        finally:
            window.close()

    def test_cleanup_folder_link_expands_and_selects_left_tree(self):
        from PySide6.QtCore import QUrl
        from sage.services.conversation import DriveAssistant
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication
        from test_removal_inventory import scan

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'):
            window = QtApplication()
        try:
            result = scan({'Users/A/Projects/example.txt': 20}, drive='C:')
            window._set_volumes([result.volume])
            window._result = result
            window._conversation = DriveAssistant(result)
            window.tree_panel.show_result(result)
            window._sync_browser()
            chat = window.assistant_panel
            path = r'C:\Users\A\Projects'
            chat.begin_reply()
            chat.finish_reply(f"1. **\x60{path}\x60 (20 B)**\n\nReview before removal.")
            chat.add_open_buttons([{'label': 'Show in tree', 'tree_path': path}], Mock())
            self.assertIn("(20 B)  ·  Show in tree", chat.transcript.toPlainText())
            chat._activate_chat_action(QUrl(next(iter(chat._chat_actions))))
            index = window.tree_panel.currentIndex()
            self.assertEqual(index.data(), 'Projects')
            self.assertTrue(window.tree_panel.isExpanded(index.parent()))
        finally:
            window.close()

    def test_switching_themes_preserves_history_inflight_reply_and_links(self):
        from PySide6.QtCore import QPoint, QUrl
        from PySide6.QtGui import QPalette
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'):
            window = QtApplication()
        try:
            window.show()
            chat = window.assistant_panel
            action = Mock()
            chat.write("SAGE", "**Earlier answer**\\n" + "\\n".join(f"Line {n}" for n in range(180)))
            chat._insert_action("Open details", action)
            chat.begin_reply()
            chat.append_reply("First streamed part.")
            app.processEvents()
            browser = chat.transcript
            bar = browser.verticalScrollBar()
            bar.setValue(300)
            bar.sliderMoved.emit(300)
            previous_top = browser.cursorForPosition(QPoint(0, 0)).blockNumber()
            old_text = browser.toPlainText()
            for theme in ("Dark", "Light", "System", "Dark"):
                window._theme(theme)
                app.processEvents()
                self.assertEqual(browser.toPlainText(), old_text)
                self.assertEqual(browser.cursorForPosition(QPoint(0, 0)).blockNumber(), previous_top)
                normal = browser.document().find("Earlier answer").charFormat()
                link = browser.document().find("Open details").charFormat()
                self.assertEqual(normal.foreground().color(), browser.palette().color(QPalette.ColorRole.Text))
                self.assertEqual(link.foreground().color(), browser.palette().color(QPalette.ColorRole.Link))
                self.assertTrue(link.isAnchor())
            chat._activate_chat_action(QUrl(link.anchorHref()))
            action.assert_called_once()
            chat.append_reply(" Second streamed part.")
            chat._flush()
            self.assertIn("First streamed part. Second streamed part.", browser.toPlainText())
            chat.finish_reply("Final answer.")
            self.assertIn("Earlier answer", browser.toPlainText())
            self.assertIn("Final answer.", browser.toPlainText())
        finally:
            window._theme("System")
            window.close()

    def test_stream_chunks_and_rewrites_preserve_reader_position(self):
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'):
            window = QtApplication()
        try:
            window.show()
            chat = window.assistant_panel
            chat.write('SAGE', '\n'.join(f'Previous line {n}' for n in range(150)))
            chat.begin_reply()
            app.processEvents()
            scroll = chat.transcript.verticalScrollBar()
            self.assertEqual(scroll.value(), scroll.maximum())
            for stage in ('Checking folders…', 'Checking Windows dependencies…'):
                chat.set_status(stage)
                self.assertEqual(scroll.value(), scroll.maximum())
            chat.append_reply('Opening lines\n' * 80)
            chat._flush()
            self.assertEqual(scroll.value(), scroll.maximum())
            scroll.setValue(120)
            scroll.sliderMoved.emit(120)
            for chunk in ('First part\n' * 80, 'Second part\n' * 80):
                chat.append_reply(chunk)
                chat._flush()
                self.assertEqual(scroll.value(), 120)
            chat.reset_reply()
            chat.finish_reply('Final response\n' * 100)
            self.assertEqual(scroll.value(), 120)
            chat.jump_latest()
            self.assertEqual(scroll.value(), scroll.maximum())
        finally:
            window.close()

    def test_bad_cluster_record_is_hidden_only_from_system_drive_tree(self):
        from sage.ui.qt_application import FileTree
        from test_removal_inventory import scan

        app = QApplication.instance() or QApplication([])
        tree = FileTree(None)
        for drive, expected in [('C:', ['visible.bin']), ('E:', ['$BadClus', 'visible.bin'])]:
            model = tree.files
            result = scan({'$BadClus': 8000, 'visible.bin': 50}, drive=drive)
            tree.show_result(result)
            root = model.index(0, 0)
            if model.canFetchMore(root):
                model.fetchMore(root)
            self.assertEqual([model.index(i, 0, root).data() for i in range(model.rowCount(root))], expected)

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
        self.assertIn('Alt', composer.toolTip())
        QTest.keyClick(composer, Qt.Key.Key_Shift)
        self.assertTrue(composer._popup.isHidden())
        QTest.keyClick(composer, Qt.Key.Key_Alt)
        self.assertTrue(composer._popup.isVisible())
        QTest.keyClick(composer, Qt.Key.Key_Down)
        QTest.keyClick(composer, Qt.Key.Key_Tab)
        self.assertIn(r'C:\Docs', composer.toPlainText())
        parent.close()

    def test_alt_dropdown_show_more_reaches_every_verified_match(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QWidget
        from sage.services.suggestions import suggest
        from sage.ui.qt_application import Composer
        from test_removal_inventory import scan

        app = QApplication.instance() or QApplication([])
        result = scan({f"Users/Ada/AppData/Local/App{n:02}/Temp/data": n + 1
                       for n in range(45)}, drive="C:")
        parent = QWidget()
        parent.resize(550, 300)
        composer = Composer(parent, Mock(), lambda text, cursor, **kw: suggest(result, text, cursor, **kw))
        composer.setGeometry(0, 240, 500, 48)
        parent.show()
        composer.setFocus()
        try:
            QTest.keyClicks(composer, "tem")
            QTest.keyClick(composer, Qt.Key.Key_Alt)
            self.assertEqual(composer._popup.count(), 9)
            self.assertIn("Show more matches", composer._popup.item(8).text())
            QTest.keyClick(composer, Qt.Key.Key_Up)
            QTest.keyClick(composer, Qt.Key.Key_Tab)
            self.assertEqual(composer.toPlainText(), "tem")
            self.assertEqual(composer._popup.count(), 41)
            composer._popup.setCurrentRow(40)
            QTest.keyClick(composer, Qt.Key.Key_Tab)
            self.assertEqual(composer._popup.count(), 45)
            paths = [composer._popup.item(i).data(Qt.ItemDataRole.UserRole)
                     for i in range(composer._popup.count())]
            self.assertEqual(len(set(paths)), 45)
            self.assertIn(r"C:\Users\Ada\AppData\Local\App00\Temp", paths)
            composer._popup.setCurrentRow(paths.index(r"C:\Users\Ada\AppData\Local\App00\Temp"))
            QTest.keyClick(composer, Qt.Key.Key_Tab)
            self.assertEqual(composer.toPlainText(), r"C:\Users\Ada\AppData\Local\App00\Temp")
            self.assertTrue(composer._popup.isHidden())
        finally:
            parent.close()

    def test_progress_stacks_inline_and_disappears_on_first_answer_text(self):
        from PySide6.QtWidgets import QLabel
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'):
            window = QtApplication()
        try:
            chat = window.assistant_panel
            provider = Mock()
            chat.begin_reply(facts_provider=provider)
            chat.set_status("Finding candidates…")
            chat.set_status("Checking related files…")
            transcript = chat.transcript.toPlainText()
            self.assertLess(transcript.index("Finding candidates"), transcript.index("Checking related files"))
            self.assertEqual(transcript.count("Checking related files"), 1)
            chat.append_reply("Answer text.")
            chat.set_status("Late worker update")
            self.assertNotIn("Checking related files", chat.transcript.toPlainText())
            self.assertNotIn("Late worker update", chat.transcript.toPlainText())
            self.assertIn("Answer text.", chat.transcript.toPlainText())
            self.assertEqual(chat.findChild(QLabel, "composerHint").text(), "Hold Alt to mention path")
            chat.finish_reply("Done.")
            provider.assert_not_called()
        finally:
            window.close()
            app.processEvents()

    def test_cleanup_ai_progress_remains_visible_and_stop_keeps_the_review(self):
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        app = QApplication.instance() or QApplication([])
        with patch.object(SageController, '_warm_ai'), patch.object(QtApplication, '_load_volumes'):
            window = QtApplication()
        try:
            chat = window.assistant_panel
            chat.begin_reply()
            chat.append_reply("Verified cleanup list.")
            chat.set_status("Local AI is adding explanations: 0 of 2 ready.")
            self.assertFalse(chat.cleanup_progress.isHidden())
            self.assertIn("0 of 2", chat.cleanup_progress.text())
            chat.reset_reply()
            self.assertIn("Verified cleanup list.", chat.transcript.toPlainText())
            chat.append_reply("Verified cleanup list. First impact explanation.")
            chat.set_status("Local AI is adding explanations: 1 of 2 ready.")
            self.assertIn("1 of 2", chat.cleanup_progress.text())
            chat.reset_reply()  # Stop can arrive between reset and replacement.
            chat.finish_reply("Answer stopped.")
            answer = chat.transcript.toPlainText()
            self.assertIn("Verified cleanup list. First impact explanation.", answer)
            self.assertIn("AI explanations stopped", answer)
            self.assertTrue(chat.cleanup_progress.isHidden())
            self.assertTrue(chat.send.isEnabled())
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
