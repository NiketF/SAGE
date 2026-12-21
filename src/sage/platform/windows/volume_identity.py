"""Read-only volume identity for the Windows drive-letter scan roots.

https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-volume
"""
from __future__ import annotations

import ctypes
import ntpath
import os
import re
from ctypes import wintypes

_VOLUME_GUID = re.compile(r"\\\\\?\\volume\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}\\", re.I)


def volume_guid(mount_point: str) -> str | None:
    """Return a canonical volume GUID path, never the drive's display label."""
    if os.name != "nt":
        return None
    # The API requires a trailing backslash; 50 TCHARs fit a GUID path.
    mount_point = ntpath.normpath(mount_point).rstrip("\\") + "\\"
    buffer = ctypes.create_unicode_buffer(50)
    try:
        query = ctypes.WinDLL("kernel32", use_last_error=True).GetVolumeNameForVolumeMountPointW
        query.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        query.restype = wintypes.BOOL
        if query(mount_point, buffer, len(buffer)) and _VOLUME_GUID.fullmatch(buffer.value):
            return buffer.value.casefold()
    except (OSError, AttributeError, ValueError):
        pass
    return None


def volume_mount_point(path: str) -> str | None:
    """Find the mount for a path so a junction is not bound to its old letter."""
    if os.name != "nt":
        return None
    buffer = ctypes.create_unicode_buffer(len(path) + 2)
    try:
        query = ctypes.WinDLL("kernel32", use_last_error=True).GetVolumePathNameW
        query.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        query.restype = wintypes.BOOL
        if query(path, buffer, len(buffer)):
            return buffer.value
    except (OSError, AttributeError, ValueError):
        pass
    return None
