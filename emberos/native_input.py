"""Detect native input without capture, injection, or key contents."""
from contextlib import contextmanager
import os
import sys

from emberos.native_observation import ObservationError


@contextmanager
def _windows_guard():
    """Monitor raw input notifications without a hook or input capture."""
    import ctypes as C
    from ctypes import wintypes as W
    from uuid import uuid4
    import win32api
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
            return not win32gui.PumpWaitingMessages() and not taken and stamp() == initial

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
    return lambda: stamp() == initial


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

        def unchanged():
            # A round trip places preceding native events in the queue.
            # Their presence is sufficient. Never decode input event data.
            x.XSync(display, 0)
            return x.XPending(display) == 0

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
