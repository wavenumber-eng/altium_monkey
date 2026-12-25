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

namespace AgentMonkey.Altium;

/// <summary>What an object edit did, for its receipt.</summary>
internal sealed class EditResult
{
    internal List<FoundObject> Created { get; } = new List<FoundObject>();

    internal List<FoundObject> Updated { get; } = new List<FoundObject>();

    internal List<FoundObject> Deleted { get; } = new List<FoundObject>();

    internal List<string> Notes { get; } = new List<string>();
}

/// <summary>The edit a document kind supports: one engine per sheet or board.</summary>
internal interface IObjectEditor
{
    string Path { get; }

    string Kind { get; }

    ObjectWriter Writer { get; }

    CoordBox Extent { get; }

    long? SnapGrid { get; }

    EditResult Create(List<JsonElement> objects, bool dryRun);

    EditResult Update(List<JsonElement> changes, bool dryRun);

    EditResult Delete(List<string> ids, bool dryRun);
}

/// <summary>create_objects, update_objects and delete_objects. Every handler runs on Altium's UI thread.</summary>
internal static class ObjectEdits
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["create_objects"] = (input, json) => Run(client, input, json, (editor, dryRun) => editor.Create(Items(input, "objects"), dryRun), "create_objects");
        operations["update_objects"] = (input, json) => Run(client, input, json, (editor, dryRun) => editor.Update(Items(input, "changes"), dryRun), "update_objects");
        operations["delete_objects"] = (input, json) => Run(client, input, json, (editor, dryRun) => editor.Delete(Ids(input), dryRun), "delete_objects");
    }

    private static List<JsonElement> Items(JsonElement input, string name) => input.GetProperty(name).EnumerateArray().ToList();

    private static List<string> Ids(JsonElement input)
    {
        List<string> ids = input.GetProperty("ids").EnumerateArray().Select(id => id.GetString() ?? string.Empty).ToList();
        List<string> repeated = ids.GroupBy(id => id, StringComparer.Ordinal).Where(group => group.Count() > 1).Select(group => group.Key).ToList();
        if (repeated.Count > 0)
        {
            throw OperationException.BadInput("ids lists " + string.Join(", ", repeated) + " more than once.");
        }

        return ids;
    }

    private static void Run(IClient client, JsonElement input, Utf8JsonWriter json, Func<IObjectEditor, bool, EditResult> edit, string tool)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        LengthUnit unit = Lengths.Parse(input.TryGetProperty("units", out JsonElement units) ? units.GetString() : null);
        bool dryRun = input.TryGetProperty("dry_run", out JsonElement dry) && dry.GetBoolean();
        (string resolvedPath, string kind) = LiveDesign.FindDocument(client, path) ?? throw OperationException.NotFound(
            "document_not_found", "No open project or open editor has the document " + path + ". Call list_project_documents for exact paths.");
        IObjectEditor editor = string.Equals(kind, "SCH", StringComparison.OrdinalIgnoreCase) ? new SheetEdit(client, resolvedPath, json, unit)
            : string.Equals(kind, "SCHLIB", StringComparison.OrdinalIgnoreCase) ? new SchLibEdit(client, resolvedPath, json, unit)
            : string.Equals(kind, "PCBLIB", StringComparison.OrdinalIgnoreCase) ? new PcbLibEdit(client, resolvedPath, json, unit)
            : string.Equals(kind, "PCB", StringComparison.OrdinalIgnoreCase) ? new BoardEdit(client, resolvedPath, json, unit)
            : MultiBoardObjects.IsMbaKind(kind, resolvedPath) ? new MultiBoardEdit(client, resolvedPath, json, unit)
            : throw OperationException.BadInput(path + " is a " + kind + " document; " + tool + " edits sheets (.SchDoc), schematic libraries (.SchLib), footprint libraries (.PcbLib), boards (.PcbDoc), and multi-board assemblies (.MbaDoc).");
        EditResult result = edit(editor, dryRun);
        if (!dryRun)
        {
            ModuleLog.Info(tool + ": " + result.Created.Count + " created, " + result.Updated.Count + " updated, " + result.Deleted.Count + " deleted on " + editor.Path);
        }

        var warnings = new ReadWarnings();
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.edit_receipt");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        ObjectsQuery.WriteDocument(editor.Writer, editor.Path, editor.Kind, editor.Extent, editor.SnapGrid);
        json.WriteBoolean("dry_run", dryRun);
        foreach ((string name, List<FoundObject> objects) in new[] { ("created", result.Created), ("updated", result.Updated), ("deleted", result.Deleted) })
        {
            json.WriteStartArray(name);
            objects.ForEach(found => ObjectsQuery.Write(editor.Writer, found, warnings));
            json.WriteEndArray();
        }

        json.WriteBoolean("document_modified", client.GetDocumentByPath(editor.Path)?.GetModified() ?? false);
        json.WriteStartArray("notes");
        foreach (string note in result.Notes.Concat(warnings.Items))
        {
            json.WriteStringValue(note);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    /// <summary>An object as asked for, for a dry run's receipt: its fields as given, with an empty id.</summary>
    internal static FoundObject Planned(JsonElement item, string kind, string parent) =>
        new FoundObject(new ObjectRow(string.Empty, kind) { Parent = parent }, writer =>
        {
            bool hasRevisionHrid = item.TryGetProperty("revision_hrid", out _);
            foreach (JsonProperty property in item.EnumerateObject())
            {
                if (property.Name is "kind" or "ref" or "parent" or "source_kind")
                {
                    continue;
                }

                if (property.Name == "hrid")
                {
                    if (!hasRevisionHrid && property.Value.ValueKind == JsonValueKind.String)
                    {
                        writer.Json.WriteString("revision_hrid", property.Value.GetString() ?? string.Empty);
                    }

                    continue;
                }

                property.WriteTo(writer.Json);
            }
        });

    /// <summary>The fields an item gives, other than those every object may give.</summary>
    internal static HashSet<string> Given(JsonElement item) =>
        item.EnumerateObject().Select(property => property.Name).Where(name => name is not ("kind" or "ref")).ToHashSet(StringComparer.Ordinal);

    /// <summary>Refuses fields a kind does not take, and names the ones it needs.</summary>
    internal static void Fields(string where, string kind, HashSet<string> given, string[] needs, string[] may, List<string> problems)
    {
        foreach (string missing in needs.Where(name => !given.Contains(name)))
        {
            problems.Add(where + ": a " + kind + " needs " + missing + ".");
        }

        foreach (string extra in given.Where(name => !needs.Contains(name) && !may.Contains(name)))
        {
            problems.Add(where + ": a " + kind + " takes no " + extra + ".");
        }
    }

    internal static string? Text(JsonElement item, string name) =>
        item.TryGetProperty(name, out JsonElement value) && value.ValueKind == JsonValueKind.String ? value.GetString() : null;

    internal static bool? Flag(JsonElement item, string name) =>
        item.TryGetProperty(name, out JsonElement value) && value.ValueKind is JsonValueKind.True or JsonValueKind.False ? value.GetBoolean() : null;

    internal static double? Number(JsonElement item, string name) =>
        item.TryGetProperty(name, out JsonElement value) && value.ValueKind == JsonValueKind.Number ? value.GetDouble() : null;
}
