#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.A365;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_Library;
using RT_VCSFileNames;
using RT_VcsInterfaces;
using RT_Workspace;
using rt_basic;
using Rt_EDMS;
using Rt_Schematic;
using EdpUtils = EDP.Utils;

namespace AgentMonkey.Altium;

/// <summary>
/// Slice D Altium 365 cloud component placement helper, schematic cloud revision sync
/// (<c>sync_cloud_components</c>), and non-modal VCS write operations (<c>manage_vcs</c>).
/// Strictly non-modal (<c>TEDMS_VaultFlag.edmsWait</c> only, <c>argNeedConfirm: false</c>,
/// <c>TryCheckoutProjectNoUI2</c> via <c>VersionControl</c>, <c>PanelFocusGuard</c> wrapped),
/// reloads open documents cleanly after <c>RevertEx</c>, guards against dirty buffers and
/// symlink/junction traversal, never silently saves Altium documents, and supports
/// <c>dry_run: true</c> on every mutation.
/// </summary>
internal static class A365SyncAndVcsOperations
{
    private const int MaxSyncComponentsReturned = 500;
    private const int MaxVcsWriteFiles = 200;
    private const int MaxCloudParamsCopied = 256;
    private const int SccOperationCanceled = 2;
    private const int SccFileNotAffected = 4;
    private const int SccPartialCommit = 7;

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["sync_cloud_components"] = (input, json) => SyncCloudComponents(client, input, json);
        operations["manage_vcs"] = (input, json) => ManageVcs(client, input, json);
    }

    // -----------------------------------------------------------------------
    // Cloud Schematic Component Placement (used by SheetEdit.create_objects)
    // -----------------------------------------------------------------------

    internal static void ValidateCloudComponentPlacement(
        IClient client,
        string? vaultGuid,
        string? itemGuid,
        string? revisionGuid,
        string? hrid,
        string where,
        List<string> problems)
    {
        int initialProblems = problems.Count;

        if (!string.IsNullOrWhiteSpace(vaultGuid) && !A365Helpers.IsValidNonZeroGuid(vaultGuid))
        {
            problems.Add(where + ".vault_guid must be a valid non-zero GUID.");
        }

        if (!string.IsNullOrWhiteSpace(itemGuid) && !A365Helpers.IsValidNonZeroGuid(itemGuid))
        {
            problems.Add(where + ".item_guid must be a valid non-zero GUID.");
        }

        if (!string.IsNullOrWhiteSpace(revisionGuid) && !A365Helpers.IsValidNonZeroGuid(revisionGuid))
        {
            problems.Add(where + ".revision_guid must be a valid non-zero GUID.");
        }

        if (string.IsNullOrWhiteSpace(itemGuid) &&
            string.IsNullOrWhiteSpace(revisionGuid) &&
            string.IsNullOrWhiteSpace(hrid))
        {
            problems.Add(where + ": cloud component placement requires at least one of item_guid, revision_guid, or hrid.");
            return;
        }

        if (problems.Count > initialProblems) return;

        var warnings = new List<string>();
        (SessionAccountInfo acct, IEDMS_Vault? vault, bool connected, bool cachedOnly) =
            A365ReadOperations.ResolveVaultContext(client, vaultGuid, warnings);
        if (!acct.A365SignedIn || cachedOnly || vault == null || !connected)
        {
            string extra = warnings.Count > 0 ? " (" + string.Join("; ", warnings) + ")" : string.Empty;
            problems.Add(where + ": Altium 365 workspace is disconnected or signed out; cannot resolve cloud component" + extra + ".");
            return;
        }

        (IULB_Item? item, IULB_ItemRevision? rev) =
            A365ReadOperations.ResolveItemAndRevision(vault, itemGuid, revisionGuid, hrid, warnings);
        if (rev == null)
        {
            string extra = warnings.Count > 0 ? " (" + string.Join("; ", warnings) + ")" : string.Empty;
            problems.Add(where + ": no Altium 365 cloud component revision matched the supplied identifier" + extra + ".");
            return;
        }

        if (item == null && string.IsNullOrWhiteSpace(CleanGuidOrEmpty(() => rev.GetItemGUID())))
        {
            problems.Add(where + ": resolved revision has no parent item GUID.");
        }
    }

    internal static ISch_Component LoadCloudSchematicComponent(
        IClient client,
        ISch_ServerInterface server,
        string? requestedVaultGuid,
        string? itemGuidIn,
        string? revGuidIn,
        string? hridIn,
        string where)
    {
        var warnings = new List<string>();
        (SessionAccountInfo acct, IEDMS_Vault? vault, bool connected, bool cachedOnly) =
            A365ReadOperations.ResolveVaultContext(client, requestedVaultGuid, warnings);
        if (!acct.A365SignedIn || cachedOnly || vault == null || !connected)
        {
            throw new OperationException(409, "a365_offline", where + ": Altium 365 workspace is disconnected or signed out.");
        }

        (IULB_Item? item, IULB_ItemRevision? rev) =
            A365ReadOperations.ResolveItemAndRevision(vault, itemGuidIn, revGuidIn, hridIn, warnings);
        if (rev == null)
        {
            string extra = warnings.Count > 0 ? " (" + string.Join("; ", warnings) + ")" : string.Empty;
            throw OperationException.NotFound("cloud_item_not_found", where + ": cloud component revision not found in workspace" + extra + ".");
        }

        string vaultGuid = CleanGuidOrEmpty(() => vault.GetVaultGUID());
        string vaultHrid = SafeStr(() => vault.GetHRID());
        string vaultName = SafeStr(() => vault.GetDescription());
        string resolvedItemGuid = A365Helpers.FirstNonEmpty(CleanGuidOrEmpty(() => item?.GetGUID()), CleanGuidOrEmpty(() => rev.GetItemGUID()));
        string resolvedRevGuid = CleanGuidOrEmpty(() => rev.GetGUID());
        string resolvedItemHrid = A365Helpers.FirstNonEmpty(SafeStr(() => item?.GetHRID()), SafeStr(() => rev.GetItemHRID()), SafeStr(() => rev.GetHRID()));
        string resolvedRevHrid = A365Helpers.FirstNonEmpty(SafeStr(() => rev.GetHRID()), resolvedItemHrid);
        bool explicitRevision = !string.IsNullOrWhiteSpace(revGuidIn);

        // 1. Try Altium's native non-modal vault component loader first (eLibIdentifierKind_VaultName).
        ISch_Component? loaded = TryLoadNativeVaultComponent(
            server, vaultGuid, vaultHrid, vaultName, resolvedRevGuid, resolvedRevHrid, resolvedItemHrid, explicitRevision);

        // 2. Fallback: extract linked .SchLib symbol revision non-modally (edmsWait / cache) into a temp directory and stamp vault provenance.
        if (loaded == null)
        {
            loaded = LoadCloudComponentViaSymbolRevision(server, vault, vaultGuid, item, rev, resolvedItemGuid, resolvedRevGuid, resolvedItemHrid, where);
        }

        if (loaded == null)
        {
            throw new OperationException(
                409,
                "cloud_component_load_failed",
                where + ": could not load schematic symbol for cloud component " + resolvedRevHrid + " (item may have no linked .SchLib symbol revision).");
        }

        // Ensure complete cloud provenance fields are stamped on the placed component.
        try { loaded.SetState_VaultGUID(vaultGuid); } catch { }
        try { if (resolvedItemGuid.Length > 0) loaded.SetState_ItemGUID(resolvedItemGuid); } catch { }
        try { if (resolvedRevGuid.Length > 0) loaded.SetState_RevisionGUID(resolvedRevGuid); } catch { }
        try { if (resolvedItemHrid.Length > 0) loaded.SetState_DesignItemId(resolvedItemHrid); } catch { }
        try { loaded.SetState_UseLibraryName(false); } catch { }

        return loaded;
    }

    private static ISch_Component? TryLoadNativeVaultComponent(
        ISch_ServerInterface server,
        string vaultGuid,
        string vaultHrid,
        string vaultName,
        string revGuid,
        string revHrid,
        string itemHrid,
        bool explicitRevision)
    {
        string[] vaultIds = new[] { vaultHrid, vaultName, vaultGuid }
            .Where(s => !string.IsNullOrWhiteSpace(s))
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToArray();

        // When an explicit older revision_guid was requested, do NOT fall back to itemHrid
        // (which could silently load the latest revision and mis-stamp it with the older GUID).
        string[] designIds = (explicitRevision ? new[] { revGuid, revHrid } : new[] { revGuid, revHrid, itemHrid })
            .Where(s => !string.IsNullOrWhiteSpace(s))
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToArray();

        foreach (string vId in vaultIds)
        {
            foreach (string dId in designIds)
            {
                try
                {
                    ISch_Component? c = PanelFocusGuard.Preserve(() =>
                        server.LoadComponent(TLibIdentifierKind.eLibIdentifierKind_VaultName, vId, dId));
                    if (c == null) continue;

                    if (explicitRevision)
                    {
                        string loadedRev = CleanGuidOrEmpty(() => c.GetState_RevisionGUID());
                        if (loadedRev.Length > 0 && !A365Helpers.SameGuid(loadedRev, revGuid))
                        {
                            continue;
                        }
                    }

                    return c;
                }
                catch { }
            }
        }

        return null;
    }

    private static ISch_Component? LoadCloudComponentViaSymbolRevision(
        ISch_ServerInterface server,
        IEDMS_Vault vault,
        string vaultGuid,
        IULB_Item? item,
        IULB_ItemRevision rev,
        string itemGuid,
        string revGuid,
        string itemHrid,
        string where)
    {
        string tempDir = Path.Combine(Path.GetTempPath(), "agent-monkey-cloud-place-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tempDir);
        try
        {
            IEDMS_VaultFileCache? fileCache = null;
            try { fileCache = EdpUtils.GetEDMS_VaultFileCache(); } catch { }

            string symbolVaultGuid = vaultGuid;
            string symbolItemGuid = string.Empty;
            string symbolRevGuid = string.Empty;
            string? schLibPath = TryExtractSchLibFromRevision(vault, fileCache, rev, revGuid, tempDir);

            if (schLibPath == null)
            {
                try
                {
                    IULB_ItemRevisionLinksResult? linkRes = vault.GetItemRevisionLinks(revGuid, string.Empty, A365ReadOperations.WaitOnlyFlags(), null, null);
                    foreach (IULB_ItemRevisionLink link in AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevisionLink>(linkRes?.GetItemRevisionLinks()))
                    {
                        string childRevGuid = CleanGuidOrEmpty(() => link.GetChildItemRevisionGUID());
                        if (childRevGuid.Length == 0) continue;

                        IEDMS_Vault? childVault = vault;
                        string childVaultGuid = CleanGuidOrEmpty(() => link.GetChildVaultGUID());
                        if (childVaultGuid.Length > 0 && !A365Helpers.SameGuid(childVaultGuid, vaultGuid))
                        {
                            childVault = A365ReadOperations.FindInstalledVaultByGuid(childVaultGuid);
                            if (childVault == null || !A365ReadOperations.IsVaultOnline(childVault, fallbackConnected: false)) continue;
                        }

                        // Pre-check metadata so we never download STEP/PDF/PcbLib child revisions onto the UI thread.
                        if (!RevisionLikelyContainsSchLib(childVault, childRevGuid))
                        {
                            continue;
                        }

                        IULB_ItemRevision? childRevObj = null;
                        try { childRevObj = childVault.ItemRevisionByGUID(childRevGuid); } catch { }
                        string childSub = Path.Combine(tempDir, A365Helpers.SanitizePathSegment(childRevGuid, "sym"));
                        Directory.CreateDirectory(childSub);
                        string? found = TryExtractSchLibFromRevision(childVault, fileCache, childRevObj, childRevGuid, childSub);
                        if (found != null)
                        {
                            schLibPath = found;
                            symbolVaultGuid = childVaultGuid.Length > 0 ? childVaultGuid : vaultGuid;
                            symbolRevGuid = childRevGuid;
                            symbolItemGuid = CleanGuidOrEmpty(() => childRevObj?.GetItemGUID());
                            break;
                        }
                    }
                }
                catch { }
            }

            if (schLibPath == null) return null;

            ISch_Lib? tempLib = null;
            try
            {
                tempLib = server.CreateSchLibrary();
                tempLib.LoadFromFile(schLibPath);
                ISch_Component? sourceSym = FirstSymbolInLibrary(tempLib);
                if (sourceSym == null) return null;

                var comp = (ISch_Component)(sourceSym.Replicate()
                    ?? throw new OperationException(500, "create_failed", where + ": Altium did not replicate cloud symbol."));

                if (symbolVaultGuid.Length > 0) { try { comp.SetState_SymbolVaultGUID(symbolVaultGuid); } catch { } }
                if (symbolItemGuid.Length > 0) { try { comp.SetState_SymbolItemGUID(symbolItemGuid); } catch { } }
                if (symbolRevGuid.Length > 0) { try { comp.SetState_SymbolRevisionGUID(symbolRevGuid); } catch { } }

                string desc = A365Helpers.FirstNonEmpty(SafeStr(() => rev.GetDescription()), SafeStr(() => item?.GetDescription()));
                if (desc.Length > 0) { try { comp.SetState_ComponentDescription(desc); } catch { } }

                // Merge non-system cloud component parameters safely (updating existing ones, skipping Designator/system params).
                try
                {
                    TLocation compLoc = comp.GetState_Location();
                    int pCount = Math.Min(rev.GetParameterCount(), MaxCloudParamsCopied);
                    for (int i = 0; i < pCount; i++)
                    {
                        if (rev.GetIsSystemParameter(i)) continue;
                        string pn = (rev.GetParameterName(i) ?? string.Empty).Trim();
                        string pv = rev.GetParameterValue(i) ?? string.Empty;
                        if (pn.Length == 0 || SheetParameters.IsSystem(pn)) continue;
                        if (string.Equals(pn, "Comment", StringComparison.OrdinalIgnoreCase))
                        {
                            comp.GetState_SchComment()?.SetState_Text(pv);
                            continue;
                        }

                        if (string.Equals(pn, "Description", StringComparison.OrdinalIgnoreCase) && pv.Length > 0)
                        {
                            comp.SetState_ComponentDescription(pv);
                            continue;
                        }

                        if (SheetParameters.IsField(pn)) continue;

                        List<ISch_Parameter> existing = SheetParameters.Named(comp, pn);
                        if (existing.Count > 0)
                        {
                            foreach (ISch_Parameter ep in existing) ep.SetState_Text(pv);
                        }
                        else
                        {
                            var param = (ISch_Parameter)server.SchObjectFactory(TObjectId.eParameter, TObjectCreationMode.eCreate_Default);
                            param.SetState_Name(pn);
                            param.SetState_Text(pv);
                            param.SetState_IsHidden(true);
                            param.SetState_Location(new TLocation { X = compLoc.X, Y = compLoc.Y - (200 * Lengths.CoordsPerMil) });
                            comp.AddSchObject(param);
                        }
                    }
                }
                catch { }

                return comp;
            }
            finally
            {
                if (tempLib != null)
                {
                    try { server.DestroySchLibrary(ref tempLib); } catch { }
                }
            }
        }
        finally
        {
            TryDeleteTempDirectory(tempDir);
        }
    }

    private static bool RevisionLikelyContainsSchLib(IEDMS_Vault vault, string revGuid)
    {
        try
        {
            IULB_DataFoldersResult? dfRes = vault.GetDataFilesForItemRevision(
                revGuid,
                A365ReadOperations.ToReleasedFileTypeSet(new[] { TULB_ReleasedFileType.eReleasedFileType_Released, TULB_ReleasedFileType.eReleasedFileType_Design }),
                A365ReadOperations.WaitOnlyFlags(),
                null,
                null);
            List<IULB_DataFolder> folders = AltiumSdkCompat.ReadInterfaceList<IULB_DataFolder>(dfRes?.GetDataFolders());
            if (folders.Count == 0) return true; // Unknown metadata: let extractor check
            return FolderTreeContainsExtension(folders, ".SchLib", 0);
        }
        catch
        {
            return true;
        }
    }

    private static bool FolderTreeContainsExtension(IEnumerable<IULB_DataFolder> folders, string ext, int depth)
    {
        if (depth > 8) return false;
        foreach (IULB_DataFolder folder in folders)
        {
            try
            {
                int fc = folder.GetFileCount();
                for (int i = 0; i < fc; i++)
                {
                    IULB_DataFile? f = folder.GetFile(i);
                    string loc = A365Helpers.FirstNonEmpty(f?.GetLocation(), f?.GetHRID());
                    if (loc.EndsWith(ext, StringComparison.OrdinalIgnoreCase)) return true;
                }

                int sc = folder.GetFolderCount();
                if (sc > 0)
                {
                    var subs = new List<IULB_DataFolder>(sc);
                    for (int i = 0; i < sc; i++)
                    {
                        IULB_DataFolder? sf = folder.GetFolder(i);
                        if (sf != null) subs.Add(sf);
                    }

                    if (FolderTreeContainsExtension(subs, ext, depth + 1)) return true;
                }
            }
            catch { }
        }

        return false;
    }

    private static string? TryExtractSchLibFromRevision(
        IEDMS_Vault vault,
        IEDMS_VaultFileCache? fileCache,
        IULB_ItemRevision? revObj,
        string revGuid,
        string destDir)
    {
        // Check Altium's local vault cache first (same pattern as A365ReadOperations.DownloadOneRevision)
        if (fileCache != null && revObj != null)
        {
            try
            {
                if (fileCache.IsRevisionDownloaded(vault, revGuid))
                {
                    foreach (TULB_ReleasedFileType ft in new[] { TULB_ReleasedFileType.eReleasedFileType_Released, TULB_ReleasedFileType.eReleasedFileType_Design })
                    {
                        IEDM_FileResult? perType = fileCache.GetItemRevisionCachedFilesPath(vault, revObj, ft);
                        string cachedPath = (perType?.GetFilePath() ?? string.Empty).Trim();
                        if (perType != null && perType.GetSuccess() && cachedPath.Length > 0)
                        {
                            if (File.Exists(cachedPath) && cachedPath.EndsWith(".SchLib", StringComparison.OrdinalIgnoreCase))
                            {
                                return cachedPath;
                            }

                            if (Directory.Exists(cachedPath))
                            {
                                foreach (string f in Directory.EnumerateFiles(cachedPath, "*.SchLib", SearchOption.AllDirectories))
                                {
                                    return f;
                                }
                            }
                        }
                    }
                }
            }
            catch { }
        }

        // Fall back to non-modal download (edmsWait ONLY, uniform T[] constructor across Altium 25-26.12)
        try
        {
            TULB_ReleasedFileTypeSet relTypes = A365ReadOperations.ToReleasedFileTypeSet(new[]
            {
                TULB_ReleasedFileType.eReleasedFileType_Released,
                TULB_ReleasedFileType.eReleasedFileType_Design,
            });
            vault.DownloadDataFilesForItemRevision(revGuid, relTypes, destDir, A365ReadOperations.WaitOnlyFlags(), null, null);
            foreach (string file in Directory.EnumerateFiles(destDir, "*.SchLib", SearchOption.AllDirectories))
            {
                return file;
            }
        }
        catch { }

        return null;
    }

    private static ISch_Component? FirstSymbolInLibrary(ISch_Lib lib)
    {
        ISch_Iterator? iter = lib.SchLibIterator_Create();
        if (iter == null) return null;
        try
        {
            var filter = new TObjectSet(new[] { TObjectId.eSchComponent });
            iter.AddFilter_ObjectSet(ref filter);
            return iter.FirstSchObject() as ISch_Component;
        }
        finally
        {
            lib.SchIterator_Destroy(ref iter);
        }
    }

    // -----------------------------------------------------------------------
    // sync_cloud_components
    // -----------------------------------------------------------------------

    private static void SyncCloudComponents(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        if (action is not ("check_status" or "update_revisions"))
        {
            throw OperationException.BadInput("Unsupported sync_cloud_components action " + SchEdit.Quote(action) + "; use check_status or update_revisions.");
        }

        string? docPathRaw = ObjectEdits.Text(input, "document_path")?.Trim();
        string? projPathRaw = ObjectEdits.Text(input, "project_path")?.Trim();
        if (string.IsNullOrWhiteSpace(docPathRaw) && string.IsNullOrWhiteSpace(projPathRaw))
        {
            throw OperationException.BadInput("Supply either document_path (.SchDoc) or project_path (.PrjPcb) for sync_cloud_components.");
        }

        if (!string.IsNullOrWhiteSpace(docPathRaw) && !string.IsNullOrWhiteSpace(projPathRaw))
        {
            throw OperationException.BadInput("Supply only one of document_path or project_path, not both.");
        }

        List<string> designatorFilter = ReadStrictStringList(input, "designators", 128);
        List<string> objectIdFilter = ReadStrictStringList(input, "object_ids", 128);
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        var notes = new List<string>();
        var warnings = new List<string>();
        var sheets = new List<(string Path, ISch_Document Doc)>();
        var skippedClosedSheets = new List<string>();

        if (!string.IsNullOrWhiteSpace(docPathRaw))
        {
            string normDoc = ReadOperations.RequireAbsolutePath(input, "document_path");
            if (action == "update_revisions" && !dryRun)
            {
                // Ensure document is open as a client IServerDocument so save_documents works cleanly afterwards.
                SchEdit.OpenClientDocument(client, normDoc);
            }

            ISch_Document doc = LiveDesign.RequireSchematic(normDoc, load: true);
            sheets.Add((normDoc, doc));
        }
        else
        {
            string normProj = ReadOperations.RequireAbsolutePath(input, "project_path");
            IProject proj = LiveDesign.RequireOpenProject(normProj);
            ISch_ServerInterface schServer = LiveDesign.SchServer;
            int logCount = proj.DM_LogicalDocumentCount();
            for (int i = 0; i < logCount; i++)
            {
                IDocument? d = proj.DM_LogicalDocuments(i);
                if (d == null) continue;
                string p = (d.DM_FullPath() ?? string.Empty).Trim();
                if (!p.EndsWith(".SchDoc", StringComparison.OrdinalIgnoreCase)) continue;
                if (schServer.GetSchDocumentByPath(p) is ISch_Document openSheet)
                {
                    sheets.Add((p, openSheet));
                }
                else
                {
                    skippedClosedSheets.Add(Path.GetFileName(p));
                }
            }
        }

        if (sheets.Count == 0)
        {
            warnings.Add("No open .SchDoc documents found in the target scope (open schematic sheets first before syncing).");
        }
        else if (skippedClosedSheets.Count > 0)
        {
            string preview = string.Join(", ", skippedClosedSheets.Take(10));
            if (skippedClosedSheets.Count > 10) preview += $" (+{skippedClosedSheets.Count - 10} more)";
            warnings.Add($"Skipped {skippedClosedSheets.Count} closed .SchDoc sheet(s) in project ({preview}); open them first if you want them scanned/updated.");
        }

        SessionAccountInfo acct = AccountAndLicenseProbe.Read(client);
        bool connected = acct.WorkspaceConnected;
        try { connected = connected || (EdpUtils.GetDXPServerManager()?.IsConnected() ?? false); } catch { }
        bool cachedOnly = !acct.A365SignedIn || !connected;

        if (action == "update_revisions" && cachedOnly && !dryRun)
        {
            throw new OperationException(
                409,
                "a365_offline",
                "Cannot execute sync_cloud_components(update_revisions): Altium 365 workspace is disconnected or signed out.");
        }

        var desSet = designatorFilter.Count > 0 ? new HashSet<string>(designatorFilter, StringComparer.OrdinalIgnoreCase) : null;
        var idSet = objectIdFilter.Count > 0 ? new HashSet<string>(objectIdFilter, StringComparer.OrdinalIgnoreCase) : null;
        bool hasFilter = desSet != null || idSet != null;

        var vaultCache = new Dictionary<string, IEDMS_Vault?>(StringComparer.OrdinalIgnoreCase);
        var stateMaps = new Dictionary<string, Dictionary<string, string>>(StringComparer.OrdinalIgnoreCase);
        var latestCache = new Dictionary<string, (string RevGuid, string RevHrid, string State)>(StringComparer.OrdinalIgnoreCase);

        var targets = CollectCloudComponents(sheets, desSet, idSet, cachedOnly, vaultCache, stateMaps, latestCache, warnings);

        // Report unmatched filter entries clearly so typos are never silently ignored.
        if (desSet != null)
        {
            var matchedDes = new HashSet<string>(targets.Select(t => t.Designator), StringComparer.OrdinalIgnoreCase);
            List<string> missingDes = designatorFilter.Where(d => !matchedDes.Contains(d)).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
            if (missingDes.Count > 0)
            {
                warnings.Add($"Requested designator(s) did not match any cloud-linked component in open sheet(s): {string.Join(", ", missingDes.Take(20))}.");
            }
        }

        if (idSet != null)
        {
            var matchedIds = new HashSet<string>(targets.Select(t => t.ObjectId), StringComparer.OrdinalIgnoreCase);
            List<string> missingIds = objectIdFilter.Where(id => !matchedIds.Contains(id)).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
            if (missingIds.Count > 0)
            {
                warnings.Add($"Requested object_id(s) did not match any cloud-linked component in open sheet(s): {string.Join(", ", missingIds.Take(20))}.");
            }
        }

        int outOfDateBefore = targets.Count(t => t.NeedsUpdate);
        int updatedCount = 0;
        int upToDateCount = targets.Count(t => !t.NeedsUpdate && t.RevisionStatus == "up_to_date");
        int errorCount = 0;
        bool docModified = false;

        if (cachedOnly)
        {
            warnings.Add(action == "update_revisions"
                ? "Altium 365 workspace is disconnected or signed out; dry-run shows cached status only (a live update_revisions call will fail with a365_offline)."
                : "Altium 365 workspace is disconnected or signed out; reporting cached component revision status only.");
        }

        if (action == "update_revisions")
        {
            if (dryRun)
            {
                notes.Add($"Dry-run: scanned {sheets.Count} open schematic sheet(s); found {targets.Count} matching cloud component(s), {outOfDateBefore} out of date.");
            }
            else if (targets.Count == 0)
            {
                notes.Add("No matching cloud-linked schematic components found to update.");
            }
            else
            {
                updatedCount = 0;
                upToDateCount = 0;
                errorCount = 0;

                foreach (CloudCompEntry entry in targets) entry.Updated = false;

                foreach (var sheetGroup in targets.GroupBy(t => t.SheetPath, StringComparer.OrdinalIgnoreCase))
                {
                    ISch_Document sheetDoc = sheetGroup.First().SheetDoc;
                    int sheetUpdated = 0;
                    try
                    {
                        PanelFocusGuard.Preserve(() =>
                        {
                            if (!hasFilter)
                            {
                                sheetDoc.UpdatePartsToLatestRevision(
                                    TUpdatePartTarget.eAll,
                                    null,
                                    argNeedConfirm: false,
                                    argClearMessages: false,
                                    out int u,
                                    out int utd,
                                    out int err);
                                sheetUpdated += Math.Max(0, u);
                                updatedCount += Math.Max(0, u);
                                upToDateCount += Math.Max(0, utd);
                                errorCount += Math.Max(0, err);
                            }
                            else
                            {
                                SchEdit.InProcess(client, () =>
                                {
                                    foreach (CloudCompEntry entry in sheetGroup)
                                    {
                                        // Skip sibling parts of a multi-part component already updated by an earlier call in this batch.
                                        string liveRev = CleanGuidOrEmpty(() => entry.Component.GetState_RevisionGUID());
                                        if (!A365Helpers.SameGuid(liveRev, entry.CurrentRevisionGuid))
                                        {
                                            entry.Updated = true;
                                            continue;
                                        }

                                        sheetDoc.UpdatePartsToLatestRevision(
                                            TUpdatePartTarget.eContext,
                                            entry.Component,
                                            argNeedConfirm: false,
                                            argClearMessages: false,
                                            out int u,
                                            out int utd,
                                            out int err);
                                        sheetUpdated += Math.Max(0, u);
                                        updatedCount += Math.Max(0, u);
                                        upToDateCount += Math.Max(0, utd);
                                        errorCount += Math.Max(0, err);
                                        if (u > 0) entry.Updated = true;
                                    }
                                });
                            }
                        });

                        bool anyRevChangedOnSheet = false;
                        foreach (CloudCompEntry entry in sheetGroup)
                        {
                            string afterRev = CleanGuidOrEmpty(() => entry.Component.GetState_RevisionGUID());
                            if (!A365Helpers.SameGuid(afterRev, entry.CurrentRevisionGuid))
                            {
                                anyRevChangedOnSheet = true;
                                entry.Updated = true;
                                entry.CurrentRevisionGuid = afterRev;
                                entry.CurrentRevisionHrid = SafeStr(() => entry.Component.GetState_RevisionHRID());
                                entry.CurrentState = SafeStr(() => entry.Component.GetState_RevisionState());
                                entry.NeedsUpdate = !string.IsNullOrWhiteSpace(entry.LatestRevisionGuid) &&
                                    !A365Helpers.SameGuid(afterRev, entry.LatestRevisionGuid);
                                entry.RevisionStatus = entry.NeedsUpdate ? "out_of_date" : "up_to_date";
                            }
                        }

                        if (sheetUpdated > 0 || anyRevChangedOnSheet)
                        {
                            docModified = true;
                            try { sheetDoc.GraphicallyInvalidate(); } catch { }
                            try { client.GetDocumentByPath(sheetGroup.Key)?.SetModified(true); } catch { }
                        }
                    }
                    catch (Exception ex)
                    {
                        errorCount++;
                        warnings.Add($"UpdatePartsToLatestRevision failed on {sheetGroup.Key}: " + A365Helpers.SanitizeServerError(ex.Message));
                    }
                }

                notes.Add($"Updated {updatedCount} cloud component(s) in memory ({upToDateCount} already up to date, {errorCount} error(s)). Documents were NOT auto-saved; sync sits outside object-batch Ctrl+Z Undo.");
            }
        }

        int outOfDateFinal = targets.Count(t => t.NeedsUpdate);
        if (targets.Count > MaxSyncComponentsReturned)
        {
            warnings.Add($"Truncated returned components list from {targets.Count} to {MaxSyncComponentsReturned}.");
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.cloud_component_sync");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("document_modified", docModified);
        json.WriteNumber("scanned_documents", sheets.Count);
        json.WriteNumber("total_cloud_components", targets.Count);
        json.WriteNumber("out_of_date_count", outOfDateFinal);
        json.WriteNumber("updated_count", updatedCount);
        json.WriteNumber("up_to_date_count", upToDateCount);
        json.WriteNumber("error_count", errorCount);

        json.WriteStartArray("components");
        foreach (CloudCompEntry c in targets.Take(MaxSyncComponentsReturned))
        {
            json.WriteStartObject();
            json.WriteString("document_path", c.SheetPath);
            json.WriteString("object_id", c.ObjectId);
            json.WriteString("designator", c.Designator);
            json.WriteString("comment", c.Comment);
            json.WriteString("vault_guid", c.VaultGuid);
            json.WriteString("item_guid", c.ItemGuid);
            json.WriteString("current_revision_guid", c.CurrentRevisionGuid);
            json.WriteString("current_revision_hrid", c.CurrentRevisionHrid);
            json.WriteString("current_state", c.CurrentState);
            json.WriteString("latest_revision_guid", c.LatestRevisionGuid);
            json.WriteString("latest_revision_hrid", c.LatestRevisionHrid);
            json.WriteString("latest_state", c.LatestState);
            json.WriteString("revision_status", c.RevisionStatus);
            json.WriteBoolean("needs_update", c.NeedsUpdate);
            if (c.Updated.HasValue) json.WriteBoolean("updated", c.Updated.Value);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        WriteStringArray(json, "notes", notes);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static List<CloudCompEntry> CollectCloudComponents(
        List<(string Path, ISch_Document Doc)> sheets,
        HashSet<string>? desFilter,
        HashSet<string>? idFilter,
        bool cachedOnly,
        Dictionary<string, IEDMS_Vault?> vaultCache,
        Dictionary<string, Dictionary<string, string>> stateMaps,
        Dictionary<string, (string RevGuid, string RevHrid, string State)> latestCache,
        List<string> warnings)
    {
        var results = new List<CloudCompEntry>();

        foreach ((string sheetPath, ISch_Document doc) in sheets)
        {
            ISch_Iterator? iter = doc.SchIterator_Create();
            if (iter == null) continue;
            try
            {
                var filter = new TObjectSet(new[] { TObjectId.eSchComponent });
                iter.AddFilter_ObjectSet(ref filter);
                for (ISch_BasicContainer? obj = iter.FirstSchObject() as ISch_BasicContainer; obj != null; obj = iter.NextSchObject() as ISch_BasicContainer)
                {
                    if (obj is not ISch_Component comp) continue;
                    string vGuid = CleanGuidOrEmpty(() => comp.GetState_VaultGUID());
                    string iGuid = CleanGuidOrEmpty(() => comp.GetState_ItemGUID());
                    if (vGuid.Length == 0 || iGuid.Length == 0) continue;

                    string objId = SafeStr(() => comp.GetState_UniqueId());
                    string des = SafeStr(() => comp.GetState_SchDesignator()?.GetState_Text());
                    if (desFilter != null && !desFilter.Contains(des)) continue;
                    if (idFilter != null && !idFilter.Contains(objId)) continue;

                    string comment = SafeStr(() => comp.GetState_SchComment()?.GetState_Text());
                    string curRevGuid = CleanGuidOrEmpty(() => comp.GetState_RevisionGUID());
                    string curRevHrid = SafeStr(() => comp.GetState_RevisionHRID());
                    string curState = SafeStr(() => comp.GetState_RevisionState());
                    string cachedStatus = A365Helpers.NormalizeRevisionStatus(SafeStr(() => comp.GetState_RevisionStatus()));

                    string latestGuid = string.Empty;
                    string latestHrid = string.Empty;
                    string latestState = string.Empty;
                    string status = cachedStatus.Length > 0 ? cachedStatus : (cachedOnly ? "offline" : "unknown");
                    bool needsUpdate = status == "out_of_date";

                    if (!cachedOnly)
                    {
                        string cacheKey = A365Helpers.NormalizeGuid(vGuid) + "|" + A365Helpers.NormalizeGuid(iGuid);
                        if (!latestCache.TryGetValue(cacheKey, out var latest))
                        {
                            latest = LookupLatestRevision(vGuid, iGuid, vaultCache, stateMaps, warnings);
                            latestCache[cacheKey] = latest;
                        }

                        latestGuid = latest.RevGuid;
                        latestHrid = latest.RevHrid;
                        latestState = latest.State;
                        if (latestGuid.Length > 0)
                        {
                            needsUpdate = !A365Helpers.SameGuid(curRevGuid, latestGuid);
                            status = needsUpdate ? "out_of_date" : "up_to_date";
                        }
                    }

                    results.Add(new CloudCompEntry(
                        sheetPath, doc, comp, objId, des, comment, vGuid, iGuid,
                        curRevGuid, curRevHrid, curState, latestGuid, latestHrid, latestState,
                        status, needsUpdate));
                }
            }
            finally
            {
                doc.SchIterator_Destroy(ref iter);
            }
        }

        return results;
    }

    private static (string RevGuid, string RevHrid, string State) LookupLatestRevision(
        string vaultGuid,
        string itemGuid,
        Dictionary<string, IEDMS_Vault?> vaultCache,
        Dictionary<string, Dictionary<string, string>> stateMaps,
        List<string> warnings)
    {
        try
        {
            string vk = A365Helpers.NormalizeGuid(vaultGuid);
            if (!vaultCache.TryGetValue(vk, out IEDMS_Vault? vault))
            {
                vault = A365ReadOperations.FindInstalledVaultByGuid(vaultGuid);
                if (vault != null && !A365ReadOperations.IsVaultOnline(vault, fallbackConnected: false)) vault = null;
                vaultCache[vk] = vault;
            }

            if (vault == null) return (string.Empty, string.Empty, string.Empty);

            if (!stateMaps.TryGetValue(vk, out Dictionary<string, string>? stateMap))
            {
                stateMap = A365ReadOperations.BuildLifecycleStateNameMap(vault, warnings);
                stateMaps[vk] = stateMap;
            }

            IULB_ItemRevision? last = vault.GetLastItemRevision(itemGuid);
            if (last == null) return (string.Empty, string.Empty, string.Empty);

            return (
                CleanGuidOrEmpty(() => last.GetGUID()),
                SafeStr(() => last.GetHRID()),
                A365ReadOperations.ResolveLifecycleName(CleanGuidOrEmpty(() => last.GetLifeCycleStateGUID()), stateMap));
        }
        catch
        {
            return (string.Empty, string.Empty, string.Empty);
        }
    }

    // -----------------------------------------------------------------------
    // manage_vcs (strictly non-modal VCS writes & network operations)
    // -----------------------------------------------------------------------

    private static void ManageVcs(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        if (action is not ("fetch" or "checkout_project" or "commit" or "push" or "lock" or "unlock" or "revert"))
        {
            throw OperationException.BadInput("Unsupported manage_vcs action " + SchEdit.Quote(action) + ".");
        }

        string? projectPathRaw = ObjectEdits.Text(input, "project_path")?.Trim();
        string? projectGuid = ObjectEdits.Text(input, "project_guid")?.Trim();
        string? destDirRaw = ObjectEdits.Text(input, "destination_dir")?.Trim();
        bool hasRevisionId = input.TryGetProperty("revision_id", out JsonElement revIdEl) && revIdEl.ValueKind == JsonValueKind.Number;
        int revisionId = hasRevisionId ? Math.Max(-1, revIdEl.GetInt32()) : -1;
        List<string> filePathsRaw = ReadStrictStringList(input, "file_paths", 1024);
        string? message = ObjectEdits.Text(input, "message");
        string? revertOnRejectRev = ObjectEdits.Text(input, "revert_on_reject_revision")?.Trim();
        bool hasAllowUnsaved = input.TryGetProperty("allow_unsaved_open_docs", out JsonElement allowUnsavedEl) && allowUnsavedEl.ValueKind == JsonValueKind.True;
        bool allowUnsaved = ObjectEdits.Flag(input, "allow_unsaved_open_docs") ?? false;
        bool hasForceRevert = input.TryGetProperty("force_revert_modified", out JsonElement forceRevEl) && forceRevEl.ValueKind == JsonValueKind.True;
        bool forceRevertModified = ObjectEdits.Flag(input, "force_revert_modified") ?? false;
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        // Unconditional cross-action parameter & sanitization validation BEFORE connectivity/Altium checks
        if (A365Helpers.ContainsDisallowedControlChar(message) || (message != null && message.Length > 4000))
        {
            throw OperationException.BadInput("message must be <= 4000 characters and contain no NUL or disallowed control characters.");
        }

        if (!string.IsNullOrWhiteSpace(revertOnRejectRev))
        {
            if (action != "push")
            {
                throw OperationException.BadInput("revert_on_reject_revision is only valid for action=\"push\".");
            }

            if (!A365Helpers.IsValidVcsRevisionToken(revertOnRejectRev))
            {
                throw OperationException.BadInput("revert_on_reject_revision contains invalid characters or starts with '-'.");
            }
        }

        if (action != "checkout_project")
        {
            if (!string.IsNullOrWhiteSpace(projectGuid) || !string.IsNullOrWhiteSpace(destDirRaw) || (hasRevisionId && revisionId != -1))
            {
                throw OperationException.BadInput("project_guid, destination_dir, and revision_id are only valid for action=\"checkout_project\".");
            }
        }
        else if (!string.IsNullOrWhiteSpace(projectPathRaw))
        {
            throw OperationException.BadInput("project_path is not valid for action=\"checkout_project\" (supply project_guid and destination_dir).");
        }

        if (!A365Helpers.VcsWriteRequiresFiles(action) && filePathsRaw.Count > 0)
        {
            throw OperationException.BadInput("file_paths is only valid for commit, lock, unlock, and revert.");
        }

        if (hasAllowUnsaved && action != "commit")
        {
            throw OperationException.BadInput("allow_unsaved_open_docs is only valid for action=\"commit\".");
        }

        if (hasForceRevert && action != "revert")
        {
            throw OperationException.BadInput("force_revert_modified is only valid for action=\"revert\".");
        }

        if (A365Helpers.VcsWriteRequiresProjectPath(action) && string.IsNullOrWhiteSpace(projectPathRaw))
        {
            throw OperationException.BadInput("project_path is required for manage_vcs action=" + action + ".");
        }

        if (action == "checkout_project")
        {
            if (string.IsNullOrWhiteSpace(projectGuid) || !A365Helpers.IsValidNonZeroGuid(projectGuid))
            {
                throw OperationException.BadInput("project_guid (valid non-zero GUID) is required for action=checkout_project.");
            }

            if (string.IsNullOrWhiteSpace(destDirRaw) || !A365Helpers.IsSafeDestinationDirectory(destDirRaw))
            {
                throw OperationException.BadInput("destination_dir must be a non-root local drive directory path without UNC, device, reserved names, ADS, or traversal segments.");
            }
        }

        if (A365Helpers.VcsWriteRequiresFiles(action))
        {
            if (filePathsRaw.Count == 0)
            {
                throw OperationException.BadInput("file_paths (at least one explicit file path inside the project/working copy) is required for action=" + action + ".");
            }

            if (filePathsRaw.Count > MaxVcsWriteFiles)
            {
                throw OperationException.BadInput($"file_paths cannot exceed {MaxVcsWriteFiles} entries.");
            }

            foreach (string fp in filePathsRaw)
            {
                if (!A365Helpers.IsSafeLocalFilePath(fp))
                {
                    throw OperationException.BadInput("file_paths entry must be a safe local drive file path: " + SchEdit.Quote(fp));
                }

                if (A365Helpers.ContainsVcsMetadataSegment(fp))
                {
                    throw OperationException.BadInput("file_paths entry must not reference internal .git or .svn metadata directories: " + SchEdit.Quote(fp));
                }
            }
        }

        if (action == "commit" && string.IsNullOrWhiteSpace(message))
        {
            throw OperationException.BadInput("message (non-empty commit comment) is required for action=commit.");
        }

        var notes = new List<string>();
        var warnings = new List<string>();
        var affectedFiles = new List<string>();
        bool mutated = false;
        bool vcsActive = false;
        bool connected = false;
        string provider = "none";
        string projectPath = string.Empty;
        string currentRev = string.Empty;
        int? aheadCount = null;
        int? behindCount = null;
        bool? needsUpdate = null;
        string? destDirOut = null;

        if (action == "checkout_project")
        {
            string destDir = ReadOperations.LongPath(Path.GetFullPath(destDirRaw!));
            destDirOut = destDir;

            if (File.Exists(destDir))
            {
                throw OperationException.BadInput("destination_dir points to an existing regular file: " + destDir);
            }

            if (A365Helpers.HasReparsePointInPath(destDir))
            {
                throw OperationException.BadInput("destination_dir or one of its parent directories is a symlink or junction.");
            }

            if (Directory.Exists(destDir) && Directory.EnumerateFileSystemEntries(destDir).Any())
            {
                throw OperationException.BadInput("destination_dir must be empty or not yet exist for action=checkout_project.");
            }

            // Reject overlap with Altium's internal vault cache (matches download_cloud_item safety).
            try
            {
                string? cacheBase = EdpUtils.GetEDMS_VaultFileCache()?.GetCacheBasePath();
                if (!string.IsNullOrWhiteSpace(cacheBase) && A365Helpers.PathsOverlap(destDir, cacheBase!))
                {
                    throw OperationException.BadInput("destination_dir must not point inside or overlap Altium's internal vault cache (" + cacheBase + ").");
                }
            }
            catch (OperationException) { throw; }
            catch { }

            SessionAccountInfo acct = AccountAndLicenseProbe.Read(client);
            IEDMS_DXPServerManager? srvMgr = null;
            IEDMS_ManagedProjectsService? projSvc = null;
            try { srvMgr = EdpUtils.GetDXPServerManager(); } catch { }
            connected = acct.WorkspaceConnected || (srvMgr?.IsConnected() ?? false);
            if (acct.A365SignedIn && connected && srvMgr != null)
            {
                try { projSvc = srvMgr.GetProjectsService(); } catch { }
            }

            if (!acct.A365SignedIn || !connected || projSvc == null)
            {
                if (dryRun)
                {
                    warnings.Add("Altium 365 workspace is disconnected or signed out; validated checkout_project inputs locally only (a live call will fail with a365_offline).");
                    WriteManageVcsResult(json, action, dryRun, mutated, vcsActive, connected, provider, projectPath, projectGuid, destDirOut, currentRev, aheadCount, behindCount, needsUpdate, affectedFiles, notes, warnings);
                    return;
                }

                throw new OperationException(409, "a365_offline", "Cannot execute checkout_project: Altium 365 workspace is disconnected or signed out.");
            }

            IEDMS_ManagedProject? managedProj;
            string getErr = string.Empty;
            try
            {
                managedProj = projSvc.GetProjectByGUID(projectGuid!, out getErr);
            }
            catch (Exception ex)
            {
                throw new OperationException(409, "vcs_checkout_failed", "GetProjectByGUID failed: " + A365Helpers.SanitizeServerError(ex.Message));
            }

            if (managedProj == null)
            {
                throw OperationException.NotFound("managed_project_not_found", "No Altium 365 managed project matched project_guid " + projectGuid + ": " + A365Helpers.SanitizeServerError(getErr));
            }

            bool canDownload = false;
            try { canDownload = managedProj.GetCanDownload(); } catch { canDownload = false; }
            if (!canDownload)
            {
                throw new OperationException(409, "a365_permission_denied", "Current user does not have download/checkout permission on managed project " + projectGuid + ".");
            }

            string repoGuid = CleanGuidOrEmpty(() => managedProj.GetRepositoryGUID());
            string repoPath = SafeStr(() => managedProj.GetRepositoryPath());
            string serverGuid = CleanGuidOrEmpty(() => srvMgr?.GetEnterpriseVault()?.GetVaultGUID());

            // Resolve IVcsBasedProjectCommands from Altium's VersionControl server module (AD25/Altium 26.1/Altium 26.12).
            IVcsBasedProjectCommands? vcsCmds = AltiumSdkCompat.TryGetVcsBasedProjectCommands(client);
            if (vcsCmds == null)
            {
                throw new OperationException(409, "vcs_actions_unavailable", "Altium VersionControl IVcsBasedProjectCommands service is unavailable.");
            }

            IVcsDesignVault? designVault = ResolveDesignVault(vcsCmds, repoGuid, repoPath);
            if (designVault == null)
            {
                throw new OperationException(409, "vcs_design_vault_not_found", "Could not resolve VCS design vault for managed project " + projectGuid + ".");
            }

            vcsActive = true;
            provider = A365Helpers.CanonicalVcsProvider(SafeStr(() => designVault.GetProviderType().ToString()));

            if (dryRun)
            {
                notes.Add($"Dry-run: would silently check out managed project {SafeStr(() => managedProj.GetName())} ({projectGuid}) into {destDir} via TryCheckoutProjectNoUI2.");
            }
            else
            {
                bool createdDest = !Directory.Exists(destDir);
                Directory.CreateDirectory(destDir);
                bool ok = false;
                try
                {
                    ok = PanelFocusGuard.Preserve(() =>
                        vcsCmds.TryCheckoutProjectNoUI2(
                            designVault,
                            projectGuid!,
                            serverGuid,
                            destDir,
                            repoPath,
                            string.Empty,
                            revisionId,
                            argNeedLoadHistory: false));
                }
                catch (Exception ex)
                {
                    CleanupEmptyCreatedDir(destDir, createdDest);
                    throw new OperationException(409, "vcs_checkout_failed", "TryCheckoutProjectNoUI2 failed: " + A365Helpers.SanitizeServerError(ex.Message));
                }

                if (!ok)
                {
                    CleanupEmptyCreatedDir(destDir, createdDest);
                    throw new OperationException(409, "vcs_checkout_failed", "TryCheckoutProjectNoUI2 returned false for managed project " + projectGuid + ".");
                }

                mutated = true;
                notes.Add($"Checked out managed project {SafeStr(() => managedProj.GetName())} into {destDir}.");
                FindCheckedOutProjects(destDir, affectedFiles, maxDepth: 2);
                if (affectedFiles.Count == 1)
                {
                    projectPath = affectedFiles[0];
                }
            }

            WriteManageVcsResult(json, action, dryRun, mutated, vcsActive, connected, provider, projectPath, projectGuid, destDirOut, currentRev, aheadCount, behindCount, needsUpdate, affectedFiles, notes, warnings);
            return;
        }

        // Project-scoped VCS operations: fetch, commit, push, lock, unlock, revert
        projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        IProject proj = LiveDesign.RequireOpenProject(projectPath);
        projectPath = proj.DM_ProjectFullPath();
        IVcsProject? vcsProj = null;
        try { vcsProj = proj.DM_GetVCSProject() as IVcsProject; } catch { }

        if (vcsProj == null)
        {
            if (dryRun)
            {
                warnings.Add("Project " + projectPath + " has no active VCS binding.");
                WriteManageVcsResult(json, action, dryRun, mutated, vcsActive, connected, provider, projectPath, projectGuid, destDirOut, currentRev, aheadCount, behindCount, needsUpdate, affectedFiles, notes, warnings);
                return;
            }

            throw new OperationException(409, "vcs_not_active", "Project " + projectPath + " is not bound to version control.");
        }

        vcsActive = true;
        provider = A365Helpers.CanonicalVcsProvider(SafeStr(() => vcsProj.ProviderType().ToString()));
        string rawWorkingRoot = SafeStr(() => vcsProj.GetWorkingCopyRoot());
        string workingRoot = !string.IsNullOrWhiteSpace(rawWorkingRoot) && A365Helpers.IsSafeDestinationDirectory(rawWorkingRoot)
            ? ReadOperations.LongPath(Path.GetFullPath(rawWorkingRoot))
            : string.Empty;
        string projectDir = Path.GetDirectoryName(projectPath) ?? string.Empty;
        connected = TestVcsConnectionSilently(vcsProj);

        // Normalize and validate explicit file_paths containment, reparse points, and dirty open document checks
        var normalizedFiles = new List<string>();
        if (A365Helpers.VcsWriteRequiresFiles(action))
        {
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string rawFp in filePathsRaw)
            {
                if (!ReadOperations.TryNormalizeAbsolutePath(rawFp, out string norm))
                {
                    throw OperationException.BadInput("Could not normalize file path: " + SchEdit.Quote(rawFp));
                }

                if (Directory.Exists(norm))
                {
                    throw OperationException.BadInput("file_paths entries must be files, not directories: " + SchEdit.Quote(norm));
                }

                bool underRoot = (!string.IsNullOrWhiteSpace(workingRoot) && A365Helpers.IsPathUnderDirectory(norm, workingRoot)) ||
                    (!string.IsNullOrWhiteSpace(projectDir) && A365Helpers.IsPathUnderDirectory(norm, projectDir));
                if (!underRoot)
                {
                    throw OperationException.BadInput("file_paths entry must reside inside the open project or VCS working copy: " + SchEdit.Quote(norm));
                }

                string stopRoot = !string.IsNullOrWhiteSpace(workingRoot) && A365Helpers.IsPathUnderDirectory(norm, workingRoot)
                    ? workingRoot
                    : projectDir;
                if (A365Helpers.HasReparsePointInPath(norm, stopRoot))
                {
                    throw OperationException.BadInput("file_paths entry or a parent directory inside the working copy is a symlink or junction: " + SchEdit.Quote(norm));
                }

                if (action is "lock" or "unlock" && !File.Exists(norm))
                {
                    throw OperationException.NotFound("document_not_found", $"Target file for VCS {action} does not exist on disk: " + norm);
                }

                if (action is "commit" or "revert" && !File.Exists(norm))
                {
                    warnings.Add($"File does not exist on disk (may represent a tracked deletion): {Path.GetFileName(norm)}.");
                }

                if (seen.Add(norm)) normalizedFiles.Add(norm);
            }

            // Dirty open document safety gate (covers .SchDoc, .PcbDoc, AND .PrjPcb/.PrjMbd via DM_ServerDocument).
            if (action is "commit" or "revert")
            {
                List<string> dirtyOpen = FindDirtyOpenDocuments(client, proj, normalizedFiles);
                if (dirtyOpen.Count > 0)
                {
                    bool allowed = (action == "commit" && allowUnsaved) || (action == "revert" && forceRevertModified);
                    if (!allowed)
                    {
                        string flagName = action == "commit" ? "allow_unsaved_open_docs=true" : "force_revert_modified=true";
                        throw new OperationException(
                            409,
                            "unsaved_documents",
                            $"Refusing VCS {action}: open Altium document(s) have unsaved in-memory edits ({string.Join(", ", dirtyOpen)}). Save explicitly with save_documents first or pass {flagName}.");
                    }

                    warnings.Add($"Proceeding with VCS {action} while open document(s) have unsaved edits: {string.Join(", ", dirtyOpen)}.");
                }
            }

            // Before reverting, refuse open documents that do not support non-modal reload (prevents modal prompt).
            if (action == "revert")
            {
                var nonReloadable = new List<string>();
                foreach (string fp in normalizedFiles)
                {
                    IServerDocument? sdoc = FindOpenServerDocument(client, proj, fp);
                    if (sdoc != null)
                    {
                        bool canReload = false;
                        try { canReload = sdoc.SupportsReload(); } catch { }
                        if (!canReload) nonReloadable.Add(Path.GetFileName(fp));
                    }
                }

                if (nonReloadable.Count > 0)
                {
                    throw new OperationException(
                        409,
                        "open_document_cannot_reload",
                        $"Cannot safely revert open document(s) that do not support non-modal reload ({string.Join(", ", nonReloadable)}). Close those document(s) in Altium before reverting.");
                }
            }

            affectedFiles.AddRange(normalizedFiles);
        }

        switch (action)
        {
            case "fetch":
            {
                if (vcsProj is not IVcsProject3 vcs3)
                {
                    throw new OperationException(409, "vcs_unsupported_action", "Current VCS provider (" + provider + ") does not expose non-modal Fetch.");
                }

                if (!connected)
                {
                    if (dryRun)
                    {
                        warnings.Add("VCS remote is offline or unreachable; a live fetch call will fail with vcs_offline.");
                    }
                    else
                    {
                        throw new OperationException(409, "vcs_offline", "Cannot fetch: VCS remote is offline or unreachable.");
                    }
                }

                if (dryRun)
                {
                    notes.Add($"Dry-run: would run non-modal VCS Fetch() on {projectPath} (provider={provider}, connected={connected}).");
                }
                else
                {
                    bool fetched;
                    try
                    {
                        fetched = PanelFocusGuard.Preserve(() => vcs3.Fetch());
                    }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "vcs_fetch_failed", "VCS Fetch failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    if (!fetched)
                    {
                        warnings.Add("VCS Fetch() returned false; remote status may not have updated.");
                    }
                    else
                    {
                        mutated = true;
                        notes.Add("Fetched latest remote VCS state non-modally.");
                    }
                }

                break;
            }

            case "commit":
            {
                bool requiresOnline = vcsProj is not IGitVcsProject;
                if (requiresOnline && !connected)
                {
                    if (dryRun)
                    {
                        warnings.Add($"VCS remote ({provider}) is offline; a live commit call will fail with vcs_offline.");
                    }
                    else
                    {
                        throw new OperationException(409, "vcs_offline", $"Cannot commit to {provider} while offline.");
                    }
                }

                string trimmedMsg = message!.Trim();
                if (dryRun)
                {
                    string previewMsg = A365Helpers.Truncate(trimmedMsg, 120) ?? string.Empty;
                    notes.Add($"Dry-run: would commit {normalizedFiles.Count} file(s) via {provider} with message {SchEdit.Quote(previewMsg)}.");
                }
                else
                {
                    IVcsFileNames vcsFiles = AltiumSdkCompat.CreateVcsFileNames(client, normalizedFiles);
                    int rc;
                    try
                    {
                        rc = PanelFocusGuard.Preserve(() =>
                            vcsProj is ICloudVCSVcsProject cloudVcs
                                ? cloudVcs.CommitNewRevision(vcsFiles, trimmedMsg)
                                : vcsProj.Commit(vcsFiles, trimmedMsg));
                    }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "vcs_commit_failed", "VCS commit failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    mutated = InterpretVcsReturnCode(rc, "commit", "vcs_commit_failed", warnings, notes, normalizedFiles.Count, provider);
                    TryRefreshVcsStatus(client, vcsFiles);
                }

                break;
            }

            case "push":
            {
                if (vcsProj is not IGitVcsProject gitProj)
                {
                    throw new OperationException(409, "vcs_unsupported_action", "action=push is only supported for Git-backed projects (current provider: " + provider + ").");
                }

                if (!connected)
                {
                    if (dryRun)
                    {
                        warnings.Add("Git remote is offline or unreachable; a live push call will fail with vcs_offline.");
                    }
                    else
                    {
                        throw new OperationException(409, "vcs_offline", "Cannot push: Git remote is offline or unreachable.");
                    }
                }

                if (dryRun)
                {
                    int ahead = SafeInt(() => gitProj.GetAheadCount());
                    notes.Add($"Dry-run: would push {ahead} local commit(s) to Git remote.");
                }
                else
                {
                    int rc;
                    try
                    {
                        rc = PanelFocusGuard.Preserve(() =>
                            !string.IsNullOrWhiteSpace(revertOnRejectRev)
                                ? gitProj.Push2(revertOnRejectRev!)
                                : gitProj.Push());
                    }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "vcs_push_failed", "Git push failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    mutated = InterpretVcsReturnCode(rc, "push", "vcs_push_failed", warnings, notes, 0, provider);
                    TryRefreshVcsStatus(client, AltiumSdkCompat.CreateVcsFileNames(client, new[] { projectPath }));
                }

                break;
            }

            case "lock":
            case "unlock":
            {
                TVcsCommand cmd = action == "lock" ? TVcsCommand.cmdLock : TVcsCommand.cmdUnlock;
                foreach (string fp in normalizedFiles)
                {
                    bool supported = true;
                    try { supported = vcsProj.SupportsCommand(cmd, fp); } catch { }
                    if (!supported)
                    {
                        throw new OperationException(409, "vcs_unsupported_action", $"VCS provider ({provider}) does not support {action} on {Path.GetFileName(fp)}.");
                    }
                }

                if (!connected)
                {
                    if (dryRun)
                    {
                        warnings.Add($"VCS remote is offline; a live {action} call will fail with vcs_offline.");
                    }
                    else
                    {
                        throw new OperationException(409, "vcs_offline", $"Cannot {action} VCS file(s) while offline.");
                    }
                }

                if (dryRun)
                {
                    notes.Add($"Dry-run: would {action} {normalizedFiles.Count} file(s) via {provider}.");
                }
                else
                {
                    IVcsFileNames vcsFiles = AltiumSdkCompat.CreateVcsFileNames(client, normalizedFiles);
                    string lockComment = (message ?? string.Empty).Trim();
                    int rc;
                    try
                    {
                        rc = PanelFocusGuard.Preserve(() =>
                            action == "lock"
                                ? vcsProj.Lock(vcsFiles, lockComment)
                                : vcsProj.Unlock(vcsFiles));
                    }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "vcs_lock_failed", $"VCS {action} failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    mutated = InterpretVcsReturnCode(rc, action, "vcs_lock_failed", warnings, notes, normalizedFiles.Count, provider);
                    TryRefreshVcsStatus(client, vcsFiles);
                }

                break;
            }

            case "revert":
            {
                if (dryRun)
                {
                    notes.Add($"Dry-run: would revert {normalizedFiles.Count} file(s) via {provider} and reload any open documents non-modally.");
                }
                else
                {
                    IVcsFileNames vcsFiles = AltiumSdkCompat.CreateVcsFileNames(client, normalizedFiles);
                    string errText = string.Empty;
                    IVcsFileNames? revertedOut = null;
                    try
                    {
                        PanelFocusGuard.Preserve(() =>
                        {
                            errText = vcsProj.RevertEx(vcsFiles, out revertedOut) ?? string.Empty;
                        });
                    }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "vcs_revert_failed", "VCS RevertEx failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    if (!string.IsNullOrWhiteSpace(errText))
                    {
                        throw new OperationException(409, "vcs_revert_failed", "VCS RevertEx failed: " + A365Helpers.SanitizeServerError(errText));
                    }

                    if (revertedOut != null)
                    {
                        affectedFiles.Clear();
                        try
                        {
                            int cnt = revertedOut.GetCount();
                            for (int i = 0; i < cnt; i++)
                            {
                                string item = A365Helpers.StripUrlCredentials(revertedOut.GetItems(i));
                                if (item.Length > 0) affectedFiles.Add(item);
                            }
                        }
                        catch (Exception ex)
                        {
                            warnings.Add("Could not enumerate reverted file list: " + A365Helpers.SanitizeServerError(ex.Message));
                        }
                    }

                    mutated = revertedOut == null || affectedFiles.Count > 0;

                    // Reload any reverted open documents cleanly so Altium never pops "File modified outside editor".
                    int reloaded = 0;
                    foreach (string revertedPath in affectedFiles)
                    {
                        IServerDocument? sdoc = FindOpenServerDocument(client, proj, revertedPath);
                        if (sdoc != null)
                        {
                            try
                            {
                                PanelFocusGuard.Preserve(() =>
                                {
                                    sdoc.SetModified(false);
                                    sdoc.DoFileLoad();
                                    sdoc.UpdateModifiedDate();
                                });
                                reloaded++;
                            }
                            catch (Exception ex)
                            {
                                warnings.Add($"Could not reload reverted open document {Path.GetFileName(revertedPath)}: " + A365Helpers.SanitizeServerError(ex.Message));
                            }
                        }
                    }

                    TryRefreshVcsStatus(client, vcsFiles);
                    notes.Add($"Reverted {affectedFiles.Count} file(s) via {provider}" + (reloaded > 0 ? $" and reloaded {reloaded} open document(s)." : "."));
                }

                break;
            }
        }

        // Read refreshed Git revision/ahead/behind counters when available.
        if (vcsProj is IGitVcsProject gitAfter)
        {
            currentRev = SafeStr(() => gitAfter.GetCurrentRevision());
            try { aheadCount = gitAfter.GetAheadCount(); } catch { }
            try { behindCount = gitAfter.GetBehindCount(); } catch { }
            needsUpdate = AltiumSdkCompat.TryGetGitLocalRepoNeedsUpdate(gitAfter);
        }

        WriteManageVcsResult(json, action, dryRun, mutated, vcsActive, connected, provider, projectPath, projectGuid, destDirOut, currentRev, aheadCount, behindCount, needsUpdate, affectedFiles, notes, warnings);
    }

    private static bool InterpretVcsReturnCode(
        int rc,
        string action,
        string errorCode,
        List<string> warnings,
        List<string> notes,
        int fileCount,
        string provider)
    {
        if (rc < 0)
        {
            throw new OperationException(409, errorCode, $"VCS {action} failed with status code {rc}.");
        }

        if (rc == SccOperationCanceled)
        {
            throw new OperationException(409, errorCode, $"VCS {action} was canceled (SCC_I_OPERATIONCANCELED={rc}).");
        }

        if (rc == SccFileNotAffected)
        {
            warnings.Add($"VCS {action} reported no files affected (SCC_I_FILENOTAFFECTED={rc}).");
            return false;
        }

        if (rc == SccPartialCommit)
        {
            warnings.Add($"VCS {action} completed partially (SCC_I_PARTIALCOMMIT={rc}).");
        }

        notes.Add(fileCount > 0
            ? $"Executed VCS {action} on {fileCount} file(s) via {provider} (rc={rc})."
            : $"Executed VCS {action} via {provider} (rc={rc}).");
        return true;
    }

    private static IVcsDesignVault? ResolveDesignVault(IVcsBasedProjectCommands vcsCmds, string repoGuid, string repoPath)
    {
        if (!string.IsNullOrWhiteSpace(repoGuid))
        {
            string norm = A365Helpers.NormalizeGuid(repoGuid);
            foreach (string candidate in new[] { repoGuid, norm, "{" + norm + "}" }.Distinct(StringComparer.OrdinalIgnoreCase))
            {
                try
                {
                    IVcsDesignVault? v = vcsCmds.GetDesignVaultByGUID(candidate);
                    if (v != null) return v;
                }
                catch { }
            }
        }

        if (!string.IsNullOrWhiteSpace(repoPath))
        {
            try
            {
                return vcsCmds.GetDesignVaultByPath(repoPath);
            }
            catch { }
        }

        return null;
    }

    private static void TryRefreshVcsStatus(IClient client, IVcsFileNames vcsFiles)
    {
        try { AltiumSdkCompat.TryGetVcsManager(client)?.Refresh(vcsFiles); } catch { }
    }

    private static void CleanupEmptyCreatedDir(string destDir, bool createdDest)
    {
        if (!createdDest) return;
        try
        {
            if (Directory.Exists(destDir) && !Directory.EnumerateFileSystemEntries(destDir).Any())
            {
                Directory.Delete(destDir, recursive: false);
            }
        }
        catch { }
    }

    private static void FindCheckedOutProjects(string rootDir, List<string> dest, int maxDepth)
    {
        void Walk(string dir, int depth)
        {
            if (depth > maxDepth || dest.Count >= 10) return;
            try
            {
                if ((File.GetAttributes(dir) & FileAttributes.ReparsePoint) != 0) return;
                foreach (string prj in Directory.EnumerateFiles(dir, "*.Prj*", SearchOption.TopDirectoryOnly))
                {
                    if (dest.Count >= 10) return;
                    dest.Add(prj);
                }

                if (depth < maxDepth)
                {
                    foreach (string sub in Directory.EnumerateDirectories(dir))
                    {
                        string name = Path.GetFileName(sub);
                        if (string.Equals(name, ".git", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(name, ".svn", StringComparison.OrdinalIgnoreCase))
                        {
                            continue;
                        }

                        Walk(sub, depth + 1);
                    }
                }
            }
            catch { }
        }

        Walk(rootDir, 0);
    }

    private static bool TestVcsConnectionSilently(IVcsProject vcsProj)
    {
        if (vcsProj is IVcsProject3 v3)
        {
            try { return v3.TestConnection(argSilentMode: true); } catch { }
        }

        try { return vcsProj.GetConnected(); } catch { return false; }
    }

    private static IServerDocument? FindOpenServerDocument(IClient client, IProject proj, string path)
    {
        try
        {
            IServerDocument? direct = client.GetDocumentByPath(path);
            if (direct != null) return direct;
        }
        catch { }

        try
        {
            if (LiveDesign.SamePath(proj.DM_ProjectFullPath() ?? string.Empty, path))
            {
                return proj.DM_ServerDocument();
            }
        }
        catch { }

        try
        {
            int count = proj.DM_LogicalDocumentCount();
            for (int i = 0; i < count; i++)
            {
                IDocument? d = proj.DM_LogicalDocuments(i);
                string dp = (d?.DM_FullPath() ?? string.Empty).Trim();
                if (dp.Length > 0 && LiveDesign.SamePath(dp, path))
                {
                    IServerDocument? byLogical = client.GetDocumentByPath(dp);
                    if (byLogical != null) return byLogical;
                }
            }
        }
        catch { }

        return null;
    }

    private static List<string> FindDirtyOpenDocuments(IClient client, IProject proj, List<string> targetPaths)
    {
        var dirty = new List<string>();
        foreach (string path in targetPaths)
        {
            try
            {
                IServerDocument? sdoc = FindOpenServerDocument(client, proj, path);
                if (sdoc != null && sdoc.GetModified())
                {
                    dirty.Add(Path.GetFileName(path));
                }
            }
            catch { }
        }

        return dirty;
    }

    private static void WriteManageVcsResult(
        Utf8JsonWriter json,
        string action,
        bool dryRun,
        bool mutated,
        bool vcsActive,
        bool connected,
        string provider,
        string projectPath,
        string? projectGuid,
        string? destDir,
        string currentRev,
        int? aheadCount,
        int? behindCount,
        bool? needsUpdate,
        List<string> affectedFiles,
        List<string> notes,
        List<string> warnings)
    {
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.vcs_write");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("mutated", mutated);
        json.WriteBoolean("vcs_active", vcsActive);
        json.WriteBoolean("connected", connected);
        json.WriteString("provider", provider);
        json.WriteString("project_path", projectPath);
        if (!string.IsNullOrWhiteSpace(projectGuid)) json.WriteString("project_guid", projectGuid!);
        if (!string.IsNullOrWhiteSpace(destDir)) json.WriteString("destination_dir", destDir!);
        json.WriteString("current_revision", currentRev);
        if (aheadCount.HasValue) json.WriteNumber("ahead_count", aheadCount.Value);
        if (behindCount.HasValue) json.WriteNumber("behind_count", behindCount.Value);
        if (needsUpdate.HasValue) json.WriteBoolean("needs_update", needsUpdate.Value);
        WriteStringArray(json, "affected_files", affectedFiles);
        WriteStringArray(json, "notes", notes);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static void TryDeleteTempDirectory(string dir)
    {
        try
        {
            if (!Directory.Exists(dir)) return;
            foreach (string file in Directory.EnumerateFiles(dir, "*", SearchOption.AllDirectories))
            {
                try { File.SetAttributes(file, FileAttributes.Normal); } catch { }
            }

            foreach (string sub in Directory.EnumerateDirectories(dir, "*", SearchOption.AllDirectories))
            {
                try { File.SetAttributes(sub, FileAttributes.Normal); } catch { }
            }

            Directory.Delete(dir, recursive: true);
        }
        catch { }
    }

    private static List<string> ReadStrictStringList(JsonElement input, string name, int maxItemLength)
    {
        var list = new List<string>();
        if (input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in el.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.String)
                {
                    throw OperationException.BadInput(name + " entries must be non-empty strings.");
                }

                string s = (item.GetString() ?? string.Empty).Trim();
                if (s.Length == 0 || s.Length > maxItemLength)
                {
                    throw OperationException.BadInput($"{name} entries must be 1..{maxItemLength} non-whitespace characters.");
                }

                list.Add(s);
            }
        }

        return list;
    }

    private static void WriteStringArray(Utf8JsonWriter json, string prop, IEnumerable<string> values)
    {
        json.WriteStartArray(prop);
        foreach (string v in values) json.WriteStringValue(v);
        json.WriteEndArray();
    }

    private static string CleanGuidOrEmpty(Func<string?> getter)
    {
        try
        {
            string raw = (getter() ?? string.Empty).Trim();
            return A365Helpers.IsNullOrZeroGuid(raw) ? string.Empty : raw;
        }
        catch { return string.Empty; }
    }

    private static string SafeStr(Func<string?> getter)
    {
        try { return (getter() ?? string.Empty).Trim(); } catch { return string.Empty; }
    }

    private static int SafeInt(Func<int> getter)
    {
        try { return getter(); } catch { return 0; }
    }

    private sealed class CloudCompEntry
    {
        public CloudCompEntry(
            string sheetPath,
            ISch_Document sheetDoc,
            ISch_Component component,
            string objectId,
            string designator,
            string comment,
            string vaultGuid,
            string itemGuid,
            string currentRevisionGuid,
            string currentRevisionHrid,
            string currentState,
            string latestRevisionGuid,
            string latestRevisionHrid,
            string latestState,
            string revisionStatus,
            bool needsUpdate)
        {
            SheetPath = sheetPath;
            SheetDoc = sheetDoc;
            Component = component;
            ObjectId = objectId;
            Designator = designator;
            Comment = comment;
            VaultGuid = vaultGuid;
            ItemGuid = itemGuid;
            CurrentRevisionGuid = currentRevisionGuid;
            CurrentRevisionHrid = currentRevisionHrid;
            CurrentState = currentState;
            LatestRevisionGuid = latestRevisionGuid;
            LatestRevisionHrid = latestRevisionHrid;
            LatestState = latestState;
            RevisionStatus = revisionStatus;
            NeedsUpdate = needsUpdate;
        }

        public string SheetPath { get; }
        public ISch_Document SheetDoc { get; }
        public ISch_Component Component { get; }
        public string ObjectId { get; }
        public string Designator { get; }
        public string Comment { get; }
        public string VaultGuid { get; }
        public string ItemGuid { get; }
        public string CurrentRevisionGuid { get; set; }
        public string CurrentRevisionHrid { get; set; }
        public string CurrentState { get; set; }
        public string LatestRevisionGuid { get; }
        public string LatestRevisionHrid { get; }
        public string LatestState { get; }
        public string RevisionStatus { get; set; }
        public bool NeedsUpdate { get; set; }
        public bool? Updated { get; set; }
    }
}
