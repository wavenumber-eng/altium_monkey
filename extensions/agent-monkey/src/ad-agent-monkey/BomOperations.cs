#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.Bom;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Reports;
using RT_BOM2;
using RT_ClientServerInterface;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// Implements <c>get_bom</c>: extracts a live Bill of Materials from an open
/// project with assembly variant support, grouping, MPN/footprint/parameter
/// extraction, optional live ActiveBOM supplier part choices (<c>RT_BOM2.IBomManager</c>),
/// and optional interactive Monkey Kit HTML BOM report.
/// </summary>
internal static class BomOperations
{
    private static readonly string[] MpnParamNames =
        { "Manufacturer Part Number", "MPN", "MFR_PN", "Part Number", "PartNumber", "Comment_MPN", "Manufacturer Part Number 1" };

    private static readonly string[] ManufacturerParamNames =
        { "Manufacturer", "MFR", "Manufacturer 1", "Vendor" };

    private static readonly string[] SupplierParamNames =
        { "Supplier", "Supplier 1", "Distributor" };

    private static readonly string[] SupplierPnParamNames =
        { "Supplier Part Number", "Supplier Part Number 1", "SPN", "SupplierPN", "DigiKey PN", "Mouser PN" };

    internal static void Register(
        IDictionary<string, HostOperation> operations,
        IClient client,
        Func<AgentMonkeyServer?> getServer,
        Func<string, string, bool> openInWebView,
        Action refreshPanel)
    {
        operations["get_bom"] = (input, json) => GetBom(client, input, json, getServer, openInWebView, refreshPanel);
    }

    private static void GetBom(
        IClient client,
        JsonElement input,
        Utf8JsonWriter json,
        Func<AgentMonkeyServer?> getServer,
        Func<string, string, bool> openInWebView,
        Action refreshPanel)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string? requestedVariant = ObjectEdits.Text(input, "variant")?.Trim();
        bool grouped = ObjectEdits.Flag(input, "grouped") ?? true;
        bool includeNotFitted = ObjectEdits.Flag(input, "include_not_fitted") ?? false;
        bool includeSupplierData = ObjectEdits.Flag(input, "include_supplier_data") ?? true;
        bool openReport = ObjectEdits.Flag(input, "open_report") ?? false;
        List<string> requestedParams = ReadStringList(input, "parameters");

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();
        if (projectPath.EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(
                "get_bom targets single-board .PrjPcb projects; compiling a .PrjMbd directly can trigger .MbaDoc 3D rebuilds. " +
                "Pass a child .PrjPcb path to get_bom, or use get_multiboard_system / headless `x3 compile \"" + projectPath +
                "\"` and `x3 inspect system-nets \"" + projectPath + "\" --json` for multi-board inspection.");
        }

        var readWarnings = new ReadWarnings();
        var warnings = new List<string>();

        LiveCompile.Run(project, ReviewOperation.CompileStrategy, readWarnings);
        IDocument? flat = readWarnings.Try(() => project.DM_DocumentFlattened(), null, "IProject.DM_DocumentFlattened");
        if (flat == null)
        {
            throw new OperationException(500, "compile_failed", "Project did not produce a flattened document after compile.");
        }

        IProjectVariant? activeVariant = SchPcbCompareOperations.ResolveVariant(project, requestedVariant, warnings);
        string variantName = activeVariant?.DM_Description() ?? string.Empty;

        // Try native Altium BOM Manager / ActiveBOM supplier part-choice lookup when requested.
        string bomEngine = "compiled_schematic";
        Dictionary<string, List<BomAggregator.PartChoiceRow>> choicesByDesignator = new(StringComparer.OrdinalIgnoreCase);
        if (includeSupplierData)
        {
            if (TryReadActiveBomPartChoices(client, project, choicesByDesignator, warnings))
            {
                bomEngine = "activebom";
            }
        }

        var rawParts = new List<BomAggregator.RawPart>();
        int compCount = flat.DM_ComponentCount();
        for (int i = 0; i < compCount; i++)
        {
            IComponent? comp = flat.DM_Components(i);
            if (comp == null) continue;
            string des = comp.DM_PhysicalDesignator() ?? string.Empty;
            if (string.IsNullOrWhiteSpace(des)) continue;
            if (!IsBomComponent(comp)) continue;

            string comment = SchPcbCompareOperations.SafeString(() => comp.DM_Comment());
            string description = SchPcbCompareOperations.SafeString(() => comp.DM_Description());
            string footprint = SchPcbCompareOperations.SafeString(() => comp.DM_Footprint());
            string libRef = SchPcbCompareOperations.SafeString(() => comp.DM_LibraryReference());
            string uid = SchPcbCompareOperations.SafeString(() => comp.DM_UniqueId());
            string docPath = SchPcbCompareOperations.SafeString(() => comp.DM_OwnerDocumentFullPath());

            var allParams = ReadComponentParameters(comp);
            bool fitted = true;
            string variantState = "FITTED";

            if (activeVariant != null)
            {
                IComponentVariation? varInfo = SchPcbCompareOperations.FindVariation(activeVariant, des, uid);
                if (varInfo != null)
                {
                    TVariationKind vk = varInfo.DM_VariationKind();
                    if (vk == TVariationKind.eVariation_NotFitted)
                    {
                        fitted = false;
                        variantState = "NOT_FITTED";
                    }
                    else if (vk == TVariationKind.eVariation_Alternate)
                    {
                        variantState = "ALTERNATE";
                        string altPart = SchPcbCompareOperations.SafeString(() => varInfo.DM_AlternatePart());
                        if (altPart.Length > 0) comment = altPart;
                    }

                    // Overlay variant parameter overrides.
                    try
                    {
                        int pCount = varInfo.DM_VariationCount();
                        for (int pi = 0; pi < pCount; pi++)
                        {
                            IParameterVariation? pv = varInfo.DM_Variations(pi);
                            if (pv == null) continue;
                            string pName = SchPcbCompareOperations.SafeString(() => pv.DM_ParameterName());
                            string pVal = SchPcbCompareOperations.SafeString(() => pv.DM_VariedValue());
                            if (pName.Length > 0)
                            {
                                allParams[pName] = pVal;
                                if (string.Equals(pName, "Comment", StringComparison.OrdinalIgnoreCase) && pVal.Length > 0) comment = pVal;
                                if (string.Equals(pName, "Footprint", StringComparison.OrdinalIgnoreCase) && pVal.Length > 0) footprint = pVal;
                                if (string.Equals(pName, "Description", StringComparison.OrdinalIgnoreCase) && pVal.Length > 0) description = pVal;
                            }
                        }
                    }
                    catch
                    {
                        // Ignore parameter variation read issues.
                    }
                }
            }

            string? mfr = BomAggregator.ExtractFirstParameter(allParams, ManufacturerParamNames);
            string? mpn = BomAggregator.ExtractFirstParameter(allParams, MpnParamNames);
            string? sup = BomAggregator.ExtractFirstParameter(allParams, SupplierParamNames);
            string? spn = BomAggregator.ExtractFirstParameter(allParams, SupplierPnParamNames);

            IReadOnlyList<BomAggregator.PartChoiceRow>? choices = null;
            if (choicesByDesignator.TryGetValue(des, out List<BomAggregator.PartChoiceRow>? foundChoices) && foundChoices.Count > 0)
            {
                choices = foundChoices;
                mfr ??= foundChoices[0].Manufacturer;
                mpn ??= foundChoices[0].Mpn;
                sup ??= foundChoices[0].Supplier;
                spn ??= foundChoices[0].SupplierPartNo;
            }

            Dictionary<string, string>? extraParams = null;
            if (requestedParams.Count > 0)
            {
                extraParams = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                foreach (string req in requestedParams)
                {
                    if (allParams.TryGetValue(req, out string? val))
                    {
                        extraParams[req] = val;
                    }
                }
            }

            rawParts.Add(new BomAggregator.RawPart(
                des,
                comment,
                description,
                footprint,
                libRef,
                mfr,
                mpn,
                sup,
                spn,
                fitted,
                variantState,
                extraParams,
                choices,
                docPath));
        }

        BomAggregator.AggregatedBom bom = BomAggregator.Build(rawParts, grouped, includeNotFitted);
        foreach (string w in readWarnings.Items) warnings.Add(w);

        string? reportUrl = null;
        string? reportFilePath = null;
        if (openReport)
        {
            try
            {
                string title = Path.GetFileNameWithoutExtension(projectPath) + " — Bill of Materials";
                string payload = BomAggregator.BuildReportPayloadJson(projectPath, variantName, bomEngine, bom);
                using JsonDocument reportDoc = JsonDocument.Parse(payload);
                string html = ReportRenderer.Render(reportDoc.RootElement, defaultUiTheme: UiThemeDetector.Read().Theme);
                reportFilePath = ProjectReportsStore.SaveHtmlReport(projectPath, "bom-report.html", title, html);
                AgentMonkeyServer? srv = getServer();
                reportUrl = srv != null
                    ? srv.BaseUrl + srv.Views.RegisterFile(reportFilePath, title, enableProbe: true)
                    : new Uri(reportFilePath).AbsoluteUri;
                openInWebView(reportUrl, title);
                refreshPanel();
            }
            catch (Exception ex)
            {
                warnings.Add("Could not open BOM HTML report: " + ex.Message);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.bom");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("bom_engine", bomEngine);
        json.WriteString("project_path", projectPath);
        json.WriteString("variant", variantName);
        json.WriteBoolean("grouped", grouped);
        json.WriteNumber("line_count", bom.Items.Count);
        json.WriteNumber("total_fitted_parts", bom.TotalFittedParts);
        json.WriteNumber("not_fitted_parts", bom.NotFittedParts);
        json.WriteNumber("missing_mpn_lines", bom.MissingMpnLines);

        json.WriteStartArray("items");
        foreach (BomAggregator.BomLine item in bom.Items)
        {
            json.WriteStartObject();
            json.WriteNumber("line_number", item.LineNumber);
            json.WriteNumber("quantity", item.Quantity);
            json.WriteStartArray("designators");
            foreach (string d in item.Designators) json.WriteStringValue(d);
            json.WriteEndArray();
            json.WriteString("comment", item.Comment);
            json.WriteString("description", item.Description);
            json.WriteString("footprint", item.Footprint);
            json.WriteString("lib_reference", item.LibReference);
            if (!string.IsNullOrWhiteSpace(item.Manufacturer)) json.WriteString("manufacturer", item.Manufacturer);
            if (!string.IsNullOrWhiteSpace(item.Mpn)) json.WriteString("mpn", item.Mpn);
            if (!string.IsNullOrWhiteSpace(item.Supplier)) json.WriteString("supplier", item.Supplier);
            if (!string.IsNullOrWhiteSpace(item.SupplierPartNo)) json.WriteString("supplier_part_no", item.SupplierPartNo);
            json.WriteBoolean("fitted", item.Fitted);
            json.WriteString("variant_state", item.VariantState);

            if (item.Parameters is { Count: > 0 })
            {
                json.WriteStartObject("parameters");
                foreach (KeyValuePair<string, string> kv in item.Parameters)
                {
                    json.WriteString(kv.Key, kv.Value);
                }

                json.WriteEndObject();
            }

            if (item.PartChoices is { Count: > 0 })
            {
                json.WriteStartArray("part_choices");
                foreach (BomAggregator.PartChoiceRow pc in item.PartChoices)
                {
                    json.WriteStartObject();
                    json.WriteNumber("rank", pc.Rank);
                    json.WriteString("manufacturer", pc.Manufacturer);
                    json.WriteString("mpn", pc.Mpn);
                    json.WriteString("supplier", pc.Supplier);
                    json.WriteString("supplier_part_no", pc.SupplierPartNo);
                    if (pc.UnitPrice.HasValue) json.WriteNumber("unit_price", Math.Round(pc.UnitPrice.Value, 6));
                    if (!string.IsNullOrWhiteSpace(pc.Currency)) json.WriteString("currency", pc.Currency);
                    if (pc.AvailableQuantity.HasValue) json.WriteNumber("available_quantity", pc.AvailableQuantity.Value);
                    if (!string.IsNullOrWhiteSpace(pc.LifecycleStatus)) json.WriteString("lifecycle_status", pc.LifecycleStatus);
                    json.WriteEndObject();
                }

                json.WriteEndArray();
            }

            json.WriteEndObject();
        }

        json.WriteEndArray();

        if (reportUrl != null) json.WriteString("report_url", reportUrl);
        if (reportFilePath != null) json.WriteString("report_file_path", reportFilePath);

        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static bool TryReadActiveBomPartChoices(
        IClient client,
        IProject project,
        Dictionary<string, List<BomAggregator.PartChoiceRow>> choicesByDesignator,
        List<string> warnings)
    {
        try
        {
            IBomManagerFactory? factory = FindBomManagerFactory(client);
            if (factory == null)
            {
                return false;
            }

            IBomManager? mgr = factory.GetManagerForProject(project);
            if (mgr == null)
            {
                return false;
            }

            mgr.UpdateSchema(false);
            IBomSchema? schema = mgr.GetSchema();
            IBomComponentList? comps = schema?.GetComponents();
            if (comps == null)
            {
                return false;
            }

            int count = comps.GetCount();
            for (int i = 0; i < count; i++)
            {
                IBomComponent? bc = comps.GetItem(i);
                if (bc == null) continue;
                IBomPartChoiceList? pcList = bc.GetPartChoices();
                if (pcList == null || pcList.GetCount() == 0) continue;

                IBomParameterDictionary? pd = bc.GetParameters();
                string desRaw = string.Empty;
                if (pd != null)
                {
                    try { desRaw = pd.GetStrValue("Designator") ?? string.Empty; } catch { }
                }

                if (string.IsNullOrWhiteSpace(desRaw)) continue;

                var rows = new List<BomAggregator.PartChoiceRow>();
                int pcCount = pcList.GetCount();
                for (int j = 0; j < pcCount; j++)
                {
                    IBomPartChoice? pc = pcList.GetItem(j);
                    if (pc == null) continue;
                    double price = pc.GetBestUnitPrice();
                    int avail = pc.GetAvailableQuantity();
                    rows.Add(new BomAggregator.PartChoiceRow(
                        pc.GetRank(),
                        pc.GetManufacturer() ?? string.Empty,
                        pc.GetManufacturerPartNo() ?? string.Empty,
                        pc.GetSupplier() ?? string.Empty,
                        pc.GetSupplierPartNo() ?? string.Empty,
                        price > 0 && !double.IsNaN(price) && !double.IsInfinity(price) ? price : null,
                        pc.GetCurrency(),
                        avail >= 0 ? avail : null,
                        AltiumSdkCompat.TryGetBomPartChoiceLifecycle(pc)));
                }

                if (rows.Count == 0) continue;
                foreach (string d in desRaw.Split(new[] { ',', ';', ' ' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    choicesByDesignator[d.Trim()] = rows;
                }
            }

            return true;
        }
        catch (Exception ex)
        {
            warnings.Add("ActiveBOM supplier lookup unavailable (using compiled schematic BOM): " + ex.Message);
            return false;
        }
    }

    private static IBomManagerFactory? FindBomManagerFactory(IClient client)
    {
        if (AltiumSdkCompat.TryGetSdkBomManagerFactory() is IBomManagerFactory f)
        {
            return f;
        }

        try
        {
            object? mod = client.GetServerModuleByName("ActiveBOM");
            if (mod is IBomManagerFactory modFactory) return modFactory;
        }
        catch
        {
            // Ignore.
        }

        return null;
    }

    private static bool IsBomComponent(IComponent comp)
    {
        try
        {
            string kind = AltiumSdkCompat.ReadComponentTypeString(comp);
            if (kind.IndexOf("NoBOM", StringComparison.OrdinalIgnoreCase) >= 0 ||
                kind.IndexOf("Graphical", StringComparison.OrdinalIgnoreCase) >= 0 ||
                kind.IndexOf("Mechanical", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                return false;
            }
        }
        catch
        {
            // Default to including in BOM.
        }

        return true;
    }

    private static Dictionary<string, string> ReadComponentParameters(IComponent comp)
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        try
        {
            int count = comp.DM_ParameterCount();
            for (int i = 0; i < count; i++)
            {
                IParameter? p = comp.DM_Parameters(i);
                if (p == null) continue;
                string name = SchPcbCompareOperations.SafeString(() => p.DM_Name());
                string val = SchPcbCompareOperations.SafeString(() => p.DM_Value());
                if (name.Length > 0 && !map.ContainsKey(name))
                {
                    map[name] = val;
                }
            }
        }
        catch
        {
            // Ignore partial parameter read.
        }

        return map;
    }

    private static List<string> ReadStringList(JsonElement input, string name)
    {
        var list = new List<string>();
        if (input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in el.EnumerateArray())
            {
                if (item.ValueKind == JsonValueKind.String && item.GetString() is string s && !string.IsNullOrWhiteSpace(s))
                {
                    list.Add(s.Trim());
                }
            }
        }

        return list;
    }
}
