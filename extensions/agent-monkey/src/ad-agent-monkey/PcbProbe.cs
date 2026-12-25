#nullable enable

using System;
using System.Collections.Generic;
using System.Text.Json;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using Basic;
using RT_PCB;

namespace AgentMonkey.Altium;

/// <summary>
/// host_test_pcb_probe: measures how drawing on a live board behaves (adding
/// tagged primitives, finding and removing them, Undo and save) before the PCB
/// edit tools are built on it. Host-test sessions only, on disposable copies.
/// </summary>
internal static class PcbProbe
{
    // Board process messages sent with IPCB_Board.DispatchMessage. Altium declares no constants for them.
    private const ushort ProcessStart = 7;
    private const ushort ProcessEnd = 8;
    private const ushort YieldToRobots = 10;

    /// <summary>PCB coordinates are ten-thousandths of a mil.</summary>
    private const int CoordsPerMil = 10000;

    internal static void Write(JsonElement input, Utf8JsonWriter writer, IClient client)
    {
        string requested = input.GetProperty("document_path").GetString()!;
        string action = input.GetProperty("action").GetString()!;
        string layerName = Text(input, "layer");
        int tag = input.TryGetProperty("tag", out JsonElement tagValue) ? tagValue.GetInt32() : 0;
        string grouping = input.TryGetProperty("grouping", out JsonElement groupingValue) ? groupingValue.GetString()! : "process";
        bool focus = !input.TryGetProperty("focus", out JsonElement focusValue) || focusValue.GetBoolean();
        string netName = Text(input, "net");
        string unionName = Text(input, "union_name");

        string path = LiveDesign.FindProjectDocument(requested)?.DM_FullPath() ?? throw OperationException.NotFound(
            "document_not_found", "No open project has the document " + requested + ".");
        IServerDocument server = client.GetDocumentByPath(path) ?? client.OpenDocument("PCB", path) ??
            throw new OperationException(500, "document_not_open", "Altium did not open " + path + ".");
        IPCB_ServerInterface pcb = PCB.GlobalVars.PCBServer ??
            throw new OperationException(503, "altium_not_ready", "Altium's PCB server is not available.");
        IPCB_Board board = pcb.GetPCBBoardByPath(path) ??
            throw new OperationException(500, "document_not_open", "The PCB server has no board " + path + ".");

        var notes = new List<string>();
        var objects = new List<IPCB_Primitive>();
        var layers = new List<LayerRow>();
        if (focus)
        {
            client.ShowDocument(server);
        }

        string currentBefore = CurrentDocument(client);
        bool modifiedBefore = server.GetModified();
        int countBefore = Count(board, null);
        bool byUnion = unionName.Length > 0;
        if (byUnion && action is "find" or "remove" or "undo" or "move")
        {
            tag = UnionIndex(board, unionName);
            notes.Add("union " + unionName + " has index " + tag);
        }

        switch (action)
        {
            case "layers":
                layers.AddRange(Layers(pcb, board));
                break;
            case "draw":
            case "net_copper":
                if (!byUnion)
                {
                    RequireTag(tag);
                }

                Grouped(pcb, board, grouping, () =>
                {
                    if (byUnion)
                    {
                        tag = NewUnion(board, unionName, notes);
                    }

                    TV7_Layer layer = Layer(pcb, layerName);
                    objects.AddRange(action == "draw" ? Draw(pcb, board, layer, tag, notes) : NetCopper(pcb, board, layer, tag, netName, notes));
                });
                if (byUnion)
                {
                    int? memberCount = AltiumSdkCompat.TryGetUnionMemberCount(board, tag);
                    notes.Add(memberCount.HasValue
                        ? "the union manager counts " + memberCount.Value + " members in union " + tag
                        : "the union manager does not expose GetAllObjectsInUnion on this Altium build (union " + tag + ")");
                }

                break;
            case "find":
                objects.AddRange(Tagged(board, tag));
                break;
            case "remove":
                if (!byUnion)
                {
                    RequireTag(tag);
                }

                List<IPCB_Primitive> found = Tagged(board, tag);
                notes.Add("removing " + found.Count + " objects tagged " + tag);
                Grouped(pcb, board, grouping, () =>
                {
                    foreach (IPCB_Primitive primitive in found)
                    {
                        board.RemovePCBObject(primitive);
                    }

                    if (byUnion && tag > 0)
                    {
                        Unions(board).RemoveUnion(tag);
                    }
                });
                break;
            case "undo":
                // PCB:Undo acts on the document in the active editor tab.
                client.ShowDocument(server);
                DXP.Utils.RunCommand("PCB:Undo", string.Empty);
                break;
            case "enable_layer":
                IPCB_MechanicalLayer mechanical = board.GetState_LayerStack_V7().GetState_LayerObject_V7(Layer(pcb, layerName)) as IPCB_MechanicalLayer ??
                    throw OperationException.BadInput(layerName + " is not a mechanical layer of the board.");
                notes.Add(layerName + " enabled before: " + mechanical.GetState_MechLayerEnabled());
                Grouped(pcb, board, grouping, () => mechanical.SetState_MechLayerEnabled(true));
                board.ViewManager_UpdateLayerTabs();
                break;
            case "all":
                objects.AddRange(Everything(board));
                break;
            case "move":
                RequireTag(tag);
                List<IPCB_Primitive> moving = Tagged(board, tag);
                notes.Add("moving " + moving.Count + " objects tagged " + tag + " 1 mil right");
                Grouped(pcb, board, grouping, () =>
                {
                    foreach (IPCB_Primitive primitive in moving)
                    {
                        primitive.BeginModify();
                        primitive.MoveByXY(Mils(1), 0);
                        primitive.EndModify();
                    }
                });
                objects.AddRange(Tagged(board, tag));
                break;
            case "save":
                if (!server.DoSafeFileSave("Binary"))
                {
                    throw new OperationException(500, "save_failed", "Altium did not save " + path + ".");
                }

                break;
            default:
                throw OperationException.BadInput("Unknown probe action " + action + ".");
        }

        board.ViewManager_FullUpdate();
        if (action is "draw" or "net_copper" or "remove" or "undo" or "enable_layer" or "move")
        {
            server.SetModified(true);
        }

        if (action is "draw" or "undo" or "enable_layer" && layerName.Length > 0 && MechanicalRow(board, Layer(pcb, layerName)) is LayerRow row)
        {
            layers.Add(row);
        }

        if (byUnion && action == "undo")
        {
            // Undoing a removal brings the union back, so look for it again.
            tag = UnionIndex(board, unionName);
        }

        if (action is "remove" or "undo")
        {
            objects.AddRange(Tagged(board, tag));
        }

        int unionAfter = byUnion ? UnionIndex(board, unionName) : 0;

        ModuleLog.Info("host-test pcb probe " + action + " on " + path + " (grouping " + grouping + ", focus " + focus + ")");
        writer.WriteStartObject();
        writer.WriteString("type", "agent_monkey.pcb_probe");
        writer.WriteString("version", "a0");
        writer.WriteString("action", action);
        writer.WriteString("board_path", path);
        writer.WriteString("current_before", currentBefore);
        writer.WriteString("current_after", CurrentDocument(client));
        writer.WriteBoolean("modified_before", modifiedBefore);
        writer.WriteBoolean("modified_after", server.GetModified());
        writer.WriteNumber("object_count_before", countBefore);
        writer.WriteNumber("object_count_after", Count(board, null));
        writer.WriteStartArray("objects");
        foreach (IPCB_Primitive primitive in objects)
        {
            WriteObject(writer, primitive);
        }

        writer.WriteEndArray();
        writer.WriteStartArray("layers");
        foreach (LayerRow layer in layers)
        {
            writer.WriteStartObject();
            writer.WriteString("name", layer.Name);
            writer.WriteNumber("v7_id", layer.V7Id);
            writer.WriteBoolean("mechanical", layer.Mechanical);
            writer.WriteBoolean("enabled", layer.Enabled);
            writer.WriteBoolean("displayed", layer.Displayed);
            writer.WriteString("kind", layer.Kind);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        writer.WriteNumber("union_index", unionAfter);
        writer.WriteStartArray("notes");
        foreach (string note in notes)
        {
            writer.WriteStringValue(note);
        }

        writer.WriteEndArray();
        writer.WriteEndObject();
    }

    private sealed record LayerRow(string Name, long V7Id, bool Mechanical, bool Enabled, bool Displayed, string Kind);

    /// <summary>Runs <paramref name="work"/> inside the requested Undo grouping.</summary>
    private static void Grouped(IPCB_ServerInterface pcb, IPCB_Board board, string grouping, Action work)
    {
        switch (grouping)
        {
            case "process":
                pcb.PreProcess();
                try
                {
                    work();
                }
                finally
                {
                    pcb.PostProcess();
                }

                break;
            case "messages":
                board.DispatchMessage(IntPtr.Zero, IntPtr.Zero, ProcessStart, IntPtr.Zero);
                try
                {
                    work();
                }
                finally
                {
                    board.DispatchMessage(IntPtr.Zero, IntPtr.Zero, ProcessEnd, IntPtr.Zero);
                    board.DispatchMessage(IntPtr.Zero, IntPtr.Zero, YieldToRobots, IntPtr.Zero);
                }

                break;
            case "none":
                work();
                break;
            default:
                throw OperationException.BadInput("Unknown grouping " + grouping + ".");
        }
    }

    /// <summary>One of each drawing primitive, right of and above the board origin.</summary>
    private static List<IPCB_Primitive> Draw(IPCB_ServerInterface pcb, IPCB_Board board, TV7_Layer layer, int tag, List<string> notes)
    {
        int x = board.GetState_XOrigin();
        int y = board.GetState_YOrigin();
        var added = new List<IPCB_Primitive>();

        var track = (IPCB_Track)Create(pcb, TObjectId.eTrackObject);
        track.SetState_X1(x + Mils(100));
        track.SetState_Y1(y + Mils(100));
        track.SetState_X2(x + Mils(600));
        track.SetState_Y2(y + Mils(100));
        track.SetState_Width(Mils(10));
        Add(board, track, layer, tag, added);

        var arc = (IPCB_Arc)Create(pcb, TObjectId.eArcObject);
        arc.SetState_CenterX(x + Mils(800));
        arc.SetState_CenterY(y + Mils(200));
        arc.SetState_Radius(Mils(100));
        arc.SetState_StartAngle(0);
        arc.SetState_EndAngle(270);
        arc.SetState_LineWidth(Mils(8));
        Add(board, arc, layer, tag, added);

        var stroke = (IPCB_Text)Create(pcb, TObjectId.eTextObject);
        stroke.SetState_XLocation(x + Mils(100));
        stroke.SetState_YLocation(y + Mils(300));
        stroke.SetState_Size(Mils(50));
        stroke.SetState_Width(Mils(6));
        stroke.SetState_UseTTFonts(false);
        stroke.SetState_Text("AM STROKE");
        Add(board, stroke, layer, tag, added);

        var trueType = (IPCB_Text)Create(pcb, TObjectId.eTextObject);
        trueType.SetState_XLocation(x + Mils(100));
        trueType.SetState_YLocation(y + Mils(400));
        trueType.SetState_Size(Mils(50));
        trueType.SetState_UseTTFonts(true);
        trueType.SetState_FontName("Arial");
        trueType.SetState_Text("AM TRUETYPE");
        Add(board, trueType, layer, tag, added);

        var fill = (IPCB_Fill)Create(pcb, TObjectId.eFillObject);
        fill.SetState_X1Location(x + Mils(700));
        fill.SetState_Y1Location(y + Mils(350));
        fill.SetState_X2Location(x + Mils(900));
        fill.SetState_Y2Location(y + Mils(450));
        Add(board, fill, layer, tag, added);

        var region = (IPCB_Region)Create(pcb, TObjectId.eRegionObject);
        IPCB_Contour contour = pcb.PCBContourFactory();
        contour.AddPoint(x + Mils(1000), y + Mils(100));
        contour.AddPoint(x + Mils(1200), y + Mils(100));
        contour.AddPoint(x + Mils(1100), y + Mils(300));
        region.SetOutlineContour(contour);
        Add(board, region, layer, tag, added);

        notes.Add("added " + added.Count + " objects on V7 layer " + layer.ID + " (" + pcb.LayerUtils().AsString(layer) + ") tagged " + tag);
        return added;
    }

    /// <summary>A track and a via on a copper layer and a net, as routing would add them.</summary>
    private static List<IPCB_Primitive> NetCopper(IPCB_ServerInterface pcb, IPCB_Board board, TV7_Layer layer, int tag, string netName, List<string> notes)
    {
        IPCB_Net net = FindNet(board, netName) ?? throw OperationException.NotFound("net_not_found", "The board has no net " + netName + ".");
        int x = board.GetState_XOrigin();
        int y = board.GetState_YOrigin();
        var added = new List<IPCB_Primitive>();

        var track = (IPCB_Track)Create(pcb, TObjectId.eTrackObject);
        track.SetState_X1(x + Mils(100));
        track.SetState_Y1(y + Mils(700));
        track.SetState_X2(x + Mils(500));
        track.SetState_Y2(y + Mils(700));
        track.SetState_Width(Mils(8));
        Add(board, track, layer, tag, added);

        var via = (IPCB_Via)Create(pcb, TObjectId.eViaObject);
        via.SetState_XLocation(x + Mils(500));
        via.SetState_YLocation(y + Mils(700));
        via.SetState_Size(Mils(24));
        via.SetState_HoleSize(Mils(12));
        IPCB_LayerStack_V7 stack = board.GetState_LayerStack_V7();
        via.SetState_LowLayer(stack.LastLayer().V7_LayerID());
        via.SetState_HighLayer(stack.FirstLayer().V7_LayerID());
        via.SetState_UnionIndex(tag);
        board.AddPCBObject(via);
        added.Add(via);

        foreach (IPCB_Primitive primitive in added)
        {
            // As the SDK's PadNetReassign sample moves a pad onto a net.
            // The group warehouse calls take pads only, so tracks and vias get SetState_Net inside the modify bracket.
            primitive.BeginModify();
            primitive.SetState_Net(net);
            primitive.EndModify();
            notes.Add(Kind(primitive) + " net after assignment: " + (primitive.GetState_Net()?.GetState_Name() ?? "(none)"));
        }

        return added;
    }

    private static IPCB_Primitive Create(IPCB_ServerInterface pcb, TObjectId id) =>
        pcb.PCBObjectFactory(id, TDimensionKind.eNoDimension, TObjectCreationMode.eCreate_Default) ??
        throw new OperationException(500, "create_failed", "PCBObjectFactory did not create a " + id + ".");

    private static void Add(IPCB_Board board, IPCB_Primitive primitive, TV7_Layer layer, int tag, List<IPCB_Primitive> added)
    {
        primitive.SetState_V7Layer(layer);
        primitive.SetState_UnionIndex(tag);
        board.AddPCBObject(primitive);
        added.Add(primitive);
    }

    /// <summary>The board's union manager; Altium's board object implements it, and no call returns one.</summary>
    private static IPCB_BoardUnionManager2 Unions(IPCB_Board board) =>
        board as IPCB_BoardUnionManager2 ??
        throw new OperationException(500, "union_manager_unavailable", "The board does not expose Altium's union manager.");

    /// <summary>A new empty user union at an index Altium allocates.</summary>
    private static int NewUnion(IPCB_Board board, string name, List<string> notes)
    {
        IPCB_BoardUnionManager2 unions = Unions(board);
        int index = unions.FindUnusedUnionIndex();
        unions.CreateEmptyUnion(TSmartUnionObjectType.eUnknown, index, name);
        notes.Add("created union " + name + " at index " + index + "; the board now has " + unions.GetState_UnionCount() + " unions");
        return index;
    }

    /// <summary>The index of the union of this name, or 0.</summary>
    private static int UnionIndex(IPCB_Board board, string name)
    {
        if (!AltiumSdkCompat.TryEnumerateBoardUnions(board, out List<IPCB_Union> unions))
        {
            throw new OperationException(500, "union_manager_unavailable", "The board does not expose Altium's union manager.");
        }

        foreach (IPCB_Union union in unions)
        {
            if (string.Equals(union.GetState_Name(), name, StringComparison.Ordinal))
            {
                return union.GetState_UnionIndex();
            }
        }

        return 0;
    }

    private static List<IPCB_Primitive> Tagged(IPCB_Board board, int tag)
    {
        var found = new List<IPCB_Primitive>();
        if (tag > 0)
        {
            Count(board, primitive =>
            {
                if (primitive.GetState_UnionIndex() == tag)
                {
                    found.Add(primitive);
                }
            });
        }

        return found;
    }

    /// <summary>Counts every object on the board, and shows each to <paramref name="visit"/>.</summary>
    private static int Count(IPCB_Board board, Action<IPCB_Primitive>? visit)
    {
        IPCB_BoardIterator iterator = board.BoardIterator_Create() ??
            throw new OperationException(500, "iterator_failed", "Altium did not create a board iterator.");
        int count = 0;
        try
        {
            iterator.SetState_FilterAll();
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive primitive = iterator.FirstPCBObject(); primitive != null; primitive = iterator.NextPCBObject())
            {
                count++;
                visit?.Invoke(primitive);
            }
        }
        finally
        {
            board.BoardIterator_Destroy(ref iterator);
        }

        return count;
    }

    /// <summary>Every object on the board: each object the board iterator returns outside components, each component followed by its own objects.</summary>
    private static List<IPCB_Primitive> Everything(IPCB_Board board)
    {
        var all = new List<IPCB_Primitive>();
        Count(board, primitive =>
        {
            if (primitive.GetState_InComponent())
            {
                return;
            }

            all.Add(primitive);
            if (primitive is IPCB_Component component)
            {
                IPCB_GroupIterator iterator = component.GroupIterator_Create();
                try
                {
                    iterator.SetState_FilterAll();
                    iterator.AddFilter_AllLayers();
                    for (IPCB_Primitive child = iterator.FirstPCBObject(); child != null; child = iterator.NextPCBObject())
                    {
                        all.Add(child);
                    }
                }
                finally
                {
                    component.GroupIterator_Destroy(ref iterator);
                }
            }
        });
        return all;
    }

    private static IPCB_Net? FindNet(IPCB_Board board, string name)
    {
        IPCB_Net? net = null;
        IPCB_BoardIterator iterator = board.BoardIterator_Create();
        try
        {
            iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eNetObject));
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive primitive = iterator.FirstPCBObject(); primitive != null; primitive = iterator.NextPCBObject())
            {
                if (primitive is IPCB_Net candidate && string.Equals(candidate.GetState_Name(), name, StringComparison.OrdinalIgnoreCase))
                {
                    net = candidate;
                    break;
                }
            }
        }
        finally
        {
            board.BoardIterator_Destroy(ref iterator);
        }

        return net;
    }

    private static IEnumerable<LayerRow> Layers(IPCB_ServerInterface pcb, IPCB_Board board)
    {
        IPCB_LayerUtils utils = pcb.LayerUtils();
        IPCB_LayerStack_V7 stack = board.GetState_LayerStack_V7();
        for (IPCB_LayerObject_V7? layer = stack.FirstLayer(); layer != null; layer = stack.NextLayer(layer))
        {
            TV7_Layer id = layer.V7_LayerID();
            yield return new LayerRow(layer.GetState_LayerName(), id.ID, false, true, board.GetState_LayerIsDisplayed(id), string.Empty);
        }

        // Mechanical layers 1 to 32 by their runtime V7 ids, disabled ones included.
        for (int number = 1; number <= 32; number++)
        {
            if (MechanicalRow(board, utils.MechanicalLayer((uint)number)) is LayerRow row)
            {
                yield return row;
            }
        }
    }

    private static LayerRow? MechanicalRow(IPCB_Board board, TV7_Layer id) =>
        board.GetState_LayerStack_V7().GetState_LayerObject_V7(id) is IPCB_MechanicalLayer mechanical
            ? new LayerRow(mechanical.GetState_LayerName(), id.ID, true, mechanical.GetState_MechLayerEnabled(),
                board.GetState_LayerIsDisplayed(id), mechanical.GetState_Kind().ToString())
            : null;

    /// <summary>A layer by name: MechanicalN through Altium's runtime V7 ids, anything else through LayerUtils.FromString.</summary>
    private static TV7_Layer Layer(IPCB_ServerInterface pcb, string name)
    {
        IPCB_LayerUtils utils = pcb.LayerUtils();
        if (name.StartsWith("Mechanical", StringComparison.OrdinalIgnoreCase) &&
            int.TryParse(name.Substring("Mechanical".Length), out int number) && number >= 1 && number <= 1024)
        {
            return utils.MechanicalLayer((uint)number);
        }

        TV7_Layer layer = utils.FromString(name);
        if (layer.ID == 0)
        {
            throw OperationException.BadInput("Unknown layer " + name + "; use MechanicalN or an Altium layer name such as Top Layer.");
        }

        return layer;
    }

    private static void RequireTag(int tag)
    {
        if (tag <= 0)
        {
            throw OperationException.BadInput("The probe needs a positive tag.");
        }
    }

    private static void WriteObject(Utf8JsonWriter writer, IPCB_Primitive primitive)
    {
        var bounds = primitive.BoundingRectangle();
        writer.WriteStartObject();
        writer.WriteString("kind", Kind(primitive));
        writer.WriteString("unique_id", primitive.GetState_UniqueId() ?? string.Empty);
        string handle;
        try
        {
            handle = primitive.GetState_Handle() ?? string.Empty;
        }
        catch (Exception exception)
        {
            handle = "error: " + exception.Message;
        }

        writer.WriteString("handle", handle);
        string guid;
        try
        {
            // As Altium's comparison reads it (Altium.Comparison.Helpers.PcbHandles.GetGuidStr).
            guid = (primitive as IPCB_Primitive2)?.GetGUID().ToString("B").ToUpperInvariant() ?? string.Empty;
        }
        catch (Exception exception)
        {
            guid = "error: " + exception.Message;
        }

        writer.WriteString("guid", guid);
        writer.WriteNumber("union_index", primitive.GetState_UnionIndex());
        writer.WriteString("layer", primitive.GetState_V7Layer().ID.ToString());
        writer.WriteString("net", primitive.GetState_Net()?.GetState_Name() ?? string.Empty);
        writer.WriteNumber("x1", bounds.Left);
        writer.WriteNumber("y1", bounds.Bottom);
        writer.WriteNumber("x2", bounds.Right);
        writer.WriteNumber("y2", bounds.Top);
        writer.WriteEndObject();
    }

    private static string Kind(IPCB_Primitive primitive) => primitive.GetState_ObjectIDString() ?? string.Empty;

    private static string CurrentDocument(IClient client) =>
        client.GetCurrentView()?.GetOwnerDocument()?.GetFileName() ?? string.Empty;

    private static int Mils(int mils) => checked(mils * CoordsPerMil);

    private static string Text(JsonElement input, string name) =>
        input.TryGetProperty(name, out JsonElement value) && value.ValueKind == JsonValueKind.String ? value.GetString()! : string.Empty;
}
