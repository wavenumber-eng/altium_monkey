#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.A365;
using AgentMonkey.Core.Libraries;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_IntegratedLibrary;
using RT_Library;
using RT_PCB;
using RT_Workspace;
using Rt_EDMS;
using Rt_Schematic;
using EdpUtils = EDP.Utils;
using IntLibGlobals = IntegratedLibrary.GlobalVars;

namespace AgentMonkey.Altium;

/// <summary>
/// Stock file-based library management, read-only Altium 365 / Managed Vault
/// inspection, and placed-component source library lookup/opening.
/// Strictly non-modal: never calls AddRemoveLibraries(), OpenDocument("INTLIB"),
/// Login*(), or passes edmsShowDialog.
/// </summary>
internal static class StockLibraryOperations
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["list_installed_libraries"] = (input, json) => ListInstalledLibraries(client, input, json);
        operations["manage_installed_libraries"] = (input, json) => ManageInstalledLibraries(input, json);
        operations["search_library_components"] = (input, json) => SearchLibraryComponents(input, json);
        operations["list_cloud_libraries"] = (input, json) => ListCloudLibraries(client, json);
        operations["search_cloud_components"] = (input, json) => SearchCloudComponents(client, input, json);
        operations["resolve_component_source"] = (input, json) => ResolveOrOpenComponentSource(client, input, json, openFiles: false);
        operations["open_component_source"] = (input, json) => ResolveOrOpenComponentSource(client, input, json, openFiles: true);
    }

    // -----------------------------------------------------------------------
    // list_installed_libraries
    // -----------------------------------------------------------------------

    private static void ListInstalledLibraries(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string? projectPath = ObjectEdits.Text(input, "project_path");
        bool includeAvailable = ObjectEdits.Flag(input, "include_available") ?? true;
        var warnings = new List<string>();

        IIntegratedLibraryManager ilm = RequireIlm();
        ApplyProjectContext(ilm, projectPath, warnings);

        Dictionary<string, (string Guid, bool Activated, string Name)> metadataByPath = ReadMetadataIndex(warnings);
        var installedPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.installed_libraries");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");

        json.WriteStartArray("installed");
        int installedCount = ilm.InstalledLibraryCount();
        for (int i = 0; i < installedCount; i++)
        {
            string libPath = (ilm.InstalledLibraryPath(i) ?? string.Empty).Trim();
            if (libPath.Length == 0) continue;
            installedPaths.Add(libPath);
            WriteLibraryRecord(json, libPath, null, "installed", metadataByPath);
        }

        json.WriteEndArray();

        json.WriteStartArray("available");
        if (includeAvailable)
        {
            int availCount = ilm.AvailableLibraryCount();
            for (int i = 0; i < availCount; i++)
            {
                string libPath = (ilm.AvailableLibraryPath(i) ?? string.Empty).Trim();
                if (libPath.Length == 0) continue;
                string? typeName = null;
                try { typeName = ilm.AvailableLibraryType(i).ToString(); } catch { }
                string scope = installedPaths.Contains(libPath) ? "installed" : "available";
                WriteLibraryRecord(json, libPath, typeName, scope, metadataByPath);
            }
        }

        json.WriteEndArray();
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // manage_installed_libraries
    // -----------------------------------------------------------------------

    private static void ManageInstalledLibraries(JsonElement input, Utf8JsonWriter json)
    {
        string rawAction = ObjectEdits.Text(input, "action") ?? string.Empty;
        string action = LibraryHelpers.NormalizeManageAction(rawAction);
        if (action.Length == 0)
        {
            throw OperationException.BadInput("Unsupported action " + SchEdit.Quote(rawAction) + "; use install, uninstall, activate, or deactivate.");
        }

        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;
        if (!input.TryGetProperty("library_paths", out JsonElement arr) || arr.ValueKind != JsonValueKind.Array || arr.GetArrayLength() == 0)
        {
            throw OperationException.BadInput("library_paths must be a non-empty array of absolute library file paths.");
        }

        var normalizedPaths = new List<string>();
        foreach (JsonElement el in arr.EnumerateArray())
        {
            string raw = el.GetString() ?? string.Empty;
            if (!ReadOperations.TryNormalizeAbsolutePath(raw, out string norm))
            {
                throw OperationException.BadInput("Library path must be absolute: " + raw);
            }

            if (action == "install")
            {
                if (!LibraryHelpers.IsSupportedInstalledLibraryExtension(norm))
                {
                    throw OperationException.BadInput("Unsupported library file extension: " + norm + " (expected .SchLib, .PcbLib, .IntLib, .DbLib, or .SvnDbLib).");
                }

                if (!File.Exists(norm))
                {
                    throw OperationException.NotFound("file_not_found", "Library file not found: " + norm);
                }
            }

            normalizedPaths.Add(norm);
        }

        IIntegratedLibraryManager ilm = RequireIlm();
        var installed = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        int beforeCount = ilm.InstalledLibraryCount();
        for (int i = 0; i < beforeCount; i++)
        {
            string p = ilm.InstalledLibraryPath(i) ?? string.Empty;
            if (p.Length > 0) installed.Add(Path.GetFullPath(p));
        }

        var changed = new List<string>();
        var skipped = new List<string>();
        var warnings = new List<string>();

        foreach (string path in normalizedPaths)
        {
            bool isInstalled = installed.Contains(path);
            if (action == "install")
            {
                if (isInstalled)
                {
                    skipped.Add(path);
                    continue;
                }

                if (!dryRun)
                {
                    ilm.InstallLibrary(path);
                    installed.Add(path);
                }

                changed.Add(path);
            }
            else if (action == "uninstall")
            {
                if (!isInstalled)
                {
                    skipped.Add(path);
                    continue;
                }

                if (!dryRun)
                {
                    ilm.UninstallLibrary(path);
                    installed.Remove(path);
                }

                changed.Add(path);
            }
            else if (action == "activate")
            {
                if (!isInstalled)
                {
                    skipped.Add(path);
                    warnings.Add("Cannot activate library that is not installed: " + path);
                    continue;
                }

                if (!dryRun)
                {
                    ilm.ActivateLibrary(path);
                }

                changed.Add(path);
            }
            else if (action == "deactivate")
            {
                if (!isInstalled)
                {
                    skipped.Add(path);
                    warnings.Add("Cannot deactivate library that is not installed: " + path);
                    continue;
                }

                if (!dryRun)
                {
                    ilm.DeactivateLibrary(path);
                }

                changed.Add(path);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.manage_libraries_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteBoolean("dry_run", dryRun);
        WriteStringArray(json, "changed", changed);
        WriteStringArray(json, "skipped", skipped);
        json.WriteNumber("installed_count", dryRun ? beforeCount : ilm.InstalledLibraryCount());
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // search_library_components
    // -----------------------------------------------------------------------

    private static void SearchLibraryComponents(JsonElement input, Utf8JsonWriter json)
    {
        string query = (ObjectEdits.Text(input, "query") ?? string.Empty).Trim();
        string? projectPath = ObjectEdits.Text(input, "project_path");
        int limit = input.TryGetProperty("limit", out JsonElement limEl) && limEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(limEl.GetInt32(), 1, 200)
            : 50;

        var filterPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (input.TryGetProperty("library_paths", out JsonElement pathsEl) && pathsEl.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement p in pathsEl.EnumerateArray())
            {
                string raw = p.GetString() ?? string.Empty;
                if (ReadOperations.TryNormalizeAbsolutePath(raw, out string norm))
                {
                    filterPaths.Add(norm);
                }
            }
        }

        var warnings = new List<string>();
        IIntegratedLibraryManager ilm = RequireIlm();
        ApplyProjectContext(ilm, projectPath, warnings);
        ILibraryDataReader? reader = TryGetLibraryDataReader();

        var matches = new List<ComponentSearchEntry>();
        int totalMatched = 0;

        // Build target library list: explicit filterPaths, or all available libraries.
        var targetLibraries = new List<(string Path, string Guid, string Name)>();
        var metaByPath = ReadMetadataIndex(warnings);

        if (filterPaths.Count > 0)
        {
            foreach (string p in filterPaths)
            {
                metaByPath.TryGetValue(p, out var m);
                targetLibraries.Add((p, m.Guid ?? string.Empty, string.IsNullOrEmpty(m.Name) ? Path.GetFileNameWithoutExtension(p) : m.Name));
            }
        }
        else
        {
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            int availCount = ilm.AvailableLibraryCount();
            for (int i = 0; i < availCount; i++)
            {
                string p = (ilm.AvailableLibraryPath(i) ?? string.Empty).Trim();
                if (p.Length == 0 || !seen.Add(p)) continue;
                metaByPath.TryGetValue(p, out var m);
                targetLibraries.Add((p, m.Guid ?? string.Empty, string.IsNullOrEmpty(m.Name) ? Path.GetFileNameWithoutExtension(p) : m.Name));
            }
        }

        // Scan target libraries via ILibraryDataReader (fast cached metadata) with IIntegratedLibraryManager fallback.
        foreach (var lib in targetLibraries)
        {
            bool isIntLib = SafeIsIntLib(lib.Path);
            bool scannedViaReader = false;

            if (reader != null)
            {
                try
                {
                    ILibraryData? data = reader.LoadLibrary(lib.Path);
                    if (data != null)
                    {
                        scannedViaReader = true;
                        for (ILibraryComponentData? comp = data.First(); comp != null; comp = data.Next())
                        {
                            string compName = comp.Name() ?? string.Empty;
                            string symName = comp.SymbolName() ?? string.Empty;
                            string symPath = comp.SymbolPath() ?? string.Empty;

                            bool nameHit = query.Length == 0 ||
                                compName.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0 ||
                                symName.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0;

                            if (!nameHit && !comp.IsLoaded())
                            {
                                try { comp.Load(); } catch { }
                            }

                            var paramList = new List<(string Name, string Value)>();
                            bool paramHit = false;
                            if (nameHit || comp.IsLoaded())
                            {
                                if (!comp.IsLoaded())
                                {
                                    try { comp.Load(); } catch { }
                                }

                                int pCount = comp.ParamCount();
                                for (int pi = 0; pi < pCount && pi < 64; pi++)
                                {
                                    ILibraryParameterData? pData = comp.GetParameter(pi);
                                    if (pData == null) continue;
                                    string pn = pData.Name() ?? string.Empty;
                                    string pv = pData.Value() ?? string.Empty;
                                    paramList.Add((pn, pv));
                                    if (!nameHit && query.Length > 0 &&
                                        (pn.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0 ||
                                         pv.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0))
                                    {
                                        paramHit = true;
                                    }
                                }
                            }

                            if (!nameHit && !paramHit) continue;
                            totalMatched++;
                            if (matches.Count >= limit) continue;

                            var models = new List<string>();
                            int mCount = comp.ModelCount();
                            for (int mi = 0; mi < mCount && mi < 16; mi++)
                            {
                                ILibraryModelData? mData = comp.GetModel(mi);
                                string mn = mData?.Name() ?? string.Empty;
                                if (mn.Length > 0) models.Add(mn);
                            }

                            matches.Add(new ComponentSearchEntry(
                                compName,
                                lib.Name,
                                lib.Path,
                                lib.Guid,
                                symName,
                                symPath,
                                isIntLib,
                                models,
                                paramList));
                        }
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("LibraryDataReader fallback for " + Path.GetFileName(lib.Path) + ": " + ex.Message);
                }
            }

            if (!scannedViaReader)
            {
                try
                {
                    int compCount = ilm.GetComponentCount(lib.Path);
                    for (int ci = 0; ci < compCount; ci++)
                    {
                        string compName = ilm.GetComponentName(lib.Path, ci) ?? string.Empty;
                        bool hit = query.Length == 0 || compName.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0;
                        var paramList = new List<(string Name, string Value)>();
                        int pCount = ilm.GetParameterCount(lib.Path, ci);
                        for (int pi = 0; pi < pCount && pi < 64; pi++)
                        {
                            string pn = ilm.GetParameterName(lib.Path, ci, pi) ?? string.Empty;
                            string pv = ilm.GetParameterValue(lib.Path, ci, pi) ?? string.Empty;
                            paramList.Add((pn, pv));
                            if (!hit && query.Length > 0 &&
                                (pn.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0 ||
                                 pv.IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0))
                            {
                                hit = true;
                            }
                        }

                        if (!hit) continue;
                        totalMatched++;
                        if (matches.Count >= limit) continue;

                        var models = new List<string>();
                        int mCount = ilm.GetModelCount(lib.Path, ci);
                        for (int mi = 0; mi < mCount && mi < 16; mi++)
                        {
                            string mn = ilm.GetModelName(lib.Path, ci, mi) ?? string.Empty;
                            if (mn.Length > 0) models.Add(mn);
                        }

                        matches.Add(new ComponentSearchEntry(
                            compName,
                            lib.Name,
                            lib.Path,
                            lib.Guid,
                            compName,
                            lib.Path,
                            isIntLib,
                            models,
                            paramList));
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("Could not enumerate components in " + Path.GetFileName(lib.Path) + ": " + ex.Message);
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.library_search_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("query", query);
        json.WriteNumber("total_matched", totalMatched);
        json.WriteNumber("returned", matches.Count);
        json.WriteBoolean("truncated", totalMatched > matches.Count);
        json.WriteStartArray("components");
        foreach (ComponentSearchEntry c in matches)
        {
            json.WriteStartObject();
            json.WriteString("name", c.Name);
            json.WriteString("library_name", c.LibraryName);
            json.WriteString("library_path", c.LibraryPath);
            json.WriteString("library_guid", c.LibraryGuid);
            json.WriteString("symbol_name", c.SymbolName);
            json.WriteString("symbol_path", c.SymbolPath);
            json.WriteBoolean("is_intlib", c.IsIntLib);
            WriteStringArray(json, "models", c.Models);
            json.WriteStartArray("parameters");
            foreach (var (pn, pv) in c.Parameters)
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
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // list_cloud_libraries (strictly non-modal, read-only)
    // -----------------------------------------------------------------------

    private static void ListCloudLibraries(IClient client, Utf8JsonWriter json)
    {
        SessionAccountInfo acct = AccountAndLicenseProbe.Read(client);
        var warnings = new List<string>();
        var vaults = new List<(string Guid, string Desc, string Host, string Url, bool Enabled, bool Connected, string TypeId)>();

        try
        {
            IEDMS_VaultManager? vm = EdpUtils.GetVaultManager();
            if (vm != null)
            {
                int count = vm.GetInstalledVaultCount();
                for (int i = 0; i < count; i++)
                {
                    IEDMS_Vault? v = vm.GetInstalledVault(i);
                    if (v == null) continue;
                    string guid = v.GetVaultGUID() ?? string.Empty;
                    string desc = v.GetDescription() ?? string.Empty;
                    string host = v.GetHostName() ?? string.Empty;
                    string url = v.GetServiceURL() ?? string.Empty;
                    bool enabled = false;
                    try { enabled = v.GetEnabled(); } catch { }
                    bool conn = false;
                    try { conn = v.GetConnectivityMonitor()?.GetIsConnected() ?? false; } catch { }
                    string typeId = v.GetVaultTypeID() ?? string.Empty;
                    vaults.Add((guid, desc, host, url, enabled, conn, typeId));
                }
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not enumerate installed vaults: " + ex.Message);
        }

        bool anyConnected = acct.WorkspaceConnected || vaults.Any(v => v.Connected);
        bool cachedOnly = !acct.A365SignedIn || !anyConnected;
        if (cachedOnly)
        {
            warnings.Add("Not connected to an Altium 365 / Enterprise Workspace (returning offline/cached state only; no login dialog triggered).");
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.cloud_libraries");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", anyConnected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteString("user", acct.A365User);
        json.WriteStartArray("vaults");
        foreach (var v in vaults)
        {
            json.WriteStartObject();
            json.WriteString("guid", v.Guid);
            json.WriteString("description", v.Desc);
            json.WriteString("host_name", v.Host);
            json.WriteString("service_url", v.Url);
            json.WriteBoolean("enabled", v.Enabled);
            json.WriteBoolean("connected", v.Connected);
            json.WriteString("vault_type_id", v.TypeId);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // search_cloud_components (strictly non-modal edmsWait ONLY)
    // -----------------------------------------------------------------------

    private static void SearchCloudComponents(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string query = (ObjectEdits.Text(input, "query") ?? string.Empty).Trim();
        if (query.Length == 0)
        {
            throw OperationException.BadInput("query is required for search_cloud_components.");
        }

        string? requestedVaultGuid = ObjectEdits.Text(input, "vault_guid")?.Trim();
        int pageIndex = input.TryGetProperty("page_index", out JsonElement pageEl) && pageEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(pageEl.GetInt32(), 0, 1000)
            : 0;
        int limit = input.TryGetProperty("limit", out JsonElement limEl) && limEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(limEl.GetInt32(), 1, 200)
            : 50;
        string? folderFilter = ObjectEdits.Text(input, "folder_guid")?.Trim();
        string objClassRaw = ObjectEdits.Text(input, "object_class") ?? "all";
        string objClassFilter = A365Helpers.CanonicalObjectClassFilter(objClassRaw);
        if (objClassFilter.Length == 0)
        {
            throw OperationException.BadInput("Unsupported object_class " + SchEdit.Quote(objClassRaw) + "; use all, item, item_revision, or folder.");
        }

        string? lifecycleFilter = ObjectEdits.Text(input, "lifecycle_state")?.Trim();
        int maxParams = input.TryGetProperty("max_parameters", out JsonElement mpEl) && mpEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(mpEl.GetInt32(), 1, 200)
            : 64;

        var paramFilters = new List<CloudParameterFilterSpec>();
        if (input.TryGetProperty("parameter_filters", out JsonElement pfEl) && pfEl.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement pf in pfEl.EnumerateArray())
            {
                if (pf.ValueKind != JsonValueKind.Object) continue;
                string pname = (ObjectEdits.Text(pf, "name") ?? string.Empty).Trim();
                if (pname.Length == 0) continue;
                paramFilters.Add(new CloudParameterFilterSpec(
                    pname,
                    ObjectEdits.Text(pf, "equals"),
                    ObjectEdits.Text(pf, "contains")));
            }
        }

        var warnings = new List<string>();
        (SessionAccountInfo acct, IEDMS_Vault? targetVault, bool connected, bool cachedOnly) =
            A365ReadOperations.ResolveVaultContext(client, requestedVaultGuid, warnings);

        var items = new List<(string Guid, string Hrid, string VaultGuid, string ObjClass, string Desc, string ItemGuid, string RevGuid, string RevId, string LcState, string FGuid, List<(string Name, string Value)> Params)>();
        int totalHits = 0;
        int rawPageCount = 0;

        if (!cachedOnly && targetVault != null)
        {
            try
            {
                Dictionary<string, string>? lcStateMap = !string.IsNullOrWhiteSpace(lifecycleFilter)
                    ? A365ReadOperations.BuildLifecycleStateNameMap(targetVault, warnings)
                    : null;

                IEDM_SearchOptions opts = EdpUtils.CreateEDMS_SearchOptions();
                opts.SetPageIndex(pageIndex);
                opts.SetPageSize(limit);
                TEDM_ObjectClass[] classes = objClassFilter switch
                {
                    "item" => new[] { TEDM_ObjectClass.eObjectClass_Item },
                    "item_revision" => new[] { TEDM_ObjectClass.eObjectClass_ItemRevision },
                    "folder" => new[] { TEDM_ObjectClass.eObjectClass_Folder },
                    _ => new[]
                    {
                        TEDM_ObjectClass.eObjectClass_Item,
                        TEDM_ObjectClass.eObjectClass_ItemRevision,
                        TEDM_ObjectClass.eObjectClass_Folder,
                    },
                };
                opts.SetObjectClassSet(new TEDM_ObjectClassSet(classes));

                // CRITICAL: edmsWait ONLY — never pass edmsShowDialog!
                TEDMS_VaultFlags flags = A365ReadOperations.WaitOnlyFlags();
                IEDM_AsyncSearchResult? asyncRes = targetVault.SearchVault(query, opts, flags, null, null);
                IEDM_SearchResult? res = asyncRes?.GetResult();
                if (res != null && res.GetSuccess())
                {
                    totalHits = res.GetTotalHits();
                    rawPageCount = Math.Min(limit, res.GetSearchItemCount());
                    string vGuid = targetVault.GetVaultGUID() ?? string.Empty;
                    for (int i = 0; i < rawPageCount; i++)
                    {
                        IEDM_SearchItem? item = res.GetSearchItem(i);
                        if (item == null) continue;
                        var allParams = new List<(string Name, string Value)>();
                        var serializedParams = new List<(string Name, string Value)>();
                        int pCount = item.GetParameterCount();
                        string desc = string.Empty;
                        string itemGuid = string.Empty;
                        string revGuid = string.Empty;
                        string revId = string.Empty;
                        string lcState = string.Empty;
                        string fGuid = string.Empty;

                        for (int pi = 0; pi < pCount; pi++)
                        {
                            string pn = item.GetParameterName(pi) ?? string.Empty;
                            string pv = item.GetParameterValue(pi) ?? string.Empty;
                            if (string.Equals(pn, "Description", StringComparison.OrdinalIgnoreCase) && desc.Length == 0) desc = pv;
                            else if (string.Equals(pn, "ItemGUID", StringComparison.OrdinalIgnoreCase) && itemGuid.Length == 0) itemGuid = pv;
                            else if (string.Equals(pn, "RevisionGUID", StringComparison.OrdinalIgnoreCase) && revGuid.Length == 0) revGuid = pv;
                            else if (string.Equals(pn, "RevisionId", StringComparison.OrdinalIgnoreCase) && revId.Length == 0) revId = pv;
                            else if (string.Equals(pn, "LifeCycleStateName", StringComparison.OrdinalIgnoreCase) && lcState.Length == 0) lcState = pv;
                            else if (string.Equals(pn, "FolderGUID", StringComparison.OrdinalIgnoreCase) && fGuid.Length == 0) fGuid = pv;

                            allParams.Add((pn, pv));
                            if (serializedParams.Count < maxParams)
                            {
                                serializedParams.Add((pn, pv));
                            }
                        }

                        string hitGuid = item.GetGUID() ?? string.Empty;
                        string objClass = item.GetObjectClass().ToString();
                        if (itemGuid.Length == 0 && item.GetObjectClass() == TEDM_ObjectClass.eObjectClass_Item) itemGuid = hitGuid;
                        if (revGuid.Length == 0 && item.GetObjectClass() == TEDM_ObjectClass.eObjectClass_ItemRevision) revGuid = hitGuid;

                        if (!string.IsNullOrWhiteSpace(folderFilter))
                        {
                            if (fGuid.Length == 0 || !A365Helpers.SameGuid(fGuid, folderFilter))
                            {
                                continue;
                            }
                        }

                        if (!string.IsNullOrWhiteSpace(lifecycleFilter))
                        {
                            string effectiveLc = lcState;
                            if (effectiveLc.Length == 0 && lcStateMap != null && revGuid.Length > 0)
                            {
                                try
                                {
                                    IULB_ItemRevision? revObj = targetVault.ItemRevisionByGUID(revGuid);
                                    if (revObj != null) effectiveLc = A365ReadOperations.ResolveLifecycleName(revObj.GetLifeCycleStateGUID(), lcStateMap);
                                }
                                catch { }
                            }

                            if (!string.Equals(effectiveLc, lifecycleFilter, StringComparison.OrdinalIgnoreCase))
                            {
                                continue;
                            }

                            lcState = effectiveLc;
                        }

                        if (!A365Helpers.MatchesParameterFilters(allParams, paramFilters))
                        {
                            continue;
                        }

                        items.Add((
                            hitGuid,
                            item.GetHRID() ?? string.Empty,
                            vGuid,
                            objClass,
                            desc,
                            itemGuid,
                            revGuid,
                            revId,
                            lcState,
                            fGuid,
                            serializedParams));
                    }
                }
                else if (res != null)
                {
                    warnings.Add("Cloud search returned non-success (" + (res.GetFaultCode() ?? string.Empty) + "): " + (res.GetMessage() ?? string.Empty));
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Cloud search failed non-modally: " + ex.Message);
            }
        }
        else
        {
            warnings.Add("Altium 365 / Managed Vault is not connected or user is signed out; returning cached_only=true without triggering sign-in dialogs.");
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.cloud_search_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("query", query);
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteNumber("page_index", pageIndex);
        json.WriteNumber("total_hits", totalHits);
        json.WriteNumber("returned", items.Count);
        json.WriteBoolean("truncated", totalHits > (pageIndex * limit) + rawPageCount);
        json.WriteStartArray("items");
        foreach (var item in items)
        {
            json.WriteStartObject();
            json.WriteString("guid", item.Guid);
            json.WriteString("hrid", item.Hrid);
            json.WriteString("vault_guid", item.VaultGuid);
            json.WriteString("object_class", item.ObjClass);
            json.WriteString("description", item.Desc);
            if (item.ItemGuid.Length > 0) json.WriteString("item_guid", item.ItemGuid);
            if (item.RevGuid.Length > 0) json.WriteString("revision_guid", item.RevGuid);
            if (item.RevId.Length > 0) json.WriteString("revision_id", item.RevId);
            if (item.LcState.Length > 0) json.WriteString("lifecycle_state", item.LcState);
            if (item.FGuid.Length > 0) json.WriteString("folder_guid", item.FGuid);
            json.WriteStartArray("parameters");
            foreach (var (pn, pv) in item.Params)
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
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // resolve_component_source & open_component_source
    // -----------------------------------------------------------------------

    private static void ResolveOrOpenComponentSource(IClient client, JsonElement input, Utf8JsonWriter json, bool openFiles)
    {
        string requestedDoc = ReadOperations.RequireAbsolutePath(input, "document_path");
        string componentKey = (ObjectEdits.Text(input, "component_id") ?? string.Empty).Trim();
        if (componentKey.Length == 0)
        {
            throw OperationException.BadInput("component_id (UniqueId or designator) is required.");
        }

        (string docPath, string docKind) = LiveDesign.FindDocument(client, requestedDoc) ?? throw OperationException.NotFound(
            "document_not_found", "No open project or open editor has the document " + requestedDoc + ".");

        bool isSheet = string.Equals(docKind, "SCH", StringComparison.OrdinalIgnoreCase);
        bool isBoard = string.Equals(docKind, "PCB", StringComparison.OrdinalIgnoreCase);
        if (!isSheet && !isBoard)
        {
            throw OperationException.BadInput("resolve_component_source / open_component_source supports schematic sheets (.SchDoc) and boards (.PcbDoc).");
        }

        string defaultTarget = openFiles ? (isBoard ? "footprint" : "symbol") : "both";
        string target = LibraryHelpers.NormalizeSourceTarget(ObjectEdits.Text(input, "target"), defaultTarget);
        if (target.Length == 0)
        {
            throw OperationException.BadInput("target must be symbol, footprint, or both.");
        }

        string? requestedFootprint = ObjectEdits.Text(input, "footprint_name")?.Trim();
        string? extractIntLibTo = openFiles ? ObjectEdits.Text(input, "extract_intlib_to")?.Trim() : null;
        if (!string.IsNullOrEmpty(extractIntLibTo) && !Path.IsPathRooted(extractIntLibTo))
        {
            throw OperationException.BadInput("extract_intlib_to must be an absolute directory path.");
        }

        var warnings = new List<string>();
        IIntegratedLibraryManager ilm = RequireIlm();

        // Bind owning project context so project-local libraries resolve cleanly.
        IProject? owningProject = FindOwningProject(docPath);
        if (owningProject != null)
        {
            try { ilm.MakeCurrentProject(owningProject); } catch { }
        }

        string resolvedId;
        string designator;
        string libRef;
        string sourceLib;
        string symbolLibPath = string.Empty;
        string symbolRef = string.Empty;
        string symbolKind = "not_found";
        string footprintName = string.Empty;
        string footprintLibPath = string.Empty;
        string footprintKind = "not_found";
        string vaultGuid = string.Empty;
        string itemGuid = string.Empty;
        string revisionGuid = string.Empty;
        string revisionHrid = string.Empty;
        string revisionState = string.Empty;
        string revisionStatus = string.Empty;

        if (isSheet)
        {
            ISch_Document sheet = LiveDesign.RequireSchematic(docPath, load: true);
            ISch_Component comp = FindSheetComponent(sheet, componentKey) ?? throw OperationException.NotFound(
                "component_not_found", "No component matching " + SchEdit.Quote(componentKey) + " was found on " + docPath + ".");

            resolvedId = comp.GetState_UniqueId() ?? componentKey;
            designator = comp.GetState_SchDesignator()?.GetState_Text() ?? string.Empty;
            libRef = comp.GetState_LibReference() ?? string.Empty;
            string designItemId = comp.GetState_DesignItemId() ?? string.Empty;
            if (designItemId.Length == 0) designItemId = libRef;
            sourceLib = A365Helpers.FirstNonEmpty(comp.GetState_SourceLibraryName(), comp.GetState_LibraryIdentifier());
            try { vaultGuid = A365Helpers.FirstNonEmpty(comp.GetState_VaultGUID(), comp.GetState_SymbolVaultGUID()); } catch { }
            if (vaultGuid.Length > 0 && !A365Helpers.IsNullOrZeroGuid(vaultGuid))
            {
                try { itemGuid = A365Helpers.FirstNonEmpty(comp.GetState_ItemGUID(), comp.GetState_SymbolItemGUID()); } catch { }
                try { revisionGuid = A365Helpers.FirstNonEmpty(comp.GetState_RevisionGUID(), comp.GetState_SymbolRevisionGUID()); } catch { }
                try { revisionHrid = (comp.GetState_RevisionHRID() ?? string.Empty).Trim(); } catch { }
                try { revisionState = (comp.GetState_RevisionState() ?? string.Empty).Trim(); } catch { }
                try { revisionStatus = A365Helpers.NormalizeRevisionStatus(comp.GetState_RevisionStatus()); } catch { }
            }
            else
            {
                vaultGuid = string.Empty;
            }
            TLibIdentifierKind idKind = comp.GetState_LibIdentifierKind();
            string libIdentifier = comp.GetState_LibraryIdentifier() ?? sourceLib;

            if (target is "symbol" or "both")
            {
                if (ilm.FindComponentSymbol(idKind, libIdentifier, designItemId, out string foundSymPath, out string foundSymRef) &&
                    !string.IsNullOrWhiteSpace(foundSymPath))
                {
                    symbolLibPath = foundSymPath.Trim();
                    symbolRef = !string.IsNullOrWhiteSpace(foundSymRef) ? foundSymRef.Trim() : libRef;
                }
                else
                {
                    string fallback = ilm.FindComponentLibraryPath(idKind, libIdentifier, designItemId) ?? string.Empty;
                    if (!string.IsNullOrWhiteSpace(fallback))
                    {
                        symbolLibPath = fallback.Trim();
                        symbolRef = libRef;
                    }
                    else if (owningProject != null)
                    {
                        string? projMatch = FindProjectLibraryByName(owningProject, sourceLib, ".SchLib");
                        if (projMatch != null)
                        {
                            symbolLibPath = projMatch;
                            symbolRef = libRef;
                        }
                    }
                }

                symbolKind = ClassifySourceKind(symbolLibPath, vaultGuid, expectFootprint: false);
            }

            if (target is "footprint" or "both")
            {
                (string fpModel, string fpHintLib) = FindSheetComponentFootprint(comp, requestedFootprint);
                footprintName = fpModel;
                if (footprintName.Length > 0)
                {
                    footprintLibPath = ResolveFootprintLibraryPath(ilm, owningProject, idKind, libIdentifier, designItemId, footprintName, fpHintLib);
                    footprintKind = ClassifySourceKind(footprintLibPath, vaultGuid, expectFootprint: true);
                }
            }
        }
        else
        {
            LiveBoard live = LiveBoard.Require(client, docPath);
            IPCB_Component comp = FindBoardComponent(live, componentKey) ?? throw OperationException.NotFound(
                "component_not_found", "No component matching " + SchEdit.Quote(componentKey) + " was found on " + docPath + ".");

            resolvedId = BoardObjects.IdOf(comp);
            designator = comp.GetState_Name()?.GetState_Text() ?? comp.GetState_SourceDesignator() ?? string.Empty;
            libRef = comp.GetState_SourceLibReference() ?? string.Empty;
            string designItemId = comp.GetState_SourceCompDesignItemID() ?? libRef;
            sourceLib = A365Helpers.FirstNonEmpty(comp.GetState_SourceComponentLibrary(), comp.GetState_SourceFootprintLibrary());
            try { vaultGuid = (comp.GetState_VaultGUID() ?? string.Empty).Trim(); } catch { }
            if (vaultGuid.Length > 0 && !A365Helpers.IsNullOrZeroGuid(vaultGuid))
            {
                try { itemGuid = (comp.GetState_ItemGUID() ?? string.Empty).Trim(); } catch { }
                try { revisionGuid = (comp.GetState_ItemRevisionGUID() ?? string.Empty).Trim(); } catch { }
            }
            else
            {
                vaultGuid = string.Empty;
            }
            string fpHintLib = comp.GetState_SourceFootprintLibrary() ?? string.Empty;
            footprintName = !string.IsNullOrEmpty(requestedFootprint) ? requestedFootprint : (comp.GetState_Pattern() ?? string.Empty);

            if (target is "symbol" or "both" && libRef.Length > 0)
            {
                if (ilm.FindComponentSymbol(TLibIdentifierKind.eLibIdentifierKind_Any, sourceLib, designItemId, out string foundSymPath, out string foundSymRef) &&
                    !string.IsNullOrWhiteSpace(foundSymPath))
                {
                    symbolLibPath = foundSymPath.Trim();
                    symbolRef = !string.IsNullOrWhiteSpace(foundSymRef) ? foundSymRef.Trim() : libRef;
                }
                else if (owningProject != null)
                {
                    string? projMatch = FindProjectLibraryByName(owningProject, sourceLib, ".SchLib");
                    if (projMatch != null)
                    {
                        symbolLibPath = projMatch;
                        symbolRef = libRef;
                    }
                }

                symbolKind = ClassifySourceKind(symbolLibPath, vaultGuid, expectFootprint: false);
            }

            if (target is "footprint" or "both" && footprintName.Length > 0)
            {
                footprintLibPath = ResolveFootprintLibraryPath(ilm, owningProject, TLibIdentifierKind.eLibIdentifierKind_Any, fpHintLib, designItemId, footprintName, fpHintLib);
                footprintKind = ClassifySourceKind(footprintLibPath, vaultGuid, expectFootprint: true);
            }
        }

        bool symbolEditable = LibraryHelpers.IsEditableSourceKind(symbolKind);
        bool footprintEditable = LibraryHelpers.IsEditableSourceKind(footprintKind);
        var openedPaths = new List<string>();
        var extractedPaths = new List<string>();

        if (openFiles)
        {
            if (target is "symbol" or "both")
            {
                OpenResolvedSource(
                    client,
                    ilm,
                    symbolLibPath,
                    symbolKind,
                    symbolRef,
                    isFootprint: false,
                    extractIntLibTo,
                    openedPaths,
                    extractedPaths,
                    warnings);
            }

            if (target is "footprint" or "both")
            {
                OpenResolvedSource(
                    client,
                    ilm,
                    footprintLibPath,
                    footprintKind,
                    footprintName,
                    isFootprint: true,
                    extractIntLibTo,
                    openedPaths,
                    extractedPaths,
                    warnings);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.component_source");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", docPath);
        json.WriteString("component_id", resolvedId);
        json.WriteString("designator", designator);
        json.WriteString("lib_reference", libRef);
        json.WriteString("source_library", sourceLib);
        json.WriteString("symbol_library_path", symbolLibPath);
        json.WriteString("symbol_reference", symbolRef);
        json.WriteString("symbol_source_kind", symbolKind);
        json.WriteBoolean("symbol_editable", symbolEditable);
        json.WriteString("footprint_name", footprintName);
        json.WriteString("footprint_library_path", footprintLibPath);
        json.WriteString("footprint_source_kind", footprintKind);
        json.WriteBoolean("footprint_editable", footprintEditable);
        if (vaultGuid.Length > 0) json.WriteString("vault_guid", vaultGuid);
        if (itemGuid.Length > 0) json.WriteString("item_guid", itemGuid);
        if (revisionGuid.Length > 0) json.WriteString("revision_guid", revisionGuid);
        if (revisionHrid.Length > 0) json.WriteString("revision_hrid", revisionHrid);
        if (revisionState.Length > 0) json.WriteString("revision_state", revisionState);
        if (revisionStatus.Length > 0) json.WriteString("revision_status", revisionStatus);
        WriteStringArray(json, "opened_paths", openedPaths);
        WriteStringArray(json, "extracted_paths", extractedPaths);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static void OpenResolvedSource(
        IClient client,
        IIntegratedLibraryManager ilm,
        string sourcePath,
        string sourceKind,
        string itemRef,
        bool isFootprint,
        string? extractIntLibTo,
        List<string> openedPaths,
        List<string> extractedPaths,
        List<string> warnings)
    {
        if (string.IsNullOrWhiteSpace(sourcePath))
        {
            warnings.Add("Could not locate a " + (isFootprint ? "footprint" : "symbol") + " source library for " + SchEdit.Quote(itemRef) + ".");
            return;
        }

        // CRITICAL: NEVER call client.OpenDocument("INTLIB", ...) — pops a blocking modal dialog!
        if (string.Equals(sourceKind, "intlib", StringComparison.OrdinalIgnoreCase) || SafeIsIntLib(sourcePath))
        {
            if (string.IsNullOrWhiteSpace(extractIntLibTo))
            {
                warnings.Add(
                    "Source " + Path.GetFileName(sourcePath) + " is a compiled .IntLib (opening .IntLib directly triggers a modal dialog). " +
                    "Pass extract_intlib_to with an absolute folder path to extract editable .SchLib/.PcbLib sources non-modally.");
                return;
            }

            Directory.CreateDirectory(extractIntLibTo);
            ilm.ExtractSourcesToPath(sourcePath, extractIntLibTo);
            string ext = isFootprint ? "*.PcbLib" : "*.SchLib";
            foreach (string extracted in Directory.EnumerateFiles(extractIntLibTo, ext, SearchOption.AllDirectories))
            {
                if (!extractedPaths.Contains(extracted, StringComparer.OrdinalIgnoreCase))
                {
                    extractedPaths.Add(extracted);
                }
            }

            string? firstExtracted = extractedPaths.FirstOrDefault(p => p.EndsWith(isFootprint ? ".PcbLib" : ".SchLib", StringComparison.OrdinalIgnoreCase));
            if (firstExtracted != null)
            {
                OpenEditableLibrary(client, firstExtracted, itemRef, isFootprint, openedPaths, warnings);
            }
            else
            {
                warnings.Add("Extracted .IntLib to " + extractIntLibTo + " but no matching " + ext + " file was produced.");
            }

            return;
        }

        if (string.Equals(sourceKind, "cloud", StringComparison.OrdinalIgnoreCase))
        {
            warnings.Add("Source for " + SchEdit.Quote(itemRef) + " is an Altium 365 managed cloud item. Call get_cloud_item to inspect it or download_cloud_item to export local .SchLib/.PcbLib files.");
            return;
        }

        if (!LibraryHelpers.IsEditableSourceKind(sourceKind))
        {
            warnings.Add("Source library " + sourcePath + " (" + sourceKind + ") is not a directly editable .SchLib/.PcbLib.");
            return;
        }

        if (!File.Exists(sourcePath))
        {
            warnings.Add("Resolved source library path does not exist on disk: " + sourcePath);
            return;
        }

        OpenEditableLibrary(client, sourcePath, itemRef, isFootprint, openedPaths, warnings);
    }

    private static void OpenEditableLibrary(
        IClient client,
        string libPath,
        string itemRef,
        bool isFootprint,
        List<string> openedPaths,
        List<string> warnings)
    {
        string serverKind = isFootprint ? "PCBLIB" : "SCHLIB";
        IServerDocument? doc = client.GetDocumentByPath(libPath) ?? client.OpenDocument(serverKind, libPath);
        if (doc == null)
        {
            warnings.Add("Altium could not open " + libPath + ".");
            return;
        }

        client.ShowDocument(doc);
        if (!openedPaths.Contains(libPath, StringComparer.OrdinalIgnoreCase))
        {
            openedPaths.Add(libPath);
        }

        if (string.IsNullOrWhiteSpace(itemRef))
        {
            return;
        }

        try
        {
            if (!isFootprint)
            {
                (ISch_Lib schLib, _) = LiveDesign.RequireSchLib(client, libPath, load: true);
                ISch_Component? targetSym = null;
                LiveDesign.IterateLibComponents(schLib, sym =>
                {
                    if (string.Equals(sym.GetState_LibReference(), itemRef, StringComparison.OrdinalIgnoreCase))
                    {
                        targetSym = sym;
                        return false;
                    }

                    return true;
                });
                if (targetSym != null)
                {
                    schLib.SetState_Current_SchComponent(targetSym);
                    schLib.GraphicallyInvalidate();
                }
            }
            else
            {
                (IPCB_Library pcbLib, LiveBoard backing) = LiveBoard.RequirePcbLib(client, libPath);
                pcbLib.SetBoardToComponentByName(itemRef);
                backing.Board.ViewManager_FullUpdate();
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Opened " + Path.GetFileName(libPath) + " but could not focus " + SchEdit.Quote(itemRef) + ": " + ex.Message);
        }
    }

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    private sealed record ComponentSearchEntry(
        string Name,
        string LibraryName,
        string LibraryPath,
        string LibraryGuid,
        string SymbolName,
        string SymbolPath,
        bool IsIntLib,
        List<string> Models,
        List<(string Name, string Value)> Parameters);

    private static IIntegratedLibraryManager RequireIlm() =>
        EdpUtils.LoadIntegratedLibraryManager() ??
        throw new OperationException(503, "library_manager_unavailable", "Altium did not expose IIntegratedLibraryManager.");

    private static ILibraryDataReader? TryGetLibraryDataReader()
    {
        try { return IntLibGlobals.LibraryDataReader; }
        catch { return null; }
    }

    private static void ApplyProjectContext(IIntegratedLibraryManager ilm, string? projectPath, List<string> warnings)
    {
        if (string.IsNullOrWhiteSpace(projectPath))
        {
            return;
        }

        try
        {
            IProject? project = LiveDesign.FindOpenProject(projectPath);
            if (project != null)
            {
                ilm.MakeCurrentProject(project);
            }
            else
            {
                warnings.Add("Project is not open in Altium (using global installed libraries): " + projectPath);
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not switch library context to project: " + ex.Message);
        }
    }

    private static Dictionary<string, (string Guid, bool Activated, string Name)> ReadMetadataIndex(List<string> warnings)
    {
        var map = new Dictionary<string, (string Guid, bool Activated, string Name)>(StringComparer.OrdinalIgnoreCase);
        ILibraryDataReader? reader = TryGetLibraryDataReader();
        if (reader == null)
        {
            return map;
        }

        try
        {
            int count = reader.Count();
            for (int i = 0; i < count; i++)
            {
                ILibraryMetadata? meta = reader.GetMetadata(i);
                if (meta == null) continue;
                string path = (meta.FilePath() ?? string.Empty).Trim();
                if (path.Length == 0) continue;
                map[path] = (meta.GUID() ?? string.Empty, meta.Activated(), meta.Name() ?? string.Empty);
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not read ILibraryDataReader metadata: " + ex.Message);
        }

        return map;
    }

    private static void WriteLibraryRecord(
        Utf8JsonWriter json,
        string path,
        string? rawType,
        string scope,
        Dictionary<string, (string Guid, bool Activated, string Name)> metaByPath)
    {
        metaByPath.TryGetValue(path, out var meta);
        bool isIntLib = SafeIsIntLib(path);
        string kind = isIntLib ? "intlib" : LibraryHelpers.CanonicalLibraryKind(path);
        if (kind == "unknown" && !string.IsNullOrEmpty(rawType))
        {
            kind = LibraryHelpers.CanonicalLibraryKind(rawType);
        }

        json.WriteStartObject();
        json.WriteString("path", path);
        json.WriteString("name", !string.IsNullOrEmpty(meta.Name) ? meta.Name : Path.GetFileNameWithoutExtension(path));
        json.WriteString("kind", kind);
        if (!string.IsNullOrEmpty(meta.Guid))
        {
            json.WriteString("guid", meta.Guid);
        }

        json.WriteBoolean("activated", meta.Name != null ? meta.Activated : true);
        json.WriteBoolean("is_intlib", isIntLib);
        json.WriteString("source_scope", scope);
        json.WriteEndObject();
    }

    private static bool SafeIsIntLib(string path)
    {
        if (string.IsNullOrWhiteSpace(path)) return false;
        if (path.EndsWith(".IntLib", StringComparison.OrdinalIgnoreCase)) return true;
        try { return IntLibGlobals.IsIntLibrary(path); } catch { return false; }
    }

    private static string ClassifySourceKind(string path, string vaultGuid, bool expectFootprint)
    {
        if (!string.IsNullOrWhiteSpace(path))
        {
            if (SafeIsIntLib(path)) return "intlib";
            ILibraryDataReader? reader = TryGetLibraryDataReader();
            try
            {
                if (reader != null && reader.IsVFSFile(path)) return "intlib";
            }
            catch { }

            string k = LibraryHelpers.CanonicalLibraryKind(path);
            if (k != "unknown") return k;
            return expectFootprint ? "pcblib" : "schlib";
        }

        if (!string.IsNullOrWhiteSpace(vaultGuid))
        {
            return "cloud";
        }

        return "not_found";
    }

    private static IProject? FindOwningProject(string docPath)
    {
        foreach (IProject project in LiveDesign.OpenProjects())
        {
            foreach (IDocument doc in LiveDesign.LogicalDocuments(project))
            {
                if (LiveDesign.SamePath(doc.DM_FullPath() ?? string.Empty, docPath))
                {
                    return project;
                }
            }
        }

        return null;
    }

    private static string? FindProjectLibraryByName(IProject project, string hintName, string requiredExtension)
    {
        string hintFile = Path.GetFileName(hintName ?? string.Empty);
        string? firstMatch = null;
        foreach (IDocument doc in LiveDesign.LogicalDocuments(project))
        {
            string full = doc.DM_FullPath() ?? string.Empty;
            if (!full.EndsWith(requiredExtension, StringComparison.OrdinalIgnoreCase)) continue;
            if (firstMatch == null) firstMatch = full;
            if (hintFile.Length > 0 &&
                (string.Equals(Path.GetFileName(full), hintFile, StringComparison.OrdinalIgnoreCase) ||
                 string.Equals(Path.GetFileNameWithoutExtension(full), Path.GetFileNameWithoutExtension(hintFile), StringComparison.OrdinalIgnoreCase)))
            {
                return full;
            }
        }

        return hintFile.Length == 0 ? firstMatch : null;
    }

    private static ISch_Component? FindSheetComponent(ISch_Document sheet, string key)
    {
        ISch_Component? found = null;
        LiveDesign.Iterate(sheet, TIterationDepth.eIterateAllLevels, item =>
        {
            if (item is ISch_Component comp)
            {
                string uid = comp.GetState_UniqueId() ?? string.Empty;
                string des = comp.GetState_SchDesignator()?.GetState_Text() ?? string.Empty;
                if (string.Equals(uid, key, StringComparison.Ordinal) ||
                    string.Equals(des, key, StringComparison.OrdinalIgnoreCase))
                {
                    found = comp;
                    return false;
                }
            }

            return true;
        });
        return found;
    }

    private static IPCB_Component? FindBoardComponent(LiveBoard live, string key)
    {
        IPCB_Component? found = null;
        live.Walk(componentObjects: false, (prim, _) =>
        {
            if (found != null) return;
            if (prim is IPCB_Component comp)
            {
                string id = BoardObjects.IdOf(comp);
                string des = comp.GetState_Name()?.GetState_Text() ?? comp.GetState_SourceDesignator() ?? string.Empty;
                if (string.Equals(id, key, StringComparison.Ordinal) ||
                    string.Equals(des, key, StringComparison.OrdinalIgnoreCase))
                {
                    found = comp;
                }
            }
        });
        return found;
    }

    private static (string ModelName, string HintLibrary) FindSheetComponentFootprint(ISch_Component comp, string? requestedFootprint)
    {
        string bestModel = string.Empty;
        string bestLib = string.Empty;
        ISch_Iterator? iter = comp.SchIterator_Create();
        if (iter != null)
        {
            try
            {
                var implSet = new Rt_Schematic.TObjectSet(Rt_Schematic.TObjectId.eImplementation);
                iter.AddFilter_ObjectSet(ref implSet);
                for (ISch_BasicContainer? obj = iter.FirstSchObject(); obj != null; obj = iter.NextSchObject())
                {
                    if (obj is ISch_Implementation impl && string.Equals(impl.GetState_ModelType(), "PCBLIB", StringComparison.OrdinalIgnoreCase))
                    {
                        string modelName = impl.GetState_ModelName() ?? string.Empty;
                        if (!string.IsNullOrEmpty(requestedFootprint) && !string.Equals(modelName, requestedFootprint, StringComparison.OrdinalIgnoreCase))
                        {
                            continue;
                        }

                        string hintLib = string.Empty;
                        int linkCount = impl.GetState_DatafileLinkCount();
                        for (int i = 0; i < linkCount; i++)
                        {
                            string loc = impl.GetState_SchDatafileLink(i)?.GetState_Location() ?? string.Empty;
                            if (loc.Length > 0)
                            {
                                hintLib = loc;
                                break;
                            }
                        }

                        if (impl.GetState_IsCurrent() || bestModel.Length == 0)
                        {
                            bestModel = modelName;
                            bestLib = hintLib;
                            if (impl.GetState_IsCurrent()) break;
                        }
                    }
                }
            }
            finally
            {
                comp.SchIterator_Destroy(ref iter);
            }
        }

        return (!string.IsNullOrEmpty(requestedFootprint) ? requestedFootprint : bestModel, bestLib);
    }

    private static string ResolveFootprintLibraryPath(
        IIntegratedLibraryManager ilm,
        IProject? owningProject,
        TLibIdentifierKind idKind,
        string libIdentifier,
        string designItemId,
        string footprintName,
        string hintLib)
    {
        if (!string.IsNullOrWhiteSpace(hintLib) && Path.IsPathRooted(hintLib) && File.Exists(hintLib))
        {
            return hintLib;
        }

        try
        {
            string found = ilm.FindModelLibraryPathEx(idKind, libIdentifier, designItemId, footprintName, "PCBLIB", false) ?? string.Empty;
            if (!string.IsNullOrWhiteSpace(found))
            {
                return found.Trim();
            }
        }
        catch { }

        try
        {
            string foundInLib = string.Empty;
            string found = ilm.FindDatafileInStandardLibs(footprintName, "PCBLIB", hintLib ?? string.Empty, true, ref foundInLib) ?? string.Empty;
            if (!string.IsNullOrWhiteSpace(found)) return found.Trim();
            if (!string.IsNullOrWhiteSpace(foundInLib)) return foundInLib.Trim();
        }
        catch { }

        if (owningProject != null)
        {
            string? projMatch = FindProjectLibraryByName(owningProject, hintLib ?? string.Empty, ".PcbLib");
            if (projMatch != null) return projMatch;
        }

        return string.Empty;
    }

    private static void WriteStringArray(Utf8JsonWriter json, string propertyName, IEnumerable<string> items)
    {
        json.WriteStartArray(propertyName);
        foreach (string item in items)
        {
            json.WriteStringValue(item);
        }

        json.WriteEndArray();
    }
}
