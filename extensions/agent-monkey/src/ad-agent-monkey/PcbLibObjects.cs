#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using AgentMonkey.Core.DesignObjects;
using Basic;
using RT_PCB;

namespace AgentMonkey.Altium;

/// <summary>
/// Reads PCB footprint libraries (.PcbLib): footprints (IPCB_LibComponent) and
/// their pads, tracks, arcs, text, fills, regions (with keepout), and 3D bodies.
/// Also provides canonical PCB enum parsers reused by PcbLibEdit and BoardEdit.
/// </summary>
internal static class PcbLibObjects
{
    internal static string FootprintId(IPCB_LibComponent fp)
    {
        string id = BoardObjects.IdOf(fp);
        return id.Length > 0 ? id : "fp:" + (fp.GetState_Pattern() ?? string.Empty);
    }

    internal static CoordBox Extent(IPCB_Library library, ObjectWriter writer, ReadWarnings warnings)
    {
        CoordBox? union = null;
        int count = library.ComponentCount();
        for (int i = 0; i < count; i++)
        {
            IPCB_LibComponent? fp = warnings.Try<IPCB_LibComponent?>(() => library.GetComponent(i), null, "footprint " + i);
            if (fp == null)
            {
                continue;
            }

            TCoordRect? rect = warnings.Try<TCoordRect?>(() => fp.BoundingRectangle(), null, "footprint bounds");
            if (rect is TCoordRect r)
            {
                CoordBox box = writer.Relative(r.Left, r.Bottom, r.Right, r.Top);
                union = union is CoordBox sofar ? sofar.Union(box) : box;
            }
        }

        return union ?? default;
    }

    internal static void Visit(IPCB_Library library, LiveBoard backing, ObjectWriter writer, ReadWarnings warnings, Action<FoundObject> visit)
    {
        int count = library.ComponentCount();
        for (int i = 0; i < count; i++)
        {
            IPCB_LibComponent? fp = warnings.Try<IPCB_LibComponent?>(() => library.GetComponent(i), null, "footprint " + i);
            if (fp == null)
            {
                continue;
            }

            string fpId = FootprintId(fp);
            FoundObject? foundFp = warnings.Try<FoundObject?>(() => ReadFootprint(fp, fpId, writer), null, "footprint");
            if (foundFp == null)
            {
                continue;
            }

            visit(foundFp);
            WalkFootprint(fp, child =>
            {
                string? childKind = PrimitiveKind(child);
                if (childKind == null)
                {
                    return;
                }

                string layer = warnings.Try(() => backing.LayerToken(child.GetState_V7Layer()), string.Empty, childKind + " layer");
                FoundObject? foundChild = warnings.Try<FoundObject?>(() => ReadChild(backing, child, childKind, layer, fpId, writer), null, childKind);
                if (foundChild != null)
                {
                    visit(foundChild);
                }
            });
        }
    }

    internal static void WalkFootprint(IPCB_LibComponent fp, Action<IPCB_Primitive> visit)
    {
        IPCB_GroupIterator iterator = fp.GroupIterator_Create();
        if (iterator == null)
        {
            return;
        }

        try
        {
            iterator.SetState_FilterAll();
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive child = iterator.FirstPCBObject(); child != null; child = iterator.NextPCBObject())
            {
                visit(child);
            }
        }
        finally
        {
            fp.GroupIterator_Destroy(ref iterator);
        }
    }

    internal static string? PrimitiveKind(IPCB_Primitive primitive) => primitive.GetState_ObjectID() switch
    {
        TObjectId.ePadObject => "pad",
        TObjectId.eTrackObject => "track",
        TObjectId.eArcObject => "arc",
        TObjectId.eTextObject => "text",
        TObjectId.eFillObject => "fill",
        TObjectId.eRegionObject => "region",
        TObjectId.eComponentBodyObject => "body_3d",
        _ => null,
    };

    internal static FoundObject ReadFootprint(IPCB_LibComponent fp, string id, ObjectWriter writer)
    {
        TCoordRect rect = fp.BoundingRectangle();
        CoordBox bounds = writer.Relative(rect.Left, rect.Bottom, rect.Right, rect.Top);
        string name = fp.GetState_Pattern() ?? string.Empty;
        string description = fp.GetState_Description() ?? string.Empty;
        int height = fp.GetState_Height();
        Dictionary<string, string> parameters = AltiumSdkCompat.ReadFootprintParameters(fp);
        return new FoundObject(
            new ObjectRow(id, "footprint") { Bounds = bounds, Texts = new[] { name, description } },
            w =>
            {
                w.Json.WriteString("name", name);
                w.Json.WriteString("description", description);
                w.Length("height", height);
                if (parameters.Count > 0)
                {
                    w.Json.WriteStartObject("parameters");
                    foreach (KeyValuePair<string, string> kv in parameters.OrderBy(p => p.Key, StringComparer.OrdinalIgnoreCase))
                    {
                        w.Json.WriteString(kv.Key, kv.Value);
                    }

                    w.Json.WriteEndObject();
                }
            });
    }

    internal static FoundObject ReadChild(LiveBoard backing, IPCB_Primitive primitive, string kind, string layer, string parentId, ObjectWriter writer)
    {
        if (primitive is IPCB_Pad pad)
        {
            return ReadPad(backing, pad, layer, parentId, writer);
        }

        if (primitive is IPCB_ComponentBody body)
        {
            return ReadBody3D(body, layer, parentId, writer);
        }

        FoundObject boardRead = BoardObjects.Read(backing, primitive, kind, layer, null, writer);
        var row = new ObjectRow(boardRead.Row.Id, kind)
        {
            Parent = parentId,
            Layer = boardRead.Row.Layer,
            Net = boardRead.Row.Net,
            Union = boardRead.Row.Union,
            Bounds = boardRead.Row.Bounds,
            Texts = boardRead.Row.Texts,
        };
        return new FoundObject(row, boardRead.Write);
    }

    internal static FoundObject ReadPad(LiveBoard backing, IPCB_Pad pad, string layer, string parentId, ObjectWriter writer)
    {
        TCoordRect rect = pad.BoundingRectangle();
        CoordBox bounds = writer.Relative(rect.Left, rect.Bottom, rect.Right, rect.Top);
        int x = pad.GetState_XLocation(), y = pad.GetState_YLocation();
        int width = pad.GetState_TopXSize(), height = pad.GetState_TopYSize();
        string designator = pad.GetState_Name() ?? string.Empty;
        double rotation = pad.GetState_Rotation();
        string shape = AltiumNames.CanonicalPadShape(pad.GetState_TopShape().ToString());
        bool isMulti = (long)pad.GetState_V7Layer().ID == backing.MultiLayerId;
        int hole = isMulti ? pad.GetState_HoleSize() : 0;
        bool plated = pad.GetState_Plated();
        int cornerRadius = pad is IPCB_Pad2 pad2 ? pad2.GetState_CornerRadiusOnLayer(CornerRadiusLayer(backing, pad)) : 0;
        int solderMaskExp = pad.GetState_SolderMaskExpansion();
        int pasteMaskExp = pad.GetState_PasteMaskExpansion();
        bool tentTop = pad.GetState_IsTenting_Top();
        bool tentBot = pad.GetState_IsTenting_Bottom();
        bool isKeepout = pad.GetState_IsKeepout();
        string uniqueId = pad.GetState_UniqueId() ?? string.Empty;
        string id = BoardObjects.IdOf(pad);
        return new FoundObject(
            new ObjectRow(id, "pad") { Parent = parentId, Layer = layer, Bounds = bounds, Texts = new[] { designator } },
            w =>
            {
                w.Json.WriteString("layer", layer);
                w.Point("location", x, y);
                w.Json.WriteString("designator", designator);
                w.Json.WriteNumber("rotation", rotation);
                w.Length("width", width);
                w.Length("height", height);
                w.Json.WriteString("shape", shape);
                w.Length("hole", hole);
                w.Json.WriteBoolean("plated", plated);
                if (cornerRadius > 0)
                {
                    w.Length("corner_radius", cornerRadius);
                }

                w.Length("solder_mask_expansion", solderMaskExp);
                w.Length("paste_mask_expansion", pasteMaskExp);
                w.Json.WriteBoolean("tenting_top", tentTop);
                w.Json.WriteBoolean("tenting_bottom", tentBot);
                w.Json.WriteBoolean("is_keepout", isKeepout);
                w.Json.WriteString("unique_id", uniqueId);
            });
    }

    internal static FoundObject ReadBody3D(IPCB_ComponentBody body, string layer, string parentId, ObjectWriter writer)
    {
        TCoordRect rect = body.BoundingRectangle();
        CoordBox bounds = writer.Relative(rect.Left, rect.Bottom, rect.Right, rect.Top);
        (int centerX, int centerY) = BodyCenter(body);
        string id = BoardObjects.IdOf(body);
        string identifier = body.GetState_Identifier() ?? string.Empty;
        int standoff = body.GetStandoffHeight();
        int overall = body.GetOverallHeight();
        string colorHex = AltiumNames.ColorHexFromAltium(body.GetBodyColor3D());
        var points = new List<(long X, long Y)>();
        IPCB_Contour? contour = body.GetMainContour();
        int ptCount = contour?.GetState_Count() ?? 0;
        for (int i = 0; i < ptCount; i++)
        {
            points.Add((contour!.GetState_PointX(i), contour.GetState_PointY(i)));
        }

        string stepFile = BodyStepName(body);
        double rotX = 0, rotY = 0, rotZ = 0;
        if (body.GetModel() is IPCB_Model model)
        {
            model.GetState(out rotX, out rotY, out rotZ, out _);
        }

        return new FoundObject(
            new ObjectRow(id, "body_3d") { Parent = parentId, Layer = layer, Bounds = bounds, Texts = new[] { identifier, stepFile } },
            w =>
            {
                w.Json.WriteString("layer", layer);
                w.Point("location", centerX, centerY);
                if (points.Count > 0)
                {
                    w.Points("points", points);
                }

                w.Length("standoff_height", standoff);
                w.Length("overall_height", overall);
                if (identifier.Length > 0)
                {
                    w.Json.WriteString("identifier", identifier);
                }

                if (stepFile.Length > 0)
                {
                    w.Json.WriteString("step_file", stepFile);
                }

                w.Json.WriteNumber("rotation_x", rotX);
                w.Json.WriteNumber("rotation_y", rotY);
                w.Json.WriteNumber("rotation_z", rotZ);
                w.Json.WriteString("color", colorHex);
            });
    }

    // -----------------------------------------------------------------------
    // Canonical string -> Altium PCB enum parsers
    // -----------------------------------------------------------------------

    internal static (int X, int Y) BodyCenter(IPCB_ComponentBody body)
    {
        TCoordRect rect = body.BoundingRectangle();
        return ((int)(((long)rect.Left + rect.Right) / 2), (int)(((long)rect.Bottom + rect.Top) / 2));
    }

    internal static string BodyStepName(IPCB_ComponentBody body) =>
        body.GetModel() is IPCB_Model m ? (m.GetFileName() ?? m.GetName() ?? string.Empty) : string.Empty;

    internal static TV7_Layer CornerRadiusLayer(LiveBoard live, IPCB_Pad pad)
    {
        TV7_Layer layer = pad.GetState_V7Layer();
        return (long)layer.ID == live.MultiLayerId ? live.LayerFromToken("TOP") : layer;
    }

    internal static bool TryParsePadShape(string? raw, out TShape shape)
    {
        shape = TShape.eRectangular;
        if (string.IsNullOrWhiteSpace(raw))
        {
            return false;
        }

        switch (AltiumNames.CanonicalPadShape(raw))
        {
            case "CIRCLE": shape = TShape.eRounded; return true;
            case "RECTANGLE": shape = TShape.eRectangular; return true;
            case "OCTAGONAL": shape = TShape.eOctagonal; return true;
            case "ROUNDED_RECTANGLE": shape = TShape.eRoundedRectangular; return true;
            case "CUSTOM": shape = TShape.eCustomShape; return true;
            default: return false;
        }
    }

    internal static bool TryParseRegionKind(string? raw, out TRegionKind kind)
    {
        kind = TRegionKind.eRegionKind_Copper;
        if (string.IsNullOrWhiteSpace(raw))
        {
            return false;
        }

        switch (AltiumNames.CanonicalRegionKind(raw))
        {
            case "COPPER": kind = TRegionKind.eRegionKind_Copper; return true;
            case "BOARD_CUTOUT": kind = TRegionKind.eRegionKind_BoardCutout; return true;
            case "POLYGON_CUTOUT": kind = TRegionKind.eRegionKind_Cutout; return true;
            case "DASHED_OUTLINE": kind = TRegionKind.eRegionKind_NamedRegion; return true;
            case "CAVITY_DEFINITION": kind = TRegionKind.eRegionKind_Cavity; return true;
            default: return false;
        }
    }
}
