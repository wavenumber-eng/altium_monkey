#nullable enable

using System;
using System.Collections.Generic;
using System.Text;

namespace AgentMonkey.Core.DesignObjects;

/// <summary>
/// Canonical PCB rule kind, scope, class kind, clearance-matrix object, and typed rule enum
/// normalization helpers (host-free).
/// </summary>
public static class RuleNames
{
    /// <summary>All 69 real Altium TRuleKind values (excluding eRule_None) in canonical SCREAMING_SNAKE_CASE.</summary>
    public static readonly IReadOnlyList<string> AllCanonicalRuleKinds = new[]
    {
        "CLEARANCE",
        "PARALLEL_SEGMENT",
        "WIDTH",
        "MAX_MIN_LENGTH",
        "MATCHED_LENGTHS",
        "DAISY_CHAIN_STUB_LENGTH",
        "POWER_PLANE_CONNECT_STYLE",
        "ROUTING_TOPOLOGY",
        "ROUTING_PRIORITY",
        "ROUTING_LAYERS",
        "ROUTING_CORNER_STYLE",
        "ROUTING_VIA_STYLE",
        "POWER_PLANE_CLEARANCE",
        "SOLDER_MASK_EXPANSION",
        "PASTE_MASK_EXPANSION",
        "SHORT_CIRCUIT",
        "BROKEN_NETS",
        "VIAS_UNDER_SMD",
        "MAXIMUM_VIA_COUNT",
        "MINIMUM_ANNULAR_RING",
        "POLYGON_CONNECT_STYLE",
        "ACUTE_ANGLE",
        "CONFINEMENT_CONSTRAINT",
        "SMD_TO_CORNER",
        "COMPONENT_CLEARANCE",
        "COMPONENT_ROTATIONS",
        "PERMITTED_LAYERS",
        "NETS_TO_IGNORE",
        "SIGNAL_STIMULUS",
        "OVERSHOOT_FALLING_EDGE",
        "OVERSHOOT_RISING_EDGE",
        "UNDERSHOOT_FALLING_EDGE",
        "UNDERSHOOT_RISING_EDGE",
        "MAX_MIN_IMPEDANCE",
        "SIGNAL_TOP_VALUE",
        "SIGNAL_BASE_VALUE",
        "FLIGHT_TIME_RISING_EDGE",
        "FLIGHT_TIME_FALLING_EDGE",
        "LAYER_STACK",
        "MAX_SLOPE_RISING_EDGE",
        "MAX_SLOPE_FALLING_EDGE",
        "SUPPLY_NETS",
        "MAX_MIN_HOLE_SIZE",
        "TEST_POINT_STYLE",
        "TEST_POINT_USAGE",
        "UNCONNECTED_PIN",
        "SMD_TO_PLANE",
        "SMD_NECK_DOWN",
        "LAYER_PAIR",
        "FANOUT_CONTROL",
        "MAX_MIN_HEIGHT",
        "DIFFERENTIAL_PAIRS_ROUTING",
        "HOLE_TO_HOLE_CLEARANCE",
        "MINIMUM_SOLDER_MASK_SLIVER",
        "SILK_TO_SOLDER_MASK_CLEARANCE",
        "SILK_TO_SILK_CLEARANCE",
        "NET_ANTENNAE",
        "ASSY_TEST_POINT_STYLE",
        "ASSY_TEST_POINT_USAGE",
        "SILK_TO_BOARD_REGION",
        "SMD_PAD_ENTRY",
        "MODIFIED_POLYGON",
        "BOARD_OUTLINE_CLEARANCE",
        "BACK_DRILLING",
        "CREEPAGE",
        "RETURN_PATH",
        "ROUTING_NECK_DOWN",
        "WIREBONDING",
        "Z_AXIS_CLEARANCE",
    };

    private static readonly Dictionary<string, string> RuleKindAliases = BuildRuleKindAliases();

    private static Dictionary<string, string> BuildRuleKindAliases()
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (string canonical in AllCanonicalRuleKinds)
        {
            map[canonical] = canonical;
            string compact = canonical.Replace("_", string.Empty, StringComparison.Ordinal);
            map[compact] = canonical;
            map["ERULE_" + compact] = canonical;
            map["ERULE_" + canonical] = canonical;
        }

        // Exact Altium TRuleKind enum names and common user aliases whose spelling differs from canonical.
        map["MAXMINWIDTH"] = "WIDTH";
        map["MAX_MIN_WIDTH"] = "WIDTH";
        map["ERULE_MAXMINWIDTH"] = "WIDTH";
        map["UNROUTED_NET"] = "BROKEN_NETS";
        map["UNROUTEDNET"] = "BROKEN_NETS";
        map["UNROUTED_NETS"] = "BROKEN_NETS";
        map["SMDPADENTRY"] = "SMD_PAD_ENTRY";
        map["ERULE_SMDPADENTRY"] = "SMD_PAD_ENTRY";
        map["ROOM"] = "CONFINEMENT_CONSTRAINT";
        map["ROOM_DEFINITION"] = "CONFINEMENT_CONSTRAINT";
        map["ROOMDEFINITION"] = "CONFINEMENT_CONSTRAINT";
        map["DIFF_PAIR"] = "DIFFERENTIAL_PAIRS_ROUTING";
        map["DIFF_PAIRS"] = "DIFFERENTIAL_PAIRS_ROUTING";
        map["DIFFPAIRSROUTING"] = "DIFFERENTIAL_PAIRS_ROUTING";
        map["DIFFERENTIAL_PAIR_ROUTING"] = "DIFFERENTIAL_PAIRS_ROUTING";
        map["VIA_STYLE"] = "ROUTING_VIA_STYLE";
        map["ROUTINGVIAS"] = "ROUTING_VIA_STYLE";
        map["ROUTING_VIAS"] = "ROUTING_VIA_STYLE";
        map["ROUTINGCORNERS"] = "ROUTING_CORNER_STYLE";
        map["ROUTING_CORNERS"] = "ROUTING_CORNER_STYLE";
        map["PLANECONNECT"] = "POWER_PLANE_CONNECT_STYLE";
        map["PLANE_CONNECT"] = "POWER_PLANE_CONNECT_STYLE";
        map["PLANECLEARANCE"] = "POWER_PLANE_CLEARANCE";
        map["PLANE_CLEARANCE"] = "POWER_PLANE_CLEARANCE";
        map["POLYGONCONNECT"] = "POLYGON_CONNECT_STYLE";
        map["POLYGON_CONNECT"] = "POLYGON_CONNECT_STYLE";
        map["SOLDERMASK"] = "SOLDER_MASK_EXPANSION";
        map["SOLDER_MASK"] = "SOLDER_MASK_EXPANSION";
        map["PASTEMASK"] = "PASTE_MASK_EXPANSION";
        map["PASTE_MASK"] = "PASTE_MASK_EXPANSION";
        map["SMDENTRY"] = "SMD_PAD_ENTRY";
        map["TESTPOINT"] = "TEST_POINT_STYLE";
        map["TESTPOINTUSAGE"] = "TEST_POINT_USAGE";
        map["ASSYTESTPOINT"] = "ASSY_TEST_POINT_STYLE";
        map["ASSYTESTPOINTUSAGE"] = "ASSY_TEST_POINT_USAGE";
        map["COMPONENTORIENTATIONS"] = "COMPONENT_ROTATIONS";
        map["HOLE_SIZE"] = "MAX_MIN_HOLE_SIZE";
        map["HOLESIZE"] = "MAX_MIN_HOLE_SIZE";
        map["HEIGHT"] = "MAX_MIN_HEIGHT";
        map["LENGTH"] = "MAX_MIN_LENGTH";
        map["MATCHED_LENGTH"] = "MATCHED_LENGTHS";
        map["ANNULAR_RING"] = "MINIMUM_ANNULAR_RING";
        map["SOLDER_MASK_SLIVER"] = "MINIMUM_SOLDER_MASK_SLIVER";
        map["SILK_TO_MASK_CLEARANCE"] = "SILK_TO_SOLDER_MASK_CLEARANCE";
        map["BACKDRILL"] = "BACK_DRILLING";
        map["BACK_DRILL"] = "BACK_DRILLING";
        map["Z_CLEARANCE"] = "Z_AXIS_CLEARANCE";
        map["OVERSHOOT_FALLINGEDGE"] = "OVERSHOOT_FALLING_EDGE";
        map["ERULE_OVERSHOOT_FALLINGEDGE"] = "OVERSHOOT_FALLING_EDGE";
        map["OVERSHOOT_RISINGEDGE"] = "OVERSHOOT_RISING_EDGE";
        map["ERULE_OVERSHOOT_RISINGEDGE"] = "OVERSHOOT_RISING_EDGE";
        map["UNDERSHOOT_FALLINGEDGE"] = "UNDERSHOOT_FALLING_EDGE";
        map["ERULE_UNDERSHOOT_FALLINGEDGE"] = "UNDERSHOOT_FALLING_EDGE";
        map["UNDERSHOOT_RISINGEDGE"] = "UNDERSHOOT_RISING_EDGE";
        map["ERULE_UNDERSHOOT_RISINGEDGE"] = "UNDERSHOOT_RISING_EDGE";
        map["FLIGHTTIME_RISINGEDGE"] = "FLIGHT_TIME_RISING_EDGE";
        map["ERULE_FLIGHTTIME_RISINGEDGE"] = "FLIGHT_TIME_RISING_EDGE";
        map["FLIGHTTIME_FALLINGEDGE"] = "FLIGHT_TIME_FALLING_EDGE";
        map["ERULE_FLIGHTTIME_FALLINGEDGE"] = "FLIGHT_TIME_FALLING_EDGE";
        map["MAXSLOPE_RISINGEDGE"] = "MAX_SLOPE_RISING_EDGE";
        map["ERULE_MAXSLOPE_RISINGEDGE"] = "MAX_SLOPE_RISING_EDGE";
        map["MAXSLOPE_FALLINGEDGE"] = "MAX_SLOPE_FALLING_EDGE";
        map["ERULE_MAXSLOPE_FALLINGEDGE"] = "MAX_SLOPE_FALLING_EDGE";
        return map;
    }

    /// <summary>Converts an Altium TRuleKind enum string (e.g. eRule_MaxMinWidth) or user alias to canonical SCREAMING_SNAKE_CASE.</summary>
    public static string CanonicalRuleKind(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        string trimmed = raw.Trim();
        if (RuleKindAliases.TryGetValue(trimmed, out string? mapped))
        {
            return mapped;
        }

        string stripped = trimmed.StartsWith("eRule_", StringComparison.OrdinalIgnoreCase)
            ? trimmed.Substring(6)
            : trimmed;
        if (RuleKindAliases.TryGetValue(stripped, out mapped))
        {
            return mapped;
        }

        string compact = stripped.Replace("_", string.Empty, StringComparison.Ordinal)
            .Replace("-", string.Empty, StringComparison.Ordinal)
            .Replace(" ", string.Empty, StringComparison.Ordinal);
        if (RuleKindAliases.TryGetValue(compact, out mapped))
        {
            return mapped;
        }

        return ToScreamingSnake(stripped);
    }

    /// <summary>Canonical net scope name from Altium's TNetScope enum or user alias.</summary>
    public static string CanonicalNetScope(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return "DIFFERENT_NETS_ONLY";
        }

        string key = NormalizeKey(raw, "eNetScope_");
        return key switch
        {
            "DIFFERENTNETSONLY" or "DIFFERENTNETS" => "DIFFERENT_NETS_ONLY",
            "SAMENETONLY" or "SAMENET" => "SAME_NET_ONLY",
            "ANYNET" or "ANY" => "ANY_NET",
            "DIFFERENTDIFFPAIRSONLY" => "DIFFERENT_DIFF_PAIRS_ONLY",
            "SAMEDIFFPAIRONLY" => "SAME_DIFF_PAIR_ONLY",
            _ => ToScreamingSnake(raw.Trim()),
        };
    }

    /// <summary>Canonical rule layer kind from Altium's TRuleLayerKind enum or user alias.</summary>
    public static string CanonicalRuleLayerKind(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return "SAME_LAYER";
        }

        return NormalizeKey(raw, "eRuleLayerKind_") switch
        {
            "SAMELAYER" or "SAME" => "SAME_LAYER",
            "ADJACENTLAYER" or "ADJACENT" or "ADJACENTLAYERS" => "ADJACENT_LAYER",
            _ => ToScreamingSnake(raw.Trim()),
        };
    }

    /// <summary>All 15 canonical TObjectClearanceId object tokens for clearance matrices.</summary>
    public static readonly IReadOnlyList<string> AllClearanceObjects = new[]
    {
        "ARC",
        "TRACK",
        "SMD_PAD",
        "TH_PAD",
        "VIA",
        "FILL",
        "POLY",
        "REGION",
        "TEXT",
        "HOLE",
        "OUTLINE_EDGE",
        "CAVITY_EDGE",
        "CUTOUT_EDGE",
        "SPLIT_BARRIER",
        "SPLIT_CONTINUATION",
    };

    /// <summary>Canonical clearance matrix object token from TObjectClearanceId or user alias. Empty string if invalid.</summary>
    public static string CanonicalClearanceObject(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eObjectClearanceID_") switch
        {
            "ARC" => "ARC",
            "TRACK" => "TRACK",
            "SMDPAD" => "SMD_PAD",
            "THPAD" or "THRUPAD" or "THROUGHHOLEPAD" => "TH_PAD",
            "VIA" => "VIA",
            "FILL" => "FILL",
            "POLY" or "POLYGON" => "POLY",
            "REGION" => "REGION",
            "TEXT" => "TEXT",
            "HOLE" => "HOLE",
            "OUTLINEEDGE" or "BOARDOUTLINE" => "OUTLINE_EDGE",
            "CAVITYEDGE" => "CAVITY_EDGE",
            "CUTOUTEDGE" or "BOARDCUTOUT" => "CUTOUT_EDGE",
            "SPLITBARRIER" => "SPLIT_BARRIER",
            "SPLITCONTINUATION" => "SPLIT_CONTINUATION",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical PCB class member kind from TClassMemberKind or user alias. Empty string if unrecognized.</summary>
    public static string CanonicalClassMemberKind(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eClassMemberKind_") switch
        {
            "NET" or "NETS" => "NET",
            "COMPONENT" or "COMPONENTS" => "COMPONENT",
            "FROMTO" or "FROMTOS" => "FROM_TO",
            "PAD" or "PADS" => "PAD",
            "LAYER" or "LAYERS" => "LAYER",
            "DESIGNCHANNEL" or "CHANNEL" => "DESIGN_CHANNEL",
            "DIFFERENTIALPAIR" or "DIFFPAIR" or "DIFFERENTIALPAIRS" or "DIFFPAIRS" => "DIFFERENTIAL_PAIR",
            "POLYGON" or "POLYGONS" => "POLYGON",
            "SPLITPLANE" or "SPLITPLANES" => "SPLIT_PLANE",
            "OBJECTCLASS" or "STRUCTURE" or "SUPERCLASS" => "OBJECT_CLASS",
            "SIGNAL" or "SIGNALS" => "SIGNAL",
            "XNET" or "XNETS" or "XSIGNAL" or "XSIGNALS" => "XNET",
            "XNETCLASS" or "XSIGNALCLASS" => "XNET_CLASS",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical plane/polygon connect style from TPlaneConnectStyle or user alias.</summary>
    public static string CanonicalPlaneConnectStyle(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, string.Empty) switch
        {
            "RELIEF" or "RELIEFCONNECT" or "RELIEFCONNECTTOPLANE" or "ERELIEFCONNECTTOPLANE" or "THERMAL" or "THERMALRELIEF" => "RELIEF",
            "DIRECT" or "DIRECTCONNECT" or "DIRECTCONNECTTOPLANE" or "EDIRECTCONNECTTOPLANE" => "DIRECT",
            "NOCONNECT" or "ENOCONNECT" or "NONE" => "NO_CONNECT",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical polygon relief angle token ("0", "45", "90", "135") from TPolygonReliefAngle or numeric string.</summary>
    public static string CanonicalPolygonReliefAngle(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "ePolygonReliefAngle_") switch
        {
            "0" or "0DEG" or "ZERO" => "0",
            "45" or "45DEG" => "45",
            "90" or "90DEG" => "90",
            "135" or "135DEG" => "135",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical routing via style from TRouteVia or user alias.</summary>
    public static string CanonicalViaStyle(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eVia") switch
        {
            "THRUHOLE" or "THROUGHHOLE" or "THRU" => "THRU_HOLE",
            "BLINDBURIEDPAIR" or "BLINDBURIEDADJACENT" => "BLIND_BURIED_PAIR",
            "BLINDBURIEDANY" or "BLINDBURIED" => "BLIND_BURIED_ANY",
            "NONE" => "NONE",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical routing corner style from TCornerStyle or user alias.</summary>
    public static string CanonicalCornerStyle(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eCornerStyle_") switch
        {
            "90" or "90DEG" or "RIGHT" => "90",
            "45" or "45DEG" => "45",
            "ROUND" or "ROUNDED" or "ARC" => "ROUND",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical routing net topology from RT_PCB.TNetTopology or user alias.</summary>
    public static string CanonicalNetTopology(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eNetTopology") switch
        {
            "HORIZONTAL" or "XBIAS" => "HORIZONTAL",
            "VERTICAL" or "YBIAS" => "VERTICAL",
            "SHORTEST" => "SHORTEST",
            "DAISYCHAINSIMPLE" or "DAISYCHAIN" => "DAISY_CHAIN_SIMPLE",
            "DAISYCHAINMIDDRIVEN" or "MINDAISYCHAIN" => "DAISY_CHAIN_MID_DRIVEN",
            "DAISYCHAINBALANCED" or "STARTENDDAISY" => "DAISY_CHAIN_BALANCED",
            "STARBURST" or "STARTSTARPOINT" => "STARBURST",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical component collision check mode from TComponentCollisionCheckMode or user alias.</summary>
    public static string CanonicalCollisionCheckMode(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, string.Empty) switch
        {
            "QUICK" or "QUICKCHECK" or "EQUICKCHECK" => "QUICK",
            "MULTILAYER" or "MULTILAYERCHECK" or "EMULTILAYERCHECK" => "MULTI_LAYER",
            "FULL" or "FULLCHECK" or "EFULLCHECK" => "FULL",
            "COMPONENTBODY" or "COMPONENTBODYCHECK" or "ECOMPONENTBODYCHECK" or "BODY" => "COMPONENT_BODY",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical matched-length accordion style from TLengthenerStyle or user alias.</summary>
    public static string CanonicalLengthenerStyle(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eLengthenerStyle_") switch
        {
            "90" => "90",
            "45" => "45",
            "ROUND" or "ROUNDED" => "ROUND",
            "MITERED90" or "MITERED" => "MITERED_90",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical return-path reference net kind from TReferenceNetKind or user alias.</summary>
    public static string CanonicalReferenceNetKind(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eReferenceNetKind_") switch
        {
            "NET" => "NET",
            "NETCLASS" => "NET_CLASS",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical fanout style from TFanoutStyle or user alias.</summary>
    public static string CanonicalFanoutStyle(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eFanoutStyle_") switch
        {
            "AUTO" => "AUTO",
            "ROWS" => "ROWS",
            "STAGGERED" => "STAGGERED",
            "BGA" => "BGA",
            "UNDERPADS" => "UNDER_PADS",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical fanout direction from TFanoutDirection or user alias.</summary>
    public static string CanonicalFanoutDirection(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eFanoutDirection_") switch
        {
            "NONE" => "NONE",
            "INONLY" => "IN_ONLY",
            "OUTONLY" => "OUT_ONLY",
            "INTHENOUT" => "IN_THEN_OUT",
            "OUTTHENIN" => "OUT_THEN_IN",
            "ALTERNATING" => "ALTERNATING",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical BGA fanout direction from TBGAFanoutDirection or user alias.</summary>
    public static string CanonicalBgaFanoutDirection(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eBGAFanoutDirection_") switch
        {
            "OUT" => "OUT",
            "NE" => "NE",
            "SE" => "SE",
            "SW" => "SW",
            "NW" => "NW",
            "IN" => "IN",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical BGA fanout via mode from TBGAFanoutViaMode or user alias.</summary>
    public static string CanonicalBgaFanoutViaMode(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eBGAFanoutVia_") switch
        {
            "CLOSEST" => "CLOSEST",
            "CENTERED" => "CENTERED",
            _ => string.Empty,
        };
    }

    /// <summary>Canonical component variation kind from Altium's TVariationKind enum or user spelling. Empty string when missing or unrecognized.</summary>
    public static string CanonicalVariationKind(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        return NormalizeKey(raw, "eVariation_") switch
        {
            "NONE" or "FITTED" => "FITTED",
            "NOTFITTED" or "DNP" => "NOT_FITTED",
            "ALTERNATE" or "ALT" => "ALTERNATE",
            _ => string.Empty,
        };
    }

    /// <summary>Validates ordered min &lt;= preferred &lt;= max constraints when supplied.</summary>
    public static List<string> ValidateOrderedBounds(string label, double? minVal, double? prefVal, double? maxVal)
    {
        var problems = new List<string>();
        if (minVal is double mn && (!double.IsFinite(mn) || mn < 0))
        {
            problems.Add("min_" + label + " must be a non-negative finite number.");
        }

        if (prefVal is double pr && (!double.IsFinite(pr) || pr < 0))
        {
            problems.Add("preferred_" + label + " must be a non-negative finite number.");
        }

        if (maxVal is double mx && (!double.IsFinite(mx) || mx < 0))
        {
            problems.Add("max_" + label + " must be a non-negative finite number.");
        }

        if (minVal is double a && prefVal is double b && a > b)
        {
            problems.Add("min_" + label + " cannot exceed preferred_" + label + ".");
        }

        if (prefVal is double c && maxVal is double d && c > d)
        {
            problems.Add("preferred_" + label + " cannot exceed max_" + label + ".");
        }

        if (minVal is double e && maxVal is double f && e > f)
        {
            problems.Add("min_" + label + " cannot exceed max_" + label + ".");
        }

        return problems;
    }

    /// <summary>
    /// Validates a partial update of min/preferred/max against existing untouched bounds so a single-field
    /// update cannot silently invert the rule's effective min &lt;= preferred &lt;= max ordering.
    /// </summary>
    public static List<string> ValidateMergedOrderedBounds(
        string label,
        double? newMin,
        double? newPref,
        double? newMax,
        double? existingMin,
        double? existingPref,
        double? existingMax)
    {
        if (!newMin.HasValue && !newPref.HasValue && !newMax.HasValue)
        {
            return new List<string>();
        }

        // First validate the explicitly supplied values so bad finite/negative numbers report cleanly.
        List<string> problems = ValidateOrderedBounds(label, newMin, newPref, newMax);
        if (problems.Count > 0)
        {
            return problems;
        }

        double? effMin = newMin ?? existingMin;
        double? effPref = newPref ?? existingPref;
        double? effMax = newMax ?? existingMax;
        return ValidateOrderedBounds(label, effMin, effPref, effMax);
    }

    private static string NormalizeKey(string raw, string prefix)
    {
        string s = raw.Trim();
        if (prefix.Length > 0 && s.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
        {
            s = s.Substring(prefix.Length);
        }

        return s.Replace("_", string.Empty, StringComparison.Ordinal)
            .Replace("-", string.Empty, StringComparison.Ordinal)
            .Replace(" ", string.Empty, StringComparison.Ordinal)
            .ToUpperInvariant();
    }

    private static string ToScreamingSnake(string text)
    {
        var sb = new StringBuilder(text.Length + 8);
        for (int i = 0; i < text.Length; i++)
        {
            char c = text[i];
            if (c == '_' || c == '-' || c == ' ')
            {
                if (sb.Length > 0 && sb[sb.Length - 1] != '_')
                {
                    sb.Append('_');
                }

                continue;
            }

            if (i > 0 && char.IsUpper(c) && (char.IsLower(text[i - 1]) || (i + 1 < text.Length && char.IsLower(text[i + 1]) && char.IsUpper(text[i - 1]))))
            {
                if (sb.Length > 0 && sb[sb.Length - 1] != '_')
                {
                    sb.Append('_');
                }
            }

            sb.Append(char.ToUpperInvariant(c));
        }

        return sb.ToString();
    }
}
