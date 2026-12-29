# Annotations: Implementation Instructions

**Status:** Implemented in the repository based on confirmed user choices and the six approved review recommendations. This document remains the implementation contract; see [the Annotations guide](../docs/ANNOTATIONS.md) for usage and recorded verification.

**Scope:** Add manual bounding box annotation to the existing local Windows application. YOLO dataset creation belongs to a future, separate Project Tool and is outside this implementation.

**Baseline:** Read this document alongside [managed image tracking](../docs/IMAGE_TRACKING.md), [Master Dataset](../docs/MASTER_DATASET.md), and the current code. Preserve existing image UUIDs, encoded-byte fingerprints, Intake behavior, and recovery contracts.

## 1. Confirmed requirements

| Topic | Decision |
| --- | --- |
| Tool name and access | Add an **Annotations** tile to Project Tools and an **Annotate** button to the Master Dataset single-image viewer. Both use the same annotation editor. |
| Eligible images | Managed images imported through Intake and assigned to direct project class folders. Unsorted and unregistered images cannot be annotated. |
| Annotation type | Axis-aligned bounding boxes only in this release. Leave room for future annotation types. |
| Multiple objects | Allow multiple independent boxes on an image, including multiple boxes with the same class. |
| Drawing | Create a rectangle by clicking and dragging with the mouse. |
| Editing | Resize by dragging sides or corners; move, delete, and relabel individual boxes. Include Undo/Redo. |
| Image navigation | Class galleries and Previous/Next navigation, with progress counts and unfinished-image filters. |
| Default box label | Each newly drawn box defaults to the image's current class-folder name. |
| Other labels | A selected box can use any existing project class, including a class without an Intake number-key mapping. |
| New classes | Users can create a normal project class while relabeling a box. Create its Intake class folder and make it available throughout the project, without automatically assigning a number key. |
| Image location | Changing a box label does not move or copy the image. |
| Moving an image | Preserve its boxes and their labels when its class folder or filename changes. New boxes use its new current folder class. |
| Renaming a class | An app-driven class rename preserves the class identity, updates its displayed name across project annotations, and preserves completion. |
| Saving | Autosave after each completed edit, with visible Saving, Saved, and error states. |
| Completion | Explicit **Mark Complete** action. Track Not Started, In Progress, and Complete. A deliberately reviewed image may be Complete with zero boxes. |
| Editing completed work | Changing an individual box's geometry or class assignment, or adding/deleting a box, returns the affected image to In Progress. Renaming the project class itself is an explicit exception and preserves completion. |
| Storage protection | Distinguish first use from missing previously initialized storage. Provide validated rolling backups, a visible backup timestamp, and explicit restore. |
| Home project-card progress | Wire each project's existing main-page status bar to saved annotation completion. Its bar, completed/total caption, and percentage must use the same completion calculation as Annotations and refresh after relevant changes. This is required in this release. |
| Deferred image controls | Zoom and pan are deferred. Fit the whole image to the available editor area without cropping. |
| Deferred export | Do not implement YOLO export, image-copy export, annotation text files, dataset YAML, train/validation splitting, or a `YOLO Annotations` folder. A future Project Tool will consume completed annotations. |

## 2. Implementation defaults

The following resolve implementation details that were not separate user choices. Implement them consistently rather than leaving behavior undefined.

- Provide explicit **Draw Box** and **Select / Edit** modes. Default to Draw Box on opening an image.
- Keep an always-visible list of the current image's boxes, with their class labels. Selection in the list and on the canvas refers to the same box.
- Undo/Redo covers annotation changes on the current image. It does not undo image moves, class creation, or changes made in Intake. Limit history to the latest 100 commands, and clear it when leaving the image.
- Mark Complete does not automatically advance. Provide **Mark Complete & Next** as a separate convenience action.
- A project class rename preserves its UUID and completion on all referencing images. Individual box relabeling still returns its image to In Progress. Use this distinction throughout the editor, Home progress, recovery, and tests.
- Do not add image moving, recycling, class renaming, or class recycling controls to the annotation editor. Existing tools retain those operations, with the integration safeguards below.
- Preserve the current project-managed JPEG workflow. No new image formats, automatic detection, predictions, polygons, masks, rotated boxes, bulk labeling, or cross-project label sharing are part of this release.

## 3. Existing code and integration boundaries

The app uses Tkinter and Pillow. `OutdoorVisionApp.show_project_tools()` currently provides Intake and Master Dataset. `MasterDatasetUI` already provides class browsing, 50-image pages, responsive gallery columns, single-image navigation, and origin-aware returns. Its viewer displays an image in a label rather than an editable canvas.

`master_dataset_services.py` provides detached dataset snapshots, safe class membership, previews, filesystem observations, and bounded caching. `ImageStore.inspect_manifest()` is the non-mutating tracking read boundary. `load_manifest()` may recover or write state and must not replace ordinary browser inspection.

Existing classes are folder names and number-key mappings; they do not yet have durable class UUIDs. Image records already have durable UUIDs. Use those image UUIDs for annotation ownership and add durable class references for annotation labels.

| File or component | Required work |
| --- | --- |
| `gui/outdoor_vision_app.py` | Add the tile, editor entry points, return contexts, controller ownership, close handling, and safe transitions between tools. Wire the existing Home project-card progress bar and caption in `_build_project_card()` to the shared annotation progress service. |
| New `gui/annotation_ui.py` | Own annotation summary/gallery presentation, editor, box list, relabel/create-class controls, interaction modes, completion actions, and save status. |
| New `gui/annotation_geometry.py` | Pure coordinate transforms, rectangle normalization, hit testing, resize/move constraints, and geometry validation. |
| New `gui/annotation_models.py` | Typed, versioned annotation documents, shapes, class references, and validation. |
| New `gui/annotation_store.py` | Private annotation persistence, revisions, class registry, transactions, initialization evidence, validated backups/restore, and pending class-operation recovery records. |
| New `gui/annotation_services.py` | UI-independent eligibility, editor loading, validation, bounded asynchronous save scheduling, completion, progress summaries, and the shared project class-operation coordinator. |
| `gui/master_dataset_ui.py` | Add Annotate to the image viewer and preserve its navigation/origin context when entering and returning from the editor. |
| `gui/master_dataset_services.py` | Reuse dataset membership, ordering, pagination, and cache utilities. Extract reusable browser presentation where worthwhile; avoid two independent class scanners. |
| `gui/intake_services.py`, `gui/image_tracking.py` | Coordinate project-class operations with annotation class identities, label updates, and restart recovery. |
| `gui/project_services.py`, library settings/move code | Coordinate same-drive and cross-drive library moves with class-folder rebinding, durable move intent, rollback/restart recovery, and completion preservation. |
| `gui/image_reconciliation.py` | Ensure identity-preserving reconnection, removal, and explicit rebuild have the annotation consequences described below. Do not change reconciliation into an annotation-content audit. |
| `gui/app_models.py`, `gui/home_logic.py`, project statistics/UI code | Publish clearly named, derived annotation progress without confusing it with managed image totals. Update `progress_values()` or replace it with an explicit annotation-progress helper, including persisted-cache compatibility and refresh invalidation. |
| Tests and guides | Add the verification below and update both READMEs and the tracking/Master Dataset guides. |

These filenames are the intended organization; small adjustments are acceptable if responsibilities remain clear. Keep Tkinter out of service, geometry, and persistence modules. UI callbacks must not directly edit tracking JSON or annotation tables.

Do not insert annotation payloads into schema-v2 `ManagedImage` records or rewrite the entire image manifest for each box edit. Existing valid schema-v2 projects must work without re-importing images or assigning new image identities. Existing schema-v1 and unsupported-newer tracking restrictions remain in effect.

## 4. Eligibility, browsing, and progress

### 4.1 Annotation membership

Resolve every image by `(project_id, image_id)`. Reuse the managed dataset snapshot and safe path rules. An editable image must:

1. Exist in the project's current trusted tracking manifest.
2. Have lifecycle state `sorted` and a current direct path of `intake/sorted/<class>/<filename>`.
3. Belong to a safe, present direct class folder and be a present, readable JPEG that the editor can decode.
4. Have no unresolved tracking or annotation recovery operation affecting safe access.
5. Pass the image-content checks in section 6 before annotation changes are enabled.

Being physically inside a class folder is insufficient: an unregistered JPEG remains unregistered. Do not create tracking identities, adopt files, move images, or add Intake queue entries when opening Annotations.

Display useful empty/error states for no classes, no assigned images, unavailable tracking, missing files, invalid JPEGs, and unsafe paths. Explain that unsorted images must be assigned through Intake. Offer **Open Intake** where appropriate, using normal controller transitions.

### 4.2 Summary and gallery

The standalone tile opens a class summary showing assigned managed-image counts and Not Started / In Progress / Complete counts per class and for the project. Disclose unsorted imports and unregistered files separately.

Preserve existing class ordering: mapped classes in number-key order, then unmapped classes alphabetically. Preserve image ordering by current filename, case-insensitively, with UUID as a deterministic tie-breaker.

Reuse pages of 50 images and up to five responsive columns. Show filename, completion state, and box count on each image cell. Provide filters **All**, **Unfinished**, **Not Started**, **In Progress**, and **Complete**. Unfinished means Not Started or In Progress; unavailable assigned images must remain discoverable through a warning/count rather than disappearing without explanation.

Opening a thumbnail opens that image in the editor. Previous/Next uses the current class, current filter, and established ordering, across page boundaries. Do not silently switch to another class or wrap from the last image to the first.

Maintain a stable navigation sequence while an image is being edited. If completing an image makes it fail the current filter, keep it on screen until the user navigates. Next then selects the next surviving member of that filtered sequence. Back to Class reloads the filter and restores the closest valid page/anchor.

### 4.3 Counts and completion percentage

Use a shared service to calculate annotation progress; do not maintain independent counters in each screen.

- `N` is the number of currently tracked images assigned to direct class folders, based on the manifest. Keep missing assigned records in this denominator until existing reconciliation explicitly removes them.
- `C` counts those assigned images whose latest saved annotation state is Complete, with no known source or class-reference problem.
- Display `C / N complete` and the percentage. For `N = 0`, display zero and an empty-state explanation.
- Unsorted images and tracked images outside direct class folders are excluded and disclosed. Unregistered files never contribute.
- Report unavailable assigned images separately. A missing or unreadable file must not make progress appear complete simply by vanishing from gallery thumbnails.

This release displays progress only; it does not enable an export action at 100%. A future dataset tool must independently validate the current image set and saved annotation content before using it.

Home currently renders a `labeled_images / total_images` placeholder. Replace that presentation with the shared annotation `C / N` result and retain the separate managed-image total. Add backward-compatible optional cache fields if needed; do not repurpose `total_images`, which includes managed unsorted images. Mark annotation statistics unavailable when they cannot be read rather than showing stale values as current. Publish caches through the existing serialized app-state update path; cache failures do not undo a committed annotation save.

### 4.4 Required Home project-card status bar integration

The progress bar already present on each project card on the main project-library page is the project's **annotation completion indicator**. Integrate that existing bar in this implementation, rather than adding progress only inside the Annotations tool.

Use the same saved `C` and assigned-image `N` defined in section 4.3. Count images, not bounding boxes: an image with several boxes contributes at most one completed image. Merely sorting an image, drawing a box, or saving In Progress annotations does not count as completion. An explicitly completed zero-box image does count.

The project card must display:

- The existing managed-image total as a separate line, retaining its current meaning.
- The existing determinate bar, with fill based on `100 * C / N` when `N > 0`.
- A clear caption such as **105 / 150 annotations complete - 70%**. Replace the ambiguous existing **labeled** wording with annotation-completion wording.
- A compact disclosure of excluded unsorted images when present. For example, a project with 168 managed images, 150 assigned images, 18 unsorted images, and 105 completed images shows **168 managed images**, the **105 / 150** completion caption, and **18 unsorted images excluded**.

Use a whole-number percentage rounded down in both Home and Annotations so the caption reaches 100% only when `C = N` and `N > 0`. For no assigned images, show an empty bar, zero percent, and **No class-assigned images**. For unavailable or untrusted progress data, use a neutral bar and **Annotation progress unavailable**, not a successful-looking cached percentage. An absent database is a known zero-completion state only when durable initialization evidence confirms annotation storage has never been initialized. If previously initialized storage is missing, show **Annotation storage unavailable** and the recovery actions in section 8.1. Do not treat legacy `labeled_images` values as proof that annotations are Complete.

Refresh or invalidate the affected project's derived progress after:

1. A successfully saved Mark Complete or Mark Complete & Next action.
2. A successfully saved box edit, individual box relabel, deletion, or Undo/Redo that returns completed annotations to In Progress. Refresh class captions after a project class rename while preserving completed counts.
3. Intake classification or Undo that changes the assigned-image set; imports also update the managed/unsorted disclosures.
4. Image/class recycling, committed Home reconciliation, tracking rebuild, or another supported change to live image membership or availability.
5. Project-library startup/load, returning to Home from project tools, and the existing explicit Home Refresh action.

Do not optimistically increment completion while a save is pending or has failed. Annotations are authoritative; Home's counters are derived caches. A newly sorted unreviewed image increases `N` and can reduce the percentage. An identity-preserving move between classes, project class rename, or verified library relocation leaves the project-wide `C / N` unchanged unless another validation problem is detected.

Returning to the main page must show current committed progress automatically, without requiring the user to click Refresh or restart. If Home is already visible when a background result arrives, update the affected card on the Tk thread while preserving search, sorting, pagination, and focus. Recompute in a worker and identify results by project UUID, store UUID/recovery generation, and tracking/annotation revisions so an obsolete result cannot restore an earlier percentage. Display a loading/unavailable state until current values are ready. Do not decode or hash every image on the main thread to populate project cards.

## 5. Editor behavior

### 5.1 Layout and selection

Provide a toolbar with Back to Class or Back to Master Dataset, Previous/Next, Image Details, Draw Box, Select / Edit, Undo, Redo, Mark Complete, and Mark Complete & Next. Put Delete, the class selector, and Create Class beside the box list or selected-box details. Keep save and completion status visible.

Use a Tkinter canvas for the image and overlays. Display the full image with its EXIF orientation applied, fit to the available area without cropping. The box list must scroll independently when there are many boxes. Keep controls usable at the app's current minimum size of 920 by 720 and common Windows display scaling.

Draw all boxes with class text and an identifying list number. Use consistent class colors plus a distinct selected outline/handles; selection must not depend on color alone. Keep text and handles usable in screen pixels when the window size changes. Prevent label text from being placed entirely outside the visible canvas.

Only one box is selected at a time. The list must make overlapping or fully nested boxes individually selectable. In both modes, canvas hit testing prioritizes the selected box's resize handles. In Select / Edit mode, test the remaining borders/interiors in reverse drawing order. In Draw Box mode, dragging elsewhere begins a new box, including over another box's interior. Keep drawing order stable across save/reload.

### 5.2 Drawing

In Draw Box mode, a left-button drag beginning inside the image, away from the selected box's resize handles, creates a temporary rectangle. Allow dragging in any direction. Clamp its endpoint to image bounds when the pointer leaves the image; do not start boxes in letterboxing. Resizing a selected box does not require switching out of Draw Box mode.

On release, normalize the rectangle, assign a fresh box UUID, and use the current image-folder class as its label. Select the new box in the list and autosave once. Remain in Draw Box mode for repeated objects.

Changing a previous box to Person must not make the next box default to Person when the image remains in Deer. Every new box independently starts with the image's current folder class. Do not pre-create a whole-image box or add any boxes merely by viewing an image.

Ignore clicks without an actual drag and reject zero-area rectangles. Require at least one original-image pixel of width and height after conversion and clamping, as specified in section 6. Do not impose a three-screen-pixel minimum on either dimension: that would prevent tight boxes around small objects on high-resolution images displayed at fit scale. Test small and thin objects at actual camera-image sizes. Zoom and pan remain deferred; record any practical precision limitations found in these checks.

### 5.3 Resizing and moving

In both Draw Box and Select / Edit modes, show eight working drag handles on the selected rectangle: four corners and four side midpoints. Side handles adjust one edge; corners adjust two. Give handles a practical screen-space hit area, such as eight pixels at the current display scaling. When hit areas overlap on a small box, choose the nearest handle center with a deterministic tie-break rather than letting the first large hit area consume every gesture. Allow clearing the selection to start a new overlapping box over an existing handle target.

In Select / Edit mode, dragging the interior moves the whole box; in Draw Box mode, it begins a new box unless a selected resize handle was hit. Constrain translation so the complete rectangle remains inside the image without changing its dimensions. Constrain resizing to the image bounds. Normalize edge crossing and update the active handle consistently; never commit negative or zero dimensions. The minimum committed width and height is one original-image pixel.

Use cursor feedback to distinguish move and resize. Update the temporary overlay during a gesture, then issue one edit/save/Undo command on release. Do not create one command per mouse-motion event.

Escape cancels an active gesture and restores its pre-gesture geometry without saving. With no active gesture, Escape clears the box selection. Define the same gesture-cancellation behavior for lost mouse capture or a viewport change that invalidates a gesture. Release capture and restore the cursor on all exit/error paths. Include a short mode hint explaining that handles resize in either mode and other drags draw or move according to the active mode.

### 5.4 Relabeling, deletion, and history

The class selector applies to the selected box only. List all safe current project classes, including unmapped and empty classes. A relabel never changes the image's folder, filename, UUID, fingerprint, or other boxes.

Create Class opens the existing class-name validation workflow, then makes the new normal class available and applies it to the selected box. Reuse the existing maximum length, Windows reserved-name, invalid-character, and case-insensitive collision rules. Do not assign a number key.

Class creation is a separate durable project action. If the folder is created but saving the selected box's new label fails, disclose the partial result and preserve the class. Undoing the relabel restores the old box label and leaves the class folder intact.

Delete removes the selected box and is undoable. Undo/Redo must support create, delete, move, resize, and relabel, including restoring the same box UUID and drawing order. Use bounded command history rather than unbounded copies of image data. Clear Redo after a new annotation command.

Suggested shortcuts: `D` for Draw Box, `V` for Select / Edit, Delete for the selected box, Ctrl+Z for Undo, Ctrl+Y and Ctrl+Shift+Z for Redo, and left/right arrows for image navigation. Scope shortcuts to this controller and suppress them in text inputs, class selectors, dialogs, and active mouse gestures. Do not let Intake sorting bindings or suspended Master Dataset bindings handle editor keystrokes.

## 6. Coordinates and image-content binding

Store geometry in original-resolution **display-oriented image coordinates**, after applying EXIF orientation. Use a top-left origin, X increasing rightward, Y downward, and floating-point rectangle edges `(xmin, ymin, xmax, ymax)`.

For oriented image dimensions `W` by `H`, validate finite numeric values and:

```text
0 <= xmin < xmax <= W
0 <= ymin < ymax <= H
xmax - xmin >= 1
ymax - ymin >= 1
```

Do not store canvas pixels, thumbnail coordinates, or coordinates normalized against the current widget size. Do not round repeatedly when resizing the window.

For a canvas `Cw` by `Ch`, with fit scale `s` and centered image offsets `ox`, `oy`:

```text
s  = min(Cw / W, Ch / H)
ox = (Cw - s * W) / 2
oy = (Ch - s * H) / 2

canvas_x = ox + image_x * s
canvas_y = oy + image_y * s
image_x  = (canvas_x - ox) / s
image_y  = (canvas_y - oy) / s
```

Compute the transform from the actual rendered image rectangle if integer preview sizing introduces a fractional-pixel difference. Reproject stored geometry for every viewport resize; never rewrite geometry simply because the display changes. Handle high-DPI scaling consistently between pointer events, handle sizes, and rendered positions.

Record source fingerprint, encoded dimensions, EXIF orientation, and full-resolution oriented dimensions with an annotation document. Existing managed-image width/height may describe the encoded image; do not overwrite them with oriented dimensions. The current preview decoder uses Pillow `draft()` and thumbnails, so obtain full-resolution geometry metadata before preview reduction. Do not infer original dimensions from a reduced preview.

When opening an editor, decode and validate the current file in a worker and verify its encoded-byte SHA-256 against the managed record. Reuse a validation result only for the same image UUID, expected fingerprint, and unchanged filesystem observation. Do not rehash on every pointer movement or every box save.

Before committing an edit, revalidate the image UUID, sorted location, source observation, and expected document revision under the shared project lock. Use an indexed trusted tracking snapshot and its revision/file signatures for ordinary saves, returning a detached current-image record. Refresh that snapshot in a worker when tracking changes. Do not load, deep-copy, or rebuild an index of the entire project manifest for every ordinary box adjustment. If the source file changed, disappeared, or no longer matches its stored content binding, stop edits and show an actionable error. Preserve existing annotation data. Do not silently update the managed fingerprint, stretch boxes onto new image content, or treat the file as a new import.

Normal gallery browsing does not become a project-wide content audit. A future dataset tool must revalidate source bindings when consuming annotations.

## 7. Annotation state and autosave

### 7.1 State transitions

| Event | Saved state |
| --- | --- |
| Image has never had an annotation edit or completion action | Not Started; no annotation document is required yet. |
| Open/view/select an image or a box | No state change. |
| First box creation or any actual box geometry/class-assignment change | In Progress. |
| Delete the last box | In Progress with zero boxes. |
| Undo/Redo changes boxes or labels | In Progress, even if the result resembles a previously completed version. |
| Mark Complete on a valid, saved image | Complete, including a zero-box image. |
| Add, move, resize, relabel, or delete after completion | In Progress; clear the completion timestamp. |
| App-driven project class rename, retaining the class UUID | Preserve saved completion and its timestamp; display the renamed class on referencing boxes. |
| Move/rename an image without changing its content or box labels | Preserve saved annotation state. |
| Verified library relocation and folder rebinding | Preserve all image/class/shape UUIDs and saved annotation state. |

No-op clicks, canceled gestures, and choosing the already-selected label do not create edits or invalidate completion. A project class rename changes the class's name, not an individual box's class assignment, so it is an explicit exception to edit invalidation. Mark Complete is an explicit review action, not an inference from box count. Undo/Redo of box changes cannot silently restore Complete; marking Complete again is always explicit.

For a zero-box image, use clear text such as **Mark Complete (no objects)** so the user deliberately records a reviewed negative image. Do not mistake that state for unreviewed work.

Mark Complete & Next waits for successful persistence before advancing and uses the same navigation rules as Next. At the end of a class/filter, remain on the completed image and report that no next image remains.

### 7.2 Save lifecycle

Autosave after a completed create/move/resize/relabel/delete/Undo/Redo action and after completion actions. Geometry and its resulting In Progress state must commit together; a crash must not leave edited boxes marked Complete.

Keep mouse-motion previews in memory. Drawing, resizing, moving, selection, and Undo/Redo must remain usable while ordinary autosaves run. Do not disable the editor after every adjustment. Use one serialized save worker per active project, with at most one in-flight snapshot and one replaceable latest pending snapshot for the current image. New edits replace the pending snapshot rather than growing an unbounded queue. Keep individual Undo commands even when intermediate persistence snapshots are coalesced.

Track an in-memory edit generation separately from the persisted document revision. A save acknowledges the exact image UUID, store UUID/recovery generation, edit generation, and committed revision. Advance the durable baseline on every successful acknowledgement from the current store generation, then save the latest pending generation using that committed revision as its expected base. **Saved** means the latest local generation is durable and no newer snapshot is pending. A stale UI result must not repaint a newer view, but its valid commit receipt must still update the durable baseline and invalidate project progress caches. Never discard knowledge of a successful save merely because a view-generation token changed. Results from a retired store recovery generation must not affect the restored store or its progress.

Navigation, refresh, tool changes, class/library mutations, and app close establish a save barrier: stop accepting new edits for the transition, flush the latest pending snapshot, and continue only after success or an explicit discard decision. Mark Complete and Mark Complete & Next establish the same barrier, validate the reviewed generation, and save Complete before updating progress or advancing. A short input pause for these explicit transitions is acceptable; normal per-edit autosaving must not impose one. Drain save work before acquiring a mutation lock needed by that work; do not wait for the queue while holding its project lock.

Show **Saving…** while persistence is pending and **Saved** only after the latest generation is durably committed. On failure, retain the latest visible unsaved edits, stop automatic retry loops, show **Save failed — changes are not saved**, and provide Retry and Discard Unsaved Changes. Further annotation edits may update the bounded pending snapshot; an edit after a failed completion request cancels that completion intent and remains In Progress. Retry saves the latest intended snapshot against the validated durable base. Discard restores the last acknowledged durable snapshot and compatible history state. Do not show success merely because the canvas updated, or increment Home completion for an uncommitted completion request.

Navigation, switching tools, refreshing, and app close must wait for pending saves or resolve a save error. If a save has failed, the user can retry, explicitly discard the unsaved edit, or stay. Do not destroy the controller or root while its write is still running. Incomplete mouse gestures can be canceled without prompting.

On restart, load the last committed annotation document. Persist completion states and all saved boxes; Undo/Redo stacks and selection are session state only.

Treat responsiveness as an acceptance requirement. On a representative local-SSD project with 10,000 managed images, target a 95th-percentile ordinary edit commit time of at most 250 ms after editor loading/initial validation, excluding deliberate failure injection and backup/class/library operations. Keep pointer-to-overlay updates below 50 ms at the 95th percentile while a save is running. Record hardware, fixture dimensions, box counts, and timings. Artificially pause persistence in UI tests and verify users can still draw, adjust, and Undo, with a bounded queue and correct final saved geometry. If normal save latency misses the target, resolve the hot-path bottleneck and repeat the measurement; do not hide it by disabling editing.

## 8. Private persistence and class identities

### 8.1 Storage design

Use a separate per-project SQLite database through Python's standard library as the implementation default:

```text
%LOCALAPPDATA%/OutdoorVisionCV/annotations/<project_id>/annotations.sqlite3
```

Honor `OUTDOOR_VISION_APP_DATA` and the injected app-data root used by tests. Keep annotation metadata outside user image/class folders. This is internal editable state, not an export format.

SQLite provides transactions for a document's boxes and completion state without rewriting every managed image record on each drag. Use schema version 1 for this new store, validate the project binding, enable foreign-key enforcement, and use durable transaction settings. Give worker threads their own connections; do not share a connection casually between Tk and workers.

Use the app's existing single-writer guard and `ImageStore.operation_lock` as the canonical in-process project mutation lock. Establish one lock order for tracking and annotation operations. Do not hold the Tk thread waiting for locks or database IO.

Required logical records:

| Record | Required information |
| --- | --- |
| Store metadata | Annotation schema version, project UUID, store UUID, recovery generation, store revision. |
| Class | Stable class UUID, current name and case-insensitive lookup key, project-relative folder path and current filesystem observation, active or unresolved/retired state, revision. |
| Image annotation document | Image UUID, source SHA-256, encoded/oriented geometry metadata, Not Started/In Progress/Complete state, document revision, UTC modified/completed timestamps. |
| Shape | Stable shape UUID, owning image UUID, `type = bbox`, class UUID, rectangle geometry, stable drawing order. |
| Pending class operation | Operation UUID, operation kind, before/after class state, affected annotation/completion changes, and recovery evidence. |

Do not store class-folder names as the only label identity. Resolve a box's displayed label through its stable class UUID. Do not use Intake number keys as class IDs; classes can outnumber the ten keys and can remain unmapped.

Keep validation and serialization explicit. Reject invalid UUIDs, cross-project bindings, duplicate IDs, invalid geometry, dangling class references, and unsupported schema/type values. Unknown future annotation types must not be silently discarded or rewritten by this version.

Read-only summary/gallery inspection must not create the database, initialization markers, or annotation documents, and must not mutate image tracking. Initialize annotation storage and register existing safe classes on the first annotation mutation, including Create Class from the annotation editor. Intake class operations before annotation storage has ever been initialized may use their existing tracking-only path; they must not initialize an unused annotation database.

Corrupt or unsupported annotation storage must produce an actionable error while preserving files. Do not silently replace it with an empty database, downgrade it, or discard labels to make the editor open. Use explicit, backed-up migrations for future annotation schema changes. Tracking recovery and annotation recovery are separate concerns; neither may erase the other's records.

#### Initialization evidence and missing storage

Persist `annotation_storage_state` and `annotation_store_id` in the existing project registry, outside the annotation database. Use states `never_initialized`, `initializing`, and `initialized`, with explicit restore intent recorded separately during restoration. New fields must load compatibly for existing projects. An absent field is evidence of first use only when no annotation database, backup, or other initialization evidence exists; conflicting evidence requires recovery instead of empty-store creation.

Before first initialization, durably record `initializing` with a newly allocated store UUID. Create and validate the empty project-bound database and initial class registry, then durably record `initialized`. Accept the first annotation write only after that sequence finishes. If any step fails or the app exits, retain the initialization evidence and recover the recorded attempt before permitting writes. A failed initialization may be retried after verifying that it cannot overwrite prior work.

Distinguish these cases in Home and Annotations:

| Evidence | Behavior |
| --- | --- |
| Never initialized, with no annotation artifacts | Known zero completion; initialize only on the first mutation. |
| Initialized, matching valid database present | Load saved work and calculate progress normally. |
| Initialized database missing, unreadable, or corrupt | Show **Annotation storage unavailable**; preserve initialization evidence and offer explicit backup recovery. Do not recreate an empty database or show zero as current progress. |
| Initialization/restore interrupted, or store UUID/evidence conflicts | Preserve artifacts, show recovery status, and resolve the recorded operation before writes. |

The initialization marker is authoritative lifecycle evidence, not a disposable progress cache. Do not clear it because counts are zero, an image was recycled, or tracking was rebuilt. Ordinary progress-cache failures still do not invalidate committed annotations.

#### Rolling backups and explicit restore

Maintain up to three validated rolling SQLite snapshots in the project's private annotation storage. Use SQLite's backup facility with worker-owned connections rather than copying an open database file. Name snapshots uniquely and record project/store UUIDs, snapshot revision, creation time, and the corresponding tracking revision. Show **Last annotation backup: <time>** and any backup error in the Annotations tool, including recovery screens.

Request a checkpoint after the first successful annotation save, after successful class operations or library rebinding, and on clean close. While saved changes are not yet backed up, also request one at the earlier of 50 committed annotation commands or five minutes. Keep at most one backup job pending/running, and defer it until no class/library recovery operation is pending. Capture a consistent snapshot under the project mutation lock in a worker; never block Tk on backup IO. Prioritize queued edit saves before a routine checkpoint, and measure backup contention as part of responsiveness checks.

Validate the staged snapshot's SQLite integrity, foreign keys, schema, project/store binding, annotation records, and absence of pending mutation intent before publishing it. Retain previous validated backups until a new snapshot has been validated and published. A failed checkpoint must not overwrite the last good backup or turn a successful annotation save into a reported save failure. Display **Annotations saved; backup failed** with Retry Backup and the last successful backup timestamp. New saves after snapshot capture remain dirty for a later checkpoint.

Provide an explicit **Restore Annotation Backup** action when storage is unavailable, and make recovery accessible from the Annotations tool. Show available valid snapshots with timestamps and record counts. Before restoring, explain that edits after the chosen snapshot will not be restored; require the user to select and confirm the snapshot. A missing/corrupt database must never trigger silent restoration, an empty replacement, or an unsupported-schema downgrade.

Restore through the shared mutation coordinator. Resolve existing tracking intent first, stop new edits, drain/resolve pending saves, and close owned SQLite connections. Persist restore intent outside the database being replaced. Preserve the old database and any companion files for diagnosis, validate a staged copy of the selected backup, and atomically publish the replacement. A restart during staging, archiving, or publication must finish or roll back using the recorded paths and validated identities, preserving ambiguity for explicit recovery rather than initializing an empty store.

Keep project, store, class, image, and shape UUIDs unchanged during restore. Allocate a new recovery-generation token and invalidate old save/progress results and caches, even if the restored revision is lower than the previous live revision. Revalidate restored image UUIDs, stored fingerprints, and class-folder bindings against current tracking and filesystem observations before enabling affected edits. Retain unmatched documents as historical records and show unresolved classes/content clearly; never attach records to a different UUID or guess a class rename. Image decoding/fingerprint verification on editor load still follows section 6. Only trusted, currently available completed records contribute to Home progress after recovery.

### 8.2 Existing class operations

All app-driven class creation, rename, and recycle paths, including Intake paths, must use one shared project mutation coordinator once annotation storage exists. Keep one authoritative class registry in SQLite; physical folders represent current locations, and Intake number keys remain mappings to classes. UI controllers must not implement their own class transaction or recovery sequence. If initialized annotation storage is unavailable, block class mutations until it is recovered.

- **Create:** Reuse class-name/path validation, create a normal folder, and register one stable class identity. Leave number-key mappings unchanged. Handle a folder-created/registry-save-failed result explicitly without deleting a possibly useful folder.
- **Rename:** Preserve the class UUID. Update the physical folder, image paths, Intake mappings, and annotation class name consistently. Preserve box class assignments, geometry, completion state, and completion timestamps, including on images physically stored in other classes. Do not bulk-relabel boxes based on their image-folder membership.
- **Recycle:** Before recycling a class, check boxes on managed images that would survive that operation. If any refer to the class, block recycling and explain that those boxes must be relabeled first. Existing confirmation/recycling behavior remains for the class's own images. Retire the class identity after successful recycling; never reuse it for a new same-name class.

For example, renaming Deer to Whitetail Deer changes every Deer box label, including a Deer box on an image stored in Person. Moving a mixed Deer/Person image from Deer to Person leaves both existing box labels unchanged.

#### Shared class-operation protocol

A shared lock alone is not a crash-safe transaction across tracking JSON, SQLite, and the filesystem. Implement the following ordered protocol in the coordinator. Keep annotation coordination intent in SQLite without appending unsupported fields to the strictly validated schema-v2 image manifest.

1. **Drain and validate.** Establish a save barrier before taking the project mutation lock. Under that lock, validate trusted tracking/annotation state, class UUID/name, exact folder identity, source/destination safety, mappings, and recycle-reference constraints. Resolve prior recorded operations first. Other project mutations may not interleave while coordinated class intent remains unresolved.
2. **Prepare durable intent.** Allocate one operation UUID and commit its SQLite intent before any filesystem change. Record the operation kind, before/after class records, expected relevant tracking/mapping states, affected image UUIDs, folder paths/identities, and phase `prepared`. For rename/recycle, use that same UUID in the existing tracking journal's operation-ID field; add an internal parameter if necessary rather than changing its schema. Low-level work may proceed only for the coordinator that owns this operation.
3. **Execute filesystem/tracking work.** Invoke the existing journaled rename/recycle operation and wait until its tracking outcome is trusted. For creation, perform the validated mkdir and durably capture the created folder identity in the intent before registering it. Do not apply annotation registry changes if the filesystem/tracking outcome is still uncertain.
4. **Commit annotation changes.** In one SQLite transaction, apply the chosen registry result, advance its revision, and set the intent phase to `annotations_committed`. Rename updates only class metadata and preserves image completion. Recycle retires its class identity after the established tracking removal succeeds. Creation registers its recorded new class UUID exactly once.
5. **Verify and clear.** Verify that filesystem, relevant tracking/mappings, and registry all reflect the same chosen outcome. Clear coordination intent durably before releasing the mutation barrier and reporting normal completion. Then invalidate derived caches and request a backup. A later cache or backup failure is reported separately and must not reverse an already committed class operation.

Recovery first resolves the matching existing tracking journal, then chooses the before/after annotation outcome from verified physical identity and relevant tracking/mapping state. Do not rely on revision number or path absence alone. Apply or roll back annotation metadata idempotently; an `annotations_committed` intent is verified and cleared without applying the change a second time. Never repeat a physical rename, mkdir, or Recycle Bin action just because annotation commit/cleanup failed.

| Interruption point | Required recovery |
| --- | --- |
| Before intent is durable | No filesystem action is permitted; prior state remains authoritative. |
| After prepare, before physical change | Verify the original folder/tracking state and cancel the intent without changing class identities. |
| During existing journaled rename/recycle | Resolve that matching tracking journal first; retain annotation intent until its verified before/after result is known. |
| Physical/tracking result committed, annotation commit failed | Keep the intent, block interleaving mutations, and apply the verified registry result on retry/restart. Do not repeat the physical action. |
| Annotation commit succeeded, intent cleanup failed | Verify all stores match the committed result, then clear intent once. |
| Creation folder present but crash prevented recording its identity | Preserve the folder and intent and request explicit recovery; do not assume ownership, delete it, or silently adopt it as the new class. |
| Both/neither expected paths, wrong folder identity, unrelated journal, or conflicting tracking state | Preserve evidence and block relevant mutations until the ambiguity is resolved. |

Integrate this recovery into Intake's existing recovery entry point. Ordinary annotation browsing must not repair state silently. Add failure-injection tests at every boundary before exposing class mutations through the new tool.

Do not infer an external class rename merely from a new folder name. Missing, externally replaced, or otherwise unresolved class bindings must retain their existing box references, show the problem, and allow deliberate relabeling to a valid current class where the image itself remains editable. Do not silently merge classes or reuse a retired class UUID.

### 8.3 Image and project lifecycle

Annotation documents belong to image UUIDs. Therefore:

- Master Dataset moves, filename collision renames, project renames, and library moves retain annotations when image identity/content is retained.
- After a move, existing boxes keep their labels; new boxes use the destination folder class. Do not cache a previous default label across a location change.
- If an image becomes unsorted or moves outside a direct class folder, preserve its document but make it unavailable to the editor and exclude it from assigned-image progress until eligible again.
- Successful image/class recycling or confirmed reconciliation removal excludes the removed image UUIDs from live counts. Annotation records may remain as orphaned historical records; they must not become visible on unrelated images.
- Windows restoration or a fresh Intake import creates no automatic annotation attachment. Identical fingerprints do not merge annotations between distinct UUIDs.
- Rebuild Tracking Records assigns new image UUIDs. Extend its warning to explain that prior annotations will not automatically attach to rebuilt identities. Preserve old annotation storage for diagnosis; do not transfer boxes by filename or hash.
- New projects with new project UUIDs never inherit another project's labels or documents, even if project names or paths are reused.

#### Managed library moves and folder rebinding

The existing Settings workflow can move the library on the same drive or copy it to another drive. A cross-drive copy changes filesystem identities even though project/image/class identities and content are retained. This supported operation must deliberately rebind class-folder observations; it must not be treated as an unexplained external folder replacement.

Extend the library-move service to use the shared mutation coordinator:

1. Stop new edits and drain pending saves before acquiring locks. Acquire affected project mutation locks in a deterministic project-UUID order. Validate initialized annotation stores before moving; an unavailable store must be recovered first. Projects that never initialized annotations do not need a new annotation store.
2. Persist library-move intent in private app data outside the library being moved. Record an operation UUID, old/new library roots, staging paths, project UUIDs and relative paths, class UUIDs and relative paths, before-folder observations, and the progress of each project's rebinding. Preserve the existing destination/path safety and no-overwrite checks.
3. Execute the verified same-drive rename or cross-drive copy/publication. For a cross-drive move, retain the old source until the new project paths and annotation bindings have been committed. Do not delete the only known-good copy before that point.
4. Resolve destination folders using the recorded project/class relative paths and the verified move plan. Update filesystem observations for the existing class UUIDs transactionally, recording the library operation UUID so replay is idempotent. Do not allocate new class, image, or shape UUIDs, rewrite box geometry, change labels, or invalidate completion. Keep class folder paths project-relative so a root-path change does not become a semantic class change.
5. Durably publish the library/project root paths and complete all affected registry rebindings before allowing normal project use. Keep move intent until those states agree. Invalidate location/preview/validation caches and refresh Home progress from the unchanged saved completion state.
6. After that commit point, remove the old cross-drive source using the existing verified path-safety rules. A source-cleanup failure is a cleanup warning on an otherwise committed move; do not roll the active library or its bindings back to a partly removed source. Retain enough receipt information to retry only that cleanup. Request annotation checkpoints after successful rebinding.

Before the commit point, rollback may restore old paths and before-folder observations only after verifying that the original source is intact or that an exact same-drive move-back succeeded. Preserve all IDs and completion timestamps during rollback. If neither destination nor rollback can be verified, retain move intent and block affected project use rather than marking every class unresolved or inventing replacements.

On startup, resolve recorded library-move intent before presenting annotation progress as current. Verify already-rebound projects and finish remaining steps, or perform the verified rollback. Resume a committed cleanup-only receipt without repeating the move. Test interruption after filesystem publication, between per-project registry commits, before/after root-path publication, and during cleanup, as well as normal same-drive/cross-drive moves and reopen. Supported project renames likewise preserve IDs/completion and invalidate affected location caches.

No orphan-cleanup UI or heuristic annotation recovery is required in this release. Live progress queries must join annotation documents against current tracked image identities instead of counting all saved documents.

## 9. Navigation, workers, and controller lifecycle

Both entry points must share the same editor and services:

1. **Project Tools → Annotations → Class → Image.** Back restores the annotation gallery's page, filter, focus, and scroll anchor. Summary returns to Project Tools.
2. **Master Dataset → Image → Annotate.** Open that same image UUID directly. Back restores the originating Master Dataset image and class-gallery context.

Preserve whether Master Dataset itself was opened from Project Tools or Intake. Returning through an Intake-origin browser must preserve its suspended sorting session and existing Undo behavior. Do not implement annotation entry by unnecessarily disposing Intake or simulating clicks through its screens.

Capture explicit return context rather than relying on old widget objects or filename/index alone. Revalidate the image/class on return and choose the nearest valid context with an explanation if it disappeared. Suspend/dispose old callbacks and key bindings before activating the annotation controller; only the active controller handles input.

Use bounded background work for snapshot loading, image validation/decoding, persistence, and progress refresh. Follow the existing generation-token pattern so obsolete decode, resize, or save callbacks cannot paint another image. Create Tk widgets and PhotoImages on the main thread only.

Reuse bounded preview caches for galleries. Do not decode every full-size image to show a class page. Release Pillow images, PhotoImage references, mouse capture, timers, worker results, and owned bindings on transitions and disposal. App close and all other routes that replace the root content must honor the annotation save lifecycle.

## 10. Implementation sequence

1. Add pure models and geometry helpers, source-content binding, document/state validation, and the private store with revision-aware transactions, durable initialization evidence, and validated backup/restore.
2. Add stable class identities and the shared mutation coordinator. Implement the specified class-operation protocol, library rebinding, restart/rollback recovery, and class-recycle reference checks before exposing annotation mutations in the UI.
3. Add service APIs for membership, document loading, edit saves, relabel/create-class, completion, and progress. Preserve read-only browser boundaries.
4. Build the canvas editor with drawing, selection, eight-handle resizing in both modes, movement, deletion, label controls, and Undo/Redo. Wire the bounded asynchronous save queue, failure handling, and save barriers before enabling navigation away from edits. Check small objects without a screen-space minimum.
5. Add standalone summary/gallery/filter navigation, direct Master Dataset entry, return-context restoration, and correct controller disposal.
6. Wire the existing Home project-card status bar, caption, and refresh lifecycle to the same derived completion service as Annotations, as required in section 4.4. Cover moves, class renames/recycling, reconciliation, and rebuild warnings.
7. Complete automated, manual, and representative-scale verification; update usage and integration documentation.

Do not add export controls or pre-create export folders as part of any step. No Ultralytics, model runtime, network service, or other export dependency is needed.

## 11. Required verification

Use the following checks to verify the implementation. The Annotations guide and its linked benchmark results record the checks performed against the delivered code.

### 11.1 Automated tests

Use isolated temporary project/app-data roots and disposable JPEG fixtures. Mock Send2Trash and injected failures; never recycle user data or operate on the real project library.

| Area | Required cases |
| --- | --- |
| Eligibility/read boundaries | Sorted managed direct-class images only; reject unsorted, unregistered, nested, missing, unsafe, corrupt, legacy/unsupported, and pending-recovery cases. Ordinary summary/gallery/viewing does not initialize tracking, adopt files, hash the whole dataset, or create annotation documents. |
| Coordinates | All drawing directions; letterbox offsets; viewport resizing; all eight EXIF orientation values, including mirrored orientations; full-resolution metadata with draft previews; corners and all side handles in both modes; edge crossing; bounds clamping; movement preserves size; invalid/non-finite/zero geometry; one-original-pixel minimum; valid boxes narrower/shorter than three screen pixels are accepted; small/overlapping handle targets remain usable. |
| Multiple boxes | Multiple same-class objects; overlapping/nested boxes; selection by list/canvas; stable IDs and drawing order across reload and Undo/Redo. |
| Label defaults | Every new box uses the current image-folder class; prior manual relabel does not become a sticky default; move changes only future boxes' default. |
| Class creation/relabel | Existing mapped/unmapped/empty classes; project class visibility; Windows name rules/collisions; no automatic key mapping; selected box only; unchanged image path/identity; folder-created/save-failed result; Undo leaves new class intact. |
| Editing/history | Create, move, side/corner resize, delete, relabel, Undo/Redo; handle resizing in Draw mode; interior drawing versus movement follows mode; clearing selection permits drawing over handles; command per gesture; canceled/no-op gestures; bounded history; same UUID on redo; shortcuts suppressed in dialogs/inputs; no leaked capture/bindings. |
| State | Viewing remains Not Started; first edit In Progress; zero boxes after deletion remains In Progress; explicit zero-box Complete; edits/Undo/Redo reopen completed work; completion does not reappear implicitly; Mark Complete & Next waits for save. |
| Save/restart | Atomic shapes/state updates; document revision conflicts; editing and Undo remain usable with artificially delayed saves; one in-flight and one latest pending snapshot; coalescing preserves Undo commands; generation-aware Saved state; intermediate acknowledgements advance the correct durable baseline; failed commit retains the latest unsaved geometry; Retry/Discard; completion/navigation/close barriers; restart before/after commit; retired recovery-generation results ignored. |
| Storage lifecycle/backups | First use versus missing initialized storage; interrupted initialization and marker-save failures; no silent zero reset or empty database recreation; corrupt/unsupported stores preserved; staged backup integrity/project/store/schema checks; rotation retains the last good snapshot on failure; checkpoint scheduling is bounded; backup errors do not undo saved edits; timestamp/error UI; confirmed restore and interrupted restore recovery; current image/class validation and cache-generation reset after restore. |
| Image binding | Changed/missing source before decode and before save; content mismatch against stored SHA-256; no fingerprint rewrite or box stretching; valid identity-preserving moves/renames retain geometry and labels. |
| Class lifecycle | Rename updates displayed names across image folders while preserving class UUIDs, box assignments, completion, and timestamps; individual box relabeling still reopens completion; case-only rename; surviving-image reference blocks class recycling; all UI paths use one coordinator; failure/restart at every protocol boundary, including unknown create ownership; no duplicate physical actions or reused class identity. |
| Identity lifecycle | Reconnection keeps annotations by UUID; recycle/removal excludes orphan documents; identical-byte separate images stay independent; rebuild/new import/new project do not inherit old annotations. |
| Library moves | Same-drive move and cross-drive copy/rebinding; changed filesystem identities preserve logical IDs, geometry, completion, and Home percentage; never-initialized projects stay uninitialized; unavailable initialized stores block the move; verified rollback; restart between project rebindings/root publication; cleanup failure after commit does not revert to a damaged old source. |
| Progress/navigation | Correct C/N; unsorted exclusions disclosed; missing assigned images do not vanish from denominator; empty dataset; filtered membership after completion; page boundaries; both entry paths and return origins; suspended Intake Undo preserved. |
| Home status bar | Existing project-card bar, caption, and Annotations summary agree; count completed images rather than boxes; zero-box completion counts; sorting or In Progress boxes do not count; class rename/library rebinding preserve completion; managed total and assigned denominator stay distinct; excluded-unsorted disclosure; first use versus missing initialized storage and unavailable states; incomplete ratios never display 100%; legacy labeling counters are not trusted; pending/failed completion does not increment; return/Refresh updates automatically; pre-restore results cannot restore old progress. |
| Performance/lifecycle | Bounded gallery work/cache and save backlog; no full-manifest load/deep-copy/index rebuild per ordinary edit; current-image edit cost independent of project image count after initial loading; worker disposal and obsolete UI results; main-thread-only Tk objects; responsive drawing during deliberately slow saves/checkpoints; record the section 7.2 commit/overlay latency targets on 10,000 managed images. |

Add focused geometry, annotation store/service, and annotation UI test modules. Extend existing tracking, Intake, Master Dataset, Home, and project lifecycle tests where contracts change. Replace tests that assume labeling counters are permanently independent of annotation state with checks of the new explicit derived-progress contract.

Run the repository suite after implementation:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s gui -p "test_*.py" -v
```

### 11.2 Manual acceptance walkthrough

1. Import a small disposable dataset through Intake, create Deer, Hog, and Person, and leave at least one image unsorted. Verify only assigned managed images are annotatable and the unsorted count is disclosed.
2. Enter through the Annotations tile. Draw two Deer boxes on one image, adjust each side and corner in both modes, move a box, delete it, and exercise Undo/Redo. Clear the selection and draw an overlapping box over a previous handle target. Test small/thin objects with boxes spanning less than three screen pixels on actual high-resolution camera images. Resize the window and verify image-relative geometry remains unchanged.
3. Relabel one box to Person, create Vehicle while relabeling another, then draw another box. Verify the new box still defaults to the current image-folder class and that Vehicle appears in Intake without a number key.
4. Mark the image Complete, edit a box, and confirm it returns to In Progress. Delete all boxes and verify it remains In Progress until explicitly marked Complete with no objects.
5. Use unfinished filters and Mark Complete & Next across a page boundary. Verify return position and end-of-class behavior.
6. Open another image through Master Dataset's Annotate button. Save, return to the same image/gallery position, and verify an Intake-origin session still retains its expected Undo history.
7. Move an annotated mixed-class image in Master Dataset. Verify old labels/boxes persist and a newly drawn box defaults to the destination class. Rename a referenced class in Intake and verify names update across folder boundaries while completed images and Home percentages remain unchanged. Relabel one individual box and confirm only its image returns to In Progress.
8. Artificially delay persistence, then continue drawing, resizing, and Undo/Redo. Verify responsive overlays, bounded save work, correct final saved state, and completion/navigation barriers. Simulate a save failure and source-file change using disposable fixtures. Verify errors, Retry/Discard, close handling, and restart preserve the last durable annotation data without misreporting success.
9. Reopen the app and verify boxes, class labels, zero-box completion, and progress. Confirm this release creates no YOLO export controls, dataset files, or `YOLO Annotations` folder.
10. Verify the existing main-page project-card status bar throughout the workflow: return Home after marking one image Complete, after completing a zero-box image, and after editing a completed image. Confirm the bar/count rises or falls with committed completion, agrees with Annotations, and requires no manual Refresh. Sort an additional image and confirm the assigned denominator increases while unsorted disclosures decrease. Also check no-assigned-image, unavailable-data, and app-restart states.
11. Verify the last-backup timestamp and rolling snapshots. On disposable data only, make initialized annotation storage unavailable and confirm the app reports unavailable storage rather than resetting progress. Select a valid backup, review the restore warning, restore, and verify current image/class validation and progress. Exercise an invalid backup and interrupted restore without overwriting the last good copy. Separately confirm that a never-initialized project still starts at known zero completion.
12. Move a disposable library through Settings on the same drive and, when available, to another local drive. Verify class-folder observations update without new logical IDs or changed completion. Exercise the restart/rollback boundaries using injected filesystem identities where a second drive is unavailable, and record which paths were tested on actual drives versus simulated.

For a representative dataset of 5,000-10,000 managed images, record time to summary, first usable gallery page, editor display, edit save, progress refresh, and backup checkpoints. Use 10,000 images for the section 7.2 percentile checks; report sample counts, hardware, fixture dimensions, box counts, and preview memory limits. Separate ordinary-edit latency from class/library operations and backup contention. A box edit must not decode the whole dataset, reload/deep-copy the entire tracking manifest, or rewrite it. Keep Tk repainting and drawing usable during IO and report measured behavior honestly.

## 12. Completion criteria

The two entry routes provide the same working bounding box editor. Users can draw and edit multiple independently labeled boxes, create normal project classes while relabeling, recover through Undo/Redo and save failures, explicitly complete positive or zero-box images, and browse unfinished work with accurate progress.

Each existing Home project-card status bar displays the same saved annotation completion as the Annotations tool, with accurate counts, percentage, and automatic refresh after relevant changes and on return to Home. This integration is part of the completion criteria, not optional follow-up work.

Saved annotations survive restarts and supported identity-preserving image/project changes. Class renames and verified library rebinding preserve completion. The shared coordinator passes interruption/recovery checks, missing initialized storage cannot silently reset progress, and validated backups can be explicitly restored. Drawing remains responsive with bounded autosave work and satisfies the specified representative-scale latency checks. Existing Intake, Master Dataset, tracking recovery, and standalone sorter behavior pass relevant regression checks.

The persisted documents expose stable image/class/shape identities, geometry, source binding, revisions, and completion state for a future dataset-creation Project Tool. This release ends at that internal contract and contains no YOLO dataset generation.
