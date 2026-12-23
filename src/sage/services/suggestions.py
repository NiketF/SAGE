"""Verified path suggestions for whatever name the user is typing.

Suggestions come from the current scan. Nothing here is tied to one folder or
one way of asking. A path the user accepts is inserted as text. A name that
was not accepted, or that this list does not contain, stays with the existing
numbered clarification.
"""

from __future__ import annotations

import bisect
import ntpath
import re
import threading
from dataclasses import dataclass

from ..config import FILE_ATTRIBUTE_REPARSE_POINT

_LIMIT = 8
_SHALLOW_DEPTH = 3
_SMALL_SCAN = 8000
_PUNCTUATION = " ?.!\"'`"


@dataclass(frozen=True, slots=True)
class Fragment:
    """The incomplete name or path at the caret."""

    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Suggestion:
    path: str
    name: str
    kind: str


class _Index:
    """Names sorted for prefix lookup. Built once per scan result."""

    def __init__(self, result):
        rows = []
        shallow = []
        for record, path, _parent in result.iter_paths():
            if record.frn == result.root_frn or record.hardlink_to is not None:
                continue
            if record.attributes & FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            depth = path.count("\\")
            if record.is_directory:
                allocated = result.directory_sizes.get(record.frn, (0, 0))[1]
                directory = 0
            else:
                allocated = record.allocated_size or 0
                directory = 1
            row = (record.name.casefold(), depth, directory, -allocated, record.frn)
            rows.append(row)
            if depth <= _SHALLOW_DEPTH:
                shallow.append(row)
        rows.sort()
        self.rows = rows
        self.shallow = shallow
        self.match_fragment = None
        self.match_rows = []


_lock = threading.Lock()
_cache: list[tuple[object, _Index]] = []
_building: set[int] = set()


def warm(result) -> None:
    """Build the name index off the UI thread. A later keystroke reads it."""
    if result is None:
        return
    key = id(result)
    with _lock:
        if _find(result) is not None or key in _building:
            return
        _building.add(key)

    def run():
        try:
            _index(result, allow_build=True)
        finally:
            with _lock:
                _building.discard(key)

    threading.Thread(target=run, name="sage-suggestions", daemon=True).start()


def suggest(result, text: str, cursor: int | None = None, *, limit: int = _LIMIT, removed=None):
    """Return the fragment at the caret and up to `limit` verified paths."""
    if result is None or not text or re.fullmatch(r"\s*\d{1,4}\s*", text):
        return None, []
    if cursor is None or cursor < 0 or cursor > len(text):
        cursor = len(text)
    head = text[:cursor]
    path = _path_fragment(head)
    if path is not None:
        index = _index(result, allow_build=len(result.records) <= _SMALL_SCAN)
        for candidate, start, end in _path_attempts(path):
            rows = _complete_path(result, index, candidate, None)
            if rows:
                materialized = _materialize(result, rows, limit, removed)
                # An accepted absolute path can precede another mention in
                # the same question. Complete the new name at the caret.
                tail = re.fullmatch(r'\s+(?:and|with|versus|vs\.)\s+(.+)', head[end:], re.I)
                if (tail and ntpath.isabs(candidate) and any(
                        ntpath.normcase(item.path) == ntpath.normcase(candidate) for item in materialized)):
                    offset = end + tail.start(1)
                    suffix = head[offset:].rstrip(_PUNCTUATION)
                    if index is not None:
                        new_name, matches = _matching_fragment(index, _token_fragments(suffix))
                        if new_name is not None:
                            fragment = Fragment(new_name.text, offset + new_name.start, offset + new_name.end)
                            return fragment, _materialize(result, matches, limit, removed)
                    return None, []
                return Fragment(text[start:end], start, end), materialized
        return None, []
    trimmed = head.rstrip(_PUNCTUATION)
    if not trimmed or trimmed[-1].isspace():
        return None, []
    pieces = _token_fragments(trimmed)
    if not pieces:
        return None, []
    index = _index(result, allow_build=len(result.records) <= _SMALL_SCAN)
    if index is None:
        return None, []
    fragment, rows = _matching_fragment(index, pieces)
    return fragment, _materialize(result, rows, limit, removed)


def apply_suggestion(text: str, fragment: Fragment, path: str) -> tuple[str, int]:
    """Replace only the fragment the caret was completing."""
    updated = text[:fragment.start] + path + text[fragment.end:]
    return updated, fragment.start + len(path)


def _find(result):
    for cached, index in _cache:
        if cached is result:
            return index
    return None


def _remember(result, index):
    _cache.append((result, index))
    del _cache[:-2]


def _index(result, *, allow_build: bool):
    with _lock:
        found = _find(result)
        if found is not None:
            return found
        building = id(result) in _building
    if not allow_build:
        if not building:
            warm(result)
        return None
    built = _Index(result)
    with _lock:
        found = _find(result)
        if found is not None:
            return found
        _remember(result, built)
        return built


def _path_fragment(head: str) -> Fragment | None:
    if not head or head[-1].isspace():
        return None
    drive = None
    for match in re.finditer(r"[A-Za-z]:[\\/]", head):
        drive = match
    if drive is not None and not re.search(r'[\n"`]', head[drive.start():]):
        return Fragment(head[drive.start():], drive.start(), len(head))
    slash = max(head.rfind("\\"), head.rfind("/"))
    if slash < 0:
        return None
    start = slash
    while start > 0 and head[start - 1] not in " \t\n\"`?,;":
        start -= 1
    if "\\" not in head[start:] and "/" not in head[start:]:
        return None
    return Fragment(head[start:], start, len(head))


def _path_attempts(fragment: Fragment):
    text = fragment.text.replace("/", "\\")
    words = text.split(" ")
    for end in range(len(words), 0, -1):
        candidate = " ".join(words[:end]).rstrip(" .!,;")
        if "\\" not in candidate and not re.match(r"[A-Za-z]:\\", candidate):
            continue
        # The candidate length matches the original fragment when only
        # separators were normalized. Trailing words stay outside the replacement.
        yield candidate, fragment.start, fragment.start + len(candidate)


def _token_fragments(head: str) -> list[Fragment]:
    matches = list(re.finditer(r"[^\s\"'`?,;]+", head))
    if not matches or matches[-1].end() != len(head):
        return []
    fragments = []
    for width in range(min(4, len(matches)), 0, -1):
        start = matches[-width].start()
        fragments.append(Fragment(head[start:], start, len(head)))
    return fragments


def _matching_fragment(index: _Index, fragments):
    # Prefer a complete/prefix name over a coincidental substring of the
    # surrounding question. Resolve all matches only for the chosen fragment.
    for fragment in fragments:
        key = fragment.text.casefold()
        start = bisect.bisect_left(index.rows, (key,))
        if start < len(index.rows) and index.rows[start][0].startswith(key):
            return fragment, _name_rows(index, key)
    for fragment in fragments:
        if len(fragment.text) >= 3:
            rows = _name_rows(index, fragment.text.casefold())
            if rows:
                return fragment, rows
    return None, []


def _name_rows(index: _Index, fragment: str):
    if not fragment:
        return []
    if index.match_fragment != fragment:
        found = ([row for row in index.rows if fragment in row[0]]
                 if len(fragment) >= 3 else _prefix_range(index.rows, fragment))
        # One ranked list is retained so expanding the dropdown does not
        # repeat the scan of the index or silently cap available matches.
        index.match_rows = _best(found, fragment, None)
        index.match_fragment = fragment
    return index.match_rows


def _prefix_range(rows, fragment: str):
    start = bisect.bisect_left(rows, (fragment,))
    matched = []
    for i in range(start, len(rows)):
        row = rows[i]
        if not row[0].startswith(fragment):
            break
        matched.append(row)
    return matched


def _best(rows, fragment: str, limit: int | None):
    unique = {}
    for row in rows:
        current = unique.get(row[4])
        if current is None or row < current:
            unique[row[4]] = row
    def rank(row):
        name = row[0]
        closeness = 0 if name == fragment else 1 if name.startswith(fragment) else 2
        return (closeness, row[1], row[2], row[3], name)
    return sorted(unique.values(), key=rank)[:limit]


def _complete_path(result, index, text: str, limit: int | None):
    drive, tail = ntpath.splitdrive(text)
    volume = result.volume.drive
    if drive and drive.casefold() != volume.casefold():
        return []
    parts = tail.split("\\")
    if parts and parts[0] == "":
        parts = parts[1:]
    if not parts and not drive:
        return []
    incomplete = parts[-1] if parts else ""
    complete = parts[:-1] if parts else []
    parent = result.root_frn
    if complete:
        located = _descend(result, parent, complete)
        if located is None and index is not None:
            named = _shallow_directory(index, complete[0])
            if named is not None:
                located = _descend(result, named, complete[1:])
        if located is None:
            return []
        parent = located
    return _children_prefix(result, parent, incomplete.casefold(), limit)


def _descend(result, parent, parts):
    for part in parts:
        if not part:
            continue
        child = _child_named(result, parent, part)
        if child is None or not child.is_directory or child.attributes & FILE_ATTRIBUTE_REPARSE_POINT:
            return None
        parent = child.frn
    return parent


def _shallow_directory(index: _Index, name: str):
    key = name.casefold()
    matches = [row for row in index.shallow if row[0] == key and row[2] == 0]
    if not matches:
        matches = [row for row in _prefix_range(index.rows, key) if row[0] == key and row[2] == 0]
    if not matches:
        return None
    matches.sort(key=lambda row: (row[1], row[3], row[0]))
    return matches[0][4]


def _child_named(result, parent, name: str):
    key = name.casefold()
    found = None
    for frn in result.children.get(parent, ()):
        record = result.records.get(frn)
        if record is None or record.hardlink_to is not None or record.name.casefold() != key:
            continue
        if record.attributes & FILE_ATTRIBUTE_REPARSE_POINT:
            continue
        if record.is_directory:
            return record
        found = found or record
    return found


def _children_prefix(result, parent, prefix: str, limit: int | None):
    rows = []
    for frn in result.children.get(parent, ()):
        record = result.records.get(frn)
        if record is None or record.hardlink_to is not None:
            continue
        if record.attributes & FILE_ATTRIBUTE_REPARSE_POINT:
            continue
        if prefix and not record.name.casefold().startswith(prefix):
            continue
        allocated = result.directory_sizes.get(record.frn, (0, 0))[1] if record.is_directory else (record.allocated_size or 0)
        rows.append((record.name.casefold(), 0, 0 if record.is_directory else 1, -allocated, record.frn))
    return _best(rows, prefix, limit)


def _materialize(result, rows, limit: int, removed):
    suggestions = []
    for row in rows:
        if len(suggestions) >= limit:
            break
        path = result.path_for(row[4])
        if not path or (removed and removed(path)):
            continue
        record = result.records.get(row[4])
        if record is None:
            continue
        suggestions.append(Suggestion(path, record.name, "folder" if record.is_directory else "file"))
    return suggestions
