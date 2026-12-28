# Durable Image Identity: Technical Proposal

**Status:** Proposed implementation plan. No application changes are included in this document.

**Requirements baseline:** [Image Identity, Fingerprinting, and Standardized Intake Naming PRD v1.0](Outdoor_Vision_CV_App_Image_Identity_Fingerprinting_PRD_v1.0.pdf). The PDF is marked Pending Approval; this proposal translates its requirements into repository changes and calls out implementation decisions. It does not change the PRD's product scope.

## 1. Intended outcome

Every JPEG successfully imported through Intake receives an immutable UUIDv4, an encoded-byte SHA-256 fingerprint, and a project-lifetime sequence filename. Sorting, Undo, class renames, and supported same-project reconciliation preserve that identity. Sorted images remain tracked after leaving the Intake queue.

The UUID identifies one imported physical instance. The fingerprint describes the bytes copied at import. Two byte-identical imports receive different UUIDs and may have equal fingerprints. Neither the filename nor the fingerprint is the record's primary key.

This release establishes the foundation that future annotations can reference by `(project_id, image_id)`. MegaDetector, bounding boxes, annotation storage, duplicate detection, species classification, and dataset export remain outside this change.

## 2. Gaps in the current implementation

| Area | Current implementation | Proposed change |
| --- | --- | --- |
| Image records | `QueueItem` in `gui/intake_services.py` tracks a mutable filename, batch, source-relative path, and queue order. | Add persistent managed-image records keyed by UUID; keep queue membership separate. |
| Sorted images | `classify_item()` removes the item from the manifest. | Retain the image record and update its path and lifecycle state. |
| Import names | `discover_source()`, `available_name()`, and `_copy_file_exclusive()` retain source names and append collision suffixes. | Allocate `IMG0000001.jpg` through `IMG9999999.jpg` across the entire project. |
| Copying | The copy helper writes directly to an exclusive final destination in 1 MiB chunks, without a digest. | Copy and hash into a temporary file, then finalize and commit with recovery intent. |
| Persistence | `IntakeStore` atomically replaces a queue-only JSON manifest; it has no last-known-good backup or operation journal. | Introduce a validated unified manifest, backup, persistent pending operation, and guarded recovery. |
| Source boundary | Discovery rejects overlap with `intake/unsorted`, rather than the complete destination project. | Reject sources anywhere within the destination project and unsafe overlaps. |
| Class mutations | Folder operations and mapping changes are coordinated partly in `gui/intake_ui.py`. | Move folder, image-record, and mapping coordination behind a service boundary. |
| Home statistics | `scan_project()` counts recursively by extension. | Count confirmed managed images and report valid unregistered JPEGs separately. |
| Review | `review_dataset()` counts direct class files by extension. | Count present managed images in direct classes and show separate unregistered/invalid findings. |
| Repair | `repair_manifest()` registers direct unsorted JPEGs without durable identity. | Replace it with backup recovery and an explicitly confirmed rebuild covering the PRD's permitted locations. |

Keep the standalone `gui/jpg_sorter.py` and its `gui/file_operations.py` workflow separate from these project-managed changes.

## 3. Proposed module boundaries

Retain the current UI/service separation and standard-library JSON storage. No additional third-party dependency is required for UUID generation or hashing.

| File | Responsibility |
| --- | --- |
| New `gui/image_models.py` | Manifest, managed-image, batch, queue, pending-operation, statistics, and read-model dataclasses; strict serialization validation. |
| New `gui/image_store.py` | Per-project locking, load/save, atomic replacement, backup validation/restoration, and schema handling. Evolve the current `IntakeStore` implementation here. |
| New `gui/image_paths.py` | Safe project-relative paths, Windows comparison keys, reparse-point checks, and safe filesystem inventories. |
| New `gui/image_naming.py` | Sequence capacity, whole-project name occupancy, reservations, and collision-driven allocation. |
| New `gui/image_copy.py` | Cancellable 1 MiB streaming copy/hash, temporary-file handling, and standalone hashing for reconciliation/rebuild. |
| New `gui/image_tracking.py` | Managed-image lookup, import commits, identity-preserving moves, class mutation coordination, and interrupted-operation recovery. |
| New `gui/image_reconciliation.py` | Complete project scans, one-to-one relocation matching, staged changes, summaries, and rebuild staging. |
| Existing `gui/intake_services.py` | Intake discovery, queue policy, class validation, and Review orchestration; delegate tracking changes to the new services. Remove the old queue-only identity model. |
| Existing `gui/intake_ui.py` | Aggregate Preview/Results, progress/cancellation, recovery messages, and Image Details. No direct record or JSON mutation. |
| Existing `gui/project_services.py` | Project/library operations and integration with managed statistics. Replace extension-only counting for the project-managed app. |
| Existing `gui/app_models.py`, `gui/app_storage.py` | Add derived project-card statistics and tracking availability; preserve stable project IDs and app registry compatibility. |
| Existing `gui/outdoor_vision_app.py`, `gui/home_logic.py` | Refresh orchestration, persistent unregistered warnings, result details, and managed labeling denominator. |

Keep low-level model/path/copy modules independent of Intake and project orchestration to avoid circular imports. UI code calls services using project and image IDs, and receives immutable read models/results. Existing service entry points may delegate during the refactor; do not maintain two authoritative tracking stores.

## 4. Unified manifest and invariants

### Storage location and version

Keep the current private location, keyed by stable project ID:

```text
%LOCALAPPDATA%/OutdoorVisionCV/intake/<project_id>/
    manifest.json
    manifest.backup.json
    mappings.json
```

Continue honoring `OUTDOOR_VISION_APP_DATA` and the existing fallback in `default_app_data_dir()`. Use manifest schema version **2**. The `intake` directory name can remain for compatibility even though the manifest now covers all managed project images.

The app-level registry remains separate. Its image counts are display caches, not a second image registry. Class mappings may remain in `mappings.json`; operations that affect both files must journal the mapping changes.

### Manifest fields

| Field | Meaning |
| --- | --- |
| `schema_version` | Required supported integer, initially `2`. |
| `project_id` | Exact binding to the registered project's existing stable ID. |
| `revision` | Monotonically increasing committed state revision for stale-request checks and cache synchronization. |
| `next_filename_sequence` | Next unallocated sequence; `1` initially. Permit `10000000` only as the exhausted sentinel. Never decrement during normal rollback. |
| `images` | Collection of managed-image records, serialized as an array so duplicate IDs can be rejected explicitly. Build UUID/path indexes in memory. |
| `batches` | Import/recovered-batch records with provenance and aggregate outcomes. |
| `queue` | Ordered, unique list of image UUIDs; contains only unsorted managed images. |
| `pending_operation` | Null or a typed, phase-specific recovery intent with before/after values. |
| `last_successful_reconciliation_at` | UTC timestamp, null until a full project reconciliation commits. |
| `statistics` | Last committed managed/unregistered summary, observation time, and revision; detailed findings retained as appropriate for the UI. |

### Managed-image fields

| Field | Meaning |
| --- | --- |
| `image_id` | Canonical lowercase, hyphenated UUIDv4 generated using `uuid.uuid4()`. |
| `sha256` | Lowercase 64-character hexadecimal digest of the complete encoded JPEG bytes. |
| `assigned_filename` | Original sequence filename, immutable after normal import. Nullable only for explicitly rebuilt nonstandard files. |
| `current_relative_path` | Current location relative to the project root; the filename may differ from `assigned_filename`. |
| `lifecycle_state` | `unsorted`, `sorted`, or `other`. `other` covers an externally relocated managed image outside the direct supported Intake locations. |
| `original_source_filename`, `source_relative_path` | Original source metadata, preserved through moves. Nullable with an explicit recovered provenance marker after rebuild. |
| `batch_id`, `imported_at` | Reference to a persisted batch and original UTC import time. A rebuild uses its own recovery timestamp and discloses that the original import time is unknown. |
| `encoded_size_bytes` | Byte length of the imported encoded file. |
| `width`, `height` | Stored encoded-image dimensions when available, without modifying image bytes. |
| `provenance_status` | `imported` or `recovered`; prevents reconstructed metadata from appearing original. |

Each batch stores its UUID, UTC timestamp, historical absolute source root, outcome/status, candidate/result counts, and aggregate bytes. Historical source paths are provenance only and must never be used as current destinations. A recovered batch has an explicitly unknown source root.

### Validation and queue rules

- Validate types without permissive coercion, supported schema, project binding, UUIDv4 syntax/uniqueness, digest syntax, timestamps, nonnegative sizes, dimensions, batch references, sequence range, and pending-operation structure. Reject duplicate JSON object keys as well as duplicate image IDs.
- Reject duplicate current paths under Windows case-insensitive comparison. Equal hashes are valid and are not a uniqueness constraint.
- Persist relative paths with `/` separators and original component case. Reject absolute, drive-relative, UNC, parent-traversing, or Windows-special components; reject unsafe links in the root or path ancestry before filesystem access.
- Queue entries reference image IDs, never filenames. An unsorted record belongs once in the queue; a sorted/other record does not. Missing or ambiguous records may remain retained, but only present files are offered for sorting.
- Preserve the existing approved batch order, Skip-to-end behavior, and active-session multi-step Undo. Snapshot and freeze the confirmed import order; assign sequences in that order rather than re-sorting on generated names.
- Derive direct class membership from the current relative path to avoid a separately editable class field. Reconciliation adjusts lifecycle/queue membership when a tracked image changes location; newly reconnected unsorted entries can be appended deterministically without disturbing the surviving queue.

`other` and the recovered-field representation are proposed internal representations, not additional import locations or a sorted-image browsing feature.

## 5. Filename allocation and streaming import

### Preview and capacity

Discovery remains content-based JPEG validation and read-only. Do not allocate UUIDs, hash complete files, reserve sequences, or write tracking state before confirmation. Preview reports valid/invalid/skipped counts, bytes, destination, available sequence capacity, and aggregate standard-format rename count.

Pass the destination project root explicitly to discovery. Reject sources inside that root, and reject source ancestors/other overlaps that would recursively include the destination. Allow a source inside another project: it remains a normal copy with a new destination identity.

Available capacity is the remaining sequence interval minus occupied candidate names in that interval, not simply `9999999 - next + 1`. Inventory every filesystem entry name across the complete safe project tree, including directories and non-JPEG entries, using case-insensitive comparison. Fail preflight if fewer usable values remain than valid confirmed candidates. If the complete inventory cannot be obtained, do not guess that a name is free.

### Per-file commit protocol

Under the project's operation lock, reload current state and revalidate the confirmed source/destination, available capacity, and expected source size/metadata. Then:

1. Find the next available standard name using the complete project inventory. Persist an advanced sequence counter and `pending_operation` containing operation ID, temporary path, intended final path, candidate provenance, and phase `reserved`. Allocation is durable before copying; abandoned values become gaps.
2. Exclusively create a uniquely named temporary file in `intake/unsorted` on the destination filesystem. Stream the source once using `READ_SIZE = 1024 * 1024`: read, update one `hashlib.sha256()` digest, write, and report bytes. Check cancellation between chunks.
3. Flush, `fsync`, and close the temporary file. Confirm the expected byte count and check for source changes while copying. Preserve basic timestamps/metadata where Windows permits. Store the computed digest, byte count, dimensions, and phase `copy_ready` in the pending intent.
4. Recheck the complete project tree for the intended basename immediately before finalization. If newly occupied, reserve a later sequence and update the intent; do not overwrite or alter the occupying entry. Finalize using a Windows no-overwrite move from temporary to final path. Do not use `os.replace()` for JPEG finalization.
5. Once finalization succeeds, generate the image UUIDv4 and persist it with the complete intended record in the recovery intent. Recovery reuses any persisted UUID rather than generating another one. A crash before this UUID is durable has not created a committed managed image.
6. Atomically commit the image record, queue entry, batch progress/outcomes, advanced counter, and applicable statistics; clear the pending intent in that same manifest replacement.
7. Increment the reported completed count only after durable tracking state agrees with the finalized file. Preserve completed imports if a later candidate fails or the user cancels.

Hash the exact encoded bytes; never decode/re-encode, normalize EXIF, or derive the digest from pixels. Extension normalization changes only the managed copy's name. Import does not compare new hashes to existing hashes or issue duplicate warnings.

Preview's proposed rename count is provisional because project occupancy can change before confirmation/finalization. Results report actual aggregate standard-format renames, completed files/bytes, source failures, cancellation, and destination/systemic errors. Preserve per-file failure details for failures, but remove the old original-to-generated rename detail list from Preview/Results.

### Cancellation and failures

Source-read failures remain per-file failures; stop the batch on destination or persistence failures. Delete only the active operation's known incomplete temporary artifact. Never leave an incomplete file counted as managed. If finalization occurred, either complete its recorded commit or roll it back; unresolved ownership/state blocks further conflicting actions.

Before finalization, cancellation removes the incomplete temporary copy and leaves any reserved sequence unused. After finalization, finish or roll back the short protected commit before honoring cancellation. Do not begin later candidates. Batch recovery identifies interrupted status and completed counts without inventing outcomes for candidates not started.

## 6. Durable writes, backups, and recovery

Filesystem moves and JSON replacement cannot be one atomic transaction. Use a persistent operation intent to bridge them; an atomic JSON write alone is insufficient.

### Store behavior

- Keep the per-project reentrant lock, keyed by the private manifest path. Read the latest state under that lock before any mutation. UI requests carry an image ID plus expected revision/path so stale actions are rejected.
- Serialize overlapping project operations through one coordinator. Disable conflicting controls during import, Refresh commit, recovery, class mutation, project rename/delete, and library relocation. Never wait for a worker-held lock on the Tkinter thread.
- Treat one writer process as the supported model. Add a process-level writer guard for the same application-data directory so a second app instance cannot bypass the in-process locks. The guard should fail promptly with a clear message rather than blocking a window.
- Serialize and validate the entire proposed manifest before writing. Write a same-directory temporary JSON file, flush, `fsync`, close, then atomically replace the destination. Clean up only temporary files owned by that write.
- Promote an existing active file to the last-known-good backup only after full validation and project binding checks. Never let unreadable, corrupt, or unsupported active state overwrite a valid backup.
- Before consuming a reserved sequence or relying on a generated UUID during an irreversible step, make the relevant high-water mark/recovery intent durable in the validated active and backup states. On restoration, retain the maximum trustworthy sequence watermark; normal rollback never lowers it. Exercise backup-write failures explicitly, rather than assuming a previous backup contains the latest allocation.
- Do not treat backup restoration as permission to forget a pending operation. A validated backup may contain an intent; resolve it before enabling mutations. Keep the completed intended record recoverable before clearing an import intent.

### Recovery decisions

| Interrupted operation | Expected recovery |
| --- | --- |
| Reserved import with no completed copy | Remove its known temporary artifact if present, preserve the advanced sequence, and mark the batch interrupted. |
| Complete temporary import, final path absent | Validate the staged artifact against recorded size/hash and finalize/commit, or safely roll back. |
| Final import path exists, image record not yet committed | Use the pending intent to verify ownership/content and complete the record with its persisted UUID, if present. Do not adopt an unrelated occupying file. |
| Sort or Undo | Inspect before/after paths and recorded intent; complete the path/queue update or restore the original file/state. |
| Class rename | Recover both ordinary and case-only rename phases, affected image paths, and mapping before/after values. |
| Class recycling | Persist affected image IDs and mappings before calling `send2trash`. If recycling succeeded, finish record/mapping cleanup; if it failed and the folder is intact, retain them. |
| Conflicting paths, unreadable artifacts, or uncertain ownership | Keep the intent, block conflicting changes, and show an actionable recovery error. Do not guess based on matching filenames alone. |

Attempt recovery on app startup or project/Intake entry before changes are allowed. Recovery is idempotent: restarting it must not duplicate records, copy an image twice, allocate a second persisted identity, or reuse a consumed sequence. Preserve a durable error/pending state if rollback also fails.

## 7. Identity-preserving Intake operations

Replace `_item_identity()` and stale-item matching based on batch/name/source tuples with UUID lookup and expected-state validation. Replace `ClassificationRecord`'s authoritative absolute paths with image ID and project-relative before/after state; resolve the current project root at execution time.

| Operation | Required transition |
| --- | --- |
| Sort | Journal the move, move the JPEG into a direct class, retain the record, update path/state, and remove only its queue entry. |
| Undo | Verify the same image is still at the expected sorted path; move back, update path/state, and restore queue position using the existing active-session Undo policy. |
| Skip | Update queue order only. No UUID, hash, path, filename, or provenance changes. |
| Destination name collision | Reserve the next project sequence, move under that standard name, and disclose the rename. Keep the UUID, digest, and original `assigned_filename`. |
| Class rename | Rename the actual folder first, including the temporary step for case-only changes; then commit path changes for all managed descendants of that direct class and update mappings under the recorded intent. |
| Class recycle | After successful recycling, remove records for all managed descendants, not just the direct files counted in Review; remove affected queue references/mappings. Retain batch history. |
| Project rename/library relocation | Keep project/image IDs and relative image paths. Resolve future operations against the registry's current root. |

Mapping saves and record changes must move into the service layer. If a reversible operation's persistence fails, restore its pre-operation filesystem and mapping state without rolling back allocated sequence numbers. If completion/rollback cannot be proved, leave recovery required and do not return success. Clearing or leaving the sorting session still clears session Undo history as today.

## 8. Refresh reconciliation and managed statistics

### Complete scan, then stage, then commit

Replace the project-managed use of `scan_project()`/`apply_scan_results()` with a result that carries staged manifest changes and detailed findings. For each project:

1. Load/recover trusted state and obtain an operation snapshot/revision. Scan the registered root without following symlinks, junctions, reparse points, or paths escaping the root. A missing/inaccessible project root is a project failure, not proof that all images were deleted.
2. Confirm managed files at recorded safe paths without recomputing their digests. Normal Refresh does not detect or refresh in-place byte edits; stored hashes describe import/rebuild bytes until a separately defined audit exists.
3. Collect otherwise-unregistered `.jpg`/`.jpeg` candidates and validate JPEG content. Deterministically invalid files are findings and are neither hashed nor counted as valid unregistered JPEGs. An inability to enumerate/read/validate sufficiently to establish a complete scan makes reconciliation incomplete and prevents destructive application for that project.
4. For missing records only, filter valid candidate files by encoded size. Hash matching-size candidates as needed in 1 MiB chunks, at most once per candidate per scan. Build groups by `(size, sha256)` across all missing records and candidate paths.
5. Reconnect only groups containing exactly one missing record and one candidate. Update the path, lifecycle, and queue placement while preserving identity and provenance. Keep the physical candidate filename; Refresh does not rename images.
6. For groups with multiple records or candidates, retain every affected missing record and adopt no candidate. Report all paths/IDs in expandable details. Do not greedily choose the first match.
7. Remove records with no matching candidate only after the complete scan succeeds. Clean queue references and recompute managed counts. Unknown JPEGs remain unregistered.
8. Revalidate revision, cancellation, and relevant filesystem observations at the commit boundary. Apply the staged manifest/path/removal/statistics changes in one atomic replacement under the project lock. On cancellation or an incomplete/failed authoritative commit, apply none of that project's staged changes.

Matching is strictly within the same registered project. Do not use fingerprints from another project, and do not opportunistically register unknown files. Once an intent is present, recovery takes precedence over Refresh changes.

Refresh cannot provide a filesystem snapshot while an external program is moving files. Detect observed changes before commit and retry/fail the affected project conservatively. Do not claim protection against arbitrary concurrent external mutations.

### Statistics and cache ownership

The authoritative per-project result records the managed confirmed total, unregistered valid count, invalid/unreadable findings, ambiguous matches, relocations, removals, and last successful reconciliation time. A retained ambiguous/missing record is excluded from the confirmed-present total.

Keep `ProjectRecord.total_images` as the managed confirmed total for existing Home calculations. Add cached unregistered count, observation/revision, and tracking-availability fields. A successful authoritative manifest commit publishes its derived summary to the app registry through a serialized cache-update path; a failed cache update is reported as a display-cache problem and retried from trusted manifest state. It must not masquerade as failed reconciliation or cause a second image mutation. The app registry can be reconstructed from the manifest after interruption.

Home's explicit Refresh audits projects in a worker and shows progress, Cancel, a summary, and expandable locations/errors. A cancelled run can include already committed projects; clearly identify those and leave every incomplete project's prior manifest/statistics intact. The brief commit is a non-cancellable boundary; check cancellation immediately before it.

`refresh_project_record()` should publish current managed statistics after successful Intake operations rather than perform destructive reconciliation in the background. `_return_home()` currently triggers `_refresh_statistics()` automatically; split lightweight cache refresh from the explicit Home audit so navigation does not silently remove missing records. Recovery may run at startup; ordinary navigation must not register unknown files.

Review counts only present managed files directly inside each direct class, preserves class ordering and nested-folder warnings, and separately reports valid unregistered and invalid files. Intake's queue count includes only present managed unsorted entries. Continue using the existing labeled count and display clamp with the managed denominator; sorting into Intake classes does not establish a new bounding-box labeling definition.

## 9. UI changes

- Replace filename-collision metrics in Preview/Results with available sequence capacity and aggregate standard-format rename counts. Preserve import progress, cancellation, and per-file error reporting.
- Add a read-only **Image Details** action near **Open Image Externally** for the current unsorted image. Show current and originally assigned filenames, full UUID, full digest, relative location, original filename/source-relative path, batch/time, encoded size, and dimensions.
- Label the digest exactly **SHA-256 (encoded file bytes)**. Use selectable read-only text, **Copy UUID**, and **Copy SHA-256** actions; long values must remain accessible at minimum size and common Windows scaling.
- Suspend sorting shortcuts while the dialog has focus. Escape closes it; clipboard failure leaves it open. Show stored metadata even when the image cannot render. Opening details never hashes or changes the file.
- Replace **Repair Intake Queue** with the appropriate backup recovery/rebuild state. Block all conflicting changes when tracking state is untrusted, including class rename/recycle and Refresh application.
- Show a persistent compact Home warning such as **3 unregistered JPEGs**. Provide paths through Refresh/Review details rather than mixing unknown files into managed totals.
- Deliver worker progress through queues polled by Tkinter's main thread, following the existing `_run_worker()` pattern. Target at least one meaningful progress update per second; suppress stale callbacks after a controller is disposed.

## 10. Existing projects and destructive rebuild

The PRD explicitly excludes legacy-data migration and existing-image backfill. Do not silently upgrade the queue-only schema or fabricate historical image identities.

| Encountered state | Proposed behavior |
| --- | --- |
| Newly created project | Initialize an empty schema-v2 manifest, with sequence `1`, as part of successful project creation. Account for initialization failure before reporting creation complete. |
| Valid schema-v2 active manifest | Load, validate, and resolve any pending operation. |
| Damaged/missing active manifest with valid compatible backup | Restore the backup, preserve trustworthy allocation watermarks, and recover pending work before mutation. |
| Existing schema-v1 queue manifest | Preserve it unchanged; explain that it has no durable identity records. Block the new tracking mutations for that project. Offer a new project with normal Intake re-import; do not call schema-v1 data corrupt or automatically rebuild it. |
| Missing tracking state in an existing nonempty project, or active and compatible backup both unusable | Do not create an empty manifest over the loss. Block changes and offer explicit **Rebuild Tracking Records**. |
| Unknown newer schema | Preserve it and report unsupported state. Do not fall back to an older backup or overwrite newer data with this app version. |

For an existing known-empty project without legacy state, an explicit initialization path may create empty v2 state after safe inspection. Existing registry counts must not be presented as newly verified managed counts before trusted tracking state is available. Registry-field defaults are backward-compatible serialization, not image migration.

Rebuild requires explicit confirmation of UUID/provenance/history loss. Stage the rebuild before replacing state:

1. Validate/hash only direct JPEG files in `intake/unsorted` and direct JPEGs in direct class folders under `intake/sorted`. Ignore/report nested class folders and unsafe entries as required.
2. Assign new UUIDv4 values and a recovered batch; use explicit unknown provenance. Preserve every physical filename. Recognize assigned sequence names only when they match the exact standard format and valid numeric range; nonstandard files have unknown original assigned sequence/name.
3. Order recovered unsorted queue entries case-insensitively by filename. Derive sorted/unsorted state from the supported location.
4. Set the next sequence above the highest trustworthy recognized/reserved value, considering a safe whole-project name inventory as well as any validated surviving counter. Continue honoring occupied names outside rebuild's registration locations.
5. Atomically publish the rebuilt manifest and establish its validated backup before reporting recovery complete. Cancellation before publication leaves prior state unchanged. A failure establishing the backup leaves recovery incomplete and blocks conflicting work until resolved.
6. Show registered, omitted, invalid, and warning counts. Unselected files remain unregistered.

A rebuild cannot recover identities or historical sequence allocations whose only metadata has been destroyed and whose files are gone. Disclose that limit; the PRD's normal non-reuse guarantee depends on surviving trusted state. Rebuild is the explicit recovery exception to Intake-only registration, not an ordinary folder adoption feature.

## 11. Implementation order and verification

Implement the foundation before changing UI labels, so no screen claims durable tracking while mutations still use the old queue-only behavior.

| Step | Deliverable | Verification before proceeding |
| --- | --- | --- |
| 1 | Models, strict validation, v2 store, backup rules, locking, schema/initialization handling. | Round trips; malformed/duplicate UUIDs; unsafe paths; wrong project/schema; active/backup corruption; atomic-write and backup failure injection. |
| 2 | Naming allocator, streaming copy/hash, and journaled import. | Exact source/copy bytes and SHA-256; `.jpeg` normalization; 1 MiB boundaries; repeated equal-byte imports with different IDs; cross-batch sequencing; whole-project case-insensitive collisions; exhaustion; cancellation; restart at each phase. |
| 3 | UUID-based queue, Sort/Skip/Undo, and journaled class mutations. | Identity retention after sorting; repeated Undo; stale actions; collision renames; mapping rollback; case-only class rename; recycle success/failure; crash recovery and non-decreasing sequence counters. |
| 4 | Reconciliation, managed statistics, Review, and app cache integration. | Expected-path confirmation with no hash calls; unique and ambiguous relocation groups; invalid/unknown files; missing roots/records; project boundaries; failed/cancelled staged scans; partial multi-project completion; cache recovery. |
| 5 | Preview/Results, Image Details, Refresh progress/Cancel, warnings, and recovery/rebuild UI. | Metadata read models; clipboard actions; focus/hotkey isolation; render failure; long values/scaling; disposal; explicit rebuild cancellation and loss disclosure. |
| 6 | Documentation and representative performance verification. | 5,000-10,000 record projects, responsive progress, measured JSON/fsync costs, complete manual checks, and repository regression suite. |

Extend `gui/test_intake_services.py`, `gui/test_project_services.py`, `gui/test_home_logic.py`, and `gui/test_intake_ui.py`; add focused tests for the new model/store/copy/naming/reconciliation modules. Use temporary project/application-data roots, controlled JPEG fixtures, and mocked recycling for automated checks. Test hashing chunk mechanics separately from JPEG admission so synthetic byte fixtures do not become supported non-JPEG imports.

Inject failures before/after each filesystem finalization, UUID-intent write, manifest replacement, backup replacement, mapping write, rollback, and reconciliation commit. Verify physical files, manifest, queue, high-water counter, and reported outcomes together; checking only a returned success value is insufficient.

Run the established regression command from the repository root:

```powershell
python -m unittest discover -s gui -p "test_*.py" -v
```

Update both READMEs and add a short internal integration guide for record lookup and supported mutation entry points. Document SHA-256 semantics, private storage/backup behavior, import naming, unregistered files, recovery limits, and the active-session Undo boundary.

### Performance considerations

Build UUID/path indexes once per loaded revision. Use name-only project inventories for allocation, and avoid JPEG decoding during occupancy checks. The PRD requires whole-project collision checks before reservation and again before finalization; a single stale batch snapshot is insufficient. Benchmark that scan cost as well as JSON serialization, backup writes, and `fsync` calls before declaring the 10,000-image target met.

Keep filesystem scans, copying/hashing, recovery, class recycling, bulk path updates, and JSON serialization off the GUI thread. Process candidate bytes in bounded chunks, reuse candidate digests only within the current reconciliation, and coalesce progress messages. Do not introduce SQLite or defer durability to a later batch save to meet performance targets.

## 12. Completion criteria

The implementation is ready when imported and sorted images retain stable identities through every supported operation; copies remain byte-identical; filenames and allocation watermarks obey the naming contract; recovery never silently substitutes identities; and Refresh/Review/Home consistently distinguish managed, unregistered, invalid, and unresolved images.

All applicable acceptance criteria and tests in PRD sections 17-18 must pass, including controlled interruption and manual GUI verification. Any implementation change to identity semantics, hashing input, registration boundaries, naming, or reconciliation rules must be resolved against the PRD before shipping.
