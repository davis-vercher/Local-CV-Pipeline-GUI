"""Versioned, strictly validated managed-image state. No GUI or filesystem IO."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import PurePosixPath
import re
from uuid import UUID

from image_paths import relative_path, lifecycle, MAX_SEQUENCE, STANDARD_NAME


class ManifestError(RuntimeError):
    pass


class UnsupportedManifest(ManifestError):
    pass


class LegacyManifest(UnsupportedManifest):
    pass


class MappingError(RuntimeError):
    pass


def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


def uuid_value(value):
    if not isinstance(value, str) or str(UUID(value)) != value or UUID(value).version != 4:
        raise ValueError('Expected a canonical UUIDv4.')


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Invalid timestamp.')
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() != timezone.utc.utcoffset(dt):
        raise ValueError('Timestamps must be UTC.')


@dataclass
class ManagedImage:
    image_id: str
    sha256: str
    assigned_filename: str | None
    current_relative_path: str
    lifecycle_state: str
    original_source_filename: str | None
    source_relative_path: str | None
    batch_id: str
    imported_at: str
    encoded_size_bytes: int
    width: int | None = None
    height: int | None = None
    provenance_status: str = 'imported'

    @property
    def current_name(self):
        return PurePosixPath(self.current_relative_path).name

    @property
    def batch_timestamp(self):
        return self.imported_at

    def validate(self):
        uuid_value(self.image_id)
        uuid_value(self.batch_id)
        timestamp(self.imported_at)
        if not isinstance(self.sha256, str) or not re.fullmatch('[0-9a-f]{64}', self.sha256):
            raise ValueError('Invalid encoded-byte SHA-256.')
        relative_path(self.current_relative_path)
        if self.lifecycle_state != lifecycle(self.current_relative_path):
            raise ValueError('Image lifecycle disagrees with location.')
        if self.provenance_status not in ('imported', 'recovered'):
            raise ValueError('Unknown provenance status.')
        if self.assigned_filename is not None:
            match = STANDARD_NAME.fullmatch(self.assigned_filename)
            if not match or not 1 <= int(match[1]) <= MAX_SEQUENCE:
                raise ValueError('Invalid assigned filename.')
        elif self.provenance_status != 'recovered':
            raise ValueError('Imported images require an assigned filename.')
        for value in (self.original_source_filename, self.source_relative_path):
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError('Invalid source provenance.')
            if value is None and self.provenance_status != 'recovered':
                raise ValueError('Imported images require source provenance.')
        if type(self.encoded_size_bytes) is not int or self.encoded_size_bytes < 0:
            raise ValueError('Invalid encoded size.')
        for value in (self.width, self.height):
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError('Invalid dimensions.')


@dataclass
class ImageManifest:
    project_id: str
    images: list[ManagedImage] = field(default_factory=list)
    schema_version: int = 2
    revision: int = 0
    next_filename_sequence: int = 1
    batches: list[dict] = field(default_factory=list)
    queue: list[str] = field(default_factory=list)
    pending_operation: dict | None = None
    last_successful_reconciliation_at: str | None = None
    statistics: dict = field(default_factory=lambda: {'managed_total': 0, 'unregistered_count': 0, 'unregistered_paths': [], 'invalid_paths': [], 'ambiguous': []})

    @property
    def items(self):
        by_id = self.by_id()
        return [by_id[key] for key in self.queue]

    def by_id(self):
        return {image.image_id: image for image in self.images}

    def to_dict(self):
        return asdict(self)

    def sync(self, other):
        self.__dict__.update(other.__dict__)

    @classmethod
    def from_dict(cls, value, project_id):
        if not isinstance(value, dict):
            raise ValueError('Manifest root must be an object.')
        version = value.get('schema_version')
        if type(version) is not int:
            raise ValueError('Manifest schema version is missing or malformed.')
        if version == 1:
            raise LegacyManifest('This project uses the old Intake queue format. It has no durable identities. Preserve it and re-import into a new project; no automatic migration is performed.')
        if version != 2:
            raise UnsupportedManifest('Unsupported tracking version. Use a compatible application; existing state was preserved.')
        if value.get('project_id') != project_id:
            raise ValueError('Manifest belongs to a different project.')
        if set(value) != set(cls.__dataclass_fields__):
            raise ValueError('Manifest fields are missing or unsupported.')
        if not isinstance(value['images'], list) or not isinstance(value['batches'], list):
            raise ValueError('Images and batches must be arrays.')
        result = cls(**{**value, 'images': [ManagedImage(**v) for v in value['images']]})
        result.validate()
        return result

    def validate(self):
        if self.schema_version != 2 or not isinstance(self.project_id, str) or not self.project_id or '/' in self.project_id or '\\' in self.project_id or self.project_id in ('.', '..'):
            raise ValueError('Invalid project binding.')
        relative_path(self.project_id)
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError('Invalid revision.')
        if type(self.next_filename_sequence) is not int or not 1 <= self.next_filename_sequence <= MAX_SEQUENCE + 1:
            raise ValueError('Invalid filename sequence.')
        batch_ids = set()
        for batch in self.batches:
            uuid_value(batch['batch_id'])
            timestamp(batch['timestamp'])
            if batch['batch_id'] in batch_ids or batch['status'] not in ('running', 'complete', 'cancelled', 'interrupted', 'recovered', 'failed'):
                raise ValueError('Invalid import batch.')
            if batch.get('source_root') is not None and not isinstance(batch['source_root'], str):
                raise ValueError('Invalid source root.')
            for key in ('candidates', 'copied', 'bytes', 'failed', 'invalid', 'renamed'):
                if type(batch.get(key)) is not int or batch[key] < 0:
                    raise ValueError('Invalid batch counts.')
            batch_ids.add(batch['batch_id'])
        ids, paths = set(), set()
        for image in self.images:
            image.validate()
            if image.image_id in ids or image.current_relative_path.casefold() in paths or image.batch_id not in batch_ids:
                raise ValueError('Duplicate image UUID/path or missing batch.')
            if image.assigned_filename and int(STANDARD_NAME.fullmatch(image.assigned_filename)[1]) >= self.next_filename_sequence:
                raise ValueError('Sequence counter would reuse an assigned filename.')
            ids.add(image.image_id)
            paths.add(image.current_relative_path.casefold())
        if not isinstance(self.queue, list) or any(not isinstance(key, str) for key in self.queue) or len(set(self.queue)) != len(self.queue):
            raise ValueError('Invalid queue.')
        if set(self.queue) != {i.image_id for i in self.images if i.lifecycle_state == 'unsorted'}:
            raise ValueError('Queue must reference exactly the unsorted managed images.')
        if self.last_successful_reconciliation_at is not None:
            timestamp(self.last_successful_reconciliation_at)
        if not isinstance(self.statistics, dict):
            raise ValueError('Invalid statistics.')
        for key in ('managed_total', 'unregistered_count'):
            if type(self.statistics.get(key)) is not int or self.statistics[key] < 0:
                raise ValueError('Invalid managed statistics.')
        for key in ('unregistered_paths', 'invalid_paths', 'ambiguous'):
            if not isinstance(self.statistics.get(key), list) or any(not isinstance(v, str) for v in self.statistics[key]):
                raise ValueError('Invalid scan findings.')
        p = self.pending_operation
        if p is not None:
            if not isinstance(p, dict) or p.get('type') not in ('import', 'move', 'rename', 'recycle'):
                raise ValueError('Invalid recovery operation.')
            uuid_value(p['operation_id'])
            if p.get('phase') not in ('reserved', 'ready', 'identified', 'prepared'):
                raise ValueError('Invalid recovery phase.')
            for key in ('source', 'target', 'temporary'):
                if p.get(key) is not None:
                    relative_path(p[key])
            if p['type'] == 'import':
                if p['batch_id'] not in batch_ids or not p.get('temporary') or not p.get('target'):
                    raise ValueError('Incomplete import recovery intent.')
                if p['phase'] not in ('reserved', 'ready', 'identified') or p['temporary'] != f"intake/unsorted/.__ov_import_{p['operation_id']}.tmp":
                    raise ValueError('Unsafe import staging path.')
                if lifecycle(p['target']) != 'unsorted' or not STANDARD_NAME.fullmatch(PurePosixPath(p['target']).name):
                    raise ValueError('Invalid import destination.')
                if p['phase'] in ('ready', 'identified'):
                    if not re.fullmatch('[0-9a-f]{64}', p['sha256']) or type(p['encoded_size_bytes']) is not int or p['encoded_size_bytes'] < 0:
                        raise ValueError('Invalid staged fingerprint or byte count.')
                if p.get('record'):
                    record = ManagedImage(**p['record'])
                    record.validate()
                    if record.current_relative_path != p['target'] or record.batch_id != p['batch_id'] or record.sha256 != p['sha256']:
                        raise ValueError('Recovery record disagrees with import intent.')
            else:
                if p['phase'] != 'prepared' or not p.get('source') or (p['type'] != 'recycle' and not p.get('target')):
                    raise ValueError('Incomplete move recovery intent.')
                if not isinstance(p.get('before'), dict) or not isinstance(p.get('after'), dict):
                    raise ValueError('Missing recovery snapshots.')
                # Snapshots have no nested intents; validate their full image/path/queue state.
                snapshots = {}
                for key in ('before', 'after'):
                    if p[key].get('pending_operation') is not None:
                        raise ValueError('Nested recovery intent.')
                    snapshots[key] = ImageManifest.from_dict(p[key], self.project_id)
                if p.get('delta'):
                    affected = {image.image_id for saved in snapshots.values() for image in saved.images}
                    for key in ('before', 'after'):
                        queue = p.get('queue_' + key)
                        combined = {image.image_id: image for image in self.images if image.image_id not in affected}
                        combined.update(snapshots[key].by_id())
                        if not isinstance(queue, list) or any(not isinstance(value, str) for value in queue) or len(set(queue)) != len(queue):
                            raise ValueError('Invalid recovery queue.')
                        if set(queue) != {image.image_id for image in combined.values() if image.lifecycle_state == 'unsorted'}:
                            raise ValueError('Recovery queue references disagree with image records.')
                identity = p.get('file_identity')
                if not isinstance(identity, list) or len(identity) != 2 or any(type(value) is not int or value < 0 for value in identity):
                    raise ValueError('Invalid recovery filesystem identity.')
