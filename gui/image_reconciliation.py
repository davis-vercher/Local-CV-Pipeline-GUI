"""Staged, same-project reconciliation and explicit destructive rebuild."""
from __future__ import annotations
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
import time
from uuid import uuid4

from image_models import ImageManifest, ManagedImage, ManifestError, UnsupportedManifest, utc_now_iso
from image_paths import inventory, safe_path, lifecycle, JPEG_SUFFIXES, STANDARD_NAME, MAX_SEQUENCE
from image_copy import jpeg_info, fingerprint, check_cancel
from image_tracking import ready_state, new_batch, update_totals
from image_store import atomic_json_write


@dataclass
class ReconciliationResult:
    project_id: str
    total_images: int = 0
    unregistered_count: int = 0
    reconciled: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unregistered: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    cancelled: bool = False
    committed: bool = False
    revision: int = 0
    latest_modified: str = field(default_factory=utc_now_iso)
    missing: bool = False

    def details(self):
        reconnected = 'Reconnected' if self.committed else 'Staged reconnections (not applied)'
        removed = 'Removed records' if self.committed else 'Staged removals (not applied)'
        sections = [(reconnected, self.reconciled), (removed, self.removed),
                    ('Unregistered JPEGs', self.unregistered), ('Invalid JPEGs', self.invalid),
                    ('Ambiguous matches', self.ambiguous), ('Warnings', self.warnings)]
        return '\n\n'.join(title + '\n' + '\n'.join(paths) for title, paths in sections if paths) + (f'\nError: {self.error}' if self.error else '')


def observations(path):
    info = path.stat()
    return info.st_size, info.st_mtime_ns


def reconcile(store, root, cancel=None, progress=None):
    result = ReconciliationResult(store.project_id)
    try:
        with store.operation_lock:
            state = ready_state(store, root)
            staged = deepcopy(state)
            # One link-safe inventory for all records. Inspect directories once,
            # rather than rechecking root ancestry for each of 10000 images.
            observed = {}
            entries_by_key = {}
            candidates = []
            latest_progress = 0.0
            def report(count):
                nonlocal latest_progress
                if progress and time.monotonic() - latest_progress >= 0.2:
                    progress(f'{count:,} filesystem entries examined')
                    latest_progress = time.monotonic()
            for path, directory, linked in inventory(root, cancel, report):
                relative = path.relative_to(root).as_posix()
                if linked:
                    result.warnings.append(f'Unsafe link skipped: {relative}')
                    continue
                if not directory:
                    observed[relative] = observations(path)
                    entries_by_key[relative.casefold()] = relative
            confirmed, missing = [], []
            for image in state.images:
                check_cancel(cancel)
                actual = entries_by_key.get(image.current_relative_path.casefold())
                if actual is None:
                    missing.append(image)
                else:
                    confirmed.append(image)
            known = {i.current_relative_path.casefold() for i in confirmed}
            for relative, stamp in observed.items():
                if Path(relative).suffix.casefold() not in JPEG_SUFFIXES or relative.casefold() in known:
                    continue
                path = root / relative
                dimensions = jpeg_info(path)
                if dimensions is None:
                    result.invalid.append(relative)
                else:
                    candidates.append((relative, stamp[0]))
            by_size = {i.encoded_size_bytes for i in missing}
            missing_groups, candidate_groups = defaultdict(list), defaultdict(list)
            for image in missing:
                missing_groups[(image.encoded_size_bytes, image.sha256)].append(image)
            for relative, size in candidates:
                check_cancel(cancel)
                if size in by_size:
                    digest = fingerprint(safe_path(root, relative), cancel,
                        (lambda n, r=relative: progress(f'Hashing {r}: {n:,} bytes')) if progress else None)
                    candidate_groups[(size, digest)].append(relative)
            adopted, removed_ids = set(), set()
            by_id = staged.by_id()
            for key, images in missing_groups.items():
                paths = candidate_groups[key]
                if len(images) == 1 and len(paths) == 1:
                    image = by_id[images[0].image_id]
                    old = image.current_relative_path
                    image.current_relative_path = paths[0]
                    image.lifecycle_state = lifecycle(paths[0])
                    adopted.add(paths[0])
                    result.reconciled.append(f'{old} -> {paths[0]} ({image.image_id})')
                elif paths:
                    result.ambiguous.append('Records: ' + ', '.join(f'{i.image_id} [{i.current_relative_path}]' for i in images) + '; candidates: ' + ', '.join(paths))
                else:
                    removed_ids.update(i.image_id for i in images)
                    result.removed.extend(f'{i.current_relative_path} ({i.image_id})' for i in images)
            staged.images = [i for i in staged.images if i.image_id not in removed_ids]
            unsorted = {i.image_id for i in staged.images if i.lifecycle_state == 'unsorted'}
            staged.queue = [key for key in staged.queue if key in unsorted]
            queued = set(staged.queue)
            staged.queue.extend(i.image_id for i in sorted(staged.images, key=lambda i: i.current_relative_path.casefold()) if i.image_id in unsorted and i.image_id not in queued)
            result.unregistered = sorted((r for r, _ in candidates if r not in adopted), key=str.casefold)
            result.unregistered_count = len(result.unregistered)
            result.total_images = len(confirmed) + len(adopted)
            check_cancel(cancel)
            # Re-inventory safely at the commit boundary; this also catches
            # disappeared/new candidates and newly introduced filesystem links.
            current = {}
            for path, directory, linked in inventory(root, cancel, report):
                if not directory and not linked:
                    current[path.relative_to(root).as_posix()] = observations(path)
            if current != observed:
                raise OSError('Files changed during Refresh. Run Refresh again.')
            staged.last_successful_reconciliation_at = utc_now_iso()
            staged.statistics = dict(managed_total=result.total_images, unregistered_count=result.unregistered_count,
                unregistered_paths=result.unregistered, invalid_paths=result.invalid, ambiguous=result.ambiguous)
            check_cancel(cancel)
            store.commit_reconciliation(state, staged)
            result.committed = True
            result.revision = staged.revision
    except InterruptedError:
        result.cancelled = True
    except (OSError, ValueError, ManifestError) as error:
        result.error = str(error)
    return result


def rebuild(store, root, cancel=None, progress=None):
    """Caller must obtain explicit user confirmation before invoking this function."""
    with store.operation_lock:
        try:
            previous = store.load_manifest()
        except UnsupportedManifest:
            raise  # No schema-v1 migration or downgrade.
        except ManifestError:
            previous = None
        state = ImageManifest(store.project_id)
        batch = new_batch(None, 0, recovered=True)
        state.batches.append(batch)
        omitted = []
        highest = (previous.next_filename_sequence - 1) if previous else 0
        paths = []
        for path, directory, linked in inventory(root, cancel):
            relative = path.relative_to(root).as_posix()
            match = STANDARD_NAME.fullmatch(path.name)
            if match and 1 <= int(match[1]) <= MAX_SEQUENCE:
                highest = max(highest, int(match[1]))
            if not directory and path.suffix.casefold() in JPEG_SUFFIXES:
                if linked or lifecycle(relative) == 'other':
                    omitted.append(relative)
                else:
                    paths.append((relative, path))
        state.next_filename_sequence = min(MAX_SEQUENCE + 1, highest + 1)
        for index, (relative, path) in enumerate(sorted(paths, key=lambda pair: pair[0].casefold())):
            check_cancel(cancel)
            info = jpeg_info(path)
            if info is None:
                omitted.append(f'Invalid JPEG: {relative}')
                batch['invalid'] += 1
                continue
            size, mtime = observations(path)
            digest = fingerprint(path, cancel, (lambda n: progress(f'{index + 1}/{len(paths)}: {n:,} bytes')) if progress else None)
            if observations(path) != (size, mtime):
                raise OSError(f'File changed during rebuild: {relative}')
            assigned = path.name if STANDARD_NAME.fullmatch(path.name) and int(STANDARD_NAME.fullmatch(path.name)[1]) > 0 else None
            image = ManagedImage(str(uuid4()), digest, assigned, relative, lifecycle(relative), None, None,
                                 batch['batch_id'], batch['timestamp'], size, *info, 'recovered')
            state.images.append(image)
            if image.lifecycle_state == 'unsorted':
                state.queue.append(image.image_id)
            batch['copied'] += 1
            batch['bytes'] += size
            if progress:
                progress(f'{index + 1}/{len(paths)} files examined')
        batch['candidates'] = len(paths)
        update_totals(root, state)
        # Omitted locations were deliberately not validated by rebuild. A later
        # explicit Refresh establishes the valid-unregistered count for the tree.
        state.validate()
        check_cancel(cancel)
        # Preserve damaged inputs for diagnosis; atomic publication never trusts them.
        for path in (store.manifest_path, store.backup_path):
            if path.exists():
                archive = path.with_name(f'{path.name}.before-rebuild-{uuid4().hex}')
                atomic_json_write(archive, {'original_text': path.read_text(encoding='utf-8', errors='replace')})
        atomic_json_write(store.manifest_path, state.to_dict())
        atomic_json_write(store.backup_path, state.to_dict())
        return state, omitted
