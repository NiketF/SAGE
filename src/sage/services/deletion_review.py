"""Read-only, paged explanations of scanned contents and sensitive relatives.

No permission probe, content read, deletion action or catalog update occurs here.
An absent catalog entry is a review item, never a safety clearance.
"""
from __future__ import annotations

import ntpath
import sqlite3
from contextlib import closing
from pathlib import Path

from .known_folders import describe
from .driver_protection import contains_driver_files, driver_related
from ..platform.windows.delete_access import registered_service_images

PAGE_SIZE = 24


def catalog_snapshot(store):
    """Read an existing catalog without creating it or changing SQLite state."""
    if store is None or not Path(store.db_path).is_file():
        return [], False
    try:
        with closing(sqlite3.connect(Path(store.db_path).resolve().as_uri() + '?mode=ro', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute('SELECT path, reason, source FROM sensitive_items')], True
    except (OSError, sqlite3.Error):
        return [], False


def _role(evidence, item):
    path = item['path']
    parts = ntpath.normcase(path).split('\\')
    name = ntpath.basename(path).casefold()
    if item.get('is_reparse_point'):
        return ('Link or junction; its target was not followed.',
                'Changing the link can break references. The target and its contents need a separate review.')
    if '.git' in parts:
        return ('Git repository metadata.',
                'Deleting it can lose local history, branches, configuration and repository state. Keep it with the project.')
    if any(part in {'.venv', 'venv', 'node_modules', 'site-packages'} for part in parts):
        return ('Path suggests a development environment or dependency directory.',
                'Deletion can break imports, tools and builds. Verify a reproducible dependency setup and preserve local changes first.')
    if name in {'.ssh', '.aws', '.azure', 'credentials', 'secrets'}:
        return ('Name suggests credentials or connection settings; contents were not read.',
                'Deletion may lose access or configuration. Keep until recovery and replacement credentials are confirmed.')
    if item['kind'] == 'folder' and parts[-3:] == ['appdata', 'local', 'ollama']:
        return ('Ollama uses this folder for logs and downloaded updates.',
                'Deleting it can lose troubleshooting history and downloaded updates. Removing Ollama itself stops local AI requests from tools and projects that use it. Review logs and updates separately, or use Installed apps to remove Ollama.')
    if len(parts) >= 4 and parts[-4:-1] == ['appdata', 'local', 'ollama']:
        if name.startswith(('app', 'server', 'upgrade')) and name.endswith('.log'):
            purpose = 'desktop app' if name.startswith('app') else 'local server' if name.startswith('server') else 'updater'
            return (f'This log records activity from the Ollama {purpose}.',
                    'Deleting it can remove clues about errors or failed updates. Keep recent logs if you are diagnosing a problem, and close Ollama before removing active logs.')
        if item['kind'] == 'folder' and name in {'updates', 'updates_v2'}:
            return ('This folder name suggests Ollama update downloads or staging files.',
                    'Removing them can interrupt a pending update or require downloading it again. Review after Ollama finishes updating.')
    if parts[-4:] == ['appdata', 'local', 'programs', 'ollama']:
        return ('This is the usual Ollama program folder on Windows. It contains the files that run the local AI service and command-line tool.',
                'You can uninstall Ollama if your tools and projects no longer use it. Local model requests will fail until you restore Ollama or configure another provider. Use Installed apps.')
    if '.ollama' in parts:
        return ('This path is inside Ollama’s usual user data area, which can hold model downloads and configuration.',
                'Deleting model data can stop projects from loading those models until they are downloaded or restored. Review which models your projects use first.')
    known = describe(path)
    if known and not known.get('inside'):
        return (known['what'], known['advice'])
    suffix = ntpath.splitext(name)[1]
    types = (
        ({'.exe', '.dll', '.sys', '.com'}, 'Program or library file, inferred from its extension.',
         'Deleting it can stop its application, service or device component from working. Use the owning software removal method.'),
        ({'.bat', '.cmd', '.ps1', '.py', '.js', '.ts', '.sh', '.c', '.cpp', '.h', '.rs', '.java'},
         'Source code or script, inferred from its extension.',
         'Deletion loses this code and can break commands, automation or builds. Preserve source and local changes.'),
        ({'.json', '.ini', '.cfg', '.yaml', '.yml', '.toml', '.xml', '.config'},
         'Structured data or configuration, inferred from its extension.',
         'Deletion can lose settings or data and prevent an app or project from loading correctly.'),
        ({'.db', '.sqlite', '.sqlite3', '.mdb', '.sav'}, 'Database or saved state, inferred from its extension.',
         'Deletion can lose records, progress or application state. Confirm a usable backup and the owning app first.'),
        ({'.pdf', '.doc', '.docx', '.txt', '.md', '.xlsx', '.csv', '.pptx', '.jpg', '.jpeg', '.png', '.mp4', '.mp3'},
         'Document, media or user data, inferred from its extension.',
         'Deletion loses this copy. Confirm that you no longer need it and that any required backup is usable.'),
        ({'.zip', '.7z', '.rar', '.iso', '.msi', '.msix'}, 'Archive, disk image or installer, inferred from its extension.',
         'Deletion loses this source or installer. Confirm that extracted files or a replacement download remain available.'),
        ({'.log', '.dmp', '.tmp'}, 'Name suggests diagnostic or temporary data; current use is unverified.',
         'Deletion can lose troubleshooting history or interrupt active work. Use the owning app or supported cleanup after review.'),
    )
    for extensions, role, impact in types:
        if suffix in extensions and item['kind'] == 'file':
            return role, impact
    if item['kind'] == 'drive':
        return ('Volume root. Its folders can contain programs, system data and personal files.',
                'Review the individual folders below.')
    if item['kind'] == 'folder':
        records = evidence.result.records
        children = evidence.result.children.get(item['frn'], ())
        names = {records[frn].name.casefold() for frn in children if frn in records}
        markers = {'pyproject.toml': 'Python project', 'requirements.txt': 'Python dependency setup',
                   'package.json': 'Node.js project', 'cargo.toml': 'Rust project',
                   'go.mod': 'Go project', 'pom.xml': 'Maven project', '.git': 'Git working tree'}
        detected = [f'{role} (observed `{marker}`)' for marker, role in markers.items() if marker in names]
        if detected:
            return ('Project folder: ' + '; '.join(detected) + '.',
                    'Deleting it loses source, local changes and project configuration. Preserve required code, repository state and a reproducible environment first.')
        examples = [records[frn].name for frn in children[:4] if frn in records]
        observed = ' Observed direct entries: ' + ', '.join(f'`{name}`' for name in examples) + '.' if examples else ''
        return (f"Folder containing {len(children)} scanned direct entries; exact purpose is unconfirmed." + observed,
                'Deleting the folder removes all its contents and may break apps, shortcuts or workflows that use it. Review nested folders separately.')
    return ('Exact purpose is unconfirmed from the scan metadata.',
            'Deletion loses this copy and can break anything that reads or references it. Identify its owner and recovery options first.')


def review_contents(evidence, scope, policy_for, *, store=None, apps=None, services=None,
                    offset=0, limit=PAGE_SIZE, changes=None):
    """Review target and direct children; descendants remain separate review scopes.

    All direct entries, including hard links and small files, are reachable by
    offset. Catalog/service descendants are checked independently of page size.
    """
    item = evidence.inspect(scope)
    if 'error' in item:
        return {'error': item['error'], 'read_only': True}
    if changes and changes.affected(item['path']):
        return {'error': 'This location changed after the scan. Refresh before reviewing its contents.', 'read_only': True}
    current = item['frn']
    visited = set()
    while current != evidence.result.root_frn and current not in visited:
        visited.add(current)
        record = evidence.result.records.get(current)
        if record is None:
            return {'error': 'The scan could not resolve this item ancestry.', 'read_only': True}
        if current != item['frn'] and record.attributes & 0x400:
            return {'error': 'This path is inside a link or junction. Review the link target separately; its contents were not followed.', 'read_only': True}
        current = record.parent_frn
    catalog, catalog_available = catalog_snapshot(store)
    # A persisted restriction may describe a prior scan or an uninstalled app.
    # Resolve catalog paths through retained children without inspect's global
    # fallback; absent records must not become invented scanned descendants.
    def retained(path):
        normalized = ntpath.normcase(ntpath.normpath(path))
        root = ntpath.normcase(evidence.result.volume.drive + '\\')
        if normalized == root.rstrip('\\') or normalized == root:
            return True
        if not normalized.startswith(root):
            return False
        current = evidence.result.root_frn
        records = evidence.result.records
        for part in normalized[len(root):].split('\\'):
            current = next((frn for frn in evidence.result.children.get(current, ())
                            if frn in records and records[frn].name.casefold() == part
                            and frn not in evidence.result.unresolved_frns), None)
            if current is None:
                return False
        return True
    relevant_catalog = [row for row in catalog if evidence.within(row['path'], item['path']) or evidence.within(item['path'], row['path'])]
    catalog = [row for row in relevant_catalog if retained(row['path'])]
    unverified_catalog = len(relevant_catalog) - len(catalog)
    applications = apps if apps is not None else evidence._installed_applications(full=True)
    registrations, services_complete = services if services is not None else registered_service_images()
    within = evidence.within
    verified_apps = [app for app in applications if app.get('location_verified') and app.get('location')]

    def explain(entry):
        path = entry['path']
        own = [row for row in catalog if ntpath.normcase(row['path']) == ntpath.normcase(path)]
        nested = [row for row in catalog if within(row['path'], path) and ntpath.normcase(row['path']) != ntpath.normcase(path)]
        owners = sorted([app for app in verified_apps if within(path, app['location'])],
                        key=lambda app: len(app['location']), reverse=True)
        managed = any(app.get('system_component') or app.get('no_remove') or app.get('child_or_update') for app in owners)
        dependencies = [(image, name) for image, name in registrations
                        if within(image, path) or ntpath.normcase(image) == ntpath.normcase(path)]
        policy = policy_for(path)
        role, impact = _role(evidence, entry)
        driver = driver_related(path, *(owner['name'] for owner in owners))
        if owners and not driver and not entry.get('is_reparse_point'):
            driver = contains_driver_files(evidence.result, entry['frn'])
        if driver:
            status = 'Keep for device support'
            role = 'The path, file type or app registration indicates a driver, driver package or related data.'
            impact = 'Removing these files can affect device features, updates or driver recovery. Leave them in place.'
            if own:
                impact += ' ' + ' '.join(row['reason'].rstrip('.') + '.' for row in own)
        elif own:
            status = 'Catalogued sensitive item — keep or resolve the recorded restriction'
            impact = ' '.join(row['reason'].rstrip('.') + '.' for row in own) + ' ' + impact
        elif '.git' in ntpath.normcase(path).split('\\'):
            status = 'Workflow-sensitive repository metadata — keep with the project'
        elif policy['category'] == 'system_managed' or managed:
            status = 'System or managed component — use its supported management tools'
            impact = policy['direct_action_guidance'] + ' ' + impact
        elif policy['category'] == 'container_review_children':
            status = 'Protected container — review children individually'
        else:
            status = 'Not listed as sensitive. Review before removing.'
        if owners:
            owner = owners[0]
            if not driver:
                role += f" Part of the registered installation of {owner['name']} at `{owner['location']}`."
            if not driver and not managed and not dependencies and not nested and not own:
                impact += f" Workflows that use {owner['name']} may stop working. Use its supported uninstaller to remove the entire app."
        if nested:
            impact += f" Contains {len(nested)} catalogued sensitive descendant(s), including " + ', '.join(f"`{row['path']}`" for row in nested[:3]) + '. Do not delete the whole folder.'
        if dependencies:
            impact += ' Windows registers services or drivers here: ' + ', '.join(name for _, name in dependencies[:5]) + '. Removing their files can stop those components. Do not delete the whole folder.'
        shared = entry.get('shared_storage') or {}
        if shared:
            impact += ' Storage is shared through hard links; removing this path may recover no space.'
        return {'path': path, 'kind': entry['kind'], 'size': entry.get('allocated_display', 'pending'),
                'status': status, 'role': role, 'impact': impact,
                'driver_related': driver, 'sensitive_descendants': len(nested), 'service_dependencies': len(dependencies),
                'read_only': True}

    ancestor_rows = [row for row in catalog if within(item['path'], row['path']) and ntpath.normcase(item['path']) != ntpath.normcase(row['path'])]
    # Also explain native parent context without treating it as a child verdict.
    ancestors = []
    parent = ntpath.dirname(item['path'].rstrip('\\'))
    while parent and parent != ntpath.dirname(parent):
        policy = policy_for(parent)
        if policy.get('sensitive_reference_match'):
            ancestors.append({'path': parent, 'reason': policy['direct_action_guidance']})
        parent = ntpath.dirname(parent)
    ancestors.extend({'path': row['path'], 'reason': row['reason']} for row in ancestor_rows)
    target = explain(item)
    records = evidence.result.records
    children = [] if item.get('is_reparse_point') or item['kind'] == 'file' else list(evidence.result.children.get(item['frn'], ()))
    def order(frn):
        record = records.get(frn)
        if record is None:
            return (True, 0, '', frn)
        measured = (evidence.result.sizes_complete if record.is_directory
                    else record.size_ready and not record.size_error)
        return (not measured, -evidence._allocated(record), record.name.casefold(), frn)

    children.sort(key=order)
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), PAGE_SIZE))
    rows = []
    unresolved = 0
    for frn in children[offset:offset + limit]:
        if frn not in records:
            unresolved += 1
            continue
        entry = evidence._entry(records[frn])
        if 'error' in entry:
            unresolved += 1
        else:
            rows.append(explain(entry))
    next_offset = offset + limit if offset + limit < len(children) else None
    return {'scope': item['path'], 'target': target, 'ancestors': ancestors, 'items': rows,
            'offset': offset, 'next_offset': next_offset, 'direct_count': len(children),
            'page_end': min(offset + limit, len(children)),
            'skipped_scan_records': evidence.result.skipped_records,
            'unverified_catalog_paths': unverified_catalog,
            'unresolved_on_page': unresolved, 'catalog_available': catalog_available,
            'services_complete': services_complete, 'read_only': True}


def review_text(report):
    if 'error' in report:
        return report['error']
    lines = ['**Contents and deletion impact review**',
             'Entries are ordered by measured disk space, largest first. Absence from the sensitivity catalog does not establish safety.']
    if not report['catalog_available']:
        lines.append('The sensitivity catalog is unavailable or has not been created. Known location rules and readable registrations still apply.')
    if not report['services_complete']:
        lines.append('Some service or driver registrations could not be read; dependency coverage is incomplete.')
    if report['skipped_scan_records']:
        lines.append(f"The scan skipped {report['skipped_scan_records']} records. Missing contents are not proof that an item is empty or safe to remove.")
    if report['unverified_catalog_paths']:
        lines.append(f"The catalog also refers to {report['unverified_catalog_paths']} paths not verified in this retained scope. Refresh the scan to reconcile them; they are not listed as observed contents.")
    for ancestor in report['ancestors']:
        lines.append(f"Parent context: `{ancestor['path']}`. {ancestor['reason']} Each child is assessed separately.")
    rows = [report['target']] + report['items'] if report['offset'] == 0 else report['items']
    for row in rows:
        size = row['size'] if row['size'] not in {None, 'pending'} else 'size unavailable'
        status = '' if row['status'].startswith('Not listed as sensitive') else f" {row['status'].rstrip('.')}."
        lines.append(f"**`{row['path']}` ({size})**\n{row['role']} {row['impact']}{status}")
    hierarchy = report.get('hierarchy', {})
    if report['offset'] == 0 and hierarchy.get('subfolders_observed') and hierarchy.get('file_types'):
        examples = [entry['extension'] for entry in hierarchy['file_types'][:4]
                    if entry['extension'].startswith('.')]
        if examples:
            lines.append('File types across this folder and its subfolders include '
                         + ', '.join(f'`{extension}`' for extension in examples) + '.')
    total = report['direct_count']
    if total:
        end = report['page_end']
        lines.append(f"Direct entries reviewed on this page: {report['offset'] + 1}–{end} of {total}. Nested folders need their own contents review; they are not cleared for deletion by this page.")
    elif report['target']['kind'] != 'file':
        lines.append('No direct children are available in this scan. This does not prove the live folder is empty or safe to remove.')
    if report['unresolved_on_page']:
        lines.append(f"{report['unresolved_on_page']} entries on this page have unresolved metadata and could not be explained.")
    if report['next_offset'] is not None:
        lines.append('More direct entries remain. Ask "show more review items" for the next page, or ask about a specific nested folder.')
    return '\n\n'.join(lines)
