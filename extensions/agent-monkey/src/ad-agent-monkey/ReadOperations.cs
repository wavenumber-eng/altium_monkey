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
        UiWorkQueue queue,
        Func<AgentMonkeyServer?> getServer)
    {
        offUiOperations["open_project"] = (input, writer, cancellation) =>
            OpenProjectOffUiAsync(queue, getServer, input, writer, cancellation);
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
            WriteProject(writer, project, focused);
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
        bool WasOpen);

    private static async Task OpenProjectOffUiAsync(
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
            () => OpenProjectOnUi(path),
            cancellation).ConfigureAwait(false);
        OperationTimingContext.RecordUiTiming(work.QueueWaitMs, work.UiExecMs);

        WriteProjectResult(writer, work.Value, preflight.Warnings);
    }

    private static ProjectSnapshot OpenProjectOnUi(string path)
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

        return CaptureProjectSnapshot(project, wasOpen);
    }

    private void FocusProject(JsonElement input, Utf8JsonWriter writer)
    {
        string path = RequireAbsolutePath(input, "project_path");
        IProject project = LiveDesign.RequireOpenProject(path);
        if (!LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
        {
            List<IDocument> logicalDocs = LiveDesign.LogicalDocuments(project).ToList();
            IDocument? document = project.DM_TopLevelLogicalDocument();
            if (document == null || Selection.IsHeavyOrModalDocument(document))
            {
                document = logicalDocs.FirstOrDefault(d => MultiBoardObjects.IsMbsKind(d.DM_DocumentKind(), d.DM_FullPath() ?? string.Empty))
                    ?? logicalDocs.FirstOrDefault(d => string.Equals(d.DM_DocumentKind(), "SCH", StringComparison.OrdinalIgnoreCase))
                    ?? logicalDocs.FirstOrDefault(d => string.Equals(d.DM_DocumentKind(), "PCB", StringComparison.OrdinalIgnoreCase))
                    ?? logicalDocs.FirstOrDefault(d => !Selection.IsHeavyOrModalDocument(d));
            }

            if (document == null)
            {
                List<IDocument> mbaDocs = logicalDocs
                    .Where(d => MultiBoardObjects.IsMbaKind(d.DM_DocumentKind(), d.DM_FullPath() ?? string.Empty))
                    .ToList();
                if (mbaDocs.Count > 0 && path.EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase))
                {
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
                            throw new OperationException(500, "focus_failed", "Altium showed " + (openMba.GetFileName() ?? path) + " but kept another project focused.");
                        }

                        WriteProjectResult(writer, CaptureProjectSnapshot(project, wasOpen: true), warnings: null);
                        return;
                    }

                    string mbaPath = mbaDocs[0].DM_FullPath() ?? string.Empty;
                    string mbaName = mbaPath.Length > 0 ? Path.GetFileName(mbaPath) : ".MbaDoc";
                    throw new OperationException(
                        409,
                        "mba_not_open",
                        "Cannot focus " + Path.GetFileName(path) + " because its only document is closed 3D Multi-Board Assembly '" + mbaName +
                        "'. Auto-opening a .MbaDoc triggers heavy 3D STEP tessellation on Altium's UI thread. " +
                        "Open it manually in Altium if 3D mechanical checks are needed; for headless offline inspection without stalling Altium, run `x3 inspect mba \"" +
                        (mbaPath.Length > 0 ? mbaPath : path) + "\" --json`, `x3 compile \"" + path + "\"`, or `x3 inspect system-nets \"" + path + "\" --json`.");
                }

                throw new OperationException(500, "focus_failed", "Altium could not find a safe document to focus for " + path + " (.MbaDoc and .IntLib documents are never auto-opened).");
            }

            if (!document.DM_OpenAndFocusDocument())
            {
                throw new OperationException(500, "focus_failed", "Altium could not show a document of " + path + ".");
            }

            if (!LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
            {
                throw new OperationException(500, "focus_failed", "Altium showed " + document.DM_FullPath() + " but kept another project focused.");
            }
        }

        WriteProjectResult(writer, CaptureProjectSnapshot(project, wasOpen: true), warnings: null);
    }

    private void ListProjectDocuments(JsonElement input, Utf8JsonWriter writer)
    {
        string path = RequireAbsolutePath(input, "project_path");
        IProject project = LiveDesign.RequireOpenProject(path);
        writer.WriteStartObject();
        Header(writer, "agent_monkey.project_documents", live: true);
        writer.WriteString("project_path", project.DM_ProjectFullPath());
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

    private static void WriteProject(Utf8JsonWriter writer, IProject project, string focusedPath)
    {
        string path = project.DM_ProjectFullPath();
        AltiumSdkCompat.ProjectCloudInfo cloud = AltiumSdkCompat.ReadProjectCloudInfo(project);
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
        writer.WriteEndObject();
    }

    private static ProjectSnapshot CaptureProjectSnapshot(IProject project, bool wasOpen)
    {
        string path = project.DM_ProjectFullPath();
        AltiumSdkCompat.ProjectCloudInfo cloud = AltiumSdkCompat.ReadProjectCloudInfo(project);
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
            wasOpen);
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
        writer.WriteEndObject();
        writer.WriteBoolean("was_open", project.WasOpen);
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
