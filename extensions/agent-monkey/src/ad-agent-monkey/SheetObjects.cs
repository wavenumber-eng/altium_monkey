#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using AgentMonkey.Core.DesignObjects;
using Basic;
using rt_basic;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>
/// The objects of a schematic sheet for query_objects: sheet-level parameters,
/// top-level components, connectivity, graphics, and each component / sheet_symbol /
/// parameter_set followed by its own children (pins, pin parameters, body graphics,
/// parameters, footprint links, and sheet entries).
/// </summary>
internal static class SheetObjects
{
    private static readonly HashSet<string> TopKinds = new HashSet<string>(StringComparer.Ordinal)
    {
        "component", "parameter", "wire", "bus", "bus_entry", "junction", "net_label", "port", "power_port",
        "no_erc", "parameter_set", "sheet_symbol", "off_sheet_connector", "harness_connector",
        "text", "note", "text_frame", "line", "polyline", "rectangle", "rounded_rectangle", "polygon", "arc", "ellipse",
    };

    private static readonly HashSet<string> ComponentChildKinds = new HashSet<string>(StringComparer.Ordinal)
    {
        "pin", "parameter", "rectangle", "rounded_rectangle", "line", "polyline", "polygon", "arc", "ellipse", "text",
    };

    /// <summary>Kinds whose text names a net.</summary>
    private static readonly HashSet<string> NetKinds = new HashSet<string>(StringComparer.Ordinal)
    {
        "net_label", "port", "power_port", "off_sheet_connector",
    };

    internal static void Visit(ISch_Document sheet, ObjectWriter writer, ReadWarnings warnings, Action<FoundObject> visit)
    {
        LiveDesign.Iterate(sheet, TIterationDepth.eIterateFirstLevel, item =>
        {
            string kind = warnings.Try(() => SheetKinds.KindOf(item), string.Empty, "object kind");
            if (!TopKinds.Contains(kind))
            {
                return true;
            }

            FoundObject? found = warnings.Try<FoundObject?>(() => Read(item, kind, string.Empty, writer), null, kind);
            if (found == null)
            {
                return true;
            }

            visit(found);
            if (kind == "component" && item is ISch_Component component)
            {
                LiveDesign.Iterate(component, TIterationDepth.eIterateFirstLevel, child =>
                {
                    string childKind = warnings.Try(() => SheetKinds.KindOf(child), string.Empty, "child kind");
                    if (!ComponentChildKinds.Contains(childKind))
                    {
                        return true;
                    }

                    if (childKind != "parameter" && !warnings.Try(() => DrawnWith(component, child), true, "child part"))
                    {
                        return true;
                    }

                    FoundObject? childFound = warnings.Try<FoundObject?>(() => Read(child, childKind, found.Row.Id, writer), null, childKind);
                    if (childFound != null)
                    {
                        visit(childFound);
                        if (child is ISch_Pin pin)
                        {
                            LiveDesign.Iterate(pin, TIterationDepth.eIterateFirstLevel, pinChild =>
                            {
                                if (pinChild is ISch_Parameter pinParam && pinChild.GetState_ObjectId() == TObjectId.eParameter &&
                                    warnings.Try<FoundObject?>(() => Read(pinParam, "parameter", childFound.Row.Id, writer), null, "pin parameter") is FoundObject pf)
                                {
                                    visit(pf);
                                }

                                return true;
                            });
                        }
                    }

                    return true;
                });

                List<ISch_Implementation> fps = SchLibObjects.FootprintImplementations(component, warnings);
                for (int idx = 0; idx < fps.Count; idx++)
                {
                    string impId = SchLibObjects.ImplementationId(fps[idx], found.Row.Id, idx);
                    if (warnings.Try<FoundObject?>(() => SchLibObjects.ReadFootprintLink(fps[idx], impId, found.Row.Id), null, "footprint_link") is FoundObject fpFound)
                    {
                        visit(fpFound);
                    }
                }
            }
            else if (kind == "sheet_symbol")
            {
                LiveDesign.Iterate(item, TIterationDepth.eIterateFirstLevel, child =>
                {
                    string childKind = warnings.Try(() => SheetKinds.KindOf(child), string.Empty, "child kind");
                    if (childKind is "parameter" or "sheet_entry" &&
                        warnings.Try<FoundObject?>(() => Read(child, childKind, found.Row.Id, writer), null, childKind) is FoundObject childFound)
                    {
                        visit(childFound);
                    }

                    return true;
                });
            }
            else if (kind == "harness_connector")
            {
                LiveDesign.Iterate(item, TIterationDepth.eIterateFirstLevel, child =>
                {
                    if (child is ISch_HarnessEntry &&
                        warnings.Try<FoundObject?>(() => Read(child, "harness_entry", found.Row.Id, writer), null, "harness_entry") is FoundObject childFound)
                    {
                        visit(childFound);
                    }

                    return true;
                });
            }
            else if (kind == "parameter_set")
            {
                LiveDesign.Iterate(item, TIterationDepth.eIterateFirstLevel, child =>
                {
                    if (child is ISch_Parameter param && child.GetState_ObjectId() == TObjectId.eParameter &&
                        warnings.Try<FoundObject?>(() => Read(param, "parameter", found.Row.Id, writer), null, "parameter_set parameter") is FoundObject childFound)
                    {
                        visit(childFound);
                    }

                    return true;
                });
            }

            return true;
        });
    }

    /// <summary>
    /// Whether a component's pin or graphic belongs to the part placed here. Each placed part of a
    /// multi-part component holds the primitives of every part and display mode; Altium draws
    /// those of its current part, those shared by all parts (part 0), and only in its
    /// current display mode.
    /// </summary>
    private static bool DrawnWith(ISch_BasicContainer owner, ISch_BasicContainer child)
    {
        if (owner is not ISch_Component component || child is not ISch_GraphicalObject graphic)
        {
            return true;
        }

        if (graphic.GetState_OwnerPartDisplayMode() != component.GetState_DisplayMode())
        {
            return false;
        }

        int part = graphic.GetState_OwnerPartId();
        int current = component.GetState_CurrentPartID();
        return part == 0 || current == -1 || part == current;
    }

    internal static FoundObject Read(ISch_BasicContainer item, string kind, string parent, ObjectWriter writer)
    {
        if (kind is "rectangle" or "rounded_rectangle" or "polygon" or "arc" or "ellipse")
        {
            return SchLibObjects.ReadChild(item, kind, parent, writer);
        }

        if (parent.Length > 0 && kind is "line" or "polyline" or "text")
        {
            return SchLibObjects.ReadChild(item, kind, parent, writer);
        }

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
        string net = string.Empty;
        Action<ObjectWriter> write = item switch
        {
            ISch_Component component => Component(component, texts),
            ISch_Pin pin => SchLibObjects.WritePin(pin, texts),
            ISch_Parameter parameter => Parameter(parameter, texts),
            ISch_SheetSymbol symbol => SheetSymbol(symbol, texts),
            ISch_SheetEntry entry => SheetEntry(entry, texts, out net),
            ISch_HarnessEntry harnessEntry => HarnessEntry(harnessEntry, texts, out net),
            ISch_Port port => Port(port, texts, out net),
            ISch_PowerObject power => PowerPort(power, texts, out net),
            ISch_BusEntry busEntry => BusEntry(busEntry),
            ISch_ParameterSet paramSet => ParameterSet(paramSet, texts),
            ISch_NoERC noErc => NoErc(noErc),
            ISch_TextFrame frame => Frame(frame, texts),
            ISch_Line line => Line(line),
            ISch_Polyline polyline => Polyline(polyline, kind == "polyline"),
            _ => Labelled(item, kind, texts, out net),
        };
        return new FoundObject(new ObjectRow(id, kind) { Parent = parent, Bounds = bounds, Net = net, Texts = texts }, w =>
        {
            if (locked.HasValue)
            {
                w.Json.WriteBoolean("locked", locked.Value);
            }

            write(w);
        });
    }

    private static (long X, long Y) Coord(TLocation location) => (location.X, location.Y);

    private static Action<ObjectWriter> Component(ISch_Component component, List<string> texts)
    {
        TLocation location = component.GetState_Location();
        string designator = component.GetState_SchDesignator()?.GetState_Text() ?? string.Empty;
        string comment = component.GetState_SchComment()?.GetState_Text() ?? string.Empty;
        string libReference = component.GetState_LibReference() ?? string.Empty;
        string description = component.GetState_ComponentDescription() ?? string.Empty;
        string sourceLibrary = component.GetState_SourceLibraryName() ?? string.Empty;
        int part = component.GetState_CurrentPartID();
        int partCount = component.GetState_PartCountNoPart0();
        int displayMode = component.GetState_DisplayMode();
        int rotation = (int)component.GetState_Orientation() * 90;
        bool mirrored = component.GetState_IsMirrored();
        bool pinsMoveable = component.GetState_PinsMoveable();
        string componentKind = SchematicHelpers.CanonicalComponentKind(component.GetState_ComponentKind().ToString());
        int? desFontId = component.GetState_SchDesignator()?.GetState_FontId();
        int? comFontId = component.GetState_SchComment()?.GetState_FontId();
        string vaultGuid = string.Empty;
        string itemGuid = string.Empty;
        string revisionGuid = string.Empty;
        string revisionHrid = string.Empty;
        string revisionState = string.Empty;
        string revisionStatus = string.Empty;
        try
        {
            vaultGuid = AgentMonkey.Core.A365.A365Helpers.FirstNonEmpty(component.GetState_VaultGUID(), component.GetState_SymbolVaultGUID());
            if (!AgentMonkey.Core.A365.A365Helpers.IsNullOrZeroGuid(vaultGuid))
            {
                itemGuid = AgentMonkey.Core.A365.A365Helpers.FirstNonEmpty(component.GetState_ItemGUID(), component.GetState_SymbolItemGUID());
                revisionGuid = AgentMonkey.Core.A365.A365Helpers.FirstNonEmpty(component.GetState_RevisionGUID(), component.GetState_SymbolRevisionGUID());
                revisionHrid = (component.GetState_RevisionHRID() ?? string.Empty).Trim();
                revisionState = (component.GetState_RevisionState() ?? string.Empty).Trim();
                revisionStatus = AgentMonkey.Core.A365.A365Helpers.NormalizeRevisionStatus(component.GetState_RevisionStatus());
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

        texts.AddRange(new[] { designator, comment, libReference, description });
        return writer =>
        {
            writer.Point("location", location.X, location.Y);
            writer.Json.WriteNumber("rotation", rotation);
            writer.Json.WriteBoolean("mirrored", mirrored);
            writer.Json.WriteString("designator", designator);
            writer.Json.WriteString("comment", comment);
            writer.Json.WriteString("description", description);
            writer.Json.WriteString("lib_reference", libReference);
            writer.Json.WriteString("source_library", sourceLibrary);
            writer.Json.WriteString("component_kind", componentKind);
            writer.Json.WriteNumber("part", part);
            writer.Json.WriteNumber("part_count", partCount);
            writer.Json.WriteNumber("display_mode", displayMode);
            writer.Json.WriteBoolean("pins_moveable", pinsMoveable);
            if (vaultGuid.Length > 0)
            {
                writer.Json.WriteString("vault_guid", vaultGuid);
                if (itemGuid.Length > 0) writer.Json.WriteString("item_guid", itemGuid);
                if (revisionGuid.Length > 0) writer.Json.WriteString("revision_guid", revisionGuid);
                if (revisionHrid.Length > 0) writer.Json.WriteString("revision_hrid", revisionHrid);
                if (revisionState.Length > 0) writer.Json.WriteString("revision_state", revisionState);
                if (revisionStatus.Length > 0) writer.Json.WriteString("revision_status", revisionStatus);
            }

            if (desFontId.HasValue) SchFontHelpers.WriteCompactFontFields(writer.Json, desFontId.Value, "designator_font_");
            if (comFontId.HasValue) SchFontHelpers.WriteCompactFontFields(writer.Json, comFontId.Value, "comment_font_");
        };
    }

    private static Action<ObjectWriter> Parameter(ISch_Parameter parameter, List<string> texts)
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
        return writer =>
        {
            writer.Point("location", location.X, location.Y);
            writer.Json.WriteString("name", name);
            writer.Json.WriteString("value", value);
            writer.Json.WriteBoolean("hidden", hidden);
            writer.Json.WriteNumber("rotation", rotation);
            writer.Json.WriteString("color", color);
            writer.Json.WriteString("justification", justification);
            writer.Json.WriteBoolean("autoposition", autoposition);
            SchFontHelpers.WriteFontFields(writer.Json, fontId);
        };
    }

    private static Action<ObjectWriter> SheetSymbol(ISch_SheetSymbol symbol, List<string> texts)
    {
        TLocation location = symbol.GetState_Location();
        string sheetName = symbol.GetState_SchSheetName()?.GetState_Text() ?? string.Empty;
        string fileName = symbol.GetState_SchSheetFileName()?.GetState_Text() ?? string.Empty;
        int width = symbol.GetState_XSize();
        int height = symbol.GetState_YSize();
        texts.AddRange(new[] { sheetName, fileName });
        return writer =>
        {
            writer.Point("location", location.X, location.Y);
            writer.Length("width", width);
            writer.Length("height", height);
            writer.Json.WriteString("sheet_name", sheetName);
            writer.Json.WriteString("file_name", fileName);
        };
    }

    private static Action<ObjectWriter> SheetEntry(ISch_SheetEntry entry, List<string> texts, out string net)
    {
        TLocation location = entry.GetState_Location();
        string name = entry.GetState_Name() ?? entry.GetState_Text() ?? string.Empty;
        string text = entry.GetState_Text() ?? name;
        string side = SchematicHelpers.CanonicalEntrySide(entry.GetState_Side().ToString());
        int dist = entry.GetState_DistanceFromTop();
        string ioType = SchematicHelpers.CanonicalPortIo(entry.GetState_IOType().ToString());
        int fontId = entry.GetState_TextFontID();
        net = name;
        texts.Add(name);
        return writer =>
        {
            writer.Point("location", location.X, location.Y);
            writer.Json.WriteString("name", name);
            writer.Json.WriteString("text", text);
            writer.Json.WriteString("net", name);
            writer.Json.WriteString("entry_side", side);
            writer.Length("distance_from_top", dist);
            writer.Json.WriteString("io_type", ioType);
            SchFontHelpers.WriteFontFields(writer.Json, fontId);
        };
    }

    private static Action<ObjectWriter> HarnessEntry(ISch_HarnessEntry entry, List<string> texts, out string net)
    {
        TLocation location = entry.GetState_Location();
        string name = entry.GetState_Name() ?? entry.GetState_Text() ?? string.Empty;
        string text = entry.GetState_Text() ?? name;
        string side = SchematicHelpers.CanonicalEntrySide(entry.GetState_Side().ToString());
        int dist = entry.GetState_DistanceFromTop();
        int fontId = entry.GetState_TextFontID();
        texts.Add(name);
        net = name;
        return writer =>
        {
            writer.Point("location", location.X, location.Y);
            writer.Json.WriteString("name", name);
            writer.Json.WriteString("text", text);
            writer.Json.WriteString("net", name);
            writer.Json.WriteString("entry_side", side);
            writer.Length("distance_from_top", dist);
            SchFontHelpers.WriteFontFields(writer.Json, fontId);
        };
    }

    private static Action<ObjectWriter> Port(ISch_Port port, List<string> texts, out string net)
    {
        TLocation location = port.GetState_Location();
        string name = port.GetState_Name() ?? port.GetState_Text() ?? string.Empty;
        int width = port.GetState_Width();
        int height = port.GetState_Height();
        string ioType = SchematicHelpers.CanonicalPortIo(port.GetState_IOType().ToString());
        int fontId = port.GetState_FontId();
        net = name;
        texts.Add(name);
        return writer =>
        {
            writer.Point("location", location.X, location.Y);
            writer.Json.WriteString("name", name);
            writer.Json.WriteString("text", name);
            writer.Json.WriteString("net", name);
            writer.Length("width", width);
            writer.Length("height", height);
            writer.Json.WriteString("io_type", ioType);
            SchFontHelpers.WriteFontFields(writer.Json, fontId);
        };
    }

    private static Action<ObjectWriter> PowerPort(ISch_PowerObject power, List<string> texts, out string net)
    {
        TLocation location = power.GetState_Location();
        string text = power.GetState_Text() ?? string.Empty;
        int rotation = (int)power.GetState_Orientation() * 90;
        string style = SchematicHelpers.CanonicalPowerStyle(power.GetState_Style().ToString());
        bool showName = power.GetState_ShowNetName();
        int fontId = power.GetState_FontId();
        net = text;
        texts.Add(text);
        return writer =>
        {
            writer.Point("location", location.X, location.Y);
            writer.Json.WriteString("text", text);
            writer.Json.WriteString("net", text);
            writer.Json.WriteNumber("rotation", rotation);
            writer.Json.WriteString("power_style", style);
            writer.Json.WriteBoolean("show_name", showName);
            SchFontHelpers.WriteFontFields(writer.Json, fontId);
        };
    }

    private static Action<ObjectWriter> BusEntry(ISch_BusEntry busEntry)
    {
        TLocation start = busEntry.GetState_Location();
        TLocation end = busEntry.GetState_Corner();
        return writer =>
        {
            writer.Point("start", start.X, start.Y);
            writer.Point("end", end.X, end.Y);
        };
    }

    private static Action<ObjectWriter> ParameterSet(ISch_ParameterSet paramSet, List<string> texts)
    {
        TLocation loc = paramSet.GetState_Location();
        string name = paramSet.GetState_Name() ?? string.Empty;
        int rotation = (int)paramSet.GetState_Orientation() * 90;
        texts.Add(name);
        return writer =>
        {
            writer.Point("location", loc.X, loc.Y);
            writer.Json.WriteString("name", name);
            writer.Json.WriteNumber("rotation", rotation);
        };
    }

    private static Action<ObjectWriter> NoErc(ISch_NoERC noErc)
    {
        TLocation loc = noErc.GetState_Location();
        int rotation = (int)noErc.GetOrientation() * 90;
        return writer =>
        {
            writer.Point("location", loc.X, loc.Y);
            writer.Json.WriteNumber("rotation", rotation);
        };
    }

    private static Action<ObjectWriter> Frame(ISch_TextFrame frame, List<string> texts)
    {
        TLocation corner1 = frame.GetState_Location();
        TLocation corner2 = frame.GetState_Corner();
        string text = frame.GetState_Text() ?? string.Empty;
        string color = AltiumNames.ColorHexFromAltium(frame.GetState_Color());
        string areaColor = AltiumNames.ColorHexFromAltium(frame.GetState_AreaColor());
        bool filled = frame.GetState_IsSolid();
        bool transparent = frame.GetState_Transparent();
        string lineSize = SchematicHelpers.CanonicalLineWidthSize(frame.GetState_LineWidth().ToString());
        int fontId = frame.GetState_FontId();
        texts.Add(text);
        return writer =>
        {
            writer.Point("corner1", corner1.X, corner1.Y);
            writer.Point("corner2", corner2.X, corner2.Y);
            writer.Json.WriteString("text", text);
            writer.Json.WriteString("color", color);
            writer.Json.WriteString("area_color", areaColor);
            writer.Json.WriteBoolean("filled", filled);
            writer.Json.WriteBoolean("transparent", transparent);
            writer.Json.WriteString("line_width_size", lineSize);
            SchFontHelpers.WriteFontFields(writer.Json, fontId);
        };
    }

    private static Action<ObjectWriter> Line(ISch_Line line)
    {
        TLocation start = line.GetState_Location();
        TLocation end = line.GetState_Corner();
        return writer =>
        {
            writer.Point("start", start.X, start.Y);
            writer.Point("end", end.X, end.Y);
        };
    }

    private static Action<ObjectWriter> Polyline(ISch_Polyline polyline, bool isPolyline)
    {
        int count = polyline.GetState_VerticesCount();
        List<(long X, long Y)> points = Enumerable.Range(1, count).Select(index => Coord(polyline.GetState_Vertex(index))).ToList();
        bool arrow = isPolyline && SheetKinds.IsArrow(polyline);
        return writer =>
        {
            writer.Points("points", points);
            if (isPolyline)
            {
                writer.Json.WriteBoolean("arrow", arrow);
            }
        };
    }

    /// <summary>Junctions and the objects with a display text: net labels, connectors, text.</summary>
    private static Action<ObjectWriter> Labelled(ISch_BasicContainer item, string kind, List<string> texts, out string net)
    {
        TLocation location = item is ISch_GraphicalObject graphic ? graphic.GetState_Location() : default;
        string text = kind == "junction" ? string.Empty : item.GetState_Text() ?? string.Empty;
        net = NetKinds.Contains(kind) ? text : string.Empty;
        string netName = net;
        int? fontId = item switch
        {
            ISch_NetLabel nl => nl.GetState_FontId(),
            ISch_Label lb => lb.GetState_FontId(),
            _ => null,
        };
        texts.Add(text);
        return writer =>
        {
            writer.Point("location", location.X, location.Y);
            if (kind != "junction")
            {
                writer.Json.WriteString("text", text);
            }

            if (netName.Length > 0)
            {
                writer.Json.WriteString("net", netName);
            }

            if (fontId.HasValue)
            {
                SchFontHelpers.WriteFontFields(writer.Json, fontId.Value);
            }
        };
    }
}
