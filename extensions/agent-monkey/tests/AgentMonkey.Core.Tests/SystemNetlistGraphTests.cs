using System.Linq;
using AgentMonkey.Core.MultiBoard;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class SystemNetlistGraphTests
{
    [Fact]
    public void Analyze_ComputesUnionFindNetsAliasMismatchesAndC0Fanout()
    {
        var modules = new[]
        {
            new SystemModuleNode("BACKPLANE", "Backplane", @"C:\Sys\Backplane.PrjPcb", "Backplane.PcbDoc", 2),
            new SystemModuleNode("SLOT1", "Card B Slot 1", @"C:\Sys\CardB.PrjPcb", "CardB.PcbDoc", 1),
            new SystemModuleNode("SLOT2", "Card B Slot 2", @"C:\Sys\CardB.PrjPcb", "CardB.PcbDoc", 1),
        };

        var connections = new[]
        {
            new SystemConnectionEdge(
                "c1",
                "CONN_S1",
                "DIRECT",
                "BACKPLANE",
                "J1",
                "SLOT1",
                "P1",
                new[]
                {
                    // Shared bus with alias mismatch (SYS-I2C-SDA vs I2C-SDA0) -> same system net across both slots
                    new SystemPinLink("BACKPLANE", "J1", "1", "SYS-I2C-SDA", "SLOT1", "P1", "1", "I2C-SDA0", "SYS_I2C_SDA"),
                    // Dedicated per-slot signal sharing one child project local net (LOCAL_CS) -> C0 fanout!
                    new SystemPinLink("BACKPLANE", "J1", "2", "SLOT1_CS_N", "SLOT1", "P1", "2", "LOCAL_CS", "NET_S1_CS"),
                }),
            new SystemConnectionEdge(
                "c2",
                "CONN_S2",
                "DIRECT",
                "BACKPLANE",
                "J2",
                "SLOT2",
                "P1",
                new[]
                {
                    new SystemPinLink("BACKPLANE", "J2", "1", "SYS-I2C-SDA", "SLOT2", "P1", "1", "I2C-SDA0", "SYS_I2C_SDA"),
                    new SystemPinLink("BACKPLANE", "J2", "2", "SLOT2_CS_N", "SLOT2", "P1", "2", "LOCAL_CS", "NET_S2_CS"),
                }),
        };

        SystemGraphAnalysis analysis = SystemNetlistGraph.Analyze(modules, connections);

        // 1. C0 shared group detected for CardB.PrjPcb
        Assert.Single(analysis.C0Groups);
        Assert.Equal("C0_CARDB", analysis.C0Groups[0].GroupId);
        Assert.Equal(new[] { "SLOT1", "SLOT2" }, analysis.C0Groups[0].Modules);

        // 2. Shared I2C bus collapsed into one system net with alias mismatch, NO C0 fanout across distinct system nets
        SystemResolvedNet i2c = Assert.Single(analysis.SystemNets, n => n.SystemNet == "SYS_I2C_SDA");
        Assert.True(i2c.HasAliasMismatch);
        Assert.False(i2c.RepeatedBoardFanout);
        Assert.Equal(3, i2c.BoardAliases.Count);

        // 3. Dedicated chip-select signals stay separate AND both flag C0 repeated-board fanout!
        SystemResolvedNet cs1 = Assert.Single(analysis.SystemNets, n => n.SystemNet == "NET_S1_CS");
        SystemResolvedNet cs2 = Assert.Single(analysis.SystemNets, n => n.SystemNet == "NET_S2_CS");
        Assert.True(cs1.RepeatedBoardFanout);
        Assert.True(cs2.RepeatedBoardFanout);
        Assert.True(cs1.HasAliasMismatch);
        Assert.Contains(analysis.Hazards, h => h.Contains("C0 repeated board group C0_CARDB"));
        Assert.Contains(analysis.Hazards, h => h.Contains("C0 repeated-board fanout"));
    }
}
