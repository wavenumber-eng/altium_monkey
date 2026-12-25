#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using AgentMonkey.Core.DesignObjects;
using Basic;
using RT_SafeInterfaceList;
using RT_Workspace;
using rt_basic;
using Rt_Schematic;
using EdpUtils = Altium.Edp.Classes.Utils;
using TSize = Rt_Schematic.TSize;

namespace AgentMonkey.Altium;

/// <summary>
/// Reads schematic library (.SchLib) symbols and all child primitives (pins, pin parameters,
/// body graphics, parameters, and footprint links), plus shared schematic enum conversions
/// reused by both .SchLib and direct in-sheet .SchDoc component authoring.
/// </summary>
internal static class SchLibObjects
{
    internal static readonly HashSet<string> SymbolChildKinds = new HashSet<string>(StringComparer.Ordinal)
    {
        "pin", "parameter", "rectangle", "rounded_rectangle", "line", "polyline", "polygon", "arc", "ellipse", "text",
    };

    internal static string SymbolId(ISch_Component symbol)
    {
        string uid = symbol.GetState_UniqueId() ?? string.Empty;
        return uid.Length > 0 ? uid : "sym:" + (symbol.GetState_LibReference() ?? string.Empty);
    }

    internal static string ImplementationId(ISch_Implementation implementation, string parentId, int index)
    {
        string uid = implementation.GetState_UniqueId() ?? string.Empty;
        return uid.Length > 0 ? uid : parentId + ":fp:" + index;
    }

    internal static CoordBox Extent(ISch_Lib library, ObjectWriter writer, ReadWarnings warnings)
    {
        CoordBox? union = null;
        LiveDesign.IterateLibComponents(library, symbol =>
        {
            TCoordRect? rect = warnings.Try<TCoordRect?>(() => symbol.BoundingRectangle(), null, "symbol bounds");
            if (rect is TCoordRect r)
            {
                CoordBox box = writer.Relative(r.x1, r.y1, r.x2, r.y2);
                union = union is CoordBox sofar ? sofar.Union(box) : box;
            }

            return true;
        });
        return union ?? default;
    }

    internal static void Visit(ISch_Lib library, ObjectWriter writer, ReadWarnings warnings, Action<FoundObject> visit)
    {
        LiveDesign.IterateLibComponents(library, symbol =>
        {
            string symbolId = SymbolId(symbol);
            FoundObject? foundSymbol = warnings.Try<FoundObject?>(() => ReadSymbol(symbol, symbolId, writer), null, "symbol");
            if (foundSymbol == null)
            {
                return true;
            }

            visit(foundSymbol);
            VisitComponentChildren(symbol, symbolId, writer, warnings, visit);
            return true;
        });
    }

    internal static void VisitComponentChildren(
        ISch_Component component,
        string componentId,
        ObjectWriter writer,
        ReadWarnings warnings,
        Action<FoundObject> visit)
    {
        LiveDesign.Iterate(component, TIterationDepth.eIterateFirstLevel, child =>
        {
            string childKind = warnings.Try(() => SheetKinds.KindOf(child), string.Empty, "child kind");
            if (!SymbolChildKinds.Contains(childKind))
            {
                return true;
            }

            FoundObject? childFound = warnings.Try<FoundObject?>(() => ReadChild(child, childKind, componentId, writer), null, childKind);
            if (childFound == null)
            {
                return true;
            }

            visit(childFound);
            if (child is ISch_Pin pin)
            {
                string pinId = childFound.Row.Id;
                LiveDesign.Iterate(pin, TIterationDepth.eIterateFirstLevel, pinChild =>
                {
                    if (pinChild is ISch_Parameter pinParam && pinChild.GetState_ObjectId() == TObjectId.eParameter)
                    {
                        FoundObject? foundParam = warnings.Try<FoundObject?>(() => ReadChild(pinParam, "parameter", pinId, writer), null, "pin parameter");
                        if (foundParam != null)
                        {
                            visit(foundParam);
                        }
                    }

                    return true;
                });
            }

            return true;
        });

        List<ISch_Implementation> implementations = FootprintImplementations(component, warnings);
        for (int index = 0; index < implementations.Count; index++)
        {
            ISch_Implementation imp = implementations[index];
            string impId = ImplementationId(imp, componentId, index);
            FoundObject? foundImp = warnings.Try<FoundObject?>(() => ReadFootprintLink(imp, impId, componentId), null, "footprint_link");
            if (foundImp != null)
            {
                visit(foundImp);
            }
        }
    }

    internal static List<ISch_Implementation> FootprintImplementations(ISch_Component component, ReadWarnings? warnings = null)
    {
        var result = new List<ISch_Implementation>();
        if (component is SCHInterfaces.ISchComponent model)
        {
            try
            {
                ISafeInterfaceList list = new EdpUtils.SafeInterfaceList(null);
                model.GetState_AllImplementations(list);
                int count = list.GetCount_ISafeInterfaceList();
                for (int i = 0; i < count; i++)
                {
                    if (list.Get_ISafeInterfaceList(i) is ISch_Implementation imp &&
                        string.Equals(imp.GetState_ModelType(), "PCBLIB", StringComparison.OrdinalIgnoreCase))
                    {
                        result.Add(imp);
                    }
                }

                return result;
            }
            catch (Exception exception)
            {
                warnings?.Add("footprint_link enumeration: " + exception.Message);
            }
        }

        LiveDesign.Iterate(component, TIterationDepth.eIterateAllLevels, item =>
        {
            if (item is ISch_Implementation imp &&
                string.Equals(imp.GetState_ModelType(), "PCBLIB", StringComparison.OrdinalIgnoreCase))
            {
                result.Add(imp);
            }

            return true;
        });
        return result;
    }

    internal static FoundObject ReadSymbol(ISch_Component symbol, string id, ObjectWriter writer)
    {
        TCoordRect rect = symbol.BoundingRectangle();
        CoordBox bounds = writer.Relative(rect.x1, rect.y1, rect.x2, rect.y2);
        string name = symbol.GetState_LibReference() ?? string.Empty;
        string designator = symbol.GetState_SchDesignator()?.GetState_Text() ?? string.Empty;
        string comment = symbol.GetState_SchComment()?.GetState_Text() ?? string.Empty;
        string description = symbol.GetState_ComponentDescription() ?? string.Empty;
        int partCount = Math.Max(1, symbol.GetState_PartCountNoPart0());
        int displayModeCount = Math.Max(1, symbol.GetState_DisplayModeCount());
        string componentKind = SchematicHelpers.CanonicalComponentKind(symbol.GetState_ComponentKind().ToString());
        bool locked = symbol.GetState_GraphicallyLocked();
        var texts = new List<string> { name, designator, comment, description };
        return new FoundObject(
            new ObjectRow(id, "symbol") { Bounds = bounds, Texts = texts },
            w =>
            {
                w.Json.WriteString("name", name);
                w.Json.WriteString("designator", designator);
                w.Json.WriteString("comment", comment);
                w.Json.WriteString("description", description);
                w.Json.WriteNumber("part_count", partCount);
                w.Json.WriteNumber("display_mode_count", displayModeCount);
                w.Json.WriteString("component_kind", componentKind);
                w.Json.WriteBoolean("locked", locked);
            });
    }

    internal static FoundObject ReadChild(ISch_BasicContainer item, string kind, string parentId, ObjectWriter writer)
    {
        string id = item.GetState_UniqueId() ?? string.Empty;
        CoordBox? bounds = null;
        bool? locked = null;
        if (item is ISch_GraphicalObject graphic)
        {
            TCoordRect rect = graphic.BoundingRectangle();
            bounds = writer.Relative(rect.x1, rect.y1, rect.x2, rect.y2);
            locked = graphic.GetState_GraphicallyLocked();
        }

        var texts = new List<string>();
        Action<ObjectWriter> write = item switch
        {
            ISch_Pin pin => WritePin(pin, texts),
            ISch_Parameter parameter => WriteParameter(parameter, texts),
            ISch_RoundRectangle rounded => WriteRoundRectangle(rounded),
            ISch_Rectangle rectangle => WriteRectangle(rectangle),
            ISch_Line line => WriteLine(line),
            ISch_Polyline polyline => WritePolyline(polyline),
            ISch_Polygon polygon => WritePolygon(polygon),
            ISch_Arc arc => WriteArc(arc),
            ISch_Ellipse ellipse => WriteEllipse(ellipse),
            ISch_Label label => WriteLabel(label, texts),
            _ => _ => { },
        };
        return new FoundObject(new ObjectRow(id, kind) { Parent = parentId, Bounds = bounds, Texts = texts }, w =>
        {
            if (locked.HasValue)
            {
                w.Json.WriteBoolean("locked", locked.Value);
            }

            write(w);
        });
    }

    internal static FoundObject ReadFootprintLink(ISch_Implementation imp, string id, string parentId)
    {
        string modelName = imp.GetState_ModelName() ?? string.Empty;
        string description = imp.GetState_Description() ?? string.Empty;
        bool isCurrent = imp.GetState_IsCurrent();
        string library = string.Empty;
        if (imp.GetState_DatafileLinkCount() > 0)
        {
            library = imp.GetState_SchDatafileLink(0)?.GetState_Location() ?? string.Empty;
        }

        var texts = new List<string> { modelName, library, description };
        return new FoundObject(
            new ObjectRow(id, "footprint_link") { Parent = parentId, Texts = texts },
            w =>
            {
                w.Json.WriteString("model_name", modelName);
                w.Json.WriteString("library", library);
                w.Json.WriteString("description", description);
                w.Json.WriteBoolean("is_current", isCurrent);
            });
    }

    internal static Action<ObjectWriter> WritePin(ISch_Pin pin, List<string> texts)
    {
        TLocation location = pin.GetState_Location();
        string designator = pin.GetState_Designator() ?? string.Empty;
        string name = pin.GetState_Name() ?? string.Empty;
        string description = pin.GetState_Description() ?? string.Empty;
        int rotation = (int)pin.GetState_Orientation() * 90;
        int length = pin.GetState_PinLength();
        (long hotX, long hotY) = PinGeometry.Hotspot(location.X, location.Y, length, rotation);
        string electrical = AltiumNames.CanonicalPinElectrical(pin.GetState_Electrical().ToString());
        bool hidden = pin.GetState_IsHidden();
        string hiddenNet = pin.GetState_HiddenNetName() ?? string.Empty;
        bool showName = pin.GetState_ShowName();
        bool showDesignator = pin.GetState_ShowDesignator();
        int part = pin.GetState_OwnerPartId();
        string color = AltiumNames.ColorHexFromAltium(pin.GetState_Color());
        string inner = SchematicHelpers.CanonicalIeeeSymbol(pin.GetState_Symbol_Inner().ToString());
        string outer = SchematicHelpers.CanonicalIeeeSymbol(pin.GetState_Symbol_Outer().ToString());
        string innerEdge = SchematicHelpers.CanonicalIeeeSymbol(pin.GetState_Symbol_InnerEdge().ToString());
        string outerEdge = SchematicHelpers.CanonicalIeeeSymbol(pin.GetState_Symbol_OuterEdge().ToString());
        texts.AddRange(new[] { designator, name, description });
        return w =>
        {
            w.Point("location", location.X, location.Y);
            w.Point("hotspot", hotX, hotY);
            w.Length("length", length);
            w.Json.WriteNumber("rotation", rotation);
            w.Json.WriteString("designator", designator);
            w.Json.WriteString("name", name);
            w.Json.WriteString("description", description);
            w.Json.WriteString("electrical_type", electrical);
            w.Json.WriteBoolean("hidden", hidden);
            if (hiddenNet.Length > 0)
            {
                w.Json.WriteString("hidden_net_name", hiddenNet);
            }

            w.Json.WriteBoolean("show_name", showName);
            w.Json.WriteBoolean("show_designator", showDesignator);
            w.Json.WriteNumber("part", part);
            w.Json.WriteString("color", color);
            if (inner != "NONE")
            {
                w.Json.WriteString("symbol_inner", inner);
            }

            if (outer != "NONE")
            {
                w.Json.WriteString("symbol_outer", outer);
            }

            if (innerEdge != "NONE")
            {
                w.Json.WriteString("symbol_inner_edge", innerEdge);
            }

            if (outerEdge != "NONE")
            {
                w.Json.WriteString("symbol_outer_edge", outerEdge);
            }

            SchFontHelpers.WritePinPresentationAndFunctions(w.Json, pin);
        };
    }

    private static Action<ObjectWriter> WriteParameter(ISch_Parameter parameter, List<string> texts)
    {
        TLocation location = parameter.GetState_Location();
        string name = parameter.GetState_Name() ?? string.Empty;
        string value = parameter.GetState_Text() ?? string.Empty;
        bool hidden = parameter.GetState_IsHidden();
        int rotation = (int)parameter.GetState_Orientation() * 90;
        string color = AltiumNames.ColorHexFromAltium(parameter.GetState_Color());
        string justification = SchematicHelpers.CanonicalJustification(parameter.GetState_Justification().ToString());
        bool autoposition = parameter.GetState_Autoposition();
        int fontId = parameter.GetState_FontId();
        texts.AddRange(new[] { name, value });
        return w =>
        {
            w.Point("location", location.X, location.Y);
            w.Json.WriteString("name", name);
            w.Json.WriteString("value", value);
            w.Json.WriteBoolean("hidden", hidden);
            w.Json.WriteNumber("rotation", rotation);
            w.Json.WriteString("color", color);
            w.Json.WriteString("justification", justification);
            w.Json.WriteBoolean("autoposition", autoposition);
            SchFontHelpers.WriteFontFields(w.Json, fontId);
        };
    }

    private static Action<ObjectWriter> WriteRectangle(ISch_Rectangle rect)
    {
        TLocation c1 = rect.GetState_Location();
        TLocation c2 = rect.GetState_Corner();
        string lineSize = SchematicHelpers.CanonicalLineWidthSize(rect.GetState_LineWidth().ToString());
        string color = AltiumNames.ColorHexFromAltium(rect.GetState_Color());
        string areaColor = AltiumNames.ColorHexFromAltium(rect.GetState_AreaColor());
        bool filled = rect.GetState_IsSolid();
        bool transparent = rect.GetState_Transparent();
        int part = rect.GetState_OwnerPartId();
        return w =>
        {
            w.Point("corner1", c1.X, c1.Y);
            w.Point("corner2", c2.X, c2.Y);
            w.Json.WriteString("line_width_size", lineSize);
            w.Json.WriteString("color", color);
            w.Json.WriteString("area_color", areaColor);
            w.Json.WriteBoolean("filled", filled);
            w.Json.WriteBoolean("transparent", transparent);
            w.Json.WriteNumber("part", part);
        };
    }

    private static Action<ObjectWriter> WriteRoundRectangle(ISch_RoundRectangle rect)
    {
        TLocation c1 = rect.GetState_Location();
        TLocation c2 = rect.GetState_Corner();
        int rx = rect.GetState_CornerXRadius();
        int ry = rect.GetState_CornerYRadius();
        string lineSize = SchematicHelpers.CanonicalLineWidthSize(rect.GetState_LineWidth().ToString());
        string color = AltiumNames.ColorHexFromAltium(rect.GetState_Color());
        string areaColor = AltiumNames.ColorHexFromAltium(rect.GetState_AreaColor());
        bool filled = rect.GetState_IsSolid();
        bool transparent = rect.GetState_Transparent();
        int part = rect.GetState_OwnerPartId();
        return w =>
        {
            w.Point("corner1", c1.X, c1.Y);
            w.Point("corner2", c2.X, c2.Y);
            w.Length("corner_x_radius", rx);
            w.Length("corner_y_radius", ry);
            w.Json.WriteString("line_width_size", lineSize);
            w.Json.WriteString("color", color);
            w.Json.WriteString("area_color", areaColor);
            w.Json.WriteBoolean("filled", filled);
            w.Json.WriteBoolean("transparent", transparent);
            w.Json.WriteNumber("part", part);
        };
    }

    private static Action<ObjectWriter> WriteLine(ISch_Line line)
    {
        TLocation start = line.GetState_Location();
        TLocation end = line.GetState_Corner();
        string lineSize = SchematicHelpers.CanonicalLineWidthSize(line.GetState_LineWidth().ToString());
        string color = AltiumNames.ColorHexFromAltium(line.GetState_Color());
        int part = line.GetState_OwnerPartId();
        return w =>
        {
            w.Point("start", start.X, start.Y);
            w.Point("end", end.X, end.Y);
            w.Json.WriteString("line_width_size", lineSize);
            w.Json.WriteString("color", color);
            w.Json.WriteNumber("part", part);
        };
    }

    private static Action<ObjectWriter> WritePolyline(ISch_Polyline polyline)
    {
        int count = polyline.GetState_VerticesCount();
        List<(long X, long Y)> points = Enumerable.Range(1, count).Select(i =>
        {
            TLocation v = polyline.GetState_Vertex(i);
            return ((long)v.X, (long)v.Y);
        }).ToList();
        string lineSize = SchematicHelpers.CanonicalLineWidthSize(polyline.GetState_LineWidth().ToString());
        string color = AltiumNames.ColorHexFromAltium(polyline.GetState_Color());
        int part = polyline.GetState_OwnerPartId();
        return w =>
        {
            w.Points("points", points);
            w.Json.WriteString("line_width_size", lineSize);
            w.Json.WriteString("color", color);
            w.Json.WriteNumber("part", part);
        };
    }

    private static Action<ObjectWriter> WritePolygon(ISch_Polygon polygon)
    {
        int count = polygon.GetState_VerticesCount();
        List<(long X, long Y)> points = Enumerable.Range(1, count).Select(i =>
        {
            TLocation v = polygon.GetState_Vertex(i);
            return ((long)v.X, (long)v.Y);
        }).ToList();
        string lineSize = SchematicHelpers.CanonicalLineWidthSize(polygon.GetState_LineWidth().ToString());
        string color = AltiumNames.ColorHexFromAltium(polygon.GetState_Color());
        string areaColor = AltiumNames.ColorHexFromAltium(polygon.GetState_AreaColor());
        bool filled = polygon.GetState_IsSolid();
        bool transparent = polygon.GetState_Transparent();
        int part = polygon.GetState_OwnerPartId();
        return w =>
        {
            w.Points("points", points);
            w.Json.WriteString("line_width_size", lineSize);
            w.Json.WriteString("color", color);
            w.Json.WriteString("area_color", areaColor);
            w.Json.WriteBoolean("filled", filled);
            w.Json.WriteBoolean("transparent", transparent);
            w.Json.WriteNumber("part", part);
        };
    }

    private static Action<ObjectWriter> WriteArc(ISch_Arc arc)
    {
        TLocation center = arc.GetState_Location();
        int radius = arc.GetState_Radius();
        double startAngle = arc.GetState_StartAngle();
        double endAngle = arc.GetState_EndAngle();
        string lineSize = SchematicHelpers.CanonicalLineWidthSize(arc.GetState_LineWidth().ToString());
        string color = AltiumNames.ColorHexFromAltium(arc.GetState_Color());
        int part = arc.GetState_OwnerPartId();
        return w =>
        {
            w.Point("center", center.X, center.Y);
            w.Length("radius", radius);
            w.Json.WriteNumber("start_angle", startAngle);
            w.Json.WriteNumber("end_angle", endAngle);
            w.Json.WriteString("line_width_size", lineSize);
            w.Json.WriteString("color", color);
            w.Json.WriteNumber("part", part);
        };
    }

    private static Action<ObjectWriter> WriteEllipse(ISch_Ellipse ellipse)
    {
        TLocation center = ellipse.GetState_Location();
        int rx = ellipse.GetState_Radius();
        int ry = ellipse.GetState_SecondaryRadius();
        string lineSize = SchematicHelpers.CanonicalLineWidthSize(ellipse.GetState_LineWidth().ToString());
        string color = AltiumNames.ColorHexFromAltium(ellipse.GetState_Color());
        string areaColor = AltiumNames.ColorHexFromAltium(ellipse.GetState_AreaColor());
        bool filled = ellipse.GetState_IsSolid();
        bool transparent = ellipse.GetState_Transparent();
        int part = ellipse.GetState_OwnerPartId();
        return w =>
        {
            w.Point("center", center.X, center.Y);
            w.Length("radius", rx);
            w.Length("secondary_radius", ry);
            w.Json.WriteString("line_width_size", lineSize);
            w.Json.WriteString("color", color);
            w.Json.WriteString("area_color", areaColor);
            w.Json.WriteBoolean("filled", filled);
            w.Json.WriteBoolean("transparent", transparent);
            w.Json.WriteNumber("part", part);
        };
    }

    private static Action<ObjectWriter> WriteLabel(ISch_Label label, List<string> texts)
    {
        TLocation location = label.GetState_Location();
        string text = label.GetState_Text() ?? string.Empty;
        int rotation = (int)label.GetState_Orientation() * 90;
        bool mirrored = label.GetState_IsMirrored();
        string color = AltiumNames.ColorHexFromAltium(label.GetState_Color());
        string justification = SchematicHelpers.CanonicalJustification(label.GetState_Justification().ToString());
        int part = label.GetState_OwnerPartId();
        int fontId = label.GetState_FontId();
        texts.Add(text);
        return w =>
        {
            w.Point("location", location.X, location.Y);
            w.Json.WriteString("text", text);
            w.Json.WriteNumber("rotation", rotation);
            w.Json.WriteBoolean("mirrored", mirrored);
            w.Json.WriteString("color", color);
            w.Json.WriteString("justification", justification);
            w.Json.WriteNumber("part", part);
            SchFontHelpers.WriteFontFields(w.Json, fontId);
        };
    }

    // -----------------------------------------------------------------------
    // Canonical string -> Altium enum converters (reused by SchLibEdit & SheetEdit)
    // -----------------------------------------------------------------------

    internal static bool TryParsePinElectrical(string? raw, out TPinElectrical value)
    {
        value = TPinElectrical.eElectricPassive;
        if (string.IsNullOrWhiteSpace(raw))
        {
            return false;
        }

        switch (AltiumNames.CanonicalPinElectrical(raw))
        {
            case "INPUT": value = TPinElectrical.eElectricInput; return true;
            case "IO": value = TPinElectrical.eElectricIO; return true;
            case "OUTPUT": value = TPinElectrical.eElectricOutput; return true;
            case "OPEN_COLLECTOR": value = TPinElectrical.eElectricOpenCollector; return true;
            case "PASSIVE": value = TPinElectrical.eElectricPassive; return true;
            case "HIZ": value = TPinElectrical.eElectricHiZ; return true;
            case "OPEN_EMITTER": value = TPinElectrical.eElectricOpenEmitter; return true;
            case "POWER": value = TPinElectrical.eElectricPower; return true;
            default: return false;
        }
    }

    internal static bool TryParseComponentKind(string? raw, out TComponentKind value)
    {
        value = TComponentKind.eComponentKind_Standard;
        if (!SchematicHelpers.IsValidComponentKind(raw))
        {
            return false;
        }

        switch (SchematicHelpers.CanonicalComponentKind(raw!))
        {
            case "STANDARD": value = TComponentKind.eComponentKind_Standard; return true;
            case "MECHANICAL": value = TComponentKind.eComponentKind_Mechanical; return true;
            case "GRAPHICAL": value = TComponentKind.eComponentKind_Graphical; return true;
            case "NET_TIE_BOM": value = TComponentKind.eComponentKind_NetTie_BOM; return true;
            case "NET_TIE_NO_BOM": value = TComponentKind.eComponentKind_NetTie_NoBOM; return true;
            case "STANDARD_NO_BOM": value = TComponentKind.eComponentKind_Standard_NoBOM; return true;
            case "JUMPER": value = TComponentKind.eComponentKind_Jumper; return true;
            default: return false;
        }
    }

    internal static bool TryParseLineWidthSize(string? raw, out TSize value)
    {
        value = TSize.eSmall;
        if (!SchematicHelpers.IsValidLineWidthSize(raw))
        {
            return false;
        }

        switch (SchematicHelpers.CanonicalLineWidthSize(raw!))
        {
            case "SMALLEST": value = TSize.eZeroSize; return true;
            case "SMALL": value = TSize.eSmall; return true;
            case "MEDIUM": value = TSize.eMedium; return true;
            case "LARGE": value = TSize.eLarge; return true;
            default: return false;
        }
    }

    internal static bool TryParseJustification(string? raw, out TTextJustification value)
    {
        value = TTextJustification.eJustify_BottomLeft;
        if (!SchematicHelpers.IsValidJustification(raw))
        {
            return false;
        }

        switch (SchematicHelpers.CanonicalJustification(raw!))
        {
            case "BOTTOM_LEFT": value = TTextJustification.eJustify_BottomLeft; return true;
            case "BOTTOM_CENTER": value = TTextJustification.eJustify_BottomCenter; return true;
            case "BOTTOM_RIGHT": value = TTextJustification.eJustify_BottomRight; return true;
            case "CENTER_LEFT": value = TTextJustification.eJustify_CenterLeft; return true;
            case "CENTER": value = TTextJustification.eJustify_Center; return true;
            case "CENTER_RIGHT": value = TTextJustification.eJustify_CenterRight; return true;
            case "TOP_LEFT": value = TTextJustification.eJustify_TopLeft; return true;
            case "TOP_CENTER": value = TTextJustification.eJustify_TopCenter; return true;
            case "TOP_RIGHT": value = TTextJustification.eJustify_TopRight; return true;
            default: return false;
        }
    }

    internal static bool TryParseIeeeSymbol(string? raw, out TIeeeSymbol value)
    {
        value = TIeeeSymbol.eNoSymbol;
        if (raw == null)
        {
            return false;
        }

        if (raw.Trim().Length == 0)
        {
            value = TIeeeSymbol.eNoSymbol;
            return true;
        }

        string canonical = SchematicHelpers.CanonicalIeeeSymbol(raw);
        if (canonical == "NONE")
        {
            value = TIeeeSymbol.eNoSymbol;
            return true;
        }

        foreach (TIeeeSymbol candidate in Enum.GetValues(typeof(TIeeeSymbol)))
        {
            if (SchematicHelpers.CanonicalIeeeSymbol(candidate.ToString()) == canonical)
            {
                value = candidate;
                return true;
            }
        }

        return false;
    }

    internal static TRotationBy90 ToRotationBy90(int normalizedDegrees) => normalizedDegrees switch
    {
        90 => TRotationBy90.eRotate90,
        180 => TRotationBy90.eRotate180,
        270 => TRotationBy90.eRotate270,
        _ => TRotationBy90.eRotate0,
    };
}
