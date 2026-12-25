#nullable enable

using System.Collections.Generic;
using AgentMonkey.Core.DesignObjects;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class PcbHelpersTests
{
    [Fact]
    public void TwiceSignedArea_handles_rectangles_and_degenerate_polygons()
    {
        var rect = new List<(long, long)> { (0, 0), (100, 0), (100, 50), (0, 50) };
        Assert.Equal(10_000L, PcbHelpers.TwiceSignedArea(rect));
        Assert.True(PcbHelpers.HasNonZeroArea(rect));

        var collinear = new List<(long, long)> { (0, 0), (50, 50), (100, 100) };
        Assert.Equal(0L, PcbHelpers.TwiceSignedArea(collinear));
        Assert.False(PcbHelpers.HasNonZeroArea(collinear));

        var tooFew = new List<(long, long)> { (0, 0), (100, 0) };
        Assert.False(PcbHelpers.HasNonZeroArea(tooFew));

        const long big = 1_500_000_000L;
        var largeOriginRect = new List<(long, long)> { (big, big), (big + 1000, big), (big + 1000, big + 500), (big, big + 500) };
        Assert.Equal(1_000_000L, PcbHelpers.TwiceSignedArea(largeOriginRect));
        Assert.True(PcbHelpers.HasNonZeroArea(largeOriginRect));
    }

    [Fact]
    public void ValidateViaGeometry_enforces_positive_diameter_strictly_greater_than_hole()
    {
        Assert.Empty(PcbHelpers.ValidateViaGeometry(200_000, 100_000));
        Assert.NotEmpty(PcbHelpers.ValidateViaGeometry(100_000, 100_000));
        Assert.NotEmpty(PcbHelpers.ValidateViaGeometry(100_000, 150_000));
        Assert.NotEmpty(PcbHelpers.ValidateViaGeometry(0, 100_000));
        Assert.NotEmpty(PcbHelpers.ValidateViaGeometry(200_000, 0));
    }

    [Fact]
    public void ValidateStackupValues_validates_copper_dielectric_height_and_dk()
    {
        Assert.Empty(PcbHelpers.ValidateStackupValues(1.4, 7.1, 4.3));
        Assert.NotEmpty(PcbHelpers.ValidateStackupValues(0, null, null));
        Assert.NotEmpty(PcbHelpers.ValidateStackupValues(null, -1.0, null));
        Assert.NotEmpty(PcbHelpers.ValidateStackupValues(null, null, 0));
        Assert.NotEmpty(PcbHelpers.ValidateStackupValues(null, null, 150));
    }

    [Fact]
    public void NormalizeDeltaDegrees_returns_shortest_rotation_angle()
    {
        Assert.Equal(90.0, PcbHelpers.NormalizeDeltaDegrees(90.0, 0.0), 6);
        Assert.Equal(-90.0, PcbHelpers.NormalizeDeltaDegrees(270.0, 0.0), 6);
        Assert.Equal(20.0, PcbHelpers.NormalizeDeltaDegrees(10.0, 350.0), 6);
        Assert.Equal(180.0, PcbHelpers.NormalizeDeltaDegrees(180.0, 0.0), 6);
    }

    [Fact]
    public void ValidateMechanicalPairTarget_validates_unpair_and_mechanical_partner()
    {
        static string? Resolve(string raw) => raw.Trim().ToUpperInvariant() switch
        {
            "MECHANICAL36" or "M36" => "MECHANICAL36",
            "MECHANICAL37" or "M37" => "MECHANICAL37",
            "TOP" => "TOP",
            _ => null,
        };

        var (unpair, unpairErr) = PcbHelpers.ValidateMechanicalPairTarget("MECHANICAL36", "", Resolve);
        Assert.Null(unpairErr);
        Assert.Equal(string.Empty, unpair);

        var (paired, pairErr) = PcbHelpers.ValidateMechanicalPairTarget("MECHANICAL36", "m37", Resolve);
        Assert.Null(pairErr);
        Assert.Equal("MECHANICAL37", paired);

        var (_, selfErr) = PcbHelpers.ValidateMechanicalPairTarget("MECHANICAL36", "MECHANICAL36", Resolve);
        Assert.NotNull(selfErr);

        var (_, nonMechErr) = PcbHelpers.ValidateMechanicalPairTarget("MECHANICAL36", "TOP", Resolve);
        Assert.NotNull(nonMechErr);
    }

    [Fact]
    public void Parameter_patch_and_remove_helpers_enforce_expect_and_merge_case_insensitively()
    {
        var current = new Dictionary<string, string>(System.StringComparer.OrdinalIgnoreCase)
        {
            ["PIN1_PAD"] = "1",
            ["MPN"] = "ABC-123",
        };

        var validPatch = new Dictionary<string, string> { ["PIN1_PAD"] = "A1", ["INDUCTOR_SYMBOL"] = "TRUE" };
        var validExpect = new Dictionary<string, string> { ["PIN1_PAD"] = "1", ["INDUCTOR_SYMBOL"] = "" };
        Assert.Empty(PcbHelpers.ValidateParameterPatch(current, validPatch, validExpect, "changes[0]"));

        var wrongExpect = new Dictionary<string, string> { ["PIN1_PAD"] = "2", ["INDUCTOR_SYMBOL"] = "" };
        Assert.NotEmpty(PcbHelpers.ValidateParameterPatch(current, validPatch, wrongExpect, "changes[0]"));

        Assert.Empty(PcbHelpers.ValidateRemoveParameters(current, new[] { "pin1_pad" }, new[] { "PIN1_PAD" }, "changes[0]"));
        Assert.NotEmpty(PcbHelpers.ValidateRemoveParameters(current, new[] { "MISSING" }, new[] { "MISSING" }, "changes[0]"));

        Dictionary<string, string> merged = PcbHelpers.MergeParameterPatch(current, validPatch, new[] { "MPN" });
        Assert.Equal("A1", merged["PIN1_PAD"]);
        Assert.Equal("TRUE", merged["INDUCTOR_SYMBOL"]);
        Assert.False(merged.ContainsKey("MPN"));
    }
}
