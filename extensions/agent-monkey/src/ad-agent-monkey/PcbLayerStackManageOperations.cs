#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Windows.Media.Imaging;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Visual;
using Basic;
using RT_ClientServerInterface;
using RT_PCB;
using Rt_LayerStackManager.Interfaces;
using LsmConsts = Rt_LayerStackManager.Interfaces.Consts;

namespace AgentMonkey.Altium;

/// <summary>
/// Implements <c>manage_layer_stack</c>: comprehensive Layer Stack Manager &amp;
/// controlled-impedance lifecycle (exports, cross-section &amp; stackup PNG
/// diagrams, material/template catalogs, stackup settings, layers, substacks,
/// impedance profiles, trace configs, Simbeor ComputeImpedance, via spans,
/// backdrills, and xSignal pin-pairs).
/// </summary>
internal static class PcbLayerStackManageOperations
{
    internal static void ManageLayerStack(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim();
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units"));
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;
        string? rawDocPath = ObjectEdits.Text(input, "document_path");

        switch (action)
        {
            case "list_materials":
                HandleListMaterials(client, rawDocPath, input, unit, json);
                return;
            case "list_templates":
                HandleListTemplates(client, rawDocPath, unit, json);
                return;
            case "export_stackup":
                HandleExportStackup(client, input, unit, json);
                return;
            case "render_diagram":
                HandleRenderDiagram(client, input, unit, json);
                return;
            case "update_stackup_settings":
                HandleUpdateStackupSettings(client, input, unit, dryRun, json);
                return;
            case "load_stackup":
                HandleLoadStackup(client, input, unit, dryRun, json);
                return;
            case "add_layer":
                HandleAddLayer(client, input, unit, dryRun, json);
                return;
            case "update_layer":
                HandleUpdateLayer(client, input, unit, dryRun, json);
                return;
            case "move_layer":
                HandleMoveLayer(client, input, unit, dryRun, json);
                return;
            case "delete_layer":
                HandleDeleteLayer(client, input, unit, dryRun, json);
                return;
            case "add_substack":
                HandleAddSubstack(client, input, unit, dryRun, json);
                return;
            case "update_substack":
                HandleUpdateSubstack(client, input, unit, dryRun, json);
                return;
            case "delete_substack":
                HandleDeleteSubstack(client, input, unit, dryRun, json);
                return;
            case "create_impedance_profile":
                HandleCreateImpedanceProfile(client, input, unit, dryRun, json);
                return;
            case "update_impedance_profile":
                HandleUpdateImpedanceProfile(client, input, unit, dryRun, json);
                return;
            case "delete_impedance_profile":
                HandleDeleteImpedanceProfile(client, input, unit, dryRun, json);
                return;
            case "update_trace_impedance":
                HandleUpdateTraceImpedance(client, input, unit, dryRun, json);
                return;
            case "compute_impedance":
                HandleComputeImpedance(client, input, unit, dryRun, json);
                return;
            case "create_via_span":
                HandleCreateViaSpan(client, input, unit, dryRun, json);
                return;
            case "update_via_span":
                HandleUpdateViaSpan(client, input, unit, dryRun, json);
                return;
            case "delete_via_span":
                HandleDeleteViaSpan(client, input, unit, dryRun, json);
                return;
            case "create_pin_pair":
                HandleCreatePinPair(client, input, unit, dryRun, json);
                return;
            case "delete_pin_pair":
                HandleDeletePinPair(client, input, unit, dryRun, json);
                return;
            default:
                throw OperationException.BadInput("Unsupported manage_layer_stack action: '" + action + "'.");
        }
    }

    // =========================================================================
    // Read / Export / Render Actions
    // =========================================================================

    private static void HandleListMaterials(IClient client, string? rawDocPath, JsonElement input, LengthUnit unit, Utf8JsonWriter json)
    {
        string? docPath = null;
        object? innerDoc = null;
        bool hasDocProp = input.TryGetProperty("document_path", out JsonElement dpEl) && dpEl.ValueKind == JsonValueKind.String;
        if (hasDocProp)
        {
            docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
            LiveBoard live = LiveBoard.Require(client, docPath);
            ILayerStackDocument? lsmDoc = AltiumSdkCompat.TryOpenLsmDocument(client, live.Board, out _);
            if (lsmDoc != null) innerDoc = AltiumSdkCompat.TryGetInnerStackupDocument(lsmDoc);
        }
        else
        {
            ILayerStackDocument? lsmDoc = AltiumSdkCompat.TryOpenLsmDocument(client, null, out _);
            if (lsmDoc != null) innerDoc = AltiumSdkCompat.TryGetInnerStackupDocument(lsmDoc);
        }

        string? filter = ObjectEdits.Text(input, "material_filter");
        List<AltiumSdkCompat.LsmMaterialItem> mats = AltiumSdkCompat.LsmListMaterials(client, innerDoc, filter);

        WriteManageResult(json, docPath, "list_materials", unit, dryRun: false, applied: false, modified: false,
            materials: mats,
            notes: new[] { $"Returned {mats.Count} material(s) from Altium Material Library." });
    }

    private static void HandleListTemplates(IClient client, string? rawDocPath, LengthUnit unit, Utf8JsonWriter json)
    {
        string? docPath = null;
        ILayerStackDocument? lsmDoc;
        if (rawDocPath != null)
        {
            if (string.IsNullOrWhiteSpace(rawDocPath) || !ReadOperations.TryNormalizeAbsolutePath(rawDocPath, out string norm))
            {
                throw OperationException.BadInput("document_path must be a valid absolute path.");
            }

            docPath = norm;
            LiveBoard live = LiveBoard.Require(client, docPath);
            lsmDoc = AltiumSdkCompat.TryOpenLsmDocument(client, live.Board, out string? err);
            if (lsmDoc == null) throw new OperationException(503, "lsm_unavailable", err ?? "LayerStackManager is unavailable.");
        }
        else
        {
            lsmDoc = AltiumSdkCompat.TryOpenLsmDocument(client, null, out string? err);
            if (lsmDoc == null) throw new OperationException(503, "lsm_unavailable", err ?? "LayerStackManager is unavailable.");
        }

        object? innerDoc = AltiumSdkCompat.TryGetInnerStackupDocument(lsmDoc);
        List<AltiumSdkCompat.LsmTemplateItem> templates = innerDoc != null
            ? AltiumSdkCompat.LsmListTemplates(innerDoc)
            : new List<AltiumSdkCompat.LsmTemplateItem>();

        WriteManageResult(json, docPath, "list_templates", unit, dryRun: false, applied: false, modified: false,
            templates: templates,
            notes: new[] { $"Returned {templates.Count} stackup template(s)." });
    }

    private static void HandleExportStackup(IClient client, JsonElement input, LengthUnit unit, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        string format = (ObjectEdits.Text(input, "export_format") ?? "xml_ext").Trim().ToLowerInvariant();
        string? rawOut = ObjectEdits.Text(input, "output_path");
        string? outPath = null;
        if (!string.IsNullOrWhiteSpace(rawOut))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(rawOut, out string normOut))
            {
                throw OperationException.BadInput("output_path must be a valid absolute file path.");
            }

            outPath = normOut;
        }

        bool includeContent = ObjectEdits.Flag(input, "include_content") ?? (outPath == null);
        ILayerStackManager lsm = RequireLsm(client);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        object? innerDoc = AltiumSdkCompat.TryGetInnerStackupDocument(doc);
        string? content = null;
        var notes = new List<string>();
        var warnings = new List<string>();

        if (format is "stackup" or "xml" or "xml_ext")
        {
            TLayerStackDocumentFormat fmt = format switch
            {
                "stackup" => TLayerStackDocumentFormat.dfDefault,
                "xml" => TLayerStackDocumentFormat.dfXml,
                _ => TLayerStackDocumentFormat.dfXmlExt,
            };

            string serialized = doc.SerializeToString(fmt) ?? string.Empty;
            if (outPath != null)
            {
                LayerStackHelpers.WriteFileAtomically(outPath, new UTF8Encoding(false).GetBytes(serialized));
                notes.Add($"Exported stackup ({format}) to {outPath}.");
            }

            if (includeContent)
            {
                content = serialized;
            }
        }
        else if (format == "csv")
        {
            if (outPath == null) throw OperationException.BadInput("output_path is required for export_format 'csv'.");
            if (innerDoc == null) throw new OperationException(503, "lsm_unavailable", "Internal LSM document unavailable for CSV export.");
            EnsureWritableDestination(outPath);
            if (!AltiumSdkCompat.TryLsmExportDocument(innerDoc, outPath, isSimbeor: false, out string? err))
            {
                throw new OperationException(500, "export_failed", err ?? "CSV export failed.");
            }

            notes.Add($"Exported stackup CSV to {outPath}.");
            if (includeContent && File.Exists(outPath)) content = File.ReadAllText(outPath, Encoding.UTF8);
        }
        else if (format == "simbeor")
        {
            if (outPath == null) throw OperationException.BadInput("output_path is required for export_format 'simbeor'.");
            if (innerDoc == null) throw new OperationException(503, "simbeor_unavailable", "Internal LSM document unavailable for Simbeor .sls export.");
            EnsureWritableDestination(outPath);

            string? profSelector = ObjectEdits.Text(input, "profile");
            if (!string.IsNullOrWhiteSpace(profSelector))
            {
                ILsmSdkStackup st = doc.GetState_Stackup();
                ILsmSdkImpedanceProfile prof = ResolveLsmProfile(st, profSelector!);
                if (!Guid.TryParse(prof.GetState_Id(), out Guid profGuid))
                {
                    throw OperationException.BadInput("Profile does not have a valid GUID.");
                }

                if (!AltiumSdkCompat.TryLsmExportImpedanceProfileToSls(innerDoc, profGuid, outPath, out string? err))
                {
                    throw new OperationException(500, "export_failed", err ?? "Simbeor profile export failed.");
                }

                notes.Add($"Exported impedance profile '{prof.GetState_CustomName() ?? prof.GetState_AutoName()}' to Simbeor solution {outPath}.");
            }
            else
            {
                if (!AltiumSdkCompat.TryLsmExportDocument(innerDoc, outPath, isSimbeor: true, out string? err))
                {
                    throw new OperationException(500, "export_failed", err ?? "Simbeor stackup export failed.");
                }

                notes.Add($"Exported full Simbeor solution to {outPath}.");
            }

            if (includeContent && File.Exists(outPath)) content = File.ReadAllText(outPath, Encoding.UTF8);
        }
        else if (format == "xlsx")
        {
            if (outPath == null) throw OperationException.BadInput("output_path is required for export_format 'xlsx'.");
            EnsureWritableDestination(outPath);
            ILayerStackProvider provider = lsm.GetLayerStackProvider(live.Board);
            try
            {
                IBoardStackReportSettings settings = AltiumSdkCompat.CreateBoardStackReportSettings(provider, unit);
                provider.ExportToXLSX(outPath, settings);
                if (!File.Exists(outPath))
                {
                    throw new OperationException(500, "export_failed", "Altium ExportToXLSX completed without creating " + outPath + ".");
                }

                notes.Add($"Exported board stackup report XLSX to {outPath}.");
            }
            finally
            {
                try { lsm.RemoveLayerStackProvider(live.Board); } catch { }
            }
        }
        else
        {
            throw OperationException.BadInput("Unsupported export_format: '" + format + "'.");
        }

        WriteManageResult(json, live.Path, "export_stackup", unit, dryRun: false, applied: false, modified: false,
            outputPath: outPath, content: content, notes: notes, warnings: warnings);
    }

    private static void HandleRenderDiagram(IClient client, JsonElement input, LengthUnit unit, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        string diagramKind = (ObjectEdits.Text(input, "diagram_kind") ?? "transmission_line").Trim().ToLowerInvariant();
        bool includeBase64 = ObjectEdits.Flag(input, "include_base64") ?? true;
        string? rawOut = ObjectEdits.Text(input, "output_path");
        string? outPath = null;
        if (!string.IsNullOrWhiteSpace(rawOut))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(rawOut, out string normOut))
            {
                throw OperationException.BadInput("output_path must be a valid absolute file path.");
            }

            outPath = normOut;
        }

        if (!includeBase64 && outPath == null)
        {
            throw OperationException.BadInput("render_diagram requires include_base64: true or a valid output_path.");
        }

        byte[] pngBytes;
        var notes = new List<string>();

        if (diagramKind == "transmission_line")
        {
            string? profSelector = ObjectEdits.Text(input, "profile");
            string? layerSelector = ObjectEdits.Text(input, "layer");
            int? layerIdx = OptionalInt(input, "layer_index");
            if (string.IsNullOrWhiteSpace(profSelector))
            {
                throw OperationException.BadInput("render_diagram with diagram_kind 'transmission_line' requires 'profile'.");
            }

            if (string.IsNullOrWhiteSpace(layerSelector) && !layerIdx.HasValue)
            {
                throw OperationException.BadInput("render_diagram with diagram_kind 'transmission_line' requires 'layer' or 'layer_index'.");
            }

            int reqW = Math.Clamp(OptionalInt(input, "width") ?? 640, CaptureHelpers.MinDimension, CaptureHelpers.MaxDimension);
            int reqH = Math.Clamp(OptionalInt(input, "height") ?? 420, CaptureHelpers.MinDimension, CaptureHelpers.MaxDimension);

            ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
            ILsmSdkStackup stackup = doc.GetState_Stackup();
            ILsmSdkLayerStack subStack = ResolveLsmSubstack(stackup, ObjectEdits.Text(input, "sub_stack"));
            ILsmSdkImpedanceProfile profile = ResolveLsmProfile(stackup, profSelector!);
            ILsmSdkLayer2 layer = ResolveLsmLayer(live, subStack, layerSelector, layerIdx);

            if (!Guid.TryParse(profile.GetState_Id(), out Guid profGuid) ||
                !Guid.TryParse(layer.GetState_Id(), out Guid layerGuid) ||
                !Guid.TryParse(subStack.GetState_Id(), out Guid stackGuid))
            {
                throw OperationException.BadInput("Could not resolve GUIDs for profile, layer, and substack.");
            }

            string? b64 = doc.GetTransmissionLineImageBase64(profGuid, layerGuid, stackGuid, reqW, reqH);
            if (string.IsNullOrWhiteSpace(b64))
            {
                // Ensure impedance calculation ran on the document if TLConfig wasn't populated yet.
                doc.ComputeImpedance();
                b64 = doc.GetTransmissionLineImageBase64(profGuid, layerGuid, stackGuid, reqW, reqH);
            }

            if (string.IsNullOrWhiteSpace(b64))
            {
                throw new OperationException(409, "changes_refused",
                    "Altium returned no cross-section diagram for this profile/layer (ensure the trace is enabled and has valid reference layers).");
            }

            string cleanB64 = b64.Trim();
            int commaIdx = cleanB64.IndexOf("base64,", StringComparison.OrdinalIgnoreCase);
            if (commaIdx >= 0) cleanB64 = cleanB64.Substring(commaIdx + 7);
            try
            {
                pngBytes = Convert.FromBase64String(cleanB64);
            }
            catch (FormatException)
            {
                throw new OperationException(500, "render_failed", "Altium returned invalid base64 diagram data.");
            }
            notes.Add($"Rendered transmission-line cross-section diagram for profile '{profile.GetState_CustomName() ?? profile.GetState_AutoName()}' on '{layer.GetState_Name()}'.");
        }
        else if (diagramKind == "board_stackup")
        {
            int reqH = Math.Clamp(OptionalInt(input, "height") ?? 600, CaptureHelpers.MinDimension, CaptureHelpers.MaxDimension);
            ILayerStackManager lsm = RequireLsm(client);
            ILayerStackProvider provider = lsm.GetLayerStackProvider(live.Board);
            string tempPng = Path.Combine(Path.GetTempPath(), "agent-monkey-stackup-" + Guid.NewGuid().ToString("N") + ".png");
            try
            {
                IBoardStackReportSettings settings = AltiumSdkCompat.CreateBoardStackReportSettings(provider, unit);
                provider.ExportLayerStackToImage(reqH, tempPng, settings);
                if (!File.Exists(tempPng))
                {
                    throw new OperationException(500, "render_failed", "Altium ExportLayerStackToImage did not produce an image file.");
                }

                pngBytes = File.ReadAllBytes(tempPng);
                notes.Add($"Rendered board stackup diagram (height={reqH} px).");
            }
            finally
            {
                try { lsm.RemoveLayerStackProvider(live.Board); } catch { }
                try { if (File.Exists(tempPng)) File.Delete(tempPng); } catch { }
            }
        }
        else
        {
            throw OperationException.BadInput("diagram_kind must be 'transmission_line' or 'board_stackup'.");
        }

        pngBytes = EnsurePngBytes(pngBytes);
        if (!CaptureHelpers.IsValidPng(pngBytes, out int imgW, out int imgH))
        {
            string headHex = BitConverter.ToString(pngBytes, 0, Math.Min(pngBytes.Length, 8));
            throw new OperationException(500, "render_failed", $"Altium diagram output ({pngBytes.Length} bytes, head={headHex}) could not be converted to a valid PNG image.");
        }

        if (outPath != null)
        {
            LayerStackHelpers.WriteFileAtomically(outPath, pngBytes);
            notes.Add($"Saved diagram PNG to {outPath}.");
        }

        string? outBase64 = null;
        if (includeBase64)
        {
            if (pngBytes.Length > CaptureHelpers.MaxInlinePngBytes)
            {
                throw new OperationException(413, "image_too_large",
                    $"Rendered PNG ({pngBytes.Length} bytes) exceeds the {CaptureHelpers.MaxInlinePngBytes}-byte inline limit; reduce width/height or pass output_path with include_base64: false.");
            }

            outBase64 = Convert.ToBase64String(pngBytes);
        }

        WriteManageResult(json, live.Path, "render_diagram", unit, dryRun: false, applied: false, modified: false,
            outputPath: outPath,
            mimeType: "image/png",
            imageBase64: outBase64,
            imageWidth: imgW,
            imageHeight: imgH,
            imageBytes: pngBytes.Length,
            notes: notes);
    }

    // =========================================================================
    // Stackup Settings & Load Actions
    // =========================================================================

    private static void HandleUpdateStackupSettings(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        ILsmSdkStackup stackup = doc.GetState_Stackup();

        bool hasRoughness = input.TryGetProperty("roughness", out JsonElement roughEl) && roughEl.ValueKind == JsonValueKind.Object;
        double? cuRes = ObjectEdits.Number(input, "copper_resistance");
        double? viaPlating = ObjectEdits.Number(input, "via_plating_thickness");
        double? ambTemp = ObjectEdits.Number(input, "ambient_temperature_c");
        double? tempRise = ObjectEdits.Number(input, "temperature_rise_c");
        string? symRaw = ObjectEdits.Text(input, "make_symmetric");

        if (!hasRoughness && !cuRes.HasValue && !viaPlating.HasValue && !ambTemp.HasValue && !tempRise.HasValue && string.IsNullOrWhiteSpace(symRaw))
        {
            throw OperationException.BadInput("update_stackup_settings requires at least one of roughness, copper_resistance, via_plating_thickness, ambient_temperature_c, temperature_rise_c, or make_symmetric.");
        }

        int rCode = 0;
        string rName = "NONE";
        double? srMm = null;
        double? rfPct = null;
        if (hasRoughness)
        {
            string? m = ObjectEdits.Text(roughEl, "model");
            if (!LayerStackHelpers.TryParseRoughnessModel(m, out rCode, out rName))
            {
                throw OperationException.BadInput("Invalid roughness.model: '" + (m ?? string.Empty) + "'.");
            }

            srMm = ObjectEdits.Number(roughEl, "surface_roughness_mm");
            rfPct = ObjectEdits.Number(roughEl, "roughness_factor_percent");
            if ((srMm.HasValue && srMm.Value < 0) || (rfPct.HasValue && rfPct.Value < 0))
            {
                throw OperationException.BadInput("Roughness values must be >= 0.");
            }
        }

        int? symCode = null;
        if (!string.IsNullOrWhiteSpace(symRaw))
        {
            if (!LayerStackHelpers.TryParseSymmetryOption(symRaw, out int sc, out _))
            {
                throw OperationException.BadInput("Invalid make_symmetric option: '" + symRaw + "'.");
            }

            symCode = sc;
        }

        if (cuRes.HasValue && (!LayerStackHelpers.IsFinite(cuRes.Value) || cuRes.Value <= 0))
        {
            throw OperationException.BadInput("copper_resistance must be > 0.");
        }

        if (viaPlating.HasValue && (!LayerStackHelpers.IsFinite(viaPlating.Value) || viaPlating.Value < 0))
        {
            throw OperationException.BadInput("via_plating_thickness must be >= 0.");
        }

        if (ambTemp.HasValue && !LayerStackHelpers.IsFinite(ambTemp.Value))
        {
            throw OperationException.BadInput("ambient_temperature_c must be a finite number.");
        }

        if (tempRise.HasValue && (!LayerStackHelpers.IsFinite(tempRise.Value) || tempRise.Value < 0))
        {
            throw OperationException.BadInput("temperature_rise_c must be >= 0.");
        }

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "update_stackup_settings", unit, dryRun: true, applied: false, modified: false,
                roughness: PcbLayerStackOperations.ReadRoughness(live.Board.GetState_MasterStack(), stackup),
                electricalSettings: PcbLayerStackOperations.ReadElectricalSettings(stackup, unit),
                notes: new[] { "Dry run validated stackup settings update.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        if (hasRoughness)
        {
            stackup.SetState_RoughnessModelType((TLsmSdkRoughnessModelType)rCode);
            if (srMm.HasValue) stackup.SetState_RoughnessFactorModelSR_mm(srMm.Value);
            if (rfPct.HasValue) stackup.SetState_RoughnessFactorModelRFPercent(rfPct.Value);
        }

        if (stackup is ILsmSdkStackup2 s2)
        {
            if (cuRes.HasValue) s2.SetState_CopperResistance(cuRes.Value);
            if (viaPlating.HasValue) s2.SetState_ViaPlatingThickness_mil(LayerStackHelpers.ToMillimeters(viaPlating.Value, unit) / LayerStackHelpers.MmPerMil);
            if (ambTemp.HasValue) s2.SetState_AmbientTemperature(ambTemp.Value);
            if (tempRise.HasValue) s2.SetState_TemperatureRise(tempRise.Value);
        }

        object innerDoc = RequireInnerDoc(doc);
        if (!AltiumSdkCompat.TryLsmCommitStackupAdapter(innerDoc, stackup, symCode, out string? stErr))
        {
            throw new OperationException(409, "changes_refused", stErr ?? "Failed to update stackup settings.");
        }

        doc.ComputeImpedance();
        CommitLsmToPcb(client, live, doc);

        ILsmSdkStackup refreshed = OpenLsmDoc(client, live.Board).GetState_Stackup();
        WriteManageResult(json, live.Path, "update_stackup_settings", unit, dryRun: false, applied: true, modified: true,
            roughness: PcbLayerStackOperations.ReadRoughness(live.Board.GetState_MasterStack(), refreshed),
            electricalSettings: PcbLayerStackOperations.ReadElectricalSettings(refreshed, unit),
            notes: new[] { "Updated stackup settings and recomputed controlled impedance.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleLoadStackup(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string? rawLocalFile = ObjectEdits.Text(input, "file_path")?.Trim();
        string? cloudVaultGuid = ObjectEdits.Text(input, "vault_guid")?.Trim();
        string? cloudRevGuid = ObjectEdits.Text(input, "item_revision_guid")?.Trim();
        string? cloudHrid = ObjectEdits.Text(input, "template_hrid")?.Trim();

        bool hasLocal = !string.IsNullOrWhiteSpace(rawLocalFile);
        bool hasCloud = !string.IsNullOrWhiteSpace(cloudRevGuid) || !string.IsNullOrWhiteSpace(cloudHrid);

        if (hasLocal && (hasCloud || !string.IsNullOrWhiteSpace(cloudVaultGuid)))
        {
            throw OperationException.BadInput("load_stackup accepts either local file_path OR Altium 365 template_hrid/item_revision_guid, not both.");
        }

        if (!hasLocal && !hasCloud)
        {
            throw OperationException.BadInput("load_stackup requires either file_path (.stackup/.xml) or item_revision_guid/template_hrid for an Altium 365 stackup template.");
        }

        if (!string.IsNullOrWhiteSpace(cloudVaultGuid) && !AgentMonkey.Core.A365.A365Helpers.IsValidNonZeroGuid(cloudVaultGuid))
        {
            throw OperationException.BadInput("vault_guid must be a valid non-zero GUID.");
        }

        if (!string.IsNullOrWhiteSpace(cloudRevGuid) && !AgentMonkey.Core.A365.A365Helpers.IsValidNonZeroGuid(cloudRevGuid))
        {
            throw OperationException.BadInput("item_revision_guid must be a valid non-zero GUID.");
        }

        if (AgentMonkey.Core.A365.A365Helpers.ContainsLineBreakOrControlChar(cloudHrid))
        {
            throw OperationException.BadInput("template_hrid cannot contain line breaks or control characters.");
        }

        if (hasLocal)
        {
            if (!AgentMonkey.Core.A365.A365Helpers.IsSafeLocalFilePath(rawLocalFile))
            {
                throw OperationException.BadInput("file_path must be a safe local Windows drive path.");
            }

            string checkedLocal = ReadOperations.LongPath(Path.GetFullPath(rawLocalFile!));
            if (AgentMonkey.Core.A365.A365Helpers.HasReparsePointInPath(checkedLocal))
            {
                throw OperationException.BadInput("file_path or a parent directory is a symlink or junction.");
            }
        }

        LiveBoard live = LiveBoard.Require(client, docPath);

        string? tempDir = null;
        string filePath;
        string sourceLabel;
        try
        {
            if (hasCloud)
            {
                (filePath, tempDir, sourceLabel) = A365AuthoringAndReleasesOperations.ResolveCloudStackupTemplateFile(
                    client, cloudVaultGuid, cloudRevGuid, cloudHrid);
            }
            else
            {
                filePath = ReadOperations.RequireAbsolutePath(input, "file_path");
                sourceLabel = filePath;
            }

            if (!LayerStackHelpers.TryValidateStackupFileHeader(filePath, out string? fileErr))
            {
                if (!File.Exists(filePath)) throw OperationException.NotFound("file_not_found", fileErr!);
                throw OperationException.BadInput(fileErr!);
            }

            if (dryRun)
            {
                WriteManageResult(json, live.Path, "load_stackup", unit, dryRun: true, applied: false, modified: false,
                    outputPath: sourceLabel,
                    notes: new[] { $"Dry run validated stackup XML source '{sourceLabel}'.", LayerStackHelpers.OutsideUndoNote });
                return;
            }

            PanelFocusGuard.Preserve(() =>
            {
                ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
                doc.LoadFromFile(filePath, TLayerStackDocumentFormat.dfDefault);
                doc.ComputeImpedance();
                CommitLsmToPcb(client, live, doc);
            });

            WriteManageResult(json, live.Path, "load_stackup", unit, dryRun: false, applied: true, modified: true,
                outputPath: sourceLabel,
                notes: new[] { $"Loaded stackup from '{sourceLabel}' and applied to live PCB.", LayerStackHelpers.OutsideUndoNote });
        }
        finally
        {
            if (tempDir != null)
            {
                A365AuthoringAndReleasesOperations.TryDeleteTempDirectory(tempDir);
            }
        }
    }

    // =========================================================================
    // Layer CRUD Actions
    // =========================================================================

    private static void HandleAddLayer(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        string layerTypeRaw = (ObjectEdits.Text(input, "layer_type") ?? string.Empty).Trim();
        if (layerTypeRaw.Length == 0) throw OperationException.BadInput("add_layer requires 'layer_type'.");
        string typeId = MapLayerTypeToLsmTypeId(layerTypeRaw);

        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack subStack = ResolveLsmSubstack(stackup, ObjectEdits.Text(input, "sub_stack"));
        string stackId = subStack.GetState_Id();

        string? refSelector = ObjectEdits.Text(input, "ref_layer");
        int? refIdx = OptionalInt(input, "ref_layer_index");
        bool insertBefore = ObjectEdits.Flag(input, "insert_before") ?? false;

        ILsmSdkLayer2 refLayer = (!string.IsNullOrWhiteSpace(refSelector) || refIdx.HasValue)
            ? ResolveLsmLayer(live, subStack, refSelector, refIdx)
            : GetDefaultAnchorLayer(subStack);

        ILsmSdkLayerEditor layerEditor = doc.GetDocumentEditor().GetLayerEditor();
        if (!layerEditor.CanInsertDefaultLayer(typeId, stackId, refLayer.GetState_Id(), insertBefore))
        {
            throw new OperationException(409, "changes_refused",
                $"Altium Layer Stack Manager cannot insert layer_type '{layerTypeRaw}' {(insertBefore ? "before" : "after")} '{refLayer.GetState_Name()}'.");
        }

        ValidateLayerPropertiesInput(input);
        string? subStackSel = ObjectEdits.Text(input, "sub_stack");

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "add_layer", unit, dryRun: true, applied: false, modified: false,
                notes: new[] { $"Dry run validated adding '{layerTypeRaw}' {(insertBefore ? "before" : "after")} '{refLayer.GetState_Name()}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        string newGuid = Guid.NewGuid().ToString("D");
        ILsmSdkLayer added = layerEditor.InsertDefaultLayer(typeId, stackId, refLayer.GetState_Id(), insertBefore, newGuid);
        if (added is ILsmSdkLayer2 added2)
        {
            ApplyLayerProperties(added2, doc, stackId, input, unit);
            if (Guid.TryParse(stackId, out Guid sGuid))
            {
                object innerDoc = RequireInnerDoc(doc);
                if (!AltiumSdkCompat.TryLsmCommitLayerAdapter(innerDoc, added2, sGuid, out string? updErr))
                {
                    throw new OperationException(409, "changes_refused", updErr ?? "Failed to update added layer.");
                }
            }
        }

        doc.ComputeImpedance();
        CommitLsmToPcb(client, live, doc);

        PcbLayerStackOperations.LayerRow? receipt = ReadBackLayerRow(client, live, added.GetState_Id(), subStackSel, unit);
        WriteManageResult(json, live.Path, "add_layer", unit, dryRun: false, applied: true, modified: true,
            layer: receipt,
            notes: new[] { $"Added layer '{added.GetState_Name()}' ({layerTypeRaw}).", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleUpdateLayer(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        string? selector = ObjectEdits.Text(input, "layer");
        int? layerIdx = OptionalInt(input, "layer_index");
        if (string.IsNullOrWhiteSpace(selector) && !layerIdx.HasValue)
        {
            throw OperationException.BadInput("update_layer requires 'layer' or 'layer_index'.");
        }

        ValidateLayerPropertiesInput(input);
        string? subStackSel = ObjectEdits.Text(input, "sub_stack");

        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack subStack = ResolveLsmSubstack(stackup, subStackSel);
        ILsmSdkLayer2 target = ResolveLsmLayer(live, subStack, selector, layerIdx);
        string targetId = target.GetState_Id();
        string stackId = subStack.GetState_Id();

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "update_layer", unit, dryRun: true, applied: false, modified: false,
                layer: ReadBackLayerRow(client, live, targetId, subStackSel, unit),
                notes: new[] { $"Dry run validated updating layer '{target.GetState_Name()}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        ApplyLayerProperties(target, doc, stackId, input, unit);
        if (Guid.TryParse(stackId, out Guid sGuid))
        {
            object innerDoc = RequireInnerDoc(doc);
            if (!AltiumSdkCompat.TryLsmCommitLayerAdapter(innerDoc, target, sGuid, out string? updErr))
            {
                throw new OperationException(409, "changes_refused", updErr ?? "Failed to update layer.");
            }
        }

        doc.ComputeImpedance();
        CommitLsmToPcb(client, live, doc);

        WriteManageResult(json, live.Path, "update_layer", unit, dryRun: false, applied: true, modified: true,
            layer: ReadBackLayerRow(client, live, targetId, subStackSel, unit),
            notes: new[] { $"Updated layer '{target.GetState_Name()}' and recomputed impedance.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleMoveLayer(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        string? selector = ObjectEdits.Text(input, "layer");
        int? layerIdx = OptionalInt(input, "layer_index");
        string? refSelector = ObjectEdits.Text(input, "ref_layer");
        int? refIdx = OptionalInt(input, "ref_layer_index");
        bool insertBefore = ObjectEdits.Flag(input, "insert_before") ?? false;

        if ((string.IsNullOrWhiteSpace(selector) && !layerIdx.HasValue) || (string.IsNullOrWhiteSpace(refSelector) && !refIdx.HasValue))
        {
            throw OperationException.BadInput("move_layer requires target ('layer'/'layer_index') and anchor ('ref_layer'/'ref_layer_index').");
        }

        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack subStack = ResolveLsmSubstack(stackup, ObjectEdits.Text(input, "sub_stack"));
        ILsmSdkLayer2 target = ResolveLsmLayer(live, subStack, selector, layerIdx);
        ILsmSdkLayer2 anchor = ResolveLsmLayer(live, subStack, refSelector, refIdx);
        string stackId = subStack.GetState_Id();

        ILsmSdkLayerEditor layerEditor = doc.GetDocumentEditor().GetLayerEditor();
        if (!layerEditor.CanMoveLayer(target.GetState_Id(), stackId, anchor.GetState_Id(), insertBefore))
        {
            throw new OperationException(409, "changes_refused",
                $"Altium Layer Stack Manager cannot move '{target.GetState_Name()}' {(insertBefore ? "before" : "after")} '{anchor.GetState_Name()}'.");
        }

        string? subStackSel = ObjectEdits.Text(input, "sub_stack");
        if (dryRun)
        {
            WriteManageResult(json, live.Path, "move_layer", unit, dryRun: true, applied: false, modified: false,
                layer: ReadBackLayerRow(client, live, target.GetState_Id(), subStackSel, unit),
                notes: new[] { $"Dry run validated moving '{target.GetState_Name()}' {(insertBefore ? "before" : "after")} '{anchor.GetState_Name()}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        layerEditor.MoveLayer(target.GetState_Id(), stackId, anchor.GetState_Id(), insertBefore);
        doc.ComputeImpedance();
        CommitLsmToPcb(client, live, doc);

        WriteManageResult(json, live.Path, "move_layer", unit, dryRun: false, applied: true, modified: true,
            layer: ReadBackLayerRow(client, live, target.GetState_Id(), subStackSel, unit),
            notes: new[] { $"Moved layer '{target.GetState_Name()}'.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleDeleteLayer(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        string? selector = ObjectEdits.Text(input, "layer");
        int? layerIdx = OptionalInt(input, "layer_index");
        if (string.IsNullOrWhiteSpace(selector) && !layerIdx.HasValue)
        {
            throw OperationException.BadInput("delete_layer requires 'layer' or 'layer_index'.");
        }

        string? subStackSel = ObjectEdits.Text(input, "sub_stack");
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack subStack = ResolveLsmSubstack(stackup, subStackSel);
        ILsmSdkLayer2 target = ResolveLsmLayer(live, subStack, selector, layerIdx);
        string targetId = target.GetState_Id();
        string stackId = subStack.GetState_Id();

        if (target.GetState_HasPrimitives())
        {
            throw new OperationException(409, "changes_refused",
                $"Cannot delete layer '{target.GetState_Name()}' because it currently contains PCB primitives.");
        }

        ILsmSdkLayerEditor layerEditor = doc.GetDocumentEditor().GetLayerEditor();
        if (!layerEditor.CanDeleteLayer(targetId, stackId))
        {
            throw new OperationException(409, "changes_refused",
                $"Altium Layer Stack Manager refused deleting layer '{target.GetState_Name()}'.");
        }

        // Snapshot before deleting so we never touch a destroyed COM reference afterward.
        PcbLayerStackOperations.LayerRow? snapshot = ReadBackLayerRow(client, live, targetId, subStackSel, unit);
        if (dryRun)
        {
            WriteManageResult(json, live.Path, "delete_layer", unit, dryRun: true, applied: false, modified: false,
                layer: snapshot,
                notes: new[] { $"Dry run validated deleting layer '{target.GetState_Name()}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        layerEditor.DeleteLayer(targetId, stackId);
        doc.ComputeImpedance();
        CommitLsmToPcb(client, live, doc);

        WriteManageResult(json, live.Path, "delete_layer", unit, dryRun: false, applied: true, modified: true,
            layer: snapshot,
            notes: new[] { $"Deleted layer '{snapshot?.Name ?? targetId}'.", LayerStackHelpers.OutsideUndoNote });
    }

    // =========================================================================
    // Substack (Rigid-Flex) CRUD Actions
    // =========================================================================

    private static void HandleAddSubstack(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack refStack = ResolveLsmSubstack(stackup, ObjectEdits.Text(input, "ref_sub_stack"));
        bool insertBefore = ObjectEdits.Flag(input, "insert_before") ?? false;
        ILsmSdkLayerStackEditor stEditor = doc.GetDocumentEditor().GetLayerStackEditor();

        if (!stEditor.CanInsertDefaultStack(refStack.GetState_Id(), insertBefore))
        {
            throw new OperationException(409, "changes_refused",
                "Altium Layer Stack Manager cannot insert a substack on this board (ensure Rigid-Flex feature is enabled if required).");
        }

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "add_substack", unit, dryRun: true, applied: false, modified: false,
                notes: new[] { "Dry run validated adding a substack.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        string newId = Guid.NewGuid().ToString("D");
        ILsmSdkLayerStack created = stEditor.InsertDefaultStack(refStack.GetState_Id(), insertBefore, newId);
        if (ObjectEdits.Text(input, "name") is string nm && !string.IsNullOrWhiteSpace(nm)) created.SetState_Name(nm.Trim());
        if (ObjectEdits.Flag(input, "is_flex") is bool flx) created.SetState_IsFlex(flx);
        if (ObjectEdits.Flag(input, "is_symmetric") is bool sym) created.SetState_IsSymmetric(sym);
        object innerDoc = RequireInnerDoc(doc);
        if (!AltiumSdkCompat.TryLsmCommitSubstackAdapter(innerDoc, created, out string? subErr))
        {
            throw new OperationException(409, "changes_refused", subErr ?? "Failed to update created substack.");
        }

        CommitLsmToPcb(client, live, doc);

        var row = new PcbLayerStackOperations.SubStackRow(created.GetState_Id() ?? string.Empty, created.GetState_Name() ?? string.Empty, created.GetState_IsFlex(), created.GetState_IsSymmetric(), false, null, null, null, null);
        WriteManageResult(json, live.Path, "add_substack", unit, dryRun: false, applied: true, modified: true,
            substack: row,
            notes: new[] { $"Added substack '{row.Name}'.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleUpdateSubstack(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack target = ResolveLsmSubstack(stackup, ObjectEdits.Text(input, "sub_stack"));

        if (dryRun)
        {
            var pre = new PcbLayerStackOperations.SubStackRow(target.GetState_Id() ?? string.Empty, target.GetState_Name() ?? string.Empty, target.GetState_IsFlex(), target.GetState_IsSymmetric(), null, null, null, null, null);
            WriteManageResult(json, live.Path, "update_substack", unit, dryRun: true, applied: false, modified: false,
                substack: pre,
                notes: new[] { $"Dry run validated updating substack '{pre.Name}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        if (ObjectEdits.Text(input, "name") is string nm && !string.IsNullOrWhiteSpace(nm)) target.SetState_Name(nm.Trim());
        if (ObjectEdits.Flag(input, "is_flex") is bool flx) target.SetState_IsFlex(flx);
        if (ObjectEdits.Flag(input, "is_symmetric") is bool sym) target.SetState_IsSymmetric(sym);
        object innerDoc = RequireInnerDoc(doc);
        if (!AltiumSdkCompat.TryLsmCommitSubstackAdapter(innerDoc, target, out string? subErr))
        {
            throw new OperationException(409, "changes_refused", subErr ?? "Failed to update substack.");
        }

        CommitLsmToPcb(client, live, doc);
        var post = new PcbLayerStackOperations.SubStackRow(target.GetState_Id() ?? string.Empty, target.GetState_Name() ?? string.Empty, target.GetState_IsFlex(), target.GetState_IsSymmetric(), null, null, null, null, null);
        WriteManageResult(json, live.Path, "update_substack", unit, dryRun: false, applied: true, modified: true,
            substack: post,
            notes: new[] { $"Updated substack '{post.Name}'.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleDeleteSubstack(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string? selector = ObjectEdits.Text(input, "sub_stack");
        if (string.IsNullOrWhiteSpace(selector)) throw OperationException.BadInput("delete_substack requires 'sub_stack'.");

        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack target = ResolveLsmSubstack(stackup, selector);
        ILsmSdkLayerStackEditor stEditor = doc.GetDocumentEditor().GetLayerStackEditor();

        if (!stEditor.CanDeleteStack(target.GetState_Id()))
        {
            throw new OperationException(409, "changes_refused", $"Cannot delete substack '{target.GetState_Name()}'.");
        }

        var snap = new PcbLayerStackOperations.SubStackRow(target.GetState_Id() ?? string.Empty, target.GetState_Name() ?? string.Empty, target.GetState_IsFlex(), target.GetState_IsSymmetric(), null, null, null, null, null);
        if (dryRun)
        {
            WriteManageResult(json, live.Path, "delete_substack", unit, dryRun: true, applied: false, modified: false,
                substack: snap,
                notes: new[] { $"Dry run validated deleting substack '{snap.Name}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        stEditor.DeleteStack(target.GetState_Id());
        CommitLsmToPcb(client, live, doc);
        WriteManageResult(json, live.Path, "delete_substack", unit, dryRun: false, applied: true, modified: true,
            substack: snap,
            notes: new[] { $"Deleted substack '{snap.Name}'.", LayerStackHelpers.OutsideUndoNote });
    }

    // =========================================================================
    // Impedance Profile & Trace Actions + ComputeImpedance
    // =========================================================================

    private static void HandleCreateImpedanceProfile(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);

        string name = (ObjectEdits.Text(input, "name") ?? string.Empty).Trim();
        string typeRaw = (ObjectEdits.Text(input, "profile_type") ?? "SINGLE").Trim();
        if (!LayerStackHelpers.TryParseProfileType(typeRaw, out int typeCode, out string canonicalType))
        {
            throw OperationException.BadInput("Invalid profile_type: '" + typeRaw + "'.");
        }

        double targetOhm = ObjectEdits.Number(input, "target_ohm") ?? (typeCode is 1 or 3 ? 100.0 : 50.0);
        double tolPct = ObjectEdits.Number(input, "tolerance_percent") ?? 10.0;
        if (targetOhm <= 0 || tolPct < 0)
        {
            throw OperationException.BadInput("target_ohm must be > 0 and tolerance_percent must be >= 0.");
        }

        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        object innerDoc = RequireInnerDoc(doc);

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "create_impedance_profile", unit, dryRun: true, applied: false, modified: false,
                notes: new[] { $"Dry run validated creating {canonicalType} impedance profile '{name}' ({targetOhm} Ohm +/- {tolPct}%).", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        Guid? createdId = AltiumSdkCompat.TryLsmCreateImpedanceProfile(innerDoc, name, typeCode, targetOhm, tolPct, out string? err);
        if (!createdId.HasValue)
        {
            throw new OperationException(409, "changes_refused", err ?? "Failed to create impedance profile.");
        }

        doc.ComputeImpedance();
        CommitLsmToPcb(client, live, doc);

        PcbLayerStackOperations.ProfileRow? receipt = ReadBackProfileRow(client, live, createdId.Value.ToString("D"), unit);
        WriteManageResult(json, live.Path, "create_impedance_profile", unit, dryRun: false, applied: true, modified: true,
            profile: receipt,
            notes: new[] { $"Created {canonicalType} impedance profile '{receipt?.Name ?? name}' and computed trace geometries via Simbeor.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleUpdateImpedanceProfile(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string? profSelector = ObjectEdits.Text(input, "profile");
        if (string.IsNullOrWhiteSpace(profSelector)) throw OperationException.BadInput("update_impedance_profile requires 'profile'.");

        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        object innerDoc = RequireInnerDoc(doc);
        ILsmSdkImpedanceProfile existing = ResolveLsmProfile(doc.GetState_Stackup(), profSelector!);
        if (!Guid.TryParse(existing.GetState_Id(), out Guid profGuid))
        {
            throw OperationException.BadInput("Profile does not have a valid GUID.");
        }

        string? newName = ObjectEdits.Text(input, "name");
        int? newTypeCode = null;
        if (ObjectEdits.Text(input, "profile_type") is string rawT && !string.IsNullOrWhiteSpace(rawT))
        {
            if (!LayerStackHelpers.TryParseProfileType(rawT, out int tc, out _))
            {
                throw OperationException.BadInput("Invalid profile_type: '" + rawT + "'.");
            }

            newTypeCode = tc;
        }

        double? targetOhm = ObjectEdits.Number(input, "target_ohm");
        double? tolPct = ObjectEdits.Number(input, "tolerance_percent");
        if ((targetOhm.HasValue && targetOhm.Value <= 0) || (tolPct.HasValue && tolPct.Value < 0))
        {
            throw OperationException.BadInput("target_ohm must be > 0 and tolerance_percent must be >= 0.");
        }

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "update_impedance_profile", unit, dryRun: true, applied: false, modified: false,
                profile: ReadBackProfileRow(client, live, existing.GetState_Id(), unit),
                notes: new[] { $"Dry run validated updating impedance profile '{existing.GetState_CustomName() ?? existing.GetState_AutoName()}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        if (!AltiumSdkCompat.TryLsmUpdateImpedanceProfile(innerDoc, profGuid, newName, newTypeCode, targetOhm, tolPct, out string? err))
        {
            throw new OperationException(409, "changes_refused", err ?? "Failed to update impedance profile.");
        }

        doc.ComputeImpedance();
        CommitLsmToPcb(client, live, doc);

        PcbLayerStackOperations.ProfileRow? receipt = ReadBackProfileRow(client, live, profGuid.ToString("D"), unit);
        WriteManageResult(json, live.Path, "update_impedance_profile", unit, dryRun: false, applied: true, modified: true,
            profile: receipt,
            notes: new[] { $"Updated impedance profile '{receipt?.Name ?? profSelector}' and recomputed via Simbeor.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleDeleteImpedanceProfile(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string? profSelector = ObjectEdits.Text(input, "profile");
        if (string.IsNullOrWhiteSpace(profSelector)) throw OperationException.BadInput("delete_impedance_profile requires 'profile'.");

        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        object innerDoc = RequireInnerDoc(doc);
        ILsmSdkImpedanceProfile existing = ResolveLsmProfile(doc.GetState_Stackup(), profSelector!);
        if (!Guid.TryParse(existing.GetState_Id(), out Guid profGuid))
        {
            throw OperationException.BadInput("Profile does not have a valid GUID.");
        }

        PcbLayerStackOperations.ProfileRow? snapshot = ReadBackProfileRow(client, live, existing.GetState_Id(), unit);
        if (dryRun)
        {
            WriteManageResult(json, live.Path, "delete_impedance_profile", unit, dryRun: true, applied: false, modified: false,
                profile: snapshot,
                notes: new[] { $"Dry run validated deleting impedance profile '{snapshot?.Name ?? profSelector}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        if (!AltiumSdkCompat.TryLsmDeleteImpedanceProfile(innerDoc, profGuid, out string? err))
        {
            throw new OperationException(409, "changes_refused", err ?? "Failed to delete impedance profile.");
        }

        CommitLsmToPcb(client, live, doc);
        WriteManageResult(json, live.Path, "delete_impedance_profile", unit, dryRun: false, applied: true, modified: true,
            profile: snapshot,
            notes: new[] { $"Deleted impedance profile '{snapshot?.Name ?? profSelector}'.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleUpdateTraceImpedance(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string? profSelector = ObjectEdits.Text(input, "profile");
        string? layerSelector = ObjectEdits.Text(input, "layer");
        int? layerIdx = OptionalInt(input, "layer_index");
        if (string.IsNullOrWhiteSpace(profSelector)) throw OperationException.BadInput("update_trace_impedance requires 'profile'.");
        if (string.IsNullOrWhiteSpace(layerSelector) && !layerIdx.HasValue) throw OperationException.BadInput("update_trace_impedance requires 'layer' or 'layer_index'.");

        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        object innerDoc = RequireInnerDoc(doc);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack subStack = ResolveLsmSubstack(stackup, ObjectEdits.Text(input, "sub_stack"));
        ILsmSdkImpedanceProfile prof = ResolveLsmProfile(stackup, profSelector!);
        ILsmSdkLayer2 layer = ResolveLsmLayer(live, subStack, layerSelector, layerIdx);

        if (!Guid.TryParse(prof.GetState_Id(), out Guid profGuid) ||
            !Guid.TryParse(layer.GetState_Id(), out Guid layerGuid) ||
            !Guid.TryParse(subStack.GetState_Id(), out Guid stackGuid))
        {
            throw OperationException.BadInput("Could not parse GUIDs for profile, layer, and substack.");
        }

        int? calcModeCode = null;
        if (ObjectEdits.Text(input, "calc_mode") is string cmRaw && !string.IsNullOrWhiteSpace(cmRaw))
        {
            if (!LayerStackHelpers.TryParseCalcMode(cmRaw, out int cmc, out _))
            {
                throw OperationException.BadInput("Invalid calc_mode: '" + cmRaw + "'.");
            }

            calcModeCode = cmc;
        }

        Guid? topRefGuid = null;
        bool clearTopRef = false;
        if (ObjectEdits.Text(input, "ref_top_layer") is string rtRaw && !string.IsNullOrWhiteSpace(rtRaw))
        {
            if (string.Equals(rtRaw.Trim(), "NONE", StringComparison.OrdinalIgnoreCase)) clearTopRef = true;
            else
            {
                ILsmSdkLayer2 rl = ResolveLsmLayer(live, subStack, rtRaw, null);
                if (Guid.TryParse(rl.GetState_Id(), out Guid g)) topRefGuid = g;
            }
        }

        Guid? botRefGuid = null;
        bool clearBotRef = false;
        if (ObjectEdits.Text(input, "ref_bottom_layer") is string rbRaw && !string.IsNullOrWhiteSpace(rbRaw))
        {
            if (string.Equals(rbRaw.Trim(), "NONE", StringComparison.OrdinalIgnoreCase)) clearBotRef = true;
            else
            {
                ILsmSdkLayer2 rl = ResolveLsmLayer(live, subStack, rbRaw, null);
                if (Guid.TryParse(rl.GetState_Id(), out Guid g)) botRefGuid = g;
            }
        }

        double? etch = ObjectEdits.Number(input, "etch_factor");
        if (etch.HasValue && (!LayerStackHelpers.IsFinite(etch.Value) || etch.Value < 0)) throw OperationException.BadInput("etch_factor must be >= 0.");

        double? rawW = ObjectEdits.Number(input, "trace_width");
        if (rawW.HasValue && (!LayerStackHelpers.IsFinite(rawW.Value) || rawW.Value <= 0)) throw OperationException.BadInput("trace_width must be > 0.");
        double? rawG = ObjectEdits.Number(input, "diff_pair_gap");
        if (rawG.HasValue && (!LayerStackHelpers.IsFinite(rawG.Value) || rawG.Value <= 0)) throw OperationException.BadInput("diff_pair_gap must be > 0.");
        double? rawC = ObjectEdits.Number(input, "clearance_to_plane");
        if (rawC.HasValue && (!LayerStackHelpers.IsFinite(rawC.Value) || rawC.Value <= 0)) throw OperationException.BadInput("clearance_to_plane must be > 0.");
        double? rawH1 = ObjectEdits.Number(input, "solder_mask_thickness_between_traces");
        if (rawH1.HasValue && (!LayerStackHelpers.IsFinite(rawH1.Value) || rawH1.Value < 0)) throw OperationException.BadInput("solder_mask_thickness_between_traces must be >= 0.");
        double? rawH2 = ObjectEdits.Number(input, "solder_mask_thickness_on_top_of_traces");
        if (rawH2.HasValue && (!LayerStackHelpers.IsFinite(rawH2.Value) || rawH2.Value < 0)) throw OperationException.BadInput("solder_mask_thickness_on_top_of_traces must be >= 0.");

        double? wMm = rawW.HasValue ? LayerStackHelpers.ToMillimeters(rawW.Value, unit) : null;
        double? gMm = rawG.HasValue ? LayerStackHelpers.ToMillimeters(rawG.Value, unit) : null;
        double? cMm = rawC.HasValue ? LayerStackHelpers.ToMillimeters(rawC.Value, unit) : null;
        // CoatedHeight1 = between traces, CoatedHeight2 = on top of traces.
        double? h1Mm = rawH1.HasValue ? LayerStackHelpers.ToMillimeters(rawH1.Value, unit) : null;
        double? h2Mm = rawH2.HasValue ? LayerStackHelpers.ToMillimeters(rawH2.Value, unit) : null;

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "update_trace_impedance", unit, dryRun: true, applied: false, modified: false,
                profile: ReadBackProfileRow(client, live, profGuid.ToString("D"), unit),
                notes: new[] { $"Dry run validated updating trace configuration on '{layer.GetState_Name()}' for profile '{prof.GetState_CustomName() ?? prof.GetState_AutoName()}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        var spec = new AltiumSdkCompat.LsmTraceUpdateSpec(
            profGuid,
            layerGuid,
            stackGuid,
            ObjectEdits.Flag(input, "enabled"),
            calcModeCode,
            topRefGuid,
            clearTopRef,
            botRefGuid,
            clearBotRef,
            wMm,
            gMm,
            cMm,
            etch,
            ObjectEdits.Flag(input, "use_solder_mask"),
            h1Mm,
            h2Mm,
            ObjectEdits.Flag(input, "has_plating"));

        if (!AltiumSdkCompat.TryLsmUpdateTransmissionLine(innerDoc, spec, out string? err))
        {
            throw new OperationException(409, "changes_refused", err ?? "Failed to update transmission line configuration.");
        }

        doc.ComputeImpedance();
        CommitLsmToPcb(client, live, doc);

        PcbLayerStackOperations.ProfileRow? receipt = ReadBackProfileRow(client, live, profGuid.ToString("D"), unit);
        WriteManageResult(json, live.Path, "update_trace_impedance", unit, dryRun: false, applied: true, modified: true,
            profile: receipt,
            notes: new[] { $"Updated trace impedance configuration on '{layer.GetState_Name()}' and recomputed via Simbeor.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleComputeImpedance(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "compute_impedance", unit, dryRun: true, applied: false, modified: false,
                profiles: ReadBackAllProfiles(client, live, unit),
                notes: new[] { "Dry run: would run Simbeor ComputeImpedance() and apply updated trace geometries to the live PCB.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        doc.ComputeImpedance();
        CommitLsmToPcb(client, live, doc);

        List<PcbLayerStackOperations.ProfileRow> profiles = ReadBackAllProfiles(client, live, unit);
        WriteManageResult(json, live.Path, "compute_impedance", unit, dryRun: false, applied: true, modified: true,
            profiles: profiles,
            notes: new[] { $"Recomputed {profiles.Count} controlled impedance profile(s) with Simbeor and synced to live PCB.", LayerStackHelpers.OutsideUndoNote });
    }

    // =========================================================================
    // Via Span & Backdrill Actions
    // =========================================================================

    private static void HandleCreateViaSpan(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string? startSel = ObjectEdits.Text(input, "start_layer");
        string? stopSel = ObjectEdits.Text(input, "stop_layer");
        string typeRaw = (ObjectEdits.Text(input, "via_type") ?? "BLIND").Trim();
        if (string.IsNullOrWhiteSpace(startSel) || string.IsNullOrWhiteSpace(stopSel))
        {
            throw OperationException.BadInput("create_via_span requires 'start_layer' and 'stop_layer'.");
        }

        if (!LayerStackHelpers.TryParseViaSpanType(typeRaw, out int typeCode, out string canonicalType))
        {
            throw OperationException.BadInput("Invalid via_type: '" + typeRaw + "'.");
        }

        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack subStack = ResolveLsmSubstack(stackup, ObjectEdits.Text(input, "sub_stack"));
        ILsmSdkLayer2 startLayer = ResolveLsmLayer(live, subStack, startSel, null);
        ILsmSdkLayer2 stopLayer = ResolveLsmLayer(live, subStack, stopSel, null);
        string stackId = subStack.GetState_Id();
        string? customName = ObjectEdits.Text(input, "name");
        bool? isSym = ObjectEdits.Flag(input, "is_symmetric");

        object innerDoc = RequireInnerDoc(doc);
        if (!Guid.TryParse(stackId, out Guid sGuid) ||
            !Guid.TryParse(startLayer.GetState_Id(), out Guid startGuid) ||
            !Guid.TryParse(stopLayer.GetState_Id(), out Guid stopGuid))
        {
            throw OperationException.BadInput("Could not resolve GUIDs for via/backdrill span.");
        }

        string startName = startLayer.GetState_Name() ?? string.Empty;
        string stopName = stopLayer.GetState_Name() ?? string.Empty;

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "create_via_span", unit, dryRun: true, applied: false, modified: false,
                notes: new[] { $"Dry run validated creating {canonicalType} span ({startName} -> {stopName}).", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        string createdId;
        if (typeCode == 5)
        {
            Guid? created = AltiumSdkCompat.TryLsmCreateBackdrillSpan(innerDoc, sGuid, startGuid, stopGuid, customName, isSym, out string? err);
            if (!created.HasValue) throw new OperationException(409, "changes_refused", err ?? "Failed to create backdrill span.");
            createdId = created.Value.ToString("D");
        }
        else
        {
            Guid? created = AltiumSdkCompat.TryLsmCreateViaSpan(innerDoc, sGuid, typeCode, startGuid, stopGuid, customName, isSym, out string? err);
            if (!created.HasValue) throw new OperationException(409, "changes_refused", err ?? "Failed to create via span.");
            createdId = created.Value.ToString("D");
        }

        CommitLsmToPcb(client, live, doc);

        var row = new PcbLayerStackOperations.DrillPairRow(
            createdId,
            customName,
            $"{startName} -> {stopName}",
            startName,
            stopName,
            canonicalType,
            canonicalType,
            typeCode == 5,
            typeCode is 3 or 4,
            null,
            isSym,
            null);

        WriteManageResult(json, live.Path, "create_via_span", unit, dryRun: false, applied: true, modified: true,
            viaSpan: row,
            notes: new[] { $"Created {canonicalType} span ({row.Description}).", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleUpdateViaSpan(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string? selector = ObjectEdits.Text(input, "via_span");
        if (string.IsNullOrWhiteSpace(selector)) throw OperationException.BadInput("update_via_span requires 'via_span'.");

        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        object innerDoc = RequireInnerDoc(doc);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack subStack = ResolveLsmSubstack(stackup, ObjectEdits.Text(input, "sub_stack"));
        string stackId = subStack.GetState_Id();

        ILsmSdkViaSpan? viaSpan = FindLsmViaSpan(subStack, selector!);
        ILsmSdkDrillSpan? drillSpan = viaSpan == null ? FindLsmDrillSpan(subStack, selector!) : null;
        if (viaSpan == null && drillSpan == null)
        {
            throw OperationException.NotFound("via_span_not_found", $"Via/backdrill span '{selector}' was not found.");
        }

        int? viaTypeCode = null;
        if (ObjectEdits.Text(input, "via_type") is string vtRaw && !string.IsNullOrWhiteSpace(vtRaw))
        {
            if (!LayerStackHelpers.TryParseViaSpanType(vtRaw, out int tc, out _))
            {
                throw OperationException.BadInput("Invalid via_type: '" + vtRaw + "'.");
            }

            if (drillSpan != null && tc != 5)
            {
                throw OperationException.BadInput("Cannot change a BACKDRILL span to non-backdrill via_type '" + vtRaw + "'.");
            }

            if (viaSpan != null && tc == 5)
            {
                throw OperationException.BadInput("Cannot change a via span to BACKDRILL; delete and create a BACKDRILL span instead.");
            }

            viaTypeCode = tc;
        }

        ILsmSdkLayer2? startLayer = ObjectEdits.Text(input, "start_layer") is string sl && !string.IsNullOrWhiteSpace(sl)
            ? ResolveLsmLayer(live, subStack, sl, null) : null;
        ILsmSdkLayer2? stopLayer = ObjectEdits.Text(input, "stop_layer") is string el && !string.IsNullOrWhiteSpace(el)
            ? ResolveLsmLayer(live, subStack, el, null) : null;
        string? customName = ObjectEdits.Text(input, "name");
        bool? isSym = ObjectEdits.Flag(input, "is_symmetric");

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "update_via_span", unit, dryRun: true, applied: false, modified: false,
                notes: new[] { $"Dry run validated updating span '{selector}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        Guid? sg = startLayer != null && Guid.TryParse(startLayer.GetState_Id(), out Guid g1) ? g1 : null;
        Guid? eg = stopLayer != null && Guid.TryParse(stopLayer.GetState_Id(), out Guid g2) ? g2 : null;
        if (!Guid.TryParse(stackId, out Guid sGuid)) throw OperationException.BadInput("Invalid substack GUID.");

        if (drillSpan != null)
        {
            if (!Guid.TryParse(drillSpan.GetState_Id(), out Guid dGuid)) throw OperationException.BadInput("Invalid backdrill span GUID.");
            if (!AltiumSdkCompat.TryLsmUpdateBackdrillSpan(innerDoc, sGuid, dGuid, sg, eg, customName, isSym, out string? err))
            {
                throw new OperationException(409, "changes_refused", err ?? "Failed to update backdrill span.");
            }
        }
        else if (viaSpan != null)
        {
            if (!Guid.TryParse(viaSpan.GetState_Id(), out Guid vGuid)) throw OperationException.BadInput("Invalid via span GUID.");
            if (!AltiumSdkCompat.TryLsmUpdateViaSpan(innerDoc, sGuid, vGuid, viaTypeCode, sg, eg, customName, isSym, out string? err))
            {
                throw new OperationException(409, "changes_refused", err ?? "Failed to update via span.");
            }
        }

        CommitLsmToPcb(client, live, doc);
        WriteManageResult(json, live.Path, "update_via_span", unit, dryRun: false, applied: true, modified: true,
            notes: new[] { $"Updated via/backdrill span '{selector}'.", LayerStackHelpers.OutsideUndoNote });
    }

    private static void HandleDeleteViaSpan(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string? selector = ObjectEdits.Text(input, "via_span");
        if (string.IsNullOrWhiteSpace(selector)) throw OperationException.BadInput("delete_via_span requires 'via_span'.");

        LiveBoard live = LiveBoard.Require(client, docPath);
        ILayerStackDocument doc = OpenLsmDoc(client, live.Board);
        object innerDoc = RequireInnerDoc(doc);
        ILsmSdkStackup stackup = doc.GetState_Stackup();
        ILsmSdkLayerStack subStack = ResolveLsmSubstack(stackup, ObjectEdits.Text(input, "sub_stack"));
        string stackId = subStack.GetState_Id() ?? string.Empty;

        ILsmSdkViaSpan? viaSpan = FindLsmViaSpan(subStack, selector!);
        ILsmSdkDrillSpan? drillSpan = viaSpan == null ? FindLsmDrillSpan(subStack, selector!) : null;
        if (viaSpan == null && drillSpan == null)
        {
            throw OperationException.NotFound("via_span_not_found", $"Via/backdrill span '{selector}' was not found.");
        }

        string snapId = (viaSpan != null ? viaSpan.GetState_Id() : drillSpan!.GetState_Id()) ?? string.Empty;
        string snapName = (viaSpan != null
            ? (PcbLayerStackOperations.NonEmpty(viaSpan.GetState_CustomName()) ?? PcbLayerStackOperations.NonEmpty(viaSpan.GetState_AutoName()) ?? snapId)
            : (PcbLayerStackOperations.NonEmpty(drillSpan!.GetState_CustomName()) ?? PcbLayerStackOperations.NonEmpty(drillSpan.GetState_AutoName()) ?? snapId));

        if (!Guid.TryParse(stackId, out Guid sGuid) || !Guid.TryParse(snapId, out Guid spanGuid))
        {
            throw OperationException.BadInput("Invalid span GUID.");
        }

        if (viaSpan != null && !AltiumSdkCompat.TryLsmCanDeleteViaSpan(innerDoc, sGuid, spanGuid, out string? canErr))
        {
            throw new OperationException(409, "changes_refused", canErr ?? $"Altium refused deleting via span '{snapName}'.");
        }

        var snap = new PcbLayerStackOperations.DrillPairRow(
            snapId, snapName, snapName, string.Empty, string.Empty,
            viaSpan != null ? LayerStackHelpers.ViaSpanTypeName((int)viaSpan.GetState_Type()) : "BACKDRILL",
            viaSpan != null ? LayerStackHelpers.ViaSpanTypeName((int)viaSpan.GetState_Type()) : "BACKDRILL",
            drillSpan != null, null, null,
            viaSpan != null ? viaSpan.GetState_IsSymmetric() : drillSpan!.GetState_IsSymmetric(), null);

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "delete_via_span", unit, dryRun: true, applied: false, modified: false,
                viaSpan: snap,
                notes: new[] { $"Dry run validated deleting span '{snapName}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        if (drillSpan != null)
        {
            if (!AltiumSdkCompat.TryLsmDeleteBackdrillSpan(innerDoc, sGuid, spanGuid, out string? err))
            {
                throw new OperationException(409, "changes_refused", err ?? "Failed to delete backdrill span.");
            }
        }
        else
        {
            if (!AltiumSdkCompat.TryLsmDeleteViaSpan(innerDoc, sGuid, spanGuid, out string? err))
            {
                throw new OperationException(409, "changes_refused", err ?? "Failed to delete via span.");
            }
        }

        CommitLsmToPcb(client, live, doc);
        WriteManageResult(json, live.Path, "delete_via_span", unit, dryRun: false, applied: true, modified: true,
            viaSpan: snap,
            notes: new[] { $"Deleted span '{snapName}'.", LayerStackHelpers.OutsideUndoNote });
    }

    // =========================================================================
    // Pin Pair / xSignal Actions (direct PCB IPCB_PinPairsManager)
    // =========================================================================

    private static void HandleCreatePinPair(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LiveBoard live = LiveBoard.Require(client, docPath);
        if (!input.TryGetProperty("pins", out JsonElement pinsEl) || pinsEl.ValueKind != JsonValueKind.Array || pinsEl.GetArrayLength() < 2)
        {
            throw OperationException.BadInput("create_pin_pair requires 'pins' array with at least 2 pin descriptors (e.g., [\"U1-1\", \"U2-4\"]).");
        }

        var pins = new List<string>();
        foreach (JsonElement p in pinsEl.EnumerateArray())
        {
            string? s = p.GetString()?.Trim();
            if (!string.IsNullOrEmpty(s)) pins.Add(s!);
        }

        if (pins.Count < 2) throw OperationException.BadInput("create_pin_pair requires at least 2 non-empty pin descriptors.");
        string? customName = ObjectEdits.Text(input, "name");

        IPCB_PinPairsManager? ppm = live.Board.GetState_PinPairsManager();
        if (ppm == null) throw new OperationException(503, "lsm_unavailable", "Altium did not expose IPCB_PinPairsManager on this board.");

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "create_pin_pair", unit, dryRun: true, applied: false, modified: false,
                notes: new[] { $"Dry run validated creating xSignal pin-pair from pins: {string.Join(", ", pins)}.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        IPCB_PinPair? created = ppm.CreateFromPinsDescriptors(string.Join(",", pins));
        if (created == null)
        {
            throw new OperationException(409, "changes_refused",
                $"Altium could not create a pin-pair from descriptors [{string.Join(", ", pins)}]; verify that each designator-pin exists on the board.");
        }

        if (!string.IsNullOrWhiteSpace(customName))
        {
            created.SetState_Name(customName!.Trim());
        }

        created.Rebuild();
        MarkBoardModified(client, live);

        string createdName = created.GetState_Name() ?? string.Empty;
        var warnings = new List<string>();
        PcbLayerStackOperations.PinPairRow? receipt = PcbLayerStackOperations.ReadPinPairs(live, unit, warnings)
            .FirstOrDefault(r => string.Equals(r.Name, createdName, StringComparison.OrdinalIgnoreCase));

        WriteManageResult(json, live.Path, "create_pin_pair", unit, dryRun: false, applied: true, modified: true,
            pinPair: receipt,
            notes: new[] { $"Created xSignal pin-pair '{createdName}'.", LayerStackHelpers.OutsideUndoNote },
            warnings: warnings);
    }

    private static void HandleDeletePinPair(IClient client, JsonElement input, LengthUnit unit, bool dryRun, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string? name = ObjectEdits.Text(input, "pin_pair") ?? ObjectEdits.Text(input, "name");
        if (string.IsNullOrWhiteSpace(name)) throw OperationException.BadInput("delete_pin_pair requires 'pin_pair'.");

        LiveBoard live = LiveBoard.Require(client, docPath);
        IPCB_PinPairsManager? ppm = live.Board.GetState_PinPairsManager();
        if (ppm == null) throw new OperationException(503, "lsm_unavailable", "Altium did not expose IPCB_PinPairsManager on this board.");

        IPCB_PinPair? found = null;
        int count = ppm.GetState_PinPairsCount();
        for (int i = 0; i < count; i++)
        {
            IPCB_PinPair? pp = ppm.GetState_PinPairs(i);
            if (pp != null && string.Equals(pp.GetState_Name(), name!.Trim(), StringComparison.OrdinalIgnoreCase))
            {
                found = pp;
                break;
            }
        }

        if (found == null) throw OperationException.NotFound("pin_pair_not_found", $"Pin-pair '{name}' was not found.");

        var warnings = new List<string>();
        PcbLayerStackOperations.PinPairRow? snap = PcbLayerStackOperations.ReadPinPairs(live, unit, warnings)
            .FirstOrDefault(r => string.Equals(r.Name, name!.Trim(), StringComparison.OrdinalIgnoreCase));

        if (dryRun)
        {
            WriteManageResult(json, live.Path, "delete_pin_pair", unit, dryRun: true, applied: false, modified: false,
                pinPair: snap,
                notes: new[] { $"Dry run validated deleting pin-pair '{name}'.", LayerStackHelpers.OutsideUndoNote });
            return;
        }

        ppm.Delete(found);
        MarkBoardModified(client, live);
        WriteManageResult(json, live.Path, "delete_pin_pair", unit, dryRun: false, applied: true, modified: true,
            pinPair: snap,
            notes: new[] { $"Deleted xSignal pin-pair '{name}'.", LayerStackHelpers.OutsideUndoNote },
            warnings: warnings);
    }

    // =========================================================================
    // Shared LSM helpers
    // =========================================================================

    private static byte[] EnsurePngBytes(byte[] rawBytes)
    {
        if (rawBytes.Length == 0 || CaptureHelpers.IsValidPng(rawBytes, out _, out _))
        {
            return rawBytes;
        }

        try
        {
            using var inputStream = new MemoryStream(rawBytes, writable: false);
            BitmapDecoder decoder = BitmapDecoder.Create(
                inputStream,
                BitmapCreateOptions.PreservePixelFormat,
                BitmapCacheOption.OnLoad);
            if (decoder.Frames.Count == 0)
            {
                return rawBytes;
            }

            var encoder = new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(decoder.Frames[0]));
            using var outputStream = new MemoryStream();
            encoder.Save(outputStream);
            return outputStream.ToArray();
        }
        catch
        {
            return rawBytes;
        }
    }

    private static ILayerStackManager RequireLsm(IClient client)
    {
        ILayerStackManager? lsm = AltiumSdkCompat.TryGetLayerStackManager(client, out string? err);
        if (lsm == null) throw new OperationException(503, "lsm_unavailable", err ?? "LayerStackManager is unavailable.");
        return lsm;
    }

    private static ILayerStackDocument OpenLsmDoc(IClient client, IPCB_Board board)
    {
        ILayerStackDocument? doc = AltiumSdkCompat.TryOpenLsmDocument(client, board, out string? err);
        if (doc == null) throw new OperationException(503, "lsm_unavailable", err ?? "Could not open LayerStackManager document.");
        return doc;
    }

    private static object RequireInnerDoc(ILayerStackDocument doc)
    {
        object? inner = AltiumSdkCompat.TryGetInnerStackupDocument(doc);
        if (inner == null) throw new OperationException(503, "lsm_unavailable", "Could not access internal LayerStackManager document.");
        return inner;
    }

    private static void CommitLsmToPcb(IClient client, LiveBoard live, ILayerStackDocument doc)
    {
        if (!AltiumSdkCompat.TryApplyLsmDocumentToPcbNonModal(doc, live.Path, out List<string> valErrors, out string? err))
        {
            string msg = valErrors.Count > 0 ? string.Join("; ", valErrors) : (err ?? "ApplyToPcb failed.");
            throw new OperationException(409, "changes_refused", msg);
        }

        MarkBoardModified(client, live);
    }

    private static void MarkBoardModified(IClient client, LiveBoard live)
    {
        try { live.Board.ViewManager_FullUpdate(); } catch { }
        try { client.GetDocumentByPath(live.Path)?.SetModified(true); } catch { }
    }

    private static void ValidateLayerPropertiesInput(JsonElement input)
    {
        if (ObjectEdits.Text(input, "material_id") is string matIdRaw && !string.IsNullOrWhiteSpace(matIdRaw) && !Guid.TryParse(matIdRaw.Trim(), out _))
        {
            throw OperationException.BadInput("material_id must be a valid GUID.");
        }

        if (ObjectEdits.Number(input, "thickness") is double th && (!LayerStackHelpers.IsFinite(th) || th <= 0))
        {
            throw OperationException.BadInput("thickness must be > 0.");
        }

        if (ObjectEdits.Number(input, "dielectric_constant") is double dk && (!LayerStackHelpers.IsFinite(dk) || dk <= 0))
        {
            throw OperationException.BadInput("dielectric_constant must be > 0.");
        }

        if (ObjectEdits.Number(input, "loss_tangent") is double df && (!LayerStackHelpers.IsFinite(df) || df < 0))
        {
            throw OperationException.BadInput("loss_tangent must be >= 0.");
        }

        if (ObjectEdits.Number(input, "pullback") is double pb && (!LayerStackHelpers.IsFinite(pb) || pb < 0))
        {
            throw OperationException.BadInput("pullback must be >= 0.");
        }

        if (ObjectEdits.Number(input, "coverlay_expansion") is double ce && !LayerStackHelpers.IsFinite(ce))
        {
            throw OperationException.BadInput("coverlay_expansion must be a finite number.");
        }

        if (ObjectEdits.Number(input, "copper_weight_oz") is double oz && (!LayerStackHelpers.IsFinite(oz) || oz <= 0))
        {
            throw OperationException.BadInput("copper_weight_oz must be > 0.");
        }

        if (ObjectEdits.Text(input, "copper_orientation") is string coRaw && !string.IsNullOrWhiteSpace(coRaw) &&
            !LayerStackHelpers.TryParseCopperOrientation(coRaw, out _, out _))
        {
            throw OperationException.BadInput("copper_orientation must be 'ABOVE' or 'BELOW'.");
        }
    }

    private static void ApplyLayerProperties(ILsmSdkLayer2 layer, ILayerStackDocument doc, string stackId, JsonElement input, LengthUnit unit)
    {
        ValidateLayerPropertiesInput(input);

        // Material library GUID binding first (if requested), so explicit Dk/Df/thickness overrides below can refine it.
        if (ObjectEdits.Text(input, "material_id") is string matIdRaw && !string.IsNullOrWhiteSpace(matIdRaw))
        {
            if (!Guid.TryParse(matIdRaw.Trim(), out Guid matGuid) ||
                !Guid.TryParse(layer.GetState_Id(), out Guid lGuid) ||
                !Guid.TryParse(stackId, out Guid sGuid))
            {
                throw OperationException.BadInput("material_id must be a valid GUID.");
            }

            object innerDoc = RequireInnerDoc(doc);
            if (!AltiumSdkCompat.TryLsmBindLayerMaterialById(innerDoc, lGuid, sGuid, matGuid, out string? err))
            {
                throw new OperationException(409, "changes_refused", err ?? "Failed to bind material_id.");
            }
        }

        if (ObjectEdits.Text(input, "name") is string nm && !string.IsNullOrWhiteSpace(nm)) layer.SetState_Name(nm.Trim());
        if (ObjectEdits.Text(input, "material") is string mat) layer.SetState_MaterialName(mat.Trim());
        if (ObjectEdits.Number(input, "thickness") is double th)
        {
            layer.SetState_Thickness(AltiumSdkCompat.MakeLsmLengthValue(th, unit));
        }

        if (ObjectEdits.Number(input, "dielectric_constant") is double dk)
        {
            layer.SetState_DielectricConstant(AltiumSdkCompat.MakeLsmNullableDouble(dk));
        }

        if (ObjectEdits.Number(input, "loss_tangent") is double df)
        {
            layer.SetState_LossTangent(AltiumSdkCompat.MakeLsmNullableDouble(df));
        }

        if (ObjectEdits.Number(input, "pullback") is double pb)
        {
            layer.SetState_PullbackDistance(AltiumSdkCompat.MakeLsmLengthValue(pb, unit));
        }

        if (ObjectEdits.Number(input, "coverlay_expansion") is double ce)
        {
            layer.SetState_CoverlayExpansion(AltiumSdkCompat.MakeLsmLengthValue(ce, unit));
        }

        if (ObjectEdits.Number(input, "copper_weight_oz") is double oz)
        {
            layer.SetState_Weight(AltiumSdkCompat.MakeLsmMassValue(oz));
        }

        if (ObjectEdits.Text(input, "copper_orientation") is string coRaw && !string.IsNullOrWhiteSpace(coRaw))
        {
            LayerStackHelpers.TryParseCopperOrientation(coRaw, out int coCode, out _);
            layer.SetState_CopperOrientation((TLsmSdkCopperOrientation)coCode);
        }

        if (ObjectEdits.Flag(input, "enabled") is bool en) layer.SetState_IsEnabled(en);
        if (ObjectEdits.Text(input, "note") is string note) layer.SetState_Note(note);
        if (ObjectEdits.Text(input, "comment") is string comment) layer.SetState_Comment(comment);
    }

    private static string MapLayerTypeToLsmTypeId(string layerType) => layerType.Trim().ToUpperInvariant() switch
    {
        "SIGNAL" => LsmConsts.SignalLayerTypeId,
        "PLANE" => LsmConsts.PlaneLayerTypeId,
        "CORE" => LsmConsts.CoreLayerTypeId,
        "PREPREG" => LsmConsts.PrepregLayerTypeId,
        "DIELECTRIC" => LsmConsts.DielectricLayerTypeId,
        "SOLDER_MASK" => LsmConsts.SolderMaskLayerTypeId,
        "OVERLAY" => LsmConsts.OverlayLayerTypeId,
        "COVERLAY" => LsmConsts.BikiniCoverlayLayerTypeId,
        "ADHESIVE" => LsmConsts.AdhesiveLayerTypeId,
        "STIFFENER" => LsmConsts.StiffenerLayerTypeId,
        _ => throw OperationException.BadInput("Unsupported layer_type: '" + layerType + "'."),
    };

    private static ILsmSdkLayerStack ResolveLsmSubstack(ILsmSdkStackup stackup, string? selector)
    {
        ILsmSdkLayerStackCollection stacks = stackup.GetState_Stacks();
        int count = stacks.GetCount();
        if (count == 0) throw OperationException.NotFound("layer_not_found", "Stackup contains no substacks.");
        if (string.IsNullOrWhiteSpace(selector)) return stacks.GetItem(0);

        string s = selector!.Trim();
        for (int i = 0; i < count; i++)
        {
            ILsmSdkLayerStack st = stacks.GetItem(i);
            if (string.Equals(st.GetState_Id(), s, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(st.GetState_Name(), s, StringComparison.OrdinalIgnoreCase))
            {
                return st;
            }
        }

        throw OperationException.NotFound("layer_not_found", $"Substack '{s}' was not found.");
    }

    private static ILsmSdkLayer2 GetDefaultAnchorLayer(ILsmSdkLayerStack subStack)
    {
        ILsmSdkLayerCollection layers = subStack.GetState_Layers();
        int count = layers.GetCount();
        for (int i = count - 1; i >= 0; i--)
        {
            if (layers.GetItem(i) is ILsmSdkLayer2 l2) return l2;
        }

        throw OperationException.NotFound("layer_not_found", "Substack contains no layers.");
    }

    private static ILsmSdkLayer2 ResolveLsmLayer(LiveBoard live, ILsmSdkLayerStack subStack, string? selector, int? layerIndex)
    {
        ILsmSdkLayerCollection rawLayers = subStack.GetState_Layers();
        int rawCount = rawLayers.GetCount();
        // Exclude paste mask layers so 1-based layer_index aligns 1-to-1 with get_layer_stack physical layers.
        var layers = new List<ILsmSdkLayer2>(rawCount);
        for (int i = 0; i < rawCount; i++)
        {
            if (rawLayers.GetItem(i) is ILsmSdkLayer2 l2 && !PcbLayerStackOperations.IsPasteMaskLsmLayer(l2))
            {
                layers.Add(l2);
            }
        }

        int count = layers.Count;
        if (layerIndex.HasValue)
        {
            int idx0 = layerIndex.Value - 1;
            if (idx0 >= 0 && idx0 < count)
            {
                return layers[idx0];
            }

            throw OperationException.NotFound("layer_not_found", $"Layer index {layerIndex.Value} is out of range (1..{count}).");
        }

        string s = (selector ?? string.Empty).Trim();
        if (int.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out int parsedIdx))
        {
            int idx0 = parsedIdx - 1;
            if (idx0 >= 0 && idx0 < count)
            {
                return layers[idx0];
            }
        }

        // Map canonical PCB token (e.g. TOP, MID1, BOTTOM, TOPSOLDER, TOPOVERLAY) to board layer name via MasterStack & V7.
        string? boardLayerName = null;
        try
        {
            string? resolvedToken = live.ResolveLayer(s);
            if (!string.IsNullOrEmpty(resolvedToken))
            {
                IPCB_MasterLayerStack? master = live.Board.GetState_MasterStack();
                if (master != null)
                {
                    int guard = 0;
                    for (IPCB_LayerObject? cur = master.First(TLayerClassID.eLayerClass_Physical); cur != null && guard++ < 512; cur = master.Next(TLayerClassID.eLayerClass_Physical, cur))
                    {
                        if (string.Equals(live.LayerToken(cur.V7_LayerID()), resolvedToken, StringComparison.OrdinalIgnoreCase))
                        {
                            boardLayerName = cur.GetState_LayerName();
                            break;
                        }
                    }
                }

                if (boardLayerName == null)
                {
                    IPCB_LayerStack_V7 v7Stack = live.Board.GetState_LayerStack_V7();
                    for (IPCB_LayerObject_V7? lo = v7Stack.FirstLayer(); lo != null; lo = v7Stack.NextLayer(lo))
                    {
                        if (string.Equals(live.LayerToken(lo.V7_LayerID()), resolvedToken, StringComparison.OrdinalIgnoreCase))
                        {
                            boardLayerName = lo.GetState_LayerName();
                            break;
                        }
                    }
                }
            }
        }
        catch { }

        var matches = new List<ILsmSdkLayer2>();
        string normS = PcbLayerStackOperations.NormalizeKey(s);
        string? normBoard = boardLayerName != null ? PcbLayerStackOperations.NormalizeKey(boardLayerName) : null;

        for (int i = 0; i < count; i++)
        {
            ILsmSdkLayer2 l2 = layers[i];
            string lid = l2.GetState_Id() ?? string.Empty;
            string ln = l2.GetState_Name() ?? string.Empty;
            if (string.Equals(lid, s, StringComparison.OrdinalIgnoreCase))
            {
                return l2;
            }

            if (string.Equals(ln, s, StringComparison.OrdinalIgnoreCase) ||
                PcbLayerStackOperations.NormalizeKey(ln) == normS ||
                (normBoard != null && PcbLayerStackOperations.NormalizeKey(ln) == normBoard))
            {
                matches.Add(l2);
            }
        }

        if (matches.Count == 1) return matches[0];
        if (matches.Count > 1)
        {
            throw new OperationException(409, "changes_refused",
                $"Ambiguous layer selector '{s}' matched {matches.Count} layers; specify layer_index or layer_id instead.");
        }

        throw OperationException.NotFound("layer_not_found", $"Layer '{s}' was not found in substack '{subStack.GetState_Name()}'.");
    }

    private static ILsmSdkImpedanceProfile ResolveLsmProfile(ILsmSdkStackup stackup, string selector)
    {
        ILsmSdkImpedanceProfileCollection profs = stackup.GetState_ImpedanceProfiles();
        int count = profs.GetCount();
        string s = selector.Trim();
        var matches = new List<ILsmSdkImpedanceProfile>();
        for (int i = 0; i < count; i++)
        {
            ILsmSdkImpedanceProfile p = profs.GetItem(i);
            if (string.Equals(p.GetState_Id(), s, StringComparison.OrdinalIgnoreCase)) return p;
            string cn = p.GetState_CustomName() ?? string.Empty;
            string an = p.GetState_AutoName() ?? string.Empty;
            if (string.Equals(cn, s, StringComparison.OrdinalIgnoreCase) || string.Equals(an, s, StringComparison.OrdinalIgnoreCase))
            {
                matches.Add(p);
            }
        }

        if (matches.Count == 1) return matches[0];
        if (matches.Count > 1)
        {
            throw new OperationException(409, "changes_refused", $"Ambiguous profile name '{s}' matched {matches.Count} profiles; specify profile ID.");
        }

        throw OperationException.NotFound("profile_not_found", $"Impedance profile '{s}' was not found.");
    }

    private static ILsmSdkViaSpan? FindLsmViaSpan(ILsmSdkLayerStack subStack, string selector)
    {
        ILsmSdkViaSpanCollection spans = subStack.GetState_ViaSpans();
        int count = spans.GetCount();
        string s = selector.Trim();
        for (int i = 0; i < count; i++)
        {
            ILsmSdkViaSpan sp = spans.GetItem(i);
            if (string.Equals(sp.GetState_Id(), s, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(sp.GetState_CustomName(), s, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(sp.GetState_AutoName(), s, StringComparison.OrdinalIgnoreCase))
            {
                return sp;
            }
        }

        return null;
    }

    private static ILsmSdkDrillSpan? FindLsmDrillSpan(ILsmSdkLayerStack subStack, string selector)
    {
        ILsmSdkDrillSpanCollection spans = subStack.GetState_DrillSpans();
        int count = spans.GetCount();
        string s = selector.Trim();
        for (int i = 0; i < count; i++)
        {
            ILsmSdkDrillSpan sp = spans.GetItem(i);
            if (string.Equals(sp.GetState_Id(), s, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(sp.GetState_CustomName(), s, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(sp.GetState_AutoName(), s, StringComparison.OrdinalIgnoreCase))
            {
                return sp;
            }
        }

        return null;
    }

    private static PcbLayerStackOperations.LayerRow? ReadBackLayerRow(IClient client, LiveBoard live, string layerId, string? subStackSelector, LengthUnit unit)
    {
        ILayerStackDocument? lsmDoc = AltiumSdkCompat.TryOpenLsmDocument(client, live.Board, out _);
        ILsmSdkStackup? st = lsmDoc?.GetState_Stackup();
        var phys = new List<ILsmSdkLayer2>();
        var unique = new Dictionary<string, ILsmSdkLayer2?>(StringComparer.OrdinalIgnoreCase);
        PcbLayerStackOperations.PopulateLsmLayerMaps(st, subStackSelector, phys, unique);
        var w = new List<string>();
        List<PcbLayerStackOperations.LayerRow> rows = PcbLayerStackOperations.ReadPhysicalLayers(
            live, live.Board.GetState_MasterStack(), phys, unique, unit, w, out _, out _, out _, out _, out _);
        return rows.FirstOrDefault(r => string.Equals(r.LayerId, layerId, StringComparison.OrdinalIgnoreCase));
    }

    private static PcbLayerStackOperations.ProfileRow? ReadBackProfileRow(IClient client, LiveBoard live, string profileId, LengthUnit unit)
    {
        List<PcbLayerStackOperations.ProfileRow> all = ReadBackAllProfiles(client, live, unit);
        string norm = PcbLayerStackOperations.NormalizeGuid(profileId);
        return all.FirstOrDefault(p => PcbLayerStackOperations.NormalizeGuid(p.Id) == norm);
    }

    private static List<PcbLayerStackOperations.ProfileRow> ReadBackAllProfiles(IClient client, LiveBoard live, LengthUnit unit)
    {
        ILayerStackDocument? lsmDoc = AltiumSdkCompat.TryOpenLsmDocument(client, live.Board, out _);
        object? innerDoc = lsmDoc != null ? AltiumSdkCompat.TryGetInnerStackupDocument(lsmDoc) : null;
        ILsmSdkStackup? st = lsmDoc?.GetState_Stackup();
        var lIdToName = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var sIdToName = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (st != null)
        {
            ILsmSdkLayerStackCollection stacks = st.GetState_Stacks();
            for (int si = 0; si < stacks.GetCount(); si++)
            {
                ILsmSdkLayerStack sub = stacks.GetItem(si);
                sIdToName[sub.GetState_Id() ?? string.Empty] = sub.GetState_Name() ?? string.Empty;
                ILsmSdkLayerCollection ls = sub.GetState_Layers();
                for (int li = 0; li < ls.GetCount(); li++)
                {
                    ILsmSdkLayer l = ls.GetItem(li);
                    lIdToName[l.GetState_Id() ?? string.Empty] = l.GetState_Name() ?? string.Empty;
                }
            }
        }

        return PcbLayerStackOperations.ReadImpedanceProfiles(
            live, live.Board.GetState_MasterStack(), st, innerDoc, lIdToName, sIdToName, unit, new List<string>());
    }

    private static void EnsureWritableDestination(string outputPath)
    {
        try
        {
            string? dir = Path.GetDirectoryName(outputPath);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            if (File.Exists(outputPath)) File.Delete(outputPath);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            throw new OperationException(409, "changes_refused", "Destination path is not writable: " + ex.Message);
        }
    }

    private static int? OptionalInt(JsonElement input, string name)
    {
        if (input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Number && el.TryGetInt32(out int v))
        {
            return v;
        }

        return null;
    }

    private static void WriteManageResult(
        Utf8JsonWriter json,
        string? docPath,
        string action,
        LengthUnit unit,
        bool dryRun,
        bool applied,
        bool modified,
        PcbLayerStackOperations.LayerRow? layer = null,
        PcbLayerStackOperations.SubStackRow? substack = null,
        PcbLayerStackOperations.ProfileRow? profile = null,
        List<PcbLayerStackOperations.ProfileRow>? profiles = null,
        PcbLayerStackOperations.DrillPairRow? viaSpan = null,
        PcbLayerStackOperations.PinPairRow? pinPair = null,
        PcbLayerStackOperations.RoughnessRow? roughness = null,
        PcbLayerStackOperations.ElectricalSettingsRow? electricalSettings = null,
        List<AltiumSdkCompat.LsmMaterialItem>? materials = null,
        List<AltiumSdkCompat.LsmTemplateItem>? templates = null,
        string? outputPath = null,
        string? content = null,
        string? mimeType = null,
        string? imageBase64 = null,
        int? imageWidth = null,
        int? imageHeight = null,
        int? imageBytes = null,
        IEnumerable<string>? notes = null,
        IEnumerable<string>? warnings = null)
    {
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.layer_stack_manage_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        if (!string.IsNullOrEmpty(docPath)) json.WriteString("document_path", docPath);
        json.WriteString("action", action);
        json.WriteString("units", Lengths.Name(unit));
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("applied", applied);
        json.WriteBoolean("document_modified", modified);

        if (layer != null)
        {
            json.WritePropertyName("layer");
            PcbLayerStackOperations.WriteLayerRow(json, layer);
        }

        if (substack != null)
        {
            json.WritePropertyName("substack");
            PcbLayerStackOperations.WriteSubStack(json, substack);
        }

        if (profile != null)
        {
            json.WritePropertyName("profile");
            PcbLayerStackOperations.WriteProfileRow(json, profile);
        }

        if (profiles != null)
        {
            json.WriteStartArray("profiles");
            foreach (PcbLayerStackOperations.ProfileRow p in profiles) PcbLayerStackOperations.WriteProfileRow(json, p);
            json.WriteEndArray();
        }

        if (viaSpan != null)
        {
            json.WritePropertyName("via_span");
            PcbLayerStackOperations.WriteDrillPairRow(json, viaSpan);
        }

        if (pinPair != null)
        {
            json.WritePropertyName("pin_pair");
            PcbLayerStackOperations.WritePinPairRow(json, pinPair);
        }

        if (roughness != null)
        {
            json.WritePropertyName("roughness");
            PcbLayerStackOperations.WriteRoughness(json, roughness);
        }

        if (electricalSettings != null)
        {
            json.WritePropertyName("electrical_settings");
            PcbLayerStackOperations.WriteElectricalSettings(json, electricalSettings);
        }

        if (materials != null)
        {
            json.WriteStartArray("materials");
            foreach (AltiumSdkCompat.LsmMaterialItem m in materials) PcbLayerStackOperations.WriteMaterialItem(json, m, unit);
            json.WriteEndArray();
        }

        if (templates != null)
        {
            json.WriteStartArray("templates");
            foreach (AltiumSdkCompat.LsmTemplateItem t in templates) PcbLayerStackOperations.WriteTemplateItem(json, t);
            json.WriteEndArray();
        }

        if (!string.IsNullOrEmpty(outputPath)) json.WriteString("output_path", outputPath);
        if (content != null) json.WriteString("content", content);
        if (!string.IsNullOrEmpty(mimeType)) json.WriteString("mime_type", mimeType);
        if (!string.IsNullOrEmpty(imageBase64)) json.WriteString("image_base64", imageBase64);
        if (imageWidth.HasValue) json.WriteNumber("image_width", imageWidth.Value);
        if (imageHeight.HasValue) json.WriteNumber("image_height", imageHeight.Value);
        if (imageBytes.HasValue) json.WriteNumber("image_bytes", imageBytes.Value);

        json.WriteStartArray("notes");
        if (notes != null)
        {
            foreach (string n in notes) json.WriteStringValue(n);
        }

        json.WriteEndArray();

        json.WriteStartArray("warnings");
        if (warnings != null)
        {
            foreach (string w in warnings) json.WriteStringValue(w);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }
}
