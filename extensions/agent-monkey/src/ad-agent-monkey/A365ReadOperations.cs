#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.A365;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using Rt_EDMS;
using EdpUtils = EDP.Utils;

namespace AgentMonkey.Altium;

/// <summary>
/// Shared Altium 365 / Enterprise Vault helpers and Slice A tools:
/// <c>get_cloud_item</c>, <c>download_cloud_item</c>, and <c>browse_cloud_workspace</c>.
/// Every call is strictly non-modal (<c>TEDMS_VaultFlag.edmsWait</c> only; never
/// <c>edmsShowDialog</c>) and never triggers login or workspace configuration dialogs.
/// </summary>
internal static class A365ReadOperations
{
    private const int MaxRevisionsReturned = 100;
    private const int MaxLinksReturned = 200;
    private const int MaxDataFilesReturned = 200;
    private const int MaxDataFolderDepth = 16;
    private const int MaxStateHistoryReturned = 100;
    private const int MaxTagsReturned = 100;
    private const int MaxBomNodesReturned = 250;
    private const int MaxLinkDataChars = 2000;
    private const int MaxLinkedDownloads = 64;
    private const int MaxFoldersCollected = 2000;
    private const int MaxFolderDepth = 32;

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["get_cloud_item"] = (input, json) => GetCloudItem(client, input, json);
        operations["download_cloud_item"] = (input, json) => DownloadCloudItem(client, input, json);
        operations["browse_cloud_workspace"] = (input, json) => BrowseCloudWorkspace(client, input, json);
    }

    // -----------------------------------------------------------------------
    // Shared Vault Helpers (reused by StockLibraryOperations & Slices B-E)
    // -----------------------------------------------------------------------

    internal static TEDMS_VaultFlags WaitOnlyFlags() =>
        // CRITICAL: edmsWait ONLY — never pass edmsShowDialog!
        // Uses uniform array constructor (ABI-identical across AD25.8, Altium 26.1-26.11, and Altium 26.12.2+).
        new TEDMS_VaultFlags(new[] { TEDMS_VaultFlag.edmsWait });

    internal static List<TULB_ReleasedFileType> ParseReleasedFileTypes(IEnumerable<string>? tokens)
    {
        var list = new List<TULB_ReleasedFileType>();
        if (tokens != null)
        {
            foreach (string raw in tokens)
            {
                string tok = (raw ?? string.Empty).Trim().ToLowerInvariant();
                TULB_ReleasedFileType parsed = tok switch
                {
                    "design" => TULB_ReleasedFileType.eReleasedFileType_Design,
                    "released" => TULB_ReleasedFileType.eReleasedFileType_Released,
                    "bom" => TULB_ReleasedFileType.eReleasedFileType_BOM,
                    "images" => TULB_ReleasedFileType.eReleasedFileType_Images,
                    _ => throw OperationException.BadInput("Unsupported file_types token " + SchEdit.Quote(raw) + "; use design, released, bom, or images."),
                };
                if (!list.Contains(parsed)) list.Add(parsed);
            }
        }

        if (list.Count == 0)
        {
            list.Add(TULB_ReleasedFileType.eReleasedFileType_Released);
            list.Add(TULB_ReleasedFileType.eReleasedFileType_Design);
        }

        return list;
    }

    internal static TULB_ReleasedFileTypeSet ToReleasedFileTypeSet(IEnumerable<TULB_ReleasedFileType> types) =>
        new TULB_ReleasedFileTypeSet(types.ToArray());

    internal static IEDMS_Vault? FindInstalledVaultByGuid(string requestedVaultGuid)
    {
        IEDMS_VaultManager? vm = EdpUtils.GetVaultManager();
        if (vm == null || string.IsNullOrWhiteSpace(requestedVaultGuid)) return null;

        IEDMS_Vault? direct = vm.GetInstalledVaultByGUID(requestedVaultGuid.Trim());
        if (direct != null) return direct;

        int count = vm.GetInstalledVaultCount();
        for (int i = 0; i < count; i++)
        {
            IEDMS_Vault? candidate = vm.GetInstalledVault(i);
            if (candidate != null && A365Helpers.SameGuid(candidate.GetVaultGUID(), requestedVaultGuid))
            {
                return candidate;
            }
        }

        return null;
    }

    internal static bool IsVaultOnline(IEDMS_Vault vault, bool fallbackConnected)
    {
        bool enabled = true;
        try { enabled = vault.GetEnabled(); } catch { }
        if (!enabled) return false;

        try
        {
            IEDMS_ConnectivityMonitor? mon = vault.GetConnectivityMonitor();
            if (mon != null)
            {
                return mon.GetIsConnected();
            }
        }
        catch { }

        return fallbackConnected;
    }

    internal static (SessionAccountInfo Account, IEDMS_Vault? Vault, bool Connected, bool CachedOnly) ResolveVaultContext(
        IClient client,
        string? requestedVaultGuid,
        List<string> warnings)
    {
        SessionAccountInfo acct = AccountAndLicenseProbe.Read(client);
        IEDMS_Vault? targetVault = null;
        bool explicitVault = !string.IsNullOrWhiteSpace(requestedVaultGuid);

        IEDMS_DXPServerManager? dsm = null;
        IEDMS_Vault? dsmEnterpriseVault = null;
        bool dsmConnected = false;
        try
        {
            dsm = EdpUtils.GetDXPServerManager();
            if (dsm != null)
            {
                try { dsmConnected = dsm.IsConnected(); } catch { }
                try { dsmEnterpriseVault = dsm.GetEnterpriseVault(); } catch { }
            }
        }
        catch { }

        try
        {
            if (explicitVault)
            {
                targetVault = FindInstalledVaultByGuid(requestedVaultGuid!);
                if (targetVault == null &&
                    dsmEnterpriseVault != null &&
                    A365Helpers.SameGuid(dsmEnterpriseVault.GetVaultGUID(), requestedVaultGuid))
                {
                    targetVault = dsmEnterpriseVault;
                }

                if (targetVault == null)
                {
                    warnings.Add("Requested vault_guid " + requestedVaultGuid + " was not found in installed vaults.");
                }
            }
            else
            {
                IEDMS_VaultManager? vm = EdpUtils.GetVaultManager();
                targetVault = dsmEnterpriseVault
                    ?? vm?.GetEnterpriseVault()
                    ?? vm?.GetFirstEnterpriseVault();
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not resolve managed vault: " + A365Helpers.SanitizeServerError(ex.Message));
        }

        // On Altium Designer Develop and Enterprise Server, dsm.GetEnterpriseVault() can report
        // vault.GetConnectivityMonitor().GetIsConnected() == false or GetEnabled() == false even
        // while dsm.IsConnected() is true. Trust dsmConnected for the active enterprise vault,
        // while keeping strict IsVaultOnline checks for explicit secondary/disabled vaults.
        bool isActiveEnterpriseVault = targetVault != null &&
            dsmEnterpriseVault != null &&
            (ReferenceEquals(targetVault, dsmEnterpriseVault) ||
             A365Helpers.SameGuid(targetVault.GetVaultGUID(), dsmEnterpriseVault.GetVaultGUID()));
        bool connected = targetVault != null &&
            ((isActiveEnterpriseVault && dsmConnected) ||
             IsVaultOnline(targetVault, fallbackConnected: !explicitVault && acct.WorkspaceConnected));
        bool cachedOnly = !acct.A365SignedIn || !connected;
        return (acct, targetVault, connected, cachedOnly);
    }

    internal static void CheckResultOutput(IEDM_Result? output, string operationLabel, List<string> warnings)
    {
        if (output == null) return;
        try
        {
            if (!output.GetSuccess())
            {
                string detail = A365Helpers.FirstNonEmpty(
                    A365Helpers.SanitizeServerError(output.GetMessage()),
                    A365Helpers.SanitizeServerError(output.GetFaultCode()),
                    "unknown vault error");
                warnings.Add(operationLabel + " reported server error: " + detail);
            }
        }
        catch { }
    }

    internal static Dictionary<string, string> BuildLifecycleStateNameMap(IEDMS_Vault vault, List<string> warnings)
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        try
        {
            IULB_LifeCycleStatesResult? res = vault.GetAllLifeCycleStates(WaitOnlyFlags(), null, null);
            CheckResultOutput(res?.GetOutput(), "GetAllLifeCycleStates", warnings);
            List<IULB_LifeCycleState> states = AltiumSdkCompat.ReadInterfaceList<IULB_LifeCycleState>(res?.GetLifeCycleStates());
            foreach (IULB_LifeCycleState st in states)
            {
                string guid = A365Helpers.NormalizeGuid(st.GetGUID());
                string name = (st.GetHRID() ?? string.Empty).Trim();
                if (guid.Length > 0 && name.Length > 0)
                {
                    map[guid] = name;
                }
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not load lifecycle states: " + A365Helpers.SanitizeServerError(ex.Message));
        }

        return map;
    }

    internal static string ResolveLifecycleName(string? stateGuid, Dictionary<string, string> stateMap)
    {
        string key = A365Helpers.NormalizeGuid(stateGuid);
        return key.Length > 0 && stateMap.TryGetValue(key, out string? name) ? name : string.Empty;
    }

    internal static (IULB_Item? Item, IULB_ItemRevision? Revision) ResolveItemAndRevision(
        IEDMS_Vault vault,
        string? itemGuid,
        string? revisionGuid,
        string? hrid,
        List<string> warnings)
    {
        IULB_Item? item = null;
        IULB_ItemRevision? rev = null;

        try
        {
            bool explicitRev = !string.IsNullOrWhiteSpace(revisionGuid);
            if (explicitRev)
            {
                rev = vault.ItemRevisionByGUID(revisionGuid!.Trim());
                if (rev != null)
                {
                    string parentItemGuid = (rev.GetItemGUID() ?? string.Empty).Trim();
                    if (!string.IsNullOrWhiteSpace(itemGuid) &&
                        !A365Helpers.IsNullOrZeroGuid(parentItemGuid) &&
                        !A365Helpers.SameGuid(parentItemGuid, itemGuid))
                    {
                        warnings.Add($"Requested revision_guid {revisionGuid} belongs to item {parentItemGuid}, not requested item_guid {itemGuid}.");
                        return (null, null);
                    }

                    if (!A365Helpers.IsNullOrZeroGuid(parentItemGuid))
                    {
                        try { item = vault.ItemByGUID(parentItemGuid); } catch { }
                    }
                }
                else
                {
                    // Never fall back to latest revision when a specific revision_guid was requested and not found.
                    return (null, null);
                }
            }

            if (item == null && !string.IsNullOrWhiteSpace(itemGuid))
            {
                item = vault.ItemByGUID(itemGuid!.Trim());
                if (item != null && rev == null && !explicitRev)
                {
                    string resolvedGuid = A365Helpers.FirstNonEmpty(item.GetGUID(), itemGuid);
                    if (resolvedGuid.Length > 0)
                    {
                        try { rev = vault.GetLastItemRevision(resolvedGuid); } catch { }
                    }
                }
            }

            if (item == null && rev == null && !string.IsNullOrWhiteSpace(hrid))
            {
                string key = hrid!.Trim();
                try { item = vault.ItemByHRID(key); } catch { }
                if (item != null)
                {
                    string ig = (item.GetGUID() ?? string.Empty).Trim();
                    if (ig.Length > 0)
                    {
                        try { rev = vault.GetLastItemRevision(ig); } catch { }
                    }
                }
                else
                {
                    try { rev = vault.ItemRevisionByHRID(key); } catch { }
                    if (rev != null)
                    {
                        string parentItemGuid = (rev.GetItemGUID() ?? string.Empty).Trim();
                        if (!A365Helpers.IsNullOrZeroGuid(parentItemGuid))
                        {
                            try { item = vault.ItemByGUID(parentItemGuid); } catch { }
                        }
                    }
                }
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Cloud item lookup failed: " + A365Helpers.SanitizeServerError(ex.Message));
        }

        return (item, rev);
    }

    // -----------------------------------------------------------------------
    // get_cloud_item
    // -----------------------------------------------------------------------

    private static void GetCloudItem(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string? requestedVaultGuid = ObjectEdits.Text(input, "vault_guid")?.Trim();
        string? itemGuidIn = ObjectEdits.Text(input, "item_guid")?.Trim();
        string? revGuidIn = ObjectEdits.Text(input, "revision_guid")?.Trim();
        string? hridIn = ObjectEdits.Text(input, "hrid")?.Trim();

        if (string.IsNullOrWhiteSpace(itemGuidIn) &&
            string.IsNullOrWhiteSpace(revGuidIn) &&
            string.IsNullOrWhiteSpace(hridIn))
        {
            throw OperationException.BadInput("Supply at least one of item_guid, revision_guid, or hrid for get_cloud_item.");
        }

        bool includeAllRevs = ObjectEdits.Flag(input, "include_all_revisions") ?? true;
        bool includeLinks = ObjectEdits.Flag(input, "include_links") ?? true;
        bool includeFiles = ObjectEdits.Flag(input, "include_files") ?? true;
        bool includeHistory = ObjectEdits.Flag(input, "include_state_history") ?? true;
        bool includeTags = ObjectEdits.Flag(input, "include_tags") ?? true;
        bool includeBom = ObjectEdits.Flag(input, "include_bom_hierarchy") ?? false;
        int bomMaxLevels = input.TryGetProperty("bom_max_levels", out JsonElement bml) && bml.ValueKind == JsonValueKind.Number
            ? Math.Clamp(bml.GetInt32(), 1, 8)
            : 4;
        bool includeWhereUsed = ObjectEdits.Flag(input, "include_where_used") ?? false;
        int whereUsedLimit = input.TryGetProperty("where_used_limit", out JsonElement wul) && wul.ValueKind == JsonValueKind.Number
            ? Math.Clamp(wul.GetInt32(), 1, 200)
            : 50;

        var warnings = new List<string>();
        (SessionAccountInfo acct, IEDMS_Vault? vault, bool connected, bool cachedOnly) =
            ResolveVaultContext(client, requestedVaultGuid, warnings);

        string vaultGuid = A365Helpers.FirstNonEmpty(vault?.GetVaultGUID(), requestedVaultGuid);
        IULB_Item? item = null;
        IULB_ItemRevision? activeRev = null;
        var stateMap = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

        if (!cachedOnly && vault != null)
        {
            stateMap = BuildLifecycleStateNameMap(vault, warnings);
            (item, activeRev) = ResolveItemAndRevision(vault, itemGuidIn, revGuidIn, hridIn, warnings);
            if (item == null && activeRev == null)
            {
                throw OperationException.NotFound(
                    "cloud_item_not_found",
                    "No Altium 365 item or revision matched the supplied identifier in vault " + vaultGuid + ".");
            }
        }
        else
        {
            warnings.Add("Altium 365 / Managed Vault is not connected or user is signed out; returning cached_only=true without triggering sign-in dialogs.");
        }

        string resolvedItemGuid = A365Helpers.FirstNonEmpty(item?.GetGUID(), activeRev?.GetItemGUID(), itemGuidIn);
        string resolvedRevGuid = A365Helpers.FirstNonEmpty(activeRev?.GetGUID(), revGuidIn);
        string resolvedHrid = A365Helpers.FirstNonEmpty(item?.GetHRID(), activeRev?.GetItemHRID(), activeRev?.GetHRID(), hridIn);

        var revisions = new List<IULB_ItemRevision>();
        if (includeAllRevs && item != null)
        {
            List<IULB_ItemRevision> allRevs = AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevision>(item.GetRevisions());
            if (allRevs.Count > MaxRevisionsReturned)
            {
                warnings.Add($"Truncated revisions list from {allRevs.Count} to {MaxRevisionsReturned}.");
                revisions.AddRange(allRevs.Skip(allRevs.Count - MaxRevisionsReturned));
            }
            else
            {
                revisions.AddRange(allRevs);
            }
        }
        else if (activeRev != null)
        {
            revisions.Add(activeRev);
        }

        var parameters = new List<(string Name, string Value)>();
        if (activeRev != null)
        {
            ReadRevisionParameters(activeRev, parameters, maxCount: 256);
        }
        else if (item != null)
        {
            ReadItemParameters(item, parameters, maxCount: 256);
        }

        var links = new List<(string Guid, string Relation, string LinkTypeGuid, string ParentRevGuid, string ChildRevGuid, string ChildVaultGuid, string Hrid, string Data)>();
        if (includeLinks && !cachedOnly && vault != null && resolvedRevGuid.Length > 0)
        {
            try
            {
                IULB_ItemRevisionLinksResult? childRes = vault.GetItemRevisionLinks(resolvedRevGuid, string.Empty, WaitOnlyFlags(), null, null);
                CheckResultOutput(childRes?.GetOutput(), "GetItemRevisionLinks", warnings);
                List<IULB_ItemRevisionLink> rawLinks = AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevisionLink>(childRes?.GetItemRevisionLinks());
                if (rawLinks.Count > MaxLinksReturned)
                {
                    warnings.Add($"Truncated item revision links from {rawLinks.Count} to {MaxLinksReturned}.");
                }

                foreach (IULB_ItemRevisionLink lnk in rawLinks.Take(MaxLinksReturned))
                {
                    links.Add((
                        lnk.GetGUID() ?? string.Empty,
                        "child",
                        lnk.GetLinkTypeGUID() ?? string.Empty,
                        lnk.GetParentItemRevisionGUID() ?? string.Empty,
                        lnk.GetChildItemRevisionGUID() ?? string.Empty,
                        lnk.GetChildVaultGUID() ?? string.Empty,
                        lnk.GetHRID() ?? string.Empty,
                        A365Helpers.Truncate(lnk.GetData() ?? string.Empty, MaxLinkDataChars) ?? string.Empty));
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read item revision links: " + ex.Message);
            }
        }

        var dataFiles = new List<(string Guid, string Hrid, string Location, string FolderHrid, string Kind, string Hash)>();
        if (includeFiles && !cachedOnly && vault != null && resolvedRevGuid.Length > 0)
        {
            try
            {
                TULB_ReleasedFileTypeSet allTypes = ToReleasedFileTypeSet(new[]
                {
                    TULB_ReleasedFileType.eReleasedFileType_Design,
                    TULB_ReleasedFileType.eReleasedFileType_Released,
                    TULB_ReleasedFileType.eReleasedFileType_BOM,
                    TULB_ReleasedFileType.eReleasedFileType_Images,
                });
                IULB_DataFoldersResult? dfRes = vault.GetDataFilesForItemRevision(resolvedRevGuid, allTypes, WaitOnlyFlags(), null, null);
                CheckResultOutput(dfRes?.GetOutput(), "GetDataFilesForItemRevision", warnings);
                var visitedFolders = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                bool filesTruncated = false;
                foreach (IULB_DataFolder df in AltiumSdkCompat.ReadInterfaceList<IULB_DataFolder>(dfRes?.GetDataFolders()))
                {
                    CollectDataFiles(df, df.GetHRID() ?? string.Empty, 0, visitedFolders, dataFiles, ref filesTruncated);
                }

                if (filesTruncated)
                {
                    warnings.Add($"Truncated data_files at {MaxDataFilesReturned} entries or max depth {MaxDataFolderDepth}.");
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read item revision data files: " + ex.Message);
            }
        }

        var stateHistory = new List<(string Guid, string StateAfterGuid, string StateAfter, string TransitionGuid, string Note, string CreatedBy, string CreatedAt)>();
        if (includeHistory && !cachedOnly && vault != null && resolvedRevGuid.Length > 0)
        {
            try
            {
                IULB_LifeCycleStateChangesResult? scRes = vault.GetStateChangesForItemRevision(resolvedRevGuid, WaitOnlyFlags(), null, null);
                CheckResultOutput(scRes?.GetOutput(), "GetStateChangesForItemRevision", warnings);
                List<IULB_LifeCycleStateChange> rawHistory = AltiumSdkCompat.ReadInterfaceList<IULB_LifeCycleStateChange>(scRes?.GetLifeCycleStateChanges());
                if (rawHistory.Count > MaxStateHistoryReturned)
                {
                    warnings.Add($"Truncated state_history from {rawHistory.Count} to {MaxStateHistoryReturned}.");
                }

                foreach (IULB_LifeCycleStateChange sc in rawHistory.Take(MaxStateHistoryReturned))
                {
                    string afterGuid = sc.GetStateAfterGUID() ?? string.Empty;
                    stateHistory.Add((
                        sc.GetGUID() ?? string.Empty,
                        afterGuid,
                        ResolveLifecycleName(afterGuid, stateMap),
                        sc.GetStateTransitionGUID() ?? string.Empty,
                        sc.GetNote() ?? string.Empty,
                        A365Helpers.FirstNonEmpty(sc.GetCreatedByName(), sc.GetCreatedByGUID()),
                        A365Helpers.FormatOleDateUtc(sc.GetCreatedDate())));
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read lifecycle state history: " + ex.Message);
            }
        }

        var tags = new List<(string Guid, string TagGuid, string Hrid)>();
        if (includeTags && !cachedOnly && vault != null && resolvedItemGuid.Length > 0)
        {
            try
            {
                IULB_ItemTagsResult? tagRes = vault.GetItemTags(resolvedItemGuid, string.Empty, WaitOnlyFlags(), null, null);
                CheckResultOutput(tagRes?.GetOutput(), "GetItemTags", warnings);
                List<IULB_ItemTag> rawTags = AltiumSdkCompat.ReadInterfaceList<IULB_ItemTag>(tagRes?.GetItemTags());
                if (rawTags.Count > MaxTagsReturned)
                {
                    warnings.Add($"Truncated tags from {rawTags.Count} to {MaxTagsReturned}.");
                }

                foreach (IULB_ItemTag t in rawTags.Take(MaxTagsReturned))
                {
                    tags.Add((t.GetGUID() ?? string.Empty, t.GetTagGUID() ?? string.Empty, t.GetHRID() ?? string.Empty));
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read item tags: " + ex.Message);
            }
        }

        var bomNodes = new List<(int Depth, string VGuid, string IGuid, string RGuid, string Hrid, string Desc, string LcState)>();
        if (includeBom && !cachedOnly && vault != null && resolvedRevGuid.Length > 0)
        {
            try
            {
                IULB_ItemRevisionNodesResult? bomRes = vault.GetBOMHierarchy(resolvedRevGuid, bomMaxLevels, WaitOnlyFlags(), null, null);
                CheckResultOutput(bomRes?.GetOutput(), "GetBOMHierarchy", warnings);
                bool bomTruncated = false;
                var branchStack = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                foreach (IULB_ItemRevisionNode node in AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevisionNode>(bomRes?.GetItemRevisionNodes()))
                {
                    CollectBomNodes(node, 0, bomMaxLevels, stateMap, branchStack, bomNodes, ref bomTruncated);
                }

                if (bomTruncated)
                {
                    warnings.Add($"Truncated bom_nodes at {MaxBomNodesReturned} nodes.");
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read BOM hierarchy: " + ex.Message);
            }
        }

        int whereUsedTotal = 0;
        var whereUsed = new List<(string IGuid, string RGuid, string Hrid, string Desc, string FolderGuid, string ContentTypeGuid, string LcState)>();
        if (includeWhereUsed && !cachedOnly && vault != null && (resolvedRevGuid.Length > 0 || resolvedItemGuid.Length > 0))
        {
            try
            {
                var getOpts = new TEDMS_GetOptions();
                IULB_WhereUsedResult? wuRes = resolvedRevGuid.Length > 0
                    ? vault.GetWhereUsedByRevisionGUID(resolvedRevGuid, 0, whereUsedLimit, getOpts, WaitOnlyFlags(), null, null)
                    : vault.GetWhereUsedByItemGUID(resolvedItemGuid, 0, whereUsedLimit, getOpts, WaitOnlyFlags(), null, null);
                if (wuRes != null)
                {
                    CheckResultOutput(wuRes.GetOutput(), "GetWhereUsed", warnings);
                    whereUsedTotal = wuRes.GetTotalCount();
                    foreach (IULB_Item wuItem in AltiumSdkCompat.ReadInterfaceList<IULB_Item>(wuRes.GetItems()).Take(whereUsedLimit))
                    {
                        string wuItemGuid = wuItem.GetGUID() ?? string.Empty;
                        IULB_ItemRevision? lastRev = null;
                        try
                        {
                            List<IULB_ItemRevision> wuRevs = AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevision>(wuItem.GetRevisions());
                            lastRev = wuRevs.LastOrDefault();
                        }
                        catch { }

                        whereUsed.Add((
                            wuItemGuid,
                            lastRev?.GetGUID() ?? string.Empty,
                            wuItem.GetHRID() ?? string.Empty,
                            wuItem.GetDescription() ?? string.Empty,
                            wuItem.GetFolderGUID() ?? string.Empty,
                            wuItem.GetContentTypeGUID() ?? string.Empty,
                            lastRev != null ? ResolveLifecycleName(lastRev.GetLifeCycleStateGUID(), stateMap) : string.Empty));
                    }
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read where-used hierarchy: " + ex.Message);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.cloud_item");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteString("vault_guid", vaultGuid);
        json.WriteString("item_guid", resolvedItemGuid);
        json.WriteString("hrid", resolvedHrid);
        json.WriteString("description", A365Helpers.FirstNonEmpty(item?.GetDescription(), activeRev?.GetDescription()));
        json.WriteString("content_type_guid", A365Helpers.FirstNonEmpty(item?.GetContentTypeGUID(), activeRev?.GetContentTypeGUID()));
        json.WriteString("folder_guid", A365Helpers.FirstNonEmpty(item?.GetFolderGUID(), activeRev?.GetFolderGUID()));
        json.WriteString("lifecycle_definition_guid", item?.GetLifeCycleDefinitionGUID() ?? string.Empty);
        json.WriteString("revision_naming_scheme_guid", item?.GetRevisionNamingSchemeGUID() ?? string.Empty);
        json.WriteString("created_by", A365Helpers.FirstNonEmpty(item?.GetCreatedByName(), item?.GetCreatedByGUID(), activeRev?.GetCreatedByName(), activeRev?.GetCreatedByGUID()));
        json.WriteString("created_at", item != null ? A365Helpers.FormatOleDateUtc(item.GetCreatedDate()) : (activeRev != null ? A365Helpers.FormatOleDateUtc(activeRev.GetCreatedDate()) : string.Empty));
        json.WriteString("modified_by", A365Helpers.FirstNonEmpty(item?.GetLastModifiedByName(), item?.GetLastModifiedByGUID(), activeRev?.GetLastModifiedByName(), activeRev?.GetLastModifiedByGUID()));
        json.WriteString("modified_at", item != null ? A365Helpers.FormatOleDateUtc(item.GetLastModifiedDate()) : (activeRev != null ? A365Helpers.FormatOleDateUtc(activeRev.GetLastModifiedDate()) : string.Empty));

        if (activeRev != null)
        {
            json.WritePropertyName("active_revision");
            WriteRevisionObject(json, activeRev, stateMap);
        }

        json.WriteStartArray("revisions");
        foreach (IULB_ItemRevision rev in revisions)
        {
            WriteRevisionObject(json, rev, stateMap);
        }

        json.WriteEndArray();

        json.WriteStartArray("parameters");
        foreach ((string pn, string pv) in parameters)
        {
            json.WriteStartObject();
            json.WriteString("name", pn);
            json.WriteString("value", pv);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("links");
        foreach (var l in links)
        {
            json.WriteStartObject();
            json.WriteString("guid", l.Guid);
            json.WriteString("relation", l.Relation);
            json.WriteString("link_type_guid", l.LinkTypeGuid);
            json.WriteString("parent_revision_guid", l.ParentRevGuid);
            json.WriteString("child_revision_guid", l.ChildRevGuid);
            json.WriteString("child_vault_guid", l.ChildVaultGuid);
            json.WriteString("hrid", l.Hrid);
            json.WriteString("data", l.Data);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("data_files");
        foreach (var df in dataFiles)
        {
            json.WriteStartObject();
            json.WriteString("guid", df.Guid);
            json.WriteString("hrid", df.Hrid);
            json.WriteString("location", df.Location);
            json.WriteString("folder_hrid", df.FolderHrid);
            json.WriteString("kind", df.Kind);
            json.WriteString("hash", df.Hash);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("state_history");
        foreach (var sc in stateHistory)
        {
            json.WriteStartObject();
            json.WriteString("guid", sc.Guid);
            json.WriteString("state_after_guid", sc.StateAfterGuid);
            json.WriteString("state_after", sc.StateAfter);
            json.WriteString("transition_guid", sc.TransitionGuid);
            json.WriteString("note", sc.Note);
            json.WriteString("created_by", sc.CreatedBy);
            json.WriteString("created_at", sc.CreatedAt);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("tags");
        foreach (var t in tags)
        {
            json.WriteStartObject();
            json.WriteString("guid", t.Guid);
            json.WriteString("tag_guid", t.TagGuid);
            json.WriteString("hrid", t.Hrid);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("bom_nodes");
        foreach (var bn in bomNodes)
        {
            json.WriteStartObject();
            json.WriteNumber("depth", bn.Depth);
            json.WriteString("vault_guid", bn.VGuid);
            json.WriteString("item_guid", bn.IGuid);
            json.WriteString("revision_guid", bn.RGuid);
            json.WriteString("hrid", bn.Hrid);
            json.WriteString("description", bn.Desc);
            json.WriteString("lifecycle_state", bn.LcState);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteNumber("where_used_total", whereUsedTotal);
        json.WriteStartArray("where_used");
        foreach (var wu in whereUsed)
        {
            json.WriteStartObject();
            json.WriteString("item_guid", wu.IGuid);
            json.WriteString("revision_guid", wu.RGuid);
            json.WriteString("hrid", wu.Hrid);
            json.WriteString("description", wu.Desc);
            json.WriteString("folder_guid", wu.FolderGuid);
            json.WriteString("content_type_guid", wu.ContentTypeGuid);
            json.WriteString("lifecycle_state", wu.LcState);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // download_cloud_item (local .SchLib / .PcbLib / STEP / datasheet export)
    // -----------------------------------------------------------------------

    private static void DownloadCloudItem(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string? requestedVaultGuid = ObjectEdits.Text(input, "vault_guid")?.Trim();
        string? itemGuidIn = ObjectEdits.Text(input, "item_guid")?.Trim();
        string? revGuidIn = ObjectEdits.Text(input, "revision_guid")?.Trim();
        string? hridIn = ObjectEdits.Text(input, "hrid")?.Trim();
        string destinationDirRaw = (ObjectEdits.Text(input, "destination_dir") ?? string.Empty).Trim();

        if (string.IsNullOrWhiteSpace(itemGuidIn) &&
            string.IsNullOrWhiteSpace(revGuidIn) &&
            string.IsNullOrWhiteSpace(hridIn))
        {
            throw OperationException.BadInput("Supply at least one of item_guid, revision_guid, or hrid for download_cloud_item.");
        }

        if (!A365Helpers.IsSafeDestinationDirectory(destinationDirRaw))
        {
            throw OperationException.BadInput("destination_dir must be a local drive directory path (e.g. C:\\work\\export) without UNC, device, ADS, or traversal segments.");
        }

        var requestedTypeTokens = new List<string>();
        if (input.TryGetProperty("file_types", out JsonElement ftEl) && ftEl.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement el in ftEl.EnumerateArray())
            {
                if (el.ValueKind == JsonValueKind.String)
                {
                    requestedTypeTokens.Add(el.GetString() ?? string.Empty);
                }
            }
        }

        List<TULB_ReleasedFileType> fileTypeList = ParseReleasedFileTypes(requestedTypeTokens);
        TULB_ReleasedFileTypeSet fileTypes = ToReleasedFileTypeSet(fileTypeList);

        string destinationDir = ReadOperations.LongPath(destinationDirRaw);
        bool includeLinkedModels = ObjectEdits.Flag(input, "include_linked_models") ?? true;
        bool preferCache = ObjectEdits.Flag(input, "prefer_cache") ?? true;

        var warnings = new List<string>();
        (SessionAccountInfo acct, IEDMS_Vault? vault, bool connected, bool cachedOnly) =
            ResolveVaultContext(client, requestedVaultGuid, warnings);

        string vaultGuid = A365Helpers.FirstNonEmpty(vault?.GetVaultGUID(), requestedVaultGuid);
        string resolvedItemGuid = itemGuidIn ?? string.Empty;
        string resolvedRevGuid = revGuidIn ?? string.Empty;
        string resolvedHrid = hridIn ?? string.Empty;
        var downloaded = new List<DownloadedFileRecord>();

        if (!cachedOnly && vault != null)
        {
            (IULB_Item? item, IULB_ItemRevision? rev) = ResolveItemAndRevision(vault, itemGuidIn, revGuidIn, hridIn, warnings);
            if (rev == null)
            {
                throw OperationException.NotFound(
                    "cloud_item_not_found",
                    "No Altium 365 item revision matched the supplied identifier in vault " + vaultGuid + ".");
            }

            resolvedItemGuid = A365Helpers.FirstNonEmpty(item?.GetGUID(), rev.GetItemGUID(), resolvedItemGuid);
            resolvedRevGuid = A365Helpers.FirstNonEmpty(rev.GetGUID(), resolvedRevGuid);
            resolvedHrid = A365Helpers.FirstNonEmpty(rev.GetHRID(), item?.GetHRID(), resolvedHrid);

            IEDMS_VaultFileCache? fileCache = null;
            try { fileCache = EdpUtils.GetEDMS_VaultFileCache(); } catch { }
            string? cacheBase = null;
            try { cacheBase = fileCache?.GetCacheBasePath(); } catch { }
            if (!string.IsNullOrWhiteSpace(cacheBase) && A365Helpers.PathsOverlap(destinationDir, cacheBase!))
            {
                throw OperationException.BadInput("destination_dir must not point inside or overlap Altium's internal vault cache (" + cacheBase + ").");
            }

            Directory.CreateDirectory(destinationDir);
            var usedSubDirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

            DownloadOneRevision(
                vault,
                fileCache,
                rev,
                resolvedItemGuid,
                resolvedRevGuid,
                resolvedHrid,
                "self",
                destinationDir,
                usedSubDirs,
                fileTypeList,
                fileTypes,
                preferCache,
                downloaded,
                warnings);

            if (includeLinkedModels)
            {
                var visited = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { A365Helpers.NormalizeGuid(resolvedRevGuid) };
                int linkedCount = 0;
                try
                {
                    IULB_ItemRevisionLinksResult? linkRes = vault.GetItemRevisionLinks(resolvedRevGuid, string.Empty, WaitOnlyFlags(), null, null);
                    CheckResultOutput(linkRes?.GetOutput(), "GetItemRevisionLinks", warnings);
                    foreach (IULB_ItemRevisionLink link in AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevisionLink>(linkRes?.GetItemRevisionLinks()))
                    {
                        string childRevGuid = (link.GetChildItemRevisionGUID() ?? string.Empty).Trim();
                        string childKey = A365Helpers.NormalizeGuid(childRevGuid);
                        if (childKey.Length == 0 || !visited.Add(childKey))
                        {
                            continue;
                        }

                        if (linkedCount >= MaxLinkedDownloads)
                        {
                            warnings.Add($"Stopped downloading linked models after {MaxLinkedDownloads} child revisions.");
                            break;
                        }

                        linkedCount++;
                        IEDMS_Vault? childVault = vault;
                        string childVaultGuid = (link.GetChildVaultGUID() ?? string.Empty).Trim();
                        if (!A365Helpers.IsNullOrZeroGuid(childVaultGuid) && !A365Helpers.SameGuid(childVaultGuid, vaultGuid))
                        {
                            childVault = FindInstalledVaultByGuid(childVaultGuid);
                            if (childVault == null || !IsVaultOnline(childVault, fallbackConnected: false))
                            {
                                warnings.Add("Skipped linked model " + childRevGuid + ": secondary vault " + childVaultGuid + " is not installed or offline.");
                                continue;
                            }
                        }

                        IULB_ItemRevision? childRev = null;
                        try { childRev = childVault.ItemRevisionByGUID(childRevGuid); } catch { }
                        string childItemGuid = (childRev?.GetItemGUID() ?? string.Empty).Trim();
                        string childHrid = A365Helpers.FirstNonEmpty(childRev?.GetHRID(), link.GetHRID(), childRevGuid);

                        DownloadOneRevision(
                            childVault,
                            fileCache,
                            childRev,
                            childItemGuid,
                            childRevGuid,
                            childHrid,
                            "linked_model",
                            destinationDir,
                            usedSubDirs,
                            fileTypeList,
                            fileTypes,
                            preferCache,
                            downloaded,
                            warnings);
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("Could not enumerate linked child models for download: " + ex.Message);
                }
            }
        }
        else
        {
            warnings.Add("Altium 365 / Managed Vault is not connected or user is signed out; returning cached_only=true without downloading.");
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.cloud_download_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteString("vault_guid", vaultGuid);
        json.WriteString("item_guid", resolvedItemGuid);
        json.WriteString("revision_guid", resolvedRevGuid);
        json.WriteString("hrid", resolvedHrid);
        json.WriteString("destination_dir", destinationDir);
        json.WriteStartArray("files");
        foreach (DownloadedFileRecord f in downloaded)
        {
            json.WriteStartObject();
            json.WriteString("path", f.Path);
            json.WriteString("file_name", f.FileName);
            json.WriteString("kind", f.Kind);
            json.WriteNumber("size_bytes", f.Size);
            json.WriteString("source_item_guid", f.SourceItemGuid);
            json.WriteString("source_revision_guid", f.SourceRevGuid);
            json.WriteString("source_hrid", f.SourceHrid);
            json.WriteString("relation", f.Relation);
            json.WriteBoolean("from_cache", f.FromCache);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static string AllocateUniqueSubDir(string rootDestDir, string hrid, string revGuid, HashSet<string> usedSubDirs)
    {
        string baseSeg = A365Helpers.SanitizePathSegment(A365Helpers.FirstNonEmpty(hrid, revGuid), "revision");
        string candidate = baseSeg;
        if (!usedSubDirs.Add(candidate))
        {
            string normRev = A365Helpers.NormalizeGuid(revGuid);
            string suffix = normRev.Length >= 8 ? normRev.Substring(0, 8) : (usedSubDirs.Count + 1).ToString();
            candidate = A365Helpers.SanitizePathSegment(baseSeg + "_" + suffix, "revision_" + suffix);
            int counter = 2;
            while (!usedSubDirs.Add(candidate))
            {
                candidate = A365Helpers.SanitizePathSegment(baseSeg + "_" + counter, "revision_" + counter);
                counter++;
            }
        }

        return Path.Combine(rootDestDir, candidate);
    }

    private static void DownloadOneRevision(
        IEDMS_Vault vault,
        IEDMS_VaultFileCache? fileCache,
        IULB_ItemRevision? revObj,
        string itemGuid,
        string revGuid,
        string hrid,
        string relation,
        string rootDestDir,
        HashSet<string> usedSubDirs,
        List<TULB_ReleasedFileType> requestedFileTypes,
        TULB_ReleasedFileTypeSet fileTypesSet,
        bool preferCache,
        List<DownloadedFileRecord> collected,
        List<string> warnings)
    {
        string subDir = AllocateUniqueSubDir(rootDestDir, hrid, revGuid, usedSubDirs);
        bool createdDir = !Directory.Exists(subDir);

        // Try cache only when we can satisfy the requested file_types cleanly from Altium's per-type cache paths.
        if (preferCache && fileCache != null && revObj != null)
        {
            var staged = new List<DownloadedFileRecord>();
            try
            {
                if (fileCache.IsRevisionDownloaded(vault, revGuid))
                {
                    bool allRequestedFound = true;
                    foreach (TULB_ReleasedFileType ft in requestedFileTypes)
                    {
                        IEDM_FileResult? perType = fileCache.GetItemRevisionCachedFilesPath(vault, revObj, ft);
                        string cachedPath = (perType?.GetFilePath() ?? string.Empty).Trim();
                        if (perType == null || !perType.GetSuccess() || cachedPath.Length == 0 ||
                            (!File.Exists(cachedPath) && !Directory.Exists(cachedPath)))
                        {
                            allRequestedFound = false;
                            break;
                        }

                        Directory.CreateDirectory(subDir);
                        CopyPathToDirectory(cachedPath, subDir, itemGuid, revGuid, hrid, relation, fromCache: true, staged);
                    }

                    if (allRequestedFound && staged.Count > 0)
                    {
                        collected.AddRange(staged);
                        return;
                    }
                }
            }
            catch
            {
                // Fall back to direct vault download cleanly without partial duplicates.
            }
        }

        try
        {
            Directory.CreateDirectory(subDir);
            var beforeFiles = new HashSet<string>(
                Directory.EnumerateFiles(subDir, "*", SafeEnumerationOptions()),
                StringComparer.OrdinalIgnoreCase);

            IEDM_AsyncFileResult? dlRes = vault.DownloadDataFilesForItemRevision(revGuid, fileTypesSet, subDir, WaitOnlyFlags(), null, null);
            IEDM_FileResult? fileRes = dlRes?.GetResult();
            if (dlRes == null || fileRes == null || !fileRes.GetSuccess())
            {
                string reason = A365Helpers.FirstNonEmpty(fileRes?.GetMessage(), fileRes?.GetFaultCode(), "download returned null/failure");
                warnings.Add("Download failed for " + A365Helpers.FirstNonEmpty(hrid, revGuid) + ": " + reason);
                TryRemoveIfEmpty(subDir, createdDir);
                return;
            }

            int added = 0;
            foreach (string fpath in Directory.EnumerateFiles(subDir, "*", SafeEnumerationOptions()))
            {
                if (!A365Helpers.IsPathUnderDirectory(fpath, subDir)) continue;
                var fi = new FileInfo(fpath);
                if (beforeFiles.Contains(fi.FullName) && fi.LastWriteTimeUtc < DateTime.UtcNow.AddSeconds(-30))
                {
                    continue;
                }

                collected.Add(new DownloadedFileRecord(
                    fi.FullName,
                    fi.Name,
                    A365Helpers.ClassifyDownloadedFileKind(fi.FullName),
                    fi.Length,
                    itemGuid,
                    revGuid,
                    hrid,
                    relation,
                    FromCache: false));
                added++;
            }

            if (added == 0)
            {
                TryRemoveIfEmpty(subDir, createdDir);
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Download error for " + A365Helpers.FirstNonEmpty(hrid, revGuid) + ": " + ex.Message);
            TryRemoveIfEmpty(subDir, createdDir);
        }
    }

    private static EnumerationOptions SafeEnumerationOptions() => new()
    {
        RecurseSubdirectories = true,
        AttributesToSkip = FileAttributes.ReparsePoint,
        IgnoreInaccessible = true,
    };

    private static void TryRemoveIfEmpty(string dir, bool createdDir)
    {
        if (!createdDir) return;
        try
        {
            if (Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any())
            {
                Directory.Delete(dir, recursive: false);
            }
        }
        catch { }
    }

    private static int CopyPathToDirectory(
        string sourcePath,
        string destDir,
        string itemGuid,
        string revGuid,
        string hrid,
        string relation,
        bool fromCache,
        List<DownloadedFileRecord> collected)
    {
        if (A365Helpers.PathsOverlap(sourcePath, destDir))
        {
            return 0;
        }

        int count = 0;
        if (File.Exists(sourcePath))
        {
            string target = Path.Combine(destDir, Path.GetFileName(sourcePath));
            if (!A365Helpers.IsPathUnderDirectory(target, destDir)) return 0;
            SafeOverwriteCopy(sourcePath, target);
            var fi = new FileInfo(target);
            collected.Add(new DownloadedFileRecord(fi.FullName, fi.Name, A365Helpers.ClassifyDownloadedFileKind(fi.FullName), fi.Length, itemGuid, revGuid, hrid, relation, fromCache));
            return 1;
        }

        if (Directory.Exists(sourcePath))
        {
            foreach (string srcFile in Directory.EnumerateFiles(sourcePath, "*", SafeEnumerationOptions()))
            {
                string rel = Path.GetRelativePath(sourcePath, srcFile);
                string target = Path.Combine(destDir, rel);
                if (!A365Helpers.IsPathUnderDirectory(target, destDir)) continue;
                string? targetParent = Path.GetDirectoryName(target);
                if (!string.IsNullOrEmpty(targetParent)) Directory.CreateDirectory(targetParent);
                SafeOverwriteCopy(srcFile, target);
                var fi = new FileInfo(target);
                collected.Add(new DownloadedFileRecord(fi.FullName, fi.Name, A365Helpers.ClassifyDownloadedFileKind(fi.FullName), fi.Length, itemGuid, revGuid, hrid, relation, fromCache));
                count++;
            }
        }

        return count;
    }

    private static void SafeOverwriteCopy(string sourceFile, string targetFile)
    {
        if (File.Exists(targetFile))
        {
            FileAttributes existingAttrs = File.GetAttributes(targetFile);
            if ((existingAttrs & FileAttributes.ReadOnly) != 0)
            {
                File.SetAttributes(targetFile, existingAttrs & ~FileAttributes.ReadOnly);
            }
        }

        File.Copy(sourceFile, targetFile, overwrite: true);
        FileAttributes copiedAttrs = File.GetAttributes(targetFile);
        if ((copiedAttrs & FileAttributes.ReadOnly) != 0)
        {
            File.SetAttributes(targetFile, copiedAttrs & ~FileAttributes.ReadOnly);
        }
    }

    // -----------------------------------------------------------------------
    // browse_cloud_workspace
    // -----------------------------------------------------------------------

    private static void BrowseCloudWorkspace(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        if (action is not ("folders" or "folder_items" or "lifecycles" or "templates" or "users" or "workspaces"))
        {
            throw OperationException.BadInput("Unsupported action " + SchEdit.Quote(action) + "; use folders, folder_items, lifecycles, templates, users, or workspaces.");
        }

        string? requestedVaultGuid = ObjectEdits.Text(input, "vault_guid")?.Trim();
        string? folderGuid = ObjectEdits.Text(input, "folder_guid")?.Trim();
        if (action == "folder_items" && string.IsNullOrWhiteSpace(folderGuid))
        {
            throw OperationException.BadInput("folder_guid is required when action=folder_items.");
        }

        bool recursive = ObjectEdits.Flag(input, "recursive") ?? false;
        string query = (ObjectEdits.Text(input, "query") ?? string.Empty).Trim();
        int pageIndex = input.TryGetProperty("page_index", out JsonElement pEl) && pEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(pEl.GetInt32(), 0, 1000)
            : 0;
        int limit = input.TryGetProperty("limit", out JsonElement lEl) && lEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(lEl.GetInt32(), 1, 200)
            : 50;

        var warnings = new List<string>();
        (SessionAccountInfo acct, IEDMS_Vault? vault, bool connected, bool cachedOnly) =
            ResolveVaultContext(client, requestedVaultGuid, warnings);
        string vaultGuid = A365Helpers.FirstNonEmpty(vault?.GetVaultGUID(), requestedVaultGuid);

        int totalCount = 0;
        int returned = 0;
        bool truncated = false;

        List<(string Guid, string ParentGuid, string Hrid, string Desc, string TypeGuid, string TypeHrid, string Naming, bool CanRead, bool CanCreate, bool CanUpdate, bool CanDelete, bool IsShared)>? folders = null;
        List<(string Guid, string Hrid, string VGuid, string ObjClass, string Desc, string ItemGuid, string RevGuid, string RevId, string LcState, string FGuid, List<(string Name, string Value)> Params)>? items = null;
        List<(string Guid, string Hrid, int StageCount, List<(string Guid, string Hrid, string Before, string After, string Menu)> Transitions)>? lcDefs = null;
        List<(string Guid, string DefGuid, string StageGuid, string Hrid, string Desc, bool IsInit, int Index)>? lcStates = null;
        List<(string Guid, string Hrid, string Desc)>? contentTypes = null;
        List<(string Guid, string Hrid, string Desc)>? namingSchemes = null;
        List<(string Guid, string UserName, string FullName, string Email, string Org)>? users = null;
        List<(int Id, string Name, string Desc, string Url, string TypeName, string StatusName, bool IsDef, bool IsAdmin, int CurUsers, int MaxUsers)>? workspaces = null;

        if (action == "workspaces")
        {
            workspaces = new List<(int, string, string, string, string, string, bool, bool, int, int)>();
            if (!acct.A365SignedIn)
            {
                warnings.Add("Not signed in to Altium 365; workspace list is unavailable (no login dialog triggered).");
            }
            else
            {
                try
                {
                    IEDMS_AFSManager? afs = EdpUtils.GetAFSManager();
                    if (afs == null)
                    {
                        warnings.Add("AFS workspace manager is unavailable in this Altium session.");
                    }
                    else if (!afs.GetIsWorkspacesLoaded())
                    {
                        warnings.Add("Altium AFS workspaces have not finished loading yet in this session.");
                    }
                    else
                    {
                        List<IEDMS_UserWorkspaceInfo> list = AltiumSdkCompat.ReadInterfaceList<IEDMS_UserWorkspaceInfo>(afs.GetWorkspaces());
                        totalCount = list.Count;
                        foreach (IEDMS_UserWorkspaceInfo ws in list.Skip(pageIndex * limit).Take(limit))
                        {
                            workspaces.Add((
                                ws.GetWorkspaceId(),
                                ws.GetName() ?? string.Empty,
                                ws.GetDescription() ?? string.Empty,
                                A365Helpers.FirstNonEmpty(ws.GetDisplayHostingUrl(), ws.GetHostingUrl()),
                                ws.GetTypeName() ?? string.Empty,
                                ws.GetStatusName() ?? string.Empty,
                                ws.GetIsDefault(),
                                ws.GetIsAdministrator(),
                                ws.GetCurrentUserCount(),
                                ws.GetMaxUser()));
                        }

                        returned = workspaces.Count;
                        truncated = totalCount > (pageIndex * limit) + returned;
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("Could not enumerate Altium 365 workspaces: " + ex.Message);
                }
            }
        }
        else if (cachedOnly || vault == null)
        {
            warnings.Add("Altium 365 / Managed Vault is not connected or user is signed out; returning cached_only=true without triggering sign-in dialogs.");
        }
        else if (action == "folders")
        {
            folders = new List<(string, string, string, string, string, string, string, bool, bool, bool, bool, bool)>();
            try
            {
                var folderTypeMap = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                try
                {
                    IULB_FolderTypesResult? ftRes = vault.GetAllFolderTypes(WaitOnlyFlags(), null, null);
                    CheckResultOutput(ftRes?.GetOutput(), "GetAllFolderTypes", warnings);
                    foreach (IULB_FolderType ft in AltiumSdkCompat.ReadInterfaceList<IULB_FolderType>(ftRes?.GetFolderTypes()))
                    {
                        string k = A365Helpers.NormalizeGuid(ft.GetGUID());
                        if (k.Length > 0) folderTypeMap[k] = ft.GetHRID() ?? string.Empty;
                    }
                }
                catch { }

                IULB_FoldersResult? fRes = string.IsNullOrWhiteSpace(folderGuid)
                    ? vault.GetAllFolders(WaitOnlyFlags(), null, null)
                    : vault.GetFolders(folderGuid!, string.Empty, recursive, WaitOnlyFlags(), null, null);
                CheckResultOutput(fRes?.GetOutput(), "GetFolders", warnings);

                var allFolders = new List<IULB_Folder>();
                var visited = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                bool capped = false;
                foreach (IULB_Folder f in AltiumSdkCompat.ReadInterfaceList<IULB_Folder>(fRes?.GetFolders()))
                {
                    FlattenFolders(f, 0, visited, allFolders, ref capped);
                }

                if (capped)
                {
                    warnings.Add($"Folder traversal capped at {MaxFoldersCollected} folders or depth {MaxFolderDepth}.");
                }

                IEnumerable<IULB_Folder> filtered = allFolders;
                if (query.Length > 0)
                {
                    filtered = filtered.Where(f =>
                        (f.GetHRID() ?? string.Empty).IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0 ||
                        (f.GetDescription() ?? string.Empty).IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0);
                }

                List<IULB_Folder> matched = filtered.ToList();
                totalCount = matched.Count;
                foreach (IULB_Folder f in matched.Skip(pageIndex * limit).Take(limit))
                {
                    string ftGuid = f.GetFolderTypeGUID() ?? string.Empty;
                    string ftKey = A365Helpers.NormalizeGuid(ftGuid);
                    folderTypeMap.TryGetValue(ftKey, out string? ftHrid);
                    folders.Add((
                        f.GetGUID() ?? string.Empty,
                        f.GetParentFolderGUID() ?? string.Empty,
                        f.GetHRID() ?? string.Empty,
                        f.GetDescription() ?? string.Empty,
                        ftGuid,
                        ftHrid ?? string.Empty,
                        f.GetNamingScheme() ?? string.Empty,
                        f.GetCanRead(),
                        f.GetCanCreate(),
                        f.GetCanUpdate(),
                        f.GetCanDelete(),
                        f.GetIsShared()));
                }

                returned = folders.Count;
                truncated = totalCount > (pageIndex * limit) + returned;
            }
            catch (Exception ex)
            {
                warnings.Add("Could not browse vault folders: " + ex.Message);
            }
        }
        else if (action == "folder_items")
        {
            items = new List<(string, string, string, string, string, string, string, string, string, string, List<(string, string)>)>();
            try
            {
                Dictionary<string, string> stateMap = BuildLifecycleStateNameMap(vault, warnings);
                var getOpts = new TEDMS_GetOptions();
                getOpts.Set(TEDMS_GetOption.eGetOption_GetEffectiveItemRevision);
                getOpts.Set(TEDMS_GetOption.eGetOption_IncludeItemRevisionParameters);
                if (recursive)
                {
                    getOpts.Set(TEDMS_GetOption.eGetOption_Recursive);
                }

                bool haveExactTotal = false;
                try
                {
                    IEDM_ItemsCountResult? cntRes = vault.GetFolderItemsCount(folderGuid!, string.Empty, query, string.Empty, string.Empty, getOpts, WaitOnlyFlags(), null, null);
                    CheckResultOutput(cntRes?.GetOutput(), "GetFolderItemsCount", warnings);
                    if (cntRes != null)
                    {
                        totalCount = cntRes.GetItemsCount();
                        haveExactTotal = true;
                    }
                }
                catch { }

                IULB_ItemsResult? itemsRes = vault.GetItemsPerPageForFolder(
                    folderGuid!,
                    string.Empty,
                    query,
                    string.Empty,
                    string.Empty,
                    getOpts,
                    WaitOnlyFlags(),
                    null,
                    null,
                    pageIndex,
                    limit);
                CheckResultOutput(itemsRes?.GetOutput(), "GetItemsPerPageForFolder", warnings);

                List<IULB_Item> itemList = AltiumSdkCompat.ReadInterfaceList<IULB_Item>(itemsRes?.GetItems());
                foreach (IULB_Item it in itemList.Take(limit))
                {
                    string ig = it.GetGUID() ?? string.Empty;
                    IULB_ItemRevision? rev = null;
                    try
                    {
                        List<IULB_ItemRevision> revs = AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevision>(it.GetRevisions());
                        rev = revs.LastOrDefault() ?? (ig.Length > 0 ? vault.GetLastItemRevision(ig) : null);
                    }
                    catch { }

                    var plist = new List<(string Name, string Value)>();
                    if (rev != null) ReadRevisionParameters(rev, plist, maxCount: 64);
                    else ReadItemParameters(it, plist, maxCount: 64);

                    items.Add((
                        ig,
                        it.GetHRID() ?? string.Empty,
                        vaultGuid,
                        "item",
                        A365Helpers.FirstNonEmpty(it.GetDescription(), rev?.GetDescription()),
                        ig,
                        rev?.GetGUID() ?? string.Empty,
                        rev?.GetRevisionId() ?? string.Empty,
                        rev != null ? ResolveLifecycleName(rev.GetLifeCycleStateGUID(), stateMap) : string.Empty,
                        A365Helpers.FirstNonEmpty(it.GetFolderGUID(), folderGuid),
                        plist));
                }

                returned = items.Count;
                if (!haveExactTotal)
                {
                    totalCount = (pageIndex * limit) + returned;
                    truncated = itemList.Count >= limit;
                }
                else
                {
                    truncated = totalCount > (pageIndex * limit) + returned;
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not list folder items: " + ex.Message);
            }
        }
        else if (action == "lifecycles")
        {
            lcDefs = new List<(string, string, int, List<(string, string, string, string, string)>)>();
            lcStates = new List<(string, string, string, string, string, bool, int)>();
            try
            {
                IULB_LifeCycleDefinitionsResult? defRes = vault.GetAllLifeCycleDefinitions(WaitOnlyFlags(), null, null);
                CheckResultOutput(defRes?.GetOutput(), "GetAllLifeCycleDefinitions", warnings);
                List<IULB_LifeCycleDefinition> allDefs = AltiumSdkCompat.ReadInterfaceList<IULB_LifeCycleDefinition>(defRes?.GetLifeCycleDefinitions());

                IULB_LifeCycleStatesResult? stRes = vault.GetAllLifeCycleStates(WaitOnlyFlags(), null, null);
                CheckResultOutput(stRes?.GetOutput(), "GetAllLifeCycleStates", warnings);
                List<IULB_LifeCycleState> allStates = AltiumSdkCompat.ReadInterfaceList<IULB_LifeCycleState>(stRes?.GetLifeCycleStates());

                foreach (IULB_LifeCycleDefinition def in allDefs.Skip(pageIndex * limit).Take(limit))
                {
                    var trans = new List<(string, string, string, string, string)>();
                    int tc = Math.Min(def.GetStateTransitionCount(), 100);
                    for (int i = 0; i < tc; i++)
                    {
                        IULB_LifeCycleStateTransition? tr = def.GetStateTransition(i);
                        if (tr == null) continue;
                        trans.Add((
                            tr.GetGUID() ?? string.Empty,
                            tr.GetHRID() ?? string.Empty,
                            tr.GetStateBeforeGUID() ?? string.Empty,
                            tr.GetStateAfterGUID() ?? string.Empty,
                            tr.GetMenuTextFormat() ?? string.Empty));
                    }

                    lcDefs.Add((def.GetGUID() ?? string.Empty, def.GetHRID() ?? string.Empty, def.GetStageCount(), trans));
                }

                foreach (IULB_LifeCycleState st in allStates.Skip(pageIndex * limit).Take(limit))
                {
                    lcStates.Add((
                        st.GetGUID() ?? string.Empty,
                        st.GetDefinitionGUID() ?? string.Empty,
                        st.GetStageGUID() ?? string.Empty,
                        st.GetHRID() ?? string.Empty,
                        st.GetDescription() ?? string.Empty,
                        st.GetIsInitialState(),
                        st.GetIndex()));
                }

                totalCount = allDefs.Count + allStates.Count;
                returned = lcDefs.Count + lcStates.Count;
                truncated = allDefs.Count > (pageIndex * limit) + lcDefs.Count ||
                    allStates.Count > (pageIndex * limit) + lcStates.Count;
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read lifecycle definitions/states: " + ex.Message);
            }
        }
        else if (action == "templates")
        {
            contentTypes = new List<(string, string, string)>();
            namingSchemes = new List<(string, string, string)>();
            try
            {
                IULB_ContentTypesResult? ctRes = vault.GetAllContentTypes(WaitOnlyFlags(), null, null);
                CheckResultOutput(ctRes?.GetOutput(), "GetAllContentTypes", warnings);
                List<IULB_ContentType> allCts = AltiumSdkCompat.ReadInterfaceList<IULB_ContentType>(ctRes?.GetContentTypes());

                IULB_RevisionNamingSchemesResult? rnRes = vault.GetAllRevisionNamingSchemes(WaitOnlyFlags(), null, null);
                CheckResultOutput(rnRes?.GetOutput(), "GetAllRevisionNamingSchemes", warnings);
                List<IULB_RevisionNamingScheme> allSchemes = AltiumSdkCompat.ReadInterfaceList<IULB_RevisionNamingScheme>(rnRes?.GetRevisionNamingSchemes());

                foreach (IULB_ContentType ct in allCts.Skip(pageIndex * limit).Take(limit))
                {
                    contentTypes.Add((ct.GetGUID() ?? string.Empty, ct.GetHRID() ?? string.Empty, ct.GetDescription() ?? string.Empty));
                }

                foreach (IULB_RevisionNamingScheme rn in allSchemes.Skip(pageIndex * limit).Take(limit))
                {
                    namingSchemes.Add((rn.GetGUID() ?? string.Empty, rn.GetHRID() ?? string.Empty, rn.GetItemRevisionSeparator() ?? string.Empty));
                }

                totalCount = allCts.Count + allSchemes.Count;
                returned = contentTypes.Count + namingSchemes.Count;
                truncated = allCts.Count > (pageIndex * limit) + contentTypes.Count ||
                    allSchemes.Count > (pageIndex * limit) + namingSchemes.Count;
            }
            catch (Exception ex)
            {
                warnings.Add("Could not read workspace content types / naming schemes: " + ex.Message);
            }
        }
        else if (action == "users")
        {
            users = new List<(string, string, string, string, string)>();
            try
            {
                // Request limit + 1 so we can accurately report truncated=true when more users exist.
                int fetchCap = Math.Min((pageIndex + 1) * limit + 1, 500);
                IEDM_UsersResult? uRes = AltiumSdkCompat.TrySearchVaultUsers(vault, query, fetchCap, WaitOnlyFlags());
                CheckResultOutput(uRes?.GetOutput(), "SearchUsers", warnings);
                List<IEDM_User> list = AltiumSdkCompat.ReadInterfaceList<IEDM_User>(uRes?.GetUsers());
                if (list.Count == 0 && query.Length == 0)
                {
                    IEDM_User? self = null;
                    try { self = vault.GetUserDetails(); } catch { }
                    if (self != null) list.Add(self);
                }

                bool hasMore = list.Count > (pageIndex + 1) * limit;
                foreach (IEDM_User u in list.Skip(pageIndex * limit).Take(limit))
                {
                    users.Add((
                        u.GetGUID() ?? string.Empty,
                        u.GetUserName() ?? string.Empty,
                        u.GetFullName() ?? string.Empty,
                        u.GetEmail() ?? string.Empty,
                        u.GetOrganizationName() ?? string.Empty));
                }

                returned = users.Count;
                totalCount = hasMore ? (pageIndex * limit) + returned + 1 : Math.Min(list.Count, (pageIndex * limit) + returned);
                truncated = hasMore;
            }
            catch (Exception ex)
            {
                warnings.Add("Could not search workspace users: " + ex.Message);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.cloud_workspace_browse");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteString("vault_guid", vaultGuid);
        json.WriteNumber("total_count", totalCount);
        json.WriteNumber("returned", returned);
        json.WriteBoolean("truncated", truncated);

        if (folders != null)
        {
            json.WriteStartArray("folders");
            foreach (var f in folders)
            {
                json.WriteStartObject();
                json.WriteString("guid", f.Guid);
                json.WriteString("parent_folder_guid", f.ParentGuid);
                json.WriteString("hrid", f.Hrid);
                json.WriteString("description", f.Desc);
                json.WriteString("folder_type_guid", f.TypeGuid);
                json.WriteString("folder_type_hrid", f.TypeHrid);
                json.WriteString("naming_scheme", f.Naming);
                json.WriteBoolean("can_read", f.CanRead);
                json.WriteBoolean("can_create", f.CanCreate);
                json.WriteBoolean("can_update", f.CanUpdate);
                json.WriteBoolean("can_delete", f.CanDelete);
                json.WriteBoolean("is_shared", f.IsShared);
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        if (items != null)
        {
            json.WriteStartArray("items");
            foreach (var it in items)
            {
                json.WriteStartObject();
                json.WriteString("guid", it.Guid);
                json.WriteString("hrid", it.Hrid);
                json.WriteString("vault_guid", it.VGuid);
                json.WriteString("object_class", it.ObjClass);
                json.WriteString("description", it.Desc);
                if (it.ItemGuid.Length > 0) json.WriteString("item_guid", it.ItemGuid);
                if (it.RevGuid.Length > 0) json.WriteString("revision_guid", it.RevGuid);
                if (it.RevId.Length > 0) json.WriteString("revision_id", it.RevId);
                if (it.LcState.Length > 0) json.WriteString("lifecycle_state", it.LcState);
                if (it.FGuid.Length > 0) json.WriteString("folder_guid", it.FGuid);
                json.WriteStartArray("parameters");
                foreach ((string pn, string pv) in it.Params)
                {
                    json.WriteStartObject();
                    json.WriteString("name", pn);
                    json.WriteString("value", pv);
                    json.WriteEndObject();
                }

                json.WriteEndArray();
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        if (lcDefs != null)
        {
            json.WriteStartArray("lifecycle_definitions");
            foreach (var d in lcDefs)
            {
                json.WriteStartObject();
                json.WriteString("guid", d.Guid);
                json.WriteString("hrid", d.Hrid);
                json.WriteNumber("stage_count", d.StageCount);
                json.WriteStartArray("transitions");
                foreach (var tr in d.Transitions)
                {
                    json.WriteStartObject();
                    json.WriteString("guid", tr.Guid);
                    json.WriteString("hrid", tr.Hrid);
                    json.WriteString("state_before_guid", tr.Before);
                    json.WriteString("state_after_guid", tr.After);
                    json.WriteString("menu_text", tr.Menu);
                    json.WriteEndObject();
                }

                json.WriteEndArray();
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        if (lcStates != null)
        {
            json.WriteStartArray("lifecycle_states");
            foreach (var s in lcStates)
            {
                json.WriteStartObject();
                json.WriteString("guid", s.Guid);
                json.WriteString("definition_guid", s.DefGuid);
                json.WriteString("stage_guid", s.StageGuid);
                json.WriteString("hrid", s.Hrid);
                json.WriteString("description", s.Desc);
                json.WriteBoolean("is_initial", s.IsInit);
                json.WriteNumber("index", s.Index);
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        if (contentTypes != null)
        {
            json.WriteStartArray("content_types");
            foreach (var ct in contentTypes)
            {
                json.WriteStartObject();
                json.WriteString("guid", ct.Guid);
                json.WriteString("hrid", ct.Hrid);
                json.WriteString("description", ct.Desc);
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        if (namingSchemes != null)
        {
            json.WriteStartArray("revision_naming_schemes");
            foreach (var rn in namingSchemes)
            {
                json.WriteStartObject();
                json.WriteString("guid", rn.Guid);
                json.WriteString("hrid", rn.Hrid);
                json.WriteString("description", rn.Desc);
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        if (users != null)
        {
            json.WriteStartArray("users");
            foreach (var u in users)
            {
                json.WriteStartObject();
                json.WriteString("guid", u.Guid);
                json.WriteString("user_name", u.UserName);
                json.WriteString("full_name", u.FullName);
                json.WriteString("email", u.Email);
                json.WriteString("organization", u.Org);
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        if (workspaces != null)
        {
            json.WriteStartArray("workspaces");
            foreach (var w in workspaces)
            {
                json.WriteStartObject();
                json.WriteNumber("workspace_id", w.Id);
                json.WriteString("name", w.Name);
                json.WriteString("description", w.Desc);
                json.WriteString("hosting_url", w.Url);
                json.WriteString("type_name", w.TypeName);
                json.WriteString("status_name", w.StatusName);
                json.WriteBoolean("is_default", w.IsDef);
                json.WriteBoolean("is_administrator", w.IsAdmin);
                json.WriteNumber("current_user_count", w.CurUsers);
                json.WriteNumber("max_user", w.MaxUsers);
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // Internal Serialization Helpers
    // -----------------------------------------------------------------------

    private sealed record DownloadedFileRecord(
        string Path,
        string FileName,
        string Kind,
        long Size,
        string SourceItemGuid,
        string SourceRevGuid,
        string SourceHrid,
        string Relation,
        bool FromCache);

    private static void WriteRevisionObject(Utf8JsonWriter json, IULB_ItemRevision rev, Dictionary<string, string> stateMap)
    {
        string lcGuid = rev.GetLifeCycleStateGUID() ?? string.Empty;
        json.WriteStartObject();
        json.WriteString("revision_guid", rev.GetGUID() ?? string.Empty);
        json.WriteString("item_guid", rev.GetItemGUID() ?? string.Empty);
        json.WriteString("hrid", rev.GetHRID() ?? string.Empty);
        json.WriteString("revision_id", rev.GetRevisionId() ?? string.Empty);
        json.WriteString("name", rev.GetName() ?? string.Empty);
        json.WriteString("description", rev.GetDescription() ?? string.Empty);
        json.WriteString("comment", rev.GetComment() ?? string.Empty);
        json.WriteString("lifecycle_state_guid", lcGuid);
        json.WriteString("lifecycle_state", ResolveLifecycleName(lcGuid, stateMap));
        json.WriteString("content_type_guid", rev.GetContentTypeGUID() ?? string.Empty);
        json.WriteString("folder_guid", rev.GetFolderGUID() ?? string.Empty);
        json.WriteString("release_date", A365Helpers.FormatOleDateUtc(rev.GetReleaseDate()));
        json.WriteString("created_by", A365Helpers.FirstNonEmpty(rev.GetCreatedByName(), rev.GetCreatedByGUID()));
        json.WriteString("created_at", A365Helpers.FormatOleDateUtc(rev.GetCreatedDate()));
        json.WriteString("modified_by", A365Helpers.FirstNonEmpty(rev.GetLastModifiedByName(), rev.GetLastModifiedByGUID()));
        json.WriteString("modified_at", A365Helpers.FormatOleDateUtc(rev.GetLastModifiedDate()));
        bool isActive = true;
        try { isActive = rev.GetIsActive(); } catch { }
        json.WriteBoolean("is_active", isActive);
        json.WriteEndObject();
    }

    private static void ReadRevisionParameters(IULB_ItemRevision rev, List<(string Name, string Value)> dest, int maxCount)
    {
        try
        {
            int count = Math.Min(rev.GetParameterCount(), maxCount);
            for (int i = 0; i < count; i++)
            {
                string pn = rev.GetParameterName(i) ?? string.Empty;
                string pv = rev.GetParameterValue(i) ?? string.Empty;
                if (pn.Length > 0) dest.Add((pn, pv));
            }
        }
        catch { }
    }

    private static void ReadItemParameters(IULB_Item item, List<(string Name, string Value)> dest, int maxCount)
    {
        try
        {
            int count = Math.Min(item.GetParameterCount(), maxCount);
            for (int i = 0; i < count; i++)
            {
                string pn = item.GetParameterName(i) ?? string.Empty;
                string pv = item.GetParameterValue(i) ?? string.Empty;
                if (pn.Length > 0) dest.Add((pn, pv));
            }
        }
        catch { }
    }

    private static void CollectDataFiles(
        IULB_DataFolder folder,
        string folderHrid,
        int depth,
        HashSet<string> visitedFolders,
        List<(string Guid, string Hrid, string Location, string FolderHrid, string Kind, string Hash)> dest,
        ref bool truncated)
    {
        if (depth > MaxDataFolderDepth || dest.Count >= MaxDataFilesReturned)
        {
            truncated = true;
            return;
        }

        string fKey = A365Helpers.NormalizeGuid(folder.GetGUID());
        if (fKey.Length > 0 && !visitedFolders.Add(fKey))
        {
            return;
        }

        int fc = folder.GetFileCount();
        for (int i = 0; i < fc; i++)
        {
            if (dest.Count >= MaxDataFilesReturned)
            {
                truncated = true;
                return;
            }

            IULB_DataFile? df = folder.GetFile(i);
            if (df == null) continue;
            string loc = df.GetLocation() ?? string.Empty;
            string name = A365Helpers.FirstNonEmpty(df.GetHRID(), loc);
            dest.Add((
                df.GetGUID() ?? string.Empty,
                name,
                loc,
                folderHrid,
                A365Helpers.ClassifyDownloadedFileKind(A365Helpers.FirstNonEmpty(loc, name)),
                df.GetHash() ?? string.Empty));
        }

        int sc = folder.GetFolderCount();
        for (int i = 0; i < sc; i++)
        {
            IULB_DataFolder? sub = folder.GetFolder(i);
            if (sub != null)
            {
                string subHrid = sub.GetHRID() ?? string.Empty;
                string combined = folderHrid.Length > 0 && subHrid.Length > 0 ? folderHrid + "/" + subHrid : (subHrid.Length > 0 ? subHrid : folderHrid);
                CollectDataFiles(sub, combined, depth + 1, visitedFolders, dest, ref truncated);
            }
        }
    }

    private static void CollectBomNodes(
        IULB_ItemRevisionNode node,
        int depth,
        int maxDepth,
        Dictionary<string, string> stateMap,
        HashSet<string> branchStack,
        List<(int Depth, string VGuid, string IGuid, string RGuid, string Hrid, string Desc, string LcState)> dest,
        ref bool truncated)
    {
        if (depth > maxDepth)
        {
            return;
        }

        if (dest.Count >= MaxBomNodesReturned)
        {
            truncated = true;
            return;
        }

        IULB_ItemRevision? rev = node.GetItemRevision();
        string revKey = rev != null ? A365Helpers.NormalizeGuid(rev.GetGUID()) : string.Empty;
        if (revKey.Length > 0 && !branchStack.Add(revKey))
        {
            return;
        }

        try
        {
            if (rev != null)
            {
                dest.Add((
                    depth,
                    node.GetItemRevisionVaultGUID() ?? string.Empty,
                    rev.GetItemGUID() ?? string.Empty,
                    rev.GetGUID() ?? string.Empty,
                    rev.GetHRID() ?? string.Empty,
                    rev.GetDescription() ?? string.Empty,
                    ResolveLifecycleName(rev.GetLifeCycleStateGUID(), stateMap)));
            }

            int childCount = node.GetNodeCount();
            for (int i = 0; i < childCount; i++)
            {
                IULB_ItemRevisionNode? child = node.GetNode(i);
                if (child != null)
                {
                    CollectBomNodes(child, depth + 1, maxDepth, stateMap, branchStack, dest, ref truncated);
                }
            }
        }
        finally
        {
            if (revKey.Length > 0) branchStack.Remove(revKey);
        }
    }

    private static void FlattenFolders(
        IULB_Folder folder,
        int depth,
        HashSet<string> visited,
        List<IULB_Folder> dest,
        ref bool capped)
    {
        if (depth > MaxFolderDepth || dest.Count >= MaxFoldersCollected)
        {
            capped = true;
            return;
        }

        string key = A365Helpers.NormalizeGuid(folder.GetGUID());
        if (key.Length > 0 && !visited.Add(key))
        {
            return;
        }

        dest.Add(folder);
        int subCount = folder.GetSubFolderCount();
        for (int i = 0; i < subCount; i++)
        {
            IULB_Folder? sub = folder.GetSubFolder(i);
            if (sub != null)
            {
                FlattenFolders(sub, depth + 1, visited, dest, ref capped);
            }
        }
    }

    private static void WriteStringArray(Utf8JsonWriter json, string name, List<string> values)
    {
        json.WriteStartArray(name);
        foreach (string v in values) json.WriteStringValue(v);
        json.WriteEndArray();
    }
}
