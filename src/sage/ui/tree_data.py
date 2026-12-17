"""Formatting and ordering for the desktop drive tree."""

from __future__ import annotations

from ..models import FileRecord
from ..services.evidence import attributes_text, format_bytes


class TreeData:
    """Formatting and ordering shared by the desktop trees."""

    COLUMNS = ("allocated", "logical", "items", "files", "folders", "attrs")


    ATTRIBUTE_HELP = ("D — Directory\nR — Read-only\nH — Hidden\nS — System\n"
                      "A — Archive\nP — Sparse file\nL — Reparse point (link or junction)\n"
                      "C — Compressed\nE — Encrypted\n— — None of these attributes")


    def _row_state(self, record):
        path = self.result.path_for(record.frn)
        if path is None:
            return {"text": record.name + "  [Unresolved path]", "tags": ("changed",)}
        removed = self.changes.is_removed(path)
        changed = self.changes.affected(path)
        return {"text": record.name + ("  [Removed]" if removed else "  [Changed]" if changed else ""),
                "tags": ("removed",) if removed else ("changed",) if changed else ()}


    def _sort_children(self, child_frns: list[int]) -> list[int]:
        """Sort a list of child FRNs according to the current sort mode.

        Name sorts group folders first. Size sorts mix folders and files. Missing values are
        treated as 0 so that sorting never crashes.
        """
        return self.sort_records(self.result, self._sort_mode, child_frns)

    @staticmethod
    def sort_records(result, mode, child_frns):
        if result is None:
            return child_frns

        records = result.records
        dir_sizes = result.directory_sizes

        folders: list[int] = []
        files: list[int] = []
        for frn in child_frns:
            r = records.get(frn)
            if r is None:
                continue
            (folders if r.is_directory else files).append(frn)

        reverse = mode.endswith("_desc")

        def _key(frn: int) -> tuple:
            r = records[frn]
            if mode.startswith("name"):
                return (r.name.casefold(),)
            if mode.startswith("logical"):
                size = dir_sizes.get(r.frn, (0, 0))[0] if r.is_directory else r.logical_size
                # Secondary sort by name for stability
                return (size, r.name.casefold())
            if mode.startswith("allocated"):
                size = dir_sizes.get(r.frn, (0, 0))[1] if r.is_directory else r.allocated_size
                return (size, r.name.casefold())
            return (r.name.casefold(),)

        if mode.startswith(("allocated", "logical")):
            return sorted(folders + files, key=_key, reverse=reverse)

        folders.sort(key=_key, reverse=reverse)
        files.sort(key=_key, reverse=reverse)
        return folders + files


    def _values(self, record: FileRecord) -> tuple[str, ...]:
        result = self.result
        if result is None:
            return ("\u2014",) * len(self.COLUMNS)
        if record.is_directory:
            items, files, folders = result.stats.get(record.frn, (0, 0, 0))
            logical, allocated = result.directory_sizes.get(record.frn, (0, 0))
        else:
            items = files = folders = 0
            logical, allocated = record.logical_size, record.allocated_size

        if record.is_directory:
            if result.sizes_complete or files == 0:
                allocated_text = format_bytes(allocated)
                logical_text = format_bytes(logical)
            elif logical or allocated:
                allocated_text = format_bytes(allocated) + "+"
                logical_text = format_bytes(logical) + "+"
            else:
                allocated_text = logical_text = "Pending\u2026"
        elif record.size_error:
            allocated_text = logical_text = "Unavailable"
        elif record.size_ready:
            allocated_text = format_bytes(allocated)
            logical_text = format_bytes(logical)
        else:
            allocated_text = logical_text = "Pending\u2026"
        return (
            allocated_text,
            logical_text,
            f"{items:,}" if record.is_directory else "",
            f"{files:,}" if record.is_directory else "",
            f"{folders:,}" if record.is_directory else "",
            attributes_text(record.attributes),
        )
