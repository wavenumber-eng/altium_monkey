#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using AgentMonkey.Core.Operations;
using DXP;
using RT_ClientServerInterface;
using RT_Workspace;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>Collects problems reading single objects or fields, so one bad object does not fail a whole call.</summary>
internal sealed class ReadWarnings
{
    private const int MaximumWarnings = 50;
    private readonly List<string> items = new List<string>();
    private int dropped;

    internal IReadOnlyList<string> Items => dropped == 0 ? items : new List<string>(items) { dropped + " more warnings were dropped." };

    internal T Try<T>(Func<T> read, T fallback, string what)
    {
        try
        {
            return read();
        }
        catch (Exception exception)
        {
            Add(what + ": " + exception.Message);
            return fallback;
        }
    }

    internal void Add(string warning)
    {
        if (items.Count < MaximumWarnings)
        {
            items.Add(warning);
        }
        else
        {
            dropped++;
        }
    }
}

/// <summary>Finds projects and documents in the live session. Call only on the UI thread.</summary>
internal sealed class LiveDesign
{
    private const string FreeDocuments = "Free Documents";

    internal LiveDesign(IClient client)
    {
        Client = client;
    }

    internal IClient Client { get; }

    internal static IWorkspace Workspace =>
        GlobalVars.DXPWorkSpace as IWorkspace ?? throw new OperationException(503, "altium_not_ready", "Altium's workspace is not available yet.");

    internal static ISch_ServerInterface SchServer =>
        SCH.GlobalVars.SchServer ?? throw new OperationException(503, "altium_not_ready", "Altium's schematic server is not available.");

    internal static bool SamePath(string? left, string? right)
    {
        if (string.IsNullOrWhiteSpace(left) || string.IsNullOrWhiteSpace(right))
        {
            return false;
        }

        try
        {
            return string.Equals(
                Path.GetFullPath(ReadOperations.LongPath(left)),
                Path.GetFullPath(ReadOperations.LongPath(right)),
                StringComparison.OrdinalIgnoreCase);
        }
        catch (Exception exception) when (exception is ArgumentException or NotSupportedException or PathTooLongException)
        {
            return string.Equals(left, right, StringComparison.OrdinalIgnoreCase);
        }
    }

    /// <summary>Projects open in Altium, without the Free Documents pseudo-project.</summary>
    internal static List<IProject> OpenProjects()
    {
        IWorkspace workspace = Workspace;
        var projects = new List<IProject>();
        int count = workspace.DM_ProjectCount();
        for (int index = 0; index < count; index++)
        {
            IProject project = workspace.DM_Projects(index);
            string path = project?.DM_ProjectFullPath() ?? string.Empty;
            if (project != null && Path.IsPathRooted(path) &&
                !string.Equals(Path.GetFileName(path), FreeDocuments, StringComparison.OrdinalIgnoreCase))
            {
                projects.Add(project);
            }
        }

        return projects;
    }

    internal static string FocusedProjectPath()
    {
        string path = Workspace.DM_FocusedProject()?.DM_ProjectFullPath() ?? string.Empty;
        return Path.IsPathRooted(path) && !string.Equals(Path.GetFileName(path), FreeDocuments, StringComparison.OrdinalIgnoreCase)
            ? path
            : string.Empty;
    }

    internal static IProject? FindOpenProject(string projectPath)
    {
        foreach (IProject project in OpenProjects())
        {
            if (SamePath(project.DM_ProjectFullPath(), projectPath))
            {
                return project;
            }
        }

        return null;
    }

    /// <summary>Finds an open project by exact path, trailing relative path, or file name (e.g. <c>Board.PrjPcb</c>).</summary>
    internal static IProject? FindOpenProjectByNameOrPath(string projectPathOrName)
    {
        string target = (projectPathOrName ?? string.Empty).Trim();
        if (target.Length == 0)
        {
            return null;
        }

        if (FindOpenProject(target) is IProject exact)
        {
            return exact;
        }

        string normalizedSuffix = target.Replace('/', '\\').TrimStart('\\');
        string fileNameOnly = Path.GetFileName(normalizedSuffix);
        IProject? fileMatch = null;
        foreach (IProject project in OpenProjects())
        {
            string full = project.DM_ProjectFullPath() ?? string.Empty;
            if (full.Length == 0)
            {
                continue;
            }

            if (full.EndsWith("\\" + normalizedSuffix, StringComparison.OrdinalIgnoreCase))
            {
                return project;
            }

            if (fileMatch == null &&
                string.Equals(Path.GetFileName(full), fileNameOnly, StringComparison.OrdinalIgnoreCase))
            {
                fileMatch = project;
            }
        }

        return fileMatch;
    }

    internal static IProject RequireOpenProject(string projectPath) =>
        FindOpenProject(projectPath) ?? throw OperationException.NotFound(
            "project_not_open",
            "No open project has the path " + projectPath + ". Call list_projects, or open_project first.");

    internal static IServerDocument? ProjectServerDocument(IClient client, IProject project)
    {
        try
        {
            IServerDocument? serverDoc = project.DM_ServerDocument();
            if (serverDoc != null)
            {
                return serverDoc;
            }
        }
        catch
        {
        }

        string path = project.DM_ProjectFullPath() ?? string.Empty;
        if (path.Length == 0)
        {
            return null;
        }

        try
        {
            return client.GetDocumentByPath(path);
        }
        catch
        {
            return null;
        }
    }

    internal static bool IsProjectModified(IClient client, IProject project)
    {
        try
        {
            return ProjectServerDocument(client, project)?.GetModified() ?? false;
        }
        catch
        {
            return false;
        }
    }

    internal static bool ProjectNeedsCompile(IProject project)
    {
        try
        {
            return project.DM_NeedsCompile();
        }
        catch
        {
            return false;
        }
    }

    internal static string WorkspacePath()
    {
        try
        {
            string path = Workspace.DM_WorkspaceFullPath() ?? string.Empty;
            return Path.IsPathRooted(path) ? path : string.Empty;
        }
        catch
        {
            return string.Empty;
        }
    }

    internal static string FindOwningOpenProjectPath(string documentPath)
    {
        if (string.IsNullOrWhiteSpace(documentPath))
        {
            return string.Empty;
        }

        foreach (IProject project in OpenProjects())
        {
            try
            {
                if (Path.IsPathRooted(documentPath) && project.DM_IndexOfSourceDocument(documentPath) >= 0)
                {
                    return project.DM_ProjectFullPath() ?? string.Empty;
                }
            }
            catch
            {
            }

            foreach (IDocument doc in LogicalDocuments(project))
            {
                if (SamePath(doc.DM_FullPath(), documentPath))
                {
                    return project.DM_ProjectFullPath() ?? string.Empty;
                }
            }
        }

        return string.Empty;
    }

    /// <summary>
    /// Enumerates currently open standalone Free Documents (not owned by any open project).
    /// Excludes project files, workspace files, and internal non-file views.
    /// </summary>
    internal static List<IServerDocument> EnumerateOpenFreeDocuments(IClient client)
    {
        var result = new List<IServerDocument>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        var ownedProjectPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var openProjects = OpenProjects();
        foreach (IProject project in openProjects)
        {
            string pKey = NormalizePathKey(project.DM_ProjectFullPath() ?? string.Empty);
            if (pKey.Length > 0)
            {
                ownedProjectPaths.Add(pKey);
            }
        }

        string wsPath = NormalizePathKey(WorkspacePath());
        if (wsPath.Length > 0)
        {
            ownedProjectPaths.Add(wsPath);
        }

        bool IsOwnedByAnyProject(string docPath)
        {
            string key = NormalizePathKey(docPath);
            if (key.Length == 0 || ownedProjectPaths.Contains(key))
            {
                return true;
            }

            if (ProjectLifecycleHelpers.IsProjectFilePath(docPath))
            {
                return true;
            }

            foreach (IProject project in openProjects)
            {
                try
                {
                    if (Path.IsPathRooted(docPath) && project.DM_IndexOfSourceDocument(docPath) >= 0)
                    {
                        return true;
                    }
                }
                catch
                {
                }

                foreach (IDocument doc in LogicalDocuments(project))
                {
                    if (SamePath(doc.DM_FullPath(), docPath))
                    {
                        return true;
                    }
                }
            }

            return false;
        }

        // First inspect Altium's Free Documents pseudo-project.
        try
        {
            IProject? freeProj = Workspace.DM_FreeDocumentsProject();
            if (freeProj != null)
            {
                foreach (IDocument doc in LogicalDocuments(freeProj))
                {
                    string docPath = doc.DM_FullPath() ?? string.Empty;
                    if (docPath.Length == 0 || !Path.IsPathRooted(docPath) || IsOwnedByAnyProject(docPath))
                    {
                        continue;
                    }

                    IServerDocument? serverDoc = null;
                    try
                    {
                        serverDoc = client.GetDocumentByPath(docPath);
                    }
                    catch
                    {
                    }

                    if (serverDoc != null)
                    {
                        string serverDocPath;
                        try
                        {
                            serverDocPath = serverDoc.GetFileName() ?? string.Empty;
                        }
                        catch
                        {
                            continue;
                        }

                        if (serverDocPath.Length == 0 || !Path.IsPathRooted(serverDocPath))
                        {
                            continue;
                        }

                        string key = NormalizePathKey(serverDocPath);
                        if (key.Length > 0 && seen.Add(key))
                        {
                            result.Add(serverDoc);
                        }
                    }
                }
            }
        }
        catch
        {
        }

        // Also catch any open file-backed server document not owned by any open project.
        foreach (IServerDocument serverDoc in EnumerateOpenServerDocuments(client))
        {
            string docPath;
            try
            {
                docPath = serverDoc.GetFileName() ?? string.Empty;
            }
            catch
            {
                continue;
            }

            if (docPath.Length == 0 || !Path.IsPathRooted(docPath))
            {
                continue;
            }

            if (IsOwnedByAnyProject(docPath))
            {
                continue;
            }

            string key = NormalizePathKey(docPath);
            if (key.Length > 0 && seen.Add(key))
            {
                result.Add(serverDoc);
            }
        }

        return result;
    }

    internal static IEnumerable<IDocument> LogicalDocuments(IProject project)
    {
        int count = project.DM_LogicalDocumentCount();
        for (int index = 0; index < count; index++)
        {
            IDocument document = project.DM_LogicalDocuments(index);
            if (document != null)
            {
                yield return document;
            }
        }
    }

    /// <summary>
    /// Yields all logical documents of <paramref name="project"/> plus any open
    /// <see cref="IServerDocument"/>s attached as source documents via
    /// <c>DM_AddSourceDocument</c> that have not yet appeared in <c>DM_LogicalDocuments</c>
    /// (for example, brand-new documents created before the first compile).
    /// Safe on unsaved in-memory documents and <c>.PrjMbd</c> projects (never compiles
    /// and never auto-opens closed documents).
    /// </summary>
    internal static IEnumerable<IDocument> ProjectDocuments(IClient client, IProject project)
    {
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        foreach (IDocument document in LogicalDocuments(project))
        {
            string docPath = document.DM_FullPath() ?? string.Empty;
            string key = NormalizePathKey(docPath);
            if (key.Length == 0 || seen.Add(key))
            {
                yield return document;
            }
        }

        foreach (IServerDocument serverDoc in EnumerateOpenServerDocuments(client))
        {
            string docPath;
            try
            {
                docPath = serverDoc.GetFileName() ?? string.Empty;
            }
            catch
            {
                continue;
            }

            if (docPath.Length == 0 || !Path.IsPathRooted(docPath))
            {
                continue;
            }

            string key = NormalizePathKey(docPath);
            if (seen.Contains(key))
            {
                continue;
            }

            int srcIndex;
            try
            {
                srcIndex = project.DM_IndexOfSourceDocument(docPath);
            }
            catch
            {
                continue;
            }

            if (srcIndex < 0)
            {
                continue;
            }

            IDocument? dmDoc = null;
            try
            {
                dmDoc = project.DM_GetDocumentFromPath(docPath);
            }
            catch
            {
            }

            if (dmDoc != null)
            {
                string dmKey = NormalizePathKey(dmDoc.DM_FullPath() ?? docPath);
                if (seen.Add(dmKey))
                {
                    seen.Add(key);
                    yield return dmDoc;
                }
            }
        }
    }

    /// <summary>
    /// Enumerates all currently open <see cref="IServerDocument"/> instances across
    /// every loaded Altium server module without opening any closed files.
    /// </summary>
    internal static IEnumerable<IServerDocument> EnumerateOpenServerDocuments(IClient client)
    {
        int serverCount;
        try
        {
            serverCount = client.GetServerRecordCount();
        }
        catch
        {
            yield break;
        }

        for (int s = 0; s < serverCount; s++)
        {
            IServerModule? mod = null;
            try
            {
                mod = client.GetServerModule(s);
            }
            catch
            {
            }

            if (mod == null)
            {
                continue;
            }

            int docCount;
            try
            {
                docCount = mod.GetDocumentCount();
            }
            catch
            {
                continue;
            }

            for (int d = 0; d < docCount; d++)
            {
                IServerDocument? serverDoc = null;
                try
                {
                    serverDoc = mod.GetDocuments(d);
                }
                catch
                {
                }

                if (serverDoc != null)
                {
                    yield return serverDoc;
                }
            }
        }
    }

    internal static string NormalizePathKey(string path)
    {
        if (string.IsNullOrWhiteSpace(path))
        {
            return string.Empty;
        }

        try
        {
            return Path.GetFullPath(ReadOperations.LongPath(path));
        }
        catch
        {
            return path.Trim();
        }
    }

    /// <summary>The open project that has <paramref name="documentPath"/> as a source document, or null.</summary>
    internal static IDocument? FindProjectDocument(string documentPath)
    {
        foreach (IProject project in OpenProjects())
        {
            foreach (IDocument document in LogicalDocuments(project))
            {
                if (SamePath(document.DM_FullPath(), documentPath))
                {
                    return document;
                }
            }

            // A document added since the last compile is a source document but not yet a logical one.
            if (Path.IsPathRooted(documentPath) && project.DM_IndexOfSourceDocument(documentPath) >= 0 &&
                project.DM_GetDocumentFromPath(documentPath) is IDocument added)
            {
                return added;
            }
        }

        return null;
    }

    /// <summary>
    /// The live schematic for a document of an open project. When it is not in
    /// memory and <paramref name="load"/> is set, Altium loads it without showing it.
    /// </summary>
    internal static ISch_Document RequireSchematic(string documentPath, bool load)
    {
        IDocument? owner = FindProjectDocument(documentPath) ?? throw OperationException.NotFound(
            "document_not_found",
            "No open project has the document " + documentPath + ". Call list_project_documents for exact paths.");
        if (!string.Equals(owner.DM_DocumentKind(), "SCH", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(documentPath + " is a " + owner.DM_DocumentKind() + " document, not a schematic.");
        }

        string path = owner.DM_FullPath();
        ISch_ServerInterface server = SchServer;
        ISch_Document? document = server.GetSchDocumentByPath(path);
        if (document == null && load)
        {
            document = server.LoadSchDocumentByPath(path);
        }

        return document ?? throw OperationException.NotFound(
            "document_not_open",
            documentPath + " is not open in Altium.");
    }

    /// <summary>
    /// Resolves a project document or an open standalone (free) document by path,
    /// returning its canonical path and Altium document kind (SCH, PCB, SCHLIB, PCBLIB, ...).
    /// </summary>
    internal static (string Path, string Kind)? FindDocument(IClient client, string documentPath)
    {
        if (FindProjectDocument(documentPath) is IDocument projectDoc)
        {
            return (projectDoc.DM_FullPath(), projectDoc.DM_DocumentKind() ?? string.Empty);
        }

        if (client.GetDocumentByPath(documentPath) is IServerDocument openDoc)
        {
            return (openDoc.GetFileName() ?? documentPath, openDoc.GetKind() ?? string.Empty);
        }

        return null;
    }

    /// <summary>
    /// Resolves a document by full path, trailing relative path, or bare file name (e.g. <c>Power.SchDoc</c>)
    /// across the focused project first, then other open projects, then open Free Documents.
    /// </summary>
    internal static (string Path, string Kind)? FindDocumentByNameOrPath(IClient client, string documentPathOrName)
    {
        string target = (documentPathOrName ?? string.Empty).Trim();
        if (target.Length == 0)
        {
            return null;
        }

        if (FindDocument(client, target) is (string exactPath, string exactKind))
        {
            return (exactPath, exactKind);
        }

        string normalizedSuffix = target.Replace('/', '\\').TrimStart('\\');
        string fileNameOnly = Path.GetFileName(normalizedSuffix);

        var orderedProjects = new List<IProject>();
        string focused = FocusedProjectPath();
        IWorkspace ws = Workspace;
        int totalCount = ws.DM_ProjectCount();
        var freeProjects = new List<IProject>();
        for (int index = 0; index < totalCount; index++)
        {
            IProject? proj = ws.DM_Projects(index);
            if (proj == null)
            {
                continue;
            }

            string projPath = proj.DM_ProjectFullPath() ?? string.Empty;
            bool isFree = !Path.IsPathRooted(projPath) ||
                string.Equals(Path.GetFileName(projPath), FreeDocuments, StringComparison.OrdinalIgnoreCase);
            if (isFree)
            {
                freeProjects.Add(proj);
            }
            else if (SamePath(projPath, focused))
            {
                orderedProjects.Insert(0, proj);
            }
            else
            {
                orderedProjects.Add(proj);
            }
        }

        orderedProjects.AddRange(freeProjects);

        (string Path, string Kind)? fileMatch = null;
        foreach (IProject proj in orderedProjects)
        {
            foreach (IDocument doc in LogicalDocuments(proj))
            {
                string full = doc.DM_FullPath() ?? string.Empty;
                if (full.Length == 0)
                {
                    continue;
                }

                string kind = doc.DM_DocumentKind() ?? string.Empty;
                if (full.EndsWith("\\" + normalizedSuffix, StringComparison.OrdinalIgnoreCase))
                {
                    return (full, kind);
                }

                if (fileMatch == null &&
                    string.Equals(Path.GetFileName(full), fileNameOnly, StringComparison.OrdinalIgnoreCase))
                {
                    fileMatch = (full, kind);
                }
            }
        }

        return fileMatch;
    }

    /// <summary>
    /// The live schematic library (.SchLib) for a document of an open project or an open free document.
    /// </summary>
    internal static (ISch_Lib Library, string Path) RequireSchLib(IClient client, string documentPath, bool load)
    {
        (string path, string kind) = FindDocument(client, documentPath) ?? throw OperationException.NotFound(
            "document_not_found",
            "No open project or open editor has the document " + documentPath + ". Open it or add it to a project first.");
        if (!string.Equals(kind, "SCHLIB", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput(documentPath + " is a " + kind + " document, not a schematic library (.SchLib).");
        }

        ISch_ServerInterface server = SchServer;
        ISch_Document? doc = server.GetSchDocumentByPath(path);
        if (doc == null && load)
        {
            if (client.GetDocumentByPath(path) == null)
            {
                client.OpenDocument("SCHLIB", path);
            }

            doc = server.GetSchDocumentByPath(path) ?? server.LoadSchDocumentByPath(path);
        }

        if (doc is ISch_Lib lib)
        {
            return (lib, path);
        }

        throw OperationException.NotFound("document_not_open", path + " is not open as a schematic library in Altium.");
    }

    /// <summary>Iterates every symbol (ISch_Component) in a schematic library.</summary>
    internal static void IterateLibComponents(ISch_Lib library, Func<ISch_Component, bool> visit)
    {
        ISch_Iterator iterator = library.SchLibIterator_Create();
        if (iterator == null)
        {
            return;
        }

        try
        {
            for (ISch_BasicContainer item = iterator.FirstSchObject(); item != null; item = iterator.NextSchObject())
            {
                if (item is ISch_Component component && !visit(component))
                {
                    break;
                }
            }
        }
        finally
        {
            library.SchIterator_Destroy(ref iterator);
        }
    }

    /// <summary>
    /// Full path and kind of the document in the active editor tab, or empty
    /// strings. Some Altium versions report no current view until their window
    /// is activated, so the workspace's focused open document is the fallback.
    /// </summary>
    internal (string Path, string Kind) CurrentDocument()
    {
        IServerDocument? document = Client.GetCurrentView()?.GetOwnerDocument();
        if (document != null)
        {
            return (document.GetFileName() ?? string.Empty, document.GetKind() ?? string.Empty);
        }

        IDocument? focused = Workspace.DM_FocusedDocument();
        string path = focused?.DM_FullPath() ?? string.Empty;
        return path.Length > 0 && Client.GetDocumentByPath(path) != null
            ? (path, focused!.DM_DocumentKind() ?? string.Empty)
            : (string.Empty, string.Empty);
    }

    /// <summary>The sheet's width and height in schematic coordinates, from its custom size or its standard style.</summary>
    internal static (int Width, int Height) SheetSize(ISch_Document document) =>
        document.GetState_UseCustomSheet()
            ? (document.GetState_CustomX(), document.GetState_CustomY())
            : (document.GetState_SheetSizeX(), document.GetState_SheetSizeY());

    /// <summary>Iterates a container's children at the given depth, destroying the iterator afterwards.</summary>
    internal static void Iterate(ISch_BasicContainer container, TIterationDepth depth, Func<ISch_BasicContainer, bool> visit)
    {
        ISch_Iterator iterator = container.SchIterator_Create();
        if (iterator == null)
        {
            return;
        }

        try
        {
            iterator.SetState_IterationDepth(depth);
            for (ISch_BasicContainer item = iterator.FirstSchObject(); item != null; item = iterator.NextSchObject())
            {
                if (!visit(item))
                {
                    break;
                }
            }
        }
        finally
        {
            container.SchIterator_Destroy(ref iterator);
        }
    }
}
