#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using AgentMonkey.Core.DesignObjects;
using Basic;
using RT_PCB;

namespace AgentMonkey.Altium;

/// <summary>
/// The objects of a board for query_objects: its layers, then its unions, then
/// its objects in board order, each component followed by its own. Board
/// objects are identified by the GUID Altium gives every object
/// (docs/pcb-drawing.md, "Identity").
/// </summary>
internal static class BoardObjects
{
    /// <summary>The layers that are neither copper nor mechanical, by token.</summary>
    private static readonly string[] OtherLayers =
    {
        "TOPOVERLAY", "BOTTOMOVERLAY", "TOPPASTE", "BOTTOMPASTE", "TOPSOLDER", "BOTTOMSOLDER", "DRILLGUIDE", "KEEPOUT", "DRILLDRAWING", "MULTILAYER",
    };

    /// <summary>Disabled mechanical layers listed: Altium's classic 32, plus any holding objects. Every board has all 1024.</summary>
    private const int ListedDisabledMechanical = 32;

    private sealed class UnionTally
    {
        internal int Members;
        internal CoordBox? Bounds;
    }

    internal static CoordBox Extent(LiveBoard live, ObjectWriter writer, ReadWarnings warnings)
    {
        TCoordRect? outline = warnings.Try<TCoordRect?>(() => live.Board.GetState_BoardOutline()?.BoundingRectangle(), null, "board outline");
        return outline is TCoordRect rect ? writer.Relative(rect.Left, rect.Bottom, rect.Right, rect.Top) : default;
    }

    /// <summary>The id of a board object: its GUID, as Altium's own comparison reads it, or its unique id.</summary>
    internal static string IdOf(IPCB_Primitive primitive)
    {
        Guid guid = (primitive as IPCB_Primitive2)?.GetGUID() ?? Guid.Empty;
        return guid != Guid.Empty ? guid.ToString("B").ToUpperInvariant() : primitive.GetState_UniqueId() ?? string.Empty;
    }

    internal static void Visit(LiveBoard live, ObjectWriter writer, ReadWarnings warnings, Action<FoundObject> visit)
    {
        var counts = new Dictionary<string, int>(StringComparer.Ordinal);
        var unions = new Dictionary<int, UnionTally>();
        var objects = new List<FoundObject>();
        live.Walk(componentObjects: true, (primitive, owner) =>
        {
            string layer = warnings.Try(() => live.LayerToken(primitive.GetState_V7Layer()), string.Empty, "object layer");
            counts[layer] = counts.TryGetValue(layer, out int count) ? count + 1 : 1;
            string? kind = Kind(primitive);
            if (kind == null)
            {
                return;
            }

            FoundObject? found = warnings.Try<FoundObject?>(() => Read(live, primitive, kind, layer, owner, writer), null, kind);
            if (found == null)
            {
                return;
            }

            objects.Add(found);
            int union = primitive.GetState_UnionIndex();
            if (union > 0)
            {
                UnionTally tally = unions.TryGetValue(union, out UnionTally? known) ? known : unions[union] = new UnionTally();
                tally.Members++;
                if (found.Row.Bounds is CoordBox bounds)
                {
                    tally.Bounds = tally.Bounds is CoordBox sofar ? sofar.Union(bounds) : bounds;
                }
            }
        });

        foreach (FoundObject layer in Layers(live, counts, warnings))
        {
            visit(layer);
        }

        if (warnings.Try<FoundObject?>(() => ReadBoardOutline(live, writer), null, "board_outline") is FoundObject outline)
        {
            visit(outline);
        }

        foreach (FoundObject union in Unions(live, unions, warnings))
        {
            visit(union);
        }

        objects.ForEach(visit);
    }

    internal static string? Kind(IPCB_Primitive primitive) => primitive.GetState_ObjectID() switch
    {
        TObjectId.eTrackObject => "track",
        TObjectId.eArcObject => "arc",
        TObjectId.eTextObject => "text",
        TObjectId.eFillObject => "fill",
        TObjectId.eComponentBodyObject => "body_3d",
        TObjectId.eRegionObject => "region",
        TObjectId.ePolyObject => primitive is IPCB_BoardOutline ? null : "polygon",
        TObjectId.eViaObject => "via",
        TObjectId.ePadObject => "pad",
        TObjectId.eComponentObject => "component",
        _ => null,
    };

    internal static FoundObject Read(LiveBoard live, IPCB_Primitive primitive, string kind, string layer, IPCB_Component? owner, ObjectWriter writer)
    {
        if (primitive is IPCB_ComponentBody body)
        {
            FoundObject baseBody = PcbLibObjects.ReadBody3D(body, layer, owner == null ? string.Empty : IdOf(owner), writer);
            int bodyUnionIdx = body.GetState_UnionIndex();
            string bodyUnion = bodyUnionIdx > 0 ? "union:" + bodyUnionIdx : string.Empty;
            bool bodyLocked = !body.GetState_Moveable();
            var bodyRow = new ObjectRow(baseBody.Row.Id, baseBody.Row.Kind)
            {
                Parent = baseBody.Row.Parent,
                Layer = baseBody.Row.Layer,
                Union = bodyUnion,
                Bounds = baseBody.Row.Bounds,
                Texts = baseBody.Row.Texts,
            };
            return new FoundObject(bodyRow, w =>
            {
                if (bodyUnion.Length > 0) w.Json.WriteString("union", bodyUnion);
                w.Json.WriteBoolean("locked", bodyLocked);
                baseBody.Write(w);
            });
        }

        TCoordRect rect = primitive.BoundingRectangle();
        int unionIndex = primitive.GetState_UnionIndex();
        string union = unionIndex > 0 ? "union:" + unionIndex : string.Empty;
        string net = primitive.GetState_Net()?.GetState_Name() ?? string.Empty;
        bool locked = !primitive.GetState_Moveable();
        var texts = new List<string>();
        Action<ObjectWriter> write = primitive switch
        {
            IPCB_Track track => Track(track),
            IPCB_Arc arc => Arc(arc),
            IPCB_Text text => Text(text, texts),
            IPCB_Fill fill => Fill(fill),
            IPCB_Region region => Region(region),
            IPCB_Polygon polygon => Polygon(polygon, texts),
            IPCB_Via via => Via(live, via),
            IPCB_Pad pad => Pad(live, pad, texts),
            IPCB_Component component => Component(live, component, texts),
            _ => _ => { },
        };
        var row = new ObjectRow(IdOf(primitive), kind)
        {
            Parent = owner == null ? string.Empty : IdOf(owner),
            Layer = layer,
            Net = net,
            Union = union,
            Bounds = writer.Relative(rect.Left, rect.Bottom, rect.Right, rect.Top),
            Texts = texts,
        };
        bool netted = kind is "track" or "arc" or "fill" or "region" or "polygon" or "via" or "pad";
        return new FoundObject(row, w =>
        {
            w.Json.WriteString("layer", layer);
            if (netted)
            {
                w.Json.WriteString("net", net);
            }

            if (union.Length > 0)
            {
                w.Json.WriteString("union", union);
            }

            w.Json.WriteBoolean("locked", locked);
            write(w);
        });
    }

    private static Action<ObjectWriter> Track(IPCB_Track track)
    {
        int x1 = track.GetState_X1(), y1 = track.GetState_Y1(), x2 = track.GetState_X2(), y2 = track.GetState_Y2(), width = track.GetState_Width();
        return w =>
        {
            w.Point("start", x1, y1);
            w.Point("end", x2, y2);
            w.Length("line_width", width);
        };
    }

    private static Action<ObjectWriter> Arc(IPCB_Arc arc)
    {
        int x = arc.GetState_CenterX(), y = arc.GetState_CenterY(), radius = arc.GetState_Radius(), width = arc.GetState_LineWidth();
        double start = arc.GetState_StartAngle(), end = arc.GetState_EndAngle();
        return w =>
        {
            w.Point("center", x, y);
            w.Length("radius", radius);
            w.Json.WriteNumber("start_angle", start);
            w.Json.WriteNumber("end_angle", end);
            w.Length("line_width", width);
        };
    }

    private static Action<ObjectWriter> Text(IPCB_Text text, List<string> texts)
    {
        string value = text.GetState_Text() ?? string.Empty;
        string displayed = text.GetState_ConvertedString() ?? value;
        int x = text.GetState_XLocation(), y = text.GetState_YLocation(), height = text.GetState_Size(), stroke = text.GetState_Width();
        double rotation = text.GetState_Rotation();
        bool mirrored = text.GetState_Mirror();
        bool trueType = text.GetState_UseTTFonts();
        string fontName = trueType ? text.GetState_FontName() ?? string.Empty : string.Empty;
        texts.AddRange(new[] { value, displayed });
        return w =>
        {
            w.Point("location", x, y);
            w.Json.WriteString("text", value);
            w.Json.WriteString("displayed", displayed);
            w.Length("height", height);
            if (!trueType)
            {
                w.Length("stroke_width", stroke);
            }

            w.Json.WriteNumber("rotation", rotation);
            w.Json.WriteBoolean("mirrored", mirrored);
            w.Json.WriteString("font", trueType ? "truetype" : "stroke");
            if (trueType)
            {
                w.Json.WriteString("font_name", fontName);
            }
        };
    }

    private static Action<ObjectWriter> Fill(IPCB_Fill fill)
    {
        int x1 = fill.GetState_X1Location(), y1 = fill.GetState_Y1Location(), x2 = fill.GetState_X2Location(), y2 = fill.GetState_Y2Location();
        double rotation = fill.GetState_Rotation();
        return w =>
        {
            w.Point("corner1", x1, y1);
            w.Point("corner2", x2, y2);
            w.Json.WriteNumber("rotation", rotation);
        };
    }

    private static Action<ObjectWriter> Region(IPCB_Region region)
    {
        List<(long X, long Y)> outline = Contour(region.GetMainContour());
        var holes = new List<List<(long X, long Y)>>();
        int count = region.GetHoleCount();
        for (int index = 0; index < count; index++)
        {
            holes.Add(Contour(region.GetHole(index)));
        }

        string regionKind = AltiumNames.CanonicalRegionKind(region.GetState_Kind().ToString());
        bool isKeepout = region.GetState_IsKeepout();
        return w =>
        {
            w.Points("points", outline);
            w.PointLists("holes", holes);
            w.Json.WriteString("region_kind", regionKind);
            w.Json.WriteBoolean("is_keepout", isKeepout);
        };
    }

    private static List<(long X, long Y)> Contour(IPCB_Contour? contour)
    {
        var points = new List<(long X, long Y)>();
        int count = contour?.GetState_Count() ?? 0;
        for (int index = 0; index < count; index++)
        {
            points.Add((contour!.GetState_PointX(index), contour.GetState_PointY(index)));
        }

        return points;
    }

    private static Action<ObjectWriter> Polygon(IPCB_Polygon polygon, List<string> texts)
    {
        string name = polygon.GetState_Name() ?? string.Empty;
        bool removeDead = polygon.GetState_RemoveDead();
        List<(long X, long Y)> points = ReadPolyPoints(polygon);
        texts.Add(name);
        return w =>
        {
            w.Json.WriteString("name", name);
            w.Points("points", points);
            w.Json.WriteBoolean("remove_dead", removeDead);
        };
    }

    internal static List<(long X, long Y)> ReadPolyPoints(IPCB_Polygon polygon)
    {
        var points = new List<(long X, long Y)>();
        int count = polygon.GetState_PointCount();
        for (int i = 0; i < count; i++)
        {
            TPolySegment seg = polygon.GetState_Segments(i);
            points.Add((seg.vx, seg.vy));
        }

        return points;
    }

    private static FoundObject? ReadBoardOutline(LiveBoard live, ObjectWriter writer)
    {
        IPCB_BoardOutline? outline = live.Board.GetState_BoardOutline();
        if (outline == null)
        {
            return null;
        }

        List<(long X, long Y)> points = ReadPolyPoints(outline);
        TCoordRect rect = outline.BoundingRectangle();
        CoordBox bounds = writer.Relative(rect.Left, rect.Bottom, rect.Right, rect.Top);
        return new FoundObject(
            new ObjectRow("board_outline", "board_outline") { Bounds = bounds, Texts = new[] { "board_outline" } },
            w =>
            {
                w.Points("points", points);
            });
    }

    private static Action<ObjectWriter> Via(LiveBoard live, IPCB_Via via)
    {
        int x = via.GetState_XLocation(), y = via.GetState_YLocation(), size = via.GetState_Size(), hole = via.GetState_HoleSize();
        string from = live.LayerToken(via.GetState_HighLayer()), to = live.LayerToken(via.GetState_LowLayer());
        bool tentTop = via.GetState_IsTenting_Top();
        bool tentBottom = via.GetState_IsTenting_Bottom();
        return w =>
        {
            w.Point("location", x, y);
            w.Length("diameter", size);
            w.Length("hole", hole);
            w.Json.WriteString("from_layer", from);
            w.Json.WriteString("to_layer", to);
            w.Json.WriteBoolean("tenting_top", tentTop);
            w.Json.WriteBoolean("tenting_bottom", tentBottom);
        };
    }

    private static Action<ObjectWriter> Pad(LiveBoard live, IPCB_Pad pad, List<string> texts)
    {
        int x = pad.GetState_XLocation(), y = pad.GetState_YLocation(), width = pad.GetState_TopXSize(), height = pad.GetState_TopYSize();
        string designator = pad.GetState_Name() ?? string.Empty;
        double rotation = pad.GetState_Rotation();
        string shape = AltiumNames.CanonicalPadShape(pad.GetState_TopShape().ToString());
        // A surface-mount pad keeps a hole size in Altium that is never drilled.
        int hole = (long)pad.GetState_V7Layer().ID == live.MultiLayerId ? pad.GetState_HoleSize() : 0;
        bool plated = pad.GetState_Plated();
        int cornerRadius = pad is IPCB_Pad2 pad2 ? pad2.GetState_CornerRadiusOnLayer(PcbLibObjects.CornerRadiusLayer(live, pad)) : 0;
        int solderMaskExp = pad.GetState_SolderMaskExpansion();
        int pasteMaskExp = pad.GetState_PasteMaskExpansion();
        bool tentTop = pad.GetState_IsTenting_Top();
        bool tentBot = pad.GetState_IsTenting_Bottom();
        bool isKeepout = pad.GetState_IsKeepout();
        string uniqueId = pad.GetState_UniqueId() ?? string.Empty;
        texts.Add(designator);
        return w =>
        {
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
        };
    }

    private static Action<ObjectWriter> Component(LiveBoard live, IPCB_Component component, List<string> texts)
    {
        string designator = LiveBoard.Designator(component);
        string comment = component.GetState_Comment()?.GetState_ConvertedString() ?? string.Empty;
        string footprint = component.GetState_Pattern() ?? string.Empty;
        int x = component.GetState_XLocation(), y = component.GetState_YLocation();
        double rotation = component.GetState_Rotation();
        bool bottom = (long)component.GetState_V7Layer().ID == live.BottomLayerId;
        bool primitivesLocked = component.GetState_PrimitiveLock();
        bool designatorVisible = component.GetState_NameOn();
        bool commentVisible = component.GetState_CommentOn();
        string uniqueId = component.GetState_UniqueId() ?? string.Empty;
        string sourceUniqueId = component.GetState_SourceUniqueId() ?? string.Empty;
        string sourceHierarchicalPath = component.GetState_SourceHierarchicalPath() ?? string.Empty;
        string sourceComponentLibrary = component.GetState_SourceComponentLibrary() ?? string.Empty;
        string sourceLibReference = component.GetState_SourceLibReference() ?? string.Empty;
        string sourceFootprintLibrary = component.GetState_SourceFootprintLibrary() ?? string.Empty;
        string description = component.GetState_SourceDescription() ?? string.Empty;
        string vaultGuid = string.Empty;
        string itemGuid = string.Empty;
        string revisionGuid = string.Empty;
        try
        {
            vaultGuid = (component.GetState_VaultGUID() ?? string.Empty).Trim();
            if (!AgentMonkey.Core.A365.A365Helpers.IsNullOrZeroGuid(vaultGuid))
            {
                itemGuid = (component.GetState_ItemGUID() ?? string.Empty).Trim();
                revisionGuid = (component.GetState_ItemRevisionGUID() ?? string.Empty).Trim();
            }
            else
            {
                vaultGuid = string.Empty;
            }
        }
        catch
        {
            // Keep empty when unavailable.
        }

        Dictionary<string, string> parameters = AltiumSdkCompat.ReadComponentParameters(component);
        texts.AddRange(new[] { designator, comment, footprint });
        return w =>
        {
            w.Point("location", x, y);
            w.Json.WriteNumber("rotation", rotation);
            w.Json.WriteString("side", bottom ? "bottom" : "top");
            w.Json.WriteBoolean("primitives_locked", primitivesLocked);
            w.Json.WriteBoolean("designator_visible", designatorVisible);
            w.Json.WriteBoolean("comment_visible", commentVisible);
            w.Json.WriteString("designator", designator);
            w.Json.WriteString("comment", comment);
            w.Json.WriteString("footprint", footprint);
            w.Json.WriteString("unique_id", uniqueId);
            w.Json.WriteString("source_unique_id", sourceUniqueId);
            w.Json.WriteString("source_hierarchical_path", sourceHierarchicalPath);
            w.Json.WriteString("source_component_library", sourceComponentLibrary);
            w.Json.WriteString("source_lib_reference", sourceLibReference);
            w.Json.WriteString("source_footprint_library", sourceFootprintLibrary);
            if (description.Length > 0)
            {
                w.Json.WriteString("description", description);
            }
            if (vaultGuid.Length > 0)
            {
                w.Json.WriteString("vault_guid", vaultGuid);
                if (itemGuid.Length > 0) w.Json.WriteString("item_guid", itemGuid);
                if (revisionGuid.Length > 0) w.Json.WriteString("revision_guid", revisionGuid);
            }

            if (parameters.Count > 0)
            {
                w.Json.WriteStartObject("parameters");
                foreach (KeyValuePair<string, string> kv in parameters.OrderBy(p => p.Key, StringComparer.OrdinalIgnoreCase))
                {
                    w.Json.WriteString(kv.Key, kv.Value);
                }

                w.Json.WriteEndObject();
            }
        };
    }

    /// <summary>The board's layers as objects: its copper stack in order, its mechanical layers, then the other layers.</summary>
    private static IEnumerable<FoundObject> Layers(LiveBoard live, Dictionary<string, int> counts, ReadWarnings warnings)
    {
        int CountOn(string token) => counts.TryGetValue(token, out int count) ? count : 0;
        IPCB_LayerStack_V7 stack = live.Board.GetState_LayerStack_V7();
        int stackIndex = 0;
        for (IPCB_LayerObject_V7? layer = stack.FirstLayer(); layer != null; layer = stack.NextLayer(layer))
        {
            string token = live.LayerToken(layer.V7_LayerID());
            int index = ++stackIndex;
            int copperThickness = warnings.Try(() => layer.GetState_CopperThickness(), 0, token + " copper thickness");
            IPCB_DielectricObject? dielectric = warnings.Try<IPCB_DielectricObject?>(() => layer.Dielectric(), null, token + " dielectric");
            int? dielectricHeight = dielectric == null ? null : warnings.Try<int?>(() => dielectric.GetState_DielectricHeight(), null, token + " dielectric height");
            string dielectricMaterial = dielectric == null ? string.Empty : warnings.Try(() => dielectric.GetState_DielectricMaterial() ?? string.Empty, string.Empty, token + " dielectric material");
            double? dielectricConstant = dielectric == null ? null : warnings.Try<double?>(() => dielectric.GetState_DielectricConstant(), null, token + " dielectric constant");
            yield return Layer(
                token,
                layer.GetState_LayerName() ?? string.Empty,
                "copper",
                true,
                CountOn(token),
                w =>
                {
                    w.Json.WriteNumber("stack_index", index);
                    if (copperThickness > 0)
                    {
                        w.Length("copper_thickness", copperThickness);
                    }

                    if (dielectricHeight is int dh && dh > 0)
                    {
                        w.Length("dielectric_height", dh);
                    }

                    if (dielectricMaterial.Length > 0)
                    {
                        w.Json.WriteString("dielectric_material", dielectricMaterial);
                    }

                    if (dielectricConstant is double dk && dk > 0)
                    {
                        w.Json.WriteNumber("dielectric_constant", dk);
                    }
                },
                dielectricMaterial);
        }

        for (int number = 1; number <= LayerTokens.MechanicalLayerCount; number++)
        {
            TV7_Layer id = live.Utils.MechanicalLayer((uint)number);
            string token = "MECHANICAL" + number;
            if (stack.GetState_LayerObject_V7(id) is not IPCB_MechanicalLayer mechanical)
            {
                continue;
            }

            bool enabled = mechanical.GetState_MechLayerEnabled();
            if (!enabled && number > ListedDisabledMechanical && CountOn(token) == 0)
            {
                continue;
            }

            string rawKind = warnings.Try(() => mechanical.GetState_Kind().ToString(), string.Empty, token + " type");
            string mechanicalKind = AltiumNames.CanonicalMechanicalKind(rawKind);
            string kindWords = mechanicalKind.Length == 0 ? string.Empty : AltiumNames.Words(AltiumNames.EnumText(rawKind));
            string pairToken = warnings.Try(() => AltiumSdkCompat.GetMechanicalPairToken(live, id), string.Empty, token + " pair");
            yield return Layer(
                token,
                mechanical.GetState_LayerName() ?? string.Empty,
                "mechanical",
                enabled,
                CountOn(token),
                w =>
                {
                    w.Json.WriteString("mechanical_kind", mechanicalKind);
                    if (pairToken.Length > 0)
                    {
                        w.Json.WriteString("mechanical_pair", pairToken);
                    }
                },
                mechanicalKind + " " + kindWords + " " + pairToken);
        }

        foreach (string token in OtherLayers)
        {
            TV7_Layer id = live.Utils.FromString(LayerTokens.AltiumName(token));
            if (id.ID == 0)
            {
                warnings.Add("Altium does not know the layer " + token + ".");
                continue;
            }

            string name = warnings.Try<string?>(() => stack.GetState_LayerObject_V7(id)?.GetState_LayerName(), null, token + " name") ?? LayerTokens.AltiumName(token) ?? token;
            yield return Layer(token, name, "other", true, CountOn(token), _ => { }, string.Empty);
        }
    }

    private static FoundObject Layer(string token, string name, string layerKind, bool enabled, int objects, Action<ObjectWriter> more, string extraText) =>
        new FoundObject(
            new ObjectRow(token, "layer") { Layer = token, Texts = new[] { token, name, extraText } },
            w =>
            {
                w.Json.WriteString("layer", token);
                w.Json.WriteString("name", name);
                w.Json.WriteString("layer_kind", layerKind);
                w.Json.WriteBoolean("enabled", enabled);
                w.Json.WriteNumber("object_count", objects);
                more(w);
            });

    /// <summary>The board's unions as objects: name, type, members and the members' extent.</summary>
    private static IEnumerable<FoundObject> Unions(LiveBoard live, Dictionary<int, UnionTally> tallies, ReadWarnings warnings)
    {
        if (!AltiumSdkCompat.TryEnumerateBoardUnions(live.Board, out List<IPCB_Union> unions, warnings))
        {
            warnings.Add("Altium did not expose the board's union manager, so unions are not listed.");
            yield break;
        }

        foreach (IPCB_Union union in unions)
        {
            int unionIndex = union.GetState_UnionIndex();
            string id = "union:" + unionIndex;
            string name = union.GetState_Name() ?? string.Empty;
            string type = AltiumNames.EnumText(warnings.Try(() => union.GetState_Type().ToString(), string.Empty, id + " type"));
            tallies.TryGetValue(unionIndex, out UnionTally? tally);
            yield return new FoundObject(
                new ObjectRow(id, "union") { Union = id, Bounds = tally?.Bounds, Texts = new[] { name } },
                w =>
                {
                    w.Json.WriteString("name", name);
                    w.Json.WriteString("union_type", type);
                    w.Json.WriteNumber("object_count", tally?.Members ?? 0);
                });
        }
    }
}
