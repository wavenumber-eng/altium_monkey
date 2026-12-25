#nullable enable

using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace AgentMonkey.Altium;

/// <summary>Snapshot displayed by the non-blocking MCP &amp; API Setup window.</summary>
internal sealed class McpSettingsSnapshot
{
    public McpSettingsSnapshot(
        bool isServing,
        string statusText,
        int port,
        string mcpUrl,
        string theme,
        string themeDisplayName,
        string bridgePath,
        bool bridgeInstalled,
        string tokenPath,
        string? token,
        string? setupClientsScriptPath)
    {
        IsServing = isServing;
        StatusText = statusText;
        Port = port;
        McpUrl = mcpUrl;
        Theme = theme;
        ThemeDisplayName = themeDisplayName;
        BridgePath = bridgePath;
        BridgeInstalled = bridgeInstalled;
        TokenPath = tokenPath;
        Token = token;
        SetupClientsScriptPath = setupClientsScriptPath;
    }

    public bool IsServing { get; }

    public string StatusText { get; }

    public int Port { get; }

    public string McpUrl { get; }

    public string Theme { get; }

    public string ThemeDisplayName { get; }

    public string BridgePath { get; }

    public bool BridgeInstalled { get; }

    public string TokenPath { get; }

    public string? Token { get; }

    public string? SetupClientsScriptPath { get; }
}

/// <summary>
/// Helpers for the in-Altium MCP &amp; API Setup window: atomic SID-locked token rotation,
/// bridge/script path discovery, off-UI client setup execution, and Mac VM / SSH snippets.
/// </summary>
internal static class McpSettingsHelper
{
    internal const string MaskedTokenPlaceholder = "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022";

    internal static string DataDirectory =>
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AgentMonkey");

    internal static string StableBinDirectory => Path.Combine(DataDirectory, "bin");

    internal static string StableBridgePath => Path.Combine(StableBinDirectory, "agent-monkey-bridge.exe");

    internal static (string Path, bool Installed) ResolveBridgePath()
    {
        if (File.Exists(StableBridgePath))
        {
            return (StableBridgePath, true);
        }

        string assemblyDir = System.IO.Path.GetDirectoryName(typeof(AgentMonkeyServerModule).Assembly.Location) ?? string.Empty;
        string alongside = System.IO.Path.Combine(assemblyDir, "agent-monkey-bridge.exe");
        if (File.Exists(alongside))
        {
            return (alongside, true);
        }

        return (StableBridgePath, false);
    }

    internal static string? ResolveSetupClientsScriptPath()
    {
        string stableScript = Path.Combine(StableBinDirectory, "setup-clients.ps1");
        if (File.Exists(stableScript))
        {
            return stableScript;
        }

        string assemblyDir = Path.GetDirectoryName(typeof(AgentMonkeyServerModule).Assembly.Location) ?? string.Empty;
        string alongside = Path.Combine(assemblyDir, "setup-clients.ps1");
        if (File.Exists(alongside))
        {
            return alongside;
        }

        string? current = assemblyDir;
        for (int depth = 0; depth < 6 && !string.IsNullOrEmpty(current); depth++)
        {
            string candidate = Path.Combine(current, "scripts", "install", "setup-clients.ps1");
            if (File.Exists(candidate))
            {
                return candidate;
            }

            current = Path.GetDirectoryName(current);
        }

        return null;
    }

    /// <summary>
    /// Atomically creates a fresh 256-bit CSPRNG hex token with strict owner-SID-only ACLs
    /// applied to an empty file BEFORE any secret bytes are written (zero TOCTOU window).
    /// </summary>
    internal static string RotateTokenAtomically(string tokenPath)
    {
        string directory = Path.GetDirectoryName(tokenPath) ?? DataDirectory;
        Directory.CreateDirectory(directory);

        byte[] randomBytes = new byte[32];
        RandomNumberGenerator.Fill(randomBytes);
        string token = Convert.ToHexString(randomBytes).ToLowerInvariant();

        string tempPath = Path.Combine(directory, "token." + Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            // Step 1: Create an empty file first so zero secret bytes exist before ACL hardening.
            using (File.Create(tempPath))
            {
            }

            // Step 2: Lock ACL strictly to the current user's SID (disable inheritance).
            SecurityIdentifier userSid = WindowsIdentity.GetCurrent().User
                ?? throw new InvalidOperationException("Could not resolve current Windows user SID.");
            var security = new FileSecurity();
            security.SetAccessRuleProtection(isProtected: true, preserveInheritance: false);
            security.AddAccessRule(new FileSystemAccessRule(
                userSid,
                FileSystemRights.Modify | FileSystemRights.Synchronize,
                AccessControlType.Allow));
            new FileInfo(tempPath).SetAccessControl(security);

            // Step 3: Write the token bytes to the already-locked file.
            File.WriteAllText(tempPath, token, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));

            // Step 4: Atomically replace the live token file on the same volume (preserves ACL).
            File.Move(tempPath, tokenPath, overwrite: true);
            return token;
        }
        catch
        {
            try
            {
                if (File.Exists(tempPath))
                {
                    File.Delete(tempPath);
                }
            }
            catch
            {
                // Best-effort cleanup.
            }

            throw;
        }
    }

    internal static async Task<(int ExitCode, string Output)> RunSetupClientsAsync(
        string scriptPath,
        string? bridgePath,
        CancellationToken cancellation)
    {
        string powershell = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.System),
            "WindowsPowerShell",
            "v1.0",
            "powershell.exe");
        if (!File.Exists(powershell))
        {
            powershell = "powershell.exe";
        }

        var psi = new ProcessStartInfo
        {
            FileName = powershell,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        psi.ArgumentList.Add("-NoProfile");
        psi.ArgumentList.Add("-ExecutionPolicy");
        psi.ArgumentList.Add("Bypass");
        psi.ArgumentList.Add("-File");
        psi.ArgumentList.Add(scriptPath);
        psi.ArgumentList.Add("-Mode");
        psi.ArgumentList.Add("stdio");
        // Only pass -BridgePath explicitly when already pointing at the stable user bin path;
        // otherwise let setup-clients.ps1 stage the package's bridge cleanly into %LOCALAPPDATA%\AgentMonkey\bin\.
        if (!string.IsNullOrWhiteSpace(bridgePath) &&
            string.Equals(Path.GetFullPath(bridgePath), Path.GetFullPath(StableBridgePath), StringComparison.OrdinalIgnoreCase) &&
            File.Exists(bridgePath))
        {
            psi.ArgumentList.Add("-BridgePath");
            psi.ArgumentList.Add(bridgePath);
        }

        using var process = new Process { StartInfo = psi };
        if (!process.Start())
        {
            return (-1, "Failed to start PowerShell to run setup-clients.ps1.");
        }

        Task<string> stdoutTask = process.StandardOutput.ReadToEndAsync();
        Task<string> stderrTask = process.StandardError.ReadToEndAsync();
        await process.WaitForExitAsync(cancellation).ConfigureAwait(false);
        string stdout = (await stdoutTask.ConfigureAwait(false)).Trim();
        string stderr = (await stderrTask.ConfigureAwait(false)).Trim();

        var combined = new StringBuilder();
        if (stdout.Length > 0)
        {
            combined.AppendLine(stdout);
        }

        if (stderr.Length > 0)
        {
            if (combined.Length > 0)
            {
                combined.AppendLine();
            }

            combined.AppendLine(stderr);
        }

        return (process.ExitCode, combined.ToString().Trim());
    }

    internal static string BuildStdioMcpJson(string bridgePath)
    {
        string escapedPath = (bridgePath ?? StableBridgePath).Replace("\\", "\\\\");
        return "{\n" +
            "  \"mcpServers\": {\n" +
            "    \"agent-monkey\": {\n" +
            "      \"command\": \"" + escapedPath + "\"\n" +
            "    }\n" +
            "  }\n" +
            "}";
    }

    internal static string BuildSshTunnelCommand(int port)
    {
        string p = port.ToString(CultureInfo.InvariantCulture);
        return "ssh -L " + p + ":127.0.0.1:" + p + " <windows-host>";
    }

    internal static string BuildRemoteMcpJson(string mcpUrl, string tokenOrPlaceholder)
    {
        return "{\n" +
            "  \"mcpServers\": {\n" +
            "    \"agent-monkey\": {\n" +
            "      \"type\": \"http\",\n" +
            "      \"url\": \"" + mcpUrl + "\",\n" +
            "      \"headers\": {\n" +
            "        \"Authorization\": \"Bearer " + tokenOrPlaceholder + "\"\n" +
            "      }\n" +
            "    }\n" +
            "  }\n" +
            "}";
    }

    internal static string BuildMacVmSnippet(int port, string mcpUrl, string tokenOrPlaceholder)
    {
        return "# 1. Forward Agent Monkey from your Windows host to your Mac / VM:\n" +
            BuildSshTunnelCommand(port) + "\n\n" +
            "# 2. Point your MCP client to the tunneled HTTP endpoint:\n" +
            BuildRemoteMcpJson(mcpUrl, tokenOrPlaceholder);
    }

    internal static string FormatThemeDisplay(UiThemeInfo theme)
    {
        if (!string.IsNullOrWhiteSpace(theme.ThemeName) && !string.IsNullOrWhiteSpace(theme.Theme))
        {
            return theme.ThemeName + " (" + theme.Theme + ")";
        }

        if (!string.IsNullOrWhiteSpace(theme.Theme))
        {
            return theme.Theme;
        }

        return "Default (dark)";
    }
}
