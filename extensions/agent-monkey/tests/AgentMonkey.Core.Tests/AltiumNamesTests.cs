using AgentMonkey.Core.DesignObjects;
using Xunit;

namespace AgentMonkey.Core.Tests;

public class AltiumNamesTests
{
    [Theory]
    [InlineData("eRegionKind_Copper", "Copper")]
    [InlineData("eRegionKind_BoardCutout", "BoardCutout")]
    [InlineData("eRounded", "Rounded")]
    [InlineData("eRoundRectShape", "RoundRectShape")]
    [InlineData("mlAssemblyTop", "AssemblyTop")]
    [InlineData("ml3DBodyTop", "3DBodyTop")]
    [InlineData("mlUndefined", "Undefined")]
    [InlineData("element", "element")]
    [InlineData("Sheet", "Sheet")]
    public void Enum_values_lose_their_prefix(string raw, string text)
    {
        Assert.Equal(text, AltiumNames.EnumText(raw));
    }

    [Theory]
    [InlineData("AssemblyTop", "Assembly Top")]
    [InlineData("3DBodyTop", "3D Body Top")]
    [InlineData("CourtyardBottom", "Courtyard Bottom")]
    [InlineData("Sheet", "Sheet")]
    [InlineData("PCBOutline", "PCB Outline")]
    [InlineData("", "")]
    public void Joined_names_become_words(string joined, string words)
    {
        Assert.Equal(words, AltiumNames.Words(joined));
    }

    [Theory]
    [InlineData("eRounded", "CIRCLE")]
    [InlineData("eCircleShape", "CIRCLE")]
    [InlineData("eRectangular", "RECTANGLE")]
    [InlineData("eOctagonal", "OCTAGONAL")]
    [InlineData("eRoundRectShape", "ROUNDED_RECTANGLE")]
    [InlineData("eRoundedRectangular", "ROUNDED_RECTANGLE")]
    [InlineData("eCustomShape", "CUSTOM")]
    public void Pad_shapes_normalize_to_canonical_tokens(string raw, string expected)
    {
        Assert.Equal(expected, AltiumNames.CanonicalPadShape(raw));
    }

    [Theory]
    [InlineData("eRegionKind_Copper", "COPPER")]
    [InlineData("eRegionKind_BoardCutout", "BOARD_CUTOUT")]
    [InlineData("eRegionKind_Cutout", "POLYGON_CUTOUT")]
    [InlineData("eRegionKind_NamedRegion", "DASHED_OUTLINE")]
    [InlineData("eRegionKind_Cavity", "CAVITY_DEFINITION")]
    public void Region_kinds_normalize_to_canonical_tokens(string raw, string expected)
    {
        Assert.Equal(expected, AltiumNames.CanonicalRegionKind(raw));
    }

    [Theory]
    [InlineData("mlUndefined", "")]
    [InlineData("mlAssemblyTop", "ASSEMBLY_TOP")]
    [InlineData("ml3DBodyTop", "BODY_3D_TOP")]
    [InlineData("ml3DBodyBottom", "BODY_3D_BOTTOM")]
    [InlineData("mlCourtyardBottom", "COURTYARD_BOTTOM")]
    [InlineData("mlVCut", "VCUT")]
    [InlineData("mlBoardShape", "BOARD_SHAPE")]
    [InlineData("mlRouteToolPath", "ROUTE_TOOL_PATH")]
    public void Mechanical_layer_kinds_normalize_to_canonical_tokens(string raw, string expected)
    {
        Assert.Equal(expected, AltiumNames.CanonicalMechanicalKind(raw));
    }

    [Theory]
    [InlineData("eElectricInput", "INPUT")]
    [InlineData("eElectricIO", "IO")]
    [InlineData("eElectricOutput", "OUTPUT")]
    [InlineData("eElectricOpenCollector", "OPEN_COLLECTOR")]
    [InlineData("eElectricPassive", "PASSIVE")]
    [InlineData("eElectricHiZ", "HIZ")]
    [InlineData("eElectricOpenEmitter", "OPEN_EMITTER")]
    [InlineData("eElectricPower", "POWER")]
    public void Pin_electrical_types_normalize_to_canonical_tokens(string raw, string expected)
    {
        Assert.Equal(expected, AltiumNames.CanonicalPinElectrical(raw));
    }

    [Fact]
    public void Colors_convert_between_hex_and_altium_bgr()
    {
        Assert.Equal("#FF0000", AltiumNames.ColorHexFromAltium(0x000000FFu));
        Assert.Equal("#123456", AltiumNames.ColorHexFromAltium(0x00563412u));
        Assert.True(AltiumNames.TryAltiumColorFromHex("#FF0000", out uint red));
        Assert.Equal(0x000000FFu, red);
        Assert.True(AltiumNames.TryAltiumColorFromHex("#123456", out uint mixed));
        Assert.Equal(0x00563412u, mixed);
        Assert.False(AltiumNames.TryAltiumColorFromHex("FF0000", out _));
        Assert.False(AltiumNames.TryAltiumColorFromHex("#GGGGGG", out _));
    }
}
