#nullable enable

using System.Linq;
using AgentMonkey.Core.DesignObjects;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class RuleNamesTests
{
    [Fact]
    public void All_69_canonical_rule_kinds_round_trip_cleanly()
    {
        Assert.Equal(69, RuleNames.AllCanonicalRuleKinds.Count);
        Assert.Equal(69, RuleNames.AllCanonicalRuleKinds.Distinct().Count());
        foreach (string kind in RuleNames.AllCanonicalRuleKinds)
        {
            Assert.Equal(kind, RuleNames.CanonicalRuleKind(kind));
            Assert.Equal(kind, RuleNames.CanonicalRuleKind(kind.ToLowerInvariant()));
            Assert.Equal(kind, RuleNames.CanonicalRuleKind("eRule_" + kind.Replace("_", string.Empty)));
        }
    }

    [Theory]
    [InlineData("eRule_Clearance", "CLEARANCE")]
    [InlineData("clearance", "CLEARANCE")]
    [InlineData("eRule_MaxMinWidth", "WIDTH")]
    [InlineData("WIDTH", "WIDTH")]
    [InlineData("eRule_RoutingViaStyle", "ROUTING_VIA_STYLE")]
    [InlineData("eRule_DifferentialPairsRouting", "DIFFERENTIAL_PAIRS_ROUTING")]
    [InlineData("diff_pair", "DIFFERENTIAL_PAIRS_ROUTING")]
    [InlineData("eRule_PowerPlaneClearance", "POWER_PLANE_CLEARANCE")]
    [InlineData("eRule_BoardOutlineClearance", "BOARD_OUTLINE_CLEARANCE")]
    [InlineData("eRule_BrokenNets", "BROKEN_NETS")]
    [InlineData("unrouted_net", "BROKEN_NETS")]
    [InlineData("eRule_SMDPADEntry", "SMD_PAD_ENTRY")]
    [InlineData("eRule_Overshoot_FallingEdge", "OVERSHOOT_FALLING_EDGE")]
    [InlineData("eRule_FlightTime_RisingEdge", "FLIGHT_TIME_RISING_EDGE")]
    [InlineData("eRule_MaxSlope_FallingEdge", "MAX_SLOPE_FALLING_EDGE")]
    [InlineData("eRule_BackDrilling", "BACK_DRILLING")]
    [InlineData("eRule_Creepage", "CREEPAGE")]
    [InlineData("eRule_ReturnPath", "RETURN_PATH")]
    [InlineData("eRule_ZAxisClearance", "Z_AXIS_CLEARANCE")]
    [InlineData("eRule_Wirebonding", "WIREBONDING")]
    [InlineData("RoutingVias", "ROUTING_VIA_STYLE")]
    [InlineData("PlaneConnect", "POWER_PLANE_CONNECT_STYLE")]
    [InlineData("PlaneClearance", "POWER_PLANE_CLEARANCE")]
    [InlineData("PolygonConnect", "POLYGON_CONNECT_STYLE")]
    [InlineData("SolderMask", "SOLDER_MASK_EXPANSION")]
    [InlineData("PasteMask", "PASTE_MASK_EXPANSION")]
    [InlineData("DiffPairsRouting", "DIFFERENTIAL_PAIRS_ROUTING")]
    [InlineData("RoutingCorners", "ROUTING_CORNER_STYLE")]
    [InlineData("Testpoint", "TEST_POINT_STYLE")]
    [InlineData("ComponentOrientations", "COMPONENT_ROTATIONS")]
    public void CanonicalRuleKind_normalizes_altium_enums_and_aliases(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalRuleKind(raw));
    }

    [Theory]
    [InlineData("eNetScope_DifferentNetsOnly", "DIFFERENT_NETS_ONLY")]
    [InlineData("same_net_only", "SAME_NET_ONLY")]
    [InlineData("eNetScope_AnyNet", "ANY_NET")]
    [InlineData("eNetScope_DifferentDiffPairsOnly", "DIFFERENT_DIFF_PAIRS_ONLY")]
    [InlineData("eNetScope_SameDiffPairOnly", "SAME_DIFF_PAIR_ONLY")]
    public void CanonicalNetScope_normalizes_enum_and_aliases(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalNetScope(raw));
    }

    [Theory]
    [InlineData("eRuleLayerKind_SameLayer", "SAME_LAYER")]
    [InlineData("adjacent", "ADJACENT_LAYER")]
    [InlineData("eRuleLayerKind_AdjacentLayer", "ADJACENT_LAYER")]
    public void CanonicalRuleLayerKind_normalizes_enum_and_aliases(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalRuleLayerKind(raw));
    }

    [Theory]
    [InlineData("eObjectClearanceID_Track", "TRACK")]
    [InlineData("eObjectClearanceID_SMDPad", "SMD_PAD")]
    [InlineData("th_pad", "TH_PAD")]
    [InlineData("polygon", "POLY")]
    [InlineData("eObjectClearanceID_OutlineEdge", "OUTLINE_EDGE")]
    [InlineData("eObjectClearanceID_SplitContinuation", "SPLIT_CONTINUATION")]
    [InlineData("bogus", "")]
    public void CanonicalClearanceObject_normalizes_all_matrix_tokens(string raw, string expected)
    {
        Assert.Equal(15, RuleNames.AllClearanceObjects.Count);
        Assert.Equal(expected, RuleNames.CanonicalClearanceObject(raw));
    }

    [Theory]
    [InlineData("eClassMemberKind_Net", "NET")]
    [InlineData("nets", "NET")]
    [InlineData("eClassMemberKind_Component", "COMPONENT")]
    [InlineData("diff_pair", "DIFFERENTIAL_PAIR")]
    [InlineData("eClassMemberKind_DifferentialPair", "DIFFERENTIAL_PAIR")]
    [InlineData("eClassMemberKind_FromTo", "FROM_TO")]
    [InlineData("eClassMemberKind_Layer", "LAYER")]
    [InlineData("eClassMemberKind_Polygon", "POLYGON")]
    [InlineData("eClassMemberKind_DesignChannel", "DESIGN_CHANNEL")]
    [InlineData("bogus", "")]
    public void CanonicalClassMemberKind_normalizes_class_kinds(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalClassMemberKind(raw));
    }

    [Theory]
    [InlineData("eReliefConnectToPlane", "RELIEF")]
    [InlineData("direct", "DIRECT")]
    [InlineData("eNoConnect", "NO_CONNECT")]
    [InlineData("eDirect", "")]
    [InlineData("invalid", "")]
    public void CanonicalPlaneConnectStyle_normalizes(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalPlaneConnectStyle(raw));
    }

    [Theory]
    [InlineData("ePolygonReliefAngle_45", "45")]
    [InlineData("90", "90")]
    [InlineData("ePolygonReliefAngle_0", "0")]
    [InlineData("135deg", "135")]
    [InlineData("60", "")]
    public void CanonicalPolygonReliefAngle_normalizes(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalPolygonReliefAngle(raw));
    }

    [Theory]
    [InlineData("eViaThruHole", "THRU_HOLE")]
    [InlineData("blind_buried_pair", "BLIND_BURIED_PAIR")]
    [InlineData("eViaBlindBuriedAny", "BLIND_BURIED_ANY")]
    [InlineData("eViaNone", "NONE")]
    public void CanonicalViaStyle_normalizes(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalViaStyle(raw));
    }

    [Theory]
    [InlineData("eCornerStyle_45", "45")]
    [InlineData("eCornerStyle_90", "90")]
    [InlineData("round", "ROUND")]
    public void CanonicalCornerStyle_normalizes(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalCornerStyle(raw));
    }

    [Theory]
    [InlineData("eNetTopology_Shortest", "SHORTEST")]
    [InlineData("eNetTopology_Starburst", "STARBURST")]
    [InlineData("horizontal", "HORIZONTAL")]
    [InlineData("eNetTopology_DaisyChain_Balanced", "DAISY_CHAIN_BALANCED")]
    public void CanonicalNetTopology_normalizes(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalNetTopology(raw));
    }

    [Theory]
    [InlineData("eFullCheck", "FULL")]
    [InlineData("eComponentBodyCheck", "COMPONENT_BODY")]
    [InlineData("quick", "QUICK")]
    [InlineData("eQuick", "")]
    public void CanonicalCollisionCheckMode_normalizes(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalCollisionCheckMode(raw));
    }

    [Theory]
    [InlineData("eLengthenerStyle_Mitered90", "MITERED_90")]
    [InlineData("eLengthenerStyle_Round", "ROUND")]
    [InlineData("45", "45")]
    public void CanonicalLengthenerStyle_normalizes(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalLengthenerStyle(raw));
    }

    [Theory]
    [InlineData("eReferenceNetKind_Net", "NET")]
    [InlineData("net_class", "NET_CLASS")]
    public void CanonicalReferenceNetKind_normalizes(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalReferenceNetKind(raw));
    }

    [Theory]
    [InlineData("eFanoutStyle_Staggered", "STAGGERED")]
    [InlineData("under_pads", "UNDER_PADS")]
    [InlineData("999", "")]
    public void CanonicalFanoutStyle_normalizes_and_rejects_numbers(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalFanoutStyle(raw));
    }

    [Theory]
    [InlineData("eFanoutDirection_InThenOut", "IN_THEN_OUT")]
    [InlineData("out_only", "OUT_ONLY")]
    [InlineData("999", "")]
    public void CanonicalFanoutDirection_normalizes_and_rejects_numbers(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalFanoutDirection(raw));
    }

    [Theory]
    [InlineData("eBGAFanoutDirection_NW", "NW")]
    [InlineData("out", "OUT")]
    [InlineData("999", "")]
    public void CanonicalBgaFanoutDirection_normalizes_and_rejects_numbers(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalBgaFanoutDirection(raw));
    }

    [Theory]
    [InlineData("eBGAFanoutVia_Centered", "CENTERED")]
    [InlineData("closest", "CLOSEST")]
    [InlineData("999", "")]
    public void CanonicalBgaFanoutViaMode_normalizes_and_rejects_numbers(string raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalBgaFanoutViaMode(raw));
    }

    [Theory]
    [InlineData("eVariation_None", "FITTED")]
    [InlineData("FITTED", "FITTED")]
    [InlineData("eVariation_NotFitted", "NOT_FITTED")]
    [InlineData("DNP", "NOT_FITTED")]
    [InlineData("eVariation_Alternate", "ALTERNATE")]
    [InlineData("", "")]
    [InlineData(null, "")]
    [InlineData("bogus", "")]
    public void CanonicalVariationKind_maps_altium_and_dnp_aliases(string? raw, string expected)
    {
        Assert.Equal(expected, RuleNames.CanonicalVariationKind(raw));
    }

    [Fact]
    public void ValidateOrderedBounds_catches_inversions_and_negatives()
    {
        Assert.Empty(RuleNames.ValidateOrderedBounds("width", 4, 6, 20));
        Assert.NotEmpty(RuleNames.ValidateOrderedBounds("width", 10, 6, 20));
        Assert.NotEmpty(RuleNames.ValidateOrderedBounds("width", 4, 25, 20));
        Assert.NotEmpty(RuleNames.ValidateOrderedBounds("width", 25, null, 20));
        Assert.NotEmpty(RuleNames.ValidateOrderedBounds("width", -1, 6, 20));
    }

    [Fact]
    public void ValidateMergedOrderedBounds_catches_partial_update_inversions_against_existing()
    {
        // Existing: min=4, pref=10, max=20. Raising min to 15 without updating pref must fail.
        Assert.NotEmpty(RuleNames.ValidateMergedOrderedBounds("width", 15, null, null, 4, 10, 20));
        // Lowering max to 8 without updating pref=10 must fail.
        Assert.NotEmpty(RuleNames.ValidateMergedOrderedBounds("width", null, null, 8, 4, 10, 20));
        // Raising min to 8 (<= pref=10) is valid.
        Assert.Empty(RuleNames.ValidateMergedOrderedBounds("width", 8, null, null, 4, 10, 20));
        // Updating all three to a valid higher band [15, 20, 30] is valid.
        Assert.Empty(RuleNames.ValidateMergedOrderedBounds("width", 15, 20, 30, 4, 10, 20));
    }
}
