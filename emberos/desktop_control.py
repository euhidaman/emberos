"""Shared desktop protocol and the portable, opaque compact control."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from emberos.local_access import access_directory, api_post

BASE = "#0B1933"
PANEL = "#172C50"
TEXT = "#F3F8FF"
MUTED = "#B9CDE9"
ACCENT = "#82C9FF"
PRIMARY = "#215AB7"
DANGER = "#FF8CA3"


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
            and current.get("busy") is True and current.get("task_state") == "paused"
            and current.get("request_id") == request_id
            and current.get("generation") == generation
            and current.get("pause_generation") == reply["pause_generation"])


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
                or type(task.get("has_preview")) is not bool):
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


def clamp_position(area, width, height, position=None, margin=24):
    """Return a position in one work area, or None if the control cannot fit."""
    left, top, right, bottom = area
    if width > right - left or height > bottom - top:
        return None
    x, y = position if position is not None else (
        left + (right - left - width) // 2, bottom - height - margin)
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
    """A separate control with the same callbacks as the main task panel."""

    def __init__(self, gui):
        import tkinter as tk
        from tkinter import ttk
        self.gui = gui
        self.tk_error = tk.TclError
        self.root = gui.root
        self.window = tk.Toplevel(self.root)
        self.window.withdraw()
        self.window.title("EmberOS task control")
        self.window.configure(bg=ACCENT, padx=1, pady=1)
        self.window.resizable(False, False)
        self.window.protocol("WM_DELETE_WINDOW", gui._expand_task)
        self.window.bind("<Escape>", gui._on_escape)
        self.window.bind("<KeyRelease-Escape>", gui._release_escape)
        self.window.bind("<F6>", lambda event: gui._expand_task())
        self.scale = max(1.0, float(self.root.tk.call("tk", "scaling")) / (96 / 72))
        self.position_file = access_directory() / "compact-tk.json"
        self.position = self._load_position()
        self.area = None
        self.drag = None
        self.visible = False
        self.topmost = False
        self.dismiss = None
        self.terminal = None
        self.tooltip = None
        self.tooltip_timer = None

        self.panel = panel = tk.Frame(self.window, bg=PANEL, padx=8, pady=5)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)
        mark = tk.Canvas(panel, width=round(26 * self.scale), height=round(32 * self.scale),
                         bg=PANEL, highlightthickness=0, takefocus=True)
        def shape(points, color):
            mark.create_polygon(*(coord * self.scale for coord in points),
                                fill=color, smooth=True, splinesteps=12)
        shape((12, 0, 12, 8, 5, 13, 0, 20, 9, 27, 6, 21, 13, 16, 19, 11), "#BCEBFF")
        shape((19, 9, 21, 14, 15, 19, 11, 22, 13, 28, 26, 24), ACCENT)
        mark.grid(row=0, column=0, rowspan=2, padx=(0, 6))
        mark.bind("<ButtonPress-1>", self._start_drag)
        mark.bind("<B1-Motion>", self._move)
        mark.bind("<ButtonRelease-1>", self._end_drag)
        mark.bind("<Return>", lambda event: gui._expand_task())

        self.title = tk.Label(panel, text="Task active", bg=PANEL, fg=TEXT,
                              font=(gui.font_family, 11, "bold"), anchor="w",
                              wraplength=round(144 * self.scale), justify="left",height=1)
        self.title.grid(row=0, column=1, sticky="ew")
        self.detail = tk.Button(panel, text="", bg=PANEL, fg=MUTED, anchor="w",
                                font=(gui.font_family, 9), bd=0, padx=0, pady=0,
                                highlightthickness=1, highlightbackground=PANEL, highlightcolor=ACCENT,
                                disabledforeground=MUTED, command=lambda: gui._voice_command("mute"),
                                wraplength=round(156 * self.scale), justify="left",height=2)
        self.detail.grid(row=1, column=1, sticky="ew")
        self.buttons = tk.Frame(panel, bg=PANEL)
        self.buttons.grid(row=0, column=2, rowspan=2, sticky="e")
        self.pause = self._button(self.buttons, "Pause", gui._on_pause)
        self.pause.pack(side="left", padx=2)
        self.stop = self._button(self.buttons, "Stop", gui._on_interrupt, danger=True)
        self.stop.pack(side="left", padx=2)
        self.expand = self._button(self.buttons, "Details", gui._expand_task)
        self.expand.pack(side="left", padx=2)
        for widget, help_text in ((self.pause,"Pause or resume the current task."),
                                  (self.stop,"Stop the task. Press Escape twice."),
                                  (self.expand,"Open task details and review."),
                                  (self.detail,"Mute the microphone or silence speech."),
                                  (mark,"Drag to move the control.")):
            widget.bind("<Enter>",lambda event,w=widget,t=help_text:self._schedule_tip(w,t),add="+")
            widget.bind("<Leave>",lambda event:self._dismiss_tip(),add="+")
            widget.bind("<ButtonPress-1>",lambda event:self._dismiss_tip(),add="+")
        style = ttk.Style(self.window)
        style.configure("Ember.Compact.Horizontal.TProgressbar", background=ACCENT, troughcolor=BASE)
        self.track = ttk.Progressbar(panel, style="Ember.Compact.Horizontal.TProgressbar",
                                     mode="determinate", length=8)
        self.track.grid(row=3, column=0, columnspan=5, sticky="ew", pady=(3, 0))
        self.track.grid_remove()
        panel.rowconfigure(3,minsize=4)

    def _button(self, parent, text, command, danger=False):
        import tkinter as tk
        return tk.Button(parent, text=text, command=command, takefocus=True,
                         bg=DANGER if danger else PRIMARY, fg=BASE if danger else TEXT,
                         activebackground=ACCENT, activeforeground=BASE, padx=4, pady=5,
                         width=5 if danger else 7 if text == "Details" else 6,
                         bd=0, highlightthickness=2, highlightbackground=PANEL,
                         highlightcolor=ACCENT)

    def _schedule_tip(self, widget, text):
        self._dismiss_tip()
        if self.area is None:
            # The compositor owns placement. Keep the labeled controls visible.
            return
        self.tooltip_timer = self.window.after(700,lambda:self._show_tip(widget,text))

    def _show_tip(self, widget, text):
        import tkinter as tk
        self.tooltip_timer = None
        if not self.visible or self.area is None or self.drag is not None:
            return
        tip = self.tooltip = tk.Toplevel(self.window)
        tip.withdraw()
        tip.overrideredirect(True)
        tk.Label(tip,text=text,bg=BASE,fg=TEXT,padx=8,pady=4).pack()
        tip.update_idletasks()
        width,height=tip.winfo_reqwidth(),tip.winfo_reqheight()
        position=clamp_position(self.area,width,height,
                                (widget.winfo_rootx(),self.window.winfo_rooty()-height-4))
        if position is None:
            self._dismiss_tip()
            return
        tip.geometry(f"{width}x{height}+{position[0]}+{position[1]}")
        tip.deiconify()

    def _dismiss_tip(self):
        if self.tooltip_timer is not None:
            self.window.after_cancel(self.tooltip_timer)
            self.tooltip_timer=None
        if self.tooltip is not None:
            self.tooltip.destroy()
            self.tooltip=None

    def _load_position(self):
        try:
            with self.position_file.open() as stream:
                data = json.loads(stream.read(256))
            if isinstance(data, list) and len(data) == 2 and all(type(v) is int for v in data):
                return tuple(data)
        except (OSError, ValueError):
            pass
        return None

    def _save_position(self):
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.position_file.parent,
                                             delete=False) as stream:
                name = stream.name
                json.dump(self.position, stream)
            os.replace(name, self.position_file)
        except OSError:
            if name is not None:
                Path(name).unlink(missing_ok=True)

    def _size(self):
        self.window.update_idletasks()
        return (max(round(420 * self.scale), self.window.winfo_reqwidth()),
                max(round(72 * self.scale), self.window.winfo_reqheight()))

    def _place(self):
        self.buttons.grid(row=0,column=2,rowspan=2,columnspan=1,sticky="e")
        width, height = self._size()
        center = self.root.winfo_pointerxy()
        if self.position is not None:
            center = self.position[0] + width // 2, self.position[1] + height // 2
        self.area = work_area(self.root, center)
        if self.area is not None and self.area[2] - self.area[0] < width:
            self.buttons.grid(row=2, column=0, columnspan=3, rowspan=1, sticky="ew")
            self.window.update_idletasks()
            width = min(width, self.area[2] - self.area[0])
            height = max(height, self.window.winfo_reqheight())
        position = (clamp_position(self.area, width, height, self.position, round(24 * self.scale))
                    if self.area is not None else None)
        self.window.overrideredirect(position is not None)
        if position is None:
            # Managed windows preserve the compositor's placement and move controls.
            self.window.geometry(f"{width}x{height}")
        else:
            self.window.geometry(f"{width}x{height}+{position[0]}+{position[1]}")

    def show(self, active, *, keyboard=False):
        if self.dismiss is not None:
            self.window.after_cancel(self.dismiss)
            self.dismiss = None
        if not self.visible:
            self._place()
            self.window.deiconify()
            self.visible = True
        if self.topmost != active:
            try:
                self.window.attributes("-topmost", active)
                self.topmost = active
            except self.tk_error:
                pass
        if keyboard:
            self.stop.focus_force()

    def hide(self):
        self._dismiss_tip()
        if self.dismiss is not None:
            self.window.after_cancel(self.dismiss)
            self.dismiss = None
        if self.visible:
            try:
                self.window.attributes("-topmost", False)
                self.topmost = False
            except self.tk_error:
                pass
            self.window.withdraw()
            self.visible = False

    def update(self, title, state, progress, microphone, can_pause, can_resume, can_stop,
               *, active, review, terminal, pending_control, keyboard=False):
        view = progress_view(progress)
        self.title.configure(text=("• " if active and view is None else "") + title)
        detail = state + " · " + microphone
        if view:
            total, reported, verified, exceptions, unit = view
            detail += f" · {verified}/{total} {unit}"
            self.track.configure(maximum=total, value=verified)
            self.track.grid()
        else:
            self.track.grid_remove()
        mute_enabled = microphone in ("Mic on", "Mic request", "Speech output")
        self.detail.configure(text=detail if not mute_enabled else detail + " (Mute)",
                              state="normal" if mute_enabled else "disabled")
        self.pause.configure(text="Resume" if can_resume else "Pause",
                             state="normal" if (can_pause or can_resume) and not pending_control else "disabled")
        self.stop.configure(state="normal" if can_stop else "disabled")
        if self.visible and self.drag is None:
            self.window.update_idletasks()
            required = max(round(72 * self.scale), self.window.winfo_reqheight())
            if required != self.window.winfo_height():
                self.window.geometry(f"{self.window.winfo_width()}x{required}")
        if active or review or keyboard:
            self.terminal = None
            if not self.gui.compact_collapsed or keyboard:
                self.show(active, keyboard=keyboard)
        elif terminal is not None and terminal != self.terminal and self.visible:
            self.terminal = terminal
            self.show(False)
            self.dismiss = self.window.after(1800, self.hide)
        elif terminal is None:
            self.hide()

    def _start_drag(self, event):
        if self.area is not None:
            self.drag = (event.x_root - self.window.winfo_x(),
                         event.y_root - self.window.winfo_y())

    def _move(self, event):
        if self.drag is None:
            return
        # Clamp on the current monitor during a drag. On release, refresh
        # the monitor geometry and persist only the control location.
        width, height = self._size()
        position = clamp_position(self.area, width, height,
                                  (event.x_root - self.drag[0], event.y_root - self.drag[1]))
        if position is not None:
            self.window.geometry(f"+{position[0]}+{position[1]}")
        self.position = (event.x_root - self.drag[0], event.y_root - self.drag[1])

    def _end_drag(self, event):
        if self.drag is None:
            return
        self.drag = None
        self._place()
        self.window.update_idletasks()
        self.position = self.window.winfo_x(), self.window.winfo_y()
        self._save_position()

    def close(self):
        self.hide()
        self.window.destroy()
