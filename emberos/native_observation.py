"""Optional native accessibility readers and exact checkbox operations."""
from dataclasses import dataclass
import math
import os
from pathlib import Path
import sys

from emberos.config import ROOT_DIR
from emberos.policy import PolicyError

MAX_WINDOWS = 48
MAX_NODES = 256
MAX_CONTROLS = 32
MAX_DEPTH = 24
MAX_LABEL = 96


class ObservationError(PolicyError):
    pass


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    start: str
    executable: str
    device: int
    inode: int

    def public(self):
        return {"pid": self.pid, "start": self.start, "application": Path(self.executable).name}


def _interpreter(executable):
    name = Path(executable).stem.casefold()
    return name.startswith(("python", "pypy")) or name in ("dotnet", "mono", "mono-sgen")


def _ember_process(executable, arguments):
    # Inspect only interpreter invocation metadata. Never retain or return
    # arbitrary application arguments as part of an observation.
    path = Path(executable)
    if (path.name.casefold().startswith("emberos")
            or path.is_relative_to(ROOT_DIR / "desktop")
            or path.is_relative_to(ROOT_DIR / "emberos")):
        return True
    if _interpreter(executable):
        if (sum(len(arg) + 1 for arg in arguments) > 8193
                or not any(arg and not arg.startswith("-") for arg in arguments[1:])):
            # A transient, interactive or oversized invocation has no
            # verifiable app entry point.
            return True
    for arg in arguments:
        value = arg.replace("\\", "/").casefold()
        if value in ("-c", "-"):
            # A dynamic interpreter program has no verifiable app entry point.
            return True
        if (value == "emberos" or value.startswith("emberos.")
                or "/emberos/" in value or value.endswith("/emberos")
                or Path(value).name.startswith("emberos.desktop")):
            return True
    return False


def process_identity(pid):
    """Check owner and creation time. Exclude every EmberOS client process."""
    if type(pid) is not int or pid <= 0 or pid == os.getpid():
        return None
    try:
        if sys.platform.startswith("linux"):
            proc = Path("/proc") / str(pid)
            if proc.stat().st_uid != os.getuid():
                return None
            before = (proc / "stat").read_text().rsplit(")", 1)[1].split()
            if before[0] in ("Z", "X"):
                return None
            executable = os.readlink(proc / "exe")
            arguments = []
            command = None
            if _interpreter(executable):
                with (proc / "cmdline").open("rb") as stream:
                    command = stream.read(8193)
                if not command or len(command) > 8192:
                    return None
                arguments = os.fsdecode(command).split("\0")
            info = (proc / "exe").stat()
            after = (proc / "stat").read_text().rsplit(")", 1)[1].split()
            after_info = (proc / "exe").stat()
            if (before[19] != after[19] or after[0] in ("Z", "X")
                    or executable != os.readlink(proc / "exe")
                    or (info.st_dev, info.st_ino) != (after_info.st_dev, after_info.st_ino)):
                return None
            if command is not None:
                with (proc / "cmdline").open("rb") as stream:
                    if stream.read(8193) != command:
                        return None
            start = before[19]  # Native clock ticks since boot.
        else:
            import psutil
            process = psutil.Process(pid)
            if process.username() != psutil.Process().username():
                return None
            start = str(process.create_time())
            executable = process.exe()
            arguments = process.cmdline() if _interpreter(executable) else []
            info = Path(executable).stat()
            fresh = psutil.Process(pid)
            if (not process.is_running() or str(fresh.create_time()) != start
                    or fresh.exe() != executable or fresh.username() != process.username()
                    or (_interpreter(executable) and (not arguments or fresh.cmdline() != arguments))):
                return None
            after_info = Path(executable).stat()
            if (info.st_dev, info.st_ino) != (after_info.st_dev, after_info.st_ino):
                return None
        if not Path(executable).is_absolute() or _ember_process(executable, arguments):
            return None
        return ProcessIdentity(pid, start, executable, info.st_dev, info.st_ino)
    except (OSError, ValueError, IndexError, ImportError):
        return None
    except Exception:
        # Native process inspection can fail for a protected or exited process.
        return None


def rectangle(x, y, width, height):
    values = (x, y, width, height)
    if (not all(type(v) in (int, float) and math.isfinite(v) and abs(v) <= 1000000
                for v in values) or width <= 0 or height <= 0):
        return None
    return values


def intersects(a, b):
    return (a[0] < b[0] + b[2] and b[0] < a[0] + a[2]
            and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])


def inside(inner, outer):
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and inner[0] + inner[2] <= outer[0] + outer[2]
            and inner[1] + inner[3] <= outer[1] + outer[3])


def public_label(value):
    if (isinstance(value, str) and 0 < len(value) <= MAX_LABEL
            and all(char.isprintable() for char in value)):
        return value
    return ""


@dataclass(frozen=True)
class ElementState:
    pid: int
    role: str
    bounds: tuple | None
    enabled: bool | None
    visible: bool
    protected: bool = False
    label: str = ""


@dataclass(frozen=True)
class Placement:
    status: str
    identity: tuple | None = None
    detail: str | None = None


# Read labels only from controls with these native semantic roles.
# Never read input values, text ranges, document text, titles, URLs or descriptions.
LABEL_ROLES = frozenset({"button", "checkbox", "radio_button", "toggle_button",
                         "menu_item", "tab"})
CONTROL_ROLES = LABEL_ROLES | {"edit", "list", "table", "tree", "document",
                              "combo_box", "slider", "scroll_bar"}


class LinuxAccessibility:
    """Read native AT-SPI on the current local session bus."""

    def __init__(self):
        address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
        display = os.environ.get("DISPLAY", "")
        self.wayland = bool(os.environ.get("WAYLAND_DISPLAY")
                            or os.environ.get("XDG_SESSION_TYPE") == "wayland")
        accessibility_bus = os.environ.get("AT_SPI_BUS_ADDRESS", address)
        if (not address or not accessibility_bus
                or any(not part.startswith("unix:") for bus in (address, accessibility_bus)
                       for part in bus.split(";"))
                or not (self.wayland or display.startswith((":", "unix:")))):
            raise ObservationError("A local desktop and accessibility session bus are required.")
        try:
            import gi
            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi
        except (ImportError, ValueError) as exc:
            raise ObservationError("Install the local AT-SPI and PyGObject packages.") from exc
        self.api = Atspi
        Atspi.set_timeout(700, 700)
        if Atspi.init() != 0:
            raise ObservationError("The local accessibility service is unavailable.")
        self.space = "window" if self.wayland else "screen"
        R = Atspi.Role
        self.dialog_roles = {R.DIALOG, R.FILE_CHOOSER, R.ALERT, R.COLOR_CHOOSER, R.FONT_CHOOSER}
        self.windows_roles = {R.FRAME, R.WINDOW} | self.dialog_roles
        self.roles = {R.PUSH_BUTTON: "button", R.CHECK_BOX: "checkbox",
                      R.RADIO_BUTTON: "radio_button", R.TOGGLE_BUTTON: "toggle_button",
                      R.MENU_ITEM: "menu_item", R.CHECK_MENU_ITEM: "menu_item",
                      R.RADIO_MENU_ITEM: "menu_item", R.PAGE_TAB: "tab",
                      R.COMBO_BOX: "combo_box", R.SLIDER: "slider",
                      R.SCROLL_BAR: "scroll_bar", R.ENTRY: "edit",
                      R.TEXT: "edit", R.LIST: "list", R.TABLE: "table",
                      R.TREE: "tree", R.DOCUMENT_FRAME: "document"}

    def permission(self):
        if self.api.get_desktop_count() != 1:
            raise ObservationError("The local accessibility desktop is unavailable.")

    def children(self, node):
        node.clear_cache()
        count = node.get_child_count()
        if count < 0:
            raise ObservationError("An accessibility object disappeared.")
        for index in range(count):
            child = node.get_child_at_index(index)
            if child is None:
                raise ObservationError("An accessibility object changed.")
            yield child

    def windows(self, target_pid=None):
        self.permission()
        desktop = self.api.get_desktop(0)
        for app in self.children(desktop):
            pid = app.get_process_id()
            if (target_pid is not None and pid != target_pid) or process_identity(pid) is None:
                continue
            for window in self.children(app):
                window.clear_cache()
                if window.get_role() in self.windows_roles:
                    yield window

    def key(self, node):
        bus = node.app.bus_name if node.app else None
        path = node.path
        if not bus or not bus.startswith(":") or not path or not path.startswith("/"):
            raise ObservationError("The AT-SPI object has no exact native identity.")
        return bus, path

    def same(self, left, right):
        return self.key(left) == self.key(right)

    def parent(self, node):
        node.clear_cache()
        return node.get_parent()

    def describe(self, node, *, window=False, labels=False):
        A = self.api
        node.clear_cache()
        role = node.get_role()
        states = node.get_state_set()
        if states is None or states.contains(A.StateType.DEFUNCT) or states.contains(A.StateType.STALE):
            raise ObservationError("An accessibility object expired.")
        protected = role == A.Role.PASSWORD_TEXT
        visible = (states.contains(A.StateType.SHOWING) and states.contains(A.StateType.VISIBLE)
                   and not states.contains(A.StateType.ICONIFIED))
        enabled = states.contains(A.StateType.ENABLED) and states.contains(A.StateType.SENSITIVE)
        kind = ("dialog" if role in self.dialog_roles else "window") if window and role in self.windows_roles else self.roles.get(role, "container")
        bounds = None
        if visible and not protected and (window or kind in CONTROL_ROLES):
            component = node.get_component_iface()
            if component is not None:
                coords = A.CoordType.WINDOW if self.wayland else A.CoordType.SCREEN
                rect = component.get_extents(coords)
                if rect is not None:
                    bounds = rectangle(rect.x, rect.y, rect.width, rect.height)
        label = public_label(node.get_name()) if labels and visible and not protected and kind in LABEL_ROLES else ""
        return ElementState(node.get_process_id(), kind, bounds, enabled, visible, protected, label)

    def _checkbox_action(self, node):
        A = self.api
        node.clear_cache()
        states = node.get_state_set()
        if (node.get_role() != A.Role.CHECK_BOX or states is None
                or states.contains(A.StateType.INDETERMINATE)
                or not states.contains(A.StateType.ENABLED)
                or not states.contains(A.StateType.SENSITIVE)):
            return None
        action = node.get_action_iface()
        if action is None or not 1 <= action.get_n_actions() <= 16:
            return None
        # AT-SPI action names are native API identifiers. Accept a single
        # checkbox toggle/click implemented by the actual provider.
        matches = [index for index in range(action.get_n_actions())
                   if action.get_action_name(index) in ("toggle", "click")]
        if len(matches) != 1:
            return None
        return action, matches[0], states.contains(A.StateType.CHECKED)

    def checkbox_state(self, node):
        action = self._checkbox_action(node)
        return bool(action[2]) if action is not None else None

    def toggle_checkbox(self, node, before, admit):
        action = self._checkbox_action(node)
        if action is None or bool(action[2]) != before or not admit():
            raise ObservationError("The checkbox or input state changed.")
        if not action[0].do_action(action[1]):
            raise ObservationError("The AT-SPI provider did not confirm the action request.")

    def placement(self, window, state):
        if self.wayland:
            return Placement("unverified")
        return x11_placement(state)


def x11_placement(state):
    """Match an AT-SPI window to the complete local X11 stacking tree."""
    import ctypes as C

    class Attributes(C.Structure):
        # XWindowAttributes from Xlib. Window and Colormap use native XID.
        _fields_ = [("x", C.c_int), ("y", C.c_int), ("width", C.c_int), ("height", C.c_int),
                    ("border_width", C.c_int), ("depth", C.c_int), ("visual", C.c_void_p),
                    ("root", C.c_ulong), ("window_class", C.c_int), ("bit_gravity", C.c_int),
                    ("win_gravity", C.c_int), ("backing_store", C.c_int),
                    ("backing_planes", C.c_ulong), ("backing_pixel", C.c_ulong),
                    ("save_under", C.c_int), ("colormap", C.c_ulong), ("map_installed", C.c_int),
                    ("map_state", C.c_int), ("all_event_masks", C.c_long),
                    ("your_event_mask", C.c_long), ("do_not_propagate_mask", C.c_long),
                    ("override_redirect", C.c_int), ("screen", C.c_void_p)]

    class ClientIdSpec(C.Structure):
        _fields_ = [("client", C.c_ulong), ("mask", C.c_uint)]

    class ClientIdValue(C.Structure):
        _fields_ = [("spec", ClientIdSpec), ("length", C.c_long), ("value", C.c_void_p)]

    try:
        # Resolve the standard X11 ABI through the native loader. A missing
        # local library leaves placement unverified without a helper command.
        x = C.CDLL("libX11.so.6")
        res = C.CDLL("libXRes.so.1")
        D, W, I = C.c_void_p, C.c_ulong, C.c_int
        windows = C.POINTER(W)
        pp = C.POINTER
        signatures = {
            "XOpenDisplay": ([C.c_char_p], D), "XCloseDisplay": ([D], I),
            "XDefaultRootWindow": ([D], W), "XFree": ([D], I),
            "XScreenCount": ([D], I),
            "XGetWindowAttributes": ([D, W, pp(Attributes)], I),
            "XQueryTree": ([D, W, pp(W), pp(W), pp(windows), pp(C.c_uint)], I),
            "XTranslateCoordinates": ([D, W, W, I, I, pp(I), pp(I), pp(W)], I),
            "XInternAtom": ([D, C.c_char_p, I], W),
            "XGetWindowProperty": ([D, W, W, C.c_long, C.c_long, I, W, pp(W), pp(I),
                                    pp(W), pp(W), pp(D)], I),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(x, name)
            function.argtypes, function.restype = arguments, result
        for name, arguments, result in (
            ("XResQueryExtension", [D, pp(I), pp(I)], I),
            ("XResQueryVersion", [D, pp(I), pp(I)], I),
            ("XResQueryClientIds", [D, C.c_long, pp(ClientIdSpec), pp(C.c_long),
                                    pp(pp(ClientIdValue))], I),
            ("XResGetClientPid", [pp(ClientIdValue)], I),
            ("XResClientIdsDestroy", [C.c_long, pp(ClientIdValue)], None),
        ):
            function = getattr(res, name)
            function.argtypes, function.restype = arguments, result
        display = x.XOpenDisplay(None)
        if not display:
            return Placement("unverified")
    except (OSError, AttributeError):
        return Placement("unverified", detail="Local X11 and XRes 1.2 support is required for verified placement.")

    try:
        # Separate X screens have independent coordinate spaces. AT-SPI
        # screen bounds do not identify which root owns the window.
        event, error, major, minor = I(), I(), I(), I()
        if x.XScreenCount(display) != 1:
            return Placement("unverified", detail="Verified placement requires one X11 screen.")
        if (not res.XResQueryExtension(display, C.byref(event), C.byref(error))
                or not res.XResQueryVersion(display, C.byref(major), C.byref(minor))
                or (major.value, minor.value) < (1, 2)):
            return Placement("unverified", detail="The X11 server must support XRes 1.2 for verified placement.")
        root = x.XDefaultRootWindow(display)
        pid_atom = x.XInternAtom(display, b"_NET_WM_PID", 1)
        if not pid_atom:
            return Placement("unverified")

        def children(window):
            root_id, parent, array, count = W(), W(), windows(), C.c_uint()
            ok = x.XQueryTree(display, window, C.byref(root_id), C.byref(parent),
                              C.byref(array), C.byref(count))
            try:
                if not ok or count.value > MAX_NODES:
                    raise ObservationError("The native X11 window tree is unavailable.")
                return [array[index] for index in range(count.value)]
            finally:
                if array:
                    x.XFree(array)

        def geometry(window):
            attrs = Attributes()
            if not x.XGetWindowAttributes(display, window, C.byref(attrs)):
                raise ObservationError("An X11 window changed.")
            if attrs.map_state != 2:  # IsViewable
                return None, None
            x_pos, y_pos, child = I(), I(), W()
            if not x.XTranslateCoordinates(display, window, root, 0, 0,
                                           C.byref(x_pos), C.byref(y_pos), C.byref(child)):
                raise ObservationError("An X11 window changed.")
            bounds = rectangle(x_pos.value, y_pos.value, attrs.width, attrs.height)
            if bounds is None:
                raise ObservationError("An X11 window has unknown bounds.")
            return bounds, attrs.border_width

        def declared_owner(window):
            kind, fmt, count, after, data = W(), I(), W(), W(), D()
            code = x.XGetWindowProperty(display, window, pid_atom, 0, 1, 0, 6,
                                        C.byref(kind), C.byref(fmt), C.byref(count),
                                        C.byref(after), C.byref(data))
            try:
                if code != 0:
                    raise ObservationError("An X11 window changed.")
                if kind.value == 6 and fmt.value == 32 and count.value == 1 and not after.value and data:
                    return C.cast(data, pp(W))[0]
                return None
            finally:
                if data:
                    x.XFree(data)

        def owner(window):
            # _NET_WM_PID helps identify the client window, but any X11
            # client can change that property. Require the server's PID.
            if declared_owner(window) != state.pid:
                return None
            spec = ClientIdSpec(window, 2)  # XRES_CLIENT_ID_PID_MASK
            count, ids = C.c_long(), pp(ClientIdValue)()
            try:
                if (res.XResQueryClientIds(display, 1, C.byref(spec), C.byref(count),
                                           C.byref(ids)) != 0
                        or count.value != 1 or not ids or ids[0].spec.mask != 2
                        or res.XResGetClientPid(ids) != state.pid):
                    return None
                return ids[0].spec.client
            finally:
                if ids:
                    res.XResClientIdsDestroy(count, ids)

        # XQueryTree orders siblings from bottom to top. Retain the path from
        # the root to the unique matching client, including any WM frame.
        root_bounds, _ = geometry(root)
        if not root_bounds or not inside(state.bounds, root_bounds):
            return Placement("unverified")
        stack = [(child, (root,)) for child in children(root)]
        matches, visited = [], 0
        while stack:
            window, parents = stack.pop()
            visited += 1
            if visited > MAX_NODES or len(parents) > MAX_DEPTH:
                return Placement("unverified")
            bounds, _ = geometry(window)
            if bounds is None:
                continue
            if bounds == state.bounds:
                client = owner(window)
                if client is not None:
                    matches.append(((*parents, window), client))
            # Only a visible ancestor which contains the client can match.
            if inside(state.bounds, bounds):
                stack.extend((child, (*parents, window)) for child in children(window))
                if len(stack) > MAX_NODES:
                    return Placement("unverified")
        if len(matches) != 1:
            return Placement("unverified")
        path, client = matches[0]
        status = "clear"
        for parent, window in zip(path, path[1:]):
            siblings = children(parent)
            if window not in siblings:
                return Placement("unverified")
            for sibling in siblings[siblings.index(window) + 1:]:
                bounds, border = geometry(sibling)
                if bounds is None:
                    continue
                x_pos, y_pos, width, height = bounds
                outer = (x_pos - border, y_pos - border, width + 2 * border, height + 2 * border)
                if intersects(state.bounds, outer):
                    status = "blocked"
        bounds, _ = geometry(path[-1])
        if bounds != state.bounds or owner(path[-1]) != client:
            return Placement("unverified")
        return Placement(status, (root, path[-1], client))
    except (ObservationError, OSError, ValueError):
        return Placement("unverified")
    finally:
        x.XCloseDisplay(display)


class WindowsAccessibility:
    """Read UI Automation on the current interactive Windows desktop."""

    def __init__(self):
        from use_cases.app_launcher import desktop_available
        if not desktop_available():
            raise ObservationError("An interactive Windows desktop is required.")
        try:
            import comtypes.client
            import win32gui
            import win32process
            from comtypes import COMError
        except ImportError as exc:
            raise ObservationError("Install the local comtypes and pywin32 packages.") from exc
        import ctypes
        user = ctypes.windll.user32
        self.dpi_aware = False
        if hasattr(user, "SetProcessDpiAwarenessContext"):
            # UI Automation uses physical pixels. Request the same space for
            # Win32 overlap checks before the helper creates any UI objects.
            user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            user.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            user.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            self.dpi_aware = user.GetAwarenessFromDpiAwarenessContext(
                user.GetThreadDpiAwarenessContext()) == 2
        self.gui, self.process, self.com_error = win32gui, win32process, COMError
        self.api = comtypes.client.GetModule("UIAutomationCore.dll")
        self.uia = comtypes.client.CreateObject(self.api.CUIAutomation,
                                                interface=self.api.IUIAutomation)
        self.walker = self.uia.ControlViewWalker
        self.space = "screen"
        roles = {"Button": "button", "CheckBox": "checkbox", "RadioButton": "radio_button",
                 "MenuItem": "menu_item", "TabItem": "tab", "ComboBox": "combo_box",
                 "Slider": "slider", "ScrollBar": "scroll_bar", "Edit": "edit", "List": "list",
                 "Table": "table", "Tree": "tree", "Document": "document", "Window": "window"}
        self.roles = {getattr(self.api, "UIA_" + key + "ControlTypeId"): value
                      for key, value in roles.items()}

    def permission(self):
        if not self.uia.GetRootElement():
            raise ObservationError("Windows UI Automation access is unavailable.")

    def _handles(self):
        handles = []

        def collect(handle, _):
            if self.gui.IsWindowVisible(handle) and not self.gui.IsIconic(handle):
                handles.append(handle)
            return len(handles) < MAX_NODES

        self.gui.EnumWindows(collect, None)
        if len(handles) == MAX_NODES:
            raise ObservationError("The native window limit was reached.")
        return handles

    def windows(self, target_pid=None):
        self.permission()
        for handle in self._handles():
            _, pid = self.process.GetWindowThreadProcessId(handle)
            if (target_pid is not None and pid != target_pid) or process_identity(pid) is None:
                continue
            try:
                element = self.uia.ElementFromHandle(handle)
                if element and element.CurrentProcessId == pid and self._hwnd(element) == handle:
                    yield element
            except self.com_error:
                continue

    @staticmethod
    def _hwnd(node):
        handle = node.CurrentNativeWindowHandle
        return int(getattr(handle, "value", handle) or 0)

    def key(self, node):
        runtime_id = tuple(node.GetRuntimeId())
        if not runtime_id:
            raise ObservationError("The UI Automation element has no runtime identity.")
        return runtime_id, self._hwnd(node)

    def same(self, left, right):
        return bool(self.uia.CompareElements(left, right))

    def parent(self, node):
        return self.walker.GetParentElement(node)

    def children(self, node):
        child = self.walker.GetFirstChildElement(node)
        while child:
            yield child
            child = self.walker.GetNextSiblingElement(child)

    def describe(self, node, *, window=False, labels=False):
        protected = bool(node.CurrentIsPassword)
        visible = not bool(node.CurrentIsOffscreen)
        role = self.roles.get(node.CurrentControlType, "container")
        if window and self._hwnd(node):
            role = "window"
        bounds = None
        if visible and not protected and (window or role in CONTROL_ROLES):
            rect = node.CurrentBoundingRectangle
            bounds = rectangle(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
        label = public_label(node.CurrentName) if labels and visible and not protected and role in LABEL_ROLES else ""
        return ElementState(int(node.CurrentProcessId), role, bounds, bool(node.CurrentIsEnabled),
                            visible, protected, label)

    def _checkbox_pattern(self, node):
        if (node.CurrentControlType != self.api.UIA_CheckBoxControlTypeId
                or not node.CurrentIsEnabled or node.CurrentIsPassword
                or node.GetCurrentPropertyValue(self.api.UIA_IsTogglePatternAvailablePropertyId) != True):
            return None
        pattern = node.GetCurrentPattern(self.api.UIA_TogglePatternId)
        if not pattern:
            return None
        pattern = pattern.QueryInterface(self.api.IUIAutomationTogglePattern)
        state = int(pattern.CurrentToggleState)
        return (pattern, bool(state)) if state in (0, 1) else None

    def checkbox_state(self, node):
        pattern = self._checkbox_pattern(node)
        return pattern[1] if pattern is not None else None

    def toggle_checkbox(self, node, before, admit):
        pattern = self._checkbox_pattern(node)
        if pattern is None or pattern[1] != before or not admit():
            raise ObservationError("The checkbox or input state changed.")
        pattern[0].Toggle()

    def placement(self, window, state):
        if not self.dpi_aware:
            return Placement("unverified")
        handle = self._hwnd(window)
        import win32con
        if (not self.gui.IsWindow(handle) or not self.gui.IsWindowVisible(handle)
                or self.gui.IsIconic(handle)):
            return Placement("unverified")
        thread, pid = self.process.GetWindowThreadProcessId(handle)
        target_rect = self.gui.GetWindowRect(handle)
        left, top, right, bottom = target_rect
        bounds = rectangle(left, top, right - left, bottom - top)
        if pid != state.pid or not bounds or not inside(state.bounds, bounds):
            return Placement("unverified")
        identity = (handle, thread, pid)
        status = "clear"
        visited = {handle}
        candidate = self.gui.GetWindow(handle, win32con.GW_HWNDPREV)
        while candidate:
            if candidate in visited or len(visited) >= MAX_NODES:
                return Placement("unverified")
            visited.add(candidate)
            if self.gui.IsWindowVisible(candidate) and not self.gui.IsIconic(candidate):
                x, y, right, bottom = self.gui.GetWindowRect(candidate)
                bounds = rectangle(x, y, right - x, bottom - y)
                if bounds and intersects(state.bounds, bounds):
                    status = "blocked"
            candidate = self.gui.GetWindow(candidate, win32con.GW_HWNDPREV)
        if (not self.gui.IsWindow(handle) or not self.gui.IsWindowVisible(handle)
                or self.gui.IsIconic(handle)
                or self.process.GetWindowThreadProcessId(handle) != (thread, pid)
                or self.gui.GetWindowRect(handle) != target_rect):
            return Placement("unverified")
        return Placement(status, identity)


class MacAccessibility:
    """Read AX objects. Retain native references for exact identity checks."""

    def __init__(self):
        try:
            import Quartz as Q
            from AppKit import NSWorkspace, NSApplicationActivationPolicyProhibited
            from CoreFoundation import CFEqual, CFHash
        except ImportError as exc:
            raise ObservationError("Install the local PyObjC Quartz and Cocoa packages.") from exc
        self.api, self.workspace, self.equal = Q, NSWorkspace.sharedWorkspace(), CFEqual
        self.hash = CFHash
        self.prohibited_policy = NSApplicationActivationPolicyProhibited
        self.space = "screen"
        self.roles = {"AXButton": "button", "AXCheckBox": "checkbox", "AXRadioButton": "radio_button",
                      "AXMenuItem": "menu_item", "AXTabButton": "tab", "AXPopUpButton": "combo_box",
                      "AXComboBox": "combo_box", "AXSlider": "slider", "AXScrollBar": "scroll_bar",
                      "AXTextField": "edit", "AXTextArea": "edit", "AXList": "list",
                      "AXTable": "table", "AXOutline": "tree", "AXWebArea": "document",
                      "AXWindow": "window", "AXSheet": "dialog", "AXDialog": "dialog"}
        if not Q.AXIsProcessTrusted():
            Q.AXIsProcessTrustedWithOptions({Q.kAXTrustedCheckOptionPrompt: True})
        self.permission()

    def permission(self):
        if not self.api.AXIsProcessTrusted():
            raise ObservationError("Allow Accessibility access in System Settings, then refresh.")

    def attr(self, node, name, *, optional=False):
        Q = self.api
        error, value = Q.AXUIElementCopyAttributeValue(node, name, None)
        if error == Q.kAXErrorSuccess:
            return value
        if optional and error in (Q.kAXErrorAttributeUnsupported, Q.kAXErrorNoValue):
            return None
        raise ObservationError("The macOS accessibility object is unavailable.")

    def windows(self, target_pid=None):
        self.permission()
        for app in self.workspace.runningApplications():
            if app.activationPolicy() == self.prohibited_policy:
                continue
            pid = int(app.processIdentifier())
            if (target_pid is not None and pid != target_pid) or process_identity(pid) is None:
                continue
            element = self.api.AXUIElementCreateApplication(pid)
            try:
                yield from self.attr(element, "AXWindows", optional=True) or ()
            except ObservationError:
                # A denied app cannot supply a candidate. Retained targets
                # from that app will fail the exact live-window check.
                continue

    def key(self, node):
        return int(self.hash(node)), self.attr(node, "AXIdentifier", optional=True)

    def same(self, left, right):
        return bool(self.equal(left, right))

    def parent(self, node):
        return self.attr(node, "AXParent", optional=True)

    def children(self, node):
        yield from self.attr(node, "AXChildren", optional=True) or ()

    def describe(self, node, *, window=False, labels=False):
        Q = self.api
        error, pid = Q.AXUIElementGetPid(node, None)
        if error != Q.kAXErrorSuccess:
            raise ObservationError("The accessibility process changed.")
        role = self.attr(node, "AXRole")
        subrole = self.attr(node, "AXSubrole", optional=True)
        protected = role == "AXSecureTextField" or subrole == "AXSecureTextField"
        kind = self.roles.get(role, "container")
        visible = not bool(self.attr(node, "AXHidden", optional=True))
        if window and bool(self.attr(node, "AXMinimized", optional=True)):
            visible = False
        enabled = self.attr(node, "AXEnabled", optional=True)
        bounds = None
        if visible and not protected and (window or kind in CONTROL_ROLES):
            position = self.attr(node, "AXPosition", optional=True)
            size = self.attr(node, "AXSize", optional=True)
            if position is not None and size is not None:
                ok_pos, point = Q.AXValueGetValue(position, Q.kAXValueCGPointType, None)
                ok_size, extent = Q.AXValueGetValue(size, Q.kAXValueCGSizeType, None)
                if ok_pos and ok_size:
                    bounds = rectangle(point.x, point.y, extent.width, extent.height)
        label = public_label(self.attr(node, "AXTitle", optional=True)) if labels and visible and not protected and kind in LABEL_ROLES else ""
        # AXEnabled is optional. Preserve unknown state as null.
        return ElementState(int(pid), kind, bounds, bool(enabled) if enabled is not None else None,
                            visible, protected, label)

    def checkbox_state(self, node):
        Q = self.api
        if (self.attr(node, "AXRole") != "AXCheckBox"
                or self.attr(node, "AXEnabled", optional=True) != True):
            return None
        error, actions = Q.AXUIElementCopyActionNames(node, None)
        if error != Q.kAXErrorSuccess or "AXPress" not in (actions or ()):
            return None
        value = self.attr(node, "AXValue", optional=True)
        return bool(value) if value in (0, 1) else None

    def toggle_checkbox(self, node, before, admit):
        self.permission()
        if self.checkbox_state(node) is not before or not admit():
            raise ObservationError("The checkbox or input state changed.")
        if self.api.AXUIElementPerformAction(node, "AXPress") != self.api.kAXErrorSuccess:
            raise ObservationError("The macOS provider did not confirm the action request.")

    def placement(self, window, state):
        Q = self.api
        # A restricted compositor may omit other applications. Do not
        # certify overlap clearance without the native preflight grant.
        if not hasattr(Q, "CGPreflightScreenCaptureAccess") or not Q.CGPreflightScreenCaptureAccess():
            return Placement("unverified")
        rows = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly |
                                           Q.kCGWindowListExcludeDesktopElements, Q.kCGNullWindowID)
        if rows is None or len(rows) > MAX_NODES:
            return Placement("unverified")
        matches, stack = [], []
        for row in rows:
            rect = row.get(Q.kCGWindowBounds)
            if not rect:
                return Placement("unverified")
            bounds = rectangle(rect["X"], rect["Y"], rect["Width"], rect["Height"])
            if bounds is None:
                continue
            if row.get(Q.kCGWindowOwnerPID) == state.pid and bounds == state.bounds:
                number = row.get(Q.kCGWindowNumber)
                if not isinstance(number, int) or number <= 0:
                    return Placement("unverified")
                matches.append((len(stack), number))
            stack.append(bounds)
        if len(matches) != 1:
            return Placement("unverified")
        index, number = matches[0]
        status = "blocked" if any(intersects(state.bounds, bounds) for bounds in stack[:index]) else "clear"
        return Placement(status, (number, state.pid))


def native_reader():
    if sys.platform.startswith("linux"):
        return LinuxAccessibility()
    if sys.platform == "darwin":
        return MacAccessibility()
    if os.name == "nt":
        return WindowsAccessibility()
    raise ObservationError("Native accessibility is unavailable on this platform.")
