"""Read-only facts based on a completed drive scan."""

from collections import Counter
import ntpath

from ..config import FILE_ATTRIBUTE_REPARSE_POINT
from .evidence import format_bytes
from .local_database import category_extensions


_GROUPS = {
    'PDF': ('.pdf',), 'ZIP file': ('.zip',),
    **{name: category_extensions(category) for name, category in (
        ('image', 'images'), ('video', 'videos'), ('audio file', 'audio'),
        ('spreadsheet', 'spreadsheets'), ('presentation', 'presentations'),
    )},
}
_SUFFIX_GROUP = {ext: name for name, extensions in _GROUPS.items() for ext in extensions}


def build_scan_facts(result, cancelled=lambda: False):
    """Summarize retained records without reading files or following links."""
    if not result.sizes_complete:
        return ()
    counts = Counter()
    totals = Counter()
    largest = {}
    pdf_folders = Counter()
    for index, record in enumerate(result.records.values()):
        if index % 4096 == 0 and cancelled():
            return ()
        if (record.is_directory or record.attributes & FILE_ATTRIBUTE_REPARSE_POINT
                or record.frn in result.unresolved_frns):
            continue
        group = _SUFFIX_GROUP.get(ntpath.splitext(record.name)[1].casefold())
        if not group:
            continue
        counts[group] += 1
        if group == 'PDF':
            pdf_folders[record.parent_frn] += 1
        if record.size_ready and not record.size_error and record.hardlink_to is None:
            size = record.allocated_size
            totals[group] += size
            previous = largest.get(group)
            if size > 0 and (previous is None or (size, -record.frn) > previous):
                largest[group] = (size, -record.frn)

    facts = []
    if pdf_folders:
        folder, count = min(pdf_folders.items(), key=lambda row: (-row[1], row[0]))
        if count > 1 and folder != result.root_frn and folder in result.records:
            name = result.records[folder].name[:48]
            facts.append(f'Did you know? {count:,} of your {counts["PDF"]:,} PDFs are directly in {name}.')
    for group in sorted(counts, key=lambda group: (-totals[group], -counts[group], group)):
        count, total = counts[group], totals[group]
        noun = group if count == 1 else group + 's'
        if count > 1 and total:
            facts.append(f'{count:,} {noun} account for {format_bytes(total)} of measured disk space.')
        elif count > 1 or group not in largest:
            facts.append(f'The scan found {count:,} {noun}.')
        if group in largest:
            size, negative_frn = largest[group]
            path = result.path_for(-negative_frn)
            if path:
                parent = ntpath.basename(ntpath.dirname(path))
                location = f' in {parent[:48]}' if parent else ' at the drive root'
                facts.append(f'Largest measured {group}: {format_bytes(size)}{location}.')

    folders_by_size = (
        (result.directory_sizes[frn][1], result.records[frn].name)
        for frn in result.children.get(result.root_frn, ())
        if frn in result.directory_sizes and frn in result.records
        and not result.records[frn].attributes & FILE_ATTRIBUTE_REPARSE_POINT
        and frn not in result.unresolved_frns
    )
    size, name = max(folders_by_size, default=(0, ''))
    if size > 0:
        facts.insert(1, f'Space spotlight: {name[:48]} is the largest measured top-level folder at {format_bytes(size)}.')
    _, files, folders = result.root_stats
    if files or folders:
        facts.append(f'This scan found {files:,} files in {folders:,} folders.')
    if result.size_errors:
        facts.insert(2, f'Sizes were unavailable for {result.size_errors:,} files.')
    return tuple(dict.fromkeys(facts))[:15]
