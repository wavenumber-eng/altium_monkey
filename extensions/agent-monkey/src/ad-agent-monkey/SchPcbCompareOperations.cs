#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Reports;
using AgentMonkey.Core.Verification;
using RT_ClientServerInterface;
using RT_PCB;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// Implements <c>compare_sch_pcb</c>: non-modal Schematic-to-PCB ECO comparison
/// between the compiled schematic flattened document and a live PCB document.
/// </summary>
internal static class SchPcbCompareOperations
{
    internal static void Register(
        IDictionary<string, HostOperation> operations,
        IClient client,
        Func<AgentMonkeyServer?> getServer,
        Func<string, string, bool> openInWebView,
        Action refreshPanel)
    {
        operations["compare_sch_pcb"] = (input, json) => CompareSchPcb(client, input, json, getServer, openInWebView, refreshPanel);
    }

    private static void CompareSchPcb(
        IClient client,
        JsonElement input,
        Utf8JsonWriter json,
        Func<AgentMonkeyServer?> getServer,
        Func<string, string, bool> openInWebView,
        Action refreshPanel)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string? explicitPcbPath = ObjectEdits.Text(input, "pcb_path")?.Trim();
        string? requestedVariant = ObjectEdits.Text(input, "variant")?.Trim();
        bool checkPins = ObjectEdits.Flag(input, "check_pins") ?? true;
        bool checkComments = ObjectEdits.Flag(input, "check_comments") ?? true;
        bool openReport = ObjectEdits.Flag(input, "open_report") ?? false;

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();
        if (projectPath.EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(
                "compare_sch_pcb targets single-board .PrjPcb projects; compiling a .PrjMbd directly can trigger .MbaDoc 3D rebuilds. " +
                "Pass a child .PrjPcb path to compare_sch_pcb, or use get_multiboard_system / headless `x3 compile \"" + projectPath +
                "\"` and `x3 inspect system-nets \"" + projectPath + "\" --json` for multi-board inspection.");
        }

        string pcbPath;
        if (!string.IsNullOrWhiteSpace(explicitPcbPath))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(explicitPcbPath!, out pcbPath))
            {
                throw OperationException.BadInput("pcb_path must be an absolute path to a .PcbDoc.");
            }
        }
        else
        {
            IDocument? pcbDoc = LiveDesign.ProjectDocuments(client, project)
                .FirstOrDefault(d => string.Equals(d.DM_DocumentKind(), "PCB", StringComparison.OrdinalIgnoreCase) ||
                                     (d.DM_FullPath() ?? string.Empty).EndsWith(".PcbDoc", StringComparison.OrdinalIgnoreCase));
            if (pcbDoc == null || string.IsNullOrWhiteSpace(pcbDoc.DM_FullPath()))
            {
                throw OperationException.NotFound("pcb_not_found", "Project " + Path.GetFileName(projectPath) + " contains no .PcbDoc document.");
            }

            pcbPath = pcbDoc.DM_FullPath()!;
        }

        var readWarnings = new ReadWarnings();
        var warnings = new List<string>();

        LiveCompile.Run(project, ReviewOperation.CompileStrategy, readWarnings);
        IDocument? flat = readWarnings.Try(() => project.DM_DocumentFlattened(), null, "IProject.DM_DocumentFlattened");
        if (flat == null)
        {
            throw new OperationException(500, "compile_failed", "Project did not produce a flattened document after compile.");
        }

        IProjectVariant? activeVariant = ResolveVariant(project, requestedVariant, warnings);
        string variantName = activeVariant?.DM_Description() ?? string.Empty;

        // 1. Read compiled schematic components & pin-to-net bindings.
        var schComps = new List<SchPcbDiffEngine.SchComponentSnapshot>();
        var schNets = new List<string>();
        var schPins = new List<SchPcbDiffEngine.SchPinNetBinding>();

        int compCount = flat.DM_ComponentCount();
        for (int i = 0; i < compCount; i++)
        {
            IComponent? comp = flat.DM_Components(i);
            if (comp == null) continue;
            string des = comp.DM_PhysicalDesignator() ?? string.Empty;
            if (string.IsNullOrWhiteSpace(des)) continue;

            bool hasPcb = HasPcbFootprintPresence(comp);
            string footprint = comp.DM_Footprint() ?? string.Empty;
            string comment = comp.DM_Comment() ?? string.Empty;
            string uid = SafeString(() => comp.DM_UniqueId());
            string docPath = SafeString(() => comp.DM_OwnerDocumentFullPath());
            bool fitted = true;

            if (activeVariant != null)
            {
                IComponentVariation? varInfo = FindVariation(activeVariant, des, uid);
                if (varInfo != null)
                {
                    TVariationKind kind = varInfo.DM_VariationKind();
                    if (kind == TVariationKind.eVariation_NotFitted)
                    {
                        fitted = false;
                    }
                    else if (kind == TVariationKind.eVariation_Alternate)
                    {
                        string altPart = SafeString(() => varInfo.DM_AlternatePart());
                        if (altPart.Length > 0) comment = altPart;
                        try
                        {
                            int pvCount = varInfo.DM_VariationCount();
                            for (int pi = 0; pi < pvCount; pi++)
                            {
                                IParameterVariation? pv = varInfo.DM_Variations(pi);
                                if (pv == null) continue;
                                string pName = SafeString(() => pv.DM_ParameterName());
                                string pVal = SafeString(() => pv.DM_VariedValue());
                                if (string.Equals(pName, "Comment", StringComparison.OrdinalIgnoreCase) && pVal.Length > 0) comment = pVal;
                                if (string.Equals(pName, "Footprint", StringComparison.OrdinalIgnoreCase) && pVal.Length > 0) footprint = pVal;
                            }
                        }
                        catch { }
                    }
                }
            }

            schComps.Add(new SchPcbDiffEngine.SchComponentSnapshot(des, footprint, comment, uid, docPath, fitted, hasPcb));
        }

        int netCount = flat.DM_NetCount();
        for (int i = 0; i < netCount; i++)
        {
            INet? net = flat.DM_Nets(i);
            if (net == null) continue;
            string netName = SafeString(() => net.DM_FullNetName());
            if (netName.Length == 0) netName = SafeString(() => net.DM_NetName());
            if (netName.Length == 0) netName = SafeString(() => net.DM_CalculatedNetName());
            if (netName.Length > 0) schNets.Add(netName);

            if (checkPins)
            {
                int pinCount = net.DM_PinCount();
                for (int p = 0; p < pinCount; p++)
                {
                    INetItem? pin = net.DM_Pins(p);
                    if (pin == null) continue;
                    string pDes = SafeString(() => pin.DM_PhysicalPartDesignator());
                    string pNum = SafeString(() => pin.DM_PinNumber());
                    if (pDes.Length > 0 && pNum.Length > 0)
                    {
                        schPins.Add(new SchPcbDiffEngine.SchPinNetBinding(pDes, pNum, netName));
                    }
                }
            }
        }

        // 2. Read live PCB components, nets, and pads.
        LiveBoard live = LiveBoard.Require(client, pcbPath);
        pcbPath = live.Path;

        var pcbComps = new List<SchPcbDiffEngine.PcbComponentSnapshot>();
        var pcbPads = new List<SchPcbDiffEngine.PcbPadNetBinding>();
        var pcbNets = new List<string>();

        IPCB_BoardIterator netIter = live.Board.BoardIterator_Create();
        try
        {
            netIter.SetState_FilterAll();
            netIter.AddFilter_AllLayers();
            for (IPCB_Primitive? prim = netIter.FirstPCBObject(); prim != null; prim = netIter.NextPCBObject())
            {
                if (prim is IPCB_Net n)
                {
                    string nName = n.GetState_Name() ?? string.Empty;
                    if (nName.Length > 0) pcbNets.Add(nName);
                }
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref netIter);
        }

        live.Walk(componentObjects: checkPins, (primitive, owner) =>
        {
            if (primitive is IPCB_Component comp)
            {
                string des = comp.GetState_Name()?.GetState_Text() ?? string.Empty;
                string pattern = comp.GetState_Pattern() ?? string.Empty;
                string comment = comp.GetState_Comment()?.GetState_Text() ?? string.Empty;
                string srcUid = SafeString(() => comp.GetState_SourceUniqueId());
                string objId = BoardObjects.IdOf(comp);
                pcbComps.Add(new SchPcbDiffEngine.PcbComponentSnapshot(des, pattern, comment, srcUid, objId));
            }
            else if (checkPins && primitive is IPCB_Pad pad && owner != null)
            {
                string des = owner.GetState_Name()?.GetState_Text() ?? string.Empty;
                string padName = pad.GetState_Name() ?? string.Empty;
                string padNet = pad.GetState_Net()?.GetState_Name() ?? string.Empty;
                string padId = BoardObjects.IdOf(pad);
                if (des.Length > 0 && padName.Length > 0)
                {
                    pcbPads.Add(new SchPcbDiffEngine.PcbPadNetBinding(des, padName, padNet, padId));
                }
            }
        });

        SchPcbDiffEngine.DiffResult diff = SchPcbDiffEngine.Compare(
            schComps,
            pcbComps,
            schNets,
            pcbNets,
            schPins,
            pcbPads,
            checkPins,
            checkComments);

        foreach (string w in readWarnings.Items) warnings.Add(w);

        string? reportUrl = null;
        string? reportFilePath = null;
        if (openReport)
        {
            try
            {
                string title = Path.GetFileNameWithoutExtension(projectPath) + " — SCH↔PCB Diff";
                string payload = SchPcbDiffEngine.BuildReportPayloadJson(projectPath, pcbPath, variantName, diff);
                using JsonDocument reportDoc = JsonDocument.Parse(payload);
                string html = ReportRenderer.Render(reportDoc.RootElement, defaultUiTheme: UiThemeDetector.Read().Theme);
                reportFilePath = ProjectReportsStore.SaveHtmlReport(projectPath, "sch-pcb-diff.html", title, html);
                AgentMonkeyServer? srv = getServer();
                reportUrl = srv != null
                    ? srv.BaseUrl + srv.Views.RegisterFile(reportFilePath, title, enableProbe: true)
                    : new Uri(reportFilePath).AbsoluteUri;
                openInWebView(reportUrl, title);
                refreshPanel();
            }
            catch (Exception ex)
            {
                warnings.Add("Could not open diff HTML report: " + ex.Message);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.sch_pcb_diff");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("pcb_path", pcbPath);
        json.WriteString("variant", variantName);
        json.WriteBoolean("is_in_sync", diff.IsInSync);
        json.WriteNumber("schematic_component_count", diff.SchematicComponentCount);
        json.WriteNumber("pcb_component_count", diff.PcbComponentCount);
        json.WriteNumber("schematic_net_count", diff.SchematicNetCount);
        json.WriteNumber("pcb_net_count", diff.PcbNetCount);

        json.WriteStartArray("component_diffs");
        foreach (SchPcbDiffEngine.ComponentDiff d in diff.ComponentDiffs)
        {
            json.WriteStartObject();
            json.WriteString("kind", d.Kind);
            json.WriteString("designator", d.Designator);
            if (d.SchematicValue != null) json.WriteString("schematic_value", d.SchematicValue);
            if (d.PcbValue != null) json.WriteString("pcb_value", d.PcbValue);
            if (!string.IsNullOrWhiteSpace(d.SchematicDocument)) json.WriteString("schematic_document", d.SchematicDocument);
            if (!string.IsNullOrWhiteSpace(d.PcbObjectId)) json.WriteString("pcb_object_id", d.PcbObjectId);
            json.WriteString("details", d.Details);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("missing_nets_on_pcb");
        foreach (string n in diff.MissingNetsOnPcb) json.WriteStringValue(n);
        json.WriteEndArray();

        json.WriteStartArray("extra_nets_on_pcb");
        foreach (string n in diff.ExtraNetsOnPcb) json.WriteStringValue(n);
        json.WriteEndArray();

        json.WriteStartArray("pin_net_diffs");
        foreach (SchPcbDiffEngine.PinNetDiff p in diff.PinNetDiffs)
        {
            json.WriteStartObject();
            json.WriteString("designator", p.Designator);
            json.WriteString("pin", p.Pin);
            json.WriteString("schematic_net", p.SchematicNet);
            json.WriteString("pcb_net", p.PcbNet);
            if (!string.IsNullOrWhiteSpace(p.PcbPadId)) json.WriteString("pcb_pad_id", p.PcbPadId);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("unlinked_on_pcb");
        foreach (SchPcbDiffEngine.UnlinkedComponent u in diff.UnlinkedOnPcb)
        {
            json.WriteStartObject();
            json.WriteString("designator", u.Designator);
            json.WriteString("schematic_unique_id", u.SchematicUniqueId);
            json.WriteString("pcb_object_id", u.PcbObjectId);
            if (!string.IsNullOrWhiteSpace(u.SchematicDocument)) json.WriteString("schematic_document", u.SchematicDocument);
            json.WriteString("details", u.Details);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        if (reportUrl != null) json.WriteString("report_url", reportUrl);
        if (reportFilePath != null) json.WriteString("report_file_path", reportFilePath);

        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    internal static bool HasPcbFootprintPresence(IComponent comp)
    {
        try
        {
            string kindStr = ReadComponentTypeString(comp);
            if (kindStr.IndexOf("Graphical", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                return false;
            }
        }
        catch
        {
            // Ignore; default to expecting PCB presence unless graphical.
        }

        return true;
    }

    internal static string ReadComponentTypeString(IComponent comp)
        => AltiumSdkCompat.ReadComponentTypeString(comp);

    internal static IProjectVariant? ResolveVariant(IProject project, string? requestedVariant, List<string> warnings)
    {
        if (string.IsNullOrWhiteSpace(requestedVariant) ||
            string.Equals(requestedVariant, "[No Variations]", StringComparison.OrdinalIgnoreCase))
        {
            return null;
        }

        int count = project.DM_ProjectVariantCount();
        for (int i = 0; i < count; i++)
        {
            IProjectVariant? v = project.DM_ProjectVariants(i);
            if (v != null && string.Equals(v.DM_Description(), requestedVariant, StringComparison.OrdinalIgnoreCase))
            {
                return v;
            }
        }

        warnings.Add("Requested variant " + SchEdit.Quote(requestedVariant!) + " was not found; compared against base design.");
        return null;
    }

    internal static IComponentVariation? FindVariation(IProjectVariant variant, string designator, string uniqueId)
    {
        try
        {
            int count = variant.DM_VariationCount();
            for (int i = 0; i < count; i++)
            {
                IComponentVariation? cv = variant.DM_Variations(i);
                if (cv == null) continue;
                string cvUid = SafeString(() => cv.DM_UniqueId());
                string cvDes = SafeString(() => cv.DM_PhysicalDesignator());
                if ((!string.IsNullOrEmpty(uniqueId) && string.Equals(cvUid, uniqueId, StringComparison.OrdinalIgnoreCase)) ||
                    string.Equals(cvDes, designator, StringComparison.OrdinalIgnoreCase))
                {
                    return cv;
                }
            }
        }
        catch
        {
            // Ignore variant lookup issues on malformed projects.
        }

        return null;
    }

    internal static string SafeString(Func<string?> getter)
    {
        try
        {
            return getter() ?? string.Empty;
        }
        catch
        {
            return string.Empty;
        }
    }
}
