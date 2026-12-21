using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Animation;

internal sealed class EmberChat
{
    readonly Window window;
    readonly HttpClient client;
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    StackPanel approval;
    bool busy;
    string activeRequest;
    string approvalId;
    bool paused;
    readonly System.Diagnostics.Stopwatch escape = new System.Diagnostics.Stopwatch();

    static T Load<T>(string name) where T : class {
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
            return (T)XamlReader.Load(stream);
    }
    T Find<T>(string name) where T : FrameworkElement { return (T)window.FindName(name); }
    static Brush BrushFor(string key) { return (Brush)Application.Current.FindResource(key); }
    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

    void TryBackdrop() {
        var hwnd = new WindowInteropHelper(window).Handle;
        try {
            int dark = 1, round = 2, mainWindow = 2;
            DwmSetWindowAttribute(hwnd, 20, ref dark, 4);
            DwmSetWindowAttribute(hwnd, 33, ref round, 4);
            if (DwmSetWindowAttribute(hwnd, 38, ref mainWindow, 4) == 0) {
                var chrome = (System.Windows.Shell.WindowChrome)System.Windows.Shell.WindowChrome.GetWindowChrome(window).Clone();
                chrome.GlassFrameThickness = new Thickness(-1);
                System.Windows.Shell.WindowChrome.SetWindowChrome(window,chrome);
                window.Background = Brushes.Transparent;
                HwndSource.FromHwnd(hwnd).CompositionTarget.BackgroundColor = Colors.Transparent;
                var tint = BrushFor("WarmBackground").Clone();
                tint.Opacity = 0.82;
                Find<Border>("Backdrop").Background = tint;
            }
        } catch (DllNotFoundException) { } catch (EntryPointNotFoundException) { }
    }
    EmberChat(Window window, HttpClient client) {
        this.window = window;
        this.client = client;
        window.SourceInitialized += (s,e) => TryBackdrop();
        Find<Button>("Minimize").Click += (s,e) => SystemCommands.MinimizeWindow(window);
        Find<Button>("Maximize").Click += (s,e) => {
            if (window.WindowState == WindowState.Maximized) SystemCommands.RestoreWindow(window);
            else SystemCommands.MaximizeWindow(window);
        };
        window.StateChanged += (s,e) => Find<Button>("Maximize").Content = window.WindowState == WindowState.Maximized ? "❐" : "□";
        Find<Button>("CloseWindow").Click += (s,e) => SystemCommands.CloseWindow(window);
        Find<Button>("StopTask").Click += async (s,e) => await StopTask();
        Find<Button>("PauseTask").Click += async (s,e) => await PauseTask();
        window.PreviewKeyDown += async (s,e) => {
            if (!busy || e.Key != Key.Escape || e.IsRepeat) return;
            e.Handled = true;
            if (escape.IsRunning && escape.ElapsedMilliseconds <= 650) {
                escape.Reset();
                await StopTask();
            } else escape.Restart();
        };
        Find<Button>("Send").Click += async (s,e) => await SendInput();
        Find<TextBox>("Input").KeyDown += async (s,e) => {
            if (e.Key == Key.Enter) { e.Handled = true; await SendInput(); }
        };
        Find<Button>("Memory").Click += async (s,e) => await Query("How much RAM is available?");
        Find<Button>("Undo").Click += async (s,e) => await Query("undo");
        Find<Button>("Organize").Click += async (s,e) => {
            string path = PickFolder();
            if (path != null) await Query("organize files by type in \"" + path + "\"");
        };
        window.ContentRendered += (s,e) => Find<TextBox>("Input").Focus();
    }

    string PickFolder() {
        var picker = Load<Window>("Picker.xaml");
        picker.Owner = window;
        var path = (TextBox)picker.FindName("Location");
        var hint = (TextBlock)picker.FindName("Hint");
        var folders = (StackPanel)picker.FindName("Folders");
        string selected = null, current = null;
        Action<string> navigate = null;
        navigate = target => {
            try {
                string directory = target == null ? null : Path.GetFullPath(target);
                string[] entries = directory == null ? Directory.GetLogicalDrives() :
                    Directory.GetDirectories(directory).OrderBy(x => x, StringComparer.CurrentCultureIgnoreCase).ToArray();
                folders.Children.Clear();
                current = directory;
                path.Text = directory ?? "";
                hint.Text = directory == null ? "Select a drive." : "";
                foreach (string entry in entries) {
                    string child = entry;
                    var button = new Button { Content = directory == null ? entry : Path.GetFileName(entry),
                        Margin = new Thickness(0,1,0,2), HorizontalAlignment = HorizontalAlignment.Left };
                    button.Click += (s,e) => navigate(child);
                    folders.Children.Add(button);
                }
            } catch (Exception ex) { hint.Text = ex.Message; }
        };
        ((Button)picker.FindName("Go")).Click += (s,e) => navigate(path.Text);
        path.KeyDown += (s,e) => { if (e.Key == Key.Enter) { e.Handled=true; navigate(path.Text); } };
        ((Button)picker.FindName("Up")).Click += (s,e) => {
            var parent = current == null ? null : Directory.GetParent(current);
            navigate(parent == null ? null : parent.FullName);
        };
        ((Button)picker.FindName("Choose")).Click += (s,e) => {
            if (!Path.IsPathRooted(path.Text) || !Directory.Exists(path.Text)) {
                hint.Text = "Enter an existing absolute folder path."; return;
            }
            selected = Path.GetFullPath(path.Text);
            picker.DialogResult = true;
        };
        navigate(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile));
        picker.ShowDialog();
        return selected;
    }
    async Task SendInput() {
        var input = Find<TextBox>("Input");
        string message = input.Text.Trim();
        if (busy || message.Length == 0) return;
        input.Clear();
        await Query(message, approvalId);
    }
    static string FileIcon(string source) {
        string ext = Path.GetExtension(source).ToLowerInvariant();
        if (new[]{".jpg",".jpeg",".png",".gif",".svg",".bmp",".webp"}.Contains(ext)) return "▧";
        if (new[]{".wav",".mp3",".flac",".ogg"}.Contains(ext)) return "♫";
        if (new[]{".pptx",".ppt",".odp",".pptm"}.Contains(ext)) return "▣";
        if (new[]{".csv",".xlsx",".xls",".ods"}.Contains(ext)) return "▦";
        if (new[]{".zip",".7z",".rar",".gz"}.Contains(ext)) return "▤";
        return "▥";
    }
    static TextBox Copyable(string text, Brush foreground, bool mono) {
        return new TextBox { Text=text, Foreground=foreground, Background=Brushes.Transparent,
            Padding=new Thickness(0), IsReadOnly=true, TextWrapping=TextWrapping.Wrap,
            FontFamily=new FontFamily(mono ? "Cascadia Mono, Consolas" : "Segoe UI Variable Text, Segoe UI") };
    }
    void Bubble(string message, bool user, bool pending) {
        var color = BrushFor(user ? "Ink" : "Text");
        var panel = new StackPanel();
        panel.Children.Add(new TextBlock { Text=user ? "You" : "EmberOS", Foreground=color,
            FontWeight=FontWeights.SemiBold, Margin=new Thickness(0,0,0,6) });
        if (!user && pending && message.StartsWith("Organization preview (", StringComparison.Ordinal)) {
            foreach (var line in message.Split('\n')) {
                string row = line.Trim();
                int arrow = row.IndexOf(" → ",StringComparison.Ordinal);
                if (arrow < 0) { panel.Children.Add(Copyable(row,color,false)); continue; }
                var item = new DockPanel { Margin=new Thickness(0,5,0,5) };
                item.Children.Add(new TextBlock { Text=FileIcon(row.Substring(0,arrow)), Foreground=BrushFor("Accent"),
                    Margin=new Thickness(0,1,10,0), FontSize=18 });
                item.Children.Add(Copyable(row,color,true));
                panel.Children.Add(item);
            }
        } else { panel.Children.Add(Copyable(message,color,false)); }
        if (pending) {
            approval = new StackPanel { Orientation=Orientation.Horizontal, Margin=new Thickness(0,10,0,0) };
            var yes = new Button { Content="Confirm", Style=(Style)window.FindResource("Primary") };
            var no = new Button { Content="Cancel", Background=Brushes.Transparent };
            string preview = approvalId;
            yes.Click += async (s,e) => { if (approvalId == preview) await Query("yes", preview); };
            no.Click += async (s,e) => { if (approvalId == preview) await Query("no", preview); };
            approval.Children.Add(yes); approval.Children.Add(no); panel.Children.Add(approval);
        }
        var bubble = new Border { Child=panel, CornerRadius=new CornerRadius(18), Padding=new Thickness(16,12,16,12),
            Margin=user ? new Thickness(36,0,0,10) : new Thickness(0,0,30,10),
            HorizontalAlignment=user ? HorizontalAlignment.Right : HorizontalAlignment.Left,
            BorderBrush=BrushFor("Outline"), BorderThickness=new Thickness(user ? 0 : 1),
            Background=BrushFor(user ? "Flame" : "Surface") };
        Find<StackPanel>("Messages").Children.Add(bubble);
        if (SystemParameters.ClientAreaAnimation) bubble.BeginAnimation(UIElement.OpacityProperty,new DoubleAnimation(0,1,TimeSpan.FromMilliseconds(180)));
        Find<ScrollViewer>("History").ScrollToEnd();
    }
    async Task StopTask() {
        string target = activeRequest;
        var stop = Find<Button>("StopTask");
        if (target == null || !stop.IsEnabled) return;
        stop.IsEnabled = false;
        Find<Button>("PauseTask").IsEnabled = false;
        var hint = Find<TextBlock>("Hint");
        hint.Text = "Stop requested. The current action may still complete.";
        try {
            var command = new { action="interrupt", request_id=target };
            using (var timeout = new System.Threading.CancellationTokenSource(3000))
            using (var body = new StringContent(json.Serialize(command), Encoding.UTF8, "application/json"))
            using (var response = await client.PostAsync("control", body, timeout.Token)) {
                if (activeRequest != target) return;
                response.EnsureSuccessStatusCode();
                Find<TextBlock>("Status").Text = "Stop requested";
                hint.Text = "EmberOS will report the result when the task stops.";
            }
        } catch (Exception) {
            if (activeRequest != target) return;
            hint.Text = "The service did not confirm the stop. Try again.";
            stop.IsEnabled = true;
            Find<Button>("PauseTask").IsEnabled = true;
        }
    }
    async Task PauseTask() {
        string target = activeRequest;
        var button = Find<Button>("PauseTask");
        if (target == null || !button.IsEnabled) return;
        button.IsEnabled = false;
        string action = paused ? "resume" : "pause";
        try {
            using (var timeout = new System.Threading.CancellationTokenSource(3000))
            using (var body = new StringContent(json.Serialize(new { action=action, request_id=target }), Encoding.UTF8, "application/json"))
            using (var response = await client.PostAsync("control", body, timeout.Token)) {
                if (activeRequest != target) return;
                response.EnsureSuccessStatusCode();
                paused = !paused;
                button.Content = paused ? "Resume" : "Pause";
                if (Find<Button>("StopTask").IsEnabled)
                    Find<TextBlock>("Status").Text = paused ? "Pause requested" : "Task active";
            }
        } catch (Exception) {
            if (activeRequest == target && Find<Button>("StopTask").IsEnabled)
                Find<TextBlock>("Hint").Text = "The service did not confirm the control request.";
        } finally {
            if (activeRequest == target && Find<Button>("StopTask").IsEnabled)
                button.IsEnabled = true;
        }
    }
    async Task Query(string message, string preview=null) {
        if (busy) return;
        busy=true;
        activeRequest=Guid.NewGuid().ToString("N");
        string target = activeRequest;
        approvalId=null;
        paused=false;
        Find<Button>("PauseTask").Content="Pause";
        Find<Button>("PauseTask").IsEnabled=true;
        Find<Button>("PauseTask").Visibility=Visibility.Visible;
        escape.Reset();
        Find<StackPanel>("Welcome").Visibility=Visibility.Collapsed;
        Find<Button>("StopTask").IsEnabled=true;
        Find<Button>("StopTask").Visibility=Visibility.Visible;
        Find<Button>("Send").Visibility=Visibility.Collapsed;
        Find<TextBlock>("Hint").Text="Press Escape twice to request a stop.";
        if (approval != null) { approval.Visibility=Visibility.Collapsed; approval=null; }
        var buttons=new[]{"Send","Memory","Organize","Undo"};
        foreach (string name in buttons) Find<Button>(name).IsEnabled=false;
        var status=Find<TextBlock>("Status");
        var dot=Find<FrameworkElement>("Dot");
        status.Text="Task active";
        if (SystemParameters.ClientAreaAnimation) dot.BeginAnimation(UIElement.OpacityProperty,new DoubleAnimation(1,0.35,TimeSpan.FromMilliseconds(800)) {
            AutoReverse=true, RepeatBehavior=RepeatBehavior.Forever });
        Bubble(message,true,false);
        try {
            using (var body=new StringContent(json.Serialize(new { input=message, request_id=target, approval_id=preview }),Encoding.UTF8,"application/json"))
            using (var response=await client.PostAsync("query",body)) {
                if (!response.IsSuccessStatusCode) {
                    var failure=json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                    throw new InvalidOperationException(Convert.ToString(failure["error"]));
                }
                var data=json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (activeRequest != target || !Object.Equals(data["request_id"], target))
                    throw new InvalidOperationException("Task ID mismatch.");
                object pending, token;
                bool needsApproval = data.TryGetValue("pending_confirmation",out pending) && Object.Equals(pending,true);
                approvalId = needsApproval && data.TryGetValue("approval_id",out token) ? token as string : null;
                Bubble((string)data["response"],false,approvalId != null);
                status.Text=Object.Equals(data["task_state"],"stopped") ? "Stopped" :
                    (approvalId != null ? "Approval required" : "Ready");
            }
        } catch (Exception ex) {
            Bubble("Request failed.\n"+ex.Message,false,false);
            status.Text="Request failed";
        } finally {
            dot.BeginAnimation(UIElement.OpacityProperty,null);
            activeRequest=null;
            busy=false;
            Find<Button>("StopTask").Visibility=Visibility.Collapsed;
            Find<Button>("PauseTask").Visibility=Visibility.Collapsed;
            Find<Button>("Send").Visibility=Visibility.Visible;
            Find<TextBlock>("Hint").Text="Press Enter to send a request.";
            foreach (string name in buttons) Find<Button>(name).IsEnabled=true;
            Find<TextBox>("Input").Focus();
        }
    }

    [STAThread]
    public static void Main() {
        try {
            var config=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(File.ReadAllText("config/default.json"));
            object port;
            var address=new UriBuilder("http","127.0.0.1",config.TryGetValue("agent_api_port",out port) ? Convert.ToInt32(port) : 8766);
            using (var client=new HttpClient(new HttpClientHandler { AllowAutoRedirect=false, UseProxy=false })) {
                client.BaseAddress=address.Uri;
                client.Timeout=System.Threading.Timeout.InfiniteTimeSpan;
                var app=new Application();
                app.Resources=Load<ResourceDictionary>("Theme.xaml");
                var window=Load<Window>("Chat.xaml");
                new EmberChat(window,client);
                app.Run(window);
            }
        } catch (Exception ex) { MessageBox.Show(ex.ToString(),"EmberOS startup"); Environment.ExitCode=1; }
    }
}
