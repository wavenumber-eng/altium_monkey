#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Reflection;
using System.Text.Json;
using AgentMonkey.Core.Operations;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// One object of a review. Each field is read separately; a field Altium
/// fails to give is written with a fallback and named in the row's errors,
/// as the interop plugin's compile oracle does.
/// </summary>
internal sealed class ReviewRow
{
    private readonly Utf8JsonWriter writer;
    private readonly List<string> errors = new List<string>();

    internal ReviewRow(Utf8JsonWriter writer, int? index = null)
    {
        this.writer = writer;
        writer.WriteStartObject();
        if (index.HasValue)
        {
            writer.WriteNumber("index", index.Value);
        }
    }

    internal Utf8JsonWriter Writer => writer;

    internal void Error(string error) => errors.Add(error);

    /// <summary>A COM string; Altium's null is written as an empty string.</summary>
    internal void Text(string name, Func<string?> read, string what) => writer.WriteString(name, Read(read, string.Empty, what) ?? string.Empty);

    /// <summary>A COM string where null means absent, so it stays null.</summary>
    internal void Optional(string name, Func<string?> read, string what)
    {
        string? value = Read(read, string.Empty, what);
        if (value == null)
        {
            writer.WriteNull(name);
        }
        else
        {
            writer.WriteString(name, value);
        }
    }

    internal void Number(string name, Func<int> read, string what) => writer.WriteNumber(name, Read(read, 0, what));

    internal void Flag(string name, Func<bool> read, string what) => writer.WriteBoolean(name, Read(read, false, what));

    internal void End()
    {
        writer.WriteStartArray("errors");
        foreach (string error in errors)
        {
            writer.WriteStringValue(error);
        }

        writer.WriteEndArray();
        writer.WriteEndObject();
    }

    private T Read<T>(Func<T> read, T fallback, string what)
    {
        try
        {
            return read();
        }
        catch (Exception exception)
        {
            errors.Add(what + ": " + exception.Message);
            return fallback;
        }
    }
}

/// <summary>
/// review_live_design: compiles an open project and writes the result in the
/// layout of the interop plugin's schematic compile oracle
/// (<c>PluginServerModule.SchCompileOracle</c>), plus the project's violations.
/// </summary>
internal static class ReviewOperation
{
    /// <summary>
    /// The compile the review runs, chosen with the host-test compile probe: it
    /// expands the sheet hierarchy, gives the same messages as Altium's own
    /// Project > Compile, sees unsaved edits, and loads or marks no document.
    /// Loading and compiling each sheet first (the compile oracle's strategy)
    /// marks real projects' sheets modified and adds per-sheet messages.
    /// </summary>
    internal const string CompileStrategy = "dm_compile";

    private static readonly string[] DefaultSections = { "violations" };

    internal static void Write(JsonElement input, Utf8JsonWriter writer)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        IProject project = LiveDesign.RequireOpenProject(projectPath);
        string fullProjectPath = project.DM_ProjectFullPath() ?? projectPath;
        if (fullProjectPath.EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(
                "review_live_design targets single-board .PrjPcb projects; compiling a .PrjMbd directly can trigger .MbaDoc 3D rebuilds. " +
                "Use get_multiboard_system for live .MbsDoc electrical review/ERC, or run headless `x3 compile \"" + fullProjectPath +
                "\"` and `x3 inspect system-nets \"" + fullProjectPath + "\" --json` for full multi-board compilation and system netlists.");
        }
        HashSet<string> sections = input.TryGetProperty("sections", out JsonElement requested)
            ? requested.EnumerateArray().Select(item => item.GetString()!).ToHashSet(StringComparer.Ordinal)
            : DefaultSections.ToHashSet(StringComparer.Ordinal);
        if (sections.Contains("net_items"))
        {
            sections.Add("nets");
        }

        bool forceCompile = ObjectEdits.Flag(input, "force_compile") ?? false;
        bool includeMutedChecks = ObjectEdits.Flag(input, "include_muted_checks") ?? false;

        var warnings = new ReadWarnings();
        string usedStrategy = forceCompile ? "force_compile_all" : CompileStrategy;
        bool compiled = LiveCompile.Run(project, usedStrategy, warnings);
        IDocument? flattened = warnings.Try(() => project.DM_DocumentFlattened(), null, "IProject.DM_DocumentFlattened");

        writer.WriteStartObject();
        writer.WriteString("type", "agent_monkey.live_review");
        writer.WriteString("version", "a0");
        writer.WriteString("source", "live");
        writer.WriteString("project_path", project.DM_ProjectFullPath());
        writer.WriteStartArray("include_sections");
        foreach (string section in sections.OrderBy(section => section, StringComparer.Ordinal))
        {
            writer.WriteStringValue(section);
        }

        writer.WriteEndArray();
        writer.WritePropertyName("compile");
        WriteCompile(writer, project, flattened, compiled, warnings);
        writer.WritePropertyName("summary");
        WriteSummary(writer, project, flattened);

        writer.WriteStartArray("violations");
        if (sections.Contains("violations"))
        {
            Each(warnings, "violation", () => project.DM_ViolationCount(), index => project.DM_Violations(index), (violation, index) => WriteViolation(writer, violation, index));
        }

        writer.WriteEndArray();
        writer.WriteStartArray("physical_documents");
        if (sections.Contains("physical_documents"))
        {
            Each(warnings, "physical document", () => project.DM_PhysicalDocumentCount(), index => project.DM_PhysicalDocuments(index), (document, index) => WriteDocument(writer, document, index));
        }

        writer.WriteEndArray();
        writer.WriteStartArray("components");
        if (sections.Contains("components") && flattened != null)
        {
            Each(warnings, "component", () => flattened.DM_ComponentCount(), index => flattened.DM_Components(index), (component, index) => WriteComponent(writer, component, index));
        }

        writer.WriteEndArray();
        writer.WriteStartArray("sheet_symbols");
        if (sections.Contains("sheet_symbols") && flattened != null)
        {
            Each(warnings, "sheet symbol", () => flattened.DM_SheetSymbolCount(), index => flattened.DM_SheetSymbols(index), (symbol, index) => WriteSheetSymbol(writer, symbol, index));
        }

        writer.WriteEndArray();
        writer.WriteStartArray("nets");
        if (sections.Contains("nets") && flattened != null)
        {
            bool items = sections.Contains("net_items");
            Each(warnings, "net", () => flattened.DM_NetCount(), index => flattened.DM_Nets(index), (net, index) => WriteNet(writer, net, index, items));
        }

        writer.WriteEndArray();
        if (includeMutedChecks)
        {
            writer.WriteStartArray("muted_checks");
            foreach (TErrorKind errKind in Enum.GetValues(typeof(TErrorKind)))
            {
                try
                {
                    if (string.Equals(project.DM_ErrorLevels(errKind).ToString(), "eNoReport", StringComparison.Ordinal))
                    {
                        writer.WriteStringValue(errKind.ToString());
                    }
                }
                catch
                {
                    // Skip enum values unsupported by this host version.
                }
            }

            writer.WriteEndArray();
        }

        writer.WriteStartArray("warnings");
        foreach (string warning in warnings.Items)
        {
            writer.WriteStringValue(warning);
        }

        writer.WriteEndArray();
        writer.WriteEndObject();
    }

    /// <summary>Writes each item of an Altium list; an item Altium does not give is a warning, not a row.</summary>
    private static void Each<T>(ReadWarnings warnings, string what, Func<int> count, Func<int, T?> item, Action<T, int> write)
        where T : class
    {
        int total = warnings.Try(count, 0, what + " count");
        for (int index = 0; index < total; index++)
        {
            int captured = index;
            T? value = warnings.Try(() => item(captured), null, what + " " + captured);
            if (value == null)
            {
                warnings.Add(what + " " + captured + " unavailable");
                continue;
            }

            write(value, index);
        }
    }

    private static void EachRef<T>(ReviewRow parent, string family, Func<int> count, Func<int, T?> item, Action<T, int> write)
        where T : class
    {
        int total;
        try
        {
            total = count();
        }
        catch (Exception exception)
        {
            parent.Error(family + " count: " + exception.Message);
            return;
        }

        for (int index = 0; index < total; index++)
        {
            T? value = null;
            try
            {
                value = item(index);
            }
            catch (Exception exception)
            {
                parent.Error(family + "[" + index + "]: " + exception.Message);
            }

            if (value == null)
            {
                parent.Error(family + "[" + index + "] unavailable");
                continue;
            }

            write(value, index);
        }
    }

    private static void WriteCompile(Utf8JsonWriter writer, IProject project, IDocument? flattened, bool compiled, ReadWarnings warnings)
    {
        bool suspect = IsPhysicalHierarchySuspect(project, flattened, warnings);
        bool success = compiled && flattened != null;
        var row = new ReviewRow(writer);
        writer.WriteBoolean("success", success);
        writer.WriteString("message", success ? string.Empty : compiled ? "flattened document unavailable after compile" : "project compile failed");
        writer.WriteString("compile_strategy", CompileStrategy);
        writer.WriteBoolean("project_available", true);
        writer.WriteBoolean("flattened_document_available", flattened != null);
        writer.WriteBoolean("suspect_physical_hierarchy_unexpanded", suspect);
        row.Text("project_file_name", () => project.DM_ProjectFileName(), "IProject.DM_ProjectFileName");
        row.Text("project_full_path", () => project.DM_ProjectFullPath(), "IProject.DM_ProjectFullPath");
        row.Text("hierarchy_mode", () => project.DM_HierarchyMode().ToString(), "IProject.DM_HierarchyMode");
        row.Text("hierarchy_mode_for_compile", () => project.DM_HierarchyModeForCompile().ToString(), "IProject.DM_HierarchyModeForCompile");
        row.Text("channel_designator_format", () => project.DM_ChannelDesignatorFormat(), "IProject.DM_ChannelDesignatorFormat");
        row.Text("channel_room_naming_style", () => project.DM_ChannelRoomNamingStyle().ToString(), "IProject.DM_ChannelRoomNamingStyle");
        row.Text("channel_room_level_separator", () => project.DM_ChannelRoomLevelSeperator(), "IProject.DM_ChannelRoomLevelSeperator");
        row.Number("logical_document_count", () => project.DM_LogicalDocumentCount(), "IProject.DM_LogicalDocumentCount");
        row.Number("physical_document_count", () => project.DM_PhysicalDocumentCount(), "IProject.DM_PhysicalDocumentCount");
        row.Text("top_level_logical_document", () => project.DM_TopLevelLogicalDocument()?.DM_FullPath(), "IProject.DM_TopLevelLogicalDocument");
        row.Text("top_level_physical_document", () => project.DM_TopLevelPhysicalDocument()?.DM_FullPath(), "IProject.DM_TopLevelPhysicalDocument");
        writer.WriteStartArray("warnings");
        if (suspect)
        {
            writer.WriteStringValue("suspect_physical_hierarchy_unexpanded: hierarchical compile has fewer physical documents than logical documents and flattened sheet symbols have no child sheets");
        }

        writer.WriteEndArray();
        row.End();
    }

    /// <summary>The oracle's check that a hierarchical compile expanded the sheet hierarchy.</summary>
    private static bool IsPhysicalHierarchySuspect(IProject project, IDocument? flattened, ReadWarnings warnings)
    {
        if (flattened == null ||
            warnings.Try(() => project.DM_HierarchyModeForCompile().ToString(), string.Empty, "hierarchy mode").IndexOf("Hierarchical", StringComparison.OrdinalIgnoreCase) < 0)
        {
            return false;
        }

        int logical = warnings.Try(() => project.DM_LogicalDocumentCount(), 0, "logical document count");
        int physical = warnings.Try(() => project.DM_PhysicalDocumentCount(), 0, "physical document count");
        int symbols = warnings.Try(() => flattened.DM_SheetSymbolCount(), 0, "sheet symbol count");
        if (logical <= physical || symbols <= 0)
        {
            return false;
        }

        for (int index = 0; index < symbols; index++)
        {
            int captured = index;
            if (warnings.Try(() => flattened.DM_SheetSymbols(captured)?.DM_ChildSheetCount() ?? 0, 0, "child sheet count") > 0)
            {
                return false;
            }
        }

        return true;
    }

    private static void WriteSummary(Utf8JsonWriter writer, IProject project, IDocument? flattened)
    {
        var row = new ReviewRow(writer);
        row.Number("flattened_component_count", () => flattened?.DM_ComponentCount() ?? 0, "IDocument.DM_ComponentCount(flattened)");
        row.Number("flattened_net_count", () => flattened?.DM_NetCount() ?? 0, "IDocument.DM_NetCount(flattened)");
        row.Number("flattened_sheet_symbol_count", () => flattened?.DM_SheetSymbolCount() ?? 0, "IDocument.DM_SheetSymbolCount(flattened)");
        row.Text("flattened_document", () => flattened?.DM_FullPath(), "IDocument.DM_FullPath(flattened)");
        row.Number("physical_document_count", () => project.DM_PhysicalDocumentCount(), "IProject.DM_PhysicalDocumentCount");
        row.Text("top_level_logical_document", () => project.DM_TopLevelLogicalDocument()?.DM_FullPath(), "IProject.DM_TopLevelLogicalDocument");
        row.Text("top_level_physical_document", () => project.DM_TopLevelPhysicalDocument()?.DM_FullPath(), "IProject.DM_TopLevelPhysicalDocument");
        row.End();
    }

    private static void WriteViolation(Utf8JsonWriter writer, IViolation violation, int index)
    {
        var row = new ReviewRow(writer, index);
        row.Text("error_kind", () => violation.DM_ErrorKind().ToString(), "IViolation.DM_ErrorKind");
        row.Text("error_level", () => violation.DM_ErrorLevel().ToString(), "IViolation.DM_ErrorLevel");
        row.Text("compilation_stage", () => violation.DM_CompilationStage().ToString(), "IViolation.DM_CompilationStage");
        row.Text("descriptor", () => violation.DM_DescriptorString(), "IViolation.DM_DescriptorString");
        row.Text("detail", () => violation.DM_DetailString(), "IViolation.DM_DetailString");
        row.Flag("is_suppressed", () => violation.DM_IsSuppressed(), "IViolation.DM_IsSuppressed");
        writer.WriteStartArray("related_objects");
        EachRef(row, "related_objects", () => violation.DM_RelatedObjectCount(), i => violation.DM_RelatedObjects(i), (item, _) =>
        {
            var related = new ReviewRow(writer);
            related.Text("object_kind", () => item.DM_ObjectKindString(), "IDMObject.DM_ObjectKindString");
            related.Text("descriptor", () => item.DM_LongDescriptorString(), "IDMObject.DM_LongDescriptorString");
            related.Text("owner_document_path", () => item.DM_OwnerDocumentFullPath(), "IDMObject.DM_OwnerDocumentFullPath");
            if (item is INetItem netItem)
            {
                related.Text("id", () => netItem.DM_Id(), "INetItem.DM_Id");
            }

            related.End();
        });
        writer.WriteEndArray();
        row.End();
    }

    private static void WriteDocument(Utf8JsonWriter writer, IDocument document, int index)
    {
        var row = new ReviewRow(writer, index);
        row.Text("full_path", () => document.DM_FullPath(), "IDocument.DM_FullPath");
        row.Text("file_name", () => document.DM_FileName(), "IDocument.DM_FileName");
        row.Text("document_kind", () => document.DM_DocumentKind(), "IDocument.DM_DocumentKind");
        row.Text("document_id", () => document.DM_DocumentID(), "IDocument.DM_DocumentID");
        row.Flag("is_physical_document", () => document.DM_IsPhysicalDocument(), "IDocument.DM_IsPhysicalDocument");
        row.Text("physical_instance_path", () => document.DM_PhysicalInstancePath(), "IDocument.DM_PhysicalInstancePath");
        row.Text("physical_instance_name", () => document.DM_PhysicalInstanceName(), "IDocument.DM_PhysicalInstanceName");
        row.Text("physical_room_name", () => document.DM_PhysicalRoomName(), "IDocument.DM_PhysicalRoomName");
        row.Optional("sheet_number", () => document.DM_GetStringParameterValue("SheetNumber"), "IDocument.DM_GetStringParameterValue(SheetNumber)");
        row.Optional("document_number", () => document.DM_GetStringParameterValue("DocumentNumber"), "IDocument.DM_GetStringParameterValue(DocumentNumber)");
        row.Number("current_instance_number", () => document.DM_CurrentInstanceNumber(), "IDocument.DM_CurrentInstanceNumber");
        row.Number("channel_index", () => document.DM_ChannelIndex(), "IDocument.DM_ChannelIndex");
        row.Text("channel_prefix", () => document.DM_ChannelPrefix(), "IDocument.DM_ChannelPrefix");
        row.Number("child_document_count", () => document.DM_ChildDocumentCount(), "IDocument.DM_ChildDocumentCount");
        row.Number("component_count", () => document.DM_ComponentCount(), "IDocument.DM_ComponentCount");
        row.Number("net_count", () => document.DM_NetCount(), "IDocument.DM_NetCount");
        row.Number("sheet_symbol_count", () => document.DM_SheetSymbolCount(), "IDocument.DM_SheetSymbolCount");
        writer.WriteStartArray("parent_sheet_symbols");
        EachRef(row, "parent_sheet_symbols", () => document.DM_ParentSheetSymbolCount(), i => document.DM_ParentSheetSymbols(i), (symbol, i) =>
        {
            var parent = new ReviewRow(writer, i);
            parent.Text("unique_id", () => symbol.DM_UniqueId(), "ISheetSymbol.DM_UniqueId");
            parent.Text("owner_document_path", () => symbol.DM_OwnerDocumentFullPath(), "ISheetSymbol.DM_OwnerDocumentFullPath");
            parent.Text("logical_designator", () => symbol.DM_LogicalDesignator(), "ISheetSymbol.DM_LogicalDesignator");
            parent.Text("physical_designator", () => symbol.DM_PhysicalDesignator(), "ISheetSymbol.DM_PhysicalDesignator");
            parent.Text("sheet_symbol_file_name", () => symbol.DM_SheetSymbolFileName(), "ISheetSymbol.DM_SheetSymbolFileName");
            parent.End();
        });
        writer.WriteEndArray();
        row.End();
    }

    private static void WriteComponent(Utf8JsonWriter writer, IComponent component, int index)
    {
        var row = new ReviewRow(writer, index);
        row.Text("owner_document_path", () => component.DM_OwnerDocumentFullPath(), "IComponent.DM_OwnerDocumentFullPath");
        row.Text("logical_designator", () => component.DM_LogicalDesignator(), "IComponent.DM_LogicalDesignator");
        row.Text("full_logical_designator", () => component.DM_FullLogicalDesignator(), "IComponent.DM_FullLogicalDesignator");
        row.Text("full_logical_designator_for_display", () => component.DM_FullLogicalDesignatorForDisplay(), "IComponent.DM_FullLogicalDesignatorForDisplay");
        row.Text("physical_designator", () => component.DM_PhysicalDesignator(), "IComponent.DM_PhysicalDesignator");
        row.Text("full_physical_designator", () => component.DM_FullPhysicalDesignator(), "IComponent.DM_FullPhysicalDesignator");
        row.Text("full_physical_designator_for_display", () => component.DM_FullPhysicalDesignatorForDisplay(), "IComponent.DM_FullPhysicalDesignatorForDisplay");
        row.Text("calculated_designator", () => component.DM_CalculatedDesignator(), "IComponent.DM_CalculatedDesignator");
        row.Text("source_designator", () => component.DM_SourceDesignator(), "IComponent.DM_SourceDesignator");
        row.Text("source_hierarchical_path", () => component.DM_SourceHierarchicalPath(), "IComponent.DM_SourceHierarchicalPath");
        row.Text("physical_path", () => component.DM_PhysicalPath(), "IComponent.DM_PhysicalPath");
        row.Text("unique_id", () => component.DM_UniqueId(), "IComponent.DM_UniqueId");
        row.Text("unique_id_path", () => component.DM_UniqueIdPath(), "IComponent.DM_UniqueIdPath");
        row.Text("source_unique_id", () => component.DM_SourceUniqueId(), "IComponent.DM_SourceUniqueId");
        row.Text("library_reference", () => component.DM_LibraryReference(), "IComponent.DM_LibraryReference");
        row.Text("footprint", () => component.DM_Footprint(), "IComponent.DM_Footprint");
        row.Number("part_id", () => component.DM_PartID(), "IComponent.DM_PartID");
        row.Number("display_mode", () => component.DM_DisplayMode(), "IComponent.DM_DisplayMode");
        row.Number("channel_offset", () => component.DM_ChannelOffset(), "IComponent.DM_ChannelOffset");
        row.Number("instance_count", () => component.DM_InstanceCount(), "IComponent.DM_InstanceCount");
        row.Number("pin_count", () => component.DM_PinCount(), "IComponent.DM_PinCount");
        row.Number("all_pin_count", () => component.DM_AllPinCount(), "IComponent.DM_AllPinCount");
        row.End();
    }

    private static void WriteSheetSymbol(Utf8JsonWriter writer, ISheetSymbol symbol, int index)
    {
        var row = new ReviewRow(writer, index);
        row.Text("owner_document_path", () => symbol.DM_OwnerDocumentFullPath(), "ISheetSymbol.DM_OwnerDocumentFullPath");
        row.Text("unique_id", () => symbol.DM_UniqueId(), "ISheetSymbol.DM_UniqueId");
        row.Text("logical_designator", () => symbol.DM_LogicalDesignator(), "ISheetSymbol.DM_LogicalDesignator");
        row.Text("calculated_designator", () => symbol.DM_CalculatedDesignator(), "ISheetSymbol.DM_CalculatedDesignator");
        row.Text("physical_designator", () => symbol.DM_PhysicalDesignator(), "ISheetSymbol.DM_PhysicalDesignator");
        row.Text("sheet_symbol_file_name", () => symbol.DM_SheetSymbolFileName(), "ISheetSymbol.DM_SheetSymbolFileName");
        row.Text("raw_sheet_symbol_file_name", () => symbol.DM_RawSheetSymbolFileName(), "ISheetSymbol.DM_RawSheetSymbolFileName");
        row.Number("sheet_entry_count", () => symbol.DM_SheetEntryCount(), "ISheetSymbol.DM_SheetEntryCount");
        row.Number("child_sheet_count", () => symbol.DM_ChildSheetCount(), "ISheetSymbol.DM_ChildSheetCount");
        writer.WriteStartArray("sheet_entries");
        EachRef(row, "sheet_entries", () => symbol.DM_SheetEntryCount(), i => symbol.DM_SheetEntries(i), (entry, i) =>
        {
            var reference = new ReviewRow(writer);
            writer.WriteString("family", "sheet_entry");
            writer.WriteNumber("index", i);
            reference.Text("id", () => entry.DM_Id(), "INetItem.DM_Id");
            reference.Text("object_kind", () => entry.DM_ObjectKindString(), "INetItem.DM_ObjectKindString");
            reference.Text("owner_document_path", () => entry.DM_OwnerDocumentFullPath(), "INetItem.DM_OwnerDocumentFullPath");
            reference.Text("owner_net_physical_name", () => NetName(entry.DM_OwnerNetPhysical()), "INetItem.DM_OwnerNetPhysical");
            reference.End();
        });
        writer.WriteEndArray();
        writer.WriteStartArray("child_sheets");
        EachRef(row, "child_sheets", () => symbol.DM_ChildSheetCount(), i => symbol.DM_ChildSheet(i), (child, i) =>
        {
            var reference = new ReviewRow(writer, i);
            reference.Text("full_path", () => child.DM_FullPath(), "IDocument.DM_FullPath");
            reference.Text("file_name", () => child.DM_FileName(), "IDocument.DM_FileName");
            reference.Text("physical_instance_path", () => child.DM_PhysicalInstancePath(), "IDocument.DM_PhysicalInstancePath");
            reference.Number("channel_index", () => child.DM_ChannelIndex(), "IDocument.DM_ChannelIndex");
            reference.End();
        });
        writer.WriteEndArray();
        row.End();
    }

    private static void WriteNet(Utf8JsonWriter writer, INet net, int index, bool items)
    {
        var row = new ReviewRow(writer, index);
        row.Text("name", () => net.DM_NetName(), "INet.DM_NetName");
        row.Text("full_name", () => net.DM_FullNetName(), "INet.DM_FullNetName");
        row.Text("calculated_name", () => net.DM_CalculatedNetName(), "INet.DM_CalculatedNetName");
        row.Text("net_number", () => net.DM_NetNumber(), "INet.DM_NetNumber");
        row.Text("scope", () => net.DM_Scope().ToString(), "INet.DM_Scope");
        row.Text("signal_type", () => net.DM_SignalType(), "INet.DM_SignalType");
        row.Text("electrical", () => net.DM_ElectricalString(), "INet.DM_ElectricalString");
        row.Flag("is_auto_generated", () => net.DM_IsAutoGenerated(), "INet.DM_IsAutoGenerated");
        row.Flag("is_local", () => net.DM_IsLocal(), "INet.DM_IsLocal");
        row.Flag("is_bus_element", () => net.DM_IsBusElement(), "INet.DM_IsBusElement");
        row.Number("all_item_count", () => net.DM_AllNetItemCount(), "INet.DM_AllNetItemCount");
        row.Number("pin_count", () => net.DM_PinCount(), "INet.DM_PinCount");
        row.Number("port_count", () => net.DM_PortCount(), "INet.DM_PortCount");
        row.Number("sheet_entry_count", () => net.DM_SheetEntryCount(), "INet.DM_SheetEntryCount");
        row.Number("net_label_count", () => net.DM_NetLabelCount(), "INet.DM_NetLabelCount");
        row.Number("power_object_count", () => net.DM_PowerObjectCount(), "INet.DM_PowerObjectCount");
        row.Number("cross_sheet_connector_count", () => net.DM_CrossSheetConnectorCount(), "INet.DM_CrossSheetConnectorCount");
        row.Number("line_count", () => net.DM_LineCount(), "INet.DM_LineCount");
        row.Number("sub_wire_count", () => net.DM_SubWireCount(), "INet.DM_SubWireCount");
        row.Number("splice_count", () => net.DM_SpliceCount(), "INet.DM_SpliceCount");
        row.Number("inline_splice_count", () => net.DM_InlineSpliceCount(), "INet.DM_InlineSpliceCount");
        row.Number("no_connect_count", () => net.DM_NoConnectCount(), "INet.DM_NoConnectCount");
        row.Number("directive_count", () => net.DM_DirectiveCount(), "INet.DM_DirectiveCount");
        NetItems(row, "items", "item", items, () => net.DM_AllNetItemCount(), i => net.DM_AllNetItems(i));
        NetItems(row, "pins", "pin", items, () => net.DM_PinCount(), i => net.DM_Pins(i));
        NetItems(row, "ports", "port", items, () => net.DM_PortCount(), i => net.DM_Ports(i));
        NetItems(row, "sheet_entries", "sheet_entry", items, () => net.DM_SheetEntryCount(), i => net.DM_SheetEntrys(i));
        NetItems(row, "net_labels", "net_label", items, () => net.DM_NetLabelCount(), i => net.DM_NetLabels(i));
        NetItems(row, "power_objects", "power_object", items, () => net.DM_PowerObjectCount(), i => net.DM_PowerObjects(i));
        row.End();
    }

    private static void NetItems(ReviewRow row, string property, string family, bool include, Func<int> count, Func<int, INetItem?> item)
    {
        Utf8JsonWriter writer = row.Writer;
        writer.WriteStartArray(property);
        if (include)
        {
            EachRef(row, family, count, item, (netItem, index) => WriteNetItem(writer, netItem, family, index));
        }

        writer.WriteEndArray();
    }

    private static void WriteNetItem(Utf8JsonWriter writer, INetItem item, string family, int index)
    {
        var row = new ReviewRow(writer);
        writer.WriteString("family", family);
        writer.WriteNumber("index", index);
        row.Text("object_kind", () => item.DM_ObjectKindString(), "INetItem.DM_ObjectKindString");
        row.Text("id", () => item.DM_Id(), "INetItem.DM_Id");
        row.Text("parent_id", () => item.DM_ParentID(), "INetItem.DM_ParentID");
        row.Text("default_search_id", () => LateBoundString(item, "DM_DefaultSearchID"), "INetItem.DM_DefaultSearchID");
        row.Text("owner_document_path", () => item.DM_OwnerDocumentFullPath(), "INetItem.DM_OwnerDocumentFullPath");
        row.Text("owner_net_logical_name", () => NetName(item.DM_OwnerNetLogical()), "INetItem.DM_OwnerNetLogical");
        row.Text("owner_net_physical_name", () => NetName(item.DM_OwnerNetPhysical()), "INetItem.DM_OwnerNetPhysical");
        row.Text("owner_harness_net_logical_name", () => NetName(item.DM_OwnerHarnessNetLogical()), "INetItem.DM_OwnerHarnessNetLogical");
        row.Text("owner_harness_net_physical_name", () => NetName(item.DM_OwnerHarnessNetPhysical()), "INetItem.DM_OwnerHarnessNetPhysical");
        row.Text("net_name", () => item.DM_NetName(), "INetItem.DM_NetName");
        row.Text("flattened_net_name", () => item.DM_FlattenedNetName(), "INetItem.DM_FlattenedNetName");
        row.Text("net_number", () => item.DM_NetNumber(), "INetItem.DM_NetNumber");
        row.Text("sheet_name", () => item.DM_SheetName(), "INetItem.DM_SheetName");
        row.Text("port_name", () => item.DM_PortName(), "INetItem.DM_PortName");
        row.Text("net_label_text", () => item.DM_NetLabelText(), "INetItem.DM_NetLabelText");
        row.Text("power_text", () => item.DM_PowerText(), "INetItem.DM_PowerText");
        row.Text("cross_sheet_text", () => item.DM_CrossSheetText(), "INetItem.DM_CrossSheetText");
        row.Text("parent_sheet_symbol_name", () => item.DM_ParentSheetSymbolName(), "INetItem.DM_ParentSheetSymbolName");
        row.Text("parent_sheet_symbol_sheet_name", () => item.DM_ParentSheetSymbolSheetName(), "INetItem.DM_ParentSheetSymbolSheetName");
        row.Text("sheet_symbol_id", () => item.DM_SheetSymbol()?.DM_UniqueId() ?? string.Empty, "INetItem.DM_SheetSymbol");
        row.Text("linked_object_id", () => item.DM_LinkObject()?.DM_Id() ?? string.Empty, "INetItem.DM_LinkObject");
        row.Text("logical_part_designator", () => item.DM_LogicalPartDesignator(), "INetItem.DM_LogicalPartDesignator");
        row.Text("full_logical_part_designator", () => item.DM_FullLogicalPartDesignator(), "INetItem.DM_FullLogicalPartDesignator");
        row.Text("physical_part_designator", () => item.DM_PhysicalPartDesignator(), "INetItem.DM_PhysicalPartDesignator");
        row.Text("full_physical_part_designator", () => item.DM_FullPhysicalPartDesignator(), "INetItem.DM_FullPhysicalPartDesignator");
        row.Text("pin_name", () => item.DM_PinName(), "INetItem.DM_PinName");
        row.Text("pin_number", () => item.DM_PinNumber(), "INetItem.DM_PinNumber");
        row.Text("full_pin_name", () => item.DM_FullPinName(), "INetItem.DM_FullPinName");
        row.Text("part_unique_id", () => item.DM_PartUniqueId(), "INetItem.DM_PartUniqueId");
        row.Text("component_unique_id", () => item.DM_ComponentUniqueId(), "INetItem.DM_ComponentUniqueId");
        row.Text("full_unique_id", () => item.DM_FullUniqueId(), "INetItem.DM_FullUniqueId");
        row.Number("part_id", () => item.DM_PartID(), "INetItem.DM_PartID");
        row.Number("owner_part_id", () => item.DM_OwnerPartID(), "INetItem.DM_OwnerPartID");
        row.Flag("is_hidden", () => item.DM_IsHidden(), "INetItem.DM_IsHidden");
        row.Flag("is_inferred_from_harness", () => item.DM_IsInferredFromHarness(), "INetItem.DM_IsInferredFromHarness");
        row.End();
    }

    private static string NetName(INet? net) => net?.DM_FullNetName() ?? string.Empty;

    /// <summary>Calls a member that some Altium versions' interface assemblies lack; empty when it is absent.</summary>
    private static string LateBoundString(object target, string method)
        => AltiumSdkCompat.LateBoundString(target, method);
}
