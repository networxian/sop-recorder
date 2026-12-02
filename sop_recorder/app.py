"""Launcher window + floating record bar (tkinter)."""
import logging
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk

from . import winapi

winapi.set_dpi_aware()  # before any window or hook exists

from . import export  # noqa: E402
from .recorder import Recorder  # noqa: E402
from .server import EditorServer  # noqa: E402
from .session import BASE, Session, list_sessions, load_config, save_config  # noqa: E402

log = logging.getLogger("sop_recorder")
APP = "SOP Recorder"
HOTKEY_HINT = "While recording:  Ctrl+Alt+P pause/resume  ·  Ctrl+Alt+S screenshot  ·  Ctrl+Alt+F finish"
BAR_BG, BAR_BTN, BAR_HOVER = "#1f2430", "#2d3445", "#3b4459"


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title(APP)
        try:
            self.root.iconbitmap(default=os.path.join(os.path.dirname(__file__), "icon.ico"))
        except tk.TclError:
            pass
        self.root.minsize(560, 520)
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.q = queue.Queue()
        self.cfg = load_config()
        self.server = None
        self.recorder = None
        self.session = None
        self.bar = None
        self._windows = []
        self._build()
        self.refresh_sources()
        self.refresh_recent()
        self.root.after(50, self._poll)

    # ---- launcher window ---------------------------------------------------
    def _build(self):
        f = ttk.Frame(self.root, padding=14)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="New SOP", font=("Segoe UI", 13, "bold")).pack(anchor="w")

        ttk.Label(f, text="Title").pack(anchor="w", pady=(8, 2))
        self.title_var = tk.StringVar(value="New SOP")
        ttk.Entry(f, textvariable=self.title_var).pack(fill="x")

        ttk.Label(f, text="Capture").pack(anchor="w", pady=(8, 2))
        row = ttk.Frame(f)
        row.pack(fill="x")
        self.source_box = ttk.Combobox(row, state="readonly")
        self.source_box.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Refresh", command=self.refresh_sources).pack(side="left", padx=(6, 0))

        self.text_var = tk.BooleanVar(value=self.cfg.get("recordText", False))
        ttk.Checkbutton(f, variable=self.text_var,
                        text="Include typed text in steps (password fields are always masked)"
                        ).pack(anchor="w", pady=(10, 0))

        ttk.Button(f, text="●  Start Capture", command=self.start).pack(fill="x", pady=(12, 0), ipady=5)
        ttk.Label(f, text=HOTKEY_HINT, foreground="#6b7280").pack(anchor="w", pady=(4, 0))

        ttk.Separator(f).pack(fill="x", pady=14)
        ttk.Label(f, text="Recent SOPs", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        tf = ttk.Frame(f)
        tf.pack(fill="both", expand=True, pady=(4, 0))
        self.tree = ttk.Treeview(tf, columns=("title", "date", "steps"), show="headings", height=7,
                                 selectmode="browse")
        for col, text, width, anchor in (("title", "Title", 280, "w"), ("date", "Recorded", 130, "w"),
                                         ("steps", "Steps", 50, "e")):
            self.tree.heading(col, text=text, anchor=anchor)
            self.tree.column(col, width=width, anchor=anchor, stretch=col == "title")
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<Double-1>", lambda e: self.open_selected())

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(6, 0))
        ttk.Button(row, text="Open in editor", command=self.open_selected).pack(side="left")
        ttk.Button(row, text="Delete", command=self.delete_selected).pack(side="left", padx=6)
        ttk.Button(row, text="Open data folder", command=lambda: os.startfile(BASE)).pack(side="right")
        self.status = ttk.Label(f, text="", foreground="#6b7280")
        self.status.pack(anchor="w", pady=(8, 0))

    def refresh_sources(self):
        self._windows = winapi.list_windows()
        values = ["Screen under the mouse", "All screens"] + [
            f"Window: {title[:70]}" + (f"  ({exe})" if exe else "") for _, title, exe in self._windows]
        current = self.source_box.get()
        self.source_box["values"] = values
        self.source_box.current(values.index(current) if current in values else 0)

    def _source(self):
        i = self.source_box.current()
        if i <= 0:
            return {"mode": "cursor"}
        if i == 1:
            return {"mode": "all"}
        return {"mode": "window", "hwnd": self._windows[i - 2][0]}

    def refresh_recent(self):
        self.tree.delete(*self.tree.get_children())
        for s in list_sessions():
            self.tree.insert("", "end", iid=s["id"],
                             values=(s["title"], s["created"].replace("T", " ")[:16], s["steps"]))

    def open_selected(self):
        sel = self.tree.selection()
        if sel:
            self.open_editor(sel[0])

    def delete_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        title = self.tree.item(sel[0], "values")[0]
        if messagebox.askyesno(APP, f'Delete "{title}" and its screenshots?\n\nExported files are not affected.',
                               parent=self.root):
            Session.load(sel[0]).delete()
            self.refresh_recent()

    # ---- recording ---------------------------------------------------------
    def start(self):
        if self.recorder:
            return
        src = self._source()
        if src["mode"] == "window" and not winapi.is_window(src["hwnd"]):
            messagebox.showerror(APP, "That window has closed. Pick another.", parent=self.root)
            self.refresh_sources()
            return
        self.cfg["recordText"] = self.text_var.get()
        save_config(self.cfg)
        self.session = Session.create(self.title_var.get().strip() or "New SOP")
        self.recorder = Recorder(self.session, src, self.text_var.get(), self._notify)
        self.root.withdraw()
        self._show_bar()
        try:
            self.recorder.start()
        except Exception as e:
            log.exception("could not start recording")
            self.recorder = None
            self._close_bar()
            self.session.delete()
            self.root.deiconify()
            messagebox.showerror(APP, f"Could not start recording:\n{e}", parent=self.root)
            return
        if src["mode"] == "window":
            winapi.bring_to_front(src["hwnd"])

    def _notify(self, event, data=None):
        self.q.put((event, data))

    def _show_bar(self):
        bar = self.bar = tk.Toplevel(self.root)
        bar.overrideredirect(True)
        bar.attributes("-topmost", True)
        bar.configure(bg=BAR_BG)
        f = tk.Frame(bar, bg=BAR_BG, padx=10, pady=6)
        f.pack()
        self.rec_dot = tk.Label(f, text="●", fg="#ef4444", bg=BAR_BG, font=("Segoe UI", 12))
        self.rec_dot.pack(side="left")
        self.rec_label = tk.Label(f, text="", fg="white", bg=BAR_BG, font=("Segoe UI", 10), width=18, anchor="w")
        self.rec_label.pack(side="left", padx=(4, 8))

        def button(text, cmd, fg="white"):
            b = tk.Button(f, text=text, command=cmd, bg=BAR_BTN, fg=fg, activebackground=BAR_HOVER,
                          activeforeground=fg, relief="flat", bd=0, padx=10, pady=3,
                          font=("Segoe UI", 9), cursor="hand2")
            b.pack(side="left", padx=2)
            return b

        self.pause_btn = button("Pause", self.toggle_pause)
        button("Screenshot", self.manual_shot)
        button("Finish", self.finish, fg="#86efac")
        button("Discard", self.discard, fg="#fca5a5")
        for w in (f, self.rec_dot, self.rec_label):
            w.bind("<ButtonPress-1>", self._bar_press)
            w.bind("<B1-Motion>", self._bar_drag)
        self._set_count()
        bar.update_idletasks()
        x = (bar.winfo_screenwidth() - bar.winfo_reqwidth()) // 2
        bar.geometry(f"+{x}+10")
        bar.update_idletasks()
        if not winapi.exclude_from_capture(winapi.root_window(bar.winfo_id())):
            log.warning("could not hide the record bar from screenshots")

    def _bar_press(self, e):
        self._drag = (e.x_root - self.bar.winfo_x(), e.y_root - self.bar.winfo_y())

    def _bar_drag(self, e):
        dx, dy = self._drag
        self.bar.geometry(f"+{e.x_root - dx}+{e.y_root - dy}")

    def _close_bar(self):
        if self.bar:
            self.bar.destroy()
            self.bar = None

    def _set_count(self, n=None):
        if not (self.bar and self.session):
            return
        n = len(self.session.steps) if n is None else n
        state = "Paused" if self.recorder and self.recorder.paused else "Recording"
        self.rec_label["text"] = f"{state} · {n} step{'' if n == 1 else 's'}"

    def toggle_pause(self):
        if not self.recorder:
            return
        paused = self.recorder.set_paused(not self.recorder.paused)
        self.pause_btn["text"] = "Resume" if paused else "Pause"
        self.rec_dot["fg"] = "#fbbf24" if paused else "#ef4444"
        self._set_count()

    def manual_shot(self):
        if self.recorder and not self.recorder.paused:
            self.recorder.manual_shot()

    def _stop(self):
        rec, self.recorder = self.recorder, None
        if self.bar:
            self.rec_label["text"] = "Finishing…"
            self.bar.update()
        rec.stop()
        self._close_bar()

    def finish(self):
        if not self.recorder:
            return
        self._stop()
        sess = self.session
        self.root.deiconify()
        if not sess.steps:
            sess.delete()
            messagebox.showinfo(APP, "No steps were captured.", parent=self.root)
            return
        self.refresh_recent()
        self.open_editor(sess.id)

    def discard(self):
        if not self.recorder:
            return
        if not messagebox.askyesno(APP, "Discard this recording?", parent=self.bar):
            return
        self._stop()
        self.session.delete()
        self.root.deiconify()
        self.refresh_recent()

    # ---- editor ------------------------------------------------------------
    def open_editor(self, sid):
        if not self.server:
            self.server = EditorServer(self._choose_folder)
        url = self.server.url(sid)
        edge = export.edge_path()
        try:
            if not edge:
                raise OSError("Edge not found")
            subprocess.Popen([edge, f"--app={url}", "--start-maximized"],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            webbrowser.open(url)
        self.status["text"] = "Editor opened in a browser window. Keep this window open while you edit."

    def _choose_folder(self, initial):
        """Runs on a server thread; the dialog itself must run on the Tk thread."""
        def ask():
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            try:
                return filedialog.askdirectory(parent=self.root, initialdir=initial, mustexist=True,
                                               title="Choose where to save the SOP")
            finally:
                self.root.attributes("-topmost", False)
        path = self._call_in_ui(ask)
        return os.path.normpath(path) if path else None

    def _call_in_ui(self, fn):
        box, done = {}, threading.Event()
        self.q.put(("call", (fn, box, done)))
        done.wait()
        if "error" in box:
            raise box["error"]
        return box.get("value")

    # ---- event pump --------------------------------------------------------
    def _poll(self):
        try:
            while True:
                event, data = self.q.get_nowait()
                if event == "call":
                    fn, box, done = data
                    try:
                        box["value"] = fn()
                    except Exception as e:
                        box["error"] = e
                    finally:
                        done.set()
                elif event == "steps":
                    self._set_count(data)
                elif event == "hotkey":
                    {"pause": self.toggle_pause, "shot": self.manual_shot, "finish": self.finish}[data]()
        except queue.Empty:
            pass
        except Exception:
            log.exception("UI event failed")
        self.root.after(50, self._poll)

    def quit(self):
        if self.recorder:
            if not messagebox.askyesno(APP, "A recording is in progress. Stop and keep it?", parent=self.root):
                return
            self._stop()
        if self.server:
            self.server.shutdown()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    BASE.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=BASE / "sop-recorder.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        App().run()
    except Exception as e:
        log.exception("fatal error")
        try:
            messagebox.showerror(APP, f"SOP Recorder crashed:\n{e}\n\nDetails: {BASE / 'sop-recorder.log'}")
        except Exception:
            print(e, file=sys.stderr)
        raise
