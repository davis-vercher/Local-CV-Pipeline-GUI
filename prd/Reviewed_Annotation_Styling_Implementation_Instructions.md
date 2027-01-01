# Show reviewed auto-annotations in the standard class style

When a reviewer marks an image complete, every retained box should look like a manually drawn box of the same class. Apply this immediately on the current image and whenever a completed image opens, including previously completed images.

## Implementation

Make this a display-only change in `gui/annotation_ui.py`. Use the current document state as the review signal. Opening, selecting, editing or saving an unfinished image does not count as completion.

1. In `_draw_boxes`, apply the blue override and dashed outline only when `self.document.state != 'complete' and box.batch_id and not box.adjusted`. Otherwise use the existing class color and solid outline. Preserve the standard white selection outline and resize handles.
2. In both `_draw_boxes` and `_update_list`, use an empty AI label for completed documents and `box.ai_label` otherwise. Keep the normal box number and class name. Hide both “AI” and “AI original” along with their confidence values. Use the same spacing as manual boxes.
3. In `mark_complete`, call `self._draw_boxes()` alongside the existing list refresh after setting the state. The list refresh alone leaves the old canvas visible. Keep the existing save and navigation barriers for Mark Complete, Mark Complete & Next and Ctrl+Enter.
4. Preserve all per-box metadata, including batch ID, confidence and adjustment history. Leave the existing document-level batch reset, persistence format, export and progress logic unchanged.
5. Update the review guidance in `docs/ANNOTATIONS.md` to describe when the AI indicators disappear.

**Reopening and editing.** Reopening a complete image keeps the standard style. If a later edit returns the image to `in_progress`, restore the existing unfinished-image rules until the reviewer marks it complete again.

## Verification

Extend the existing auto-annotation test in `gui/test_annotation_ui.py` that checks for `AI 90.0%`. Add coverage for these cases.

- Before completion, untouched suggestions retain dashed blue outlines and confidence. Adjusted suggestions retain their existing “AI original” label.
- Mark Complete updates the canvas and list without navigation or a resize. Compare unselected boxes against a manual box of the same class, including outline, dash pattern and text color. Verify selection still works and neither view shows AI text or confidence.
- After Mark Complete & Next or Ctrl+Enter, return to the image and verify the same result. Reload from disk and confirm the box metadata is intact.
- Edit a completed image, verify unfinished styling returns, then complete it again. Manual boxes and empty images should behave as before.

Run `python -m unittest test_annotation_ui test_auto_annotation` from `gui` with a graphical desktop available.
