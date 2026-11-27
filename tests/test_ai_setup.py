"""Reminder timing and local-AI presence checks. No installer is downloaded."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from sage.services import ai_setup
from sage.services.local_ai import MODEL_NAME


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict("os.environ", {"LOCALAPPDATA": self.tmp.name})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self.tmp.cleanup()

    def test_a_new_install_may_ask_immediately(self):
        self.assertTrue(ai_setup.prompt_due())

    def test_ignore_for_today_lasts_until_the_next_local_midnight(self):
        moment = datetime(2026, 11, 27, 15, 41, tzinfo=timezone.utc)
        until = ai_setup.ignore_for_today(moment)
        local = moment.astimezone()
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        self.assertEqual(until, midnight)
        self.assertFalse(ai_setup.prompt_due(midnight - timedelta(minutes=1)))
        self.assertTrue(ai_setup.prompt_due(midnight))

    def test_remind_in_three_days_is_three_days_later(self):
        moment = datetime(2026, 11, 27, 15, 41, tzinfo=timezone.utc)
        until = ai_setup.remind_in_days(3, moment)
        self.assertEqual(until, moment + timedelta(days=3))
        self.assertFalse(ai_setup.prompt_due(moment + timedelta(days=2)))
        self.assertTrue(ai_setup.prompt_due(until))

    def test_a_broken_reminder_file_asks_again(self):
        path = Path(self.tmp.name) / "SAGE" / "ai-reminder.json"
        path.parent.mkdir(parents=True)
        path.write_text("{", encoding="utf-8")
        self.assertTrue(ai_setup.prompt_due())


class PresenceTests(unittest.TestCase):
    def test_model_names_match_the_configured_model_and_its_latest_alias(self):
        names = {MODEL_NAME, "other:7b"}
        self.assertTrue(ai_setup.model_listed(names, MODEL_NAME))
        self.assertTrue(ai_setup.model_listed({f"{MODEL_NAME}:latest"}, MODEL_NAME))
        self.assertFalse(ai_setup.model_listed({"other:7b"}, MODEL_NAME))

    def test_missing_runtime_requires_setup(self):
        with patch.object(ai_setup, "ollama_executable", return_value=None):
            self.assertTrue(ai_setup.setup_required())

    def test_a_runtime_without_a_configured_model_requires_setup(self):
        with patch.object(ai_setup, "ollama_executable", return_value=r"C:\Ollama\ollama.exe"), \
             patch.object(ai_setup, "installed_model_names", return_value={"other:7b"}):
            self.assertTrue(ai_setup.setup_required())

    def test_both_configured_models_do_not_require_setup(self):
        with patch.object(ai_setup, "ollama_executable", return_value=r"C:\Ollama\ollama.exe"), \
             patch.object(ai_setup, "installed_model_names", return_value=set(ai_setup.required_models())):
            self.assertFalse(ai_setup.setup_required())

    def test_an_unreachable_runtime_is_not_treated_as_a_missing_install(self):
        with patch.object(ai_setup, "ollama_executable", return_value=r"C:\Ollama\ollama.exe"), \
             patch.object(ai_setup, "installed_model_names", return_value=None):
            self.assertFalse(ai_setup.setup_required())

    def test_the_installer_address_is_ollamas_windows_download(self):
        self.assertEqual(ai_setup.SETUP_URL, "https://ollama.com/download/OllamaSetup.exe")


if __name__ == "__main__":
    unittest.main()
