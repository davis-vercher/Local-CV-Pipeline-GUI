"""Atomic private JSON persistence, validated backup, and writer coordination."""
from __future__ import annotations
import json
import os
from pathlib import Path
import tempfile
import threading
from copy import deepcopy

from app_storage import default_app_data_dir
from image_models import ImageManifest, ManifestError, MappingError, UnsupportedManifest


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate JSON field: {key}')
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_keys)


def atomic_json_write(path: Path, value: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    payload = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class ImageStore:
    _guard = threading.Lock()
    _locks = {}

    def __init__(self, project_id, app_data_dir=None):
        # Validate the private directory component before constructing it.
        ImageManifest(project_id).validate()
        self.project_id = project_id
        self.folder = (app_data_dir or default_app_data_dir()).resolve() / 'intake' / project_id
        self.manifest_path = self.folder / 'manifest.json'
        self.backup_path = self.folder / 'manifest.backup.json'
        self.mapping_path = self.folder / 'mappings.json'
        self.recovery_notice = None
        self._cached_state = None
        self._cached_signature = None
        self._backup_signature = None
        self._mirror_active_signature = None
        self._inspection_index = None
        self._inspection_signatures = None
        with self._guard:
            self.operation_lock = self._locks.setdefault(str(self.folder).casefold(), threading.RLock())

    @staticmethod
    def _signature(path):
        info = path.stat()
        return info.st_mtime_ns, info.st_size, info.st_ino

    def _read(self, path):
        signature = self._signature(path)
        if path == self.manifest_path and signature == self._cached_signature:
            # Never hand out the cached object: callers mutate their own copy.
            return deepcopy(self._cached_state)
        state = ImageManifest.from_dict(read_json(path), self.project_id)
        if path == self.manifest_path:
            self._cached_state = deepcopy(state)
            self._cached_signature = signature
        return state

    def load_manifest(self):
        with self.operation_lock:
            try:
                state = self._read(self.manifest_path)
            except UnsupportedManifest:
                raise  # Never roll back an unsupported/legacy version to a backup.
            except (OSError, ValueError, TypeError, KeyError) as active_error:
                try:
                    backup = self._read(self.backup_path)
                    atomic_json_write(self.manifest_path, backup.to_dict())
                    self.recovery_notice = 'Tracking state was restored from the validated backup.'
                    state = backup
                except UnsupportedManifest:
                    raise
                except (OSError, ValueError, TypeError, KeyError) as backup_error:
                    raise ManifestError(f'Tracking records are unavailable for this project. Rebuild Tracking Records or re-import into a new project.\n{self.manifest_path}\nActive: {active_error}\nBackup: {backup_error}') from backup_error
            # A previous active replacement may have succeeded while its mirrored
            # backup failed. Repair it before allowing another filesystem mutation.
            try:
                active_signature = self._signature(self.manifest_path)
                try:
                    mirrored = (self._backup_signature == self._signature(self.backup_path)
                                and self._mirror_active_signature == active_signature)
                except OSError:
                    mirrored = False
                if not mirrored:
                    # A failed final backup write can leave a valid primary without
                    # intent while the last backup still holds the operation journal.
                    # Keep that journal until recovery has inspected the real paths.
                    try:
                        previous = self._read(self.backup_path)
                    except (OSError, ValueError, TypeError, KeyError, ManifestError):
                        previous = None
                    if previous and previous.pending_operation and not state.pending_operation:
                        state.pending_operation = deepcopy(previous.pending_operation)
                        state.next_filename_sequence = max(state.next_filename_sequence, previous.next_filename_sequence)
                        state.validate()
                        atomic_json_write(self.manifest_path, state.to_dict())
                        active_signature = self._signature(self.manifest_path)
                        self._cached_signature = None
                    atomic_json_write(self.backup_path, state.to_dict())
                    self._backup_signature = self._signature(self.backup_path)
                    self._mirror_active_signature = active_signature
            except OSError as error:
                raise ManifestError(f'The tracking backup could not be repaired. Resolve the storage error before continuing: {error}') from error
            return state

    def inspect_manifest(self):
        """Detached, non-mutating browser read. Recovery belongs to Intake."""
        with self.operation_lock:
            try:
                state = self._read(self.manifest_path)
                if state.pending_operation:
                    raise ManifestError('An interrupted operation needs recovery. Open Intake to continue.')
                # Do not erase the last recovery evidence after a failed final save.
                try:
                    backup = self._read(self.backup_path)
                except (OSError, ValueError, TypeError, KeyError, ManifestError):
                    backup = None
                if backup and backup.pending_operation:
                    raise ManifestError('A backup contains an interrupted operation. Open Intake for recovery.')
                return state
            except UnsupportedManifest:
                raise
            except (OSError, ValueError, TypeError, KeyError) as error:
                raise ManifestError(f'Tracking records cannot be inspected. Open Intake for recovery.\n{error}') from error

    def initialize(self):
        with self.operation_lock:
            if self.manifest_path.exists() or self.backup_path.exists():
                return self.load_manifest()
            state = ImageManifest(self.project_id)
            self.save_manifest(state)
            return state

    def inspect_image(self, image_id):
        """Detached indexed lookup; a normal annotation edit does not clone 10k records."""
        with self.operation_lock:
            signatures = (self._signature(self.manifest_path), self._signature(self.backup_path))
            if signatures != self._inspection_signatures:
                state = self.inspect_manifest()
                self._inspection_index = state.by_id()
                self._inspection_signatures = signatures
            image = self._inspection_index.get(image_id)
            return deepcopy(image) if image else None

    def save_manifest(self, manifest):
        with self.operation_lock:
            if manifest.project_id != self.project_id:
                raise ManifestError('Refusing to save another project.')
            manifest.validate()
            # Verify old active state before promoting it; never propagate corruption.
            if self.manifest_path.exists():
                try:
                    old = self._read(self.manifest_path)
                except UnsupportedManifest:
                    raise
                except (OSError, ValueError, TypeError, KeyError) as error:
                    raise ManifestError('Refusing to overwrite untrusted active tracking. Load/recover the backup or explicitly rebuild first.') from error
                if old:
                    if manifest.next_filename_sequence < old.next_filename_sequence:
                        raise ManifestError('Filename allocations cannot be rolled back.')
                    manifest.revision = max(manifest.revision, old.revision) + 1
                    try:
                        mirrored = (self._backup_signature == self._signature(self.backup_path)
                                    and self._mirror_active_signature == self._signature(self.manifest_path))
                    except OSError:
                        mirrored = False
                    if not mirrored:
                        atomic_json_write(self.backup_path, old.to_dict())
            payload = manifest.to_dict()
            self._cached_signature = None
            atomic_json_write(self.manifest_path, payload)
            # Mirror every accepted state, including reservation/UUID intents. A failure
            # propagates and prevents the caller proceeding to the next filesystem step.
            atomic_json_write(self.backup_path, payload)
            self._cached_signature = self._signature(self.manifest_path)
            self._backup_signature = self._signature(self.backup_path)
            self._mirror_active_signature = self._cached_signature
            self._cached_state = deepcopy(manifest)

    def load_mappings(self):
        with self.operation_lock:
            if not self.mapping_path.exists():
                return {}
            try:
                value = read_json(self.mapping_path)
                if value['project_id'] != self.project_id:
                    raise ValueError('Mapping belongs to a different project.')
                mappings = value['mappings']
                self._validate_mappings(mappings)
                return mappings
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise MappingError(f'Class mappings could not be read: {error}') from error

    def commit_reconciliation(self, before, staged):
        """Put every fallible prerequisite before Refresh's single commit point.

        Refresh allocates neither names nor UUIDs. Its backup may safely retain
        the previous revision until the next validated load mirrors the new one.
        """
        with self.operation_lock:
            current = self.load_manifest()
            if current.revision != before.revision or current.pending_operation:
                raise ManifestError('Project tracking changed during Refresh. Run it again.')
            staged.revision = current.revision + 1
            staged.validate()
            payload = staged.to_dict()
            atomic_json_write(self.backup_path, current.to_dict())
            self._cached_signature = None
            self._mirror_active_signature = None
            atomic_json_write(self.manifest_path, payload)  # the only commit point
            # No subsequent backup IO can turn a completed Refresh into an error.
            self._cached_state = None

    @staticmethod
    def _validate_mappings(mappings):
        if not isinstance(mappings, dict) or any(key not in '0123456789' or len(key) != 1 or not isinstance(value, str) or not value for key, value in mappings.items()):
            raise MappingError('Mappings must assign number keys to class names.')
        if len({name.casefold() for name in mappings.values()}) != len(mappings):
            raise MappingError('A class can be assigned to only one number key.')

    def save_mappings(self, mappings):
        with self.operation_lock:
            self._validate_mappings(mappings)
            atomic_json_write(self.mapping_path, {'schema_version': 1, 'project_id': self.project_id, 'mappings': mappings})


class WriterGuard:
    """One production writer per app-data directory; the OS releases it on exit."""
    def __init__(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        self.stream = (folder / 'writer.lock').open('a+b')
        try:
            self.stream.seek(0)
            if not self.stream.read(1):
                self.stream.write(b'0')
                self.stream.flush()
            self.stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.stream.close()
            raise RuntimeError('Outdoor Vision CV is already open for this application-data folder.')

    def close(self):
        self.stream.close()
