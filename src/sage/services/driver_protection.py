"""Recognize driver evidence before offering a removal suggestion."""
import ntpath
import re


_DRIVER_LABEL = re.compile(r'\b(?:drivers?|driverstore|driverpackages|driverpacks?|wudf|dch)\b', re.I)
_DRIVER_AREAS = {
    'nvidia', 'nvidia corporation', 'nvidia app', 'geforce experience',
    'driver store', 'displaydriver', 'drivercache', 'driver cache',
    'dxcache', 'glcache', 'dxccache', 'd3dscache',
}


def driver_related(path, *labels):
    """Use positive path, file type and registration clues across vendors."""
    parts = ntpath.normpath(path).casefold().split('\\')
    return (ntpath.splitext(parts[-1])[1] in {'.sys', '.inf'}
            or any(part in _DRIVER_AREAS or _DRIVER_LABEL.search(part.replace('_', ' ')) for part in parts)
            or any(_DRIVER_LABEL.search(label.replace('_', ' ')) for label in labels if label))


def contains_driver_files(result, frn):
    """Check retained descendants without following links."""
    pending = list(result.children.get(frn, ()))
    while pending:
        record = result.records.get(pending.pop())
        if record is None or record.attributes & 0x400:
            continue
        if driver_related(record.name):
            return True
        if record.is_directory:
            pending.extend(result.children.get(record.frn, ()))
    return False
