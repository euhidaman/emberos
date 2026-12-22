"""Private, bounded native observation session. No action dispatch."""
from dataclasses import dataclass
import json
import sys
import time
from uuid import uuid4

from emberos.native_observation import (
    CONTROL_ROLES, MAX_CONTROLS, MAX_DEPTH, MAX_NODES, MAX_WINDOWS,
    ElementState, ObservationError, ProcessIdentity, inside, native_reader, process_identity,
)

MAX_MESSAGE = 65536
OBSERVATION_SECONDS = 60


@dataclass(frozen=True)
class Window:
    ident: str
    reference: object
    key: tuple
    process: ProcessIdentity
    state: ElementState

    def public(self):
        return {"window_id": self.ident, "process": self.process.public(),
                "role": self.state.role, "bounds": self.state.bounds,
                "enabled": self.state.enabled}


@dataclass(frozen=True)
class Control:
    ident: str
    reference: object
    key: tuple
    state: ElementState

    def public(self, window):
        return {"control_id": self.ident, "window_id": window.ident,
                "role": self.state.role, "bounds": self.state.bounds,
                "enabled": self.state.enabled, "label": self.state.label}


class Observer:
    def __init__(self):
        self.reader = native_reader()
        self.candidates = {}
        self.shared = None
        self.last = None

    def _windows(self, target_pid=None):
        for index, node in enumerate(self.reader.windows(target_pid)):
            if index >= MAX_NODES:
                raise ObservationError("The native window limit was reached.")
            state = self.reader.describe(node, window=True)
            process = process_identity(state.pid)
            if (process and state.visible and not state.protected and state.bounds
                    and state.role in ("window", "dialog")):
                yield Window(uuid4().hex, node, self.reader.key(node), process, state)

    def list_windows(self):
        self.shared = None
        self.last = None
        self.candidates = {}
        complete = True
        for window in self._windows():
            if len(self.candidates) >= MAX_WINDOWS:
                complete = False
                break
            self.candidates[window.ident] = window
        windows = []
        for window in self.candidates.values():
            row = window.public()
            row["ambiguous"] = self._ambiguous(window)
            windows.append(row)
        return {"windows": windows, "coordinate_space": self.reader.space, "complete": complete}

    def _ambiguous(self, window):
        # A user must be able to distinguish the candidate without private
        # captions. Identical app, role and geometry need a new selection.
        return any(other.ident != window.ident and other.process == window.process
                   and other.state.role == window.state.role
                   and other.state.bounds == window.state.bounds
                   for other in self.candidates.values())

    def _live(self, expected, *, distinguish=False):
        self.reader.permission()
        if process_identity(expected.process.pid) != expected.process:
            raise ObservationError("The window process changed. Share the window again.")
        matches = []
        equivalent = 0
        for current in self._windows(expected.process.pid):
            if current.process == expected.process:
                if current.state.role == expected.state.role and current.state.bounds == expected.state.bounds:
                    equivalent += 1
                if current.key == expected.key and self.reader.same(expected.reference, current.reference):
                    matches.append(current)
        if distinguish and equivalent != 1:
            raise ObservationError("Change the window size or close the duplicate, then refresh.")
        if len(matches) != 1 or matches[0].state != expected.state:
            raise ObservationError("The window identity or state changed. Share the window again.")
        return Window(expected.ident, matches[0].reference, expected.key, expected.process, expected.state)

    def grant(self, window_id):
        expected = self.candidates.get(window_id)
        if expected is None or self.shared is not None:
            raise ObservationError("Refresh the window list before you share a window.")
        if self._ambiguous(expected):
            raise ObservationError("Change the window size or close the duplicate, then refresh.")
        self.candidates = {}
        window = self._live(expected, distinguish=True)
        self._scan(window, labels=False)
        self.shared = self._live(window)
        self.last = None
        return self.shared.public()

    def check(self):
        if not self.shared:
            raise ObservationError("Share one non-private window through the manual desktop control.")
        return self._live(self.shared).public()

    def _in_window(self, control, window):
        if self.reader.key(control.reference) != control.key:
            return False
        node = control.reference
        for _ in range(MAX_DEPTH):
            node = self.reader.parent(node)
            if not node:
                return False
            if self.reader.key(node) == window.key and self.reader.same(node, window.reference):
                return True
        return False

    def _scan(self, window, *, labels):
        """Bound the tree walk before a native provider can grow the result."""
        stack = [(iter(self.reader.children(window.reference)), 1)]
        visited = 0
        controls = []
        complete = True
        while stack:
            iterator, depth = stack[-1]
            node = next(iterator, None)
            if node is None:
                stack.pop()
                continue
            visited += 1
            if visited > MAX_NODES:
                complete = False
                break
            state = self.reader.describe(node)
            if state.protected:
                raise ObservationError("The shared window contains a protected field.")
            if state.pid != window.process.pid:
                complete = False
                continue
            if not state.visible:
                continue
            if state.role in CONTROL_ROLES:
                if (state.bounds is None or not inside(state.bounds, window.state.bounds)
                        or len(controls) >= MAX_CONTROLS):
                    complete = False
                else:
                    key = self.reader.key(node)
                    if any(control.key == key and self.reader.same(control.reference, node)
                           for control in controls):
                        raise ObservationError("The native provider returned a duplicate control identity.")
                    controls.append(Control(uuid4().hex, node, key, state))
            if depth < MAX_DEPTH:
                stack.append((iter(self.reader.children(node)), depth + 1))
            else:
                complete = False
        if labels:
            for index, control in enumerate(controls):
                if not self._in_window(control, window):
                    raise ObservationError("A control left the shared window.")
                state = self.reader.describe(control.reference, labels=True)
                if (not self._in_window(control, window) or state.protected or state.pid != window.process.pid
                        or ElementState(state.pid, state.role, state.bounds, state.enabled,
                                        state.visible, state.protected) != control.state):
                    raise ObservationError("A control changed during observation.")
                controls[index] = Control(control.ident, control.reference, control.key, state)
        return controls, complete

    def observe(self):
        self.last = None
        if self.shared is None:
            raise ObservationError("Share one non-private window first.")
        window = self._live(self.shared)
        controls, complete = self._scan(window, labels=True)
        self._live(window)
        placement = self.reader.placement(window.reference, window.state)
        ident = uuid4().hex
        self.last = (ident, time.monotonic() + OBSERVATION_SECONDS, window, controls)
        return {"observation_id": ident, "window": window.public(),
                "controls": [control.public(window) for control in controls],
                "coordinate_space": self.reader.space, "placement": placement,
                "complete": complete, "valid_for_seconds": OBSERVATION_SECONDS}

    def revalidate(self, observation_id, control_id):
        """Check a retained identity against a fresh native observation."""
        last = self.last
        self.last = None  # A failed or consumed check needs a new observation.
        if last is None or last[0] != observation_id or time.monotonic() >= last[1]:
            raise ObservationError("The observation expired. Observe the window again.")
        _, _, window, controls = last
        current = self._live(window)
        if control_id is None:
            self._scan(current, labels=False)
            target = current.public()
        else:
            matches = [control for control in controls if control.ident == control_id]
            if len(matches) != 1:
                raise ObservationError("The control does not belong to the observation.")
            expected = matches[0]
            fresh, _ = self._scan(current, labels=True)
            matches = [control for control in fresh if control.key == expected.key
                       and self.reader.same(expected.reference, control.reference)]
            if len(matches) != 1 or matches[0].state != expected.state:
                raise ObservationError("The control identity or state changed. Observe the window again.")
            target = expected.public(current)
        self._live(current)
        placement = self.reader.placement(current.reference, current.state)
        if time.monotonic() >= last[1]:
            raise ObservationError("The observation expired. Observe the window again.")
        return {"observation_id": observation_id, "target": target,
                "process": current.process.public(), "placement": placement,
                "coordinate_space": self.reader.space}

    def dispatch(self, request):
        action = request.get("action")
        if action == "list" and set(request) == {"action"}:
            return self.list_windows()
        if action == "grant" and set(request) == {"action", "window_id"}:
            return self.grant(request["window_id"])
        if action == "check" and set(request) == {"action"}:
            return self.check()
        if action == "observe" and set(request) == {"action"}:
            return self.observe()
        if action == "revalidate" and set(request) == {"action", "observation_id", "control_id"}:
            return self.revalidate(request["observation_id"], request["control_id"])
        raise ObservationError("Invalid native observation request.")


def main():
    observer = None
    # The parent must send an explicit request before any native import.
    while line := sys.stdin.buffer.readline(MAX_MESSAGE + 1):
        try:
            if len(line) > MAX_MESSAGE or not line.endswith(b"\n"):
                return
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ObservationError("Invalid native observation request.")
            if observer is None:
                if request != {"action": "list"}:
                    raise ObservationError("List the native windows before you grant a scope.")
                observer = Observer()
            result = {"result": observer.dispatch(request)}
        except ObservationError as exc:
            result = {"error": str(exc)}
        except Exception:
            # Native exceptions may include application data.
            result = {"error": "The native accessibility provider failed or denied access."}
        payload = json.dumps(result, ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n"
        if len(payload) > MAX_MESSAGE:
            payload = b'{"error":"The observation exceeds its evidence limit."}\n'
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()
        if "error" in result:
            return


if __name__ == "__main__":
    main()
