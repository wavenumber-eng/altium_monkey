#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using AgentMonkey.Core.DesignObjects;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class LayerStackHelpersTests
{
    [Theory]
    [InlineData("NONE", 0, "NONE")]
    [InlineData("NoRoughness", 0, "NONE")]
    [InlineData("MODIFIED_HAMMERSTAD", 1, "MODIFIED_HAMMERSTAD")]
    [InlineData("MHammerstad", 1, "MODIFIED_HAMMERSTAD")]
    [InlineData("HURAY_SNOWBALL", 2, "HURAY_SNOWBALL")]
    [InlineData("MODIFIED_GROISS", 3, "MODIFIED_GROISS")]
    [InlineData("HEMISPHERICAL", 4, "HEMISPHERICAL")]
    [InlineData("HURAY_BRACKEN", 5, "HURAY_BRACKEN")]
    public void RoughnessModel_parses_canonical_and_alias_names(string raw, int expectedCode, string expectedName)
    {
        Assert.True(LayerStackHelpers.TryParseRoughnessModel(raw, out int code, out string canonical));
        Assert.Equal(expectedCode, code);
        Assert.Equal(expectedName, canonical);
        Assert.Equal(expectedName, LayerStackHelpers.RoughnessModelName(code));
    }

    [Fact]
    public void RoughnessModel_rejects_unknown_token()
    {
        Assert.False(LayerStackHelpers.TryParseRoughnessModel("NOT_A_MODEL", out _, out _));
        Assert.False(LayerStackHelpers.TryParseRoughnessModel("", out _, out _));
    }

    [Theory]
    [InlineData("SINGLE", 0, "SINGLE")]
    [InlineData("DIFFERENTIAL", 1, "DIFFERENTIAL")]
    [InlineData("SINGLE_COPLANAR", 2, "SINGLE_COPLANAR")]
    [InlineData("DIFFERENTIAL_COPLANAR", 3, "DIFFERENTIAL_COPLANAR")]
    public void ProfileType_parses_and_roundtrips(string raw, int expectedCode, string expectedName)
    {
        Assert.True(LayerStackHelpers.TryParseProfileType(raw, out int code, out string canonical));
        Assert.Equal(expectedCode, code);
        Assert.Equal(expectedName, canonical);
        Assert.Equal(expectedName, LayerStackHelpers.ProfileTypeName(code));
    }

    [Theory]
    [InlineData("MANUAL", 0, "MANUAL")]
    [InlineData("TRACE_WIDTH", 1, "TRACE_WIDTH")]
    [InlineData("TRACE_CLEARANCE", 2, "TRACE_CLEARANCE")]
    [InlineData("IMPEDANCE", 3, "IMPEDANCE")]
    public void CalcMode_parses_and_roundtrips(string raw, int expectedCode, string expectedName)
    {
        Assert.True(LayerStackHelpers.TryParseCalcMode(raw, out int code, out string canonical));
        Assert.Equal(expectedCode, code);
        Assert.Equal(expectedName, canonical);
        Assert.Equal(expectedName, LayerStackHelpers.CalcModeName(code));
    }

    [Theory]
    [InlineData("THRU", 0, "THRU")]
    [InlineData("BLIND", 1, "BLIND")]
    [InlineData("BURIED", 2, "BURIED")]
    [InlineData("STACKED_MICROVIA", 3, "STACKED_MICROVIA")]
    [InlineData("SKIP_MICROVIA", 4, "SKIP_MICROVIA")]
    [InlineData("BACKDRILL", 5, "BACKDRILL")]
    public void ViaSpanType_parses_including_backdrill(string raw, int expectedCode, string expectedName)
    {
        Assert.True(LayerStackHelpers.TryParseViaSpanType(raw, out int code, out string canonical));
        Assert.Equal(expectedCode, code);
        Assert.Equal(expectedName, canonical);
        Assert.Equal(expectedName, LayerStackHelpers.ViaSpanTypeName(code));
    }

    [Fact]
    public void Unit_conversions_handle_mil_mm_and_nm()
    {
        Assert.Equal(0.254, LayerStackHelpers.ToMillimeters(10.0, LengthUnit.Mil), 6);
        Assert.Equal(10.0, LayerStackHelpers.FromMillimeters(0.254, LengthUnit.Mil), 6);
        Assert.Equal(0.15, LayerStackHelpers.ToMillimeters(0.15, LengthUnit.Mm), 6);
        Assert.Equal(0.15, LayerStackHelpers.FromMillimeters(0.15, LengthUnit.Mm), 6);
        Assert.Equal(0.15, LayerStackHelpers.ToMillimeters(150_000.0, LengthUnit.Nm), 6);
        Assert.Equal(150_000.0, LayerStackHelpers.FromMillimeters(0.15, LengthUnit.Nm), 4);
    }

    [Fact]
    public void EtchFactor_maps_zero_and_null_to_positive_infinity_for_Simbeor()
    {
        Assert.True(double.IsPositiveInfinity(LayerStackHelpers.NormalizeEtchFactorForSimbeor(null)));
        Assert.True(double.IsPositiveInfinity(LayerStackHelpers.NormalizeEtchFactorForSimbeor(0.0)));
        Assert.Equal(2.5, LayerStackHelpers.NormalizeEtchFactorForSimbeor(2.5), 6);
        Assert.Throws<ArgumentOutOfRangeException>(() => LayerStackHelpers.NormalizeEtchFactorForSimbeor(-1.0));
        Assert.Throws<ArgumentOutOfRangeException>(() => LayerStackHelpers.NormalizeEtchFactorForSimbeor(double.NaN));

        Assert.Equal(0.0, LayerStackHelpers.FormatEtchFactorFromSimbeor(double.PositiveInfinity));
        Assert.Equal(2.5, LayerStackHelpers.FormatEtchFactorFromSimbeor(2.5));
    }

    [Fact]
    public void Physics_helpers_compute_speed_and_error_percent()
    {
        double? speed = LayerStackHelpers.PropagationSpeedFromDelayNsPerM(5.0);
        Assert.NotNull(speed);
        Assert.Equal(200_000_000.0, speed!.Value, 1);
        Assert.Null(LayerStackHelpers.PropagationSpeedFromDelayNsPerM(0.0));
        Assert.Null(LayerStackHelpers.PropagationSpeedFromDelayNsPerM(null));

        double? err = LayerStackHelpers.ImpedanceErrorPercent(91.8, 90.0);
        Assert.NotNull(err);
        Assert.Equal(2.0, err!.Value, 6);
        Assert.Null(LayerStackHelpers.ImpedanceErrorPercent(50.0, null));
    }

    [Fact]
    public void ClassifyTopology_formats_microstrip_coated_stripline_and_coplanar()
    {
        Assert.Equal("Single-Ended Microstrip", LayerStackHelpers.ClassifyTopology(false, true, false, false, false));
        Assert.Equal("Edge-Coupled Differential Coated Microstrip", LayerStackHelpers.ClassifyTopology(false, true, true, false, true));
        Assert.Equal("Edge-Coupled Differential Coplanar Stripline", LayerStackHelpers.ClassifyTopology(true, true, true, true, false));
    }

    [Fact]
    public void ProfileType_overload_and_invalid_tokens()
    {
        Assert.Equal("SINGLE", LayerStackHelpers.ProfileTypeName(false, false));
        Assert.Equal("DIFFERENTIAL", LayerStackHelpers.ProfileTypeName(true, false));
        Assert.Equal("SINGLE_COPLANAR", LayerStackHelpers.ProfileTypeName(false, true));
        Assert.Equal("DIFFERENTIAL_COPLANAR", LayerStackHelpers.ProfileTypeName(true, true));
        Assert.False(LayerStackHelpers.TryParseProfileType("UNKNOWN", out _, out _));
        Assert.False(LayerStackHelpers.TryParseCalcMode("UNKNOWN", out _, out _));
        Assert.False(LayerStackHelpers.TryParseViaSpanType("UNKNOWN", out _, out _));
    }

    [Theory]
    [InlineData(0, "NONE")]
    [InlineData(1, "CORE")]
    [InlineData(2, "PREPREG")]
    [InlineData(3, "SURFACE_MATERIAL")]
    [InlineData(4, "FILM")]
    [InlineData(99, "NONE")]
    public void DielectricTypeName_maps_all_known_codes(int code, string expected)
    {
        Assert.Equal(expected, LayerStackHelpers.DielectricTypeName(code));
    }

    [Theory]
    [InlineData("MIRROR_TOP_HALF_DOWN", 0, "MIRROR_TOP_HALF_DOWN")]
    [InlineData("MIRROR_BOTTOM_HALF_UP", 1, "MIRROR_BOTTOM_HALF_UP")]
    [InlineData("MIRROR_ALL_DOWN", 2, "MIRROR_ALL_DOWN")]
    [InlineData("MIRROR_ALL_UP", 3, "MIRROR_ALL_UP")]
    public void SymmetryOption_parses_and_rejects_unknown(string raw, int expectedCode, string expectedName)
    {
        Assert.True(LayerStackHelpers.TryParseSymmetryOption(raw, out int code, out string canonical));
        Assert.Equal(expectedCode, code);
        Assert.Equal(expectedName, canonical);
        Assert.False(LayerStackHelpers.TryParseSymmetryOption("BOGUS", out _, out _));
    }

    [Theory]
    [InlineData("ABOVE", 0, "ABOVE")]
    [InlineData("BELOW", 1, "BELOW")]
    public void CopperOrientation_parses_and_roundtrips(string raw, int expectedCode, string expectedName)
    {
        Assert.True(LayerStackHelpers.TryParseCopperOrientation(raw, out int code, out string canonical));
        Assert.Equal(expectedCode, code);
        Assert.Equal(expectedName, canonical);
        Assert.Equal(expectedName, LayerStackHelpers.CopperOrientationName(code));
        Assert.False(LayerStackHelpers.TryParseCopperOrientation("SIDEWAYS", out _, out _));
    }

    [Fact]
    public void ValidateEvaluateImpedanceInputs_enforces_mode_and_exclusivity_rules()
    {
        // Both document_path and custom_stackup -> error.
        List<string> both = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
            "forward", true, true, false, false, 5.0, null, null, null, null, null, null, null);
        Assert.Contains(both, p => p.Contains("exactly one", StringComparison.OrdinalIgnoreCase));

        // Neither document_path nor custom_stackup -> error.
        List<string> neither = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
            "forward", false, false, false, false, 5.0, null, null, null, null, null, null, null);
        Assert.Contains(neither, p => p.Contains("exactly one", StringComparison.OrdinalIgnoreCase));

        // Diff-pair reverse_width requires diff_pair_gap > 0 (Reviewer 1 Simbeor constraint).
        List<string> diffRevNoGap = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
            "reverse_width", true, false, true, false, null, null, null, 90.0, null, null, null, null);
        Assert.Contains(diffRevNoGap, p => p.Contains("diff_pair_gap", StringComparison.OrdinalIgnoreCase));

        // Single-ended reverse_gap refused.
        List<string> seRevGap = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
            "reverse_gap", true, false, false, false, 5.0, null, null, 50.0, null, null, null, null);
        Assert.Contains(seRevGap, p => p.Contains("is_diff_pair", StringComparison.OrdinalIgnoreCase));

        // Coplanar requires clearance_to_plane > 0.
        List<string> copNoClr = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
            "forward", true, false, false, true, 5.0, null, null, null, null, null, null, null);
        Assert.Contains(copNoClr, p => p.Contains("clearance_to_plane", StringComparison.OrdinalIgnoreCase));

        // Negative, NaN, and Infinity values rejected across numeric inputs.
        List<string> badNumerics = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
            "forward", true, false, true, true, double.NaN, -0.1, double.PositiveInfinity, 90.0, -2.0, 0.0, -0.01, double.NegativeInfinity);
        Assert.True(badNumerics.Count >= 5);

        // Unknown mode rejected.
        List<string> badMode = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
            "invalid_mode", true, false, false, false, 5.0, null, null, null, null, null, null, null);
        Assert.Contains(badMode, p => p.Contains("mode", StringComparison.OrdinalIgnoreCase));

        // Valid diff-pair forward passes.
        List<string> valid = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
            "forward", false, true, true, false, 0.15, 0.127, null, 90.0, 0.0, 1.0, 0.025, 0.015);
        Assert.Empty(valid);
    }

    [Fact]
    public void TryValidateStackupFileHeader_accepts_xml_and_rejects_binary_ole_zip_whitespace_or_missing()
    {
        string dir = Path.Combine(Path.GetTempPath(), "am-stack-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(dir);
        try
        {
            Assert.False(LayerStackHelpers.TryValidateStackupFileHeader(Path.Combine(dir, "missing.stackup"), out _));

            string emptyPath = Path.Combine(dir, "empty.stackup");
            File.WriteAllBytes(emptyPath, Array.Empty<byte>());
            Assert.False(LayerStackHelpers.TryValidateStackupFileHeader(emptyPath, out _));

            string wsPath = Path.Combine(dir, "whitespace.stackup");
            File.WriteAllText(wsPath, "   \r\n\t  ");
            Assert.False(LayerStackHelpers.TryValidateStackupFileHeader(wsPath, out _));

            string olePath = Path.Combine(dir, "ole.stackup");
            File.WriteAllBytes(olePath, new byte[] { 0xD0, 0xCF, 0x11, 0xE0, 0xA1, 0xB1, 0x1A, 0xE1 });
            Assert.False(LayerStackHelpers.TryValidateStackupFileHeader(olePath, out string? oleErr));
            Assert.Contains("OLE", oleErr!, StringComparison.OrdinalIgnoreCase);

            string zipPath = Path.Combine(dir, "archive.stackup");
            File.WriteAllBytes(zipPath, new byte[] { 0x50, 0x4B, 0x03, 0x04, 0x14, 0x00 });
            Assert.False(LayerStackHelpers.TryValidateStackupFileHeader(zipPath, out _));

            string xmlPath = Path.Combine(dir, "valid.stackup");
            LayerStackHelpers.WriteFileAtomically(xmlPath, new UTF8Encoding(true).GetBytes("<?xml version=\"1.0\"?><Stackup/>"));
            Assert.True(LayerStackHelpers.TryValidateStackupFileHeader(xmlPath, out string? xmlErr));
            Assert.Null(xmlErr);

            // Altium's native dfDefault .stackup format is UTF-8 BOM + pipe-delimited |STACKUPVERSION=1|...
            string pipePath = Path.Combine(dir, "native.stackup");
            LayerStackHelpers.WriteFileAtomically(pipePath, new UTF8Encoding(true).GetBytes("|STACKUPVERSION=1|STACKUPDOCUMENTID={0000}|"));
            Assert.True(LayerStackHelpers.TryValidateStackupFileHeader(pipePath, out string? pipeErr));
            Assert.Null(pipeErr);

            // Atomic overwrite leaves no leftover .tmp files.
            LayerStackHelpers.WriteFileAtomically(xmlPath, Encoding.UTF8.GetBytes("  <Stackup v=\"2\"/>"));
            Assert.True(LayerStackHelpers.TryValidateStackupFileHeader(xmlPath, out _));
            Assert.Empty(Directory.GetFiles(dir, "*.tmp.*"));
        }
        finally
        {
            if (Directory.Exists(dir)) Directory.Delete(dir, recursive: true);
        }
    }
}
