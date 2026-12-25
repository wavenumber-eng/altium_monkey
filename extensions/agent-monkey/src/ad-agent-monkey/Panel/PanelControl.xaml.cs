using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Forms.Integration;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using AgentMonkey.Altium;
using AgentMonkey.Altium.Docs;
using AgentMonkey.Altium.Panel;
using AgentMonkey.Core.Activity;
using DXP;
using RT_ClientServerInterface;
using AltiumButton = Altium.Controls.Wpf.Button;
using AltiumTextBlock = Altium.Controls.Wpf.TextBlock;
using UserControl = System.Windows.Controls.UserControl;

// Outside the AgentMonkey namespace: the XAML compiler writes Altium.Controls.Wpf
// without global::, and inside AgentMonkey that name would mean AgentMonkey.Altium.
namespace AgentMonkeyWpf;

/// <summary>
/// The unified Agent Monkey dockable panel: embedded multi-tab Agent Terminal,
/// live Messages/Activity feed, and Status &amp; Config with quick links to project-local reports.
/// </summary>
public partial class PanelControl : UserControl
{
    private static readonly Brush CardOuterBorderBrush = FreezeBrush(Color.FromArgb(64, 140, 150, 165));
    private static readonly Brush LevelErrorBrush = FreezeBrush(Color.FromRgb(0xE0, 0x57, 0x4A));
    private static readonly Brush LevelWarningBrush = FreezeBrush(Color.FromRgb(0xE5, 0xA9, 0x3B));
    private static readonly Brush LevelSuccessBrush = FreezeBrush(Color.FromRgb(0x45, 0xB8, 0x67));
    private static readonly Brush LevelInfoBrush = FreezeBrush(Color.FromRgb(0x52, 0x9C, 0xCC));
    private static readonly Brush FallbackBgBrush = FreezeBrush(Color.FromRgb(0x3B, 0x3D, 0x3D));

    private static readonly Brush DarkPrimaryFg = FreezeBrush(Color.FromRgb(0xEC, 0xEF, 0xF1));
    private static readonly Brush DarkMutedFg = FreezeBrush(Color.FromRgb(0xB0, 0xB6, 0xBC));
    private static readonly Brush DarkCardBg = FreezeBrush(Color.FromRgb(0x38, 0x3A, 0x3D));
    private static readonly Brush DarkCardBorder = FreezeBrush(Color.FromRgb(0x4D, 0x51, 0x56));
    private static readonly Brush DarkCodeBg = FreezeBrush(Color.FromRgb(0x22, 0x24, 0x26));
    private static readonly Brush DarkBtnBg = FreezeBrush(Color.FromRgb(0x46, 0x49, 0x4E));
    private static readonly Brush DarkAccentBg = FreezeBrush(Color.FromRgb(0x2B, 0x7D, 0xE9));
    private static readonly Brush DarkBadgeOkBg = FreezeBrush(Color.FromRgb(0x1E, 0x46, 0x2B));
    private static readonly Brush DarkBadgeOkFg = FreezeBrush(Color.FromRgb(0x7E, 0xE7, 0x87));
    private static readonly Brush DarkBadgeErrBg = FreezeBrush(Color.FromRgb(0x4E, 0x22, 0x22));
    private static readonly Brush DarkBadgeErrFg = FreezeBrush(Color.FromRgb(0xFF, 0x8B, 0x8B));

    private static readonly Brush LightPrimaryFg = FreezeBrush(Color.FromRgb(0x1F, 0x23, 0x28));
    private static readonly Brush LightMutedFg = FreezeBrush(Color.FromRgb(0x59, 0x63, 0x6E));
    private static readonly Brush LightCardBg = FreezeBrush(Color.FromRgb(0xFF, 0xFF, 0xFF));
    private static readonly Brush LightCardBorder = FreezeBrush(Color.FromRgb(0xD0, 0xD4, 0xD9));
    private static readonly Brush LightCodeBg = FreezeBrush(Color.FromRgb(0xF6, 0xF8, 0xFA));
    private static readonly Brush LightBtnBg = FreezeBrush(Color.FromRgb(0xEA, 0xEE, 0xF2));
    private static readonly Brush LightAccentBg = FreezeBrush(Color.FromRgb(0x09, 0x69, 0xDA));
    private static readonly Brush LightBadgeOkBg = FreezeBrush(Color.FromRgb(0xDA, 0xFB, 0xE1));
    private static readonly Brush LightBadgeOkFg = FreezeBrush(Color.FromRgb(0x11, 0x63, 0x29));
    private static readonly Brush LightBadgeErrBg = FreezeBrush(Color.FromRgb(0xFF, 0xEB, 0xE9));
    private static readonly Brush LightBadgeErrFg = FreezeBrush(Color.FromRgb(0xCF, 0x22, 0x2E));

    private readonly IClient client;
    private readonly Func<bool, PanelContent> content;
    private readonly PanelActions actions;
    private readonly HashSet<string> seenAlertMessageIds = new HashSet<string>(StringComparer.Ordinal);
    private string activeFilter = "all";
    private string currentReportsDirectory;
    private IReadOnlyList<ActivityEntry> latestMessages = Array.Empty<ActivityEntry>();
    private Brush currentPrimaryFg = DarkPrimaryFg;
    private Brush currentMutedFg = DarkMutedFg;
    private McpSettingsSnapshot currentSetupSnapshot;
    private bool setupTokenRevealed;
    private bool setupClientsRunning;
    private bool lastServerServing;
    private string lastNotServingReason;

    private IExternalForm terminalBrowserForm;
    private ExternalFormComponent terminalBrowserHost;
    private IHTMLViewExternalForm terminalHtmlView;
    private WindowsFormsHost terminalWinFormsHost;
    private System.Windows.Forms.Panel terminalHostPanel;
    private IntPtr terminalHostHandle;
    private string terminalLoadedUrl;
    private bool terminalInitialized;
    private bool terminalResetting;
    private bool controlDisposed;
    private bool handleRecoveryQueued;
    private Rect lastOverlayRect = Rect.Empty;

    internal PanelControl(Func<bool, PanelContent> content, PanelActions actions = null, IClient client = null)
    {
        this.client = client;
        this.content = content;
        this.actions = actions ?? new PanelActions();
        InitializeComponent();
        ApplyThemeBrushes(SafeIsLightTheme());
        Refresh(includeReports: true);
        TabsHostGrid.SizeChanged += (_, _) =>
        {
            UpdateTerminalOverlayBounds();
            UpdateTabStripOverlayVisibility();
        };
        SetupTab.SizeChanged += (_, _) => UpdateTabStripOverlayVisibility();
        TerminalTabSlot.SizeChanged += (_, _) => UpdateTerminalOverlayBounds();
        TerminalTabSlot.LayoutUpdated += OnTerminalTabSlotLayoutUpdated;
        Loaded += (_, _) =>
        {
            if (controlDisposed) return;
            ApplyThemeBrushes(SafeIsLightTheme());
            UpdateTerminalOverlayBounds();
            UpdateTabStripOverlayVisibility();
            if (ReferenceEquals(Tabs.SelectedItem, TerminalTab))
            {
                EnsureTerminalBrowserLoaded();
            }
        };
        IsVisibleChanged += (_, _) =>
        {
            if (controlDisposed) return;
            if (IsVisible)
            {
                Refresh(includeReports: ReferenceEquals(Tabs.SelectedItem, ReportsTab));
                UpdateTerminalOverlayBounds();
                UpdateTabStripOverlayVisibility();
                if (ReferenceEquals(Tabs.SelectedItem, TerminalTab))
                {
                    EnsureTerminalBrowserLoaded();
                }
            }
            else
            {
                TerminalOverlay.Visibility = Visibility.Hidden;
            }
        };
        // Do not reset the embedded browser on Unloaded: Altium's dock/undock/reparent
        // transitions raise Unloaded transiently. Lifetime disposal is owned by
        // AgentMonkeyPanelForm (Dispose -> DisposeControl; OnFormClosed -> ResetTerminalBrowser)
        // and AgentMonkeyServerModule.StopServer.
    }

    internal void DisposeControl()
    {
        if (controlDisposed)
        {
            return;
        }

        controlDisposed = true;
        try
        {
            TerminalTabSlot.LayoutUpdated -= OnTerminalTabSlotLayoutUpdated;
        }
        catch
        {
        }

        ResetTerminalBrowser();
    }

    private void OnTerminalTabSlotLayoutUpdated(object sender, EventArgs e)
    {
        if (!controlDisposed)
        {
            UpdateTerminalOverlayBounds();
        }
    }

    internal void SelectTerminalTab()
    {
        if (controlDisposed)
        {
            return;
        }

        Tabs.SelectedItem = TerminalTab;
        Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(UpdateTerminalOverlayBounds));
        EnsureTerminalBrowserLoaded();
    }

    internal void SelectMessagesTab()
    {
        if (controlDisposed)
        {
            return;
        }

        Tabs.SelectedItem = MessagesTab;
        MarkAlertsRead(latestMessages);
        Refresh(includeReports: false);
    }

    internal void SelectSetupTab()
    {
        if (controlDisposed)
        {
            return;
        }

        Tabs.SelectedItem = SetupTab;
        Refresh(includeReports: false);
    }

    internal void EnsureTerminalBrowserLoaded(bool onlyIfVisible = false)
    {
        if (controlDisposed)
        {
            return;
        }

        UpdateTerminalOverlayBounds();
        string url = SafeGetTerminalUrl();
        if (terminalInitialized && !IsTerminalBrowserAlive())
        {
            ModuleLog.Info("PanelControl embedded terminal browser host handle lost; recovering.");
            ResetTerminalBrowser();
        }

        if (!terminalInitialized)
        {
            if (onlyIfVisible && (!IsVisible || !ReferenceEquals(Tabs.SelectedItem, TerminalTab)))
            {
                return;
            }

            InitializeTerminalBrowser(url);
            return;
        }

        if (terminalHtmlView != null &&
            !string.IsNullOrWhiteSpace(url) &&
            !string.Equals(terminalLoadedUrl, url, StringComparison.Ordinal))
        {
            try
            {
                terminalHtmlView.NavigateTo(url);
                terminalLoadedUrl = url;
            }
            catch (Exception ex)
            {
                ModuleLog.Info("PanelControl terminal NavigateTo failed (" + ex.Message + "); recreating embedded browser.");
                ResetTerminalBrowser();
                InitializeTerminalBrowser(url);
            }
        }
    }

    internal void VerifyTerminalBrowserAlive()
    {
        if (controlDisposed || !terminalInitialized || IsTerminalBrowserAlive())
        {
            return;
        }

        ModuleLog.Info("PanelControl detected dead embedded terminal browser host; recovering.");
        ResetTerminalBrowser();
        if (IsVisible && ReferenceEquals(Tabs.SelectedItem, TerminalTab))
        {
            EnsureTerminalBrowserLoaded();
        }
    }

    private bool IsTerminalBrowserAlive()
    {
        if (controlDisposed || !terminalInitialized || terminalHtmlView == null || terminalWinFormsHost == null || terminalHostPanel == null)
        {
            return false;
        }

        try
        {
            if (terminalHostPanel.IsDisposed || terminalHostPanel.Disposing)
            {
                return false;
            }

            if (terminalHostHandle != IntPtr.Zero && !terminalHostPanel.IsHandleCreated)
            {
                return false;
            }

            if (terminalHostPanel.IsHandleCreated)
            {
                IntPtr currentHandle = terminalHostPanel.Handle;
                if (!IsWindow(currentHandle) || (terminalHostHandle != IntPtr.Zero && currentHandle != terminalHostHandle))
                {
                    return false;
                }
            }

            return true;
        }
        catch
        {
            return false;
        }
    }

    internal void ResetTerminalBrowser()
    {
        if (!terminalInitialized &&
            terminalBrowserForm == null &&
            terminalBrowserHost == null &&
            terminalWinFormsHost == null &&
            terminalHostPanel == null)
        {
            return;
        }

        terminalResetting = true;
        try
        {
            terminalInitialized = false;
            terminalLoadedUrl = null;
            terminalHostHandle = IntPtr.Zero;

            if (terminalHostPanel != null)
            {
                try
                {
                    terminalHostPanel.HandleCreated -= OnTerminalHostHandleCreated;
                }
                catch
                {
                }
            }

            DisposeTerminalBrowserObjects(terminalBrowserForm, terminalBrowserHost, terminalWinFormsHost);

            terminalBrowserForm = null;
            terminalBrowserHost = null;
            terminalHtmlView = null;
            terminalWinFormsHost = null;
            terminalHostPanel = null;
            TerminalBrowserContainer.Child = null;
        }
        finally
        {
            terminalResetting = false;
        }
    }

    private static void DisposeTerminalBrowserObjects(
        IExternalForm form,
        ExternalFormComponent host,
        WindowsFormsHost winFormsHost)
    {
        try
        {
            (form as INavigatorView)?.Close();
        }
        catch
        {
        }

        try
        {
            host?.SetExternalForm(null);
        }
        catch
        {
        }

        try
        {
            winFormsHost?.Dispose();
        }
        catch
        {
        }
    }

    private void InitializeTerminalBrowser(string url)
    {
        if (string.IsNullOrWhiteSpace(url))
        {
            ShowServerNotRunningFallback(SafeGetNotServingReason());
            return;
        }

        if (client == null)
        {
            ShowBrowserUnavailableFallback("Altium client host is unavailable.", url);
            return;
        }

        IExternalForm createdForm = null;
        ExternalFormComponent createdHost = null;
        WindowsFormsHost createdWinFormsHost = null;
        System.Windows.Forms.Panel createdPanel = null;

        try
        {
            createdForm = WebAppHostBrowserFactory.CreateSimpleBrowserForm(client, out string reason);
            if (createdForm == null)
            {
                ShowBrowserUnavailableFallback(reason, url);
                return;
            }

            bool light = SafeIsLightTheme();
            createdPanel = new System.Windows.Forms.Panel
            {
                Dock = System.Windows.Forms.DockStyle.Fill,
                BackColor = light
                    ? System.Drawing.Color.FromArgb(0xEC, 0xEE, 0xEF)
                    : System.Drawing.Color.FromArgb(0x33, 0x36, 0x36),
            };
            createdPanel.HandleCreated += OnTerminalHostHandleCreated;

            createdWinFormsHost = new WindowsFormsHost { Child = createdPanel };
            TerminalFallbackPanel.Visibility = Visibility.Collapsed;
            TerminalBrowserContainer.Visibility = Visibility.Visible;
            TerminalBrowserContainer.Child = createdWinFormsHost;

            createdHost = new ExternalFormComponent(createdPanel);
            createdHost.SetExternalForm(createdForm);
            var createdHtmlView = createdForm as IHTMLViewExternalForm;

            if (createdHtmlView == null)
            {
                createdPanel.HandleCreated -= OnTerminalHostHandleCreated;
                DisposeTerminalBrowserObjects(createdForm, createdHost, createdWinFormsHost);
                TerminalBrowserContainer.Child = null;
                ShowBrowserUnavailableFallback("WebAppHost form does not expose IHTMLViewExternalForm.", url);
                return;
            }

            createdHtmlView.NavigateTo(url);

            terminalBrowserForm = createdForm;
            terminalBrowserHost = createdHost;
            terminalHtmlView = createdHtmlView;
            terminalWinFormsHost = createdWinFormsHost;
            terminalHostPanel = createdPanel;
            terminalHostHandle = createdPanel.IsHandleCreated ? createdPanel.Handle : IntPtr.Zero;
            terminalLoadedUrl = url;
            terminalInitialized = true;
            UpdateTerminalOverlayBounds();
        }
        catch (Exception ex)
        {
            if (createdPanel != null)
            {
                try
                {
                    createdPanel.HandleCreated -= OnTerminalHostHandleCreated;
                }
                catch
                {
                }
            }

            DisposeTerminalBrowserObjects(createdForm, createdHost, createdWinFormsHost);
            TerminalBrowserContainer.Child = null;
            ModuleLog.Info("PanelControl failed to initialize embedded terminal browser: " + ex);
            ShowBrowserUnavailableFallback(ex.Message, url);
        }
    }

    private void OnTerminalHostHandleCreated(object sender, EventArgs e)
    {
        if (controlDisposed || terminalResetting || !terminalInitialized || !ReferenceEquals(sender, terminalHostPanel))
        {
            return;
        }

        IntPtr newHandle;
        try
        {
            newHandle = terminalHostPanel.Handle;
        }
        catch
        {
            return;
        }

        if (terminalHostHandle == IntPtr.Zero)
        {
            terminalHostHandle = newHandle;
            return;
        }

        if (newHandle != terminalHostHandle)
        {
            IntPtr oldHandle = terminalHostHandle;
            terminalHostHandle = newHandle;
            ModuleLog.Info("PanelControl terminal host HWND recreated (0x" + oldHandle.ToString("X") + " -> 0x" + newHandle.ToString("X") + "); reloading embedded browser.");
            if (handleRecoveryQueued)
            {
                return;
            }

            handleRecoveryQueued = true;
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
            {
                handleRecoveryQueued = false;
                if (!controlDisposed && !terminalResetting)
                {
                    ResetTerminalBrowser();
                    EnsureTerminalBrowserLoaded(onlyIfVisible: true);
                }
            }));
        }
    }

    private void UpdateTerminalOverlayBounds()
    {
        if (controlDisposed || !IsVisible || !ReferenceEquals(Tabs.SelectedItem, TerminalTab))
        {
            // Keep Visibility.Hidden (never Collapsed) so the native Win32 child HWND is
            // hidden via SW_HIDE without collapsing WebView2/xterm.js to 0x0.
            TerminalOverlay.Visibility = Visibility.Hidden;
            return;
        }

        if (!TerminalTabSlot.IsLoaded ||
            TerminalTabSlot.ActualWidth < 1 ||
            TerminalTabSlot.ActualHeight < 1 ||
            TabsHostGrid.ActualWidth < 1 ||
            TabsHostGrid.ActualHeight < 1)
        {
            TerminalOverlay.Visibility = Visibility.Hidden;
            return;
        }

        try
        {
            // Translate relative to TabsHostGrid so the Win32 WebView2 HWND stays strictly inside TerminalTabSlot below the tab strip.
            Point topLeft = TerminalTabSlot.TranslatePoint(new Point(0, 0), TabsHostGrid);
            double x = Math.Floor(Math.Max(0, Math.Min(topLeft.X, TabsHostGrid.ActualWidth)));
            double y = Math.Floor(Math.Max(0, Math.Min(topLeft.Y, TabsHostGrid.ActualHeight)));
            double w = Math.Ceiling(Math.Max(0, Math.Min(TerminalTabSlot.ActualWidth, TabsHostGrid.ActualWidth - x)));
            double h = Math.Ceiling(Math.Max(0, Math.Min(TerminalTabSlot.ActualHeight, TabsHostGrid.ActualHeight - y)));
            if (w < 1 || h < 1)
            {
                TerminalOverlay.Visibility = Visibility.Hidden;
                return;
            }

            var next = new Rect(x, y, w, h);
            if (lastOverlayRect.IsEmpty ||
                Math.Abs(next.X - lastOverlayRect.X) > 0.5 ||
                Math.Abs(next.Y - lastOverlayRect.Y) > 0.5 ||
                Math.Abs(next.Width - lastOverlayRect.Width) > 0.5 ||
                Math.Abs(next.Height - lastOverlayRect.Height) > 0.5)
            {
                lastOverlayRect = next;
                TerminalOverlay.Margin = new Thickness(x, y, 0, 0);
                TerminalOverlay.Width = w;
                TerminalOverlay.Height = h;
            }

            TerminalOverlay.Visibility = Visibility.Visible;
        }
        catch
        {
        }
    }

    private void ShowServerNotRunningFallback(string reason)
    {
        ApplyThemeBrushes(SafeIsLightTheme());
        TerminalBrowserContainer.Visibility = Visibility.Collapsed;
        TerminalFallbackPanel.Visibility = Visibility.Visible;
        TerminalFallbackTitle.Text = "Agent Monkey Server Not Running";
        string effectiveReason = !string.IsNullOrWhiteSpace(reason) ? reason : lastNotServingReason;
        TerminalFallbackDetail.Text = string.IsNullOrWhiteSpace(effectiveReason)
            ? "Agent Monkey's loopback server is not running. Click Retry Server to start it without restarting Altium."
            : effectiveReason + "\r\n\r\nClose any conflicting process or click Retry Server.";
        FallbackRetryServerButton.Visibility = Visibility.Visible;
        FallbackReloadTerminalButton.Visibility = Visibility.Collapsed;
        FallbackOpenBrowserButton.Visibility = Visibility.Collapsed;
        UpdateTerminalOverlayBounds();
    }

    private void ShowBrowserUnavailableFallback(string reason, string url)
    {
        ApplyThemeBrushes(SafeIsLightTheme());
        TerminalBrowserContainer.Visibility = Visibility.Collapsed;
        TerminalFallbackPanel.Visibility = Visibility.Visible;
        TerminalFallbackTitle.Text = "Agent Terminal";
        TerminalFallbackDetail.Text = "Altium's embedded WebAppHost browser is unavailable (" +
            (string.IsNullOrWhiteSpace(reason) ? "unknown reason" : reason) +
            ")." +
            (string.IsNullOrWhiteSpace(url) ? string.Empty : "\r\n\r\nURL: " + url);
        FallbackRetryServerButton.Visibility = Visibility.Collapsed;
        FallbackReloadTerminalButton.Visibility = Visibility.Visible;
        FallbackOpenBrowserButton.Visibility = string.IsNullOrWhiteSpace(url) ? Visibility.Collapsed : Visibility.Visible;
        UpdateTerminalOverlayBounds();
    }

    private void OnRetryServerClick(object sender, RoutedEventArgs e)
    {
        actions.RetryStartServer?.Invoke();
        Refresh(includeReports: false);
        if (!string.IsNullOrWhiteSpace(SafeGetTerminalUrl()) && ReferenceEquals(Tabs.SelectedItem, TerminalTab))
        {
            ResetTerminalBrowser();
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(UpdateTerminalOverlayBounds));
            EnsureTerminalBrowserLoaded();
        }
    }

    private void OnReloadTerminalClick(object sender, RoutedEventArgs e)
    {
        ResetTerminalBrowser();
        Tabs.SelectedItem = TerminalTab;
        Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(UpdateTerminalOverlayBounds));
        EnsureTerminalBrowserLoaded();
    }

    private void OnCompactStatusClick(object sender, MouseButtonEventArgs e)
    {
        Tabs.SelectedItem = StatusTab;
        Refresh(includeReports: false);
    }

    private void UpdateTabStripOverlayVisibility()
    {
        if (controlDisposed || TabStripRightOverlay == null || TabsHostGrid == null)
        {
            return;
        }

        double availableWidth = TabsHostGrid.ActualWidth;
        if (availableWidth < 1)
        {
            return;
        }

        double tabsRight = 0;
        bool anyWrapped = false;
        foreach (TabItem tab in Tabs.Items.OfType<TabItem>())
        {
            if (!tab.IsLoaded || tab.ActualWidth <= 0)
            {
                continue;
            }

            try
            {
                Point topLeft = tab.TranslatePoint(new Point(0, 0), TabsHostGrid);
                if (topLeft.Y > 10)
                {
                    anyWrapped = true;
                    break;
                }

                Point rightEdge = tab.TranslatePoint(new Point(tab.ActualWidth, 0), TabsHostGrid);
                if (rightEdge.X > tabsRight)
                {
                    tabsRight = rightEdge.X;
                }
            }
            catch
            {
            }
        }

        if (anyWrapped)
        {
            TabStripRightOverlay.Visibility = Visibility.Hidden;
            return;
        }

        if (tabsRight <= 0)
        {
            TabStripRightOverlay.Visibility = availableWidth >= 430 ? Visibility.Visible : Visibility.Hidden;
            return;
        }

        double overlayWidth = Math.Max(TabStripRightOverlay.DesiredSize.Width, TabStripRightOverlay.ActualWidth);
        if (overlayWidth <= 0)
        {
            TabStripRightOverlay.Measure(new Size(double.PositiveInfinity, 24));
            overlayWidth = TabStripRightOverlay.DesiredSize.Width;
        }

        bool fits = (tabsRight + overlayWidth + 12) <= availableWidth;
        TabStripRightOverlay.Visibility = fits ? Visibility.Visible : Visibility.Hidden;
    }

    private void OnTabSelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!ReferenceEquals(e.OriginalSource, Tabs))
        {
            return;
        }

        UpdateTerminalOverlayBounds();
        if (ReferenceEquals(Tabs.SelectedItem, TerminalTab))
        {
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(UpdateTerminalOverlayBounds));
            EnsureTerminalBrowserLoaded();
        }
        else if (ReferenceEquals(Tabs.SelectedItem, ReportsTab))
        {
            Refresh(includeReports: true);
        }
        else if (ReferenceEquals(Tabs.SelectedItem, MessagesTab))
        {
            MarkAlertsRead(latestMessages);
            Refresh(includeReports: false);
        }
        else if (ReferenceEquals(Tabs.SelectedItem, StatusTab) || ReferenceEquals(Tabs.SelectedItem, SetupTab))
        {
            Refresh(includeReports: false);
        }
    }

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool IsWindow(IntPtr hWnd);

    private void OnOpenTerminalInBrowserClick(object sender, RoutedEventArgs e)
    {
        string url = SafeGetTerminalUrl();
        if (string.IsNullOrWhiteSpace(url))
        {
            return;
        }

        try
        {
            Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
        }
        catch (Exception ex)
        {
            ModuleLog.Info("PanelControl terminal browser fallback failed: " + ex.Message);
        }
    }

    private string SafeGetTerminalUrl()
    {
        try
        {
            return actions.GetTerminalUrl?.Invoke() ?? string.Empty;
        }
        catch
        {
            return string.Empty;
        }
    }

    private string SafeGetNotServingReason()
    {
        try
        {
            return actions.GetNotServingReason?.Invoke() ?? lastNotServingReason ?? string.Empty;
        }
        catch
        {
            return lastNotServingReason ?? string.Empty;
        }
    }

    private bool SafeIsLightTheme()
    {
        try
        {
            return actions.IsLightTheme?.Invoke() ?? false;
        }
        catch
        {
            return false;
        }
    }

    private void OnOpenDocsClick(object sender, RoutedEventArgs e) => actions.OpenDocs?.Invoke();

    private void OnOpenDocsBrowserClick(object sender, RoutedEventArgs e) => actions.OpenDocsInBrowser?.Invoke();

    private async void OnSetupClientsClick(object sender, RoutedEventArgs e)
    {
        if (setupClientsRunning || currentSetupSnapshot == null)
        {
            return;
        }

        string scriptPath = currentSetupSnapshot.SetupClientsScriptPath;
        if (string.IsNullOrWhiteSpace(scriptPath))
        {
            ShowSetupOutput("Could not locate setup-clients.ps1. Re-run install.ps1 from the Agent Monkey folder.");
            return;
        }

        setupClientsRunning = true;
        SetupClientsButton.IsEnabled = false;
        SetupClientsButton.Content = "Configuring...";
        ShowSetupOutput("Registering local AI clients via stdio bridge...");

        try
        {
            string bridge = currentSetupSnapshot.BridgeInstalled ? currentSetupSnapshot.BridgePath : null;
            (int exitCode, string output) = await Task.Run(() =>
                McpSettingsHelper.RunSetupClientsAsync(scriptPath, bridge, CancellationToken.None));

            string header = exitCode == 0
                ? "Local AI clients configured (stdio bridge \u2014 zero tokens in client configs):"
                : "Client setup exited with code " + exitCode + ":";
            ShowSetupOutput(string.IsNullOrWhiteSpace(output) ? header : header + "\n\n" + output);
        }
        catch (Exception ex)
        {
            ShowSetupOutput("Client setup failed: " + ex.Message);
        }
        finally
        {
            setupClientsRunning = false;
            SetupClientsButton.Content = "Setup Local AI Clients";
            SetupClientsButton.IsEnabled = true;
            Refresh(includeReports: false);
        }
    }

    private void OnCopyStdioConfigClick(object sender, RoutedEventArgs e)
    {
        if (currentSetupSnapshot == null)
        {
            return;
        }

        string json = McpSettingsHelper.BuildStdioMcpJson(currentSetupSnapshot.BridgePath);
        try
        {
            Clipboard.SetText(json);
            ShowSetupOutput("Copied local stdio MCP JSON config to clipboard:\n\n" + json);
        }
        catch (Exception ex)
        {
            ShowSetupOutput("Clipboard unavailable: " + ex.Message + "\n\n" + json);
        }
    }

    private void OnRefreshSetupClick(object sender, RoutedEventArgs e)
    {
        SetupTokenFeedbackText.Text = string.Empty;
        Refresh(includeReports: false);
    }

    private void OnRevealTokenClick(object sender, RoutedEventArgs e)
    {
        setupTokenRevealed = !setupTokenRevealed;
        UpdateSetupTokenDisplay();
    }

    private void OnCopyTokenClick(object sender, RoutedEventArgs e)
    {
        if (currentSetupSnapshot == null || string.IsNullOrEmpty(currentSetupSnapshot.Token))
        {
            return;
        }

        TryCopySetupText(currentSetupSnapshot.Token, "Bearer token copied to clipboard.");
    }

    private void OnRotateTokenClick(object sender, RoutedEventArgs e)
    {
        if (currentSetupSnapshot == null)
        {
            return;
        }

        try
        {
            McpSettingsHelper.RotateTokenAtomically(currentSetupSnapshot.TokenPath);
            Refresh(includeReports: false);
            actions.OnTokenRotated?.Invoke();
            SetupTokenFeedbackText.Text = "Token rotated with strict user-only ACL. Local stdio clients reload it automatically.";
        }
        catch (Exception ex)
        {
            SetupTokenFeedbackText.Text = "Could not rotate token: " + ex.Message;
        }
    }

    private void OnCopySshClick(object sender, RoutedEventArgs e)
    {
        if (currentSetupSnapshot == null)
        {
            return;
        }

        TryCopySetupText(
            McpSettingsHelper.BuildSshTunnelCommand(currentSetupSnapshot.Port),
            "SSH tunnel command copied to clipboard.");
    }

    private void OnCopyMcpConfigClick(object sender, RoutedEventArgs e)
    {
        if (currentSetupSnapshot == null || string.IsNullOrEmpty(currentSetupSnapshot.Token))
        {
            return;
        }

        TryCopySetupText(
            McpSettingsHelper.BuildRemoteMcpJson(currentSetupSnapshot.McpUrl, currentSetupSnapshot.Token),
            "HTTP MCP JSON config (with Bearer token) copied to clipboard.");
    }

    private void TryCopySetupText(string text, string confirmation)
    {
        try
        {
            Clipboard.SetText(text);
            SetupTokenFeedbackText.Text = confirmation;
        }
        catch (Exception ex)
        {
            SetupTokenFeedbackText.Text = "Clipboard unavailable: " + ex.Message;
        }
    }

    private void ShowSetupOutput(string text)
    {
        SetupOutputBox.Text = text;
        SetupOutputBox.Visibility = Visibility.Visible;
    }

    private void OnOpenReportsFolderClick(object sender, RoutedEventArgs e)
    {
        if (!string.IsNullOrWhiteSpace(currentReportsDirectory))
        {
            actions.OpenFolder?.Invoke(currentReportsDirectory);
        }
    }

    private void OnOpenLogClick(object sender, RoutedEventArgs e) => actions.OpenLog?.Invoke();

    private void OnClearMessagesClick(object sender, RoutedEventArgs e)
    {
        seenAlertMessageIds.Clear();
        actions.ClearMessages?.Invoke();
        Refresh(includeReports: false);
    }

    private void OnRefreshClick(object sender, RoutedEventArgs e) => Refresh(includeReports: true);

    private void OnRefreshReportsClick(object sender, RoutedEventArgs e) => Refresh(includeReports: true);

    private void OnFilterAllClick(object sender, RoutedEventArgs e) => SetFilter("all");

    private void OnFilterAgentClick(object sender, RoutedEventArgs e) => SetFilter("message");

    private void OnFilterActivityClick(object sender, RoutedEventArgs e) => SetFilter("activity");

    private void OnFilterWarnClick(object sender, RoutedEventArgs e) => SetFilter("warn");

    private void SetFilter(string filter)
    {
        activeFilter = filter;
        Refresh(includeReports: false);
    }

    internal IReadOnlyList<string> TabCaptions =>
        Tabs.Items.OfType<TabItem>().Select(tab => tab.Header as string ?? string.Empty).ToList();

    /// <summary>The Status section's lines, read back from what the panel shows.</summary>
    internal IReadOnlyList<PanelField> StatusShown => Shown(StatusFields);

    /// <summary>The Config section's lines, read back from what the panel shows.</summary>
    internal IReadOnlyList<PanelField> ConfigShown => Shown(ConfigFields);

    /// <summary>Shows the module's current content. Runs on the UI thread.</summary>
    internal void Refresh(bool includeReports = false)
    {
        if (controlDisposed)
        {
            return;
        }

        bool rescanReports = includeReports || ReferenceEquals(Tabs.SelectedItem, ReportsTab);
        PanelContent current = content(rescanReports);
        bool isLight = SafeIsLightTheme();
        ApplyThemeBrushes(isLight);
        SyncTerminalHostBackground(isLight);
        currentReportsDirectory = current.ReportsDirectory;
        lastServerServing = current.IsServing;
        lastNotServingReason = current.NotServingReason;

        OpenReportsFolderButton.IsEnabled = !string.IsNullOrWhiteSpace(currentReportsDirectory);
        OpenReportsFolderButton.ToolTip = !string.IsNullOrWhiteSpace(currentReportsDirectory)
            ? "Open " + currentReportsDirectory + " in Explorer"
            : "Focus or open a project to open its .agent_monkey/reports folder";

        RetryServerStatusButton.Visibility = current.IsServing ? Visibility.Collapsed : Visibility.Visible;

        string mcpUrl = current.Status?.FirstOrDefault(f => string.Equals(f.Label, "MCP endpoint", StringComparison.OrdinalIgnoreCase))?.Value;
        PanelHeaderDot.Fill = current.IsServing ? LevelSuccessBrush : LevelErrorBrush;
        if (current.IsServing)
        {
            string portText = ":" + current.ActivePort.ToString(CultureInfo.InvariantCulture);
            PanelHeaderStatus.Text = portText;
            CompactStatusChip.ToolTip = current.FallbackFromPort.HasValue
                ? "Port " + current.FallbackFromPort.Value.ToString(CultureInfo.InvariantCulture) +
                  " was in use by another instance; serving on " + current.ActivePort.ToString(CultureInfo.InvariantCulture) +
                  (string.IsNullOrWhiteSpace(mcpUrl) ? string.Empty : " (" + mcpUrl + ")") +
                  ". Click to open Status tab."
                : "Agent Monkey \u00B7 Serving on " + portText +
                  (string.IsNullOrWhiteSpace(mcpUrl) ? string.Empty : " (" + mcpUrl + ")") +
                  ". Click to open Status tab.";
        }
        else
        {
            PanelHeaderStatus.Text = "Not serving";
            CompactStatusChip.ToolTip = "Agent Monkey \u00B7 Not serving" +
                (string.IsNullOrWhiteSpace(current.NotServingReason) ? string.Empty : ": " + current.NotServingReason) +
                ". Click to open Status tab.";
        }

        SetupTab.FontWeight = current.SetupNeedsAttention ? FontWeights.Bold : FontWeights.Normal;
        SetupTab.Header = current.SetupNeedsAttention ? "Setup!" : "Setup";
        SetupTab.ToolTip = current.SetupNeedsAttention
            ? "Action needed: local bridge or token is missing. Click to configure MCP & API Setup."
            : "Configure local AI clients or inspect MCP & API settings";

        latestMessages = current.Messages ?? Array.Empty<ActivityEntry>();
        if (ReferenceEquals(Tabs.SelectedItem, MessagesTab) && IsVisible)
        {
            MarkAlertsRead(latestMessages);
        }

        int unreadAlerts = CountUnreadAlerts(latestMessages);
        MessagesTab.Header = unreadAlerts > 0
            ? "Messages (" + unreadAlerts.ToString(CultureInfo.InvariantCulture) + ")"
            : "Messages";

        int reportCount = current.Reports?.Count ?? 0;
        ReportsTab.Header = reportCount > 0
            ? "Reports (" + reportCount.ToString(CultureInfo.InvariantCulture) + ")"
            : "Reports";

        Fill(StatusFields, current.Status);
        Fill(ConfigFields, current.Config);
        if (rescanReports || ReportsList.Children.Count == 0)
        {
            FillReports(current.Reports, current.FocusedProjectName, current.OpenProjectCount);
        }

        FillMessages(latestMessages);
        UpdateFilterButtons();
        RefreshSetupTab(isLight);

        if (!terminalInitialized)
        {
            if (current.IsServing && TerminalFallbackPanel.Visibility == Visibility.Visible &&
                ReferenceEquals(Tabs.SelectedItem, TerminalTab) && IsVisible)
            {
                EnsureTerminalBrowserLoaded();
            }
            else if (!current.IsServing &&
                     (TerminalFallbackPanel.Visibility == Visibility.Visible ||
                      (ReferenceEquals(Tabs.SelectedItem, TerminalTab) && IsVisible)))
            {
                ShowServerNotRunningFallback(current.NotServingReason);
            }
        }

        Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(UpdateTabStripOverlayVisibility));
    }

    private void RefreshSetupTab(bool isLight)
    {
        if (actions.GetMcpSettingsSnapshot == null)
        {
            return;
        }

        try
        {
            currentSetupSnapshot = actions.GetMcpSettingsSnapshot();
        }
        catch
        {
            return;
        }

        if (currentSetupSnapshot == null)
        {
            return;
        }

        SetupStatusBadgeText.Text = currentSetupSnapshot.IsServing
            ? "\u25CF Running on " + currentSetupSnapshot.McpUrl
            : "\u25CF " + currentSetupSnapshot.StatusText;

        if (currentSetupSnapshot.IsServing)
        {
            SetupStatusBadgeBorder.Background = isLight ? LightBadgeOkBg : DarkBadgeOkBg;
            SetupStatusBadgeText.Foreground = isLight ? LightBadgeOkFg : DarkBadgeOkFg;
        }
        else
        {
            SetupStatusBadgeBorder.Background = isLight ? LightBadgeErrBg : DarkBadgeErrBg;
            SetupStatusBadgeText.Foreground = isLight ? LightBadgeErrFg : DarkBadgeErrFg;
        }

        SetupThemeValueText.Text = currentSetupSnapshot.ThemeDisplayName;
        SetupBridgePathText.Text = currentSetupSnapshot.BridgePath;
        SetupBridgeStateText.Text = currentSetupSnapshot.BridgeInstalled
            ? "Installed (stdio \u2192 HTTP bridge ready; reads token automatically)"
            : "Not found yet \u2014 run install.ps1 to install the local bridge.";
        SetupTokenPathText.Text = currentSetupSnapshot.TokenPath;
        UpdateSetupTokenDisplay();
    }

    private void UpdateSetupTokenDisplay()
    {
        if (currentSetupSnapshot == null)
        {
            return;
        }

        bool hasToken = !string.IsNullOrEmpty(currentSetupSnapshot.Token);
        if (!hasToken)
        {
            SetupTokenBox.Text = "(no token file \u2014 click Rotate Token or run install.ps1)";
            SetupRevealTokenButton.IsEnabled = false;
            SetupCopyTokenButton.IsEnabled = false;
            SetupCopyMcpConfigButton.IsEnabled = false;
        }
        else
        {
            SetupTokenBox.Text = setupTokenRevealed ? currentSetupSnapshot.Token : McpSettingsHelper.MaskedTokenPlaceholder;
            SetupRevealTokenButton.Content = setupTokenRevealed ? "Hide" : "Reveal";
            SetupRevealTokenButton.IsEnabled = true;
            SetupCopyTokenButton.IsEnabled = true;
            SetupCopyMcpConfigButton.IsEnabled = true;
        }

        string snippetToken = hasToken
            ? (setupTokenRevealed ? currentSetupSnapshot.Token : "<YOUR_TOKEN>")
            : "<RUN_INSTALL_OR_ROTATE_TOKEN>";
        SetupSnippetBox.Text = McpSettingsHelper.BuildMacVmSnippet(currentSetupSnapshot.Port, currentSetupSnapshot.McpUrl, snippetToken);
    }

    private void ApplyThemeBrushes(bool isLight)
    {
        Brush primaryFg = isLight ? LightPrimaryFg : DarkPrimaryFg;
        Brush mutedFg = isLight ? LightMutedFg : DarkMutedFg;
        Brush cardBg = isLight ? LightCardBg : DarkCardBg;
        Brush borderBrush = isLight ? LightCardBorder : DarkCardBorder;
        Brush codeBg = isLight ? LightCodeBg : DarkCodeBg;
        Brush btnBg = isLight ? LightBtnBg : DarkBtnBg;
        Brush accentBg = isLight ? LightAccentBg : DarkAccentBg;

        currentPrimaryFg = primaryFg;
        currentMutedFg = mutedFg;

        // Setting Foreground on PanelControl propagates to all descendant TextBlocks inside ElementHost.
        Foreground = primaryFg;
        PanelHeaderStatus.Foreground = primaryFg;
        ReportsSummaryText.Foreground = mutedFg;
        MessagesSummaryText.Foreground = mutedFg;
        ServerStatusHeading.Foreground = primaryFg;
        ConfigHeading.Foreground = primaryFg;
        TerminalFallbackTitle.Foreground = primaryFg;
        TerminalFallbackDetail.Foreground = mutedFg;

        SetupSubtitleText.Foreground = mutedFg;
        SetupStatusCard.Background = cardBg;
        SetupStatusCard.BorderBrush = borderBrush;
        SetupAdvancedCard.Background = cardBg;
        SetupAdvancedCard.BorderBrush = borderBrush;

        SetupThemeLabel.Foreground = mutedFg;
        SetupBridgeLabel.Foreground = mutedFg;
        SetupBridgeStateLabel.Foreground = mutedFg;
        SetupTokenPathLabel.Foreground = mutedFg;
        SetupThemeValueText.Foreground = primaryFg;
        SetupBridgePathText.Foreground = primaryFg;
        SetupBridgeStateText.Foreground = primaryFg;
        SetupTokenPathText.Foreground = mutedFg;

        DirectHttpExpander.Foreground = primaryFg;
        SetupAdvancedHintText.Foreground = mutedFg;
        SetupTokenHeaderText.Foreground = primaryFg;
        SetupSnippetHeaderText.Foreground = primaryFg;
        SetupTokenFeedbackText.Foreground = mutedFg;

        StyleSetupTextBox(SetupOutputBox, codeBg, primaryFg, borderBrush);
        StyleSetupTextBox(SetupTokenBox, codeBg, primaryFg, borderBrush);
        StyleSetupTextBox(SetupSnippetBox, codeBg, primaryFg, borderBrush);

        StyleSetupButton(SetupClientsButton, accentBg, Brushes.White, accentBg);
        StyleSetupButton(CopyStdioConfigButton, btnBg, primaryFg, borderBrush);
        StyleSetupButton(RefreshSetupButton, btnBg, primaryFg, borderBrush);
        StyleSetupButton(SetupRevealTokenButton, btnBg, primaryFg, borderBrush);
        StyleSetupButton(SetupCopyTokenButton, btnBg, primaryFg, borderBrush);
        StyleSetupButton(SetupRotateTokenButton, btnBg, primaryFg, borderBrush);
        StyleSetupButton(SetupCopySshButton, btnBg, primaryFg, borderBrush);
        StyleSetupButton(SetupCopyMcpConfigButton, btnBg, primaryFg, borderBrush);
    }

    private static void StyleSetupTextBox(TextBox box, Brush bg, Brush fg, Brush border)
    {
        box.Background = bg;
        box.Foreground = fg;
        box.BorderBrush = border;
    }

    private static void StyleSetupButton(Button button, Brush bg, Brush fg, Brush border)
    {
        button.Background = bg;
        button.Foreground = fg;
        button.BorderBrush = border;
    }

    private void SyncTerminalHostBackground(bool light)
    {
        if (terminalHostPanel == null || terminalHostPanel.IsDisposed)
        {
            return;
        }

        try
        {
            System.Drawing.Color desired = light
                ? System.Drawing.Color.FromArgb(0xEC, 0xEE, 0xEF)
                : System.Drawing.Color.FromArgb(0x33, 0x36, 0x36);
            if (terminalHostPanel.BackColor != desired)
            {
                terminalHostPanel.BackColor = desired;
            }
        }
        catch
        {
        }
    }

    private static bool IsAlertEntry(ActivityEntry entry) =>
        string.Equals(entry.Kind, "message", StringComparison.Ordinal) ||
        string.Equals(entry.Level, "warning", StringComparison.Ordinal) ||
        string.Equals(entry.Level, "error", StringComparison.Ordinal);

    private void MarkAlertsRead(IReadOnlyList<ActivityEntry> entries)
    {
        if (entries == null)
        {
            return;
        }

        foreach (ActivityEntry entry in entries)
        {
            if (IsAlertEntry(entry) && !string.IsNullOrEmpty(entry.Id))
            {
                seenAlertMessageIds.Add(entry.Id);
            }
        }
    }

    private int CountUnreadAlerts(IReadOnlyList<ActivityEntry> entries)
    {
        if (entries == null || entries.Count == 0)
        {
            return 0;
        }

        int count = 0;
        foreach (ActivityEntry entry in entries)
        {
            if (IsAlertEntry(entry) && !string.IsNullOrEmpty(entry.Id) && !seenAlertMessageIds.Contains(entry.Id))
            {
                count++;
            }
        }

        return count;
    }

    /// <summary>Writes the panel as it is drawn now to a PNG file.</summary>
    internal void WriteImage(string path)
    {
        if (ActualWidth < 1 || ActualHeight < 1)
        {
            // Not yet laid out in Altium's window: lay it out at the form's size.
            Measure(new Size(420, 520));
            Arrange(new Rect(0, 0, 420, 520));
            UpdateLayout();
        }

        var bitmap = new RenderTargetBitmap(
            Math.Max(1, (int)Math.Ceiling(ActualWidth)),
            Math.Max(1, (int)Math.Ceiling(ActualHeight)),
            96,
            96,
            PixelFormats.Pbgra32);
        var visual = new DrawingVisual();
        using (DrawingContext context = visual.RenderOpen())
        {
            // The panel draws on Altium's form background, which a bitmap does not have.
            context.DrawRectangle(BackgroundOf(this), null, new Rect(0, 0, ActualWidth, ActualHeight));
            context.DrawRectangle(new VisualBrush(this), null, new Rect(0, 0, ActualWidth, ActualHeight));
        }

        bitmap.Render(visual);
        var encoder = new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(bitmap));
        Directory.CreateDirectory(Path.GetDirectoryName(path) ?? ".");
        using FileStream stream = File.Create(path);
        encoder.Save(stream);
    }

    private void UpdateFilterButtons()
    {
        StyleFilterButton(FilterAllButton, activeFilter == "all");
        StyleFilterButton(FilterAgentButton, activeFilter == "message");
        StyleFilterButton(FilterActivityButton, activeFilter == "activity");
        StyleFilterButton(FilterWarnButton, activeFilter == "warn");
    }

    private static void StyleFilterButton(AltiumButton button, bool active)
    {
        button.FontWeight = active ? FontWeights.Bold : FontWeights.Normal;
        button.Opacity = active ? 1.0 : 0.7;
    }

    private void FillReports(IReadOnlyList<PanelReportLink> reports, string focusedProjectName, int openProjectCount)
    {
        ReportsList.Children.Clear();
        int count = reports?.Count ?? 0;
        if (count == 0)
        {
            ReportsSummaryText.Text = string.IsNullOrWhiteSpace(focusedProjectName) && openProjectCount == 0
                ? "Focus or open an Altium project to browse its saved reports."
                : "No saved reports yet. Launch an agent in Terminal and try a Quick Prompt (e.g. Power Tree Map) to generate one.";
            ReportsSummaryText.ToolTip = currentReportsDirectory;
            return;
        }

        string scope;
        if (openProjectCount > 1)
        {
            scope = " across " + openProjectCount.ToString(CultureInfo.InvariantCulture) + " open projects";
        }
        else if (!string.IsNullOrWhiteSpace(focusedProjectName))
        {
            scope = " · " + focusedProjectName;
        }
        else
        {
            scope = string.Empty;
        }

        ReportsSummaryText.Text = count.ToString(CultureInfo.InvariantCulture) + " report" + (count == 1 ? string.Empty : "s") + scope;
        ReportsSummaryText.ToolTip = currentReportsDirectory;

        foreach (PanelReportLink report in reports.Take(50))
        {
            var card = new Border
            {
                BorderThickness = new Thickness(1),
                BorderBrush = CardOuterBorderBrush,
                CornerRadius = new CornerRadius(3),
                Padding = new Thickness(8, 6, 8, 6),
                Margin = new Thickness(0, 0, 0, 6),
                ToolTip = string.IsNullOrWhiteSpace(report.ToolTip) ? report.Title : report.ToolTip,
            };

            var row = new Grid();
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

            var textStack = new StackPanel { Margin = new Thickness(0, 0, 8, 0) };
            textStack.Children.Add(new AltiumTextBlock
            {
                Text = report.Title,
                FontWeight = FontWeights.SemiBold,
                Foreground = currentPrimaryFg,
                TextTrimming = TextTrimming.CharacterEllipsis,
            });
            if (!string.IsNullOrWhiteSpace(report.Subtitle))
            {
                textStack.Children.Add(new AltiumTextBlock
                {
                    Text = report.Subtitle,
                    Foreground = currentMutedFg,
                    FontSize = 11,
                    TextTrimming = TextTrimming.CharacterEllipsis,
                });
            }

            var btnRow = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                VerticalAlignment = VerticalAlignment.Center,
            };

            PanelReportLink captured = report;
            var openBtn = new AltiumButton
            {
                Content = "Open",
                Padding = new Thickness(9, 3, 9, 3),
                Margin = new Thickness(0, 0, 3, 0),
                ToolTip = "Open report in an Altium WebView tab",
            };
            openBtn.Click += (_, _) =>
            {
                if (!string.IsNullOrWhiteSpace(captured.FilePath))
                {
                    actions.OpenReportFile?.Invoke(captured.FilePath, captured.Title);
                }
                else if (!string.IsNullOrWhiteSpace(captured.Url))
                {
                    actions.OpenReportUrl?.Invoke(captured.Url, captured.Title);
                }
            };
            btnRow.Children.Add(openBtn);

            var browserBtn = new AltiumButton
            {
                Content = "\u2197",
                Padding = new Thickness(6, 3, 6, 3),
                ToolTip = "Open report in your default web browser",
            };
            browserBtn.Click += (_, _) => actions.OpenReportInBrowser?.Invoke(captured.FilePath, captured.Url);
            btnRow.Children.Add(browserBtn);

            Grid.SetColumn(textStack, 0);
            Grid.SetColumn(btnRow, 1);
            row.Children.Add(textStack);
            row.Children.Add(btnRow);
            card.Child = row;
            ReportsList.Children.Add(card);
        }
    }

    private void FillMessages(IReadOnlyList<ActivityEntry> allEntries)
    {
        MessagesList.Children.Clear();
        IReadOnlyList<ActivityEntry> source = allEntries ?? Array.Empty<ActivityEntry>();
        List<ActivityEntry> filtered = source.Where(entry => activeFilter switch
        {
            "message" => string.Equals(entry.Kind, "message", StringComparison.Ordinal),
            "activity" => string.Equals(entry.Kind, "activity", StringComparison.Ordinal),
            "warn" => string.Equals(entry.Level, "warning", StringComparison.Ordinal) ||
                      string.Equals(entry.Level, "error", StringComparison.Ordinal),
            _ => true,
        }).Take(100).ToList();

        int agentCount = source.Count(e => string.Equals(e.Kind, "message", StringComparison.Ordinal));
        MessagesSummaryText.Text = source.Count == 0
            ? "No activity yet. Tool calls and agent messages appear here live."
            : "Showing " + filtered.Count.ToString(CultureInfo.InvariantCulture) + " of " +
              source.Count.ToString(CultureInfo.InvariantCulture) + " entries (" +
              agentCount.ToString(CultureInfo.InvariantCulture) + " agent message" +
              (agentCount == 1 ? string.Empty : "s") + ").";

        if (filtered.Count == 0)
        {
            if (source.Count > 0)
            {
                MessagesList.Children.Add(new AltiumTextBlock
                {
                    Text = "No entries match the active filter.",
                    Foreground = currentMutedFg,
                    Margin = new Thickness(0, 4, 0, 0),
                });
            }

            return;
        }

        foreach (ActivityEntry entry in filtered)
        {
            var outer = new Border
            {
                BorderThickness = new Thickness(1),
                BorderBrush = CardOuterBorderBrush,
                CornerRadius = new CornerRadius(3),
                Margin = new Thickness(0, 0, 0, 6),
            };

            var stripe = new Border
            {
                BorderThickness = new Thickness(3, 0, 0, 0),
                BorderBrush = AccentBrushForLevel(entry.Level),
                Padding = new Thickness(8, 6, 8, 6),
            };

            var stack = new StackPanel();
            string stamp = entry.TimestampUtc.ToLocalTime().ToString("HH:mm:ss", CultureInfo.InvariantCulture);
            string tag = string.Equals(entry.Kind, "message", StringComparison.Ordinal)
                ? entry.Source.ToUpperInvariant()
                : "MCP";
            string meta = stamp + "  [" + entry.Level.ToUpperInvariant() + "]  " + tag;

            stack.Children.Add(new AltiumTextBlock
            {
                Text = meta,
                FontSize = 11,
                Foreground = currentMutedFg,
                TextTrimming = TextTrimming.CharacterEllipsis,
            });
            stack.Children.Add(new AltiumTextBlock
            {
                Text = entry.Title,
                FontWeight = FontWeights.SemiBold,
                Foreground = currentPrimaryFg,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 2, 0, 0),
            });

            if (!string.IsNullOrWhiteSpace(entry.Body))
            {
                stack.Children.Add(new AltiumTextBlock
                {
                    Text = entry.Body,
                    Foreground = currentPrimaryFg,
                    Opacity = 0.9,
                    TextWrapping = TextWrapping.Wrap,
                    Margin = new Thickness(0, 2, 0, 0),
                });
            }

            bool hasReport = !string.IsNullOrWhiteSpace(entry.ReportPath) || !string.IsNullOrWhiteSpace(entry.ReportUrl);
            bool hasProbe = !string.IsNullOrWhiteSpace(entry.DocumentPath);
            if (hasReport || hasProbe)
            {
                var actionBar = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 6, 0, 0) };
                ActivityEntry captured = entry;
                if (hasReport)
                {
                    var openReportBtn = new AltiumButton
                    {
                        Content = "Open Report",
                        Padding = new Thickness(8, 2, 8, 2),
                        Margin = new Thickness(0, 0, 6, 2),
                    };
                    openReportBtn.Click += (_, _) =>
                    {
                        if (!string.IsNullOrWhiteSpace(captured.ReportPath))
                        {
                            actions.OpenReportFile?.Invoke(captured.ReportPath, captured.Title);
                        }
                        else if (!string.IsNullOrWhiteSpace(captured.ReportUrl))
                        {
                            actions.OpenReportUrl?.Invoke(captured.ReportUrl, captured.Title);
                        }
                    };
                    actionBar.Children.Add(openReportBtn);
                }

                if (hasProbe)
                {
                    var probeBtn = new AltiumButton
                    {
                        Content = captured.ObjectIds is { Count: > 0 } ? "Show in Altium" : "Open Document",
                        Padding = new Thickness(8, 2, 8, 2),
                        Margin = new Thickness(0, 0, 0, 2),
                    };
                    probeBtn.Click += (_, _) => actions.ShowInAltium?.Invoke(captured.DocumentPath, captured.ObjectIds);
                    actionBar.Children.Add(probeBtn);
                }

                stack.Children.Add(actionBar);
            }

            stripe.Child = stack;
            outer.Child = stripe;
            MessagesList.Children.Add(outer);
        }
    }

    private static Brush FreezeBrush(Color color)
    {
        var brush = new SolidColorBrush(color);
        brush.Freeze();
        return brush;
    }

    private static Brush AccentBrushForLevel(string level)
    {
        return (level ?? string.Empty).ToLowerInvariant() switch
        {
            "error" => LevelErrorBrush,
            "warning" => LevelWarningBrush,
            "success" => LevelSuccessBrush,
            _ => LevelInfoBrush,
        };
    }

    private static Brush BackgroundOf(FrameworkElement element)
    {
        for (DependencyObject current = element; current != null; current = VisualTreeHelper.GetParent(current))
        {
            if (current is Control control && control.Background is SolidColorBrush brush && brush.Color.A > 0)
            {
                return brush;
            }
        }

        return FallbackBgBrush;
    }

    private void Fill(Grid grid, IReadOnlyList<PanelField> fields)
    {
        grid.Children.Clear();
        grid.RowDefinitions.Clear();
        grid.ColumnDefinitions.Clear();
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        for (int row = 0; row < fields.Count; row++)
        {
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            var label = new AltiumTextBlock
            {
                Text = fields[row].Label,
                Margin = new Thickness(0, 0, 12, 6),
                Foreground = currentMutedFg,
            };
            string fieldValue = fields[row].Value;
            var value = new AltiumTextBlock
            {
                Text = fieldValue,
                Margin = new Thickness(0, 0, 0, 6),
                Foreground = currentPrimaryFg,
                TextWrapping = TextWrapping.Wrap,
                ToolTip = "Right-click to copy value",
            };
            var copyMenu = new ContextMenu();
            var copyItem = new MenuItem { Header = "Copy value" };
            copyItem.Click += (_, _) =>
            {
                try
                {
                    Clipboard.SetText(fieldValue ?? string.Empty);
                }
                catch
                {
                }
            };
            copyMenu.Items.Add(copyItem);
            value.ContextMenu = copyMenu;
            Grid.SetRow(label, row);
            Grid.SetRow(value, row);
            Grid.SetColumn(value, 1);
            grid.Children.Add(label);
            grid.Children.Add(value);
        }
    }

    private static IReadOnlyList<PanelField> Shown(Grid grid)
    {
        var shown = new List<PanelField>();
        var cells = grid.Children.OfType<System.Windows.Controls.TextBlock>().ToList();
        for (int index = 0; index + 1 < cells.Count; index += 2)
        {
            shown.Add(new PanelField(cells[index].Text, cells[index + 1].Text));
        }

        return shown;
    }
}
