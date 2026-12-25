#nullable enable

using System.Collections.Generic;
using System.Diagnostics;
using System.Text.Json;
using RT_ClientServerInterface;
using RT_Workspace;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>
/// The host-test compile probe: runs one compile strategy on an open project
/// and reports what it produced and which documents it changed, so the review
/// tool can use a strategy that is complete and changes nothing.
/// </summary>
internal static class CompileProbe
{
    private sealed class DocumentState
    {
        internal DocumentState(string path, string kind)
        {
            Path = path;
            Kind = kind;
        }

        internal string Path { get; }
        internal string Kind { get; }
        internal bool LoadedBefore { get; set; }
        internal bool LoadedAfter { get; set; }
        internal bool ModifiedBefore { get; set; }
        internal bool ModifiedAfter { get; set; }
        internal int ObjectsBefore { get; set; } = -1;
        internal int ObjectsAfter { get; set; } = -1;
    }

    internal static void Write(JsonElement input, Utf8JsonWriter writer, IClient client)
    {
        string projectPath = input.GetProperty("project_path").GetString()!;
        string strategy = input.GetProperty("strategy").GetString()!;
        IProject project = LiveDesign.RequireOpenProject(projectPath);
        var warnings = new ReadWarnings();

        var documents = new List<DocumentState>();
        foreach (IDocument document in LiveDesign.LogicalDocuments(project))
        {
            var state = new DocumentState(document.DM_FullPath() ?? string.Empty, document.DM_DocumentKind() ?? string.Empty);
            Observe(state, client, warnings, before: true);
            documents.Add(state);
        }

        bool projectModifiedBefore = IsModified(client, project.DM_ProjectFullPath(), warnings);
        var clock = Stopwatch.StartNew();
        bool compiled = LiveCompile.Run(project, strategy, warnings);
        clock.Stop();

        // A compile can rebuild the document list, so look the documents up again by path.
        foreach (DocumentState state in documents)
        {
            Observe(state, client, warnings, before: false);
        }

        IDocument? flattened = warnings.Try(() => project.DM_DocumentFlattened(), null, "IProject.DM_DocumentFlattened");
        int childSheetLinks = 0;
        int sheetSymbols = flattened == null ? 0 : warnings.Try(() => flattened.DM_SheetSymbolCount(), 0, "flattened DM_SheetSymbolCount");
        for (int index = 0; index < sheetSymbols; index++)
        {
            int captured = index;
            childSheetLinks += warnings.Try(() => flattened!.DM_SheetSymbols(captured)?.DM_ChildSheetCount() ?? 0, 0, "sheet symbol child sheets");
        }

        writer.WriteStartObject();
        writer.WriteString("type", "agent_monkey.compile_probe");
        writer.WriteString("version", "a0");
        writer.WriteString("strategy", strategy);
        writer.WriteBoolean("compiled", compiled);
        writer.WriteNumber("seconds", System.Math.Round(clock.Elapsed.TotalSeconds, 3));
        writer.WriteString("hierarchy_mode", warnings.Try(() => project.DM_HierarchyModeForCompile().ToString(), string.Empty, "DM_HierarchyModeForCompile"));
        writer.WriteNumber("logical_document_count", warnings.Try(() => project.DM_LogicalDocumentCount(), 0, "DM_LogicalDocumentCount"));
        writer.WriteNumber("physical_document_count", warnings.Try(() => project.DM_PhysicalDocumentCount(), 0, "DM_PhysicalDocumentCount"));
        writer.WriteBoolean("flattened_available", flattened != null);
        writer.WriteNumber("flattened_component_count", flattened == null ? 0 : warnings.Try(() => flattened.DM_ComponentCount(), 0, "flattened DM_ComponentCount"));
        writer.WriteNumber("flattened_net_count", flattened == null ? 0 : warnings.Try(() => flattened.DM_NetCount(), 0, "flattened DM_NetCount"));
        writer.WriteNumber("flattened_sheet_symbol_count", sheetSymbols);
        writer.WriteNumber("child_sheet_link_count", childSheetLinks);
        writer.WriteNumber("violation_count", warnings.Try(() => project.DM_ViolationCount(), 0, "DM_ViolationCount"));
        var netNames = new List<string>();
        int nets = flattened == null ? 0 : warnings.Try(() => flattened.DM_NetCount(), 0, "flattened DM_NetCount");
        for (int index = 0; index < nets; index++)
        {
            int captured = index;
            netNames.Add(warnings.Try(() => flattened!.DM_Nets(captured)?.DM_NetName() ?? string.Empty, string.Empty, "net name"));
        }

        netNames.Sort(System.StringComparer.Ordinal);
        writer.WriteStartArray("net_names");
        foreach (string name in netNames)
        {
            writer.WriteStringValue(name);
        }

        writer.WriteEndArray();
        writer.WriteBoolean("project_modified_before", projectModifiedBefore);
        writer.WriteBoolean("project_modified_after", IsModified(client, project.DM_ProjectFullPath(), warnings));
        writer.WriteStartArray("documents");
        foreach (DocumentState state in documents)
        {
            writer.WriteStartObject();
            writer.WriteString("path", state.Path);
            writer.WriteString("kind", state.Kind);
            writer.WriteBoolean("loaded_before", state.LoadedBefore);
            writer.WriteBoolean("loaded_after", state.LoadedAfter);
            writer.WriteBoolean("modified_before", state.ModifiedBefore);
            writer.WriteBoolean("modified_after", state.ModifiedAfter);
            writer.WriteNumber("object_count_before", state.ObjectsBefore);
            writer.WriteNumber("object_count_after", state.ObjectsAfter);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        writer.WriteStartArray("warnings");
        foreach (string warning in warnings.Items)
        {
            writer.WriteStringValue(warning);
        }

        writer.WriteEndArray();
        writer.WriteEndObject();
    }

    private static void Observe(DocumentState state, IClient client, ReadWarnings warnings, bool before)
    {
        bool loaded = client.GetDocumentByPath(state.Path) != null;
        bool modified = IsModified(client, state.Path, warnings);
        int objects = -1;
        if (string.Equals(state.Kind, "SCH", System.StringComparison.OrdinalIgnoreCase))
        {
            ISch_Document? sheet = warnings.Try(() => LiveDesign.SchServer.GetSchDocumentByPath(state.Path), null, "GetSchDocumentByPath " + state.Path);
            if (sheet != null)
            {
                objects = 0;
                LiveDesign.Iterate(sheet, TIterationDepth.eIterateAllLevels, _ =>
                {
                    objects++;
                    return true;
                });
            }
        }

        if (before)
        {
            state.LoadedBefore = loaded;
            state.ModifiedBefore = modified;
            state.ObjectsBefore = objects;
        }
        else
        {
            state.LoadedAfter = loaded;
            state.ModifiedAfter = modified;
            state.ObjectsAfter = objects;
        }
    }

    private static bool IsModified(IClient client, string path, ReadWarnings warnings) =>
        warnings.Try(() => client.GetDocumentByPath(path)?.GetModified() ?? false, false, "GetModified " + path);
}
