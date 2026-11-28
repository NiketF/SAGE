"""Decide what can be deleted in any scanned folder.

Windows refusals are stored in the sensitive-item database. A registered
installation or packaged app that Windows allows to be deleted is offered with
a delete action. Personal files, system components, links, and anything Windows
did not identify as an installation are not offered.
"""

from __future__ import annotations

import ntpath
import os
import re
import time
from dataclasses import dataclass, field
from functools import cache

from ..platform.windows.delete_access import package_roots, personal_folders, probe, registered_dependencies, windows_system_path
from .driver_protection import contains_driver_files, driver_related
from .cleanup import CleanupSuggestion, find_cleanup_suggestions
from .evidence import format_bytes
from .known_folders import describe
from .profile import installed_apps
from .retrieval import ScanEvidence
from .sensitive_store import SensitiveStore

_MAX_BUTTONS = 12
_MAX_PROBES = 48
_MAX_CHILDREN = 200

_INVENTORY = re.compile(
    r"\b(?:what|which|anything|something)\b.{0,48}\b(?:can|could|should|may|safe)\b.{0,40}\b(?:delete|remove|uninstall|erase)\b"
    r"|\b(?:safe|okay|ok)\s+to\s+(?:delete|remove|uninstall|erase)\b"
    r"|\bwhat\b.{0,24}\b(?:to delete|to remove|to uninstall)\b"
    r"|\b(?:can|could|should|may)\s+i\s+(?:safely\s+)?(?:delete|remove|uninstall|erase)\b"
    r"|\b(?:can|could|should|may)\b.{1,90}\bbe\s+(?:safely\s+)?(?:deleted|removed|uninstalled|erased)\b",
    re.I | re.S,
)
_BROAD = re.compile(r"\b(?:what|which|anything|something)\b.{0,80}\b(?:delet(?:e|ed)|remov(?:e|ed)|uninstall(?:ed)?|eras(?:e|ed))\b",
                    re.I | re.S)
_DIRECT = re.compile(r"^\s*(?:please\s+)?(?:delete|remove|uninstall|erase)\b", re.I)
_IMPACT = re.compile(r"\b(?:affect|effect|lose|loss|consequences?|break|happen|impact)\b", re.I)


_REMOVAL_WORDS = frozenset({"delete", "deleted", "remove", "removed", "uninstall", "uninstalled", "erase", "erased"})


def _normalize_removal_question(question: str) -> str:
    """Accept a single repeated letter in a removal verb. Keep typed paths intact."""
    command, *path = re.split(r"(?=[A-Za-z]:[\\/])", question, maxsplit=1)

    def correct(match: re.Match[str]) -> str:
        word = match[0].casefold()
        if word not in _REMOVAL_WORDS:
            for pair in re.finditer(r"(.)\1", word):
                candidate = word[:pair.start()] + word[pair.start() + 1:]
                if candidate in _REMOVAL_WORDS:
                    return candidate
        return match[0]

    return re.sub(r"\b[a-z]{6,12}\b", correct, command, flags=re.I) + "".join(path)


def requests_removal_inventory(question: str) -> bool:
    """A request for items to remove, not a question about the effect of removal."""
    question = _normalize_removal_question(question)
    inventory = bool(_INVENTORY.search(question) or _DIRECT.search(question))
    if not inventory:
        return False
    if _IMPACT.search(question) and not _INVENTORY.search(question):
        return False
    return True


def requests_target_verdict(question: str) -> bool:
    return requests_removal_inventory(question) and not _BROAD.search(_normalize_removal_question(question))


# Words that name the question, not a file or folder. A leftover token means the
# path is not the only target, so name resolution stays in charge.
_AREA_WORDS = frozenset(
    "what which anything something can could should may i we you safely safe to "
    "delete remove uninstall erase please the a an my your our in inside within "
    "under from of on for this that these those folder folders file files items "
    "item directory location and or it them there here scanned drive do does is "
    "are ok okay not be me just show list all any some deleted removed uninstalled erased".split()
)


def removal_area_path(question: str, paths: list[str]) -> str | None:
    """The one verified path a removal question is about, when no other name remains."""
    if len(paths) != 1 or not requests_removal_inventory(question):
        return None
    remaining = question
    path = paths[0]
    for spelling in {path, path.replace("\\", "/")}:
        remaining = remaining.replace(spelling, " ")
    tokens = re.findall(r"[^\W_]+", _normalize_removal_question(remaining).casefold())
    if any(token not in _AREA_WORDS and not token.isdigit() for token in tokens):
        return None
    return path


@dataclass
class RemovalReport:
    text: str
    suggestions: list[CleanupSuggestion] = field(default_factory=list)


def inventory_report(evidence: ScanEvidence, scope: str, store: SensitiveStore, *,
                     probe_path=probe, apps=None, packages=None, personal=None,
                     changes=None, assess_target=False, target_only=False, dependencies=registered_dependencies) -> RemovalReport:
    item = evidence.inspect(scope)
    if "error" in item:
        return RemovalReport(item.get("error") or "That folder is not in the current scan.")
    if windows_system_path(item["path"]):
        size = item.get("allocated_display")
        measured = f" The scan measured {size} here." if size and "pending" not in size.casefold() else ""
        return RemovalReport(
            f"**Use Windows cleanup for this location.** `{item['path']}` is in the active Windows installation."
            f"{measured} Open Settings > System > Storage > Cleanup recommendations or Temporary files "
            "to see what Windows supports removing.")
    if item.get("is_reparse_point"):
        return RemovalReport(f"`{item['path']}` is a link. SAGE does not delete through links.")
    if changes and changes.is_removed(item["path"]):
        return RemovalReport(f"`{item['path']}` was removed after the scan. Refresh before reviewing it again.")

    deadline = time.monotonic() + 0.6
    installations = apps if apps is not None else installed_apps(seconds=0.35)
    packaged = packages if packages is not None else package_roots(deadline)
    personal_roots = personal if personal is not None else personal_folders()
    candidates = _candidates(evidence, item, installations, packaged, personal_roots)
    if target_only:
        candidates = [row for row in candidates if _same(row["path"], item["path"])]
    dependencies = cache(dependencies)
    cleanup = []
    if evidence.result.sizes_complete and not target_only:
        cleanup = find_cleanup_suggestions(evidence.result, scope=item["path"])

    offered: list[CleanupSuggestion] = []
    blocked: list[dict] = []
    probes = 0
    seen = 0
    for candidate in candidates:
        seen += 1
        if len(offered) >= _MAX_BUTTONS:
            seen -= 1
            break
        if candidate["policy"]:
            refusal = {"path": candidate["path"], "name": candidate["name"], "source": "install_policy",
                       "reason": "Windows marks this registration as a system component or not removable.",
                       "owner": None, "win_error": None, "attributes": None}
            store.record(candidate["path"], reason=refusal["reason"], source=refusal["source"],
                         metadata={"title": candidate["name"]})
            blocked.append(refusal)
            continue
        if probes >= _MAX_PROBES:
            seen -= 1
            break
        probes += 1
        try:
            refusal = probe_path(candidate["path"])
        except OSError:
            continue
        if refusal and refusal["source"] == "unchecked":
            continue
        if refusal:
            store.record(candidate["path"], reason=refusal["reason"], source=refusal["source"],
                         owner=refusal.get("owner"), attributes=refusal.get("attributes"),
                         win_error=refusal.get("win_error"), metadata={"title": candidate["name"]})
            blocked.append({**refusal, "name": candidate["name"]})
            continue
        services, _ = dependencies(candidate["path"])
        if services:
            blocked.append({"path": candidate["path"], "name": candidate["name"], "source": "service_dependency",
                            "reason": _dependency_warning(services)})
            continue
        scanned = evidence.inspect(candidate['path'])
        if contains_driver_files(evidence.result, scanned['frn']):
            blocked.append({'path': candidate['path'], 'name': candidate['name'], 'source': 'driver_files',
                            'reason': 'The scan found driver-related files. Removing them may affect device support.'})
            continue
        if store.get(candidate["path"]):
            store.forget(candidate["path"])
        offered.append(_suggestion(candidate))

    offered_keys = {ntpath.normcase(suggestion.path) for suggestion in offered}
    for suggestion in cleanup:
        if len(offered) >= _MAX_BUTTONS:
            break
        key = ntpath.normcase(suggestion.path)
        if key in offered_keys or any(_inside(key, other) or _inside(other, key) for other in offered_keys):
            continue
        if probes >= _MAX_PROBES:
            break
        probes += 1
        try:
            refusal = probe_path(suggestion.path)
        except OSError:
            continue
        if refusal and refusal["source"] == "unchecked":
            continue
        if refusal:
            store.record(suggestion.path, reason=refusal["reason"], source=refusal["source"],
                         owner=refusal.get("owner"), attributes=refusal.get("attributes"),
                         win_error=refusal.get("win_error"), metadata={"title": suggestion.title})
            blocked.append({**refusal, "name": suggestion.title})
            continue
        offered.append(suggestion)
        offered_keys.add(key)

    personal_scope = _personal(item["path"], personal_roots)
    children = _children(evidence, item)
    sizes_complete = bool(evidence.result.sizes_complete)
    if assess_target and item["kind"] != "drive":
        verdict, can_remove = _target_verdict(evidence, item, candidates, blocked, offered, probe_path,
                                              dependencies, sizes_complete, personal_scope)
        if not can_remove:
            offered = [suggestion for suggestion in offered
                       if not _same(suggestion.path, item["path"])]
        if any(not _same(suggestion.path, item["path"]) for suggestion in offered):
            verdict += "\n\n" + "\n\n".join(
                _format_suggestion(number, suggestion) for number, suggestion in enumerate(offered, 1))
        return RemovalReport(verdict, offered)
    return RemovalReport(
        _text(item, offered, blocked, len(candidates) - seen, personal_scope,
              children=children, sizes_complete=sizes_complete), offered,
    )


def _dependency_warning(services):
    return (f"Windows registers services or drivers here ({', '.join(services[:5])}). "
            "Deleting this path can stop those components from loading.")


def _target_verdict(evidence, item, candidates, blocked, offered, probe_path,
                    dependencies, sizes_complete, personal_scope):
    path = item["path"]
    about = _about(item, personal_scope, sizes_complete, explain_role=True)
    refusal = next((row for row in blocked if _same(row.get("path"), path)), None)
    if not refusal and not any(_same(suggestion.path, path) for suggestion in offered):
        try:
            refusal = probe_path(path)
        except OSError:
            refusal = {"source": "unchecked", "reason": "Windows could not complete the delete-access check."}
    if refusal:
        if refusal["source"] == "unchecked":
            lead = "I couldn't verify removal"
        elif refusal["source"] == "service_dependency":
            lead = "Use the supported removal method"
        else:
            lead = "No, direct removal is blocked right now"
        return f"**{lead}.** {refusal['reason']}\n\n{about}", False
    services, complete = dependencies(path)
    if services:
        return f"**Use the supported removal method.** {_dependency_warning(services)}\n\n{about}", False
    if driver_related(path) or contains_driver_files(evidence.result, item['frn']):
        return "**Keep this driver-related item.** Removing it can affect hardware or Windows device support.", False
    # Use the existing path rules for container-level and contextual guidance.
    # Generic application locations are not proof of a system dependency.
    risk = item.get("cleanup_risk") or {}
    first = ntpath.splitdrive(path)[1].strip("\\").split("\\")[0].casefold()
    system = ntpath.normcase(os.environ.get("SystemDrive") or "C:")
    system_location = ntpath.normcase(ntpath.splitdrive(path)[0]) == system
    metadata = first.startswith("$") and risk.get("risk") == "protected"
    protected_container = (first in {"recovery", "system volume information"} or
                           system_location and first in {"windows", "boot", "pagefile.sys", "swapfile.sys", "hiberfil.sys"})
    if metadata or protected_container:
        return f"**Review this Windows location before removing it.** {risk.get('guidance', '')}\n\n{about}", False
    program = next((row for row in candidates if _same(row["path"], path)), None)
    suffix = ntpath.splitext(path)[1].casefold()
    if program:
        impact = (f"Removing these files can stop {program['name']} from working. "
                  "Use its registered uninstall method if one is available.")
    elif item["kind"] == "folder":
        impact = "Removing the folder removes everything inside it."
        summary = evidence.tree_summary(path)
        if any(row["extension"] in {".exe", ".dll", ".sys"} for row in summary.get("file_types", ())):
            impact += " It contains program files. Software launched from here may stop working."
        else:
            impact += " Any app or shortcut that relies on this folder may stop working."
    elif suffix in {".exe", ".dll", ".sys"}:
        impact = "Deleting this file can stop the software that loads it from working."
    else:
        impact = "Deleting it removes this copy. Anything that links to or reads it can lose access."
    if ".git" in ntpath.normcase(path).split("\\"):
        impact += " This is Git metadata. Removing it can lose repository history or local Git state."
    limits = ("Some Windows service and driver registrations could not be read. " if not complete else "")
    limits += "The checks cannot establish every dependency"
    limits += " or determine whether every nested item can be removed." if item["kind"] == "folder" else "."
    return f"**Delete access is available; safety is unconfirmed.** Windows allowed delete access to this path. {impact}\n\n{about} {limits}", True


def confirm_removable(evidence: ScanEvidence, path: str, store: SensitiveStore, *,
                      probe_path=probe, apps=None, packages=None, personal=None) -> CleanupSuggestion | None:
    """Re-check one earlier delete action. A Windows refusal is recorded and the action stops."""
    report = inventory_report(evidence, path, store, probe_path=probe_path, apps=apps, packages=packages, personal=personal)
    key = ntpath.normcase(ntpath.normpath(path))
    for suggestion in report.suggestions:
        if ntpath.normcase(suggestion.path) == key and suggestion.action == "delete_allowed":
            return suggestion
    return None


def _candidates(evidence, item, installations, packaged, personal_roots) -> list[dict]:
    scope = item["path"]
    found: dict[str, dict] = {}

    def add(path, name, kind, policy=False):
        if driver_related(path, name):
            return
        inspected = evidence.inspect(path)
        if "error" in inspected or inspected.get("is_reparse_point"):
            return
        if not ntpath.splitdrive(inspected["path"])[1].strip("\\/"):
            return
        if inspected.get("shared_storage") and not inspected["shared_storage"].get("allocation_counted_here", True):
            return
        if windows_system_path(inspected["path"], include_ancestors=True):
            return
        if not ScanEvidence.within(inspected["path"], scope):
            return
        key = ntpath.normcase(inspected["path"])
        current = found.get(key)
        if current:
            policy = policy or current["policy"]
        found[key] = {"path": inspected["path"], "name": name or ntpath.basename(inspected["path"]),
                      "kind": kind, "policy": policy, "allocated": inspected.get("allocated_bytes") or 0,
                      "display": inspected.get("allocated_display") or "size pending"}

    for app in installations or []:
        location = app.get("location")
        if not isinstance(location, str):
            continue
        policy = bool(app.get("system_component") or app.get("no_remove"))
        if app.get("child_or_update") and not policy:
            continue
        add(location, str(app.get("name") or ""), "installation", policy)
    for package in packaged or []:
        add(package.get("location", ""), str(package.get("name") or ""), "package", False)
    for child in _children(evidence, item):
        if _has_package_manifest(child):
            add(child["path"], child.get("name") or ntpath.basename(child["path"]), "package", False)

    rows = list(found.values())
    scope_key = ntpath.normcase(scope)
    exact = [row for row in rows if ntpath.normcase(row["path"]) == scope_key]
    if exact and not exact[0]["policy"]:
        rows = exact
    else:
        # A system component asked about directly is still explained and recorded.
        # It is never offered; removable registrations inside it still are.
        policy = [row for row in rows if row["policy"]]
        normal = _outermost([row for row in rows if not row["policy"] and ntpath.normcase(row["path"]) != scope_key])
        rows = policy + normal
    rows.sort(key=lambda row: row["allocated"], reverse=True)
    return rows


def _children(evidence, item) -> list[dict]:
    if item.get("kind") == "file" or item.get("is_reparse_point"):
        return []
    result = evidence.result
    records = []
    for frn in result.children.get(item["frn"], ()):
        record = result.records.get(frn)
        if record is None or record.hardlink_to:
            continue
        path = result.path_for(frn)
        if path:
            records.append(evidence.inspect(path))
    records = [row for row in records if "error" not in row]
    records.sort(key=lambda row: row.get("allocated_bytes") or 0, reverse=True)
    return records[:_MAX_CHILDREN]


def _has_package_manifest(item: dict) -> bool:
    if item.get("kind") != "folder" or item.get("is_reparse_point"):
        return False
    manifest = ntpath.join(item["path"], "AppxManifest.xml")
    try:
        info = os.lstat(manifest)
    except OSError:
        return False
    return not bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _personal(path: str, roots: tuple[str, ...] | list[str]) -> bool:
    return any(ScanEvidence.within(path, root) for root in roots)


def _outermost(rows: list[dict]) -> list[dict]:
    kept = []
    ordered = sorted(rows, key=lambda row: len(ntpath.normcase(row["path"])))
    for row in ordered:
        key = ntpath.normcase(row["path"])
        if any(_inside(key, ntpath.normcase(other["path"])) for other in kept):
            continue
        kept.append(row)
    return kept


def _inside(path: str, parent: str) -> bool:
    parent = parent.rstrip("\\")
    return path != parent and path.startswith(parent + "\\")


def _suggestion(candidate: dict) -> CleanupSuggestion:
    kind = "Installed package" if candidate["kind"] == "package" else "Registered installation"
    reason = f"{kind}. Deleting its files can break the app and software that depends on it."
    return CleanupSuggestion(candidate["path"], candidate["name"], reason, candidate["allocated"], False, "delete_allowed")


def _format_suggestion(number, suggestion):
    return (f"{number}. **{suggestion.title}** ({format_bytes(suggestion.allocated)})\n"
            f"`{suggestion.path}`\n{suggestion.reason}")


def _text(item, offered, blocked, unchecked, personal_scope, *, children, sizes_complete) -> str:
    """Answer for this path from the scan, the registration check, and Windows."""
    path = item["path"]
    offered_here = any(_same(suggestion.path, path) for suggestion in offered)
    blocked_here = [row for row in blocked if _same(row.get("path"), path)]
    lines = [_verdict(path, offered, offered_here)]
    lines.append(_about(item, personal_scope, sizes_complete, explain_role=not offered_here))
    if offered:
        lines.append("Confirming a delete button permanently removes that item and skips the Recycle Bin.")
        lines.extend(_format_suggestion(number, suggestion) for number, suggestion in enumerate(offered, 1))
        if personal_scope and not offered_here:
            lines.append("Other personal files in this folder stay. They are not part of those installations.")
    if blocked_here and not offered and len(blocked) == 1:
        refusal = blocked_here[0]
        lines.append(refusal["reason"] if refusal["source"] == "service_dependency" else _refusal_sentence(refusal))
    elif blocked:
        lines.append("These items need a different removal method or more review:")
        for refusal in blocked[:8]:
            owner = f" Owner: {refusal['owner']}." if refusal.get("owner") else ""
            lines.append(f"- `{refusal.get('path')}` — {refusal.get('name')}. {refusal.get('reason')}{owner}")
        if len(blocked) > 8:
            lines.append(f"{len(blocked) - 8} more items require review.")
    if not offered and not blocked:
        lines.append(_unregistered_reason(item, personal_scope, sizes_complete))
        listed = _contents(children)
        if listed:
            lines.append("Largest items inside. None of these is a registered installation or package, so none is offered:")
            lines.extend(listed)
    if unchecked:
        lines.append(f"{unchecked} additional registered items were outside this check's review limit.")
    return "\n\n".join(line for line in lines if line)


def _verdict(path, offered, offered_here) -> str:
    if offered_here:
        return f"Yes. `{path}` can be deleted."
    if offered:
        return f"Here are the removal actions found inside `{path}`. The folder itself is not deleted."
    return f"`{path}` is not offered for deletion by this inventory."


def _about(item, personal_scope, sizes_complete, *, explain_role) -> str:
    path = item["path"]
    kind = item.get("kind") or "item"
    size = item.get("allocated_display")
    if not sizes_complete or size in (None, "pending"):
        measure = "Its size is still being measured."
    else:
        measure = f"It uses {size}."
    if kind == "drive":
        parts = [f"This is the drive itself. {measure} A drive is not a file you can remove."]
    elif kind == "file":
        parts = [f"This is a file. {measure}"]
    else:
        count = item.get("child_count")
        if count == 0:
            contents = "The scan shows no direct items inside it."
        elif isinstance(count, int):
            contents = f"The scan shows {count} direct item{'' if count == 1 else 's'}."
        else:
            contents = ""
        parts = [f"This is a folder. {measure} {contents}".strip()]
    known = describe(path) if explain_role else None
    if known and not known.get("inside"):
        parts.append(f"This matches a known location: {known['what']} {known['advice']}")
    elif known and known.get("inside"):
        what = known["what"].rstrip(".")
        if what[:1].isupper():
            what = what[0].lower() + what[1:]
        parts.append(f"It is inside `{known['inside']}`, {what}.")
    if personal_scope and not (known and not known.get("inside")):
        parts.append("Windows lists this location among your personal folders.")
    shared = item.get("shared_storage") or {}
    if shared and not shared.get("allocation_counted_here", True):
        parts.append("Its storage is shared with another path, so deleting this path may free no space.")
    return " ".join(part for part in parts if part)


def _unregistered_reason(item, personal_scope, sizes_complete) -> str:
    kind = item.get("kind")
    if kind == "drive":
        reason = "SAGE does not delete a drive. No installed program or packaged app is registered at the drive root."
    elif kind == "file":
        reason = ("It is not a registered installation or package. "
                  "This check does not delete an ordinary file, because the file may be the only copy of something you still need.")
    else:
        reason = ("Windows has no installed program or packaged app registered at this folder, so there is no uninstall to run. "
                  "Deleting it would remove the folder and everything stored in it without an uninstall record.")
        if personal_scope:
            reason += " The personal files here are left for you to review; they are not treated as safe to delete from this check."
    if kind != "file" and not sizes_complete:
        reason += " Cleanup locations were not checked, because folder sizes are still being measured."
    elif kind == "folder":
        reason += " No cleanup location in this folder was eligible either."
    count = item.get("child_count") or 0
    if kind == "folder" and count > _MAX_CHILDREN:
        reason += (f" Only the {_MAX_CHILDREN} largest direct children were checked for a package manifest. "
                   "Programs Windows has registered were still matched by their recorded location.")
    return reason


def _refusal_sentence(refusal) -> str:
    owner = f" Owner: {refusal['owner']}." if refusal.get("owner") else ""
    return f"{refusal.get('reason')}{owner} It is stored in the sensitive-item database and is not given a delete button."


def _contents(children) -> list[str]:
    lines = []
    for child in children[:5]:
        if "error" in child:
            continue
        kind = "link" if child.get("is_reparse_point") else (child.get("kind") or "item")
        size = child.get("allocated_display") or "size pending"
        lines.append(f"- `{child.get('path')}` — {size}, {kind}.")
    return lines


def _same(path, other) -> bool:
    return ntpath.normcase(ntpath.normpath(path or "")) == ntpath.normcase(ntpath.normpath(other or ""))
