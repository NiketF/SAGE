"""Separate record of items Windows did not allow SAGE to delete.

This is not the scan index. A row stores the path, file name, and the Windows
metadata that explained the refusal. A later review can re-check a row; a
recorded parent does not by itself condemn every child.
"""

from __future__ import annotations

import json
import ntpath
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from ..platform.windows.volume_identity import volume_guid, volume_mount_point

_VOLUME_KEY = "volume-guid:"
_UNKNOWN_KEY = "unverified-volume:"


class VolumeIdentityMismatch(OSError):
    """The current mount cannot be matched to the retained scan."""


def _drive(path):
    drive, _ = ntpath.splitdrive(ntpath.normpath(path))
    if len(drive) == 2 and drive[0].isascii() and drive[0].isalpha() and drive[1] == ":":
        return drive.upper()
    return None


def _rows(conn, key_prefixes=()):
    # The refusal catalog is small. Do not interpret path characters as SQL
    # wildcards, and leave the persistent table and its old keys untouched.
    cursor = conn.execute(
        "SELECT * FROM sensitive_items"
        + (" WHERE " + " OR ".join("substr(path_key, 1, ?) = ?" for _ in key_prefixes) if key_prefixes else ""),
        tuple(value for prefix in key_prefixes for value in (len(prefix), prefix)),
    )
    keys = [column[0] for column in cursor.description]
    for row in cursor:
        yield dict(zip(keys, row))


def _render_row(row, drive, guid):
    key = row["path_key"]
    if key.startswith(_VOLUME_KEY):
        _, tail = ntpath.splitdrive(row["path"])
        row["path"] = drive + tail
        row["identity_status"] = "volume_guid"
    elif key.startswith(_UNKNOWN_KEY):
        row["identity_status"] = "unverified_volume"
    else:
        row["identity_status"] = "unbound_legacy" if guid else "legacy_path"
    return row


def catalog_rows(conn, current_drive=None, *, scan_guid=None):
    """Read using a caller-owned SQLite connection; never update the catalog.

    Only a GUID match binds a record to a current Windows volume. Legacy rows
    on the same letter remain visible with provenance, not as volume proof.
    """
    drive = _drive(current_drive) if current_drive else None
    guid = volume_guid(drive + "\\") if drive else None
    if scan_guid and (not guid or guid.casefold() != scan_guid.casefold()):
        raise VolumeIdentityMismatch("The scanned volume no longer matches this drive letter. Scan it again.")
    prefix = _VOLUME_KEY + guid.casefold() if guid else None
    legacy = drive.casefold() + "\\" if drive else ""
    prefixes = tuple(filter(None, (prefix, legacy, _UNKNOWN_KEY + legacy))) if drive else ()
    return [_render_row(row, drive, guid) for row in _rows(conn, prefixes)
            if not row["path_key"].startswith(_VOLUME_KEY) or prefix and row["path_key"].startswith(prefix)]


def default_path() -> str:
    root = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".sage")
    path = Path(root) / "SAGE" / "sensitive.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


class SensitiveStore:
    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path or default_path()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=0.5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sensitive_items (
                path_key TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                name TEXT NOT NULL,
                reason TEXT NOT NULL,
                source TEXT NOT NULL,
                owner TEXT,
                attributes INTEGER,
                win_error INTEGER,
                metadata_json TEXT,
                recorded_at INTEGER NOT NULL
            )
            """
        )
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def key(path: str) -> str:
        return ntpath.normcase(ntpath.normpath(path))

    def _identity_key(self, path):
        key = self.key(path)
        drive = _drive(path)
        if drive and ntpath.isabs(path):
            root = drive + "\\"
            mount = volume_mount_point(path)
            guid = volume_guid(root) if mount and self.key(mount) == self.key(root) else None
            if guid:
                return _VOLUME_KEY + guid.casefold() + ntpath.splitdrive(key)[1].lstrip("\\")
        # A new failed Windows lookup must not look like a legacy path-based
        # restriction; another volume may be using this letter next time.
        if os.name == "nt":
            return _UNKNOWN_KEY + key
        return key

    def record(self, path: str, *, reason: str, source: str, owner: str | None = None,
               attributes: int | None = None, win_error: int | None = None, metadata: dict | None = None) -> None:
        display = ntpath.normpath(path)
        if not ntpath.splitdrive(display)[1].strip("\\/"):
            return  # A drive root must never mark the whole volume sensitive.
        name = ntpath.basename(display) or display
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sensitive_items(path_key, path, name, reason, source, owner, attributes, win_error, metadata_json, recorded_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path_key) DO UPDATE SET
                    path=excluded.path, name=excluded.name, reason=excluded.reason, source=excluded.source,
                    owner=excluded.owner, attributes=excluded.attributes, win_error=excluded.win_error,
                    metadata_json=excluded.metadata_json, recorded_at=excluded.recorded_at
                """,
                (self._identity_key(display), display, name, reason, source, owner, attributes, win_error,
                 json.dumps(metadata or {}, ensure_ascii=False), int(time.time())),
            )

    def forget(self, path: str) -> None:
        key = self._identity_key(path)
        if key.startswith(_UNKNOWN_KEY):
            return  # An unresolved mount cannot clear a prior restriction.
        with self._connect() as conn:
            conn.execute("DELETE FROM sensitive_items WHERE path_key=?", (key,))

    def get(self, path: str) -> dict | None:
        key = self._identity_key(path)
        drive = _drive(path)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sensitive_items WHERE path_key=?", (key,)).fetchone()
            if row is not None:
                return _render_row(dict(row), drive, key.startswith(_VOLUME_KEY))
            row = conn.execute("SELECT * FROM sensitive_items WHERE path_key=?", (self.key(path),)).fetchone()
        if row is not None:
            return _render_row(dict(row), drive, key.startswith(_VOLUME_KEY))
        return None

    def within(self, scope: str, limit: int = 20) -> list[dict]:
        key = self.key(scope).rstrip("\\")
        prefix = key + "\\"
        with self._connect() as conn:
            rows = catalog_rows(conn, _drive(scope))
        matching = [row for row in rows if self.key(row["path"]) == key or self.key(row["path"]).startswith(prefix)]
        return sorted(matching, key=lambda row: len(row["path"]))[:limit]

    def record_rejections(self, rejected: list[tuple[str, int | None]], *, limit: int = 200) -> None:
        for path, win_error in rejected[:limit]:
            source, reason = _rejection(win_error)
            self.record(path, reason=reason, source=source, win_error=win_error, metadata={"observed": "delete_attempt"})


def _rejection(win_error: int | None) -> tuple[str, str]:
    if win_error in {32, 33}:
        return "sharing", "Windows reported this item in use, so the delete was skipped."
    if win_error == 5:
        return "access_denied", "Windows denied delete access to this item."
    return "delete_rejected", "Windows did not allow this item to be deleted."
