using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Net;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace AgentMonkey.Core.Reports;

/// <summary>
/// Renders Monkey Kit-styled interactive HTML reports (<c>design_review</c>,
/// <c>multiboard_system</c>, and <c>custom</c>) with customizable theme/style,
/// attached screenshots, and live CSRF-proof Altium cross-probe buttons.
/// Saved HTML contains <see cref="ProbeBootstrapMarker"/> with zero secrets;
/// <c>DynamicViewsRegistry</c> injects an ephemeral per-view probe nonce at serve time.
/// </summary>
public static class ReportRenderer
{
    public const string ProbeBootstrapMarker = "<!--AGENT_MONKEY_PROBE_BOOTSTRAP-->";

    private static readonly Regex SafeColorPattern = new(
        @"^(#[0-9a-fA-F]{3,8}|(rgb|rgba|hsl|hsla)\([0-9.,%\s]+\)|[a-zA-Z]{3,24})$",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    /// <summary>
    /// Renders an <c>OpenReportInput</c> JSON object into a complete HTML5 document.
    /// <paramref name="resolveImageUrl"/> maps a local <c>image_path</c> and 1-based index
    /// to a relative or view-scoped URL (or null if unavailable).
    /// <paramref name="defaultUiTheme"/> optionally passes the host Altium UI theme
    /// (<c>"light"</c> or <c>"dark"</c>) to use when <c>style.theme</c> is omitted or <c>"auto"</c>.
    /// </summary>
    public static string Render(
        JsonElement input,
        Func<string, int, string?>? resolveImageUrl = null,
        string? defaultUiTheme = null)
    {
        string template = GetText(input, "template")?.Trim().ToLowerInvariant() ?? "design_review";
        if (template != "design_review" && template != "multiboard_system" && template != "custom")
        {
            template = "design_review";
        }

        string title = GetText(input, "title")?.Trim() ?? "Agent Monkey Report";
        string? subtitle = GetText(input, "subtitle")?.Trim();
        string? summary = GetText(input, "summary")?.Trim();

        string? explicitTheme = null;
        string font = "sans";
        string? accentColor = null;
        string? customCss = null;
        if (input.TryGetProperty("style", out JsonElement styleEl) && styleEl.ValueKind == JsonValueKind.Object)
        {
            string? rawTheme = GetText(styleEl, "theme")?.Trim().ToLowerInvariant();
            if (rawTheme is "amber" or "light" or "auto")
            {
                explicitTheme = rawTheme;
            }

            string? rawFont = GetText(styleEl, "font")?.Trim().ToLowerInvariant();
            if (rawFont is "stroke" or "sans" or "serif")
            {
                font = rawFont;
            }

            string? rawAccent = GetText(styleEl, "accent_color")?.Trim();
            if (!string.IsNullOrEmpty(rawAccent) && SafeColorPattern.IsMatch(rawAccent))
            {
                accentColor = rawAccent;
            }

            customCss = GetText(styleEl, "custom_css");
        }

        string? hostTheme = defaultUiTheme?.Trim().ToLowerInvariant();
        string theme;
        string initialTheme;
        if (explicitTheme is "amber" or "light")
        {
            theme = explicitTheme;
            initialTheme = explicitTheme;
        }
        else if (hostTheme == "light")
        {
            theme = "light";
            initialTheme = "light";
        }
        else if (hostTheme == "dark")
        {
            theme = "amber";
            initialTheme = "amber";
        }
        else
        {
            theme = explicitTheme ?? "amber";
            initialTheme = "amber";
        }

        var sb = new StringBuilder(16384);
        sb.AppendLine("<!DOCTYPE html>");
        sb.Append("<html lang=\"en\" data-theme=\"").Append(Enc(initialTheme)).Append("\" data-font=\"").Append(Enc(font)).AppendLine("\">");
        sb.AppendLine("<head>");
        sb.AppendLine("  <meta charset=\"utf-8\">");
        sb.AppendLine("  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">");
        sb.Append("  <title>").Append(Enc(title)).AppendLine(" — Agent Monkey</title>");
        sb.AppendLine("  <link rel=\"stylesheet\" href=\"/docs/assets/fonts/altium-monkey-stroke-fonts.css\">");
        sb.AppendLine("  <link rel=\"stylesheet\" href=\"/docs/assets/altium-monkey-theme.css\">");
        sb.AppendLine("  <style>");
        AppendBaseCss(sb, accentColor);
        if (!string.IsNullOrWhiteSpace(customCss))
        {
            sb.AppendLine("/* Custom report CSS */");
            sb.AppendLine(customCss.Replace("</style", "<\\/style", StringComparison.OrdinalIgnoreCase));
        }

        sb.AppendLine("  </style>");
        sb.AppendLine("</head>");
        sb.AppendLine("<body>");
        sb.AppendLine("  <div class=\"am-shell\">");

        // Header bar
        sb.AppendLine("    <header class=\"am-header\">");
        sb.AppendLine("      <div class=\"am-title-group\">");
        sb.Append("        <span class=\"am-badge am-badge-template\">").Append(Enc(FormatTemplateLabel(template))).AppendLine("</span>");
        sb.Append("        <h1>").Append(Enc(title)).AppendLine("</h1>");
        if (!string.IsNullOrWhiteSpace(subtitle))
        {
            sb.Append("        <p class=\"am-subtitle\">").Append(Enc(subtitle)).AppendLine("</p>");
        }

        sb.AppendLine("      </div>");
        sb.AppendLine("      <div class=\"am-controls\">");
        sb.AppendLine("        <button type=\"button\" class=\"am-btn am-btn-ghost\" id=\"amThemeToggle\" title=\"Switch Amber / Light theme\">Theme: " + Enc(initialTheme) + "</button>");
        sb.AppendLine("        <button type=\"button\" class=\"am-btn am-btn-ghost\" id=\"amFontToggle\" title=\"Switch Sans / Stroke / Serif font\">Font: " + Enc(font) + "</button>");
        sb.AppendLine("      </div>");
        sb.AppendLine("    </header>");

        if (!string.IsNullOrWhiteSpace(summary))
        {
            sb.AppendLine("    <section class=\"am-card am-summary\">");
            sb.Append("      <p>").Append(EncWithBreaks(summary)).AppendLine("</p>");
            sb.AppendLine("    </section>");
        }

        // KPI strip
        if (input.TryGetProperty("kpis", out JsonElement kpisEl) && kpisEl.ValueKind == JsonValueKind.Array && kpisEl.GetArrayLength() > 0)
        {
            AppendKpis(sb, kpisEl);
        }
        else if (input.TryGetProperty("findings", out JsonElement fForKpi) && fForKpi.ValueKind == JsonValueKind.Array && fForKpi.GetArrayLength() > 0)
        {
            AppendAutoFindingKpis(sb, fForKpi);
        }

        // Multiboard system topology & netlist matrix
        if (input.TryGetProperty("multiboard", out JsonElement mbEl) && mbEl.ValueKind == JsonValueKind.Object)
        {
            AppendMultiboardSection(sb, mbEl);
        }

        // Findings list (filterable + searchable + screenshots + live cross-probe)
        if (input.TryGetProperty("findings", out JsonElement findingsEl) && findingsEl.ValueKind == JsonValueKind.Array && findingsEl.GetArrayLength() > 0)
        {
            AppendFindingsSection(sb, findingsEl, resolveImageUrl);
        }

        // Custom / additional structured sections
        if (input.TryGetProperty("sections", out JsonElement sectionsEl) && sectionsEl.ValueKind == JsonValueKind.Array && sectionsEl.GetArrayLength() > 0)
        {
            AppendSections(sb, sectionsEl);
        }

        sb.AppendLine("    <footer class=\"am-footer\">");
        sb.Append("      <span>Generated by Agent Monkey · ")
          .Append(Enc(DateTimeOffset.UtcNow.ToString("yyyy-MM-dd HH:mm 'UTC'", CultureInfo.InvariantCulture)))
          .AppendLine("</span>");
        sb.AppendLine("      <span id=\"amProbeState\" class=\"am-probe-state\"></span>");
        sb.AppendLine("    </footer>");
        sb.AppendLine("  </div>");

        // Toast + Lightbox
        sb.AppendLine("  <div id=\"amToast\" class=\"am-toast\" role=\"status\" aria-live=\"polite\"></div>");
        sb.AppendLine("  <div id=\"amLightbox\" class=\"am-lightbox\" hidden>");
        sb.AppendLine("    <button type=\"button\" class=\"am-lightbox-close\" id=\"amLightboxClose\" aria-label=\"Close image\">×</button>");
        sb.AppendLine("    <img id=\"amLightboxImg\" alt=\"Expanded capture\">");
        sb.AppendLine("    <div id=\"amLightboxCaption\" class=\"am-lightbox-caption\"></div>");
        sb.AppendLine("  </div>");

        // Dynamic probe bootstrap marker (replaced at serve time by DynamicViewsRegistry; zero secrets on disk)
        sb.AppendLine("  " + ProbeBootstrapMarker);

        AppendClientScript(sb, theme);
        sb.AppendLine("</body>");
        sb.AppendLine("</html>");
        return sb.ToString();
    }

    private static void AppendKpis(StringBuilder sb, JsonElement kpisEl)
    {
        sb.AppendLine("    <section class=\"am-kpi-grid\">");
        foreach (JsonElement kpi in kpisEl.EnumerateArray())
        {
            if (kpi.ValueKind != JsonValueKind.Object) continue;
            string label = GetText(kpi, "label") ?? string.Empty;
            string value = GetText(kpi, "value") ?? string.Empty;
            string tone = NormalizeTone(GetText(kpi, "tone"));
            sb.Append("      <div class=\"am-kpi am-tone-").Append(Enc(tone)).AppendLine("\">");
            sb.Append("        <div class=\"am-kpi-value\">").Append(Enc(value)).AppendLine("</div>");
            sb.Append("        <div class=\"am-kpi-label\">").Append(Enc(label)).AppendLine("</div>");
            sb.AppendLine("      </div>");
        }

        sb.AppendLine("    </section>");
    }

    private static void AppendAutoFindingKpis(StringBuilder sb, JsonElement findingsEl)
    {
        int total = 0, errors = 0, warnings = 0, infos = 0, oks = 0;
        foreach (JsonElement f in findingsEl.EnumerateArray())
        {
            if (f.ValueKind != JsonValueKind.Object) continue;
            total++;
            switch ((GetText(f, "severity") ?? "info").Trim().ToLowerInvariant())
            {
                case "error": errors++; break;
                case "warning": warnings++; break;
                case "ok": oks++; break;
                default: infos++; break;
            }
        }

        sb.AppendLine("    <section class=\"am-kpi-grid\">");
        AppendKpiTile(sb, "Findings", total.ToString(CultureInfo.InvariantCulture), "neutral");
        AppendKpiTile(sb, "Errors", errors.ToString(CultureInfo.InvariantCulture), errors > 0 ? "error" : "ok");
        AppendKpiTile(sb, "Warnings", warnings.ToString(CultureInfo.InvariantCulture), warnings > 0 ? "warn" : "ok");
        AppendKpiTile(sb, "Info / Pass", (infos + oks).ToString(CultureInfo.InvariantCulture), "info");
        sb.AppendLine("    </section>");
    }

    private static void AppendKpiTile(StringBuilder sb, string label, string value, string tone)
    {
        sb.Append("      <div class=\"am-kpi am-tone-").Append(Enc(tone)).AppendLine("\">");
        sb.Append("        <div class=\"am-kpi-value\">").Append(Enc(value)).AppendLine("</div>");
        sb.Append("        <div class=\"am-kpi-label\">").Append(Enc(label)).AppendLine("</div>");
        sb.AppendLine("      </div>");
    }

    private static void AppendFindingsSection(StringBuilder sb, JsonElement findingsEl, Func<string, int, string?>? resolveImageUrl)
    {
        sb.AppendLine("    <section class=\"am-section\" id=\"findingsSection\">");
        sb.AppendLine("      <div class=\"am-section-head\">");
        sb.AppendLine("        <h2>Findings</h2>");
        sb.AppendLine("        <div class=\"am-filter-bar\">");
        sb.AppendLine("          <button type=\"button\" class=\"am-pill is-active\" data-sev=\"all\">All</button>");
        sb.AppendLine("          <button type=\"button\" class=\"am-pill\" data-sev=\"error\">Error</button>");
        sb.AppendLine("          <button type=\"button\" class=\"am-pill\" data-sev=\"warning\">Warning</button>");
        sb.AppendLine("          <button type=\"button\" class=\"am-pill\" data-sev=\"info\">Info</button>");
        sb.AppendLine("          <button type=\"button\" class=\"am-pill\" data-sev=\"ok\">Pass</button>");
        sb.AppendLine("          <input type=\"search\" id=\"amFindingSearch\" class=\"am-search\" placeholder=\"Filter findings, designators, nets...\">");
        sb.AppendLine("        </div>");
        sb.AppendLine("      </div>");
        sb.AppendLine("      <div class=\"am-findings\" id=\"amFindingsList\">");

        int imgIndex = 0;
        foreach (JsonElement f in findingsEl.EnumerateArray())
        {
            if (f.ValueKind != JsonValueKind.Object) continue;
            string sev = NormalizeSeverity(GetText(f, "severity"));
            string? id = GetText(f, "id");
            string? category = GetText(f, "category");
            string title = GetText(f, "title") ?? "Finding";
            string? notes = GetText(f, "notes");
            string? docPath = GetText(f, "document_path");
            string? netName = GetText(f, "net_name");
            string? imgPath = GetText(f, "image_path");
            string? imgCaption = GetText(f, "image_caption");
            List<string> objectIds = GetStringArray(f, "object_ids");

            string searchBlob = string.Join(" ", new[] { id, category, title, notes, netName, string.Join(" ", objectIds) }.Where(s => !string.IsNullOrEmpty(s))).ToLowerInvariant();
            sb.Append("        <article class=\"am-card am-finding am-sev-").Append(Enc(sev))
              .Append("\" data-sev=\"").Append(Enc(sev))
              .Append("\" data-search=\"").Append(Enc(searchBlob)).AppendLine("\">");
            sb.AppendLine("          <div class=\"am-finding-head\">");
            sb.Append("            <span class=\"am-badge am-badge-").Append(Enc(sev)).Append("\">").Append(Enc(sev.ToUpperInvariant())).AppendLine("</span>");
            if (!string.IsNullOrWhiteSpace(id))
            {
                sb.Append("            <span class=\"am-code-chip\">").Append(Enc(id)).AppendLine("</span>");
            }

            if (!string.IsNullOrWhiteSpace(category))
            {
                sb.Append("            <span class=\"am-cat-chip\">").Append(Enc(category)).AppendLine("</span>");
            }

            sb.Append("            <h3>").Append(Enc(title)).AppendLine("</h3>");
            sb.AppendLine("          </div>");

            if (!string.IsNullOrWhiteSpace(notes))
            {
                sb.Append("          <p class=\"am-finding-notes\">").Append(EncWithBreaks(notes)).AppendLine("</p>");
            }

            // Live cross-probe actions
            bool hasObjectProbe = !string.IsNullOrWhiteSpace(docPath) && objectIds.Count > 0;
            bool hasNetProbe = !string.IsNullOrWhiteSpace(docPath) && !string.IsNullOrWhiteSpace(netName);
            bool hasDocOpen = !string.IsNullOrWhiteSpace(docPath);

            if (hasObjectProbe || hasNetProbe || hasDocOpen)
            {
                sb.AppendLine("          <div class=\"am-actions\">");
                if (hasObjectProbe)
                {
                    string idsJson = JsonSerializer.Serialize(objectIds);
                    string label = objectIds.Count == 1 ? "Zoom " + objectIds[0] : "Zoom " + objectIds.Count.ToString(CultureInfo.InvariantCulture) + " objects";
                    sb.Append("            <button type=\"button\" class=\"am-btn am-btn-probe\" data-probe-action=\"show_objects\" data-doc=\"")
                      .Append(Enc(docPath!))
                      .Append("\" data-ids=\"")
                      .Append(Enc(idsJson))
                      .Append("\">")
                      .Append(Enc(label))
                      .AppendLine("</button>");
                }

                if (hasNetProbe)
                {
                    sb.Append("            <button type=\"button\" class=\"am-btn am-btn-probe\" data-probe-action=\"show_net\" data-doc=\"")
                      .Append(Enc(docPath!))
                      .Append("\" data-net=\"")
                      .Append(Enc(netName!))
                      .Append("\">Highlight Net ")
                      .Append(Enc(netName!))
                      .AppendLine("</button>");
                }

                if (hasDocOpen)
                {
                    string shortDoc = System.IO.Path.GetFileName(docPath!);
                    sb.Append("            <button type=\"button\" class=\"am-btn am-btn-ghost\" data-probe-action=\"open_document\" data-doc=\"")
                      .Append(Enc(docPath!))
                      .Append("\">Open ")
                      .Append(Enc(string.IsNullOrEmpty(shortDoc) ? "Document" : shortDoc))
                      .AppendLine("</button>");
                }

                sb.AppendLine("          </div>");
            }

            // Attached screenshot
            if (!string.IsNullOrWhiteSpace(imgPath))
            {
                imgIndex++;
                string? imgUrl = resolveImageUrl?.Invoke(imgPath, imgIndex);
                if (!string.IsNullOrWhiteSpace(imgUrl))
                {
                    string caption = string.IsNullOrWhiteSpace(imgCaption) ? title : imgCaption;
                    sb.AppendLine("          <figure class=\"am-figure\">");
                    sb.Append("            <img class=\"am-thumb\" src=\"").Append(Enc(imgUrl))
                      .Append("\" alt=\"").Append(Enc(caption))
                      .Append("\" data-caption=\"").Append(Enc(caption)).AppendLine("\">");
                    if (!string.IsNullOrWhiteSpace(imgCaption))
                    {
                        sb.Append("            <figcaption>").Append(Enc(imgCaption)).AppendLine("</figcaption>");
                    }

                    sb.AppendLine("          </figure>");
                }
            }

            sb.AppendLine("        </article>");
        }

        sb.AppendLine("      </div>");
        sb.AppendLine("    </section>");
    }

    private static void AppendMultiboardSection(StringBuilder sb, JsonElement mbEl)
    {
        List<string> hazards = GetStringArray(mbEl, "hazards");
        if (hazards.Count > 0)
        {
            sb.AppendLine("    <section class=\"am-card am-hazard-banner\">");
            sb.AppendLine("      <h2>System Hazards &amp; Repeated-Board Warnings</h2>");
            sb.AppendLine("      <ul>");
            foreach (string h in hazards)
            {
                sb.Append("        <li>").Append(Enc(h)).AppendLine("</li>");
            }

            sb.AppendLine("      </ul>");
            sb.AppendLine("    </section>");
        }

        // Inline SVG topology
        var modules = new List<(string Designator, string Title, string? Group)>();
        if (mbEl.TryGetProperty("modules", out JsonElement modsEl) && modsEl.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement m in modsEl.EnumerateArray())
            {
                if (m.ValueKind != JsonValueKind.Object) continue;
                string des = GetText(m, "designator") ?? "MOD";
                string modTitle = GetText(m, "title") ?? des;
                string? group = GetText(m, "shared_source_group");
                modules.Add((des, modTitle, group));
            }
        }

        var conns = new List<(string From, string To, string Label)>();
        if (mbEl.TryGetProperty("connections", out JsonElement connsEl) && connsEl.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement c in connsEl.EnumerateArray())
            {
                if (c.ValueKind != JsonValueKind.Object) continue;
                string from = GetText(c, "from_module") ?? string.Empty;
                string to = GetText(c, "to_module") ?? string.Empty;
                string label = GetText(c, "label") ?? GetText(c, "connection_kind") ?? string.Empty;
                if (from.Length > 0 && to.Length > 0)
                {
                    conns.Add((from, to, label));
                }
            }
        }

        if (modules.Count > 0)
        {
            AppendMultiboardSvg(sb, modules, conns);
        }

        // System netlist matrix
        if (mbEl.TryGetProperty("system_nets", out JsonElement netsEl) && netsEl.ValueKind == JsonValueKind.Array && netsEl.GetArrayLength() > 0)
        {
            sb.AppendLine("    <section class=\"am-section\">");
            sb.AppendLine("      <div class=\"am-section-head\">");
            sb.AppendLine("        <h2>System Netlist &amp; Cross-Board Aliases</h2>");
            sb.AppendLine("        <input type=\"search\" id=\"amNetSearch\" class=\"am-search\" placeholder=\"Search system nets or aliases...\">");
            sb.AppendLine("      </div>");
            sb.AppendLine("      <div class=\"am-table-wrap\">");
            sb.AppendLine("        <table class=\"am-table\" id=\"amSystemNetTable\">");
            sb.AppendLine("          <thead><tr><th>System Net</th><th>Board Aliases</th><th>Flags</th><th>Notes / Probe</th></tr></thead>");
            sb.AppendLine("          <tbody>");
            foreach (JsonElement net in netsEl.EnumerateArray())
            {
                if (net.ValueKind != JsonValueKind.Object) continue;
                string sysNet = GetText(net, "system_net") ?? string.Empty;
                List<string> aliases = GetStringArray(net, "board_aliases");
                bool aliasMismatch = GetBool(net, "has_alias_mismatch");
                bool c0Fanout = GetBool(net, "repeated_board_fanout");
                string? docPath = GetText(net, "document_path");
                List<string> objectIds = GetStringArray(net, "object_ids");
                string? notes = GetText(net, "notes");
                string rowSearch = (sysNet + " " + string.Join(" ", aliases) + " " + (notes ?? string.Empty)).ToLowerInvariant();

                sb.Append("            <tr data-net-search=\"").Append(Enc(rowSearch)).AppendLine("\">");
                sb.Append("              <td><code>").Append(Enc(sysNet)).AppendLine("</code></td>");
                sb.Append("              <td>");
                foreach (string a in aliases)
                {
                    sb.Append("<span class=\"am-code-chip\">").Append(Enc(a)).Append("</span> ");
                }

                sb.AppendLine("</td>");
                sb.Append("              <td>");
                if (aliasMismatch)
                {
                    sb.Append("<span class=\"am-badge am-badge-warning\">ALIAS DIFF</span> ");
                }

                if (c0Fanout)
                {
                    sb.Append("<span class=\"am-badge am-badge-error\">C0 SHARED</span> ");
                }

                if (!aliasMismatch && !c0Fanout)
                {
                    sb.Append("<span class=\"am-badge am-badge-ok\">CLEAN</span>");
                }

                sb.AppendLine("</td>");
                sb.Append("              <td>");
                if (!string.IsNullOrWhiteSpace(notes))
                {
                    sb.Append("<span>").Append(Enc(notes)).Append("</span> ");
                }

                if (!string.IsNullOrWhiteSpace(docPath) && objectIds.Count > 0)
                {
                    sb.Append("<button type=\"button\" class=\"am-btn am-btn-probe am-btn-xs\" data-probe-action=\"show_objects\" data-doc=\"")
                      .Append(Enc(docPath)).Append("\" data-ids=\"").Append(Enc(JsonSerializer.Serialize(objectIds)))
                      .Append("\">Zoom</button>");
                }
                else if (!string.IsNullOrWhiteSpace(docPath))
                {
                    sb.Append("<button type=\"button\" class=\"am-btn am-btn-probe am-btn-xs\" data-probe-action=\"show_net\" data-doc=\"")
                      .Append(Enc(docPath)).Append("\" data-net=\"").Append(Enc(sysNet)).Append("\">Probe</button>");
                }

                sb.AppendLine("</td>");
                sb.AppendLine("            </tr>");
            }

            sb.AppendLine("          </tbody>");
            sb.AppendLine("        </table>");
            sb.AppendLine("      </div>");
            sb.AppendLine("    </section>");
        }
    }

    private static void AppendMultiboardSvg(
        StringBuilder sb,
        List<(string Designator, string Title, string? Group)> modules,
        List<(string From, string To, string Label)> conns)
    {
        const int boxW = 160;
        const int boxH = 58;
        const int gapX = 48;
        const int gapY = 48;
        int cols = Math.Max(1, Math.Min(4, (int)Math.Ceiling(Math.Sqrt(modules.Count))));
        int rows = (int)Math.Ceiling(modules.Count / (double)cols);
        int width = Math.Max(420, cols * (boxW + gapX) + gapX);
        int height = Math.Max(160, rows * (boxH + gapY) + gapY);

        var positions = new Dictionary<string, (int Cx, int Cy)>(StringComparer.OrdinalIgnoreCase);

        sb.AppendLine("    <section class=\"am-section\">");
        sb.AppendLine("      <h2>System Topology</h2>");
        sb.AppendLine("      <div class=\"am-card am-svg-wrap\">");
        sb.Append("        <svg class=\"am-topology\" viewBox=\"0 0 ")
          .Append(width.ToString(CultureInfo.InvariantCulture)).Append(' ')
          .Append(height.ToString(CultureInfo.InvariantCulture))
          .AppendLine("\" role=\"img\" aria-label=\"Multi-board topology\">");

        for (int i = 0; i < modules.Count; i++)
        {
            int col = i % cols;
            int row = i / cols;
            int x = gapX + col * (boxW + gapX);
            int y = gapY / 2 + row * (boxH + gapY);
            positions[modules[i].Designator] = (x + boxW / 2, y + boxH / 2);
        }

        foreach (var conn in conns)
        {
            if (positions.TryGetValue(conn.From, out var p1) && positions.TryGetValue(conn.To, out var p2))
            {
                sb.Append("          <line class=\"am-svg-edge\" x1=\"").Append(p1.Cx)
                  .Append("\" y1=\"").Append(p1.Cy)
                  .Append("\" x2=\"").Append(p2.Cx)
                  .Append("\" y2=\"").Append(p2.Cy).AppendLine("\" />");
                if (!string.IsNullOrWhiteSpace(conn.Label))
                {
                    int mx = (p1.Cx + p2.Cx) / 2;
                    int my = (p1.Cy + p2.Cy) / 2 - 4;
                    sb.Append("          <text class=\"am-svg-edge-label\" x=\"").Append(mx)
                      .Append("\" y=\"").Append(my).Append("\" text-anchor=\"middle\">")
                      .Append(Enc(conn.Label)).AppendLine("</text>");
                }
            }
        }

        for (int i = 0; i < modules.Count; i++)
        {
            var m = modules[i];
            int col = i % cols;
            int row = i / cols;
            int x = gapX + col * (boxW + gapX);
            int y = gapY / 2 + row * (boxH + gapY);
            bool shared = !string.IsNullOrWhiteSpace(m.Group);
            sb.Append("          <g class=\"am-svg-node").Append(shared ? " is-shared" : string.Empty).AppendLine("\">");
            sb.Append("            <rect x=\"").Append(x).Append("\" y=\"").Append(y)
              .Append("\" width=\"").Append(boxW).Append("\" height=\"").Append(boxH).AppendLine("\" rx=\"0\" />");
            sb.Append("            <text class=\"am-svg-node-des\" x=\"").Append(x + boxW / 2)
              .Append("\" y=\"").Append(y + 24).Append("\" text-anchor=\"middle\">").Append(Enc(m.Designator)).AppendLine("</text>");
            sb.Append("            <text class=\"am-svg-node-sub\" x=\"").Append(x + boxW / 2)
              .Append("\" y=\"").Append(y + 42).Append("\" text-anchor=\"middle\">")
              .Append(Enc(Truncate(shared ? m.Title + " [" + m.Group + "]" : m.Title, 24))).AppendLine("</text>");
            sb.AppendLine("          </g>");
        }

        sb.AppendLine("        </svg>");
        sb.AppendLine("      </div>");
        sb.AppendLine("    </section>");
    }

    private static void AppendSections(StringBuilder sb, JsonElement sectionsEl)
    {
        foreach (JsonElement sec in sectionsEl.EnumerateArray())
        {
            if (sec.ValueKind != JsonValueKind.Object) continue;
            string heading = GetText(sec, "heading") ?? "Section";
            string? text = GetText(sec, "text");
            string? rawHtml = GetText(sec, "html");

            sb.AppendLine("    <section class=\"am-section\">");
            sb.Append("      <h2>").Append(Enc(heading)).AppendLine("</h2>");
            sb.AppendLine("      <div class=\"am-card\">");
            if (!string.IsNullOrWhiteSpace(text))
            {
                sb.Append("        <p>").Append(EncWithBreaks(text)).AppendLine("</p>");
            }

            if (!string.IsNullOrWhiteSpace(rawHtml))
            {
                sb.Append("        <div class=\"am-custom-html\">").Append(rawHtml).AppendLine("</div>");
            }

            if (sec.TryGetProperty("columns", out JsonElement colsEl) && colsEl.ValueKind == JsonValueKind.Array && colsEl.GetArrayLength() > 0)
            {
                sb.AppendLine("        <div class=\"am-table-wrap\"><table class=\"am-table\"><thead><tr>");
                foreach (JsonElement c in colsEl.EnumerateArray())
                {
                    sb.Append("<th>").Append(Enc(c.GetString() ?? string.Empty)).Append("</th>");
                }

                sb.AppendLine("</tr></thead><tbody>");
                if (sec.TryGetProperty("rows", out JsonElement rowsEl) && rowsEl.ValueKind == JsonValueKind.Array)
                {
                    foreach (JsonElement row in rowsEl.EnumerateArray())
                    {
                        if (row.ValueKind != JsonValueKind.Array) continue;
                        sb.Append("<tr>");
                        foreach (JsonElement cell in row.EnumerateArray())
                        {
                            sb.Append("<td>").Append(Enc(cell.GetString() ?? string.Empty)).Append("</td>");
                        }

                        sb.AppendLine("</tr>");
                    }
                }

                sb.AppendLine("</tbody></table></div>");
            }

            sb.AppendLine("      </div>");
            sb.AppendLine("    </section>");
        }
    }

    private static void AppendBaseCss(StringBuilder sb, string? accentColor)
    {
        sb.AppendLine(":root {");
        sb.AppendLine("  --am-bg: #11100c;");
        sb.AppendLine("  --am-surface: #1b1914;");
        sb.AppendLine("  --am-surface-2: #242119;");
        sb.AppendLine("  --am-border: #3a3425;");
        sb.AppendLine("  --am-text: #f3ecd9;");
        sb.AppendLine("  --am-muted: #b6aa8f;");
        sb.Append("  --am-accent: ").Append(accentColor ?? "#f5a623").AppendLine(";");
        sb.Append("  --am-link: ").Append(accentColor ?? "#f7ce75").AppendLine(";");
        sb.AppendLine("  --am-link-hover: #fcebc7;");
        sb.AppendLine("  --am-ok: #4ec970;");
        sb.AppendLine("  --am-warn: #f5b841;");
        sb.AppendLine("  --am-err: #ef6351;");
        sb.AppendLine("  --am-info: #56b6e8;");
        sb.AppendLine("}");
        sb.AppendLine("html[data-theme='light'] {");
        sb.AppendLine("  --am-bg: #faf8f3;");
        sb.AppendLine("  --am-surface: #ffffff;");
        sb.AppendLine("  --am-surface-2: #f3efe4;");
        sb.AppendLine("  --am-border: #dcd4c0;");
        sb.AppendLine("  --am-text: #1c1914;");
        sb.AppendLine("  --am-muted: #5d5648;");
        if (accentColor is null)
        {
            sb.AppendLine("  --am-accent: #c57800;");
            sb.AppendLine("  --am-link: #753c0c;");
        }

        sb.AppendLine("  --am-link-hover: #2a2621;");
        sb.AppendLine("  --am-ok: #1f8a42;");
        sb.AppendLine("  --am-warn: #b36b00;");
        sb.AppendLine("  --am-err: #c93424;");
        sb.AppendLine("  --am-info: #166ca0;");
        sb.AppendLine("}");
        sb.AppendLine("html[data-font='sans'] body { font-family: 'Altium Stroke Sans', 'Segoe UI', system-ui, -apple-system, sans-serif; }");
        sb.AppendLine("html[data-font='serif'] body { font-family: 'Altium Stroke Serif', Georgia, 'Times New Roman', serif; }");
        sb.AppendLine("html[data-font='stroke'] body { font-family: 'Altium Stroke', Consolas, monospace; }");
        sb.AppendLine("* { box-sizing: border-box; }");
        sb.AppendLine("button, input, select, textarea { font-family: inherit; }");
        sb.AppendLine("body { margin: 0; background: var(--am-bg); color: var(--am-text); line-height: 1.5; }");
        sb.AppendLine("a { color: var(--mk-accent-bright, var(--am-link)); text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--mk-accent, var(--am-accent)) 55%, transparent); text-underline-offset: 2px; }");
        sb.AppendLine("a:hover, a:focus-visible { color: var(--mk-selection, var(--am-link-hover)); text-decoration-color: var(--mk-accent, var(--am-accent)); }");
        sb.AppendLine(".am-shell { max-width: 1180px; margin: 0 auto; padding: 24px 20px 48px; }");
        sb.AppendLine(".am-header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 16px; border-bottom: 1px solid var(--am-border); padding-bottom: 16px; margin-bottom: 20px; }");
        sb.AppendLine(".am-header h1 { margin: 6px 0 4px; font-size: 1.7rem; line-height: 1.2; }");
        sb.AppendLine(".am-subtitle { margin: 0; color: var(--am-muted); font-size: 0.95rem; }");
        sb.AppendLine(".am-controls { display: flex; gap: 8px; flex-wrap: wrap; }");
        sb.AppendLine(".am-card { background: var(--am-surface); border: 1px solid var(--am-border); border-radius: 0; padding: 16px; }");
        sb.AppendLine(".am-summary { margin-bottom: 18px; }");
        sb.AppendLine(".am-summary p { margin: 0; }");
        sb.AppendLine(".am-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; margin-bottom: 22px; }");
        sb.AppendLine(".am-kpi { background: var(--am-surface); border: 1px solid var(--am-border); border-left: 4px solid var(--am-accent); border-radius: 0; padding: 12px 14px; }");
        sb.AppendLine(".am-kpi.am-tone-ok { border-left-color: var(--am-ok); }");
        sb.AppendLine(".am-kpi.am-tone-warn { border-left-color: var(--am-warn); }");
        sb.AppendLine(".am-kpi.am-tone-error { border-left-color: var(--am-err); }");
        sb.AppendLine(".am-kpi.am-tone-info { border-left-color: var(--am-info); }");
        sb.AppendLine(".am-kpi-value { font-size: 1.45rem; font-weight: 700; }");
        sb.AppendLine(".am-kpi-label { font-size: 0.8rem; color: var(--am-muted); text-transform: uppercase; letter-spacing: 0.04em; }");
        sb.AppendLine(".am-section { margin-bottom: 24px; }");
        sb.AppendLine(".am-section h2 { margin: 0 0 12px; font-size: 1.15rem; }");
        sb.AppendLine(".am-section-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 12px; }");
        sb.AppendLine(".am-section-head h2 { margin: 0; }");
        sb.AppendLine(".am-filter-bar { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }");
        sb.AppendLine(".am-pill { background: var(--am-surface-2); color: var(--am-text); border: 1px solid var(--am-border); border-radius: 0; padding: 4px 11px; font-size: 0.82rem; cursor: pointer; }");
        sb.AppendLine(".am-pill.is-active { background: var(--am-accent); color: #111; border-color: var(--am-accent); font-weight: 600; }");
        sb.AppendLine(".am-search { background: var(--am-surface-2); color: var(--am-text); border: 1px solid var(--am-border); border-radius: 0; padding: 5px 10px; font-size: 0.86rem; min-width: 210px; }");
        sb.AppendLine(".am-findings { display: flex; flex-direction: column; gap: 12px; }");
        sb.AppendLine(".am-finding { border-left: 4px solid var(--am-info); }");
        sb.AppendLine(".am-finding.am-sev-error { border-left-color: var(--am-err); }");
        sb.AppendLine(".am-finding.am-sev-warning { border-left-color: var(--am-warn); }");
        sb.AppendLine(".am-finding.am-sev-ok { border-left-color: var(--am-ok); }");
        sb.AppendLine(".am-finding-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }");
        sb.AppendLine(".am-finding-head h3 { margin: 0; font-size: 1rem; }");
        sb.AppendLine(".am-finding-notes { margin: 8px 0 0; color: var(--am-muted); }");
        sb.AppendLine(".am-badge { display: inline-block; padding: 2px 7px; border-radius: 0; font-size: 0.72rem; font-weight: 700; letter-spacing: 0.04em; background: var(--am-surface-2); border: 1px solid var(--am-border); }");
        sb.AppendLine(".am-badge-template { color: var(--am-accent); border-color: var(--am-accent); }");
        sb.AppendLine(".am-badge-error { color: var(--am-err); border-color: var(--am-err); }");
        sb.AppendLine(".am-badge-warning { color: var(--am-warn); border-color: var(--am-warn); }");
        sb.AppendLine(".am-badge-ok { color: var(--am-ok); border-color: var(--am-ok); }");
        sb.AppendLine(".am-badge-info { color: var(--am-info); border-color: var(--am-info); }");
        sb.AppendLine(".am-code-chip { font-family: Consolas, monospace; font-size: 0.78rem; padding: 2px 6px; border-radius: 0; background: var(--am-surface-2); border: 1px solid var(--am-border); }");
        sb.AppendLine(".am-cat-chip { font-size: 0.76rem; color: var(--am-muted); }");
        sb.AppendLine(".am-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }");
        sb.AppendLine(".am-btn { border-radius: 0; padding: 5px 11px; font-size: 0.82rem; cursor: pointer; border: 1px solid var(--am-border); background: var(--am-surface-2); color: var(--am-text); }");
        sb.AppendLine(".am-btn:hover { border-color: var(--am-accent); }");
        sb.AppendLine(".am-btn-probe { background: var(--am-accent); color: #12100c; border-color: var(--am-accent); font-weight: 600; }");
        sb.AppendLine(".am-btn-probe:disabled { opacity: 0.55; cursor: not-allowed; }");
        sb.AppendLine(".am-btn-xs { padding: 2px 7px; font-size: 0.75rem; }");
        sb.AppendLine(".am-figure { margin: 12px 0 0; }");
        sb.AppendLine(".am-thumb { max-width: 100%; max-height: 300px; border-radius: 0; border: 1px solid var(--am-border); cursor: zoom-in; display: block; }");
        sb.AppendLine(".am-figure figcaption { font-size: 0.8rem; color: var(--am-muted); margin-top: 4px; }");
        sb.AppendLine(".am-hazard-banner { border-left: 4px solid var(--am-err); margin-bottom: 20px; }");
        sb.AppendLine(".am-hazard-banner h2 { margin: 0 0 8px; color: var(--am-err); font-size: 1.02rem; }");
        sb.AppendLine(".am-hazard-banner ul { margin: 0; padding-left: 20px; }");
        sb.AppendLine(".am-svg-wrap { overflow-x: auto; }");
        sb.AppendLine(".am-topology { width: 100%; height: auto; display: block; }");
        sb.AppendLine(".am-svg-edge { stroke: var(--am-muted); stroke-width: 2; stroke-dasharray: 4 3; }");
        sb.AppendLine(".am-svg-edge-label { fill: var(--am-muted); font-size: 11px; }");
        sb.AppendLine(".am-svg-node rect { fill: var(--am-surface-2); stroke: var(--am-accent); stroke-width: 1.6; }");
        sb.AppendLine(".am-svg-node.is-shared rect { stroke: var(--am-err); stroke-dasharray: 5 2; }");
        sb.AppendLine(".am-svg-node-des { fill: var(--am-text); font-weight: 700; font-size: 13px; }");
        sb.AppendLine(".am-svg-node-sub { fill: var(--am-muted); font-size: 11px; }");
        sb.AppendLine(".am-table-wrap { overflow-x: auto; }");
        sb.AppendLine(".am-table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }");
        sb.AppendLine(".am-table th, .am-table td { border-bottom: 1px solid var(--am-border); padding: 8px 10px; text-align: left; vertical-align: top; }");
        sb.AppendLine(".am-table th { color: var(--am-muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; }");
        sb.AppendLine(".am-footer { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-top: 28px; padding-top: 12px; border-top: 1px solid var(--am-border); font-size: 0.8rem; color: var(--am-muted); }");
        sb.AppendLine(".am-toast { position: fixed; right: 18px; bottom: 18px; max-width: 420px; padding: 10px 14px; border-radius: 0; background: var(--am-surface-2); border: 1px solid var(--am-accent); color: var(--am-text); box-shadow: 0 8px 24px rgba(0,0,0,0.4); opacity: 0; pointer-events: none; transition: opacity 0.2s ease; z-index: 90; }");
        sb.AppendLine(".am-toast.is-visible { opacity: 1; }");
        sb.AppendLine(".am-lightbox { position: fixed; inset: 0; background: rgba(0,0,0,0.85); display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 24px; z-index: 100; }");
        sb.AppendLine(".am-lightbox[hidden] { display: none; }");
        sb.AppendLine(".am-lightbox img { max-width: 92vw; max-height: 82vh; border-radius: 0; border: 1px solid var(--am-border); }");
        sb.AppendLine(".am-lightbox-close { position: fixed; top: 14px; right: 20px; font-size: 28px; background: none; border: none; color: #fff; cursor: pointer; }");
        sb.AppendLine(".am-lightbox-caption { color: #eee; margin-top: 10px; font-size: 0.9rem; }");
    }

    private static void AppendClientScript(StringBuilder sb, string requestedTheme)
    {
        sb.AppendLine("  <script>");
        sb.AppendLine("  (function() {");
        sb.AppendLine("    const root = document.documentElement;");
        if (requestedTheme == "auto")
        {
            sb.AppendLine("    if (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) { root.dataset.theme = 'light'; }");
        }

        sb.AppendLine("    const themeBtn = document.getElementById('amThemeToggle');");
        sb.AppendLine("    const fontBtn = document.getElementById('amFontToggle');");
        sb.AppendLine("    const fonts = ['sans', 'stroke', 'serif'];");
        sb.AppendLine("    if (themeBtn) {");
        sb.AppendLine("      themeBtn.textContent = 'Theme: ' + (root.dataset.theme || 'amber');");
        sb.AppendLine("      themeBtn.addEventListener('click', () => {");
        sb.AppendLine("        root.dataset.theme = root.dataset.theme === 'light' ? 'amber' : 'light';");
        sb.AppendLine("        themeBtn.textContent = 'Theme: ' + root.dataset.theme;");
        sb.AppendLine("      });");
        sb.AppendLine("    }");
        sb.AppendLine("    if (fontBtn) {");
        sb.AppendLine("      fontBtn.addEventListener('click', () => {");
        sb.AppendLine("        const idx = fonts.indexOf(root.dataset.font || 'sans');");
        sb.AppendLine("        root.dataset.font = fonts[(idx + 1) % fonts.length];");
        sb.AppendLine("        fontBtn.textContent = 'Font: ' + root.dataset.font;");
        sb.AppendLine("      });");
        sb.AppendLine("    }");

        // Toast helper
        sb.AppendLine("    let toastTimer = null;");
        sb.AppendLine("    function showToast(msg) {");
        sb.AppendLine("      const el = document.getElementById('amToast');");
        sb.AppendLine("      if (!el) return;");
        sb.AppendLine("      el.textContent = msg;");
        sb.AppendLine("      el.classList.add('is-visible');");
        sb.AppendLine("      clearTimeout(toastTimer);");
        sb.AppendLine("      toastTimer = setTimeout(() => el.classList.remove('is-visible'), 3600);");
        sb.AppendLine("    }");

        // Findings filter & search
        sb.AppendLine("    let activeSev = 'all';");
        sb.AppendLine("    const searchInput = document.getElementById('amFindingSearch');");
        sb.AppendLine("    function applyFindingFilter() {");
        sb.AppendLine("      const q = (searchInput ? searchInput.value : '').trim().toLowerCase();");
        sb.AppendLine("      document.querySelectorAll('#amFindingsList .am-finding').forEach(card => {");
        sb.AppendLine("        const sevOk = activeSev === 'all' || card.dataset.sev === activeSev;");
        sb.AppendLine("        const textOk = !q || (card.dataset.search || '').includes(q);");
        sb.AppendLine("        card.style.display = (sevOk && textOk) ? '' : 'none';");
        sb.AppendLine("      });");
        sb.AppendLine("    }");
        sb.AppendLine("    document.querySelectorAll('.am-pill[data-sev]').forEach(btn => {");
        sb.AppendLine("      btn.addEventListener('click', () => {");
        sb.AppendLine("        document.querySelectorAll('.am-pill[data-sev]').forEach(b => b.classList.remove('is-active'));");
        sb.AppendLine("        btn.classList.add('is-active');");
        sb.AppendLine("        activeSev = btn.dataset.sev || 'all';");
        sb.AppendLine("        applyFindingFilter();");
        sb.AppendLine("      });");
        sb.AppendLine("    });");
        sb.AppendLine("    if (searchInput) searchInput.addEventListener('input', applyFindingFilter);");

        // System net table search
        sb.AppendLine("    const netSearch = document.getElementById('amNetSearch');");
        sb.AppendLine("    if (netSearch) {");
        sb.AppendLine("      netSearch.addEventListener('input', () => {");
        sb.AppendLine("        const q = netSearch.value.trim().toLowerCase();");
        sb.AppendLine("        document.querySelectorAll('#amSystemNetTable tbody tr').forEach(tr => {");
        sb.AppendLine("          tr.style.display = (!q || (tr.dataset.netSearch || '').includes(q)) ? '' : 'none';");
        sb.AppendLine("        });");
        sb.AppendLine("      });");
        sb.AppendLine("    }");

        // Lightbox
        sb.AppendLine("    const lightbox = document.getElementById('amLightbox');");
        sb.AppendLine("    const lbImg = document.getElementById('amLightboxImg');");
        sb.AppendLine("    const lbCap = document.getElementById('amLightboxCaption');");
        sb.AppendLine("    document.querySelectorAll('.am-thumb').forEach(img => {");
        sb.AppendLine("      img.addEventListener('click', () => {");
        sb.AppendLine("        if (!lightbox || !lbImg) return;");
        sb.AppendLine("        lbImg.src = img.src;");
        sb.AppendLine("        if (lbCap) lbCap.textContent = img.dataset.caption || '';");
        sb.AppendLine("        lightbox.hidden = false;");
        sb.AppendLine("      });");
        sb.AppendLine("    });");
        sb.AppendLine("    const lbClose = document.getElementById('amLightboxClose');");
        sb.AppendLine("    if (lbClose && lightbox) lbClose.addEventListener('click', () => { lightbox.hidden = true; });");
        sb.AppendLine("    if (lightbox) lightbox.addEventListener('click', e => { if (e.target === lightbox) lightbox.hidden = true; });");

        // Live CSRF-proof Altium cross-probe wiring
        sb.AppendLine("    const probeCfg = window.__AGENT_MONKEY_PROBE__;");
        sb.AppendLine("    const stateEl = document.getElementById('amProbeState');");
        sb.AppendLine("    if (stateEl) stateEl.textContent = probeCfg ? 'Live Altium cross-probe active' : 'Static view (open via Agent Monkey for live cross-probe)';");
        sb.AppendLine("    document.querySelectorAll('[data-probe-action]').forEach(btn => {");
        sb.AppendLine("      if (!probeCfg) { btn.disabled = true; btn.title = 'Open via Agent Monkey to enable live Altium cross-probing'; return; }");
        sb.AppendLine("      btn.addEventListener('click', async () => {");
        sb.AppendLine("        const payload = { action: btn.dataset.probeAction, document_path: btn.dataset.doc || '' };");
        sb.AppendLine("        if (btn.dataset.ids) { try { payload.object_ids = JSON.parse(btn.dataset.ids); } catch {} }");
        sb.AppendLine("        if (btn.dataset.net) payload.net_name = btn.dataset.net;");
        sb.AppendLine("        try {");
        sb.AppendLine("          const res = await fetch(probeCfg.url, {");
        sb.AppendLine("            method: 'POST',");
        sb.AppendLine("            headers: { 'Content-Type': 'application/json', 'X-View-Nonce': probeCfg.nonce },");
        sb.AppendLine("            body: JSON.stringify(payload)");
        sb.AppendLine("          });");
        sb.AppendLine("          const data = await res.json().catch(() => ({}));");
        sb.AppendLine("          showToast(res.ok ? (data.message || 'Focused in Altium.') : ('Cross-probe failed: ' + (data.message || res.status)));");
        sb.AppendLine("        } catch (err) {");
        sb.AppendLine("          showToast('Cross-probe request failed: ' + err);");
        sb.AppendLine("        }");
        sb.AppendLine("      });");
        sb.AppendLine("    });");
        sb.AppendLine("  })();");
        sb.AppendLine("  </script>");
    }

    private static string FormatTemplateLabel(string template) => template switch
    {
        "multiboard_system" => "MULTI-BOARD SYSTEM",
        "custom" => "REPORT",
        _ => "DESIGN REVIEW",
    };

    private static string NormalizeSeverity(string? severity) => (severity ?? "info").Trim().ToLowerInvariant() switch
    {
        "error" => "error",
        "warning" or "warn" => "warning",
        "ok" or "pass" => "ok",
        _ => "info",
    };

    private static string NormalizeTone(string? tone) => (tone ?? "neutral").Trim().ToLowerInvariant() switch
    {
        "ok" => "ok",
        "warn" or "warning" => "warn",
        "error" => "error",
        "info" => "info",
        _ => "neutral",
    };

    private static string? GetText(JsonElement obj, string prop)
    {
        if (obj.ValueKind == JsonValueKind.Object && obj.TryGetProperty(prop, out JsonElement el) && el.ValueKind == JsonValueKind.String)
        {
            return el.GetString();
        }

        return null;
    }

    private static bool GetBool(JsonElement obj, string prop) =>
        obj.ValueKind == JsonValueKind.Object && obj.TryGetProperty(prop, out JsonElement el) && el.ValueKind == JsonValueKind.True;

    private static List<string> GetStringArray(JsonElement obj, string prop)
    {
        var list = new List<string>();
        if (obj.ValueKind == JsonValueKind.Object && obj.TryGetProperty(prop, out JsonElement el) && el.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in el.EnumerateArray())
            {
                if (item.ValueKind == JsonValueKind.String)
                {
                    string? s = item.GetString();
                    if (!string.IsNullOrWhiteSpace(s))
                    {
                        list.Add(s);
                    }
                }
            }
        }

        return list;
    }

    private static string Enc(string value) => WebUtility.HtmlEncode(value ?? string.Empty);

    private static string EncWithBreaks(string value) => Enc(value).Replace("\r\n", "\n").Replace("\n", "<br>");

    private static string Truncate(string value, int max) =>
        value.Length <= max ? value : value.Substring(0, max - 1) + "…";
}
