using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

namespace AgentMonkey.Core.Http;

/// <summary>
/// Serves the packaged static Monkey Kit HTML documentation under <c>/docs/</c>
/// on the loopback server. Read-only, path-traversal safe, and restricted to
/// known static web asset extensions.
/// </summary>
internal static class StaticDocsHandler
{
    public const string RoutePrefix = "/docs";
    public const string LlmsTxtRoute = "/llms.txt";

    private static readonly IReadOnlyDictionary<string, string> ContentTypes = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
    {
        [".html"] = "text/html; charset=utf-8",
        [".css"] = "text/css; charset=utf-8",
        [".js"] = "application/javascript; charset=utf-8",
        [".json"] = "application/json; charset=utf-8",
        [".svg"] = "image/svg+xml",
        [".png"] = "image/png",
        [".ico"] = "image/x-icon",
        [".woff2"] = "font/woff2",
        [".txt"] = "text/plain; charset=utf-8",
    };

    public static bool IsDocsPath(string path) =>
        string.Equals(path, RoutePrefix, StringComparison.Ordinal) ||
        path.StartsWith(RoutePrefix + "/", StringComparison.Ordinal) ||
        path.StartsWith(RoutePrefix + "?", StringComparison.Ordinal);

    public static bool IsLlmsTxtPath(string path) =>
        string.Equals(path, LlmsTxtRoute, StringComparison.Ordinal) ||
        path.StartsWith(LlmsTxtRoute + "?", StringComparison.Ordinal);

    public static HttpResponse HandleLlmsTxt(
        HttpRequest request,
        string? docsDirectory,
        int port,
        Func<int, string, string, HttpResponse> error)
    {
        if (!string.Equals(request.Method, "GET", StringComparison.Ordinal) &&
            !string.Equals(request.Method, "HEAD", StringComparison.Ordinal))
        {
            HttpResponse refused = error(405, "method_not_allowed", request.Path + " accepts GET or HEAD only.");
            refused.ExtraHeaders["Allow"] = "GET, HEAD";
            return refused;
        }

        string baseUrl = "http://127.0.0.1:" + port.ToString(System.Globalization.CultureInfo.InvariantCulture);
        string? content = null;
        if (!string.IsNullOrWhiteSpace(docsDirectory))
        {
            string filePath = Path.Combine(docsDirectory, "llms.txt");
            if (File.Exists(filePath))
            {
                content = File.ReadAllText(filePath, Encoding.UTF8)
                    .Replace("http://127.0.0.1:8770", baseUrl, StringComparison.Ordinal);
            }
        }

        content ??= BuildFallbackLlmsTxt(baseUrl);
        if (string.Equals(request.Method, "HEAD", StringComparison.Ordinal))
        {
            return new HttpResponse(200, Array.Empty<byte>(), "text/plain; charset=utf-8");
        }

        return new HttpResponse(200, Encoding.UTF8.GetBytes(content), "text/plain; charset=utf-8");
    }

    private static string BuildFallbackLlmsTxt(string baseUrl) =>
        "# Agent Monkey for Altium Designer\n\n" +
        "> Live loopback MCP and HTTP bridge running inside Altium Designer.\n\n" +
        "## Quick Rules for AI Agents\n" +
        "- Always use live Altium MCP tools (`get_session`, `list_projects`, `get_project_summary`, `get_bom`, `get_netlist`, `query_objects`, `review_live_design`, `compare_sch_pcb`, `update_pcb`, `link_components`, `get_layer_stack`, `evaluate_impedance`, `manage_layer_stack`, `run_drc`, `capture_view`, `get_agent_guide`) before reading files on disk.\n" +
        "- For headless Schematic-to-PCB ECO, save brand-new `.PrjPcb`/`.SchDoc`/`.PcbDoc` documents first via `save_documents`, preview with `update_pcb(dry_run: true)` (Altium Designer 25+), and run `link_components` (AD 24.10-26.12) whenever `compare_sch_pcb` reports `unlinked_on_pcb`.\n" +
        "- For controlled impedance and stackup SI work, run Altium's live Simbeor 2D field solver via `evaluate_impedance` (forward, reverse_width, reverse_gap, stackup_overrides, standalone custom_stackup, multi-layer batch_sweeps, `.sls` export) and use `manage_layer_stack` for stackup/profile edits, exports, and PNG cross-section diagrams (`render_diagram`).\n" +
        "- For design reviews, look well beyond Altium ERC: pull the compilation report, live netlist, BOM, and schematic/PCB objects, and inspect the circuit from first principles (power rails, decoupling, pinouts, pull-ups, protection, ratings, interfaces, and schematic-to-PCB match).\n" +
        "- Public `altium-monkey` Python library on PyPI (`uv run --with altium-monkey python ...`) is available for offline batch analysis, custom BOM rollups, special file operations, and custom schematic/PCB renders (never overwrite a file on disk while Altium has it open).\n" +
        "- Optional companion CLI `x3` (reported in `get_session.companion_tools.x3`): when available, run `x3 drc <board.PcbDoc> --velocity-source field-solver --rules ... --json`, `x3 timing <board.PcbDoc> --json`, and `x3 impedance <board.PcbDoc> --json` (profile audits) or `--net NET | --diff-pair PAIR | --point X,Y --layer L [--sweep-freq ...] [--svg out.svg] --json` (routed-trace Z0(s)/antipad-void slicing and routed-trace parasitic C in pF) on saved boards (`evaluate_impedance`/`run_drc` operate on live Altium memory; save first for `x3`, and never run `--back-annotate-vias` onto an open `.PcbDoc`). Download optionally from https://github.com/wavenumber-eng/altium_monkey/releases.\n" +
        "- Prefer interactive HTML reports (`open_report` for automatic Monkey Kit theme, or `open_webview` linking `/docs/assets/altium-monkey-theme.css` and `/docs/assets/fonts/altium-monkey-stroke-fonts.css` with `var(--mk-*)` CSS tokens instead of hardcoded colors).\n" +
        "- Avoid opening or updating closed 3D multi-board assemblies (`.MbaDoc`) unless explicitly asked for 3D mechanical checks or STEP export.\n" +
        "- Query before editing, pass `dry_run: true` on complex batches, and never silently save Altium documents.\n\n" +
        "## Clickable Live Links in Agent Terminal\n" +
        "- Plain text: component designators (`R2`, `U14`, `U1A`), component+pin (`U14.12`, `J3-4`), Altium docs (`Power.SchDoc`, `Board.PcbDoc`), projects (`Board.PrjPcb`), local report URLs, and `.agent_monkey/reports/*.html` paths.\n" +
        "- Explicit `altium://` links: `altium://R2`, `altium://sch/R2`, `altium://pcb/R2`, `altium://refs/U1,C1,C2,R4`, `altium://pin/U14/12`, `altium://net/NET_NAME`, `altium://doc/Power.SchDoc`, `altium://project/Board.PrjPcb`, `altium://symbol/Lib.SchLib/Part`, `altium://footprint/Lib.PcbLib/Footprint`.\n\n" +
        "## Documentation\n" +
        "- [Agent Tips & Tricks](" + baseUrl + "/docs/guides/agent-tips.html): Area-by-area Altium workflows and gotchas (also via `get_agent_guide`).\n" +
        "- [Agent Terminal](" + baseUrl + "/docs/guides/agent-terminal.html): Embedded terminal, startup prompt, and live link syntax.\n" +
        "- [API & MCP Reference](" + baseUrl + "/docs/api/index.html): Complete MCP tool and HTTP endpoint reference.\n";

    public static HttpResponse Handle(
        HttpRequest request,
        string? docsDirectory,
        Func<int, string, string, HttpResponse> error)
    {
        if (!string.Equals(request.Method, "GET", StringComparison.Ordinal) &&
            !string.Equals(request.Method, "HEAD", StringComparison.Ordinal))
        {
            HttpResponse refused = error(405, "method_not_allowed", request.Path + " accepts GET or HEAD only.");
            refused.ExtraHeaders["Allow"] = "GET, HEAD";
            return refused;
        }

        string pathOnly = StripQuery(request.Path);
        if (string.Equals(pathOnly, RoutePrefix, StringComparison.Ordinal))
        {
            var redirect = new HttpResponse(302, Array.Empty<byte>(), "text/plain; charset=utf-8");
            redirect.ExtraHeaders["Location"] = "/docs/index.html";
            return redirect;
        }

        if (string.IsNullOrWhiteSpace(docsDirectory) || !Directory.Exists(docsDirectory))
        {
            return error(404, "docs_unavailable", "Packaged Agent Monkey documentation was not found.");
        }

        string relative = pathOnly.Substring(RoutePrefix.Length + 1);
        return ServeRelativeFile(request.Method, docsDirectory, relative, pathOnly, error);
    }

    internal static HttpResponse ServeRelativeFile(
        string method,
        string? rootDirectory,
        string relative,
        string pathOnly,
        Func<int, string, string, HttpResponse> error)
    {
        if (string.IsNullOrWhiteSpace(rootDirectory) || !Directory.Exists(rootDirectory))
        {
            return error(404, "docs_unavailable", "Static directory was not found.");
        }

        if (relative.Length == 0 || relative.EndsWith("/", StringComparison.Ordinal))
        {
            relative += "index.html";
        }

        string decoded;
        try
        {
            decoded = Uri.UnescapeDataString(relative);
        }
        catch (UriFormatException)
        {
            return error(400, "invalid_path", "Malformed static asset path.");
        }

        if (decoded.Contains('\0') || decoded.Contains('\\') || decoded.Contains(':'))
        {
            return error(400, "invalid_path", "Invalid static asset path.");
        }

        string[] segments = decoded.Split('/');
        foreach (string segment in segments)
        {
            if (segment.Length == 0 || segment == "." || segment == "..")
            {
                return error(400, "invalid_path", "Invalid static asset path.");
            }
        }

        string rootFull = Path.GetFullPath(rootDirectory);
        string rootPrefix = rootFull.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar) + Path.DirectorySeparatorChar;
        string candidate = Path.GetFullPath(Path.Combine(rootFull, Path.Combine(segments)));
        if (!candidate.StartsWith(rootPrefix, StringComparison.OrdinalIgnoreCase))
        {
            return error(403, "forbidden", "Path escapes the allowed directory.");
        }

        string ext = Path.GetExtension(candidate);
        if (!ContentTypes.TryGetValue(ext, out string? contentType))
        {
            return error(404, "not_found", "No allowed static asset exists at " + pathOnly + ".");
        }

        if (!File.Exists(candidate))
        {
            return error(404, "not_found", "No file exists at " + pathOnly + ".");
        }

        if (string.Equals(method, "HEAD", StringComparison.Ordinal))
        {
            return new HttpResponse(200, Array.Empty<byte>(), contentType);
        }

        byte[] payload = File.ReadAllBytes(candidate);
        return new HttpResponse(200, payload, contentType);
    }

    private static string StripQuery(string target)
    {
        int q = target.IndexOf('?');
        return q < 0 ? target : target.Substring(0, q);
    }
}
