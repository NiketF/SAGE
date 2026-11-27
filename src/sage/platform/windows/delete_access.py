"""Ask Windows whether a path can be deleted, without deleting it.

A refusal is an open failure, Windows resource protection, or a drive root.
Known personal folders and packaged-app locations come from Windows APIs and
the install registration, not from a list of folder names.
"""

from __future__ import annotations

import ctypes
import ntpath
import os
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


def probe(path: str) -> dict | None:
    """Return a refusal when Windows will not delete this path. None means the open succeeded."""
    if os.name != "nt":
        return None
    absolute = ntpath.normpath(path)
    if not ntpath.splitdrive(absolute)[1].strip("\\/"):
        return _block(absolute, "access_denied", "Windows does not allow deleting a drive root.", win_error=5)
    native = absolute if absolute.startswith("\\\\?\\") else "\\\\?\\" + absolute
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(native, _DELETE, _SHARE, None, _OPEN_EXISTING, _BACKUP_AND_REPARSE, None)
    if handle == _INVALID:
        error = ctypes.get_last_error()
        if error not in _DENIED:
            return None
        source = "sharing" if error in {32, 33} else "access_denied"
        reason = ("Windows reported this item in use." if source == "sharing"
                  else "Windows denied delete access to this item.")
        return _block(absolute, source, reason, win_error=error, owner=_owner(native), attributes=_attributes(absolute))
    kernel.CloseHandle(handle)
    if _protected_file(absolute):
        return _block(absolute, "wrp", "Windows resource protection does not allow deleting this file.",
                      attributes=_attributes(absolute))
    return None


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
            roots.append({"name": title or name, "location": ntpath.normpath(folder), "kind": "package"})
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


def _protected_file(path: str) -> bool:
    try:
        sfc = ctypes.WinDLL("sfc")
    except OSError:
        return False
    sfc.SfcIsFileProtected.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR]
    sfc.SfcIsFileProtected.restype = wintypes.BOOL
    return bool(sfc.SfcIsFileProtected(None, path))
