"""Recoverable library relocation with annotation class-folder rebinding."""
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
import os
import shutil
from uuid import uuid4

from annotation_models import AnnotationError, AnnotationClass
from annotation_store import AnnotationStore, identity
from image_paths import is_reparse, safe_path, relative_path
from image_store import ImageStore, atomic_json_write, read_json


def _intent_path(store): return store.app_data_dir / 'annotation_library_move.json'


def _verify_roots(intent):
    for key in ('source','destination','staging'):
        safe_path(Path(intent[key]),'__path_check__')
    for record in intent['projects']:
        relative_path(record['name'])
        if '/' in record['name']: raise AnnotationError('A recorded project is not a direct library child.')
    source,destination,staging = (Path(intent[k]).resolve() for k in ('source','destination','staging'))
    if source==destination or source in destination.parents or destination in source.parents:
        raise AnnotationError('Unsafe recorded library roots. Preserve the move intent for recovery.')
    if staging.parent!=destination.parent or staging.name!=f'.ov-move-{intent["operation_id"][:8]}':
        raise AnnotationError('Unsafe library staging path.')
    for path in (source,destination,staging):
        if path.exists() and is_reparse(path): raise AnnotationError('A recorded library root became a filesystem link.')
    return source,destination,staging


def _tree_files(root):
    result = {}
    for base,directories,files in os.walk(root,followlinks=False):
        for name in (*directories,*files):
            if is_reparse(Path(base)/name):
                raise AnnotationError('A library contains an unsafe filesystem link. Preserve it for review.')
        for name in files:
            path = Path(base)/name
            info = path.stat()
            result[path.relative_to(root).as_posix()] = [info.st_size,info.st_mtime_ns]
    return result


def _remove_owned_tree(path, parent, expected_identity, expected_files):
    """Verify absolute target and object identity before any recursive cleanup."""
    path,parent = path.resolve(),parent.resolve()
    if path.parent!=parent or path==parent or is_reparse(path) or list(identity(path))!=list(expected_identity):
        raise AnnotationError('Library cleanup target changed. Existing files were preserved.')
    current = _tree_files(path)
    if any(name not in expected_files or value!=expected_files[name] for name,value in current.items()):
        raise AnnotationError('Files changed in the old library copy. It was preserved for review.')
    shutil.rmtree(path)


def _stores(state,store):
    return {p.project_id:AnnotationStore(ImageStore(p.project_id,store.app_data_dir)) for p in state.projects}


def _same_volume(source,parent): return source.stat().st_dev == parent.stat().st_dev


def move_library_with_annotations(state,store,new_parent):
    from project_services import LIBRARY_NAME, _copy_tree_verified
    source = Path(state.library_path).resolve()
    destination = new_parent / LIBRARY_NAME
    operation_id = str(uuid4())
    staging = new_parent / f'.ov-move-{operation_id[:8]}'
    stores = _stores(state,store)
    with ExitStack() as stack:
        for key in sorted(stores): stack.enter_context(stores[key].lock)
        records = []
        for project in state.projects:
            annotations = stores[project.project_id]
            if annotations.exists():
                annotations.tracking.inspect_manifest()
                with annotations.connect(): pass
                classes = [asdict(c) for c in annotations.classes() if c.active]
                for cls in classes:
                    if not annotations.class_available(AnnotationClass(**cls),project.folder):
                        raise AnnotationError('Resolve unavailable class folders before moving the library.')
            else: classes = []
            records.append(dict(project_id=project.project_id,name=project.name,classes=classes))
        intent = dict(operation_id=operation_id,source=str(source),destination=str(destination),staging=str(staging),
                      source_identity=identity(source),destination_identity=None,staging_identity=None,
                      source_files=_tree_files(source),destination_files=None,
                      same_volume=_same_volume(source,new_parent),phase='prepared',projects=records)
        atomic_json_write(_intent_path(store),intent)
        try:
            if intent['same_volume']:
                source.rename(destination)
            else:
                _copy_tree_verified(source,staging)
                intent['staging_identity'] = identity(staging)
                atomic_json_write(_intent_path(store),intent)
                staging.rename(destination)
            intent.update(phase='published',destination_identity=identity(destination),destination_files=_tree_files(destination))
            atomic_json_write(_intent_path(store),intent)
            _finish(state,store,intent,stores)
        except Exception:
            if intent['phase']!='committed':
                _rollback(state,store,intent,stores)
            raise
    return destination


def _publish_paths(state,root):
    state.library_path = str(root)
    for project in state.projects: project.path = str(root/project.name)


def _finish(state,store,intent,stores):
    source,destination,staging = _verify_roots(intent)
    expected = intent['destination_identity'] or (intent['source_identity'] if intent['same_volume'] else intent['staging_identity'])
    if not destination.is_dir() or expected is None or list(identity(destination))!=list(expected):
        raise AnnotationError('Published library identity is uncertain; preserve both locations for recovery.')
    if intent['phase']!='committed':
        for record in intent['projects']:
            annotations = stores[record['project_id']]
            if record['classes']:
                annotations.rebind(destination/record['name'],record['classes'],intent['operation_id'])
        _publish_paths(state,destination)
        store.save(state)
        intent.update(phase='committed',destination_identity=identity(destination))
        atomic_json_write(_intent_path(store),intent)
        for annotations in stores.values():
            if annotations.exists():
                try: annotations.checkpoint(force=True)
                except Exception: pass  # The annotation tool exposes the persisted backup error.
    elif Path(state.library_path).resolve()!=destination:
        raise AnnotationError('Committed move receipt conflicts with the active library root.')
    if not intent['same_volume'] and source.exists():
        try: _remove_owned_tree(source,source.parent,intent['source_identity'],intent['source_files'])
        except (OSError,AnnotationError) as error:
            state.library_cleanup_warning = f'Library moved; old copy retained at {source}. Cleanup needs review: {error}'
            try: store.save(state)
            except OSError: pass
            return  # Committed library stays usable; startup can retry cleanup only.
    if state.library_cleanup_warning:
        state.library_cleanup_warning = None
        store.save(state)
    _intent_path(store).unlink(missing_ok=True)


def _rollback(state,store,intent,stores):
    source,destination,staging = _verify_roots(intent)
    if intent['same_volume'] and not source.exists() and destination.exists():
        if list(identity(destination))!=list(intent['source_identity']):
            raise AnnotationError('Rollback destination belongs to another object. Preserve move intent.')
        destination.rename(source)
    if not source.is_dir() or list(identity(source))!=list(intent['source_identity']):
        raise AnnotationError('Original library cannot be verified for rollback.')
    for record in intent['projects']:
        if record['classes']: stores[record['project_id']].rebind(source/record['name'],record['classes'],intent['operation_id'])
    _publish_paths(state,source)
    store.save(state)
    if not intent['same_volume'] and destination.exists():
        if intent['destination_identity'] is None: raise AnnotationError('Unrecorded destination must be reviewed before cleanup.')
        if intent['destination_files'] is None: raise AnnotationError('Destination contents are uncertain; preserve the copy.')
        _remove_owned_tree(destination,destination.parent,intent['destination_identity'],intent['destination_files'])
    if staging.exists():
        if intent['staging_identity'] is None: raise AnnotationError('Unrecorded staging folder was preserved for review.')
        _remove_owned_tree(staging,staging.parent,intent['staging_identity'],intent['source_files'])
    _intent_path(store).unlink(missing_ok=True)


def recover_library_move(state,store):
    path = _intent_path(store)
    if not path.exists(): return
    intent = read_json(path)
    source,destination,staging = _verify_roots(intent)
    stores = _stores(state,store)
    if intent['phase']!='committed' and {r['project_id'] for r in intent['projects']} != set(stores):
        raise AnnotationError('Project registry differs from recorded library move. Preserve all locations.')
    with ExitStack() as stack:
        for key in sorted(stores): stack.enter_context(stores[key].lock)
        if intent['phase']=='committed': _finish(state,store,intent,stores)
        elif destination.exists():
            expected = intent['destination_identity'] or (intent['source_identity'] if intent['same_volume'] else intent['staging_identity'])
            if expected is None or list(identity(destination))!=list(expected):
                raise AnnotationError('Destination ownership is uncertain; recovery preserved the library.')
            intent['destination_identity'] = expected
            _finish(state,store,intent,stores)
        elif source.exists(): _rollback(state,store,intent,stores)
        else: raise AnnotationError('Neither recorded library root is available. Restore it before recovery.')
