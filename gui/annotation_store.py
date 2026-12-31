"""Private SQLite annotations, durable lifecycle evidence and validated checkpoints."""
from __future__ import annotations
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from uuid import uuid4

from annotation_models import (AnnotationError, AnnotationConflict, AnnotationDocument,
                               AnnotationClass, BoundingBox, SourceBinding)
from image_models import utc_now_iso, uuid_value
from image_paths import safe_path, is_reparse, move_exclusive, relative_path
from image_store import ImageStore, atomic_json_write, read_json


SCHEMA = '''
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE classes(class_id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL,
 relative_path TEXT NOT NULL, device INTEGER NOT NULL, inode INTEGER NOT NULL,
 active INTEGER NOT NULL CHECK(active IN (0,1)), revision INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX active_class_names ON classes(name_key) WHERE active=1;
CREATE TABLE documents(image_id TEXT PRIMARY KEY, source TEXT NOT NULL, state TEXT NOT NULL,
 revision INTEGER NOT NULL, modified_at TEXT NOT NULL, completed_at TEXT);
CREATE TABLE boxes(shape_id TEXT PRIMARY KEY, image_id TEXT NOT NULL REFERENCES documents ON DELETE CASCADE,
 class_id TEXT NOT NULL REFERENCES classes, type TEXT NOT NULL, xmin REAL NOT NULL, ymin REAL NOT NULL,
 xmax REAL NOT NULL, ymax REAL NOT NULL, position INTEGER NOT NULL);
CREATE INDEX boxes_by_image ON boxes(image_id,position);
CREATE INDEX boxes_by_class ON boxes(class_id,image_id);
CREATE TABLE intent(singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload TEXT NOT NULL);
PRAGMA user_version=1;
'''

UPGRADE = (
    'CREATE TABLE batches(id TEXT PRIMARY KEY, created TEXT NOT NULL, settings TEXT NOT NULL, '
    'status TEXT NOT NULL, undoable INTEGER NOT NULL DEFAULT 0, elapsed REAL NOT NULL DEFAULT 0)',
    'CREATE UNIQUE INDEX one_undo ON batches(undoable) WHERE undoable=1',
    "CREATE UNIQUE INDEX one_active ON batches((1)) WHERE status IN ('running','paused','interrupted')",
    'CREATE TABLE batch_items(batch TEXT REFERENCES batches, image TEXT, plan TEXT NOT NULL, '
    "status TEXT NOT NULL DEFAULT 'pending', attempt TEXT, error TEXT, revision INTEGER, "
    'count INTEGER, prior TEXT, PRIMARY KEY(batch,image))',
    'ALTER TABLE documents ADD COLUMN batch_id TEXT REFERENCES batches',
    'ALTER TABLE boxes ADD COLUMN category TEXT',
    'ALTER TABLE boxes ADD COLUMN confidence REAL',
    'ALTER TABLE boxes ADD COLUMN model TEXT',
    'ALTER TABLE boxes ADD COLUMN batch_id TEXT REFERENCES batches',
    'ALTER TABLE boxes ADD COLUMN adjusted INTEGER NOT NULL DEFAULT 0 CHECK(adjusted IN (0,1))',
    'PRAGMA user_version=2',
)


def upgrade(db):
    if db.execute('PRAGMA user_version').fetchone()[0] == 1:
        for statement in UPGRADE:
            db.execute(statement)


def read_box(r):
    fields = dict(r)
    return BoundingBox(r['shape_id'], r['class_id'], (r['xmin'], r['ymin'], r['xmax'], r['ymax']),
                       r['type'], fields.get('category'), fields.get('confidence'), fields.get('model'),
                       fields.get('batch_id'), bool(fields.get('adjusted')))



def identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino


def class_folders(root):
    folder = safe_path(root, 'intake/sorted')
    if not folder.exists(): return ()
    return tuple(p for p in folder.iterdir() if not is_reparse(p) and p.is_dir())


class AnnotationStore:
    def __init__(self, tracking):
        self.tracking = tracking
        self.project_id = tracking.project_id
        self.app_data_dir = tracking.folder.parent.parent
        self.folder = self.app_data_dir / 'annotations' / self.project_id
        self.path = self.folder / 'annotations.sqlite3'
        # Evidence survives loss of the entire annotations directory.
        self.lifecycle_path = tracking.folder / 'annotation_lifecycle.json'
        self.restore_path = tracking.folder / 'annotation_restore.json'
        self.backup_folder = self.folder / 'backups'
        self.lock = tracking.operation_lock

    def lifecycle(self):
        local = read_json(self.lifecycle_path) if self.lifecycle_path.exists() else None
        registry = self.app_data_dir / 'app_state.json'
        recorded = None
        if registry.exists():
            value = read_json(registry)
            recorded = next((p for p in value.get('projects', []) if p.get('project_id') == self.project_id), None)
        if recorded and recorded.get('annotation_store_id'):
            record = dict(state=recorded['annotation_storage_state'], store_id=recorded['annotation_store_id'],
                          project_id=self.project_id, generation=recorded.get('annotation_generation'))
            if local and local.get('store_id') != record['store_id']:
                raise AnnotationError('Annotation initialization records conflict. Preserve storage and open recovery.')
            if not local: local = record
        if local:
            if local.get('project_id') != self.project_id or local.get('state') not in ('initializing', 'initialized'):
                raise AnnotationError('Annotation initialization records are invalid.')
            uuid_value(local['store_id'])
            return local
        if self.path.exists() or self.backup_folder.exists():
            raise AnnotationError('Annotation files exist without initialization records. Preserve them for recovery.')
        return dict(state='never_initialized', project_id=self.project_id)

    def _write_lifecycle(self, marker):
        atomic_json_write(self.lifecycle_path, marker)
        from app_storage import StateStore
        StateStore(self.app_data_dir).record_annotation_lifecycle(self.project_id, marker)

    def exists(self):
        return self.lifecycle()['state'] != 'never_initialized'

    def _open(self, path=None, write=False):
        path = path or self.path
        if not path.is_file():
            raise AnnotationError('Annotation storage unavailable. Restore an annotation backup; do not initialize an empty store.')
        try:
            db = sqlite3.connect(path.as_uri() + ('?mode=rw' if write else '?mode=ro'), uri=True, timeout=10)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            if write: db.execute('PRAGMA synchronous=FULL')
            return db
        except sqlite3.Error as error:
            raise AnnotationError(f'Annotation storage unavailable: {error}') from error

    def _metadata(self, db):
        try:
            if db.execute('PRAGMA user_version').fetchone()[0] not in (1,2):
                raise AnnotationError('Unsupported annotation version. Use a compatible application; existing files were preserved.')
            data = dict(db.execute('SELECT key,value FROM metadata'))
            if data.get('project_id') != self.project_id: raise AnnotationError('Annotations belong to another project.')
            uuid_value(data['store_id'])
            uuid_value(data['generation'])
            if int(data['revision']) < 0: raise ValueError('Invalid revision')
            return data
        except (sqlite3.Error, ValueError, KeyError) as error:
            raise AnnotationError(f'Annotation storage is corrupt or unavailable: {error}') from error

    @contextmanager
    def connect(self, write=False, allow_intent=False, allow_library=False):
        if not allow_library: self.check_library_move()
        marker = self.lifecycle()
        if marker['state'] != 'initialized' or self.restore_path.exists():
            raise AnnotationError('Annotation initialization or restore needs recovery. Open Intake or Restore Annotation Backup.')
        with closing(self._open(write=write)) as db:
            meta = self._metadata(db)
            if meta['store_id'] != marker['store_id']:
                raise AnnotationError('Annotation store identity differs from its initialization records.')
            if not allow_intent and db.execute('SELECT 1 FROM intent').fetchone():
                raise AnnotationError('An interrupted class operation needs recovery. Open Intake to continue.')
            if write and db.execute('PRAGMA user_version').fetchone()[0] == 1:
                with self.lock, db:
                    db.execute('BEGIN IMMEDIATE')
                    if db.execute('PRAGMA user_version').fetchone()[0] == 1:
                        snapshot = self.folder / f'pre-v2-{uuid4().hex[:8]}.sqlite3'
                        with closing(self._open()) as src, closing(sqlite3.connect(snapshot)) as out:
                            src.backup(out)
                        with closing(self._open(snapshot)) as check:
                            self.validate_database(check, allow_intent=allow_intent)
                        upgrade(db)
                        self.validate_database(db, allow_intent=allow_intent)
            try:
                yield db
            except sqlite3.Error as error:
                raise AnnotationError(f'Annotations could not be read or saved: {error}') from error

    def check_library_move(self):
        intent = self.app_data_dir/'annotation_library_move.json'
        if intent.exists() and read_json(intent).get('phase')!='committed':
            raise AnnotationError('An interrupted library move needs recovery. Restart the app before changing this project.')

    def initialize(self, root, seeds=()):
        with self.lock:
            marker = self.lifecycle()
            if marker['state'] == 'initialized':
                with self.connect(): pass
                return
            if marker['state'] == 'initializing':
                if self.path.exists() or (self.folder / marker.get('staging','unavailable')).exists():
                    self.recover_initialization()
                    return
                if self.backup_folder.exists(): raise AnnotationError('Initialization conflicts with existing backups.')
                store_id,generation = marker['store_id'],marker['generation']
            else:
                store_id, generation = str(uuid4()), str(uuid4())
                marker = dict(state='initializing', project_id=self.project_id, store_id=store_id,
                              generation=generation, staging=f'init-{store_id[:8]}.sqlite3')
                self._write_lifecycle(marker)
            self.folder.mkdir(parents=True, exist_ok=True)
            staging = self.folder / marker['staging']
            with closing(sqlite3.connect(staging)) as db:
                db.execute('PRAGMA synchronous=FULL')
                db.executescript(SCHEMA)
                with db:
                    upgrade(db)
                    db.executemany('INSERT INTO metadata VALUES (?,?)',
                                   [('project_id',self.project_id), ('store_id',store_id),
                                    ('generation',generation), ('revision','0')])
                    for folder in class_folders(root):
                        seed = next((c for c in seeds if c.name == folder.name and c.identity == identity(folder)), None)
                        self._insert_class(db, folder.name, f'intake/sorted/{folder.name}', identity(folder),
                                           seed.class_id if seed else None)
            move_exclusive(staging, self.path)
            self._write_lifecycle(dict(marker, state='initialized'))

    def recover_initialization(self):
        with self.lock:
            marker = self.lifecycle()
            if marker['state'] != 'initializing': return
            staging = self.folder / marker.get('staging', 'unavailable')
            candidate = self.path if self.path.exists() else staging
            if not candidate.is_file():
                raise AnnotationError('Initialization stopped before database creation. Retry initialization explicitly from recovery.')
            with closing(self._open(candidate)) as db:
                meta = self._metadata(db)
                if meta['store_id'] != marker['store_id'] or db.execute('SELECT count(*) FROM documents').fetchone()[0]:
                    raise AnnotationError('Initialization ownership is uncertain; preserve existing records.')
                self.validate_database(db)
            if candidate != self.path: move_exclusive(candidate, self.path)
            self._write_lifecycle(dict(marker, state='initialized'))

    @staticmethod
    def _insert_class(db, name, relative, observed, class_id=None):
        class_id = class_id or str(uuid4())
        db.execute('INSERT INTO classes(class_id,name,name_key,relative_path,device,inode,active) VALUES (?,?,?,?,?,?,1)',
                   (class_id,name,name.casefold(),relative,*observed))
        return class_id

    @staticmethod
    def _class(row):
        uuid_value(row['class_id'])
        relative_path(row['relative_path'])
        if row['name_key']!=row['name'].casefold() or row['relative_path']!=f"intake/sorted/{row['name']}" or '/' in row['name']:
            raise AnnotationError('Invalid class registry record. Preserve the database for recovery.')
        return AnnotationClass(row['class_id'], row['name'], row['relative_path'],
                               (row['device'], row['inode']), bool(row['active']))

    def classes(self, root=None, valid_only=False):
        if not self.exists(): return ()
        with self.lock, self.connect() as db:
            result = tuple(self._class(r) for r in db.execute('SELECT * FROM classes ORDER BY name_key'))
        if not valid_only: return result
        return tuple(c for c in result if c.active and self.class_available(c, root))

    @staticmethod
    def class_available(cls, root):
        try:
            folder = safe_path(root, cls.relative_path)
            return folder.is_dir() and identity(folder) == cls.identity
        except (OSError, ValueError): return False

    def discover_new_classes(self, root, seeds=()):
        """Register new folders only on an explicit annotation mutation/load-for-edit."""
        with self.lock, self.connect(write=True) as db, db:
            known = {r['name_key']: r for r in db.execute('SELECT * FROM classes WHERE active=1')}
            changed = False
            for folder in class_folders(root):
                if folder.name.casefold() not in known:
                    seed = next((c for c in seeds if c.name == folder.name and c.identity == identity(folder)), None)
                    self._insert_class(db, folder.name, f'intake/sorted/{folder.name}', identity(folder),
                                       seed.class_id if seed else None)
                    changed = True
            if changed: self._advance(db)

    @staticmethod
    def _advance(db):
        db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")

    def _document(self, db, row):
        source = SourceBinding(**json.loads(row['source']))
        boxes = tuple(read_box(r)
                      for r in db.execute('SELECT * FROM boxes WHERE image_id=? ORDER BY position', (row['image_id'],)))
        doc = AnnotationDocument(row['image_id'],source,boxes,row['state'],row['revision'],
                                 row['modified_at'],row['completed_at'],dict(row).get('batch_id'))
        doc.validate()
        return doc

    def load_document(self, image_id):
        uuid_value(image_id)
        if not self.exists(): return None
        with self.lock, self.connect() as db:
            row = db.execute('SELECT * FROM documents WHERE image_id=?', (image_id,)).fetchone()
            return self._document(db,row) if row else None

    def token(self):
        with self.connect() as db:
            meta = self._metadata(db)
            return meta['store_id'], meta['generation']

    def save_document(self, doc, expected_revision, token):
        with self.lock, self.connect(write=True) as db, db:
            db.execute('BEGIN IMMEDIATE')
            return self.write_document(db, doc, expected_revision, token)

    def write_document(self, db, doc, expected_revision, token):
        doc.validate()
        if doc.state == 'not_started': raise ValueError('Cannot persist an empty initial document.')
        meta = self._metadata(db)
        if tuple(token) != (meta['store_id'],meta['generation']):
            raise AnnotationConflict('Annotation storage was restored. Reopen this image before editing.')
        row = db.execute('SELECT revision FROM documents WHERE image_id=?', (doc.image_id,)).fetchone()
        revision = row[0] if row else 0
        if revision != expected_revision: raise AnnotationConflict('This annotation changed. Reopen it before saving.')
        active = {r[0] for r in db.execute('SELECT class_id FROM classes WHERE active=1')}
        if any(box.class_id not in active for box in doc.boxes): raise AnnotationError('A box refers to an unavailable class.')
        now = utc_now_iso()
        saved = replace(doc,revision=revision+1,modified_at=now)
        db.execute('INSERT INTO documents(image_id,source,state,revision,modified_at,completed_at,batch_id) VALUES (?,?,?,?,?,?,?) ON CONFLICT(image_id) DO UPDATE SET '
                   'source=excluded.source,state=excluded.state,revision=excluded.revision,'
                   'modified_at=excluded.modified_at,completed_at=excluded.completed_at,batch_id=excluded.batch_id',
                   (doc.image_id,json.dumps(asdict(doc.source)),doc.state,saved.revision,now,doc.completed_at,doc.batch_id))
        db.execute('DELETE FROM boxes WHERE image_id=?', (doc.image_id,))
        db.executemany('INSERT INTO boxes(shape_id,image_id,class_id,type,xmin,ymin,xmax,ymax,position,category,confidence,model,batch_id,adjusted) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       [(b.shape_id,doc.image_id,b.class_id,b.type,*b.coordinates,i,b.category,b.confidence,b.model,b.batch_id,b.adjusted) for i,b in enumerate(doc.boxes)])
        self._advance(db)
        return saved

    def summaries(self):
        if not self.exists(): return {}, {}, (), (None,None,0)
        with self.lock, self.connect() as db:
            meta = self._metadata(db)
            docs = {r['image_id']: dict(r) for r in db.execute('SELECT * FROM documents')}
            sources = {}
            for image_id,row in docs.items():
                source = SourceBinding(**json.loads(row['source']))
                source.validate()
                sources[image_id] = source
            counts = dict(db.execute('SELECT image_id,count(*) FROM boxes GROUP BY image_id'))
            classes = tuple(self._class(r) for r in db.execute('SELECT * FROM classes'))
            refs = {}
            grouped = {}
            for r in db.execute('SELECT * FROM boxes'):
                if r['image_id'] not in sources: raise AnnotationError('A box has no owning image annotation document.')
                grouped.setdefault(r['image_id'], []).append(read_box(r))
                refs.setdefault(r['image_id'],set()).add(r['class_id'])
            for image_id, row in docs.items():
                AnnotationDocument(image_id,sources[image_id],grouped.get(image_id,()),row['state'],
                                   row['revision'],row['modified_at'],row['completed_at'],row.get('batch_id')).validate()
                row['class_ids'] = refs.get(image_id,set())
            return docs,counts,classes,(meta['store_id'],meta['generation'],int(meta['revision']))

    def pending(self):
        if not self.exists(): return None
        with self.connect(allow_intent=True) as db:
            row = db.execute('SELECT payload FROM intent WHERE singleton=1').fetchone()
            return json.loads(row[0]) if row else None

    def put_intent(self, value):
        with self.connect(write=True,allow_intent=True) as db, db:
            db.execute('INSERT INTO intent VALUES (1,?) ON CONFLICT(singleton) DO UPDATE SET payload=excluded.payload',
                       (json.dumps(value),))

    def clear_intent(self):
        with self.connect(write=True,allow_intent=True) as db, db:
            db.execute('DELETE FROM intent')

    def class_references(self, class_id):
        with self.connect() as db:
            return {r[0] for r in db.execute('SELECT DISTINCT image_id FROM boxes WHERE class_id=?', (class_id,))}

    def apply_class_intent(self, intent, after):
        with self.connect(write=True,allow_intent=True) as db, db:
            if intent.get('phase') == 'annotations_committed': return
            cls = intent['after'] if after else intent['before']
            if cls is not None:
                if intent['kind'] == 'create' and after:
                    existing = db.execute('SELECT class_id FROM classes WHERE class_id=?', (cls['class_id'],)).fetchone()
                    if not existing: self._insert_class(db,cls['name'],cls['relative_path'],cls['identity'],cls['class_id'])
                else:
                    db.execute('UPDATE classes SET name=?,name_key=?,relative_path=?,device=?,inode=?,active=?,revision=revision+1 WHERE class_id=?',
                               (cls['name'],cls['name'].casefold(),cls['relative_path'],*cls['identity'],int(cls['active']),cls['class_id']))
            self._advance(db)
            intent = dict(intent,phase='annotations_committed',chosen_after=after)
            db.execute('UPDATE intent SET payload=? WHERE singleton=1', (json.dumps(intent),))

    def rebind(self, root, classes, operation_id):
        with self.lock, self.connect(write=True,allow_library=True) as db, db:
            observations = {cls['class_id']:identity(safe_path(root,cls['relative_path'])) for cls in classes}
            rows = {r['class_id']:(r['device'],r['inode']) for r in db.execute('SELECT * FROM classes')}
            previous = db.execute("SELECT value FROM metadata WHERE key='last_library_operation'").fetchone()
            if previous and previous[0]==operation_id and all(rows.get(key)==value for key,value in observations.items()):
                return
            for cls in classes:
                folder = safe_path(root, cls['relative_path'])
                if not folder.is_dir(): raise AnnotationError(f'Moved class is missing: {folder}')
                db.execute('UPDATE classes SET device=?,inode=?,revision=revision+1 WHERE class_id=?',
                           (*observations[cls['class_id']],cls['class_id']))
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('last_library_operation',operation_id))
            self._advance(db)

    def validate_database(self, db, allow_intent=False):
        self._metadata(db)
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
            raise AnnotationError('Annotation backup failed integrity validation.')
        if not allow_intent and db.execute('SELECT 1 FROM intent').fetchone(): raise AnnotationError('A backup contains unfinished class work.')
        for row in db.execute('SELECT * FROM classes'):
            uuid_value(row['class_id'])
            if row['name_key'] != row['name'].casefold() or row['relative_path'] != f"intake/sorted/{row['name']}":
                raise AnnotationError('Invalid class record.')
        for row in db.execute('SELECT * FROM documents'): self._document(db,row)
        if db.execute('PRAGMA user_version').fetchone()[0] == 2:
            try:
                self.validate_journal(db)
            except (ValueError,KeyError,TypeError,AttributeError) as exc:
                raise AnnotationError('Invalid Auto Annotate journal.') from exc

    def validate_journal(self, db):
        from auto_annotation import unpack, AI
        batches = set()
        for row in db.execute('SELECT * FROM batches'):
            uuid_value(row['id'])
            batches.add(row['id'])
            settings = json.loads(row['settings'])
            if (settings['project'] != self.project_id or not 0.01 <= settings['threshold'] <= 1
                    or not settings['targets'] or not set(settings['targets']) <= {'animal','person','vehicle'}
                    or row['status'] not in ('running','interrupted','paused','cancelled','finished','undone')):
                raise ValueError('Invalid batch settings.')
            for key,target in settings['targets'].items():
                if key != 'animal': uuid_value(target)
        for row in db.execute('SELECT * FROM batch_items'):
            uuid_value(row['image'])
            plan = json.loads(row['plan'])
            uuid_value(plan['folder'])
            if row['status'] not in (*AI,'pending','working','failed','cancelled','skipped'):
                raise ValueError('Unknown item state.')
            if row['status'] in AI:
                if row['revision'] != plan['revision']+1 or (row['count']>0)!=(row['status']==AI[0]):
                    raise ValueError('Bad result revision or count.')
            if row['prior'] is not None:
                prior = unpack(row['prior'])
                if prior and (prior.batch_id not in batches or prior.image_id!=row['image']
                              or prior.revision!=plan['revision'] or prior.state not in AI):
                    raise ValueError('Invalid previous result.')
        if db.execute('''SELECT 1 FROM documents d LEFT JOIN batch_items i
                ON i.batch=d.batch_id AND i.image=d.image_id WHERE d.batch_id IS NOT NULL
                AND (i.image IS NULL OR i.status<>d.state) LIMIT 1''').fetchone():
            raise ValueError('Missing source batch item.')

    def backups(self):
        if not self.backup_folder.exists(): return ()
        result = []
        for file in sorted(self.backup_folder.glob('*.sqlite3'),key=lambda p:(p.stat().st_mtime_ns,p.name),reverse=True):
            try:
                with closing(self._open(file)) as db:
                    self.validate_database(db)
                    meta = self._metadata(db)
                    if meta['store_id'] != self.lifecycle()['store_id']: continue
                    count = db.execute('SELECT count(*) FROM documents').fetchone()[0]
                result.append(dict(path=file,time=datetime.fromtimestamp(file.stat().st_mtime,timezone.utc).isoformat(),
                                   revision=int(meta['revision']),documents=count))
            except (AnnotationError,sqlite3.Error,ValueError,OSError): continue
        return tuple(result)

    def backup_status(self):
        path = self.folder/'backup_status.json'
        if not path.exists(): return {}
        try: return read_json(path)
        except (OSError,ValueError): return dict(error='The backup status record could not be read.')

    def checkpoint(self, force=False):
        status = self.backup_status()
        try:
            result = self._checkpoint(force)
            if result:
                atomic_json_write(self.folder/'backup_status.json',dict(error=None,file=result.name,
                                  timestamp=datetime.fromtimestamp(result.stat().st_mtime,timezone.utc).isoformat()))
            return result
        except Exception as error:
            try: atomic_json_write(self.folder/'backup_status.json',dict(status,error=str(error)))
            except OSError: pass
            raise

    def _checkpoint(self, force=False):
        with self.lock:
            if not self.exists(): return None
            with self.connect() as db:
                meta = self._metadata(db)
                existing = sorted(self.backup_folder.glob('*.sqlite3'),key=lambda p:p.stat().st_mtime_ns) if self.backup_folder.exists() else []
                if not force and existing and time.time()-existing[-1].stat().st_mtime < 300:
                    receipt = read_json(existing[-1].with_suffix('.json'))
                    if int(meta['revision'])-receipt['revision'] < 50: return existing[-1]
                self.backup_folder.mkdir(parents=True,exist_ok=True)
                # Short names also work under Windows' long packaged-app Temp paths.
                stamp = datetime.now(timezone.utc).strftime('%y%m%d%H%M%S')
                target = self.backup_folder / f'{stamp}-{uuid4().hex[:6]}.sqlite3'
                staging = target.with_suffix('.staging')
                owned_staging = False
                try:
                    with staging.open('xb'): pass
                    owned_staging = True
                    with closing(sqlite3.connect(staging)) as output:
                        db.backup(output)
                    with closing(self._open(staging)) as verify: self.validate_database(verify)
                    move_exclusive(staging,target)
                    atomic_json_write(target.with_suffix('.json'),dict(project_id=self.project_id,store_id=meta['store_id'],
                                      revision=int(meta['revision']),created_at=utc_now_iso(),
                                      tracking_revision=self.tracking.inspect_manifest().revision))
                    validated = self.backups()
                    for old in validated[3:]:
                        old['path'].unlink()
                        old['path'].with_suffix('.json').unlink(missing_ok=True)
                    return target
                finally:
                    if owned_staging: staging.unlink(missing_ok=True)

    def restore(self, backup):
        backup = Path(backup).resolve()
        if backup.parent != self.backup_folder.resolve(): raise AnnotationError('Choose a backup from this project.')
        with self.lock:
            marker = self.lifecycle()
            self.check_library_move()
            self.tracking.inspect_manifest()
            if self.path.exists():
                try:
                    with closing(self._open()) as active:
                        if active.execute('PRAGMA user_version').fetchone()[0] > 2:
                            raise AnnotationError('A newer annotation version cannot be downgraded through Restore. Use a compatible application.')
                except sqlite3.DatabaseError:
                    pass  # Corrupt current-version bytes may be archived by explicit restoration.
            with closing(self._open(backup)) as db:
                self.validate_database(db)
                if self._metadata(db)['store_id'] != marker['store_id']:
                    raise AnnotationError('Backup belongs to another annotation store.')
            generation = str(uuid4())
            intent = dict(project_id=self.project_id,store_id=marker['store_id'],backup=backup.name,
                          generation=generation,archive=f'old-{uuid4().hex[:8]}.sqlite3',
                          staging=f'r-{generation[:8]}.sqlite3')
            atomic_json_write(self.restore_path,intent)
            self.recover_restore()

    def recover_restore(self):
        with self.lock:
            if not self.restore_path.exists(): return
            intent = read_json(self.restore_path)
            marker = self.lifecycle()
            if intent['project_id'] != self.project_id or intent['store_id'] != marker['store_id']:
                raise AnnotationError('Restore ownership is uncertain.')
            for key in ('backup','archive','staging'):
                if Path(intent[key]).name != intent[key]: raise AnnotationError('Unsafe restore path.')
            if self.path.exists():
                try:
                    with closing(self._open()) as db:
                        if self._metadata(db)['generation'] == intent['generation']:
                            self._write_lifecycle(dict(marker,generation=intent['generation'],state='initialized'))
                            self.restore_path.unlink()
                            return
                except (AnnotationError,sqlite3.Error): pass
            source = self.backup_folder / intent['backup']
            staging = self.folder / intent['staging']
            with closing(self._open(source)) as db:
                self.validate_database(db)
                if self._metadata(db)['store_id'] != marker['store_id']: raise AnnotationError('Wrong backup identity.')
                if staging.exists():
                    with closing(self._open(staging)) as prior:
                        self.validate_database(prior)
                        if self._metadata(prior)['store_id'] != marker['store_id']:
                            raise AnnotationError('Restore staging ownership changed. Preserve it for recovery.')
                    staging.unlink()  # Only a validated snapshot at the recorded private staging path.
                with closing(sqlite3.connect(staging)) as output: db.backup(output)
            with closing(self._open(staging,write=True)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                upgrade(db)
                db.execute("UPDATE batches SET status='cancelled' WHERE status IN ('running','paused','interrupted')")
                self.validate_database(db)
                db.execute("UPDATE metadata SET value=? WHERE key='generation'", (intent['generation'],))
                self._advance(db)
            archive = self.folder / intent['archive']
            if self.path.exists():
                if archive.exists(): raise AnnotationError('Both active and archived restore paths exist; preserve them for recovery.')
                move_exclusive(self.path,archive)
                for suffix in ('-journal','-wal','-shm'):
                    companion = Path(str(self.path)+suffix)
                    if companion.exists(): move_exclusive(companion,Path(str(archive)+suffix))
            move_exclusive(staging,self.path)
            self._write_lifecycle(dict(marker,state='initialized',generation=intent['generation']))
            self.restore_path.unlink()
