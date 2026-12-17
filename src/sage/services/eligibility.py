"""Read-only storage review over the retained scan."""
import ntpath
from .local_database import FILE_CATEGORIES, category_extensions

_FILE_TYPES = {}
for category in FILE_CATEGORIES:
    for suffix in category_extensions(category):
        _FILE_TYPES.setdefault(suffix, category.replace("_", " "))



def descendants(scan, root, cancelled, *, skip_directories=frozenset()):
    pending = list(scan.children.get(root, ()))
    seen = {root}
    while pending:
        if cancelled():
            raise InterruptedError("Review stopped")
        frn = pending.pop()
        if frn in seen or frn in scan.unresolved_frns:
            continue
        seen.add(frn)
        record = scan.records.get(frn)
        if not record or record.attributes & 0x400:
            continue
        if record.is_directory:
            if record.name.casefold() not in skip_directories:
                pending.extend(scan.children.get(frn, ()))
        else:
            yield record


def review_files(evidence, root, markers, personal, cancelled):
    from ..platform.windows.delete_access import personal_storage_path
    scan = evidence.result
    folders = {}
    skipped_dirs = frozenset({".git", "appdata", "node_modules", ".venv"})
    root_path = scan.path_for(root)
    if root_path is None or skipped_dirs.intersection(ntpath.normcase(root_path).split("\\")):
        return
    # Only marker locations depend exclusively on the retained scan. Never
    # retain Windows protection or operation decisions across questions.
    if getattr(evidence, '_project_scan', None) is not scan:
        evidence._project_scan = scan
        evidence._project_markers = {}
    marked = evidence._project_markers.setdefault(frozenset(markers), {})
    for record in descendants(scan, root, cancelled, skip_directories=skipped_dirs):
        if not record.size_ready or record.size_error or not record.allocated_size:
            continue
        parent = record.parent_frn
        if parent not in folders:
            folder = scan.path_for(parent)
            folders[parent] = None
            if not folder:
                continue
            parts = ntpath.normcase(folder).split("\\")
            project = None
            ancestor = parent
            seen = set()
            while ancestor in scan.records and ancestor not in seen:
                seen.add(ancestor)
                if ancestor not in marked:
                    marked[ancestor] = any(scan.records[f].name.casefold() in markers
                                           for f in scan.children.get(ancestor, ()) if f in scan.records)
                if marked[ancestor]:
                    project = scan.path_for(ancestor)
                    break
                ancestor = scan.records[ancestor].parent_frn
            if project or (personal_storage_path(folder, personal)
                           and len(parts) > 1 and parts[-1]
                           and not (parts[1] == 'users' and len(parts) < 4)):
                folders[parent] = project, parts
            elif parts[1] not in {'windows', 'programdata', 'program files', 'program files (x86)'}:
                folders[parent] = False, parts
        if not folders[parent]:
            continue
        project, parts = folders[parent]
        kind = _FILE_TYPES.get(ntpath.splitext(record.name)[1].casefold())
        if project is False and kind not in {'word documents', 'powerpoint', 'presentations',
                                              'spreadsheets', 'ebooks', 'images', 'videos', 'audio', 'documents'}:
            continue
        impact = f"File category based on extension: {kind}. " if kind else ""
        if project:
            impact += f"Deleting this file could break the project in {project} or lose local edits."
        else:
            impact += "Deleting this file removes your local copy. You could lose the work if no backup exists."
        if record.link_count > 1:
            impact += " Other links may still use this storage."
        if any(part.startswith("onedrive") for part in parts):
            impact += " Deletion may also sync to other devices."
        yield record, impact


def operation_for(*, protected, personal, linked, has_services, service_app,
                  registered, owned, cache, managed_cleanup, container):
    """An operation is granted by positive evidence. Restrictions take precedence."""
    if protected or linked:
        return 'keep'
    if personal:
        return 'review'
    if has_services:
        return 'uninstall' if service_app else 'review'
    if cache:
        return 'clear_cache'
    if managed_cleanup:
        return 'managed_cleanup'
    if container:
        return 'keep'
    if registered:
        return 'uninstall'
    return 'keep' if owned else 'review'


def directory_inventory(scan, root, cancelled):
    """Walk children before parents. A protected child blocks the whole-folder suggestion."""
    from .cleanup import credential_path
    from .driver_protection import driver_related
    pending = [(root, False)]
    seen = set()
    blocked = set()
    while pending:
        if cancelled():
            raise InterruptedError("Review stopped")
        frn, done = pending.pop()
        record = scan.records[frn]
        if done:
            if frn != root:
                if frn in blocked:
                    blocked.add(record.parent_frn)
                yield record, frn in blocked
            continue
        seen.add(frn)
        pending.append((frn, True))
        for index, child in enumerate(scan.children.get(frn, ())):
            if index % 1024 == 0 and cancelled():
                raise InterruptedError("Review stopped")
            node = scan.records.get(child)
            if (not node or child in seen or child in scan.unresolved_frns
                    or node.attributes & 0x400 or node.parent_frn != frn):
                blocked.add(frn)
                continue
            if (credential_path(node.name) or driver_related(node.name, vendor_hints=False)
                    or node.name.casefold() == '.git'):
                blocked.add(frn)
                if node.is_directory:
                    blocked.add(child)
            if node.is_directory:
                pending.append((child, False))
