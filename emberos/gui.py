"""EmberOS-Windows full GUI window using Tkinter."""

import json
import logging
import os
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit

import tkinter as tk
from tkinter import ttk, filedialog, scrolledtext

try:
    import psutil
except ImportError:
    psutil = None
import requests
from emberos.local_access import api_base, api_get, api_post

from emberos.voice import LocalTaskClient
from emberos.voice_client import VoiceProcess

ROOT_DIR = Path(__file__).resolve().parent.parent
logger = logging.getLogger("emberos.gui")

# ── Theme Definitions ────────────────────────────────────────────

THEMES = {
    "dark": {
        "bg": "#0b1933",
        "bg2": "#172c50",
        "accent": "#82c9ff",
        "text": "#f3f8ff",
        "user_bubble": "#203d66",
        "user_text": "#ffffff",
        "agent_bubble": "#0b1933",
        "agent_text": "#f3f8ff",
        "btn_bg": "#82c9ff",
        "btn_text": "#0b1933",
        "ribbon_bg": "#172c50",
        "status_bg": "#0b1933",
        "input_bg": "#172c50",
        "input_text": "#f3f8ff",
        "placeholder": "#b9cde9",
        "border": "#41618d",
    },
    "light": {
        "bg": "#e9f4ff",
        "bg2": "#ffffff",
        "accent": "#82c9ff",
        "text": "#0b1933",
        "user_bubble": "#203d66",
        "user_text": "#ffffff",
        "agent_bubble": "#e1efff",
        "agent_text": "#0b1933",
        "btn_bg": "#82c9ff",
        "btn_text": "#0b1933",
        "ribbon_bg": "#d7eaff",
        "status_bg": "#c5e1fa",
        "input_bg": "#ffffff",
        "input_text": "#0b1933",
        "placeholder": "#486383",
        "border": "#a1bfff",
    },
}


def _load_api_base() -> str:
    return api_base()


def _load_config_value(key, default=None):
    try:
        cfg_path = ROOT_DIR / "config" / "default.json"
        if cfg_path.exists():
            with open(cfg_path, "r", encoding="utf-8") as f:
                return json.load(f).get(key, default)
    except Exception:
        pass
    return default


def _save_config_value(key, value):
    try:
        cfg_path = ROOT_DIR / "config" / "default.json"
        data = {}
        if cfg_path.exists():
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        data[key] = value
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


class EmberGUI:
    """Main EmberOS GUI window."""

    def __init__(self):
        self.api_base = _load_api_base()
        self.theme_name = _load_config_value("theme", "dark")
        self.theme = THEMES.get(self.theme_name, THEMES["dark"])
        self.attached_files: list[str] = []
        self.response_queue: queue.Queue = queue.Queue()
        self.active_request = None
        self.service_task_busy = False
        self.last_escape = None
        self.voice_process = None
        self.voice_events = queue.SimpleQueue()
        self.voice_result_checks = queue.SimpleQueue()
        self.dialogue_results = queue.SimpleQueue()
        self.dialogue_id = None
        self.revision_offer = None
        self.voice_generation = 0
        self.voice_mode = "idle"
        self.voice_microphone_open = False
        self.voice_release_failed = False
        self.voice_task_at_start = None
        self.voice_query_at_start = 0
        self.last_reply = None
        self.has_snapshots = False
        self.memory_count = "?"
        self.query_revision = 0
        self.approval_id = None
        self.approval_request = None
        self.approval_generation = None
        self.approval_record_count = 0
        self.canceled_preview = None
        self.status_results = queue.SimpleQueue()
        self.maximized = False
        self._drag_x = 0
        self._drag_y = 0
        self.last_tool = ""
        self.agent_status = "Ready"
        self.model_status = "Unloaded"

        self.root = tk.Tk()
        self.root.overrideredirect(os.name == "nt")
        self.root.title("EmberOS")

        # Restore geometry
        geo = _load_config_value("gui_geometry", "900x700+100+100")
        self.root.geometry(geo)
        self.root.minsize(600, 450)

        self._build_ui()
        self.apply_theme(self.theme_name)

        # Keyboard shortcuts
        self.root.bind("<Control-q>", lambda e: self._on_close())
        self.root.bind("<Escape>", self._on_escape)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # Start update loops
        self.root.after(100, self._poll_responses)
        self.root.after(2000, self._update_ribbon)
        self.root.after(3000, self._update_status_bar)

    # ── UI Construction ──────────────────────────────────────────

    def _build_ui(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)  # chat area row

        self._build_title_bar()
        self._build_ribbon()
        self._build_chat_area()
        self._build_input_area()
        self._build_status_bar()

    def _build_title_bar(self):
        self.title_bar = tk.Frame(self.root, height=36)
        self.title_bar.grid(row=0, column=0, sticky="ew")
        self.title_bar.columnconfigure(1, weight=1)

        # Logo + title
        self.logo_label = tk.Label(self.title_bar, text="EmberOS",
                                   font=("Segoe UI", 11, "bold"), padx=10)
        self.logo_label.grid(row=0, column=0, sticky="w")

        # Spacer
        spacer = tk.Label(self.title_bar, text="")
        spacer.grid(row=0, column=1, sticky="ew")

        # Buttons
        btn_frame = tk.Frame(self.title_bar)
        btn_frame.grid(row=0, column=2, sticky="e", padx=4)

        self.theme_btn = tk.Button(btn_frame, text="Theme", width=6, bd=0,
                                   command=self._toggle_theme)
        self.theme_btn.pack(side=tk.LEFT, padx=2)

        self.max_btn = tk.Button(btn_frame, text="\u25A1", width=3, bd=0,
                                 command=self._toggle_maximize)
        if os.name == "nt":
            self.max_btn.pack(side=tk.LEFT, padx=1)

        self.close_btn = tk.Button(btn_frame, text="\u2715", width=3, bd=0,
                                   command=self._on_close)
        if os.name == "nt":
            self.close_btn.pack(side=tk.LEFT, padx=1)

        # Dragging
        if os.name == "nt":
            for w in (self.title_bar, self.logo_label, spacer):
                w.bind("<Button-1>", self._start_drag)
                w.bind("<B1-Motion>", self._on_drag)
                w.bind("<Double-Button-1>", lambda e: self._toggle_maximize())

    def _build_ribbon(self):
        self.ribbon = tk.Frame(self.root, height=24)
        self.ribbon.grid(row=1, column=0, sticky="ew")

        self.ribbon_active = tk.Label(self.ribbon, text="Active App: ...",
                                      font=("Segoe UI", 9), anchor="w", padx=8)
        self.ribbon_active.pack(side=tk.LEFT, fill=tk.X, expand=True)

        sep1 = tk.Label(self.ribbon, text="|", font=("Segoe UI", 9))
        sep1.pack(side=tk.LEFT)

        self.ribbon_tool = tk.Label(self.ribbon, text="No active tools",
                                    font=("Segoe UI", 9), padx=8)
        self.ribbon_tool.pack(side=tk.LEFT)

        sep2 = tk.Label(self.ribbon, text="|", font=("Segoe UI", 9))
        sep2.pack(side=tk.LEFT)

        self.ribbon_status = tk.Label(self.ribbon, text="Status: Ready",
                                      font=("Segoe UI", 9), padx=8)
        self.ribbon_status.pack(side=tk.LEFT)

    def _build_chat_area(self):
        self.chat = scrolledtext.ScrolledText(
            self.root, wrap=tk.WORD, state=tk.DISABLED,
            font=("Consolas", 11), bd=0, padx=8, pady=8,
        )
        self.chat.grid(row=2, column=0, sticky="nsew", padx=4, pady=2)

        # Tags for message styling
        self.chat.tag_configure("user", justify="right", foreground="#ffffff",
                                background="#203d66", lmargin1=100, rmargin=8,
                                spacing1=4, spacing3=4)
        self.chat.tag_configure("agent", justify="left", foreground="#f3f8ff",
                                background="#0b1933", lmargin1=8, rmargin=100,
                                spacing1=4, spacing3=4)
        self.chat.tag_configure("system", justify="center",
                                foreground="#888888", font=("Consolas", 9),
                                spacing1=2, spacing3=2)

    def _build_input_area(self):
        input_container = tk.Frame(self.root)
        input_container.grid(row=3, column=0, sticky="ew", padx=4, pady=2)
        input_container.columnconfigure(0, weight=1)

        # Attachment row
        attach_frame = tk.Frame(input_container)
        attach_frame.grid(row=0, column=0, sticky="ew", pady=(0, 2))

        self.attach_btn = tk.Button(attach_frame, text="\U0001F4CE Attach Files",
                                    bd=0, command=self._attach_files)
        self.attach_btn.pack(side=tk.LEFT, padx=4)

        self.attach_label = tk.Label(attach_frame, text="", font=("Segoe UI", 9))
        self.attach_label.pack(side=tk.LEFT, padx=4)

        # Text input
        self.input_box = tk.Text(input_container, height=4, wrap=tk.WORD,
                                 font=("Consolas", 11), bd=1, relief=tk.SOLID)
        self.input_box.grid(row=1, column=0, sticky="ew", padx=2)

        # Placeholder
        self._placeholder_active = True
        self.input_box.insert("1.0", "Type your message here...")
        self.input_box.bind("<FocusIn>", self._on_input_focus_in)
        self.input_box.bind("<FocusOut>", self._on_input_focus_out)
        self.input_box.bind("<Return>", self._on_enter)
        self.input_box.bind("<Shift-Return>", self._on_shift_enter)

        # Button row
        btn_row = tk.Frame(input_container)
        btn_row.grid(row=2, column=0, sticky="ew", pady=(4, 0))

        # Left side — task control
        left_btns = tk.Frame(btn_row)
        left_btns.pack(side=tk.LEFT)

        self.interrupt_btn = tk.Button(left_btns, text="Stop", bd=0,
                                       command=self._on_interrupt)
        self.interrupt_btn.pack(side=tk.LEFT, padx=2)
        self.pause_btn = tk.Button(left_btns, text="Pause", bd=0, state=tk.DISABLED,
                                   command=self._on_pause)
        self.pause_btn.pack(side=tk.LEFT, padx=2)

        self.rollback_btn = tk.Button(left_btns, text="\u21A9 Rollback", bd=0,
                                      state=tk.DISABLED, command=self._on_rollback)
        self.rollback_btn.pack(side=tk.LEFT, padx=2)

        self.cancel_btn = tk.Button(left_btns, text="Clear", bd=0,
                                    command=self._on_cancel)
        self.cancel_btn.pack(side=tk.LEFT, padx=2)

        # Right side — action
        right_btns = tk.Frame(btn_row)
        right_btns.pack(side=tk.RIGHT)

        self.send_btn = tk.Button(right_btns, text="Send \u26A1", bd=0,
                                  command=self._send_message)
        self.send_btn.pack(side=tk.LEFT, padx=2)
        self.revision_btn = tk.Button(right_btns, text="Review revision", bd=0,
                                      command=self._review_revision)

        self.approval_row = tk.Frame(input_container)
        self.approval_row.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        self.confirm_btn = tk.Button(self.approval_row, text="Confirm", bd=0,
                                     command=lambda: self._decide_preview("approve"))
        self.confirm_btn.pack(side=tk.LEFT, padx=2)
        self.reject_btn = tk.Button(self.approval_row, text="Cancel preview", bd=0,
                                    command=lambda: self._decide_preview("cancel"))
        self.reject_btn.pack(side=tk.LEFT, padx=2)
        self.recovery_number = tk.StringVar(value="1")
        self.recovery_spin = ttk.Spinbox(self.approval_row, from_=1, to=1, width=5,
                                         textvariable=self.recovery_number, state="readonly")
        self.recovery_select = tk.Button(self.approval_row, text="Select record", bd=0,
                                         command=lambda: self._decide_preview("select"))
        self.approval_row.grid_remove()

        voice_row = tk.Frame(input_container)
        voice_row.grid(row=4, column=0, sticky="ew", pady=(4, 0))
        self.voice_talk = tk.Button(voice_row, text="Talk", bd=0, command=self._talk)
        self.voice_talk.pack(side=tk.LEFT, padx=2)
        self.voice_listen = tk.Button(voice_row, text="Listen", bd=0,
                                      command=lambda: self._voice_command("listen_onset"))
        self.voice_listen.pack(side=tk.LEFT, padx=2)
        self.voice_read = tk.Button(voice_row, text="Read reply", bd=0,
                                    state=tk.DISABLED, command=self._read_reply)
        self.voice_read.pack(side=tk.LEFT, padx=2)
        self.voice_duplex = tk.Button(voice_row, text="Read & listen", bd=0, state=tk.DISABLED,
                                     command=lambda: self._voice_command("read_listen", self.last_reply))
        self.voice_duplex.pack(side=tk.LEFT, padx=2)
        self.voice_status = tk.Label(input_container, anchor="w", justify="left",
                                     text="Microphone muted.", wraplength=460)
        self.voice_status.grid(row=5, column=0, sticky="ew", padx=6)
        self.voice_transcript = tk.Text(input_container, height=2, width=1, wrap=tk.WORD,
                                        state=tk.DISABLED, bd=0)
        self.voice_transcript.grid(row=6, column=0, sticky="ew", padx=6)
        self.voice_transcript.grid_remove()

    def _build_status_bar(self):
        self.status_bar = tk.Frame(self.root, height=22)
        self.status_bar.grid(row=4, column=0, sticky="ew")

        self.status_label = tk.Label(self.status_bar, text="Status: Ready",
                                     font=("Segoe UI", 9), anchor="w", padx=8)
        self.status_label.pack(fill=tk.X)

    # ── Theme Management ─────────────────────────────────────────

    def apply_theme(self, theme_name: str):
        t = THEMES.get(theme_name, THEMES["dark"])
        self.theme = t
        self.theme_name = theme_name

        # Root
        self.root.configure(bg=t["bg"])

        # Title bar
        for w in (self.title_bar, self.logo_label):
            w.configure(bg=t["bg2"])
        self.logo_label.configure(fg=t["text"])
        for btn in (self.theme_btn, self.max_btn):
            btn.configure(bg=t["btn_bg"], fg=t["btn_text"], activebackground=t["accent"])
        self.close_btn.configure(bg="#ff8ca3", fg="#0b1933", activebackground="#ffbed0")

        # Recolor title bar spacer and button frame
        for child in self.title_bar.winfo_children():
            if isinstance(child, tk.Frame):
                child.configure(bg=t["bg2"])
            elif isinstance(child, tk.Label):
                child.configure(bg=t["bg2"], fg=t["text"])

        # Ribbon
        self.ribbon.configure(bg=t["ribbon_bg"])
        for w in (self.ribbon_active, self.ribbon_tool, self.ribbon_status):
            w.configure(bg=t["ribbon_bg"], fg=t["text"])
        for child in self.ribbon.winfo_children():
            child.configure(bg=t["ribbon_bg"])
            if isinstance(child, tk.Label):
                child.configure(fg=t["text"])

        # Chat area
        self.chat.configure(bg=t["bg2"], fg=t["text"], insertbackground=t["text"])
        self.chat.tag_configure("user", foreground=t["user_text"],
                                background=t["user_bubble"])
        self.chat.tag_configure("agent", foreground=t["agent_text"],
                                background=t["agent_bubble"])
        self.chat.tag_configure("system", foreground=t["placeholder"])

        # Input area
        input_container = self.input_box.master
        input_container.configure(bg=t["bg"])
        for child in input_container.winfo_children():
            if isinstance(child, tk.Frame):
                child.configure(bg=t["bg"])
                for nested in child.winfo_children():
                    if isinstance(nested, tk.Frame):
                        nested.configure(bg=t["bg"])

        self.input_box.configure(bg=t["input_bg"], fg=t["input_text"],
                                 insertbackground=t["text"],
                                 highlightbackground=t["border"])
        if self._placeholder_active:
            self.input_box.configure(fg=t["placeholder"])

        # Attach area
        self.attach_btn.configure(bg=t["btn_bg"], fg=t["btn_text"],
                                  activebackground=t["accent"])
        self.attach_label.configure(bg=t["bg"], fg=t["text"])

        # Buttons
        for btn in (self.pause_btn, self.rollback_btn, self.cancel_btn,
                     self.send_btn, self.revision_btn, self.voice_talk, self.voice_read,
                     self.voice_listen, self.voice_duplex, self.confirm_btn, self.reject_btn):
            btn.configure(bg=t["btn_bg"], fg=t["btn_text"],
                         activebackground=t["accent"],
                         disabledforeground="#666666")

        self.interrupt_btn.configure(bg="#ff8ca3", fg="#0b1933", activebackground="#ffbed0")
        self.voice_status.configure(bg=t["bg"], fg=t["text"])
        self.voice_transcript.configure(bg=t["bg"], fg=t["text"])

        # Status bar
        self.status_bar.configure(bg=t["status_bg"])
        self.status_label.configure(bg=t["status_bg"], fg=t["text"])

    def _toggle_theme(self):
        new_theme = "light" if self.theme_name == "dark" else "dark"
        self.apply_theme(new_theme)
        _save_config_value("theme", new_theme)

    # ── Drag / Maximize ──────────────────────────────────────────

    def _start_drag(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag(self, event):
        if self.maximized:
            return
        x = self.root.winfo_x() + event.x - self._drag_x
        y = self.root.winfo_y() + event.y - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _toggle_maximize(self):
        if self.maximized:
            self.root.state("normal")
            self.maximized = False
            self.max_btn.configure(text="\u25A1")
        else:
            self.root.state("zoomed")
            self.maximized = True
            self.max_btn.configure(text="\u25A3")

    # ── Input Handling ───────────────────────────────────────────

    def _on_input_focus_in(self, _event):
        if self._placeholder_active:
            self.input_box.delete("1.0", tk.END)
            self.input_box.configure(fg=self.theme["input_text"])
            self._placeholder_active = False

    def _on_input_focus_out(self, _event):
        text = self.input_box.get("1.0", tk.END).strip()
        if not text:
            self._placeholder_active = True
            self.input_box.insert("1.0", "Type your message here...")
            self.input_box.configure(fg=self.theme["placeholder"])

    def _on_enter(self, event):
        self._send_message()
        return "break"

    def _on_shift_enter(self, _event):
        return  # Allow default newline insertion

    def _on_escape(self, _event):
        now = time.monotonic()
        if self.last_escape is not None and now - self.last_escape <= 0.65:
            self.last_escape = None
            self._on_interrupt()
        else:
            self.last_escape = now
        return "break"

    def _get_input_text(self) -> str:
        if self._placeholder_active:
            return ""
        return self.input_box.get("1.0", tk.END).strip()

    # ── Attachments ──────────────────────────────────────────────

    def _attach_files(self):
        filetypes = [
            ("Images", "*.png *.jpg *.jpeg *.gif *.bmp *.svg"),
            ("Documents", "*.pdf *.doc *.docx *.txt *.md *.odt"),
            ("Spreadsheets", "*.xls *.xlsx *.csv *.ods"),
            ("Code", "*.py *.js *.java *.cpp *.c *.h *.rs *.go *.ts"),
            ("Archives", "*.zip *.tar *.gz *.bz2 *.7z"),
            ("All files", "*.*"),
        ]
        paths = filedialog.askopenfilenames(title="Attach Files", filetypes=filetypes)
        if paths:
            self.attached_files.extend(paths)
            self.attach_btn.configure(text="\U0001F4CE Add More")
            self.attach_label.configure(text=f"{len(self.attached_files)} files attached")

    # ── Chat Display ─────────────────────────────────────────────

    def _append_chat(self, text: str, tag: str = "agent"):
        self.chat.configure(state=tk.NORMAL)
        self.chat.insert(tk.END, text + "\n", tag)
        self.chat.configure(state=tk.DISABLED)
        self.chat.see(tk.END)

    # ── Send / Execute ───────────────────────────────────────────

    def _send_message(self):
        if (self.voice_mode in ("capture", "muting") or self.dialogue_id is not None
                or (self.active_request is not None and self.agent_status not in ("Paused", "Pause requested"))):
            return
        text = self._get_input_text()
        if not text and not self.attached_files:
            return

        # Build user message with attachments
        if self.attached_files:

            file_info = "\n".join(f"[Attached: {Path(f).name}]" for f in self.attached_files)
            user_msg = f"{text}\n{file_info}" if text else file_info
            send_text = text
        else:
            user_msg = text
            send_text = text

        # Show in chat
        ts = datetime.now().strftime("%H:%M")
        self._append_chat(f"[{ts}] You: {user_msg}", "user")

        # Clear input
        self.input_box.delete("1.0", tk.END)
        self._placeholder_active = True
        self.input_box.insert("1.0", "Type your message here...")
        self.input_box.configure(fg=self.theme["placeholder"])

        # Update status
        self.interrupt_btn.configure(state=tk.NORMAL)

        # Build payload
        payload = {"input": send_text}
        self._take_attachments(payload)

        # Send in background.
        if self.active_request is not None:
            self._start_dialogue(payload)
        else:
            self._start_query(payload)

    def _take_attachments(self, payload):
        if self.attached_files:
            payload["attached_files"] = list(self.attached_files)
            self.attached_files.clear()
            self.attach_label.configure(text="")
            self.attach_btn.configure(text="\U0001F4CE Attach Files")

    def _start_dialogue(self, payload, voice_event=None):
        if self.dialogue_id is not None:
            self.voice_status.configure(text="A dialogue is active. The task remains paused.")
            return
        if self.voice_mode == "speech":
            self._voice_command("mute")
        ident = uuid4().hex
        self.dialogue_id = ident
        self.revision_offer = None
        self.last_reply = None
        revision = self.query_revision
        voice = self.voice_generation if voice_event is not None else None
        expected = voice_event["request_id"] if voice_event is not None else self.active_request
        self._update_action_buttons()

        def request():
            result = {}
            try:
                task = self._task_client().status()
                if (task["request_id"] != expected or task["task_state"] not in ("pausing", "paused")
                        or (voice_event is not None and
                            (task["generation"] != voice_event["task_generation"]
                             or task["pause_generation"] != voice_event["pause_generation"]))):
                    raise RuntimeError("The task pause changed or is not confirmed. Check the task state.")
                fields = {**payload, "request_id": expected, "generation": task["generation"],
                          "pause_generation": task["pause_generation"], "dialogue_id": ident}
                response = api_post(f"{self.api_base}/dialogue", json=fields, timeout=600)
                data = response.json()
                if response.status_code != 200:
                    raise RuntimeError(data.get("error", "The dialogue failed."))
                if (data.get("dialogue_id") != ident or data.get("request_id") != expected
                        or data.get("generation") != task["generation"]):
                    raise RuntimeError("The dialogue identity changed.")
                result = data
                message = result["response"]
            except Exception as exc:
                message = str(exc)
            self.dialogue_results.put((ident, revision, voice, message, result))

        threading.Thread(target=request, daemon=True).start()

    def _poll_dialogue(self):
        while True:
            try:
                ident, revision, voice, message, data = self.dialogue_results.get_nowait()
            except queue.Empty:
                return
            if ident != self.dialogue_id:
                continue
            self.dialogue_id = None
            if revision != self.query_revision or (voice is not None and voice != self.voice_generation):
                self._update_action_buttons()
                continue
            self._append_chat("EmberOS: " + message, "agent")
            self.last_reply = message
            if data.get("revision_id"):
                self.service_task_busy = self.active_request is not None or data.get("task_state") == "paused"
                self.revision_offer = {"revision_id": data["revision_id"],
                                       "task_request_id": data["request_id"],
                                       "task_generation": data["generation"]}
            self._update_action_buttons()

    def _review_revision(self):
        if (self.revision_offer is None or self.active_request is not None or self.service_task_busy
                or self.dialogue_id is not None):
            return
        self._start_query(dict(self.revision_offer), "revision")

    def _start_query(self, payload, endpoint='query'):
        if self.active_request is not None or self.voice_mode in ("capture", "muting"):
            return
        if self.voice_mode == "speech":
            self._voice_command("mute")
        self.last_reply = None
        self.revision_offer = None
        self.dialogue_id = None
        if "expected_generation" not in payload:
            self._show_transcript("")
        self.approval_id = None
        self.approval_request = None
        self.canceled_preview = None
        self.query_revision += 1
        self.active_request = uuid4().hex
        self.agent_status = "Task active"
        self._update_action_buttons()
        self.last_escape = None
        payload["request_id"] = self.active_request
        self.interrupt_btn.configure(state=tk.NORMAL)
        threading.Thread(target=self._do_query, args=(payload, endpoint), daemon=True).start()

    def _do_query(self, payload: dict, endpoint):
        data = {}
        try:
            resp = api_post(
                f"{self.api_base}/{endpoint}",
                json=payload, timeout=300,
            )
            if resp.status_code == 200:
                result = resp.json()
                if not isinstance(result, dict) or result.get("request_id") != payload["request_id"]:
                    raise RuntimeError("Task ID mismatch.")
                data = result
                answer = data.get("response", "(no response)")
            else:
                answer = f"[Error {resp.status_code}] {resp.text}"
        except requests.ConnectionError:
            answer = "[Error] Cannot connect to EmberOS service. Is it running?"
        except Exception as e:
            answer = f"[Error] {e}"
        self.response_queue.put((payload["request_id"], answer, True, data))

    def _poll_responses(self):
        try:
            while True:
                target, answer, final, data = self.response_queue.get_nowait()
                if final:
                    if target != self.active_request:
                        continue
                    self.active_request = None
                    self.service_task_busy = False
                    if data.get("pending_confirmation"):
                        if target == self.canceled_preview:
                            answer = "Preview canceled."
                        elif isinstance(data.get("approval_id"), str):
                            self.approval_id = data["approval_id"]
                            self.approval_request = target
                            self.approval_generation = data["generation"]
                            self.approval_record_count = data.get("record_count", 0)
                            self.recovery_number.set("1")
                    self.last_reply = answer
                    if data.get("task_state") == "stopped":
                        self.agent_status = "Stopped"
                    elif self.approval_id:
                        self.agent_status = "Approval required"
                    else:
                        self.agent_status = "Ready" if data.get("task_state") == "completed" else "Request failed"
                else:
                    if data.get("revision") != self.query_revision:
                        continue
                    if data.get("discarded"):
                        self._invalidate_preview(data["discarded"])
                ts = datetime.now().strftime("%H:%M")
                self._append_chat(f"[{ts}] EmberOS: {answer}", "agent")
                self._update_action_buttons()
        except queue.Empty:
            pass
        self._poll_voice()
        self._poll_dialogue()
        self._poll_status_results()
        self.root.after(100, self._poll_responses)

    # ── Interrupt / Rollback / Cancel ────────────────────────────

    def _task_client(self):
        address = urlsplit(self.api_base)
        if address.hostname != "127.0.0.1" or address.port is None:
            raise RuntimeError("Voice and task controls require the local loopback service.")
        return LocalTaskClient(address.port)

    def _on_interrupt(self):
        self.dialogue_id = None
        if self.voice_mode != "idle":
            self._voice_command("mute")
        self._request_control("interrupt")

    def _on_pause(self):
        self.dialogue_id = None
        if self.voice_mode != "idle":
            self._voice_command("mute")
        action = "resume" if self.pause_btn.cget("text") == "Resume" else "pause"
        self._request_control(action)

    def _request_control(self, action):
        target = self.active_request
        revision = self.query_revision

        def request():
            discarded = None
            try:
                client = self._task_client()
                task = client.status()
                if revision != self.query_revision:
                    return
                if not task["busy"]:
                    if action != "interrupt" or task["last_task"] is None or not task["has_preview"]:
                        raise RuntimeError("No active task.")
                    task = task["last_task"]
                    control = "discard_preview"
                else:
                    control = action
                if target is not None and task["request_id"] != target:
                    raise RuntimeError("No matching task.")
                if not client.control(control, task, None):
                    raise RuntimeError("Task state changed.")
                if control == "discard_preview":
                    discarded = task["request_id"]
                message = {"interrupt": "Stop requested.", "pause": "Pause requested.",
                           "resume": "Resume requested.", "discard_preview": "Preview canceled."}[control]
            except Exception:
                message = "The service did not confirm the control."
            self.response_queue.put((target, message, False,
                                     {"revision": revision, "discarded": discarded}))

        threading.Thread(target=request, daemon=True).start()

    def _on_rollback(self):
        if self.active_request is not None or self.voice_mode in ("capture", "muting"):
            return
        self._start_query({"action": "rollback"}, "control")

    def _on_cancel(self):
        self.input_box.delete("1.0", tk.END)
        self.attached_files.clear()
        self.attach_label.configure(text="")
        self.attach_btn.configure(text="\U0001F4CE Attach Files")
        self._placeholder_active = True
        self.input_box.insert("1.0", "Type your message here...")
        self.input_box.configure(fg=self.theme["placeholder"])

    def _invalidate_preview(self, target):
        if target is None or target not in (self.active_request, self.approval_request):
            return
        self.canceled_preview = target
        if self.approval_request == target:
            self.approval_id = None
            self.approval_request = None

    def _decide_preview(self, decision):
        if self.approval_id is None or self.active_request is not None or self.voice_mode in ("capture", "muting"):
            return
        payload = {"decision": decision, "approval_id": self.approval_id,
                   "preview_request_id": self.approval_request,
                   "preview_generation": self.approval_generation}
        if decision == "select":
            try:
                index = int(self.recovery_number.get())
            except ValueError:
                return
            if not 1 <= index <= self.approval_record_count:
                return
            payload["file_index"] = index
            label = "Select recovery record"
        else:
            label = "Confirm" if decision == "approve" else "Cancel preview"
        self._append_chat("You: " + label, "user")
        self._start_query(payload, "approval")

    def _update_action_buttons(self):
        busy = self.active_request is not None
        blocked = busy or self.voice_mode in ("capture", "muting")
        can_send = (self.voice_mode not in ("capture", "muting") and self.dialogue_id is None
                    and (not busy or self.agent_status in ("Paused", "Pause requested")))
        self.send_btn.configure(state=tk.NORMAL if can_send else tk.DISABLED)
        if self.revision_offer is None:
            self.revision_btn.pack_forget()
        else:
            self.revision_btn.pack(side=tk.LEFT, padx=2)
            self.revision_btn.configure(state=tk.DISABLED if blocked or self.dialogue_id or self.service_task_busy
                                        else tk.NORMAL)
        self.attach_btn.configure(state=tk.DISABLED if self.voice_mode in ("capture", "muting") else tk.NORMAL)
        self.rollback_btn.configure(state=tk.NORMAL if self.has_snapshots and not blocked else tk.DISABLED)
        if self.approval_id is None:
            self.approval_row.grid_remove()
        else:
            self.approval_row.grid()
            for button in (self.confirm_btn, self.reject_btn):
                button.configure(state=tk.DISABLED if blocked else tk.NORMAL)
            if self.approval_record_count > 1:
                self.recovery_spin.configure(to=self.approval_record_count,
                                             state="disabled" if blocked else "readonly")
                self.recovery_spin.pack(side=tk.LEFT, padx=2)
                self.recovery_select.configure(state=tk.DISABLED if blocked else tk.NORMAL)
                self.recovery_select.pack(side=tk.LEFT, padx=2)
            else:
                self.recovery_spin.pack_forget()
                self.recovery_select.pack_forget()
        self.pause_btn.configure(state=tk.NORMAL if busy and self.agent_status != "Stopping" else tk.DISABLED)
        if not busy:
            self.pause_btn.configure(text="Pause")
        self.voice_talk.configure(
            text=("Mute microphone" if self.voice_microphone_open else
                  "Cancel voice request" if self.voice_mode == "capture" else "Talk"),
            state=tk.DISABLED if self.voice_mode == "muting" else tk.NORMAL)
        self.voice_listen.configure(state=tk.NORMAL if self.voice_mode == "idle" else tk.DISABLED)
        self.voice_duplex.configure(state=tk.NORMAL if self.voice_mode == "idle" and self.last_reply else tk.DISABLED)
        self.voice_read.configure(
            text="Silence" if self.voice_mode == "speech" else "Read reply",
            state=tk.NORMAL if self.voice_mode == "speech" or
            (self.voice_mode == "idle" and self.last_reply) else tk.DISABLED)

    def _show_transcript(self, text):
        self.voice_transcript.configure(state=tk.NORMAL)
        self.voice_transcript.delete("1.0", tk.END)
        if text:
            self.voice_transcript.insert("1.0", "Recognized speech: " + text)
        self.voice_transcript.configure(state=tk.DISABLED)
        if text:
            self.voice_transcript.grid()
        else:
            self.voice_transcript.grid_remove()

    def _set_voice_state(self, mode, message, microphone_open=False):
        self.voice_mode = mode
        self.voice_microphone_open = microphone_open
        self.voice_status.configure(text=message)
        self._update_action_buttons()

    def _talk(self):
        self._voice_command("mute" if self.voice_mode == "capture" else "listen")

    def _read_reply(self):
        self._voice_command("mute" if self.voice_mode == "speech" else "speak", self.last_reply)

    def _start_voice(self):
        if self.voice_process is not None and self.voice_process.process.poll() is None:
            return
        self._close_voice()
        self.voice_release_failed = False
        port = self._task_client().port
        self.voice_process = VoiceProcess(
            port, lambda process, event: self.voice_events.put((process, event)))

    def _voice_command(self, action, message=None):
        self._show_transcript("")
        try:
            if action != "mute":
                self._start_voice()
            if self.voice_process is None:
                return
            self.voice_generation += 1
            self.voice_task_at_start = self.active_request or self.approval_request
            self.voice_query_at_start = self.query_revision
            command = {"action": action, "generation": self.voice_generation,
                       "request_id": self.voice_task_at_start,
                       "text": message[:400] if message else None}
            mode, status = {
                "listen": ("capture", "Prepare microphone. Wait for the prompt."),
                "listen_onset": ("capture", "Prepare microphone. Wait for the prompt."),
                "read_listen": ("capture", "Prepare echo cancellation. Wait for the prompt."),
                "speak": ("speech", "Microphone muted. Prepare local speech."),
                "mute": ("muting", "Mute requested."),
            }[action]
            self._set_voice_state(mode, status)
            process = self.voice_process
            generation = self.voice_generation
            process.send(command)
            if action == "mute":
                self.root.after(3000, lambda: self._check_mute(process, generation))
        except Exception:
            self._close_voice()
            self._set_voice_state("idle", "Voice unavailable. Check the local installation.")

    def _check_mute(self, process, generation):
        if (process is self.voice_process and generation == self.voice_generation
                and self.voice_mode == "muting"):
            self._close_voice()
            self._set_voice_state("idle", "Audio process closed. Check task status.")

    def _poll_voice(self):
        while True:
            try:
                process, event = self.voice_events.get_nowait()
            except queue.Empty:
                break
            if process is not self.voice_process:
                continue
            if event is None:
                self._close_voice()
                message = ("Audio process closed after a device release failure." if self.voice_release_failed
                           else "Voice unavailable. Check the local installation and audio device.")
                self._set_voice_state("idle", message)
                self.voice_release_failed = False
                continue
            if (event.get("generation") != self.voice_generation
                    or event.get("mode") not in ("idle", "capture", "speech")
                    or not isinstance(event.get("message"), str)):
                continue
            if event.get("event") == "fatal":
                self.voice_release_failed = True
                self._set_voice_state("muting", event["message"])
                continue
            self._set_voice_state(event["mode"], event["message"],
                                  event.get("microphone_open") is True)
            if event.get("event") == "speech_onset":
                self.last_reply = None
                self.dialogue_id = None
                self.revision_offer = None
                self._update_action_buttons()
            if event.get("event") == "result":
                expected = self.voice_task_at_start
                revision = self.voice_query_at_start
                if (revision != self.query_revision
                        or expected != (self.active_request or self.approval_request)
                        or (expected is not None and event.get("request_id") != expected)):
                    continue
                threading.Thread(target=self._check_voice_result,
                                 args=(process, event, expected, revision), daemon=True).start()

        while True:
            try:
                process, event, expected, revision = self.voice_result_checks.get_nowait()
            except queue.Empty:
                break
            if (process is not self.voice_process or event["generation"] != self.voice_generation
                    or revision != self.query_revision
                    or expected != (self.active_request or self.approval_request)):
                continue
            self._show_transcript(event.get("transcript") or "")
            if event.get("invalidate_preview"):
                self._invalidate_preview(event.get("request_id"))
            draft = event.get("draft")
            if draft:
                if event.get("pause_generation") is not None:
                    self._append_chat("You: " + draft, "user")
                    payload = {"input": draft, "voice": True}
                    if self.dialogue_id is None:
                        self._take_attachments(payload)
                    self._start_dialogue(payload, event)
                elif not self.active_request and not self._get_input_text():
                    self._append_chat("You: " + draft, "user")
                    payload = {"input": draft, "voice": True,
                               "expected_generation": event["observed_generation"]}
                    self._take_attachments(payload)
                    self._start_query(payload)
                elif not self._get_input_text():
                    self._placeholder_active = False
                    self.input_box.delete("1.0", tk.END)
                    self.input_box.insert("1.0", draft)
                    self.input_box.configure(fg=self.theme["input_text"])
                    self.input_box.focus_set()
                else:
                    self.voice_status.configure(text="The message box has text. Clear it before you dictate again.")
            self._update_action_buttons()

    def _check_voice_result(self, process, event, expected, revision):
        try:
            task = self._task_client().status()
            target = task if task["busy"] else task["last_task"]
            if target is None:
                matches = event.get("request_id") is None and event.get("task_generation") is None
            else:
                matches = (target["request_id"] == event.get("request_id")
                           and type(event.get("task_generation")) is int
                           and target["generation"] == event["task_generation"])
            if event.get("pause_generation") is not None:
                matches = (matches and task["busy"]
                           and task["pause_generation"] == event["pause_generation"]
                           and task["task_state"] in ("pausing", "paused"))
            if matches:
                self.voice_result_checks.put((process, event, expected, revision))
        except (OSError, ValueError, RuntimeError):
            pass

    def _close_voice(self):
        process = self.voice_process
        if process is not None:
            self.voice_process = None
            self.voice_generation += 1
            process.close()

    def _poll_status_results(self):
        while True:
            try:
                task = self.status_results.get_nowait()
            except queue.Empty:
                return
            self.service_task_busy = bool(task.get("busy"))
            self.has_snapshots = bool(task.get("has_snapshots"))
            selection = task.get("configured_model_family")
            self.model_status = task.get("active_model_family") or (f"{selection} (unloaded)" if selection else "Unloaded")
            if task.get("memory_entries") is not None:
                self.memory_count = task["memory_entries"]
            if self.active_request == task.get("request_id") and self.active_request:
                state = task.get("task_state")
                self.pause_btn.configure(text="Resume" if state in ("pausing", "paused") else "Pause")
                self.agent_status = {"paused": "Paused", "pausing": "Pause requested",
                                     "stopping": "Stopping"}.get(state, "Task active")
            self._update_action_buttons()

    # ── Ribbon / Status Updates ──────────────────────────────────

    def _update_ribbon(self):
        self.ribbon_active.configure(text="Desktop access requires permission")

        # Tool
        tool_text = f"Tool: {self.last_tool}" if self.last_tool else "No active tools"
        self.ribbon_tool.configure(text=tool_text)

        # Status
        self.ribbon_status.configure(text=f"Status: {self.agent_status}")

        self.root.after(2000, self._update_ribbon)

    def _update_status_bar(self):
        metrics = "CPU and RAM status unavailable"
        if psutil is not None:
            try:
                metrics = (f"CPU: {psutil.cpu_percent(interval=0):.0f}%  •  "
                           f"RAM: {psutil.virtual_memory().percent:.0f}%")
            except (OSError, psutil.Error):
                pass
        self.status_label.configure(
            text=f"Status: {self.agent_status}  •  Model: {self.model_status}  •  {metrics}  •  "
                 f"Memory: {self.memory_count} conversations")

        def fetch():
            try:
                response = api_get(f"{self.api_base}/status", timeout=2)
                if response.ok:
                    task = response.json()
                    if isinstance(task, dict):
                        self.status_results.put(task)
            except requests.RequestException:
                pass
        threading.Thread(target=fetch, daemon=True).start()
        self.root.after(3000, self._update_status_bar)

    # ── Window Close ─────────────────────────────────────────────

    def _on_close(self):
        self._close_voice()
        try:
            geo = self.root.geometry()
            _save_config_value("gui_geometry", geo)
        except Exception:
            pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    gui = EmberGUI()
    gui.run()


if __name__ == "__main__":
    main()
