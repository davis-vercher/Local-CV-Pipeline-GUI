"""Mapped Tk canvas flows with disposable images and injected IO latency."""
from dataclasses import replace
import gc
import os
from pathlib import Path
import tempfile
import threading
import time
import traceback
import unittest
from unittest import mock
import tkinter as tk

from app_models import AppState
from app_storage import StateStore
from annotation_services import annotation_progress
from annotation_store import AnnotationStore
from test_dataset_support import make_dataset


def widgets(parent):
    for widget in parent.winfo_children():
        yield widget
        yield from widgets(widget)


@unittest.skipUnless(os.name=='nt','Windows desktop GUI')
class AnnotationUITests(unittest.TestCase):
    def setUp(self):
        from outdoor_vision_app import OutdoorVisionApp
        self.temporary = tempfile.TemporaryDirectory()
        self.project,self.tracking,self.jpeg = make_dataset(Path(self.temporary.name),53)
        self.registry = StateStore(Path(self.temporary.name)/'app-data')
        self.registry.save(AppState(library_path=str(self.project.folder.parent),projects=[self.project]))
        self.root = tk.Tk()
        self.root.withdraw()
        self.errors,self.messages = [],[]
        self.app = OutdoorVisionApp(self.root,self.registry)
        self.root.report_callback_exception = lambda *args:self.errors.append(''.join(traceback.format_exception(*args)))
        self.patches = [mock.patch(f'annotation_ui.messagebox.{name}',side_effect=lambda *args,**kwargs:self.messages.append(args))
                        for name in ('showerror','showwarning','showinfo')]
        for patch in self.patches: patch.start()
        self.app.show_project_tools(self.project)
        self.root.geometry('1120x790')
        self.root.deiconify()

    def tearDown(self):
        try: alive = bool(self.root.winfo_exists())
        except tk.TclError: alive = False
        controller = self.app.annotation_ui
        if controller and alive:
            if controller.save_queue and controller.save_queue.failure: controller.discard_unsaved()
            self.settle(controller,check_messages=False)
        if alive:
            self.app._dispose_intake()
            for job in self.root.tk.call('after','info'): self.root.after_cancel(job)
            self.root.destroy()
        for patch in self.patches: patch.stop()
        self.temporary.cleanup()
        gc.collect()

    def settle(self,controller=None,check_messages=True):
        deadline = time.monotonic()+20
        while time.monotonic()<deadline:
            self.root.update()
            busy = ((controller and (controller.worker_active or controller.timers or getattr(controller,'transition',None)))
                    or self.app.stats_refresh_running or self.app.resize_job or self.app.refresh_cancel is not None)
            if not busy:
                time.sleep(.08)
                self.root.update()
                if not (controller and (controller.worker_active or controller.timers or getattr(controller,'transition',None))): break
            time.sleep(.01)
        self.assertFalse(controller and controller.worker_active,'Workers did not settle')
        self.assertFalse(self.errors,self.errors)
        if check_messages: self.assertFalse(self.messages,self.messages)

    def editor(self,index=0):
        self.app._open_annotations(self.project)
        ui = self.app.annotation_ui
        self.settle(ui)
        ui.open_class('Hog')
        self.settle(ui)
        ui.open_image(index)
        self.settle(ui)
        self.assertIsNotNone(ui.session)
        return ui

    def event(self,ui,point):
        x,y = ui.transform.canvas(point)
        return mock.Mock(x=x,y=y)

    def draw(self,ui,start=(5,6),end=(40,35)):
        ui.pointer_down(self.event(ui,start))
        ui.pointer_move(self.event(ui,end))
        ui.pointer_up(self.event(ui,end))

    def test_batch_selection_review_and_completion(self):
        self.app._open_annotations(self.project)
        ui = self.app.annotation_ui
        self.settle(ui)
        ui.open_class('Hog')
        self.settle(ui)
        check = next(w for w in ui.cells[0][1].winfo_children() if w.winfo_class()=='TCheckbutton')
        check.invoke()
        ui.show_gallery(1)
        self.settle(ui)
        self.assertEqual(len(ui.auto_selection),1)
        with mock.patch('auto_annotation_ui.Worker') as factory, mock.patch('tkinter.messagebox.askyesno',return_value=True):
            worker = factory.return_value
            worker.device = 'Test GPU'
            worker.detect.return_value = dict(dimensions=[120,80,1,120,80],detections=[['animal',.9,.2,.2,.5,.5]])
            ui.auto_open('Hog')
            self.settle(ui)
            dialog = ui.auto_dialog
            spin = next(w for w in widgets(dialog.win) if w.winfo_class()=='TSpinbox')
            style = tk.ttk.Style(self.root)
            for option in ('fieldbackground','foreground','insertcolor'):
                self.assertEqual(style.lookup(spin.cget('style'),option),style.lookup('TEntry',option))
            dialog.animals.set(False)
            dialog.update()
            self.assertTrue(dialog.start.instate(['disabled']))
            self.assertIn('detection category',dialog.start_hint.cget('text'))
            dialog.animals.set(True)
            dialog.percent.set('101')
            self.assertTrue(dialog.start.instate(['disabled']))
            self.assertIn('1 to 100',dialog.start_hint.cget('text'))
            dialog.percent.set('20')
            dialog.scope.set('Selected classes')
            dialog.update()
            self.assertIn('at least one class',dialog.start_hint.cget('text'))
            dialog.scope.set('Entire project')
            dialog.mode.set('Untouched AI results only')
            dialog.update()
            self.assertIn('No eligible images',dialog.start_hint.cget('text'))
            dialog.mode.set('Not Started')
            dialog.scope.set('Selected images')
            dialog.update()
            self.assertEqual(dialog.start_hint.cget('text'),'')
            self.assertEqual(len(dialog.items),1)
            dialog.start.invoke()
            self.settle(ui)
            self.assertEqual(worker.detect.call_count,1)
            dialog.dismiss('Hog','Auto Annotated')
            self.settle(ui)
        self.assertEqual(len(ui.class_data.images),1)
        ui.open_image(0)
        self.settle(ui)
        self.assertIn('AI 90.0%',ui.box_list.get(0))
        box, = ui.document.boxes
        rect,label = ui.canvas.find_withtag('boxes')
        self.assertTrue(ui.canvas.itemcget(rect,'dash'))
        self.assertEqual(ui.canvas.itemcget(label,'fill'),'#55b5ff')
        ui.mark_complete()
        self.settle(ui)
        self.assertEqual(ui.document.state,'complete')
        self.assertEqual(ui.document.boxes,(box,))
        rect,label = ui.canvas.find_withtag('boxes')
        name = ui._class_names[box.class_id]
        self.assertEqual(ui.box_list.get(0),f'1. {name}')
        self.assertEqual(ui.canvas.itemcget(label,'text'),f'1: {name}')
        self.assertFalse(ui.canvas.itemcget(rect,'dash'))
        from annotation_ui import COLORS
        color = COLORS[sum(box.class_id.encode())%len(COLORS)]
        self.assertEqual(ui.canvas.itemcget(rect,'outline'),color)
        self.assertEqual(ui.canvas.itemcget(label,'fill'),color)
        self.assertEqual(annotation_progress(ui.store,self.project.folder).complete,1)
        ui._change_boxes([replace(box,adjusted=True)])
        self.assertIn('AI original',ui.box_list.get(0))
        ui.mark_complete(advance=True)
        self.settle(ui)
        self.assertEqual(ui.box_list.get(0),f'1. {name}')
        ui._close_session()
        ui._show_image()
        self.settle(ui)
        self.assertEqual(ui.document.boxes,(replace(box,adjusted=True),))
        self.assertEqual(ui.box_list.get(0),f'1. {name}')
        ui.selected_id = box.shape_id
        ui._draw_boxes()
        rect,label,*handles = ui.canvas.find_withtag('boxes')
        self.assertTrue(handles)
        self.assertEqual(ui.canvas.itemcget(rect,'outline'),'#ffffff')
        self.assertEqual(ui.canvas.itemcget(label,'text'),f'1: {name}')

    def test_draw_resize_move_delete_history_completion_and_home_bar(self):
        ui = self.editor()
        self.draw(ui)
        self.settle(ui)
        self.assertEqual(len(ui.document.boxes),1)
        shape_id = ui.document.boxes[0].shape_id
        self.assertEqual(ui.document.state,'in_progress')
        # Handle resizing works while Draw mode remains selected.
        ui.pointer_down(self.event(ui,(40,20.5)))
        ui.pointer_up(self.event(ui,(55,20.5)))
        self.settle(ui)
        self.assertAlmostEqual(ui.document.boxes[0].coordinates[2],55)
        ui.mode_var.set('select')
        ui.pointer_down(self.event(ui,(25,20)))
        ui.pointer_up(self.event(ui,(30,25)))
        self.settle(ui)
        self.assertAlmostEqual(ui.document.boxes[0].coordinates[0],10)
        ui.delete_selected()
        self.settle(ui)
        self.assertEqual(ui.document.boxes,())
        ui.undo()
        self.settle(ui)
        self.assertEqual(ui.document.boxes[0].shape_id,shape_id)
        ui.mark_complete()
        self.settle(ui)
        self.assertEqual(annotation_progress(self.tracking,self.project.folder).complete,1)
        ui.delete_selected()
        self.settle(ui)
        self.assertEqual(annotation_progress(self.tracking,self.project.folder).complete,0)
        ui.mark_complete()
        self.settle(ui)
        self.app._return_home()
        deadline = time.monotonic()+20
        while self.app.annotation_ui and time.monotonic()<deadline:
            self.root.update(); time.sleep(.01)
        self.settle()
        labels = [w.cget('text') for w in widgets(self.root) if w.winfo_class()=='Label']
        self.assertTrue(any('1 / 53 annotations complete' in text for text in labels),labels)

    def test_draw_remains_usable_while_save_is_delayed_and_latest_is_saved(self):
        ui = self.editor()
        self.draw(ui)
        self.settle(ui)
        entered,release = threading.Event(),threading.Event()
        original = ui.session.save
        def slow(doc):
            entered.set()
            release.wait(5)
            return original(doc)
        try:
            with mock.patch.object(ui.session,'save',side_effect=slow):
                ui.selected_id = None
                self.draw(ui,(60,10),(80,40))
                self.assertTrue(entered.wait(3))
                ui.selected_id = None
                self.draw(ui,(85,10),(110,50))
                self.assertEqual(len(ui.document.boxes),3)
                self.assertFalse(ui.paused)
                self.assertIsNotNone(ui.save_queue.pending)
                release.set()
                self.settle(ui)
            self.assertEqual(len(ui.session.store.load_document(ui.document.image_id).boxes),3)
        finally: release.set()

    def test_master_dataset_entry_restores_same_browser_and_image(self):
        self.app._open_master_dataset(self.project)
        browser = self.app.dataset_ui
        self.settle(browser)
        browser.open_class('Hog')
        self.settle(browser)
        browser.open_image(50)
        self.settle(browser)
        wanted = browser.current_entry.image_id
        self.app._open_annotations(self.project,wanted,origin='dataset')
        ui = self.app.annotation_ui
        self.settle(ui)
        self.assertEqual(ui.current_entry.image_id,wanted)
        self.draw(ui)
        self.settle(ui)
        ui._back_origin()
        deadline = time.monotonic()+20
        while self.app.annotation_ui and time.monotonic()<deadline:
            self.root.update(); time.sleep(.01)
        self.settle(browser)
        self.assertIs(self.app.dataset_ui,browser)
        self.assertEqual(browser.current_entry.image_id,wanted)
        self.assertEqual(self.app.app_state,'master_dataset_image')

    def test_unfinished_filter_completion_next_crosses_gallery_page(self):
        ui = self.editor(49)
        ui.filter_name = 'Unfinished'
        ui._handle_key(mock.Mock(keysym='Return', state=4))
        self.settle(ui)
        self.assertEqual(ui.image_index,50)
        ui._back_gallery()
        self.settle(ui)
        self.assertEqual(len(ui.class_data.images),52)
        self.assertEqual(ui.page,1)

    def test_create_class_relabel_and_undo_leave_class_folder(self):
        ui = self.editor()
        self.draw(ui)
        self.settle(ui)
        original = ui.document.boxes[0].class_id
        with mock.patch('annotation_ui.simpledialog.askstring',return_value='Person'):
            ui.create_class_dialog()
            self.settle(ui)
        self.assertEqual(ui._class_names[ui.document.boxes[0].class_id],'Person')
        self.assertTrue((self.project.folder/'intake/sorted/Person').is_dir())
        self.assertEqual(ui.session.default_class.name,'Hog')
        ui.undo()
        self.settle(ui)
        self.assertEqual(ui.document.boxes[0].class_id,original)
        self.assertTrue((self.project.folder/'intake/sorted/Person').is_dir())

    def test_save_failure_keeps_latest_visible_edit_and_discard_restores_durable_state(self):
        ui = self.editor()
        self.draw(ui)
        self.settle(ui)
        original = ui.document.boxes
        with mock.patch.object(ui.session,'save',side_effect=OSError('simulated disk failure')):
            ui.selected_id = None
            self.draw(ui,(60,10),(90,50))
            self.settle(ui)
            self.assertIsNotNone(ui.save_queue.failure)
            self.assertEqual(len(ui.document.boxes),2)
            ui._barrier(lambda:None)
            self.root.update()
            dialog = ui.save_error_dialog
            self.assertIsNotNone(dialog)
            stay = next(w for w in widgets(dialog) if w.winfo_class()=='TButton' and w.cget('text')=='Stay')
            stay.invoke()
            self.assertFalse(ui.paused)
            ui.discard_unsaved()
            self.assertEqual(ui.document.boxes,original)
        self.assertEqual(ui.session.store.load_document(ui.document.image_id).boxes,original)

    def test_app_close_waits_for_pending_save_and_checkpoint(self):
        ui = self.editor()
        image_id = ui.document.image_id
        entered,release = threading.Event(),threading.Event()
        original = ui.session.save
        def slow(doc):
            entered.set()
            release.wait(5)
            return original(doc)
        try:
            with mock.patch.object(ui.session,'save',side_effect=slow):
                self.draw(ui)
                self.assertTrue(entered.wait(3))
                self.app._close()
                self.assertIs(self.app.annotation_ui,ui)
                self.assertTrue(self.root.winfo_exists())
                release.set()
                deadline = time.monotonic()+15
                while self.app.annotation_ui and time.monotonic()<deadline:
                    self.root.update()
                    time.sleep(.01)
            self.assertIsNone(self.app.annotation_ui)
            store = AnnotationStore(self.tracking)
            self.assertEqual(len(store.load_document(image_id).boxes),1)
            self.assertTrue(store.backups())
            self.assertFalse(self.errors,self.errors)
        finally: release.set()

    def test_missing_storage_gallery_shows_unknown_instead_of_reset_progress(self):
        ui = self.editor()
        self.draw(ui)
        self.settle(ui)
        ui._back_gallery()
        self.settle(ui)
        store = AnnotationStore(self.tracking)
        store.path.unlink()
        ui._reload_class()
        self.settle(ui)
        self.assertFalse(ui.progress.available)
        captions = [cell.winfo_children()[-1].cget('text') for _,cell,_ in ui.cells]
        self.assertTrue(all('Annotation status unavailable' in caption for caption in captions))
        self.assertFalse(store.path.exists())


    def test_zoom_and_workflow_shortcuts(self):
        ui = self.editor()
        self.root.geometry('920x720')
        self.root.update()
        self.assertGreater(ui.canvas.winfo_height(), 80)
        ui.viewport.zoom(100)
        self.root.update()
        self.assertEqual(ui.transform.scale, 4)
        self.draw(ui)
        self.settle(ui)
        coords = ui.document.boxes[0].coordinates
        ui.viewport.reset()
        self.root.update()
        self.assertEqual(ui.document.boxes[0].coordinates, coords)
        self.assertEqual(len(ui.history), 1)
        def key(name):
            ui._handle_key(mock.Mock(keysym=name, state=4))
            self.settle(ui)
        key('Return')
        self.assertEqual(ui.image_index, 1)
        key('Return')
        self.assertEqual(ui.image_index, 1)
        ui._release_key(mock.Mock(keysym='Return'))
        key('l')
        self.assertEqual(ui.image_index, 0)
        self.assertEqual(ui.document.state, 'complete')
        self.assertEqual(ui.document.boxes[0].coordinates, coords)
        key('n')
        self.assertEqual(ui.image_index, 1)
        self.assertEqual(ui.transform, ui.viewport.fit)

    def test_auto_pan_cancel_and_commit(self):
        from PIL import Image
        from image_copy import fingerprint

        manifest = self.tracking.load_manifest()
        first = manifest.images[0]
        path = self.project.folder / first.current_relative_path
        with Image.new('RGB', (6000, 4000), 'white') as large:
            large.paste('black', (3000, 2000, 3005, 2005))
            large.save(path, quality=98)
        first.sha256 = fingerprint(path)
        first.encoded_size_bytes = path.stat().st_size
        first.width, first.height = 6000, 4000
        self.tracking.save_manifest(manifest)
        ui = self.editor()
        v = ui.viewport
        self.assertEqual(v.size, (6000, 4000))
        v.buttons[3].invoke()
        self.root.update()
        self.assertEqual(v.view.scale, 1)
        v.zoom(4)
        self.root.update()
        self.assertEqual(v.view.scale, 4)
        origin = v.view.image((40, 40))
        ui.pointer_down(self.event(ui, origin))
        edge = mock.Mock(x=v.area[0]-1, y=v.area[1]-1)
        ui.pointer_move(edge)
        self.assertIsNotNone(ui.edge_job)
        ui.cancel_gesture()
        self.assertIsNone(ui.edge_job)
        self.assertFalse(ui.document.boxes)
        ui.pointer_down(self.event(ui, origin))
        before = v.view
        ui.pointer_move(edge)
        time.sleep(.04)
        self.root.update()
        self.assertLess(v.view.x, before.x)
        self.assertLess(v.view.y, before.y)
        ui.pointer_up(edge)
        self.settle(ui)
        self.assertIsNone(ui.edge_job)
        self.assertEqual(len(ui.history), 1)
        self.assertEqual(ui.document.boxes[0].coordinates[:2], origin)


if __name__=='__main__': unittest.main()
