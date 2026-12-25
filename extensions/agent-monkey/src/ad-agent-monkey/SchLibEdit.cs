#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using Basic;
using RT_ClientServerInterface;
using RT_Workspace;
using rt_basic;
using Rt_Schematic;
using TSize = Rt_Schematic.TSize;

namespace AgentMonkey.Altium;

/// <summary>
/// Unified Object API editor for schematic libraries (.SchLib):
/// create_objects (with @ref, body-before-pins draw order, OwnerPartId=0 shared defaults,
/// designator normalization, automatic empty Component_1 cleanup), update_objects (with
/// expect guards), and delete_objects, all inside one SCH process Undo step.
/// </summary>
internal sealed class SchLibEdit : IObjectEditor
{
    private const int DefaultPinLengthCoords = 300 * Lengths.CoordsPerMil;
    private const uint DefaultBorderColor = 0x00000080u; // Altium classic maroon (#800000 in 0x00BBGGRR)
    private const uint DefaultBodyFillColor = 0x00B0FFFFu; // Altium classic cream (#FFFFB0 in 0x00BBGGRR)
    private const uint DefaultPinColor = 0x00000000u; // Black

    private readonly IClient client;
    private readonly ISch_Lib library;

    internal SchLibEdit(IClient client, string path, Utf8JsonWriter json, LengthUnit unit)
    {
        this.client = client;
        (library, Path) = LiveDesign.RequireSchLib(client, path, load: true);
        Writer = new ObjectWriter(json, unit, 0, 0);
        Extent = SchLibObjects.Extent(library, Writer, new ReadWarnings());
        SnapGrid = library.GetState_SnapGridSize();
    }

    public string Path { get; }

    public string Kind => "schlib";

    public ObjectWriter Writer { get; }

    public CoordBox Extent { get; }

    public long? SnapGrid { get; }

    private LengthUnit Unit => Writer.Unit;

    private sealed record Entry(string Id, string Kind, string Parent, ISch_BasicContainer Item, ISch_Component? OwnerSymbol, ISch_Pin? OwnerPin);

    // -----------------------------------------------------------------------
    // create_objects
    // -----------------------------------------------------------------------

    public EditResult Create(List<JsonElement> objects, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, Entry> index = Index(library);
        var refKinds = new Dictionary<string, string>(StringComparer.Ordinal);
        var newSymbolNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        // Pass 1: collect @ref names and check duplicates.
        for (int i = 0; i < objects.Count; i++)
        {
            string kind = ObjectEdits.Text(objects[i], "kind") ?? string.Empty;
            string? reference = ObjectEdits.Text(objects[i], "ref");
            if (reference != null)
            {
                if (!refKinds.TryAdd(reference, kind))
                {
                    problems.Add("objects[" + i + "]: ref " + SchEdit.Quote(reference) + " names more than one object.");
                }
            }
        }

        // Pass 2: validate every object.
        for (int i = 0; i < objects.Count; i++)
        {
            CheckCreate(objects[i], "objects[" + i + "]", index, refKinds, newSymbolNames, problems);
        }

        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        var result = new EditResult();
        ISch_Component? placeholder = FindEmptyDefaultPlaceholder(library);
        bool creatingSymbol = objects.Any(item => ObjectEdits.Text(item, "kind") == "symbol");
        if (placeholder != null && creatingSymbol)
        {
            result.Notes.Add("Removed Altium's empty default Component_1 placeholder" + (dryRun ? " (would remove)." : "."));
        }

        if (dryRun)
        {
            result.Created.AddRange(objects.Select(item => ObjectEdits.Planned(item, ObjectEdits.Text(item, "kind")!, ObjectEdits.Text(item, "parent") ?? string.Empty)));
            return result;
        }

        IServerDocument server = OpenLibDocument(client, Path);
        ISch_Lib liveLib = LiveDesign.RequireSchLib(client, Path, load: false).Library;
        index = Index(liveLib);
        placeholder = FindEmptyDefaultPlaceholder(liveLib);

        // Order creation: symbols -> body graphics -> pins -> parameters / footprint_links.
        List<int> creationOrder = SchematicHelpers.OrderIndicesForSymbolCreation(objects, item => ObjectEdits.Text(item, "kind") ?? string.Empty);
        var createdByIndex = new FoundObject?[objects.Count];
        var createdRefs = new Dictionary<string, (ISch_BasicContainer Item, string Id, string Kind)>(StringComparer.Ordinal);

        Run(liveLib, "create_objects", reverts =>
        {
            ISch_Component? lastCreatedSymbol = null;
            foreach (int i in creationOrder)
            {
                JsonElement item = objects[i];
                string kind = ObjectEdits.Text(item, "kind")!;
                string where = "objects[" + i + "]";
                (ISch_BasicContainer made, string id, string parentId) = Make(liveLib, item, kind, where, index, createdRefs, reverts);
                if (ObjectEdits.Text(item, "ref") is string reference)
                {
                    createdRefs[reference] = (made, id, kind);
                }

                if (made is ISch_Component sym)
                {
                    lastCreatedSymbol = sym;
                    createdByIndex[i] = SchLibObjects.ReadSymbol(sym, id, Writer);
                }
                else if (made is ISch_Implementation imp)
                {
                    createdByIndex[i] = SchLibObjects.ReadFootprintLink(imp, id, parentId);
                }
                else
                {
                    createdByIndex[i] = SchLibObjects.ReadChild(made, kind, parentId, Writer);
                }
            }

            if (placeholder != null && lastCreatedSymbol != null)
            {
                liveLib.RemoveSchComponent(placeholder);
                reverts.Push(() => liveLib.AddSchComponent(placeholder));
            }

            if (lastCreatedSymbol != null)
            {
                liveLib.SetState_Current_SchComponent(lastCreatedSymbol);
            }
        });

        server.SetModified(true);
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
        HashSet<string> newSymbolNames,
        List<string> problems)
    {
        string kind = ObjectEdits.Text(item, "kind") ?? string.Empty;
        HashSet<string> given = ObjectEdits.Given(item);
        if (kind == "symbol")
        {
            ObjectEdits.Fields(where, kind, given, new[] { "name" }, new[] { "designator", "comment", "description", "part_count", "component_kind" }, problems);
            string name = (ObjectEdits.Text(item, "name") ?? string.Empty).Trim();
            if (name.Length == 0 || name.Any(char.IsControl))
            {
                problems.Add(where + ": symbol name must be a non-empty single-line string.");
            }
            else
            {
                if (!newSymbolNames.Add(name))
                {
                    problems.Add(where + ": more than one symbol in this call is named " + SchEdit.Quote(name) + ".");
                }

                if (library.GetState_SchComponentByLibRef(name) != null)
                {
                    problems.Add(where + ": the library already has a symbol named " + SchEdit.Quote(name) + ".");
                }
            }

            if (ObjectEdits.Text(item, "component_kind") is string ck && !SchLibObjects.TryParseComponentKind(ck, out _))
            {
                problems.Add(where + ": unknown component_kind " + SchEdit.Quote(ck) + ".");
            }

            return;
        }

        string parent = ObjectEdits.Text(item, "parent") ?? string.Empty;
        string? parentKind = ResolveParentKind(parent, index, refKinds);
        if (parent.Length == 0)
        {
            problems.Add(where + ": a " + kind + " in a .SchLib needs parent (a symbol id or @ref).");
        }
        else if (parentKind == null)
        {
            problems.Add(where + ": parent " + SchEdit.Quote(parent) + " is neither an existing object in this library nor a @ref created in this call.");
        }
        else if (kind == "parameter" ? parentKind is not ("symbol" or "pin") : parentKind != "symbol")
        {
            problems.Add(where + ": a " + kind + " requires a " + (kind == "parameter" ? "symbol or pin" : "symbol") + " parent, not " + parentKind + ".");
        }

        CheckChildCreate(item, kind, where, Unit, problems);
    }

    internal static void CheckChildCreate(JsonElement item, string kind, string where, LengthUnit unit, List<string> problems)
    {
        HashSet<string> given = ObjectEdits.Given(item);
        switch (kind)
        {
            case "pin":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "location", "designator" },
                    new[] { "name", "length", "rotation", "electrical_type", "hidden", "hidden_net_name", "show_name", "show_designator", "part", "description", "color", "symbol_inner", "symbol_outer", "symbol_inner_edge", "symbol_outer_edge" },
                    problems);
                CheckPoint(item, "location", where, unit, problems);
                if (given.Contains("length"))
                {
                    CheckNonNegativeLength(item, "length", where, unit, problems);
                }

                if (ObjectEdits.Number(item, "rotation") is double pinRot && !SchematicHelpers.TryQuarterTurn(pinRot, out _))
                {
                    problems.Add(where + ": pin rotation must be 0, 90, 180 or 270 degrees.");
                }

                if (ObjectEdits.Text(item, "electrical_type") is string elec && !SchLibObjects.TryParsePinElectrical(elec, out _))
                {
                    problems.Add(where + ": unknown electrical_type " + SchEdit.Quote(elec) + ".");
                }

                CheckOptionalColor(item, "color", where, problems);
                foreach (string symField in new[] { "symbol_inner", "symbol_outer", "symbol_inner_edge", "symbol_outer_edge" })
                {
                    if (ObjectEdits.Text(item, symField) is string sym && !SchLibObjects.TryParseIeeeSymbol(sym, out _))
                    {
                        problems.Add(where + ": unknown " + symField + " " + SchEdit.Quote(sym) + ".");
                    }
                }

                break;

            case "rectangle":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "corner1", "corner2" },
                    new[] { "line_width_size", "color", "area_color", "filled", "transparent", "part" }, problems);
                CheckPoint(item, "corner1", where, unit, problems);
                CheckPoint(item, "corner2", where, unit, problems);
                CheckGraphicStyle(item, where, problems);
                break;

            case "rounded_rectangle":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "corner1", "corner2" },
                    new[] { "corner_x_radius", "corner_y_radius", "line_width_size", "color", "area_color", "filled", "transparent", "part" }, problems);
                CheckPoint(item, "corner1", where, unit, problems);
                CheckPoint(item, "corner2", where, unit, problems);
                if (given.Contains("corner_x_radius"))
                {
                    CheckNonNegativeLength(item, "corner_x_radius", where, unit, problems);
                }

                if (given.Contains("corner_y_radius"))
                {
                    CheckNonNegativeLength(item, "corner_y_radius", where, unit, problems);
                }

                CheckGraphicStyle(item, where, problems);
                break;

            case "line":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "start", "end" },
                    new[] { "line_width_size", "color", "part" }, problems);
                CheckPoint(item, "start", where, unit, problems);
                CheckPoint(item, "end", where, unit, problems);
                CheckGraphicStyle(item, where, problems);
                break;

            case "polyline":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "points" },
                    new[] { "line_width_size", "color", "part" }, problems);
                CheckPoints(item, where, unit, minCount: 2, problems);
                CheckGraphicStyle(item, where, problems);
                break;

            case "polygon":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "points" },
                    new[] { "line_width_size", "color", "area_color", "filled", "transparent", "part" }, problems);
                CheckPoints(item, where, unit, minCount: 3, problems);
                CheckGraphicStyle(item, where, problems);
                break;

            case "arc":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "center", "radius", "start_angle", "end_angle" },
                    new[] { "line_width_size", "color", "part" }, problems);
                CheckPoint(item, "center", where, unit, problems);
                CheckPositiveLength(item, "radius", where, unit, problems);
                CheckGraphicStyle(item, where, problems);
                break;

            case "ellipse":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "center", "radius", "secondary_radius" },
                    new[] { "line_width_size", "color", "area_color", "filled", "transparent", "part" }, problems);
                CheckPoint(item, "center", where, unit, problems);
                CheckPositiveLength(item, "radius", where, unit, problems);
                CheckPositiveLength(item, "secondary_radius", where, unit, problems);
                CheckGraphicStyle(item, where, problems);
                break;

            case "text":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "location", "text" },
                    new[] { "rotation", "mirrored", "color", "justification", "part" }, problems);
                CheckPoint(item, "location", where, unit, problems);
                if (ObjectEdits.Number(item, "rotation") is double textRot && !SchematicHelpers.TryQuarterTurn(textRot, out _))
                {
                    problems.Add(where + ": text rotation must be 0, 90, 180 or 270 degrees.");
                }

                if (ObjectEdits.Text(item, "justification") is string just && !SchLibObjects.TryParseJustification(just, out _))
                {
                    problems.Add(where + ": unknown justification " + SchEdit.Quote(just) + ".");
                }

                CheckOptionalColor(item, "color", where, problems);
                break;

            case "parameter":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "name", "value" }, new[] { "hidden", "location" }, problems);
                string paramName = ObjectEdits.Text(item, "name") ?? string.Empty;
                if (paramName.Trim().Length == 0 || paramName.Trim() != paramName || paramName.Any(char.IsControl))
                {
                    problems.Add(where + ": parameter name must be non-empty without leading/trailing spaces or control characters.");
                }

                if (given.Contains("location"))
                {
                    CheckPoint(item, "location", where, unit, problems);
                }

                break;

            case "footprint_link":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "model_name" }, new[] { "library", "description", "is_current" }, problems);
                string modelName = (ObjectEdits.Text(item, "model_name") ?? string.Empty).Trim();
                if (modelName.Length == 0)
                {
                    problems.Add(where + ": footprint_link needs a non-empty model_name.");
                }

                break;

            default:
                problems.Add(where + ": create_objects does not support kind " + SchEdit.Quote(kind) + " in a .SchLib.");
                break;
        }
    }

    private (ISch_BasicContainer Item, string Id, string ParentId) Make(
        ISch_Lib liveLib,
        JsonElement item,
        string kind,
        string where,
        Dictionary<string, Entry> index,
        Dictionary<string, (ISch_BasicContainer Item, string Id, string Kind)> createdRefs,
        Stack<Action> reverts)
    {
        ISch_ServerInterface server = LiveDesign.SchServer;
        if (kind == "symbol")
        {
            var symbol = (ISch_Component)server.SchObjectFactory(TObjectId.eSchComponent, TObjectCreationMode.eCreate_Default);
            string name = ObjectEdits.Text(item, "name")!.Trim();
            symbol.SetState_LibReference(name);
            string designator = SchematicHelpers.NormalizeDesignatorTemplate(ObjectEdits.Text(item, "designator"));
            symbol.GetState_SchDesignator()?.SetState_Text(designator);
            if (ObjectEdits.Text(item, "comment") is string comment)
            {
                symbol.GetState_SchComment()?.SetState_Text(comment);
            }

            if (ObjectEdits.Text(item, "description") is string desc)
            {
                symbol.SetState_ComponentDescription(desc);
            }

            int partCount = item.TryGetProperty("part_count", out JsonElement pc) ? pc.GetInt32() : 1;
            if (partCount > 1)
            {
                symbol.SetState_PartCountNoPart0(partCount);
            }

            symbol.SetState_CurrentPartID(1);
            if (ObjectEdits.Text(item, "component_kind") is string ck && SchLibObjects.TryParseComponentKind(ck, out TComponentKind kindEnum))
            {
                symbol.SetState_ComponentKind(kindEnum);
            }

            liveLib.AddSchComponent(symbol);
            SchEdit.Register(liveLib, symbol);
            reverts.Push(() =>
            {
                liveLib.RemoveSchComponent(symbol);
                SchEdit.Register(liveLib, symbol);
            });
            return (symbol, SchLibObjects.SymbolId(symbol), string.Empty);
        }

        string parentRef = ObjectEdits.Text(item, "parent")!;
        (ISch_BasicContainer ownerContainer, string parentId) = ResolveParent(parentRef, index, createdRefs, where);
        if (kind == "parameter")
        {
            string name = ObjectEdits.Text(item, "name")!;
            string value = ObjectEdits.Text(item, "value")!;
            ISch_Parameter added;
            if (ownerContainer is ISch_Component ownerSym)
            {
                if (!ownerSym.Add_Parameter(name, value, out added) || added == null)
                {
                    throw new OperationException(500, "edit_failed", where + ": Altium did not add parameter " + SchEdit.Quote(name) + ".");
                }
            }
            else if (ownerContainer is ISch_Pin ownerPin)
            {
                if (!ownerPin.Add_Parameter(name, value, out added) || added == null)
                {
                    throw new OperationException(500, "edit_failed", where + ": Altium did not add pin parameter " + SchEdit.Quote(name) + ".");
                }
            }
            else
            {
                throw new OperationException(409, "changes_refused", where + ": invalid parameter parent.");
            }

            added.SetState_Text(value);
            added.SetState_IsHidden(ObjectEdits.Flag(item, "hidden") ?? true);
            if (item.TryGetProperty("location", out JsonElement loc))
            {
                added.SetState_Location(ToLocation(loc, Unit));
            }

            SchEdit.Register(ownerContainer, added);
            reverts.Push(() =>
            {
                if (ownerContainer is ISch_Component s)
                {
                    s.Remove_Parameter(added);
                }
                else if (ownerContainer is ISch_Pin p)
                {
                    p.Remove_Parameter(added);
                }

                SchEdit.Register(ownerContainer, added);
            });
            return (added, added.GetState_UniqueId() ?? string.Empty, parentId);
        }

        var parentComponent = (ISch_Component)ownerContainer;
        if (kind == "footprint_link")
        {
            ISch_Implementation imp = CreateFootprintLink(parentComponent, item, reverts);
            int idx = Math.Max(0, SchLibObjects.FootprintImplementations(parentComponent).IndexOf(imp));
            return (imp, SchLibObjects.ImplementationId(imp, parentId, idx), parentId);
        }

        ISch_GraphicalObject created = CreateSymbolChild(server, parentComponent, item, kind, Unit, reverts);
        return (created, created.GetState_UniqueId() ?? string.Empty, parentId);
    }

    internal static ISch_Implementation CreateFootprintLink(ISch_Component owner, JsonElement item, Stack<Action> reverts)
    {
        ISch_Implementation imp = owner.AddSchImplementation() ??
            throw new OperationException(500, "edit_failed", "Altium did not add footprint implementation.");
        string modelName = ObjectEdits.Text(item, "model_name")!.Trim();
        string libraryLocation = (ObjectEdits.Text(item, "library") ?? string.Empty).Trim();
        string storedLink = libraryLocation.Length > 0 ? System.IO.Path.GetFileName(libraryLocation) : string.Empty;
        string description = ObjectEdits.Text(item, "description") ?? string.Empty;
        bool isCurrent = ObjectEdits.Flag(item, "is_current") ?? (SchLibObjects.FootprintImplementations(owner).Count <= 1);
        imp.SetState_ModelType("PCBLIB");
        imp.SetState_ModelName(modelName);
        imp.SetState_Description(description);
        imp.SetState_IntegratedModel(false);
        imp.SetState_DatabaseModel(false);
        imp.SetState_UseComponentLibrary(false);
        imp.SetState_IsCurrent(isCurrent);
        if (storedLink.Length > 0)
        {
            imp.AddDataFileLink(modelName, storedLink, "PCBLIB");
        }
        else
        {
            imp.AddDataFileLink(modelName, string.Empty, "PCBLIB");
        }

        owner.ValidateImplementationsCurrentState();
        SchEdit.Register(owner, imp);
        reverts.Push(() =>
        {
            owner.RemoveSchImplementation(imp);
            SchEdit.Register(owner, imp);
        });
        return imp;
    }

    /// <summary>
    /// Creates one child pin or body graphic and attaches it to <paramref name="owner"/>.
    /// Reused by both .SchLib authoring and direct in-sheet .SchDoc synthesis.
    /// </summary>
    internal static ISch_GraphicalObject CreateSymbolChild(
        ISch_ServerInterface server,
        ISch_Component owner,
        JsonElement item,
        string kind,
        LengthUnit unit,
        Stack<Action> reverts)
    {
        // Single-part components must own children on Part 1 so Altium renders filled body shapes and updates bounds;
        // multi-part components default omitted part to 0 (shared across all parts).
        int defaultPart = owner.GetState_PartCountNoPart0() <= 1 ? Math.Max(1, owner.GetState_CurrentPartID()) : 0;
        int part = item.TryGetProperty("part", out JsonElement partProp) ? partProp.GetInt32() : defaultPart;
        ISch_GraphicalObject created;
        switch (kind)
        {
            case "pin":
                var pin = (ISch_Pin)server.SchObjectFactory(TObjectId.ePin, TObjectCreationMode.eCreate_Default);
                pin.SetState_Location(ToLocation(item.GetProperty("location"), unit));
                pin.SetState_Designator(ObjectEdits.Text(item, "designator") ?? string.Empty);
                pin.SetState_Name(ObjectEdits.Text(item, "name") ?? string.Empty);
                pin.SetState_PinLength(item.TryGetProperty("length", out JsonElement lenEl)
                    ? Lengths.ToCoord(lenEl.GetDouble(), unit)
                    : DefaultPinLengthCoords);
                int rotDeg = ObjectEdits.Number(item, "rotation") is double r && SchematicHelpers.TryQuarterTurn(r, out int norm) ? norm : 0;
                pin.SetState_Orientation(SchLibObjects.ToRotationBy90(rotDeg));
                if (ObjectEdits.Text(item, "electrical_type") is string elec && SchLibObjects.TryParsePinElectrical(elec, out TPinElectrical elecEnum))
                {
                    pin.SetState_Electrical(elecEnum);
                }
                else
                {
                    pin.SetState_Electrical(TPinElectrical.eElectricPassive);
                }

                pin.SetState_IsHidden(ObjectEdits.Flag(item, "hidden") ?? false);
                if (ObjectEdits.Text(item, "hidden_net_name") is string hiddenNet)
                {
                    pin.SetState_HiddenNetName(hiddenNet);
                }

                pin.SetState_ShowName(ObjectEdits.Flag(item, "show_name") ?? true);
                pin.SetState_ShowDesignator(ObjectEdits.Flag(item, "show_designator") ?? true);
                if (ObjectEdits.Text(item, "description") is string pinDesc)
                {
                    pin.SetState_Description(pinDesc);
                }

                pin.SetState_Color(ParseColorOrDefault(item, "color", DefaultPinColor));
                if (ObjectEdits.Text(item, "symbol_inner") is string si && SchLibObjects.TryParseIeeeSymbol(si, out TIeeeSymbol siVal))
                {
                    pin.SetState_Symbol_Inner(siVal);
                }

                if (ObjectEdits.Text(item, "symbol_outer") is string so && SchLibObjects.TryParseIeeeSymbol(so, out TIeeeSymbol soVal))
                {
                    pin.SetState_Symbol_Outer(soVal);
                }

                if (ObjectEdits.Text(item, "symbol_inner_edge") is string sie && SchLibObjects.TryParseIeeeSymbol(sie, out TIeeeSymbol sieVal))
                {
                    pin.SetState_Symbol_InnerEdge(sieVal);
                }

                if (ObjectEdits.Text(item, "symbol_outer_edge") is string soe && SchLibObjects.TryParseIeeeSymbol(soe, out TIeeeSymbol soeVal))
                {
                    pin.SetState_Symbol_OuterEdge(soeVal);
                }

                created = pin;
                break;

            case "rectangle":
                var rect = (ISch_Rectangle)server.SchObjectFactory(TObjectId.eRectangle, TObjectCreationMode.eCreate_Default);
                TLocation rc1 = ToLocation(item.GetProperty("corner1"), unit);
                TLocation rc2 = ToLocation(item.GetProperty("corner2"), unit);
                rect.SetState_Location(new TLocation { X = Math.Min(rc1.X, rc2.X), Y = Math.Min(rc1.Y, rc2.Y) });
                rect.SetState_Corner(new TLocation { X = Math.Max(rc1.X, rc2.X), Y = Math.Max(rc1.Y, rc2.Y) });
                rect.SetState_LineWidth(ParseLineSizeOrDefault(item, TSize.eSmall));
                rect.SetState_Color(ParseColorOrDefault(item, "color", DefaultBorderColor));
                rect.SetState_AreaColor(ParseColorOrDefault(item, "area_color", DefaultBodyFillColor));
                rect.SetState_IsSolid(ObjectEdits.Flag(item, "filled") ?? true);
                rect.SetState_Transparent(ObjectEdits.Flag(item, "transparent") ?? false);
                created = rect;
                break;

            case "rounded_rectangle":
                var rr = (ISch_RoundRectangle)server.SchObjectFactory(TObjectId.eRoundRectangle, TObjectCreationMode.eCreate_Default);
                TLocation rrc1 = ToLocation(item.GetProperty("corner1"), unit);
                TLocation rrc2 = ToLocation(item.GetProperty("corner2"), unit);
                rr.SetState_Location(new TLocation { X = Math.Min(rrc1.X, rrc2.X), Y = Math.Min(rrc1.Y, rrc2.Y) });
                rr.SetState_Corner(new TLocation { X = Math.Max(rrc1.X, rrc2.X), Y = Math.Max(rrc1.Y, rrc2.Y) });
                int rx = item.TryGetProperty("corner_x_radius", out JsonElement rxEl) ? Lengths.ToCoord(rxEl.GetDouble(), unit) : 100 * Lengths.CoordsPerMil;
                int ry = item.TryGetProperty("corner_y_radius", out JsonElement ryEl) ? Lengths.ToCoord(ryEl.GetDouble(), unit) : rx;
                rr.SetState_CornerXRadius(rx);
                rr.SetState_CornerYRadius(ry);
                rr.SetState_LineWidth(ParseLineSizeOrDefault(item, TSize.eSmall));
                rr.SetState_Color(ParseColorOrDefault(item, "color", DefaultBorderColor));
                rr.SetState_AreaColor(ParseColorOrDefault(item, "area_color", DefaultBodyFillColor));
                rr.SetState_IsSolid(ObjectEdits.Flag(item, "filled") ?? true);
                rr.SetState_Transparent(ObjectEdits.Flag(item, "transparent") ?? false);
                created = rr;
                break;

            case "line":
                var line = (ISch_Line)server.SchObjectFactory(TObjectId.eLine, TObjectCreationMode.eCreate_Default);
                line.SetState_Location(ToLocation(item.GetProperty("start"), unit));
                line.SetState_Corner(ToLocation(item.GetProperty("end"), unit));
                line.SetState_LineWidth(ParseLineSizeOrDefault(item, TSize.eSmall));
                line.SetState_Color(ParseColorOrDefault(item, "color", DefaultBorderColor));
                created = line;
                break;

            case "polyline":
                var poly = (ISch_Polyline)server.SchObjectFactory(TObjectId.ePolyline, TObjectCreationMode.eCreate_Default);
                List<TLocation> pts = ReadPoints(item.GetProperty("points"), unit);
                poly.SetState_VerticesCount(pts.Count);
                for (int idx = 0; idx < pts.Count; idx++)
                {
                    poly.SetState_Vertex(idx + 1, pts[idx]);
                }

                poly.SetState_LineWidth(ParseLineSizeOrDefault(item, TSize.eSmall));
                poly.SetState_Color(ParseColorOrDefault(item, "color", DefaultBorderColor));
                created = poly;
                break;

            case "polygon":
                var polygon = (ISch_Polygon)server.SchObjectFactory(TObjectId.ePolygon, TObjectCreationMode.eCreate_Default);
                List<TLocation> pPts = ReadPoints(item.GetProperty("points"), unit);
                polygon.SetState_VerticesCount(pPts.Count);
                for (int idx = 0; idx < pPts.Count; idx++)
                {
                    polygon.SetState_Vertex(idx + 1, pPts[idx]);
                }

                polygon.SetState_LineWidth(ParseLineSizeOrDefault(item, TSize.eSmall));
                polygon.SetState_Color(ParseColorOrDefault(item, "color", DefaultBorderColor));
                polygon.SetState_AreaColor(ParseColorOrDefault(item, "area_color", DefaultBodyFillColor));
                polygon.SetState_IsSolid(ObjectEdits.Flag(item, "filled") ?? true);
                polygon.SetState_Transparent(ObjectEdits.Flag(item, "transparent") ?? false);
                created = polygon;
                break;

            case "arc":
                var arc = (ISch_Arc)server.SchObjectFactory(TObjectId.eArc, TObjectCreationMode.eCreate_Default);
                arc.SetState_Location(ToLocation(item.GetProperty("center"), unit));
                arc.SetState_Radius(Lengths.ToCoord(item.GetProperty("radius").GetDouble(), unit));
                arc.SetState_StartAngle(item.GetProperty("start_angle").GetDouble());
                arc.SetState_EndAngle(item.GetProperty("end_angle").GetDouble());
                arc.SetState_LineWidth(ParseLineSizeOrDefault(item, TSize.eSmall));
                arc.SetState_Color(ParseColorOrDefault(item, "color", DefaultBorderColor));
                created = arc;
                break;

            case "ellipse":
                var ellipse = (ISch_Ellipse)server.SchObjectFactory(TObjectId.eEllipse, TObjectCreationMode.eCreate_Default);
                ellipse.SetState_Location(ToLocation(item.GetProperty("center"), unit));
                ellipse.SetState_Radius(Lengths.ToCoord(item.GetProperty("radius").GetDouble(), unit));
                ellipse.SetState_SecondaryRadius(Lengths.ToCoord(item.GetProperty("secondary_radius").GetDouble(), unit));
                ellipse.SetState_LineWidth(ParseLineSizeOrDefault(item, TSize.eSmall));
                ellipse.SetState_Color(ParseColorOrDefault(item, "color", DefaultBorderColor));
                ellipse.SetState_AreaColor(ParseColorOrDefault(item, "area_color", DefaultBodyFillColor));
                ellipse.SetState_IsSolid(ObjectEdits.Flag(item, "filled") ?? true);
                ellipse.SetState_Transparent(ObjectEdits.Flag(item, "transparent") ?? false);
                created = ellipse;
                break;

            default: // "text"
                var label = (ISch_Label)server.SchObjectFactory(TObjectId.eLabel, TObjectCreationMode.eCreate_Default);
                label.SetState_Location(ToLocation(item.GetProperty("location"), unit));
                label.SetState_Text(ObjectEdits.Text(item, "text") ?? string.Empty);
                int textRot = ObjectEdits.Number(item, "rotation") is double tr && SchematicHelpers.TryQuarterTurn(tr, out int tn) ? tn : 0;
                label.SetState_Orientation(SchLibObjects.ToRotationBy90(textRot));
                label.SetState_IsMirrored(ObjectEdits.Flag(item, "mirrored") ?? false);
                label.SetState_Color(ParseColorOrDefault(item, "color", DefaultBorderColor));
                if (ObjectEdits.Text(item, "justification") is string j && SchLibObjects.TryParseJustification(j, out TTextJustification jEnum))
                {
                    label.SetState_Justification(jEnum);
                }

                created = label;
                break;
        }

        created.SetState_OwnerPartId(part);
        created.SetState_OwnerPartDisplayMode(0);
        owner.AddSchObject(created);
        // Classic Altium Z-order rule: filled body shapes must sit behind pins so they never cover pin names or hotspots.
        // Re-appending existing pins after a newly added body shape moves them to the front of Altium's container draw list.
        if (kind is "rectangle" or "rounded_rectangle" or "polygon" or "ellipse")
        {
            MovePinsToFront(owner);
        }

        SchEdit.Register(owner, created);
        reverts.Push(() =>
        {
            owner.RemoveSchObject(created);
            SchEdit.Register(owner, created);
        });
        return created;
    }

    private static void MovePinsToFront(ISch_Component owner)
    {
        var pins = new List<ISch_Pin>();
        ISch_Iterator? iter = owner.SchIterator_Create();
        if (iter == null)
        {
            return;
        }

        try
        {
            TObjectSet pinFilter = new TObjectSet(TObjectId.ePin);
            iter.AddFilter_ObjectSet(ref pinFilter);
            for (ISch_BasicContainer? obj = iter.FirstSchObject(); obj != null; obj = iter.NextSchObject())
            {
                if (obj is ISch_Pin pin)
                {
                    pins.Add(pin);
                }
            }
        }
        finally
        {
            owner.SchIterator_Destroy(ref iter);
        }

        foreach (ISch_Pin pin in pins)
        {
            owner.RemoveSchObject(pin);
            owner.AddSchObject(pin);
        }
    }

    // -----------------------------------------------------------------------
    // update_objects
    // -----------------------------------------------------------------------

    public EditResult Update(List<JsonElement> changes, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, Entry> index = Index(library);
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
                problems.Add(where + ": the library has no object with id " + id + ".");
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

        IServerDocument server = OpenLibDocument(client, Path);
        ISch_Lib liveLib = LiveDesign.RequireSchLib(client, Path, load: false).Library;
        index = Index(liveLib);
        ISch_RobotManager robots = LiveDesign.SchServer.GetState_RobotManager();
        var updatedEntries = new List<Entry>();

        Run(liveLib, "update_objects", reverts =>
        {
            // Apply symbol updates before child updates; within each change unlock first and lock last.
            foreach (JsonElement change in changes.OrderBy(c => index.TryGetValue(ObjectEdits.Text(c, "id") ?? string.Empty, out Entry? e) && e.Parent.Length > 0 ? 1 : 0))
            {
                string id = ObjectEdits.Text(change, "id")!;
                if (!index.TryGetValue(id, out Entry? entry))
                {
                    throw new OperationException(409, "changes_refused", id + " is gone.");
                }

                JsonElement set = change.GetProperty("set");
                foreach (JsonProperty field in set.EnumerateObject().OrderBy(f => f.Name == "locked" ? (f.Value.ValueKind == JsonValueKind.False ? 0 : 2) : 1))
                {
                    ApplyUpdate(entry, field, robots, reverts);
                }

                updatedEntries.Add(entry);
            }
        });

        server.SetModified(true);
        result.Updated.AddRange(updatedEntries.Select(ReadEntry));
        return result;
    }

    private void CheckUpdate(JsonElement change, string where, Entry entry, List<string> problems)
    {
        string[] allowed = AllowedUpdateFields(entry.Kind);
        if (allowed.Length == 0)
        {
            problems.Add(where + ": update_objects does not support updating " + entry.Kind + ".");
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

        bool unlocking = set.TryGetProperty("locked", out JsonElement lockVal) && lockVal.ValueKind == JsonValueKind.False;
        if (!unlocking && entry.Item is ISch_GraphicalObject lockedGraphic && lockedGraphic.GetState_GraphicallyLocked())
        {
            problems.Add(where + ": the " + entry.Kind + " is locked.");
        }

        foreach (JsonProperty field in set.EnumerateObject())
        {
            if (!allowed.Contains(field.Name))
            {
                problems.Add(where + ": " + field.Name + " cannot be changed on a " + entry.Kind + ".");
                continue;
            }

            if (expect.TryGetProperty(field.Name, out JsonElement expected))
            {
                string current = CurrentFieldToken(entry, field.Name);
                if (!TryJsonToken(expected, field.Name, where + ".expect." + field.Name, problems, out string wanted))
                {
                    continue;
                }

                if (field.Name is "symbol_inner" or "symbol_outer" or "symbol_inner_edge" or "symbol_outer_edge")
                {
                    wanted = wanted.Length == 0 ? "NONE" : SchematicHelpers.CanonicalIeeeSymbol(wanted);
                }

                bool matches = field.Name is "color" or "area_color" or "name_color" or "designator_color"
                    ? string.Equals(current, wanted, StringComparison.OrdinalIgnoreCase)
                    : string.Equals(current, wanted, StringComparison.Ordinal);
                if (!matches)
                {
                    problems.Add(where + ": " + field.Name + " is " + current + ", not the expected " + wanted + ".");
                }
            }

            ValidateUpdateFieldValue(entry, field, set, where, problems);
        }
    }

    private static string[] AllowedUpdateFields(string kind) => kind switch
    {
        "symbol" => new[] { "name", "designator", "comment", "description", "part_count", "component_kind", "locked" },
        "pin" => new[]
        {
            "location", "length", "rotation", "name", "designator", "electrical_type", "hidden", "hidden_net_name",
            "show_name", "show_designator", "part", "description", "color", "locked",
            "symbol_inner", "symbol_outer", "symbol_inner_edge", "symbol_outer_edge",
            "name_font_name", "name_font_size", "name_font_bold", "name_font_italic", "name_color",
            "designator_font_name", "designator_font_size", "designator_font_bold", "designator_font_italic", "designator_color",
            "defined_functions", "selected_functions",
        },
        "rectangle" => new[] { "corner1", "corner2", "line_width_size", "color", "area_color", "filled", "transparent", "part", "locked" },
        "rounded_rectangle" => new[] { "corner1", "corner2", "corner_x_radius", "corner_y_radius", "line_width_size", "color", "area_color", "filled", "transparent", "part", "locked" },
        "line" => new[] { "start", "end", "line_width_size", "color", "part", "locked" },
        "polyline" => new[] { "points", "line_width_size", "color", "part", "locked" },
        "polygon" => new[] { "points", "line_width_size", "color", "area_color", "filled", "transparent", "part", "locked" },
        "arc" => new[] { "center", "radius", "start_angle", "end_angle", "line_width_size", "color", "part", "locked" },
        "ellipse" => new[] { "center", "radius", "secondary_radius", "line_width_size", "color", "area_color", "filled", "transparent", "part", "locked" },
        "text" => new[] { "location", "text", "rotation", "mirrored", "color", "justification", "part", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
        "parameter" => new[] { "value", "hidden", "location", "rotation", "color", "justification", "autoposition", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
        "footprint_link" => new[] { "model_name", "library", "description", "is_current" },
        _ => Array.Empty<string>(),
    };

    private void ValidateUpdateFieldValue(Entry entry, JsonProperty field, JsonElement set, string where, List<string> problems)
    {
        string kind = entry.Kind;
        switch (field.Name)
        {
            case "location":
            case "start":
            case "end":
            case "center":
            case "corner1":
            case "corner2":
                _ = TryParseLocation(field.Value, where + "." + field.Name, problems, out _);
                if (kind == "line" && field.Name is "start" or "end" && entry.Item is ISch_Line line)
                {
                    TLocation effStart = set.TryGetProperty("start", out JsonElement sEl) && TryParseLocation(sEl, string.Empty, new List<string>(), out TLocation ps) ? ps : line.GetState_Location();
                    TLocation effEnd = set.TryGetProperty("end", out JsonElement eEl) && TryParseLocation(eEl, string.Empty, new List<string>(), out TLocation pe) ? pe : line.GetState_Corner();
                    if (field.Name == "start" && effStart.X == effEnd.X && effStart.Y == effEnd.Y)
                    {
                        problems.Add(where + ": line start and end must be distinct points.");
                    }
                }

                break;
            case "points":
                if (field.Value.ValueKind != JsonValueKind.Array)
                {
                    problems.Add(where + ": points must be an array of {x, y} points.");
                    break;
                }

                int minPts = kind == "polygon" ? 3 : 2;
                int ptCount = 0;
                foreach (JsonElement pt in field.Value.EnumerateArray())
                {
                    _ = TryParseLocation(pt, where + ".points[" + ptCount + "]", problems, out _);
                    ptCount++;
                }

                if (ptCount < minPts || ptCount > 10000)
                {
                    problems.Add(where + ": " + kind + " points must have between " + minPts + " and 10000 vertices.");
                }

                break;
            case "radius":
            case "secondary_radius":
                CheckCoordLength(field.Value, where + "." + field.Name, allowZero: false, problems);
                break;
            case "length":
            case "corner_x_radius":
            case "corner_y_radius":
                CheckCoordLength(field.Value, where + "." + field.Name, allowZero: true, problems);
                break;
            case "part":
                if (field.Value.ValueKind != JsonValueKind.Number || !field.Value.TryGetInt32(out int partVal) || partVal < 0)
                {
                    problems.Add(where + ": part must be a non-negative integer.");
                }

                break;
            case "part_count":
                if (field.Value.ValueKind != JsonValueKind.Number || !field.Value.TryGetInt32(out int pcVal) || pcVal < 1)
                {
                    problems.Add(where + ": part_count must be an integer >= 1.");
                }

                break;
            case "font_size":
            case "name_font_size":
            case "designator_font_size":
                if (field.Value.ValueKind != JsonValueKind.Number || !field.Value.TryGetInt32(out int fsVal) || fsVal < 1)
                {
                    problems.Add(where + ": " + field.Name + " must be an integer >= 1.");
                }

                break;
            case "rotation":
                if (field.Value.ValueKind != JsonValueKind.Number || !SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out _))
                {
                    problems.Add(where + ": rotation must be 0, 90, 180 or 270 degrees.");
                }

                break;
            case "electrical_type":
                if (field.Value.ValueKind != JsonValueKind.String || !SchLibObjects.TryParsePinElectrical(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown electrical_type.");
                }

                break;
            case "component_kind":
                if (field.Value.ValueKind != JsonValueKind.String || !SchLibObjects.TryParseComponentKind(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown component_kind.");
                }

                break;
            case "line_width_size":
                if (field.Value.ValueKind != JsonValueKind.String || !SchLibObjects.TryParseLineWidthSize(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown line_width_size.");
                }

                break;
            case "justification":
                if (field.Value.ValueKind != JsonValueKind.String || !SchLibObjects.TryParseJustification(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown justification.");
                }

                break;
            case "color":
            case "area_color":
            case "name_color":
            case "designator_color":
                if (field.Value.ValueKind != JsonValueKind.String || !AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": " + field.Name + " must be a #RRGGBB hex color.");
                }

                break;
            case "symbol_inner":
            case "symbol_outer":
            case "symbol_inner_edge":
            case "symbol_outer_edge":
                if (field.Value.ValueKind != JsonValueKind.String || !SchLibObjects.TryParseIeeeSymbol(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown " + field.Name + " " + SchEdit.Quote(field.Value.ValueKind == JsonValueKind.String ? field.Value.GetString() ?? string.Empty : string.Empty) + ".");
                }

                break;
            case "model_name":
                if (field.Value.ValueKind != JsonValueKind.String || string.IsNullOrWhiteSpace(field.Value.GetString()) || (field.Value.GetString() ?? string.Empty).Any(char.IsControl))
                {
                    problems.Add(where + ": model_name must be a non-empty single-line string.");
                }

                break;
            case "name":
                if (kind == "symbol")
                {
                    string newName = (field.Value.ValueKind == JsonValueKind.String ? field.Value.GetString() ?? string.Empty : string.Empty).Trim();
                    if (newName.Length == 0 || newName.Any(char.IsControl))
                    {
                        problems.Add(where + ": symbol name must be a non-empty single-line string.");
                    }
                    else if (library.GetState_SchComponentByLibRef(newName) != null)
                    {
                        problems.Add(where + ": another symbol is already named " + SchEdit.Quote(newName) + ".");
                    }
                }

                break;
        }
    }

    private bool TryParseLocation(JsonElement el, string where, List<string> problems, out TLocation loc)
    {
        loc = default;
        if (el.ValueKind != JsonValueKind.Object ||
            !el.TryGetProperty("x", out JsonElement xEl) || xEl.ValueKind != JsonValueKind.Number ||
            !el.TryGetProperty("y", out JsonElement yEl) || yEl.ValueKind != JsonValueKind.Number)
        {
            if (where.Length > 0) problems.Add(where + " must be a point {x, y}.");
            return false;
        }

        double xv = xEl.GetDouble(), yv = yEl.GetDouble();
        if (!double.IsFinite(xv) || !double.IsFinite(yv))
        {
            if (where.Length > 0) problems.Add(where + " must have finite coordinates.");
            return false;
        }

        try
        {
            loc = new TLocation { X = Lengths.ToCoord(xv, Unit), Y = Lengths.ToCoord(yv, Unit) };
            return true;
        }
        catch (OverflowException exception)
        {
            if (where.Length > 0) problems.Add(where + ": " + exception.Message);
            return false;
        }
    }

    private void CheckCoordLength(JsonElement el, string where, bool allowZero, List<string> problems)
    {
        if (el.ValueKind != JsonValueKind.Number || !double.IsFinite(el.GetDouble()))
        {
            problems.Add(where + " must be a finite number.");
            return;
        }

        try
        {
            int coord = Lengths.ToCoord(el.GetDouble(), Unit);
            if (allowZero ? coord < 0 : coord <= 0)
            {
                problems.Add(where + (allowZero ? " must be >= 0." : " must be positive."));
            }
        }
        catch (OverflowException exception)
        {
            problems.Add(where + ": " + exception.Message);
        }
    }

    private string CurrentFieldToken(Entry entry, string field)
    {
        if (field == "locked" && entry.Item is ISch_GraphicalObject lockedGraphic)
        {
            return BoolToken(lockedGraphic.GetState_GraphicallyLocked());
        }

        return entry.Item switch
        {
            ISch_Component sym => field switch
            {
                "name" => sym.GetState_LibReference() ?? string.Empty,
                "designator" => sym.GetState_SchDesignator()?.GetState_Text() ?? string.Empty,
                "comment" => sym.GetState_SchComment()?.GetState_Text() ?? string.Empty,
                "description" => sym.GetState_ComponentDescription() ?? string.Empty,
                "part_count" => Math.Max(1, sym.GetState_PartCountNoPart0()).ToString(CultureInfo.InvariantCulture),
                "component_kind" => SchematicHelpers.CanonicalComponentKind(sym.GetState_ComponentKind().ToString()),
                _ => string.Empty,
            },
            ISch_Pin pin => field switch
            {
                "location" => PointToken(pin.GetState_Location()),
                "length" => LengthToken(pin.GetState_PinLength()),
                "rotation" => ((int)pin.GetState_Orientation() * 90).ToString(CultureInfo.InvariantCulture),
                "name" => pin.GetState_Name() ?? string.Empty,
                "designator" => pin.GetState_Designator() ?? string.Empty,
                "electrical_type" => AltiumNames.CanonicalPinElectrical(pin.GetState_Electrical().ToString()),
                "hidden" => BoolToken(pin.GetState_IsHidden()),
                "hidden_net_name" => pin.GetState_HiddenNetName() ?? string.Empty,
                "show_name" => BoolToken(pin.GetState_ShowName()),
                "show_designator" => BoolToken(pin.GetState_ShowDesignator()),
                "part" => pin.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
                "description" => pin.GetState_Description() ?? string.Empty,
                "color" => AltiumNames.ColorHexFromAltium(pin.GetState_Color()),
                "symbol_inner" => SchematicHelpers.CanonicalIeeeSymbol(pin.GetState_Symbol_Inner().ToString()),
                "symbol_outer" => SchematicHelpers.CanonicalIeeeSymbol(pin.GetState_Symbol_Outer().ToString()),
                "symbol_inner_edge" => SchematicHelpers.CanonicalIeeeSymbol(pin.GetState_Symbol_InnerEdge().ToString()),
                "symbol_outer_edge" => SchematicHelpers.CanonicalIeeeSymbol(pin.GetState_Symbol_OuterEdge().ToString()),
                _ => SchFontHelpers.CurrentPinPresentationToken(pin, field),
            },
        ISch_Parameter param => field switch
        {
            "value" => param.GetState_Text() ?? string.Empty,
            "hidden" => BoolToken(param.GetState_IsHidden()),
            "location" => PointToken(param.GetState_Location()),
            "rotation" => ((int)param.GetState_Orientation() * 90).ToString(CultureInfo.InvariantCulture),
            "color" => AltiumNames.ColorHexFromAltium(param.GetState_Color()),
            "justification" => SchematicHelpers.CanonicalJustification(param.GetState_Justification().ToString()),
            "autoposition" => BoolToken(param.GetState_Autoposition()),
            _ when SchFontHelpers.IsFontField(field) => SchFontHelpers.CurrentFontToken(param.GetState_FontId(), field),
            _ => string.Empty,
        },
        ISch_Implementation imp => field switch
        {
            "model_name" => imp.GetState_ModelName() ?? string.Empty,
            "library" => imp.GetState_DatafileLinkCount() > 0 ? imp.GetState_SchDatafileLink(0)?.GetState_Location() ?? string.Empty : string.Empty,
            "description" => imp.GetState_Description() ?? string.Empty,
            "is_current" => BoolToken(imp.GetState_IsCurrent()),
            _ => string.Empty,
        },
        ISch_RoundRectangle rr => field switch
        {
            "corner1" => PointToken(rr.GetState_Location()),
            "corner2" => PointToken(rr.GetState_Corner()),
            "corner_x_radius" => LengthToken(rr.GetState_CornerXRadius()),
            "corner_y_radius" => LengthToken(rr.GetState_CornerYRadius()),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(rr.GetState_LineWidth().ToString()),
            "color" => AltiumNames.ColorHexFromAltium(rr.GetState_Color()),
            "area_color" => AltiumNames.ColorHexFromAltium(rr.GetState_AreaColor()),
            "filled" => BoolToken(rr.GetState_IsSolid()),
            "transparent" => BoolToken(rr.GetState_Transparent()),
            "part" => rr.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
            _ => string.Empty,
        },
        ISch_Rectangle rect => field switch
        {
            "corner1" => PointToken(rect.GetState_Location()),
            "corner2" => PointToken(rect.GetState_Corner()),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(rect.GetState_LineWidth().ToString()),
            "color" => AltiumNames.ColorHexFromAltium(rect.GetState_Color()),
            "area_color" => AltiumNames.ColorHexFromAltium(rect.GetState_AreaColor()),
            "filled" => BoolToken(rect.GetState_IsSolid()),
            "transparent" => BoolToken(rect.GetState_Transparent()),
            "part" => rect.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
            _ => string.Empty,
        },
        ISch_Line line => field switch
        {
            "start" => PointToken(line.GetState_Location()),
            "end" => PointToken(line.GetState_Corner()),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(line.GetState_LineWidth().ToString()),
            "color" => AltiumNames.ColorHexFromAltium(line.GetState_Color()),
            "part" => line.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
            _ => string.Empty,
        },
        ISch_Polyline poly => field switch
        {
            "points" => PointsToken(Enumerable.Range(1, poly.GetState_VerticesCount()).Select(poly.GetState_Vertex)),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(poly.GetState_LineWidth().ToString()),
            "color" => AltiumNames.ColorHexFromAltium(poly.GetState_Color()),
            "part" => poly.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
            _ => string.Empty,
        },
        ISch_Polygon polygon => field switch
        {
            "points" => PointsToken(Enumerable.Range(1, polygon.GetState_VerticesCount()).Select(polygon.GetState_Vertex)),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(polygon.GetState_LineWidth().ToString()),
            "color" => AltiumNames.ColorHexFromAltium(polygon.GetState_Color()),
            "area_color" => AltiumNames.ColorHexFromAltium(polygon.GetState_AreaColor()),
            "filled" => BoolToken(polygon.GetState_IsSolid()),
            "transparent" => BoolToken(polygon.GetState_Transparent()),
            "part" => polygon.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
            _ => string.Empty,
        },
        ISch_Arc arc => field switch
        {
            "center" => PointToken(arc.GetState_Location()),
            "radius" => LengthToken(arc.GetState_Radius()),
            "start_angle" => arc.GetState_StartAngle().ToString("G17", CultureInfo.InvariantCulture),
            "end_angle" => arc.GetState_EndAngle().ToString("G17", CultureInfo.InvariantCulture),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(arc.GetState_LineWidth().ToString()),
            "color" => AltiumNames.ColorHexFromAltium(arc.GetState_Color()),
            "part" => arc.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
            _ => string.Empty,
        },
        ISch_Ellipse ell => field switch
        {
            "center" => PointToken(ell.GetState_Location()),
            "radius" => LengthToken(ell.GetState_Radius()),
            "secondary_radius" => LengthToken(ell.GetState_SecondaryRadius()),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(ell.GetState_LineWidth().ToString()),
            "color" => AltiumNames.ColorHexFromAltium(ell.GetState_Color()),
            "area_color" => AltiumNames.ColorHexFromAltium(ell.GetState_AreaColor()),
            "filled" => BoolToken(ell.GetState_IsSolid()),
            "transparent" => BoolToken(ell.GetState_Transparent()),
            "part" => ell.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
            _ => string.Empty,
        },
        ISch_Label label => field switch
        {
            "location" => PointToken(label.GetState_Location()),
            "text" => label.GetState_Text() ?? string.Empty,
            "rotation" => ((int)label.GetState_Orientation() * 90).ToString(CultureInfo.InvariantCulture),
            "mirrored" => BoolToken(label.GetState_IsMirrored()),
            "color" => AltiumNames.ColorHexFromAltium(label.GetState_Color()),
            "justification" => SchematicHelpers.CanonicalJustification(label.GetState_Justification().ToString()),
            "part" => label.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
            _ when SchFontHelpers.IsFontField(field) => SchFontHelpers.CurrentFontToken(label.GetState_FontId(), field),
            _ => string.Empty,
        },
        _ => string.Empty,
        };
    }

    private void ApplyUpdate(Entry entry, JsonProperty field, ISch_RobotManager robots, Stack<Action> reverts)
    {
        ISch_BasicContainer item = entry.Item;
        Action apply;
        Action revert;
        switch (item)
        {
            case ISch_Component sym:
                switch (field.Name)
                {
                    case "name":
                        string oldName = sym.GetState_LibReference() ?? string.Empty;
                        string newName = field.Value.GetString()!.Trim();
                        apply = () => sym.SetState_LibReference(newName);
                        revert = () => sym.SetState_LibReference(oldName);
                        break;
                    case "designator":
                        ISch_Designator des = sym.GetState_SchDesignator();
                        string oldDes = des?.GetState_Text() ?? string.Empty;
                        string newDes = SchematicHelpers.NormalizeDesignatorTemplate(field.Value.GetString());
                        apply = () => des?.SetState_Text(newDes);
                        revert = () => des?.SetState_Text(oldDes);
                        break;
                    case "comment":
                        ISch_Parameter com = sym.GetState_SchComment();
                        string oldCom = com?.GetState_Text() ?? string.Empty;
                        string newCom = field.Value.GetString() ?? string.Empty;
                        apply = () => com?.SetState_Text(newCom);
                        revert = () => com?.SetState_Text(oldCom);
                        break;
                    case "description":
                        string oldDesc = sym.GetState_ComponentDescription() ?? string.Empty;
                        string newDesc = field.Value.GetString() ?? string.Empty;
                        apply = () => sym.SetState_ComponentDescription(newDesc);
                        revert = () => sym.SetState_ComponentDescription(oldDesc);
                        break;
                    case "part_count":
                        int oldPc = sym.GetState_PartCountNoPart0();
                        int newPc = field.Value.GetInt32();
                        apply = () => sym.SetState_PartCountNoPart0(newPc);
                        revert = () => sym.SetState_PartCountNoPart0(oldPc);
                        break;
                    case "locked":
                        (apply, revert) = MutateBool(sym.GetState_GraphicallyLocked(), field.Value.GetBoolean(), sym.SetState_GraphicallyLocked);
                        break;
                    default: // component_kind
                        TComponentKind oldCk = sym.GetState_ComponentKind();
                        SchLibObjects.TryParseComponentKind(field.Value.GetString(), out TComponentKind newCk);
                        apply = () => sym.SetState_ComponentKind(newCk);
                        revert = () => sym.SetState_ComponentKind(oldCk);
                        break;
                }

                break;

            case ISch_Implementation imp:
                string oldModel = imp.GetState_ModelName() ?? string.Empty;
                string oldLib = imp.GetState_DatafileLinkCount() > 0 ? imp.GetState_SchDatafileLink(0)?.GetState_Location() ?? string.Empty : string.Empty;
                string oldImpDesc = imp.GetState_Description() ?? string.Empty;
                bool oldCur = imp.GetState_IsCurrent();
                switch (field.Name)
                {
                    case "model_name":
                        string newModel = field.Value.GetString()!.Trim();
                        apply = () =>
                        {
                            imp.SetState_ModelName(newModel);
                            imp.ClearAllDatafileLinks();
                            imp.AddDataFileLink(newModel, oldLib, "PCBLIB");
                        };
                        revert = () =>
                        {
                            imp.SetState_ModelName(oldModel);
                            imp.ClearAllDatafileLinks();
                            imp.AddDataFileLink(oldModel, oldLib, "PCBLIB");
                        };
                        break;
                    case "library":
                        string newLib = field.Value.GetString() ?? string.Empty;
                        apply = () =>
                        {
                            imp.ClearAllDatafileLinks();
                            imp.AddDataFileLink(oldModel, newLib, "PCBLIB");
                            imp.SetState_UseComponentLibrary(newLib.Length == 0);
                        };
                        revert = () =>
                        {
                            imp.ClearAllDatafileLinks();
                            imp.AddDataFileLink(oldModel, oldLib, "PCBLIB");
                            imp.SetState_UseComponentLibrary(oldLib.Length == 0);
                        };
                        break;
                    case "description":
                        string newImpDesc = field.Value.GetString() ?? string.Empty;
                        apply = () => imp.SetState_Description(newImpDesc);
                        revert = () => imp.SetState_Description(oldImpDesc);
                        break;
                    default: // is_current
                        bool newCur = field.Value.GetBoolean();
                        apply = () =>
                        {
                            imp.SetState_IsCurrent(newCur);
                            entry.OwnerSymbol?.ValidateImplementationsCurrentState();
                        };
                        revert = () =>
                        {
                            imp.SetState_IsCurrent(oldCur);
                            entry.OwnerSymbol?.ValidateImplementationsCurrentState();
                        };
                        break;
                }

                break;

            default:
                (apply, revert) = BuildChildMutation(item, field, Unit);
                break;
        }

        Modify(robots, item, apply);
        reverts.Push(() => Modify(robots, item, revert));
    }

    internal static (Action Apply, Action Revert) BuildChildMutation(ISch_BasicContainer item, JsonProperty field, LengthUnit unit)
    {
        if (field.Name == "locked" && item is ISch_GraphicalObject lockedGraphic)
        {
            return MutateBool(lockedGraphic.GetState_GraphicallyLocked(), field.Value.GetBoolean(), lockedGraphic.SetState_GraphicallyLocked);
        }

        switch (item)
        {
            case ISch_Pin pin:
                switch (field.Name)
                {
                    case "location":
                        TLocation oldLoc = pin.GetState_Location();
                        TLocation newLoc = ToLocation(field.Value, unit);
                        return (() => pin.SetState_Location(newLoc), () => pin.SetState_Location(oldLoc));
                    case "length":
                        int oldLen = pin.GetState_PinLength();
                        int newLen = Lengths.ToCoord(field.Value.GetDouble(), unit);
                        return (() => pin.SetState_PinLength(newLen), () => pin.SetState_PinLength(oldLen));
                    case "rotation":
                        TRotationBy90 oldRot = pin.GetState_Orientation();
                        SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out int normRot);
                        TRotationBy90 newRot = SchLibObjects.ToRotationBy90(normRot);
                        return (() => pin.SetState_Orientation(newRot), () => pin.SetState_Orientation(oldRot));
                    case "name":
                        string oldName = pin.GetState_Name() ?? string.Empty;
                        string newName = field.Value.GetString() ?? string.Empty;
                        return (() => pin.SetState_Name(newName), () => pin.SetState_Name(oldName));
                    case "designator":
                        string oldDes = pin.GetState_Designator() ?? string.Empty;
                        string newDes = field.Value.GetString() ?? string.Empty;
                        return (() => pin.SetState_Designator(newDes), () => pin.SetState_Designator(oldDes));
                    case "electrical_type":
                        TPinElectrical oldElec = pin.GetState_Electrical();
                        SchLibObjects.TryParsePinElectrical(field.Value.GetString(), out TPinElectrical newElec);
                        return (() => pin.SetState_Electrical(newElec), () => pin.SetState_Electrical(oldElec));
                    case "hidden":
                        bool oldH = pin.GetState_IsHidden();
                        bool newH = field.Value.GetBoolean();
                        return (() => pin.SetState_IsHidden(newH), () => pin.SetState_IsHidden(oldH));
                    case "hidden_net_name":
                        string oldHn = pin.GetState_HiddenNetName() ?? string.Empty;
                        string newHn = field.Value.GetString() ?? string.Empty;
                        return (() => pin.SetState_HiddenNetName(newHn), () => pin.SetState_HiddenNetName(oldHn));
                    case "show_name":
                        bool oldSn = pin.GetState_ShowName();
                        bool newSn = field.Value.GetBoolean();
                        return (() => pin.SetState_ShowName(newSn), () => pin.SetState_ShowName(oldSn));
                    case "show_designator":
                        bool oldSd = pin.GetState_ShowDesignator();
                        bool newSd = field.Value.GetBoolean();
                        return (() => pin.SetState_ShowDesignator(newSd), () => pin.SetState_ShowDesignator(oldSd));
                    case "part":
                        int oldPart = pin.GetState_OwnerPartId();
                        int newPart = field.Value.GetInt32();
                        return (() => pin.SetState_OwnerPartId(newPart), () => pin.SetState_OwnerPartId(oldPart));
                    case "description":
                        string oldDesc = pin.GetState_Description() ?? string.Empty;
                        string newDesc = field.Value.GetString() ?? string.Empty;
                        return (() => pin.SetState_Description(newDesc), () => pin.SetState_Description(oldDesc));
                    case "color":
                        uint oldCol = pin.GetState_Color();
                        AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out uint newCol);
                        return (() => pin.SetState_Color(newCol), () => pin.SetState_Color(oldCol));
                    case "symbol_inner":
                        TIeeeSymbol oldSi = pin.GetState_Symbol_Inner();
                        SchLibObjects.TryParseIeeeSymbol(field.Value.GetString(), out TIeeeSymbol newSi);
                        return (() => pin.SetState_Symbol_Inner(newSi), () => pin.SetState_Symbol_Inner(oldSi));
                    case "symbol_outer":
                        TIeeeSymbol oldSo = pin.GetState_Symbol_Outer();
                        SchLibObjects.TryParseIeeeSymbol(field.Value.GetString(), out TIeeeSymbol newSo);
                        return (() => pin.SetState_Symbol_Outer(newSo), () => pin.SetState_Symbol_Outer(oldSo));
                    case "symbol_inner_edge":
                        TIeeeSymbol oldSie = pin.GetState_Symbol_InnerEdge();
                        SchLibObjects.TryParseIeeeSymbol(field.Value.GetString(), out TIeeeSymbol newSie);
                        return (() => pin.SetState_Symbol_InnerEdge(newSie), () => pin.SetState_Symbol_InnerEdge(oldSie));
                    case "symbol_outer_edge":
                        TIeeeSymbol oldSoe = pin.GetState_Symbol_OuterEdge();
                        SchLibObjects.TryParseIeeeSymbol(field.Value.GetString(), out TIeeeSymbol newSoe);
                        return (() => pin.SetState_Symbol_OuterEdge(newSoe), () => pin.SetState_Symbol_OuterEdge(oldSoe));
                    default:
                        if (SchFontHelpers.TryBuildPinPresentationMutation(pin, field, out Action pinApply, out Action pinRevert))
                        {
                            return (pinApply, pinRevert);
                        }

                        throw new OperationException(409, "changes_refused", "Unsupported pin field: " + field.Name);
                }

            case ISch_Parameter param:
                if (SchFontHelpers.IsFontField(field.Name))
                {
                    return SchFontHelpers.BuildFontMutation(
                        param,
                        param.GetState_FontId,
                        param.SetState_FontId,
                        field.Name,
                        field.Value);
                }

                switch (field.Name)
                {
                    case "value":
                        string oldVal = param.GetState_Text() ?? string.Empty;
                        string newVal = field.Value.GetString() ?? string.Empty;
                        return (() => param.SetState_Text(newVal), () => param.SetState_Text(oldVal));
                    case "hidden":
                        bool oldH = param.GetState_IsHidden();
                        bool newH = field.Value.GetBoolean();
                        return (() => param.SetState_IsHidden(newH), () => param.SetState_IsHidden(oldH));
                    case "rotation":
                        TRotationBy90 oldPr = param.GetState_Orientation();
                        SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out int newPrDeg);
                        TRotationBy90 newPr = SchLibObjects.ToRotationBy90(newPrDeg);
                        return (() => param.SetState_Orientation(newPr), () => param.SetState_Orientation(oldPr));
                    case "color":
                        return MutateColor(param.GetState_Color(), field.Value.GetString(), param.SetState_Color);
                    case "justification":
                        TTextJustification oldPj = param.GetState_Justification();
                        SchLibObjects.TryParseJustification(field.Value.GetString(), out TTextJustification newPj);
                        return (() => param.SetState_Justification(newPj), () => param.SetState_Justification(oldPj));
                    case "autoposition":
                        return MutateBool(param.GetState_Autoposition(), field.Value.GetBoolean(), param.SetState_Autoposition);
                    default: // location
                        TLocation oldL = param.GetState_Location();
                        TLocation newL = ToLocation(field.Value, unit);
                        return (() => param.SetState_Location(newL), () => param.SetState_Location(oldL));
                }

            case ISch_RoundRectangle rr:
                return field.Name switch
                {
                    "corner1" => MutateLocation(rr.GetState_Location(), ToLocation(field.Value, unit), rr.SetState_Location),
                    "corner2" => MutateLocation(rr.GetState_Corner(), ToLocation(field.Value, unit), rr.SetState_Corner),
                    "corner_x_radius" => MutateInt(rr.GetState_CornerXRadius(), Lengths.ToCoord(field.Value.GetDouble(), unit), rr.SetState_CornerXRadius),
                    "corner_y_radius" => MutateInt(rr.GetState_CornerYRadius(), Lengths.ToCoord(field.Value.GetDouble(), unit), rr.SetState_CornerYRadius),
                    "line_width_size" => MutateLineSize(rr.GetState_LineWidth(), field.Value.GetString(), rr.SetState_LineWidth),
                    "color" => MutateColor(rr.GetState_Color(), field.Value.GetString(), rr.SetState_Color),
                    "area_color" => MutateColor(rr.GetState_AreaColor(), field.Value.GetString(), rr.SetState_AreaColor),
                    "filled" => MutateBool(rr.GetState_IsSolid(), field.Value.GetBoolean(), rr.SetState_IsSolid),
                    "transparent" => MutateBool(rr.GetState_Transparent(), field.Value.GetBoolean(), rr.SetState_Transparent),
                    _ => MutateInt(rr.GetState_OwnerPartId(), field.Value.GetInt32(), rr.SetState_OwnerPartId),
                };

            case ISch_Rectangle rect:
                return field.Name switch
                {
                    "corner1" => MutateLocation(rect.GetState_Location(), ToLocation(field.Value, unit), rect.SetState_Location),
                    "corner2" => MutateLocation(rect.GetState_Corner(), ToLocation(field.Value, unit), rect.SetState_Corner),
                    "line_width_size" => MutateLineSize(rect.GetState_LineWidth(), field.Value.GetString(), rect.SetState_LineWidth),
                    "color" => MutateColor(rect.GetState_Color(), field.Value.GetString(), rect.SetState_Color),
                    "area_color" => MutateColor(rect.GetState_AreaColor(), field.Value.GetString(), rect.SetState_AreaColor),
                    "filled" => MutateBool(rect.GetState_IsSolid(), field.Value.GetBoolean(), rect.SetState_IsSolid),
                    "transparent" => MutateBool(rect.GetState_Transparent(), field.Value.GetBoolean(), rect.SetState_Transparent),
                    _ => MutateInt(rect.GetState_OwnerPartId(), field.Value.GetInt32(), rect.SetState_OwnerPartId),
                };

            case ISch_Line line:
                return field.Name switch
                {
                    "start" => MutateLocation(line.GetState_Location(), ToLocation(field.Value, unit), line.SetState_Location),
                    "end" => MutateLocation(line.GetState_Corner(), ToLocation(field.Value, unit), line.SetState_Corner),
                    "line_width_size" => MutateLineSize(line.GetState_LineWidth(), field.Value.GetString(), line.SetState_LineWidth),
                    "color" => MutateColor(line.GetState_Color(), field.Value.GetString(), line.SetState_Color),
                    _ => MutateInt(line.GetState_OwnerPartId(), field.Value.GetInt32(), line.SetState_OwnerPartId),
                };

            case ISch_Polyline poly:
                if (field.Name == "points")
                {
                    List<TLocation> oldPts = Enumerable.Range(1, poly.GetState_VerticesCount()).Select(poly.GetState_Vertex).ToList();
                    List<TLocation> newPts = ReadPoints(field.Value, unit);
                    return (() => SetPolylinePoints(poly, newPts), () => SetPolylinePoints(poly, oldPts));
                }

                return field.Name switch
                {
                    "line_width_size" => MutateLineSize(poly.GetState_LineWidth(), field.Value.GetString(), poly.SetState_LineWidth),
                    "color" => MutateColor(poly.GetState_Color(), field.Value.GetString(), poly.SetState_Color),
                    _ => MutateInt(poly.GetState_OwnerPartId(), field.Value.GetInt32(), poly.SetState_OwnerPartId),
                };

            case ISch_Polygon polygon:
                if (field.Name == "points")
                {
                    List<TLocation> oldPts = Enumerable.Range(1, polygon.GetState_VerticesCount()).Select(polygon.GetState_Vertex).ToList();
                    List<TLocation> newPts = ReadPoints(field.Value, unit);
                    return (() => SetPolygonPoints(polygon, newPts), () => SetPolygonPoints(polygon, oldPts));
                }

                return field.Name switch
                {
                    "line_width_size" => MutateLineSize(polygon.GetState_LineWidth(), field.Value.GetString(), polygon.SetState_LineWidth),
                    "color" => MutateColor(polygon.GetState_Color(), field.Value.GetString(), polygon.SetState_Color),
                    "area_color" => MutateColor(polygon.GetState_AreaColor(), field.Value.GetString(), polygon.SetState_AreaColor),
                    "filled" => MutateBool(polygon.GetState_IsSolid(), field.Value.GetBoolean(), polygon.SetState_IsSolid),
                    "transparent" => MutateBool(polygon.GetState_Transparent(), field.Value.GetBoolean(), polygon.SetState_Transparent),
                    _ => MutateInt(polygon.GetState_OwnerPartId(), field.Value.GetInt32(), polygon.SetState_OwnerPartId),
                };

            case ISch_Arc arc:
                return field.Name switch
                {
                    "center" => MutateLocation(arc.GetState_Location(), ToLocation(field.Value, unit), arc.SetState_Location),
                    "radius" => MutateInt(arc.GetState_Radius(), Lengths.ToCoord(field.Value.GetDouble(), unit), arc.SetState_Radius),
                    "start_angle" => MutateDouble(arc.GetState_StartAngle(), field.Value.GetDouble(), arc.SetState_StartAngle),
                    "end_angle" => MutateDouble(arc.GetState_EndAngle(), field.Value.GetDouble(), arc.SetState_EndAngle),
                    "line_width_size" => MutateLineSize(arc.GetState_LineWidth(), field.Value.GetString(), arc.SetState_LineWidth),
                    "color" => MutateColor(arc.GetState_Color(), field.Value.GetString(), arc.SetState_Color),
                    _ => MutateInt(arc.GetState_OwnerPartId(), field.Value.GetInt32(), arc.SetState_OwnerPartId),
                };

            case ISch_Ellipse ell:
                return field.Name switch
                {
                    "center" => MutateLocation(ell.GetState_Location(), ToLocation(field.Value, unit), ell.SetState_Location),
                    "radius" => MutateInt(ell.GetState_Radius(), Lengths.ToCoord(field.Value.GetDouble(), unit), ell.SetState_Radius),
                    "secondary_radius" => MutateInt(ell.GetState_SecondaryRadius(), Lengths.ToCoord(field.Value.GetDouble(), unit), ell.SetState_SecondaryRadius),
                    "line_width_size" => MutateLineSize(ell.GetState_LineWidth(), field.Value.GetString(), ell.SetState_LineWidth),
                    "color" => MutateColor(ell.GetState_Color(), field.Value.GetString(), ell.SetState_Color),
                    "area_color" => MutateColor(ell.GetState_AreaColor(), field.Value.GetString(), ell.SetState_AreaColor),
                    "filled" => MutateBool(ell.GetState_IsSolid(), field.Value.GetBoolean(), ell.SetState_IsSolid),
                    "transparent" => MutateBool(ell.GetState_Transparent(), field.Value.GetBoolean(), ell.SetState_Transparent),
                    _ => MutateInt(ell.GetState_OwnerPartId(), field.Value.GetInt32(), ell.SetState_OwnerPartId),
                };

            case ISch_Label label:
                if (SchFontHelpers.IsFontField(field.Name))
                {
                    return SchFontHelpers.BuildFontMutation(
                        label,
                        label.GetState_FontId,
                        label.SetState_FontId,
                        field.Name,
                        field.Value);
                }

                if (field.Name == "rotation")
                {
                    TRotationBy90 oldR = label.GetState_Orientation();
                    SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out int nr);
                    TRotationBy90 newR = SchLibObjects.ToRotationBy90(nr);
                    return (() => label.SetState_Orientation(newR), () => label.SetState_Orientation(oldR));
                }

                if (field.Name == "justification")
                {
                    TTextJustification oldJ = label.GetState_Justification();
                    SchLibObjects.TryParseJustification(field.Value.GetString(), out TTextJustification newJ);
                    return (() => label.SetState_Justification(newJ), () => label.SetState_Justification(oldJ));
                }

                return field.Name switch
                {
                    "location" => MutateLocation(label.GetState_Location(), ToLocation(field.Value, unit), label.SetState_Location),
                    "text" => MutateString(label.GetState_Text() ?? string.Empty, field.Value.GetString() ?? string.Empty, label.SetState_Text),
                    "mirrored" => MutateBool(label.GetState_IsMirrored(), field.Value.GetBoolean(), label.SetState_IsMirrored),
                    "color" => MutateColor(label.GetState_Color(), field.Value.GetString(), label.SetState_Color),
                    _ => MutateInt(label.GetState_OwnerPartId(), field.Value.GetInt32(), label.SetState_OwnerPartId),
                };

            default:
                throw new OperationException(409, "changes_refused", "Unsupported update target.");
        }
    }

    // -----------------------------------------------------------------------
    // delete_objects
    // -----------------------------------------------------------------------

    public EditResult Delete(List<string> ids, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, Entry> index = Index(library);
        var targets = new List<Entry>();
        for (int i = 0; i < ids.Count; i++)
        {
            string where = "ids[" + i + "] (" + ids[i] + ")";
            if (!index.TryGetValue(ids[i], out Entry? entry))
            {
                problems.Add(where + ": the library has no object with this id.");
                continue;
            }

            if (entry.Item is ISch_GraphicalObject g && g.GetState_GraphicallyLocked())
            {
                problems.Add(where + ": the " + entry.Kind + " is locked.");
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

        IServerDocument server = OpenLibDocument(client, Path);
        ISch_Lib liveLib = LiveDesign.RequireSchLib(client, Path, load: false).Library;
        index = Index(liveLib);
        targets = ids.Select(id => index.TryGetValue(id, out Entry? e) ? e : throw new OperationException(409, "changes_refused", id + " is gone.")).ToList();

        Run(liveLib, "delete_objects", reverts =>
        {
            // Delete children before parent symbols so reverts restore parents first.
            foreach (Entry target in targets.OrderBy(t => t.Kind == "symbol" ? 1 : 0))
            {
                if (target.Kind == "symbol" && target.Item is ISch_Component sym)
                {
                    liveLib.RemoveSchComponent(sym);
                    SchEdit.Register(liveLib, sym);
                    reverts.Push(() =>
                    {
                        liveLib.AddSchComponent(sym);
                        SchEdit.Register(liveLib, sym);
                    });
                }
                else if (target.Kind == "footprint_link" && target.Item is ISch_Implementation imp && target.OwnerSymbol != null)
                {
                    target.OwnerSymbol.RemoveSchImplementation(imp);
                    SchEdit.Register(target.OwnerSymbol, imp);
                    reverts.Push(() =>
                    {
                        target.OwnerSymbol.AddImplementationToComponent(imp);
                        SchEdit.Register(target.OwnerSymbol, imp);
                    });
                }
                else if (target.Kind == "parameter" && target.Item is ISch_Parameter param)
                {
                    if (target.OwnerPin != null)
                    {
                        target.OwnerPin.Remove_Parameter(param);
                        SchEdit.Register(target.OwnerPin, param);
                        reverts.Push(() =>
                        {
                            target.OwnerPin.AddSchObject(param);
                            SchEdit.Register(target.OwnerPin, param);
                        });
                    }
                    else if (target.OwnerSymbol != null)
                    {
                        target.OwnerSymbol.Remove_Parameter(param);
                        SchEdit.Register(target.OwnerSymbol, param);
                        reverts.Push(() =>
                        {
                            target.OwnerSymbol.AddSchObject(param);
                            SchEdit.Register(target.OwnerSymbol, param);
                        });
                    }
                }
                else if (target.OwnerSymbol != null)
                {
                    target.OwnerSymbol.RemoveSchObject(target.Item);
                    SchEdit.Register(target.OwnerSymbol, target.Item);
                    reverts.Push(() =>
                    {
                        target.OwnerSymbol.AddSchObject(target.Item);
                        SchEdit.Register(target.OwnerSymbol, target.Item);
                    });
                }
            }
        });

        server.SetModified(true);
        return result;
    }

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    private static Dictionary<string, Entry> Index(ISch_Lib lib)
    {
        var map = new Dictionary<string, Entry>(StringComparer.Ordinal);
        LiveDesign.IterateLibComponents(lib, symbol =>
        {
            string symId = SchLibObjects.SymbolId(symbol);
            map[symId] = new Entry(symId, "symbol", string.Empty, symbol, null, null);
            LiveDesign.Iterate(symbol, TIterationDepth.eIterateFirstLevel, child =>
            {
                string childKind = SheetKinds.KindOf(child);
                if (!SchLibObjects.SymbolChildKinds.Contains(childKind))
                {
                    return true;
                }

                string childId = child.GetState_UniqueId() ?? string.Empty;
                if (childId.Length > 0)
                {
                    map[childId] = new Entry(childId, childKind, symId, child, symbol, null);
                }

                if (child is ISch_Pin pin && childId.Length > 0)
                {
                    LiveDesign.Iterate(pin, TIterationDepth.eIterateFirstLevel, pinChild =>
                    {
                        if (pinChild is ISch_Parameter pinParam && pinChild.GetState_ObjectId() == TObjectId.eParameter)
                        {
                            string pId = pinParam.GetState_UniqueId() ?? string.Empty;
                            if (pId.Length > 0)
                            {
                                map[pId] = new Entry(pId, "parameter", childId, pinParam, symbol, pin);
                            }
                        }

                        return true;
                    });
                }

                return true;
            });

            List<ISch_Implementation> imps = SchLibObjects.FootprintImplementations(symbol);
            for (int i = 0; i < imps.Count; i++)
            {
                string impId = SchLibObjects.ImplementationId(imps[i], symId, i);
                map[impId] = new Entry(impId, "footprint_link", symId, imps[i], symbol, null);
            }

            return true;
        });
        return map;
    }

    private FoundObject ReadEntry(Entry entry) => entry.Item switch
    {
        ISch_Component sym => SchLibObjects.ReadSymbol(sym, entry.Id, Writer),
        ISch_Implementation imp => SchLibObjects.ReadFootprintLink(imp, entry.Id, entry.Parent),
        _ => SchLibObjects.ReadChild(entry.Item, entry.Kind, entry.Parent, Writer),
    };

    private static ISch_Component? FindEmptyDefaultPlaceholder(ISch_Lib lib)
    {
        var symbols = new List<ISch_Component>();
        LiveDesign.IterateLibComponents(lib, sym =>
        {
            symbols.Add(sym);
            return true;
        });
        if (symbols.Count != 1)
        {
            return null;
        }

        ISch_Component only = symbols[0];
        if (!string.Equals(only.GetState_LibReference(), "Component_1", StringComparison.OrdinalIgnoreCase))
        {
            return null;
        }

        bool hasGeometryOrPin = false;
        LiveDesign.Iterate(only, TIterationDepth.eIterateFirstLevel, child =>
        {
            string kind = SheetKinds.KindOf(child);
            if (kind == "pin" || SchematicHelpers.IsBodyGraphic(kind))
            {
                hasGeometryOrPin = true;
                return false;
            }

            return true;
        });
        return hasGeometryOrPin ? null : only;
    }

    private static string? ResolveParentKind(string parent, Dictionary<string, Entry> index, Dictionary<string, string> refKinds)
    {
        if (parent.StartsWith("@", StringComparison.Ordinal))
        {
            return refKinds.TryGetValue(parent.Substring(1), out string? rk) ? rk : null;
        }

        return index.TryGetValue(parent, out Entry? entry) ? entry.Kind : null;
    }

    private static (ISch_BasicContainer Item, string Id) ResolveParent(
        string parent,
        Dictionary<string, Entry> index,
        Dictionary<string, (ISch_BasicContainer Item, string Id, string Kind)> createdRefs,
        string where)
    {
        if (parent.StartsWith("@", StringComparison.Ordinal))
        {
            string key = parent.Substring(1);
            if (createdRefs.TryGetValue(key, out var created))
            {
                return (created.Item, created.Id);
            }

            throw new OperationException(409, "changes_refused", where + ": parent " + parent + " was not created.");
        }

        if (index.TryGetValue(parent, out Entry? existing))
        {
            return (existing.Item, existing.Id);
        }

        throw new OperationException(409, "changes_refused", where + ": parent " + parent + " is gone.");
    }

    private static IServerDocument OpenLibDocument(IClient client, string path) =>
        client.GetDocumentByPath(path) ?? client.OpenDocument("SCHLIB", path) ??
        throw new OperationException(500, "document_not_open", "Altium did not open " + path + " for editing.");

    private void Run(ISch_Lib liveLib, string tool, Action<Stack<Action>> edit)
    {
        var reverts = new Stack<Action>();
        SchEdit.InProcess(client, () =>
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
            finally
            {
                liveLib.GraphicallyInvalidate();
            }
        });
    }

    private static void Modify(ISch_RobotManager robots, ISch_BasicContainer target, Action change)
    {
        robots.SendMessage(target, null, SchEdit.BeginModify, null);
        try
        {
            change();
        }
        finally
        {
            robots.SendMessage(target, null, SchEdit.EndModify, null);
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

    private static void CheckOptionalColor(JsonElement item, string name, string where, List<string> problems)
    {
        if (ObjectEdits.Text(item, name) is string hex && !AltiumNames.TryAltiumColorFromHex(hex, out _))
        {
            problems.Add(where + "." + name + " must be a #RRGGBB hex color.");
        }
    }

    private static void CheckGraphicStyle(JsonElement item, string where, List<string> problems)
    {
        CheckOptionalColor(item, "color", where, problems);
        CheckOptionalColor(item, "area_color", where, problems);
        if (ObjectEdits.Text(item, "line_width_size") is string sz && !SchLibObjects.TryParseLineWidthSize(sz, out _))
        {
            problems.Add(where + ": unknown line_width_size " + SchEdit.Quote(sz) + ".");
        }
    }

    private static TLocation ToLocation(JsonElement pt, LengthUnit unit) =>
        new TLocation { X = Lengths.ToCoord(pt.GetProperty("x").GetDouble(), unit), Y = Lengths.ToCoord(pt.GetProperty("y").GetDouble(), unit) };

    private static List<TLocation> ReadPoints(JsonElement pts, LengthUnit unit) =>
        pts.EnumerateArray().Select(p => ToLocation(p, unit)).ToList();

    private static uint ParseColorOrDefault(JsonElement item, string name, uint fallback) =>
        ObjectEdits.Text(item, name) is string hex && AltiumNames.TryAltiumColorFromHex(hex, out uint parsed) ? parsed : fallback;

    private static TSize ParseLineSizeOrDefault(JsonElement item, TSize fallback) =>
        ObjectEdits.Text(item, "line_width_size") is string s && SchLibObjects.TryParseLineWidthSize(s, out TSize parsed) ? parsed : fallback;

    private static void SetPolylinePoints(ISch_Polyline poly, List<TLocation> pts)
    {
        poly.SetState_VerticesCount(pts.Count);
        for (int i = 0; i < pts.Count; i++)
        {
            poly.SetState_Vertex(i + 1, pts[i]);
        }
    }

    private static void SetPolygonPoints(ISch_Polygon poly, List<TLocation> pts)
    {
        poly.SetState_VerticesCount(pts.Count);
        for (int i = 0; i < pts.Count; i++)
        {
            poly.SetState_Vertex(i + 1, pts[i]);
        }
    }

    private string PointToken(TLocation loc) =>
        Lengths.FromCoord(loc.X, Unit).ToString("G17", CultureInfo.InvariantCulture) + "," +
        Lengths.FromCoord(loc.Y, Unit).ToString("G17", CultureInfo.InvariantCulture);

    private string PointsToken(IEnumerable<TLocation> pts) => string.Join(";", pts.Select(PointToken));

    private string LengthToken(long coord) => Lengths.FromCoord(coord, Unit).ToString("G17", CultureInfo.InvariantCulture);

    private static string BoolToken(bool value) => value ? "true" : "false";

    private bool TryJsonToken(JsonElement el, string fieldName, string where, List<string> problems, out string token)
    {
        token = string.Empty;
        switch (el.ValueKind)
        {
            case JsonValueKind.True:
                token = "true";
                return true;
            case JsonValueKind.False:
                token = "false";
                return true;
            case JsonValueKind.String:
                token = el.GetString() ?? string.Empty;
                return true;
            case JsonValueKind.Number:
                double num = el.GetDouble();
                if (!double.IsFinite(num))
                {
                    problems.Add(where + " must be a finite number.");
                    return false;
                }

                if (fieldName is "length" or "radius" or "secondary_radius" or "corner_x_radius" or "corner_y_radius")
                {
                    try
                    {
                        token = LengthToken(Lengths.ToCoord(num, Unit));
                        return true;
                    }
                    catch (OverflowException exception)
                    {
                        problems.Add(where + ": " + exception.Message);
                        return false;
                    }
                }

                token = num.ToString("G17", CultureInfo.InvariantCulture);
                return true;
            case JsonValueKind.Object:
                if (!TryParseLocation(el, where, problems, out TLocation loc))
                {
                    return false;
                }

                token = PointToken(loc);
                return true;
            case JsonValueKind.Array:
                var parts = new List<string>();
                int idx = 0;
                foreach (JsonElement item in el.EnumerateArray())
                {
                    if (!TryJsonToken(item, string.Empty, where + "[" + idx + "]", problems, out string part))
                    {
                        return false;
                    }

                    parts.Add(part);
                    idx++;
                }

                token = string.Join(";", parts);
                return true;
            default:
                return true;
        }
    }

    private static (Action, Action) MutateLocation(TLocation oldVal, TLocation newVal, Action<TLocation> set) => (() => set(newVal), () => set(oldVal));
    private static (Action, Action) MutateInt(int oldVal, int newVal, Action<int> set) => (() => set(newVal), () => set(oldVal));
    private static (Action, Action) MutateDouble(double oldVal, double newVal, Action<double> set) => (() => set(newVal), () => set(oldVal));
    private static (Action, Action) MutateBool(bool oldVal, bool newVal, Action<bool> set) => (() => set(newVal), () => set(oldVal));
    private static (Action, Action) MutateString(string oldVal, string newVal, Action<string> set) => (() => set(newVal), () => set(oldVal));

    private static (Action, Action) MutateColor(uint oldVal, string? hex, Action<uint> set)
    {
        AltiumNames.TryAltiumColorFromHex(hex, out uint newVal);
        return (() => set(newVal), () => set(oldVal));
    }

    private static (Action, Action) MutateLineSize(TSize oldVal, string? text, Action<TSize> set)
    {
        SchLibObjects.TryParseLineWidthSize(text, out TSize newVal);
        return (() => set(newVal), () => set(oldVal));
    }
}
