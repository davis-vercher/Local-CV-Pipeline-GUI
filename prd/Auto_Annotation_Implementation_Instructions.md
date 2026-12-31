# Auto Annotate with MegaDetector

**Status** — Implementation instructions for the Windows desktop app. No feature code ships with this document.

**Goal** — From Annotations, generate editable bounding boxes across unfinished images. A person reviews every result, including images where the detector found nothing. Only explicit completion advances Home progress.

Read [Annotations](../docs/ANNOTATIONS.md), [image tracking](../docs/IMAGE_TRACKING.md) and the [manual annotation contract](Annotations_Implementation_Instructions.md) before modifying storage or navigation.

## 1. Product decisions

| Area | Confirmed behavior |
| --- | --- |
| Scope | Entire project, selected classes, current class or selected images. |
| Eligibility | Default to Not Started. Offer an explicit rerun of untouched AI results. Always exclude completed and manually edited work. |
| Animals | Enabled by default. Box every qualifying animal, including small or background subjects. Assign each the current image folder's class. |
| Other categories | People and vehicles are independently optional. Each enabled category requires a user-selected project class. |
| Confidence | Adjustable threshold with no sample preview. |
| Review | Separate Auto Annotated and No Detections filters. Neither counts as complete. |
| Hardware | Local NVIDIA CUDA inference only. Target the GeForce RTX 4070 Ti. Alert the user when unavailable. Never fall back to CPU inference. |
| Installation | Separate one-time online setup. The desktop application and inference worker run offline. |
| Operation | Keep a progress window open and block editing while running. Support pause, resume, cancellation and recovery after restart. |

**Recommended implementation choices** — Include Undo Batch for the latest batch with saved results. Use one isolated GPU worker, one active batch per project and a model-specific starting threshold. These choices can be revised independently of the confirmed behavior.

MegaDetector identifies broad categories. A Deer image containing two deer and a fox initially gets three Deer boxes. Explain this in the dialog and support correcting the fox in the existing editor. Do not move images, change Intake classifications, train a model or add dataset export.

## 2. Build the user workflow

1. Add **Auto Annotate** to the Annotations class browser and gallery. Reuse the existing save/leave guard before opening it. Disable unavailable scopes and explain why. Default to current class in a class gallery and entire project at the browser level.
2. Provide multi-select for classes and gallery images. Keep selections by UUID across pagination, show the selected count and provide Clear Selection. Resolve the entire scope independently of the visible page. Show the scope explicitly so a gallery filter cannot silently expand a selected-images run.
3. Show model version, detected GPU, enabled categories, class selectors and a synchronized numeric field and slider for confidence. Require at least one category. Resolve people and vehicles through active class UUIDs, including classes without number keys. Never infer a mapping from a folder name.
4. Offer **Not Started**, **Untouched AI results only** and **Both**. Explain that rerunning replaces all earlier AI boxes on each successfully processed image, even if the new category settings yield zero boxes. Require explicit confirmation for replacement and show the number at risk.
5. Calculate disjoint counts for eligible new, eligible rerun, complete, manual work, excluded by mode and unavailable. Count each managed image once. Disable Start for zero eligible images or invalid settings. Do not run inference for this summary.
6. On Start, freeze the eligible UUID list and settings. Open a modal progress window with processed/total, saved with boxes, saved with no detections, skipped, failed, boxes generated, elapsed time, throughput and estimated remaining time. Exclude paused time and wait for a stable sample before displaying an estimate.
7. Finish with a summary, per-image reasons for skips and failures, and actions to review each result group or retry failures. A retry uses fresh eligibility checks. Preserve class-local navigation and offer a class breakdown for multi-class runs.

## 3. Install and verify the detector

Add a separate Windows setup entry point alongside the existing launcher. Keep ML packages out of [the base requirements](../gui/requirements.txt). A missing setup must leave manual annotation, review of saved AI results and recovery available.

- Create a dedicated per-user virtual environment outside image folders. Pin a tested Windows Python, CUDA-enabled PyTorch and torchvision combination, MegaDetector package, transitive dependencies and exact weights. Record versions, artifact sources, hashes and licenses in a release manifest. Use [PyTorch's installation selector](https://pytorch.org/get-started/locally/) and the [MegaDetector repository](https://github.com/agentmorris/MegaDetector) when building the lock file.
- Start validation with **MDv5a v5a.0.1 at 0.20**, the typical threshold in the [upstream model registry](https://github.com/agentmorris/MegaDetector/blob/main/megadetector/detection/run_detector.py). This is a proposed baseline, not a measured optimum for this dataset. Verify the pinned adapter supports the full offered threshold range without an implicit higher cutoff. Document the tested range and allow changes in 0.01 increments.
- Download only during explicit setup. Verify artifacts against the release manifest before loading. Stage and smoke-test the installation before switching away from a working version. Use absolute local paths at runtime. Disable automatic weight resolution, update checks and telemetry. Test with networking blocked.
- Before enabling Start or Resume, check the environment, weights, CUDA build, device availability and actual GPU inference on a local fixture. Verify the backend and model use CUDA. CPU decoding and UI work are fine. Distinguish missing setup, invalid weights, missing device, incompatible driver/runtime and insufficient GPU memory.
- For a missing device show **No compatible NVIDIA GPU detected. Auto Annotate requires CUDA. Check your NVIDIA driver and run setup diagnostics again.** Offer Retry and Close. If a GPU fails during a run, stop dispatch, preserve commits and offer recovery. Never silently change device type, model or threshold.

## 4. Integrate with the existing code

| Module under gui/ | Responsibility |
| --- | --- |
| annotation_ui.py | Dialog, selection, modal progress, review filters, editor styling and Undo Batch confirmation. Keep all Tk calls on the main thread. |
| annotation_services.py | Share source validation with open_editor, coordinate SaveQueue, compute progress and refresh cached summaries. |
| annotation_models.py and annotation_geometry.py | Validate states, provenance, confidence and full-resolution rectangles. Keep existing manual box construction compatible. |
| annotation_store.py | Versioned migration, batch journal, result transactions, undo, validation, backup and restore. |
| New auto_annotation.py | Plan batches, enforce eligibility, manage worker lifetime and reconcile interrupted jobs. Keep independent of Tk. |
| New megadetector_worker.py | Load the pinned detector once in the isolated interpreter. Decode and infer one image at a time initially. Never open the annotation database. |

Launch the worker with an argument list and no shell. Use a versioned, bounded JSON-lines protocol over pipes. Send a job ID, item ID, attempt ID, validated local path, expected fingerprint and settings. Return matching IDs, source dimensions/orientation, model identity, device and detections or a typed error. Reserve stdout for the protocol and drain stderr separately. Reject stale, duplicate, oversized or malformed replies. Keep blocking I/O off the Tk thread and deliver events through a queue polled with Tk after().

### Eligibility and source integrity

Use the existing tracked library enumeration across all pages. Include only managed, sorted JPEGs in direct class folders. Exclude unsorted, unregistered, unsafe, missing and unreadable files. Treat unavailable or corrupt annotation storage as a blocking error. Never interpret it as an empty project.

At planning time capture the project, image UUID, class UUID, relative path, file observation, tracked SHA-256, annotation revision and store token. Recheck before dispatch and before commit using the tracking operation lock and existing store lock ordering. Release locks during inference. Revalidate active mappings, current assignment, safe path, source binding, eligible state, revision and store generation. Skip changed items with a reason. Stop the job on project or store replacement.

Read and verify the same encoded bytes used for decoding. Follow [open_editor](../gui/annotation_services.py) for JPEG checks and EXIF orientation. Omit its draft and thumbnail steps. Apply EXIF transpose once, convert to RGB and pass the oriented image to the detector. Verify that the adapter returns coordinates relative to the oriented image after undoing any internal resize or padding.

### Convert predictions

Normalize the adapter output to category, confidence and normalized top-left x, y, width, height. Resolve categories from the pinned detector's label map. Validate finite values and positive extents. Filter by enabled category and compare unrounded confidence **greater than or equal to** the chosen threshold. Keep all qualifying detections after the detector's standard postprocessing. Do not impose a largest-object rule or additional overlap suppression.

For oriented dimensions W and H, compute the following in floating point.

~~~text
x1 = clamp(x * W, 0, W)
y1 = clamp(y * H, 0, H)
x2 = clamp((x + width) * W, 0, W)
y2 = clamp((y + height) * H, 0, H)
~~~

Use validate_rectangle and BoundingBox.create with stable class IDs. Preserve the existing one-image-pixel minimum. For a 4000 × 3000 image, (0.10, 0.20, 0.25, 0.30) becomes (400, 600, 1400, 1500). Fail the item on malformed predictions or invalid qualifying geometry and preserve its prior document. Only a successful inference with zero qualifying predictions produces No Detections.

## 5. Persist results safely

The current SQLite store uses user_version 1, positional inserts and a save path that deletes and reinserts boxes. Update readers, writers, validators, summaries and restore together. Use explicit column lists. Preserve the private storage location, lifecycle evidence and OUTDOOR_VISION_APP_DATA override.

**Migration** — Create and validate a pre-migration snapshot before upgrading an existing store. Under exclusive application coordination, migrate transactionally to version 2. Create new stores directly at version 2 through the existing initialization flow. Preserve existing IDs, timestamps, revisions, classes, intents and completion. Treat legacy boxes as manual. Update both connection and restore version checks. Validate old backups in their original format and migrate a staged copy before restoring. Reject unknown newer versions. Roll back on failure and retain the original.

| Record | Required additions |
| --- | --- |
| documents | Add auto_annotated and no_detections states, plus the generating batch ID for untouched results. Keep Not Started represented by absence of a document. |
| boxes | Persist origin, original detector category, confidence, model/version, batch ID and whether a human adjusted the prediction. Carry fields through save, reload, relabel, resize and editor undo/redo. |
| batches | UUID, project, immutable settings and model digest, scope, device, timestamps, status, store identity and undo availability. |
| batch_items | Unique batch/image pair, planned identity and revision, attempt ID, status, error, committed revision, result counts and validated before-image for latest-batch undo. Use an explicit absent marker for new images. |

Use one transaction per successful image. Refactor save_document so the checked document write and journal update share a connection and transaction. Verify the expected revision and store token inside the transaction. Write the entire replacement, record its prior state and resulting revision, advance metadata and commit together. Update progress only after commit. On any failure retain the old boxes. Never call two separately committing methods for this operation.

Preserve periodic validated checkpoints, including during large runs and at pause, finish and shutdown. Surface backup errors separately from committed results. Validate journal references and AI fields in backups. After restore invalidate old workers and plans. Require fresh eligibility checks before using restored pending work.

## 6. Review and completion

| Event | Result |
| --- | --- |
| Successful detection with boxes | Auto Annotated, no completion timestamp |
| Successful detection without qualifying boxes | No Detections, zero boxes, no completion timestamp |
| Open or navigate without editing | State unchanged |
| Human adds, changes, relabels or deletes a box | In Progress, protected from reruns and batch undo even if all boxes are deleted or edits are reversed |
| Mark Complete or Mark Complete & Next | Complete with a completion timestamp, including explicitly reviewed zero-box images |
| Edit a completed image | In Progress under existing rules |

Include both AI states in Unfinished and expose them individually in the gallery. Update state validation, counts and navigation everywhere. Preserve Home's completed/assigned calculation. Keep a newly completed image visible until navigation, then skip entries outside the filter.

Show untouched AI boxes with blue dashed outlines and an AI label plus confidence. Use solid outlines for manual or adjusted boxes and indicate completed review separately. Preserve selection handles and readable text cues independent of color. Show original confidence as historical after adjustment. Keep the existing per-image Undo/Redo separate from Undo Batch.

## 7. Pause, cancel and recover

- Drain pending saves and resolve save errors before acquiring the batch editing guard. Prevent competing mutations through other entry points, including Master Dataset, Intake, class operations, library moves and restore. Do not hold a SQLite transaction open across the run.
- **Pause** stops dispatch, settles the current item, persists Paused and releases the modal editing guard. Allow review while paused. Resume drains saves again, reacquires the guard, verifies the pinned setup and rechecks pending items. Never replace work edited during pause.
- **Cancel** confirms that saved results remain, settles or invalidates the in-flight attempt, marks remaining items cancelled and releases the guard. Window close must offer Pause and Close, Cancel Batch or Continue Running. Application shutdown should pause durably and reap the worker.
- **Restart** treats an abandoned Running job as Interrupted after verifying no live owner. Offer Resume or Cancel. Reset uncommitted in-flight items to pending. Reconstruct totals from committed journal entries. Never replay successful items. Use a new attempt ID and ignore late responses. Handle a hung worker with a bounded shutdown and safe retry.
- Continue after isolated image errors. Stop on database failure, lost GPU, invalid setup or worker protocol failure. Report the affected image and actionable reason without recording a false empty result.

## 8. Undo the latest batch

Offer **Undo Batch** for the latest run that committed results, including a cancelled run. Require it to be stopped first. Show the batch date, settings, number eligible for reversal and number protected. Confirm before changing anything. A newer run supersedes the prior undo opportunity on its first successful commit. Warn before starting that run.

For each item require the same image identity, compatible source and class bindings, generating batch ID, exact committed revision and untouched AI state. Skip edited, completed, superseded or conflicting records. Restore a rerun's previous AI document and provenance with a fresh revision. For an originally absent document, remove the generated document and boxes. Invalidate stale editor sessions and queued writes by rotating the store generation atomically with undo, preventing revision reuse after deletion. Validate all restored class references.

Commit reversal and journal status together. Report restored, removed and protected counts. Disable repeat undo after success and discard obsolete before-images while retaining provenance needed by surviving boxes. Never restore a whole database to undo one run.

## 9. Delivery and acceptance

Implement in this order. First build migration and state tests, then the planner and fake worker, then GPU setup and adapter, then the modal workflow, review and undo. Finish with recovery and hardware tests.

| Test | Required result |
| --- | --- |
| Existing project and old backup | Upgrade and staged restore preserve manual boxes, class IDs and completion. Missing initialized storage still blocks writes. |
| Four scopes, multiple pages, duplicate file contents | Correct UUIDs exactly once. Completed empty images and manual zero-box work remain protected. |
| Mixed categories and thresholds | All qualifying animals inherit the folder class. Optional mappings work. Test below, equal and above threshold. |
| EXIF 1 through 8 | Asymmetric fixtures align with the editor at full resolution. Include border boxes, tiny subjects and invalid coordinates. |
| Rerun | Success replaces old predictions without duplicates. A genuine empty result clears old boxes. Failure preserves them. |
| Interruptions | Kill the worker and app before and after commit. Resume produces no duplicate results. Pause, edit, resume protects the edit. |
| Undo | Mix new, rerun, edited, completed and zero-box results. Restore only untouched items. Reject stale saves and repeated undo. |
| Progress | A run on 100 Not Started images with 80 positive and 20 empty results adds zero completions. Reviewing one of each adds two. |
| Offline RTX 4070 Ti | Run a representative local batch with networking blocked. Record exact versions, peak GPU memory, throughput, failures and review corrections. Verify no CPU inference when CUDA is disabled. |

Run the existing unittest suite from gui/ with python -m unittest discover. Add deterministic fake-worker tests requiring no GPU or network. Keep real GPU tests opt-in. Update both READMEs and the Annotations guide with setup, disk locations, offline behavior, troubleshooting, review and undo limits. Record measured results separately and identify any untested hardware paths.
