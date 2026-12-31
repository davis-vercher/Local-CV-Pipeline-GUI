"""Native Tk smoke flows using temporary data and a mocked Recycle Bin."""
import os
from pathlib import Path
import tempfile
import time
import unittest
import traceback
import gc
from unittest import mock
from concurrent.futures import wait

from app_models import AppState
from app_storage import StateStore
from test_dataset_support import make_dataset
from intake_services import ensure_intake_structure, copy_discovery, discover_source, classify_item


def widgets(parent):
    for widget in parent.winfo_children():
        yield widget
        yield from widgets(widget)


def buttons(parent):
    return {w.cget('text'): w for w in widgets(parent) if w.winfo_class() == 'TButton'}


@unittest.skipUnless(os.name == 'nt', 'Windows desktop GUI')
class MasterDatasetUITests(unittest.TestCase):
    def setUp(self):
        try:
            from tkinterdnd2 import TkinterDnD
        except ImportError:
            self.skipTest('tkinterdnd2 is not installed')
        from outdoor_vision_app import OutdoorVisionApp
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.project, self.tracking, self.jpeg = make_dataset(self.folder, 53)
        self.registry = StateStore(self.folder / 'app-data')
        self.registry.save(AppState(library_path=str(self.project.folder.parent), projects=[self.project]))
        self.root = TkinterDnD.Tk()
        self.root.withdraw()
        self.app = OutdoorVisionApp(self.root, self.registry)
        self.errors = []
        self.messages = []
        self.message_patches = [mock.patch(f'master_dataset_ui.messagebox.{name}', side_effect=lambda *args, **kwargs: self.messages.append(args))
                                for name in ('showerror', 'showwarning', 'showinfo')]
        for patch in self.message_patches: patch.start()
        self.root.report_callback_exception = lambda *args: self.errors.append(''.join(traceback.format_exception(*args)))
        self.app.show_project_tools(self.project)

    def tearDown(self):
        if not hasattr(self, 'root'): return
        browser = self.app.dataset_ui
        jobs = list(browser.jobs) if browser else []
        self.app._dispose_intake()
        wait(jobs, timeout=10)
        for job in self.root.tk.call('after', 'info'):
            self.root.after_cancel(job)
        self.root.report_callback_exception = lambda *args: None
        self.root.destroy()
        for patch in self.message_patches: patch.stop()
        self.temporary.cleanup()
        gc.collect()

    def settle(self, browser=None):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            self.root.update()
            busy = (browser and (browser.worker_active or browser.timers)) or self.app.stats_refresh_running or self.app.resize_job
            if not busy:
                time.sleep(.15)
                self.root.update()
                if not (browser and (browser.worker_active or browser.timers)) and not self.app.stats_refresh_running and not self.app.resize_job:
                    break
            time.sleep(.01)
        self.assertFalse(browser and browser.worker_active, 'Browser workers did not finish')
        self.assertFalse(self.errors, self.errors)
        self.assertFalse(self.messages, self.messages)

    def open_gallery(self):
        self.app._open_master_dataset(self.project)
        browser = self.app.dataset_ui
        self.settle(browser)
        self.assertEqual(self.app.app_state, 'master_dataset_summary')
        browser.open_class('Hog')
        self.settle(browser)
        return browser

    def test_tiles_gallery_cross_page_viewer_details_and_back(self):
        labels = [w.cget('text') for w in widgets(self.root) if w.winfo_class() == 'Label']
        self.assertIn('Intake', labels)
        self.assertIn('Master Dataset', labels)
        before = self.tracking.manifest_path.read_bytes()
        browser = self.open_gallery()
        self.assertEqual(len(browser.cells), 50)
        self.assertLessEqual(len(browser.photos), 50)
        self.assertLessEqual(len(browser.jobs), 2)
        self.assertIn('Next Page', buttons(self.root))
        browser.open_image(49)
        self.settle(browser)
        self.assertEqual(self.app.app_state, 'master_dataset_image')
        self.assertNotIn('Undo', buttons(self.root))
        browser.viewer.event_generate('<MouseWheel>', delta=120, x=200, y=120)
        self.root.update()
        self.assertGreater(browser.viewport.view.scale, browser.viewport.fit.scale)
        browser.navigate_image(1)
        self.settle(browser)
        self.assertEqual(browser.viewport.view, browser.viewport.fit)
        self.assertEqual(browser.image_index, 50)
        entry = browser.current_entry
        buttons(self.root)['Image Details'].invoke()
        dialog = self.root.grab_current()
        self.assertEqual(self.app.app_state, 'image_details')
        with mock.patch.object(dialog, 'clipboard_clear'), mock.patch.object(dialog, 'clipboard_append') as append:
            buttons(dialog)['Copy SHA-256'].invoke()
            append.assert_called_with(entry.image.sha256)
        browser._handle_key(mock.Mock(keysym='Right'))
        self.assertEqual(browser.image_index, 50)
        buttons(dialog)['Close'].invoke()
        self.assertEqual(self.app.app_state, 'master_dataset_image')
        browser._back_gallery()
        self.settle(browser)
        self.assertEqual((browser.page, len(browser.cells)), (1, 3))
        self.assertEqual(browser.focus_id, entry.image_id)
        self.assertEqual(before, self.tracking.manifest_path.read_bytes())
        browser._back_origin()
        self.assertEqual(self.app.app_state, 'project_tools')
        self.assertIsNone(self.app.dataset_ui)

    def test_intake_entry_returns_to_same_controller_preserving_valid_undo(self):
        self.app._open_intake(self.project)
        intake = self.app.intake_ui
        deadline = time.monotonic() + 15
        while intake.worker_active and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        source = self.folder / 'source'
        source.mkdir()
        (source / 'new.jpg').write_bytes(self.jpeg)
        copy_discovery(discover_source(source, intake.unsorted), intake.store, intake.manifest)
        record = classify_item(intake.store, intake.manifest, intake.unsorted, intake.sorted_folder, intake.manifest.items[0], 'Hog')
        intake.undo_history.append(record)
        intake.show_review()
        browser = self.app.dataset_ui
        self.settle(browser)
        self.assertEqual(browser.origin, 'intake')
        self.assertIs(self.app.intake_ui, intake)
        self.assertIsNone(intake.key_binding)
        browser._back_origin()
        while intake.worker_active and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.assertIs(self.app.intake_ui, intake)
        self.assertFalse(intake.disposed)
        self.assertEqual(intake.undo_history, [record])
        self.assertEqual(self.app.app_state, 'intake_landing')

    def test_move_dialog_and_recycle_warning_cancel_then_confirm(self):
        browser = self.open_gallery()
        browser.open_image(0)
        self.settle(browser)
        identity = browser.current_entry.image_id
        dialog = browser.move_dialog()
        buttons(dialog)['Move Image'].invoke()
        self.settle(browser)
        self.assertEqual(browser.class_data.direct_jpegs, 52)
        self.assertIn('/Deer/', self.tracking.load_manifest().by_id()[identity].current_relative_path)
        self.assertEqual(browser.image_index, 0)
        selected = browser.current_entry
        before = self.tracking.manifest_path.read_bytes()
        dialog = browser.recycle_dialog()
        labels = '\n'.join(w.cget('text') if w.winfo_class() == 'TLabel' else w.get('1.0', 'end')
                           for w in widgets(dialog) if w.winfo_class() in ('TLabel', 'Text'))
        self.assertIn(selected.name, labels)
        self.assertIn('no app Undo', labels)
        self.assertIn('unregistered', labels)
        buttons(dialog)['Cancel'].invoke()
        self.assertEqual(self.tracking.manifest_path.read_bytes(), before)
        dialog = browser.recycle_dialog()
        with mock.patch('send2trash.send2trash', side_effect=lambda path: Path(path).unlink()):
            buttons(dialog)['Recycle Image'].invoke()
            self.settle(browser)
        self.assertNotIn(selected.image_id, self.tracking.inspect_manifest().by_id())
        self.assertEqual(browser.class_data.direct_jpegs, 51)
        self.assertEqual(browser.image_index, 0)
        self.assertEqual(self.app.state.projects[0].total_images, 52)

    def test_disposed_page_results_cannot_rebuild_old_screen(self):
        browser = self.open_gallery()
        browser.show_gallery(1)
        jobs = list(browser.jobs)
        browser._to_tools()
        wait(jobs, timeout=5)
        self.root.update()
        self.assertTrue(browser.disposed)
        self.assertEqual(self.app.app_state, 'project_tools')
        self.assertEqual(len(browser.photos), 0)
        self.assertEqual(browser.cache.bytes, 0)
        self.assertIsNone(self.app.dataset_ui)

    def test_responsive_columns_and_scroll_anchor_at_real_window_sizes(self):
        # Map invisibly so Tk computes actual viewport geometry, including fonts
        # and scrollbars, without displaying a test window over the user's work.
        self.root.attributes('-alpha', 0)
        self.root.deiconify()
        self.root.geometry('1120x790')
        browser = self.open_gallery()
        self.settle(browser)
        self.assertEqual(browser.columns, 5)
        before_ids = [entry.image_id for entry, _, _ in browser.cells]
        browser.gallery_canvas.yview_moveto(.45)
        self.root.update()
        anchor = browser._gallery_anchor()
        index = next(i for i, entry in enumerate(browser.class_data.images) if entry.image_id == anchor[0])
        browser.open_image(index)
        self.settle(browser)
        browser._back_gallery()
        self.settle(browser)
        restored = browser._gallery_anchor()
        self.assertEqual(restored[0], anchor[0])
        self.assertAlmostEqual(restored[1], anchor[1], delta=5)
        # Repeated reflow exercises deferred Tk geometry, not just one lucky
        # resize ordering. The same content row/offset must remain anchored.
        for size, columns in [('920x720', 4), ('1120x790', 5)] * 4:
            self.root.geometry(size)
            self.settle(browser)
            self.assertEqual(browser.columns, columns)
            self.assertEqual([entry.image_id for entry, _, _ in browser.cells], before_ids)
            target = next(frame for entry, frame, _ in browser.cells if entry.image_id == anchor[0])
            self.assertAlmostEqual(browser.gallery_canvas.canvasy(0) - target.winfo_y(), anchor[1], delta=5)
        self.root.withdraw()
