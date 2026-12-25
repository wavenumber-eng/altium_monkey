using System.Collections.Generic;
using AgentMonkey.Core.DesignObjects;
using Xunit;

namespace AgentMonkey.Core.Tests;

public class SchematicHelpersTests
{
    [Theory]
    [InlineData("R", "R?")]
    [InlineData("R?", "R?")]
    [InlineData("R1", "R?")]
    [InlineData("U14", "U?")]
    [InlineData("SW", "SW?")]
    [InlineData("  TP3  ", "TP?")]
    [InlineData("", "U?")]
    [InlineData("???", "U?")]
    [InlineData(null, "U?")]
    public void Designator_templates_normalize_to_prefix_question_mark(string? raw, string expected)
    {
        Assert.Equal(expected, SchematicHelpers.NormalizeDesignatorTemplate(raw));
    }

    [Fact]
    public void Symbol_creation_orders_container_then_body_graphics_then_pins_then_metadata()
    {
        var kinds = new List<string> { "parameter", "pin", "rectangle", "symbol", "footprint_link", "line", "pin" };
        List<int> order = SchematicHelpers.OrderIndicesForSymbolCreation(kinds, k => k);
        Assert.Equal(new[] { 3, 2, 5, 1, 6, 0, 4 }, order);
    }

    [Theory]
    [InlineData(0, true, 0)]
    [InlineData(90, true, 90)]
    [InlineData(180, true, 180)]
    [InlineData(270, true, 270)]
    [InlineData(360, true, 0)]
    [InlineData(-90, true, 270)]
    [InlineData(45, false, 0)]
    [InlineData(double.NaN, false, 0)]
    public void Quarter_turn_validation_accepts_only_multiples_of_90(double input, bool ok, int expected)
    {
        Assert.Equal(ok, SchematicHelpers.TryQuarterTurn(input, out int normalized));
        if (ok)
        {
            Assert.Equal(expected, normalized);
        }
    }

    [Theory]
    [InlineData("eComponentKind_Standard", "STANDARD")]
    [InlineData("eComponentKind_Mechanical", "MECHANICAL")]
    [InlineData("eComponentKind_NetTie_BOM", "NET_TIE_BOM")]
    [InlineData("eComponentKind_NetTie_NoBOM", "NET_TIE_NO_BOM")]
    [InlineData("eComponentKind_Standard_NoBOM", "STANDARD_NO_BOM")]
    [InlineData("eComponentKind_Jumper", "JUMPER")]
    public void Component_kinds_normalize_to_canonical_tokens(string raw, string expected)
    {
        Assert.Equal(expected, SchematicHelpers.CanonicalComponentKind(raw));
        Assert.True(SchematicHelpers.IsValidComponentKind(expected));
    }

    [Theory]
    [InlineData("eZeroSize", "SMALLEST")]
    [InlineData("eSmall", "SMALL")]
    [InlineData("eMedium", "MEDIUM")]
    [InlineData("eLarge", "LARGE")]
    public void Line_width_sizes_normalize_to_canonical_tokens(string raw, string expected)
    {
        Assert.Equal(expected, SchematicHelpers.CanonicalLineWidthSize(raw));
        Assert.True(SchematicHelpers.IsValidLineWidthSize(expected));
    }

    [Theory]
    [InlineData("eNoSymbol", "NONE")]
    [InlineData("eDot", "DOT")]
    [InlineData("eClock", "CLOCK")]
    [InlineData("eActiveLowInput", "ACTIVE_LOW_INPUT")]
    [InlineData("eActiveLowOutput", "ACTIVE_LOW_OUTPUT")]
    public void Ieee_symbols_normalize_to_canonical_tokens(string raw, string expected)
    {
        Assert.Equal(expected, SchematicHelpers.CanonicalIeeeSymbol(raw));
    }

    [Fact]
    public void Designator_annotation_assigns_next_unused_numbers_and_detects_duplicates()
    {
        var candidates = new List<SchematicHelpers.AnnotationCandidate>
        {
            new("A.SchDoc", "1", "R1", "R_2P", 100, 500),
            new("A.SchDoc", "2", "R?", "R_2P", 200, 500),
            new("A.SchDoc", "3", "R3", "R_2P", 300, 500),
            new("A.SchDoc", "4", "R?", "R_2P", 400, 500),
            new("A.SchDoc", "5", "C1", "C_2P", 100, 400),
            new("A.SchDoc", "6", "C1", "C_2P", 200, 400),
            new("A.SchDoc", "7", "U?", "LDO", 100, 300),
        };

        var (assigned, duplicates) = SchematicHelpers.PlanDesignatorAnnotations(candidates, resetExisting: false);
        Assert.Equal(new[] { "C1" }, duplicates);
        Assert.Equal(3, assigned.Count);
        Assert.Equal("R2", assigned[0].NewDesignator);
        Assert.Equal("R4", assigned[1].NewDesignator);
        Assert.Equal("U1", assigned[2].NewDesignator);

        var (resetAssigned, resetDups) = SchematicHelpers.PlanDesignatorAnnotations(candidates, resetExisting: true);
        Assert.Empty(resetDups);
        Assert.Contains(resetAssigned, a => a.Id == "6" && a.NewDesignator == "C2");
    }
}
