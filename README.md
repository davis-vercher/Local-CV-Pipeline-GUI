# Outdoor Vision CV Desktop App

A local Windows desktop application for creating and managing computer-vision
projects. The project home page now includes Intake, the first stage of the
Outdoor Vision CV data-preparation pipeline.

The original JPEG Dataset Sorter remains available as a standalone tool. Intake
is integrated separately and does not replace or modify the legacy workflow.

## Setup

1. Double-click `gui\run_outdoor_vision_cv.bat`. It will use a compatible local
   Python installation automatically when one is available.
2. Install the local dependencies once with:

       python -m pip install -r gui\requirements.txt

3. If the launcher reports that Python is missing, install Python 3 for Windows
   from python.org. During installation, enable **Add Python to PATH** and ensure
   Tcl/Tk is selected.

The applications do not connect to the internet.

Intake supports local Windows folders only. Network, UNC, removable, and mapped
drive locations are not guaranteed or supported.

## Home Page Use

1. On first launch, select a user-accessible parent folder. The app creates and
   remembers an `outdoor_vision_CV` project library there.
2. Select **New Project**, enter a valid Windows folder name of at most 25
   characters, and create the project.
3. Search or sort the project cards. Select **Refresh** to audit managed image
   locations and report unregistered JPEGs in every project.
4. Click a project card to enter its project-tools screen, or click its
   path to open the folder in Windows File Explorer.
5. Use the card's ellipsis menu to rename or permanently delete a project.
6. Use **Settings** to move the complete project library to another parent
   folder.

## Intake Use

1. Open a project and click the **Intake** tool card. The tool creates and reuses
   `intake\unsorted` and `intake\sorted` inside the project.
2. Drop one local folder onto the import area or use **Browse for Folder**. Review
   the recursive JPEG scan and confirm Import. Files are copied, flattened, and
   renamed to project-lifetime sequence names; originals remain unchanged.
3. Create direct class folders and explicitly assign classes to number keys 0-9.
4. Select **Start / Resume Sorting**. Classify with a mapped number key or button,
   use Skip to move an image behind the complete queue, and use multi-step Undo
   for classifications made in the active session.
5. Use **Review Master Dataset** for direct managed JPEG counts, unregistered-file warnings, and File Explorer links.

### Durable image identity

Every completed Intake import receives a new UUIDv4, a SHA-256 fingerprint of the
exact encoded JPEG bytes, and a project-lifetime name such as `IMG0000001.jpg`.
Both `.jpg` and `.jpeg` sources become `.jpg` copies without changing their bytes.
Identical-byte copies keep separate UUIDs; import does not check for duplicates.

Sorting, Undo, and class renames preserve identity. Sorted images remain tracked.
Use **Image Details** on the sorting toolbar to select/copy the UUID, encoded-byte
SHA-256, provenance, dimensions, and current location. Filename collisions during
Sort/Undo allocate another standard sequence and are disclosed.

Home **Refresh** audits managed paths in the background with progress and Cancel.
It reconnects unambiguous same-project moves, preserves ambiguous records, and
removes confirmed missing records only after a complete project scan. It does not
rehash files still at their expected paths. Manually added JPEGs remain
**unregistered** and are reported separately from managed totals.

Tracking manifests, validated backups, and class mappings live privately under
`%LOCALAPPDATA%/OutdoorVisionCV`, keyed by stable project ID. Interrupted
operations recover when Intake opens. Do not delete private records to clear an
error. **Rebuild Tracking Records** explicitly assigns new identities when records
cannot be recovered and discloses lost provenance/history.

Existing schema-v1 projects are preserved without automatic migration. Create a
new project and import copies through Intake to use durable identity. Unsupported
newer tracking versions are never overwritten by this version.

See the [image tracking integration guide](docs/IMAGE_TRACKING.md) for storage, recovery,
service APIs, and development verification. Manual bounding boxes are available in
Annotations. **Auto Annotate** adds optional local MegaDetector suggestions.
Run [the separate setup](gui/setup_auto_annotation.bat) once on Windows with
64-bit Python 3.10 and an NVIDIA CUDA GPU. See [setup and review](docs/ANNOTATIONS.md#auto-annotate).

## Master Dataset Use

1. Open a project and choose **Master Dataset**, or select **Review Master Dataset**
   from Intake. Both open the same managed dataset browser.
2. Click a class to browse tracked JPEGs in pages of 50, with up to five columns.
   Unregistered files, invalid images, and missing paths are reported separately.
3. Click a thumbnail to view it. Use Previous/Next or left/right arrow keys to
   browse the class; Back to Class restores the gallery page and position.
4. Use **Image Details** for stored identity/provenance and UUID/hash copy actions.
5. Use **Move to Class** for one image, or **Recycle Image** after its required
   warning/confirmation. Master Dataset has no app Undo or bulk actions.
6. Browser Refresh only reloads the view. Home Refresh remains the reconciliation
   boundary. Windows restoration of a recycled file does not restore its tracking
   identity; it will be unregistered.

See the [Master Dataset guide](docs/MASTER_DATASET.md) for navigation, recovery,
implementation details, and verification commands.

## Annotations Use

1. Open **Annotations** in Project Tools, or **Annotate** in a Master Dataset image viewer.
2. Choose a class-assigned managed image. Drag to draw boxes; use selected handles
   to resize, and **Select / Edit** to move. Relabel individual boxes or create a class.
3. Edits autosave. Use Undo/Redo, and explicitly **Mark Complete**, including reviewed
   zero-box images. Editing completed work returns it to In Progress.
4. Browse unfinished images with class filters and Previous/Next. The Home project
   bar shows the same completion counts, with unsorted images excluded and disclosed.
5. Use the backup status and explicit restore controls if annotation storage needs recovery.
   SQLite files are created and managed automatically; no database installation is needed.

See the [Annotations guide](docs/ANNOTATIONS.md) for controls, storage/recovery,
class and library changes, and verification. YOLO dataset creation is deferred.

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

## Legacy JPEG Sorter Use

1. Select the source folder containing `.jpg` or `.jpeg` files.
2. Give each class a name and assign its destination folder to a number key.
   Each folder may be assigned to only one key.
3. Select **Start**.
4. Press an assigned number key, or click its on-screen button, to move the
   displayed image into that destination. The number-key legend remains visible
   below the image as a reminder of every assigned class name.
5. Select **Undo last move** to restore only the most recently moved image to
   the source folder. The restored image is displayed again immediately.

The app processes files in alphabetical filename order. It never overwrites an
existing destination file: if a name is already taken, `_1`, `_2`, and so on is
added to the moved filename. Folder choices are saved locally in
`sorter_config.json` after Start is selected.

## Tests

From the repository root, run:

    python -m unittest discover -s gui -p "test_*.py" -v

For a project-local environment (used first by the desktop launcher when present):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r gui\requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s gui -p "test_*.py" -v
```

Run these commands from the repository root. The optional representative benchmark
is `.\.venv\Scripts\python.exe gui\benchmark_identity.py --images 10000`.
