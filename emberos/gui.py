"""Portable EmberOS desktop and task controls."""

import json
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit

try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext, font as tkfont
except ImportError:
    if __name__ == "__main__":
        sys.exit("The portable desktop requires Python 3.11 with Tk.")
    raise
from emberos.desktop_control import (CompactControl, TaskEvents, dialogue_matches, escape_sequence,
                                     progress_view, flame_icon, draw_flame, style_button, file_reference,
                                     submit_task, observe_submission, current_task_reply, current_preview_reply, control_target,
                                     task_can_stop)

import requests
from emberos.local_access import api_base, api_get, api_post
from emberos.memory import export_memory_pages

from emberos.voice import LocalTaskClient
from emberos.voice_client import VoiceProcess

ROOT_DIR = Path(__file__).resolve().parent.parent

# ── Theme Definitions ────────────────────────────────────────────

THEMES = {
    "light": {
        "bg": "#f1f5fb",
        "bg2": "#ffffff",
        "accent": "#2463d9",
        "text": "#172b4d",
        "user_bubble": "#e0edff",
        "user_text": "#172b4d",
        "agent_bubble": "#ffffff",
        "agent_text": "#172b4d",
        "btn_bg": "#245bd5",
        "btn_text": "#ffffff",
        "ribbon_bg": "#e5eefb",
        "status_bg": "#f1f5fb",
        "input_bg": "#ffffff",
        "input_text": "#172b4d",
        "placeholder": "#536783",
        "border": "#c8d7e9",
        "hover": "#dce9fc",
        "primary_hover": "#174abd",
        "stop_bg": "#fbe8ec",
        "stop_text": "#9c2440",
        "stop_hover": "#f6d1db",
        "disabled": "#e3e9f2",
        "flame": "#3276ef",
        "flame_inner": "#a7d0ff",
    },
    "dark": {
        "bg": "#142137",
        "bg2": "#1b2b44",
        "accent": "#a5cdff",
        "text": "#eef5ff",
        "user_bubble": "#29476e",
        "user_text": "#f4f8ff",
        "agent_bubble": "#1b2b44",
        "agent_text": "#eef5ff",
        "btn_bg": "#3268de",
        "btn_text": "#ffffff",
        "ribbon_bg": "#223952",
        "status_bg": "#142137",
        "input_bg": "#1b2b44",
        "input_text": "#eef5ff",
        "placeholder": "#afc3df",
        "border": "#425b7b",
        "hover": "#304b70",
        "primary_hover": "#285ac3",
        "stop_bg": "#512c42",
        "stop_text": "#ffcad6",
        "stop_hover": "#69374e",
        "disabled": "#263951",
        "flame": "#78b5ff",
        "flame_inner": "#d3e7ff",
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


class MemoryPanel:
    """Explicit source controls in the expanded portable desktop."""

    def __init__(self, owner, *, suggestions=False):
        self.owner = owner
        self.window = tk.Toplevel(owner.root)
        self.window.title("Local memory and suggestions")
        self.window.geometry("760x580")
        self.window.minsize(540, 420)
        self.window.configure(bg=owner.theme["bg"])
        self.window.bind("<Escape>", owner._on_escape)
        self.window.bind("<KeyRelease-Escape>", owner._release_escape)
        self.source = tk.StringVar(value="conversations")
        self.status = tk.StringVar(value="Select a source.")
        self.days = tk.StringVar(value="0")
        self.query = tk.StringVar()
        self.record_id = tk.StringVar()
        self.suggestion_id = self.ready_suggestion = self.recovery_id = None
        self.cursor = self.revision = None
        self.view_generation = 0
        self.pending = False
        self.results = queue.SimpleQueue()
        self.buttons = []

        controls = tk.Frame(self.window, bg=owner.theme["bg"])
        controls.pack(fill=tk.X, padx=12, pady=8)
        tk.Label(controls, text="Source", bg=owner.theme["bg"], fg=owner.theme["text"]).grid(row=0, column=0)
        self.picker = ttk.Combobox(controls, textvariable=self.source, state="readonly",
                                   values=("conversations", "notes"), width=16)
        self.picker.grid(row=0, column=1, padx=4)
        self.picker.bind("<<ComboboxSelected>>", self._source_changed)
        self._button(controls, "Refresh", self._refresh, 0, 2)
        self._button(controls, "Enable consent", lambda: self._change("consent", enabled=True), 0, 3)
        self._button(controls, "Revoke consent", lambda: self._change("consent", enabled=False), 0, 4)
        tk.Label(controls, text="Retention days", bg=owner.theme["bg"], fg=owner.theme["text"]).grid(row=1, column=0)
        tk.Entry(controls, textvariable=self.days, width=8).grid(row=1, column=1, sticky="w", padx=4)
        self._button(controls, "Apply retention", self._retention, 1, 2)
        self._button(controls, "Remove source", lambda: self._remove(self.source.get()), 1, 3)
        self._button(controls, "Remove all", lambda: self._remove("all"), 1, 4)
        tk.Label(controls, text="Record ID", bg=owner.theme["bg"], fg=owner.theme["text"]).grid(row=2, column=0)
        tk.Entry(controls, textvariable=self.record_id, width=10).grid(row=2, column=1, sticky="w")
        self._button(controls, "Schedule suggestion", self._schedule_suggestion, 2, 2)
        self._button(controls, "Review suggestion", self._suggestion_status, 2, 3)
        self._button(controls, "Cancel suggestion", self._cancel_suggestion, 2, 4)
        tk.Label(controls, text="Optional request", bg=owner.theme["bg"], fg=owner.theme["text"]).grid(row=3, column=0)
        self.suggestion_request = tk.Text(controls, height=2, width=24, wrap=tk.WORD,
                                          bg=owner.theme["bg2"], fg=owner.theme["text"],
                                          insertbackground=owner.theme["text"])
        self.suggestion_request.grid(row=3, column=1, columnspan=3, sticky="ew")
        self._button(controls, "Accept suggestion", self._accept_suggestion, 3, 4)
        self._button(controls, "Review note recovery", self._review_note_recovery, 4, 2)
        self._button(controls, "Restore note", self._restore_note, 4, 3)
        tk.Label(self.window, textvariable=self.status, wraplength=710, justify=tk.LEFT,
                 bg=owner.theme["bg"], fg=owner.theme["text"]).pack(fill=tk.X, padx=12, pady=6)
        search = tk.Frame(self.window, bg=owner.theme["bg"])
        search.pack(fill=tk.X, padx=12)
        tk.Label(search, text="Search phrase", bg=owner.theme["bg"], fg=owner.theme["text"]).pack(side=tk.LEFT)
        entry = tk.Entry(search, textvariable=self.query)
        entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        entry.bind("<Return>", lambda _: self._search())
        for label, callback in (("Search", self._search), ("Inspect", self._inspect),
                                ("Next page", self._next), ("Export", self._export)):
            button = self._make_button(search, label, callback)
            button.pack(side=tk.LEFT, padx=2)
        self.text = scrolledtext.ScrolledText(self.window, wrap=tk.WORD, bg=owner.theme["bg2"],
                                             fg=owner.theme["text"], padx=10, pady=10, state=tk.DISABLED)
        self.text.pack(fill=tk.BOTH, expand=True, padx=12, pady=8)
        tk.Button(self.window, text="Close", command=self.window.destroy).pack(pady=(0, 8))
        if suggestions:
            self._suggestion_status()
        else:
            self._refresh()

    def _make_button(self, parent, label, command):
        theme = self.owner.theme
        button = tk.Button(parent, text=label, command=command, bg=theme["btn_bg"],
                           fg=theme["btn_text"], activebackground=theme["accent"])
        self.buttons.append(button)
        return button

    def _button(self, parent, label, command, row, column):
        self._make_button(parent, label, command).grid(row=row, column=column, padx=2, pady=3, sticky="ew")

    def clear(self):
        self.view_generation += 1
        self.cursor = self.revision = None
        self.suggestion_id = self.ready_suggestion = self.recovery_id = None
        self.text.configure(state=tk.NORMAL)
        self.text.delete("1.0", tk.END)
        self.text.configure(state=tk.DISABLED)

    def clear_private(self):
        self.clear()
        self.query.set("")
        self.record_id.set("")
        self.suggestion_request.delete("1.0", tk.END)

    def _source_changed(self, _event):
        self._refresh()

    def _request(self, action, *, endpoint="memory", **fields):
        response = api_post(self.owner.api_base + "/" + endpoint, json={"action": action, **fields}, timeout=60)
        data = response.json()
        key = "suggestion" if endpoint == "suggestions" else "memory"
        if not response.ok or key not in data:
            raise ValueError(data.get("error", data.get("response", "The local record control failed.")))
        return data[key]

    def _run(self, operation, finished):
        if self.pending:
            return
        self.pending = True
        generation = self.view_generation
        for button in self.buttons:
            button.configure(state=tk.DISABLED)
        self.picker.configure(state=tk.DISABLED)
        self.status.set("Local memory request active.")

        def worker():
            try:
                self.results.put((operation(), None))
            except ValueError as exc:
                self.results.put((None, str(exc)))
            except (OSError, requests.RequestException, KeyError, TypeError):
                self.results.put((None, "The memory control is unavailable."))

        def check():
            try:
                data, error = self.results.get_nowait()
            except queue.Empty:
                self.window.after(60, check)
                return
            self.pending = False
            for button in self.buttons:
                button.configure(state=tk.NORMAL)
            self.picker.configure(state="readonly")
            if error:
                self.status.set(error)
            else:
                finished(data, generation)

        threading.Thread(target=worker, daemon=True).start()
        self.window.after(60, check)

    def _refresh(self):
        if self.pending:
            return
        self.clear()

        def show(data, _generation):
            source = next(row for row in data["sources"] if row["source"] == self.source.get())
            consent = "enabled" if source["enabled"] else "disabled"
            retention = f'{source["retention_days"]} days' if source["retention_days"] else "until removal"
            availability = "" if source["search_available"] else " SQLite FTS5 unavailable."
            cleanup = " Database cleanup pending." if source["cleanup_pending"] else ""
            if data["legacy_cleanup_pending"]:
                cleanup += " Legacy cleanup pending."
            searchable = source.get("searchable_records")
            index_status = f" {searchable} searchable." if searchable is not None else ""
            self.days.set(str(source["retention_days"]))
            self.status.set(f'{source["records"]} records. Consent {consent}. Retain {retention}.'
                            f'{index_status}{availability}{cleanup} Clipboard history is off.')
        self._run(lambda: self._request("status"), show)

    def _change(self, action, **fields):
        if self.pending:
            return
        source = self.source.get()
        self.clear()
        self._run(lambda: self._request(action, source=source, **fields), lambda *_: self._refresh())

    def _retention(self):
        try:
            days = int(self.days.get())
            if not 0 <= days <= 36500:
                raise ValueError()
        except ValueError:
            self.status.set("Select retention from 0 to 36500 days.")
            return
        if messagebox.askyesno("Confirm retention", "Apply retention? Expired records and legacy memory copies can be removed.",
                               parent=self.window):
            self._change("retention", days=days, confirmed=True)

    def _remove(self, source):
        if self.pending:
            return
        if not messagebox.askyesno("Confirm memory removal",
                                  f"Remove {source} records and shared legacy memory copies?",
                                  parent=self.window):
            return
        self.clear()
        self._run(lambda: self._request("remove", source=source, confirmed=True), lambda *_: self._refresh())

    def _display(self, data, generation):
        if generation != self.view_generation:
            self.status.set("The source changed. Refresh the records.")
            return
        self.suggestion_id = self.ready_suggestion = self.recovery_id = None
        self.text.configure(state=tk.NORMAL)
        self.text.delete("1.0", tk.END)
        for record in data["records"]:
            self.text.insert(tk.END, json.dumps(record, ensure_ascii=False, indent=2) + "\n\n")
        if "recovery" in data:
            self.text.insert(tk.END, json.dumps(data["recovery"], ensure_ascii=True, indent=2) + "\n\n")
        self.text.configure(state=tk.DISABLED)
        self.cursor = data.get("next")
        self.revision = data.get("revision")
        self.status.set(f'{len(data["records"])} records.' + (" Select Next page for more." if self.cursor else "")
                        + (" " + data["recovery_error"] if "recovery_error" in data else ""))

    def _search(self):
        if self.pending:
            return
        source, query = self.source.get(), self.query.get()
        self.clear()
        self._run(lambda: self._request("search", source=source, query=query, limit=20), self._display)

    def _inspect(self):
        if self.pending:
            return
        self.clear()
        self._page(0, None)

    def _next(self):
        if not self.pending and self.cursor is not None:
            self._page(self.cursor, self.revision)

    def _page(self, after, revision):
        source = self.source.get()
        self._run(lambda: self._request("inspect", source=source, after=after, limit=20, revision=revision),
                  self._display)

    def _show_record_control(self, data, generation):
        if generation != self.view_generation:
            self.status.set("The approved change completed. Refresh the records." if "record" in data
                            else "The source changed. Refresh the records.")
            return
        self.suggestion_id = data.get("suggestion_id")
        self.ready_suggestion = self.suggestion_id if data.get("state") == "ready" else None
        self.recovery_id = data.get("recovery_id")
        self.text.configure(state=tk.NORMAL)
        self.text.delete("1.0", tk.END)
        metadata = {key: value for key, value in data.items() if key not in ("answer", "clarification")}
        self.text.insert(tk.END, json.dumps(metadata, ensure_ascii=True, indent=2))
        for field, label in (("answer", "Draft text"), ("clarification", "Question")):
            if field in data:
                self.text.insert(tk.END, "\n\n" + label + "\n" + data[field])
        self.text.configure(state=tk.DISABLED)
        self.status.set(data.get("detail", "Review the local record."))

    def _suggestion_status(self):
        if self.pending:
            return
        self.clear()
        self._run(lambda: self._request("status", endpoint="suggestions"), self._show_record_control)

    def _schedule_suggestion(self):
        if self.pending:
            return
        try:
            record_id = int(self.record_id.get())
            if not 0 < record_id <= 2**63 - 1:
                raise ValueError()
        except ValueError:
            self.status.set("Select an exact record ID.")
            return
        source, request = self.source.get(), self.suggestion_request.get("1.0", "end-1c")
        if not messagebox.askyesno("Schedule suggestion",
                                   f"Allow one local proposal from {source} record {record_id} while idle?",
                                   parent=self.window):
            return
        self.clear()
        self._run(lambda: self._request("schedule", endpoint="suggestions", source=source,
                                        record_id=record_id, request=request, confirmed=True), self._show_record_control)

    def _accept_suggestion(self):
        ident = self.ready_suggestion
        if not ident or self.pending:
            self.status.set("Review a current suggestion first.")
            return
        if not messagebox.askyesno("Accept suggestion", "Accept the exact steps or draft in this review?",
                                   parent=self.window):
            return
        self.clear()
        self._run(lambda: self._request("accept", endpoint="suggestions", suggestion_id=ident,
                                        confirmed=True), self._show_record_control)

    def _cancel_suggestion(self):
        ident = self.suggestion_id
        if not ident or self.pending:
            self.status.set("Review the current suggestion first.")
            return
        self.clear()
        self._run(lambda: self._request("cancel", endpoint="suggestions", suggestion_id=ident),
                  self._show_record_control)

    def _review_note_recovery(self):
        if self.pending:
            return
        self.clear()
        self._run(lambda: self._request("note-recovery"), self._show_record_control)

    def _restore_note(self):
        ident = self.recovery_id
        if not ident or self.pending:
            self.status.set("Review the recoverable note first.")
            return
        if not messagebox.askyesno("Restore note", "Restore the exact previous note in this review?",
                                   parent=self.window):
            return
        self.clear()
        self._run(lambda: self._request("note-restore", recovery_id=ident, confirmed=True),
                  self._show_record_control)

    def _export(self):
        if self.pending:
            return
        destination = filedialog.asksaveasfilename(parent=self.window, defaultextension=".jsonl",
                                                   filetypes=[("JSON Lines", "*.jsonl")])
        if not destination:
            return
        source = self.source.get()
        self._run(lambda: export_memory_pages(
            lambda after, revision: self._request("inspect", source=source, after=after, limit=50,
                                                   revision=revision), destination),
            lambda count, _: self.status.set(f"Exported {count} records."))


class EmberGUI:
    """Main EmberOS GUI window."""

    def __init__(self, *, compact_only=False):
        self.api_base = _load_api_base()
        self.theme_name = _load_config_value("theme", "light")
        self.theme = THEMES.get(self.theme_name, THEMES["light"])
        self.attached_files: list[str] = []
        self.response_queue: queue.Queue = queue.Queue()
        self.active_request = None
        self.active_generation = None
        self.outcome_unknown = False
        self.service_task_busy = False
        self.last_escape = None
        self.escape_down = False
        self.escape_release = None
        self.task_state = {}
        self.task_epoch = None
        self.task_sequence = -1
        self.latest_generation = 0
        self.task_events = queue.Queue(maxsize=1)
        self.events_closed = threading.Event()
        self.service_connected = False
        self.finished_request = None
        self.control_id = None
        self.control_target = None
        self.pending_control = None
        self.compact_collapsed = False
        self.compact_only = compact_only
        self.history_results = queue.SimpleQueue()
        self.history_pending = False
        self.history_window = None
        self.side_panel = None
        self.memory_panel = None
        self.scope_results = queue.SimpleQueue()
        self.scope_pending = False
        self.scope_window = None
        self.preview_results = queue.SimpleQueue()
        self.preview_pending = False
        self.conversation_results = queue.SimpleQueue()
        self.conversation_pending = False
        self.status_inflight = False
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
        self.voice_from_compact = False
        self.voice_reviews = {}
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
        self.agent_status = "Ready"
        self.model_status = "Unloaded"

        self.root = tk.Tk()
        if compact_only:
            self.root.withdraw()
        self.root.title("EmberOS")
        families = set(tkfont.families(self.root))
        default_font = tkfont.nametofont("TkDefaultFont")
        self.font_family = default_font.actual("family")
        if sys.platform == "win32":
            self.font_family = next((name for name in ("Segoe UI Variable Text", "Segoe UI")
                                     if name in families), self.font_family)
        default_font.configure(family=self.font_family, size=11)
        try:
            from PIL import ImageTk
            self.icon = ImageTk.PhotoImage(flame_icon(), master=self.root)
            self.root.iconphoto(True, self.icon)
        except (ImportError, OSError, tk.TclError):
            pass

        # Restore geometry
        geo = _load_config_value("gui_geometry", "1080x660")
        self.root.geometry(geo)
        self.root.minsize(800, 550)

        self._build_ui()
        self.apply_theme(self.theme_name)
        self.compact = CompactControl(self)
        self._build_menu()

        # Keyboard shortcuts
        modifier = "Command" if sys.platform == "darwin" else "Control"
        self.root.bind(f"<{modifier}-q>", lambda e: self._on_close())
        self.root.bind(f"<{modifier}-n>", lambda e: self.new_btn.invoke())
        self.root.bind("<Escape>", self._on_escape)
        self.root.bind("<KeyRelease-Escape>", self._release_escape)
        self.root.bind("<F7>", lambda event: self._open_panel())
        self.root.bind("<F6>", lambda event: self._open_compact())
        self.root.bind("<Unmap>", self._main_unmapped)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._update_action_buttons()
        self.compact.show()
        self.root.after(50, self._poll_responses)
        self._refresh_status()
        threading.Thread(target=self._watch_tasks, daemon=True).start()

    # ── UI Construction ──────────────────────────────────────────

    def _build_ui(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)
        self._buttons = []
        self._build_title_bar()
        self._build_ribbon()
        self._build_chat_area()
        self._build_input_area()
        self._build_status_bar()

    def _button(self, parent, label, command, *, role="secondary", **options):
        button = tk.Button(parent, text=label, command=command, takefocus=True,
                           bd=0, relief=tk.FLAT, padx=12, pady=6, **options)
        button.bind("<Return>", lambda event: button.invoke())
        self._buttons.append((button, role))
        return button

    def _build_title_bar(self):
        self.title_bar = tk.Frame(self.root, padx=16, pady=10)
        self.title_bar.grid(row=0, column=0, sticky="ew")
        self.title_bar.columnconfigure(1, weight=1)
        self.header_mark = tk.Canvas(self.title_bar, width=34, height=36,
                                     highlightthickness=0)
        self.header_mark.grid(row=0, column=0, padx=(0, 8))
        self.logo_label = tk.Label(self.title_bar, text="EmberOS",
                                   font=(self.font_family, 17, "bold"))
        self.logo_label.grid(row=0, column=1, sticky="w")

        self.theme_btn = self._button(self.title_bar, "Dark theme", self._toggle_theme)
        self.theme_btn.grid(row=0, column=4, padx=(8, 0))
        self.history_btn = self._button(self.title_bar, "History", self._show_history)
        self.history_btn.grid(row=0, column=3, padx=(8, 0))
        self.new_btn = self._button(self.title_bar, "New conversation", self._new_conversation)
        self.new_btn.grid(row=0, column=2)

    def _build_menu(self):
        menu = tk.Menu(self.root)
        self.command_menu = tk.Menu(menu, tearoff=False, postcommand=self._update_menu_states)
        self.menu_buttons = []
        conversation = self.command_menu
        self._menu_button(conversation, "New conversation", self.new_btn,
                          accelerator="Cmd+N" if sys.platform == "darwin" else "Ctrl+N")
        self._menu_button(conversation, "History", self.history_btn)
        conversation.add_command(label="Local memory", command=self._show_memory)
        conversation.add_command(label="Suggestions", command=lambda: self._show_memory(suggestions=True))
        conversation.add_separator()
        conversation.add_command(label="Exit", command=self._on_close,
                                 accelerator="Cmd+Q" if sys.platform == "darwin" else "Ctrl+Q")
        menu.add_cascade(label="Conversation", menu=conversation)

        tasks = tk.Menu(menu, tearoff=False, postcommand=self._update_menu_states)
        self._menu_button(tasks, "Task control", self.compact_btn, accelerator="F6")
        self._menu_button(tasks, "Stop", self.interrupt_btn, accelerator="Escape twice")
        self._menu_button(tasks, "Review preview", self.preview_btn)
        tasks.add_separator()
        self._menu_button(tasks, "Check RAM", self.ram_btn)
        self._menu_button(tasks, "Choose folder…", self.folder_btn)
        self._menu_button(tasks, "Undo", self.rollback_btn)
        tasks.add_separator()
        tasks.add_command(label="Share window…", command=self._share_window)
        tasks.add_command(label="Revoke desktop scope", command=self._revoke_scope)
        tasks.add_command(label="Review desktop actions", command=self._review_desktop_actions)
        menu.add_cascade(label="Tasks", menu=tasks)

        view = tk.Menu(menu, tearoff=False)
        view.add_command(label="Side panel", command=self._open_panel, accelerator="F7")
        view.add_command(label="Switch theme", command=self._toggle_theme)
        view.add_command(label="Voice controls", command=self._toggle_voice_panel)
        view.add_command(label="Mute", command=lambda: self._voice_command("mute"))
        menu.add_cascade(label="View", menu=view)
        self.root.configure(menu=menu)

    def _menu_button(self, menu, label, button, **options):
        menu.add_command(label=label, command=button.invoke, **options)
        self.menu_buttons.append((menu, menu.index("end"), button))

    def _update_menu_states(self):
        for menu, index, button in self.menu_buttons:
            menu.entryconfigure(index, state=button.cget("state"))

    def _build_ribbon(self):
        self.ribbon = tk.Frame(self.root, padx=16, pady=5)
        self.ribbon.grid(row=1, column=0, sticky="ew")
        self.ribbon.columnconfigure(1, weight=1)
        self.ribbon_active = tk.Label(self.ribbon, text="Local service",
                                      font=(self.font_family, 10, "bold"), anchor="w")
        self.ribbon_active.grid(row=0, column=0, sticky="w")
        self.ribbon_tool = tk.Label(self.ribbon, text="", font=(self.font_family, 9), anchor="e")
        self.ribbon_tool.grid(row=0, column=1, sticky="e", padx=8)
        self.ribbon_status = tk.Label(self.ribbon, text="Ready",
                                      font=(self.font_family, 10), anchor="e")
        self.ribbon_status.grid(row=0, column=2, sticky="e")

    def _build_chat_area(self):
        self.conversation = tk.Frame(self.root, highlightthickness=1)
        self.conversation.grid(row=2, column=0, sticky="nsew", padx=16, pady=(12, 8))
        self.conversation.rowconfigure(0, weight=1)
        self.conversation.columnconfigure(0, weight=1)
        self.chat = tk.Text(self.conversation, wrap=tk.WORD, state=tk.DISABLED,
                            font=(self.font_family, 11), bd=0, padx=20, pady=16,
                            highlightthickness=1, width=1, height=1, takefocus=True)
        self.chat.grid(row=0, column=0, sticky="nsew")
        self.chat.bind("<Tab>", lambda event: self._focus_chat_neighbor(1))
        self.chat.bind("<Shift-Tab>", lambda event: self._focus_chat_neighbor(-1))
        self.chat_scroll = ttk.Scrollbar(self.conversation, command=self.chat.yview)
        self.chat_scroll.grid(row=0, column=1, sticky="ns")
        self.chat.configure(yscrollcommand=self.chat_scroll.set)
        self.chat.tag_configure("user", lmargin1=100, lmargin2=100, rmargin=16,
                                spacing1=10, spacing2=3, spacing3=12)
        self.chat.tag_configure("agent", lmargin1=16, lmargin2=16, rmargin=100,
                                spacing1=10, spacing2=3, spacing3=12)
        self.chat.tag_configure("system", justify="center",
                                font=(self.font_family, 10), spacing1=8, spacing3=8)
        self.chat.tag_configure("speaker", font=(self.font_family, 11, "bold"))

        self.empty_state = tk.Frame(self.conversation, padx=16, pady=12)
        self.empty_mark = tk.Canvas(self.empty_state, width=80, height=84,
                                    highlightthickness=0)
        self.empty_mark.pack(pady=(0, 12))
        self.empty_heading = tk.Label(self.empty_state, text="What would you like to do?",
                                      font=(self.font_family, 20, "bold"))
        self.empty_heading.pack()
        self.empty_hint = tk.Label(self.empty_state,
                                   text="Ask in your own words. You can type or talk.",
                                   font=(self.font_family, 11), justify=tk.CENTER, wraplength=440)
        self.empty_hint.pack(pady=(8, 0))
        self._show_empty_state()

    def _focus_chat_neighbor(self, direction):
        target = self.chat.tk_focusNext() if direction > 0 else self.chat.tk_focusPrev()
        target.focus_set()
        return "break"

    def _show_empty_state(self):
        if self.chat.compare("end-1c", "==", "1.0"):
            self.empty_state.place(relx=0.5, rely=0.45, anchor="center")
            self.chat_scroll.grid_remove()
        else:
            self.empty_state.place_forget()
            self.chat_scroll.grid()

    def _build_input_area(self):
        self.composer = tk.Frame(self.root, highlightthickness=1, padx=10, pady=8)
        self.composer.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 8))
        self.composer.columnconfigure(0, weight=1)

        self.approval_row = tk.Frame(self.composer, padx=8, pady=6)
        self.approval_row.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.approval_label = tk.Label(self.approval_row, text="Approval required",
                                        font=(self.font_family, 10, "bold"))
        self.approval_label.pack(side=tk.LEFT, padx=(0, 8))
        self.confirm_btn = self._button(self.approval_row, "Confirm",
                                        lambda: self._decide_preview("approve"), role="primary")
        self.confirm_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.reject_btn = self._button(self.approval_row, "Cancel preview",
                                       lambda: self._decide_preview("cancel"))
        self.reject_btn.pack(side=tk.LEFT, padx=4)
        self.recovery_number = tk.StringVar(value="1")
        self.recovery_spin = ttk.Spinbox(self.approval_row, from_=1, to=1, width=4,
                                         textvariable=self.recovery_number, state="readonly")
        self.recovery_select = self._button(self.approval_row, "Select record",
                                            lambda: self._decide_preview("select"))
        self.approval_row.grid_remove()

        self.input_box = tk.Text(self.composer, height=3, width=1, wrap=tk.WORD,
                                 font=(self.font_family, 12), bd=0, padx=8, pady=6,
                                 highlightthickness=1, relief=tk.FLAT)
        self.input_box.grid(row=1, column=0, sticky="ew")
        self._placeholder_active = True
        self.input_box.insert("1.0", "What can I help you with?")
        self.input_box.bind("<FocusIn>", self._on_input_focus_in)
        self.input_box.bind("<FocusOut>", self._on_input_focus_out)
        self.input_box.bind("<Return>", self._on_enter)
        self.input_box.bind("<Shift-Return>", self._on_shift_enter)
        self.input_box.bind("<KeyRelease>", self._clear_empty_voice_review, add="+")

        self.composer_row = tk.Frame(self.composer)
        self.composer_row.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.choose_btn = self._button(self.composer_row, "Choose file", self._choose_file)
        self.choose_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.attach_btn = self._button(self.composer_row, "Attach files", self._attach_files)
        self.attach_btn.pack(side=tk.LEFT)
        self.more_btn = self._button(self.composer_row, "Tools", self._toggle_tools_panel)
        self.more_btn.pack(side=tk.LEFT, padx=4)
        self.voice_btn = self._button(self.composer_row, "Voice", self._toggle_voice_panel)
        self.voice_btn.pack(side=tk.LEFT, padx=4)
        self.send_btn = self._button(self.composer_row, "Send", self._send_message, role="primary")
        self.send_btn.pack(side=tk.RIGHT)
        self.interrupt_btn = self._button(self.composer_row, "Stop", self._on_interrupt, role="stop")
        self.interrupt_btn.pack(side=tk.RIGHT, padx=8)
        self.pause_btn = self._button(self.composer_row, "Pause", self._on_pause, state=tk.DISABLED)

        self.detail_row = tk.Frame(self.composer)
        self.detail_row.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        self.attach_label = tk.Label(self.detail_row, text="", font=(self.font_family, 9))
        self.attach_label.pack(side=tk.LEFT, padx=4)
        self.voice_status = tk.Label(self.detail_row, anchor="w", justify="left",
                                     text="Microphone muted.", font=(self.font_family, 9),
                                     wraplength=440)
        self.voice_status.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        self.revision_btn = self._button(self.detail_row, "Review revision", self._review_revision)
        self.preview_btn = self._button(self.detail_row, "Review preview", self._fetch_preview)

        self.tools_panel = tk.Frame(self.composer)
        self.tools_panel.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        self.folder_btn = self._button(self.tools_panel, "Choose folder…", self._choose_folder)
        self.ram_btn = self._button(self.tools_panel, "Check RAM", self._check_ram)
        self.rollback_btn = self._button(self.tools_panel, "Undo", self._on_rollback, state=tk.DISABLED)
        self.cancel_btn = self._button(self.tools_panel, "Clear", self._on_cancel)
        self.compact_btn = self._button(self.tools_panel, "Task control", self._open_compact)
        for button in (self.ram_btn, self.folder_btn, self.rollback_btn, self.cancel_btn, self.compact_btn):
            button.pack(side=tk.LEFT, padx=(0, 4))
        self.tools_panel.grid_remove()

        self.voice_panel = tk.Frame(self.composer)
        self.voice_panel.grid(row=5, column=0, sticky="ew", pady=(8, 0))
        voice_row = tk.Frame(self.voice_panel)
        voice_row.pack(fill=tk.X)
        self.voice_talk = self._button(voice_row, "Talk", self._talk)
        self.voice_listen = self._button(voice_row, "Listen", lambda: self._voice_command("listen_onset"))
        self.voice_read = self._button(voice_row, "Read reply", self._read_reply, state=tk.DISABLED)
        self.voice_duplex = self._button(voice_row, "Read & listen",
                                         lambda: self._voice_command("read_listen", self.last_reply),
                                         state=tk.DISABLED)
        for button in (self.voice_talk, self.voice_listen, self.voice_read, self.voice_duplex):
            button.pack(side=tk.LEFT, padx=(0, 4))
        self.voice_panel.columnconfigure(0, weight=1)
        self.voice_transcript = tk.Text(self.voice_panel, height=2, width=1, wrap=tk.WORD,
                                        state=tk.DISABLED, bd=0, padx=8, pady=4)
        self.voice_transcript.pack(fill=tk.X, pady=(4, 0))
        self.voice_transcript.pack_forget()
        self.voice_panel.grid_remove()

    def _toggle_tools_panel(self):
        if self.tools_panel.winfo_manager():
            self.tools_panel.grid_remove()
            self.more_btn.configure(text="Tools")
        else:
            self.voice_panel.grid_remove()
            self.voice_btn.configure(text="Voice")
            self.tools_panel.grid()
            self.more_btn.configure(text="Hide tools")

    def _toggle_voice_panel(self):
        if self.voice_panel.winfo_manager():
            self.voice_panel.grid_remove()
            self.voice_btn.configure(text="Voice")
        else:
            self.tools_panel.grid_remove()
            self.more_btn.configure(text="Tools")
            self.voice_panel.grid()
            self.voice_btn.configure(text="Hide voice")

    def _build_status_bar(self):
        self.status_bar = tk.Frame(self.root, padx=16, pady=4)
        self.status_bar.grid(row=4, column=0, sticky="ew")
        self.status_label = tk.Label(self.status_bar, text="Model: Unloaded",
                                     font=(self.font_family, 9), anchor="w")
        self.status_label.pack(fill=tk.X)

    # ── Theme Management ─────────────────────────────────────────

    def apply_theme(self, theme_name: str):
        self.theme_name = theme_name if theme_name in THEMES else "light"
        self.theme = t = THEMES[self.theme_name]
        self.root.configure(bg=t["bg"])
        for frame, color in ((self.title_bar, t["bg"]), (self.ribbon, t["ribbon_bg"]),
                             (self.conversation, t["bg2"]), (self.empty_state, t["bg2"]),
                             (self.composer, t["input_bg"]), (self.status_bar, t["status_bg"])):
            frame.configure(bg=color)
            for child in frame.winfo_children():
                if isinstance(child, tk.Label):
                    child.configure(bg=color, fg=t["text"])
        for frame in (self.composer_row, self.detail_row, self.tools_panel, self.voice_panel):
            frame.configure(bg=t["input_bg"])
        for child in self.voice_panel.winfo_children():
            if isinstance(child, tk.Frame):
                child.configure(bg=t["input_bg"])
        self.approval_row.configure(bg=t["ribbon_bg"])
        self.approval_label.configure(bg=t["ribbon_bg"], fg=t["text"])
        for label in (self.attach_label, self.voice_status):
            label.configure(bg=t["input_bg"], fg=t["placeholder"])
        self.empty_hint.configure(fg=t["placeholder"])
        self.status_label.configure(fg=t["placeholder"])
        self.theme_btn.configure(text="Light theme" if self.theme_name == "dark" else "Dark theme")
        for canvas, size, background in ((self.header_mark, 32, t["bg"]),
                                         (self.empty_mark, 72, t["bg2"])):
            draw_flame(canvas, size, background, t["flame"], t["flame_inner"])

        for frame in (self.conversation, self.composer):
            frame.configure(highlightbackground=t["border"], highlightcolor=t["accent"])
        self.chat.configure(bg=t["bg2"], fg=t["text"], insertbackground=t["text"],
                            highlightbackground=t["bg2"], highlightcolor=t["accent"],
                            selectbackground=t["btn_bg"], selectforeground=t["btn_text"])
        self.chat.tag_configure("user", foreground=t["user_text"], background=t["user_bubble"])
        self.chat.tag_configure("agent", foreground=t["agent_text"], background=t["agent_bubble"])
        self.chat.tag_configure("system", foreground=t["placeholder"])
        self.input_box.configure(bg=t["input_bg"], fg=t["placeholder"] if self._placeholder_active
                                 else t["input_text"], insertbackground=t["text"],
                                 highlightbackground=t["border"], highlightcolor=t["accent"],
                                 selectbackground=t["btn_bg"], selectforeground=t["btn_text"])
        self.voice_transcript.configure(bg=t["ribbon_bg"], fg=t["text"],
                                        font=(self.font_family, 10))
        for button, role in self._buttons:
            style_button(button, t, role)
        if hasattr(self, "compact"):
            self.compact.apply_theme()

    def _toggle_theme(self):
        new_theme = "light" if self.theme_name == "dark" else "dark"
        self.apply_theme(new_theme)
        _save_config_value("theme", new_theme)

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
            self.input_box.insert("1.0", "What can I help you with?")
            self.input_box.configure(fg=self.theme["placeholder"])

    def _on_enter(self, event):
        self._send_message()
        return "break"

    def _on_shift_enter(self, _event):
        return  # Allow default newline insertion

    def _on_escape(self, _event):
        if self.escape_release is not None:
            self.root.after_cancel(self.escape_release)
            self.escape_release = None
        if self.escape_down:
            return "break"
        self.escape_down = True
        stop, self.last_escape = escape_sequence(self.last_escape,time.monotonic_ns())
        if stop:
            self._on_interrupt()
        return "break"

    def _release_escape(self, _event):
        def release():
            self.escape_down = False
            self.escape_release = None
        self.escape_release = self.root.after_idle(release)

    def _clear_empty_voice_review(self, _event):
        if not self._get_input_text():
            self.voice_reviews.pop("expanded", None)

    def _get_input_text(self) -> str:
        if self._placeholder_active:
            return ""
        return self.input_box.get("1.0", tk.END).strip()

    # ── Attachments ──────────────────────────────────────────────

    def _choose_file(self):
        """Insert a visible target without an attachment or an automatic send."""
        draft = self._get_input_text()
        selection = self.input_box.tag_ranges(tk.SEL) if draft else ()
        path = filedialog.askopenfilename(parent=self.root, title="Which file do you mean?")
        if not path:
            return
        if draft != self._get_input_text():
            messagebox.showinfo("Choose file", "Your draft changed. Choose the file again.", parent=self.root)
            return
        self._on_input_focus_in(None)
        start, end = selection or (tk.INSERT, tk.INSERT)
        left = self.input_box.get(f"{start} -1c", start)
        right = self.input_box.get(end, f"{end} +1c") if self.input_box.compare(end, "<", "end-1c") else ""
        try:
            reference = file_reference(path, left, right)
        except ValueError as exc:
            messagebox.showwarning("Choose file", str(exc), parent=self.root)
            return
        self.input_box.mark_set(tk.INSERT, start)
        if selection:
            self.input_box.delete(start, end)
        self.input_box.insert(tk.INSERT, reference)
        self.input_box.see(tk.INSERT)
        self.input_box.focus_set()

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
            self.attach_btn.configure(text="Add files")
            self.attach_label.configure(text=f"{len(self.attached_files)} files attached")

    # ── Chat Display ─────────────────────────────────────────────

    def _append_chat(self, text: str, tag: str = "agent"):
        self.chat.configure(state=tk.NORMAL)
        # Keep the result text intact and emphasize the speaker when present.
        prefix, separator, body = text.partition(": ")
        if separator and (prefix in ("You", "EmberOS") or
                          (prefix.startswith("[") and prefix.endswith(("] You", "] EmberOS")))):
            self.chat.insert(tk.END, prefix + separator, (tag, "speaker"))
            self.chat.insert(tk.END, body + "\n", tag)
        else:
            self.chat.insert(tk.END, text + "\n", tag)
        self.chat.configure(state=tk.DISABLED)
        self._show_empty_state()
        self.chat.see(tk.END)

    # ── Send / Execute ───────────────────────────────────────────

    def _compact_blocker(self):
        if not self.service_connected:
            return "Service unavailable"
        if self.approval_id or self.task_state.get("has_preview") or self.preview_pending:
            return "Open Details to review the preview."
        if (self.active_request or self.service_task_busy or self.pending_control
                or self.dialogue_id or self.conversation_pending or self.voice_mode in ("capture", "muting")):
            return "Wait for the current request."
        if self.attached_files:
            return "Open Details to review the attachments."
        return ""

    def _send_message(self, *, compact_text=None):
        if compact_text is not None and (self._compact_blocker() or not compact_text.strip()):
            return False
        if (not self.service_connected or self.voice_mode in ("capture", "muting") or self.dialogue_id is not None
                or self.conversation_pending
                or ((self.active_request is not None or self.service_task_busy)
                    and self.task_state.get("task_state") != "paused")):
            return
        text = self._get_input_text() if compact_text is None else compact_text.strip()
        if not text and not self.attached_files:
            return

        surface = "expanded" if compact_text is None else "compact"
        review = self.voice_reviews.get(surface)
        if review is not None:
            event, revision = review
            if (event.get("service_epoch") != self.task_epoch or revision != self.query_revision
                    or event["generation"] != self.voice_generation
                    or event["observed_generation"] != self.latest_generation
                    or (event.get("pause_generation") is not None and
                        (self.task_state.get("request_id") != event["request_id"]
                         or self.task_state.get("pause_generation") != event["pause_generation"]))):
                self.voice_status.configure(text="The voice draft expired. Clear the draft or select Talk again.")
                self.compact.refresh_submission()
                return False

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

        # Clear only the input that supplied the request.
        if compact_text is None:
            self.input_box.delete("1.0", tk.END)
            self._placeholder_active = True
            self.input_box.insert("1.0", "What can I help you with?")
            self.input_box.configure(fg=self.theme["placeholder"])

        # Update status
        self.interrupt_btn.configure(state=tk.NORMAL)

        # Build payload
        payload = {"input": send_text}
        if compact_text is None:
            self._take_attachments(payload)

        # Send only after the user reviews the input.
        self.voice_reviews.pop(surface, None)
        if review is not None:
            payload["voice"] = True
        if self.active_request is not None or self.service_task_busy:
            self._start_dialogue(payload, review[0] if review is not None else None)
        else:
            if review is not None:
                payload["expected_generation"] = review[0]["observed_generation"]
                payload["service_epoch"] = review[0]["service_epoch"]
            self._start_query(payload)
        return True

    def _take_attachments(self, payload):
        if self.attached_files:
            payload["attached_files"] = list(self.attached_files)
            self.attached_files.clear()
            self.attach_label.configure(text="")
            self.attach_btn.configure(text="Attach files")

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
        expected = (voice_event["request_id"] if voice_event is not None
                    else self.active_request or self.task_state.get("request_id"))
        epoch = voice_event["service_epoch"] if voice_event is not None else self.task_epoch
        self._update_action_buttons()

        def request():
            result = {}
            try:
                task = self._task_client().status()
                if (task["request_id"] != expected or task["task_state"] not in ("pausing", "paused")
                        or (epoch is not None and task["service_epoch"] != epoch)
                        or (voice_event is not None and
                            (task["generation"] != voice_event["task_generation"]
                             or task["pause_generation"] != voice_event["pause_generation"]))):
                    raise RuntimeError("The task pause changed or is not confirmed. Check the task state.")
                fields = {**payload, "request_id": expected, "generation": task["generation"],
                          "pause_generation": task["pause_generation"], "dialogue_id": ident,
                          "service_epoch": task["service_epoch"]}
                response = api_post(f"{self.api_base}/dialogue", json=fields, timeout=600)
                data = response.json()
                if response.status_code != 200:
                    raise RuntimeError(data.get("error", "The dialogue failed."))
                current = self._task_client().status()
                if not dialogue_matches(data, current, expected, task["generation"],
                                        task["pause_generation"], ident):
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
            # Local controls and the event stream can invalidate a reply while
            # it waits for the UI thread. The worker also checked live state.
            if data and (self.task_state.get("generation", 0) > data["generation"]
                         or (self.task_state.get("request_id") == data["request_id"]
                             and (self.task_state.get("pause_generation") or 0) > data["pause_generation"])
                         or (not self.task_state.get("busy")
                             and self.task_state.get("generation") == data["generation"])):
                self._update_action_buttons()
                continue
            self._append_chat("EmberOS: " + message, "agent")
            self.last_reply = message if data else None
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
        if (not self.service_connected or self.active_request is not None or self.service_task_busy
                or self.conversation_pending or self.voice_mode in ("capture", "muting")):
            return
        if self.voice_mode == "speech":
            self._voice_command("mute")
        self.last_reply = None
        self.revision_offer = None
        self.dialogue_id = None
        if "expected_generation" not in payload:
            self._show_transcript("")
            if endpoint == "query" and self.service_connected:
                payload["expected_generation"] = self.latest_generation
        if self.service_connected:
            payload.setdefault("service_epoch", self.task_epoch)
        self.approval_id = None
        self.approval_request = None
        self.canceled_preview = None
        self.query_revision += 1
        self._clear_control()
        self.active_request = uuid4().hex
        self.active_generation = None
        self.outcome_unknown = False
        self.compact_collapsed = False
        self.finished_request = None
        self.agent_status = "Submit request"
        self._update_action_buttons()
        self.last_escape = None
        payload["request_id"] = self.active_request
        self._render_compact()
        threading.Thread(target=self._do_query, args=(payload, endpoint), daemon=True).start()

    def _do_query(self, payload: dict, endpoint):
        answer, kind, data = submit_task(self.api_base, endpoint, payload)
        self.response_queue.put((payload["request_id"], answer, kind, data))

    def _clear_submission(self):
        self.active_request = self.active_generation = None
        self.outcome_unknown = False

    def _clear_control(self):
        self.control_id = self.control_target = self.pending_control = None

    def _reconcile_submission(self):
        self.active_generation, settled = observe_submission(
            self.task_state, self.active_request, self.active_generation, self.outcome_unknown)
        if settled:
            self._clear_submission()

    def _control_binding(self):
        return control_target(self.task_state, self.service_task_busy, self.active_request,
                              self.active_generation, self.approval_request, self.approval_generation)

    def _poll_responses(self):
        self._poll_task_events()
        try:
            while True:
                target, answer, kind, data = self.response_queue.get_nowait()
                if kind == "unknown":
                    if target != self.active_request:
                        continue
                    self.outcome_unknown = True
                    self._reconcile_submission()
                    self.agent_status = ("Request outcome unknown" if self.active_request and not self.service_task_busy
                                         else self.task_state.get("display", {}).get("title", "Ready"))
                    self._update_ribbon()
                    self._render_compact()
                elif kind == "reply":
                    if target != self.active_request:
                        continue
                    self._clear_submission()
                    if self.control_target == target and self.pending_control != "interrupt":
                        self._clear_control()
                    if ((data and not current_task_reply(self.task_state, data))
                            or (not data and (self.service_task_busy or self.task_state.get("has_preview")))):
                        if not data:
                            self._append_chat(answer, "agent")
                        self.agent_status = self.task_state["display"]["title"]
                        self._update_action_buttons()
                        self._update_ribbon()
                        self._render_compact()
                        continue
                    self.finished_request = target
                    if data:
                        self.latest_generation = max(self.latest_generation, data["generation"])
                        self.service_task_busy = False
                    if data.get("pending_confirmation"):
                        if target == self.canceled_preview:
                            answer = "Preview canceled."
                        elif current_preview_reply(self.task_state, data, self.canceled_preview):
                            self.approval_id = data["approval_id"]
                            self.approval_request = target
                            self.approval_generation = data["generation"]
                            self.approval_record_count = data.get("record_count", 0)
                            self.recovery_number.set("1")
                        else:
                            answer = "The preview is no longer available."
                    self.last_reply = answer
                    if getattr(self, "side_panel", None):
                        self.side_panel.reply(target, answer, data.get("task_state"))
                    if data.get("task_state") == "stopped":
                        self.agent_status = "Stopped"
                    elif self.approval_id:
                        self.agent_status = "Approval required"
                    else:
                        self.agent_status = "Request complete" if data.get("task_state") == "completed" else "Request failed"
                    self._refresh_status()
                    self._render_compact(result=data, terminal_request=target)
                else:
                    if data.get("revision") != self.query_revision:
                        continue
                    current_control = data.get("control_id") == self.control_id
                    submission_ended = data.get("submission_ended") and self.active_request == target
                    if not current_control and not submission_ended:
                        continue
                    if current_control:
                        self._clear_control()
                    if data.get("discarded"):
                        self.canceled_preview = data["discarded"]
                        self._invalidate_preview(data["discarded"])
                    if submission_ended:
                        self._clear_submission()
                        self.finished_request = target
                        if self.task_state.get("request_id") == target:
                            self.service_task_busy = False
                        if not self.service_task_busy:
                            self.last_reply = None
                            self.agent_status = answer
                    if (submission_ended and data.get("submission_canceled") and not self.service_task_busy
                            and not self.task_state.get("has_preview")):
                        self.agent_status = "Stopped before start"
                        self._render_compact(result={}, terminal_request=target)
                    else:
                        self._render_compact()
                ts = datetime.now().strftime("%H:%M")
                self._append_chat(f"[{ts}] EmberOS: {answer}", "agent")
                self._update_action_buttons()
        except queue.Empty:
            pass
        self._poll_voice()
        self._poll_dialogue()
        self._poll_status_results()
        self._poll_history()
        self._poll_scope()
        self._poll_preview()
        self._poll_conversation()
        interval = 30 if self.active_request or self.service_task_busy or self.voice_mode != "idle" else 150
        self.root.after(interval, self._poll_responses)

    # ── Interrupt / Rollback / Cancel ────────────────────────────

    def _task_client(self):
        address = urlsplit(self.api_base)
        if address.hostname != "127.0.0.1" or address.port is None:
            raise RuntimeError("Voice and task controls require the local loopback service.")
        return LocalTaskClient(address.port)

    def _on_interrupt(self):
        self.dialogue_id = None
        self.last_reply = None
        if self.voice_mode != "idle":
            self._voice_command("mute")
        self._request_control("interrupt")

    def _on_pause(self):
        view = self.task_state.get("display", {})
        action = "resume" if view.get("can_resume") else "pause"
        if action == "resume" and (self.voice_mode in ("capture", "muting") or self.dialogue_id):
            return
        self.dialogue_id = None
        self.last_reply = None
        self.revision_offer = None
        if self.voice_mode != "idle":
            self._voice_command("mute")
        self._request_control(action)

    def _request_control(self, action):
        target, generation = self._control_binding()
        if target is None or self.task_epoch is None:
            self.agent_status = "No active task or preview"
            self._update_ribbon()
            return
        epoch = self.task_epoch
        unregistered = action == "interrupt" and target == self.active_request and generation is None
        pause = self.task_state.get("pause_generation") if action != "interrupt" else None
        revision = self.query_revision
        ident = uuid4().hex
        self.control_id = ident
        self.control_target = target
        self.pending_control = action
        self._update_action_buttons()
        self._render_compact()

        def request():
            discarded = None
            try:
                if unregistered:
                    response = api_post(self.api_base+"/cancel-submission",
                                        json={"request_id":target,"service_epoch":epoch},timeout=3)
                    if response.status_code == 409:
                        # The service rejected the exact ID. A fresh state can
                        # confirm that it is no longer active in this epoch.
                        task = self._task_client().status()
                        if task["service_epoch"] == epoch and task["request_id"] != target:
                            self.response_queue.put((target, "The submission is no longer current.", "control",
                                {"revision":revision,"control_id":ident,"submission_ended":True}))
                            return
                    response.raise_for_status()
                    data = response.json()
                    if data.get("request_id") != target or data.get("service_epoch") != epoch:
                        raise RuntimeError("Submission identity changed.")
                    discarded = target if data["state"] == "discarded" else None
                    self.response_queue.put((target,data["status"],"control",
                        {"revision":revision,"discarded":discarded,"control_id":ident,
                         "submission_ended":data["state"] in ("canceled", "discarded", "ended"),
                         "submission_canceled":data["state"] == "canceled"}))
                    return
                client = self._task_client()
                deadline = time.monotonic() + 3
                while True:
                    task = client.status()
                    if revision != self.query_revision or ident != self.control_id:
                        return
                    if epoch is not None and task["service_epoch"] != epoch:
                        raise RuntimeError("The service changed.")
                    active = task["busy"]
                    current = task if active else task["last_task"]
                    if current and current["request_id"] == target:
                        break
                    if active or generation is not None or time.monotonic() >= deadline:
                        raise RuntimeError("No matching task.")
                    # Allow a locally submitted request to reach the service.
                    if self.events_closed.wait(0.04):
                        return
                if generation is not None and current["generation"] != generation:
                    raise RuntimeError("The task identity changed.")
                if not active:
                    if action != "interrupt" or not task["has_preview"]:
                        raise RuntimeError("The task ended.")
                    control = "discard_preview"
                else:
                    control = action
                if action == "resume" and (pause is None or current["pause_generation"] != pause):
                    raise RuntimeError("The pause changed.")
                if not client.control(control, current, None, pause_generation=pause):
                    raise RuntimeError("Task state changed.")
                if control == "discard_preview":
                    discarded = target
                message = {"interrupt": "Stop requested.", "pause": "Pause requested.",
                           "resume": "Resume requested.", "discard_preview": "Preview canceled."}[control]
            except Exception:
                message = "The service did not confirm the control. Check task state."
            self.response_queue.put((target, message, "control",
                                     {"revision": revision, "discarded": discarded, "control_id": ident}))

        threading.Thread(target=request, daemon=True).start()

    def _on_rollback(self):
        if self.active_request is not None or self.service_task_busy or self.voice_mode in ("capture", "muting"):
            return
        self._start_query({"action": "rollback"}, "control")

    def _check_ram(self):
        self._start_query({"steps": [{"id": "1", "depends_on": [], "tool": "ram_status",
                                     "params": {}}]}, "operations")

    def _choose_folder(self):
        if self.active_request or self.service_task_busy or self.voice_mode in ("capture", "muting"):
            return
        folder = filedialog.askdirectory(title="Choose a folder")
        if folder:
            self._append_chat("You: " + folder, "user")
            self._start_query({"steps": [{"id": "1", "depends_on": [], "tool": "organize_folder",
                                         "params": {"folder": folder, "preview_only": False}}]}, "operations")

    def _on_cancel(self):
        self.voice_reviews.pop("expanded", None)
        self.input_box.delete("1.0", tk.END)
        self.attached_files.clear()
        self.attach_label.configure(text="")
        self.attach_btn.configure(text="Attach files")
        self._placeholder_active = True
        self.input_box.insert("1.0", "What can I help you with?")
        self.input_box.configure(fg=self.theme["placeholder"])

    def _invalidate_preview(self, target):
        if target is None or target not in (self.active_request, self.approval_request):
            return
        self.canceled_preview = target
        if self.approval_request == target:
            self.approval_id = None
            self.approval_request = None

    def _decide_preview(self, decision):
        if (not self.service_connected or self.approval_id is None or self.active_request is not None
                or self.service_task_busy or self.conversation_pending or self.pending_control or self.voice_mode in ("capture", "muting")):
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
        busy = self.active_request is not None or self.service_task_busy
        blocked = busy or self.conversation_pending or self.voice_mode in ("capture", "muting")
        view = self.task_state.get("display", {})
        can_send = (self.service_connected and self.voice_mode not in ("capture", "muting") and self.dialogue_id is None
                    and not self.conversation_pending
                    and (not busy or self.task_state.get("task_state") == "paused"))
        self.send_btn.configure(state=tk.NORMAL if can_send else tk.DISABLED)
        if self.revision_offer is None:
            self.revision_btn.pack_forget()
        else:
            self.revision_btn.pack(side=tk.RIGHT, padx=4)
            self.revision_btn.configure(state=tk.DISABLED if blocked or self.dialogue_id or self.service_task_busy
                                        else tk.NORMAL)
        self.attach_btn.configure(state=tk.DISABLED if self.voice_mode in ("capture", "muting") else tk.NORMAL)
        self.rollback_btn.configure(state=tk.NORMAL if self.has_snapshots and not blocked and self.service_connected
                                    else tk.DISABLED)
        self.folder_btn.configure(state=tk.NORMAL if self.service_connected and not blocked else tk.DISABLED)
        self.ram_btn.configure(state=tk.NORMAL if self.service_connected and not blocked else tk.DISABLED)
        self.preview_btn.configure(state=tk.NORMAL if self.service_connected and self.task_state.get("has_preview")
                                   and not blocked and not self.preview_pending and not self.approval_id and not self.pending_control
                                   else tk.DISABLED)
        self.new_btn.configure(state=tk.DISABLED if blocked or not self.service_connected else tk.NORMAL)
        if self.task_state.get("has_preview") and not self.approval_id:
            self.preview_btn.pack(side=tk.RIGHT, padx=4)
        else:
            self.preview_btn.pack_forget()
        if self.approval_id is None:
            self.approval_row.grid_remove()
        else:
            self.approval_row.grid()
            review_blocked = blocked or self.pending_control or not self.service_connected
            for button in (self.confirm_btn, self.reject_btn):
                button.configure(state=tk.DISABLED if review_blocked else tk.NORMAL)
            if self.approval_record_count > 1:
                self.recovery_spin.configure(to=self.approval_record_count,
                                             state="disabled" if review_blocked else "readonly")
                self.recovery_spin.pack(side=tk.LEFT, padx=2)
                self.recovery_select.configure(state=tk.DISABLED if review_blocked else tk.NORMAL)
                self.recovery_select.pack(side=tk.LEFT, padx=2)
            else:
                self.recovery_spin.pack_forget()
                self.recovery_select.pack_forget()
        can_resume = bool(view.get("can_resume") and self.voice_mode not in ("capture", "muting")
                          and self.dialogue_id is None)
        self.interrupt_btn.configure(state=tk.NORMAL if self._can_stop() else tk.DISABLED)
        can_pause = self.service_task_busy and self.service_connected and bool(view.get("can_pause"))
        can_resume = self.service_task_busy and self.service_connected and can_resume
        self.pause_btn.configure(text="Resume" if view.get("can_resume") else "Pause",
                                 state=tk.NORMAL if (can_pause or can_resume) and not self.pending_control
                                 else tk.DISABLED)
        if self.pause_btn.cget("state") == tk.NORMAL:
            self.pause_btn.pack(side=tk.RIGHT)
        else:
            self.pause_btn.pack_forget()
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
        self.compact.refresh_submission()

    def _show_transcript(self, text):
        self.voice_transcript.configure(state=tk.NORMAL)
        self.voice_transcript.delete("1.0", tk.END)
        if text:
            self.voice_transcript.insert("1.0", "Recognized speech: " + text)
        self.voice_transcript.configure(state=tk.DISABLED)
        if text:
            self.voice_transcript.pack(fill=tk.X, pady=(4, 0))
        else:
            self.voice_transcript.pack_forget()

    def _set_voice_state(self, mode, message, microphone_open=False):
        self.voice_mode = mode
        if mode != "muting":
            self.voice_microphone_open = microphone_open
        self.voice_status.configure(text=message)
        if mode != "idle" and not self.voice_panel.winfo_manager():
            self._toggle_voice_panel()
        self._update_action_buttons()
        self._render_compact()

    def _talk(self, *, compact=False):
        if self.voice_mode != "capture":
            self.voice_from_compact = compact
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
        if action in ("listen_onset", "read_listen"):
            self.voice_from_compact = False
        if self.voice_mode == "muting":
            return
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
                       "request_id": self.voice_task_at_start, "service_epoch": self.task_epoch,
                       "task_generation": self.latest_generation,
                       "pause_generation": self.task_state.get("pause_generation") if self.service_task_busy else None,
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
            self._retire_voice("Voice unavailable. Check the local installation.")

    def _retire_voice(self, message):
        process = self.voice_process
        self._close_voice()
        if process is None or process.process.poll() is not None:
            self._set_voice_state("idle",message)
            return
        self._set_voice_state("muting","Audio release requested.")
        generation = self.voice_generation
        deadline = time.monotonic() + 5
        def check():
            if self.voice_generation != generation or self.events_closed.is_set():
                return
            if process.process.poll() is not None:
                self._set_voice_state("idle",message)
            elif time.monotonic() < deadline:
                self.root.after(50,check)
            else:
                self._set_voice_state("muting","Audio release is unconfirmed.")
        self.root.after(50,check)

    def _check_mute(self, process, generation):
        if (process is self.voice_process and generation == self.voice_generation
                and self.voice_mode == "muting"):
            self._retire_voice("Audio process closed. Check task status.")

    def _poll_voice(self):
        while True:
            try:
                process, event = self.voice_events.get_nowait()
            except queue.Empty:
                break
            if process is not self.voice_process:
                continue
            if event is None:
                message = ("Audio process closed after a device release failure." if self.voice_release_failed
                           else "Voice unavailable. Check the local installation and audio device.")
                self._retire_voice(message)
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
                self._render_compact(speech_onset=True)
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
                self._review_voice_draft(draft, event, revision)
            self._update_action_buttons()

    def _review_voice_draft(self, draft, event, revision):
        # A paused task keeps its exact pause identity for explicit Send.
        if self.voice_from_compact and event.get("pause_generation") is None:
            self.voice_reviews["compact"] = (event, revision)
            self.compact.review_voice_draft(draft)
            message = "Voice draft ready. Review the text and select Send."
        else:
            previous = self._get_input_text()
            self.voice_reviews["expanded"] = (event, revision)
            self._placeholder_active = False
            self.input_box.delete("1.0", tk.END)
            self.input_box.insert("1.0", previous + "\n" + draft if previous else draft)
            self.input_box.configure(fg=self.theme["input_text"])
            message = "Voice draft ready. Open Details to review and send."
        self.voice_status.configure(text=message)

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
            if (matches and task["service_epoch"] == event.get("service_epoch")
                    and task["generation"] == event.get("observed_generation")):
                self.voice_result_checks.put((process, event, expected, revision))
        except (OSError, ValueError, RuntimeError):
            pass

    def _close_voice(self):
        process = self.voice_process
        if process is not None:
            self.voice_process = None
            self.voice_generation += 1
            process.close()

    def _watch_tasks(self):
        events = TaskEvents(self.api_base)
        while not self.events_closed.is_set():
            try:
                event = events.next()
            except (OSError, ValueError, requests.RequestException):
                event = None
            # Retain one current snapshot even if the UI thread is occupied.
            try:
                self.task_events.get_nowait()
            except queue.Empty:
                pass
            self.task_events.put_nowait(event)
            if event is None and self.events_closed.wait(2):
                break

    def _poll_task_events(self):
        try:
            event = self.task_events.get_nowait()
        except queue.Empty:
            return
        if event is None:
            self.service_connected = False
            self.agent_status = "Service unavailable"
            self._update_action_buttons()
            self._update_ribbon()
            self._render_compact()
            return
        epoch, sequence, task = event["epoch"], event["sequence"], event["task"]
        if epoch == self.task_epoch and (sequence < self.task_sequence
                                         or task["generation"] < self.latest_generation):
            return
        if epoch != self.task_epoch:
            self.latest_generation = task["generation"]
        if self.task_epoch is not None and epoch != self.task_epoch:
            self.query_revision += 1
            self._clear_submission()
            self.finished_request = self.canceled_preview = None
            self.approval_id = self.approval_request = None
            self.dialogue_id = self.revision_offer = self.last_reply = None
            self._clear_control()
            self._voice_command("mute")
            if self.memory_panel is not None and self.memory_panel.window.winfo_exists():
                self.memory_panel.clear_private()
        before = self.task_state
        if (self.task_epoch == epoch and before.get("conversation_generation") is not None
                and task["conversation_generation"] != before["conversation_generation"]
                and not self.conversation_pending):
            self.query_revision += 1
            self._clear_submission()
            self.finished_request = self.canceled_preview = None
            self.approval_id = self.approval_request = self.revision_offer = self.dialogue_id = self.last_reply = None
            self._clear_control()
            self._voice_command("mute")
            self._show_transcript("")
            self.chat.configure(state=tk.NORMAL)
            self.chat.delete("1.0", tk.END)
            self.chat.configure(state=tk.DISABLED)
            self._show_empty_state()
            if self.history_window is not None and self.history_window.winfo_exists():
                self.history_window.destroy()
            if self.memory_panel is not None and self.memory_panel.window.winfo_exists():
                self.memory_panel.clear_private()
        if task.get("busy") and task.get("request_id") == self.finished_request:
            return
        self.task_epoch, self.task_sequence = epoch, sequence
        self.service_connected = True
        self.task_state = task
        self.latest_generation = max(self.latest_generation,task["generation"])
        self.service_task_busy = bool(task["busy"])
        self._reconcile_submission()
        if (task.get("task_state") == "stopping"
                or (task.get("last_task") or {}).get("task_state") == "stopped"
                and before.get("busy") and not task["busy"]):
            if self.voice_mode not in ("idle","muting"):
                self._voice_command("mute")
        if task.get("request_id") and task.get("request_id") != before.get("request_id"):
            self.compact_collapsed = False
        if self.approval_request and (task["generation"] > self.approval_generation
                                      or (task["generation"] == self.approval_generation
                                          and not task["busy"] and not task["has_preview"])):
            self._invalidate_preview(self.approval_request)
        if self.control_target is not None and self.control_target != self._control_binding()[0]:
            self._clear_control()
        if self.revision_offer and not task.get("has_revision") and not task.get("dialogue_busy"):
            # A snapshot before the reserved dialogue can still arrive after its reply.
            if task["generation"] > self.revision_offer["task_generation"]:
                self.revision_offer = None
        if self.dialogue_id and (task.get("task_state") not in ("paused", "pausing")
                                 or task.get("request_id") != before.get("request_id")):
            self.dialogue_id = None
            self.last_reply = None
        if self.service_task_busy or self.active_request is None:
            self.agent_status = task["display"]["title"]
        elif self.outcome_unknown:
            self.agent_status = "Request outcome unknown"
        self._update_action_buttons()
        self._update_ribbon()
        self._render_compact()
        if before.get("busy") != task["busy"] or before.get("generation") != task["generation"]:
            self._refresh_status()

    def _can_stop(self):
        return task_can_stop(self.task_state, self.service_task_busy, self.active_request, self.approval_id)

    def _render_compact(self, *, result=None, terminal_request=None, speech_onset=False, keyboard=False):
        if not hasattr(self, "compact") or getattr(getattr(self, "side_panel", None), "visible", False):
            return
        state = self.task_state
        view = state.get("display", {})
        active = bool(self.active_request or self.service_task_busy)
        review = bool(self.approval_id or state.get("has_preview"))
        title = view.get("title", self.agent_status)
        action_title = view.get("action", "Local request")
        progress = state.get("progress")
        terminal = None
        can_pause, can_resume = bool(view.get("can_pause")), bool(view.get("can_resume"))
        can_stop = self._can_stop()
        if not active:
            can_pause = can_resume = False
        if self.active_request and not self.service_task_busy:
            title = "Request outcome unknown" if self.outcome_unknown else "Submit request"
            progress, can_pause, can_resume = None, False, False
            action_title = "Local request"
        if not self.service_connected:
            title = "Service unavailable"
            can_pause = can_resume = False
        if speech_onset and active and title not in ("Paused", "Stop in progress"):
            title = "Speech detected"
        if self.pending_control == "interrupt":
            title = "Stop requested"
        elif self.pending_control == "pause":
            title = "Pause requested"
        elif self.pending_control == "resume":
            title = "Resume requested"
        if result is not None and not active:
            title = self.agent_status
            progress = result.get("progress")
            action_title = result.get("action_title", "Local request")
            active = False
            review = bool(self.approval_id)
            can_pause = can_resume = False
            can_stop = review
            if not review:
                terminal = terminal_request
        elif not active and not review and state.get("last_task"):
            last = state["last_task"]
            terminal = last["request_id"]
            progress = last.get("progress")
        if self.voice_mode == "muting":
            mic = "Mute requested"
        elif self.voice_microphone_open:
            mic = "Mic on"
        elif self.voice_mode == "capture":
            mic = "Mic request"
        elif self.voice_mode == "speech":
            mic = "Speech output"
        else:
            mic = "Mic muted"
        can_resume = can_resume and self.voice_mode not in ("capture", "muting") and not self.dialogue_id
        self.compact.update(action_title, title, progress, mic, can_pause, can_resume, can_stop,
                            active=active, review=review, terminal=terminal,
                            pending_control=self.pending_control, keyboard=keyboard)

    def _open_panel(self):
        from .side_panel import SidePanel
        if self.side_panel is None:
            self.side_panel = SidePanel(self)
        self.side_panel.show()

    def _open_compact(self):
        self.compact_collapsed = False
        self._render_compact(keyboard=True)

    def _expand_task(self):
        self.compact_collapsed = True
        self.compact._set_mode("idle")
        self.root.deiconify()
        self.root.lift()
        self.input_box.focus_set()
        if self.task_state.get("has_preview") and not self.approval_id:
            self._fetch_preview()

    def _fetch_preview(self):
        if (not self.service_connected or self.preview_pending or self.active_request or self.service_task_busy
                or self.approval_id or self.pending_control):
            return
        last = self.task_state.get("last_task") or {}
        if not self.task_state.get("has_preview"):
            return
        self.preview_pending = True
        revision = self.query_revision
        def fetch():
            try:
                response = api_get(self.api_base + "/preview", timeout=3)
                response.raise_for_status()
                result = response.json()
                if (result.get("request_id"), result.get("generation")) != (last.get("request_id"), last.get("generation")):
                    raise ValueError("Preview identity changed.")
                self.preview_results.put((revision,result))
            except (OSError, ValueError, requests.RequestException):
                self.preview_results.put((revision,None))
        threading.Thread(target=fetch,daemon=True).start()

    def _poll_preview(self):
        try:
            revision, result = self.preview_results.get_nowait()
        except queue.Empty:
            return
        self.preview_pending = False
        if (revision == self.query_revision and self.service_connected
                and not self.active_request and not self.service_task_busy):
            last = self.task_state.get("last_task") or {}
            if (result and self.task_state.get("has_preview") and result.get("service_epoch") == self.task_epoch
                    and result["request_id"] == last.get("request_id")
                    and result["generation"] == self.task_state.get("generation")
                    and result["request_id"] != self.canceled_preview
                    and isinstance(result.get("approval_id"),str) and not self.pending_control):
                self.approval_id = result["approval_id"]
                self.approval_request = result["request_id"]
                self.approval_generation = result["generation"]
                self.approval_record_count = result.get("record_count",0)
                self.recovery_number.set("1")
                self._append_chat(result["response"],"agent")
            else:
                self._append_chat("The preview changed or is unavailable.","system")
        self._update_action_buttons()

    def _main_unmapped(self, event):
        if event.widget == self.root:
            self.compact_collapsed = False
            self._render_compact()

    def _scope_request(self, payload):
        action = payload["action"]
        if action != "revoke":
            if (self.scope_pending or self.active_request or self.service_task_busy
                    or self.conversation_pending or self.voice_mode in ("capture", "muting")):
                self._append_chat("Wait for the active task before you share a window.", "system")
                return
            self.scope_pending = True
        revision = self.query_revision

        def request():
            try:
                response = api_post(self.api_base + "/desktop-scope", json=payload, timeout=20)
                data = response.json()
                self.scope_results.put((action, revision, response.status_code, data))
            except (OSError, ValueError, requests.RequestException):
                self.scope_results.put((action, revision, 503, {"error": "Desktop scope unavailable."}))
        threading.Thread(target=request, daemon=True).start()

    def _share_window(self):
        self._scope_request({"action": "list"})

    def _revoke_scope(self):
        self._scope_request({"action": "revoke"})

    def _review_desktop_actions(self):
        self._scope_request({"action": "actions"})

    def _show_desktop_actions(self, records):
        if self.scope_window is not None and self.scope_window.winfo_exists():
            self.scope_window.destroy()
        self._expand_task()
        window = self.scope_window = tk.Toplevel(self.root)
        window.title("EmberOS desktop actions")
        window.geometry("720x500")
        window.bind("<Escape>", self._on_escape)
        window.bind("<KeyRelease-Escape>", self._release_escape)
        choices = tk.Listbox(window, exportselection=False, height=6, bg=self.theme["bg2"],
                             fg=self.theme["text"], selectbackground=self.theme["accent"])
        choices.pack(fill=tk.X, padx=12, pady=8)
        for record in records:
            choices.insert(tk.END, f'{record["timestamp"]} · {record["state"]} · {record["id"]}')
        detail = scrolledtext.ScrolledText(window, wrap=tk.WORD, bg=self.theme["bg2"], fg=self.theme["text"])
        detail.pack(fill=tk.BOTH, expand=True, padx=12)
        confirmed = tk.BooleanVar(window, False)
        tk.Checkbutton(window, text="I checked the result in the application.",
                       variable=confirmed, bg=self.theme["bg"], fg=self.theme["text"],
                       selectcolor=self.theme["bg2"], activebackground=self.theme["bg"]).pack(pady=6)
        review = tk.Button(window, text="Record manual review", state=tk.DISABLED,
                           bg=self.theme["btn_bg"], fg=self.theme["btn_text"],
                           activebackground=self.theme["accent"])
        review.pack(pady=8)

        def select(event=None):
            selected = choices.curselection()
            confirmed.set(False)
            detail.configure(state=tk.NORMAL)
            detail.delete("1.0", tk.END)
            record = records[selected[0]] if len(selected) == 1 else None
            detail.insert(tk.END, json.dumps(record, ensure_ascii=True, indent=2) if record
                          else "No desktop action selected.")
            detail.configure(state=tk.DISABLED)
            review.configure(state=tk.NORMAL if record and record["state"] == "uncertain"
                             else tk.DISABLED)

        def submit():
            selected = choices.curselection()
            if len(selected) == 1 and confirmed.get() and records[selected[0]]["state"] == "uncertain":
                self._scope_request({"action": "review_action", "record_id": records[selected[0]]["id"],
                                     "reviewed": True})

        review.configure(command=submit)
        choices.bind("<<ListboxSelect>>", select)
        if records:
            choices.selection_set(0)
        select()
        choices.focus_set()

    def _poll_scope(self):
        try:
            action, revision, code, data = self.scope_results.get_nowait()
        except queue.Empty:
            return
        if action != "revoke":
            self.scope_pending = False
        if code != 200 or "error" in data:
            self._append_chat(data.get("error", "The desktop scope changed."), "system")
            return
        if action == "actions" and revision == self.query_revision:
            self._show_desktop_actions(data["scope"]["records"])
            return
        if action == "review_action":
            if self.scope_window is not None and self.scope_window.winfo_exists():
                self.scope_window.destroy()
            self.scope_window = None
            self._append_chat("Manual desktop action review saved. Share the window again.", "system")
            return
        if action == "revoke" or action == "grant":
            if self.scope_window is not None and self.scope_window.winfo_exists():
                self.scope_window.destroy()
            self.scope_window = None
            message = "Desktop scope revoked." if action == "revoke" else "Window shared for up to 5 minutes."
            self._append_chat(message, "system")
            return
        if action != "list" or revision != self.query_revision or "scope" not in data:
            return
        rows = data["scope"]["windows"]
        if self.scope_window is not None and self.scope_window.winfo_exists():
            self.scope_window.destroy()
        self._expand_task()
        window = self.scope_window = tk.Toplevel(self.root)
        window.title("EmberOS share window")
        window.geometry("620x390")
        window.configure(bg=self.theme["bg"])
        window.bind("<Escape>", self._on_escape)
        window.bind("<KeyRelease-Escape>", self._release_escape)
        space = data["scope"]["coordinate_space"]
        tk.Label(window, text=f"Select a non-private window. Bounds use {space} coordinates.",
                 wraplength=570, bg=self.theme["bg"], fg=self.theme["text"]).pack(padx=12, pady=10)
        choices = tk.Listbox(window, exportselection=False, bg=self.theme["bg2"], fg=self.theme["text"],
                             selectbackground=self.theme["accent"], selectforeground="#0b1933")
        choices.pack(fill=tk.BOTH, expand=True, padx=12)
        for row in rows:
            process = row["process"]
            bounds = ", ".join(str(value) for value in row["bounds"])
            suffix = " • ambiguous" if row["ambiguous"] else ""
            choices.insert(tk.END, f'{process["application"]} · PID {process["pid"]} · {row["role"]} · {bounds}{suffix}')
        if not rows:
            tk.Label(window, text="No accessible windows. Check native permissions.",
                     bg=self.theme["bg"], fg=self.theme["text"]).pack(pady=4)
        confirmed = tk.BooleanVar(window, False)
        tk.Checkbutton(window, text="I confirm this window contains no private data.",
                       variable=confirmed, bg=self.theme["bg"], fg=self.theme["text"],
                       selectcolor=self.theme["bg2"], activebackground=self.theme["bg2"]).pack(pady=8)

        def grant():
            selected = choices.curselection()
            if not confirmed.get() or len(selected) != 1 or rows[selected[0]]["ambiguous"]:
                status.configure(text="Select one distinct window and confirm its privacy.")
                return
            self._scope_request({"action": "grant", "window_id": rows[selected[0]]["window_id"],
                                 "non_private": True})

        status = tk.Label(window, text="The window list expires after 60 seconds.",
                          bg=self.theme["bg"], fg=self.theme["text"])
        status.pack(padx=12, pady=3)
        buttons = tk.Frame(window, bg=self.theme["bg"])
        buttons.pack(pady=8)
        for label, callback in (("Share selected window", grant), ("Revoke scope", self._revoke_scope),
                                ("Close", window.destroy)):
            tk.Button(buttons, text=label, command=callback, bg=self.theme["btn_bg"],
                      fg=self.theme["btn_text"], activebackground=self.theme["accent"]).pack(side=tk.LEFT, padx=4)
        choices.focus_set()

    def _show_history(self):
        if self.history_pending:
            return
        self.history_pending = True
        revision = self.query_revision
        def fetch():
            try:
                response = api_get(self.api_base + "/desktop-history", timeout=3)
                response.raise_for_status()
                self.history_results.put((revision, response.json()))
            except (OSError, ValueError, requests.RequestException):
                self.history_results.put((revision, None))
        threading.Thread(target=fetch, daemon=True).start()

    def _poll_history(self):
        try:
            revision, data = self.history_results.get_nowait()
        except queue.Empty:
            return
        self.history_pending = False
        if revision != self.query_revision:
            return
        self._expand_task()
        if data is None:
            self._append_chat("History unavailable.", "system")
            return
        if self.history_window is not None and self.history_window.winfo_exists():
            self.history_window.destroy()
        window = self.history_window = tk.Toplevel(self.root)
        window.title("EmberOS history")
        window.geometry("720x500")
        window.bind("<Escape>", self._on_escape)
        window.bind("<KeyRelease-Escape>", self._release_escape)
        text = scrolledtext.ScrolledText(window, wrap=tk.WORD, bg=self.theme["bg2"],
                                         fg=self.theme["text"], padx=12, pady=12)
        text.pack(fill=tk.BOTH, expand=True)
        for row in data["records"]:
            location = "Saved" if row.get("persistent") is True else "Session" if row.get("persistent") is False else "History"
            text.insert(tk.END, f'{location} · {row.get("source", "conversations")} {row.get("id", "")} · {row["timestamp"]} · '
                                f'{row["role"]}\n{row["content"]}\n\n')
        if data.get("omitted"):
            text.insert(tk.END, "Some records exceed the display limit.\n")
        text.configure(state=tk.DISABLED)
        def recover():
            if self.active_request or self.service_task_busy or self.voice_mode in ("capture","muting"):
                return
            window.destroy()
            self._on_rollback()
        tk.Button(window,text="Preview Undo",command=recover).pack(pady=4)
        tk.Button(window,text="Local memory",command=self._show_memory).pack(pady=4)
        tk.Button(window, text="Close", command=window.destroy).pack(pady=4)

    def _show_memory(self, *, suggestions=False):
        self._expand_task()
        if self.memory_panel is not None and self.memory_panel.window.winfo_exists():
            self.memory_panel.window.lift()
            if suggestions:
                self.memory_panel._suggestion_status()
            return
        self.memory_panel = MemoryPanel(self, suggestions=suggestions)

    def _new_conversation(self):
        if (self.conversation_pending or self.active_request or self.service_task_busy
                or self.voice_mode in ("capture", "muting") or not self.service_connected):
            return
        generation = self.latest_generation
        epoch = self.task_epoch
        self.conversation_pending = True
        self.dialogue_id = None
        self.last_reply = None
        if self.voice_mode == "speech":
            self._voice_command("mute")
        self._update_action_buttons()
        def request():
            try:
                response = api_post(self.api_base + "/new-conversation",
                                    json={"generation": generation, "service_epoch": epoch}, timeout=3)
                response.raise_for_status()
                result = response.json()
                self.conversation_results.put(result if result.get("generation") == generation + 1 else None)
            except (OSError, ValueError, requests.RequestException):
                self.conversation_results.put(None)
        threading.Thread(target=request, daemon=True).start()

    def _poll_conversation(self):
        try:
            result = self.conversation_results.get_nowait()
        except queue.Empty:
            return
        self.conversation_pending = False
        if result is not None and result.get("service_epoch") == self.task_epoch:
            self.latest_generation = max(self.latest_generation,result["generation"])
            self.query_revision += 1
            self.approval_id = self.approval_request = self.revision_offer = self.last_reply = None
            self._show_transcript("")
            self.chat.configure(state=tk.NORMAL)
            self.chat.delete("1.0", tk.END)
            self.chat.configure(state=tk.DISABLED)
            self._show_empty_state()
            self._on_cancel()
            self._append_chat("New conversation. Prior records remain in History.", "system")
            self.compact._set_mode("idle")
            panel = getattr(self, "side_panel", None)
            if panel:
                panel.new_chat()
            if not panel or not panel.visible:
                self.compact.show()
            self._refresh_status()
        else:
            self._append_chat("The service did not confirm a new conversation.", "system")
        self._update_action_buttons()

    def _poll_status_results(self):
        try:
            task = self.status_results.get_nowait()
        except queue.Empty:
            return
        self.status_inflight = False
        if task is not None:
            self.has_snapshots = bool(task.get("has_snapshots"))
            selection = task.get("configured_model_family")
            self.model_status = task.get("active_model_family") or (f"{selection} (unloaded)" if selection else "Unloaded")
            if task.get("memory_entries") is not None:
                self.memory_count = task["memory_entries"]
        self._update_action_buttons()
        self._update_ribbon()

    def _update_ribbon(self):
        self.ribbon_active.configure(text="Local service" if self.service_connected else "Service unavailable")
        view = progress_view(self.task_state.get("progress") if self.service_task_busy
                             else (self.task_state.get("last_task") or {}).get("progress"))
        progress = ""
        if view:
            total,reported,verified,exceptions,unit = view
            progress = f"{verified}/{total} {unit} verified"
            if reported > verified:
                progress += f" · {reported} reported"
            if exceptions:
                progress += f" · {exceptions} exceptions"
        self.ribbon_tool.configure(text=progress)
        self.ribbon_status.configure(text=self.agent_status)
        placement = "  ·  Desktop manages placement" if self.compact.visible and self.compact.area is None else ""
        self.status_label.configure(text=f"Model: {self.model_status}  ·  History: {self.memory_count} records{placement}")

    def _refresh_status(self):
        if self.status_inflight:
            return
        self.status_inflight = True
        def fetch():
            try:
                response = api_get(self.api_base + "/status", timeout=2)
                self.status_results.put(response.json() if response.ok else None)
            except (OSError, ValueError, requests.RequestException):
                self.status_results.put(None)
        threading.Thread(target=fetch, daemon=True).start()

    # ── Window Close ─────────────────────────────────────────────

    def _on_close(self):
        if self.active_request or (self.service_task_busy and self.service_connected):
            self.compact_collapsed = False
            self.root.iconify()
            self._render_compact()
            return
        self.events_closed.set()
        self.compact.close()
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
    try:
        gui = EmberGUI(compact_only="--compact" in sys.argv[1:] or "--panel" in sys.argv[1:])
        if "--panel" in sys.argv[1:]:
            gui._open_panel()
    except tk.TclError:
        sys.exit("The portable desktop is unavailable. Check the display and Tk installation.")
    gui.run()


if __name__ == "__main__":
    main()
