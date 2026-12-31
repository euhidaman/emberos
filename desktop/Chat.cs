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
    long? activeGeneration;
    bool outcomeUnknown;
    string approvalId;
    string approvalRequest;
    long approvalGeneration;
    bool paused;
    readonly CompactControl compact;
    readonly CancellationTokenSource eventsClosed = new CancellationTokenSource();
    Dictionary<string,object> taskState = new Dictionary<string,object>();
    string eventEpoch, finishedRequest, pendingControl, controlId, controlTarget;
    long eventSequence = -1, latestGeneration;
    Window historyWindow, scopeWindow;
    MemoryPanel memoryPanel;
    bool scopePending;
    bool serviceBusy, serviceConnected, compactCollapsed, conversationPending, historyPending, previewPending;
    bool voiceMicrophoneOpen, voiceMuting;
    string dialogueId;
    Button revisionButton;
    Dictionary<string,object> revisionOffer;
    System.Diagnostics.Process voiceProcess, retiringVoice;
    string voiceReleaseMessage;
    long voiceGeneration;
    long queryRevision;
    bool voiceCapture, voiceSpeech, voiceReleaseFailed;
    string lastReply;
    string voiceCanceledRequest;
    string voiceTaskAtStart;
    long voiceQueryAtStart;
    string pendingVoiceCommand;
    bool voiceWriteActive, compactVoiceTurn;
    Dictionary<string,object> compactVoiceDraft, mainVoiceDraft;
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
        if (!CompactControl.TransparencyAllowed()) return;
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
    EmberChat(Window window, HttpClient client, bool compactOnly) {
        this.window = window;
        this.client = client;
        compact = new CompactControl(Load<Window>("Compact.xaml"),window,
            async () => await PauseTask(), async () => await StopCurrentTask(), MuteVoice, ExpandTask, SubmitCompact,
            () => { if (CanTalkCompact()) VoiceCommand("listen", fromCompact:true); },
            () => { if (CanReadCompact()) VoiceCommand("speak", lastReply, true); },
            () => compactVoiceDraft = null);
        compact.BindKeys(EscapeKey);
        window.SourceInitialized += (s,e) => TryBackdrop();
        Find<Button>("Minimize").Click += (s,e) => SystemCommands.MinimizeWindow(window);
        Find<Button>("Maximize").Click += (s,e) => {
            if (window.WindowState == WindowState.Maximized) SystemCommands.RestoreWindow(window);
            else SystemCommands.MaximizeWindow(window);
        };
        window.StateChanged += (s,e) => {
            Find<Button>("Maximize").Content = window.WindowState == WindowState.Maximized ? "❐" : "□";
            if (window.WindowState == WindowState.Minimized) {
                compactCollapsed = false;
                RenderCompact(showIdle:true);
            }
        };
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
        window.Closing += (s,e) => {
            if (busy || (serviceBusy && serviceConnected)) {
                e.Cancel = true;
                compactCollapsed = false;
                SystemCommands.MinimizeWindow(window);
                RenderCompact();
            }
        };
        window.Closed += (s,e) => {
            eventsClosed.Cancel();
            compact.Close();
            CloseVoice();
        };
        Find<Button>("StopTask").Click += async (s,e) => await StopCurrentTask();
        Find<Button>("PauseTask").Click += async (s,e) => await PauseTask();
        Find<Button>("OpenCompact").Click += (s,e) => OpenCompact();
        Find<Button>("OpenHistory").Click += async (s,e) => await ShowHistory();
        Find<Button>("OpenSuggestions").Click += async (s,e) => await ShowMemory(true);
        Find<Button>("ShareWindow").Click += async (s,e) => await ShareWindow();
        Find<Button>("RevokeScope").Click += async (s,e) => await RevokeScope();
        Find<Button>("ReviewDesktopActions").Click += async (s,e) => await ReviewDesktopActions();
        Find<Button>("ReviewPreview").Click += async (s,e) => await FetchPreview();
        Find<Button>("NewConversation").Click += async (s,e) => await NewConversation();
        window.PreviewKeyDown += EscapeKey;
        window.PreviewKeyDown += (s,e) => {
            if (e.Key == Key.F6) { e.Handled = true; OpenCompact(); }
        };
        Find<Button>("Send").Click += async (s,e) => await SendInput();
        Find<TextBox>("Input").TextChanged += (s,e) => {
            if (String.IsNullOrWhiteSpace(Find<TextBox>("Input").Text)) mainVoiceDraft = null;
        };
        Find<TextBox>("Input").KeyDown += async (s,e) => {
            if (e.Key == Key.Enter) { e.Handled = true; await SendInput(); }
        };
        Find<Button>("Memory").Click += async (s,e) => await Operation("Memory status", "ram_status", new Dictionary<string,object>());
        Find<Button>("Undo").Click += async (s,e) => await SendRequest("Undo", "control", new Dictionary<string,object>{{"action","rollback"}});
        Find<Button>("ChooseFile").Click += (s,e) => {
            var input = Find<TextBox>("Input");
            string draft = input.Text;
            int startIndex = input.SelectionStart;
            int endIndex = startIndex + input.SelectionLength;
            var dialog = new Microsoft.Win32.OpenFileDialog {
                Title = "Which file do you mean?", CheckFileExists = true
            };
            if (dialog.ShowDialog(window) != true) return;
            if (input.Text != draft) {
                MessageBox.Show(window, "Your draft changed. Choose the file again.", "Choose file");
                return;
            }
            bool leftSpace = startIndex > 0 && !Char.IsWhiteSpace(draft[startIndex - 1]);
            bool rightSpace = endIndex == draft.Length ||
                (!Char.IsWhiteSpace(draft[endIndex]) && ".,?!:;)".IndexOf(draft[endIndex]) < 0);
            string reference = (leftSpace ? " " : "") + "\"" + dialog.FileName + "\"" + (rightSpace ? " " : "");
            input.Select(startIndex, endIndex - startIndex);
            input.SelectedText = reference;
            input.Select(startIndex + reference.Length, 0);
            input.Focus();
        };
        Find<Button>("Organize").Click += async (s,e) => {
            string path = PickFolder();
            if (path != null) await Operation("Organize " + path, "organize_folder", new Dictionary<string,object>{{"folder",path},{"preview_only",false}});
        };
        EventHandler start = async (s,e) => {
            if (!compactOnly) Find<TextBox>("Input").Focus();
            UpdateDialogueControls();
            RenderCompact(showIdle:true);
            await RefreshModelStatus();
            await WatchTasks();
        };
        if (compactOnly) {
            window.ShowActivated = false;
            window.WindowState = WindowState.Minimized;
            window.SourceInitialized += (s,e) => window.Dispatcher.BeginInvoke(new Action(() => start(s,e)));
        } else window.ContentRendered += start;
    }

    async void EscapeKey(object sender, KeyEventArgs e) {
        if (e.Key != Key.Escape || e.IsRepeat) return;
        e.Handled = true;
        if (escape.IsRunning && escape.ElapsedMilliseconds <= 650) {
            escape.Reset();
            await StopCurrentTask();
        } else escape.Restart();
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
        string text = input.Text;
        string message = text.Trim();
        if (!serviceConnected || voiceCapture || dialogueId != null || conversationPending
                || ((busy || serviceBusy) && !paused) || message.Length == 0) return;
        var draft = mainVoiceDraft;
        if (draft != null) {
            if (!await SubmitVoiceDraft(message,draft)) return;
            if (input.Text == text) input.Clear();
        } else {
            input.Clear();
            if (busy || serviceBusy) await SendDialogue(message);
            else await SendText(message);
        }
    }
    bool CanSendCompact() {
        return serviceConnected && (!(busy || serviceBusy) || paused) && !voiceCapture && dialogueId == null
            && !conversationPending && !scopePending && !previewPending && pendingControl == null
            && approvalId == null && !Flag(taskState,"has_preview");
    }
    bool CanTalkCompact() {
        return serviceConnected && !voiceCapture && !voiceSpeech && !conversationPending &&
            !scopePending && !previewPending && pendingControl == null && dialogueId == null;
    }
    bool CanReadCompact() {
        return !voiceCapture && !voiceSpeech && lastReply != null;
    }
    async Task<bool> SubmitCompact(string message) {
        if (!CanSendCompact() || String.IsNullOrWhiteSpace(message)) return false;
        if (compactVoiceDraft != null) return await SubmitVoiceDraft(message,compactVoiceDraft);
        if (busy || serviceBusy) return await SendDialogue(message);
        return await SendText(message);
    }
    async Task<bool> SubmitVoiceDraft(string message, Dictionary<string,object> draft) {
        bool held = Field(draft,"pause_generation") != null;
        if (!Object.Equals(draft["service_epoch"], eventEpoch) ||
                Convert.ToInt64(draft["observed_generation"]) != latestGeneration ||
                held != (busy || serviceBusy) || (held && !paused)) {
            Find<TextBlock>("VoiceStatus").Text = "The task changed. Copy the draft, then clear the request box.";
            RenderCompact();
            return false;
        }
        if (held) {
            return await SendDialogue(message,draft);
        }
        if (approvalId != null || Flag(taskState,"has_preview")) return false;
        return await SendText(message, Convert.ToInt64(draft["observed_generation"]), true,
                              (string)draft["service_epoch"]);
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
        var color = BrushFor("WorkspaceText");
        var panel = new StackPanel();
        panel.Children.Add(new TextBlock { Text=user ? "You" : "EmberOS", Foreground=color,
            FontWeight=FontWeights.SemiBold, Margin=new Thickness(0,0,0,6) });
        if (!user && pending && message.StartsWith("Organization preview (", StringComparison.Ordinal)) {
            foreach (var line in message.Split('\n')) {
                string row = line.Trim();
                int arrow = row.IndexOf(" → ",StringComparison.Ordinal);
                if (arrow < 0) { panel.Children.Add(Copyable(row,color,false)); continue; }
                var item = new DockPanel { Margin=new Thickness(0,5,0,5) };
                item.Children.Add(new TextBlock { Text=FileIcon(row.Substring(0,arrow)), Foreground=BrushFor("Cobalt"),
                    Margin=new Thickness(0,1,10,0), FontSize=18 });
                item.Children.Add(Copyable(row,color,true));
                panel.Children.Add(item);
            }
        } else { panel.Children.Add(Copyable(message,color,false)); }
        if (pending) {
            approval = new StackPanel { Orientation=Orientation.Horizontal, Margin=new Thickness(0,10,0,0),
                IsEnabled=!voiceCapture };
            var yes = new Button { Content="Confirm", Style=(Style)window.FindResource("Primary") };
            var no = new Button { Content="Cancel", Style=(Style)window.FindResource("WorkspaceButton") };
            string preview = approvalId;
            yes.Click += async (s,e) => { if (approvalId == preview) await Review("approve"); };
            no.Click += async (s,e) => { if (approvalId == preview) await Review("cancel"); };
            approval.Children.Add(yes); approval.Children.Add(no);
            if (recordCount > 1) {
                var records = new ComboBox { ItemsSource=Enumerable.Range(1,recordCount), SelectedIndex=0,
                    MinWidth=56, Margin=new Thickness(8,0,4,0) };
                System.Windows.Automation.AutomationProperties.SetName(records, "Recovery record number");
                var select = new Button { Content="Select record", Style=(Style)window.FindResource("WorkspaceButton") };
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
            BorderBrush=BrushFor("WorkspaceOutline"), BorderThickness=new Thickness(user ? 0 : 1),
            Background=BrushFor(user ? "WorkspaceControl" : "WorkspaceSurface") };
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
        voiceMuting = mode == "muting";
        if (!voiceMuting) voiceMicrophoneOpen = microphoneOpen;
        var talk = Find<Button>("VoiceTalk");
        talk.Content = mode == "muting" ? "Mute requested" :
            (microphoneOpen ? "Mute microphone" : (voiceCapture ? "Cancel voice request" : "Talk"));
        talk.IsEnabled = mode != "muting";
        System.Windows.Automation.AutomationProperties.SetName(talk,
            voiceCapture ? (string)talk.Content : "Push to talk");
        UpdateDialogueControls();
        Find<Button>("VoiceListen").IsEnabled = mode == "idle";
        Find<Button>("VoiceRead").Content = voiceSpeech ? "Silence" : "Read reply";
        Find<Button>("VoiceRead").IsEnabled = voiceSpeech || (mode == "idle" && lastReply != null);
        Find<Button>("VoiceDuplex").IsEnabled = mode == "idle" && lastReply != null;
        Find<TextBlock>("VoiceStatus").Text = message;
        RenderCompact();
    }
    void UpdateDialogueControls() {
        bool occupied = busy || serviceBusy;
        var view = Map(taskState,"display");
        compact.SetSendAvailable(CanSendCompact(),serviceConnected);
        UpdateCompactVoice();
        var send = Find<Button>("Send");
        send.Visibility = (!occupied || paused) ? Visibility.Visible : Visibility.Collapsed;
        send.IsEnabled = serviceConnected && !voiceCapture && !conversationPending && dialogueId == null && (!occupied || paused);
        var pause = Find<Button>("PauseTask");
        bool canResume = Flag(view,"can_resume");
        pause.Content = canResume ? "Resume" : "Pause";
        pause.IsEnabled = serviceBusy && serviceConnected && pendingControl == null &&
            (Flag(view,"can_pause") || (canResume && dialogueId == null && !voiceCapture));
        Find<Button>("StopTask").IsEnabled = CanStopTask();
        Find<Button>("NewConversation").IsEnabled = serviceConnected && !occupied && !voiceCapture && !conversationPending;
        Find<Button>("ShareWindow").IsEnabled = serviceConnected && !occupied && !voiceCapture &&
            !conversationPending && !scopePending;
        Find<Button>("RevokeScope").IsEnabled = serviceConnected;
        Find<Button>("ReviewDesktopActions").IsEnabled = serviceConnected && !occupied
            && !voiceCapture && !conversationPending && !scopePending;
        Find<Button>("ReviewPreview").IsEnabled = serviceConnected && !occupied && !voiceCapture
            && !previewPending && approvalId == null && pendingControl == null && Flag(taskState,"has_preview");
        foreach (string name in new[]{"Memory","Organize","Undo"})
            Find<Button>(name).IsEnabled = serviceConnected && !occupied && !voiceCapture && !conversationPending;
        if (approval != null)
            approval.IsEnabled = serviceConnected && !occupied && !voiceCapture && !conversationPending && pendingControl == null;
        Find<Button>("VoiceRead").IsEnabled = voiceSpeech || (!voiceCapture && lastReply != null);
        Find<Button>("VoiceDuplex").IsEnabled = !voiceSpeech && !voiceCapture && lastReply != null;
        if (revisionButton != null)
            revisionButton.IsEnabled = !occupied && !voiceCapture && !conversationPending
                && dialogueId == null && revisionOffer != null;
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
    async Task<bool> SendDialogue(string message, Dictionary<string,object> voiceEvent=null) {
        if (dialogueId != null || voiceCapture) {
            Find<TextBlock>("VoiceStatus").Text = "A dialogue is active. The task remains paused.";
            return false;
        }
        if (voiceSpeech) MuteVoice();
        string ident = Guid.NewGuid().ToString("N");
        dialogueId = ident;
        long revision = queryRevision, voice = voiceGeneration;
        string target = voiceEvent == null ? (activeRequest ?? Field(taskState,"request_id") as string)
            : voiceEvent["request_id"] as string;
        string epoch = voiceEvent == null ? eventEpoch : (string)voiceEvent["service_epoch"];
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
            if (epoch != null && !Object.Equals(task["service_epoch"],epoch))
                throw new InvalidOperationException("The service changed.");
            if (voiceEvent != null && (generation != Convert.ToInt64(voiceEvent["task_generation"])
                    || pause != Convert.ToInt64(voiceEvent["pause_generation"])))
                throw new InvalidOperationException("The voice pause expired.");
            if (dialogueId != ident || revision != queryRevision ||
                    (voiceEvent != null && voice != voiceGeneration)) return false;
            var payload = new { input=message, request_id=target, generation=generation,
                pause_generation=pause, dialogue_id=ident, voice=voiceEvent != null,
                service_epoch=task["service_epoch"] };
            using (var body = new StringContent(json.Serialize(payload), Encoding.UTF8, "application/json"))
            using (var response = await client.PostAsync("dialogue",body)) {
                var data = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (dialogueId != ident || revision != queryRevision ||
                        (voiceEvent != null && voice != voiceGeneration)) return false;
                if (!response.IsSuccessStatusCode)
                    throw new InvalidOperationException(Convert.ToString(data["error"]));
                var current = await TaskStatus();
                if (dialogueId != ident || revision != queryRevision ||
                        (voiceEvent != null && voice != voiceGeneration)) return false;
                if (!Object.Equals(data["dialogue_id"],ident) || !Object.Equals(data["request_id"],target)
                        || Convert.ToInt64(data["generation"]) != generation
                        || Convert.ToInt64(data["pause_generation"]) != pause + 1
                        || !Object.Equals(data["service_epoch"],current["service_epoch"])
                        || !Flag(current,"busy") || !Object.Equals(current["task_state"],"paused")
                        || !Object.Equals(current["request_id"],target)
                        || Convert.ToInt64(current["generation"]) != generation
                        || Convert.ToInt64(current["pause_generation"]) != pause + 1
                        || Convert.ToInt64(Field(taskState,"generation") ?? 0) > generation
                        || (Object.Equals(Field(taskState,"request_id"),target)
                            && Convert.ToInt64(Field(taskState,"pause_generation") ?? 0) > pause+1)
                        || (!Flag(taskState,"busy") && Object.Equals(Field(taskState,"generation"),data["generation"])))
                    throw new InvalidOperationException("The dialogue identity changed.");
                lastReply = Convert.ToString(data["response"]);
                Find<Button>("VoiceRead").IsEnabled = !voiceCapture && !voiceSpeech;
                Find<Button>("VoiceDuplex").IsEnabled = !voiceCapture && !voiceSpeech;
                Bubble(lastReply,false,false);
                if (data.ContainsKey("revision_id")) OfferRevision(data);
                return true;
            }
        } catch (Exception ex) {
            if (dialogueId == ident && revision == queryRevision) {
                lastReply = null;
                Bubble(ex.Message,false,false);
                Find<TextBlock>("VoiceStatus").Text = "The dialogue failed. Open Details to check the task.";
            }
        } finally {
            if (dialogueId == ident) {
                dialogueId = null;
                UpdateDialogueControls();
            }
        }
        return false;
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
            SetVoiceState(mode, Object.Equals(data["event"], "result") && Field(data,"draft") != null
                ? "Voice capture complete. Check task state." : (string)data["message"],
                data.TryGetValue("microphone_open", out mic) && Object.Equals(mic, true));
            if (Object.Equals(data["event"], "speech_onset")) {
                lastReply = null;
                dialogueId = null;
                ClearRevision();
                UpdateDialogueControls();
                RenderCompact(speechOnset:true);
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
                if (!Object.Equals(current["service_epoch"],data["service_epoch"])
                    || Convert.ToInt64(current["generation"]) != Convert.ToInt64(data["observed_generation"]))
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
                if (!String.IsNullOrWhiteSpace(draft)) {
                    if (held) paused = busy || serviceBusy;
                    if (compactVoiceTurn && compact.IsVisible) {
                        compact.ReviewDraft(draft);
                        compactVoiceDraft = data;
                    } else {
                        var input = Find<TextBox>("Input");
                        input.Text = String.IsNullOrWhiteSpace(input.Text) ? draft : input.Text + "\n" + draft;
                        mainVoiceDraft = data;
                    }
                    Find<TextBlock>("VoiceStatus").Text = "Review the voice draft before you select Send.";
                    UpdateDialogueControls();
                    RenderCompact();
                }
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
            if (retiringVoice == process) {
                retiringVoice = null;
                if (!eventsClosed.IsCancellationRequested) SetVoiceState("idle",voiceReleaseMessage);
            } else if (voiceProcess == process) {
                voiceProcess = null;
                if (!eventsClosed.IsCancellationRequested) SetVoiceState("idle", voiceReleaseFailed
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
    void VoiceCommand(string action, string message=null, bool fromCompact=false) {
        if (voiceMuting || retiringVoice != null) return;
        ShowTranscript(null);
        try {
            if (action != "mute") StartVoice();
            if (voiceProcess == null) return;
            voiceGeneration++;
            compactVoiceTurn = fromCompact;
            voiceTaskAtStart = activeRequest ?? approvalRequest;
            voiceQueryAtStart = queryRevision;
            pendingVoiceCommand = json.Serialize(new {
                action=action, generation=voiceGeneration, request_id=voiceTaskAtStart,
                service_epoch=eventEpoch, task_generation=latestGeneration,
                pause_generation=serviceBusy ? Field(taskState,"pause_generation") : null,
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
            RetireVoice("Voice unavailable. Check the local voice pack.");
        }
    }
    async void CheckMute(System.Diagnostics.Process process, long generation) {
        await Task.Delay(3000);
        if (voiceProcess == process && voiceGeneration == generation && voiceCapture) {
            RetireVoice("Audio process closed. Check task status.");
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
                        RetireVoice("Voice unavailable. Check the local voice pack.");
                    }
                }
            }
        } finally { voiceWriteActive = false; }
    }
    void MuteVoice() {
        if (voiceProcess != null && !voiceMuting && (voiceCapture || voiceSpeech)) VoiceCommand("mute");
    }
    void RetireVoice(string message) {
        if (voiceProcess == null) {
            if (retiringVoice == null) SetVoiceState("idle",message);
            return;
        }
        retiringVoice=voiceProcess;
        voiceReleaseMessage=message;
        SetVoiceState("muting","Audio release requested.");
        CloseVoice();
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
    static object Field(Dictionary<string,object> data, string key) {
        object result;
        return data != null && data.TryGetValue(key,out result) ? result : null;
    }
    static bool Flag(Dictionary<string,object> data, string key) {
        return Object.Equals(Field(data,key),true);
    }
    static Dictionary<string,object> Map(Dictionary<string,object> data, string key) {
        return Field(data,key) as Dictionary<string,object>;
    }

    async Task<Dictionary<string,object>> TaskStatus() {
        using (var timeout = new CancellationTokenSource(2000))
        using (var response = await client.GetAsync("task-status", timeout.Token)) {
            response.EnsureSuccessStatusCode();
            return json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
        }
    }

    async Task WatchTasks() {
        while (!eventsClosed.IsCancellationRequested) {
            try {
                var fields = new { epoch=eventEpoch ?? "", after=eventSequence };
                using (var timeout = CancellationTokenSource.CreateLinkedTokenSource(eventsClosed.Token))
                using (var body = new StringContent(json.Serialize(fields),Encoding.UTF8,"application/json")) {
                    timeout.CancelAfter(13000);
                    using (var response = await client.PostAsync("task-events",body,timeout.Token)) {
                        response.EnsureSuccessStatusCode();
                        var data = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                        if (eventsClosed.IsCancellationRequested) return;
                        string epoch = data["epoch"] as string;
                        long sequence = Convert.ToInt64(data["sequence"]);
                        var task = Map(data,"task");
                        if (String.IsNullOrEmpty(epoch) || sequence < 0 || task == null ||
                                !Object.Equals(Field(task,"service_epoch"),epoch))
                            throw new InvalidDataException("Invalid task event.");
                        ApplyTaskEvent(epoch,sequence,task);
                    }
                }
            } catch (Exception) {
                if (eventsClosed.IsCancellationRequested) return;
                serviceConnected = false;
                Find<TextBlock>("Status").Text = "Service unavailable";
                UpdateDialogueControls();
                RenderCompact();
                try { await Task.Delay(2000,eventsClosed.Token); }
                catch (OperationCanceledException) { return; }
            }
        }
    }

    void ClearSubmission() {
        activeRequest = null;
        activeGeneration = null;
        busy = outcomeUnknown = false;
    }

    void ClearControl() {
        controlId = controlTarget = pendingControl = null;
    }

    void ReconcileSubmission() {
        if (activeRequest == null) return;
        long generation = Convert.ToInt64(Field(taskState,"generation") ?? 0);
        if (serviceBusy && Object.Equals(Field(taskState,"request_id"),activeRequest)) {
            activeGeneration = generation;
            return;
        }
        var last = Map(taskState,"last_task");
        if (Object.Equals(Field(last,"request_id"),activeRequest)) {
            activeGeneration = Convert.ToInt64(last["generation"]);
            if (outcomeUnknown) {
                ClearSubmission();
                return;
            }
        }
        if (activeGeneration.HasValue && generation > activeGeneration.Value)
            ClearSubmission();
    }

    bool CurrentTaskReply(Dictionary<string,object> reply) {
        long generation = Convert.ToInt64(Field(taskState,"generation") ?? 0);
        long replyGeneration = Convert.ToInt64(reply["generation"]);
        return Object.Equals(Field(taskState,"service_epoch"),reply["service_epoch"]) &&
            generation <= replyGeneration &&
            !(generation == replyGeneration && Flag(taskState,"busy") &&
              !Object.Equals(Field(taskState,"request_id"),reply["request_id"]));
    }

    bool CurrentPreviewReply(Dictionary<string,object> reply) {
        return CurrentTaskReply(reply) && Flag(reply,"pending_confirmation") &&
            Field(reply,"approval_id") is string && !Object.Equals(reply["request_id"],voiceCanceledRequest) &&
            !(Convert.ToInt64(Field(taskState,"generation") ?? 0) == Convert.ToInt64(reply["generation"]) &&
              !Flag(taskState,"busy") && !Flag(taskState,"has_preview"));
    }

    bool CanStopTask() {
        if (serviceBusy) return Flag(Map(taskState,"display"),"can_stop");
        return busy || approvalId != null || Flag(taskState,"has_preview");
    }

    void ApplyTaskEvent(string epoch, long sequence, Dictionary<string,object> task) {
        if (epoch == eventEpoch && (sequence < eventSequence
                || Convert.ToInt64(task["generation"]) < latestGeneration)) return;
        if (epoch != eventEpoch) latestGeneration = Convert.ToInt64(task["generation"]);
        if (eventEpoch != null && epoch != eventEpoch) {
            queryRevision++;
            ClearSubmission();
            finishedRequest = voiceCanceledRequest = null;
            dialogueId = lastReply = null;
            ClearControl();
            ClearApproval();
            ClearRevision();
            MuteVoice();
            if (memoryPanel != null) memoryPanel.ClearPrivate();
        }
        if (Flag(task,"busy") && Object.Equals(task["request_id"],finishedRequest)) return;
        var before = taskState;
        if (epoch == eventEpoch && Field(before,"conversation_generation") != null &&
                !Object.Equals(Field(before,"conversation_generation"),task["conversation_generation"])
                && !conversationPending) {
            queryRevision++;
            ClearSubmission();
            finishedRequest = voiceCanceledRequest = null;
            dialogueId = lastReply = null;
            ClearControl();
            ClearApproval();
            ClearRevision();
            MuteVoice();
            ShowTranscript(null);
            var messages = Find<StackPanel>("Messages");
            var welcome = Find<StackPanel>("Welcome");
            messages.Children.Clear();
            messages.Children.Add(welcome);
            welcome.Visibility = Visibility.Visible;
            if (historyWindow != null) historyWindow.Close();
            if (memoryPanel != null) memoryPanel.ClearPrivate();
        }
        eventEpoch = epoch;
        eventSequence = sequence;
        serviceConnected = true;
        taskState = task;
        serviceBusy = Flag(task,"busy");
        ReconcileSubmission();
        if (Object.Equals(task["task_state"],"stopping") ||
                (Flag(before,"busy") && !serviceBusy && Object.Equals(Field(Map(task,"last_task"),"task_state"),"stopped")))
            MuteVoice();
        if (task["request_id"] != null && !Object.Equals(Field(before,"request_id"),task["request_id"]))
            compactCollapsed = false;
        long generation = Convert.ToInt64(task["generation"]);
        latestGeneration = Math.Max(latestGeneration,generation);
        if (approvalRequest != null && (generation > approvalGeneration ||
                (generation == approvalGeneration && !serviceBusy && !Flag(task,"has_preview"))))
            ClearApproval();
        if (controlTarget != null && controlTarget != CurrentControlTarget()) ClearControl();
        if (revisionOffer != null && generation > Convert.ToInt64(revisionOffer["task_generation"]))
            ClearRevision();
        if (dialogueId != null && ((!Object.Equals(task["task_state"],"paused")
                && !Object.Equals(task["task_state"],"pausing"))
                || !Object.Equals(task["request_id"],Field(before,"request_id")))) {
            dialogueId = lastReply = null;
        }
        paused = serviceBusy && Object.Equals(task["task_state"],"paused");
        if (serviceBusy || !busy)
            Find<TextBlock>("Status").Text = Convert.ToString(Field(Map(task,"display"),"title"));
        else if (outcomeUnknown)
            Find<TextBlock>("Status").Text = "Request outcome unknown";
        UpdateDialogueControls();
        RenderCompact();
        if (!Object.Equals(Field(before,"busy"),task["busy"]) ||
                !Object.Equals(Field(before,"generation"),task["generation"]))
            RefreshModelStatus();
    }

    void UpdateCompactVoice() {
        string mic = voiceMuting ? "Mute requested" : voiceMicrophoneOpen ? "Mic on" :
            voiceSpeech ? "Speech output" : "Mic muted";
        compact.SetVoice(mic,Find<TextBlock>("VoiceStatus").Text,voiceCapture || voiceSpeech,
            !voiceMuting && (voiceCapture || voiceSpeech),CanTalkCompact(),CanReadCompact());
    }

    void RenderCompact(Dictionary<string,object> result=null,string terminalId=null,
                       bool keyboard=false,bool speechOnset=false,bool showIdle=false) {
        var view = Map(taskState,"display");
        bool active = busy || serviceBusy;
        bool review = approvalId != null || Flag(taskState,"has_preview");
        bool canPause = Flag(view,"can_pause"), canResume = Flag(view,"can_resume");
        bool canStop = CanStopTask();
        string title = Convert.ToString(Field(view,"title") ?? Find<TextBlock>("Status").Text);
        string actionTitle = Convert.ToString(Field(view,"action") ?? "Local request");
        var progress = Map(taskState,"progress");
        if (!active) canPause=canResume=false;
        if (busy && !serviceBusy) {
            title = outcomeUnknown ? "Request outcome unknown" : "Submit request";
            actionTitle = "Local request";
            progress = null;
            canPause = canResume = false;
        }
        if (!serviceConnected) {
            title = "Service unavailable";
            canPause = canResume = false;
        }
        if (speechOnset && active && title != "Paused" && title != "Stop in progress") title = "Speech detected";
        if (pendingControl == "interrupt") title = "Stop requested";
        else if (pendingControl == "pause") title = "Pause requested";
        else if (pendingControl == "resume") title = "Resume requested";
        if (active || review) terminalId = null;
        if (result != null && !active) {
            review = approvalId != null;
            title = Find<TextBlock>("Status").Text;
            actionTitle = Convert.ToString(Field(result,"action_title") ?? "Local request");
            progress = Map(result,"progress");
            canPause = canResume = false;
            canStop = review;
        } else if (!active && !review) {
            var previous = Map(taskState,"last_task");
            if (previous != null) {
                terminalId = Field(previous,"request_id") as string;
                progress = Map(previous,"progress");
            }
        }
        int total=0, verified=0, reported=0, exceptions=0;
        string unit = Field(progress,"unit") as string;
        if (progress != null && new[]{"files","steps","records"}.Contains(unit)) {
            int t,r,v,errors;
            if (Int32.TryParse(Convert.ToString(Field(progress,"total")),out t)
                && Int32.TryParse(Convert.ToString(Field(progress,"reported")),out r)
                && Int32.TryParse(Convert.ToString(Field(progress,"verified")),out v)
                && Int32.TryParse(Convert.ToString(Field(progress,"exceptions")),out errors)
                && t > 0 && v >= 0 && errors >= 0 && (long)v+errors <= r && r <= t) {
                total=t; verified=v; reported=r; exceptions=errors;
            }
        }
        var progressLabel = Find<TextBlock>("ProgressStatus");
        progressLabel.Visibility = total > 0 ? Visibility.Visible : Visibility.Collapsed;
        progressLabel.Text = total > 0 ? verified + "/" + total + " " + unit + " verified" +
            (reported > verified ? " · " + reported + " reported" : "") +
            (exceptions > 0 ? " · " + exceptions + " exceptions" : "") : "";
        compact.SetSendAvailable(CanSendCompact(),serviceConnected);
        UpdateCompactVoice();
        compact.Present(actionTitle,title,
            canPause && pendingControl == null,
            canResume && pendingControl == null && !voiceCapture && dialogueId == null,
            canStop,active,review,terminalId,total,verified,unit,compactCollapsed,keyboard,showIdle);
    }

    void OpenCompact() {
        compactCollapsed = false;
        RenderCompact(keyboard:true);
    }

    void ExpandTask() {
        compactCollapsed = true;
        compact.Hide();
        if (window.WindowState == WindowState.Minimized) SystemCommands.RestoreWindow(window);
        window.Activate();
        Find<TextBox>("Input").Focus();
        if (Flag(taskState,"has_preview") && approvalId == null) FetchPreview();
    }

    async Task FetchPreview() {
        if (!serviceConnected || previewPending || busy || serviceBusy || approvalId != null
                || pendingControl != null || !Flag(taskState,"has_preview")) return;
        var last = Map(taskState,"last_task");
        long revision = queryRevision;
        previewPending = true;
        UpdateDialogueControls();
        try {
            using (var timeout = new CancellationTokenSource(3000))
            using (var response = await client.GetAsync("preview",timeout.Token)) {
                response.EnsureSuccessStatusCode();
                var data = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (revision != queryRevision || busy || serviceBusy || pendingControl != null ||
                    !serviceConnected || !Flag(taskState,"has_preview") || approvalId != null ||
                    !Object.Equals(Field(data,"service_epoch"),eventEpoch) ||
                    Object.Equals(voiceCanceledRequest,data["request_id"]) ||
                    !Object.Equals(Field(last,"request_id"),data["request_id"]) ||
                    Convert.ToInt64(taskState["generation"]) != Convert.ToInt64(data["generation"]))
                    throw new InvalidOperationException("The preview changed.");
                approvalId = data["approval_id"] as string;
                if (String.IsNullOrEmpty(approvalId)) throw new InvalidDataException("Preview unavailable.");
                approvalRequest = data["request_id"] as string;
                approvalGeneration = Convert.ToInt64(data["generation"]);
                Bubble((string)data["response"],false,true,Convert.ToInt32(Field(data,"record_count") ?? 0));
            }
        } catch (Exception) {
            Find<TextBlock>("Hint").Text = "The preview changed or is unavailable.";
        } finally {
            previewPending = false;
            UpdateDialogueControls();
        }
    }

    async Task StopCurrentTask() {
        dialogueId = lastReply = null;
        MuteVoice();
        await ControlTask("interrupt");
    }

    async Task PauseTask() {
        string action = Flag(Map(taskState,"display"),"can_resume") ? "resume" : "pause";
        if (action == "resume" && (voiceCapture || dialogueId != null)) return;
        dialogueId = lastReply = null;
        ClearRevision();
        MuteVoice();
        await ControlTask(action);
    }

    string CurrentControlTarget() {
        if (serviceBusy) return Field(taskState,"request_id") as string;
        return activeRequest ?? approvalRequest ??
            (Flag(taskState,"has_preview") ? Field(Map(taskState,"last_task"),"request_id") as string : null);
    }

    void SettleCanceledSubmission(string target, string message, bool beforeStart=false) {
        if (activeRequest != target) return;
        ClearSubmission();
        finishedRequest = target;
        if (Object.Equals(Field(taskState,"request_id"),target)) {
            serviceBusy = paused = false;
        }
        if (!serviceBusy) {
            lastReply = null;
            Find<TextBlock>("Status").Text = beforeStart ? "Stopped before start" : message;
        }
        UpdateDialogueControls();
        if (beforeStart && !serviceBusy && !Flag(taskState,"has_preview"))
            RenderCompact(new Dictionary<string,object>(),target);
        else RenderCompact();
    }

    async Task ControlTask(string action) {
        var observed = serviceBusy ? taskState : Map(taskState,"last_task");
        string target = CurrentControlTarget();
        if (target == null || eventEpoch == null) {
            Find<TextBlock>("Hint").Text = "No active task or preview.";
            return;
        }
        long? generation = serviceBusy ? (long?)Convert.ToInt64(observed["generation"]) :
            target == activeRequest ? activeGeneration :
            target == approvalRequest ? approvalGeneration : Convert.ToInt64(observed["generation"]);
        string epoch = eventEpoch;
        bool unregistered = action == "interrupt" && target == activeRequest && !generation.HasValue;
        object pause = action == "interrupt" ? null : Field(observed,"pause_generation");
        long revision = queryRevision;
        string ident = Guid.NewGuid().ToString("N");
        controlId = ident;
        controlTarget = target;
        pendingControl = action;
        UpdateDialogueControls();
        RenderCompact();
        try {
            if (unregistered) {
                using (var timeout = new CancellationTokenSource(3000))
                using (var body = new StringContent(json.Serialize(new { request_id=target, service_epoch=epoch }),Encoding.UTF8,"application/json"))
                using (var response = await client.PostAsync("cancel-submission",body,timeout.Token)) {
                    if (response.StatusCode == System.Net.HttpStatusCode.Conflict) {
                        var state = await TaskStatus();
                        if (revision != queryRevision || (controlId != ident && activeRequest != target)) return;
                        if (Object.Equals(state["service_epoch"],epoch) && !Object.Equals(state["request_id"],target)) {
                            SettleCanceledSubmission(target,"The submission is no longer current.");
                            return;
                        }
                    }
                    response.EnsureSuccessStatusCode();
                    var canceled = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                    if (revision != queryRevision || (controlId != ident && activeRequest != target)) return;
                    if (!Object.Equals(canceled["request_id"],target)
                            || !Object.Equals(canceled["service_epoch"],epoch))
                        throw new InvalidOperationException("Submission identity changed.");
                    if (Object.Equals(canceled["state"],"discarded")) {
                        voiceCanceledRequest = target;
                        if (approvalRequest == target) ClearApproval();
                    }
                    string message = (string)canceled["status"];
                    if (new[]{"canceled","discarded","ended"}.Contains(canceled["state"] as string))
                        SettleCanceledSubmission(target,message,Object.Equals(canceled["state"],"canceled"));
                    if (controlId == ident) Find<TextBlock>("Hint").Text = message;
                    UpdateDialogueControls();
                    RenderCompact();
                }
                return;
            }
            Dictionary<string,object> task, current;
            var deadline = System.Diagnostics.Stopwatch.StartNew();
            bool active;
            while (true) {
                task = await TaskStatus();
                if (revision != queryRevision || controlId != ident) return;
                if (epoch != null && !Object.Equals(task["service_epoch"],epoch))
                    throw new InvalidOperationException("The service changed.");
                active = Flag(task,"busy");
                current = active ? task : Map(task,"last_task");
                if (Object.Equals(Field(current,"request_id"),target)) break;
                if (active || generation.HasValue || deadline.ElapsedMilliseconds >= 3000)
                    throw new InvalidOperationException("No matching task.");
                await Task.Delay(40);
            }
            if (generation.HasValue && Convert.ToInt64(current["generation"]) != generation.Value)
                throw new InvalidOperationException("The task identity changed.");
            string control = action;
            if (!active) {
                if (action != "interrupt" || !Flag(task,"has_preview"))
                    throw new InvalidOperationException("The task ended.");
                control = "discard_preview";
            }
            if (action == "resume" && (pause == null ||
                    Convert.ToInt64(current["pause_generation"]) != Convert.ToInt64(pause)))
                throw new InvalidOperationException("The pause changed.");
            var command = new Dictionary<string,object>{{"action",control},{"request_id",target},
                                                        {"generation",current["generation"]},{"service_epoch",task["service_epoch"]}};
            if (pause != null) command["pause_generation"] = pause;
            using (var timeout = new CancellationTokenSource(3000))
            using (var body = new StringContent(json.Serialize(command),Encoding.UTF8,"application/json"))
            using (var response = await client.PostAsync("control",body,timeout.Token)) {
                response.EnsureSuccessStatusCode();
                var receipt = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (revision != queryRevision || controlId != ident) return;
                if (!Object.Equals(receipt["request_id"],target) ||
                        Convert.ToInt64(receipt["generation"]) != Convert.ToInt64(current["generation"]) ||
                        !Object.Equals(receipt["service_epoch"],epoch))
                    throw new InvalidOperationException("Task control identity changed.");
                if (control == "discard_preview") {
                    voiceCanceledRequest = target;
                    if (approvalRequest == target) ClearApproval();
                }
                Find<TextBlock>("Hint").Text = control == "discard_preview" ? "Preview canceled." :
                    action == "interrupt" ? "Stop requested." : action == "pause" ? "Pause requested." : "Resume requested.";
            }
        } catch (Exception) {
            if (revision == queryRevision && controlId == ident)
                Find<TextBlock>("Hint").Text = "The service did not confirm the control. Check task state.";
        } finally {
            if (controlId == ident) {
                ClearControl();
                UpdateDialogueControls();
                RenderCompact();
            }
        }
    }

    async Task<Dictionary<string,object>> ScopeRequest(Dictionary<string,object> payload) {
        try {
            using (var timeout = new CancellationTokenSource(20000))
            using (var body = new StringContent(json.Serialize(payload),Encoding.UTF8,"application/json"))
            using (var response = await client.PostAsync("desktop-scope",body,timeout.Token)) {
                var data = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (!response.IsSuccessStatusCode) {
                    Find<TextBlock>("Hint").Text = Convert.ToString(Field(data,"error") ?? "Desktop scope unavailable.");
                    return null;
                }
                return data;
            }
        } catch (Exception) {
            Find<TextBlock>("Hint").Text = "Desktop scope unavailable.";
            return null;
        }
    }

    async Task RevokeScope() {
        var data = await ScopeRequest(new Dictionary<string,object>{{"action","revoke"}});
        if (data != null && Object.Equals(Field(data,"status"),"revoked")) {
            if (scopeWindow != null) scopeWindow.Close();
            Find<TextBlock>("Hint").Text = "Desktop scope revoked.";
        }
    }

    async Task ReviewDesktopActions() {
        if (scopePending || busy || serviceBusy || voiceCapture || conversationPending) return;
        scopePending = true;
        UpdateDialogueControls();
        long revision = queryRevision;
        try {
            var data = await ScopeRequest(new Dictionary<string,object>{{"action","actions"}});
            if (data == null || revision != queryRevision || eventsClosed.IsCancellationRequested) return;
            var scope = Map(data,"scope");
            if (scope == null) return;
            if (scopeWindow != null) scopeWindow.Close();
            ExpandTask();
            var picker = scopeWindow = new Window { Title="EmberOS desktop actions", Width=720, Height=520,
                Owner=window, WindowStartupLocation=WindowStartupLocation.CenterOwner,
                Background=BrushFor("Ink"), Foreground=BrushFor("Text") };
            var layout = new DockPanel { Margin=new Thickness(16) };
            var choices = new ListBox { Height=128, Background=BrushFor("Control"), Foreground=BrushFor("Text") };
            System.Windows.Automation.AutomationProperties.SetName(choices,"Desktop action records");
            DockPanel.SetDock(choices,Dock.Top);
            layout.Children.Add(choices);
            var rows = new List<Dictionary<string,object>>();
            foreach (var item in (System.Collections.IEnumerable)scope["records"]) {
                var row = (Dictionary<string,object>)item;
                rows.Add(row);
                choices.Items.Add(row["timestamp"] + " · " + row["state"] + " · " + row["id"]);
            }
            var bottom = new StackPanel { Margin=new Thickness(0,8,0,0) };
            DockPanel.SetDock(bottom,Dock.Bottom);
            layout.Children.Add(bottom);
            var confirm = new CheckBox { Content="I checked the result in the application.",
                Foreground=BrushFor("Text"), Margin=new Thickness(0,8,0,8) };
            bottom.Children.Add(confirm);
            var review = new Button { Content="Record manual review", IsEnabled=false };
            bottom.Children.Add(review);
            var detail = new TextBox { IsReadOnly=true, TextWrapping=TextWrapping.Wrap,
                VerticalScrollBarVisibility=ScrollBarVisibility.Auto, Background=BrushFor("Control"),
                Foreground=BrushFor("Text") };
            layout.Children.Add(detail);
            choices.SelectionChanged += (s,e) => {
                confirm.IsChecked=false;
                var row = choices.SelectedIndex < 0 ? null : rows[choices.SelectedIndex];
                detail.Text=row == null ? "No desktop action selected." : json.Serialize(row);
                review.IsEnabled=row != null && Object.Equals(row["state"],"uncertain");
            };
            review.Click += async (s,e) => {
                if (scopePending || busy || serviceBusy || voiceCapture || conversationPending ||
                        confirm.IsChecked != true || choices.SelectedIndex < 0) return;
                var row = rows[choices.SelectedIndex];
                if (!Object.Equals(row["state"],"uncertain")) return;
                scopePending=true;
                review.IsEnabled=false;
                UpdateDialogueControls();
                bool saved=false;
                try {
                    var result=await ScopeRequest(new Dictionary<string,object>{{"action","review_action"},
                        {"record_id",row["id"]},{"reviewed",true}});
                    saved=result != null && Map(result,"scope") != null;
                    if (saved) {
                        if (scopeWindow == picker) picker.Close();
                        Find<TextBlock>("Hint").Text="Manual desktop action review saved. Share the window again.";
                    }
                } finally {
                    scopePending=false;
                    review.IsEnabled=true;
                    UpdateDialogueControls();
                }
            };
            picker.Content=layout;
            picker.Closed += (s,e) => { if (scopeWindow == picker) scopeWindow=null; };
            picker.PreviewKeyDown += EscapeKey;
            picker.Show();
            if (rows.Count>0) choices.SelectedIndex=0;
            else detail.Text="No desktop action records.";
            choices.Focus();
        } catch (Exception) {
            Find<TextBlock>("Hint").Text="Desktop action history is unavailable.";
        } finally {
            scopePending=false;
            UpdateDialogueControls();
        }
    }

    async Task ShareWindow() {
        if (scopePending || busy || serviceBusy || voiceCapture || conversationPending) return;
        scopePending = true;
        UpdateDialogueControls();
        long revision = queryRevision;
        try {
            var data = await ScopeRequest(new Dictionary<string,object>{{"action","list"}});
            if (data == null || revision != queryRevision || eventsClosed.IsCancellationRequested) return;
            var scope = Map(data,"scope");
            if (scope == null) return;
            if (scopeWindow != null) scopeWindow.Close();
            ExpandTask();
            var picker = scopeWindow = new Window { Title="EmberOS share window", Width=650, Height=430,
                Owner=window, WindowStartupLocation=WindowStartupLocation.CenterOwner,
                Background=BrushFor("Ink"), Foreground=BrushFor("Text") };
            var layout = new DockPanel { Margin=new Thickness(16) };
            var note = new TextBlock { Text="Select a non-private window. Bounds use " + scope["coordinate_space"] + " coordinates.",
                TextWrapping=TextWrapping.Wrap, Margin=new Thickness(0,0,0,12) };
            DockPanel.SetDock(note,Dock.Top);
            layout.Children.Add(note);
            var bottom = new StackPanel();
            DockPanel.SetDock(bottom,Dock.Bottom);
            layout.Children.Add(bottom);
            var choices = new ListBox { Background=BrushFor("Control"),
                Foreground=BrushFor("Text") };
            System.Windows.Automation.AutomationProperties.SetName(choices,"Available window identities");
            var rows = new List<Dictionary<string,object>>();
            foreach (var item in (System.Collections.IEnumerable)scope["windows"]) {
                var row = (Dictionary<string,object>)item;
                var process = Map(row,"process");
                var bounds = ((System.Collections.IEnumerable)row["bounds"]).Cast<object>().Select(v=>Convert.ToString(v));
                rows.Add(row);
                choices.Items.Add(Convert.ToString(process["application"]) + " · PID " + process["pid"]
                    + " · " + row["role"] + " · " + String.Join(", ",bounds)
                    + (Flag(row,"ambiguous") ? " · ambiguous" : ""));
            }
            var confirm = new CheckBox { Content="I confirm this window contains no private data.",
                Foreground=BrushFor("Text"), Margin=new Thickness(0,12,0,8) };
            bottom.Children.Add(confirm);
            var status = new TextBlock { Text=rows.Count == 0 ? "No accessible windows. Check native permissions."
                : "The window list expires after 60 seconds.", TextWrapping=TextWrapping.Wrap };
            bottom.Children.Add(status);
            var buttons = new WrapPanel { Margin=new Thickness(0,10,0,0) };
            bottom.Children.Add(buttons);
            var share = new Button { Content="Share selected window" };
            share.Click += async (s,e) => {
                if (scopePending || busy || serviceBusy || voiceCapture || conversationPending) {
                    status.Text="Wait for the active task.";
                    return;
                }
                if (confirm.IsChecked != true || choices.SelectedIndex < 0 ||
                        Flag(rows[choices.SelectedIndex],"ambiguous")) {
                    status.Text="Select one distinct window and confirm its privacy.";
                    return;
                }
                scopePending=true;
                share.IsEnabled=false;
                UpdateDialogueControls();
                try {
                    var granted=await ScopeRequest(new Dictionary<string,object>{{"action","grant"},
                        {"window_id",rows[choices.SelectedIndex]["window_id"]},{"non_private",true}});
                    if (granted != null && Map(granted,"scope") != null) {
                        Find<TextBlock>("Hint").Text="Window shared for up to 5 minutes.";
                        if (scopeWindow == picker) picker.Close();
                    } else status.Text="Refresh the window list and check native permissions.";
                } finally {
                    scopePending=false;
                    share.IsEnabled=true;
                    UpdateDialogueControls();
                }
            };
            var revoke = new Button { Content="Revoke scope" };
            revoke.Click += async (s,e) => await RevokeScope();
            var close = new Button { Content="Close" };
            close.Click += (s,e) => picker.Close();
            buttons.Children.Add(share);
            buttons.Children.Add(revoke);
            buttons.Children.Add(close);
            layout.Children.Add(choices);
            picker.Content=layout;
            picker.Closed += (s,e) => { if (scopeWindow == picker) scopeWindow=null; };
            picker.PreviewKeyDown += EscapeKey;
            picker.Show();
            choices.Focus();
        } catch (Exception) {
            Find<TextBlock>("Hint").Text="The window list is unavailable.";
        } finally {
            scopePending=false;
            UpdateDialogueControls();
        }
    }

    async Task ShowHistory() {
        if (historyPending) return;
        historyPending = true;
        long revision = queryRevision;
        try {
            using (var timeout = new CancellationTokenSource(3000))
            using (var response = await client.GetAsync("desktop-history",timeout.Token)) {
                response.EnsureSuccessStatusCode();
                var data = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (revision != queryRevision || eventsClosed.IsCancellationRequested) return;
                var content = new StringBuilder();
                foreach (var item in (System.Collections.IEnumerable)data["records"]) {
                    var row = (Dictionary<string,object>)item;
                    content.Append(row.ContainsKey("persistent") ? (Flag(row,"persistent") ? "Saved" : "Session") : "History")
                           .Append(" · ").Append(Field(row,"source") ?? "conversations").Append(" ")
                           .Append(Field(row,"id")).Append(" · ")
                           .Append(row["timestamp"]).Append(" · ").Append(row["role"]).AppendLine()
                           .AppendLine(Convert.ToString(row["content"])).AppendLine();
                }
                if (Convert.ToInt32(data["omitted"]) > 0) content.AppendLine("Some records exceed the display limit.");
                ExpandTask();
                if (historyWindow != null) historyWindow.Close();
                var history = historyWindow = new Window { Title="EmberOS history", Width=720, Height=500, Owner=window,
                    WindowStartupLocation=WindowStartupLocation.CenterOwner };
                var layout = new DockPanel { Margin=new Thickness(12) };
                var actions = new StackPanel { Orientation=Orientation.Horizontal };
                DockPanel.SetDock(actions,Dock.Bottom);
                var undo = new Button { Content="Preview Undo" };
                undo.Click += async (s,e) => {
                    if (busy || serviceBusy || voiceCapture || conversationPending) {
                        Find<TextBlock>("Hint").Text = "Wait for the active task before recovery.";
                        return;
                    }
                    history.Close();
                    await SendRequest("Undo","control",new Dictionary<string,object>{{"action","rollback"}});
                };
                var close = new Button { Content="Close" };
                close.Click += (s,e) => history.Close();
                var memory = new Button { Content="Local memory" };
                memory.Click += async (s,e) => await ShowMemory();
                actions.Children.Add(undo);
                actions.Children.Add(memory);
                actions.Children.Add(close);
                layout.Children.Add(actions);
                layout.Children.Add(new TextBox { Text=content.ToString(), IsReadOnly=true,
                    TextWrapping=TextWrapping.Wrap, VerticalScrollBarVisibility=ScrollBarVisibility.Auto });
                history.Content=layout;
                history.Closed += (s,e) => { if (historyWindow == history) historyWindow=null; };
                history.PreviewKeyDown += EscapeKey;
                history.Show();
            }
        } catch (Exception) {
            if (!eventsClosed.IsCancellationRequested) Find<TextBlock>("Hint").Text="History unavailable.";
        } finally { historyPending=false; }
    }

    async Task ShowMemory(bool suggestions = false) {
        ExpandTask();
        if (memoryPanel != null) {
            memoryPanel.View.Activate();
            if (suggestions) await memoryPanel.ShowSuggestions();
            return;
        }
        var panel = new MemoryPanel(window, client, EscapeKey);
        memoryPanel = panel;
        panel.View.Closed += (s,e) => { if (memoryPanel == panel) memoryPanel = null; };
        await panel.Open(suggestions);
    }

    async Task NewConversation() {
        if (conversationPending || busy || serviceBusy || voiceCapture || !serviceConnected) return;
        long generation = latestGeneration;
        string epoch = eventEpoch;
        conversationPending = true;
        dialogueId = lastReply = null;
        MuteVoice();
        UpdateDialogueControls();
        try {
            using (var timeout = new CancellationTokenSource(3000))
            using (var body = new StringContent(json.Serialize(new { generation=generation, service_epoch=epoch }),Encoding.UTF8,"application/json"))
            using (var response = await client.PostAsync("new-conversation",body,timeout.Token)) {
                response.EnsureSuccessStatusCode();
                var data = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (Convert.ToInt64(data["generation"]) != generation+1
                        || !Object.Equals(data["service_epoch"],eventEpoch))
                    throw new InvalidOperationException("The conversation identity changed.");
                latestGeneration = Math.Max(latestGeneration,Convert.ToInt64(data["generation"]));
                queryRevision++;
                ClearApproval();
                ClearRevision();
                ShowTranscript(null);
                Find<TextBox>("Input").Clear();
                var messages = Find<StackPanel>("Messages");
                var welcome = Find<StackPanel>("Welcome");
                messages.Children.Clear();
                messages.Children.Add(welcome);
                welcome.Visibility=Visibility.Visible;
                Bubble("New conversation. Prior records remain in History.",false,false);
                compact.Hide();
                await RefreshModelStatus();
            }
        } catch (Exception) {
            Find<TextBlock>("Hint").Text = "The service did not confirm a new conversation.";
        } finally {
            conversationPending = false;
            UpdateDialogueControls();
        }
    }

    Task Operation(string label, string tool, Dictionary<string,object> parameters) {
        return SendRequest(label, "operations", new Dictionary<string,object>{
            {"steps", new[]{new {id="1", depends_on=new string[0], tool=tool, @params=parameters}}}});
    }

    Task Review(string decision, int? fileIndex=null) {
        if (!serviceConnected || approvalId == null || pendingControl != null) return Task.FromResult(0);
        var payload = new Dictionary<string,object>{{"decision",decision},{"approval_id",approvalId},
            {"preview_request_id",approvalRequest},{"preview_generation",approvalGeneration}};
        if (fileIndex.HasValue) payload["file_index"] = fileIndex.Value;
        string label = decision == "approve" ? "Confirm" :
            (decision == "select" ? "Select recovery record" : "Cancel preview");
        return SendRequest(label, "approval", payload);
    }

    Task<bool> SendText(string message, long? generation=null, bool voice=false, string serviceEpoch=null) {
        var payload = new Dictionary<string,object>{{"input",message}};
        if (generation.HasValue) payload["expected_generation"] = generation.Value;
        else if (serviceConnected) payload["expected_generation"] = latestGeneration;
        if (voice) payload["voice"] = true;
        if (serviceEpoch != null) payload["service_epoch"] = serviceEpoch;
        return SendRequest(message, "query", payload);
    }

    async Task<bool> SendRequest(string message, string endpoint, Dictionary<string,object> payload) {
        if (!serviceConnected || busy || serviceBusy || voiceCapture || conversationPending) return false;
        if (serviceConnected && !payload.ContainsKey("service_epoch"))
            payload["service_epoch"] = eventEpoch;
        queryRevision++;
        ClearControl();
        dialogueId=null;
        ClearRevision();
        voiceCanceledRequest=null;
        MuteVoice();
        lastReply=null;
        if (!payload.ContainsKey("expected_generation")) ShowTranscript(null);
        Find<Button>("VoiceRead").IsEnabled=false;
        Find<Button>("VoiceDuplex").IsEnabled=false;
        busy=true;
        compactCollapsed=false;
        finishedRequest=null;
        activeRequest=Guid.NewGuid().ToString("N");
        activeGeneration=null;
        outcomeUnknown=false;
        string target = activeRequest;
        string epoch = (string)payload["service_epoch"];
        approvalId=null;
        approvalRequest=null;
        paused=false;
        Find<Button>("PauseTask").Content="Pause";
        Find<Button>("PauseTask").IsEnabled=false;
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
        status.Text="Submit request";
        UpdateDialogueControls();
        RenderCompact();
        Bubble(message,true,false);
        Dictionary<string,object> result = null;
        bool definitive = false;
        string answer;
        try {
            payload["request_id"] = target;
            using (var body=new StringContent(json.Serialize(payload),Encoding.UTF8,"application/json"))
            using (var response=await client.PostAsync(endpoint,body)) {
                var data=json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
                if (activeRequest != target) return false;
                if (Object.Equals(Field(data,"request_id"),target) &&
                        Object.Equals(Field(data,"service_epoch"),epoch) &&
                        Convert.ToInt64(Field(data,"generation") ?? 0) > 0 &&
                        new[]{"completed","stopped","failed"}.Contains(Field(data,"task_state") as string)) {
                    result=data;
                    answer=Convert.ToString(Field(data,"response") ?? Field(data,"error") ?? "(no response)");
                    definitive=true;
                } else if ((int)response.StatusCode >= 400 && (int)response.StatusCode < 500 &&
                        Field(data,"request_id") == null && Field(data,"error") is string) {
                    answer=Convert.ToString(data["error"]);
                    definitive=true;
                } else {
                    throw new InvalidDataException("Task identity or outcome unavailable.");
                }
            }
        } catch (Exception) {
            answer="The service did not confirm the request outcome. Check task state.";
        }
        if (activeRequest != target) return false;
        if (!definitive) {
            outcomeUnknown=true;
            ReconcileSubmission();
            status.Text=busy && !serviceBusy ? "Request outcome unknown" :
                Convert.ToString(Field(Map(taskState,"display"),"title") ?? "Ready");
            Bubble(answer,false,false);
            UpdateDialogueControls();
            RenderCompact();
            return false;
        }

        ClearSubmission();
        if (controlTarget == target && pendingControl != "interrupt") ClearControl();
        if ((result != null && !CurrentTaskReply(result)) ||
                (result == null && (serviceBusy || Flag(taskState,"has_preview")))) {
            if (result == null) Bubble(answer,false,false);
            status.Text=Convert.ToString(Field(Map(taskState,"display"),"title"));
            UpdateDialogueControls();
            RenderCompact();
            return false;
        }
        dot.BeginAnimation(UIElement.OpacityProperty,null);
        finishedRequest=target;
        if (result != null) {
            latestGeneration=Math.Max(latestGeneration,Convert.ToInt64(result["generation"]));
            serviceBusy=false;
            paused=false;
            bool needsApproval=Flag(result,"pending_confirmation");
            if (needsApproval && voiceCanceledRequest == target) {
                answer="Preview canceled.";
            } else if (CurrentPreviewReply(result)) {
                approvalId=Field(result,"approval_id") as string;
                approvalRequest=target;
                approvalGeneration=Convert.ToInt64(result["generation"]);
            } else if (needsApproval) {
                answer="The preview is no longer available.";
            }
        }
        lastReply=result != null ? answer : null;
        Bubble(answer,false,approvalId != null,Convert.ToInt32(Field(result,"record_count") ?? 0));
        status.Text=Object.Equals(Field(result,"task_state"),"stopped") ? "Stopped" :
            (approvalId != null ? "Approval required" :
            (Object.Equals(Field(result,"task_state"),"completed") ? "Request complete" : "Request failed"));
        Find<TextBlock>("Hint").Text="Press Enter to send a request.";
        UpdateDialogueControls();
        RenderCompact(result ?? new Dictionary<string,object>(),target);
        if (window.IsActive) Find<TextBox>("Input").Focus();
        await RefreshModelStatus();
        return result != null && !Object.Equals(Field(result,"task_state"),"failed");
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
            bool compactOnly=args.Contains("--compact");
            string[] ports=args.Where(arg => arg!="--compact").ToArray();
            if (ports.Length > 1) throw new ArgumentException("Use one local API port.");
            int apiPort = ports.Length == 1 ? Int32.Parse(ports[0]) :
                (config.TryGetValue("agent_api_port",out port) ? Convert.ToInt32(port) : 8766);
            var address=new UriBuilder("http","127.0.0.1",apiPort);
            // Reserve independent connections for status events, inference,
            // dialogue and manual Stop even during a held request.
            System.Net.ServicePointManager.FindServicePoint(address.Uri).ConnectionLimit=8;
            using (var client=new HttpClient(new LocalAccessHandler())) {
                client.BaseAddress=address.Uri;
                client.Timeout=System.Threading.Timeout.InfiniteTimeSpan;
                var app=new Application();
                app.Resources=Load<ResourceDictionary>("Theme.xaml");
                var window=Load<Window>("Chat.xaml");
                new EmberChat(window,client,compactOnly);
                app.Run(window);
            }
        } catch (Exception ex) { MessageBox.Show(ex.ToString(),"EmberOS startup"); Environment.ExitCode=1; }
    }
}


internal sealed class MemoryPanel
{
    readonly HttpClient client;
    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength=17*1024*1024 };
    readonly StackPanel controls = new StackPanel();
    readonly ComboBox source = new ComboBox { ItemsSource=new[]{"conversations","notes"}, SelectedIndex=0, MinWidth=140 };
    readonly TextBox days = new TextBox { Text="0", Width=72 };
    readonly TextBox query = new TextBox { MinWidth=150 };
    readonly TextBox recordId = new TextBox { Width=90 };
    readonly TextBox suggestionRequest = new TextBox { MinWidth=150, Height=48, AcceptsReturn=true,
                                                       TextWrapping=TextWrapping.Wrap, VerticalScrollBarVisibility=ScrollBarVisibility.Auto };
    readonly TextBlock status = new TextBlock { TextWrapping=TextWrapping.Wrap, Margin=new Thickness(0,8,0,8) };
    readonly TextBox records = new TextBox { IsReadOnly=true, TextWrapping=TextWrapping.Wrap,
                                            VerticalScrollBarVisibility=ScrollBarVisibility.Auto };
    bool pending;
    long viewGeneration;
    object next, revision;
    string suggestionId, readySuggestion, recoveryId;
    public readonly Window View;

    public MemoryPanel(Window owner, HttpClient client, KeyEventHandler escape) {
        this.client = client;
        View = new Window { Title="Local memory and suggestions", Owner=owner, Width=760, Height=580, MinWidth=540,
                            MinHeight=420, WindowStartupLocation=WindowStartupLocation.CenterOwner };
        View.PreviewKeyDown += escape;
        var layout = new DockPanel { Margin=new Thickness(12) };
        DockPanel.SetDock(controls,Dock.Top);
        layout.Children.Add(controls);
        var scope = Row("Source",source);
        scope.Children.Add(ButtonFor("Refresh", () => Run(Refresh)));
        scope.Children.Add(ButtonFor("Enable consent", () => Change("consent",true)));
        scope.Children.Add(ButtonFor("Revoke consent", () => Change("consent",false)));
        var retention = Row("Retention days",days);
        retention.Children.Add(ButtonFor("Apply retention", Retention));
        retention.Children.Add(ButtonFor("Remove source", () => Remove(CurrentSource)));
        retention.Children.Add(ButtonFor("Remove all", () => Remove("all")));
        var suggestions = Row("Record ID",recordId);
        suggestions.Children.Add(ButtonFor("Schedule suggestion", ScheduleSuggestion));
        suggestions.Children.Add(ButtonFor("Review suggestion", ShowSuggestions));
        suggestions.Children.Add(ButtonFor("Cancel suggestion", CancelSuggestion));
        var request = Row("Optional request",suggestionRequest);
        request.Children.Add(ButtonFor("Accept suggestion", AcceptSuggestion));
        request.Children.Add(ButtonFor("Review note recovery", ReviewNoteRecovery));
        request.Children.Add(ButtonFor("Restore note", RestoreNote));
        controls.Children.Add(status);
        var search = Row("Search phrase",query);
        search.Children.Add(ButtonFor("Search", Search));
        search.Children.Add(ButtonFor("Inspect", () => Inspect(0,null)));
        search.Children.Add(ButtonFor("Next page", () => next == null ? Task.FromResult(0) : Inspect(Convert.ToInt64(next),revision)));
        search.Children.Add(ButtonFor("Export", Export));
        var close = new Button { Content="Close", HorizontalAlignment=HorizontalAlignment.Right };
        close.Click += (s,e) => View.Close();
        DockPanel.SetDock(close,Dock.Bottom);
        layout.Children.Add(close);
        layout.Children.Add(records);
        View.Content = layout;
        System.Windows.Automation.AutomationProperties.SetName(records,"Local memory records");
        source.SelectionChanged += async (s,e) => { Clear(); await Run(Refresh); };
        query.KeyDown += async (s,e) => { if (e.Key == Key.Enter) { e.Handled=true; await Search(); } };
    }

    string CurrentSource { get { return Convert.ToString(source.SelectedItem); } }

    WrapPanel Row(string label, FrameworkElement input) {
        var row = new WrapPanel { Margin=new Thickness(0,0,0,5) };
        row.Children.Add(new TextBlock { Text=label, VerticalAlignment=VerticalAlignment.Center,
                                         Margin=new Thickness(0,0,8,0) });
        input.Margin = new Thickness(0,0,8,0);
        System.Windows.Automation.AutomationProperties.SetName(input,label);
        row.Children.Add(input);
        controls.Children.Add(row);
        return row;
    }

    Button ButtonFor(string label, Func<Task> action) {
        var button = new Button { Content=label };
        button.Click += async (s,e) => await action();
        return button;
    }

    public async Task Open(bool suggestions) {
        View.Show();
        if (suggestions) await ShowSuggestions();
        else await Run(Refresh);
    }

    public void Clear() {
        viewGeneration++;
        next = revision = null;
        suggestionId = readySuggestion = recoveryId = null;
        records.Clear();
    }

    public void ClearPrivate() {
        Clear();
        query.Clear();
        recordId.Clear();
        suggestionRequest.Clear();
    }

    async Task<Dictionary<string,object>> Request(Dictionary<string,object> payload, string endpoint = "memory") {
        using (var timeout = new CancellationTokenSource(60000))
        using (var body = new StringContent(json.Serialize(payload),Encoding.UTF8,"application/json"))
        using (var response = await client.PostAsync(endpoint,body,timeout.Token)) {
            var data = json.Deserialize<Dictionary<string,object>>(await response.Content.ReadAsStringAsync());
            string key = endpoint == "suggestions" ? "suggestion" : "memory";
            if (!response.IsSuccessStatusCode || !data.ContainsKey(key)) {
                object error;
                throw new InvalidOperationException(data.TryGetValue("error",out error) ||
                    data.TryGetValue("response",out error) ? Convert.ToString(error) : "The local record control failed.");
            }
            return (Dictionary<string,object>)data[key];
        }
    }

    async Task Run(Func<Task> action) {
        if (pending) return;
        pending = true;
        controls.IsEnabled = false;
        status.Text = "Local memory request active.";
        try { await action(); }
        catch (InvalidOperationException ex) { status.Text = ex.Message; }
        catch (Exception) { status.Text = "The memory control is unavailable."; }
        finally { pending=false; controls.IsEnabled=true; }
    }

    async Task Refresh() {
        Clear();
        var data = await Request(new Dictionary<string,object>{{"action","status"}});
        foreach (var item in (System.Collections.IEnumerable)data["sources"]) {
            var row = (Dictionary<string,object>)item;
            if (!Object.Equals(row["source"],CurrentSource)) continue;
            int age = Convert.ToInt32(row["retention_days"]);
            days.Text = age.ToString();
            status.Text = row["records"] + " records. Consent " +
                (Convert.ToBoolean(row["enabled"]) ? "enabled" : "disabled") +
                ". Retain " + (age == 0 ? "until removal" : age + " days") +
                ". Clipboard history is off." +
                (Convert.ToBoolean(row["search_available"]) ? "" : " SQLite FTS5 unavailable.") +
                (Convert.ToBoolean(row["cleanup_pending"]) ? " Database cleanup pending." : "") +
                (Convert.ToBoolean(data["legacy_cleanup_pending"]) ? " Legacy cleanup pending." : "") +
                (row["searchable_records"] == null ? "" : " " + row["searchable_records"] + " searchable.");
            break;
        }
    }

    async Task Change(string action, bool enabled) {
        await Run(async () => {
            Clear();
            await Request(new Dictionary<string,object>{{"action",action},{"source",CurrentSource},{"enabled",enabled}});
            await Refresh();
        });
    }

    async Task Retention() {
        int age;
        if (!Int32.TryParse(days.Text,out age) || age < 0 || age > 36500) {
            status.Text = "Select retention from 0 to 36500 days.";
            return;
        }
        if (MessageBox.Show(View,"Apply retention? Expired records and legacy memory copies can be removed.",
                            "Confirm retention",MessageBoxButton.YesNo,MessageBoxImage.Question) != MessageBoxResult.Yes) return;
        await Run(async () => {
            Clear();
            await Request(new Dictionary<string,object>{{"action","retention"},{"source",CurrentSource},
                                                        {"days",age},{"confirmed",true}});
            await Refresh();
        });
    }

    async Task Remove(string selected) {
        if (MessageBox.Show(View,"Remove " + selected + " records and shared legacy memory copies?",
                            "Confirm memory removal",MessageBoxButton.YesNo,MessageBoxImage.Question) != MessageBoxResult.Yes) return;
        await Run(async () => {
            Clear();
            await Request(new Dictionary<string,object>{{"action","remove"},{"source",selected},{"confirmed",true}});
            await Refresh();
        });
    }

    void Display(Dictionary<string,object> data, long generation) {
        if (generation != viewGeneration) {
            status.Text = "The source changed. Refresh the records.";
            return;
        }
        suggestionId = readySuggestion = recoveryId = null;
        var output = new StringBuilder();
        int count = 0;
        foreach (var row in (System.Collections.IEnumerable)data["records"]) {
            output.AppendLine(json.Serialize(row)).AppendLine();
            count++;
        }
        object recovery;
        if (data.TryGetValue("recovery",out recovery)) output.AppendLine(json.Serialize(recovery)).AppendLine();
        records.Text = output.ToString();
        data.TryGetValue("next",out next);
        data.TryGetValue("revision",out revision);
        status.Text = count + " records." + (next == null ? "" : " Select Next page for more.") +
            (data.TryGetValue("recovery_error",out recovery) ? " " + Convert.ToString(recovery) : "");
    }

    async Task Search() {
        await Run(async () => {
            Clear();
            long generation = viewGeneration;
            var data = await Request(new Dictionary<string,object>{{"action","search"},{"source",CurrentSource},
                                                                   {"query",query.Text},{"limit",20}});
            Display(data,generation);
        });
    }

    async Task Inspect(long after, object expected) {
        await Run(async () => {
            if (after == 0) Clear();
            long generation = viewGeneration;
            var data = await Request(new Dictionary<string,object>{{"action","inspect"},{"source",CurrentSource},
                                              {"after",after},{"limit",20},{"revision",expected}});
            Display(data,generation);
        });
    }

    async Task RecordControl(Dictionary<string,object> payload, string endpoint = "memory") {
        await Run(async () => {
            Clear();
            long generation = viewGeneration;
            var data = await Request(payload,endpoint);
            if (generation != viewGeneration) {
                status.Text = data.ContainsKey("record") ? "The approved change completed. Refresh the records." :
                    "The source changed. Refresh the records.";
                return;
            }
            object value;
            suggestionId = data.TryGetValue("suggestion_id",out value) ? Convert.ToString(value) : null;
            readySuggestion = data.TryGetValue("state",out value) && Object.Equals(value,"ready") ? suggestionId : null;
            recoveryId = data.TryGetValue("recovery_id",out value) ? Convert.ToString(value) : null;
            var output = new StringBuilder();
            foreach (var field in data) {
                if (field.Key == "answer" || field.Key == "clarification") continue;
                output.AppendLine(field.Key + ": " + ReviewJson(field.Value)).AppendLine();
            }
            if (data.TryGetValue("answer",out value))
                output.AppendLine("Draft text").AppendLine(Convert.ToString(value));
            if (data.TryGetValue("clarification",out value))
                output.AppendLine("Question").AppendLine(Convert.ToString(value));
            records.Text = output.ToString();
            status.Text = data.TryGetValue("detail",out value) ? Convert.ToString(value) : "Review the local record.";
        });
    }

    string ReviewJson(object value) {
        var output = new StringBuilder();
        foreach (char c in json.Serialize(value)) {
            if (c > 127) output.Append("\\u").Append(((int)c).ToString("x4"));
            else output.Append(c);
        }
        return output.ToString();
    }

    public Task ShowSuggestions() {
        return RecordControl(new Dictionary<string,object>{{"action","status"}},"suggestions");
    }

    async Task ScheduleSuggestion() {
        long id;
        if (!Int64.TryParse(recordId.Text,out id) || id <= 0) {
            status.Text = "Select an exact record ID.";
            return;
        }
        if (MessageBox.Show(View,"Allow one local proposal from " + CurrentSource + " record " + id + " while idle?",
                            "Schedule suggestion",MessageBoxButton.YesNo,MessageBoxImage.Question) != MessageBoxResult.Yes) return;
        await RecordControl(new Dictionary<string,object>{{"action","schedule"},{"source",CurrentSource},{"record_id",id},
                                  {"request",suggestionRequest.Text},{"confirmed",true}},"suggestions");
    }

    async Task AcceptSuggestion() {
        string ident = readySuggestion;
        if (String.IsNullOrEmpty(ident)) {
            status.Text = "Review a current suggestion first.";
            return;
        }
        if (MessageBox.Show(View,"Accept the exact steps or draft in this review?","Accept suggestion",
                            MessageBoxButton.YesNo,MessageBoxImage.Question) != MessageBoxResult.Yes) return;
        await RecordControl(new Dictionary<string,object>{{"action","accept"},{"suggestion_id",ident},
                                  {"confirmed",true}},"suggestions");
    }

    async Task CancelSuggestion() {
        string ident = suggestionId;
        if (String.IsNullOrEmpty(ident)) {
            status.Text = "Review the current suggestion first.";
            return;
        }
        await RecordControl(new Dictionary<string,object>{{"action","cancel"},{"suggestion_id",ident}},"suggestions");
    }

    Task ReviewNoteRecovery() {
        return RecordControl(new Dictionary<string,object>{{"action","note-recovery"}});
    }

    async Task RestoreNote() {
        string ident = recoveryId;
        if (String.IsNullOrEmpty(ident)) {
            status.Text = "Review the recoverable note first.";
            return;
        }
        if (MessageBox.Show(View,"Restore the exact previous note in this review?","Restore note",
                            MessageBoxButton.YesNo,MessageBoxImage.Question) != MessageBoxResult.Yes) return;
        await RecordControl(new Dictionary<string,object>{{"action","note-restore"},{"recovery_id",ident},
                                  {"confirmed",true}});
    }

    async Task Export() {
        var picker = new Microsoft.Win32.SaveFileDialog { Filter="JSON Lines (*.jsonl)|*.jsonl",
                                                          DefaultExt=".jsonl", OverwritePrompt=false };
        if (picker.ShowDialog(View) != true) return;
        await Run(async () => {
            string destination = picker.FileName;
            string temporary = Path.Combine(Path.GetDirectoryName(destination),
                                             "emberos-" + Guid.NewGuid().ToString("N") + ".tmp");
            bool created = false;
            int count = 0;
            try {
                if (File.Exists(destination)) throw new InvalidOperationException("Select a new export file.");
                string selected = CurrentSource;
                object after = 0, expected = null;
                using (var stream = new FileStream(temporary,FileMode.CreateNew,FileAccess.Write,FileShare.None)) {
                    created = true;
                    using (var writer = new StreamWriter(stream,new UTF8Encoding(false))) {
                        do {
                            var page = await Request(new Dictionary<string,object>{{"action","inspect"},{"source",selected},
                                                        {"after",after},{"limit",50},{"revision",expected}});
                            expected = page["revision"];
                            foreach (var row in (System.Collections.IEnumerable)page["records"]) {
                                writer.WriteLine(json.Serialize(row));
                                count++;
                            }
                            object recovery;
                            if (page.TryGetValue("recovery_error",out recovery))
                                throw new InvalidOperationException(Convert.ToString(recovery));
                            if (page.TryGetValue("recovery",out recovery)) {
                                writer.WriteLine(json.Serialize(recovery));
                                count++;
                            }
                            after = page["next"];
                        } while (after != null);
                        writer.Flush();
                        stream.Flush(true);
                    }
                }
                File.Move(temporary,destination);
                created = false;
                status.Text = "Exported " + count + " records.";
            } finally {
                if (created) File.Delete(temporary);
            }
        });
    }
}
