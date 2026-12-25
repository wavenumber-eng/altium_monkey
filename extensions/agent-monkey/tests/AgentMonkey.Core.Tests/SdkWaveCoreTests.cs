using System;
using System.Collections.Generic;
using System.Text.Json;
using AgentMonkey.Core.Bom;
using AgentMonkey.Core.Reports;
using AgentMonkey.Core.Verification;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class SdkWaveCoreTests
{
    [Fact]
    public void SchPcbDiff_InSyncDesign_ReportsCleanSync()
    {
        var schComps = new[]
        {
            new SchPcbDiffEngine.SchComponentSnapshot("R1", "0603", "10k", "UID1", @"C:\P\Main.SchDoc"),
            new SchPcbDiffEngine.SchComponentSnapshot("U1", "SOIC-8", "LM555", "UID2", @"C:\P\Main.SchDoc"),
        };
        var pcbComps = new[]
        {
            new SchPcbDiffEngine.PcbComponentSnapshot("R1", "0603", "10k", "UID1", "{A}"),
            new SchPcbDiffEngine.PcbComponentSnapshot("U1", "SOIC-8", "LM555", "UID2", "{B}"),
        };
        var schNets = new[] { "VCC", "GND", "OUT" };
        var pcbNets = new[] { "VCC", "GND", "OUT", "No Net" };
        var schPins = new[]
        {
            new SchPcbDiffEngine.SchPinNetBinding("R1", "1", "VCC"),
            new SchPcbDiffEngine.SchPinNetBinding("R1", "2", "OUT"),
        };
        var pcbPads = new[]
        {
            new SchPcbDiffEngine.PcbPadNetBinding("R1", "1", "VCC", "{P1}"),
            new SchPcbDiffEngine.PcbPadNetBinding("R1", "2", "OUT", "{P2}"),
        };

        SchPcbDiffEngine.DiffResult result = SchPcbDiffEngine.Compare(schComps, pcbComps, schNets, pcbNets, schPins, pcbPads);

        Assert.True(result.IsInSync);
        Assert.Empty(result.ComponentDiffs);
        Assert.Empty(result.MissingNetsOnPcb);
        Assert.Empty(result.ExtraNetsOnPcb);
        Assert.Empty(result.PinNetDiffs);
    }

    [Fact]
    public void SchPcbDiff_DetectsAllMismatchCategoriesAndRendersHtmlReport()
    {
        var schComps = new[]
        {
            new SchPcbDiffEngine.SchComponentSnapshot("R1", "0603", "10k", "UID1", @"C:\P\Main.SchDoc"),
            new SchPcbDiffEngine.SchComponentSnapshot("C1", "0402", "100nF", "UID2", @"C:\P\Main.SchDoc"),
            new SchPcbDiffEngine.SchComponentSnapshot("U2", "QFN-16", "MCU", "UID3", @"C:\P\Main.SchDoc"),
        };
        var pcbComps = new[]
        {
            new SchPcbDiffEngine.PcbComponentSnapshot("R1", "0805", "4.7k", "UID1_OLD", "{A}"),
            new SchPcbDiffEngine.PcbComponentSnapshot("C1", "0402", "100nF", "UID2", "{B}"),
            new SchPcbDiffEngine.PcbComponentSnapshot("TP9", "TP_1MM", "TEST", "UID9", "{C}"),
        };
        var schNets = new[] { "VCC", "GND", "SDA" };
        var pcbNets = new[] { "VCC", "GND", "OLD_NET" };
        var schPins = new[]
        {
            new SchPcbDiffEngine.SchPinNetBinding("C1", "1", "VCC"),
            new SchPcbDiffEngine.SchPinNetBinding("C1", "2", "GND"),
        };
        var pcbPads = new[]
        {
            new SchPcbDiffEngine.PcbPadNetBinding("C1", "1", "VCC", "{P1}"),
            new SchPcbDiffEngine.PcbPadNetBinding("C1", "2", "OLD_NET", "{P2}"),
        };

        SchPcbDiffEngine.DiffResult result = SchPcbDiffEngine.Compare(schComps, pcbComps, schNets, pcbNets, schPins, pcbPads);

        Assert.False(result.IsInSync);
        Assert.Contains(result.ComponentDiffs, d => d.Kind == "missing_on_pcb" && d.Designator == "U2");
        Assert.Contains(result.ComponentDiffs, d => d.Kind == "extra_on_pcb" && d.Designator == "TP9");
        Assert.Contains(result.ComponentDiffs, d => d.Kind == "footprint_mismatch" && d.Designator == "R1");
        Assert.Contains(result.ComponentDiffs, d => d.Kind == "comment_mismatch" && d.Designator == "R1");
        Assert.Contains(result.ComponentDiffs, d => d.Kind == "unique_id_mismatch" && d.Designator == "R1");
        Assert.Equal(new[] { "SDA" }, result.MissingNetsOnPcb);
        Assert.Equal(new[] { "OLD_NET" }, result.ExtraNetsOnPcb);
        Assert.Single(result.PinNetDiffs);
        Assert.Equal("C1", result.PinNetDiffs[0].Designator);
        Assert.Equal("2", result.PinNetDiffs[0].Pin);

        string payloadJson = SchPcbDiffEngine.BuildReportPayloadJson(@"C:\P\Board.PrjPcb", @"C:\P\Board.PcbDoc", string.Empty, result);
        using JsonDocument doc = JsonDocument.Parse(payloadJson);
        string html = ReportRenderer.Render(doc.RootElement);
        Assert.Contains("OUT OF SYNC", html);
        Assert.Contains("C1.2 net mismatch", html);
    }

    [Fact]
    public void BomAggregator_GroupsNaturallyHandlesVariantsAndRendersHtmlReport()
    {
        var choices = new[]
        {
            new BomAggregator.PartChoiceRow(1, "Yageo", "RC0603FR-0710KL", "DigiKey", "311-10.0KHRCT-ND", 0.01, "USD", 50000, "Active"),
        };
        var parts = new[]
        {
            new BomAggregator.RawPart("R10", "10k", "Resistor", "0603", "RES", "Yageo", "RC0603FR-0710KL", "DigiKey", "311-10.0KHRCT-ND", true, "FITTED", null, choices),
            new BomAggregator.RawPart("R2", "10k", "Resistor", "0603", "RES", "Yageo", "RC0603FR-0710KL", "DigiKey", "311-10.0KHRCT-ND", true, "FITTED", null, null),
            new BomAggregator.RawPart("R1", "10k", "Resistor", "0603", "RES", "Yageo", "RC0603FR-0710KL", "DigiKey", "311-10.0KHRCT-ND", true, "FITTED", null, null),
            new BomAggregator.RawPart("R3", "10k", "Resistor", "0603", "RES", "Yageo", "RC0603FR-0710KL", null, null, false, "NOT_FITTED", null, null),
            new BomAggregator.RawPart("U1", "LM555", "Timer", "SOIC-8", "LM555", null, null, null, null, true, "FITTED", null, null),
        };

        BomAggregator.AggregatedBom grouped = BomAggregator.Build(parts, grouped: true, includeNotFitted: false);
        Assert.Equal(4, grouped.TotalFittedParts);
        Assert.Equal(1, grouped.NotFittedParts);
        Assert.Equal(1, grouped.MissingMpnLines);
        Assert.Equal(2, grouped.Items.Count);
        Assert.Equal(new[] { "R1", "R2", "R10" }, grouped.Items[0].Designators);
        Assert.Equal(3, grouped.Items[0].Quantity);
        Assert.NotNull(grouped.Items[0].PartChoices);

        BomAggregator.AggregatedBom withDnp = BomAggregator.Build(parts, grouped: true, includeNotFitted: true);
        Assert.Equal(3, withDnp.Items.Count);
        Assert.Contains(withDnp.Items, i => !i.Fitted && i.Quantity == 0 && i.VariantState == "NOT_FITTED");

        string payloadJson = BomAggregator.BuildReportPayloadJson(@"C:\P\Board.PrjPcb", "NoDnp", "activebom", grouped);
        using JsonDocument doc = JsonDocument.Parse(payloadJson);
        string html = ReportRenderer.Render(doc.RootElement);
        Assert.Contains("RC0603FR-0710KL", html);
        Assert.Contains("missing MPN", html);
    }

    [Fact]
    public void ProjectSummaryHelper_ClassifiesRailsPrefixesAndInstanceIds()
    {
        var prefixes = ProjectSummaryHelper.BucketDesignatorPrefixes(new[] { "R1", "R2", "R10", "C1", "U1", "TP1" });
        Assert.Equal(3, prefixes["R"]);
        Assert.Equal(1, prefixes["C"]);
        Assert.Equal(1, prefixes["TP"]);

        Assert.True(ProjectSummaryHelper.IsGroundRail("GND"));
        Assert.True(ProjectSummaryHelper.IsGroundRail("Power/AGND_1"));
        Assert.False(ProjectSummaryHelper.IsPowerRail("GND"));
        Assert.True(ProjectSummaryHelper.IsPowerRail("+3V3"));
        Assert.True(ProjectSummaryHelper.IsPowerRail("Power/VDD_CORE"));
        Assert.True(ProjectSummaryHelper.IsPowerRail("P5V0"));
        Assert.False(ProjectSummaryHelper.IsPowerRail("I2C_SDA"));
        Assert.False(ProjectSummaryHelper.IsGroundRail("I2C_SDA"));

        Assert.Equal("ad-26.12.2-pid4321-p8770", ProjectSummaryHelper.FormatInstanceId("26.12.2", 4321, 8770));
    }
}
