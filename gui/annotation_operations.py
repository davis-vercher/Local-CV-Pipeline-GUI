"""One coordinator bridges annotation transactions and existing tracking journals."""
from contextlib import contextmanager
from dataclasses import asdict
import threading
from uuid import uuid4

from annotation_models import AnnotationError
from annotation_store import AnnotationStore, identity
from image_models import ManifestError
from image_paths import safe_path


_local = threading.local()


@contextmanager
def owned(tracking, operation_id):
    previous = getattr(_local,'owner',None)
    _local.owner = (str(tracking.folder),operation_id)
    try: yield
    finally: _local.owner = previous


def current_owner(tracking):
    value = getattr(_local,'owner',None)
    return value[1] if value and value[0] == str(tracking.folder) else None


def guard(tracking):
    try:
        store = AnnotationStore(tracking)
        store.check_library_move()
        if not store.exists(): return
        pending = store.pending()
        if pending and pending['operation_id'] != current_owner(tracking):
            raise AnnotationError('An interrupted class operation needs recovery. Open Intake before changing this project.')
    except AnnotationError as error:
        raise ManifestError(str(error)) from error


def _folder_matches(root, cls):
    if cls is None: return False
    try:
        folder = safe_path(root,cls['relative_path'])
        return folder.is_dir() and list(identity(folder)) == list(cls['identity']) and cls['name'] in {p.name for p in folder.parent.iterdir()}
    except (OSError,ValueError,TypeError): return False


def _tracking_matches(state, mappings, intent, after):
    images = state.by_id()
    for image_id, path in intent['paths_before'].items():
        image = images.get(image_id)
        expected = intent['paths_after'].get(image_id) if after else path
        if expected is None:
            if image: return False
        elif not image or image.current_relative_path != expected: return False
    return mappings == intent['mappings_after' if after else 'mappings_before']


def recover_class_operation(tracking, root):
    """Explicit Intake entry only; never guesses a filesystem owner."""
    store = AnnotationStore(tracking)
    with tracking.operation_lock:
        if not store.exists(): return
        if store.restore_path.exists(): store.recover_restore()
        marker = store.lifecycle()
        if marker['state'] == 'initializing': store.initialize(root)
        intent = store.pending()
        if not intent: return
        state = tracking.load_manifest()
        if state.pending_operation:
            if state.pending_operation['operation_id'] != intent['operation_id']:
                raise AnnotationError('Tracking and annotation journals refer to different operations. Preserve both.')
            from image_tracking import recover
            state = recover(tracking,root)
        mappings = tracking.load_mappings()
        kind = intent['kind']
        if kind == 'create':
            target = safe_path(root,intent['after']['relative_path'])
            before_ok = not target.exists()
            after_ok = bool(intent['after'].get('identity')) and _folder_matches(root,intent['after'])
        else:
            before_ok = _folder_matches(root,intent['before']) and _tracking_matches(state,mappings,intent,False)
            after_ok = ((_folder_matches(root,intent['after']) if kind == 'rename'
                         else not safe_path(root,intent['before']['relative_path']).exists())
                        and _tracking_matches(state,mappings,intent,True))
        if before_ok == after_ok:
            raise AnnotationError('Class recovery is ambiguous. Preserve the folder and annotation records; restore the expected folder before retrying.')
        chosen = after_ok
        if intent.get('phase') == 'annotations_committed' and intent.get('chosen_after') != chosen:
            raise AnnotationError('Committed class metadata conflicts with its folder. Preserve both for recovery.')
        store.apply_class_intent(intent,chosen)
        with store.connect(allow_intent=True) as db:
            cls = intent['after'] if chosen else intent['before']
            if cls:
                row = db.execute('SELECT * FROM classes WHERE class_id=?', (cls['class_id'],)).fetchone()
                if not row or (row['name'],row['relative_path'],bool(row['active'])) != (cls['name'],cls['relative_path'],cls['active']):
                    raise AnnotationError('Class registry verification failed. Recovery evidence was preserved.')
        store.clear_intent()
        try: store.checkpoint(force=True)
        except Exception: pass  # Stored backup status reports this without reversing the class commit.


def coordinate_class(tracking, root, old_name, new_name, callback, create=False):
    store = AnnotationStore(tracking)
    with tracking.operation_lock:
        if not store.exists(): return callback(None)
        guard(tracking)
        state = tracking.inspect_manifest()
        store.discover_new_classes(root)
        classes = store.classes()
        before = None if create else next((c for c in classes if c.active and c.name == old_name),None)
        if not create and (before is None or not store.class_available(before,root)):
            raise AnnotationError('Class folder identity changed. Resolve it before renaming/recycling.')
        before = asdict(before) if before else None
        if new_name is not None and any(c.active and c.name.casefold()==new_name.casefold() and
                                        (before is None or c.class_id!=before['class_id']) for c in classes):
            raise AnnotationError('Another class identity already uses this name. Resolve its existing or missing folder before reusing the name.')
        kind = 'create' if create else ('rename' if new_name is not None else 'recycle')
        after = (dict(class_id=str(uuid4()),name=new_name,relative_path=f'intake/sorted/{new_name}',identity=None,active=True)
                 if create else dict(before))
        if kind == 'rename': after.update(name=new_name,relative_path=f'intake/sorted/{new_name}')
        if kind == 'recycle': after['active'] = False
        prefix = f'intake/sorted/{old_name}/' if not create else ''
        paths = {i.image_id:i.current_relative_path for i in state.images
                 if prefix and i.current_relative_path.casefold().startswith(prefix.casefold())}
        if kind == 'recycle':
            surviving = {i.image_id for i in state.images} - paths.keys()
            refs = store.class_references(before['class_id']) & surviving
            if refs:
                raise AnnotationError(f'This class labels boxes on {len(refs)} surviving managed image(s). Relabel those boxes before recycling the class.')
        mappings = tracking.load_mappings()
        mappings_after = dict(mappings)
        if not create:
            mappings_after = {k:(new_name if v.casefold() == old_name.casefold() else v)
                              for k,v in mappings.items() if new_name is not None or v.casefold() != old_name.casefold()}
        operation_id = str(uuid4())
        intent = dict(operation_id=operation_id,kind=kind,phase='prepared',before=before,after=after,
                      paths_before=paths,paths_after=({key:f'intake/sorted/{new_name}/'+path.split('/')[-1]
                                                     for key,path in paths.items()} if kind=='rename' else {}),
                      mappings_before=mappings,mappings_after=mappings_after)
        store.put_intent(intent)
        with owned(tracking,operation_id):
            result = callback(operation_id)
            if create:
                intent['after']['identity'] = identity(safe_path(root,after['relative_path']))
                store.put_intent(intent)
            recover_class_operation(tracking,root)
        # Backup failures are surfaced by the UI/checkpoint service, not as failed class mutations.
        return result
