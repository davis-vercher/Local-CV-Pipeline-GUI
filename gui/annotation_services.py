"""Eligibility, image-bound saves, completion and bounded asynchronous autosave."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import json
import os
import queue
import stat
import threading
from uuid import uuid4

from PIL import Image, ImageOps
from annotation_models import (AnnotationError, AnnotationConflict, AnnotationDocument,
                               AnnotationClass, AnnotationProgress, SourceBinding)
from annotation_store import AnnotationStore, class_folders, identity
from image_copy import fingerprint
from image_models import utc_now_iso
from image_paths import safe_path
from master_dataset_services import observation, load_dataset


def annotation_progress(tracking, root, manifest=None):
    """Read-only; denominators include unavailable assigned records until reconciliation."""
    try:
        with tracking.operation_lock:
            manifest = manifest or tracking.inspect_manifest()
            assigned = [i for i in manifest.images if i.lifecycle_state == 'sorted']
            unsorted = sum(i.lifecycle_state == 'unsorted' for i in manifest.images)
            outside = len(manifest.images)-len(assigned)-unsorted
            store = AnnotationStore(tracking)
            docs, counts, classes, token = store.summaries()
            valid_classes = {c.class_id for c in classes if c.active and store.class_available(c,root)}
            # Validate each folder once; repeated safe_path ancestor stats per image
            # turn a 10k-image Home refresh into tens of seconds on Windows.
            present = {}
            for folder in class_folders(root):
                safe_path(root,f'intake/sorted/{folder.name}')
                try:
                    with os.scandir(folder) as entries:
                        for entry in entries:
                            info = entry.stat(follow_symlinks=False)
                            if (entry.is_file(follow_symlinks=False) and not entry.is_symlink() and
                                    not (getattr(info,'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)):
                                present[f'intake/sorted/{folder.name}/{entry.name}'.casefold()] = (info.st_size,info.st_mtime_ns)
                except OSError:
                    continue  # Its managed records remain unavailable in the denominator.
            complete = in_progress = unavailable = 0
            states = {}
            for image in assigned:
                row = docs.get(image.image_id)
                state = row['state'] if row else 'not_started'
                try:
                    observed = present.get(image.current_relative_path.casefold())
                    if not observed or observed[0] != image.encoded_size_bytes:
                        raise AnnotationError('Image is missing or changed.')
                    if row:
                        binding = SourceBinding(**json.loads(row['source']))
                        binding.validate()
                        if binding.sha256 != image.sha256 or not row['class_ids'] <= valid_classes:
                            raise AnnotationError('Image content or a referenced class is unavailable.')
                        if observed[1] != binding.observation[3]:
                            raise AnnotationError('Image changed since annotation. Reopen it to validate.')
                except (OSError, ValueError, AnnotationError):
                    state = 'unavailable'
                states[image.image_id] = state
                complete += state == 'complete'
                in_progress += state == 'in_progress'
                unavailable += state == 'unavailable'
            return AnnotationProgress(len(assigned),complete,in_progress,unsorted,outside,unavailable,
                                      store_id=token[0],generation=token[1],revision=token[2],
                                      states=states,box_counts=counts)
    except Exception as error:
        return AnnotationProgress(available=False,error=str(error))


def editor_classes(store, root):
    """First-use choices are UUID seeds; viewing alone never initializes a database."""
    known = store.classes(root,valid_only=True) if store.exists() else ()
    names = {c.name.casefold() for c in store.classes()} if store.exists() else set()
    return tuple(sorted((*known, *(AnnotationClass(str(uuid4()),p.name,f'intake/sorted/{p.name}',identity(p))
                                    for p in class_folders(root) if p.name.casefold() not in names)),
                        key=lambda c:c.name.casefold()))


@dataclass
class EditorSession:
    tracking: object
    root: object
    entry: object
    document: AnnotationDocument
    classes: tuple
    preview: object
    token: tuple | None
    revision: int
    class_names: dict
    backup_info: dict
    store_revision: int = 0

    @property
    def store(self): return AnnotationStore(self.tracking)

    @property
    def default_class(self):
        name = self.entry.relative_path.split('/')[2]
        return next((c for c in self.classes if c.name.casefold() == name.casefold()),None)

    def save(self, doc):
        store = self.store
        with self.tracking.operation_lock:
            store.check_library_move()
            current = self.tracking.inspect_image(self.entry.image_id)
            if not current or current.lifecycle_state != 'sorted' or current.current_relative_path != self.entry.relative_path:
                raise AnnotationConflict('The image location or tracking changed. Reopen it before continuing.')
            path = safe_path(self.root,current.current_relative_path)
            if observation(path) != tuple(doc.source.observation) or current.sha256 != doc.source.sha256:
                raise AnnotationConflict('The image changed. Unsaved annotations were preserved; reopen after resolving it.')
            if not store.exists(): store.initialize(self.root,self.classes)
            if self.token is None: self.token = store.token()
            store.discover_new_classes(self.root,self.classes)
            choices = {c.class_id:c for c in store.classes()}
            previous = {b.shape_id:b.class_id for b in self.document.boxes}
            for box in doc.boxes:
                cls = choices.get(box.class_id)
                unavailable = not cls or not cls.active or not store.class_available(cls,self.root)
                if unavailable and (doc.state=='complete' or previous.get(box.shape_id)!=box.class_id):
                    raise AnnotationError('A box class is unavailable. Relabel the remaining unavailable boxes before marking Complete.')
            saved = store.save_document(doc,self.revision,self.token)
            with store.connect() as db:
                self.store_revision = int(store._metadata(db)['revision'])
            self.revision = saved.revision
            self.document = saved
            return saved


def open_editor(tracking, root, entry, preview_size=(1800,1800)):
    with tracking.operation_lock:
        current = tracking.inspect_image(entry.image_id)
        if not current or current.lifecycle_state != 'sorted' or current.current_relative_path != entry.relative_path:
            raise AnnotationError('Only currently assigned managed images can be annotated. Refresh the class.')
        path = safe_path(root,current.current_relative_path)
        before = observation(path)
        if before != entry.observed: raise AnnotationError('Image changed. Refresh the class before opening it.')
        if fingerprint(path) != current.sha256:
            raise AnnotationError('The image bytes no longer match Intake tracking. Existing annotations were preserved; resolve tracking in Intake.')
        with Image.open(path) as source:
            if source.format != 'JPEG': raise AnnotationError('This tracked file is no longer a JPEG.')
            encoded_width, encoded_height = source.size
            orientation = source.getexif().get(274,1)
            orientation = orientation if type(orientation) is int and orientation in range(1,9) else 1
            width,height = ((encoded_height,encoded_width) if orientation in (5,6,7,8) else source.size)
            if preview_size:
                source.draft('RGB',preview_size)
            oriented = ImageOps.exif_transpose(source)
            preview = oriented.convert('RGB')
            oriented.close()
            if preview_size:
                preview.thumbnail(preview_size,Image.Resampling.LANCZOS)
        try:
            if observation(path) != before: raise AnnotationError('Image changed while loading. Refresh before editing.')
            binding = SourceBinding(current.sha256,encoded_width,encoded_height,orientation,width,height,before)
            binding.validate()
            store = AnnotationStore(tracking)
            choices = editor_classes(store,root)
            doc = store.load_document(current.image_id)
            if doc:
                if (doc.source.sha256,doc.source.width,doc.source.height) != (binding.sha256,width,height):
                    raise AnnotationError('Saved annotations refer to different image content. Records were preserved.')
                doc = replace(doc,source=binding)
            else: doc = AnnotationDocument(current.image_id,binding)
            session = EditorSession(tracking,root,entry,doc,choices,preview,
                                    store.token() if store.exists() else None,doc.revision,
                                    {c.class_id:c.name for c in store.classes()} if store.exists() else {},store.backup_status())
            if not session.default_class:
                raise AnnotationError('The current folder has an unresolved class identity. Resolve it in Intake.')
            return session
        except BaseException:
            preview.close()
            raise


class SaveQueue:
    """One in-flight and one latest snapshot. Receipts never depend on widget lifetime."""
    def __init__(self, session):
        self.session = session
        self.executor = ThreadPoolExecutor(max_workers=1,thread_name_prefix='annotation-save')
        self.lock = threading.Lock()
        self.events = queue.Queue()
        self.pending = None
        self.running = False
        self.failure = None
        self.closed = False
        self.future = None

    def submit(self, generation, document):
        with self.lock:
            if self.closed: raise AnnotationError('Editor has closed.')
            self.pending = generation,document
            self._start_locked()

    def _start_locked(self):
        if not self.running and self.pending and not self.failure:
            self.running = True
            self.future = self.executor.submit(self._run)

    def _run(self):
        while True:
            with self.lock:
                item,self.pending = self.pending,None
                if item is None:
                    self.running = False
                    return
            generation,doc = item
            try:
                saved = self.session.save(doc)
                self.events.put(('saved',generation,saved))
            except Exception as error:
                with self.lock:
                    if self.pending is None: self.pending = item
                    self.failure = error
                    self.running = False
                self.events.put(('error',generation,error))
                return

    def retry(self):
        with self.lock:
            self.failure = None
            self._start_locked()

    def discard(self):
        with self.lock:
            if self.running: raise AnnotationError('Wait for the active save before discarding.')
            self.pending = None
            self.failure = None

    @property
    def busy(self):
        with self.lock: return self.running or (self.pending is not None and self.failure is None)

    def close(self):
        with self.lock:
            if self.running or self.pending is not None: raise AnnotationError('Resolve unsaved annotations before closing.')
            self.closed = True
        self.executor.shutdown(wait=False)
