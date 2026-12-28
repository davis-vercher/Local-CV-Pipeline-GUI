# Master Dataset: Implementation Instructions

**Status:** Implementation instructions based on confirmed user choices. This task creates documentation only; application code is unchanged.

**Baseline:** The current local `main` branch includes the merged durable image tracking implementation. Read this document with [the tracking integration guide](../docs/IMAGE_TRACKING.md) and the current code. Preserve the existing UUID, encoded-byte SHA-256, filename allocation, and recovery contracts.

## 1. Confirmed requirements

| Topic | User decision |
| --- | --- |
| Entry points | Add a **Master Dataset** tile alongside **Intake** on Project Tools. Keep Intake's **Review Master Dataset** button. Both open the same Master Dataset screen. |
| Class browsing | Clicking a class opens its images inside the app. |
| Gallery membership | Show tracked images only. Report unregistered JPEGs separately without adopting them. |
| Gallery layout | Up to five columns, adapting to available window width. |
| Gallery navigation | Pages of 50 images. |
| Thumbnail captions | Filename only. |
| Single-image view | Open the selected image in the GUI; provide Previous/Next buttons and left/right arrow navigation through the current class. |
| Return behavior | Return to the same class-gallery page and position. |
| Image details | Make the app's stored image metadata available, as in Intake sorting. |
| Dataset changes | Allow moving an image to another class and recycling an image. |
| Selection | One image at a time; no multi-selection or bulk actions. |
| Undo | No app Undo for Master Dataset moves or recycling. Existing Intake Undo remains supported. |
| Recycling | Show a warning and require confirmation for every image. |

## 2. Scope and implementation defaults

Implement a shared Master Dataset summary, a paginated class gallery, and a single-image viewer. Put **Move to Class** and **Recycle Image** in the single-image viewer so their target is always the image currently on screen. Opening an image is the selection mechanism; do not introduce a second gallery selection model.

Use existing direct class folders under `intake/sorted` as move destinations, including unmapped classes. Exclude the current class. Creating, renaming, and deleting class folders remain Intake operations. Moving to another project, moving back to the unsorted queue, annotations, MegaDetector, species prediction, duplicate detection, and metadata editing are outside this release.

Preserve the summary's current class ordering: mapped classes by number key, followed by unmapped classes alphabetically. Within a class, order by current filename case-insensitively, with UUID as a deterministic tie-breaker. Use the current filename, not the originally assigned filename, in thumbnail captions.

Use an **Image Details** button and a shared read-only dialog, consistent with Intake. Do not add an always-visible metadata sidebar in this version. The viewer should fit images to available space without cropping; zoom/pan is not required.

This release extends the earlier identity PRD's unsorted-only image-details scope to sorted images and explicitly adds individual-image moves/recycling. It does not change identity semantics or authorize automatic registration of unknown files.

## 3. Current code and required refactoring

The existing summary is implemented by `IntakeUI.show_review()` and `_render_review()` in `gui/intake_ui.py`. `OutdoorVisionApp.show_project_tools()` currently builds only the Intake tile. Summary counts come from `review_dataset()` in `gui/intake_services.py`. Stored-detail formatting is in `image_details()` in that same service module; its dialog currently belongs to `IntakeUI` and restores the hard-coded `intake_sorting` state when closed.

Do not implement the new tile by constructing an Intake controller and programmatically navigating through its screens. Extract the existing summary into a shared controller and route both entry points to it. Preserve its existing counts, warnings, and Explorer links while making classes open in-app.

| File | Required change |
| --- | --- |
| `gui/outdoor_vision_app.py` | Add the tile, browser entry points, controller lifecycle management, and origin-aware return navigation. Include the browser in app-close handling. |
| New `gui/master_dataset_ui.py` | Own summary, class gallery, single-image viewer, dialogs for Move/Recycle, and session navigation state. |
| New `gui/master_dataset_services.py` | Provide UI-independent dataset/class snapshots, ordered image read models, page calculations, and validated single-image action entry points. |
| New `gui/image_details_ui.py` | Share the Image Details dialog across Intake and Master Dataset. Accept an image read model and caller context; never assume the sorting screen is active. |
| `gui/intake_ui.py` | Route both existing Review buttons to the shared summary. Reuse the shared details dialog. Preserve Intake import/sorting behavior and Undo semantics. |
| `gui/intake_services.py` | Reuse or delegate `review_dataset()` and image-detail formatting; avoid two independent class-counting implementations. Keep backward-compatible wrappers where useful. |
| `gui/image_store.py` | Add a public non-mutating snapshot inspection API for browser reads; the current `load_manifest()` can repair/write backup state. |
| `gui/image_tracking.py` | Reuse/refine the journaled move service and add individual-image recycling using the established transaction/recovery mechanism. |
| `gui/image_models.py` | Reuse existing models. Extend validation only if required by the new service; do not add browsing state to managed-image records. |
| Tests and READMEs | Add the coverage and user/developer instructions described below. |

Keep service code independent of Tkinter. Keep mutations and private JSON handling out of UI callbacks. Use the existing Pillow, Tkinter, and Send2Trash dependencies; no new library is required.

## 4. Navigation and controller lifetime

```text
Project Tools -> Master Dataset tile ----+
                                        +-> Master Dataset summary
Intake -> Review Master Dataset ---------+        -> Class gallery
                                                     -> Single-image viewer
```

1. Build the new tile using the existing visual style, focus indication, and mouse/Enter/Space activation. Description: "Browse sorted classes, inspect images, and manage the master dataset."
2. Both routes must construct the same shared summary with the same service behavior. Do not maintain a separate Intake copy of the summary.
3. Carry a return context: project ID, entry origin, and callback/session reference. Summary **Back** returns to Project Tools for tile entry and to the appropriate Intake screen for Intake entry. Provide a clear **Back to Project Tools** path from the browser as well.
4. Class **Back** returns to the summary. Image **Back to Class** returns to the gallery's saved page, scroll position, and focused image. Escape follows this hierarchy, except that an open dialog consumes Escape first.
5. Keep browser state in memory: selected class, ordered image IDs, page index, scroll anchor/offset, last focused UUID, and current viewer index. No persistence across app restarts is required.
6. When an image is viewed across a page boundary with Next/Previous, returning to the gallery shows the page containing that currently viewed image and focuses it. Without such navigation, restore the exact page/position used to open it.
7. Do not discard an active Intake Undo session as an incidental effect of opening the shared browser. Preserve/suspend the originating controller when necessary, or apply the existing explicit leave/clear behavior at its established boundary. Completion's existing deliberate Undo clearing remains deliberate.
8. Suspend/unbind Intake sorting hotkeys while browsing. Dispose only controller-owned bindings, timers, queues, and image references when leaving. Stale worker results must not recreate an old screen.

Use explicit states such as `master_dataset_loading`, `master_dataset_summary`, `master_dataset_class_loading`, `master_dataset_gallery`, `master_dataset_image`, and `master_dataset_mutating`. Share the app's existing coordinator rather than running competing tools that mutate the same project simultaneously.

## 5. Snapshot reads, eligibility, and counting

### Browser inspection

Add a service/store boundary such as `inspect_manifest()` that reads and validates the current schema-v2 active manifest without initializing state, rewriting backups, performing recovery, or reconciling files. Return a detached snapshot and revision. Do not call the private JSON reader directly from UI code.

If the active manifest is missing, corrupt, unsupported, or has pending recovery, show an actionable tracking-state message and offer navigation to Intake recovery. A valid backup may be reported as recoverable, but browsing must not silently restore it or resolve pending filesystem operations. Preserve the existing unsupported/legacy-schema behavior.

For a new project without `intake/sorted`, show an empty Master Dataset state with an **Open Intake** action. Opening the new tile must not create Intake folders, image identities, or an empty manifest as a side effect.

### Class snapshots

- Inspect only safe direct class folders under `intake/sorted`. Keep existing nested-folder warnings; do not descend into nested class folders for the gallery.
- A gallery entry requires a managed-image record whose current relative path is a direct JPEG in that class and whose safe file is presently available. Use `(project_id, image_id)` as identity.
- Valid direct unregistered JPEGs contribute to a separate warning/count and a locations/details list. They do not become thumbnails, actions, queue entries, or managed records.
- Invalid/unreadable unknown JPEG candidates are separate findings, not valid unregistered JPEGs. Do not fingerprint any candidate while browsing.
- A tracked record with a missing file does not contribute a present thumbnail. Report the missing-path finding without deleting the record or reconnecting it. Explain that Home Refresh performs reconciliation.
- If a tracked file exists but fails image decoding, retain an error placeholder in its slot rather than silently dropping the image. Stored metadata remains inspectable. Report unreadable-file errors accurately.
- Existing managed records may have hashes/sizes captured at import. Do not refresh those values during browsing or label the stored hash as a current content audit.
- Preserve current managed summary counts, class ordering, unknown/invalid warnings, and Explorer buttons. If mappings cannot be read, use alphabetical class ordering with a warning rather than rewriting mappings or unnecessarily blocking a valid managed dataset.

Build UUID and normalized relative-path indexes once per snapshot. Hold the project lock briefly for the detached registry snapshot, then release it before directory enumeration or image decoding. Do not repeat whole-project scans or ancestor checks for every thumbnail. Safely validate the selected class once per load and each file before opening it.

Master Dataset **Refresh** reloads the browser's snapshot and directory observations. It does not invoke `reconcile()`, adopt files, recompute SHA-256, remove missing records, or replace Home's project-wide audit. Do not publish a subset's unregistered count as the project-wide count.

## 6. Shared Master Dataset summary

Keep the recognizable existing summary: project/dataset path, total direct managed images, direct class rows with managed/unregistered counts, nested-folder warnings, and available error/location details.

Make each class name/row activate its in-app gallery by mouse or keyboard. Preserve the separate **Open in Explorer** action; clicking it must not also trigger gallery navigation. Empty classes remain visible and open to a useful empty-gallery state.

Keep **Refresh**, **Open sorted in File Explorer**, and origin-aware Back controls. Preserve a stable class identity/path selection when refreshing; if a class has disappeared, show a message and return to the refreshed summary without assigning its images to another class.

## 7. Class gallery and pagination

### Layout

- Display at most **50 ordered managed entries per page**, in a responsive grid with **one to five columns**. At five columns, a full page has ten rows; narrower layouts may have more rows while retaining 50 entries per page.
- Maintain row-major order through window resize and Windows display scaling. Resizing changes column count, not the page's membership or sort order.
- Preserve aspect ratio and fit the complete image into a consistent thumbnail area. Use a neutral background for letterboxing; do not crop animals out to fill a square.
- Show only the current filename as the normal caption. Support long names through safe truncation/tooltip or wrapping without breaking the grid.
- Clicking a thumbnail or its filename opens the image viewer. Make each image keyboard reachable with a visible focus indicator; Enter/Space opens it.
- A partial final row contains only real entries. Do not count blank cells as images.

### Controls and state

Show class name, managed count, **Page X of Y**, an image range such as **1-50 of 137**, **Previous Page**, **Next Page**, **Refresh**, and Back. Disable unavailable page controls. A single empty class has an empty-state message and disabled pagination, not a fictional image count.

Allow vertical scrolling within the current page when its rows exceed the viewport. Scope mouse-wheel handling to this view. Store the first visible UUID/row and relative offset, not just a raw fraction that becomes meaningless after resize or removal.

After refresh/mutation, rebuild membership and clamp the page to the last valid page. Preserve the selected/anchor UUID if still present; otherwise use its nearest surviving neighbor. If the final page becomes empty, move to the previous valid page; if the class becomes empty, remain in its empty gallery.

### Thumbnail loading

Load thumbnails asynchronously for the current page, prioritizing visible rows. Use a bounded worker pool/queue and a bounded in-memory LRU cache, for example at most 150 thumbnails and 64 MiB of thumbnail payload. Do not decode or instantiate PhotoImages for an entire 10,000-image class.

Create and update Tk widgets and `ImageTk.PhotoImage` only on the Tkinter thread. Workers return decoded/resized Pillow results and errors via queues. Use EXIF-aware orientation for display without rewriting source bytes. Retain the necessary PhotoImage references only while cached/visible.

Key thumbnail work/cache entries by project, UUID, current relative path, observed file size/modification time, and requested size. These observations invalidate display caches; they do not refresh the stored import fingerprint. Use generation tokens so results from a previous page, class, resize, or disposed controller are discarded and their resources released.

## 8. Single-image viewer and metadata

1. Open the selected current-class image inside the GUI and display its current filename, class, and position, e.g. **Image 51 of 137**.
2. Fit it to the available viewing region, preserving aspect ratio and EXIF display orientation. Perform decoding/resampling in workers; resize smoothly with debouncing and discard obsolete results.
3. Provide **Previous**, **Next**, **Back to Class**, **Image Details**, **Move to Class**, and **Recycle Image**. Retain **Open Image Externally** if practical, using the safe current path. Arrange/wrap controls so all remain usable at the existing minimum window size.
4. Previous/Next and left/right arrow keys traverse the complete current-class order, including across 50-image page boundaries. Stop at the ends; no wrap-around. Disable the unavailable end button.
5. Do not call Intake's sorting functions or show Skip/classification number-key controls here. Arrows and other shortcuts must not fire when focus is in a text/control field, another window, or a modal dialog.
6. Extract/reuse the Image Details presentation. Show full UUID, **SHA-256 (encoded file bytes)**, current and originally assigned filenames, current project-relative path, original source filename/path, batch/time, encoded size, dimensions, and recovered-provenance status.
7. Keep details selectable/read-only, with **Copy UUID** and **Copy SHA-256**, accessible long values, locale-formatted time, and explicit unknown values for recovered metadata. Clipboard failure leaves the dialog open with an error. Closing details restores the caller's actual view/state, not a hard-coded Intake sorting state.
8. If decoding fails, show a useful error and the stored metadata. Keep navigation working. Disable mutations for missing/inaccessible paths; a decoder error alone need not prohibit moving/recycling a still-present safely verified file.

The details formatter is shared; do not create subtly different SHA labels, provenance interpretations, or timestamp conversions for Intake and Master Dataset.

## 9. Move an image to another class

### User flow

**Move to Class** opens a dialog naming the current image/source class and listing existing, safe direct destination classes. Exclude the current class case-insensitively. If there are no other classes, disable the action and explain that classes can be created in Intake. Confirm the destination with a **Move Image** button; Cancel/Escape performs no operation.

Do not add app Undo, bulk selection, folder creation, cross-project moves, or unsorted-queue destinations. A user can move an image back by browsing its destination class and performing another move.

### Service contract

Add a public entry point such as `move_dataset_image(project, image_id, expected_path, destination_class)` that validates Master Dataset eligibility and delegates to the established journaled move machinery.

- Re-read trusted state under the per-project lock and reject pending recovery, stale/missing IDs, changed source paths, unsafe paths, or missing/changed destinations. Revalidate filesystem observations used by the UI; do not act on a stale thumbnail index or a cached absolute path.
- Preserve UUID, SHA-256, originally assigned filename, batch, timestamps, byte size/dimensions, and provenance. Update only the supported current location/lifecycle and operation metadata. The image remains sorted and never enters the Intake queue.
- Use a no-overwrite filesystem move. On a destination-name collision, use the existing project-wide monotonic allocator, persist its advanced counter, preserve the originally assigned filename, and disclose the actual new current filename.
- Reuse persistent before/after intent, affected-record snapshots, filesystem identity checks, backup handling, rollback, and next-entry recovery. Never return success while file and durable record disagree.
- Run the operation outside Tkinter. Block conflicting actions and closing/navigation that could abandon the protected mutation; do not invent mid-commit cancellation.
- On success, update source/destination class counts, browser snapshots/caches, and derived project statistics. The overall managed total remains unchanged. Keep Intake mappings and labeling semantics unchanged.

The current generic `move_image()` validates an arbitrary destination folder. The new public wrapper must enforce a different, existing **direct class in the same project**, rather than exposing that lower-level flexibility to the browser.

## 10. Recycle an individual image

### Required warning

Every **Recycle Image** click opens a warning showing the filename, class, and current path. State plainly that the image will be sent to the Windows Recycle Bin, removed from the Master Dataset/tracking records, and has no app Undo. Explain that restoring a physical file through Windows does not automatically restore its private tracking identity; it will be unregistered until handled through the supported Intake/recovery workflow.

Provide **Cancel** and **Recycle Image**. Give Cancel initial focus/default behavior; Escape cancels. Do not require typing a class-deletion phrase for this single-image action. Do not recycle anything until confirmation.

### Service contract

Add a public entry point such as `recycle_dataset_image(project, image_id, expected_path)` using Send2Trash and the existing journaled recycling mechanism.

1. Under the project lock, revalidate the UUID, source path, direct-class membership, filesystem identity, and current tracking state. Resolve from the current project root. Only the selected managed JPEG is the target; never the parent class or neighboring files.
2. Persist a recovery intent identifying the affected UUID, source path, required before/after record state, queue/statistics state, and phase before calling Send2Trash.
3. Call Send2Trash and verify the selected source is no longer present. Do not fall back to permanent deletion if recycling fails or is unavailable.
4. After successful recycling, remove that image's managed record and any defensive stale queue reference, retain import-batch history, and commit the resulting statistics. Do not lower/reuse the filename sequence or invent a new identity.
5. If recycling fails with the original file intact, retain its record and counts. If recycling succeeded but persistence failed, retain recoverable intent and complete cleanup through the established recovery service. Report incomplete/uncertain outcomes accurately and block further conflicting changes.
6. Invalidate the selected image's cached previews, update the gallery/summary and Home's derived count after success, and leave class folders/mappings and unregistered files unchanged.

The generic recovery code already handles `recycle` intents. Extend and test its use for a **file**, alongside existing class-folder recycling; do not create a second unjournaled deletion path. Prefer keeping schema v2 and existing operation types if their current validated fields cover the file operation.

## 11. Viewer behavior after actions and external changes

After a successful move or recycle, remove the image from the current class's ordered list and display the image now at the same list index. If the removed image was last, display the preceding image. If none remain, return to the same class's empty gallery. Do not automatically switch to the move destination class.

Recalculate viewer position, end-button states, page boundaries, and the return anchor from the updated UUID list. A moved/recycled image must not remain as a stale clickable thumbnail. A failed operation leaves the image/selection visible with an error, unless tracking recovery is required; in that case replace mutation controls with recovery guidance.

External moves/deletions while browsing must yield a missing/stale-file message and Refresh option, not automatic identity reassignment or deletion. A renamed/missing class returns to the summary with an explanation. Revalidate an action after its confirmation dialog: a file can change while the dialog is open.

Preserve all existing source bytes, identity rules, reparse-point restrictions, project-relative paths, and single-writer coordination. Browser refresh does not synchronize changes from Explorer into authoritative identity state; Home Refresh remains that boundary.

## 12. Implementation sequence

1. Add detached snapshot/read models and testable class listing/page/order helpers. Add non-mutating manifest inspection and explicit recovery-required results.
2. Extract the shared metadata dialog and summary while preserving the current Intake entry path and its tests.
3. Add the Project Tools tile, shared controller ownership, entry-origin navigation, and correct disposal of Intake/browser callbacks.
4. Implement the 50-image responsive gallery, current-page thumbnail pipeline/cache, keyboard access, and restoration of page/scroll/focus state.
5. Add the full-image viewer, class-wide Previous/Next, metadata access, decode failures, and stale-result handling.
6. Add validated journaled class-to-class movement and per-image recycling, including warning/confirmation, failure recovery, and UI count/cache updates.
7. Finish regression, failure-injection, GUI, and large-class verification; update both READMEs and the tracking integration guide.

Make each step reviewable. Do not alter dataset paths, re-import existing images, migrate manifests, or modify the standalone JPEG sorter as part of this implementation.

## 13. Required verification

### Automated service and lifecycle tests

| Area | Required cases |
| --- | --- |
| Entry paths | Tile and Intake Review use the same summary; Back targets the correct origin; active Intake Undo semantics remain intact. |
| Class membership/counts | Present tracked direct JPEGs only; separate valid-unregistered/invalid findings; ignored nested folders; missing classes/files; corrupt mappings with alphabetical fallback. |
| Read-only browsing | Summary/gallery/details do not initialize folders/state, rewrite manifests/backups, register files, hash content, reconcile paths, or mutate queues/statistics. Pending/corrupt/unsupported tracking produces actionable results. |
| Pagination | Counts 0, 1, 49, 50, 51, 100, and 101; deterministic order; page clamping after removals; resize changes columns without changing the page's entries. |
| Images/navigation | Open by UUID; Previous/Next within/across pages; first/last boundaries; EXIF display; corrupt image placeholders; stored details when rendering fails; same-page/anchor restoration. |
| Worker/cache lifecycle | Bounded current-page work and cache; obsolete page/resize/controller results ignored; main-thread-only Tk/PhotoImage calls; images/resources released; no leaked global key or wheel bindings. |
| Move | Identity/provenance retention; correct source/destination counts; untouched queue/mappings; same-class/unsafe/cross-project target rejection; stale image/destination; name collision allocation; no-overwrite; failed save/rollback and restart recovery. |
| Recycle | Warning cancellation makes no change; selected file only; Send2Trash failure retains records; no permanent-delete fallback; successful cleanup; batch history retained; counter not reused; persistence failure and restart before/after physical recycling. |
| Statistics | Move preserves total; recycle removes the selected present managed image; Home cache failures do not misreport a committed mutation as unperformed; no guessed changes to aggregate labeling state. |
| Details/shortcuts | Same full UUID/hash and encoded-byte label in both tools; copy actions and copy failure; correct return state; sorting/arrow shortcuts suppressed in dialogs/text controls. |

Add focused `test_master_dataset_services.py` and `test_master_dataset_ui.py`; extend existing tracking, store, and Intake UI tests where shared behavior changes. Use isolated project/app-data roots and mocked Send2Trash, rather than recycling user data or writing tests against the real library.

Run the existing suite from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s gui -p "test_*.py" -v
```

### Manual GUI and representative performance checks

- Exercise both entry routes at the existing minimum window size and larger sizes, with common Windows scaling. Confirm every toolbar action, caption, warning, and pagination control is usable.
- Browse multi-page classes, resize from five columns to fewer, open images near page boundaries, navigate across them, and return to the correct page/focus/scroll anchor.
- Verify keyboard-only row/cell access, arrow navigation, modal focus, Escape/Cancel, text selection, clipboard buttons, and independent Explorer actions.
- Move an image into an occupied destination name; confirm the displayed rename, unchanged UUID/hash/assigned filename, and correct source/destination counts.
- Cancel and confirm individual recycling; simulate unavailable recycling and interrupted persistence. Confirm only the selected image is affected and the app never claims complete success while recovery is required.
- Test empty classes, disappeared paths, corrupt images, unregistered/invalid files, missing/unsupported tracking, and rapidly switching pages/views while thumbnails are still loading.
- Use a class with 5,000-10,000 managed records. Measure time to summary, first usable gallery page, page changes, full-image display, peak preview memory, and mutation responsiveness. Confirm decoded previews/widget counts remain bounded by page/cache limits rather than total class size.
- Record fixture sizes and timings honestly. Thumbnail browsing adds JPEG decoding work not represented by the earlier metadata-only tracking benchmark. Keep the UI repainting and show loading/mutation status instead of blocking Tkinter.

## 14. Definition of done

Both Project Tools and Intake open one shared Master Dataset summary. Users can open any safe direct class, browse tracked images in pages of 50 with up to five columns, inspect individual images and stored details, navigate within the class, and return to the right gallery position.

Users can move one image to another existing class and recycle one image only after its warning/confirmation. No Master Dataset Undo or bulk actions appear. All successful/failed/interrupted mutations respect the established identity, filename, no-overwrite, Recycle Bin, and recovery contracts.

Existing Intake sorting/Undo, project Home behavior, the standalone sorter, and tracking formats remain compatible. The applicable regression tests pass, the GUI/performance checks are recorded, and the implementation/documentation are ready for local review before any separate GitHub update.
