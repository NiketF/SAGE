"""Download the local AI runtime when a person asks for it.

The chat model and the embedding model come from the modules that already use
them. The Windows installer is Ollama's published download, and SAGE runs it
only after Windows reports a valid signature from Ollama Inc.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from .local_ai import MODEL_NAME, OLLAMA_CHAT_URL

SETUP_URL = "https://ollama.com/download/OllamaSetup.exe"
SIGNER_MARK = "O=Ollama Inc."
SILENT_ARGS = ("/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES")
DOWNLOAD_STATUS = "Unavailable right now. Click here to download the local AI."
OFFER_TITLE = "Local AI"
OFFER_TEXT = (
    "Chat, explanations, and similarity search need the local AI on this computer. "
    "Scanning the drive works without it.\n\n"
    "Download installs Ollama and the models SAGE is configured to use. "
    "The models stay on this computer."
)


def required_models() -> tuple[str, ...]:
    from .semantic_search import MODEL

    return (MODEL_NAME, MODEL)


def sage_directory() -> Path:
    root = os.environ.get("LOCALAPPDATA") or str(Path.home())
    path = Path(root) / "SAGE"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _reminder_path() -> Path:
    return sage_directory() / "ai-reminder.json"


def _local_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now().astimezone()
    if now.tzinfo is None:
        return now.astimezone()
    return now.astimezone()


def _read_reminder() -> datetime | None:
    try:
        payload = json.loads(_reminder_path().read_text(encoding="utf-8"))
        text = payload.get("remind_after")
        if not isinstance(text, str) or not text:
            return None
        parsed = datetime.fromisoformat(text)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None
    return _local_now(parsed)


def _write_reminder(moment: datetime) -> None:
    _reminder_path().write_text(
        json.dumps({"remind_after": _local_now(moment).isoformat(timespec="seconds")}, indent=2),
        encoding="utf-8",
    )


def prompt_due(now: datetime | None = None) -> bool:
    """True when a startup reminder is allowed."""
    until = _read_reminder()
    if until is None:
        return True
    return _local_now(now) >= until


def ignore_for_today(now: datetime | None = None) -> datetime:
    """Hide the reminder until the next local midnight."""
    current = _local_now(now)
    midnight = current.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    _write_reminder(midnight)
    return midnight


def remind_in_days(days: int = 3, now: datetime | None = None) -> datetime:
    """Hide the reminder for a whole number of days from now."""
    if days < 1:
        raise ValueError("Reminder delay must be at least one day.")
    later = _local_now(now) + timedelta(days=days)
    _write_reminder(later)
    return later


def model_listed(names: set[str], wanted: str) -> bool:
    folded = {name.casefold() for name in names}
    key = wanted.casefold()
    return key in folded or f"{key}:latest" in folded


def ollama_executable() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    root = os.environ.get("LOCALAPPDATA") or str(Path.home())
    candidate = Path(root) / "Programs" / "Ollama" / "ollama.exe"
    if candidate.is_file():
        return str(candidate)
    return None


def _api_origin() -> str:
    marker = "/api/"
    if marker not in OLLAMA_CHAT_URL:
        raise RuntimeError("The local AI address is not an Ollama API address.")
    return OLLAMA_CHAT_URL.split(marker, 1)[0]


def installed_model_names() -> set[str] | None:
    """Names reported by the local runtime, or None when it is not answering."""
    request = urllib.request.Request(_api_origin() + "/api/tags", method="GET")
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=2) as response:
            payload = json.loads(response.read(1_000_000))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TypeError, ValueError):
        return None
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return None
    return {str(item.get("name")) for item in models if isinstance(item, dict) and item.get("name")}


def setup_required() -> bool:
    """True when the runtime or one of the configured models is missing."""
    if ollama_executable() is None:
        return True
    names = installed_model_names()
    if names is None:
        return False
    return any(not model_listed(names, model) for model in required_models())


def _hidden() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def verify_installer(path: str) -> None:
    """Refuse to run an installer Windows does not show as signed by Ollama Inc."""
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$signature = Get-AuthenticodeSignature -LiteralPath $env:SAGE_INSTALLER_PATH; "
            "Write-Output $signature.Status; "
            "if ($signature.SignerCertificate) { Write-Output $signature.SignerCertificate.Subject }",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "SAGE_INSTALLER_PATH": path},
        creationflags=_hidden(),
        timeout=60,
        check=False,
    )
    lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
    status = lines[0] if lines else ""
    subject = lines[1] if len(lines) > 1 else ""
    if completed.returncode != 0 or status != "Valid" or SIGNER_MARK not in subject:
        raise RuntimeError("The downloaded installer is not signed by Ollama Inc. SAGE did not run it.")


def _download(url: str, destination: Path, on_progress: Callable[[str], None]) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "SAGE"})
    try:
        response = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=120)
    except (OSError, urllib.error.URLError) as exc:
        raise RuntimeError(f"Could not download the local AI installer. {exc}") from exc
    with response:
        total = int(response.headers.get("Content-Length") or 0)
        destination.parent.mkdir(parents=True, exist_ok=True)
        received = 0
        with destination.open("wb") as handle:
            while True:
                block = response.read(1024 * 256)
                if not block:
                    break
                handle.write(block)
                received += len(block)
                if total:
                    on_progress(f"Downloading the local AI installer… {received * 100 // total}%")
                else:
                    on_progress(f"Downloading the local AI installer… {received // (1024 * 1024)} MB")


def _port_open() -> bool:
    parsed = urllib.parse.urlparse(_api_origin())
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 11434), timeout=0.5):
            return True
    except OSError:
        return False


def _wait_for_runtime(executable: str, on_progress: Callable[[str], None]) -> None:
    if _port_open():
        return
    on_progress("Starting the local AI…")
    subprocess.Popen(
        [executable, "serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_hidden(),
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _port_open():
            return
        time.sleep(0.4)
    raise RuntimeError("The local AI installed, but it did not start. Open Ollama, then click download again.")


def _pull(executable: str, model: str, on_progress: Callable[[str], None]) -> None:
    on_progress(f"Downloading {model}…")
    process = subprocess.Popen(
        [executable, "pull", model],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_hidden(),
    )
    assert process.stdout is not None
    last = ""
    for line in process.stdout:
        text = " ".join(line.split())
        if text and text != last:
            last = text
            on_progress(f"Downloading {model}… {text[-140:]}")
    code = process.wait()
    if code != 0:
        raise RuntimeError(f"Downloading {model} stopped before it finished.")


def install_local_ai(on_progress: Callable[[str], None]) -> None:
    """Install a missing runtime, then download each configured model."""
    executable = ollama_executable()
    if executable is None:
        on_progress("Downloading the local AI installer…")
        destination = sage_directory() / "OllamaSetup.exe"
        _download(SETUP_URL, destination, on_progress)
        on_progress("Checking the installer signature…")
        verify_installer(str(destination))
        on_progress("Installing the local AI…")
        completed = subprocess.run(
            [str(destination), *SILENT_ARGS],
            stdin=subprocess.DEVNULL,
            creationflags=_hidden(),
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"The local AI installer stopped with code {completed.returncode}.")
        executable = ollama_executable()
        if executable is None:
            raise RuntimeError("The installer finished, but the local AI command was not found.")
    _wait_for_runtime(executable, on_progress)
    for model in required_models():
        names = installed_model_names() or set()
        if model_listed(names, model):
            on_progress(f"{model} is already downloaded.")
            continue
        _pull(executable, model, on_progress)
    on_progress("Local AI is ready.")
