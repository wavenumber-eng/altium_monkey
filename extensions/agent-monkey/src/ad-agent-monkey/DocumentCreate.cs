#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_Workspace;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>create_document: a new, empty sheet in an open project, in memory until saved. Runs on Altium's UI thread.</summary>
internal static class DocumentCreate
{
    /// <summary>What Altium's compile makes of a sheet outside the hierarchy, measured on hierarchical and flat projects.</summary>
    internal const string CompileWarning =
        "Altium compiles the new sheet with the project. Components and nets do not change, but a hierarchical project now reports " +
        "\"Multiple top-level documents\" (an Error unless the project's error reporting says otherwise), and a flat project lists " +
        "the sheet as a physical document with no components.";

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["create_document"] = (input, json) => Create(client, input, json);
        operations["add_document"] = (input, json) => AddExisting(client, input, json);
        operations["create_project"] = (input, json) => CreateProject(client, input, json);
        operations["save_documents"] = (input, json) => SaveDocuments(client, input, json);
    }

    private static void Create(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        bool dryRun = input.TryGetProperty("dry_run", out JsonElement dry) && dry.GetBoolean();
        string fileName = input.GetProperty("file_name").GetString() ?? string.Empty;
        string kind = input.TryGetProperty("kind", out JsonElement kindValue) && kindValue.ValueKind == JsonValueKind.String
            ? kindValue.GetString() ?? "sheet"
            : "sheet";
        var problems = new List<string>();
        CheckFileName(fileName, kind, problems);
        if (problems.Count > 0)
        {
            throw OperationException.BadInput(SchEdit.Describe(problems));
        }

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();
        string path = Path.Combine(Path.GetDirectoryName(projectPath)!, fileName);
        Check(client, project, path, fileName, problems);
        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        if (!dryRun)
        {
            IServerDocument server = kind switch
            {
                "schlib" => NewSchLib(client, project, path),
                "pcblib" => NewPcbLib(client, project, path),
                "board" => NewBoard(client, project, path),
                "mbs" => NewMultiBoardDoc(client, project, path, "SdDoc", "MultiBoardSchematic"),
                "mba" => NewMultiBoardDoc(client, project, path, "MultiBoardAssembly", "MBA"),
                _ => NewSheet(client, project, path),
            };
            server.SetModified(true);
            ModuleLog.Info("create_document (" + kind + ") added " + path + " to " + projectPath);
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.document_receipt");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("document_path", path);
        json.WriteString("kind", kind);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("project_modified", project.DM_ServerDocument()?.GetModified() ?? client.GetDocumentByPath(projectPath)?.GetModified() ?? false);
        json.WriteStartArray("warnings");
        if (kind == "sheet")
        {
            json.WriteStringValue(CompileWarning);
        }
        else if (kind == "schlib")
        {
            json.WriteStringValue("Altium initializes a new .SchLib with a blank Component_1 placeholder; creating your first symbol with create_objects replaces it automatically if still empty.");
        }
        else if (kind == "pcblib")
        {
            json.WriteStringValue("Altium initializes a new .PcbLib with a blank PCBCOMPONENT_1 placeholder; creating your first footprint with create_objects replaces it automatically if still empty.");
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static void AddExisting(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string documentPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        bool dryRun = input.TryGetProperty("dry_run", out JsonElement dry) && dry.GetBoolean();
        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();

        string ext = Path.GetExtension(documentPath);
        string? kind = ext.ToUpperInvariant() switch
        {
            ".SCHDOC" => "sheet",
            ".SCHLIB" => "schlib",
            ".PCBLIB" => "pcblib",
            ".PCBDOC" => "board",
            ".MBSDOC" => "mbs",
            ".MBADOC" => "mba",
            _ => null,
        };
        var problems = new List<string>();
        if (kind == null)
        {
            problems.Add("document_path must end in .SchDoc, .SchLib, .PcbLib, .PcbDoc, .MbsDoc, or .MbaDoc.");
        }

        if (!File.Exists(documentPath))
        {
            problems.Add("The file " + documentPath + " does not exist on disk.");
        }

        bool alreadyAttached = project.DM_IndexOfSourceDocument(documentPath) >= 0 ||
            LiveDesign.LogicalDocuments(project).Any(doc => LiveDesign.SamePath(doc.DM_FullPath(), documentPath));
        if (alreadyAttached)
        {
            problems.Add("The project already contains " + documentPath + ".");
        }

        IServerDocument? openEditor = client.GetDocumentByPath(documentPath);
        if (openEditor != null && openEditor.GetModified())
        {
            problems.Add(documentPath + " is currently open with unsaved edits; save or close it before attaching.");
        }

        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        if (!dryRun)
        {
            project.DM_AddSourceDocument(documentPath);
            if (project.DM_IndexOfSourceDocument(documentPath) < 0)
            {
                throw new OperationException(500, "add_failed", "Altium did not attach " + documentPath + " to " + projectPath + ".");
            }

            ModuleLog.Info("add_document attached " + documentPath + " to " + projectPath);
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.document_receipt");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("document_path", documentPath);
        json.WriteString("kind", kind!);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("project_modified", project.DM_ServerDocument()?.GetModified() ?? client.GetDocumentByPath(projectPath)?.GetModified() ?? false);
        json.WriteStartArray("warnings");
        if (kind == "sheet")
        {
            json.WriteStringValue(CompileWarning);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static void CheckFileName(string fileName, string kind, List<string> problems)
    {
        string expectedExt = kind switch
        {
            "sheet" => ".SchDoc",
            "schlib" => ".SchLib",
            "pcblib" => ".PcbLib",
            "board" => ".PcbDoc",
            "mbs" => ".MbsDoc",
            "mba" => ".MbaDoc",
            _ => string.Empty,
        };
        if (expectedExt.Length == 0)
        {
            problems.Add("kind must be sheet, schlib, pcblib, board, mbs, or mba.");
            return;
        }

        if (!fileName.EndsWith(expectedExt, StringComparison.OrdinalIgnoreCase) || fileName.Length <= expectedExt.Length)
        {
            string example = kind switch
            {
                "schlib" => "Project.SchLib.",
                "pcblib" => "Project.PcbLib.",
                "board" => "Main.PcbDoc.",
                "mbs" => "System.MbsDoc.",
                "mba" => "Assembly.MbaDoc.",
                _ => "Review notes.SchDoc.",
            };
            problems.Add("file_name must end in " + expectedExt + ", for example " + example);
        }

        if (fileName.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || fileName.Trim() != fileName || fileName.StartsWith(".", StringComparison.Ordinal))
        {
            problems.Add("file_name must be a plain file name, with no folder, no characters Windows refuses in file names, and no leading or trailing spaces.");
        }
    }

    private static void Check(IClient client, IProject project, string path, string fileName, List<string> problems)
    {
        if (File.Exists(path) || Directory.Exists(path))
        {
            problems.Add("The project's folder already has a file named " + fileName + ".");
        }

        if (LiveDesign.LogicalDocuments(project).Concat(PhysicalDocuments(project)).Any(document =>
            string.Equals(Path.GetFileName(document.DM_FullPath()), fileName, StringComparison.OrdinalIgnoreCase)) ||
            project.DM_IndexOfSourceDocument(path) >= 0)
        {
            problems.Add("The project already has a document named " + fileName + ".");
        }

        if (client.GetDocumentByPath(path) != null)
        {
            problems.Add("Altium already has a document open at " + path + ".");
        }
    }

    private static IEnumerable<IDocument> PhysicalDocuments(IProject project)
    {
        int count = project.DM_PhysicalDocumentCount();
        for (int index = 0; index < count; index++)
        {
            IDocument document = project.DM_PhysicalDocuments(index);
            if (document != null)
            {
                yield return document;
            }
        }
    }

    /// <summary>Creates the sheet in memory at <paramref name="path"/> and adds it to the project; takes it out again on failure.</summary>
    private static IServerDocument NewSheet(IClient client, IProject project, string path)
    {
        // Altium's own projects create a new library this way (Project.CreateOrOpenVariantSchLibrary).
        IServerDocument server = client.OpenNewDocument("SCH", path, path, false) ??
            throw new OperationException(500, "create_failed", "Altium did not create a new schematic.");
        try
        {
            if (!LiveDesign.SamePath(server.GetFileName(), path))
            {
                server.SetFileName(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                project.DM_AddSourceDocument(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                throw new OperationException(500, "create_failed", "Altium did not add " + path + " to the project.");
            }

            _ = LiveDesign.SchServer.GetSchDocumentByPath(path) ??
                throw new OperationException(500, "create_failed", "Altium created " + path + " but has no schematic for it.");
            return server;
        }
        catch (Exception)
        {
            DiscardNew(client, project, path, server);
            throw;
        }
    }

    /// <summary>Creates a new .SchLib in memory at <paramref name="path"/> and adds it to the project; removes it on failure.</summary>
    private static IServerDocument NewSchLib(IClient client, IProject project, string path)
    {
        IServerDocument server = client.OpenNewDocument("SCHLIB", path, path, false) ??
            throw new OperationException(500, "create_failed", "Altium did not create a new schematic library.");
        try
        {
            if (!LiveDesign.SamePath(server.GetFileName(), path))
            {
                server.SetFileName(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                project.DM_AddSourceDocument(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                throw new OperationException(500, "create_failed", "Altium did not add " + path + " to the project.");
            }

            if (LiveDesign.SchServer.GetSchDocumentByPath(path) is not ISch_Lib)
            {
                throw new OperationException(500, "create_failed", "Altium created " + path + " but has no schematic library for it.");
            }

            return server;
        }
        catch (Exception)
        {
            DiscardNew(client, project, path, server);
            throw;
        }
    }

    /// <summary>Creates a new .PcbLib in memory at <paramref name="path"/> and adds it to the project; removes it on failure.</summary>
    private static IServerDocument NewPcbLib(IClient client, IProject project, string path)
    {
        IServerDocument server = client.OpenNewDocument("PCBLIB", path, path, false) ??
            throw new OperationException(500, "create_failed", "Altium did not create a new footprint library.");
        try
        {
            if (!LiveDesign.SamePath(server.GetFileName(), path))
            {
                server.SetFileName(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                project.DM_AddSourceDocument(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                throw new OperationException(500, "create_failed", "Altium did not add " + path + " to the project.");
            }

            if (PCB.GlobalVars.PCBServer?.GetPCBLibraryByPath(path) == null)
            {
                throw new OperationException(500, "create_failed", "Altium created " + path + " but has no footprint library for it.");
            }

            return server;
        }
        catch (Exception)
        {
            DiscardNew(client, project, path, server);
            throw;
        }
    }

    /// <summary>Creates a new .PcbDoc in memory at <paramref name="path"/> and adds it to the project; removes it on failure.</summary>
    private static IServerDocument NewBoard(IClient client, IProject project, string path)
    {
        IServerDocument server = client.OpenNewDocument("PCB", path, path, false) ??
            throw new OperationException(500, "create_failed", "Altium did not create a new board.");
        try
        {
            if (!LiveDesign.SamePath(server.GetFileName(), path))
            {
                server.SetFileName(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                project.DM_AddSourceDocument(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                throw new OperationException(500, "create_failed", "Altium did not add " + path + " to the project.");
            }

            if (PCB.GlobalVars.PCBServer?.GetPCBBoardByPath(path) == null)
            {
                throw new OperationException(500, "create_failed", "Altium created " + path + " but has no board for it.");
            }

            return server;
        }
        catch (Exception)
        {
            DiscardNew(client, project, path, server);
            throw;
        }
    }

    private static IServerDocument NewMultiBoardDoc(IClient client, IProject project, string path, string primaryKind, string fallbackKind)
    {
        IServerDocument server = client.OpenNewDocument(primaryKind, path, path, false)
            ?? client.OpenNewDocument(fallbackKind, path, path, false)
            ?? throw new OperationException(500, "create_failed", "Altium did not create a new " + primaryKind + " document.");
        try
        {
            if (!LiveDesign.SamePath(server.GetFileName(), path))
            {
                server.SetFileName(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                project.DM_AddSourceDocument(path);
            }

            if (project.DM_IndexOfSourceDocument(path) < 0)
            {
                throw new OperationException(500, "create_failed", "Altium did not add " + path + " to the project.");
            }

            return server;
        }
        catch (Exception)
        {
            DiscardNew(client, project, path, server);
            throw;
        }
    }

    private static void CreateProject(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string folderPath = ReadOperations.RequireAbsolutePath(input, "folder_path");
        string fileName = (input.GetProperty("file_name").GetString() ?? string.Empty).Trim();
        string kind = input.TryGetProperty("kind", out JsonElement kindEl) && kindEl.ValueKind == JsonValueKind.String
            ? kindEl.GetString() ?? "pcb_project"
            : "pcb_project";
        bool dryRun = input.TryGetProperty("dry_run", out JsonElement dryEl) && dryEl.GetBoolean();

        string expectedExt = kind == "multiboard_project" ? ".PrjMbd" : ".PrjPcb";
        var problems = new List<string>();
        if (fileName.Length == 0 ||
            fileName.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
            fileName.Contains('\\') || fileName.Contains('/') ||
            fileName == "." || fileName == "..")
        {
            problems.Add("file_name must be a plain file name without path separators.");
        }
        else if (!fileName.EndsWith(expectedExt, StringComparison.OrdinalIgnoreCase))
        {
            problems.Add("file_name must end with " + expectedExt + " for kind \"" + kind + "\".");
        }

        if (problems.Count > 0)
        {
            throw OperationException.BadInput(SchEdit.Describe(problems));
        }

        string projectPath = Path.Combine(folderPath, fileName);
        if (File.Exists(projectPath))
        {
            throw new OperationException(409, "file_exists", "A project file already exists at " + projectPath + ".");
        }

        IWorkspace workspace = LiveDesign.Workspace;
        if (LiveDesign.FindOpenProject(projectPath) != null)
        {
            throw new OperationException(409, "file_exists", "A project is already open at " + projectPath + ".");
        }

        var warnings = new List<string>();
        if (!dryRun)
        {
            Directory.CreateDirectory(folderPath);
            string content = kind == "multiboard_project"
                ? "[Design]\r\nVersion=1.0\r\nProjectVariant=0\r\n"
                : "[Design]\r\nVersion=1.0\r\nHierarchyMode=0\r\nChannelRoomNamingStyle=0\r\nReleasesFolder=\r\nChannelDesignatorFormatString=$Component_$RoomName\r\nChannelRoomLevelSeperator=_\r\nOutputPath=Project Outputs for " + Path.GetFileNameWithoutExtension(fileName) + "\r\n";
            File.WriteAllText(projectPath, content, new System.Text.UTF8Encoding(encoderShouldEmitUTF8Identifier: false));

            IProject? opened = workspace.DM_OpenProject(projectPath, true) ?? LiveDesign.FindOpenProject(projectPath);
            if (opened == null)
            {
                throw new OperationException(500, "create_failed", "Altium did not open newly created project " + projectPath + ".");
            }

            ModuleLog.Info("create_project (" + kind + ") created and opened " + projectPath);
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.create_project_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("kind", kind);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            json.WriteStringValue(w);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    internal static bool TrySaveServerDocument(IServerDocument doc, string path, out string? error)
    {
        error = null;
        try
        {
            if (string.IsNullOrWhiteSpace(path) || !Path.IsPathFullyQualified(path))
            {
                error = "Refused to save untitled or unrooted document \"" + path + "\" because saving it would trigger Altium's modal Save As dialog.";
                return false;
            }

            string docFileName = doc.GetFileName() ?? string.Empty;
            if (string.IsNullOrWhiteSpace(docFileName) || !Path.IsPathFullyQualified(docFileName))
            {
                error = "Refused to save document \"" + path + "\" because Altium reports an untitled or unrooted file name (\"" + docFileName + "\"), which would trigger a modal Save As dialog.";
                return false;
            }

            string ext = Path.GetExtension(path);
            string saveKind = ext.Equals(".PcbDoc", StringComparison.OrdinalIgnoreCase) || ext.Equals(".PcbLib", StringComparison.OrdinalIgnoreCase)
                ? "Binary"
                : string.Empty;
            bool ok = doc.DoSafeFileSave(saveKind) || doc.DoFileSave(saveKind);
            if (!ok)
            {
                error = "Altium did not save " + path + ".";
                return false;
            }

            if (doc.GetModified())
            {
                error = "Altium reported saving " + path + " but the document is still marked modified.";
                return false;
            }

            return true;
        }
        catch (Exception ex)
        {
            error = "Failed to save " + path + ": " + ex.Message;
            return false;
        }
    }

    private static void CollectProjectSaveTargets(
        IClient client,
        IProject project,
        bool includeProject,
        HashSet<string> seen,
        List<(string Path, IServerDocument? ServerDoc)> targets)
    {
        string fullProjPath = project.DM_ProjectFullPath();
        foreach (IDocument projectDoc in LiveDesign.ProjectDocuments(client, project))
        {
            string docPath = projectDoc.DM_FullPath() ?? string.Empty;
            string key = LiveDesign.NormalizePathKey(docPath);
            if (key.Length == 0 || !seen.Add(key))
            {
                continue;
            }

            IServerDocument? doc = client.GetDocumentByPath(docPath);
            if (doc != null)
            {
                targets.Add((docPath, doc));
            }
        }

        // Also include any open in-memory source document whose DM_GetDocumentFromPath has not populated yet.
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

            int srcIdx;
            try
            {
                srcIdx = project.DM_IndexOfSourceDocument(docPath);
            }
            catch
            {
                continue;
            }

            string key = LiveDesign.NormalizePathKey(docPath);
            if (srcIdx >= 0 && key.Length > 0 && seen.Add(key))
            {
                targets.Add((docPath, openDoc));
            }
        }

        string projKey = LiveDesign.NormalizePathKey(fullProjPath);
        if (includeProject && projKey.Length > 0 && seen.Add(projKey))
        {
            IServerDocument? projDoc = LiveDesign.ProjectServerDocument(client, project);
            if (projDoc != null)
            {
                targets.Add((fullProjPath, projDoc));
            }
        }
    }

    private static void SaveDocuments(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        bool dryRun = input.TryGetProperty("dry_run", out JsonElement dryEl) && dryEl.GetBoolean();
        bool includeProject = !input.TryGetProperty("include_project", out JsonElement incEl) || incEl.GetBoolean();
        bool allOpen = input.TryGetProperty("all_open", out JsonElement allEl) && allEl.GetBoolean();
        var targets = new List<(string Path, IServerDocument? ServerDoc)>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var warnings = new List<string>();

        bool hasPaths = input.TryGetProperty("document_paths", out JsonElement pathsEl) && pathsEl.ValueKind == JsonValueKind.Array && pathsEl.GetArrayLength() > 0;
        bool hasProject = input.TryGetProperty("project_path", out JsonElement projEl) && projEl.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(projEl.GetString());
        ProjectLifecycleHelpers.ValidateSaveDocumentsSelectors(hasPaths, hasProject, allOpen);

        if (allOpen)
        {
            foreach (IProject project in LiveDesign.OpenProjects().OrderBy(p => p.DM_ProjectFullPath(), StringComparer.OrdinalIgnoreCase))
            {
                CollectProjectSaveTargets(client, project, includeProject, seen, targets);
            }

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
                if (key.Length > 0 && seen.Add(key))
                {
                    targets.Add((docPath, freeDoc));
                }
            }
        }

        if (hasPaths)
        {
            foreach (JsonElement item in pathsEl.EnumerateArray())
            {
                string raw = item.GetString() ?? string.Empty;
                if (!ReadOperations.TryNormalizeAbsolutePath(raw, out string full))
                {
                    throw OperationException.BadInput("Each document_paths entry must be an absolute path: " + raw);
                }

                if (seen.Add(LiveDesign.NormalizePathKey(full)))
                {
                    IServerDocument? doc = client.GetDocumentByPath(full);
                    if (doc == null && LiveDesign.FindOpenProject(full) is IProject prj)
                    {
                        doc = prj.DM_ServerDocument();
                    }

                    if (doc == null)
                    {
                        throw OperationException.NotFound("document_not_found", "Document is not open in Altium: " + full);
                    }

                    targets.Add((full, doc));
                }
            }
        }

        if (hasProject)
        {
            string projPath = ReadOperations.RequireAbsolutePath(input, "project_path");
            IProject project = LiveDesign.RequireOpenProject(projPath);
            CollectProjectSaveTargets(client, project, includeProject, seen, targets);
        }

        var saved = new List<string>();
        var skipped = new List<string>();

        foreach (var (path, doc) in targets)
        {
            if (doc == null)
            {
                continue;
            }

            bool modified = doc.GetModified();
            if (!modified && File.Exists(path))
            {
                skipped.Add(path);
                continue;
            }

            if (dryRun)
            {
                saved.Add(path);
                continue;
            }

            if (!TrySaveServerDocument(doc, path, out string? saveError))
            {
                warnings.Add(saveError ?? ("Altium did not save " + path + "."));
            }
            else
            {
                saved.Add(path);
                ModuleLog.Info("save_documents saved " + path);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.save_documents_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteStartArray("saved");
        foreach (string s in saved)
        {
            json.WriteStringValue(s);
        }

        json.WriteEndArray();
        json.WriteStartArray("skipped_unmodified");
        foreach (string s in skipped)
        {
            json.WriteStringValue(s);
        }

        json.WriteEndArray();
        json.WriteBoolean("dry_run", dryRun);
        json.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            json.WriteStringValue(w);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static void DiscardNew(IClient client, IProject project, string path, IServerDocument server)
    {
        try
        {
            if (project.DM_IndexOfSourceDocument(path) >= 0)
            {
                project.DM_RemoveSourceDocument(path);
            }

            server.SetModified(false);
            client.CloseDocument(server);
        }
        catch (Exception exception)
        {
            ModuleLog.Info("create_document could not discard " + path + ": " + exception.Message);
        }
    }
}
