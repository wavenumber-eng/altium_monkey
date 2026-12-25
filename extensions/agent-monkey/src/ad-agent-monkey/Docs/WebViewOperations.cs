#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.Activity;
using AgentMonkey.Core.Guides;
using AgentMonkey.Core.Http;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Reports;
using RT_ClientServerInterface;

namespace AgentMonkey.Altium.Docs;

/// <summary>
/// Implements <c>open_webview</c>, <c>open_report</c>, <c>post_message</c>,
/// <c>get_agent_guide</c>, and live read-only WebView cross-probing.
/// </summary>
internal static class WebViewOperations
{
    internal static void Register(
        IDictionary<string, HostOperation> operations,
        Func<AgentMonkeyServer?> getServer,
        ActivityLogStore activity,
        Func<string, string, bool> openInWebView,
        Action refreshPanel,
        Action focusPanel)
    {
        operations["open_webview"] = (input, output) => OpenWebView(input, output, getServer, openInWebView, refreshPanel);
        operations["open_report"] = (input, output) => OpenReport(input, output, getServer, openInWebView, refreshPanel);
        operations["post_message"] = (input, output) => PostMessage(input, output, activity, focusPanel);
        operations["get_agent_guide"] = (input, output) => GetAgentGuide(input, output, getServer);
    }

    internal static ViewProbeResult ExecuteViewProbe(IClient client, ViewProbeRequest request)
    {
        try
        {
            if (string.Equals(request.Action, "show_objects", StringComparison.Ordinal) ||
                string.Equals(request.Action, "show_violation", StringComparison.Ordinal))
            {
                if (request.ObjectIds.Count == 0)
                {
                    string openedPath = Selection.OpenDocumentDirect(client, request.DocumentPath);
                    return new ViewProbeResult(true, 200, "ok", "Opened " + Path.GetFileName(openedPath) + ".");
                }

                (string path, List<string> shown) = Selection.ShowDirect(client, request.DocumentPath, request.ObjectIds);
                string message = shown.Count > 0
                    ? "Focused " + shown.Count.ToString(CultureInfo.InvariantCulture) + " object" + (shown.Count == 1 ? string.Empty : "s") + " in " + Path.GetFileName(path) + "."
                    : "Opened " + Path.GetFileName(path) + " (none of the requested object IDs were found).";
                return new ViewProbeResult(true, 200, "ok", message);
            }

            if (string.Equals(request.Action, "show_designator", StringComparison.Ordinal))
            {
                if (string.IsNullOrWhiteSpace(request.Designator))
                {
                    return new ViewProbeResult(false, 400, "invalid_input", "designator is required for show_designator.");
                }

                (bool found, string summary, _) = Selection.ShowDesignatorDirect(
                    client,
                    request.Designator!,
                    string.IsNullOrWhiteSpace(request.DocumentPath) ? null : request.DocumentPath,
                    request.TargetKind);
                return new ViewProbeResult(found, found ? 200 : 404, found ? "ok" : "designator_not_found", summary);
            }

            if (string.Equals(request.Action, "show_designators", StringComparison.Ordinal))
            {
                if (request.Designators is null || request.Designators.Count == 0)
                {
                    return new ViewProbeResult(false, 400, "invalid_input", "designators array is required for show_designators.");
                }

                (bool found, string summary, _) = Selection.ShowDesignatorsDirect(
                    client,
                    request.Designators,
                    string.IsNullOrWhiteSpace(request.DocumentPath) ? null : request.DocumentPath,
                    request.TargetKind);
                return new ViewProbeResult(found, found ? 200 : 404, found ? "ok" : "designators_not_found", summary);
            }

            if (string.Equals(request.Action, "show_pin", StringComparison.Ordinal))
            {
                if (string.IsNullOrWhiteSpace(request.Designator) || string.IsNullOrWhiteSpace(request.Pin))
                {
                    return new ViewProbeResult(false, 400, "invalid_input", "designator and pin are required for show_pin.");
                }

                (bool found, string summary, _) = Selection.ShowPinDirect(
                    client,
                    request.Designator!,
                    request.Pin!,
                    string.IsNullOrWhiteSpace(request.DocumentPath) ? null : request.DocumentPath,
                    request.TargetKind);
                return new ViewProbeResult(found, found ? 200 : 404, found ? "ok" : "pin_not_found", summary);
            }

            if (string.Equals(request.Action, "show_library_item", StringComparison.Ordinal))
            {
                if (string.IsNullOrWhiteSpace(request.LibraryItem))
                {
                    return new ViewProbeResult(false, 400, "invalid_input", "library_item is required for show_library_item.");
                }

                (bool found, string summary, _) = Selection.ShowLibraryItemDirect(
                    client,
                    string.IsNullOrWhiteSpace(request.DocumentPath) ? null : request.DocumentPath,
                    request.LibraryItem!,
                    request.LibraryIsSymbol);
                return new ViewProbeResult(found, found ? 200 : 404, found ? "ok" : "library_item_not_found", summary);
            }

            if (string.Equals(request.Action, "focus_project", StringComparison.Ordinal))
            {
                string projTarget = !string.IsNullOrWhiteSpace(request.ProjectPath) ? request.ProjectPath! : request.DocumentPath;
                if (string.IsNullOrWhiteSpace(projTarget))
                {
                    return new ViewProbeResult(false, 400, "invalid_input", "project_path is required for focus_project.");
                }

                (bool found, string summary, _) = Selection.FocusProjectDirect(client, projTarget);
                return new ViewProbeResult(found, found ? 200 : 404, found ? "ok" : "project_not_open", summary);
            }

            if (string.Equals(request.Action, "show_net", StringComparison.Ordinal))
            {
                if (string.IsNullOrWhiteSpace(request.NetName))
                {
                    return new ViewProbeResult(false, 400, "invalid_input", "net_name is required for show_net.");
                }

                if (!string.IsNullOrWhiteSpace(request.DocumentPath))
                {
                    (string path, int count) = Selection.ShowNetDirect(client, request.DocumentPath, request.NetName);
                    string message = count > 0
                        ? "Highlighted net " + request.NetName + " (" + count.ToString(CultureInfo.InvariantCulture) + " objects) in " + Path.GetFileName(path) + "."
                        : "Opened " + Path.GetFileName(path) + " (no primitives matched net " + request.NetName + ").";
                    return new ViewProbeResult(true, 200, "ok", message);
                }

                foreach (RT_Workspace.IProject proj in LiveDesign.OpenProjects())
                {
                    foreach (RT_Workspace.IDocument doc in LiveDesign.LogicalDocuments(proj))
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
                            (string matchedPath, int count) = Selection.ShowNetDirect(client, p, request.NetName);
                            if (count > 0)
                            {
                                return new ViewProbeResult(true, 200, "ok", "Highlighted net " + request.NetName + " (" + count.ToString(CultureInfo.InvariantCulture) + " objects) in " + Path.GetFileName(matchedPath) + ".");
                            }
                        }
                        catch
                        {
                        }
                    }
                }

                return new ViewProbeResult(false, 404, "net_not_found", "Net '" + request.NetName + "' was not found in open schematic documents.");
            }

            if (string.Equals(request.Action, "open_document", StringComparison.Ordinal))
            {
                string openedPath = Selection.OpenDocumentDirect(client, request.DocumentPath);
                return new ViewProbeResult(true, 200, "ok", "Focused " + Path.GetFileName(openedPath) + ".");
            }

            return new ViewProbeResult(false, 403, "forbidden_probe_action", "Cross-probe action is not allowed: " + request.Action);
        }
        catch (OperationException ex)
        {
            return new ViewProbeResult(false, ex.Status, ex.Code, ex.Message);
        }
        catch (Exception ex)
        {
            return new ViewProbeResult(false, 500, "probe_failed", "Cross-probe failed: " + ex.Message);
        }
    }

    private static void OpenWebView(
        JsonElement input,
        Utf8JsonWriter output,
        Func<AgentMonkeyServer?> getServer,
        Func<string, string, bool> openInWebView,
        Action refreshPanel)
    {
        string? filePath = ObjectEdits.Text(input, "file_path");
        string? html = ObjectEdits.Text(input, "html");
        string? projectPath = ObjectEdits.Text(input, "project_path");
        string? fileName = ObjectEdits.Text(input, "file_name");
        bool saveToProject = ObjectEdits.Flag(input, "save_to_project") ?? true;
        if (saveToProject && string.IsNullOrWhiteSpace(projectPath))
        {
            projectPath = TryGetFocusedProjectPath();
        }

        bool openInAltium = ObjectEdits.Flag(input, "open_in_altium") ?? true;
        string title = ObjectEdits.Text(input, "title")?.Trim() ?? string.Empty;
        if (title.Length == 0)
        {
            title = "Agent Monkey Report";
        }

        if (string.IsNullOrWhiteSpace(filePath) && string.IsNullOrWhiteSpace(html))
        {
            throw OperationException.BadInput("Provide either file_path (local .html file) or html (inline HTML string).");
        }

        if (!string.IsNullOrWhiteSpace(filePath) && !string.IsNullOrWhiteSpace(html))
        {
            throw OperationException.BadInput("Provide either file_path or html, not both.");
        }

        AgentMonkeyServer? server = getServer();
        var warnings = new List<string>();
        string? savedPath = null;
        string url;

        if (!string.IsNullOrWhiteSpace(filePath))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(filePath, out string fullPath))
            {
                throw OperationException.BadInput("file_path must be an absolute path to a local .html file.");
            }

            if (!File.Exists(fullPath))
            {
                throw OperationException.NotFound("file_not_found", "HTML file was not found: " + fullPath);
            }

            string ext = Path.GetExtension(fullPath);
            if (!string.Equals(ext, ".html", StringComparison.OrdinalIgnoreCase) &&
                !string.Equals(ext, ".htm", StringComparison.OrdinalIgnoreCase))
            {
                throw OperationException.BadInput("file_path must point to an .html or .htm file.");
            }

            if (server is not null)
            {
                string rel = server.Views.RegisterFile(fullPath, title, enableProbe: true);
                url = server.BaseUrl + rel;
            }
            else
            {
                url = new Uri(fullPath).AbsoluteUri;
                warnings.Add("Loopback server unavailable; opened file:// URL directly.");
            }
        }
        else
        {
            if (saveToProject && !string.IsNullOrWhiteSpace(projectPath))
            {
                if (!ReadOperations.TryNormalizeAbsolutePath(projectPath, out string normProject))
                {
                    throw OperationException.BadInput("project_path must be an absolute path.");
                }

                try
                {
                    savedPath = ProjectReportsStore.SaveHtmlReport(normProject, fileName, title, html!);
                }
                catch (ArgumentException ex)
                {
                    throw OperationException.BadInput(ex.Message);
                }

                if (server is not null)
                {
                    string rel = server.Views.RegisterFile(savedPath, title, enableProbe: true);
                    url = server.BaseUrl + rel;
                }
                else
                {
                    url = new Uri(savedPath).AbsoluteUri;
                    warnings.Add("Loopback server unavailable; opened saved file:// URL directly.");
                }
            }
            else
            {
                if (server is null)
                {
                    throw new OperationException(503, "server_unavailable", "Loopback server is not running; cannot serve inline HTML.");
                }

                string rel = server.Views.RegisterInlineHtml(html!, title, enableProbe: true);
                url = server.BaseUrl + rel;
            }
        }

        bool openedInWebView = false;
        if (openInAltium)
        {
            openedInWebView = openInWebView(url, title);
            if (!openedInWebView)
            {
                warnings.Add("Embedded Altium WebView was unavailable; opened in the default system browser.");
            }
        }

        refreshPanel();

        output.WriteStartObject();
        output.WriteString("type", "agent_monkey.webview_result");
        output.WriteString("version", "a0");
        output.WriteString("source", "live");
        output.WriteString("url", url);
        if (DynamicViewsRegistry.ExtractToken(url) is string webViewToken)
        {
            output.WriteString("view_token", webViewToken);
        }

        output.WriteString("title", title);
        if (savedPath is not null)
        {
            output.WriteString("saved_path", savedPath);
        }

        output.WriteBoolean("opened_in_webview", openedInWebView);
        output.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            output.WriteStringValue(w);
        }

        output.WriteEndArray();
        output.WriteEndObject();
    }

    private static void OpenReport(
        JsonElement input,
        Utf8JsonWriter output,
        Func<AgentMonkeyServer?> getServer,
        Func<string, string, bool> openInWebView,
        Action refreshPanel)
    {
        string template = ObjectEdits.Text(input, "template")?.Trim().ToLowerInvariant() ?? "design_review";
        if (template != "design_review" && template != "multiboard_system" && template != "custom")
        {
            template = "design_review";
        }

        string title = ObjectEdits.Text(input, "title")?.Trim() ?? string.Empty;
        if (title.Length == 0)
        {
            throw OperationException.BadInput("title is required for open_report.");
        }

        string? projectPath = ObjectEdits.Text(input, "project_path");
        string? fileName = ObjectEdits.Text(input, "file_name");
        bool saveToProject = ObjectEdits.Flag(input, "save_to_project") ?? true;
        if (saveToProject && string.IsNullOrWhiteSpace(projectPath))
        {
            projectPath = TryGetFocusedProjectPath();
        }

        bool openInAltium = ObjectEdits.Flag(input, "open_in_altium") ?? true;

        var warnings = new List<string>();
        AgentMonkeyServer? server = getServer();
        string? savedPath = null;
        string url;
        bool probeEnabled = server is not null;

        string? hostUiTheme = UiThemeDetector.Read().Theme;

        if (saveToProject && !string.IsNullOrWhiteSpace(projectPath))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(projectPath, out string normProject))
            {
                throw OperationException.BadInput("project_path must be an absolute path.");
            }

            string reportsDir;
            string safeFileName;
            try
            {
                reportsDir = ProjectReportsStore.EnsureReportsDirectory(normProject);
                safeFileName = ProjectReportsStore.SanitizeReportFileName(fileName, title);
            }
            catch (ArgumentException ex)
            {
                throw OperationException.BadInput(ex.Message);
            }

            string html = ReportRenderer.Render(input, (srcImg, idx) =>
            {
                string? copied = ProjectReportsStore.CopyReportImageAsset(reportsDir, safeFileName, srcImg, idx);
                if (copied is null)
                {
                    warnings.Add("Skipped missing or unsupported report image: " + srcImg);
                }

                return copied;
            }, defaultUiTheme: hostUiTheme);

            savedPath = ProjectReportsStore.SaveHtmlReport(normProject, safeFileName, title, html);
            if (server is not null)
            {
                string rel = server.Views.RegisterFile(savedPath, title, enableProbe: true);
                url = server.BaseUrl + rel;
            }
            else
            {
                url = new Uri(savedPath).AbsoluteUri;
                warnings.Add("Loopback server unavailable; opened saved report via file:// (live cross-probe disabled).");
            }
        }
        else
        {
            if (server is null)
            {
                throw new OperationException(503, "server_unavailable", "Loopback server is not running; provide project_path to save the report or restart Agent Monkey.");
            }

            var inMemoryAssets = new Dictionary<string, byte[]>(StringComparer.Ordinal);
            string html = ReportRenderer.Render(input, (srcImg, idx) =>
            {
                if (!Path.IsPathRooted(srcImg) || !File.Exists(srcImg))
                {
                    warnings.Add("Skipped missing report image: " + srcImg);
                    return null;
                }

                string ext = Path.GetExtension(srcImg).ToLowerInvariant();
                if (ext != ".png" && ext != ".jpg" && ext != ".jpeg" && ext != ".svg" && ext != ".webp" && ext != ".gif")
                {
                    warnings.Add("Skipped unsupported report image format: " + srcImg);
                    return null;
                }

                string key = "img/img-" + idx.ToString(CultureInfo.InvariantCulture) + ext;
                inMemoryAssets[key] = File.ReadAllBytes(srcImg);
                return key;
            }, defaultUiTheme: hostUiTheme);

            string rel = server.Views.RegisterInlineHtml(html, title, enableProbe: true, inMemoryAssets.Count > 0 ? inMemoryAssets : null);
            url = server.BaseUrl + rel;
        }

        bool openedInWebView = false;
        if (openInAltium)
        {
            openedInWebView = openInWebView(url, title);
            if (!openedInWebView)
            {
                warnings.Add("Embedded Altium WebView was unavailable; opened in the default system browser.");
            }
        }

        refreshPanel();

        output.WriteStartObject();
        output.WriteString("type", "agent_monkey.report_result");
        output.WriteString("version", "a0");
        output.WriteString("source", "live");
        output.WriteString("template", template);
        output.WriteString("title", title);
        output.WriteString("url", url);
        if (DynamicViewsRegistry.ExtractToken(url) is string reportViewToken)
        {
            output.WriteString("view_token", reportViewToken);
        }
        if (savedPath is not null)
        {
            output.WriteString("saved_path", savedPath);
        }

        output.WriteBoolean("opened_in_webview", openedInWebView);
        output.WriteBoolean("probe_enabled", probeEnabled);
        output.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            output.WriteStringValue(w);
        }

        output.WriteEndArray();
        output.WriteEndObject();
    }

    private static void PostMessage(
        JsonElement input,
        Utf8JsonWriter output,
        ActivityLogStore activity,
        Action focusPanel)
    {
        string level = ObjectEdits.Text(input, "level") ?? "info";
        string title = ObjectEdits.Text(input, "title")?.Trim() ?? string.Empty;
        if (title.Length == 0)
        {
            throw OperationException.BadInput("title is required for post_message.");
        }

        string? body = ObjectEdits.Text(input, "body");
        string? source = ObjectEdits.Text(input, "source");
        string? reportPath = ObjectEdits.Text(input, "report_path");
        string? reportUrl = ObjectEdits.Text(input, "report_url");
        string? documentPath = ObjectEdits.Text(input, "document_path");
        bool focus = ObjectEdits.Flag(input, "focus_panel") ?? false;

        List<string>? objectIds = null;
        if (input.TryGetProperty("object_ids", out JsonElement idsEl) && idsEl.ValueKind == JsonValueKind.Array)
        {
            objectIds = idsEl.EnumerateArray()
                .Where(e => e.ValueKind == JsonValueKind.String)
                .Select(e => e.GetString() ?? string.Empty)
                .Where(s => !string.IsNullOrWhiteSpace(s))
                .ToList();
        }

        ActivityEntry entry = activity.AddMessage(
            level,
            title,
            body,
            source,
            reportPath,
            reportUrl,
            documentPath,
            objectIds);

        bool panelFocused = false;
        if (focus)
        {
            try
            {
                focusPanel();
                panelFocused = true;
            }
            catch (Exception ex)
            {
                ModuleLog.Info("post_message could not focus panel: " + ex.Message);
            }
        }

        output.WriteStartObject();
        output.WriteString("type", "agent_monkey.post_message_result");
        output.WriteString("version", "a0");
        output.WriteString("id", entry.Id);
        output.WriteString("timestamp_utc", entry.TimestampUtc.ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", CultureInfo.InvariantCulture));
        output.WriteString("level", entry.Level);
        output.WriteString("title", entry.Title);
        output.WriteBoolean("panel_focused", panelFocused);
        output.WriteEndObject();
    }

    private static void GetAgentGuide(
        JsonElement input,
        Utf8JsonWriter output,
        Func<AgentMonkeyServer?> getServer)
    {
        string topic = ObjectEdits.Text(input, "topic")?.Trim().ToLowerInvariant() ?? "all";
        if (topic.Length == 0)
        {
            topic = "all";
        }

        IReadOnlyList<AgentGuideCatalog.Section> sections = AgentGuideCatalog.GetSections(topic);
        AgentMonkeyServer? server = getServer();
        string baseUrl = server?.BaseUrl ?? ("http://127.0.0.1:" + AgentMonkeyServer.DefaultPort);

        output.WriteStartObject();
        output.WriteString("type", "agent_monkey.agent_guide");
        output.WriteString("version", "a0");
        output.WriteString("topic", topic);
        output.WriteString("docs_url", baseUrl + "/docs/guides/agent-tips.html");
        output.WriteStartArray("sections");
        foreach (AgentGuideCatalog.Section section in sections)
        {
            output.WriteStartObject();
            output.WriteString("topic", section.Topic);
            output.WriteString("title", section.Title);
            output.WriteStartArray("tips");
            foreach (string tip in section.Tips)
            {
                output.WriteStringValue(tip);
            }

            output.WriteEndArray();
            output.WriteEndObject();
        }

        output.WriteEndArray();
        output.WriteEndObject();
    }

    private static string? TryGetFocusedProjectPath()
    {
        try
        {
            string focused = LiveDesign.FocusedProjectPath();
            return !string.IsNullOrWhiteSpace(focused) && Path.IsPathRooted(focused) ? focused : null;
        }
        catch
        {
            return null;
        }
    }
}
