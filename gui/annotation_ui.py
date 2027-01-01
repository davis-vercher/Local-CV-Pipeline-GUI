"""Project annotation galleries and a mouse-driven, asynchronously saved canvas editor."""
from dataclasses import replace
from datetime import datetime, timezone
import queue
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

from viewport import Viewport, bounded, edge_speed, hint
from annotation_geometry import (rectangle, move_rectangle, resize_rectangle,
                                 validate_rectangle, handle_points)
from annotation_models import AnnotationProgress, BoundingBox
from annotation_services import annotation_progress, open_editor, editor_classes, SaveQueue
from annotation_store import AnnotationStore
from image_details_ui import show_image_details
from image_models import utc_now_iso
from intake_services import create_class, validate_class_name
from master_dataset_services import load_dataset, PAGE_SIZE
from master_dataset_ui import MasterDatasetUI, BG, SURFACE, ALT, TEXT, MUTED, ACCENT, DANGER, FONT


FILTERS = ('All','Unfinished','Not Started','In Progress','Auto Annotated','No Detections','Complete')
COLORS = ('#8b7cf6','#62b685','#f1b96a','#61b8e8','#ed8bb3','#b4cd68')
STATE_NAMES = {'auto_annotated':'Auto Annotated','no_detections':'No Detections','not_started':'Not Started','in_progress':'In Progress','complete':'Complete','unavailable':'Unavailable'}


class AnnotationUI(MasterDatasetUI):
    gallery_state = 'annotation_gallery'

    def __init__(self, app, project, origin='tools', image_id=None):
        self.auto_dialog = None
        self.auto_selection = set()
        self.initial_image_id = image_id
        self.progress = AnnotationProgress()
        self.filter_name = 'All'
        self.unfiltered_class = None
        self.session = self.save_queue = self.document = None
        self.selected_id = None
        self.edit_generation = self.saved_generation = 0
        self.history = []
        self.history_index = 0
        self.gesture = None
        self.paused = False
        self.transition = None
        self.save_error_dialog = None
        self.backup_future = None
        self.backup_error = None
        self.last_backup = None
        self.checkpoint_deadline = time.monotonic()+300
        self.commits_since_backup = 0
        self.backup_start_count = 0
        self.mode_var = self.label_var = self.save_text = self.completion_text = self.backup_text = None
        super().__init__(app,project,origin)
        self.held = set()
        self.release_binding = self.root.bind('<KeyRelease>', self._release_key, add='+')
        self.edge_job = None

    def _screen(self, state, title, subtitle=''):
        return super()._screen(state.replace('master_dataset','annotation'),title,subtitle)

    def _pump(self):
        if not self.disposed:
            self._drain_saves()
            self._poll_backup()
            self._advance_transition()
        super()._pump()

    @property
    def worker_active(self):
        return super().worker_active or bool(self.save_queue and self.save_queue.busy) or self.backup_future is not None

    def _snapshot(self):
        return load_dataset(self.store,self.project.folder), annotation_progress(self.store,self.project.folder)

    def show_summary(self):
        if self.session:
            self._barrier(lambda: (self._close_session(),self.show_summary()))
            return
        shell = self._screen('annotation_loading','Annotations',self.project.name)
        ttk.Label(shell,text='Loading classes and annotation progress…').pack(pady=40)
        def done(result,error):
            if error:
                self._show_load_error(error)
                return
            self.snapshot,self.progress = result
            if self.initial_image_id:
                wanted,self.initial_image_id = self.initial_image_id,None
                for cls in self.snapshot.classes:
                    for index,entry in enumerate(cls.images):
                        if entry.image_id == wanted:
                            self.class_name,self.class_data,self.unfiltered_class = cls.name,cls,cls
                            self.image_index = index
                            self._show_image()
                            return
                self._show_load_error('This image is no longer a present class-assigned managed image.')
            else: self._render_summary()
        self._task(self._snapshot,done)

    def _summary_text(self):
        p = self.progress
        if not p.available: return f'Annotation progress unavailable: {p.error}'
        return (f'{p.complete} / {p.total} annotations complete — {p.percentage}%   •   '
                f'{p.in_progress} In Progress   •   {p.unavailable} unavailable\n'
                f'{p.unsorted} unsorted and {p.outside} outside-class managed images excluded')

    def _render_summary(self):
        shell = self._screen('annotation_summary','Annotations',self.project.name)
        row = ttk.Frame(shell)
        row.pack(fill='x',pady=(0,10))
        ttk.Button(row,text='Back to Master Dataset' if self.origin=='dataset' else 'Back to Project Tools',command=self._back_origin).pack(side='left')
        ttk.Button(row,text='Auto Annotate',command=lambda:self.auto_open(None)).pack(side='left',padx=8)
        ttk.Button(row,text='Refresh',command=self.show_summary).pack(side='right')
        ttk.Button(row,text='Open Intake',command=self._open_intake).pack(side='right',padx=6)
        ttk.Label(shell,text=self._summary_text(),wraplength=820,foreground=MUTED if self.progress.available else DANGER).pack(anchor='w',pady=8)
        self._backup_controls(shell)
        if self.snapshot.warnings or self.snapshot.unregistered or self.snapshot.invalid:
            ttk.Button(shell,text='Dataset warnings and unregistered files',command=lambda:self._show_findings('Dataset findings',
                       [*self.snapshot.warnings,*self.snapshot.unregistered,*self.snapshot.invalid])).pack(anchor='w',pady=6)
        _,body = self._scroll_area(shell)
        if not self.snapshot.classes:
            ttk.Label(body,text='No class folders. Import and assign images through Intake to begin.').pack(pady=35)
        for cls in self.snapshot.classes:
            states = [self.progress.states.get(e.image_id,'not_started') for e in cls.images]
            row = ttk.Frame(body,padding=10)
            row.pack(fill='x',pady=4)
            ttk.Button(row,text=cls.name,command=lambda name=cls.name:self.open_class(name)).pack(side='left')
            caption = (f'{len(cls.images)} present managed • {states.count("complete")} Complete • '
                       f'{states.count("auto_annotated")} Auto Annotated • {states.count("no_detections")} No Detections • '
                       f'{states.count("in_progress")} In Progress • {states.count("not_started")} Not Started')
            if not self.progress.available:
                caption = f'{len(cls.images)} present managed • annotation status unavailable'
            ttk.Label(row,text=caption,foreground=MUTED,wraplength=620).pack(side='left',padx=12)

    def auto_open(self,current):
        from auto_annotation_ui import BatchDialog
        if not self.auto_dialog:
            self.auto_dialog = BatchDialog(self,current)

    def _show_load_error(self,error):
        shell = self._screen('annotation_summary','Annotations',self.project.name)
        ttk.Label(shell,text=str(error),foreground=DANGER,wraplength=800).pack(anchor='w',pady=15)
        ttk.Button(shell,text='Back',command=self._back_origin).pack(anchor='w')
        ttk.Button(shell,text='Open Intake for recovery',command=self._open_intake).pack(anchor='w',pady=5)
        self._backup_controls(shell)

    def _reload_class(self,after=None):
        shell = self._screen('annotation_loading',self.class_name or 'Annotations')
        ttk.Label(shell,text='Loading class…').pack(pady=40)
        def done(result,error):
            if error: self._show_load_error(error); return
            self.snapshot,self.progress = result
            self.unfiltered_class = self.snapshot.get_class(self.class_name)
            if self.unfiltered_class is None:
                self._render_summary()
                return
            self.class_data = self.unfiltered_class
            if after: after()
            else: self.show_gallery(self.page,self.anchor)
        self._task(self._snapshot,done)

    def _matches(self,entry):
        if not self.progress.available: return True  # Unknown work must not be presented as Not Started.
        state = self.progress.states.get(entry.image_id,'not_started')
        if self.filter_name == 'All': return True
        if self.filter_name == 'Unfinished': return state != 'complete'
        return STATE_NAMES.get(state) == self.filter_name

    def show_gallery(self,page=0,anchor=None):
        if not self.progress.available: self.filter_name = 'All'
        if self.unfiltered_class:
            self.class_data = replace(self.unfiltered_class,images=tuple(e for e in self.unfiltered_class.images if self._matches(e)))
        super().show_gallery(page,anchor)
        if self.unfiltered_class and self.unfiltered_class.images and not self.class_data.images:
            for widget in self.gallery_body.winfo_children():
                if widget.winfo_class()=='TLabel':
                    widget.configure(text='No images match this filter. Choose All or another status.')
        # Reuse the existing bounded gallery; add annotation state to its captions.
        selected = tk.StringVar()
        def update_count():
            selected.set(f'{len(self.auto_selection)} selected')
        update_count()
        for entry,cell,_ in self.cells:
            cell.configure(height=205)
            flag = tk.BooleanVar(value=entry.image_id in self.auto_selection)
            def toggle(key=entry.image_id,var=flag):
                (self.auto_selection.add if var.get() else self.auto_selection.discard)(key)
                update_count()
            check = ttk.Checkbutton(cell,text='Select',variable=flag,command=toggle)
            check.pack(side='bottom')
            caption = cell.winfo_children()[-2]
            caption.lift()
            caption.configure(text=f'{entry.name}\n{STATE_NAMES.get(self.progress.states.get(entry.image_id,"not_started"))} • '
                                   f'{self.progress.box_counts.get(entry.image_id,0)} boxes')
            if not self.progress.available:
                caption.configure(text=f'{entry.name}\nAnnotation status unavailable')
        shell = self.gallery_canvas.master.master
        for row in shell.winfo_children():
            for widget in row.winfo_children():
                if widget.winfo_class()=='TButton' and widget.cget('text')=='Back to Master Dataset':
                    widget.configure(text='Back to Annotations')
        row = ttk.Frame(shell)
        row.pack(fill='x',before=self.gallery_canvas.master,pady=(4,5))
        ttk.Label(row,text='Show:').pack(side='left')
        combo = ttk.Combobox(row,values=FILTERS,state='readonly' if self.progress.available else 'disabled',width=16)
        combo.set(self.filter_name)
        combo.pack(side='left',padx=8)
        def changed(event):
            self.filter_name = combo.get()
            self.show_gallery(0)
        combo.bind('<<ComboboxSelected>>',changed)
        ttk.Button(row,text='Auto Annotate',command=lambda:self.auto_open(self.class_name)).pack(side='left')
        ttk.Label(row,textvariable=selected).pack(side='left',padx=5)
        def clear_selection():
            self.auto_selection.clear()
            self.show_gallery(self.page,self.anchor)
        ttk.Button(row,text='Clear Selection',command=clear_selection).pack(side='left',padx=4)
        ttk.Label(row,text=self._summary_text().split('\n')[0],foreground=MUTED,wraplength=320).pack(side='left')

    def _show_image(self):
        entry = self.current_entry
        shell = self._screen('annotation_loading',entry.name,'Validating JPEG bytes and loading annotations…')
        ttk.Button(shell,text='Back to Class',command=lambda:self._barrier(self._back_gallery_ready)).pack(anchor='w')
        ttk.Button(shell,text='Image Details',command=lambda:show_image_details(self.app,entry.image)).pack(anchor='w',pady=8)
        def done(session,error):
            if error:
                ttk.Label(shell,text=str(error),foreground=DANGER,wraplength=820).pack(anchor='w',pady=15)
                return
            self.session = session
            if session.backup_info.get('file'):
                self.last_backup = session.store.backup_folder/session.backup_info['file']
            self.backup_error = session.backup_info.get('error')
            self.document = self.durable_document = session.document
            self.save_queue = SaveQueue(session)
            self.edit_generation = self.saved_generation = 0
            self.history,self.history_index = [],0
            self.selected_id = None
            self._render_editor()
        self._task(lambda:open_editor(self.store,self.project.folder,entry,preview_size=None),done)

    def _render_editor(self):
        shell = self._screen('annotation_image',self.current_entry.name,
                             f'{self.class_name} • Image {self.image_index+1} of {len(self.class_data.images)}')
        nav = ttk.Frame(shell)
        nav.pack(fill='x',pady=(0,6))
        ttk.Button(nav,text='Back to Master Dataset' if self.origin=='dataset' else 'Back to Class',command=self._back_gallery).pack(side='left')
        action = ttk.Button(nav,text='Previous',command=lambda:self.navigate_image(-1))
        hint(action, 'Previous · Ctrl + L')
        action.pack(side='left',padx=5)
        action = ttk.Button(nav,text='Next',command=lambda:self.navigate_image(1))
        hint(action, 'Next · Ctrl + N')
        action.pack(side='left')
        ttk.Button(nav,text='Image Details',command=lambda:show_image_details(self.app,self.current_entry.image)).pack(side='right')
        modes = ttk.Frame(shell)
        modes.pack(fill='x',pady=4)
        self.mode_var = tk.StringVar(value='draw')
        ttk.Radiobutton(modes,text='Draw Box (D)',variable=self.mode_var,value='draw',command=self._mode_changed).pack(side='left')
        ttk.Radiobutton(modes,text='Select / Edit (V)',variable=self.mode_var,value='select',command=self._mode_changed).pack(side='left',padx=8)
        self.undo_button = ttk.Button(modes,text='Undo',command=self.undo)
        self.undo_button.pack(side='left',padx=4)
        self.redo_button = ttk.Button(modes,text='Redo',command=self.redo)
        self.redo_button.pack(side='left')
        ttk.Button(modes,text='Delete',command=self.delete_selected).pack(side='left',padx=4)
        completion = ttk.Frame(shell)
        completion.pack(fill='x',pady=4)
        self.complete_button = ttk.Button(completion,text='Mark Complete',command=self.mark_complete)
        self.complete_button.pack(side='left')
        action = ttk.Button(completion,text='Mark Complete & Next',command=lambda:self.mark_complete(True))
        hint(action, 'Mark Complete & Next · Ctrl + Enter')
        action.pack(side='left',padx=6)
        self.completion_text = tk.StringVar()
        ttk.Label(completion,textvariable=self.completion_text,foreground=MUTED).pack(side='left',padx=8)
        self.save_text = tk.StringVar(value='Saved' if self.document.revision else 'Not Started — no changes')
        status = ttk.Frame(shell)
        status.pack(fill='x',pady=4)
        ttk.Label(status,textvariable=self.save_text,wraplength=650).pack(side='left')
        ttk.Button(status,text='Retry Save',command=self.retry_save).pack(side='right')
        ttk.Button(status,text='Discard Unsaved Changes',command=self.discard_unsaved).pack(side='right',padx=5)
        ttk.Label(shell,text='Handles resize in either mode. Other drags draw or move according to mode. Escape cancels a drag or clears selection.',
                  foreground=MUTED,wraplength=840).pack(anchor='w',pady=3)
        backup_row = ttk.Frame(shell)
        backup_row.pack(fill='x')
        self.backup_text = tk.StringVar(value=self._backup_caption())
        ttk.Label(backup_row,textvariable=self.backup_text,foreground=MUTED,wraplength=680).pack(side='left')
        ttk.Button(backup_row,text='Retry Backup',command=lambda:self._request_backup(True)).pack(side='right')
        body = ttk.Frame(shell)
        body.pack(fill='both',expand=True)
        sidebar = ttk.Frame(body,width=210,padding=(8,0,0,0))
        sidebar.pack(side='right',fill='y')
        sidebar.pack_propagate(False)
        ttk.Label(sidebar,text='Bounding boxes',font=(FONT,11,'bold')).pack(anchor='w')
        list_frame = ttk.Frame(sidebar)
        list_frame.pack(fill='both',expand=True,pady=5)
        self.box_list = tk.Listbox(list_frame,bg=SURFACE,fg=TEXT,selectbackground=ACCENT,exportselection=False,activestyle='none',height=10)
        scrollbar = ttk.Scrollbar(list_frame,command=self.box_list.yview)
        self.box_list.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right',fill='y')
        self.box_list.pack(side='left',fill='both',expand=True)
        self.box_list.bind('<<ListboxSelect>>',self._list_selected)
        self.label_var = tk.StringVar()
        self.class_combo = ttk.Combobox(sidebar,textvariable=self.label_var,state='readonly',values=[c.name for c in self.session.classes])
        self.class_combo.pack(fill='x',pady=5)
        self.class_combo.bind('<<ComboboxSelected>>',self._relabel)
        ttk.Button(sidebar,text='Create Class…',command=self.create_class_dialog).pack(fill='x',pady=4)
        self.viewport = Viewport(body, self._draw_boxes, lambda: bool(self.gesture or self.paused))
        self.canvas = self.viewport.canvas
        self.canvas.bind('<Configure>', lambda e: self.cancel_gesture() if self.gesture else None, add='+')
        self.canvas.bind('<ButtonPress-1>',self.pointer_down)
        self.canvas.bind('<B1-Motion>',self.pointer_move)
        self.canvas.bind('<Motion>',self.pointer_move)
        self.canvas.bind('<ButtonRelease-1>',self.pointer_up)
        self.canvas.bind('<FocusOut>', lambda event: self.cancel_gesture(), add='+')
        self._class_names = dict(self.session.class_names)
        self._class_names.update({c.class_id:c.name for c in self.session.classes})
        available = {c.class_id for c in self.session.classes}
        for class_id in self._class_names.keys()-available:
            self._class_names[class_id] += ' (unavailable)'
        self._update_list()
        self.viewport.load(self.session.preview)

    @property
    def transform(self):
        return self.viewport.view

    def _draw_boxes(self,boxes=None):
        if not self.session or not self.transform: return
        self.canvas.delete('boxes')
        if boxes is None:
            boxes = (self.gesture or {}).get('result', self.document.boxes)
        for index,box in enumerate(boxes):
            x1,y1 = self.transform.canvas(box.coordinates[:2])
            x2,y2 = self.transform.canvas(box.coordinates[2:])
            if x2 < 0 or y2 < 0 or x1 > self.canvas.winfo_width() or y1 > self.canvas.winfo_height():
                continue
            color = COLORS[sum(box.class_id.encode())%len(COLORS)]
            ai = self.document.state != 'complete' and box.batch_id and not box.adjusted
            if ai: color = '#55b5ff'
            selected = box.shape_id == self.selected_id
            self.canvas.create_rectangle(x1,y1,x2,y2,outline='#ffffff' if selected else color,width=3 if selected else 2,dash=(6,3) if ai else (),tags='boxes')
            label = f'{index+1}: {self._class_names.get(box.class_id,"Unavailable class")}'
            if self.document.state != 'complete' and box.ai_label: label += '  '+box.ai_label
            self.canvas.create_text(max(1,min(self.canvas.winfo_width()-100,x1)),max(1,y1-17),text=label,
                                    fill=color,anchor='nw',tags='boxes',font=(FONT,9,'bold'))
            if selected:
                for point in handle_points(box.coordinates).values():
                    x,y = self.transform.canvas(point)
                    self.canvas.create_rectangle(x-3,y-3,x+3,y+3,fill='#ffffff',outline=color,tags='boxes')

    def _update_list(self):
        self.box_list.delete(0,'end')
        for index,box in enumerate(self.document.boxes):
            prefix = f'{box.ai_label} ' if self.document.state != 'complete' and box.ai_label else ''
            self.box_list.insert('end',f'{index+1}. {prefix}{self._class_names.get(box.class_id,"Unavailable class")}')
            if box.shape_id == self.selected_id:
                self.box_list.selection_set(index)
                self.box_list.see(index)
                self.label_var.set(self._class_names.get(box.class_id,'Unavailable class'))
        if not self.selected_box: self.label_var.set('Select a box')
        self.undo_button.configure(state='normal' if self.history_index else 'disabled')
        self.redo_button.configure(state='normal' if self.history_index < len(self.history) else 'disabled')
        state = self.document.state
        pending = self.edit_generation != self.saved_generation
        available = {c.class_id for c in self.session.classes}
        caption = ('Unavailable class references — relabel these boxes' if any(b.class_id not in available for b in self.document.boxes)
                   else STATE_NAMES[state])
        self.completion_text.set(caption+(' — unsaved changes' if pending else ''))
        self.complete_button.configure(text='Mark Complete' if self.document.boxes else 'Mark Complete (no objects)')

    @property
    def selected_box(self):
        return next((b for b in self.document.boxes if b.shape_id==self.selected_id),None) if self.document else None

    def _list_selected(self,event):
        selection = self.box_list.curselection()
        if selection and selection[0] < len(self.document.boxes):
            self.selected_id = self.document.boxes[selection[0]].shape_id
            self._update_list()
            self._draw_boxes()

    def _mode_changed(self):
        self.cancel_gesture()
        if hasattr(self,'canvas') and self.canvas.winfo_exists():
            self.canvas.configure(cursor='crosshair' if self.mode_var.get()=='draw' else 'arrow')

    def pointer_down(self,event):
        if self.viewport.pan or self.paused or not self.session or not self.transform: return
        point = self.transform.image((event.x,event.y))
        width,height = self.document.source.width,self.document.source.height
        if not (0 <= point[0] <= width and 0 <= point[1] <= height): return
        self.canvas.focus_set()
        selected = self.selected_box
        handle = self.transform.handle_at(selected.coordinates,(event.x,event.y)) if selected else None
        kind = 'resize' if handle else 'draw'
        if not handle and self.mode_var.get() == 'select':
            selected = next((b for b in reversed(self.document.boxes)
                             if b.coordinates[0] <= point[0] <= b.coordinates[2] and b.coordinates[1] <= point[1] <= b.coordinates[3]),None)
            self.selected_id = selected.shape_id if selected else None
            self._update_list()
            self._draw_boxes()
            if selected is None: return
            kind = 'move'
        self.gesture = dict(kind=kind,handle=handle,box=selected,start=point,boxes=self.document.boxes,point=point)
        self.canvas.grab_set()

    def pointer_move(self,event):
        if not self.session or not self.transform: return
        point = self.transform.image((event.x,event.y))
        if not self.gesture:
            box = self.selected_box
            handle = self.transform.handle_at(box.coordinates,(event.x,event.y)) if box else None
            cursor = ('sb_h_double_arrow' if handle in ('e','w') else 'sb_v_double_arrow' if handle in ('n','s') else 'sizing') if handle else ('crosshair' if self.mode_var.get()=='draw' else 'arrow')
            self.canvas.configure(cursor=cursor)
            return
        gesture = self.gesture
        gesture['point'] = point
        if gesture['kind'] == 'draw':
            self.edge_pointer = event
            self._schedule_edge()
        source = self.document.source
        if gesture['kind']=='draw':
            coords = rectangle(gesture['start'],point,source.width,source.height)
            box = BoundingBox.create(self.session.default_class.class_id,coords)
            boxes = (*gesture['boxes'],box)
        else:
            original = gesture['box']
            coords = (move_rectangle(original.coordinates,point[0]-gesture['start'][0],point[1]-gesture['start'][1],source.width,source.height)
                      if gesture['kind']=='move' else resize_rectangle(original.coordinates,gesture['handle'],point,source.width,source.height))
            box = replace(original,coordinates=coords)
            boxes = tuple(box if b.shape_id==original.shape_id else b for b in gesture['boxes'])
        gesture['result'] = boxes
        self._draw_boxes(boxes)

    def _stop_edge(self):
        if self.edge_job:
            self.root.after_cancel(self.edge_job)
            self.edge_job = None

    def _schedule_edge(self):
        v = self.viewport
        event = self.edge_pointer
        velocity = edge_speed(event.x, v.area[0]), edge_speed(event.y, v.area[1])
        if v.view == v.fit or not any(velocity):
            self._stop_edge()
        elif not self.edge_job:
            self.edge_start = time.monotonic()
            self.edge_job = self.root.after(16, self._edge_tick)

    def _edge_tick(self):
        self.edge_job = None
        if not self.gesture or self.gesture['kind'] != 'draw':
            return
        v = self.viewport
        event = self.edge_pointer
        dt = min(.1, time.monotonic() - self.edge_start)
        x, y = v.view.x, v.view.y
        dx = edge_speed(event.x, v.area[0]) * dt
        dy = edge_speed(event.y, v.area[1]) * dt
        target = bounded(v.size, v.area, v.view.scale, x+dx, y+dy, automatic=True)
        target = replace(target, x=target.x if dx*(target.x-x)>0 else x,
                         y=target.y if dy*(target.y-y)>0 else y)
        if target != v.view:
            v.change(target)
            self.pointer_move(event)

    def pointer_up(self,event):
        if not self.gesture: return
        self.pointer_move(event)
        self._stop_edge()
        gesture,self.gesture = self.gesture,None
        if self.canvas.grab_current() is self.canvas: self.canvas.grab_release()
        boxes = gesture.get('result',gesture['boxes'])
        try:
            for box in boxes: validate_rectangle(box.coordinates,self.document.source.width,self.document.source.height)
        except ValueError:
            self._draw_boxes()
            return
        if gesture['kind']=='draw' and boxes: self.selected_id = boxes[-1].shape_id
        self._change_boxes(boxes)

    def cancel_gesture(self):
        self._stop_edge()
        self.gesture = None
        if self.session and hasattr(self,'canvas') and self.canvas.winfo_exists():
            if self.canvas.grab_current() is self.canvas: self.canvas.grab_release()
            self._draw_boxes()

    def _change_boxes(self,boxes,history=True):
        if self.paused or tuple(boxes)==self.document.boxes: return
        if history:
            previous = {b.shape_id:b for b in self.document.boxes}
            boxes = tuple(replace(b,adjusted=True) if b.batch_id and b!=previous.get(b.shape_id)
                          else b for b in boxes)
            del self.history[self.history_index:]
            self.history.append((self.document.boxes,tuple(boxes)))
            self.history = self.history[-100:]
            self.history_index = len(self.history)
        self.document = replace(self.document,boxes=tuple(boxes),state='in_progress',completed_at=None,batch_id=None)
        self._queue_save()
        self._update_list()
        self._draw_boxes()

    def _queue_save(self):
        self.edit_generation += 1
        self.save_queue.submit(self.edit_generation,self.document)
        self.save_text.set('Saving…' if not self.save_queue.failure else 'Save failed — changes are not saved. Retry or discard.')

    def undo(self):
        if self.paused or not self.document or not self.history_index: return
        self.history_index -= 1
        self._change_boxes(self.history[self.history_index][0],history=False)

    def redo(self):
        if self.paused or not self.document or self.history_index>=len(self.history): return
        boxes = self.history[self.history_index][1]
        self.history_index += 1
        self._change_boxes(boxes,history=False)

    def delete_selected(self):
        if self.selected_box: self._change_boxes(tuple(b for b in self.document.boxes if b.shape_id!=self.selected_id))

    def _relabel(self,event=None):
        selected = self.selected_box
        cls = next((c for c in self.session.classes if c.name==self.label_var.get()),None)
        if selected and cls:
            self._change_boxes(tuple(replace(b,class_id=cls.class_id) if b.shape_id==selected.shape_id else b for b in self.document.boxes))

    def create_class_dialog(self):
        if not self.selected_box: return
        def ask():
            name = simpledialog.askstring('Create Class','New project class (maximum 25 characters):',parent=self.root)
            if name is None: return
            try: validate_class_name(name,self.project.folder/'intake/sorted')
            except ValueError as error:
                messagebox.showerror('Create Class',str(error),parent=self.root)
                return
            selected = self.selected_id
            self.paused = self.mutating = True
            session = self.session
            def work():
                create_class(self.project.folder/'intake/sorted',name,self.store)
                return editor_classes(session.store,self.project.folder)
            self._task(work,lambda result,error:self._created_class(name,selected,error,result))
        self._barrier(ask)

    def _created_class(self,name,selected,error,classes=None):
        self.paused = self.mutating = False
        if error:
            messagebox.showerror('Create Class',f'{error}\n\nIf the folder was created, it has been preserved. Open Intake for recovery.',parent=self.root)
            return
        self.session.classes = classes
        self._class_names.update({c.class_id:c.name for c in self.session.classes})
        self.class_combo.configure(values=[c.name for c in self.session.classes])
        cls = next(c for c in self.session.classes if c.name==name)
        self.selected_id = selected
        self._change_boxes(tuple(replace(b,class_id=cls.class_id) if b.shape_id==selected else b for b in self.document.boxes))

    def _drain_saves(self):
        if not self.save_queue: return
        while True:
            try: kind,generation,value = self.save_queue.events.get_nowait()
            except queue.Empty: break
            if kind=='saved':
                self.commits_since_backup += max(1,generation-self.saved_generation)
                self.saved_generation = generation
                self.durable_document = value
                self.document = replace(self.document,revision=value.revision)
                self.project.annotation_stats_available = False
                observed = time.monotonic_ns()
                self.project._scan_observed_token = observed
                self.project.annotation_revision = self.session.store_revision
                self.project.annotation_store_id,self.project.annotation_generation = self.session.token
                for project in self.app.state.projects:
                    if project.project_id==self.project.project_id:
                        project.annotation_stats_available = False
                        project._scan_observed_token = observed
                        project.annotation_revision = self.session.store_revision
                        project.annotation_store_id,project.annotation_generation = self.session.token
                self.progress.states[value.image_id] = value.state
                self.progress.box_counts[value.image_id] = len(value.boxes)
                if generation==self.edit_generation: self.save_text.set('Saved')
                self._update_list()
            else:
                self.save_text.set(f'Save failed — changes are not saved. {value}')
        if (not self.save_queue.busy and not self.save_queue.failure and self.saved_generation and
            (self.last_backup is None or self.commits_since_backup>=50 or
             (self.commits_since_backup and time.monotonic()>=self.checkpoint_deadline))):
            self._request_backup()

    def retry_save(self):
        if self.save_queue and self.save_queue.failure:
            self.save_text.set('Saving…')
            self.save_queue.retry()

    def discard_unsaved(self):
        if not self.save_queue or self.save_queue.busy: return
        if self.edit_generation==self.saved_generation: return
        self.save_queue.discard()
        self.document = self.durable_document
        self.edit_generation = self.saved_generation
        self.history,self.history_index = [],0
        self.save_text.set('Saved' if self.document.revision else 'Not Started — no changes')
        self._update_list()
        self._draw_boxes()

    def _barrier(self,callback,checkpoint=False):
        if self.transition: return
        self.cancel_gesture()
        self.paused = True
        self.transition = [callback,checkpoint,False]
        self._advance_transition()

    def _advance_transition(self):
        if not self.transition or self.disposed: return
        if self.save_queue and self.save_queue.failure:
            if self.save_error_dialog is None: self._save_failure_choices()
            return
        if self.save_queue and self.save_queue.busy: return
        if self.save_queue and self.edit_generation!=self.saved_generation: return
        callback,checkpoint,requested = self.transition
        if checkpoint and not requested:
            if self.backup_future is not None: return
            self.transition[2] = True
            self._request_backup(force=True)
        if checkpoint and self.backup_future is not None: return
        self.transition = None
        self.paused = False
        callback()

    def _save_failure_choices(self):
        dialog = self.save_error_dialog = tk.Toplevel(self.root)
        dialog.title('Unsaved annotations')
        dialog.transient(self.root)
        dialog.grab_set()
        ttk.Label(dialog,text='Changes could not be saved. Retry, discard unsaved changes, or stay on this image.',wraplength=440,padding=16).pack()
        row = ttk.Frame(dialog,padding=12)
        row.pack()
        def choose(action):
            self.save_error_dialog = None
            dialog.destroy()
            if action=='retry': self.retry_save()
            elif action=='discard': self.discard_unsaved()
            else:
                self.transition = None
                self.paused = False
        for label,action in (('Retry','retry'),('Discard Unsaved Changes','discard'),('Stay','stay')):
            ttk.Button(row,text=label,command=lambda a=action:choose(a)).pack(side='left',padx=4)
        dialog.protocol('WM_DELETE_WINDOW',lambda:choose('stay'))

    def mark_complete(self,advance=False):
        if not self.session: return
        def complete():
            self.document = replace(self.document,state='complete',completed_at=utc_now_iso(),batch_id=None)
            self._queue_save()
            self._update_list()
            self._draw_boxes()
            if advance: self._barrier(lambda:self._navigate_ready(1))
        self._barrier(complete)

    def navigate_image(self,step):
        if self.session: self._barrier(lambda:self._navigate_ready(step))

    def _navigate_ready(self,step):
        index = self.image_index+step
        while 0<=index<len(self.class_data.images):
            if self._matches(self.class_data.images[index]):
                self._close_session()
                self.image_index = index
                self.focus_id = self.current_entry.image_id
                self._show_image()
                return
            index += step
        if self.save_text: self.save_text.set('Saved — no next image remains in this class/filter.')

    def _back_gallery(self):
        if self.origin=='dataset': self._back_origin()
        else: self._barrier(self._back_gallery_ready)

    def _back_gallery_ready(self):
        page = self.image_index//PAGE_SIZE
        self.focus_id = self.current_entry.image_id
        self._close_session()
        self._reload_class(lambda:self.show_gallery(page,self.anchor))

    def _close_session(self):
        if self.gesture: self.cancel_gesture()
        if self.save_queue:
            self.save_queue.close()
            self.save_queue = None
        if self.session:
            self.session.preview.close()
            self.session = None
        self.document = None
        self.history = []

    def _back_origin(self):
        self._barrier(lambda:self.app._return_from_annotations(self.project),checkpoint=True)

    def _open_intake(self):
        def leave():
            self.app._dispose_annotations()
            if self.app.dataset_ui and self.app.dataset_ui.origin=='intake' and self.app.intake_ui:
                self.app._return_from_dataset(self.project)
            else: self.app._open_intake(self.project)
        self._barrier(leave,checkpoint=True)

    def request_exit(self,callback):
        if self.auto_dialog:
            self.auto_dialog.request_exit(callback)
            return
        self._barrier(lambda:(self.app._dispose_annotations(),callback()),checkpoint=True)

    def confirm_close(self):
        self._drain_saves()
        return not (self.transition or self.mutating or self.backup_future or
                    (self.save_queue and (self.save_queue.busy or self.save_queue.failure)))

    def _request_backup(self,force=False):
        if self.backup_future is not None: return
        store = AnnotationStore(self.store)
        try:
            if not store.exists(): return
        except Exception: return
        self.backup_future = self.pool.submit(store.checkpoint,force)
        self.backup_start_count = self.commits_since_backup
        self.checkpoint_deadline = time.monotonic()+300

    def _poll_backup(self):
        if not self.backup_future or not self.backup_future.done(): return
        future,self.backup_future = self.backup_future,None
        try:
            self.last_backup = future.result()
            self.backup_error = None
            self.commits_since_backup = max(0,self.commits_since_backup-self.backup_start_count)
        except Exception as error:
            self.backup_error = str(error)
            if self.transition and self.transition[1] and self.transition[2]:
                messagebox.showwarning('Annotation backup',f'Annotations saved; backup failed.\n{error}',parent=self.root)
        if self.backup_text:
            self.backup_text.set(self._backup_caption())

    def _backup_caption(self):
        if self.backup_error: return f'Annotations saved; backup failed: {self.backup_error}'
        if not self.last_backup: return 'Last annotation backup: none yet'
        try:
            stamp = datetime.strptime(self.last_backup.name[:12],'%y%m%d%H%M%S').replace(tzinfo=timezone.utc).astimezone()
            return f'Last annotation backup: {stamp:%b %d, %Y at %I:%M:%S %p}'
        except ValueError: return f'Last annotation backup: {self.last_backup.name}'

    def _backup_controls(self,shell):
        row = ttk.Frame(shell)
        row.pack(fill='x',pady=6)
        self.backup_text = tk.StringVar(value=self._backup_caption())
        ttk.Label(row,textvariable=self.backup_text,foreground=MUTED,wraplength=320).pack(side='left')
        ttk.Button(row,text='Retry Backup',command=lambda:self._request_backup(True)).pack(side='right')
        ttk.Button(row,text='Restore Annotation Backup',command=self.restore_dialog).pack(side='right',padx=5)
        store = AnnotationStore(self.store)
        def done(result,error):
            if error:
                self.backup_error = str(error)
            else:
                items,status = result
                if items: self.last_backup = items[0]['path']
                self.backup_error = status.get('error')
            self.backup_text.set(self._backup_caption())
        self._task(lambda:(store.backups(),store.backup_status()),done)

    def restore_dialog(self):
        store = AnnotationStore(self.store)
        def done(items,error):
            if error or not items:
                messagebox.showinfo('Restore annotations',str(error) if error else 'No validated annotation backups are available.',parent=self.root)
                return
            dialog = tk.Toplevel(self.root)
            dialog.title('Restore Annotation Backup')
            dialog.transient(self.root)
            dialog.grab_set()
            ttk.Label(dialog,text='Select a backup. Edits after its timestamp will not be restored.',padding=12).pack()
            listing = tk.Listbox(dialog,width=80,height=6,exportselection=False)
            listing.pack(padx=12,pady=8)
            for item in items: listing.insert('end',f'{item["time"]} — {item["documents"]} image documents')
            listing.selection_set(0)
            def confirm():
                selection = listing.curselection()
                if not selection: return
                backup = items[selection[0]]
                if not messagebox.askyesno('Restore annotations',f'Restore annotations from {backup["time"]}?\nEdits after this snapshot will not be restored. Current files will be preserved for diagnosis.',parent=dialog): return
                dialog.destroy()
                self.paused = self.mutating = True
                def restored(result,error):
                    self.paused = self.mutating = False
                    if error: self._show_load_error(error)
                    else:
                        self.project.annotation_stats_available = False
                        self.show_summary()
                self._task(lambda:store.restore(backup['path']),restored)
            row = ttk.Frame(dialog,padding=10)
            row.pack(fill='x')
            ttk.Button(row,text='Restore Selected Backup',command=confirm).pack(side='left')
            ttk.Button(row,text='Cancel',command=dialog.destroy).pack(side='right')
        self._task(store.backups,done)

    def _release_key(self, event):
        self.held.discard(event.keysym.lower())
        if event.keysym.startswith('Control'):
            self.held.clear()

    def _handle_key(self,event):
        if self.disposed or getattr(self.app,'annotation_ui',None) is not self or self.paused: return
        if self.root.grab_current() not in (None,self.root,getattr(self,'canvas',None)): return
        focus = self.root.focus_get()
        if focus is not None and focus.winfo_class() in {'Text','Entry','TEntry','TCombobox','Spinbox','TSpinbox'}: return
        if not self.session:
            if event.keysym=='Escape':
                if self.app.app_state==self.gallery_state: self.show_summary()
                else: self._back_origin()
                return 'break'
            return
        key = event.keysym.lower()
        if self.viewport.pan: return 'break'
        if key=='escape':
            if self.gesture: self.cancel_gesture()
            else:
                self.selected_id = None
                self._update_list()
                self._draw_boxes()
            return 'break'
        if self.gesture: return
        control = bool(event.state & 4)
        if control and key in ('return','kp_enter','n','l'):
            if self.app.app_state != 'annotation_image' or self.transition or self.mutating or event.state & 9:
                return
            if key not in self.held:
                self.held.add(key)
                if key in ('return','kp_enter'):
                    self.mark_complete(advance=True)
                else:
                    self.navigate_image(1 if key == 'n' else -1)
            return 'break'
        if control and key=='z': self.redo() if event.state & 1 else self.undo()
        elif control and key=='y': self.redo()
        elif key=='delete': self.delete_selected()
        elif key in ('d','v'):
            self.mode_var.set('draw' if key=='d' else 'select')
            self._mode_changed()
        elif key in ('left','right'): self.navigate_image(-1 if key=='left' else 1)
        else: return
        return 'break'

    def dispose(self):
        if self.disposed: return
        self._close_session()
        if self.backup_future and not self.backup_future.done():
            raise RuntimeError('Wait for the annotation checkpoint before disposal.')
        self.root.unbind('<KeyRelease>', self.release_binding)
        super().dispose()
        self.mode_var = self.label_var = self.save_text = self.completion_text = self.backup_text = None
