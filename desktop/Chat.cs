using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Security.Cryptography;
using System.Threading;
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
    string approvalRequest;
    long approvalGeneration;
    bool paused;
    string dialogueId;
    Button revisionButton;
    Dictionary<string,object> revisionOffer;
    System.Diagnostics.Process voiceProcess;
    long voiceGeneration;
    long queryRevision;
    bool voiceCapture, voiceSpeech, voiceReleaseFailed;
    string lastReply;
    string voiceCanceledRequest;
    string voiceTaskAtStart;
    long voiceQueryAtStart;
    string pendingVoiceCommand;
    bool voiceWriteActive;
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
        Find<Button>("VoiceTalk").Click += (s,e) => {
            if (voiceCapture) MuteVoice();
            else VoiceCommand("listen");
        };
        Find<Button>("VoiceListen").Click += (s,e) => VoiceCommand("listen_onset");
        Find<Button>("VoiceDuplex").Click += (s,e) => VoiceCommand("read_listen", lastReply);
        Find<Button>("VoiceRead").Click += (s,e) => {
            if (voiceSpeech) MuteVoice();
            else if (!voiceCapture && lastReply != null) VoiceCommand("speak", lastReply);
        };
        window.Closed += (s,e) => CloseVoice();
        Find<Button>("StopTask").Click += async (s,e) => {
            if (busy) await StopTask();
            else {
                MuteVoice();
                await StopCurrentTask();
            }
        };
        Find<Button>("PauseTask").Click += async (s,e) => await PauseTask();
        window.PreviewKeyDown += async (s,e) => {
            if (e.Key != Key.Escape || e.IsRepeat) return;
            e.Handled = true;
            if (escape.IsRunning && escape.ElapsedMilliseconds <= 650) {
                escape.Reset();
                if (busy) await StopTask();
                else {
                    MuteVoice();
                    await StopCurrentTask();
                }
            } else escape.Restart();
        };
        Find<Button>("Send").Click += async (s,e) => await SendInput();
        Find<TextBox>("Input").KeyDown += async (s,e) => {
            if (e.Key == Key.Enter) { e.Handled = true; await SendInput(); }
        };
        Find<Button>("Memory").Click += async (s,e) => await Operation("Memory status", "ram_status", new Dictionary<string,object>());
        Find<Button>("Undo").Click += async (s,e) => await SendRequest("Undo", "control", new Dictionary<string,object>{{"action","rollback"}});
        Find<Button>("Organize").Click += async (s,e) => {
            string path = PickFolder();
            if (path != null) await Operation("Organize " + path, "organize_folder", new Dictionary<string,object>{{"folder",path},{"preview_only",false}});
        };
        window.ContentRendered += async (s,e) => {
            Find<TextBox>("Input").Focus();
            await RefreshModelStatus();
        };
    }

    async Task RefreshModelStatus() {
        var label = Find<TextBlock>("ModelStatus");
        try {
            using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(2)))
            using (var response = await client.GetAsync("status", timeout.Token)) {
                response.EnsureSuccessStatusCode();
                var data = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                object active, selected;
                var family = data.TryGetValue("active_model_family", out active) ? active as string : null;
                var selection = data.TryGetValue("configured_model_family", out selected) ? selected as string : null;
                label.Text = family ?? (selection == null ? "Unloaded" : selection + " (unloaded)");
                label.ToolTip = "Local model selection. Needle 3 proposes one action per independent request.";
            }
        } catch (Exception) {
            label.Text = "Model status unavailable";
        }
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
        if (voiceCapture || dialogueId != null || (busy && !paused) || message.Length == 0) return;
        input.Clear();
        if (busy) await SendDialogue(message);
        else await SendText(message);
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
    void Bubble(string message, bool user, bool pending, int recordCount=0) {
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
            approval = new StackPanel { Orientation=Orientation.Horizontal, Margin=new Thickness(0,10,0,0),
                IsEnabled=!voiceCapture };
            var yes = new Button { Content="Confirm", Style=(Style)window.FindResource("Primary") };
            var no = new Button { Content="Cancel", Background=Brushes.Transparent };
            string preview = approvalId;
            yes.Click += async (s,e) => { if (approvalId == preview) await Review("approve"); };
            no.Click += async (s,e) => { if (approvalId == preview) await Review("cancel"); };
            approval.Children.Add(yes); approval.Children.Add(no);
            if (recordCount > 1) {
                var records = new ComboBox { ItemsSource=Enumerable.Range(1,recordCount), SelectedIndex=0,
                    MinWidth=56, Margin=new Thickness(8,0,4,0) };
                System.Windows.Automation.AutomationProperties.SetName(records, "Recovery record number");
                var select = new Button { Content="Select record" };
                select.Click += async (s,e) => {
                    if (approvalId == preview && records.SelectedItem is int)
                        await Review("select", (int)records.SelectedItem);
                };
                approval.Children.Add(records); approval.Children.Add(select);
            }
            panel.Children.Add(approval);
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
    void ShowTranscript(string text) {
        var transcript = Find<TextBox>("VoiceTranscript");
        transcript.Text = String.IsNullOrEmpty(text) ? "" : "Recognized speech: " + text;
        transcript.Visibility = String.IsNullOrEmpty(text) ? Visibility.Collapsed : Visibility.Visible;
    }
    void SetVoiceState(string mode, string message, bool microphoneOpen=false) {
        voiceCapture = mode == "capture" || mode == "muting";
        voiceSpeech = mode == "speech";
        var talk = Find<Button>("VoiceTalk");
        talk.Content = mode == "muting" ? "Mute requested" :
            (microphoneOpen ? "Mute microphone" : (voiceCapture ? "Cancel voice request" : "Talk"));
        talk.IsEnabled = mode != "muting";
        System.Windows.Automation.AutomationProperties.SetName(talk,
            voiceCapture ? (string)talk.Content : "Push to talk");
        foreach (string name in new[]{"Memory","Organize","Undo"})
            Find<Button>(name).IsEnabled = !voiceCapture && !busy;
        UpdateDialogueControls();
        if (approval != null) approval.IsEnabled = !voiceCapture && !busy;
        Find<Button>("VoiceListen").IsEnabled = mode == "idle";
        Find<Button>("VoiceRead").Content = voiceSpeech ? "Silence" : "Read reply";
        Find<Button>("VoiceRead").IsEnabled = voiceSpeech || (mode == "idle" && lastReply != null);
        Find<Button>("VoiceDuplex").IsEnabled = mode == "idle" && lastReply != null;
        Find<TextBlock>("VoiceStatus").Text = message;
    }
    void UpdateDialogueControls() {
        var send = Find<Button>("Send");
        send.Visibility = (!busy || paused) ? Visibility.Visible : Visibility.Collapsed;
        send.IsEnabled = !voiceCapture && dialogueId == null && (!busy || paused);
        if (revisionButton != null)
            revisionButton.IsEnabled = !busy && !voiceCapture && dialogueId == null && revisionOffer != null;
    }
    void ClearRevision() {
        revisionOffer = null;
        if (revisionButton != null) {
            revisionButton.Visibility = Visibility.Collapsed;
            revisionButton = null;
        }
    }
    void OfferRevision(Dictionary<string,object> data) {
        ClearRevision();
        revisionOffer = new Dictionary<string,object> {
            {"revision_id", data["revision_id"]}, {"task_request_id", data["request_id"]},
            {"task_generation", data["generation"]}
        };
        revisionButton = new Button { Content="Review revision", Margin=new Thickness(0,0,0,12),
            HorizontalAlignment=HorizontalAlignment.Left };
        var offer = revisionOffer;
        revisionButton.Click += async (s,e) => {
            if (revisionOffer != offer || busy || voiceCapture || dialogueId != null) return;
            try {
                var task = await TaskStatus();
                var previous = task["last_task"] as Dictionary<string,object>;
                if (Object.Equals(task["busy"],true) || previous == null ||
                        !Object.Equals(previous["task_state"],"stopped") ||
                        !Object.Equals(previous["request_id"],offer["task_request_id"]) ||
                        Convert.ToInt64(previous["generation"]) != Convert.ToInt64(offer["task_generation"])) {
                    Find<TextBlock>("Hint").Text = "Stop the matching task before review.";
                    return;
                }
                if (revisionOffer == offer && !busy && !voiceCapture && dialogueId == null)
                    await SendRequest("Review revision", "revision", new Dictionary<string,object>(offer));
            } catch (Exception) {
                Find<TextBlock>("Hint").Text = "Revision status unavailable.";
            }
        };
        Find<StackPanel>("Messages").Children.Add(revisionButton);
        UpdateDialogueControls();
    }
    async Task SendDialogue(string message, Dictionary<string,object> voiceEvent=null) {
        if (dialogueId != null || voiceCapture) {
            Find<TextBlock>("VoiceStatus").Text = "A dialogue is active. The task remains paused.";
            return;
        }
        if (voiceSpeech) MuteVoice();
        string ident = Guid.NewGuid().ToString("N");
        dialogueId = ident;
        long revision = queryRevision, voice = voiceGeneration;
        string target = voiceEvent == null ? activeRequest : voiceEvent["request_id"] as string;
        ClearRevision();
        lastReply = null;
        UpdateDialogueControls();
        Bubble(message,true,false);
        try {
            var task = await TaskStatus();
            if (!Object.Equals(task["request_id"],target) ||
                    (!Object.Equals(task["task_state"],"paused") && !Object.Equals(task["task_state"],"pausing")))
                throw new InvalidOperationException("The task pause changed or is not confirmed.");
            long generation = Convert.ToInt64(task["generation"]);
            long pause = Convert.ToInt64(task["pause_generation"]);
            if (voiceEvent != null && (generation != Convert.ToInt64(voiceEvent["task_generation"])
                    || pause != Convert.ToInt64(voiceEvent["pause_generation"])))
                throw new InvalidOperationException("The voice pause expired.");
            if (dialogueId != ident || revision != queryRevision ||
                    (voiceEvent != null && voice != voiceGeneration)) return;
            var payload = new { input=message, request_id=target, generation=generation,
                pause_generation=pause, dialogue_id=ident, voice=voiceEvent != null };
            using (var body = new StringContent(json.Serialize(payload), Encoding.UTF8, "application/json"))
            using (var response = await client.PostAsync("dialogue",body)) {
                var data = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (dialogueId != ident || revision != queryRevision ||
                        (voiceEvent != null && voice != voiceGeneration)) return;
                if (!response.IsSuccessStatusCode)
                    throw new InvalidOperationException(Convert.ToString(data["error"]));
                if (!Object.Equals(data["dialogue_id"],ident) || !Object.Equals(data["request_id"],target)
                        || Convert.ToInt64(data["generation"]) != generation)
                    throw new InvalidOperationException("The dialogue identity changed.");
                lastReply = Convert.ToString(data["response"]);
                Find<Button>("VoiceRead").IsEnabled = !voiceCapture && !voiceSpeech;
                Find<Button>("VoiceDuplex").IsEnabled = !voiceCapture && !voiceSpeech;
                Bubble(lastReply,false,false);
                if (data.ContainsKey("revision_id")) OfferRevision(data);
            }
        } catch (Exception ex) {
            if (dialogueId == ident && revision == queryRevision)
                Bubble(ex.Message,false,false);
        } finally {
            if (dialogueId == ident) {
                dialogueId = null;
                UpdateDialogueControls();
            }
        }
    }
    void ClearApproval() {
        approvalId = null;
        approvalRequest = null;
        if (approval != null) { approval.Visibility = Visibility.Collapsed; approval = null; }
    }
    async void VoiceEvent(System.Diagnostics.Process process, string line) {
        if (voiceProcess != process || line == null) return;
        try {
            var data = json.Deserialize<Dictionary<string,object>>(line);
            if (Convert.ToInt64(data["generation"]) != voiceGeneration) return;
            if (Object.Equals(data["event"], "fatal")) {
                voiceReleaseFailed = true;
                SetVoiceState("muting", (string)data["message"]);
                return;
            }
            string mode = data["mode"] as string;
            if (mode != "idle" && mode != "capture" && mode != "speech") return;
            object mic;
            SetVoiceState(mode, (string)data["message"],
                data.TryGetValue("microphone_open", out mic) && Object.Equals(mic, true));
            if (Object.Equals(data["event"], "speech_onset")) {
                lastReply = null;
                dialogueId = null;
                ClearRevision();
                UpdateDialogueControls();
            }
            if (Object.Equals(data["event"], "result")) {
                long revision = voiceQueryAtStart;
                long voice = voiceGeneration;
                string expected = voiceTaskAtStart;
                string observedId = data["request_id"] as string;
                if (revision != queryRevision || expected != (activeRequest ?? approvalRequest)
                    || (expected != null && expected != observedId)) return;
                var current = await TaskStatus();
                var observed = Object.Equals(current["busy"], true) ? current :
                    current["last_task"] as Dictionary<string,object>;
                if (voiceProcess != process || voice != voiceGeneration || revision != queryRevision
                    || expected != (activeRequest ?? approvalRequest)) return;
                if (observedId == null) {
                    if (observed != null || data["task_generation"] != null) return;
                } else if (observed == null || !Object.Equals(observed["request_id"], observedId)
                    || Convert.ToInt64(observed["generation"]) != Convert.ToInt64(data["task_generation"]))
                    return;
                object pauseValue;
                bool held = data.TryGetValue("pause_generation", out pauseValue) && pauseValue != null;
                if (held && (!Object.Equals(current["busy"],true) ||
                        Convert.ToInt64(current["pause_generation"]) != Convert.ToInt64(pauseValue))) return;
                object spoken;
                ShowTranscript(data.TryGetValue("transcript", out spoken) ? spoken as string : null);
                if (Object.Equals(data["invalidate_preview"], true)) {
                    string canceled = data["request_id"] as string;
                    if (canceled != null && (canceled == activeRequest || canceled == approvalRequest)) {
                        voiceCanceledRequest = canceled;
                        ClearApproval();
                    }
                }
                string draft = data["draft"] as string;
                if (!String.IsNullOrEmpty(draft)) {
                    var input = Find<TextBox>("Input");
                    if (held) {
                        paused = busy;
                        UpdateDialogueControls();
                        await SendDialogue(draft,data);
                    } else if (!busy && String.IsNullOrWhiteSpace(input.Text)) {
                        await SendText(draft, Convert.ToInt64(data["observed_generation"]), true);
                        return;
                    } else if (String.IsNullOrWhiteSpace(input.Text)) {
                        input.Text = draft;
                        input.Focus();
                    } else {
                        Find<TextBlock>("VoiceStatus").Text = "The message box has text. Clear it before you dictate again.";
                    }
                }
            }
            string target = activeRequest;
            long generation = voiceGeneration;
            if (target != null) {
                var task = await TaskStatus();
                if (activeRequest != target || generation != voiceGeneration ||
                    !Object.Equals(task["request_id"], target)) return;
                string state = Convert.ToString(task["task_state"]);
                if (!Find<Button>("StopTask").IsEnabled && state != "stopping") return;
                if (state == "stopping") Find<Button>("PauseTask").IsEnabled = false;
                paused = state == "pausing" || state == "paused";
                Find<Button>("PauseTask").Content = paused ? "Resume" : "Pause";
                UpdateDialogueControls();
                Find<TextBlock>("Status").Text = state == "paused" ? "Paused" :
                    (state == "pausing" ? "Pause requested" :
                    (state == "stopping" ? "Stop requested" : "Task active"));
            }
        } catch (Exception) { /* Ignore invalid or obsolete process output. */ }
    }
    void StartVoice() {
        if (voiceProcess != null && !voiceProcess.HasExited) return;
        voiceReleaseFailed = false;
        string python = new[]{@"env\python-embed\python.exe", @"env\venv\Scripts\python.exe"}
            .Select(Path.GetFullPath).FirstOrDefault(File.Exists);
        if (python == null) throw new FileNotFoundException("Local Python runtime unavailable.");
        var start = new System.Diagnostics.ProcessStartInfo {
            FileName = python,
            Arguments = "-B -u -m emberos.voice_client --port " + client.BaseAddress.Port,
            WorkingDirectory = Directory.GetCurrentDirectory(),
            UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8
        };
        var process = new System.Diagnostics.Process { StartInfo = start };
        process.EnableRaisingEvents = true;
        process.OutputDataReceived += (s,e) => {
            if (e.Data != null) window.Dispatcher.BeginInvoke(new Action(() => VoiceEvent(process,e.Data)));
        };
        process.ErrorDataReceived += (s,e) => { }; // Audio errors have a separate status message.
        process.Exited += (s,e) => window.Dispatcher.BeginInvoke(new Action(() => {
            if (voiceProcess == process) {
                voiceProcess = null;
                SetVoiceState("idle", voiceReleaseFailed
                    ? "Audio process closed after a device release failure."
                    : "Voice unavailable. Check the local voice pack and audio device.");
                voiceReleaseFailed = false;
            }
            process.Dispose();
        }));
        process.Start();
        voiceProcess = process;
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();
    }
    void VoiceCommand(string action, string message=null) {
        ShowTranscript(null);
        try {
            if (action != "mute") StartVoice();
            if (voiceProcess == null) return;
            voiceGeneration++;
            voiceTaskAtStart = activeRequest ?? approvalRequest;
            voiceQueryAtStart = queryRevision;
            pendingVoiceCommand = json.Serialize(new {
                action=action, generation=voiceGeneration, request_id=voiceTaskAtStart,
                text=message == null ? null : message.Substring(0, Math.Min(400, message.Length))
            });
            if (action == "listen" || action == "listen_onset")
                SetVoiceState("capture", "Prepare microphone. Wait for the prompt.");
            else if (action == "read_listen")
                SetVoiceState("capture", "Prepare echo cancellation. Wait for the prompt.");
            else if (action == "speak") SetVoiceState("speech", "Microphone muted. Prepare local speech.");
            else SetVoiceState("muting", "Mute requested.");
            WriteVoiceCommands();
            if (action == "mute") CheckMute(voiceProcess, voiceGeneration);
        } catch (Exception) {
            CloseVoice();
            SetVoiceState("idle", "Voice unavailable. Check the local voice pack.");
        }
    }
    async void CheckMute(System.Diagnostics.Process process, long generation) {
        await Task.Delay(3000);
        if (voiceProcess == process && voiceGeneration == generation && voiceCapture) {
            CloseVoice();
            SetVoiceState("idle", "Audio process closed. Check task status.");
        }
    }
    async void WriteVoiceCommands() {
        if (voiceWriteActive) return;
        voiceWriteActive = true;
        try {
            while (voiceProcess != null && pendingVoiceCommand != null) {
                var process = voiceProcess;
                string command = pendingVoiceCommand;
                pendingVoiceCommand = null;
                try {
                    byte[] bytes = Encoding.UTF8.GetBytes(command + "\n");
                    var pipe = process.StandardInput.BaseStream;
                    await pipe.WriteAsync(bytes, 0, bytes.Length);
                    await pipe.FlushAsync();
                } catch (Exception) {
                    if (voiceProcess == process) {
                        CloseVoice();
                        SetVoiceState("idle", "Voice unavailable. Check the local voice pack.");
                    }
                }
            }
        } finally { voiceWriteActive = false; }
    }
    void MuteVoice() {
        if (voiceProcess != null && (voiceCapture || voiceSpeech)) VoiceCommand("mute");
    }
    void CloseVoice() {
        var process = voiceProcess;
        voiceProcess = null;
        pendingVoiceCommand = null;
        voiceGeneration++;
        if (process == null) return;
        try {
            // Terminate only the audio process that this window owns.
            if (!process.HasExited) process.Kill();
        } catch (Exception) { }
    }
    async Task StopCurrentTask() {
        dialogueId = null;
        UpdateDialogueControls();
        long revision = queryRevision;
        try {
            var task = await TaskStatus();
            if (revision != queryRevision || busy) return;
            bool active = Object.Equals(task["busy"], true);
            var target = active ? task : task["last_task"] as Dictionary<string,object>;
            if (target == null || (!active && !Object.Equals(task["has_preview"], true))) {
                Find<TextBlock>("Hint").Text = "No active task or preview.";
                return;
            }
            var command = new { action=active ? "interrupt" : "discard_preview",
                request_id=target["request_id"], generation=target["generation"] };
            using (var timeout = new System.Threading.CancellationTokenSource(3000))
            using (var body = new StringContent(json.Serialize(command), Encoding.UTF8, "application/json"))
            using (var response = await client.PostAsync("control", body, timeout.Token)) {
                response.EnsureSuccessStatusCode();
                if (revision != queryRevision || busy) return;
                ClearApproval();
                Find<TextBlock>("Hint").Text = active ? "Stop requested." : "Preview canceled.";
            }
        } catch (Exception) {
            if (revision == queryRevision && !busy)
                Find<TextBlock>("Hint").Text = "The service did not confirm the stop.";
        }
    }
    async Task<Dictionary<string,object>> TaskStatus() {
        using (var timeout = new System.Threading.CancellationTokenSource(2000))
        using (var response = await client.GetAsync("task-status", timeout.Token)) {
            response.EnsureSuccessStatusCode();
            return json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
        }
    }
    async Task StopTask() {
        dialogueId = null;
        UpdateDialogueControls();
        MuteVoice();
        string target = activeRequest;
        long revision = queryRevision;
        var stop = Find<Button>("StopTask");
        if (target == null || !stop.IsEnabled) return;
        stop.IsEnabled = false;
        Find<Button>("PauseTask").IsEnabled = false;
        var hint = Find<TextBlock>("Hint");
        hint.Text = "Stop requested. The current action may still complete.";
        try {
            var task = await TaskStatus();
            bool active = Object.Equals(task["busy"], true);
            var observed = active ? task : task["last_task"] as Dictionary<string,object>;
            if (observed == null || !Object.Equals(observed["request_id"], target))
                throw new InvalidOperationException("No matching task.");
            if (!active && !Object.Equals(task["has_preview"], true)) {
                if (activeRequest == target) hint.Text = "The task has ended.";
                stop.IsEnabled = true;
                return;
            }
            var command = new { action=active ? "interrupt" : "discard_preview",
                request_id=target, generation=observed["generation"] };
            using (var timeout = new System.Threading.CancellationTokenSource(3000))
            using (var body = new StringContent(json.Serialize(command), Encoding.UTF8, "application/json"))
            using (var response = await client.PostAsync("control", body, timeout.Token)) {
                if (revision != queryRevision) return;
                response.EnsureSuccessStatusCode();
                if (!active) {
                    voiceCanceledRequest = target;
                    ClearApproval();
                    Find<TextBlock>("Status").Text = "Preview canceled";
                    hint.Text = "The preview was canceled.";
                } else if (activeRequest == target) {
                    Find<TextBlock>("Status").Text = "Stop requested";
                    hint.Text = "EmberOS will report the result when the task stops.";
                }
            }
        } catch (Exception) {
            if (revision != queryRevision) return;
            hint.Text = "The service did not confirm the stop. Try again.";
            stop.IsEnabled = true;
            Find<Button>("PauseTask").IsEnabled = true;
        }
    }
    async Task PauseTask() {
        dialogueId = null;
        UpdateDialogueControls();
        MuteVoice();
        string target = activeRequest;
        var button = Find<Button>("PauseTask");
        if (target == null || !button.IsEnabled) return;
        button.IsEnabled = false;
        string action = paused ? "resume" : "pause";
        try {
            var task = await TaskStatus();
            if (!Object.Equals(task["request_id"], target)) throw new InvalidOperationException("No matching task.");
            long generation = Convert.ToInt64(task["generation"]);
            using (var timeout = new System.Threading.CancellationTokenSource(3000))
            using (var body = new StringContent(json.Serialize(new { action=action, request_id=target, generation=generation }), Encoding.UTF8, "application/json"))
            using (var response = await client.PostAsync("control", body, timeout.Token)) {
                if (activeRequest != target) return;
                response.EnsureSuccessStatusCode();
                paused = action == "pause";
                button.Content = paused ? "Resume" : "Pause";
                UpdateDialogueControls();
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
    Task Operation(string label, string tool, Dictionary<string,object> parameters) {
        return SendRequest(label, "operations", new Dictionary<string,object>{
            {"steps", new[]{new {id="1", depends_on=new string[0], tool=tool, @params=parameters}}}});
    }

    Task Review(string decision, int? fileIndex=null) {
        if (approvalId == null) return Task.FromResult(0);
        var payload = new Dictionary<string,object>{{"decision",decision},{"approval_id",approvalId},
            {"preview_request_id",approvalRequest},{"preview_generation",approvalGeneration}};
        if (fileIndex.HasValue) payload["file_index"] = fileIndex.Value;
        string label = decision == "approve" ? "Confirm" :
            (decision == "select" ? "Select recovery record" : "Cancel preview");
        return SendRequest(label, "approval", payload);
    }

    Task SendText(string message, long? generation=null, bool voice=false) {
        var payload = new Dictionary<string,object>{{"input",message}};
        if (generation.HasValue) payload["expected_generation"] = generation.Value;
        if (voice) payload["voice"] = true;
        return SendRequest(message, "query", payload);
    }

    async Task SendRequest(string message, string endpoint, Dictionary<string,object> payload) {
        if (busy || voiceCapture) return;
        queryRevision++;
        dialogueId=null;
        ClearRevision();
        voiceCanceledRequest=null;
        MuteVoice();
        lastReply=null;
        if (!payload.ContainsKey("expected_generation")) ShowTranscript(null);
        Find<Button>("VoiceRead").IsEnabled=false;
        Find<Button>("VoiceDuplex").IsEnabled=false;
        busy=true;
        activeRequest=Guid.NewGuid().ToString("N");
        string target = activeRequest;
        approvalId=null;
        approvalRequest=null;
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
            payload["request_id"] = target;
            using (var body=new StringContent(json.Serialize(payload),Encoding.UTF8,"application/json"))
            using (var response=await client.PostAsync(endpoint,body)) {
                if (!response.IsSuccessStatusCode) {
                    var failure=json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                    throw new InvalidOperationException(Convert.ToString(failure["error"]));
                }
                var data=json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (activeRequest != target || !Object.Equals(data["request_id"], target))
                    throw new InvalidOperationException("Task ID mismatch.");
                object pending, token;
                bool needsApproval = data.TryGetValue("pending_confirmation",out pending) && Object.Equals(pending,true);
                bool canceledPreview = needsApproval && voiceCanceledRequest == target;
                approvalId = needsApproval && !canceledPreview && data.TryGetValue("approval_id",out token) ? token as string : null;
                approvalRequest = approvalId != null ? target : null;
                approvalGeneration = Convert.ToInt64(data["generation"]);
                lastReply=canceledPreview ? "Preview canceled." : (string)data["response"];
                Find<Button>("VoiceRead").IsEnabled=!voiceCapture && !voiceSpeech;
                Find<Button>("VoiceDuplex").IsEnabled=!voiceCapture && !voiceSpeech;
                object count;
                int recordCount = data.TryGetValue("record_count", out count) ? Convert.ToInt32(count) : 0;
                Bubble(lastReply,false,approvalId != null,recordCount);
                status.Text=Object.Equals(data["task_state"],"stopped") ? "Stopped" :
                    (approvalId != null ? "Approval required" :
                    (Object.Equals(data["task_state"],"failed") ? "Request failed" : "Ready"));
            }
        } catch (Exception ex) {
            Bubble("Request failed.\n"+ex.Message,false,false);
            status.Text="Request failed";
        } finally {
            dot.BeginAnimation(UIElement.OpacityProperty,null);
            activeRequest=null;
            busy=false;
            Find<Button>("StopTask").IsEnabled=true;
            Find<Button>("PauseTask").Visibility=Visibility.Collapsed;
            Find<Button>("Send").Visibility=Visibility.Visible;
            Find<TextBlock>("Hint").Text="Press Enter to send a request.";
            foreach (string name in buttons) Find<Button>(name).IsEnabled=!voiceCapture;
            UpdateDialogueControls();
            if (approval != null) approval.IsEnabled=!voiceCapture;
            Find<TextBox>("Input").Focus();
            await RefreshModelStatus();
        }
    }

    sealed class LocalAccessHandler : DelegatingHandler {
        public LocalAccessHandler() : base(new HttpClientHandler {
            AllowAutoRedirect=false, UseProxy=false
        }) { }
        static string Proof(string token, string role, string nonce) {
            using (var hmac = new HMACSHA256(Encoding.ASCII.GetBytes(token)))
                return BitConverter.ToString(hmac.ComputeHash(Encoding.ASCII.GetBytes(
                    role + ":" + nonce))).Replace("-", "").ToLowerInvariant();
        }
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,
                                                                     CancellationToken cancellation) {
            Uri address = request.RequestUri;
            if (address.Scheme != "http" || address.Host != "127.0.0.1" ||
                !String.IsNullOrEmpty(address.UserInfo))
                throw new InvalidOperationException("The API requires the IPv4 loopback address.");
            string directory = Environment.GetEnvironmentVariable("EMBEROS_RUNTIME_DIR");
            if (String.IsNullOrEmpty(directory))
                directory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                         "EmberOS", "runtime");
            string path = Path.Combine(directory, "api-" + address.Port + ".token");
            byte[] encrypted;
            using (var input = File.OpenRead(path)) {
                if (input.Length > 4096) throw new InvalidDataException("Invalid local API credential.");
                using (var buffer = new MemoryStream()) {
                    input.CopyTo(buffer);
                    encrypted = buffer.ToArray();
                }
            }
            string token = Encoding.ASCII.GetString(ProtectedData.Unprotect(
                encrypted, null, DataProtectionScope.CurrentUser));
            if (!System.Text.RegularExpressions.Regex.IsMatch(token, "^[a-f0-9]{64}$"))
                throw new InvalidDataException("Invalid local API credential.");
            byte[] random = new byte[32];
            using (var rng = new RNGCryptoServiceProvider()) rng.GetBytes(random);
            string nonce = BitConverter.ToString(random).Replace("-", "").ToLowerInvariant();
            using (var challenge = new HttpRequestMessage(HttpMethod.Get, new Uri(address, "/health"))) {
                challenge.Headers.Add("X-Ember-Nonce", nonce);
                challenge.Headers.Add("X-Ember-Proof", Proof(token, "client", nonce));
                using (var timer = CancellationTokenSource.CreateLinkedTokenSource(cancellation)) {
                    timer.CancelAfter(2000);
                    using (var response = await base.SendAsync(challenge, timer.Token).ConfigureAwait(false)) {
                        IEnumerable<string> proofs;
                        if (!response.IsSuccessStatusCode ||
                            !response.Headers.TryGetValues("X-Ember-Proof", out proofs) ||
                            proofs.SingleOrDefault() != Proof(token, "server", nonce))
                            throw new InvalidOperationException("The local listener did not prove its identity.");
                        await response.Content.ReadAsByteArrayAsync().ConfigureAwait(false);
                    }
                }
            }
            request.Headers.ExpectContinue = false;
            request.Headers.Authorization = new System.Net.Http.Headers.AuthenticationHeaderValue("Bearer", token);
            return await base.SendAsync(request, cancellation).ConfigureAwait(false);
        }
    }

    [STAThread]
    public static void Main(string[] args) {
        try {
            var config=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(File.ReadAllText("config/default.json"));
            object port;
            int apiPort = args.Length == 1 ? Int32.Parse(args[0]) :
                (config.TryGetValue("agent_api_port",out port) ? Convert.ToInt32(port) : 8766);
            var address=new UriBuilder("http","127.0.0.1",apiPort);
            using (var client=new HttpClient(new LocalAccessHandler())) {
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
