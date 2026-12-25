#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Verification;
using Basic;
using RT_ClientServerInterface;
using RT_PCB;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// Implements <c>get_project_summary</c>: compact, low-token project orientation
/// covering documents, variants, schematic component prefix counts, power/ground
/// rails, differential pairs, net classes, available parameters, and open PCB snapshot.
/// </summary>
internal static class ProjectSummaryOperations
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["get_project_summary"] = (input, json) => GetProjectSummary(client, input, json);
    }

    private static void GetProjectSummary(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units") ?? "mm");

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();
        string projectKind = Path.GetExtension(projectPath).TrimStart('.');

        var readWarnings = new ReadWarnings();
        var warnings = new List<string>();

        // 1. Variants
        string activeVariant = string.Empty;
        var variants = new List<string>();
        try
        {
            IProjectVariant? curVar = project.DM_CurrentProjectVariant();
            activeVariant = curVar?.DM_Description() ?? "[No Variations]";
            int vCount = project.DM_ProjectVariantCount();
            for (int i = 0; i < vCount; i++)
            {
                string? desc = project.DM_ProjectVariants(i)?.DM_Description();
                if (!string.IsNullOrWhiteSpace(desc)) variants.Add(desc!);
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not read variants: " + ex.Message);
        }

        // 2. Document inventory
        var docCounts = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        var schSheets = new List<string>();
        string? firstPcbPath = null;
        foreach (IDocument doc in LiveDesign.LogicalDocuments(project))
        {
            string kind = doc.DM_DocumentKind() ?? Path.GetExtension(doc.DM_FullPath() ?? string.Empty);
            if (string.IsNullOrWhiteSpace(kind)) kind = "UNKNOWN";
            docCounts[kind] = docCounts.TryGetValue(kind, out int c) ? c + 1 : 1;

            string fullPath = doc.DM_FullPath() ?? string.Empty;
            if (string.Equals(kind, "SCH", StringComparison.OrdinalIgnoreCase))
            {
                schSheets.Add(Path.GetFileName(fullPath));
            }
            else if (firstPcbPath == null &&
                     (string.Equals(kind, "PCB", StringComparison.OrdinalIgnoreCase) ||
                      fullPath.EndsWith(".PcbDoc", StringComparison.OrdinalIgnoreCase)))
            {
                firstPcbPath = fullPath;
            }
        }

        // 3. Compiled schematic summary (for PCB projects)
        int componentCount = 0;
        var designators = new List<string>();
        int netCount = 0;
        var powerRails = new List<string>();
        var groundRails = new List<string>();
        int diffPairCount = 0;
        var netClasses = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var paramNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        if (schSheets.Count > 0)
        {
            LiveCompile.Run(project, ReviewOperation.CompileStrategy, readWarnings);
            IDocument? flat = readWarnings.Try(() => project.DM_DocumentFlattened(), null, "IProject.DM_DocumentFlattened");
            if (flat != null)
            {
                componentCount = flat.DM_ComponentCount();
                for (int i = 0; i < componentCount; i++)
                {
                    IComponent? comp = flat.DM_Components(i);
                    if (comp == null) continue;
                    string des = SchPcbCompareOperations.SafeString(() => comp.DM_PhysicalDesignator());
                    if (des.Length > 0) designators.Add(des);
                    try
                    {
                        int pc = comp.DM_ParameterCount();
                        for (int p = 0; p < pc; p++)
                        {
                            string pn = SchPcbCompareOperations.SafeString(() => comp.DM_Parameters(p)?.DM_Name());
                            if (pn.Length > 0) paramNames.Add(pn);
                        }
                    }
                    catch { }
                }

                netCount = flat.DM_NetCount();
                for (int i = 0; i < netCount; i++)
                {
                    INet? net = flat.DM_Nets(i);
                    if (net == null) continue;
                    string nName = SchPcbCompareOperations.SafeString(() => net.DM_FullNetName());
                    if (nName.Length == 0) nName = SchPcbCompareOperations.SafeString(() => net.DM_NetName());
                    if (ProjectSummaryHelper.IsGroundRail(nName)) groundRails.Add(nName);
                    else if (ProjectSummaryHelper.IsPowerRail(nName)) powerRails.Add(nName);
                }

                try { diffPairCount = flat.DM_DifferentialPairCount(); } catch { }
                try
                {
                    int ncCount = flat.DM_NetClassCount();
                    for (int i = 0; i < ncCount; i++)
                    {
                        string ncName = SchPcbCompareOperations.SafeString(() => flat.DM_NetClasses(i)?.DM_Name());
                        if (ncName.Length > 0) netClasses.Add(ncName);
                    }
                }
                catch { }
            }
        }

        Dictionary<string, int> prefixCounts = ProjectSummaryHelper.BucketDesignatorPrefixes(designators);

        // 4. Optional open PCB snapshot (never forces loading a closed board if not open in memory)
        PcbSnapshot? pcbSnap = null;
        if (!string.IsNullOrWhiteSpace(firstPcbPath))
        {
            try
            {
                IPCB_Board? openBoard = PCB.GlobalVars.PCBServer?.GetPCBBoardByPath(firstPcbPath);
                if (openBoard != null)
                {
                    TCoordRect rect = openBoard.GetState_BoardOutline()?.BoundingRectangle() ?? default;
                    double width = Lengths.FromCoord(Math.Abs(rect.Right - rect.Left), unit);
                    double height = Lengths.FromCoord(Math.Abs(rect.Top - rect.Bottom), unit);
                    int copperLayers = 0;
                    int impCount = 0;
                    int drillPairs = 0;
                    try
                    {
                        IPCB_MasterLayerStack? ms = openBoard.GetState_MasterStack();
                        if (ms is IPCB_MasterLayerStack2 ms2)
                        {
                            impCount = ms2.GetImpedanceProfileCount();
                        }

                        IPCB_LayerStack_V7 v7 = openBoard.GetState_LayerStack_V7();
                        for (IPCB_LayerObject_V7? lo = v7.FirstLayer(); lo != null && copperLayers < 128; lo = v7.NextLayer(lo))
                        {
                            copperLayers++;
                        }
                    }
                    catch { }

                    try { drillPairs = openBoard.GetState_DrillLayerPairsCount(); } catch { }

                    int pcbComps = CountPcbObjects(openBoard, TObjectId.eComponentObject);
                    int pcbNets = CountPcbObjects(openBoard, TObjectId.eNetObject);
                    pcbSnap = new PcbSnapshot(firstPcbPath!, width, height, copperLayers, pcbComps, pcbNets, impCount, drillPairs);
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read open PCB summary: " + ex.Message);
            }
        }

        foreach (string w in readWarnings.Items) warnings.Add(w);

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.project_summary");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("project_kind", projectKind);
        json.WriteString("active_variant", activeVariant);

        json.WriteStartArray("variants");
        foreach (string v in variants) json.WriteStringValue(v);
        json.WriteEndArray();

        json.WriteStartObject("document_counts");
        foreach (KeyValuePair<string, int> kv in docCounts.OrderBy(k => k.Key, StringComparer.OrdinalIgnoreCase))
        {
            json.WriteNumber(kv.Key, kv.Value);
        }

        json.WriteEndObject();

        json.WriteStartArray("schematic_sheets");
        foreach (string s in schSheets) json.WriteStringValue(s);
        json.WriteEndArray();

        json.WriteNumber("component_count", componentCount);
        json.WriteStartObject("component_prefix_counts");
        foreach (KeyValuePair<string, int> kv in prefixCounts)
        {
            json.WriteNumber(kv.Key, kv.Value);
        }

        json.WriteEndObject();

        json.WriteNumber("net_count", netCount);
        json.WriteStartArray("power_rails");
        foreach (string r in powerRails.Distinct(StringComparer.OrdinalIgnoreCase).OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
        {
            json.WriteStringValue(r);
        }

        json.WriteEndArray();

        json.WriteStartArray("ground_rails");
        foreach (string r in groundRails.Distinct(StringComparer.OrdinalIgnoreCase).OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
        {
            json.WriteStringValue(r);
        }

        json.WriteEndArray();

        json.WriteNumber("differential_pair_count", diffPairCount);
        json.WriteStartArray("net_classes");
        foreach (string nc in netClasses.OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
        {
            json.WriteStringValue(nc);
        }

        json.WriteEndArray();

        json.WriteStartArray("available_parameters");
        foreach (string p in paramNames.OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
        {
            json.WriteStringValue(p);
        }

        json.WriteEndArray();

        if (pcbSnap != null)
        {
            json.WriteStartObject("pcb");
            json.WriteString("pcb_path", pcbSnap.PcbPath);
            json.WriteString("units", unit == LengthUnit.Mm ? "mm" : "mil");
            json.WriteNumber("board_width", Math.Round(pcbSnap.Width, 4));
            json.WriteNumber("board_height", Math.Round(pcbSnap.Height, 4));
            json.WriteNumber("copper_layer_count", pcbSnap.CopperLayers);
            json.WriteNumber("component_count", pcbSnap.Components);
            json.WriteNumber("net_count", pcbSnap.Nets);
            json.WriteNumber("impedance_profile_count", pcbSnap.ImpedanceProfiles);
            json.WriteNumber("drill_pair_count", pcbSnap.DrillPairs);
            json.WriteEndObject();
        }

        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static int CountPcbObjects(IPCB_Board board, TObjectId objId)
    {
        int count = 0;
        IPCB_BoardIterator iter = board.BoardIterator_Create();
        try
        {
            iter.SetState_FilterAll();
            iter.AddFilter_AllLayers();
            for (IPCB_Primitive? prim = iter.FirstPCBObject(); prim != null; prim = iter.NextPCBObject())
            {
                if (prim.GetState_ObjectID() == objId)
                {
                    count++;
                }
            }
        }
        finally
        {
            board.BoardIterator_Destroy(ref iter);
        }

        return count;
    }

    private sealed record PcbSnapshot(
        string PcbPath,
        double Width,
        double Height,
        int CopperLayers,
        int Components,
        int Nets,
        int ImpedanceProfiles,
        int DrillPairs);
}
