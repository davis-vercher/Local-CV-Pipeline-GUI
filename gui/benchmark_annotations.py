"""Disposable annotation benchmark. Never opens or edits the user's library."""
import argparse
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import statistics
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import mock

from PIL import Image
from annotation_models import BoundingBox
from annotation_services import annotation_progress, open_editor
from app_models import AppState
from app_storage import StateStore
from image_copy import fingerprint
from master_dataset_services import load_dataset
from test_dataset_support import make_dataset


def percentile(values,fraction=.95):
    return sorted(values)[max(0,min(len(values)-1,int(len(values)*fraction+.999999)-1))]


def timed(function):
    start = time.perf_counter()
    value = function()
    return value,time.perf_counter()-start


def gui_measure(project,registry,image_id,samples,preview_seconds=0):
    import tkinter as tk
    from outdoor_vision_app import OutdoorVisionApp
    root = tk.Tk()
    root.withdraw()
    app = OutdoorVisionApp(root,registry)
    if preview_seconds:
        root.title('Outdoor Vision CV - Annotation Test Preview')
        root.geometry('920x720')
        print(f'Annotation test preview PID: {os.getpid()}',flush=True)
    errors = []
    root.report_callback_exception = lambda *args:errors.append(str(args[1]))
    app.show_project_tools(project)
    app._open_annotations(project,image_id)
    ui = app.annotation_ui
    root.deiconify()
    def settle():
        deadline = time.monotonic()+90
        while time.monotonic()<deadline:
            root.update()
            if ui.session and not ui.worker_active and not ui.timers: break
            time.sleep(.01)
        if not ui.session or ui.worker_active or errors: raise RuntimeError(f'GUI did not load/settle: {errors}')
    release = threading.Event()
    try:
        settle()
        ui.selected_id = None
        def event(point):
            x,y = ui.transform.canvas(point)
            return SimpleNamespace(x=x,y=y)
        original = ui.session.save
        def slow(doc):
            release.wait(30)
            return original(doc)
        with mock.patch.object(ui.session,'save',side_effect=slow):
            ui.pointer_down(event((3000,1000)))
            ui.pointer_up(event((3600,1800)))
            ui.selected_id = None
            ui.pointer_down(event((4100,2100)))
            timings = []
            for index in range(samples):
                start = time.perf_counter()
                ui.pointer_move(event((4600+index,2800)))
                root.update_idletasks()
                timings.append((time.perf_counter()-start)*1000)
            ui.pointer_up(event((4700,2800)))
            release.set()
            settle()
        measured = dict(samples=len(timings),pointer_overlay_p95_ms=percentile(timings),
                        pointer_overlay_median_ms=statistics.median(timings),
                        viewport=[ui.canvas.winfo_width(),ui.canvas.winfo_height()],
                        saved_boxes=len(ui.session.store.load_document(image_id).boxes),errors=errors)
        stop = time.monotonic()+preview_seconds
        while time.monotonic()<stop:
            try:
                if not root.winfo_exists(): break
            except tk.TclError: break
            root.update()
            time.sleep(.02)
        return measured
    finally:
        release.set()
        try: alive = bool(root.winfo_exists())
        except tk.TclError: alive = False
        if alive:
            if app.annotation_ui: settle()
            app._dispose_intake()
            for job in root.tk.call('after','info'): root.after_cancel(job)
            root.destroy()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--images',type=int,default=10000)
    parser.add_argument('--samples',type=int,default=60)
    parser.add_argument('--gui',action='store_true')
    parser.add_argument('--preview-seconds',type=int,default=0)
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='ov-ann-') as temporary:
        project,tracking,jpeg = make_dataset(Path(temporary),args.images)
        registry = StateStore(Path(temporary)/'app-data')
        registry.save(AppState(library_path=str(project.folder.parent),projects=[project]))
        state = tracking.load_manifest()
        first = state.images[0]
        path = project.folder/first.current_relative_path
        with Image.new('RGB',(6000,4000),(65,105,60)) as large: large.save(path,'JPEG',quality=92)
        first.sha256 = fingerprint(path)
        first.encoded_size_bytes = path.stat().st_size
        first.width,first.height = 6000,4000
        tracking.save_manifest(state)
        snapshot,summary_seconds = timed(lambda:load_dataset(tracking,project.folder))
        entry = next(e for cls in snapshot.classes for e in cls.images if e.image_id==first.image_id)
        session,editor_seconds = timed(lambda:open_editor(tracking,project.folder,entry))
        try:
            box = BoundingBox.create(session.default_class.class_id,(10,10,300,220))
            initial,first_save_seconds = timed(lambda:session.save(replace(session.document,boxes=(box,),state='in_progress')))
            samples = []
            # This assertion makes an accidental whole-manifest read in the save path visible.
            with mock.patch.object(tracking,'inspect_manifest',side_effect=AssertionError('Ordinary edit reloaded the manifest')):
                for index in range(args.samples):
                    changed = replace(box,coordinates=(10,10,301+index,220))
                    _,elapsed = timed(lambda:session.save(replace(session.document,boxes=(changed,))))
                    samples.append(elapsed*1000)
            _,progress_seconds = timed(lambda:annotation_progress(tracking,project.folder))
            _,checkpoint_seconds = timed(lambda:session.store.checkpoint(force=True))
            result = dict(timestamp= datetime.now(timezone.utc).isoformat(),platform=platform.platform(),
                          python=platform.python_version(),images=args.images,edit_samples=len(samples),
                          editor_source_dimensions=[6000,4000],other_image_dimensions=[120,80],
                          summary_seconds=summary_seconds,editor_load_seconds=editor_seconds,
                          first_save_seconds=first_save_seconds,edit_commit_p95_ms=percentile(samples),
                          edit_commit_median_ms=statistics.median(samples),progress_seconds=progress_seconds,
                          checkpoint_seconds=checkpoint_seconds,
                          notes='Disposable synthetic local fixtures. One 6000x4000 solid-color JPEG; other JPEGs are 120x80. Device storage type was not automatically identified.')
        finally: session.preview.close()
        if args.gui:
            result['gui'] = gui_measure(project,registry,first.image_id,args.samples,args.preview_seconds)
        if args.output:
            args.output.parent.mkdir(parents=True,exist_ok=True)
            args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(result,indent=2))


if __name__=='__main__': main()
