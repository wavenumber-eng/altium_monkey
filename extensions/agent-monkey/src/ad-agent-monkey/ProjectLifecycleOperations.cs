#nullable enable

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// Non-modal project and document lifecycle operations: <c>close_project</c>,
/// <c>close_documents</c>, <c>remove_document</c>, <c>open_document</c>, and
/// <c>compile_project</c>. All handlers run on Altium's UI thread.
/// </summary>
internal static class ProjectLifecycleOperations
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["close_project"] = (input, json) => CloseProject(client, input, json);
        operations["close_documents"] = (input, json) => CloseDocuments(client, input, json);
        operations["remove_document"] = (input, json) => RemoveDocument(client, input, json);
        operations["open_document"] = (input, json) => OpenDocument(client, input, json);
        operations["compile_project"] = (input, json) => CompileProject(input, json);
    }

    // -----------------------------------------------------------------------
    // close_project
    // -----------------------------------------------------------------------

    private static void CloseProject(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string rawProjectPath = OptionalString(input, "project_path");
        bool all = OptionalBool(input, "all", false);
        string policy = ProjectLifecycleHelpers.ParseUnsavedChangesPolicy(OptionalString(input, "unsaved_changes"));
        bool dryRun = OptionalBool(input, "dry_run", false);

        ProjectLifecycleHelpers.ValidateCloseProjectSelectors(rawProjectPath, all);

        var initialTargets = new List<IProject>();
        if (all)
        {
            initialTargets.AddRange(LiveDesign.OpenProjects().OrderBy(p => p.DM_ProjectFullPath(), StringComparer.OrdinalIgnoreCase));
        }
        else
        {
            string normalized = ReadOperations.RequireAbsolutePath(input, "project_path");
            initialTargets.Add(LiveDesign.RequireOpenProject(normalized));
        }

        var warnings = new List<string>();
        if (initialTargets.Count == 0)
        {
            WriteCloseProjectResult(
                json,
                dryRun,
                Array.Empty<string>(),
                Array.Empty<string>(),
                Array.Empty<string>(),
                Array.Empty<string>(),
                LiveDesign.FocusedProjectPath(),
                warnings);
            return;
        }

        // Expand owned sub-projects (deduped by normalized path).
        var targetProjects = new List<IProject>();
        var closingProjectKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        void CollectProjectTree(IProject proj)
        {
            string full = proj.DM_ProjectFullPath() ?? string.Empty;
            string key = LiveDesign.NormalizePathKey(full);
            if (key.Length == 0 || !closingProjectKeys.Add(key))
            {
                return;
            }

            targetProjects.Add(proj);
            int ownedCount = 0;
            try
            {
                ownedCount = proj.DM_OwnedProjectCount();
            }
            catch
            {
            }

            for (int i = 0; i < ownedCount; i++)
            {
                IProject? child = null;
                try
                {
                    child = proj.DM_OwnedProjects(i);
                }
                catch
                {
                }

                if (child != null)
                {
                    CollectProjectTree(child);
                }
            }
        }

        foreach (IProject proj in initialTargets)
        {
            CollectProjectTree(proj);
        }

        List<IProject> remainingProjects = LiveDesign.OpenProjects()
            .Where(p => !closingProjectKeys.Contains(LiveDesign.NormalizePathKey(p.DM_ProjectFullPath() ?? string.Empty)))
            .ToList();

        // Pre-check compilation and file-less vault editing state before mutating anything.
        foreach (IProject proj in targetProjects)
        {
            string projPath = proj.DM_ProjectFullPath() ?? string.Empty;
            bool compiling = false;
            try
            {
                compiling = proj.DM_InCompilation();
            }
            catch
            {
            }

            if (compiling)
            {
                throw new OperationException(409, "altium_busy", "Cannot close " + projPath + " while Altium is compiling it.");
            }

            bool fileLess = false;
            try
            {
                fileLess = proj.DM_IsVaultFileLessEditing();
            }
            catch
            {
            }

            if (fileLess)
            {
                if (policy != ProjectLifecycleHelpers.PolicyDiscard)
                {
                    throw new OperationException(
                        409,
                        "unsaved_documents",
                        projPath + " is in file-less vault editing mode. Pass unsaved_changes: \"discard\" to close without saving.");
                }

                warnings.Add(projPath + " is in file-less vault editing mode; discarding in-memory edits.");
            }
        }

        // Gather all open child documents and project IServerDocuments.
        var childDocs = new List<(string Path, IServerDocument Doc)>();
        var seenChildKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var sharedDocKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var projectDocs = new List<(string Path, IServerDocument Doc)>();
        var seenProjectDocKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        foreach (IProject proj in targetProjects)
        {
            string projPath = proj.DM_ProjectFullPath() ?? string.Empty;
            foreach (var (docPath, sdoc) in CollectOpenProjectChildDocuments(client, proj))
            {
                string key = LiveDesign.NormalizePathKey(docPath);
                if (key.Length == 0 || closingProjectKeys.Contains(key))
                {
                    continue;
                }

                string? sharedOwner = FindOwningProjectInList(remainingProjects, docPath);
                if (sharedOwner != null)
                {
                    if (sharedDocKeys.Add(key))
                    {
                        warnings.Add("Document " + docPath + " is also owned by remaining open project " + sharedOwner + " and will not be force-closed.");
                    }

                    continue;
                }

                if (seenChildKeys.Add(key))
                {
                    childDocs.Add((docPath, sdoc));
                }
            }

            IServerDocument? projServerDoc = LiveDesign.ProjectServerDocument(client, proj);
            string projKey = LiveDesign.NormalizePathKey(projPath);
            if (projServerDoc != null && projKey.Length > 0 && seenProjectDocKeys.Add(projKey))
            {
                projectDocs.Add((projPath, projServerDoc));
            }
        }

        // Pre-check closability on every open child document and project document.
        foreach (var (docPath, sdoc) in childDocs)
        {
            RequireCanClose(sdoc, docPath);
        }

        foreach (var (projPath, sdoc) in projectDocs)
        {
            RequireCanClose(sdoc, projPath);
        }

        // Gather dirty paths (child documents first, then project files).
        var dirtyEntries = new List<(string Path, IServerDocument Doc)>();
        var seenDirtyKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var (docPath, sdoc) in childDocs)
        {
            if (IsModifiedSafe(sdoc) && seenDirtyKeys.Add(LiveDesign.NormalizePathKey(docPath)))
            {
                dirtyEntries.Add((docPath, sdoc));
            }
        }

        foreach (var (projPath, sdoc) in projectDocs)
        {
            if (IsModifiedSafe(sdoc) && seenDirtyKeys.Add(LiveDesign.NormalizePathKey(projPath)))
            {
                dirtyEntries.Add((projPath, sdoc));
            }
        }

        ProjectLifecycleHelpers.DirtyHandlingPlan dirtyPlan = ProjectLifecycleHelpers.PlanDirtyHandling(
            dirtyEntries.Select(e => e.Path).ToList(),
            policy);

        List<string> plannedProjectPaths = targetProjects.Select(p => p.DM_ProjectFullPath() ?? string.Empty).Where(p => p.Length > 0).ToList();
        List<string> plannedDocPaths = childDocs.Select(d => d.Path).ToList();

        if (dryRun)
        {
            string currentFocused = LiveDesign.FocusedProjectPath();
            string predictedFocused = closingProjectKeys.Contains(LiveDesign.NormalizePathKey(currentFocused))
                ? string.Empty
                : currentFocused;
            WriteCloseProjectResult(
                json,
                dryRun: true,
                plannedProjectPaths,
                plannedDocPaths,
                dirtyPlan.ToSave,
                dirtyPlan.ToDiscard,
                predictedFocused,
                warnings);
            return;
        }

        // Execute dirty policy BEFORE closing anything.
        var savedDocs = new List<string>();
        var discardedDocs = new List<string>();

        if (policy == ProjectLifecycleHelpers.PolicySave)
        {
            foreach (var (dirtyPath, dirtyDoc) in dirtyEntries)
            {
                if (!DocumentCreate.TrySaveServerDocument(dirtyDoc, dirtyPath, out string? saveError))
                {
                    throw new OperationException(
                        500,
                        "save_failed",
                        (saveError ?? ("Failed to save " + dirtyPath + ".")) + " Aborted close_project before closing any project.");
                }

                savedDocs.Add(dirtyPath);
            }
        }
        else if (policy == ProjectLifecycleHelpers.PolicyDiscard)
        {
            foreach (var (dirtyPath, dirtyDoc) in dirtyEntries)
            {
                DiscardDocumentChanges(dirtyDoc, dirtyPath);
                discardedDocs.Add(dirtyPath);
            }
        }

        // Close non-shared open child documents BEFORE DM_CloseProject so server document
        // buffers (e.g. SCH/PCB) are released cleanly rather than staying cached in memory.
        var closedDocuments = new List<string>();
        var closedDocKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var (docPath, sdoc) in childDocs)
        {
            if (policy == ProjectLifecycleHelpers.PolicyDiscard && IsModifiedSafe(sdoc))
            {
                try { sdoc.SetModified(false); } catch { }
            }

            try
            {
                client.CloseDocument(sdoc);
            }
            catch (Exception ex)
            {
                warnings.Add("Could not close child document " + docPath + " before project close: " + ex.Message);
            }

            if (client.GetDocumentByPath(docPath) == null && closedDocKeys.Add(LiveDesign.NormalizePathKey(docPath)))
            {
                closedDocuments.Add(docPath);
            }
        }

        // Re-check dirty state across EVERY open project (including owned sub-projects
        // that may cascade-close when their parent closes) right BEFORE DM_CloseProject.
        if (policy == ProjectLifecycleHelpers.PolicySave)
        {
            foreach (string projPath in plannedProjectPaths)
            {
                IProject? stillOpen = LiveDesign.FindOpenProject(projPath);
                if (stillOpen == null)
                {
                    continue;
                }

                IServerDocument? pdoc = LiveDesign.ProjectServerDocument(client, stillOpen);
                if (pdoc != null && IsModifiedSafe(pdoc))
                {
                    if (!DocumentCreate.TrySaveServerDocument(pdoc, projPath, out string? saveError))
                    {
                        throw new OperationException(
                            500,
                            "save_failed",
                            (saveError ?? ("Failed to save " + projPath + ".")) + " Aborted close_project before closing any project.");
                    }

                    if (!savedDocs.Any(s => LiveDesign.SamePath(s, projPath)))
                    {
                        savedDocs.Add(projPath);
                    }
                }
            }
        }
        else if (policy == ProjectLifecycleHelpers.PolicyDiscard)
        {
            foreach (string projPath in plannedProjectPaths)
            {
                IProject? stillOpen = LiveDesign.FindOpenProject(projPath);
                if (stillOpen == null)
                {
                    continue;
                }

                IServerDocument? pdoc = LiveDesign.ProjectServerDocument(client, stillOpen);
                if (pdoc != null && IsModifiedSafe(pdoc))
                {
                    try { pdoc.SetModified(false); } catch { }
                    if (!discardedDocs.Any(d => LiveDesign.SamePath(d, projPath)))
                    {
                        discardedDocs.Add(projPath);
                    }
                }
            }
        }

        // Close project(s) via DM_CloseProject.
        var closedProjects = new List<string>();
        foreach (string projPath in plannedProjectPaths)
        {
            if (LiveDesign.FindOpenProject(projPath) == null)
            {
                // Already closed as part of a parent project tree.
                closedProjects.Add(projPath);
                continue;
            }

            // Re-clear modified flag on discard right before closing in case Altium dirtied it.
            if (policy == ProjectLifecycleHelpers.PolicyDiscard)
            {
                IProject? stillOpen = LiveDesign.FindOpenProject(projPath);
                if (stillOpen != null)
                {
                    IServerDocument? pdoc = LiveDesign.ProjectServerDocument(client, stillOpen);
                    if (pdoc != null && IsModifiedSafe(pdoc))
                    {
                        try { pdoc.SetModified(false); } catch { }
                    }
                }
            }

            LiveDesign.Workspace.DM_CloseProject(projPath);
            if (LiveDesign.FindOpenProject(projPath) == null)
            {
                closedProjects.Add(projPath);
            }
            else
            {
                warnings.Add("Altium kept project open after DM_CloseProject: " + projPath);
            }
        }

        // Ensure any remaining non-shared open child document closed cleanly.
        foreach (var (docPath, _) in childDocs)
        {
            string key = LiveDesign.NormalizePathKey(docPath);
            if (closedDocKeys.Contains(key))
            {
                continue;
            }

            IServerDocument? stillOpen = null;
            try
            {
                stillOpen = client.GetDocumentByPath(docPath);
            }
            catch
            {
            }

            if (stillOpen == null)
            {
                if (closedDocKeys.Add(key))
                {
                    closedDocuments.Add(docPath);
                }

                continue;
            }

            if (FindOwningProjectInList(LiveDesign.OpenProjects(), docPath) != null)
            {
                continue;
            }

            if (policy == ProjectLifecycleHelpers.PolicyDiscard && IsModifiedSafe(stillOpen))
            {
                try { stillOpen.SetModified(false); } catch { }
            }

            try
            {
                client.CloseDocument(stillOpen);
            }
            catch (Exception ex)
            {
                warnings.Add("Could not close remaining open child document " + docPath + ": " + ex.Message);
            }

            if (client.GetDocumentByPath(docPath) == null && closedDocKeys.Add(key))
            {
                closedDocuments.Add(docPath);
            }
        }

        ModuleLog.Info("close_project closed " + closedProjects.Count + " project(s) and " + closedDocuments.Count + " document(s).");

        WriteCloseProjectResult(
            json,
            dryRun: false,
            closedProjects,
            closedDocuments,
            savedDocs,
            discardedDocs,
            LiveDesign.FocusedProjectPath(),
            warnings);
    }

    // -----------------------------------------------------------------------
    // close_documents
    // -----------------------------------------------------------------------

    private static void CloseDocuments(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        bool hasPaths = input.TryGetProperty("document_paths", out JsonElement pathsEl) &&
            pathsEl.ValueKind == JsonValueKind.Array &&
            pathsEl.GetArrayLength() > 0;
        string rawProjectPath = OptionalString(input, "project_path");
        bool hasProject = rawProjectPath.Length > 0;
        bool allFreeDocuments = OptionalBool(input, "all_free_documents", false);
        string policy = ProjectLifecycleHelpers.ParseUnsavedChangesPolicy(OptionalString(input, "unsaved_changes"));
        bool dryRun = OptionalBool(input, "dry_run", false);

        ProjectLifecycleHelpers.ValidateCloseDocumentsSelectors(hasPaths, hasProject, allFreeDocuments);

        var targets = new List<(string Path, IServerDocument Doc)>();
        var seenTargets = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var alreadyClosed = new List<string>();
        var seenAlreadyClosed = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var warnings = new List<string>();

        if (hasPaths)
        {
            foreach (JsonElement item in pathsEl.EnumerateArray())
            {
                string raw = item.GetString() ?? string.Empty;
                if (!ReadOperations.TryNormalizeAbsolutePath(raw, out string full))
                {
                    throw OperationException.BadInput("Each document_paths entry must be an absolute path: " + raw);
                }

                if (ProjectLifecycleHelpers.IsProjectFilePath(full))
                {
                    throw OperationException.BadInput(full + " is a project or workspace file; use close_project to close projects.");
                }

                string key = LiveDesign.NormalizePathKey(full);
                IServerDocument? open = null;
                try
                {
                    open = client.GetDocumentByPath(full);
                }
                catch
                {
                }

                if (open == null)
                {
                    if (key.Length > 0 && seenAlreadyClosed.Add(key))
                    {
                        alreadyClosed.Add(full);
                    }
                }
                else if (key.Length > 0 && seenTargets.Add(key))
                {
                    string canonical = open.GetFileName() ?? full;
                    targets.Add((canonical, open));
                }
            }
        }

        if (hasProject)
        {
            string projPath = ReadOperations.RequireAbsolutePath(input, "project_path");
            IProject project = LiveDesign.RequireOpenProject(projPath);
            foreach (var (docPath, sdoc) in CollectOpenProjectChildDocuments(client, project))
            {
                if (ProjectLifecycleHelpers.IsProjectFilePath(docPath))
                {
                    continue;
                }

                string key = LiveDesign.NormalizePathKey(docPath);
                if (key.Length > 0 && seenTargets.Add(key))
                {
                    targets.Add((docPath, sdoc));
                }
            }
        }

        if (allFreeDocuments)
        {
            foreach (IServerDocument freeDoc in LiveDesign.EnumerateOpenFreeDocuments(client))
            {
                string docPath;
                try
                {
                    docPath = freeDoc.GetFileName() ?? string.Empty;
                }
                catch
                {
                    continue;
                }

                string key = LiveDesign.NormalizePathKey(docPath);
                if (key.Length > 0 && seenTargets.Add(key))
                {
                    targets.Add((docPath, freeDoc));
                }
            }
        }

        // Pre-check closability and dirty state before mutating anything.
        var dirtyEntries = new List<(string Path, IServerDocument Doc)>();
        foreach (var (docPath, sdoc) in targets)
        {
            RequireCanClose(sdoc, docPath);
            if (IsModifiedSafe(sdoc))
            {
                dirtyEntries.Add((docPath, sdoc));
            }
        }

        ProjectLifecycleHelpers.DirtyHandlingPlan dirtyPlan = ProjectLifecycleHelpers.PlanDirtyHandling(
            dirtyEntries.Select(e => e.Path).ToList(),
            policy);

        if (dryRun)
        {
            WriteCloseDocumentsResult(
                json,
                dryRun: true,
                targets.Select(t => t.Path).ToList(),
                alreadyClosed,
                dirtyPlan.ToSave,
                dirtyPlan.ToDiscard,
                warnings);
            return;
        }

        var savedDocs = new List<string>();
        var discardedDocs = new List<string>();

        if (policy == ProjectLifecycleHelpers.PolicySave)
        {
            foreach (var (dirtyPath, dirtyDoc) in dirtyEntries)
            {
                if (!DocumentCreate.TrySaveServerDocument(dirtyDoc, dirtyPath, out string? saveError))
                {
                    throw new OperationException(
                        500,
                        "save_failed",
                        (saveError ?? ("Failed to save " + dirtyPath + ".")) + " Aborted close_documents before closing any document.");
                }

                savedDocs.Add(dirtyPath);
            }
        }
        else if (policy == ProjectLifecycleHelpers.PolicyDiscard)
        {
            foreach (var (dirtyPath, dirtyDoc) in dirtyEntries)
            {
                DiscardDocumentChanges(dirtyDoc, dirtyPath);
                discardedDocs.Add(dirtyPath);
            }
        }

        var closedDocs = new List<string>();
        foreach (var (docPath, sdoc) in targets)
        {
            try
            {
                client.CloseDocument(sdoc);
            }
            catch (Exception ex)
            {
                warnings.Add("Could not close " + docPath + ": " + ex.Message);
                continue;
            }

            if (client.GetDocumentByPath(docPath) == null)
            {
                closedDocs.Add(docPath);
            }
            else
            {
                warnings.Add("Altium kept document open after CloseDocument: " + docPath);
            }
        }

        ModuleLog.Info("close_documents closed " + closedDocs.Count + " document(s).");

        WriteCloseDocumentsResult(
            json,
            dryRun: false,
            closedDocs,
            alreadyClosed,
            savedDocs,
            discardedDocs,
            warnings);
    }

    // -----------------------------------------------------------------------
    // remove_document
    // -----------------------------------------------------------------------

    private static void RemoveDocument(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        bool closeIfOpen = OptionalBool(input, "close_if_open", true);
        string policy = ProjectLifecycleHelpers.ParseUnsavedChangesPolicy(OptionalString(input, "unsaved_changes"));
        bool dryRun = OptionalBool(input, "dry_run", false);

        IProject project = LiveDesign.RequireOpenProject(projPath);
        projPath = project.DM_ProjectFullPath();

        bool compiling = false;
        try
        {
            compiling = project.DM_InCompilation();
        }
        catch
        {
        }

        if (compiling)
        {
            throw new OperationException(409, "altium_busy", "Cannot remove document from " + projPath + " while Altium is compiling it.");
        }

        bool inProject = project.DM_IndexOfSourceDocument(docPath) >= 0 ||
            LiveDesign.LogicalDocuments(project).Any(d => LiveDesign.SamePath(d.DM_FullPath(), docPath));
        if (!inProject)
        {
            throw OperationException.NotFound(
                "document_not_found",
                docPath + " is not a source document of " + projPath + ". Call list_project_documents for exact paths.");
        }

        try
        {
            IDocument? dmDoc = project.DM_GetDocumentFromPath(docPath);
            if (dmDoc != null && !string.IsNullOrWhiteSpace(dmDoc.DM_FullPath()))
            {
                docPath = dmDoc.DM_FullPath();
            }
        }
        catch
        {
        }

        var warnings = new List<string>();
        IServerDocument? openDoc = null;
        try
        {
            openDoc = client.GetDocumentByPath(docPath);
        }
        catch
        {
        }

        bool wasOpen = openDoc != null;
        bool isDirty = false;
        if (openDoc != null && closeIfOpen)
        {
            RequireCanClose(openDoc, docPath);
            isDirty = IsModifiedSafe(openDoc);
            if (isDirty)
            {
                _ = ProjectLifecycleHelpers.PlanDirtyHandling(new[] { docPath }, policy);
            }
        }
        else if (openDoc != null && !closeIfOpen)
        {
            warnings.Add("Document remains open because close_if_open is false; Altium may move it into Free Documents.");
        }

        if (dryRun)
        {
            WriteRemoveDocumentResult(
                json,
                dryRun: true,
                projPath,
                docPath,
                wasOpen,
                closedDocument: wasOpen && closeIfOpen,
                savedDocument: wasOpen && closeIfOpen && isDirty && policy == ProjectLifecycleHelpers.PolicySave,
                discardedChanges: wasOpen && closeIfOpen && isDirty && policy == ProjectLifecycleHelpers.PolicyDiscard,
                projectModified: true,
                warnings);
            return;
        }

        bool closedDocument = false;
        bool savedDocument = false;
        bool discardedChanges = false;

        // Close editor tab BEFORE DM_RemoveSourceDocument so non-BOM docs do not leak into Free Documents.
        if (openDoc != null && closeIfOpen)
        {
            if (isDirty && policy == ProjectLifecycleHelpers.PolicySave)
            {
                if (!DocumentCreate.TrySaveServerDocument(openDoc, docPath, out string? saveError))
                {
                    throw new OperationException(
                        500,
                        "save_failed",
                        (saveError ?? ("Failed to save " + docPath + ".")) + " Aborted remove_document.");
                }

                savedDocument = true;
            }
            else if (isDirty && policy == ProjectLifecycleHelpers.PolicyDiscard)
            {
                DiscardDocumentChanges(openDoc, docPath);
                discardedChanges = true;
            }

            client.CloseDocument(openDoc);
            closedDocument = client.GetDocumentByPath(docPath) == null;
            if (!closedDocument)
            {
                throw new OperationException(
                    409,
                    "document_cannot_close",
                    "Altium did not close " + docPath + " before removal. Aborted remove_document.");
            }
        }

        project.DM_RemoveSourceDocument(docPath);

        if (project.DM_IndexOfSourceDocument(docPath) >= 0)
        {
            throw new OperationException(
                409,
                "remove_failed",
                "Altium did not remove " + docPath + " from " + projPath + " (the project may be locked, read-only, or managed).");
        }

        bool projectModified = LiveDesign.IsProjectModified(client, project);
        ModuleLog.Info("remove_document detached " + docPath + " from " + projPath + " (closed=" + closedDocument + ").");

        WriteRemoveDocumentResult(
            json,
            dryRun: false,
            projPath,
            docPath,
            wasOpen,
            closedDocument,
            savedDocument,
            discardedChanges,
            projectModified,
            warnings);
    }

    // -----------------------------------------------------------------------
    // open_document
    // -----------------------------------------------------------------------

    private static void OpenDocument(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        bool focus = OptionalBool(input, "focus", true);
        bool allowMba = OptionalBool(input, "allow_multiboard_assembly", false);

        if (ProjectLifecycleHelpers.IsIntLibPath(docPath))
        {
            throw new OperationException(
                400,
                "unsupported_document_kind",
                "Opening .IntLib directly is refused because Altium shows a modal prompt. Use open_component_source with extract_intlib_to instead.");
        }

        if (ProjectLifecycleHelpers.IsProjectFilePath(docPath))
        {
            throw OperationException.BadInput(docPath + " is a project or workspace file; use open_project instead.");
        }

        IServerDocument? existing = null;
        try
        {
            existing = client.GetDocumentByPath(docPath);
        }
        catch
        {
        }

        bool wasAlreadyOpen = existing != null;
        if (!wasAlreadyOpen)
        {
            if (!File.Exists(docPath))
            {
                throw OperationException.NotFound("file_not_found", "There is no file at " + docPath + ".");
            }

            if (ProjectLifecycleHelpers.IsMbaDocPath(docPath) && !allowMba)
            {
                throw new OperationException(
                    409,
                    "mba_not_open",
                    Path.GetFileName(docPath) + " is a closed 3D multi-board assembly (.MbaDoc); opening triggers heavy 3D STEP tessellation on Altium's UI thread. " +
                    "Pass allow_multiboard_assembly: true if you explicitly want Altium to open it, or use headless `x3 inspect mba \"" + docPath + "\" --json`.");
            }
        }

        string kind = ResolveDocumentKind(client, docPath, existing);
        if (string.Equals(kind, "INTLIB", StringComparison.OrdinalIgnoreCase))
        {
            throw new OperationException(
                400,
                "unsupported_document_kind",
                "Opening .IntLib directly is refused because Altium shows a modal prompt.");
        }

        if (!wasAlreadyOpen && !allowMba && MultiBoardObjects.IsMbaKind(kind, docPath))
        {
            throw new OperationException(
                409,
                "mba_not_open",
                Path.GetFileName(docPath) + " is a closed 3D multi-board assembly (.MbaDoc); pass allow_multiboard_assembly: true to explicitly open it.");
        }

        IServerDocument serverDoc = existing ?? client.OpenDocument(kind, docPath) ??
            throw new OperationException(500, "open_failed", "Altium did not open " + docPath + ".");

        bool focused = false;
        if (focus)
        {
            client.ShowDocument(serverDoc);
            focused = true;
        }
        else if (!wasAlreadyOpen)
        {
            client.ShowDocumentDontFocus(serverDoc);
        }

        string actualPath = serverDoc.GetFileName() ?? docPath;
        string actualKind = serverDoc.GetKind() ?? kind;
        string state;
        try
        {
            state = serverDoc.GetModified() ? "modified" : "saved";
        }
        catch
        {
            state = "unknown";
        }

        string owningProject = LiveDesign.FindOwningOpenProjectPath(actualPath);

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.open_document_result");
        json.WriteString("version", "a0");
        json.WriteString("document_path", actualPath);
        json.WriteString("kind", actualKind);
        json.WriteBoolean("was_already_open", wasAlreadyOpen);
        json.WriteBoolean("focused", focused);
        json.WriteString("state", state);
        json.WriteString("project_path", owningProject);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // compile_project
    // -----------------------------------------------------------------------

    private static void CompileProject(JsonElement input, Utf8JsonWriter json)
    {
        string projPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        bool force = OptionalBool(input, "force", true);
        bool includeViolations = OptionalBool(input, "include_violations", true);
        int maxViolations = input.TryGetProperty("max_violations", out JsonElement maxEl) && maxEl.ValueKind == JsonValueKind.Number
            ? maxEl.GetInt32()
            : 200;

        IProject project = LiveDesign.RequireOpenProject(projPath);
        string fullProjectPath = project.DM_ProjectFullPath() ?? projPath;

        if (fullProjectPath.EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(
                "compile_project targets single-board .PrjPcb projects; compiling a .PrjMbd directly can trigger .MbaDoc 3D rebuilds. " +
                "Use get_multiboard_system for live .MbsDoc compilation.");
        }

        bool alreadyCompiling = false;
        try
        {
            alreadyCompiling = project.DM_InCompilation();
        }
        catch
        {
        }

        if (alreadyCompiling)
        {
            throw new OperationException(409, "altium_busy", "Altium is already compiling " + fullProjectPath + ".");
        }

        var warnings = new ReadWarnings();
        string strategy = force ? "force_compile_all" : "compile_smart_quiet";
        var clock = Stopwatch.StartNew();
        bool compiled = LiveCompile.Run(project, strategy, warnings);
        clock.Stop();

        IDocument? flattened = warnings.Try(() => project.DM_DocumentFlattened(), null, "IProject.DM_DocumentFlattened");
        string hierarchyMode = warnings.Try(() => project.DM_HierarchyModeForCompile().ToString(), string.Empty, "DM_HierarchyModeForCompile");
        int logicalCount = warnings.Try(() => project.DM_LogicalDocumentCount(), 0, "DM_LogicalDocumentCount");
        int physicalCount = warnings.Try(() => project.DM_PhysicalDocumentCount(), 0, "DM_PhysicalDocumentCount");
        int flatCompCount = flattened == null ? 0 : warnings.Try(() => flattened.DM_ComponentCount(), 0, "flattened DM_ComponentCount");
        int flatNetCount = flattened == null ? 0 : warnings.Try(() => flattened.DM_NetCount(), 0, "flattened DM_NetCount");

        int totalViolations = warnings.Try(() => project.DM_ViolationCount(), 0, "DM_ViolationCount");
        int nonSuppressedCount = 0;
        int errorCount = 0;
        int warningCount = 0;
        var violationItems = new List<(string Level, string Code, string Description, string DocumentPath)>();

        for (int i = 0; i < totalViolations; i++)
        {
            int captured = i;
            IViolation? v = warnings.Try(() => project.DM_Violations(captured), null, "DM_Violations[" + captured + "]");
            if (v == null)
            {
                continue;
            }

            string level = warnings.Try(() => v.DM_ErrorLevel().ToString(), string.Empty, "IViolation.DM_ErrorLevel");
            bool suppressed = warnings.Try(() => v.DM_IsSuppressed(), false, "IViolation.DM_IsSuppressed");
            if (suppressed)
            {
                continue;
            }

            nonSuppressedCount++;
            (bool isError, bool isWarning) = ProjectLifecycleHelpers.ClassifyViolationLevel(level, suppressed);
            if (isError)
            {
                errorCount++;
            }
            else if (isWarning)
            {
                warningCount++;
            }

            if (includeViolations && violationItems.Count < maxViolations)
            {
                string code = warnings.Try(() => v.DM_ErrorKind().ToString(), string.Empty, "IViolation.DM_ErrorKind");
                string descriptor = warnings.Try(() => v.DM_DescriptorString(), string.Empty, "IViolation.DM_DescriptorString") ?? string.Empty;
                string detail = warnings.Try(() => v.DM_DetailString(), string.Empty, "IViolation.DM_DetailString") ?? string.Empty;
                string description = detail.Length > 0 && !string.Equals(descriptor, detail, StringComparison.Ordinal)
                    ? (descriptor.Length > 0 ? descriptor + " — " + detail : detail)
                    : descriptor;

                string docPath = string.Empty;
                int relCount = warnings.Try(() => v.DM_RelatedObjectCount(), 0, "IViolation.DM_RelatedObjectCount");
                for (int r = 0; r < relCount; r++)
                {
                    int capturedR = r;
                    string candidate = warnings.Try(() => v.DM_RelatedObjects(capturedR)?.DM_OwnerDocumentFullPath() ?? string.Empty, string.Empty, "IDMObject.DM_OwnerDocumentFullPath");
                    if (!string.IsNullOrWhiteSpace(candidate))
                    {
                        docPath = candidate;
                        break;
                    }
                }

                if (string.IsNullOrWhiteSpace(docPath))
                {
                    docPath = warnings.Try(() => v.DM_OwnerDocumentFullPath() ?? string.Empty, string.Empty, "IViolation.DM_OwnerDocumentFullPath") ?? string.Empty;
                }

                violationItems.Add((level, code, description, docPath));
            }
        }

        bool truncated = includeViolations && nonSuppressedCount > violationItems.Count;

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.compile_project_result");
        json.WriteString("version", "a0");
        json.WriteString("project_path", fullProjectPath);
        json.WriteBoolean("compiled", compiled);
        json.WriteBoolean("forced", force);
        json.WriteNumber("seconds", Math.Round(clock.Elapsed.TotalSeconds, 3));
        json.WriteString("hierarchy_mode", hierarchyMode);
        json.WriteNumber("logical_document_count", logicalCount);
        json.WriteNumber("physical_document_count", physicalCount);
        json.WriteBoolean("flattened_available", flattened != null);
        json.WriteNumber("flattened_component_count", flatCompCount);
        json.WriteNumber("flattened_net_count", flatNetCount);
        json.WriteNumber("violation_count", nonSuppressedCount);
        json.WriteNumber("error_count", errorCount);
        json.WriteNumber("warning_count", warningCount);
        json.WriteStartArray("violations");
        foreach (var item in violationItems)
        {
            json.WriteStartObject();
            json.WriteString("level", item.Level);
            json.WriteString("code", item.Code);
            json.WriteString("description", item.Description);
            json.WriteString("document_path", item.DocumentPath);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteBoolean("violations_truncated", truncated);
        json.WriteStartArray("warnings");
        foreach (string w in warnings.Items)
        {
            json.WriteStringValue(w);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // Shared helpers
    // -----------------------------------------------------------------------

    private static List<(string Path, IServerDocument Doc)> CollectOpenProjectChildDocuments(IClient client, IProject project)
    {
        var result = new List<(string Path, IServerDocument Doc)>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        string projKey = LiveDesign.NormalizePathKey(project.DM_ProjectFullPath() ?? string.Empty);

        foreach (IDocument projectDoc in LiveDesign.ProjectDocuments(client, project))
        {
            string docPath = projectDoc.DM_FullPath() ?? string.Empty;
            string key = LiveDesign.NormalizePathKey(docPath);
            if (key.Length == 0 || key.Equals(projKey, StringComparison.OrdinalIgnoreCase) || !seen.Add(key))
            {
                continue;
            }

            IServerDocument? open = null;
            try
            {
                open = client.GetDocumentByPath(docPath);
            }
            catch
            {
            }

            if (open != null)
            {
                result.Add((open.GetFileName() ?? docPath, open));
            }
        }

        foreach (IServerDocument openDoc in LiveDesign.EnumerateOpenServerDocuments(client))
        {
            string docPath;
            try
            {
                docPath = openDoc.GetFileName() ?? string.Empty;
            }
            catch
            {
                continue;
            }

            if (docPath.Length == 0 || !Path.IsPathRooted(docPath))
            {
                continue;
            }

            string key = LiveDesign.NormalizePathKey(docPath);
            if (key.Length == 0 || key.Equals(projKey, StringComparison.OrdinalIgnoreCase) || seen.Contains(key))
            {
                continue;
            }

            int srcIdx = -1;
            try
            {
                srcIdx = project.DM_IndexOfSourceDocument(docPath);
            }
            catch
            {
            }

            if (srcIdx >= 0 && seen.Add(key))
            {
                result.Add((docPath, openDoc));
            }
        }

        return result;
    }

    private static string? FindOwningProjectInList(IReadOnlyList<IProject> projects, string docPath)
    {
        foreach (IProject proj in projects)
        {
            try
            {
                if (Path.IsPathRooted(docPath) && proj.DM_IndexOfSourceDocument(docPath) >= 0)
                {
                    return proj.DM_ProjectFullPath();
                }
            }
            catch
            {
            }

            foreach (IDocument doc in LiveDesign.LogicalDocuments(proj))
            {
                if (LiveDesign.SamePath(doc.DM_FullPath(), docPath))
                {
                    return proj.DM_ProjectFullPath();
                }
            }
        }

        return null;
    }

    private static void RequireCanClose(IServerDocument doc, string path)
    {
        bool canClose = true;
        bool beingClosed = false;
        try
        {
            canClose = doc.GetCanClose();
        }
        catch
        {
        }

        try
        {
            beingClosed = doc.GetBeingClosed();
        }
        catch
        {
        }

        if (!canClose || beingClosed)
        {
            throw new OperationException(409, "document_cannot_close", "Document cannot be closed right now: " + path + ".");
        }
    }

    private static bool IsModifiedSafe(IServerDocument doc)
    {
        try
        {
            return doc.GetModified();
        }
        catch
        {
            return false;
        }
    }

    /// <summary>
    /// Clears unsaved edits on <paramref name="doc"/> before closing so Altium neither pops
    /// a save prompt nor retains discarded edits in a cached server document buffer.
    /// </summary>
    private static void DiscardDocumentChanges(IServerDocument doc, string path)
    {
        try
        {
            doc.SetModified(false);
        }
        catch (Exception ex)
        {
            throw new OperationException(
                500,
                "discard_failed",
                "Could not clear modified flag on " + path + ": " + ex.Message);
        }

        if (!ProjectLifecycleHelpers.IsProjectFilePath(path) && File.Exists(path))
        {
            bool canReload = false;
            try
            {
                canReload = doc.SupportsReload();
            }
            catch
            {
            }

            if (canReload)
            {
                try
                {
                    PanelFocusGuard.Preserve(() =>
                    {
                        doc.DoFileLoad();
                        doc.UpdateModifiedDate();
                        doc.SetModified(false);
                    });
                }
                catch (Exception ex)
                {
                    ModuleLog.Info("DiscardDocumentChanges reload skipped for " + path + ": " + ex.Message);
                    try { doc.SetModified(false); } catch { }
                }
            }
        }
    }

    private static string ResolveDocumentKind(IClient client, string docPath, IServerDocument? existing)
    {
        if (existing != null)
        {
            try
            {
                string? k = existing.GetKind();
                if (!string.IsNullOrWhiteSpace(k))
                {
                    return k!;
                }
            }
            catch
            {
            }
        }

        try
        {
            IDocument? projDoc = LiveDesign.FindProjectDocument(docPath);
            string? k = projDoc?.DM_DocumentKind();
            if (!string.IsNullOrWhiteSpace(k))
            {
                return k!;
            }
        }
        catch
        {
        }

        try
        {
            string? k = client.GetDocumentKindFromDocumentPath(docPath);
            if (!string.IsNullOrWhiteSpace(k))
            {
                return k!;
            }
        }
        catch
        {
        }

        try
        {
            string? k = LiveDesign.Workspace.DM_GetDocumentKindFromFullPath(docPath, false);
            if (!string.IsNullOrWhiteSpace(k))
            {
                return k!;
            }
        }
        catch
        {
        }

        return ProjectLifecycleHelpers.InferDocumentKindFromExtension(docPath);
    }

    private static void WriteCloseProjectResult(
        Utf8JsonWriter json,
        bool dryRun,
        IReadOnlyList<string> closedProjects,
        IReadOnlyList<string> closedDocuments,
        IReadOnlyList<string> savedDocuments,
        IReadOnlyList<string> discardedDocuments,
        string focusedProjectPath,
        IReadOnlyList<string> warnings)
    {
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.close_project_result");
        json.WriteString("version", "a0");
        json.WriteBoolean("dry_run", dryRun);
        WriteStringArray(json, "closed_projects", closedProjects);
        WriteStringArray(json, "closed_documents", closedDocuments);
        WriteStringArray(json, "saved_documents", savedDocuments);
        WriteStringArray(json, "discarded_documents", discardedDocuments);
        json.WriteString("focused_project_path", focusedProjectPath);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static void WriteCloseDocumentsResult(
        Utf8JsonWriter json,
        bool dryRun,
        IReadOnlyList<string> closedDocuments,
        IReadOnlyList<string> alreadyClosed,
        IReadOnlyList<string> savedDocuments,
        IReadOnlyList<string> discardedDocuments,
        IReadOnlyList<string> warnings)
    {
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.close_documents_result");
        json.WriteString("version", "a0");
        json.WriteBoolean("dry_run", dryRun);
        WriteStringArray(json, "closed_documents", closedDocuments);
        WriteStringArray(json, "already_closed", alreadyClosed);
        WriteStringArray(json, "saved_documents", savedDocuments);
        WriteStringArray(json, "discarded_documents", discardedDocuments);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static void WriteRemoveDocumentResult(
        Utf8JsonWriter json,
        bool dryRun,
        string projectPath,
        string documentPath,
        bool wasOpen,
        bool closedDocument,
        bool savedDocument,
        bool discardedChanges,
        bool projectModified,
        IReadOnlyList<string> warnings)
    {
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.remove_document_result");
        json.WriteString("version", "a0");
        json.WriteBoolean("dry_run", dryRun);
        json.WriteString("project_path", projectPath);
        json.WriteString("document_path", documentPath);
        json.WriteBoolean("was_open", wasOpen);
        json.WriteBoolean("closed_document", closedDocument);
        json.WriteBoolean("saved_document", savedDocument);
        json.WriteBoolean("discarded_changes", discardedChanges);
        json.WriteBoolean("project_modified", projectModified);
        json.WriteBoolean("file_deleted_on_disk", false);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static void WriteStringArray(Utf8JsonWriter json, string name, IReadOnlyList<string> values)
    {
        json.WriteStartArray(name);
        foreach (string v in values)
        {
            json.WriteStringValue(v);
        }

        json.WriteEndArray();
    }

    private static string OptionalString(JsonElement input, string name) =>
        input.TryGetProperty(name, out JsonElement value) && value.ValueKind == JsonValueKind.String
            ? (value.GetString() ?? string.Empty).Trim()
            : string.Empty;

    private static bool OptionalBool(JsonElement input, string name, bool defaultValue) =>
        input.TryGetProperty(name, out JsonElement value) && (value.ValueKind == JsonValueKind.True || value.ValueKind == JsonValueKind.False)
            ? value.GetBoolean()
            : defaultValue;
}
