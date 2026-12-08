"""Paths for the source-review edition; resolving configuration creates nothing."""
import os
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]


def configured_path(name, default):
    """Read ASTROFLOW_<NAME>; resolve relative paths against this checkout."""
    raw = os.environ.get('ASTROFLOW_' + name, str(default))
    if not raw.strip() or any(char in raw for char in ['\0', '\n', '\r']):
        raise ValueError('ASTROFLOW_' + name + ' must be a nonempty path without control characters')
    value = Path(raw).expanduser()
    resolved = (value if value.is_absolute() else REPOSITORY / value).resolve()
    if any(char in str(resolved) for char in ['\0', '\n', '\r']):
        raise ValueError('Resolved path contains control characters')
    if name in {'PI_ADP', 'PI_INCLUDE'} and any(char in str(resolved) for char in ['"', '\\']):
        raise ValueError('Vendor include roots cannot contain quotes or backslashes')
    return resolved


def configured_registries():
    """Resolve explicitly supplied ownership registries against the checkout."""
    raw = os.environ.get('ASTROFLOW_RETAINED_REGISTRIES')
    if raw is None or not raw.strip():
        return ()
    entries = raw.split(os.pathsep)
    if any(not entry.strip() for entry in entries):
        raise ValueError('Retained registry paths cannot contain empty entries')
    paths = []
    for entry in entries:
        if any(char in entry for char in ['\0', '\n', '\r']):
            raise ValueError('Retained registry paths contain control characters')
        path = Path(entry).expanduser()
        paths.append((path if path.is_absolute() else REPOSITORY / path).resolve())
    if len(set(paths)) != len(paths):
        raise ValueError('Retained registry paths must be distinct')
    return tuple(paths)
