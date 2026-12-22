// Windowed bootstrap and per-user shortcut manager. The WPF client remains
// independent of Python startup and Windows Shell COM is used only here.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

internal static class ShortcutHost
{
    private static string logPath;

    [STAThread]
    private static int Main(string[] args)
    {
        string logs = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "EmberOS", "logs");
        logPath = Path.Combine(logs, "launcher.log");
        try {
            Directory.CreateDirectory(logs);
            string root = GetProjectRoot();
            if (args.Length > 0) return RunShortcutCommand(args, root);
            return LaunchChat(root);
        } catch (Exception ex) {
            ShowError(ex);
            return 1;
        }
    }

    private static string GetProjectRoot()
    {
        return Path.GetFullPath(Path.Combine(
            AppDomain.CurrentDomain.BaseDirectory, "..", ".."));
    }

    private static int RunShortcutCommand(string[] args, string root)
    {
        bool quiet = args.Length == 2 && String.Equals(args[1], "/quiet", StringComparison.OrdinalIgnoreCase);
        if ((args.Length != 1 && !quiet) || args.Length > 2)
            throw new ArgumentException("Use /install-shortcuts [/quiet] or /remove-shortcuts [/quiet].");

        string mode = args[0];
        if (String.Equals(mode, "/install-shortcuts", StringComparison.OrdinalIgnoreCase)) {
            InstallShortcuts(root);
            if (!quiet)
                MessageBox.Show("EmberOS shortcuts were created on the Desktop and in Start.",
                    "EmberOS installed", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 0;
        }
        if (String.Equals(mode, "/remove-shortcuts", StringComparison.OrdinalIgnoreCase)) {
            RemoveShortcuts(root);
            if (!quiet)
                MessageBox.Show("EmberOS shortcuts were removed.",
                    "EmberOS removed", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 0;
        }
        throw new ArgumentException("Use /install-shortcuts [/quiet] or /remove-shortcuts [/quiet].");
    }

    private static int LaunchChat(string root)
    {
        string python = Path.Combine(root, @"env\python-embed\python.exe");
        if (!File.Exists(python))
            python = Path.Combine(root, @"env\venv\Scripts\python.exe");
        string helper = Path.Combine(root, @"desktop\launcher.py");
        if (!File.Exists(python))
            throw new FileNotFoundException(@"Local Python is missing. Run scripts\windows\setup.ps1 from this EmberOS folder.", python);
        if (!File.Exists(helper))
            throw new FileNotFoundException("Launcher files are incomplete. Reapply the update.", helper);

        ProcessStartInfo info = new ProcessStartInfo(python, "-u \"" + helper + "\"") {
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardError = true
        };
        using (Process process = Process.Start(info)) {
            string detail = process.StandardError.ReadToEnd();
            process.WaitForExit();
            if (process.ExitCode != 0)
                throw new InvalidOperationException(String.IsNullOrWhiteSpace(detail) ?
                    "Launcher helper exited with code " + process.ExitCode : detail.Trim());
        }
        MessageBox.Show(
            "EmberOS chat is closed. The local backend stays running in the background. Open EmberOS again to reconnect.",
            "EmberOS backend remains active", MessageBoxButtons.OK, MessageBoxIcon.Information);
        return 0;
    }

    private static void InstallShortcuts(string root)
    {
        string target = Path.GetFullPath(Path.Combine(root, @"build\desktop\EmberOS.exe"));
        string icon = Path.GetFullPath(Path.Combine(root, @"build\desktop\EmberOS.ico"));
        if (!File.Exists(target))
            throw new FileNotFoundException(@"EmberOS launcher is missing. Run desktop\install-shortcuts.cmd again.", target);
        if (!File.Exists(icon))
            throw new FileNotFoundException("EmberOS icon is missing.", icon);

        string desktop = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "EmberOS.lnk");
        string startMenu = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.Programs), "EmberOS.lnk");
        object shell = CreateShell();
        try {
            EnsureShortcut(shell, desktop, target, icon, root);
            EnsureShortcut(shell, startMenu, target, icon, root);
        } finally {
            ReleaseCom(shell);
        }
    }

    private static void RemoveShortcuts(string root)
    {
        string target = Path.GetFullPath(Path.Combine(root, @"build\desktop\EmberOS.exe"));
        string desktop = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "EmberOS.lnk");
        string startMenu = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.Programs), "EmberOS.lnk");
        object shell = CreateShell();
        try {
            DeleteOwnedShortcut(shell, desktop, target);
            DeleteOwnedShortcut(shell, startMenu, target);
        } finally {
            ReleaseCom(shell);
        }
    }

    private static object CreateShell()
    {
        Type shellType = Type.GetTypeFromProgID("WScript.Shell", true);
        return Activator.CreateInstance(shellType);
    }

    private static object CreateShortcut(object shell, string path)
    {
        Type type = shell.GetType();
        return type.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod,
            null, shell, new object[] { path });
    }

    private static object GetProperty(object instance, string name)
    {
        return instance.GetType().InvokeMember(name, BindingFlags.GetProperty,
            null, instance, null);
    }

    private static void SetProperty(object instance, string name, object value)
    {
        instance.GetType().InvokeMember(name, BindingFlags.SetProperty,
            null, instance, new object[] { value });
    }

    private static void EnsureShortcut(object shell, string path, string target, string icon, string root)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        object shortcut = CreateShortcut(shell, path);
        try {
            if (File.Exists(path)) {
                string currentTarget = Convert.ToString(GetProperty(shortcut, "TargetPath"));
                if (!SamePath(currentTarget, target))
                    throw new InvalidOperationException("An unrelated shortcut already uses this name and was left unchanged: " + path);
            }
            SetProperty(shortcut, "TargetPath", target);
            SetProperty(shortcut, "WorkingDirectory", root);
            SetProperty(shortcut, "IconLocation", icon + ",0");
            SetProperty(shortcut, "Description", "EmberOS local AI desktop app");
            SetProperty(shortcut, "WindowStyle", 1);
            shortcut.GetType().InvokeMember("Save", BindingFlags.InvokeMethod,
                null, shortcut, null);
        } finally {
            ReleaseCom(shortcut);
        }
    }

    private static void DeleteOwnedShortcut(object shell, string path, string target)
    {
        if (!File.Exists(path)) return;
        object shortcut = CreateShortcut(shell, path);
        try {
            string currentTarget = Convert.ToString(GetProperty(shortcut, "TargetPath"));
            if (!SamePath(currentTarget, target))
                throw new InvalidOperationException("An unrelated shortcut was left unchanged: " + path);
            File.Delete(path);
        } finally {
            ReleaseCom(shortcut);
        }
    }

    private static bool SamePath(string first, string second)
    {
        if (String.IsNullOrWhiteSpace(first) || String.IsNullOrWhiteSpace(second)) return false;
        try {
            return String.Equals(Path.GetFullPath(first), Path.GetFullPath(second),
                StringComparison.OrdinalIgnoreCase);
        } catch (Exception) {
            return false;
        }
    }

    private static void ReleaseCom(object value)
    {
        if (value != null && Marshal.IsComObject(value))
            Marshal.FinalReleaseComObject(value);
    }

    private static void ShowError(Exception ex)
    {
        string log = logPath;
        try {
            string directory = Path.GetDirectoryName(log);
            if (!String.IsNullOrEmpty(directory)) Directory.CreateDirectory(directory);
            File.AppendAllText(log, DateTime.Now.ToString("s") + " ERROR " + ex + Environment.NewLine);
        } catch (Exception) {
            log = Path.Combine(Path.GetTempPath(), "EmberOS-launcher-error.log");
            try { File.AppendAllText(log, ex.ToString() + Environment.NewLine); }
            catch (Exception) { log = "(Could not write a log file.)"; }
        }
        MessageBox.Show(ex.Message + "\n\nLog: " + log,
            "EmberOS could not open", MessageBoxButtons.OK, MessageBoxIcon.Error);
    }
}
