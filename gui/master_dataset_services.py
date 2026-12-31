"""Non-mutating dataset snapshots, paged previews, and validated image actions."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import os
from pathlib import Path
import stat

from PIL import Image, ImageOps
from image_models import ManagedImage, ManifestError, MappingError
from image_paths import safe_path, relative_path, lifecycle, JPEG_SUFFIXES
from image_copy import jpeg_info, check_cancel
from image_tracking import move_image, recycle_image

PAGE_SIZE = 50


def observation(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@dataclass(frozen=True)
class DatasetImage:
    image: ManagedImage
    observed: tuple

    @property
    def image_id(self): return self.image.image_id
    @property
    def name(self): return self.image.current_name
    @property
    def relative_path(self): return self.image.current_relative_path


@dataclass(frozen=True)
class DatasetClass:
    name: str
    path: Path
    images: tuple = ()
    unregistered: tuple = ()
    invalid: tuple = ()
    missing: tuple = ()
    nested_folder_count: int = 0
    warnings: tuple = ()
    observed: tuple = ()
    error: str | None = None

    @property
    def direct_jpegs(self): return len(self.images)


@dataclass(frozen=True)
class DatasetSnapshot:
    project_id: str
    revision: int
    classes: tuple = ()
    warnings: tuple = ()

    @property
    def total_jpegs(self): return sum(c.direct_jpegs for c in self.classes)
    @property
    def nested_folder_count(self): return sum(c.nested_folder_count for c in self.classes)
    @property
    def unregistered(self): return [p for c in self.classes for p in c.unregistered]
    @property
    def invalid(self): return [p for c in self.classes for p in c.invalid]
    @property
    def missing(self): return [p for c in self.classes for p in c.missing]

    def get_class(self, name):
        return next((c for c in self.classes if c.name.casefold() == name.casefold()), None)


def class_folder(root, name):
    relative_path(name)
    if '/' in name:
        raise ValueError('Choose a direct class in this project.')
    path = safe_path(root, f'intake/sorted/{name}')
    if not path.is_dir():
        raise FileNotFoundError(f'The class folder is missing: {path}')
    return path


def scan_classes(root, manifest, mappings, cancel=None):
    """One direct scan per class; no fingerprints, writes, or recursive adoption."""
    sorted_folder = safe_path(root, 'intake/sorted')
    if not sorted_folder.exists():
        return ()
    classes = []
    with os.scandir(sorted_folder) as folders:
        for entry in folders:
            check_cancel(cancel)
            info = entry.stat(follow_symlinks=False)
            if entry.is_symlink() or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if entry.is_dir(follow_symlinks=False):
                classes.append(entry.name)
    mapped = [mappings[k] for k in '0123456789' if mappings.get(k) in classes]
    ordered = mapped + sorted((c for c in classes if c not in mapped), key=str.casefold)
    by_class = {}
    for image in manifest.images if manifest else ():
        if image.lifecycle_state == 'sorted':
            parts = image.current_relative_path.split('/')
            by_class.setdefault(parts[2].casefold(), {})[image.current_relative_path.casefold()] = image
    result = []
    for name in ordered:
        check_cancel(cancel)
        path = class_folder(root, name)
        known = by_class.get(name.casefold(), {})
        present, images, unknown, invalid, linked = set(), [], [], [], []
        nested, error = 0, None
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    check_cancel(cancel)
                    relative = f'intake/sorted/{name}/{entry.name}'
                    info = entry.stat(follow_symlinks=False)
                    if entry.is_symlink() or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        linked.append(f'Unsafe link skipped: {relative}')
                    elif entry.is_dir(follow_symlinks=False):
                        nested += 1
                    elif entry.is_file(follow_symlinks=False) and Path(entry.name).suffix.casefold() in JPEG_SUFFIXES:
                        image = known.get(relative.casefold())
                        if image:
                            present.add(relative.casefold())
                            # Windows DirEntry.stat can report zero device/inode
                            # values; use the same stat API as action revalidation.
                            images.append(DatasetImage(image, observation(Path(entry.path))))
                        else:
                            try:
                                if jpeg_info(Path(entry.path)):
                                    unknown.append(relative)
                                else:
                                    invalid.append(relative)
                            except OSError as exc:
                                invalid.append(f'{relative}: {exc}')
        except OSError as exc:
            error = f'{path}: {exc}'
        missing = tuple(i.current_relative_path for key, i in known.items() if key not in present)
        result.append(DatasetClass(name, path, tuple(sorted(images, key=lambda i: (i.name.casefold(), i.image_id))),
                                   tuple(unknown), tuple(invalid), missing, nested, tuple(linked), observation(path), error))
    return tuple(result)


def load_dataset(store, root, cancel=None):
    root = root.absolute()
    if not root.is_dir():
        raise FileNotFoundError(f'The project folder is missing: {root}')
    sorted_folder = safe_path(root, 'intake/sorted')
    if not sorted_folder.exists() and not store.manifest_path.exists() and not store.backup_path.exists():
        return DatasetSnapshot(store.project_id, 0)
    state = store.inspect_manifest()
    warnings = []
    try:
        mappings = store.load_mappings()
    except MappingError as error:
        mappings = {}
        warnings.append(f'Class mappings are unavailable; alphabetical order is used. {error}')
    classes = scan_classes(root, state, mappings, cancel)
    known_classes = {c.name.casefold() for c in classes}
    missing_classes = {i.current_relative_path.split('/')[2] for i in state.images
                       if i.lifecycle_state == 'sorted' and i.current_relative_path.split('/')[2].casefold() not in known_classes}
    warnings.extend(f'Tracked class folder is missing: {name}. Use Home Refresh to reconcile.' for name in sorted(missing_classes))
    return DatasetSnapshot(store.project_id, state.revision, classes, tuple(warnings))


def page_values(count, page):
    pages = max(1, math.ceil(count / PAGE_SIZE))
    page = min(max(0, page), pages - 1)
    start = page * PAGE_SIZE
    return page, pages, start, min(count, start + PAGE_SIZE)


def column_count(width):
    return max(1, min(5, int(width) // 180))


def preview_key(project_id, entry, size):
    return project_id, entry.image_id, entry.relative_path, entry.observed, tuple(size)


def decode_preview(root, entry, size):
    path = safe_path(root, entry.relative_path)
    if observation(path) != entry.observed:
        raise ManifestError('This file changed. Refresh the gallery before opening it.')
    with Image.open(path) as source:
        if source.format != 'JPEG':
            raise ValueError('The tracked file is no longer a JPEG.')
        if size:
            source.draft('RGB', size)
        display = ImageOps.exif_transpose(source).convert('RGB')
        if size:
            display.thumbnail(size, Image.Resampling.LANCZOS)
        result = display
    if observation(path) != entry.observed:
        result.close()
        raise ManifestError('The image changed while loading. Refresh the gallery.')
    return result


class PreviewCache:
    """Pillow-only cache. The UI owns PhotoImages for the current page/view."""
    def __init__(self, max_items=150, max_bytes=64 * 1024 * 1024):
        self.max_items, self.max_bytes = max_items, max_bytes
        self.items = OrderedDict()
        self.bytes = 0

    def get(self, key):
        if key not in self.items: return None
        self.items.move_to_end(key)
        return self.items[key].copy()

    def put(self, key, image):
        if key in self.items:
            old = self.items.pop(key)
            self.bytes -= old.width * old.height * len(old.getbands())
            old.close()
        self.items[key] = image.copy()
        self.bytes += image.width * image.height * len(image.getbands())
        while self.items and (len(self.items) > self.max_items or self.bytes > self.max_bytes):
            _, old = self.items.popitem(last=False)
            self.bytes -= old.width * old.height * len(old.getbands())
            old.close()

    def clear(self):
        for image in self.items.values(): image.close()
        self.items.clear()
        self.bytes = 0


def _validate_action(store, root, entry):
    state = store.inspect_manifest()
    image = state.by_id().get(entry.image_id)
    if not image or image.current_relative_path != entry.relative_path or image.lifecycle_state != 'sorted':
        raise ManifestError('The selected image changed. Refresh the gallery before continuing.')
    class_folder(root, image.current_relative_path.split('/')[2])
    source = safe_path(root, image.current_relative_path)
    if not source.is_file() or observation(source) != entry.observed:
        raise ManifestError('The selected file changed or disappeared. Refresh before continuing.')
    with source.open('rb') as stream:
        stream.read(1)  # Distinguish an unreadable file from a decoder-only error.
    return state, image


def move_dataset_image(store, root, entry, destination, destination_observed=None):
    with store.operation_lock:
        _, image = _validate_action(store, root, entry)
        source_class = image.current_relative_path.split('/')[2]
        if destination.casefold() == source_class.casefold():
            raise ValueError('Choose a different class.')
        folder = class_folder(root, destination)
        if destination_observed and observation(folder)[:2] != destination_observed[:2]:
            raise ManifestError('The destination class changed. Refresh before moving.')
        return move_image(store, root, image.image_id, image.current_relative_path, f'intake/sorted/{destination}',
                          expected_observation=entry.observed, expected_destination_identity=observation(folder)[:2])


def recycle_dataset_image(store, root, entry, recycle=None):
    with store.operation_lock:
        _validate_action(store, root, entry)
        if recycle is None:
            from send2trash import send2trash
            recycle = send2trash
        return recycle_image(store, root, entry.image_id, entry.relative_path, recycle, expected_observation=entry.observed)
