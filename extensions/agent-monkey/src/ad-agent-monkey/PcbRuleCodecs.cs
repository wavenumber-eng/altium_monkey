#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using Basic;
using PCBInterfaces;
using RT_PCB;

namespace AgentMonkey.Altium;

/// <summary>
/// Typed and raw-parameter read/write codecs for Altium PCB design rules across all
/// supported <see cref="TRuleKind"/> values. Works identically on AD24 (24.10.1 / net6.0),
/// AD25 (25.8.1 / net6.0), Altium 26.1 (net8.0), and Altium 26.12 (net10.0), delegating
/// version-gated AD25+/Altium 26.1+/Altium 26.12+ properties to <see cref="AltiumSdkCompat"/>.
/// </summary>
internal static class PcbRuleCodecs
{
    internal static bool HasTypedCodec(IPCB_Rule rule) =>
        rule is IPCB_ClearanceConstraint
            or IPCB_PowerPlaneClearanceRule
            or IPCB_MaxMinWidthConstraint
            or IPCB_RoutingViaStyleRule
            or IPCB_DifferentialPairsRoutingRule
            or IPCB_RoutingLayersRule
            or IPCB_RoutingCornerStyleRule
            or IPCB_RoutingTopologyRule
            or IPCB_RoutingPriorityRule
            or IPCB_PolygonConnectStyleRule
            or IPCB_PowerPlaneConnectStyleRule
            or IPCB_SolderMaskExpansionRule
            or IPCB_PasteMaskExpansionRule
            or IPCB_HoleToHoleClearanceRule
            or IPCB_BoardOutlineClearanceConstraint
            or IPCB_MinimumAnnularRing
            or IPCB_MinimumSolderMaskSliverRule
            or IPCB_SilkToSolderMaskClearanceRule
            or IPCB_SilkToSilkClearanceRule
            or IPCB_MaxMinHoleSizeConstraint
            or IPCB_AcuteAngle
            or IPCB_CreepageRule
            or IPCB_BackDrillingRule
            or IPCB_LayerPairsRule
            or IPCB_MatchedNetLengthsConstraint
            or IPCB_MaxMinLengthConstraint
            or IPCB_ReturnPathRule
            or IPCB_ParallelSegmentConstraint
            or IPCB_DaisyChainStubLengthConstraint
            or IPCB_RuleMaxMinImpedance
            or IPCB_SMDNeckDownConstraint
            or IPCB_SMDPADEntryConstraint
            or IPCB_SMDToCornerConstraint
            or IPCB_SMDToPlaneConstraint
            or IPCB_ViasUnderSMDConstraint
            or IPCB_MaximumViaCountRule
            or IPCB_ShortCircuitConstraint
            or IPCB_BrokenNetRule
            or IPCB_CheckNetAntennaeRule
            or IPCB_ModifiedPolygonRule
            or IPCB_ComponentClearanceConstraint
            or IPCB_MaxMinHeightConstraint
            or IPCB_ComponentRotationsRule
            or IPCB_FanoutControlRule
            or IPCB_RuleSupplyNets
            or IPCB_RuleFlightTime_RisingEdge
            or IPCB_RuleFlightTime_FallingEdge
            or IPCB_RuleMaxSlopeRisingEdge
            or IPCB_RuleMaxSlopeFallingEdge
            or IPCB_RuleMinSignalTopValue
            or IPCB_RuleMaxSignalBaseValue
            or IPCB_MaxOvershootRise
            or IPCB_MaxOvershootFall
            or IPCB_MaxUndershootRise
            or IPCB_MaxUndershootFall
        || AltiumSdkCompat.IsZAxisClearanceRule(rule);

    // -----------------------------------------------------------------------
    // Validation (runs BEFORE any mutation)
    // -----------------------------------------------------------------------

    private enum SettingKind
    {
        NonNegLength,
        SignedLength,
        NonNegDouble,
        SignedDouble,
        Int,
        NonNegInt,
        Bool,
        String,
        ReadOnly,
        Enum,
    }

    private readonly struct SettingSpec
    {
        public SettingSpec(SettingKind kind, Func<string, string>? canonicalizer = null, string? allowedHint = null)
        {
            Kind = kind;
            Canonicalizer = canonicalizer;
            AllowedHint = allowedHint;
        }

        public SettingKind Kind { get; }
        public Func<string, string>? Canonicalizer { get; }
        public string? AllowedHint { get; }
    }

    private static readonly Dictionary<TRuleKind, Dictionary<string, SettingSpec>> TypedSettingSchemas = BuildTypedSettingSchemas();

    private static Dictionary<TRuleKind, Dictionary<string, SettingSpec>> BuildTypedSettingSchemas()
    {
        var nonNegLen = new SettingSpec(SettingKind.NonNegLength);
        var signedLen = new SettingSpec(SettingKind.SignedLength);
        var nonNegDbl = new SettingSpec(SettingKind.NonNegDouble);
        var signedDbl = new SettingSpec(SettingKind.SignedDouble);
        var anyInt = new SettingSpec(SettingKind.Int);
        var nonNegInt = new SettingSpec(SettingKind.NonNegInt);
        var flag = new SettingSpec(SettingKind.Bool);
        var str = new SettingSpec(SettingKind.String);
        var ro = new SettingSpec(SettingKind.ReadOnly);
        var connectStyle = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalPlaneConnectStyle, "RELIEF, DIRECT, or NO_CONNECT");
        var reliefAngle = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalPolygonReliefAngle, "0, 45, 90, or 135");

        var polyMap = new Dictionary<string, SettingSpec>(StringComparer.Ordinal)
        {
            ["connect_style"] = connectStyle,
            ["relief_air_gap"] = nonNegLen,
            ["relief_conductor_width"] = nonNegLen,
            ["relief_entries"] = nonNegInt,
            ["relief_angle"] = reliefAngle,
            ["conductor_by_pad_edge"] = flag,
            ["enable_min_distance"] = flag,
            ["min_distance"] = nonNegLen,
            ["same_pad_and_via_params"] = flag,
        };
        foreach (string p in new[] { "th_pad_", "smd_pad_", "via_" })
        {
            polyMap[p + "connect_style"] = connectStyle;
            polyMap[p + "relief_air_gap"] = nonNegLen;
            polyMap[p + "relief_conductor_width"] = nonNegLen;
            polyMap[p + "relief_entries"] = nonNegInt;
            polyMap[p + "relief_angle"] = reliefAngle;
        }

        var planeMap = new Dictionary<string, SettingSpec>(StringComparer.Ordinal)
        {
            ["connect_style"] = connectStyle,
            ["relief_air_gap"] = nonNegLen,
            ["relief_conductor_width"] = nonNegLen,
            ["relief_entries"] = nonNegInt,
            ["relief_expansion"] = signedLen,
            ["same_pad_and_via_params"] = flag,
        };
        foreach (string p in new[] { "pad_", "via_" })
        {
            planeMap[p + "connect_style"] = connectStyle;
            planeMap[p + "relief_air_gap"] = nonNegLen;
            planeMap[p + "relief_conductor_width"] = nonNegLen;
            planeMap[p + "relief_entries"] = nonNegInt;
            planeMap[p + "relief_expansion"] = signedLen;
        }

        var map = new Dictionary<TRuleKind, Dictionary<string, SettingSpec>>
        {
            [TRuleKind.eRule_Clearance] = new(StringComparer.Ordinal) { ["ignore_pad_to_pad"] = flag, ["is_matrix"] = flag },
            [TRuleKind.eRule_PowerPlaneClearance] = new(StringComparer.Ordinal) { ["clearance"] = nonNegLen },
            [TRuleKind.eRule_MaxMinWidth] = new(StringComparer.Ordinal)
            {
                ["impedance_driven"] = flag,
                ["impedance_profile_id"] = str,
                ["min_impedance"] = nonNegDbl,
                ["preferred_impedance"] = nonNegDbl,
                ["max_impedance"] = nonNegDbl,
                ["check_connected_copper"] = flag,
            },
            [TRuleKind.eRule_RoutingViaStyle] = new(StringComparer.Ordinal)
            {
                ["via_style"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalViaStyle, "THRU_HOLE, BLIND_BURIED_PAIR, BLIND_BURIED_ANY, or NONE"),
                ["use_via_templates"] = flag,
                ["via_templates"] = ro,
            },
            [TRuleKind.eRule_DifferentialPairsRouting] = new(StringComparer.Ordinal)
            {
                ["max_uncoupled_length"] = nonNegLen,
                ["impedance_driven"] = flag,
                ["impedance_profile_id"] = str,
                ["min_impedance"] = nonNegDbl,
                ["preferred_impedance"] = nonNegDbl,
                ["max_impedance"] = nonNegDbl,
            },
            [TRuleKind.eRule_BoardOutlineClearance] = new(StringComparer.Ordinal) { ["clearance"] = nonNegLen },
            [TRuleKind.eRule_HoleToHoleClearance] = new(StringComparer.Ordinal) { ["clearance"] = nonNegLen, ["allow_stacked_micro_vias"] = flag },
            [TRuleKind.eRule_SilkToSolderMaskClearance] = new(StringComparer.Ordinal) { ["clearance"] = nonNegLen, ["clearance_to_exposed_copper"] = flag },
            [TRuleKind.eRule_SilkToSilkClearance] = new(StringComparer.Ordinal) { ["clearance"] = nonNegLen },
            [TRuleKind.eRule_MaxMinHoleSize] = new(StringComparer.Ordinal)
            {
                ["min_hole"] = nonNegLen,
                ["max_hole"] = nonNegLen,
                ["absolute_values"] = flag,
                ["min_percent"] = nonNegDbl,
                ["max_percent"] = nonNegDbl,
            },
            [TRuleKind.eRule_PolygonConnectStyle] = polyMap,
            [TRuleKind.eRule_PowerPlaneConnectStyle] = planeMap,
            [TRuleKind.eRule_SolderMaskExpansion] = new(StringComparer.Ordinal)
            {
                ["expansion"] = signedLen,
                ["expansion_bottom"] = signedLen,
                ["use_separate_expansions"] = flag,
                ["from_hole_edge"] = flag,
                ["tenting_top"] = flag,
                ["tenting_bottom"] = flag,
            },
            [TRuleKind.eRule_PasteMaskExpansion] = new(StringComparer.Ordinal)
            {
                ["expansion"] = signedLen,
                ["percent"] = signedDbl,
                ["use_percent"] = flag,
                ["use_paste"] = flag,
                ["th_pad_use_top_paste"] = flag,
                ["th_pad_use_bottom_paste"] = flag,
            },
            [TRuleKind.eRule_MinimumAnnularRing] = new(StringComparer.Ordinal) { ["min_annular_ring"] = nonNegLen },
            [TRuleKind.eRule_MinimumSolderMaskSliver] = new(StringComparer.Ordinal) { ["min_solder_mask_sliver"] = nonNegLen },
            [TRuleKind.eRule_AcuteAngle] = new(StringComparer.Ordinal) { ["min_angle"] = nonNegDbl, ["check_tracks_only"] = flag },
            [TRuleKind.eRule_Creepage] = new(StringComparer.Ordinal) { ["check_distance"] = nonNegLen, ["apply_to_polygon_pour"] = flag, ["ignore_internal_layers"] = flag },
            [TRuleKind.eRule_BackDrilling] = new(StringComparer.Ordinal)
            {
                ["max_stub_length"] = nonNegLen,
                ["oversize"] = nonNegLen,
                ["oversize_pos_tol"] = nonNegLen,
                ["oversize_neg_tol"] = nonNegLen,
                ["use_top_layer"] = flag,
                ["use_bottom_layer"] = flag,
            },
            [TRuleKind.eRule_LayerPair] = new(StringComparer.Ordinal) { ["enforce_layer_pairs"] = flag },
            [TRuleKind.eRule_RoutingCornerStyle] = new(StringComparer.Ordinal)
            {
                ["style"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalCornerStyle, "90, 45, or ROUND"),
                ["min_setback"] = nonNegLen,
                ["max_setback"] = nonNegLen,
            },
            [TRuleKind.eRule_RoutingTopology] = new(StringComparer.Ordinal)
            {
                ["topology"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalNetTopology, "SHORTEST, HORIZONTAL, VERTICAL, DAISY_CHAIN_SIMPLE, DAISY_CHAIN_MID_DRIVEN, DAISY_CHAIN_BALANCED, or STARBURST"),
            },
            [TRuleKind.eRule_RoutingPriority] = new(StringComparer.Ordinal) { ["routing_priority"] = nonNegInt },
            [TRuleKind.eRule_MatchedLengths] = new(StringComparer.Ordinal)
            {
                ["tolerance"] = nonNegLen,
                ["delay_tolerance"] = nonNegDbl,
                ["use_delay_units"] = flag,
                ["amplitude"] = nonNegLen,
                ["gap"] = nonNegLen,
                ["style"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalLengthenerStyle, "90, 45, ROUND, or MITERED_90"),
                ["phase_matching"] = flag,
                ["phase_tolerance"] = nonNegLen,
                ["phase_delay_tolerance"] = nonNegDbl,
                ["phase_distance"] = nonNegLen,
                ["target_source_name"] = str,
                ["check_nets_in_diff_pair"] = flag,
                ["check_diff_pair_vs_diff_pair"] = flag,
                ["check_between_xsignals"] = flag,
                ["check_other_electrical_objects"] = flag,
            },
            [TRuleKind.eRule_MaxMinLength] = new(StringComparer.Ordinal)
            {
                ["min_length"] = nonNegLen,
                ["max_length"] = nonNegLen,
                ["min_delay"] = nonNegDbl,
                ["max_delay"] = nonNegDbl,
                ["use_delay_units"] = flag,
            },
            [TRuleKind.eRule_ReturnPath] = new(StringComparer.Ordinal)
            {
                ["gap_limit"] = nonNegLen,
                ["impedance_profile_id"] = str,
                ["max_stitch_via_distance"] = nonNegLen,
                ["max_stitch_via_distance_enabled"] = flag,
                ["use_anti_pads"] = flag,
                ["reference_net"] = str,
                ["reference_net_kind"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalReferenceNetKind, "NET or NET_CLASS"),
            },
            [TRuleKind.eRule_ParallelSegment] = new(StringComparer.Ordinal) { ["gap"] = nonNegLen, ["limit"] = nonNegLen },
            [TRuleKind.eRule_DaisyChainStubLength] = new(StringComparer.Ordinal) { ["limit"] = nonNegLen },
            [TRuleKind.eRule_MaxMinImpedance] = new(StringComparer.Ordinal) { ["min_impedance"] = nonNegDbl, ["max_impedance"] = nonNegDbl },
            [TRuleKind.eRule_SMDNeckDown] = new(StringComparer.Ordinal) { ["percent"] = nonNegDbl },
            [TRuleKind.eRule_SMDPADEntry] = new(StringComparer.Ordinal) { ["can_side"] = flag, ["can_corner"] = flag, ["can_any_angle"] = flag, ["can_ignore_first_corner"] = flag },
            [TRuleKind.eRule_SMDToCorner] = new(StringComparer.Ordinal) { ["distance"] = nonNegLen },
            [TRuleKind.eRule_SMDToPlane] = new(StringComparer.Ordinal) { ["distance"] = nonNegLen },
            [TRuleKind.eRule_ViasUnderSMD] = new(StringComparer.Ordinal) { ["allowed"] = flag },
            [TRuleKind.eRule_MaximumViaCount] = new(StringComparer.Ordinal) { ["limit"] = nonNegInt },
            [TRuleKind.eRule_ShortCircuit] = new(StringComparer.Ordinal) { ["allowed"] = flag },
            [TRuleKind.eRule_BrokenNets] = new(StringComparer.Ordinal) { ["check_bad_connections"] = flag, ["highlight_polygons"] = flag },
            [TRuleKind.eRule_NetAntennae] = new(StringComparer.Ordinal) { ["tolerance"] = nonNegLen },
            [TRuleKind.eRule_ModifiedPolygon] = new(StringComparer.Ordinal) { ["allow_modified"] = flag, ["allow_shelved"] = flag },
            [TRuleKind.eRule_ComponentClearance] = new(StringComparer.Ordinal)
            {
                ["gap"] = nonNegLen,
                ["vertical_gap"] = nonNegLen,
                ["horizontal_gap"] = nonNegLen,
                ["collision_check_mode"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalCollisionCheckMode, "QUICK, MULTI_LAYER, FULL, or COMPONENT_BODY"),
                ["check_component_boundary"] = flag,
                ["do_not_check_without_3d_body"] = flag,
                ["show_distances"] = flag,
            },
            [TRuleKind.eRule_MaxMinHeight] = new(StringComparer.Ordinal) { ["min_height"] = nonNegLen, ["preferred_height"] = nonNegLen, ["max_height"] = nonNegLen },
            [TRuleKind.eRule_ComponentRotations] = new(StringComparer.Ordinal) { ["allowed_rotations"] = anyInt },
            [TRuleKind.eRule_FanoutControl] = new(StringComparer.Ordinal)
            {
                ["fanout_style"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalFanoutStyle, "AUTO, ROWS, STAGGERED, BGA, or UNDER_PADS"),
                ["fanout_direction"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalFanoutDirection, "NONE, IN_ONLY, OUT_ONLY, IN_THEN_OUT, OUT_THEN_IN, or ALTERNATING"),
                ["bga_fanout_direction"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalBgaFanoutDirection, "OUT, NE, SE, SW, NW, or IN"),
                ["bga_fanout_via_mode"] = new SettingSpec(SettingKind.Enum, RuleNames.CanonicalBgaFanoutViaMode, "CLOSEST or CENTERED"),
                ["via_grid"] = nonNegLen,
            },
            [TRuleKind.eRule_SupplyNets] = new(StringComparer.Ordinal) { ["voltage"] = signedDbl },
            [TRuleKind.eRule_FlightTime_RisingEdge] = new(StringComparer.Ordinal) { ["max_flight_time"] = nonNegDbl },
            [TRuleKind.eRule_FlightTime_FallingEdge] = new(StringComparer.Ordinal) { ["max_flight_time"] = nonNegDbl },
            [TRuleKind.eRule_MaxSlope_RisingEdge] = new(StringComparer.Ordinal) { ["max_slope"] = nonNegDbl },
            [TRuleKind.eRule_MaxSlope_FallingEdge] = new(StringComparer.Ordinal) { ["max_slope"] = nonNegDbl },
            [TRuleKind.eRule_SignalTopValue] = new(StringComparer.Ordinal) { ["minimum"] = signedDbl },
            [TRuleKind.eRule_SignalBaseValue] = new(StringComparer.Ordinal) { ["maximum"] = signedDbl },
            [TRuleKind.eRule_Overshoot_RisingEdge] = new(StringComparer.Ordinal) { ["maximum"] = signedDbl },
            [TRuleKind.eRule_Overshoot_FallingEdge] = new(StringComparer.Ordinal) { ["maximum"] = signedDbl },
            [TRuleKind.eRule_Undershoot_RisingEdge] = new(StringComparer.Ordinal) { ["maximum"] = signedDbl },
            [TRuleKind.eRule_Undershoot_FallingEdge] = new(StringComparer.Ordinal) { ["maximum"] = signedDbl },
        };

        if (AltiumSdkCompat.TryGetZAxisClearanceRuleKind(out TRuleKind zAxisKind))
        {
            map[zAxisKind] = new(StringComparer.Ordinal) { ["clearance"] = nonNegLen };
        }

        return map;
    }

    internal static void ValidateSpec(LiveBoard live, JsonElement spec, TRuleKind? targetKind, IPCB_Rule? existing, LengthUnit unit, List<string> problems)
    {
        // 1. Validate top-level length fields for 32-bit coordinate range and rule-kind applicability.
        CheckTopLevelCoord(spec, "clearance", unit, problems);
        CheckTopLevelCoord(spec, "min_width", unit, problems);
        CheckTopLevelCoord(spec, "preferred_width", unit, problems);
        CheckTopLevelCoord(spec, "max_width", unit, problems);
        CheckTopLevelCoord(spec, "min_hole", unit, problems);
        CheckTopLevelCoord(spec, "preferred_hole", unit, problems);
        CheckTopLevelCoord(spec, "max_hole", unit, problems);
        CheckTopLevelCoord(spec, "min_diameter", unit, problems);
        CheckTopLevelCoord(spec, "preferred_diameter", unit, problems);
        CheckTopLevelCoord(spec, "max_diameter", unit, problems);
        CheckTopLevelCoord(spec, "min_gap", unit, problems);
        CheckTopLevelCoord(spec, "preferred_gap", unit, problems);
        CheckTopLevelCoord(spec, "max_gap", unit, problems);

        if (targetKind is TRuleKind tk)
        {
            string kindName = RuleNames.CanonicalRuleKind(tk.ToString());
            bool acceptsClearance = tk is TRuleKind.eRule_Clearance or TRuleKind.eRule_PowerPlaneClearance
                or TRuleKind.eRule_BoardOutlineClearance or TRuleKind.eRule_HoleToHoleClearance
                or TRuleKind.eRule_SilkToSolderMaskClearance or TRuleKind.eRule_SilkToSilkClearance
                || AltiumSdkCompat.IsZAxisClearanceRuleKind(tk);
            if (spec.TryGetProperty("clearance", out _) && !acceptsClearance)
            {
                problems.Add("rule.clearance does not apply to rule kind " + kindName + ".");
            }

            bool acceptsWidth = tk is TRuleKind.eRule_MaxMinWidth or TRuleKind.eRule_DifferentialPairsRouting;
            if ((spec.TryGetProperty("min_width", out _) || spec.TryGetProperty("preferred_width", out _) || spec.TryGetProperty("max_width", out _)) && !acceptsWidth)
            {
                problems.Add("rule.min_width/preferred_width/max_width apply only to WIDTH and DIFFERENTIAL_PAIRS_ROUTING rules.");
            }

            if ((spec.TryGetProperty("min_gap", out _) || spec.TryGetProperty("preferred_gap", out _) || spec.TryGetProperty("max_gap", out _)) && tk != TRuleKind.eRule_DifferentialPairsRouting)
            {
                problems.Add("rule.min_gap/preferred_gap/max_gap apply only to DIFFERENTIAL_PAIRS_ROUTING rules.");
            }

            if ((spec.TryGetProperty("min_hole", out _) || spec.TryGetProperty("max_hole", out _)) &&
                tk is not (TRuleKind.eRule_RoutingViaStyle or TRuleKind.eRule_MaxMinHoleSize))
            {
                problems.Add("rule.min_hole/max_hole apply only to ROUTING_VIA_STYLE and MAX_MIN_HOLE_SIZE rules.");
            }

            if (spec.TryGetProperty("preferred_hole", out _) && tk != TRuleKind.eRule_RoutingViaStyle)
            {
                problems.Add("rule.preferred_hole applies only to ROUTING_VIA_STYLE rules.");
            }

            if ((spec.TryGetProperty("min_diameter", out _) || spec.TryGetProperty("preferred_diameter", out _) || spec.TryGetProperty("max_diameter", out _)) && tk != TRuleKind.eRule_RoutingViaStyle)
            {
                problems.Add("rule.min_diameter/preferred_diameter/max_diameter apply only to ROUTING_VIA_STYLE rules.");
            }

            if (spec.TryGetProperty("layer_values", out _) && !acceptsWidth)
            {
                problems.Add("rule.layer_values applies only to WIDTH and DIFFERENTIAL_PAIRS_ROUTING rules.");
            }

            if (spec.TryGetProperty("clearance_matrix", out _) && tk is not (TRuleKind.eRule_Clearance or TRuleKind.eRule_BoardOutlineClearance))
            {
                problems.Add("rule.clearance_matrix applies only to CLEARANCE and BOARD_OUTLINE_CLEARANCE rules.");
            }

            if (spec.TryGetProperty("routing_layers", out _) && tk != TRuleKind.eRule_RoutingLayers)
            {
                problems.Add("rule.routing_layers applies only to ROUTING_LAYERS rules.");
            }
        }

        // 2. Validate layer_values (including coordinate ranges and merged bounds on updates).
        var overriddenLayers = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        double? topMinW = ObjectEdits.Number(spec, "min_width");
        double? topPrefW = ObjectEdits.Number(spec, "preferred_width");
        double? topMaxW = ObjectEdits.Number(spec, "max_width");
        double? topMinG = ObjectEdits.Number(spec, "min_gap");
        double? topPrefG = ObjectEdits.Number(spec, "preferred_gap");
        double? topMaxG = ObjectEdits.Number(spec, "max_gap");

        if (spec.TryGetProperty("layer_values", out JsonElement lvEl) && lvEl.ValueKind == JsonValueKind.Array)
        {
            int idx = 0;
            foreach (JsonElement item in lvEl.EnumerateArray())
            {
                string prefix = "rule.layer_values[" + idx + "]";
                string? layerTok = ObjectEdits.Text(item, "layer");
                TV7_Layer? resolvedLid = null;
                if (string.IsNullOrWhiteSpace(layerTok))
                {
                    problems.Add(prefix + ".layer is required.");
                }
                else
                {
                    resolvedLid = ResolveSignalLayer(live, layerTok);
                    if (resolvedLid == null)
                    {
                        problems.Add(prefix + ".layer " + SchEdit.Quote(layerTok) + " is not an active copper layer on this board.");
                    }
                    else
                    {
                        string canonTok = live.LayerToken(resolvedLid.Value);
                        if (canonTok.Length > 0) overriddenLayers.Add(canonTok);
                    }
                }

                CheckItemCoord(item, "min_width", prefix + ".min_width", unit, problems);
                CheckItemCoord(item, "preferred_width", prefix + ".preferred_width", unit, problems);
                CheckItemCoord(item, "max_width", prefix + ".max_width", unit, problems);
                CheckItemCoord(item, "min_gap", prefix + ".min_gap", unit, problems);
                CheckItemCoord(item, "preferred_gap", prefix + ".preferred_gap", unit, problems);
                CheckItemCoord(item, "max_gap", prefix + ".max_gap", unit, problems);

                double? lwMin = ObjectEdits.Number(item, "min_width");
                double? lwPref = ObjectEdits.Number(item, "preferred_width");
                double? lwMax = ObjectEdits.Number(item, "max_width");
                double? lgMin = ObjectEdits.Number(item, "min_gap");
                double? lgPref = ObjectEdits.Number(item, "preferred_gap");
                double? lgMax = ObjectEdits.Number(item, "max_gap");

                if (targetKind == TRuleKind.eRule_MaxMinWidth &&
                    (item.TryGetProperty("min_gap", out _) || item.TryGetProperty("preferred_gap", out _) || item.TryGetProperty("max_gap", out _)))
                {
                    problems.Add(prefix + ".min_gap/preferred_gap/max_gap apply only to DIFFERENTIAL_PAIRS_ROUTING rules.");
                }

                if (existing is IPCB_MaxMinWidthConstraint wEx && resolvedLid is TV7_Layer wLid)
                {
                    double exMin = Lengths.FromCoord(wEx.GetState_MinWidth(wLid), unit);
                    double exPref = Lengths.FromCoord(wEx.GetState_FavoredWidth(wLid), unit);
                    double exMax = Lengths.FromCoord(wEx.GetState_MaxWidth(wLid), unit);
                    problems.AddRange(RuleNames.ValidateMergedOrderedBounds("width", lwMin ?? topMinW, lwPref ?? topPrefW, lwMax ?? topMaxW, exMin, exPref, exMax));
                }
                else if (existing is IPCB_DifferentialPairsRoutingRule dpEx && resolvedLid is TV7_Layer dpLid)
                {
                    double exWMin = Lengths.FromCoord(dpEx.GetState_MinWidth(dpLid), unit);
                    double exWPref = Lengths.FromCoord(dpEx.GetState_PreferedWidth(dpLid), unit);
                    double exWMax = Lengths.FromCoord(dpEx.GetState_MaxWidth(dpLid), unit);
                    double exGMin = Lengths.FromCoord(dpEx.GetState_MinGap(dpLid), unit);
                    double exGPref = Lengths.FromCoord(dpEx.GetState_PreferedGap(dpLid), unit);
                    double exGMax = Lengths.FromCoord(dpEx.GetState_MaxGap(dpLid), unit);
                    problems.AddRange(RuleNames.ValidateMergedOrderedBounds("width", lwMin ?? topMinW, lwPref ?? topPrefW, lwMax ?? topMaxW, exWMin, exWPref, exWMax));
                    problems.AddRange(RuleNames.ValidateMergedOrderedBounds("gap", lgMin ?? topMinG, lgPref ?? topPrefG, lgMax ?? topMaxG, exGMin, exGPref, exGMax));
                }
                else
                {
                    problems.AddRange(RuleNames.ValidateMergedOrderedBounds("width", lwMin, lwPref, lwMax, topMinW, topPrefW, topMaxW));
                    problems.AddRange(RuleNames.ValidateMergedOrderedBounds("gap", lgMin, lgPref, lgMax, topMinG, topPrefG, topMaxG));
                }

                idx++;
            }
        }

        // 3. Validate clearance_matrix.
        if (spec.TryGetProperty("clearance_matrix", out JsonElement cmEl) && cmEl.ValueKind == JsonValueKind.Array)
        {
            int idx = 0;
            foreach (JsonElement item in cmEl.EnumerateArray())
            {
                string prefix = "rule.clearance_matrix[" + idx + "]";
                string o1 = RuleNames.CanonicalClearanceObject(ObjectEdits.Text(item, "object1"));
                string o2 = RuleNames.CanonicalClearanceObject(ObjectEdits.Text(item, "object2"));
                if (o1.Length == 0) problems.Add(prefix + ".object1 is not a valid clearance object token.");
                if (o2.Length == 0) problems.Add(prefix + ".object2 is not a valid clearance object token.");
                double? cl = ObjectEdits.Number(item, "clearance");
                if (!cl.HasValue || !double.IsFinite(cl.Value) || cl.Value < 0)
                {
                    problems.Add(prefix + ".clearance must be a non-negative finite number.");
                }
                else
                {
                    CheckCoordValue(cl.Value, unit, prefix + ".clearance", problems);
                }

                idx++;
            }
        }

        // 4. Validate routing_layers.
        if (spec.TryGetProperty("routing_layers", out JsonElement rlEl) && rlEl.ValueKind == JsonValueKind.Object)
        {
            foreach (JsonProperty prop in rlEl.EnumerateObject())
            {
                if (ResolveSignalLayer(live, prop.Name) == null)
                {
                    problems.Add("rule.routing_layers key " + SchEdit.Quote(prop.Name) + " is not an active copper layer on this board.");
                }

                if (prop.Value.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
                {
                    problems.Add("rule.routing_layers[" + SchEdit.Quote(prop.Name) + "] must be a boolean.");
                }
            }
        }

        // 5. Validate raw_parameters.
        if (spec.TryGetProperty("raw_parameters", out JsonElement rpEl) && rpEl.ValueKind == JsonValueKind.Object)
        {
            foreach (JsonProperty p in rpEl.EnumerateObject())
            {
                if (p.Value.ValueKind != JsonValueKind.String)
                {
                    problems.Add("rule.raw_parameters[" + SchEdit.Quote(p.Name) + "] must be a string.");
                }
            }

            Dictionary<string, string> patch = ReadRawParametersPatch(rpEl);
            problems.AddRange(RuleParameters.ValidatePatch(patch));
        }

        // 6. Validate typed settings upfront (keys, types, enums, non-negative bounds, coordinate ranges).
        bool hasSettings = spec.TryGetProperty("settings", out JsonElement settingsEl) && settingsEl.ValueKind == JsonValueKind.Object;
        if (hasSettings && targetKind is TRuleKind settingsKind)
        {
            ValidateTypedSettings(settingsKind, settingsEl, spec, existing, unit, problems);
        }

        // 7. Validate partial-update ordered bounds against existing untouched bounds (across all copper layers).
        if (existing != null)
        {
            if (existing is IPCB_MaxMinWidthConstraint w && (topMinW.HasValue || topPrefW.HasValue || topMaxW.HasValue))
            {
                foreach ((string tok, TV7_Layer lid) in EnumerateSignalLayers(live))
                {
                    if (overriddenLayers.Contains(tok)) continue;
                    List<string> lp = RuleNames.ValidateMergedOrderedBounds(
                        "width",
                        topMinW,
                        topPrefW,
                        topMaxW,
                        Lengths.FromCoord(w.GetState_MinWidth(lid), unit),
                        Lengths.FromCoord(w.GetState_FavoredWidth(lid), unit),
                        Lengths.FromCoord(w.GetState_MaxWidth(lid), unit));
                    foreach (string p in lp) problems.Add(tok + ": " + p);
                }
            }
            else if (existing is IPCB_RoutingViaStyleRule v)
            {
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "hole",
                    ObjectEdits.Number(spec, "min_hole"),
                    ObjectEdits.Number(spec, "preferred_hole"),
                    ObjectEdits.Number(spec, "max_hole"),
                    Lengths.FromCoord(v.GetState_MinHoleWidth(), unit),
                    Lengths.FromCoord(v.GetState_PreferedHoleWidth(), unit),
                    Lengths.FromCoord(v.GetState_MaxHoleWidth(), unit)));
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "diameter",
                    ObjectEdits.Number(spec, "min_diameter"),
                    ObjectEdits.Number(spec, "preferred_diameter"),
                    ObjectEdits.Number(spec, "max_diameter"),
                    Lengths.FromCoord(v.GetState_MinWidth(), unit),
                    Lengths.FromCoord(v.GetState_PreferedWidth(), unit),
                    Lengths.FromCoord(v.GetState_MaxWidth(), unit)));
            }
            else if (existing is IPCB_DifferentialPairsRoutingRule dp &&
                     (topMinW.HasValue || topPrefW.HasValue || topMaxW.HasValue || topMinG.HasValue || topPrefG.HasValue || topMaxG.HasValue))
            {
                foreach ((string tok, TV7_Layer lid) in EnumerateSignalLayers(live))
                {
                    if (overriddenLayers.Contains(tok)) continue;
                    if (topMinG.HasValue || topPrefG.HasValue || topMaxG.HasValue)
                    {
                        List<string> gp = RuleNames.ValidateMergedOrderedBounds(
                            "gap",
                            topMinG,
                            topPrefG,
                            topMaxG,
                            Lengths.FromCoord(dp.GetState_MinGap(lid), unit),
                            Lengths.FromCoord(dp.GetState_PreferedGap(lid), unit),
                            Lengths.FromCoord(dp.GetState_MaxGap(lid), unit));
                        foreach (string p in gp) problems.Add(tok + ": " + p);
                    }

                    if (topMinW.HasValue || topPrefW.HasValue || topMaxW.HasValue)
                    {
                        List<string> wp = RuleNames.ValidateMergedOrderedBounds(
                            "width",
                            topMinW,
                            topPrefW,
                            topMaxW,
                            Lengths.FromCoord(dp.GetState_MinWidth(lid), unit),
                            Lengths.FromCoord(dp.GetState_PreferedWidth(lid), unit),
                            Lengths.FromCoord(dp.GetState_MaxWidth(lid), unit));
                        foreach (string p in wp) problems.Add(tok + ": " + p);
                    }
                }
            }
            else if (existing is IPCB_MaxMinHoleSizeConstraint hsz)
            {
                double? newMinH = ObjectEdits.Number(spec, "min_hole") ?? (hasSettings ? SettingDouble(settingsEl, "min_hole") : null);
                double? newMaxH = ObjectEdits.Number(spec, "max_hole") ?? (hasSettings ? SettingDouble(settingsEl, "max_hole") : null);
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "hole",
                    newMinH,
                    null,
                    newMaxH,
                    Lengths.FromCoord(hsz.GetState_MinLimit(), unit),
                    null,
                    Lengths.FromCoord(hsz.GetState_MaxLimit(), unit)));
            }
        }
    }

    private static void ValidateTypedSettings(
        TRuleKind kind,
        JsonElement settings,
        JsonElement spec,
        IPCB_Rule? existing,
        LengthUnit unit,
        List<string> problems)
    {
        if (!TypedSettingSchemas.TryGetValue(kind, out Dictionary<string, SettingSpec>? schema))
        {
            int count = 0;
            foreach (JsonProperty _ in settings.EnumerateObject()) count++;
            if (count > 0)
            {
                string kindName = RuleNames.CanonicalRuleKind(kind.ToString());
                problems.Add("Rule kind " + kindName + " does not have typed settings; use raw_parameters" +
                    (kind == TRuleKind.eRule_RoutingLayers ? " or routing_layers" : string.Empty) + ".");
            }

            return;
        }

        string canonicalKind = RuleNames.CanonicalRuleKind(kind.ToString());
        foreach (JsonProperty prop in settings.EnumerateObject())
        {
            string field = "rule.settings." + prop.Name;
            if (!schema.TryGetValue(prop.Name, out SettingSpec expected))
            {
                problems.Add("Unknown setting " + SchEdit.Quote(prop.Name) + " for rule kind " + canonicalKind + ".");
                continue;
            }

            JsonElement el = prop.Value;
            switch (expected.Kind)
            {
                case SettingKind.ReadOnly:
                    problems.Add(field + " is read-only and cannot be set.");
                    break;
                case SettingKind.Bool:
                    if (!TryStrictBool(el, out _))
                    {
                        problems.Add(field + " must be a boolean.");
                    }

                    break;
                case SettingKind.Int:
                case SettingKind.NonNegInt:
                    if (!TryStrictInt(el, out int iv))
                    {
                        problems.Add(field + " must be a 32-bit integer.");
                    }
                    else if (expected.Kind == SettingKind.NonNegInt && iv < 0)
                    {
                        problems.Add(field + " must be a non-negative integer.");
                    }

                    break;
                case SettingKind.NonNegDouble:
                case SettingKind.SignedDouble:
                    if (!TryStrictDouble(el, out double dv))
                    {
                        problems.Add(field + " must be a finite number.");
                    }
                    else if (expected.Kind == SettingKind.NonNegDouble && dv < 0)
                    {
                        problems.Add(field + " must be a non-negative finite number.");
                    }

                    break;
                case SettingKind.NonNegLength:
                case SettingKind.SignedLength:
                    if (!TryStrictDouble(el, out double lv))
                    {
                        problems.Add(field + " must be a finite number.");
                    }
                    else if (expected.Kind == SettingKind.NonNegLength && lv < 0)
                    {
                        problems.Add(field + " must be a non-negative finite number.");
                    }
                    else
                    {
                        CheckCoordValue(lv, unit, field, problems);
                    }

                    break;
                case SettingKind.String:
                    if (el.ValueKind != JsonValueKind.String)
                    {
                        problems.Add(field + " must be a string.");
                    }

                    break;
                case SettingKind.Enum:
                    string? rawStr = el.ValueKind == JsonValueKind.String
                        ? el.GetString()
                        : (el.ValueKind == JsonValueKind.Number ? el.GetRawText() : null);
                    if (string.IsNullOrWhiteSpace(rawStr) || expected.Canonicalizer == null || expected.Canonicalizer(rawStr).Length == 0)
                    {
                        problems.Add(field + " " + SchEdit.Quote(rawStr ?? el.GetRawText()) + " is not valid; use " + (expected.AllowedHint ?? "a valid enum token") + ".");
                    }

                    break;
            }
        }

        // Ordered min/max setting checks (including merged bounds against existing rule on update).
        switch (kind)
        {
            case TRuleKind.eRule_MaxMinWidth:
            {
                var w = existing as IPCB_MaxMinWidthConstraint;
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "impedance",
                    SettingDouble(settings, "min_impedance"),
                    SettingDouble(settings, "preferred_impedance"),
                    SettingDouble(settings, "max_impedance"),
                    w != null ? w.GetState_MinImpedance() : null,
                    w != null ? w.GetState_FavoredImpedance() : null,
                    w != null ? w.GetState_MaxImpedance() : null));
                break;
            }
            case TRuleKind.eRule_DifferentialPairsRouting:
            {
                var dp = existing as IPCB_DifferentialPairsRoutingRule;
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "impedance",
                    SettingDouble(settings, "min_impedance"),
                    SettingDouble(settings, "preferred_impedance"),
                    SettingDouble(settings, "max_impedance"),
                    dp != null ? dp.GetState_MinImpedance() : null,
                    dp != null ? dp.GetState_FavoredImpedance() : null,
                    dp != null ? dp.GetState_MaxImpedance() : null));
                break;
            }
            case TRuleKind.eRule_MaxMinHoleSize:
            {
                var h = existing as IPCB_MaxMinHoleSizeConstraint;
                double? newMinH = ObjectEdits.Number(spec, "min_hole") ?? SettingDouble(settings, "min_hole");
                double? newMaxH = ObjectEdits.Number(spec, "max_hole") ?? SettingDouble(settings, "max_hole");
                if (h == null)
                {
                    problems.AddRange(RuleNames.ValidateOrderedBounds("hole", newMinH, null, newMaxH));
                }

                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "percent",
                    SettingDouble(settings, "min_percent"),
                    null,
                    SettingDouble(settings, "max_percent"),
                    h != null ? h.GetState_MinPercent() : null,
                    null,
                    h != null ? h.GetState_MaxPercent() : null));
                break;
            }
            case TRuleKind.eRule_MaxMinHeight:
            {
                var ht = existing as IPCB_MaxMinHeightConstraint;
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "height",
                    SettingDouble(settings, "min_height"),
                    SettingDouble(settings, "preferred_height"),
                    SettingDouble(settings, "max_height"),
                    ht != null ? Lengths.FromCoord(ht.GetState_MinHeight(), unit) : null,
                    ht != null ? Lengths.FromCoord(ht.GetState_PreferedHeight(), unit) : null,
                    ht != null ? Lengths.FromCoord(ht.GetState_MaxHeight(), unit) : null));
                break;
            }
            case TRuleKind.eRule_MaxMinLength:
            {
                var ml = existing as IPCB_MaxMinLengthConstraint;
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "length",
                    SettingDouble(settings, "min_length"),
                    null,
                    SettingDouble(settings, "max_length"),
                    ml != null ? Lengths.FromCoord(ml.GetState_MinLimit(), unit) : null,
                    null,
                    ml != null ? Lengths.FromCoord(ml.GetState_MaxLimit(), unit) : null));
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "delay",
                    SettingDouble(settings, "min_delay"),
                    null,
                    SettingDouble(settings, "max_delay"),
                    ml != null ? ml.GetState_MinDelay() : null,
                    null,
                    ml != null ? ml.GetState_MaxDelay() : null));
                break;
            }
            case TRuleKind.eRule_RoutingCornerStyle:
            {
                var rc = existing as IPCB_RoutingCornerStyleRule;
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "setback",
                    SettingDouble(settings, "min_setback"),
                    null,
                    SettingDouble(settings, "max_setback"),
                    rc != null ? Lengths.FromCoord(rc.GetState_MinSetBack(), unit) : null,
                    null,
                    rc != null ? Lengths.FromCoord(rc.GetState_MaxSetBack(), unit) : null));
                break;
            }
            case TRuleKind.eRule_MaxMinImpedance:
            {
                var imp = existing as IPCB_RuleMaxMinImpedance;
                problems.AddRange(RuleNames.ValidateMergedOrderedBounds(
                    "impedance",
                    SettingDouble(settings, "min_impedance"),
                    null,
                    SettingDouble(settings, "max_impedance"),
                    imp != null ? imp.GetState_Minimum() : null,
                    null,
                    imp != null ? imp.GetState_Maximum() : null));
                break;
            }
        }
    }

    private static void CheckTopLevelCoord(JsonElement spec, string field, LengthUnit unit, List<string> problems)
    {
        if (ObjectEdits.Number(spec, field) is double v && double.IsFinite(v) && v >= 0)
        {
            CheckCoordValue(v, unit, "rule." + field, problems);
        }
    }

    private static void CheckItemCoord(JsonElement item, string field, string label, LengthUnit unit, List<string> problems)
    {
        if (ObjectEdits.Number(item, field) is double v && double.IsFinite(v) && v >= 0)
        {
            CheckCoordValue(v, unit, label, problems);
        }
    }

    private static void CheckCoordValue(double value, LengthUnit unit, string field, List<string> problems)
    {
        try
        {
            _ = Lengths.ToCoord(value, unit);
        }
        catch (OverflowException)
        {
            problems.Add(field + " exceeds Altium's 32-bit coordinate range.");
        }
    }

    // -----------------------------------------------------------------------
    // Apply (write typed fields, per-layer values, matrices, settings, raw_parameters)
    // -----------------------------------------------------------------------

    internal static void Apply(LiveBoard live, IPCB_Rule rule, JsonElement spec, LengthUnit unit, List<string> notes)
    {
        // 1. Apply raw_parameters FIRST so explicit typed fields take precedence if both are supplied.
        if (spec.TryGetProperty("raw_parameters", out JsonElement rpEl) && rpEl.ValueKind == JsonValueKind.Object)
        {
            Dictionary<string, string> patch = ReadRawParametersPatch(rpEl);
            if (patch.Count > 0)
            {
                string? existingRaw = AltiumSdkCompat.TryExportRuleParameters(rule);
                if (string.IsNullOrEmpty(existingRaw))
                {
                    throw OperationException.BadInput("Altium did not return existing parameter state for rule " + SchEdit.Quote(rule.GetState_Name() ?? string.Empty) + "; refusing raw_parameters merge to avoid clearing untouched fields.");
                }

                string merged = RuleParameters.Merge(existingRaw, patch, out List<string> probs);
                if (probs.Count > 0)
                {
                    throw SchEdit.Refused(probs);
                }

                if (!AltiumSdkCompat.TryImportRuleParameters(rule, merged))
                {
                    notes.Add("Warning: Import_FromParameters did not accept raw_parameters on rule " + SchEdit.Quote(rule.GetState_Name() ?? string.Empty) + ".");
                }
            }
        }

        // Re-apply common metadata fields after Import_FromParameters so explicit spec values always win.
        if (ObjectEdits.Text(spec, "name") is string rawName && rawName.Trim() is { Length: > 0 } name) rule.SetState_Name(name);
        if (ObjectEdits.Text(spec, "scope1") is string s1) rule.SetState_Scope1Expression(s1);
        if (ObjectEdits.Text(spec, "scope2") is string s2) rule.SetState_Scope2Expression(s2);
        if (ObjectEdits.Flag(spec, "enabled") is bool en) rule.SetState_Enabled(en);
        if (ObjectEdits.Flag(spec, "drc_enabled") is bool drc) rule.SetState_DRCEnabled(drc);
        if (ObjectEdits.Text(spec, "comment") is string comment) rule.SetState_Comment(comment);
        if (ObjectEdits.Text(spec, "net_scope") is string ns && PcbRulesAndDrc.TryParseNetScope(ns, out TNetScope nsEnum))
        {
            rule.SetState_NetScope(nsEnum);
        }

        if (ObjectEdits.Text(spec, "layer_kind") is string lk && TryParseRuleLayerKind(lk, out TRuleLayerKind lkEnum))
        {
            rule.SetState_LayerKind(lkEnum);
        }

        bool hasSettings = spec.TryGetProperty("settings", out JsonElement settings) && settings.ValueKind == JsonValueKind.Object;

        // 2. Core routing & clearance rules
        if (rule is IPCB_ClearanceConstraint clearance)
        {
            if (ObjectEdits.Number(spec, "clearance") is double gap) clearance.SetState_Gap(Lengths.ToCoord(gap, unit));
            if (hasSettings)
            {
                if (SettingBool(settings, "ignore_pad_to_pad") is bool ipp) clearance.SetState_IgnorePadToPad(ipp);
                if (SettingBool(settings, "is_matrix") is bool im) clearance.SetState_IsMatrix(im);
            }

            if (spec.TryGetProperty("clearance_matrix", out JsonElement cmEl) && cmEl.ValueKind == JsonValueKind.Array)
            {
                clearance.SetState_IsMatrix(true);
                foreach (JsonElement cell in cmEl.EnumerateArray())
                {
                    if (TryParseClearanceObject(ObjectEdits.Text(cell, "object1"), out TObjectClearanceId o1) &&
                        TryParseClearanceObject(ObjectEdits.Text(cell, "object2"), out TObjectClearanceId o2) &&
                        ObjectEdits.Number(cell, "clearance") is double val)
                    {
                        clearance.SetClearance(o1, o2, Lengths.ToCoord(val, unit));
                    }
                }
            }
        }
        else if (rule is IPCB_PowerPlaneClearanceRule planeCl)
        {
            double? clVal = ObjectEdits.Number(spec, "clearance") ?? (hasSettings ? SettingDouble(settings, "clearance") : null);
            if (clVal is double pGap) planeCl.SetState_Clearance(Lengths.ToCoord(pGap, unit));
        }

        if (rule is IPCB_MaxMinWidthConstraint width)
        {
            IPCB_LayerStack_V7 stack = live.Board.GetState_LayerStack_V7();
            if (ObjectEdits.Number(spec, "min_width") is double minW)
            {
                int c = Lengths.ToCoord(minW, unit);
                AltiumSdkCompat.TrySetWidthMinLimit(width, c);
                for (IPCB_LayerObject_V7? l = stack.FirstLayer(); l != null; l = stack.NextLayer(l)) width.SetState_MinWidth(l.V7_LayerID(), c);
            }

            if (ObjectEdits.Number(spec, "preferred_width") is double prefW)
            {
                int c = Lengths.ToCoord(prefW, unit);
                AltiumSdkCompat.TrySetWidthPreferredLimit(width, c);
                for (IPCB_LayerObject_V7? l = stack.FirstLayer(); l != null; l = stack.NextLayer(l)) width.SetState_FavoredWidth(l.V7_LayerID(), c);
            }

            if (ObjectEdits.Number(spec, "max_width") is double maxW)
            {
                int c = Lengths.ToCoord(maxW, unit);
                AltiumSdkCompat.TrySetWidthMaxLimit(width, c);
                for (IPCB_LayerObject_V7? l = stack.FirstLayer(); l != null; l = stack.NextLayer(l)) width.SetState_MaxWidth(l.V7_LayerID(), c);
            }

            if (spec.TryGetProperty("layer_values", out JsonElement lvEl) && lvEl.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement item in lvEl.EnumerateArray())
                {
                    if (ResolveSignalLayer(live, ObjectEdits.Text(item, "layer")) is TV7_Layer lid)
                    {
                        if (ObjectEdits.Number(item, "min_width") is double lwMin) width.SetState_MinWidth(lid, Lengths.ToCoord(lwMin, unit));
                        if (ObjectEdits.Number(item, "preferred_width") is double lwPref) width.SetState_FavoredWidth(lid, Lengths.ToCoord(lwPref, unit));
                        if (ObjectEdits.Number(item, "max_width") is double lwMax) width.SetState_MaxWidth(lid, Lengths.ToCoord(lwMax, unit));
                    }
                }
            }

            if (hasSettings)
            {
                if (SettingBool(settings, "impedance_driven") is bool idrv) width.SetState_ImpedanceDriven(idrv);
                if (SettingString(settings, "impedance_profile_id") is string pid) width.SetState_ImpedanceProfileId(pid);
                if (SettingDouble(settings, "min_impedance") is double minZ) width.SetState_MinImpedance(minZ);
                if (SettingDouble(settings, "preferred_impedance") is double prefZ) width.SetState_FavoredImpedance(prefZ);
                if (SettingDouble(settings, "max_impedance") is double maxZ) width.SetState_MaxImpedance(maxZ);
                if (SettingBool(settings, "check_connected_copper") is bool ccc) width.SetState_CheckConnectedCopper(ccc);
            }
        }

        if (rule is IPCB_RoutingViaStyleRule via)
        {
            if (ObjectEdits.Number(spec, "min_hole") is double minH) via.SetState_MinHoleWidth(Lengths.ToCoord(minH, unit));
            if (ObjectEdits.Number(spec, "preferred_hole") is double prefH) via.SetState_PreferedHoleWidth(Lengths.ToCoord(prefH, unit));
            if (ObjectEdits.Number(spec, "max_hole") is double maxH) via.SetState_MaxHoleWidth(Lengths.ToCoord(maxH, unit));
            if (ObjectEdits.Number(spec, "min_diameter") is double minD) via.SetState_MinWidth(Lengths.ToCoord(minD, unit));
            if (ObjectEdits.Number(spec, "preferred_diameter") is double prefD) via.SetState_PreferedWidth(Lengths.ToCoord(prefD, unit));
            if (ObjectEdits.Number(spec, "max_diameter") is double maxD) via.SetState_MaxWidth(Lengths.ToCoord(maxD, unit));
            if (hasSettings)
            {
                if (SettingString(settings, "via_style") is string vs && TryParseViaStyle(vs, out TRouteVia rv)) via.SetState_ViaStyle(rv);
                if (SettingBool(settings, "use_via_templates") is bool uvt) via.SetState_UseViaTemplates(uvt);
            }
        }

        if (rule is IPCB_DifferentialPairsRoutingRule diff)
        {
            IPCB_LayerStack_V7 stack = live.Board.GetState_LayerStack_V7();
            for (IPCB_LayerObject_V7? l = stack.FirstLayer(); l != null; l = stack.NextLayer(l))
            {
                TV7_Layer lid = l.V7_LayerID();
                if (ObjectEdits.Number(spec, "min_gap") is double minG) diff.SetState_MinGap(lid, Lengths.ToCoord(minG, unit));
                if (ObjectEdits.Number(spec, "preferred_gap") is double prefG) diff.SetState_PreferedGap(lid, Lengths.ToCoord(prefG, unit));
                if (ObjectEdits.Number(spec, "max_gap") is double maxG) diff.SetState_MaxGap(lid, Lengths.ToCoord(maxG, unit));
                if (ObjectEdits.Number(spec, "min_width") is double minW) diff.SetState_MinWidth(lid, Lengths.ToCoord(minW, unit));
                if (ObjectEdits.Number(spec, "preferred_width") is double prefW) diff.SetState_PreferedWidth(lid, Lengths.ToCoord(prefW, unit));
                if (ObjectEdits.Number(spec, "max_width") is double maxW) diff.SetState_MaxWidth(lid, Lengths.ToCoord(maxW, unit));
            }

            if (spec.TryGetProperty("layer_values", out JsonElement lvEl) && lvEl.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement item in lvEl.EnumerateArray())
                {
                    if (ResolveSignalLayer(live, ObjectEdits.Text(item, "layer")) is TV7_Layer lid)
                    {
                        if (ObjectEdits.Number(item, "min_gap") is double lgMin) diff.SetState_MinGap(lid, Lengths.ToCoord(lgMin, unit));
                        if (ObjectEdits.Number(item, "preferred_gap") is double lgPref) diff.SetState_PreferedGap(lid, Lengths.ToCoord(lgPref, unit));
                        if (ObjectEdits.Number(item, "max_gap") is double lgMax) diff.SetState_MaxGap(lid, Lengths.ToCoord(lgMax, unit));
                        if (ObjectEdits.Number(item, "min_width") is double lwMin) diff.SetState_MinWidth(lid, Lengths.ToCoord(lwMin, unit));
                        if (ObjectEdits.Number(item, "preferred_width") is double lwPref) diff.SetState_PreferedWidth(lid, Lengths.ToCoord(lwPref, unit));
                        if (ObjectEdits.Number(item, "max_width") is double lwMax) diff.SetState_MaxWidth(lid, Lengths.ToCoord(lwMax, unit));
                    }
                }
            }

            if (hasSettings)
            {
                if (SettingDouble(settings, "max_uncoupled_length") is double mul) diff.SetState_MaxUncoupledLength(Lengths.ToCoord(mul, unit));
                if (SettingBool(settings, "impedance_driven") is bool idrv) diff.SetState_ImpedanceDriven(idrv);
                if (SettingString(settings, "impedance_profile_id") is string pid) diff.SetState_ImpedanceProfileId(pid);
                if (SettingDouble(settings, "min_impedance") is double minZ) diff.SetState_MinImpedance(minZ);
                if (SettingDouble(settings, "preferred_impedance") is double prefZ) diff.SetState_FavoredImpedance(prefZ);
                if (SettingDouble(settings, "max_impedance") is double maxZ) diff.SetState_MaxImpedance(maxZ);
            }
        }

        // 3. Routing layers
        if (rule is IPCB_RoutingLayersRule routingLayers &&
            spec.TryGetProperty("routing_layers", out JsonElement rlEl) && rlEl.ValueKind == JsonValueKind.Object)
        {
            foreach (JsonProperty prop in rlEl.EnumerateObject())
            {
                if (ResolveSignalLayer(live, prop.Name) is TV7_Layer lid && (prop.Value.ValueKind == JsonValueKind.True || prop.Value.ValueKind == JsonValueKind.False))
                {
                    routingLayers.SetState_RoutingLayers(lid, prop.Value.GetBoolean());
                }
            }
        }

        // 4. Board outline clearance (top-level clearance + optional matrix)
        if (rule is IPCB_BoardOutlineClearanceConstraint bo)
        {
            double? clVal = ObjectEdits.Number(spec, "clearance") ?? (hasSettings ? SettingDouble(settings, "clearance") : null);
            if (clVal is double bg) bo.SetState_Gap(Lengths.ToCoord(bg, unit));
            if (spec.TryGetProperty("clearance_matrix", out JsonElement cmEl) && cmEl.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement cell in cmEl.EnumerateArray())
                {
                    if (TryParseClearanceObject(ObjectEdits.Text(cell, "object1"), out TObjectClearanceId o1) &&
                        TryParseClearanceObject(ObjectEdits.Text(cell, "object2"), out TObjectClearanceId o2) &&
                        ObjectEdits.Number(cell, "clearance") is double val)
                    {
                        bo.SetClearance(o1, o2, Lengths.ToCoord(val, unit));
                    }
                }
            }
        }

        // 5. Hole-to-hole, silkscreen, Z-axis clearance also accept top-level clearance shorthand
        if (rule is IPCB_HoleToHoleClearanceRule h2h)
        {
            double? clVal = ObjectEdits.Number(spec, "clearance") ?? (hasSettings ? SettingDouble(settings, "clearance") : null);
            if (clVal is double g) h2h.SetState_Gap(Lengths.ToCoord(g, unit));
            if (hasSettings && SettingBool(settings, "allow_stacked_micro_vias") is bool smv) h2h.SetState_AllowStackedMicroVias(smv);
        }

        if (rule is IPCB_SilkToSolderMaskClearanceRule s2m)
        {
            double? clVal = ObjectEdits.Number(spec, "clearance") ?? (hasSettings ? SettingDouble(settings, "clearance") : null);
            if (clVal is double g) s2m.SetState_SilkToMaskGap(Lengths.ToCoord(g, unit));
            if (hasSettings && SettingBool(settings, "clearance_to_exposed_copper") is bool ec) s2m.SetState_IsClearanceToExposedCopper(ec);
        }

        if (rule is IPCB_SilkToSilkClearanceRule s2s)
        {
            double? clVal = ObjectEdits.Number(spec, "clearance") ?? (hasSettings ? SettingDouble(settings, "clearance") : null);
            if (clVal is double g) s2s.SetState_SilkToSilkClearance(Lengths.ToCoord(g, unit));
        }

        if (AltiumSdkCompat.IsZAxisClearanceRule(rule))
        {
            double? clVal = ObjectEdits.Number(spec, "clearance") ?? (hasSettings ? SettingDouble(settings, "clearance") : null);
            if (clVal is double g) AltiumSdkCompat.TrySetZAxisClearance(rule, Lengths.ToCoord(g, unit));
        }

        if (rule is IPCB_MaxMinHoleSizeConstraint hsz)
        {
            double? minH = ObjectEdits.Number(spec, "min_hole") ?? (hasSettings ? SettingDouble(settings, "min_hole") : null);
            double? maxH = ObjectEdits.Number(spec, "max_hole") ?? (hasSettings ? SettingDouble(settings, "max_hole") : null);
            if (minH is double mn) hsz.SetState_MinLimit(Lengths.ToCoord(mn, unit));
            if (maxH is double mx) hsz.SetState_MaxLimit(Lengths.ToCoord(mx, unit));
            if (hasSettings)
            {
                if (SettingBool(settings, "absolute_values") is bool av) hsz.SetState_AbsoluteValues(av);
                if (SettingDouble(settings, "min_percent") is double mnp) hsz.SetState_MinPercent(mnp);
                if (SettingDouble(settings, "max_percent") is double mxp) hsz.SetState_MaxPercent(mxp);
            }
        }

        if (!hasSettings)
        {
            return;
        }

        // 6. All remaining typed settings codecs
        ApplyTypedSettings(rule, settings, unit, notes);
    }

    private static void ApplyTypedSettings(IPCB_Rule rule, JsonElement s, LengthUnit unit, List<string> notes)
    {
        if (rule is IPCB_PolygonConnectStyleRule poly)
        {
            if (SettingString(s, "connect_style") is string cs && TryParsePlaneConnectStyle(cs, out TPlaneConnectStyle pcs)) poly.SetState_ConnectStyle(pcs);
            if (SettingDouble(s, "relief_air_gap") is double rag) poly.SetState_ReliefAirGap(Lengths.ToCoord(rag, unit));
            if (SettingDouble(s, "relief_conductor_width") is double rcw) poly.SetState_ReliefConductorWidth(Lengths.ToCoord(rcw, unit));
            if (SettingInt(s, "relief_entries") is int re) poly.SetState_ReliefEntries(re);
            if (SettingString(s, "relief_angle") is string ra && TryParsePolygonReliefAngle(ra, out TPolygonReliefAngle pra)) poly.SetState_PolygonReliefAngle(pra);
            if (SettingBool(s, "conductor_by_pad_edge") is bool cbpe) poly.SetState_ConductorByPadEdge(cbpe);
            if (SettingBool(s, "enable_min_distance") is bool emd) poly.SetState_EnableMinDistance(emd);
            if (SettingDouble(s, "min_distance") is double md) poly.SetState_MinDistance(Lengths.ToCoord(md, unit));

            if (SettingBool(s, "same_pad_and_via_params") == true)
            {
                TPlaneConnectStyle topStyle = poly.GetState_ConnectStyle();
                int topGap = poly.GetState_ReliefAirGap_IPCB_PolygonConnectStyleRule();
                int topWidth = poly.GetState_ReliefConductorWidth_IPCB_PolygonConnectStyleRule();
                int topEntries = poly.GetState_ReliefEntries_IPCB_PolygonConnectStyleRule();
                TPolygonReliefAngle topAngle = poly.GetState_PolygonReliefAngle();
                bool topByEdge = poly.GetState_ConductorByPadEdge();
                bool topEnMinDist = poly.GetState_EnableMinDistance();
                int topMinDist = poly.GetState_MinDistance();
                foreach (TPolygonConnectPrimitiveType pt in new[] { TPolygonConnectPrimitiveType.ePolyTHPad, TPolygonConnectPrimitiveType.ePolySMDPad, TPolygonConnectPrimitiveType.ePolyVia })
                {
                    poly.SetState_ConnectStyleByType(pt, topStyle);
                    poly.SetState_ReliefAirGapByType(pt, topGap);
                    poly.SetState_ReliefConductorWidthByType(pt, topWidth);
                    poly.SetState_ReliefEntriesByType(pt, topEntries);
                    poly.SetState_PolygonReliefAngleByType(pt, topAngle);
                    poly.SetState_ConductorByPadEdgeByType(pt, topByEdge);
                    poly.SetState_EnableMinDistanceByType(pt, topEnMinDist);
                    poly.SetState_MinDistanceByType(pt, topMinDist);
                }
            }

            ApplyPolygonConnectByType(poly, s, unit, "th_pad_", TPolygonConnectPrimitiveType.ePolyTHPad);
            ApplyPolygonConnectByType(poly, s, unit, "smd_pad_", TPolygonConnectPrimitiveType.ePolySMDPad);
            ApplyPolygonConnectByType(poly, s, unit, "via_", TPolygonConnectPrimitiveType.ePolyVia);
        }
        else if (rule is IPCB_PowerPlaneConnectStyleRule pp)
        {
            if (SettingString(s, "connect_style") is string cs && TryParsePlaneConnectStyle(cs, out TPlaneConnectStyle pcs)) pp.SetState_PlaneConnectStyle(pcs);
            if (SettingDouble(s, "relief_air_gap") is double rag) pp.SetState_ReliefAirGap(Lengths.ToCoord(rag, unit));
            if (SettingDouble(s, "relief_conductor_width") is double rcw) pp.SetState_ReliefConductorWidth(Lengths.ToCoord(rcw, unit));
            if (SettingInt(s, "relief_entries") is int re) pp.SetState_ReliefEntries(re);
            if (SettingDouble(s, "relief_expansion") is double rex) pp.SetState_ReliefExpansion(Lengths.ToCoord(rex, unit));

            if (SettingBool(s, "same_pad_and_via_params") == true)
            {
                TPlaneConnectStyle topStyle = pp.GetState_PlaneConnectStyle();
                int topGap = pp.GetState_ReliefAirGap_IPCB_PowerPlaneConnectStyleRule();
                int topWidth = pp.GetState_ReliefConductorWidth_IPCB_PowerPlaneConnectStyleRule();
                int topEntries = pp.GetState_ReliefEntries_IPCB_PowerPlaneConnectStyleRule();
                int topExp = pp.GetState_ReliefExpansion();
                foreach (TPlaneConnectPrimitiveType pt in new[] { TPlaneConnectPrimitiveType.ePlanePad, TPlaneConnectPrimitiveType.ePlaneVia })
                {
                    pp.SetState_PlaneConnectStyleByType(pt, topStyle);
                    pp.SetState_ReliefAirGapByType(pt, topGap);
                    pp.SetState_ReliefConductorWidthByType(pt, topWidth);
                    pp.SetState_ReliefEntriesByType(pt, topEntries);
                    pp.SetState_ReliefExpansionByType(pt, topExp);
                }
            }

            ApplyPlaneConnectByType(pp, s, unit, "pad_", TPlaneConnectPrimitiveType.ePlanePad);
            ApplyPlaneConnectByType(pp, s, unit, "via_", TPlaneConnectPrimitiveType.ePlaneVia);
        }
        else if (rule is IPCB_SolderMaskExpansionRule sm)
        {
            if (SettingDouble(s, "expansion") is double exp) sm.SetState_Expansion(Lengths.ToCoord(exp, unit));
            if (SettingDouble(s, "expansion_bottom") is double expB) sm.SetState_ExpansionBottom(Lengths.ToCoord(expB, unit));
            if (SettingBool(s, "use_separate_expansions") is bool sep) sm.SetState_UseSeparateExpansions(sep);
            if (SettingBool(s, "from_hole_edge") is bool fhe) sm.SetState_FromHoleEdge(fhe);
            if (SettingBool(s, "tenting_top") is bool tt) sm.SetState_IsTenting_Top_IPCB_SolderMaskExpansionRule(tt);
            if (SettingBool(s, "tenting_bottom") is bool tb) sm.SetState_IsTenting_Bottom_IPCB_SolderMaskExpansionRule(tb);
        }
        else if (rule is IPCB_PasteMaskExpansionRule pm)
        {
            if (SettingDouble(s, "expansion") is double exp) pm.SetState_Expansion(Lengths.ToCoord(exp, unit));
            if (SettingDouble(s, "percent") is double pct) pm.SetState_Percent(pct);
            if (SettingBool(s, "use_percent") is bool up) pm.SetState_UsePercent(up);
            if (SettingBool(s, "use_paste") is bool upa) pm.SetState_UsePaste(upa);
            if (SettingBool(s, "th_pad_use_top_paste") is bool ttp) pm.SetState_THPadUseTopPaste(ttp);
            if (SettingBool(s, "th_pad_use_bottom_paste") is bool tbp) pm.SetState_THPadUseBottomPaste(tbp);
        }
        else if (rule is IPCB_MinimumAnnularRing ar)
        {
            if (SettingDouble(s, "min_annular_ring") is double v) ar.SetState_Minimum(Lengths.ToCoord(v, unit));
        }
        else if (rule is IPCB_MinimumSolderMaskSliverRule sl)
        {
            if (SettingDouble(s, "min_solder_mask_sliver") is double v) sl.SetState_MinSolderMaskSliver(Lengths.ToCoord(v, unit));
        }
        else if (rule is IPCB_AcuteAngle aa)
        {
            if (SettingDouble(s, "min_angle") is double a) aa.SetState_Minimum(a);
            if (SettingBool(s, "check_tracks_only") is bool t) aa.SetState_CheckTracksOnly(t);
        }
        else if (rule is IPCB_CreepageRule cr)
        {
            if (SettingDouble(s, "check_distance") is double d) cr.SetState_CheckDistance(Lengths.ToCoord(d, unit));
            if (SettingBool(s, "apply_to_polygon_pour") is bool p) cr.SetState_ApplyToPolygonPour(p);
            if (SettingBool(s, "ignore_internal_layers") is bool il) cr.SetState_IgnoreInternalLayers(il);
        }
        else if (rule is IPCB_BackDrillingRule bd)
        {
            if (SettingDouble(s, "max_stub_length") is double ms) bd.SetState_MaxStubLength(Lengths.ToCoord(ms, unit));
            if (SettingDouble(s, "oversize") is double os) bd.SetState_BackDrillOverSize(Lengths.ToCoord(os, unit));
            if (SettingDouble(s, "oversize_pos_tol") is double pt) bd.SetState_BackDrillOverSizePositiveTolerance(Lengths.ToCoord(pt, unit));
            if (SettingDouble(s, "oversize_neg_tol") is double nt) bd.SetState_BackDrillOverSizeNegativeTolerance(Lengths.ToCoord(nt, unit));
            if (SettingBool(s, "use_top_layer") is bool ut) bd.SetState_UseTopLayer(ut);
            if (SettingBool(s, "use_bottom_layer") is bool ub) bd.SetState_UseBottomLayer(ub);
        }
        else if (rule is IPCB_LayerPairsRule lp)
        {
            if (SettingBool(s, "enforce_layer_pairs") is bool e) lp.SetState_EnforceLayerPairs(e);
        }
        else if (rule is IPCB_RoutingCornerStyleRule rc)
        {
            if (SettingString(s, "style") is string st && TryParseCornerStyle(st, out TCornerStyle cs)) rc.SetState_Style(cs);
            if (SettingDouble(s, "min_setback") is double mn) rc.SetState_MinSetBack(Lengths.ToCoord(mn, unit));
            if (SettingDouble(s, "max_setback") is double mx) rc.SetState_MaxSetBack(Lengths.ToCoord(mx, unit));
        }
        else if (rule is IPCB_RoutingTopologyRule rt)
        {
            if (SettingString(s, "topology") is string tp && TryParseNetTopology(tp, out RT_PCB.TNetTopology nt)) rt.SetState_Topology(nt);
        }
        else if (rule is IPCB_RoutingPriorityRule rp)
        {
            if (SettingInt(s, "routing_priority") is int p) rp.SetState_RoutingPriority(p);
        }
        else if (rule is IPCB_MatchedNetLengthsConstraint ml)
        {
            if (SettingDouble(s, "tolerance") is double tol) ml.SetState_Tolerance(Lengths.ToCoord(tol, unit));
            if (SettingDouble(s, "delay_tolerance") is double dtol) ml.SetState_DelayTolerance(dtol);
            if (SettingBool(s, "use_delay_units") is bool udu) ml.SetState_UseDelayUnits(udu);
            if (SettingDouble(s, "amplitude") is double amp) ml.SetState_Amplitude(Lengths.ToCoord(amp, unit));
            if (SettingDouble(s, "gap") is double g) ml.SetState_Gap(Lengths.ToCoord(g, unit));
            if (SettingString(s, "style") is string st && TryParseLengthenerStyle(st, out TLengthenerStyle ls)) ml.SetState_Style(ls);
            if (SettingBool(s, "phase_matching") is bool phaseMatch) ml.SetState_PhaseMatching(phaseMatch);
            if (SettingDouble(s, "phase_tolerance") is double pt) ml.SetState_PhaseTolerance(Lengths.ToCoord(pt, unit));
            if (SettingDouble(s, "phase_delay_tolerance") is double pdt) ml.SetState_PhaseDelayTolerance(pdt);
            if (SettingDouble(s, "phase_distance") is double pd) ml.SetState_PhaseDistance(Lengths.ToCoord(pd, unit));
            if (SettingString(s, "target_source_name") is string tsn) ml.SetState_TargetSourceName(tsn);
            if (SettingBool(s, "check_nets_in_diff_pair") is bool cnd) ml.Set_CheckNetsInDiffPair(cnd);
            if (SettingBool(s, "check_diff_pair_vs_diff_pair") is bool cdd) ml.Set_CheckDiffPairVsDiffPair(cdd);
            if (SettingBool(s, "check_between_xsignals") is bool cbx) ml.Set_CheckBetweenXSignals(cbx);
            if (SettingBool(s, "check_other_electrical_objects") is bool coe) ml.Set_CheckOtherElectricalObjects(coe);
        }
        else if (rule is IPCB_MaxMinLengthConstraint mml)
        {
            if (SettingDouble(s, "min_length") is double mn) mml.SetState_MinLimit(Lengths.ToCoord(mn, unit));
            if (SettingDouble(s, "max_length") is double mx) mml.SetState_MaxLimit(Lengths.ToCoord(mx, unit));
            if (SettingDouble(s, "min_delay") is double mnd) mml.SetState_MinDelay(mnd);
            if (SettingDouble(s, "max_delay") is double mxd) mml.SetState_MaxDelay(mxd);
            if (SettingBool(s, "use_delay_units") is bool udu) mml.SetState_UseDelayUnits(udu);
        }
        else if (rule is IPCB_ReturnPathRule ret)
        {
            if (SettingDouble(s, "gap_limit") is double gl) ret.SetState_GapLimit(Lengths.ToCoord(gl, unit));
            if (SettingString(s, "impedance_profile_id") is string pid) ret.SetState_ImpedanceProfileId(pid);
            if (SettingDouble(s, "max_stitch_via_distance") is double msv) ret.SetState_MaxStitchViaDistance(Lengths.ToCoord(msv, unit));
            if (SettingBool(s, "max_stitch_via_distance_enabled") is bool msve) ret.SetState_MaxStitchViaDistanceEnabled(msve);
            if (SettingBool(s, "use_anti_pads") is bool uap) ret.SetState_UseAntiPads(uap);
            if (SettingString(s, "reference_net") is string rn && !AltiumSdkCompat.TrySetReturnPathReferenceNet(ret, rn))
            {
                notes.Add("Warning: settings.reference_net requires Altium Designer 26.12+ and was ignored on this version.");
            }

            if (SettingString(s, "reference_net_kind") is string rnk)
            {
                string c = RuleNames.CanonicalReferenceNetKind(rnk);
                if (c.Length > 0 && !AltiumSdkCompat.TrySetReturnPathReferenceNetKind(ret, c))
                {
                    notes.Add("Warning: settings.reference_net_kind requires Altium Designer 26.12+ and was ignored on this version.");
                }
            }
        }
        else if (rule is IPCB_ParallelSegmentConstraint ps)
        {
            if (SettingDouble(s, "gap") is double g) ps.SetState_Gap(Lengths.ToCoord(g, unit));
            if (SettingDouble(s, "limit") is double l) ps.SetState_Limit(Lengths.ToCoord(l, unit));
        }
        else if (rule is IPCB_DaisyChainStubLengthConstraint dc)
        {
            if (SettingDouble(s, "limit") is double l) dc.SetState_Limit(Lengths.ToCoord(l, unit));
        }
        else if (rule is IPCB_RuleMaxMinImpedance imp)
        {
            if (SettingDouble(s, "min_impedance") is double mn) imp.SetState_Minimum(mn);
            if (SettingDouble(s, "max_impedance") is double mx) imp.SetState_Maximum(mx);
        }
        else if (rule is IPCB_SMDNeckDownConstraint nd)
        {
            if (SettingDouble(s, "percent") is double pct) nd.SetState_Percent(pct);
        }
        else if (rule is IPCB_SMDPADEntryConstraint pe)
        {
            if (SettingBool(s, "can_side") is bool cs) pe.SetState_Can_Side(cs);
            if (SettingBool(s, "can_corner") is bool cc) pe.SetState_Can_Corner(cc);
            if (SettingBool(s, "can_any_angle") is bool ca) pe.SetState_Can_AnyAngle(ca);
            if (SettingBool(s, "can_ignore_first_corner") is bool ci) pe.SetState_Can_IgnoreFirstCorner(ci);
        }
        else if (rule is IPCB_SMDToCornerConstraint sc)
        {
            if (SettingDouble(s, "distance") is double d) sc.SetState_Distance(Lengths.ToCoord(d, unit));
        }
        else if (rule is IPCB_SMDToPlaneConstraint sp)
        {
            if (SettingDouble(s, "distance") is double d) sp.SetState_Distance(Lengths.ToCoord(d, unit));
        }
        else if (rule is IPCB_ViasUnderSMDConstraint vu)
        {
            if (SettingBool(s, "allowed") is bool a) vu.SetState_Allowed(a);
        }
        else if (rule is IPCB_MaximumViaCountRule mvc)
        {
            if (SettingInt(s, "limit") is int l) mvc.SetState_Limit(l);
        }
        else if (rule is IPCB_ShortCircuitConstraint sh)
        {
            if (SettingBool(s, "allowed") is bool a) sh.SetState_Allowed(a);
        }
        else if (rule is IPCB_BrokenNetRule bn)
        {
            if (SettingBool(s, "check_bad_connections") is bool cbc) bn.SetState_CheckBadConnections(cbc);
            if (SettingBool(s, "highlight_polygons") is bool hp) bn.SetState_HighlightPolygons(hp);
        }
        else if (rule is IPCB_CheckNetAntennaeRule na)
        {
            if (SettingDouble(s, "tolerance") is double t) na.SetState_NetAntennaeTolerance(Lengths.ToCoord(t, unit));
        }
        else if (rule is IPCB_ModifiedPolygonRule mp)
        {
            if (SettingBool(s, "allow_modified") is bool am) mp.SetState_AllowModified(am);
            if (SettingBool(s, "allow_shelved") is bool asv) mp.SetState_AllowShelved(asv);
        }
        else if (rule is IPCB_ComponentClearanceConstraint cc)
        {
            if (SettingDouble(s, "gap") is double g) cc.SetState_Gap(Lengths.ToCoord(g, unit));
            if (SettingDouble(s, "vertical_gap") is double vg) cc.SetState_VerticalGap(Lengths.ToCoord(vg, unit));
            if (SettingDouble(s, "horizontal_gap") is double hg && !AltiumSdkCompat.TrySetComponentClearanceHorizontalGap(cc, Lengths.ToCoord(hg, unit)))
            {
                notes.Add("Warning: settings.horizontal_gap requires Altium Designer 26.1+ and was ignored on this version.");
            }
            if (SettingString(s, "collision_check_mode") is string ccm && TryParseCollisionMode(ccm, out TComponentCollisionCheckMode mode)) cc.SetState_CollisionCheckMode(mode);
            if (SettingBool(s, "check_component_boundary") is bool cb) cc.SetState_CheckComponentBoundary(cb);
            if (SettingBool(s, "do_not_check_without_3d_body") is bool dnc) cc.SetState_DoNotCheckWithout3DBody(dnc);
            if (SettingBool(s, "show_distances") is bool sd) cc.SetState_ShowDistances(sd);
        }
        else if (rule is IPCB_MaxMinHeightConstraint ht)
        {
            if (SettingDouble(s, "min_height") is double mn) ht.SetState_MinHeight(Lengths.ToCoord(mn, unit));
            if (SettingDouble(s, "preferred_height") is double pr) ht.SetState_PreferedHeight(Lengths.ToCoord(pr, unit));
            if (SettingDouble(s, "max_height") is double mx) ht.SetState_MaxHeight(Lengths.ToCoord(mx, unit));
        }
        else if (rule is IPCB_ComponentRotationsRule rot)
        {
            if (SettingInt(s, "allowed_rotations") is int r) rot.SetState_AllowedRotations(r);
        }
        else if (rule is IPCB_FanoutControlRule fo)
        {
            if (SettingString(s, "fanout_style") is string fs && TryParseFanoutStyle(fs, out TFanoutStyle fse)) fo.SetState_FanoutStyle(fse);
            if (SettingString(s, "fanout_direction") is string fd && TryParseFanoutDirection(fd, out TFanoutDirection fde)) fo.SetState_FanoutDirection(fde);
            if (SettingString(s, "bga_fanout_direction") is string bfd && TryParseBgaFanoutDirection(bfd, out TBGAFanoutDirection bfde)) fo.SetState_BGAFanoutDirection(bfde);
            if (SettingString(s, "bga_fanout_via_mode") is string bvm && TryParseBgaFanoutViaMode(bvm, out TBGAFanoutViaMode bvme)) fo.SetState_BGAFanoutViaMode(bvme);
            if (SettingDouble(s, "via_grid") is double vg) fo.SetState_ViaGrid(Lengths.ToCoord(vg, unit));
        }
        else if (rule is IPCB_RuleSupplyNets sn)
        {
            if (SettingDouble(s, "voltage") is double v) sn.SetState_Voltage(v);
        }
        else if (rule is IPCB_RuleFlightTime_RisingEdge ftr)
        {
            if (SettingDouble(s, "max_flight_time") is double v) ftr.SetState_MaximumFlightTime(v);
        }
        else if (rule is IPCB_RuleFlightTime_FallingEdge ftf)
        {
            if (SettingDouble(s, "max_flight_time") is double v) ftf.SetState_MaximumFlightTime(v);
        }
        else if (rule is IPCB_RuleMaxSlopeRisingEdge msr)
        {
            if (SettingDouble(s, "max_slope") is double v) msr.SetState_MaxSlope(v);
        }
        else if (rule is IPCB_RuleMaxSlopeFallingEdge msf)
        {
            if (SettingDouble(s, "max_slope") is double v) msf.SetState_MaxSlope(v);
        }
        else if (rule is IPCB_RuleMinSignalTopValue stv)
        {
            if (SettingDouble(s, "minimum") is double v) stv.SetState_Minimum(v);
        }
        else if (rule is IPCB_RuleMaxSignalBaseValue sbv)
        {
            if (SettingDouble(s, "maximum") is double v) sbv.SetState_Maximum(v);
        }
        else if (rule is IPCB_MaxOvershootRise orr)
        {
            if (SettingDouble(s, "maximum") is double v) orr.SetState_Maximum(v);
        }
        else if (rule is IPCB_MaxOvershootFall orf)
        {
            if (SettingDouble(s, "maximum") is double v) orf.SetState_Maximum(v);
        }
        else if (rule is IPCB_MaxUndershootRise urr)
        {
            if (SettingDouble(s, "maximum") is double v) urr.SetState_Maximum(v);
        }
        else if (rule is IPCB_MaxUndershootFall urf)
        {
            if (SettingDouble(s, "maximum") is double v) urf.SetState_Maximum(v);
        }
    }

    private static void ApplyPolygonConnectByType(IPCB_PolygonConnectStyleRule poly, JsonElement s, LengthUnit unit, string prefix, TPolygonConnectPrimitiveType ptype)
    {
        if (SettingString(s, prefix + "connect_style") is string cs && TryParsePlaneConnectStyle(cs, out TPlaneConnectStyle pcs)) poly.SetState_ConnectStyleByType(ptype, pcs);
        if (SettingDouble(s, prefix + "relief_air_gap") is double rag) poly.SetState_ReliefAirGapByType(ptype, Lengths.ToCoord(rag, unit));
        if (SettingDouble(s, prefix + "relief_conductor_width") is double rcw) poly.SetState_ReliefConductorWidthByType(ptype, Lengths.ToCoord(rcw, unit));
        if (SettingInt(s, prefix + "relief_entries") is int re) poly.SetState_ReliefEntriesByType(ptype, re);
        if (SettingString(s, prefix + "relief_angle") is string ra && TryParsePolygonReliefAngle(ra, out TPolygonReliefAngle pra)) poly.SetState_PolygonReliefAngleByType(ptype, pra);
    }

    private static void ApplyPlaneConnectByType(IPCB_PowerPlaneConnectStyleRule pp, JsonElement s, LengthUnit unit, string prefix, TPlaneConnectPrimitiveType ptype)
    {
        if (SettingString(s, prefix + "connect_style") is string cs && TryParsePlaneConnectStyle(cs, out TPlaneConnectStyle pcs)) pp.SetState_PlaneConnectStyleByType(ptype, pcs);
        if (SettingDouble(s, prefix + "relief_air_gap") is double rag) pp.SetState_ReliefAirGapByType(ptype, Lengths.ToCoord(rag, unit));
        if (SettingDouble(s, prefix + "relief_conductor_width") is double rcw) pp.SetState_ReliefConductorWidthByType(ptype, Lengths.ToCoord(rcw, unit));
        if (SettingInt(s, prefix + "relief_entries") is int re) pp.SetState_ReliefEntriesByType(ptype, re);
        if (SettingDouble(s, prefix + "relief_expansion") is double rex) pp.SetState_ReliefExpansionByType(ptype, Lengths.ToCoord(rex, unit));
    }

    // -----------------------------------------------------------------------
    // Readback (emit typed fields, layer_values, clearance_matrix, settings, raw_parameters)
    // -----------------------------------------------------------------------

    internal static void WriteRuleFields(Utf8JsonWriter json, LiveBoard live, IPCB_Rule rule, TV7_Layer topLayer, LengthUnit unit, bool includeRawParameters)
    {
        var settings = new Dictionary<string, object>(StringComparer.Ordinal);

        if (rule is IPCB_ClearanceConstraint cl)
        {
            double gap = Lengths.FromCoord(cl.GetState_Gap(), unit);
            json.WriteNumber("clearance", gap);
            settings["ignore_pad_to_pad"] = cl.GetState_IgnorePadToPad();
            bool isMatrix = cl.GetState_IsMatrix();
            settings["is_matrix"] = isMatrix;
            if (isMatrix)
            {
                WriteClearanceMatrix(json, (a, b) => cl.GetClearance(a, b), unit, defaultGapCoord: cl.GetState_Gap());
            }
        }
        else if (rule is IPCB_PowerPlaneClearanceRule pcl)
        {
            json.WriteNumber("clearance", Lengths.FromCoord(pcl.GetState_Clearance(), unit));
        }
        else if (rule is IPCB_HoleToHoleClearanceRule h2h)
        {
            json.WriteNumber("clearance", Lengths.FromCoord(h2h.GetState_Gap(), unit));
            settings["allow_stacked_micro_vias"] = h2h.GetState_AllowStackedMicroVias();
        }
        else if (rule is IPCB_BoardOutlineClearanceConstraint bo)
        {
            json.WriteNumber("clearance", Lengths.FromCoord(bo.GetState_Gap(), unit));
            WriteClearanceMatrix(json, (a, b) => bo.GetClearance(a, b), unit, defaultGapCoord: bo.GetState_Gap());
        }
        else if (rule is IPCB_SilkToSolderMaskClearanceRule s2m)
        {
            json.WriteNumber("clearance", Lengths.FromCoord(s2m.GetState_SilkToMaskGap(), unit));
            settings["clearance_to_exposed_copper"] = s2m.GetState_IsClearanceToExposedCopper();
        }
        else if (rule is IPCB_SilkToSilkClearanceRule s2s)
        {
            json.WriteNumber("clearance", Lengths.FromCoord(s2s.GetState_SilkToSilkClearance(), unit));
        }
        else if (AltiumSdkCompat.TryGetZAxisClearance(rule, out int zClearance))
        {
            json.WriteNumber("clearance", Lengths.FromCoord(zClearance, unit));
        }

        if (rule is IPCB_MaxMinWidthConstraint w)
        {
            json.WriteNumber("min_width", Lengths.FromCoord(AltiumSdkCompat.GetWidthMinLimit(w, topLayer), unit));
            json.WriteNumber("preferred_width", Lengths.FromCoord(AltiumSdkCompat.GetWidthPreferredLimit(w, topLayer), unit));
            json.WriteNumber("max_width", Lengths.FromCoord(AltiumSdkCompat.GetWidthMaxLimit(w, topLayer), unit));

            json.WriteStartArray("layer_values");
            foreach ((string tok, TV7_Layer lid) in EnumerateSignalLayers(live))
            {
                json.WriteStartObject();
                json.WriteString("layer", tok);
                json.WriteNumber("min_width", Lengths.FromCoord(w.GetState_MinWidth(lid), unit));
                json.WriteNumber("preferred_width", Lengths.FromCoord(w.GetState_FavoredWidth(lid), unit));
                json.WriteNumber("max_width", Lengths.FromCoord(w.GetState_MaxWidth(lid), unit));
                json.WriteEndObject();
            }

            json.WriteEndArray();

            settings["impedance_driven"] = w.GetState_ImpedanceDriven();
            string profId = w.GetState_ImpedanceProfileId() ?? string.Empty;
            if (profId.Length > 0) settings["impedance_profile_id"] = profId;
            settings["min_impedance"] = Math.Round(w.GetState_MinImpedance(), 4);
            settings["preferred_impedance"] = Math.Round(w.GetState_FavoredImpedance(), 4);
            settings["max_impedance"] = Math.Round(w.GetState_MaxImpedance(), 4);
            settings["check_connected_copper"] = w.GetState_CheckConnectedCopper();
        }

        if (rule is IPCB_RoutingViaStyleRule v)
        {
            json.WriteNumber("min_hole", Lengths.FromCoord(v.GetState_MinHoleWidth(), unit));
            json.WriteNumber("preferred_hole", Lengths.FromCoord(v.GetState_PreferedHoleWidth(), unit));
            json.WriteNumber("max_hole", Lengths.FromCoord(v.GetState_MaxHoleWidth(), unit));
            json.WriteNumber("min_diameter", Lengths.FromCoord(v.GetState_MinWidth(), unit));
            json.WriteNumber("preferred_diameter", Lengths.FromCoord(v.GetState_PreferedWidth(), unit));
            json.WriteNumber("max_diameter", Lengths.FromCoord(v.GetState_MaxWidth(), unit));
            settings["via_style"] = RuleNames.CanonicalViaStyle(v.GetState_ViaStyle().ToString());
            settings["use_via_templates"] = v.GetState_UseViaTemplates();
            int tCount = v.GetViaTemplateCount();
            if (tCount > 0)
            {
                var names = new List<string>();
                for (int i = 0; i < tCount; i++)
                {
                    string tn = v.GetViaTemplate(i)?.GetState_TemplateName() ?? string.Empty;
                    if (tn.Length > 0) names.Add(tn);
                }

                if (names.Count > 0) settings["via_templates"] = string.Join(", ", names);
            }
        }

        if (rule is IPCB_DifferentialPairsRoutingRule dp)
        {
            json.WriteNumber("min_gap", Lengths.FromCoord(dp.GetState_MinGap(topLayer), unit));
            json.WriteNumber("preferred_gap", Lengths.FromCoord(dp.GetState_PreferedGap(topLayer), unit));
            json.WriteNumber("max_gap", Lengths.FromCoord(dp.GetState_MaxGap(topLayer), unit));
            json.WriteNumber("min_width", Lengths.FromCoord(dp.GetState_MinWidth(topLayer), unit));
            json.WriteNumber("preferred_width", Lengths.FromCoord(dp.GetState_PreferedWidth(topLayer), unit));
            json.WriteNumber("max_width", Lengths.FromCoord(dp.GetState_MaxWidth(topLayer), unit));

            json.WriteStartArray("layer_values");
            foreach ((string tok, TV7_Layer lid) in EnumerateSignalLayers(live))
            {
                json.WriteStartObject();
                json.WriteString("layer", tok);
                json.WriteNumber("min_width", Lengths.FromCoord(dp.GetState_MinWidth(lid), unit));
                json.WriteNumber("preferred_width", Lengths.FromCoord(dp.GetState_PreferedWidth(lid), unit));
                json.WriteNumber("max_width", Lengths.FromCoord(dp.GetState_MaxWidth(lid), unit));
                json.WriteNumber("min_gap", Lengths.FromCoord(dp.GetState_MinGap(lid), unit));
                json.WriteNumber("preferred_gap", Lengths.FromCoord(dp.GetState_PreferedGap(lid), unit));
                json.WriteNumber("max_gap", Lengths.FromCoord(dp.GetState_MaxGap(lid), unit));
                json.WriteEndObject();
            }

            json.WriteEndArray();

            settings["max_uncoupled_length"] = Lengths.FromCoord(dp.GetState_MaxUncoupledLength(), unit);
            settings["impedance_driven"] = dp.GetState_ImpedanceDriven();
            string profId = dp.GetState_ImpedanceProfileId() ?? string.Empty;
            if (profId.Length > 0) settings["impedance_profile_id"] = profId;
            settings["min_impedance"] = Math.Round(dp.GetState_MinImpedance(), 4);
            settings["preferred_impedance"] = Math.Round(dp.GetState_FavoredImpedance(), 4);
            settings["max_impedance"] = Math.Round(dp.GetState_MaxImpedance(), 4);
        }

        if (rule is IPCB_MaxMinHoleSizeConstraint hsz)
        {
            json.WriteNumber("min_hole", Lengths.FromCoord(hsz.GetState_MinLimit(), unit));
            json.WriteNumber("max_hole", Lengths.FromCoord(hsz.GetState_MaxLimit(), unit));
            settings["absolute_values"] = hsz.GetState_AbsoluteValues();
            settings["min_percent"] = Math.Round(hsz.GetState_MinPercent(), 4);
            settings["max_percent"] = Math.Round(hsz.GetState_MaxPercent(), 4);
        }

        if (rule is IPCB_RoutingLayersRule rlr)
        {
            json.WriteStartObject("routing_layers");
            foreach ((string tok, TV7_Layer lid) in EnumerateSignalLayers(live))
            {
                json.WriteBoolean(tok, rlr.GetState_RoutingLayers(lid));
            }

            json.WriteEndObject();
        }

        CollectTypedSettings(rule, unit, settings);

        if (settings.Count > 0)
        {
            json.WriteStartObject("settings");
            foreach (KeyValuePair<string, object> kv in settings)
            {
                switch (kv.Value)
                {
                    case bool b: json.WriteBoolean(kv.Key, b); break;
                    case int i: json.WriteNumber(kv.Key, i); break;
                    case double d:
                        if (double.IsFinite(d)) json.WriteNumber(kv.Key, d);
                        break;
                    case string s: json.WriteString(kv.Key, s); break;
                }
            }

            json.WriteEndObject();
        }

        if (includeRawParameters || !HasTypedCodec(rule))
        {
            string? raw = AltiumSdkCompat.TryExportRuleParameters(rule);
            Dictionary<string, string> parsed = RuleParameters.Parse(raw);
            if (parsed.Count > 0)
            {
                json.WriteStartObject("raw_parameters");
                foreach (KeyValuePair<string, string> kv in parsed)
                {
                    json.WriteString(kv.Key, kv.Value);
                }

                json.WriteEndObject();
            }
        }
    }

    private static void CollectTypedSettings(IPCB_Rule rule, LengthUnit unit, Dictionary<string, object> s)
    {
        if (rule is IPCB_PolygonConnectStyleRule poly)
        {
            s["connect_style"] = RuleNames.CanonicalPlaneConnectStyle(poly.GetState_ConnectStyle().ToString());
            s["relief_air_gap"] = Lengths.FromCoord(poly.GetState_ReliefAirGap_IPCB_PolygonConnectStyleRule(), unit);
            s["relief_conductor_width"] = Lengths.FromCoord(poly.GetState_ReliefConductorWidth_IPCB_PolygonConnectStyleRule(), unit);
            s["relief_entries"] = poly.GetState_ReliefEntries_IPCB_PolygonConnectStyleRule();
            s["relief_angle"] = RuleNames.CanonicalPolygonReliefAngle(poly.GetState_PolygonReliefAngle().ToString());
            s["conductor_by_pad_edge"] = poly.GetState_ConductorByPadEdge();
            s["enable_min_distance"] = poly.GetState_EnableMinDistance();
            s["min_distance"] = Lengths.FromCoord(poly.GetState_MinDistance(), unit);
            s["same_pad_and_via_params"] = poly.GetState_SamePadAndViaParams();
            if (!poly.GetState_SamePadAndViaParams())
            {
                CollectPolygonConnectByType(poly, unit, s, "th_pad_", TPolygonConnectPrimitiveType.ePolyTHPad);
                CollectPolygonConnectByType(poly, unit, s, "smd_pad_", TPolygonConnectPrimitiveType.ePolySMDPad);
                CollectPolygonConnectByType(poly, unit, s, "via_", TPolygonConnectPrimitiveType.ePolyVia);
            }
        }
        else if (rule is IPCB_PowerPlaneConnectStyleRule pp)
        {
            s["connect_style"] = RuleNames.CanonicalPlaneConnectStyle(pp.GetState_PlaneConnectStyle().ToString());
            s["relief_air_gap"] = Lengths.FromCoord(pp.GetState_ReliefAirGap_IPCB_PowerPlaneConnectStyleRule(), unit);
            s["relief_conductor_width"] = Lengths.FromCoord(pp.GetState_ReliefConductorWidth_IPCB_PowerPlaneConnectStyleRule(), unit);
            s["relief_entries"] = pp.GetState_ReliefEntries_IPCB_PowerPlaneConnectStyleRule();
            s["relief_expansion"] = Lengths.FromCoord(pp.GetState_ReliefExpansion(), unit);
            s["same_pad_and_via_params"] = pp.GetState_SamePadAndViaParams();
            if (!pp.GetState_SamePadAndViaParams())
            {
                CollectPlaneConnectByType(pp, unit, s, "pad_", TPlaneConnectPrimitiveType.ePlanePad);
                CollectPlaneConnectByType(pp, unit, s, "via_", TPlaneConnectPrimitiveType.ePlaneVia);
            }
        }
        else if (rule is IPCB_SolderMaskExpansionRule sm)
        {
            s["expansion"] = Lengths.FromCoord(sm.GetState_Expansion(), unit);
            s["expansion_bottom"] = Lengths.FromCoord(sm.GetState_ExpansionBottom(), unit);
            s["use_separate_expansions"] = sm.GetState_UseSeparateExpansions();
            s["from_hole_edge"] = sm.GetState_FromHoleEdge();
            s["tenting_top"] = sm.GetState_IsTenting_Top();
            s["tenting_bottom"] = sm.GetState_IsTenting_Bottom();
        }
        else if (rule is IPCB_PasteMaskExpansionRule pm)
        {
            s["expansion"] = Lengths.FromCoord(pm.GetState_Expansion(), unit);
            s["percent"] = Math.Round(pm.GetState_Percent(), 4);
            s["use_percent"] = pm.GetState_UsePercent();
            s["use_paste"] = pm.GetState_UsePaste();
            s["th_pad_use_top_paste"] = pm.GetState_THPadUseTopPaste();
            s["th_pad_use_bottom_paste"] = pm.GetState_THPadUseBottomPaste();
        }
        else if (rule is IPCB_MinimumAnnularRing ar)
        {
            s["min_annular_ring"] = Lengths.FromCoord(ar.GetState_Minimum(), unit);
        }
        else if (rule is IPCB_MinimumSolderMaskSliverRule sl)
        {
            s["min_solder_mask_sliver"] = Lengths.FromCoord(sl.GetState_MinSolderMaskSliver(), unit);
        }
        else if (rule is IPCB_AcuteAngle aa)
        {
            s["min_angle"] = Math.Round(aa.GetState_Minimum(), 4);
            s["check_tracks_only"] = aa.GetState_CheckTracksOnly();
        }
        else if (rule is IPCB_CreepageRule cr)
        {
            s["check_distance"] = Lengths.FromCoord(cr.GetState_CheckDistance(), unit);
            s["apply_to_polygon_pour"] = cr.GetState_ApplyToPolygonPour();
            s["ignore_internal_layers"] = cr.GetState_IgnoreInternalLayers();
        }
        else if (rule is IPCB_BackDrillingRule bd)
        {
            s["max_stub_length"] = Lengths.FromCoord(bd.GetState_MaxStubLength(), unit);
            s["oversize"] = Lengths.FromCoord(bd.GetState_BackDrillOverSize(), unit);
            s["oversize_pos_tol"] = Lengths.FromCoord(bd.GetState_BackDrillOverSizePositiveTolerance(), unit);
            s["oversize_neg_tol"] = Lengths.FromCoord(bd.GetState_BackDrillOverSizeNegativeTolerance(), unit);
            s["use_top_layer"] = bd.GetState_UseTopLayer();
            s["use_bottom_layer"] = bd.GetState_UseBottomLayer();
        }
        else if (rule is IPCB_LayerPairsRule lp)
        {
            s["enforce_layer_pairs"] = lp.GetState_EnforceLayerPairs();
        }
        else if (rule is IPCB_RoutingCornerStyleRule rc)
        {
            s["style"] = RuleNames.CanonicalCornerStyle(rc.GetState_Style().ToString());
            s["min_setback"] = Lengths.FromCoord(rc.GetState_MinSetBack(), unit);
            s["max_setback"] = Lengths.FromCoord(rc.GetState_MaxSetBack(), unit);
        }
        else if (rule is IPCB_RoutingTopologyRule rt)
        {
            s["topology"] = RuleNames.CanonicalNetTopology(rt.GetState_Topology().ToString());
        }
        else if (rule is IPCB_RoutingPriorityRule rp)
        {
            s["routing_priority"] = rp.GetState_RoutingPriority();
        }
        else if (rule is IPCB_MatchedNetLengthsConstraint ml)
        {
            s["tolerance"] = Lengths.FromCoord(ml.GetState_Tolerance(), unit);
            s["delay_tolerance"] = ml.GetState_DelayTolerance();
            s["use_delay_units"] = ml.GetState_UseDelayUnits();
            s["amplitude"] = Lengths.FromCoord(ml.GetState_Amplitude(), unit);
            s["gap"] = Lengths.FromCoord(ml.GetState_Gap(), unit);
            s["style"] = RuleNames.CanonicalLengthenerStyle(ml.GetState_Style().ToString());
            s["phase_matching"] = ml.GetState_PhaseMatching();
            s["phase_tolerance"] = Lengths.FromCoord(ml.GetState_PhaseTolerance(), unit);
            s["phase_delay_tolerance"] = ml.GetState_PhaseDelayTolerance();
            s["phase_distance"] = Lengths.FromCoord(ml.GetState_PhaseDistance(), unit);
            string targetSrc = ml.GetState_TargetSourceName() ?? string.Empty;
            if (targetSrc.Length > 0) s["target_source_name"] = targetSrc;
            s["check_nets_in_diff_pair"] = ml.Get_CheckNetsInDiffPair();
            s["check_diff_pair_vs_diff_pair"] = ml.Get_CheckDiffPairVsDiffPair();
            s["check_between_xsignals"] = ml.Get_CheckBetweenXSignals();
            s["check_other_electrical_objects"] = ml.Get_CheckOtherElectricalObjects();
        }
        else if (rule is IPCB_MaxMinLengthConstraint mml)
        {
            s["min_length"] = Lengths.FromCoord(mml.GetState_MinLimit(), unit);
            s["max_length"] = Lengths.FromCoord(mml.GetState_MaxLimit(), unit);
            s["min_delay"] = mml.GetState_MinDelay();
            s["max_delay"] = mml.GetState_MaxDelay();
            s["use_delay_units"] = mml.GetState_UseDelayUnits();
        }
        else if (rule is IPCB_ReturnPathRule ret)
        {
            s["gap_limit"] = Lengths.FromCoord(ret.GetState_GapLimit(), unit);
            string pid = ret.GetState_ImpedanceProfileId() ?? string.Empty;
            if (pid.Length > 0) s["impedance_profile_id"] = pid;
            s["max_stitch_via_distance"] = Lengths.FromCoord(ret.GetState_MaxStitchViaDistance(), unit);
            s["max_stitch_via_distance_enabled"] = ret.GetState_MaxStitchViaDistanceEnabled();
            s["use_anti_pads"] = ret.GetState_UseAntiPads();
            if (AltiumSdkCompat.TryGetReturnPathReferenceNet(ret) is string rn && rn.Length > 0) s["reference_net"] = rn;
            if (AltiumSdkCompat.TryGetReturnPathReferenceNetKind(ret) is string rnk) s["reference_net_kind"] = RuleNames.CanonicalReferenceNetKind(rnk);
        }
        else if (rule is IPCB_ParallelSegmentConstraint ps)
        {
            s["gap"] = Lengths.FromCoord(ps.GetState_Gap(), unit);
            s["limit"] = Lengths.FromCoord(ps.GetState_Limit(), unit);
        }
        else if (rule is IPCB_DaisyChainStubLengthConstraint dc)
        {
            s["limit"] = Lengths.FromCoord(dc.GetState_Limit(), unit);
        }
        else if (rule is IPCB_RuleMaxMinImpedance imp)
        {
            s["min_impedance"] = Math.Round(imp.GetState_Minimum(), 4);
            s["max_impedance"] = Math.Round(imp.GetState_Maximum(), 4);
        }
        else if (rule is IPCB_SMDNeckDownConstraint nd)
        {
            s["percent"] = Math.Round(nd.GetState_Percent(), 4);
        }
        else if (rule is IPCB_SMDPADEntryConstraint pe)
        {
            s["can_side"] = pe.GetState_Can_Side();
            s["can_corner"] = pe.GetState_Can_Corner();
            s["can_any_angle"] = pe.GetState_Can_AnyAngle();
            s["can_ignore_first_corner"] = pe.GetState_Can_IgnoreFirstCorner();
        }
        else if (rule is IPCB_SMDToCornerConstraint sc)
        {
            s["distance"] = Lengths.FromCoord(sc.GetState_Distance(), unit);
        }
        else if (rule is IPCB_SMDToPlaneConstraint sp)
        {
            s["distance"] = Lengths.FromCoord(sp.GetState_Distance(), unit);
        }
        else if (rule is IPCB_ViasUnderSMDConstraint vu)
        {
            s["allowed"] = vu.GetState_Allowed();
        }
        else if (rule is IPCB_MaximumViaCountRule mvc)
        {
            s["limit"] = mvc.GetState_Limit();
        }
        else if (rule is IPCB_ShortCircuitConstraint sh)
        {
            s["allowed"] = sh.GetState_Allowed();
        }
        else if (rule is IPCB_BrokenNetRule bn)
        {
            s["check_bad_connections"] = bn.GetState_CheckBadConnections();
            s["highlight_polygons"] = bn.GetState_HighlightPolygons();
        }
        else if (rule is IPCB_CheckNetAntennaeRule na)
        {
            s["tolerance"] = Lengths.FromCoord(na.GetState_NetAntennaeTolerance(), unit);
        }
        else if (rule is IPCB_ModifiedPolygonRule mp)
        {
            s["allow_modified"] = mp.GetState_AllowModified();
            s["allow_shelved"] = mp.GetState_AllowShelved();
        }
        else if (rule is IPCB_ComponentClearanceConstraint cc)
        {
            s["gap"] = Lengths.FromCoord(cc.GetState_Gap(), unit);
            s["vertical_gap"] = Lengths.FromCoord(cc.GetState_VerticalGap(), unit);
            if (AltiumSdkCompat.TryGetComponentClearanceHorizontalGap(cc) is int hg) s["horizontal_gap"] = Lengths.FromCoord(hg, unit);
            s["collision_check_mode"] = RuleNames.CanonicalCollisionCheckMode(cc.GetState_CollisionCheckMode().ToString());
            s["check_component_boundary"] = cc.GetState_CheckComponentBoundary();
            s["do_not_check_without_3d_body"] = cc.GetState_DoNotCheckWithout3DBody();
            s["show_distances"] = cc.GetState_ShowDistances();
        }
        else if (rule is IPCB_MaxMinHeightConstraint ht)
        {
            s["min_height"] = Lengths.FromCoord(ht.GetState_MinHeight(), unit);
            s["preferred_height"] = Lengths.FromCoord(ht.GetState_PreferedHeight(), unit);
            s["max_height"] = Lengths.FromCoord(ht.GetState_MaxHeight(), unit);
        }
        else if (rule is IPCB_ComponentRotationsRule rot)
        {
            s["allowed_rotations"] = rot.GetState_AllowedRotations();
        }
        else if (rule is IPCB_FanoutControlRule fo)
        {
            s["fanout_style"] = RuleNames.CanonicalFanoutStyle(fo.GetState_FanoutStyle().ToString());
            s["fanout_direction"] = RuleNames.CanonicalFanoutDirection(fo.GetState_FanoutDirection().ToString());
            s["bga_fanout_direction"] = RuleNames.CanonicalBgaFanoutDirection(fo.GetState_BGAFanoutDirection().ToString());
            s["bga_fanout_via_mode"] = RuleNames.CanonicalBgaFanoutViaMode(fo.GetState_BGAFanoutViaMode().ToString());
            s["via_grid"] = Lengths.FromCoord(fo.GetState_ViaGrid(), unit);
        }
        else if (rule is IPCB_RuleSupplyNets sn)
        {
            s["voltage"] = sn.GetState_Voltage();
        }
        else if (rule is IPCB_RuleFlightTime_RisingEdge ftr)
        {
            s["max_flight_time"] = ftr.GetState_MaximumFlightTime();
        }
        else if (rule is IPCB_RuleFlightTime_FallingEdge ftf)
        {
            s["max_flight_time"] = ftf.GetState_MaximumFlightTime();
        }
        else if (rule is IPCB_RuleMaxSlopeRisingEdge msr)
        {
            s["max_slope"] = msr.GetState_MaxSlope();
        }
        else if (rule is IPCB_RuleMaxSlopeFallingEdge msf)
        {
            s["max_slope"] = msf.GetState_MaxSlope();
        }
        else if (rule is IPCB_RuleMinSignalTopValue stv)
        {
            s["minimum"] = stv.GetState_Minimum();
        }
        else if (rule is IPCB_RuleMaxSignalBaseValue sbv)
        {
            s["maximum"] = sbv.GetState_Maximum();
        }
        else if (rule is IPCB_MaxOvershootRise orr)
        {
            s["maximum"] = orr.GetState_Maximum();
        }
        else if (rule is IPCB_MaxOvershootFall orf)
        {
            s["maximum"] = orf.GetState_Maximum();
        }
        else if (rule is IPCB_MaxUndershootRise urr)
        {
            s["maximum"] = urr.GetState_Maximum();
        }
        else if (rule is IPCB_MaxUndershootFall urf)
        {
            s["maximum"] = urf.GetState_Maximum();
        }
    }

    private static void CollectPolygonConnectByType(IPCB_PolygonConnectStyleRule poly, LengthUnit unit, Dictionary<string, object> s, string prefix, TPolygonConnectPrimitiveType ptype)
    {
        s[prefix + "connect_style"] = RuleNames.CanonicalPlaneConnectStyle(poly.GetState_ConnectStyleByType(ptype).ToString());
        s[prefix + "relief_air_gap"] = Lengths.FromCoord(poly.GetState_ReliefAirGapByType(ptype), unit);
        s[prefix + "relief_conductor_width"] = Lengths.FromCoord(poly.GetState_ReliefConductorWidthByType(ptype), unit);
        s[prefix + "relief_entries"] = poly.GetState_ReliefEntriesByType(ptype);
        s[prefix + "relief_angle"] = RuleNames.CanonicalPolygonReliefAngle(poly.GetState_PolygonReliefAngleByType(ptype).ToString());
    }

    private static void CollectPlaneConnectByType(IPCB_PowerPlaneConnectStyleRule pp, LengthUnit unit, Dictionary<string, object> s, string prefix, TPlaneConnectPrimitiveType ptype)
    {
        s[prefix + "connect_style"] = RuleNames.CanonicalPlaneConnectStyle(pp.GetState_PlaneConnectStyleByType(ptype).ToString());
        s[prefix + "relief_air_gap"] = Lengths.FromCoord(pp.GetState_ReliefAirGapByType(ptype), unit);
        s[prefix + "relief_conductor_width"] = Lengths.FromCoord(pp.GetState_ReliefConductorWidthByType(ptype), unit);
        s[prefix + "relief_entries"] = pp.GetState_ReliefEntriesByType(ptype);
        s[prefix + "relief_expansion"] = Lengths.FromCoord(pp.GetState_ReliefExpansionByType(ptype), unit);
    }

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    private static readonly (string Token, TObjectClearanceId Id)[] ClearanceObjects =
    {
        ("ARC", TObjectClearanceId.eObjectClearanceID_Arc),
        ("TRACK", TObjectClearanceId.eObjectClearanceID_Track),
        ("SMD_PAD", TObjectClearanceId.eObjectClearanceID_SMDPad),
        ("TH_PAD", TObjectClearanceId.eObjectClearanceID_THPad),
        ("VIA", TObjectClearanceId.eObjectClearanceID_Via),
        ("FILL", TObjectClearanceId.eObjectClearanceID_Fill),
        ("POLY", TObjectClearanceId.eObjectClearanceID_Poly),
        ("REGION", TObjectClearanceId.eObjectClearanceID_Region),
        ("TEXT", TObjectClearanceId.eObjectClearanceID_Text),
        ("HOLE", TObjectClearanceId.eObjectClearanceID_Hole),
        ("OUTLINE_EDGE", TObjectClearanceId.eObjectClearanceID_OutlineEdge),
        ("CAVITY_EDGE", TObjectClearanceId.eObjectClearanceID_CavityEdge),
        ("CUTOUT_EDGE", TObjectClearanceId.eObjectClearanceID_CutoutEdge),
        ("SPLIT_BARRIER", TObjectClearanceId.eObjectClearanceID_SplitBarrier),
        ("SPLIT_CONTINUATION", TObjectClearanceId.eObjectClearanceID_SplitContinuation),
    };

    private static void WriteClearanceMatrix(
        Utf8JsonWriter json,
        Func<TObjectClearanceId, TObjectClearanceId, int> getter,
        LengthUnit unit,
        int? defaultGapCoord = null)
    {
        var cells = new List<(string O1, string O2, double Val)>();
        for (int i = 0; i < ClearanceObjects.Length; i++)
        {
            for (int j = i; j < ClearanceObjects.Length; j++)
            {
                try
                {
                    int coord = getter(ClearanceObjects[i].Id, ClearanceObjects[j].Id);
                    if (defaultGapCoord.HasValue && coord == defaultGapCoord.Value) continue;
                    cells.Add((ClearanceObjects[i].Token, ClearanceObjects[j].Token, Lengths.FromCoord(coord, unit)));
                }
                catch
                {
                    // Some pairs are inapplicable on certain clearance subtypes.
                }
            }
        }

        if (cells.Count == 0) return;

        json.WriteStartArray("clearance_matrix");
        foreach (var c in cells)
        {
            json.WriteStartObject();
            json.WriteString("object1", c.O1);
            json.WriteString("object2", c.O2);
            json.WriteNumber("clearance", c.Val);
            json.WriteEndObject();
        }

        json.WriteEndArray();
    }

    private static List<(string Token, TV7_Layer Id)> EnumerateSignalLayers(LiveBoard live)
    {
        var list = new List<(string, TV7_Layer)>();
        IPCB_LayerStack_V7 stack = live.Board.GetState_LayerStack_V7();
        for (IPCB_LayerObject_V7? l = stack.FirstLayer(); l != null; l = stack.NextLayer(l))
        {
            TV7_Layer lid = l.V7_LayerID();
            string tok = live.LayerToken(lid);
            if (!string.IsNullOrEmpty(tok))
            {
                list.Add((tok, lid));
            }
        }

        return list;
    }

    private static TV7_Layer? ResolveSignalLayer(LiveBoard live, string? token)
    {
        if (string.IsNullOrWhiteSpace(token)) return null;
        string normalized = LayerTokens.Parse(token) ?? LayerTokens.Normalize(token);
        foreach ((string tok, TV7_Layer lid) in EnumerateSignalLayers(live))
        {
            if (string.Equals(tok, normalized, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(tok, token.Trim(), StringComparison.OrdinalIgnoreCase))
            {
                return lid;
            }
        }

        return null;
    }

    internal static Dictionary<string, string> ReadRawParametersPatch(JsonElement obj)
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (JsonProperty p in obj.EnumerateObject())
        {
            if (p.Value.ValueKind == JsonValueKind.String)
            {
                map[p.Name.Trim()] = p.Value.GetString() ?? string.Empty;
            }
        }

        return map;
    }

    private static bool TryStrictDouble(JsonElement el, out double value)
    {
        if (el.ValueKind == JsonValueKind.Number && el.TryGetDouble(out value) && double.IsFinite(value)) return true;
        if (el.ValueKind == JsonValueKind.String && double.TryParse(el.GetString(), NumberStyles.Float, CultureInfo.InvariantCulture, out value) && double.IsFinite(value)) return true;
        value = 0;
        return false;
    }

    private static bool TryStrictInt(JsonElement el, out int value)
    {
        if (el.ValueKind == JsonValueKind.Number && el.TryGetInt32(out value)) return true;
        if (el.ValueKind == JsonValueKind.String && int.TryParse(el.GetString(), NumberStyles.Integer, CultureInfo.InvariantCulture, out value)) return true;
        value = 0;
        return false;
    }

    private static bool TryStrictBool(JsonElement el, out bool value)
    {
        if (el.ValueKind == JsonValueKind.True) { value = true; return true; }
        if (el.ValueKind == JsonValueKind.False) { value = false; return true; }
        if (el.ValueKind == JsonValueKind.String && bool.TryParse(el.GetString(), out value)) return true;
        value = false;
        return false;
    }

    private static double? SettingDouble(JsonElement s, string name)
        => s.TryGetProperty(name, out JsonElement el) && TryStrictDouble(el, out double d) ? d : null;

    private static int? SettingInt(JsonElement s, string name)
        => s.TryGetProperty(name, out JsonElement el) && TryStrictInt(el, out int i) ? i : null;

    private static bool? SettingBool(JsonElement s, string name)
        => s.TryGetProperty(name, out JsonElement el) && TryStrictBool(el, out bool b) ? b : null;

    private static string? SettingString(JsonElement s, string name)
    {
        if (!s.TryGetProperty(name, out JsonElement el)) return null;
        if (el.ValueKind == JsonValueKind.String) return el.GetString();
        if (el.ValueKind == JsonValueKind.Number) return el.GetRawText();
        return null;
    }

    internal static bool TryParseRuleLayerKind(string raw, out TRuleLayerKind kind)
    {
        kind = TRuleLayerKind.eRuleLayerKind_SameLayer;
        switch (RuleNames.CanonicalRuleLayerKind(raw))
        {
            case "SAME_LAYER": kind = TRuleLayerKind.eRuleLayerKind_SameLayer; return true;
            case "ADJACENT_LAYER": kind = TRuleLayerKind.eRuleLayerKind_AdjacentLayer; return true;
            default: return false;
        }
    }

    internal static bool TryParseClearanceObject(string? raw, out TObjectClearanceId id)
    {
        id = TObjectClearanceId.eObjectClearanceID_Track;
        string canonical = RuleNames.CanonicalClearanceObject(raw);
        foreach (var entry in ClearanceObjects)
        {
            if (entry.Token == canonical)
            {
                id = entry.Id;
                return true;
            }
        }

        return false;
    }

    private static bool TryParsePlaneConnectStyle(string raw, out TPlaneConnectStyle style)
    {
        style = TPlaneConnectStyle.eReliefConnectToPlane;
        switch (RuleNames.CanonicalPlaneConnectStyle(raw))
        {
            case "RELIEF": style = TPlaneConnectStyle.eReliefConnectToPlane; return true;
            case "DIRECT": style = TPlaneConnectStyle.eDirectConnectToPlane; return true;
            case "NO_CONNECT": style = TPlaneConnectStyle.eNoConnect; return true;
            default: return false;
        }
    }

    private static bool TryParsePolygonReliefAngle(string raw, out TPolygonReliefAngle angle)
    {
        angle = TPolygonReliefAngle.ePolygonReliefAngle_45;
        switch (RuleNames.CanonicalPolygonReliefAngle(raw))
        {
            case "0": angle = TPolygonReliefAngle.ePolygonReliefAngle_0; return true;
            case "45": angle = TPolygonReliefAngle.ePolygonReliefAngle_45; return true;
            case "90": angle = TPolygonReliefAngle.ePolygonReliefAngle_90; return true;
            case "135": angle = TPolygonReliefAngle.ePolygonReliefAngle_135; return true;
            default: return false;
        }
    }

    private static bool TryParseViaStyle(string raw, out TRouteVia style)
    {
        style = TRouteVia.eViaThruHole;
        switch (RuleNames.CanonicalViaStyle(raw))
        {
            case "THRU_HOLE": style = TRouteVia.eViaThruHole; return true;
            case "BLIND_BURIED_PAIR": style = TRouteVia.eViaBlindBuriedPair; return true;
            case "BLIND_BURIED_ANY": style = TRouteVia.eViaBlindBuriedAny; return true;
            case "NONE": style = TRouteVia.eViaNone; return true;
            default: return false;
        }
    }

    private static bool TryParseCornerStyle(string raw, out TCornerStyle style)
    {
        style = TCornerStyle.eCornerStyle_45;
        switch (RuleNames.CanonicalCornerStyle(raw))
        {
            case "90": style = TCornerStyle.eCornerStyle_90; return true;
            case "45": style = TCornerStyle.eCornerStyle_45; return true;
            case "ROUND": style = TCornerStyle.eCornerStyle_Round; return true;
            default: return false;
        }
    }

    private static bool TryParseNetTopology(string raw, out RT_PCB.TNetTopology topology)
    {
        topology = RT_PCB.TNetTopology.eNetTopology_Shortest;
        switch (RuleNames.CanonicalNetTopology(raw))
        {
            case "HORIZONTAL": topology = RT_PCB.TNetTopology.eNetTopology_Horizontal; return true;
            case "VERTICAL": topology = RT_PCB.TNetTopology.eNetTopology_Vertical; return true;
            case "SHORTEST": topology = RT_PCB.TNetTopology.eNetTopology_Shortest; return true;
            case "DAISY_CHAIN_SIMPLE": topology = RT_PCB.TNetTopology.eNetTopology_DaisyChain_Simple; return true;
            case "DAISY_CHAIN_MID_DRIVEN": topology = RT_PCB.TNetTopology.eNetTopology_DaisyChain_MidDriven; return true;
            case "DAISY_CHAIN_BALANCED": topology = RT_PCB.TNetTopology.eNetTopology_DaisyChain_Balanced; return true;
            case "STARBURST": topology = RT_PCB.TNetTopology.eNetTopology_Starburst; return true;
            default: return false;
        }
    }

    private static bool TryParseCollisionMode(string raw, out TComponentCollisionCheckMode mode)
    {
        mode = TComponentCollisionCheckMode.eFullCheck;
        switch (RuleNames.CanonicalCollisionCheckMode(raw))
        {
            case "QUICK": mode = TComponentCollisionCheckMode.eQuickCheck; return true;
            case "MULTI_LAYER": mode = TComponentCollisionCheckMode.eMultiLayerCheck; return true;
            case "FULL": mode = TComponentCollisionCheckMode.eFullCheck; return true;
            case "COMPONENT_BODY": mode = TComponentCollisionCheckMode.eComponentBodyCheck; return true;
            default: return false;
        }
    }

    private static bool TryParseLengthenerStyle(string raw, out TLengthenerStyle style)
    {
        style = TLengthenerStyle.eLengthenerStyle_45;
        switch (RuleNames.CanonicalLengthenerStyle(raw))
        {
            case "90": style = TLengthenerStyle.eLengthenerStyle_90; return true;
            case "45": style = TLengthenerStyle.eLengthenerStyle_45; return true;
            case "ROUND": style = TLengthenerStyle.eLengthenerStyle_Round; return true;
            case "MITERED_90": style = TLengthenerStyle.eLengthenerStyle_Mitered90; return true;
            default: return false;
        }
    }

    private static bool TryParseFanoutStyle(string raw, out TFanoutStyle style)
    {
        style = TFanoutStyle.eFanoutStyle_Auto;
        switch (RuleNames.CanonicalFanoutStyle(raw))
        {
            case "AUTO": style = TFanoutStyle.eFanoutStyle_Auto; return true;
            case "ROWS": style = TFanoutStyle.eFanoutStyle_Rows; return true;
            case "STAGGERED": style = TFanoutStyle.eFanoutStyle_Staggered; return true;
            case "BGA": style = TFanoutStyle.eFanoutStyle_BGA; return true;
            case "UNDER_PADS": style = TFanoutStyle.eFanoutStyle_UnderPads; return true;
            default: return false;
        }
    }

    private static bool TryParseFanoutDirection(string raw, out TFanoutDirection dir)
    {
        dir = TFanoutDirection.eFanoutDirection_None;
        switch (RuleNames.CanonicalFanoutDirection(raw))
        {
            case "NONE": dir = TFanoutDirection.eFanoutDirection_None; return true;
            case "IN_ONLY": dir = TFanoutDirection.eFanoutDirection_InOnly; return true;
            case "OUT_ONLY": dir = TFanoutDirection.eFanoutDirection_OutOnly; return true;
            case "IN_THEN_OUT": dir = TFanoutDirection.eFanoutDirection_InThenOut; return true;
            case "OUT_THEN_IN": dir = TFanoutDirection.eFanoutDirection_OutThenIn; return true;
            case "ALTERNATING": dir = TFanoutDirection.eFanoutDirection_Alternating; return true;
            default: return false;
        }
    }

    private static bool TryParseBgaFanoutDirection(string raw, out TBGAFanoutDirection dir)
    {
        dir = TBGAFanoutDirection.eBGAFanoutDirection_Out;
        switch (RuleNames.CanonicalBgaFanoutDirection(raw))
        {
            case "OUT": dir = TBGAFanoutDirection.eBGAFanoutDirection_Out; return true;
            case "NE": dir = TBGAFanoutDirection.eBGAFanoutDirection_NE; return true;
            case "SE": dir = TBGAFanoutDirection.eBGAFanoutDirection_SE; return true;
            case "SW": dir = TBGAFanoutDirection.eBGAFanoutDirection_SW; return true;
            case "NW": dir = TBGAFanoutDirection.eBGAFanoutDirection_NW; return true;
            case "IN": dir = TBGAFanoutDirection.eBGAFanoutDirection_In; return true;
            default: return false;
        }
    }

    private static bool TryParseBgaFanoutViaMode(string raw, out TBGAFanoutViaMode mode)
    {
        mode = TBGAFanoutViaMode.eBGAFanoutVia_Closest;
        switch (RuleNames.CanonicalBgaFanoutViaMode(raw))
        {
            case "CLOSEST": mode = TBGAFanoutViaMode.eBGAFanoutVia_Closest; return true;
            case "CENTERED": mode = TBGAFanoutViaMode.eBGAFanoutVia_Centered; return true;
            default: return false;
        }
    }
}
