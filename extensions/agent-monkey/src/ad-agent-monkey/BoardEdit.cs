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
/// Full object edits on a board (.PcbDoc): component placement (library-backed or direct inline synthesis),
/// copper routing (tracks, arcs, vias, pads, fills, regions, polygons), 3D bodies, board outline,
/// unions, and mechanical/stackup layer edits. Every call is checked whole first, then applied inside
/// one board Undo step with net connectivity refresh.
/// </summary>
internal sealed class BoardEdit : IObjectEditor
{
    private static readonly string[] PrimitiveKinds =
        { "track", "arc", "text", "fill", "region", "body_3d", "via", "pad", "polygon" };

    private static readonly string[] ComponentChildKinds =
        { "pad", "track", "arc", "text", "fill", "region", "body_3d" };

    private static readonly string[] NettedKinds =
        { "track", "arc", "fill", "region", "via", "pad", "polygon" };

    private readonly IClient client;
    private readonly LiveBoard live;

    internal BoardEdit(IClient client, string path, Utf8JsonWriter json, LengthUnit unit)
    {
        this.client = client;
        live = LiveBoard.Require(client, path);
        Path = live.Path;
        Writer = new ObjectWriter(json, unit, live.Board.GetState_XOrigin(), live.Board.GetState_YOrigin());
        Extent = BoardObjects.Extent(live, Writer, new ReadWarnings());
        SnapGrid = (long)Math.Round(live.Board.GetState_SnapGridSize());
    }

    public string Path { get; }

    public string Kind => "board";

    public ObjectWriter Writer { get; }

    public CoordBox Extent { get; }

    public long? SnapGrid { get; }

    /// <summary>A board object an edit can name: a primitive with its owner, a union, the board outline, or a layer.</summary>
    private sealed record Entry(
        string Id,
        string Kind,
        IPCB_Primitive? Primitive,
        IPCB_Component? Owner,
        int UnionIndex,
        string UnionName,
        IPCB_LayerObject_V7? CopperLayer,
        IPCB_MechanicalLayer? MechanicalLayer);

    // -----------------------------------------------------------------------
    // create_objects
    // -----------------------------------------------------------------------

    public EditResult Create(List<JsonElement> objects, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, Entry> index = Index();

        var refKinds = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (JsonElement item in objects)
        {
            string? reference = ObjectEdits.Text(item, "ref");
            if (reference != null)
            {
                if (!refKinds.TryAdd(reference, ObjectEdits.Text(item, "kind") ?? string.Empty))
                {
                    problems.Add("ref " + reference + " names more than one object.");
                }
            }
        }

        foreach (string repeated in objects.Where(item => ObjectEdits.Text(item, "kind") == "union")
            .Select(item => ObjectEdits.Text(item, "name") ?? string.Empty)
            .GroupBy(name => name, StringComparer.Ordinal).Where(group => group.Count() > 1).Select(group => group.Key))
        {
            problems.Add("more than one union in this call is named " + SchEdit.Quote(repeated) + ".");
        }

        var enabledLayerTokens = new HashSet<string>(StringComparer.Ordinal);
        for (int i = 0; i < objects.Count; i++)
        {
            CheckCreate(objects[i], "objects[" + i + "]", index, refKinds, enabledLayerTokens, problems);
        }

        Refuse(problems);
        var result = new EditResult();
        var mechanicalsToEnable = new List<IPCB_MechanicalLayer>();
        foreach (string token in enabledLayerTokens)
        {
            if (live.Board.GetState_LayerStack_V7().GetState_LayerObject_V7(live.LayerFromToken(token)) is IPCB_MechanicalLayer mechanical &&
                !mechanical.GetState_MechLayerEnabled())
            {
                mechanicalsToEnable.Add(mechanical);
                result.Notes.Add(token + " was not enabled; drawing on it " + (dryRun ? "would enable" : "enabled") + " it, and Undo leaves it enabled.");
            }
        }

        if (dryRun)
        {
            result.Created.AddRange(objects.Select(item => ObjectEdits.Planned(item, ObjectEdits.Text(item, "kind")!, ObjectEdits.Text(item, "parent") ?? string.Empty)));
            return result;
        }

        foreach (IPCB_MechanicalLayer mech in mechanicalsToEnable)
        {
            mech.SetState_MechLayerEnabled(true);
        }

        var unionsByRef = new Dictionary<string, int>(StringComparer.Ordinal);
        var componentsByRef = new Dictionary<string, IPCB_Component>(StringComparer.Ordinal);
        var pendingPadNets = new List<(IPCB_Component Component, string Designator, Dictionary<string, string> PadNets)>();
        var touchedNets = new Dictionary<string, IPCB_Net>(StringComparer.OrdinalIgnoreCase);
        var polygonsToRebuild = new List<IPCB_Polygon>();
        IPCB_BoardOutline? outlineToRebuild = null;
        var made = new List<string>();
        bool touchedOutline = false;

        Grouped("create_objects", reverts =>
        {
            // Pass 1: unions first so primitives and components can reference them via @ref.
            foreach (JsonElement item in objects.Where(o => ObjectEdits.Text(o, "kind") == "union"))
            {
                string name = ObjectEdits.Text(item, "name")!;
                string reference = ObjectEdits.Text(item, "ref") ?? string.Empty;
                int unionIndex = live.NewUnion(name);
                reverts.Push(() => live.Unions.RemoveUnion(unionIndex));
                if (reference.Length > 0)
                {
                    unionsByRef[reference] = unionIndex;
                }

                made.Add("union:" + unionIndex);
            }

            // Pass 2: components (library-backed or direct inline synthesis).
            foreach (JsonElement item in objects.Where(o => ObjectEdits.Text(o, "kind") == "component"))
            {
                IPCB_Component component = CreateComponent(item, index, unionsByRef, pendingPadNets, reverts);
                string reference = ObjectEdits.Text(item, "ref") ?? string.Empty;
                if (reference.Length > 0)
                {
                    componentsByRef[reference] = component;
                }

                made.Add(BoardObjects.IdOf(component));
            }

            // Pass 3: board_outline.
            foreach (JsonElement item in objects.Where(o => ObjectEdits.Text(o, "kind") == "board_outline"))
            {
                List<(int X, int Y)> points = ReadPoints(item, "points");
                IPCB_BoardOutline outline = live.Board.GetState_BoardOutline() ?? live.Board.CreateBoardOutline();
                List<(long X, long Y)> oldPoints = BoardObjects.ReadPolyPoints(outline);
                ApplyPolygonPoints(outline, points);
                outlineToRebuild = outline;
                reverts.Push(() =>
                {
                    ApplyPolygonPoints(outline, oldPoints.Select(p => ((int)p.X, (int)p.Y)).ToList());
                });
                touchedOutline = true;
                made.Add("board_outline");
            }

            // Pass 4: primitives (free board objects or children of a synthesized component).
            foreach (JsonElement item in objects.Where(o =>
            {
                string k = ObjectEdits.Text(o, "kind") ?? string.Empty;
                return k != "union" && k != "component" && k != "board_outline";
            }))
            {
                IPCB_Primitive primitive = CreatePrimitive(item, index, unionsByRef, componentsByRef, touchedNets, reverts);
                if (primitive is IPCB_Polygon createdPoly)
                {
                    polygonsToRebuild.Add(createdPoly);
                }

                made.Add(BoardObjects.IdOf(primitive));
            }

            // Pass 5: deferred component pad_nets (after Pass 4 so both library-backed
            // and inline child pads exist before validating and assigning nets).
            ApplyPendingComponentPadNets(pendingPadNets, touchedNets, reverts);
        });

        // IPCB_Polygon.Rebuild() and IPCB_BoardOutline.Rebuild() manage their own internal
        // PCB process messages; run them immediately after Grouped() closes so ProcessEnd
        // never sees a prematurely closed undo group.
        if (outlineToRebuild != null)
        {
            outlineToRebuild.Rebuild();
            live.Board.UpdateBoardOutline();
        }

        foreach (IPCB_Polygon poly in polygonsToRebuild)
        {
            poly.Rebuild();
        }

        RefreshNets(touchedNets.Values);
        Finish(layerTabs: result.Notes.Count > 0 || touchedOutline);
        result.Created.AddRange(ReadBack(made));
        return result;
    }

    private void CheckCreate(
        JsonElement item,
        string where,
        Dictionary<string, Entry> index,
        Dictionary<string, string> refKinds,
        HashSet<string> enabledLayerTokens,
        List<string> problems)
    {
        string kind = ObjectEdits.Text(item, "kind") ?? string.Empty;
        HashSet<string> given = ObjectEdits.Given(item);

        if (kind == "union")
        {
            ObjectEdits.Fields(where, kind, given, new[] { "name" }, Array.Empty<string>(), problems);
            string name = ObjectEdits.Text(item, "name") ?? string.Empty;
            UnionNameProblems(where, name, problems);
            if (index.Values.Any(entry => entry.Kind == "union" && string.Equals(entry.UnionName, name, StringComparison.Ordinal)))
            {
                problems.Add(where + ": the board already has a union named " + SchEdit.Quote(name) + "; add to it with union, or choose another name.");
            }

            return;
        }

        if (kind == "board_outline")
        {
            ObjectEdits.Fields(where, kind, given, new[] { "points" }, Array.Empty<string>(), problems);
            CheckPolygonPoints(item, "points", where, problems);
            return;
        }

        if (kind == "component")
        {
            ObjectEdits.Fields(
                where,
                kind,
                given,
                new[] { "designator", "location" },
                new[]
                {
                    "footprint", "library", "comment", "description", "rotation", "side",
                    "source_unique_id", "source_hierarchical_path",
                    "source_component_library", "source_lib_reference", "source_footprint_library",
                    "parameters", "pad_nets",
                    "locked", "primitives_locked", "designator_visible", "comment_visible", "union",
                },
                problems);
            if (given.Contains("location"))
            {
                Position(item, "location", where, problems);
            }

            if (ObjectEdits.Text(item, "side") is string side && side != "top" && side != "bottom")
            {
                problems.Add(where + ": side must be \"top\" or \"bottom\".");
            }

            if (item.TryGetProperty("parameters", out JsonElement paramsEl) &&
                TryReadStringMap(paramsEl, where + ".parameters", problems, out Dictionary<string, string> paramMap))
            {
                foreach (string paramKey in paramMap.Keys)
                {
                    if (string.IsNullOrWhiteSpace(paramKey))
                    {
                        problems.Add(where + ".parameters keys must be non-empty parameter names.");
                        break;
                    }
                }
            }

            if (item.TryGetProperty("pad_nets", out JsonElement padNetsEl) &&
                TryReadStringMap(padNetsEl, where + ".pad_nets", problems, out Dictionary<string, string> padNets))
            {
                foreach (string padKey in padNets.Keys)
                {
                    if (string.IsNullOrWhiteSpace(padKey))
                    {
                        problems.Add(where + ".pad_nets keys must be non-empty pad designators.");
                        break;
                    }
                }
            }

            string? library = ObjectEdits.Text(item, "library");
            string? footprint = ObjectEdits.Text(item, "footprint");
            if (!string.IsNullOrWhiteSpace(library))
            {
                if (string.IsNullOrWhiteSpace(footprint))
                {
                    problems.Add(where + ": footprint is required when library is specified.");
                }

                if (!ReadOperations.TryNormalizeAbsolutePath(library, out string fullLib))
                {
                    problems.Add(where + ".library must be a full path to a .PcbLib.");
                }
                else if (FindOpenPcbLibrary(fullLib) == null && !File.Exists(fullLib))
                {
                    problems.Add(where + ".library does not exist: " + fullLib);
                }
            }

            CheckUnionRef(item, where, index, refKinds, problems);
            return;
        }

        string parent = ObjectEdits.Text(item, "parent") ?? string.Empty;
        if (parent.Length > 0)
        {
            if (!ComponentChildKinds.Contains(kind))
            {
                problems.Add(where + ": a " + kind + " cannot have a component parent.");
            }
            else if (parent.StartsWith("@", StringComparison.Ordinal))
            {
                string targetRef = parent.Substring(1);
                if (!refKinds.TryGetValue(targetRef, out string? rk) || rk != "component")
                {
                    problems.Add(where + ": parent " + SchEdit.Quote(parent) + " must refer to a component created in this call.");
                }
            }
            else if (!(index.TryGetValue(parent, out Entry? target) && target.Kind == "component"))
            {
                problems.Add(where + ": parent " + SchEdit.Quote(parent) + " is not a component on this board.");
            }
            else if (!target.Primitive!.GetState_Moveable())
            {
                problems.Add(where + ": parent component " + LiveBoard.Designator((IPCB_Component)target.Primitive!) + " is locked; unlock it first.");
            }
        }

        CheckUnionRef(item, where, index, refKinds, problems);

        switch (kind)
        {
            case "track":
                ObjectEdits.Fields(where, kind, given, new[] { "layer", "start", "end", "line_width" }, new[] { "union", "net", "parent" }, problems);
                CheckLayerField(item, "layer", where, allowMultiLayer: false, enabledLayerTokens, problems);
                if (given.Contains("start") && given.Contains("end"))
                {
                    var (x1, y1) = Position(item, "start", where, problems);
                    var (x2, y2) = Position(item, "end", where, problems);
                    if (x1 == x2 && y1 == y2)
                    {
                        problems.Add(where + ": the track starts and ends at the same point.");
                    }
                }

                if (given.Contains("line_width"))
                {
                    Length(item, "line_width", where, problems);
                }

                break;

            case "arc":
                ObjectEdits.Fields(where, kind, given, new[] { "layer", "center", "radius", "start_angle", "end_angle", "line_width" }, new[] { "union", "net", "parent" }, problems);
                CheckLayerField(item, "layer", where, allowMultiLayer: false, enabledLayerTokens, problems);
                if (given.Contains("center")) Position(item, "center", where, problems);
                if (given.Contains("radius")) Length(item, "radius", where, problems);
                if (given.Contains("line_width")) Length(item, "line_width", where, problems);
                if (given.Contains("start_angle")) Angle(item, "start_angle", where, problems);
                if (given.Contains("end_angle")) Angle(item, "end_angle", where, problems);
                break;

            case "text":
                ObjectEdits.Fields(where, kind, given, new[] { "layer", "location", "text", "height" }, new[] { "union", "parent", "rotation", "mirrored", "font", "font_name", "stroke_width" }, problems);
                CheckLayerField(item, "layer", where, allowMultiLayer: false, enabledLayerTokens, problems);
                CheckTextFields(item, where, problems);
                break;

            case "fill":
                ObjectEdits.Fields(where, kind, given, new[] { "layer", "corner1", "corner2" }, new[] { "union", "net", "parent", "rotation" }, problems);
                CheckLayerField(item, "layer", where, allowMultiLayer: false, enabledLayerTokens, problems);
                if (given.Contains("corner1") && given.Contains("corner2"))
                {
                    var (x1, y1) = Position(item, "corner1", where, problems);
                    var (x2, y2) = Position(item, "corner2", where, problems);
                    if (x1 == x2 || y1 == y2)
                    {
                        problems.Add(where + ": a fill's corners must differ in both x and y.");
                    }
                }

                break;

            case "region":
                ObjectEdits.Fields(where, kind, given, new[] { "layer", "points" }, new[] { "union", "net", "parent", "region_kind", "is_keepout" }, problems);
                CheckLayerField(item, "layer", where, allowMultiLayer: false, enabledLayerTokens, problems);
                CheckPolygonPoints(item, "points", where, problems);
                if (ObjectEdits.Text(item, "region_kind") is string rk && !PcbLibObjects.TryParseRegionKind(rk, out _))
                {
                    problems.Add(where + ": unknown region_kind " + SchEdit.Quote(rk) + ".");
                }

                break;

            case "body_3d":
                ObjectEdits.Fields(where, kind, given, new[] { "layer" }, new[] { "union", "parent", "location", "points", "standoff_height", "overall_height", "step_file", "identifier", "rotation_x", "rotation_y", "rotation_z", "color" }, problems);
                CheckLayerField(item, "layer", where, allowMultiLayer: false, enabledLayerTokens, problems);
                string? stepFile = ObjectEdits.Text(item, "step_file");
                if (string.IsNullOrWhiteSpace(stepFile) && !given.Contains("points"))
                {
                    problems.Add(where + ": body_3d requires either points or step_file.");
                }

                if (given.Contains("location"))
                {
                    Position(item, "location", where, problems);
                    if (given.Contains("points"))
                    {
                        problems.Add(where + ": body_3d with points already specifies vertex coordinates; omit location.");
                    }
                }

                if (given.Contains("points"))
                {
                    CheckPolygonPoints(item, "points", where, problems);
                }

                if (!string.IsNullOrWhiteSpace(stepFile))
                {
                    if (!ReadOperations.TryNormalizeAbsolutePath(stepFile, out string fullStep) || !File.Exists(fullStep))
                    {
                        problems.Add(where + ".step_file must be an existing full path to a .step/.stp file.");
                    }
                    else if (!ReadOperations.IsValidStepFile(fullStep))
                    {
                        problems.Add(where + ".step_file does not have a valid ISO-10303-21 STEP header.");
                    }
                }

                break;

            case "via":
                ObjectEdits.Fields(where, kind, given, new[] { "location", "diameter", "hole" }, new[] { "from_layer", "to_layer", "net", "tenting_top", "tenting_bottom", "union" }, problems);
                if (given.Contains("location")) Position(item, "location", where, problems);
                int dia = given.Contains("diameter") ? Length(item, "diameter", where, problems) : 0;
                int hole = given.Contains("hole") ? Length(item, "hole", where, problems) : 0;
                if (dia > 0 && hole > 0)
                {
                    foreach (string err in PcbHelpers.ValidateViaGeometry(dia, hole))
                    {
                        problems.Add(where + ": " + err);
                    }
                }

                if (given.Contains("from_layer")) CheckLayerField(item, "from_layer", where, allowMultiLayer: false, enabledLayerTokens, problems);
                if (given.Contains("to_layer")) CheckLayerField(item, "to_layer", where, allowMultiLayer: false, enabledLayerTokens, problems);
                break;

            case "pad":
                ObjectEdits.Fields(
                    where,
                    kind,
                    given,
                    new[] { "layer", "location", "designator", "width", "height" },
                    new[] { "parent", "union", "net", "shape", "rotation", "hole", "plated", "corner_radius", "solder_mask_expansion", "paste_mask_expansion", "tenting_top", "tenting_bottom", "is_keepout" },
                    problems);
                CheckLayerField(item, "layer", where, allowMultiLayer: true, enabledLayerTokens, problems);
                if (given.Contains("location")) Position(item, "location", where, problems);
                if (given.Contains("width")) Length(item, "width", where, problems);
                if (given.Contains("height")) Length(item, "height", where, problems);
                if (ObjectEdits.Text(item, "shape") is string shapeStr && !PcbLibObjects.TryParsePadShape(shapeStr, out _))
                {
                    problems.Add(where + ": unknown pad shape " + SchEdit.Quote(shapeStr) + ".");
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
                            try { _ = Lengths.ToCoord(maskEl.GetDouble(), Writer.Unit); }
                            catch (OverflowException exception) { problems.Add(where + "." + maskField + ": " + exception.Message); }
                        }
                    }
                }

                break;

            case "polygon":
                ObjectEdits.Fields(where, kind, given, new[] { "layer", "points" }, new[] { "net", "name", "remove_dead", "union" }, problems);
                CheckLayerField(item, "layer", where, allowMultiLayer: false, enabledLayerTokens, problems);
                CheckPolygonPoints(item, "points", where, problems);
                break;

            default:
                problems.Add(where + ": create_objects cannot create a " + kind + " on a board; supported kinds are component, track, arc, via, pad, text, fill, region, polygon, body_3d, board_outline, and union.");
                break;
        }
    }

    private IPCB_Component CreateComponent(
        JsonElement item,
        Dictionary<string, Entry> index,
        Dictionary<string, int> unionsByRef,
        List<(IPCB_Component Component, string Designator, Dictionary<string, string> PadNets)> pendingPadNets,
        Stack<Action> reverts)
    {
        var comp = (IPCB_Component)Make(live.Server, TObjectId.eComponentObject);
        string designator = ObjectEdits.Text(item, "designator") ?? string.Empty;
        string comment = ObjectEdits.Text(item, "comment") ?? string.Empty;
        string footprint = ObjectEdits.Text(item, "footprint") ?? string.Empty;
        string library = ObjectEdits.Text(item, "library") ?? string.Empty;
        var (x, y) = Coordinates(item.GetProperty("location"), "location", new List<string>());
        double rotation = ObjectEdits.Number(item, "rotation") ?? 0;
        bool bottom = ObjectEdits.Text(item, "side") == "bottom";
        bool locked = ObjectEdits.Flag(item, "locked") ?? false;
        string union = ObjectEdits.Text(item, "union") ?? string.Empty;

        comp.SetState_V7Layer(live.LayerFromToken("TOP"));
        comp.SetState_XLocation(0);
        comp.SetState_YLocation(0);
        comp.SetState_Pattern(footprint.Length > 0 ? footprint : designator);

        if (library.Length > 0)
        {
            ReadOperations.TryNormalizeAbsolutePath(library, out string fullLib);
            (IPCB_LibComponent sourceFp, bool ownsTemp) = ResolveFootprint(fullLib.Length > 0 ? fullLib : library, footprint);
            try
            {
                PcbLibObjects.WalkFootprint(sourceFp, child =>
                {
                    IPCB_Primitive? copy = child.Replicate();
                    if (copy != null)
                    {
                        comp.AddPCBObject(copy);
                    }
                });
                if (string.IsNullOrWhiteSpace(footprint))
                {
                    comp.SetState_Pattern(sourceFp.GetState_Pattern() ?? string.Empty);
                }
            }
            finally
            {
                if (ownsTemp)
                {
                    live.Server.DestroyPCBLibComp(ref sourceFp);
                }
            }
        }

        comp.SetState_SourceDesignator(designator);
        if (comp.GetState_Name() is IPCB_Text desText)
        {
            desText.SetState_Text(designator);
        }

        if (comp.GetState_Comment() is IPCB_Text comText)
        {
            comText.SetState_Text(comment);
        }

        if (ObjectEdits.Text(item, "description") is string desc)
        {
            comp.SetState_SourceDescription(desc);
        }

        if (ObjectEdits.Text(item, "source_unique_id") is string srcUid)
        {
            comp.SetState_SourceUniqueId(srcUid);
        }

        if (ObjectEdits.Text(item, "source_hierarchical_path") is string srcHier)
        {
            comp.SetState_SourceHierarchicalPath(srcHier);
        }

        if (ObjectEdits.Text(item, "source_component_library") is string srcCompLib)
        {
            comp.SetState_SourceComponentLibrary(srcCompLib);
        }

        if (ObjectEdits.Text(item, "source_lib_reference") is string srcLibRef)
        {
            comp.SetState_SourceLibReference(srcLibRef);
            comp.SetState_SourceCompDesignItemID(srcLibRef);
        }

        if (ObjectEdits.Text(item, "source_footprint_library") is string srcFpLib)
        {
            comp.SetState_SourceFootprintLibrary(srcFpLib);
        }

        live.Board.AddPCBObject(comp);
        reverts.Push(() => live.Board.RemovePCBObject(comp));

        comp.MoveToXY(x, y);
        if (Math.Abs(rotation) > 1e-6)
        {
            comp.RotateAroundXY(x, y, rotation);
        }

        if (bottom)
        {
            comp.FlipComponent();
        }

        comp.SetState_Moveable(!locked);
        if (ObjectEdits.Flag(item, "primitives_locked") is bool primLocked)
        {
            comp.SetState_PrimitiveLock(primLocked);
        }

        if (ObjectEdits.Flag(item, "designator_visible") is bool desVis)
        {
            comp.SetState_NameOn(desVis);
        }

        if (ObjectEdits.Flag(item, "comment_visible") is bool comVis)
        {
            comp.SetState_CommentOn(comVis);
        }

        if (union.Length > 0)
        {
            comp.SetState_UnionIndex(UnionIndex(union, index, unionsByRef));
        }

        if (item.TryGetProperty("parameters", out JsonElement paramsEl) &&
            TryReadStringMap(paramsEl, "parameters", new List<string>(), out Dictionary<string, string> paramMap) &&
            paramMap.Count > 0)
        {
            var trimmedParams = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (KeyValuePair<string, string> kv in paramMap)
            {
                string key = kv.Key.Trim();
                if (key.Length > 0)
                {
                    trimmedParams[key] = kv.Value;
                }
            }

            if (trimmedParams.Count > 0)
            {
                Modify(comp, () => AltiumSdkCompat.WriteComponentUserParameters(live, comp, trimmedParams));
            }
        }

        if (item.TryGetProperty("pad_nets", out JsonElement padNetsEl) &&
            TryReadStringMap(padNetsEl, "pad_nets", new List<string>(), out Dictionary<string, string> padNets) &&
            padNets.Count > 0)
        {
            pendingPadNets.Add((comp, designator, padNets));
        }

        return comp;
    }

    private void ApplyPendingComponentPadNets(
        List<(IPCB_Component Component, string Designator, Dictionary<string, string> PadNets)> pendingPadNets,
        Dictionary<string, IPCB_Net> touchedNets,
        Stack<Action> reverts)
    {
        if (pendingPadNets.Count == 0)
        {
            return;
        }

        // Validate every pad_nets key against the component's actual pads before mutating or creating nets.
        var resolvedAssignments = new List<(IPCB_Component Comp, List<IPCB_Pad> Pads, string NetName)>();
        foreach (var (comp, des, padNets) in pendingPadNets)
        {
            var padsByName = new Dictionary<string, List<IPCB_Pad>>(StringComparer.OrdinalIgnoreCase);
            IPCB_GroupIterator iter = comp.GroupIterator_Create();
            try
            {
                iter.AddFilter_ObjectSet(new TObjectSet(TObjectId.ePadObject));
                iter.AddFilter_AllLayers();
                for (IPCB_Primitive? child = iter.FirstPCBObject(); child != null; child = iter.NextPCBObject())
                {
                    if (child is IPCB_Pad pad)
                    {
                        string padName = (pad.GetState_Name() ?? string.Empty).Trim();
                        if (padName.Length == 0)
                        {
                            continue;
                        }

                        if (!padsByName.TryGetValue(padName, out List<IPCB_Pad>? list))
                        {
                            list = new List<IPCB_Pad>();
                            padsByName[padName] = list;
                        }

                        list.Add(pad);
                    }
                }
            }
            finally
            {
                comp.GroupIterator_Destroy(ref iter);
            }

            foreach (KeyValuePair<string, string> kv in padNets)
            {
                string padKey = kv.Key.Trim();
                if (!padsByName.TryGetValue(padKey, out List<IPCB_Pad>? matchedPads) || matchedPads.Count == 0)
                {
                    string available = padsByName.Count == 0
                        ? "(none)"
                        : string.Join(", ", padsByName.Keys.OrderBy(k => k, StringComparer.OrdinalIgnoreCase));
                    throw OperationException.BadInput(
                        "component " + SchEdit.Quote(des) + ": pad_nets references unknown pad " +
                        SchEdit.Quote(padKey) + " (available pads: " + available + ").");
                }

                resolvedAssignments.Add((comp, matchedPads, kv.Value.Trim()));
            }
        }

        foreach (var (_, pads, netName) in resolvedAssignments)
        {
            if (netName.Length == 0)
            {
                foreach (IPCB_Pad pad in pads)
                {
                    IPCB_Net? oldNet = pad.GetState_Net();
                    Modify(pad, () => pad.SetState_Net(null!));
                    reverts.Push(() => Modify(pad, () => pad.SetState_Net(oldNet!)));
                }

                continue;
            }

            IPCB_Net net = live.FindOrCreateNet(netName, out bool createdNet);
            if (createdNet)
            {
                // Push net removal BEFORE pad net revert so LIFO rollback detaches pads first.
                reverts.Push(() => live.Board.RemovePCBObject(net));
            }

            foreach (IPCB_Pad pad in pads)
            {
                IPCB_Net? oldNet = pad.GetState_Net();
                Modify(pad, () => pad.SetState_Net(net));
                reverts.Push(() => Modify(pad, () => pad.SetState_Net(oldNet!)));
            }

            touchedNets[netName] = net;
        }
    }

    private IPCB_Primitive CreatePrimitive(
        JsonElement item,
        Dictionary<string, Entry> index,
        Dictionary<string, int> unionsByRef,
        Dictionary<string, IPCB_Component> componentsByRef,
        Dictionary<string, IPCB_Net> touchedNets,
        Stack<Action> reverts)
    {
        string kind = ObjectEdits.Text(item, "kind")!;
        string union = ObjectEdits.Text(item, "union") ?? string.Empty;
        string parent = ObjectEdits.Text(item, "parent") ?? string.Empty;
        string netName = ObjectEdits.Text(item, "net") ?? string.Empty;

        IPCB_Component? ownerComp = null;
        if (parent.Length > 0)
        {
            ownerComp = parent.StartsWith("@", StringComparison.Ordinal)
                ? componentsByRef[parent.Substring(1)]
                : (IPCB_Component)index[parent].Primitive!;
        }

        IPCB_Primitive primitive;
        if (kind == "via")
        {
            var via = (IPCB_Via)Make(live.Server, TObjectId.eViaObject);
            var (vx, vy) = Coordinates(item.GetProperty("location"), "location", new List<string>());
            via.SetState_XLocation(vx);
            via.SetState_YLocation(vy);
            via.SetState_Size(Lengths.ToCoord(item.GetProperty("diameter").GetDouble(), Writer.Unit));
            via.SetState_HoleSize(Lengths.ToCoord(item.GetProperty("hole").GetDouble(), Writer.Unit));
            string fromTok = live.ResolveLayer(ObjectEdits.Text(item, "from_layer") ?? "TOP") ?? "TOP";
            string toTok = live.ResolveLayer(ObjectEdits.Text(item, "to_layer") ?? "BOTTOM") ?? "BOTTOM";
            via.SetState_HighLayer(live.LayerFromToken(fromTok));
            via.SetState_LowLayer(live.LayerFromToken(toTok));
            if (ObjectEdits.Flag(item, "tenting_top") is bool tt) via.SetState_IsTenting_Top(tt);
            if (ObjectEdits.Flag(item, "tenting_bottom") is bool tb) via.SetState_IsTenting_Bottom(tb);
            primitive = via;
        }
        else if (kind == "polygon")
        {
            var polygon = (IPCB_Polygon)Make(live.Server, TObjectId.ePolyObject);
            string token = live.ResolveLayer(ObjectEdits.Text(item, "layer")!)!;
            polygon.SetState_V7Layer(live.LayerFromToken(token));
            if (ObjectEdits.Text(item, "name") is string polyName && polyName.Length > 0)
            {
                polygon.SetState_Name(polyName);
            }

            polygon.SetState_RemoveDead(ObjectEdits.Flag(item, "remove_dead") ?? true);
            ApplyPolygonPoints(polygon, ReadPoints(item, "points"));
            primitive = polygon;
        }
        else
        {
            // Child primitives of a synthesized component are positioned relative to the component's
            // location on the board; free board primitives are positioned relative to the board origin.
            long refOriginX = ownerComp != null ? ownerComp.GetState_XLocation() : Writer.OriginX;
            long refOriginY = ownerComp != null ? ownerComp.GetState_YLocation() : Writer.OriginY;
            (primitive, _) = PcbLibEdit.CreateFootprintPrimitive(live, item, kind, Writer.Unit, refOriginX, refOriginY, kind);
            if (ownerComp != null && primitive is IPCB_ComponentBody createdBody)
            {
                double compRot = ownerComp.GetState_Rotation();
                if (Math.Abs(compRot) > 1e-6)
                {
                    createdBody.RotateAroundXY(ownerComp.GetState_XLocation(), ownerComp.GetState_YLocation(), compRot);
                }

                if ((long)ownerComp.GetState_V7Layer().ID == live.BottomLayerId &&
                    createdBody.GetBodyProjection() != TBoardSide.eBoardSide_Bottom)
                {
                    createdBody.FlipXY(ownerComp.GetState_XLocation(), TMirrorOperation.eHMirror);
                    createdBody.SetBodyProjection(TBoardSide.eBoardSide_Bottom);
                }
            }
        }

        if (union.Length > 0)
        {
            primitive.SetState_UnionIndex(UnionIndex(union, index, unionsByRef));
        }

        if (netName.Length > 0 && NettedKinds.Contains(kind))
        {
            IPCB_Net net = live.FindOrCreateNet(netName, out bool createdNet);
            if (createdNet)
            {
                reverts.Push(() => live.Board.RemovePCBObject(net));
            }

            primitive.SetState_Net(net);
            touchedNets[netName] = net;
        }

        if (ownerComp != null)
        {
            ownerComp.AddPCBObject(primitive);
            reverts.Push(() => ownerComp.RemovePCBObject(primitive));
        }
        else
        {
            live.Board.AddPCBObject(primitive);
            reverts.Push(() => live.Board.RemovePCBObject(primitive));
        }

        return primitive;
    }

    // -----------------------------------------------------------------------
    // update_objects
    // -----------------------------------------------------------------------

    public EditResult Update(List<JsonElement> changes, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, Entry> index = Index();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        var updates = new List<(Entry Entry, JsonElement Set, JsonElement Expect)>();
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

        bool editsFootprintChild = false;
        for (int i = 0; i < changes.Count; i++)
        {
            string where = "changes[" + i + "]";
            string id = ObjectEdits.Text(changes[i], "id") ?? string.Empty;
            if (!seen.Add(id))
            {
                problems.Add(where + ": " + id + " appears in an earlier change; give each object's fields in one change.");
                continue;
            }

            if (!index.TryGetValue(id, out Entry? entry))
            {
                problems.Add(where + ": the board has no object with the id " + id + ".");
                continue;
            }

            CheckUpdate(changes[i], where + " (" + entry.Kind + " " + id + ")", entry, index, unlockingIds, problems);
            JsonElement chSetObj = changes[i].GetProperty("set");
            if (entry.Owner != null && chSetObj.EnumerateObject().Any(p => p.Name is not ("net" or "locked" or "union")))
            {
                editsFootprintChild = true;
            }

            updates.Add((entry, chSetObj, changes[i].GetProperty("expect")));
        }

        Refuse(problems);
        var result = new EditResult();
        if (updates.Any(u => u.Entry.Kind == "union" && u.Set.TryGetProperty("name", out _)))
        {
            result.Notes.Add("Renaming a union is outside Undo: Ctrl+Z does not restore the old name" + (dryRun ? "." : "; rename it back with update_objects."));
        }

        if (editsFootprintChild)
        {
            result.Notes.Add("Edited footprint child primitive(s) directly on a placed board component; local board geometry now diverges from its source footprint library and may be overwritten by Update From PCB Libraries.");
        }

        if (dryRun)
        {
            result.Updated.AddRange(ReadBack(updates.Select(u => u.Entry.Id).ToList()));
            return result;
        }

        var touchedNets = new Dictionary<string, IPCB_Net>(StringComparer.OrdinalIgnoreCase);
        var polygonsToRebuild = new List<IPCB_Polygon>();
        IPCB_BoardOutline? outlineToRebuild = null;
        bool touchedLayers = false;

        Grouped("update_objects", reverts =>
        {
            // Apply parent component updates (unlock/move/rotate/flip) before component-owned child edits.
            foreach (var (entry, set, _) in updates.OrderBy(u => u.Entry.Owner != null ? 1 : 0))
            {
                if (entry.Kind == "layer")
                {
                    ApplyLayerUpdate(entry, set, reverts);
                    touchedLayers = true;
                }
                else if (entry.Kind == "board_outline")
                {
                    IPCB_BoardOutline outline = live.Board.GetState_BoardOutline() ?? live.Board.CreateBoardOutline();
                    List<(long X, long Y)> oldPts = BoardObjects.ReadPolyPoints(outline);
                    ApplyPolygonPoints(outline, ReadPoints(set, "points"));
                    outlineToRebuild = outline;
                    reverts.Push(() =>
                    {
                        ApplyPolygonPoints(outline, oldPts.Select(p => ((int)p.X, (int)p.Y)).ToList());
                    });
                    touchedLayers = true;
                }
                else if (entry.Kind == "union")
                {
                    string newName = ObjectEdits.Text(set, "name")!;
                    string oldName = entry.UnionName;
                    live.Unions.RenameUnion(entry.UnionIndex, newName);
                    reverts.Push(() => live.Unions.RenameUnion(entry.UnionIndex, oldName));
                }
                else if (entry.Primitive is IPCB_Component comp)
                {
                    if (set.TryGetProperty("location", out _) || set.TryGetProperty("rotation", out _) || set.TryGetProperty("side", out _))
                    {
                        CollectComponentNets(comp, touchedNets);
                    }

                    ApplyComponentUpdate(comp, set, index, reverts);
                }
                else if (entry.Primitive != null)
                {
                    ApplyPrimitiveUpdate(entry, set, index, touchedNets, reverts);
                    if (entry.Owner != null)
                    {
                        IPCB_Component owner = entry.Owner;
                        owner.GraphicallyInvalidate();
                        reverts.Push(() => owner.GraphicallyInvalidate());
                    }

                    if (entry.Primitive is IPCB_Polygon updatedPoly)
                    {
                        polygonsToRebuild.Add(updatedPoly);
                    }
                }
            }
        });

        if (outlineToRebuild != null)
        {
            outlineToRebuild.Rebuild();
            live.Board.UpdateBoardOutline();
        }

        foreach (IPCB_Polygon poly in polygonsToRebuild)
        {
            poly.Rebuild();
        }

        RefreshNets(touchedNets.Values);
        Finish(layerTabs: touchedLayers);
        result.Updated.AddRange(ReadBack(updates.Select(u => u.Entry.Id).Distinct().ToList()));
        return result;
    }

    private void CheckUpdate(JsonElement change, string where, Entry entry, Dictionary<string, Entry> index, HashSet<string> unlockingIds, List<string> problems)
    {
        string[] allowed = AllowedUpdateFields(entry);
        if (allowed.Length == 0)
        {
            problems.Add(where + ": update_objects cannot change a " + entry.Kind + " on a board.");
            return;
        }

        JsonElement set = change.GetProperty("set");
        JsonElement expect = change.GetProperty("expect");
        var setNames = set.EnumerateObject().Select(field => field.Name).ToHashSet(StringComparer.Ordinal);
        var expectNames = expect.EnumerateObject().Select(field => field.Name).ToHashSet(StringComparer.Ordinal);
        if (setNames.Count == 0)
        {
            problems.Add(where + ": set names no field to change.");
        }

        if (!setNames.SetEquals(expectNames))
        {
            problems.Add(where + ": expect must give the current value of exactly the fields in set (" + string.Join(", ", setNames) + ").");
        }

        bool unlocking = set.TryGetProperty("locked", out JsonElement lockVal) && lockVal.ValueKind == JsonValueKind.False;
        if (entry.Primitive != null && !unlocking)
        {
            Locked(entry, where, problems);
        }

        if (entry.Owner != null && !entry.Owner.GetState_Moveable() && !unlockingIds.Contains(BoardObjects.IdOf(entry.Owner)))
        {
            problems.Add(where + ": parent component " + LiveBoard.Designator(entry.Owner) + " is locked; unlock it first.");
        }

        foreach (JsonProperty field in set.EnumerateObject())
        {
            if (!allowed.Contains(field.Name))
            {
                problems.Add(where + ": a " + entry.Kind + "'s " + field.Name + " cannot be changed here; allowed fields: " + string.Join(", ", allowed) + ".");
                continue;
            }

            if (expect.TryGetProperty(field.Name, out JsonElement expectedEl))
            {
                if (field.Name == "parameters" && entry.Primitive is IPCB_Component pComp)
                {
                    if (TryReadStringMap(field.Value, where + ".set.parameters", problems, out Dictionary<string, string> setMap) &&
                        TryReadStringMap(expectedEl, where + ".expect.parameters", problems, out Dictionary<string, string> expMap))
                    {
                        problems.AddRange(PcbHelpers.ValidateParameterPatch(AltiumSdkCompat.ReadComponentParameters(pComp), setMap, expMap, where));
                    }

                    continue;
                }

                if (field.Name == "remove_parameters" && entry.Primitive is IPCB_Component rComp)
                {
                    if (TryReadStringList(field.Value, where + ".set.remove_parameters", problems, out List<string> remList) &&
                        TryReadStringList(expectedEl, where + ".expect.remove_parameters", problems, out List<string> expList))
                    {
                        problems.AddRange(PcbHelpers.ValidateRemoveParameters(AltiumSdkCompat.ReadComponentParameters(rComp), remList, expList, where));
                    }

                    continue;
                }

                CheckExpect(entry, field.Name, expectedEl, where, problems);
            }

            ValidateUpdateFieldValue(entry, field.Name, field.Value, set, where, index, problems);
        }

        if (entry.Primitive is IPCB_ComponentBody && set.TryGetProperty("step_file", out _) && set.TryGetProperty("points", out _))
        {
            problems.Add(where + ": step_file and points cannot be set together on a body_3d.");
        }

        if (entry.Primitive is IPCB_Via via && (set.TryGetProperty("diameter", out _) || set.TryGetProperty("hole", out _)))
        {
            int effDia = via.GetState_Size();
            int effHole = via.GetState_HoleSize();
            if (ObjectEdits.Number(set, "diameter") is double nd && double.IsFinite(nd))
            {
                try { effDia = Lengths.ToCoord(nd, Writer.Unit); } catch (OverflowException) { }
            }

            if (ObjectEdits.Number(set, "hole") is double nh && double.IsFinite(nh))
            {
                try { effHole = Lengths.ToCoord(nh, Writer.Unit); } catch (OverflowException) { }
            }

            if (effDia > 0 && effHole >= 0 && effDia <= effHole)
            {
                problems.Add(where + ": via diameter must be larger than hole.");
            }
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
                ? (live.ResolveLayer(padLayerEl.GetString() ?? string.Empty) ?? string.Empty)
                : live.LayerToken(chkPad.GetState_V7Layer());
            if (effLayer != "MULTILAYER")
            {
                problems.Add(where + ": hole > 0 requires layer MULTILAYER (through-hole pad).");
            }
        }
    }

    private static string[] AllowedUpdateFields(Entry entry) => entry.Kind switch
    {
        "union" => new[] { "name" },
        "board_outline" => new[] { "points" },
        "layer" => entry.MechanicalLayer != null
            ? new[] { "name", "enabled", "mechanical_pair" }
            : entry.CopperLayer != null
                ? new[] { "name", "copper_thickness", "dielectric_height", "dielectric_material", "dielectric_constant" }
                : Array.Empty<string>(),
        "component" => new[] { "location", "rotation", "side", "locked", "primitives_locked", "designator_visible", "comment_visible", "designator", "comment", "description", "footprint", "source_unique_id", "source_hierarchical_path", "source_component_library", "source_lib_reference", "source_footprint_library", "parameters", "remove_parameters", "union" },
        "track" => new[] { "union", "layer", "net", "locked", "start", "end", "line_width" },
        "arc" => new[] { "union", "layer", "net", "locked", "center", "radius", "start_angle", "end_angle", "line_width" },
        "via" => new[] { "union", "net", "locked", "location", "diameter", "hole", "from_layer", "to_layer", "tenting_top", "tenting_bottom" },
        "pad" => new[] { "union", "layer", "net", "locked", "location", "designator", "width", "height", "rotation", "shape", "hole", "plated", "corner_radius", "solder_mask_expansion", "paste_mask_expansion", "tenting_top", "tenting_bottom", "is_keepout" },
        "text" => new[] { "union", "layer", "locked", "location", "text", "height", "rotation", "mirrored", "font", "font_name", "stroke_width" },
        "fill" => new[] { "union", "layer", "net", "locked", "corner1", "corner2", "rotation" },
        "region" => new[] { "union", "layer", "net", "locked", "points", "region_kind", "is_keepout" },
        "body_3d" => new[] { "union", "layer", "locked", "location", "points", "step_file", "standoff_height", "overall_height", "identifier", "rotation_x", "rotation_y", "rotation_z", "color" },
        "polygon" => new[] { "union", "layer", "net", "locked", "name", "points", "remove_dead" },
        _ => Array.Empty<string>(),
    };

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
                if (pt.ValueKind != JsonValueKind.Object)
                {
                    problems.Add(where + ": expect.points[" + idx + "] must be a point {x, y}.");
                    return;
                }

                expPts.Add(Coordinates(pt, where + ".expect.points[" + idx + "]", problems));
                idx++;
            }

            if (expPts.Count != curPts.Count)
            {
                problems.Add(where + ": points has " + curPts.Count + " vertices, not the expected " + expPts.Count + ".");
                return;
            }

            for (int i = 0; i < expPts.Count; i++)
            {
                if (Math.Abs(expPts[i].X - curPts[i].X) > 10 || Math.Abs(expPts[i].Y - curPts[i].Y) > 10)
                {
                    problems.Add(where + ": points[" + i + "] does not match expected coordinates.");
                    return;
                }
            }

            return;
        }

        if (field is "location" or "start" or "end" or "center" or "corner1" or "corner2")
        {
            if (expected.ValueKind != JsonValueKind.Object)
            {
                problems.Add(where + ": expect." + field + " must be a point {x, y}.");
                return;
            }

            var (ex, ey) = Coordinates(expected, where + ".expect." + field, problems);
            var (cx, cy) = CurrentPoint(entry, field);
            if (Math.Abs((long)ex - cx) > 10 || Math.Abs((long)ey - cy) > 10)
            {
                problems.Add(where + ": " + field + " does not match expected coordinates.");
            }

            return;
        }

        if (field is "locked" or "primitives_locked" or "designator_visible" or "comment_visible" or "enabled" or "mirrored" or "plated" or "is_keepout" or "remove_dead" or "tenting_top" or "tenting_bottom")
        {
            bool? cur = CurrentBool(entry, field);
            bool? exp = expected.ValueKind is JsonValueKind.True or JsonValueKind.False ? expected.GetBoolean() : null;
            if (cur != exp)
            {
                problems.Add(where + ": " + field + " is " + cur + ", not the expected " + exp + ".");
            }

            return;
        }

        if (field is "rotation" or "start_angle" or "end_angle" or "rotation_x" or "rotation_y" or "rotation_z" or "dielectric_constant")
        {
            double cur = CurrentNumber(entry, field);
            if (expected.ValueKind != JsonValueKind.Number || Math.Abs(expected.GetDouble() - cur) > 0.05)
            {
                problems.Add(where + ": " + field + " is " + cur.ToString(CultureInfo.InvariantCulture) + ", not the expected " + expected + ".");
            }

            return;
        }

        if (field is "line_width" or "stroke_width" or "radius" or "diameter" or "hole" or "width" or "height" or "corner_radius" or "solder_mask_expansion" or "paste_mask_expansion" or "standoff_height" or "overall_height" or "copper_thickness" or "dielectric_height")
        {
            int curCoord = CurrentCoordLength(entry, field);
            if (expected.ValueKind != JsonValueKind.Number)
            {
                problems.Add(where + ": expect." + field + " must be a number.");
                return;
            }

            int expCoord;
            try
            {
                expCoord = Lengths.ToCoord(expected.GetDouble(), Writer.Unit);
            }
            catch (OverflowException exception)
            {
                problems.Add(where + ": expect." + field + ": " + exception.Message);
                return;
            }

            if (Math.Abs((long)expCoord - curCoord) > 10)
            {
                problems.Add(where + ": " + field + " is " + Lengths.FromCoord(curCoord, Writer.Unit).ToString(CultureInfo.InvariantCulture) + ", not the expected " + expected + ".");
            }

            return;
        }

        string currentStr = CurrentString(entry, field);
        string expectedStr = expected.ValueKind == JsonValueKind.String ? expected.GetString()! : "(not given)";
        if (field == "layer" || field == "from_layer" || field == "to_layer" || field == "mechanical_pair")
        {
            string normExp = expectedStr.Length == 0 ? string.Empty : (live.ResolveLayer(expectedStr) ?? expectedStr);
            if (!string.Equals(currentStr, normExp, StringComparison.OrdinalIgnoreCase))
            {
                problems.Add(where + ": " + field + " is " + SchEdit.Quote(currentStr) + ", not the expected " + SchEdit.Quote(expectedStr) + ".");
            }
        }
        else if (field == "color")
        {
            if (!string.Equals(currentStr, expectedStr, StringComparison.OrdinalIgnoreCase))
            {
                problems.Add(where + ": " + field + " is " + SchEdit.Quote(currentStr) + ", not the expected " + SchEdit.Quote(expectedStr) + ".");
            }
        }
        else if (!string.Equals(currentStr, expectedStr, StringComparison.Ordinal))
        {
            problems.Add(where + ": " + field + " is " + SchEdit.Quote(currentStr) + ", not the expected " + SchEdit.Quote(expectedStr) + ".");
        }
    }

    private List<(long X, long Y)> CurrentPoints(Entry entry)
    {
        if (entry.Kind == "board_outline")
        {
            IPCB_BoardOutline? outline = live.Board.GetState_BoardOutline();
            return outline == null ? new List<(long X, long Y)>() : BoardObjects.ReadPolyPoints(outline);
        }

        if (entry.Primitive is IPCB_Polygon poly)
        {
            return BoardObjects.ReadPolyPoints(poly);
        }

        if (entry.Primitive is IPCB_Region region)
        {
            IPCB_Contour? contour = region.GetMainContour();
            var pts = new List<(long X, long Y)>();
            int count = contour?.GetState_Count() ?? 0;
            for (int i = 0; i < count; i++)
            {
                pts.Add((contour!.GetState_PointX(i), contour.GetState_PointY(i)));
            }

            return pts;
        }

        return new List<(long X, long Y)>();
    }

    private void ValidateUpdateFieldValue(Entry entry, string field, JsonElement value, JsonElement set, string where, Dictionary<string, Entry> index, List<string> problems)
    {
        if (field is "locked" or "primitives_locked" or "designator_visible" or "comment_visible" or "enabled" or "mirrored" or "plated" or "is_keepout" or "remove_dead" or "tenting_top" or "tenting_bottom")
        {
            if (value.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
            {
                problems.Add(where + ": " + field + " must be a boolean.");
            }

            return;
        }

        if (field == "union")
        {
            if (value.ValueKind != JsonValueKind.String)
            {
                problems.Add(where + ": union must be a string.");
                return;
            }

            string u = value.GetString() ?? string.Empty;
            if (u.Length > 0 && !(index.TryGetValue(u, out Entry? union) && union.Kind == "union"))
            {
                problems.Add(where + ": " + SchEdit.Quote(u) + " is not a union of the board; create it with create_objects first.");
            }
        }
        else if (field == "name" && entry.Kind == "union")
        {
            if (value.ValueKind != JsonValueKind.String)
            {
                problems.Add(where + ": name must be a string.");
                return;
            }

            string n = value.GetString() ?? string.Empty;
            UnionNameProblems(where, n, problems);
            if (index.Values.Any(other => other.Kind == "union" && other.Id != entry.Id && string.Equals(other.UnionName, n, StringComparison.Ordinal)))
            {
                problems.Add(where + ": another union is already named " + SchEdit.Quote(n) + ".");
            }
        }
        else if (field is "layer" or "from_layer" or "to_layer")
        {
            if (value.ValueKind != JsonValueKind.String)
            {
                problems.Add(where + ": " + field + " must be a string.");
                return;
            }

            string ln = value.GetString() ?? string.Empty;
            string? tok = live.ResolveLayer(ln);
            if (tok == null)
            {
                problems.Add(where + ": unknown layer " + SchEdit.Quote(ln) + ".");
            }
            else if (tok == "MULTILAYER" && entry.Kind != "pad")
            {
                problems.Add(where + ": " + entry.Kind + " cannot be placed on Multi Layer.");
            }
            else if (!live.InStack(tok))
            {
                problems.Add(where + ": layer " + tok + " is not in the board's layer stack.");
            }
        }
        else if (field == "side")
        {
            string s = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (s != "top" && s != "bottom")
            {
                problems.Add(where + ": side must be \"top\" or \"bottom\".");
            }
        }
        else if (field is "location" or "start" or "end" or "center" or "corner1" or "corner2")
        {
            if (value.ValueKind != JsonValueKind.Object)
            {
                problems.Add(where + ": " + field + " must be a point {x, y}.");
            }
            else
            {
                Coordinates(value, where + "." + field, problems);
            }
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
                var (px, py) = Coordinates(pt, where + ".points[" + idx + "]", problems);
                pts.Add((px, py));
                idx++;
            }

            if (!PcbHelpers.HasNonZeroArea(pts))
            {
                problems.Add(where + ": points must have at least three non-collinear vertices.");
            }
        }
        else if (field is "line_width" or "stroke_width" or "radius" or "diameter" or "width" or "height" or "overall_height")
        {
            if (value.ValueKind != JsonValueKind.Number)
            {
                problems.Add(where + ": " + field + " must be a positive number.");
                return;
            }

            try
            {
                double v = value.GetDouble();
                if (!double.IsFinite(v) || Lengths.ToCoord(v, Writer.Unit) <= 0)
                {
                    problems.Add(where + ": " + field + " must be positive (Altium's grid is 0.0001 mil).");
                }
            }
            catch (OverflowException exception)
            {
                problems.Add(where + "." + field + ": " + exception.Message);
            }
        }
        else if (field is "hole" or "corner_radius" or "standoff_height")
        {
            if (value.ValueKind != JsonValueKind.Number)
            {
                problems.Add(where + ": " + field + " must be a non-negative number.");
                return;
            }

            try
            {
                double v = value.GetDouble();
                if (!double.IsFinite(v) || Lengths.ToCoord(v, Writer.Unit) < 0)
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
                _ = Lengths.ToCoord(value.GetDouble(), Writer.Unit);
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
        else if (field == "color")
        {
            string hex = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (!AltiumNames.TryAltiumColorFromHex(hex, out _))
            {
                problems.Add(where + ".color must be a #RRGGBB hex color.");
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
        else if (field == "shape")
        {
            string sh = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (!PcbLibObjects.TryParsePadShape(sh, out _))
            {
                problems.Add(where + ": unknown pad shape " + SchEdit.Quote(sh) + ".");
            }
        }
        else if (field == "region_kind")
        {
            string rk = value.ValueKind == JsonValueKind.String ? value.GetString() ?? string.Empty : string.Empty;
            if (!PcbLibObjects.TryParseRegionKind(rk, out _))
            {
                problems.Add(where + ": unknown region_kind " + SchEdit.Quote(rk) + ".");
            }
        }
        else if (field == "mechanical_pair")
        {
            if (value.ValueKind != JsonValueKind.String)
            {
                problems.Add(where + ": mechanical_pair must be a string.");
                return;
            }

            (_, string? pairProblem) = PcbHelpers.ValidateMechanicalPairTarget(entry.Id, value.GetString(), live.ResolveLayer);
            if (pairProblem != null)
            {
                problems.Add(where + ": " + pairProblem);
            }
        }
        else if (field is "copper_thickness" or "dielectric_height" or "dielectric_constant")
        {
            if (value.ValueKind != JsonValueKind.Number || !double.IsFinite(value.GetDouble()))
            {
                problems.Add(where + ": " + field + " must be a finite number.");
                return;
            }

            double v = value.GetDouble();
            List<string> stackProblems = PcbHelpers.ValidateStackupValues(
                field == "copper_thickness" ? v : null,
                field == "dielectric_height" ? v : null,
                field == "dielectric_constant" ? v : null);
            foreach (string sp in stackProblems)
            {
                problems.Add(where + ": " + sp);
            }
        }
        else if (field is "name" or "designator" or "comment" or "description" or "footprint" or "source_unique_id" or "source_hierarchical_path" or "source_component_library" or "source_lib_reference" or "source_footprint_library" or "identifier" or "net" or "dielectric_material")
        {
            if (value.ValueKind != JsonValueKind.String)
            {
                problems.Add(where + ": " + field + " must be a string.");
            }
        }
    }

    private void ApplyLayerUpdate(Entry entry, JsonElement set, Stack<Action> reverts)
    {
        if (entry.MechanicalLayer is IPCB_MechanicalLayer mech)
        {
            if (ObjectEdits.Text(set, "name") is string newName)
            {
                string oldName = mech.GetState_LayerName() ?? string.Empty;
                mech.SetState_LayerName(newName);
                reverts.Push(() => mech.SetState_LayerName(oldName));
            }

            if (ObjectEdits.Flag(set, "enabled") is bool newEnabled)
            {
                bool oldEnabled = mech.GetState_MechLayerEnabled();
                mech.SetState_MechLayerEnabled(newEnabled);
                reverts.Push(() => mech.SetState_MechLayerEnabled(oldEnabled));
            }

            if (set.TryGetProperty("mechanical_pair", out JsonElement pairEl))
            {
                string rawPair = pairEl.GetString() ?? string.Empty;
                (string? normPair, _) = PcbHelpers.ValidateMechanicalPairTarget(entry.Id, rawPair, live.ResolveLayer);
                TV7_Layer selfLayer = live.LayerFromToken(entry.Id);
                TV7_Layer? partnerLayer = string.IsNullOrEmpty(normPair) ? null : live.LayerFromToken(normPair);
                TV7_Layer? oldPartner = AltiumSdkCompat.SetMechanicalPair(live, selfLayer, partnerLayer);
                reverts.Push(() => AltiumSdkCompat.SetMechanicalPair(live, selfLayer, oldPartner));
            }
        }
        else if (entry.CopperLayer is IPCB_LayerObject_V7 copper)
        {
            if (ObjectEdits.Text(set, "name") is string newName)
            {
                string oldName = copper.GetState_LayerName() ?? string.Empty;
                copper.SetState_LayerName(newName);
                reverts.Push(() => copper.SetState_LayerName(oldName));
            }

            if (ObjectEdits.Number(set, "copper_thickness") is double ct)
            {
                int oldCt = copper.GetState_CopperThickness();
                copper.SetState_CopperThickness(Lengths.ToCoord(ct, Writer.Unit));
                reverts.Push(() => copper.SetState_CopperThickness(oldCt));
            }

            IPCB_DielectricObject? dielectric = copper.Dielectric();
            if (dielectric != null)
            {
                if (ObjectEdits.Number(set, "dielectric_height") is double dh)
                {
                    int oldDh = dielectric.GetState_DielectricHeight();
                    dielectric.SetState_DielectricHeight(Lengths.ToCoord(dh, Writer.Unit));
                    reverts.Push(() => dielectric.SetState_DielectricHeight(oldDh));
                }

                if (ObjectEdits.Text(set, "dielectric_material") is string dm)
                {
                    string oldDm = dielectric.GetState_DielectricMaterial() ?? string.Empty;
                    dielectric.SetState_DielectricMaterial(dm);
                    reverts.Push(() => dielectric.SetState_DielectricMaterial(oldDm));
                }

                if (ObjectEdits.Number(set, "dielectric_constant") is double dk)
                {
                    double oldDk = dielectric.GetState_DielectricConstant();
                    dielectric.SetState_DielectricConstant(dk);
                    reverts.Push(() => dielectric.SetState_DielectricConstant(oldDk));
                }
            }
        }
    }

    private void ApplyComponentUpdate(IPCB_Component comp, JsonElement set, Dictionary<string, Entry> index, Stack<Action> reverts)
    {
        int oldX = comp.GetState_XLocation(), oldY = comp.GetState_YLocation();
        bool oldBottom = (long)comp.GetState_V7Layer().ID == live.BottomLayerId;
        bool oldMoveable = comp.GetState_Moveable();
        int oldUnion = comp.GetState_UnionIndex();

        comp.BeginModify();
        try
        {
            if (ObjectEdits.Flag(set, "locked") is bool locked)
            {
                comp.SetState_Moveable(!locked);
                reverts.Push(() => Modify(comp, () => comp.SetState_Moveable(oldMoveable)));
            }

            if (ObjectEdits.Flag(set, "primitives_locked") is bool primLocked)
            {
                bool oldPrimLocked = comp.GetState_PrimitiveLock();
                comp.SetState_PrimitiveLock(primLocked);
                reverts.Push(() => Modify(comp, () => comp.SetState_PrimitiveLock(oldPrimLocked)));
            }

            if (ObjectEdits.Flag(set, "designator_visible") is bool desVis)
            {
                bool oldDesVis = comp.GetState_NameOn();
                comp.SetState_NameOn(desVis);
                reverts.Push(() => Modify(comp, () => comp.SetState_NameOn(oldDesVis)));
            }

            if (ObjectEdits.Flag(set, "comment_visible") is bool comVis)
            {
                bool oldComVis = comp.GetState_CommentOn();
                comp.SetState_CommentOn(comVis);
                reverts.Push(() => Modify(comp, () => comp.SetState_CommentOn(oldComVis)));
            }

            if (set.TryGetProperty("location", out JsonElement locEl))
            {
                var (nx, ny) = Coordinates(locEl, "location", new List<string>());
                comp.MoveToXY(nx, ny);
                reverts.Push(() => Modify(comp, () => comp.MoveToXY(oldX, oldY)));
            }

            if (ObjectEdits.Number(set, "rotation") is double targetRot)
            {
                double delta = PcbHelpers.NormalizeDeltaDegrees(targetRot, comp.GetState_Rotation());
                if (Math.Abs(delta) > 1e-6)
                {
                    comp.RotateAroundXY(comp.GetState_XLocation(), comp.GetState_YLocation(), delta);
                    reverts.Push(() => Modify(comp, () => comp.RotateAroundXY(comp.GetState_XLocation(), comp.GetState_YLocation(), -delta)));
                }
            }

            if (ObjectEdits.Text(set, "side") is string targetSide)
            {
                bool wantBottom = targetSide == "bottom";
                if (wantBottom != oldBottom)
                {
                    comp.FlipComponent();
                    reverts.Push(() => Modify(comp, () => comp.FlipComponent()));
                }
            }

            if (ObjectEdits.Text(set, "designator") is string newDes)
            {
                string oldDes = LiveBoard.Designator(comp);
                comp.SetState_SourceDesignator(newDes);
                comp.GetState_Name()?.SetState_Text(newDes);
                reverts.Push(() => Modify(comp, () =>
                {
                    comp.SetState_SourceDesignator(oldDes);
                    comp.GetState_Name()?.SetState_Text(oldDes);
                }));
            }

            if (ObjectEdits.Text(set, "comment") is string newCom)
            {
                string oldCom = comp.GetState_Comment()?.GetState_Text() ?? string.Empty;
                comp.GetState_Comment()?.SetState_Text(newCom);
                reverts.Push(() => Modify(comp, () => comp.GetState_Comment()?.SetState_Text(oldCom)));
            }

            if (ObjectEdits.Text(set, "footprint") is string newFp)
            {
                string oldFp = comp.GetState_Pattern() ?? string.Empty;
                comp.SetState_Pattern(newFp);
                reverts.Push(() => Modify(comp, () => comp.SetState_Pattern(oldFp)));
            }

            if (ObjectEdits.Text(set, "source_unique_id") is string newSrcUid)
            {
                string oldSrcUid = comp.GetState_SourceUniqueId() ?? string.Empty;
                comp.SetState_SourceUniqueId(newSrcUid);
                reverts.Push(() => Modify(comp, () => comp.SetState_SourceUniqueId(oldSrcUid)));
            }

            if (ObjectEdits.Text(set, "source_hierarchical_path") is string newSrcHier)
            {
                string oldSrcHier = comp.GetState_SourceHierarchicalPath() ?? string.Empty;
                comp.SetState_SourceHierarchicalPath(newSrcHier);
                reverts.Push(() => Modify(comp, () => comp.SetState_SourceHierarchicalPath(oldSrcHier)));
            }

            if (ObjectEdits.Text(set, "description") is string newDesc)
            {
                string oldDesc = comp.GetState_SourceDescription() ?? string.Empty;
                comp.SetState_SourceDescription(newDesc);
                reverts.Push(() => Modify(comp, () => comp.SetState_SourceDescription(oldDesc)));
            }

            if (ObjectEdits.Text(set, "source_component_library") is string newSrcCompLib)
            {
                string oldSrcCompLib = comp.GetState_SourceComponentLibrary() ?? string.Empty;
                comp.SetState_SourceComponentLibrary(newSrcCompLib);
                reverts.Push(() => Modify(comp, () => comp.SetState_SourceComponentLibrary(oldSrcCompLib)));
            }

            if (ObjectEdits.Text(set, "source_lib_reference") is string newSrcLibRef)
            {
                string oldSrcLibRef = comp.GetState_SourceLibReference() ?? string.Empty;
                string oldDesignItemId = comp.GetState_SourceCompDesignItemID() ?? string.Empty;
                comp.SetState_SourceLibReference(newSrcLibRef);
                comp.SetState_SourceCompDesignItemID(newSrcLibRef);
                reverts.Push(() => Modify(comp, () =>
                {
                    comp.SetState_SourceLibReference(oldSrcLibRef);
                    comp.SetState_SourceCompDesignItemID(oldDesignItemId);
                }));
            }

            if (ObjectEdits.Text(set, "source_footprint_library") is string newSrcFpLib)
            {
                string oldSrcFpLib = comp.GetState_SourceFootprintLibrary() ?? string.Empty;
                comp.SetState_SourceFootprintLibrary(newSrcFpLib);
                reverts.Push(() => Modify(comp, () => comp.SetState_SourceFootprintLibrary(oldSrcFpLib)));
            }

            if (set.TryGetProperty("parameters", out JsonElement paramsEl) || set.TryGetProperty("remove_parameters", out _))
            {
                Dictionary<string, string>? patchMap = null;
                if (set.TryGetProperty("parameters", out paramsEl))
                {
                    TryReadStringMap(paramsEl, "parameters", new List<string>(), out Dictionary<string, string> parsed);
                    patchMap = parsed;
                }

                List<string>? removeList = null;
                if (set.TryGetProperty("remove_parameters", out JsonElement remEl))
                {
                    TryReadStringList(remEl, "remove_parameters", new List<string>(), out List<string> parsedRem);
                    removeList = parsedRem;
                }

                Dictionary<string, string> oldUserParams = AltiumSdkCompat.ReadComponentUserParameters(comp);
                Dictionary<string, string> merged = PcbHelpers.MergeParameterPatch(oldUserParams, patchMap, removeList);
                AltiumSdkCompat.WriteComponentUserParameters(live, comp, merged);
                reverts.Push(() => Modify(comp, () => AltiumSdkCompat.WriteComponentUserParameters(live, comp, oldUserParams)));
            }

            if (set.TryGetProperty("union", out JsonElement uEl))
            {
                string uStr = uEl.GetString() ?? string.Empty;
                int newUnion = uStr.Length == 0 ? 0 : index[uStr].UnionIndex;
                comp.SetState_UnionIndex(newUnion);
                reverts.Push(() => SetUnion(comp, oldUnion));
            }
        }
        finally
        {
            comp.EndModify();
        }
    }

    private void ApplyPrimitiveUpdate(
        Entry entry,
        JsonElement set,
        Dictionary<string, Entry> index,
        Dictionary<string, IPCB_Net> touchedNets,
        Stack<Action> reverts)
    {
        IPCB_Primitive primitive = entry.Primitive!;
        primitive.BeginModify();
        try
        {
            if (ObjectEdits.Flag(set, "locked") is bool locked)
            {
                bool oldMoveable = primitive.GetState_Moveable();
                primitive.SetState_Moveable(!locked);
                reverts.Push(() => Modify(primitive, () => primitive.SetState_Moveable(oldMoveable)));
            }

            if (set.TryGetProperty("union", out JsonElement uEl))
            {
                string uStr = uEl.GetString() ?? string.Empty;
                int oldUnion = primitive.GetState_UnionIndex();
                int newUnion = uStr.Length == 0 ? 0 : index[uStr].UnionIndex;
                primitive.SetState_UnionIndex(newUnion);
                reverts.Push(() => SetUnion(primitive, oldUnion));
            }

            if (ObjectEdits.Text(set, "layer") is string layerStr)
            {
                TV7_Layer oldLayer = primitive.GetState_V7Layer();
                primitive.SetState_V7Layer(live.LayerFromToken(live.ResolveLayer(layerStr)!));
                reverts.Push(() => Modify(primitive, () => primitive.SetState_V7Layer(oldLayer)));
            }

            if (set.TryGetProperty("net", out JsonElement netEl) && NettedKinds.Contains(entry.Kind))
            {
                string netName = netEl.GetString() ?? string.Empty;
                IPCB_Net? oldNet = primitive.GetState_Net();
                if (oldNet != null && !string.IsNullOrEmpty(oldNet.GetState_Name()))
                {
                    touchedNets[oldNet.GetState_Name()] = oldNet;
                }

                if (netName.Length == 0)
                {
                    primitive.SetState_Net(null!);
                }
                else
                {
                    IPCB_Net newNet = live.FindOrCreateNet(netName, out bool createdNet);
                    if (createdNet) reverts.Push(() => live.Board.RemovePCBObject(newNet));
                    primitive.SetState_Net(newNet);
                    touchedNets[netName] = newNet;
                }

                reverts.Push(() => Modify(primitive, () => primitive.SetState_Net(oldNet!)));
            }
            else if (NettedKinds.Contains(entry.Kind) &&
                     primitive.GetState_Net() is IPCB_Net existingNet &&
                     !string.IsNullOrEmpty(existingNet.GetState_Name()) &&
                     set.EnumerateObject().Any(p => p.Name is not ("locked" or "union" or "designator" or "name" or "tenting_top" or "tenting_bottom" or "solder_mask_expansion" or "paste_mask_expansion")))
            {
                touchedNets[existingNet.GetState_Name()] = existingNet;
            }

            switch (primitive)
            {
                case IPCB_Track track:
                    if (set.TryGetProperty("start", out JsonElement stEl))
                    {
                        int ox = track.GetState_X1(), oy = track.GetState_Y1();
                        var (nx, ny) = Coordinates(stEl, "start", new List<string>());
                        track.SetState_X1(nx);
                        track.SetState_Y1(ny);
                        reverts.Push(() => Modify(track, () => { track.SetState_X1(ox); track.SetState_Y1(oy); }));
                    }

                    if (set.TryGetProperty("end", out JsonElement enEl))
                    {
                        int ox = track.GetState_X2(), oy = track.GetState_Y2();
                        var (nx, ny) = Coordinates(enEl, "end", new List<string>());
                        track.SetState_X2(nx);
                        track.SetState_Y2(ny);
                        reverts.Push(() => Modify(track, () => { track.SetState_X2(ox); track.SetState_Y2(oy); }));
                    }

                    if (ObjectEdits.Number(set, "line_width") is double lw)
                    {
                        int oldLw = track.GetState_Width();
                        track.SetState_Width(Lengths.ToCoord(lw, Writer.Unit));
                        reverts.Push(() => Modify(track, () => track.SetState_Width(oldLw)));
                    }

                    break;

                case IPCB_Arc arc:
                    if (set.TryGetProperty("center", out JsonElement cEl))
                    {
                        int ox = arc.GetState_CenterX(), oy = arc.GetState_CenterY();
                        var (nx, ny) = Coordinates(cEl, "center", new List<string>());
                        arc.SetState_CenterX(nx);
                        arc.SetState_CenterY(ny);
                        reverts.Push(() => Modify(arc, () => { arc.SetState_CenterX(ox); arc.SetState_CenterY(oy); }));
                    }

                    if (ObjectEdits.Number(set, "radius") is double rad)
                    {
                        int oldRad = arc.GetState_Radius();
                        arc.SetState_Radius(Lengths.ToCoord(rad, Writer.Unit));
                        reverts.Push(() => Modify(arc, () => arc.SetState_Radius(oldRad)));
                    }

                    if (ObjectEdits.Number(set, "start_angle") is double sa)
                    {
                        double oldSa = arc.GetState_StartAngle();
                        arc.SetState_StartAngle(sa);
                        reverts.Push(() => Modify(arc, () => arc.SetState_StartAngle(oldSa)));
                    }

                    if (ObjectEdits.Number(set, "end_angle") is double ea)
                    {
                        double oldEa = arc.GetState_EndAngle();
                        arc.SetState_EndAngle(ea);
                        reverts.Push(() => Modify(arc, () => arc.SetState_EndAngle(oldEa)));
                    }

                    if (ObjectEdits.Number(set, "line_width") is double alw)
                    {
                        int oldAlw = arc.GetState_LineWidth();
                        arc.SetState_LineWidth(Lengths.ToCoord(alw, Writer.Unit));
                        reverts.Push(() => Modify(arc, () => arc.SetState_LineWidth(oldAlw)));
                    }

                    break;

                case IPCB_Via via:
                    if (set.TryGetProperty("location", out JsonElement vlEl))
                    {
                        int ox = via.GetState_XLocation(), oy = via.GetState_YLocation();
                        var (nx, ny) = Coordinates(vlEl, "location", new List<string>());
                        via.SetState_XLocation(nx);
                        via.SetState_YLocation(ny);
                        reverts.Push(() => Modify(via, () => { via.SetState_XLocation(ox); via.SetState_YLocation(oy); }));
                    }

                    if (ObjectEdits.Number(set, "diameter") is double vDia)
                    {
                        int oldDia = via.GetState_Size();
                        via.SetState_Size(Lengths.ToCoord(vDia, Writer.Unit));
                        reverts.Push(() => Modify(via, () => via.SetState_Size(oldDia)));
                    }

                    if (ObjectEdits.Number(set, "hole") is double vHole)
                    {
                        int oldHole = via.GetState_HoleSize();
                        via.SetState_HoleSize(Lengths.ToCoord(vHole, Writer.Unit));
                        reverts.Push(() => Modify(via, () => via.SetState_HoleSize(oldHole)));
                    }

                    if (ObjectEdits.Text(set, "from_layer") is string fl)
                    {
                        TV7_Layer oldFl = via.GetState_HighLayer();
                        via.SetState_HighLayer(live.LayerFromToken(live.ResolveLayer(fl)!));
                        reverts.Push(() => Modify(via, () => via.SetState_HighLayer(oldFl)));
                    }

                    if (ObjectEdits.Text(set, "to_layer") is string tl)
                    {
                        TV7_Layer oldTl = via.GetState_LowLayer();
                        via.SetState_LowLayer(live.LayerFromToken(live.ResolveLayer(tl)!));
                        reverts.Push(() => Modify(via, () => via.SetState_LowLayer(oldTl)));
                    }

                    if (ObjectEdits.Flag(set, "tenting_top") is bool tt)
                    {
                        bool oldTt = via.GetState_IsTenting_Top();
                        via.SetState_IsTenting_Top(tt);
                        reverts.Push(() => Modify(via, () => via.SetState_IsTenting_Top(oldTt)));
                    }

                    if (ObjectEdits.Flag(set, "tenting_bottom") is bool tb)
                    {
                        bool oldTb = via.GetState_IsTenting_Bottom();
                        via.SetState_IsTenting_Bottom(tb);
                        reverts.Push(() => Modify(via, () => via.SetState_IsTenting_Bottom(oldTb)));
                    }

                    break;

                case IPCB_Pad pad:
                    if (set.TryGetProperty("location", out JsonElement plEl))
                    {
                        int ox = pad.GetState_XLocation(), oy = pad.GetState_YLocation();
                        var (nx, ny) = Coordinates(plEl, "location", new List<string>());
                        pad.SetState_XLocation(nx);
                        pad.SetState_YLocation(ny);
                        reverts.Push(() => Modify(pad, () => { pad.SetState_XLocation(ox); pad.SetState_YLocation(oy); }));
                    }

                    if (ObjectEdits.Text(set, "designator") is string pDes)
                    {
                        string oldDes = pad.GetState_Name() ?? string.Empty;
                        pad.SetState_Name(pDes);
                        reverts.Push(() => Modify(pad, () => pad.SetState_Name(oldDes)));
                    }

                    if (ObjectEdits.Number(set, "width") is double pw)
                    {
                        int ot = pad.GetState_TopXSize(), om = pad.GetState_MidXSize(), ob = pad.GetState_BotXSize();
                        int w = Lengths.ToCoord(pw, Writer.Unit);
                        pad.SetState_TopXSize(w);
                        pad.SetState_MidXSize(w);
                        pad.SetState_BotXSize(w);
                        reverts.Push(() => Modify(pad, () => { pad.SetState_TopXSize(ot); pad.SetState_MidXSize(om); pad.SetState_BotXSize(ob); }));
                    }

                    if (ObjectEdits.Number(set, "height") is double ph)
                    {
                        int ot = pad.GetState_TopYSize(), om = pad.GetState_MidYSize(), ob = pad.GetState_BotYSize();
                        int h = Lengths.ToCoord(ph, Writer.Unit);
                        pad.SetState_TopYSize(h);
                        pad.SetState_MidYSize(h);
                        pad.SetState_BotYSize(h);
                        reverts.Push(() => Modify(pad, () => { pad.SetState_TopYSize(ot); pad.SetState_MidYSize(om); pad.SetState_BotYSize(ob); }));
                    }

                    if (ObjectEdits.Number(set, "rotation") is double pr)
                    {
                        double oldPr = pad.GetState_Rotation();
                        pad.SetState_Rotation(pr);
                        reverts.Push(() => Modify(pad, () => pad.SetState_Rotation(oldPr)));
                    }

                    if (ObjectEdits.Text(set, "shape") is string ps && PcbLibObjects.TryParsePadShape(ps, out TShape shapeEnum))
                    {
                        TShape ot = pad.GetState_TopShape(), om = pad.GetState_MidShape(), ob = pad.GetState_BotShape();
                        pad.SetState_TopShape(shapeEnum);
                        pad.SetState_MidShape(shapeEnum);
                        pad.SetState_BotShape(shapeEnum);
                        reverts.Push(() => Modify(pad, () => { pad.SetState_TopShape(ot); pad.SetState_MidShape(om); pad.SetState_BotShape(ob); }));
                    }

                    if (ObjectEdits.Number(set, "hole") is double pHole)
                    {
                        int oldHole = pad.GetState_HoleSize();
                        pad.SetState_HoleSize(Lengths.ToCoord(pHole, Writer.Unit));
                        reverts.Push(() => Modify(pad, () => pad.SetState_HoleSize(oldHole)));
                    }

                    if (ObjectEdits.Flag(set, "plated") is bool pl)
                    {
                        bool oldPl = pad.GetState_Plated();
                        pad.SetState_Plated(pl);
                        reverts.Push(() => Modify(pad, () => pad.SetState_Plated(oldPl)));
                    }

                    if (ObjectEdits.Number(set, "corner_radius") is double pCr && pad is IPCB_Pad2 pad2)
                    {
                        TV7_Layer crLayer = PcbLibObjects.CornerRadiusLayer(live, pad);
                        bool oldUsePct = pad2.GetState_StackCRUsePercentOnLayer(crLayer);
                        byte oldPct = pad2.GetState_StackCRPctOnLayer(crLayer);
                        int oldCr = pad2.GetState_CornerRadiusOnLayer(crLayer);
                        int newCr = Lengths.ToCoord(pCr, Writer.Unit);
                        pad2.SetState_StackCRUsePercentOnLayer(crLayer, false);
                        pad2.SetState_StackCRSizeOnLayer(crLayer, newCr);
                        reverts.Push(() => Modify(pad, () =>
                        {
                            pad2.SetState_StackCRUsePercentOnLayer(crLayer, oldUsePct);
                            if (oldUsePct) pad2.SetState_StackCRPctOnLayer(crLayer, oldPct);
                            else pad2.SetState_StackCRSizeOnLayer(crLayer, oldCr);
                        }));
                    }

                    if (set.TryGetProperty("solder_mask_expansion", out _) || set.TryGetProperty("paste_mask_expansion", out _))
                    {
                        TV7_PadCache oldCache = pad.GetState_Cache();
                        TV7_PadCache newCache = oldCache;
                        if (ObjectEdits.Number(set, "solder_mask_expansion") is double smExp)
                        {
                            newCache.SolderMaskExpansion = Lengths.ToCoord(smExp, Writer.Unit);
                            newCache.SolderMaskExpansionValid = TCacheState.eCacheManual;
                        }

                        if (ObjectEdits.Number(set, "paste_mask_expansion") is double pmExp)
                        {
                            newCache.PasteMaskExpansion = Lengths.ToCoord(pmExp, Writer.Unit);
                            newCache.PasteMaskExpansionValid = TCacheState.eCacheManual;
                        }

                        pad.SetState_Cache(newCache);
                        reverts.Push(() => Modify(pad, () => pad.SetState_Cache(oldCache)));
                    }

                    if (ObjectEdits.Flag(set, "tenting_top") is bool ptt)
                    {
                        bool oldPtt = pad.GetState_IsTenting_Top();
                        pad.SetState_IsTenting_Top(ptt);
                        reverts.Push(() => Modify(pad, () => pad.SetState_IsTenting_Top(oldPtt)));
                    }

                    if (ObjectEdits.Flag(set, "tenting_bottom") is bool ptb)
                    {
                        bool oldPtb = pad.GetState_IsTenting_Bottom();
                        pad.SetState_IsTenting_Bottom(ptb);
                        reverts.Push(() => Modify(pad, () => pad.SetState_IsTenting_Bottom(oldPtb)));
                    }

                    if (ObjectEdits.Flag(set, "is_keepout") is bool pko)
                    {
                        bool oldKo = pad.GetState_IsKeepout();
                        pad.SetState_IsKeepout(pko);
                        reverts.Push(() => Modify(pad, () => pad.SetState_IsKeepout(oldKo)));
                    }

                    break;

                case IPCB_Text text:
                    if (set.TryGetProperty("location", out JsonElement tlEl))
                    {
                        int ox = text.GetState_XLocation(), oy = text.GetState_YLocation();
                        var (nx, ny) = Coordinates(tlEl, "location", new List<string>());
                        if (entry.Owner != null && text.IsDesignator())
                        {
                            IPCB_Component textOwner = entry.Owner;
                            TTextAutoposition oldAutoPos = textOwner.GetState_NameAutoPos();
                            Modify(textOwner, () => textOwner.SetState_NameAutoPos(TTextAutoposition.eAutoPos_Manual));
                            reverts.Push(() => Modify(textOwner, () => textOwner.SetState_NameAutoPos(oldAutoPos)));
                        }
                        else if (entry.Owner != null && text.IsComment())
                        {
                            IPCB_Component textOwner = entry.Owner;
                            TTextAutoposition oldAutoPos = textOwner.GetState_CommentAutoPos();
                            Modify(textOwner, () => textOwner.SetState_CommentAutoPos(TTextAutoposition.eAutoPos_Manual));
                            reverts.Push(() => Modify(textOwner, () => textOwner.SetState_CommentAutoPos(oldAutoPos)));
                        }

                        text.SetState_XLocation(nx);
                        text.SetState_YLocation(ny);
                        reverts.Push(() => Modify(text, () => { text.SetState_XLocation(ox); text.SetState_YLocation(oy); }));
                    }

                    if (ObjectEdits.Text(set, "text") is string tv)
                    {
                        string oldTv = text.GetState_Text() ?? string.Empty;
                        text.SetState_Text(tv);
                        reverts.Push(() => Modify(text, () => text.SetState_Text(oldTv)));
                        if (entry.Owner != null && text.IsDesignator())
                        {
                            IPCB_Component textOwner = entry.Owner;
                            string oldSrcDes = textOwner.GetState_SourceDesignator() ?? string.Empty;
                            Modify(textOwner, () => textOwner.SetState_SourceDesignator(tv));
                            reverts.Push(() => Modify(textOwner, () => textOwner.SetState_SourceDesignator(oldSrcDes)));
                        }
                    }

                    if (ObjectEdits.Number(set, "height") is double th)
                    {
                        int oldTh = text.GetState_Size();
                        text.SetState_Size(Lengths.ToCoord(th, Writer.Unit));
                        reverts.Push(() => Modify(text, () => text.SetState_Size(oldTh)));
                    }

                    if (ObjectEdits.Number(set, "rotation") is double tr)
                    {
                        double oldTr = text.GetState_Rotation();
                        text.SetState_Rotation(tr);
                        reverts.Push(() => Modify(text, () => text.SetState_Rotation(oldTr)));
                    }

                    if (ObjectEdits.Flag(set, "mirrored") is bool tm)
                    {
                        bool oldTm = text.GetState_Mirror();
                        text.SetState_Mirror(tm);
                        reverts.Push(() => Modify(text, () => text.SetState_Mirror(oldTm)));
                    }

                    if (ObjectEdits.Text(set, "font") is string fontMode)
                    {
                        bool oldTt = text.GetState_UseTTFonts();
                        bool newTt = fontMode == "truetype";
                        text.SetState_UseTTFonts(newTt);
                        reverts.Push(() => Modify(text, () => text.SetState_UseTTFonts(oldTt)));
                        if (newTt && !set.TryGetProperty("font_name", out _) && string.IsNullOrWhiteSpace(text.GetState_FontName()))
                        {
                            string oldFn = text.GetState_FontName() ?? string.Empty;
                            text.SetState_FontName("Arial");
                            reverts.Push(() => Modify(text, () => text.SetState_FontName(oldFn)));
                        }
                    }

                    if (ObjectEdits.Text(set, "font_name") is string fontName)
                    {
                        string oldFontName = text.GetState_FontName() ?? string.Empty;
                        text.SetState_FontName(fontName);
                        reverts.Push(() => Modify(text, () => text.SetState_FontName(oldFontName)));
                    }

                    if (ObjectEdits.Number(set, "stroke_width") is double sw)
                    {
                        int oldSw = text.GetState_Width();
                        text.SetState_Width(Lengths.ToCoord(sw, Writer.Unit));
                        reverts.Push(() => Modify(text, () => text.SetState_Width(oldSw)));
                    }

                    break;

                case IPCB_Fill fill:
                    if (set.TryGetProperty("corner1", out JsonElement c1El))
                    {
                        int ox = fill.GetState_X1Location(), oy = fill.GetState_Y1Location();
                        var (nx, ny) = Coordinates(c1El, "corner1", new List<string>());
                        fill.SetState_X1Location(nx);
                        fill.SetState_Y1Location(ny);
                        reverts.Push(() => Modify(fill, () => { fill.SetState_X1Location(ox); fill.SetState_Y1Location(oy); }));
                    }

                    if (set.TryGetProperty("corner2", out JsonElement c2El))
                    {
                        int ox = fill.GetState_X2Location(), oy = fill.GetState_Y2Location();
                        var (nx, ny) = Coordinates(c2El, "corner2", new List<string>());
                        fill.SetState_X2Location(nx);
                        fill.SetState_Y2Location(ny);
                        reverts.Push(() => Modify(fill, () => { fill.SetState_X2Location(ox); fill.SetState_Y2Location(oy); }));
                    }

                    if (ObjectEdits.Number(set, "rotation") is double fr)
                    {
                        double oldFr = fill.GetState_Rotation();
                        fill.SetState_Rotation(fr);
                        reverts.Push(() => Modify(fill, () => fill.SetState_Rotation(oldFr)));
                    }

                    break;

                case IPCB_ComponentBody body:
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
                        int newDz = ObjectEdits.Number(set, "standoff_height") is double shVal ? Lengths.ToCoord(shVal, Writer.Unit) : oldDz;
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
                        reverts.Push(() => Modify(body, () =>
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
                                IPCB_Contour restore = live.Server.PCBContourFactory();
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
                        }));
                    }

                    if (set.TryGetProperty("points", out _))
                    {
                        List<(long X, long Y)> oldPts = CurrentPoints(entry);
                        IPCB_Contour bodyContour = live.Server.PCBContourFactory();
                        foreach (var (bx, by) in ReadPoints(set, "points"))
                        {
                            bodyContour.AddPoint(bx, by);
                        }

                        body.SetOutlineContour(bodyContour);
                        extrudedNeedsRebuild = modelType == T3DModelType.e3DModelType_Extruded;
                        reverts.Push(() => Modify(body, () =>
                        {
                            IPCB_Contour restore = live.Server.PCBContourFactory();
                            foreach (var (ox, oy) in oldPts)
                            {
                                restore.AddPoint((int)ox, (int)oy);
                            }

                            body.SetOutlineContour(restore);
                            if (modelType == T3DModelType.e3DModelType_Extruded)
                            {
                                body.RecreateModel();
                            }
                        }));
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
                        int newDz = ObjectEdits.Number(set, "standoff_height") is double shVal ? Lengths.ToCoord(shVal, Writer.Unit) : oldDz;
                        bodyModel.SetState(newRx, newRy, newRz, newDz);
                        body.SetState_FromModel();
                        reverts.Push(() => Modify(body, () =>
                        {
                            bodyModel.SetState(oldRx, oldRy, oldRz, oldDz);
                            body.SetState_FromModel();
                            body.SetStandoffHeight(oldSh);
                        }));
                    }
                    else if (!appliedModelTransform && ObjectEdits.Number(set, "standoff_height") is double sh)
                    {
                        int oldSh = body.GetStandoffHeight();
                        body.SetStandoffHeight(Lengths.ToCoord(sh, Writer.Unit));
                        reverts.Push(() => Modify(body, () => body.SetStandoffHeight(oldSh)));
                    }

                    if (ObjectEdits.Number(set, "overall_height") is double oh)
                    {
                        int oldOh = body.GetOverallHeight();
                        body.SetOverallHeight(Lengths.ToCoord(oh, Writer.Unit));
                        reverts.Push(() => Modify(body, () => body.SetOverallHeight(oldOh)));
                    }

                    if (ObjectEdits.Text(set, "identifier") is string bid)
                    {
                        string oldBid = body.GetState_Identifier() ?? string.Empty;
                        body.SetState_Identifier(bid);
                        reverts.Push(() => Modify(body, () => body.SetState_Identifier(oldBid)));
                    }

                    if (ObjectEdits.Text(set, "color") is string bodyHex && AltiumNames.TryAltiumColorFromHex(bodyHex, out uint newBodyColor))
                    {
                        uint oldBodyColor = body.GetBodyColor3D();
                        bool oldOverride = body.GetOverrideColor();
                        body.SetBodyColor3D(newBodyColor);
                        if (modelType == T3DModelType.e3DModelType_Generic)
                        {
                            body.SetOverrideColor(true);
                        }
                        else if (modelType == T3DModelType.e3DModelType_Extruded)
                        {
                            extrudedNeedsRebuild = true;
                        }

                        reverts.Push(() => Modify(body, () =>
                        {
                            body.SetBodyColor3D(oldBodyColor);
                            if (modelType == T3DModelType.e3DModelType_Generic)
                            {
                                body.SetOverrideColor(oldOverride);
                            }
                            else if (modelType == T3DModelType.e3DModelType_Extruded)
                            {
                                body.RecreateModel();
                            }
                        }));
                    }

                    if (extrudedNeedsRebuild)
                    {
                        body.RecreateModel();
                    }

                    if (set.TryGetProperty("location", out JsonElement bodyLocEl))
                    {
                        (int curCx, int curCy) = PcbLibObjects.BodyCenter(body);
                        (int targetX, int targetY) = Coordinates(bodyLocEl, "location", new List<string>());
                        int dx = targetX - curCx;
                        int dy = targetY - curCy;
                        if (dx != 0 || dy != 0)
                        {
                            body.MoveByXY(dx, dy);
                            reverts.Push(() => Modify(body, () => body.MoveByXY(-dx, -dy)));
                        }
                    }

                    break;

                case IPCB_Region region:
                    if (set.TryGetProperty("points", out _))
                    {
                        List<(long X, long Y)> oldPts = CurrentPoints(entry);
                        IPCB_Contour contour = live.Server.PCBContourFactory();
                        foreach (var (rx, ry) in ReadPoints(set, "points"))
                        {
                            contour.AddPoint(rx, ry);
                        }

                        region.SetOutlineContour(contour);
                        reverts.Push(() => Modify(region, () =>
                        {
                            IPCB_Contour oldContour = live.Server.PCBContourFactory();
                            foreach (var (ox, oy) in oldPts)
                            {
                                oldContour.AddPoint((int)ox, (int)oy);
                            }

                            region.SetOutlineContour(oldContour);
                        }));
                    }

                    if (ObjectEdits.Text(set, "region_kind") is string rk && PcbLibObjects.TryParseRegionKind(rk, out TRegionKind rkEnum))
                    {
                        TRegionKind oldRk = region.GetState_Kind();
                        region.SetState_Kind(rkEnum);
                        reverts.Push(() => Modify(region, () => region.SetState_Kind(oldRk)));
                    }

                    if (ObjectEdits.Flag(set, "is_keepout") is bool ko)
                    {
                        bool oldKo = region.GetState_IsKeepout();
                        region.SetState_IsKeepout(ko);
                        reverts.Push(() => Modify(region, () => region.SetState_IsKeepout(oldKo)));
                    }

                    break;

                case IPCB_Polygon polygon:
                    if (ObjectEdits.Text(set, "name") is string pName)
                    {
                        string oldName = polygon.GetState_Name() ?? string.Empty;
                        polygon.SetState_Name(pName);
                        reverts.Push(() => Modify(polygon, () => polygon.SetState_Name(oldName)));
                    }

                    if (ObjectEdits.Flag(set, "remove_dead") is bool rd)
                    {
                        bool oldRd = polygon.GetState_RemoveDead();
                        polygon.SetState_RemoveDead(rd);
                        reverts.Push(() => Modify(polygon, () => polygon.SetState_RemoveDead(oldRd)));
                    }

                    if (set.TryGetProperty("points", out _))
                    {
                        List<(long X, long Y)> oldPts = BoardObjects.ReadPolyPoints(polygon);
                        ApplyPolygonPoints(polygon, ReadPoints(set, "points"));
                        reverts.Push(() => Modify(polygon, () => ApplyPolygonPoints(polygon, oldPts.Select(p => ((int)p.X, (int)p.Y)).ToList())));
                    }

                    break;
            }
        }
        finally
        {
            primitive.EndModify();
        }
    }

    private static void Modify(IPCB_Primitive primitive, Action apply)
    {
        primitive.BeginModify();
        try
        {
            apply();
        }
        finally
        {
            primitive.EndModify();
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
        var deleting = new HashSet<string>(ids, StringComparer.Ordinal);
        bool deletesFootprintChild = false;
        for (int i = 0; i < ids.Count; i++)
        {
            string where = "ids[" + i + "] (" + ids[i] + ")";
            if (!index.TryGetValue(ids[i], out Entry? entry))
            {
                problems.Add(where + ": the board has no object with this id.");
            }
            else if (entry.Kind != "union" && entry.Kind != "component" && !PrimitiveKinds.Contains(entry.Kind))
            {
                problems.Add(where + ": delete_objects cannot delete a " + entry.Kind + " on a board.");
            }
            else if (entry.Owner != null && !deleting.Contains(BoardObjects.IdOf(entry.Owner)) &&
                     entry.Primitive is IPCB_Text compText && (compText.IsDesignator() || compText.IsComment()))
            {
                problems.Add(where + ": a component's built-in " + (compText.IsDesignator() ? "designator" : "comment") + " text cannot be deleted; hide it with designator_visible/comment_visible on the component instead.");
            }
            else
            {
                if (entry.Primitive != null)
                {
                    Locked(entry, where, problems);
                }

                if (entry.Owner != null)
                {
                    if (!entry.Owner.GetState_Moveable())
                    {
                        problems.Add(where + ": parent component " + LiveBoard.Designator(entry.Owner) + " is locked; unlock it first.");
                    }

                    if (!deleting.Contains(BoardObjects.IdOf(entry.Owner)))
                    {
                        deletesFootprintChild = true;
                    }
                }

                targets.Add(entry);
            }
        }

        Refuse(problems);
        var result = new EditResult();
        if (deletesFootprintChild)
        {
            result.Notes.Add("Deleted footprint child primitive(s) directly from a placed board component; local board geometry now diverges from its source footprint library and may be restored by Update From PCB Libraries.");
        }

        result.Deleted.AddRange(ReadBack(ids));
        if (dryRun)
        {
            return result;
        }

        var touchedNets = new Dictionary<string, IPCB_Net>(StringComparer.OrdinalIgnoreCase);
        Grouped("delete_objects", reverts =>
        {
            // Delete standalone component-owned children before components; skip children whose parent component is also deleted.
            foreach (Entry target in targets.Where(target => target.Primitive != null).OrderBy(t => t.Owner != null ? 0 : 1))
            {
                if (target.Primitive is IPCB_Component delComp)
                {
                    CollectComponentNets(delComp, touchedNets);
                }
                else if (target.Primitive!.GetState_Net() is IPCB_Net net && !string.IsNullOrEmpty(net.GetState_Name()))
                {
                    touchedNets[net.GetState_Name()] = net;
                }

                if (target.Owner != null)
                {
                    if (deleting.Contains(BoardObjects.IdOf(target.Owner)))
                    {
                        continue;
                    }

                    IPCB_Component owner = target.Owner;
                    Modify(owner, () => owner.RemovePCBObject(target.Primitive!));
                    live.Board.RemovePCBObject(target.Primitive!);
                    owner.GraphicallyInvalidate();
                    reverts.Push(() =>
                    {
                        live.Board.AddPCBObject(target.Primitive!);
                        Modify(owner, () => owner.AddPCBObject(target.Primitive!));
                        owner.GraphicallyInvalidate();
                    });
                }
                else
                {
                    live.Board.RemovePCBObject(target.Primitive!);
                    reverts.Push(() => live.Board.AddPCBObject(target.Primitive!));
                }
            }

            foreach (Entry union in targets.Where(target => target.Kind == "union"))
            {
                var members = new List<IPCB_Primitive>();
                live.Walk(componentObjects: true, (primitive, _) =>
                {
                    if (primitive.GetState_UnionIndex() == union.UnionIndex && !deleting.Contains(BoardObjects.IdOf(primitive)))
                    {
                        members.Add(primitive);
                    }
                });
                foreach (IPCB_Primitive member in members)
                {
                    SetUnion(member, 0);
                    reverts.Push(() => SetUnion(member, union.UnionIndex));
                }

                live.Unions.RemoveUnion(union.UnionIndex);
                reverts.Push(() => live.Unions.CreateEmptyUnion(TSmartUnionObjectType.eUnknown, union.UnionIndex, union.UnionName));
            }

            Dictionary<string, Entry> after = Index();
            List<string> left = ids.Where(after.ContainsKey).ToList();
            if (left.Count > 0)
            {
                throw new OperationException(500, "readback_failed", "Altium still holds " + string.Join(", ", left) + " after deleting them.");
            }
        });

        RefreshNets(touchedNets.Values);
        Finish(layerTabs: false);
        return result;
    }

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    private IPCB_Library? FindOpenPcbLibrary(string libraryPath)
    {
        try
        {
            return live.Server.GetPCBLibraryByPath(libraryPath);
        }
        catch
        {
            return null;
        }
    }

    private (IPCB_LibComponent Footprint, bool OwnsTemp) ResolveFootprint(string libraryPath, string footprintName)
    {
        IPCB_Library? openLib = FindOpenPcbLibrary(libraryPath);
        if (openLib != null)
        {
            int count = openLib.ComponentCount();
            for (int i = 0; i < count; i++)
            {
                IPCB_LibComponent fp = openLib.GetComponent(i);
                if (fp != null && string.Equals(fp.GetState_Pattern(), footprintName, StringComparison.OrdinalIgnoreCase))
                {
                    return (fp, false);
                }
            }
        }

        IPCB_LibComponent loaded = live.Server.LoadCompFromLibrary(footprintName, libraryPath) ??
            throw OperationException.NotFound("footprint_not_found", "Footprint " + SchEdit.Quote(footprintName) + " was not found in " + libraryPath + ".");
        return (loaded, true);
    }

    private void RefreshNets(IEnumerable<IPCB_Net> nets)
    {
        bool any = false;
        foreach (IPCB_Net net in nets)
        {
            live.Board.AnalyzeNet(net);
            any = true;
        }

        if (any)
        {
            live.Board.ConnectivelyValidateNets();
        }
    }

    private static void ApplyPolygonPoints(IPCB_Polygon polygon, List<(int X, int Y)> points)
    {
        polygon.SetState_PointCount(points.Count);
        for (int i = 0; i < points.Count; i++)
        {
            var seg = new TPolySegment
            {
                Kind = TPolySegmentType.ePolySegmentLine,
                vx = points[i].X,
                vy = points[i].Y,
            };
            polygon.SetState_Segments(i, seg);
        }
    }

    private List<(int X, int Y)> ReadPoints(JsonElement obj, string field)
    {
        var list = new List<(int X, int Y)>();
        var dummy = new List<string>();
        foreach (JsonElement pt in obj.GetProperty(field).EnumerateArray())
        {
            list.Add(Coordinates(pt, field, dummy));
        }

        return list;
    }

    private void CheckPolygonPoints(JsonElement item, string field, string where, List<string> problems)
    {
        if (!item.TryGetProperty(field, out JsonElement ptsEl) || ptsEl.ValueKind != JsonValueKind.Array)
        {
            return;
        }

        var pts = ptsEl.EnumerateArray().Select((pt, i) => Coordinates(pt, where + "." + field + "[" + i + "]", problems)).Select(p => ((long)p.X, (long)p.Y)).ToList();
        if (!PcbHelpers.HasNonZeroArea(pts))
        {
            problems.Add(where + ": " + field + " needs at least three points enclosing a non-zero area.");
        }
    }

    private void CheckLayerField(JsonElement item, string field, string where, bool allowMultiLayer, HashSet<string> enabledTokens, List<string> problems)
    {
        string? layerName = ObjectEdits.Text(item, field);
        if (layerName == null)
        {
            return;
        }

        string? token = live.ResolveLayer(layerName);
        if (token == null)
        {
            problems.Add(where + ": the board has no layer " + SchEdit.Quote(layerName) + "; use a layer id or name from query_objects (kinds: [\"layer\"]).");
            return;
        }

        if (token == "MULTILAYER" && !allowMultiLayer)
        {
            problems.Add(where + ": objects of this kind cannot be drawn on Multi Layer.");
        }
        else if (!live.InStack(token))
        {
            problems.Add(where + ": the board's layer stack has no " + token + ".");
        }
        else
        {
            enabledTokens.Add(token);
        }
    }

    private void CheckTextFields(JsonElement item, string where, List<string> problems)
    {
        string value = ObjectEdits.Text(item, "text") ?? string.Empty;
        if (value.Length == 0 || value.Any(char.IsControl))
        {
            problems.Add(where + ": text must be one line with no control characters; draw one text per line.");
        }

        if (item.TryGetProperty("location", out _)) Position(item, "location", where, problems);
        if (item.TryGetProperty("height", out _)) Length(item, "height", where, problems);
        bool trueType = ObjectEdits.Text(item, "font") == "truetype";
        if (trueType && item.TryGetProperty("stroke_width", out _))
        {
            problems.Add(where + ": stroke_width is for stroke text; TrueType text takes font_name.");
        }

        if (!trueType && item.TryGetProperty("font_name", out _))
        {
            problems.Add(where + ": font_name is for TrueType text (font: truetype).");
        }

        if (item.TryGetProperty("stroke_width", out _)) Length(item, "stroke_width", where, problems);
    }

    private static void CheckUnionRef(JsonElement item, string where, Dictionary<string, Entry> index, Dictionary<string, string> refKinds, List<string> problems)
    {
        string union = ObjectEdits.Text(item, "union") ?? string.Empty;
        if (union.Length == 0)
        {
            return;
        }

        if (union.StartsWith("@", StringComparison.Ordinal))
        {
            string r = union.Substring(1);
            if (!refKinds.TryGetValue(r, out string? rk) || rk != "union")
            {
                problems.Add(where + ": union " + SchEdit.Quote(union) + " is neither a union of the board nor the ref of a union created in this call.");
            }
        }
        else if (!(index.TryGetValue(union, out Entry? target) && target.Kind == "union"))
        {
            problems.Add(where + ": union " + SchEdit.Quote(union) + " is neither a union of the board nor the ref of a union created in this call.");
        }
    }

    private static int UnionIndex(string union, Dictionary<string, Entry> index, Dictionary<string, int> created) =>
        union.Length == 0 ? 0
        : union.StartsWith("@", StringComparison.Ordinal) ? created[union.Substring(1)]
        : index[union].UnionIndex;

    private static void UnionNameProblems(string where, string name, List<string> problems)
    {
        if (name.Trim().Length == 0 || name != name.Trim() || name.Any(char.IsControl))
        {
            problems.Add(where + ": a union's name must be one line of text, with no leading or trailing spaces.");
        }
    }

    private (int X, int Y) CurrentPoint(Entry entry, string field) => entry.Primitive switch
    {
        IPCB_Component c => (c.GetState_XLocation(), c.GetState_YLocation()),
        IPCB_Track t => field == "start" ? (t.GetState_X1(), t.GetState_Y1()) : (t.GetState_X2(), t.GetState_Y2()),
        IPCB_Arc a => (a.GetState_CenterX(), a.GetState_CenterY()),
        IPCB_Via v => (v.GetState_XLocation(), v.GetState_YLocation()),
        IPCB_Pad p => (p.GetState_XLocation(), p.GetState_YLocation()),
        IPCB_Text tx => (tx.GetState_XLocation(), tx.GetState_YLocation()),
        IPCB_Fill f => field == "corner1" ? (f.GetState_X1Location(), f.GetState_Y1Location()) : (f.GetState_X2Location(), f.GetState_Y2Location()),
        IPCB_ComponentBody b => PcbLibObjects.BodyCenter(b),
        _ => (0, 0),
    };

    private static bool? CurrentBool(Entry entry, string field)
    {
        if (field == "enabled" && entry.MechanicalLayer != null) return entry.MechanicalLayer.GetState_MechLayerEnabled();
        if (field == "locked" && entry.Primitive != null) return !entry.Primitive.GetState_Moveable();
        return entry.Primitive switch
        {
            IPCB_Component c when field == "primitives_locked" => c.GetState_PrimitiveLock(),
            IPCB_Component c when field == "designator_visible" => c.GetState_NameOn(),
            IPCB_Component c when field == "comment_visible" => c.GetState_CommentOn(),
            IPCB_Text tx when field == "mirrored" => tx.GetState_Mirror(),
            IPCB_Pad p when field == "plated" => p.GetState_Plated(),
            IPCB_Pad p when field == "tenting_top" => p.GetState_IsTenting_Top(),
            IPCB_Pad p when field == "tenting_bottom" => p.GetState_IsTenting_Bottom(),
            IPCB_Pad p when field == "is_keepout" => p.GetState_IsKeepout(),
            IPCB_Region r when field == "is_keepout" => r.GetState_IsKeepout(),
            IPCB_Polygon poly when field == "remove_dead" => poly.GetState_RemoveDead(),
            IPCB_Via v when field == "tenting_top" => v.GetState_IsTenting_Top(),
            IPCB_Via v when field == "tenting_bottom" => v.GetState_IsTenting_Bottom(),
            _ => null,
        };
    }

    private static double CurrentNumber(Entry entry, string field)
    {
        if (field == "dielectric_constant" && entry.CopperLayer != null)
        {
            return entry.CopperLayer.Dielectric()?.GetState_DielectricConstant() ?? 0;
        }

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
            IPCB_Component c => c.GetState_Rotation(),
            IPCB_Arc a => field == "start_angle" ? a.GetState_StartAngle() : a.GetState_EndAngle(),
            IPCB_Pad p => p.GetState_Rotation(),
            IPCB_Text tx => tx.GetState_Rotation(),
            IPCB_Fill f => f.GetState_Rotation(),
            _ => 0,
        };
    }

    private int CurrentCoordLength(Entry entry, string field)
    {
        if (field == "copper_thickness" && entry.CopperLayer != null) return entry.CopperLayer.GetState_CopperThickness();
        if (field == "dielectric_height" && entry.CopperLayer != null) return entry.CopperLayer.Dielectric()?.GetState_DielectricHeight() ?? 0;
        return entry.Primitive switch
        {
            IPCB_Track t => t.GetState_Width(),
            IPCB_Arc a => field == "radius" ? a.GetState_Radius() : a.GetState_LineWidth(),
            IPCB_Via v => field == "diameter" ? v.GetState_Size() : v.GetState_HoleSize(),
            IPCB_Pad p => field switch
            {
                "width" => p.GetState_TopXSize(),
                "height" => p.GetState_TopYSize(),
                "hole" => (long)p.GetState_V7Layer().ID == live.MultiLayerId ? p.GetState_HoleSize() : 0,
                "corner_radius" => p is IPCB_Pad2 p2 ? p2.GetState_CornerRadiusOnLayer(PcbLibObjects.CornerRadiusLayer(live, p)) : 0,
                "solder_mask_expansion" => p.GetState_SolderMaskExpansion(),
                "paste_mask_expansion" => p.GetState_PasteMaskExpansion(),
                _ => 0,
            },
            IPCB_Text tx => field == "stroke_width" ? (tx.GetState_UseTTFonts() ? 0 : tx.GetState_Width()) : tx.GetState_Size(),
            IPCB_ComponentBody b => field == "standoff_height" ? b.GetStandoffHeight() : b.GetOverallHeight(),
            _ => 0,
        };
    }

    private string CurrentString(Entry entry, string field)
    {
        if (entry.Kind == "union" && field == "name") return entry.UnionName;
        if (entry.Kind == "layer")
        {
            if (field == "name") return entry.MechanicalLayer?.GetState_LayerName() ?? entry.CopperLayer?.GetState_LayerName() ?? string.Empty;
            if (field == "mechanical_pair") return entry.MechanicalLayer != null ? AltiumSdkCompat.GetMechanicalPairToken(live, live.LayerFromToken(entry.Id)) : string.Empty;
            if (field == "dielectric_material") return entry.CopperLayer?.Dielectric()?.GetState_DielectricMaterial() ?? string.Empty;
        }

        if (entry.Primitive == null) return string.Empty;
        if (field == "union") return entry.Primitive.GetState_UnionIndex() is int u && u > 0 ? "union:" + u : string.Empty;
        if (field == "layer") return live.LayerToken(entry.Primitive.GetState_V7Layer());
        if (field == "net") return entry.Primitive.GetState_Net()?.GetState_Name() ?? string.Empty;

        return entry.Primitive switch
        {
            IPCB_Component c => field switch
            {
                "side" => (long)c.GetState_V7Layer().ID == live.BottomLayerId ? "bottom" : "top",
                "designator" => LiveBoard.Designator(c),
                "comment" => c.GetState_Comment()?.GetState_ConvertedString() ?? string.Empty,
                "description" => c.GetState_SourceDescription() ?? string.Empty,
                "footprint" => c.GetState_Pattern() ?? string.Empty,
                "source_unique_id" => c.GetState_SourceUniqueId() ?? string.Empty,
                "source_hierarchical_path" => c.GetState_SourceHierarchicalPath() ?? string.Empty,
                "source_component_library" => c.GetState_SourceComponentLibrary() ?? string.Empty,
                "source_lib_reference" => c.GetState_SourceLibReference() ?? string.Empty,
                "source_footprint_library" => c.GetState_SourceFootprintLibrary() ?? string.Empty,
                _ => string.Empty,
            },
            IPCB_Via v => field == "from_layer" ? live.LayerToken(v.GetState_HighLayer()) : live.LayerToken(v.GetState_LowLayer()),
            IPCB_Pad p => field == "designator" ? p.GetState_Name() ?? string.Empty : AltiumNames.CanonicalPadShape(p.GetState_TopShape().ToString()),
            IPCB_Text tx => field switch
            {
                "font" => tx.GetState_UseTTFonts() ? "truetype" : "stroke",
                "font_name" => tx.GetState_UseTTFonts() ? tx.GetState_FontName() ?? string.Empty : string.Empty,
                _ => tx.GetState_Text() ?? string.Empty,
            },
            IPCB_ComponentBody b => field switch
            {
                "color" => AltiumNames.ColorHexFromAltium(b.GetBodyColor3D()),
                "step_file" => PcbLibObjects.BodyStepName(b),
                _ => b.GetState_Identifier() ?? string.Empty,
            },
            IPCB_Region r => AltiumNames.CanonicalRegionKind(r.GetState_Kind().ToString()),
            IPCB_Polygon poly => poly.GetState_Name() ?? string.Empty,
            _ => string.Empty,
        };
    }

    private static void SetUnion(IPCB_Primitive primitive, int unionIndex) =>
        Modify(primitive, () => primitive.SetState_UnionIndex(unionIndex));

    internal static bool TryReadStringMap(JsonElement element, string where, List<string> problems, out Dictionary<string, string> map)
    {
        map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (element.ValueKind != JsonValueKind.Object)
        {
            problems.Add(where + " must be a JSON object mapping parameter names to string values.");
            return false;
        }

        bool ok = true;
        foreach (JsonProperty prop in element.EnumerateObject())
        {
            if (prop.Value.ValueKind != JsonValueKind.String)
            {
                problems.Add(where + "." + prop.Name + " must be a string.");
                ok = false;
                continue;
            }

            map[prop.Name] = prop.Value.GetString() ?? string.Empty;
        }

        return ok;
    }

    internal static bool TryReadStringList(JsonElement element, string where, List<string> problems, out List<string> list)
    {
        list = new List<string>();
        if (element.ValueKind != JsonValueKind.Array)
        {
            problems.Add(where + " must be a JSON array of parameter names.");
            return false;
        }

        bool ok = true;
        int i = 0;
        foreach (JsonElement item in element.EnumerateArray())
        {
            if (item.ValueKind != JsonValueKind.String)
            {
                problems.Add(where + "[" + i + "] must be a string.");
                ok = false;
            }
            else
            {
                list.Add(item.GetString() ?? string.Empty);
            }

            i++;
        }

        return ok;
    }

    private Dictionary<string, Entry> Index()
    {
        var index = new Dictionary<string, Entry>(StringComparer.Ordinal);
        live.Walk(componentObjects: true, (primitive, owner) =>
        {
            if (BoardObjects.Kind(primitive) is string kind)
            {
                string id = BoardObjects.IdOf(primitive);
                index[id] = new Entry(id, kind, primitive, owner, primitive.GetState_UnionIndex(), string.Empty, null, null);
            }
        });

        var warnings = new ReadWarnings();
        foreach (KeyValuePair<int, string> union in live.UnionNames(warnings))
        {
            string id = "union:" + union.Key;
            index[id] = new Entry(id, "union", null, null, union.Key, union.Value, null, null);
        }

        if (live.Board.GetState_BoardOutline() != null)
        {
            index["board_outline"] = new Entry("board_outline", "board_outline", null, null, 0, string.Empty, null, null);
        }

        IPCB_LayerStack_V7 stack = live.Board.GetState_LayerStack_V7();
        for (IPCB_LayerObject_V7? layer = stack.FirstLayer(); layer != null; layer = stack.NextLayer(layer))
        {
            string tok = live.LayerToken(layer.V7_LayerID());
            index[tok] = new Entry(tok, "layer", null, null, 0, string.Empty, layer, null);
        }

        for (int number = 1; number <= LayerTokens.MechanicalLayerCount; number++)
        {
            if (stack.GetState_LayerObject_V7(live.Utils.MechanicalLayer((uint)number)) is IPCB_MechanicalLayer mech)
            {
                string tok = "MECHANICAL" + number;
                index[tok] = new Entry(tok, "layer", null, null, 0, string.Empty, null, mech);
            }
        }

        return index;
    }

    private List<FoundObject> ReadBack(List<string> ids)
    {
        var wanted = new HashSet<string>(ids, StringComparer.Ordinal);
        var found = new Dictionary<string, FoundObject>(StringComparer.Ordinal);
        BoardObjects.Visit(live, Writer, new ReadWarnings(), item =>
        {
            if (wanted.Contains(item.Row.Id))
            {
                found[item.Row.Id] = item;
            }
        });
        return ids.Where(found.ContainsKey).Select(id => found[id]).ToList();
    }

    private static void Locked(Entry entry, string where, List<string> problems)
    {
        if (!entry.Primitive!.GetState_Moveable())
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

    private void Grouped(string tool, Action<Stack<Action>> edit)
    {
        var reverts = new Stack<Action>();
        live.Grouped(() =>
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

    private void Finish(bool layerTabs)
    {
        if (layerTabs)
        {
            live.Board.ViewManager_UpdateLayerTabs();
        }

        live.Board.ViewManager_FullUpdate();
        client.GetDocumentByPath(Path)?.SetModified(true);
    }

    private static IPCB_Primitive Make(IPCB_ServerInterface pcb, TObjectId id) =>
        pcb.PCBObjectFactory(id, TDimensionKind.eNoDimension, TObjectCreationMode.eCreate_Default) ??
        throw new OperationException(500, "create_failed", "Altium did not create a " + id + ".");

    private (int X, int Y) Position(JsonElement item, string name, string where, List<string> problems) =>
        Coordinates(item.GetProperty(name), where + "." + name, problems);

    private static void CollectComponentNets(IPCB_Component component, Dictionary<string, IPCB_Net> touchedNets)
    {
        IPCB_GroupIterator iter = component.GroupIterator_Create();
        try
        {
            for (IPCB_Primitive? child = iter.FirstPCBObject(); child != null; child = iter.NextPCBObject())
            {
                if (child.GetState_Net() is IPCB_Net net && !string.IsNullOrEmpty(net.GetState_Name()))
                {
                    touchedNets[net.GetState_Name()] = net;
                }
            }
        }
        finally
        {
            component.GroupIterator_Destroy(ref iter);
        }
    }

    private (int X, int Y) Coordinates(JsonElement point, string where, List<string> problems)
    {
        if (point.ValueKind != JsonValueKind.Object ||
            !point.TryGetProperty("x", out JsonElement xEl) || xEl.ValueKind != JsonValueKind.Number ||
            !point.TryGetProperty("y", out JsonElement yEl) || yEl.ValueKind != JsonValueKind.Number)
        {
            problems.Add(where + " must be a point {x, y} with numeric x and y.");
            return (0, 0);
        }

        double xVal = xEl.GetDouble(), yVal = yEl.GetDouble();
        if (!double.IsFinite(xVal) || !double.IsFinite(yVal))
        {
            problems.Add(where + " must have finite x and y coordinates.");
            return (0, 0);
        }

        try
        {
            return (
                checked((int)(Lengths.ToCoord(xVal, Writer.Unit) + Writer.OriginX)),
                checked((int)(Lengths.ToCoord(yVal, Writer.Unit) + Writer.OriginY)));
        }
        catch (OverflowException)
        {
            problems.Add(where + " is beyond Altium's board coordinates.");
            return (0, 0);
        }
    }

    private int Length(JsonElement item, string name, string where, List<string> problems)
    {
        try
        {
            int coord = Lengths.ToCoord(item.GetProperty(name).GetDouble(), Writer.Unit);
            if (coord <= 0)
            {
                problems.Add(where + "." + name + " must be positive (Altium's grid is 0.0001 mil).");
            }

            return coord;
        }
        catch (OverflowException exception)
        {
            problems.Add(where + "." + name + ": " + exception.Message);
            return 0;
        }
    }

    private static double Angle(JsonElement item, string name, string where, List<string> problems)
    {
        double degrees = item.GetProperty(name).GetDouble();
        if (!double.IsFinite(degrees) || degrees < 0 || degrees > 360)
        {
            problems.Add(where + "." + name + " must be 0 to 360 degrees.");
        }

        return degrees;
    }
}
