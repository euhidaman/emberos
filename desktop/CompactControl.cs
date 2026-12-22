using System;
using System.ComponentModel;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Threading;
using Forms = System.Windows.Forms;

internal sealed class CompactControl
{
    readonly Window window, main;
    readonly DispatcherTimer dismiss;
    readonly string positionPath;
    readonly Action expand;
    HwndSource source;
    System.Drawing.Point? savedLocation;
    string terminal;
    bool disposed;

    [StructLayout(LayoutKind.Sequential)]
    struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")]
    static extern bool GetWindowRect(IntPtr window, out Rect rect);
    [DllImport("user32.dll")]
    static extern bool SetWindowPos(IntPtr window, IntPtr after, int x, int y, int width, int height, uint flags);
    const uint NoSize = 0x0001, NoZOrder = 0x0004, NoActivate = 0x0010;

    T Get<T>(string name) where T : FrameworkElement { return (T)window.FindName(name); }
    static Brush BrushFor(string name) { return (Brush)Application.Current.FindResource(name); }

    public CompactControl(Window view, Window main, Action pause, Action stop, Action mute, Action expand)
    {
        window = view;
        this.main = main;
        this.expand = expand;
        string directory = Environment.GetEnvironmentVariable("EMBEROS_RUNTIME_DIR");
        if (String.IsNullOrEmpty(directory))
            directory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                     "EmberOS", "runtime");
        positionPath = Path.Combine(directory, "compact-wpf.txt");
        LoadPosition();
        Get<Button>("CompactPause").Click += (s,e) => pause();
        Get<Button>("CompactStop").Click += (s,e) => stop();
        Get<Button>("CompactMute").Click += (s,e) => mute();
        Get<Button>("CompactExpand").Click += (s,e) => expand();
        Get<FrameworkElement>("DragMark").MouseLeftButtonDown += (s,e) => {
            try {
                window.DragMove();
                ClampAndSave();
            } catch (InvalidOperationException) { }
        };
        window.Closing += (s,e) => {
            if (!disposed) {
                e.Cancel = true;
                expand();
            }
        };
        window.SizeChanged += (s,e) => {
            if (window.IsVisible && !window.IsMouseOver)
                window.Dispatcher.BeginInvoke(new Action(() => {
                    if (!disposed && window.IsVisible && !window.IsMouseOver) ClampVisible();
                }));
        };
        window.SourceInitialized += (s,e) => {
            source = (HwndSource)PresentationSource.FromVisual(window);
            if (source != null) source.AddHook(WindowMessage);
            Place();
        };
        dismiss = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(1800) };
        dismiss.Tick += (s,e) => Hide();
        SystemParameters.StaticPropertyChanged += AppearanceChanged;
        ApplyAppearance();
    }

    public void BindKeys(KeyEventHandler handler)
    {
        window.PreviewKeyDown += handler;
        window.PreviewKeyDown += (s,e) => {
            if (e.Key == Key.F6) { e.Handled = true; expand(); }
        };
    }

    public static bool TransparencyAllowed()
    {
        if (SystemParameters.HighContrast || SystemParameters.IsRemoteSession) return false;
        try {
            object value = Microsoft.Win32.Registry.GetValue(
                @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                "EnableTransparency", 1);
            return value is int && (int)value != 0;
        } catch (Exception) { return false; }
    }

    void AppearanceChanged(object sender, PropertyChangedEventArgs args)
    {
        if (!disposed) window.Dispatcher.BeginInvoke(new Action(ApplyAppearance));
    }

    void ApplyAppearance()
    {
        if (disposed) return;
        var surface = Get<Border>("CompactSurface");
        bool contrast = SystemParameters.HighContrast;
        surface.Background = contrast ? SystemColors.WindowBrush :
            new SolidColorBrush(Color.FromArgb(TransparencyAllowed() ? (byte)219 : (byte)255, 23, 44, 80));
        surface.BorderBrush = contrast ? SystemColors.HighlightBrush :
            new SolidColorBrush(Color.FromArgb(130, 130, 201, 255));
        Get<TextBlock>("CompactTitle").Foreground = contrast ? SystemColors.WindowTextBrush : BrushFor("Text");
        foreach (string name in new[]{"CompactPause", "CompactStop", "CompactExpand", "CompactMute"}) {
            var button = Get<Button>(name);
            bool stop = name == "CompactStop", mute = name == "CompactMute";
            button.Background = contrast ? SystemColors.ControlBrush :
                (stop ? BrushFor("Danger") : mute ? Brushes.Transparent : BrushFor("Control"));
            button.Foreground = contrast ? SystemColors.ControlTextBrush :
                (stop ? BrushFor("Ink") : mute ? BrushFor("Muted") : BrushFor("Text"));
        }
        Get<ProgressBar>("CompactProgress").Foreground =
            contrast ? SystemColors.HighlightBrush : BrushFor("Flame");
        Get<System.Windows.Shapes.Ellipse>("ActivityDot").Fill =
            contrast ? SystemColors.HighlightBrush : BrushFor("Accent");
    }

    void LoadPosition()
    {
        try {
            if (new FileInfo(positionPath).Length > 128) return;
            var parts = File.ReadAllText(positionPath).Split(',');
            int x, y;
            if (parts.Length == 2 && Int32.TryParse(parts[0], NumberStyles.Integer, CultureInfo.InvariantCulture, out x)
                && Int32.TryParse(parts[1], NumberStyles.Integer, CultureInfo.InvariantCulture, out y))
                savedLocation = new System.Drawing.Point(x,y);
        } catch (IOException) { } catch (UnauthorizedAccessException) { }
    }

    void SavePosition(System.Drawing.Point point)
    {
        savedLocation = point;
        try {
            File.WriteAllText(positionPath, point.X.ToString(CultureInfo.InvariantCulture) + "," +
                                             point.Y.ToString(CultureInfo.InvariantCulture));
        } catch (IOException) { } catch (UnauthorizedAccessException) { }
    }

    Forms.Screen UserScreen()
    {
        if (savedLocation.HasValue)
            return Forms.Screen.FromPoint(new System.Drawing.Point(savedLocation.Value.X + 20, savedLocation.Value.Y + 20));
        return Forms.Screen.FromPoint(Forms.Cursor.Position);
    }

    Matrix DeviceTransform()
    {
        var presentation = PresentationSource.FromVisual(window) ?? PresentationSource.FromVisual(main);
        return presentation == null ? Matrix.Identity : presentation.CompositionTarget.TransformToDevice;
    }

    void ArrangeForScreen(Forms.Screen screen)
    {
        var scale = DeviceTransform();
        window.Width = Math.Min(420, screen.WorkingArea.Width / scale.M11);
        bool narrow = window.Width < 390;
        var identity = Get<Grid>("CompactIdentity");
        var buttons = Get<WrapPanel>("CompactButtons");
        Grid.SetColumnSpan(identity,narrow ? 2 : 1);
        Grid.SetColumn(buttons,narrow ? 0 : 1);
        Grid.SetRow(buttons,narrow ? 1 : 0);
        Grid.SetColumnSpan(buttons,narrow ? 2 : 1);
        buttons.Margin = narrow ? new Thickness(0,4,0,0) : new Thickness(0);
    }

    static int Clamp(int value, int lower, int upper)
    {
        return Math.Max(lower, Math.Min(value, Math.Max(lower,upper)));
    }

    void Place()
    {
        var screen = UserScreen();
        ArrangeForScreen(screen);
        var area = screen.WorkingArea;
        var scale = DeviceTransform();
        window.Measure(new Size(window.Width,Double.PositiveInfinity));
        window.UpdateLayout();
        int width = (int)Math.Ceiling(window.Width * scale.M11);
        double desired = window.DesiredSize.Height;
        if (Double.IsInfinity(desired) || Double.IsNaN(desired)) desired = 72;
        int height = (int)Math.Ceiling(Math.Max(72,Math.Max(window.ActualHeight,desired)) * scale.M22);
        int x = savedLocation.HasValue ? savedLocation.Value.X : area.Left + (area.Width-width)/2;
        int y = savedLocation.HasValue ? savedLocation.Value.Y : area.Bottom-height-(int)(24*scale.M22);
        Move(Clamp(x,area.Left,area.Right-width), Clamp(y,area.Top,area.Bottom-height), scale);
    }

    void Move(int x, int y, Matrix scale)
    {
        var handle = new WindowInteropHelper(window).Handle;
        if (handle != IntPtr.Zero)
            SetWindowPos(handle,IntPtr.Zero,x,y,0,0,NoSize|NoZOrder|NoActivate);
        else {
            window.Left = x / scale.M11;
            window.Top = y / scale.M22;
        }
    }

    void ClampAndSave()
    {
        var handle = new WindowInteropHelper(window).Handle;
        Rect bounds;
        if (!GetWindowRect(handle,out bounds)) return;
        var screen = Forms.Screen.FromHandle(handle);
        ArrangeForScreen(screen);
        window.UpdateLayout();
        var area = screen.WorkingArea;
        var scale = DeviceTransform();
        int width = (int)Math.Ceiling(window.ActualWidth * scale.M11);
        int height = (int)Math.Ceiling(window.ActualHeight * scale.M22);
        int x = Clamp(bounds.Left,area.Left,area.Right-width);
        int y = Clamp(bounds.Top,area.Top,area.Bottom-height);
        Move(x,y,scale);
        SavePosition(new System.Drawing.Point(x,y));
    }

    void ClampVisible()
    {
        var handle = new WindowInteropHelper(window).Handle;
        Rect bounds;
        if (!GetWindowRect(handle,out bounds)) return;
        var screen = Forms.Screen.FromHandle(handle);
        ArrangeForScreen(screen);
        window.UpdateLayout();
        var scale = DeviceTransform();
        var area = screen.WorkingArea;
        int x = Clamp(bounds.Left,area.Left,area.Right-(int)Math.Ceiling(window.ActualWidth*scale.M11));
        int y = Clamp(bounds.Top,area.Top,area.Bottom-(int)Math.Ceiling(window.ActualHeight*scale.M22));
        Move(x,y,scale);
    }

    IntPtr WindowMessage(IntPtr hwnd,int message,IntPtr wparam,IntPtr lparam,ref bool handled)
    {
        // Display geometry and DPI change events, without a desktop poll.
        if (message == 0x007E || message == 0x02E0) {
            window.Dispatcher.BeginInvoke(new Action(() => {
                if (!disposed && window.IsVisible && Mouse.LeftButton != MouseButtonState.Pressed)
                    ClampVisible();
            }));
        }
        return IntPtr.Zero;
    }

    public void Present(string title, string state, string mic, bool muteEnabled, bool canPause, bool canResume,
                        bool canStop, bool active, bool review, string terminalId,
                        int total, int verified, string unit,
                        bool collapsed, bool keyboard)
    {
        Get<TextBlock>("CompactTitle").Text = title;
        Get<System.Windows.Shapes.Ellipse>("ActivityDot").Visibility =
            active && total == 0 ? Visibility.Visible : Visibility.Collapsed;
        var mute = Get<Button>("CompactMute");
        Get<TextBlock>("CompactDetail").Text = state + " · " + mic
            + (total > 0 ? " · " + verified + "/" + total + " " + unit : "")
            + (muteEnabled ? " (Mute)" : "");
        mute.IsEnabled = muteEnabled;
        System.Windows.Automation.AutomationProperties.SetName(mute,
            muteEnabled ? "Mute microphone or silence speech" : mic);
        var pause = Get<Button>("CompactPause");
        pause.Content = canResume ? "Resume" : "Pause";
        pause.IsEnabled = canPause || canResume;
        System.Windows.Automation.AutomationProperties.SetName(pause,canResume ? "Resume task" : "Pause task");
        Get<Button>("CompactStop").IsEnabled = canStop;
        var bar = Get<ProgressBar>("CompactProgress");
        bar.Visibility = total > 0 ? Visibility.Visible : Visibility.Collapsed;
        bar.Maximum = Math.Max(1,total);
        bar.Value = verified;
        if (active || review || keyboard) {
            terminal = null;
            if (!collapsed || keyboard) Show(active,keyboard);
        } else if (terminalId != null && terminalId != terminal && window.IsVisible) {
            terminal = terminalId;
            Show(false,false);
            dismiss.Start();
        } else if (terminalId == null) Hide();
    }

    void Show(bool active, bool keyboard)
    {
        dismiss.Stop();
        if (!window.IsVisible) {
            Place();
            window.Show();
        }
        window.Topmost = active;
        if (keyboard) {
            window.Activate();
            Get<Button>("CompactStop").Focus();
        }
    }

    public void Hide()
    {
        dismiss.Stop();
        window.Topmost = false;
        if (window.IsVisible) window.Hide();
    }

    public void Close()
    {
        disposed = true;
        dismiss.Stop();
        SystemParameters.StaticPropertyChanged -= AppearanceChanged;
        if (source != null) source.RemoveHook(WindowMessage);
        window.Topmost = false;
        window.Close();
    }
}
