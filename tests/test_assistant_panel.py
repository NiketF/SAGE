import threading
import tkinter as tk
import queue
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from sage.ui.assistant_panel import AssistantPanel
from sage.ui.markdown import markdown_spans
from sage.ui.application import SageApplication


class MarkdownTests(unittest.TestCase):
    def test_bold_code_bullets_and_windows_paths(self):
        spans = markdown_spans("**Total Size:** **354 MB**\n* Folder: `F:\\Git`\n")
        text = "".join(value for value, _tags in spans)
        self.assertEqual(text, "Total Size: 354 MB\n• Folder: F:\\Git\n")
        self.assertIn(("354 MB", ("bold",)), spans)
        self.assertIn(("F:\\Git", ("code",)), spans)

    def test_partial_bold_does_not_expose_delimiters(self):
        self.assertEqual(markdown_spans("**Total", partial=True), [("Total", ("bold",))])
        self.assertEqual(markdown_spans("**Total"), [("Total", ("bold",))])


class AssistantPanelTests(unittest.TestCase):
    def test_replacement_resets_only_current_reply_and_keeps_generation_active(self):
        self.panel.begin_reply()
        self.panel.append_reply('Rejected generation.')
        self.panel._render_reply()
        self.panel.reset_reply()
        self.assertNotIn('Rejected generation',self.panel.transcript.get('1.0','end'))
        self.assertTrue(self.panel._busy)
        self.assertIsNotNone(self.panel._reply_mark)
        self.panel.append_reply('Complete replacement.')
        self.panel.finish_reply('Complete replacement.')
        self.assertEqual(self.panel.transcript.get('1.0','end').count('Complete replacement.'),1)

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.asked = []
        self.panel = AssistantPanel(self.root, lambda question, quote: self.asked.append((question, quote)))

    def tearDown(self):
        if hasattr(self, "root"):
            self.root.destroy()

    def test_stream_formatting_preserves_other_scan_messages(self):
        self.panel.begin_reply()
        self.assertEqual(str(self.panel.ask_button["state"]), "disabled")
        self.panel.set_status("Writing the answer…")
        self.assertIn("Writing the answer", self.panel.transcript.get("1.0", "end-1c"))
        self.panel.append_reply("**Total")
        self.panel.after_cancel(self.panel._render_job)
        self.panel._render_reply()
        self.panel.write("SAGE", "Size analysis complete.")
        self.panel.append_reply(" Size:** **354 MB** in `F:\\Git`.")
        self.panel.finish_reply("**Total Size:** **354 MB** in `F:\\Git`.")
        text = self.panel.transcript.get("1.0", "end-1c")
        self.assertIn("Total Size: 354 MB in F:\\Git.", text)
        self.assertIn("Size analysis complete.", text)
        self.assertNotIn("Writing the answer", text)
        self.assertNotIn("**", text)
        self.assertTrue(self.panel.transcript.tag_ranges("bold"))
        self.assertEqual(str(self.panel.ask_button["state"]), "normal")
        self.assertFalse(self.panel._busy)

    def test_cleanup_rows_have_working_delete_buttons(self):
        from sage.services.cleanup import CleanupSuggestion
        item = CleanupSuggestion("C:\\Windows\\Temp", "Windows temporary files", "Leftovers.", 2 * 1024**3)
        clicked = []
        self.panel.add_cleanup_actions([item], clicked.append)
        text = self.panel.transcript.get("1.0", "end-1c")
        self.assertIn("2.0 GB  C:\\Windows\\Temp", text)
        buttons = [self.panel.transcript.nametowidget(name) for name in self.panel.transcript.window_names()]
        self.assertEqual(buttons[0]["text"], "Delete contents permanently")
        buttons[0].invoke()
        self.assertEqual(clicked, [item])

    def test_uninstall_action_button(self):
        from sage.services.cleanup import CleanupSuggestion
        item = CleanupSuggestion("C:\\Program Files\\App", "Test App", "Installed application.", 500 * 1024**2, action="uninstall:uninstall.exe")
        clicked = []
        self.panel.add_cleanup_actions([item], clicked.append)
        buttons = [self.panel.transcript.nametowidget(name) for name in self.panel.transcript.window_names()]
        self.assertEqual(buttons[0]["text"], "Uninstall app")
        buttons[0].invoke()
        self.assertEqual(clicked, [item])

    def test_selected_chat_text_is_sent_with_the_next_question(self):
        self.panel.write("SAGE", "C:\\Windows\\Temp holds 2 GB.")
        start = self.panel.transcript.search("C:\\Windows\\Temp", "1.0")
        self.panel.transcript.tag_add("sel", start, f"{start} lineend")
        self.panel._capture_selection()
        self.panel.question.insert("1.0", "is this safe?")
        self.panel._submit()
        self.assertEqual(self.asked, [("is this safe?", "C:\\Windows\\Temp holds 2 GB.")])
        self.assertEqual(self.panel._quote, "")

    def test_long_selection_keeps_clear_button_inside_the_bar(self):
        self.root.geometry("420x500")
        self.panel.pack(fill="both", expand=True)
        self.panel.write("SAGE", "C:\\Users\\HP\\AppData\\Local\\Packages " * 20)
        self.panel.transcript.tag_add("sel", "1.0", "end-1c")
        self.panel._capture_selection()
        self.root.update_idletasks()
        bar = self.panel.quote_bar
        button = next(child for child in bar.winfo_children() if isinstance(child, tk.ttk.Button))
        self.assertLess(bar.winfo_reqwidth(), 420)
        button.invoke()
        self.assertEqual(self.panel._quote, "")


class AssistantEventTests(unittest.TestCase):
    def test_old_answer_cannot_replace_current_request(self):
        events = queue.SimpleQueue()
        events.put(("assistant_token", 3, 10, "old text"))
        events.put(("assistant_answer", 3, 10, "old answer"))
        events.put(("assistant_token", 3, 11, "current text"))
        events.put(("assistant_answer", 3, 11, "current answer", [], [], r"E:\ProgramData", None))
        panel = Mock()
        app = SimpleNamespace(_events=events, _generation=3, _assistant_request_id=11, _assistant_busy=True, assistant_panel=panel, _conversation=SimpleNamespace(_reply_cancelled=threading.Event(),active_target=None,reply_actions=[]), winfo_exists=lambda: False)
        SageApplication._drain_events(app)
        panel.set_selected_item.assert_not_called()
        panel.append_reply.assert_called_once_with("current text")
        panel.finish_reply.assert_called_once_with("current answer")
        panel.set_reply_context.assert_called_once_with(None,[])
        self.assertFalse(app._assistant_busy)


if __name__ == "__main__":
    unittest.main()
