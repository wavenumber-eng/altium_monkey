using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace AgentMonkey.Core.Terminal;

/// <summary>One discovered local CLI tool available to launch in the Agent Terminal.</summary>
public sealed record TerminalCliInfo(
    string Id,
    string Label,
    bool Installed,
    string? ExecutablePath,
    string InstallHint);

/// <summary>One active local MCP endpoint detected on loopback.</summary>
public sealed record DetectedMcpEndpoint(
    string Name,
    string Url);

/// <summary>Live Altium workspace snapshot used to orient an agent CLI at launch.</summary>
public sealed record TerminalContextSnapshot(
    string HostVersion,
    string? ProjectPath,
    string? DocumentPath,
    string? DocumentKind,
    int SelectionCount,
    string Theme,
    IReadOnlyList<DetectedMcpEndpoint> Endpoints,
    IReadOnlyList<string>? OpenProjects = null);

/// <summary>Cross-probe request triggered by clicking a live link in Agent Terminal.</summary>
public sealed record TerminalProbeRequest(
    string? Designator,
    string? Net,
    string? DocumentPath,
    IReadOnlyList<string>? ObjectIds,
    IReadOnlyList<string>? Designators = null,
    string? Pin = null,
    string? TargetKind = null,
    string? ProjectPath = null,
    string? ReportUrl = null,
    string? LibraryPath = null,
    string? LibraryItem = null,
    bool? LibraryIsSymbol = null);

/// <summary>Result of cross-probing a clicked link from Agent Terminal into Altium Designer.</summary>
public sealed record TerminalProbeResult(
    bool Ok,
    string Summary,
    string? DocumentPath = null);

/// <summary>Resolved launch specification for one Agent Terminal CLI session.</summary>
public sealed record TerminalLaunchCommand(
    string CliId,
    string ExecutablePath,
    string CommandLine,
    string WorkingDirectory,
    string DisplaySummary);

/// <summary>
/// Discovers installed agent CLIs (<c>agy</c>, <c>claude</c>, <c>codex</c>, PowerShell),
/// probes companion local loopback MCP endpoints generically, formats the concise
/// startup orientation prompt, and builds safely quoted Windows command lines.
/// </summary>
public static class TerminalCliCatalog
{
    public const int CompanionProbePort = 8762;
    public const int MaxListedWorkspaceProjects = 12;

    public const string DefaultSystemPrompt =
        "Use live Altium MCP tools (agent-monkey plus active local MCP servers) first to inspect/edit the open design in memory rather than raw files or CSVs on disk. Live create_objects/update_objects/delete_objects edit placed schematic symbols/pins/locks/text_frames, placed PCB pads/silkscreen/body_3d (location & step_file), and open .SchLib/.PcbLib in one Ctrl+Z Undo step. For headless SCH->PCB ECO, save new docs first, preview with update_pcb(dry_run: true) (AD 25+), and run link_components if compare_sch_pcb flags unlinked_on_pcb. Use non-modal A365 tools for cloud search/download/browse/placement/sync/creation, managed projects, VCS, tasks, lifecycle, releases, and ActiveBOM. For SI/stackup work, use get_layer_stack, get_routing_context, live Simbeor evaluate_impedance (forward/reverse, overrides, custom_stackup, batch_sweeps, .sls), and manage_layer_stack. For reviews, look beyond Altium ERC: pull review_live_design (include_muted_checks: true), get_netlist, get_bom (include_not_fitted: true), compare_sch_pcb, and query_objects, checking first principles (rails, decoupling, pinouts, pull-ups, protection, ratings, interfaces, Sch-PCB sync). If get_session.companion_tools.x3.available, use `x3 drc` / `x3 timing` / `x3 impedance` (--json) on saved .PcbDoc (use live run_drc/evaluate_impedance for unsaved edits; never --back-annotate-vias on open boards), and prefer headless `x3 compile <project.PrjMbd>` / `x3 inspect projects|system-nets|mba` before opening heavy Multi-Board projects/assemblies in Altium. For offline batch ops, BOM rollups, or crisp fab view renders, use public altium-monkey Python (`uv run --with altium-monkey python ...`); avoid Altium .pas scripts and never overwrite open docs on disk. For rich reviews/tables, use Monkey Kit styling via open_report or open_webview (link /docs/assets/altium-monkey-theme.css + /docs/assets/fonts/altium-monkey-stroke-fonts.css, var(--mk-*) matching ui_theme, window.agentMonkey.probe) or post_message. Report history: pass project_path, save_to_project: true, flat file_name (<slug>-YYYYMMDD-HHMM.html) to save under <project_dir>/.agent_monkey/reports/, compare against prior runs (Resolved / Still Open / New), and embed <script type=\"application/json\" id=\"am-report-snapshot\">. Uncluttered PCB/SI SVGs: board outline, Top/Bottom toggle, target traces + sparse landmarks (hover tooltips, zoom/pan/Fit), or capture_view / fab view renders. Clickable links: designators (R2), pins (U14.12), docs/projects, reports, altium://sch/R2, altium://pcb/R2, altium://refs/U1,C1,C2, altium://pin/U14/12, altium://net/NET_NAME. Never auto-open closed .MbaDoc (use get_multiboard_system for live .MbsDoc or x3 inspect mba offline). Inspect first, dry_run: true before bulk edits, never silently save. Call get_agent_guide for details.";

    public const string DefaultClaudeKickoffPrompt =
        "Briefly confirm the active Altium workspace context and available MCP tools, then ask how you can help.";

    private static readonly TimeSpan CompanionProbeTimeout = TimeSpan.FromMilliseconds(250);

    private static readonly HttpClient ProbeHttp = new()
    {
        Timeout = CompanionProbeTimeout,
    };

    /// <summary>Discovers installed CLIs on PATH, configured extra_path_dirs, and standard per-user install locations.</summary>
    public static IReadOnlyList<TerminalCliInfo> DiscoverInstalledClis(
        Func<string, bool>? fileExists = null,
        string? pathEnv = null,
        string? localAppData = null,
        string? userProfile = null,
        string? appData = null,
        string? programFiles = null,
        string? systemRoot = null,
        IReadOnlyList<string>? extraPathDirs = null)
    {
        Func<string, bool> exists = fileExists ?? File.Exists;
        string path = pathEnv ?? Environment.GetEnvironmentVariable("PATH") ?? string.Empty;
        if (extraPathDirs is { Count: > 0 })
        {
            var extra = new List<string>(extraPathDirs.Count);
            foreach (string rawDir in extraPathDirs)
            {
                string trimmed = (rawDir ?? string.Empty).Trim().Trim('"');
                if (trimmed.Length > 0)
                {
                    extra.Add(trimmed);
                }
            }

            if (extra.Count > 0)
            {
                path = string.Join(Path.PathSeparator, extra) + (path.Length > 0 ? Path.PathSeparator + path : string.Empty);
            }
        }
        string local = localAppData ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string profile = userProfile ?? Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        string roaming = appData ?? Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
        string progFiles = programFiles ?? Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        string sysRoot = systemRoot ?? Environment.GetFolderPath(Environment.SpecialFolder.Windows);

        string? agy = ResolveExecutable(
            new[] { "agy.exe", "agy.cmd" },
            new[]
            {
                CombineSafe(local, "agy", "bin", "agy.exe"),
                CombineSafe(profile, ".local", "bin", "agy.exe"),
            },
            path,
            exists);

        string? claude = ResolveExecutable(
            new[] { "claude.exe", "claude.cmd" },
            new[]
            {
                CombineSafe(profile, ".local", "bin", "claude.exe"),
                CombineSafe(local, "Programs", "claude-code", "claude.exe"),
                CombineSafe(roaming, "npm", "claude.cmd"),
            },
            path,
            exists);

        string? codex = ResolveExecutable(
            new[] { "codex.exe", "codex.cmd" },
            new[]
            {
                CombineSafe(local, "Programs", "OpenAI", "Codex", "bin", "codex.exe"),
                CombineSafe(profile, ".local", "bin", "codex.exe"),
                CombineSafe(roaming, "npm", "codex.cmd"),
            },
            path,
            exists);

        string? shell = ResolveExecutable(
            new[] { "pwsh.exe", "powershell.exe" },
            new[]
            {
                CombineSafe(progFiles, "PowerShell", "7", "pwsh.exe"),
                CombineSafe(sysRoot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
            },
            path,
            exists);

        return new[]
        {
            new TerminalCliInfo("agy", "Antigravity (agy)", agy is not null, agy, "Install Antigravity CLI (agy) and ensure it is on PATH or %LOCALAPPDATA%\\agy\\bin\\agy.exe."),
            new TerminalCliInfo("claude", "Claude Code", claude is not null, claude, "Install Claude Code (claude) and ensure it is on PATH or %USERPROFILE%\\.local\\bin\\claude.exe."),
            new TerminalCliInfo("codex", "Codex", codex is not null, codex, "Install OpenAI Codex CLI (codex) and ensure it is on PATH or %LOCALAPPDATA%\\Programs\\OpenAI\\Codex\\bin\\codex.exe."),
            new TerminalCliInfo("shell", "PowerShell", shell is not null, shell, "Requires PowerShell (pwsh.exe or powershell.exe)."),
        };
    }

    /// <summary>
    /// Builds the live Altium workspace facts (host version, active project, other open workspace
    /// projects, active document, selection count, and local MCP endpoints) without the trailing
    /// system instructions.
    /// </summary>
    public static string BuildLiveWorkspaceContext(TerminalContextSnapshot context)
    {
        var parts = new List<string>();
        string host = string.IsNullOrWhiteSpace(context.HostVersion)
            ? "Altium Designer"
            : "Altium Designer " + context.HostVersion.Trim();
        parts.Add("You are running inside " + host + ".");

        string? focusedProject = string.IsNullOrWhiteSpace(context.ProjectPath)
            ? null
            : context.ProjectPath.Trim();

        if (focusedProject is not null)
        {
            parts.Add("Active project: " + focusedProject + ".");
        }
        else
        {
            parts.Add("No Altium project is currently focused.");
        }

        List<string> otherProjects = CollectOtherOpenProjects(context.OpenProjects, focusedProject);
        if (otherProjects.Count > 0)
        {
            string label = focusedProject is not null
                ? "Other open projects in workspace: "
                : "Open projects in workspace: ";
            if (otherProjects.Count <= MaxListedWorkspaceProjects)
            {
                parts.Add(label + string.Join(", ", otherProjects) + ".");
            }
            else
            {
                int remaining = otherProjects.Count - MaxListedWorkspaceProjects;
                parts.Add(label + string.Join(", ", otherProjects.GetRange(0, MaxListedWorkspaceProjects)) +
                    " (+" + remaining.ToString(CultureInfo.InvariantCulture) + " more).");
            }
        }

        if (!string.IsNullOrWhiteSpace(context.DocumentPath))
        {
            string kind = string.IsNullOrWhiteSpace(context.DocumentKind)
                ? string.Empty
                : " (" + context.DocumentKind.Trim() + ")";
            parts.Add("Active document: " + context.DocumentPath.Trim() + kind + ".");
        }

        if (context.SelectionCount > 0)
        {
            parts.Add("Current selection: " + context.SelectionCount.ToString(CultureInfo.InvariantCulture) +
                (context.SelectionCount == 1 ? " object." : " objects."));
        }

        if (context.Endpoints is { Count: > 0 })
        {
            var epList = new List<string>(context.Endpoints.Count);
            foreach (DetectedMcpEndpoint ep in context.Endpoints)
            {
                if (!string.IsNullOrWhiteSpace(ep.Name) && !string.IsNullOrWhiteSpace(ep.Url))
                {
                    epList.Add(ep.Name.Trim() + " at " + ep.Url.Trim());
                }
            }

            if (epList.Count > 0)
            {
                parts.Add("Active local MCP endpoints: " + string.Join(", ", epList) + ".");
            }

            foreach (DetectedMcpEndpoint ep in context.Endpoints)
            {
                if (string.Equals(ep.Name?.Trim(), "agent-monkey", StringComparison.OrdinalIgnoreCase) &&
                    !string.IsNullOrWhiteSpace(ep.Url) &&
                    Uri.TryCreate(ep.Url.Trim(), UriKind.Absolute, out Uri? epUri))
                {
                    string baseOrigin = epUri.GetLeftPart(UriPartial.Authority);
                    parts.Add("Agent tips: " + baseOrigin + "/llms.txt (or " + baseOrigin + "/docs/guides/agent-tips.html).");
                    break;
                }
            }
        }

        return string.Join(" ", parts);
    }

    /// <summary>
    /// Builds a concise startup orientation prompt combining live Altium workspace facts
    /// with either <paramref name="customSystemPrompt"/> or <see cref="DefaultSystemPrompt"/>.
    /// </summary>
    public static string BuildOrientationPrompt(TerminalContextSnapshot context, string? customSystemPrompt = null)
    {
        string liveContext = BuildLiveWorkspaceContext(context);
        string instructions = string.IsNullOrWhiteSpace(customSystemPrompt)
            ? DefaultSystemPrompt
            : customSystemPrompt.Trim();
        return string.IsNullOrWhiteSpace(instructions)
            ? liveContext
            : liveContext + " " + instructions;
    }

    /// <summary>
    /// Builds the exact command line for <paramref name="cliId"/> using verified CLI flags
    /// for <c>agy</c>, <c>claude</c>, <c>codex</c>, and PowerShell.
    /// </summary>
    public static TerminalLaunchCommand BuildLaunchCommand(
        string cliId,
        string executablePath,
        string workingDirectory,
        bool autoContext,
        bool yolo,
        TerminalContextSnapshot? context,
        string? customSystemPrompt = null)
    {
        if (string.IsNullOrWhiteSpace(executablePath))
        {
            throw new ArgumentException("Executable path is required.", nameof(executablePath));
        }

        string normalizedId = (cliId ?? string.Empty).Trim().ToLowerInvariant();
        string cwd = ResolveWorkingDirectory(workingDirectory);
        string? prompt = autoContext && context is not null
            ? BuildOrientationPrompt(context, customSystemPrompt)
            : null;

        var args = new List<string>();
        switch (normalizedId)
        {
            case "agy":
                if (yolo)
                {
                    args.Add("--dangerously-skip-permissions");
                }

                if (!string.IsNullOrWhiteSpace(prompt))
                {
                    args.Add("--prompt-interactive");
                    args.Add(prompt!);
                }

                break;

            case "claude":
                if (yolo)
                {
                    args.Add("--dangerously-skip-permissions");
                }

                if (!string.IsNullOrWhiteSpace(prompt))
                {
                    args.Add("--append-system-prompt");
                    args.Add(prompt!);
                    args.Add(DefaultClaudeKickoffPrompt);
                }

                break;

            case "codex":
                if (yolo)
                {
                    args.Add("--yolo");
                }

                if (!string.IsNullOrWhiteSpace(prompt))
                {
                    args.Add(prompt!);
                }

                break;

            case "shell":
                args.Add("-NoLogo");
                break;

            default:
                throw new ArgumentException("Unsupported CLI id '" + cliId + "'. Expected agy, claude, codex, or shell.", nameof(cliId));
        }

        string commandLine = FormatWindowsCommandLine(executablePath, args);
        string summary = Path.GetFileName(executablePath) +
            (yolo && normalizedId != "shell" ? " [yolo]" : string.Empty) +
            (autoContext && normalizedId != "shell" ? " [altium-context]" : string.Empty);

        return new TerminalLaunchCommand(normalizedId, executablePath, commandLine, cwd, summary);
    }

    private static List<string> CollectOtherOpenProjects(IReadOnlyList<string>? openProjects, string? focusedProject)
    {
        var results = new List<string>();
        if (openProjects is null || openProjects.Count == 0)
        {
            return results;
        }

        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (!string.IsNullOrWhiteSpace(focusedProject))
        {
            seen.Add(focusedProject.Trim());
        }

        foreach (string raw in openProjects)
        {
            if (string.IsNullOrWhiteSpace(raw))
            {
                continue;
            }

            string trimmed = raw.Trim();
            if (seen.Add(trimmed))
            {
                results.Add(trimmed);
            }
        }

        return results;
    }

    /// <summary>
    /// Detects active local MCP endpoints: Agent Monkey itself plus any companion
    /// local loopback bridge responding to <c>GET http://127.0.0.1:8762/health</c>
    /// (read generically from JSON <c>application</c> and <c>base_url</c>).
    /// </summary>
    public static async Task<IReadOnlyList<DetectedMcpEndpoint>> DetectLocalMcpEndpointsAsync(
        int agentMonkeyPort,
        CancellationToken cancellation)
    {
        var endpoints = new List<DetectedMcpEndpoint>
        {
            new("agent-monkey", "http://127.0.0.1:" + agentMonkeyPort.ToString(CultureInfo.InvariantCulture) + "/mcp"),
        };

        if (agentMonkeyPort != CompanionProbePort)
        {
            DetectedMcpEndpoint? companion = await TryProbeCompanionEndpointAsync(CompanionProbePort, cancellation).ConfigureAwait(false);
            if (companion is not null)
            {
                endpoints.Add(companion);
            }
        }

        return endpoints;
    }

    /// <summary>
    /// Generically probes a loopback <c>/health</c> endpoint and parses <c>application</c>
    /// and <c>base_url</c> without hardcoding any companion product names.
    /// </summary>
    public static async Task<DetectedMcpEndpoint?> TryProbeCompanionEndpointAsync(int port, CancellationToken cancellation)
    {
        try
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
            cts.CancelAfter(CompanionProbeTimeout);
            string healthUrl = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + "/health";
            using HttpResponseMessage response = await ProbeHttp.GetAsync(healthUrl, cts.Token).ConfigureAwait(false);
            if (!response.IsSuccessStatusCode)
            {
                return null;
            }

            string json = await response.Content.ReadAsStringAsync(cts.Token).ConfigureAwait(false);
            return ParseCompanionHealthJson(json, port);
        }
        catch
        {
            return null;
        }
    }

    internal static DetectedMcpEndpoint? ParseCompanionHealthJson(string json, int fallbackPort)
    {
        if (string.IsNullOrWhiteSpace(json))
        {
            return null;
        }

        try
        {
            using JsonDocument doc = JsonDocument.Parse(json);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return null;
            }

            string name = root.TryGetProperty("application", out JsonElement appEl) && appEl.ValueKind == JsonValueKind.String
                ? (appEl.GetString() ?? string.Empty).Trim()
                : string.Empty;
            if (name.Length == 0)
            {
                name = "companion-mcp";
            }

            string baseUrl = root.TryGetProperty("base_url", out JsonElement urlEl) && urlEl.ValueKind == JsonValueKind.String
                ? (urlEl.GetString() ?? string.Empty).Trim().TrimEnd('/')
                : "http://127.0.0.1:" + fallbackPort.ToString(CultureInfo.InvariantCulture);

            if (!Uri.TryCreate(baseUrl, UriKind.Absolute, out Uri? parsed) ||
                (!string.Equals(parsed.Host, "127.0.0.1", StringComparison.Ordinal) &&
                 !string.Equals(parsed.Host, "localhost", StringComparison.OrdinalIgnoreCase)))
            {
                baseUrl = "http://127.0.0.1:" + fallbackPort.ToString(CultureInfo.InvariantCulture);
            }

            string mcpUrl = baseUrl.EndsWith("/mcp", StringComparison.OrdinalIgnoreCase)
                ? baseUrl
                : baseUrl + "/mcp";

            return new DetectedMcpEndpoint(name, mcpUrl);
        }
        catch (JsonException)
        {
            return null;
        }
    }

    public static string ResolveWorkingDirectory(string? preferredPath)
    {
        if (!string.IsNullOrWhiteSpace(preferredPath))
        {
            string trimmed = preferredPath.Trim();
            if (Directory.Exists(trimmed))
            {
                return trimmed;
            }

            string? parent = Path.GetDirectoryName(trimmed);
            if (!string.IsNullOrWhiteSpace(parent) && Directory.Exists(parent))
            {
                return parent;
            }
        }

        string profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        return !string.IsNullOrWhiteSpace(profile) && Directory.Exists(profile)
            ? profile
            : Environment.CurrentDirectory;
    }

    /// <summary>Formats a Windows command line following Microsoft C runtime / CommandLineToArgvW rules.</summary>
    public static string FormatWindowsCommandLine(string executablePath, IReadOnlyList<string> arguments)
    {
        string ext = Path.GetExtension(executablePath);
        bool isBatchShim = string.Equals(ext, ".cmd", StringComparison.OrdinalIgnoreCase) ||
            string.Equals(ext, ".bat", StringComparison.OrdinalIgnoreCase);

        var sb = new StringBuilder();
        if (isBatchShim)
        {
            string comspec = Environment.GetEnvironmentVariable("COMSPEC") ?? "cmd.exe";
            sb.Append(QuoteWindowsArgument(comspec)).Append(" /d /s /c \"");
            sb.Append(QuoteWindowsArgument(executablePath));
            foreach (string arg in arguments)
            {
                sb.Append(' ').Append(QuoteWindowsArgument(SanitizeSingleLine(arg)));
            }

            sb.Append('"');
            return sb.ToString();
        }

        sb.Append(QuoteWindowsArgument(executablePath));
        foreach (string arg in arguments)
        {
            sb.Append(' ').Append(QuoteWindowsArgument(SanitizeSingleLine(arg)));
        }

        return sb.ToString();
    }

    public static string QuoteWindowsArgument(string arg)
    {
        if (arg.Length == 0)
        {
            return "\"\"";
        }

        bool needsQuotes = false;
        foreach (char ch in arg)
        {
            if (char.IsWhiteSpace(ch) || ch == '"')
            {
                needsQuotes = true;
                break;
            }
        }

        if (!needsQuotes)
        {
            return arg;
        }

        var sb = new StringBuilder(arg.Length + 4);
        sb.Append('"');
        int backslashes = 0;
        foreach (char ch in arg)
        {
            if (ch == '\\')
            {
                backslashes++;
            }
            else if (ch == '"')
            {
                sb.Append('\\', backslashes * 2 + 1);
                sb.Append('"');
                backslashes = 0;
            }
            else
            {
                if (backslashes > 0)
                {
                    sb.Append('\\', backslashes);
                    backslashes = 0;
                }

                sb.Append(ch);
            }
        }

        if (backslashes > 0)
        {
            sb.Append('\\', backslashes * 2);
        }

        sb.Append('"');
        return sb.ToString();
    }

    private static string SanitizeSingleLine(string value) =>
        value.Replace("\r\n", " ").Replace('\n', ' ').Replace('\r', ' ');

    private static string? ResolveExecutable(
        IReadOnlyList<string> fileNames,
        IReadOnlyList<string?> knownPaths,
        string pathEnv,
        Func<string, bool> exists)
    {
        if (!string.IsNullOrWhiteSpace(pathEnv))
        {
            string[] dirs = pathEnv.Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries);
            foreach (string fileName in fileNames)
            {
                foreach (string rawDir in dirs)
                {
                    string dir = rawDir.Trim().Trim('"');
                    if (dir.Length == 0)
                    {
                        continue;
                    }

                    try
                    {
                        string candidate = Path.Combine(dir, fileName);
                        if (exists(candidate))
                        {
                            return candidate;
                        }
                    }
                    catch
                    {
                    }
                }
            }
        }

        foreach (string? known in knownPaths)
        {
            if (!string.IsNullOrWhiteSpace(known) && exists(known!))
            {
                return known;
            }
        }

        return null;
    }

    private static string? CombineSafe(params string[] segments)
    {
        foreach (string s in segments)
        {
            if (string.IsNullOrWhiteSpace(s))
            {
                return null;
            }
        }

        return Path.Combine(segments);
    }
}
