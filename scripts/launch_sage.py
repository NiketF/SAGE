"""Prepare the checkout's private environment, then launch the existing app."""
from pathlib import Path
import platform
import subprocess
import sys
import traceback
import venv


ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".venv"
PYTHON = ENV / "Scripts" / "python.exe"
SETUP_LOG = ROOT / "sage-setup.log"


def fail(message):
    try:
        with SETUP_LOG.open("a", encoding="utf-8") as log:
            log.write(traceback.format_exc())
        if SETUP_LOG.is_file():
            message += f" Technical details: {SETUP_LOG.name} in the SAGE folder."
    except OSError:
        pass
    print(message, file=sys.stderr)
    return 1


def main(args):
    if sys.platform != "win32" or platform.machine().upper() != "AMD64" or sys.maxsize <= 2**32:
        print("SAGE needs x64 Windows and a 64-bit x64 Python interpreter.", file=sys.stderr)
        return 1

    try:
        import tomllib
    except ImportError:
        print("This Python is too old for SAGE. See requires-python in pyproject.toml.", file=sys.stderr)
        return 1

    stage = "SAGE could not read its setup files. Open the launcher from a complete SAGE checkout."
    try:
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        requirement = tomllib.loads(project)["project"]["requires-python"]
        stamp = ENV / ".sage-installed.toml"
        stage = ("SAGE could not prepare its private Python environment. "
                 "Make sure you can write to the SAGE folder and have free disk space. "
                 "If your Python was moved or removed, rename .venv and try again.")
        if not PYTHON.is_file():
            print(f"Creating .venv with Python {platform.python_version()}...", flush=True)
            venv.EnvBuilder(with_pip=True).create(ENV)
        if not stamp.is_file() or stamp.read_text(encoding="utf-8") != project:
            print(f"Installing SAGE dependencies into .venv (Python {requirement})...", flush=True)
            stage = ("SAGE could not install its required packages. Check your internet connection "
                     f"and use an x64 Python with compatible Windows packages (Python {requirement}). "
                     "Then run run_sage.cmd again.")
            with SETUP_LOG.open("w", encoding="utf-8") as log:
                subprocess.run([str(PYTHON), "-I", "-m", "pip", "--disable-pip-version-check",
                                "install", "--only-binary=:all:", "."],
                               cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=True)
            stage = "SAGE could not save its setup status. Check that you can write to the SAGE folder."
            stamp.write_text(project, encoding="utf-8")
        stage = ("SAGE could not start using the Python in .venv. If Python was moved or removed, "
                 "rename .venv and run run_sage.cmd again.")
        if args == ["--check"]:
            stage = ("SAGE could not load the required packages. Close SAGE, rename .venv, "
                     "and run run_sage.cmd --check again.")
            check = subprocess.run([str(PYTHON), "-I", "-B", "-c",
                                    "import sys, sqlite_vec, tokenizers; from PySide6 import QtWidgets; "
                                    "print('SAGE dependencies OK on Python', sys.version.split()[0])"],
                                   cwd=ROOT, capture_output=True, text=True)
            if check.returncode:
                raise RuntimeError(check.stderr or check.stdout or f"Python check returned {check.returncode}")
            print(check.stdout.strip())
            return 0
        return subprocess.call([str(PYTHON), "-I", "-B", str(ROOT / "run_sage.py"), *args], cwd=ROOT)
    except (OSError, subprocess.CalledProcessError, RuntimeError, ValueError, KeyError):
        return fail(stage)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
