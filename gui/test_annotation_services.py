from contextlib import closing
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock
from PIL import Image

from app_models import AppState
from app_storage import StateStore
from annotation_models import AnnotationError, AnnotationConflict, BoundingBox
from annotation_services import open_editor, annotation_progress, SaveQueue
from annotation_store import AnnotationStore, identity
from annotation_operations import recover_class_operation
from image_copy import fingerprint
from image_models import utc_now_iso, ManifestError
from image_store import read_json
from image_tracking import open_tracking
from intake_services import rename_class, create_class
from master_dataset_services import load_dataset, move_dataset_image
from project_services import move_library, scan_project, apply_scan_results
from test_dataset_support import make_dataset


class AnnotationServicesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.project,self.tracking,self.jpeg = make_dataset(self.folder)
        self.root = self.project.folder
        self.registry = StateStore(self.folder/'app-data')
        self.state = AppState(library_path=str(self.root.parent),projects=[self.project])
        self.registry.save(self.state)
        self.sessions = []

    def tearDown(self):
        for session in self.sessions: session.preview.close()
        self.temporary.cleanup()

    def entry(self,index=0,cls='Hog'):
        return load_dataset(self.tracking,self.root).get_class(cls).images[index]

    def editor(self,index=0,cls='Hog'):
        session = open_editor(self.tracking,self.root,self.entry(index,cls))
        self.sessions.append(session)
        return session

    def complete(self,session,boxes=True):
        box = BoundingBox.create(session.default_class.class_id,(1,2,90,60))
        return session.save(replace(session.document,boxes=(box,) if boxes else (),state='complete',completed_at=utc_now_iso()))

    def test_read_only_views_do_not_initialize_annotations(self):
        before = {p.name:p.read_bytes() for p in self.tracking.folder.iterdir()}
        progress = annotation_progress(self.tracking,self.root)
        self.assertEqual((progress.total,progress.complete),(3,0))
        session = self.editor()
        self.assertFalse(session.store.path.exists())
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.tracking.folder.iterdir()})

    def test_multiple_labels_default_and_atomic_completion(self):
        session = self.editor()
        deer = next(c for c in session.classes if c.name=='Deer')
        boxes = (BoundingBox.create(session.default_class.class_id,(1,1,20,20)),
                 BoundingBox.create(deer.class_id,(25,2,70,60)))
        saved = session.save(replace(session.document,boxes=boxes,state='complete',completed_at=utc_now_iso()))
        self.assertEqual(session.store.load_document(saved.image_id).boxes,boxes)
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)
        self.assertEqual(session.default_class.name,'Hog')
        empty = session.save(replace(saved,boxes=(),state='in_progress',completed_at=None))
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,0)
        self.assertEqual(session.store.load_document(empty.image_id).state,'in_progress')
        self.complete(session,False)
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)

    def test_revision_conflict_and_transaction_failure_keep_saved_data(self):
        session = self.editor()
        saved = self.complete(session)
        with self.assertRaises(AnnotationConflict): session.store.save_document(saved,0,session.token)
        other_class = next(c for c in session.classes if c.name=='Deer')
        invalid = replace(saved,boxes=(replace(saved.boxes[0],class_id='00000000-0000-4000-8000-000000000001'),))
        with self.assertRaises(AnnotationError): session.store.save_document(invalid,saved.revision,session.token)
        self.assertEqual(session.store.load_document(saved.image_id),saved)

    def test_source_change_and_missing_assigned_denominator(self):
        session = self.editor()
        saved = self.complete(session)
        path = self.root/session.entry.relative_path
        path.write_bytes(self.jpeg+b'changed')
        with self.assertRaises(AnnotationConflict): session.save(saved)
        self.assertEqual(session.store.load_document(saved.image_id),saved)
        path.unlink()
        progress = annotation_progress(self.tracking,self.root)
        self.assertEqual((progress.total,progress.complete,progress.unavailable),(3,0,1))

    def test_failed_shape_insert_rolls_back_document_and_preserves_other_image(self):
        first = self.editor()
        saved = self.complete(first)
        second = self.editor(1)
        # A shape UUID is unique across the store; failure occurs after the document insert.
        with self.assertRaises(AnnotationError):
            second.save(replace(second.document,boxes=saved.boxes,state='in_progress'))
        self.assertIsNone(second.store.load_document(second.entry.image_id))
        self.assertEqual(first.store.load_document(saved.image_id),saved)

    def test_image_move_keeps_box_class_and_changes_future_default(self):
        session = self.editor()
        saved = self.complete(session)
        move_dataset_image(self.tracking,self.root,session.entry,'Deer')
        new = self.editor(0,'Deer')
        self.assertEqual(new.document.boxes,saved.boxes)
        self.assertEqual(new.document.state,'complete')
        self.assertEqual(new.default_class.name,'Deer')
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)

    def test_class_rename_updates_cross_folder_labels_and_preserves_completion(self):
        session = self.editor()
        saved = self.complete(session)
        move_dataset_image(self.tracking,self.root,session.entry,'Deer')
        rename_class(self.root/'intake/sorted','Hog','Hogs',self.tracking)
        classes = session.store.classes()
        self.assertEqual(next(c for c in classes if c.class_id==saved.boxes[0].class_id).name,'Hogs')
        doc = session.store.load_document(saved.image_id)
        self.assertEqual((doc.state,doc.completed_at,doc.boxes),(saved.state,saved.completed_at,saved.boxes))
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)

    def test_class_creation_and_surviving_reference_recycle_guard(self):
        from annotation_operations import coordinate_class
        session = self.editor()
        self.complete(session)
        create_class(self.root/'intake/sorted','Person',self.tracking)
        self.assertIn('Person',[c.name for c in session.store.classes()])
        self.assertEqual(self.tracking.load_mappings(),{})
        move_dataset_image(self.tracking,self.root,session.entry,'Deer')
        with self.assertRaisesRegex(AnnotationError,'surviving'):
            coordinate_class(self.tracking,self.root,'Hog',None,lambda operation:None)
        self.assertTrue((self.root/'intake/sorted/Hog').is_dir())

    def test_class_journal_restart_after_physical_success_does_not_repeat_move(self):
        session = self.editor()
        saved = self.complete(session)
        with mock.patch.object(AnnotationStore,'apply_class_intent',side_effect=OSError('commit interrupted')):
            with self.assertRaises(OSError): rename_class(self.root/'intake/sorted','Hog','Hogs',self.tracking)
        self.assertTrue((self.root/'intake/sorted/Hogs').is_dir())
        with self.assertRaises(AnnotationError): session.store.load_document(saved.image_id)
        open_tracking(self.tracking,self.root)
        self.assertIsNone(session.store.pending())
        self.assertEqual(session.store.load_document(saved.image_id).state,'complete')
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)

    def test_missing_database_is_unavailable_and_registry_marker_survives_stale_cache_save(self):
        stale = self.registry.load()
        session = self.editor()
        self.complete(session)
        self.registry.save(stale)
        loaded = self.registry.load().projects[0]
        self.assertEqual(loaded.annotation_storage_state,'initialized')
        session.store.path.unlink()
        progress = annotation_progress(self.tracking,self.root)
        self.assertFalse(progress.available)
        with self.assertRaises(AnnotationError): session.store.initialize(self.root)
        self.assertFalse(session.store.path.exists())

    def test_backups_restore_rotate_and_reject_newer_primary(self):
        session = self.editor()
        first = self.complete(session)
        store = session.store
        for _ in range(4): store.checkpoint(force=True)
        self.assertEqual(len(store.backups()),3)
        chosen = store.backups()[0]['path']
        session.save(replace(first,boxes=(),state='in_progress',completed_at=None))
        token = store.token()
        store.restore(chosen)
        self.assertEqual(store.load_document(first.image_id).boxes,first.boxes)
        self.assertNotEqual(store.token(),token)
        with self.assertRaises(AnnotationConflict): store.save_document(first,first.revision,token)
        with closing(sqlite3.connect(store.path)) as db: db.execute('PRAGMA user_version=99')
        before = store.path.read_bytes()
        with self.assertRaisesRegex(AnnotationError,'downgraded'): store.restore(chosen)
        self.assertEqual(before,store.path.read_bytes())

    def test_backup_failure_preserves_previous_snapshot_and_saved_edit(self):
        session = self.editor()
        self.complete(session)
        store = session.store
        good = store.checkpoint(force=True)
        before = good.read_bytes()
        with mock.patch.object(AnnotationStore,'validate_database',side_effect=AnnotationError('bad snapshot')):
            with self.assertRaises(AnnotationError): store.checkpoint(force=True)
        self.assertEqual(before,good.read_bytes())
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)

    def test_bounded_save_queue_coalesces_and_keeps_latest(self):
        session = self.editor()
        self.complete(session)
        queue_ = SaveQueue(session)
        entered,release = threading.Event(),threading.Event()
        original = session.save
        calls = []
        def slow(doc):
            calls.append(doc)
            entered.set()
            release.wait(5)
            return original(doc)
        try:
            with mock.patch.object(session,'save',side_effect=slow):
                base = replace(session.document,state='in_progress',completed_at=None)
                queue_.submit(1,base)
                self.assertTrue(entered.wait(3))
                for generation in range(2,31):
                    box = BoundingBox.create(session.default_class.class_id,(1,1,generation+10,60))
                    queue_.submit(generation,replace(base,boxes=(box,)))
                self.assertEqual(queue_.pending[0],30)
                release.set()
                deadline = time.monotonic()+10
                while queue_.busy and time.monotonic()<deadline: time.sleep(.01)
            self.assertEqual(len(calls),2)
            self.assertEqual(session.store.load_document(base.image_id).boxes[0].coordinates[2],40)
            self.assertIsNone(queue_.failure)
        finally:
            release.set()
            queue_.close()

    def test_all_exif_orientations_use_full_resolution_geometry(self):
        for orientation in range(1,9):
            entry = self.entry()
            path = self.root/entry.relative_path
            image = Image.new('RGB',(120,80))
            exif = image.getexif()
            exif[274] = orientation
            image.save(path,'JPEG',exif=exif)
            image.close()
            state = self.tracking.load_manifest()
            record = state.by_id()[entry.image_id]
            record.sha256 = fingerprint(path)
            record.encoded_size_bytes = path.stat().st_size
            self.tracking.save_manifest(state)
            session = open_editor(self.tracking,self.root,self.entry(),(20,20))
            try:
                self.assertEqual((session.document.source.width,session.document.source.height),
                                 (80,120) if orientation>=5 else (120,80))
                self.assertLessEqual(max(session.preview.size),20)
            finally: session.preview.close()

    def test_home_progress_and_library_move_preserve_completion(self):
        session = self.editor()
        saved = self.complete(session,False)
        result = scan_project(self.project,self.registry)
        apply_scan_results(self.state,self.registry,[result])
        self.assertEqual((self.project.annotation_total_images,self.project.annotation_complete_images),(3,1))
        destination_parent = self.folder/'new-parent'
        destination_parent.mkdir()
        ids = {c.class_id for c in session.store.classes()}
        move_library(self.state,self.registry,destination_parent)
        self.root = self.project.folder
        self.assertEqual(ids,{c.class_id for c in session.store.classes()})
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)
        self.assertEqual(session.store.load_document(saved.image_id).completed_at,saved.completed_at)

    def test_cross_drive_copy_and_restart_between_rebinding_and_publication(self):
        from annotation_library import recover_library_move
        session = self.editor()
        saved = self.complete(session)
        parent = self.folder/'copied-parent'
        parent.mkdir()
        original_root = self.root
        original_save = self.registry.save
        def interrupt(state):
            raise SystemExit('simulated power loss before path publication')
        with mock.patch('annotation_library._same_volume',return_value=False), mock.patch.object(self.registry,'save',side_effect=interrupt):
            with self.assertRaises(SystemExit): move_library(self.state,self.registry,parent)
        self.assertTrue(original_root.is_dir(),'Old source must survive until metadata commits')
        restart = self.registry.load()
        recover_library_move(restart,self.registry)
        self.root = restart.projects[0].folder
        self.assertFalse(original_root.exists())
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)
        self.assertEqual(session.store.load_document(saved.image_id).boxes,saved.boxes)
        self.assertFalse((self.registry.app_data_dir/'annotation_library_move.json').exists())

    def test_initialization_interrupted_before_database_creation_is_recoverable(self):
        session = self.editor()
        original = AnnotationStore._write_lifecycle
        def interrupted(store,marker):
            original(store,marker)
            if marker['state']=='initializing': raise SystemExit('power loss')
        with mock.patch.object(AnnotationStore,'_write_lifecycle',interrupted):
            with self.assertRaises(SystemExit): self.complete(session)
        self.assertFalse(session.store.path.exists())
        self.assertFalse(annotation_progress(self.tracking,self.root).available)
        open_tracking(self.tracking,self.root)
        self.assertTrue(session.store.path.exists())
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,0)

    def test_restore_interrupted_after_archiving_recovers_selected_snapshot(self):
        session = self.editor()
        saved = self.complete(session)
        store = session.store
        chosen = store.checkpoint(force=True)
        session.save(replace(saved,boxes=(),state='in_progress',completed_at=None))
        from annotation_store import move_exclusive as move
        def interrupt(source,target):
            move(source,target)
            if source==store.path: raise SystemExit('power loss after archive')
        with mock.patch('annotation_store.move_exclusive',side_effect=interrupt):
            with self.assertRaises(SystemExit): store.restore(chosen)
        self.assertTrue(store.restore_path.exists())
        open_tracking(self.tracking,self.root)
        self.assertEqual(store.load_document(saved.image_id).boxes,saved.boxes)
        self.assertFalse(store.restore_path.exists())

    def test_unsupported_shape_or_invalid_geometry_never_counts_as_complete(self):
        session = self.editor()
        saved = self.complete(session)
        with closing(sqlite3.connect(session.store.path)) as db, db:
            db.execute("UPDATE boxes SET type='future-shape'")
        before = session.store.path.read_bytes()
        self.assertFalse(annotation_progress(self.tracking,self.root).available)
        self.assertEqual(before,session.store.path.read_bytes())
        with closing(sqlite3.connect(session.store.path)) as db, db:
            db.execute("UPDATE boxes SET type='bbox',xmax=9999")
        self.assertFalse(annotation_progress(self.tracking,self.root).available)

    def test_committed_cleanup_receipt_does_not_replay_old_class_bindings(self):
        from annotation_library import recover_library_move
        session = self.editor()
        self.complete(session)
        original_root = self.root
        parent = self.folder/'copy-parent'
        parent.mkdir()
        with mock.patch('annotation_library._same_volume',return_value=False), mock.patch('annotation_library._remove_owned_tree',side_effect=OSError('busy')):
            move_library(self.state,self.registry,parent)
        self.root = self.project.folder
        self.assertTrue(original_root.exists())
        self.assertIsNotNone(self.state.library_cleanup_warning)
        rename_class(self.root/'intake/sorted','Hog','Hogs',self.tracking)
        recover_library_move(self.state,self.registry)
        self.assertFalse(original_root.exists())
        self.assertTrue((self.root/'intake/sorted/Hogs').is_dir())
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)

    def test_cleanup_preserves_new_files_added_to_old_copy(self):
        from annotation_library import recover_library_move
        session = self.editor()
        self.complete(session)
        original_root = self.root
        parent = self.folder/'copy-parent'
        parent.mkdir()
        with mock.patch('annotation_library._same_volume',return_value=False), mock.patch('annotation_library._remove_owned_tree',side_effect=OSError('busy')):
            move_library(self.state,self.registry,parent)
        added = original_root/'new-user-file.txt'
        added.write_text('preserve me',encoding='utf-8')
        recover_library_move(self.state,self.registry)
        self.assertEqual(added.read_text(encoding='utf-8'),'preserve me')
        self.assertIsNotNone(self.state.library_cleanup_warning)
        self.assertEqual(annotation_progress(self.tracking,self.project.folder).complete,1)

    def test_older_progress_snapshot_cannot_replace_newer_counts(self):
        old = scan_project(self.project,self.registry)
        session = self.editor()
        self.complete(session)
        current = scan_project(self.project,self.registry)
        apply_scan_results(self.state,self.registry,[current])
        self.assertTrue(self.project.annotation_stats_available)
        apply_scan_results(self.state,self.registry,[old])
        self.assertEqual(self.project.annotation_complete_images,1)
        self.assertTrue(self.project.annotation_stats_available)

    def test_missing_class_name_collision_is_rejected_before_filesystem_change(self):
        session = self.editor()
        self.complete(session)
        (self.root/'intake/sorted/Deer').rmdir()
        with self.assertRaisesRegex(AnnotationError,'already uses'):
            rename_class(self.root/'intake/sorted','Hog','Deer',self.tracking)
        self.assertTrue((self.root/'intake/sorted/Hog').is_dir())
        self.assertFalse((self.root/'intake/sorted/Deer').exists())
        self.assertIsNone(session.store.pending())

    def test_tracking_rebuild_resets_progress_without_reattaching_old_annotations(self):
        from image_reconciliation import rebuild
        session = self.editor()
        saved = self.complete(session)
        for _ in range(3): self.tracking.save_manifest(self.tracking.load_manifest())
        apply_scan_results(self.state,self.registry,[scan_project(self.project,self.registry)])
        self.assertEqual(self.project.annotation_complete_images,1)
        rebuilt,_ = rebuild(self.tracking,self.root)
        self.assertNotIn(saved.image_id,rebuilt.by_id())
        apply_scan_results(self.state,self.registry,[scan_project(self.project,self.registry)])
        self.assertEqual((self.project.annotation_total_images,self.project.annotation_complete_images),(3,0))
        self.assertEqual(session.store.load_document(saved.image_id),saved)

    def test_unresolved_existing_labels_can_be_repaired_one_box_at_a_time(self):
        session = self.editor()
        first = BoundingBox.create(session.default_class.class_id,(1,1,30,30))
        second = BoundingBox.create(session.default_class.class_id,(40,1,90,60))
        session.save(replace(session.document,boxes=(first,second),state='in_progress'))
        (self.root/'intake/sorted/Hog').rename(self.root/'intake/sorted/Hogs')
        state = self.tracking.load_manifest()
        for image in state.images: image.current_relative_path = image.current_relative_path.replace('/Hog/','/Hogs/')
        self.tracking.save_manifest(state)
        repaired = self.editor(0,'Hogs')
        first = replace(first,class_id=repaired.default_class.class_id)
        saved = repaired.save(replace(repaired.document,boxes=(first,second),state='in_progress'))
        self.assertEqual(saved.boxes[0].class_id,repaired.default_class.class_id)
        with self.assertRaisesRegex(AnnotationError,'unavailable'):
            repaired.save(replace(saved,state='complete',completed_at=utc_now_iso()))
        second = replace(second,class_id=repaired.default_class.class_id)
        repaired.save(replace(saved,boxes=(first,second),state='complete',completed_at=utc_now_iso()))
        self.assertEqual(annotation_progress(self.tracking,self.root).complete,1)


if __name__=='__main__': unittest.main()
