#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_Workspace;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>An object a reader found: what the filter looks at, and how to write the object's own fields.</summary>
internal sealed record FoundObject(ObjectRow Row, Action<ObjectWriter> Write);

/// <summary>Writes object fields in the call's units, positions from the document's origin.</summary>
internal sealed class ObjectWriter
{
    private readonly long originX;
    private readonly long originY;

    internal ObjectWriter(Utf8JsonWriter json, LengthUnit unit, long originX, long originY)
    {
        Json = json;
        Unit = unit;
        this.originX = originX;
        this.originY = originY;
    }

    internal Utf8JsonWriter Json { get; }

    internal LengthUnit Unit { get; }

    /// <summary>Where positions are measured from, in Altium's coordinates: a board's user origin, or 0, 0 on a sheet.</summary>
    internal long OriginX => originX;

    internal long OriginY => originY;

    /// <summary>A length, such as a width or a radius.</summary>
    internal void Length(string name, long coord) => Json.WriteNumber(name, Lengths.FromCoord(coord, Unit));

    /// <summary>A position in Altium's coordinates, written from the document's origin.</summary>
    internal void Point(string name, long x, long y)
    {
        Json.WriteStartObject(name);
        PointFields(x, y);
        Json.WriteEndObject();
    }

    internal void Points(string name, IEnumerable<(long X, long Y)> points)
    {
        Json.WriteStartArray(name);
        WritePoints(points);
        Json.WriteEndArray();
    }

    internal void PointLists(string name, IEnumerable<IEnumerable<(long X, long Y)>> lists)
    {
        Json.WriteStartArray(name);
        foreach (IEnumerable<(long X, long Y)> points in lists)
        {
            Json.WriteStartArray();
            WritePoints(points);
            Json.WriteEndArray();
        }

        Json.WriteEndArray();
    }

    /// <summary>A rectangle already measured from the document's origin.</summary>
    internal void Rect(string name, CoordBox box)
    {
        Json.WriteStartObject(name);
        Length("left", box.Left);
        Length("bottom", box.Bottom);
        Length("right", box.Right);
        Length("top", box.Top);
        Json.WriteEndObject();
    }

    /// <summary>A rectangle in Altium's coordinates, measured from the document's origin.</summary>
    internal CoordBox Relative(long x1, long y1, long x2, long y2) => CoordBox.Of(x1 - originX, y1 - originY, x2 - originX, y2 - originY);

    private void WritePoints(IEnumerable<(long X, long Y)> points)
    {
        foreach ((long x, long y) in points)
        {
            Json.WriteStartObject();
            PointFields(x, y);
            Json.WriteEndObject();
        }
    }

    private void PointFields(long x, long y)
    {
        Length("x", x - originX);
        Length("y", y - originY);
    }
}

/// <summary>query_objects: the objects of one sheet or board, filtered and paged. Runs on Altium's UI thread.</summary>
internal static class ObjectsQuery
{
    private const int DefaultPageSize = 200;

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client) =>
        operations["query_objects"] = (input, writer) => Query(client, input, writer);

    private static void Query(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        LengthUnit unit = Lengths.Parse(input.TryGetProperty("units", out JsonElement units) ? units.GetString() : null);
        int offset = input.TryGetProperty("offset", out JsonElement offsetValue) ? offsetValue.GetInt32() : 0;
        int limit = input.TryGetProperty("limit", out JsonElement limitValue) ? limitValue.GetInt32() : DefaultPageSize;
        (string resolvedPath, string documentKind) = LiveDesign.FindDocument(client, path) ?? throw OperationException.NotFound(
            "document_not_found", "No open project or open editor has the document " + path + ". Call list_project_documents for exact paths.");
        var warnings = new ReadWarnings();

        Action<Action<FoundObject>> visit;
        Func<string, string?> resolveLayer = LayerTokens.Parse;
        ObjectWriter writer;
        CoordBox extent;
        long? snapGrid;
        string kind;
        if (string.Equals(documentKind, "SCH", StringComparison.OrdinalIgnoreCase))
        {
            ISch_Document sheet = LiveDesign.RequireSchematic(resolvedPath, load: true);
            writer = new ObjectWriter(json, unit, 0, 0);
            (int width, int height) = LiveDesign.SheetSize(sheet);
            extent = new CoordBox(0, 0, width, height);
            snapGrid = warnings.Try<long?>(() => sheet.GetState_SnapGridSize(), null, "sheet snap grid");
            visit = found => SheetObjects.Visit(sheet, writer, warnings, found);
            kind = "sheet";
            path = resolvedPath;
        }
        else if (string.Equals(documentKind, "SCHLIB", StringComparison.OrdinalIgnoreCase))
        {
            (ISch_Lib lib, string libPath) = LiveDesign.RequireSchLib(client, resolvedPath, load: true);
            writer = new ObjectWriter(json, unit, 0, 0);
            extent = SchLibObjects.Extent(lib, writer, warnings);
            snapGrid = warnings.Try<long?>(() => lib.GetState_SnapGridSize(), null, "schlib snap grid");
            visit = found => SchLibObjects.Visit(lib, writer, warnings, found);
            kind = "schlib";
            path = libPath;
        }
        else if (string.Equals(documentKind, "PCBLIB", StringComparison.OrdinalIgnoreCase))
        {
            (RT_PCB.IPCB_Library pcbLib, LiveBoard backing) = LiveBoard.RequirePcbLib(client, resolvedPath);
            writer = new ObjectWriter(json, unit, 0, 0);
            extent = PcbLibObjects.Extent(pcbLib, writer, warnings);
            snapGrid = warnings.Try<long?>(() => (long)Math.Round(backing.Board.GetState_SnapGridSize()), null, "pcblib snap grid");
            visit = found => PcbLibObjects.Visit(pcbLib, backing, writer, warnings, found);
            resolveLayer = backing.ResolveLayer;
            kind = "pcblib";
            path = backing.Path;
        }
        else if (string.Equals(documentKind, "PCB", StringComparison.OrdinalIgnoreCase))
        {
            LiveBoard live = LiveBoard.Require(client, resolvedPath);
            writer = new ObjectWriter(json, unit, live.Board.GetState_XOrigin(), live.Board.GetState_YOrigin());
            extent = BoardObjects.Extent(live, writer, warnings);
            snapGrid = warnings.Try<long?>(() => (long)Math.Round(live.Board.GetState_SnapGridSize()), null, "board snap grid");
            visit = found => BoardObjects.Visit(live, writer, warnings, found);
            resolveLayer = live.ResolveLayer;
            kind = "board";
            path = live.Path;
        }
        else if (MultiBoardObjects.IsMbsKind(documentKind, resolvedPath))
        {
            (IServerDocument mbsServerDoc, ISch_Document? mbsSchDoc) = MultiBoardObjects.RequireMbs(client, resolvedPath);
            writer = new ObjectWriter(json, unit, 0, 0);
            if (mbsSchDoc != null)
            {
                (int width, int height) = LiveDesign.SheetSize(mbsSchDoc);
                extent = new CoordBox(0, 0, width, height);
                snapGrid = warnings.Try<long?>(() => mbsSchDoc.GetState_SnapGridSize(), null, "mbs snap grid");
            }
            else
            {
                extent = default;
                snapGrid = null;
            }

            visit = found => MultiBoardObjects.VisitMbs(mbsServerDoc, mbsSchDoc, writer, warnings, found);
            kind = "mbs";
            path = resolvedPath;
        }
        else if (MultiBoardObjects.IsMbaKind(documentKind, resolvedPath))
        {
            RT_MBA2.SDK.IMBA2_SDK_Document mba = MultiBoardObjects.RequireMba(client, resolvedPath);
            writer = new ObjectWriter(json, LengthUnit.Mm, 0, 0);
            extent = default;
            snapGrid = null;
            visit = found => MultiBoardObjects.VisitMba(mba, writer, warnings, found);
            kind = "mba";
            path = resolvedPath;
        }
        else
        {
            throw OperationException.BadInput(path + " is a " + documentKind + " document; query_objects reads sheets (.SchDoc), schematic libraries (.SchLib), footprint libraries (.PcbLib), boards (.PcbDoc), multi-board schematics (.MbsDoc), and multi-board assemblies (.MbaDoc).");
        }

        ObjectFilter filter = Filter(input, unit, resolveLayer);
        int total = 0;
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.objects");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        WriteDocument(writer, path, kind, extent, snapGrid);
        json.WriteStartArray("objects");
        visit(found =>
        {
            if (!filter.Matches(found.Row))
            {
                return;
            }

            if (total >= offset && total < (long)offset + limit)
            {
                Write(writer, found, warnings);
            }

            total++;
        });
        json.WriteEndArray();
        json.WriteNumber("total", total);
        json.WriteNumber("offset", offset);
        json.WriteBoolean("has_more", (long)offset + limit < total);
        json.WriteStartArray("warnings");
        foreach (string warning in warnings.Items)
        {
            json.WriteStringValue(warning);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    /// <summary>The document block every object result starts with.</summary>
    internal static void WriteDocument(ObjectWriter writer, string path, string kind, CoordBox extent, long? snapGrid = null)
    {
        writer.Json.WriteStartObject("document");
        writer.Json.WriteString("path", path);
        writer.Json.WriteString("kind", kind);
        writer.Json.WriteString("units", Lengths.Name(writer.Unit));
        writer.Json.WriteString("origin", kind == "board" ? "user" : kind == "mba" ? "assembly_origin" : kind is "schlib" or "pcblib" ? "library_origin" : "sheet_corner");
        writer.Rect("extent", extent);
        if (snapGrid is long grid && grid > 0)
        {
            writer.Length("snap_grid", grid);
        }

        writer.Json.WriteEndObject();
    }

    internal static void Write(ObjectWriter writer, FoundObject found, ReadWarnings warnings)
    {
        ObjectRow row = found.Row;
        writer.Json.WriteStartObject();
        writer.Json.WriteString("id", row.Id);
        writer.Json.WriteString("kind", row.Kind);
        writer.Json.WriteString("parent", row.Parent);
        if (row.Bounds is CoordBox bounds)
        {
            writer.Rect("bounds", bounds);
        }

        try
        {
            found.Write(writer);
        }
        catch (Exception exception)
        {
            // A field Altium would not give; the object is still listed with what was written.
            warnings.Add(row.Kind + " " + row.Id + ": " + exception.Message);
        }

        writer.Json.WriteEndObject();
    }

    /// <summary>The request's filter, with its lengths in Altium's coordinates and its layers as tokens.</summary>
    private static ObjectFilter Filter(JsonElement input, LengthUnit unit, Func<string, string?> resolveLayer)
    {
        if (!input.TryGetProperty("filter", out JsonElement filter))
        {
            return new ObjectFilter();
        }

        static IEnumerable<string> Strings(JsonElement values) => values.EnumerateArray().Select(value => value.GetString() ?? string.Empty);
        HashSet<string>? Set(string name, Func<IEnumerable<string>, HashSet<string>> make) =>
            filter.TryGetProperty(name, out JsonElement values) ? make(Strings(values)) : null;

        var problems = new List<string>();
        HashSet<string>? layers = null;
        if (filter.TryGetProperty("layers", out JsonElement layerValues))
        {
            layers = new HashSet<string>(StringComparer.Ordinal);
            foreach (string name in Strings(layerValues))
            {
                string? token = resolveLayer(name);
                if (token == null)
                {
                    problems.Add("Unknown layer " + SchEdit.Quote(name) + "; use a layer id or name from query_objects (kinds: [\"layer\"]), such as TOP or MECHANICAL13.");
                }
                else
                {
                    layers.Add(token);
                }
            }
        }

        CoordBox? area = null;
        if (filter.TryGetProperty("area", out JsonElement areaValue))
        {
            try
            {
                int Coord(string side) => Lengths.ToCoord(areaValue.GetProperty(side).GetDouble(), unit);
                var box = new CoordBox(Coord("left"), Coord("bottom"), Coord("right"), Coord("top"));
                if (box.Left > box.Right || box.Bottom > box.Top)
                {
                    problems.Add("area must have left <= right and bottom <= top.");
                }

                area = box;
            }
            catch (OverflowException exception)
            {
                problems.Add("area: " + exception.Message);
            }
        }

        if (problems.Count > 0)
        {
            throw OperationException.BadInput(SchEdit.Describe(problems));
        }

        return new ObjectFilter
        {
            Kinds = Set("kinds", ObjectFilter.Names),
            Ids = Set("ids", ObjectFilter.Names),
            Parents = Set("parents", ObjectFilter.Names),
            Layers = layers,
            Nets = Set("nets", ObjectFilter.NetNames),
            Unions = Set("unions", ObjectFilter.Names),
            Area = area,
            Text = filter.TryGetProperty("text", out JsonElement text) ? text.GetString() : null,
        };
    }
}
