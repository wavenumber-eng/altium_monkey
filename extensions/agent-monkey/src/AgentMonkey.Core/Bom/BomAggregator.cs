using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core.Bom;

/// <summary>
/// Pure, host-free BOM aggregator and report builder used by <c>get_bom</c>.
/// Groups compiled schematic parts (with optional ActiveBOM supplier part choices),
/// handles assembly variant states (FITTED / NOT_FITTED / ALTERNATE), and counts
/// missing MPN lines.
/// </summary>
public static class BomAggregator
{
    public sealed record PartChoiceRow(
        int Rank,
        string Manufacturer,
        string Mpn,
        string Supplier,
        string SupplierPartNo,
        double? UnitPrice,
        string? Currency,
        int? AvailableQuantity,
        string? LifecycleStatus);

    public sealed record RawPart(
        string Designator,
        string Comment,
        string Description,
        string Footprint,
        string LibReference,
        string? Manufacturer,
        string? Mpn,
        string? Supplier,
        string? SupplierPartNo,
        bool Fitted,
        string VariantState,
        IReadOnlyDictionary<string, string>? Parameters,
        IReadOnlyList<PartChoiceRow>? PartChoices,
        string? DocumentPath = null,
        string? ObjectId = null);

    public sealed record BomLine(
        int LineNumber,
        int Quantity,
        IReadOnlyList<string> Designators,
        string Comment,
        string Description,
        string Footprint,
        string LibReference,
        string? Manufacturer,
        string? Mpn,
        string? Supplier,
        string? SupplierPartNo,
        bool Fitted,
        string VariantState,
        IReadOnlyDictionary<string, string>? Parameters,
        IReadOnlyList<PartChoiceRow>? PartChoices);

    public sealed record AggregatedBom(
        int TotalFittedParts,
        int NotFittedParts,
        int MissingMpnLines,
        IReadOnlyList<BomLine> Items);

    public static AggregatedBom Build(
        IReadOnlyList<RawPart> rawParts,
        bool grouped = true,
        bool includeNotFitted = false)
    {
        int totalFitted = rawParts.Count(p => p.Fitted);
        int notFitted = rawParts.Count(p => !p.Fitted);

        List<RawPart> eligible = rawParts
            .Where(p => includeNotFitted || p.Fitted)
            .OrderBy(p => NaturalKeyPrefix(p.Designator), StringComparer.OrdinalIgnoreCase)
            .ThenBy(p => NaturalKeyNumber(p.Designator))
            .ThenBy(p => p.Designator, StringComparer.OrdinalIgnoreCase)
            .ToList();

        var lines = new List<BomLine>();
        if (!grouped)
        {
            int lineNum = 1;
            foreach (RawPart p in eligible)
            {
                lines.Add(new BomLine(
                    lineNum++,
                    p.Fitted ? 1 : 0,
                    new[] { p.Designator },
                    p.Comment,
                    p.Description,
                    p.Footprint,
                    p.LibReference,
                    NonEmpty(p.Manufacturer),
                    NonEmpty(p.Mpn),
                    NonEmpty(p.Supplier),
                    NonEmpty(p.SupplierPartNo),
                    p.Fitted,
                    p.VariantState,
                    p.Parameters is { Count: > 0 } ? p.Parameters : null,
                    p.PartChoices is { Count: > 0 } ? p.PartChoices : null));
            }
        }
        else
        {
            var groups = eligible.GroupBy(GroupKey, StringComparer.OrdinalIgnoreCase);
            int lineNum = 1;
            foreach (IGrouping<string, RawPart> grp in groups)
            {
                RawPart first = grp.First();
                List<string> designators = grp
                    .Select(p => p.Designator)
                    .Distinct(StringComparer.OrdinalIgnoreCase)
                    .ToList();

                // Merge best supplier choices from any member carrying them.
                IReadOnlyList<PartChoiceRow>? choices = grp
                    .Select(p => p.PartChoices)
                    .FirstOrDefault(c => c is { Count: > 0 });

                lines.Add(new BomLine(
                    lineNum++,
                    first.Fitted ? designators.Count : 0,
                    designators,
                    first.Comment,
                    first.Description,
                    first.Footprint,
                    first.LibReference,
                    NonEmpty(first.Manufacturer),
                    NonEmpty(first.Mpn),
                    NonEmpty(first.Supplier),
                    NonEmpty(first.SupplierPartNo),
                    first.Fitted,
                    first.VariantState,
                    first.Parameters is { Count: > 0 } ? first.Parameters : null,
                    choices));
            }
        }

        int missingMpn = lines.Count(l => l.Fitted && string.IsNullOrWhiteSpace(l.Mpn));
        return new AggregatedBom(totalFitted, notFitted, missingMpn, lines);
    }

    public static string? ExtractFirstParameter(IReadOnlyDictionary<string, string> parameters, params string[] candidateNames)
    {
        foreach (string name in candidateNames)
        {
            foreach (KeyValuePair<string, string> kv in parameters)
            {
                if (string.Equals(kv.Key, name, StringComparison.OrdinalIgnoreCase) && !string.IsNullOrWhiteSpace(kv.Value))
                {
                    return kv.Value.Trim();
                }
            }
        }

        return null;
    }

    public static string BuildReportPayloadJson(
        string projectPath,
        string variant,
        string bomEngine,
        AggregatedBom bom)
    {
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms))
        {
            w.WriteStartObject();
            w.WriteString("template", "design_review");
            w.WriteString("title", "Bill of Materials — " + Path.GetFileName(projectPath));
            w.WriteString("subtitle", "Engine: " + bomEngine + (string.IsNullOrWhiteSpace(variant) ? " · Base Design" : " · Variant: " + variant));
            w.WriteString("summary", bom.Items.Count + " BOM line(s), " + bom.TotalFittedParts + " fitted part(s), " + bom.NotFittedParts + " not-fitted part(s), " + bom.MissingMpnLines + " fitted line(s) missing MPN.");

            w.WriteStartArray("kpis");
            WriteKpi(w, "BOM Lines", bom.Items.Count.ToString(CultureInfo.InvariantCulture), "info");
            WriteKpi(w, "Fitted Parts", bom.TotalFittedParts.ToString(CultureInfo.InvariantCulture), "ok");
            WriteKpi(w, "Not Fitted (DNP)", bom.NotFittedParts.ToString(CultureInfo.InvariantCulture), bom.NotFittedParts > 0 ? "warn" : "neutral");
            WriteKpi(w, "Missing MPN Lines", bom.MissingMpnLines.ToString(CultureInfo.InvariantCulture), bom.MissingMpnLines == 0 ? "ok" : "warn");
            w.WriteEndArray();

            w.WriteStartArray("findings");
            int idx = 1;
            foreach (BomLine item in bom.Items.Where(i => i.Fitted && string.IsNullOrWhiteSpace(i.Mpn)))
            {
                w.WriteStartObject();
                w.WriteString("id", "BOM-" + idx++);
                w.WriteString("severity", "warning");
                w.WriteString("category", "missing_mpn");
                w.WriteString("title", "Line " + item.LineNumber + " missing MPN (" + item.Comment + ")");
                w.WriteString("notes", "Designators: " + string.Join(", ", item.Designators.Take(8)) + (item.Designators.Count > 8 ? "…" : string.Empty) + " · Footprint: " + item.Footprint);
                w.WriteEndObject();
            }

            w.WriteEndArray();

            w.WriteStartArray("sections");
            w.WriteStartObject();
            w.WriteString("heading", "Consolidated Bill of Materials");
            w.WriteStartArray("columns");
            foreach (string col in new[] { "Line", "Qty", "Designators", "Comment", "Footprint", "Manufacturer", "MPN", "Supplier / Price", "State" })
            {
                w.WriteStringValue(col);
            }

            w.WriteEndArray();
            w.WriteStartArray("rows");
            foreach (BomLine item in bom.Items)
            {
                string supplierSummary = string.Empty;
                if (item.PartChoices is { Count: > 0 } choices)
                {
                    PartChoiceRow top = choices[0];
                    string price = top.UnitPrice.HasValue ? " " + top.UnitPrice.Value.ToString("0.####", CultureInfo.InvariantCulture) + " " + (top.Currency ?? "USD") : string.Empty;
                    string stock = top.AvailableQuantity.HasValue ? " (stk " + top.AvailableQuantity.Value.ToString(CultureInfo.InvariantCulture) + ")" : string.Empty;
                    supplierSummary = (top.Supplier + " " + top.SupplierPartNo + price + stock).Trim();
                }
                else if (!string.IsNullOrWhiteSpace(item.Supplier) || !string.IsNullOrWhiteSpace(item.SupplierPartNo))
                {
                    supplierSummary = ((item.Supplier ?? string.Empty) + " " + (item.SupplierPartNo ?? string.Empty)).Trim();
                }

                w.WriteStartArray();
                w.WriteStringValue(item.LineNumber.ToString(CultureInfo.InvariantCulture));
                w.WriteStringValue(item.Quantity.ToString(CultureInfo.InvariantCulture));
                w.WriteStringValue(string.Join(", ", item.Designators));
                w.WriteStringValue(item.Comment);
                w.WriteStringValue(item.Footprint);
                w.WriteStringValue(item.Manufacturer ?? string.Empty);
                w.WriteStringValue(item.Mpn ?? string.Empty);
                w.WriteStringValue(supplierSummary);
                w.WriteStringValue(item.VariantState);
                w.WriteEndArray();
            }

            w.WriteEndArray();
            w.WriteEndObject();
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

    private static string GroupKey(RawPart p) =>
        string.Join("\u001F",
            p.Fitted ? "F" : "D",
            (p.VariantState ?? string.Empty).Trim(),
            (p.Comment ?? string.Empty).Trim(),
            (p.Footprint ?? string.Empty).Trim(),
            (p.LibReference ?? string.Empty).Trim(),
            (p.Mpn ?? string.Empty).Trim(),
            (p.Manufacturer ?? string.Empty).Trim());

    private static string? NonEmpty(string? s) => string.IsNullOrWhiteSpace(s) ? null : s!.Trim();

    private static string NaturalKeyPrefix(string designator)
    {
        if (string.IsNullOrEmpty(designator)) return string.Empty;
        int i = 0;
        while (i < designator.Length && !char.IsDigit(designator[i])) i++;
        return designator.Substring(0, i);
    }

    private static int NaturalKeyNumber(string designator)
    {
        if (string.IsNullOrEmpty(designator)) return int.MaxValue;
        int i = 0;
        while (i < designator.Length && !char.IsDigit(designator[i])) i++;
        int start = i;
        while (i < designator.Length && char.IsDigit(designator[i])) i++;
        return i > start && int.TryParse(designator.Substring(start, i - start), NumberStyles.Integer, CultureInfo.InvariantCulture, out int n)
            ? n
            : int.MaxValue;
    }
}
