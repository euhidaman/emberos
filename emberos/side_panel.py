"""A narrow view of the same desktop session, requests and approvals."""

import queue
import shutil
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from tkinter import font as tkfont

import psutil

from .desktop_control import draw_flame, work_area


BG, CARD, LINE = "#181b21", "#22262e", "#343a45"
TEXT, MUTED, MINT, BLUE = "#f4f7fe", "#b1bdd1", "#64dfb4", "#316cef"


def _space(value):
    return f"{value / (1 << 30):,.1f} GiB"


def computer_checks():
    """Read only device totals. Do not inspect individual applications."""
    try:
        ram = psutil.virtual_memory()
        yield "Memory", f"{ram.percent:.0f}% in use  ·  {_space(ram.available)} available", ram.percent
    except (OSError, psutil.Error, NotImplementedError):
        yield "Memory", "No data available", None
    try:
        disk = shutil.disk_usage(Path.home())
        used = 100 * disk.used / disk.total if disk.total else None
        yield "Home drive", f"{_space(disk.free)} free of {_space(disk.total)}", used
    except (OSError, NotImplementedError):
        yield "Home drive", "No data available", None
    try:
        cpu = psutil.cpu_percent(interval=1)
        yield "Processor", f"{cpu:.0f}% in use over the last second", cpu
    except (OSError, psutil.Error, NotImplementedError):
        yield "Processor", "No data available", None


def _measure(results):
    start = time.monotonic()
    try:
        for row in computer_checks():
            results.put(row)
    finally:
        results.put(time.monotonic() - start)


def _rounded(canvas, x, y, right, bottom, radius, color):
    r = min(radius, (right - x) / 2, (bottom - y) / 2)
    canvas.create_polygon(x+r, y, right-r, y, right, y, right, y+r,
                          right, bottom-r, right, bottom, right-r, bottom,
                          x+r, bottom, x, bottom, x, bottom-r, x, y+r, x, y,
                          smooth=True, splinesteps=24, fill=color, outline="")


def approval_key(gui):
    return gui.task_epoch, gui.approval_request, gui.approval_generation, gui.approval_id


class SidePanel:
    def __init__(self, gui):
        self.gui = gui
        self.window = win = tk.Toplevel(gui.root, bg=BG)
        win.withdraw()
        win.title("EmberOS")
        win.protocol("WM_DELETE_WINDOW", self.details)
        win.bind("<Escape>", self._escape)
        win.bind("<F7>", lambda event: self.details())
        self.visible = False
        self.checks = []
        self.refresh_job = None
        self.check_summary = None
        self.measuring = False
        self.request = self.review = None
        self.question = ""
        self.font = tkfont.Font(win, family=gui.font_family, size=11)
        self.bold = tkfont.Font(win, family=gui.font_family, size=11, weight="bold")
        self.small = tkfont.Font(win, family=gui.font_family, size=10)
        self.unit = self.font.metrics("linespace")
        self._layout()
        self._answer("Start here",
                     "Check memory, drive space and processor use.\n\n"
                     "Or pick a folder to group related text files. "
                     "You can check the plan before any files move.")

    def _button(self, parent, label, command, primary=False):
        button = tk.Button(parent, text=label, font=self.bold if primary else self.font,
                           foreground=TEXT, background=BLUE if primary else LINE,
                           activebackground="#477ff6", activeforeground=TEXT,
                           disabledforeground="#8994a6", padx=10, pady=6, relief="flat",
                           highlightthickness=1, highlightbackground=BG, highlightcolor=MINT,
                           borderwidth=0, command=command, cursor="hand2")
        button.bind("<Return>", lambda event: button.invoke())
        return button

    def _layout(self):
        win = self.window
        header = tk.Frame(win, bg=BG)
        header.pack(fill="x", padx=16, pady=10)
        logo = tk.Canvas(header, width=32, height=34, highlightthickness=0)
        logo.pack(side="left")
        draw_flame(logo, 30, BG, BLUE, TEXT)
        tk.Label(header, text="EmberOS", font=(self.gui.font_family, 15, "bold"),
                 bg=BG, fg=TEXT).pack(side="left", padx=7)
        self._button(header, "Full view", self.details).pack(side="right")
        self.new = self._button(header, "New chat", self.gui.new_btn.invoke)
        self.new.pack(side="right", padx=6)
        tk.Frame(win, bg=LINE, height=1).pack(fill="x")
        self.status = tk.Label(win, font=self.small, fg=MUTED, bg=BG, anchor="w")
        self.status.pack(side="bottom", fill="x", padx=16, pady=(4, 10))
        composer = tk.Frame(win, bg=CARD, padx=6, pady=6)
        composer.pack(side="bottom", fill="x", padx=16, pady=(8, 0))
        self.send = self._button(composer, "Send", self._send, True)
        self.send.pack(side="right")
        self.talk = self._button(composer, "Talk", self._talk)
        self.talk.pack(side="right", padx=4)
        self.entry = tk.Entry(composer, bg=CARD, fg=TEXT, insertbackground=TEXT,
                              font=self.font, relief="flat", width=8, highlightthickness=0)
        self.entry.pack(side="left", padx=7, fill="x", expand=True)
        self.entry.bind("<Return>", lambda event: self._send())
        self.hint = tk.Label(self.entry, text="Ask EmberOS…", bg=CARD, fg=MUTED, font=self.font)
        self.hint.bind("<Button-1>", lambda event: self.entry.focus_set())
        self.entry.bind("<FocusIn>", lambda event: self.hint.place_forget())
        self.entry.bind("<FocusOut>", self._placeholder)
        self._placeholder()
        self.actions = tk.Frame(win, bg=BG)
        self.actions.pack(side="bottom", fill="x", padx=16, pady=4)
        self.check = self._button(self.actions, "Check computer", self._check)
        self.choose = self._button(self.actions, "Group files…", self._choose)
        self.undo = self._button(self.actions, "Undo…", self._undo)
        self.confirm = self._button(self.actions, "Confirm", lambda: self._decide(True), True)
        self.cancel = self._button(self.actions, "Cancel", lambda: self._decide(False))
        self.stop = self._button(self.actions, "Stop", self.gui.interrupt_btn.invoke)
        self._actions()
        self.lines = 2
        self.board = tk.Canvas(win, bg=BG, highlightthickness=0, height=1)
        self.board.pack(fill="x", padx=16)
        self.board.bind("<Configure>", self._draw)
        card = tk.Frame(win, bg=CARD, highlightthickness=1, highlightbackground="#37588a")
        card.pack(fill="x", padx=16, pady=(0, 12))
        self.title = tk.Label(card, font=self.bold, bg=CARD, fg=TEXT, anchor="w")
        self.title.pack(fill="x", padx=13, pady=(12, 6))
        area = tk.Frame(card, bg=CARD)
        area.pack(fill="both", expand=True, padx=(14, 6), pady=(0, 12))
        self.output = tk.Text(area, height=2, width=10, font=self.font, wrap="word",
                              spacing3=5, relief="flat", bg=CARD, fg="#d6e0f1",
                              selectbackground=BLUE, highlightthickness=0)
        self.scroll = tk.Scrollbar(area, command=self.output.yview, width=10,
                                   bg=LINE, troughcolor=CARD, highlightthickness=0)
        self.output.configure(yscrollcommand=self._scroll)
        self.output.pack(side="left", fill="both", expand=True)
        win.bind("<Configure>", self._resize, add=True)

    def _scroll(self, first, last):
        if float(first) <= 0 and float(last) >= 1:
            self.scroll.pack_forget()
        else:
            self.scroll.pack(side="right", fill="y", before=self.output)
            self.scroll.set(first, last)

    def _placeholder(self, event=None):
        if not self.entry.get():
            self.hint.place(x=0, rely=0.5, anchor="w")

    def _resize(self, event):
        if event.widget is self.window:
            self._draw()

    def _draw(self, event=None):
        c = self.board
        w, line = c.winfo_width(), self.unit
        if w < 80:
            return
        c.delete("all")
        h = line + 20
        top = 12
        for text, right in (("Hi. How can I help?", False), (self.question, True)):
            if not text:
                continue
            text = " ".join(text.split())[:160]
            while self.font.measure(text) > w - 38 and len(text) > 1:
                text = text[:-2] + "…"
            width = self.font.measure(text) + 26
            x = w - width if right else 0
            _rounded(c, x, top, x + width, top + h, 14, BLUE if right else CARD)
            c.create_text(x+13, top+h/2, text=text, fill=TEXT, anchor="w", font=self.font)
            top += h + 10
        row = 2 * line + 26
        show_meters = self.checks and self.window.winfo_height() >= top + row*3 + 380
        if show_meters:
            _rounded(c, 0, top, w, top + len(self.checks)*row, 16, CARD)
            for name, label, value in self.checks:
                y = top + 12
                if value is not None:
                    c.create_oval(14, y, 32, y+18, fill=MINT, outline="")
                    c.create_line(19, y+9, 22, y+12, 28, y+6, width=2, fill=BG)
                    _rounded(c, 45, top+row-11, w-16, top+row-7, 2, LINE)
                    if value > 0:
                        _rounded(c, 45, top+row-11, 45+(w-61)*min(1, value/100), top+row-7, 2, "#629aff")
                c.create_text(45, y, text=name, anchor="nw", font=self.bold, fill=TEXT)
                c.create_text(45, y+line, text=label, anchor="nw", font=self.small, fill=MUTED)
                top += row
            top += 12
        c.configure(height=top)
        if self.check_summary and bool(show_meters) != self.check_summary[0]:
            _, summary = self.check_summary
            self.check_summary = (bool(show_meters), summary)
            self._text("No files or apps changed. Select Group files to compare documents in a folder."
                       if show_meters else summary)
        available = self.window.winfo_height() - top - 260
        self.output.configure(height=max(2, min(self.lines, available // (line + 5))))

    def show(self):
        win = self.window
        area = work_area(self.gui.root, self.gui.root.winfo_pointerxy())
        left, top, right, bottom = area or (0, 0, win.winfo_screenwidth(), win.winfo_screenheight())
        width = min(right-left-16, max(448, self.font.measure("M") * 36))
        height = min(bottom-top-86, 52*self.unit)
        win.minsize(min(404, width), min(480, height))
        win.geometry(f"{width}x{height}+{max(0, right-width-14)}+{max(0, top+38)}")
        if self.visible:
            win.lift()
            return
        self.visible = True
        self.gui.compact.hide()
        self.gui.root.withdraw()
        win.deiconify()
        win.lift()
        self._refresh()

    def details(self):
        self.visible = False
        if self.refresh_job is not None:
            self.window.after_cancel(self.refresh_job)
            self.refresh_job = None
        self.window.withdraw()
        self.gui._expand_task()
        self.gui.compact.show()

    def new_chat(self):
        self.review = self.request = self.check_summary = None
        self.question = ""
        self.checks.clear()
        self._answer("New chat", "What would you like to do?")
        self._actions()

    def _talk(self):
        self.details()
        self.gui._talk()

    def _escape(self, event):
        if str(self.gui.interrupt_btn["state"]) == "normal":
            self.gui.interrupt_btn.invoke()
        else:
            self.details()

    def _actions(self):
        for button in self.actions.pack_slaves():
            button.pack_forget()
        if self.request:
            buttons = (self.stop,)
        elif self.review:
            buttons = (self.cancel, self.confirm)
        else:
            buttons = (self.check, self.choose, self.undo)
        for button in buttons:
            button.pack(side="left", padx=(0, 4), fill="x", expand=True)

    def _refresh(self):
        if not self.visible:
            return
        gui = self.gui
        if self.review and self.review != approval_key(gui):
            self.review = None
            self._answer("Preview expired", "Open Full view to check the latest request.")
            self._actions()
        if self.request and self.request != gui.active_request:
            self.request = None
            self._answer("Check the request", "Open Full view for the latest status.")
            self._actions()
        ready = not self.measuring and not gui._compact_blocker() and not gui.voice_reviews
        self.new.configure(state="normal" if ready else "disabled")
        self.talk.configure(state="normal" if ready or gui.voice_microphone_open else "disabled")
        self.check.configure(state="disabled" if self.measuring or gui.conversation_pending else "normal")
        for button in (self.choose, self.send, self.undo):
            enabled = ready and (button != self.undo or str(gui.rollback_btn["state"]) == "normal")
            button.configure(state="normal" if enabled else "disabled")
        self.confirm.configure(state=gui.confirm_btn["state"])
        self.cancel.configure(state=gui.reject_btn["state"])
        self.stop.configure(state=gui.interrupt_btn["state"])
        label = "Local service connected" if gui.service_connected else "Local service unavailable"
        if gui.voice_reviews or (gui.approval_id and not self.review):
            label = "Open Full view to review the current request."
        elif gui.voice_microphone_open:
            label = "Microphone on"
        self.status.configure(text=label)
        self.refresh_job = self.window.after(200, self._refresh)

    def _answer(self, title, text):
        self.check_summary = None
        self.title.configure(text=title)
        self._text(text)
        self._draw()

    def _text(self, text):
        self.lines = sum(1 + self.font.measure(line[:1024]) // max(200, self.board.winfo_width() - 52)
                         for line in text.splitlines()[:40]) + 1
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("1.0", text)
        self.output.yview_moveto(0)
        self.output.configure(state="disabled")

    def _check(self):
        if self.measuring or self.request or self.review:
            return
        self.question = "Check my computer."
        self.measuring = True
        self.checks.clear()
        self._answer("Computer check", "EmberOS will measure processor use for one second.")
        results = queue.SimpleQueue()
        threading.Thread(target=_measure, args=(results,), daemon=True).start()
        self._read_check(results)

    def _read_check(self, results):
        while not results.empty():
            item = results.get()
            if isinstance(item, float):
                self.measuring = False
                summary = [f"{name}  ·  {label}" for name, label, _ in self.checks]
                report = "\n".join(summary) or "No data available"
                self._answer(f"Computer check  ·  {item:.1f} s", report)
                self.check_summary = (False, report)
                self._draw()
                return
            self.checks.append(item)
            self._draw()
        self.window.after(60, self._read_check, results)

    def _ready(self):
        return not (self.measuring or self.request or self.review
                    or self.gui._compact_blocker() or self.gui.voice_reviews)

    def _choose(self):
        if not self._ready():
            return
        folder = filedialog.askdirectory(parent=self.window, mustexist=True,
                                          title="Choose a folder to compare text and Markdown files")
        if folder and self._ready():
            self.gui._append_chat(f"Group related text files in {folder}", "user")
            self.gui._start_query({"steps": [{"id": "1", "depends_on": [], "tool": "organize_folder",
                                              "params": {"folder": folder, "by_content": True,
                                                         "preview_only": False}}]}, "operations")
            self._track("Group these files.")

    def _send(self):
        text = self.entry.get().strip()
        if text and self._ready() and self.gui._send_message(compact_text=text):
            self.entry.delete(0, "end")
            self._track(text)

    def _undo(self):
        if self._ready():
            self.gui.rollback_btn.invoke()
            self._track("Undo that.")

    def _track(self, question):
        if self.gui.active_request:
            self.request = self.gui.active_request
            self.question = question
            self.review = None
            self._answer("Request sent", "EmberOS will show the result here.")
            self._actions()

    def reply(self, target, answer, state):
        if target != self.request:
            return
        self.request = None
        self.review = approval_key(self.gui) if self.gui.approval_id else None
        title = "Check this first" if self.review else {
            "completed": "Result", "stopped": "Stopped",
        }.get(state, "Check the request")
        if self.review and self.gui.approval_record_count > 1:
            title = "Undo all changes?"
            answer = "To choose one record, open Full view.\n" + answer
        self._answer(title, answer)
        self._actions()

    def _decide(self, approve):
        if self.review and self.review == approval_key(self.gui):
            button = self.gui.confirm_btn if approve else self.gui.reject_btn
            button.invoke()
            self._track(self.question)
