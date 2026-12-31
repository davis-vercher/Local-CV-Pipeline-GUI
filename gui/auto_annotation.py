"""GPU-independent planning, durable execution and guarded batch reversal."""

import json
import math
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, replace
from uuid import uuid4

from annotation_models import (
    AnnotationConflict,
    AnnotationDocument,
    AnnotationError,
    BoundingBox,
    SourceBinding,
)
from annotation_services import annotation_progress, editor_classes
from annotation_store import AnnotationStore
from detector_client import DIGEST, MODEL, DetectorError
from image_copy import fingerprint
from image_models import utc_now_iso
from image_paths import safe_path
from master_dataset_services import load_dataset, observation

AI = ("auto_annotated", "no_detections")
MODES = ("Not Started", "Untouched AI results only", "Both")


def uid():
    return str(uuid4())


def predictions(rows, source, settings, folder, batch):
    result = []
    for row in rows:
        category, score, x, y, w, h = row
        if (
            category not in ("animal", "person", "vehicle")
            or any(type(v) not in (float, int) or not math.isfinite(v) for v in row[1:])
            or not 0 <= score <= 1
            or w <= 0
            or h <= 0
        ):
            raise ValueError("Invalid detector output")
        if category not in settings["targets"] or score < settings["threshold"]:
            continue
        target = folder if category == "animal" else settings["targets"][category]
        coords = tuple(
            max(0, min(1, v)) * dim
            for v, dim in zip((x, y, x + w, y + h), (source.width, source.height) * 2)
        )
        box = replace(
            BoundingBox.create(target, coords),
            category=category,
            confidence=score,
            model=MODEL,
            batch_id=batch,
        )
        box.validate(source)
        result.append(box)
    return tuple(result)


def unpack(raw):
    value = json.loads(raw)
    if value is None:
        return None
    value["source"] = SourceBinding(**value["source"])
    value["boxes"] = tuple(BoundingBox(**b) for b in value["boxes"])
    doc = AnnotationDocument(**value)
    doc.validate()
    return doc


@contextmanager
def ownership(store):
    # OS releases the lock on crash. Never keep a database transaction across inference.
    import os

    with (store.folder / "detector.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise AnnotationError("Another process is running Auto Annotate.") from exc
        yield


class BatchService:
    def __init__(self, tracking, root):
        self.store = AnnotationStore(tracking)
        self.root = root
        self.tracking = tracking
        self.warning = ""

    def inspect(self):
        with self.store.lock:
            self.classes = editor_classes(self.store, self.root)
            self.snapshot = load_dataset(self.tracking, self.root)
            self.progress = annotation_progress(self.tracking, self.root)
            if not self.progress.available:
                raise AnnotationError(self.progress.error)
            self.docs = self.store.summaries()[0]
            self.assigned = {
                i.image_id: i.current_relative_path.split("/")[2]
                for i in self.tracking.inspect_manifest().images
                if i.lifecycle_state == "sorted"
            }
            self.token = self.store.token() if self.store.exists() else None
            self.active = self.latest = None
            if self.token:
                with ownership(self.store), self.store.connect() as db:
                    if db.execute("PRAGMA user_version").fetchone()[0] == 2:
                        for row in db.execute(
                            "SELECT * FROM batches WHERE undoable=1 OR status IN ('paused','running','interrupted')"
                        ):
                            if row["undoable"]:
                                self.latest = dict(row)
                            if row["status"] in ("paused", "running", "interrupted"):
                                self.active = dict(row)
            return self

    def plan(self, names, ids, mode):
        counts = Counter()
        items = {}
        folders = {c.name: c.class_id for c in self.classes}
        seen = set()
        for cls in self.snapshot.classes:
            if names is not None and cls.name not in names:
                continue
            for e in cls.images:
                if ids is not None and e.image_id not in ids:
                    continue
                seen.add(e.image_id)
                state = self.progress.states.get(e.image_id, "unavailable")
                if state == "unavailable" or cls.name not in folders:
                    counts["unavailable"] += 1
                elif state in ("complete", "in_progress"):
                    counts["complete" if state == "complete" else "manual"] += 1
                elif (mode == MODES[0] and state in AI) or (mode == MODES[1] and state not in AI):
                    counts["excluded"] += 1
                else:
                    counts["rerun" if state in AI else "new"] += 1
                    items[e.image_id] = dict(
                        path=e.relative_path,
                        observed=e.observed,
                        sha=e.image.sha256,
                        folder=folders[cls.name],
                        state=state,
                        revision=self.docs.get(e.image_id, {}).get("revision", 0),
                    )
        expected = (
            ids
            if ids is not None
            else {i for i, n in self.assigned.items() if names is None or n in names}
        )
        counts["unavailable"] += len(expected - seen)
        return counts, items

    @contextmanager
    def transaction(self):
        with self.store.lock, self.store.connect(write=True) as db, db:
            db.execute("BEGIN IMMEDIATE")
            meta = self.store._metadata(db)
            if self.token != (meta["store_id"], meta["generation"]):
                raise AnnotationError("Storage changed. Refresh the project.")
            yield db

    def create(self, items, settings):
        if not items or not settings["targets"] or not 0.01 <= settings["threshold"] <= 1:
            raise ValueError("Choose images, categories and a valid confidence.")
        with self.store.lock:
            if self.token is None:
                if self.store.exists():
                    raise AnnotationConflict("Storage initialized elsewhere. Refresh.")
                self.store.initialize(self.root, self.classes)
                self.token = self.store.token()
            self.store.discover_new_classes(self.root, self.classes)
            batch = uid()
            settings = dict(
                settings, token=self.token, project=self.store.project_id, model=MODEL, digest=DIGEST
            )
            with self.transaction() as db:
                db.execute(
                    "INSERT INTO batches(id,created,settings,status) VALUES (?,?,?,'paused')",
                    (batch, utc_now_iso(), json.dumps(settings)),
                )
                db.executemany(
                    "INSERT INTO batch_items(batch,image,plan) VALUES (?,?,?)",
                    ((batch, k, json.dumps(v)) for k, v in items.items()),
                )
            return batch

    def verify(self, db, image, plan, settings, undo=False):
        current = self.tracking.inspect_image(image)
        if (
            not current
            or current.lifecycle_state != "sorted"
            or current.current_relative_path != plan["path"]
            or current.sha256 != plan["sha"]
        ):
            raise AnnotationConflict("Image assignment or fingerprint changed.")
        path = safe_path(self.root, plan["path"])
        if observation(path) != tuple(plan["observed"]):
            raise AnnotationConflict("Image changed.")
        classes = {
            c.class_id: c
            for c in map(self.store._class, db.execute("SELECT * FROM classes WHERE active=1"))
        }
        required = {plan["folder"], *(v for v in settings["targets"].values() if v)}
        if any(
            k not in classes or not self.store.class_available(classes[k], self.root) for k in required
        ):
            raise AnnotationConflict("Class unavailable.")
        if classes[plan["folder"]].relative_path != plan["path"].rsplit("/", 1)[0]:
            raise AnnotationConflict("Folder changed.")
        row = db.execute("SELECT * FROM documents WHERE image_id=?", (image,)).fetchone()
        old = self.store._document(db, row) if row else None
        if old and (old.state not in AI or old.source.sha256 != plan["sha"]):
            raise AnnotationConflict("Protected work or changed source.")
        if not undo and (
            (old.revision if old else 0) != plan["revision"]
            or (old.state if old else "not_started") != plan["state"]
        ):
            raise AnnotationConflict("Annotation changed.")
        return path, old

    def commit(self, batch, image, attempt, plan, settings, answer):
        source = SourceBinding(plan["sha"], *answer["dimensions"], plan["observed"])
        source.validate()
        boxes = predictions(answer["detections"], source, settings, plan["folder"], batch)
        state = AI[0] if boxes else AI[1]
        doc = AnnotationDocument(image, source, boxes, state, batch_id=batch)
        with self.transaction() as db:
            path, old = self.verify(db, image, plan, settings)
            if old and old.source != source:
                raise AnnotationConflict("Source dimensions or observation changed.")
            if fingerprint(path) != source.sha256 or observation(path) != source.observation:
                raise AnnotationConflict("Image changed during inference.")
            saved = self.store.write_document(db, doc, plan["revision"], self.token)
            previous = db.execute(
                "SELECT id FROM batches WHERE undoable=1 AND id<>?", (batch,)
            ).fetchone()
            if previous:
                db.execute("UPDATE batch_items SET prior=NULL WHERE batch=?", (previous[0],))
                db.execute("UPDATE batches SET undoable=0 WHERE id=?", (previous[0],))
            db.execute("UPDATE batches SET undoable=1 WHERE id=?", (batch,))
            changed = db.execute(
                """UPDATE batch_items SET status=?, revision=?, count=?, prior=?
                WHERE batch=? AND image=? AND status='working' AND attempt=?""",
                (
                    state,
                    saved.revision,
                    len(boxes),
                    json.dumps(asdict(old) if old else None),
                    batch,
                    image,
                    attempt,
                ),
            )
            if changed.rowcount != 1:
                raise DetectorError("Stale result rejected.")
        return state, len(boxes)

    def checkpoint(self):
        try:
            self.store.checkpoint(True)
        except (OSError, AnnotationError, ValueError, RuntimeError, sqlite3.Error) as exc:
            self.warning = f"Results saved. Backup failed: {exc}"

    def stop(self, batch, status, elapsed):
        with self.transaction() as db:
            db.execute(
                "UPDATE batch_items SET status=? WHERE batch=? AND status IN ('pending','working')",
                ("cancelled" if status == "cancelled" else "pending", batch),
            )
            db.execute("UPDATE batches SET status=?, elapsed=? WHERE id=?", (status, elapsed, batch))
        self.checkpoint()

    def run(self, batch, worker, control, notify):
        with ownership(self.store):
            with self.transaction() as db:
                row = db.execute("SELECT * FROM batches WHERE id=?", (batch,)).fetchone()
                if not row or row["status"] not in ("running", "paused", "interrupted"):
                    raise AnnotationConflict("Batch is no longer active.")
                settings = json.loads(row["settings"])
                if (
                    tuple(settings["token"]) != self.token
                    or settings["digest"] != DIGEST
                    or settings["model"] != MODEL
                    or settings["project"] != self.store.project_id
                ):
                    raise AnnotationConflict("Batch model or project changed.")
                db.execute("UPDATE batches SET status='running' WHERE id=?", (batch,))
                rows = list(
                    db.execute("SELECT * FROM batch_items WHERE batch=? ORDER BY rowid", (batch,))
                )
            pending = [r for r in rows if r["status"] in ("pending", "working")]
            counts = Counter(r["status"] for r in rows)
            counts["boxes"] = sum(r["count"] or 0 for r in rows)
            start = time.monotonic()

            def elapsed():
                return row["elapsed"] + time.monotonic() - start

            since_backup = 0
            last_backup = start
            status = "finished"
            try:
                for index, item in enumerate(pending):
                    request = control()
                    if request:
                        status = request
                        break
                    image, plan, attempt = item["image"], json.loads(item["plan"]), uid()
                    try:
                        with self.transaction() as db:
                            path, _ = self.verify(db, image, plan, settings)
                            db.execute(
                                "UPDATE batch_items SET attempt=?,status='working' WHERE batch=? AND image=?",
                                (attempt, batch, image),
                            )
                        answer = worker.detect(
                            batch, image, attempt, path, plan["sha"], settings["threshold"]
                        )
                        state, n = self.commit(batch, image, attempt, plan, settings, answer)
                        counts["boxes"] += n
                        since_backup += 1
                    except (AnnotationConflict, OSError, ValueError) as exc:
                        state = "skipped" if isinstance(exc, AnnotationConflict) else "failed"
                        with self.transaction() as db:
                            db.execute(
                                "UPDATE batch_items SET status=?,error=? WHERE batch=? AND image=?",
                                (state, str(exc), batch, image),
                            )
                    counts[state] += 1
                    done = len(rows) - len(pending) + index + 1
                    with self.transaction() as db:
                        db.execute("UPDATE batches SET elapsed=? WHERE id=?", (elapsed(), batch))
                    notify(done, len(rows), dict(counts), elapsed())
                    if since_backup and (since_backup >= 500 or time.monotonic() - last_backup >= 300):
                        self.checkpoint()
                        since_backup, last_backup = 0, time.monotonic()
            except Exception:
                status = "interrupted"
                raise
            finally:
                self.stop(batch, status, elapsed())
            return status, self.report(batch)

    def report(self, batch):
        with self.store.connect() as db:
            return [
                dict(r, plan=json.loads(r["plan"]))
                for r in db.execute("SELECT * FROM batch_items WHERE batch=? ORDER BY rowid", (batch,))
            ]

    def undo(self, apply=False):
        counts = Counter()
        with ownership(self.store), self.transaction() as db:
            row = db.execute("SELECT * FROM batches WHERE undoable=1").fetchone()
            if (
                not row
                or row["id"] != self.latest["id"]
                or db.execute(
                    "SELECT 1 FROM batches WHERE status IN ('running','paused','interrupted')"
                ).fetchone()
            ):
                raise AnnotationConflict("Stop active work and refresh before undo.")
            settings = json.loads(row["settings"])
            for item in db.execute(
                "SELECT * FROM batch_items WHERE batch=? AND prior IS NOT NULL", (row["id"],)
            ):
                image, plan = item["image"], json.loads(item["plan"])
                prior = unpack(item["prior"])
                try:
                    path, doc = self.verify(db, image, plan, settings, undo=True)
                    if (
                        not doc
                        or doc.batch_id != row["id"]
                        or doc.revision != item["revision"]
                        or fingerprint(path) != doc.source.sha256
                    ):
                        raise AnnotationConflict("Changed")
                    if prior:
                        valid = {c.class_id for c in self.store.classes(self.root, True)}
                        if (
                            prior.image_id != image
                            or prior.source != doc.source
                            or any(b.class_id not in valid for b in prior.boxes)
                        ):
                            raise AnnotationConflict("Previous binding unavailable")
                except (AnnotationConflict, OSError, ValueError):
                    counts["protected"] += 1
                    continue
                counts["restored" if prior else "removed"] += 1
                if apply:
                    if prior:
                        self.store.write_document(db, prior, doc.revision, self.token)
                    else:
                        db.execute("DELETE FROM documents WHERE image_id=?", (image,))
            if apply:
                db.execute("UPDATE batch_items SET prior=NULL WHERE batch=?", (row["id"],))
                db.execute("UPDATE batches SET status='undone',undoable=0 WHERE id=?", (row["id"],))
                db.execute("UPDATE metadata SET value=? WHERE key='generation'", (uid(),))
                self.store._advance(db)
        if apply:
            self.checkpoint()
        return dict(counts)
