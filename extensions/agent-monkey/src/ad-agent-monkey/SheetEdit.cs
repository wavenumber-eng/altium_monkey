#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_Workspace;
using rt_basic;
using Rt_Schematic;
using TSize = Rt_Schematic.TSize;

namespace AgentMonkey.Altium;

/// <summary>
/// Full live schematic sheet (.SchDoc) authoring and editing engine:
/// - Direct in-sheet component synthesis via @ref (zero .SchLib needed) AND library-backed placement (including unsaved open .SchLib)
/// - In-place child pin, body-graphic, and footprint_link authoring/editing/deletion on placed components
/// - Sheet-level, component-level, pin-level, and parameter-set parameters
/// - Full connectivity and hierarchy: wire, bus, bus_entry, junction, net_label, port, power_port, no_erc, parameter_set, sheet_symbol, sheet_entry, off_sheet_connector, text, note, line, polyline
/// Every call is checked whole, supports dry_run and optimistic concurrency (expect), and runs as one Ctrl+Z Undo step.
/// </summary>
internal sealed class SheetEdit : IObjectEditor
{
    private const string Author = "Agent Monkey";

    /// <summary>Red, as Agent Monkey's markup has always been. Altium colours are 0x00BBGGRR.</summary>
    private const uint LineColor = 0x0000FF;
    private const uint WireColor = 0x00800000u; // Altium classic wire blue (#000080)
    private const uint BusColor = 0x00FF0000u;  // Altium classic bus blue (#0000FF)
    private const uint NetLabelColor = 0x00000080u;

    private readonly IClient client;

    internal SheetEdit(IClient client, string path, Utf8JsonWriter json, LengthUnit unit)
    {
        this.client = client;
        Path = path;
        ISch_Document sheet = LiveDesign.RequireSchematic(path, load: true);
        Writer = new ObjectWriter(json, unit, 0, 0);
        (int width, int height) = LiveDesign.SheetSize(sheet);
        Extent = new CoordBox(0, 0, width, height);
        SnapGrid = sheet.GetState_SnapGridSize();
    }

    public string Path { get; }

    public string Kind => "sheet";

    public ObjectWriter Writer { get; }

    public CoordBox Extent { get; }

    public long? SnapGrid { get; }

    private LengthUnit Unit => Writer.Unit;

    private sealed record Entry(string Id, ISch_BasicContainer Item, string Kind, string Parent, ISch_Component? Component, ISch_BasicContainer? OwnerContainer);

    // -----------------------------------------------------------------------
    // create_objects
    // -----------------------------------------------------------------------

    public EditResult Create(List<JsonElement> objects, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, List<Entry>> index = Index(Sheet(load: true));
        var signatures = new Dictionary<string, List<string>>(StringComparer.Ordinal);
        var refKinds = new Dictionary<string, string>(StringComparer.Ordinal);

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
            CheckCreate(objects[i], "objects[" + i + "]", index, refKinds, signatures, problems);
        }

        // Duplicate parameter names on the same parent in one call.
        foreach (var repeated in objects.Where(item => ObjectEdits.Text(item, "kind") == "parameter")
            .GroupBy(item => (ObjectEdits.Text(item, "parent") ?? string.Empty) + "\n" + (ObjectEdits.Text(item, "name") ?? string.Empty).ToUpperInvariant(), StringComparer.Ordinal)
            .Where(group => group.Count() > 1))
        {
            problems.Add("more than one parameter in this call is named " + SchEdit.Quote(ObjectEdits.Text(repeated.First(), "name") ?? string.Empty) +
                " on " + (ObjectEdits.Text(repeated.First(), "parent") ?? "sheet") + "; give each name once.");
        }

        PartsInStep(index, signatures, problems);
        Refuse(problems);

        var result = new EditResult();
        if (dryRun)
        {
            result.Created.AddRange(objects.Select(item => ObjectEdits.Planned(item, ObjectEdits.Text(item, "kind")!, ObjectEdits.Text(item, "parent") ?? string.Empty)));
            return result;
        }

        IServerDocument server = SchEdit.OpenClientDocument(client, Path);
        ISch_Document sheet = Sheet(load: false);
        index = Index(sheet);

        // Order creation: containers (component/sheet_symbol/parameter_set) -> body graphics -> pins -> everything else.
        List<int> order = Enumerable.Range(0, objects.Count)
            .OrderBy(i => SheetCreatePriority(ObjectEdits.Text(objects[i], "kind") ?? string.Empty, ObjectEdits.Text(objects[i], "parent") ?? string.Empty))
            .ThenBy(i => i)
            .ToList();
        var createdByIndex = new FoundObject?[objects.Count];
        var createdRefs = new Dictionary<string, (ISch_BasicContainer Item, string Id, string Kind)>(StringComparer.Ordinal);

        Run(sheet, "create_objects", reverts =>
        {
            foreach (int i in order)
            {
                JsonElement item = objects[i];
                string kind = ObjectEdits.Text(item, "kind")!;
                string where = "objects[" + i + "]";
                (ISch_BasicContainer made, string id, string parentId) = Make(sheet, item, kind, where, index, createdRefs, reverts);
                if (ObjectEdits.Text(item, "ref") is string reference)
                {
                    createdRefs[reference] = (made, id, kind);
                }

                createdByIndex[i] = made is ISch_Implementation imp
                    ? SchLibObjects.ReadFootprintLink(imp, id, parentId)
                    : SheetObjects.Read(made, kind, parentId, Writer);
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

    private static int SheetCreatePriority(string kind, string parent)
    {
        if (kind is "component" or "sheet_symbol" or "parameter_set")
        {
            return 0;
        }

        if (parent.Length > 0 && SchematicHelpers.IsBodyGraphic(kind))
        {
            return 1;
        }

        if (kind == "pin")
        {
            return 2;
        }

        return 3;
    }

    private void CheckCreate(
        JsonElement item,
        string where,
        Dictionary<string, List<Entry>> index,
        Dictionary<string, string> refKinds,
        Dictionary<string, List<string>> signatures,
        List<string> problems)
    {
        string kind = ObjectEdits.Text(item, "kind") ?? string.Empty;
        string parent = ObjectEdits.Text(item, "parent") ?? string.Empty;
        HashSet<string> given = ObjectEdits.Given(item);

        // Component child objects (pins, body graphics, footprint_links) on a new (@ref) or existing placed component.
        if (parent.Length > 0 && (kind == "pin" || kind == "footprint_link" || SchematicHelpers.IsBodyGraphic(kind)))
        {
            string? parentKind = ResolveParentKind(parent, index, refKinds, where, problems);
            if (parentKind != null && parentKind != "component")
            {
                problems.Add(where + ": a child " + kind + " requires a component parent, not " + parentKind + ".");
            }
            else if (!parent.StartsWith("@", StringComparison.Ordinal) &&
                     One(index, parent, string.Empty, new List<string>()) is Entry parentEntry &&
                     parentEntry.Item is ISch_GraphicalObject parentGraphic &&
                     parentGraphic.GetState_GraphicallyLocked())
            {
                problems.Add(where + ": parent component " + parent + " is locked; unlock it first.");
            }

            SchLibEdit.CheckChildCreate(item, kind, where, Unit, problems);
            return;
        }

        switch (kind)
        {
            case "component":
                ObjectEdits.Fields(where, kind, given, new[] { "location" },
                    new[] { "library", "lib_reference", "source_kind", "vault_guid", "item_guid", "revision_guid", "hrid", "designator", "comment", "description", "rotation", "mirrored", "part", "part_count", "component_kind", "pins_moveable" },
                    problems);
                Point(item, "location", where, problems);
                if (ObjectEdits.Number(item, "rotation") is double rot && !SchematicHelpers.TryQuarterTurn(rot, out _))
                {
                    problems.Add(where + ": component rotation must be 0, 90, 180 or 270 degrees.");
                }

                string? libPath = ObjectEdits.Text(item, "library");
                string? libRef = ObjectEdits.Text(item, "lib_reference");
                string? srcKind = ObjectEdits.Text(item, "source_kind")?.Trim().ToLowerInvariant();
                string? cloudVaultGuid = ObjectEdits.Text(item, "vault_guid")?.Trim();
                string? cloudItemGuid = ObjectEdits.Text(item, "item_guid")?.Trim();
                string? cloudRevGuid = ObjectEdits.Text(item, "revision_guid")?.Trim();
                string? cloudHrid = ObjectEdits.Text(item, "hrid")?.Trim();

                if (!string.IsNullOrWhiteSpace(srcKind) && srcKind is not ("local" or "cloud"))
                {
                    problems.Add(where + ": source_kind must be \"local\" or \"cloud\".");
                }

                bool isCloud = AgentMonkey.Core.A365.A365Helpers.IsCloudComponentSource(srcKind, cloudItemGuid, cloudRevGuid, cloudHrid);
                if (isCloud)
                {
                    if (!string.IsNullOrWhiteSpace(libPath))
                    {
                        problems.Add(where + ": cannot combine local library with cloud placement (source_kind=\"cloud\" / item_guid / revision_guid / hrid).");
                    }
                    else
                    {
                        A365SyncAndVcsOperations.ValidateCloudComponentPlacement(
                            client, cloudVaultGuid, cloudItemGuid, cloudRevGuid, cloudHrid, where, problems);
                    }
                }
                else
                {
                    if (!string.IsNullOrWhiteSpace(cloudVaultGuid) || !string.IsNullOrWhiteSpace(cloudItemGuid) ||
                        !string.IsNullOrWhiteSpace(cloudRevGuid) || !string.IsNullOrWhiteSpace(cloudHrid))
                    {
                        problems.Add(srcKind == "local"
                            ? where + ": vault_guid/item_guid/revision_guid/hrid cannot be combined with source_kind=\"local\"."
                            : where + ": cloud placement with vault_guid also requires at least one of item_guid, revision_guid, or hrid.");
                    }

                    if (!string.IsNullOrWhiteSpace(libPath))
                    {
                        if (!ReadOperations.TryNormalizeAbsolutePath(libPath, out string fullLib))
                        {
                            problems.Add(where + ".library must be a full path to a .SchLib.");
                        }
                        else if (string.IsNullOrWhiteSpace(libRef))
                        {
                            problems.Add(where + ": library-backed component placement requires lib_reference.");
                        }
                        else if (LiveDesign.SchServer.GetSchDocumentByPath(fullLib) is not ISch_Lib && !File.Exists(fullLib))
                        {
                            problems.Add(where + ".library does not exist: " + fullLib);
                        }
                    }
                }

                if (ObjectEdits.Text(item, "component_kind") is string ck && !SchLibObjects.TryParseComponentKind(ck, out _))
                {
                    problems.Add(where + ": unknown component_kind " + SchEdit.Quote(ck) + ".");
                }

                break;

            case "wire":
            case "bus":
                ObjectEdits.Fields(where, kind, given, new[] { "points" }, new[] { "color", "line_width_size" }, problems);
                if (given.Contains("points") && Points(item, where, problems).Distinct().Count() < 2)
                {
                    problems.Add(where + ": a " + kind + " needs at least two different points.");
                }

                CheckOptionalColor(item, "color", where, problems);
                break;

            case "bus_entry":
                ObjectEdits.Fields(where, kind, given, new[] { "start", "end" }, new[] { "color", "line_width_size" }, problems);
                Point(item, "start", where, problems);
                Point(item, "end", where, problems);
                CheckOptionalColor(item, "color", where, problems);
                break;

            case "junction":
                ObjectEdits.Fields(where, kind, given, new[] { "location" }, new[] { "color" }, problems);
                Point(item, "location", where, problems);
                CheckOptionalColor(item, "color", where, problems);
                break;

            case "net_label":
            case "off_sheet_connector":
                ObjectEdits.Fields(where, kind, given, new[] { "location", "text" }, new[] { "rotation", "color" }, problems);
                Point(item, "location", where, problems);
                TextProblems(item, "text", where, allowLineBreaks: false, problems);
                if (ObjectEdits.Number(item, "rotation") is double nlRot && !SchematicHelpers.TryQuarterTurn(nlRot, out _))
                {
                    problems.Add(where + ": rotation must be 0, 90, 180 or 270 degrees.");
                }

                CheckOptionalColor(item, "color", where, problems);
                break;

            case "port":
                ObjectEdits.Fields(where, kind, given, new[] { "location", "text" }, new[] { "width", "height", "io_type", "color", "area_color" }, problems);
                Point(item, "location", where, problems);
                TextProblems(item, "text", where, allowLineBreaks: false, problems);
                CheckOptionalColor(item, "color", where, problems);
                CheckOptionalColor(item, "area_color", where, problems);
                break;

            case "power_port":
                ObjectEdits.Fields(where, kind, given, new[] { "location", "text" }, new[] { "rotation", "power_style", "show_name", "color" }, problems);
                Point(item, "location", where, problems);
                TextProblems(item, "text", where, allowLineBreaks: false, problems);
                if (ObjectEdits.Number(item, "rotation") is double ppRot && !SchematicHelpers.TryQuarterTurn(ppRot, out _))
                {
                    problems.Add(where + ": rotation must be 0, 90, 180 or 270 degrees.");
                }

                CheckOptionalColor(item, "color", where, problems);
                break;

            case "no_erc":
                ObjectEdits.Fields(where, kind, given, new[] { "location" }, new[] { "rotation", "color" }, problems);
                Point(item, "location", where, problems);
                if (ObjectEdits.Number(item, "rotation") is double neRot && !SchematicHelpers.TryQuarterTurn(neRot, out _))
                {
                    problems.Add(where + ": rotation must be 0, 90, 180 or 270 degrees.");
                }

                CheckOptionalColor(item, "color", where, problems);
                break;

            case "parameter_set":
                ObjectEdits.Fields(where, kind, given, new[] { "location", "name" }, new[] { "rotation", "color" }, problems);
                Point(item, "location", where, problems);
                TextProblems(item, "name", where, allowLineBreaks: false, problems);
                if (ObjectEdits.Number(item, "rotation") is double psRot && !SchematicHelpers.TryQuarterTurn(psRot, out _))
                {
                    problems.Add(where + ": rotation must be 0, 90, 180 or 270 degrees.");
                }

                CheckOptionalColor(item, "color", where, problems);
                break;

            case "sheet_symbol":
                ObjectEdits.Fields(where, kind, given, new[] { "location", "width", "height", "sheet_name", "file_name" }, new[] { "color", "area_color" }, problems);
                Point(item, "location", where, problems);
                TextProblems(item, "sheet_name", where, allowLineBreaks: false, problems);
                TextProblems(item, "file_name", where, allowLineBreaks: false, problems);
                CheckOptionalColor(item, "color", where, problems);
                CheckOptionalColor(item, "area_color", where, problems);
                break;

            case "sheet_entry":
                ObjectEdits.Fields(where, kind, given, new[] { "parent", "name" }, new[] { "entry_side", "distance_from_top", "io_type", "color", "area_color" }, problems);
                string? ssKind = ResolveParentKind(parent, index, refKinds, where, problems);
                if (ssKind != null && ssKind != "sheet_symbol")
                {
                    problems.Add(where + ": sheet_entry parent must be a sheet_symbol.");
                }

                TextProblems(item, "name", where, allowLineBreaks: false, problems);
                break;

            case "text":
                ObjectEdits.Fields(where, kind, given, new[] { "location", "text" }, new[] { "rotation", "mirrored", "color", "justification" }, problems);
                Point(item, "location", where, problems);
                TextProblems(item, "text", where, allowLineBreaks: false, problems);
                if (ObjectEdits.Number(item, "rotation") is double tRot && !SchematicHelpers.TryQuarterTurn(tRot, out _))
                {
                    problems.Add(where + ": rotation must be 0, 90, 180 or 270 degrees.");
                }

                CheckOptionalColor(item, "color", where, problems);
                break;

            case "note":
                ObjectEdits.Fields(where, kind, given, new[] { "corner1", "corner2", "text" }, Array.Empty<string>(), problems);
                if (given.Contains("corner1") && given.Contains("corner2"))
                {
                    var (x1, y1) = Point(item, "corner1", where, problems);
                    var (x2, y2) = Point(item, "corner2", where, problems);
                    if (x1 == x2 || y1 == y2)
                    {
                        problems.Add(where + ": a note's corners must differ in both x and y.");
                    }
                }

                TextProblems(item, "text", where, allowLineBreaks: true, problems);
                break;

            case "line":
                ObjectEdits.Fields(where, kind, given, new[] { "start", "end" }, new[] { "color", "line_width_size" }, problems);
                if (given.Contains("start") && given.Contains("end") && Point(item, "start", where, problems) == Point(item, "end", where, problems))
                {
                    problems.Add(where + ": the line starts and ends at the same point.");
                }

                CheckOptionalColor(item, "color", where, problems);
                break;

            case "polyline":
                ObjectEdits.Fields(where, kind, given, new[] { "points" }, new[] { "arrow", "color", "line_width_size" }, problems);
                if (given.Contains("points") && Points(item, where, problems).Distinct().Count() < 2)
                {
                    problems.Add(where + ": a polyline needs at least two different points.");
                }

                CheckOptionalColor(item, "color", where, problems);
                break;

            case "parameter":
                ObjectEdits.Fields(where, kind, given, new[] { "name", "value" }, new[] { "parent", "hidden", "location" }, problems);
                string name = ObjectEdits.Text(item, "name") ?? string.Empty;
                if (given.Contains("location"))
                {
                    Point(item, "location", where, problems);
                }

                TextProblems(item, "value", where, allowLineBreaks: false, problems);
                if (name.Trim().Length == 0 || name.Trim() != name || name.Any(char.IsControl))
                {
                    problems.Add(where + ": name must be non-empty without leading/trailing spaces or control characters.");
                }

                if (parent.Length == 0)
                {
                    // Sheet-level parameter!
                    ISch_Document sheet = Sheet(load: true);
                    if (sheet.GetState_SchParameterByName(name) != null)
                    {
                        problems.Add(where + ": the sheet already has a parameter " + SchEdit.Quote(name) + "; update it instead.");
                    }
                }
                else if (parent.StartsWith("@", StringComparison.Ordinal))
                {
                    string? rk = ResolveParentKind(parent, index, refKinds, where, problems);
                    if (rk != null && rk is not ("component" or "pin" or "parameter_set" or "sheet_symbol"))
                    {
                        problems.Add(where + ": parameters attach to the sheet, a component, pin, parameter_set, or sheet_symbol, not " + rk + ".");
                    }
                }
                else if (One(index, parent, where, problems) is Entry owner)
                {
                    if (owner.Item is ISch_Component component && owner.Kind == "component")
                    {
                        Locked(owner, where, problems);
                        if (SheetParameters.IsField(name))
                        {
                            problems.Add(where + ": " + name + " is a field of every component; update the component instead.");
                        }
                        else if (SheetParameters.IsSystem(name))
                        {
                            problems.Add(where + ": Altium does not allow adding its system parameter " + name + " to a component.");
                        }
                        else if (SheetParameters.Named(component, name).Count > 0)
                        {
                            problems.Add(where + ": the component already has a parameter " + SchEdit.Quote(name) + "; update it instead.");
                        }

                        Sign(signatures, parent, "add " + name.ToUpperInvariant() + "=" + ObjectEdits.Text(item, "value"));
                    }
                    else if (owner.Kind is not ("pin" or "parameter_set" or "sheet_symbol"))
                    {
                        problems.Add(where + ": parameters cannot be created on " + owner.Kind + ".");
                    }
                }

                break;

            default:
                problems.Add(where + ": create_objects does not support creating " + SchEdit.Quote(kind) + " on a sheet.");
                break;
        }
    }

    private (ISch_BasicContainer Item, string Id, string ParentId) Make(
        ISch_Document sheet,
        JsonElement item,
        string kind,
        string where,
        Dictionary<string, List<Entry>> index,
        Dictionary<string, (ISch_BasicContainer Item, string Id, string Kind)> createdRefs,
        Stack<Action> reverts)
    {
        var problems = new List<string>();
        ISch_ServerInterface server = LiveDesign.SchServer;
        string parentRef = ObjectEdits.Text(item, "parent") ?? string.Empty;

        // Child pin / body graphic / footprint_link on a placed or newly-synthesized component.
        if (parentRef.Length > 0 && (kind == "pin" || kind == "footprint_link" || SchematicHelpers.IsBodyGraphic(kind)))
        {
            (ISch_BasicContainer ownerObj, string parentId) = ResolveOwner(parentRef, index, createdRefs, where);
            var comp = (ISch_Component)ownerObj;
            if (kind == "footprint_link")
            {
                ISch_Implementation imp = SchLibEdit.CreateFootprintLink(comp, item, reverts);
                int idx = Math.Max(0, SchLibObjects.FootprintImplementations(comp).IndexOf(imp));
                return (imp, SchLibObjects.ImplementationId(imp, parentId, idx), parentId);
            }

            ISch_GraphicalObject childGraphic = SchLibEdit.CreateSymbolChild(server, comp, item, kind, Unit, reverts);
            return (childGraphic, childGraphic.GetState_UniqueId() ?? string.Empty, parentId);
        }

        if (kind == "parameter")
        {
            string name = ObjectEdits.Text(item, "name")!;
            string value = ObjectEdits.Text(item, "value")!;
            ISch_BasicContainer ownerContainer;
            string parentId;
            ISch_Parameter added;
            if (parentRef.Length == 0)
            {
                ownerContainer = sheet;
                parentId = string.Empty;
                if (!sheet.Add_Parameter(name, value, out added) || added == null)
                {
                    throw new OperationException(500, "edit_failed", where + ": Altium did not add sheet parameter " + SchEdit.Quote(name) + ".");
                }
            }
            else
            {
                (ownerContainer, parentId) = ResolveOwner(parentRef, index, createdRefs, where);
                bool ok = ownerContainer switch
                {
                    ISch_Component c => c.Add_Parameter(name, value, out added),
                    ISch_Pin p => p.Add_Parameter(name, value, out added),
                    ISch_ParameterSet ps => ps.Add_Parameter(name, value, out added),
                    ISch_SheetSymbol ss => ss.Add_Parameter(name, value, out added),
                    _ => throw new OperationException(409, "changes_refused", where + ": invalid parameter owner."),
                };
                if (!ok || added == null)
                {
                    throw new OperationException(500, "edit_failed", where + ": Altium did not add parameter " + SchEdit.Quote(name) + ".");
                }
            }

            added.SetState_Text(value);
            added.SetState_IsHidden(ObjectEdits.Flag(item, "hidden") ?? true);
            if (item.TryGetProperty("location", out _))
            {
                var (x, y) = Point(item, "location", where, problems);
                added.SetState_Location(new TLocation { X = x, Y = y });
            }
            else if (ownerContainer is ISch_GraphicalObject ownerGraphic)
            {
                // Anchor omitted child parameter locations to the owner instead of Altium's (-50, -250) default.
                TLocation ownerLoc = ownerGraphic.GetState_Location();
                added.SetState_Location(new TLocation { X = ownerLoc.X, Y = ownerLoc.Y - (200 * Lengths.CoordsPerMil) });
            }

            SchEdit.Register(ownerContainer, added);
            reverts.Push(() =>
            {
                RemoveParameter(ownerContainer, added);
                SchEdit.Register(ownerContainer, added);
            });
            return (added, added.GetState_UniqueId() ?? string.Empty, parentId);
        }

        if (kind == "sheet_entry")
        {
            (ISch_BasicContainer ownerObj, string parentId) = ResolveOwner(parentRef, index, createdRefs, where);
            var symbol = (ISch_SheetSymbol)ownerObj;
            var entry = (ISch_SheetEntry)server.SchObjectFactory(TObjectId.eSheetEntry, TObjectCreationMode.eCreate_Default);
            string entryName = ObjectEdits.Text(item, "name") ?? string.Empty;
            entry.SetState_Name(entryName);
            entry.SetState_Text(entryName);
            entry.SetState_Side(ParseEntrySide(ObjectEdits.Text(item, "entry_side")));
            int dist = item.TryGetProperty("distance_from_top", out JsonElement distEl)
                ? Lengths.ToCoord(distEl.GetDouble(), Unit)
                : 100 * Lengths.CoordsPerMil;
            entry.SetState_DistanceFromTop(dist);
            entry.SetState_IOType(ParsePortIo(ObjectEdits.Text(item, "io_type")));
            symbol.AddSchObject(entry);
            SchEdit.Register(symbol, entry);
            reverts.Push(() =>
            {
                symbol.RemoveSchObject(entry);
                SchEdit.Register(symbol, entry);
            });
            return (entry, entry.GetState_UniqueId() ?? string.Empty, parentId);
        }

        if (kind == "component")
        {
            ISch_Component comp = BuildSheetComponent(server, item, where);
            string curUid = (comp.GetState_UniqueId() ?? string.Empty).Trim();
            if (curUid.Length == 0 || index.ContainsKey(curUid))
            {
                try { comp.SetState_UniqueId(sheet.GenerateUniqueID()); } catch { }
            }

            sheet.AddSchObject(comp);
            SchEdit.Register(sheet, comp);
            reverts.Push(() =>
            {
                sheet.RemoveSchObject(comp);
                SchEdit.Register(sheet, comp);
            });
            return (comp, comp.GetState_UniqueId() ?? string.Empty, string.Empty);
        }

        ISch_GraphicalObject created;
        switch (kind)
        {
            case "wire":
                List<(int X, int Y)> wPts = Points(item, where, problems);
                var wire = (ISch_Wire)server.SchObjectFactory(TObjectId.eWire, TObjectCreationMode.eCreate_Default);
                wire.SetState_VerticesCount(wPts.Count);
                for (int idx = 0; idx < wPts.Count; idx++)
                {
                    wire.SetState_Vertex(idx + 1, new TLocation { X = wPts[idx].X, Y = wPts[idx].Y });
                }

                wire.SetState_Color(ParseColor(item, "color", WireColor));
                wire.SetState_LineWidth(ParseLineSize(item, TSize.eSmall));
                created = wire;
                break;

            case "bus":
                List<(int X, int Y)> bPts = Points(item, where, problems);
                var bus = (ISch_Bus)server.SchObjectFactory(TObjectId.eBus, TObjectCreationMode.eCreate_Default);
                bus.SetState_VerticesCount(bPts.Count);
                for (int idx = 0; idx < bPts.Count; idx++)
                {
                    bus.SetState_Vertex(idx + 1, new TLocation { X = bPts[idx].X, Y = bPts[idx].Y });
                }

                bus.SetState_Color(ParseColor(item, "color", BusColor));
                bus.SetState_LineWidth(ParseLineSize(item, TSize.eMedium));
                created = bus;
                break;

            case "bus_entry":
                var (bsx, bsy) = Point(item, "start", where, problems);
                var (bex, bey) = Point(item, "end", where, problems);
                var be = (ISch_BusEntry)server.SchObjectFactory(TObjectId.eBusEntry, TObjectCreationMode.eCreate_Default);
                be.SetState_Location(new TLocation { X = bsx, Y = bsy });
                be.SetState_Corner(new TLocation { X = bex, Y = bey });
                be.SetState_Color(ParseColor(item, "color", BusColor));
                be.SetState_LineWidth(ParseLineSize(item, TSize.eSmall));
                created = be;
                break;

            case "junction":
                var (jx, jy) = Point(item, "location", where, problems);
                var junc = (ISch_Junction)server.SchObjectFactory(TObjectId.eJunction, TObjectCreationMode.eCreate_Default);
                junc.SetState_Location(new TLocation { X = jx, Y = jy });
                if (ObjectEdits.Text(item, "color") is string jc && AltiumNames.TryAltiumColorFromHex(jc, out uint jCol))
                {
                    junc.SetState_Color(jCol);
                }

                created = junc;
                break;

            case "net_label":
                var (nlx, nly) = Point(item, "location", where, problems);
                var nl = (ISch_NetLabel)server.SchObjectFactory(TObjectId.eNetLabel, TObjectCreationMode.eCreate_Default);
                nl.SetState_Location(new TLocation { X = nlx, Y = nly });
                nl.SetState_Text(ObjectEdits.Text(item, "text") ?? string.Empty);
                int nlRot = ObjectEdits.Number(item, "rotation") is double nr && SchematicHelpers.TryQuarterTurn(nr, out int nn) ? nn : 0;
                nl.SetState_Orientation(SchLibObjects.ToRotationBy90(nlRot));
                nl.SetState_Color(ParseColor(item, "color", NetLabelColor));
                created = nl;
                break;

            case "port":
                var (ptx, pty) = Point(item, "location", where, problems);
                var port = (ISch_Port)server.SchObjectFactory(TObjectId.ePort, TObjectCreationMode.eCreate_Default);
                port.SetState_Location(new TLocation { X = ptx, Y = pty });
                string portText = ObjectEdits.Text(item, "text") ?? string.Empty;
                port.SetState_Name(portText);
                port.SetState_Text(portText);
                port.SetState_Width(item.TryGetProperty("width", out JsonElement pw) ? Lengths.ToCoord(pw.GetDouble(), Unit) : 600 * Lengths.CoordsPerMil);
                port.SetState_Height(item.TryGetProperty("height", out JsonElement ph) ? Lengths.ToCoord(ph.GetDouble(), Unit) : 100 * Lengths.CoordsPerMil);
                port.SetState_IOType(ParsePortIo(ObjectEdits.Text(item, "io_type")));
                created = port;
                break;

            case "power_port":
                var (ppx, ppy) = Point(item, "location", where, problems);
                var power = (ISch_PowerObject)server.SchObjectFactory(TObjectId.ePowerObject, TObjectCreationMode.eCreate_Default);
                power.SetState_Location(new TLocation { X = ppx, Y = ppy });
                power.SetState_Text(ObjectEdits.Text(item, "text") ?? string.Empty);
                int ppRot = ObjectEdits.Number(item, "rotation") is double pr && SchematicHelpers.TryQuarterTurn(pr, out int pn) ? pn : 90;
                power.SetState_Orientation(SchLibObjects.ToRotationBy90(ppRot));
                power.SetState_Style(ParsePowerStyle(ObjectEdits.Text(item, "power_style")));
                power.SetState_ShowNetName(ObjectEdits.Flag(item, "show_name") ?? true);
                created = power;
                break;

            case "no_erc":
                var (nex, ney) = Point(item, "location", where, problems);
                var noErc = (ISch_NoERC)server.SchObjectFactory(TObjectId.eNoERC, TObjectCreationMode.eCreate_Default);
                noErc.SetState_Location(new TLocation { X = nex, Y = ney });
                int neRot = ObjectEdits.Number(item, "rotation") is double ner && SchematicHelpers.TryQuarterTurn(ner, out int nen) ? nen : 0;
                noErc.SetOrientation(SchLibObjects.ToRotationBy90(neRot));
                created = noErc;
                break;

            case "parameter_set":
                var (psx, psy) = Point(item, "location", where, problems);
                var paramSet = (ISch_ParameterSet)server.SchObjectFactory(TObjectId.eParameterSet, TObjectCreationMode.eCreate_Default);
                paramSet.SetState_Location(new TLocation { X = psx, Y = psy });
                paramSet.SetState_Name(ObjectEdits.Text(item, "name") ?? string.Empty);
                int psRot = ObjectEdits.Number(item, "rotation") is double psr && SchematicHelpers.TryQuarterTurn(psr, out int psn) ? psn : 0;
                paramSet.SetState_Orientation(SchLibObjects.ToRotationBy90(psRot));
                created = paramSet;
                break;

            case "sheet_symbol":
                var (ssx, ssy) = Point(item, "location", where, problems);
                var sym = (ISch_SheetSymbol)server.SchObjectFactory(TObjectId.eSheetSymbol, TObjectCreationMode.eCreate_Default);
                sym.SetState_Location(new TLocation { X = ssx, Y = ssy });
                sym.SetState_XSize(Lengths.ToCoord(item.GetProperty("width").GetDouble(), Unit));
                sym.SetState_YSize(Lengths.ToCoord(item.GetProperty("height").GetDouble(), Unit));
                sym.GetState_SchSheetName()?.SetState_Text(ObjectEdits.Text(item, "sheet_name") ?? string.Empty);
                sym.GetState_SchSheetFileName()?.SetState_Text(ObjectEdits.Text(item, "file_name") ?? string.Empty);
                created = sym;
                break;

            case "off_sheet_connector":
                var (ox, oy) = Point(item, "location", where, problems);
                var osc = (ISch_CrossSheetConnector)server.SchObjectFactory(TObjectId.eCrossSheetConnector, TObjectCreationMode.eCreate_Default);
                osc.SetState_Location(new TLocation { X = ox, Y = oy });
                osc.SetState_Text(ObjectEdits.Text(item, "text") ?? string.Empty);
                int oRot = ObjectEdits.Number(item, "rotation") is double orr && SchematicHelpers.TryQuarterTurn(orr, out int on) ? on : 0;
                osc.SetState_Orientation(SchLibObjects.ToRotationBy90(oRot));
                created = osc;
                break;

            case "text":
                var (tx, ty) = Point(item, "location", where, problems);
                var label = (ISch_Label)server.SchObjectFactory(TObjectId.eLabel, TObjectCreationMode.eCreate_Default);
                label.SetState_Location(new TLocation { X = tx, Y = ty });
                label.SetState_Text(ObjectEdits.Text(item, "text") ?? string.Empty);
                int tRot = ObjectEdits.Number(item, "rotation") is double tr && SchematicHelpers.TryQuarterTurn(tr, out int tn) ? tn : 0;
                label.SetState_Orientation(SchLibObjects.ToRotationBy90(tRot));
                label.SetState_IsMirrored(ObjectEdits.Flag(item, "mirrored") ?? false);
                if (ObjectEdits.Text(item, "color") is string tc && AltiumNames.TryAltiumColorFromHex(tc, out uint tCol))
                {
                    label.SetState_Color(tCol);
                }

                if (ObjectEdits.Text(item, "justification") is string j && SchLibObjects.TryParseJustification(j, out TTextJustification jEnum))
                {
                    label.SetState_Justification(jEnum);
                }

                created = label;
                break;

            case "note":
                var (x1, y1) = Point(item, "corner1", where, problems);
                var (x2, y2) = Point(item, "corner2", where, problems);
                var note = (ISch_Note)server.SchObjectFactory(TObjectId.eNote, TObjectCreationMode.eCreate_Default);
                note.SetState_Location(new TLocation { X = Math.Min(x1, x2), Y = Math.Min(y1, y2) });
                note.SetState_Corner(new TLocation { X = Math.Max(x1, x2), Y = Math.Max(y1, y2) });
                note.SetState_Text(AltiumText(ObjectEdits.Text(item, "text")!));
                note.SetState_WordWrap(true);
                note.SetState_Author(Author);
                note.SetState_Collapsed(false);
                created = note;
                break;

            case "line":
                var (sx, sy) = Point(item, "start", where, problems);
                var (ex, ey) = Point(item, "end", where, problems);
                var line = (ISch_Line)server.SchObjectFactory(TObjectId.eLine, TObjectCreationMode.eCreate_Default);
                line.SetState_Location(new TLocation { X = sx, Y = sy });
                line.SetState_Corner(new TLocation { X = ex, Y = ey });
                line.SetState_LineWidth(ParseLineSize(item, TSize.eSmall));
                line.SetState_Color(ParseColor(item, "color", LineColor));
                created = line;
                break;

            default: // polyline
                List<(int X, int Y)> points = Points(item, where, problems);
                var polyline = (ISch_Polyline)server.SchObjectFactory(TObjectId.ePolyline, TObjectCreationMode.eCreate_Default);
                polyline.SetState_VerticesCount(points.Count);
                for (int i = 0; i < points.Count; i++)
                {
                    polyline.SetState_Vertex(i + 1, new TLocation { X = points[i].X, Y = points[i].Y });
                }

                polyline.SetState_LineWidth(ParseLineSize(item, TSize.eSmall));
                polyline.SetState_Color(ParseColor(item, "color", LineColor));
                if (ObjectEdits.Flag(item, "arrow") == true)
                {
                    polyline.SetState_EndLineShape(TLineShape.eLineShapeSolidArrow);
                    polyline.SetState_LineShapeSize(TSize.eSmall);
                }

                created = polyline;
                break;
        }

        sheet.AddSchObject(created);
        SchEdit.Register(sheet, created);
        reverts.Push(() =>
        {
            sheet.RemoveSchObject(created);
            SchEdit.Register(sheet, created);
        });
        return (created, created.GetState_UniqueId() ?? string.Empty, string.Empty);
    }

    private ISch_Component BuildSheetComponent(ISch_ServerInterface server, JsonElement item, string where)
    {
        var problems = new List<string>();
        var (x, y) = Point(item, "location", where, problems);
        string? libPath = ObjectEdits.Text(item, "library");
        string? libRef = ObjectEdits.Text(item, "lib_reference");
        string? srcKind = ObjectEdits.Text(item, "source_kind")?.Trim().ToLowerInvariant();
        string? cloudVaultGuid = ObjectEdits.Text(item, "vault_guid")?.Trim();
        string? cloudItemGuid = ObjectEdits.Text(item, "item_guid")?.Trim();
        string? cloudRevGuid = ObjectEdits.Text(item, "revision_guid")?.Trim();
        string? cloudHrid = ObjectEdits.Text(item, "hrid")?.Trim();
        bool isCloud = AgentMonkey.Core.A365.A365Helpers.IsCloudComponentSource(srcKind, cloudItemGuid, cloudRevGuid, cloudHrid);
        ISch_Component comp;

        if (isCloud)
        {
            comp = A365SyncAndVcsOperations.LoadCloudSchematicComponent(
                client, server, cloudVaultGuid, cloudItemGuid, cloudRevGuid, cloudHrid, where);
            comp.MoveToXY(x, y);
        }
        else if (!string.IsNullOrWhiteSpace(libPath))
        {
            // Library-backed placement: check live open (potentially unsaved) SchLib first, else load from file.
            ISch_Component? sourceSym = null;
            ISch_Lib? tempLib = null;
            try
            {
                if (server.GetSchDocumentByPath(libPath) is ISch_Lib openLib)
                {
                    sourceSym = openLib.GetState_SchComponentByLibRef(libRef!);
                }
                else
                {
                    tempLib = server.CreateSchLibrary();
                    tempLib.LoadFromFile(libPath);
                    sourceSym = tempLib.GetState_SchComponentByLibRef(libRef!);
                }

                if (sourceSym == null)
                {
                    throw OperationException.NotFound("symbol_not_found", where + ": library " + libPath + " has no symbol named " + SchEdit.Quote(libRef) + ".");
                }

                comp = (ISch_Component)(sourceSym.Replicate() ?? throw new OperationException(500, "create_failed", where + ": Altium did not replicate symbol " + libRef + "."));
                comp.SetState_SourceLibraryName(System.IO.Path.GetFileName(libPath));
                comp.SetState_LibraryPath(libPath);
            }
            finally
            {
                if (tempLib != null)
                {
                    server.DestroySchLibrary(ref tempLib);
                }
            }

            comp.MoveToXY(x, y);
        }
        else
        {
            // Direct in-sheet component synthesis (zero .SchLib needed!).
            // Use MoveToXY (not SetState_Location) so Altium moves Designator and Comment along with the component
            // instead of leaving them stranded at (-50, -150) / (-50, -250).
            comp = (ISch_Component)server.SchObjectFactory(TObjectId.eSchComponent, TObjectCreationMode.eCreate_Default);
            comp.MoveToXY(x, y);
            // Guarantee Designator and Comment sit right beside the synthesized component (never stranded near 0,0).
            if (comp.GetState_SchDesignator() is ISch_Designator synthDes)
            {
                synthDes.SetState_Location(new TLocation { X = x, Y = y + (100 * Lengths.CoordsPerMil) });
            }

            if (comp.GetState_SchComment() is ISch_Parameter synthCom)
            {
                synthCom.SetState_Location(new TLocation { X = x, Y = y - (100 * Lengths.CoordsPerMil) });
            }

            comp.SetState_LibReference(string.IsNullOrWhiteSpace(libRef) ? "CUSTOM_PART" : libRef!.Trim());
            comp.SetState_SourceLibraryName("*");
            int partCount = item.TryGetProperty("part_count", out JsonElement pc) ? pc.GetInt32() : 1;
            comp.SetState_PartCountNoPart0(Math.Max(1, partCount));

            if (ObjectEdits.Text(item, "component_kind") is string ck && SchLibObjects.TryParseComponentKind(ck, out TComponentKind ckEnum))
            {
                comp.SetState_ComponentKind(ckEnum);
            }
        }

        if (ObjectEdits.Text(item, "designator") is string des)
        {
            comp.GetState_SchDesignator()?.SetState_Text(des);
        }
        else if (string.IsNullOrWhiteSpace(comp.GetState_SchDesignator()?.GetState_Text()))
        {
            comp.GetState_SchDesignator()?.SetState_Text("U?");
        }

        if (ObjectEdits.Text(item, "comment") is string comment)
        {
            comp.GetState_SchComment()?.SetState_Text(comment);
        }

        if (ObjectEdits.Text(item, "description") is string desc)
        {
            comp.SetState_ComponentDescription(desc);
        }

        if (item.TryGetProperty("part", out JsonElement partEl))
        {
            comp.SetState_CurrentPartID(partEl.GetInt32());
        }
        else if (comp.GetState_CurrentPartID() <= 0)
        {
            comp.SetState_CurrentPartID(1);
        }

        if (ObjectEdits.Flag(item, "pins_moveable") is bool pm)
        {
            comp.SetState_PinsMoveable(pm);
        }

        if (ObjectEdits.Number(item, "rotation") is double rot && SchematicHelpers.TryQuarterTurn(rot, out int normRot) && normRot != 0)
        {
            comp.RotateBy90(new TLocation { X = x, Y = y }, SchLibObjects.ToRotationBy90(normRot));
        }

        if (ObjectEdits.Flag(item, "mirrored") == true)
        {
            comp.Mirror(new TLocation { X = x, Y = y });
        }

        return comp;
    }

    // -----------------------------------------------------------------------
    // update_objects
    // -----------------------------------------------------------------------

    public EditResult Update(List<JsonElement> changes, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, List<Entry>> index = Index(Sheet(load: true));
        var signatures = new Dictionary<string, List<string>>(StringComparer.Ordinal);
        var seen = new HashSet<string>(StringComparer.Ordinal);
        var unlockingIds = new HashSet<string>(StringComparer.Ordinal);
        foreach (JsonElement ch in changes)
        {
            string cid = ObjectEdits.Text(ch, "id") ?? string.Empty;
            if (cid.Length > 0 && ch.TryGetProperty("set", out JsonElement chSet) &&
                chSet.TryGetProperty("locked", out JsonElement lockVal) && lockVal.ValueKind == JsonValueKind.False)
            {
                unlockingIds.Add(cid);
            }
        }

        bool editsLibraryLinkedChild = false;

        for (int i = 0; i < changes.Count; i++)
        {
            string where = "changes[" + i + "]";
            string id = ObjectEdits.Text(changes[i], "id") ?? string.Empty;
            if (!seen.Add(id))
            {
                problems.Add(where + ": " + id + " appears in an earlier change; give each object's fields in one change.");
            }
            else if (One(index, id, where, problems) is Entry entry)
            {
                CheckUpdate(changes[i], where, entry, unlockingIds, signatures, problems);
                if (entry.Component != null && entry.Kind != "parameter" && entry.Kind != "footprint_link")
                {
                    string srcLib = entry.Component.GetState_SourceLibraryName() ?? string.Empty;
                    if (srcLib.Length > 0 && srcLib != "*")
                    {
                        editsLibraryLinkedChild = true;
                    }
                }
            }
        }

        PartsInStep(index, signatures, problems);
        Refuse(problems);

        var result = new EditResult();
        if (editsLibraryLinkedChild)
        {
            result.Notes.Add("Edited child symbol geometry directly on a placed component linked to a source library; local sheet geometry now diverges from the source library.");
        }

        if (dryRun)
        {
            result.Updated.AddRange(changes.Select(change => Read(One(index, ObjectEdits.Text(change, "id")!, string.Empty, problems)!)));
            return result;
        }

        IServerDocument server = SchEdit.OpenClientDocument(client, Path);
        ISch_Document sheet = Sheet(load: false);
        index = Index(sheet);
        ISch_RobotManager robots = LiveDesign.SchServer.GetState_RobotManager();
        var entries = new List<Entry>();
        Run(sheet, "update_objects", reverts =>
        {
            // Apply parent component updates before component-owned children; unlock before other fields and lock last.
            var orderedChanges = changes
                .Select((ch, idx) => (Change: ch, Where: "changes[" + idx + "]", Entry: One(index, ObjectEdits.Text(ch, "id")!, "changes[" + idx + "]", problems) ?? throw new OperationException(409, "changes_refused", "changes[" + idx + "]: the object is gone.")))
                .OrderBy(item => item.Entry.Component != null ? 1 : 0)
                .ToList();
            foreach (var (change, where, entry) in orderedChanges)
            {
                JsonElement set = change.GetProperty("set");
                foreach (JsonProperty field in set.EnumerateObject().OrderBy(f => f.Name == "locked" ? (f.Value.ValueKind == JsonValueKind.False ? 0 : 2) : 1))
                {
                    Apply(entry, field, where, robots, reverts);
                }

                entries.Add(entry);
            }
        });
        server.SetModified(true);
        result.Updated.AddRange(entries.Select(Read));
        return result;
    }

    private static string[] AllowedUpdateFields(Entry entry)
    {
        bool ownedByComponent = entry.Component != null;
        return entry.Kind switch
        {
            "component" => new[]
            {
                "location", "rotation", "mirrored", "pins_moveable", "designator", "comment", "description", "lib_reference",
                "component_kind", "part", "display_mode", "locked",
                "designator_font_name", "designator_font_size", "designator_font_bold",
                "comment_font_name", "comment_font_size", "comment_font_bold",
            },
            "pin" => new[]
            {
                "location", "length", "rotation", "name", "designator", "electrical_type", "hidden", "hidden_net_name",
                "show_name", "show_designator", "part", "description", "color", "locked",
                "symbol_inner", "symbol_outer", "symbol_inner_edge", "symbol_outer_edge",
                "name_font_name", "name_font_size", "name_font_bold", "name_font_italic", "name_color",
                "designator_font_name", "designator_font_size", "designator_font_bold", "designator_font_italic", "designator_color",
                "defined_functions", "selected_functions",
            },
            "parameter" => new[] { "value", "hidden", "location", "rotation", "color", "justification", "autoposition", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
            "footprint_link" => new[] { "model_name", "library", "description", "is_current" },
            "wire" or "bus" => new[] { "points", "color", "line_width_size", "locked" },
            "polyline" => ownedByComponent
                ? new[] { "points", "color", "line_width_size", "part", "locked" }
                : new[] { "points", "color", "line_width_size", "locked" },
            "line" => ownedByComponent
                ? new[] { "start", "end", "color", "line_width_size", "part", "locked" }
                : new[] { "start", "end", "color", "line_width_size", "locked" },
            "bus_entry" => new[] { "start", "end", "color", "line_width_size", "locked" },
            "net_label" => new[] { "location", "text", "name", "rotation", "color", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
            "off_sheet_connector" => new[] { "location", "text", "name", "rotation", "color", "locked" },
            "port" => new[] { "location", "name", "text", "width", "height", "io_type", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
            "power_port" => new[] { "location", "text", "name", "rotation", "power_style", "show_name", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
            "sheet_symbol" => new[] { "location", "width", "height", "sheet_name", "file_name", "locked" },
            "sheet_entry" => new[] { "name", "text", "entry_side", "distance_from_top", "io_type", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
            "harness_entry" => new[] { "name", "text", "entry_side", "distance_from_top", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
            "parameter_set" => new[] { "location", "name", "rotation", "locked" },
            "junction" => new[] { "location", "color", "locked" },
            "no_erc" => new[] { "location", "rotation", "locked" },
            "text" => ownedByComponent
                ? new[] { "location", "text", "rotation", "mirrored", "color", "justification", "part", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" }
                : new[] { "location", "text", "rotation", "mirrored", "color", "justification", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
            "note" or "text_frame" => new[] { "corner1", "corner2", "text", "color", "area_color", "filled", "transparent", "line_width_size", "locked", "font_name", "font_size", "font_bold", "font_italic", "font_underline" },
            "rectangle" => ownedByComponent
                ? new[] { "corner1", "corner2", "line_width_size", "color", "area_color", "filled", "transparent", "part", "locked" }
                : new[] { "corner1", "corner2", "line_width_size", "color", "area_color", "filled", "transparent", "locked" },
            "rounded_rectangle" => ownedByComponent
                ? new[] { "corner1", "corner2", "corner_x_radius", "corner_y_radius", "line_width_size", "color", "area_color", "filled", "transparent", "part", "locked" }
                : new[] { "corner1", "corner2", "corner_x_radius", "corner_y_radius", "line_width_size", "color", "area_color", "filled", "transparent", "locked" },
            "polygon" => ownedByComponent
                ? new[] { "points", "line_width_size", "color", "area_color", "filled", "transparent", "part", "locked" }
                : new[] { "points", "line_width_size", "color", "area_color", "filled", "transparent", "locked" },
            "arc" => ownedByComponent
                ? new[] { "center", "radius", "start_angle", "end_angle", "line_width_size", "color", "part", "locked" }
                : new[] { "center", "radius", "start_angle", "end_angle", "line_width_size", "color", "locked" },
            "ellipse" => ownedByComponent
                ? new[] { "center", "radius", "secondary_radius", "line_width_size", "color", "area_color", "filled", "transparent", "part", "locked" }
                : new[] { "center", "radius", "secondary_radius", "line_width_size", "color", "area_color", "filled", "transparent", "locked" },
            _ => Array.Empty<string>(),
        };
    }

    private void CheckUpdate(JsonElement change, string where, Entry entry, HashSet<string> unlockingIds, Dictionary<string, List<string>> signatures, List<string> problems)
    {
        where += " (" + entry.Kind + " " + ObjectEdits.Text(change, "id") + ")";
        string[] fields = AllowedUpdateFields(entry);
        if (fields.Length == 0)
        {
            problems.Add(where + ": update_objects cannot change a " + entry.Kind + ".");
            return;
        }

        JsonElement set = change.GetProperty("set");
        JsonElement expect = change.GetProperty("expect");
        bool unlocking = set.TryGetProperty("locked", out JsonElement lockVal) && lockVal.ValueKind == JsonValueKind.False;
        if (!unlocking)
        {
            Locked(entry, where, problems);
        }

        if (entry.Component != null && entry.Component.GetState_GraphicallyLocked() &&
            !unlockingIds.Contains(entry.Component.GetState_UniqueId() ?? string.Empty))
        {
            problems.Add(where + ": parent component " + SheetParameters.Designator(entry.Component) + " is locked; unlock it first.");
        }

        var setNames = set.EnumerateObject().Select(field => field.Name).ToHashSet(StringComparer.Ordinal);
        var expectNames = expect.EnumerateObject().Select(field => field.Name).ToHashSet(StringComparer.Ordinal);
        if (setNames.Count == 0)
        {
            problems.Add(where + ": set names no field to change.");
        }

        foreach (string name in setNames.Where(name => !fields.Contains(name)))
        {
            problems.Add(where + ": a " + entry.Kind + "'s " + name + " cannot be changed here.");
        }

        if (!setNames.SetEquals(expectNames))
        {
            problems.Add(where + ": expect must give the current value of exactly the fields in set (" + string.Join(", ", setNames) + ").");
        }

        if (entry.Kind is "port" or "sheet_entry" or "harness_entry" or "net_label" or "off_sheet_connector" or "power_port" &&
            set.TryGetProperty("name", out JsonElement setNameEl) &&
            set.TryGetProperty("text", out JsonElement setTextEl) &&
            !string.Equals(JsonToken(setNameEl), JsonToken(setTextEl), StringComparison.Ordinal))
        {
            problems.Add(where + ": name and text refer to the same label on a " + entry.Kind + "; pass one or give both the same value.");
        }

        foreach (JsonProperty field in set.EnumerateObject().Where(field => fields.Contains(field.Name)))
        {
            string current = CurrentToken(entry, field.Name);
            if (expect.TryGetProperty(field.Name, out JsonElement expected))
            {
                if (!TryJsonToken(expected, field.Name, where + ".expect." + field.Name, problems, out string expectedToken))
                {
                    continue;
                }

                if (field.Name is "symbol_inner" or "symbol_outer" or "symbol_inner_edge" or "symbol_outer_edge")
                {
                    expectedToken = expectedToken.Length == 0 ? "NONE" : SchematicHelpers.CanonicalIeeeSymbol(expectedToken);
                }
                else if (field.Name == "text" && entry.Kind is "note" or "text_frame")
                {
                    expectedToken = NormalizeLineBreaks(expectedToken);
                }

                bool matches = field.Name is "color" or "area_color" or "name_color" or "designator_color"
                    ? string.Equals(expectedToken, current, StringComparison.OrdinalIgnoreCase)
                    : string.Equals(expectedToken, current, StringComparison.Ordinal);
                if (!matches)
                {
                    problems.Add(where + ": " + field.Name + " is " + SchEdit.Quote(current) + ", not the expected " + SchEdit.Quote(expectedToken) + ".");
                }
            }

            ValidateUpdateFieldValue(entry, field, set, where, problems);

            if (field.Name is "comment" or "description" or "component_kind" && entry.Kind == "component")
            {
                Sign(signatures, ObjectEdits.Text(change, "id")!, "set " + field.Name.ToUpperInvariant() + "=" + JsonToken(field.Value));
            }
            else if (entry.Kind == "parameter" && entry.Component != null && entry.OwnerContainer == entry.Component && field.Name is "value" or "hidden")
            {
                Sign(signatures, entry.Parent, "set " + ((ISch_Parameter)entry.Item).GetState_Name().ToUpperInvariant() + "." + field.Name + "=" + JsonToken(field.Value));
            }
        }
    }

    private void ValidateUpdateFieldValue(Entry entry, JsonProperty field, JsonElement set, string where, List<string> problems)
    {
        switch (field.Name)
        {
            case "location":
            case "start":
            case "end":
            case "center":
            case "corner1":
            case "corner2":
                _ = TryParseLocation(field.Value, where + "." + field.Name, problems, out _);
                if (entry.Item is ISch_Line line && field.Name == "start")
                {
                    TLocation effStart = TryParseLocation(field.Value, string.Empty, new List<string>(), out TLocation ps) ? ps : line.GetState_Location();
                    TLocation effEnd = set.TryGetProperty("end", out JsonElement eEl) && TryParseLocation(eEl, string.Empty, new List<string>(), out TLocation pe) ? pe : line.GetState_Corner();
                    if (effStart.X == effEnd.X && effStart.Y == effEnd.Y)
                    {
                        problems.Add(where + ": line start and end must be distinct points.");
                    }
                }
                else if (entry.Item is ISch_Line line2 && field.Name == "end" && !set.TryGetProperty("start", out _))
                {
                    TLocation effStart = line2.GetState_Location();
                    if (TryParseLocation(field.Value, string.Empty, new List<string>(), out TLocation pe) && effStart.X == pe.X && effStart.Y == pe.Y)
                    {
                        problems.Add(where + ": line start and end must be distinct points.");
                    }
                }
                else if (entry.Item is ISch_TextFrame frame && (field.Name == "corner1" || (field.Name == "corner2" && !set.TryGetProperty("corner1", out _))))
                {
                    TLocation c1 = set.TryGetProperty("corner1", out JsonElement c1El) && TryParseLocation(c1El, string.Empty, new List<string>(), out TLocation pc1) ? pc1 : frame.GetState_Location();
                    TLocation c2 = set.TryGetProperty("corner2", out JsonElement c2El) && TryParseLocation(c2El, string.Empty, new List<string>(), out TLocation pc2) ? pc2 : frame.GetState_Corner();
                    if (c1.X == c2.X || c1.Y == c2.Y)
                    {
                        problems.Add(where + ": " + entry.Kind + " corner1 and corner2 must span non-zero width and height.");
                    }
                }

                break;
            case "points":
                if (field.Value.ValueKind != JsonValueKind.Array)
                {
                    problems.Add(where + ": points must be an array of {x, y} points.");
                    break;
                }

                int minPts = entry.Kind == "polygon" ? 3 : 2;
                int ptCount = 0;
                foreach (JsonElement pt in field.Value.EnumerateArray())
                {
                    _ = TryParseLocation(pt, where + ".points[" + ptCount + "]", problems, out _);
                    ptCount++;
                }

                if (ptCount < minPts || ptCount > 10000)
                {
                    problems.Add(where + ": " + entry.Kind + " points must have between " + minPts + " and 10000 vertices.");
                }

                break;
            case "radius":
            case "secondary_radius":
            case "width":
            case "height":
                CheckCoordLength(field.Value, where + "." + field.Name, allowZero: false, problems);
                break;
            case "length":
            case "corner_x_radius":
            case "corner_y_radius":
            case "distance_from_top":
                CheckCoordLength(field.Value, where + "." + field.Name, allowZero: true, problems);
                break;
            case "part":
                if (field.Value.ValueKind != JsonValueKind.Number || !field.Value.TryGetInt32(out int partVal))
                {
                    problems.Add(where + ": part must be an integer.");
                    break;
                }

                if (entry.Item is ISch_Component partComp)
                {
                    int maxPart = Math.Max(1, partComp.GetState_PartCountNoPart0());
                    if (partVal < 1 || partVal > maxPart)
                    {
                        problems.Add(where + ": part must be between 1 and " + maxPart + ".");
                    }
                }
                else if (entry.Component != null)
                {
                    int maxPart = Math.Max(1, entry.Component.GetState_PartCountNoPart0());
                    if (partVal < 0 || partVal > maxPart)
                    {
                        problems.Add(where + ": part must be 0 (shared) or between 1 and " + maxPart + ".");
                    }
                }

                break;
            case "display_mode":
                if (field.Value.ValueKind != JsonValueKind.Number || !field.Value.TryGetInt32(out int dmVal))
                {
                    problems.Add(where + ": display_mode must be an integer.");
                    break;
                }

                int maxModes = entry.Item is ISch_Component dmComp ? Math.Max(1, dmComp.GetState_DisplayModeCount()) : 1;
                if (dmVal < 0 || dmVal >= maxModes)
                {
                    problems.Add(where + ": display_mode must be between 0 and " + (maxModes - 1) + ".");
                }

                break;
            case "font_size":
            case "name_font_size":
            case "designator_font_size":
            case "comment_font_size":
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
            case "component_kind":
                if (field.Value.ValueKind != JsonValueKind.String || !SchLibObjects.TryParseComponentKind(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown component_kind " + SchEdit.Quote(field.Value.ValueKind == JsonValueKind.String ? field.Value.GetString() ?? string.Empty : string.Empty) + ".");
                }

                break;
            case "electrical_type":
                if (field.Value.ValueKind != JsonValueKind.String || !SchLibObjects.TryParsePinElectrical(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown electrical_type " + SchEdit.Quote(field.Value.ValueKind == JsonValueKind.String ? field.Value.GetString() ?? string.Empty : string.Empty) + ".");
                }

                break;
            case "line_width_size":
                if (field.Value.ValueKind != JsonValueKind.String || !SchLibObjects.TryParseLineWidthSize(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown line_width_size " + SchEdit.Quote(field.Value.ValueKind == JsonValueKind.String ? field.Value.GetString() ?? string.Empty : string.Empty) + ".");
                }

                break;
            case "justification":
                if (field.Value.ValueKind != JsonValueKind.String || !SchLibObjects.TryParseJustification(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown justification " + SchEdit.Quote(field.Value.ValueKind == JsonValueKind.String ? field.Value.GetString() ?? string.Empty : string.Empty) + ".");
                }

                break;
            case "io_type":
                if (field.Value.ValueKind != JsonValueKind.String || !TryParsePortIo(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown io_type " + SchEdit.Quote(field.Value.ValueKind == JsonValueKind.String ? field.Value.GetString() ?? string.Empty : string.Empty) + ".");
                }

                break;
            case "entry_side":
                if (field.Value.ValueKind != JsonValueKind.String || !TryParseEntrySide(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown entry_side " + SchEdit.Quote(field.Value.ValueKind == JsonValueKind.String ? field.Value.GetString() ?? string.Empty : string.Empty) + ".");
                }

                break;
            case "power_style":
                if (field.Value.ValueKind != JsonValueKind.String || !TryParsePowerStyle(field.Value.GetString(), out _))
                {
                    problems.Add(where + ": unknown power_style " + SchEdit.Quote(field.Value.ValueKind == JsonValueKind.String ? field.Value.GetString() ?? string.Empty : string.Empty) + ".");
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
            case "text":
                if (entry.Kind is "note" or "text_frame")
                {
                    TextProblems(set, "text", where, allowLineBreaks: true, problems);
                }

                break;
        }
    }

    private string CurrentToken(Entry entry, string field)
    {
        if (field == "locked" && entry.Item is ISch_GraphicalObject lockedG)
        {
            return BoolToken(lockedG.GetState_GraphicallyLocked());
        }

        return entry.Item switch
        {
            ISch_Component comp => field switch
            {
                "location" => PointToken(comp.GetState_Location()),
                "rotation" => ((int)comp.GetState_Orientation() * 90).ToString(CultureInfo.InvariantCulture),
                "mirrored" => BoolToken(comp.GetState_IsMirrored()),
                "pins_moveable" => BoolToken(comp.GetState_PinsMoveable()),
                "designator" => comp.GetState_SchDesignator()?.GetState_Text() ?? string.Empty,
                "comment" => comp.GetState_SchComment()?.GetState_Text() ?? string.Empty,
                "description" => comp.GetState_ComponentDescription() ?? string.Empty,
                "lib_reference" => comp.GetState_LibReference() ?? string.Empty,
                "component_kind" => SchematicHelpers.CanonicalComponentKind(comp.GetState_ComponentKind().ToString()),
                "part" => comp.GetState_CurrentPartID().ToString(CultureInfo.InvariantCulture),
                "display_mode" => ((int)comp.GetState_DisplayMode()).ToString(CultureInfo.InvariantCulture),
                _ when field.StartsWith("designator_font_", StringComparison.Ordinal) => comp.GetState_SchDesignator() is ISch_Designator df ? SchFontHelpers.CurrentFontToken(df.GetState_FontId(), field, "designator_font_") : string.Empty,
                _ when field.StartsWith("comment_font_", StringComparison.Ordinal) => comp.GetState_SchComment() is ISch_Parameter cf ? SchFontHelpers.CurrentFontToken(cf.GetState_FontId(), field, "comment_font_") : string.Empty,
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
        ISch_Port port => field switch
        {
            "location" => PointToken(port.GetState_Location()),
            "name" or "text" => port.GetState_Name() ?? port.GetState_Text() ?? string.Empty,
            "width" => LengthToken(port.GetState_Width()),
            "height" => LengthToken(port.GetState_Height()),
            "io_type" => SchematicHelpers.CanonicalPortIo(port.GetState_IOType().ToString()),
            _ when SchFontHelpers.IsFontField(field) => SchFontHelpers.CurrentFontToken(port.GetState_FontId(), field),
            _ => string.Empty,
        },
        ISch_CrossSheetConnector osc => field switch
        {
            "location" => PointToken(osc.GetState_Location()),
            "text" or "name" => osc.GetState_Text() ?? string.Empty,
            "rotation" => ((int)osc.GetState_Orientation() * 90).ToString(CultureInfo.InvariantCulture),
            "color" => AltiumNames.ColorHexFromAltium(osc.GetState_Color()),
            _ => string.Empty,
        },
        ISch_PowerObject power => field switch
        {
            "location" => PointToken(power.GetState_Location()),
            "text" or "name" => power.GetState_Text() ?? string.Empty,
            "rotation" => ((int)power.GetState_Orientation() * 90).ToString(CultureInfo.InvariantCulture),
            "power_style" => SchematicHelpers.CanonicalPowerStyle(power.GetState_Style().ToString()),
            "show_name" => BoolToken(power.GetState_ShowNetName()),
            _ when SchFontHelpers.IsFontField(field) => SchFontHelpers.CurrentFontToken(power.GetState_FontId(), field),
            _ => string.Empty,
        },
        ISch_SheetSymbol sym => field switch
        {
            "location" => PointToken(sym.GetState_Location()),
            "width" => LengthToken(sym.GetState_XSize()),
            "height" => LengthToken(sym.GetState_YSize()),
            "sheet_name" => sym.GetState_SchSheetName()?.GetState_Text() ?? string.Empty,
            "file_name" => sym.GetState_SchSheetFileName()?.GetState_Text() ?? string.Empty,
            _ => string.Empty,
        },
        ISch_SheetEntry se => field switch
        {
            "name" or "text" => se.GetState_Name() ?? se.GetState_Text() ?? string.Empty,
            "entry_side" => SchematicHelpers.CanonicalEntrySide(se.GetState_Side().ToString()),
            "distance_from_top" => LengthToken(se.GetState_DistanceFromTop()),
            "io_type" => SchematicHelpers.CanonicalPortIo(se.GetState_IOType().ToString()),
            _ when SchFontHelpers.IsFontField(field) => SchFontHelpers.CurrentFontToken(se.GetState_TextFontID(), field),
            _ => string.Empty,
        },
        ISch_HarnessEntry he => field switch
        {
            "name" => he.GetState_Name() ?? he.GetState_Text() ?? string.Empty,
            "text" => he.GetState_Text() ?? he.GetState_Name() ?? string.Empty,
            "entry_side" => SchematicHelpers.CanonicalEntrySide(he.GetState_Side().ToString()),
            "distance_from_top" => LengthToken(he.GetState_DistanceFromTop()),
            _ when SchFontHelpers.IsFontField(field) => SchFontHelpers.CurrentFontToken(he.GetState_TextFontID(), field),
            _ => string.Empty,
        },
        ISch_ParameterSet ps => field switch
        {
            "location" => PointToken(ps.GetState_Location()),
            "name" => ps.GetState_Name() ?? string.Empty,
            "rotation" => ((int)ps.GetState_Orientation() * 90).ToString(CultureInfo.InvariantCulture),
            _ => string.Empty,
        },
        ISch_NetLabel nl => field switch
        {
            "location" => PointToken(nl.GetState_Location()),
            "text" or "name" => nl.GetState_Text() ?? string.Empty,
            "rotation" => ((int)nl.GetState_Orientation() * 90).ToString(CultureInfo.InvariantCulture),
            "color" => AltiumNames.ColorHexFromAltium(nl.GetState_Color()),
            _ when SchFontHelpers.IsFontField(field) => SchFontHelpers.CurrentFontToken(nl.GetState_FontId(), field),
            _ => string.Empty,
        },
        ISch_TextFrame frame => field switch
        {
            "corner1" => PointToken(frame.GetState_Location()),
            "corner2" => PointToken(frame.GetState_Corner()),
            "text" => NormalizeLineBreaks(frame.GetState_Text() ?? string.Empty),
            "color" => AltiumNames.ColorHexFromAltium(frame.GetState_Color()),
            "area_color" => AltiumNames.ColorHexFromAltium(frame.GetState_AreaColor()),
            "filled" => BoolToken(frame.GetState_IsSolid()),
            "transparent" => BoolToken(frame.GetState_Transparent()),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(frame.GetState_LineWidth().ToString()),
            _ when SchFontHelpers.IsFontField(field) => SchFontHelpers.CurrentFontToken(frame.GetState_FontId(), field),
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
        ISch_Polyline poly => field switch
        {
            "points" => PointsToken(Enumerable.Range(1, poly.GetState_VerticesCount()).Select(poly.GetState_Vertex)),
            "color" => AltiumNames.ColorHexFromAltium(poly.GetState_Color()),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(poly.GetState_LineWidth().ToString()),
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
        ISch_BusEntry be => field switch
        {
            "start" => PointToken(be.GetState_Location()),
            "end" => PointToken(be.GetState_Corner()),
            "color" => AltiumNames.ColorHexFromAltium(be.GetState_Color()),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(be.GetState_LineWidth().ToString()),
            _ => string.Empty,
        },
        ISch_NoERC noErc => field switch
        {
            "location" => PointToken(noErc.GetState_Location()),
            "rotation" => ((int)noErc.GetOrientation() * 90).ToString(CultureInfo.InvariantCulture),
            _ => string.Empty,
        },
        ISch_Junction junc => field switch
        {
            "location" => PointToken(junc.GetState_Location()),
            "color" => AltiumNames.ColorHexFromAltium(junc.GetState_Color()),
            _ => string.Empty,
        },
        ISch_Line line => field switch
        {
            "start" => PointToken(line.GetState_Location()),
            "end" => PointToken(line.GetState_Corner()),
            "color" => AltiumNames.ColorHexFromAltium(line.GetState_Color()),
            "line_width_size" => SchematicHelpers.CanonicalLineWidthSize(line.GetState_LineWidth().ToString()),
            "part" => line.GetState_OwnerPartId().ToString(CultureInfo.InvariantCulture),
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

    private void Apply(Entry entry, JsonProperty field, string where, ISch_RobotManager robots, Stack<Action> reverts)
    {
        ISch_BasicContainer item = entry.Item;
        ISch_BasicContainer target = item;
        Action apply;
        Action revert;

        if (field.Name == "locked" && item is ISch_GraphicalObject lockedObj)
        {
            bool oldLocked = lockedObj.GetState_GraphicallyLocked();
            bool newLocked = field.Value.GetBoolean();
            Modify(robots, target, () => lockedObj.SetState_GraphicallyLocked(newLocked));
            reverts.Push(() => Modify(robots, target, () => lockedObj.SetState_GraphicallyLocked(oldLocked)));
            return;
        }

        switch (item)
        {
            case ISch_Component comp:
                switch (field.Name)
                {
                    case "location":
                        TLocation oldLoc = comp.GetState_Location();
                        TLocation newLoc = ToLocation(field.Value);
                        apply = () => comp.MoveToXY(newLoc.X, newLoc.Y);
                        revert = () => comp.MoveToXY(oldLoc.X, oldLoc.Y);
                        break;
                    case "rotation":
                        TLocation pivot = comp.GetState_Location();
                        int oldRot = (int)comp.GetState_Orientation() * 90;
                        SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out int newRot);
                        int delta = ((newRot - oldRot) % 360 + 360) % 360;
                        int revDelta = ((oldRot - newRot) % 360 + 360) % 360;
                        apply = () => { if (delta != 0) comp.RotateBy90(pivot, SchLibObjects.ToRotationBy90(delta)); };
                        revert = () => { if (revDelta != 0) comp.RotateBy90(pivot, SchLibObjects.ToRotationBy90(revDelta)); };
                        break;
                    case "mirrored":
                        TLocation axis = comp.GetState_Location();
                        bool oldMir = comp.GetState_IsMirrored();
                        bool newMir = field.Value.GetBoolean();
                        apply = () => { if (oldMir != newMir) comp.Mirror(axis); };
                        revert = () => { if (oldMir != newMir) comp.Mirror(axis); };
                        break;
                    case "pins_moveable":
                        bool oldPm = comp.GetState_PinsMoveable();
                        bool newPm = field.Value.GetBoolean();
                        apply = () => comp.SetState_PinsMoveable(newPm);
                        revert = () => comp.SetState_PinsMoveable(oldPm);
                        break;
                    case "designator":
                        ISch_Designator des = comp.GetState_SchDesignator() ??
                            throw new OperationException(500, "edit_failed", where + ": the component has no Designator.");
                        target = des;
                        string oldDes = des.GetState_Text() ?? string.Empty;
                        string newDes = field.Value.GetString() ?? string.Empty;
                        apply = () => des.SetState_Text(newDes);
                        revert = () => des.SetState_Text(oldDes);
                        break;
                    case "comment":
                        ISch_Parameter comment = SheetParameters.Named(comp, "Comment").FirstOrDefault() ?? comp.GetState_SchComment() ??
                            throw new OperationException(500, "edit_failed", where + ": the component has no Comment parameter.");
                        target = comment;
                        string oldCom = comment.GetState_Text() ?? string.Empty;
                        string newCom = field.Value.GetString() ?? string.Empty;
                        apply = () => comment.SetState_Text(newCom);
                        revert = () => comment.SetState_Text(oldCom);
                        break;
                    case "description":
                        string oldDesc = comp.GetState_ComponentDescription() ?? string.Empty;
                        string newDesc = field.Value.GetString() ?? string.Empty;
                        apply = () => comp.SetState_ComponentDescription(newDesc);
                        revert = () => comp.SetState_ComponentDescription(oldDesc);
                        break;
                    case "part":
                        int oldPart = comp.GetState_CurrentPartID();
                        int newPart = field.Value.GetInt32();
                        apply = () => comp.SetState_CurrentPartID(newPart);
                        revert = () => comp.SetState_CurrentPartID(oldPart);
                        break;
                    case "display_mode":
                        byte oldMode = comp.GetState_DisplayMode();
                        byte newMode = (byte)Math.Clamp(field.Value.GetInt32(), 0, 255);
                        apply = () => comp.SetState_DisplayMode(newMode);
                        revert = () => comp.SetState_DisplayMode(oldMode);
                        break;
                    case "designator_font_name":
                    case "designator_font_size":
                    case "designator_font_bold":
                    {
                        ISch_Designator df = comp.GetState_SchDesignator() ??
                            throw new OperationException(500, "edit_failed", where + ": the component has no Designator.");
                        target = df;
                        (apply, revert) = SchFontHelpers.BuildFontMutation(
                            df,
                            df.GetState_FontId,
                            df.SetState_FontId,
                            field.Name,
                            field.Value,
                            "designator_font_");
                        break;
                    }
                    case "comment_font_name":
                    case "comment_font_size":
                    case "comment_font_bold":
                    {
                        ISch_Parameter cf = SheetParameters.Named(comp, "Comment").FirstOrDefault() ?? comp.GetState_SchComment() ??
                            throw new OperationException(500, "edit_failed", where + ": the component has no Comment parameter.");
                        target = cf;
                        (apply, revert) = SchFontHelpers.BuildFontMutation(
                            cf,
                            cf.GetState_FontId,
                            cf.SetState_FontId,
                            field.Name,
                            field.Value,
                            "comment_font_");
                        break;
                    }
                    case "component_kind":
                        TComponentKind oldCk = comp.GetState_ComponentKind();
                        SchLibObjects.TryParseComponentKind(field.Value.GetString(), out TComponentKind newCk);
                        apply = () => comp.SetState_ComponentKind(newCk);
                        revert = () => comp.SetState_ComponentKind(oldCk);
                        break;
                    default: // lib_reference
                        string oldLr = comp.GetState_LibReference() ?? string.Empty;
                        string newLr = field.Value.GetString() ?? string.Empty;
                        apply = () => comp.SetState_LibReference(newLr);
                        revert = () => comp.SetState_LibReference(oldLr);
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
                        string nm = field.Value.GetString()!.Trim();
                        apply = () => { imp.SetState_ModelName(nm); imp.ClearAllDatafileLinks(); imp.AddDataFileLink(nm, oldLib, "PCBLIB"); };
                        revert = () => { imp.SetState_ModelName(oldModel); imp.ClearAllDatafileLinks(); imp.AddDataFileLink(oldModel, oldLib, "PCBLIB"); };
                        break;
                    case "library":
                        string nl = field.Value.GetString() ?? string.Empty;
                        apply = () => { imp.ClearAllDatafileLinks(); imp.AddDataFileLink(oldModel, nl, "PCBLIB"); imp.SetState_UseComponentLibrary(nl.Length == 0); };
                        revert = () => { imp.ClearAllDatafileLinks(); imp.AddDataFileLink(oldModel, oldLib, "PCBLIB"); imp.SetState_UseComponentLibrary(oldLib.Length == 0); };
                        break;
                    case "description":
                        string nd = field.Value.GetString() ?? string.Empty;
                        apply = () => imp.SetState_Description(nd);
                        revert = () => imp.SetState_Description(oldImpDesc);
                        break;
                    default:
                        bool nc = field.Value.GetBoolean();
                        apply = () => { imp.SetState_IsCurrent(nc); entry.Component?.ValidateImplementationsCurrentState(); };
                        revert = () => { imp.SetState_IsCurrent(oldCur); entry.Component?.ValidateImplementationsCurrentState(); };
                        break;
                }

                break;

            case ISch_Port port:
                if (SchFontHelpers.IsFontField(field.Name))
                {
                    (apply, revert) = SchFontHelpers.BuildFontMutation(port, port.GetState_FontId, port.SetState_FontId, field.Name, field.Value);
                    break;
                }

                switch (field.Name)
                {
                    case "location":
                        TLocation ol = port.GetState_Location();
                        TLocation nl = ToLocation(field.Value);
                        apply = () => port.SetState_Location(nl);
                        revert = () => port.SetState_Location(ol);
                        break;
                    case "name":
                    case "text":
                        string ot = port.GetState_Name() ?? port.GetState_Text() ?? string.Empty;
                        string nt = field.Value.GetString() ?? string.Empty;
                        apply = () => { port.SetState_Name(nt); port.SetState_Text(nt); };
                        revert = () => { port.SetState_Name(ot); port.SetState_Text(ot); };
                        break;
                    case "width":
                        int ow = port.GetState_Width();
                        int nw = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        apply = () => port.SetState_Width(nw);
                        revert = () => port.SetState_Width(ow);
                        break;
                    case "height":
                        int oh = port.GetState_Height();
                        int nh = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        apply = () => port.SetState_Height(nh);
                        revert = () => port.SetState_Height(oh);
                        break;
                    default:
                        TPortIO oio = port.GetState_IOType();
                        TPortIO nio = ParsePortIo(field.Value.GetString());
                        apply = () => port.SetState_IOType(nio);
                        revert = () => port.SetState_IOType(oio);
                        break;
                }

                break;

            case ISch_CrossSheetConnector osc:
                if (field.Name == "location")
                {
                    TLocation ol = osc.GetState_Location();
                    TLocation nloc = ToLocation(field.Value);
                    apply = () => osc.SetState_Location(nloc);
                    revert = () => osc.SetState_Location(ol);
                }
                else if (field.Name is "text" or "name")
                {
                    string ot = osc.GetState_Text() ?? string.Empty;
                    string nt = field.Value.GetString() ?? string.Empty;
                    apply = () => osc.SetState_Text(nt);
                    revert = () => osc.SetState_Text(ot);
                }
                else if (field.Name == "rotation")
                {
                    TRotationBy90 orot = osc.GetState_Orientation();
                    SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out int nrot);
                    TRotationBy90 nr = SchLibObjects.ToRotationBy90(nrot);
                    apply = () => osc.SetState_Orientation(nr);
                    revert = () => osc.SetState_Orientation(orot);
                }
                else
                {
                    uint oc = osc.GetState_Color();
                    AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out uint nc);
                    apply = () => osc.SetState_Color(nc);
                    revert = () => osc.SetState_Color(oc);
                }

                break;

            case ISch_PowerObject power:
                if (SchFontHelpers.IsFontField(field.Name))
                {
                    (apply, revert) = SchFontHelpers.BuildFontMutation(power, power.GetState_FontId, power.SetState_FontId, field.Name, field.Value);
                    break;
                }

                switch (field.Name)
                {
                    case "location":
                        TLocation ol = power.GetState_Location();
                        TLocation nl = ToLocation(field.Value);
                        apply = () => power.SetState_Location(nl);
                        revert = () => power.SetState_Location(ol);
                        break;
                    case "text":
                    case "name":
                        string ot = power.GetState_Text() ?? string.Empty;
                        string nt = field.Value.GetString() ?? string.Empty;
                        apply = () => power.SetState_Text(nt);
                        revert = () => power.SetState_Text(ot);
                        break;
                    case "rotation":
                        TRotationBy90 orot = power.GetState_Orientation();
                        SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out int nrot);
                        TRotationBy90 nr = SchLibObjects.ToRotationBy90(nrot);
                        apply = () => power.SetState_Orientation(nr);
                        revert = () => power.SetState_Orientation(orot);
                        break;
                    case "power_style":
                        TPowerObjectStyle os = power.GetState_Style();
                        TPowerObjectStyle ns = ParsePowerStyle(field.Value.GetString());
                        apply = () => power.SetState_Style(ns);
                        revert = () => power.SetState_Style(os);
                        break;
                    default:
                        bool osn = power.GetState_ShowNetName();
                        bool nsn = field.Value.GetBoolean();
                        apply = () => power.SetState_ShowNetName(nsn);
                        revert = () => power.SetState_ShowNetName(osn);
                        break;
                }

                break;

            case ISch_SheetSymbol sym:
                switch (field.Name)
                {
                    case "location":
                        TLocation ol = sym.GetState_Location();
                        TLocation nl = ToLocation(field.Value);
                        apply = () => sym.SetState_Location(nl);
                        revert = () => sym.SetState_Location(ol);
                        break;
                    case "width":
                        int ow = sym.GetState_XSize();
                        int nw = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        apply = () => sym.SetState_XSize(nw);
                        revert = () => sym.SetState_XSize(ow);
                        break;
                    case "height":
                        int oh = sym.GetState_YSize();
                        int nh = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        apply = () => sym.SetState_YSize(nh);
                        revert = () => sym.SetState_YSize(oh);
                        break;
                    case "sheet_name":
                        ISch_SheetName sn = sym.GetState_SchSheetName();
                        string osn = sn?.GetState_Text() ?? string.Empty;
                        string nsn = field.Value.GetString() ?? string.Empty;
                        apply = () => sn?.SetState_Text(nsn);
                        revert = () => sn?.SetState_Text(osn);
                        break;
                    default:
                        ISch_SheetFileName fn = sym.GetState_SchSheetFileName();
                        string ofn = fn?.GetState_Text() ?? string.Empty;
                        string nfn = field.Value.GetString() ?? string.Empty;
                        apply = () => fn?.SetState_Text(nfn);
                        revert = () => fn?.SetState_Text(ofn);
                        break;
                }

                break;

            case ISch_SheetEntry se:
                if (SchFontHelpers.IsFontField(field.Name))
                {
                    (apply, revert) = SchFontHelpers.BuildFontMutation(se, se.GetState_TextFontID, se.SetState_TextFontID, field.Name, field.Value);
                    break;
                }

                switch (field.Name)
                {
                    case "name":
                    case "text":
                        string on = se.GetState_Name() ?? se.GetState_Text() ?? string.Empty;
                        string nn = field.Value.GetString() ?? string.Empty;
                        apply = () => { se.SetState_Name(nn); se.SetState_Text(nn); };
                        revert = () => { se.SetState_Name(on); se.SetState_Text(on); };
                        break;
                    case "entry_side":
                        TLeftRightSide os = se.GetState_Side();
                        TLeftRightSide ns = ParseEntrySide(field.Value.GetString());
                        apply = () => se.SetState_Side(ns);
                        revert = () => se.SetState_Side(os);
                        break;
                    case "distance_from_top":
                        int od = se.GetState_DistanceFromTop();
                        int nd = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        apply = () => se.SetState_DistanceFromTop(nd);
                        revert = () => se.SetState_DistanceFromTop(od);
                        break;
                    default:
                        TPortIO oio = se.GetState_IOType();
                        TPortIO nio = ParsePortIo(field.Value.GetString());
                        apply = () => se.SetState_IOType(nio);
                        revert = () => se.SetState_IOType(oio);
                        break;
                }

                break;

            case ISch_HarnessEntry he:
                if (SchFontHelpers.IsFontField(field.Name))
                {
                    (apply, revert) = SchFontHelpers.BuildFontMutation(he, he.GetState_TextFontID, he.SetState_TextFontID, field.Name, field.Value);
                    break;
                }

                switch (field.Name)
                {
                    case "name":
                        string ohn = he.GetState_Name() ?? string.Empty;
                        string nhn = field.Value.GetString() ?? string.Empty;
                        apply = () => { he.SetState_Name(nhn); he.SetState_Text(nhn); };
                        revert = () => { he.SetState_Name(ohn); he.SetState_Text(ohn); };
                        break;
                    case "text":
                        string oht = he.GetState_Text() ?? string.Empty;
                        string nht = field.Value.GetString() ?? string.Empty;
                        apply = () => { he.SetState_Text(nht); he.SetState_Name(nht); };
                        revert = () => { he.SetState_Text(oht); he.SetState_Name(oht); };
                        break;
                    case "entry_side":
                        TLeftRightSide ohs = he.GetState_Side();
                        TLeftRightSide nhs = ParseEntrySide(field.Value.GetString());
                        apply = () => he.SetState_Side(nhs);
                        revert = () => he.SetState_Side(ohs);
                        break;
                    default:
                        int ohd = he.GetState_DistanceFromTop();
                        int nhd = Lengths.ToCoord(field.Value.GetDouble(), Unit);
                        apply = () => he.SetState_DistanceFromTop(nhd);
                        revert = () => he.SetState_DistanceFromTop(ohd);
                        break;
                }

                break;

            case ISch_NetLabel nl:
                if (SchFontHelpers.IsFontField(field.Name))
                {
                    (apply, revert) = SchFontHelpers.BuildFontMutation(nl, nl.GetState_FontId, nl.SetState_FontId, field.Name, field.Value);
                    break;
                }

                if (field.Name == "location")
                {
                    TLocation ol = nl.GetState_Location();
                    TLocation nloc = ToLocation(field.Value);
                    apply = () => nl.SetState_Location(nloc);
                    revert = () => nl.SetState_Location(ol);
                }
                else if (field.Name is "text" or "name")
                {
                    string ot = nl.GetState_Text() ?? string.Empty;
                    string nt = field.Value.GetString() ?? string.Empty;
                    apply = () => nl.SetState_Text(nt);
                    revert = () => nl.SetState_Text(ot);
                }
                else if (field.Name == "rotation")
                {
                    TRotationBy90 orot = nl.GetState_Orientation();
                    SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out int nrot);
                    TRotationBy90 nr = SchLibObjects.ToRotationBy90(nrot);
                    apply = () => nl.SetState_Orientation(nr);
                    revert = () => nl.SetState_Orientation(orot);
                }
                else
                {
                    uint oc = nl.GetState_Color();
                    AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out uint nc);
                    apply = () => nl.SetState_Color(nc);
                    revert = () => nl.SetState_Color(oc);
                }

                break;

            case ISch_TextFrame frame:
                if (SchFontHelpers.IsFontField(field.Name))
                {
                    (apply, revert) = SchFontHelpers.BuildFontMutation(frame, frame.GetState_FontId, frame.SetState_FontId, field.Name, field.Value);
                    break;
                }

                switch (field.Name)
                {
                    case "corner1":
                        TLocation of1 = frame.GetState_Location();
                        TLocation nf1 = ToLocation(field.Value);
                        apply = () => frame.SetState_Location(nf1);
                        revert = () => frame.SetState_Location(of1);
                        break;
                    case "corner2":
                        TLocation of2 = frame.GetState_Corner();
                        TLocation nf2 = ToLocation(field.Value);
                        apply = () => frame.SetState_Corner(nf2);
                        revert = () => frame.SetState_Corner(of2);
                        break;
                    case "text":
                        string oft = frame.GetState_Text() ?? string.Empty;
                        string nft = AltiumText(field.Value.GetString() ?? string.Empty);
                        apply = () => frame.SetState_Text(nft);
                        revert = () => frame.SetState_Text(oft);
                        break;
                    case "color":
                        uint ofc = frame.GetState_Color();
                        AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out uint nfc);
                        apply = () => frame.SetState_Color(nfc);
                        revert = () => frame.SetState_Color(ofc);
                        break;
                    case "area_color":
                        uint ofac = frame.GetState_AreaColor();
                        AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out uint nfac);
                        apply = () => frame.SetState_AreaColor(nfac);
                        revert = () => frame.SetState_AreaColor(ofac);
                        break;
                    case "filled":
                        bool off = frame.GetState_IsSolid();
                        bool nff = field.Value.GetBoolean();
                        apply = () => frame.SetState_IsSolid(nff);
                        revert = () => frame.SetState_IsSolid(off);
                        break;
                    case "transparent":
                        bool oftr = frame.GetState_Transparent();
                        bool nftr = field.Value.GetBoolean();
                        apply = () => frame.SetState_Transparent(nftr);
                        revert = () => frame.SetState_Transparent(oftr);
                        break;
                    default: // line_width_size
                        TSize oflw = frame.GetState_LineWidth();
                        SchLibObjects.TryParseLineWidthSize(field.Value.GetString(), out TSize nflw);
                        apply = () => frame.SetState_LineWidth(nflw);
                        revert = () => frame.SetState_LineWidth(oflw);
                        break;
                }

                break;

            case ISch_ParameterSet ps:
                if (field.Name == "location")
                {
                    TLocation ol = ps.GetState_Location();
                    TLocation nl = ToLocation(field.Value);
                    apply = () => ps.SetState_Location(nl);
                    revert = () => ps.SetState_Location(ol);
                }
                else if (field.Name == "name")
                {
                    string on = ps.GetState_Name() ?? string.Empty;
                    string nn = field.Value.GetString() ?? string.Empty;
                    apply = () => ps.SetState_Name(nn);
                    revert = () => ps.SetState_Name(on);
                }
                else
                {
                    TRotationBy90 orot = ps.GetState_Orientation();
                    SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out int nrot);
                    TRotationBy90 nr = SchLibObjects.ToRotationBy90(nrot);
                    apply = () => ps.SetState_Orientation(nr);
                    revert = () => ps.SetState_Orientation(orot);
                }

                break;

            case ISch_BusEntry be:
                if (field.Name == "start")
                {
                    TLocation ol = be.GetState_Location();
                    TLocation nl = ToLocation(field.Value);
                    apply = () => be.SetState_Location(nl);
                    revert = () => be.SetState_Location(ol);
                }
                else if (field.Name == "end")
                {
                    TLocation oc = be.GetState_Corner();
                    TLocation nc = ToLocation(field.Value);
                    apply = () => be.SetState_Corner(nc);
                    revert = () => be.SetState_Corner(oc);
                }
                else if (field.Name == "color")
                {
                    uint oc = be.GetState_Color();
                    AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out uint nc);
                    apply = () => be.SetState_Color(nc);
                    revert = () => be.SetState_Color(oc);
                }
                else
                {
                    TSize os = be.GetState_LineWidth();
                    SchLibObjects.TryParseLineWidthSize(field.Value.GetString(), out TSize ns);
                    apply = () => be.SetState_LineWidth(ns);
                    revert = () => be.SetState_LineWidth(os);
                }

                break;

            case ISch_Junction junc:
                if (field.Name == "location")
                {
                    TLocation ol = junc.GetState_Location();
                    TLocation nl = ToLocation(field.Value);
                    apply = () => junc.SetState_Location(nl);
                    revert = () => junc.SetState_Location(ol);
                }
                else
                {
                    uint oc = junc.GetState_Color();
                    AltiumNames.TryAltiumColorFromHex(field.Value.GetString(), out uint nc);
                    apply = () => junc.SetState_Color(nc);
                    revert = () => junc.SetState_Color(oc);
                }

                break;

            case ISch_NoERC noErc:
                if (field.Name == "location")
                {
                    TLocation ol = noErc.GetState_Location();
                    TLocation nl = ToLocation(field.Value);
                    apply = () => noErc.SetState_Location(nl);
                    revert = () => noErc.SetState_Location(ol);
                }
                else
                {
                    TRotationBy90 orot = noErc.GetOrientation();
                    SchematicHelpers.TryQuarterTurn(field.Value.GetDouble(), out int nrot);
                    TRotationBy90 nr = SchLibObjects.ToRotationBy90(nrot);
                    apply = () => noErc.SetOrientation(nr);
                    revert = () => noErc.SetOrientation(orot);
                }

                break;

            default:
                (apply, revert) = SchLibEdit.BuildChildMutation(item, field, Unit);
                break;
        }

        Modify(robots, target, apply);
        reverts.Push(() => Modify(robots, target, revert));
    }

    // -----------------------------------------------------------------------
    // delete_objects
    // -----------------------------------------------------------------------

    public EditResult Delete(List<string> ids, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, List<Entry>> index = Index(Sheet(load: true));
        var signatures = new Dictionary<string, List<string>>(StringComparer.Ordinal);
        var deleting = new HashSet<string>(ids, StringComparer.Ordinal);
        bool deletesLibraryLinkedChild = false;
        for (int i = 0; i < ids.Count; i++)
        {
            string where = "ids[" + i + "] (" + ids[i] + ")";
            if (One(index, ids[i], where, problems) is Entry entry)
            {
                CheckDelete(entry, where, signatures, problems);
                if (entry.Component != null && entry.Kind != "parameter" && entry.Kind != "footprint_link" &&
                    !deleting.Contains(entry.Component.GetState_UniqueId() ?? string.Empty))
                {
                    string srcLib = entry.Component.GetState_SourceLibraryName() ?? string.Empty;
                    if (srcLib.Length > 0 && srcLib != "*")
                    {
                        deletesLibraryLinkedChild = true;
                    }
                }
            }
        }

        PartsInStep(index, signatures, problems);
        Refuse(problems);
        var result = new EditResult();
        if (deletesLibraryLinkedChild)
        {
            result.Notes.Add("Deleted child symbol object(s) directly from a placed component linked to a source library; local sheet geometry now diverges from the source library.");
        }
        List<Entry> targets = ids.Select(id => One(index, id, string.Empty, problems)!).ToList();
        result.Deleted.AddRange(targets.Select(Read));
        if (dryRun)
        {
            return result;
        }

        IServerDocument server = SchEdit.OpenClientDocument(client, Path);
        ISch_Document sheet = Sheet(load: false);
        index = Index(sheet);
        targets = ids.Select(id => One(index, id, string.Empty, problems) ?? throw new OperationException(409, "changes_refused", id + " is gone.")).ToList();
        Run(sheet, "delete_objects", reverts =>
        {
            // Delete children before parent containers.
            foreach (Entry target in targets.OrderBy(t => t.Parent.Length > 0 ? 0 : 1))
            {
                if (target.Kind == "footprint_link" && target.Item is ISch_Implementation imp && target.Component != null)
                {
                    target.Component.RemoveSchImplementation(imp);
                    SchEdit.Register(target.Component, imp);
                    reverts.Push(() =>
                    {
                        target.Component.AddImplementationToComponent(imp);
                        SchEdit.Register(target.Component, imp);
                    });
                }
                else if (target.Kind == "parameter" && target.Item is ISch_Parameter param)
                {
                    ISch_BasicContainer owner = target.OwnerContainer ?? sheet;
                    RemoveParameter(owner, param);
                    SchEdit.Register(owner, param);
                    reverts.Push(() =>
                    {
                        owner.AddSchObject(param);
                        SchEdit.Register(owner, param);
                    });
                }
                else
                {
                    ISch_BasicContainer owner = target.OwnerContainer ?? sheet;
                    owner.RemoveSchObject(target.Item);
                    SchEdit.Register(owner, target.Item);
                    reverts.Push(() =>
                    {
                        owner.AddSchObject(target.Item);
                        SchEdit.Register(owner, target.Item);
                    });
                }
            }
        });
        server.SetModified(true);
        return result;
    }

    private static void CheckDelete(Entry entry, string where, Dictionary<string, List<string>> signatures, List<string> problems)
    {
        Locked(entry, where, problems);
        if (entry.Component != null && entry.Component.GetState_GraphicallyLocked())
        {
            problems.Add(where + ": parent component " + SheetParameters.Designator(entry.Component) + " is locked; unlock it first.");
        }
        if (entry.Kind == "parameter" && entry.Component != null && entry.OwnerContainer == entry.Component)
        {
            string name = ((ISch_Parameter)entry.Item).GetState_Name() ?? string.Empty;
            if (SheetParameters.IsField(name))
            {
                problems.Add(where + ": " + name + " belongs to every component and cannot be deleted.");
            }
            else if (SheetParameters.IsSystem(name) && !SheetParameters.IsRule(name))
            {
                problems.Add(where + ": Altium does not allow removing its system parameter " + name + ".");
            }

            Sign(signatures, entry.Parent, "remove " + name.ToUpperInvariant());
        }
    }

    // -----------------------------------------------------------------------
    // Shared helpers
    // -----------------------------------------------------------------------

    private ISch_Document Sheet(bool load) => LiveDesign.RequireSchematic(Path, load);

    private static Dictionary<string, List<Entry>> Index(ISch_Document sheet)
    {
        var index = new Dictionary<string, List<Entry>>(StringComparer.Ordinal);
        void Add(ISch_BasicContainer item, string kind, string parent, ISch_Component? component, ISch_BasicContainer? ownerContainer, string? idOverride = null)
        {
            string id = idOverride ?? (item.GetState_UniqueId() ?? string.Empty);
            if (id.Length == 0)
            {
                return;
            }

            if (!index.TryGetValue(id, out List<Entry>? entries))
            {
                index[id] = entries = new List<Entry>();
            }

            entries.Add(new Entry(id, item, kind, parent, component, ownerContainer));
        }

        LiveDesign.Iterate(sheet, TIterationDepth.eIterateFirstLevel, item =>
        {
            string kind = SheetKinds.KindOf(item);
            Add(item, kind, string.Empty, null, sheet);
            string parentId = item.GetState_UniqueId() ?? string.Empty;
            if (item is ISch_Component comp)
            {
                LiveDesign.Iterate(comp, TIterationDepth.eIterateFirstLevel, child =>
                {
                    string childKind = SheetKinds.KindOf(child);
                    Add(child, childKind, parentId, comp, comp);
                    if (child is ISch_Pin pin)
                    {
                        string pinId = pin.GetState_UniqueId() ?? string.Empty;
                        LiveDesign.Iterate(pin, TIterationDepth.eIterateFirstLevel, pinChild =>
                        {
                            if (pinChild is ISch_Parameter && pinChild.GetState_ObjectId() == TObjectId.eParameter)
                            {
                                Add(pinChild, "parameter", pinId, comp, pin);
                            }

                            return true;
                        });
                    }

                    return true;
                });

                List<ISch_Implementation> imps = SchLibObjects.FootprintImplementations(comp);
                for (int idx = 0; idx < imps.Count; idx++)
                {
                    string impId = SchLibObjects.ImplementationId(imps[idx], parentId, idx);
                    Add(imps[idx], "footprint_link", parentId, comp, comp, impId);
                }
            }
            else if (item is ISch_SheetSymbol or ISch_ParameterSet or ISch_HarnessConnector)
            {
                LiveDesign.Iterate(item, TIterationDepth.eIterateFirstLevel, child =>
                {
                    string childKind = SheetKinds.KindOf(child);
                    if (childKind is "parameter" or "sheet_entry" or "harness_entry")
                    {
                        Add(child, childKind, parentId, null, item);
                    }

                    return true;
                });
            }

            return true;
        });
        return index;
    }

    private static string? ResolveParentKind(string parent, Dictionary<string, List<Entry>> index, Dictionary<string, string> refKinds, string where, List<string> problems)
    {
        if (parent.StartsWith("@", StringComparison.Ordinal))
        {
            if (refKinds.TryGetValue(parent.Substring(1), out string? rk))
            {
                return rk;
            }

            problems.Add(where + ": parent " + SchEdit.Quote(parent) + " does not match any ref in this call.");
            return null;
        }

        return One(index, parent, where, problems)?.Kind;
    }

    private static (ISch_BasicContainer Item, string Id) ResolveOwner(
        string parentRef,
        Dictionary<string, List<Entry>> index,
        Dictionary<string, (ISch_BasicContainer Item, string Id, string Kind)> createdRefs,
        string where)
    {
        if (parentRef.StartsWith("@", StringComparison.Ordinal))
        {
            string key = parentRef.Substring(1);
            if (createdRefs.TryGetValue(key, out var created))
            {
                return (created.Item, created.Id);
            }

            throw new OperationException(409, "changes_refused", where + ": parent " + parentRef + " was not created.");
        }

        var dummy = new List<string>();
        Entry? existing = One(index, parentRef, where, dummy);
        if (existing != null)
        {
            return (existing.Item, existing.Item.GetState_UniqueId() ?? parentRef);
        }

        throw new OperationException(409, "changes_refused", where + ": parent " + parentRef + " is gone.");
    }

    private static void RemoveParameter(ISch_BasicContainer owner, ISch_Parameter param)
    {
        switch (owner)
        {
            case ISch_Document doc: doc.Remove_Parameter(param); break;
            case ISch_Component comp: comp.Remove_Parameter(param); break;
            case ISch_Pin pin: pin.Remove_Parameter(param); break;
            case ISch_ParameterSet ps: ps.Remove_Parameter(param); break;
            case ISch_SheetSymbol ss: ss.Remove_Parameter(param); break;
            default: owner.RemoveSchObject(param); break;
        }
    }

    private static Entry? One(Dictionary<string, List<Entry>> index, string id, string where, List<string> problems)
    {
        if (!index.TryGetValue(id, out List<Entry>? entries))
        {
            problems.Add(where + ": the sheet has no object with the id " + id + ".");
            return null;
        }

        if (entries.Count > 1)
        {
            problems.Add(where + ": more than one object on the sheet has the id " + id + ".");
            return null;
        }

        return entries[0];
    }

    private FoundObject Read(Entry entry) => entry.Item is ISch_Implementation imp
        ? SchLibObjects.ReadFootprintLink(imp, entry.Id, entry.Parent)
        : SheetObjects.Read(entry.Item, entry.Kind, entry.Parent, Writer);

    private static void Locked(Entry entry, string where, List<string> problems)
    {
        if (entry.Item is ISch_GraphicalObject graphic && graphic.GetState_GraphicallyLocked())
        {
            problems.Add(where + ": the " + entry.Kind + " is locked.");
        }
    }

    private static void Refuse(List<string> problems)
    {
        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }
    }

    private void Run(ISch_Document sheet, string tool, Action<Stack<Action>> edit)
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
                sheet.GraphicallyInvalidate();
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

    private static void Sign(Dictionary<string, List<string>> signatures, string component, string entry)
    {
        if (!signatures.TryGetValue(component, out List<string>? entries))
        {
            signatures[component] = entries = new List<string>();
        }

        entries.Add(entry);
    }

    private static void PartsInStep(Dictionary<string, List<Entry>> index, Dictionary<string, List<string>> signatures, List<string> problems)
    {
        if (signatures.Count == 0)
        {
            return;
        }

        string Signature(string id) => signatures.TryGetValue(id, out List<string>? entries) ? string.Join("\n", entries.OrderBy(entry => entry, StringComparer.Ordinal)) : string.Empty;
        var groups = index.Values.Where(entries => entries.Count == 1 && entries[0].Kind == "component" && entries[0].Item is ISch_Component component && component.IsMultiPartComponent())
            .Select(entries => (ISch_Component)entries[0].Item)
            .GroupBy(SheetParameters.PartGroup, StringComparer.Ordinal)
            .Where(group => group.Key.Length > 0 && group.Count() > 1);
        foreach (IGrouping<string, ISch_Component> group in groups)
        {
            var parts = group.Select(part => (Part: part, Id: part.GetState_UniqueId(), Signature: Signature(part.GetState_UniqueId()))).ToList();
            if (parts.All(part => part.Signature.Length == 0) || parts.All(part => part.Signature == parts[0].Signature))
            {
                continue;
            }

            string reference = parts.Where(part => part.Signature.Length > 0).GroupBy(part => part.Signature).OrderByDescending(same => same.Count()).First().Key;
            problems.Add(SheetParameters.Designator(parts[0].Part) + " has " + parts.Count + " parts on this sheet, and they hold their own parameters. Make the same changes to every part in one call. Parts with different changes: " +
                string.Join(", ", parts.Where(part => part.Signature != reference).Select(part => part.Id + " (part " + part.Part.GetState_CurrentPartID() + ")")) + ".");
        }
    }

    private (int X, int Y) Point(JsonElement item, string name, string where, List<string> problems) =>
        Coordinates(item.GetProperty(name), where + "." + name, problems);

    private (int X, int Y) Coordinates(JsonElement point, string where, List<string> problems)
    {
        try
        {
            return (Lengths.ToCoord(point.GetProperty("x").GetDouble(), Unit), Lengths.ToCoord(point.GetProperty("y").GetDouble(), Unit));
        }
        catch (OverflowException exception)
        {
            problems.Add(where + ": " + exception.Message);
            return (0, 0);
        }
    }

    private TLocation ToLocation(JsonElement pt) =>
        new TLocation { X = Lengths.ToCoord(pt.GetProperty("x").GetDouble(), Unit), Y = Lengths.ToCoord(pt.GetProperty("y").GetDouble(), Unit) };

    private List<(int X, int Y)> Points(JsonElement item, string where, List<string> problems) =>
        item.GetProperty("points").EnumerateArray().Select((point, i) => Coordinates(point, where + ".points[" + i + "]", problems)).ToList();

    private static void CheckOptionalColor(JsonElement item, string name, string where, List<string> problems)
    {
        if (ObjectEdits.Text(item, name) is string hex && !AltiumNames.TryAltiumColorFromHex(hex, out _))
        {
            problems.Add(where + "." + name + " must be a #RRGGBB hex color.");
        }
    }

    private static uint ParseColor(JsonElement item, string name, uint fallback) =>
        ObjectEdits.Text(item, name) is string hex && AltiumNames.TryAltiumColorFromHex(hex, out uint col) ? col : fallback;

    private static TSize ParseLineSize(JsonElement item, TSize fallback) =>
        ObjectEdits.Text(item, "line_width_size") is string s && SchLibObjects.TryParseLineWidthSize(s, out TSize sz) ? sz : fallback;

    private static bool TryParsePortIo(string? raw, out TPortIO value)
    {
        switch (SchematicHelpers.CanonicalPortIo(raw))
        {
            case "UNSPECIFIED": value = TPortIO.ePortUnspecified; return true;
            case "INPUT": value = TPortIO.ePortInput; return true;
            case "OUTPUT": value = TPortIO.ePortOutput; return true;
            case "BIDIRECTIONAL": value = TPortIO.ePortBidirectional; return true;
            default: value = TPortIO.ePortUnspecified; return false;
        }
    }

    private static TPortIO ParsePortIo(string? raw) => TryParsePortIo(raw, out TPortIO v) ? v : TPortIO.ePortUnspecified;

    private static bool TryParseEntrySide(string? raw, out TLeftRightSide value)
    {
        switch (SchematicHelpers.CanonicalEntrySide(raw))
        {
            case "LEFT": value = TLeftRightSide.eLeftSide; return true;
            case "RIGHT": value = TLeftRightSide.eRightSide; return true;
            case "TOP": value = TLeftRightSide.eTopSide; return true;
            case "BOTTOM": value = TLeftRightSide.eBottomSide; return true;
            default: value = TLeftRightSide.eLeftSide; return false;
        }
    }

    private static TLeftRightSide ParseEntrySide(string? raw) => TryParseEntrySide(raw, out TLeftRightSide v) ? v : TLeftRightSide.eLeftSide;

    private static bool TryParsePowerStyle(string? raw, out TPowerObjectStyle value)
    {
        switch (SchematicHelpers.CanonicalPowerStyle(raw))
        {
            case "CIRCLE": value = TPowerObjectStyle.ePowerCircle; return true;
            case "ARROW": value = TPowerObjectStyle.ePowerArrow; return true;
            case "BAR": value = TPowerObjectStyle.ePowerBar; return true;
            case "WAVE": value = TPowerObjectStyle.ePowerWave; return true;
            case "GND_POWER": value = TPowerObjectStyle.ePowerGndPower; return true;
            case "GND_SIGNAL": value = TPowerObjectStyle.ePowerGndSignal; return true;
            case "GND_EARTH": value = TPowerObjectStyle.ePowerGndEarth; return true;
            case "GOST_ARROW": value = TPowerObjectStyle.eGOSTPowerArrow; return true;
            case "GOST_BAR": value = TPowerObjectStyle.eGOSTPowerBar; return true;
            case "GOST_GND_POWER": value = TPowerObjectStyle.eGOSTPowerGndPower; return true;
            case "GOST_GND_EARTH": value = TPowerObjectStyle.eGOSTPowerGndEarth; return true;
            default: value = TPowerObjectStyle.ePowerBar; return false;
        }
    }

    private static TPowerObjectStyle ParsePowerStyle(string? raw) => TryParsePowerStyle(raw, out TPowerObjectStyle v) ? v : TPowerObjectStyle.ePowerBar;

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

                if (fieldName is "length" or "radius" or "secondary_radius" or "width" or "height" or "corner_x_radius" or "corner_y_radius" or "distance_from_top")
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

    private static string NormalizeLineBreaks(string text) => text.Replace("\r\n", "\n").Replace('\r', '\n');

    private string PointToken(TLocation loc) =>
        Lengths.FromCoord(loc.X, Unit).ToString("G17", CultureInfo.InvariantCulture) + "," +
        Lengths.FromCoord(loc.Y, Unit).ToString("G17", CultureInfo.InvariantCulture);

    private string PointsToken(IEnumerable<TLocation> pts) => string.Join(";", pts.Select(PointToken));

    private string LengthToken(long coord) => Lengths.FromCoord(coord, Unit).ToString("G17", CultureInfo.InvariantCulture);

    private static string BoolToken(bool value) => value ? "true" : "false";

    private string JsonToken(JsonElement el) => el.ValueKind switch
    {
        JsonValueKind.True => "true",
        JsonValueKind.False => "false",
        JsonValueKind.String => el.GetString() ?? string.Empty,
        JsonValueKind.Number => el.GetDouble().ToString("G17", CultureInfo.InvariantCulture),
        JsonValueKind.Object when el.TryGetProperty("x", out JsonElement x) && el.TryGetProperty("y", out JsonElement y) =>
            Lengths.FromCoord(Lengths.ToCoord(x.GetDouble(), Unit), Unit).ToString("G17", CultureInfo.InvariantCulture) + "," +
            Lengths.FromCoord(Lengths.ToCoord(y.GetDouble(), Unit), Unit).ToString("G17", CultureInfo.InvariantCulture),
        JsonValueKind.Array => string.Join(";", el.EnumerateArray().Select(JsonToken)),
        _ => string.Empty,
    };

    private static void TextProblems(JsonElement item, string name, string where, bool allowLineBreaks, List<string> problems)
    {
        string? text = ObjectEdits.Text(item, name);
        if (text != null && text.Any(character => char.IsControl(character) && !(allowLineBreaks && character is '\n' or '\r')))
        {
            problems.Add(where + ": " + name + " must not hold control characters" + (allowLineBreaks ? " other than line breaks." : " such as line breaks or tabs."));
        }
    }

    private static string AltiumText(string text) => text.Replace("\r\n", "\n").Replace('\r', '\n').Replace("\n", "\r\n");
}

/// <summary>Parameter rules shared by the sheet edits, as Altium applies them.</summary>
internal static class SheetParameters
{
    internal static List<ISch_Parameter> Named(ISch_Component component, string name)
    {
        var found = new List<ISch_Parameter>();
        LiveDesign.Iterate(component, TIterationDepth.eIterateFirstLevel, child =>
        {
            if (child is ISch_Parameter parameter && child.GetState_ObjectId() == TObjectId.eParameter &&
                string.Equals(parameter.GetState_Name(), name, StringComparison.OrdinalIgnoreCase))
            {
                found.Add(parameter);
            }

            return true;
        });
        return found;
    }

    internal static string Designator(ISch_Component component) => component.GetState_SchDesignator()?.GetState_Text() ?? string.Empty;

    /// <summary>Parts of one component share a designator and a library symbol; unannotated ones are not grouped.</summary>
    internal static string PartGroup(ISch_Component component)
    {
        string designator = Designator(component);
        return designator.Length == 0 || designator.Contains('?') ? string.Empty : designator + "\n" + component.GetState_LibReference();
    }

    /// <summary>Comment and Designator belong to every component and are not added or removed.</summary>
    internal static bool IsField(string name) =>
        string.Equals(name, "Comment", StringComparison.OrdinalIgnoreCase) || string.Equals(name, "Designator", StringComparison.OrdinalIgnoreCase);

    /// <summary>Altium's system parameter names (RT_Workspace.Consts.cSystemParameterNames); it refuses to add one, or to remove one other than Rule, with a dialog.</summary>
    internal static bool IsSystem(string name) =>
        RT_Workspace.Consts.cSystemParameterNames.Values.Any(system => string.Equals(system, name, StringComparison.OrdinalIgnoreCase));

    internal static bool IsRule(string name) =>
        string.Equals(name, RT_Workspace.Consts.cSystemParameterNames[RT_Workspace.TSystemParameterKind.eSystemParameter_Rule], StringComparison.OrdinalIgnoreCase);
}
