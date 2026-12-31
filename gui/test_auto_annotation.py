"""Batch tests use private synthetic projects and require no network or CUDA."""

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from annotation_models import SourceBinding
from annotation_services import open_editor
from auto_annotation import AI, MODES, BatchService, predictions, uid
from detector_client import DetectorError
from image_models import utc_now_iso
from test_dataset_support import make_dataset


def answer(*rows):
    return dict(dimensions=[120, 80, 1, 120, 80], detections=list(rows))


ANIMAL = ["animal", 0.2, 0.1, 0.2, 0.3, 0.4]


class BatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project, self.tracking, _ = make_dataset(temp.name)
        self.s = BatchService(self.tracking, self.project.folder).inspect()
        self.worker = Mock()
        self.worker.detect.return_value = answer(ANIMAL)
        self.items = self.s.plan(None, None, MODES[0])[1]
        self.ids = list(self.items)
        self.settings = dict(
            scope="Entire project", device="Test", threshold=0.2, targets={"animal": None}
        )

    def execute(self, items=None, control=lambda: None):
        self.job = self.s.create(self.items if items is None else items, self.settings)
        return self.s.run(self.job, self.worker, control, Mock())

    def edit(self, index, complete):
        entry = self.s.snapshot.get_class("Hog").images[index]
        session = open_editor(self.tracking, self.project.folder, entry)
        self.addCleanup(session.preview.close)
        return session.save(
            replace(
                session.document,
                state="complete" if complete else "in_progress",
                completed_at=utc_now_iso() if complete else None,
                batch_id=None,
                boxes=(),
            )
        )

    def test_filter_undo_and_revisions(self):
        self.worker.detect.side_effect = [answer(ANIMAL), answer(), answer(ANIMAL)]
        self.execute()
        self.assertEqual(self.s.inspect().progress.complete, 0)
        self.assertEqual(self.s.progress.states[self.ids[1]], AI[1])
        self.assertFalse(self.s.plan(None, None, MODES[0])[1])
        token = self.s.token
        self.edit(0, False)
        self.edit(1, True)
        self.assertEqual(self.s.inspect().progress.complete, 1)
        self.assertEqual(list(self.s.plan(None, None, MODES[2])[1]), self.ids[2:])
        self.assertEqual(self.s.undo(), dict(protected=2, removed=1))
        self.assertEqual(self.s.undo(True), dict(protected=2, removed=1))
        self.assertIsNone(self.s.store.load_document(self.ids[2]))
        self.assertNotEqual(self.s.store.token(), token)
        self.assertIsNone(self.s.inspect().latest)

    def test_rerun_empty_failure_and_restore(self):
        self.execute()
        previous = self.s.store.load_document(self.ids[0])
        self.worker.detect.side_effect = [answer(), ValueError("bad file"), answer(ANIMAL, ANIMAL)]
        self.execute(self.s.inspect().plan(None, None, MODES[1])[1])
        self.assertEqual(self.s.inspect().progress.box_counts.get(self.ids[0], 0), 0)
        self.assertEqual(self.s.progress.box_counts[self.ids[1]], 1)
        self.assertEqual(self.s.progress.box_counts[self.ids[2]], 2)
        self.assertEqual(self.s.undo(True), dict(restored=2))
        doc = self.s.store.load_document(self.ids[0])
        self.assertEqual(doc.boxes, previous.boxes)
        self.assertGreater(doc.revision, previous.revision)

    def test_pause_review_resume(self):
        self.assertEqual(
            self.execute(control=lambda: "paused" if self.worker.detect.called else None)[0], "paused"
        )
        self.edit(1, True)
        self.s.inspect()
        status, rows = self.s.run(self.s.active["id"], self.worker, lambda: None, Mock())
        self.assertEqual(status, "finished")
        self.assertEqual(self.worker.detect.call_count, 2)
        self.assertEqual([r["status"] for r in rows], [AI[0], "skipped", AI[0]])

    def test_worker_lost_and_restart(self):
        self.worker.detect.side_effect = [answer(), DetectorError("lost GPU")]
        with self.assertRaises(DetectorError):
            self.execute()
        self.worker.detect.side_effect = None
        restored = BatchService(self.tracking, self.project.folder).inspect()
        self.assertEqual(restored.active["status"], "interrupted")
        with restored.transaction() as db:
            db.execute("UPDATE batches SET status='running'")
            db.execute("UPDATE batch_items SET status='working' WHERE image=?", (self.ids[1],))
        restored.run(self.job, self.worker, lambda: None, Mock())
        self.assertEqual(self.worker.detect.call_count, 4)
        self.assertEqual(restored.inspect().progress.box_counts, dict.fromkeys(self.ids[1:], 1))
        self.assertEqual(restored.progress.states[self.ids[0]], AI[1])

    def test_stale_reply_rolls_back_entire_document(self):
        job = self.s.create(self.items, self.settings)
        with self.assertRaises(DetectorError):
            self.s.commit(
                job, self.ids[0], uid(), self.items[self.ids[0]], self.settings, answer(ANIMAL)
            )
        self.assertIsNone(self.s.store.load_document(self.ids[0]))

    def test_cancel_and_changes(self):
        first = self.project.folder / self.items[self.ids[0]]["path"]
        first.write_bytes(b"changed")
        status, rows = self.execute(control=lambda: "cancelled" if self.worker.detect.called else None)
        self.assertEqual([r["status"] for r in rows], ["skipped", AI[0], "cancelled"])
        self.assertEqual(status, "cancelled")
        self.assertEqual(self.s.inspect().undo(True), dict(removed=1))

    def test_model_categories_threshold_and_orientations(self):
        folder, person, batch = uid(), uid(), uid()
        self.settings["targets"]["person"] = person
        for orientation in range(1, 9):
            w, h = (80, 120) if orientation >= 5 else (120, 80)
            source = SourceBinding("0" * 64, 120, 80, orientation, w, h, (0, 0, 0, 0))
            rows = [
                ANIMAL,
                ["animal", 0.199999, 0, 0, 1, 1],
                ["vehicle", 1, 0, 0, 1, 1],
                ["person", 0.7, 0.5, 0.5, 0.6, 0.6],
            ]
            boxes = predictions(rows, source, self.settings, folder, batch)
            self.assertEqual([b.class_id for b in boxes], [folder, person])
            self.assertEqual(boxes[1].coordinates, (w / 2, h / 2, w, h))
            self.assertAlmostEqual(boxes[0].coordinates[0], w * 0.1)
            with self.assertRaises(ValueError):
                predictions([["animal", 1, 0, 0, 0, 1]], source, self.settings, folder, batch)

    def test_migrate_legacy_and_restore_v1(self):
        store = self.s.store
        with patch("annotation_store.upgrade"):
            store.initialize(self.project.folder, self.s.classes)
        import json
        from dataclasses import asdict

        entry = self.s.snapshot.get_class("Hog").images[0]
        binding = SourceBinding(entry.image.sha256, 120, 80, 1, 120, 80, entry.observed)
        stamp = utc_now_iso()
        with closing(sqlite3.connect(store.path)) as db, db:
            db.execute(
                "INSERT INTO documents VALUES (?,?,?,?,?,?)",
                (entry.image_id, json.dumps(asdict(binding)), "complete", 1, stamp, stamp),
            )
            db.execute(
                "INSERT INTO boxes VALUES (?,?,?,?,?,?,?,?,?)",
                (uid(), entry.image_id, self.items[entry.image_id]["folder"], "bbox", 0, 0, 10, 10, 0),
            )
        backup = store.checkpoint(True)
        original = store.load_document(entry.image_id)
        with store.connect(write=True) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual(original, store.load_document(entry.image_id))
        store.restore(backup)
        self.assertEqual(original, store.load_document(entry.image_id))
        self.assertTrue(list(store.folder.glob("pre-v2*")))

    def test_project_scope_pages_and_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, t, _ = make_dataset(tmp, 100)
            self.s = BatchService(t, p.folder).inspect()
            self.project = p
            self.tracking = t
            self.items = self.s.plan(None, None, MODES[0])[1]
            self.assertEqual(len(self.items), 100)
            ids = list(self.items)
            self.assertEqual(len(self.s.plan({"Hog"}, None, MODES[0])[1]), 100)
            self.assertEqual(len(self.s.plan({"Deer", "Hog"}, None, MODES[0])[1]), 100)
            self.assertEqual(len(self.s.plan(None, {ids[0], ids[-1]}, MODES[0])[1]), 2)
            self.worker.detect.side_effect = [answer(ANIMAL)] * 80 + [answer()] * 20
            self.execute()
            self.assertEqual(self.s.inspect().progress.complete, 0)
            self.edit(0, True)
            self.edit(99, True)
            self.assertEqual(self.s.inspect().progress.complete, 2)
            self.assertFalse(self.s.warning)

    @unittest.skipUnless(os.getenv("OVCV_GPU_TEST"), "Opt-in installed CUDA model")
    def test_installed_detector(self):
        import hashlib

        from detector_client import BASE, Worker
        from PIL import Image

        worker = Worker()
        self.addCleanup(worker.close)
        folder = BASE / (BASE / "active.txt").read_text().strip()
        sample = folder / "env/Lib/site-packages/matplotlib/mpl-data/sample_data/grace_hopper.jpg"
        with Image.open(sample) as src, tempfile.TemporaryDirectory() as tmp:
            for orientation in range(1, 9):
                path = Path(tmp) / "test.jpg"
                # Inverse of the EXIF transform so every worker input is upright.
                inverse = [None, 0, 3, 1, 5, 2, 6, 4][orientation - 1]
                encoded = src.transpose(inverse) if inverse is not None else src
                exif = Image.Exif()
                exif[274] = orientation
                encoded.save(path, quality=95, exif=exif)
                reply = worker.detect(
                    uid(), uid(), uid(), path, hashlib.sha256(path.read_bytes()).hexdigest(), 0.2
                )
                self.assertEqual(reply["dimensions"], [*encoded.size, orientation, *src.size])
                self.assertTrue(any(row[0] == "person" for row in reply["detections"]))
