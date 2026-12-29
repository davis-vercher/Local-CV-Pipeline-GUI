"""Shared Master Dataset summary, bounded paged gallery, and image management."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import os
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from PIL import Image, ImageTk
from image_store import ImageStore
from image_paths import safe_path
from image_details_ui import show_image_details
from master_dataset_services import (
    PAGE_SIZE, load_dataset, page_values, column_count, preview_key, decode_preview,
    PreviewCache, observation, move_dataset_image, recycle_dataset_image,
)

BG, SURFACE, ALT = '#17181b', '#202226', '#292c31'
TEXT, MUTED, ACCENT, DANGER = '#f1f3f5', '#a1a7b0', '#8b7cf6', '#df6262'
FONT = 'Segoe UI'


def release_result(value):
    if isinstance(value, Image.Image):
        value.close()
    elif isinstance(value, (tuple, list)):
        for item in value:
            release_result(item)
    elif hasattr(value, 'preview') and isinstance(value.preview, Image.Image):
        value.preview.close()


class MasterDatasetUI:
    gallery_state = 'master_dataset_gallery'
    def __init__(self, app, project, origin='tools'):
        self.app, self.root, self.project, self.origin = app, app.root, project, origin
        self.store = ImageStore(project.project_id, app.store.app_data_dir)
        self.disposed = False
        self.mutating = False
        self.generation = 0
        self.snapshot = None
        self.class_name = None
        self.class_data = None
        self.page = 0
        self.image_index = 0
        self.focus_id = None
        self.anchor = None
        self.viewer_moved = False
        self.photos = {}
        self.cache = PreviewCache()
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='dataset-preview')
        self.pending = deque()
        self.jobs = {}
        self.timers = set()
        self.cancel = threading.Event()
        self.wheel_tag = f'DatasetWheel{id(self)}'
        self.wheel_binding = None
        self.resize_job = None
        self.poll_job = self.root.after(30, self._pump)
        self.key_binding = self.root.bind('<KeyPress>', self._handle_key, add='+')
        self.show_summary()

    @property
    def worker_active(self):
        return bool(self.pending or self.jobs)

    def _later(self, delay, callback):
        if self.disposed:
            return None
        generation = self.generation
        def run():
            self.timers.discard(job)
            if not self.disposed and self.generation == generation:
                callback()
        job = self.root.after(delay, run)
        self.timers.add(job)
        return job

    def _task(self, work, done):
        self.pending.append((self.generation, work, done))

    def _pump(self):
        self.poll_job = None
        if self.disposed:
            return
        for future in list(self.jobs):
            if not future.done():
                continue
            generation, done = self.jobs.pop(future)
            if future.cancelled():
                continue
            try:
                result, error = future.result(), None
            except Exception as exc:
                result, error = None, exc
            if generation == self.generation:
                done(result, error)
            else:
                release_result(result)
            if self.disposed:
                return
        # A mutation waits for both old image readers to close before moving files.
        old_readers = self.mutating and any(g != self.generation for g, _ in self.jobs.values())
        while self.pending and len(self.jobs) < 2 and not old_readers:
            generation, work, done = self.pending.popleft()
            if generation == self.generation:
                self.jobs[self.pool.submit(work)] = generation, done
        self.poll_job = self.root.after(30, self._pump)

    def _clear(self):
        self.generation += 1
        self.cancel.set()
        self.cancel = threading.Event()
        self.pending.clear()
        for future in self.jobs:
            future.cancel()
        for job in self.timers:
            self.root.after_cancel(job)
        self.timers.clear()
        self.resize_job = None
        self._unbind_wheel()
        self.photos.clear()
        self.app._clear_root()

    def _screen(self, state, title, subtitle=''):
        self._clear()
        self.app.app_state = state
        shell = ttk.Frame(self.root, padding=(28, 20, 28, 18))
        shell.pack(fill='both', expand=True)
        ttk.Label(shell, text=title, font=(FONT, 22, 'bold')).pack(anchor='w')
        if subtitle:
            ttk.Label(shell, text=subtitle, foreground=MUTED, wraplength=840).pack(anchor='w', pady=(3, 12))
        return shell

    def confirm_close(self):
        if self.mutating:
            messagebox.showinfo('Outdoor Vision CV', 'Please wait for the image operation to finish.', parent=self.root)
            return False
        return True

    def _unbind_wheel(self):
        self.root.unbind_class(self.wheel_tag, '<MouseWheel>')
        if self.wheel_binding:
            self.root.deletecommand(self.wheel_binding)
            self.wheel_binding = None

    def dispose(self):
        if self.disposed:
            return
        self.disposed = True
        self.generation += 1
        self.cancel.set()
        if self.poll_job:
            self.root.after_cancel(self.poll_job)
        for job in self.timers:
            self.root.after_cancel(job)
        self.timers.clear()
        if self.key_binding:
            self.root.unbind('<KeyPress>', self.key_binding)
        self._unbind_wheel()
        self.pending.clear()
        for future in self.jobs:
            if not future.cancel():
                def cleanup(completed):
                    if not completed.cancelled():
                        try:
                            release_result(completed.result())
                        except Exception:
                            pass
                future.add_done_callback(cleanup)
        self.jobs.clear()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.cache.clear()
        self.photos.clear()
        if hasattr(self, 'status'):
            self.status = None  # Release Tk variables on the UI thread.

    def _to_tools(self):
        if not self.confirm_close():
            return
        intake = self.app.intake_ui
        if intake and intake.undo_history and not messagebox.askyesno(
                'Outdoor Vision CV', 'Leaving Intake clears its active Undo history. Continue to Project Tools?', parent=self.root):
            return
        self.app.show_project_tools(self.project)

    def _back_origin(self):
        if self.confirm_close():
            self.app._return_from_dataset(self.project)

    def _open_intake(self):
        if self.confirm_close():
            if self.origin == 'intake' and self.app.intake_ui:
                self.app._return_from_dataset(self.project)
            else:
                self.app._open_intake(self.project)

    def _open_folder(self, relative):
        try:
            path = safe_path(self.project.folder, relative)
            if not path.is_dir():
                raise FileNotFoundError(str(path))
            os.startfile(str(path))
        except Exception as error:
            messagebox.showerror('Outdoor Vision CV', f'Could not open the folder:\n{error}', parent=self.root)

    def _show_findings(self, title, lines):
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.geometry('760x510')
        dialog.minsize(520, 340)
        dialog.transient(self.root)
        dialog.grab_set()
        text = tk.Text(dialog, wrap='word', bg=ALT, fg=TEXT, padx=14, pady=14)
        bar = ttk.Scrollbar(dialog, command=text.yview)
        text.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        text.pack(fill='both', expand=True)
        text.insert('1.0', '\n'.join(lines))
        text.configure(state='disabled')
        ttk.Button(dialog, text='Close', command=dialog.destroy).pack(pady=12)
        dialog.bind('<Escape>', lambda event: dialog.destroy())

    def _scroll_area(self, shell):
        outer = ttk.Frame(shell)
        outer.pack(fill='both', expand=True, pady=(10, 0))
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0)
        def scroll(*args):
            canvas.yview(*args)
            if self.app.app_state == self.gallery_state and getattr(self, 'gallery_canvas', None) is canvas:
                self.anchor = self._gallery_anchor()
        bar = ttk.Scrollbar(outer, orient='vertical', command=scroll)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        body = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=body, anchor='nw')
        body.bind('<Configure>', lambda event: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda event: canvas.itemconfigure(window, width=event.width))
        def wheel(event):
            scroll('scroll', -int(event.delta / 120) or (-1 if event.delta > 0 else 1), 'units')
            return 'break'
        self.wheel_binding = self.root.bind_class(self.wheel_tag, '<MouseWheel>', wheel)
        self._tag_wheel(canvas)
        self._tag_wheel(body)
        return canvas, body

    def _tag_wheel(self, widget):
        widget.bindtags((str(widget), self.wheel_tag, *widget.bindtags()[1:]))

    def show_summary(self):
        if self.mutating:
            return
        shell = self._screen('master_dataset_loading', 'Master Dataset', self.project.name)
        ttk.Button(shell, text='Back to Intake' if self.origin == 'intake' else 'Back to Project Tools', command=self._back_origin).pack(anchor='w')
        ttk.Label(shell, text='Loading managed classes…').pack(pady=100)
        cancel = self.cancel
        def done(snapshot, error):
            if error:
                self._show_load_error(error)
            else:
                self.snapshot = snapshot
                self._render_summary()
        self._task(lambda: load_dataset(self.store, self.project.folder, cancel), done)

    def _show_load_error(self, error):
        shell = self._screen('master_dataset_summary', 'Master Dataset', self.project.name)
        ttk.Label(shell, text=str(error), foreground=DANGER, wraplength=820).pack(anchor='w', pady=24)
        ttk.Button(shell, text='Open Intake for recovery', command=self._open_intake).pack(anchor='w', pady=8)
        ttk.Button(shell, text='Retry', command=self.show_summary).pack(anchor='w', pady=8)
        ttk.Button(shell, text='Back to Project Tools', command=self._to_tools).pack(anchor='w', pady=8)

    def _render_summary(self):
        snapshot = self.snapshot
        shell = self._screen('master_dataset_summary', 'Master Dataset', str(self.project.folder / 'intake' / 'sorted'))
        row = ttk.Frame(shell)
        row.pack(fill='x')
        ttk.Button(row, text='Back to Intake' if self.origin == 'intake' else 'Back to Project Tools', command=self._back_origin).pack(side='left')
        if self.origin == 'intake':
            ttk.Button(row, text='Project Tools', command=self._to_tools).pack(side='left', padx=6)
        ttk.Button(row, text='Refresh', command=self.show_summary).pack(side='right')
        ttk.Button(row, text='Open sorted in File Explorer', command=lambda: self._open_folder('intake/sorted')).pack(side='right', padx=8)
        suffix = ' (incomplete — some classes could not be read)' if any(c.error for c in snapshot.classes) else ''
        ttk.Label(shell, text=f'{snapshot.total_jpegs} confirmed managed direct JPEG images{suffix}', font=(FONT, 16, 'bold'), wraplength=820).pack(anchor='w', pady=16)
        if snapshot.nested_folder_count:
            ttk.Label(shell, text=f'{snapshot.nested_folder_count} nested folders are ignored.', foreground=DANGER).pack(anchor='w')
        findings = list(snapshot.warnings)
        for title, paths in [('Unregistered JPEGs', snapshot.unregistered), ('Invalid / unreadable', snapshot.invalid), ('Missing tracked files', snapshot.missing)]:
            if paths:
                findings.extend([title + ':', *paths])
        findings.extend(line for c in snapshot.classes for line in c.warnings)
        findings.extend(c.error for c in snapshot.classes if c.error)
        if findings:
            ttk.Button(shell, text=f'Warnings and locations — {len(snapshot.unregistered)} unregistered JPEGs', command=lambda: self._show_findings('Dataset findings', findings)).pack(anchor='w')
        _, body = self._scroll_area(shell)
        if not snapshot.classes:
            ttk.Label(body, text='No class folders yet. Open Intake to import and sort images.').pack(pady=60)
            ttk.Button(body, text='Open Intake', command=self._open_intake).pack()
        for dataset_class in snapshot.classes:
            row = ttk.Frame(body, padding=12)
            row.pack(fill='x', pady=4)
            self._tag_wheel(row)
            open_button = ttk.Button(row, text=dataset_class.name, command=lambda name=dataset_class.name: self.open_class(name), state='disabled' if dataset_class.error else 'normal')
            open_button.pack(side='left', fill='x', expand=True)
            self._tag_wheel(open_button)
            counts = ttk.Label(row, text='Unavailable — see warnings' if dataset_class.error else f'{dataset_class.direct_jpegs} managed / {len(dataset_class.unregistered)} unregistered')
            counts.pack(side='left', padx=12)
            self._tag_wheel(counts)
            ttk.Button(row, text='Open in Explorer', command=lambda name=dataset_class.name: self._open_folder(f'intake/sorted/{name}')).pack(side='right')
            row.bind('<Button-1>', lambda event, name=dataset_class.name: self.open_class(name))
            counts.bind('<Button-1>', lambda event, name=dataset_class.name: self.open_class(name))

    def open_class(self, name):
        self.class_name, self.page, self.focus_id, self.anchor = name, 0, None, None
        self._reload_class()

    def _reload_class(self, after=None):
        shell = self._screen('master_dataset_class_loading', self.class_name, 'Loading tracked images…')
        ttk.Button(shell, text='Back to Master Dataset', command=self.show_summary).pack(anchor='w')
        cancel = self.cancel
        def done(snapshot, error):
            if error:
                self._show_load_error(error)
                return
            self.snapshot = snapshot
            self.class_data = snapshot.get_class(self.class_name)
            if self.class_data is None or self.class_data.error:
                messagebox.showwarning('Outdoor Vision CV', self.class_data.error if self.class_data else 'The class folder disappeared. The dataset summary will refresh.', parent=self.root)
                self._render_summary()
            elif after:
                after()
            else:
                self.show_gallery(self.page, self.anchor)
        self._task(lambda: load_dataset(self.store, self.project.folder, cancel), done)

    def _gallery_anchor(self):
        if self.app.app_state != self.gallery_state or not getattr(self, 'cells', None):
            return self.anchor
        top = self.gallery_canvas.canvasy(0)
        for entry, frame, _ in self.cells:
            if frame.winfo_y() + frame.winfo_height() > top:
                return entry.image_id, top - frame.winfo_y()
        return None

    def show_gallery(self, page=0, anchor=None):
        self.page, pages, start, end = page_values(len(self.class_data.images), page)
        shell = self._screen('master_dataset_gallery', self.class_data.name, f'{len(self.class_data.images)} managed images')
        row = ttk.Frame(shell)
        row.pack(fill='x')
        ttk.Button(row, text='Back to Master Dataset', command=self.show_summary).pack(side='left')
        ttk.Button(row, text='Refresh', command=self._refresh_gallery).pack(side='right')
        if self.class_data.unregistered or self.class_data.invalid or self.class_data.missing or self.class_data.nested_folder_count or self.class_data.warnings:
            findings = [f'{len(self.class_data.unregistered)} unregistered JPEGs', f'{self.class_data.nested_folder_count} nested folders ignored',
                        *self.class_data.unregistered, *self.class_data.invalid, *self.class_data.missing, *self.class_data.warnings]
            ttk.Button(shell, text='Class warnings and locations', command=lambda: self._show_findings('Class findings', findings)).pack(anchor='w', pady=6)
        footer = ttk.Frame(shell)
        footer.pack(side='bottom', fill='x', pady=(12, 0))
        ttk.Button(footer, text='Previous Page', state='normal' if self.page else 'disabled', command=lambda: self.show_gallery(self.page - 1)).pack(side='left')
        ttk.Label(footer, text=f'Page {self.page + 1} of {pages}   •   {start + 1 if end else 0}-{end} of {len(self.class_data.images)}').pack(side='left', expand=True)
        ttk.Button(footer, text='Next Page', state='normal' if self.page + 1 < pages else 'disabled', command=lambda: self.show_gallery(self.page + 1)).pack(side='right')
        self.gallery_canvas, self.gallery_body = self._scroll_area(shell)
        self.cells = []
        self.columns = 0
        self.anchor = anchor
        self.restore_anchor = anchor
        if not self.class_data.images:
            ttk.Label(self.gallery_body, text='This class has no present managed images.').pack(pady=60)
        for index in range(start, end):
            entry = self.class_data.images[index]
            cell = tk.Frame(self.gallery_body, bg=SURFACE, width=160, height=158, takefocus=True, highlightthickness=2, highlightbackground=SURFACE)
            cell.grid_propagate(False)
            cell.pack_propagate(False)  # Thumbnail arrivals must not shift row heights.
            image_label = tk.Label(cell, text='Loading…', bg=SURFACE, fg=MUTED, anchor='center')
            image_label.pack(fill='both', expand=True, padx=4, pady=(4, 0))
            caption = tk.Label(cell, text=entry.name, bg=SURFACE, fg=TEXT, wraplength=150)
            caption.pack(fill='x', pady=(2, 6))
            for widget in (cell, image_label, caption):
                self._tag_wheel(widget)
                widget.bind('<Button-1>', lambda event, i=index: self.open_image(i))
            cell.bind('<Return>', lambda event, i=index: self.open_image(i))
            cell.bind('<space>', lambda event, i=index: self.open_image(i))
            cell.bind('<FocusIn>', lambda event, w=cell: w.configure(highlightbackground=ACCENT))
            cell.bind('<FocusOut>', lambda event, w=cell: w.configure(highlightbackground=SURFACE))
            self.cells.append((entry, cell, image_label))
            self._thumbnail(entry, image_label)
        self.gallery_body.bind('<Configure>', self._gallery_configure, add='+')
        self._later(10, self._layout_gallery)

    def _gallery_configure(self, event):
        if self.disposed or self.app.app_state != self.gallery_state or event.widget is not self.gallery_body:
            return
        if self.resize_job:
            self.root.after_cancel(self.resize_job)
            self.timers.discard(self.resize_job)
        self.resize_job = self._later(80, self._layout_gallery)

    def _layout_gallery(self):
        if self.disposed or self.app.app_state != self.gallery_state or not self.gallery_canvas.winfo_exists():
            return
        self.resize_job = None
        width = self.gallery_canvas.winfo_width()
        columns = column_count(width)
        if columns == self.columns and (self.restore_anchor is None or width < 100):
            return
        # A newly built canvas can briefly be one pixel wide. Keep the real
        # content anchor until Tk assigns the actual viewport geometry.
        anchor = (self.restore_anchor if self.restore_anchor is not None else (self.anchor or self._gallery_anchor())) if width >= 100 else None
        if width >= 100:
            self.restore_anchor = None
        self.columns = columns
        for col in range(5):
            self.gallery_body.columnconfigure(col, weight=1 if col < columns else 0, minsize=0)
        for index, (entry, cell, _) in enumerate(self.cells):
            cell.configure(width=max(90, (width - 12 * columns) // columns))
            cell.grid(row=index // columns, column=index % columns, sticky='nsew', padx=5, pady=5)
        if anchor:
            positions = {entry.image_id: index for index, (entry, _, _) in enumerate(self.cells)}
            first_row = positions.get(anchor[0], 0) // columns
            visible_rows = max(1, self.gallery_canvas.winfo_height() // 168 + 1)
            def priority(task):
                index = positions.get(getattr(task[1], 'image_id', None), 0)
                row = index // columns
                return (0 if first_row <= row < first_row + visible_rows else 1, abs(row - first_row), index)
            self.pending = deque(sorted(self.pending, key=priority))
        def restore():
            if self.columns != columns:
                return
            # Grid geometry is deferred by Tk. A timer firing after a busy UI
            # turn can still see the old row positions until idle layout runs.
            self.gallery_body.update_idletasks()
            self.gallery_canvas.configure(scrollregion=self.gallery_canvas.bbox('all'))
            if anchor:
                target = next((frame for entry, frame, _ in self.cells if entry.image_id == anchor[0]), None)
                bounds = self.gallery_canvas.bbox('all')
                if target is not None and bounds and bounds[3]:
                    self.gallery_canvas.yview_moveto(max(0, target.winfo_y() + anchor[1]) / bounds[3])
            for entry, frame, _ in self.cells:
                if entry.image_id == self.focus_id:
                    frame.focus_set()
                    break
        self._later(10, restore)

    def _thumbnail(self, entry, label):
        size = (150, 112)
        key = preview_key(self.project.project_id, entry, size)
        cached = self.cache.get(key)
        def work():
            if cached is not None:
                try:
                    path = safe_path(self.project.folder, entry.relative_path)
                    if observation(path) != entry.observed:
                        raise ValueError('The image changed. Refresh the gallery.')
                    return cached
                except Exception:
                    cached.close()
                    raise
            return decode_preview(self.project.folder, entry, size)
        work.image_id = entry.image_id
        def done(image, error):
            if error:
                label.configure(text='Unable to display\nOpen for details', image='')
            else:
                self.cache.put(key, image)
                photo = ImageTk.PhotoImage(image, master=self.root)
                self.photos[entry.image_id] = photo
                label.configure(image=photo, text='')
                image.close()
        self._task(work, done)

    def _refresh_gallery(self):
        self.anchor = self._gallery_anchor()
        self._reload_class()

    def open_image(self, index):
        self.anchor = self._gallery_anchor()
        self.origin_page = self.page
        self.image_index = index
        self.focus_id = self.class_data.images[index].image_id
        self.viewer_moved = False
        self._show_image()

    @property
    def current_entry(self):
        return self.class_data.images[self.image_index]

    def _show_image(self):
        entry = self.current_entry
        shell = self._screen('master_dataset_image', entry.name, f'{self.class_data.name}   •   Image {self.image_index + 1} of {len(self.class_data.images)}')
        nav = ttk.Frame(shell)
        nav.pack(fill='x', pady=(0, 8))
        ttk.Button(nav, text='Back to Class', command=self._back_gallery).pack(side='left')
        ttk.Button(nav, text='Previous', state='normal' if self.image_index else 'disabled', command=lambda: self.navigate_image(-1)).pack(side='left', padx=8)
        ttk.Button(nav, text='Next', state='normal' if self.image_index + 1 < len(self.class_data.images) else 'disabled', command=lambda: self.navigate_image(1)).pack(side='left')
        ttk.Button(nav, text='Refresh', command=self._refresh_viewer).pack(side='right')
        ttk.Button(nav, text='Image Details', command=lambda: show_image_details(self.app, entry.image)).pack(side='right', padx=8)
        actions = ttk.Frame(shell)
        actions.pack(fill='x', pady=(0, 8))
        self.move_button = ttk.Button(actions, text='Move to Class', command=self.move_dialog, state='disabled')
        self.move_button.pack(side='left')
        self.recycle_button = ttk.Button(actions, text='Recycle Image', command=self.recycle_dialog, state='disabled', style='Danger.TButton')
        self.recycle_button.pack(side='left', padx=8)
        ttk.Button(actions, text='Annotate', command=lambda: self.app._open_annotations(self.project, entry.image_id, origin='dataset')).pack(side='left')
        ttk.Button(actions, text='Open Image Externally', command=self._open_external).pack(side='right')
        self.status = tk.StringVar(value='Loading image…')
        ttk.Label(shell, textvariable=self.status, foreground=MUTED, wraplength=820).pack(anchor='w', pady=(0, 6))
        self.viewer = tk.Frame(shell, bg='#111214')
        self.viewer.pack(fill='both', expand=True)
        self.image_label = tk.Label(self.viewer, text='Loading…', bg='#111214', fg=MUTED, wraplength=700)
        self.image_label.place(relx=.5, rely=.5, anchor='center')
        self.render_request = 0
        self.viewer.bind('<Configure>', self._viewer_configure)
        self._later(20, self._render_viewer)

    def _viewer_configure(self, event):
        if self.disposed or self.app.app_state not in ('master_dataset_image', 'image_details') or event.widget is not self.viewer:
            return
        if self.resize_job:
            self.root.after_cancel(self.resize_job)
            self.timers.discard(self.resize_job)
        self.resize_job = self._later(120, self._render_viewer)

    def _render_viewer(self):
        if self.disposed or self.app.app_state not in ('master_dataset_image', 'image_details') or not self.viewer.winfo_exists():
            return
        self.resize_job = None
        self.render_request += 1
        request = self.render_request
        self.pending.clear()  # Only the latest viewport request should wait for a worker.
        entry = self.current_entry
        size = max(100, self.viewer.winfo_width() - 24), max(100, self.viewer.winfo_height() - 24)
        def work():
            try:
                return decode_preview(self.project.folder, entry, size), None, True
            except Exception as error:
                try:
                    path = safe_path(self.project.folder, entry.relative_path)
                    if observation(path) != entry.observed:
                        raise ValueError('File changed')
                    with path.open('rb') as stream:
                        stream.read(1)
                    accessible = True
                except Exception:
                    accessible = False
                return None, str(error), accessible
        def done(result, error):
            if request != self.render_request:
                release_result(result)
                return
            if error:
                self.status.set(str(error))
                return
            image, decode_error, accessible = result
            if image is not None:
                self.photos['viewer'] = ImageTk.PhotoImage(image, master=self.root)
                self.image_label.configure(image=self.photos['viewer'], text='')
                image.close()
                self.status.set('')
            else:
                self.image_label.configure(image='', text=f'Unable to display this image.\n\n{decode_error}\n\nStored Image Details remain available.')
                self.status.set('Refresh if this image changed or disappeared.' if not accessible else 'The file is readable; moving or recycling it is still available.')
            self.recycle_button.configure(state='normal' if accessible else 'disabled')
            destinations = self._destinations()
            self.move_button.configure(state='normal' if accessible and destinations else 'disabled')
            if accessible and not destinations and image is not None:
                self.status.set('No other classes are available. Create a class in Intake to move this image.')
        self._task(work, done)

    def navigate_image(self, step):
        target = self.image_index + step
        if not self.mutating and 0 <= target < len(self.class_data.images):
            self.image_index = target
            self.viewer_moved = True
            self.focus_id = self.current_entry.image_id
            self._show_image()

    def _back_gallery(self):
        self.focus_id = self.current_entry.image_id
        page = self.image_index // PAGE_SIZE
        anchor = self.anchor if not self.viewer_moved and page == self.origin_page else (self.focus_id, 0)
        self.show_gallery(page, anchor)

    def _refresh_viewer(self):
        identity, previous = self.current_entry.image_id, self.image_index
        def after():
            if not self.class_data.images:
                self.show_gallery(self.page)
                return
            self.image_index = next((i for i, entry in enumerate(self.class_data.images) if entry.image_id == identity), min(previous, len(self.class_data.images) - 1))
            self.viewer_moved = True
            self._show_image()
        self._reload_class(after)

    def _open_external(self):
        try:
            path = safe_path(self.project.folder, self.current_entry.relative_path)
            if observation(path) != self.current_entry.observed:
                raise ValueError('The selected file changed. Refresh before opening it.')
            os.startfile(str(path))
        except Exception as error:
            messagebox.showerror('Outdoor Vision CV', str(error), parent=self.root)

    def _destinations(self):
        return [c for c in self.snapshot.classes if c.name.casefold() != self.class_data.name.casefold() and not c.error]

    def move_dialog(self):
        if self.mutating:
            return
        entry = self.current_entry
        destinations = self._destinations()
        if not destinations:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title('Move Image to Class')
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry('560x290')
        dialog.minsize(440, 280)
        ttk.Label(dialog, text=f'Move {entry.name}', font=(FONT, 15, 'bold'), wraplength=390).pack(anchor='w', padx=22, pady=(22, 8))
        ttk.Label(dialog, text=f'From: {self.class_data.name}', wraplength=510).pack(anchor='w', padx=22)
        selected = tk.StringVar(value=destinations[0].name)
        combo = ttk.Combobox(dialog, state='readonly', textvariable=selected, values=[c.name for c in destinations])
        combo.pack(fill='x', padx=22, pady=16)
        row = ttk.Frame(dialog, padding=20)
        row.pack(side='bottom', fill='x')
        ttk.Button(row, text='Cancel', command=dialog.destroy).pack(side='right')
        def confirm():
            destination = next(c for c in destinations if c.name == selected.get())
            dialog.destroy()
            self._mutate('Moving image', lambda: move_dataset_image(self.store, self.project.folder, entry, destination.name, destination.observed))
        ttk.Button(row, text='Move Image', command=confirm).pack(side='right', padx=8)
        dialog.bind('<Escape>', lambda event: dialog.destroy())
        combo.focus_set()
        return dialog

    def recycle_dialog(self):
        if self.mutating:
            return
        entry = self.current_entry
        dialog = tk.Toplevel(self.root)
        dialog.title('Recycle Image — Confirmation')
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry('650x420')
        dialog.minsize(540, 380)
        ttk.Label(dialog, text='Recycle this image?', font=(FONT, 17, 'bold')).pack(anchor='w', padx=24, pady=(24, 12))
        text = (f'Image: {entry.name}\nClass: {self.class_data.name}\nPath: {self.project.folder / entry.relative_path}\n\n'
                'The image will be sent to the Windows Recycle Bin and removed from the Master Dataset and its tracking records. '
                'There is no app Undo. Restoring the physical file through Windows does not restore its private tracking identity; '
                'it will be unregistered until handled through Intake or explicit recovery.')
        row = ttk.Frame(dialog, padding=22)
        row.pack(side='bottom', fill='x')
        body = ttk.Frame(dialog)
        body.pack(fill='both', expand=True, padx=24)
        warning = tk.Text(body, wrap='word', height=7, bg=SURFACE, fg=TEXT, relief='flat', padx=8, pady=8)
        scroll = ttk.Scrollbar(body, command=warning.yview)
        warning.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        warning.pack(fill='both', expand=True)
        warning.insert('1.0', text)
        warning.configure(state='disabled')
        cancel = ttk.Button(row, text='Cancel', command=dialog.destroy)
        cancel.pack(side='right')
        def confirm():
            dialog.destroy()
            self._mutate('Recycling image', lambda: recycle_dataset_image(self.store, self.project.folder, entry))
        ttk.Button(row, text='Recycle Image', style='Danger.TButton', command=confirm).pack(side='right', padx=8)
        dialog.bind('<Escape>', lambda event: dialog.destroy())
        cancel.focus_set()
        return dialog

    def _mutate(self, title, work):
        index = self.image_index
        shell = self._screen('master_dataset_mutating', title, 'Please wait for the protected image operation to complete.')
        self.mutating = True
        ttk.Label(shell, text='Updating the image and its tracking records…').pack(pady=100)
        def done(result, error):
            self.mutating = False
            self.cache.clear()
            if error:
                messagebox.showerror('Outdoor Vision CV', f'The operation did not complete.\n\n{error}\n\nRefresh this view, or open Intake if tracking recovery is required.', parent=self.root)
                self._refresh_after_action(index, successful=False)
                return
            self.app.refresh_project_record(self.project)
            if isinstance(result, tuple) and result[1]:
                state, _ = result
                renamed = next(i for i in state.images if i.image_id == self.focus_id)
                messagebox.showinfo('Outdoor Vision CV', f'The destination name was occupied. The image was moved as {renamed.current_name}. Its UUID and original assigned filename were preserved.', parent=self.root)
            self._refresh_after_action(index, successful=True)
        self._task(work, done)

    def _refresh_after_action(self, index, successful):
        identity = self.focus_id
        def after():
            if self.class_data.images:
                fallback = min(index, len(self.class_data.images) - 1)
                self.image_index = fallback if successful else next((i for i, entry in enumerate(self.class_data.images) if entry.image_id == identity), fallback)
                self.focus_id = self.current_entry.image_id
                self.viewer_moved = True
                self._show_image()
            else:
                self.show_gallery(self.page)
        self._reload_class(after)

    def _handle_key(self, event):
        if self.disposed or self.app.dataset_ui is not self or self.mutating:
            return
        if self.root.grab_current() not in (None, self.root):
            return
        focus = self.root.focus_get()
        if focus is not None and focus.winfo_class() in {'Text', 'Entry', 'TEntry', 'TCombobox', 'Spinbox', 'TSpinbox'}:
            return
        if event.keysym == 'Escape':
            if self.app.app_state == 'master_dataset_image':
                self._back_gallery()
            elif self.app.app_state == 'master_dataset_gallery':
                self.show_summary()
            else:
                self._back_origin()
            return 'break'
        if self.app.app_state == 'master_dataset_image' and event.keysym in ('Left', 'Right'):
            self.navigate_image(-1 if event.keysym == 'Left' else 1)
            return 'break'
