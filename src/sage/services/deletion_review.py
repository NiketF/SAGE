"""Read-only, paged explanations of scanned contents and sensitive relatives.

No permission probe, content read, deletion action or catalog update occurs here.
An absent catalog entry is a review item, never a safety clearance.
"""
from __future__ import annotations

import ntpath
import os
import re
import sqlite3
from time import monotonic
from contextlib import closing
from collections import defaultdict
from pathlib import Path

from .known_folders import describe
from .evidence import format_bytes
from .cleanup import (
    contains_credentials, contains_software_payload, credential_path, direct_cache_allowed, verified_cache_records,
)
from .driver_protection import contains_driver_files, driver_related, driver_suite_container
from ..platform.windows.delete_access import (
    personal_folders, personal_storage_path, recycle_bin_path, registered_service_images, windows_system_path,
    wrp_file_probe, windows_service_data_paths,
)
from ..platform.windows.hardware import hardware_snapshot
from .profile import version_info
from .eligibility import operation_for, review_files
from .protection_review import collect_wrp
from .sensitive_store import VolumeIdentityMismatch, catalog_rows
from .index_location import managed_folder

PAGE_SIZE = 24
_ALL_PROTECTED = 'All files and subfolders found in this folder’s hierarchy are protected by SAGE’s cleanup policy.'


def distinct_branches(rows):
    """Prefer one whole-folder review without burying a verified descendant."""
    def parents(path):
        while (parent := ntpath.dirname(path)) != path:
            yield parent
            path = parent

    verified = {key for key, row in rows.items() if row.get('review_route') and row['verdict'] != 'Keep'}
    spans_verified = {parent for key in verified for parent in parents(key)}
    whole_reviews = {key for key, row in rows.items()
                     if row.get('whole_branch_review') and key not in spans_verified}
    return {key: row for key, row in rows.items()
            if not (key in spans_verified and row['verdict'] == 'Needs review'
                    and (row.get('directory_review') or row.get('kind') == 'folder'))
            and not any(parent in whole_reviews for parent in parents(key))}


def branch_facts(evidence, row, personal):
    """Resolve purpose and impact only for a visible shortlist row."""
    if 'branch_frn' not in row or row.get('review_impact'):
        return row
    purpose, impact = _role(evidence, {'path': row['path'], 'frn': row['branch_frn'], 'kind': row['kind']})
    is_personal = personal_storage_path(row['path'], personal)
    if is_personal:
        impact = 'Removing it loses the local copy. Check your backup first.'
    row.update(review_purpose=purpose, review_impact=impact, personal_review=is_personal)
    return row


def deletion_item_text(row, number=None):
    """Show the policy decision and its consequence as distinct sentences."""
    size = row.get('space')
    if not size or size == 'pending':
        size = 'size unavailable'
    prefix = f'{number}. ' if number is not None else ''
    path = f"`{row['path']}`"
    verdict = row['verdict']
    route = row.get('review_route')
    if row.get('direct_cleanup'):
        return f'{prefix}**{path} ({size})**\n\nYou can permanently clear the cache contents.'
    if row.get('personal_review') or row.get('directory_review'):
        detail = ' '.join(filter(None, (row.get('review_purpose'), row['review_impact'], row.get('review_explanation'))))
        label = ('Review this item before deleting it.' if row.get('review_purpose')
                 and not row['review_purpose'].startswith('Project folder:') else 'Review before removal.')
        return f'{prefix}**{path} ({size})**\n\n{label} {detail}'
    if verdict == 'Keep':
        if row.get('recycle'):
            decision = 'Keep the Recycle Bin folder. Empty it through Windows to discard its contents.'
        elif row.get('container') and number is None:
            decision = 'No. Keep this in place.'
        else:
            decision = 'You should not delete this item.'
    elif verdict == 'Removable with conditions' and route:
        if row.get('app_review') or row.get('action') == 'review_for_uninstall' or 'uninstall' in route.casefold():
            decision = 'You can uninstall this app through its supported removal method.'
        else:
            decision = 'Keep the folder itself. You can remove eligible contents through the supported cleanup method.' if row.get('contents_only') else (
                'You can use the supported removal method for this item.')
    else:
        decision = 'Review this item before deleting it. SAGE could not verify a removal method.'
    impact = row.get('review_explanation') or row.get('review_impact') or row.get('cleanup_reason')
    purpose = row.get('review_purpose') if verdict == 'Keep' and not row.get('review_explanation') else None
    heading = f"**{row['name']}** · {path} ({size})" if row.get('app_review') else f'**{path} ({size})**'
    return ' '.join(part for part in (f'{prefix}{heading}\n\n{decision}', purpose, impact, route) if part)
_PROJECT_MARKERS = {
    'pyproject.toml': ('Python project', 'Python tools use this file for project settings and build configuration.'),
    'requirements.txt': ('Python dependency setup', 'This file usually lists the packages a Python environment needs.'),
    'package.json': ('Node.js project', 'Node.js tools use this file for package details, dependencies and script definitions.'),
    'cargo.toml': ('Rust project', 'Cargo uses this manifest for Rust package details and dependencies.'),
    'go.mod': ('Go project', 'Go uses this file to identify the module and record its dependencies.'),
    'pom.xml': ('Maven project', 'Maven uses this file to configure the project build and dependencies.'),
    '.git': ('Git working tree', 'This is Git repository metadata.'),
}


def catalog_snapshot(store, volume=None):
    """Read an existing catalog without creating it or changing SQLite state."""
    if store is None:
        return [], False
    catalog_path = Path(store.db_path)
    try:
        catalog_path.stat()
    except FileNotFoundError:
        # No refusal has created a catalog yet. Distinguish an unreadable database.
        return [], None
    except OSError:
        return [], False
    try:
        with closing(sqlite3.connect(catalog_path.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            if volume is not None:
                return catalog_rows(conn, volume.drive, scan_guid=volume.volume_guid), True
            return catalog_rows(conn), True
    except VolumeIdentityMismatch:
        raise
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
    if {'.ssh', '.aws', '.azure'} & set(parts) or name in {'credentials', 'secrets', '.env'}:
        return ('Name suggests credentials or connection settings; contents were not read.',
                'Deletion may lose access or configuration. Keep until recovery and replacement credentials are confirmed.')
    if item['kind'] == 'folder' and parts[-3:] == ['appdata', 'local', 'ollama']:
        return ('Ollama can use this location for logs and downloaded updates. The scan does not establish what every child stores.',
                'Deleting the folder removes its local data. This can lose troubleshooting history or interrupt a pending update if those files are present.')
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
    if item['kind'] == 'folder' and parts[-3:-1] == ['steamapps', 'common']:
        return ('Folder in a conventional Steam library location.',
                'Removing local game files may require reinstalling the game. Check the Steam library and preserve local saves or mods first.')
    known = describe(path)
    if known and not known.get('inside'):
        return (known['what'], known['advice'])
    if item['kind'] == 'file' and name in _PROJECT_MARKERS:
        return (_PROJECT_MARKERS[name][1],
                'Removing this configuration can break builds, setup or tools that read it.')
    suffix = ntpath.splitext(name)[1]
    types = (
        ({'.pst', '.ost'}, 'Outlook mailbox data, inferred from its extension.',
         'Deleting it can lose local mail or require a server resync. Verify the mailbox and any local archive first.'),
        ({'.vhd', '.vhdx', '.vmdk'}, 'Virtual disk, inferred from its extension.',
         'Deleting it can lose the files and applications inside the disk. Verify the owning VM, container or WSL distribution.'),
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
        if windows_system_path(path, include_ancestors=True):
            return ('This volume contains the active Windows installation.',
                    'Removing Windows system files can prevent Windows from starting. Wiping the volume would also remove local apps and personal files stored there. Review individual items instead.')
        return ('This is the root of the scanned volume.',
                'Wiping the volume would remove the files stored here and can break apps or workflows that reference them. Review individual items instead.')
    if item['kind'] == 'folder':
        records = evidence.result.records
        children = evidence.result.children.get(item['frn'], ())
        names = {records[frn].name.casefold() for frn in children if frn in records}
        detected = [f'{role} (observed `{marker}`)' for marker, (role, _) in _PROJECT_MARKERS.items()
                    if marker in names]
        if detected:
            return ('Project folder: ' + '; '.join(detected) + '.',
                    'Deleting it loses source, local changes and project configuration. Preserve required code, repository state and a reproducible environment first.')
        examples = [records[frn].name for frn in children[:4] if frn in records]
        observed = ' Observed direct entries: ' + ', '.join(f'`{name}`' for name in examples) + '.' if examples else ''
        return (f"Folder containing {len(children)} scanned direct entries; exact purpose is unconfirmed." + observed,
                'Deleting the folder removes all its contents and may break apps, shortcuts or workflows that use it. Review nested folders separately.')
    return ('Exact purpose is unconfirmed from the scan metadata.',
            'Deletion loses this copy and can break anything that reads or references it. Identify its owner and recovery options first.')


def shared_component(path, *app_names):
    """Identify conventional shared component locations and registered runtime names."""
    parts = [part for part in ntpath.splitdrive(ntpath.normcase(ntpath.normpath(path)))[1].split('\\') if part]
    if parts[:2] == ['program files', 'windowsapps'] and len(parts) > 2:
        if parts[2].startswith(('microsoft.vclibs', 'microsoft.windowsappruntime')):
            return True
    if parts and parts[0] in {'program files', 'program files (x86)'}:
        if parts[1:2] == ['common files'] or parts[1:3] == ['microsoft', 'edgewebview']:
            return True
    return any(re.search(r'\bmicrosoft (?:visual c\+\+.*redistributable|edge webview2 runtime)\b', name, re.I)
               for name in app_names if name)


def _path_purpose(parts, *, windows, registered, synced):
    """Use both the name and its parent hierarchy for a concise role description."""
    if not parts:
        return None
    name = parts[-1]
    installed = parts[0] in {'program files', 'program files (x86)'}
    if installed and parts[1:3] == ['microsoft', 'edgewebview'] and name == 'msedgewebview2.exe':
        return 'Apps use this WebView2 program to show web pages and sign-in screens inside their windows.'
    if installed and parts[1:4] == ['microsoft office', 'root', 'office16'] and name == 'winword.exe':
        return 'This program starts Microsoft Word.'
    if parts[:2] == ['program files', 'windowsapps'] and len(parts) > 3 and parts[2].startswith('microsoft.vclibs'):
        return 'Some packaged Windows apps use this shared Visual C++ library to run.'
    if installed and parts[1:] == ['microsoft vs code'] and registered:
        return 'This is the installation folder for Visual Studio Code, a code editor.'
    if len(parts) == 9 and parts[0] == 'users' and parts[2:7] == [
            'appdata', 'roaming', 'mozilla', 'firefox', 'profiles']:
        if name in {'key4.db', 'logins.json'}:
            return ('Firefox uses this database to store the key it needs to read saved passwords.' if name == 'key4.db' else
                    'Firefox stores saved login entries in this file.')
    if len(parts) == 9 and parts[0] == 'users' and parts[2:7] in (
            ['appdata', 'local', 'google', 'chrome', 'user data'],
            ['appdata', 'local', 'microsoft', 'edge', 'user data']):
        if name in {'cache', 'code cache', 'gpucache'}:
            return 'The browser stores parts of websites here so they can load faster next time.'
    if synced and name.endswith('.xlsx'):
        return 'The extension indicates a spreadsheet. Its location suggests that OneDrive may sync it.'
    if windows and parts[1:3] == ['system32', 'config'] and name == 'system':
        return 'Windows uses this registry file to load system settings.'
    if windows and parts[1:2] == ['installer'] and name.endswith(('.msi', '.msp')):
        return 'This is a cached package Windows Installer uses to update, repair or remove installed software.'
    if windows and parts[1:4] == ['system32', 'driverstore', 'filerepository'] and name.endswith('.inf'):
        return 'Windows uses this setup file when it installs or configures a device driver.'
    if parts[:4] == ['programdata', 'microsoft', 'windows defender', 'platform'] and name == 'msmpeng.exe':
        return 'This program is part of Microsoft Defender Antivirus and helps scan the PC for threats.'
    if windows and parts == ['windows', 'softwaredistribution', 'download']:
        return 'Windows Update stores downloaded update packages here before installing them.'
    if len(parts) == 4 and parts[0] == 'users' and parts[2:] == ['.ollama', 'models']:
        return 'Ollama keeps downloaded local AI models in this folder.'
    if parts[-3:-1] == ['steamapps', 'common']:
        return 'This folder is in a Steam library, where Steam keeps game installation files.'
    if parts == ['windows.old']:
        return 'This folder contains files from the previous installation of Windows.'
    return None


def _supported_cleanup(evidence, entry, parts):
    """Return a conditional route and consequence for a recognized cleanup scope."""
    path = entry['path']
    relative = '\\'.join(parts)
    if windows_system_path(evidence.result.volume.drive + '\\', include_ancestors=True):
        windows_items = {
            'windows.old': "If you remove it, you won't be able to go back to the previous version of Windows.",
            'windows\\temp': 'Cleaning eligible temporary files can discard files left by setup or maintenance.',
            'windows\\softwaredistribution\\download': 'Windows may need to download update files again.',
            'windows\\minidump': 'Removing dumps loses evidence for diagnosing past crashes.',
            'windows\\memory.dmp': 'Removing the dump loses evidence for diagnosing the crash.',
            'windows\\livekernelreports': 'Removing reports loses evidence for diagnosing device or kernel problems.',
        }
        if relative in windows_items:
            return ('Use Settings > System > Storage > Temporary files if Windows offers this item.',
                    windows_items[relative])
    if len(parts) == 5 and parts[0] == 'users' and parts[2:] == ['appdata', 'local', 'temp']:
        return ('Use Windows Temporary files cleanup for eligible files.',
                'Review current work first. Applications may still use some temporary files.')
    if entry['kind'] == 'folder' and len(parts) >= 7 and parts[0] == 'users' and parts[2:4] == ['appdata', 'local']:
        profile_path = '\\'.join(parts[4:])
        if re.fullmatch(r'(?:google\\chrome|microsoft\\edge)\\user data\\[^\\]+\\(?:cache|code cache|gpucache)', profile_path):
            return ('In the browser settings, select only Cached images and files when clearing browsing data.',
                    'The browser may download site content again. Keep the whole profile and its saved data.')
    if entry['kind'] == 'folder' and len(parts) >= 3 and parts[-3:-1] == ['steamapps', 'common']:
        library = evidence.inspect(ntpath.dirname(ntpath.dirname(path)))
        if library.get('kind') == 'folder' and not library.get('is_reparse_point'):
            records = evidence.result.records
            for frn in evidence.result.children.get(library['frn'], ()):
                marker = records.get(frn)
                if marker and not marker.is_directory and re.fullmatch(
                        r'appmanifest_\d+\.acf', marker.name, re.I):
                    return ('If Steam lists this exact game as installed, uninstall it in Steam Library.',
                            'Removing the local game files makes it unavailable until reinstalled. Check local saves and mods first.')
    if parts and parts[-1] == 'models' and len(parts) == 4 and parts[0] == 'users' and parts[2] == '.ollama':
        return ('Check the installed model list in Ollama. Remove only a model you identify there using Ollama.',
                'Tools that use that model can fail until it is downloaded again. Keep the model store itself.')
    if len(parts) == 6 and parts[0] == 'users' and parts[2:] == ['appdata', 'local', 'pip', 'cache']:
        return ('Confirm the location with pip and use its cache controls.',
                'Future installations may download or rebuild packages again.')
    return None


def _cleanup_route_locations(evidence):
    """Index possible route locations once per retained hierarchy."""
    if evidence.cleanup_route_locations is not None:
        return evidence.cleanup_route_locations

    result = evidence.result
    records = result.records
    route_names = {'$recycle.bin', 'windows.old', 'temp', 'download', 'minidump',
                   'memory.dmp', 'livekernelreports', 'cache', 'code cache', 'gpucache', 'models'}
    locations = []
    for record in records.values():
        if record.name.casefold() not in route_names:
            if not record.is_directory:
                continue
            parent = records.get(record.parent_frn)
            if parent is None or parent.name.casefold() != 'common':
                continue
            library = records.get(parent.parent_frn)
            if library is None or library.name.casefold() != 'steamapps':
                continue
        current = record
        seen = set()
        while current is not None and current.frn not in seen and not (
                current.attributes & 0x400 or current.frn in result.unresolved_frns):
            if current.frn == result.root_frn:
                path = result.path_for(record.frn)
                if path:
                    locations.append((record.frn, path))
                break
            seen.add(current.frn)
            current = records.get(current.parent_frn)
    evidence.cleanup_route_locations = tuple(locations)
    return evidence.cleanup_route_locations


def review_service_snapshot(evidence):
    """Reuse readable Windows registrations while assessing and paging one scan."""
    snapshot = getattr(evidence, '_review_services', None)
    if snapshot is None or snapshot[0] <= monotonic():
        snapshot = (monotonic() + 30, registered_service_images(with_types=True))
        evidence._review_services = snapshot
    return snapshot[1]


def review_contents(evidence, scope, policy_for, *, store=None, apps=None, services=None,
                    offset=0, limit=PAGE_SIZE, changes=None, include_ranked=False, exclude_kept=False,
                    all_entries=False, cleanup_candidates=(), cancelled=lambda: False, on_status=None,
                    cache_candidates_only=False, wrp_probe=None, shortlist=False):
    """Review target and direct children; descendants remain separate review scopes.

    All direct entries, including hard links and small files, are reachable by
    offset. Catalog/service descendants are checked independently of page size.
    """
    item = evidence.inspect(scope)
    if 'error' in item:
        return {'error': item['error'], 'read_only': True}
    if changes and changes.affected(item['path']):
        return {'error': 'This location changed after the scan. Refresh before reviewing its contents.', 'read_only': True}
    volume = evidence.result.volume
    if volume.volume_guid is not None:
        from ..platform.windows.volume_identity import volume_guid
        if volume_guid(volume.drive) != volume.volume_guid:
            return {'error': 'This drive no longer matches the scanned volume. Scan it again before reviewing removal.',
                    'read_only': True}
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
    if on_status:
        on_status('Checking recorded restrictions, applications and Windows services…')
    try:
        catalog, catalog_available = catalog_snapshot(store, volume)
    except VolumeIdentityMismatch:
        return {'error': 'This drive no longer matches the scanned volume. Scan it again before reviewing removal.',
                'read_only': True}
    # A persisted restriction may describe a prior scan or an uninstalled app.
    # Resolve catalog paths through retained children without inspect's global
    # fallback; absent records must not become invented scanned descendants.
    def retained_frn(path, *, skip_links=False):
        normalized = ntpath.normcase(ntpath.normpath(path))
        root = ntpath.normcase(evidence.result.volume.drive + '\\')
        if normalized == root.rstrip('\\') or normalized == root:
            return evidence.result.root_frn
        if not normalized.startswith(root):
            return None
        current = evidence.result.root_frn
        records = evidence.result.records
        for part in normalized[len(root):].split('\\'):
            current = next((frn for frn in evidence.result.children.get(current, ())
                            if frn in records and records[frn].name.casefold() == part
                            and frn not in evidence.result.unresolved_frns), None)
            if current is None:
                return None
            if skip_links and records[current].attributes & 0x400:
                return None
        return current

    def retained(path, *, skip_links=False):
        return retained_frn(path, skip_links=skip_links) is not None
    index_root = managed_folder(evidence.result.volume.volume_guid)
    index_record = {"path": index_root, "source": "SAGE app data",
                    "reason": "SAGE uses this folder for its local scan database. Keep it while the app is running."}
    if index_root:
        catalog = [*catalog, index_record]
    relevant_catalog = [row for row in catalog if evidence.within(row['path'], item['path']) or evidence.within(item['path'], row['path'])]
    catalog = [row for row in relevant_catalog if retained(row['path'])
               and row.get('identity_status') not in {'unbound_legacy', 'unverified_volume'}]
    unverified_catalog = len(relevant_catalog) - len(catalog)
    applications = apps if apps is not None else evidence._installed_applications(full=True)
    registrations, services_complete = services if services is not None else review_service_snapshot(evidence)
    service_types = {(image, name): types[0] for image, name, *types in registrations if types}
    within = evidence.within
    # The exact data roots can be elsewhere on the system. Keep the existing
    # Defender location as a conservative fallback if its registry key is unreadable.
    active_windows = os.environ.get('SystemRoot') or os.environ.get('WINDIR') or 'C:\\Windows'
    system_drive = ntpath.splitdrive(active_windows)[0]
    program_data = os.environ.get('ProgramData') or ntpath.join(system_drive + '\\', 'ProgramData')
    program_files = os.environ.get('ProgramFiles') or ntpath.join(system_drive + '\\', 'Program Files')
    system_data_roots = (*windows_service_data_paths(),
                         ntpath.join(program_data, 'Microsoft', 'Windows Defender'),
                         ntpath.join(program_data, 'Microsoft', 'Windows'),
                         ntpath.join(program_files, 'WindowsApps'))
    hardware = hardware_snapshot()
    secondary = not windows_system_path(evidence.result.volume.drive + '\\', include_ancestors=True)
    verified_apps = [app for app in applications if app.get('location_verified') and app.get('location')]
    wrp = {'state': 'not_checked', 'files_checked': 0}
    wrp_covered = set()
    native_probe = wrp_probe if wrp_probe is not None else wrp_file_probe()
    check_wrp = os.name == 'nt' or native_probe is not None
    if check_wrp and (include_ranked or cleanup_candidates or offset == 0):
        if on_status:
            on_status('Checking Windows Resource Protection for scanned files…')
        preferred = [candidate.path for candidate in cleanup_candidates if within(candidate.path, item['path'])]
        preferred.extend(app['location'] for app in verified_apps if within(app['location'], item['path']))
        try:
            native, wrp_covered, wrp = collect_wrp(evidence, item, preferred, native_probe, cancelled)
        except InterruptedError:
            return {'error': 'The cleanup review was stopped.', 'read_only': True}
        catalog.extend(native)
    # Resolve ownership in path-depth time instead of rescanning every
    # registration for every document. Keep duplicate registrations.
    installs = defaultdict(list)
    for app in verified_apps:
        installs[ntpath.normcase(ntpath.normpath(app['location']))].append(app)
    service_images = defaultdict(list)
    for image, name, *_ in registrations:
        service_images[ntpath.normcase(ntpath.normpath(image))].append((image, name))
    restrictions = defaultdict(list)
    for row in catalog:
        restrictions[ntpath.normcase(ntpath.normpath(row['path']))].append(row)

    def ancestors_of(path):
        while True:
            yield path
            parent = ntpath.dirname(path)
            if parent == path:
                return
            path = parent

    # A Win32 service image gives us a narrow, observed place to look for
    # unregistered software. Never infer the installation root above it.
    service_folders = {}
    if include_ranked and all_entries and not cache_candidates_only and not secondary:
        for image, name, *_ in registrations:
            kind = service_types.get((image, name))
            folder = ntpath.dirname(image)
            if (not kind or not kind & 0x30 or kind & 0x0b or not within(folder, item['path'])
                    or ntpath.splitext(image)[1].casefold() != '.exe'
                    or windows_system_path(image) or hardware.match(folder)
                    or not retained(image, skip_links=True)):
                continue
            key = ntpath.normcase(ntpath.normpath(folder))
            owner = next((parent for parent in ancestors_of(key) if parent in installs), None)
            if owner is None:
                service_folders[key] = folder

    personal = personal_folders()
    cleanup_by_path = {ntpath.normcase(ntpath.normpath(candidate.path)): candidate
                       for candidate in cleanup_candidates}

    service_versions = {}

    def executable_metadata(image):
        if image not in service_versions:
            service_versions[image] = (
                version_info(image) if ntpath.splitext(image)[1].casefold() == '.exe'
                and retained(image, skip_links=True) and evidence.inspect(image).get('kind') == 'file'
                else {}
            )
        return service_versions[image]

    def sampled_program(entry):
        """Read at most two executable descriptions from nearby retained records."""
        result = evidence.result
        direct = result.children.get(entry['frn'], ())
        candidates = list(direct[:24])
        for frn in direct[:8]:
            record = result.records.get(frn)
            if record and record.is_directory and not record.attributes & 0x400:
                candidates.extend(result.children.get(frn, ())[:8])
        checked = 0
        for frn in candidates:
            record = result.records.get(frn)
            if not record or record.is_directory or not record.name.casefold().endswith('.exe'):
                continue
            executable = ntpath.splitext(record.name.casefold())[0]
            if executable.startswith(('unins', 'uninst')) or executable in {'setup', 'install', 'installer'}:
                continue
            if frn in result.unresolved_frns or record.attributes & 0x400:
                continue
            path = result.path_for(frn)
            if not path or driver_related(path, vendor_hints=False):
                continue
            info = executable_metadata(path)
            description = ' '.join((info.get('FileDescription') or '').split())[:160]
            if (description and description.casefold() != record.name.casefold()
                    and not re.search(r'\b(?:setup|uninstall(?:er)?|installer)\b', description, re.I)):
                return {'name': record.name, 'description': description, 'product': info.get('ProductName') or ''}
            checked += 1
            if checked == 2:
                break
        return None
    def explain(entry, *, review_only=False):
        path = entry['path']
        path_key = ntpath.normcase(ntpath.normpath(path))
        file = entry['kind'] == 'file'
        own = restrictions.get(path_key, ())
        if index_root and not own and within(path, index_root):
            own = [index_record]
        nested = [] if file or review_only else [row for row in catalog if within(row['path'], path)
                                  and ntpath.normcase(row['path']) != path_key]
        owners = [app for key in ancestors_of(path_key) for app in installs.get(key, ())]
        managed = any(app.get('system_component') or app.get('no_remove') or app.get('child_or_update') for app in owners)
        dependencies = (service_images.get(path_key, ()) if file or review_only else
                        [(image, name) for image, name, *_ in registrations if within(image, path)])
        policy = policy_for(path)
        if not review_only:
            role, impact = _role(evidence, entry)
        parts = [part for part in ntpath.splitdrive(path_key)[1].split('\\') if part]
        exact_apps = [app for app in owners if ntpath.normcase(ntpath.normpath(app['location'])) == path_key]
        nested_apps = [] if file or review_only else [app for app in verified_apps if within(app['location'], path)
                       and ntpath.normcase(ntpath.normpath(app['location'])) != path_key]
        hardware_component = hardware.match(path)
        driver = (bool(hardware_component)
                  or driver_related(path, *(owner['name'] for owner in owners), vendor_hints=False)
                  or ('installer2' in parts and driver_related(path)))
        application_area = policy['category'] == 'application_removal_review'
        if application_area or exact_apps or include_ranked:
            driver = driver or any((service_types.get((image, name)) or 0) & 0x0b
                                   or driver_related(image, name, vendor_hints=False) for image, name in dependencies)
        package_area = parts[:2] == ['program files', 'windowsapps']
        shared_runtime = shared_component(path, *(owner['name'] for owner in owners))
        sensitive_windows = (
            windows_system_path(path) and parts[1:2] in (
                ['system32'], ['syswow64'], ['winsxs'], ['installer'], ['systemapps']
            )
            or parts[:3] == ['programdata', 'microsoft', 'windows defender']
        )
        if ((exact_apps or (dependencies and (application_area or path_key in service_folders)))
                and not driver and not entry.get('is_reparse_point')
                and not (package_area or shared_runtime or managed or own or nested or sensitive_windows)):
            driver = contains_driver_files(evidence.result, entry['frn'], vendor_hints=False)
        synced = any(part == 'onedrive' or part.startswith('onedrive - ') for part in parts)
        personal_data = personal_storage_path(path, personal)
        cleanup = None if entry.get('is_reparse_point') or personal_data else _supported_cleanup(evidence, entry, parts)
        candidate = cleanup_by_path.get(path_key)
        software_on_secondary = secondary and bool(
            owners or nested_apps or dependencies
            or ((cleanup or entry['kind'] == 'file') and contains_software_payload(evidence.result, entry['frn']))
        )
        recycle = recycle_bin_path(path)
        credential_target = credential_path(path)
        credential = (credential_target or bool(
            cleanup and entry['kind'] == 'folder' and contains_credentials(evidence.result, entry['frn'])))
        system_data = (not review_only
                       and any(within(path, root) or within(root, path) for root in system_data_roots))
        protected = (driver or credential or own or nested or managed or shared_runtime or sensitive_windows or recycle
                     or system_data
                     or policy['category'] == 'system_managed' or package_area)
        software_products = set()
        software_services = []
        app_publisher = (exact_apps[0].get('publisher') or '').strip().casefold() if len(exact_apps) == 1 else ''
        if (dependencies and not protected and not personal_data and entry['kind'] == 'folder'
                and not entry.get('is_reparse_point') and not windows_system_path(path)
                and (exact_apps or application_area and not secondary or path_key in service_folders)):
            for image, name in dependencies:
                service_type = service_types.get((image, name))
                if service_type is not None and not service_type & 0x30:
                    continue
                info = executable_metadata(image)
                product = ' '.join((info.get('ProductName') or '').split())[:120]
                publisher = (info.get('CompanyName') or '').strip()
                if (product and publisher and not windows_system_path(image)
                        and not driver_related(image, name, product, publisher)
                        and not driver_related(ntpath.join(ntpath.dirname(image), publisher))
                        and (not app_publisher or publisher.casefold() == app_publisher)
                        and publisher.casefold() not in {'microsoft', 'microsoft corporation'}):
                    software_products.add(product)
                    software_services.append({
                        'path': image, 'name': name, 'product': product,
                        'description': ' '.join((info.get('FileDescription') or '').split())[:160],
                    })
        optional_service_app = (
            services_complete and len(exact_apps) == len(owners) == 1 and not nested_apps
            and bool(dependencies) and len(software_services) == len(dependencies)
            and bool(app_publisher)
            and (hardware.service_ownership is None
                 or hardware.services_owned_by(path, [name for _, name in dependencies]))
            and exact_apps[0].get('uninstall_available') and exact_apps[0].get('uninstall_string')
        )
        linked = entry.get('is_reparse_point')
        registered = (len(exact_apps) == len(owners) == 1 and not nested_apps
                      and entry['kind'] == 'folder' and exact_apps[0].get('uninstall_available')
                      and exact_apps[0].get('uninstall_string'))
        service_review = bool(dependencies) and len(software_services) == len(dependencies)
        blocked = (protected or '.git' in parts or (software_on_secondary and not optional_service_app)
                   or (bool(dependencies) and not service_review))
        cache = (candidate and not (blocked or linked or personal_data or synced or dependencies or nested_apps)
                 and direct_cache_allowed(candidate) and catalog_available is not False
                 and services_complete and evidence.result.sizes_complete
                 and (not check_wrp or entry['frn'] in wrp_covered)
                 and (os.name != 'nt' or volume.volume_guid is not None)
                 and not any(within(path, row['path']) for row in catalog
                             if policy_for(row['path'])['category'] != 'container_review_children')
                 and verified_cache_records(evidence.result, entry['frn']))
        suite_container = not file and driver_suite_container(parts)
        operation = operation_for(
            protected=blocked or suite_container, linked=linked, personal=personal_data or synced,
            has_services=bool(dependencies), service_app=optional_service_app,
            registered=registered, owned=bool(owners), cache=cache, managed_cleanup=cleanup,
            container=policy['category'] == 'container_review_children')
        if review_only:
            return operation
        verdict = {'keep': 'Keep', 'review': 'Needs review'}.get(operation, 'Removable with conditions')
        app_review = operation == 'uninstall'
        direct_cleanup = operation == 'clear_cache'
        contents_only = direct_cleanup
        route = cleanup_reason = None
        if operation == 'keep':
            if credential:
                if credential_target:
                    impact = ('The target name suggests credential or configuration data. If it contains active credentials, '
                              'removing it could make you lose access to an account or service. The scan did not verify its contents.')
                else:
                    impact = ('Some names inside this folder match credential or configuration patterns. '
                              'The scan did not verify active credentials or account impact. Review the contents individually.')
            if dependencies and cleanup and entry['kind'] != 'drive':
                impact = 'Keep this item while Windows has a service or driver registered here.'
        elif software_products:
            role = 'A registered service here reports that it supports ' + ', '.join(sorted(software_products)[:3]) + '.'
            impact = 'Deleting the folder directly can break that software and leave the service registered.'
            if app_review:
                route = 'If you no longer need this software, uninstall it through Windows Installed apps.'
            else:
                impact += ' An uninstall route for this folder is unverified.'
        elif direct_cleanup:
            route = 'Clear only the cache contents.'
        elif operation == 'managed_cleanup':
            route, impact = cleanup
            contents_only = (entry['kind'] == 'folder' and parts != ['windows.old']
                             and parts[-3:-1] != ['steamapps', 'common'])
        elif app_review:
            route = 'Uninstall it through Windows Installed apps or its registered uninstaller. Keep the folder intact until then.'
            if not services_complete:
                route += ' Some service records were unavailable. Check dependencies before uninstalling.'
        elif candidate and not (personal_data or owners or synced or dependencies or nested_apps):
            cleanup_reason = candidate.reason
        if personal_data and verdict != 'Keep':
            impact += ' Personal storage is excluded from cleanup.'
        if recycle:
            impact = 'Windows keeps items here so you can restore them. Emptying the Recycle Bin removes that option.'
        if software_on_secondary and not protected and not software_services:
            impact += ' This location has evidence of installed software, a service, or runnable program files. Keep it out of cleanup.'
        if shared_runtime:
            role = 'This location can hold a shared application runtime or components.'
            impact = 'Removing these files can break features in multiple apps. Keep the components together.'
        elif sensitive_windows and not driver:
            if parts[1:] == ['system32', 'config', 'system']:
                impact = 'Windows uses this file to load system settings. Removing it can prevent Windows from starting.'
            elif parts[1:3] == ['system32', 'config']:
                impact = 'This is part of the Windows registry storage. Removing it can disrupt Windows settings, sign-in, or startup.'
            elif parts[1:2] == ['installer']:
                impact = 'Windows uses these files to repair, update, or uninstall installed apps. Removing them can break those operations.'
            elif parts[1:2] == ['winsxs']:
                impact = 'Windows uses these components for updates and repairs. Removing them can break both.'
            elif parts[:3] == ['programdata', 'microsoft', 'windows defender']:
                impact = 'Removing these files can disrupt Microsoft Defender and leave the PC without its normal protection.'
            else:
                impact = 'Removing these Windows files can stop a Windows feature from working.'
        elif system_data and entry['kind'] not in {'drive'}:
            role = 'This location is part of, or contains, Windows-managed application or service data.'
            impact = 'Removing it can disrupt Windows features or security. Keep it in place.'
        elif suite_container:
            role = 'This is a graphics software suite folder.'
            impact = 'Keep the whole folder in place. Review eligible subfolders individually.'
        elif synced:
            role = 'The path suggests a OneDrive folder. The scan does not verify current sync state.'
            impact = 'Deleting a synced item can remove it from other devices. Check sync and use OneDrive Free up space if you want to keep the online copy.'
        if package_area and not shared_runtime:
            impact = 'Windows manages installed packages here. Removing files directly can break the owning app. ' + impact
        known = describe(path) if (application_area or software_on_secondary) and not route and not dependencies else None
        if known and impact == known['advice']:
            impact = 'Deleting the files directly could break software that uses them.'
        if nested_apps:
            if not dependencies and not owners:
                role = 'This is a parent folder shared by registered software.'
            impact += ' This folder contains registered installations. Review each app separately.'
        elif (verdict == 'Needs review' and entry['kind'] == 'folder' and not exact_apps and not dependencies
              and policy['category'] == 'application_removal_review' and not entry.get('is_reparse_point')):
            if role == 'An installed application.':
                role = 'This folder is in an application install area. The available registration data does not identify its owner.'
                impact = 'Removing its files directly could break any software that uses them.'
            impact += ' No supported uninstall route was verified for this folder.'

        if driver and entry['kind'] != 'drive':
            status = 'Keep for device support'
            role = ('Windows device or service records link this item to hardware.'
                    if hardware_component else
                    'The path, file type or app registration indicates a driver, driver package or related data.')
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
            if not sensitive_windows and not shared_runtime:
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
                impact += f" Workflows that use {owner['name']} may stop working."
                if not secondary and (route or not exact_apps):
                    impact += " Use the app's supported uninstaller if you remove the app."
        if nested:
            impact += f" Contains {len(nested)} catalogued sensitive descendant(s), including " + ', '.join(f"`{row['path']}`" for row in nested[:3]) + '. Do not delete the whole folder.'
        if software_services:
            locations = ', '.join(f"{service['name']} at `{service['path']}`" for service in software_services[:3])
            impact += ' Registered service locations: ' + locations + '.'
        elif dependencies:
            impact += ' Windows registers services or drivers here: ' + ', '.join(name for _, name in dependencies[:5]) + '. Removing their files can stop those components. Do not delete the whole folder.'
        purpose = _path_purpose(parts, windows=windows_system_path(path), registered=bool(exact_apps),
                                synced=synced)
        if purpose and parts[4:7] == ['mozilla', 'firefox', 'profiles']:
            impact = 'Removing it can make your locally saved Firefox passwords unavailable.'
        elif purpose and parts[-1] == 'winword.exe':
            impact = 'Removing it can stop Word from opening. Use Office repair if it is broken or Installed apps to remove the Office installation.'
        elif purpose and parts[-1] == 'system':
            impact = 'Removing this file can prevent Windows from starting.'
        elif purpose and parts[1:2] == ['installer']:
            impact = 'Removing it can prevent the affected app from updating, repairing, or uninstalling.'
        elif purpose and exact_apps and route and parts[1:] == ['microsoft vs code']:
            impact = 'Removing it takes away the installed editor. Keep any settings you need and make sure you have saved your work.'
        shared = entry.get('shared_storage') or {}
        if shared:
            impact += ' Storage is shared through hard links; removing this path may recover no space.'
        child_records = evidence.result.records
        direct = evidence.result.children.get(entry['frn'], ()) if not entry.get('is_reparse_point') else ()
        examples = [child_records[frn].name + ('\\' if child_records[frn].is_directory else '')
                    for frn in direct[:4] if frn in child_records and frn not in evidence.result.unresolved_frns]
        app_details = tuple((app['name'], ' '.join((app.get('description') or '').split())[:180])
                            for app in (exact_apps or nested_apps[:3]))
        program = (sampled_program(entry) if all_entries and (application_area or exact_apps) and direct
                   and verdict != 'Keep' and not software_services and not personal_data
                   and not any(description for _, description in app_details) else None)
        return {'managed': managed, 'recycle': recycle, 'contains_installations': bool(nested_apps),
                'container': policy['category'] == 'container_review_children' or windows_system_path(path) and len(parts) == 1,
                'operation': operation, 'program_evidence': program, 'path': path, 'kind': entry['kind'], 'size': entry.get('allocated_display', 'pending'),
                'allocated': entry.get('allocated_bytes'),
                'app_review': app_review,
                'status': status, 'verdict': verdict, 'removal_route': route, 'contents_only': contents_only,
                'role': purpose or role, 'purpose': purpose, 'impact': impact, 'cleanup_reason': cleanup_reason,
                'driver_related': driver, 'sensitive_descendants': len(nested), 'service_dependencies': len(dependencies),
                'credential_name_evidence': ('target' if credential_target else 'descendant') if credential else None,
                'software_review': bool(software_services), 'personal_data': personal_data,
                'software_services': software_services[:3],
                'contents_examples': examples, 'contents_count': len(direct),
                'application_details': app_details,
                'installed_owner': {'name': owners[0]['name'], 'path': owners[0]['location']} if owners else None,
                'read_only': True, 'direct_cleanup': bool(direct_cleanup)}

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
    children = [] if (cache_candidates_only or item.get('is_reparse_point') or item['kind'] == 'file') else list(evidence.result.children.get(item['frn'], ()))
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
    if all_entries and not shortlist:
        limit = len(children)
    rows = []
    checked = {}
    direct_operations = {}
    unresolved = 0
    page_end = offset
    scan_limit = 0 if shortlist else limit * 4 if exclude_kept else limit
    for frn in children[offset:offset + scan_limit]:
        if cancelled():
            return {'error': 'The cleanup review was stopped.', 'read_only': True}
        page_end += 1
        if frn not in records or frn in evidence.result.unresolved_frns:
            unresolved += 1
            continue
        entry = evidence._entry(records[frn])
        if 'error' in entry:
            unresolved += 1
        else:
            row = explain(entry)
            checked[frn] = row['verdict']
            direct_operations[frn] = row['operation']
            if not exclude_kept or (row['verdict'] != 'Keep' and not row['personal_data']):
                rows.append(row)
                if len(rows) == limit:
                    break
    next_offset = page_end if not shortlist and page_end < len(children) else None
    all_protected = False
    if (not shortlist and all_entries and item['kind'] == 'folder' and children and offset == 0
            and next_offset is None and not unresolved and not evidence.result.skipped_records
            and all(verdict == 'Keep' for verdict in checked.values())):
        pending = list(children)
        visited = {item['frn']}
        while pending:
            if cancelled():
                return {'error': 'The cleanup review was stopped.', 'read_only': True}
            frn = pending.pop()
            record = records.get(frn)
            if (frn in visited or record is None or frn in evidence.result.unresolved_frns
                    or record.attributes & 0x400):
                break
            visited.add(frn)
            if frn not in checked or changes:
                entry = evidence._entry(record)
                if ('error' in entry or (changes and changes.affected(entry['path']))
                        or (frn not in checked and explain(entry)['verdict'] != 'Keep')):
                    break
            if record.is_directory:
                pending.extend(evidence.result.children.get(frn, ()))
        else:
            all_protected = True
    ranked = []
    if include_ranked:
        if on_status:
            on_status('Checking supported cleanup and uninstall options…')
        candidate_paths = [candidate.path for candidate in cleanup_candidates]
        if not cache_candidates_only:
            candidate_paths.extend(path for _, path in _cleanup_route_locations(evidence))
            candidate_paths.extend(app['location'] for app in verified_apps)
            candidate_paths.extend(service_folders.values())
        possible = {ntpath.normcase(ntpath.normpath(path)): path for path in candidate_paths}
        reviewed_by_path = {ntpath.normcase(row['path']): row for row in rows}
        for key, path in possible.items():
            if cancelled():
                return {'error': 'The cleanup review was stopped.', 'read_only': True}
            if (not within(path, item['path']) or key == ntpath.normcase(item['path'])
                    or (changes and changes.affected(path)) or not retained(path, skip_links=True)
                    or any(within(row['path'], path) or (within(path, row['path'])
                        and policy_for(row['path'])['category'] != 'container_review_children') for row in catalog)):
                continue
            reviewed = reviewed_by_path.get(key)
            if reviewed is None:
                entry = evidence.inspect(path)
                if 'error' in entry:
                    continue
                reviewed = explain(entry)
            if (reviewed['verdict'] == 'Removable with conditions' and reviewed['removal_route']
                    or reviewed['verdict'] == 'Needs review' and
                    (key in cleanup_by_path or reviewed['software_review'] and all_entries)):
                ranked.append(reviewed)
    if (secondary and item['kind'] == 'folder' and (all_entries or target['verdict'] == 'Needs review')
            and not target.get('installed_owner') and not item.get('is_reparse_point')):
        excluded = {ntpath.normcase(row['path']) for row in ranked}
        target['program_examples'] = [
            name for name in evidence.program_file_examples(item, excluded)
            if not driver_related(name) and not (changes and changes.affected(name))
        ]
    directory_reviews = []
    excluded_folders = set()
    whole_projects = set()
    if not shortlist and include_ranked and all_entries and children and item['kind'] == 'folder':
        if on_status:
            on_status('Checking nested folders for system, service and device dependencies…')
        from .eligibility import directory_inventory
        restricted = {key for key, entries in restrictions.items()
                      if policy_for(entries[0]['path'])['category'] != 'container_review_children'}
        covered = {ntpath.normcase(row['path']) for row in ranked}
        spans_verified = {parent for row in ranked if row['removal_route']
                          for parent in ancestors_of(ntpath.normcase(row['path']))}
        contains_protected = {parent for path in (*service_images, *restricted, *installs)
                              for parent in ancestors_of(path)}
        try:
            for folder, unsafe in directory_inventory(evidence.result, item['frn'], cancelled,
                                                       separate=lambda path: policy_for(path)['category'] == 'container_review_children'):
                path = evidence.result.path_for(folder.frn)
                if not path:
                    continue
                key = ntpath.normcase(path)
                if unsafe or hardware.match(path) or any(parent in restricted for parent in ancestors_of(key)):
                    excluded_folders.add(key)
                    continue
                if key in covered or key in contains_protected or (changes and changes.affected(path)):
                    continue
                if windows_system_path(path) or any(parent in installs for parent in ancestors_of(key)):
                    continue
                direct = evidence.result.children.get(folder.frn, ())
                project = not secondary and key not in spans_verified and any(
                    records[f].name.casefold() in _PROJECT_MARKERS for f in direct if f in records)
                existing = reviewed_by_path.get(key)
                if existing and not existing.get('personal_data'):
                    if project and existing['verdict'] == 'Needs review':
                        existing['whole_branch_review'] = True
                        whole_projects.add(folder.frn)
                    continue
                entry = evidence._entry(folder)
                if 'error' in entry or explain(entry, review_only=True) != 'review':
                    continue
                if project:
                    whole_projects.add(folder.frn)
                examples = [records[f].name for f in direct[:3] if f in records]
                impact = f"Contains {len(direct):,} direct entries."
                if examples:
                    impact += " Examples include " + ', '.join(examples) + "."
                if any(records[f].name.casefold().endswith(('.exe', '.dll')) for f in direct if f in records):
                    impact += " Program files are present. Removing this folder may stop the software from opening or updating."
                elif project:
                    impact += " Project files are present. You could lose local changes and build configuration."
                elif direct:
                    impact += " You could lose the local copies and break apps or shortcuts that rely on this location."
                else:
                    impact += " No children were recorded. An app may still expect this path to exist."
                directory_reviews.append(dict(path=path, name=folder.name, allocated=entry.get('allocated_bytes'),
                    space=entry.get('allocated_display'), review_impact=impact, directory_review=True,
                    whole_branch_review=project, verdict='Needs review', review_verdict='Needs review'))
        except InterruptedError:
            return {'error': 'The cleanup review was stopped.', 'read_only': True}
        ranked = [row for row in ranked if ntpath.normcase(row['path']) not in excluded_folders]
    if shortlist and children and not windows_system_path(item['path']):
        from .eligibility import review_branches

        if on_status:
            on_status('Separating cleanup candidates from protected branches.')
        scan = evidence.result
        # Resolve authoritative evidence to retained identities once. A newer
        # path that is absent from the snapshot cannot protect an unrelated item.
        exact_restrictions = set()
        protected_paths = [index_root] if index_root else []
        for row in catalog:
            path = row['path']
            if not within(path, item['path']):
                continue
            frn = retained_frn(path)
            if frn is None or policy_for(path)['category'] == 'container_review_children':
                continue
            if records[frn].is_directory:
                exact_restrictions.add(frn)
            else:
                protected_paths.append(path)
        protected_paths.extend(system_data_roots)
        protected_paths.extend(detail[0] for detail in hardware.components.values())
        protected_paths.extend(image for (image, name), kind in service_types.items()
                               if kind and kind & 0x0b)
        protected_paths.extend(app['location'] for app in verified_apps
                               if app.get('system_component') or app.get('no_remove') or app.get('child_or_update')
                               or driver_related(app['location'], app['name'], vendor_hints=False))
        # The installed OS is not a generic review branch. Its supported
        # cleanup routes, if any, are already assessed above.
        for frn in scan.children.get(scan.root_frn, ()):
            path = scan.path_for(frn)
            if path and (windows_system_path(path) or policy_for(path)['category'] == 'system_managed'
                         or recycle_bin_path(path)):
                protected_paths.append(path)
        scope_path = item['path']
        protected = {frn for path in protected_paths if within(path, scope_path)
                     if (frn := retained_frn(path)) is not None}
        boundaries = {frn for row in ranked if (frn := retained_frn(row['path'])) is not None}
        separate = {frn for path in (*installs, *service_folders)
                    if within(path, scope_path) and (frn := retained_frn(path)) is not None}

        known_personal_roots = {ntpath.normcase(ntpath.normpath(path)) for path in personal}

        def split(record):
            path = scan.path_for(record.frn)
            if not path:
                return False
            key = ntpath.normcase(ntpath.normpath(path))
            if (record.frn in exact_restrictions or key in known_personal_roots
                    or personal_storage_path(path, ()) and not personal_storage_path(ntpath.dirname(path), ())):
                return True
            parts = key.split('\\')[1:]
            # Containers group independent apps or profiles. They are not a
            # removable unit, even when nothing beneath them is system-critical.
            profile_container = (len(parts) in (3, 4, 5) and parts[:1] == ['users']
                                 and parts[2:3] == ['appdata']
                                 and (len(parts) == 3
                                      or len(parts) == 4 and parts[-1] in ('local', 'locallow', 'roaming')
                                      or len(parts) == 5 and parts[-1] in ('programs', 'packages')))
            return profile_container or policy_for(path)['category'] == 'container_review_children'

        def hidden(record):
            path = scan.path_for(record.frn)
            return not path or (changes and changes.affected(path)) or not evidence._allocated(record) or (
                policy_for(path)['category'] == 'system_managed' or shared_component(path)
                or recycle_bin_path(path))

        try:
            branches = () if any(within(scope_path, path) for path in protected_paths) else review_branches(
                scan, item['frn'], protected, boundaries, cancelled,
                split=split, hidden=hidden, separate=separate | exact_restrictions)
            for record in branches:
                path = scan.path_for(record.frn)
                allocated = evidence._allocated(record)
                kind = 'folder' if record.is_directory else 'file'
                directory_reviews.append({'path': path, 'name': record.name, 'allocated': allocated,
                    'space': format_bytes(allocated), 'kind': kind, 'branch_frn': record.frn,
                    'directory_review': True, 'verdict': 'Needs review', 'review_verdict': 'Needs review'})
        except InterruptedError:
            return {'error': 'The cleanup review was stopped.', 'read_only': True}
    if ranked or directory_reviews:
        all_protected = False
    reviews = []
    if not shortlist and include_ranked and all_entries and children and not windows_system_path(item['path']):
        if on_status:
            on_status(f'{len(ranked)} cleanup or software candidates found. Checking nested files and projects…')
        blocked_roots = set(installs)
        blocked_roots.update(key for key, rows_for_path in restrictions.items()
                             if policy_for(rows_for_path[0]['path'])['category'] != 'container_review_children')
        try:
            for record, impact in review_files(evidence, item['frn'], _PROJECT_MARKERS, personal, cancelled,
                                               skip_roots=whole_projects if not secondary else frozenset()):
                path = evidence.result.path_for(record.frn)
                if (windows_system_path(path) or (changes and changes.affected(path))
                        or any(key in blocked_roots for key in ancestors_of(ntpath.normcase(path)))):
                    continue
                entry = evidence._entry(record)
                if 'error' in entry:
                    continue
                operation = direct_operations.get(record.frn) or explain(entry, review_only=True)
                if operation == 'review':
                    reviews.append(dict(path=path, name=record.name, allocated=entry.get('allocated_bytes'),
                        space=entry.get('allocated_display'), review_impact=impact,
                        personal_review=True, verdict='Needs review'))
        except InterruptedError:
            return {'error': 'The cleanup review was stopped.', 'read_only': True}
        if reviews:
            all_protected = False
    if volume.volume_guid is not None and volume_guid(volume.drive) != volume.volume_guid:
        return {'error': 'This drive no longer matches the scanned volume. Scan it again before reviewing removal.',
                'read_only': True}
    protection_evidence = [
        {'path': row['path'], 'source': row.get('source', 'catalog'), 'reason': row.get('reason', ''),
         'volume_guid': volume.volume_guid}
        for row in catalog[:PAGE_SIZE]
    ]
    protection_evidence.extend(
        {'path': detail[0], 'source': 'windows_hardware', 'reason': detail[3],
         'volume_guid': volume.volume_guid}
        for key, detail in hardware.components.items() if within(key, item['path']) and retained(key)
    )
    return {'directory_reviews': directory_reviews, 'excluded_folders': sorted(excluded_folders),
            'protection_evidence': protection_evidence, 'wrp_coverage': wrp,
            'personal_reviews': reviews, 'scope': item['path'], 'target': target, 'ancestors': ancestors, 'items': rows,
            'ranked_cleanup': ranked,
            **({'ranked_protected_paths': [row['path'] for row in catalog
                  if policy_for(row['path'])['category'] != 'container_review_children']} if include_ranked else {}),
            'offset': offset, 'next_offset': next_offset, 'direct_count': len(children),
            'all_entries': all_entries, 'shortlist': shortlist,
            'all_protected': all_protected,
            'page_end': min(page_end, len(children)), 'exclude_kept': exclude_kept,
            'skipped_scan_records': evidence.result.skipped_records,
            'unverified_catalog_paths': unverified_catalog,
            'unresolved_on_page': unresolved, 'catalog_available': bool(catalog_available),
            'services_complete': services_complete, 'read_only': True}


def service_location_links(rows):
    """Offer Explorer navigation for a small set of verified service executables."""
    by_path = {}
    for row in rows:
        for service in row.get('software_services', ()):
            path = service['path']
            by_path.setdefault(path, {'label': f"Show {service['name']} in Explorer", 'reveal_path': path})
            if len(by_path) == 3:
                return list(by_path.values())
    return list(by_path.values())


def brief_review(report, *, contents=False, explanation='', option_page=()):
    """Lead with a plain-language answer and leave scan detail to the full review."""
    target = report['target']
    if contents:
        if report.get('all_protected'):
            return f"**No cleanup suggestions for `{target['path']}`.** {_ALL_PROTECTED}"
        options = report.get('removal_options', [])
        candidates = [row for row in report['items'] if row['verdict'] == 'Removable with conditions']
        route = target['removal_route']
        decision = ('Yes, there are options to review.' if options or candidates or route else
                    'No, I found no verified removal option here.')
        lines = [f"**{decision}** I checked `{target['path']}`."]
        if target.get('installed_owner'):
            owner = target['installed_owner']
            lines.append(f"This location belongs to **{owner['name']}** at `{owner['path']}`. {target['impact']}")
        if explanation:
            lines.append(explanation)
        if route and not options:
            lines.append(f"{target['impact']} {route}")
        lines.extend(option_page)
        if report.get('all_entries'):
            listed = {ntpath.normcase(row['path']) for row in options}
            remaining = [row for row in report['items'] if row['verdict'] != 'Keep' and not row['personal_data']
                         and ntpath.normcase(row['path']) not in listed]
            if remaining:
                lines.append('**Remaining entries to review**')
                lines.extend(_entry_review_text(row) for row in remaining)
            elif not options and not candidates:
                lines.append('No additional direct entries qualified for review in the retained scan. '
                             'You can ask about a specific subfolder to review its contents.')
            excluded = sum(row['verdict'] == 'Keep' or row['personal_data'] for row in report['items'])
            if excluded:
                lines.append(f'Excluded {excluded:,} protected or personal entries from these suggestions.')
            if report['unresolved_on_page']:
                lines.append(f"{report['unresolved_on_page']:,} direct entries could not be evaluated from the scan.")
            if windows_system_path(target['path']):
                lines.append('Use Windows Storage cleanup for the contents it offers. Removing system files directly can break Windows.')
            return '\n\n'.join(lines)
        if report.get('separate_listing') and report['direct_count']:
            count = report['direct_count']
            entries = 'entry' if count == 1 else 'entries'
            lines.append(f'The scan found {count:,} direct {entries}. Use **Show folder review** to see each '
                         'entry and why it is kept, needs review, or has a supported removal route.')
            if target['kind'] == 'folder':
                software = [row for row in report['items'] if row['software_review'] and row['verdict'] != 'Keep'][:3]
                if software:
                    lines.append('**Optional software to review**')
                    lines.extend(_entry_review_text(row) for row in software)
                pending = [row for row in report['items'] if row['verdict'] == 'Needs review'
                           and not row['software_review'] and not row['personal_data']][:3]
                if pending:
                    lines.append('**Other entries that need review**')
                    lines.extend(_entry_review_text(row) for row in pending)
                lines.append('Use **Show remaining entries** for the list with entries marked Keep excluded. '
                             'Review entries explain the impact before you decide whether to remove software.')
        if not options:
            for row in candidates[:2]:
                lines.append(f"- **{ntpath.basename(row['path'])}** · {row['impact']} {row['removal_route']}")
        if windows_system_path(target['path']) and not explanation:
            lines.append('Use Windows Storage cleanup for the contents it offers. Removing Windows files directly can break startup or updates.')
        return '\n\n'.join(lines)

    verdict = target['verdict']
    heading = {
        'Keep': 'No. Keep this in place.',
        'Needs review': "No, I can't recommend deleting it yet.",
        'Removable with conditions': 'Yes, with the conditions below.',
    }[verdict]
    if recycle_bin_path(target['path']):
        heading = 'No. Keep the Recycle Bin folder.'
    if target.get('software_review'):
        heading = 'Keep the folder intact. Consider removing the software if you no longer need it.'
    if target['contents_only']:
        heading = 'No. Keep the folder itself. You can review its contents for cleanup.'
    lines = [f"**{heading}** `{target['path']}`"]
    if explanation:
        lines.append(' '.join(explanation.split()))
        if target['verdict'] == 'Keep':
            lines.append(target['impact'])
    else:
        lines.extend([target['purpose'] or target['role'], target['impact']])
    if target['removal_route']:
        lines.append(target['removal_route'])
    return '\n\n'.join(lines)


def _entry_review_text(row):
    size = row['size'] if row['size'] not in {None, 'pending'} else 'size unavailable'
    lines = [f"**`{row['path']}` ({size})** · {row['verdict']}"]
    names = row.get('contents_examples', ())
    if names:
        entries = 'entry' if row['contents_count'] == 1 else 'entries'
        lines.append(f"The scan found {row['contents_count']:,} direct {entries}, including "
                     + ', '.join(f'`{name}`' for name in names) + '.')
    role, impact = recommendation_explanation(row)
    if not (names and role.startswith('Folder containing')):
        lines.append(role)
    lines.append(impact)
    if row['removal_route']:
        lines.append(row['removal_route'])
    elif row.get('software_services') and row['verdict'] != 'Keep':
        lines.append('Check the owning app’s removal instructions. An uninstall route was not verified here.')
    return lines[0] + '\n\n' + ' '.join(lines[1:])


def recommendation_explanation(row):
    """Explain the observed product or service while preserving the policy verdict."""
    if row.get('cleanup_reason'):
        return row['role'], row['cleanup_reason']
    if row['verdict'] == 'Keep' or row.get('purpose') or row.get('contents_only'):
        return row['role'], row['impact']
    services = row.get('software_services', ())
    if services:
        purposes, effects = [], []
        for service in services:
            name, product, description = service['name'], service['product'], service['description']
            if description and description.casefold() not in {name.casefold(), product.casefold()}:
                purposes.append(f'{name} is a service for {product}. Its executable description is “{description}”.')
                if re.search(r'\b(?:updat(?:e|es|er|ing)|patch(?:es|ing)?)\b', description, re.I):
                    effects.append(f'{product} may stop receiving updates through {name}.')
                elif re.search(r'\b(?:sync|synchroniz\w*|synchronis\w*)\b', description, re.I):
                    effects.append(f'{product} may stop synchronizing data through {name}. '
                                   f'The service describes this work as “{description}”.')
                elif re.search(r'\bbackups?\b', description, re.I):
                    effects.append(f'{product} may stop making backups through {name}.')
                else:
                    effects.append(f'Removing these files could stop {name} from providing that function in {product}.')
            else:
                purposes.append(f'{name} is a service for {product}. Its specific function could not be verified.')
                effects.append(f'{product} could lose access to {name}.')
        return ' '.join(purposes), ' '.join(effects) + ' Windows may still try to start the service.'
    apps = row.get('application_details', ())
    program = row.get('program_evidence')
    if apps and any(description for _, description in apps):
        purposes = [f'{name} — {description.rstrip(".")}.' if description else
                    f'{name} is installed here. Its function is unverified.' for name, description in apps]
        affected = ', '.join(name for name, _ in apps)
        functions = ', '.join(f'“{description.rstrip(".")}” in {name}' for name, description in apps if description)
        impact = f'Deleting this folder can stop {affected} from working. You could lose access to {functions}.'
        if len(apps) == 1 and row.get('removal_route'):
            impact = f'Uninstalling {affected} removes this capability from the PC: {functions}.'
        return ' '.join(purposes), impact
    if program:
        product = program.get('product') or (apps[0][0] if len(apps) == 1 else '')
        owner = f' in {product}' if product else ''
        description = program['description']
        return (f"`{program['name']}`{owner} is described by Windows file metadata as “{description}”.",
                f"Deleting this item can stop `{program['name']}` and interrupt its “{description}” function.")
    if apps:
        names = ', '.join(name for name, _ in apps)
        return (f'{names} uses this location. The scan could not identify which features it stores here.',
                f'Deleting these files can stop {names} from working. Review the individual app before removal.')
    names = row.get('contents_examples', ())
    if names and row['role'].startswith(('Folder containing', 'This folder is in an application install area')):
        entries = ', '.join(f'`{name}`' for name in names)
        purpose = (row['role'] if row['role'].startswith('This folder is in an application install area')
                   else 'The scan could not confirm this folder’s purpose.')
        impact = f'Deleting the folder removes entries including {entries}. Their owner and dependencies are unverified.'
        if 'No supported uninstall route was verified' in row['impact']:
            impact += ' No supported uninstall route was verified for this folder.'
        return purpose, impact
    return row['role'], row['impact']


def protection_coverage_text(report):
    state = report.get('wrp_coverage', {}).get('state')
    if state == 'partial':
        return ('Windows Resource Protection checks covered only part of this scan. '
                'Items not flagged are not necessarily safe to delete.')
    if state == 'unavailable':
        return 'Windows Resource Protection could not be checked. Do not treat this list as deletion clearance.'
    return ''


def protection_check_text(report):
    if 'error' in report:
        return report['error']
    item = report['target']
    lines = [f"**Protection check: `{item['path']}`**"]
    if not item['status'].startswith('Not listed as sensitive'):
        lines.append(item['status'] + '.')
    elif item['sensitive_descendants']:
        lines.append('The folder contains protected items. Do not remove it as a whole.')
    elif item['service_dependencies'] and not item['software_review']:
        lines.append('Registered services or drivers depend on this location.')
    else:
        lines.append('The checks found no system protection for this item. That does not establish that it is safe to delete.')
    lines.extend(dict.fromkeys(row['reason'] for row in report['protection_evidence'] if row['reason']))
    if impact := item.get('impact'):
        lines.append(f'If removed: {impact}')
    if coverage := protection_coverage_text(report):
        lines.append(coverage.replace('this list', 'this result'))
    elif report.get('wrp_coverage', {}).get('state') != 'complete':
        lines.append('Windows Resource Protection was not checked.')
    if not report['catalog_available']:
        lines.append('The sensitivity catalog was unavailable.')
    if not report['services_complete']:
        lines.append('Some service or driver registrations could not be read.')
    if report['skipped_scan_records']:
        lines.append('The scan skipped some records; protection checks may be incomplete.')
    return '\n\n'.join(lines)


def review_text(report):
    if 'error' in report:
        return report['error']
    filtered = report.get('exclude_kept', False)
    heading = '**Remaining entries and removal impact**' if filtered else '**Contents and deletion impact review**'
    lines = [heading,
             'Entries are ordered by measured disk space, largest first. These verdicts describe impact and cleanup routes. This review does not check Windows delete access.']
    if report.get('all_protected'):
        lines.append(_ALL_PROTECTED)
    if filtered:
        lines.append(f"Folder: `{report['target']['path']}`")
        lines.append('Protected entries and personal storage are excluded. Review the impact and management route before removing software.')
        if not report['items']:
            if report['next_offset'] is None:
                lines.append('No remaining entries matched in the entries reviewed on this page.')
            else:
                lines.append('No entries matched in this batch. More direct entries are available to review.')
    if not report['catalog_available']:
        lines.append('The sensitivity catalog is unavailable. Its absence does not establish safety. Known location rules and readable registrations still apply.')
    if not report['services_complete']:
        lines.append('Some service or driver registrations could not be read; dependency coverage is incomplete.')
    if coverage := protection_coverage_text(report):
        lines.append(coverage)
    if report['skipped_scan_records']:
        lines.append(f"The scan skipped {report['skipped_scan_records']} records. Missing contents are not proof that an item is empty or safe to remove.")
    if report['unverified_catalog_paths']:
        lines.append(f"The catalog also refers to {report['unverified_catalog_paths']} paths not verified in this retained scope. Refresh the scan to reconcile them; they are not listed as observed contents.")
    for ancestor in report['ancestors']:
        lines.append(f"Parent context: `{ancestor['path']}`. {ancestor['reason']} Each child is assessed separately.")
    rows = [report['target']] + report['items'] if report['offset'] == 0 and not filtered else report['items']
    for row in rows:
        if report.get('all_entries'):
            lines.append(_entry_review_text(row))
            continue
        size = row['size'] if row['size'] not in {None, 'pending'} else 'size unavailable'
        status = '' if row['status'].startswith('Not listed as sensitive') else f" {row['status'].rstrip('.')}."
        route = ' ' + row['removal_route'] if row['removal_route'] else ''
        lines.append(f"**`{row['path']}` ({size}) — {row['verdict']}**\n{row['role']} {row['impact']}{route}{status}")
    hierarchy = report.get('hierarchy', {})
    if report['offset'] == 0 and hierarchy.get('subfolders_observed') and hierarchy.get('file_types'):
        examples = [entry['extension'] for entry in hierarchy['file_types'][:4]
                    if entry['extension'].startswith('.')]
        if examples:
            lines.append('File types across this folder and its subfolders include '
                         + ', '.join(f'`{extension}`' for extension in examples) + '.')
            if hierarchy.get('coverage') == 'Bounded tree inspection is incomplete.':
                lines.append('The file-type examples cover part of the folder tree.')
    total = report['direct_count']
    if total:
        end = report['page_end']
        lines.append(f"Direct entries reviewed on this page: {report['offset'] + 1}–{end} of {total}. Nested folders need their own contents review; they are not cleared for deletion by this page.")
    elif report['target']['kind'] != 'file':
        lines.append('No direct children are available in this scan. This does not prove the live folder is empty or safe to remove.')
    if report['unresolved_on_page']:
        lines.append(f"{report['unresolved_on_page']} entries on this page have unresolved metadata and could not be explained.")
    if report['next_offset'] is not None:
        if filtered:
            lines.append('Use Show more remaining entries to continue.')
        elif report.get('separate_listing'):
            lines.append('Use Show more folders for the next page, or ask about a specific nested folder.')
        else:
            lines.append('More direct entries remain. Ask "show more review items" for the next page, or ask about a specific nested folder.')
    return '\n\n'.join(lines)
