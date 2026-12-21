"""Startup failures tell users what to do without displaying code."""
import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from sage import __main__ as startup


class StartupMessageTests(unittest.TestCase):
    def test_denied_administrator_prompt_explains_scan_requirement(self):
        with patch.object(startup.os, "name", "nt"), patch.object(startup, "_log"), \
             patch.object(startup, "is_admin", return_value=False), \
             patch.object(startup, "find_spec", return_value=object()), \
             patch.object(startup, "relaunch_as_admin", return_value=False), \
             patch.object(startup, "_show_fatal_error") as shown, patch("sys.argv", ["run_sage.py"]):
            self.assertEqual(startup.main(), 1)
        shown.assert_called_once()
        message = shown.call_args.args[0]
        self.assertIn("did not get administrator access", message)
        self.assertIn("show what is using space", message)
        self.assertIn("No scan was started", message)
        self.assertIn("select Yes", message)
        self.assertNotIn("Traceback", message)

    def test_missing_qt_explains_setup(self):
        with patch.object(startup.os, "name", "nt"), patch.object(startup, "_log"), \
             patch.object(startup, "is_admin", return_value=False), \
             patch.object(startup, "find_spec", return_value=None), \
             patch.object(startup, "relaunch_as_admin") as elevate, \
             patch.object(startup, "_show_fatal_error") as shown, patch("sys.argv", ["run_sage.py"]):
            self.assertEqual(startup.main(), 1)
        elevate.assert_not_called()
        self.assertIn("run_sage.cmd", shown.call_args.args[0])
        self.assertNotIn("Traceback", shown.call_args.args[0])

    def test_unexpected_failure_writes_traceback_only_to_log(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "sage-startup.log"
            with patch.object(startup.os, "name", "nt"), patch.object(startup, "STARTUP_LOG", log), \
                 patch.object(startup, "is_admin", side_effect=RuntimeError("internal detail")), \
                 patch.object(startup, "_show_fatal_error") as shown, patch("sys.argv", ["run_sage.py"]):
                self.assertEqual(startup.main(), 1)
            diagnostic = log.read_text(encoding="utf-8")
        self.assertIn("Traceback", diagnostic)
        self.assertIn("internal detail", diagnostic)
        self.assertIn("sage-startup.log", shown.call_args.args[0])
        self.assertNotIn("Traceback", shown.call_args.args[0])
        self.assertNotIn("internal detail", shown.call_args.args[0])


class SetupMessageTests(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "launch_sage.py"
        spec = importlib.util.spec_from_file_location("launch_sage", script)
        self.launch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.launch)

    def test_package_install_failure_keeps_pip_output_in_setup_log(self):
        def bad_install(*args, **kwargs):
            self.assertIs(subprocess.STDOUT, kwargs["stderr"])
            kwargs["stdout"].write("pip diagnostic example\n")
            raise subprocess.CalledProcessError(1, "pip")

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            environment = root / ".venv"
            python = environment / "python.exe"
            environment.mkdir()
            python.touch()
            log = root / "sage-setup.log"
            (root / "pyproject.toml").write_text('[project]\nrequires-python=">=3.11"\n')
            with patch.multiple(self.launch, ROOT=root, ENV=environment, PYTHON=python, SETUP_LOG=log), \
                 patch.object(self.launch.sys, "platform", "win32"), \
                 patch.object(self.launch.platform, "machine", return_value="AMD64"), \
                 patch.object(self.launch.subprocess, "run", side_effect=bad_install), \
                 contextlib.redirect_stderr(io.StringIO()) as output:
                self.assertEqual(self.launch.main(["--check"]), 1)
            self.assertIn("pip diagnostic example", log.read_text(encoding="utf-8"))
            self.assertFalse((environment / ".sage-installed.toml").exists())
        self.assertIn("could not install its required packages", output.getvalue())
        self.assertIn("internet connection", output.getvalue())
        self.assertNotIn("pip diagnostic example", output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())
