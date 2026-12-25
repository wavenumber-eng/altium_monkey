#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.A365;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_VcsInterfaces;
using RT_Workspace;
using Rt_EDMS;
using EdpUtils = EDP.Utils;

namespace AgentMonkey.Altium;

/// <summary>
/// Slice B strictly read-only Altium 365 Managed Projects and Cloud VCS / Git / SVN
/// inspection tools: <c>list_managed_projects</c> and <c>get_vcs_status</c>.
/// Never invokes interactive VCS diff/history/commit dialogs, never mutates local
/// repo refs, strips embedded URL credentials, and restricts <c>document_path</c>
/// strictly to the open project / VCS working copy.
/// </summary>
internal static class A365ProjectsAndVcsOperations
{
    private const int MaxProjectItemsPerProject = 200;
    private const int MaxProjectParamsPerProject = 100;
    private const int MaxProjectSharingPerProject = 100;
    private const int MaxVcsDocumentsReturned = 300;
    private const long MaxTextDiffFileBytes = 2L * 1024 * 1024;

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["list_managed_projects"] = (input, json) => ListManagedProjects(client, input, json);
        operations["get_vcs_status"] = (input, json) => GetVcsStatus(client, input, json);
    }

    // -----------------------------------------------------------------------
    // list_managed_projects
    // -----------------------------------------------------------------------

    private static void ListManagedProjects(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string query = (ObjectEdits.Text(input, "query") ?? string.Empty).Trim();
        string? projectGuidFilter = ObjectEdits.Text(input, "project_guid")?.Trim();
        bool forceRefresh = ObjectEdits.Flag(input, "force_refresh") ?? false;
        bool includeItems = ObjectEdits.Flag(input, "include_items") ?? false;
        bool includeParameters = ObjectEdits.Flag(input, "include_parameters") ?? true;
        bool includeSharing = ObjectEdits.Flag(input, "include_sharing") ?? false;
        int pageIndex = input.TryGetProperty("page_index", out JsonElement pEl) && pEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(pEl.GetInt32(), 0, 1000)
            : 0;
        int limit = input.TryGetProperty("limit", out JsonElement lEl) && lEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(lEl.GetInt32(), 1, 200)
            : 50;

        var warnings = new List<string>();
        SessionAccountInfo acct = AccountAndLicenseProbe.Read(client);
        IEDMS_DXPServerManager? srvMgr = null;
        IEDMS_ManagedProjectsService? projSvc = null;

        try { srvMgr = EdpUtils.GetDXPServerManager(); } catch (Exception ex) { warnings.Add("DXPServerManager unavailable: " + ex.Message); }

        bool connected = acct.WorkspaceConnected;
        if (srvMgr != null)
        {
            try
            {
                connected = connected || srvMgr.IsConnected();
                if (connected)
                {
                    projSvc = srvMgr.GetProjectsService();
                }
            }
            catch (Exception ex)
            {
                warnings.Add("ManagedProjectsService unavailable: " + ex.Message);
            }
        }

        bool cachedOnly = !acct.A365SignedIn || !connected || projSvc == null;
        int totalCount = 0;
        bool truncated = false;
        var records = new List<ManagedProjectRecord>();
        var userCache = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

        if (!cachedOnly && projSvc != null)
        {
            IEDMS_ManagedProjectsServicePreferences? prefs = null;
            try { prefs = projSvc.GetPreferences(); } catch { }

            if (!string.IsNullOrWhiteSpace(projectGuidFilter))
            {
                try
                {
                    int? permissions = null;
                    IEDMS_ManagedProject? proj = null;
                    try
                    {
                        proj = projSvc.GetProjectAndPermission(projectGuidFilter!, out int perm, out string permErr);
                        if (proj != null && string.IsNullOrWhiteSpace(permErr)) permissions = perm;
                        else if (!string.IsNullOrWhiteSpace(permErr)) warnings.Add("GetProjectAndPermission: " + permErr);
                    }
                    catch { }

                    if (proj == null)
                    {
                        proj = projSvc.GetProjectByGUID(projectGuidFilter!, out string getErr);
                        if (!string.IsNullOrWhiteSpace(getErr)) warnings.Add("GetProjectByGUID: " + getErr);
                    }

                    if (proj == null)
                    {
                        throw OperationException.NotFound(
                            "managed_project_not_found",
                            "No Altium 365 managed project matched project_guid " + projectGuidFilter + ".");
                    }

                    records.Add(ReadManagedProject(proj, projSvc, prefs, srvMgr, acct.A365UserGuid, permissions, includeItems, includeParameters, includeSharing, userCache, warnings));
                    totalCount = 1;
                }
                catch (OperationException)
                {
                    throw;
                }
                catch (Exception ex)
                {
                    warnings.Add("Could not read managed project " + projectGuidFilter + ": " + ex.Message);
                }
            }
            else
            {
                try
                {
                    bool loaded = projSvc.LoadProjects(forceRefresh, out string loadErr);
                    if (!string.IsNullOrWhiteSpace(loadErr)) warnings.Add("LoadProjects: " + loadErr);
                    else if (!loaded) warnings.Add("LoadProjects returned false without an error message.");

                    int rawCount = projSvc.GetProjectsCount();
                    var matched = new List<IEDMS_ManagedProject>();
                    for (int i = 0; i < rawCount; i++)
                    {
                        try
                        {
                            IEDMS_ManagedProject? p = projSvc.GetProjects(i);
                            if (p == null) continue;
                            if (query.Length > 0)
                            {
                                bool hit =
                                    (p.GetName() ?? string.Empty).IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0 ||
                                    (p.GetHRID() ?? string.Empty).IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0 ||
                                    (p.GetDescription() ?? string.Empty).IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0;
                                if (!hit) continue;
                            }

                            matched.Add(p);
                        }
                        catch (Exception ex)
                        {
                            warnings.Add("Skipped unreadable managed project at index " + i + ": " + ex.Message);
                        }
                    }

                    totalCount = matched.Count;
                    foreach (IEDMS_ManagedProject p in matched.Skip(pageIndex * limit).Take(limit))
                    {
                        try
                        {
                            records.Add(ReadManagedProject(p, projSvc, prefs, srvMgr, acct.A365UserGuid, null, includeItems, includeParameters, includeSharing, userCache, warnings));
                        }
                        catch (Exception ex)
                        {
                            warnings.Add("Skipped managed project entry due to COM error: " + ex.Message);
                        }
                    }

                    truncated = totalCount > (pageIndex * limit) + records.Count;
                }
                catch (Exception ex)
                {
                    warnings.Add("Could not list managed projects: " + ex.Message);
                }
            }
        }
        else
        {
            warnings.Add("Altium 365 / Enterprise Workspace is not connected or user is signed out; returning cached_only=true without triggering sign-in dialogs.");
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.managed_projects");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteNumber("page_index", pageIndex);
        json.WriteNumber("total_count", totalCount);
        json.WriteNumber("returned", records.Count);
        json.WriteBoolean("truncated", truncated);
        json.WriteStartArray("projects");
        foreach (ManagedProjectRecord p in records)
        {
            json.WriteStartObject();
            json.WriteString("guid", p.Guid);
            json.WriteString("hrid", p.Hrid);
            json.WriteString("name", p.Name);
            json.WriteString("description", p.Description);
            json.WriteString("project_type", p.ProjectType);
            json.WriteString("access_type", p.AccessType);
            json.WriteBoolean("can_download", p.CanDownload);
            json.WriteString("repository_guid", p.RepositoryGuid);
            json.WriteString("repository_path", p.RepositoryPath);
            json.WriteString("source_project_guid", p.SourceProjectGuid);
            json.WriteString("project_url", p.ProjectUrl);
            json.WriteString("local_path", p.LocalPath);
            json.WriteString("created_by", p.CreatedBy);
            json.WriteString("created_by_guid", p.CreatedByGuid);
            json.WriteString("created_at", p.CreatedAt);
            json.WriteString("modified_by", p.ModifiedBy);
            json.WriteString("modified_by_guid", p.ModifiedByGuid);
            json.WriteString("modified_at", p.ModifiedAt);
            if (p.Permissions.HasValue) json.WriteNumber("permissions", p.Permissions.Value);

            json.WriteStartArray("parameters");
            foreach ((string pn, string pv) in p.Parameters)
            {
                json.WriteStartObject();
                json.WriteString("name", pn);
                json.WriteString("value", pv);
                json.WriteEndObject();
            }

            json.WriteEndArray();

            if (p.Items != null)
            {
                json.WriteStartArray("items");
                foreach (var it in p.Items)
                {
                    json.WriteStartObject();
                    json.WriteString("guid", it.Guid);
                    json.WriteString("hrid", it.Hrid);
                    json.WriteString("relative_path", it.RelativePath);
                    json.WriteNumber("status", it.Status);
                    json.WriteString("revision", it.Revision);
                    json.WriteString("modified_at", it.ModifiedAt);
                    json.WriteEndObject();
                }

                json.WriteEndArray();
            }

            if (p.Sharing != null)
            {
                json.WriteStartArray("sharing");
                foreach (var sh in p.Sharing)
                {
                    json.WriteStartObject();
                    json.WriteString("trustee_guid", sh.TrusteeGuid);
                    json.WriteString("trustee_name", sh.TrusteeName);
                    json.WriteNumber("trustee_type", sh.TrusteeType);
                    json.WriteNumber("access_rights", sh.AccessRights);
                    json.WriteString("modified_at", sh.ModifiedAt);
                    json.WriteEndObject();
                }

                json.WriteEndArray();
            }

            json.WriteEndObject();
        }

        json.WriteEndArray();
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static string CleanGuidOrEmpty(Func<string?> read)
    {
        try
        {
            string? raw = read();
            return A365Helpers.IsNullOrZeroGuid(raw) ? string.Empty : raw!.Trim();
        }
        catch
        {
            return string.Empty;
        }
    }

    private static string SafeText(Func<string?> read)
    {
        try { return (read() ?? string.Empty).Trim(); }
        catch { return string.Empty; }
    }

    private static ManagedProjectRecord ReadManagedProject(
        IEDMS_ManagedProject proj,
        IEDMS_ManagedProjectsService projSvc,
        IEDMS_ManagedProjectsServicePreferences? prefs,
        IEDMS_DXPServerManager? srvMgr,
        string currentUserGuid,
        int? permissions,
        bool includeItems,
        bool includeParameters,
        bool includeSharing,
        Dictionary<string, string> userCache,
        List<string> warnings)
    {
        string guid = CleanGuidOrEmpty(() => proj.GetGUID());
        string hrid = SafeText(() => proj.GetHRID());
        string name = A365Helpers.FirstNonEmpty(SafeText(() => proj.GetName()), hrid);
        string desc = SafeText(() => proj.GetDescription());
        string projType = SafeText(() => proj.GetProjectType());
        string accessType = "private";
        try
        {
            accessType = proj.GetAccessType() == TManagedProjectAccessType.mpatPublic ? "public" : "private";
        }
        catch { }

        bool canDownload = false;
        try { canDownload = proj.GetCanDownload(); } catch { }

        string repoGuid = CleanGuidOrEmpty(() => proj.GetRepositoryGUID());
        string repoPath = A365Helpers.StripUrlCredentials(SafeText(() => proj.GetRepositoryPath()));
        string srcGuid = CleanGuidOrEmpty(() => proj.GetSourceProjectGUID());
        string url = guid.Length > 0 ? A365Helpers.StripUrlCredentials(SafeText(() => projSvc.GetProjectUrl(guid))) : string.Empty;

        string localPath = string.Empty;
        if (prefs != null && guid.Length > 0 && !string.IsNullOrWhiteSpace(currentUserGuid))
        {
            try
            {
                if (prefs.GetManagedProjectLocalPath(currentUserGuid, guid, out string lp) && !string.IsNullOrWhiteSpace(lp))
                {
                    localPath = lp.Trim();
                }
            }
            catch { }
        }

        string createdByGuid = CleanGuidOrEmpty(() => proj.GetCreatedByGUID());
        string modifiedByGuid = CleanGuidOrEmpty(() => proj.GetLastModifiedByGUID());
        string createdBy = createdByGuid.Length > 0 ? AltiumSdkCompat.TryGetUserDisplayName(srvMgr, createdByGuid, userCache) : string.Empty;
        string modifiedBy = modifiedByGuid.Length > 0 ? AltiumSdkCompat.TryGetUserDisplayName(srvMgr, modifiedByGuid, userCache) : string.Empty;
        string createdAt = string.Empty;
        string modifiedAt = string.Empty;
        try { createdAt = A365Helpers.FormatOleDateUtc(proj.GetCreatedAt()); } catch { }
        try { modifiedAt = A365Helpers.FormatOleDateUtc(proj.GetLastModifiedAt()); } catch { }

        var parameters = new List<(string Name, string Value)>();
        if (includeParameters)
        {
            try
            {
                List<IEDMS_ManagedProjectParameter> pList = AltiumSdkCompat.ReadInterfaceList<IEDMS_ManagedProjectParameter>(proj.GetParameters());
                if (pList.Count > MaxProjectParamsPerProject)
                {
                    warnings.Add($"Truncated parameters for project {name} from {pList.Count} to {MaxProjectParamsPerProject}.");
                }

                foreach (IEDMS_ManagedProjectParameter mp in pList.Take(MaxProjectParamsPerProject))
                {
                    try
                    {
                        string pn = (mp.GetParameterName() ?? string.Empty).Trim();
                        if (pn.Length > 0) parameters.Add((pn, mp.GetParameterValue() ?? string.Empty));
                    }
                    catch { }
                }
            }
            catch { }
        }

        List<(string Guid, string Hrid, string RelativePath, int Status, string Revision, string ModifiedAt)>? items = null;
        if (includeItems && guid.Length > 0)
        {
            items = new List<(string, string, string, int, string, string)>();
            try
            {
                rt_basic.IInterfaceList? rawItems = projSvc.GetProjectItems(guid, out string itemsErr);
                if (!string.IsNullOrWhiteSpace(itemsErr)) warnings.Add("GetProjectItems(" + name + "): " + itemsErr);
                List<IEDMS_ManagedProjectItem> list = AltiumSdkCompat.ReadInterfaceList<IEDMS_ManagedProjectItem>(rawItems);
                if (list.Count > MaxProjectItemsPerProject)
                {
                    warnings.Add($"Truncated project items for {name} from {list.Count} to {MaxProjectItemsPerProject}.");
                }

                foreach (IEDMS_ManagedProjectItem it in list.Take(MaxProjectItemsPerProject))
                {
                    try
                    {
                        items.Add((
                            CleanGuidOrEmpty(() => it.GetGUID()),
                            SafeText(() => it.GetHRID()),
                            SafeText(() => it.GetRelativePath()),
                            it.GetStatus(),
                            SafeText(() => it.GetSVNRevision()),
                            A365Helpers.FormatOleDateUtc(it.GetLastModifiedAt())));
                    }
                    catch { }
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read items for managed project " + name + ": " + ex.Message);
            }
        }

        List<(string TrusteeGuid, string TrusteeName, int TrusteeType, int AccessRights, string ModifiedAt)>? sharing = null;
        if (includeSharing && guid.Length > 0)
        {
            sharing = new List<(string, string, int, int, string)>();
            List<IEDMS_ManagedProjectSharing> list = AltiumSdkCompat.TryGetManagedProjectSharing(projSvc, guid, warnings);
            if (list.Count > MaxProjectSharingPerProject)
            {
                warnings.Add($"Truncated sharing entries for {name} from {list.Count} to {MaxProjectSharingPerProject}.");
            }

            foreach (IEDMS_ManagedProjectSharing sh in list.Take(MaxProjectSharingPerProject))
            {
                try
                {
                    string tGuid = CleanGuidOrEmpty(() => sh.GetTrusteeGUID());
                    sharing.Add((
                        tGuid,
                        tGuid.Length > 0 ? AltiumSdkCompat.TryGetUserDisplayName(srvMgr, tGuid, userCache) : string.Empty,
                        sh.GetTrusteeType(),
                        sh.GetAccessRights(),
                        A365Helpers.FormatOleDateUtc(sh.GetLastModifiedAt())));
                }
                catch { }
            }
        }

        return new ManagedProjectRecord(
            guid, hrid, name, desc, projType, accessType, canDownload,
            repoGuid, repoPath, srcGuid, url, localPath,
            createdBy, createdByGuid, createdAt, modifiedBy, modifiedByGuid, modifiedAt,
            permissions, parameters, items, sharing);
    }

    // -----------------------------------------------------------------------
    // get_vcs_status (strictly read-only & non-modal: status | history | diff)
    // -----------------------------------------------------------------------

    private static void GetVcsStatus(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string action = (ObjectEdits.Text(input, "action") ?? "status").Trim().ToLowerInvariant();
        if (action is not ("status" or "history" or "diff"))
        {
            throw OperationException.BadInput("Unsupported action " + SchEdit.Quote(action) + "; use status, history, or diff.");
        }

        string? documentPathRaw = ObjectEdits.Text(input, "document_path")?.Trim();
        string? documentPath = null;
        if (!string.IsNullOrWhiteSpace(documentPathRaw))
        {
            if (!A365Helpers.IsSafeLocalFilePath(documentPathRaw) ||
                !ReadOperations.TryNormalizeAbsolutePath(documentPathRaw, out string normDoc))
            {
                throw OperationException.BadInput("document_path must be a local drive file path without UNC, device, ADS, or traversal segments.");
            }

            documentPath = normDoc;
        }

        if (action == "diff" && string.IsNullOrWhiteSpace(documentPath))
        {
            throw OperationException.BadInput("document_path is required when action=diff.");
        }

        string? baseRevision = ObjectEdits.Text(input, "base_revision")?.Trim();
        if (!string.IsNullOrEmpty(baseRevision) && !A365Helpers.IsValidVcsRevisionToken(baseRevision))
        {
            throw OperationException.BadInput("base_revision contains invalid characters or starts with '-'.");
        }

        string? targetRevision = ObjectEdits.Text(input, "target_revision")?.Trim();
        if (!string.IsNullOrEmpty(targetRevision) && !A365Helpers.IsValidVcsRevisionToken(targetRevision))
        {
            throw OperationException.BadInput("target_revision contains invalid characters or starts with '-'.");
        }

        int limit = input.TryGetProperty("limit", out JsonElement limEl) && limEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(limEl.GetInt32(), 1, 200)
            : 50;
        int maxDiffChars = input.TryGetProperty("max_diff_chars", out JsonElement mdcEl) && mdcEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(mdcEl.GetInt32(), 512, 65536)
            : 16000;

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();

        var warnings = new List<string>();
        IVcsProject? vcsProj = null;
        try { vcsProj = project.DM_GetVCSProject() as IVcsProject; } catch (Exception ex) { warnings.Add("DM_GetVCSProject failed: " + ex.Message); }

        string workingCopyRoot = string.Empty;
        if (vcsProj != null)
        {
            try { workingCopyRoot = (vcsProj.GetWorkingCopyRoot() ?? string.Empty).Trim(); } catch { }
        }

        // Enforce strict project / working-copy containment for document_path so get_vcs_status
        // can never read arbitrary files outside the open Altium project or its VCS working copy.
        string allowedRoot = !string.IsNullOrWhiteSpace(workingCopyRoot) && A365Helpers.IsSafeLocalFilePath(workingCopyRoot)
            ? ReadOperations.LongPath(workingCopyRoot)
            : (Path.GetDirectoryName(projectPath) ?? string.Empty);

        if (!string.IsNullOrWhiteSpace(documentPath))
        {
            bool inProject = LiveDesign.SamePath(documentPath!, projectPath) ||
                LiveDesign.LogicalDocuments(project).Any(d => LiveDesign.SamePath(d.DM_FullPath() ?? string.Empty, documentPath!));
            bool inWorkingCopy = allowedRoot.Length > 0 && A365Helpers.IsPathUnderDirectory(documentPath!, allowedRoot);
            if (!inProject && !inWorkingCopy)
            {
                throw OperationException.NotFound(
                    "document_not_found",
                    "document_path " + SchEdit.Quote(documentPath!) + " is outside the open project and its VCS working copy.");
            }
        }

        bool vcsActive = vcsProj != null;
        bool connected = false;
        string provider = "none";
        string projectName = string.Empty;
        string repoRoot = string.Empty;
        string userName = string.Empty;
        string currentRev = string.Empty;
        string mergeBaseRev = string.Empty;
        int? aheadCount = null;
        int? behindCount = null;
        bool? workingCopyModified = null;
        bool? needsUpdate = null;

        var documents = new List<(string Path, string Name, string Kind, List<string> Statuses, string Revision, string RepoLoc)>();
        var revisions = new List<(string Revision, string Author, string Date, string Comment, bool CheckedOut, string LifecyclePhase)>();
        VcsDiffRecord? diffRecord = null;

        if (vcsProj == null)
        {
            warnings.Add("Project " + Path.GetFileName(projectPath) + " is not under version control.");
        }
        else
        {
            try { connected = vcsProj.GetConnected(); } catch { }
            try { provider = A365Helpers.CanonicalVcsProvider(vcsProj.ProviderType().ToString()); } catch { }
            try { projectName = (vcsProj.GetProjectName() ?? string.Empty).Trim(); } catch { }
            try { repoRoot = A365Helpers.StripUrlCredentials(vcsProj.GetRepositoryRoot()); } catch { }
            try { userName = (vcsProj.GetUserName() ?? string.Empty).Trim(); } catch { }

            if (vcsProj is IGitVcsProject gitProj)
            {
                try { currentRev = (gitProj.GetCurrentRevision() ?? string.Empty).Trim(); } catch { }
                try { mergeBaseRev = (gitProj.GetMergeBaseRevision() ?? string.Empty).Trim(); } catch { }
                try { aheadCount = gitProj.GetAheadCount(); } catch { }
                try { behindCount = gitProj.GetBehindCount(); } catch { }
                needsUpdate = AltiumSdkCompat.TryGetGitLocalRepoNeedsUpdate(gitProj);
            }

            if (vcsProj is ICloudVCSVcsProject cloudVcs)
            {
                try { workingCopyModified = cloudVcs.GetWorkingCopyModified(); } catch { }
            }

            if (action == "status")
            {
                var docEntries = new List<(string Path, string Name, string Kind)>
                {
                    (projectPath, Path.GetFileName(projectPath), "PROJECT"),
                };
                foreach (IDocument doc in LiveDesign.LogicalDocuments(project))
                {
                    string dp = (doc.DM_FullPath() ?? string.Empty).Trim();
                    if (dp.Length == 0) continue;
                    docEntries.Add((dp, doc.DM_FileName() ?? Path.GetFileName(dp), doc.DM_DocumentKind() ?? string.Empty));
                }

                if (!string.IsNullOrWhiteSpace(documentPath))
                {
                    docEntries = docEntries.Where(d => LiveDesign.SamePath(d.Path, documentPath!)).ToList();
                    if (docEntries.Count == 0)
                    {
                        docEntries.Add((documentPath!, Path.GetFileName(documentPath!), Path.GetExtension(documentPath!).TrimStart('.').ToUpperInvariant()));
                    }
                }

                if (docEntries.Count > MaxVcsDocumentsReturned)
                {
                    warnings.Add($"Truncated VCS document status list from {docEntries.Count} to {MaxVcsDocumentsReturned}.");
                    docEntries = docEntries.Take(MaxVcsDocumentsReturned).ToList();
                }

                foreach (var (dp, dname, dkind) in docEntries)
                {
                    var statuses = new List<string>();
                    try
                    {
                        TVCSStatusSet st = vcsProj.GetLocalStatus(dp);
                        TVCSStatus[]? vals = st.GetValues();
                        if (vals != null && vals.Length > 0)
                        {
                            statuses = A365Helpers.CanonicalVcsStatusTokens(vals.Select(v => v.ToString()));
                        }
                    }
                    catch { }

                    string repoLoc = string.Empty;
                    try
                    {
                        if (vcsProj.CanGetLocationInRepository())
                        {
                            repoLoc = A365Helpers.StripUrlCredentials(vcsProj.GetLocationInRepository(dp));
                        }
                    }
                    catch { }

                    string docRev = string.Empty;
                    try
                    {
                        if (vcsProj is IVcsProject3 v3)
                        {
                            IVcsRevisions? revs = v3.GetLocalRevisions(dp);
                            if (revs != null && revs.GetCount() > 0)
                            {
                                docRev = (revs.GetItems(0)?.GetRevision() ?? string.Empty).Trim();
                            }
                        }
                    }
                    catch { }

                    documents.Add((dp, dname, dkind, statuses, docRev, repoLoc));
                }
            }
            else if (action == "history")
            {
                string targetFile = !string.IsNullOrWhiteSpace(documentPath) ? documentPath! : projectPath;
                try
                {
                    IVcsRevisions? revs = TryGetRevisionsSafe(vcsProj, targetFile, connected, warnings);
                    if (revs != null)
                    {
                        int count = revs.GetCount();
                        int take = Math.Min(count, limit);
                        if (count > limit)
                        {
                            warnings.Add($"Truncated VCS revision history from {count} to {limit} entries.");
                        }

                        for (int i = 0; i < take; i++)
                        {
                            IVcsRevisionInfo? ri = revs.GetItems(i);
                            if (ri == null) continue;
                            revisions.Add((
                                (ri.GetRevision() ?? string.Empty).Trim(),
                                (ri.GetUserName() ?? string.Empty).Trim(),
                                A365Helpers.FormatOleDateUtc(ri.GetDateTime()),
                                (ri.GetComment() ?? string.Empty).Trim(),
                                ri.GetCheckedOut(),
                                (ri.GetLifeCyclePhase() ?? string.Empty).Trim()));
                        }
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("Could not read VCS revision history: " + ex.Message);
                }
            }
            else if (action == "diff")
            {
                diffRecord = BuildNonModalDiff(vcsProj, documentPath!, allowedRoot, connected, baseRevision, targetRevision, maxDiffChars, warnings);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.vcs_status");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("action", action);
        json.WriteBoolean("vcs_active", vcsActive);
        json.WriteBoolean("connected", connected);
        json.WriteString("provider", provider);
        json.WriteString("project_name", projectName);
        json.WriteString("repository_root", repoRoot);
        json.WriteString("working_copy_root", workingCopyRoot);
        json.WriteString("user_name", userName);
        json.WriteString("current_revision", currentRev);
        json.WriteString("merge_base_revision", mergeBaseRev);
        if (aheadCount.HasValue) json.WriteNumber("ahead_count", aheadCount.Value);
        if (behindCount.HasValue) json.WriteNumber("behind_count", behindCount.Value);
        if (workingCopyModified.HasValue) json.WriteBoolean("working_copy_modified", workingCopyModified.Value);
        if (needsUpdate.HasValue) json.WriteBoolean("needs_update", needsUpdate.Value);

        json.WriteStartArray("documents");
        foreach (var d in documents)
        {
            json.WriteStartObject();
            json.WriteString("path", d.Path);
            json.WriteString("name", d.Name);
            json.WriteString("kind", d.Kind);
            WriteStringArray(json, "statuses", d.Statuses);
            json.WriteString("revision", d.Revision);
            json.WriteString("repository_location", d.RepoLoc);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("revisions");
        foreach (var r in revisions)
        {
            json.WriteStartObject();
            json.WriteString("revision", r.Revision);
            json.WriteString("author", r.Author);
            json.WriteString("date", r.Date);
            json.WriteString("comment", r.Comment);
            json.WriteBoolean("checked_out", r.CheckedOut);
            json.WriteString("lifecycle_phase", r.LifecyclePhase);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        if (diffRecord != null)
        {
            json.WritePropertyName("diff");
            json.WriteStartObject();
            json.WriteString("document_path", diffRecord.DocumentPath);
            json.WriteString("base_revision", diffRecord.BaseRevision);
            json.WriteString("target_revision", diffRecord.TargetRevision);
            json.WriteBoolean("is_binary", diffRecord.IsBinary);
            json.WriteBoolean("changed", diffRecord.Changed);
            json.WriteNumber("base_size_bytes", diffRecord.BaseSizeBytes);
            json.WriteNumber("target_size_bytes", diffRecord.TargetSizeBytes);
            json.WriteString("base_sha256", diffRecord.BaseSha256);
            json.WriteString("target_sha256", diffRecord.TargetSha256);
            if (diffRecord.AddedLines.HasValue) json.WriteNumber("added_lines", diffRecord.AddedLines.Value);
            if (diffRecord.RemovedLines.HasValue) json.WriteNumber("removed_lines", diffRecord.RemovedLines.Value);
            if (diffRecord.Truncated.HasValue) json.WriteBoolean("truncated", diffRecord.Truncated.Value);
            if (diffRecord.DiffText != null) json.WriteString("diff_text", diffRecord.DiffText);
            json.WriteEndObject();
        }

        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static bool CanQueryRemoteSilently(IVcsProject vcsProj, bool connected)
    {
        if (vcsProj is IVcsProject3 v3)
        {
            try { return v3.TestConnection(argSilentMode: true); }
            catch { return false; }
        }

        return connected;
    }

    private static IVcsRevisions? TryGetRevisionsSafe(
        IVcsProject vcsProj,
        string targetFile,
        bool connected,
        List<string> warnings)
    {
        IVcsRevisions? revs = null;
        if (vcsProj is IVcsProject3 v3)
        {
            try { revs = v3.GetLocalRevisions(targetFile); }
            catch { }
        }

        if (revs != null && revs.GetCount() > 0)
        {
            return revs;
        }

        if (!CanQueryRemoteSilently(vcsProj, connected))
        {
            warnings.Add("VCS remote is offline or disconnected; skipping remote GetRevisions lookup to avoid blocking dialogs.");
            return revs;
        }

        try
        {
            return vcsProj.GetRevisions(targetFile, null);
        }
        catch (Exception ex)
        {
            warnings.Add("Remote GetRevisions failed: " + ex.Message);
            return revs;
        }
    }

    private static VcsDiffRecord? BuildNonModalDiff(
        IVcsProject vcsProj,
        string documentPath,
        string allowedRoot,
        bool connected,
        string? baseRevision,
        string? targetRevision,
        int maxDiffChars,
        List<string> warnings)
    {
        string resolvedBase = (baseRevision ?? string.Empty).Trim();
        if (resolvedBase.Length == 0)
        {
            IVcsRevisions? revs = TryGetRevisionsSafe(vcsProj, documentPath, connected, warnings);
            if (revs != null && revs.GetCount() > 0)
            {
                resolvedBase = (revs.GetItems(0)?.GetRevision() ?? string.Empty).Trim();
            }
        }

        if (resolvedBase.Length == 0)
        {
            warnings.Add("No base_revision supplied and no committed VCS revision could be resolved for " + Path.GetFileName(documentPath) + ".");
            return null;
        }

        // Non-Git providers (SVN/CloudVCS) may contact remote during GetRevision; verify silent connectivity first.
        if (vcsProj is not IGitVcsProject && !CanQueryRemoteSilently(vcsProj, connected))
        {
            warnings.Add("VCS remote is offline or disconnected; cannot export historical revision non-modally.");
            return null;
        }

        string tempDir = Path.Combine(Path.GetTempPath(), "agent-monkey-vcs-diff-" + Guid.NewGuid().ToString("N"));
        try
        {
            Directory.CreateDirectory(tempDir);
            string ext = A365Helpers.SanitizeFileExtension(documentPath);
            string baseFile = Path.Combine(tempDir, "base" + ext);
            int baseRc = vcsProj.GetRevision(documentPath, resolvedBase, baseFile);
            if (baseRc < 0 || !File.Exists(baseFile))
            {
                warnings.Add($"VCS provider did not export base revision {resolvedBase} for {Path.GetFileName(documentPath)} (rc={baseRc}).");
                return null;
            }

            string targetFile;
            string resolvedTargetLabel;
            if (!string.IsNullOrWhiteSpace(targetRevision))
            {
                resolvedTargetLabel = targetRevision!.Trim();
                targetFile = Path.Combine(tempDir, "target" + ext);
                int targetRc = vcsProj.GetRevision(documentPath, resolvedTargetLabel, targetFile);
                if (targetRc < 0 || !File.Exists(targetFile))
                {
                    warnings.Add($"VCS provider did not export target revision {resolvedTargetLabel} for {Path.GetFileName(documentPath)} (rc={targetRc}).");
                    return null;
                }
            }
            else
            {
                resolvedTargetLabel = "working_copy";
                targetFile = documentPath;
                if (!File.Exists(targetFile))
                {
                    warnings.Add("Working copy file does not exist on disk: " + targetFile);
                    return null;
                }

                // Guard against symlink/reparse point escaping the project/working-copy root.
                var targetInfo = new FileInfo(targetFile);
                if ((targetInfo.Attributes & FileAttributes.ReparsePoint) != 0)
                {
                    FileSystemInfo? resolved = targetInfo.ResolveLinkTarget(returnFinalTarget: true);
                    if (resolved == null || (allowedRoot.Length > 0 && !A365Helpers.IsPathUnderDirectory(resolved.FullName, allowedRoot)))
                    {
                        throw OperationException.BadInput("Refusing to read working-copy symlink pointing outside the project/working-copy root.");
                    }
                }
            }

            long baseSize = new FileInfo(baseFile).Length;
            long targetSize = new FileInfo(targetFile).Length;
            string baseSha = A365Helpers.ComputeSha256Hex(baseFile);
            string targetSha = A365Helpers.ComputeSha256Hex(targetFile);
            bool changed = !string.Equals(baseSha, targetSha, StringComparison.OrdinalIgnoreCase);

            bool isText = A365Helpers.IsTextDiffableFile(documentPath) &&
                baseSize <= MaxTextDiffFileBytes &&
                targetSize <= MaxTextDiffFileBytes;

            if (!isText)
            {
                if (A365Helpers.IsTextDiffableFile(documentPath) && (baseSize > MaxTextDiffFileBytes || targetSize > MaxTextDiffFileBytes))
                {
                    warnings.Add("Text file exceeded 2 MiB inline diff cap; returning binary size and SHA-256 comparison.");
                }

                return new VcsDiffRecord(
                    documentPath, resolvedBase, resolvedTargetLabel,
                    IsBinary: true, changed, baseSize, targetSize, baseSha, targetSha,
                    null, null, null, null);
            }

            string baseText = File.ReadAllText(baseFile, Encoding.UTF8);
            string targetText = File.ReadAllText(targetFile, Encoding.UTF8);
            (int added, int removed, bool trunc, string diffText) = A365Helpers.ComputeCompactTextDiff(baseText, targetText, maxDiffChars);
            return new VcsDiffRecord(
                documentPath, resolvedBase, resolvedTargetLabel,
                IsBinary: false, changed, baseSize, targetSize, baseSha, targetSha,
                added, removed, trunc, diffText);
        }
        catch (OperationException)
        {
            throw;
        }
        catch (Exception ex)
        {
            warnings.Add("Non-modal VCS diff failed: " + ex.Message);
            return null;
        }
        finally
        {
            DeleteTempDirectorySafe(tempDir);
        }
    }

    private static void DeleteTempDirectorySafe(string tempDir)
    {
        if (!Directory.Exists(tempDir)) return;
        try
        {
            foreach (string f in Directory.EnumerateFiles(tempDir, "*", SearchOption.AllDirectories))
            {
                try { File.SetAttributes(f, FileAttributes.Normal); } catch { }
            }

            Directory.Delete(tempDir, recursive: true);
        }
        catch { }
    }

    private static void WriteStringArray(Utf8JsonWriter json, string name, List<string> values)
    {
        json.WriteStartArray(name);
        foreach (string v in values) json.WriteStringValue(v);
        json.WriteEndArray();
    }

    private sealed record ManagedProjectRecord(
        string Guid,
        string Hrid,
        string Name,
        string Description,
        string ProjectType,
        string AccessType,
        bool CanDownload,
        string RepositoryGuid,
        string RepositoryPath,
        string SourceProjectGuid,
        string ProjectUrl,
        string LocalPath,
        string CreatedBy,
        string CreatedByGuid,
        string CreatedAt,
        string ModifiedBy,
        string ModifiedByGuid,
        string ModifiedAt,
        int? Permissions,
        List<(string Name, string Value)> Parameters,
        List<(string Guid, string Hrid, string RelativePath, int Status, string Revision, string ModifiedAt)>? Items,
        List<(string TrusteeGuid, string TrusteeName, int TrusteeType, int AccessRights, string ModifiedAt)>? Sharing);

    private sealed record VcsDiffRecord(
        string DocumentPath,
        string BaseRevision,
        string TargetRevision,
        bool IsBinary,
        bool Changed,
        long BaseSizeBytes,
        long TargetSizeBytes,
        string BaseSha256,
        string TargetSha256,
        int? AddedLines,
        int? RemovedLines,
        bool? Truncated,
        string? DiffText);
}
