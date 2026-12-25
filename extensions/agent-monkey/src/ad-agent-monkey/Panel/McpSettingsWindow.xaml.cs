using System;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using AgentMonkey.Altium;

// Outside the AgentMonkey namespace: the XAML compiler writes namespaces
// without global::, and inside AgentMonkey that name would collide with AgentMonkey.Altium.
namespace AgentMonkeyWpf;

/// <summary>
/// Non-blocking, Altium-theme-aware MCP &amp; API Setup dialog.
/// Provides 1-click local AI client registration (stdio bridge, zero tokens)
/// and a collapsible Direct HTTP / Mac VM / Remote API Access section.
/// </summary>
public partial class McpSettingsWindow : Window
{
    private readonly Func<McpSettingsSnapshot> snapshotProvider;
    private readonly Action onTokenRotated;
    private McpSettingsSnapshot currentSnapshot;
    private bool tokenRevealed;
    private bool setupRunning;

    internal McpSettingsWindow(Func<McpSettingsSnapshot> snapshotProvider, Action onTokenRotated = null)
    {
        this.snapshotProvider = snapshotProvider;
        this.onTokenRotated = onTokenRotated;
        InitializeComponent();
        RefreshState();
    }

    internal void RefreshState()
    {
        currentSnapshot = snapshotProvider();
        bool isLight = string.Equals(currentSnapshot.Theme, "light", StringComparison.OrdinalIgnoreCase);
        ApplyTheme(isLight);

        StatusBadgeText.Text = currentSnapshot.IsServing
            ? "\u25CF Running on " + currentSnapshot.McpUrl
            : "\u25CF " + currentSnapshot.StatusText;

        if (currentSnapshot.IsServing)
        {
            StatusBadgeBorder.Background = isLight
                ? BrushFromHex(0xDA, 0xFB, 0xE1)
                : BrushFromHex(0x1E, 0x46, 0x2B);
            StatusBadgeText.Foreground = isLight
                ? BrushFromHex(0x11, 0x63, 0x29)
                : BrushFromHex(0x7E, 0xE7, 0x87);
        }
        else
        {
            StatusBadgeBorder.Background = isLight
                ? BrushFromHex(0xFF, 0xEB, 0xE9)
                : BrushFromHex(0x4E, 0x22, 0x22);
            StatusBadgeText.Foreground = isLight
                ? BrushFromHex(0xCF, 0x22, 0x2E)
                : BrushFromHex(0xFF, 0x8B, 0x8B);
        }

        ThemeValueText.Text = currentSnapshot.ThemeDisplayName;
        BridgePathText.Text = currentSnapshot.BridgePath;
        BridgeStateText.Text = currentSnapshot.BridgeInstalled
            ? "Installed (stdio \u2192 HTTP bridge ready; reads token automatically)"
            : "Not found yet — run install.ps1 to install the local bridge.";
        FooterTokenPathText.Text = "Token file: " + currentSnapshot.TokenPath;

        UpdateTokenDisplay();
    }

    private void UpdateTokenDisplay()
    {
        bool hasToken = !string.IsNullOrEmpty(currentSnapshot.Token);
        if (!hasToken)
        {
            TokenBox.Text = "(no token file — click Rotate Token or run install.ps1)";
            RevealTokenButton.IsEnabled = false;
            CopyTokenButton.IsEnabled = false;
            CopyMcpConfigButton.IsEnabled = false;
        }
        else
        {
            TokenBox.Text = tokenRevealed ? currentSnapshot.Token : McpSettingsHelper.MaskedTokenPlaceholder;
            RevealTokenButton.Content = tokenRevealed ? "Hide" : "Reveal";
            RevealTokenButton.IsEnabled = true;
            CopyTokenButton.IsEnabled = true;
            CopyMcpConfigButton.IsEnabled = true;
        }

        string snippetToken = hasToken
            ? (tokenRevealed ? currentSnapshot.Token : "<YOUR_TOKEN>")
            : "<RUN_INSTALL_OR_ROTATE_TOKEN>";
        SnippetBox.Text = McpSettingsHelper.BuildMacVmSnippet(currentSnapshot.Port, currentSnapshot.McpUrl, snippetToken);
    }

    private async void OnSetupClientsClick(object sender, RoutedEventArgs e)
    {
        if (setupRunning)
        {
            return;
        }

        string scriptPath = currentSnapshot.SetupClientsScriptPath;
        if (string.IsNullOrWhiteSpace(scriptPath))
        {
            ShowSetupOutput("Could not locate setup-clients.ps1. Re-run install.ps1 from the Agent Monkey folder.");
            return;
        }

        setupRunning = true;
        SetupClientsButton.IsEnabled = false;
        SetupClientsButton.Content = "Configuring...";
        ShowSetupOutput("Registering local AI clients via stdio bridge...");

        try
        {
            string bridge = currentSnapshot.BridgeInstalled ? currentSnapshot.BridgePath : null;
            (int exitCode, string output) = await Task.Run(() =>
                McpSettingsHelper.RunSetupClientsAsync(scriptPath, bridge, CancellationToken.None));

            string header = exitCode == 0
                ? "Local AI clients configured (stdio bridge — zero tokens in client configs):"
                : "Client setup exited with code " + exitCode + ":";
            ShowSetupOutput(string.IsNullOrWhiteSpace(output) ? header : header + "\n\n" + output);
        }
        catch (Exception ex)
        {
            ShowSetupOutput("Client setup failed: " + ex.Message);
        }
        finally
        {
            setupRunning = false;
            SetupClientsButton.Content = "Setup Local AI Clients";
            SetupClientsButton.IsEnabled = true;
            RefreshState();
        }
    }

    private void OnCopyStdioConfigClick(object sender, RoutedEventArgs e)
    {
        string json = McpSettingsHelper.BuildStdioMcpJson(currentSnapshot.BridgePath);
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

    private void OnRefreshClick(object sender, RoutedEventArgs e)
    {
        TokenFeedbackText.Text = string.Empty;
        RefreshState();
    }

    private void OnRevealTokenClick(object sender, RoutedEventArgs e)
    {
        tokenRevealed = !tokenRevealed;
        UpdateTokenDisplay();
    }

    private void OnCopyTokenClick(object sender, RoutedEventArgs e)
    {
        if (string.IsNullOrEmpty(currentSnapshot.Token))
        {
            return;
        }

        TryCopyToClipboard(currentSnapshot.Token, "Bearer token copied to clipboard.");
    }

    private void OnRotateTokenClick(object sender, RoutedEventArgs e)
    {
        try
        {
            McpSettingsHelper.RotateTokenAtomically(currentSnapshot.TokenPath);
            RefreshState();
            onTokenRotated?.Invoke();
            TokenFeedbackText.Text = "Token rotated with strict user-only ACL. Local stdio clients reload it automatically.";
        }
        catch (Exception ex)
        {
            TokenFeedbackText.Text = "Could not rotate token: " + ex.Message;
        }
    }

    private void OnCopySshClick(object sender, RoutedEventArgs e)
    {
        TryCopyToClipboard(
            McpSettingsHelper.BuildSshTunnelCommand(currentSnapshot.Port),
            "SSH tunnel command copied to clipboard.");
    }

    private void OnCopyMcpConfigClick(object sender, RoutedEventArgs e)
    {
        if (string.IsNullOrEmpty(currentSnapshot.Token))
        {
            return;
        }

        TryCopyToClipboard(
            McpSettingsHelper.BuildRemoteMcpJson(currentSnapshot.McpUrl, currentSnapshot.Token),
            "HTTP MCP JSON config (with Bearer token) copied to clipboard.");
    }

    private void OnCloseClick(object sender, RoutedEventArgs e) => Close();

    private void TryCopyToClipboard(string text, string confirmation)
    {
        try
        {
            Clipboard.SetText(text);
            TokenFeedbackText.Text = confirmation;
        }
        catch (Exception ex)
        {
            TokenFeedbackText.Text = "Clipboard unavailable: " + ex.Message;
        }
    }

    private void ShowSetupOutput(string text)
    {
        SetupOutputBox.Text = text;
        SetupOutputBox.Visibility = Visibility.Visible;
    }

    private void ApplyTheme(bool isLight)
    {
        Brush windowBg = isLight ? BrushFromHex(0xF3, 0xF4, 0xF6) : BrushFromHex(0x2D, 0x2F, 0x31);
        Brush cardBg = isLight ? BrushFromHex(0xFF, 0xFF, 0xFF) : BrushFromHex(0x38, 0x3A, 0x3D);
        Brush borderBrush = isLight ? BrushFromHex(0xD0, 0xD4, 0xD9) : BrushFromHex(0x4D, 0x51, 0x56);
        Brush primaryFg = isLight ? BrushFromHex(0x1F, 0x23, 0x28) : BrushFromHex(0xEC, 0xEF, 0xF1);
        Brush mutedFg = isLight ? BrushFromHex(0x59, 0x63, 0x6E) : BrushFromHex(0xB0, 0xB6, 0xBC);
        Brush codeBg = isLight ? BrushFromHex(0xF6, 0xF8, 0xFA) : BrushFromHex(0x22, 0x24, 0x26);
        Brush btnBg = isLight ? BrushFromHex(0xEA, 0xEE, 0xF2) : BrushFromHex(0x46, 0x49, 0x4E);
        Brush accentBg = isLight ? BrushFromHex(0x09, 0x69, 0xDA) : BrushFromHex(0x2B, 0x7D, 0xE9);

        Background = windowBg;
        Foreground = primaryFg;

        TitleText.Foreground = primaryFg;
        SubtitleText.Foreground = mutedFg;
        FooterTokenPathText.Foreground = mutedFg;

        StatusCard.Background = cardBg;
        StatusCard.BorderBrush = borderBrush;
        AdvancedCard.Background = cardBg;
        AdvancedCard.BorderBrush = borderBrush;

        ThemeLabel.Foreground = mutedFg;
        BridgeLabel.Foreground = mutedFg;
        BridgeStateLabel.Foreground = mutedFg;
        ThemeValueText.Foreground = primaryFg;
        BridgePathText.Foreground = primaryFg;
        BridgeStateText.Foreground = primaryFg;

        DirectHttpExpander.Foreground = primaryFg;
        AdvancedHintText.Foreground = mutedFg;
        TokenHeaderText.Foreground = primaryFg;
        SnippetHeaderText.Foreground = primaryFg;
        TokenFeedbackText.Foreground = mutedFg;

        StyleTextBox(SetupOutputBox, codeBg, primaryFg, borderBrush);
        StyleTextBox(TokenBox, codeBg, primaryFg, borderBrush);
        StyleTextBox(SnippetBox, codeBg, primaryFg, borderBrush);

        StyleButton(SetupClientsButton, accentBg, Brushes.White, accentBg);
        StyleButton(CopyStdioConfigButton, btnBg, primaryFg, borderBrush);
        StyleButton(RefreshButton, btnBg, primaryFg, borderBrush);
        StyleButton(RevealTokenButton, btnBg, primaryFg, borderBrush);
        StyleButton(CopyTokenButton, btnBg, primaryFg, borderBrush);
        StyleButton(RotateTokenButton, btnBg, primaryFg, borderBrush);
        StyleButton(CopySshButton, btnBg, primaryFg, borderBrush);
        StyleButton(CopyMcpConfigButton, btnBg, primaryFg, borderBrush);
        StyleButton(CloseButton, btnBg, primaryFg, borderBrush);
    }

    private static void StyleTextBox(TextBox box, Brush bg, Brush fg, Brush border)
    {
        box.Background = bg;
        box.Foreground = fg;
        box.BorderBrush = border;
    }

    private static void StyleButton(Button button, Brush bg, Brush fg, Brush border)
    {
        button.Background = bg;
        button.Foreground = fg;
        button.BorderBrush = border;
    }

    private static SolidColorBrush BrushFromHex(byte r, byte g, byte b)
    {
        var brush = new SolidColorBrush(Color.FromRgb(r, g, b));
        brush.Freeze();
        return brush;
    }
}
