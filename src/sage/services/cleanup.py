"""Find specific, regenerable space hogs in a finished scan.

Only paths matching these rules are offered for deletion. Everything else stays
a review item, so a model reply can never turn an arbitrary path into a delete
button.
"""

from __future__ import annotations

import re
import os
import stat
from dataclasses import dataclass

from ..models import ScanResult
from ..platform.windows.delete_access import personal_folders, personal_storage_path, windows_system_path
from .evidence import format_bytes
from .driver_protection import contains_driver_files, driver_related
import ntpath

MIN_SUGGESTION_BYTES = 20 * 1024 * 1024
MAX_SUGGESTIONS = 12
_USER = r"users\\[^\\]+\\"
_DIRECT_USER_CACHE = re.compile(
    _USER + r"appdata\\local\\(?:(?:google\\chrome|microsoft\\edge|bravesoftware\\brave-browser)"
    r"\\user data\\[^\\]+\\(?:cache|code cache|gpucache)|"
    r"mozilla\\firefox\\profiles\\[^\\]+\\cache2|go-build)"
)


def credential_path(path: str) -> bool:
    """Recognize common credential locations from names only."""
    parts = ntpath.normcase(ntpath.normpath(path)).split('\\')
    return (any(part in {'.ssh', '.aws', '.azure', 'credentials', 'secrets', '.env',
                         'login data', 'key4.db', 'logins.json'} or part.startswith('.env.')
                for part in parts)
            or ntpath.splitext(parts[-1])[1] in {'.kdbx', '.p12', '.pfx', '.keystore'})


@dataclass(frozen=True, slots=True)
class CleanupSuggestion:
    path: str
    title: str
    reason: str
    allocated: int
    contents_only: bool = True
    action: str = "delete"


def direct_cache_allowed(suggestion: CleanupSuggestion) -> bool:
    """Clear only contents of recognized, regenerable per-user caches."""
    relative = ntpath.splitdrive(ntpath.normcase(ntpath.normpath(suggestion.path)))[1].lstrip("\\")
    return bool(suggestion.action == "delete" and suggestion.contents_only and _DIRECT_USER_CACHE.fullmatch(relative))


@dataclass(frozen=True, slots=True)
class _Rule:
    names: frozenset[str]
    pattern: re.Pattern[str]
    title: str
    reason: str
    contents_only: bool = True
    action: str = "delete"
    directory: bool = True
    sibling: str = ""
    cache: bool = False
    windows_managed: bool = False


def _rule(names: str, pattern: str, title: str, reason: str, **options) -> _Rule:
    return _Rule(frozenset(names.split("|")), re.compile(pattern), title, reason, **options)


# Paths are matched relative to the drive root, lowercase, without a leading backslash.
_RULES = (
    _rule("windows.old|$windows.~bt|$windows.~ws", r"^(windows\.old|\$windows\.~bt|\$windows\.~ws)$",
          "Previous Windows installation / upgrade files",
          "Left over from a Windows upgrade. After deleting, you can no longer roll back that upgrade.",
          contents_only=False),
    _rule("download", r"^windows\\softwaredistribution\\download$", "Windows Update download cache",
          "This matches the conventional Windows Update download location. Installation and update activity were not checked; review Windows Temporary files cleanup first.", cache=True, windows_managed=True),
    _rule("deliveryoptimization", r"^windows\\softwaredistribution\\deliveryoptimization$",
          "Delivery Optimization cache", "This matches a Delivery Optimization cache location. Review eligible contents through Windows Storage cleanup.", cache=True, windows_managed=True),
    _rule("cache", r"^windows\\serviceprofiles\\networkservice\\appdata\\local\\microsoft\\windows\\deliveryoptimization\\cache$",
          "Delivery Optimization cache", "This matches a Delivery Optimization cache location. Review eligible contents through Windows Storage cleanup.", cache=True, windows_managed=True),
    _rule("temp", r"^windows\\temp$", "Windows temporary files",
          "Leftovers from installers and system tasks. Files still in use are skipped.", cache=True, windows_managed=True),
    _rule("temp", _USER + r"appdata\\local\\temp$", "Your temporary files",
          "Leftovers from apps and installers. Close apps first; files still in use are skipped.", cache=True),
    _rule("minidump|livekernelreports", r"^windows\\(minidump|livekernelreports)$", "Crash dump files",
          "Diagnostic dumps from past crashes. Only useful if you are debugging a crash."),
    _rule("reportarchive|reportqueue", r"^programdata\\microsoft\\windows\\wer\\(reportarchive|reportqueue)$",
          "Windows error reports", "Archived crash reports. Windows does not need them to run."),
    _rule("crashdumps", _USER + r"appdata\\local\\crashdumps$", "App crash dumps",
          "Dumps written when apps crashed. Only useful for debugging."),
    _rule("memory.dmp", r"^windows\\memory\.dmp$", "System crash dump",
          "Full memory dump from a past blue screen. Only useful for debugging.", directory=False),
    _rule("cache|code cache|gpucache|cachestorage",
          _USER + r"appdata\\local\\.+\\user data\\[^\\]+\\(cache|code cache|gpucache|service worker\\cachestorage)$",
          "Browser cache", "This matches a browser cache location. Prefer browser cleanup; clearing it can require downloads and affect offline content. Close the browser first.", cache=True),
    _rule("cache2", _USER + r"appdata\\local\\mozilla\\firefox\\profiles\\[^\\]+\\cache2$", "Firefox cache",
          "This matches a Firefox cache location. Review it through Firefox cleanup and close Firefox before removing files.", cache=True),
    _rule("cache|code cache|gpucache|cacheddata|cachestorage",
          _USER + r"appdata\\roaming\\[^\\]+\\(cache|code cache|gpucache|cacheddata|service worker\\cachestorage)$",
          "App cache (Discord, Teams, VS Code, Slack, …)", "This matches a conventional app cache location. Confirm the owning app and that its contents can be regenerated; close the app before cleanup.", cache=True),
    _rule("inetcache", _USER + r"appdata\\local\\microsoft\\windows\\inetcache$", "Internet cache",
          "Cached web content used by Windows components. Rebuilt automatically.", cache=True),
    _rule("dxcache|glcache|dxccache|d3dscache",
          _USER + r"appdata\\local\\(nvidia\\(dxcache|glcache)|amd\\(dxcache|glcache|dxccache)|d3dscache)$",
          "GPU shader cache", "Compiled shaders. Use Windows or the graphics app to clear these. Games may run more slowly while shaders rebuild.", cache=True, action="review_cache"),
    _rule("cache", _USER + r"appdata\\local\\pip\\cache$", "pip download cache",
          "This matches a conventional pip cache location, not proof that packages are installed or remain downloadable. Review with pip cache tools.", cache=True),
    _rule("npm-cache", _USER + r"appdata\\(local|roaming)\\npm-cache$", "npm cache",
          "This matches an npm cache location. Confirm package sources remain available and review with npm cache tools.", cache=True),
    _rule("cache", _USER + r"appdata\\local\\yarn\\cache$", "Yarn cache",
          "This matches a Yarn cache location. Confirm package sources remain available before clearing the cache.", cache=True),
    _rule("v3-cache", _USER + r"appdata\\local\\nuget\\v3-cache$", "NuGet HTTP cache",
          "Downloaded NuGet metadata and packages. Rebuilt on the next restore.", cache=True),
    _rule("caches", _USER + r"\.gradle\\caches$", "Gradle cache",
          "This matches a Gradle cache location. Later builds may need downloads or locally generated dependencies; check before removal.", cache=True),
    _rule("go-build", _USER + r"appdata\\local\\go-build$", "Go build cache",
          "Compiled Go build output. Rebuilt on the next build.", cache=True),
    # Installed apps (Electron resources, extensions, global npm) ship node_modules too and cannot
    # be restored with npm install, so only a top-level node_modules beside package.json qualifies.
    _rule("node_modules",
          r"^(?!(?:.*\\)?(?:program files[^\\]*|programdata|windows|appdata|resources|\.[^\\]+)\\)"
          r"(?!.*node_modules\\)(?:.*\\)?node_modules$",
          "node_modules (project dependencies)",
          "A node_modules folder beside package.json. Preserve source and local changes; verify dependencies and any private packages remain available before removal.",
          contents_only=False, sibling="package.json"),
)


# Additional location/name evidence is for the post-scan display only.
# It is never enough to authorize clearing an unknown application cache.
_SCAN_CACHE_RULE = _rule(
    "cache|caches|cache2|code cache|gpucache|cacheddata|cachestorage|localcache|"
    "shadercache|shader cache|webcache|diskcache|disk cache|httpcache|http cache",
    r"^" + _USER + r"appdata\\(?:local|locallow|roaming)\\(?!microsoft\\windows(?:\\|$))[^\\]+\\.+$",
    "Possible app cache",
    "This folder has a conventional cache name inside app data. Its contents and recoverability are not verified; do not delete it without checking the owning app.",
    action="review", cache=True,
)


def _has_sibling(result: ScanResult, parent_frn: int, name: str) -> bool:
    records = result.records
    return any(
        child in records and records[child].name.casefold() == name
        for child in result.children.get(parent_frn, ())
    )


def _retained_cleanup_path(result: ScanResult, frn: int) -> bool:
    """Require an intact scanned path that does not cross a reparse point."""
    seen = set()
    while frn not in seen and frn not in result.unresolved_frns:
        record = result.records.get(frn)
        if record is None or record.attributes & 0x400:
            return False
        if frn == result.root_frn:
            return True
        seen.add(frn)
        frn = record.parent_frn
    return False


def _scope_records(result: ScanResult, scope_frn: int | None):
    if scope_frn is None or scope_frn == result.root_frn:
        yield from result.records.values()
        return
    pending = [scope_frn]
    visited = set()
    while pending:
        frn = pending.pop()
        if frn in visited:
            continue
        visited.add(frn)
        record = result.records.get(frn)
        if record is None or record.attributes & 0x400:
            continue
        yield record
        if record.is_directory:
            pending.extend(result.children.get(frn, ()))


def contains_software_payload(result: ScanResult, frn: int) -> bool:
    """Treat runnable files and installer packages as exclusion evidence."""
    suffixes = ('.exe', '.com', '.dll', '.sys', '.drv', '.ocx', '.inf', '.msi', '.msp',
                '.appx', '.appxbundle', '.msix', '.msixbundle', '.cmd', '.bat', '.ps1')
    return any((not record.is_directory and record.name.casefold().endswith(suffixes))
               or (record.is_directory and record.name.casefold() == 'windowsapps')
               for record in _scope_records(result, frn))


def contains_credentials(result: ScanResult, frn: int) -> bool:
    return any(credential_path(record.name) for record in _scope_records(result, frn))


def verified_cache_records(result: ScanResult, frn: int) -> dict[str, int] | None:
    """Require an intact, measured tree before offering recursive cache clearing."""
    pending = [frn]
    seen = set()
    paths = {}
    while pending:
        current = pending.pop()
        record = result.records.get(current)
        if (record is None or current in seen or current in result.unresolved_frns
                or record.attributes & 0x400 or record.link_count > 1
                or not record.is_directory and (not record.size_ready or record.size_error)):
            return None
        path = result.path_for(current)
        if path is None:
            return None
        paths[ntpath.normcase(path)] = current
        seen.add(current)
        if record.is_directory:
            pending.extend(result.children.get(current, ()))
    if (contains_credentials(result, frn) or contains_software_payload(result, frn)
            or contains_driver_files(result, frn)):
        return None
    return paths


def check_live_cache(result: ScanResult, suggestion: CleanupSuggestion) -> dict[str, int]:
    """Refuse cache cleanup if any current item has a different scan identity."""
    from .retrieval import ScanEvidence
    from ..platform.windows.volume_identity import volume_guid

    def check_volume():
        if result.volume.volume_guid is not None and volume_guid(result.volume.drive) != result.volume.volume_guid:
            raise PermissionError('The drive no longer matches the scanned volume. Refresh before clearing it.')

    check_volume()
    entry = ScanEvidence(result).inspect(suggestion.path)
    expected = verified_cache_records(result, entry['frn']) if 'frn' in entry else None
    if not expected or not direct_cache_allowed(suggestion):
        raise PermissionError('This cache could not be verified. Refresh the scan.')
    pending = [suggestion.path]
    verified = {}
    while pending:
        path = pending.pop()
        info = os.lstat(path)
        directory = stat.S_ISDIR(info.st_mode)
        if (getattr(info, 'st_file_attributes', 0) & 0x400 or stat.S_ISLNK(info.st_mode)
                or not directory and info.st_nlink != 1
                or expected.get(ntpath.normcase(path), -1) & ((1 << 64) - 1) != info.st_ino):
            raise PermissionError('The cache contents changed after the scan. Refresh before clearing it.')
        if path != suggestion.path:
            verified[path] = info.st_ino
        if directory:
            with os.scandir(path) as entries:
                pending.extend(child.path for child in entries)
    check_volume()
    return verified


def find_cleanup_suggestions(
    result: ScanResult, limit: int | None = MAX_SUGGESTIONS, minimum: int = MIN_SUGGESTION_BYTES,
    *, scope: str | None = None, scope_frn: int | None = None, blocked_paths: tuple[str, ...] = (),
    cache_only: bool = False
) -> list[CleanupSuggestion]:
    """Return the largest rule-matched items, without nesting one inside another."""
    if not result.sizes_complete:
        return []
    prefix = len(result.volume.drive) + 1
    secondary = not windows_system_path(result.volume.drive + "\\", include_ancestors=True)
    found: list[CleanupSuggestion] = []
    scan_only_paths = set()
    # Only reject impossible names here; the original ordered rules decide eligibility.
    rules = [rule for rule in _RULES if not cache_only or rule.cache]
    if cache_only:
        rules.append(_SCAN_CACHE_RULE)
    candidate_names = {name for rule in rules for name in rule.names}
    personal = personal_folders()
    scope_key = ntpath.normcase(ntpath.normpath(scope)).rstrip("\\") + "\\" if scope else ""
    blocked = tuple(ntpath.normcase(ntpath.normpath(path)).rstrip("\\") + "\\" for path in blocked_paths)
    for record in _scope_records(result, scope_frn):
        if record.frn == result.root_frn:
            continue
        name = record.name.casefold()
        if name not in candidate_names:
            continue
        relative: str | None = None
        for rule in rules:
            if rule.directory != record.is_directory:
                continue
            if name not in rule.names:
                continue
            allocated = (
                result.directory_sizes.get(record.frn, (0, 0))[1]
                if record.is_directory else record.allocated_size
            )
            if allocated < minimum:
                break
            if relative is None:
                path = result.path_for(record.frn)
                if (path is None or credential_path(path)
                        or personal_storage_path(path, personal)):
                    break
                key = ntpath.normcase(ntpath.normpath(path)).rstrip("\\") + "\\"
                if scope_key and not key.startswith(scope_key):
                    break
                if any(key.startswith(other) or other.startswith(key) for other in blocked):
                    break
                relative = path[prefix:].casefold()
            if rule.pattern.search(relative):
                inside_windows = windows_system_path(path, include_ancestors=True)
                if inside_windows and not (cache_only and rule.windows_managed):
                    break
                if not _retained_cleanup_path(result, record.frn):
                    break
                if rule.sibling and not _has_sibling(result, record.parent_frn, rule.sibling):
                    break
                review_driver_cache = cache_only and rule.action == "review_cache"
                if (not review_driver_cache and driver_related(path, rule.title)
                        or contains_driver_files(result, record.frn)):
                    break
                if record.is_directory and contains_credentials(result, record.frn):
                    break
                if (secondary or rule is _SCAN_CACHE_RULE) and contains_software_payload(result, record.frn):
                    break
                if rule is _SCAN_CACHE_RULE and any(other.startswith(key) for other in blocked):
                    break
                found.append(CleanupSuggestion(
                    path, rule.title, rule.reason, allocated, rule.contents_only,
                    "windows_cache" if inside_windows else rule.action
                ))
                if cache_only and (rule is _SCAN_CACHE_RULE or name == "temp"):
                    scan_only_paths.add(path.casefold() + "\\")
                break
    if scan_only_paths:
        # A newly displayed container must not hide an existing recognized
        # cache path. Prefer the existing exact cache over a possible parent.
        known = tuple(s.path.casefold() + "\\" for s in found
                      if s.path.casefold() + "\\" not in scan_only_paths)
        found = [s for s in found
                 if s.path.casefold() + "\\" not in scan_only_paths
                 or not any((s.path.casefold() + "\\").startswith(other)
                            or other.startswith(s.path.casefold() + "\\") for other in known)]
    found.sort(key=lambda suggestion: (-suggestion.allocated, suggestion.path.casefold()))
    chosen: list[CleanupSuggestion] = []
    for suggestion in found:
        key = suggestion.path.casefold() + "\\"
        if any(key.startswith(other) or other.startswith(key) for other in (c.path.casefold() + "\\" for c in chosen)):
            continue
        chosen.append(suggestion)
        if limit is not None and len(chosen) >= limit:
            break
    return chosen


def cleanup_report(result: ScanResult, suggestions: list[CleanupSuggestion]) -> str:
    drive = result.volume.drive
    if not result.sizes_complete:
        return "Sizes are still being measured. I'll list cleanup candidates when measurements are ready."
    if not suggestions:
        return (
            f"No matching cleanup candidates over {format_bytes(MIN_SUGGESTION_BYTES)} "
            f"were listed for {drive}. This does not establish that nothing else can be removed. "
            "Ask about a folder to review its contents and application removal options."
        )
    total = sum(suggestion.allocated for suggestion in suggestions)
    return (
        f"**Review these {len(suggestions)} cleanup candidates on {drive}** "
        f"({format_bytes(total)} of attributed allocation), largest first. "
        "These match known location or file-type rules; their current use, recoverability "
        "and replacement copies were not verified. Actual space recovered may differ. "
        "Review the impact and use the owning app or Windows cleanup controls where available."
    )
