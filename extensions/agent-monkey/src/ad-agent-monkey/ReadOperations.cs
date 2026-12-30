#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core;
using AgentMonkey.Core.CompanionTools;
using AgentMonkey.Core.MultiBoard;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Verification;
using RT_ClientServerInterface;
using RT_SafeInterfaceList;
using RT_Workspace;
using Rt_Schematic;
using EdpUtils = Altium.Edp.Classes.Utils;

namespace AgentMonkey.Altium;

/// <summary>The read tools. Handlers run on Altium's UI thread, except <c>open_project</c> which runs off-UI via <see cref="RegisterOffUi"/> to perform Multi-Board pre-flight before dispatching to Altium.</summary>
internal sealed class ReadOperations
{
    private const int DefaultPageSize = 200;

    private readonly LiveDesign live;
    private readonly ServerIdentity identity;
    private readonly Func<AgentMonkeyServer?>? getServer;

    internal ReadOperations(IClient client, ServerIdentity identity, Func<AgentMonkeyServer?>? getServer = null)
    {
        live = new LiveDesign(client);
        this.identity = identity;
        this.getServer = getServer;
    }

    internal void Register(IDictionary<string, HostOperation> operations)
    {
        operations["get_session"] = GetSession;
        operations["list_projects"] = ListProjects;
        operations["focus_project"] = FocusProject;
        operations["list_project_documents"] = ListProjectDocuments;
        operations["review_live_design"] = ReviewOperation.Write;
        operations["get_netlist"] = NetlistOperation.Write;
        ObjectsQuery.Register(operations, live.Client);
        Selection.Register(operations, live.Client);
        DocumentCreate.Register(operations, live.Client);
    }

    internal static void RegisterOffUi(
        IDictionary<string, AsyncOffUiOperation> offUiOperations,
        IClient client,
        UiWorkQueue queue,
        Func<AgentMonkeyServer?> getServer)
    {
        offUiOperations["open_project"] = (input, writer, cancellation) =>
            OpenProjectOffUiAsync(client, queue, getServer, input, writer, cancellation);
    }

    private void GetSession(JsonElement input, Utf8JsonWriter writer)
    {
        (string currentPath, string currentKind) = live.CurrentDocument();
        SessionAccountInfo acct = AccountAndLicenseProbe.Read(live.Client);
        writer.WriteStartObject();
        Header(writer, "agent_monkey.session", live: true);
        writer.WriteString("extension_version", identity.ExtensionVersion);
        writer.WriteString("host_version", identity.HostVersion);
        writer.WriteNumber("process_id", identity.ProcessId);
        writer.WriteString("focused_project_path", LiveDesign.FocusedProjectPath());
        writer.WriteString("current_document_path", currentPath);
        writer.WriteString("current_document_kind", currentKind);
        writer.WriteNumber("open_project_count", LiveDesign.OpenProjects().Count);
        writer.WriteBoolean("is_licensed", acct.IsLicensed);
        writer.WriteBoolean("is_viewer_mode", acct.IsViewerMode);
        writer.WriteString("license_names", acct.LicenseNames);
        writer.WriteBoolean("a365_signed_in", acct.A365SignedIn);
        writer.WriteBoolean("workspace_connected", acct.WorkspaceConnected);
        writer.WriteString("workspace_name", acct.WorkspaceName);
        writer.WriteString("a365_user", acct.A365User);
        writer.WriteString("workspace_guid", acct.WorkspaceGuid);
        writer.WriteString("workspace_url", acct.WorkspaceUrl);
        writer.WriteString("a365_user_guid", acct.A365UserGuid);
        if (acct.AvailableWorkspacesCount.HasValue)
        {
            writer.WriteNumber("available_workspaces_count", acct.AvailableWorkspacesCount.Value);
        }
        int port = getServer?.Invoke()?.Port ?? AgentMonkeyServer.DefaultPort;
        writer.WriteString("instance_id", ProjectSummaryHelper.FormatInstanceId(identity.HostVersion, (uint)identity.ProcessId, port));
        writer.WriteNumber("port", port);
        UiThemeInfo theme = UiThemeDetector.Read();
        if (theme.Theme != null)
        {
            writer.WriteString("ui_theme", theme.Theme);
        }

        if (theme.ThemeName != null)
        {
            writer.WriteString("ui_theme_name", theme.ThemeName);
        }

        if (theme.PendingThemeName != null)
        {
            writer.WriteString("ui_theme_pending_name", theme.PendingThemeName);
        }

        bool? onCurrentDesktop = VirtualDesktopState.TryIsOnCurrentVirtualDesktop(AltiumModalState.MainWindow(live.Client));
        if (onCurrentDesktop is bool onCur)
        {
            writer.WriteBoolean("on_current_virtual_desktop", onCur);
        }

        // Lock-free cached snapshot refreshed off-UI (0 ms on Altium's UI thread).
        CompanionToolsSnapshot? companions = getServer?.Invoke()?.CompanionTools.GetSnapshot();
        if (companions is not null)
        {
            writer.WritePropertyName("companion_tools");
            writer.WriteStartObject();
            writer.WritePropertyName("x3");
            writer.WriteStartObject();
            writer.WriteBoolean("available", companions.X3.Available);
            if (!string.IsNullOrWhiteSpace(companions.X3.Path))
            {
                writer.WriteString("path", companions.X3.Path);
            }

            if (!string.IsNullOrWhiteSpace(companions.X3.Version))
            {
                writer.WriteString("version", companions.X3.Version);
            }

            writer.WriteEndObject();
            writer.WriteEndObject();
        }

        writer.WriteString("workspace_path", LiveDesign.WorkspacePath());
        List<string> freePaths = LiveDesign.EnumerateOpenFreeDocuments(live.Client)
            .Select(d =>
            {
                try { return d.GetFileName() ?? string.Empty; }
                catch { return string.Empty; }
            })
            .Where(p => p.Length > 0)
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .OrderBy(p => p, StringComparer.OrdinalIgnoreCase)
            .ToList();
        writer.WriteNumber("free_document_count", freePaths.Count);
        writer.WriteStartArray("free_document_paths");
        foreach (string fp in freePaths)
        {
            writer.WriteStringValue(fp);
        }

        writer.WriteEndArray();

        writer.WriteEndObject();
    }

    private void ListProjects(JsonElement input, Utf8JsonWriter writer)
    {
        string focused = LiveDesign.FocusedProjectPath();
        writer.WriteStartObject();
        Header(writer, "agent_monkey.project_list", live: true);
        writer.WriteStartArray("projects");
        foreach (IProject project in LiveDesign.OpenProjects().OrderBy(project => project.DM_ProjectFullPath(), StringComparer.OrdinalIgnoreCase))
        {
            WriteProject(writer, live.Client, project, focused);
        }

        writer.WriteEndArray();
        writer.WriteEndObject();
    }

    private sealed record ProjectSnapshot(
        string Path,
        string Name,
        bool IsFocused,
        int DocumentCount,
        bool IsManaged,
        string ManagedProjectGuid,
        string VaultGuid,
        string VaultHrid,
        bool VcsActive,
        bool IsModified,
        bool NeedsCompile,
        int OpenDocumentCount,
        int ModifiedDocumentCount,
        bool WasOpen,
        string? FocusedDocumentPath = null);

    private static async Task OpenProjectOffUiAsync(
        IClient client,
        UiWorkQueue queue,
        Func<AgentMonkeyServer?> getServer,
        JsonElement input,
        Utf8JsonWriter writer,
        CancellationToken cancellation)
    {
        string path = RequireAbsolutePath(input, "project_path");
        bool x3Available = getServer()?.CompanionTools.GetSnapshot().X3.Available ?? false;
        MultiBoardPreflightResult preflight = MultiBoardPreflight.InspectProject(path, x3Available);

        UiWorkOutcome<ProjectSnapshot> work = await queue.RunWithTimingAsync(
            () => OpenProjectOnUi(client, path),
            cancellation).ConfigureAwait(false);
        OperationTimingContext.RecordUiTiming(work.QueueWaitMs, work.UiExecMs);

        WriteProjectResult(writer, work.Value, preflight.Warnings);
    }

    private static ProjectSnapshot OpenProjectOnUi(IClient client, string path)
    {
        IProject? project = LiveDesign.FindOpenProject(path);
        bool wasOpen = project != null;
        if (project == null)
        {
            if (!File.Exists(path))
            {
                throw OperationException.NotFound("file_not_found", "There is no file at " + path + ".");
            }

            if (!Path.GetExtension(path).StartsWith(".Prj", StringComparison.OrdinalIgnoreCase))
            {
                throw OperationException.BadInput(path + " is not an Altium project file (.PrjPcb and similar).");
            }

            LiveDesign.Workspace.DM_OpenProject(path, true);
            project = LiveDesign.FindOpenProject(path) ??
                throw new OperationException(500, "open_failed", "Altium did not open " + path + ".");
        }

        return CaptureProjectSnapshot(client, project, wasOpen);
    }

    private void FocusProject(JsonElement input, Utf8JsonWriter writer)
    {
        string path = RequireAbsolutePath(input, "project_path");
        bool openDocument = !input.TryGetProperty("open_document", out JsonElement openDocEl) || openDocEl.GetBoolean();
        IProject project = LiveDesign.RequireOpenProject(path);
        var warnings = new List<string>();
        string focusedDocumentPath = string.Empty;

        if (!openDocument)
        {
            if (!LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
            {
                project.DM_SetAsCurrentProject();
                if (!LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
                {
                    throw new OperationException(500, "focus_failed", "Altium did not set " + path + " as the current project.");
                }
            }

            WriteProjectResult(writer, CaptureProjectSnapshot(live.Client, project, wasOpen: true, focusedDocumentPath: string.Empty), warnings: null);
            return;
        }

        if (LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
        {
            (string currentDoc, _) = live.CurrentDocument();
            if (currentDoc.Length > 0 && LiveDesign.SamePath(LiveDesign.FindOwningOpenProjectPath(currentDoc), path))
            {
                focusedDocumentPath = currentDoc;
            }

            WriteProjectResult(writer, CaptureProjectSnapshot(live.Client, project, wasOpen: true, focusedDocumentPath: focusedDocumentPath), warnings: null);
            return;
        }

        List<IDocument> logicalDocs = LiveDesign.LogicalDocuments(project).ToList();
        IDocument? document = project.DM_TopLevelLogicalDocument();
        if (document == null || Selection.IsHeavyOrModalDocument(document))
        {
            document = logicalDocs.FirstOrDefault(d => MultiBoardObjects.IsMbsKind(d.DM_DocumentKind(), d.DM_FullPath() ?? string.Empty))
                ?? logicalDocs.FirstOrDefault(d => string.Equals(d.DM_DocumentKind(), "SCH", StringComparison.OrdinalIgnoreCase))
                ?? logicalDocs.FirstOrDefault(d => string.Equals(d.DM_DocumentKind(), "PCB", StringComparison.OrdinalIgnoreCase))
                ?? logicalDocs.FirstOrDefault(d => !Selection.IsHeavyOrModalDocument(d));
        }

        if (document != null)
        {
            if (document.DM_OpenAndFocusDocument())
            {
                focusedDocumentPath = document.DM_FullPath() ?? string.Empty;
            }

            if (!LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
            {
                project.DM_SetAsCurrentProject();
            }

            if (!LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
            {
                throw new OperationException(500, "focus_failed", "Altium showed " + (document.DM_FullPath() ?? path) + " but kept another project focused.");
            }

            WriteProjectResult(writer, CaptureProjectSnapshot(live.Client, project, wasOpen: true, focusedDocumentPath: focusedDocumentPath), warnings: null);
            return;
        }

        // Check if an .MbaDoc is already open so we can focus it without triggering 3D tessellation.
        List<IDocument> mbaDocs = logicalDocs
            .Where(d => MultiBoardObjects.IsMbaKind(d.DM_DocumentKind(), d.DM_FullPath() ?? string.Empty))
            .ToList();
        IServerDocument? openMba = mbaDocs
            .Select(d => d.DM_FullPath() ?? string.Empty)
            .Where(p => p.Length > 0)
            .Select(p => live.Client.GetDocumentByPath(p))
            .FirstOrDefault(s => s != null);
        if (openMba != null)
        {
            live.Client.ShowDocument(openMba);
            if (!LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
            {
                project.DM_SetAsCurrentProject();
            }

            if (!LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
            {
                throw new OperationException(500, "focus_failed", "Altium showed " + (openMba.GetFileName() ?? path) + " but kept another project focused.");
            }

            WriteProjectResult(writer, CaptureProjectSnapshot(live.Client, project, wasOpen: true, focusedDocumentPath: openMba.GetFileName() ?? string.Empty), warnings: null);
            return;
        }

        // Fallback cleanly to DM_SetAsCurrentProject() for empty projects or projects containing only .IntLib / closed .MbaDoc.
        project.DM_SetAsCurrentProject();
        if (!LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
        {
            throw new OperationException(500, "focus_failed", "Altium could not set " + path + " as the current project.");
        }

        if (mbaDocs.Count > 0)
        {
            warnings.Add("Focused project without auto-opening closed .MbaDoc 3D assembly to avoid STEP tessellation stalls.");
        }
        else if (logicalDocs.Count > 0)
        {
            warnings.Add("Focused project without auto-opening .IntLib or unsupported documents.");
        }

        WriteProjectResult(
            writer,
            CaptureProjectSnapshot(live.Client, project, wasOpen: true, focusedDocumentPath: string.Empty),
            warnings: warnings.Count > 0 ? warnings : null);
    }

    private void ListProjectDocuments(JsonElement input, Utf8JsonWriter writer)
    {
        string path = RequireAbsolutePath(input, "project_path");
        IProject project = LiveDesign.RequireOpenProject(path);
        writer.WriteStartObject();
        Header(writer, "agent_monkey.project_documents", live: true);
        writer.WriteString("project_path", project.DM_ProjectFullPath());
        writer.WriteBoolean("project_modified", LiveDesign.IsProjectModified(live.Client, project));
        writer.WriteStartArray("documents");
        foreach (IDocument document in LiveDesign.ProjectDocuments(live.Client, project))
        {
            string documentPath = document.DM_FullPath() ?? string.Empty;
            IServerDocument? open = live.Client.GetDocumentByPath(documentPath);
            string state;
            try
            {
                state = open == null || !open.GetModified() ? "saved" : "modified";
            }
            catch
            {
                state = "unknown";
            }

            writer.WriteStartObject();
            writer.WriteString("path", documentPath);
            writer.WriteString("name", document.DM_FileName() ?? Path.GetFileName(documentPath));
            writer.WriteString("kind", document.DM_DocumentKind() ?? string.Empty);
            writer.WriteBoolean("is_open", open != null);
            writer.WriteString("state", state);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        writer.WriteEndObject();
    }

    private static void Header(Utf8JsonWriter writer, string type, bool live)
    {
        writer.WriteString("type", type);
        writer.WriteString("version", "a0");
        if (live)
        {
            writer.WriteString("source", "live");
        }
    }

    private static (int OpenCount, int ModifiedCount) CountOpenAndModifiedDocuments(IClient client, IProject project)
    {
        int openCount = 0;
        int modifiedCount = 0;
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        string projKey = LiveDesign.NormalizePathKey(project.DM_ProjectFullPath() ?? string.Empty);

        foreach (IDocument document in LiveDesign.ProjectDocuments(client, project))
        {
            string docPath = document.DM_FullPath() ?? string.Empty;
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
                openCount++;
                try
                {
                    if (open.GetModified())
                    {
                        modifiedCount++;
                    }
                }
                catch
                {
                }
            }
        }

        // Also scan open in-memory source documents whose DM_GetDocumentFromPath has not populated yet
        // (matching CollectOpenProjectChildDocuments and CollectProjectSaveTargets).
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
                openCount++;
                try
                {
                    if (openDoc.GetModified())
                    {
                        modifiedCount++;
                    }
                }
                catch
                {
                }
            }
        }

        return (openCount, modifiedCount);
    }

    private static void WriteProject(Utf8JsonWriter writer, IClient client, IProject project, string focusedPath)
    {
        string path = project.DM_ProjectFullPath();
        AltiumSdkCompat.ProjectCloudInfo cloud = AltiumSdkCompat.ReadProjectCloudInfo(project);
        (int openDocs, int modifiedDocs) = CountOpenAndModifiedDocuments(client, project);
        writer.WriteStartObject();
        writer.WriteString("path", path);
        writer.WriteString("name", Path.GetFileName(path));
        writer.WriteBoolean("is_focused", LiveDesign.SamePath(path, focusedPath));
        writer.WriteNumber("document_count", project.DM_LogicalDocumentCount());
        writer.WriteBoolean("is_managed", cloud.IsManaged);
        writer.WriteString("managed_project_guid", cloud.ManagedProjectGuid);
        writer.WriteString("vault_guid", cloud.VaultGuid);
        writer.WriteString("vault_hrid", cloud.VaultHrid);
        writer.WriteBoolean("vcs_active", cloud.VcsActive);
        writer.WriteBoolean("is_modified", LiveDesign.IsProjectModified(client, project));
        writer.WriteBoolean("needs_compile", LiveDesign.ProjectNeedsCompile(project));
        writer.WriteNumber("open_document_count", openDocs);
        writer.WriteNumber("modified_document_count", modifiedDocs);
        writer.WriteEndObject();
    }

    private static ProjectSnapshot CaptureProjectSnapshot(IClient client, IProject project, bool wasOpen, string? focusedDocumentPath = null)
    {
        string path = project.DM_ProjectFullPath();
        AltiumSdkCompat.ProjectCloudInfo cloud = AltiumSdkCompat.ReadProjectCloudInfo(project);
        (int openDocs, int modifiedDocs) = CountOpenAndModifiedDocuments(client, project);
        return new ProjectSnapshot(
            path,
            Path.GetFileName(path),
            LiveDesign.SamePath(path, LiveDesign.FocusedProjectPath()),
            project.DM_LogicalDocumentCount(),
            cloud.IsManaged,
            cloud.ManagedProjectGuid,
            cloud.VaultGuid,
            cloud.VaultHrid,
            cloud.VcsActive,
            LiveDesign.IsProjectModified(client, project),
            LiveDesign.ProjectNeedsCompile(project),
            openDocs,
            modifiedDocs,
            wasOpen,
            focusedDocumentPath);
    }

    private static void WriteProjectResult(Utf8JsonWriter writer, ProjectSnapshot project, IReadOnlyList<string>? warnings)
    {
        writer.WriteStartObject();
        Header(writer, "agent_monkey.project_result", live: false);
        writer.WritePropertyName("project");
        writer.WriteStartObject();
        writer.WriteString("path", project.Path);
        writer.WriteString("name", project.Name);
        writer.WriteBoolean("is_focused", project.IsFocused);
        writer.WriteNumber("document_count", project.DocumentCount);
        writer.WriteBoolean("is_managed", project.IsManaged);
        writer.WriteString("managed_project_guid", project.ManagedProjectGuid);
        writer.WriteString("vault_guid", project.VaultGuid);
        writer.WriteString("vault_hrid", project.VaultHrid);
        writer.WriteBoolean("vcs_active", project.VcsActive);
        writer.WriteBoolean("is_modified", project.IsModified);
        writer.WriteBoolean("needs_compile", project.NeedsCompile);
        writer.WriteNumber("open_document_count", project.OpenDocumentCount);
        writer.WriteNumber("modified_document_count", project.ModifiedDocumentCount);
        writer.WriteEndObject();
        writer.WriteBoolean("was_open", project.WasOpen);
        if (project.FocusedDocumentPath != null)
        {
            writer.WriteString("focused_document_path", project.FocusedDocumentPath);
        }

        if (warnings is { Count: > 0 })
        {
            writer.WriteStartArray("warnings");
            foreach (string warning in warnings)
            {
                writer.WriteStringValue(warning);
            }

            writer.WriteEndArray();
        }

        writer.WriteEndObject();
    }

    private static string OptionalString(JsonElement input, string name) =>
        input.TryGetProperty(name, out JsonElement value) ? (value.GetString() ?? string.Empty).Trim() : string.Empty;

    internal static string RequireAbsolutePath(JsonElement input, string name)
    {
        string path = OptionalString(input, name);
        if (!TryNormalizeAbsolutePath(path, out string normalized))
        {
            throw OperationException.BadInput(name + " must be a full path, for example C:\\work\\board\\board.PrjPcb.");
        }

        return normalized;
    }

    internal static bool TryNormalizeAbsolutePath(string? raw, out string normalized)
    {
        string trimmed = (raw ?? string.Empty).Trim();
        if (!Path.IsPathFullyQualified(trimmed))
        {
            normalized = string.Empty;
            return false;
        }

        normalized = LongPath(trimmed);
        return true;
    }

    /// <summary>Verifies a STEP file exists and begins with the ISO-10303-21 header so Altium never pops an error modal on malformed input.</summary>
    internal static bool IsValidStepFile(string path)
    {
        try
        {
            if (!File.Exists(path)) return false;
            using var reader = new StreamReader(path);
            for (int i = 0; i < 5; i++)
            {
                string? line = reader.ReadLine();
                if (line == null) break;
                if (line.IndexOf("ISO-10303-21", StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    return true;
                }
            }

            return false;
        }
        catch
        {
            return false;
        }
    }

    /// <summary>
    /// The path with its 8.3 short names (such as PROGRA~1) expanded. Altium keeps a
    /// project opened through a short name under that name but loads each sheet
    /// under its long name, so the project then holds every loaded sheet twice and
    /// its compile reports a sheet name clash and several top-level sheets.
    /// </summary>
    internal static string LongPath(string path)
    {
        if (path.IndexOf('~') < 0)
        {
            return path;
        }

        // Only an existing path can be expanded; a new file name is kept after its folder.
        string? existing = path;
        string rest = string.Empty;
        while (existing != null && !File.Exists(existing) && !Directory.Exists(existing))
        {
            rest = rest.Length == 0 ? Path.GetFileName(existing) : Path.Combine(Path.GetFileName(existing), rest);
            existing = Path.GetDirectoryName(existing);
        }

        if (existing == null)
        {
            return path;
        }

        var buffer = new System.Text.StringBuilder(1024);
        uint length = GetLongPathNameW(existing, buffer, (uint)buffer.Capacity);
        if (length == 0 || length >= buffer.Capacity)
        {
            return path;
        }

        return rest.Length == 0 ? buffer.ToString() : Path.Combine(buffer.ToString(), rest);
    }

    [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode, SetLastError = true)]
    private static extern uint GetLongPathNameW(string shortPath, System.Text.StringBuilder longPath, uint bufferLength);
}
