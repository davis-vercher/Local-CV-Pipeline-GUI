# Master Dataset

Open a project and choose **Master Dataset**, or use **Review Master Dataset** from Intake. Both entry points use the same browser. Back returns to the screen you came from; Project Tools remains accessible from an Intake-origin summary.

## Zoom and pan

In Annotations, the Master Dataset image viewer and Intake sorting, roll the wheel
over a detail to zoom around it. Each notch multiplies or divides magnification
by 1.15. Drag with the middle or right button to pan. Double-click the right
button to fit the whole image. Each new image opens at Fit.

Use − and + to zoom at the center, **1:1** for native pixels or **Fit** to
recenter. Zoom stops at 400% of native resolution. The miniature shows the
visible area in yellow and is read-only. Gallery scrolling and Intake number
keys keep their usual behavior.


## Browse classes and images

The summary shows direct class folders, managed counts, and separate warnings/locations for unregistered, invalid, missing, or nested files. Class names open in-app galleries. **Open in Explorer** is a separate action.

Each gallery shows up to 50 tracked JPEGs per page, with filename captions and one to five columns according to available width. Scroll within a page and use Previous/Next Page to change pages. Empty classes remain visible. Unknown JPEGs never become thumbnails or managed images automatically.

Click a thumbnail to open the image in the app. Previous/Next and left/right arrow keys traverse the whole class, including page boundaries. **Back to Class** restores the gallery position; after navigating to another page's image, it returns to that image's page. Escape steps back through the screens, and closes an active dialog first. Thumbnail cells support Tab and Enter/Space.

**Image Details** uses the same read-only dialog as Intake: full UUID, **SHA-256 (encoded file bytes)**, assigned/current names, provenance, batch/time, size, dimensions, and copy buttons. A display error does not hide stored metadata. Display orientation respects EXIF without rewriting the JPEG.

## Move and recycle one image

**Move to Class** lists existing classes in this project, excluding the current class. It preserves the UUID, original assignment, fingerprint, and provenance. If the destination filename is occupied, the existing sequence allocator supplies a new name and the app reports it. No existing file is overwritten. Create classes in Intake or while relabeling boxes in Annotations.

**Annotate** opens the shared bounding box editor for the current image and returns
to this browser/image afterward. Normal project classes may also be created while
relabeling a box in that editor. Existing box labels and completion follow the image
UUID when Move to Class changes its folder; future boxes default to the new folder class.
See [Annotations](ANNOTATIONS.md) for editing, autosave, completion, and recovery.

**Recycle Image** always opens a warning with the filename, class, and path. Cancel is initially focused. Confirming sends only that image to the Windows Recycle Bin and removes its managed record. There is no permanent-delete fallback.

Master Dataset has no Undo or bulk actions. Restoring an image through Windows restores its physical file, not its private tracking identity; it becomes unregistered. Move it back through normal class navigation if you want to reverse a move. Existing Intake Undo remains available for entries whose images have not subsequently changed in the browser.

Moving keeps the overall managed total unchanged. Recycling updates the total after durable cleanup. The viewer advances to the next surviving image at the same position, or the previous image at the end. An emptied class returns to its empty gallery.

## Refresh and recovery

Browser Refresh reloads directory observations and the existing registry. Browsing does not create Intake folders, allocate identities, update hashes, register unknown files, remove missing records, or repair private manifests/backups. Home Refresh remains the explicit project-wide reconciliation boundary.

If tracking is missing, unsupported, corrupt, or awaiting recovery, the browser offers **Open Intake for recovery**. File actions revalidate the selected UUID, current path, filesystem observations, and destination after confirmation. Uncertain interrupted actions remain journaled and block further changes until recovery, rather than moving or deleting a different file.

## Internal structure and verification

- `master_dataset_services.py` provides detached read models, direct-class scanning, pagination, EXIF-aware previews, a bounded cache, and validated action wrappers.
- `ImageStore.inspect_manifest()` is the non-mutating read boundary. `load_manifest()` retains its existing recovery/write behavior and is not used for ordinary browser reads.
- `master_dataset_ui.py` owns one shared controller, with at most two workers and current-page preview jobs. Tk and PhotoImages stay on the main thread. Generation tokens discard obsolete page/view results; owned timers, wheel/key bindings, and image references are disposed with the controller.
- `image_details_ui.py` shares presentation and restores the caller's actual state. Intake retains its originating controller/session when the browser is opened from it.
- File moves/recycling reuse `image_tracking.py` journals and schema v2. Browser navigation/cache state stays in memory.

Run from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s gui -p "test_*.py" -v
.\.venv\Scripts\python.exe gui\benchmark_master_dataset.py --images 10000
```

The tests cover both entry paths, cross-page navigation, details/clipboard focus, actual mapped viewport resizing and scroll restoration, single-file actions, failure/restart recovery, stale external changes, non-mutating reads, and bounded caching. Recycling is mocked against disposable fixtures; tests do not recycle user images.

The optional benchmark creates an isolated temporary managed dataset and measures summary, first gallery page, subsequent page, and single-image loading. It also checks page/widget/cache bounds. Small synthetic JPEG timings do not predict full-size camera-image decoding throughput.

Local results are recorded in [master_dataset_benchmark_results.json](master_dataset_benchmark_results.json): approximately 3.9 seconds for summary, 4.0 seconds for the first gallery page including a fresh snapshot, 1.2 seconds for another page, and 0.5 seconds for a single image. The first two pages retained 100 cached thumbnails totaling about 2.9 MB of Pillow RGB payload. Tk objects remain limited to the current 50-image page; these figures are not whole-process peak-memory measurements.
