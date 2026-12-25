using System;
using System.Diagnostics;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Forms;
using System.Windows.Forms.Integration;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Threading;
using AgentMonkey.Altium;
using AgentMonkey.Altium.Docs;
using DXP;
using Microsoft.Win32;
using RT_ClientServerInterface;

// Outside the AgentMonkey namespace: the XAML compiler writes namespaces
// without global::, and inside AgentMonkey that name would collide with AgentMonkey.Altium.
namespace AgentMonkeyWpf;

/// <summary>
/// Non-blocking, Altium-theme-aware WPF popup window hosting the embedded Agent
/// Terminal inside Altium's <c>WebAppHost</c> browser. Running as a top-level
/// modeless window completely bypasses Altium MDI hotkey interception so
/// <c>Ctrl+C</c>, <c>Tab</c>, <c>Esc</c>, and arrow keys flow straight to the PTY.
/// </summary>
public partial class AgentTerminalWindow : Window
{
    private readonly IClient client;
    private readonly bool isLightTheme;
    private string terminalUrl;
    private IExternalForm browserForm;
    private ExternalFormComponent browserHost;
    private IHTMLViewExternalForm htmlView;
    private WindowsFormsHost winFormsHost;
    private System.Windows.Forms.Panel hostPanel;
    private IntPtr hostHandle;
    private bool browserInitialized;
    private bool resettingBrowser;
    private bool handleRecoveryQueued;
    private bool displaySettingsSubscribed;
    private bool closed;

    internal AgentTerminalWindow(IClient client, string terminalUrl, bool isLightTheme)
    {
        this.client = client;
        this.terminalUrl = terminalUrl ?? string.Empty;
        this.isLightTheme = isLightTheme;
        InitializeComponent();
        ApplyTheme(isLightTheme);
        Loaded += OnWindowLoaded;
        Activated += (_, _) => EnsureOnVisibleScreen();
        Closed += OnWindowClosed;
    }

    internal string CurrentUrl => terminalUrl;

    internal void BringToFront()
    {
        if (closed)
        {
            return;
        }

        if (WindowState == WindowState.Minimized)
        {
            WindowState = WindowState.Normal;
        }

        EnsureOnVisibleScreen();
        if (IsLoaded)
        {
            VerifyBrowserAlive();
        }

        Show();
        bool wasTopmost = Topmost;
        Topmost = true;
        Topmost = wasTopmost;
        Activate();
        Focus();
    }

    internal void NavigateTo(string url)
    {
        if (closed || string.IsNullOrWhiteSpace(url))
        {
            return;
        }

        terminalUrl = url;
        if (!browserInitialized || !IsBrowserAlive())
        {
            ResetBrowser();
            if (IsLoaded)
            {
                InitializeBrowser();
            }

            return;
        }

        try
        {
            htmlView?.NavigateTo(url);
        }
        catch (Exception ex)
        {
            ModuleLog.Info("AgentTerminalWindow.NavigateTo failed (" + ex.Message + "); recreating embedded browser.");
            ResetBrowser();
            if (IsLoaded)
            {
                InitializeBrowser();
            }
        }
    }

    internal void VerifyBrowserAlive()
    {
        if (closed || !IsLoaded)
        {
            return;
        }

        EnsureOnVisibleScreen();
        if (browserInitialized && IsBrowserAlive())
        {
            return;
        }

        ModuleLog.Info("AgentTerminalWindow detected dead embedded browser host; recovering.");
        ResetBrowser();
        InitializeBrowser();
    }

    private void OnWindowLoaded(object sender, RoutedEventArgs e)
    {
        if (closed)
        {
            return;
        }

        if (!displaySettingsSubscribed)
        {
            SystemEvents.DisplaySettingsChanged += OnDisplaySettingsChanged;
            displaySettingsSubscribed = true;
        }

        EnsureOnVisibleScreen();
        if (!browserInitialized)
        {
            InitializeBrowser();
        }
    }

    private void OnDisplaySettingsChanged(object sender, EventArgs e)
    {
        if (closed)
        {
            return;
        }

        try
        {
            Dispatcher.BeginInvoke(DispatcherPriority.Background, new Action(EnsureOnVisibleScreen));
        }
        catch
        {
        }
    }

    private void EnsureOnVisibleScreen()
    {
        if (closed || !IsLoaded || WindowState == WindowState.Minimized)
        {
            return;
        }

        try
        {
            Screen[] screens = Screen.AllScreens;
            if (screens == null || screens.Length == 0)
            {
                return;
            }

            IntPtr hwnd = new WindowInteropHelper(this).Handle;
            if (hwnd == IntPtr.Zero || !GetWindowRect(hwnd, out RECT physicalRect))
            {
                return;
            }

            var windowRect = Rectangle.FromLTRB(physicalRect.Left, physicalRect.Top, physicalRect.Right, physicalRect.Bottom);
            bool visibleOnAny = false;
            foreach (Screen screen in screens)
            {
                Rectangle intersection = Rectangle.Intersect(windowRect, screen.WorkingArea);
                if (intersection.Width >= 120 && intersection.Height >= 60)
                {
                    visibleOnAny = true;
                    break;
                }
            }

            if (visibleOnAny)
            {
                return;
            }

            if (WindowState == WindowState.Maximized)
            {
                WindowState = WindowState.Normal;
                if (GetWindowRect(hwnd, out RECT restoredRect))
                {
                    windowRect = Rectangle.FromLTRB(restoredRect.Left, restoredRect.Top, restoredRect.Right, restoredRect.Bottom);
                }
            }

            Screen primary = Screen.PrimaryScreen ?? screens[0];
            Rectangle primaryWork = primary.WorkingArea;
            if (primaryWork.Width > 0 && primaryWork.Height > 0)
            {
                int targetW = Math.Min(Math.Max(windowRect.Width, 680), Math.Max(680, primaryWork.Width - 40));
                int targetH = Math.Min(Math.Max(windowRect.Height, 380), Math.Max(380, primaryWork.Height - 40));
                int targetX = primaryWork.Left + Math.Max(0, (primaryWork.Width - targetW) / 2);
                int targetY = primaryWork.Top + Math.Max(0, (primaryWork.Height - targetH) / 2);
                SetWindowPos(hwnd, IntPtr.Zero, targetX, targetY, targetW, targetH, SwpNoZOrder | SwpNoActivate);
                ModuleLog.Info("AgentTerminalWindow moved back onto primary display after monitor/bounds change.");
            }
        }
        catch
        {
        }
    }

    private bool IsBrowserAlive()
    {
        if (closed || !browserInitialized || htmlView == null || winFormsHost == null || hostPanel == null)
        {
            return false;
        }

        try
        {
            if (hostPanel.IsDisposed || hostPanel.Disposing)
            {
                return false;
            }

            if (hostHandle != IntPtr.Zero && !hostPanel.IsHandleCreated)
            {
                return false;
            }

            if (hostPanel.IsHandleCreated)
            {
                IntPtr currentHandle = hostPanel.Handle;
                if (!IsWindow(currentHandle) || (hostHandle != IntPtr.Zero && currentHandle != hostHandle))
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

    private void InitializeBrowser()
    {
        if (closed)
        {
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
                ShowFallback(reason);
                return;
            }

            createdPanel = new System.Windows.Forms.Panel
            {
                Dock = DockStyle.Fill,
                BackColor = isLightTheme
                    ? System.Drawing.Color.FromArgb(0xEC, 0xEE, 0xEF)
                    : System.Drawing.Color.FromArgb(0x33, 0x36, 0x36),
            };
            createdPanel.HandleCreated += OnHostHandleCreated;

            createdWinFormsHost = new WindowsFormsHost { Child = createdPanel };
            FallbackPanel.Visibility = Visibility.Collapsed;
            BrowserContainer.Visibility = Visibility.Visible;
            BrowserContainer.Child = createdWinFormsHost;

            createdHost = new ExternalFormComponent(createdPanel);
            createdHost.SetExternalForm(createdForm);
            var createdHtmlView = createdForm as IHTMLViewExternalForm;

            if (createdHtmlView == null)
            {
                createdPanel.HandleCreated -= OnHostHandleCreated;
                DisposeBrowserObjects(createdForm, createdHost, createdWinFormsHost);
                BrowserContainer.Child = null;
                ShowFallback("WebAppHost form does not expose IHTMLViewExternalForm.");
                return;
            }

            if (!string.IsNullOrWhiteSpace(terminalUrl))
            {
                createdHtmlView.NavigateTo(terminalUrl);
            }

            browserForm = createdForm;
            browserHost = createdHost;
            htmlView = createdHtmlView;
            winFormsHost = createdWinFormsHost;
            hostPanel = createdPanel;
            hostHandle = createdPanel.IsHandleCreated ? createdPanel.Handle : IntPtr.Zero;
            browserInitialized = true;
        }
        catch (Exception ex)
        {
            if (createdPanel != null)
            {
                try
                {
                    createdPanel.HandleCreated -= OnHostHandleCreated;
                }
                catch
                {
                }
            }

            DisposeBrowserObjects(createdForm, createdHost, createdWinFormsHost);
            BrowserContainer.Child = null;
            ModuleLog.Info("AgentTerminalWindow failed to initialize WebAppHost browser: " + ex);
            ShowFallback(ex.Message);
        }
    }

    private void OnHostHandleCreated(object sender, EventArgs e)
    {
        if (closed || resettingBrowser || !browserInitialized || !ReferenceEquals(sender, hostPanel))
        {
            return;
        }

        IntPtr newHandle;
        try
        {
            newHandle = hostPanel.Handle;
        }
        catch
        {
            return;
        }

        if (hostHandle == IntPtr.Zero)
        {
            hostHandle = newHandle;
            return;
        }

        if (newHandle != hostHandle)
        {
            IntPtr oldHandle = hostHandle;
            hostHandle = newHandle;
            ModuleLog.Info("AgentTerminalWindow host HWND recreated (0x" + oldHandle.ToString("X") + " -> 0x" + newHandle.ToString("X") + "); reloading embedded browser.");
            if (handleRecoveryQueued)
            {
                return;
            }

            handleRecoveryQueued = true;
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
            {
                handleRecoveryQueued = false;
                if (!closed && !resettingBrowser)
                {
                    ResetBrowser();
                    InitializeBrowser();
                }
            }));
        }
    }

    private void ResetBrowser()
    {
        if (!browserInitialized &&
            browserForm == null &&
            browserHost == null &&
            winFormsHost == null &&
            hostPanel == null)
        {
            return;
        }

        resettingBrowser = true;
        try
        {
            browserInitialized = false;
            hostHandle = IntPtr.Zero;

            if (hostPanel != null)
            {
                try
                {
                    hostPanel.HandleCreated -= OnHostHandleCreated;
                }
                catch
                {
                }
            }

            DisposeBrowserObjects(browserForm, browserHost, winFormsHost);

            browserForm = null;
            browserHost = null;
            htmlView = null;
            winFormsHost = null;
            hostPanel = null;
            BrowserContainer.Child = null;
        }
        finally
        {
            resettingBrowser = false;
        }
    }

    private static void DisposeBrowserObjects(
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

    private void ShowFallback(string reason)
    {
        BrowserContainer.Visibility = Visibility.Collapsed;
        FallbackPanel.Visibility = Visibility.Visible;
        FallbackDetail.Text = "Altium's embedded WebAppHost browser is unavailable (" +
            (string.IsNullOrWhiteSpace(reason) ? "unknown reason" : reason) +
            "). You can still use the full Agent Terminal directly in your default web browser.\r\n\r\nURL: " +
            terminalUrl;
    }

    private void OnReloadClick(object sender, RoutedEventArgs e)
    {
        if (closed)
        {
            return;
        }

        ResetBrowser();
        InitializeBrowser();
    }

    private void OnOpenInBrowserClick(object sender, RoutedEventArgs e)
    {
        if (string.IsNullOrWhiteSpace(terminalUrl))
        {
            return;
        }

        try
        {
            Process.Start(new ProcessStartInfo(terminalUrl) { UseShellExecute = true });
        }
        catch (Exception ex)
        {
            ModuleLog.Info("AgentTerminalWindow browser fallback failed: " + ex.Message);
        }
    }

    private void OnWindowClosed(object sender, EventArgs e)
    {
        if (closed)
        {
            return;
        }

        closed = true;
        if (displaySettingsSubscribed)
        {
            SystemEvents.DisplaySettingsChanged -= OnDisplaySettingsChanged;
            displaySettingsSubscribed = false;
        }

        ResetBrowser();
    }

    private void ApplyTheme(bool isLight)
    {
        System.Windows.Media.Brush bg = isLight
            ? BrushFromHex(0xEC, 0xEE, 0xEF)
            : BrushFromHex(0x33, 0x36, 0x36);
        System.Windows.Media.Brush fg = isLight
            ? BrushFromHex(0x1F, 0x23, 0x28)
            : BrushFromHex(0xEC, 0xEF, 0xF1);
        System.Windows.Media.Brush accent = isLight
            ? BrushFromHex(0x3B, 0x6E, 0x9C)
            : BrushFromHex(0x52, 0x67, 0x7D);

        Background = bg;
        Foreground = fg;
        FallbackTitle.Foreground = fg;
        FallbackDetail.Foreground = fg;
        ReloadTerminalFallbackButton.Background = accent;
        ReloadTerminalFallbackButton.Foreground = System.Windows.Media.Brushes.White;
        ReloadTerminalFallbackButton.BorderBrush = accent;
        OpenBrowserFallbackButton.Background = accent;
        OpenBrowserFallbackButton.Foreground = System.Windows.Media.Brushes.White;
        OpenBrowserFallbackButton.BorderBrush = accent;
    }

    private static SolidColorBrush BrushFromHex(byte r, byte g, byte b)
    {
        var brush = new SolidColorBrush(System.Windows.Media.Color.FromRgb(r, g, b));
        brush.Freeze();
        return brush;
    }

    private const uint SwpNoZOrder = 0x0004;
    private const uint SwpNoActivate = 0x0010;

    [StructLayout(LayoutKind.Sequential)]
    private struct RECT
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool IsWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int x, int y, int cx, int cy, uint uFlags);
}
