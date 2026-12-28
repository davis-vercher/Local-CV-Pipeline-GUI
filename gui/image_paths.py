"""Windows-safe project paths and inventories; never traverse reparse points."""
from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
import re
import stat

JPEG_SUFFIXES = {'.jpg', '.jpeg'}
STANDARD_NAME = re.compile(r'IMG([0-9]{7})\.jpg\Z')
MAX_SEQUENCE = 9_999_999


def relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or '\\' in value:
        raise ValueError('Expected a nonempty project-relative path using / separators.')
    p = PureWindowsPath(value)
    if p.anchor or any(part in ('', '.', '..') for part in value.split('/')):
        raise ValueError('Absolute or traversing image paths are not allowed.')
    for part in value.split('/'):
        if part.endswith((' ', '.')) or any(ord(c) < 32 or c in '<>:"|?*' for c in part):
            raise ValueError('Unsafe Windows path component.')
        base = part.split('.')[0].upper()
        if base in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}:
            raise ValueError('Reserved Windows path component.')
    return value


def is_reparse(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def safe_path(root: Path, value: str) -> Path:
    relative_path(value)
    root = root.absolute()
    # Check all existing ancestors, including the project root's parents.
    for ancestor in reversed((root, *root.parents)):
        if ancestor.exists() and is_reparse(ancestor):
            raise ValueError(f'Unsafe filesystem link: {ancestor}')
    target = root
    for part in value.split('/'):
        target = target / part
        if os.path.lexists(target) and is_reparse(target):
            raise ValueError(f'Unsafe filesystem link: {target}')
    return target


def inventory(root: Path, cancel=None, progress=None):
    """Yield entries without following links. Enumeration/access errors propagate."""
    safe_path(root, '__path_check__')
    if not root.is_dir():
        raise FileNotFoundError(f'Project folder is missing: {root}')
    folders = [root]
    count = 0
    while folders:
        folder = folders.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                if cancel and cancel.is_set():
                    raise InterruptedError('Operation cancelled.')
                path = Path(entry.path)
                linked = is_reparse(path)
                directory = entry.is_dir(follow_symlinks=False)
                count += 1
                if progress:
                    progress(count)
                yield path, directory, linked
                if directory and not linked:
                    folders.append(path)


def lifecycle(value: str) -> str:
    parts = value.split('/')
    prefix = [part.casefold() for part in parts[:2]]
    if len(parts) == 3 and prefix == ['intake', 'unsorted']:
        return 'unsorted'
    if len(parts) == 4 and prefix == ['intake', 'sorted']:
        return 'sorted'
    return 'other'


def move_exclusive(source: Path, target: Path) -> None:
    """No replacement, including on POSIX test hosts."""
    if os.name == 'nt':
        os.rename(source, target)  # Windows rename fails if the target exists.
    else:
        if source.is_dir():
            if os.path.lexists(target):
                raise FileExistsError(str(target))
            os.rename(source, target)
        else:
            os.link(source, target)
            source.unlink()
