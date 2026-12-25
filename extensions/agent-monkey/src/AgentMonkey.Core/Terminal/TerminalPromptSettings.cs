using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core.Terminal;

/// <summary>One reusable quick prompt shown in the Agent Terminal Prompts drawer.</summary>
public sealed record QuickPromptItem(
    string Id,
    string Title,
    string Prompt,
    bool IsBuiltIn = false,
    string? Category = null);

/// <summary>Persisted Agent Terminal user settings loaded from <c>terminal-settings.json</c>.</summary>
public sealed record TerminalSettingsData(
    string? SystemPrompt,
    IReadOnlyList<QuickPromptItem> CustomQuickPrompts,
    IReadOnlyList<string> ExtraPathDirs);

/// <summary>
/// Persists user-customized Agent Terminal startup prompt instructions, custom quick
/// prompts, and optional extra PATH directories under
/// <c>%LOCALAPPDATA%\AgentMonkey\terminal-settings.json</c>.
/// </summary>
public sealed class TerminalPromptStore
{
    public const int MaxCustomPromptLength = 4000;
    public const int MaxQuickPromptTitleLength = 80;
    public const int MaxQuickPromptBodyLength = 4000;
    public const int MaxCustomQuickPrompts = 40;

    public static readonly IReadOnlyList<QuickPromptItem> BuiltInQuickPrompts = new[]
    {
        // --- Review ---
        new QuickPromptItem(
            "builtin-first-principles-review",
            "First-Principles Review",
            "Run a read-only first-principles design review well beyond Altium ERC (do not modify or save design files): pull review_live_design(force_compile: true, include_muted_checks: true), get_netlist, get_bom(include_not_fitted: true), compare_sch_pcb, and query_objects. Triage findings by Blocker / Warning / Info across power rails, feedback dividers, decoupling, IC pinouts/straps, pull-ups, protection, ratings, interfaces, muted ERC checks, and Sch-PCB sync. Check <project_dir>/.agent_monkey/reports/ for prior first-principles-review-*.html reports to include a Resolved / Still Open / New delta, and open an Altium Monkey (Monkey Kit) HTML report via open_report or open_webview (project_path, save_to_project: true, file_name: \"first-principles-review-YYYYMMDD-HHMM.html\") with clickable altium:// cross-probe links.",
            IsBuiltIn: true,
            Category: "Review"),
        new QuickPromptItem(
            "builtin-review-delta",
            "Review Delta & Triage",
            "Run a read-only iterative review delta check (do not modify or save design files). Inspect <project_dir>/.agent_monkey/reports/ for the latest saved review/audit HTML report(s) and pull open Altium 365 threads via manage_comments (if connected). Re-verify every prior finding against live design state using review_live_design(force_compile: true, include_muted_checks: true), get_netlist, get_bom(include_not_fitted: true), compare_sch_pcb, get_unrouted, and run_drc, classifying each as Resolved, Still Open, or Regressed plus any New issues. Save and open an Altium Monkey (Monkey Kit) HTML triage report via open_report or open_webview (project_path, save_to_project: true, file_name: \"review-delta-YYYYMMDD-HHMM.html\") with KPI burn-down cards and clickable altium:// links.",
            IsBuiltIn: true,
            Category: "Review"),
        new QuickPromptItem(
            "builtin-multiboard-system-audit",
            "Multi-Board System Audit",
            "Run a read-only Multi-Board System audit across the .PrjMbd, .MbsDoc, and child boards (do not modify or save design files; never auto-open closed .MbaDoc files). Check get_session.companion_tools.x3.available: when x3 is installed, run headless `x3 inspect projects`, `x3 compile <project.PrjMbd>`, `x3 inspect system-nets <project.PrjMbd> --json`, and `x3 inspect mba <project.PrjMbd> --json` first to inspect system connectivity, cross-board net alias mismatches, C0 repeated-board fanout hazards, and 3D .MbaDoc cache health without stalling Altium; also call get_multiboard_system on an open .PrjMbd for live .MbsDoc ERC and unsaved edits. Check <project_dir>/.agent_monkey/reports/ for prior multiboard-system-audit-*.html reports to report a Resolved / Still Open / New delta, and open an Altium Monkey (Monkey Kit) HTML report via open_report or open_webview (project_path, save_to_project: true, file_name: \"multiboard-system-audit-YYYYMMDD-HHMM.html\") with clickable altium:// links.",
            IsBuiltIn: true,
            Category: "Review"),

        // --- Schematic & Power ---
        new QuickPromptItem(
            "builtin-power-tree",
            "Power Tree Map",
            "Run a read-only power-tree audit (do not modify or save design files) using review_live_design(force_compile: true), get_netlist, get_bom(include_not_fitted: true), and query_objects (plus open PCB copper/decoupling if present). Trace every rail from input to load—bridging populated 0 ohm jumpers, beads, inductors, fuses, and shunts while respecting DNP parts—verify regulator feedback-divider Vout math, enable/PGOOD sequencing, and estimated current/decoupling per rail. Check <project_dir>/.agent_monkey/reports/ for prior power-tree-*.html reports to report a Resolved / Still Open / New delta, and open an Altium Monkey (Monkey Kit) HTML report (open_report or open_webview with altium-monkey-theme.css, var(--mk-*), project_path, save_to_project: true, file_name: \"power-tree-YYYYMMDD-HHMM.html\") with clickable altium:// links.",
            IsBuiltIn: true,
            Category: "Schematic & Power"),
        new QuickPromptItem(
            "builtin-ic-pinout-strap",
            "IC Pinout & Strap Audit",
            "Run a read-only IC pinout and configuration audit (do not modify or save design files) using review_live_design(force_compile: true), get_netlist, get_bom(include_not_fitted: true), and query_objects (components + pins). For every IC verify: power/GND and exposed thermal-pad ties, boot/mode/address straps and active-low reset/EN polarities, interface pairings (TX/RX, D+/D-, diff-pair polarity, SPI CS pull-ups, I2C), unused pins and unplaced multi-part gates, and regulator feedback dividers. Check <project_dir>/.agent_monkey/reports/ for prior ic-pinout-strap-*.html reports to include a Resolved / Still Open / New delta, and open an Altium Monkey (Monkey Kit) HTML report via open_report or open_webview (project_path, save_to_project: true, file_name: \"ic-pinout-strap-YYYYMMDD-HHMM.html\") with clickable altium://pin/ and altium://sch/ links.",
            IsBuiltIn: true,
            Category: "Schematic & Power"),
        new QuickPromptItem(
            "builtin-bus-cap-pullup",
            "Bus Cap & Pull-Ups",
            "Run a read-only bus capacitance and pull-up/termination audit (do not modify or save design files) using get_netlist, get_bom(include_not_fitted: true), and query_objects (plus get_routing_context and evaluate_impedance for PCB trace C if a board is open). For I2C, SPI, UART, CAN/RS-485, reset, and power buses, compute total C (discrete + stated IC-pin assumption + trace C), equivalent Req (ignoring DNP parts), RC rise time, and sink current; flag out-of-spec values, voltage-domain pull-up mismatches, and duplicate pull-ups across sheets. Check <project_dir>/.agent_monkey/reports/ for prior bus-cap-pullup-*.html reports for a delta section, and open an Altium Monkey (Monkey Kit) HTML report (open_report/open_webview, project_path, save_to_project: true, file_name: \"bus-cap-pullup-YYYYMMDD-HHMM.html\") with clickable altium:// links.",
            IsBuiltIn: true,
            Category: "Schematic & Power"),
        new QuickPromptItem(
            "builtin-decoupling-ratings",
            "Decoupling & Ratings",
            "Run a read-only passive derating and decoupling audit (do not modify or save design files) using get_netlist, get_bom(include_not_fitted: true), and query_objects (schematic and open PCB if present). Check MLCC voltage derating (<2x margin and X5R/X7R DC-bias loss on small packages) and polarized cap orientation, per-IC bulk/HF decoupling coverage and PCB pin-to-cap loop distance, resistor wattage on shunts/limiters/pull-ups (>50% rated power), and TVS/diode/MOSFET voltage/current margins. Check <project_dir>/.agent_monkey/reports/ for prior decoupling-ratings-*.html reports to include a Resolved / Still Open / New delta, and open an Altium Monkey (Monkey Kit) HTML report via open_report or open_webview (project_path, save_to_project: true, file_name: \"decoupling-ratings-YYYYMMDD-HHMM.html\") with clickable altium:// links.",
            IsBuiltIn: true,
            Category: "Schematic & Power"),

        // --- PCB & SI ---
        new QuickPromptItem(
            "builtin-sch-pcb-sync",
            "Sch-PCB Sync & DRC",
            "Run a read-only schematic-to-PCB sync and DRC audit (do not modify or save design files): call compare_sch_pcb(open_report: false), get_unrouted, manage_drc_options(action: \"get\") to expose any disabled Batch DRC checks, and run_drc(include_waived: true) (flag stale/unpoured polygons; optionally cross-check saved boards with `x3 drc --json` if companion_tools.x3.available). Group mismatches, airwires, and active vs waived violations by severity and rule kind. Check <project_dir>/.agent_monkey/reports/ for prior sch-pcb-sync-drc-*.html reports to show a Resolved / Still Open / New delta, and open one unified Altium Monkey (Monkey Kit) HTML report via open_report or open_webview (project_path, save_to_project: true, file_name: \"sch-pcb-sync-drc-YYYYMMDD-HHMM.html\") with clickable altium://sch/ and altium://pcb/ links.",
            IsBuiltIn: true,
            Category: "PCB & SI"),
        new QuickPromptItem(
            "builtin-impedance-stackup",
            "Impedance & Stackup Audit",
            "Run a read-only SI, impedance, and stackup audit (do not modify or save design files): pull get_layer_stack(include_lsm_details: true, include_drill_pairs: true), get_routing_context(include_rules: true), manage_pcb_classes, manage_design_rules, and query_objects for high-speed nets and diff pairs. Run evaluate_impedance (batch_sweeps + stackup_overrides) to verify Z0/Zdiff, delay/skew (ps), via stubs, and fab/mask sensitivity (optionally cross-check saved boards with `x3 timing --json` if companion_tools.x3.available), and render stackup PNGs via manage_layer_stack(action: \"render_diagram\"). Keep SVG maps uncluttered (board outline, Top/Bottom toggle, target traces + sparse landmarks, hover tooltips—or embed fab-view SVG / capture_view). Check <project_dir>/.agent_monkey/reports/ for prior impedance-stackup-*.html reports for a delta, and open an Altium Monkey (Monkey Kit) HTML report (open_report/open_webview, project_path, save_to_project: true, file_name: \"impedance-stackup-YYYYMMDD-HHMM.html\") with altium://net/ links.",
            IsBuiltIn: true,
            Category: "PCB & SI"),
        new QuickPromptItem(
            "builtin-return-path-emi",
            "Return Path, EMI & ESD",
            "Run a read-only PCB return-path, EMI, and ESD audit (do not modify or save design files) using get_layer_stack, get_netlist, get_routing_context, manage_design_rules, and query_objects (board_outline, polygons/cutouts, vias, components, high-speed/clock/switching/external-IO tracks). Flag reference-plane split/moat crossings (quantify Z0 spikes via evaluate_impedance with dropped reference plane), signal layer transitions lacking nearby GND stitching vias (>1.5 mm), connector-to-TVS stub order, and board-edge setbacks. Keep any inline SVG map uncluttered (board outline, Top/Bottom indicator + toggle, flagged crossings/vias only, hover tooltips—or embed altium-monkey Python fab-view SVG / capture_view). Check <project_dir>/.agent_monkey/reports/ for prior return-path-emi-*.html reports for a delta section, and open an Altium Monkey (Monkey Kit) HTML report (open_report/open_webview, project_path, save_to_project: true, file_name: \"return-path-emi-YYYYMMDD-HHMM.html\") with clickable altium:// links.",
            IsBuiltIn: true,
            Category: "PCB & SI"),

        // --- BOM & Release ---
        new QuickPromptItem(
            "builtin-bom-stock",
            "BOM & Stock Check",
            "Run a read-only BOM, variant, and supply-chain audit (do not modify or save design files): call manage_project_variants and get_bom(include_not_fitted: true, open_report: false) with live ActiveBOM pricing, stock, and lifecycle status. Flag DNP/variant discrepancies, NRND/obsolete, zero-stock, single-source, missing MPN/manufacturer, footprint-vs-MPN package mismatches, and top cost drivers. Check <project_dir>/.agent_monkey/reports/ for prior bom-stock-*.html reports to highlight stock, lifecycle, or cost deltas, and open a filterable Altium Monkey (Monkey Kit) HTML BOM report via open_report or open_webview (project_path, save_to_project: true, file_name: \"bom-stock-YYYYMMDD-HHMM.html\") with clickable altium://refs/ links.",
            IsBuiltIn: true,
            Category: "BOM & Release"),
        new QuickPromptItem(
            "builtin-dfm-silk-dfa",
            "DFM, Silk & 3D DFA",
            "Run a read-only DFM, silkscreen, and 3D DFA audit (do not modify or save design files): inspect get_layer_stack, manufacturing-scoped run_drc (annular ring, hole-to-hole, mask sliver, silk-to-mask, silk-to-silk, acute angle, outline clearance, vias under SMD, component clearance, height), and query_objects (board_outline, pads, vias, TOPOVERLAY/BOTTOMOVERLAY text, body_3d). Flag drill aspect ratio (>10:1), untented via-in-pad, silkscreen overlaps/tiny text/missing Pin-1 markers, missing fiducials, and missing/colliding 3D STEP models; attach capture_view or altium-monkey Python fab-view SVG visuals of top hotspots. Check <project_dir>/.agent_monkey/reports/ for prior dfm-silk-dfa-*.html reports for a delta section, and open an Altium Monkey (Monkey Kit) HTML report (open_report/open_webview, project_path, save_to_project: true, file_name: \"dfm-silk-dfa-YYYYMMDD-HHMM.html\") with clickable altium://pcb/ links.",
            IsBuiltIn: true,
            Category: "BOM & Release"),
    };

    private readonly object gate = new();

    public TerminalPromptStore(string? settingsPath = null)
    {
        SettingsPath = string.IsNullOrWhiteSpace(settingsPath)
            ? DefaultSettingsPath()
            : settingsPath.Trim();
    }

    public string SettingsPath { get; }

    public static string DefaultSettingsPath() =>
        Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "AgentMonkey",
            "terminal-settings.json");

    /// <summary>Loads persisted settings, returning empty defaults when the file is missing or malformed.</summary>
    public TerminalSettingsData LoadSettings()
    {
        lock (gate)
        {
            return LoadSettingsUnlocked();
        }
    }

    /// <summary>Returns built-in quick prompts followed by any user-saved custom quick prompts.</summary>
    public IReadOnlyList<QuickPromptItem> GetAllQuickPrompts()
    {
        TerminalSettingsData data = LoadSettings();
        if (data.CustomQuickPrompts.Count == 0)
        {
            return BuiltInQuickPrompts;
        }

        var combined = new List<QuickPromptItem>(BuiltInQuickPrompts.Count + data.CustomQuickPrompts.Count);
        combined.AddRange(BuiltInQuickPrompts);
        combined.AddRange(data.CustomQuickPrompts);
        return combined;
    }

    /// <summary>
    /// Returns the user's saved custom system prompt, or <c>null</c> when using the built-in default.
    /// </summary>
    public string? LoadCustomSystemPrompt() => LoadSettings().SystemPrompt;

    /// <summary>
    /// Saves a custom system prompt override, or clears it when <paramref name="prompt"/>
    /// is empty or matches <see cref="TerminalCliCatalog.DefaultSystemPrompt"/>.
    /// Returns the normalized custom prompt (or <c>null</c> when reset to default).
    /// </summary>
    public string? SaveCustomSystemPrompt(string? prompt)
    {
        string? normalized = NormalizeOverride(prompt);

        lock (gate)
        {
            TerminalSettingsData current = LoadSettingsUnlocked();
            SaveSettingsUnlocked(current with { SystemPrompt = normalized });
        }

        return normalized;
    }

    /// <summary>Adds a user-defined quick prompt and persists it to <c>terminal-settings.json</c>.</summary>
    public QuickPromptItem AddQuickPrompt(string title, string prompt)
    {
        string cleanTitle = (title ?? string.Empty).Trim();
        string cleanPrompt = (prompt ?? string.Empty).Trim();
        if (cleanTitle.Length == 0)
        {
            throw new ArgumentException("Quick prompt title is required.", nameof(title));
        }

        if (cleanPrompt.Length == 0)
        {
            throw new ArgumentException("Quick prompt text is required.", nameof(prompt));
        }

        if (cleanTitle.Length > MaxQuickPromptTitleLength)
        {
            cleanTitle = cleanTitle.Substring(0, MaxQuickPromptTitleLength).TrimEnd();
        }

        if (cleanPrompt.Length > MaxQuickPromptBodyLength)
        {
            cleanPrompt = cleanPrompt.Substring(0, MaxQuickPromptBodyLength).TrimEnd();
        }

        var created = new QuickPromptItem("user-" + Guid.NewGuid().ToString("N").Substring(0, 10), cleanTitle, cleanPrompt, IsBuiltIn: false);

        lock (gate)
        {
            TerminalSettingsData current = LoadSettingsUnlocked();
            var list = current.CustomQuickPrompts.ToList();
            if (list.Count >= MaxCustomQuickPrompts)
            {
                throw new InvalidOperationException("Maximum number of custom quick prompts (" + MaxCustomQuickPrompts + ") reached.");
            }

            list.Add(created);
            SaveSettingsUnlocked(current with { CustomQuickPrompts = list });
        }

        return created;
    }

    /// <summary>Deletes a user-defined quick prompt by id. Returns true if one was removed.</summary>
    public bool DeleteQuickPrompt(string id)
    {
        string target = (id ?? string.Empty).Trim();
        if (target.Length == 0)
        {
            return false;
        }

        lock (gate)
        {
            TerminalSettingsData current = LoadSettingsUnlocked();
            var list = current.CustomQuickPrompts.ToList();
            int removed = list.RemoveAll(q => string.Equals(q.Id, target, StringComparison.Ordinal));
            if (removed == 0)
            {
                return false;
            }

            SaveSettingsUnlocked(current with { CustomQuickPrompts = list });
            return true;
        }
    }

    public static string? NormalizeOverride(string? prompt)
    {
        if (string.IsNullOrWhiteSpace(prompt))
        {
            return null;
        }

        string trimmed = prompt.Trim();
        if (trimmed.Length > MaxCustomPromptLength)
        {
            trimmed = trimmed.Substring(0, MaxCustomPromptLength).TrimEnd();
        }

        return string.Equals(trimmed, TerminalCliCatalog.DefaultSystemPrompt, StringComparison.Ordinal)
            ? null
            : trimmed;
    }

    private TerminalSettingsData LoadSettingsUnlocked()
    {
        try
        {
            if (!File.Exists(SettingsPath))
            {
                return new TerminalSettingsData(null, Array.Empty<QuickPromptItem>(), Array.Empty<string>());
            }

            string json = File.ReadAllText(SettingsPath, Encoding.UTF8);
            if (string.IsNullOrWhiteSpace(json))
            {
                return new TerminalSettingsData(null, Array.Empty<QuickPromptItem>(), Array.Empty<string>());
            }

            using JsonDocument doc = JsonDocument.Parse(json);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return new TerminalSettingsData(null, Array.Empty<QuickPromptItem>(), Array.Empty<string>());
            }

            string? systemPrompt = null;
            if (root.TryGetProperty("system_prompt", out JsonElement prop) && prop.ValueKind == JsonValueKind.String)
            {
                systemPrompt = NormalizeOverride(prop.GetString());
            }

            var customPrompts = new List<QuickPromptItem>();
            if (root.TryGetProperty("custom_quick_prompts", out JsonElement qpEl) && qpEl.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement item in qpEl.EnumerateArray())
                {
                    if (item.ValueKind != JsonValueKind.Object)
                    {
                        continue;
                    }

                    string? id = item.TryGetProperty("id", out JsonElement idEl) && idEl.ValueKind == JsonValueKind.String
                        ? idEl.GetString()?.Trim()
                        : null;
                    string? title = item.TryGetProperty("title", out JsonElement titleEl) && titleEl.ValueKind == JsonValueKind.String
                        ? titleEl.GetString()?.Trim()
                        : null;
                    string? body = item.TryGetProperty("prompt", out JsonElement bodyEl) && bodyEl.ValueKind == JsonValueKind.String
                        ? bodyEl.GetString()?.Trim()
                        : null;
                    if (string.IsNullOrWhiteSpace(title) || string.IsNullOrWhiteSpace(body))
                    {
                        continue;
                    }

                    if (string.IsNullOrWhiteSpace(id))
                    {
                        id = "user-" + customPrompts.Count.ToString(System.Globalization.CultureInfo.InvariantCulture);
                    }

                    customPrompts.Add(new QuickPromptItem(id!, title!, body!, IsBuiltIn: false));
                    if (customPrompts.Count >= MaxCustomQuickPrompts)
                    {
                        break;
                    }
                }
            }

            var extraPathDirs = new List<string>();
            if (root.TryGetProperty("extra_path_dirs", out JsonElement pathEl) && pathEl.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement item in pathEl.EnumerateArray())
                {
                    if (item.ValueKind == JsonValueKind.String)
                    {
                        string? dir = item.GetString()?.Trim();
                        if (!string.IsNullOrEmpty(dir))
                        {
                            extraPathDirs.Add(dir);
                        }
                    }
                }
            }

            return new TerminalSettingsData(systemPrompt, customPrompts, extraPathDirs);
        }
        catch
        {
            return new TerminalSettingsData(null, Array.Empty<QuickPromptItem>(), Array.Empty<string>());
        }
    }

    private void SaveSettingsUnlocked(TerminalSettingsData data)
    {
        string? dir = Path.GetDirectoryName(SettingsPath);
        if (!string.IsNullOrWhiteSpace(dir))
        {
            Directory.CreateDirectory(dir);
        }

        byte[] bytes = JsonSerializer.SerializeToUtf8Bytes(
            new
            {
                system_prompt = data.SystemPrompt,
                custom_quick_prompts = data.CustomQuickPrompts.Select(q => new
                {
                    id = q.Id,
                    title = q.Title,
                    prompt = q.Prompt,
                }).ToArray(),
                extra_path_dirs = data.ExtraPathDirs.ToArray(),
            },
            new JsonSerializerOptions { WriteIndented = true });

        string tempPath = SettingsPath + ".tmp." + Guid.NewGuid().ToString("N");
        try
        {
            File.WriteAllBytes(tempPath, bytes);
            File.Move(tempPath, SettingsPath, overwrite: true);
        }
        finally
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
            }
        }
    }
}
