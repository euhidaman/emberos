import unittest
import socket
from unittest.mock import Mock, patch
from desktop import launcher as app


class DesktopStartup(unittest.TestCase):
    def setUp(self):
        self.spawn = Mock()
        self.spawn.return_value.poll.return_value = None
        self.spawn.return_value.pid = 123

    def drive(self, probes, running=False, times=(0, 1, 2, 3)):
        app.ensure_api(8766, Mock(side_effect=probes), Mock(return_value=running),
                       self.spawn, Mock(side_effect=times), Mock())

    def test_ready_api_needs_no_new_process(self):
        self.drive([app.READY])
        self.spawn.assert_not_called()

    def test_wait_for_starting_service_or_standalone(self):
        self.drive([app.FREE, app.BUSY, app.READY], running=True)
        self.spawn.assert_not_called()

    def test_fresh_start_once_and_wait(self):
        self.drive([app.FREE, app.FREE, app.FREE, app.READY])
        self.spawn.assert_called_once_with()

    def test_occupied_or_changed_port_is_not_reclaimed(self):
        for states in ([app.BUSY], [app.FREE, app.BUSY]):
            with self.assertRaises(RuntimeError):
                self.drive(states)
        self.spawn.assert_not_called()

    def test_early_exit_is_reported(self):
        self.spawn.return_value.poll.return_value = 7
        self.spawn.return_value.returncode = 7
        with self.assertRaisesRegex(RuntimeError, "exit 7"):
            self.drive([app.FREE, app.FREE])

    def test_timed_out_existing_backend_is_left_alone(self):
        with self.assertRaisesRegex(RuntimeError, "did not become ready"):
            self.drive([app.FREE], running=True, times=(0, app.TIMEOUT))
        self.spawn.assert_not_called()

    def test_status_requires_ember_response(self):
        # Preserve the original response shape check. The authenticated
        # transport is exercised against the real service in test_policy.
        import json
        for body, expected in [(b'{"status":"ok"}', False),
                               (b'{"service":"running","model":"local","server_port":8765,"runtime_server":"running","has_snapshots":false}', True)]:
            self.assertEqual(app.ready_status(json.loads(body)), expected)


class LauncherProbeAndCommand(unittest.TestCase):
    def _probe_connect_error(self, error, listening):
        listener = Mock(return_value=listening)
        with patch.object(app.http.client, "HTTPConnection") as make:
            make.return_value.connect.side_effect = error
            state = app.api_state(8766, listener=listener)
        return state, listener

    def test_connect_timeout_without_listener_is_free(self):
        state, listener = self._probe_connect_error(socket.timeout("timed out"), False)
        self.assertEqual(state, app.FREE)
        listener.assert_called_once_with(8766)

    def test_connect_timeout_with_listener_is_busy(self):
        state, listener = self._probe_connect_error(socket.timeout("timed out"), True)
        self.assertEqual(state, app.BUSY)
        listener.assert_called_once_with(8766)

    def test_connection_refused_is_free_without_listener_scan(self):
        state, listener = self._probe_connect_error(ConnectionRefusedError(), True)
        self.assertEqual(state, app.FREE)
        listener.assert_not_called()

    def test_backend_command_uses_bundled_python_not_venv(self):
        from pathlib import Path
        command = app.backend_command(Path("C:/EmberOS"))
        interpreter = command[0].replace("\\", "/").casefold()
        self.assertTrue(interpreter.endswith("/env/python-embed/python.exe"), interpreter)
        self.assertNotIn(".venv", interpreter)
        self.assertEqual(command[1:], ["-u", "-m", "emberos.service"])

    def test_backend_command_accepts_venv_and_preserves_embedded_priority(self):
        from pathlib import Path
        import shutil
        import sys
        import tempfile
        from emberos.platform_runtime import installed_windows_python

        # Check path selection with actual interpreter files. This test
        # does not execute the files as Windows binaries.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertIsNone(installed_windows_python(root))
            venv = root / "env" / "venv" / "Scripts" / "python.exe"
            venv.parent.mkdir(parents=True)
            shutil.copy2(sys.executable, venv)
            self.assertEqual(app.backend_command(root)[0], str(venv))

            embedded = app.embedded_python(root)
            embedded.parent.mkdir(parents=True)
            shutil.copy2(sys.executable, embedded)
            self.assertEqual(app.backend_command(root)[0], str(embedded))
            self.assertEqual(app.backend_command(root, python=venv)[0], str(venv))

        host = (Path(app.__file__).resolve().parents[1] / "scripts" / "ShortcutHost.cs")
        self.assertIn(r'@"env\venv\Scripts\python.exe"', host.read_text(encoding="utf-8"))
        launch = (host.parents[1] / "desktop" / "launch.cmd").read_text(encoding="utf-8")
        self.assertIn("-m desktop.launcher --client-only", launch)


    def test_shortcuts_do_not_import_pywin32_in_embedded_python(self):
        from pathlib import Path
        root = Path(app.__file__).resolve().parents[1]
        self.assertFalse((root / "desktop" / "shortcuts.py").exists())
        launcher = (root / "desktop" / "launcher.py").read_text(encoding="utf-8")
        host = (root / "scripts" / "ShortcutHost.cs").read_text(encoding="utf-8")
        install = (root / "desktop" / "install-shortcuts.cmd").read_text(encoding="utf-8")
        remove = (root / "desktop" / "remove-shortcuts.cmd").read_text(encoding="utf-8")
        self.assertNotIn("win32event", launcher)
        self.assertNotIn("win32com", host.casefold())
        self.assertIn('Type.GetTypeFromProgID("WScript.Shell", true)', host)
        self.assertIn("build\\desktop\\EmberOS.exe", install)
        self.assertIn("del /q desktop\\shortcuts.py", install)
        self.assertIn("build\\desktop\\EmberOS.exe", remove)
