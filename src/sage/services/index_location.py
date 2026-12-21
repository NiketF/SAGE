"""Choose and remember a private, fixed-NTFS location for the rebuildable index."""
from __future__ import annotations

import ctypes
import json
import ntpath
import os
import re
import stat
import subprocess
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from ..platform.windows.drives import list_ntfs_volumes
from ..platform.windows.volume_identity import volume_guid

_INDEX_NAME = "index.sqlite3"
_FOLDER_PREFIX = "SAGE Index-"


def profile_folder() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".sage") / "SAGE"


def _directory_id(folder: Path) -> int:
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("The index folder is no longer a regular local directory.")
    identity = folder.stat().st_ino
    if not identity:
        raise OSError("Windows could not verify the index folder identity.")
    return identity


def _create_private_directory(folder: Path) -> None:
    # Set the protected DACL at creation, before any private metadata is written.
    whoami = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"
    try:
        output = subprocess.check_output(
            [str(whoami), "/user", "/fo", "csv", "/nh"],
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=5,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        raise OSError("Could not identify the Windows user.") from exc
    match = re.search(rb'"(S-1-(?:[0-9]+-)*[0-9]+)"', output)
    if not match:
        raise OSError("Could not identify the Windows user.")
    sid = match[1].decode("ascii")

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", wintypes.BOOL)]

    descriptor = ctypes.c_void_p()
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
                        ctypes.POINTER(wintypes.DWORD))
    convert.restype = wintypes.BOOL
    create = kernel.CreateDirectoryW
    create.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes))
    create.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    if not convert(f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)", 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        security = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        if not create(str(folder), ctypes.byref(security)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(descriptor)


@dataclass(frozen=True)
class IndexLocation:
    folder: Path
    drive_id: str = ""
    directory_id: int = 0
    error: str = ""

    @property
    def db_path(self) -> str:
        return str(self.folder / _INDEX_NAME)

    def checked_path(self) -> str:
        if self.error:
            raise OSError(self.error)
        if self.drive_id:
            try:
                available = (volume_guid(self.folder.anchor) == self.drive_id
                             and _directory_id(self.folder) == self.directory_id)
            except OSError:
                available = False
            if not available:
                raise OSError(f"Index folder is unavailable: {self.folder}. Reconnect its drive and reopen SAGE.")
        return self.db_path


# Set once by desktop startup. Explicit temporary DriveIndex paths do not use this setting.
current: IndexLocation | None = None


def _read_location(setting: Path, profile: Path) -> IndexLocation:
    record = json.loads(setting.read_text(encoding="utf-8"))
    if record == {"profile": True}:
        return IndexLocation(profile)
    path = Path(record["folder"])
    if (path.parent != Path(path.anchor) or not re.fullmatch(r"[A-Z]:\\", path.anchor, re.I)
            or not re.fullmatch(_FOLDER_PREFIX + r"[0-9a-f]{12}", path.name)
            or not isinstance(record["drive_id"], str) or not record["drive_id"]
            or type(record["directory_id"]) is not int or record["directory_id"] <= 0):
        raise ValueError("Invalid index location")
    return IndexLocation(path, record["drive_id"], record["directory_id"])


def choose_index_location(profile: Path) -> IndexLocation:
    """Rank fixed NTFS drives by user-available free bytes, and keep the saved choice."""
    if os.name != "nt":
        return IndexLocation(profile)
    setting = profile / "index-location.json"
    try:
        return _read_location(setting, profile)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError):
        return IndexLocation(profile, error=f"Index location setting could not be read: {setting}. No index was rebuilt.")

    location = IndexLocation(profile)
    record = {"profile": True}
    try:
        profile.mkdir(parents=True, exist_ok=True)
        profile_free = _free_for_user(profile.anchor)
        volumes = list_ntfs_volumes()
        candidates = []
        for volume in volumes:
            if not volume.volume_guid or volume.drive.casefold() == profile.drive.casefold():
                continue
            root = volume.drive + "\\"
            try:
                free = _free_for_user(root)
            except OSError:
                continue
            if free > profile_free:
                candidates.append((free, root, volume.volume_guid))
        for _, root, identity in sorted(candidates, reverse=True):
            folder = Path(root) / (_FOLDER_PREFIX + uuid4().hex[:12])
            try:
                _create_private_directory(folder)
                directory_id = _directory_id(folder)
            except OSError:
                continue
            location = IndexLocation(folder, identity, directory_id)
            record = {"folder": str(folder), "drive_id": identity, "directory_id": directory_id}
            break
        try:
            with setting.open("x", encoding="utf-8") as stream:
                json.dump(record, stream)
        except FileExistsError:
            return _read_location(setting, profile)
        return location
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return IndexLocation(profile, error=f"SAGE could not save its index location in {profile}. The index is unavailable.")


def _free_for_user(root: str) -> int:
    # Unlike volume-wide free bytes, this respects per-user disk quotas.
    value = ctypes.c_ulonglong()
    function = ctypes.WinDLL("kernel32", use_last_error=True).GetDiskFreeSpaceExW
    function.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_ulonglong),
                         ctypes.POINTER(ctypes.c_ulonglong), ctypes.POINTER(ctypes.c_ulonglong))
    function.restype = wintypes.BOOL
    if not function(root, ctypes.byref(value), None, None):
        raise ctypes.WinError(ctypes.get_last_error())
    return value.value


def startup_message(location: IndexLocation) -> str:
    try:
        location.checked_path()
    except OSError as exc:
        return f"File index unavailable. {exc} You can still scan and browse."
    if location.drive_id:
        return f"File index: {location.db_path}. SAGE uses this private folder for its scan database."
    return f"File index: {location.db_path}. SAGE is using your Windows app-data folder."


def managed_folder(drive_id: str | None) -> str | None:
    return ntpath.normcase(str(current.folder)) if current and drive_id and current.drive_id == drive_id else None
