using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace AgentMonkey.Core.DesignObjects;

/// <summary>Altium's enum values and colours as canonical Agent Monkey / Altium Monkey tokens.</summary>
public static class AltiumNames
{
    private static readonly Dictionary<string, string> PadShapes = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
    {
        ["eRounded"] = "CIRCLE",
        ["Rounded"] = "CIRCLE",
        ["eCircleShape"] = "CIRCLE",
        ["CircleShape"] = "CIRCLE",
        ["Circle"] = "CIRCLE",
        ["Round"] = "CIRCLE",
        ["eRectangular"] = "RECTANGLE",
        ["Rectangular"] = "RECTANGLE",
        ["eRotatedRectShape"] = "RECTANGLE",
        ["RotatedRectShape"] = "RECTANGLE",
        ["Rectangle"] = "RECTANGLE",
        ["eOctagonal"] = "OCTAGONAL",
        ["Octagonal"] = "OCTAGONAL",
        ["eRoundRectShape"] = "ROUNDED_RECTANGLE",
        ["RoundRectShape"] = "ROUNDED_RECTANGLE",
        ["eRoundedRectangular"] = "ROUNDED_RECTANGLE",
        ["RoundedRectangular"] = "ROUNDED_RECTANGLE",
        ["RoundedRectangle"] = "ROUNDED_RECTANGLE",
        ["ROUNDED_RECTANGLE"] = "ROUNDED_RECTANGLE",
        ["eCustomShape"] = "CUSTOM",
        ["CustomShape"] = "CUSTOM",
        ["Custom"] = "CUSTOM",
    };

    private static readonly Dictionary<string, string> RegionKinds = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
    {
        ["eRegionKind_Copper"] = "COPPER",
        ["Copper"] = "COPPER",
        ["eRegionKind_BoardCutout"] = "BOARD_CUTOUT",
        ["BoardCutout"] = "BOARD_CUTOUT",
        ["BOARD_CUTOUT"] = "BOARD_CUTOUT",
        ["eRegionKind_Cutout"] = "POLYGON_CUTOUT",
        ["Cutout"] = "POLYGON_CUTOUT",
        ["PolygonCutout"] = "POLYGON_CUTOUT",
        ["POLYGON_CUTOUT"] = "POLYGON_CUTOUT",
        ["eRegionKind_NamedRegion"] = "DASHED_OUTLINE",
        ["NamedRegion"] = "DASHED_OUTLINE",
        ["DashedOutline"] = "DASHED_OUTLINE",
        ["DASHED_OUTLINE"] = "DASHED_OUTLINE",
        ["eRegionKind_Cavity"] = "CAVITY_DEFINITION",
        ["Cavity"] = "CAVITY_DEFINITION",
        ["CavityDefinition"] = "CAVITY_DEFINITION",
        ["CAVITY_DEFINITION"] = "CAVITY_DEFINITION",
    };

    private static readonly Dictionary<string, string> PinElectricalTypes = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
    {
        ["eElectricInput"] = "INPUT",
        ["Input"] = "INPUT",
        ["eElectricIO"] = "IO",
        ["IO"] = "IO",
        ["eElectricOutput"] = "OUTPUT",
        ["Output"] = "OUTPUT",
        ["eElectricOpenCollector"] = "OPEN_COLLECTOR",
        ["OpenCollector"] = "OPEN_COLLECTOR",
        ["OPEN_COLLECTOR"] = "OPEN_COLLECTOR",
        ["eElectricPassive"] = "PASSIVE",
        ["Passive"] = "PASSIVE",
        ["eElectricHiZ"] = "HIZ",
        ["HiZ"] = "HIZ",
        ["eElectricOpenEmitter"] = "OPEN_EMITTER",
        ["OpenEmitter"] = "OPEN_EMITTER",
        ["OPEN_EMITTER"] = "OPEN_EMITTER",
        ["eElectricPower"] = "POWER",
        ["Power"] = "POWER",
    };

    private static readonly Dictionary<string, string> MechanicalKindOverrides = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
    {
        ["Undefined"] = string.Empty,
        ["3DBodyTop"] = "BODY_3D_TOP",
        ["3DBodyBottom"] = "BODY_3D_BOTTOM",
        ["VCut"] = "VCUT",
    };

    /// <summary>
    /// An Altium enum value as text: the part after its prefix ("eRegionKind_Copper"
    /// gives Copper, "eRounded" gives Rounded, "mlAssemblyTop" gives AssemblyTop).
    /// </summary>
    public static string EnumText(string raw)
    {
        int underscore = raw.LastIndexOf('_');
        if (underscore >= 0)
        {
            return raw.Substring(underscore + 1);
        }

        foreach (string prefix in new[] { "ml", "e" })
        {
            if (raw.Length > prefix.Length && raw.StartsWith(prefix, StringComparison.Ordinal) &&
                (char.IsUpper(raw[prefix.Length]) || char.IsDigit(raw[prefix.Length])))
            {
                return raw.Substring(prefix.Length);
            }
        }

        return raw;
    }

    /// <summary>Words of a joined name: AssemblyTop gives Assembly Top, and 3DBodyTop gives 3D Body Top.</summary>
    public static string Words(string joined)
    {
        var builder = new StringBuilder();
        for (int index = 0; index < joined.Length; index++)
        {
            char current = joined[index];
            if (index > 0 && char.IsUpper(current))
            {
                char previous = joined[index - 1];
                bool endsAcronym = char.IsUpper(previous) && index + 1 < joined.Length && char.IsLower(joined[index + 1]);
                if (char.IsLower(previous) || endsAcronym)
                {
                    builder.Append(' ');
                }
            }

            builder.Append(current);
        }

        return builder.ToString();
    }

    /// <summary>Canonical PadShape token (CIRCLE, RECTANGLE, OCTAGONAL, ROUNDED_RECTANGLE, CUSTOM).</summary>
    public static string CanonicalPadShape(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        string trimmed = raw.Trim();
        if (PadShapes.TryGetValue(trimmed, out string? shape))
        {
            return shape;
        }

        string stripped = EnumText(trimmed);
        return PadShapes.TryGetValue(stripped, out shape) ? shape : ScreamingSnake(stripped);
    }

    /// <summary>Canonical PcbRegionKind token (COPPER, BOARD_CUTOUT, POLYGON_CUTOUT, DASHED_OUTLINE, CAVITY_DEFINITION).</summary>
    public static string CanonicalRegionKind(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        string trimmed = raw.Trim();
        if (RegionKinds.TryGetValue(trimmed, out string? kind))
        {
            return kind;
        }

        string stripped = EnumText(trimmed);
        return RegionKinds.TryGetValue(stripped, out kind) ? kind : ScreamingSnake(stripped);
    }

    /// <summary>Canonical MechanicalLayerKind token (ASSEMBLY_TOP, BODY_3D_TOP, COURTYARD_TOP, VCUT, etc., or empty for Undefined).</summary>
    public static string CanonicalMechanicalKind(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        string stripped = EnumText(raw.Trim());
        if (MechanicalKindOverrides.TryGetValue(stripped, out string? mapped))
        {
            return mapped;
        }

        return ScreamingSnake(stripped);
    }

    /// <summary>Canonical schematic pin electrical type token (INPUT, IO, OUTPUT, OPEN_COLLECTOR, PASSIVE, HIZ, OPEN_EMITTER, POWER).</summary>
    public static string CanonicalPinElectrical(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        string trimmed = raw.Trim();
        if (PinElectricalTypes.TryGetValue(trimmed, out string? electrical))
        {
            return electrical;
        }

        string stripped = EnumText(trimmed);
        if (stripped.StartsWith("Electric", StringComparison.Ordinal))
        {
            stripped = stripped.Substring("Electric".Length);
        }

        return PinElectricalTypes.TryGetValue(stripped, out electrical) ? electrical : ScreamingSnake(stripped);
    }

    /// <summary>Converts an Altium 0x00BBGGRR colour to a canonical #RRGGBB hex string.</summary>
    public static string ColorHexFromAltium(uint altiumBgr)
    {
        byte r = (byte)(altiumBgr & 0xFF);
        byte g = (byte)((altiumBgr >> 8) & 0xFF);
        byte b = (byte)((altiumBgr >> 16) & 0xFF);
        return string.Create(CultureInfo.InvariantCulture, $"#{r:X2}{g:X2}{b:X2}");
    }

    /// <summary>Parses a #RRGGBB colour string into an Altium 0x00BBGGRR integer.</summary>
    public static bool TryAltiumColorFromHex(string? hex, out uint altiumBgr)
    {
        altiumBgr = 0;
        if (string.IsNullOrWhiteSpace(hex))
        {
            return false;
        }

        string trimmed = hex.Trim();
        if (trimmed.Length != 7 || trimmed[0] != '#')
        {
            return false;
        }

        if (!byte.TryParse(trimmed.AsSpan(1, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out byte r) ||
            !byte.TryParse(trimmed.AsSpan(3, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out byte g) ||
            !byte.TryParse(trimmed.AsSpan(5, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out byte b))
        {
            return false;
        }

        altiumBgr = ((uint)b << 16) | ((uint)g << 8) | r;
        return true;
    }

    private static string ScreamingSnake(string joined)
    {
        string words = Words(joined);
        var builder = new StringBuilder(words.Length);
        foreach (char ch in words)
        {
            if (char.IsLetterOrDigit(ch))
            {
                builder.Append(char.ToUpperInvariant(ch));
            }
            else if (builder.Length > 0 && builder[builder.Length - 1] != '_')
            {
                builder.Append('_');
            }
        }

        return builder.ToString().Trim('_');
    }
}
