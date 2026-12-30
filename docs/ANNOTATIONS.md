# Annotations

Open a project's **Annotations** tile, choose a class, and open an image. Alternatively,
use **Annotate** in a Master Dataset image viewer. Both routes use the same editor.
Returning to Master Dataset restores the originating image and browser context;
an Intake-origin browser retains its suspended sorting session.

Only managed JPEGs assigned to direct Intake class folders can be annotated.
Unsorted imports must be classified first. Unregistered files, unsafe links, and
missing/unreadable files do not become annotation targets automatically.

## Zoom and pan

In Annotations, the Master Dataset image viewer and Intake sorting, roll the wheel
over a detail to zoom around it. Each notch multiplies or divides magnification
by 1.15. Drag with the middle or right button to pan. Double-click the right
button to fit the whole image. Each new image opens at Fit.

Use − and + to zoom at the center, **1:1** for native pixels or **Fit** to
recenter. Zoom stops at 400% of native resolution. The miniature shows the
visible area in yellow and is read-only. Gallery scrolling and Intake number
keys keep their usual behavior.

In Annotations, hold a drawing drag near an edge to scroll across a large
subject. Escape cancels the drag. **Ctrl + Enter** marks the image complete
and advances, **Ctrl + N** goes forward and **Ctrl + L** goes back within
the current class and filter. Use **Mark Complete** to stay on the image.

## Draw and edit boxes

- **Draw Box (D):** drag anywhere inside the image to create a rectangle. Every
  new box defaults to the image's current folder class, independently of prior
  box relabeling. There is no three-screen-pixel minimum for small objects.
- Select a box in the list. Its four side and four corner handles resize it in
  either mode. **Select / Edit (V)** also allows dragging a box's interior to move it.
- In Draw mode, dragging away from the selected handles creates another box,
  including overlapping boxes. Escape cancels a drag or clears selection.
- Change the selected box's class with the class selector. **Create Class** creates
  a normal project class folder and relabels that box, without assigning a number key.
  The image stays in its current folder.
- Delete removes the selected box. Ctrl+Z undoes; Ctrl+Y or Ctrl+Shift+Z redoes.
  History contains up to 100 current-image edits and clears when leaving the image.
  Undoing a relabel does not remove a newly created class folder.

Images fit the editor without cropping, with EXIF orientation applied. All editing tools work at every zoom level.
Box coordinates are stored in full-resolution oriented image space, not screen pixels.

## Autosave and completion

Completed gestures and label changes autosave in the background. Drawing and Undo
remain usable while a save is running. The queue retains one active write and one
latest pending image snapshot; Undo commands are retained separately.

**Saved** means the latest edit is durable. On **Save failed**, the visible edits remain
available for Retry Save or Discard Unsaved Changes. Leaving, completing an image,
or closing the app waits for saves or an explicit Retry/Discard/Stay decision.

Viewing an image leaves it Not Started. Editing makes it In Progress. Use **Mark
Complete** or **Mark Complete & Next** to record review. A reviewed image with no
objects can be **Complete (no objects)**. Adding/changing/deleting boxes or changing
an individual box's class returns its image to In Progress. Renaming a whole
project class preserves class identity, completion, and completion timestamps.

Class galleries show up to 50 images per page with completion/box-count captions.
Filters include All, Unfinished, Not Started, In Progress, and Complete. Completing
an image keeps it visible until navigation; Next skips entries that no longer
match the current filter. Navigation stays within the current class.

## Home progress

The existing Home project-card bar displays completed assigned images divided by
all managed class-assigned images. Count images, not boxes; explicitly completed
zero-box images count. Unsorted images are excluded and disclosed. The separate
managed total retains its existing meaning. An empty assigned dataset shows zero;
unavailable annotation records show unavailable progress.

Returning Home and explicit Refresh reload current committed progress. A newly
classified image increases the denominator. Editing completed work reduces the
completed count. Image moves between classes, class renames, and supported library
moves preserve completion. Missing assigned records remain in the denominator until
Home reconciliation explicitly removes them. Percentages round down and reach 100%
only when every assigned image is complete.

## Storage, backup, and recovery

No database setup or additional dependency is required. The app uses Python's built-in
SQLite support and creates private storage on the first annotation mutation:

```text
%LOCALAPPDATA%/OutdoorVisionCV/annotations/<project_id>/annotations.sqlite3
```

`OUTDOOR_VISION_APP_DATA` overrides the private root for isolated runs/tests. Lifecycle
evidence is recorded outside the database, in the project registry and a private
per-project mirror. Losing previously initialized annotation storage is an error,
not a reason to recreate it empty and reset progress.

The Annotations tool shows the last backup time, Retry Backup, and Restore Annotation
Backup. Up to three validated SQLite snapshots are retained privately. Checkpoints
occur after first saved work, periodically as editing proceeds, and when leaving
the tool or closing. Backup failure is reported separately from successfully saved
annotations. Explicit restore displays snapshot dates and record counts and warns
that later edits will not be restored. Current files are archived for diagnosis.
Restored image/class bindings are validated against the current tracked dataset;
unmatched old image IDs remain historical records rather than attaching by filename.

Open Intake to recover an interrupted coordinated class operation. Do not delete
private databases/manifests to clear an error. Class recycling is blocked if surviving
managed images have boxes referencing that class. App-driven class renames preserve
stable class IDs; unexplained external folder replacement remains unresolved.

Settings library moves rebind verified class-folder filesystem observations while
preserving logical IDs and completion. Cross-drive moves retain the old source until
destination paths and annotation bindings commit. Startup resolves recorded move
intent; post-commit cleanup failure does not roll back to a partly removed source.

Tracking rebuild, fresh imports, and Windows restoration do not automatically reattach
annotations to new UUIDs. Existing annotation records remain preserved. Equal hashes
do not merge records. The editor verifies source bytes against Intake fingerprints;
changed content is blocked, preserving saved boxes.

## Development verification

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s gui -p "test_*.py" -v
.\.venv\Scripts\python.exe gui\benchmark_annotations.py --images 10000 --samples 60 --gui --output docs/annotation_benchmark_results.json
```

Tests use disposable projects/app-data roots and mocked failures. They cover geometry,
all EXIF orientations, multiple labels, revisions and transaction rollback, class
coordination/restart recovery, backup/restore, library rebinding, bounded delayed
saves, native mapped Tk editing, filtered navigation, and Home progress.

The benchmark uses synthetic images: one 6000 by 4000 JPEG for the editor and small
JPEGs for the remaining dataset. It records ordinary save latency, initial loads,
progress/checkpoint times, and native Tk overlay timings while persistence is delayed.
These fixtures do not predict throughput or memory consumption for every camera
dataset. Local results are in [annotation_benchmark_results.json](annotation_benchmark_results.json).

The recorded 10,000-image run measured approximately 35 ms at the 95th percentile
for ordinary edit commits, 1.3 ms for native canvas updates during delayed persistence,
and 0.67 seconds for progress calculation. The editor was also visually checked at
920 by 720 with an actual mouse resize in Draw mode. Copy/rebind and interrupted
cross-drive behavior were exercised through the copy branch with new filesystem
objects on the same test drive; a second physical drive was not used.

Annotation models, geometry, persistence, coordination, and services are separate from
Tk. Indexed tracking inspection avoids whole-manifest cloning for ordinary box saves.
Stable project/image/class/shape identities and content-bound documents provide the
internal contract for a future dataset-creation tool. YOLO export, generated text/YAML,
image-copy exports, automatic detection, and other annotation types are deferred.
