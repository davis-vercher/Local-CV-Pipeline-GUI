"""Journaled identity-preserving project operations, independent of Tkinter."""
from __future__ import annotations
from copy import deepcopy
from dataclasses import asdict, replace
import os
from pathlib import Path
from uuid import uuid4

from image_models import ImageManifest, ManagedImage, ManifestError, utc_now_iso
from image_paths import safe_path, lifecycle, move_exclusive, is_reparse, inventory
from image_naming import allocate, occupied_names
from image_copy import copy_and_hash, fingerprint, CopyCancelled, SourceReadError


def new_batch(source_root, count, invalid=0, recovered=False):
    return dict(batch_id=str(uuid4()), timestamp=utc_now_iso(), source_root=str(source_root) if source_root else None,
                candidates=count, copied=0, bytes=0, failed=0, invalid=invalid, renamed=0,
                status='recovered' if recovered else 'running')


def update_totals(root, state):
    # One safe traversal instead of re-statting every ancestor for every image.
    present = {path.relative_to(root).as_posix().casefold() for path, directory, linked in inventory(root)
               if not directory and not linked}
    state.statistics['managed_total'] = sum(i.current_relative_path.casefold() in present for i in state.images)


def ready_state(store, root):
    state = store.load_manifest()
    if state.pending_operation:
        state = recover(store, root)
    from annotation_operations import guard
    guard(store)
    return state


def open_tracking(store, root):
    """Only initialize absent tracking when the existing project is demonstrably empty."""
    with store.operation_lock:
        if not store.manifest_path.exists() and not store.backup_path.exists():
            from image_paths import inventory
            if any(path.suffix.casefold() in ('.jpg', '.jpeg') for path, directory, linked in inventory(root) if not directory):
                raise ManifestError('This existing project has images but no tracking records. Rebuild Tracking Records explicitly or import into a new project.')
            store.initialize()
        from annotation_operations import recover_class_operation
        recover_class_operation(store, root)
        return ready_state(store, root)


def _finish_import(store, root, state):
    pending = state.pending_operation
    record = ManagedImage(**pending['record'])
    if record.image_id not in state.by_id():
        state.images.append(record)
        state.queue.append(record.image_id)
        batch = next(b for b in state.batches if b['batch_id'] == record.batch_id)
        batch['copied'] += 1
        batch['bytes'] += record.encoded_size_bytes
        batch['renamed'] += int(record.current_name != record.original_source_filename)
        state.statistics['managed_total'] += 1
    state.pending_operation = None
    store.save_manifest(state)
    return record


def import_one(store, root, source, source_relative, expected_size, batch_id, cancel=None, progress=None):
    with store.operation_lock:
        state = ready_state(store, root)
        source = source.absolute()
        try:
            if any(is_reparse(path) for path in (source, *source.parents)):
                raise SourceReadError('Source paths through filesystem links are not supported.')
        except OSError as error:
            raise SourceReadError(str(error)) from error
        if root.resolve() == source.resolve() or root.resolve() in source.resolve().parents:
            raise ValueError('Select a source outside the destination project.')
        operation_id = str(uuid4())
        name = allocate(root, state, cancel)
        pending = dict(type='import', operation_id=operation_id, phase='reserved', batch_id=batch_id,
                       temporary=f'intake/unsorted/.__ov_import_{operation_id}.tmp',
                       target=f'intake/unsorted/{name}', original_source_filename=source.name,
                       source_relative_path=source_relative, imported_at=utc_now_iso())
        state.pending_operation = pending
        store.save_manifest(state)
        temporary = safe_path(root, pending['temporary'])
        try:
            digest, size, dimensions = copy_and_hash(source, temporary, expected_size, cancel, progress)
            pending.update(phase='ready', sha256=digest, encoded_size_bytes=size, width=dimensions[0], height=dimensions[1])
            store.save_manifest(state)
            # Re-inventory the entire tree immediately before finalization.
            while Path(pending['target']).name.casefold() in occupied_names(root, cancel):
                name = allocate(root, state, cancel)
                pending['target'] = f'intake/unsorted/{name}'
                store.save_manifest(state)
            if cancel and cancel.is_set():
                raise CopyCancelled('Import cancelled.')
            move_exclusive(temporary, safe_path(root, pending['target']))
            # UUIDs are allocated only after a complete final file exists.
            record = ManagedImage(str(uuid4()), digest, name, pending['target'], 'unsorted', source.name,
                                  source_relative, batch_id, pending['imported_at'], size, *dimensions)
            pending.update(phase='identified', record=asdict(record))
            store.save_manifest(state)
            return _finish_import(store, root, state)
        except (CopyCancelled, SourceReadError):
            temporary.unlink(missing_ok=True)
            state.pending_operation = None
            store.save_manifest(state)
            raise
        # Destination/save errors deliberately retain intent. Next entry recovers it.


def recover(store, root):
    with store.operation_lock:
        state = store.load_manifest()
        p = state.pending_operation
        if not p:
            return state
        if p['type'] == 'import':
            temporary = safe_path(root, p['temporary'])
            target = safe_path(root, p['target'])
            if p['phase'] == 'reserved':
                temporary.unlink(missing_ok=True)
                if target.exists():
                    raise ManifestError(f'Import ownership is uncertain; preserve this file and inspect it: {target}')
                state.pending_operation = None
            elif temporary.exists():
                if target.exists():
                    raise ManifestError(f'Both staged and final import paths exist; recovery needs review: {target}')
                if temporary.stat().st_size != p['encoded_size_bytes'] or fingerprint(temporary) != p['sha256']:
                    raise ManifestError(f'Import staging file does not match its recovery record: {temporary}')
                move_exclusive(temporary, target)
            elif not target.is_file():
                raise ManifestError(f'Completed import is missing: {target}')
            if state.pending_operation:
                if target.stat().st_size != p['encoded_size_bytes'] or fingerprint(target) != p['sha256']:
                    raise ManifestError(f'Import file differs from its recovery record: {target}')
                if not p.get('record'):
                    p['record'] = asdict(ManagedImage(str(uuid4()), p['sha256'], target.name, p['target'], 'unsorted',
                        p['original_source_filename'], p['source_relative_path'], p['batch_id'], p['imported_at'],
                        p['encoded_size_bytes'], p['width'], p['height']))
                    p['phase'] = 'identified'
                    store.save_manifest(state)
                _finish_import(store, root, state)
                state = store.load_manifest()
        else:
            source = safe_path(root, p['source'])
            target = safe_path(root, p['target']) if p.get('target') else None
            temporary = safe_path(root, p['temporary']) if p.get('temporary') else None
            if temporary and temporary.exists():
                if source.exists() or (target and target.exists()):
                    raise ManifestError('Ambiguous interrupted class rename. Preserve all paths and resolve recovery first.')
                move_exclusive(temporary, source)  # exact rollback of case-only rename
            if p['type'] == 'recycle':
                use_after = not source.exists()
            elif source.exists() and target and target.exists() and str(source).casefold() != str(target).casefold():
                raise ManifestError('Both paths exist for an interrupted move. Recovery cannot choose an image safely.')
            elif source.exists() and (not target or not target.exists()):
                use_after = False
            elif target and target.exists():
                # Case-only paths can refer to the same file on Windows.
                use_after = target.name in {v.name for v in target.parent.iterdir()}
            else:
                raise ManifestError('Neither expected path exists for an interrupted move. Restore the file before recovery.')
            chosen = target if use_after and target else source
            if chosen.exists() and p.get('file_identity'):
                info = chosen.stat()
                if [info.st_dev, info.st_ino] != p['file_identity']:
                    raise ManifestError('The recovery path now belongs to a different filesystem object. Preserve it and restore the original before recovery.')
            snapshot = p['after'] if use_after else p['before']
            saved = ImageManifest.from_dict(snapshot, state.project_id)
            if p.get('delta'):
                restored = deepcopy(state)
                restored.pending_operation = None
                affected = {i['image_id'] for key in ('before', 'after') for i in p[key]['images']}
                replacements = saved.by_id()
                restored.images = [replacements.get(i.image_id, i) for i in restored.images
                                   if i.image_id not in affected or i.image_id in replacements]
                existing = {i.image_id for i in restored.images}
                restored.images.extend(i for i in saved.images if i.image_id not in existing)
                restored.queue = p['queue_after' if use_after else 'queue_before']
                restored.statistics = deepcopy(saved.statistics)
            else:
                restored = saved
            restored.next_filename_sequence = max(restored.next_filename_sequence, state.next_filename_sequence)
            mapping_key = 'mappings_after' if use_after else 'mappings_before'
            if mapping_key in p:
                store.save_mappings(p[mapping_key])
            state = restored
        for batch in state.batches:
            if batch['status'] == 'running':
                batch['status'] = 'interrupted'
        update_totals(root, state)
        store.save_manifest(state)
        store.recovery_notice = 'Interrupted project operation was recovered. Completed image identities were preserved.'
        return state


def _journal_operation(store, root, before, after, kind, source, target=None, temporary=None, mappings=None, action=None, operation_id=None):
    after.next_filename_sequence = max(after.next_filename_sequence, before.next_filename_sequence)
    before_by_id, after_by_id = before.by_id(), after.by_id()
    affected = {key for key in before_by_id.keys() | after_by_id.keys() if before_by_id.get(key) != after_by_id.get(key)}
    def snapshot(state):
        return replace(state, images=[i for i in state.images if i.image_id in affected],
                       queue=[key for key in state.queue if key in affected], pending_operation=None).to_dict()
    pending = dict(type=kind, operation_id=operation_id or str(uuid4()), phase='prepared', source=source, target=target,
                   temporary=temporary, before=snapshot(before), after=snapshot(after), delta=True,
                   queue_before=list(before.queue), queue_after=list(after.queue))
    info = safe_path(root, source).stat()
    pending['file_identity'] = [info.st_dev, info.st_ino]
    if mappings:
        pending.update(mappings_before=mappings[0], mappings_after=mappings[1])
    journal = deepcopy(before)
    journal.next_filename_sequence = after.next_filename_sequence
    journal.pending_operation = pending
    store.save_manifest(journal)
    try:
        action()
        if mappings:
            store.save_mappings(mappings[1])
        # A verified move/rename changes location, not the known-present count.
        # Full presence reconciliation belongs to explicit Refresh.
        if kind == 'recycle':
            update_totals(root, after)
        store.save_manifest(after)
    except Exception:
        # Reversible operations attempt exact rollback; a failed rollback leaves
        # the saved intent for deterministic next-entry recovery.
        try:
            if kind != 'recycle':
                src = safe_path(root, source)
                dst = safe_path(root, target)
                tmp = safe_path(root, temporary) if temporary else None
                def verify_identity(path):
                    info = path.stat()
                    if [info.st_dev, info.st_ino] != pending['file_identity']:
                        raise ManifestError('Rollback path belongs to a different file. Recovery is required; no unrelated file was moved.')
                if src.exists():
                    verify_identity(src)
                if tmp and tmp.exists() and not src.exists():
                    verify_identity(tmp)
                    move_exclusive(tmp, src)
                elif dst.exists() and (not src.exists() or str(src).casefold() == str(dst).casefold()):
                    verify_identity(dst)
                    if temporary and str(src).casefold() == str(dst).casefold():
                        move_exclusive(dst, tmp)
                        move_exclusive(tmp, src)
                    else:
                        move_exclusive(dst, src)
                if mappings:
                    store.save_mappings(mappings[0])
                before.next_filename_sequence = after.next_filename_sequence
                store.save_manifest(before)
        except Exception:
            # Preserve intent even when the final manifest replacement succeeded
            # but its backup write failed before rollback began.
            try:
                store.save_manifest(journal)
            except Exception:
                pass
        raise
    return after


def _assert_observation(path, expected):
    if expected is not None:
        info = path.stat()
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != expected:
            raise ManifestError('The selected file changed before the operation. Refresh the gallery.')


def move_image(store, root, image_id, expected_path, destination_folder, queue_front=False,
               expected_observation=None, expected_destination_identity=None):
    with store.operation_lock:
        state = ready_state(store, root)
        image = state.by_id().get(image_id)
        if not image or image.current_relative_path != expected_path:
            raise ManifestError('This image changed since the action was prepared. Reload Intake.')
        source = safe_path(root, expected_path)
        if not source.is_file():
            raise ManifestError(f'The tracked file is missing: {source}')
        folder = safe_path(root, destination_folder)
        if not folder.is_dir():
            raise ManifestError(f'Destination class is unavailable: {folder}')
        after = deepcopy(state)
        renamed = any(path.name.casefold() == source.name.casefold() for path in folder.iterdir())
        name = allocate(root, after) if renamed else source.name
        target = f'{destination_folder}/{name}'
        moved = after.by_id()[image_id]
        moved.current_relative_path = target
        moved.lifecycle_state = lifecycle(target)
        after.queue = [key for key in after.queue if key != image_id]
        if moved.lifecycle_state == 'unsorted':
            after.queue.insert(0 if queue_front else len(after.queue), image_id)
        def action():
            current_source = safe_path(root, expected_path)
            _assert_observation(current_source, expected_observation)
            target_path = safe_path(root, target)
            if expected_destination_identity:
                info = target_path.parent.stat()
                if (info.st_dev, info.st_ino) != tuple(expected_destination_identity):
                    raise ManifestError('The destination class changed before moving. Refresh the gallery.')
            move_exclusive(current_source, target_path)
        result = _journal_operation(store, root, state, after, 'move', expected_path, target, action=action)
        return result, renamed


def change_class(store, root, old_name, new_name=None, recycle=None):
    from annotation_operations import coordinate_class, current_owner
    if not current_owner(store):
        return coordinate_class(store,root,old_name,new_name,
                                lambda operation_id: _change_class(store,root,old_name,new_name,recycle,operation_id))
    return _change_class(store,root,old_name,new_name,recycle,current_owner(store))


def _change_class(store, root, old_name, new_name=None, recycle=None, operation_id=None):
    with store.operation_lock:
        before = ready_state(store, root)
        after = deepcopy(before)
        source = f'intake/sorted/{old_name}'
        src = safe_path(root, source)
        mappings_before = store.load_mappings()
        mappings_after = dict(mappings_before)
        prefix = source.casefold() + '/'
        affected = [i for i in after.images if i.current_relative_path.casefold().startswith(prefix)]
        for key in ('unregistered_paths', 'invalid_paths'):
            paths = after.statistics[key]
            if new_name is None:
                after.statistics[key] = [path for path in paths if not path.casefold().startswith(prefix)]
            else:
                after.statistics[key] = [f'intake/sorted/{new_name}' + path[len(source):]
                                         if path.casefold().startswith(prefix) else path for path in paths]
        after.statistics['unregistered_count'] = len(after.statistics['unregistered_paths'])
        if new_name is None:
            affected_ids = {i.image_id for i in affected}
            after.images = [i for i in after.images if i.image_id not in affected_ids]
            after.queue = [key for key in after.queue if key not in affected_ids]
            mappings_after = {k: v for k, v in mappings_after.items() if v.casefold() != old_name.casefold()}
            def action():
                recycle(str(src))
                if src.exists():
                    raise OSError('The class still exists after recycling.')
            return _journal_operation(store, root, before, after, 'recycle', source,
                                      mappings=(mappings_before, mappings_after), action=action, operation_id=operation_id)
        target = f'intake/sorted/{new_name}'
        temporary = f'intake/sorted/.__ov_class_{uuid4().hex}'
        for image in affected:
            image.current_relative_path = target + image.current_relative_path[len(source):]
            image.lifecycle_state = lifecycle(image.current_relative_path)
        mappings_after = {k: new_name if v.casefold() == old_name.casefold() else v for k, v in mappings_after.items()}
        def action():
            if old_name.casefold() == new_name.casefold():
                move_exclusive(src, safe_path(root, temporary))
                move_exclusive(safe_path(root, temporary), safe_path(root, target))
            else:
                move_exclusive(src, safe_path(root, target))
        return _journal_operation(store, root, before, after, 'rename', source, target, temporary,
                                  (mappings_before, mappings_after), action, operation_id=operation_id)


def recycle_image(store, root, image_id, expected_path, recycle, expected_observation=None):
    """Journal recycling of exactly one managed file; caller confirms with the user."""
    with store.operation_lock:
        before = ready_state(store, root)
        image = before.by_id().get(image_id)
        if not image or image.current_relative_path != expected_path:
            raise ManifestError('The selected image changed. Refresh the gallery before recycling.')
        source = safe_path(root, expected_path)
        if not source.is_file():
            raise ManifestError(f'The selected image is missing: {source}')
        after = deepcopy(before)
        after.images = [i for i in after.images if i.image_id != image_id]
        after.queue = [key for key in after.queue if key != image_id]
        def action():
            _assert_observation(safe_path(root, expected_path), expected_observation)
            recycle(str(source))
            if source.exists():
                raise OSError('The image still exists after recycling.')
        return _journal_operation(store, root, before, after, 'recycle', expected_path, action=action)
