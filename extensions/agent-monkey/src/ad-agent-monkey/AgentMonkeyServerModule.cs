using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.Loader;
using System.Text;
using System.Windows.Interop;
using System.Windows.Threading;
using AgentMonkey.Altium.Docs;
using AgentMonkey.Altium.Panel;
using AgentMonkey.Core;
using AgentMonkey.Core.Activity;
using AgentMonkey.Core.Http;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Reports;
using AgentMonkey.Core.Terminal;
using AgentMonkeyWpf;
using DXP;
using RT_ClientServerInterface;
using RT_PCB;
using RT_Workspace;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>
/// Agent Monkey's Altium server module. Altium creates it at startup
/// (SystemExtension); it starts the loopback server and stops it when Altium
/// begins to quit.
/// </summary>
[ComVisible(true)]
[ClassInterface(ClassInterfaceType.None)]
public sealed class AgentMonkeyServerModule : ServerModule, INotificationHandler
{
    private const string ModuleNameConst = "ad-agent-monkey";
    private const string CommandShowPanel = "ShowPanel";
    private const string CommandShowDocs = "ShowDocs";
    private const string CommandShowMcpSettings = "ShowMcpSettings";
    private const string CommandShowAgentTerminal = "ShowAgentTerminal";

    private readonly IClient client;
    private readonly object gate = new object();
    private readonly DateTimeOffset startedAtUtc = DateTimeOffset.UtcNow;
    private readonly Dispatcher dispatcher;
    private readonly int configuredPort;
    private readonly bool portExplicitlyConfigured;
    private readonly InstanceRegistry instanceRegistry = new InstanceRegistry();
    private readonly string tokenPath = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AgentMonkey", "token");
    private readonly ActivityLogStore activity = new ActivityLogStore();
    private readonly PanelHost panel;
    private readonly List<AgentTerminalWindow> terminalWindows = new List<AgentTerminalWindow>();
    private McpSettingsWindow mcpSettingsWindow;
    private AgentMonkeyDocsDocument currentDocsDocument;
    private AgentMonkeyDocsDocument currentReportDocument;
    private string pendingWebViewUrl;
    private string pendingWebViewTitle;
    private bool pendingWebViewIsDocs;
    private IReadOnlyList<PanelReportLink> cachedReports = Array.Empty<PanelReportLink>();
    private string cachedReportsDir;
    private string cachedFocusedProjectName;
    private int cachedOpenProjectCount;
    private bool reportsCachePopulated;
    private AgentMonkeyServer server;
    private int? fallbackFromPort;
    private volatile bool stopped;
    private volatile bool permanentShutdown;
    private string notServing = "not started yet";
    private volatile string cachedRenderedTheme = "dark";
    private DispatcherTimer shutdownWatchTimer;
    private int consecutiveNonModalQuitTicks;
    private bool quitWatchLogged;

    public AgentMonkeyServerModule(IClient client)
        : base(ModuleNameConst)
    {
        this.client = client ?? GlobalVars.Client;
        (configuredPort, portExplicitlyConfigured) = AgentMonkeyServer.ResolvePortSelection();

        // Altium creates system extensions on its UI thread; all Altium work is queued back to it.
        dispatcher = Dispatcher.CurrentDispatcher;
        cachedRenderedTheme = ReadThemeStringOnUiThread();
        ModuleLog.Info("module created on thread " + Environment.CurrentManagedThreadId +
            (HostTestOperations.IsHostTestSession ? " (host-test session)" : string.Empty) + "; " + DescribeLoadContext());
        var panelActions = new PanelActions
        {
            GetTerminalUrl = BuildDockedTerminalUrl,
            GetNotServingReason = GetNotServingReason,
            IsLightTheme = () => string.Equals(GetCachedTheme(), "light", StringComparison.OrdinalIgnoreCase),
            GetMcpSettingsSnapshot = BuildMcpSettingsSnapshot,
            OnTokenRotated = () => panel.Refresh(includeReports: false),
            RetryStartServer = RetryStartServer,
            OpenMcpSettings = ShowMcpSetupPanel,
            OpenDocs = OpenDocsTab,
            OpenDocsInBrowser = OpenDocsInBrowser,
            OpenReportFile = OpenReportFileInWebView,
            OpenReportUrl = OpenReportUrlSafely,
            OpenReportInBrowser = OpenReportInBrowser,
            OpenFolder = OpenFolderInExplorer,
            OpenLog = OpenLogFile,
            ClearMessages = () => activity.Clear(),
            ShowInAltium = ShowInAltiumFromPanel,
        };
        panel = new PanelHost(this.client, this, dispatcher, BuildPanelContent, panelActions);
        activity.Changed += () => panel.Refresh(includeReports: false);
        dispatcher.ShutdownStarted += OnDispatcherShutdownStarted;
        AppDomain.CurrentDomain.ProcessExit += OnProcessExit;
        StartServer();
        try
        {
            panel.EnsureView();
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not register the panel: " + exception);
        }

        try
        {
            this.client?.RegisterNotificationHandler(this);
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not register for notifications: " + exception.Message);
        }
    }

    public override void ReceiveNotification(INotification argNotification)
    {
        base.ReceiveNotification(argNotification);

        try
        {
            if (argNotification is ISystemNotification sysNotif &&
                sysNotif.GetCode() == RT_ClientServerInterface.Consts.cOS_PowerRestored)
            {
                ModuleLog.Info("system power restored; verifying Agent Terminal browser hosts.");
                VerifyTerminalHostsAlive();
            }

            bool definitiveShutdown =
                (argNotification is ITypedNotification typed &&
                 string.Equals(typed.GetNotificationType(), RT_ClientServerInterface.Consts.cNotificationShutDown, StringComparison.OrdinalIgnoreCase)) ||
                (argNotification is IViewNotification viewNotif &&
                 viewNotif.GetCode() == RT_ClientServerInterface.Consts.cApplicationShutdownStarted);

            if (definitiveShutdown)
            {
                permanentShutdown = true;
                if (dispatcher.CheckAccess())
                {
                    CancelShutdownWatch();
                }

                StopServer("Altium shutdown notification");
                return;
            }
        }
        catch
        {
        }

        if (permanentShutdown)
        {
            return;
        }

        if (!dispatcher.CheckAccess())
        {
            if (!dispatcher.HasShutdownStarted)
            {
                dispatcher.BeginInvoke(new Action(ProcessQuittingStateOnUiThread));
            }

            return;
        }

        ProcessQuittingStateOnUiThread();
    }

    private void ProcessQuittingStateOnUiThread()
    {
        if (permanentShutdown)
        {
            return;
        }

        bool? quitting = SafeIsQuitting();
        if (quitting == true)
        {
            OnQuittingSignalObserved();
        }
        else if (quitting == false)
        {
            if (shutdownWatchTimer != null && shutdownWatchTimer.IsEnabled)
            {
                ModuleLog.Info("Altium quit cancelled; keeping Agent Monkey server and terminals running.");
                CancelShutdownWatch();
            }

            if (stopped && !permanentShutdown)
            {
                // IsQuitting is a request, not proof of exit: a cancelled quit resumes service.
                ModuleLog.Info("Altium is no longer quitting; restarting Agent Monkey server.");
                StartServer();
            }
        }
    }

    public void HandleNotification(INotification argNotification) => ReceiveNotification(argNotification);

    private bool? SafeIsQuitting()
    {
        try
        {
            return client != null ? client.IsQuitting() : (bool?)null;
        }
        catch
        {
            return null;
        }
    }

    private void OnQuittingSignalObserved()
    {
        lock (gate)
        {
            if (server == null)
            {
                return;
            }
        }

        // If Altium's main window is already gone, exit is definitive.
        if (AltiumModalState.MainWindow(client) == IntPtr.Zero)
        {
            CancelShutdownWatch();
            StopServer("Altium main window closed while quitting");
            return;
        }

        // Defer teardown briefly: IsQuitting() can be transiently true during a cancelled
        // close ("Save changes?" modal) or idle workspace transition.
        if (!quitWatchLogged)
        {
            quitWatchLogged = true;
            ModuleLog.Info("Altium reported IsQuitting=true; deferring server teardown until quit is confirmed (modal=" +
                AltiumModalState.MainWindowIsDisabled(client) + ").");
        }

        if (shutdownWatchTimer == null)
        {
            shutdownWatchTimer = new DispatcherTimer(DispatcherPriority.Normal, dispatcher)
            {
                Interval = TimeSpan.FromMilliseconds(500),
            };
            shutdownWatchTimer.Tick += OnShutdownWatchTick;
        }

        if (!shutdownWatchTimer.IsEnabled)
        {
            consecutiveNonModalQuitTicks = 0;
            shutdownWatchTimer.Start();
        }
    }

    private void OnShutdownWatchTick(object sender, EventArgs e)
    {
        lock (gate)
        {
            if (server == null)
            {
                CancelShutdownWatch();
                return;
            }
        }

        bool? stillQuitting = SafeIsQuitting();
        if (stillQuitting == false)
        {
            ModuleLog.Info("Altium quit cancelled; keeping Agent Monkey server and terminals running.");
            CancelShutdownWatch();
            return;
        }

        if (stillQuitting == null)
        {
            // COM call failed transiently; do not assume quit was cancelled.
            return;
        }

        if (AltiumModalState.MainWindow(client) == IntPtr.Zero)
        {
            CancelShutdownWatch();
            StopServer("Altium main window closed while quitting");
            return;
        }

        if (AltiumModalState.MainWindowIsDisabled(client))
        {
            // A modal dialog (for example "Save changes?") is open; wait for the user's choice.
            consecutiveNonModalQuitTicks = 0;
            return;
        }

        consecutiveNonModalQuitTicks++;
        if (consecutiveNonModalQuitTicks >= 3)
        {
            CancelShutdownWatch();
            StopServer("Altium is quitting");
        }
    }

    private void CancelShutdownWatch()
    {
        consecutiveNonModalQuitTicks = 0;
        quitWatchLogged = false;
        if (shutdownWatchTimer != null && shutdownWatchTimer.IsEnabled)
        {
            shutdownWatchTimer.Stop();
        }
    }

    private void OnDispatcherShutdownStarted(object sender, EventArgs e)
    {
        permanentShutdown = true;
        CancelShutdownWatch();
        StopServer("Altium UI dispatcher shutting down");
    }

    private void OnProcessExit(object sender, EventArgs e)
    {
        // ProcessExit may run on a non-UI thread while the UI dispatcher is gone;
        // never call dispatcher.Invoke here — only release server/ConPTY resources.
        permanentShutdown = true;
        DisposeServerOnly("process exiting");
    }

    private string GetCachedTheme() => cachedRenderedTheme;

    private static string ReadThemeStringOnUiThread()
    {
        try
        {
            UiThemeInfo info = UiThemeDetector.Read();
            return string.Equals(info.Theme, "light", StringComparison.OrdinalIgnoreCase) ? "light" : "dark";
        }
        catch
        {
            return "dark";
        }
    }

    private void VerifyTerminalHostsAlive()
    {
        try
        {
            panel?.VerifyTerminalBrowserAlive();
            if (dispatcher.CheckAccess())
            {
                foreach (AgentTerminalWindow window in terminalWindows.ToList())
                {
                    window.VerifyBrowserAlive();
                }
            }
            else
            {
                dispatcher.BeginInvoke(new Action(() =>
                {
                    foreach (AgentTerminalWindow window in terminalWindows.ToList())
                    {
                        window.VerifyBrowserAlive();
                    }
                }));
            }
        }
        catch (Exception ex)
        {
            ModuleLog.Info("terminal host health check failed: " + ex.Message);
        }
    }

    protected override IServerDocument NewDocumentInstance(string argKind, string argFileName)
    {
        try
        {
            if (string.Equals(argKind, AgentMonkeyDocsDocument.DocumentKind, StringComparison.OrdinalIgnoreCase))
            {
                string initialUrl = !string.IsNullOrWhiteSpace(pendingWebViewUrl) ? pendingWebViewUrl : DocsUrl();
                string initialTitle = pendingWebViewTitle;
                bool isDocsRole = pendingWebViewIsDocs;
                pendingWebViewUrl = null;
                pendingWebViewTitle = null;
                pendingWebViewIsDocs = false;
                var createdDoc = new AgentMonkeyDocsDocument(this, client, argKind, argFileName, initialUrl, isDocsRole);
                if (!string.IsNullOrWhiteSpace(initialTitle))
                {
                    createdDoc.SetTabCaption(initialTitle);
                }

                if (isDocsRole)
                {
                    currentDocsDocument = createdDoc;
                }
                else
                {
                    currentReportDocument = createdDoc;
                }

                return createdDoc;
            }
        }
        catch (Exception exception)
        {
            ModuleLog.Info("NewDocumentInstance failed for " + argKind + ": " + exception);
        }

        return null;
    }

    public override void DestroyDocumentImpl(IServerDocument argDocument)
    {
        try
        {
            if (argDocument is AgentMonkeyDocsDocument docsDoc)
            {
                docsDoc.Close();
                if (ReferenceEquals(currentDocsDocument, docsDoc))
                {
                    currentDocsDocument = null;
                }

                if (ReferenceEquals(currentReportDocument, docsDoc))
                {
                    currentReportDocument = null;
                }
            }
        }
        catch (Exception exception)
        {
            ModuleLog.Info("DestroyDocumentImpl docs cleanup failed: " + exception.Message);
        }
        finally
        {
            base.DestroyDocumentImpl(argDocument);
        }
    }

    protected override void InitializeCommands()
    {
        ((CommandLauncher)CommandLauncher).RegisterCommand(CommandShowPanel, ShowPanel);
        ((CommandLauncher)CommandLauncher).RegisterCommand(CommandShowDocs, ShowDocs);
        ((CommandLauncher)CommandLauncher).RegisterCommand(CommandShowMcpSettings, ShowMcpSettings);
        ((CommandLauncher)CommandLauncher).RegisterCommand(CommandShowAgentTerminal, ShowAgentTerminal);
    }

    /// <summary>Altium asks for the panel by the name in the .ins when the user opens it.</summary>
    public override IServerView CreateServerView(string argName)
    {
        try
        {
            return string.Equals(argName, AgentMonkeyPanelView.PanelName, StringComparison.OrdinalIgnoreCase)
                ? panel.EnsureView()
                : null;
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not create the panel: " + exception);
            return null;
        }
    }

    private void ShowPanel(IServerDocumentView context, StringBuilder parameters)
    {
        try
        {
            panel.Show();
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not show the panel: " + exception);
        }
    }

    private void ShowDocs(IServerDocumentView context, StringBuilder parameters)
    {
        OpenDocsTab();
    }

    private void ShowMcpSettings(IServerDocumentView context, StringBuilder parameters)
    {
        ShowMcpSetupPanel();
    }

    internal void ShowMcpSetupPanel()
    {
        try
        {
            panel.ShowSetup();
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not show the Agent Monkey Setup tab (" + exception.Message + "); opening popup window instead.");
            OpenMcpSettingsWindow();
        }
    }

    private string GetNotServingReason()
    {
        lock (gate)
        {
            return server != null ? string.Empty : notServing;
        }
    }

    internal void RetryStartServer()
    {
        if (permanentShutdown)
        {
            return;
        }

        ModuleLog.Info("retrying Agent Monkey server start on user request.");
        StartServer();
    }

    private void ShowAgentTerminal(IServerDocumentView context, StringBuilder parameters)
    {
        ShowAgentTerminalPanel();
    }

    private void ShowAgentTerminalPanel()
    {
        try
        {
            panel.ShowTerminal();
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not show the Agent Monkey Terminal tab (" + exception.Message + "); opening popup window instead.");
            OpenAgentTerminalWindow();
        }
    }

    private string BuildDockedTerminalUrl()
    {
        AgentMonkeyServer current;
        lock (gate)
        {
            current = server;
        }

        return current?.Terminal.BuildPageUrl(sessionId: null, popout: false) ?? string.Empty;
    }

    internal void OpenAgentTerminalWindow(string sessionId = null, bool forceNewWindow = false)
    {
        if (!dispatcher.CheckAccess())
        {
            dispatcher.BeginInvoke(new Action(() => OpenAgentTerminalWindow(sessionId, forceNewWindow)));
            return;
        }

        try
        {
            AgentMonkeyServer current;
            lock (gate)
            {
                current = server;
            }

            if (current == null)
            {
                ModuleLog.Info("could not open Agent Terminal: loopback server is not running.");
                return;
            }

            if (!forceNewWindow && string.IsNullOrWhiteSpace(sessionId) && terminalWindows.Count > 0)
            {
                AgentTerminalWindow existing = terminalWindows[terminalWindows.Count - 1];
                existing.BringToFront();
                return;
            }

            string theme = ReadThemeStringOnUiThread();
            cachedRenderedTheme = theme;
            bool isLight = string.Equals(theme, "light", StringComparison.OrdinalIgnoreCase);
            string url = current.Terminal.BuildPageUrl(sessionId, popout: true);

            var window = new AgentTerminalWindow(client, url, isLight);
            window.Closed += (_, _) => terminalWindows.Remove(window);
            window.Show();
            terminalWindows.Add(window);
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not open Agent Terminal window: " + exception);
        }
    }

    private TerminalContextSnapshot ReadTerminalContextSnapshot()
    {
        string projectPath = null;
        string docPath = null;
        string docKind = null;
        int selectionCount = 0;
        var openProjects = new List<string>();

        try
        {
            string focused = LiveDesign.FocusedProjectPath();
            if (!string.IsNullOrWhiteSpace(focused))
            {
                projectPath = focused;
            }
        }
        catch
        {
        }

        try
        {
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (IProject project in LiveDesign.OpenProjects())
            {
                string path = project?.DM_ProjectFullPath();
                if (!string.IsNullOrWhiteSpace(path) && seen.Add(path))
                {
                    openProjects.Add(path);
                }
            }

            if (!string.IsNullOrWhiteSpace(projectPath) && seen.Add(projectPath))
            {
                openProjects.Insert(0, projectPath);
            }
        }
        catch
        {
        }

        try
        {
            (string currentPath, string currentKind) = new LiveDesign(client).CurrentDocument();
            if (!string.IsNullOrWhiteSpace(currentPath))
            {
                docPath = currentPath;
                docKind = currentKind;
                selectionCount = TryReadSelectionCount(currentPath, currentKind);
            }
        }
        catch
        {
        }

        string theme = ReadThemeStringOnUiThread();
        cachedRenderedTheme = theme;
        return new TerminalContextSnapshot(
            HostVersion(),
            projectPath,
            docPath,
            docKind,
            selectionCount,
            theme,
            Array.Empty<DetectedMcpEndpoint>(),
            openProjects);
    }

    private static int TryReadSelectionCount(string documentPath, string documentKind)
    {
        try
        {
            if (string.Equals(documentKind, "SCH", StringComparison.OrdinalIgnoreCase) ||
                string.Equals(documentKind, "SCHLIB", StringComparison.OrdinalIgnoreCase))
            {
                ISch_ServerInterface sch = SCH.GlobalVars.SchServer;
                ISch_Document doc = sch?.GetSchDocumentByPath(documentPath);
                return (doc as SCHInterfaces.ISchDocument)?.GetState_SelectedObjects()?.Count() ?? 0;
            }

            if (string.Equals(documentKind, "PCB", StringComparison.OrdinalIgnoreCase))
            {
                IPCB_ServerInterface pcb = PCB.GlobalVars.PCBServer;
                return pcb?.GetPCBBoardByPath(documentPath)?.GetState_SelectecObjectCount() ?? 0;
            }

            if (string.Equals(documentKind, "PCBLIB", StringComparison.OrdinalIgnoreCase))
            {
                IPCB_ServerInterface pcb = PCB.GlobalVars.PCBServer;
                return pcb?.GetPCBLibraryByPath(documentPath)?.GetState_Board()?.GetState_SelectecObjectCount() ?? 0;
            }
        }
        catch
        {
        }

        return 0;
    }

    internal void OpenMcpSettingsWindow()
    {
        try
        {
            if (mcpSettingsWindow != null)
            {
                mcpSettingsWindow.RefreshState();
                if (mcpSettingsWindow.WindowState == System.Windows.WindowState.Minimized)
                {
                    mcpSettingsWindow.WindowState = System.Windows.WindowState.Normal;
                }

                mcpSettingsWindow.Activate();
                return;
            }

            var window = new McpSettingsWindow(BuildMcpSettingsSnapshot, () => panel.Refresh(includeReports: false));
            IntPtr mainHwnd = AltiumModalState.MainWindow(client);
            if (mainHwnd != IntPtr.Zero)
            {
                new WindowInteropHelper(window).Owner = mainHwnd;
            }

            window.Closed += (_, _) =>
            {
                if (ReferenceEquals(mcpSettingsWindow, window))
                {
                    mcpSettingsWindow = null;
                }
            };
            mcpSettingsWindow = window;
            window.Show();
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not open MCP settings window: " + exception);
        }
    }

    private McpSettingsSnapshot BuildMcpSettingsSnapshot()
    {
        AgentMonkeyServer current;
        string reason;
        lock (gate)
        {
            current = server;
            reason = notServing;
        }

        int port = current?.Port ?? configuredPort;
        string mcpUrl = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + "/mcp";
        UiThemeInfo themeInfo = UiThemeDetector.Read();
        string theme = string.IsNullOrWhiteSpace(themeInfo.Theme) ? "dark" : themeInfo.Theme;
        (string bridgePath, bool bridgeInstalled) = McpSettingsHelper.ResolveBridgePath();
        return new McpSettingsSnapshot(
            isServing: current != null,
            statusText: current != null ? "Running on " + mcpUrl : "Not serving: " + reason,
            port: port,
            mcpUrl: mcpUrl,
            theme: theme,
            themeDisplayName: McpSettingsHelper.FormatThemeDisplay(themeInfo),
            bridgePath: bridgePath,
            bridgeInstalled: bridgeInstalled,
            tokenPath: tokenPath,
            token: AccessToken.ReadFile(tokenPath),
            setupClientsScriptPath: McpSettingsHelper.ResolveSetupClientsScriptPath());
    }

    internal void OpenDocsTab()
    {
        OpenWebViewUrl(DocsUrl(), AgentMonkeyDocsDocument.TabCaption, isDocsRole: true);
    }

    internal bool OpenWebViewUrl(string url, string title) =>
        OpenWebViewUrl(url, title, isDocsRole: false);

    private bool OpenWebViewUrl(string url, string title, bool isDocsRole)
    {
        try
        {
            AgentMonkeyDocsDocument existing = isDocsRole ? currentDocsDocument : currentReportDocument;
            if (existing != null && existing.BrowserAvailable)
            {
                if (!string.IsNullOrWhiteSpace(title))
                {
                    existing.SetTabCaption(title);
                }

                existing.NavigateTo(url);
                ActivateWebViewDocument(existing);
                return true;
            }

            if (isDocsRole)
            {
                currentDocsDocument = null;
            }
            else
            {
                currentReportDocument = null;
            }

            pendingWebViewUrl = url;
            pendingWebViewTitle = title;
            pendingWebViewIsDocs = isDocsRole;
            DXP.Utils.RunCommand("WorkspaceManager:OpenObject", "ObjectKind=NewAnything|Kind=" + AgentMonkeyDocsDocument.DocumentKind, null);
            pendingWebViewUrl = null;
            pendingWebViewTitle = null;
            pendingWebViewIsDocs = false;

            AgentMonkeyDocsDocument opened = isDocsRole ? currentDocsDocument : currentReportDocument;
            if (opened != null && opened.BrowserAvailable)
            {
                ActivateWebViewDocument(opened);
                return true;
            }

            ModuleLog.Info("embedded webview tab unavailable; falling back to system browser: " + url);
            OpenUrlInBrowser(url);
            return false;
        }
        catch (Exception exception)
        {
            pendingWebViewUrl = null;
            pendingWebViewTitle = null;
            pendingWebViewIsDocs = false;
            ModuleLog.Info("could not open embedded webview tab (" + exception.Message + "); falling back to system browser.");
            OpenUrlInBrowser(url);
            return false;
        }
    }

    internal void OpenDocsInBrowser() => OpenUrlInBrowser(DocsUrl());

    private void OpenReportFileInWebView(string filePath, string title)
    {
        string resolved = ResolveExistingReportPath(filePath);
        if (string.IsNullOrWhiteSpace(resolved))
        {
            ModuleLog.Info("report file not found: " + filePath);
            panel.Refresh(includeReports: true);
            return;
        }

        AgentMonkeyServer current;
        lock (gate)
        {
            current = server;
        }

        string label = string.IsNullOrWhiteSpace(title) ? FormatReportDisplayTitle(Path.GetFileNameWithoutExtension(resolved)) : title;
        string url = current != null
            ? current.BaseUrl + current.Views.RegisterFile(resolved, label, enableProbe: true)
            : new Uri(resolved).AbsoluteUri;
        OpenWebViewUrl(url, label, isDocsRole: false);
    }

    private void OpenReportUrlSafely(string rawUrl, string title)
    {
        string target = (rawUrl ?? string.Empty).Trim();
        if (target.Length == 0)
        {
            return;
        }

        AgentMonkeyServer current;
        lock (gate)
        {
            current = server;
        }

        if (target.StartsWith("/", StringComparison.Ordinal) && current != null)
        {
            target = current.BaseUrl + target;
        }

        if (Uri.TryCreate(target, UriKind.Absolute, out Uri parsed) &&
            (string.Equals(parsed.Scheme, "http", StringComparison.OrdinalIgnoreCase) ||
             string.Equals(parsed.Scheme, "https", StringComparison.OrdinalIgnoreCase)))
        {
            bool isLoopback = string.Equals(parsed.Host, "127.0.0.1", StringComparison.Ordinal) ||
                string.Equals(parsed.Host, "localhost", StringComparison.OrdinalIgnoreCase);
            bool isOurPort = current != null && parsed.Port == current.Port;
            bool isDocsPath = parsed.AbsolutePath.StartsWith("/docs/", StringComparison.Ordinal) ||
                string.Equals(parsed.AbsolutePath, "/llms.txt", StringComparison.Ordinal);
            bool isViewPath = parsed.AbsolutePath.StartsWith("/views/", StringComparison.Ordinal);
            if (!isLoopback || !isOurPort || (!isDocsPath && !isViewPath))
            {
                ModuleLog.Info("blocked non-local report URL in panel: " + target);
                return;
            }

            if (isViewPath && current != null)
            {
                string viewToken = DynamicViewsRegistry.ExtractToken(target);
                if (!string.IsNullOrWhiteSpace(viewToken) && !current.Views.HasView(viewToken))
                {
                    ModuleLog.Info("report session view expired: " + target);
                    panel.Refresh(includeReports: true);
                    return;
                }
            }

            string label = !string.IsNullOrWhiteSpace(title)
                ? title
                : (isDocsPath ? AgentMonkeyDocsDocument.TabCaption : "Agent Monkey Report");
            OpenWebViewUrl(target, label, isDocsRole: isDocsPath);
            return;
        }

        OpenReportFileInWebView(target, title);
    }

    private void OpenReportInBrowser(string filePath, string url)
    {
        AgentMonkeyServer current;
        lock (gate)
        {
            current = server;
        }

        if (!string.IsNullOrWhiteSpace(filePath))
        {
            string resolved = ResolveExistingReportPath(filePath);
            if (string.IsNullOrWhiteSpace(resolved))
            {
                ModuleLog.Info("report file not found for browser open: " + filePath);
                panel.Refresh(includeReports: true);
                return;
            }

            string label = FormatReportDisplayTitle(Path.GetFileNameWithoutExtension(resolved));
            string targetUrl = current != null
                ? current.BaseUrl + current.Views.RegisterFile(resolved, label, enableProbe: true)
                : new Uri(resolved).AbsoluteUri;
            OpenUrlInBrowser(targetUrl);
            return;
        }

        if (!string.IsNullOrWhiteSpace(url))
        {
            string candidate = url.Trim();
            if (candidate.StartsWith("/", StringComparison.Ordinal) && current != null)
            {
                candidate = current.BaseUrl + candidate;
            }

            if (Uri.TryCreate(candidate, UriKind.Absolute, out Uri parsed) &&
                (string.Equals(parsed.Host, "127.0.0.1", StringComparison.Ordinal) ||
                 string.Equals(parsed.Host, "localhost", StringComparison.OrdinalIgnoreCase)) &&
                current != null &&
                parsed.Port == current.Port)
            {
                OpenUrlInBrowser(candidate);
            }
        }
    }

    private string ResolveExistingReportPath(string rawPath)
    {
        if (string.IsNullOrWhiteSpace(rawPath))
        {
            return null;
        }

        string candidate = rawPath.Trim().Replace('/', '\\');
        if (Path.IsPathRooted(candidate) && File.Exists(candidate))
        {
            return Path.GetFullPath(candidate);
        }

        var roots = new List<string>();
        string focused = TryGetFocusedProjectPath();
        if (!string.IsNullOrWhiteSpace(focused))
        {
            string dir = Path.GetDirectoryName(focused);
            if (!string.IsNullOrWhiteSpace(dir)) roots.Add(dir);
        }

        foreach (IProject proj in LiveDesign.OpenProjects())
        {
            string dir = Path.GetDirectoryName(proj.DM_ProjectFullPath() ?? string.Empty);
            if (!string.IsNullOrWhiteSpace(dir) && !roots.Contains(dir, StringComparer.OrdinalIgnoreCase))
            {
                roots.Add(dir);
            }
        }

        foreach (string root in roots)
        {
            try
            {
                string combined = Path.GetFullPath(Path.Combine(root, candidate.TrimStart('\\')));
                if (File.Exists(combined))
                {
                    return combined;
                }
            }
            catch
            {
            }
        }

        return null;
    }

    private static void OpenFolderInExplorer(string folderPath)
    {
        try
        {
            if (string.IsNullOrWhiteSpace(folderPath))
            {
                return;
            }

            if (!Directory.Exists(folderPath))
            {
                Directory.CreateDirectory(folderPath);
            }

            Process.Start(new ProcessStartInfo(folderPath) { UseShellExecute = true });
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not open folder (" + folderPath + "): " + exception.Message);
        }
    }

    private static void OpenLogFile()
    {
        try
        {
            string logPath = ModuleLog.Path;
            string dir = Path.GetDirectoryName(logPath);
            if (!string.IsNullOrWhiteSpace(dir))
            {
                Directory.CreateDirectory(dir);
            }

            if (!File.Exists(logPath))
            {
                File.WriteAllText(logPath, string.Empty, new UTF8Encoding(false));
            }

            Process.Start(new ProcessStartInfo(logPath) { UseShellExecute = true });
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not open log file: " + exception.Message);
        }
    }

    private void ShowInAltiumFromPanel(string documentPath, IReadOnlyList<string> objectIds)
    {
        try
        {
            if (string.IsNullOrWhiteSpace(documentPath))
            {
                return;
            }

            if (objectIds != null && objectIds.Count > 0)
            {
                Selection.ShowDirect(client, documentPath, objectIds);
            }
            else
            {
                Selection.OpenDocumentDirect(client, documentPath);
            }
        }
        catch (Exception exception)
        {
            ModuleLog.Info("panel cross-probe failed: " + exception.Message);
        }
    }

    private TerminalProbeResult ExecuteTerminalProbe(TerminalProbeRequest request)
    {
        if (!string.IsNullOrWhiteSpace(request.ReportUrl))
        {
            return OpenTerminalReportLink(request.ReportUrl);
        }

        if (!string.IsNullOrWhiteSpace(request.ProjectPath))
        {
            (bool found, string summary, string projPath) = Selection.FocusProjectDirect(client, request.ProjectPath);
            return new TerminalProbeResult(found, summary, projPath);
        }

        if (!string.IsNullOrWhiteSpace(request.LibraryItem))
        {
            string lib = !string.IsNullOrWhiteSpace(request.LibraryPath) ? request.LibraryPath : request.DocumentPath;
            (bool found, string summary, string libPath) = Selection.ShowLibraryItemDirect(client, lib, request.LibraryItem, request.LibraryIsSymbol);
            return new TerminalProbeResult(found, summary, libPath);
        }

        if (!string.IsNullOrWhiteSpace(request.DocumentPath) && request.ObjectIds is { Count: > 0 })
        {
            (string path, List<string> shown) = Selection.ShowDirect(client, request.DocumentPath, request.ObjectIds);
            return new TerminalProbeResult(
                shown.Count > 0,
                shown.Count > 0
                    ? "Zoomed to " + shown.Count.ToString(CultureInfo.InvariantCulture) + " object(s) on " + Path.GetFileName(path)
                    : "Opened " + Path.GetFileName(path) + " (object not found)",
                path);
        }

        if (!string.IsNullOrWhiteSpace(request.Designator) && !string.IsNullOrWhiteSpace(request.Pin))
        {
            (bool found, string summary, string docPath) = Selection.ShowPinDirect(
                client,
                request.Designator,
                request.Pin,
                request.DocumentPath,
                request.TargetKind);
            return new TerminalProbeResult(found, summary, docPath);
        }

        if (request.Designators is { Count: > 0 })
        {
            (bool found, string summary, string docPath) = Selection.ShowDesignatorsDirect(
                client,
                request.Designators,
                request.DocumentPath,
                request.TargetKind);
            return new TerminalProbeResult(found, summary, docPath);
        }

        if (!string.IsNullOrWhiteSpace(request.Designator))
        {
            (bool found, string summary, string docPath) = Selection.ShowDesignatorDirect(
                client,
                request.Designator,
                request.DocumentPath,
                request.TargetKind);
            return new TerminalProbeResult(found, summary, docPath);
        }

        if (!string.IsNullOrWhiteSpace(request.Net))
        {
            string docPath = request.DocumentPath;
            if (string.IsNullOrWhiteSpace(docPath))
            {
                (string curPath, string curKind) = new LiveDesign(client).CurrentDocument();
                if (!string.IsNullOrWhiteSpace(curPath) &&
                    (string.Equals(curKind, "SCH", StringComparison.OrdinalIgnoreCase) ||
                     string.Equals(curKind, "PCB", StringComparison.OrdinalIgnoreCase)))
                {
                    docPath = curPath;
                }
            }

            if (!string.IsNullOrWhiteSpace(docPath))
            {
                (string path, int highlighted) = Selection.ShowNetDirect(client, docPath, request.Net);
                if (highlighted > 0)
                {
                    return new TerminalProbeResult(true, "Highlighted net " + request.Net + " on " + Path.GetFileName(path), path);
                }
            }

            // Fall back to searching open project schematics for the net name.
            foreach (IProject proj in LiveDesign.OpenProjects())
            {
                foreach (IDocument doc in LiveDesign.LogicalDocuments(proj))
                {
                    if (!string.Equals(doc.DM_DocumentKind(), "SCH", StringComparison.OrdinalIgnoreCase))
                    {
                        continue;
                    }

                    string p = doc.DM_FullPath();
                    if (string.IsNullOrWhiteSpace(p))
                    {
                        continue;
                    }

                    try
                    {
                        (string matchedPath, int highlighted) = Selection.ShowNetDirect(client, p, request.Net);
                        if (highlighted > 0)
                        {
                            return new TerminalProbeResult(true, "Highlighted net " + request.Net + " on " + Path.GetFileName(matchedPath), matchedPath);
                        }
                    }
                    catch
                    {
                    }
                }
            }

            return new TerminalProbeResult(false, "Net '" + request.Net + "' was not found in open schematic/PCB documents.");
        }

        if (!string.IsNullOrWhiteSpace(request.DocumentPath))
        {
            string opened = Selection.OpenDocumentDirect(client, request.DocumentPath);
            return new TerminalProbeResult(true, "Opened " + Path.GetFileName(opened), opened);
        }

        return new TerminalProbeResult(false, "Nothing to cross-probe.");
    }

    private TerminalProbeResult OpenTerminalReportLink(string rawTarget)
    {
        string target = (rawTarget ?? string.Empty).Trim();
        if (target.Length == 0)
        {
            return new TerminalProbeResult(false, "No report link provided.");
        }

        AgentMonkeyServer current;
        lock (gate)
        {
            current = server;
        }

        if (Uri.TryCreate(target, UriKind.Absolute, out Uri parsed) &&
            (string.Equals(parsed.Scheme, "http", StringComparison.OrdinalIgnoreCase) ||
             string.Equals(parsed.Scheme, "https", StringComparison.OrdinalIgnoreCase)))
        {
            bool isLoopback = string.Equals(parsed.Host, "127.0.0.1", StringComparison.Ordinal) ||
                string.Equals(parsed.Host, "localhost", StringComparison.OrdinalIgnoreCase);
            bool isOurPort = current != null && parsed.Port == current.Port;
            bool isAllowedPath = parsed.AbsolutePath.StartsWith("/views/", StringComparison.Ordinal) ||
                parsed.AbsolutePath.StartsWith("/docs/", StringComparison.Ordinal) ||
                string.Equals(parsed.AbsolutePath, "/llms.txt", StringComparison.Ordinal);
            if (!isLoopback || !isOurPort || !isAllowedPath)
            {
                return new TerminalProbeResult(false, "Only local Agent Monkey /views/, /docs/, and /llms.txt links open in WebView.");
            }

            bool isDocsLink = parsed.AbsolutePath.StartsWith("/docs/", StringComparison.Ordinal) ||
                string.Equals(parsed.AbsolutePath, "/llms.txt", StringComparison.Ordinal);
            string title = isDocsLink ? AgentMonkeyDocsDocument.TabCaption : "Agent Monkey Report";
            OpenWebViewUrl(target, title, isDocsRole: isDocsLink);
            return new TerminalProbeResult(true, "Opened " + parsed.AbsolutePath + " in Altium WebView", target);
        }

        string candidatePath = target.Replace('/', '\\');
        string resolvedFile = null;
        if (Path.IsPathRooted(candidatePath) && File.Exists(candidatePath))
        {
            resolvedFile = Path.GetFullPath(candidatePath);
        }
        else
        {
            string focused = LiveDesign.FocusedProjectPath();
            var searchRoots = new List<string>();
            if (!string.IsNullOrWhiteSpace(focused))
            {
                string dir = Path.GetDirectoryName(focused);
                if (!string.IsNullOrWhiteSpace(dir)) searchRoots.Add(dir);
            }

            foreach (IProject proj in LiveDesign.OpenProjects())
            {
                string dir = Path.GetDirectoryName(proj.DM_ProjectFullPath() ?? string.Empty);
                if (!string.IsNullOrWhiteSpace(dir) && !searchRoots.Contains(dir, StringComparer.OrdinalIgnoreCase))
                {
                    searchRoots.Add(dir);
                }
            }

            foreach (string root in searchRoots)
            {
                string combined = Path.GetFullPath(Path.Combine(root, candidatePath.TrimStart('\\')));
                if (File.Exists(combined))
                {
                    resolvedFile = combined;
                    break;
                }
            }
        }

        if (string.IsNullOrWhiteSpace(resolvedFile))
        {
            return new TerminalProbeResult(false, "HTML report not found: " + target);
        }

        string ext = Path.GetExtension(resolvedFile);
        if (!string.Equals(ext, ".html", StringComparison.OrdinalIgnoreCase) &&
            !string.Equals(ext, ".htm", StringComparison.OrdinalIgnoreCase))
        {
            return new TerminalProbeResult(false, "Only .html/.htm report files can open in Altium WebView.");
        }

        string reportTitle = Path.GetFileNameWithoutExtension(resolvedFile);
        OpenReportFileInWebView(resolvedFile, reportTitle);
        return new TerminalProbeResult(true, "Opened " + Path.GetFileName(resolvedFile) + " in Altium WebView", resolvedFile);
    }

    private string TryGetFocusedProjectPath()
    {
        try
        {
            IWorkspace ws = GlobalVars.DXPWorkSpace as IWorkspace;
            IProject focused = ws?.DM_FocusedProject();
            string path = focused?.DM_ProjectFullPath();
            if (!string.IsNullOrWhiteSpace(path) && Path.IsPathRooted(path))
            {
                return path;
            }
        }
        catch
        {
            // Ignore when Altium has no active workspace or focused project.
        }

        return null;
    }

    private static void OpenUrlInBrowser(string url)
    {
        try
        {
            Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
        }
        catch (Exception exception)
        {
            ModuleLog.Info("could not open URL in browser (" + url + "): " + exception.Message);
        }
    }

    private void ActivateWebViewDocument(AgentMonkeyDocsDocument document)
    {
        if (document == null || document.GetCount() == 0)
        {
            return;
        }

        IServerDocumentView view = document.GetView(0);
        if (view == null)
        {
            return;
        }

        client.ShowDocument(document);
        document.Focus();
        client.SetCurrentView(view);
    }

    private string DocsUrl()
    {
        AgentMonkeyServer current;
        lock (gate)
        {
            current = server;
        }

        if (current != null)
        {
            return current.BaseUrl + "/docs/index.html";
        }

        string docsDir = ResolveDocsDirectory();
        string indexPath = Path.Combine(docsDir, "index.html");
        if (File.Exists(indexPath))
        {
            return new Uri(indexPath).AbsoluteUri;
        }

        return "http://127.0.0.1:" + configuredPort.ToString(System.Globalization.CultureInfo.InvariantCulture) + "/docs/index.html";
    }

    private static string ResolveDocsDirectory()
    {
        string assemblyDir = Path.GetDirectoryName(typeof(AgentMonkeyServerModule).Assembly.Location) ?? string.Empty;
        return Path.Combine(assemblyDir, "docs");
    }

    /// <summary>What the panel shows, built from the module's current state.</summary>
    private PanelContent BuildPanelContent(bool includeReports)
    {
        cachedRenderedTheme = ReadThemeStringOnUiThread();

        AgentMonkeyServer current;
        string reason;
        int? fallbackPort;
        lock (gate)
        {
            current = server;
            reason = notServing;
            fallbackPort = fallbackFromPort;
        }

        int activePort = current?.Port ?? configuredPort;
        string baseUrl = "http://127.0.0.1:" + activePort.ToString(CultureInfo.InvariantCulture);
        string token = AccessToken.ReadFile(tokenPath);
        (string bridgePath, bool bridgeInstalled) = McpSettingsHelper.ResolveBridgePath();

        if (includeReports || !reportsCachePopulated)
        {
            RefreshReportsCache(current);
        }

        IReadOnlyList<InstanceRegistration> activeInstances = Array.Empty<InstanceRegistration>();
        try
        {
            activeInstances = instanceRegistry.ListActive(pruneStale: true);
        }
        catch
        {
        }

        var statusFields = new List<PanelField>
        {
            new PanelField("Server", current != null ? "Serving" : "NOT SERVING: " + reason),
        };
        if (current != null && fallbackPort.HasValue)
        {
            statusFields.Add(new PanelField(
                "Port fallback",
                "Port " + fallbackPort.Value.ToString(CultureInfo.InvariantCulture) +
                " was in use by another instance; serving on " + current.Port.ToString(CultureInfo.InvariantCulture)));
        }

        statusFields.Add(new PanelField("MCP endpoint", baseUrl + "/mcp"));
        statusFields.Add(new PanelField("JSON API", baseUrl + "/api/v1/ops/<operation>"));
        statusFields.Add(new PanelField("Docs", baseUrl + "/docs/"));
        if (activeInstances.Count > 1)
        {
            string summary = string.Join(
                "; ",
                activeInstances.Select(inst =>
                    ":" + inst.Port.ToString(CultureInfo.InvariantCulture) +
                    " (PID " + inst.Pid.ToString(CultureInfo.InvariantCulture) +
                    (inst.Pid == Environment.ProcessId ? ", this" : string.Empty) +
                    (string.IsNullOrWhiteSpace(inst.AltiumVersion) ? string.Empty : ", " + inst.AltiumVersion) +
                    ")"));
            statusFields.Add(new PanelField("Active instances", summary));
        }

        statusFields.Add(new PanelField("Version", ExtensionVersion()));
        statusFields.Add(new PanelField("Altium", HostVersion() + ", process " + Environment.ProcessId.ToString(CultureInfo.InvariantCulture)));
        statusFields.Add(new PanelField("Started", startedAtUtc.ToLocalTime().ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture)));
        statusFields.Add(new PanelField("Log file", ModuleLog.Path));

        return new PanelContent(
            statusFields,
            new[]
            {
                new PanelField("Local bridge", bridgeInstalled ? bridgePath : "Not installed yet (run install.ps1)."),
                new PanelField("Token", token != null ? "Present. Local stdio clients read it automatically." : "Missing. Run install.ps1 or open the Setup tab to create one."),
                new PanelField("Token file", tokenPath),
                new PanelField("Terminal settings", TerminalPromptStore.DefaultSettingsPath()),
            },
            activity.Snapshot(100),
            cachedReports,
            cachedReportsDir,
            cachedFocusedProjectName,
            cachedOpenProjectCount,
            setupNeedsAttention: !bridgeInstalled || token == null,
            isServing: current != null,
            activePort: activePort,
            fallbackFromPort: fallbackPort,
            notServingReason: current == null ? reason : null);
    }

    private void RefreshReportsCache(AgentMonkeyServer current)
    {
        string focusedProject = TryGetFocusedProjectPath();
        var projectPaths = new List<string>();
        if (!string.IsNullOrWhiteSpace(focusedProject))
        {
            projectPaths.Add(focusedProject);
        }

        try
        {
            foreach (IProject proj in LiveDesign.OpenProjects())
            {
                string path = proj.DM_ProjectFullPath();
                if (!string.IsNullOrWhiteSpace(path) &&
                    Path.IsPathRooted(path) &&
                    !projectPaths.Contains(path, StringComparer.OrdinalIgnoreCase))
                {
                    projectPaths.Add(path);
                }
            }
        }
        catch
        {
            // Ignore when Altium has no active workspace.
        }

        string reportsDir = null;
        if (!string.IsNullOrWhiteSpace(focusedProject))
        {
            try
            {
                reportsDir = ProjectReportsStore.GetReportsDirectory(focusedProject);
            }
            catch
            {
            }
        }
        else if (projectPaths.Count > 0)
        {
            try
            {
                reportsDir = ProjectReportsStore.GetReportsDirectory(projectPaths[0]);
            }
            catch
            {
            }
        }

        var sessionTitleBySavedPath = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        IReadOnlyList<RegisteredViewInfo> sessionViews = current != null
            ? current.Views.ListViews(maxCount: 50)
            : Array.Empty<RegisteredViewInfo>();
        foreach (RegisteredViewInfo view in sessionViews)
        {
            if (!string.IsNullOrWhiteSpace(view.SavedPath) && !string.IsNullOrWhiteSpace(view.Title))
            {
                sessionTitleBySavedPath[Path.GetFullPath(view.SavedPath)] = view.Title;
            }
        }

        bool multiProject = projectPaths.Count > 1;
        var seenPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var reportLinks = new List<PanelReportLink>();

        foreach (string projPath in projectPaths)
        {
            string projName = Path.GetFileName(projPath);
            try
            {
                foreach (SavedReportInfo saved in ProjectReportsStore.ListReports(projPath, maxCount: 50))
                {
                    string normFull = Path.GetFullPath(saved.FullPath);
                    if (!seenPaths.Add(normFull))
                    {
                        continue;
                    }

                    string displayTitle = sessionTitleBySavedPath.TryGetValue(normFull, out string friendlyTitle)
                        ? friendlyTitle
                        : FormatReportDisplayTitle(Path.GetFileNameWithoutExtension(saved.FileName));
                    string sizeText = FormatFileSize(saved.SizeBytes);
                    string subtitle = saved.LastWriteUtc.ToLocalTime().ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture) +
                        " · " + sizeText +
                        (multiProject && !string.IsNullOrWhiteSpace(projName) ? " · " + projName : string.Empty);
                    string tip = displayTitle + "\r\n" + saved.FullPath + "\r\n" + sizeText;
                    reportLinks.Add(new PanelReportLink(displayTitle, saved.FullPath, null, subtitle, saved.LastWriteUtc, projName, tip));
                }
            }
            catch
            {
                // Non-fatal if a project path cannot be inspected.
            }
        }

        if (current != null)
        {
            foreach (RegisteredViewInfo view in sessionViews)
            {
                if (!string.IsNullOrWhiteSpace(view.SavedPath))
                {
                    string normSaved = Path.GetFullPath(view.SavedPath);
                    if (seenPaths.Contains(normSaved))
                    {
                        continue;
                    }
                }

                string url = current.BaseUrl + view.RelativeUrl;
                string subtitle = "Session · " + view.CreatedAtUtc.ToLocalTime().ToString("HH:mm:ss", CultureInfo.InvariantCulture);
                string tip = view.Title + "\r\n" + url;
                reportLinks.Add(new PanelReportLink(view.Title, view.SavedPath, url, subtitle, view.CreatedAtUtc, null, tip));
            }
        }

        reportLinks.Sort((a, b) => b.TimestampUtc.CompareTo(a.TimestampUtc));
        if (reportLinks.Count > 50)
        {
            reportLinks.RemoveRange(50, reportLinks.Count - 50);
        }

        cachedReports = reportLinks;
        cachedReportsDir = reportsDir;
        cachedFocusedProjectName = !string.IsNullOrWhiteSpace(focusedProject) ? Path.GetFileName(focusedProject) : null;
        cachedOpenProjectCount = projectPaths.Count;
        reportsCachePopulated = true;
    }

    private static string FormatReportDisplayTitle(string stem)
    {
        if (string.IsNullOrWhiteSpace(stem))
        {
            return "Report";
        }

        return stem.Replace('-', ' ').Replace('_', ' ').Trim();
    }

    private static string FormatFileSize(long bytes)
    {
        if (bytes < 1024)
        {
            return bytes.ToString(CultureInfo.InvariantCulture) + " B";
        }

        if (bytes < 1024 * 1024)
        {
            return (bytes / 1024.0).ToString("0.#", CultureInfo.InvariantCulture) + " KB";
        }

        return (bytes / (1024.0 * 1024.0)).ToString("0.##", CultureInfo.InvariantCulture) + " MB";
    }

    private void StartServer()
    {
        if (permanentShutdown)
        {
            return;
        }

        lock (gate)
        {
            if (permanentShutdown || server != null)
            {
                return;
            }

            var identity = new ServerIdentity(ExtensionVersion(), HostVersion(), Environment.ProcessId, startedAtUtc);
            var operations = new Dictionary<string, HostOperation>(StringComparer.Ordinal);
            new ReadOperations(client, identity, () => server).Register(operations);
            ProjectLifecycleOperations.Register(operations, client);
            PreferencesOperations.Register(operations, client);
            ObjectEdits.Register(operations, client);
            AnnotateOperation.Register(operations, client);
            RepourPolygonsOperation.Register(operations, client);
            PcbRulesAndDrc.Register(operations, client);
            PcbClassesOperations.Register(operations, client);
            RoutingOperations.Register(operations, client);
            PcbLayerStackOperations.Register(operations, client);
            SchPcbCompareOperations.Register(operations, client, () => server, OpenWebViewUrl, () => panel.Refresh(includeReports: true));
            EcoOperations.Register(operations, client);
            BomOperations.Register(operations, client, () => server, OpenWebViewUrl, () => panel.Refresh(includeReports: true));
            ProjectSummaryOperations.Register(operations, client);
            CommentsAndHarnessOperations.Register(operations, client);
            ProjectMetadataOperations.Register(operations, client);
            StockLibraryOperations.Register(operations, client);
            A365ReadOperations.Register(operations, client);
            A365ProjectsAndVcsOperations.Register(operations, client);
            A365TasksAndLifecycleOperations.Register(operations, client);
            A365SyncAndVcsOperations.Register(operations, client);
            A365AuthoringAndReleasesOperations.Register(operations, client);
            OutJobOperations.Register(operations, client);
            MultiBoardSystemOperations.Register(operations, client, () => server, OpenWebViewUrl, () => panel.Refresh(includeReports: true));
            WebViewOperations.Register(operations, () => server, activity, OpenWebViewUrl, () => panel.Refresh(includeReports: true), () => panel.ShowMessages());
            new HostTestOperations(dispatcher, client, panel).Register(operations);
            var queue = new UiWorkQueue(new DispatcherUiInvoker(dispatcher), () => AltiumModalState.MainWindowIsDisabled(client));
            var offUiOperations = new Dictionary<string, AsyncOffUiOperation>(StringComparer.Ordinal);
            ReadOperations.RegisterOffUi(offUiOperations, client, queue, () => server);
            CaptureViewOperation.RegisterOffUi(offUiOperations, client, queue);
            AgentMonkeyServer created;
            try
            {
                created = new AgentMonkeyServer(new AgentMonkeyServerOptions(identity, operations, queue, () => AccessToken.ReadFile(tokenPath), ModuleLog.Info)
                {
                    Port = configuredPort,
                    AllowPortFallback = !portExplicitlyConfigured,
                    DocsDirectory = ResolveDocsDirectory(),
                    Activity = activity,
                    OffUiOperations = offUiOperations,
                    ViewProbe = (req, ct) => queue.RunAsync(() => WebViewOperations.ExecuteViewProbe(client, req), ct),
                    TerminalContext = ct => queue.RunAsync(ReadTerminalContextSnapshot, ct),
                    TerminalTheme = GetCachedTheme,
                    TerminalPopOut = sessionId => OpenAgentTerminalWindow(sessionId, forceNewWindow: true),
                    TerminalProbe = (req, ct) => queue.RunAsync(() => ExecuteTerminalProbe(req), ct),
                });
            }
            catch (Exception exception)
            {
                ModuleLog.Info("NOT SERVING: server could not be created: " + exception);
                notServing = "the server could not be created: " + exception.Message;
                panel.Refresh();
                return;
            }

            try
            {
                created.Start();
                server = created;
                stopped = false;
                fallbackFromPort = (!portExplicitlyConfigured && created.Port != configuredPort)
                    ? configuredPort
                    : (int?)null;
                try
                {
                    instanceRegistry.Register(identity, created.Port);
                }
                catch (Exception regEx)
                {
                    ModuleLog.Info("could not write instance registry entry: " + regEx.Message);
                }
            }
            catch (PortInUseException exception)
            {
                created.Dispose();
                fallbackFromPort = null;
                // Never a modal: it would hang a hidden-desktop session. The log, the panel and status.ps1 report this.
                ModuleLog.Info("NOT SERVING: " + exception.Message);
                notServing = exception.Message;
            }
            catch (Exception exception)
            {
                created.Dispose();
                fallbackFromPort = null;
                ModuleLog.Info("NOT SERVING: server failed to start: " + exception);
                notServing = "the server failed to start: " + exception.Message;
            }
        }

        panel.Refresh();
        ReconnectTerminalHostsAfterStart();
    }

    private void ReconnectTerminalHostsAfterStart()
    {
        AgentMonkeyServer current;
        lock (gate)
        {
            current = server;
        }

        if (current == null)
        {
            return;
        }

        try
        {
            panel?.EnsureTerminalBrowserLoaded();
            string popoutUrl = current.Terminal.BuildPageUrl(sessionId: null, popout: true);
            void NavigatePopouts()
            {
                foreach (AgentTerminalWindow window in terminalWindows.ToList())
                {
                    if (!string.Equals(window.CurrentUrl, popoutUrl, StringComparison.Ordinal))
                    {
                        window.NavigateTo(popoutUrl);
                    }
                }
            }

            if (dispatcher.CheckAccess())
            {
                NavigatePopouts();
            }
            else
            {
                dispatcher.BeginInvoke(new Action(NavigatePopouts));
            }
        }
        catch (Exception ex)
        {
            ModuleLog.Info("could not reconnect terminal hosts after server start: " + ex.Message);
        }
    }

    private void StopServer(string reason)
    {
        AgentMonkeyServer toDispose;
        lock (gate)
        {
            if (server == null)
            {
                return;
            }

            toDispose = server;
            server = null;
            fallbackFromPort = null;
            stopped = true;
            notServing = "stopped because " + reason;
            ModuleLog.Info("server stopped: " + reason);
        }

        try
        {
            instanceRegistry.Unregister(Environment.ProcessId);
        }
        catch
        {
        }

        try
        {
            toDispose.Dispose();
        }
        catch
        {
        }

        panel?.ResetTerminalBrowser();
        CloseAllTerminalWindows();
        CloseMcpSettingsWindow();
        if (!permanentShutdown)
        {
            panel?.Refresh();
        }
    }

    private void DisposeServerOnly(string reason)
    {
        AgentMonkeyServer toDispose;
        lock (gate)
        {
            if (server == null)
            {
                return;
            }

            toDispose = server;
            server = null;
            fallbackFromPort = null;
            stopped = true;
            notServing = "stopped because " + reason;
            ModuleLog.Info("server stopped: " + reason);
        }

        try
        {
            instanceRegistry.Unregister(Environment.ProcessId);
        }
        catch
        {
        }

        try
        {
            toDispose.Dispose();
        }
        catch
        {
        }
    }

    private void CloseMcpSettingsWindow()
    {
        try
        {
            void CloseIt()
            {
                lock (gate)
                {
                    if (server != null)
                    {
                        return;
                    }
                }

                McpSettingsWindow window = mcpSettingsWindow;
                mcpSettingsWindow = null;
                try
                {
                    window?.Close();
                }
                catch
                {
                }
            }

            if (dispatcher.CheckAccess())
            {
                CloseIt();
            }
            else if (!dispatcher.HasShutdownStarted)
            {
                dispatcher.BeginInvoke(new Action(CloseIt));
            }
        }
        catch
        {
        }
    }

    private void CloseAllTerminalWindows()
    {
        try
        {
            void CloseAll()
            {
                lock (gate)
                {
                    if (server != null)
                    {
                        return;
                    }
                }

                foreach (AgentTerminalWindow window in terminalWindows.ToList())
                {
                    try
                    {
                        window.Close();
                    }
                    catch
                    {
                    }
                }

                terminalWindows.Clear();
            }

            if (dispatcher.CheckAccess())
            {
                CloseAll();
            }
            else if (!dispatcher.HasShutdownStarted)
            {
                dispatcher.BeginInvoke(new Action(CloseAll));
            }
        }
        catch
        {
        }
    }

    private static string ExtensionVersion()
    {
        Assembly assembly = typeof(AgentMonkeyServerModule).Assembly;
        string informational = assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion ?? string.Empty;
        int plus = informational.IndexOf('+', StringComparison.Ordinal);
        return plus < 0 ? informational : informational.Substring(0, plus);
    }

    private static string HostVersion()
    {
        try
        {
            return Process.GetCurrentProcess().MainModule?.FileVersionInfo.ProductVersion ?? string.Empty;
        }
        catch
        {
            return string.Empty;
        }
    }

    /// <summary>Records which load context this module and its JSON dependencies came from.</summary>
    private static string DescribeLoadContext()
    {
        static string Where(Type type)
        {
            Assembly assembly = type.Assembly;
            return assembly.GetName().Name + " " + assembly.GetName().Version + " from " + assembly.Location +
                " in ALC '" + (AssemblyLoadContext.GetLoadContext(assembly)?.Name ?? "?") + "'";
        }

        return "version " + ExtensionVersion() + "; " + Where(typeof(AgentMonkeyServerModule)) + "; " +
            Where(typeof(System.Text.Json.JsonDocument)) + "; " + Where(typeof(AgentMonkey.Core.Json.ContractJson));
    }
}
