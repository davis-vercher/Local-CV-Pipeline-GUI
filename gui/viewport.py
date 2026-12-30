"""Shared oriented-image viewport. Only the visible raster is scaled."""
import math
import tkinter as tk
from tkinter import ttk
from PIL import Image, ImageTk
from annotation_geometry import ViewTransform

STEP = 1.15
MAX_SCALE = 4
DRAG_THRESHOLD = 4
EDGE = 24
SPEED = 480


def bounded(size, area, scale, x, y, automatic=False):
    fit = ViewTransform.fit(*size, *area)
    if scale <= fit.scale + 1e-12:
        return fit
    scale = min(MAX_SCALE, scale)

    def axis(value, length, window):
        margin = 0 if automatic else min(32, window * .05, length * scale / 2)
        gap = window - length * scale
        return max(min(0, gap) - margin, min(max(0, gap) + margin, value))

    return ViewTransform(scale, axis(x, size[0], area[0]), axis(y, size[1], area[1]))


def anchored(size, area, scale, point, anchor):
    scale = min(MAX_SCALE, scale)
    return bounded(size, area, scale, anchor[0] - point[0]*scale, anchor[1] - point[1]*scale)


def visible(view, size, area):
    left, top = view.image((0, 0))
    right, bottom = view.image(area)
    return max(0, left), max(0, top), min(size[0], right), min(size[1], bottom)


def edge_speed(position, length):
    band = min(EDGE, length/2)
    return SPEED * (max(0, min(1, 1-position/band)) -
                    max(0, min(1, 1-(length-position)/band)))


def hint(widget, message):
    popup = None

    def hide(event):
        nonlocal popup
        if popup:
            popup.destroy()
            popup = None

    def show(event):
        nonlocal popup
        hide(event)
        popup = tk.Toplevel(widget)
        popup.overrideredirect(True)
        popup.geometry(f'+{widget.winfo_rootx()}+{widget.winfo_rooty()+widget.winfo_height()+3}')
        ttk.Label(popup, text=message, padding=4, relief='solid').pack()

    widget.bind('<Enter>', show, add='+')
    widget.bind('<Leave>', hide, add='+')
    widget.bind('<ButtonPress>', hide, add='+')


class Viewport:
    def __init__(self, parent, overlay=None, editing=lambda: False):
        self.overlay, self.editing = overlay, editing
        self.view = self.source = self.preview = self.job = self.pan = None
        self.photo = self.mini = None
        self.delta = 0
        self.clicked = False
        bar = ttk.Frame(parent)
        bar.pack(fill='x')
        self.percent = ttk.Label(bar, width=9)
        self.percent.pack(side='left')
        hint(self.percent, 'Wheel to zoom · Middle or right drag to pan · Double right-click to fit')
        self.buttons = []
        for label, action, description in (
            ('−', lambda: self.zoom(1/STEP), 'Zoom out'),
            ('+', lambda: self.zoom(STEP), 'Zoom in at center'),
            ('Fit', self.reset, 'Fit image · Double right-click'),
            ('1:1', lambda: self.zoom(None), 'Native resolution')):
            button = ttk.Button(bar, text=label, width=4, command=action, state='disabled')
            button.pack(side='left', padx=2)
            hint(button, description)
            self.buttons.append(button)
        self.map = tk.Canvas(bar, width=92, height=48, bg='#111214', highlightthickness=0)
        self.map.pack(side='right')
        c = self.canvas = tk.Canvas(parent, bg='#111214', highlightthickness=0, takefocus=True)
        c.pack(fill='both', expand=True)
        c.bind('<Configure>', self.resize)
        c.bind('<MouseWheel>', self.wheel)
        for button in (2, 3):
            c.bind(f'<ButtonPress-{button}>', self.press)
            c.bind(f'<B{button}-Motion>', self.drag)
            c.bind(f'<ButtonRelease-{button}>', self.release)
        c.bind('<Double-ButtonPress-3>', lambda event: self.press(event, True))
        c.bind('<FocusOut>', self.cancel)
        c.bind('<Escape>', self.cancel)
        c.bind('<Destroy>', self.close)

    def load(self, image):
        self.source = image
        self.size = image.size
        self.area = self.canvas.winfo_width(), self.canvas.winfo_height()
        reduction = math.ceil(max(image.size) / 1600)
        self.preview = image.reduce(reduction) if reduction > 1 else image
        thumb = self.preview.copy()
        thumb.thumbnail((92, 48))
        self.mini = ImageTk.PhotoImage(thumb, master=self.canvas)
        self.map.delete('all')
        self.map.create_image(46, 24, image=self.mini)
        self.reset()

    def reset(self):
        self.fit = ViewTransform.fit(*self.size, *self.area)
        self.change(self.fit)

    def resize(self, event):
        if not self.source or min(event.width, event.height) < 2:
            return
        center = self.view.image((self.area[0]/2, self.area[1]/2))
        was_fit = self.view == self.fit
        self.cancel()
        self.area = event.width, event.height
        self.fit = ViewTransform.fit(*self.size, *self.area)
        self.change(self.fit if was_fit else anchored(
            self.size, self.area, self.view.scale, center, (event.width/2, event.height/2)))

    def change(self, view):
        self.view = view
        if self.job is None:
            self.job = self.canvas.after_idle(self.paint)

    def paint(self):
        self.job = None
        v = self.view
        box = visible(v, self.size, self.area)
        x, y = v.canvas(box[:2])
        r, b = v.canvas(box[2:])
        target = max(1, round(r)-round(x)), max(1, round(b)-round(y))
        image = self.source
        region = box
        if v.scale <= min(self.preview.width/image.width, self.preview.height/image.height):
            image = self.preview
            region = tuple(p * image.size[i%2] / self.size[i%2] for i, p in enumerate(box))
        raster = image.resize(target, Image.Resampling.BILINEAR, box=region)
        self.photo = ImageTk.PhotoImage(raster, master=self.canvas)
        self.canvas.delete('raster')
        self.canvas.create_image(round(x), round(y), anchor='nw', image=self.photo, tags='raster')
        self.canvas.tag_lower('raster')
        self.percent.configure(text=f'{v.scale*100:.2f}%')
        for button, disabled in zip(self.buttons, (v == self.fit, v.scale >= MAX_SCALE,
                                                   v == self.fit, v.scale == 1)):
            button.configure(state='disabled' if disabled else 'normal')
        w, h = self.mini.width(), self.mini.height()
        rect = [(46,24)[i%2] + (p/self.size[i%2]-.5)*(w,h)[i%2] for i,p in enumerate(box)]
        self.map.delete('region')
        for color, width in (('black', 3), ('#ffdf45', 1)):
            self.map.create_rectangle(*rect, outline=color, width=width, tags='region')
        if self.overlay:
            self.overlay()

    def zoom(self, factor, anchor=None):
        if not self.view or self.pan or self.editing():
            return
        anchor = anchor or (self.area[0]/2, self.area[1]/2)
        scale = self.view.scale * factor if factor else 1
        self.change(anchored(self.size, self.area, scale, self.view.image(anchor), anchor))

    def wheel(self, event):
        if self.view and not self.editing() and not self.pan:
            self.delta += event.delta
            steps = math.trunc(self.delta/120)
            self.delta -= steps*120
            if steps:
                self.zoom(STEP**steps, (event.x, event.y))
        return 'break'

    def press(self, event, double=False):
        if self.view and not self.editing() and not self.pan:
            self.canvas.focus_set()
            self.canvas.grab_set()
            self.pan = event.num, event.x, event.y, self.view, double and self.clicked
            self.clicked = self.dragging = False
        return 'break'

    def drag(self, event):
        if self.pan:
            _, x, y, v, _ = self.pan
            dx, dy = event.x-x, event.y-y
            if self.dragging or math.hypot(dx, dy) >= DRAG_THRESHOLD:
                self.dragging = True
                if v != self.fit:
                    self.change(bounded(self.size, self.area, v.scale, v.x+dx, v.y+dy))
        return 'break'

    def release(self, event):
        if self.pan and event.num == self.pan[0]:
            self.drag(event)
            double = self.pan[-1]
            clicked = event.num == 3 and not self.dragging
            self.cancel()
            if clicked and double:
                self.reset()
            else:
                self.clicked = clicked
        return 'break'

    def cancel(self, event=None):
        self.clicked = False
        if self.pan:
            self.pan = None
            if self.canvas.grab_current() is self.canvas:
                self.canvas.grab_release()
            return 'break'

    def close(self, event):
        if self.job:
            self.canvas.after_cancel(self.job)
        self.source = self.preview = self.photo = self.mini = self.overlay = None
        self.editing = None
