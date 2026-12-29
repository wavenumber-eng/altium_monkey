using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core.Verification;

/// <summary>
/// Pure, host-free Schematic-to-PCB ECO comparator used by <c>compare_sch_pcb</c>.
/// Compares compiled schematic snapshots against live PCB component/pad/net snapshots
/// without invoking Altium's modal ECO dialog.
/// </summary>
public static class SchPcbDiffEngine
{
    public sealed record SchComponentSnapshot(
        string Designator,
        string Footprint,
        string Comment,
        string UniqueId,
        string DocumentPath,
        bool Fitted = true,
        bool HasPcbPresence = true);

    public sealed record PcbComponentSnapshot(
        string Designator,
        string Footprint,
        string Comment,
        string SourceUniqueId,
        string ObjectId);

    public sealed record SchPinNetBinding(string Designator, string PinNumber, string NetName);

    public sealed record PcbPadNetBinding(string Designator, string PadName, string NetName, string PadObjectId);

    public sealed record ComponentDiff(
        string Kind,
        string Designator,
        string? SchematicValue,
        string? PcbValue,
        string? SchematicDocument,
        string? PcbObjectId,
        string Details);

    public sealed record PinNetDiff(
        string Designator,
        string Pin,
        string SchematicNet,
        string PcbNet,
        string? PcbPadId);

    public sealed record UnlinkedComponent(
        string Designator,
        string SchematicUniqueId,
        string PcbObjectId,
        string? SchematicDocument,
        string Details);

    public sealed record DiffResult(
        bool IsInSync,
        int SchematicComponentCount,
        int PcbComponentCount,
        int SchematicNetCount,
        int PcbNetCount,
        IReadOnlyList<ComponentDiff> ComponentDiffs,
        IReadOnlyList<string> MissingNetsOnPcb,
        IReadOnlyList<string> ExtraNetsOnPcb,
        IReadOnlyList<PinNetDiff> PinNetDiffs,
        IReadOnlyList<UnlinkedComponent> UnlinkedOnPcb);

    public static DiffResult Compare(
        IReadOnlyList<SchComponentSnapshot> schematicComponents,
        IReadOnlyList<PcbComponentSnapshot> pcbComponents,
        IReadOnlyList<string> schematicNets,
        IReadOnlyList<string> pcbNets,
        IReadOnlyList<SchPinNetBinding> schematicPins,
        IReadOnlyList<PcbPadNetBinding> pcbPads,
        bool checkPins = true,
        bool checkComments = true)
    {
        var schActive = schematicComponents
            .Where(c => !string.IsNullOrWhiteSpace(c.Designator) && c.HasPcbPresence)
            .GroupBy(c => c.Designator.Trim(), StringComparer.OrdinalIgnoreCase)
            .ToDictionary(g => g.Key, g => g.First(), StringComparer.OrdinalIgnoreCase);

        var pcbMap = pcbComponents
            .Where(c => !string.IsNullOrWhiteSpace(c.Designator))
            .GroupBy(c => c.Designator.Trim(), StringComparer.OrdinalIgnoreCase)
            .ToDictionary(g => g.Key, g => g.First(), StringComparer.OrdinalIgnoreCase);

        var componentDiffs = new List<ComponentDiff>();
        var unlinkedOnPcb = new List<UnlinkedComponent>();

        foreach (SchComponentSnapshot sch in schActive.Values.OrderBy(c => c.Designator, StringComparer.OrdinalIgnoreCase))
        {
            if (!pcbMap.TryGetValue(sch.Designator.Trim(), out PcbComponentSnapshot? pcb))
            {
                componentDiffs.Add(new ComponentDiff(
                    "missing_on_pcb",
                    sch.Designator,
                    sch.Footprint,
                    null,
                    sch.DocumentPath,
                    null,
                    "Component is present in compiled schematic (footprint " + QuoteOrNone(sch.Footprint) + ") but missing on PCB."));
                continue;
            }

            if (!string.Equals(Norm(sch.Footprint), Norm(pcb.Footprint), StringComparison.OrdinalIgnoreCase))
            {
                componentDiffs.Add(new ComponentDiff(
                    "footprint_mismatch",
                    sch.Designator,
                    sch.Footprint,
                    pcb.Footprint,
                    sch.DocumentPath,
                    pcb.ObjectId,
                    "Footprint differs: schematic=" + QuoteOrNone(sch.Footprint) + ", PCB=" + QuoteOrNone(pcb.Footprint) + "."));
            }

            if (checkComments && !string.Equals(Norm(sch.Comment), Norm(pcb.Comment), StringComparison.OrdinalIgnoreCase))
            {
                componentDiffs.Add(new ComponentDiff(
                    "comment_mismatch",
                    sch.Designator,
                    sch.Comment,
                    pcb.Comment,
                    sch.DocumentPath,
                    pcb.ObjectId,
                    "Comment differs: schematic=" + QuoteOrNone(sch.Comment) + ", PCB=" + QuoteOrNone(pcb.Comment) + "."));
            }

            if (!string.IsNullOrWhiteSpace(sch.UniqueId))
            {
                if (string.IsNullOrWhiteSpace(pcb.SourceUniqueId))
                {
                    unlinkedOnPcb.Add(new UnlinkedComponent(
                        sch.Designator,
                        sch.UniqueId.Trim(),
                        pcb.ObjectId,
                        sch.DocumentPath,
                        "PCB component matches schematic designator " + sch.Designator + " (UniqueID " + sch.UniqueId.Trim() + ") but has a blank SourceUniqueId; run link_components before ECO."));
                }
                else if (!string.Equals(sch.UniqueId.Trim(), pcb.SourceUniqueId.Trim(), StringComparison.OrdinalIgnoreCase))
                {
                    componentDiffs.Add(new ComponentDiff(
                        "unique_id_mismatch",
                        sch.Designator,
                        sch.UniqueId,
                        pcb.SourceUniqueId,
                        sch.DocumentPath,
                        pcb.ObjectId,
                        "ECO UniqueID link differs (schematic=" + sch.UniqueId + ", PCB=" + pcb.SourceUniqueId + "); run Component Links before ECO."));
                }
            }
        }

        foreach (PcbComponentSnapshot pcb in pcbMap.Values.OrderBy(c => c.Designator, StringComparer.OrdinalIgnoreCase))
        {
            if (!schActive.ContainsKey(pcb.Designator.Trim()))
            {
                componentDiffs.Add(new ComponentDiff(
                    "extra_on_pcb",
                    pcb.Designator,
                    null,
                    pcb.Footprint,
                    null,
                    pcb.ObjectId,
                    "Component exists on PCB (footprint " + QuoteOrNone(pcb.Footprint) + ") but is absent from compiled schematic."));
            }
        }

        var schNetSet = new HashSet<string>(
            schematicNets.Select(NormNet).Where(n => n.Length > 0),
            StringComparer.OrdinalIgnoreCase);
        var pcbNetSet = new HashSet<string>(
            pcbNets.Select(NormNet).Where(n => n.Length > 0),
            StringComparer.OrdinalIgnoreCase);

        List<string> missingNets = schNetSet
            .Where(n => !pcbNetSet.Contains(n))
            .OrderBy(n => n, StringComparer.OrdinalIgnoreCase)
            .ToList();
        List<string> extraNets = pcbNetSet
            .Where(n => !schNetSet.Contains(n))
            .OrderBy(n => n, StringComparer.OrdinalIgnoreCase)
            .ToList();

        var pinNetDiffs = new List<PinNetDiff>();
        if (checkPins)
        {
            var pcbPadLookup = new Dictionary<string, PcbPadNetBinding>(StringComparer.OrdinalIgnoreCase);
            foreach (PcbPadNetBinding pad in pcbPads)
            {
                if (string.IsNullOrWhiteSpace(pad.Designator) || string.IsNullOrWhiteSpace(pad.PadName))
                {
                    continue;
                }

                string key = PinKey(pad.Designator, pad.PadName);
                if (!pcbPadLookup.ContainsKey(key))
                {
                    pcbPadLookup[key] = pad;
                }
            }

            var seenPinKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (SchPinNetBinding sp in schematicPins
                .OrderBy(p => p.Designator, StringComparer.OrdinalIgnoreCase)
                .ThenBy(p => p.PinNumber, StringComparer.OrdinalIgnoreCase))
            {
                if (string.IsNullOrWhiteSpace(sp.Designator) || string.IsNullOrWhiteSpace(sp.PinNumber))
                {
                    continue;
                }

                if (!pcbMap.ContainsKey(sp.Designator.Trim()))
                {
                    continue;
                }

                string key = PinKey(sp.Designator, sp.PinNumber);
                if (!seenPinKeys.Add(key))
                {
                    continue;
                }

                string schNet = NormNet(sp.NetName);
                if (pcbPadLookup.TryGetValue(key, out PcbPadNetBinding? pad))
                {
                    string pcbNet = NormNet(pad.NetName);
                    if (!string.Equals(schNet, pcbNet, StringComparison.OrdinalIgnoreCase))
                    {
                        pinNetDiffs.Add(new PinNetDiff(
                            sp.Designator.Trim(),
                            sp.PinNumber.Trim(),
                            schNet,
                            pcbNet,
                            pad.PadObjectId));
                    }
                }
            }
        }

        bool inSync = componentDiffs.Count == 0 &&
                      unlinkedOnPcb.Count == 0 &&
                      missingNets.Count == 0 &&
                      extraNets.Count == 0 &&
                      pinNetDiffs.Count == 0;
        return new DiffResult(
            inSync,
            schActive.Count,
            pcbMap.Count,
            schNetSet.Count,
            pcbNetSet.Count,
            componentDiffs,
            missingNets,
            extraNets,
            pinNetDiffs,
            unlinkedOnPcb);
    }

    public static string BuildReportPayloadJson(
        string projectPath,
        string pcbPath,
        string variant,
        DiffResult diff)
    {
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms))
        {
            w.WriteStartObject();
            w.WriteString("template", "design_review");
            w.WriteString("title", "Schematic ↔ PCB ECO Diff — " + Path.GetFileName(projectPath));
            w.WriteString("subtitle", "PCB: " + Path.GetFileName(pcbPath) + (string.IsNullOrWhiteSpace(variant) ? string.Empty : " · Variant: " + variant));
            w.WriteString("summary", diff.IsInSync
                ? "Compiled schematic and live PCB are synchronized across components, footprints, ECO links, nets, and pins."
                : "Detected " + diff.ComponentDiffs.Count + " component diff(s), " + diff.UnlinkedOnPcb.Count + " unlinked PCB component(s), " + (diff.MissingNetsOnPcb.Count + diff.ExtraNetsOnPcb.Count) + " net diff(s), and " + diff.PinNetDiffs.Count + " pin-to-net mismatch(es).");

            w.WriteStartArray("kpis");
            WriteKpi(w, "Sync Status", diff.IsInSync ? "IN SYNC" : "OUT OF SYNC", diff.IsInSync ? "ok" : "error");
            WriteKpi(w, "SCH / PCB Parts", diff.SchematicComponentCount.ToString(CultureInfo.InvariantCulture) + " / " + diff.PcbComponentCount.ToString(CultureInfo.InvariantCulture), (diff.ComponentDiffs.Count == 0 && diff.UnlinkedOnPcb.Count == 0) ? "ok" : "warn");
            WriteKpi(w, "Unlinked PCB Parts", diff.UnlinkedOnPcb.Count.ToString(CultureInfo.InvariantCulture), diff.UnlinkedOnPcb.Count == 0 ? "ok" : "warn");
            WriteKpi(w, "SCH / PCB Nets", diff.SchematicNetCount.ToString(CultureInfo.InvariantCulture) + " / " + diff.PcbNetCount.ToString(CultureInfo.InvariantCulture), (diff.MissingNetsOnPcb.Count + diff.ExtraNetsOnPcb.Count) == 0 ? "ok" : "warn");
            WriteKpi(w, "Pin-Net Mismatches", diff.PinNetDiffs.Count.ToString(CultureInfo.InvariantCulture), diff.PinNetDiffs.Count == 0 ? "ok" : "error");
            w.WriteEndArray();

            w.WriteStartArray("findings");
            int idx = 1;
            foreach (ComponentDiff d in diff.ComponentDiffs)
            {
                string severity = d.Kind is "missing_on_pcb" or "footprint_mismatch" or "unique_id_mismatch" ? "error" : "warning";
                w.WriteStartObject();
                w.WriteString("id", "ECO-" + idx++);
                w.WriteString("severity", severity);
                w.WriteString("category", d.Kind);
                w.WriteString("title", d.Designator + " — " + d.Kind.Replace('_', ' '));
                w.WriteString("notes", d.Details);
                if (!string.IsNullOrWhiteSpace(d.PcbObjectId))
                {
                    w.WriteString("document_path", pcbPath);
                    w.WriteStartArray("object_ids");
                    w.WriteStringValue(d.PcbObjectId);
                    w.WriteEndArray();
                }
                else if (!string.IsNullOrWhiteSpace(d.SchematicDocument))
                {
                    w.WriteString("document_path", d.SchematicDocument);
                }

                w.WriteEndObject();
            }

            foreach (UnlinkedComponent u in diff.UnlinkedOnPcb)
            {
                w.WriteStartObject();
                w.WriteString("id", "ECO-" + idx++);
                w.WriteString("severity", "warning");
                w.WriteString("category", "unlinked_on_pcb");
                w.WriteString("title", u.Designator + " — unlinked on PCB");
                w.WriteString("notes", u.Details);
                if (!string.IsNullOrWhiteSpace(u.PcbObjectId))
                {
                    w.WriteString("document_path", pcbPath);
                    w.WriteStartArray("object_ids");
                    w.WriteStringValue(u.PcbObjectId);
                    w.WriteEndArray();
                }
                else if (!string.IsNullOrWhiteSpace(u.SchematicDocument))
                {
                    w.WriteString("document_path", u.SchematicDocument);
                }

                w.WriteEndObject();
            }

            foreach (string net in diff.MissingNetsOnPcb)
            {
                w.WriteStartObject();
                w.WriteString("id", "ECO-" + idx++);
                w.WriteString("severity", "error");
                w.WriteString("category", "missing_net_on_pcb");
                w.WriteString("title", "Missing net on PCB: " + net);
                w.WriteString("notes", "Net exists in compiled schematic but is missing from the PCB.");
                w.WriteString("net_name", net);
                w.WriteEndObject();
            }

            foreach (string net in diff.ExtraNetsOnPcb)
            {
                w.WriteStartObject();
                w.WriteString("id", "ECO-" + idx++);
                w.WriteString("severity", "warning");
                w.WriteString("category", "extra_net_on_pcb");
                w.WriteString("title", "Extra net on PCB: " + net);
                w.WriteString("notes", "Net exists on the PCB but is absent from the compiled schematic.");
                w.WriteString("net_name", net);
                w.WriteEndObject();
            }

            foreach (PinNetDiff p in diff.PinNetDiffs)
            {
                w.WriteStartObject();
                w.WriteString("id", "ECO-" + idx++);
                w.WriteString("severity", "error");
                w.WriteString("category", "pin_net_mismatch");
                w.WriteString("title", p.Designator + "." + p.Pin + " net mismatch");
                w.WriteString("notes", "Schematic net " + QuoteOrNone(p.SchematicNet) + " != PCB pad net " + QuoteOrNone(p.PcbNet) + ".");
                if (!string.IsNullOrWhiteSpace(p.PcbPadId))
                {
                    w.WriteString("document_path", pcbPath);
                    w.WriteStartArray("object_ids");
                    w.WriteStringValue(p.PcbPadId);
                    w.WriteEndArray();
                }

                w.WriteEndObject();
            }

            w.WriteEndArray();
            w.WriteEndObject();
        }

        return Encoding.UTF8.GetString(ms.ToArray());
    }

    private static void WriteKpi(Utf8JsonWriter w, string label, string value, string tone)
    {
        w.WriteStartObject();
        w.WriteString("label", label);
        w.WriteString("value", value);
        w.WriteString("tone", tone);
        w.WriteEndObject();
    }

    private static string PinKey(string designator, string pin) =>
        designator.Trim().ToUpperInvariant() + "\u001F" + pin.Trim().ToUpperInvariant();

    private static string Norm(string? s) => (s ?? string.Empty).Trim();

    private static string NormNet(string? s)
    {
        string trimmed = (s ?? string.Empty).Trim();
        if (trimmed.Length == 0 ||
            string.Equals(trimmed, "No Net", StringComparison.OrdinalIgnoreCase) ||
            string.Equals(trimmed, "(No Net)", StringComparison.OrdinalIgnoreCase))
        {
            return string.Empty;
        }

        return trimmed;
    }

    private static string QuoteOrNone(string? s) =>
        string.IsNullOrWhiteSpace(s) ? "(none)" : "\"" + s!.Trim() + "\"";
}
