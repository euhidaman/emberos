"""Detect native input without capture, injection, or key contents."""
from contextlib import contextmanager
import os
import sys

from emberos.native_observation import ObservationError

MAX_INPUT_ITEMS = 256


@contextmanager
def _windows_guard():
    """Monitor raw input notifications without a hook or input capture."""
    import ctypes as C
    from ctypes import wintypes as W
    from uuid import uuid4
    import win32api
    import win32con
    import win32gui

    class LastInput(C.Structure):
        _fields_ = [("cbSize", W.UINT), ("dwTime", W.DWORD)]

    class RawDevice(C.Structure):
        _fields_ = [("usage_page", W.USHORT), ("usage", W.USHORT),
                    ("flags", W.DWORD), ("window", W.HWND)]

    user = C.windll.user32
    read = user.GetLastInputInfo
    read.argtypes = [C.POINTER(LastInput)]
    read.restype = W.BOOL
    register = user.RegisterRawInputDevices
    register.argtypes = [C.POINTER(RawDevice), W.UINT, W.UINT]
    register.restype = W.BOOL
    button_state = user.GetAsyncKeyState
    button_state.argtypes, button_state.restype = [C.c_int], C.c_short
    buttons = (win32con.VK_LBUTTON, win32con.VK_RBUTTON, win32con.VK_MBUTTON,
               win32con.VK_XBUTTON1, win32con.VK_XBUTTON2)

    open_desktop = user.OpenInputDesktop
    open_desktop.argtypes, open_desktop.restype = [W.DWORD, W.BOOL, W.DWORD], W.HANDLE
    close_desktop = user.CloseDesktop
    close_desktop.argtypes, close_desktop.restype = [W.HANDLE], W.BOOL
    thread_desktop = user.GetThreadDesktop
    thread_desktop.argtypes, thread_desktop.restype = [W.DWORD], W.HANDLE
    thread_id = C.windll.kernel32.GetCurrentThreadId
    thread_id.restype = W.DWORD
    desktop_info = user.GetUserObjectInformationW
    desktop_info.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
    desktop_info.restype = W.BOOL

    def desktop_name(handle):
        name, size = C.create_unicode_buffer(256), W.DWORD()
        if not handle or not desktop_info(handle, 2, name, C.sizeof(name), C.byref(size)):
            raise ObservationError("The Windows input desktop is unavailable.")
        return name.value

    def check_desktop():
        active = open_desktop(0, False, 1)  # DESKTOP_READOBJECTS
        if not active:
            raise ObservationError("The Windows input desktop is unavailable.")
        try:
            if desktop_name(active) != desktop_name(thread_desktop(thread_id())):
                raise ObservationError("The Windows input desktop changed.")
        finally:
            close_desktop(active)

    def stamp():
        check_desktop()
        info = LastInput(C.sizeof(LastInput), 0)
        if not read(C.byref(info)):
            raise ObservationError("Windows input state is unavailable.")
        return info.dwTime

    taken = False

    def window_proc(handle, message, wparam, lparam):
        nonlocal taken
        if message in (0x00FF, 0x00FE):  # WM_INPUT, WM_INPUT_DEVICE_CHANGE
            taken = True
        # Do not retrieve the event contents. Let the OS release its buffer.
        return win32gui.DefWindowProc(handle, message, wparam, lparam)

    window_class = win32gui.WNDCLASS()
    window_class.hInstance = win32api.GetModuleHandle(None)
    window_class.lpszClassName = "EmberOSInput" + uuid4().hex
    window_class.lpfnWndProc = window_proc
    win32gui.RegisterClass(window_class)
    handle = None
    registered = False
    try:
        # HWND_MESSAGE. This window has no visible UI and takes no focus.
        handle = win32gui.CreateWindowEx(0, window_class.lpszClassName, "", 0, 0, 0, 0, 0, -3, 0,
                                         window_class.hInstance, None)
        # Generic Desktop mouse and keyboard. RIDEV_INPUTSINK | RIDEV_DEVNOTIFY.
        devices = (RawDevice * 2)(RawDevice(1, 2, 0x2100, handle),
                                  RawDevice(1, 6, 0x2100, handle))
        initial = stamp()
        if not register(devices, len(devices), C.sizeof(RawDevice)):
            raise ObservationError("Windows raw input notifications are unavailable.")
        registered = True

        def unchanged():
            # UI Automation may pump messages during a native call. The
            # window procedure preserves the notification in that case.
            return (not win32gui.PumpWaitingMessages() and not taken and stamp() == initial
                    and not any(button_state(button) & 0x8000 for button in buttons))

        yield unchanged
    finally:
        try:
            if registered:
                # RIDEV_REMOVE. A null target removes only this process's
                # mouse and keyboard registrations.
                devices = (RawDevice * 2)(RawDevice(1, 2, 1, None),
                                          RawDevice(1, 6, 1, None))
                if not register(devices, len(devices), C.sizeof(RawDevice)):
                    raise ObservationError("Windows input notifications did not close.")
        finally:
            if handle is not None:
                win32gui.DestroyWindow(handle)
            win32gui.UnregisterClass(window_class.lpszClassName, window_class.hInstance)


def _mac_guard():
    import Quartz as Q

    if not hasattr(Q, "CGPreflightListenEventAccess") or not Q.CGPreflightListenEventAccess():
        raise ObservationError("Allow Input Monitoring in System Settings to enable desktop actions.")
    kinds = (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGEventRightMouseDown,
             Q.kCGEventRightMouseUp, Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp,
             Q.kCGEventMouseMoved, Q.kCGEventLeftMouseDragged, Q.kCGEventRightMouseDragged,
             Q.kCGEventOtherMouseDragged, Q.kCGEventKeyDown, Q.kCGEventKeyUp,
             Q.kCGEventFlagsChanged, Q.kCGEventScrollWheel)

    def stamp():
        from use_cases.app_launcher import desktop_available
        if not desktop_available() or not Q.CGPreflightListenEventAccess():
            raise ObservationError("Input Monitoring permission changed.")
        return tuple(Q.CGEventSourceCounterForEventType(Q.kCGEventSourceStateHIDSystemState, kind)
                     for kind in kinds)

    initial = stamp()
    buttons = (Q.kCGMouseButtonLeft, Q.kCGMouseButtonRight, Q.kCGMouseButtonCenter)

    def unchanged():
        return (stamp() == initial
                and not any(Q.CGEventSourceButtonState(Q.kCGEventSourceStateHIDSystemState, button)
                            for button in buttons))

    return unchanged


@contextmanager
def _x11_guard():
    """Subscribe to raw input notifications on the local display."""
    import ctypes as C

    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland":
        raise ObservationError("Desktop input takeover is unavailable on this Wayland session.")
    if not os.environ.get("DISPLAY", "").startswith((":", "unix:")):
        raise ObservationError("A local X11 desktop is required.")

    class EventMask(C.Structure):
        _fields_ = [("deviceid", C.c_int), ("mask_len", C.c_int),
                    ("mask", C.POINTER(C.c_ubyte))]

    class ClassInfo(C.Structure):
        _fields_ = [("type", C.c_int), ("sourceid", C.c_int)]

    class ButtonState(C.Structure):
        _fields_ = [("mask_len", C.c_int), ("mask", C.POINTER(C.c_ubyte))]

    class ButtonClass(C.Structure):
        _fields_ = [("type", C.c_int), ("sourceid", C.c_int), ("num_buttons", C.c_int),
                    ("labels", C.c_void_p), ("state", ButtonState)]

    class DeviceInfo(C.Structure):
        _fields_ = [("deviceid", C.c_int), ("name", C.c_void_p), ("use", C.c_int),
                    ("attachment", C.c_int), ("enabled", C.c_int), ("num_classes", C.c_int),
                    ("classes", C.POINTER(C.POINTER(ClassInfo)))]

    try:
        x = C.CDLL("libX11.so.6")
        xi = C.CDLL("libXi.so.6")
    except OSError as exc:
        raise ObservationError("The local XInput2 library is unavailable.") from exc

    D, I, W = C.c_void_p, C.c_int, C.c_ulong
    for lib, name, args, result in (
        (x, "XOpenDisplay", [C.c_char_p], D),
        (x, "XCloseDisplay", [D], I),
        (x, "XDefaultRootWindow", [D], W),
        (x, "XSync", [D, I], I),
        (x, "XQueryExtension", [D, C.c_char_p, C.POINTER(I), C.POINTER(I), C.POINTER(I)], I),
        (x, "XPending", [D], I),
        (xi, "XIQueryVersion", [D, C.POINTER(I), C.POINTER(I)], I),
        (xi, "XISelectEvents", [D, W, C.POINTER(EventMask), I], I),
        (xi, "XIQueryDevice", [D, I, C.POINTER(I)], C.POINTER(DeviceInfo)),
        (xi, "XIFreeDeviceInfo", [C.POINTER(DeviceInfo)], None),
    ):
        function = getattr(lib, name)
        function.argtypes, function.restype = args, result
    display = x.XOpenDisplay(None)
    if not display:
        raise ObservationError("The local X11 input connection is unavailable.")
    try:
        major, minor = I(2), I(2)
        opcode, event, error = I(), I(), I()
        if (not x.XQueryExtension(display, b"XInputExtension", C.byref(opcode),
                                  C.byref(event), C.byref(error))
                or xi.XIQueryVersion(display, C.byref(major), C.byref(minor)) != 0
                or (major.value, minor.value) < (2, 2)):
            raise ObservationError("XInput 2.2 takeover notifications are unavailable.")
        # XI_RawKeyPress through XI_RawMotion, plus XI_RawTouch*.
        events = (13, 14, 15, 16, 17, 22, 23, 24)
        bitmap = (C.c_ubyte * (max(events) // 8 + 1))()
        for event in events:
            bitmap[event // 8] |= 1 << (event % 8)
        # XIAllMasterDevices, plus hierarchy notifications on XIAllDevices.
        hierarchy = (C.c_ubyte * 2)()
        hierarchy[0] = 1 << 1         # XI_DeviceChanged
        hierarchy[1] = 1 << (11 % 8)  # XI_HierarchyChanged
        masks = (EventMask * 2)(EventMask(1, len(bitmap), bitmap),
                                EventMask(0, len(hierarchy), hierarchy))
        if xi.XISelectEvents(display, x.XDefaultRootWindow(display), masks, len(masks)) != 0:
            raise ObservationError("XInput2 input notifications are unavailable.")
        x.XSync(display, 0)

        def buttons_released():
            # XIQueryDevice includes the native button state for each master
            # pointer. Inspect only whether any button is down. Do not decode
            # device names, key classes, labels or individual button numbers.
            count = I()
            devices = xi.XIQueryDevice(display, 1, C.byref(count))  # XIAllMasterDevices
            if not devices:
                raise ObservationError("XInput2 pointer state is unavailable.")
            try:
                if not 0 < count.value <= MAX_INPUT_ITEMS:
                    raise ObservationError("XInput2 pointer state is unavailable.")
                pointers = 0
                for index in range(count.value):
                    device = devices[index]
                    if device.use != 1 or not device.enabled:  # XIMasterPointer
                        continue
                    pointers += 1
                    if not 0 < device.num_classes <= MAX_INPUT_ITEMS or not device.classes:
                        raise ObservationError("XInput2 pointer state is unavailable.")
                    found = False
                    for class_index in range(device.num_classes):
                        info = device.classes[class_index]
                        if not info:
                            raise ObservationError("XInput2 pointer state is unavailable.")
                        if info.contents.type != 1:  # XIButtonClass
                            continue
                        found = True
                        state = C.cast(info, C.POINTER(ButtonClass)).contents.state
                        if not 0 < state.mask_len <= MAX_INPUT_ITEMS or not state.mask:
                            raise ObservationError("XInput2 pointer state is unavailable.")
                        if any(C.string_at(state.mask, state.mask_len)):
                            return False
                    if not found:
                        raise ObservationError("XInput2 pointer state is unavailable.")
                if not pointers:
                    raise ObservationError("XInput2 pointer state is unavailable.")
                return True
            finally:
                xi.XIFreeDeviceInfo(devices)

        def unchanged():
            # A round trip places preceding native events in the queue.
            # Their presence is sufficient. Never decode input event data.
            x.XSync(display, 0)
            return buttons_released() and x.XPending(display) == 0

        yield unchanged
    finally:
        x.XCloseDisplay(display)


@contextmanager
def input_guard():
    """Create a short-lived native input guard for a single approved action."""
    if sys.platform.startswith("linux"):
        with _x11_guard() as unchanged:
            yield unchanged
    elif sys.platform == "darwin":
        yield _mac_guard()
    elif os.name == "nt":
        with _windows_guard() as unchanged:
            yield unchanged
    else:
        raise ObservationError("Desktop input takeover is unavailable on this platform.")
