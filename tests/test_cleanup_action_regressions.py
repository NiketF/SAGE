"""Release regression tests: cleanup recommendations never change real data."""
from unittest import TestCase
from unittest.mock import Mock, patch

from sage.services.cleanup import CleanupSuggestion
from sage.ui.application import SageController, _displayable_cleanup


class CleanupActionRegressionTest(TestCase):
    def setUp(self):
        self.controller = Mock()
        self.controller._result = object()
        self.controller._file_operation_running = False
        self.controller.tree_panel.changes.affected.return_value = False

    def _suggestion(self, action="delete"):
        return CleanupSuggestion(
            r"C:\Users\Test\AppData\Local\Google\Chrome\User Data\Default\Cache",
            "Example cache", "This cache can be rebuilt.", 32 * 1024 * 1024, True, action,
        )

    def test_old_delete_button_opens_explorer_without_changing_files(self):
        suggestion = self._suggestion()
        SageController._delete_suggestion(self.controller, suggestion)
        self.controller._reveal_path.assert_called_once_with(suggestion.path)
        self.controller._run_file_operation.assert_not_called()
        self.assertEqual(_displayable_cleanup(suggestion).action, "review")

    def test_uninstall_and_recycle_fallback_open_installed_apps_only(self):
        for action in ("uninstall:placeholder", "recycle_app"):
            with self.subTest(action=action):
                self.controller.reset_mock()
                SageController._delete_suggestion(self.controller, self._suggestion(action))
                self.controller._open_settings.assert_called_once_with("ms-settings:appsfeatures")
                self.controller._run_file_operation.assert_not_called()
                self.controller._conversation.uninstall_suggestions.assert_not_called()

    def test_changed_item_does_not_open_any_surface(self):
        self.controller.tree_panel.changes.affected.return_value = True
        SageController._delete_suggestion(self.controller, self._suggestion("windows_storage"))
        self.controller._messages.showinfo.assert_called_once()
        self.controller._open_settings.assert_not_called()
        self.controller._reveal_path.assert_not_called()

    def test_background_suggestions_are_published_without_ollama(self):
        conversation = self.controller._conversation
        result = self.controller._result
        self.controller._assistant_busy = False
        self.controller._scan_timings = None
        suggestion = self._suggestion()
        with patch("sage.ui.application.cleanup_report", return_value="Cleanup report") as report, \
                patch("sage.ui.application.OllamaClient") as client:
            SageController._cleanup_finished(self.controller, result, conversation, [suggestion], 0.1)
        self.controller.assistant_panel.write.assert_called_once_with("SAGE", "Cleanup report")
        display = self.controller.assistant_panel.add_cleanup_actions.call_args.args[0]
        self.assertEqual([item.action for item in display], ["review"])
        report.assert_called_once_with(result, display)
        conversation.remember_suggestions.assert_called_once_with(display)
        client.assert_not_called()
        conversation.explain_suggestions.assert_not_called()


    def test_known_c_drive_review_from_worker_to_real_qt_actions(self):
        from contextlib import ExitStack
        from os import name as os_name

        if os_name != "nt":
            self.skipTest("The cleanup policy depends on the active Windows installation.")
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 is unavailable.")

        from sage.services.conversation import DriveAssistant
        from sage.ui.qt_application import QtApplication
        from test_removal_inventory import scan

        mib = 1024 * 1024
        cache = r"C:\Users\SageFixture\AppData\Local\Google\Chrome\User Data\Default\Cache"
        result = scan({
            "Users/SageFixture/AppData/Local/Google/Chrome/User Data/Default/Cache/cache.bin": 48 * mib,
            "Windows/Temp/maintenance.tmp": 31 * mib,
            "Windows/System32/protected.sys": 74 * mib,
            "Users/SageFixture/.ssh/id_ed25519": 50 * mib,
        }, drive="C:")
        with ExitStack() as setup:
            setup.enter_context(patch.dict("os.environ", {"QT_QPA_PLATFORM": "offscreen",
                                                          "SystemRoot": r"C:\Windows"}))
            app = QApplication.instance() or QApplication([])
            setup.enter_context(patch.object(SageController, "_warm_ai"))
            setup.enter_context(patch.object(QtApplication, "_load_volumes"))
            setup.enter_context(patch.object(QtApplication, "_bring_to_front"))
            setup.enter_context(patch("sage.services.tool_registry.catalog_snapshot", return_value=([], True)))
            setup.enter_context(patch("sage.services.sensitive_store.SensitiveStore", return_value=None))
            setup.enter_context(patch("sage.services.tool_registry.registered_service_images", return_value=([], True)))
            setup.enter_context(patch("sage.services.tool_registry.driver_snapshot", return_value=([], [], True)))
            window = QtApplication()
            try:
                window._result = result
                window._assistant.set_result(result)
                window._conversation = DriveAssistant(result)
                window.tree_panel.show_result(result)
                window._conversation.tools.scan_changes = window.tree_panel.changes
                window._cleanup_worker(window._generation, result, window._conversation)
                window._drain_events()
                app.processEvents()

                panel = window.assistant_panel
                transcript = panel.transcript.toPlainText()
                self.assertIn("79.0 MB of attributed allocation", transcript)
                self.assertIn(cache, transcript)
                self.assertIn("Show in Explorer", transcript)
                self.assertIn("Open Storage settings", transcript)
                for label in ("What it does:", "Why it was listed:", "Scope:", "What could change:"):
                    self.assertEqual(transcript.count(label), 2)
                self.assertIn("Keep this folder and its parent", transcript)
                self.assertIn("Windows decides which contents qualify", transcript)
                self.assertIn("This is not live deletion verification", transcript)
                self.assertNotIn("protected.sys", transcript)
                self.assertNotIn("id_ed25519", transcript)
                self.assertNotIn("Permanently clear", transcript)
                with patch.object(window, "_reveal_path") as reveal, \
                        patch.object(window, "_open_settings") as settings, \
                        patch.object(window, "_run_file_operation") as mutation:
                    for key in list(panel._chat_actions):
                        panel._activate_chat_action(QUrl(key))
                    reveal.assert_called_once_with(cache)
                    settings.assert_called_once_with("ms-settings:storagesense")
                    mutation.assert_not_called()
            finally:
                window.close()
                app.processEvents()
