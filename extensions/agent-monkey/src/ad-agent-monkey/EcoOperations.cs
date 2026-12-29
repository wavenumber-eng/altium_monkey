#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Verification;
using RT_ClientServerInterface;
using RT_PCB;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// Implements <c>update_pcb</c> (headless Schematic-to-PCB ECO on AD 25+) and
/// <c>link_components</c> (headless component UniqueID linking on AD 24.10–26.12).
/// Never invokes Altium's modal ECO or Component Links dialogs and leaves modified
/// boards unsaved in memory.
/// </summary>
internal static class EcoOperations
{
    private sealed record CompiledSchComponent(
        string PhysicalDesignator,
        string LogicalDesignator,
        string UniqueId,
        string PhysicalPath,
        int ChannelOffset,
        string DesignItemId,
        string Description,
        string SourceLibraryName,
        string Footprint,
        string DocumentPath,
        bool HasPcbPresence)
    {
        internal EcoPlanEngine.SchComponentInfo ToPlanInfo() =>
            new EcoPlanEngine.SchComponentInfo(
                PhysicalDesignator,
                UniqueId,
                PhysicalPath,
                Footprint,
                DocumentPath,
                HasPcbPresence);
    }

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["update_pcb"] = (input, json) => UpdatePcb(client, input, json);
        operations["link_components"] = (input, json) => LinkComponents(client, input, json);
    }

    private static void UpdatePcb(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string? explicitPcbPath = ObjectEdits.Text(input, "pcb_path")?.Trim();
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;
        bool includeRooms = ObjectEdits.Flag(input, "include_rooms") ?? false;
        bool autoLinkByDesignator = ObjectEdits.Flag(input, "auto_link_by_designator") ?? false;
        bool allowUnannotated = ObjectEdits.Flag(input, "allow_unannotated") ?? false;
        HashSet<string> excludeKinds = ParseExcludeKinds(input);

        if (dryRun && autoLinkByDesignator)
        {
            throw OperationException.BadInput(
                "auto_link_by_designator cannot be combined with dry_run=true because dry_run must not mutate PCB SourceUniqueId links. " +
                "Run link_components(dry_run: true) first to preview component links.");
        }

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();
        if (projectPath.EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(
                "update_pcb targets single-board .PrjPcb projects; pass a child .PrjPcb project path instead of a .PrjMbd.");
        }

        if (!AltiumSdkCompat.SupportsHeadlessEco(client))
        {
            throw new OperationException(
                501,
                "unsupported_altium_version",
                "update_pcb requires Altium Designer 25 or later; use link_components, create_objects, and compare_sch_pcb on AD 24.10.");
        }

        (IDocument? pcbDoc, string pcbPath) = ResolvePcbTarget(client, project, explicitPcbPath);

        // Verify project, all schematic sheets, and target PCB exist on disk before ECO compilation.
        List<string> unsavedPaths = CollectMissingOnDiskPaths(client, project, projectPath, pcbPath);
        if (unsavedPaths.Count > 0)
        {
            throw new OperationException(
                409,
                "unsaved_document",
                "update_pcb requires the project, all schematic sheets, and the target PCB to exist on disk before ECO compilation. " +
                "Call save_documents first for: " + string.Join(", ", unsavedPaths));
        }

        // Open and load the live board BEFORE compiling the PCB logical document or starting ECO.
        LiveBoard live = LiveBoard.Require(client, pcbPath);
        pcbPath = live.Path;

        var warnings = new List<string>();
        var notes = new List<string>();
        bool compiledSchOk = false;
        bool compiledPcbOk = false;
        int autoLinkedCount = 0;
        bool autoLinkedModified = false;
        AltiumSdkCompat.HeadlessEcoOutcome eco = null!;
        bool documentModified = false;

        IServerDocumentView? prevView = SafeCall(() => client.GetCurrentView());
        IServerDocument? prevDoc = SafeCall(() => prevView?.GetOwnerDocument());

        try
        {
            PanelFocusGuard.Preserve(() =>
            {
                IProjectVariant? prevVariant = SafeCall(() => project.DM_CurrentProjectVariant());
                bool clearedVariant = false;
                if (prevVariant != null)
                {
                    project.DM_SetCurrentProjectVariantSilent(null!);
                    clearedVariant = true;
                }

                try
                {
                    using IDisposable compileGuard = AltiumSdkCompat.SuspendContinuousCompilation(LiveDesign.Workspace, projectPath);

                    compiledSchOk = project.DM_MainCompile(TCompileMode.eCompile_Smart, null!, false, false);
                    IDocument? flat = SafeCall(() => project.DM_DocumentFlattened());
                    if (flat == null)
                    {
                        compiledSchOk = project.DM_MainCompile(TCompileMode.eCompile_All, null!, true, false);
                        flat = SafeCall(() => project.DM_DocumentFlattened());
                    }

                    if (flat == null)
                    {
                        throw new OperationException(
                            500,
                            "compile_failed",
                            "Project did not produce a flattened schematic document after compile.");
                    }

                    List<CompiledSchComponent> schComponents = CollectCompiledSchematicComponents(flat);
                    IReadOnlyList<string> unannotated = EcoPlanEngine.FindUnannotatedComponents(
                        schComponents.Select(c => c.ToPlanInfo()).ToList());
                    if (unannotated.Count > 0 && !allowUnannotated)
                    {
                        throw new OperationException(
                            409,
                            "unannotated_components",
                            "Compiled schematic contains unannotated '?' designator(s): " + string.Join(", ", unannotated) +
                            ". Run annotate_schematics first, or pass allow_unannotated=true to override.");
                    }

                    if (autoLinkByDesignator)
                    {
                        (EcoPlanEngine.LinkPlan linkPlan, bool linkedMod) = LinkComponentsCore(
                            client,
                            live,
                            schComponents,
                            dryRun: false,
                            matchByDesignator: true,
                            overwriteExistingLinks: false,
                            explicitLinks: null);
                        autoLinkedCount = linkPlan.PlannedLinks.Count;
                        autoLinkedModified = linkedMod;
                        warnings.AddRange(linkPlan.Warnings);
                        foreach (EcoPlanEngine.AmbiguousLink amb in linkPlan.Ambiguous)
                        {
                            warnings.Add("auto_link_by_designator skipped ambiguous designator '" + amb.Designator + "': " + amb.Reason);
                        }

                        if (autoLinkedCount > 0)
                        {
                            notes.Add("Auto-linked " + autoLinkedCount + " PCB component(s) by designator before ECO.");
                        }
                    }

                    IDocument? resolvedPcbDoc = SafeCall(() => project.DM_GetDocumentFromPath(pcbPath))
                        ?? pcbDoc
                        ?? LiveDesign.ProjectDocuments(client, project)
                            .FirstOrDefault(d => LiveDesign.SamePath(d.DM_FullPath(), pcbPath));
                    if (resolvedPcbDoc == null)
                    {
                        throw new OperationException(
                            500,
                            "compile_failed",
                            "Project did not resolve a logical PCB document for " + pcbPath + ".");
                    }

                    compiledPcbOk = AltiumSdkCompat.CompilePcbLogicalDocument(resolvedPcbDoc);

                    eco = AltiumSdkCompat.RunHeadlessSchToPcbEco(
                        client,
                        project,
                        flat,
                        resolvedPcbDoc,
                        dryRun,
                        includeRooms,
                        excludeKinds);

                    warnings.AddRange(eco.Warnings);
                    notes.AddRange(eco.Notes);

                    bool ecoApplied = !dryRun && eco.EnabledModificationCount > 0;
                    documentModified = autoLinkedModified ||
                        (ecoApplied && (eco.ExecutedOk || eco.Modifications.Any(m => m.Enabled && string.Equals(m.Status, "ok", StringComparison.Ordinal))));

                    if (documentModified)
                    {
                        live.Board.ViewManager_FullUpdate();
                        live.Board.GraphicallyInvalidate();
                        client.GetDocumentByPath(live.Path)?.SetModified(true);
                        notes.Add("The PCB was updated in memory and left unsaved; call save_documents to persist.");
                    }
                }
                finally
                {
                    if (clearedVariant && prevVariant != null)
                    {
                        try
                        {
                            project.DM_SetCurrentProjectVariantSilent(prevVariant);
                        }
                        catch
                        {
                        }
                    }
                }
            });
        }
        finally
        {
            RestoreActiveView(client, prevView, prevDoc);
        }

        EcoPlanEngine.EcoSummary summary = EcoPlanEngine.SummarizeModifications(eco.Modifications);

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.update_pcb_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("pcb_path", pcbPath);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("document_modified", documentModified);
        json.WriteBoolean("compiled_schematic_ok", compiledSchOk);
        json.WriteBoolean("compiled_pcb_ok", compiledPcbOk);
        json.WriteNumber("auto_linked_count", autoLinkedCount);
        json.WriteNumber("difference_count", eco.DifferenceCount);
        json.WriteNumber("modification_count", eco.ModificationCount);
        json.WriteNumber("enabled_modification_count", eco.EnabledModificationCount);
        json.WriteBoolean("validated_ok", eco.ValidatedOk);
        json.WriteBoolean("executed_ok", eco.ExecutedOk);

        json.WritePropertyName("summary");
        json.WriteStartObject();
        json.WriteNumber("added_components", summary.AddedComponents);
        json.WriteNumber("removed_components", summary.RemovedComponents);
        json.WriteNumber("modified_components", summary.ModifiedComponents);
        json.WriteNumber("added_nets", summary.AddedNets);
        json.WriteNumber("removed_nets", summary.RemovedNets);
        json.WriteNumber("modified_pad_nets", summary.ModifiedPadNets);
        json.WriteNumber("added_classes", summary.AddedClasses);
        json.WriteNumber("modified_classes", summary.ModifiedClasses);
        json.WriteNumber("added_rooms", summary.AddedRooms);
        json.WriteNumber("modified_rooms", summary.ModifiedRooms);
        json.WriteNumber("added_rules", summary.AddedRules);
        json.WriteNumber("modified_rules", summary.ModifiedRules);
        json.WriteNumber("other_modifications", summary.OtherModifications);
        json.WriteNumber("disabled_count", summary.DisabledCount);
        json.WriteNumber("failed_count", summary.FailedCount);
        json.WriteEndObject();

        json.WriteStartArray("modifications");
        foreach (EcoPlanEngine.EcoModificationItem mod in eco.Modifications)
        {
            json.WriteStartObject();
            json.WriteNumber("index", mod.Index);
            json.WriteString("kind", mod.Kind);
            if (!string.IsNullOrWhiteSpace(mod.RawKind))
            {
                json.WriteString("raw_kind", mod.RawKind);
            }

            json.WriteString("verb", mod.Verb);
            json.WriteString("object_descriptor", mod.ObjectDescriptor);
            json.WriteString("details", mod.Details);
            json.WriteBoolean("enabled", mod.Enabled);
            json.WriteString("status", mod.Status);
            if (!string.IsNullOrWhiteSpace(mod.ErrorMessage))
            {
                json.WriteString("error_message", mod.ErrorMessage);
            }

            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            json.WriteStringValue(w);
        }

        json.WriteEndArray();

        json.WriteStartArray("notes");
        foreach (string n in notes)
        {
            json.WriteStringValue(n);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static void LinkComponents(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string? explicitPcbPath = ObjectEdits.Text(input, "pcb_path")?.Trim();
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;
        bool matchByDesignator = ObjectEdits.Flag(input, "match_by_designator") ?? true;
        bool overwriteExistingLinks = ObjectEdits.Flag(input, "overwrite_existing_links") ?? false;
        List<EcoPlanEngine.ExplicitLinkSpec>? explicitLinks = ParseExplicitLinks(input);

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();
        if (projectPath.EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(
                "link_components targets single-board .PrjPcb projects; pass a child .PrjPcb project path instead of a .PrjMbd.");
        }

        (_, string pcbPath) = ResolvePcbTarget(client, project, explicitPcbPath);

        var readWarnings = new ReadWarnings();
        var warnings = new List<string>();
        var notes = new List<string>();

        LiveCompile.Run(project, ReviewOperation.CompileStrategy, readWarnings);
        IDocument? flat = readWarnings.Try(() => project.DM_DocumentFlattened(), null, "IProject.DM_DocumentFlattened");
        if (flat == null)
        {
            throw new OperationException(500, "compile_failed", "Project did not produce a flattened document after compile.");
        }

        List<CompiledSchComponent> schComponents = CollectCompiledSchematicComponents(flat);
        LiveBoard live = LiveBoard.Require(client, pcbPath);
        pcbPath = live.Path;

        (EcoPlanEngine.LinkPlan plan, bool documentModified) = LinkComponentsCore(
            client,
            live,
            schComponents,
            dryRun,
            matchByDesignator,
            overwriteExistingLinks,
            explicitLinks);

        foreach (string w in readWarnings.Items)
        {
            warnings.Add(w);
        }

        warnings.AddRange(plan.Warnings);
        if (documentModified)
        {
            notes.Add("Component ECO links were updated in a single Altium Undo step and the PCB remains unsaved; call save_documents to persist.");
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.link_components_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("pcb_path", pcbPath);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("document_modified", documentModified);

        json.WriteStartArray("linked");
        foreach (EcoPlanEngine.PlannedLink item in plan.PlannedLinks)
        {
            json.WriteStartObject();
            json.WriteString("designator", item.Designator);
            json.WriteString("sch_unique_id", item.SchUniqueId);
            json.WriteString("pcb_id", item.PcbId);
            json.WriteString("previous_source_unique_id", item.PreviousSourceUniqueId);
            json.WriteString("source_hierarchical_path", item.SourceHierarchicalPath);
            json.WriteString("match_basis", item.MatchBasis);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteNumber("already_linked_count", plan.AlreadyLinkedCount);

        json.WriteStartArray("ambiguous");
        foreach (EcoPlanEngine.AmbiguousLink amb in plan.Ambiguous)
        {
            json.WriteStartObject();
            json.WriteString("designator", amb.Designator);
            json.WriteStartArray("schematic_unique_ids");
            foreach (string uid in amb.SchematicUniqueIds)
            {
                json.WriteStringValue(uid);
            }

            json.WriteEndArray();
            json.WriteStartArray("pcb_ids");
            foreach (string pid in amb.PcbIds)
            {
                json.WriteStringValue(pid);
            }

            json.WriteEndArray();
            json.WriteString("reason", amb.Reason);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("unmatched_schematic");
        foreach (EcoPlanEngine.UnmatchedSchematic us in plan.UnmatchedSchematic)
        {
            json.WriteStartObject();
            json.WriteString("designator", us.Designator);
            json.WriteString("sch_unique_id", us.SchUniqueId);
            if (!string.IsNullOrWhiteSpace(us.Footprint))
            {
                json.WriteString("footprint", us.Footprint);
            }

            if (!string.IsNullOrWhiteSpace(us.DocumentPath))
            {
                json.WriteString("schematic_document", us.DocumentPath);
            }

            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("unmatched_pcb");
        foreach (EcoPlanEngine.UnmatchedPcb up in plan.UnmatchedPcb)
        {
            json.WriteStartObject();
            json.WriteString("designator", up.Designator);
            json.WriteString("pcb_id", up.PcbId);
            if (!string.IsNullOrWhiteSpace(up.Footprint))
            {
                json.WriteString("footprint", up.Footprint);
            }

            if (!string.IsNullOrWhiteSpace(up.SourceUniqueId))
            {
                json.WriteString("source_unique_id", up.SourceUniqueId);
            }

            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            json.WriteStringValue(w);
        }

        json.WriteEndArray();

        json.WriteStartArray("notes");
        foreach (string n in notes)
        {
            json.WriteStringValue(n);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static (EcoPlanEngine.LinkPlan Plan, bool DocumentModified) LinkComponentsCore(
        IClient client,
        LiveBoard live,
        IReadOnlyList<CompiledSchComponent> schComponents,
        bool dryRun,
        bool matchByDesignator,
        bool overwriteExistingLinks,
        IReadOnlyList<EcoPlanEngine.ExplicitLinkSpec>? explicitLinks)
    {
        var pcbInfos = new List<EcoPlanEngine.PcbComponentInfo>();
        var pcbById = new Dictionary<string, IPCB_Component>(StringComparer.OrdinalIgnoreCase);

        live.Walk(componentObjects: false, (primitive, _) =>
        {
            if (primitive is IPCB_Component comp)
            {
                string id = BoardObjects.IdOf(comp);
                string des = LiveBoard.Designator(comp);
                string pattern = SafeString(() => comp.GetState_Pattern());
                string srcUid = SafeString(() => comp.GetState_SourceUniqueId());
                pcbInfos.Add(new EcoPlanEngine.PcbComponentInfo(des, id, pattern, srcUid));
                if (id.Length > 0 && !pcbById.ContainsKey(id))
                {
                    pcbById[id] = comp;
                }
            }
        });

        var schByUid = new Dictionary<string, CompiledSchComponent>(StringComparer.OrdinalIgnoreCase);
        var schInfos = new List<EcoPlanEngine.SchComponentInfo>(schComponents.Count);
        foreach (CompiledSchComponent c in schComponents)
        {
            schInfos.Add(c.ToPlanInfo());
            if (c.HasPcbPresence && c.UniqueId.Length > 0 && !schByUid.ContainsKey(c.UniqueId))
            {
                schByUid[c.UniqueId] = c;
            }
        }

        EcoPlanEngine.LinkPlan plan = EcoPlanEngine.PlanComponentLinks(
            schInfos,
            pcbInfos,
            matchByDesignator,
            overwriteExistingLinks,
            explicitLinks);

        bool documentModified = false;
        if (!dryRun && plan.PlannedLinks.Count > 0)
        {
            live.Grouped(() =>
            {
                foreach (EcoPlanEngine.PlannedLink link in plan.PlannedLinks)
                {
                    if (!pcbById.TryGetValue(link.PcbId, out IPCB_Component? pcbComp) ||
                        !schByUid.TryGetValue(link.SchUniqueId, out CompiledSchComponent? schComp))
                    {
                        continue;
                    }

                    pcbComp.BeginModify();
                    try
                    {
                        pcbComp.SetState_SourceDesignator(schComp.LogicalDesignator);
                        pcbComp.SetState_SourceUniqueId(schComp.UniqueId);
                        pcbComp.SetState_SourceHierarchicalPath(schComp.PhysicalPath);
                        pcbComp.SetState_ChannelOffset((uint)Math.Max(0, schComp.ChannelOffset));
                        pcbComp.SetState_SourceCompDesignItemID(schComp.DesignItemId);
                        pcbComp.SetState_SourceDescription(schComp.Description);
                        pcbComp.SetState_SourceComponentLibrary(schComp.SourceLibraryName);
                    }
                    finally
                    {
                        pcbComp.EndModify();
                    }

                    documentModified = true;
                }
            });

            if (documentModified)
            {
                live.Board.ViewManager_FullUpdate();
                live.Board.GraphicallyInvalidate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
            }
        }

        return (plan, documentModified);
    }

    private static List<CompiledSchComponent> CollectCompiledSchematicComponents(IDocument flat)
    {
        var result = new List<CompiledSchComponent>();
        int compCount = flat.DM_ComponentCount();
        for (int i = 0; i < compCount; i++)
        {
            IComponent? comp = flat.DM_Components(i);
            if (comp == null)
            {
                continue;
            }

            string physicalDes = SafeString(() => comp.DM_PhysicalDesignator());
            string logicalDes = SafeString(() => comp.DM_LogicalDesignator());
            if (physicalDes.Length == 0)
            {
                physicalDes = logicalDes;
            }

            if (logicalDes.Length == 0)
            {
                logicalDes = physicalDes;
            }

            if (physicalDes.Length == 0)
            {
                continue;
            }

            bool hasPcb = SchPcbCompareOperations.HasPcbFootprintPresence(comp);
            string uid = SafeString(() => comp.DM_UniqueId());
            string physPath = SafeString(() => comp.DM_PhysicalPath());
            int channelOffset = SafeCall(() => comp.DM_ChannelOffset());
            string designItemId = SafeString(() => (comp as IPartProperties)?.DM_DesignItemID());
            if (designItemId.Length == 0)
            {
                designItemId = SafeString(() => comp.DM_LibraryReference());
            }

            string description = SafeString(() => comp.DM_Description());
            string sourceLib = SafeString(() => comp.DM_SourceLibraryName());
            string footprint = SafeString(() => comp.DM_Footprint());
            string docPath = SafeString(() => comp.DM_OwnerDocumentFullPath());

            result.Add(new CompiledSchComponent(
                physicalDes,
                logicalDes,
                uid,
                physPath,
                channelOffset,
                designItemId,
                description,
                sourceLib,
                footprint,
                docPath,
                hasPcb));
        }

        return result;
    }

    private static IEnumerable<(IServerDocument ServerDoc, string Path, string Kind)> EnumerateOpenProjectSourceDocuments(
        IClient client,
        IProject project)
    {
        foreach (IServerDocument openDoc in LiveDesign.EnumerateOpenServerDocuments(client))
        {
            string docPath = SafeString(() => openDoc.GetFileName());
            if (docPath.Length == 0 || !Path.IsPathRooted(docPath))
            {
                continue;
            }

            int srcIdx;
            try
            {
                srcIdx = project.DM_IndexOfSourceDocument(docPath);
            }
            catch
            {
                continue;
            }

            if (srcIdx < 0)
            {
                continue;
            }

            string kind = SafeString(() => openDoc.GetKind());
            yield return (openDoc, docPath, kind);
        }
    }

    private static (IDocument? Document, string Path) ResolvePcbTarget(IClient client, IProject project, string? explicitPcbPath)
    {
        if (!string.IsNullOrWhiteSpace(explicitPcbPath))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(explicitPcbPath!, out string normalized))
            {
                throw OperationException.BadInput("pcb_path must be an absolute path to a .PcbDoc.");
            }

            IDocument? match = LiveDesign.ProjectDocuments(client, project)
                .FirstOrDefault(d => LiveDesign.SamePath(d.DM_FullPath(), normalized));
            if (match == null && project.DM_IndexOfSourceDocument(normalized) >= 0)
            {
                match = SafeCall(() => project.DM_GetDocumentFromPath(normalized));
            }

            if (match != null)
            {
                string kind = SafeString(() => match.DM_DocumentKind());
                string full = SafeString(() => match.DM_FullPath());
                if (!string.Equals(kind, "PCB", StringComparison.OrdinalIgnoreCase) &&
                    !full.EndsWith(".PcbDoc", StringComparison.OrdinalIgnoreCase))
                {
                    throw OperationException.BadInput(normalized + " is a " + kind + " document, not a .PcbDoc.");
                }

                return (match, full.Length > 0 ? full : normalized);
            }

            // Fallback for newly created unsaved boards whose DM_GetDocumentFromPath is still null.
            foreach (var (_, openPath, openKind) in EnumerateOpenProjectSourceDocuments(client, project))
            {
                if (!LiveDesign.SamePath(openPath, normalized))
                {
                    continue;
                }

                if (!string.Equals(openKind, "PCB", StringComparison.OrdinalIgnoreCase) &&
                    !openPath.EndsWith(".PcbDoc", StringComparison.OrdinalIgnoreCase))
                {
                    throw OperationException.BadInput(normalized + " is a " + openKind + " document, not a .PcbDoc.");
                }

                return (null, openPath);
            }

            throw OperationException.NotFound(
                "pcb_not_found",
                "Project " + Path.GetFileName(project.DM_ProjectFullPath()) + " does not contain PCB document " + normalized + ".");
        }

        IDocument? pcbDoc = LiveDesign.ProjectDocuments(client, project)
            .FirstOrDefault(d => string.Equals(SafeString(() => d.DM_DocumentKind()), "PCB", StringComparison.OrdinalIgnoreCase) ||
                                 SafeString(() => d.DM_FullPath()).EndsWith(".PcbDoc", StringComparison.OrdinalIgnoreCase));
        if (pcbDoc != null && !string.IsNullOrWhiteSpace(pcbDoc.DM_FullPath()))
        {
            return (pcbDoc, pcbDoc.DM_FullPath()!);
        }

        // Fallback for newly created unsaved boards whose DM_GetDocumentFromPath has not populated yet.
        foreach (var (_, openPath, openKind) in EnumerateOpenProjectSourceDocuments(client, project))
        {
            if (string.Equals(openKind, "PCB", StringComparison.OrdinalIgnoreCase) ||
                openPath.EndsWith(".PcbDoc", StringComparison.OrdinalIgnoreCase))
            {
                return (SafeCall(() => project.DM_GetDocumentFromPath(openPath)), openPath);
            }
        }

        throw OperationException.NotFound(
            "pcb_not_found",
            "Project " + Path.GetFileName(project.DM_ProjectFullPath()) + " contains no .PcbDoc document.");
    }

    private static List<string> CollectMissingOnDiskPaths(IClient client, IProject project, string projectPath, string pcbPath)
    {
        var missing = new List<string>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        void CheckPath(string? p)
        {
            if (string.IsNullOrWhiteSpace(p))
            {
                return;
            }

            string trimmed = p!.Trim();
            string key = LiveDesign.NormalizePathKey(trimmed);
            if (key.Length > 0 && seen.Add(key) && !File.Exists(trimmed))
            {
                missing.Add(trimmed);
            }
        }

        CheckPath(projectPath);
        foreach (IDocument doc in LiveDesign.ProjectDocuments(client, project))
        {
            string kind = SafeString(() => doc.DM_DocumentKind());
            string path = SafeString(() => doc.DM_FullPath());
            if (string.Equals(kind, "SCH", StringComparison.OrdinalIgnoreCase) ||
                string.Equals(kind, "PCB", StringComparison.OrdinalIgnoreCase) ||
                path.EndsWith(".SchDoc", StringComparison.OrdinalIgnoreCase) ||
                path.EndsWith(".PcbDoc", StringComparison.OrdinalIgnoreCase))
            {
                CheckPath(path);
            }
        }

        // Also check any open in-memory source document attached to the project whose
        // DM_GetDocumentFromPath has not populated yet (brand-new unsaved sheets/boards).
        foreach (var (_, openPath, _) in EnumerateOpenProjectSourceDocuments(client, project))
        {
            CheckPath(openPath);
        }

        CheckPath(pcbPath);
        return missing;
    }

    private static HashSet<string> ParseExcludeKinds(JsonElement input)
    {
        var exclude = new HashSet<string>(StringComparer.Ordinal);
        if (!input.TryGetProperty("exclude_modification_kinds", out JsonElement el) || el.ValueKind != JsonValueKind.Array)
        {
            return exclude;
        }

        var canonical = new HashSet<string>(EcoPlanEngine.CanonicalModificationKinds, StringComparer.Ordinal);
        int idx = 0;
        foreach (JsonElement item in el.EnumerateArray())
        {
            string token = (item.ValueKind == JsonValueKind.String ? item.GetString() ?? string.Empty : string.Empty).Trim();
            if (!canonical.Contains(token))
            {
                throw OperationException.BadInput(
                    "exclude_modification_kinds[" + idx + "] value '" + token + "' is not a supported EcoModificationKind.");
            }

            exclude.Add(token);
            idx++;
        }

        return exclude;
    }

    private static List<EcoPlanEngine.ExplicitLinkSpec>? ParseExplicitLinks(JsonElement input)
    {
        if (!input.TryGetProperty("explicit_links", out JsonElement el) || el.ValueKind != JsonValueKind.Array)
        {
            return null;
        }

        var specs = new List<EcoPlanEngine.ExplicitLinkSpec>();
        foreach (JsonElement item in el.EnumerateArray())
        {
            string? schUid = ObjectEdits.Text(item, "sch_unique_id");
            string? des = ObjectEdits.Text(item, "designator");
            string pcbId = ObjectEdits.Text(item, "pcb_id") ?? string.Empty;
            specs.Add(new EcoPlanEngine.ExplicitLinkSpec(schUid, des, pcbId));
        }

        return specs;
    }

    private static void RestoreActiveView(IClient client, IServerDocumentView? prevView, IServerDocument? prevDoc)
    {
        try
        {
            if (prevView != null)
            {
                client.SetCurrentView(prevView);
                return;
            }
        }
        catch
        {
        }

        if (prevDoc != null)
        {
            try
            {
                client.ShowDocument(prevDoc);
            }
            catch
            {
            }
        }
    }

    private static string SafeString(Func<string?> getter)
    {
        try
        {
            return (getter() ?? string.Empty).Trim();
        }
        catch
        {
            return string.Empty;
        }
    }

    private static T SafeCall<T>(Func<T> call)
    {
        try
        {
            return call();
        }
        catch
        {
            return default!;
        }
    }
}
