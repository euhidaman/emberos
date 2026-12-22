using System;
using System.ComponentModel;
using System.Windows.Media.Imaging;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Threading;
using System.Threading.Tasks;
using Forms = System.Windows.Forms;

internal sealed class CompactControl
{
    readonly Window window, main;
    readonly DispatcherTimer dismiss;
    readonly Action expand, mute;
    readonly Func<string,Task<bool>> submit;
    enum Mode { Idle, Entry, Task }
    Mode mode;
    Forms.Screen screen;
    bool available, connected, submitting, taskVisible, audioActive, draftReview;
    HwndSource source;
    string terminal;
    bool disposed;

    [DllImport("user32.dll")]
    static extern bool SetWindowPos(IntPtr window, IntPtr after, int x, int y, int width, int height, uint flags);
    const uint NoSize = 0x0001, NoZOrder = 0x0004, NoActivate = 0x0010;

    T Get<T>(string name) where T : FrameworkElement { return (T)window.FindName(name); }
    static Brush BrushFor(string name) { return (Brush)Application.Current.FindResource(name); }

    public CompactControl(Window view, Window main, Action pause, Action stop, Action mute, Action expand,
                          Func<string,Task<bool>> submit, Action talk, Action read, Action clearDraft)
    {
        window = view;
        this.main = main;
        this.expand = expand;
        this.mute = mute;
        this.submit = submit;
        Get<Button>("CompactPause").Click += (s,e) => pause();
        Get<Button>("CompactStop").Click += (s,e) => stop();
        Get<Button>("CompactMute").Click += (s,e) => mute();
        Get<Button>("CompactExpand").Click += (s,e) => expand();
        Get<Button>("CompactTalk").Click += (s,e) => talk();
        Get<Button>("CompactRead").Click += (s,e) => read();
        Get<Button>("CompactEntryDetails").Click += (s,e) => expand();
        Get<Button>("CompactTrigger").Click += (s,e) => OpenEntry();
        Get<TextBox>("CompactInput").TextChanged += (s,e) => {
            if (String.IsNullOrWhiteSpace(Get<TextBox>("CompactInput").Text)) {
                draftReview = false;
                clearDraft();
            }
            UpdateEntry();
        };
        Get<Button>("CompactSend").Click += async (s,e) => await Submit();
        window.Deactivated += (s,e) => {
            if (mode == Mode.Entry && !audioActive && !draftReview) SetMode(Mode.Idle);
        };
        LoadFlame();
        window.Closing += (s,e) => {
            if (!disposed) {
                e.Cancel = true;
                expand();
            }
        };
        window.SizeChanged += (s,e) => {
            if (window.IsVisible)
                window.Dispatcher.BeginInvoke(new Action(() => {
                    if (!disposed && window.IsVisible && Mouse.LeftButton != MouseButtonState.Pressed) ClampVisible();
                }));
        };
        window.SourceInitialized += (s,e) => {
            source = (HwndSource)PresentationSource.FromVisual(window);
            if (source != null) source.AddHook(WindowMessage);
            Place();
        };
        dismiss = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(4000) };
        dismiss.Tick += (s,e) => {
            dismiss.Stop();
            if (!taskVisible && mode == Mode.Task) ReturnToIdle();
        };
        SystemParameters.StaticPropertyChanged += AppearanceChanged;
        ApplyAppearance();
        UpdateEntry();
    }

    public void BindKeys(KeyEventHandler handler)
    {
        window.PreviewKeyDown += async (s,e) => {
            if (e.Key == Key.Escape && mode != Mode.Task) {
                e.Handled = true;
                if (!e.IsRepeat && mode == Mode.Entry) {
                    if (audioActive) mute();
                    SetMode(Mode.Idle);
                    Get<Button>("CompactTrigger").Focus();
                }
            } else if (e.Key == Key.F6) {
                e.Handled = true;
                if (mode == Mode.Idle) OpenEntry();
                else expand();
            } else if (e.Key == Key.Enter && Get<TextBox>("CompactInput").IsKeyboardFocused) {
                e.Handled = true;
                if (!e.IsRepeat) await Submit();
            } else if (taskVisible) handler(s,e);
        };
    }

    void ReturnToIdle()
    {
        SetMode(draftReview || audioActive ? Mode.Entry : Mode.Idle);
        if (mode == Mode.Idle && window.IsActive) Get<Button>("CompactTrigger").Focus();
    }

    void OpenEntry()
    {
        if (taskVisible || submitting || disposed) return;
        dismiss.Stop();
        SetMode(Mode.Entry);
        window.Activate();
        Get<TextBox>("CompactInput").Focus();
    }

    public bool IsVisible { get { return window.IsVisible; } }

    public void ReviewDraft(string text)
    {
        var input = Get<TextBox>("CompactInput");
        input.Text = String.IsNullOrWhiteSpace(input.Text) ? text : input.Text + "\n" + text;
        input.CaretIndex = input.Text.Length;
        draftReview = true;
        if (window.IsVisible) SetMode(taskVisible ? Mode.Task : Mode.Entry);
    }

    public void SetVoice(string mic, string message, bool active, bool canMute, bool canTalk, bool canRead)
    {
        audioActive = active;
        Get<TextBlock>("CompactDetail").Text = mic;
        Get<TextBlock>("CompactVoiceStatus").Text = message;
        var muteButton = Get<Button>("CompactMute");
        muteButton.Visibility = active ? Visibility.Visible : Visibility.Collapsed;
        muteButton.IsEnabled = canMute;
        Get<Button>("CompactTalk").IsEnabled = canTalk;
        Get<Button>("CompactRead").IsEnabled = canRead;
    }

    public void SetSendAvailable(bool canSend, bool serviceConnected)
    {
        available = canSend;
        connected = serviceConnected;
        UpdateEntry();
    }

    void UpdateEntry()
    {
        var input = Get<TextBox>("CompactInput");
        var placeholder = Get<TextBlock>("CompactPlaceholder");
        placeholder.Text = connected ? (available ? "Ask EmberOS…" : "Request unavailable") : "Service unavailable";
        placeholder.Visibility = input.Text.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        var send = Get<Button>("CompactSend");
        send.IsEnabled = available && !submitting && !String.IsNullOrWhiteSpace(input.Text);
        send.ToolTip = available ? "Send request (Enter)." : placeholder.Text;
        System.Windows.Automation.AutomationProperties.SetHelpText(input, placeholder.Text);
    }

    async Task Submit()
    {
        var input = Get<TextBox>("CompactInput");
        if (!Get<Grid>("LauncherEntry").IsVisible || submitting || !available || String.IsNullOrWhiteSpace(input.Text)) return;
        submitting = true;
        UpdateEntry();
        string draft = input.Text;
        try {
            if (await submit(draft.Trim())) {
                if (input.Text == draft) input.Clear();
            } else if (!disposed) {
                draftReview = true;
                if (window.IsVisible) SetMode(taskVisible ? Mode.Task : Mode.Entry);
            }
        } finally {
            submitting = false;
            if (!disposed) UpdateEntry();
        }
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
            new SolidColorBrush(Color.FromArgb(TransparencyAllowed() ? (byte)242 : (byte)255, 11, 25, 51));
        surface.BorderBrush = contrast ? SystemColors.HighlightBrush :
            new SolidColorBrush(Color.FromArgb(130, 130, 201, 255));
        surface.CornerRadius = TransparencyAllowed() ? new CornerRadius(18) : new CornerRadius(0);
        Get<TextBlock>("CompactTitle").Foreground = contrast ? SystemColors.WindowTextBrush : BrushFor("Text");
        Get<TextBlock>("CompactPlaceholder").Foreground = contrast ? SystemColors.GrayTextBrush : BrushFor("Muted");
        Get<TextBlock>("CompactDetail").Foreground = contrast ? SystemColors.WindowTextBrush : BrushFor("Accent");
        Get<TextBlock>("CompactVoiceStatus").Foreground = contrast ? SystemColors.WindowTextBrush : BrushFor("Muted");
        var input = Get<TextBox>("CompactInput");
        input.Background = contrast ? SystemColors.WindowBrush : BrushFor("Control");
        input.Foreground = contrast ? SystemColors.WindowTextBrush : BrushFor("Text");
        input.CaretBrush = contrast ? SystemColors.WindowTextBrush : BrushFor("Accent");
        foreach (string name in new[]{"CompactPause", "CompactStop", "CompactExpand", "CompactMute",
                                      "CompactTrigger", "CompactEntryDetails", "CompactSend", "CompactTalk", "CompactRead"}) {
            var button = Get<Button>(name);
            bool primary = name == "CompactSend";
            bool clear = name == "CompactMute" || name == "CompactTrigger" || name == "CompactEntryDetails";
            button.Background = contrast ? SystemColors.ControlBrush :
                (name == "CompactStop" ? BrushFor("Danger") : primary ? new SolidColorBrush(Color.FromRgb(33,90,183)) : clear ? Brushes.Transparent : BrushFor("Control"));
            button.Foreground = contrast ? SystemColors.ControlTextBrush : BrushFor(name == "CompactStop" ? "Ink" : "Text");
        }
        Get<ProgressBar>("CompactProgress").Foreground =
            contrast ? SystemColors.HighlightBrush : BrushFor("Flame");
        Get<System.Windows.Shapes.Ellipse>("ActivityDot").Fill =
            contrast ? SystemColors.HighlightBrush : BrushFor("Accent");
    }

    void LoadFlame()
    {
        try {
            // Preserve the silhouette and alpha of the user's original icon.
            string path = Path.Combine("desktop", "EmberOS.ico");
            using (var stream = File.OpenRead(path)) {
                var decoder = new IconBitmapDecoder(stream, BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad);
                BitmapSource frame = decoder.Frames[0];
                foreach (var candidate in decoder.Frames)
                    if (candidate.PixelWidth > frame.PixelWidth) frame = candidate;
                var bitmap = new FormatConvertedBitmap(frame, PixelFormats.Bgra32, null, 0);
                int stride = bitmap.PixelWidth * 4;
                byte[] pixels = new byte[stride * bitmap.PixelHeight];
                bitmap.CopyPixels(pixels,stride,0);
                for (int i=0; i<pixels.Length; i+=4) {
                    int red = pixels[i+2], green = pixels[i+1], blue = pixels[i];
                    bool flame = red > blue + 12 && red > green;
                    double mix = green / (double)Math.Max(1,red);
                    pixels[i] = flame ? (byte)255 : (byte)51;
                    pixels[i+1] = flame ? (byte)Math.Round(171+64*mix) : (byte)25;
                    pixels[i+2] = flame ? (byte)Math.Round(130+58*mix) : (byte)11;
                }
                Get<Image>("CompactFlame").Source = BitmapSource.Create(bitmap.PixelWidth,bitmap.PixelHeight,
                    bitmap.DpiX,bitmap.DpiY,PixelFormats.Bgra32,null,pixels,stride);
                Get<Image>("CompactFlame").Visibility = Visibility.Visible;
                Get<Viewbox>("FlameFallback").Visibility = Visibility.Collapsed;
            }
        } catch (Exception) { /* Use the blue vector fallback. */ }
    }

    Forms.Screen UserScreen()
    {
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
        double width = mode == Mode.Idle ? 44 : 480;
        window.Width = Math.Min(width, screen.WorkingArea.Width / scale.M11);
        bool narrow = window.Width < 404;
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
        if (screen == null) screen = UserScreen();
        ArrangeForScreen(screen);
        var area = screen.WorkingArea;
        var scale = DeviceTransform();
        window.UpdateLayout();
        int width = (int)Math.Ceiling(window.Width * scale.M11);
        int height = (int)Math.Ceiling(Math.Max(window.MinHeight,window.ActualHeight) * scale.M22);
        int x = area.Left + (area.Width-width)/2;
        int y = area.Top;
        Move(Clamp(x,area.Left,area.Right-width), Clamp(y,area.Top,area.Bottom-height), scale);
    }

    void SetMode(Mode next)
    {
        bool changed = mode != next;
        mode = next;
        Get<Grid>("LauncherIdle").Visibility = next == Mode.Idle ? Visibility.Visible : Visibility.Collapsed;
        Get<Grid>("LauncherEntry").Visibility = (next == Mode.Entry || (next == Mode.Task && draftReview)) ? Visibility.Visible : Visibility.Collapsed;
        Get<StackPanel>("CompactVoice").Visibility = next == Mode.Idle ? Visibility.Collapsed : Visibility.Visible;
        Get<Grid>("CompactTask").Visibility = next == Mode.Task ? Visibility.Visible : Visibility.Collapsed;
        Get<Button>("CompactEntryDetails").Visibility = next == Mode.Task ? Visibility.Collapsed : Visibility.Visible;
        if (next != Mode.Task) Get<ProgressBar>("CompactProgress").Visibility = Visibility.Collapsed;
        if (window.IsVisible && changed) Place();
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

    void ClampVisible()
    {
        var handle = new WindowInteropHelper(window).Handle;
        if (handle == IntPtr.Zero) return;
        screen = Forms.Screen.FromHandle(handle);
        Place();
    }

    IntPtr WindowMessage(IntPtr hwnd,int message,IntPtr wparam,IntPtr lparam,ref bool handled)
    {
        // Display geometry and DPI change events, without a desktop poll.
        if (message == 0x007E || message == 0x02E0 || message == 0x001A) {
            window.Dispatcher.BeginInvoke(new Action(() => {
                if (!disposed && window.IsVisible && Mouse.LeftButton != MouseButtonState.Pressed)
                    ClampVisible();
            }));
        }
        return IntPtr.Zero;
    }

    public void Present(string title, string state, bool canPause, bool canResume,
                        bool canStop, bool active, bool review, string terminalId,
                        int total, int verified, string unit,
                        bool collapsed, bool keyboard, bool showIdle)
    {
        taskVisible = active || review;
        string status = state + (total > 0 ? " · " + verified + "/" + total : "");
        var label = Get<TextBlock>("CompactTitle");
        label.Text = status;
        label.ToolTip = title + " · " + state + (total > 0 ? " · " + verified + "/" + total + " " + unit + " verified" : "");
        Get<System.Windows.Shapes.Ellipse>("ActivityDot").Visibility =
            active && total == 0 ? Visibility.Visible : Visibility.Collapsed;
        var pause = Get<Button>("CompactPause");
        pause.Content = canResume ? "Resume" : "Pause";
        pause.IsEnabled = canPause || canResume;
        pause.Visibility = active ? Visibility.Visible : Visibility.Collapsed;
        System.Windows.Automation.AutomationProperties.SetName(pause,canResume ? "Resume task" : "Pause task");
        var stop = Get<Button>("CompactStop");
        stop.IsEnabled = canStop;
        stop.Visibility = active || review ? Visibility.Visible : Visibility.Collapsed;
        var bar = Get<ProgressBar>("CompactProgress");
        bar.Maximum = Math.Max(1,total);
        bar.Value = verified;
        if (collapsed && !keyboard) return;
        if (taskVisible) {
            terminal = null;
            dismiss.Stop();
            SetMode(Mode.Task);
            bar.Visibility = total > 0 ? Visibility.Visible : Visibility.Collapsed;
            Show();
            if (keyboard) {
                window.Activate();
                (stop.IsEnabled && stop.IsVisible ? stop : Get<Button>("CompactExpand")).Focus();
            }
        } else if (keyboard) {
            Show();
            OpenEntry();
        } else if (terminalId != null && terminalId != terminal && window.IsVisible && mode == Mode.Task) {
            terminal = terminalId;
            bar.Visibility = total > 0 ? Visibility.Visible : Visibility.Collapsed;
            dismiss.Start();
        } else if (showIdle) {
            Show();
        } else if (mode == Mode.Task && !dismiss.IsEnabled) {
            if (draftReview || audioActive) SetMode(Mode.Entry);
            else ReturnToIdle();
        }
    }

    void Show()
    {
        window.Topmost = true;
        if (!window.IsVisible) {
            screen = UserScreen();
            Place();
            window.Show();
            Place();
        }
    }

    public void Hide()
    {
        dismiss.Stop();
        window.Topmost = false;
        if (window.IsVisible) window.Hide();
        SetMode(Mode.Idle);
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
