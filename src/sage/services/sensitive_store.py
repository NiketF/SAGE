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
                (self.key(display), display, name, reason, source, owner, attributes, win_error,
                 json.dumps(metadata or {}, ensure_ascii=False), int(time.time())),
            )

    def forget(self, path: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM sensitive_items WHERE path_key=?", (self.key(path),))

    def get(self, path: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sensitive_items WHERE path_key=?", (self.key(path),)).fetchone()
        return dict(row) if row else None

    def within(self, scope: str, limit: int = 20) -> list[dict]:
        key = self.key(scope).rstrip("\\")
        prefix = key + "\\"
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM sensitive_items
                WHERE path_key=? OR path_key LIKE ? ESCAPE '\\'
                ORDER BY length(path_key) ASC
                LIMIT ?
                """,
                (key, prefix.replace("\\", "\\\\") + "%", limit),
            ).fetchall()
        return [dict(row) for row in rows]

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
