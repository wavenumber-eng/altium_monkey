#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using Basic;
using RT_ClientServerInterface;
using RT_PCB;
using Rt_LayerStackManager.Interfaces;

namespace AgentMonkey.Altium;

/// <summary>
/// Implements <c>get_layer_stack</c> and <c>evaluate_impedance</c>, and registers
/// <c>manage_layer_stack</c> (<see cref="PcbLayerStackManageOperations"/>).
/// </summary>
internal static class PcbLayerStackOperations
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["get_layer_stack"] = (input, json) => GetLayerStack(client, input, json);
        operations["evaluate_impedance"] = (input, json) => EvaluateImpedance(client, input, json);
        operations["manage_layer_stack"] = (input, json) => PcbLayerStackManageOperations.ManageLayerStack(client, input, json);
    }

    // =========================================================================
    // get_layer_stack
    // =========================================================================

    private static void GetLayerStack(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units"));
        bool includeImpedance = ObjectEdits.Flag(input, "include_impedance") ?? true;
        bool includeDrillPairs = ObjectEdits.Flag(input, "include_drill_pairs") ?? true;
        bool includePinPairs = ObjectEdits.Flag(input, "include_pin_pairs") ?? false;
        bool includeLsmDetails = ObjectEdits.Flag(input, "include_lsm_details") ?? true;
        bool includeMaterials = ObjectEdits.Flag(input, "include_materials") ?? false;
        string? materialFilter = ObjectEdits.Text(input, "material_filter");
        bool includeTemplates = ObjectEdits.Flag(input, "include_templates") ?? false;

        LiveBoard live = LiveBoard.Require(client, path);
        var warnings = new List<string>();

        IPCB_MasterLayerStack? master = null;
        try
        {
            master = live.Board.GetState_MasterStack();
        }
        catch (Exception ex)
        {
            warnings.Add("Could not read IPCB_MasterLayerStack: " + ex.Message);
        }

        // Open headless LSM document when LSM details, materials, or templates are requested.
        ILayerStackDocument? lsmDoc = null;
        object? innerDoc = null;
        ILsmSdkStackup? lsmStackup = null;
        if (includeLsmDetails || includeMaterials || includeTemplates)
        {
            lsmDoc = AltiumSdkCompat.TryOpenLsmDocument(client, live.Board, out string? lsmErr);
            if (lsmDoc != null)
            {
                if (includeLsmDetails)
                {
                    try { lsmStackup = lsmDoc.GetState_Stackup(); } catch (Exception ex) { warnings.Add("Could not read LSM stackup: " + ex.Message); }
                }

                innerDoc = AltiumSdkCompat.TryGetInnerStackupDocument(lsmDoc);
            }
            else if (!string.IsNullOrEmpty(lsmErr))
            {
                warnings.Add(lsmErr!);
            }
        }

        // Index LSM physical layers (skipping paste mask to match eLayerClass_Physical 1-to-1) and unique names.
        var lsmPhysicalLayers = new List<ILsmSdkLayer2>();
        var lsmUniqueByName = new Dictionary<string, ILsmSdkLayer2?>(StringComparer.OrdinalIgnoreCase);
        var lsmLayerIdToName = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var lsmStackIdToName = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var substackRows = new List<SubStackRow>();

        if (lsmStackup != null)
        {
            try
            {
                ILsmSdkLayerStackCollection? stacks = lsmStackup.GetState_Stacks();
                int sCount = stacks?.GetCount() ?? 0;
                for (int si = 0; si < sCount; si++)
                {
                    ILsmSdkLayerStack? st = stacks!.GetItem(si);
                    if (st == null) continue;
                    string sid = st.GetState_Id() ?? string.Empty;
                    string sName = st.GetState_Name() ?? ("Substack " + (si + 1));
                    if (sid.Length > 0) lsmStackIdToName[sid] = sName;

                    var lTokens = new List<string>();
                    double subThickness = 0;
                    ILsmSdkLayerCollection? layers = st.GetState_Layers();
                    int lCount = layers?.GetCount() ?? 0;
                    for (int li = 0; li < lCount; li++)
                    {
                        ILsmSdkLayer? sl = layers!.GetItem(li);
                        if (sl == null) continue;
                        string lid = sl.GetState_Id() ?? string.Empty;
                        string ln = sl.GetState_Name() ?? string.Empty;
                        if (lid.Length > 0 && ln.Length > 0) lsmLayerIdToName[lid] = ln;
                        if (sl.GetState_IsEnabled())
                        {
                            lTokens.Add(ln.Length > 0 ? ln : lid);
                        }

                        if (sl is ILsmSdkLayer2 sl2)
                        {
                            double? thMm = AltiumSdkCompat.TryReadLsmLengthMm(sl2.GetState_Thickness());
                            if (thMm.HasValue && sl.GetState_IsEnabled())
                            {
                                subThickness += LayerStackHelpers.FromMillimeters(thMm.Value, unit);
                            }

                            if (si == 0 && !IsPasteMaskLsmLayer(sl2))
                            {
                                lsmPhysicalLayers.Add(sl2);
                                if (ln.Length > 0)
                                {
                                    lsmUniqueByName[ln] = lsmUniqueByName.ContainsKey(ln) ? null : sl2;
                                }
                            }
                        }
                    }

                    substackRows.Add(new SubStackRow(
                        sid,
                        sName,
                        st.GetState_IsFlex(),
                        st.GetState_IsSymmetric(),
                        si == 0,
                        null,
                        null,
                        lTokens,
                        FiniteOrZero(subThickness, 6)));
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Partial LSM stack metadata read: " + ex.Message);
            }
        }

        // Supplement substacks from IPCB_MasterLayerStack (matched by substack ID when LSM rows exist).
        if (master != null)
        {
            try
            {
                int pcbSubCount = master.SubstackCount();
                if (substackRows.Count == 0)
                {
                    for (int i = 0; i < pcbSubCount; i++)
                    {
                        IPCB_LayerStack? sub = master.GetState_Substacks(i);
                        if (sub == null) continue;
                        string topSig = SafeLayerToken(live, sub.GetState_TopSignalLayer());
                        string botSig = SafeLayerToken(live, sub.GetState_BottomSignalLayer());
                        substackRows.Add(new SubStackRow(
                            sub.Id() ?? string.Empty,
                            sub.GetState_Name() ?? ("Substack " + (i + 1)),
                            sub.GetState_IsFlex(),
                            null,
                            i == 0,
                            topSig.Length > 0 ? topSig : null,
                            botSig.Length > 0 ? botSig : null,
                            null,
                            null));
                    }
                }
                else
                {
                    for (int i = 0; i < pcbSubCount; i++)
                    {
                        IPCB_LayerStack? sub = master.GetState_Substacks(i);
                        if (sub == null) continue;
                        string subIdNorm = NormalizeGuid(sub.Id());
                        int matchIdx = substackRows.FindIndex(r => NormalizeGuid(r.Id) == subIdNorm);
                        if (matchIdx < 0 && i < substackRows.Count) matchIdx = i;
                        if (matchIdx < 0) continue;

                        string topSig = SafeLayerToken(live, sub.GetState_TopSignalLayer());
                        string botSig = SafeLayerToken(live, sub.GetState_BottomSignalLayer());
                        SubStackRow prev = substackRows[matchIdx];
                        substackRows[matchIdx] = prev with
                        {
                            TopSignalLayer = topSig.Length > 0 ? topSig : prev.TopSignalLayer,
                            BottomSignalLayer = botSig.Length > 0 ? botSig : prev.BottomSignalLayer,
                        };
                    }
                }
            }
            catch
            {
                // Ignore if substack enumeration unavailable.
            }
        }

        // Read roughness & global electrical settings.
        RoughnessRow? roughness = ReadRoughness(master, lsmStackup);
        ElectricalSettingsRow? elecSettings = ReadElectricalSettings(lsmStackup, unit);

        string stackName = "Default";
        string stackStyle = "Unknown";
        bool isFlex = false;
        int copperCount = 0;
        double totalThickness = 0;

        var layerEntries = ReadPhysicalLayers(live, master, lsmPhysicalLayers, lsmUniqueByName, unit, warnings,
            out stackName, out stackStyle, out isFlex, out copperCount, out totalThickness);

        // Read impedance profiles + LSM RLGC/Ze/Zo/Tp enrichment.
        var profileRows = includeImpedance
            ? ReadImpedanceProfiles(live, master, lsmStackup, innerDoc, lsmLayerIdToName, lsmStackIdToName, unit, warnings)
            : new List<ProfileRow>();

        var drillRows = includeDrillPairs
            ? ReadDrillPairs(live, warnings)
            : new List<DrillPairRow>();

        var pinPairRows = includePinPairs
            ? ReadPinPairs(live, unit, warnings)
            : new List<PinPairRow>();

        List<AltiumSdkCompat.LsmMaterialItem>? materials = includeMaterials
            ? AltiumSdkCompat.LsmListMaterials(client, innerDoc, materialFilter)
            : null;
        List<AltiumSdkCompat.LsmTemplateItem>? templates = includeTemplates && innerDoc != null
            ? AltiumSdkCompat.LsmListTemplates(innerDoc)
            : null;

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.layer_stack");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", live.Path);
        json.WriteString("units", Lengths.Name(unit));
        json.WriteString("stack_name", stackName);
        json.WriteString("stack_style", stackStyle);
        json.WriteBoolean("is_flex", isFlex);
        json.WriteNumber("copper_layer_count", copperCount);
        json.WriteNumber("total_thickness", FiniteOrZero(totalThickness, 6));

        if (roughness != null)
        {
            json.WritePropertyName("roughness");
            WriteRoughness(json, roughness);
        }

        if (elecSettings != null)
        {
            json.WritePropertyName("electrical_settings");
            WriteElectricalSettings(json, elecSettings);
        }

        if (substackRows.Count > 0)
        {
            json.WriteStartArray("substacks");
            foreach (SubStackRow s in substackRows) WriteSubStack(json, s);
            json.WriteEndArray();
        }

        json.WriteStartArray("layers");
        foreach (LayerRow l in layerEntries) WriteLayerRow(json, l);
        json.WriteEndArray();

        json.WriteStartArray("impedance_profiles");
        foreach (ProfileRow p in profileRows) WriteProfileRow(json, p);
        json.WriteEndArray();

        json.WriteStartArray("drill_pairs");
        foreach (DrillPairRow dp in drillRows) WriteDrillPairRow(json, dp);
        json.WriteEndArray();

        json.WriteStartArray("pin_pairs");
        foreach (PinPairRow pp in pinPairRows) WritePinPairRow(json, pp);
        json.WriteEndArray();

        if (materials != null)
        {
            json.WriteStartArray("materials");
            foreach (AltiumSdkCompat.LsmMaterialItem m in materials) WriteMaterialItem(json, m, unit);
            json.WriteEndArray();
        }

        if (templates != null)
        {
            json.WriteStartArray("templates");
            foreach (AltiumSdkCompat.LsmTemplateItem t in templates) WriteTemplateItem(json, t);
            json.WriteEndArray();
        }

        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    // =========================================================================
    // evaluate_impedance (read-only, side-effect-free Simbeor field solver)
    // =========================================================================

    private static void EvaluateImpedance(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string mode = (ObjectEdits.Text(input, "mode") ?? "forward").Trim();
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units"));
        bool docPathPropPresent = input.TryGetProperty("document_path", out JsonElement docPathEl) && docPathEl.ValueKind == JsonValueKind.String;
        string? rawDocPath = docPathPropPresent ? docPathEl.GetString() : null;
        if (docPathPropPresent && string.IsNullOrWhiteSpace(rawDocPath))
        {
            throw OperationException.BadInput("document_path must not be empty or whitespace.");
        }

        bool hasDocPath = docPathPropPresent && !string.IsNullOrWhiteSpace(rawDocPath);
        bool hasCustomProp = input.TryGetProperty("custom_stackup", out JsonElement customEl) && customEl.ValueKind == JsonValueKind.Array;
        if (hasCustomProp && customEl.GetArrayLength() == 0)
        {
            throw OperationException.BadInput("custom_stackup must contain at least one layer when provided.");
        }

        bool hasCustom = hasCustomProp && customEl.GetArrayLength() > 0;

        string signalLayerSelector = (ObjectEdits.Text(input, "layer") ?? string.Empty).Trim();
        if (signalLayerSelector.Length == 0)
        {
            throw OperationException.BadInput("layer is required.");
        }

        string? refTopSelector = ObjectEdits.Text(input, "ref_top_layer");
        string? refBotSelector = ObjectEdits.Text(input, "ref_bottom_layer");
        bool isDiffPair = ObjectEdits.Flag(input, "is_diff_pair") ?? false;
        bool isCoplanar = ObjectEdits.Flag(input, "is_coplanar") ?? false;
        double? traceWidth = ObjectEdits.Number(input, "trace_width");
        double? diffPairGap = ObjectEdits.Number(input, "diff_pair_gap");
        double? clearanceToPlane = ObjectEdits.Number(input, "clearance_to_plane");
        double? targetOhm = ObjectEdits.Number(input, "target_ohm");
        double? etchFactor = ObjectEdits.Number(input, "etch_factor");
        bool? useSolderMaskInput = ObjectEdits.Flag(input, "use_solder_mask");
        double? maskBetween = ObjectEdits.Number(input, "solder_mask_thickness_between_traces");
        double? maskOnTop = ObjectEdits.Number(input, "solder_mask_thickness_on_top_of_traces");
        double? freqGHz = ObjectEdits.Number(input, "frequency_ghz");
        string? rawExportSls = ObjectEdits.Text(input, "export_simbeor_solution_path");
        string? exportSlsPath = null;
        if (!string.IsNullOrWhiteSpace(rawExportSls))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(rawExportSls, out string normSls))
            {
                throw OperationException.BadInput("export_simbeor_solution_path must be a valid absolute file path.");
            }

            if (!string.Equals(Path.GetExtension(normSls), ".sls", StringComparison.OrdinalIgnoreCase))
            {
                throw OperationException.BadInput("export_simbeor_solution_path must end with '.sls'.");
            }

            exportSlsPath = normSls;
        }

        List<string> problems = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
            mode, hasDocPath, hasCustom, isDiffPair, isCoplanar,
            traceWidth, diffPairGap, clearanceToPlane, targetOhm, etchFactor, freqGHz, maskBetween, maskOnTop);
        if (problems.Count > 0)
        {
            throw OperationException.BadInput(string.Join(" ", problems));
        }

        var warnings = new List<string>();
        string? normalizedDocPath = null;
        LiveBoard? live = null;
        IPCB_MasterLayerStack? master = null;
        ILayerStackDocument? lsmDoc;
        object? innerDoc;

        if (hasDocPath)
        {
            normalizedDocPath = ReadOperations.RequireAbsolutePath(input, "document_path");
            live = LiveBoard.Require(client, normalizedDocPath);
            master = live.Board.GetState_MasterStack();
            lsmDoc = AltiumSdkCompat.TryOpenLsmDocument(client, live.Board, out string? lsmErr);
            if (lsmDoc == null)
            {
                throw new OperationException(503, "lsm_unavailable", lsmErr ?? "LayerStackManager is unavailable.");
            }

            innerDoc = AltiumSdkCompat.TryGetInnerStackupDocument(lsmDoc);
        }
        else
        {
            lsmDoc = AltiumSdkCompat.TryOpenLsmDocument(client, null, out string? lsmErr);
            if (lsmDoc == null)
            {
                throw new OperationException(503, "lsm_unavailable", lsmErr ?? "LayerStackManager is unavailable.");
            }

            innerDoc = AltiumSdkCompat.TryGetInnerStackupDocument(lsmDoc);
        }

        if (innerDoc == null)
        {
            throw new OperationException(503, "simbeor_unavailable", "Could not access Altium LayerStackManager internal Simbeor service.");
        }

        double defaultFreqHz = (freqGHz ?? LayerStackHelpers.DefaultFrequencyGHz) * 1e9;
        var baseLayers = new List<EvalLayerModel>();
        RoughnessRow baseRoughness = new("NONE", 0.0, 2.0);

        if (hasDocPath && live != null)
        {
            ILsmSdkStackup? lsmStackup = null;
            try { lsmStackup = lsmDoc.GetState_Stackup(); } catch { }
            baseRoughness = ReadRoughness(master, lsmStackup) ?? baseRoughness;

            string? subStackSelector = ObjectEdits.Text(input, "sub_stack");
            var lsmPhys = new List<ILsmSdkLayer2>();
            var lsmUnique = new Dictionary<string, ILsmSdkLayer2?>(StringComparer.OrdinalIgnoreCase);
            bool foundSub = PopulateLsmLayerMaps(lsmStackup, subStackSelector, lsmPhys, lsmUnique);
            if (!string.IsNullOrWhiteSpace(subStackSelector) && !foundSub)
            {
                throw OperationException.NotFound("layer_not_found", $"Substack '{subStackSelector}' was not found.");
            }

            List<LayerRow> boardLayers = ReadPhysicalLayers(live, master, lsmPhys, lsmUnique, LengthUnit.Mm, warnings,
                out _, out _, out _, out _, out _);

            foreach (LayerRow l in boardLayers)
            {
                if (l.Kind is not ("signal" or "plane" or "dielectric" or "solder_mask")) continue;
                if (l.Enabled == false) continue;
                bool orientAbove = !string.Equals(l.CopperOrientation, "BELOW", StringComparison.OrdinalIgnoreCase);
                bool hasExplicitOrient = !string.IsNullOrWhiteSpace(l.CopperOrientation);
                baseLayers.Add(new EvalLayerModel(
                    l.Index,
                    l.LayerId,
                    l.Name,
                    l.LayerToken,
                    l.Kind,
                    l.Thickness,
                    l.DielectricConstant ?? (l.Kind == "solder_mask" ? 3.5 : 4.2),
                    l.LossTangent ?? 0.02,
                    defaultFreqHz,
                    orientAbove,
                    hasExplicitOrient));
            }
        }
        else
        {
            int idx = 1;
            foreach (JsonElement item in customEl.EnumerateArray())
            {
                string kind = (ObjectEdits.Text(item, "kind") ?? string.Empty).Trim().ToLowerInvariant();
                string name = (ObjectEdits.Text(item, "name") ?? ("Layer " + idx)).Trim();
                double thick = ObjectEdits.Number(item, "thickness") ?? 0.0;
                if (!LayerStackHelpers.IsFinite(thick) || thick <= 0.0)
                {
                    throw OperationException.BadInput($"custom_stackup[{idx - 1}].thickness must be a finite number > 0.");
                }

                double thickMm = LayerStackHelpers.ToMillimeters(thick, unit);
                double? rawDk = ObjectEdits.Number(item, "dielectric_constant");
                if (rawDk.HasValue && (!LayerStackHelpers.IsFinite(rawDk.Value) || rawDk.Value <= 0.0))
                {
                    throw OperationException.BadInput($"custom_stackup[{idx - 1}].dielectric_constant must be > 0.");
                }

                double? rawDf = ObjectEdits.Number(item, "loss_tangent");
                if (rawDf.HasValue && (!LayerStackHelpers.IsFinite(rawDf.Value) || rawDf.Value < 0.0))
                {
                    throw OperationException.BadInput($"custom_stackup[{idx - 1}].loss_tangent must be >= 0.");
                }

                double? rawF = ObjectEdits.Number(item, "frequency_ghz");
                if (rawF.HasValue && (!LayerStackHelpers.IsFinite(rawF.Value) || rawF.Value <= 0.0))
                {
                    throw OperationException.BadInput($"custom_stackup[{idx - 1}].frequency_ghz must be > 0.");
                }

                double dk = rawDk ?? (kind == "solder_mask" ? 3.5 : 4.2);
                double df = rawDf ?? 0.02;
                double fHz = (rawF ?? (freqGHz ?? LayerStackHelpers.DefaultFrequencyGHz)) * 1e9;
                string? orientRaw = ObjectEdits.Text(item, "copper_orientation");
                bool? explicitOrientAbove = string.IsNullOrWhiteSpace(orientRaw)
                    ? null
                    : !string.Equals(orientRaw, "BELOW", StringComparison.OrdinalIgnoreCase);

                baseLayers.Add(new EvalLayerModel(idx, null, name, name.ToUpperInvariant(), kind, thickMm, dk, df, fHz, explicitOrientAbove ?? true, explicitOrientAbove.HasValue));
                idx++;
            }
        }

        if (baseLayers.Count == 0)
        {
            throw OperationException.BadInput("No physical copper/dielectric layers found in stackup.");
        }

        // Apply base roughness override if provided.
        if (input.TryGetProperty("roughness", out JsonElement roughEl) && roughEl.ValueKind == JsonValueKind.Object)
        {
            baseRoughness = ParseRoughnessInput(roughEl, baseRoughness);
        }

        // Apply base stackup_overrides if provided.
        List<EvalLayerModel> workingLayers = CloneEvalLayers(baseLayers);
        if (input.TryGetProperty("stackup_overrides", out JsonElement ovEl) && ovEl.ValueKind == JsonValueKind.Array)
        {
            ApplyStackupOverrides(workingLayers, ovEl, unit);
        }

        // Resolve signal and reference copper layers.
        int sigIdx = ResolveEvalLayerIndex(workingLayers, signalLayerSelector, requireCopper: true, "layer");
        int? topRefIdx = ResolveReferenceLayerIndex(workingLayers, sigIdx, refTopSelector, searchAbove: true);
        int? botRefIdx = ResolveReferenceLayerIndex(workingLayers, sigIdx, refBotSelector, searchAbove: false);
        if (!topRefIdx.HasValue && !botRefIdx.HasValue)
        {
            throw OperationException.BadInput("Could not find a top or bottom reference copper layer relative to '" + signalLayerSelector + "'.");
        }

        bool hasAdjacentMask = HasAdjacentSolderMask(workingLayers, sigIdx, topRefIdx, botRefIdx);
        bool effectiveUseMask = useSolderMaskInput ?? hasAdjacentMask;

        // Default conformal solder mask thicknesses from adjacent solder mask layer when not explicitly provided.
        double? defaultMaskMm = GetAdjacentSolderMaskThicknessMm(workingLayers, sigIdx);
        double? coatedH1Mm = maskBetween.HasValue ? LayerStackHelpers.ToMillimeters(maskBetween.Value, unit) : defaultMaskMm;
        double? coatedH2Mm = maskOnTop.HasValue ? LayerStackHelpers.ToMillimeters(maskOnTop.Value, unit) : defaultMaskMm;

        string topology = LayerStackHelpers.ClassifyTopology(
            topRefIdx.HasValue, botRefIdx.HasValue, isDiffPair, isCoplanar, effectiveUseMask && hasAdjacentMask);

        AltiumSdkCompat.SimbeorEvalOutput primary = RunOneSimbeorEval(
            innerDoc,
            workingLayers,
            sigIdx,
            topRefIdx,
            botRefIdx,
            isDiffPair,
            isCoplanar,
            mode,
            traceWidth.HasValue ? LayerStackHelpers.ToMillimeters(traceWidth.Value, unit) : 0.0,
            diffPairGap.HasValue ? LayerStackHelpers.ToMillimeters(diffPairGap.Value, unit) : 0.0,
            clearanceToPlane.HasValue ? LayerStackHelpers.ToMillimeters(clearanceToPlane.Value, unit) : 0.0,
            targetOhm,
            LayerStackHelpers.NormalizeEtchFactorForSimbeor(etchFactor),
            effectiveUseMask,
            coatedH1Mm,
            coatedH2Mm,
            baseRoughness,
            exportSlsPath);

        if (!string.IsNullOrEmpty(primary.Error))
        {
            warnings.Add(primary.Error!);
        }

        // Optional batch sweeps (each isolated so one unsupported point does not abort the batch).
        List<SweepResultRow>? sweepRows = null;
        if (input.TryGetProperty("batch_sweeps", out JsonElement sweepsEl) && sweepsEl.ValueKind == JsonValueKind.Array && sweepsEl.GetArrayLength() > 0)
        {
            sweepRows = new List<SweepResultRow>();
            int sweepIdx = 0;
            foreach (JsonElement sw in sweepsEl.EnumerateArray())
            {
                sweepIdx++;
                string? label = ObjectEdits.Text(sw, "label") ?? ("sweep_" + sweepIdx);
                try
                {
                    string swMode = (ObjectEdits.Text(sw, "mode") ?? mode).Trim();
                    bool swIsDiff = ObjectEdits.Flag(sw, "is_diff_pair") ?? isDiffPair;
                    bool swIsCop = ObjectEdits.Flag(sw, "is_coplanar") ?? isCoplanar;
                    double? swWidth = ObjectEdits.Number(sw, "trace_width") ?? traceWidth;
                    double? swGap = ObjectEdits.Number(sw, "diff_pair_gap") ?? diffPairGap;
                    double? swClr = ObjectEdits.Number(sw, "clearance_to_plane") ?? clearanceToPlane;
                    double? swTarget = ObjectEdits.Number(sw, "target_ohm") ?? targetOhm;
                    double? swEtch = ObjectEdits.Number(sw, "etch_factor") ?? etchFactor;
                    double? swRawH1 = ObjectEdits.Number(sw, "solder_mask_thickness_between_traces");
                    double? swRawH2 = ObjectEdits.Number(sw, "solder_mask_thickness_on_top_of_traces");

                    RoughnessRow swRough = baseRoughness;
                    if (sw.TryGetProperty("roughness", out JsonElement swREl) && swREl.ValueKind == JsonValueKind.Object)
                    {
                        swRough = ParseRoughnessInput(swREl, baseRoughness);
                    }

                    List<EvalLayerModel> swLayers = CloneEvalLayers(workingLayers);
                    if (sw.TryGetProperty("stackup_overrides", out JsonElement swOv) && swOv.ValueKind == JsonValueKind.Array)
                    {
                        ApplyStackupOverrides(swLayers, swOv, unit);
                    }

                    string? swLayerSel = ObjectEdits.Text(sw, "layer");
                    string? swRefTopSel = ObjectEdits.Text(sw, "ref_top_layer");
                    string? swRefBotSel = ObjectEdits.Text(sw, "ref_bottom_layer");
                    int swSigIdx = !string.IsNullOrWhiteSpace(swLayerSel)
                        ? ResolveEvalLayerIndex(swLayers, swLayerSel!, requireCopper: true, "batch_sweeps.layer")
                        : sigIdx;
                    int? swTopRefIdx = (!string.IsNullOrWhiteSpace(swRefTopSel) || !string.IsNullOrWhiteSpace(swLayerSel))
                        ? ResolveReferenceLayerIndex(swLayers, swSigIdx, swRefTopSel ?? (string.IsNullOrWhiteSpace(swLayerSel) ? refTopSelector : null), searchAbove: true)
                        : topRefIdx;
                    int? swBotRefIdx = (!string.IsNullOrWhiteSpace(swRefBotSel) || !string.IsNullOrWhiteSpace(swLayerSel))
                        ? ResolveReferenceLayerIndex(swLayers, swSigIdx, swRefBotSel ?? (string.IsNullOrWhiteSpace(swLayerSel) ? refBotSelector : null), searchAbove: false)
                        : botRefIdx;
                    if (!swTopRefIdx.HasValue && !swBotRefIdx.HasValue)
                    {
                        sweepRows.Add(new SweepResultRow(label, false, null, null, "No reference copper layer available for sweep point."));
                        continue;
                    }

                    bool swHasMask = HasAdjacentSolderMask(swLayers, swSigIdx, swTopRefIdx, swBotRefIdx);
                    bool swUseMask = ObjectEdits.Flag(sw, "use_solder_mask") ?? (string.IsNullOrWhiteSpace(swLayerSel) ? effectiveUseMask : swHasMask);
                    double? swDefaultMaskMm = GetAdjacentSolderMaskThicknessMm(swLayers, swSigIdx);
                    double? swH1 = swRawH1.HasValue ? LayerStackHelpers.ToMillimeters(swRawH1.Value, unit) : (string.IsNullOrWhiteSpace(swLayerSel) ? coatedH1Mm : swDefaultMaskMm);
                    double? swH2 = swRawH2.HasValue ? LayerStackHelpers.ToMillimeters(swRawH2.Value, unit) : (string.IsNullOrWhiteSpace(swLayerSel) ? coatedH2Mm : swDefaultMaskMm);

                    List<string> swProbs = LayerStackHelpers.ValidateEvaluateImpedanceInputs(
                        swMode, true, false, swIsDiff, swIsCop,
                        swWidth, swGap, swClr, swTarget, swEtch, freqGHz, swRawH1, swRawH2);
                    if (swProbs.Count > 0)
                    {
                        sweepRows.Add(new SweepResultRow(label, false, null, null, string.Join(" ", swProbs)));
                        continue;
                    }

                    string swTopo = LayerStackHelpers.ClassifyTopology(
                        swTopRefIdx.HasValue, swBotRefIdx.HasValue, swIsDiff, swIsCop, swUseMask && swHasMask);

                    AltiumSdkCompat.SimbeorEvalOutput swOut = RunOneSimbeorEval(
                        innerDoc,
                        swLayers,
                        swSigIdx,
                        swTopRefIdx,
                        swBotRefIdx,
                        swIsDiff,
                        swIsCop,
                        swMode,
                        swWidth.HasValue ? LayerStackHelpers.ToMillimeters(swWidth.Value, unit) : 0.0,
                        swGap.HasValue ? LayerStackHelpers.ToMillimeters(swGap.Value, unit) : 0.0,
                        swClr.HasValue ? LayerStackHelpers.ToMillimeters(swClr.Value, unit) : 0.0,
                        swTarget,
                        LayerStackHelpers.NormalizeEtchFactorForSimbeor(swEtch),
                        swUseMask,
                        swH1,
                        swH2,
                        swRough,
                        exportSlsPath: null);

                    if (!string.IsNullOrEmpty(swOut.Error))
                    {
                        sweepRows.Add(new SweepResultRow(label, swOut.Supported, swTopo, null, swOut.Error));
                    }
                    else
                    {
                        SolvedRow solved = BuildSolvedRow(swOut, swClr, swEtch, swTarget, swIsDiff, swIsCop, unit);
                        sweepRows.Add(new SweepResultRow(label, true, swTopo, solved, null));
                    }
                }
                catch (Exception ex)
                {
                    sweepRows.Add(new SweepResultRow(label, false, null, null, ex.Message));
                }
            }
        }

        // Write JSON response.
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.impedance_evaluation");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        if (normalizedDocPath != null) json.WriteString("document_path", normalizedDocPath);
        json.WriteString("units", Lengths.Name(unit));
        json.WriteString("mode", mode);
        json.WriteBoolean("supported", primary.Supported && string.IsNullOrEmpty(primary.Error));
        json.WriteString("topology", topology);

        if (primary.Supported && string.IsNullOrEmpty(primary.Error))
        {
            SolvedRow solved = BuildSolvedRow(primary, clearanceToPlane, etchFactor, targetOhm, isDiffPair, isCoplanar, unit);
            json.WritePropertyName("solved");
            WriteSolvedRow(json, solved);
        }

        json.WriteStartArray("effective_stackup");
        foreach (EvalLayerModel el in workingLayers)
        {
            WriteLayerRow(json, new LayerRow(
                el.Index,
                el.LayerId,
                el.Name,
                el.LayerToken,
                el.Kind,
                LayerStackHelpers.FromMillimeters(el.ThicknessMm, unit),
                null,
                null,
                null,
                null,
                el.Kind is "dielectric" or "solder_mask" ? el.Dk : null,
                el.Kind is "dielectric" or "solder_mask" ? el.Df : null,
                null,
                null,
                null,
                el.Kind is "signal" or "plane" ? (el.OrientationAbove ? "ABOVE" : "BELOW") : null,
                null,
                true,
                null,
                null,
                null));
        }

        json.WriteEndArray();

        json.WritePropertyName("effective_roughness");
        WriteRoughness(json, baseRoughness);

        if (sweepRows != null)
        {
            json.WriteStartArray("sweep_results");
            foreach (SweepResultRow sr in sweepRows)
            {
                json.WriteStartObject();
                if (!string.IsNullOrEmpty(sr.Label)) json.WriteString("label", sr.Label);
                json.WriteBoolean("supported", sr.Supported);
                if (!string.IsNullOrEmpty(sr.Topology)) json.WriteString("topology", sr.Topology);
                if (sr.Solved != null)
                {
                    json.WritePropertyName("solved");
                    WriteSolvedRow(json, sr.Solved);
                }

                if (!string.IsNullOrEmpty(sr.Error)) json.WriteString("error", sr.Error);
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        if (exportSlsPath != null && primary.Supported && string.IsNullOrEmpty(primary.Error) && File.Exists(exportSlsPath))
        {
            json.WriteString("exported_solution_path", exportSlsPath);
        }

        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    // =========================================================================
    // Shared reading & formatting helpers (used by both get_layer_stack & manage_layer_stack)
    // =========================================================================

    internal static bool IsPasteMaskLsmLayer(ILsmSdkLayer layer)
    {
        try
        {
            return string.Equals(layer.GetState_TypeId(), Rt_LayerStackManager.Interfaces.Consts.PasteMaskTypeId, StringComparison.OrdinalIgnoreCase);
        }
        catch
        {
            return false;
        }
    }

    internal static bool PopulateLsmLayerMaps(
        ILsmSdkStackup? lsmStackup,
        string? subStackFilter,
        List<ILsmSdkLayer2> physicalLayers,
        Dictionary<string, ILsmSdkLayer2?> uniqueByName)
    {
        if (lsmStackup == null) return string.IsNullOrWhiteSpace(subStackFilter);
        try
        {
            ILsmSdkLayerStackCollection? stacks = lsmStackup.GetState_Stacks();
            int count = stacks?.GetCount() ?? 0;
            ILsmSdkLayerStack? chosen = null;
            for (int i = 0; i < count; i++)
            {
                ILsmSdkLayerStack? st = stacks!.GetItem(i);
                if (st == null) continue;
                if (string.IsNullOrWhiteSpace(subStackFilter))
                {
                    chosen = st;
                    break;
                }

                if (string.Equals(st.GetState_Id(), subStackFilter, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(st.GetState_Name(), subStackFilter, StringComparison.OrdinalIgnoreCase))
                {
                    chosen = st;
                    break;
                }
            }

            if (chosen == null) return false;
            ILsmSdkLayerCollection? layers = chosen.GetState_Layers();
            int lc = layers?.GetCount() ?? 0;
            for (int li = 0; li < lc; li++)
            {
                if (layers!.GetItem(li) is not ILsmSdkLayer2 sl2) continue;
                if (IsPasteMaskLsmLayer(sl2)) continue;
                physicalLayers.Add(sl2);
                string ln = sl2.GetState_Name() ?? string.Empty;
                if (ln.Length > 0)
                {
                    uniqueByName[ln] = uniqueByName.ContainsKey(ln) ? null : sl2;
                }
            }

            return true;
        }
        catch
        {
            return false;
        }
    }

    internal static List<LayerRow> ReadPhysicalLayers(
        LiveBoard live,
        IPCB_MasterLayerStack? master,
        List<ILsmSdkLayer2> lsmPhysicalLayers,
        Dictionary<string, ILsmSdkLayer2?> lsmUniqueByName,
        LengthUnit unit,
        List<string> warnings,
        out string stackName,
        out string stackStyle,
        out bool isFlex,
        out int copperCount,
        out double totalThickness)
    {
        stackName = "Default";
        stackStyle = "Unknown";
        isFlex = false;
        copperCount = 0;
        totalThickness = 0;

        var layerEntries = new List<LayerRow>();
        if (master != null)
        {
            try { stackName = master.GetState_Name() ?? "Default"; } catch { }
            try { stackStyle = master.GetState_LayerStackStyle().ToString(); } catch { }
            try { isFlex = master.GetState_IsFlex(); } catch { }

            try
            {
                IPCB_LayerObject? cur = master.First(TLayerClassID.eLayerClass_Physical);
                int idx = 1;
                int lsmCursor = 0;
                while (cur != null && idx <= 512)
                {
                    string lName = cur.GetState_LayerName() ?? ("Layer " + idx);
                    string token = string.Empty;
                    try { token = live.LayerToken(cur.V7_LayerID()); } catch { }

                    string kind = "other";
                    double thickness = 0;
                    string? material = null;
                    string? dielectricType = null;
                    double? dk = null;
                    double? df = null;
                    double? pullback = null;
                    double? smExpansion = null;
                    bool? isStiffener = null;
                    bool? usedByPrims = null;
                    double? zTop = null;
                    double? zBot = null;

                    try { usedByPrims = cur.GetState_UsedByPrims(); } catch { }
                    try { zTop = Lengths.FromCoord(master.Get_ZTop(cur), unit); } catch { }
                    try { zBot = Lengths.FromCoord(master.Get_ZBottom(cur), unit); } catch { }

                    if (cur is IPCB_SolderMaskLayer sm)
                    {
                        kind = "solder_mask";
                        try { thickness = Lengths.FromCoord(sm.GetState_DielectricHeight(), unit); } catch { }
                        try { material = sm.GetState_DielectricMaterial(); } catch { }
                        try { dk = sm.GetState_DielectricConstant(); } catch { }
                        try { df = sm.GetState_DielectricLossTangent(); } catch { }
                        try { smExpansion = Lengths.FromCoord(sm.GetState_GetExpansion(), unit); } catch { }
                        try { dielectricType = LayerStackHelpers.DielectricTypeName((int)sm.GetState_DielectricType()); } catch { }
                    }
                    else if (cur is IPCB_DielectricLayer die)
                    {
                        kind = "dielectric";
                        try { thickness = Lengths.FromCoord(die.GetState_DielectricHeight(), unit); } catch { }
                        try { material = die.GetState_DielectricMaterial(); } catch { }
                        try { dk = die.GetState_DielectricConstant(); } catch { }
                        try { df = die.GetState_DielectricLossTangent(); } catch { }
                        try { dielectricType = LayerStackHelpers.DielectricTypeName((int)die.GetState_DielectricType()); } catch { }
                        try { isStiffener = die.GetState_IsStiffener(); } catch { }
                    }
                    else if (cur is IPCB_InternalPlane plane)
                    {
                        kind = "plane";
                        copperCount++;
                        try { thickness = Lengths.FromCoord(plane.GetState_CopperThickness(), unit); } catch { }
                        try { pullback = Lengths.FromCoord(plane.GetState_PullBackDistance(), unit); } catch { }
                    }
                    else if (cur is IPCB_ElectricalLayer elec)
                    {
                        kind = "signal";
                        copperCount++;
                        try { thickness = Lengths.FromCoord(elec.GetState_CopperThickness(), unit); } catch { }
                    }
                    else if (cur is IPCB_OverlayLayer)
                    {
                        kind = "overlay";
                    }

                    // Match corresponding LSM layer by monotonic physical-order scan (skipping non-LSM paste mask layers
                    // so Top Paste / Bottom Paste never shift all subsequent layer IDs, orientations, and Df values by 1).
                    ILsmSdkLayer2? lsmLayer = null;
                    bool isPasteLayer = string.Equals(token, "TOPPASTE", StringComparison.OrdinalIgnoreCase)
                        || string.Equals(token, "BOTTOMPASTE", StringComparison.OrdinalIgnoreCase);
                    if (!isPasteLayer && lsmPhysicalLayers.Count > 0)
                    {
                        for (int k = lsmCursor; k < lsmPhysicalLayers.Count; k++)
                        {
                            string candName = string.Empty;
                            try { candName = lsmPhysicalLayers[k].GetState_Name() ?? string.Empty; } catch { }
                            if (string.Equals(candName, lName, StringComparison.OrdinalIgnoreCase))
                            {
                                lsmLayer = lsmPhysicalLayers[k];
                                lsmCursor = k + 1;
                                break;
                            }
                        }

                        if (lsmLayer == null && lsmUniqueByName.TryGetValue(lName, out ILsmSdkLayer2? uniqueMatch) && uniqueMatch != null)
                        {
                            lsmLayer = uniqueMatch;
                        }
                        else if (lsmLayer == null && lsmCursor < lsmPhysicalLayers.Count && LsmLayerMatchesKind(lsmPhysicalLayers[lsmCursor], kind))
                        {
                            lsmLayer = lsmPhysicalLayers[lsmCursor];
                            lsmCursor++;
                        }
                    }

                    string? layerId = null;
                    double? weightOz = null;
                    string? orientation = null;
                    bool? enabled = null;
                    string? note = null;
                    string? comment = null;

                    if (lsmLayer != null)
                    {
                        try { layerId = lsmLayer.GetState_Id(); } catch { }
                        try { enabled = lsmLayer.GetState_IsEnabled(); } catch { }
                        try { note = NonEmpty(lsmLayer.GetState_Note()); } catch { }
                        try { comment = NonEmpty(lsmLayer.GetState_Comment()); } catch { }
                        if (kind is "signal" or "plane")
                        {
                            try { orientation = LayerStackHelpers.CopperOrientationName((int)lsmLayer.GetState_CopperOrientation()); } catch { }
                            try { weightOz = AltiumSdkCompat.TryReadLsmWeightOz(lsmLayer.GetState_Weight()); } catch { }
                        }

                        if ((!df.HasValue || df.Value == 0.0) && kind is "dielectric" or "solder_mask")
                        {
                            try
                            {
                                double? lsmDf = AltiumSdkCompat.TryReadLsmNullableDouble(lsmLayer.GetState_LossTangent());
                                if (lsmDf.HasValue) df = lsmDf;
                            }
                            catch { }
                        }
                    }

                    totalThickness += thickness;
                    layerEntries.Add(new LayerRow(
                        idx, layerId, lName, token, kind, thickness, zTop, zBot, material, dielectricType,
                        dk, df, pullback, smExpansion, weightOz, orientation, isStiffener, enabled, usedByPrims, note, comment));
                    idx++;
                    cur = master.Next(TLayerClassID.eLayerClass_Physical, cur);
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Physical layer walk partial: " + ex.Message);
            }
        }

        // Fallback to V7 layer stack if MasterStack yielded zero physical layers.
        if (layerEntries.Count == 0)
        {
            try
            {
                IPCB_LayerStack_V7 v7 = live.Board.GetState_LayerStack_V7();
                int idx = 1;
                for (IPCB_LayerObject_V7? lo = v7.FirstLayer(); lo != null && idx <= 256; lo = v7.NextLayer(lo))
                {
                    string lName = lo.GetState_LayerName() ?? ("Layer " + idx);
                    string token = string.Empty;
                    try { token = live.LayerToken(lo.V7_LayerID()); } catch { }
                    double thickness = 0;
                    string kind = "signal";
                    if (lo is IPCB_InternalPlane pl)
                    {
                        kind = "plane";
                        try { thickness = Lengths.FromCoord(pl.GetState_CopperThickness(), unit); } catch { }
                    }
                    else if (lo is IPCB_ElectricalLayer el)
                    {
                        try { thickness = Lengths.FromCoord(el.GetState_CopperThickness(), unit); } catch { }
                    }

                    copperCount++;
                    totalThickness += thickness;
                    layerEntries.Add(new LayerRow(
                        idx++, null, lName, token, kind, thickness, null, null, null, null,
                        null, null, null, null, null, null, null, null, null, null, null));
                }
            }
            catch (Exception ex)
            {
                warnings.Add("V7 layer stack fallback failed: " + ex.Message);
            }
        }

        return layerEntries;
    }

    internal static RoughnessRow? ReadRoughness(IPCB_MasterLayerStack? master, ILsmSdkStackup? lsmStackup)
    {
        if (lsmStackup != null)
        {
            try
            {
                int code = (int)lsmStackup.GetState_RoughnessModelType();
                double sr = lsmStackup.GetState_RoughnessFactorModelSR_mm();
                double rf = lsmStackup.GetState_RoughnessFactorModelRFPercent();
                return new RoughnessRow(LayerStackHelpers.RoughnessModelName(code), sr, rf);
            }
            catch
            {
                // Fall back to IPCB_MasterLayerStack2.
            }
        }

        if (master is IPCB_MasterLayerStack2 m2)
        {
            try
            {
                int code = (int)m2.GetState_RoughnessModelType();
                double sr = m2.GetState_SurfaceRoughness();
                double rf = m2.GetState_RoughnessFactor();
                return new RoughnessRow(LayerStackHelpers.RoughnessModelName(code), sr, rf);
            }
            catch
            {
                // Unavailable.
            }
        }

        return null;
    }

    internal static ElectricalSettingsRow? ReadElectricalSettings(ILsmSdkStackup? lsmStackup, LengthUnit unit)
    {
        if (lsmStackup == null) return null;
        try
        {
            bool isSym = lsmStackup.GetState_IsSymmetric();
            string stType = lsmStackup.GetState_Type().ToString();
            double? cuRes = null;
            double? viaPlating = null;
            double? ambTemp = null;
            double? tempRise = null;

            if (lsmStackup is ILsmSdkStackup2 s2)
            {
                try { cuRes = s2.GetState_CopperResistance(); } catch { }
                try
                {
                    double vpMil = s2.GetState_ViaPlatingThickness_mil();
                    if (!double.IsNaN(vpMil) && !double.IsInfinity(vpMil))
                    {
                        viaPlating = LayerStackHelpers.FromMillimeters(vpMil * LayerStackHelpers.MmPerMil, unit);
                    }
                }
                catch { }

                try { ambTemp = s2.GetState_AmbientTemperature(); } catch { }
                try { tempRise = s2.GetState_TemperatureRise(); } catch { }
            }

            return new ElectricalSettingsRow(cuRes, viaPlating, ambTemp, tempRise, isSym, stType);
        }
        catch
        {
            return null;
        }
    }

    internal static List<ProfileRow> ReadImpedanceProfiles(
        LiveBoard live,
        IPCB_MasterLayerStack? master,
        ILsmSdkStackup? lsmStackup,
        object? innerDoc,
        Dictionary<string, string> lsmLayerIdToName,
        Dictionary<string, string> lsmStackIdToName,
        LengthUnit unit,
        List<string> warnings)
    {
        var profiles = new List<ProfileRow>();
        if (master is not IPCB_MasterLayerStack2 master2) return profiles;

        // Index LSM transmission lines by (profileId, stackId, layerName) and fallback (profileId, layerName).
        var lsmTlByProfileStackLayer = new Dictionary<string, ILsmSdkTransmissionLine>(StringComparer.OrdinalIgnoreCase);
        var lsmTlByProfileLayer = new Dictionary<string, ILsmSdkTransmissionLine>(StringComparer.OrdinalIgnoreCase);
        Dictionary<string, string> tlErrors = innerDoc != null
            ? AltiumSdkCompat.LsmGetTransmissionLineErrors(innerDoc)
            : new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

        if (lsmStackup != null)
        {
            try
            {
                ILsmSdkTransmissionLineCollection? tls = lsmStackup.GetState_TransmissionLines();
                int count = tls?.GetCount() ?? 0;
                for (int i = 0; i < count; i++)
                {
                    ILsmSdkTransmissionLine? tl = tls!.GetItem(i);
                    if (tl == null) continue;
                    TLsmSdkTLId id = tl.GetState_Id();
                    if (lsmLayerIdToName.TryGetValue(id.LayerId ?? string.Empty, out string? lname))
                    {
                        string pNorm = NormalizeGuid(id.ProfileId);
                        string sNorm = NormalizeGuid(id.StackId);
                        string lnUp = lname.ToUpperInvariant();
                        lsmTlByProfileStackLayer[pNorm + "|" + sNorm + "|" + lnUp] = tl;
                        lsmTlByProfileLayer[pNorm + "|" + lnUp] = tl;
                    }
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read LSM transmission line parameters: " + ex.Message);
            }
        }

        try
        {
            int profCount = master2.GetImpedanceProfileCount();
            for (int i = 0; i < profCount; i++)
            {
                IPCB_ImpedanceProfile? prof = master2.GetImpedanceProfileByIndex(i);
                if (prof == null) continue;

                string profId = prof.GetState_ID() ?? string.Empty;
                string profName = prof.GetState_Name() ?? string.Empty;
                string dispName = prof.GetState_DisplayName() ?? profName;
                bool isDiff = prof.GetState_IsDiffPair();
                bool isCop = prof.GetState_IsCoplanar();
                string profType = LayerStackHelpers.ProfileTypeName(isDiff, isCop);

                var traceRows = new List<TraceRow>();
                int tc = prof.GetTraceImpedanceCount();
                for (int j = 0; j < tc; j++)
                {
                    IPCB_TraceImpedance? ti = prof.GetTraceImpedanceByIndex(j);
                    if (ti == null) continue;

                    TV7_Layer v7 = ti.GetState_Layer();
                    string layerTok = SafeLayerToken(live, v7);
                    string layerName = string.Empty;
                    try { layerName = live.Board.GetState_LayerStack_V7().GetState_LayerObject_V7(v7)?.GetState_LayerName() ?? string.Empty; } catch { }

                    string? subName = null;
                    string? subId = null;
                    try
                    {
                        IPCB_LayerStack? sub = ti.GetState_SubStack();
                        if (sub != null)
                        {
                            subName = NonEmpty(sub.GetState_Name());
                            subId = NonEmpty(sub.Id());
                        }
                    }
                    catch { }

                    string refTop = SafeLayerToken(live, ti.GetState_RefTopLayer());
                    string refBot = SafeLayerToken(live, ti.GetState_RefBottomLayer());

                    double? propSpeed = null;
                    double rawProp = ti.GetState_PropagationSpeed();
                    if (rawProp > 0 && !double.IsNaN(rawProp) && !double.IsInfinity(rawProp))
                    {
                        propSpeed = Math.Round(rawProp, 4);
                    }

                    double? etch = null;
                    try
                    {
                        double e = ti.GetState_EtchFactor();
                        if (!double.IsNaN(e) && !double.IsInfinity(e)) etch = Math.Round(e, 4);
                    }
                    catch { }

                    bool? useSm = null;
                    double? smBetween = null;
                    double? smOnTop = null;
                    try
                    {
                        useSm = ti.GetState_UseSolderMask();
                        int sb = ti.GetState_SolderMaskThicknessBetweenTraces();
                        int st = ti.GetState_SolderMaskThicknessOnTopOfTraces();
                        if (sb > 0) smBetween = Math.Round(Lengths.FromCoord(sb, unit), 6);
                        if (st > 0) smOnTop = Math.Round(Lengths.FromCoord(st, unit), 6);
                    }
                    catch { }

                    bool? wLocked = null;
                    bool? gLocked = null;
                    double? minW = null;
                    double? maxW = null;
                    double? minG = null;
                    double? maxG = null;
                    try
                    {
                        wLocked = ti.GetState_IsTraceWidthLocked();
                        gLocked = ti.GetState_IsTraceGapLocked();
                        int mnw = ti.GetState_TraceMinWidth();
                        int mxw = ti.GetState_TraceMaxWidth();
                        if (mnw > 0) minW = Math.Round(Lengths.FromCoord(mnw, unit), 6);
                        if (mxw > 0) maxW = Math.Round(Lengths.FromCoord(mxw, unit), 6);
                        if (isDiff)
                        {
                            int mng = ti.GetState_DiffPairMinGap();
                            int mxg = ti.GetState_DiffPairMaxGap();
                            if (mng > 0) minG = Math.Round(Lengths.FromCoord(mng, unit), 6);
                            if (mxg > 0) maxG = Math.Round(Lengths.FromCoord(mxg, unit), 6);
                        }
                    }
                    catch { }

                    // Look up matching LSM transmission line (substack-aware first) for full Simbeor electric params.
                    ILsmSdkTransmissionLine? lsmTl = null;
                    string pNorm = NormalizeGuid(profId);
                    string sNorm = subId != null ? NormalizeGuid(subId) : string.Empty;
                    if (sNorm.Length > 0 && layerName.Length > 0)
                    {
                        lsmTlByProfileStackLayer.TryGetValue(pNorm + "|" + sNorm + "|" + layerName.ToUpperInvariant(), out lsmTl);
                    }

                    if (lsmTl == null && sNorm.Length > 0 && layerTok.Length > 0)
                    {
                        lsmTlByProfileStackLayer.TryGetValue(pNorm + "|" + sNorm + "|" + layerTok.ToUpperInvariant(), out lsmTl);
                    }

                    if (lsmTl == null && layerName.Length > 0)
                    {
                        lsmTlByProfileLayer.TryGetValue(pNorm + "|" + layerName.ToUpperInvariant(), out lsmTl);
                    }

                    if (lsmTl == null && layerTok.Length > 0)
                    {
                        lsmTlByProfileLayer.TryGetValue(pNorm + "|" + layerTok.ToUpperInvariant(), out lsmTl);
                    }

                    string? tlTypeName = null;
                    string? calcMode = null;
                    bool? hasPlating = null;
                    double? ze = null;
                    double? zo = null;
                    double? zcom = null;
                    double? tpNsPerM = null;
                    double? lNhPerM = null;
                    double? cPfPerM = null;
                    string? calcErr = null;

                    if (lsmTl != null)
                    {
                        try { tlTypeName = NonEmpty(lsmTl.GetState_TLTypeName()); } catch { }
                        try { calcMode = LayerStackHelpers.CalcModeName((int)lsmTl.GetState_CalcMode()); } catch { }
                        try { hasPlating = lsmTl.GetState_HasPlating(); } catch { }
                        try
                        {
                            TLsmSdkTLElectricParams ep = lsmTl.GetState_ElectricParameters();
                            double? zeVal = AltiumSdkCompat.TryReadLsmNullableDouble(ep.Ze_ohm);
                            if (zeVal.HasValue)
                            {
                                ze = Math.Round(zeVal.Value, 4);
                                zcom = Math.Round(zeVal.Value * 0.5, 4);
                            }

                            double? zoVal = AltiumSdkCompat.TryReadLsmNullableDouble(ep.Zo_ohm);
                            if (zoVal.HasValue) zo = Math.Round(zoVal.Value, 4);
                            double? tpVal = AltiumSdkCompat.TryReadLsmNullableDouble(ep.TP_ns_per_m);
                            if (tpVal.HasValue) tpNsPerM = Math.Round(tpVal.Value, 4);
                            double? lVal = AltiumSdkCompat.TryReadLsmNullableDouble(ep.L_nH_per_m);
                            if (lVal.HasValue) lNhPerM = Math.Round(lVal.Value, 4);
                            double? cVal = AltiumSdkCompat.TryReadLsmNullableDouble(ep.C_pF_per_m);
                            if (cVal.HasValue) cPfPerM = Math.Round(cVal.Value, 4);
                        }
                        catch { }

                        try
                        {
                            TLsmSdkTLId id = lsmTl.GetState_Id();
                            string tk = AltiumSdkCompat.FormatTlKey(id.ProfileId, id.LayerId, id.StackId);
                            if (tlErrors.TryGetValue(tk, out string? ce)) calcErr = ce;
                        }
                        catch { }
                    }

                    traceRows.Add(new TraceRow(
                        layerTok,
                        subName,
                        refTop.Length > 0 ? refTop : null,
                        refBot.Length > 0 ? refBot : null,
                        ti.GetState_IsEnabled(),
                        FiniteOrZero(ti.GetState_CalculatedImpedance(), 4),
                        FiniteOrZero(ti.GetState_ImpedanceError(), 4),
                        FiniteOrZero(Lengths.FromCoord(ti.GetState_TraceWidth(), unit), 6),
                        isDiff ? FiniteOrZero(Lengths.FromCoord(ti.GetState_DiffPairGap(), unit), 6) : null,
                        isCop ? FiniteOrZero(Lengths.FromCoord(ti.GetState_ClearanceToPlane(), unit), 6) : null,
                        etch,
                        useSm,
                        smBetween,
                        smOnTop,
                        wLocked,
                        gLocked,
                        minW,
                        maxW,
                        minG,
                        maxG,
                        propSpeed,
                        tlTypeName,
                        calcMode,
                        hasPlating,
                        ze,
                        zo,
                        zcom,
                        tpNsPerM,
                        lNhPerM,
                        cPfPerM,
                        calcErr));
                }

                profiles.Add(new ProfileRow(
                    profId,
                    profName,
                    dispName,
                    profType,
                    FiniteOrZero(prof.GetState_Impedance(), 4),
                    FiniteOrZero(prof.GetState_ImpedanceTolerance(), 4),
                    isDiff,
                    isCop,
                    traceRows));
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not read controlled impedance profiles: " + ex.Message);
        }

        return profiles;
    }

    internal static List<DrillPairRow> ReadDrillPairs(LiveBoard live, List<string> warnings)
    {
        var rows = new List<DrillPairRow>();
        try
        {
            int dpCount = live.Board.GetState_DrillLayerPairsCount();
            for (int i = 0; i < dpCount; i++)
            {
                IPCB_DrillLayerPair? dp = live.Board.GetState_LayerPair(i);
                if (dp == null) continue;
                string startToken = string.Empty;
                string stopToken = string.Empty;
                try { startToken = dp.GetState_StartLayer() is IPCB_LayerObject sl ? live.LayerToken(sl.V7_LayerID()) : dp.GetState_LowLayer().ToString(); } catch { }
                try { stopToken = dp.GetState_StopLayer() is IPCB_LayerObject el ? live.LayerToken(el.V7_LayerID()) : dp.GetState_HighLayer().ToString(); } catch { }

                string? dpName = null;
                try { dpName = NonEmpty(dp.GetState_Name()); } catch { }
                string pairType = dp.GetState_DrillLayerPairType().ToString();
                string? viaType = AltiumSdkCompat.TryGetDrillPairViaType(dp);
                bool isBackdrill = dp.GetState_IsBackdrill();
                bool isMicrovia = pairType.IndexOf("MicroVia", StringComparison.OrdinalIgnoreCase) >= 0
                    || (viaType != null && viaType.IndexOf("MicroVia", StringComparison.OrdinalIgnoreCase) >= 0);
                bool? isCounterHole = null;
                try { isCounterHole = dp.IsCounterHole(); } catch { }
                List<string> subs = AltiumSdkCompat.GetDrillPairSubstacks(dp);

                rows.Add(new DrillPairRow(
                    null,
                    dpName,
                    dp.GetState_Description() ?? (startToken + " -> " + stopToken),
                    startToken,
                    stopToken,
                    pairType,
                    viaType,
                    isBackdrill,
                    isMicrovia,
                    isCounterHole,
                    null,
                    subs.Count > 0 ? subs : null));
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not read drill layer pairs: " + ex.Message);
        }

        return rows;
    }

    internal static List<PinPairRow> ReadPinPairs(LiveBoard live, LengthUnit unit, List<string> warnings)
    {
        var rows = new List<PinPairRow>();
        try
        {
            IPCB_PinPairsManager? ppm = live.Board.GetState_PinPairsManager();
            if (ppm != null)
            {
                int ppCount = ppm.GetState_PinPairsCount();
                for (int i = 0; i < ppCount; i++)
                {
                    IPCB_PinPair? pp = ppm.GetState_PinPairs(i);
                    if (pp == null) continue;
                    double? delay = null;
                    double rawDelay = pp.GetState_DelayTotal();
                    if (!double.IsNaN(rawDelay) && !double.IsInfinity(rawDelay))
                    {
                        delay = Math.Round(rawDelay, 4);
                    }

                    double? pkgLen = null;
                    try
                    {
                        long rawPkg = pp.GetState_PinPackageLength();
                        if (rawPkg > 0) pkgLen = Math.Round(Lengths.FromCoord((int)Math.Clamp(rawPkg, int.MinValue, int.MaxValue), unit), 6);
                    }
                    catch { }

                    bool? isBroken = null;
                    try { isBroken = pp.GetState_IsBroken(); } catch { }
                    List<string> pins = AltiumSdkCompat.GetPinPairDescriptors(pp);

                    rows.Add(new PinPairRow(
                        pp.GetState_Name() ?? string.Empty,
                        Math.Round(Lengths.FromCoord((int)Math.Clamp(pp.GetState_Length(), int.MinValue, int.MaxValue), unit), 6),
                        Math.Round(Lengths.FromCoord((int)Math.Clamp(pp.GetState_RoutedLength(), int.MinValue, int.MaxValue), unit), 6),
                        Math.Round(Lengths.FromCoord((int)Math.Clamp(pp.GetState_UnroutedLength(), int.MinValue, int.MaxValue), unit), 6),
                        pkgLen,
                        delay,
                        pp.GetState_NodeCount(),
                        isBroken,
                        pins.Count > 0 ? pins : null));
                }
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not read pin-pairs / xSignals: " + ex.Message);
        }

        return rows;
    }

    // --- Simbeor evaluation internals ---

    private static AltiumSdkCompat.SimbeorEvalOutput RunOneSimbeorEval(
        object innerDoc,
        List<EvalLayerModel> layers,
        int sigIdx,
        int? topRefIdx,
        int? botRefIdx,
        bool isDiffPair,
        bool isCoplanar,
        string mode,
        double traceWidthMm,
        double diffPairGapMm,
        double clearanceToPlaneMm,
        double? targetOhm,
        double etchFactorSimbeor,
        bool useSolderMask,
        double? coatedH1Mm,
        double? coatedH2Mm,
        RoughnessRow roughness,
        string? exportSlsPath)
    {
        LayerStackHelpers.TryParseRoughnessModel(roughness.Model, out int rCode, out _);
        var specs = new List<AltiumSdkCompat.SimbeorLayerSpec>(layers.Count);
        for (int i = 0; i < layers.Count; i++)
        {
            EvalLayerModel l = layers[i];
            bool orientAbove = l.OrientationAbove;
            // For outer bottom-side microstrips (ref above, no ref below), if copper orientation wasn't explicitly set,
            // orient downward ('Below') so the trace faces the bottom solder mask / air rather than embedding inside the core.
            if (i == sigIdx && !l.HasExplicitOrientation && topRefIdx.HasValue && !botRefIdx.HasValue)
            {
                orientAbove = false;
            }

            specs.Add(new AltiumSdkCompat.SimbeorLayerSpec(
                l.Name, l.Kind, l.ThicknessMm, l.Dk, l.Df, l.FrequencyHz, orientAbove));
        }

        var evalSpec = new AltiumSdkCompat.SimbeorEvalSpec(
            specs,
            sigIdx,
            topRefIdx,
            botRefIdx,
            isDiffPair,
            isCoplanar,
            mode,
            traceWidthMm,
            diffPairGapMm,
            clearanceToPlaneMm,
            targetOhm,
            etchFactorSimbeor,
            useSolderMask,
            coatedH1Mm,
            coatedH2Mm,
            rCode,
            roughness.SurfaceRoughnessMm ?? 0.0,
            roughness.RoughnessFactorPercent ?? 2.0,
            exportSlsPath);

        return AltiumSdkCompat.EvaluateWithSimbeor(innerDoc, evalSpec);
    }

    private static SolvedRow BuildSolvedRow(
        AltiumSdkCompat.SimbeorEvalOutput output,
        double? clearanceToPlane,
        double? etchFactor,
        double? targetOhm,
        bool isDiffPair,
        bool isCoplanar,
        LengthUnit unit)
    {
        double? errPct = LayerStackHelpers.ImpedanceErrorPercent(output.ZOhm, targetOhm);
        double? speed = LayerStackHelpers.PropagationSpeedFromDelayNsPerM(output.TpNsPerM);
        return new SolvedRow(
            Math.Round(LayerStackHelpers.FromMillimeters(output.TraceWidthMm, unit), 6),
            isDiffPair && output.DiffPairGapMm.HasValue ? Math.Round(LayerStackHelpers.FromMillimeters(output.DiffPairGapMm.Value, unit), 6) : null,
            isCoplanar ? clearanceToPlane : null,
            etchFactor ?? 0.0,
            Math.Round(output.ZOhm, 4),
            isDiffPair && output.ZDiffOhm.HasValue ? Math.Round(output.ZDiffOhm.Value, 4) : null,
            isDiffPair && output.ZCommonOhm.HasValue ? Math.Round(output.ZCommonOhm.Value, 4) : null,
            output.ZeOhm.HasValue ? Math.Round(output.ZeOhm.Value, 4) : null,
            output.ZoOhm.HasValue ? Math.Round(output.ZoOhm.Value, 4) : null,
            errPct.HasValue ? Math.Round(errPct.Value, 4) : null,
            output.TpNsPerM.HasValue ? Math.Round(output.TpNsPerM.Value, 4) : null,
            speed.HasValue ? Math.Round(speed.Value, 2) : null,
            output.LNhPerM.HasValue ? Math.Round(output.LNhPerM.Value, 4) : null,
            output.CPfPerM.HasValue ? Math.Round(output.CPfPerM.Value, 4) : null);
    }

    private static RoughnessRow ParseRoughnessInput(JsonElement el, RoughnessRow fallback)
    {
        string? rawModel = ObjectEdits.Text(el, "model");
        if (!LayerStackHelpers.TryParseRoughnessModel(rawModel, out _, out string canonical))
        {
            throw OperationException.BadInput("Invalid roughness.model: '" + (rawModel ?? string.Empty) + "'.");
        }

        double sr = ObjectEdits.Number(el, "surface_roughness_mm") ?? fallback.SurfaceRoughnessMm ?? 0.0;
        double rf = ObjectEdits.Number(el, "roughness_factor_percent") ?? fallback.RoughnessFactorPercent ?? 2.0;
        if (sr < 0 || rf < 0)
        {
            throw OperationException.BadInput("Roughness surface_roughness_mm and roughness_factor_percent must be >= 0.");
        }

        return new RoughnessRow(canonical, sr, rf);
    }

    private static void ApplyStackupOverrides(List<EvalLayerModel> layers, JsonElement overridesEl, LengthUnit unit)
    {
        foreach (JsonElement ov in overridesEl.EnumerateArray())
        {
            int? layerIdx = ov.TryGetProperty("layer_index", out JsonElement idxEl) && idxEl.ValueKind == JsonValueKind.Number
                ? idxEl.GetInt32() : null;
            string? selector = ObjectEdits.Text(ov, "layer");
            if (!layerIdx.HasValue && string.IsNullOrWhiteSpace(selector))
            {
                throw OperationException.BadInput("Each stackup_overrides entry must specify 'layer_index' or 'layer'.");
            }

            int match = -1;
            if (layerIdx.HasValue)
            {
                for (int i = 0; i < layers.Count; i++)
                {
                    if (layers[i].Index == layerIdx.Value) { match = i; break; }
                }

                if (match < 0)
                {
                    throw OperationException.NotFound("layer_not_found", $"No stackup layer has index {layerIdx.Value}.");
                }
            }
            else
            {
                match = ResolveEvalLayerIndex(layers, selector!, requireCopper: false, "stackup_overrides.layer");
            }

            EvalLayerModel cur = layers[match];
            double thickMm = ObjectEdits.Number(ov, "thickness") is double th
                ? (th > 0 ? LayerStackHelpers.ToMillimeters(th, unit) : throw OperationException.BadInput("Override thickness must be > 0."))
                : cur.ThicknessMm;
            double dk = ObjectEdits.Number(ov, "dielectric_constant") is double dkv
                ? (dkv > 0 ? dkv : throw OperationException.BadInput("Override dielectric_constant must be > 0."))
                : cur.Dk;
            double df = ObjectEdits.Number(ov, "loss_tangent") is double dfv
                ? (dfv >= 0 ? dfv : throw OperationException.BadInput("Override loss_tangent must be >= 0."))
                : cur.Df;
            double fHz = ObjectEdits.Number(ov, "frequency_ghz") is double fg
                ? (fg > 0 ? fg * 1e9 : throw OperationException.BadInput("Override frequency_ghz must be > 0."))
                : cur.FrequencyHz;

            layers[match] = cur with { ThicknessMm = thickMm, Dk = dk, Df = df, FrequencyHz = fHz };
        }
    }

    private static int ResolveEvalLayerIndex(List<EvalLayerModel> layers, string selector, bool requireCopper, string fieldName)
    {
        string s = selector.Trim();
        // 1. Numeric 1-based physical stack index.
        if (int.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out int numIdx))
        {
            for (int i = 0; i < layers.Count; i++)
            {
                if (layers[i].Index == numIdx)
                {
                    if (requireCopper && layers[i].Kind is not ("signal" or "plane"))
                    {
                        throw OperationException.BadInput($"{fieldName} index {numIdx} ('{layers[i].Name}') is a {layers[i].Kind} layer, not a copper layer.");
                    }

                    return i;
                }
            }
        }

        // 2. Match by LayerId GUID, LayerToken, or Name (case-insensitive).
        var matches = new List<int>();
        string norm = NormalizeKey(s);
        for (int i = 0; i < layers.Count; i++)
        {
            EvalLayerModel l = layers[i];
            if (requireCopper && l.Kind is not ("signal" or "plane")) continue;
            if ((!string.IsNullOrEmpty(l.LayerId) && string.Equals(l.LayerId, s, StringComparison.OrdinalIgnoreCase)) ||
                (!string.IsNullOrEmpty(l.LayerToken) && (string.Equals(l.LayerToken, s, StringComparison.OrdinalIgnoreCase) || NormalizeKey(l.LayerToken) == norm)) ||
                string.Equals(l.Name, s, StringComparison.OrdinalIgnoreCase) ||
                NormalizeKey(l.Name) == norm)
            {
                matches.Add(i);
            }
        }

        if (matches.Count == 1) return matches[0];
        if (matches.Count > 1)
        {
            throw new OperationException(409, "changes_refused",
                $"Ambiguous {fieldName} selector '{s}' matched {matches.Count} stackup layers; specify layer_index or layer_id instead.");
        }

        throw OperationException.NotFound("layer_not_found", $"Layer '{s}' was not found in the stackup.");
    }

    private static int? ResolveReferenceLayerIndex(List<EvalLayerModel> layers, int sigIdx, string? selector, bool searchAbove)
    {
        if (!string.IsNullOrWhiteSpace(selector))
        {
            if (string.Equals(selector!.Trim(), "NONE", StringComparison.OrdinalIgnoreCase))
            {
                return null;
            }

            int idx = ResolveEvalLayerIndex(layers, selector, requireCopper: true, searchAbove ? "ref_top_layer" : "ref_bottom_layer");
            if (searchAbove && idx >= sigIdx)
            {
                throw OperationException.BadInput("ref_top_layer must sit physically above the signal layer.");
            }

            if (!searchAbove && idx <= sigIdx)
            {
                throw OperationException.BadInput("ref_bottom_layer must sit physically below the signal layer.");
            }

            return idx;
        }

        // Auto-infer nearest copper layer above or below the signal layer.
        int step = searchAbove ? -1 : 1;
        for (int i = sigIdx + step; i >= 0 && i < layers.Count; i += step)
        {
            if (layers[i].Kind is "plane" or "signal")
            {
                return i;
            }
        }

        return null;
    }

    private static bool HasAdjacentSolderMask(List<EvalLayerModel> layers, int sigIdx, int? topRefIdx, int? botRefIdx)
    {
        if (!topRefIdx.HasValue)
        {
            for (int i = 0; i < sigIdx; i++)
            {
                if (layers[i].Kind == "solder_mask") return true;
            }
        }

        if (!botRefIdx.HasValue)
        {
            for (int i = sigIdx + 1; i < layers.Count; i++)
            {
                if (layers[i].Kind == "solder_mask") return true;
            }
        }

        return false;
    }

    private static double? GetAdjacentSolderMaskThicknessMm(List<EvalLayerModel> layers, int sigIdx)
    {
        if (sigIdx > 0 && layers[sigIdx - 1].Kind == "solder_mask") return layers[sigIdx - 1].ThicknessMm;
        if (sigIdx + 1 < layers.Count && layers[sigIdx + 1].Kind == "solder_mask") return layers[sigIdx + 1].ThicknessMm;
        return null;
    }

    private static List<EvalLayerModel> CloneEvalLayers(List<EvalLayerModel> src) => new(src);

    // --- JSON writers (strict finite float & non-null string guards for JSON Schema safety) ---

    internal static double FiniteOrZero(double v, int digits)
        => LayerStackHelpers.IsFinite(v) ? Math.Round(v, digits) : 0.0;

    internal static void WriteOptionalFinite(Utf8JsonWriter json, string name, double? v, int digits)
    {
        if (v.HasValue && LayerStackHelpers.IsFinite(v.Value))
        {
            json.WriteNumber(name, Math.Round(v.Value, digits));
        }
    }

    internal static void WriteRoughness(Utf8JsonWriter json, RoughnessRow r)
    {
        json.WriteStartObject();
        json.WriteString("model", r.Model ?? "NONE");
        WriteOptionalFinite(json, "surface_roughness_mm", r.SurfaceRoughnessMm, 6);
        WriteOptionalFinite(json, "roughness_factor_percent", r.RoughnessFactorPercent, 4);
        json.WriteEndObject();
    }

    internal static void WriteElectricalSettings(Utf8JsonWriter json, ElectricalSettingsRow e)
    {
        json.WriteStartObject();
        WriteOptionalFinite(json, "copper_resistance", e.CopperResistance, 6);
        WriteOptionalFinite(json, "via_plating_thickness", e.ViaPlatingThickness, 6);
        WriteOptionalFinite(json, "ambient_temperature_c", e.AmbientTemperatureC, 3);
        WriteOptionalFinite(json, "temperature_rise_c", e.TemperatureRiseC, 3);
        if (e.IsSymmetric.HasValue) json.WriteBoolean("is_symmetric", e.IsSymmetric.Value);
        if (!string.IsNullOrEmpty(e.StackupType)) json.WriteString("stackup_type", e.StackupType);
        json.WriteEndObject();
    }

    internal static void WriteSubStack(Utf8JsonWriter json, SubStackRow s)
    {
        json.WriteStartObject();
        json.WriteString("id", s.Id ?? string.Empty);
        json.WriteString("name", s.Name ?? string.Empty);
        json.WriteBoolean("is_flex", s.IsFlex);
        if (s.IsSymmetric.HasValue) json.WriteBoolean("is_symmetric", s.IsSymmetric.Value);
        if (s.IsMain.HasValue) json.WriteBoolean("is_main", s.IsMain.Value);
        if (!string.IsNullOrEmpty(s.TopSignalLayer)) json.WriteString("top_signal_layer", s.TopSignalLayer);
        if (!string.IsNullOrEmpty(s.BottomSignalLayer)) json.WriteString("bottom_signal_layer", s.BottomSignalLayer);
        if (s.LayerTokens != null)
        {
            json.WriteStartArray("layer_tokens");
            foreach (string t in s.LayerTokens) json.WriteStringValue(t ?? string.Empty);
            json.WriteEndArray();
        }

        WriteOptionalFinite(json, "total_thickness", s.TotalThickness, 6);
        json.WriteEndObject();
    }

    internal static void WriteLayerRow(Utf8JsonWriter json, LayerRow l)
    {
        json.WriteStartObject();
        json.WriteNumber("index", l.Index);
        if (!string.IsNullOrEmpty(l.LayerId)) json.WriteString("layer_id", l.LayerId);
        json.WriteString("name", l.Name ?? string.Empty);
        json.WriteString("layer_token", l.LayerToken ?? string.Empty);
        json.WriteString("kind", l.Kind ?? "other");
        json.WriteNumber("thickness", FiniteOrZero(l.Thickness, 6));
        WriteOptionalFinite(json, "z_top", l.ZTop, 6);
        WriteOptionalFinite(json, "z_bottom", l.ZBottom, 6);
        if (!string.IsNullOrWhiteSpace(l.Material)) json.WriteString("material", l.Material);
        if (!string.IsNullOrWhiteSpace(l.DielectricType)) json.WriteString("dielectric_type", l.DielectricType);
        WriteOptionalFinite(json, "dielectric_constant", l.DielectricConstant, 4);
        WriteOptionalFinite(json, "loss_tangent", l.LossTangent, 6);
        WriteOptionalFinite(json, "pullback", l.Pullback, 6);
        WriteOptionalFinite(json, "solder_mask_expansion", l.SolderMaskExpansion, 6);
        WriteOptionalFinite(json, "copper_weight_oz", l.CopperWeightOz, 4);
        if (!string.IsNullOrEmpty(l.CopperOrientation)) json.WriteString("copper_orientation", l.CopperOrientation);
        if (l.IsStiffener.HasValue) json.WriteBoolean("is_stiffener", l.IsStiffener.Value);
        if (l.Enabled.HasValue) json.WriteBoolean("enabled", l.Enabled.Value);
        if (l.UsedByPrimitives.HasValue) json.WriteBoolean("used_by_primitives", l.UsedByPrimitives.Value);
        if (!string.IsNullOrEmpty(l.Note)) json.WriteString("note", l.Note);
        if (!string.IsNullOrEmpty(l.Comment)) json.WriteString("comment", l.Comment);
        json.WriteEndObject();
    }

    internal static void WriteProfileRow(Utf8JsonWriter json, ProfileRow p)
    {
        json.WriteStartObject();
        json.WriteString("id", p.Id ?? string.Empty);
        json.WriteString("name", p.Name ?? string.Empty);
        json.WriteString("display_name", p.DisplayName ?? string.Empty);
        if (!string.IsNullOrEmpty(p.ProfileType)) json.WriteString("profile_type", p.ProfileType);
        json.WriteNumber("target_ohm", FiniteOrZero(p.TargetOhm, 4));
        json.WriteNumber("tolerance_percent", FiniteOrZero(p.TolerancePercent, 4));
        json.WriteBoolean("is_diff_pair", p.IsDiffPair);
        json.WriteBoolean("is_coplanar", p.IsCoplanar);
        json.WriteStartArray("traces");
        foreach (TraceRow t in p.Traces)
        {
            json.WriteStartObject();
            json.WriteString("layer", t.Layer ?? string.Empty);
            if (!string.IsNullOrEmpty(t.SubStack)) json.WriteString("sub_stack", t.SubStack);
            if (!string.IsNullOrEmpty(t.RefTopLayer)) json.WriteString("ref_top_layer", t.RefTopLayer);
            if (!string.IsNullOrEmpty(t.RefBottomLayer)) json.WriteString("ref_bottom_layer", t.RefBottomLayer);
            json.WriteBoolean("enabled", t.Enabled);
            json.WriteNumber("calculated_ohm", FiniteOrZero(t.CalculatedOhm, 4));
            json.WriteNumber("error_percent", FiniteOrZero(t.ErrorPercent, 4));
            json.WriteNumber("trace_width", FiniteOrZero(t.TraceWidth, 6));
            WriteOptionalFinite(json, "diff_pair_gap", t.DiffPairGap, 6);
            WriteOptionalFinite(json, "clearance_to_plane", t.ClearanceToPlane, 6);
            WriteOptionalFinite(json, "etch_factor", t.EtchFactor, 4);
            if (t.UseSolderMask.HasValue) json.WriteBoolean("use_solder_mask", t.UseSolderMask.Value);
            WriteOptionalFinite(json, "solder_mask_thickness_between_traces", t.SolderMaskBetween, 6);
            WriteOptionalFinite(json, "solder_mask_thickness_on_top_of_traces", t.SolderMaskOnTop, 6);
            if (t.TraceWidthLocked.HasValue) json.WriteBoolean("trace_width_locked", t.TraceWidthLocked.Value);
            if (t.DiffPairGapLocked.HasValue) json.WriteBoolean("diff_pair_gap_locked", t.DiffPairGapLocked.Value);
            WriteOptionalFinite(json, "trace_min_width", t.TraceMinWidth, 6);
            WriteOptionalFinite(json, "trace_max_width", t.TraceMaxWidth, 6);
            WriteOptionalFinite(json, "diff_pair_min_gap", t.DiffPairMinGap, 6);
            WriteOptionalFinite(json, "diff_pair_max_gap", t.DiffPairMaxGap, 6);
            WriteOptionalFinite(json, "propagation_speed", t.PropagationSpeed, 4);
            if (!string.IsNullOrEmpty(t.TlTypeName)) json.WriteString("tl_type_name", t.TlTypeName);
            if (!string.IsNullOrEmpty(t.CalcMode)) json.WriteString("calc_mode", t.CalcMode);
            if (t.HasPlating.HasValue) json.WriteBoolean("has_plating", t.HasPlating.Value);
            WriteOptionalFinite(json, "ze_ohm", t.ZeOhm, 4);
            WriteOptionalFinite(json, "zo_ohm", t.ZoOhm, 4);
            WriteOptionalFinite(json, "z_common_ohm", t.ZCommonOhm, 4);
            WriteOptionalFinite(json, "propagation_delay_ns_per_m", t.PropagationDelayNsPerM, 4);
            WriteOptionalFinite(json, "inductance_nh_per_m", t.InductanceNhPerM, 4);
            WriteOptionalFinite(json, "capacitance_pf_per_m", t.CapacitancePfPerM, 4);
            if (!string.IsNullOrEmpty(t.CalculationError)) json.WriteString("calculation_error", t.CalculationError);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    internal static void WriteDrillPairRow(Utf8JsonWriter json, DrillPairRow dp)
    {
        json.WriteStartObject();
        if (!string.IsNullOrEmpty(dp.Id)) json.WriteString("id", dp.Id);
        if (!string.IsNullOrEmpty(dp.Name)) json.WriteString("name", dp.Name);
        json.WriteString("description", dp.Description ?? string.Empty);
        json.WriteString("start_layer", dp.StartLayer ?? string.Empty);
        json.WriteString("stop_layer", dp.StopLayer ?? string.Empty);
        json.WriteString("pair_type", dp.PairType ?? string.Empty);
        if (!string.IsNullOrEmpty(dp.ViaType)) json.WriteString("via_type", dp.ViaType);
        json.WriteBoolean("is_backdrill", dp.IsBackdrill);
        if (dp.IsMicrovia.HasValue) json.WriteBoolean("is_microvia", dp.IsMicrovia.Value);
        if (dp.IsCounterHole.HasValue) json.WriteBoolean("is_counter_hole", dp.IsCounterHole.Value);
        if (dp.IsSymmetric.HasValue) json.WriteBoolean("is_symmetric", dp.IsSymmetric.Value);
        if (dp.Substacks != null)
        {
            json.WriteStartArray("substacks");
            foreach (string s in dp.Substacks) json.WriteStringValue(s ?? string.Empty);
            json.WriteEndArray();
        }

        json.WriteEndObject();
    }

    internal static void WritePinPairRow(Utf8JsonWriter json, PinPairRow pp)
    {
        json.WriteStartObject();
        json.WriteString("name", pp.Name ?? string.Empty);
        json.WriteNumber("total_length", FiniteOrZero(pp.TotalLength, 6));
        json.WriteNumber("routed_length", FiniteOrZero(pp.RoutedLength, 6));
        json.WriteNumber("unrouted_length", FiniteOrZero(pp.UnroutedLength, 6));
        WriteOptionalFinite(json, "pin_package_length", pp.PinPackageLength, 6);
        WriteOptionalFinite(json, "delay_total_ps", pp.DelayTotalPs, 4);
        json.WriteNumber("node_count", pp.NodeCount);
        if (pp.IsBroken.HasValue) json.WriteBoolean("is_broken", pp.IsBroken.Value);
        if (pp.Pins != null)
        {
            json.WriteStartArray("pins");
            foreach (string p in pp.Pins) json.WriteStringValue(p ?? string.Empty);
            json.WriteEndArray();
        }

        json.WriteEndObject();
    }

    internal static void WriteMaterialItem(Utf8JsonWriter json, AltiumSdkCompat.LsmMaterialItem m, LengthUnit unit)
    {
        json.WriteStartObject();
        json.WriteString("id", m.Id ?? string.Empty);
        json.WriteString("name", m.Name ?? string.Empty);
        if (!string.IsNullOrEmpty(m.Category)) json.WriteString("category", m.Category);
        WriteOptionalFinite(json, "dielectric_constant", m.Dk, 4);
        WriteOptionalFinite(json, "loss_tangent", m.Df, 6);
        if (m.ThicknessMm.HasValue) WriteOptionalFinite(json, "thickness", LayerStackHelpers.FromMillimeters(m.ThicknessMm.Value, unit), 6);
        if (m.Properties.Count > 0)
        {
            json.WriteStartObject("properties");
            foreach (KeyValuePair<string, string> kv in m.Properties) json.WriteString(kv.Key, kv.Value);
            json.WriteEndObject();
        }

        json.WriteEndObject();
    }

    internal static void WriteTemplateItem(Utf8JsonWriter json, AltiumSdkCompat.LsmTemplateItem t)
    {
        json.WriteStartObject();
        json.WriteString("name", t.Name ?? string.Empty);
        if (!string.IsNullOrEmpty(t.Category)) json.WriteString("category", t.Category);
        json.WriteString("uri", t.Uri ?? string.Empty);
        json.WriteBoolean("is_default", t.IsDefault);
        json.WriteBoolean("is_printed", t.IsPrinted);
        json.WriteBoolean("is_single_layer", t.IsSingleLayer);
        json.WriteEndObject();
    }

    private static void WriteSolvedRow(Utf8JsonWriter json, SolvedRow s)
    {
        json.WriteStartObject();
        json.WriteNumber("trace_width", FiniteOrZero(s.TraceWidth, 6));
        WriteOptionalFinite(json, "diff_pair_gap", s.DiffPairGap, 6);
        WriteOptionalFinite(json, "clearance_to_plane", s.ClearanceToPlane, 6);
        json.WriteNumber("etch_factor", FiniteOrZero(s.EtchFactor, 6));
        json.WriteNumber("z_ohm", FiniteOrZero(s.ZOhm, 4));
        WriteOptionalFinite(json, "z_diff_ohm", s.ZDiffOhm, 4);
        WriteOptionalFinite(json, "z_common_ohm", s.ZCommonOhm, 4);
        WriteOptionalFinite(json, "ze_ohm", s.ZeOhm, 4);
        WriteOptionalFinite(json, "zo_ohm", s.ZoOhm, 4);
        WriteOptionalFinite(json, "error_percent", s.ErrorPercent, 4);
        WriteOptionalFinite(json, "propagation_delay_ns_per_m", s.PropagationDelayNsPerM, 4);
        WriteOptionalFinite(json, "propagation_speed_m_per_s", s.PropagationSpeedMPerS, 2);
        WriteOptionalFinite(json, "inductance_nh_per_m", s.InductanceNhPerM, 4);
        WriteOptionalFinite(json, "capacitance_pf_per_m", s.CapacitancePfPerM, 4);
        json.WriteEndObject();
    }

    internal static string SafeLayerToken(LiveBoard live, TV7_Layer layer)
    {
        try
        {
            string tok = live.LayerToken(layer);
            return string.Equals(tok, "NOLAYER", StringComparison.OrdinalIgnoreCase) ? string.Empty : tok;
        }
        catch
        {
            return string.Empty;
        }
    }

    internal static string? NonEmpty(string? s) => string.IsNullOrWhiteSpace(s) ? null : s.Trim();

    internal static string NormalizeGuid(string? s)
        => Guid.TryParse(s, out Guid g) ? g.ToString("D") : (s ?? string.Empty).Trim().ToUpperInvariant();

    internal static string NormalizeKey(string s)
    {
        Span<char> buf = stackalloc char[Math.Min(s.Length, 128)];
        int len = 0;
        foreach (char c in s)
        {
            if (len >= buf.Length) break;
            if (char.IsLetterOrDigit(c)) buf[len++] = char.ToUpperInvariant(c);
        }

        return new string(buf.Slice(0, len));
    }

    // --- Internal DTO records ---

    internal sealed record RoughnessRow(string Model, double? SurfaceRoughnessMm, double? RoughnessFactorPercent);

    internal sealed record ElectricalSettingsRow(
        double? CopperResistance,
        double? ViaPlatingThickness,
        double? AmbientTemperatureC,
        double? TemperatureRiseC,
        bool? IsSymmetric,
        string? StackupType);

    internal sealed record SubStackRow(
        string Id,
        string Name,
        bool IsFlex,
        bool? IsSymmetric,
        bool? IsMain,
        string? TopSignalLayer,
        string? BottomSignalLayer,
        List<string>? LayerTokens,
        double? TotalThickness);

    internal sealed record LayerRow(
        int Index,
        string? LayerId,
        string Name,
        string LayerToken,
        string Kind,
        double Thickness,
        double? ZTop,
        double? ZBottom,
        string? Material,
        string? DielectricType,
        double? DielectricConstant,
        double? LossTangent,
        double? Pullback,
        double? SolderMaskExpansion,
        double? CopperWeightOz,
        string? CopperOrientation,
        bool? IsStiffener,
        bool? Enabled,
        bool? UsedByPrimitives,
        string? Note,
        string? Comment);

    internal sealed record TraceRow(
        string Layer,
        string? SubStack,
        string? RefTopLayer,
        string? RefBottomLayer,
        bool Enabled,
        double CalculatedOhm,
        double ErrorPercent,
        double TraceWidth,
        double? DiffPairGap,
        double? ClearanceToPlane,
        double? EtchFactor,
        bool? UseSolderMask,
        double? SolderMaskBetween,
        double? SolderMaskOnTop,
        bool? TraceWidthLocked,
        bool? DiffPairGapLocked,
        double? TraceMinWidth,
        double? TraceMaxWidth,
        double? DiffPairMinGap,
        double? DiffPairMaxGap,
        double? PropagationSpeed,
        string? TlTypeName,
        string? CalcMode,
        bool? HasPlating,
        double? ZeOhm,
        double? ZoOhm,
        double? ZCommonOhm,
        double? PropagationDelayNsPerM,
        double? InductanceNhPerM,
        double? CapacitancePfPerM,
        string? CalculationError);

    internal sealed record ProfileRow(
        string Id,
        string Name,
        string DisplayName,
        string? ProfileType,
        double TargetOhm,
        double TolerancePercent,
        bool IsDiffPair,
        bool IsCoplanar,
        List<TraceRow> Traces);

    internal sealed record DrillPairRow(
        string? Id,
        string? Name,
        string Description,
        string StartLayer,
        string StopLayer,
        string PairType,
        string? ViaType,
        bool IsBackdrill,
        bool? IsMicrovia,
        bool? IsCounterHole,
        bool? IsSymmetric,
        List<string>? Substacks);

    internal sealed record PinPairRow(
        string Name,
        double TotalLength,
        double RoutedLength,
        double UnroutedLength,
        double? PinPackageLength,
        double? DelayTotalPs,
        int NodeCount,
        bool? IsBroken,
        List<string>? Pins);

    private static bool LsmLayerMatchesKind(ILsmSdkLayer2 lsmLayer, string kind)
    {
        try
        {
            string typeId = lsmLayer.GetState_TypeId() ?? string.Empty;
            if (string.Equals(typeId, Rt_LayerStackManager.Interfaces.Consts.SignalLayerTypeId, StringComparison.OrdinalIgnoreCase))
                return kind == "signal";
            if (string.Equals(typeId, Rt_LayerStackManager.Interfaces.Consts.PlaneLayerTypeId, StringComparison.OrdinalIgnoreCase))
                return kind == "plane";
            if (string.Equals(typeId, Rt_LayerStackManager.Interfaces.Consts.SolderMaskLayerTypeId, StringComparison.OrdinalIgnoreCase))
                return kind == "solder_mask";
            if (string.Equals(typeId, Rt_LayerStackManager.Interfaces.Consts.OverlayLayerTypeId, StringComparison.OrdinalIgnoreCase))
                return kind == "overlay";
            if (string.Equals(typeId, Rt_LayerStackManager.Interfaces.Consts.CoreLayerTypeId, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(typeId, Rt_LayerStackManager.Interfaces.Consts.PrepregLayerTypeId, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(typeId, Rt_LayerStackManager.Interfaces.Consts.DielectricLayerTypeId, StringComparison.OrdinalIgnoreCase))
                return kind == "dielectric";
        }
        catch { }

        return false;
    }

    private sealed record EvalLayerModel(
        int Index,
        string? LayerId,
        string Name,
        string LayerToken,
        string Kind,
        double ThicknessMm,
        double Dk,
        double Df,
        double FrequencyHz,
        bool OrientationAbove,
        bool HasExplicitOrientation);

    private sealed record SolvedRow(
        double TraceWidth,
        double? DiffPairGap,
        double? ClearanceToPlane,
        double EtchFactor,
        double ZOhm,
        double? ZDiffOhm,
        double? ZCommonOhm,
        double? ZeOhm,
        double? ZoOhm,
        double? ErrorPercent,
        double? PropagationDelayNsPerM,
        double? PropagationSpeedMPerS,
        double? InductanceNhPerM,
        double? CapacitancePfPerM);

    private sealed record SweepResultRow(
        string? Label,
        bool Supported,
        string? Topology,
        SolvedRow? Solved,
        string? Error);
}
