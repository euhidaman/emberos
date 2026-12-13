# EmberOS desktop chat

The desktop client is a native WPF window. It calls the existing local agent on the port in the repository configuration. Keep one client open while confirming an action because the agent holds one pending confirmation.

## Open from Desktop or Start

In an existing working installation, double-click **desktop\install-shortcuts.cmd** once as the intended Windows user. Then double-click **EmberOS** on the Desktop or select it from Start. No PowerShell, SDK, or administrator access is required for these shortcuts. The project directory must be writable to build the two executables. New full setups also run the installer unless given -SkipShortcuts. Double-click **desktop\remove-shortcuts.cmd** to remove this installation's two links without removing files or stopping processes. Shortcut creation and removal run in the compiled C# host using Windows Shell; they do not import pywin32 into the embedded Python.

The installer uses the Windows .NET Framework compiler through **desktop\launch.cmd /build-only**, including the original WPF resources and explicit C# 5 language mode. The project file also supports developer SDK builds. An SDK is optional.

The icon uses the local agent API if already ready. It waits for a starting Windows service or standalone backend. Otherwise it starts **env\python-embed\python.exe** as the signed-in user, without a console. A connection timeout is checked against the local TCP listener table before it is treated as an occupied port. The launcher uses the Windows mutex API through ctypes, not pywin32. It does not elevate, start, stop, or change the Windows service. Leave an already-running startup to finish before opening another backend manually. The service and manual commands do not participate in the icon's lock.

**Closing chat leaves the backend running**, including one launched by the icon. A small message explains this after the WPF window closes. This avoids interrupting file operations and makes reopening faster. The backend continues to use memory. For a persistent managed installation, the existing Windows service provides service lifecycle controls, but registration normally requires an administrator and its user profile can differ from Explorer. The shortcut is for an interactive single-user demo. Do not run the chat as administrator.

Launcher diagnostics, including the first port probe and the exact Python executable used to spawn the backend, are in **%LOCALAPPDATA%\EmberOS\logs\launcher.log**. Backend startup output is in **%LOCALAPPDATA%\EmberOS\logs\backend-startup.log**. Service and model logs remain under **logs** in the project. The manual Windows test procedure is in WINDOWS-VERIFY.md.

For the original client-only path, start the backend yourself and run **desktop\launch.cmd**. This remains the path verified with the 20261210 update on real Windows.

## What to check on screen

1. Open the client. Check rounded edges, readable text, and the dark background on your Windows theme. The client requests Mica when DWM supports it and otherwise uses a warm gradient. Drag the title bar, resize, maximize, restore, minimize, restore from the taskbar, then close and reopen. Check at your usual display scaling.
2. Choose **Check RAM**. The status should pulse while waiting and return to **Ready** after a reply. Check the color and wrapping of both chat bubbles.
3. Choose **Choose folder…**. Test Up, double-check the selected path, enter a path with spaces, and try an unavailable path. Cancel should close the picker without sending a request. **Use this folder** should request a preview.
4. In the preview, check every source and destination, type icons, long path wrapping, and the two buttons. Confirm and Cancel must only act on the current preview. Scroll up to check older previews have no active buttons.
5. Choose **Undo…**. Review the prompt and confirm. If the service is stopped, a query should show a readable error and re-enable input. The Tk fallback still launches with the existing Tk-capable runtime. Its unsupported minimize button was removed.
