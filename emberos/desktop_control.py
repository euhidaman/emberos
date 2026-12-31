"""Shared desktop protocol and the portable, opaque compact control."""
import os
from pathlib import Path
import re
import subprocess
import sys

import requests

from emberos.local_access import api_post

BASE = "#0b1933"
PANEL = "#12233d"
TEXT = "#f3f8ff"
ACCENT = "#82c9ff"
PRIMARY = "#215ab7"
MUTED = "#b9cde9"
RIM = "#7399c1"
SEND_FILL = "#a9d6ff"


def file_reference(path, left, right):
    """Quote one explicit file in a draft. Leave adjacent punctuation intact."""
    if not path or '"' in path or not path.isprintable():
        raise ValueError("Choose a file name without quotes or control characters.")
    before = " " if left and not left.isspace() else ""
    after = "" if right and (right.isspace() or right in ".,?!:;)") else " "
    return f'{before}"{path}"{after}'


def draw_flame(canvas, size, background, flame, inner):
    """Draw the same small flame on each desktop surface."""
    canvas.configure(bg=background)
    canvas.delete("all")
    try:
        from PIL import ImageTk
        canvas.flame_image = ImageTk.PhotoImage(flame_icon().resize((size, size)), master=canvas)
        canvas.create_image(int(canvas.cget("width")) / 2, int(canvas.cget("height")) / 2,
                            image=canvas.flame_image)
        return
    except (ImportError, OSError):
        pass
    width = int(canvas.cget("width"))
    height = int(canvas.cget("height"))
    scale = size / 48
    left = (width - size) / 2
    top = (height - size) / 2

    def shape(points, color):
        vertices = [coordinate * scale + (left if index % 2 == 0 else top)
                    for index, coordinate in enumerate(points)]
        canvas.create_polygon(*vertices, fill=color, smooth=True, splinesteps=24)

    shape((27, 1, 29, 12, 39, 20, 44, 31, 38, 42, 27, 47,
           13, 44, 5, 35, 7, 23, 15, 15, 19, 26, 25, 17), flame)
    shape((28, 23, 28, 30, 34, 36, 30, 43, 22, 45,
           16, 39, 18, 32, 23, 35, 25, 29), inner)


def style_button(button, theme, role="secondary"):
    """Use native focus and active states with the desktop palette."""
    background = button.master.cget("bg")
    if role == "primary":
        fill, text, hover = theme["btn_bg"], theme["btn_text"], theme["primary_hover"]
        disabled = "#dde8ff"
    elif role == "stop":
        fill, text, hover = theme["stop_bg"], theme["stop_text"], theme["stop_hover"]
        disabled = theme["placeholder"]
    else:
        fill, text, hover = background, theme["text"], theme["hover"]
        disabled = theme["placeholder"]
    button.configure(bg=fill, fg=text, activebackground=hover, activeforeground=text,
                     disabledforeground=disabled, highlightthickness=2,
                     highlightbackground=background, highlightcolor=theme["accent"])


def escape_sequence(previous, current):
    """Return the Stop decision for monotonic nanosecond key timestamps."""
    if previous is not None and 0 <= current - previous <= 650_000_000:
        return True, None
    return False, current


def dialogue_matches(reply, current, request_id, generation, pause_generation, dialogue_id):
    """The service reserves the next pause generation for this dialogue."""
    return (reply.get("dialogue_id") == dialogue_id
            and reply.get("request_id") == request_id
            and type(reply.get("generation")) is int and reply["generation"] == generation
            and type(reply.get("pause_generation")) is int
            and reply["pause_generation"] == pause_generation + 1
            and reply.get("service_epoch") == current.get("service_epoch")
            and current.get("busy") is True and current.get("task_state") == "paused"
            and current.get("request_id") == request_id
            and current.get("generation") == generation
            and current.get("pause_generation") == reply["pause_generation"])


def submit_task(base, endpoint, payload, *, timeout=(3, None)):
    """Return a terminal reply or an unknown outcome for the local submission."""
    try:
        response = api_post(f"{base}/{endpoint}", json=payload, timeout=timeout)
        data = response.json()
        if (isinstance(data, dict) and data.get("request_id") == payload["request_id"]
                and data.get("service_epoch") == payload["service_epoch"]
                and type(data.get("generation")) is int and data["generation"] > 0
                and data.get("task_state") in ("completed", "stopped", "failed")):
            return data.get("response", data.get("error", "(no response)")), "reply", data
        if (400 <= response.status_code < 500 and isinstance(data, dict)
                and "request_id" not in data and isinstance(data.get("error"), str)):
            return f"[Error {response.status_code}] {data['error']}", "reply", {}
    except (OSError, ValueError, requests.RequestException):
        pass
    return "The service did not confirm the request outcome. Check task state.", "unknown", {}


def observe_submission(task, request_id, generation, outcome_unknown):
    """Bind the observed generation and detect completion or replacement."""
    if request_id is None:
        return generation, False
    if task.get("busy") and task.get("request_id") == request_id:
        return task["generation"], False
    last = task.get("last_task") or {}
    if last.get("request_id") == request_id:
        generation = last["generation"]
        if outcome_unknown:
            return generation, True
    return generation, generation is not None and task.get("generation", 0) > generation


def current_task_reply(task, reply):
    """A newer task snapshot supersedes an older request reply."""
    generation = task.get("generation", 0)
    return (task.get("service_epoch") == reply["service_epoch"]
            and generation <= reply["generation"]
            and not (generation == reply["generation"] and task.get("busy")
                     and task.get("request_id") != reply["request_id"]))


def current_preview_reply(task, reply, canceled_request):
    return (current_task_reply(task, reply)
            and bool(reply.get("pending_confirmation"))
            and isinstance(reply.get("approval_id"), str)
            and reply["request_id"] != canceled_request
            and not (task.get("generation") == reply["generation"]
                     and not task.get("busy") and not task.get("has_preview")))


def control_target(task, service_busy, request_id, generation, approval_request, approval_generation):
    """Select the actual service task before a local submission or preview."""
    if service_busy:
        return task["request_id"], task["generation"]
    if request_id is not None:
        return request_id, generation
    if approval_request is not None:
        return approval_request, approval_generation
    if task.get("has_preview"):
        last = task["last_task"]
        return last["request_id"], last["generation"]
    return None, None


def task_can_stop(task, service_busy, request_id, approval_id):
    if service_busy:
        return bool(task.get("display", {}).get("can_stop"))
    return bool(request_id or approval_id or task.get("has_preview"))


class TaskEvents:
    """One bounded long wait per viewer. No screen access or model use."""

    def __init__(self, base):
        self.base = base
        self.epoch = ""
        self.sequence = -1

    def next(self):
        response = api_post(self.base + "/task-events",
                            json={"epoch": self.epoch, "after": self.sequence}, timeout=13)
        response.raise_for_status()
        data = response.json()
        if (not isinstance(data, dict) or not isinstance(data.get("epoch"), str) or type(data.get("sequence")) is not int
                or data["sequence"] < 0 or not isinstance(data.get("task"), dict)):
            raise ValueError("Invalid task event.")
        task = data["task"]
        if (type(task.get("busy")) is not bool or type(task.get("generation")) is not int
                or not isinstance(task.get("display"), dict) or "request_id" not in task
                or "task_state" not in task or "last_task" not in task
                or type(task.get("conversation_generation")) is not int
                or type(task.get("has_preview")) is not bool
                or task.get("service_epoch") != data["epoch"]):
            raise ValueError("Invalid task state.")
        self.epoch, self.sequence = data["epoch"], data["sequence"]
        return data


def progress_view(progress):
    """Display only a real, bounded total and actual reported outcomes."""
    if not isinstance(progress, dict) or progress.get("unit") not in ("files", "steps", "records"):
        return None
    total, reported, verified, exceptions = (progress.get(key) for key in
                                              ("total", "reported", "verified", "exceptions"))
    if (any(type(value) is not int for value in (total, reported, verified, exceptions))
            or not 0 < total or not 0 <= verified + exceptions <= reported <= total):
        return None
    return total, reported, verified, exceptions, progress["unit"]


def clamp_position(area, width, height, position=None, margin=8):
    """Return a position in one work area, or None if the control cannot fit."""
    left, top, right, bottom = area
    if width > right - left or height > bottom - top:
        return None
    x, y = position if position is not None else (
        left + (right - left - width) // 2, top + margin)
    return max(left, min(x, right - width)), max(top, min(y, bottom - height))


def _nearest(areas, point):
    x, y = point
    return min(areas, key=lambda a: (
        x - max(a[0], min(x, a[2]))) ** 2 + (y - max(a[1], min(y, a[3]))) ** 2)


def work_area(root, point):
    """Use platform work areas. Return None if the compositor owns placement."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class MonitorInfo(ctypes.Structure):
                _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                            ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

            user = ctypes.WinDLL("user32", use_last_error=True)
            user.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            user.MonitorFromPoint.restype = wintypes.HMONITOR
            user.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
            user.GetMonitorInfoW.restype = wintypes.BOOL
            monitor = user.MonitorFromPoint(wintypes.POINT(*point), 2)
            info = MonitorInfo()
            info.size = ctypes.sizeof(info)
            if user.GetMonitorInfoW(monitor, ctypes.byref(info)):
                return info.work.left, info.work.top, info.work.right, info.work.bottom
        elif sys.platform == "darwin":
            from AppKit import NSScreen
            screens = NSScreen.screens()
            origin = screens[0].frame().size.height
            areas = []
            for screen in screens:
                frame = screen.visibleFrame()
                x, y = frame.origin.x, origin - frame.origin.y - frame.size.height
                areas.append((round(x), round(y), round(x + frame.size.width),
                              round(y + frame.size.height)))
            return _nearest(areas, point)
        elif (sys.platform.startswith("linux") and root.tk.call("tk", "windowingsystem") == "x11"
              and not os.environ.get("WAYLAND_DISPLAY")
              and os.environ.get("XDG_SESSION_TYPE", "").lower() != "wayland"):
            # These queries read work-area geometry only. They never inspect
            # windows, desktop content, pointers, or keyboard input.
            props = subprocess.run(["xprop", "-root", "_NET_CURRENT_DESKTOP", "_NET_WORKAREA"],
                                   capture_output=True, text=True, timeout=0.25, check=True).stdout
            lines = dict(line.split(" = ", 1) for line in props.splitlines() if " = " in line)
            desktop = int(lines["_NET_CURRENT_DESKTOP(CARDINAL)"])
            values = [int(value) for value in lines["_NET_WORKAREA(CARDINAL)"].split(",")]
            x, y, w, h = values[desktop * 4:desktop * 4 + 4]
            monitors = subprocess.run(["xrandr", "--listactivemonitors"], capture_output=True,
                                      text=True, timeout=1, check=True).stdout
            areas = []
            for width, height, mx, my in re.findall(
                    r"(\d+)/\d+x(\d+)/\d+([+-]\d+)([+-]\d+)", monitors):
                mx, my, width, height = map(int, (mx, my, width, height))
                area = max(x, mx), max(y, my), min(x + w, mx + width), min(y + h, my + height)
                if area[0] < area[2] and area[1] < area[3]:
                    areas.append(area)
            if areas:
                return _nearest(areas, point)
            if w > 0 and h > 0:
                return x, y, x + w, y + h
    except (ImportError, OSError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
        pass
    return None


def flame_icon():
    """Recolor the original flame for the runtime icon. Retain its alpha."""
    from PIL import Image
    source = Path(__file__).resolve().parents[1] / "desktop" / "EmberOS.ico"
    with Image.open(source) as original:
        icon = original.convert("RGBA")
    pixels = []
    rgba = icon.tobytes()
    for offset in range(0, len(rgba), 4):
        red, green, blue, alpha = rgba[offset:offset + 4]
        if red > blue + 12 and red > green:
            # The orange flame has a range of highlights in the original.
            mix = min(1, green / max(red, 1))
            color = (round(130 + 58 * mix), round(171 + 64 * mix), 255)
        else:
            color = (11, 25, 51)
        pixels.append((*color, alpha))
    icon.putdata(pixels)
    return icon


class CompactControl:
    """A task control and text launcher with an independent, unsaved draft."""

    def __init__(self, gui):
        import tkinter as tk

        self.gui = gui
        self.tk_error = tk.TclError
        self.root = gui.root
        self.window = tk.Toplevel(self.root, name="compact")
        self.window.withdraw()
        self.window.title("EmberOS task control")
        self.window.configure(bg=RIM, padx=1, pady=1)
        self.window.resizable(False, False)
        self.window.protocol("WM_DELETE_WINDOW", gui._expand_task)
        self.window.bind("<Escape>", self._escape)
        self.window.bind("<KeyRelease-Escape>", gui._release_escape)
        self.window.bind("<F6>", lambda event: gui._expand_task())
        self.window.bind("<Control-q>", lambda event: gui._on_close())
        self.scale = max(1.0, float(self.root.tk.call("tk", "scaling")) / (96 / 72))
        self.area = None
        self.visible = False
        self.mode = "idle"
        self.terminal = None
        self.geometry = None
        self.position = None
        self.drag = None
        self.dragged = False

        panel = self.panel = tk.Frame(self.window, name="panel", bg=BASE, padx=7, pady=5)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)
        self.mark = self._flame()
        self.trigger = self._button("trigger", "Ask", self._activate)
        self.trigger.configure(image=self.mark, compound="left", cursor="hand2")
        self.trigger.bind("<ButtonPress-1>", self._start_drag)
        self.trigger.bind("<B1-Motion>", self._move)
        self.trigger.bind("<ButtonRelease-1>", self._end_drag)
        self.draft = tk.StringVar(self.window)
        self.composer = tk.Entry(panel, name="composer", textvariable=self.draft,
                                 width=32, takefocus=True, font=(gui.font_family, 12), bg=BASE, fg=TEXT,
                                 insertbackground=ACCENT, selectbackground=PRIMARY,
                                 selectforeground=TEXT, relief="flat", bd=6,
                                 highlightthickness=1, highlightbackground=BASE,
                                 highlightcolor=ACCENT, exportselection=False)
        self.composer.bind("<Return>", self._send)
        self.composer.bind("<FocusIn>", lambda event: self.refresh_submission())
        self.send = self._button("send", "Send", self._send, role="primary")
        self.title = tk.Label(panel, name="status", text="", bg=BASE, fg=TEXT,
                              font=(gui.font_family, 10), anchor="w", padx=5)
        self.pause = self._button("pause", "Pause", gui._on_pause)
        self.pause.configure(state="disabled")
        self.stop = self._button("stop", "Stop", gui._on_interrupt, role="stop")
        self.talk = self._button("talk", "Talk", self._talk, role="voice")
        self.detail = self._button("mute", "Mute", lambda: gui._voice_command("mute"), role="voice")
        self.read = self._button("read_reply", "Read reply", gui._read_reply)
        self.expand = self._button("details", "Details", gui._expand_task)
        self.hint = tk.Label(panel, name="hint", text="", bg=BASE, fg=MUTED,
                             font=(gui.font_family, 9), anchor="w")
        self.voice_hint = tk.Label(panel, name="voice_status", bg=BASE, fg=ACCENT,
                                   font=(gui.font_family, 9), anchor="w", justify="left",
                                   wraplength=round(460 * self.scale))
        for widget, column in ((self.trigger, 0), (self.composer, 1), (self.title, 1),
                               (self.send, 2), (self.pause, 2), (self.talk, 3),
                               (self.detail, 4), (self.stop, 5), (self.read, 6), (self.expand, 7)):
            widget.grid(row=0, column=column, sticky="ew", padx=1)
        self.hint.grid(row=1, column=1, columnspan=7, sticky="w", padx=6)
        self.voice_hint.grid(row=2, column=1, columnspan=7, sticky="ew", padx=6, pady=(3, 0))
        self.draft.trace_add("write", self._draft_changed)
        self._layout()

    def apply_theme(self):
        # The edge control has a fixed high-contrast palette.
        pass

    def _draft_changed(self, *_):
        if not self.draft.get().strip():
            self.gui.voice_reviews.pop("compact", None)
        self.refresh_submission()

    def _talk(self):
        self.gui._talk(compact=True)

    def review_voice_draft(self, text):
        previous = self.draft.get()
        self.draft.set(previous + " " + text if previous else text)
        self._set_mode("composer")
        self.show()

    def _flame(self):
        import tkinter as tk

        try:
            from PIL import ImageTk
            size = round(26 * self.scale)
            return ImageTk.PhotoImage(flame_icon().resize((size, size)), master=self.window)
        except (ImportError, OSError, tk.TclError):
            pass

        # A blue flame for installations without Pillow.
        rows = (
            ".......o........",
            ".......oo.......",
            ".......ooo......",
            "......ooooo.....",
            ".....ooooooo....",
            "....oooooooo....",
            "...ooooooooo....",
            "..oooooo.oooo...",
            "..ooooo..ooooo..",
            ".ooooo..oooooo..",
            ".oooo...ooooooo.",
            ".oooo..ooiooooo.",
            ".oooo.oiiiooooo.",
            ".oooooiiiiioooo.",
            "..ooooiiiiiooo..",
            "...oooiiiiioo...",
            "....oooiiioo....",
            "......oooo......",
        )
        size = max(1, round(self.scale))
        mark = tk.PhotoImage(master=self.window, width=16 * size, height=len(rows) * size)
        for y, row in enumerate(rows):
            for x, pixel in enumerate(row):
                if pixel != ".":
                    mark.put(ACCENT if pixel == "o" else "#D2EDFF",
                             to=(x * size, y * size, (x + 1) * size, (y + 1) * size))
        return mark

    def _button(self, name, text, command, role="secondary"):
        import tkinter as tk

        fill, foreground, hover = BASE, MUTED, "#233b58"
        if role == "primary":
            fill, foreground, hover = SEND_FILL, BASE, "#d1e9ff"
        elif role == "stop":
            fill, foreground, hover = "#47283e", "#ffd0dc", "#653a50"
        elif role == "voice":
            foreground = ACCENT
        elif name == "trigger":
            foreground = TEXT
        weight = "bold" if role != "secondary" or name == "trigger" else "normal"
        button = tk.Button(self.panel, name=name, text=text, command=command, takefocus=True,
                           bg=fill, fg=foreground, activebackground=hover, activeforeground=foreground,
                           disabledforeground="#9db3cf", font=(self.gui.font_family, 10, weight),
                           padx=9, pady=5, bd=0, relief="flat", highlightthickness=1,
                           highlightbackground=BASE, highlightcolor=ACCENT)
        button.bind("<Return>", lambda event: button.invoke())
        return button

    def _start_drag(self, event):
        if self.area is None or not self.window.overrideredirect():
            return
        self.drag = (event.x_root, event.y_root, self.window.winfo_x(), self.window.winfo_y())
        self.dragged = False
        return "break"

    def _move(self, event):
        if self.drag is None:
            return
        start_x, start_y, left, top = self.drag
        dx, dy = event.x_root - start_x, event.y_root - start_y
        if not self.dragged and max(abs(dx), abs(dy)) < round(4 * self.scale):
            return "break"
        self.dragged = True
        width, height = self.window.winfo_width(), self.window.winfo_height()
        if self.area is not None:
            position = clamp_position(self.area, width, height, (left + dx, top + dy))
            if position is not None:
                self.position = (position[0] + width // 2, position[1])
                self._place()
        return "break"

    def _end_drag(self, event):
        if self.drag is None:
            return
        self._move(event)
        self.drag = None
        if (not self.dragged and 0 <= event.x < self.trigger.winfo_width()
                and 0 <= event.y < self.trigger.winfo_height()):
            self.trigger.invoke()
        self.dragged = False
        return "break"

    def _layout(self):
        for widget in (self.composer, self.send, self.title, self.pause, self.talk,
                       self.detail, self.stop, self.read, self.expand, self.hint, self.voice_hint):
            widget.grid_remove()
        self.trigger.configure(text="Ask" if self.mode == "idle" else "")
        if self.mode == "composer":
            self.composer.grid()
            self.send.grid()
        elif self.mode == "task":
            self.title.grid()
            self.stop.grid()
        elif self.mode == "result":
            self.title.grid()
        if self.mode != "idle":
            self.expand.grid()
        self.refresh_submission()

    def _set_mode(self, mode):
        if mode != self.mode:
            self.mode = mode
            self._layout()
            if self.visible:
                self._place(refresh=True)

    def refresh_submission(self):
        reason = self.gui._compact_blocker()
        can_send = not reason and bool(self.draft.get().strip())
        self.send.configure(state="normal" if can_send else "disabled",
                            bg=SEND_FILL if can_send else PANEL)
        if self.mode == "task":
            if self.pause.cget("state") != "disabled":
                self.pause.grid()
            else:
                self.pause.grid_remove()
        if self.mode == "composer":
            self.hint.configure(text=reason)
            if reason:
                self.hint.grid()
            else:
                self.hint.grid_remove()
        if self.mode != "idle":
            mode = self.gui.voice_mode
            if mode in ("idle", "speech"):
                self.talk.grid()
            else:
                self.talk.grid_remove()
            if mode == "idle":
                self.detail.grid_remove()
            else:
                self.detail.grid()
                self.detail.configure(state="disabled" if mode == "muting" else "normal")
            self.read.configure(state=self.gui.voice_read.cget("state"), text=self.gui.voice_read.cget("text"))
            if mode != "speech" and (mode != "idle" or not self.gui.last_reply):
                self.read.grid_remove()
            else:
                self.read.grid()
            self.voice_hint.configure(text=self.gui.voice_status.cget("text"))
            self.voice_hint.grid()
        if self.visible:
            self._place()

    def _send(self, _event=None):
        text = self.draft.get()
        if self.mode == "composer" and self.gui._send_message(compact_text=text):
            self.draft.set("")
        self.refresh_submission()
        return "break"

    def _escape(self, event):
        if self.mode == "task" or self.gui.voice_mode != "idle":
            return self.gui._on_escape(event)
        if self.mode in ("composer", "result"):
            self._set_mode("idle")
            self.trigger.focus_set()
        return "break"

    def _activate(self):
        if self.mode == "task":
            self.gui._expand_task()
        elif self.mode == "composer" and self.gui.voice_mode == "idle":
            self._set_mode("idle")
        else:
            self.gui._open_compact()

    def open_composer(self):
        self._set_mode("composer")
        self.show()
        self.refresh_submission()
        self._focus(self.composer)

    def _focus(self, widget):
        # Only an explicit launcher action can move focus to this window.
        if self.window.overrideredirect():
            widget.focus_force()
        else:
            widget.focus_set()

    def _size(self):
        self.window.update_idletasks()
        width = self.window.winfo_reqwidth()
        if self.mode == "composer":
            width = max(round(480 * self.scale), width)
        return width, self.window.winfo_reqheight()

    def _place(self, *, refresh=False):
        width, height = self._size()
        if refresh:
            center = self.position if self.position is not None else self.root.winfo_pointerxy()
            self.area = work_area(self.root, center)
            if (self.area is None and self.root.tk.call("tk", "windowingsystem") == "x11"
                    and not os.environ.get("WAYLAND_DISPLAY")
                    and os.environ.get("XDG_SESSION_TYPE", "").lower() != "wayland"):
                self.area = (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        if self.area is not None:
            width = min(width, self.area[2] - self.area[0])
            anchor = None if self.position is None else (self.position[0] - width // 2, self.position[1])
            position = clamp_position(self.area, width, height, position=anchor,
                                      margin=round(8 * self.scale))
        else:
            position = None
        geometry = f"{width}x{height}"
        if position is not None:
            geometry += f"+{position[0]}+{position[1]}"
        if bool(self.window.overrideredirect()) != (position is not None):
            self.window.overrideredirect(position is not None)
        if geometry != self.geometry:
            self.window.geometry(geometry)
            self.geometry = geometry

    def show(self):
        if not self.visible:
            self._place(refresh=True)
            try:
                self.window.attributes("-topmost", True)
            except self.tk_error:
                pass
            self.window.deiconify()
            self.visible = True

    def hide(self):
        if self.visible:
            self.window.withdraw()
            self.visible = False

    def update(self, title, state, progress, microphone, can_pause, can_resume, can_stop,
               *, active, review, terminal, pending_control, keyboard=False):
        # Only the service state and bounded progress appear in the overlay.
        mute_visible = microphone in ("Mic on", "Mic request", "Speech output", "Mute requested")
        status = state
        view = progress_view(progress)
        if view:
            total, reported, verified, exceptions, unit = view
            status += f" · {verified}/{total} {unit}"
        if mute_visible:
            status += f" · {microphone}"

        if active or review:
            self.terminal = None
            self.title.configure(text=status)
            self.pause.configure(text="Resume" if can_resume else "Pause",
                                 state="normal" if (can_pause or can_resume) and not pending_control else "disabled")
            self.stop.configure(state="normal" if can_stop else "disabled")
            if not self.gui.compact_collapsed or keyboard:
                self._set_mode("task")
                self.show()
            if keyboard:
                self._focus(self.stop if can_stop else self.expand)
        elif keyboard:
            self.open_composer()
        elif self.mode == "task":
            if terminal is not None:
                self.terminal = terminal
                self.title.configure(text=status)
                self._set_mode("result")
            else:
                self._set_mode("idle")
        elif self.mode == "result" and terminal is not None:
            # Acknowledgement and final state can share one request ID.
            self.terminal = terminal
            self.title.configure(text=status)
        elif mute_visible and self.mode == "idle" and not self.gui.compact_collapsed:
            self._set_mode("composer")

        self.refresh_submission()
        self.show()

    def close(self):
        self.hide()
        self.window.destroy()
