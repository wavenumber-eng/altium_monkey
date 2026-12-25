using System;
using System.Collections.Generic;
using AgentMonkey.Core.OutJobs;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class OutJobBuilderTests
{
    [Fact]
    public void ResolveOutputs_ExpandsFabPackPresetAndDeduplicates()
    {
        IReadOnlyList<string> resolved = OutJobBuilder.ResolveOutputs("fab_pack", new[] { "gerber", "odb++" });
        Assert.Equal(new[] { "gerber", "nc_drill", "pick_place", "bom", "step", "schematic_pdf", "odb" }, resolved);
    }

    [Theory]
    [InlineData("pnp", "pick_place")]
    [InlineData("drills", "nc_drill")]
    [InlineData("gerber-x2", "gerber_x2")]
    [InlineData("ipc-2581", "ipc2581")]
    [InlineData("sch_pdf", "schematic_pdf")]
    public void NormalizeOutputKind_MapsAliases(string raw, string expected)
    {
        Assert.Equal(expected, OutJobBuilder.NormalizeOutputKind(raw));
    }

    [Fact]
    public void ResolveOutputs_RejectsUnknownPresetOrKind()
    {
        Assert.Throws<ArgumentException>(() => OutJobBuilder.ResolveOutputs("bogus_preset", null));
        Assert.Throws<ArgumentException>(() => OutJobBuilder.ResolveOutputs(null, new[] { "unknown_kind" }));
    }

    [Fact]
    public void BuildIni_GeneratesCleanNonModalOutJobWithCrlf()
    {
        string ini = OutJobBuilder.BuildIni(new OutJobBuildOptions(
            Name: "PowerStageFab",
            Outputs: OutJobBuilder.Presets["fab_pack"],
            PcbDocument: "PowerStage.PcbDoc",
            OutputDir: "Outputs\\RevB",
            VariantName: "NO_DEBUG"));

        Assert.Contains("\r\n", ini);
        Assert.Contains("[OutputJobFile]\r\nVersion=1.0\r\n", ini);
        Assert.Contains("Name=PowerStageFab.OutJob\r\n", ini);
        Assert.Contains("VariantName=NO_DEBUG\r\n", ini);
        Assert.Contains("OutputType1=Gerber\r\n", ini);
        Assert.Contains("OutputType2=NC Drill\r\n", ini);
        Assert.Contains("OutputType3=Pick Place\r\n", ini);
        Assert.Contains("OutputType4=BOM_PartType\r\n", ini);
        Assert.Contains("OutputType5=ExportSTEP\r\n", ini);
        Assert.Contains("OutputType6=Schematic Print\r\n", ini);
        Assert.Contains("OpenOutputs1=0\r\n", ini);
        Assert.Contains("OpenGerberOutput1=0\r\n", ini);
        Assert.Contains("OpenNCDrillOutput2=0\r\n", ini);
        Assert.Contains("OpenOutput6=0\r\n", ini);
        Assert.Contains("PromptOverwrite6=0\r\n", ini);
        Assert.Contains("OpenExported=False", ini);
        Assert.DoesNotContain("OpenOutputs1=1", ini);
        Assert.DoesNotContain("PromptOverwrite6=1", ini);
    }

    [Fact]
    public void SanitizeForNonModalRun_DisablesAllPopupsAndRedirectsPaths()
    {
        string dirty =
            "[OutputGroup1]\r\n" +
            "Configuration1_Item1=OpenExported=True|AddToProject=True|BatchMode=0\r\n" +
            "[GeneratedFilesSettings]\r\n" +
            "RelativeOutputPath1=OldDir\\\r\n" +
            "OpenOutputs1=1\r\n" +
            "OpenGerberOutput1=1\r\n" +
            "OpenNCDrillOutput1=1\r\n" +
            "OpenODBOutput1=1\r\n" +
            "OpenIPCOutput1=1\r\n" +
            "AddToProject1=1\r\n" +
            "EnableReload1=1\r\n" +
            "[PublishSettings]\r\n" +
            "OutputFilePath2=C:\\stale\\old.pdf\r\n" +
            "OutputBasePath2=OldPdf\\\r\n" +
            "OpenOutput2=1\r\n" +
            "PromptOverwrite2=1\r\n";

        string clean = OutJobBuilder.SanitizeForNonModalRun(dirty, @"C:\Temp\OutRun");

        Assert.Contains("OpenExported=False|AddToProject=False|BatchMode=0\r\n", clean);
        Assert.Contains("RelativeOutputPath1=C:\\Temp\\OutRun\\\r\n", clean);
        Assert.Contains("OpenOutputs1=0\r\n", clean);
        Assert.Contains("OpenGerberOutput1=0\r\n", clean);
        Assert.Contains("OpenNCDrillOutput1=0\r\n", clean);
        Assert.Contains("OpenODBOutput1=0\r\n", clean);
        Assert.Contains("OpenIPCOutput1=0\r\n", clean);
        Assert.Contains("AddToProject1=0\r\n", clean);
        Assert.Contains("EnableReload1=0\r\n", clean);
        Assert.Contains("OutputFilePath2=\r\n", clean);
        Assert.Contains("OutputBasePath2=C:\\Temp\\OutRun\\\r\n", clean);
        Assert.Contains("OpenOutput2=0\r\n", clean);
        Assert.Contains("PromptOverwrite2=0\r\n", clean);
    }
}
