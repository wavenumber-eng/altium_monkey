using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;

namespace AgentMonkey.Core.OutJobs;

/// <summary>Configuration options for generating an Altium <c>.OutJob</c> INI file.</summary>
public sealed record OutJobBuildOptions(
    string Name,
    IReadOnlyList<string> Outputs,
    string PcbDocument = "",
    string SchematicDocument = "[Project Physical Documents]",
    string OutputDir = "Outputs",
    string VariantName = "[No Variations]",
    string Units = "");

/// <summary>
/// Deterministic, self-contained Altium <c>.OutJob</c> INI builder and non-modal
/// sanitizer. Every generated or sanitized OutJob forces viewer-open, overwrite-prompt,
/// and add-to-project flags to 0/False so headless and interactive agent runs never
/// launch CAMtastic, Acrobat, Excel, or modal prompts.
/// </summary>
public static class OutJobBuilder
{
    public static readonly IReadOnlyDictionary<string, string[]> Presets =
        new Dictionary<string, string[]>(StringComparer.OrdinalIgnoreCase)
        {
            ["fab_pack"] = new[] { "gerber", "nc_drill", "pick_place", "bom", "step", "schematic_pdf" },
            ["fabrication"] = new[] { "gerber", "nc_drill", "odb" },
            ["assembly"] = new[] { "pick_place", "bom", "step" },
            ["documentation"] = new[] { "schematic_pdf", "pcb_pdf" },
        };

    private const string DefaultSchPageOptions =
        "Record=PageOptions|CenterHorizontal=True|CenterVertical=True|PrintScale=1.00" +
        "|XCorrection=1.00|YCorrection=1.00|PrintKind=0|BorderSize=5000000|LeftOffset=0" +
        "|BottomOffset=0|Orientation=2|PaperLength=1000|PaperWidth=1000|Scale=100" +
        "|PaperSource=7|PrintQuality=-3|MediaType=1|DitherType=10|PrintScaleMode=0" +
        "|PaperKind=Letter|PaperIndex=1";

    private const string DefaultPcbPageOptions =
        "Record=PageOptions|CenterHorizontal=True|CenterVertical=True|PrintScale=1.00" +
        "|XCorrection=1.00|YCorrection=1.00|PrintKind=1|BorderSize=5000000|LeftOffset=0" +
        "|BottomOffset=0|Orientation=2|PaperLength=1000|PaperWidth=1000|Scale=100" +
        "|PaperSource=7|PrintQuality=-3|MediaType=1|DitherType=10|PrintScaleMode=0" +
        "|PaperKind=Letter|PaperIndex=1";

    private const string DefaultBomGeneral =
        "OpenExported=False|AddToProject=False|ReportBOMViolationsInMessages=False" +
        "|ForceFit=False|NotFitted=False|Database=False|DatabasePriority=False" +
        "|IncludePcbData=False|IncludeVaultData=False|IncludeCloudData=False" +
        "|IncludeDocumentData=True|IncludeAlternatives=False|ShowExportOptions=True" +
        "|TemplateFilename=|TemplateVaultGuid=|TemplateItemGuid=|TemplateRevisionGuid=" +
        "|BatchMode=0|FormWidth=1200|FormHeight=710|SupplierProdQty=1" +
        "|SupplierAutoQty=False|SupplierUseCachedPricing=False|SupplierCurrency=USD" +
        "|SolutionsPerItem=1|SuppliersPerSolution=1|BomSetName=|ViewType=1";

    private const string DefaultBomVisibleOrder =
        "Comment=120|Description=120|LibRef=120|Quantity=120|Designator=100";

    private static readonly Regex ForceZeroKeyPattern = new(
        @"^(OpenOutputs|OpenOutput|OpenGerberOutput|OpenNCDrillOutput|OpenODBOutput|OpenIPCOutput|PromptOverwrite|AddToProject|EnableReload)\d+$",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex ClearPublishFilePathPattern = new(
        @"^OutputFilePath\d+$",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex RedirectGeneratedPathPattern = new(
        @"^RelativeOutputPath(\d+)$",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex RedirectPublishBasePathPattern = new(
        @"^OutputBasePath(\d+)$",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    public static string NormalizeOutputKind(string? raw)
    {
        return (raw ?? string.Empty).Trim().ToLowerInvariant().Replace('-', '_').Replace(' ', '_') switch
        {
            "gerber" or "gerbers" or "rs274x" => "gerber",
            "gerber_x2" or "gerberx2" => "gerber_x2",
            "nc_drill" or "ncdrill" or "drill" or "drills" or "excellon" => "nc_drill",
            "odb" or "odb++" or "odbpp" => "odb",
            "ipc2581" or "ipc_2581" => "ipc2581",
            "pick_place" or "pick_and_place" or "pnp" or "cpl" => "pick_place",
            "bom" or "bom_parttype" or "csv_bom" => "bom",
            "step" or "step_3d" or "export_step" or "3d_step" => "step",
            "schematic_pdf" or "schematic_print" or "sch_pdf" => "schematic_pdf",
            "pcb_pdf" or "pcb_drawing" or "pcb_print" => "pcb_pdf",
            _ => string.Empty,
        };
    }

    /// <summary>
    /// Resolves canonical output kinds from an optional preset and/or explicit output list.
    /// Defaults to <c>fab_pack</c> when neither is supplied.
    /// </summary>
    public static IReadOnlyList<string> ResolveOutputs(string? preset, IReadOnlyList<string>? explicitOutputs)
    {
        var resolved = new List<string>();
        var seen = new HashSet<string>(StringComparer.Ordinal);

        if (!string.IsNullOrWhiteSpace(preset))
        {
            string key = preset.Trim().ToLowerInvariant();
            if (!Presets.TryGetValue(key, out string[]? presetItems))
            {
                throw new ArgumentException("Unknown preset '" + preset + "'; use fab_pack, fabrication, assembly, or documentation.", nameof(preset));
            }

            foreach (string item in presetItems)
            {
                if (seen.Add(item)) resolved.Add(item);
            }
        }

        if (explicitOutputs is { Count: > 0 })
        {
            foreach (string raw in explicitOutputs)
            {
                string norm = NormalizeOutputKind(raw);
                if (norm.Length == 0)
                {
                    throw new ArgumentException("Unsupported output kind '" + raw + "'.", nameof(explicitOutputs));
                }

                if (seen.Add(norm)) resolved.Add(norm);
            }
        }

        if (resolved.Count == 0)
        {
            resolved.AddRange(Presets["fab_pack"]);
        }

        return resolved;
    }

    /// <summary>Builds a complete CRLF Altium <c>.OutJob</c> INI text.</summary>
    public static string BuildIni(OutJobBuildOptions options)
    {
        string jobName = string.IsNullOrWhiteSpace(options.Name) ? "AgentMonkey" : options.Name.Trim();
        if (jobName.EndsWith(".OutJob", StringComparison.OrdinalIgnoreCase))
        {
            jobName = jobName.Substring(0, jobName.Length - ".OutJob".Length);
        }

        string variant = string.IsNullOrWhiteSpace(options.VariantName) ? "[No Variations]" : options.VariantName.Trim();
        string baseDir = NormalizeDirectory(string.IsNullOrWhiteSpace(options.OutputDir) ? "Outputs" : options.OutputDir.Trim());
        string pcbDoc = NormalizePath(options.PcbDocument);
        string schDoc = string.IsNullOrWhiteSpace(options.SchematicDocument)
            ? "[Project Physical Documents]"
            : NormalizePath(options.SchematicDocument);

        string fabUnits = string.Equals(options.Units, "Metric", StringComparison.OrdinalIgnoreCase) ? "Metric" : "Imperial";
        string pnpUnits = string.Equals(options.Units, "Imperial", StringComparison.OrdinalIgnoreCase) ? "Imperial" : "Metric";

        var group1 = new List<(string Key, string Value)>
        {
            ("Name", jobName + ".OutJob"),
            ("Description", "Generated by Agent Monkey"),
            ("VariantName", variant),
            ("VariantScope", "1"),
            ("CurrentConfigurationName", ""),
            ("TargetPrinter", "Microsoft Print to PDF"),
            ("PrinterOptions", "Record=PrinterOptions|Copies=1|Duplex=1|TrueTypeOptions=3|Collate=1|PrintJobKind=1|PrintWhat=1"),
        };

        var publish = new List<(string Key, string Value)>();
        var genFiles = new List<(string Key, string Value)>();

        // 1. Register mediums first so every output knows total medium count.
        var mediumByOutput = new Dictionary<string, int>(StringComparer.Ordinal);
        int mediumIdx = 0;
        foreach (string kind in options.Outputs)
        {
            mediumIdx++;
            mediumByOutput[kind] = mediumIdx;
            bool isPdf = kind is "schematic_pdf" or "pcb_pdf";
            string mediumName = MediumNameFor(kind);
            string subDir = CombineWindowsPath(baseDir, SubfolderFor(kind));

            group1.Add(("OutputMedium" + mediumIdx, mediumName));
            group1.Add(("OutputMedium" + mediumIdx + "_Type", isPdf ? "Publish" : "GeneratedFiles"));

            if (isPdf)
            {
                string fileName = kind == "schematic_pdf" ? "Schematic" : "PCB_Drawing";
                publish.Add(("OutputFilePath" + mediumIdx, ""));
                publish.Add(("ReleaseManaged" + mediumIdx, "0"));
                publish.Add(("OutputBasePath" + mediumIdx, NormalizeDirectory(subDir)));
                publish.Add(("OutputPathMedia" + mediumIdx, ""));
                publish.Add(("OutputPathMediaValue" + mediumIdx, ""));
                publish.Add(("OutputPathOutputer" + mediumIdx, "[Output Type]"));
                publish.Add(("OutputPathOutputerPrefix" + mediumIdx, ""));
                publish.Add(("OutputPathOutputerValue" + mediumIdx, ""));
                publish.Add(("OutputFileName" + mediumIdx, fileName));
                publish.Add(("OutputFileNameMulti" + mediumIdx, ""));
                publish.Add(("UseOutputNameForMulti" + mediumIdx, "0"));
                publish.Add(("OutputFileNameSpecial" + mediumIdx, ""));
                publish.Add(("OpenOutput" + mediumIdx, "0"));
                publish.Add(("PromptOverwrite" + mediumIdx, "0"));
                publish.Add(("PublishMethod" + mediumIdx, "0"));
                publish.Add(("ZoomLevel" + mediumIdx, "50"));
                publish.Add(("FitSCHPrintSizeToDoc" + mediumIdx, "1"));
                publish.Add(("FitPCBPrintSizeToDoc" + mediumIdx, "1"));
                publish.Add(("GenerateNetsInfo" + mediumIdx, "1"));
                publish.Add(("MarkPins" + mediumIdx, "1"));
                publish.Add(("MarkNetLabels" + mediumIdx, "1"));
                publish.Add(("MarkPortsId" + mediumIdx, "1"));
                publish.Add(("GenerateTOC" + mediumIdx, "0"));
                publish.Add(("ShowComponentParameters" + mediumIdx, "0"));
                publish.Add(("GlobalBookmarks" + mediumIdx, "0"));
                publish.Add(("PDFACompliance" + mediumIdx, "Disabled"));
                publish.Add(("PDFVersion" + mediumIdx, "Default"));
            }
            else
            {
                genFiles.Add(("RelativeOutputPath" + mediumIdx, NormalizeDirectory(subDir)));
                genFiles.Add(("OpenOutputs" + mediumIdx, "0"));
                genFiles.Add(("AddToProject" + mediumIdx, "0"));
                genFiles.Add(("TimestampFolder" + mediumIdx, "0"));
                genFiles.Add(("UseOutputName" + mediumIdx, "0"));
                genFiles.Add(("OpenODBOutput" + mediumIdx, "0"));
                genFiles.Add(("OpenGerberOutput" + mediumIdx, "0"));
                genFiles.Add(("OpenNCDrillOutput" + mediumIdx, "0"));
                genFiles.Add(("OpenIPCOutput" + mediumIdx, "0"));
                genFiles.Add(("EnableReload" + mediumIdx, "0"));
            }
        }

        int totalMediums = mediumIdx;

        // 2. Register output definitions.
        int outIdx = 0;
        foreach (string kind in options.Outputs)
        {
            outIdx++;
            int enabledMedium = mediumByOutput[kind];
            OutputSpec spec = BuildSpec(kind, pcbDoc, schDoc, fabUnits, pnpUnits, variant);

            group1.Add(("OutputType" + outIdx, spec.OutputType));
            group1.Add(("OutputName" + outIdx, spec.OutputName));
            group1.Add(("OutputCategory" + outIdx, spec.Category));
            group1.Add(("OutputDocumentPath" + outIdx, spec.DocumentPath));
            group1.Add(("OutputVariantName" + outIdx, spec.VariantName));
            group1.Add(("OutputEnabled" + outIdx, "1"));
            for (int m = 1; m <= totalMediums; m++)
            {
                group1.Add(("OutputEnabled" + outIdx + "_OutputMedium" + m, m == enabledMedium ? "1" : "0"));
            }

            group1.Add(("OutputDefault" + outIdx, "0"));
            if (!string.IsNullOrEmpty(spec.PageOptions))
            {
                group1.Add(("PageOptions" + outIdx, spec.PageOptions));
            }

            for (int ci = 0; ci < spec.ConfigItems.Count; ci++)
            {
                int n = ci + 1;
                group1.Add(("Configuration" + outIdx + "_Name" + n, spec.ConfigItems[ci].Name));
                group1.Add(("Configuration" + outIdx + "_Item" + n, spec.ConfigItems[ci].Value));
            }
        }

        var sb = new StringBuilder(4096);
        sb.Append("[OutputJobFile]\r\n");
        sb.Append("Version=1.0\r\n");
        foreach (string headerKey in new[]
                 {
                     "Caption", "Description", "VaultGUID", "ItemGUID", "ItemHRID",
                     "RevisionGUID", "RevisionId", "VaultHRID", "AutoItemHRID",
                     "NextRevId", "FolderGUID", "LifeCycleDefinitionGUID", "RevisionNamingSchemeGUID",
                 })
        {
            sb.Append(headerKey).Append("=\r\n");
        }

        sb.Append("\r\n[OutputGroup1]\r\n");
        foreach (var (k, v) in group1)
        {
            sb.Append(k).Append('=').Append(v).Append("\r\n");
        }

        sb.Append("\r\n[PublishSettings]\r\n");
        foreach (var (k, v) in publish)
        {
            sb.Append(k).Append('=').Append(v).Append("\r\n");
        }

        sb.Append("\r\n[GeneratedFilesSettings]\r\n");
        foreach (var (k, v) in genFiles)
        {
            sb.Append(k).Append('=').Append(v).Append("\r\n");
        }

        return sb.ToString();
    }

    /// <summary>
    /// Sanitizes an existing <c>.OutJob</c> INI string for safe non-modal execution:
    /// disables all viewer-open, overwrite-prompt, and add-to-project flags and
    /// redirects output directories to <paramref name="outputDir"/>.
    /// </summary>
    public static string SanitizeForNonModalRun(string rawIni, string outputDir)
    {
        string normalizedOut = NormalizeDirectory(outputDir);
        string[] lines = rawIni.Replace("\r\n", "\n").Split('\n');
        var sb = new StringBuilder(rawIni.Length + 256);
        string currentSection = string.Empty;

        foreach (string rawLine in lines)
        {
            string trimmed = rawLine.Trim();
            if (trimmed.StartsWith("[", StringComparison.Ordinal) && trimmed.EndsWith("]", StringComparison.Ordinal))
            {
                currentSection = trimmed.Substring(1, trimmed.Length - 2).Trim();
                sb.Append(rawLine).Append("\r\n");
                continue;
            }

            int eq = rawLine.IndexOf('=');
            if (eq <= 0)
            {
                sb.Append(rawLine).Append("\r\n");
                continue;
            }

            string key = rawLine.Substring(0, eq).Trim();
            string val = rawLine.Substring(eq + 1);

            if (ForceZeroKeyPattern.IsMatch(key))
            {
                sb.Append(key).Append("=0\r\n");
                continue;
            }

            if (string.Equals(currentSection, "PublishSettings", StringComparison.OrdinalIgnoreCase))
            {
                if (ClearPublishFilePathPattern.IsMatch(key))
                {
                    sb.Append(key).Append("=\r\n");
                    continue;
                }

                if (RedirectPublishBasePathPattern.IsMatch(key))
                {
                    sb.Append(key).Append('=').Append(normalizedOut).Append("\r\n");
                    continue;
                }
            }
            else if (string.Equals(currentSection, "GeneratedFilesSettings", StringComparison.OrdinalIgnoreCase))
            {
                if (RedirectGeneratedPathPattern.IsMatch(key))
                {
                    sb.Append(key).Append('=').Append(normalizedOut).Append("\r\n");
                    continue;
                }
            }

            // Inside Configuration*_Item* pipe-delimited strings, neutralize OpenExported=True & AddToProject=True.
            if (val.Contains("OpenExported=True", StringComparison.OrdinalIgnoreCase) ||
                val.Contains("AddToProject=True", StringComparison.OrdinalIgnoreCase))
            {
                val = Regex.Replace(val, @"OpenExported=True", "OpenExported=False", RegexOptions.IgnoreCase);
                val = Regex.Replace(val, @"AddToProject=True", "AddToProject=False", RegexOptions.IgnoreCase);
            }

            sb.Append(key).Append('=').Append(val).Append("\r\n");
        }

        return sb.ToString();
    }

    private sealed record OutputSpec(
        string OutputType,
        string OutputName,
        string Category,
        string DocumentPath,
        string VariantName,
        string PageOptions,
        IReadOnlyList<(string Name, string Value)> ConfigItems);

    private static OutputSpec BuildSpec(string kind, string pcbDoc, string schDoc, string fabUnits, string pnpUnits, string variant)
    {
        string layers = BuildDefaultGerberPlotLayers();
        return kind switch
        {
            "gerber" => new OutputSpec(
                "Gerber",
                "Gerber Files",
                "Fabrication",
                pcbDoc,
                "",
                "",
                new[]
                {
                    ("OutputConfigurationParameter1",
                        "Record=GerberView|EmbeddedApertures=True|FlashPadShapes=True|GenerateDRCRulesFile=True" +
                        "|GenerateReliefShapes=True|GenerateReports=True|GerberUnit=" + fabUnits +
                        "|NumberOfDecimals=5|OptimizeChangeLocationCommands=True|CentrePlots=False" +
                        "|OriginPosition=Relative|OutputFormat=Different|Plot.Set=" + layers +
                        "|SoftwareArcs=False|Sorted=False|DocumentPath=" + pcbDoc),
                }),
            "gerber_x2" => new OutputSpec(
                "Gerber X2",
                "Gerber X2 Files",
                "Fabrication",
                pcbDoc,
                "",
                "",
                new[]
                {
                    ("OutputConfigurationParameter1",
                        "Record=GerberX2View|EmbeddedApertures=True|FlashPadShapes=True|GenerateDRCRulesFile=True" +
                        "|GenerateReliefShapes=True|GenerateReports=True|GerberUnit=" + fabUnits +
                        "|NumberOfDecimals=5|OptimizeChangeLocationCommands=True|CentrePlots=False" +
                        "|OriginPosition=Relative|OutputFormat=Different|Plot.Set=" + layers +
                        "|SoftwareArcs=False|Sorted=False|DocumentPath=" + pcbDoc),
                }),
            "nc_drill" => new OutputSpec(
                "NC Drill",
                "NC Drill Files",
                "Fabrication",
                pcbDoc,
                "",
                "",
                new[]
                {
                    ("OutputConfigurationParameter1",
                        "Record=DrillView|Units=" + fabUnits + "|NumberOfDecimals=5|NumberOfUnits=2" +
                        "|OptimizeChangeLocationCommands=True|OriginPosition=Relative|ZeroesMode=SuppressTrailingZeroes" +
                        "|GenerateBoardEdgeRout=False|GenerateDrilledSlotsG85=False|GenerateEIADrillFile=False" +
                        "|GenerateSeparatePlatedNonPlatedFiles=False|BoardEdgeRoutToolDia=2000000|DocumentPath=" + pcbDoc),
                }),
            "odb" => new OutputSpec(
                "ODB",
                "ODB++ Files",
                "Fabrication",
                pcbDoc,
                "",
                "",
                new[]
                {
                    ("OutputConfigurationParameter1",
                        "Record=ODBView|ExportPositivePlaneLayers=False|GenerateDRCRulesFile=False" +
                        "|IncludeUnconnectedMidLayerPads=False|ObjsInsideBoardOutlineOnly=False|ODBProfileLayer=-1000" +
                        "|PlotTopLayerPlot=True|PlotBottomLayerPlot=True|PlotTopOverlayPlot=True|PlotBottomOverlayPlot=True" +
                        "|PlotTopPastePlot=True|PlotBottomPastePlot=True|PlotTopSolderPlot=True|PlotBottomSolderPlot=True" +
                        "|PlotKeepOutLayerPlot=True|DocumentPath=" + pcbDoc),
                }),
            "ipc2581" => new OutputSpec(
                "IPC2581",
                "IPC-2581B",
                "Fabrication",
                pcbDoc,
                "",
                "",
                new[]
                {
                    ("OutputConfigurationParameter1",
                        "Record=IPC2581View|IPC2581Version=B|MeasurementSystem=Metric|FloatingPointPrecision=6" +
                        "|IsWiseSupport=False|MergeNetTieNets=False|OEMDesignNumberRef=DesignItemID" +
                        "|DifferentFootprints=True|DocumentPath=" + pcbDoc),
                }),
            "pick_place" => new OutputSpec(
                "Pick Place",
                "Pick and Place",
                "Assembly",
                pcbDoc,
                "",
                "",
                new[]
                {
                    ("OutputConfigurationParameter1",
                        "Record=PickPlaceView|Units=" + pnpUnits + "|GenerateCSVFormat=True|GenerateTextFormat=False" +
                        "|ShowUnits=False|Separator=.|YFlip=False|DifferentFootprints=False|DocumentPath=" + pcbDoc),
                }),
            "bom" => new OutputSpec(
                "BOM_PartType",
                "CSV-BOM",
                "Report",
                "",
                variant == "[No Variations]" ? "" : variant,
                DefaultPcbPageOptions,
                new[]
                {
                    ("ColumnNameFormat", "CaptionAsName"),
                    ("General", DefaultBomGeneral),
                    ("GroupOrder", ""),
                    ("SortOrder", "Comment=Up"),
                    ("VisibleOrder", DefaultBomVisibleOrder),
                    ("VisibleOrder_Flat", DefaultBomVisibleOrder),
                }),
            "step" => new OutputSpec(
                "ExportSTEP",
                "Export STEP",
                "Export",
                pcbDoc,
                "",
                "",
                new[]
                {
                    ("OutputConfigurationParameter1",
                        "Record=ExportSTEPView|ExportComponentOptions=0|ExportModelsOption=2|ExportHolesOption=0" +
                        "|CanSelectPrimitives=False|IncludeMechanicalPadHoles=True|IncludeElectricalPadHoles=True" +
                        "|IncludeFreePadHoles=True|ExportFoldedBoard=False|ExportCopperOption=0|ExportAsSinglePart=False" +
                        "|SkipFreeBodies=False|SkipHidden=False|DocumentPath=" + pcbDoc),
                }),
            "schematic_pdf" => new OutputSpec(
                "Schematic Print",
                "Schematic Prints",
                "Documentation",
                schDoc,
                "",
                DefaultSchPageOptions,
                new[]
                {
                    ("OutputConfigurationParameter1",
                        "Record=SchPrintView|ShowNoERC=True|ShowParamSet=True|ShowProbe=True|ShowBlanket=True" +
                        "|NoERCSymbolsToShow=\"Thin Cross\",\"Thick Cross\",\"Small Cross\",Checkbox,Triangle" +
                        "|ShowNote=True|ShowNoteCollapsed=True|ShowOpenEnds=True|ExpandDesignator=True" +
                        "|ExpandNetLabel=False|ExpandPort=False|ExpandSheetNum=False|ExpandDocNum=False" +
                        "|PrintArea=0|PrintAreaRect.X1=0|PrintAreaRect.Y1=0|PrintAreaRect.X2=0|PrintAreaRect.Y2=0" +
                        "|DocumentPath=" + schDoc),
                }),
            "pcb_pdf" => new OutputSpec(
                "PCBDrawing",
                "PCB Drawing",
                "Documentation",
                pcbDoc,
                "",
                DefaultPcbPageOptions,
                new[]
                {
                    ("OutputConfigurationParameter1", "DocumentPath=" + pcbDoc),
                }),
            _ => throw new ArgumentException("Unsupported OutJob output kind: " + kind, nameof(kind)),
        };
    }

    private static string BuildDefaultGerberPlotLayers()
    {
        // Standard Altium V7 saved layer IDs: Top (0x01000001), Mid1..30 (0x01010001..), Bottom (0x01020001),
        // Planes 1..16 (0x01040001..), Overlay/Paste/Solder/Drill/Keepout (0x01030006..), Mechanical 1..32 (0x01050001..).
        var ids = new List<int>(96)
        {
            0x01000001, // Top Layer
            0x01020001, // Bottom Layer
        };
        for (int mid = 1; mid <= 30; mid++) ids.Add(0x01010000 + mid);
        for (int plane = 1; plane <= 16; plane++) ids.Add(0x01040000 + plane);
        ids.AddRange(new[]
        {
            0x01030006, // Top Overlay
            0x01030007, // Bottom Overlay
            0x01030008, // Top Paste
            0x01030009, // Bottom Paste
            0x0103000A, // Top Solder
            0x0103000B, // Bottom Solder
            0x0103000C, // Drill Guide
            0x0103000D, // Keep-Out
            0x0103000E, // Drill Drawing
            0x01030018, // Top Pad Master
            0x01030019, // Bottom Pad Master
        });
        for (int mech = 1; mech <= 32; mech++) ids.Add(0x01050000 + mech);

        return "SerializeLayerHash.Version~2,ClassName~TPlotLayerStateArray," +
            string.Join(",", ids.Select(id => id.ToString(CultureInfo.InvariantCulture) + "~1"));
    }

    private static string MediumNameFor(string kind) => kind switch
    {
        "gerber" => "GERBERS",
        "gerber_x2" => "GERBER_X2",
        "nc_drill" => "DRILLS",
        "odb" => "ODB++",
        "ipc2581" => "IPC2581",
        "pick_place" => "PICK_PLACE",
        "bom" => "BOM",
        "step" => "STEP",
        "schematic_pdf" => "SCH_PDF",
        "pcb_pdf" => "PCB_PDF",
        _ => kind.ToUpperInvariant(),
    };

    private static string SubfolderFor(string kind) => kind switch
    {
        "gerber" => "gerbers",
        "gerber_x2" => "gerber_x2",
        "nc_drill" => "drills",
        "odb" => "odb",
        "ipc2581" => "ipc2581",
        "pick_place" => "pick_place",
        "bom" => "bom",
        "step" => "step",
        "schematic_pdf" => "pdf",
        "pcb_pdf" => "pdf",
        _ => kind,
    };

    private static string NormalizePath(string? path)
    {
        if (string.IsNullOrWhiteSpace(path)) return string.Empty;
        string trimmed = path.Trim();
        return trimmed.StartsWith("=", StringComparison.Ordinal) ? trimmed : trimmed.Replace('/', '\\');
    }

    private static string NormalizeDirectory(string path)
    {
        string norm = NormalizePath(path);
        if (norm.Length > 0 && !norm.StartsWith("=", StringComparison.Ordinal) && !norm.EndsWith("\\", StringComparison.Ordinal))
        {
            norm += "\\";
        }

        return norm;
    }

    private static string CombineWindowsPath(string baseDir, string sub)
    {
        string cleanBase = baseDir.TrimEnd('\\', '/');
        return cleanBase.Length == 0 ? sub : cleanBase + "\\" + sub;
    }
}
