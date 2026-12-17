"""Windows Shell file operations used by the tree context menu."""

from __future__ import annotations

import ctypes
import os
import shutil
import stat
import sys
from ctypes import wintypes
from contextlib import contextmanager

from .delete_access import recycle_bin_path, windows_system_path

FO_MOVE = 0x0001
FO_COPY = 0x0002
FO_DELETE = 0x0003
FO_RENAME = 0x0004
FOF_ALLOWUNDO = 0x0040
FOF_WANTNUKEWARNING = 0x4000
COINIT_APARTMENTTHREADED = 0x2
SHERB_SILENT = 0x0007
E_UNEXPECTED = -2147418113


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def show_properties(path: str, owner_hwnd: int = 0) -> None:
    """Open the real Windows property sheet from SAGE's long-lived UI process."""
    if not os.path.isabs(path) or '\0' in path:
        raise ValueError('Properties requires an absolute file or folder path.')
    shell32 = ctypes.WinDLL('shell32', use_last_error=True)
    shell32.SHObjectProperties.argtypes = [wintypes.HWND, wintypes.DWORD,
                                          wintypes.LPCWSTR, wintypes.LPCWSTR]
    shell32.SHObjectProperties.restype = wintypes.BOOL
    if not shell32.SHObjectProperties(owner_hwnd, 2, path, None):  # SHOP_FILEPATH
        raise OSError('Windows could not open Properties for this item.')


def _multistring(paths: list[str]) -> ctypes.Array:
    if not paths:
        raise ValueError("Choose at least one file or folder.")
    if any(not os.path.isabs(path) for path in paths):
        raise ValueError("File operations require absolute paths.")
    return ctypes.create_unicode_buffer("\0".join(paths) + "\0\0")


def shell_file_operation(
    action: str,
    sources: list[str],
    destination: str | None = None,
    owner_hwnd: int = 0,
) -> bool:
    """Run a Shell copy/move/rename/recycle operation; return False if cancelled."""
    if os.name != "nt":
        raise RuntimeError("Windows Shell file operations require Windows.")
    actions = {"copy": FO_COPY, "move": FO_MOVE, "rename": FO_RENAME, "recycle": FO_DELETE, "permanent delete": FO_DELETE}
    if action not in actions:
        raise ValueError(f"Unsupported file operation: {action}")
    if action in {"copy", "move", "rename"} and not destination:
        raise ValueError("A destination is required for this operation.")

    if action in {"recycle", "permanent delete"} and any(
        windows_system_path(path, include_ancestors=True) or recycle_bin_path(path) for path in sources
    ):
        raise PermissionError("Use the Windows cleanup action for this location.")
    from_buffer = _multistring(sources)
    to_buffer = _multistring([destination]) if destination else None
    operation = SHFILEOPSTRUCTW()
    operation.hwnd = owner_hwnd
    operation.wFunc = actions[action]
    operation.pFrom = ctypes.cast(from_buffer, wintypes.LPCWSTR)
    operation.pTo = ctypes.cast(to_buffer, wintypes.LPCWSTR) if to_buffer else None
    operation.fFlags = (FOF_ALLOWUNDO if action != "permanent delete" else 0)
    if action == "recycle":
        operation.fFlags |= FOF_WANTNUKEWARNING
    operation.lpszProgressTitle = "SAGE file operation"

    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = [wintypes.LPVOID, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    initialized = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED) >= 0
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
        shell32.SHFileOperationW.restype = ctypes.c_int
        code = shell32.SHFileOperationW(ctypes.byref(operation))
        if code:
            raise OSError(code, f"Windows Shell operation failed (code {code}).")
        return not bool(operation.fAnyOperationsAborted)
    finally:
        if initialized:
            ole32.CoUninitialize()


@contextmanager
def _cleanup_path(path: str, contents_only: bool):
    """Pin directory ancestry against rename/replacement; reject reparse points."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
        wintypes.LPVOID, wintypes.DWORD]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handles = []
    current = path if contents_only else os.path.dirname(path)
    directories = []
    while True:
        directories.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    try:
        for directory in reversed(directories):
            # OPEN_REPARSE_POINT inspects the link itself. Omitting SHARE_DELETE
            # keeps every inspected ancestor fixed until this operation finishes.
            native = directory if directory.startswith('\\\\?\\') else '\\\\?\\' + directory
            handle = kernel.CreateFileW(native, 0x81, 0x3, None, 3, 0x02200000, None)
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error(), f'Cannot open cleanup directory: {directory}')
            handles.append(handle)
            attributes = (wintypes.DWORD * 2)()
            if not kernel.GetFileInformationByHandleEx(handle, 9, attributes, ctypes.sizeof(attributes)):
                raise ctypes.WinError(ctypes.get_last_error(), f'Cannot inspect cleanup directory: {directory}')
            if attributes[0] & 0x400 or not attributes[0] & 0x10:
                raise OSError('Cleanup requires an ordinary directory path without links or junctions.')
        yield
    finally:
        for handle in reversed(handles):
            kernel.CloseHandle(handle)


def delete_permanently(path: str, contents_only: bool = False, rejected: list | None = None, *, validate=None) -> int:
    """Validate and hold the target's directory path before permanent cleanup."""
    absolute = os.path.abspath(path)
    if not os.path.isabs(path) or '\0' in path or not os.path.splitdrive(absolute)[1].strip('\\/'):
        raise ValueError('Refusing to delete a drive root, relative path, or invalid path.')
    if windows_system_path(absolute, include_ancestors=True) or recycle_bin_path(absolute):
        raise PermissionError("Use the Windows cleanup action for this location.")
    with _cleanup_path(absolute, contents_only):
        if validate is not None:
            if not contents_only:
                raise ValueError('Verified cache cleanup requires a contents-only action.')
            return _delete_verified_contents(validate(), rejected)
        return _delete_permanently(absolute, contents_only, rejected)


def _delete_verified_contents(verified: dict[str, int], rejected: list | None) -> int:
    """Remove only inspected entries. A newly added child keeps its directory in place."""
    failures = 0
    for path in sorted(verified, key=lambda entry: entry.count(os.sep), reverse=True):
        try:
            with _cleanup_path(path, contents_only=False):
                info = os.lstat(path)
                if (info.st_ino != verified[path] or stat.S_ISLNK(info.st_mode)
                        or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise PermissionError('This cache entry changed after verification.')
                if stat.S_ISDIR(info.st_mode):
                    os.rmdir(path)
                elif info.st_nlink == 1:
                    os.unlink(path)
                else:
                    raise PermissionError('This cache entry shares storage with another path.')
        except FileNotFoundError:
            continue
        except OSError as exc:
            failures += 1
            if rejected is not None:
                rejected.append((path, getattr(exc, 'winerror', None)))
    return failures


def _delete_permanently(path: str, contents_only: bool = False, rejected: list | None = None) -> int:
    """Delete without the Recycle Bin; return how many items could not be removed.

    Files in use are skipped. Symlinks and junctions are removed, never followed.
    """
    absolute = os.path.abspath(path)
    if not os.path.isabs(path) or not os.path.splitdrive(absolute)[1].strip("\\/"):
        raise ValueError("Refusing to delete a drive root or relative path.")
    failures: list[str] = []

    def note(target: str, exc: OSError | None) -> None:
        failures.append(target)
        if rejected is not None:
            rejected.append((target, getattr(exc, "winerror", None) if exc is not None else None))

    def retry_writable(func, failed: str, error: object) -> None:
        try:
            os.chmod(failed, stat.S_IWRITE)
            func(failed)
        except OSError as exc:
            note(failed, exc if error is None else exc)

    handler = {"onexc": retry_writable} if sys.version_info >= (3, 12) else {"onerror": retry_writable}
    targets = [entry.path for entry in os.scandir(absolute)] if contents_only else [absolute]
    for target in targets:
        try:
            info = os.lstat(target)
            is_link = stat.S_ISLNK(info.st_mode) or bool(
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
            if is_link:
                try:
                    os.unlink(target)
                except OSError:
                    os.rmdir(target)
            elif stat.S_ISDIR(info.st_mode):
                shutil.rmtree(target, **handler)
            else:
                retry_writable(os.unlink, target, None)
        except FileNotFoundError:
            continue
        except OSError as exc:
            note(target, exc)
    return len(failures)


def empty_recycle_bin(drive: str) -> None:
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHEmptyRecycleBinW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.DWORD]
    shell32.SHEmptyRecycleBinW.restype = ctypes.c_long
    code = shell32.SHEmptyRecycleBinW(None, drive.rstrip("\\/") + "\\", SHERB_SILENT)
    if code < 0 and code != E_UNEXPECTED:  # E_UNEXPECTED: the bin was already empty.
        raise OSError(code, f"Could not empty the Recycle Bin (HRESULT {code & 0xFFFFFFFF:#x}).")

