#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using Basic;
using RT_ClientServerInterface;
using RT_PCB;

namespace AgentMonkey.Altium;

/// <summary>
/// Unified Object API editor for PCB footprint libraries (.PcbLib):
/// create_objects (footprint + pad, track, arc, text, fill, region/keepout, body_3d
/// with @ref and empty PCBCOMPONENT_1 cleanup), update_objects (with expect guards),
/// and delete_objects, all inside one board process Undo step.
/// </summary>
internal sealed class PcbLibEdit : IObjectEditor
{
    private const uint DefaultBody3DColor = 0x00808080u;

    private readonly IClient client;
    private readonly IPCB_Library library;
    private readonly LiveBoard backing;

    internal PcbLibEdit(IClient client, string path, Utf8JsonWriter json, LengthUnit unit)
    {
        this.client = client;
        (library, backing) = LiveBoard.RequirePcbLib(client, path);
        Path = backing.Path;
        Writer = new ObjectWriter(json, unit, 0, 0);
        Extent = PcbLibObjects.Extent(library, Writer, new ReadWarnings());
        SnapGrid = (long)Math.Round(backing.Board.GetState_SnapGridSize());
    }

    public string Path { get; }

    public string Kind => "pcblib";

    public ObjectWriter Writer { get; }

    public CoordBox Extent { get; }

    public long? SnapGrid { get; }

    private LengthUnit Unit => Writer.Unit;

    private sealed record Entry(string Id, string Kind, string Parent, IPCB_LibComponent? Footprint, IPCB_Primitive? Primitive, IPCB_LibComponent? OwnerFootprint);

    // -----------------------------------------------------------------------
    // create_objects
    // -----------------------------------------------------------------------

    public EditResult Create(List<JsonElement> objects, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, Entry> index = Index();
        var refKinds = new Dictionary<string, string>(StringComparer.Ordinal);
        var newNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        for (int i = 0; i < objects.Count; i++)
        {
            string kind = ObjectEdits.Text(objects[i], "kind") ?? string.Empty;
            if (ObjectEdits.Text(objects[i], "ref") is string reference && !refKinds.TryAdd(reference, kind))
            {
                problems.Add("objects[" + i + "]: ref " + SchEdit.Quote(reference) + " names more than one object.");
            }
        }

        for (int i = 0; i < objects.Count; i++)
        {
            CheckCreate(objects[i], "objects[" + i + "]", index, refKinds, newNames, problems);
        }

        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        var result = new EditResult();
        IPCB_LibComponent? placeholder = FindEmptyDefaultPlaceholder(library);
        bool creatingFootprint = objects.Any(item => ObjectEdits.Text(item, "kind") == "footprint");
        if (placeholder != null && creatingFootprint)
        {
            result.Notes.Add("Removed Altium's empty default PCBCOMPONENT_1 placeholder" + (dryRun ? " (would remove)." : "."));
        }

        if (dryRun)
        {
            result.Created.AddRange(objects.Select(item => ObjectEdits.Planned(item, ObjectEdits.Text(item, "kind")!, ObjectEdits.Text(item, "parent") ?? string.Empty)));
            return result;
        }

        // Order creation: footprints first, then all child primitives.
        List<int> order = Enumerable.Range(0, objects.Count)
            .OrderBy(i => ObjectEdits.Text(objects[i], "kind") == "footprint" ? 0 : 1)
            .ThenBy(i => i)
            .ToList();
        var createdByIndex = new FoundObject?[objects.Count];
        var createdRefs = new Dictionary<string, (IPCB_LibComponent Footprint, string Id)>(StringComparer.Ordinal);

        Grouped("create_objects", reverts =>
        {
            IPCB_LibComponent? lastFootprint = null;
            foreach (int i in order)
            {
                JsonElement item = objects[i];
                string kind = ObjectEdits.Text(item, "kind")!;
                string where = "objects[" + i + "]";
                if (kind == "footprint")
                {
                    IPCB_LibComponent fp = library.CreateNewComponent() ??
                        throw new OperationException(500, "create_failed", where + ": Altium did not create a footprint.");
                    string name = ObjectEdits.Text(item, "name")!.Trim();
                    fp.SetState_Pattern(name);
                    if (ObjectEdits.Text(item, "description") is string desc)
                    {
                        fp.SetState_Description(desc);
                    }

                    if (item.TryGetProperty("height", out JsonElement hEl))
                    {
                        fp.SetState_Height(Lengths.ToCoord(hEl.GetDouble(), Unit));
                    }

                    library.RegisterComponent(fp);
                    reverts.Push(() => library.DeRegisterComponent(fp));
                    string fpId = PcbLibObjects.FootprintId(fp);
                    if (ObjectEdits.Text(item, "ref") is string reference)
                    {
                        createdRefs[reference] = (fp, fpId);
                    }

                    lastFootprint = fp;
                    createdByIndex[i] = PcbLibObjects.ReadFootprint(fp, fpId, Writer);
                    continue;
                }

                string parentRef = ObjectEdits.Text(item, "parent")!;
                (IPCB_LibComponent ownerFp, string parentId) = ResolveFootprint(parentRef, index, createdRefs, where);
                (IPCB_Primitive primitive, string layerToken) = CreateFootprintPrimitive(backing, item, kind, Unit, 0, 0, where);
                ownerFp.AddPCBObject(primitive);
                reverts.Push(() => ownerFp.RemovePCBObject(primitive));
                createdByIndex[i] = PcbLibObjects.ReadChild(backing, primitive, kind, layerToken, parentId, Writer);
            }

            if (placeholder != null && lastFootprint != null)
            {
                library.DeRegisterComponent(placeholder);
                reverts.Push(() => library.RegisterComponent(placeholder));
            }

            if (lastFootprint != null)
            {
                library.SetState_CurrentComponent(lastFootprint);
                library.SetBoardToComponentByName(lastFootprint.GetState_Pattern());
            }
        });

        Finish();
        foreach (FoundObject? found in createdByIndex)
        {
            if (found != null)
            {
                result.Created.Add(found);
            }
        }

        return result;
    }

    private void CheckCreate(
        JsonElement item,
        string where,
        Dictionary<string, Entry> index,
        Dictionary<string, string> refKinds,
        HashSet<string> newNames,
        List<string> problems)
    {
        string kind = ObjectEdits.Text(item, "kind") ?? string.Empty;
        HashSet<string> given = ObjectEdits.Given(item);
        if (kind == "footprint")
        {
            ObjectEdits.Fields(where, kind, given, new[] { "name" }, new[] { "description", "height" }, problems);
            string name = (ObjectEdits.Text(item, "name") ?? string.Empty).Trim();
            if (name.Length == 0 || name.Any(char.IsControl))
            {
                problems.Add(where + ": footprint name must be a non-empty single-line string.");
            }
            else
            {
                if (!newNames.Add(name))
                {
                    problems.Add(where + ": more than one footprint in this call is named " + SchEdit.Quote(name) + ".");
                }

                if (library.GetComponentByName(name) != null)
                {
                    problems.Add(where + ": the library already has a footprint named " + SchEdit.Quote(name) + ".");
                }
            }

            if (given.Contains("height"))
            {
                CheckNonNegativeLength(item, "height", where, Unit, problems);
            }

            return;
        }

        string parent = ObjectEdits.Text(item, "parent") ?? string.Empty;
        string? parentKind = parent.StartsWith("@", StringComparison.Ordinal)
            ? (refKinds.TryGetValue(parent.Substring(1), out string? rk) ? rk : null)
            : (index.TryGetValue(parent, out Entry? entry) ? entry.Kind : null);
        if (parent.Length == 0)
        {
            problems.Add(where + ": a " + kind + " in a .PcbLib needs parent (a footprint id or @ref).");
        }
        else if (parentKind != "footprint")
        {
            problems.Add(where + ": parent " + SchEdit.Quote(parent) + " must be a footprint id or @ref.");
        }

        CheckChildPrimitiveCreate(backing, item, kind, where, Unit, requireParentField: true, problems);
    }

    internal static void CheckChildPrimitiveCreate(
        LiveBoard live,
        JsonElement item,
        string kind,
        string where,
        LengthUnit unit,
        bool requireParentField,
        List<string> problems)
    {
        HashSet<string> given = ObjectEdits.Given(item);
        string[] prefix = requireParentField ? new[] { "parent" } : Array.Empty<string>();
        string[] optPrefix = requireParentField ? Array.Empty<string>() : new[] { "parent", "union" };
        switch (kind)
        {
            case "pad":
                ObjectEdits.Fields(where, kind, given,
                    prefix.Concat(new[] { "layer", "location", "designator", "width", "height" }).ToArray(),
                    optPrefix.Concat(new[] { "shape", "rotation", "hole", "plated", "corner_radius", "solder_mask_expansion", "paste_mask_expansion", "tenting_top", "tenting_bottom", "is_keepout" }).ToArray(),
                    problems);
                CheckLayer(live, item, where, allowMultiLayer: true, problems);
                CheckPoint(item, "location", where, unit, problems);
                CheckPositiveLength(item, "width", where, unit, problems);
                CheckPositiveLength(item, "height", where, unit, problems);
                if (given.Contains("hole"))
                {
                    CheckNonNegativeLength(item, "hole", where, unit, problems);
                }

                if (given.Contains("corner_radius"))
                {
                    CheckNonNegativeLength(item, "corner_radius", where, unit, problems);
                }

                if (ObjectEdits.Text(item, "shape") is string sh && !PcbLibObjects.TryParsePadShape(sh, out _))
                {
                    problems.Add(where + ": unknown pad shape " + SchEdit.Quote(sh) + "; use CIRCLE, RECTANGLE, OCTAGONAL, ROUNDED_RECTANGLE, or CUSTOM.");
                }

                foreach (string maskField in new[] { "solder_mask_expansion", "paste_mask_expansion" })
                {
                    if (item.TryGetProperty(maskField, out JsonElement maskEl))
                    {
                        if (maskEl.ValueKind != JsonValueKind.Number || !double.IsFinite(maskEl.GetDouble()))
                        {
                            problems.Add(where + "." + maskField + " must be a finite number.");
                        }
                        else
                        {
                            try { _ = Lengths.ToCoord(maskEl.GetDouble(), unit); }
                            catch (OverflowException exception) { problems.Add(where + "." + maskField + ": " + exception.Message); }
                        }
                    }
                }

                break;

            case "track":
                ObjectEdits.Fields(where, kind, given,
                    prefix.Concat(new[] { "layer", "start", "end", "line_width" }).ToArray(),
                    optPrefix, problems);
                CheckLayer(live, item, where, allowMultiLayer: false, problems);
                CheckPoint(item, "start", where, unit, problems);
                CheckPoint(item, "end", where, unit, problems);
                CheckPositiveLength(item, "line_width", where, unit, problems);
                break;

            case "arc":
                ObjectEdits.Fields(where, kind, given,
                    prefix.Concat(new[] { "layer", "center", "radius", "start_angle", "end_angle", "line_width" }).ToArray(),
                    optPrefix, problems);
                CheckLayer(live, item, where, allowMultiLayer: false, problems);
                CheckPoint(item, "center", where, unit, problems);
                CheckPositiveLength(item, "radius", where, unit, problems);
                CheckPositiveLength(item, "line_width", where, unit, problems);
                break;

            case "text":
                ObjectEdits.Fields(where, kind, given,
                    prefix.Concat(new[] { "layer", "location", "text", "height" }).ToArray(),
                    optPrefix.Concat(new[] { "rotation", "mirrored", "font", "font_name", "stroke_width" }).ToArray(),
                    problems);
                CheckLayer(live, item, where, allowMultiLayer: false, problems);
                CheckPoint(item, "location", where, unit, problems);
                CheckPositiveLength(item, "height", where, unit, problems);
                break;

            case "fill":
                ObjectEdits.Fields(where, kind, given,
                    prefix.Concat(new[] { "layer", "corner1", "corner2" }).ToArray(),
                    optPrefix.Concat(new[] { "rotation" }).ToArray(),
                    problems);
                CheckLayer(live, item, where, allowMultiLayer: false, problems);
                CheckPoint(item, "corner1", where, unit, problems);
                CheckPoint(item, "corner2", where, unit, problems);
                break;

            case "region":
                ObjectEdits.Fields(where, kind, given,
                    prefix.Concat(new[] { "layer", "points" }).ToArray(),
                    optPrefix.Concat(new[] { "region_kind", "is_keepout" }).ToArray(),
                    problems);
                CheckLayer(live, item, where, allowMultiLayer: false, problems);
                CheckPoints(item, where, unit, minCount: 3, problems);
                if (ObjectEdits.Text(item, "region_kind") is string rk && !PcbLibObjects.TryParseRegionKind(rk, out _))
                {
                    problems.Add(where + ": unknown region_kind " + SchEdit.Quote(rk) + ".");
                }

                break;

            case "body_3d":
                ObjectEdits.Fields(where, kind, given,
                    prefix.Concat(new[] { "layer" }).ToArray(),
                    optPrefix.Concat(new[] { "location", "points", "standoff_height", "overall_height", "step_file", "identifier", "rotation_x", "rotation_y", "rotation_z", "color" }).ToArray(),
                    problems);
                CheckLayer(live, item, where, allowMultiLayer: false, problems);
                string? stepFile = ObjectEdits.Text(item, "step_file");
                bool hasPoints = given.Contains("points");
                if (string.IsNullOrWhiteSpace(stepFile) && !hasPoints)
                {
                    problems.Add(where + ": body_3d requires either points (for an extruded 3D body) or step_file (absolute path to a .step/.stp file).");
                }

                if (given.Contains("location"))
                {
                    CheckPoint(item, "location", where, unit, problems);
                    if (hasPoints)
                    {
                        problems.Add(where + ": body_3d with points already specifies vertex coordinates; omit location.");
                    }
                }

                if (hasPoints)
                {
                    CheckPoints(item, where, unit, minCount: 3, problems);
                }

                if (!string.IsNullOrWhiteSpace(stepFile))
                {
                    if (!ReadOperations.TryNormalizeAbsolutePath(stepFile, out string fullStep))
                    {
                        problems.Add(where + ".step_file must be a full path.");
                    }
                    else if (!File.Exists(fullStep))
                    {
                        problems.Add(where + ".step_file does not exist: " + fullStep);
                    }
                    else
                    {
                        string ext = System.IO.Path.GetExtension(fullStep);
                        if (!string.Equals(ext, ".step", StringComparison.OrdinalIgnoreCase) &&
                            !string.Equals(ext, ".stp", StringComparison.OrdinalIgnoreCase))
                        {
                            problems.Add(where + ".step_file must end in .step or .stp.");
                        }
                        else if (!ReadOperations.IsValidStepFile(fullStep))
                        {
                            problems.Add(where + ".step_file does not have a valid ISO-10303-21 STEP header.");
                        }
                    }
                }

                if (ObjectEdits.Text(item, "color") is string hex && !AltiumNames.TryAltiumColorFromHex(hex, out _))
                {
                    problems.Add(where + ".color must be a #RRGGBB hex color.");
                }

                break;

            default:
                problems.Add(where + ": create_objects does not support kind " + SchEdit.Quote(kind) + " in a .PcbLib.");
                break;
        }
    }

    internal static (IPCB_Primitive Primitive, string LayerToken) CreateFootprintPrimitive(
        LiveBoard live,
        JsonElement item,
        string kind,
        LengthUnit unit,
        long originX,
        long originY,
        string where)
    {
        string layerName = ObjectEdits.Text(item, "layer")!;
        string token = live.ResolveLayer(layerName) ??
            throw OperationException.BadInput(where + ": unknown layer " + SchEdit.Quote(layerName) + ".");
        TV7_Layer v7Layer = live.LayerFromToken(token);
        IPCB_ServerInterface pcb = live.Server;

        IPCB_Primitive primitive;
        switch (kind)
        {
            case "pad":
                var pad = (IPCB_Pad)MakePrimitive(pcb, TObjectId.ePadObject);
                (int px, int py) = Coord(item.GetProperty("location"), unit, originX, originY);
                int w = Lengths.ToCoord(item.GetProperty("width").GetDouble(), unit);
                int h = Lengths.ToCoord(item.GetProperty("height").GetDouble(), unit);
                pad.SetState_Mode(TPadMode.ePadMode_Simple);
                pad.SetState_V7Layer(v7Layer);
                pad.SetState_XLocation(px);
                pad.SetState_YLocation(py);
                pad.SetState_Name(ObjectEdits.Text(item, "designator") ?? string.Empty);
                pad.SetState_TopXSize(w);
                pad.SetState_TopYSize(h);
                pad.SetState_MidXSize(w);
                pad.SetState_MidYSize(h);
                pad.SetState_BotXSize(w);
                pad.SetState_BotYSize(h);
                TShape shape = TShape.eRectangular;
                if (ObjectEdits.Text(item, "shape") is string shapeStr && PcbLibObjects.TryParsePadShape(shapeStr, out TShape parsedShape))
                {
                    shape = parsedShape;
                }

                pad.SetState_TopShape(shape);
                pad.SetState_MidShape(shape);
                pad.SetState_BotShape(shape);
                if (shape == TShape.eRoundedRectangular && item.TryGetProperty("corner_radius", out JsonElement crEl) && pad is IPCB_Pad2 pad2)
                {
                    TV7_Layer crLayer = PcbLibObjects.CornerRadiusLayer(live, pad);
                    pad2.SetState_StackCRUsePercentOnLayer(crLayer, false);
                    pad2.SetState_StackCRSizeOnLayer(crLayer, Lengths.ToCoord(crEl.GetDouble(), unit));
                }

                pad.SetState_Rotation(ObjectEdits.Number(item, "rotation") ?? 0);
                int hole = item.TryGetProperty("hole", out JsonElement holeEl) ? Lengths.ToCoord(holeEl.GetDouble(), unit) : 0;
                pad.SetState_HoleSize(hole);
                pad.SetState_Plated(ObjectEdits.Flag(item, "plated") ?? (hole > 0));
                if (item.TryGetProperty("solder_mask_expansion", out JsonElement smEl) || item.TryGetProperty("paste_mask_expansion", out JsonElement pmEl))
                {
                    TV7_PadCache cache = pad.GetState_Cache();
                    if (item.TryGetProperty("solder_mask_expansion", out JsonElement smVal))
                    {
                        cache.SolderMaskExpansion = Lengths.ToCoord(smVal.GetDouble(), unit);
                        cache.SolderMaskExpansionValid = TCacheState.eCacheManual;
                    }

                    if (item.TryGetProperty("paste_mask_expansion", out JsonElement pmVal))
                    {
                        cache.PasteMaskExpansion = Lengths.ToCoord(pmVal.GetDouble(), unit);
                        cache.PasteMaskExpansionValid = TCacheState.eCacheManual;
                    }

                    pad.SetState_Cache(cache);
                }

                if (ObjectEdits.Flag(item, "tenting_top") is bool tt)
                {
                    pad.SetState_IsTenting_Top(tt);
                }

                if (ObjectEdits.Flag(item, "tenting_bottom") is bool tb)
                {
                    pad.SetState_IsTenting_Bottom(tb);
                }

                if (ObjectEdits.Flag(item, "is_keepout") is bool pk)
                {
                    pad.SetState_IsKeepout(pk);
                }

                primitive = pad;
                break;

            case "track":
                var track = (IPCB_Track)MakePrimitive(pcb, TObjectId.eTrackObject);
                (int tx1, int ty1) = Coord(item.GetProperty("start"), unit, originX, originY);
                (int tx2, int ty2) = Coord(item.GetProperty("end"), unit, originX, originY);
                track.SetState_V7Layer(v7Layer);
                track.SetState_X1(tx1);
                track.SetState_Y1(ty1);
                track.SetState_X2(tx2);
                track.SetState_Y2(ty2);
                track.SetState_Width(Lengths.ToCoord(item.GetProperty("line_width").GetDouble(), unit));
                primitive = track;
                break;

            case "arc":
                var arc = (IPCB_Arc)MakePrimitive(pcb, TObjectId.eArcObject);
                (int ax, int ay) = Coord(item.GetProperty("center"), unit, originX, originY);
                arc.SetState_V7Layer(v7Layer);
                arc.SetState_CenterX(ax);
                arc.SetState_CenterY(ay);
                arc.SetState_Radius(Lengths.ToCoord(item.GetProperty("radius").GetDouble(), unit));
                arc.SetState_StartAngle(item.GetProperty("start_angle").GetDouble());
                arc.SetState_EndAngle(item.GetProperty("end_angle").GetDouble());
                arc.SetState_LineWidth(Lengths.ToCoord(item.GetProperty("line_width").GetDouble(), unit));
                primitive = arc;
                break;

            case "text":
                var text = (IPCB_Text)MakePrimitive(pcb, TObjectId.eTextObject);
                (int lx, int ly) = Coord(item.GetProperty("location"), unit, originX, originY);
                int th = Lengths.ToCoord(item.GetProperty("height").GetDouble(), unit);
                bool ttFont = ObjectEdits.Text(item, "font") == "truetype";
                text.SetState_V7Layer(v7Layer);
                text.SetState_XLocation(lx);
                text.SetState_YLocation(ly);
                text.SetState_Size(th);
                text.SetState_UseTTFonts(ttFont);
                if (ttFont)
                {
                    text.SetState_FontName(ObjectEdits.Text(item, "font_name") ?? "Arial");
                }
                else
                {
                    int sw = item.TryGetProperty("stroke_width", out JsonElement swEl) ? Lengths.ToCoord(swEl.GetDouble(), unit) : Math.Max(1, th / 10);
                    text.SetState_Width(sw);
                }

                text.SetState_Rotation(ObjectEdits.Number(item, "rotation") ?? 0);
                text.SetState_Mirror(ObjectEdits.Flag(item, "mirrored") ?? false);
                text.SetState_Text(ObjectEdits.Text(item, "text") ?? string.Empty);
                primitive = text;
                break;

            case "fill":
                var fill = (IPCB_Fill)MakePrimitive(pcb, TObjectId.eFillObject);
                (int fx1, int fy1) = Coord(item.GetProperty("corner1"), unit, originX, originY);
                (int fx2, int fy2) = Coord(item.GetProperty("corner2"), unit, originX, originY);
                fill.SetState_V7Layer(v7Layer);
                fill.SetState_X1Location(Math.Min(fx1, fx2));
                fill.SetState_Y1Location(Math.Min(fy1, fy2));
                fill.SetState_X2Location(Math.Max(fx1, fx2));
                fill.SetState_Y2Location(Math.Max(fy1, fy2));
                fill.SetState_Rotation(ObjectEdits.Number(item, "rotation") ?? 0);
                primitive = fill;
                break;

            case "region":
                var region = (IPCB_Region)MakePrimitive(pcb, TObjectId.eRegionObject);
                region.SetState_V7Layer(v7Layer);
                IPCB_Contour contour = pcb.PCBContourFactory();
                foreach (JsonElement pt in item.GetProperty("points").EnumerateArray())
                {
                    (int rx, int ry) = Coord(pt, unit, originX, originY);
                    contour.AddPoint(rx, ry);
                }

                region.SetOutlineContour(contour);
                if (ObjectEdits.Text(item, "region_kind") is string rk && PcbLibObjects.TryParseRegionKind(rk, out TRegionKind rkEnum))
                {
                    region.SetState_Kind(rkEnum);
                }

                if (ObjectEdits.Flag(item, "is_keepout") is bool isKo)
                {
                    region.SetState_IsKeepout(isKo);
                }

                primitive = region;
                break;

            default: // body_3d
                var body = (IPCB_ComponentBody)MakePrimitive(pcb, TObjectId.eComponentBodyObject);
                body.SetState_V7Layer(v7Layer);
                int standoff = item.TryGetProperty("standoff_height", out JsonElement stEl) ? Lengths.ToCoord(stEl.GetDouble(), unit) : 0;
                int overall = item.TryGetProperty("overall_height", out JsonElement ovEl) ? Lengths.ToCoord(ovEl.GetDouble(), unit) : Lengths.ToCoord(1.0, LengthUnit.Mm);
                if (ObjectEdits.Text(item, "identifier") is string ident)
                {
                    body.SetState_Identifier(ident);
                }

                if (ObjectEdits.Text(item, "step_file") is string stepPath && stepPath.Length > 0)
                {
                    string fullStep = ReadOperations.TryNormalizeAbsolutePath(stepPath, out string normalizedStep) ? normalizedStep : stepPath;
                    IPCB_Model model = body.ModelFactory_FromFilename(fullStep, false) ??
                        throw new OperationException(500, "step_import_failed", where + ": Altium did not load STEP model " + fullStep + ".");
                    model.SetEmbed(true);
                    double rx = ObjectEdits.Number(item, "rotation_x") ?? 0;
                    double ry = ObjectEdits.Number(item, "rotation_y") ?? 0;
                    double rz = ObjectEdits.Number(item, "rotation_z") ?? 0;
                    model.SetState(rx, ry, rz, standoff);
                    body.SetModel(model);
                    body.SetState_FromModel();
                    if (ObjectEdits.Text(item, "color") is string stepHex && AltiumNames.TryAltiumColorFromHex(stepHex, out uint stepColor))
                    {
                        body.SetBodyColor3D(stepColor);
                        body.SetOverrideColor(true);
                    }

                    (int moveX, int moveY) = item.TryGetProperty("location", out JsonElement locEl)
                        ? Coord(locEl, unit, originX, originY)
                        : (checked((int)originX), checked((int)originY));
                    if (moveX != 0 || moveY != 0)
                    {
                        body.MoveByXY(moveX, moveY);
                    }
                }
                else
                {
                    IPCB_Contour bodyContour = pcb.PCBContourFactory();
                    foreach (JsonElement pt in item.GetProperty("points").EnumerateArray())
                    {
                        (int bx, int by) = Coord(pt, unit, originX, originY);
                        bodyContour.AddPoint(bx, by);
                    }

                    body.SetOutlineContour(bodyContour);
                    uint color = ObjectEdits.Text(item, "color") is string hex && AltiumNames.TryAltiumColorFromHex(hex, out uint parsed)
                        ? parsed
                        : DefaultBody3DColor;
                    IPCB_Model extruded = body.ModelFactory_CreateExtruded(standoff, overall, color);
                    if (extruded != null)
                    {
                        body.SetModel(extruded);
                    }

                    body.SetStandoffHeight(standoff);
                    body.SetOverallHeight(overall);
                }

                primitive = body;
                break;
        }

        return (primitive, token);
    }

    // -----------------------------------------------------------------------
    // update_objects
    // -----------------------------------------------------------------------

    public EditResult Update(List<JsonElement> changes, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, Entry> index = Index();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        for (int i = 0; i < changes.Count; i++)
        {
            string where = "changes[" + i + "]";
            string id = ObjectEdits.Text(changes[i], "id") ?? string.Empty;
            if (!seen.Add(id))
            {
                problems.Add(where + ": " + id + " appears more than once.");
                continue;
            }

            if (!index.TryGetValue(id, out Entry? entry))
            {
                problems.Add(where + ": the footprint library has no object with id " + id + ".");
                continue;
            }

            CheckUpdate(changes[i], where + " (" + entry.Kind + " " + id + ")", entry, problems);
        }

        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        var result = new EditResult();
        if (dryRun)
        {
            result.Updated.AddRange(changes.Select(c => ReadEntry(index[ObjectEdits.Text(c, "id")!])));
            return result;
        }

        var updated = new List<Entry>();
        Grouped("update_objects", reverts =>
        {
            for (int i = 0; i < changes.Count; i++)
            {
                Entry entry = index[ObjectEdits.Text(changes[i], "id")!];
                JsonElement set = changes[i].GetProperty("set");
                if (entry.Primitive is IPCB_ComponentBody body)
                {
                    ApplyBody3DUpdate(entry, body, set, reverts);
                }
                else
                {
                    // Apply layer, shape, and font before dependent fields (corner_radius, font_name, stroke_width).
                    foreach (JsonProperty field in set.EnumerateObject().OrderBy(f => f.Name is "layer" or "shape" or "font" ? 0 : 1))
                    {
                        ApplyUpdate(entry, field, set, reverts);
                    }
                }

                if (entry.OwnerFootprint != null)
                {
                    IPCB_LibComponent ownerFp = entry.OwnerFootprint;
                    ownerFp.GraphicallyInvalidate();
                    reverts.Push(() => ownerFp.GraphicallyInvalidate());
                }

                updated.Add(entry);
            }
        });
        Finish();
        result.Updated.AddRange(updated.Select(ReadEntry));
        return result;
    }

    private void CheckUpdate(JsonElement change, string where, Entry entry, List<string> problems)
    {
        string[] allowed = entry.Kind switch
        {
            "footprint" => new[] { "name", "description", "height", "parameters", "remove_parameters" },
            "pad" => new[] { "location", "designator", "layer", "width", "height", "shape", "rotation", "hole", "plated", "corner_radius", "solder_mask_expansion", "paste_mask_expansion", "tenting_top", "tenting_bottom", "is_keepout" },
            "track" => new[] { "start", "end", "line_width", "layer" },
            "arc" => new[] { "center", "radius", "start_angle", "end_angle", "line_width", "layer" },
            "text" => new[] { "location", "text", "height", "rotation", "mirrored", "font", "font_name", "stroke_width", "layer" },
            "fill" => new[] { "corner1", "corner2", "rotation", "layer" },
            "region" => new[] { "points", "region_kind", "is_keepout", "layer" },
            "body_3d" => new[] { "location", "points", "step_file", "standoff_height", "overall_height", "identifier", "rotation_x", "rotation_y", "rotation_z", "color", "layer" },
            _ => Array.Empty<string>(),
        };
        if (allowed.Length == 0)
        {
            problems.Add(where + ": cannot update " + entry.Kind + ".");
            return;
        }

        JsonElement set = change.GetProperty("set");
        JsonElement expect = change.GetProperty("expect");
        var setNames = set.EnumerateObject().Select(p => p.Name).ToHashSet(StringComparer.Ordinal);
        var expectNames = expect.EnumerateObject().Select(p => p.Name).ToHashSet(StringComparer.Ordinal);
        if (setNames.Count == 0)
        {
            problems.Add(where + ": set names no field to change.");
            return;
        }

        if (!setNames.SetEquals(expectNames))
        {
            problems.Add(where + ": expect must give the current value of exactly the fields in set (" + string.Join(", ", setNames) + ").");
        }

        foreach (JsonProperty field in set.EnumerateObject())
        {
            if (!allowed.Contains(field.Name))
            {
                problems.Add(where + ": " + field.Name + " cannot be changed on " + entry.Kind + ".");
                continue;
            }

            if (expect.TryGetProperty(field.Name, out JsonElement expected))
            {
                if (field.Name == "parameters" && entry.Footprint is IPCB_LibComponent pFp)
                {
                    if (BoardEdit.TryReadStringMap(field.Value, where + ".set.parameters", problems, out Dictionary<string, string> setMap) &&
                        BoardEdit.TryReadStringMap(expected, where + ".expect.parameters", problems, out Dictionary<string, string> expMap))
                    {
                        problems.AddRange(PcbHelpers.ValidateParameterPatch(AltiumSdkCompat.ReadFootprintParameters(pFp), setMap, expMap, where));
                    }

                    continue;
                }

                if (field.Name == "remove_parameters" && entry.Footprint is IPCB_LibComponent rFp)
                {
                    if (BoardEdit.TryReadStringList(field.Value, where + ".set.remove_parameters", problems, out List<string> remList) &&
                        BoardEdit.TryReadStringList(expected, where + ".expect.remove_parameters", problems, out List<string> expList))
                    {
                        problems.AddRange(PcbHelpers.ValidateRemoveParameters(AltiumSdkCompat.ReadFootprintParameters(rFp), remList, expList, where));
                    }

                    continue;
                }

                CheckExpect(entry, field.Name, expected, where, problems);
            }

            ValidateUpdateFieldValue(entry, field.Name, field.Value, set, where, problems);
        }

        if (entry.Primitive is IPCB_ComponentBody && set.TryGetProperty("step_file", out _) && set.TryGetProperty("points", out _))
        {
            problems.Add(where + ": step_file and points cannot be set together on a body_3d.");
        }

        if (entry.Primitive is IPCB_Text txt && (set.TryGetProperty("font", out _) || set.TryGetProperty("font_name", out _) || set.TryGetProperty("stroke_width", out _)))
        {
            bool effTrueType = set.TryGetProperty("font", out JsonElement fontEl) && fontEl.ValueKind == JsonValueKind.String
                ? fontEl.GetString() == "truetype"
                : txt.GetState_UseTTFonts();
            if (!effTrueType && set.TryGetProperty("font_name", out _))
            {
                problems.Add(where + ": font_name only applies when font is \"truetype\".");
            }

            if (effTrueType && set.TryGetProperty("stroke_width", out _))
            {
                problems.Add(where + ": stroke_width only applies when font is \"stroke\".");
            }
        }

        if (entry.Primitive is IPCB_Pad chkPad && set.TryGetProperty("hole", out JsonElement padHoleEl) &&
            padHoleEl.ValueKind == JsonValueKind.Number && double.IsFinite(padHoleEl.GetDouble()) && padHoleEl.GetDouble() > 0)
        {
            string effLayer = set.TryGetProperty("layer", out JsonElement padLayerEl) && padLayerEl.ValueKind == JsonValueKind.String
                ? (backing.ResolveLayer(padLayerEl.GetString() ?? string.Empty) ?? string.Empty)
                : backing.LayerToken(chkPad.GetState_V7Layer());
            if (effLayer != "MULTILAYER")
            {
                problems.Add(where + ": hole > 0 requires layer MULTILAYER (through-hole pad).");
            }
        }
    }

    private void CheckExpect(Entry entry, string field, JsonElement expected, string where, List<string> problems)
    {
        if (field == "points")
        {
            if (expected.ValueKind != JsonValueKind.Array)
            {
                problems.Add(where + ": expect.points must be an array of points {x, y}.");
                return;
            }

            List<(long X, long Y)> curPts = CurrentPoints(entry);
            var expPts = new List<(int X, int Y)>();
            int idx = 0;
            foreach (JsonElement pt in expected.EnumerateArray())
            {
                if (!TryCoord(pt, Unit, 0, 0, where + ".expect.points[" + idx + "]", problems, out (int X, int Y) parsedPt))
                {
                    return;
                }

                expPts.Add(parsedPt);
                idx++;
            }

            if (expPts.Count != curPts.Count)
            {
                problems.Add(where + ": points has " + curPts.Count + " vertices, not the expected " + expPts.Count + ".");
                return;
            }

            for (int i = 0; i < expPts.Count; i++)
            {
                if (Math.Abs((long)expPts[i].X - curPts[i].X) > 10 || Math.Abs((long)expPts[i].Y - curPts[i].Y) > 10)
                {
                    problems.Add(where + ": points[" + i + "] does not match expected coordinates.");
                    return;
                }
            }

            return;
        }

        if (field is "location" or "start" or "end" or "center" or "corner1" or "corner2")
        {
            if (!TryCoord(expected, Unit, 0, 0, where + ".expect." + field, problems, out (int X, int Y) expPt))
            {
                return;
            }

            (int cx, int cy) = CurrentPoint(entry, field);
            if (Math.Abs((long)expPt.X - cx) > 10 || Math.Abs((long)expPt.Y - cy) > 10)
            {
                problems.Add(where + ": " + field + " does not match expected coordinates.");
            }

            return;
        }

        if (field is "plated" or "tenting_top" or "tenting_bottom" or "is_keepout" or "mirrored")
        {
            bool cur = CurrentBool(entry, field);
            if (expected.ValueKind is not (JsonValueKind.True or JsonValueKind.False) || expected.GetBoolean() != cur)
            {
                problems.Add(where + ": " + field + " is " + cur + ", not the expected " + expected + ".");
            }

            return;
        }

        if (field is "rotation" or "start_angle" or "end_angle" or "rotation_x" or "rotation_y" or "rotation_z")
        {
            double cur = CurrentNumber(entry, field);
            if (expected.ValueKind != JsonValueKind.Number || !double.IsFinite(expected.GetDouble()) || Math.Abs(expected.GetDouble() - cur) > 0.05)
            {
                problems.Add(where + ": " + field + " is " + cur.ToString(CultureInfo.InvariantCulture) + ", not the expected " + expected + ".");
            }

            return;
        }

        if (field is "height" or "width" or "hole" or "corner_radius" or "solder_mask_expansion" or "paste_mask_expansion" or "line_width" or "stroke_width" or "radius" or "standoff_height" or "overall_height")
        {
            if (expected.ValueKind != JsonValueKind.Number || !double.IsFinite(expected.GetDouble()))
            {
                problems.Add(where + ": expect." + field + " must be a number.");
                return;
            }

            int expCoord;
            try
            {
                expCoord = Lengths.ToCoord(expected.GetDouble(), Unit);
            }
            catch (OverflowException exception)
            {
                problems.Add(where + ": expect." + field + ": " + exception.Message);
                return;
            }

            int curCoord = CurrentCoordLength(entry, field);
            if (Math.Abs((long)expCoord - curCoord) > 10)
            {
                problems.Add(where + ": " + field + " is " + Lengths.FromCoord(curCoord, Unit).ToString(CultureInfo.InvariantCulture) + ", not the expected " + expected + ".");
            }

            return;
        }

        string current = CurrentToken(entry, field);
        string wanted = expected.ValueKind == JsonValueKind.String ? expected.GetString() ?? string.Empty : "(not given)";
        if (field == "layer")
        {
            string normExp = wanted.Length == 0 ? string.Empty : (backing.ResolveLayer(wanted) ?? wanted);
            if (!string.Equals(current, normExp, StringComparison.OrdinalIgnoreCase))
            {
                problems.Add(where + ": " + field + " is " + current + ", not the expected " + wanted + ".");
            }
        }
        else if (field == "color")
        {
            if (!string.Equals(current, wanted, StringComparison.OrdinalIgnoreCase))
            {
                problems.Add(where + ": " + field + " is " + current + ", not the expected " + wanted + ".");
            }
        }
        else if (!string.Equals(current, wanted, StringComparison.Ordinal))
        {
            problems.Add(where + ": " + field + " is " + current + ", not the expected " + wanted + ".");
        }
    }

    private void ValidateUpdateFieldValue(Entry entry, string field, JsonElement value, JsonElement set, string where, List<string> problems)
    {
        if (field is "plated" or "tenting_top" or "tenting_bottom" or "is_keepout" or "mirrored")
        {
            if (value.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
            {
                problems.Add(where + ": " + field + " must be a boolean.");
            }

            return;
        }

        if (field == "name" && entry.Footprint is IPCB_LibComponent fp)
        {
            string newName = (value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty).Trim();
            if (newName.Length == 0 || newName.Any(char.IsControl))
            {
                problems.Add(where + ": footprint name must be a non-empty single-line string.");
            }
            else if (!string.Equals(newName, fp.GetState_Pattern(), StringComparison.OrdinalIgnoreCase) &&
                     library.GetComponentByName(newName) != null)
            {
                problems.Add(where + ": the library already has a footprint named " + SchEdit.Quote(newName) + ".");
            }
        }
        else if (field == "layer")
        {
            if (value.ValueKind != JsonValueKind.String)
            {
                problems.Add(where + ": layer must be a string.");
                return;
            }

            string ln = value.GetString() ?? string.Empty;
            string? tok = backing.ResolveLayer(ln);
            if (tok == null)
            {
                problems.Add(where + ": unknown layer " + SchEdit.Quote(ln) + ".");
            }
            else if (tok == "MULTILAYER" && entry.Kind != "pad")
            {
                problems.Add(where + ": " + entry.Kind + " cannot be placed on MULTILAYER.");
            }
        }
        else if (field is "location" or "start" or "end" or "center" or "corner1" or "corner2")
        {
            _ = TryCoord(value, Unit, 0, 0, where + "." + field, problems, out _);
        }
        else if (field == "points")
        {
            if (entry.Primitive is IPCB_ComponentBody ptsBody && ptsBody.GetState_ModelType() != T3DModelType.e3DModelType_Extruded)
            {
                problems.Add(where + ": points can only be changed on an extruded body_3d.");
                return;
            }

            if (value.ValueKind != JsonValueKind.Array)
            {
                problems.Add(where + ": points must be an array of points {x, y}.");
                return;
            }

            var pts = new List<(long X, long Y)>();
            int idx = 0;
            foreach (JsonElement pt in value.EnumerateArray())
            {
                if (TryCoord(pt, Unit, 0, 0, where + ".points[" + idx + "]", problems, out (int X, int Y) parsedPt))
                {
                    pts.Add((parsedPt.X, parsedPt.Y));
                }

                idx++;
            }

            if (!PcbHelpers.HasNonZeroArea(pts))
            {
                problems.Add(where + ": points must have at least three non-collinear vertices.");
            }
        }
        else if (field is "width" or "line_width" or "stroke_width" or "radius" or "overall_height" ||
                 (field == "height" && entry.Footprint == null))
        {
            if (value.ValueKind != JsonValueKind.Number || !double.IsFinite(value.GetDouble()))
            {
                problems.Add(where + ": " + field + " must be a positive number.");
                return;
            }

            try
            {
                if (Lengths.ToCoord(value.GetDouble(), Unit) <= 0)
                {
                    problems.Add(where + ": " + field + " must be positive.");
                }
            }
            catch (OverflowException exception)
            {
                problems.Add(where + "." + field + ": " + exception.Message);
            }
        }
        else if (field is "hole" or "corner_radius" or "standoff_height" || (field == "height" && entry.Footprint != null))
        {
            if (value.ValueKind != JsonValueKind.Number || !double.IsFinite(value.GetDouble()))
            {
                problems.Add(where + ": " + field + " must be a non-negative number.");
                return;
            }

            try
            {
                if (Lengths.ToCoord(value.GetDouble(), Unit) < 0)
                {
                    problems.Add(where + ": " + field + " must be >= 0.");
                }
            }
            catch (OverflowException exception)
            {
                problems.Add(where + "." + field + ": " + exception.Message);
            }
        }
        else if (field is "solder_mask_expansion" or "paste_mask_expansion")
        {
            if (value.ValueKind != JsonValueKind.Number || !double.IsFinite(value.GetDouble()))
            {
                problems.Add(where + ": " + field + " must be a finite number.");
                return;
            }

            try
            {
                _ = Lengths.ToCoord(value.GetDouble(), Unit);
            }
            catch (OverflowException exception)
            {
                problems.Add(where + "." + field + ": " + exception.Message);
            }
        }
        else if (field is "start_angle" or "end_angle")
        {
            if (value.ValueKind != JsonValueKind.Number || !double.IsFinite(value.GetDouble()) || value.GetDouble() < 0 || value.GetDouble() > 360)
            {
                problems.Add(where + ": " + field + " must be 0 to 360 degrees.");
            }
        }
        else if (field is "rotation" or "rotation_x" or "rotation_y" or "rotation_z")
        {
            if (value.ValueKind != JsonValueKind.Number || !double.IsFinite(value.GetDouble()))
            {
                problems.Add(where + ": " + field + " must be a finite number.");
            }
            else if (field is "rotation_x" or "rotation_y" or "rotation_z" && entry.Primitive is IPCB_ComponentBody rotBody &&
                     !set.TryGetProperty("step_file", out _) &&
                     (rotBody.GetState_ModelType() != T3DModelType.e3DModelType_Generic || rotBody.GetModel() == null))
            {
                problems.Add(where + ": " + field + " can only be changed on a STEP/generic body_3d.");
            }
        }
        else if (field == "step_file")
        {
            string stepFile = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (string.IsNullOrWhiteSpace(stepFile) || !ReadOperations.TryNormalizeAbsolutePath(stepFile, out string fullStep) || !File.Exists(fullStep))
            {
                problems.Add(where + ".step_file must be an existing full path to a .step/.stp file.");
            }
            else if (!ReadOperations.IsValidStepFile(fullStep))
            {
                problems.Add(where + ".step_file does not have a valid ISO-10303-21 STEP header.");
            }
        }
        else if (field == "shape")
        {
            string sh = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (!PcbLibObjects.TryParsePadShape(sh, out _))
            {
                problems.Add(where + ": unknown pad shape.");
            }
        }
        else if (field == "region_kind")
        {
            string rk = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (!PcbLibObjects.TryParseRegionKind(rk, out _))
            {
                problems.Add(where + ": unknown region_kind.");
            }
        }
        else if (field == "font")
        {
            string f = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (f != "stroke" && f != "truetype")
            {
                problems.Add(where + ": font must be \"stroke\" or \"truetype\".");
            }
        }
        else if (field == "font_name")
        {
            string fn = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (fn.Trim().Length == 0 || fn.Any(char.IsControl))
            {
                problems.Add(where + ": font_name must be a non-empty single-line string.");
            }
        }
        else if (field == "text")
        {
            string t = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (t.Length == 0 || t.Any(char.IsControl))
            {
                problems.Add(where + ": text must be one line with no control characters.");
            }
        }
        else if (field == "color")
        {
            string hex = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (!AltiumNames.TryAltiumColorFromHex(hex, out _))
            {
                problems.Add(where + ".color must be a #RRGGBB hex color.");
            }
        }
        else if (field is "designator" or "identifier" or "description")
        {
            if (value.ValueKind != JsonValueKind.String)
            {
                problems.Add(where + ": " + field + " must be a string.");
            }
        }
    }

    private static bool CurrentBool(Entry entry, string field) => entry.Primitive switch
    {
        IPCB_Pad p => field switch
        {
            "plated" => p.GetState_Plated(),
            "tenting_top" => p.GetState_IsTenting_Top(),
            "tenting_bottom" => p.GetState_IsTenting_Bottom(),
            "is_keepout" => p.GetState_IsKeepout(),
            _ => false,
        },
        IPCB_Text tx => field == "mirrored" && tx.GetState_Mirror(),
        IPCB_Region r => field == "is_keepout" && r.GetState_IsKeepout(),
        _ => false,
    };

    private static List<(long X, long Y)> CurrentPoints(Entry entry)
    {
        IPCB_Contour? contour = entry.Primitive is IPCB_Region r ? r.GetMainContour() : null;
        var pts = new List<(long X, long Y)>();
        int count = contour?.GetState_Count() ?? 0;
        for (int i = 0; i < count; i++)
        {
            pts.Add((contour!.GetState_PointX(i), contour.GetState_PointY(i)));
        }

        return pts;
    }

    private static (int X, int Y) CurrentPoint(Entry entry, string field) => entry.Primitive switch
    {
        IPCB_Pad p => (p.GetState_XLocation(), p.GetState_YLocation()),
        IPCB_Track t => field == "start" ? (t.GetState_X1(), t.GetState_Y1()) : (t.GetState_X2(), t.GetState_Y2()),
        IPCB_Arc a => (a.GetState_CenterX(), a.GetState_CenterY()),
        IPCB_Text tx => (tx.GetState_XLocation(), tx.GetState_YLocation()),
        IPCB_Fill f => field == "corner1" ? (f.GetState_X1Location(), f.GetState_Y1Location()) : (f.GetState_X2Location(), f.GetState_Y2Location()),
        IPCB_ComponentBody b => PcbLibObjects.BodyCenter(b),
        _ => (0, 0),
    };

    private static double CurrentNumber(Entry entry, string field)
    {
        if (entry.Primitive is IPCB_ComponentBody b && field is "rotation_x" or "rotation_y" or "rotation_z")
        {
            if (b.GetModel() is IPCB_Model m)
            {
                m.GetState(out double rx, out double ry, out double rz, out _);
                return field == "rotation_x" ? rx : field == "rotation_y" ? ry : rz;
            }

            return 0;
        }

        return entry.Primitive switch
        {
            IPCB_Pad p => p.GetState_Rotation(),
            IPCB_Arc a => field == "start_angle" ? a.GetState_StartAngle() : a.GetState_EndAngle(),
            IPCB_Text tx => tx.GetState_Rotation(),
            IPCB_Fill f => f.GetState_Rotation(),
            _ => 0,
        };
    }

    private int CurrentCoordLength(Entry entry, string field)
    {
        if (entry.Footprint is IPCB_LibComponent fp)
        {
            return field == "height" ? fp.GetState_Height() : 0;
        }

        return entry.Primitive switch
        {
            IPCB_Pad p => field switch
            {
                "width" => p.GetState_TopXSize(),
                "height" => p.GetState_TopYSize(),
                "hole" => (long)p.GetState_V7Layer().ID == backing.MultiLayerId ? p.GetState_HoleSize() : 0,
                "corner_radius" => p is IPCB_Pad2 p2 ? p2.GetState_CornerRadiusOnLayer(PcbLibObjects.CornerRadiusLayer(backing, p)) : 0,
                "solder_mask_expansion" => p.GetState_SolderMaskExpansion(),
                "paste_mask_expansion" => p.GetState_PasteMaskExpansion(),
                _ => 0,
            },
            IPCB_Track t => t.GetState_Width(),
            IPCB_Arc a => field == "radius" ? a.GetState_Radius() : a.GetState_LineWidth(),
            IPCB_Text tx => field == "stroke_width" ? (tx.GetState_UseTTFonts() ? 0 : tx.GetState_Width()) : tx.GetState_Size(),
            IPCB_ComponentBody b => field == "standoff_height" ? b.GetStandoffHeight() : b.GetOverallHeight(),
            _ => 0,
        };
    }

    private string CurrentToken(Entry entry, string field)
    {
        if (entry.Footprint is IPCB_LibComponent fp)
        {
            return field switch
            {
                "name" => fp.GetState_Pattern() ?? string.Empty,
                "description" => fp.GetState_Description() ?? string.Empty,
                _ => string.Empty,
            };
        }

        IPCB_Primitive p = entry.Primitive!;
        if (field == "layer")
        {
            return backing.LayerToken(p.GetState_V7Layer());
        }

        return p switch
        {
            IPCB_Pad pad => field switch
            {
                "designator" => pad.GetState_Name() ?? string.Empty,
                "shape" => AltiumNames.CanonicalPadShape(pad.GetState_TopShape().ToString()),
                _ => string.Empty,
            },
            IPCB_Text txt => field switch
            {
                "text" => txt.GetState_Text() ?? string.Empty,
                "font" => txt.GetState_UseTTFonts() ? "truetype" : "stroke",
                "font_name" => txt.GetState_UseTTFonts() ? txt.GetState_FontName() ?? string.Empty : string.Empty,
                _ => string.Empty,
            },
            IPCB_ComponentBody body => field switch
            {
                "identifier" => body.GetState_Identifier() ?? string.Empty,
                "step_file" => PcbLibObjects.BodyStepName(body),
                "color" => AltiumNames.ColorHexFromAltium(body.GetBodyColor3D()),
                _ => string.Empty,
            },
            IPCB_Region reg => field == "region_kind" ? AltiumNames.CanonicalRegionKind(reg.GetState_Kind().ToString()) : string.Empty,
            _ => string.Empty,
        };
    }

    private void ApplyUpdate(Entry entry, JsonProperty field, JsonElement set, Stack<Action> reverts)
    {
        if (entry.Footprint is IPCB_LibComponent fp)
        {
            fp.BeginModify();
            try
            {
                switch (field.Name)
                {
                    case "name":
                        string oldName = fp.GetState_Pattern() ?? string.Empty;
                        string newName = field.Value.GetString()!.Trim();
                        fp.SetState_Pattern(newName);
                        reverts.Push(() => fp.SetState_Pattern(oldName));
                        break;
                    case "description":
                        string oldDesc = fp.GetState_Description() ?? string.Empty;
                        string newDesc = field.Value.GetString() ?? string.Empty;
                        fp.SetState_Description(newDesc);
                        reverts.Push(() => fp.SetState_Description(oldDesc));
                        break;
                    case "height":
                        int oldH = fp.GetState_Height();
                        int newH = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        fp.SetState_Height(newH);
                        reverts.Push(() => fp.SetState_Height(oldH));
                        break;
                    case "parameters":
                    {
                        BoardEdit.TryReadStringMap(field.Value, "parameters", new List<string>(), out Dictionary<string, string> patchMap);
                        Dictionary<string, string> oldParams = AltiumSdkCompat.ReadFootprintParameters(fp);
                        Dictionary<string, string> merged = PcbHelpers.MergeParameterPatch(oldParams, patchMap, null);
                        if (!AltiumSdkCompat.TryWriteFootprintParameters(backing, fp, merged, out string? err))
                        {
                            throw new OperationException(500, "footprint_parameters_unsupported", err ?? "Failed to update footprint parameters.");
                        }

                        reverts.Push(() => AltiumSdkCompat.TryWriteFootprintParameters(backing, fp, oldParams, out _));
                        break;
                    }

                    case "remove_parameters":
                    {
                        BoardEdit.TryReadStringList(field.Value, "remove_parameters", new List<string>(), out List<string> removeList);
                        Dictionary<string, string> oldParams = AltiumSdkCompat.ReadFootprintParameters(fp);
                        Dictionary<string, string> merged = PcbHelpers.MergeParameterPatch(oldParams, null, removeList);
                        if (!AltiumSdkCompat.TryWriteFootprintParameters(backing, fp, merged, out string? err))
                        {
                            throw new OperationException(500, "footprint_parameters_unsupported", err ?? "Failed to update footprint parameters.");
                        }

                        reverts.Push(() => AltiumSdkCompat.TryWriteFootprintParameters(backing, fp, oldParams, out _));
                        break;
                    }
                }
            }
            finally
            {
                fp.EndModify();
            }

            return;
        }

        IPCB_Primitive p = entry.Primitive!;
        void Modify(Action action)
        {
            p.BeginModify();
            try
            {
                action();
            }
            finally
            {
                p.EndModify();
            }
        }

        if (field.Name == "layer")
        {
            TV7_Layer oldL = p.GetState_V7Layer();
            TV7_Layer newL = backing.LayerFromToken(backing.ResolveLayer(field.Value.GetString()!)!);
            Modify(() => p.SetState_V7Layer(newL));
            reverts.Push(() => Modify(() => p.SetState_V7Layer(oldL)));
            return;
        }

        switch (p)
        {
            case IPCB_Pad pad:
                switch (field.Name)
                {
                    case "location":
                        int ox = pad.GetState_XLocation(), oy = pad.GetState_YLocation();
                        (int nx, int ny) = Coord(field.Value, Unit, 0, 0);
                        Modify(() => { pad.SetState_XLocation(nx); pad.SetState_YLocation(ny); });
                        reverts.Push(() => Modify(() => { pad.SetState_XLocation(ox); pad.SetState_YLocation(oy); }));
                        break;
                    case "designator":
                        string od = pad.GetState_Name() ?? string.Empty;
                        string nd = field.Value.GetString() ?? string.Empty;
                        Modify(() => pad.SetState_Name(nd));
                        reverts.Push(() => Modify(() => pad.SetState_Name(od)));
                        break;
                    case "width":
                        int ow = pad.GetState_TopXSize();
                        int nw = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        Modify(() => { pad.SetState_TopXSize(nw); pad.SetState_MidXSize(nw); pad.SetState_BotXSize(nw); });
                        reverts.Push(() => Modify(() => { pad.SetState_TopXSize(ow); pad.SetState_MidXSize(ow); pad.SetState_BotXSize(ow); }));
                        break;
                    case "height":
                        int oh = pad.GetState_TopYSize();
                        int nh = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        Modify(() => { pad.SetState_TopYSize(nh); pad.SetState_MidYSize(nh); pad.SetState_BotYSize(nh); });
                        reverts.Push(() => Modify(() => { pad.SetState_TopYSize(oh); pad.SetState_MidYSize(oh); pad.SetState_BotYSize(oh); }));
                        break;
                    case "shape":
                        TShape os = pad.GetState_TopShape();
                        PcbLibObjects.TryParsePadShape(field.Value.GetString(), out TShape ns);
                        Modify(() => { pad.SetState_TopShape(ns); pad.SetState_MidShape(ns); pad.SetState_BotShape(ns); });
                        reverts.Push(() => Modify(() => { pad.SetState_TopShape(os); pad.SetState_MidShape(os); pad.SetState_BotShape(os); }));
                        break;
                    case "rotation":
                        double orot = pad.GetState_Rotation();
                        double nrot = field.Value.GetDouble();
                        Modify(() => pad.SetState_Rotation(nrot));
                        reverts.Push(() => Modify(() => pad.SetState_Rotation(orot)));
                        break;
                    case "hole":
                        int ohole = pad.GetState_HoleSize();
                        int nhole = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        Modify(() => pad.SetState_HoleSize(nhole));
                        reverts.Push(() => Modify(() => pad.SetState_HoleSize(ohole)));
                        break;
                    case "plated":
                        bool opl = pad.GetState_Plated();
                        bool npl = field.Value.GetBoolean();
                        Modify(() => pad.SetState_Plated(npl));
                        reverts.Push(() => Modify(() => pad.SetState_Plated(opl)));
                        break;
                    case "corner_radius":
                        if (pad is IPCB_Pad2 p2)
                        {
                            TV7_Layer crLayer = PcbLibObjects.CornerRadiusLayer(backing, pad);
                            bool oldUsePct = p2.GetState_StackCRUsePercentOnLayer(crLayer);
                            byte oldPct = p2.GetState_StackCRPctOnLayer(crLayer);
                            int ocr = p2.GetState_CornerRadiusOnLayer(crLayer);
                            int ncr = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                            Modify(() => { p2.SetState_StackCRUsePercentOnLayer(crLayer, false); p2.SetState_StackCRSizeOnLayer(crLayer, ncr); });
                            reverts.Push(() => Modify(() =>
                            {
                                p2.SetState_StackCRUsePercentOnLayer(crLayer, oldUsePct);
                                if (oldUsePct) p2.SetState_StackCRPctOnLayer(crLayer, oldPct);
                                else p2.SetState_StackCRSizeOnLayer(crLayer, ocr);
                            }));
                        }

                        break;
                    case "solder_mask_expansion":
                        TV7_PadCache oldSm = pad.GetState_Cache();
                        TV7_PadCache newSm = oldSm;
                        newSm.SolderMaskExpansion = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        newSm.SolderMaskExpansionValid = TCacheState.eCacheManual;
                        Modify(() => pad.SetState_Cache(newSm));
                        reverts.Push(() => Modify(() => pad.SetState_Cache(oldSm)));
                        break;
                    case "paste_mask_expansion":
                        TV7_PadCache oldPm = pad.GetState_Cache();
                        TV7_PadCache newPm = oldPm;
                        newPm.PasteMaskExpansion = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        newPm.PasteMaskExpansionValid = TCacheState.eCacheManual;
                        Modify(() => pad.SetState_Cache(newPm));
                        reverts.Push(() => Modify(() => pad.SetState_Cache(oldPm)));
                        break;
                    case "tenting_top":
                        bool ott = pad.GetState_IsTenting_Top();
                        bool ntt = field.Value.GetBoolean();
                        Modify(() => pad.SetState_IsTenting_Top(ntt));
                        reverts.Push(() => Modify(() => pad.SetState_IsTenting_Top(ott)));
                        break;
                    case "tenting_bottom":
                        bool otb = pad.GetState_IsTenting_Bottom();
                        bool ntb = field.Value.GetBoolean();
                        Modify(() => pad.SetState_IsTenting_Bottom(ntb));
                        reverts.Push(() => Modify(() => pad.SetState_IsTenting_Bottom(otb)));
                        break;
                    case "is_keepout":
                        bool oko = pad.GetState_IsKeepout();
                        bool nko = field.Value.GetBoolean();
                        Modify(() => pad.SetState_IsKeepout(nko));
                        reverts.Push(() => Modify(() => pad.SetState_IsKeepout(oko)));
                        break;
                }

                break;

            case IPCB_Track tr:
                if (field.Name == "start")
                {
                    int ox = tr.GetState_X1(), oy = tr.GetState_Y1();
                    (int nx, int ny) = Coord(field.Value, Unit, 0, 0);
                    Modify(() => { tr.SetState_X1(nx); tr.SetState_Y1(ny); });
                    reverts.Push(() => Modify(() => { tr.SetState_X1(ox); tr.SetState_Y1(oy); }));
                }
                else if (field.Name == "end")
                {
                    int ox = tr.GetState_X2(), oy = tr.GetState_Y2();
                    (int nx, int ny) = Coord(field.Value, Unit, 0, 0);
                    Modify(() => { tr.SetState_X2(nx); tr.SetState_Y2(ny); });
                    reverts.Push(() => Modify(() => { tr.SetState_X2(ox); tr.SetState_Y2(oy); }));
                }
                else if (field.Name == "line_width")
                {
                    int ow = tr.GetState_Width();
                    int nw = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                    Modify(() => tr.SetState_Width(nw));
                    reverts.Push(() => Modify(() => tr.SetState_Width(ow)));
                }

                break;

            case IPCB_Arc arc:
                if (field.Name == "center")
                {
                    int ox = arc.GetState_CenterX(), oy = arc.GetState_CenterY();
                    (int nx, int ny) = Coord(field.Value, Unit, 0, 0);
                    Modify(() => { arc.SetState_CenterX(nx); arc.SetState_CenterY(ny); });
                    reverts.Push(() => Modify(() => { arc.SetState_CenterX(ox); arc.SetState_CenterY(oy); }));
                }
                else if (field.Name == "radius")
                {
                    int orad = arc.GetState_Radius();
                    int nrad = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                    Modify(() => arc.SetState_Radius(nrad));
                    reverts.Push(() => Modify(() => arc.SetState_Radius(orad)));
                }
                else if (field.Name == "start_angle")
                {
                    double oa = arc.GetState_StartAngle();
                    double na = field.Value.GetDouble();
                    Modify(() => arc.SetState_StartAngle(na));
                    reverts.Push(() => Modify(() => arc.SetState_StartAngle(oa)));
                }
                else if (field.Name == "end_angle")
                {
                    double oa = arc.GetState_EndAngle();
                    double na = field.Value.GetDouble();
                    Modify(() => arc.SetState_EndAngle(na));
                    reverts.Push(() => Modify(() => arc.SetState_EndAngle(oa)));
                }
                else if (field.Name == "line_width")
                {
                    int ow = arc.GetState_LineWidth();
                    int nw = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                    Modify(() => arc.SetState_LineWidth(nw));
                    reverts.Push(() => Modify(() => arc.SetState_LineWidth(ow)));
                }

                break;

            case IPCB_Text txt:
                if (field.Name == "location")
                {
                    int ox = txt.GetState_XLocation(), oy = txt.GetState_YLocation();
                    (int nx, int ny) = Coord(field.Value, Unit, 0, 0);
                    Modify(() => { txt.SetState_XLocation(nx); txt.SetState_YLocation(ny); });
                    reverts.Push(() => Modify(() => { txt.SetState_XLocation(ox); txt.SetState_YLocation(oy); }));
                }
                else if (field.Name == "text")
                {
                    string ot = txt.GetState_Text() ?? string.Empty;
                    string nt = field.Value.GetString() ?? string.Empty;
                    Modify(() => txt.SetState_Text(nt));
                    reverts.Push(() => Modify(() => txt.SetState_Text(ot)));
                }
                else if (field.Name == "height")
                {
                    int oh = txt.GetState_Size();
                    int nh = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                    Modify(() => txt.SetState_Size(nh));
                    reverts.Push(() => Modify(() => txt.SetState_Size(oh)));
                }
                else if (field.Name == "rotation")
                {
                    double orot = txt.GetState_Rotation();
                    double nrot = field.Value.GetDouble();
                    Modify(() => txt.SetState_Rotation(nrot));
                    reverts.Push(() => Modify(() => txt.SetState_Rotation(orot)));
                }
                else if (field.Name == "mirrored")
                {
                    bool om = txt.GetState_Mirror();
                    bool nm = field.Value.GetBoolean();
                    Modify(() => txt.SetState_Mirror(nm));
                    reverts.Push(() => Modify(() => txt.SetState_Mirror(om)));
                }
                else if (field.Name == "font")
                {
                    bool oldTt = txt.GetState_UseTTFonts();
                    bool newTt = field.Value.GetString() == "truetype";
                    Modify(() => txt.SetState_UseTTFonts(newTt));
                    reverts.Push(() => Modify(() => txt.SetState_UseTTFonts(oldTt)));
                    if (newTt && !set.TryGetProperty("font_name", out _) && string.IsNullOrWhiteSpace(txt.GetState_FontName()))
                    {
                        string oldFn = txt.GetState_FontName() ?? string.Empty;
                        Modify(() => txt.SetState_FontName("Arial"));
                        reverts.Push(() => Modify(() => txt.SetState_FontName(oldFn)));
                    }
                }
                else if (field.Name == "font_name")
                {
                    string oldFn = txt.GetState_FontName() ?? string.Empty;
                    string newFn = field.Value.GetString() ?? string.Empty;
                    Modify(() => txt.SetState_FontName(newFn));
                    reverts.Push(() => Modify(() => txt.SetState_FontName(oldFn)));
                }
                else if (field.Name == "stroke_width")
                {
                    int oldSw = txt.GetState_Width();
                    int newSw = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                    Modify(() => txt.SetState_Width(newSw));
                    reverts.Push(() => Modify(() => txt.SetState_Width(oldSw)));
                }

                break;

            case IPCB_Fill fill:
                if (field.Name == "corner1")
                {
                    int ox = fill.GetState_X1Location(), oy = fill.GetState_Y1Location();
                    (int nx, int ny) = Coord(field.Value, Unit, 0, 0);
                    Modify(() => { fill.SetState_X1Location(nx); fill.SetState_Y1Location(ny); });
                    reverts.Push(() => Modify(() => { fill.SetState_X1Location(ox); fill.SetState_Y1Location(oy); }));
                }
                else if (field.Name == "corner2")
                {
                    int ox = fill.GetState_X2Location(), oy = fill.GetState_Y2Location();
                    (int nx, int ny) = Coord(field.Value, Unit, 0, 0);
                    Modify(() => { fill.SetState_X2Location(nx); fill.SetState_Y2Location(ny); });
                    reverts.Push(() => Modify(() => { fill.SetState_X2Location(ox); fill.SetState_Y2Location(oy); }));
                }
                else if (field.Name == "rotation")
                {
                    double orot = fill.GetState_Rotation();
                    double nrot = field.Value.GetDouble();
                    Modify(() => fill.SetState_Rotation(nrot));
                    reverts.Push(() => Modify(() => fill.SetState_Rotation(orot)));
                }

                break;

            case IPCB_Region reg:
                if (field.Name == "points")
                {
                    List<(long X, long Y)> oldPts = CurrentPoints(entry);
                    IPCB_Contour contour = backing.Server.PCBContourFactory();
                    foreach (JsonElement pt in field.Value.EnumerateArray())
                    {
                        (int rx, int ry) = Coord(pt, Unit, 0, 0);
                        contour.AddPoint(rx, ry);
                    }

                    Modify(() => reg.SetOutlineContour(contour));
                    reverts.Push(() => Modify(() =>
                    {
                        IPCB_Contour restore = backing.Server.PCBContourFactory();
                        foreach (var (ox, oy) in oldPts)
                        {
                            restore.AddPoint((int)ox, (int)oy);
                        }

                        reg.SetOutlineContour(restore);
                    }));
                }
                else if (field.Name == "region_kind")
                {
                    TRegionKind ok = reg.GetState_Kind();
                    PcbLibObjects.TryParseRegionKind(field.Value.GetString(), out TRegionKind nk);
                    Modify(() => reg.SetState_Kind(nk));
                    reverts.Push(() => Modify(() => reg.SetState_Kind(ok)));
                }
                else if (field.Name == "is_keepout")
                {
                    bool oko = reg.GetState_IsKeepout();
                    bool nko = field.Value.GetBoolean();
                    Modify(() => reg.SetState_IsKeepout(nko));
                    reverts.Push(() => Modify(() => reg.SetState_IsKeepout(oko)));
                }

                break;
        }
    }

    // -----------------------------------------------------------------------
    // delete_objects
    // -----------------------------------------------------------------------

    public EditResult Delete(List<string> ids, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, Entry> index = Index();
        var targets = new List<Entry>();
        for (int i = 0; i < ids.Count; i++)
        {
            string where = "ids[" + i + "] (" + ids[i] + ")";
            if (!index.TryGetValue(ids[i], out Entry? entry))
            {
                problems.Add(where + ": the footprint library has no object with this id.");
                continue;
            }

            targets.Add(entry);
        }

        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        var result = new EditResult();
        result.Deleted.AddRange(targets.Select(ReadEntry));
        if (dryRun)
        {
            return result;
        }

        Grouped("delete_objects", reverts =>
        {
            foreach (Entry target in targets.OrderBy(t => t.Kind == "footprint" ? 1 : 0))
            {
                if (target.Footprint is IPCB_LibComponent fp)
                {
                    library.DeRegisterComponent(fp);
                    reverts.Push(() => library.RegisterComponent(fp));
                }
                else if (target.Primitive != null && target.OwnerFootprint != null)
                {
                    target.OwnerFootprint.RemovePCBObject(target.Primitive);
                    reverts.Push(() => target.OwnerFootprint.AddPCBObject(target.Primitive));
                }
            }
        });
        Finish();
        return result;
    }

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    private Dictionary<string, Entry> Index()
    {
        var map = new Dictionary<string, Entry>(StringComparer.Ordinal);
        int count = library.ComponentCount();
        for (int i = 0; i < count; i++)
        {
            IPCB_LibComponent fp = library.GetComponent(i);
            if (fp == null)
            {
                continue;
            }

            string fpId = PcbLibObjects.FootprintId(fp);
            map[fpId] = new Entry(fpId, "footprint", string.Empty, fp, null, null);
            PcbLibObjects.WalkFootprint(fp, child =>
            {
                if (PcbLibObjects.PrimitiveKind(child) is string kind)
                {
                    string cid = BoardObjects.IdOf(child);
                    if (cid.Length > 0)
                    {
                        map[cid] = new Entry(cid, kind, fpId, null, child, fp);
                    }
                }
            });
        }

        return map;
    }

    private FoundObject ReadEntry(Entry entry) => entry.Footprint != null
        ? PcbLibObjects.ReadFootprint(entry.Footprint, entry.Id, Writer)
        : PcbLibObjects.ReadChild(backing, entry.Primitive!, entry.Kind, backing.LayerToken(entry.Primitive!.GetState_V7Layer()), entry.Parent, Writer);

    private static IPCB_LibComponent? FindEmptyDefaultPlaceholder(IPCB_Library lib)
    {
        if (lib.ComponentCount() != 1)
        {
            return null;
        }

        IPCB_LibComponent only = lib.GetComponent(0);
        if (only == null || !string.Equals(only.GetState_Pattern(), "PCBCOMPONENT_1", StringComparison.OrdinalIgnoreCase))
        {
            return null;
        }

        bool hasPrimitives = false;
        PcbLibObjects.WalkFootprint(only, _ => hasPrimitives = true);
        return hasPrimitives ? null : only;
    }

    private static (IPCB_LibComponent Footprint, string Id) ResolveFootprint(
        string parentRef,
        Dictionary<string, Entry> index,
        Dictionary<string, (IPCB_LibComponent Footprint, string Id)> createdRefs,
        string where)
    {
        if (parentRef.StartsWith("@", StringComparison.Ordinal))
        {
            string key = parentRef.Substring(1);
            if (createdRefs.TryGetValue(key, out var created))
            {
                return created;
            }

            throw new OperationException(409, "changes_refused", where + ": parent " + parentRef + " was not created.");
        }

        if (index.TryGetValue(parentRef, out Entry? entry) && entry.Footprint != null)
        {
            return (entry.Footprint, entry.Id);
        }

        throw new OperationException(409, "changes_refused", where + ": footprint " + parentRef + " is gone.");
    }

    private void Grouped(string tool, Action<Stack<Action>> edit)
    {
        var reverts = new Stack<Action>();
        backing.Grouped(() =>
        {
            try
            {
                edit(reverts);
            }
            catch (OperationException failure)
            {
                throw SchEdit.Reverted(failure, SchEdit.Revert(reverts, tool));
            }
            catch (Exception exception)
            {
                throw SchEdit.Reverted(new OperationException(500, "edit_failed", "Altium refused the edit: " + exception.Message), SchEdit.Revert(reverts, tool));
            }
        });
    }

    private void Finish()
    {
        backing.Board.ViewManager_FullUpdate();
        client.GetDocumentByPath(Path)?.SetModified(true);
    }

    private static IPCB_Primitive MakePrimitive(IPCB_ServerInterface pcb, TObjectId id) =>
        pcb.PCBObjectFactory(id, TDimensionKind.eNoDimension, TObjectCreationMode.eCreate_Default) ??
        throw new OperationException(500, "create_failed", "Altium did not create a " + id + ".");

    private void ApplyBody3DUpdate(Entry entry, IPCB_ComponentBody body, JsonElement set, Stack<Action> reverts)
    {
        body.BeginModify();
        try
        {
            if (ObjectEdits.Text(set, "layer") is string layerStr)
            {
                TV7_Layer oldLayer = body.GetState_V7Layer();
                TV7_Layer newLayer = backing.LayerFromToken(backing.ResolveLayer(layerStr)!);
                body.SetState_V7Layer(newLayer);
                reverts.Push(() => { body.BeginModify(); try { body.SetState_V7Layer(oldLayer); } finally { body.EndModify(); } });
            }

            T3DModelType modelType = body.GetState_ModelType();
            bool extrudedNeedsRebuild = false;
            bool appliedModelTransform = false;

            if (ObjectEdits.Text(set, "step_file") is string stepPath && stepPath.Length > 0)
            {
                string fullStep = ReadOperations.TryNormalizeAbsolutePath(stepPath, out string normalizedStep) ? normalizedStep : stepPath;
                T3DModelType oldType = modelType;
                IPCB_Model? oldModel = body.GetModel();
                (int oldCx, int oldCy) = PcbLibObjects.BodyCenter(body);
                List<(long X, long Y)> oldPts = CurrentPoints(entry);
                int oldSh = body.GetStandoffHeight();
                int oldOh = body.GetOverallHeight();
                double oldRx = 0, oldRy = 0, oldRz = 0;
                int oldDz = oldSh;
                if (oldType == T3DModelType.e3DModelType_Generic && oldModel != null)
                {
                    oldModel.GetState(out oldRx, out oldRy, out oldRz, out oldDz);
                }

                IPCB_Model newModel = body.ModelFactory_FromFilename(fullStep, false) ??
                    throw new OperationException(500, "step_import_failed", "Altium did not load STEP model " + fullStep + ".");
                newModel.SetEmbed(true);
                double newRx = ObjectEdits.Number(set, "rotation_x") ?? oldRx;
                double newRy = ObjectEdits.Number(set, "rotation_y") ?? oldRy;
                double newRz = ObjectEdits.Number(set, "rotation_z") ?? oldRz;
                int newDz = ObjectEdits.Number(set, "standoff_height") is double shVal ? Lengths.ToCoord(shVal, Unit) : oldDz;
                newModel.SetState(newRx, newRy, newRz, newDz);
                body.SetModel(newModel);
                body.SetState_FromModel();
                (int afterCx, int afterCy) = PcbLibObjects.BodyCenter(body);
                if (oldCx != afterCx || oldCy != afterCy)
                {
                    body.MoveByXY(oldCx - afterCx, oldCy - afterCy);
                }

                modelType = T3DModelType.e3DModelType_Generic;
                appliedModelTransform = true;
                reverts.Push(() =>
                {
                    body.BeginModify();
                    try
                    {
                        if (oldType == T3DModelType.e3DModelType_Generic && oldModel != null)
                        {
                            oldModel.SetState(oldRx, oldRy, oldRz, oldDz);
                            body.SetModel(oldModel);
                            body.SetState_FromModel();
                            (int revCx, int revCy) = PcbLibObjects.BodyCenter(body);
                            if (oldCx != revCx || oldCy != revCy)
                            {
                                body.MoveByXY(oldCx - revCx, oldCy - revCy);
                            }
                        }
                        else
                        {
                            IPCB_Contour restore = backing.Server.PCBContourFactory();
                            foreach (var (ox, oy) in oldPts)
                            {
                                restore.AddPoint((int)ox, (int)oy);
                            }

                            body.SetOutlineContour(restore);
                            if (oldModel != null)
                            {
                                body.SetModel(oldModel);
                            }

                            body.SetStandoffHeight(oldSh);
                            body.SetOverallHeight(oldOh);
                            if (oldType == T3DModelType.e3DModelType_Extruded)
                            {
                                body.RecreateModel();
                            }
                        }
                    }
                    finally
                    {
                        body.EndModify();
                    }
                });
            }

            if (set.TryGetProperty("points", out JsonElement ptsEl))
            {
                List<(long X, long Y)> oldPts = CurrentPoints(entry);
                IPCB_Contour contour = backing.Server.PCBContourFactory();
                foreach (JsonElement pt in ptsEl.EnumerateArray())
                {
                    (int bx, int by) = Coord(pt, Unit, 0, 0);
                    contour.AddPoint(bx, by);
                }

                body.SetOutlineContour(contour);
                extrudedNeedsRebuild = modelType == T3DModelType.e3DModelType_Extruded;
                reverts.Push(() =>
                {
                    body.BeginModify();
                    try
                    {
                        IPCB_Contour restore = backing.Server.PCBContourFactory();
                        foreach (var (ox, oy) in oldPts)
                        {
                            restore.AddPoint((int)ox, (int)oy);
                        }

                        body.SetOutlineContour(restore);
                        if (modelType == T3DModelType.e3DModelType_Extruded)
                        {
                            body.RecreateModel();
                        }
                    }
                    finally
                    {
                        body.EndModify();
                    }
                });
            }

            bool isGenericModel = modelType == T3DModelType.e3DModelType_Generic && body.GetModel() is IPCB_Model;
            if (!appliedModelTransform && isGenericModel && (set.TryGetProperty("standoff_height", out _) ||
                                   set.TryGetProperty("rotation_x", out _) ||
                                   set.TryGetProperty("rotation_y", out _) ||
                                   set.TryGetProperty("rotation_z", out _)))
            {
                IPCB_Model bodyModel = body.GetModel()!;
                bodyModel.GetState(out double oldRx, out double oldRy, out double oldRz, out int oldDz);
                int oldSh = body.GetStandoffHeight();
                double newRx = ObjectEdits.Number(set, "rotation_x") ?? oldRx;
                double newRy = ObjectEdits.Number(set, "rotation_y") ?? oldRy;
                double newRz = ObjectEdits.Number(set, "rotation_z") ?? oldRz;
                int newDz = ObjectEdits.Number(set, "standoff_height") is double shVal ? Lengths.ToCoord(shVal, Unit) : oldDz;
                bodyModel.SetState(newRx, newRy, newRz, newDz);
                body.SetState_FromModel();
                reverts.Push(() =>
                {
                    body.BeginModify();
                    try
                    {
                        bodyModel.SetState(oldRx, oldRy, oldRz, oldDz);
                        body.SetState_FromModel();
                        body.SetStandoffHeight(oldSh);
                    }
                    finally
                    {
                        body.EndModify();
                    }
                });
            }
            else if (!appliedModelTransform && ObjectEdits.Number(set, "standoff_height") is double sh)
            {
                int oldSh = body.GetStandoffHeight();
                body.SetStandoffHeight(Lengths.ToCoord(sh, Unit));
                reverts.Push(() => { body.BeginModify(); try { body.SetStandoffHeight(oldSh); } finally { body.EndModify(); } });
            }

            if (ObjectEdits.Number(set, "overall_height") is double oh)
            {
                int oldOh = body.GetOverallHeight();
                body.SetOverallHeight(Lengths.ToCoord(oh, Unit));
                reverts.Push(() => { body.BeginModify(); try { body.SetOverallHeight(oldOh); } finally { body.EndModify(); } });
            }

            if (ObjectEdits.Text(set, "identifier") is string ni)
            {
                string oi = body.GetState_Identifier() ?? string.Empty;
                body.SetState_Identifier(ni);
                reverts.Push(() => { body.BeginModify(); try { body.SetState_Identifier(oi); } finally { body.EndModify(); } });
            }

            if (ObjectEdits.Text(set, "color") is string hex && AltiumNames.TryAltiumColorFromHex(hex, out uint newColor))
            {
                uint oldColor = body.GetBodyColor3D();
                bool oldOverride = body.GetOverrideColor();
                body.SetBodyColor3D(newColor);
                if (modelType == T3DModelType.e3DModelType_Generic)
                {
                    body.SetOverrideColor(true);
                }
                else if (modelType == T3DModelType.e3DModelType_Extruded)
                {
                    extrudedNeedsRebuild = true;
                }

                reverts.Push(() =>
                {
                    body.BeginModify();
                    try
                    {
                        body.SetBodyColor3D(oldColor);
                        if (modelType == T3DModelType.e3DModelType_Generic)
                        {
                            body.SetOverrideColor(oldOverride);
                        }
                        else if (modelType == T3DModelType.e3DModelType_Extruded)
                        {
                            body.RecreateModel();
                        }
                    }
                    finally
                    {
                        body.EndModify();
                    }
                });
            }

            if (extrudedNeedsRebuild)
            {
                body.RecreateModel();
            }

            if (set.TryGetProperty("location", out JsonElement locEl))
            {
                (int curCx, int curCy) = PcbLibObjects.BodyCenter(body);
                (int targetX, int targetY) = Coord(locEl, Unit, 0, 0);
                int dx = targetX - curCx;
                int dy = targetY - curCy;
                if (dx != 0 || dy != 0)
                {
                    body.MoveByXY(dx, dy);
                    reverts.Push(() => { body.BeginModify(); try { body.MoveByXY(-dx, -dy); } finally { body.EndModify(); } });
                }
            }
        }
        finally
        {
            body.EndModify();
        }
    }

    private static (int X, int Y) Coord(JsonElement pt, LengthUnit unit, long originX, long originY) =>
        (checked((int)(Lengths.ToCoord(pt.GetProperty("x").GetDouble(), unit) + originX)),
         checked((int)(Lengths.ToCoord(pt.GetProperty("y").GetDouble(), unit) + originY)));

    private static bool TryCoord(JsonElement pt, LengthUnit unit, long originX, long originY, string where, List<string> problems, out (int X, int Y) result)
    {
        result = (0, 0);
        if (pt.ValueKind != JsonValueKind.Object ||
            !pt.TryGetProperty("x", out JsonElement xEl) || xEl.ValueKind != JsonValueKind.Number ||
            !pt.TryGetProperty("y", out JsonElement yEl) || yEl.ValueKind != JsonValueKind.Number)
        {
            problems.Add(where + " must be a point {x, y} with numeric x and y.");
            return false;
        }

        double xv = xEl.GetDouble(), yv = yEl.GetDouble();
        if (!double.IsFinite(xv) || !double.IsFinite(yv))
        {
            problems.Add(where + " must have finite x and y coordinates.");
            return false;
        }

        try
        {
            result = (checked((int)(Lengths.ToCoord(xv, unit) + originX)),
                      checked((int)(Lengths.ToCoord(yv, unit) + originY)));
            return true;
        }
        catch (OverflowException exception)
        {
            problems.Add(where + ": " + exception.Message);
            return false;
        }
    }

    private static void CheckLayer(LiveBoard live, JsonElement item, string where, bool allowMultiLayer, List<string> problems)
    {
        if (ObjectEdits.Text(item, "layer") is not string layerName)
        {
            return;
        }

        string? token = live.ResolveLayer(layerName);
        if (token == null)
        {
            problems.Add(where + ": unknown layer " + SchEdit.Quote(layerName) + ".");
        }
        else if (!allowMultiLayer && token == "MULTILAYER")
        {
            problems.Add(where + ": this primitive cannot be placed on MULTILAYER.");
        }
    }

    private static void CheckPoint(JsonElement item, string name, string where, LengthUnit unit, List<string> problems)
    {
        if (!item.TryGetProperty(name, out JsonElement pt))
        {
            return;
        }

        try
        {
            _ = Lengths.ToCoord(pt.GetProperty("x").GetDouble(), unit);
            _ = Lengths.ToCoord(pt.GetProperty("y").GetDouble(), unit);
        }
        catch (OverflowException exception)
        {
            problems.Add(where + "." + name + ": " + exception.Message);
        }
    }

    private static void CheckPoints(JsonElement item, string where, LengthUnit unit, int minCount, List<string> problems)
    {
        if (!item.TryGetProperty("points", out JsonElement pts))
        {
            return;
        }

        int count = 0;
        foreach (JsonElement pt in pts.EnumerateArray())
        {
            try
            {
                _ = Lengths.ToCoord(pt.GetProperty("x").GetDouble(), unit);
                _ = Lengths.ToCoord(pt.GetProperty("y").GetDouble(), unit);
            }
            catch (OverflowException exception)
            {
                problems.Add(where + ".points[" + count + "]: " + exception.Message);
            }

            count++;
        }

        if (count < minCount)
        {
            problems.Add(where + ": points needs at least " + minCount + " vertices.");
        }
    }

    private static void CheckPositiveLength(JsonElement item, string name, string where, LengthUnit unit, List<string> problems)
    {
        if (!item.TryGetProperty(name, out JsonElement val))
        {
            return;
        }

        try
        {
            if (Lengths.ToCoord(val.GetDouble(), unit) <= 0)
            {
                problems.Add(where + "." + name + " must be positive.");
            }
        }
        catch (OverflowException exception)
        {
            problems.Add(where + "." + name + ": " + exception.Message);
        }
    }

    private static void CheckNonNegativeLength(JsonElement item, string name, string where, LengthUnit unit, List<string> problems)
    {
        if (!item.TryGetProperty(name, out JsonElement val))
        {
            return;
        }

        try
        {
            if (Lengths.ToCoord(val.GetDouble(), unit) < 0)
            {
                problems.Add(where + "." + name + " must be non-negative.");
            }
        }
        catch (OverflowException exception)
        {
            problems.Add(where + "." + name + ": " + exception.Message);
        }
    }

    private string PointToken(long x, long y) =>
        Lengths.FromCoord(x, Unit).ToString("G17", CultureInfo.InvariantCulture) + "," +
        Lengths.FromCoord(y, Unit).ToString("G17", CultureInfo.InvariantCulture);

    private string LengthToken(long coord) => Lengths.FromCoord(coord, Unit).ToString("G17", CultureInfo.InvariantCulture);

    private string JsonToken(JsonElement el) => el.ValueKind switch
    {
        JsonValueKind.True => "true",
        JsonValueKind.False => "false",
        JsonValueKind.String => el.GetString() ?? string.Empty,
        JsonValueKind.Number => el.GetDouble().ToString("G17", CultureInfo.InvariantCulture),
        JsonValueKind.Object when el.TryGetProperty("x", out JsonElement x) && el.TryGetProperty("y", out JsonElement y) =>
            Lengths.FromCoord(Lengths.ToCoord(x.GetDouble(), Unit), Unit).ToString("G17", CultureInfo.InvariantCulture) + "," +
            Lengths.FromCoord(Lengths.ToCoord(y.GetDouble(), Unit), Unit).ToString("G17", CultureInfo.InvariantCulture),
        _ => string.Empty,
    };
}
