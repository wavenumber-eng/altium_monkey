using System;
using System.Collections.Generic;
using System.Linq;

namespace AgentMonkey.Core.DesignObjects;

/// <summary>
/// Pure host-free helpers for schematic symbol and sheet authoring:
/// designator template normalization, body-before-pins draw order, and
/// canonical enum token conversions.
/// </summary>
public static class SchematicHelpers
{
    private static readonly HashSet<string> BodyGraphicKinds = new HashSet<string>(StringComparer.Ordinal)
    {
        "rectangle", "rounded_rectangle", "polygon", "ellipse", "arc", "polyline", "line", "text",
    };

    private static readonly Dictionary<string, string> ComponentKinds = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
    {
        ["eComponentKind_Standard"] = "STANDARD",
        ["Standard"] = "STANDARD",
        ["eComponentKind_Mechanical"] = "MECHANICAL",
        ["Mechanical"] = "MECHANICAL",
        ["eComponentKind_Graphical"] = "GRAPHICAL",
        ["Graphical"] = "GRAPHICAL",
        ["eComponentKind_NetTie_BOM"] = "NET_TIE_BOM",
        ["NetTie_BOM"] = "NET_TIE_BOM",
        ["NET_TIE_BOM"] = "NET_TIE_BOM",
        ["eComponentKind_NetTie_NoBOM"] = "NET_TIE_NO_BOM",
        ["NetTie_NoBOM"] = "NET_TIE_NO_BOM",
        ["NET_TIE_NO_BOM"] = "NET_TIE_NO_BOM",
        ["eComponentKind_Standard_NoBOM"] = "STANDARD_NO_BOM",
        ["Standard_NoBOM"] = "STANDARD_NO_BOM",
        ["STANDARD_NO_BOM"] = "STANDARD_NO_BOM",
        ["eComponentKind_Jumper"] = "JUMPER",
        ["Jumper"] = "JUMPER",
    };

    private static readonly Dictionary<string, string> LineSizes = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
    {
        ["eZeroSize"] = "SMALLEST",
        ["ZeroSize"] = "SMALLEST",
        ["SMALLEST"] = "SMALLEST",
        ["eSmall"] = "SMALL",
        ["Small"] = "SMALL",
        ["eMedium"] = "MEDIUM",
        ["Medium"] = "MEDIUM",
        ["eLarge"] = "LARGE",
        ["Large"] = "LARGE",
    };

    private static readonly Dictionary<string, string> Justifications = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
    {
        ["eJustify_BottomLeft"] = "BOTTOM_LEFT",
        ["BottomLeft"] = "BOTTOM_LEFT",
        ["BOTTOM_LEFT"] = "BOTTOM_LEFT",
        ["eJustify_BottomCenter"] = "BOTTOM_CENTER",
        ["BottomCenter"] = "BOTTOM_CENTER",
        ["BOTTOM_CENTER"] = "BOTTOM_CENTER",
        ["eJustify_BottomRight"] = "BOTTOM_RIGHT",
        ["BottomRight"] = "BOTTOM_RIGHT",
        ["BOTTOM_RIGHT"] = "BOTTOM_RIGHT",
        ["eJustify_CenterLeft"] = "CENTER_LEFT",
        ["CenterLeft"] = "CENTER_LEFT",
        ["CENTER_LEFT"] = "CENTER_LEFT",
        ["eJustify_Center"] = "CENTER",
        ["Center"] = "CENTER",
        ["eJustify_CenterRight"] = "CENTER_RIGHT",
        ["CenterRight"] = "CENTER_RIGHT",
        ["CENTER_RIGHT"] = "CENTER_RIGHT",
        ["eJustify_TopLeft"] = "TOP_LEFT",
        ["TopLeft"] = "TOP_LEFT",
        ["TOP_LEFT"] = "TOP_LEFT",
        ["eJustify_TopCenter"] = "TOP_CENTER",
        ["TopCenter"] = "TOP_CENTER",
        ["TOP_CENTER"] = "TOP_CENTER",
        ["eJustify_TopRight"] = "TOP_RIGHT",
        ["TopRight"] = "TOP_RIGHT",
        ["TOP_RIGHT"] = "TOP_RIGHT",
    };

    /// <summary>
    /// Normalizes a symbol default designator to an Altium template ending in '?'
    /// (for example "R" or "R1" -> "R?", "SW?" -> "SW?", empty -> "U?").
    /// </summary>
    public static string NormalizeDesignatorTemplate(string? raw)
    {
        string trimmed = (raw ?? string.Empty).Trim();
        if (trimmed.Length == 0)
        {
            return "U?";
        }

        int end = trimmed.Length;
        while (end > 0 && (trimmed[end - 1] == '?' || char.IsDigit(trimmed[end - 1])))
        {
            end--;
        }

        string prefix = trimmed.Substring(0, end).Trim();
        if (prefix.Length == 0)
        {
            return "U?";
        }

        return prefix + "?";
    }

    /// <summary>True when <paramref name="kind"/> is a schematic symbol body graphic.</summary>
    public static bool IsBodyGraphic(string kind) => BodyGraphicKinds.Contains(kind);

    /// <summary>
    /// Creation priority so containers come first, body graphics are always drawn
    /// before pins, and parameters / footprint links follow pins (allowing pin parameters).
    /// </summary>
    public static int SymbolDrawPriority(string kind) => kind switch
    {
        "symbol" or "component" => 0,
        _ when BodyGraphicKinds.Contains(kind) => 1,
        "pin" => 2,
        _ => 3,
    };

    /// <summary>
    /// Returns indices into <paramref name="items"/> ordered stably by <see cref="SymbolDrawPriority"/>
    /// so body graphics always precede pins while preserving caller order within each tier.
    /// </summary>
    public static List<int> OrderIndicesForSymbolCreation<T>(IReadOnlyList<T> items, Func<T, string> getKind) =>
        Enumerable.Range(0, items.Count)
            .OrderBy(index => SymbolDrawPriority(getKind(items[index])))
            .ThenBy(index => index)
            .ToList();

    /// <summary>Normalizes a rotation in degrees to 0, 90, 180 or 270; returns false if not a 90-degree multiple.</summary>
    public static bool TryQuarterTurn(double degrees, out int normalizedDegrees)
    {
        normalizedDegrees = 0;
        if (!double.IsFinite(degrees))
        {
            return false;
        }

        double rounded = Math.Round(degrees);
        if (Math.Abs(degrees - rounded) > 1e-6)
        {
            return false;
        }

        int angle = ((int)rounded % 360 + 360) % 360;
        if (angle is not (0 or 90 or 180 or 270))
        {
            return false;
        }

        normalizedDegrees = angle;
        return true;
    }

    /// <summary>Canonical ComponentKind token (STANDARD, MECHANICAL, GRAPHICAL, NET_TIE_BOM, NET_TIE_NO_BOM, STANDARD_NO_BOM, JUMPER).</summary>
    public static string CanonicalComponentKind(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return "STANDARD";
        }

        string trimmed = raw.Trim();
        return ComponentKinds.TryGetValue(trimmed, out string? mapped) ? mapped : trimmed.ToUpperInvariant();
    }

    public static bool IsValidComponentKind(string? raw) =>
        !string.IsNullOrWhiteSpace(raw) && ComponentKinds.ContainsKey(raw.Trim());

    /// <summary>Canonical schematic line-width preset (SMALLEST, SMALL, MEDIUM, LARGE).</summary>
    public static string CanonicalLineWidthSize(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return "SMALL";
        }

        string trimmed = raw.Trim();
        return LineSizes.TryGetValue(trimmed, out string? mapped) ? mapped : "SMALL";
    }

    public static bool IsValidLineWidthSize(string? raw) =>
        !string.IsNullOrWhiteSpace(raw) && LineSizes.ContainsKey(raw.Trim());

    /// <summary>Canonical schematic text justification token (BOTTOM_LEFT .. TOP_RIGHT).</summary>
    public static string CanonicalJustification(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return "BOTTOM_LEFT";
        }

        string trimmed = raw.Trim();
        return Justifications.TryGetValue(trimmed, out string? mapped) ? mapped : "BOTTOM_LEFT";
    }

    public static bool IsValidJustification(string? raw) =>
        !string.IsNullOrWhiteSpace(raw) && Justifications.ContainsKey(raw.Trim());

    /// <summary>Canonical IEEE pin symbol token (NONE, DOT, CLOCK, ACTIVE_LOW_INPUT, ACTIVE_LOW_OUTPUT, etc.).</summary>
    public static string CanonicalIeeeSymbol(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return "NONE";
        }

        string trimmed = raw.Trim();
        string stripped = AltiumNames.EnumText(trimmed);
        if (string.Equals(stripped, "NoSymbol", StringComparison.OrdinalIgnoreCase) ||
            string.Equals(stripped, "NONE", StringComparison.OrdinalIgnoreCase))
        {
            return "NONE";
        }

        string words = AltiumNames.Words(stripped);
        return string.Join("_", words.Split(new[] { ' ', '_' }, StringSplitOptions.RemoveEmptyEntries)).ToUpperInvariant();
    }

    public static string CanonicalPortIo(string? raw)
    {
        string normalized = (raw ?? string.Empty).Trim().ToUpperInvariant();
        if (normalized.StartsWith("EPORT", StringComparison.Ordinal))
        {
            normalized = normalized.Substring(5);
        }

        return normalized switch
        {
            "INPUT" => "INPUT",
            "OUTPUT" => "OUTPUT",
            "BIDIRECTIONAL" or "IO" => "BIDIRECTIONAL",
            _ => "UNSPECIFIED",
        };
    }

    public static string CanonicalEntrySide(string? raw)
    {
        string normalized = (raw ?? string.Empty).Trim().ToUpperInvariant();
        if (normalized.StartsWith("E", StringComparison.Ordinal) && normalized.EndsWith("SIDE", StringComparison.Ordinal))
        {
            normalized = normalized.Substring(1, normalized.Length - 5);
        }

        return normalized switch
        {
            "RIGHT" => "RIGHT",
            "TOP" => "TOP",
            "BOTTOM" => "BOTTOM",
            _ => "LEFT",
        };
    }

    public static string CanonicalPowerStyle(string? raw)
    {
        string normalized = (raw ?? string.Empty).Trim().ToUpperInvariant().Replace("-", "_").Replace(" ", "_");
        if (normalized.StartsWith("EGOSTPOWER", StringComparison.Ordinal))
        {
            normalized = "GOST_" + normalized.Substring(10);
        }
        else if (normalized.StartsWith("EPOWER", StringComparison.Ordinal))
        {
            normalized = normalized.Substring(6);
        }

        return normalized switch
        {
            "CIRCLE" => "CIRCLE",
            "ARROW" => "ARROW",
            "WAVE" => "WAVE",
            "BAR" => "BAR",
            "GNDPOWER" or "GND_POWER" or "POWER_GROUND" or "POWER_GND" => "GND_POWER",
            "GNDSIGNAL" or "GND_SIGNAL" or "SIGNAL_GROUND" or "SIGNAL_GND" => "GND_SIGNAL",
            "GNDEARTH" or "GND_EARTH" or "EARTH_GROUND" or "EARTH_GND" or "EARTH" => "GND_EARTH",
            "GOST_ARROW" or "GOST_POWER_ARROW" or "GOSTPOWERARROW" or "GOSTARROW" => "GOST_ARROW",
            "GOST_BAR" or "GOST_POWER_BAR" or "GOSTPOWERBAR" or "GOSTBAR" => "GOST_BAR",
            "GOST_GND_POWER" or "GOST_GNDPOWER" or "GOST_POWER_GROUND" or "GOSTPOWERGNDPOWER" => "GOST_GND_POWER",
            "GOST_GND_EARTH" or "GOST_GNDEARTH" or "GOST_EARTH_GROUND" or "GOSTPOWERGNDEARTH" => "GOST_GND_EARTH",
            _ => "BAR",
        };
    }

    /// <summary>One component candidate for deterministic schematic annotation.</summary>
    public sealed record AnnotationCandidate(string DocumentPath, string Id, string CurrentDesignator, string LibReference, int X, int Y);

    /// <summary>One planned designator change produced by <see cref="PlanDesignatorAnnotations"/>.</summary>
    public sealed record PlannedAnnotation(string DocumentPath, string Id, string OldDesignator, string NewDesignator, string LibReference);

    /// <summary>
    /// Computes deterministic, collision-free sequential designator assignments across
    /// schematic components (sorted top-to-bottom, left-to-right per sheet).
    /// Returns the planned reassignments and any existing duplicate designators found.
    /// </summary>
    public static (List<PlannedAnnotation> Assigned, List<string> Duplicates) PlanDesignatorAnnotations(
        IReadOnlyList<AnnotationCandidate> candidates,
        bool resetExisting)
    {
        var usedByPrefix = new Dictionary<string, HashSet<int>>(StringComparer.OrdinalIgnoreCase);
        var seenDesignators = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        var duplicates = new List<string>();

        if (!resetExisting)
        {
            foreach (AnnotationCandidate c in candidates)
            {
                string current = (c.CurrentDesignator ?? string.Empty).Trim();
                if (current.Length == 0 || current.Contains('?'))
                {
                    continue;
                }

                seenDesignators[current] = seenDesignators.TryGetValue(current, out int cnt) ? cnt + 1 : 1;
                if (TrySplitDesignator(current, out string prefix, out int number))
                {
                    if (!usedByPrefix.TryGetValue(prefix, out HashSet<int>? set))
                    {
                        usedByPrefix[prefix] = set = new HashSet<int>();
                    }

                    set.Add(number);
                }
            }

            duplicates.AddRange(seenDesignators.Where(kv => kv.Value > 1).Select(kv => kv.Key).OrderBy(k => k, StringComparer.OrdinalIgnoreCase));
        }

        var ordered = candidates
            .OrderBy(c => c.DocumentPath, StringComparer.OrdinalIgnoreCase)
            .ThenByDescending(c => c.Y)
            .ThenBy(c => c.X)
            .ThenBy(c => c.Id, StringComparer.Ordinal)
            .ToList();

        var assigned = new List<PlannedAnnotation>();
        foreach (AnnotationCandidate c in ordered)
        {
            string current = (c.CurrentDesignator ?? string.Empty).Trim();
            bool needsNumber = resetExisting || current.Length == 0 || current.Contains('?');
            if (!needsNumber)
            {
                continue;
            }

            string prefix = NormalizeDesignatorTemplate(current).TrimEnd('?');
            if (!usedByPrefix.TryGetValue(prefix, out HashSet<int>? used))
            {
                usedByPrefix[prefix] = used = new HashSet<int>();
            }

            int next = 1;
            while (used.Contains(next))
            {
                next++;
            }

            used.Add(next);
            string newDesignator = prefix + next.ToString(System.Globalization.CultureInfo.InvariantCulture);
            if (!string.Equals(current, newDesignator, StringComparison.Ordinal))
            {
                assigned.Add(new PlannedAnnotation(c.DocumentPath, c.Id, current, newDesignator, c.LibReference));
            }
        }

        return (assigned, duplicates);
    }

    private static bool TrySplitDesignator(string designator, out string prefix, out int number)
    {
        prefix = string.Empty;
        number = 0;
        int i = designator.Length;
        while (i > 0 && char.IsDigit(designator[i - 1]))
        {
            i--;
        }

        if (i == 0 || i == designator.Length)
        {
            return false;
        }

        prefix = designator.Substring(0, i);
        return int.TryParse(designator.Substring(i), System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture, out number);
    }
}
