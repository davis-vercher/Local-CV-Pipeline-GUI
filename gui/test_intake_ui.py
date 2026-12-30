from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image

from app_models import AppState, ProjectRecord
from app_storage import StateStore
from intake_services import create_class, ensure_intake_structure, discover_source, copy_discovery


@unittest.skipUnless(os.name == "nt", "The production UI is Windows-only.")
class IntakeUISmokeTests(unittest.TestCase):
    def wait_for_worker(self, root, intake):
        deadline = time.monotonic() + 15
        while intake.worker_active and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        self.assertFalse(intake.worker_active, 'Worker did not finish')
        root.update_idletasks()

    def test_project_tools_landing_and_responsive_sorting_view_build(self) -> None:
        try:
            from tkinterdnd2 import TkinterDnD
        except ImportError:
            self.skipTest("tkinterdnd2 is not installed")

        from outdoor_vision_app import OutdoorVisionApp

        with tempfile.TemporaryDirectory() as temporary:
            root_path = Path(temporary)
            library = root_path / "outdoor_vision_CV"
            project_folder = library / "Smoke Project"
            project_folder.mkdir(parents=True)
            project = ProjectRecord(name="Smoke Project", path=str(project_folder))
            store = StateStore(root_path / "app-data")
            store.save(AppState(library_path=str(library), projects=[project]))

            root = TkinterDnD.Tk()
            root.withdraw()
            try:
                app = OutdoorVisionApp(root, store)
                app.show_project_tools(project)
                root.update_idletasks()
                self.assertEqual(app.app_state, "project_tools")

                app._open_intake(project)
                self.wait_for_worker(root, app.intake_ui)
                self.assertEqual(app.app_state, "intake_landing")
                self.assertIsNotNone(app.intake_ui)
                intake = app.intake_ui
                unsorted, sorted_folder = ensure_intake_structure(project_folder)
                create_class(sorted_folder, "Hog")
                source = root_path / 'source'
                source.mkdir()
                Image.new('RGB', (80, 50), (40, 80, 120)).save(source / 'sample.jpg', 'JPEG')
                result = copy_discovery(discover_source(source, unsorted), intake.store, intake.manifest)
                self.assertIsNone(result.systemic_error)
                intake.mappings = {"1": "Hog"}
                intake.store.save_mappings(intake.mappings)
                intake.start_sorting()
                deadline = time.monotonic() + 5
                while intake.worker_active and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.02)
                root.update_idletasks()
                self.assertEqual(app.app_state, "intake_sorting")
                self.assertIsNotNone(intake.current_image)
                self.assertIn("IMG0000001.jpg", intake.sort_filename.get())
                intake.viewport.buttons[1].invoke()
                root.update_idletasks()
                self.assertGreater(intake.viewport.view.scale, intake.viewport.fit.scale)
                intake.viewport.buttons[2].invoke()
                self.assertEqual(intake.viewport.view, intake.viewport.fit)
                identity = intake.current_item.image_id
                digest = intake.current_item.sha256
                intake._show_image_details()
                root.update_idletasks()
                self.assertEqual(app.app_state, 'image_details')
                dialog = root.grab_current()
                self.assertIsNotNone(dialog)
                def descendants(widget):
                    for child in widget.winfo_children():
                        yield child
                        yield from descendants(child)
                widgets = list(descendants(dialog))
                buttons = {w.cget('text'): w for w in widgets if w.winfo_class() == 'TButton'}
                with mock.patch.object(dialog, 'clipboard_clear'), mock.patch.object(dialog, 'clipboard_append') as append:
                    buttons['Copy UUID'].invoke()
                    append.assert_called_with(identity)
                    buttons['Copy SHA-256'].invoke()
                    append.assert_called_with(digest)
                with mock.patch.object(intake, '_classify') as classify:
                    intake._handle_sort_key(mock.Mock(char='1'))
                    classify.assert_not_called()
                buttons['Close'].invoke()
                self.assertEqual(app.app_state, 'intake_sorting')
                intake._classify('1')
                self.wait_for_worker(root, intake)
                self.assertEqual(app.app_state, 'intake_complete')
                self.assertEqual(intake.store.load_manifest().images[0].image_id, identity)
                intake._undo()
                self.wait_for_worker(root, intake)
                self.assertEqual(app.app_state, 'intake_sorting')
                self.assertEqual(intake.current_item.image_id, identity)

                first_controller = intake
                first_controller._leave_sorting()
                root.update_idletasks()
                self.assertTrue(first_controller.disposed)
                self.assertIsNone(first_controller.key_binding)
                self.assertEqual(app.app_state, "project_tools")

                app._open_intake(project)
                self.wait_for_worker(root, app.intake_ui)
                self.assertIsNot(app.intake_ui, first_controller)
                event = mock.Mock(char="1")
                with mock.patch.object(first_controller, "_classify") as stale_classify:
                    first_controller._handle_sort_key(event)
                stale_classify.assert_not_called()
                app._return_home()
                deadline = time.monotonic() + 15
                while (app.refresh_cancel is not None or app.stats_refresh_running) and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.01)
                app._refresh_statistics(audit=True, notify=False)
                while app.refresh_cancel is not None and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.01)
                self.assertIsNone(app.refresh_cancel)
                self.assertEqual(app.state.projects[0].total_images, 1)
            finally:
                app._dispose_intake()
                for job in root.tk.call('after', 'info'):
                    root.after_cancel(job)
                root.destroy()


if __name__ == "__main__":
    unittest.main()
