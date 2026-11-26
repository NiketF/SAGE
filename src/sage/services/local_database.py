"""Persistent local SQLite index for conversational retrieval."""

from __future__ import annotations

import json
import mimetypes
from functools import lru_cache
import ntpath
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from ..models import ScanResult
from .retrieval import assess_path, ScanEvidence

_APPROVED_TEXT_EXTENSIONS = {
    ".txt", ".md", ".py", ".js", ".ts", ".json", ".yaml", ".yml", ".toml", ".xml", ".html", ".csv", ".log"
}
_SENSITIVE_SEGMENTS = {"appdata", "credentials", "secrets", "private", "token", "tokens", "password", "passwords", ".ssh", ".aws", ".azure"}


@lru_cache(maxsize=64)
def mime_extensions(media_type):
    """Resolve registered types, with family fallbacks for common unregistered formats."""
    if not mimetypes.inited: mimetypes.init()
    family, subtype = media_type.casefold().split('/', 1)
    suffixes={ext.casefold() for mapping in (mimetypes.types_map, mimetypes.common_types)
                         for ext, value in mapping.items()
                         if value.casefold().split('/')[0] == family and
                         (subtype == '*' or value.casefold() == media_type.casefold())}
    if subtype=='*':
        # Format data only: Windows MIME registrations vary between machines.
        suffixes.update({'image':'.heic .heif .cr2 .cr3 .nef .nrw .arw .sr2 .srf .dng .orf .raf .rw2 .pef .x3f .raw .avif',
                         'audio':'.amr .awb .ape .caf .alac .m4a .flac .opus .ogg',
                         'video':'.mts .m2ts .vob .flv .mkv .mov .mp4 .webm'}.get(family,'').split())
    return tuple(sorted(suffixes))


# Format taxonomy, not a language/intent router. Explicit extensions remain open-ended.
FILE_CATEGORIES = {
    'word_documents': '.doc .docx .docm .dot .dotx .dotm',
    'powerpoint': '.ppt .pptx .pptm .pps .ppsx .ppsm .pot .potx .potm',
    'presentations': '.ppt .pptx .pptm .pps .ppsx .ppsm .pot .potx .potm .odp .otp .key',
    'spreadsheets': '.xls .xlsx .xlsm .xlsb .xlt .xltx .xltm .ods .ots .csv .tsv .numbers',
    'text': '.txt .rtf .md .markdown .rst .tex .log',
    'ebooks': '.epub .mobi .azw .azw3 .fb2 .djvu',
    'archives': '.zip .7z .rar .tar .gz .bz2 .xz .tgz .zst .cab .iso',
    'code': '.py .pyw .js .jsx .ts .tsx .java .c .h .cpp .hpp .cs .go .rs .rb .php .swift .kt .sh .ps1 .sql .ipynb',
    'fonts': '.ttf .otf .woff .woff2 .ttc',
    'databases': '.db .sqlite .sqlite3 .mdb .accdb .dbf',
    'executables': '.exe .msi .msix .appx .bat .cmd .com',
    'extensionless': '',
}
FILE_CATEGORIES['documents'] = ' '.join([
    '.doc .docx .docm .dot .dotx .dotm .odt .ott .pdf .xps .oxps .pages .wpd .html .htm .mht .mhtml .pub .one',
    *(FILE_CATEGORIES[key] for key in ('presentations','spreadsheets','text','ebooks'))])
for _category, _family in (('images','image/*'), ('videos','video/*'), ('audio','audio/*')):
    FILE_CATEGORIES[_category] = _family


def category_extensions(category):
    value = FILE_CATEGORIES[category]
    return mime_extensions(value) if '/' in value else tuple(value.split()) if value else ('',)


FILE_INDEXES = (
    ('idx_files_parent', 'files(parent_path)'),
    ('idx_files_parent_fold', 'files(casefold(parent_path))'),
    ('idx_files_name', 'files(name)'),
    ('idx_files_name_fold', 'files(casefold(name))'),
    ('idx_files_drive', 'files(scan_drive)'),
    ('idx_files_path_fold', 'files(casefold(path))'),
    ('idx_files_type_size', 'files(scan_drive,is_directory,extension,allocated_bytes DESC,casefold(path),path)'),
)



class DriveIndex:
    """Stores scan metadata and optional safe text excerpts for local retrieval."""

    def __init__(
        self,
        db_path: str | None = None,
        *,
        max_content_bytes: int = 128 * 1024,
        max_chunks_per_file: int = 8,
    ) -> None:
        self.db_path = db_path or self.default_path()
        self.max_content_bytes = max_content_bytes
        self.max_chunks_per_file = max_chunks_per_file
        self._ready = False
        self.include_paths=()
        self.exclude_paths=()

    @staticmethod
    def default_path() -> str:
        root = os.environ.get("LOCALAPPDATA")
        if not root:
            root = str(Path.home() / ".sage")
        path = Path(root) / "SAGE" / "index.sqlite3"
        path.parent.mkdir(parents=True, exist_ok=True)
        return str(path)

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=0.5)
        conn.row_factory = sqlite3.Row
        conn.create_function('casefold',1,lambda value:str(value or '').casefold(),deterministic=True)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def ensure_schema(self) -> None:
        if self._ready:
            return
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY,
                    parent_path TEXT,
                    name TEXT NOT NULL,
                    extension TEXT,
                    is_directory INTEGER NOT NULL,
                    logical_bytes INTEGER,
                    allocated_bytes INTEGER,
                    modified_time INTEGER,
                    scan_drive TEXT,
                    indexed_at INTEGER NOT NULL,
                    content_indexed INTEGER NOT NULL DEFAULT 0
                );


                CREATE TABLE IF NOT EXISTS content_chunks (
                    path TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    snippet TEXT NOT NULL,
                    PRIMARY KEY (path, chunk_index)
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS content_fts USING fts5(path, snippet);
                """
            )
            for name, expression in FILE_INDEXES:
                conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {expression}")
            if conn.execute('PRAGMA user_version').fetchone()[0] < 2:
                # Reuse chunk row IDs so replacing one file does not scan the FTS table.
                conn.execute('DELETE FROM content_fts')
                conn.execute('INSERT INTO content_fts(rowid,path,snippet) SELECT rowid,path,snippet FROM content_chunks')
                conn.execute('PRAGMA user_version=2')
        self._ready = True

    def record_fact(self, path, field, value, answer, *, source, scan_time=None):
        """Persist and read back a measurement without blocking the file-index writer."""
        # The index writes a scan in one transaction. A small SQLite sidecar keeps
        # queried analytics independent of that writer; the existing index is unchanged.
        path_db=Path(self.db_path)
        conn=sqlite3.connect(str(path_db.with_name(path_db.stem+'-facts'+path_db.suffix)),timeout=.5)
        try:
            with conn:
                conn.execute('CREATE TABLE IF NOT EXISTS facts (path TEXT COLLATE NOCASE, field TEXT, value_json TEXT, '
                             'answer TEXT, source TEXT, scan_time TEXT, measured_at INTEGER, PRIMARY KEY(path,field))')
                conn.execute('INSERT OR REPLACE INTO facts VALUES (?,?,?,?,?,?,?)',
                             (path,field,json.dumps(value),answer,source,scan_time,int(time.time())))
                row=conn.execute('SELECT value_json,answer,source,scan_time,measured_at FROM facts WHERE path=? AND field=?',
                                 (path,field)).fetchone()
            return {'path':path,'field':field,'value':json.loads(row[0]),'answer':row[1],
                    'source':row[2],'scan_time':row[3],'measured_at':row[4]}
        finally:conn.close()

    @staticmethod
    def _safe_for_content_index(path: str, extension: str, is_reparse: bool) -> bool:
        if is_reparse or extension not in _APPROVED_TEXT_EXTENSIONS:
            return False
        parts = {part.casefold() for part in ntpath.normpath(path).split("\\") if part}
        parts.add(ntpath.splitext(ntpath.basename(path))[0].casefold())
        return not bool(parts & _SENSITIVE_SEGMENTS)

    def _replace_content(self, conn: sqlite3.Connection, path: str, text: str) -> None:
        for row in conn.execute('SELECT rowid FROM content_chunks WHERE path=?', (path,)).fetchall():
            conn.execute('DELETE FROM content_fts WHERE rowid=?', (row[0],))
        conn.execute("DELETE FROM content_chunks WHERE path = ?", (path,))
        chunk_size = 500
        for index, start in enumerate(range(0, len(text), chunk_size)):
            if index >= self.max_chunks_per_file:
                break
            snippet = text[start : start + chunk_size].strip()
            if not snippet:
                continue
            cursor = conn.execute(
                "INSERT OR REPLACE INTO content_chunks(path, chunk_index, snippet) VALUES(?, ?, ?)",
                (path, index, snippet),
            )
            conn.execute("INSERT INTO content_fts(rowid, path, snippet) VALUES(?, ?, ?)", (cursor.lastrowid, path, snippet))

    def update_scan(self, result: ScanResult, *, index_content: bool = True, cancelled=None, progress=None,
                    include_paths: tuple = (), exclude_paths: tuple = (), content_seconds: float = 2,
                    wait_for_sizes=None, on_metadata_ready=None) -> None:
        """Publish one complete metadata revision, then collect approved excerpts."""
        self.ensure_schema()
        self.include_paths = include_paths
        self.exclude_paths = exclude_paths
        stamp = time.time_ns()
        drive = result.volume.drive.upper()
        total = len(result.records)
        pending = []
        sizes_complete = result.sizes_complete

        def check_cancelled():
            if cancelled and cancelled():
                raise InterruptedError("Index update cancelled.")

        def sizes(record):
            if record.is_directory:
                return result.directory_sizes.get(record.frn, (0, 0)) if result.sizes_complete else (None, None)
            if not record.size_ready or record.size_error:
                return None, None
            return record.logical_size, record.allocated_size

        with self._connect() as conn:
            check_cancelled()
            # Bound this writer's cache. Other SAGE queries keep the default.
            conn.execute("PRAGMA cache_size=-65536")
            conn.execute("BEGIN IMMEDIATE")
            fresh_database = conn.execute("SELECT 1 FROM files LIMIT 1").fetchone() is None
            if fresh_database:
                # A fresh database can build secondary indexes once over the
                # inserted rows. The primary path constraint stays in place.
                for name, _ in FILE_INDEXES:
                    conn.execute(f"DROP INDEX {name}")
            # Normally very few files have approved text. Read it once so the
            # metadata pass does not need a separate SELECT for every record.
            previous = {row[0]: (row[1], row[2]) for row in conn.execute(
                "SELECT path,logical_bytes,modified_time FROM files WHERE scan_drive=? AND content_indexed=1",
                (drive,),
            )}
            statement = """
                INSERT INTO files(path,parent_path,name,extension,is_directory,logical_bytes,
                                  allocated_bytes,modified_time,scan_drive,indexed_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(path) DO UPDATE SET
                    parent_path=excluded.parent_path,name=excluded.name,extension=excluded.extension,
                    is_directory=excluded.is_directory,logical_bytes=excluded.logical_bytes,
                    allocated_bytes=excluded.allocated_bytes,modified_time=excluded.modified_time,
                    scan_drive=excluded.scan_drive,indexed_at=excluded.indexed_at
            """

            def invalidate_excerpt(path, record):
                old = previous.get(path)
                if old is not None and (not record.modified or old != (record.logical_size, record.modified)):
                    self._replace_content(conn, path, "")
                    conn.execute("UPDATE files SET content_indexed=0 WHERE path=?", (path,))

            batch = []
            for count, (record, path, parent) in enumerate(result.iter_paths(), 1):
                check_cancelled()
                pending_size = wait_for_sizes and not sizes_complete and (record.is_directory or not record.size_ready)
                logical, allocated = (None, None) if pending_size else sizes(record)
                if pending_size:
                    pending.append((record, path))
                else:
                    invalidate_excerpt(path, record)
                batch.append((path, parent, record.name, ntpath.splitext(record.name)[1].casefold(),
                              int(record.is_directory), logical, allocated, int(record.modified or 0), drive, stamp))
                if len(batch) >= 2048:
                    conn.executemany(statement, batch)
                    batch.clear()
                    if progress and count < total:
                        progress(count, total)
            if batch:
                conn.executemany(statement, batch)
            if wait_for_sizes:
                wait_for_sizes()
            if pending:
                def final_sizes():
                    for record, path in pending:
                        check_cancelled()
                        invalidate_excerpt(path, record)
                        yield *sizes(record), path
                conn.executemany("UPDATE files SET logical_bytes=?,allocated_bytes=? WHERE path=?", final_sizes())
            # Stale rows with no excerpts can be deleted in one SQL statement.
            if fresh_database:
                for name, expression in FILE_INDEXES:
                    check_cancelled()
                    conn.execute(f"CREATE INDEX {name} ON {expression}")
            else:
                for (path,) in conn.execute(
                    "SELECT files.path FROM files WHERE scan_drive=? AND indexed_at<>? AND "
                    "EXISTS (SELECT 1 FROM content_chunks WHERE content_chunks.path=files.path)",
                    (drive, stamp),
                ).fetchall():
                    check_cancelled()
                    self._replace_content(conn, path, "")
                conn.execute("DELETE FROM files WHERE scan_drive=? AND indexed_at<>?", (drive, stamp))
            check_cancelled()
        if on_metadata_ready:
            on_metadata_ready()
        if not index_content:
            return
        evidence = ScanEvidence(result)
        deadline = time.monotonic() + content_seconds
        # ponytail: bounded local text excerpts, not a whole-drive content audit.
        # Further content work is requested explicitly through search_content.
        with self._connect() as conn:
            for record in result.records.values():
                if time.monotonic() >= deadline or cancelled and cancelled():
                    break
                path = result.path_for(record.frn)
                extension = ntpath.splitext(record.name)[1].casefold()
                if record.is_directory or not path or not self._safe_for_content_index(path,extension,bool(record.attributes & (0x400|0x1000|0x400000))):
                    continue
                if include_paths and not any(evidence.within(path,p) for p in include_paths):
                    continue
                if any(evidence.within(path,p) for p in exclude_paths):
                    continue
                row = conn.execute('SELECT content_indexed,indexed_at FROM files WHERE path=?',(path,)).fetchone()
                if row is None or row[1] != stamp or row[0]:
                    continue
                excerpt = evidence._read_excerpt(record,limit=self.max_content_bytes)
                if excerpt.get('status') == 'text':
                    if cancelled and cancelled():
                        break
                    if not conn.in_transaction:
                        conn.execute("BEGIN IMMEDIATE")
                    revision = conn.execute("SELECT indexed_at FROM files WHERE path=?", (path,)).fetchone()
                    if revision is None or revision[0] != stamp:
                        break
                    self._replace_content(conn,path,excerpt['text'])
                    conn.execute('UPDATE files SET content_indexed=1 WHERE path=?',(path,))

    def exact_names(self, name, drive, *, folders_only=False, limit=None):
        self.ensure_schema()
        query = 'SELECT path,name,is_directory FROM files WHERE casefold(name)=? AND scan_drive=?'
        params = [name.casefold(), drive.upper()]
        if folders_only:
            query += ' AND is_directory=1'
        if limit is not None:
            query += ' LIMIT ?'
            params.append(limit)
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(query, params)]

    def search_names(self, query: str, *, scope: str | None = None, limit: int = 10) -> list[dict]:
        self.ensure_schema()
        term = query.strip()
        if not term:
            return []
        where = "(instr(casefold(name), ?) > 0 OR instr(casefold(path), ?) > 0)"
        params: list[object] = [term.casefold(), term.casefold()]
        if scope:
            where += " AND instr(casefold(path), ?) = 1"
            params.append(ntpath.normpath(scope).rstrip("\\").casefold() + "\\")
        params.append(max(1, min(limit, 50)))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT path, name, is_directory, logical_bytes, allocated_bytes, modified_time
                FROM files
                WHERE {where}
                ORDER BY allocated_bytes DESC, path ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def content_candidates(self,scope: str,limit: int=64) -> list[str]:
        self.ensure_schema()
        extensions=sorted(_APPROVED_TEXT_EXTENSIONS)
        prefix=ntpath.normpath(scope).rstrip('\\').casefold()+'\\'
        with self._connect() as conn:
            rows=conn.execute('SELECT path FROM files WHERE is_directory=0 AND logical_bytes BETWEEN 1 AND ? '
                'AND instr(casefold(path),?)=1 AND extension IN ('+','.join('?' for _ in extensions)+') '
                'ORDER BY content_indexed,logical_bytes,path LIMIT ?',
                [self.max_content_bytes,prefix,*extensions,limit]).fetchall()
        return [row[0] for row in rows]

    def search_content(self, query: str, *, scope: str | None = None, limit: int = 10) -> list[dict]:
        self.ensure_schema()
        term = query.strip()
        if not term:
            return []
        with self._connect() as conn:
            try:
                if scope:
                    rows = conn.execute(
                        """
                        SELECT c.path, c.chunk_index, c.snippet
                        FROM content_chunks c
                        JOIN content_fts f ON f.rowid = c.rowid
                        WHERE f.snippet MATCH ? AND instr(casefold(c.path), ?) = 1
                        ORDER BY c.path, c.chunk_index
                        LIMIT ?
                        """,
                        (term, ntpath.normpath(scope).rstrip("\\").casefold() + "\\", max(1, min(limit, 50))),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT c.path, c.chunk_index, c.snippet
                        FROM content_chunks c
                        JOIN content_fts f ON f.rowid = c.rowid
                        WHERE f.snippet MATCH ?
                        ORDER BY c.path, c.chunk_index
                        LIMIT ?
                        """,
                        (term, max(1, min(limit, 50))),
                    ).fetchall()
            except sqlite3.OperationalError:
                if scope:
                    rows = conn.execute(
                        """
                        SELECT path, chunk_index, snippet
                        FROM content_chunks
                        WHERE snippet LIKE ? AND instr(casefold(path), ?) = 1
                        ORDER BY path, chunk_index
                        LIMIT ?
                        """,
                        (f"%{term}%", ntpath.normpath(scope).rstrip("\\").casefold() + "\\", max(1, min(limit, 50))),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT path, chunk_index, snippet
                        FROM content_chunks
                        WHERE snippet LIKE ?
                        ORDER BY path, chunk_index
                        LIMIT ?
                        """,
                        (f"%{term}%", max(1, min(limit, 50))),
                    ).fetchall()
        return [dict(row) for row in rows]

    def list_children(self, path: str, *, limit: int = 25) -> list[dict]:
        self.ensure_schema()
        normalized = ntpath.normpath(path).rstrip("\\")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT path, name, is_directory, logical_bytes, allocated_bytes, modified_time
                FROM files
                WHERE casefold(parent_path) = casefold(?)
                ORDER BY is_directory DESC, allocated_bytes DESC, name ASC
                LIMIT ?
                """,
                (normalized, max(1, min(limit, 100))),
            ).fetchall()
        return [dict(row) for row in rows]

    def summarize_folder(self, path: str) -> dict:
        self.ensure_schema()
        normalized = ntpath.normpath(path).rstrip("\\")
        prefix = normalized.casefold() + "\\"
        with self._connect() as conn:
            direct = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN is_directory = 1 THEN 1 ELSE 0 END) AS direct_folders,
                    SUM(CASE WHEN is_directory = 0 THEN 1 ELSE 0 END) AS direct_files
                FROM files
                WHERE casefold(parent_path) = casefold(?)
                """,
                (normalized,),
            ).fetchone()
            totals = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_items,
                    SUM(CASE WHEN is_directory = 0 THEN allocated_bytes ELSE 0 END) AS total_allocated
                FROM files
                WHERE casefold(path) = casefold(?) OR instr(casefold(path), ?) = 1
                """,
                (normalized, prefix),
            ).fetchone()
        return {
            "path": path,
            "direct_folders": int((direct["direct_folders"] or 0) if direct else 0),
            "direct_files": int((direct["direct_files"] or 0) if direct else 0),
            "total_items": int((totals["total_items"] or 0) if totals else 0),
            "total_allocated": int((totals["total_allocated"] or 0) if totals else 0),
        }

    def find_large_files(self, *, scope: str | None = None, limit: int = 10) -> list[dict]:
        self.ensure_schema()
        where = "is_directory = 0"
        params: list[object] = []
        if scope:
            where += " AND instr(casefold(path), ?) = 1"
            params.append(ntpath.normpath(scope).rstrip("\\").casefold() + "\\")
        params.append(max(1, min(limit, 50)))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT path, name, logical_bytes, allocated_bytes, modified_time
                FROM files
                WHERE {where}
                ORDER BY allocated_bytes DESC, path ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def retrieve_context(self, query: str, *, scope: str | None = None, limit: int = 8) -> dict:
        names = self.search_names(query, scope=scope, limit=limit)
        content = self.search_content(query, scope=scope, limit=limit)
        citations = [
            {"path": item["path"], "source": "name_search"}
            for item in names
        ] + [
            {"path": item["path"], "source": "content_search", "snippet": item.get("snippet", "")[:180]}
            for item in content
        ]
        return {
            "items": names,
            "content_matches": content,
            "citations": citations[: max(1, min(limit, 20))],
        }

    def impact_analysis(self, path: str, action: str) -> dict:
        risk = assess_path(path)
        return {
            "path": path,
            "action": action,
            "risk": risk.get("risk", "unknown"),
            "guidance": risk.get("guidance", "Unknown impact."),
            "read_only": True,
        }

    @staticmethod
    def metadata_conditions(*,scope,query='',kind='any',extension='',minimum_bytes=None,maximum_bytes=None,
                            modified_before=0,modified_after=0,media_type='',extensions=None,sort='largest',excluded_paths=()):
        normalized = ntpath.normpath(scope).casefold()
        prefix = normalized.rstrip('\\') + '\\'
        drive = ntpath.splitdrive(normalized)[0]
        is_volume = len(drive) == 2 and drive[1] == ':'
        where, args = [], []
        if is_volume:
            where.append('scan_drive=?')
            args.append(drive.upper())
        if not is_volume or prefix != drive + '\\':
            # The next character after the final backslash in binary order
            # is ']'. This interval includes only descendants, not siblings.
            where.extend(('casefold(path)>=?', 'casefold(path)<?'))
            args.extend((prefix, prefix[:-1] + ']'))
        where.append('casefold(path)<>?')
        args.append(normalized)
        for clause, value in [('instr(casefold(name),?)>0',query.casefold()),
                              ('extension=?',extension.casefold())]:
            if value:
                where.append(clause); args.append(value)
        if extensions is not None:
            where.append('is_directory=0 AND extension IN (' + ','.join('?' for _ in extensions) + ')')
            args.extend(ext.casefold() for ext in extensions)
        if media_type:
            types = mime_extensions(media_type)
            where.append('is_directory=0 AND extension IN (' + ','.join('?' for _ in types) + ')')
            args.extend(types)
        if maximum_bytes is not None:
            where.append('allocated_bytes<=?'); args.append(maximum_bytes)
        if kind in {'file','folder'}:
            where.append('is_directory=?'); args.append(int(kind=='folder'))
        if minimum_bytes is not None:
            where.append('allocated_bytes>=?'); args.append(minimum_bytes)
        if modified_before:
            where.append('modified_time>0 AND modified_time<?'); args.append(modified_before)
        if modified_after:
            where.append('modified_time>=?'); args.append(modified_after)
        if sort == 'smallest':
            where.append('allocated_bytes IS NOT NULL')
        if sort in {'recent','oldest'}:
            where.append('modified_time>0')
        for excluded in excluded_paths:
            where.append('casefold(path)<>? AND instr(casefold(path),?)<>1')
            value=ntpath.normpath(excluded).casefold()
            args.extend((value,value.rstrip('\\')+'\\'))
        return where,args

    def search_metadata(self, *, scope: str, query: str = '', kind: str = 'any', extension: str = '',
                        minimum_bytes: int | None = None, modified_before: int = 0, modified_after: int = 0,
                        media_type: str = '', extensions: list | None = None, maximum_bytes: int | None = None,
                        sort: str = 'largest', limit: int = 8, offset: int = 0,
                        include_count: bool = False, excluded_paths: tuple = (), totals=None) -> list[dict]:
        self.ensure_schema()
        where,args=self.metadata_conditions(scope=scope,query=query,kind=kind,extension=extension,
            minimum_bytes=minimum_bytes,maximum_bytes=maximum_bytes,modified_before=modified_before,
            modified_after=modified_after,media_type=media_type,extensions=extensions,sort=sort,excluded_paths=excluded_paths)
        order = {'largest':'allocated_bytes DESC','smallest':'allocated_bytes ASC','recent':'modified_time DESC','oldest':'modified_time ASC','name':'casefold(name) ASC'}[sort]
        predicate = ' AND '.join(where)
        with self._connect() as conn:
            # Page and counts represent the same committed index revision.
            conn.execute('BEGIN')
            rows = [dict(row) for row in conn.execute(
                'SELECT path,name,is_directory,logical_bytes,allocated_bytes,modified_time FROM files WHERE '
                + predicate + ' ORDER BY ' + order + ',casefold(path),path LIMIT ? OFFSET ?',
                [*args, limit, offset])]
            if include_count and rows:
                if totals is None:
                    totals = conn.execute(
                        'SELECT COUNT(*),COUNT(*)-COUNT(allocated_bytes) FROM files WHERE ' + predicate,
                        args).fetchone()
                for row in rows:
                    row['total_matches'], row['unknown_sizes'] = totals
            return rows

    def possible_duplicates(self, scope: str, limit: int = 5) -> dict:
        self.ensure_schema()
        prefix = ntpath.normpath(scope).rstrip('\\').casefold() + '\\'
        groups=[]
        with self._connect() as conn:
            rows=conn.execute('SELECT logical_bytes,COUNT(*) AS n FROM files WHERE is_directory=0 AND logical_bytes>0 '
                'AND instr(casefold(path),?)=1 GROUP BY logical_bytes HAVING COUNT(*)>1 ORDER BY logical_bytes DESC LIMIT ?', (prefix,limit)).fetchall()
            for row in rows:
                matches=conn.execute('SELECT path FROM files WHERE is_directory=0 AND logical_bytes=? AND instr(casefold(path),?)=1 LIMIT 8',
                                     (row['logical_bytes'],prefix)).fetchall()
                groups.append({'logical_bytes':row['logical_bytes'],'count':row['n'],'paths':[r[0] for r in matches]})
        return {'groups':groups,'content_verified':False,'basis':'Same measured logical size only. Contents may differ; no deletion recommendation.'}
