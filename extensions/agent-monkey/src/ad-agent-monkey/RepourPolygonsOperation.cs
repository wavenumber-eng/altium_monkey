#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_PCB;

namespace AgentMonkey.Altium;

/// <summary>
/// repour_polygons: repours all or selected polygon pours on an open board (.PcbDoc) inside one Undo step.
/// Matches RepourPolygonsInput / RepourPolygonsResult in contracts/main.tsp.
/// </summary>
internal static class RepourPolygonsOperation
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client) =>
        operations["repour_polygons"] = (input, json) => Run(client, input, json);

    private static void Run(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        bool dryRun = input.TryGetProperty("dry_run", out JsonElement dryEl) && dryEl.GetBoolean();
        HashSet<string>? filter = null;
        if (input.TryGetProperty("polygons", out JsonElement polyEl) && polyEl.ValueKind == JsonValueKind.Array && polyEl.GetArrayLength() > 0)
        {
            filter = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (JsonElement item in polyEl.EnumerateArray())
            {
                string val = item.ValueKind == JsonValueKind.String ? (item.GetString() ?? string.Empty).Trim() : string.Empty;
                if (val.Length == 0)
                {
                    throw OperationException.BadInput("Each entry in polygons must be a non-empty polygon name or id.");
                }

                filter.Add(val);
            }
        }

        LiveBoard live = LiveBoard.Require(client, path);
        List<IPCB_Polygon> allPolygons = live.Polygons();
        List<IPCB_Polygon> targets = filter == null
            ? allPolygons
            : allPolygons.Where(p =>
                filter.Contains(p.GetState_Name() ?? string.Empty) ||
                filter.Contains(BoardObjects.IdOf(p))).ToList();

        var warnings = new List<string>();
        if (filter != null)
        {
            var matched = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (IPCB_Polygon poly in targets)
            {
                string name = poly.GetState_Name() ?? string.Empty;
                if (name.Length > 0) matched.Add(name);
                matched.Add(BoardObjects.IdOf(poly));
            }

            List<string> missing = filter.Where(n => !matched.Contains(n)).ToList();
            if (missing.Count > 0)
            {
                throw OperationException.NotFound("polygon_not_found", "The board has no polygon pour matching: " + string.Join(", ", missing) + ".");
            }
        }

        if (targets.Count == 0)
        {
            warnings.Add("The board has no polygon pours to repour.");
        }
        else if (!dryRun)
        {
            var touchedNets = new Dictionary<string, IPCB_Net>(StringComparer.OrdinalIgnoreCase);
            // IPCB_Polygon.Rebuild() manages its own Altium PCB process transaction; wrapping it
            // in live.Grouped() causes ProcessEnd to throw COM E_UNEXPECTED.
            foreach (IPCB_Polygon poly in targets)
            {
                poly.BeginModify();
                try
                {
                    poly.Rebuild();
                }
                finally
                {
                    poly.EndModify();
                }

                if (poly.GetState_Net() is IPCB_Net net && !string.IsNullOrEmpty(net.GetState_Name()))
                {
                    touchedNets[net.GetState_Name()] = net;
                }
            }

            foreach (IPCB_Net net in touchedNets.Values)
            {
                live.Board.AnalyzeNet(net);
            }

            live.Board.ConnectivelyValidateNets();
            live.Board.ViewManager_FullUpdate();
            client.GetDocumentByPath(live.Path)?.SetModified(true);
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.repour_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", live.Path);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteNumber("repoured_count", targets.Count);
        json.WriteStartArray("polygons");
        foreach (IPCB_Polygon poly in targets)
        {
            string label = poly.GetState_Name() ?? string.Empty;
            json.WriteStringValue(label.Length > 0 ? label : BoardObjects.IdOf(poly));
        }

        json.WriteEndArray();
        json.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            json.WriteStringValue(w);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }
}
