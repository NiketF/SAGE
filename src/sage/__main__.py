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


def _log(message: str) -> Path | None:
    try:
        with STARTUP_LOG.open("a", encoding="utf-8") as stream:
            timestamp = datetime.now().isoformat(timespec="seconds")
            stream.write(f"[{timestamp}] {message}\n")
        return STARTUP_LOG
    except OSError:
        return None


def _show_fatal_error(message: str) -> None:
    _log(message)
    try:
        import ctypes

        if ctypes.windll.user32.MessageBoxW(None, message, "SAGE could not start", 0x10):
            return
    except (AttributeError, OSError):
        pass
    if sys.stderr is not None:
        print(message, file=sys.stderr)


def _startup_error(message: str) -> int:
    _show_fatal_error(message)
    return 1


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
                    return _startup_error('Choose auto, python or c for --mft-parser, or run SAGE without that option.')
                os.environ['SAGE_MFT_PARSER'] = choice
            if option.startswith('--mft-read-ahead='):
                choice = option.split('=', 1)[1]
                if choice not in {'auto', 'on', 'off'}:
                    return _startup_error('Choose auto, on or off for --mft-read-ahead, or run SAGE without that option.')
                os.environ['SAGE_MFT_READ_AHEAD'] = choice
        _log(
            f"start pid={os.getpid()} cwd={os.getcwd()!r} "
            f"executable={sys.executable!r} argv={sys.argv!r} admin={is_admin()} "
            f"scan_timings={os.environ.get('SAGE_SCAN_TIMINGS') == '1'}"
        )
        if os.name != "nt":
            return _startup_error("SAGE runs on Windows and scans NTFS drives. Open it on a Windows PC.")
        if find_spec("PySide6") is None:
            return _startup_error(
                "The files SAGE needs to open its window are missing. "
                "If you cloned the source, run run_sage.cmd from the SAGE folder to set it up. "
                "If you installed a packaged copy, try reinstalling it."
            )
        if not is_admin():
            _log("requesting UAC elevation")
            if relaunch_as_admin():
                _log("elevated child launched; ending unelevated parent")
                return 0
            return _startup_error(
                "SAGE did not get administrator access.\n\n"
                "Windows requires this permission for SAGE to read the drive's file records "
                "and show what is using space. No scan was started.\n\n"
                "To try again, reopen SAGE and select Yes when Windows asks. "
                "If you cannot approve the prompt, ask the person who manages this PC."
            )

        _log("elevated process importing UI")
        from .ui.qt_application import run

        return run()
    except Exception:
        log_path = _log(traceback.format_exc())
        help_text = (
            f" If it still fails, the technical details are in {log_path.name} in the SAGE folder."
            if log_path else " If it still fails, report how you started SAGE."
        )
        return _startup_error("SAGE ran into an unexpected problem. Close it and try opening it again." + help_text)


if __name__ == "__main__":
    raise SystemExit(main())
