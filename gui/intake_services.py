"""Intake orchestration over the durable managed-image registry."""
from __future__ import annotations
from copy import deepcopy
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import stat
import threading
import time
from typing import Callable, Iterable
from uuid import uuid4
from PIL import Image

from project_services import INVALID_NAME_CHARACTERS, RESERVED_BASE_NAMES, windows_path_key
from image_models import ImageManifest as IntakeManifest, ManagedImage, ManifestError, MappingError, utc_now_iso
from image_store import ImageStore as IntakeStore
from image_paths import safe_path, JPEG_SUFFIXES
from image_naming import capacity, occupied_names, available_capacity, allocate_from_names
from image_copy import CopyCancelled, SourceReadError
from image_tracking import ready_state, import_one, new_batch, move_image, change_class
from image_reconciliation import rebuild

INTAKE_FOLDER = 'intake'
UNSORTED_FOLDER = 'unsorted'
SORTED_FOLDER = 'sorted'
MANIFEST_SCHEMA_VERSION = 2

class IntakeError(RuntimeError): pass
class IntakeValidationError(ValueError): pass
class ImportSystemError(IntakeError): pass
class StaleQueueItemError(ManifestError): pass

@dataclass(frozen=True)
class ImportCandidate:
    source_path: Path
    source_relative_path: str
    size: int
    preview_name: str
    collision_renamed: bool = False

@dataclass
class DiscoveryResult:
    source: Path
    destination: Path
    valid: list[ImportCandidate] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    hidden_or_system_skipped: int = 0
    cancelled: bool = False
    available_sequences: int = 0

    @property
    def total_bytes(self): return sum(item.size for item in self.valid)
    @property
    def collision_count(self): return sum(item.collision_renamed for item in self.valid)

@dataclass
class ImportResult:
    valid_discovered: int
    copied: int = 0
    invalid: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    renamed_count: int = 0
    bytes_copied: int = 0
    destination: str = ''
    cancelled: bool = False
    systemic_error: str | None = None

@dataclass(frozen=True)
class ClassificationRecord:
    item: ManagedImage
    moved_path: Path
    original_unsorted_name: str
    class_name: str
    moved_relative_path: str
    renamed: bool = False

@dataclass(frozen=True)
class ReviewClass:
    name: str
    direct_jpegs: int
    path: Path
    nested_folder_count: int
    unregistered: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)

@dataclass(frozen=True)
class ReviewResult:
    classes: list[ReviewClass]
    @property
    def total_jpegs(self): return sum(item.direct_jpegs for item in self.classes)
    @property
    def nested_folder_count(self): return sum(item.nested_folder_count for item in self.classes)
    @property
    def unregistered(self): return [path for item in self.classes for path in item.unregistered]
    @property
    def invalid(self): return [path for item in self.classes for path in item.invalid]

ProgressCallback = Callable[[int, int, int, int], None]

def ensure_intake_structure(project_folder):
    root = project_folder.absolute()
    if not root.is_dir():
        raise FileNotFoundError(f'Project folder is unavailable: {root}')
    unsorted = safe_path(root, 'intake/unsorted')
    sorted_folder = safe_path(root, 'intake/sorted')
    unsorted.mkdir(parents=True, exist_ok=True)
    sorted_folder.mkdir(parents=True, exist_ok=True)
    return unsorted, sorted_folder

def validate_class_name(name: str, sorted_folder: Path, exclude_name: str | None = None) -> str:
    if not name:
        raise IntakeValidationError("Enter a class name.")
    if len(name) > 25:
        raise IntakeValidationError("Class names must be 25 characters or fewer.")
    if name != name.strip():
        raise IntakeValidationError("Class names cannot begin or end with spaces.")
    if name.endswith("."):
        raise IntakeValidationError("Class names cannot end with a period.")
    invalid = sorted(character for character in set(name) if character in INVALID_NAME_CHARACTERS)
    if invalid:
        raise IntakeValidationError("Class names cannot contain these characters: " + " ".join(invalid))
    if any(ord(character) < 32 for character in name):
        raise IntakeValidationError("Class names cannot contain control characters.")
    if name.split(".", 1)[0].upper() in RESERVED_BASE_NAMES:
        raise IntakeValidationError(f"'{name}' is a reserved Windows folder name.")
    folded = name.casefold()
    excluded = exclude_name.casefold() if exclude_name else None
    if any(entry.name.casefold() == folded and entry.name.casefold() != excluded for entry in sorted_folder.iterdir()):
        raise IntakeValidationError("A file or folder with this class name already exists.")
    return name


def discover_classes(sorted_folder: Path) -> list[str]:
    return sorted(
        (item.name for item in sorted_folder.iterdir() if item.is_dir() and not _is_reparse(item)),
        key=str.casefold,
    )


def create_class(sorted_folder: Path, name: str) -> Path:
    valid = validate_class_name(name, sorted_folder)
    target = sorted_folder / valid
    # Validate again immediately before changing the filesystem.
    validate_class_name(valid, sorted_folder)
    target.mkdir()
    return target


def rename_class(sorted_folder: Path, old_name: str, new_name: str, store=None) -> Path:
    source = _safe_direct_class(sorted_folder, old_name)
    valid = validate_class_name(new_name, sorted_folder, exclude_name=old_name)
    target = sorted_folder / valid
    if store is not None and valid != old_name:
        change_class(store, sorted_folder.parents[1], old_name, valid)
        return target
    if valid == old_name:
        return source
    if valid.casefold() == old_name.casefold():
        temporary = sorted_folder / f".__ov_class_{uuid4().hex}"
        source.rename(temporary)
        try:
            temporary.rename(target)
        except Exception:
            temporary.rename(source)
            raise
    else:
        source.rename(target)
    return target


def class_contents(class_folder: Path) -> tuple[int, int]:
    direct_jpegs = 0
    total_files = 0
    for root, directories, files in os.walk(class_folder, followlinks=False):
        directories[:] = [name for name in directories if not _is_reparse(Path(root) / name)]
        total_files += len(files)
        if Path(root) == class_folder:
            direct_jpegs += sum(1 for name in files if Path(name).suffix.casefold() in JPEG_SUFFIXES)
    return direct_jpegs, total_files


def recycle_class(sorted_folder: Path, class_name: str, store=None) -> None:
    target = _safe_direct_class(sorted_folder, class_name)
    try:
        from send2trash import send2trash
    except ImportError as error:
        raise IntakeError("Send2Trash is required to use the Windows Recycle Bin.") from error
    if store is not None:
        change_class(store, sorted_folder.parents[1], class_name, recycle=send2trash)
        return
    send2trash(str(target))
    if target.exists():
        raise IntakeError(f"The class folder still exists after recycling:\n{target}")


def _safe_direct_class(sorted_folder: Path, class_name: str) -> Path:
    root = sorted_folder.resolve()
    target = (root / class_name).resolve()
    if target.parent != root or windows_path_key(target) == windows_path_key(root):
        raise IntakeError("The class folder target is unsafe.")
    if not target.is_dir() or _is_reparse(target):
        raise FileNotFoundError(f"The class folder is missing or inaccessible:\n{target}")
    return target


def _is_reparse(path: Path, entry: os.DirEntry[str] | None = None) -> bool:
    if (entry is not None and entry.is_symlink()) or path.is_symlink():
        return True
    try:
        info = entry.stat(follow_symlinks=False) if entry else path.stat(follow_symlinks=False)
        return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return True


def _is_hidden_or_system(path: Path, entry: os.DirEntry[str] | None = None) -> bool:
    if path.name.startswith("."):
        return True
    try:
        info = entry.stat(follow_symlinks=False) if entry else path.stat(follow_symlinks=False)
        attributes = getattr(info, "st_file_attributes", 0)
        return bool(attributes & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM))
    except (AttributeError, OSError):
        return False


def verify_jpeg(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            if image.format != "JPEG":
                return False
            image.verify()
        return True
    except (OSError, ValueError, SyntaxError):
        return False


def available_name(folder: Path, filename: str, reserved: Iterable[str] = ()) -> str:
    occupied = {item.name.casefold() for item in folder.iterdir()}
    occupied.update(name.casefold() for name in reserved)
    candidate = filename
    if candidate.casefold() not in occupied:
        return candidate
    path = Path(filename)
    number = 1
    while True:
        candidate = f"{path.stem}_{number}{path.suffix}"
        if candidate.casefold() not in occupied:
            return candidate
        number += 1


def require_destination_space(destination: Path, required_bytes: int) -> int:
    """Return available bytes or raise with the approved required/available detail."""

    available = shutil.disk_usage(destination).free
    if available < required_bytes:
        raise IntakeValidationError(
            "Destination space is insufficient. "
            f"Required: {required_bytes:,} bytes. Available: {available:,} bytes."
        )
    return available


def discover_source(
    source: Path,
    destination: Path,
    cancel: threading.Event | None = None,
    progress: Callable[[int], None] | None = None,
    store: IntakeStore | None = None,
) -> DiscoveryResult:
    source = source.expanduser().resolve()
    destination = destination.resolve()
    if not source.is_dir():
        raise IntakeValidationError(f"The selected source folder does not exist:\n{source}")
    project_root = destination.parents[1]
    if source == project_root or source in project_root.parents or project_root in source.parents:
        raise IntakeValidationError("The source folder must be external to the destination project and cannot contain it.")
    if os.name == "nt":
        if str(source).startswith("\\\\"):
            raise IntakeValidationError("Select a local Windows folder. UNC folders are not supported.")
        try:
            import ctypes

            drive_type = ctypes.windll.kernel32.GetDriveTypeW(source.anchor)  # type: ignore[attr-defined]
            if drive_type != 3:  # DRIVE_FIXED
                raise IntakeValidationError("Select a folder on a fixed local Windows drive.")
        except AttributeError:
            pass
    result = DiscoveryResult(source=source, destination=destination)
    raw_candidates: list[tuple[Path, str]] = []
    pending = [source]
    examined = 0
    while pending:
        if cancel and cancel.is_set():
            result.cancelled = True
            return result
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if cancel and cancel.is_set():
                        result.cancelled = True
                        return result
                    examined += 1
                    path = Path(entry.path)
                    if _is_hidden_or_system(path, entry):
                        result.hidden_or_system_skipped += 1
                    elif _is_reparse(path, entry):
                        result.hidden_or_system_skipped += 1
                    elif entry.is_dir(follow_symlinks=False):
                        pending.append(path)
                    elif entry.is_file(follow_symlinks=False) and path.suffix.casefold() in JPEG_SUFFIXES:
                        raw_candidates.append((path, str(path.relative_to(source))))
                    if progress and examined % 25 == 0:
                        progress(examined)
        except OSError as error:
            relative = str(folder.relative_to(source)) if folder != source else "."
            result.invalid.append(f"{relative}: {error}")

    preview = store.load_manifest() if store else IntakeManifest("preview")
    preview_names = occupied_names(project_root, cancel)
    result.available_sequences = available_capacity(preview_names, preview.next_filename_sequence)
    for path, relative in sorted(raw_candidates, key=lambda item: item[1].casefold()):
        if cancel and cancel.is_set():
            result.cancelled = True
            return result
        if not verify_jpeg(path):
            result.invalid.append(relative)
            continue
        try:
            size = path.stat().st_size
        except OSError:
            result.invalid.append(relative)
            continue
        try:
            final_name = allocate_from_names(preview_names, preview)
        except ValueError:
            final_name = "Namespace exhausted"
        result.valid.append(
            ImportCandidate(path, relative, size, final_name, final_name != path.name)
        )
    if progress:
        progress(examined)
    return result


def copy_discovery(discovery, store, manifest, cancel=None, progress=None):
    result = ImportResult(len(discovery.valid), invalid=list(discovery.invalid), destination=str(discovery.destination))
    root = discovery.destination.parents[1]
    with store.operation_lock:
        try:
            state = ready_state(store, root)
            if capacity(root, state.next_filename_sequence, cancel) < len(discovery.valid):
                raise IntakeValidationError('Not enough sequence filenames remain for this batch. Project filename namespace is exhausted.')
            require_destination_space(discovery.destination, discovery.total_bytes)
            batch = new_batch(discovery.source, len(discovery.valid), len(discovery.invalid))
            state.batches.append(batch)
            store.save_manifest(state)
            last_progress = 0.0
            for index, candidate in enumerate(discovery.valid):
                if cancel and cancel.is_set():
                    result.cancelled = True
                    break
                def report_bytes(current):
                    nonlocal last_progress
                    if progress and (time.monotonic() - last_progress >= 0.2 or current == candidate.size):
                        progress(index, len(discovery.valid), result.bytes_copied + current, discovery.total_bytes)
                        last_progress = time.monotonic()
                try:
                    image = import_one(store, root, candidate.source_path, candidate.source_relative_path,
                                       candidate.size, batch['batch_id'], cancel, report_bytes)
                except CopyCancelled:
                    result.cancelled = True
                    break
                except SourceReadError as error:
                    result.failed.append(f'{candidate.source_relative_path}: {error}')
                    failed_state = store.load_manifest()
                    next(b for b in failed_state.batches if b['batch_id'] == batch['batch_id'])['failed'] += 1
                    store.save_manifest(failed_state)
                    continue
                result.copied += 1
                result.bytes_copied += image.encoded_size_bytes
                result.renamed_count += int(image.current_name != candidate.source_path.name)
                if progress:
                    progress(index + 1, len(discovery.valid), result.bytes_copied, discovery.total_bytes)
            state = store.load_manifest()
            live_batch = next(b for b in state.batches if b['batch_id'] == batch['batch_id'])
            live_batch.update(failed=len(result.failed), status='cancelled' if result.cancelled else 'complete')
            store.save_manifest(state)
            manifest.sync(state)
        except InterruptedError:
            result.cancelled = True
        except (OSError, ValueError, ManifestError) as error:
            result.systemic_error = str(error)
            # Keep in-memory state consistent, without automatically resolving an
            # operation whose outcome was not included in the displayed counts.
            try:
                state = store.load_manifest()
                manifest.sync(state)
                if 'batch' in locals():
                    live_batch = next((b for b in state.batches if b['batch_id'] == batch['batch_id']), None)
                    if live_batch:
                        result.copied, result.bytes_copied, result.renamed_count = live_batch['copied'], live_batch['bytes'], live_batch['renamed']
            except ManifestError:
                pass
    return result


def active_queue(manifest, unsorted):
    root = unsorted.parents[1]
    folder = safe_path(root, 'intake/unsorted')
    present = {p.name.casefold() for p in folder.iterdir() if not _is_reparse(p) and p.is_file()}
    return [image for image in manifest.items if image.current_name.casefold() in present]


def repair_manifest(store, unsorted, cancel=None, progress=None):
    return rebuild(store, unsorted.parents[1], cancel, progress)


def review_dataset(sorted_folder, mappings, manifest=None):
    classes = discover_classes(sorted_folder)
    mapped_order = [mappings[k] for k in '0123456789' if mappings.get(k) in classes]
    ordered = mapped_order + [name for name in classes if name.casefold() not in {v.casefold() for v in mapped_order}]
    known = {image.current_relative_path.casefold() for image in manifest.images} if manifest else set()
    root = sorted_folder.parents[1]
    results = []
    for name in ordered:
        folder = _safe_direct_class(sorted_folder, name)
        managed, nested, unknown, invalid = 0, 0, [], []
        for path in folder.iterdir():
            if _is_reparse(path):
                continue
            if path.is_dir():
                nested += 1
            elif path.suffix.casefold() in JPEG_SUFFIXES:
                relative = path.relative_to(root).as_posix()
                if relative.casefold() in known:
                    managed += 1
                elif verify_jpeg(path):
                    unknown.append(relative)
                else:
                    invalid.append(relative)
        results.append(ReviewClass(name, managed, folder, nested, unknown, invalid))
    return ReviewResult(results)


def _latest_item(manifest, requested):
    live = manifest.by_id().get(requested.image_id)
    if not live or live.current_relative_path != requested.current_relative_path or live.image_id not in manifest.queue:
        raise StaleQueueItemError('This queued image has already changed. Reload Intake.')
    return live


def skip_item(store, manifest, item):
    with store.operation_lock:
        latest = store.load_manifest()
        if latest.pending_operation:
            raise ManifestError('Recover the interrupted operation before changing the queue.')
        live = _latest_item(latest, item)
        latest.queue.remove(live.image_id)
        latest.queue.append(live.image_id)
        store.save_manifest(latest)
        manifest.sync(latest)


def classify_item(store, manifest, unsorted, sorted_folder, item, class_name):
    root = unsorted.parents[1]
    _safe_direct_class(sorted_folder, class_name)
    with store.operation_lock:
        latest = ready_state(store, root)
        live = deepcopy(_latest_item(latest, item))
        result, renamed = move_image(store, root, live.image_id, live.current_relative_path, f'intake/sorted/{class_name}')
        manifest.sync(result)
        moved = result.by_id()[live.image_id]
        return ClassificationRecord(live, root / moved.current_relative_path, live.current_name, class_name, moved.current_relative_path, renamed)


def undo_classification(store, manifest, unsorted, record):
    root = unsorted.parents[1]
    result, renamed = move_image(store, root, record.item.image_id, record.moved_relative_path, 'intake/unsorted', queue_front=True)
    manifest.sync(result)
    image = result.by_id()[record.item.image_id]
    return image, renamed


def image_details(image):
    from datetime import datetime
    imported = datetime.fromisoformat(image.imported_at).astimezone().strftime('%c %Z')
    unknown = 'Unknown (recovered)'
    return [
        ('Current filename', image.current_name), ('Assigned filename', image.assigned_filename or unknown),
        ('UUID', image.image_id), ('SHA-256 (encoded file bytes)', image.sha256),
        ('Project-relative path', image.current_relative_path),
        ('Original source filename', image.original_source_filename or unknown),
        ('Original source-relative path', image.source_relative_path or unknown),
        ('Batch', image.batch_id), ('Imported / recovery time', imported),
        ('Encoded size', f'{image.encoded_size_bytes:,} bytes'),
        ('Dimensions', f'{image.width} x {image.height}' if image.width and image.height else 'Unavailable'),
        ('Provenance', image.provenance_status),
    ]
