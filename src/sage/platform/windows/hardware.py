"""Read-only Windows device and service associations for scanned paths."""
from __future__ import annotations

from bisect import bisect_left
import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass
import ntpath
import os
import re
from threading import Lock
from time import monotonic

from .delete_access import _GUID, _INVALID, package_roots, registered_service_configurations

_ALL_DEVICE_CLASSES = 0x4  # Omit DIGCF_PRESENT to include installed, disconnected devices.
_DEVICE_DESCRIPTION, _SERVICE, _DRIVER_KEY, _FRIENDLY_NAME = 0, 4, 9, 12
_FILTERS = (0x11, 0x12)
_ABSENT_PROPERTY = {2, 13, 1168, 0xE0000204}
_INVALID_INF_LINE = {0xE0000101, 0xE0000102}
_PFN = re.compile(r'pfn://([a-z0-9.-]+_[a-z0-9]+)', re.I)
_POINTER = ctypes.POINTER


class _Device(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("class_guid", _GUID), ("instance", w.DWORD),
                ("reserved", ctypes.c_size_t)]


class _InfLine(ctypes.Structure):
    _fields_ = [("inf", w.HANDLE), ("current_inf", w.HANDLE), ("section", w.UINT), ("line", w.UINT)]


def _api(dll, name, result, *args):
    call = getattr(dll, name)
    call.restype, call.argtypes = result, args
    return call


def _text_property(call, leading, trailing=()):
    buffer = ctypes.create_unicode_buffer(2048)
    size = w.DWORD()
    if call(*leading, None, buffer, ctypes.sizeof(buffer), ctypes.byref(size), *trailing):
        return tuple(filter(None, buffer[:size.value // ctypes.sizeof(w.WCHAR)].split('\0')))
    if ctypes.get_last_error() & 0xFFFFFFFF not in _ABSENT_PROPERTY:
        raise ctypes.WinError(ctypes.get_last_error())
    return ()


def _inf_bindings(api, filename, section):
    open_inf = _api(api, 'SetupOpenInfFileW', w.HANDLE, w.LPCWSTR, w.LPCWSTR, w.DWORD, _POINTER(w.UINT))
    close_inf = _api(api, 'SetupCloseInfFile', None, w.HANDLE)
    first = _api(api, 'SetupFindFirstLineW', w.BOOL, w.HANDLE, w.LPCWSTR, w.LPCWSTR, _POINTER(_InfLine))
    following = _api(api, 'SetupFindNextMatchLineW', w.BOOL, _POINTER(_InfLine), w.LPCWSTR, _POINTER(_InfLine))
    field = _api(api, 'SetupGetStringFieldW', w.BOOL, _POINTER(_InfLine), w.DWORD, w.LPWSTR, w.DWORD, _POINTER(w.DWORD))

    def string(line, index):
        value = ctypes.create_unicode_buffer(2048)
        if not field(ctypes.byref(line), index, value, len(value), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return value.value

    handle = open_inf(filename, None, 2, None)  # INF_STYLE_WIN4
    if handle == _INVALID:
        raise ctypes.WinError(ctypes.get_last_error())
    def matched(suffix, directive):
        line = _InfLine()
        present = first(handle, section + suffix, directive, ctypes.byref(line))
        if not present and ctypes.get_last_error() & 0xFFFFFFFF not in _INVALID_INF_LINE:
            raise ctypes.WinError(ctypes.get_last_error())
        while present:
            yield line
            next_line = _InfLine()
            present = following(ctypes.byref(line), directive, ctypes.byref(next_line))
            line = next_line

    try:
        for line in matched('.Services', 'AddService'):
            if service := string(line, 1).strip():
                yield 'service', service.casefold()
        for line in matched('.Software', 'AddSoftware'):
            install = _InfLine()
            if first(handle, string(line, 3), 'SoftwareID', ctypes.byref(install)):
                match = _PFN.fullmatch(string(install, 1).strip())
                yield 'package', match[1].casefold() if match else None
            elif ctypes.get_last_error() & 0xFFFFFFFF not in _INVALID_INF_LINE:
                raise ctypes.WinError(ctypes.get_last_error())
            else:
                # The installer reference does not identify the installed Win32 app path.
                yield 'package', None
    finally:
        close_inf(handle)


def _device_bindings(deadline):
    import winreg

    api = ctypes.WinDLL('setupapi', use_last_error=True)
    registry_args = (_POINTER(w.DWORD), w.LPVOID, w.DWORD, _POINTER(w.DWORD))
    get_devices = _api(api, 'SetupDiGetClassDevsW', w.HANDLE, _POINTER(_GUID), w.LPCWSTR, w.HWND, w.DWORD)
    enum = _api(api, 'SetupDiEnumDeviceInfo', w.BOOL, w.HANDLE, w.DWORD, _POINTER(_Device))
    destroy = _api(api, 'SetupDiDestroyDeviceInfoList', w.BOOL, w.HANDLE)
    device_property = _api(api, 'SetupDiGetDeviceRegistryPropertyW', w.BOOL, w.HANDLE, _POINTER(_Device),
                           w.DWORD, *registry_args)
    class_property = _api(api, 'SetupDiGetClassRegistryPropertyW', w.BOOL, _POINTER(_GUID),
                          w.DWORD, *registry_args, w.LPCWSTR, w.LPVOID)
    open_driver = _api(api, 'SetupDiOpenDevRegKey', w.HANDLE, w.HANDLE, _POINTER(_Device),
                       w.DWORD, w.DWORD, w.DWORD, w.DWORD)
    store_location = _api(api, 'SetupGetInfDriverStoreLocationW', w.BOOL, w.LPCWSTR, w.LPVOID, w.LPCWSTR,
                          w.LPWSTR, w.DWORD, _POINTER(w.DWORD))
    handle = get_devices(None, None, None, _ALL_DEVICE_CLASSES)
    if handle == _INVALID:
        raise ctypes.WinError(ctypes.get_last_error())

    def registry_value(key, name):
        try:
            return winreg.QueryValueEx(key, name)[0]
        except FileNotFoundError:
            return ''

    windows = os.environ.get('SystemRoot', r'C:\Windows')
    bindings, packages, components, class_filters = {}, {}, {}, {}
    processed = set()
    complete = True
    try:
        index = 0
        while monotonic() < deadline:
            device = _Device()
            device.size = ctypes.sizeof(_Device)
            if not enum(handle, index, ctypes.byref(device)):
                return bindings, components, packages, complete and ctypes.get_last_error() == 259  # NO_MORE_ITEMS
            index += 1
            pointer = ctypes.byref(device)
            try:
                title = (_text_property(device_property, (handle, pointer, _FRIENDLY_NAME))
                         or _text_property(device_property, (handle, pointer, _DEVICE_DESCRIPTION))
                         or ('an installed device',))[0]
                for property_id in (_SERVICE, *_FILTERS):
                    for name in _text_property(device_property, (handle, pointer, property_id)):
                        bindings.setdefault(name.casefold(), title)
                guid = bytes(device.class_guid)
                if guid not in class_filters:
                    class_filters[guid] = tuple(name for property_id in _FILTERS for name in _text_property(
                        class_property, (ctypes.byref(device.class_guid), property_id), (None, None)))
                for name in class_filters[guid]:
                    bindings.setdefault(name.casefold(), 'a Windows device setup class')
                if not _text_property(device_property, (handle, pointer, _DRIVER_KEY)):
                    continue
                # DICS_FLAG_GLOBAL, DIREG_DRV, KEY_QUERY_VALUE
                key = open_driver(handle, pointer, 1, 0, 2, winreg.KEY_QUERY_VALUE)
                if key == _INVALID:
                    if ctypes.get_last_error() & 0xFFFFFFFF in {2, 0xE0000204}:  # No driver key
                        continue
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    inf = registry_value(key, 'InfPath')
                    section = registry_value(key, 'InfSection')
                    extension = registry_value(key, 'InfSectionExt')
                finally:
                    winreg.CloseKey(key)
                if not isinstance(inf, str) or not isinstance(section, str) or not isinstance(extension, str):
                    complete = False
                    continue
                if not re.fullmatch(r'[a-z0-9._-]+\.inf', inf, re.I) or not section:
                    if inf or section:
                        complete = False
                    continue
                filename = ntpath.join(windows, 'INF', inf)
                components.setdefault(filename, (inf, title, 'driver INF'))
                if (inf.casefold(), section.casefold(), extension.casefold()) in processed:
                    continue
                processed.add((inf.casefold(), section.casefold(), extension.casefold()))
                stored = ctypes.create_unicode_buffer(2048)
                if store_location(filename, None, None, stored, len(stored), None):
                    components.setdefault(ntpath.dirname(stored.value), (inf, title, 'driver package'))
                for installed_section in dict.fromkeys((section + extension, section)):
                    for kind, identity in _inf_bindings(api, filename, installed_section):
                        if identity is None:
                            complete = False
                        elif kind == 'service':
                            bindings.setdefault(identity, title)
                        else:
                            packages.setdefault(identity, title)
            except OSError:
                complete = False
        return bindings, components, packages, False
    finally:
        destroy(handle)


def _correlate_services(rows, bindings):
    """Walk declared prerequisites from hardware and identify direct dependents."""
    by_name = {row['name'].casefold(): row for row in rows}
    groups = {}
    for row in rows:
        if row['group']:
            groups.setdefault(row['group'], []).append(row['name'].casefold())
    requires = {}
    requesters = {}
    named_requesters = {}
    for name, row in by_name.items():
        dependencies = (*row['dependencies'], *(member for group in row['groups'] for member in groups.get(group, ())))
        requires[name] = dependencies
        for dep in row['dependencies']:
            named_requesters.setdefault(dep, set()).add(name)
        for dep in dependencies:
            requesters.setdefault(dep, set()).add(name)
    linked = {name: (title, 'device service') for name, title in bindings.items()}
    for name, row in by_name.items():
        if row['driver']:
            linked.setdefault(name, ('', 'registered driver'))
    consumers = list(linked)
    for name in consumers:
        for consumer in sorted(requesters.get(name, ())):
            if consumer not in linked:
                linked[consumer] = linked[name][0], 'dependent service'
                consumers.append(consumer)
    queue = list(linked)
    unresolved = set()
    for name in queue:
        row = by_name.get(name)
        if row is None:
            unresolved.add(name)
            continue
        title, _ = linked[name]
        for dep in requires[name]:
            if dep not in linked:
                linked[dep] = title, 'required service'
                queue.append(dep)
    paths = {}
    for name, (title, role) in linked.items():
        if name in by_name:
            for path in by_name[name]['images']:
                paths[path] = by_name[name]['name'], title, role
    # With a readable service inventory, a missing named prerequisite has no
    # registered payload. Its unresolved relationship belongs to the requesters.
    sources = {source for name in unresolved for source in requesters.get(name, ())}
    scoped = None
    if not unresolved.intersection(bindings) and all(by_name[name]['images'] for name in sources):
        scoped = {path for name in sources for path in by_name[name]['images']}
    service_ownership = {
        name: (tuple(row['images']), frozenset(requesters.get(name, ())))
        for name, row in by_name.items()
        if row['images'] and not row['driver'] and not row['unreadable_payload']
        and all(group in groups for group in row['groups'])
        and all(dep in by_name for dep in requires[name])
    }
    consumers_by_service = {}
    for name, consumers in requesters.items():
        named = named_requesters.get(name, set())
        consumers_by_service[name] = (
            tuple(by_name[consumer]['name'] for consumer in sorted(named)),
            tuple(by_name[consumer]['name'] for consumer in sorted(consumers - named)),
        )
    return paths, not unresolved, scoped, service_ownership, consumers_by_service


def _normalized(path):
    return ntpath.normcase(ntpath.normpath(path.removeprefix('\\\\?\\'))).rstrip('\\')


@dataclass(frozen=True)
class HardwareSnapshot:
    components: dict
    paths: tuple[str, ...]
    complete: bool
    unknown_paths: tuple[str, ...] = ()
    available: bool = True
    service_listing: tuple | None = None
    preview_unknown_paths: tuple[str, ...] | None = None
    preview_gaps: tuple[str, ...] = ()
    service_ownership: dict | None = None
    service_consumers: dict | None = None

    def services_owned_by(self, path, names):
        # All registered payloads and declared consumers must be inside this installation.
        root = _normalized(path) + '\\'
        names = {name.casefold() for name in names}
        if not names or self.service_ownership is None:
            return False
        for name in names:
            payloads, consumers = self.service_ownership.get(name, ((), ()))
            if not payloads or any(not _normalized(image).startswith(root) for image in payloads):
                return False
            if not names.issuperset(consumers):
                return False
        return True

    def preview_blocks_software(self, path):
        if self.preview_gaps:
            return True
        if self.preview_unknown_paths is None:
            return not self.complete
        return self._overlap(path, self.preview_unknown_paths) is not None

    def match(self, path):
        key = self._overlap(path, self.paths)
        return self.components.get(key)

    def unknown_at(self, path):
        return not self.available or self._overlap(path, self.unknown_paths) is not None

    @staticmethod
    def _overlap(path, paths):
        key = _normalized(path)
        current = key
        while current:
            index = bisect_left(paths, current)
            if index < len(paths) and paths[index] == current:
                return current
            parent = ntpath.dirname(current).rstrip('\\')
            if parent == current:
                break
            current = parent
        prefix = key + '\\'
        index = bisect_left(paths, prefix)
        if index < len(paths) and paths[index].startswith(prefix):
            return paths[index]
        return None


def read_hardware_snapshot():
    if os.name != 'nt':
        return HardwareSnapshot({}, (), False, available=False)
    try:
        bindings, paths, families, devices_complete = _device_bindings(monotonic() + 2)
    except (OSError, AttributeError):
        bindings, paths, families, devices_complete = {}, {}, {}, False
    rows, services_complete = registered_service_configurations()
    related, links_complete, scoped, ownership, consumers = _correlate_services(rows, bindings)
    paths.update(related)
    unmapped_families = set(families)
    if families:
        for package in package_roots(monotonic() + 0.25):
            identity = package.get('full_name')
            location = package.get('location')
            if not isinstance(identity, str) or not isinstance(location, str) or not ntpath.isabs(location):
                continue
            parts = identity.casefold().split('_')
            if len(parts) == 5 and (family := parts[0] + '_' + parts[-1]) in families:
                paths[package['location']] = family, families[family], 'device companion'
                unmapped_families.discard(family)
    components = {_normalized(path): (path, *detail) for path, detail in paths.items()}
    unreadable = [row for row in rows if row['unreadable_payload']]
    unknown = tuple(sorted({_normalized(path) for row in unreadable for path in row['images']}))
    available = devices_complete and bool(rows) and all(row['images'] for row in unreadable)
    registrations = [(image, row['name']) for row in rows for image in row['images']]
    gaps = []
    if not devices_complete or unmapped_families:
        gaps.append('Some Windows device or companion records could not be mapped to an installed path.')
    if not services_complete:
        gaps.append('Some Windows service settings could not be read or mapped to a payload path.')
    if not links_complete and scoped is None:
        gaps.append('Some device service references could not be resolved.')
    preview_paths = (tuple(sorted({_normalized(path) for path in scoped}))
                     if not gaps and scoped is not None else None)
    return HardwareSnapshot(components, tuple(sorted(components)),
                            devices_complete and services_complete and links_complete,
                            unknown, available, (registrations, services_complete),
                            preview_unknown_paths=preview_paths, preview_gaps=tuple(gaps),
                            service_ownership=ownership if services_complete else None,
                            service_consumers=consumers)


_snapshot = None
_snapshot_lock = Lock()


def hardware_snapshot(*, fresh=False):
    """Share one bounded registry/SetupAPI read across one review and its actions."""
    global _snapshot
    with _snapshot_lock:
        if fresh or _snapshot is None or monotonic() >= _snapshot[0]:
            _snapshot = monotonic() + 30, read_hardware_snapshot()
        return _snapshot[1]
