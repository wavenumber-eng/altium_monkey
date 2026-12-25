using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;

namespace AgentMonkey.Core.DesignObjects;

/// <summary>The length units the object tools speak.</summary>
public enum LengthUnit
{
    Mil,
    Mm,
    Nm,
}

/// <summary>
/// Lengths between Altium's coordinates and the caller's units. Sheets and
/// boards share Altium's unit, a ten-thousandth of a mil (2.54 nm), so every
/// value converts exactly: mils need at most 4 decimals, millimetres 8 and
/// nanometres 2.
/// </summary>
public static class Lengths
{
    public const int CoordsPerMil = 10000;

    public static LengthUnit Parse(string? name) => name switch
    {
        null or "" or "mil" => LengthUnit.Mil,
        "mm" => LengthUnit.Mm,
        "nm" => LengthUnit.Nm,
        _ => throw new ArgumentException("units must be mil, mm or nm."),
    };

    public static string Name(LengthUnit unit) => unit switch
    {
        LengthUnit.Mm => "mm",
        LengthUnit.Nm => "nm",
        _ => "mil",
    };

    /// <summary>A length in Altium's coordinates, exactly, in <paramref name="unit"/>.</summary>
    public static double FromCoord(long coord, LengthUnit unit) => (double)(unit switch
    {
        LengthUnit.Mm => coord * 0.00000254m,
        LengthUnit.Nm => coord * 2.54m,
        _ => coord / (decimal)CoordsPerMil,
    });

    /// <summary>A length in <paramref name="unit"/> as Altium's nearest coordinate, rounded half away from zero.</summary>
    /// <exception cref="OverflowException">The length is not a number or is beyond Altium's 32-bit coordinates.</exception>
    public static int ToCoord(double value, LengthUnit unit)
    {
        if (!double.IsFinite(value))
        {
            throw new OverflowException("A length must be a number.");
        }

        decimal given = (decimal)value;
        decimal coord = Math.Round(unit switch
        {
            LengthUnit.Mm => given / 0.00000254m,
            LengthUnit.Nm => given / 2.54m,
            _ => given * CoordsPerMil,
        }, MidpointRounding.AwayFromZero);
        if (coord < int.MinValue || coord > int.MaxValue)
        {
            throw new OverflowException(value.ToString(CultureInfo.InvariantCulture) + " " + Name(unit) + " is beyond Altium's coordinates.");
        }

        return (int)coord;
    }
}

/// <summary>
/// Board layer tokens, as Altium Monkey names layers: TOP, BOTTOM, MIDn,
/// PLANEn, MECHANICALn, TOPOVERLAY, TOPSOLDER, KEEPOUT, MULTILAYER and the rest.
/// Any spelling is accepted: case, spaces and punctuation are ignored, and
/// Altium's own names (Top Layer, Mid Layer 1, Top Solder Mask, Keep Out Layer)
/// work too.
/// </summary>
public static class LayerTokens
{
    public const int MidLayerCount = 126;
    public const int MechanicalLayerCount = 1024;

    private static readonly Dictionary<string, string> AltiumNames = new Dictionary<string, string>(StringComparer.Ordinal)
    {
        ["TOP"] = "Top Layer",
        ["BOTTOM"] = "Bottom Layer",
        ["TOPOVERLAY"] = "Top Overlay",
        ["BOTTOMOVERLAY"] = "Bottom Overlay",
        ["TOPPASTE"] = "Top Paste",
        ["BOTTOMPASTE"] = "Bottom Paste",
        ["TOPSOLDER"] = "Top Solder Mask",
        ["BOTTOMSOLDER"] = "Bottom Solder Mask",
        ["KEEPOUT"] = "Keep Out Layer",
        ["MULTILAYER"] = "Multi Layer",
        ["DRILLGUIDE"] = "Drill Guide",
        ["DRILLDRAWING"] = "Drill Drawing",
        ["CONNECT"] = "Connect Layer",
    };

    private static readonly Dictionary<string, string> Aliases = new Dictionary<string, string>(StringComparer.Ordinal)
    {
        ["TOPLAYER"] = "TOP",
        ["BOTTOMLAYER"] = "BOTTOM",
        ["BOT"] = "BOTTOM",
        ["BOTLAYER"] = "BOTTOM",
        ["TOPSOLDERMASK"] = "TOPSOLDER",
        ["BOTTOMSOLDERMASK"] = "BOTTOMSOLDER",
        ["KEEPOUTLAYER"] = "KEEPOUT",
        ["MULTI"] = "MULTILAYER",
        ["CONNECTLAYER"] = "CONNECT",
    };

    private static readonly Regex Mid = new Regex("^MID(?:LAYER)?([0-9]+)$", RegexOptions.CultureInvariant);
    private static readonly Regex Plane = new Regex("^(?:INTERNAL)?PLANE([0-9]+)$", RegexOptions.CultureInvariant);
    private static readonly Regex Mechanical = new Regex("^MECHANICAL(?:LAYER)?([0-9]+)$", RegexOptions.CultureInvariant);

    /// <summary>Letters and digits only, upper case.</summary>
    public static string Normalize(string text)
    {
        var builder = new StringBuilder(text.Length);
        foreach (char character in text)
        {
            if (char.IsLetterOrDigit(character))
            {
                builder.Append(char.ToUpperInvariant(character));
            }
        }

        return builder.ToString();
    }

    /// <summary>The token for any spelling of a layer, or null when it names none.</summary>
    public static string? Parse(string text)
    {
        string normalized = Normalize(text);
        if (Aliases.TryGetValue(normalized, out string? alias))
        {
            return alias;
        }

        if (AltiumNames.ContainsKey(normalized))
        {
            return normalized;
        }

        if (Numbered(Mid, normalized, MidLayerCount) is int mid)
        {
            return "MID" + mid.ToString(CultureInfo.InvariantCulture);
        }

        if (Numbered(Plane, normalized, 16) is int plane)
        {
            return "PLANE" + plane.ToString(CultureInfo.InvariantCulture);
        }

        return Numbered(Mechanical, normalized, MechanicalLayerCount) is int mechanical
            ? "MECHANICAL" + mechanical.ToString(CultureInfo.InvariantCulture)
            : null;
    }

    /// <summary>The mechanical layer number a token names, or 0.</summary>
    public static int MechanicalNumber(string token) => Numbered(Mechanical, token, MechanicalLayerCount) ?? 0;

    /// <summary>The name Altium's layer utilities take for a token that is not mechanical, or null.</summary>
    public static string? AltiumName(string token)
    {
        if (AltiumNames.TryGetValue(token, out string? name))
        {
            return name;
        }

        if (Numbered(Mid, token, MidLayerCount) is int mid)
        {
            return "Mid Layer " + mid.ToString(CultureInfo.InvariantCulture);
        }

        return Numbered(Plane, token, 16) is int plane ? "Internal Plane " + plane.ToString(CultureInfo.InvariantCulture) : null;
    }

    private static int? Numbered(Regex pattern, string normalized, int maximum)
    {
        Match match = pattern.Match(normalized);
        return match.Success && int.TryParse(match.Groups[1].Value, NumberStyles.None, CultureInfo.InvariantCulture, out int number) && number >= 1 && number <= maximum
            ? number
            : null;
    }
}

/// <summary>A rectangle in Altium's coordinates, from the document's origin.</summary>
public readonly record struct CoordBox(long Left, long Bottom, long Right, long Top)
{
    public static CoordBox Of(long x1, long y1, long x2, long y2) => new CoordBox(Math.Min(x1, x2), Math.Min(y1, y2), Math.Max(x1, x2), Math.Max(y1, y2));

    /// <summary>True when the two rectangles share at least a point; touching edges overlap.</summary>
    public bool Overlaps(CoordBox other) =>
        Left <= other.Right && other.Left <= Right && Bottom <= other.Top && other.Bottom <= Top;

    public CoordBox Union(CoordBox other) =>
        new CoordBox(Math.Min(Left, other.Left), Math.Min(Bottom, other.Bottom), Math.Max(Right, other.Right), Math.Max(Top, other.Top));
}

/// <summary>Schematic pin geometry helpers in Altium's coordinates.</summary>
public static class PinGeometry
{
    /// <summary>
    /// The electrical wire-connection tip (hotspot) of a schematic pin.
    /// In Altium, a pin's Location is its symbol-body end, and the pin extends
    /// outward by PinLength along its rotation (0: +x, 90: +y, 180: -x, 270: -y).
    /// </summary>
    public static (long X, long Y) Hotspot(long x, long y, long length, int rotationDegrees)
    {
        int normalized = ((rotationDegrees % 360) + 360) % 360;
        return normalized switch
        {
            0 => (x + length, y),
            90 => (x, y + length),
            180 => (x - length, y),
            270 => (x, y - length),
            _ => throw new ArgumentOutOfRangeException(nameof(rotationDegrees), "Pin rotation must be a multiple of 90 degrees."),
        };
    }
}

/// <summary>What the query filter looks at in one object.</summary>
public sealed class ObjectRow
{
    public ObjectRow(string id, string kind)
    {
        Id = id;
        Kind = kind;
    }

    public string Id { get; }

    public string Kind { get; }

    public string Parent { get; init; } = string.Empty;

    /// <summary>A board object's layer token; a layer's own token.</summary>
    public string Layer { get; init; } = string.Empty;

    public string Net { get; init; } = string.Empty;

    /// <summary>A board object's union id, union:N; a union's own id.</summary>
    public string Union { get; init; } = string.Empty;

    public CoordBox? Bounds { get; init; }

    /// <summary>Designator, name, text, value and the like, for the text filter.</summary>
    public IReadOnlyList<string> Texts { get; init; } = Array.Empty<string>();
}

/// <summary>The query_objects filter: every part optional, all parts combined with and.</summary>
public sealed class ObjectFilter
{
    public HashSet<string>? Kinds { get; init; }

    public HashSet<string>? Ids { get; init; }

    public HashSet<string>? Parents { get; init; }

    /// <summary>Layer tokens.</summary>
    public HashSet<string>? Layers { get; init; }

    /// <summary>Net names; matched ignoring case, as Altium matches them.</summary>
    public HashSet<string>? Nets { get; init; }

    public HashSet<string>? Unions { get; init; }

    public CoordBox? Area { get; init; }

    public string? Text { get; init; }

    public bool Matches(ObjectRow row) =>
        (Kinds == null || Kinds.Contains(row.Kind)) &&
        (Ids == null || Ids.Contains(row.Id)) &&
        (Parents == null || Parents.Contains(row.Parent)) &&
        (Layers == null || Layers.Contains(row.Layer)) &&
        (Nets == null || Nets.Contains(row.Net)) &&
        (Unions == null || Unions.Contains(row.Union)) &&
        (Area == null || (row.Bounds is CoordBox bounds && bounds.Overlaps(Area.Value))) &&
        (string.IsNullOrEmpty(Text) || row.Texts.Any(text => text.Contains(Text, StringComparison.OrdinalIgnoreCase)));

    public static HashSet<string> Names(IEnumerable<string> names) => new HashSet<string>(names, StringComparer.Ordinal);

    public static HashSet<string> NetNames(IEnumerable<string> names) => new HashSet<string>(names, StringComparer.OrdinalIgnoreCase);
}
