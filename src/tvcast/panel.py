"""Local control panel for TV Cast. All network I/O runs outside the Tk event loop."""

import asyncio
import contextlib
import queue
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image, ImageOps, ImageTk

from . import Options, discover, play
from .media import IMAGES, TYPES, expand

BG = "#101924"
PANEL = "#1b293a"
LINE = "#34475c"
FG = "#f1f6fb"
SOFT = "#acbfd3"
MINT = "#64e1bf"
RED = "#ffaaa1"


class Panel:
    def __init__(self, root, files):
        self.root = root
        root.title("TV Cast")
        root.geometry("930x630")
        root.minsize(840, 590)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.messages = queue.Queue()
        self.devices = []
        self.items = []
        self.busy = False
        self.closing = False
        self.events = None
        self.session = None
        self.controls = []
        self.timer = tk.StringVar(value="5")
        self.rate = tk.StringVar(value="20")
        self.mode = tk.StringVar(value="Manual")
        self.repeat = tk.BooleanVar()
        self.mp4 = tk.BooleanVar()
        self.status = tk.StringVar(value="Discovering local TVs…")
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "TCombobox",
            fieldbackground=PANEL,
            background=LINE,
            foreground=FG,
            bordercolor=LINE,
            arrowcolor=MINT,
            padding=7,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", PANEL)],
            foreground=[("readonly", FG)],
            selectbackground=[("readonly", PANEL)],
            selectforeground=[("readonly", FG)],
        )
        root.option_add("*TCombobox*Listbox.background", PANEL)
        root.option_add("*TCombobox*Listbox.foreground", FG)
        root.option_add("*TCombobox*Listbox.selectBackground", LINE)
        main = tk.Frame(root, bg=BG, padx=25, pady=20)
        main.pack(fill="both", expand=True)
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(2, weight=1)

        def lane(row, **kw):
            frame = tk.Frame(main, bg=BG)
            frame.grid(row=row, column=0, sticky="nsew", **kw)
            return frame

        bar = lane(0)
        self.label(bar, "TV Cast", FG, 23, True).pack(side="left")
        self.label(bar, "Local media     /     Google Cast + DLNA", SOFT, 11).pack(side="right")
        bar = lane(1, pady=(14, 18))
        self.label(bar, "Display", MINT, 11, True).pack(side="left", padx=(0, 18))
        self.scan_btn = self.button(bar, "Refresh", self.scan)
        self.scan_btn.pack(side="right", padx=(12, 0))
        self.display = ttk.Combobox(bar, state="readonly", font=("DejaVu Sans", 11))
        self.display.pack(side="left", fill="x", expand=True)
        body = lane(2)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        tools = tk.Frame(left, bg=BG)
        tools.pack(fill="x", pady=(0, 9))
        for name, cmd in [
            ("+ Files", self.choose),
            ("+ Folder", self.folder),
            ("Remove", self.remove),
            ("↑", lambda: self.move(-1)),
            ("↓", lambda: self.move(1)),
        ]:
            b = self.button(tools, name, cmd)
            b.pack(side="left", padx=(0, 6))
            self.controls.append(b)
        box = tk.Frame(left, bg=PANEL)
        box.pack(expand=True, fill="both")
        self.list = tk.Listbox(
            box,
            width=30,
            height=7,
            exportselection=False,
            highlightthickness=0,
            font=("DejaVu Sans", 11),
            bg=PANEL,
            fg=FG,
            selectbackground=LINE,
            selectforeground=MINT,
            borderwidth=0,
            activestyle="none",
        )
        scroll = ttk.Scrollbar(box, command=self.list.yview)
        self.list.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.list.pack(side="left", fill="both", expand=True, padx=8, pady=10)
        self.list.bind("<<ListboxSelect>>", lambda e: self.preview())
        self.list.bind("<Double-Button-1>", lambda e: self.jump())
        right = tk.Frame(body, bg=BG)
        right.grid(row=0, column=1, sticky="nsew", padx=(0, 1))
        self.picture = tk.Canvas(right, width=320, height=148, bg="#080f19", highlightthickness=0)
        self.picture.pack(fill="both", expand=True)
        self.picture.bind("<Configure>", lambda e: self.preview())
        self.caption = self.label(right, "", SOFT, 10)
        self.caption.pack(fill="x", pady=(5, 0))
        settings = lane(3, pady=(16, 6))
        self.kind = ttk.Combobox(
            settings,
            textvariable=self.mode,
            values=["Manual", "Slideshow", "Frames → video"],
            width=16,
            state="readonly",
            font=("DejaVu Sans", 10),
        )
        self.kind.pack(side="left")
        self.kind.bind("<<ComboboxSelected>>", lambda e: self.update_mode())
        self.speed = tk.Entry(
            settings,
            width=6,
            justify="center",
            font=("DejaVu Sans", 11),
            bg=PANEL,
            disabledbackground=PANEL,
            fg=FG,
            disabledforeground=SOFT,
            insertbackground=FG,
            bd=0,
        )
        self.speed.pack(side="left", padx=(12, 5), ipady=7)
        self.units = self.label(settings, "", SOFT, 10)
        self.units.pack(side="left")
        for label, variable in [("H.264 conversion", self.mp4), ("Repeat", self.repeat)]:
            b = tk.Checkbutton(
                settings,
                text=label,
                variable=variable,
                font=("DejaVu Sans", 10),
                bg=BG,
                fg=FG,
                selectcolor=PANEL,
                activebackground=BG,
                activeforeground=MINT,
            )
            b.pack(side="right", padx=5)
            self.controls.append(b)
        self.hint = self.label(lane(4), "", SOFT, 10)
        self.hint.pack(side="left", pady=(0, 12))
        bar = lane(5)
        self.go = self.button(bar, "Cast selected", self.start, MINT, BG)
        self.go.pack(side="left", ipadx=12)
        self.stop_btn = self.button(bar, "Stop", self.stop, LINE, RED)
        self.stop_btn.pack(side="right")
        self.next_btn = self.button(bar, "Next   →", lambda: self.send("next"))
        self.prev_btn = self.button(bar, "←   Previous", lambda: self.send("prev"))
        self.prev_btn.pack(side="left")
        self.next_btn.pack(side="left", padx=8)
        self.prev_btn.pack_configure(padx=(10, 0))
        msg = tk.Label(
            main,
            textvariable=self.status,
            bg=BG,
            fg=MINT,
            anchor="w",
            justify="left",
            wraplength=780,
            height=2,
            font=("DejaVu Sans", 10),
        )
        msg.grid(row=6, column=0, sticky="ew", pady=(10, 0))
        for key, event in [("Left", "prev"), ("Right", "next"), ("Escape", "stop")]:
            root.bind("<" + key + ">", lambda e, k=event: self.send(k))
        self.activate(False)
        if files:
            self.add(files)
        self.scan()
        root.after(75, self.tick)

    def label(self, p, text, color, size, bold=False):
        return tk.Label(
            p,
            text=text,
            fg=color,
            bg=BG,
            anchor="w",
            font=("DejaVu Sans", size, "bold" if bold else "normal"),
        )

    def button(self, p, label, cmd, bg=PANEL, fg=FG):
        return tk.Button(
            p,
            text=label,
            command=cmd,
            fg=fg,
            bg=bg,
            activebackground=LINE,
            activeforeground=FG,
            padx=10,
            pady=7,
            font=("DejaVu Sans", 10, "bold"),
            bd=0,
            relief="flat",
            cursor="hand2",
        )

    def update_mode(self):
        frames = self.mode.get() == "Frames → video"
        manual = self.mode.get() == "Manual"
        self.speed.config(
            textvariable=self.rate if frames else self.timer,
            state="disabled" if manual or self.busy else "normal",
        )
        self.units.config(text="fps" if frames else ("hold" if manual else "seconds / slide"))
        self.hint.config(
            text=(
                "Encode photos into one temporary H.264 video. The first image sets the frame size."
                if frames
                else "Pictures stay until you advance. Videos play to the end. Escape stops casting."
                if manual
                else "The slide timer starts when the TV requests an image. Videos play to the end."
            )
        )

    def activate(self, active):
        self.busy = active
        for b in self.controls + [self.scan_btn, self.go]:
            b.config(state="disabled" if active else "normal")
        for b in [self.display, self.kind]:
            b.config(state="disabled" if active else "readonly")
        for b in (self.next_btn, self.prev_btn):
            b.config(state="normal" if active and self.mode.get() != "Frames → video" else "disabled")
        self.stop_btn.config(state="normal" if active else "disabled")
        self.update_mode()

    def scan(self):
        self.scan_btn.config(state="disabled")
        self.go.config(state="disabled")
        self.status.set("Looking for TVs on this network…")

        def run():
            try:
                self.messages.put(("found", asyncio.run(discover())))
            except Exception as e:  # noqa: BLE001 - present backend errors at the UI boundary
                self.messages.put(("error", str(e)))

        threading.Thread(target=run, daemon=True).start()

    def choose(self):
        paths = filedialog.askopenfilenames(
            title="Add pictures and video",
            filetypes=[("Images and videos", " ".join("*" + s for s in TYPES)), ("All files", "*")],
        )
        if paths:
            self.add(paths)

    def folder(self):
        path = filedialog.askdirectory(title="Add folder in numerical order")
        if path:
            self.add([path])

    def index(self):
        return next(iter(self.list.curselection()), 0)

    def add(self, paths):
        try:
            pos = len(self.items)
            self.items.extend(expand(paths))
            self.refresh_items(pos)
        except ValueError as e:
            self.status.set(str(e))

    def remove(self):
        if self.items:
            pos = self.index()
            self.items.pop(pos)
            self.refresh_items(max(0, min(pos, len(self.items) - 1)))

    def move(self, d):
        pos = self.index()
        if 0 <= pos + d < len(self.items):
            self.items[pos], self.items[pos + d] = self.items[pos + d], self.items[pos]
            self.refresh_items(pos + d)

    def refresh_items(self, pos):
        self.list.delete(0, tk.END)
        for i, item in enumerate(self.items):
            self.list.insert(tk.END, f"{i + 1:02d}    {item.name}")
        if self.items:
            self.highlight(pos)
        else:
            self.preview()

    def highlight(self, pos):
        self.list.selection_clear(0, tk.END)
        self.list.selection_set(pos)
        self.list.see(pos)
        self.preview()

    def preview(self):
        area = self.picture
        area.delete("all")
        w, h = area.winfo_width(), area.winfo_height()
        caption = "Choose files or a folder"
        placeholder = "Local preview"
        if self.items:
            path = self.items[self.index()]
            caption = path.suffix.upper()[1:] + "   ·   " + str(len(self.items)) + " items"
            if path.suffix.lower() in IMAGES:
                try:
                    with Image.open(path) as im:
                        caption = f"{im.width} × {im.height}    /    " + caption
                        im.thumbnail((max(1, w), max(1, h)))
                        self.thumb = ImageTk.PhotoImage(ImageOps.exif_transpose(im))
                        area.create_image(w / 2, h / 2, image=self.thumb)
                        placeholder = ""
                except OSError:
                    placeholder = "Preview unavailable"
            else:
                placeholder = "▶   Video"
        if placeholder:
            area.create_text(w / 2, h / 2, fill=SOFT, text=placeholder, font=("DejaVu Sans", 14))
        self.caption.config(text=caption)

    def jump(self):
        if self.busy and self.mode.get() != "Frames → video":
            self.send(self.index())

    def send(self, cmd):
        if cmd == "stop":
            self.stop()
        elif self.events and self.mode.get() != "Frames → video":
            loop, q = self.events
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(q.put_nowait, cmd)

    def start(self):
        if self.busy:
            return
        if not self.items or self.display.current() < 0:
            self.status.set("Select a TV and add media first.")
            return
        try:
            fps = float(self.rate.get()) if self.mode.get() == "Frames → video" else 0
            sec = float(self.timer.get()) if self.mode.get() == "Slideshow" else 0
            if (self.mode.get() == "Frames → video" and not fps > 0) or (
                self.mode.get() == "Slideshow" and not sec > 0
            ):
                raise ValueError
        except ValueError:
            self.status.set("Enter a positive number for the timer or frame rate.")
            return
        options = Options(sec, self.repeat.get(), fps, self.mp4.get(), self.index())
        device = self.devices[self.display.current()]
        files = self.items.copy()
        self.activate(True)
        self.status.set("Preparing media…")
        self.abort = threading.Event()

        def worker():
            def notify(msg):
                self.messages.put(("status", msg))

            async def session():
                q = asyncio.Queue()
                self.events = (asyncio.get_running_loop(), q)
                self.session = asyncio.current_task()
                if not self.abort.is_set():
                    await play(device, files, options, q, notify)

            msg = "Playback ended."
            try:
                asyncio.run(session())
            except asyncio.CancelledError:
                msg = "Session stopped."
            except Exception as e:  # noqa: BLE001 - present backend errors at the UI boundary
                msg = f"Playback error · {e or type(e).__name__}"
            finally:
                self.events = self.session = None
                self.messages.put(("done", msg))

        threading.Thread(target=worker, daemon=True).start()

    def stop(self):
        if not self.busy or self.abort.is_set():
            return
        self.abort.set()
        self.status.set("Stopping…")
        events, task = self.events, self.session
        if events and task:
            with contextlib.suppress(RuntimeError):
                events[0].call_soon_threadsafe(task.cancel)

    def close(self):
        if self.busy:
            self.closing = True
            self.stop()
        else:
            self.root.destroy()

    def tick(self):
        while not self.messages.empty():
            kind, value = self.messages.get_nowait()
            if kind == "found":
                selected = self.display.get()
                self.devices = value
                names = list(map(str, value))
                self.display.config(values=names)
                self.display.set(selected if selected in names else names[0] if names else "")
                self.activate(False)
                self.status.set(
                    "Ready. Choose media and click Cast selected."
                    if value
                    else "No TVs found. Check the TV and network, then refresh."
                )
            else:
                self.status.set(value)
                if kind in ("done", "error"):
                    self.activate(False)
                    if self.closing:
                        self.root.destroy()
                        return
                if (
                    kind == "status"
                    and value.startswith("Loading ")
                    and self.mode.get() != "Frames → video"
                ):
                    self.highlight(int(value.split()[1].split("/")[0]) - 1)
        self.root.after(75, self.tick)


def open_panel(files):
    root = tk.Tk()
    Panel(root, files)
    root.mainloop()
