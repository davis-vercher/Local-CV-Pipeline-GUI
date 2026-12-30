# Zoom, pan and annotation shortcuts

## Implementation brief for Codex

Implement a shared image viewport in the Windows Tkinter/Pillow app. Start from main with the annotation editor present (reviewed at 20f7988). Read the existing viewer code and tests before editing. Deliver working code, automated tests and updated user documentation. Preserve existing data formats and project behavior.

| Surface | Integration points | Behavior to preserve |
|---|---|---|
| Annotations | gui/annotation_ui.py, _render_editor, _render_canvas, gui/annotation_geometry.py and gui/annotation_services.py | Full-resolution oriented geometry, selection, editing, history, save and completion |
| Master Dataset single-image viewer | gui/master_dataset_ui.py, _show_image and _render_viewer | Gallery wheel scrolling, navigation, return position and Annotate entry |
| Intake sorting | gui/intake_ui.py, show_sorting, _load_sort_image and _render_image | Number-key classification, Skip, Undo and suspended sessions |

Apply viewport controls to all three surfaces. Keep galleries, import previews and the standalone JPEG sorter unchanged. Restrict the new workflow shortcuts and drawing behavior to Annotations.

## User-selected interactions

| Input | Result |
|---|---|
| Wheel up / down over image canvas | Zoom about the pointer. Multiply scale by 1.15 per notch up and divide by 1.15 per notch down. |
| Hold middle button or right button and drag while zoomed | Move the image with the pointer. Release to stop. |
| Double-click right button | Return to centered Fit. |
| Change image | Start at centered Fit, including Previous, Next, classify, Skip and Undo when they change the image. |
| Ctrl + Enter | Mark Complete **and advance** using the existing Mark Complete & Next action. |
| Ctrl + N | Next image in the current annotation sequence. |
| Ctrl + L | Previous image in the current annotation sequence. |

Add no keyboard zoom shortcuts. Keep the existing separate Mark Complete button. Route shortcuts through mark_complete(advance=True) and navigate_image(+1/-1), or their current equivalents. Preserve filters, class boundaries, end-of-list behavior, zero-object completion, pending-save waits and failure decisions. Never call Next separately after completion. A failed save must not silently advance.

Scope bindings to the active surface. Ignore workflow shortcuts inside text inputs, dialogs, active gestures and disabled or busy states. Suppress key repeat that could complete multiple images. Consume handled events once. Remove bindings and cancel timers when leaving. Keep ordinary scrolling outside the viewport and Intake's digit mappings intact.

## Controls and overview

Show current zoom percentage, −, +, Fit and 1:1 buttons with tooltips in each viewer. Explain the wheel, both pan gestures and right double-click in tooltips. Include shortcut hints on the matching annotation actions. Keep controls accessible at 920 × 720 and under Windows display scaling.

Use 100% for one oriented source pixel per canvas pixel. Show enough precision to distinguish Fit from nearby steps. Buttons use the same zoom factor about the viewport center. Fit recenters. 1:1 preserves the center subject where bounds allow. Disable actions that cannot change the view.

Include a small, read-only overview in every viewer. Show the whole oriented image with a high-contrast rectangle around the visible portion. Intersect the inverse-mapped canvas bounds with the image before mapping to the thumbnail. At Fit outline the entire image. Update during wheel zoom, drag, auto-pan, resize, reset and image changes. Reserve space outside the editable image so the overview cannot hide a subject. No click, drag or navigation behavior in the overview.

## Shared viewport and rendering

Build one independently testable transform and reuse its interaction logic across the three views. Keep viewport state transient and separate from annotations and tracking. Suggested implementation defaults below resolve unspecified edge cases. Keep tuning values centralized.

1. For oriented dimensions W × H and drawable canvas w × h, use Fit = min(w/W, h/H, 1). Center smaller images at native size to keep 1:1 available. Ignore zero-size layout events. Clamp zoom to [Fit, 4.0], where 4.0 means 400% of native resolution.
2. Map image point p to canvas point q = offset + scale × p. Invert with p = (q − offset) / scale. Use floating point until rasterization. On wheel input compute p under the cursor before scaling, then set offset = q − newScale × p. Apply bounds last. At Fit always recenter. Accumulate partial Windows wheel deltas, using 120 units per notch. Ignore wheel input during a drag.
3. While zoomed allow a small margin on each axis. Start with m = min(32 logical pixels, 5% of axis length). For canvas length C and scaled image length S, clamp offset between min(0, C − S) − m and max(0, C − S) + m, ensuring some image remains visible. On resize keep Fit centered or preserve the image point at the old viewport center and reapply bounds.
4. Distinguish clicks from drags using a suggested 4 logical pixel movement threshold. A right drag invalidates the click sequence. Reset only after the second right release qualifies as a click within system double-click timing and distance. A single right click has no editing effect. Capture motion and release outside the canvas safely. Clear gesture state on focus loss, cancellation or teardown.
5. Inspect open_editor and other preview loaders. A reduced preview alone cannot supply native detail. Fetch oriented source pixels for the visible crop at high zoom, respecting existing file identity checks. Avoid building a full 400% bitmap. Reuse a bounded preview for Fit and the overview. Coalesce redraws, keep Tk updates on the UI thread and discard late results for stale images or viewport revisions. Release old image resources on navigation.

## Annotation correctness

Keep Draw, Select/Edit, move, resize, delete, relabel, undo, redo and autosave available at every scale. Use the same transform for pixels, overlays, handles, hit testing and pointer input. Preserve existing EXIF orientation and full-resolution coordinate conventions. Keep line widths, handle sizes and hit radii constant in screen units. Clip rendering at the viewport. Never truncate stored boxes to the visible crop.

Ignore drawing starts outside the image. Clamp drawing endpoints to image bounds. Keep existing minimum box and validation rules in image coordinates. Panning and zooming preserve mode, selection, box data, history, dirty state and completion. Never let a pan initiate or commit a box.

**Automatic panning during new-box drawing** runs only while zoomed and drawing with the left button. Start with a 24 logical pixel edge band and a 16 ms timer. Increase speed toward the edge up to 480 logical pixels per second using elapsed time. Support corners and a stationary pointer. Reveal more image in the edge direction and stop at the image boundary. Keep the starting image point fixed and recompute the endpoint through the updated inverse transform each tick. Update the overview and temporary box together. Stop immediately on leaving the band, release, cancellation, focus loss or teardown. Commit one valid box as one undoable operation on release. Cancellation leaves no partial box. Do not auto-pan while merely hovering, moving or resizing.

## Acceptance and verification

Add deterministic geometry tests and Tk integration coverage for all three surfaces. Run the existing suite before and after changes from the repository root.

~~~powershell
python -m unittest discover -s gui -p "test_*.py" -v
~~~

- [ ] Check portrait, landscape, tiny and large sources, all EXIF orientations, resize, Fit, 1:1 and 400%. Verify pointer anchoring within one canvas pixel when unclamped and reciprocal wheel steps without drift.
- [ ] Verify both drag buttons, margin limits, right double-click, drag followed by click, release outside the canvas and rapid navigation. Verify overview bounds and that it accepts no navigation input.
- [ ] Draw at 400%, pan, resize a box, return to Fit, undo/redo and reopen. Compare persisted image coordinates. Verify viewport-only changes leave completed images complete.
- [ ] Draw across multiple viewport widths using auto-pan. Check corners, cancellation, image boundaries, one undo entry and no surviving timer.
- [ ] Test all three shortcuts with unfinished filters, page boundaries, last image, zero boxes, delayed saves, failed saves, held keys and modal focus. Confirm no shortcut leaks into Intake or Master Dataset.
- [ ] Exercise repeated viewer entry and exit, gallery scrolling, classification, Skip, Undo and return from Annotations. Verify no duplicate events or stale frames.
- [ ] Manually inspect a detailed 6000 × 4000 JPEG at native and 400% on Windows. Check fine detail, overlay alignment, responsiveness and memory during repeated zoom and navigation. Record environment and any untested cases.

Update README.md and relevant guides, including obsolete statements that zoom and pan are deferred. Report changed files, test counts, skips, manual results and any remaining limitations. Do not claim manual checks that were not performed.
