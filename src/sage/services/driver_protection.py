"""Recognize driver evidence before offering a removal suggestion."""
import ntpath
import re


_DRIVER_LABEL = re.compile(r'\b(?:drivers?|driverstore|driverpackages|driverpacks?|wudf|dch)\b', re.I)
_HARDWARE_LABEL = re.compile(
    r'\b(?:processor graphics|graphics media accelerator|graphics control panel|display audio|'
    r'(?:graphics|display|vulkan|directx|opengl|opencl|cuda)\s*(?:rt|run[\s-]?time))\b',
    re.I,
)
_DRIVER_AREAS = {
    'nvidia', 'nvidia corporation', 'nvidia app', 'geforce experience',
    'driver store', 'displaydriver', 'drivercache', 'driver cache',
    'dxcache', 'glcache', 'dxccache', 'd3dscache',
}


def driver_related(path, *labels, vendor_hints=True):
    """Use positive path, file type and registration clues across vendors."""
    parts = ntpath.normpath(path).casefold().split('\\')
    names = [value.replace('_', ' ') for value in (*parts, *labels) if value]
    return (ntpath.splitext(parts[-1])[1] in {'.sys', '.inf'}
            or (vendor_hints and any(part in _DRIVER_AREAS for part in parts))
            or any(_DRIVER_LABEL.search(value) or _HARDWARE_LABEL.search(value) for value in names))


def contains_driver_files(result, frn, *, vendor_hints=True):
    """Check retained descendants without following links."""
    pending = list(result.children.get(frn, ()))
    while pending:
        record = result.records.get(pending.pop())
        if record is None or record.attributes & 0x400:
            continue
        if driver_related(record.name, vendor_hints=vendor_hints):
            return True
        if record.is_directory:
            pending.extend(result.children.get(record.frn, ()))
    return False
