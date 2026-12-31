"""Modal batch controller. Tk only consumes messages on the main thread."""

import json
import queue
import tkinter as tk
from collections import Counter
from tkinter import messagebox, ttk

from auto_annotation import AI, MODES, BatchService, ownership
from detector_client import MODEL, Worker


def button(row, label, command):
    b = ttk.Button(row, text=label, command=command)
    b.pack(side="left", padx=4)
    return b


def line(parent):
    frame = ttk.Frame(parent)
    frame.pack(fill="x", pady=4)
    return frame


def combo(parent, values, initial="", width=24):
    widget = ttk.Combobox(parent, values=values, width=width, state="readonly")
    widget.set(initial)
    widget.pack(side="left", padx=4)
    return widget


def undo_summary(counts):
    return "   |   ".join(
        f"{k.title()} {counts.get(k, 0)}" for k in ("removed", "restored", "protected")
    )


def describe(batch):
    config = json.loads(batch["settings"])
    return (
        f"{batch['created']}   •   {config['scope']}   •   {config['threshold']:.0%}   •   "
        + ", ".join(config["targets"])
    )


class BatchDialog:
    def __init__(self, ui, current):
        self.ui, self.current = ui, current
        self.win = tk.Toplevel(ui.root)
        self.win.title("Auto Annotate")
        self.win.transient(ui.root)
        self.win.grab_set()
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.body = ttk.Frame(self.win, padding=16)
        self.body.pack(fill="both", expand=True)
        self.checking = self.closing = False
        self.retry_config = None
        self.worker = self.exit_callback = self.stop_request = None
        self.running = self.busy = False
        self.service = BatchService(ui.store, ui.project.folder)
        self.refresh()

    def clear(self, title):
        for child in self.body.winfo_children():
            child.destroy()
        ttk.Label(self.body, text=title, font=("Segoe UI", 14, "bold")).pack(anchor="w", pady=(0, 8))

    def task(self, work, done):
        self.busy = True

        def finish(result, error):
            self.busy = False
            if self.exit_callback or self.closing:
                self.dismiss()
            elif error:
                self.clear("Auto Annotate stopped")
                ttk.Label(self.body, text=str(error), wraplength=530).pack(pady=12)
                row = line(self.body)
                button(row, "Retry", self.refresh)
                button(row, "Close", self.dismiss)
            else:
                done(result)

        self.ui._task(work, finish)

    def refresh(self):
        self.clear("Checking the project…")
        self.task(self.service.inspect, self.prepare)

    def prepare(self, s):
        self.clear(MODEL)
        if s.active:
            ttk.Label(
                self.body, text="Paused or interrupted batch\n" + describe(s.active), wraplength=550
            ).pack(anchor="w")
            row = line(self.body)
            button(row, "Cancel Batch", self.cancel_active)
        else:
            self.form(s)
        row = line(self.body)
        self.start = button(row, "Resume" if s.active else "Start Detection", self.launch)
        self.start.configure(state="disabled")
        if s.latest and not s.active:
            button(row, "Undo Batch…", self.undo)
        button(row, "Close", self.close)
        self.device = ttk.Label(
            self.body, text="Checking CUDA and running a local test…", wraplength=540
        )
        self.device.pack(anchor="w", pady=5)
        if not s.active:
            self.update()
        self.check_gpu()

    def check_gpu(self):
        if self.worker:
            self.ready(self.worker, None)
            return
        self.checking = True
        self.ui._task(Worker, self.ready)

    def ready(self, worker, error):
        self.checking = False
        self.worker = worker
        if self.exit_callback or self.closing:
            self.dismiss()
            return
        if error:
            self.device.configure(text=str(error))
            button(line(self.body), "Retry GPU check", self.refresh)
        else:
            self.device.configure(text=worker.device + "   •   CUDA verified")
            if self.service.active:
                self.start.configure(state="normal")
            else:
                self.update()

    def form(self, s):
        row = line(self.body)
        scopes = ["Entire project", "Selected classes"]
        if self.current:
            scopes.append("Current class")
        if self.ui.auto_selection:
            scopes.append("Selected images")
        self.scope = combo(row, scopes, "Current class" if self.current else scopes[0], 19)
        self.mode = combo(row, MODES, MODES[0], 26)
        if self.retry_config:
            self.scope.set("Selected images")
            self.mode.set("Both")
        self.choices = tk.Listbox(self.body, selectmode="multiple", exportselection=False, height=4)
        self.names = [c.name for c in s.classes]
        for name in self.names:
            self.choices.insert("end", name)
        self.choices.bind("<<ListboxSelect>>", self.update)
        self.scope.bind("<<ComboboxSelected>>", self.update)
        self.mode.bind("<<ComboboxSelected>>", self.update)
        self.help = ttk.Label(self.body, wraplength=560)
        self.help.pack(anchor="w")
        self.animals = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            self.body,
            text="Animals — use the image folder class for every animal",
            variable=self.animals,
            command=self.update,
        ).pack(anchor="w", pady=5)
        ttk.Label(
            self.body, text="Review mixed species manually. Optional categories use the classes below."
        ).pack(anchor="w")
        self.maps = {}
        for key, title in [("person", "People"), ("vehicle", "Vehicles")]:
            row = line(self.body)
            ttk.Label(row, text=title, width=12).pack(side="left")
            choice = combo(row, ["(disabled)", *self.names], "(disabled)")
            choice.bind("<<ComboboxSelected>>", self.update)
            self.maps[key] = choice
        row = line(self.body)
        ttk.Label(row, text="Confidence (%)").pack(side="left")
        self.percent = tk.StringVar(value="20")
        self.slider = ttk.Scale(
            row,
            from_=1,
            to=100,
            length=260,
            value=20,
            command=lambda v: self.percent.set(str(round(float(v)))),
        )
        self.slider.pack(side="left", padx=6)
        ttk.Spinbox(
            row, from_=1, to=100, width=5, textvariable=self.percent, style="Confidence.TSpinbox"
        ).pack(side="left")
        if self.retry_config:
            config = self.retry_config
            self.retry_config = None
            self.percent.set(str(round(config["threshold"] * 100)))
            self.animals.set("animal" in config["targets"])
            for key, choice in self.maps.items():
                for i, cls in enumerate(s.classes):
                    if cls.class_id == config["targets"].get(key):
                        choice.current(i + 1)
        self.percent.trace_add("write", self.update)
        self.summary = ttk.Label(self.body, wraplength=550)
        self.summary.pack(anchor="w", pady=8)
        self.start_hint = ttk.Label(self.body, wraplength=550)
        self.start_hint.pack(anchor="w")

    def update(self, *args):
        scope = self.scope.get()
        if scope == "Selected classes":
            self.choices.pack(fill="x", before=self.help)
            names = {self.names[i] for i in self.choices.curselection()}
        else:
            self.choices.pack_forget()
            names = {self.current} if scope == "Current class" else None
        ids = self.ui.auto_selection if scope == "Selected images" else None
        self.help.configure(
            text={
                "Selected classes": "Select one or more classes above.",
                "Selected images": f"{len(self.ui.auto_selection)} selected across pages and classes.",
                "Current class": f"{self.current} — all pages and filters.",
                "Entire project": "All classes and pages. Select gallery images to enable Selected images.",
            }[scope]
        )
        self.counts, self.items = self.service.plan(names, ids, self.mode.get())
        self.summary.configure(
            text="   •   ".join(
                f"{k.title()} {self.counts[k]}"
                for k in ("new", "rerun", "complete", "manual", "excluded", "unavailable")
            )
        )
        self.targets = {"animal": None} if self.animals.get() else {}
        for key, choice in self.maps.items():
            if choice.current() > 0:
                self.targets[key] = self.service.classes[choice.current() - 1].class_id
        try:
            value = int(self.percent.get())
        except ValueError:
            value = 0
        valid = 1 <= value <= 100
        if valid and round(self.slider.get()) != value:
            self.slider.set(value)
        hint = ""
        if scope == "Selected classes" and not names:
            hint = "Select at least one class to continue."
        elif not self.items:
            hint = "No eligible images. Choose another scope or annotation status."
        elif not self.targets:
            hint = "Select at least one detection category to continue."
        elif not valid:
            hint = "Enter a whole number from 1 to 100 for confidence."
        self.start_hint.configure(text=hint)
        # The device label reports pending CUDA checks and GPU errors separately.
        enabled = self.worker and not hint
        self.start.configure(state="normal" if enabled else "disabled")

    def launch(self):
        if self.busy or self.closing or not self.worker:
            return
        s = self.service
        if s.active:
            batch = s.active["id"]
            settings = json.loads(s.active["settings"])
        else:
            batch = None
            notice = f"Process {len(self.items)} images in {self.scope.get()}?"
            if self.counts["rerun"]:
                notice += (
                    f"\nReplace all AI results on {self.counts['rerun']} images, "
                    "even when no detections qualify."
                )
            if s.latest:
                notice += "\nThe first saved result replaces the previous Undo Batch opportunity."
            if not messagebox.askyesno("Start Auto Annotate", notice, parent=self.win):
                return
            settings = dict(
                scope=self.scope.get(),
                mode=self.mode.get(),
                targets=self.targets,
                threshold=int(self.percent.get()) / 100,
                device=self.worker.device,
            )
        self.clear("Auto Annotate • " + self.worker.device)
        self.running = True
        self.stop_request = None
        self.progress = ttk.Progressbar(self.body, length=490)
        self.progress.pack(fill="x")
        self.detail = ttk.Label(self.body, text="Preparing batch…", wraplength=520)
        self.detail.pack(anchor="w", pady=8)
        row = line(self.body)
        button(row, "Pause", lambda: self.stop("paused"))
        button(row, "Cancel Batch", self.cancel_active)
        self.events = queue.SimpleQueue()
        self.poll()

        def work():
            try:
                job = batch or s.create(self.items, settings)
                return s.run(job, self.worker, lambda: self.stop_request, lambda *a: self.events.put(a))
            finally:
                self.worker.close()

        def done(result, error):
            self.worker = None
            self.running = False
            self.ui.project.annotation_stats_available = False
            if self.exit_callback:
                self.dismiss()
            elif self.stop_request == "paused" and not error:
                if s.warning:
                    messagebox.showwarning("Backup", s.warning, parent=self.win)
                self.dismiss()
            elif error:
                messagebox.showerror("Batch interrupted", str(error), parent=self.win)
                self.refresh()
            else:
                self.results(*result, settings)

        self.ui._task(work, done)

    def poll(self):
        if not self.running:
            return
        while not self.events.empty():
            done, total, c, t = self.events.get()
            self.progress.configure(maximum=total, value=done)
            rate = done / max(t, 0.001)
            eta = f"{(total - done) / rate:.0f}s" if done >= 5 else "estimating…"
            self.detail.configure(
                text=f"{done} / {total}   •   {t:.1f}s elapsed   •   {rate:.1f} images/s   •   ETA {eta}\n"
                f"With boxes {c.get(AI[0], 0)}   •   Empty {c.get(AI[1], 0)}   •   Boxes {c['boxes']}\n"
                f"Skipped {c.get('skipped', 0)}   •   Failed {c.get('failed', 0)}"
            )
        self.win.after(100, self.poll)

    def stop(self, status):
        self.stop_request = status
        self.detail.configure(text="Finishing the current image…")

    def cancel_active(self):
        if (
            self.busy
            or self.checking
            or not messagebox.askyesno(
                "Cancel Batch", "Stop the batch? Saved results remain.", parent=self.win
            )
        ):
            return
        if self.running:
            self.stop("cancelled")
        else:
            active = self.service.active

            def cancel():
                with ownership(self.service.store):
                    self.service.stop(active["id"], "cancelled", active["elapsed"])

            self.task(cancel, lambda _: self.dismiss())

    def results(self, status, rows, settings):
        self.clear("Batch " + status)
        counts = Counter(r["status"] for r in rows)
        ttk.Label(
            self.body,
            text="   •   ".join(f"{k.replace('_', ' ')} {v}" for k, v in counts.items()),
            wraplength=540,
        ).pack(anchor="w")
        ttk.Label(
            self.body,
            text=f"Boxes {sum(r['count'] or 0 for r in rows)}   {self.service.warning}",
            wraplength=520,
        ).pack(anchor="w")
        names = Counter(r["plan"]["path"].split("/")[2] for r in rows)
        listing = tk.Text(self.body, width=68, height=9, wrap="word")
        listing.pack(fill="both", expand=True, pady=8)
        for name, count in sorted(names.items()):
            listing.insert("end", f"{name}   {count} images\n")
        for r in rows:
            if r["error"]:
                listing.insert("end", f"{r['plan']['path']} — {r['error']}\n")
        listing.configure(state="disabled")
        row = line(self.body)
        review = combo(row, sorted(names), sorted(names)[0], 18)
        for title in ("Auto Annotated", "No Detections"):
            button(row, title, lambda t=title: self.dismiss(review.get(), t))
        row = line(self.body)
        if counts["failed"]:

            def retry():
                self.ui.auto_selection = {r["image"] for r in rows if r["status"] == "failed"}
                self.retry_config = settings
                self.refresh()

            button(row, "Retry failed…", retry)
        button(row, "Close", self.dismiss)

    def undo(self):
        if self.busy or self.checking:
            return

        def preview(counts):
            message = (
                describe(self.service.latest)
                + "\n"
                + undo_summary(counts)
                + "\nReverse these untouched results?"
            )
            if messagebox.askyesno("Undo Batch", message, parent=self.win):
                self.clear("Reversing untouched results…")
                self.task(lambda: self.service.undo(True), finish)

        def finish(counts):
            messagebox.showinfo(
                "Undo Batch", undo_summary(counts) + "\n" + self.service.warning, parent=self.win
            )
            self.dismiss()

        self.task(self.service.undo, preview)

    def request_exit(self, callback):
        self.exit_callback = callback
        if self.running:
            self.stop("paused")
        else:
            self.close()

    def close(self):
        if self.running:
            answer = messagebox.askyesnocancel(
                "Auto Annotate",
                "Yes — Pause and Close\nNo — Cancel Batch and keep saved results\nCancel — Continue Running",
                parent=self.win,
            )
            if answer is not None:
                self.stop("paused" if answer else "cancelled")
            return
        if self.busy or self.checking:
            self.closing = True
            return
        self.dismiss()

    def dismiss(self, name=None, review=None):
        if self.worker:
            self.ui.pool.submit(self.worker.close)
            self.worker = None
        self.win.destroy()
        self.ui.auto_dialog = None
        if self.exit_callback:
            self.ui.request_exit(self.exit_callback)
        elif name:
            self.ui.filter_name = review
            self.ui.open_class(name)
        elif self.current:
            self.ui._reload_class()
        else:
            self.ui.show_summary()
