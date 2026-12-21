"""Recognize driver evidence before offering a removal suggestion."""
import ntpath
import re


_DRIVER_LABEL = re.compile(r'\b(?:drivers?|driverstore|driverpackages|driverpacks?|wudf|dch)\b', re.I)
_HARDWARE_LABEL = re.compile(
    r'\b(?:processor graphics|graphics media accelerator|graphics control panel|display audio|'
    r'(?:graphics|display|vulkan|directx|opengl|opencl|cuda)\s*(?:rt|run[\s-]?time))\b',
    re.I,
)
_DRIVER_SUITE_NAMES = {'nvidia', 'nvidia corporation', 'nvidia app', 'geforce experience'}
_DRIVER_AREAS = _DRIVER_SUITE_NAMES | {
    'driver store', 'displaydriver', 'drivercache', 'driver cache',
    'dxcache', 'glcache', 'dxccache', 'd3dscache',
}


def driver_suite_name(name):
    return name.casefold() in _DRIVER_SUITE_NAMES


def driver_suite_container(parts):
    # A suite root in a software location groups separately managed contents.
    return bool(parts and driver_suite_name(parts[-1]) and (
        len(parts) == 1
        or parts[0] in {'program files', 'program files (x86)', 'programdata'}
        or (parts[0] == 'users' and parts[2:3] == ['appdata'])
    ))


def driver_related(path, *labels, vendor_hints=True):
    """Use positive path, file type and registration clues across vendors."""
    parts = ntpath.normpath(path).casefold().split('\\')
    names = [value.replace('_', ' ') for value in (*parts, *labels) if value]
    return (ntpath.splitext(parts[-1])[1] in {'.sys', '.inf'}
            or (vendor_hints and any(part in _DRIVER_AREAS for part in parts))
            or any(_DRIVER_LABEL.search(value) or _HARDWARE_LABEL.search(value) for value in names))


def driver_payload(name):
    """Recognize a possible kernel driver or installation manifest by file type."""
    return ntpath.splitext(name.casefold())[1] in {'.sys', '.inf'}


def contains_driver_files(result, frn, *, vendor_hints=True):
    """Check retained descendants without following links."""
    pending = list(result.children.get(frn, ()))
    while pending:
        record = result.records.get(pending.pop())
        if record is None or record.attributes & 0x400:
            continue
        if (driver_related(record.name) if vendor_hints else
                not record.is_directory and driver_payload(record.name)):
            return True
        if record.is_directory:
            pending.extend(result.children.get(record.frn, ()))
    return False
