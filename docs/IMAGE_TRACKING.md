# Managed image tracking

The project-managed app uses a schema-v2 private JSON registry. This is separate from the standalone JPEG sorter.

## Identity and paths

- Use `(project_id, image_id)` to reference an image. `image_id` is a UUIDv4; it survives sorting, Undo, class renames, and unambiguous same-project Refresh relocation.
- `sha256` describes **encoded file bytes** at import or explicit rebuild. Equal hashes do not merge records. Import performs no duplicate checks.
- `assigned_filename` preserves the original `IMG#######.jpg` allocation. `current_relative_path` is authoritative for the current location. A collision can allocate another sequence without changing the original assignment.
- Resolve stored paths with `image_paths.safe_path()`. Paths are project-relative with `/` separators; Windows comparisons are case-insensitive. Unsafe links and traversal are rejected.
- `queue` contains UUIDs of unsorted managed images; `images` retains sorted and externally relocated records. Only present unsorted files are offered for sorting.

## Storage and supported entry points

State lives at `%LOCALAPPDATA%/OutdoorVisionCV/intake/<project_id>/manifest.json`, with `manifest.backup.json` and separate `mappings.json`. `OUTDOOR_VISION_APP_DATA` overrides the private root for isolated runs/tests. User project directories contain images and their visible Intake folders, not tracking metadata.

| Entry point | Use |
| --- | --- |
| `ImageStore(project_id, app_data_dir)` | Access the existing private project store; no automatic adoption of files. |
| `open_tracking(store, project_root)` | Validate/load, initialize only a demonstrably image-empty project, and recover interrupted work. Run in a worker. |
| `store.inspect_manifest()` | Non-mutating detached browser inspection; pending/untrusted state requires explicit Intake recovery. |
| `store.load_manifest()` | Obtain validated records; may restore a validated compatible backup. Check pending intent before mutation. |
| `discover_source(..., store=store)` / `copy_discovery(...)` | Preview, then confirmed normal import. Preview never commits names, UUIDs, or hashes. |
| `classify_item(...)`, `undo_classification(...)`, `skip_item(...)` | Identity-preserving Intake queue operations. |
| `rename_class(..., store=store)`, `recycle_class(..., store=store)` | Coordinate physical class mutations, record paths, and mappings. Always supply the store in the project GUI. |
| `reconcile(store, root, cancel, progress)` | Explicit staged Home audit; only a complete project's reconciliation commits. |
| `rebuild(store, root, cancel, progress)` | Destructive metadata recovery, only after explicit confirmation. Preserves physical filenames, assigns new identities, and marks unknown provenance. |
| `image_details(image)` | Read-only display values for the current unsorted image; no hashing or mutation. |

Do not directly append to `manifest.images` or edit paths/queue from UI or future tools. New tools should look up a UUID, validate its expected location/state, and call a service operation. Annotations use image UUIDs and a separate private SQLite store; `inspect_image()` supplies a detached indexed lookup for ordinary edits without cloning the whole manifest.

## Commit and recovery behavior

Imports reserve a sequence before copying. One SHA-256 digest is updated while a temporary copy is written in 1 MiB chunks. The temporary file is flushed and synchronized, moved without overwrite, then assigned a UUID and committed with queue/batch data. Completed imports remain after cancellation. Allocated numbers can become gaps and are not rolled back.

Moves and class mutations persist before/after intent before changing files. Atomic JSON replacement, a validated mirrored backup, and recovery of pending operations bridge filesystem and metadata changes. An app-data writer lock prevents competing production processes. In-process operations use a shared per-project reentrant lock. Recovery never chooses between conflicting paths by filename alone.

JSON files are authoritative; the Home registry holds derived display counts. A cache failure does not invalidate an already committed image operation. Run Refresh or reopen Intake to report/recover pending work. Do not delete private manifests to clear an error.

## Refresh and unknown files

Home **Refresh** is the explicit audit boundary. It confirms expected paths without rehashing, validates unknown JPEG candidates, hashes matching-size candidates only for missing records, and reconnects only one-record/one-candidate matches inside the same project. It preserves ambiguity and removes confirmed missing records only after a complete scan. Cancel/access failures preserve the incomplete project's prior authoritative state; already committed independent projects remain completed.

Background count updates and navigation do not silently reconcile missing images. Manual JPEG additions stay unregistered and do not enter the queue or managed totals. Review counts direct managed class images and reports unknown/invalid files separately.

A file edited in place can retain a stale stored fingerprint. Refresh is not a content audit, and identity is not embedded in JPEG bytes. A future content-audit/duplicate feature requires its own policy.

## Legacy and rebuild limitations

Schema-v1 queue files are preserved and blocked from new tracking changes. No automatic migration/backfill is performed. To keep old data intact, create a new project and import copies through Intake. Newer unsupported schemas are never downgraded through backup recovery.

When compatible active/backup records cannot be recovered, the GUI offers **Rebuild Tracking Records**. It covers direct unsorted JPEGs and direct JPEGs in direct sorted classes, omits nested/unsafe entries, preserves filenames, and creates new UUIDs/hashes with recovered provenance. Destroyed UUIDs, source provenance, historical import times/batches, and deleted-file sequence allocations cannot be reconstructed. Rebuild is not an ordinary folder adoption feature.

## Development verification

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s gui -p "test_*.py" -v
.\.venv\Scripts\python.exe gui\benchmark_identity.py --images 10000
```

The tests use isolated temporary projects/app-data roots and mocked class recycling. They cover identical-byte imports, sequence capacity and collisions, queue transitions, manifest/backup validation, staged reconciliation, interruption recovery, and a Tkinter GUI smoke flow. A directory-symlink test may skip when Windows does not permit creating symlinks.

The optional benchmark creates disposable JPEG fixtures, measures JSON load/save, Skip, classification, and complete Refresh, and verifies the final managed total. It does not use the user's library. Local results are recorded in [identity_benchmark_results.json](identity_benchmark_results.json): approximately 2 seconds for classification and 9.5 seconds for complete Refresh at 10,000 records. These are metadata/workflow measurements using small fixtures, not import throughput for full-size camera images.

For review, launch `gui/run_outdoor_vision_cv.bat`; it prefers the project's `.venv` when available. Create a new project and import a small mixed `.jpg`/`.jpeg` folder. Check sequence names and Image Details, sort and Undo, rename a class, then move one image within the project and run Home Refresh. Add a manual JPEG to see the separate unregistered warning. Existing schema-v1 projects stay unchanged and require re-import into a new project to use the new registry.

Master Dataset now provides shared sorted-image browsing and per-image class moves/recycling. See [MASTER_DATASET.md](MASTER_DATASET.md) for its workflow and recovery behavior.

Annotations adds class UUIDs, content-bound bounding boxes, explicit completion, private
backups, and Home progress. Class rename/recycling paths coordinate the existing journal
with durable SQLite intent and recover through Intake. Library moves rebind observations
without replacing logical identities. Rebuild creates new image UUIDs and does not attach
old annotations automatically. See [ANNOTATIONS.md](ANNOTATIONS.md).
