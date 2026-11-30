"""SAGE application entry point."""

from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime
from importlib.util import find_spec
from pathlib import Path

from .platform.windows.admin import is_admin, relaunch_as_admin

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STARTUP_LOG = PROJECT_ROOT / "sage-startup.log"


def _log(message: str) -> None:
    try:
        with STARTUP_LOG.open("a", encoding="utf-8") as stream:
            timestamp = datetime.now().isoformat(timespec="seconds")
            stream.write(f"[{timestamp}] {message}\n")
    except OSError:
        pass


def _show_fatal_error(message: str) -> None:
    _log(message)
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None,
            message,
            "SAGE startup error",
            0x10,
        )
    except Exception:
        pass


def main() -> int:
    try:
        # Command-line options survive UAC; environment overrides may not.
        if '--scan-timings' in sys.argv[1:]:
            os.environ['SAGE_SCAN_TIMINGS'] = '1'
        if '--ai-timings' in sys.argv[1:]:
            os.environ['SAGE_AI_TIMINGS'] = '1'
        for option in sys.argv[1:]:
            if option.startswith('--mft-parser='):
                choice = option.split('=', 1)[1]
                if choice not in {'auto', 'python', 'c'}:
                    raise ValueError('--mft-parser must be auto, python or c.')
                os.environ['SAGE_MFT_PARSER'] = choice
            if option.startswith('--mft-read-ahead='):
                choice = option.split('=', 1)[1]
                if choice not in {'auto', 'on', 'off'}:
                    raise ValueError('--mft-read-ahead must be auto, on or off.')
                os.environ['SAGE_MFT_READ_AHEAD'] = choice
        _log(
            f"start pid={os.getpid()} cwd={os.getcwd()!r} "
            f"executable={sys.executable!r} argv={sys.argv!r} admin={is_admin()} "
            f"scan_timings={os.environ.get('SAGE_SCAN_TIMINGS') == '1'}"
        )
        if os.name != "nt":
            raise RuntimeError("SAGE is a Windows-only NTFS application.")
        if find_spec("PySide6") is None:
            raise RuntimeError("The Qt runtime is required. Run python -m pip install . from the SAGE source folder.")
        if not is_admin():
            _log("requesting UAC elevation")
            if relaunch_as_admin():
                _log("elevated child launched; ending unelevated parent")
                return 0
            raise RuntimeError("Administrator access is required to read NTFS MFT data.")

        _log("elevated process importing UI")
        from .ui.qt_application import run

        return run()
    except Exception:
        details = traceback.format_exc()
        _show_fatal_error(details)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
