from __future__ import annotations
import hashlib
import json
from collections import namedtuple
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest import mock
from uuid import UUID
from PIL import Image
from intake_services import *
from image_models import UnsupportedManifest, LegacyManifest
from image_tracking import recover, open_tracking
from image_reconciliation import reconcile
from image_naming import capacity
from image_copy import fingerprint, READ_SIZE

shutil_disk_usage = namedtuple('shutil_disk_usage', 'total used free')

def make_jpeg(path, color=(20,40,60)):
    Image.new('RGB', (12,8), color).save(path, 'JPEG', quality=90)
    return path.read_bytes()

class IntakeServicesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        self.unsorted, self.sorted_folder = ensure_intake_structure(self.project)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.store = IntakeStore('project-id', self.root / 'app-data')
        self.manifest = self.store.initialize()
    def tearDown(self): self.temporary.cleanup()
    def import_images(self, count=1):
        for i in range(count): make_jpeg(self.source / f'photo{i}.jpeg', (i,40,60))
        result = copy_discovery(discover_source(self.source, self.unsorted, store=self.store), self.store, self.manifest)
        self.assertIsNone(result.systemic_error)
        return result

    def test_structure_creation_is_idempotent_and_preserves_contents(self) -> None:
        marker = self.unsorted / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        second_unsorted, second_sorted = ensure_intake_structure(self.project)
        self.assertEqual((second_unsorted, second_sorted), (self.unsorted, self.sorted_folder))
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_discovery_is_recursive_case_insensitive_and_validates_content(self) -> None:
        nested = self.source / "Nested"
        nested.mkdir()
        original = make_jpeg(nested / "Photo.JPG")
        (self.source / "fake.jpeg").write_text("not an image", encoding="utf-8")
        (self.source / "ignored.png").write_bytes(original)
        result = discover_source(self.source, self.unsorted)
        self.assertEqual([item.source_relative_path for item in result.valid], [str(Path("Nested") / "Photo.JPG")])
        self.assertEqual(result.invalid, ["fake.jpeg"])
        self.assertEqual((nested / "Photo.JPG").read_bytes(), original)
        self.assertEqual(list(self.unsorted.iterdir()), [])

    def test_discovery_skips_hidden_entries_as_one_entry_each(self) -> None:
        hidden = self.source / ".hidden"
        hidden.mkdir()
        make_jpeg(hidden / "inside.jpg")
        make_jpeg(self.source / ".secret.jpg")
        make_jpeg(self.source / "visible.jpg")
        result = discover_source(self.source, self.unsorted)
        self.assertEqual(result.hidden_or_system_skipped, 2)
        self.assertEqual([item.source_relative_path for item in result.valid], ["visible.jpg"])

    def test_discovery_rejects_overlapping_source_and_destination(self) -> None:
        with self.assertRaises(IntakeValidationError):
            discover_source(self.project, self.unsorted)

    def test_free_space_check_reports_required_and_available(self) -> None:
        usage = shutil_disk_usage(total=100, used=95, free=5)
        with mock.patch("intake_services.shutil.disk_usage", return_value=usage):
            with self.assertRaisesRegex(IntakeValidationError, "Required: 10 bytes. Available: 5 bytes"):
                require_destination_space(self.unsorted, 10)
            self.assertEqual(require_destination_space(self.unsorted, 5), 5)

    def test_mapping_exclusivity_is_enforced(self) -> None:
        with self.assertRaises(MappingError):
            self.store.save_mappings({"0": "Hog", "1": "hog"})

    def test_class_validation_discovery_and_case_only_rename(self) -> None:
        hog = create_class(self.sorted_folder, "hog")
        renamed = rename_class(self.sorted_folder, "hog", "Hog")
        self.assertEqual(hog.name, "hog")
        self.assertTrue(renamed.is_dir())
        self.assertEqual(renamed.name, "Hog")
        self.assertEqual(discover_classes(self.sorted_folder), ["Hog"])
        for invalid in ("", "A" * 26, "bad/name", "trailing.", " CON", "COM1.txt"):
            with self.subTest(invalid=invalid), self.assertRaises(IntakeValidationError):
                validate_class_name(invalid, self.sorted_folder)

    def test_recycle_failure_never_falls_back_to_permanent_deletion(self) -> None:
        folder = create_class(self.sorted_folder, "Keep Me")
        make_jpeg(folder / "image.jpg")
        with mock.patch("send2trash.send2trash", side_effect=OSError("recycle unavailable")):
            with self.assertRaises(OSError):
                recycle_class(self.sorted_folder, "Keep Me")
        self.assertTrue(folder.is_dir())
        self.assertTrue((folder / "image.jpg").is_file())

    def test_available_name_is_case_insensitive(self) -> None:
        (self.unsorted / "Photo.JPG").write_bytes(b"existing")
        self.assertEqual(available_name(self.unsorted, "photo.jpg"), "photo_1.jpg")

    def test_import_identity_hash_bytes_provenance_and_equal_content(self):
        original = make_jpeg(self.source / 'a.jpeg')
        (self.source / 'b.JPG').write_bytes(original)
        discovery = discover_source(self.source, self.unsorted, store=self.store)
        self.assertEqual(self.store.load_manifest().next_filename_sequence, 1)
        self.assertEqual(list(self.unsorted.iterdir()), [])
        result = copy_discovery(discovery, self.store, self.manifest)
        self.assertEqual((result.copied, result.renamed_count), (2, 2))
        loaded = self.store.load_manifest()
        self.assertEqual([i.current_name for i in loaded.items], ['IMG0000001.jpg', 'IMG0000002.jpg'])
        self.assertEqual(len({i.image_id for i in loaded.images}), 2)
        for image in loaded.images:
            self.assertEqual(UUID(image.image_id).version, 4)
            self.assertEqual(image.sha256, hashlib.sha256(original).hexdigest())
            self.assertEqual((self.project / image.current_relative_path).read_bytes(), original)
            self.assertEqual((image.width, image.height), (12, 8))
        self.assertEqual((self.source / 'a.jpeg').read_bytes(), original)

    def test_standard_sequence_continues_and_skips_whole_tree_names(self):
        elsewhere = self.project / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'img0000001.JPG').mkdir()
        self.import_images()
        self.assertEqual(self.manifest.items[0].current_name, 'IMG0000002.jpg')
        copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest)
        self.assertEqual(self.manifest.items[-1].current_name, 'IMG0000003.jpg')
        self.assertEqual(len(self.manifest.batches), 2)

    def test_exhaustion_preflight_does_not_copy_or_commit_batch(self):
        self.manifest.next_filename_sequence = 9_999_999
        self.store.save_manifest(self.manifest)
        make_jpeg(self.source / 'a.jpg')
        make_jpeg(self.source / 'b.jpg')
        result = copy_discovery(discover_source(self.source, self.unsorted, store=self.store), self.store, self.manifest)
        self.assertIn('exhausted', result.systemic_error)
        self.assertEqual((result.copied, len(self.store.load_manifest().batches)), (0, 0))
        self.assertFalse(list(self.unsorted.iterdir()))

    def test_source_inside_any_part_of_destination_project_is_rejected(self):
        folder = create_class(self.sorted_folder, 'Hog')
        make_jpeg(folder / 'a.jpg')
        for source in (self.project, self.sorted_folder, folder, self.project.parent):
            with self.subTest(source=source), self.assertRaises(IntakeValidationError):
                discover_source(source, self.unsorted)

    def test_cross_project_copy_gets_new_identity(self):
        self.import_images()
        other = self.root / 'other-project'
        other.mkdir()
        unsorted, _ = ensure_intake_structure(other)
        store = IntakeStore('other-id', self.root / 'app-data')
        state = store.initialize()
        result = copy_discovery(discover_source(self.unsorted, unsorted), store, state)
        self.assertEqual(result.copied, 1)
        self.assertNotEqual(state.items[0].image_id, self.manifest.items[0].image_id)
        self.assertEqual(state.items[0].sha256, self.manifest.items[0].sha256)

    def test_chunk_hashing_and_cancelled_partial_copy(self):
        original = make_jpeg(self.source / 'large.jpeg') + b'padding' * (READ_SIZE // 2)
        (self.source / 'large.jpeg').write_bytes(original)
        cancel = threading.Event()
        def progress(done, total, copied, size):
            if copied >= READ_SIZE:
                cancel.set()
        result = copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest, cancel, progress)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.copied, 0)
        self.assertFalse(list(self.unsorted.iterdir()))
        self.assertEqual(self.store.load_manifest().next_filename_sequence, 2)
        self.assertEqual(fingerprint(self.source / 'large.jpeg'), hashlib.sha256(original).hexdigest())
        cancel.clear()
        result = copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest)
        self.assertIsNone(result.systemic_error)
        self.assertEqual(self.manifest.items[0].current_name, 'IMG0000002.jpg')
        self.assertEqual((self.unsorted / 'IMG0000002.jpg').read_bytes(), original)

    def test_cancel_retains_only_completed_records(self):
        for name in ('a.jpg', 'b.jpg'):
            make_jpeg(self.source / name)
        cancel = threading.Event()
        def progress(done, total, copied, size):
            if done == 1:
                cancel.set()
        result = copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest, cancel, progress)
        self.assertEqual(result.copied, 1)
        self.assertTrue(result.cancelled)
        self.assertEqual(len(self.store.load_manifest().images), 1)

    def test_failure_to_persist_reservation_never_counts_a_copy(self):
        make_jpeg(self.source / 'a.jpg')
        with mock.patch.object(self.store, 'save_manifest', side_effect=OSError('disk unavailable')):
            result = copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest)
        self.assertEqual(result.copied, 0)
        self.assertIn('disk unavailable', result.systemic_error)
        self.assertFalse(list(self.unsorted.iterdir()))

    def test_sort_skip_undo_preserve_identity_and_sorted_record(self):
        self.import_images(2)
        original = {i.image_id: (i.sha256, i.assigned_filename) for i in self.manifest.images}
        first = self.manifest.items[0]
        skip_item(self.store, self.manifest, first)
        self.assertEqual(self.manifest.items[-1].image_id, first.image_id)
        create_class(self.sorted_folder, 'Hog')
        record = classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, first, 'Hog')
        self.assertEqual(len(self.store.load_manifest().images), 2)
        self.assertEqual(len(self.manifest.items), 1)
        restored, renamed = undo_classification(self.store, self.manifest, self.unsorted, record)
        self.assertFalse(renamed)
        self.assertEqual(self.manifest.queue[0], first.image_id)
        self.assertEqual(original, {i.image_id: (i.sha256, i.assigned_filename) for i in self.manifest.images})

    def test_collision_moves_allocate_standard_names_preserving_assigned_name(self):
        self.import_images()
        item = self.manifest.items[0]
        folder = create_class(self.sorted_folder, 'Hog')
        make_jpeg(folder / item.current_name)
        record = classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, item, 'Hog')
        self.assertTrue(record.renamed)
        self.assertEqual(record.moved_path.name, 'IMG0000002.jpg')
        make_jpeg(self.unsorted / record.moved_path.name)
        restored, renamed = undo_classification(self.store, self.manifest, self.unsorted, record)
        self.assertTrue(renamed)
        self.assertEqual((restored.current_name, restored.assigned_filename), ('IMG0000003.jpg', 'IMG0000001.jpg'))
        self.assertEqual(restored.image_id, item.image_id)

    def test_stale_controller_cannot_classify_same_uuid_twice(self):
        self.import_images()
        stale = self.manifest.items[0]
        create_class(self.sorted_folder, 'Hog')
        classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, stale, 'Hog')
        with self.assertRaises(StaleQueueItemError):
            classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, stale, 'Hog')
        self.assertEqual(len(self.store.load_manifest().images), 1)

    def test_class_rename_and_recycle_update_all_records_and_mapping(self):
        self.import_images()
        create_class(self.sorted_folder, 'hog')
        classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, self.manifest.items[0], 'hog')
        image_id = self.manifest.images[0].image_id
        self.store.save_mappings({'1': 'hog'})
        rename_class(self.sorted_folder, 'hog', 'Hog', self.store)
        state = self.store.load_manifest()
        self.assertIn('/Hog/', state.by_id()[image_id].current_relative_path)
        self.assertEqual(self.store.load_mappings(), {'1': 'Hog'})
        with mock.patch('send2trash.send2trash', side_effect=lambda path: shutil.rmtree(path)):
            recycle_class(self.sorted_folder, 'Hog', self.store)
        self.assertEqual(self.store.load_manifest().images, [])
        self.assertEqual(self.store.load_mappings(), {})

    def test_recycle_failure_preserves_identity_and_mapping(self):
        self.import_images()
        create_class(self.sorted_folder, 'Hog')
        classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, self.manifest.items[0], 'Hog')
        self.store.save_mappings({'1': 'Hog'})
        with mock.patch('send2trash.send2trash', side_effect=OSError('not available')):
            with self.assertRaises(OSError):
                recycle_class(self.sorted_folder, 'Hog', self.store)
        state = recover(self.store, self.project)
        self.assertEqual(len(state.images), 1)
        self.assertEqual(self.store.load_mappings(), {'1': 'Hog'})

    def test_move_save_failure_rolls_back_filesystem_and_identity(self):
        self.import_images()
        create_class(self.sorted_folder, 'Hog')
        save = self.store.save_manifest
        def fail_after_move(state):
            if state.pending_operation is None and state.images[0].lifecycle_state == 'sorted':
                raise OSError('simulated save failure')
            return save(state)
        with mock.patch.object(self.store, 'save_manifest', side_effect=fail_after_move):
            with self.assertRaises(OSError):
                classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, self.manifest.items[0], 'Hog')
        state = self.store.load_manifest()
        self.assertEqual(state.images[0].lifecycle_state, 'unsorted')
        self.assertTrue((self.project / state.images[0].current_relative_path).is_file())

    def test_backup_restores_corrupt_active_with_same_identities(self):
        self.import_images()
        expected = self.manifest.to_dict()
        self.store.manifest_path.write_text('{broken')
        self.assertEqual(self.store.load_manifest().to_dict(), expected)
        self.assertIsNotNone(self.store.recovery_notice)

    def test_legacy_and_newer_versions_never_fall_back_or_overwrite(self):
        for version, error in ((1, LegacyManifest), (99, UnsupportedManifest)):
            raw = json.dumps({'schema_version': version, 'project_id': 'project-id'})
            self.store.manifest_path.write_text(raw)
            with self.assertRaises(error):
                self.store.load_manifest()
            self.assertEqual(self.store.manifest_path.read_text(), raw)

    def test_strict_identity_hash_path_queue_and_sequence_validation(self):
        self.import_images()
        from copy import deepcopy
        raw = self.manifest.to_dict()
        changes = [lambda v: v['images'].append(deepcopy(v['images'][0])),
                   lambda v: v['images'][0].update(image_id='not UUID'),
                   lambda v: v['images'][0].update(sha256='F'*64),
                   lambda v: v['images'][0].update(current_relative_path='../escape.jpg'),
                   lambda v: v['images'][0].update(current_relative_path='C:/escape.jpg'),
                   lambda v: v.update(queue=[]), lambda v: v.update(next_filename_sequence=1)]
        for change in changes:
            invalid = deepcopy(raw)
            change(invalid)
            with self.subTest(invalid=invalid), self.assertRaises((ValueError, TypeError)):
                IntakeManifest.from_dict(invalid, 'project-id')

    def test_restart_after_finalization_commits_once(self):
        import image_tracking
        move = image_tracking.move_exclusive
        def stop_after_final(source, target):
            move(source, target)
            raise SystemExit('power loss')
        make_jpeg(self.source / 'a.jpg')
        with mock.patch('image_tracking.move_exclusive', side_effect=stop_after_final), self.assertRaises(SystemExit):
            copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest)
        recovered = recover(self.store, self.project)
        identity = recovered.images[0].image_id
        self.assertEqual(recover(self.store, self.project).images[0].image_id, identity)
        self.assertEqual(len(recovered.images), 1)

    def test_restart_after_uuid_intent_preserves_that_uuid(self):
        make_jpeg(self.source / 'a.jpg')
        save = self.store.save_manifest
        identities = []
        def stop_after_uuid(state):
            save(state)
            p = state.pending_operation
            if p and p['phase'] == 'identified':
                identities.append(p['record']['image_id'])
                raise SystemExit('power loss')
        with mock.patch.object(self.store, 'save_manifest', side_effect=stop_after_uuid), self.assertRaises(SystemExit):
            copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest)
        self.assertEqual(recover(self.store, self.project).images[0].image_id, identities[0])

    def test_refresh_reconnects_unique_move_without_rehashing_expected_path(self):
        self.import_images(2)
        moved = self.manifest.images[0]
        target = self.project / 'renamed.jpg'
        (self.project / moved.current_relative_path).rename(target)
        with mock.patch('image_reconciliation.fingerprint', wraps=fingerprint) as hashes:
            result = reconcile(self.store, self.project)
        self.assertIsNone(result.error)
        self.assertEqual(hashes.call_count, 1)
        self.assertEqual(len(result.reconciled), 1)
        self.assertEqual(self.store.load_manifest().by_id()[moved.image_id].current_relative_path, 'renamed.jpg')

    def test_refresh_preserves_equal_hash_ambiguity_and_reports_unknown_invalid(self):
        make_jpeg(self.source / 'a.jpg')
        (self.source / 'b.jpg').write_bytes((self.source / 'a.jpg').read_bytes())
        copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest)
        for index, image in enumerate(self.manifest.images):
            (self.project / image.current_relative_path).rename(self.project / f'unknown{index}.jpg')
        (self.project / 'bad.jpg').write_bytes(b'invalid')
        result = reconcile(self.store, self.project)
        self.assertEqual((result.total_images, result.unregistered_count), (0, 2))
        self.assertEqual(len(result.ambiguous), 1)
        self.assertEqual(len(self.store.load_manifest().images), 2)
        self.assertEqual(result.invalid, ['bad.jpg'])

    def test_refresh_removes_missing_and_never_adopts_manual_files(self):
        self.import_images()
        (self.project / self.manifest.images[0].current_relative_path).unlink()
        make_jpeg(self.project / 'manual.jpg', (200,0,0))
        result = reconcile(self.store, self.project)
        self.assertEqual((len(result.removed), result.unregistered_count), (1, 1))
        self.assertEqual(self.store.load_manifest().images, [])

    def test_cancelled_or_incomplete_refresh_changes_nothing(self):
        self.import_images()
        (self.project / self.manifest.images[0].current_relative_path).unlink()
        original = self.store.manifest_path.read_bytes()
        cancel = threading.Event()
        cancel.set()
        self.assertTrue(reconcile(self.store, self.project, cancel).cancelled)
        self.assertEqual(self.store.manifest_path.read_bytes(), original)
        with mock.patch('image_reconciliation.inventory', side_effect=PermissionError('access denied')):
            self.assertIn('access denied', reconcile(self.store, self.project).error)
        self.assertEqual(self.store.manifest_path.read_bytes(), original)

    def test_review_counts_managed_separately_from_unregistered(self):
        self.import_images()
        folder = create_class(self.sorted_folder, 'Hog')
        classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, self.manifest.items[0], 'Hog')
        make_jpeg(folder / 'manual.jpg')
        (folder / 'bad.jpg').write_bytes(b'bad')
        (folder / 'nested').mkdir()
        result = review_dataset(self.sorted_folder, {'1':'Hog'}, self.manifest)
        self.assertEqual((result.total_jpegs, len(result.unregistered), len(result.invalid), result.nested_folder_count), (1,1,1,1))

    def test_rebuild_preserves_names_recovers_direct_classes_and_unknown_provenance(self):
        make_jpeg(self.unsorted / 'custom.jpeg')
        folder = create_class(self.sorted_folder, 'Hog')
        make_jpeg(folder / 'IMG0000088.jpg')
        (folder / 'nested').mkdir()
        make_jpeg(folder / 'nested' / 'ignored.jpg')
        state, omitted = repair_manifest(self.store, self.unsorted)
        self.assertEqual((len(state.images), len(state.items), state.next_filename_sequence), (2,1,89))
        self.assertTrue(all(i.provenance_status == 'recovered' and i.original_source_filename is None for i in state.images))
        self.assertEqual(state.items[0].current_name, 'custom.jpeg')
        self.assertEqual(len(omitted), 1)

    def test_image_details_has_full_digest_and_read_only_read_model(self):
        self.import_images()
        image = self.manifest.items[0]
        before = self.store.manifest_path.read_bytes()
        details = dict(image_details(image))
        self.assertEqual(details['SHA-256 (encoded file bytes)'], image.sha256)
        self.assertEqual(details['UUID'], image.image_id)
        self.assertEqual(self.store.manifest_path.read_bytes(), before)

    def test_restart_after_reservation_and_staging_is_idempotent(self):
        for phase in ('reserved', 'ready'):
            with self.subTest(phase=phase):
                make_jpeg(self.source / 'a.jpg')
                save = self.store.save_manifest
                def crash(state):
                    save(state)
                    if state.pending_operation and state.pending_operation['phase'] == phase:
                        raise SystemExit('interrupted')
                with mock.patch.object(self.store, 'save_manifest', side_effect=crash), self.assertRaises(SystemExit):
                    copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest)
                state = recover(self.store, self.project)
                self.assertIsNone(state.pending_operation)
                self.assertEqual(len(state.images), 0 if phase == 'reserved' else 1)
                self.assertEqual(recover(self.store, self.project).to_dict(), state.to_dict())
                self.manifest.sync(state)

    def test_restart_after_sort_and_recycle_finishes_tracking_cleanup(self):
        import image_tracking
        self.import_images()
        image_id = self.manifest.items[0].image_id
        create_class(self.sorted_folder, 'Hog')
        move = image_tracking.move_exclusive
        def crash_move(source, target):
            move(source, target)
            raise SystemExit('interrupted')
        with mock.patch('image_tracking.move_exclusive', side_effect=crash_move), self.assertRaises(SystemExit):
            classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, self.manifest.items[0], 'Hog')
        state = recover(self.store, self.project)
        self.assertEqual(state.by_id()[image_id].lifecycle_state, 'sorted')
        self.assertEqual(state.queue, [])
        def crash_recycle(path):
            shutil.rmtree(path)
            raise SystemExit('interrupted')
        with mock.patch('send2trash.send2trash', side_effect=crash_recycle), self.assertRaises(SystemExit):
            recycle_class(self.sorted_folder, 'Hog', self.store)
        self.assertEqual(recover(self.store, self.project).images, [])

    def test_restart_during_case_only_class_rename_restores_original_paths(self):
        import image_tracking
        self.import_images()
        create_class(self.sorted_folder, 'hog')
        classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, self.manifest.items[0], 'hog')
        self.store.save_mappings({'1': 'hog'})
        move = image_tracking.move_exclusive
        def crash_temporary(source, target):
            move(source, target)
            raise SystemExit('interrupted')
        with mock.patch('image_tracking.move_exclusive', side_effect=crash_temporary), self.assertRaises(SystemExit):
            rename_class(self.sorted_folder, 'hog', 'Hog', self.store)
        state = recover(self.store, self.project)
        self.assertIn('/hog/', state.images[0].current_relative_path)
        self.assertEqual(self.store.load_mappings(), {'1': 'hog'})

    def test_backup_write_failure_stops_before_copy_and_preserves_sequence(self):
        import image_store
        make_jpeg(self.source / 'a.jpg')
        write = image_store.atomic_json_write
        def fail_backup(path, value):
            if path == self.store.backup_path and value.get('pending_operation'):
                raise OSError('backup unavailable')
            return write(path, value)
        with mock.patch('image_store.atomic_json_write', side_effect=fail_backup):
            result = copy_discovery(discover_source(self.source, self.unsorted), self.store, self.manifest)
        self.assertEqual(result.copied, 0)
        self.assertIn('backup unavailable', result.systemic_error)
        self.assertFalse(list(self.unsorted.iterdir()))
        state = recover(self.store, self.project)
        self.assertEqual(state.next_filename_sequence, 2)

    def test_refresh_backup_failure_precedes_authoritative_commit(self):
        self.import_images()
        (self.project / self.manifest.items[0].current_relative_path).unlink()
        original_ids = [i.image_id for i in self.manifest.images]
        import image_store
        write = image_store.atomic_json_write
        failed = False
        def fail_once(path, value):
            nonlocal failed
            if path == self.store.backup_path and not failed:
                failed = True
                raise OSError('backup failed')
            return write(path, value)
        with mock.patch('image_store.atomic_json_write', side_effect=fail_once):
            result = reconcile(self.store, self.project)
        self.assertIsNotNone(result.error)
        self.assertEqual([i.image_id for i in self.store.load_manifest().images], original_ids)

    def test_duplicate_json_keys_and_both_corrupt_manifests_block_changes(self):
        raw = '{"schema_version":2,"schema_version":2}'
        self.store.manifest_path.write_text(raw)
        self.store.backup_path.write_text(raw)
        with self.assertRaises(ManifestError):
            self.store.load_manifest()

    def test_refresh_does_not_follow_reparse_directories(self):
        from image_paths import is_reparse
        external = self.project / 'linked-directory'
        external.mkdir()
        make_jpeg(external / 'never-visit.jpg')
        with mock.patch('image_paths.is_reparse', side_effect=lambda path: path == external or is_reparse(path)):
            result = reconcile(self.store, self.project)
        self.assertIsNone(result.error)
        self.assertEqual(result.unregistered_count, 0)
        self.assertEqual(len(result.warnings), 1)

    def test_rebuild_cancel_does_not_publish_partial_records(self):
        make_jpeg(self.unsorted / 'manual.jpg')
        original = self.store.manifest_path.read_bytes()
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            repair_manifest(self.store, self.unsorted, cancel)
        self.assertEqual(self.store.manifest_path.read_bytes(), original)

    def test_parallel_imports_use_one_project_lock_and_unique_sequences(self):
        make_jpeg(self.source / 'a.jpg')
        discovery = discover_source(self.source, self.unsorted)
        other_store = IntakeStore('project-id', self.root / 'app-data')
        results = []
        def run(store):
            results.append(copy_discovery(discovery, store, store.load_manifest()))
        threads = [threading.Thread(target=run, args=(store,)) for store in (self.store, other_store)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(10)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r.copied == 1 and not r.systemic_error for r in results))
        state = self.store.load_manifest()
        self.assertEqual(len({i.image_id for i in state.images}), 2)
        self.assertEqual({i.current_name for i in state.images}, {'IMG0000001.jpg', 'IMG0000002.jpg'})

    def test_source_failure_continues_and_persists_batch_outcome(self):
        make_jpeg(self.source / 'a.jpg')
        make_jpeg(self.source / 'b.jpg')
        discovery = discover_source(self.source, self.unsorted)
        (self.source / 'a.jpg').unlink()
        result = copy_discovery(discovery, self.store, self.manifest)
        self.assertEqual((result.copied, len(result.failed)), (1, 1))
        self.assertIsNone(result.systemic_error)
        self.assertEqual(self.store.load_manifest().batches[0]['failed'], 1)

    def test_hash_fixtures_include_empty_exact_and_partial_chunks(self):
        for size in (0, READ_SIZE, READ_SIZE + 17):
            data = b'x' * size
            path = self.source / 'hash-fixture.bin'
            path.write_bytes(data)
            self.assertEqual(fingerprint(path), hashlib.sha256(data).hexdigest())

    def test_process_writer_guard_is_exclusive_and_releases(self):
        from image_store import WriterGuard
        guard = WriterGuard(self.root / 'guard')
        try:
            with self.assertRaises(RuntimeError):
                WriterGuard(self.root / 'guard')
        finally:
            guard.close()
        WriterGuard(self.root / 'guard').close()

    def test_failed_final_backup_and_rollback_preserve_recoverable_intent(self):
        self.import_images()
        original_id = self.manifest.items[0].image_id
        create_class(self.sorted_folder, 'Hog')
        import image_store
        write = image_store.atomic_json_write
        storage_failed = False
        def failing_write(path, value):
            nonlocal storage_failed
            if path == self.store.backup_path and storage_failed:
                raise OSError('persistent backup failure')
            write(path, value)
            if path == self.store.manifest_path and not value['pending_operation'] and value['images'][0]['lifecycle_state'] == 'sorted':
                storage_failed = True
        with mock.patch('image_store.atomic_json_write', side_effect=failing_write), self.assertRaises(OSError):
            classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, self.manifest.items[0], 'Hog')
        state = recover(self.store, self.project)
        self.assertEqual(state.images[0].image_id, original_id)
        self.assertEqual(state.images[0].lifecycle_state, 'unsorted')
        self.assertEqual(state.queue, [original_id])

    def test_class_changes_update_cached_unregistered_locations(self):
        self.import_images()
        folder = create_class(self.sorted_folder, 'Hog')
        classify_item(self.store, self.manifest, self.unsorted, self.sorted_folder, self.manifest.items[0], 'Hog')
        make_jpeg(folder / 'manual.jpg')
        self.assertEqual(reconcile(self.store, self.project).unregistered_count, 1)
        rename_class(self.sorted_folder, 'Hog', 'Animal', self.store)
        self.assertEqual(self.store.load_manifest().statistics['unregistered_paths'], ['intake/sorted/Animal/manual.jpg'])
        with mock.patch('send2trash.send2trash', side_effect=lambda path: shutil.rmtree(path)):
            recycle_class(self.sorted_folder, 'Animal', self.store)
        self.assertEqual(self.store.load_manifest().statistics['unregistered_count'], 0)
