#nullable enable

using System;
using System.Collections.Generic;
using System.Text.Json;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using Basic;
using RT_ClientServerInterface;
using RT_PCB;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// A live board and its layers, for the object tools: layer tokens, unions, Undo
/// grouping and the walk over its objects. Call only on the UI thread.
/// </summary>
internal sealed class LiveBoard
{
    /// <summary>Altium numbers mechanical layers 1 to 1024.</summary>
    internal const int MechanicalLayerCount = 1024;

    private readonly Dictionary<long, int> mechanicalNumbers = new Dictionary<long, int>();

    private LiveBoard(IPCB_ServerInterface server, IPCB_Board board, string path)
    {
        Server = server;
        Board = board;
        Path = path;
        Utils = server.LayerUtils();
        for (int number = 1; number <= MechanicalLayerCount; number++)
        {
            mechanicalNumbers[(long)Utils.MechanicalLayer((uint)number).ID] = number;
        }

        BottomLayerId = (long)Utils.FromString("Bottom Layer").ID;
        MultiLayerId = (long)Utils.FromString("Multi Layer").ID;
    }

    internal IPCB_ServerInterface Server { get; }

    internal IPCB_Board Board { get; }

    /// <summary>The board's full path, as its project names it.</summary>
    internal string Path { get; }

    internal IPCB_LayerUtils Utils { get; }

    internal long BottomLayerId { get; }

    internal long MultiLayerId { get; }

    /// <summary>
    /// The live board for a .PcbDoc of an open project. When it is not in memory
    /// Altium opens it without showing it, which also starts its PCB server: the
    /// server and its board interfaces exist only once a board has been opened.
    /// </summary>
    internal static LiveBoard Require(IClient client, string documentPath)
    {
        (string path, string kind) = LiveDesign.FindDocument(client, documentPath) ?? throw OperationException.NotFound(
            "document_not_found",
            "No open project or open editor has the document " + documentPath + ". Call list_project_documents for exact paths.");
        if (!string.Equals(kind, "PCB", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(documentPath + " is a " + kind + " document, not a board.");
        }

        if ((client.GetDocumentByPath(path) ?? client.OpenDocument("PCB", path)) == null)
        {
            throw new OperationException(500, "document_not_open", "Altium did not open " + path + ".");
        }

        IPCB_ServerInterface server = PCB.GlobalVars.PCBServer ??
            throw new OperationException(503, "altium_not_ready", "Altium's PCB server is not available.");
        IPCB_Board board = server.GetPCBBoardByPath(path) ??
            throw OperationException.NotFound("document_not_open", "Altium opened " + path + ", but its PCB server has no board for it.");
        return new LiveBoard(server, board, path);
    }

    /// <summary>The live footprint library (.PcbLib) for a project or open free document, together with its backing board context.</summary>
    internal static (IPCB_Library Library, LiveBoard Backing) RequirePcbLib(IClient client, string documentPath)
    {
        (string path, string kind) = LiveDesign.FindDocument(client, documentPath) ?? throw OperationException.NotFound(
            "document_not_found",
            "No open project or open editor has the document " + documentPath + ". Open it or add it to a project first.");
        if (!string.Equals(kind, "PCBLIB", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(documentPath + " is a " + kind + " document, not a footprint library (.PcbLib).");
        }

        if ((client.GetDocumentByPath(path) ?? client.OpenDocument("PCBLIB", path)) == null)
        {
            throw new OperationException(500, "document_not_open", "Altium did not open " + path + ".");
        }

        IPCB_ServerInterface server = PCB.GlobalVars.PCBServer ??
            throw new OperationException(503, "altium_not_ready", "Altium's PCB server is not available.");
        IPCB_Library library = server.GetPCBLibraryByPath(path) ??
            throw OperationException.NotFound("document_not_open", "Altium opened " + path + ", but its PCB server has no library for it.");
        IPCB_Board backingBoard = library.GetState_Board() ??
            throw new OperationException(500, "board_unavailable", "Altium did not expose a backing board for " + path + ".");
        return (library, new LiveBoard(server, backingBoard, path));
    }

    /// <summary>The mechanical layer number of a layer id, or 0 when it is not a mechanical layer.</summary>
    internal int MechanicalNumber(TV7_Layer layer) => mechanicalNumbers.TryGetValue((long)layer.ID, out int number) ? number : 0;

    /// <summary>A layer's token, as the object tools name layers: MECHANICALn, or Altium's name as a token (TOP, MID3, TOPOVERLAY).</summary>
    internal string LayerToken(TV7_Layer layer)
    {
        int number = MechanicalNumber(layer);
        if (number > 0)
        {
            return "MECHANICAL" + number;
        }

        string name = Utils.AsString(layer) ?? string.Empty;
        return LayerTokens.Parse(name) ?? LayerTokens.Normalize(name);
    }

    /// <summary>Altium's layer for a token.</summary>
    internal TV7_Layer LayerFromToken(string token)
    {
        int number = LayerTokens.MechanicalNumber(token);
        return number > 0 ? Utils.MechanicalLayer((uint)number) : Utils.FromString(LayerTokens.AltiumName(token) ?? token);
    }

    /// <summary>
    /// The token of the layer a caller names: a token or Altium's standard name in
    /// any spelling, or the layer's own name on this board (GND2, [13] Assembly
    /// Top). Null when nothing matches.
    /// </summary>
    internal string? ResolveLayer(string name)
    {
        string? token = LayerTokens.Parse(name);
        if (token != null)
        {
            return token;
        }

        string wanted = LayerTokens.Normalize(name);
        if (wanted.Length == 0)
        {
            return null;
        }

        IPCB_LayerStack_V7 stack = Board.GetState_LayerStack_V7();
        for (IPCB_LayerObject_V7? layer = stack.FirstLayer(); layer != null; layer = stack.NextLayer(layer))
        {
            if (LayerTokens.Normalize(layer.GetState_LayerName() ?? string.Empty) == wanted)
            {
                return LayerToken(layer.V7_LayerID());
            }
        }

        for (int number = 1; number <= MechanicalLayerCount; number++)
        {
            if (stack.GetState_LayerObject_V7(Utils.MechanicalLayer((uint)number)) is IPCB_MechanicalLayer mechanical &&
                LayerTokens.Normalize(mechanical.GetState_LayerName() ?? string.Empty) == wanted)
            {
                return "MECHANICAL" + number;
            }
        }

        return null;
    }

    /// <summary>
    /// False for a mid or plane layer the board's stack does not have, which a token
    /// can name on any board. Top, bottom, mechanical and the other layers exist on every board.
    /// </summary>
    internal bool InStack(string token)
    {
        if (!token.StartsWith("MID", StringComparison.Ordinal) && !token.StartsWith("PLANE", StringComparison.Ordinal))
        {
            return true;
        }

        IPCB_LayerStack_V7 stack = Board.GetState_LayerStack_V7();
        for (IPCB_LayerObject_V7? layer = stack.FirstLayer(); layer != null; layer = stack.NextLayer(layer))
        {
            if (LayerToken(layer.V7_LayerID()) == token)
            {
                return true;
            }
        }

        return false;
    }

    // Board process messages sent with IPCB_Board.DispatchMessage. Altium declares no constants for them.
    private const ushort ProcessStart = 7;
    private const ushort ProcessEnd = 8;
    private const ushort YieldToRobots = 10;

    /// <summary>
    /// Runs an edit as one step of Altium's Undo, with the board's process
    /// messages (the SDK's ComponentMoveUndoGroup pattern). Unlike the PCB
    /// server's PreProcess and PostProcess, they group the edit whichever
    /// document is current (docs/pcb-drawing.md, "Undo").
    /// </summary>
    internal void Grouped(Action edit)
    {
        Board.DispatchMessage(IntPtr.Zero, IntPtr.Zero, ProcessStart, IntPtr.Zero);
        try
        {
            edit();
        }
        finally
        {
            try
            {
                Board.DispatchMessage(IntPtr.Zero, IntPtr.Zero, ProcessEnd, IntPtr.Zero);
                Board.DispatchMessage(IntPtr.Zero, IntPtr.Zero, YieldToRobots, IntPtr.Zero);
            }
            catch (System.Runtime.InteropServices.COMException ex)
            {
                ModuleLog.Info("LiveBoard.Grouped ProcessEnd notice: " + ex.Message);
            }
        }
    }

    /// <summary>The board's union manager; Altium's board object implements it, and no call returns one.</summary>
    internal IPCB_BoardUnionManager2 Unions =>
        Board as IPCB_BoardUnionManager2 ??
        throw new OperationException(500, "union_manager_unavailable", "The board does not expose Altium's union manager.");

    /// <summary>A new empty named union at an index Altium allocates.</summary>
    internal int NewUnion(string name)
    {
        IPCB_BoardUnionManager2 unions = Unions;
        int index = unions.FindUnusedUnionIndex();
        unions.CreateEmptyUnion(TSmartUnionObjectType.eUnknown, index, name);
        return index;
    }

    /// <summary>The board's union names by index; empty, with a warning, when Altium does not expose its union manager.</summary>
    internal Dictionary<int, string> UnionNames(ReadWarnings warnings)
    {
        var names = new Dictionary<int, string>();
        if (!AltiumSdkCompat.TryEnumerateBoardUnions(Board, out List<IPCB_Union> unions, warnings))
        {
            warnings.Add("Altium did not expose the board's union manager, so union names are empty.");
            return names;
        }

        foreach (IPCB_Union union in unions)
        {
            names[union.GetState_UnionIndex()] = union.GetState_Name() ?? string.Empty;
        }

        return names;
    }

    /// <summary>
    /// Visits the board's objects: each free object, and each component followed
    /// by its own objects when <paramref name="componentObjects"/> is set. Objects
    /// that belong to polygon pours, dimensions and coordinates are left out.
    /// </summary>
    internal void Walk(bool componentObjects, Action<IPCB_Primitive, IPCB_Component?> visit)
    {
        IPCB_BoardIterator iterator = Board.BoardIterator_Create() ??
            throw new OperationException(500, "iterator_failed", "Altium did not create a board iterator.");
        try
        {
            iterator.SetState_FilterAll();
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive primitive = iterator.FirstPCBObject(); primitive != null; primitive = iterator.NextPCBObject())
            {
                // A component's own objects are reached through it below.
                if (primitive.GetState_InComponent() || primitive.GetState_InPolygon() ||
                    primitive.GetState_InDimension() || primitive.GetState_InCoordinate())
                {
                    continue;
                }

                visit(primitive, null);
                if (componentObjects && primitive is IPCB_Component component)
                {
                    WalkComponent(component, visit);
                }
            }
        }
        finally
        {
            Board.BoardIterator_Destroy(ref iterator);
        }
    }

    private static void WalkComponent(IPCB_Component component, Action<IPCB_Primitive, IPCB_Component?> visit)
    {
        IPCB_GroupIterator iterator = component.GroupIterator_Create();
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
                visit(child, component);
            }
        }
        finally
        {
            component.GroupIterator_Destroy(ref iterator);
        }
    }

    /// <summary>A component's designator, from its designator text or, failing that, its schematic source.</summary>
    internal static string Designator(IPCB_Component component)
    {
        string text = component.GetState_Name()?.GetState_Text() ?? string.Empty;
        return text.Length > 0 ? text : component.GetState_SourceDesignator() ?? string.Empty;
    }

    /// <summary>Finds an existing PCB net by name (case-insensitive).</summary>
    internal IPCB_Net? FindNet(string name)
    {
        if (string.IsNullOrWhiteSpace(name))
        {
            return null;
        }

        IPCB_BoardIterator iterator = Board.BoardIterator_Create();
        if (iterator == null)
        {
            return null;
        }

        try
        {
            iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eNetObject));
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive primitive = iterator.FirstPCBObject(); primitive != null; primitive = iterator.NextPCBObject())
            {
                if (primitive is IPCB_Net net && string.Equals(net.GetState_Name(), name, StringComparison.OrdinalIgnoreCase))
                {
                    return net;
                }
            }
        }
        finally
        {
            Board.BoardIterator_Destroy(ref iterator);
        }

        return null;
    }

    /// <summary>Finds an existing PCB net by name or creates and registers a new one on the board.</summary>
    internal IPCB_Net FindOrCreateNet(string name, out bool created)
    {
        IPCB_Net? existing = FindNet(name);
        if (existing != null)
        {
            created = false;
            return existing;
        }

        IPCB_Net net = (IPCB_Net)(Server.PCBObjectFactory(TObjectId.eNetObject, TDimensionKind.eNoDimension, TObjectCreationMode.eCreate_Default) ??
            throw new OperationException(500, "create_failed", "Altium did not create a PCB net."));
        net.SetState_Name(name);
        Board.AddPCBObject(net);
        created = true;
        return net;
    }

    /// <summary>All polygon pours on the board.</summary>
    internal List<IPCB_Polygon> Polygons()
    {
        var result = new List<IPCB_Polygon>();
        IPCB_BoardIterator iterator = Board.BoardIterator_Create();
        if (iterator == null)
        {
            return result;
        }

        try
        {
            iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.ePolyObject));
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive primitive = iterator.FirstPCBObject(); primitive != null; primitive = iterator.NextPCBObject())
            {
                if (primitive is IPCB_Polygon polygon && primitive is not IPCB_BoardOutline)
                {
                    result.Add(polygon);
                }
            }
        }
        finally
        {
            Board.BoardIterator_Destroy(ref iterator);
        }

        return result;
    }
}
