#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.A365;
using AgentMonkey.Core.Operations;
using RT_BOM2;
using RT_Catalog2;
using RT_ClientServerInterface;
using RT_Workspace;
using Rt_EDesignData;
using Rt_EDMS;
using EdpUtils = EDP.Utils;

namespace AgentMonkey.Altium;

/// <summary>
/// Altium 365 authoring, release inspection, workspace stackup template loading,
/// ActiveBOM authoring/health, and managed project administration:
/// <c>create_cloud_component</c>, <c>manage_a365_releases</c>,
/// <c>manage_activebom</c>, and <c>manage_managed_project</c>.
/// Strictly non-modal (<c>TEDMS_VaultFlag.edmsWait</c> only), never auto-saves documents,
/// and supports <c>dry_run: true</c> on every mutation.
/// </summary>
internal static class A365AuthoringAndReleasesOperations
{
    private const int MaxReleasesReturned = 200;
    private const int MaxReleaseFileCountRpc = 25;
    private const int MaxDiagnosticsReturned = 500;
    private const int MaxParameterValueLength = 4000;

    private static EnumerationOptions SafeEnumerationOptions() => new()
    {
        RecurseSubdirectories = true,
        AttributesToSkip = FileAttributes.ReparsePoint,
        IgnoreInaccessible = true,
    };

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["create_cloud_component"] = (input, json) => CreateCloudComponent(client, input, json);
        operations["manage_a365_releases"] = (input, json) => ManageA365Releases(client, input, json);
        operations["manage_activebom"] = (input, json) => ManageActiveBom(client, input, json);
        operations["manage_managed_project"] = (input, json) => ManageManagedProject(client, input, json);
    }

    // -----------------------------------------------------------------------
    // Cloud Stackup Template Helper (used by PcbLayerStackManageOperations)
    // -----------------------------------------------------------------------

    internal static (string FilePath, string? TempDir, string SourceLabel) ResolveCloudStackupTemplateFile(
        IClient client,
        string? requestedVaultGuid,
        string? itemRevisionGuid,
        string? templateHrid)
    {
        if (!string.IsNullOrWhiteSpace(requestedVaultGuid) && !A365Helpers.IsValidNonZeroGuid(requestedVaultGuid))
        {
            throw OperationException.BadInput("vault_guid must be a valid non-zero GUID.");
        }

        if (!string.IsNullOrWhiteSpace(itemRevisionGuid) && !A365Helpers.IsValidNonZeroGuid(itemRevisionGuid))
        {
            throw OperationException.BadInput("item_revision_guid must be a valid non-zero GUID.");
        }

        var warnings = new List<string>();
        (SessionAccountInfo acct, IEDMS_Vault? vault, bool connected, bool cachedOnly) =
            A365ReadOperations.ResolveVaultContext(client, requestedVaultGuid, warnings);
        if (!acct.A365SignedIn || cachedOnly || vault == null || !connected)
        {
            throw new OperationException(409, "a365_offline", "Altium 365 workspace is disconnected or signed out; cannot load cloud stackup template.");
        }

        (IULB_Item? item, IULB_ItemRevision? rev) =
            A365ReadOperations.ResolveItemAndRevision(vault, null, itemRevisionGuid, templateHrid, warnings);
        if (rev == null)
        {
            throw OperationException.NotFound("cloud_item_not_found", "No Altium 365 stackup template revision matched the supplied identifier.");
        }

        string revGuid = CleanGuidOrEmpty(() => rev.GetGUID());
        string revHrid = A365Helpers.FirstNonEmpty(SafeStr(() => rev.GetHRID()), SafeStr(() => item?.GetHRID()), revGuid);
        string sourceLabel = $"a365://{CleanGuidOrEmpty(() => vault.GetVaultGUID())}/{revHrid}";

        IEDMS_VaultFileCache? fileCache = null;
        try { fileCache = EdpUtils.GetEDMS_VaultFileCache(); } catch { }

        if (fileCache != null)
        {
            try
            {
                if (fileCache.IsRevisionDownloaded(vault, revGuid))
                {
                    foreach (TULB_ReleasedFileType ft in new[] { TULB_ReleasedFileType.eReleasedFileType_Released, TULB_ReleasedFileType.eReleasedFileType_Design })
                    {
                        IEDM_FileResult? perType = fileCache.GetItemRevisionCachedFilesPath(vault, rev, ft);
                        string p = (perType?.GetFilePath() ?? string.Empty).Trim();
                        if (perType != null && perType.GetSuccess() && p.Length > 0 &&
                            A365Helpers.IsSafeLocalFilePath(p) && !A365Helpers.HasReparsePointInPath(p))
                        {
                            string? match = FindStackupFile(p);
                            if (match != null) return (match, null, sourceLabel);
                        }
                    }
                }
            }
            catch { }
        }

        string tempDir = Path.Combine(Path.GetTempPath(), "agent-monkey-stackup-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tempDir);
        try
        {
            TULB_ReleasedFileTypeSet relTypes = A365ReadOperations.ToReleasedFileTypeSet(new[]
            {
                TULB_ReleasedFileType.eReleasedFileType_Released,
                TULB_ReleasedFileType.eReleasedFileType_Design,
            });
            IEDM_AsyncFileResult? dlRes = vault.DownloadDataFilesForItemRevision(
                revGuid,
                relTypes,
                tempDir,
                A365ReadOperations.WaitOnlyFlags(),
                null,
                null);
            IEDM_Result? dlOut = dlRes?.GetResult();
            if (dlRes == null || dlOut == null || !dlOut.GetSuccess())
            {
                string detail = A365Helpers.FirstNonEmpty(
                    A365Helpers.SanitizeServerError(SafeStr(() => dlOut?.GetMessage())),
                    A365Helpers.SanitizeServerError(SafeStr(() => dlOut?.GetFaultCode())),
                    "download returned failure");
                throw new OperationException(409, "cloud_template_download_failed", $"Failed to download cloud stackup template {revHrid}: {detail}");
            }

            string? match = FindStackupFile(tempDir);
            if (match == null)
            {
                throw OperationException.NotFound("stackup_template_file_not_found", $"Cloud revision {revHrid} contained no .stackup or valid stackup .xml layer stack file.");
            }

            return (match, tempDir, sourceLabel);
        }
        catch (OperationException)
        {
            TryDeleteTempDirectory(tempDir);
            throw;
        }
        catch (Exception ex)
        {
            TryDeleteTempDirectory(tempDir);
            throw new OperationException(409, "cloud_template_download_failed", "Failed to download cloud stackup template: " + A365Helpers.SanitizeServerError(ex.Message));
        }
    }

    private static string? FindStackupFile(string fileOrDir)
    {
        if (File.Exists(fileOrDir))
        {
            if (A365Helpers.HasReparsePointInPath(fileOrDir)) return null;
            string ext = Path.GetExtension(fileOrDir).ToLowerInvariant();
            if (ext == ".stackup" || (ext == ".xml" && LooksLikeAltiumStackupXml(fileOrDir))) return fileOrDir;
            return null;
        }

        if (Directory.Exists(fileOrDir))
        {
            string root = Path.GetFullPath(fileOrDir);
            EnumerationOptions opts = SafeEnumerationOptions();
            foreach (string f in Directory.EnumerateFiles(root, "*.stackup", opts).OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
            {
                if (A365Helpers.IsPathUnderDirectory(f, root) && !A365Helpers.HasReparsePointInPath(f)) return f;
            }

            foreach (string f in Directory.EnumerateFiles(root, "*.xml", opts).OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
            {
                if (A365Helpers.IsPathUnderDirectory(f, root) && !A365Helpers.HasReparsePointInPath(f) && LooksLikeAltiumStackupXml(f)) return f;
            }
        }

        return null;
    }

    private static bool LooksLikeAltiumStackupXml(string path)
    {
        try
        {
            using var reader = new StreamReader(path);
            char[] buf = new char[2048];
            int n = reader.Read(buf, 0, buf.Length);
            if (n <= 0) return false;
            string sample = new string(buf, 0, n);
            return sample.Contains("LayerStack", StringComparison.OrdinalIgnoreCase) ||
                sample.Contains("Stackup", StringComparison.OrdinalIgnoreCase) ||
                sample.Contains("STACKUPVERSION=", StringComparison.OrdinalIgnoreCase);
        }
        catch
        {
            return false;
        }
    }

    internal static void TryDeleteTempDirectory(string dir)
    {
        try
        {
            if (!Directory.Exists(dir)) return;
            string root = Path.GetFullPath(dir);
            if (A365Helpers.HasReparsePointInPath(root)) return;
            EnumerationOptions opts = SafeEnumerationOptions();
            foreach (string f in Directory.EnumerateFiles(root, "*", opts))
            {
                if (A365Helpers.IsPathUnderDirectory(f, root) && !A365Helpers.HasReparsePointInPath(f))
                {
                    try { File.SetAttributes(f, FileAttributes.Normal); } catch { }
                }
            }

            foreach (string d in Directory.EnumerateDirectories(root, "*", opts))
            {
                if (A365Helpers.IsPathUnderDirectory(d, root) && !A365Helpers.HasReparsePointInPath(d))
                {
                    try { File.SetAttributes(d, FileAttributes.Normal); } catch { }
                }
            }

            Directory.Delete(root, recursive: true);
        }
        catch { }
    }

    // -----------------------------------------------------------------------
    // create_cloud_component
    // -----------------------------------------------------------------------

    private static void CreateCloudComponent(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        if (action is not ("release_library_silent" or "create_component" or "upsert_part_choices"))
        {
            throw OperationException.BadInput("Unsupported create_cloud_component action " + SchEdit.Quote(action) + ".");
        }

        string? requestedVaultGuid = ObjectEdits.Text(input, "vault_guid")?.Trim();
        string? docPathRaw = ObjectEdits.Text(input, "document_path")?.Trim();
        string? targetFolderGuid = ObjectEdits.Text(input, "target_folder_guid")?.Trim();
        string? docKindRaw = ObjectEdits.Text(input, "document_kind")?.Trim();
        string? itemNamingScheme = ObjectEdits.Text(input, "item_naming_scheme")?.Trim();
        string? lcDefGuid = ObjectEdits.Text(input, "lifecycle_definition_guid")?.Trim();
        string? revSchemeGuid = ObjectEdits.Text(input, "revision_naming_scheme_guid")?.Trim();
        string? contentTypeGuid = ObjectEdits.Text(input, "content_type_guid")?.Trim();
        string? itemGuidIn = ObjectEdits.Text(input, "item_guid")?.Trim();
        string? hridIn = ObjectEdits.Text(input, "hrid")?.Trim();
        string? description = ObjectEdits.Text(input, "description");
        string? comment = ObjectEdits.Text(input, "comment");
        List<string> linkedRevGuids = ReadStrictStringList(input, "linked_revision_guids", 128);
        List<(string Name, string Value)> parameters = ReadStrictNameValueList(input, "parameters");
        List<PartChoiceInputRecord> partChoices = ReadPartChoices(input);
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        // Unconditional validation BEFORE connectivity check
        ValidateOptionalGuid("vault_guid", requestedVaultGuid);
        ValidateOptionalGuid("target_folder_guid", targetFolderGuid);
        ValidateOptionalGuid("lifecycle_definition_guid", lcDefGuid);
        ValidateOptionalGuid("revision_naming_scheme_guid", revSchemeGuid);
        ValidateOptionalGuid("content_type_guid", contentTypeGuid);
        ValidateOptionalGuid("item_guid", itemGuidIn);
        ValidateSingleLine("hrid", hridIn);
        ValidateSingleLine("item_naming_scheme", itemNamingScheme);
        ValidateSingleLine("document_kind", docKindRaw);
        ValidateMultiLine("description", description);
        ValidateMultiLine("comment", comment);
        foreach (string lg in linkedRevGuids)
        {
            if (!A365Helpers.IsValidNonZeroGuid(lg))
            {
                throw OperationException.BadInput("linked_revision_guids entry must be a valid non-zero GUID: " + SchEdit.Quote(lg));
            }
        }

        string? normalizedDocPath = null;
        string docKind = string.Empty;

        if (action == "release_library_silent")
        {
            if (string.IsNullOrWhiteSpace(docPathRaw) || !A365Helpers.IsSafeLocalFilePath(docPathRaw))
            {
                throw OperationException.BadInput("document_path (safe local drive path to .SchLib, .PcbLib, or .CmpLib) is required for action=release_library_silent.");
            }

            normalizedDocPath = ReadOperations.LongPath(Path.GetFullPath(docPathRaw!));
            if (A365Helpers.HasReparsePointInPath(normalizedDocPath))
            {
                throw OperationException.BadInput("document_path or a parent directory is a symlink or junction.");
            }

            if (!File.Exists(normalizedDocPath))
            {
                throw OperationException.NotFound("document_not_found", "Library file does not exist on disk: " + normalizedDocPath);
            }

            docKind = A365Helpers.InferLibraryDocumentKind(docKindRaw, normalizedDocPath);
            if (docKind.Length == 0)
            {
                throw OperationException.BadInput("document_path must be a .SchLib, .PcbLib, or .CmpLib file (and document_kind, if provided, must match the file extension).");
            }

            if (string.IsNullOrWhiteSpace(targetFolderGuid))
            {
                throw OperationException.BadInput("target_folder_guid is required for action=release_library_silent.");
            }
        }
        else if (action == "create_component")
        {
            if (string.IsNullOrWhiteSpace(targetFolderGuid))
            {
                throw OperationException.BadInput("target_folder_guid is required for action=create_component.");
            }

            if (string.IsNullOrWhiteSpace(hridIn) && string.IsNullOrWhiteSpace(itemNamingScheme))
            {
                throw OperationException.BadInput("Supply either hrid or item_naming_scheme (e.g. \"CMP-{00000}\") for action=create_component.");
            }

            if (partChoices.Any(pc => pc.Action == "remove"))
            {
                throw OperationException.BadInput("part_choices[].action=\"remove\" is not valid when creating a new component.");
            }
        }
        else if (action == "upsert_part_choices")
        {
            if (string.IsNullOrWhiteSpace(itemGuidIn) && string.IsNullOrWhiteSpace(hridIn))
            {
                throw OperationException.BadInput("Supply item_guid or hrid for action=upsert_part_choices.");
            }

            if (partChoices.Count == 0)
            {
                throw OperationException.BadInput("Supply at least one part_choices entry for action=upsert_part_choices.");
            }
        }

        var notes = new List<string>();
        var warnings = new List<string>();
        (SessionAccountInfo acct, IEDMS_Vault? vault, bool connected, bool cachedOnly) =
            A365ReadOperations.ResolveVaultContext(client, requestedVaultGuid, warnings);

        if (!string.IsNullOrWhiteSpace(requestedVaultGuid) && vault == null && acct.A365SignedIn)
        {
            throw OperationException.NotFound("cloud_vault_not_found", "Requested vault_guid " + requestedVaultGuid + " was not found in installed vaults.");
        }

        if ((cachedOnly || vault == null) && !dryRun)
        {
            throw new OperationException(409, "a365_offline", "Cannot execute create_cloud_component(" + action + "): Altium 365 workspace is disconnected or signed out.");
        }

        string vaultGuid = A365Helpers.FirstNonEmpty(CleanGuidOrEmpty(() => vault?.GetVaultGUID()), requestedVaultGuid);
        string resolvedItemGuid = itemGuidIn ?? string.Empty;
        string resolvedRevGuid = string.Empty;
        string resolvedHrid = hridIn ?? string.Empty;
        var releasedItems = new List<(string ItemGuid, string RevGuid, string Hrid, string Desc)>();
        int choicesUpserted = 0;
        bool mutated = false;

        if (cachedOnly || vault == null)
        {
            warnings.Add("Altium 365 workspace is disconnected or signed out; validated inputs locally only (live call will fail with a365_offline).");
            notes.Add("Dry-run validated create_cloud_component(" + action + ") locally while offline.");
        }
        else
        {
            switch (action)
            {
                case "release_library_silent":
                {
                    IULB_Folder? folder = null;
                    try { folder = vault.FolderByGUID(targetFolderGuid!); } catch { }
                    if (folder == null)
                    {
                        throw OperationException.NotFound("cloud_folder_not_found", "Target folder_guid " + targetFolderGuid + " was not found in vault " + vaultGuid + ".");
                    }

                    bool canCreate = false;
                    try { canCreate = folder.GetCanCreate(); } catch { canCreate = false; }
                    if (!canCreate)
                    {
                        throw new OperationException(403, "a365_permission_denied", "Current user does not have create permission in target folder " + targetFolderGuid + ".");
                    }

                    string effNaming = A365Helpers.FirstNonEmpty(itemNamingScheme, SafeStr(() => folder.GetNamingScheme()), "CMP-{00000}");
                    string effLcDef = A365Helpers.FirstNonEmpty(lcDefGuid, ResolveDefaultLifecycleDefinitionGuid(vault, warnings));
                    string effRevScheme = A365Helpers.FirstNonEmpty(revSchemeGuid, ResolveDefaultRevNamingSchemeGuid(vault, warnings));
                    if (effLcDef.Length == 0 || effRevScheme.Length == 0)
                    {
                        throw new OperationException(409, "workspace_defaults_unavailable", "Could not resolve default lifecycle_definition_guid or revision_naming_scheme_guid; pass them explicitly.");
                    }

                    IEDesignData_ReleaseManager? relMgr = null;
                    try { relMgr = DXP.GlobalVars.EDesignData?.GetState_ReleaseManager(); } catch { }
                    if (relMgr == null)
                    {
                        throw new OperationException(409, "release_manager_unavailable", "Altium EDesignData ReleaseManager is unavailable.");
                    }

                    if (dryRun)
                    {
                        notes.Add($"Dry-run: would silently release {docKind} '{normalizedDocPath}' into folder '{SafeStr(() => folder.GetHRID())}' ({targetFolderGuid}) with naming '{effNaming}'.");
                    }
                    else
                    {
                        rt_basic.IInterfaceList? rawResults = null;
                        bool ok = false;
                        try
                        {
                            ok = PanelFocusGuard.Preserve(() => relMgr.ReleaseLibrarySilent(
                                vault,
                                normalizedDocPath!,
                                targetFolderGuid!,
                                docKind,
                                effNaming,
                                effLcDef,
                                effRevScheme,
                                out rawResults));
                        }
                        catch (Exception ex)
                        {
                            throw new OperationException(409, "cloud_release_failed", "ReleaseLibrarySilent failed: " + A365Helpers.SanitizeServerError(ex.Message));
                        }

                        if (!ok)
                        {
                            throw new OperationException(409, "cloud_release_failed", "ReleaseLibrarySilent returned false for " + normalizedDocPath + ".");
                        }

                        mutated = true;
                        foreach (IULB_ItemRevision revObj in AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevision>(rawResults).Take(200))
                        {
                            try
                            {
                                string ig = CleanGuidOrEmpty(() => revObj.GetItemGUID());
                                string rg = CleanGuidOrEmpty(() => revObj.GetGUID());
                                string hr = A365Helpers.FirstNonEmpty(SafeStr(() => revObj.GetHRID()), SafeStr(() => revObj.GetItemHRID()));
                                string ds = SafeStr(() => revObj.GetDescription());
                                releasedItems.Add((ig, rg, hr, ds));
                            }
                            catch { }
                        }

                        if (releasedItems.Count > 0)
                        {
                            resolvedItemGuid = releasedItems[0].ItemGuid;
                            resolvedRevGuid = releasedItems[0].RevGuid;
                            resolvedHrid = releasedItems[0].Hrid;
                        }

                        notes.Add($"Silently released {docKind} '{Path.GetFileName(normalizedDocPath)}' into A365 folder {targetFolderGuid} ({releasedItems.Count} item revision(s)).");
                    }

                    break;
                }

                case "create_component":
                {
                    IULB_Folder? folder = null;
                    try { folder = vault.FolderByGUID(targetFolderGuid!); } catch { }
                    if (folder == null)
                    {
                        throw OperationException.NotFound("cloud_folder_not_found", "Target folder_guid " + targetFolderGuid + " was not found in vault " + vaultGuid + ".");
                    }

                    bool canCreate = false;
                    try { canCreate = folder.GetCanCreate(); } catch { canCreate = false; }
                    if (!canCreate)
                    {
                        throw new OperationException(403, "a365_permission_denied", "Current user does not have create permission in target folder " + targetFolderGuid + ".");
                    }

                    string effLcDef = A365Helpers.FirstNonEmpty(lcDefGuid, ResolveDefaultLifecycleDefinitionGuid(vault, warnings));
                    string effRevScheme = A365Helpers.FirstNonEmpty(revSchemeGuid, ResolveDefaultRevNamingSchemeGuid(vault, warnings));
                    string effContentType = A365Helpers.FirstNonEmpty(contentTypeGuid, ResolveDefaultComponentContentTypeGuid(vault, warnings));
                    if (effLcDef.Length == 0 || effRevScheme.Length == 0 || effContentType.Length == 0)
                    {
                        throw new OperationException(409, "workspace_defaults_unavailable", "Could not resolve default content_type_guid, lifecycle_definition_guid, or revision_naming_scheme_guid; pass them explicitly.");
                    }

                    var childContentTypes = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                    foreach (string childRevGuid in linkedRevGuids)
                    {
                        IULB_ItemRevision? childRev = null;
                        try { childRev = vault.ItemRevisionByGUID(childRevGuid); } catch { }
                        if (childRev == null)
                        {
                            throw OperationException.NotFound("linked_revision_not_found", "linked_revision_guids entry was not found in vault: " + childRevGuid);
                        }

                        string childCt = CleanGuidOrEmpty(() => childRev.GetContentTypeGUID());
                        if (childCt.Length > 0) childContentTypes[childRevGuid] = childCt;
                    }

                    if (partChoices.Count > 0)
                    {
                        RequireCanChangePartChoices(vaultGuid);
                    }

                    if (dryRun)
                    {
                        notes.Add($"Dry-run: would create & release cloud component in folder '{SafeStr(() => folder.GetHRID())}' ({targetFolderGuid}) with HRID/scheme '{A365Helpers.FirstNonEmpty(hridIn, itemNamingScheme)}', {linkedRevGuids.Count} linked model(s), {parameters.Count} parameter(s), and {partChoices.Count} part choice(s).");
                        break;
                    }

                    string finalHrid = (hridIn ?? string.Empty).Trim();
                    if (finalHrid.Length == 0)
                    {
                        if (!string.IsNullOrWhiteSpace(itemNamingScheme))
                        {
                            try
                            {
                                IULB_HRIDsResult? hridRes = vault.GenerateAndReserveItemHRIDs(
                                    effContentType,
                                    targetFolderGuid!,
                                    itemNamingScheme!,
                                    1,
                                    1,
                                    A365ReadOperations.WaitOnlyFlags(),
                                    null,
                                    null);
                                CheckVaultWriteOrThrow(hridRes, hridRes?.GetOutput(), "GenerateAndReserveItemHRIDs");
                                RT_CommonInterfaces.IStrings? hrids = hridRes?.GetHRIDs();
                                if (hrids != null && hrids.GetCount() > 0)
                                {
                                    finalHrid = (hrids.GetItem(0) ?? string.Empty).Trim();
                                }
                            }
                            catch (OperationException) { throw; }
                            catch (Exception ex)
                            {
                                warnings.Add("GenerateAndReserveItemHRIDs failed (" + A365Helpers.SanitizeServerError(ex.Message) + "); falling back to GetCandidateItemName.");
                            }
                        }

                        if (finalHrid.Length == 0)
                        {
                            try
                            {
                                var edd = DXP.GlobalVars.EDesignData;
                                IULB_ContentType? ctObj = vault.ContentTypeByGUID(effContentType);
                                if (edd != null && ctObj != null)
                                {
                                    finalHrid = (edd.GetCandidateItemName(vault, folder, ctObj, 1) ?? string.Empty).Trim();
                                }
                            }
                            catch { }
                        }

                        if (finalHrid.Length == 0)
                        {
                            throw new OperationException(409, "hrid_generation_failed", "Could not auto-generate an item HRID; supply an explicit hrid.");
                        }
                    }

                    bool itemAdded = false;
                    try
                    {
                        IULB_Item newItem = vault.CreateItem();
                        newItem.SetHRID(finalHrid);
                        newItem.SetFolderGUID(targetFolderGuid!);
                        if (description != null) newItem.SetDescription(description);
                        newItem.SetContentTypeGUID(effContentType);
                        newItem.SetLifeCycleDefinitionGUID(effLcDef);
                        newItem.SetRevisionNamingSchemeGUID(effRevScheme);

                        IULB_ItemRevision newRev = vault.CreateItemRevision();
                        if (description != null) newRev.SetDescription(description);
                        if (comment != null) newRev.SetComment(comment);
                        foreach ((string pk, string pv) in parameters) newRev.SetParameter(pk, pv);

                        IULB_ItemsResult? addItemRes = vault.AddItems(
                            RequireInterfaceList(new object[] { newItem }),
                            RequireInterfaceList(new object[] { newRev }),
                            A365ReadOperations.WaitOnlyFlags(),
                            null,
                            null);
                        CheckVaultWriteOrThrow(addItemRes, addItemRes?.GetOutput(), "AddItems");
                        itemAdded = true;

                        IULB_Item? createdItem = AltiumSdkCompat.ReadInterfaceList<IULB_Item>(addItemRes?.GetItems()).FirstOrDefault() ?? newItem;
                        resolvedItemGuid = CleanGuidOrEmpty(() => createdItem.GetGUID());
                        resolvedHrid = A365Helpers.FirstNonEmpty(SafeStr(() => createdItem.GetHRID()), finalHrid);

                        IULB_ItemRevision? rawCreatedRev = AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevision>(createdItem.GetRevisions()).LastOrDefault()
                            ?? (!string.IsNullOrWhiteSpace(resolvedItemGuid) ? vault.GetLastItemRevision(resolvedItemGuid) : null);
                        resolvedRevGuid = CleanGuidOrEmpty(() => rawCreatedRev?.GetGUID());
                        if (rawCreatedRev == null || resolvedRevGuid.Length == 0)
                        {
                            string cleanupNote = TryCleanupOrphanItem(vault, resolvedItemGuid);
                            throw new OperationException(409, "cloud_component_create_failed", $"AddItems succeeded for {resolvedHrid} ({resolvedItemGuid}) but returned no saved revision GUID. {cleanupNote}");
                        }

                        IULB_ItemRevision revToRelease = (rawCreatedRev.Replicate() as IULB_ItemRevision) ?? rawCreatedRev;

                        Dictionary<string, string> linkTypeByChildCt = linkedRevGuids.Count > 0
                            ? BuildLinkTypeMap(vault, effContentType)
                            : new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

                        var linkObjs = new List<object>();
                        foreach (string childRevGuid in linkedRevGuids)
                        {
                            IULB_ItemRevisionLink link = vault.CreateItemRevisionLink();
                            link.SetParentVaultGUID(vaultGuid);
                            link.SetParentItemRevisionGUID(resolvedRevGuid);
                            link.SetChildVaultGUID(vaultGuid);
                            link.SetChildItemRevisionGUID(childRevGuid);
                            if (childContentTypes.TryGetValue(childRevGuid, out string? cct) &&
                                linkTypeByChildCt.TryGetValue(cct, out string? ltGuid) &&
                                ltGuid.Length > 0)
                            {
                                link.SetLinkTypeGUID(ltGuid);
                            }

                            linkObjs.Add(link);
                        }

                        IULB_ItemRevisionsResult? relRes = vault.ReleaseItemRevision(
                            revToRelease,
                            linkObjs.Count > 0 ? RequireInterfaceList(linkObjs) : null,
                            null,
                            A365ReadOperations.WaitOnlyFlags(),
                            null,
                            null);
                        CheckVaultWriteOrThrow(relRes, relRes?.GetOutput(), "ReleaseItemRevision");
                        mutated = true;

                        releasedItems.Add((resolvedItemGuid, resolvedRevGuid, resolvedHrid, description ?? string.Empty));
                        notes.Add($"Created and released cloud component {resolvedHrid} ({resolvedItemGuid} / rev {resolvedRevGuid}).");

                        if (partChoices.Count > 0 && resolvedItemGuid.Length > 0)
                        {
                            try
                            {
                                choicesUpserted = ExecuteUpsertPartChoices(vaultGuid, resolvedItemGuid, partChoices, warnings);
                                notes.Add($"Upserted {choicesUpserted} part choice(s) on {resolvedHrid}.");
                            }
                            catch (Exception pcEx)
                            {
                                warnings.Add($"Component {resolvedHrid} ({resolvedItemGuid}) was created and released, but part-choice upsert failed: {A365Helpers.SanitizeServerError(pcEx.Message)}");
                            }
                        }
                    }
                    catch (OperationException opEx)
                    {
                        if (itemAdded && !mutated && resolvedItemGuid.Length > 0)
                        {
                            string cleanupNote = TryCleanupOrphanItem(vault, resolvedItemGuid);
                            throw new OperationException(opEx.Status, opEx.Code, $"{opEx.Message} (created item {resolvedHrid} / {resolvedItemGuid}; {cleanupNote})");
                        }

                        throw;
                    }
                    catch (Exception ex)
                    {
                        string extra = (itemAdded && !mutated && resolvedItemGuid.Length > 0)
                            ? $" (created item {resolvedHrid} / {resolvedItemGuid}; {TryCleanupOrphanItem(vault, resolvedItemGuid)})"
                            : string.Empty;
                        throw new OperationException(409, "cloud_component_create_failed", "Cloud component creation failed: " + A365Helpers.SanitizeServerError(ex.Message) + extra);
                    }

                    break;
                }

                case "upsert_part_choices":
                {
                    IULB_Item? item = null;
                    IULB_ItemRevision? rev = null;
                    if (!string.IsNullOrWhiteSpace(itemGuidIn))
                    {
                        (item, rev) = A365ReadOperations.ResolveItemAndRevision(vault, itemGuidIn, null, null, warnings);
                        if (item == null && rev == null)
                        {
                            throw OperationException.NotFound("cloud_item_not_found", "No Altium 365 cloud component matched item_guid " + itemGuidIn + " in vault " + vaultGuid + ".");
                        }

                        if (!string.IsNullOrWhiteSpace(hridIn))
                        {
                            string matchedHrid = A365Helpers.FirstNonEmpty(SafeStr(() => item?.GetHRID()), SafeStr(() => rev?.GetHRID()));
                            if (matchedHrid.Length > 0 && !string.Equals(matchedHrid, hridIn, StringComparison.OrdinalIgnoreCase))
                            {
                                throw OperationException.BadInput($"Requested item_guid {itemGuidIn} has HRID {SchEdit.Quote(matchedHrid)}, which conflicts with requested hrid {SchEdit.Quote(hridIn)}.");
                            }
                        }
                    }
                    else
                    {
                        (item, rev) = A365ReadOperations.ResolveItemAndRevision(vault, null, null, hridIn, warnings);
                    }

                    if (item == null && rev == null)
                    {
                        throw OperationException.NotFound("cloud_item_not_found", "No Altium 365 cloud component matched item_guid/hrid in vault " + vaultGuid + ".");
                    }

                    resolvedItemGuid = A365Helpers.FirstNonEmpty(CleanGuidOrEmpty(() => item?.GetGUID()), CleanGuidOrEmpty(() => rev?.GetItemGUID()), resolvedItemGuid);
                    resolvedRevGuid = CleanGuidOrEmpty(() => rev?.GetGUID());
                    resolvedHrid = A365Helpers.FirstNonEmpty(SafeStr(() => item?.GetHRID()), SafeStr(() => rev?.GetHRID()), resolvedHrid);

                    if (resolvedItemGuid.Length == 0)
                    {
                        throw OperationException.BadInput("Could not resolve parent item_guid for upsert_part_choices.");
                    }

                    if (item != null)
                    {
                        bool canUpdate = false;
                        try { canUpdate = item.GetCanUpdate(); } catch { canUpdate = false; }
                        if (!canUpdate)
                        {
                            throw new OperationException(403, "a365_permission_denied", "Current user does not have update permission on cloud component " + resolvedHrid + " (" + resolvedItemGuid + ").");
                        }
                    }

                    RequireCanChangePartChoices(vaultGuid);

                    if (dryRun)
                    {
                        notes.Add($"Dry-run: would upsert {partChoices.Count} part choice(s) on cloud component {resolvedHrid} ({resolvedItemGuid}).");
                    }
                    else
                    {
                        choicesUpserted = ExecuteUpsertPartChoices(vaultGuid, resolvedItemGuid, partChoices, warnings);
                        mutated = choicesUpserted > 0;
                        notes.Add($"Upserted {choicesUpserted} part choice(s) on cloud component {resolvedHrid} ({resolvedItemGuid}).");
                    }

                    break;
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.cloud_component_author");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("mutated", mutated);
        json.WriteString("vault_guid", vaultGuid);
        json.WriteString("target_folder_guid", targetFolderGuid ?? string.Empty);
        json.WriteString("item_guid", resolvedItemGuid);
        json.WriteString("revision_guid", resolvedRevGuid);
        json.WriteString("hrid", resolvedHrid);

        json.WriteStartArray("released_items");
        foreach (var ri in releasedItems)
        {
            json.WriteStartObject();
            json.WriteString("item_guid", ri.ItemGuid);
            json.WriteString("revision_guid", ri.RevGuid);
            json.WriteString("hrid", ri.Hrid);
            json.WriteString("description", ri.Desc);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteNumber("part_choices_upserted", choicesUpserted);
        WriteStringArray(json, "notes", notes);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static void RequireCanChangePartChoices(string vaultGuid)
    {
        IPartCatalog2? catalog = null;
        try { catalog = EdpUtils.GetPartCatalog(vaultGuid); } catch { }
        if (catalog == null)
        {
            throw new OperationException(409, "part_choices_unavailable", "Altium PartCatalog2 is unavailable for vault " + vaultGuid + ".");
        }

        if (catalog is IPartCatalog2Ext2 ext2)
        {
            ICanChangePartChoicesResult? permRes = null;
            try { permRes = ext2.CanChangePartChoices(); } catch (Exception ex) { throw new OperationException(403, "a365_permission_denied", "Could not verify part-choice permissions: " + A365Helpers.SanitizeServerError(ex.Message)); }
            if (permRes == null || !permRes.GetIsSuccess() || !permRes.GetCanChangePartChoices())
            {
                string msg = A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(permRes?.GetErrorMessage()), "Current user does not have permission to modify part choices.");
                throw new OperationException(403, "a365_permission_denied", msg);
            }
        }
    }

    private static string TryCleanupOrphanItem(IEDMS_Vault vault, string itemGuid)
    {
        if (string.IsNullOrWhiteSpace(itemGuid)) return "no orphan item GUID";
        try
        {
            IEDM_AsyncBasicResult? delRes = vault.DeleteItems(itemGuid, A365ReadOperations.WaitOnlyFlags(), null, null);
            bool ok = delRes?.GetResult()?.GetSuccess() == true;
            return ok ? "cleaned up unreleased item" : "cleanup failed; item may remain unreleased";
        }
        catch
        {
            return "cleanup failed; item may remain unreleased";
        }
    }

    private static Dictionary<string, string> BuildLinkTypeMap(IEDMS_Vault vault, string parentContentTypeGuid)
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        try
        {
            IULB_ItemRevisionLinkTypesResult? res = vault.GetItemRevisionLinkTypes(A365ReadOperations.WaitOnlyFlags(), null, null);
            foreach (IULB_ItemRevisionLinkType lt in AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevisionLinkType>(res?.GetItemRevisionLinkTypes()))
            {
                string pct = CleanGuidOrEmpty(() => lt.GetParentContentTypeGUID());
                string cct = CleanGuidOrEmpty(() => lt.GetChildContentTypeGUID());
                string lg = CleanGuidOrEmpty(() => lt.GetGUID());
                if (cct.Length > 0 && lg.Length > 0 && (pct.Length == 0 || A365Helpers.SameGuid(pct, parentContentTypeGuid)))
                {
                    if (!map.ContainsKey(cct)) map[cct] = lg;
                }
            }
        }
        catch { }

        return map;
    }

    private static int ExecuteUpsertPartChoices(
        string vaultGuid,
        string itemGuid,
        List<PartChoiceInputRecord> choices,
        List<string> warnings)
    {
        IPartCatalog2? catalog = null;
        try { catalog = EdpUtils.GetPartCatalog(vaultGuid); } catch { }
        if (catalog == null)
        {
            throw new OperationException(409, "part_choices_unavailable", "Altium PartCatalog2 is unavailable for vault " + vaultGuid + ".");
        }

        var mapped = choices.Select(c => (
            itemGuid,
            c.Manufacturer,
            c.Mpn,
            c.Description,
            c.PartSourceName,
            c.PartSourceGuid,
            c.PartId,
            c.ChoiceGuid,
            c.Action == "remove" ? TActionPartChoice.apcRemoved : TActionPartChoice.apcAdded));

        IPartChoice2List list = AltiumSdkCompat.CreatePartChoice2List(mapped);
        IPartCatalog2Result? res;
        try
        {
            res = catalog.UpsertPartChoiceList(list);
        }
        catch (Exception ex)
        {
            throw new OperationException(409, "part_choices_upsert_failed", "UpsertPartChoiceList failed: " + A365Helpers.SanitizeServerError(ex.Message));
        }

        if (res == null || !res.GetIsSuccess())
        {
            string msg = A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(res?.GetErrorMessage()), "UpsertPartChoiceList returned failure");
            throw new OperationException(409, "part_choices_upsert_failed", msg);
        }

        return choices.Count;
    }

    // -----------------------------------------------------------------------
    // manage_a365_releases (strictly read-only)
    // -----------------------------------------------------------------------

    private static void ManageA365Releases(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        if (action is not ("list_releases" or "get_release_readiness"))
        {
            throw OperationException.BadInput("Unsupported manage_a365_releases action " + SchEdit.Quote(action) + ".");
        }

        string? projectPathRaw = ObjectEdits.Text(input, "project_path")?.Trim();
        string? projectGuidIn = ObjectEdits.Text(input, "project_guid")?.Trim();
        string? revGuidIn = ObjectEdits.Text(input, "revision_guid")?.Trim();
        string revLevelRaw = (ObjectEdits.Text(input, "revision_level") ?? "level1").Trim().ToLowerInvariant();
        if (revLevelRaw is not ("base" or "level1" or "level2"))
        {
            throw OperationException.BadInput("revision_level must be \"base\", \"level1\", or \"level2\".");
        }

        int limit = ReadStrictBoundedInt(input, "limit", 50, 1, MaxReleasesReturned);

        ValidateOptionalGuid("project_guid", projectGuidIn);
        ValidateOptionalGuid("revision_guid", revGuidIn);

        if (action == "get_release_readiness" && string.IsNullOrWhiteSpace(projectPathRaw))
        {
            throw OperationException.BadInput("project_path is required for action=get_release_readiness.");
        }

        if (action == "list_releases" && string.IsNullOrWhiteSpace(projectPathRaw) && string.IsNullOrWhiteSpace(projectGuidIn))
        {
            throw OperationException.BadInput("Supply project_path or project_guid for action=list_releases.");
        }

        var warnings = new List<string>();
        IProject? openProj = null;
        string projectPath = string.Empty;
        string managedProjGuid = projectGuidIn ?? string.Empty;
        string projVaultGuid = string.Empty;
        bool isManaged = false;

        if (!string.IsNullOrWhiteSpace(projectPathRaw))
        {
            projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
            openProj = LiveDesign.RequireOpenProject(projectPath);
            projectPath = openProj.DM_ProjectFullPath();
            var cloudInfo = AltiumSdkCompat.ReadProjectCloudInfo(openProj);
            isManaged = cloudInfo.IsManaged;
            if (managedProjGuid.Length > 0 && cloudInfo.ManagedProjectGuid.Length > 0 &&
                !A365Helpers.SameGuid(managedProjGuid, cloudInfo.ManagedProjectGuid))
            {
                throw OperationException.BadInput($"Supplied project_guid {managedProjGuid} conflicts with open project's managed GUID {cloudInfo.ManagedProjectGuid}.");
            }

            if (managedProjGuid.Length == 0) managedProjGuid = cloudInfo.ManagedProjectGuid;
            projVaultGuid = cloudInfo.VaultGuid;
        }
        else if (managedProjGuid.Length > 0)
        {
            isManaged = true;
        }

        (SessionAccountInfo acct, IEDMS_Vault? vault, bool connected, bool cachedOnly) =
            A365ReadOperations.ResolveVaultContext(client, projVaultGuid.Length > 0 ? projVaultGuid : null, warnings);
        string vaultGuid = A365Helpers.FirstNonEmpty(CleanGuidOrEmpty(() => vault?.GetVaultGUID()), projVaultGuid);

        bool? releaseRunning = null;
        string? releasesBasePath = null;
        bool? supportsSource = null;
        bool? supportsFab = null;
        bool? supportsAsm = null;
        string? nextRevision = null;
        var dirtyDocs = new List<string>();
        var configs = new List<(string Category, string Name)>();
        var releases = new List<ReleaseRevisionRecord>();

        if (action == "get_release_readiness" && openProj != null)
        {
            // 1. Detect unsaved modified documents FIRST (strictly read-only, before any releaser inspection).
            try
            {
                if (openProj.DM_ServerDocument()?.GetModified() == true)
                {
                    dirtyDocs.Add(Path.GetFileName(projectPath));
                }

                int lc = openProj.DM_LogicalDocumentCount();
                for (int i = 0; i < lc; i++)
                {
                    string dp = SafeStr(() => openProj.DM_LogicalDocuments(i)?.DM_FullPath());
                    if (dp.Length > 0 && client.GetDocumentByPath(dp)?.GetModified() == true)
                    {
                        dirtyDocs.Add(Path.GetFileName(dp));
                    }
                }
            }
            catch { }

            // 2. Inspect ReleaseManager state (read-only)
            try
            {
                IReleaseManager? rm = (DXP.GlobalVars.DXPWorkSpace as IWorkspace)?.DM_GetReleaseManager();
                if (rm != null)
                {
                    try { releaseRunning = rm.IsReleaseRunning(); } catch { }
                    try { releasesBasePath = SafeStr(() => rm.GetAllReleasesBasePath(openProj)); } catch { }
                }
            }
            catch (Exception ex) { warnings.Add("ReleaseManager unavailable: " + A365Helpers.SanitizeServerError(ex.Message)); }

            // 3. Inspect existing project configurations strictly READ-ONLY (never call DM_GetOrCreate*Configurations!)
            if (openProj is IProjectReleaserSource relSrc)
            {
                try { supportsSource = relSrc.DM_SupportsSourceConfigurations(); } catch { }
                try { supportsFab = relSrc.DM_SupportsFabricationConfigurations(); } catch { }
                try { supportsAsm = relSrc.DM_SupportsAssemblyConfigurations(); } catch { }
            }

            var seenConfigs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            try
            {
                int cfgCount = openProj.DM_ConfigurationCount();
                for (int i = 0; i < cfgCount && configs.Count < 100; i++)
                {
                    object? rawCfg = openProj.DM_Configurations(i);
                    if (rawCfg is IProjectReleaserConfiguration relCfg)
                    {
                        string n = SafeStr(() => relCfg.DM_Name());
                        string cat = A365Helpers.FirstNonEmpty(SafeStr(() => relCfg.DM_GetConfigurationType()).ToLowerInvariant(), "release");
                        if (n.Length > 0 && seenConfigs.Add(cat + "|" + n)) configs.Add((cat, n));
                    }
                    else if (rawCfg is IBaseConfiguration baseCfg)
                    {
                        string n = SafeStr(() => baseCfg.DM_Name());
                        if (n.Length > 0 && seenConfigs.Add("configuration|" + n)) configs.Add(("configuration", n));
                    }
                }
            }
            catch { }

            if (openProj is IProjectReleaserSource relSrcCustom)
            {
                CollectReleaseConfigs("custom", () => relSrcCustom.DM_GetCustomConfigurations(), configs, seenConfigs);
            }

            // 4. Compute next_revision when requested
            if (!string.IsNullOrWhiteSpace(revGuidIn))
            {
                if (cachedOnly || vault == null)
                {
                    warnings.Add("Cannot compute next_revision while Altium 365 workspace is disconnected or signed out.");
                }
                else
                {
                    try
                    {
                        IULB_ItemRevision? revObj = vault.ItemRevisionByGUID(revGuidIn!);
                        IEDesignData_ReleaseManager? eddRel = DXP.GlobalVars.EDesignData?.GetState_ReleaseManager();
                        if (revObj == null)
                        {
                            warnings.Add("Requested revision_guid " + revGuidIn + " was not found; next_revision omitted.");
                        }
                        else if (eddRel == null)
                        {
                            warnings.Add("EDesignData ReleaseManager unavailable; next_revision omitted.");
                        }
                        else
                        {
                            TRevisionLevel lvl = revLevelRaw switch
                            {
                                "base" => TRevisionLevel.eRevisionLevel_Base,
                                "level2" => TRevisionLevel.eRevisionLevel_L2,
                                _ => TRevisionLevel.eRevisionLevel_L1,
                            };
                            nextRevision = SafeStr(() => eddRel.GetNextRevision(vault, lvl, revObj));
                        }
                    }
                    catch (Exception ex) { warnings.Add("Could not compute next_revision: " + A365Helpers.SanitizeServerError(ex.Message)); }
                }
            }
        }
        else if (action == "list_releases")
        {
            if (cachedOnly || vault == null)
            {
                warnings.Add("Altium 365 workspace is disconnected or signed out; returning cached_only=true.");
            }
            else if (string.IsNullOrWhiteSpace(managedProjGuid))
            {
                warnings.Add("Project is not linked to an Altium 365 managed project GUID; no cloud releases found.");
            }
            else
            {
                try
                {
                    IEDMS_ManagedProjectsService? projSvc = EdpUtils.GetDXPServerManager()?.GetProjectsService();
                    if (projSvc != null)
                    {
                        rt_basic.IInterfaceList? rawItems = projSvc.GetProjectItems(managedProjGuid, out string piErr);
                        if (!string.IsNullOrWhiteSpace(piErr)) warnings.Add("GetProjectItems: " + A365Helpers.SanitizeServerError(piErr));

                        Dictionary<string, string> stateMap = A365ReadOperations.BuildLifecycleStateNameMap(vault, warnings);
                        List<IEDMS_ManagedProjectItem> pItems = AltiumSdkCompat.ReadInterfaceList<IEDMS_ManagedProjectItem>(rawItems);
                        var seenRevGuids = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                        int fileCountRpcs = 0;
                        bool truncated = false;
                        bool fileCountsCapped = false;

                        foreach (IEDMS_ManagedProjectItem pi in pItems)
                        {
                            if (releases.Count >= limit) { truncated = true; break; }
                            string ig = CleanGuidOrEmpty(() => pi.GetGUID());
                            if (ig.Length == 0) continue;
                            try
                            {
                                IULB_Item? item = vault.ItemByGUID(ig);
                                if (item == null) continue;
                                foreach (IULB_ItemRevision rev in AltiumSdkCompat.ReadInterfaceList<IULB_ItemRevision>(item.GetRevisions()))
                                {
                                    if (releases.Count >= limit) { truncated = true; break; }
                                    string rg = CleanGuidOrEmpty(() => rev.GetGUID());
                                    if (rg.Length > 0 && !seenRevGuids.Add(rg)) continue;

                                    int fileCount = 0;
                                    if (rg.Length > 0 && fileCountRpcs < MaxReleaseFileCountRpc)
                                    {
                                        fileCountRpcs++;
                                        try
                                        {
                                            IULB_DataFoldersResult? dfr = vault.GetDataFilesForItemRevision(
                                                rg,
                                                A365ReadOperations.ToReleasedFileTypeSet(new[] { TULB_ReleasedFileType.eReleasedFileType_Released }),
                                                A365ReadOperations.WaitOnlyFlags(),
                                                null,
                                                null);
                                            if (dfr?.GetOutput()?.GetSuccess() == true)
                                            {
                                                foreach (IULB_DataFolder df in AltiumSdkCompat.ReadInterfaceList<IULB_DataFolder>(dfr.GetDataFolders()))
                                                {
                                                    fileCount += CountDataFiles(df, 0);
                                                }
                                            }
                                        }
                                        catch { }
                                    }
                                    else if (rg.Length > 0)
                                    {
                                        fileCountsCapped = true;
                                    }

                                    releases.Add(new ReleaseRevisionRecord(
                                        ig,
                                        rg,
                                        SafeStr(() => rev.GetHRID()),
                                        SafeStr(() => rev.GetRevisionId()),
                                        SafeStr(() => rev.GetDescription()),
                                        SafeStr(() => rev.GetComment()),
                                        A365ReadOperations.ResolveLifecycleName(CleanGuidOrEmpty(() => rev.GetLifeCycleStateGUID()), stateMap),
                                        A365Helpers.FormatOleDateUtc(SafeDouble(() => rev.GetReleaseDate())),
                                        SafeStr(() => rev.GetCreatedByName()),
                                        fileCount));
                                }
                            }
                            catch { }
                        }

                        if (truncated) warnings.Add($"Release list truncated at limit={limit}.");
                        if (fileCountsCapped) warnings.Add($"data_file_count inspection capped at the first {MaxReleaseFileCountRpc} revisions to avoid blocking the UI thread.");
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("Could not list managed project releases: " + A365Helpers.SanitizeServerError(ex.Message));
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.a365_releases");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteBoolean("is_managed_project", isManaged);
        json.WriteString("project_path", projectPath);
        json.WriteString("project_guid", managedProjGuid);
        json.WriteString("vault_guid", vaultGuid);
        if (releaseRunning.HasValue) json.WriteBoolean("release_running", releaseRunning.Value);
        if (releasesBasePath != null) json.WriteString("releases_base_path", releasesBasePath);
        if (supportsSource.HasValue) json.WriteBoolean("supports_source", supportsSource.Value);
        if (supportsFab.HasValue) json.WriteBoolean("supports_fabrication", supportsFab.Value);
        if (supportsAsm.HasValue) json.WriteBoolean("supports_assembly", supportsAsm.Value);
        if (!string.IsNullOrWhiteSpace(nextRevision)) json.WriteString("next_revision", nextRevision);
        WriteStringArray(json, "dirty_documents", dirtyDocs);

        json.WriteStartArray("configurations");
        foreach ((string cat, string cname) in configs)
        {
            json.WriteStartObject();
            json.WriteString("category", cat);
            json.WriteString("name", cname);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("releases");
        foreach (ReleaseRevisionRecord r in releases)
        {
            json.WriteStartObject();
            json.WriteString("item_guid", r.ItemGuid);
            json.WriteString("revision_guid", r.RevGuid);
            json.WriteString("hrid", r.Hrid);
            json.WriteString("revision_id", r.RevisionId);
            json.WriteString("description", r.Description);
            json.WriteString("comment", r.Comment);
            json.WriteString("lifecycle_state", r.LifecycleState);
            json.WriteString("release_date", r.ReleaseDate);
            json.WriteString("created_by", r.CreatedBy);
            json.WriteNumber("data_file_count", r.DataFileCount);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static void CollectReleaseConfigs(
        string category,
        Func<rt_basic.IInterfaceList?> getter,
        List<(string Category, string Name)> dest,
        HashSet<string> seen)
    {
        try
        {
            foreach (IBaseConfiguration cfg in AltiumSdkCompat.ReadInterfaceList<IBaseConfiguration>(getter()).Take(50))
            {
                string n = SafeStr(() => cfg.DM_Name());
                if (n.Length > 0 && seen.Add(category + "|" + n)) dest.Add((category, n));
            }
        }
        catch { }
    }

    private static int CountDataFiles(IULB_DataFolder folder, int depth)
    {
        if (depth > 8) return 0;
        int total = 0;
        try
        {
            total += Math.Max(0, folder.GetFileCount());
            int sc = folder.GetFolderCount();
            for (int i = 0; i < sc; i++)
            {
                IULB_DataFolder? sub = folder.GetFolder(i);
                if (sub != null) total += CountDataFiles(sub, depth + 1);
            }
        }
        catch { }

        return total;
    }

    // -----------------------------------------------------------------------
    // manage_activebom
    // -----------------------------------------------------------------------

    private static void ManageActiveBom(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        if (action is not ("get_health" or "add_alternate" or "add_custom_row" or "update_item" or "delete_item"))
        {
            throw OperationException.BadInput("Unsupported manage_activebom action " + SchEdit.Quote(action) + ".");
        }

        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string? bomDocPathRaw = ObjectEdits.Text(input, "bom_document_path")?.Trim();
        string? catalogId = ObjectEdits.Text(input, "catalog_id")?.Trim();
        string? vaultGuidIn = ObjectEdits.Text(input, "vault_guid")?.Trim();
        string? itemGuidIn = ObjectEdits.Text(input, "item_guid")?.Trim();
        string? revGuidIn = ObjectEdits.Text(input, "revision_guid")?.Trim();
        string? commentIn = ObjectEdits.Text(input, "comment");
        string? descIn = ObjectEdits.Text(input, "description");
        string? lineNumIn = ObjectEdits.Text(input, "line_number")?.Trim();
        List<(string Name, string Value)> parameters = ReadStrictNameValueList(input, "parameters");
        List<string> removeParams = ReadStrictStringList(input, "remove_parameters", 256);
        int limit = ReadStrictBoundedInt(input, "limit", 100, 1, MaxDiagnosticsReturned);
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        ValidateOptionalGuid("vault_guid", vaultGuidIn);
        ValidateOptionalGuid("item_guid", itemGuidIn);
        ValidateOptionalGuid("revision_guid", revGuidIn);
        ValidateSingleLine("catalog_id", catalogId);
        ValidateSingleLine("line_number", lineNumIn);
        ValidateMultiLine("comment", commentIn);
        ValidateMultiLine("description", descIn);

        if (action is "add_alternate" or "update_item" or "delete_item" && string.IsNullOrWhiteSpace(catalogId))
        {
            throw OperationException.BadInput("catalog_id is required for manage_activebom action=" + action + ".");
        }

        if (action == "add_alternate")
        {
            if (string.IsNullOrWhiteSpace(itemGuidIn) || string.IsNullOrWhiteSpace(revGuidIn))
            {
                throw OperationException.BadInput("item_guid and revision_guid are required for action=add_alternate.");
            }
        }

        if (action == "add_custom_row" && string.IsNullOrWhiteSpace(commentIn) && string.IsNullOrWhiteSpace(descIn) && parameters.Count == 0)
        {
            throw OperationException.BadInput("Supply non-empty comment, description, or parameters for action=add_custom_row.");
        }

        if (action == "update_item" && commentIn == null && descIn == null && lineNumIn == null && parameters.Count == 0 && removeParams.Count == 0)
        {
            throw OperationException.BadInput("Supply at least one of comment, description, line_number, parameters, or remove_parameters for action=update_item.");
        }

        if (!string.IsNullOrWhiteSpace(bomDocPathRaw))
        {
            if (!A365Helpers.IsSafeLocalFilePath(bomDocPathRaw))
            {
                throw OperationException.BadInput("bom_document_path must be a safe local Windows drive path to a .BomDoc file.");
            }

            if (!bomDocPathRaw!.EndsWith(".BomDoc", StringComparison.OrdinalIgnoreCase))
            {
                throw OperationException.BadInput("bom_document_path must refer to a .BomDoc file.");
            }

            string fullBomCheck = ReadOperations.LongPath(Path.GetFullPath(bomDocPathRaw));
            if (A365Helpers.HasReparsePointInPath(fullBomCheck))
            {
                throw OperationException.BadInput("bom_document_path or a parent directory is a symlink or junction.");
            }
        }

        IProject proj = LiveDesign.RequireOpenProject(projectPath);
        projectPath = proj.DM_ProjectFullPath();

        var projectBomDocs = new List<string>();
        int projDocCount = proj.DM_LogicalDocumentCount();
        for (int i = 0; i < projDocCount; i++)
        {
            string dp = SafeStr(() => proj.DM_LogicalDocuments(i)?.DM_FullPath());
            if (dp.EndsWith(".BomDoc", StringComparison.OrdinalIgnoreCase))
            {
                projectBomDocs.Add(dp);
            }
        }

        string bomDocPath = string.Empty;
        if (!string.IsNullOrWhiteSpace(bomDocPathRaw))
        {
            bomDocPath = ReadOperations.LongPath(Path.GetFullPath(bomDocPathRaw!));
            bool inProject = projectBomDocs.Any(p => string.Equals(ReadOperations.LongPath(Path.GetFullPath(p)), bomDocPath, StringComparison.OrdinalIgnoreCase));
            if (!inProject)
            {
                throw OperationException.BadInput("bom_document_path does not belong to open project " + projectPath + ".");
            }

            if (!File.Exists(bomDocPath) && client.GetDocumentByPath(bomDocPath) == null)
            {
                throw OperationException.NotFound("document_not_found", "Specified bom_document_path was not found: " + bomDocPath);
            }
        }
        else if (projectBomDocs.Count > 0)
        {
            bomDocPath = projectBomDocs[0];
        }

        var notes = new List<string>();
        var warnings = new List<string>();
        var diagnostics = new List<BomDiagnosticRecord>();
        bool activeBomAvailable = false;
        bool mutated = false;
        bool docModified = false;
        int totalItems = 0;
        int missingSolution = 0;
        int lcRiskCount = 0;
        int oosCount = 0;

        if (action == "get_health")
        {
            if (!string.IsNullOrWhiteSpace(bomDocPathRaw))
            {
                warnings.Add("get_health evaluates the project's ActiveBOM schema directly (bom_document_path is used for validation only).");
            }

            IBomManagerFactory? factory = AltiumSdkCompat.TryGetSdkBomManagerFactory()
                ?? (client.GetServerModuleByName("ActiveBOM") as IBomManagerFactory);
            if (factory != null)
            {
                try
                {
                    IBomManager? mgr = PanelFocusGuard.Preserve(() => factory.GetManagerForProject(proj));
                    if (mgr != null)
                    {
                        activeBomAvailable = true;
                        PanelFocusGuard.Preserve(() => mgr.UpdateSchema(false));
                        IBomSchema? schema = mgr.GetSchema();
                        IBomComponentList? comps = schema?.GetComponents();
                        if (comps != null)
                        {
                            totalItems = Math.Max(0, comps.GetCount());
                            for (int i = 0; i < totalItems; i++)
                            {
                                IBomComponent? bc = comps.GetItem(i);
                                if (bc == null) continue;
                                IBomParameterDictionary? pd = bc.GetParameters();
                                string desRaw = SafeStr(() => pd?.GetStrValue("Designator"));
                                List<string> desList = desRaw.Split(new[] { ',', ';', ' ' }, StringSplitOptions.RemoveEmptyEntries).ToList();
                                string comment = SafeStr(() => pd?.GetStrValue("Comment"));
                                string desc = SafeStr(() => pd?.GetStrValue("Description"));
                                string mpn = SafeStr(() => pd?.GetStrValue("Manufacturer Part Number"));
                                string mfg = SafeStr(() => pd?.GetStrValue("Manufacturer"));

                                IBomPartChoiceList? pcList = bc.GetPartChoices();
                                int pcCount = Math.Max(0, pcList?.GetCount() ?? 0);
                                double? minPrice = null;
                                string? currency = null;
                                int? totalStock = null;
                                string worstLifecycle = string.Empty;
                                var issues = new List<string>();

                                if (pcCount == 0)
                                {
                                    missingSolution++;
                                    issues.Add("missing_solution");
                                }
                                else
                                {
                                    int stockSum = 0;
                                    bool hasStockData = false;
                                    bool hasLcRisk = false;
                                    for (int j = 0; j < pcCount; j++)
                                    {
                                        IBomPartChoice? pc = pcList!.GetItem(j);
                                        if (pc == null) continue;
                                        if (mpn.Length == 0) mpn = SafeStr(() => pc.GetManufacturerPartNo());
                                        if (mfg.Length == 0) mfg = SafeStr(() => pc.GetManufacturer());
                                        string lc = AltiumSdkCompat.TryGetBomPartChoiceLifecycle(pc) ?? string.Empty;
                                        if (A365Helpers.IsActiveBomLifecycleRisk(lc))
                                        {
                                            hasLcRisk = true;
                                            worstLifecycle = lc;
                                        }
                                        else if (worstLifecycle.Length == 0 && lc.Length > 0)
                                        {
                                            worstLifecycle = lc;
                                        }

                                        try
                                        {
                                            int qty = pc.GetAvailableQuantity();
                                            if (qty >= 0) { stockSum += qty; hasStockData = true; }
                                        }
                                        catch { }

                                        try
                                        {
                                            double unitPrice = pc.GetBestUnitPrice();
                                            if (double.IsFinite(unitPrice) && unitPrice > 0 && (!minPrice.HasValue || unitPrice < minPrice.Value))
                                            {
                                                minPrice = Math.Round(unitPrice, 6);
                                                currency = SafeStr(() => pc.GetCurrency());
                                            }
                                        }
                                        catch { }
                                    }

                                    if (hasLcRisk)
                                    {
                                        lcRiskCount++;
                                        issues.Add("lifecycle_risk");
                                    }

                                    if (hasStockData)
                                    {
                                        totalStock = stockSum;
                                        if (stockSum == 0)
                                        {
                                            oosCount++;
                                            issues.Add("out_of_stock");
                                        }
                                    }
                                }

                                if (issues.Count > 0 && diagnostics.Count < limit)
                                {
                                    diagnostics.Add(new BomDiagnosticRecord(desList, comment, desc, mpn, mfg, pcCount, minPrice, currency, totalStock, worstLifecycle, issues));
                                }
                            }
                        }
                    }
                    else
                    {
                        warnings.Add("Project has no initialized ActiveBOM manager (add and open a .BomDoc in the project first).");
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("ActiveBOM health inspection failed: " + A365Helpers.SanitizeServerError(ex.Message));
                }
            }
            else
            {
                warnings.Add("ActiveBOM manager factory is unavailable for this project.");
            }
        }
        else
        {
            if (bomDocPath.Length == 0)
            {
                throw OperationException.NotFound("document_not_found", "Project has no .BomDoc document; add and open an ActiveBOM (.BomDoc) document first.");
            }

            IServerDocument? openBomDoc = client.GetDocumentByPath(bomDocPath);
            if (openBomDoc == null)
            {
                throw new OperationException(409, "document_not_open", $"ActiveBOM document '{bomDocPath}' must be open in Altium before editing (changes are kept in memory without auto-saving).");
            }

            if (!AltiumSdkCompat.SupportsActiveBomAuthoring)
            {
                throw new OperationException(409, "activebom_unavailable", "Altium ActiveBOM catalog editing service is unavailable on this Altium release.");
            }

            object? activeFactory = AltiumSdkCompat.TryGetActiveBomManagerFactory(client, allowStartServer: !dryRun);
            if (activeFactory == null)
            {
                if (dryRun)
                {
                    warnings.Add("ActiveBOM server module is not yet loaded; dry-run validated inputs and open .BomDoc without starting ActiveBOM.");
                    notes.Add($"Dry-run validated manage_activebom({action}) on '{bomDocPath}'.");
                }
                else
                {
                    throw new OperationException(409, "activebom_unavailable", "Altium ActiveBOM catalog editing service is unavailable on this Altium release.");
                }
            }
            else
            {
                IActiveBomManager? activeMgr = null;
                try
                {
                    activeMgr = PanelFocusGuard.Preserve(() => AltiumSdkCompat.GetActiveBomManagerForProject(activeFactory, proj));
                }
                catch (Exception ex)
                {
                    throw new OperationException(409, "activebom_load_failed", "Could not access ActiveBOM manager: " + A365Helpers.SanitizeServerError(ex.Message));
                }

                // Never call LoadDocument during dry_run or when the catalog is already loaded (avoid clobbering unsaved .BomDoc edits).
                IActiveBomCatalog? catalog = null;
                try { catalog = activeMgr?.GetCatalog(); } catch { }
                if (catalog == null && !dryRun && activeMgr != null && File.Exists(bomDocPath) && !openBomDoc.GetModified())
                {
                    try
                    {
                        PanelFocusGuard.Preserve(() => AltiumSdkCompat.TryLoadActiveBomDocument(activeMgr, bomDocPath));
                        catalog = activeMgr.GetCatalog();
                    }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "activebom_load_failed", "Could not load ActiveBOM catalog: " + A365Helpers.SanitizeServerError(ex.Message));
                    }
                }

                if (catalog == null)
                {
                    throw new OperationException(409, "activebom_catalog_unavailable", "Project has no loaded ActiveBOM catalog for '" + bomDocPath + "'.");
                }

                activeBomAvailable = true;

                try
                {
                    switch (action)
                    {
                        case "add_alternate":
                        {
                            string effVaultGuid = A365Helpers.FirstNonEmpty(vaultGuidIn, CleanGuidOrEmpty(() => EdpUtils.GetDXPServerManager()?.GetEnterpriseVault()?.GetVaultGUID()));
                            if (effVaultGuid.Length == 0)
                            {
                                throw new OperationException(409, "a365_offline", "vault_guid could not be inferred because Altium 365 workspace is disconnected; supply vault_guid explicitly.");
                            }

                            if (catalog.FindItem(catalogId!) == null)
                            {
                                throw OperationException.NotFound("bom_item_not_found", "ActiveBOM catalog item " + SchEdit.Quote(catalogId) + " was not found.");
                            }

                            if (dryRun)
                            {
                                notes.Add($"Dry-run: would add alternate cloud item {itemGuidIn} (rev {revGuidIn}) under ActiveBOM catalog_id={catalogId}.");
                            }
                            else
                            {
                                IActiveBomCatalogItem? added = catalog.AddAlternateItem(catalogId!, effVaultGuid, itemGuidIn!, revGuidIn!);
                                if (added == null)
                                {
                                    throw new OperationException(409, "activebom_write_failed", "AddAlternateItem returned null.");
                                }

                                mutated = true;
                                notes.Add($"Added alternate item {itemGuidIn} under ActiveBOM catalog item {catalogId}.");
                            }

                            break;
                        }

                        case "add_custom_row":
                        {
                            if (dryRun)
                            {
                                notes.Add($"Dry-run: would add custom ActiveBOM row (comment={SchEdit.Quote(commentIn ?? string.Empty)}, parameters={parameters.Count}).");
                            }
                            else
                            {
                                IActiveBomCatalogItem? row = catalog.AddCustomRow();
                                if (row == null)
                                {
                                    throw new OperationException(409, "activebom_write_failed", "AddCustomRow returned null.");
                                }

                                if (commentIn != null) row.SetComment(commentIn);
                                if (descIn != null) row.SetDescription(descIn);
                                if (lineNumIn != null) row.SetLineNumber(lineNumIn);
                                ApplyActiveBomParams(row.GetParameters(), parameters, Array.Empty<string>(), warnings);
                                mutated = true;
                                notes.Add("Added custom ActiveBOM row.");
                            }

                            break;
                        }

                        case "update_item":
                        {
                            IActiveBomCatalogItem? row = catalog.FindItem(catalogId!);
                            if (row == null)
                            {
                                throw OperationException.NotFound("bom_item_not_found", "ActiveBOM catalog item " + SchEdit.Quote(catalogId) + " was not found.");
                            }

                            if (dryRun)
                            {
                                notes.Add($"Dry-run: would update ActiveBOM catalog item {catalogId}.");
                            }
                            else
                            {
                                int changes = 0;
                                if (commentIn != null) { row.SetComment(commentIn); changes++; }
                                if (descIn != null) { row.SetDescription(descIn); changes++; }
                                if (lineNumIn != null) { row.SetLineNumber(lineNumIn); changes++; }
                                changes += ApplyActiveBomParams(row.GetParameters(), parameters, removeParams, warnings);
                                mutated = changes > 0;
                                notes.Add(mutated
                                    ? $"Updated ActiveBOM catalog item {catalogId} ({changes} change(s))."
                                    : $"No changes applied to ActiveBOM catalog item {catalogId}.");
                            }

                            break;
                        }

                        case "delete_item":
                        {
                            if (catalog.FindItem(catalogId!) == null)
                            {
                                throw OperationException.NotFound("bom_item_not_found", "ActiveBOM catalog item " + SchEdit.Quote(catalogId) + " was not found.");
                            }

                            if (dryRun)
                            {
                                notes.Add($"Dry-run: would delete ActiveBOM catalog item {catalogId}.");
                            }
                            else
                            {
                                if (!catalog.DeleteItem(catalogId!))
                                {
                                    throw new OperationException(409, "activebom_write_failed", "DeleteItem returned false for catalog_id " + catalogId + ".");
                                }

                                mutated = true;
                                notes.Add($"Deleted ActiveBOM catalog item {catalogId}.");
                            }

                            break;
                        }
                    }
                }
                catch (OperationException) { throw; }
                catch (Exception ex)
                {
                    throw new OperationException(409, "activebom_write_failed", $"ActiveBOM {action} failed: " + A365Helpers.SanitizeServerError(ex.Message));
                }

                if (mutated)
                {
                    try
                    {
                        openBomDoc.SetModified(true);
                        docModified = true;
                    }
                    catch (Exception ex)
                    {
                        warnings.Add("Could not mark .BomDoc modified: " + A365Helpers.SanitizeServerError(ex.Message));
                    }
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.activebom_manage");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteString("project_path", projectPath);
        json.WriteString("bom_document_path", bomDocPath);
        json.WriteBoolean("activebom_available", activeBomAvailable);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("mutated", mutated);
        json.WriteBoolean("document_modified", docModified);
        json.WriteNumber("total_items", totalItems);
        json.WriteNumber("missing_solution_count", missingSolution);
        json.WriteNumber("lifecycle_risk_count", lcRiskCount);
        json.WriteNumber("out_of_stock_count", oosCount);

        json.WriteStartArray("diagnostics");
        foreach (BomDiagnosticRecord d in diagnostics)
        {
            json.WriteStartObject();
            WriteStringArray(json, "designators", d.Designators);
            json.WriteString("comment", d.Comment);
            json.WriteString("description", d.Description);
            json.WriteString("mpn", d.Mpn);
            json.WriteString("manufacturer", d.Manufacturer);
            json.WriteNumber("solution_count", d.SolutionCount);
            if (d.MinUnitPrice.HasValue) json.WriteNumber("min_unit_price", d.MinUnitPrice.Value);
            if (!string.IsNullOrWhiteSpace(d.Currency)) json.WriteString("currency", d.Currency);
            if (d.TotalStock.HasValue) json.WriteNumber("total_stock", d.TotalStock.Value);
            json.WriteString("lifecycle_status", d.LifecycleStatus);
            WriteStringArray(json, "issues", d.Issues);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        WriteStringArray(json, "notes", notes);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static int ApplyActiveBomParams(
        IBomParameterList? paramList,
        List<(string Name, string Value)> upsert,
        IEnumerable<string> remove,
        List<string> warnings)
    {
        if (paramList == null) return 0;
        int applied = 0;
        foreach (string rn in remove)
        {
            try
            {
                if (paramList.Remove(rn)) applied++;
                else warnings.Add($"ActiveBOM parameter {SchEdit.Quote(rn)} was not present.");
            }
            catch (Exception ex) { warnings.Add($"Could not remove ActiveBOM parameter {SchEdit.Quote(rn)}: " + A365Helpers.SanitizeServerError(ex.Message)); }
        }

        foreach ((string k, string v) in upsert)
        {
            try { paramList.SetStrValue(k, v); applied++; }
            catch (Exception ex) { warnings.Add($"Could not set ActiveBOM parameter {SchEdit.Quote(k)}: " + A365Helpers.SanitizeServerError(ex.Message)); }
        }

        return applied;
    }

    // -----------------------------------------------------------------------
    // manage_managed_project
    // -----------------------------------------------------------------------

    private static void ManageManagedProject(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        if (action is not ("update_project" or "set_parameters" or "add_sharing" or "delete_sharing"))
        {
            throw OperationException.BadInput("Unsupported manage_managed_project action " + SchEdit.Quote(action) + ".");
        }

        string projectGuid = (ObjectEdits.Text(input, "project_guid") ?? string.Empty).Trim();
        if (!A365Helpers.IsValidNonZeroGuid(projectGuid))
        {
            throw OperationException.BadInput("project_guid must be a valid non-zero GUID.");
        }

        string? nameIn = ObjectEdits.Text(input, "name")?.Trim();
        string? descIn = ObjectEdits.Text(input, "description");
        List<(string Name, string Value)> parameters = ReadStrictNameValueList(input, "parameters");
        string? trusteeGuid = ObjectEdits.Text(input, "trustee_guid")?.Trim();
        int trusteeType = ReadStrictBoundedInt(input, "trustee_type", 0, 0, 1);
        int accessRights = ReadStrictBoundedInt(input, "access_rights", 1, 1, 1024);
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        ValidateOptionalGuid("trustee_guid", trusteeGuid);
        ValidateSingleLine("name", nameIn);
        ValidateMultiLine("description", descIn);

        if (action == "update_project" && string.IsNullOrWhiteSpace(nameIn) && descIn == null)
        {
            throw OperationException.BadInput("Supply name and/or description for action=update_project.");
        }

        if (action == "set_parameters" && parameters.Count == 0)
        {
            throw OperationException.BadInput("Supply at least one parameters entry for action=set_parameters.");
        }

        if (action is "add_sharing" or "delete_sharing" && string.IsNullOrWhiteSpace(trusteeGuid))
        {
            throw OperationException.BadInput("trustee_guid is required for action=" + action + ".");
        }

        var notes = new List<string>();
        var warnings = new List<string>();
        SessionAccountInfo acct = AccountAndLicenseProbe.Read(client);
        IEDMS_DXPServerManager? srvMgr = null;
        IEDMS_ManagedProjectsService? projSvc = null;
        try { srvMgr = EdpUtils.GetDXPServerManager(); } catch { }
        bool connected = acct.WorkspaceConnected || (srvMgr?.IsConnected() ?? false);
        if (acct.A365SignedIn && connected && srvMgr != null)
        {
            try { projSvc = srvMgr.GetProjectsService(); } catch { }
        }

        if ((!acct.A365SignedIn || !connected || projSvc == null) && !dryRun)
        {
            throw new OperationException(409, "a365_offline", "Cannot execute manage_managed_project(" + action + "): Altium 365 workspace is disconnected or signed out.");
        }

        string projectName = string.Empty;
        int? permissions = null;
        bool mutated = false;

        if (!acct.A365SignedIn || !connected || projSvc == null)
        {
            warnings.Add("Altium 365 workspace is disconnected or signed out; validated manage_managed_project inputs locally only.");
            notes.Add("Dry-run validated manage_managed_project(" + action + ") locally while offline.");
        }
        else
        {
            IEDMS_ManagedProject? managedProj = null;
            string permLookupErr = string.Empty;
            try
            {
                managedProj = projSvc.GetProjectAndPermission(projectGuid, out int perm, out string permErr);
                if (managedProj != null && string.IsNullOrWhiteSpace(permErr)) permissions = perm;
                else if (!string.IsNullOrWhiteSpace(permErr)) permLookupErr = A365Helpers.SanitizeServerError(permErr);
            }
            catch (Exception ex) { permLookupErr = A365Helpers.SanitizeServerError(ex.Message); }

            if (managedProj == null)
            {
                string byGuidErr = string.Empty;
                try { managedProj = projSvc.GetProjectByGUID(projectGuid, out byGuidErr); }
                catch (Exception ex) { byGuidErr = ex.Message; }
                if (managedProj == null && !string.IsNullOrWhiteSpace(byGuidErr))
                {
                    string cleanErr = A365Helpers.SanitizeServerError(byGuidErr);
                    if (cleanErr.Contains("denied", StringComparison.OrdinalIgnoreCase) || cleanErr.Contains("403", StringComparison.Ordinal) || cleanErr.Contains("permission", StringComparison.OrdinalIgnoreCase))
                    {
                        throw new OperationException(403, "a365_permission_denied", "Access denied to managed project " + projectGuid + ": " + cleanErr);
                    }

                    warnings.Add("GetProjectByGUID: " + cleanErr);
                }
            }

            if (managedProj == null)
            {
                throw OperationException.NotFound("managed_project_not_found", "No Altium 365 managed project matched project_guid " + projectGuid + ".");
            }

            // Modern A365 cloud servers can reject legacy GetProjectAndPermission with an HTTP 500.
            // Fall back to explicit sharing entries for the current user or project ownership (still fail-closed).
            if (!permissions.HasValue && !string.IsNullOrWhiteSpace(acct.A365UserGuid))
            {
                try
                {
                    List<IEDMS_ManagedProjectSharing> sharing = AltiumSdkCompat.TryGetManagedProjectSharing(projSvc, projectGuid, warnings);
                    int derivedPerm = 0;
                    foreach (IEDMS_ManagedProjectSharing entry in sharing)
                    {
                        if (A365Helpers.SameGuid(CleanGuidOrEmpty(() => entry.GetTrusteeGUID()), acct.A365UserGuid))
                        {
                            try { derivedPerm |= entry.GetAccessRights(); } catch { }
                        }
                    }

                    if (derivedPerm > 0)
                    {
                        permissions = derivedPerm;
                    }
                    else if (A365Helpers.SameGuid(CleanGuidOrEmpty(() => managedProj.GetCreatedByGUID()), acct.A365UserGuid))
                    {
                        permissions = 3; // creator/owner read+write
                    }
                }
                catch { }
            }

            if (!permissions.HasValue || (permissions.Value & 2) == 0)
            {
                string detail = permissions.HasValue
                    ? $"permissions bitmask {permissions.Value} does not include write permission (bit 2)"
                    : A365Helpers.FirstNonEmpty(permLookupErr, "project permissions could not be verified");
                throw new OperationException(403, "a365_permission_denied", $"Current user does not have write permission on managed project '{SafeStr(() => managedProj.GetName())}' ({projectGuid}): {detail}.");
            }

            projectName = SafeStr(() => managedProj.GetName());

            switch (action)
            {
                case "update_project":
                {
                    if (dryRun)
                    {
                        notes.Add($"Dry-run: would update managed project '{projectName}' ({projectGuid}).");
                    }
                    else
                    {
                        string prevName = SafeStr(() => managedProj.GetName());
                        string prevDesc = SafeStr(() => managedProj.GetDescription());
                        try
                        {
                            if (!string.IsNullOrWhiteSpace(nameIn)) managedProj.SetName(nameIn!);
                            if (descIn != null) managedProj.SetDescription(descIn);
                            bool ok = projSvc.UpdateProject(managedProj, out string errMsg);
                            if (!ok)
                            {
                                try { managedProj.SetName(prevName); managedProj.SetDescription(prevDesc); } catch { }
                                throw new OperationException(409, "managed_project_update_failed", "UpdateProject failed: " + A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(errMsg), "returned false"));
                            }

                            if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("UpdateProject warning: " + A365Helpers.SanitizeServerError(errMsg));
                            mutated = true;
                            projectName = SafeStr(() => managedProj.GetName());
                            notes.Add($"Updated managed project '{projectName}' ({projectGuid}).");
                        }
                        catch (OperationException) { throw; }
                        catch (Exception ex)
                        {
                            try { managedProj.SetName(prevName); managedProj.SetDescription(prevDesc); } catch { }
                            throw new OperationException(409, "managed_project_update_failed", "UpdateProject failed: " + A365Helpers.SanitizeServerError(ex.Message));
                        }
                    }

                    break;
                }

                case "set_parameters":
                {
                    if (dryRun)
                    {
                        notes.Add($"Dry-run: would upsert {parameters.Count} parameter(s) on managed project '{projectName}' ({projectGuid}).");
                    }
                    else
                    {
                        try
                        {
                            foreach ((string pk, string pv) in parameters)
                            {
                                managedProj.AddOrUpdateParameterWithSource(pk, pv, TManagedProjectParameterSource.mppsUserCAD);
                            }

                            bool ok = projSvc.UpdateProject(managedProj, out string errMsg);
                            if (!ok)
                            {
                                try { projSvc.LoadProjects(true, out _); } catch { }
                                throw new OperationException(409, "managed_project_update_failed", "UpdateProject (parameters) failed: " + A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(errMsg), "returned false"));
                            }

                            if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("UpdateProject warning: " + A365Helpers.SanitizeServerError(errMsg));
                            mutated = true;
                            notes.Add($"Updated {parameters.Count} parameter(s) on managed project '{projectName}' ({projectGuid}).");
                        }
                        catch (OperationException) { throw; }
                        catch (Exception ex)
                        {
                            try { projSvc.LoadProjects(true, out _); } catch { }
                            throw new OperationException(409, "managed_project_update_failed", "Set parameters failed: " + A365Helpers.SanitizeServerError(ex.Message));
                        }
                    }

                    break;
                }

                case "add_sharing":
                case "delete_sharing":
                {
                    if (dryRun)
                    {
                        notes.Add($"Dry-run: would {(action == "add_sharing" ? "grant" : "remove")} sharing on managed project '{projectName}' ({projectGuid}) for trustee {trusteeGuid}.");
                    }
                    else
                    {
                        try
                        {
                            IEDMS_ManagedProjectSharing? sh = null;
                            if (action == "delete_sharing")
                            {
                                try
                                {
                                    List<IEDMS_ManagedProjectSharing> existing = AltiumSdkCompat.TryGetManagedProjectSharing(projSvc, projectGuid, new List<string>());
                                    sh = existing.FirstOrDefault(e => A365Helpers.SameGuid(CleanGuidOrEmpty(() => e.GetTrusteeGUID()), trusteeGuid));
                                }
                                catch { }
                            }

                            if (sh == null)
                            {
                                sh = projSvc.CreateProjectSharing();
                                if (sh == null)
                                {
                                    throw new OperationException(409, "managed_project_sharing_failed", "CreateProjectSharing returned null.");
                                }

                                sh.SetObjectGUID(projectGuid);
                                sh.SetObjectType("Project");
                                sh.SetTrusteeGUID(trusteeGuid!);
                                sh.SetTrusteeType(trusteeType);
                                sh.SetAccessRights(accessRights);
                            }

                            string errMsg;
                            bool ok = action == "add_sharing"
                                ? projSvc.AddSharing(sh, out errMsg)
                                : projSvc.DeleteSharing(sh, out errMsg);
                            if (!ok)
                            {
                                throw new OperationException(409, "managed_project_sharing_failed", action + " failed: " + A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(errMsg), "returned false"));
                            }

                            if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add(action + " warning: " + A365Helpers.SanitizeServerError(errMsg));
                            mutated = true;
                            notes.Add($"Executed {action} on managed project '{projectName}' ({projectGuid}) for trustee {trusteeGuid}.");
                        }
                        catch (OperationException) { throw; }
                        catch (Exception ex) { throw new OperationException(409, "managed_project_sharing_failed", action + " failed: " + A365Helpers.SanitizeServerError(ex.Message)); }
                    }

                    break;
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.managed_project_admin");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("mutated", mutated);
        json.WriteString("project_guid", projectGuid);
        json.WriteString("project_name", projectName);
        if (permissions.HasValue) json.WriteNumber("permissions", permissions.Value);
        WriteStringArray(json, "notes", notes);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    private static string ResolveDefaultLifecycleDefinitionGuid(IEDMS_Vault vault, List<string> warnings)
    {
        try
        {
            IULB_LifeCycleDefinitionsResult? res = vault.GetAllLifeCycleDefinitions(A365ReadOperations.WaitOnlyFlags(), null, null);
            List<IULB_LifeCycleDefinition> defs = AltiumSdkCompat.ReadInterfaceList<IULB_LifeCycleDefinition>(res?.GetLifeCycleDefinitions());
            IULB_LifeCycleDefinition? preferred = defs.FirstOrDefault(d => SafeStr(() => d.GetHRID()).Contains("Component", StringComparison.OrdinalIgnoreCase)) ?? defs.FirstOrDefault();
            return CleanGuidOrEmpty(() => preferred?.GetGUID());
        }
        catch (Exception ex) { warnings.Add("Could not infer default lifecycle definition: " + A365Helpers.SanitizeServerError(ex.Message)); return string.Empty; }
    }

    private static string ResolveDefaultRevNamingSchemeGuid(IEDMS_Vault vault, List<string> warnings)
    {
        try
        {
            IULB_RevisionNamingSchemesResult? res = vault.GetAllRevisionNamingSchemes(A365ReadOperations.WaitOnlyFlags(), null, null);
            List<IULB_RevisionNamingScheme> schemes = AltiumSdkCompat.ReadInterfaceList<IULB_RevisionNamingScheme>(res?.GetRevisionNamingSchemes());
            return CleanGuidOrEmpty(() => schemes.FirstOrDefault()?.GetGUID());
        }
        catch (Exception ex) { warnings.Add("Could not infer default revision naming scheme: " + A365Helpers.SanitizeServerError(ex.Message)); return string.Empty; }
    }

    private static string ResolveDefaultComponentContentTypeGuid(IEDMS_Vault vault, List<string> warnings)
    {
        try
        {
            IULB_ContentTypesResult? res = vault.GetAllContentTypes(A365ReadOperations.WaitOnlyFlags(), null, null);
            List<IULB_ContentType> types = AltiumSdkCompat.ReadInterfaceList<IULB_ContentType>(res?.GetContentTypes());
            IULB_ContentType? comp = types.FirstOrDefault(t => SafeStr(() => t.GetHRID()).Equals("Component", StringComparison.OrdinalIgnoreCase))
                ?? types.FirstOrDefault(t => SafeStr(() => t.GetHRID()).Contains("Component", StringComparison.OrdinalIgnoreCase));
            return CleanGuidOrEmpty(() => comp?.GetGUID());
        }
        catch (Exception ex) { warnings.Add("Could not infer default Component content type: " + A365Helpers.SanitizeServerError(ex.Message)); return string.Empty; }
    }

    private static void CheckVaultWriteOrThrow(object? resultObj, IEDM_Result? output, string label)
    {
        if (resultObj == null || output == null)
        {
            throw new OperationException(409, "a365_vault_write_failed", label + " returned null result/output.");
        }

        bool ok = false;
        try { ok = output.GetSuccess(); }
        catch (Exception ex) { throw new OperationException(409, "a365_vault_write_failed", label + " result check failed: " + A365Helpers.SanitizeServerError(ex.Message)); }

        if (!ok)
        {
            string detail = A365Helpers.FirstNonEmpty(
                A365Helpers.SanitizeServerError(SafeStr(() => output.GetMessage())),
                A365Helpers.SanitizeServerError(SafeStr(() => output.GetFaultCode())),
                "unknown vault error");
            throw new OperationException(409, "a365_vault_write_failed", label + " failed: " + detail);
        }
    }

    private static rt_basic.IInterfaceList RequireInterfaceList(IEnumerable<object> items) =>
        AltiumSdkCompat.CreateInterfaceList(items)
            ?? throw new OperationException(500, "a365_list_adapter_unavailable", "Could not allocate Altium IInterfaceList adapter.");

    private static List<PartChoiceInputRecord> ReadPartChoices(JsonElement input)
    {
        var list = new List<PartChoiceInputRecord>();
        if (input.TryGetProperty("part_choices", out JsonElement el) && el.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in el.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.Object)
                {
                    throw OperationException.BadInput("part_choices entries must be JSON objects.");
                }

                string act = (ObjectEdits.Text(item, "action") ?? "add").Trim().ToLowerInvariant();
                if (act is not ("add" or "remove")) throw OperationException.BadInput("part_choices[].action must be \"add\" or \"remove\".");
                string mfg = (ObjectEdits.Text(item, "manufacturer") ?? string.Empty).Trim();
                string mpn = (ObjectEdits.Text(item, "mpn") ?? string.Empty).Trim();
                if (mfg.Length == 0 || mpn.Length == 0) throw OperationException.BadInput("part_choices entries require non-empty manufacturer and mpn.");
                string desc = (ObjectEdits.Text(item, "description") ?? string.Empty).Trim();
                string srcName = (ObjectEdits.Text(item, "part_source_name") ?? string.Empty).Trim();
                string srcGuid = (ObjectEdits.Text(item, "part_source_guid") ?? string.Empty).Trim();
                string partId = (ObjectEdits.Text(item, "part_id") ?? string.Empty).Trim();
                string choiceGuid = (ObjectEdits.Text(item, "choice_guid") ?? string.Empty).Trim();

                ValidateSingleLine("part_choices[].manufacturer", mfg);
                ValidateSingleLine("part_choices[].mpn", mpn);
                ValidateMultiLine("part_choices[].description", desc);
                ValidateSingleLine("part_choices[].part_source_name", srcName);
                ValidateSingleLine("part_choices[].part_id", partId);
                ValidateOptionalGuid("part_choices[].part_source_guid", srcGuid);
                ValidateOptionalGuid("part_choices[].choice_guid", choiceGuid);

                if (act == "remove" && choiceGuid.Length == 0)
                {
                    throw OperationException.BadInput("part_choices[].choice_guid (non-zero GUID) is required when action=\"remove\".");
                }

                list.Add(new PartChoiceInputRecord(act, mfg, mpn, desc, srcName, srcGuid, partId, choiceGuid));
            }
        }

        return list;
    }

    private static void ValidateSingleLine(string fieldName, string? value)
    {
        if (A365Helpers.ContainsLineBreakOrControlChar(value))
        {
            throw OperationException.BadInput(fieldName + " cannot contain line breaks or control characters.");
        }
    }

    private static void ValidateMultiLine(string fieldName, string? value)
    {
        if (A365Helpers.ContainsDisallowedControlChar(value))
        {
            throw OperationException.BadInput(fieldName + " cannot contain disallowed control characters.");
        }
    }

    private static void ValidateOptionalGuid(string fieldName, string? value)
    {
        if (string.IsNullOrWhiteSpace(value)) return;
        if (!A365Helpers.IsValidNonZeroGuid(value))
        {
            throw OperationException.BadInput(fieldName + " must be a valid non-zero GUID (got " + SchEdit.Quote(value) + ").");
        }
    }

    private static int ReadStrictBoundedInt(JsonElement input, string name, int fallback, int min, int max)
    {
        if (!input.TryGetProperty(name, out JsonElement el) || el.ValueKind == JsonValueKind.Null) return fallback;
        if (el.ValueKind != JsonValueKind.Number || !el.TryGetInt32(out int v) || v < min || v > max)
        {
            throw OperationException.BadInput($"{name} must be an integer between {min} and {max}.");
        }

        return v;
    }

    private static List<string> ReadStrictStringList(JsonElement input, string name, int maxItemLength)
    {
        var list = new List<string>();
        if (input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in el.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.String) throw OperationException.BadInput(name + " entries must be strings.");
                string s = (item.GetString() ?? string.Empty).Trim();
                if (s.Length == 0 || s.Length > maxItemLength) throw OperationException.BadInput($"{name} entries must be 1..{maxItemLength} non-whitespace characters.");
                ValidateSingleLine(name + "[]", s);
                list.Add(s);
            }
        }

        return list;
    }

    private static List<(string Name, string Value)> ReadStrictNameValueList(JsonElement input, string name)
    {
        var list = new List<(string, string)>();
        if (input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in el.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.Object) throw OperationException.BadInput(name + " entries must be {name, value} objects.");
                string k = (ObjectEdits.Text(item, "name") ?? string.Empty).Trim();
                if (k.Length == 0 || k.Length > 256) throw OperationException.BadInput(name + " entries require non-empty name (<= 256 chars).");
                ValidateSingleLine(name + "[].name", k);
                string v = ObjectEdits.Text(item, "value") ?? string.Empty;
                if (v.Length > MaxParameterValueLength) throw OperationException.BadInput($"{name}[].value cannot exceed {MaxParameterValueLength} characters.");
                ValidateMultiLine(name + "[].value", v);
                list.Add((k, v));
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

    private static double SafeDouble(Func<double> getter)
    {
        try { return getter(); } catch { return 0; }
    }

    private sealed record PartChoiceInputRecord(
        string Action, string Manufacturer, string Mpn, string Description,
        string PartSourceName, string PartSourceGuid, string PartId, string ChoiceGuid);

    private sealed record ReleaseRevisionRecord(
        string ItemGuid, string RevGuid, string Hrid, string RevisionId,
        string Description, string Comment, string LifecycleState, string ReleaseDate,
        string CreatedBy, int DataFileCount);

    private sealed record BomDiagnosticRecord(
        List<string> Designators, string Comment, string Description, string Mpn, string Manufacturer,
        int SolutionCount, double? MinUnitPrice, string? Currency, int? TotalStock,
        string LifecycleStatus, List<string> Issues);
}
