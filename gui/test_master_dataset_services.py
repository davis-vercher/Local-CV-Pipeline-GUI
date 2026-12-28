from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
from PIL import Image

from image_models import ManifestError, UnsupportedManifest
from image_store import ImageStore
from image_tracking import recover
from master_dataset_services import (
    load_dataset, page_values, column_count, decode_preview, PreviewCache,
    move_dataset_image, recycle_dataset_image, observation,
)
from test_dataset_support import make_dataset


class MasterDatasetServicesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.project, self.store, self.data = make_dataset(self.folder)
        self.root = self.project.folder

    def tearDown(self):
        self.temporary.cleanup()

    def snapshot(self):
        return load_dataset(self.store, self.root)

    def entry(self):
        return self.snapshot().get_class('Hog').images[0]

    def private_bytes(self):
        return {p.name: p.read_bytes() for p in self.store.folder.iterdir() if p.is_file()}

    def test_browsing_and_decoding_never_write_or_fingerprint(self):
        before = self.private_bytes()
        with mock.patch('image_copy.fingerprint', side_effect=AssertionError('No hashes in browsing')), mock.patch.object(self.store, 'load_manifest', side_effect=AssertionError('Use read-only inspection')):
            snapshot = self.snapshot()
            preview = decode_preview(self.root, snapshot.get_class('Hog').images[0], (70, 70))
            self.assertLessEqual(preview.width, 70)
            self.assertLessEqual(preview.height, 70)
            preview.close()
        self.assertEqual(before, self.private_bytes())

    def test_new_empty_project_does_not_initialize_anything(self):
        root = self.folder / 'new-empty'
        root.mkdir()
        store = ImageStore('new-project', self.folder / 'other-private')
        self.assertEqual(load_dataset(store, root).classes, ())
        self.assertEqual(list(root.iterdir()), [])
        self.assertFalse(store.folder.exists())

    def test_unknown_invalid_nested_and_missing_are_separate(self):
        folder = self.root / 'intake/sorted/Hog'
        (folder / 'manual.jpg').write_bytes(self.data)
        (folder / 'invalid.jpg').write_bytes(b'not JPEG')
        (folder / 'nested').mkdir()
        (folder / 'nested' / 'ignored.jpg').write_bytes(self.data)
        entry = self.entry()
        (self.root / entry.relative_path).unlink()
        snapshot = self.snapshot()
        group = snapshot.get_class('Hog')
        self.assertEqual((snapshot.total_jpegs, len(group.unregistered), len(group.invalid), len(group.missing), group.nested_folder_count), (2, 1, 1, 1, 1))
        self.assertEqual(len(self.store.inspect_manifest().images), 3)

    def test_mapping_order_and_corrupt_mapping_fallback(self):
        self.store.save_mappings({'1': 'Hog', '0': 'Deer'})
        self.assertEqual([c.name for c in self.snapshot().classes], ['Deer', 'Hog'])
        self.store.mapping_path.write_text('broken')
        snapshot = self.snapshot()
        self.assertEqual([c.name for c in snapshot.classes], ['Deer', 'Hog'])
        self.assertEqual(len(snapshot.warnings), 1)
        self.assertEqual(self.store.mapping_path.read_text(), 'broken')

    def test_corrupt_or_unsupported_primary_is_not_repaired(self):
        for text in ('broken', '{}', '{"schema_version":1}', '{"schema_version":99}'):
            self.store.manifest_path.write_text(text)
            before = self.private_bytes()
            with self.subTest(text=text), self.assertRaises(ManifestError):
                self.snapshot()
            self.assertEqual(before, self.private_bytes())

    def test_pending_backup_requires_explicit_recovery_without_any_write(self):
        import image_tracking
        entry = self.entry()
        move = image_tracking.move_exclusive
        def stop(source, target):
            move(source, target)
            raise SystemExit('interrupted')
        with mock.patch('image_tracking.move_exclusive', side_effect=stop), self.assertRaises(SystemExit):
            move_dataset_image(self.store, self.root, entry, 'Deer')
        before = self.private_bytes()
        with self.assertRaises(ManifestError): self.snapshot()
        self.assertEqual(before, self.private_bytes())
        restored = recover(self.store, self.root)
        self.assertIn('/Deer/', restored.by_id()[entry.image_id].current_relative_path)

    def test_pagination_boundaries_and_columns(self):
        for count, pages, last_start in ((0,1,0), (1,1,0), (49,1,0), (50,1,0), (51,2,50), (100,2,50), (101,3,100)):
            page, actual, start, end = page_values(count, 999)
            self.assertEqual((actual, start, end), (pages, last_start, count))
            self.assertEqual(page, pages - 1)
        self.assertEqual([column_count(v) for v in (0, 100, 360, 720, 900, 2000)], [1,1,2,4,5,5])

    def test_order_is_by_current_filename_not_original_assignment(self):
        state = self.store.inspect_manifest()
        image = state.images[0]
        (self.root / image.current_relative_path).rename(self.root / 'intake/sorted/Hog/z-last.jpg')
        image.current_relative_path = 'intake/sorted/Hog/z-last.jpg'
        self.store.save_manifest(state)
        self.assertEqual(self.snapshot().get_class('Hog').images[-1].image_id, image.image_id)

    def test_move_preserves_identity_metadata_queue_and_total(self):
        entry = self.entry()
        before = self.store.inspect_manifest()
        original = deepcopy(entry.image.__dict__)
        state, renamed = move_dataset_image(self.store, self.root, entry, 'Deer')
        self.assertFalse(renamed)
        actual = state.by_id()[entry.image_id]
        original['current_relative_path'] = f'intake/sorted/Deer/{entry.name}'
        self.assertEqual(actual.__dict__, original)
        self.assertEqual((state.queue, state.statistics['managed_total']), (before.queue, 3))
        self.assertEqual((self.root / actual.current_relative_path).read_bytes(), self.data)
        self.assertEqual((self.snapshot().get_class('Hog').direct_jpegs, self.snapshot().get_class('Deer').direct_jpegs), (2, 1))

    def test_move_collision_uses_allocator_without_overwriting_manual_file(self):
        entry = self.entry()
        occupied = self.root / 'intake/sorted/Deer' / entry.name
        occupied.write_bytes(b'keep me')
        state, renamed = move_dataset_image(self.store, self.root, entry, 'Deer')
        self.assertTrue(renamed)
        image = state.by_id()[entry.image_id]
        self.assertEqual((image.current_name, image.assigned_filename), ('IMG0000004.jpg', entry.name))
        self.assertEqual(occupied.read_bytes(), b'keep me')

    def test_invalid_destinations_and_stale_images_never_move(self):
        entry = self.entry()
        for destination in ('Hog', '../outside', 'Deer/nested', 'Missing', 'C:/other'):
            with self.subTest(destination=destination), self.assertRaises((ValueError, OSError, ManifestError)):
                move_dataset_image(self.store, self.root, entry, destination)
        (self.root / entry.relative_path).write_bytes(b'changed since gallery')
        with self.assertRaises(ManifestError):
            move_dataset_image(self.store, self.root, entry, 'Deer')
        self.assertEqual(self.store.inspect_manifest().by_id()[entry.image_id].current_relative_path, entry.relative_path)

    def test_destination_identity_is_checked_after_dialog(self):
        entry = self.entry()
        original = observation(self.root / 'intake/sorted/Deer')
        folder = self.root / 'intake/sorted/Deer'
        folder.rename(folder.with_name('old-deer'))
        folder.mkdir()
        with self.assertRaises(ManifestError):
            move_dataset_image(self.store, self.root, entry, 'Deer', original)

    def test_recycle_removes_only_selected_record_and_preserves_history_counter(self):
        entry = self.entry()
        before = self.store.inspect_manifest()
        recycled = []
        def recycler(path):
            recycled.append(path)
            Path(path).unlink()
        state = recycle_dataset_image(self.store, self.root, entry, recycler)
        self.assertEqual(recycled, [str(self.root / entry.relative_path)])
        self.assertNotIn(entry.image_id, state.by_id())
        self.assertEqual((len(state.images), state.statistics['managed_total']), (2, 2))
        self.assertEqual((state.batches, state.next_filename_sequence), (before.batches, before.next_filename_sequence))
        self.assertTrue((self.root / 'intake/sorted/Hog').is_dir())

    def test_recycle_failure_has_no_permanent_delete_fallback(self):
        entry = self.entry()
        def fail(path): raise OSError('Recycle Bin unavailable')
        with self.assertRaises(OSError):
            recycle_dataset_image(self.store, self.root, entry, fail)
        self.assertTrue((self.root / entry.relative_path).exists())
        self.assertIn(entry.image_id, recover(self.store, self.root).by_id())

    def test_recycle_crash_then_recovery_cleans_exact_record(self):
        entry = self.entry()
        def stop(path):
            Path(path).unlink()
            raise SystemExit('interrupted')
        with self.assertRaises(SystemExit):
            recycle_dataset_image(self.store, self.root, entry, stop)
        with self.assertRaises(ManifestError): self.snapshot()
        state = recover(self.store, self.root)
        self.assertEqual(len(state.images), 2)
        self.assertNotIn(entry.image_id, state.by_id())

    def test_move_persistence_failure_rolls_back_filesystem(self):
        entry = self.entry()
        save = self.store.save_manifest
        def fail(state):
            image = state.by_id()[entry.image_id]
            if not state.pending_operation and '/Deer/' in image.current_relative_path:
                raise OSError('disk error')
            save(state)
        with mock.patch.object(self.store, 'save_manifest', side_effect=fail), self.assertRaises(OSError):
            move_dataset_image(self.store, self.root, entry, 'Deer')
        self.assertTrue((self.root / entry.relative_path).is_file())
        self.assertEqual(self.store.inspect_manifest().by_id()[entry.image_id].current_relative_path, entry.relative_path)

    def test_decode_failure_does_not_remove_metadata_or_rehash(self):
        entry = self.entry()
        (self.root / entry.relative_path).write_bytes(b'corrupt JPEG')
        fresh = self.entry()
        with self.assertRaises(Exception): decode_preview(self.root, fresh, (90, 90))
        self.assertEqual(fresh.image.sha256, entry.image.sha256)
        self.assertEqual(self.snapshot().total_jpegs, 3)

    def test_preview_respects_exif_and_rejects_external_replacement(self):
        entry = self.entry()
        path = self.root / entry.relative_path
        image = Image.new('RGB', (120, 80))
        exif = image.getexif()
        exif[274] = 6
        image.save(path, 'JPEG', exif=exif)
        image.close()
        fresh = self.entry()
        preview = decode_preview(self.root, fresh, (60, 60))
        self.assertGreater(preview.height, preview.width)
        preview.close()
        with self.assertRaises(ManifestError): decode_preview(self.root, entry, (60, 60))

    def test_preview_cache_is_bounded_by_items_and_bytes(self):
        cache = PreviewCache(max_items=2, max_bytes=600)
        with Image.new('RGB', (10, 10)) as image:
            for key in range(5): cache.put(key, image)
        self.assertEqual((len(cache.items), cache.bytes), (2, 600))
        self.assertIsNone(cache.get(0))
        copy = cache.get(4)
        copy.close()
        cache.clear()
        self.assertEqual((len(cache.items), cache.bytes), (0, 0))

    def test_cancelled_scan_is_non_mutating(self):
        before = self.private_bytes()
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError): load_dataset(self.store, self.root, cancel)
        self.assertEqual(before, self.private_bytes())

    def test_external_replacement_after_move_intent_never_moves_unrelated_file(self):
        entry = self.entry()
        save = self.store.save_manifest
        moved_original = self.folder / 'original-preserved.jpg'
        destination = self.root / 'intake/sorted/Deer' / entry.name
        changed = False
        def external_change(state):
            nonlocal changed
            save(state)
            if state.pending_operation and not changed:
                changed = True
                (self.root / entry.relative_path).rename(moved_original)
                destination.write_bytes(b'unrelated destination file')
        with mock.patch.object(self.store, 'save_manifest', side_effect=external_change), self.assertRaises((OSError, ManifestError)):
            move_dataset_image(self.store, self.root, entry, 'Deer')
        self.assertEqual(destination.read_bytes(), b'unrelated destination file')
        self.assertEqual(moved_original.read_bytes(), self.data)
        self.assertFalse((self.root / entry.relative_path).exists())
        with self.assertRaises(ManifestError): recover(self.store, self.root)

    def test_recycle_revalidates_after_persisting_intent(self):
        entry = self.entry()
        save = self.store.save_manifest
        source = self.root / entry.relative_path
        original = self.folder / 'saved-original.jpg'
        changed = False
        def external_change(state):
            nonlocal changed
            save(state)
            if state.pending_operation and not changed:
                changed = True
                source.rename(original)
                source.write_bytes(b'external replacement')
        recycler = mock.Mock()
        with mock.patch.object(self.store, 'save_manifest', side_effect=external_change), self.assertRaises(ManifestError):
            recycle_dataset_image(self.store, self.root, entry, recycler)
        recycler.assert_not_called()
        self.assertEqual(source.read_bytes(), b'external replacement')
        self.assertEqual(original.read_bytes(), self.data)
