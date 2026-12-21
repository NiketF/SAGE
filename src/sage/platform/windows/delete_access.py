"""Ask Windows whether a path can be deleted, without deleting it.

A refusal is an open failure, Windows resource protection, or a drive root.
Known personal folders and packaged-app locations come from Windows APIs and
the install registration, not from a list of folder names.
"""

from __future__ import annotations

import ctypes
from functools import cache
import json
import ntpath
import os
import re
import subprocess
import time
from ctypes import wintypes

_DELETE = 0x00010000
_READ_CONTROL = 0x00020000
_SHARE = 0x00000007
_OPEN_EXISTING = 3
_BACKUP_AND_REPARSE = 0x02200000
_INVALID = ctypes.c_void_p(-1).value
_DENIED = {5, 32, 33}

# Desktop, Documents, Downloads, Pictures, Music, Videos.
_PERSONAL_FOLDERS = (
    "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "374DE290-123F-4565-9164-39C4925E467B",
    "33E28130-4E1C-4679-AE0A-E5C5C5C5E8B8",
    "4BD8D571-6D19-48D3-BE97-422220080E43",
    "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
)


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", wintypes.BYTE * 8)]


def windows_system_path(path: str, *, include_ancestors: bool = False) -> bool:
    """Check the active installation boundary independently of delete access."""
    def key(value):
        return ntpath.normcase(ntpath.normpath(value.removeprefix("\\\\?\\"))).rstrip("\\")

    target = key(path)
    root = key(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or
               ntpath.join((os.environ.get("SystemDrive") or "C:") + "\\", "Windows"))
    return (target == root or target.startswith(root + "\\") or
            include_ancestors and root.startswith(target + "\\"))


def windows_service_data_paths() -> tuple[str, ...]:
    """Read the data roots declared by the built-in security and search services."""
    if os.name != "nt":
        return ()
    import winreg

    paths = set()
    for key, field in (
        (r"SOFTWARE\Microsoft\Windows Defender", "ProductAppDataPath"),
        (r"SOFTWARE\Microsoft\Windows Search", "DataDirectory"),
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
                value, _ = winreg.QueryValueEx(handle, field)
        except OSError:
            continue
        if isinstance(value, str):
            path = ntpath.normpath(os.path.expandvars(value))
            drive, tail = ntpath.splitdrive(path)
            if drive and ntpath.isabs(path) and tail.strip("\\"):
                paths.add(path)
    return tuple(sorted(paths))


def recycle_bin_path(path: str) -> bool:
    """Match the Windows-managed Recycle Bin tree on a volume."""
    path = ntpath.normpath(path.removeprefix("\\\\?\\"))
    drive, tail = ntpath.splitdrive(path)
    return bool(drive and tail.lstrip("\\").split("\\", 1)[0].casefold() == '$recycle.bin')


def probe(path: str) -> dict | None:
    """Return a refusal when Windows will not delete this path. None means the open succeeded."""
    if os.name != "nt":
        return _block(path, "unchecked", "Windows checks are unavailable on this platform.")
    absolute = ntpath.normpath(path)
    if not ntpath.splitdrive(absolute)[1].strip("\\/"):
        return _block(absolute, "access_denied", "Windows does not allow deleting a drive root.", win_error=5)
    native = absolute if absolute.startswith("\\\\?\\") else "\\\\?\\" + absolute
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    if _protected_file(absolute):
        return _block(absolute, "wrp", "Windows Resource Protection covers this file.",
                      attributes=_attributes(absolute))
    handle = kernel.CreateFileW(native, _DELETE, _SHARE, None, _OPEN_EXISTING, _BACKUP_AND_REPARSE, None)
    if handle == _INVALID:
        error = ctypes.get_last_error()
        if error not in _DENIED:
            return _block(absolute, "unchecked", f"Windows could not verify delete access (error {error}).",
                          win_error=error)
        source = "sharing" if error in {32, 33} else "access_denied"
        reason = ("Windows reported this item in use." if source == "sharing"
                  else "Windows denied delete access to this item.")
        return _block(absolute, source, reason, win_error=error, owner=_owner(native), attributes=_attributes(absolute))
    kernel.CloseHandle(handle)
    return None


def registered_dependencies(path: str) -> tuple[list[str], bool]:
    """Find service and driver payloads at or below this path without opening any files."""
    images, complete = registered_service_images()
    target = ntpath.normcase(ntpath.normpath(path))
    return sorted({name for image, name in images
                   if image == target or image.startswith(target.rstrip("\\") + "\\")}), complete


def registered_service_images(*, with_types=False):
    """Read service and driver paths once for a folder inventory."""
    if os.name != "nt":
        return [], False
    import winreg

    windows = os.environ.get("SystemRoot", r"C:\Windows")
    matches = []
    complete = True
    # Service ImagePath can contain arguments. Test the executable path, never
    # the service's display name or a substring of an unrelated directory.
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services") as services:
            for index in range(winreg.QueryInfoKey(services)[0]):
                name = winreg.EnumKey(services, index)
                try:
                    with winreg.OpenKey(services, name) as service:
                        images = []
                        service_type = None
                        try:
                            service_type = winreg.QueryValueEx(service, "Type")[0]
                        except FileNotFoundError:
                            pass
                        except OSError:
                            complete = False
                        try:
                            images.append(winreg.QueryValueEx(service, "ImagePath")[0])
                        except FileNotFoundError:
                            pass
                        # ServiceDll describes a Win32 service hosted by a process.
                        # Kernel and filesystem drivers load their ImagePath instead.
                        if not isinstance(service_type, int) or not service_type & 0x0b:
                            try:
                                with winreg.OpenKey(service, "Parameters") as parameters:
                                    images.append(winreg.QueryValueEx(parameters, "ServiceDll")[0])
                            except FileNotFoundError:
                                pass
                        if with_types and images and not isinstance(service_type, int):
                            complete = False
                except OSError:
                    # Some unrelated system registrations can be unreadable.
                    # Keep any readable evidence and report this partial view.
                    complete = False
                    continue
                for image in images:
                    if not isinstance(image, str):
                        continue
                    image = os.path.expandvars(image.strip())
                    if image.startswith('"'):
                        image = image.split('"', 2)[1]
                    else:
                        image = re.split(r"(?i)(?<=\.exe)\s|(?<=\.sys)\s|(?<=\.dll)\s", image, maxsplit=1)[0]
                    image = image.removeprefix("\\??\\").removeprefix("\\\\?\\")
                    if image.lower().startswith("\\systemroot\\"):
                        image = ntpath.join(windows, image[len("\\systemroot\\"):])
                    elif image.lower().startswith("system32\\"):
                        image = ntpath.join(windows, image)
                    image = ntpath.normcase(ntpath.normpath(image))
                    matches.append((image, name, service_type) if with_types else (image, name))
    except OSError:
        complete = False
    return matches, complete


def personal_folders() -> tuple[str, ...]:
    if os.name != "nt":
        return ()
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    ole = ctypes.WinDLL("ole32", use_last_error=True)
    shell.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(_GUID), wintypes.DWORD, wintypes.HANDLE,
                                            ctypes.POINTER(ctypes.c_wchar_p)]
    shell.SHGetKnownFolderPath.restype = ctypes.c_long
    ole.CoTaskMemFree.argtypes = [wintypes.LPVOID]
    found = []
    for text in _PERSONAL_FOLDERS:
        pointer = ctypes.c_wchar_p()
        if shell.SHGetKnownFolderPath(ctypes.byref(_make_guid(text)), 0, None, ctypes.byref(pointer)) != 0:
            continue
        if pointer.value:
            found.append(ntpath.normpath(pointer.value))
        ole.CoTaskMemFree(ctypes.cast(pointer, ctypes.c_void_p))
    return tuple(dict.fromkeys(found))


def personal_storage_path(path: str, known_folders: tuple[str, ...]) -> bool:
    """Exclude personal roots and folders that would remove them as descendants."""
    if recycle_bin_path(path):
        return True
    path = ntpath.normcase(ntpath.normpath(path.removeprefix("\\\\?\\"))).rstrip("\\")
    parts = ntpath.splitdrive(path)[1].strip("\\").split("\\")
    if any(part == 'onedrive' or part.startswith('onedrive - ') for part in parts):
        return True
    if len(parts) >= 3 and parts[0] == 'users' and parts[2] in {
        'desktop', 'documents', 'downloads', 'music', 'pictures', 'videos',
    }:
        return True
    if not ntpath.splitdrive(path)[1]:
        return False
    for folder in known_folders:
        root = ntpath.normcase(ntpath.normpath(folder)).rstrip("\\")
        if path == root or path.startswith(root + "\\") or root.startswith(path + "\\"):
            return True
    return False


def provisioned_app_names() -> list[str]:
    """Read AppX/MSIX package names provisioned for new users on this PC."""
    if os.name != "nt":
        raise RuntimeError("The provisioned app inventory requires Windows.")
    windows = os.environ.get("SystemRoot") or r"C:\Windows"
    powershell = ntpath.join(windows, r"System32\WindowsPowerShell\v1.0\powershell.exe")
    query = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new(); "
        "$names = @(Get-AppxProvisionedPackage -Online | Select-Object -ExpandProperty DisplayName); "
        "ConvertTo-Json -InputObject $names -Compress"
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", query],
        stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=12,
        creationflags=subprocess.CREATE_NO_WINDOW, check=True,
    )
    names = json.loads(result.stdout)
    if not isinstance(names, list) or any(
        not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9.-]+", name)
        for name in names
    ):
        raise ValueError("Unexpected format in the Windows provisioned app inventory.")
    return sorted(set(names), key=str.casefold)


def package_roots(deadline: float) -> list[dict]:
    """Packaged apps and the install folders Windows recorded for them."""
    if os.name != "nt":
        return []
    import winreg
    roots = []
    key_path = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path)
    except OSError:
        return []
    with key:
        for index in range(winreg.QueryInfoKey(key)[0]):
            if time.monotonic() >= deadline:
                break
            try:
                name = winreg.EnumKey(key, index)
                with winreg.OpenKey(key, name) as package:
                    folder, _kind = winreg.QueryValueEx(package, "PackageRootFolder")
                    try:
                        display, _kind = winreg.QueryValueEx(package, "DisplayName")
                    except OSError:
                        display = name
            except OSError:
                continue
            if not isinstance(folder, str) or not os.path.isabs(folder):
                continue
            title = display if isinstance(display, str) and display and not display.startswith("@") else ntpath.basename(folder)
            roots.append({"name": title or name, "location": ntpath.normpath(folder), "kind": "package", "full_name": name})
    return roots


def _make_guid(text: str) -> _GUID:
    raw = bytes.fromhex(text.replace("-", ""))
    return _GUID.from_buffer_copy(raw[:4][::-1] + raw[4:6][::-1] + raw[6:8][::-1] + raw[8:])


def _block(path, source, reason, *, win_error=None, owner=None, attributes=None):
    return {"path": path, "name": ntpath.basename(path) or path, "source": source, "reason": reason,
            "win_error": win_error, "owner": owner, "attributes": attributes}


def _attributes(path: str):
    try:
        return getattr(os.lstat(path), "st_file_attributes", None)
    except OSError:
        return None


def _owner(native: str) -> str | None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(native, _READ_CONTROL, _SHARE, None, _OPEN_EXISTING, _BACKUP_AND_REPARSE, None)
    if handle == _INVALID:
        return None
    owner = ctypes.c_void_p()
    security = ctypes.c_void_p()
    try:
        adv.GetSecurityInfo.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p,
                                        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        adv.GetSecurityInfo.restype = wintypes.DWORD
        if adv.GetSecurityInfo(handle, 1, 1, ctypes.byref(owner), None, None, None, ctypes.byref(security)):
            return None
        name = ctypes.create_unicode_buffer(256)
        domain = ctypes.create_unicode_buffer(256)
        name_size = wintypes.DWORD(len(name))
        domain_size = wintypes.DWORD(len(domain))
        use = wintypes.DWORD()
        adv.LookupAccountSidW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPWSTR,
                                          ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
                                          ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
        adv.LookupAccountSidW.restype = wintypes.BOOL
        if not adv.LookupAccountSidW(None, owner, name, ctypes.byref(name_size), domain,
                                     ctypes.byref(domain_size), ctypes.byref(use)):
            return None
        return f"{domain.value}\\{name.value}" if domain.value else name.value
    finally:
        kernel.CloseHandle(handle)
        if security.value:
            ctypes.WinDLL("kernel32").LocalFree(security)


@cache
def wrp_file_probe():
    """Return the documented WRP file predicate, or None if unavailable."""
    if os.name != "nt":
        return None
    try:
        check = ctypes.WinDLL("sfc").SfcIsFileProtected
        check.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR]
        check.restype = wintypes.BOOL
    except (OSError, AttributeError):
        return None

    def protected(path):
        return bool(check(None, path))

    return protected


def _protected_file(path: str) -> bool:
    check = wrp_file_probe()
    return bool(check is not None and check(path))


def registered_service_configurations():
    """Enrich normalized payloads with the Windows service dependency graph."""
    images, complete = registered_service_images(with_types=True)
    if os.name != "nt":
        return [], False
    import winreg
    payloads = {}
    for path, name, _ in images:
        if ntpath.isabs(path):
            payloads.setdefault(name.casefold(), []).append(path)

    def read(key, name, default):
        try:
            return winreg.QueryValueEx(key, name)[0]
        except FileNotFoundError:
            return default

    rows = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services") as services:
            for index in range(winreg.QueryInfoKey(services)[0]):
                name = winreg.EnumKey(services, index)
                try:
                    with winreg.OpenKey(services, name) as key:
                        kind = read(key, "Type", 0)
                        group = read(key, "Group", "")
                        dependencies = read(key, "DependOnService", [])
                        groups = read(key, "DependOnGroup", [])
                    if not isinstance(kind, int) or not isinstance(group, str):
                        complete = False
                        continue
                    if not all(isinstance(values, list) and all(isinstance(v, str) for v in values)
                               for values in (dependencies, groups)):
                        complete = False
                        continue
                except OSError:
                    complete = False
                    continue
                if not kind:
                    continue
                paths = tuple(dict.fromkeys(payloads.get(name.casefold(), ())))
                rows.append({"name": name, "images": paths, "driver": bool(kind & 3),
                             "group": group.casefold(), "unreadable_payload": not paths,
                             "dependencies": tuple(v.casefold() for v in dependencies if not v.startswith("+")),
                             "groups": tuple(v.lstrip("+").casefold() for v in
                                             [*groups, *(v for v in dependencies if v.startswith("+"))])})
    except OSError:
        complete = False
    return rows, complete
