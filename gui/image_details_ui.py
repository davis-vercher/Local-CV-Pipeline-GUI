"""Shared read-only details dialog; caller state is restored without assumptions."""
import tkinter as tk
from tkinter import ttk, messagebox
from intake_services import image_details


def show_image_details(app, image, parent=None):
    parent = parent or app.root
    previous_state = app.app_state
    app.app_state = 'image_details'
    dialog = tk.Toplevel(parent)
    dialog.title('Outdoor Vision CV - Image Details')
    dialog.configure(bg='#202226')
    dialog.transient(app.root)
    dialog.geometry('820x630')
    dialog.minsize(580, 420)
    dialog.grab_set()
    body = ttk.Frame(dialog, padding=16)
    body.pack(fill='both', expand=True)
    text = tk.Text(body, wrap='word', bg='#292c31', fg='#f1f3f5', relief='flat', padx=12, pady=12)
    scrollbar = ttk.Scrollbar(body, command=text.yview)
    text.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side='right', fill='y')
    text.pack(fill='both', expand=True)
    text.insert('1.0', '\n\n'.join(f'{label}\n{value}' for label, value in image_details(image)))
    text.configure(state='disabled')
    row = ttk.Frame(dialog, padding=12)
    row.pack(fill='x')
    def copy(value):
        try:
            dialog.clipboard_clear()
            dialog.clipboard_append(value)
        except tk.TclError as error:
            messagebox.showerror('Outdoor Vision CV', f'Could not copy value: {error}', parent=dialog)
    def close():
        app.app_state = previous_state
        dialog.destroy()
    ttk.Button(row, text='Copy UUID', command=lambda: copy(image.image_id)).pack(side='left')
    ttk.Button(row, text='Copy SHA-256', command=lambda: copy(image.sha256)).pack(side='left', padx=8)
    ttk.Button(row, text='Close', command=close).pack(side='right')
    dialog.protocol('WM_DELETE_WINDOW', close)
    dialog.bind('<Escape>', lambda event: close())
    text.focus_set()
    return dialog
