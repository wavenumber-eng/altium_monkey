using System;
using AgentMonkey.Core.DesignObjects;
using Xunit;

namespace AgentMonkey.Core.Tests;

public class ObjectModelTests
{
    [Theory]
    [InlineData(4_600_000, "mil", 460)]
    [InlineData(4_600_000, "mm", 11.684)]
    [InlineData(4_600_000, "nm", 11_684_000)]
    [InlineData(1, "mil", 0.0001)]
    [InlineData(1, "mm", 0.00000254)]
    [InlineData(1, "nm", 2.54)]
    [InlineData(-3, "nm", -7.62)]
    [InlineData(313_715_591, "mil", 31371.5591)]
    public void Coordinates_convert_exactly(long coord, string unit, double value)
    {
        Assert.Equal(value, Lengths.FromCoord(coord, Lengths.Parse(unit)));
    }

    [Theory]
    [InlineData(460, "mil", 4_600_000)]
    [InlineData(11.684, "mm", 4_600_000)]
    [InlineData(1, "mm", 393_701)]
    [InlineData(11_684_000, "nm", 4_600_000)]
    [InlineData(0.00004, "mil", 0)]
    [InlineData(0.00005, "mil", 1)]
    [InlineData(-0.00005, "mil", -1)]
    public void Values_snap_to_the_nearest_coordinate(double value, string unit, int coord)
    {
        Assert.Equal(coord, Lengths.ToCoord(value, Lengths.Parse(unit)));
    }

    [Fact]
    public void Every_coordinate_survives_a_round_trip_in_every_unit()
    {
        foreach (LengthUnit unit in new[] { LengthUnit.Mil, LengthUnit.Mm, LengthUnit.Nm })
        {
            foreach (int coord in new[] { 0, 1, 2, 3, 7, 49, 51, 12345, -98765, 400_000_000, int.MaxValue, int.MinValue })
            {
                Assert.Equal(coord, Lengths.ToCoord(Lengths.FromCoord(coord, unit), unit));
            }
        }
    }

    [Fact]
    public void Units_default_to_mils_and_refuse_others()
    {
        Assert.Equal(LengthUnit.Mil, Lengths.Parse(null));
        Assert.Equal(LengthUnit.Mil, Lengths.Parse(""));
        Assert.Throws<ArgumentException>(() => Lengths.Parse("inch"));
        Assert.Throws<OverflowException>(() => Lengths.ToCoord(1e9, LengthUnit.Mil));
        Assert.Throws<OverflowException>(() => Lengths.ToCoord(double.NaN, LengthUnit.Mm));
    }

    [Theory]
    [InlineData("TOP", "TOP")]
    [InlineData("Top Layer", "TOP")]
    [InlineData("toplayer", "TOP")]
    [InlineData("Bottom Layer", "BOTTOM")]
    [InlineData("Mid Layer 3", "MID3")]
    [InlineData("MID12", "MID12")]
    [InlineData("Mid Layer 126", "MID126")]
    [InlineData("Internal Plane 2", "PLANE2")]
    [InlineData("Mechanical 13", "MECHANICAL13")]
    [InlineData("Mechanical13", "MECHANICAL13")]
    [InlineData("mechanical_1024", "MECHANICAL1024")]
    [InlineData("Top Overlay", "TOPOVERLAY")]
    [InlineData("Top_Overlay", "TOPOVERLAY")]
    [InlineData("Top Solder Mask", "TOPSOLDER")]
    [InlineData("Bottom Solder", "BOTTOMSOLDER")]
    [InlineData("Keep Out Layer", "KEEPOUT")]
    [InlineData("Keep-Out Layer", "KEEPOUT")]
    [InlineData("Multi Layer", "MULTILAYER")]
    [InlineData("Multi-Layer", "MULTILAYER")]
    [InlineData("Drill Drawing", "DRILLDRAWING")]
    [InlineData("Connect Layer", "CONNECT")]
    [InlineData("CONNECT", "CONNECT")]
    public void Any_spelling_of_a_layer_gives_its_token(string text, string token)
    {
        Assert.Equal(token, LayerTokens.Parse(text));
    }

    [Theory]
    [InlineData("No Such Layer")]
    [InlineData("Mechanical 0")]
    [InlineData("Mechanical 1025")]
    [InlineData("Mid Layer 0")]
    [InlineData("Mid Layer 127")]
    [InlineData("")]
    public void A_name_that_is_no_layer_gives_none(string text)
    {
        Assert.Null(LayerTokens.Parse(text));
    }

    [Fact]
    public void Tokens_map_back_to_the_names_Altium_takes()
    {
        Assert.Equal("Top Layer", LayerTokens.AltiumName("TOP"));
        Assert.Equal("Mid Layer 3", LayerTokens.AltiumName("MID3"));
        Assert.Equal("Mid Layer 126", LayerTokens.AltiumName("MID126"));
        Assert.Equal("Internal Plane 2", LayerTokens.AltiumName("PLANE2"));
        Assert.Equal("Top Solder Mask", LayerTokens.AltiumName("TOPSOLDER"));
        Assert.Equal("Keep Out Layer", LayerTokens.AltiumName("KEEPOUT"));
        Assert.Equal("Connect Layer", LayerTokens.AltiumName("CONNECT"));
        Assert.Null(LayerTokens.AltiumName("MECHANICAL13"));
        Assert.Equal(13, LayerTokens.MechanicalNumber("MECHANICAL13"));
        Assert.Equal(0, LayerTokens.MechanicalNumber("TOP"));
    }

    [Theory]
    [InlineData(1000, 2000, 300, 0, 1300, 2000)]
    [InlineData(1000, 2000, 300, 90, 1000, 2300)]
    [InlineData(1000, 2000, 300, 180, 700, 2000)]
    [InlineData(1000, 2000, 300, 270, 1000, 1700)]
    [InlineData(1000, 2000, 300, -90, 1000, 1700)]
    public void Pin_hotspot_extends_outward_from_location_along_orientation(long x, long y, long length, int rotation, long expectedX, long expectedY)
    {
        Assert.Equal((expectedX, expectedY), PinGeometry.Hotspot(x, y, length, rotation));
    }

    [Fact]
    public void The_filter_combines_its_parts_with_and()
    {
        var pad = new ObjectRow("{A}", "pad")
        {
            Parent = "{U6}", Layer = "TOP", Net = "GND", Union = "", Bounds = new CoordBox(0, 0, 10, 10), Texts = new[] { "1" },
        };
        Assert.True(new ObjectFilter().Matches(pad));
        Assert.True(new ObjectFilter { Kinds = ObjectFilter.Names(new[] { "pad", "track" }) }.Matches(pad));
        Assert.False(new ObjectFilter { Kinds = ObjectFilter.Names(new[] { "track" }) }.Matches(pad));
        Assert.True(new ObjectFilter { Parents = ObjectFilter.Names(new[] { "{U6}" }), Layers = ObjectFilter.Names(new[] { "TOP" }) }.Matches(pad));
        Assert.False(new ObjectFilter { Parents = ObjectFilter.Names(new[] { "{U6}" }), Layers = ObjectFilter.Names(new[] { "BOTTOM" }) }.Matches(pad));
        Assert.True(new ObjectFilter { Nets = ObjectFilter.NetNames(new[] { "gnd" }) }.Matches(pad));
        Assert.False(new ObjectFilter { Unions = ObjectFilter.Names(new[] { "union:3" }) }.Matches(pad));
        Assert.True(new ObjectFilter { Area = new CoordBox(10, 10, 20, 20) }.Matches(pad));
        Assert.False(new ObjectFilter { Area = new CoordBox(11, 0, 20, 20) }.Matches(pad));
        Assert.True(new ObjectFilter { Ids = ObjectFilter.Names(new[] { "{A}" }) }.Matches(pad));
        Assert.True(new ObjectFilter { Text = "" }.Matches(pad));
        Assert.False(new ObjectFilter { Text = "U6" }.Matches(pad));
        var layer = new ObjectRow("MECHANICAL13", "layer") { Layer = "MECHANICAL13", Texts = new[] { "[13] Assembly Top" } };
        Assert.True(new ObjectFilter { Text = "assembly" }.Matches(layer));
        Assert.False(new ObjectFilter { Area = new CoordBox(0, 0, 1, 1) }.Matches(layer));
    }

    [Fact]
    public void Boxes_join_and_overlap()
    {
        CoordBox box = CoordBox.Of(10, 10, 0, 0);
        Assert.Equal(new CoordBox(0, 0, 10, 10), box);
        Assert.Equal(new CoordBox(-5, 0, 10, 12), box.Union(new CoordBox(-5, 2, 3, 12)));
        Assert.True(box.Overlaps(new CoordBox(10, 10, 11, 11)));
        Assert.False(box.Overlaps(new CoordBox(11, 0, 12, 10)));
    }
}
