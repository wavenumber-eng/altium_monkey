#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Preferences;
using RT_ClientServerInterface;
using RT_PCB;
using RT_Workspace;
using Rt_Schematic;
using DxpConsts = RT_ClientServerInterface.Consts;
using DxpStrings = RT_CommonInterfaces.IStrings;

namespace AgentMonkey.Altium;

/// <summary>
/// Implements <c>get_preferences</c> and <c>update_preferences</c> on Altium's
/// UI thread with strict secret redaction, write guardrails, atomic optimistic
/// preconditions, optional pre-change backups, and AD25–Altium 26.12 compatibility.
/// </summary>
internal static class PreferencesOperations
{
    private const int DefaultServerLimit = 200;
    private const int DefaultInternalLimit = 100;
    private const int MaxLimit = 500;

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["get_preferences"] = (input, output) => GetPreferences(client, input, output);
        operations["update_preferences"] = (input, output) => UpdatePreferences(client, input, output);
    }

    // =========================================================================
    // get_preferences
    // =========================================================================

    private static void GetPreferences(IClient client, JsonElement input, Utf8JsonWriter writer)
    {
        string scope = (ObjectEdits.Text(input, "scope") ?? "summary").Trim().ToLowerInvariant();
        if (scope.Length == 0) scope = "summary";

        var warnings = new List<string>();
        UiThemeInfo theme = UiThemeDetector.Read();
        IOptionsManager? optionsManager = TryGetOptionsManager(client);

        switch (scope)
        {
            case "summary":
                WriteSummaryScope(client, optionsManager, theme, warnings, writer);
                return;

            case "servers":
                WriteServersScope(client, optionsManager, theme, warnings, writer);
                return;

            case "server":
                WriteServerScope(client, optionsManager, theme, input, warnings, writer);
                return;

            case "internal":
                WriteInternalScope(client, theme, input, warnings, writer);
                return;

            case "typed":
                WriteTypedScope(theme, input, warnings, writer);
                return;

            default:
                throw OperationException.BadInput("Unsupported preferences scope '" + scope + "'. Expected summary, servers, server, internal, or typed.");
        }
    }

    private static void WriteSummaryScope(
        IClient client,
        IOptionsManager? optionsManager,
        UiThemeInfo theme,
        List<string> warnings,
        Utf8JsonWriter writer)
    {
        List<ServerInventoryRow> servers = CollectPreferenceServers(client, optionsManager, warnings);
        (int internalCount, bool? betaEnabled) = ReadInternalSummary(client, warnings);

        var summarySystem = ReadSystemTypedPreferences(theme, summaryOnly: true, warnings);
        var summaryWorkspace = ReadWorkspaceTypedPreferences(summaryOnly: true, warnings);
        var summarySchematic = ReadSchematicTypedPreferences(summaryOnly: true, warnings);
        var summaryPcb = ReadPcbTypedPreferences(summaryOnly: true, warnings);

        writer.WriteStartObject();
        WriteHeader(writer, "summary", theme);
        WriteServersArray(writer, servers);
        writer.WriteNumber("internal_options_count", internalCount);
        if (betaEnabled.HasValue)
        {
            writer.WriteBoolean("beta_features_enabled", betaEnabled.Value);
        }

        writer.WritePropertyName("typed");
        writer.WriteStartObject();
        WriteScalarMap(writer, "system", summarySystem);
        WriteScalarMap(writer, "workspace", summaryWorkspace);
        WriteScalarMap(writer, "schematic", summarySchematic);
        WriteScalarMap(writer, "pcb", summaryPcb);
        writer.WriteEndObject();

        WriteWarnings(writer, warnings);
        writer.WriteEndObject();
    }

    private static void WriteServersScope(
        IClient client,
        IOptionsManager? optionsManager,
        UiThemeInfo theme,
        List<string> warnings,
        Utf8JsonWriter writer)
    {
        List<ServerInventoryRow> servers = CollectPreferenceServers(client, optionsManager, warnings);

        writer.WriteStartObject();
        WriteHeader(writer, "servers", theme);
        WriteServersArray(writer, servers);
        writer.WriteNumber("total_matched", servers.Count);
        writer.WriteBoolean("truncated", false);
        WriteWarnings(writer, warnings);
        writer.WriteEndObject();
    }

    private static void WriteServerScope(
        IClient client,
        IOptionsManager? optionsManager,
        UiThemeInfo theme,
        JsonElement input,
        List<string> warnings,
        Utf8JsonWriter writer)
    {
        string server = (ObjectEdits.Text(input, "server") ?? string.Empty).Trim();
        if (server.Length == 0)
        {
            throw OperationException.BadInput("server is required when scope is \"server\".");
        }

        if (PreferencesHelpers.IsReadBlockedServer(server))
        {
            throw new OperationException(
                403,
                "preferences_blocked_server",
                "Reading preferences from server '" + server + "' is blocked for security.");
        }

        string section = (ObjectEdits.Text(input, "section") ?? string.Empty).Trim();
        bool useGlobal = ObjectEdits.Flag(input, "global") ?? false;
        string filter = (ObjectEdits.Text(input, "filter") ?? string.Empty).Trim();
        int limit = ClampLimit(ReadOptionalInt(input, "limit"), DefaultServerLimit);
        List<string> requestedKeys = ReadOptionalStringArray(input, "keys");

        bool readOnly = TryArePreferencesReadOnly(client, server);

        if (optionsManager == null)
        {
            warnings.Add("Altium IOptionsManager is unavailable.");
            writer.WriteStartObject();
            WriteHeader(writer, "server", theme);
            writer.WriteString("server", server);
            if (section.Length > 0) writer.WriteString("section", section);
            writer.WriteBoolean("global", useGlobal);
            writer.WriteBoolean("read_only", readOnly);
            if (section.Length == 0)
            {
                writer.WriteStartArray("sections");
                writer.WriteEndArray();
            }
            else
            {
                writer.WriteStartArray("entries");
                writer.WriteEndArray();
            }

            writer.WriteNumber("total_matched", 0);
            writer.WriteBoolean("truncated", false);
            WriteWarnings(writer, warnings);
            writer.WriteEndObject();
            return;
        }

        IOptionsReader? reader = null;
        try
        {
            reader = useGlobal
                ? optionsManager.GetGlobalOptionsReader(server)
                : optionsManager.GetOptionsReader(server, string.Empty);
        }
        catch (Exception ex)
        {
            warnings.Add("Could not open options reader for server '" + server + "': " + ex.Message);
        }

        if (section.Length == 0)
        {
            var allSections = new List<string>();
            if (reader != null)
            {
                try
                {
                    DxpStrings? rawSections = reader.GetSections(string.Empty);
                    if (rawSections != null)
                    {
                        int count = rawSections.GetCount();
                        for (int i = 0; i < count; i++)
                        {
                            string s = (rawSections.GetItem(i) ?? string.Empty).Trim();
                            if (s.Length == 0) continue;
                            if (filter.Length > 0 && s.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                            allSections.Add(s);
                        }
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("Could not enumerate sections for server '" + server + "': " + ex.Message);
                }
            }

            allSections.Sort(StringComparer.OrdinalIgnoreCase);
            int total = allSections.Count;
            bool truncated = total > limit;
            List<string> page = truncated ? allSections.Take(limit).ToList() : allSections;

            writer.WriteStartObject();
            WriteHeader(writer, "server", theme);
            writer.WriteString("server", server);
            writer.WriteBoolean("global", useGlobal);
            writer.WriteBoolean("read_only", readOnly);
            writer.WriteStartArray("sections");
            foreach (string s in page)
            {
                writer.WriteStringValue(s);
            }

            writer.WriteEndArray();
            writer.WriteNumber("total_matched", total);
            writer.WriteBoolean("truncated", truncated);
            WriteWarnings(writer, warnings);
            writer.WriteEndObject();
            return;
        }

        // Section provided: read entries
        var entries = new List<EntryRow>();
        if (reader != null)
        {
            if (requestedKeys.Count > 0)
            {
                foreach (string key in requestedKeys.Distinct(StringComparer.OrdinalIgnoreCase))
                {
                    if (filter.Length > 0 && key.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    try
                    {
                        if (!reader.ValueExists(section, key))
                        {
                            warnings.Add("Key '" + key + "' does not exist in " + server + "/" + section + ".");
                            continue;
                        }

                        bool redact = PreferencesHelpers.ShouldRedactRead(server, section, key);
                        string val = redact
                            ? PreferencesHelpers.RedactedPlaceholder
                            : (reader.ReadString(section, key, string.Empty) ?? string.Empty);
                        entries.Add(new EntryRow(section, key, val, redact));
                    }
                    catch (Exception ex)
                    {
                        warnings.Add("Failed reading key '" + key + "': " + ex.Message);
                    }
                }
            }
            else
            {
                try
                {
                    DxpStrings? rawValues = reader.ReadAllValues(section);
                    if (rawValues != null)
                    {
                        int count = rawValues.GetCount();
                        for (int i = 0; i < count; i++)
                        {
                            string? line = rawValues.GetItem(i);
                            (string key, string rawVal) = PreferencesHelpers.ParseKeyValueLine(line);
                            if (key.Length == 0) continue;
                            if (filter.Length > 0 && key.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                            bool redact = PreferencesHelpers.ShouldRedactRead(server, section, key);
                            entries.Add(new EntryRow(
                                section,
                                key,
                                redact ? PreferencesHelpers.RedactedPlaceholder : rawVal,
                                redact));
                        }
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("Could not read values from " + server + "/" + section + ": " + ex.Message);
                }
            }
        }

        entries.Sort((a, b) => StringComparer.OrdinalIgnoreCase.Compare(a.Key, b.Key));
        int totalEntries = entries.Count;
        bool truncatedEntries = totalEntries > limit;
        List<EntryRow> entryPage = truncatedEntries ? entries.Take(limit).ToList() : entries;

        writer.WriteStartObject();
        WriteHeader(writer, "server", theme);
        writer.WriteString("server", server);
        writer.WriteString("section", section);
        writer.WriteBoolean("global", useGlobal);
        writer.WriteBoolean("read_only", readOnly);
        writer.WriteStartArray("entries");
        foreach (EntryRow e in entryPage)
        {
            writer.WriteStartObject();
            writer.WriteString("section", e.Section);
            writer.WriteString("key", e.Key);
            writer.WriteString("value", e.Value);
            writer.WriteBoolean("redacted", e.Redacted);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        writer.WriteNumber("total_matched", totalEntries);
        writer.WriteBoolean("truncated", truncatedEntries);
        WriteWarnings(writer, warnings);
        writer.WriteEndObject();
    }

    private static void WriteInternalScope(
        IClient client,
        UiThemeInfo theme,
        JsonElement input,
        List<string> warnings,
        Utf8JsonWriter writer)
    {
        string filter = (ObjectEdits.Text(input, "filter") ?? string.Empty).Trim();
        bool modifiedOnly = ObjectEdits.Flag(input, "modified_only") ?? false;
        int limit = ClampLimit(ReadOptionalInt(input, "limit"), DefaultInternalLimit);

        IInternalOptions? internalOpts = TryGetInternalOptions(client);
        IInternalOptionsReader? reader = internalOpts as IInternalOptionsReader;

        bool? betaEnabled = null;
        if (internalOpts != null)
        {
            try { betaEnabled = internalOpts.IsBetaFeaturesEnabled(); } catch { }
        }

        int totalRegistered = 0;
        var matched = new List<InternalOptionRow>();

        if (internalOpts == null || reader == null)
        {
            warnings.Add("Altium IInternalOptionsReader is unavailable on this session.");
        }
        else
        {
            try
            {
                DxpStrings? options = reader.GetOptions();
                if (options != null)
                {
                    totalRegistered = options.GetCount();
                    for (int i = 0; i < totalRegistered; i++)
                    {
                        string name = (options.GetItem(i) ?? string.Empty).Trim();
                        if (name.Length == 0) continue;

                        string description = string.Empty;
                        try { description = reader.GetOptionDescription(name) ?? string.Empty; } catch { }

                        if (filter.Length > 0 &&
                            name.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0 &&
                            description.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0)
                        {
                            continue;
                        }

                        string optionType = "string";
                        try { optionType = PreferencesHelpers.NormalizeInternalOptionType(reader.GetOptionType(name)); } catch { }

                        (string currentVal, string defaultVal) = ReadInternalOptionValues(reader, name, optionType);
                        bool isModified = !PreferencesHelpers.FormattedValuesEqual(optionType, currentVal, defaultVal);
                        if (modifiedOnly && !isModified) continue;

                        bool visible = true;
                        try { visible = internalOpts.OptionVisible(name); } catch { }

                        bool redacted = PreferencesHelpers.IsSensitiveNameForRead(name);
                        matched.Add(new InternalOptionRow(
                            name,
                            optionType,
                            redacted ? PreferencesHelpers.RedactedPlaceholder : currentVal,
                            redacted ? PreferencesHelpers.RedactedPlaceholder : defaultVal,
                            isModified,
                            visible,
                            description,
                            redacted));
                    }
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Failed enumerating internal options: " + ex.Message);
            }
        }

        matched.Sort((a, b) => StringComparer.OrdinalIgnoreCase.Compare(a.Name, b.Name));
        int totalMatched = matched.Count;
        bool truncated = totalMatched > limit;
        List<InternalOptionRow> page = truncated ? matched.Take(limit).ToList() : matched;

        writer.WriteStartObject();
        WriteHeader(writer, "internal", theme);
        writer.WriteNumber("internal_options_count", totalRegistered);
        if (betaEnabled.HasValue)
        {
            writer.WriteBoolean("beta_features_enabled", betaEnabled.Value);
        }

        writer.WriteStartArray("internal_options");
        foreach (InternalOptionRow row in page)
        {
            writer.WriteStartObject();
            writer.WriteString("name", row.Name);
            writer.WriteString("option_type", row.OptionType);
            writer.WriteString("value", row.Value);
            writer.WriteString("default_value", row.DefaultValue);
            writer.WriteBoolean("is_modified", row.IsModified);
            writer.WriteBoolean("visible", row.Visible);
            writer.WriteString("description", row.Description);
            writer.WriteBoolean("redacted", row.Redacted);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        writer.WriteNumber("total_matched", totalMatched);
        writer.WriteBoolean("truncated", truncated);
        WriteWarnings(writer, warnings);
        writer.WriteEndObject();
    }

    private static void WriteTypedScope(
        UiThemeInfo theme,
        JsonElement input,
        List<string> warnings,
        Utf8JsonWriter writer)
    {
        string domain = (ObjectEdits.Text(input, "domain") ?? "all").Trim().ToLowerInvariant();
        if (domain.Length == 0) domain = "all";

        string? boardPath = ObjectEdits.Text(input, "board_path");
        bool includeAll = domain == "all";
        if (!includeAll && domain != "system" && domain != "workspace" && domain != "schematic" && domain != "pcb" && domain != "board")
        {
            throw OperationException.BadInput("Unsupported typed domain '" + domain + "'. Expected all, system, workspace, schematic, pcb, or board.");
        }

        writer.WriteStartObject();
        WriteHeader(writer, "typed", theme);
        writer.WritePropertyName("typed");
        writer.WriteStartObject();

        if (includeAll || domain == "system")
        {
            WriteScalarMap(writer, "system", ReadSystemTypedPreferences(theme, summaryOnly: false, warnings));
        }

        if (includeAll || domain == "workspace")
        {
            WriteScalarMap(writer, "workspace", ReadWorkspaceTypedPreferences(summaryOnly: false, warnings));
        }

        if (includeAll || domain == "schematic")
        {
            WriteScalarMap(writer, "schematic", ReadSchematicTypedPreferences(summaryOnly: false, warnings));
        }

        if (includeAll || domain == "pcb")
        {
            WriteScalarMap(writer, "pcb", ReadPcbTypedPreferences(summaryOnly: false, warnings));
        }

        if (includeAll || domain == "board")
        {
            Dictionary<string, object?>? boardMap = ReadBoardTypedPreferences(boardPath, explicitRequest: domain == "board", warnings);
            if (boardMap != null)
            {
                WriteScalarMap(writer, "board", boardMap);
            }
        }

        writer.WriteEndObject();
        WriteWarnings(writer, warnings);
        writer.WriteEndObject();
    }

    // =========================================================================
    // update_preferences
    // =========================================================================

    private static void UpdatePreferences(IClient client, JsonElement input, Utf8JsonWriter writer)
    {
        string scope = (ObjectEdits.Text(input, "scope") ?? string.Empty).Trim().ToLowerInvariant();
        if (scope != "server" && scope != "internal")
        {
            throw OperationException.BadInput("scope must be \"server\" or \"internal\".");
        }

        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;
        bool applyLive = ObjectEdits.Flag(input, "apply_live") ?? true;
        string? rawBackupPath = ObjectEdits.Text(input, "backup_path");
        string? normBackupPath = null;
        if (!string.IsNullOrWhiteSpace(rawBackupPath))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(rawBackupPath, out string normalized))
            {
                throw OperationException.BadInput("backup_path must be an absolute file path.");
            }

            normBackupPath = normalized;
        }

        if (!input.TryGetProperty("entries", out JsonElement entriesEl) || entriesEl.ValueKind != JsonValueKind.Array || entriesEl.GetArrayLength() == 0)
        {
            throw OperationException.BadInput("entries must be a non-empty array.");
        }

        IOptionsManager? optionsManager = TryGetOptionsManager(client);
        IInternalOptions? internalOpts = TryGetInternalOptions(client);
        if (scope == "server" && optionsManager == null)
        {
            throw new OperationException(500, "options_manager_unavailable", "Altium IOptionsManager is unavailable.");
        }

        if (scope == "internal" && internalOpts == null)
        {
            throw new OperationException(500, "internal_options_unavailable", "Altium IInternalOptions is unavailable.");
        }

        var warnings = new List<string>();
        var staged = new List<StagedUpdate>();

        // Phase 1: Atomic validation of every entry before any mutation.
        int index = 0;
        foreach (JsonElement entry in entriesEl.EnumerateArray())
        {
            index++;
            string server = (ObjectEdits.Text(entry, "server") ?? string.Empty).Trim();
            string section = (ObjectEdits.Text(entry, "section") ?? string.Empty).Trim();
            string key = (ObjectEdits.Text(entry, "key") ?? string.Empty).Trim();
            string valueType = (ObjectEdits.Text(entry, "type") ?? string.Empty).Trim().ToLowerInvariant();

            if (key.Length == 0)
            {
                throw OperationException.BadInput("entries[" + (index - 1) + "].key must be non-empty.");
            }

            if (scope == "server" && (server.Length == 0 || section.Length == 0))
            {
                throw OperationException.BadInput("entries[" + (index - 1) + "] requires both server and section when scope is \"server\".");
            }

            if (PreferencesHelpers.IsWriteBlockedTarget(scope, server, section, key, out string blockReason))
            {
                throw new OperationException(403, "preferences_write_blocked", blockReason);
            }

            if (!entry.TryGetProperty("value", out JsonElement valueEl))
            {
                throw OperationException.BadInput("entries[" + (index - 1) + "].value is required.");
            }

            if (!PreferencesHelpers.TryParseTypedValue(valueType, valueEl, out object? parsedValue, out string formattedNew, out string? parseError))
            {
                throw OperationException.BadInput("entries[" + (index - 1) + "]: " + parseError);
            }

            bool existed;
            string currentRaw;
            if (scope == "server")
            {
                if (TryArePreferencesReadOnly(client, server))
                {
                    throw new OperationException(
                        403,
                        "preferences_read_only",
                        "Preferences for server '" + server + "' are read-only (managed by policy or workspace).");
                }

                IOptionsReader? reader = optionsManager!.GetOptionsReader(server, string.Empty);
                existed = reader != null && TryValueExists(reader, section, key);
                currentRaw = existed && reader != null
                    ? ReadTypedServerValue(reader, section, key, valueType)
                    : string.Empty;
            }
            else
            {
                existed = TryInternalOptionExists(internalOpts!, key);
                if (!existed)
                {
                    throw OperationException.NotFound(
                        "internal_option_not_found",
                        "Internal option '" + key + "' does not exist.");
                }

                currentRaw = ReadTypedInternalValue(internalOpts!, key, valueType);
            }

            if (entry.TryGetProperty("expect", out JsonElement expectEl))
            {
                if (!existed)
                {
                    throw new OperationException(
                        409,
                        "expect_mismatch",
                        "Preference '" + key + "' does not currently exist, so the expect precondition failed.");
                }

                if (!PreferencesHelpers.ValuesMatch(valueType, currentRaw, expectEl))
                {
                    throw new OperationException(
                        409,
                        "expect_mismatch",
                        "Preference '" + key + "' has live value '" + currentRaw + "', which does not match expect.");
                }
            }

            bool changed = !existed || !PreferencesHelpers.FormattedValuesEqual(valueType, currentRaw, formattedNew);
            bool restartRequired = PreferencesHelpers.RequiresRestart(scope, server, section, key);

            staged.Add(new StagedUpdate(
                scope == "server" ? server : null,
                scope == "server" ? section : null,
                key,
                valueType,
                parsedValue!,
                existed,
                currentRaw,
                formattedNew,
                changed,
                restartRequired));
        }

        // Phase 2: Optional pre-change backup + mutation (skipped on dry_run).
        string? writtenBackupPath = null;
        string applyStatus;

        if (dryRun)
        {
            applyStatus = "dry_run";
        }
        else
        {
            if (normBackupPath != null)
            {
                WriteBackupSnapshot(optionsManager, normBackupPath, scope, staged, warnings);
                writtenBackupPath = normBackupPath;
            }

            if (scope == "server")
            {
                var touchedServers = new List<string>();
                foreach (IGrouping<string, StagedUpdate> group in staged.GroupBy(s => s.Server!, StringComparer.OrdinalIgnoreCase))
                {
                    string serverName = group.Key;
                    IOptionsWriter? optWriter = optionsManager!.GetOptionsWriter(serverName);
                    if (optWriter == null)
                    {
                        throw new OperationException(500, "options_writer_unavailable", "Altium returned no IOptionsWriter for server '" + serverName + "'.");
                    }

                    foreach (StagedUpdate item in group)
                    {
                        WriteServerTypedValue(optWriter, item.Section!, item.Key, item.ValueType, item.ParsedValue);
                    }

                    AltiumSdkCompat.TryFlushOptionsWriter(optWriter);
                    touchedServers.Add(serverName);
                }

                try { client.SetPreferencesChanged(true); } catch { }

                if (applyLive)
                {
                    foreach (string serverName in touchedServers)
                    {
                        try
                        {
                            if (client.GetServerModuleByName(serverName) is IServerOptions serverOptions)
                            {
                                serverOptions.ReloadOptions();
                            }
                        }
                        catch (Exception ex)
                        {
                            warnings.Add("ReloadOptions failed for server '" + serverName + "': " + ex.Message);
                        }

                        try
                        {
                            int msgCode = PreferencesHelpers.GetPreferenceChangedMessageCode(serverName);
                            optionsManager!.SendMessageToListener(0, 0, msgCode, string.Empty);
                        }
                        catch (Exception ex)
                        {
                            warnings.Add("SendMessageToListener failed for server '" + serverName + "': " + ex.Message);
                        }
                    }

                    try
                    {
                        optionsManager!.SendMessageToListener(0, 0, DxpConsts.cPreferencesChangedAndSaved, string.Empty);
                    }
                    catch
                    {
                        // Best-effort final saved broadcast.
                    }
                }
                else
                {
                    warnings.Add("apply_live was false; changes were persisted without reloading running Altium servers.");
                }
            }
            else
            {
                foreach (StagedUpdate item in staged)
                {
                    WriteInternalTypedValue(internalOpts!, item.Key, item.ValueType, item.ParsedValue);
                }

                try { client.SetPreferencesChanged(true); } catch { }

                if (applyLive && optionsManager != null)
                {
                    try
                    {
                        optionsManager.SendMessageToListener(0, 0, DxpConsts.cInternalOptionsChanged, string.Empty);
                    }
                    catch (Exception ex)
                    {
                        warnings.Add("SendMessageToListener(cInternalOptionsChanged) failed: " + ex.Message);
                    }
                }
            }

            bool anyRestart = staged.Any(s => s.RestartRequired) || !applyLive;
            applyStatus = anyRestart ? "restart_required" : "applied_live";
        }

        int changedCount = staged.Count(s => s.Changed);

        writer.WriteStartObject();
        writer.WriteString("type", "agent_monkey.preferences_update");
        writer.WriteString("version", "a0");
        writer.WriteString("source", "live");
        writer.WriteString("scope", scope);
        writer.WriteBoolean("dry_run", dryRun);
        writer.WriteString("apply_status", applyStatus);
        writer.WriteNumber("changed_count", changedCount);
        if (writtenBackupPath != null)
        {
            writer.WriteString("backup_path", writtenBackupPath);
        }

        writer.WriteStartArray("previous_values");
        foreach (StagedUpdate item in staged)
        {
            writer.WriteStartObject();
            if (item.Server != null) writer.WriteString("server", item.Server);
            if (item.Section != null) writer.WriteString("section", item.Section);
            writer.WriteString("key", item.Key);
            writer.WriteString("type", item.ValueType);
            writer.WriteBoolean("existed", item.Existed);
            writer.WriteString("previous_value", item.PreviousValue);
            writer.WriteString("new_value", item.NewValue);
            writer.WriteBoolean("changed", item.Changed);
            writer.WriteBoolean("restart_required", item.RestartRequired);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        WriteWarnings(writer, warnings);
        writer.WriteEndObject();
    }

    // =========================================================================
    // Backup & Low-Level Helpers
    // =========================================================================

    private static void WriteBackupSnapshot(
        IOptionsManager? optionsManager,
        string fullPath,
        string scope,
        List<StagedUpdate> staged,
        List<string> warnings)
    {
        string? dir = Path.GetDirectoryName(fullPath);
        if (!string.IsNullOrWhiteSpace(dir) && !Directory.Exists(dir))
        {
            Directory.CreateDirectory(dir);
        }

        if (fullPath.EndsWith(".dxpprf", StringComparison.OrdinalIgnoreCase))
        {
            bool saved = AltiumSdkCompat.TrySavePreferencesToDxpPrf(DXP.GlobalVars.ClientAPI, fullPath, out string? dxpError);
            if (saved)
            {
                return;
            }

            if (dxpError != null)
            {
                throw new OperationException(500, "backup_failed", "Failed exporting .DXPPrf backup to " + fullPath + ": " + dxpError);
            }

            warnings.Add("ISystemPreferences.SavePreferencesToFile is unavailable on this Altium version (AD25); wrote a pre-change INI snapshot to " + fullPath + " instead.");
        }

        if (optionsManager == null)
        {
            throw new OperationException(500, "backup_failed", "Altium IOptionsManager is unavailable to write backup snapshot.");
        }

        try
        {
            IOptionsWriter? iniWriter = optionsManager.GetOptionsWriter_ForIniFile(fullPath);
            if (iniWriter == null)
            {
                throw new OperationException(500, "backup_failed", "Altium did not return an INI options writer for " + fullPath + ".");
            }

            foreach (StagedUpdate item in staged)
            {
                string iniSection = scope == "server"
                    ? (item.Server + "/" + item.Section)
                    : "InternalOptions";
                iniWriter.WriteString(iniSection, item.Key, item.Existed ? item.PreviousValue : string.Empty);
            }

            AltiumSdkCompat.TryFlushOptionsWriter(iniWriter);
        }
        catch (OperationException)
        {
            throw;
        }
        catch (Exception ex)
        {
            throw new OperationException(500, "backup_failed", "Failed writing backup snapshot to " + fullPath + ": " + ex.Message);
        }
    }

    private static List<ServerInventoryRow> CollectPreferenceServers(
        IClient client,
        IOptionsManager? optionsManager,
        List<string> warnings)
    {
        var names = new HashSet<string>(PreferencesHelpers.WellKnownServers, StringComparer.OrdinalIgnoreCase);

        try
        {
            int count = client.GetServerRecordCount();
            for (int i = 0; i < count; i++)
            {
                IServerRecord? rec = client.GetServerRecord(i);
                string name = (rec?.GetName() ?? string.Empty).Trim();
                if (name.Length > 0)
                {
                    names.Add(name);
                }
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not enumerate all server records: " + ex.Message);
        }

        var rows = new List<ServerInventoryRow>(names.Count);
        foreach (string name in names.OrderBy(n => n, StringComparer.OrdinalIgnoreCase))
        {
            bool blocked = PreferencesHelpers.IsReadBlockedServer(name);
            bool exists = false;
            int sectionCount = 0;
            bool readOnly = TryArePreferencesReadOnly(client, name);

            if (!blocked && optionsManager != null)
            {
                try
                {
                    exists = optionsManager.OptionsExist(name, string.Empty);
                    if (exists)
                    {
                        IOptionsReader? reader = optionsManager.GetOptionsReader(name, string.Empty);
                        DxpStrings? sections = reader?.GetSections(string.Empty);
                        sectionCount = sections?.GetCount() ?? 0;
                    }
                }
                catch
                {
                    // Treat inaccessible server roots as non-existent without failing the inventory.
                }
            }

            rows.Add(new ServerInventoryRow(name, exists, readOnly, blocked, sectionCount));
        }

        return rows;
    }

    private static (int Count, bool? BetaEnabled) ReadInternalSummary(IClient client, List<string> warnings)
    {
        IInternalOptions? opts = TryGetInternalOptions(client);
        if (opts == null)
        {
            return (0, null);
        }

        bool? beta = null;
        try { beta = opts.IsBetaFeaturesEnabled(); } catch { }

        int count = 0;
        if (opts is IInternalOptionsReader reader)
        {
            try
            {
                count = reader.GetOptions()?.GetCount() ?? 0;
            }
            catch (Exception ex)
            {
                warnings.Add("Could not count internal options: " + ex.Message);
            }
        }

        return (count, beta);
    }

    // =========================================================================
    // Typed Domain Readers
    // =========================================================================

    private static Dictionary<string, object?> ReadSystemTypedPreferences(UiThemeInfo theme, bool summaryOnly, List<string> warnings)
    {
        var map = new Dictionary<string, object?>(StringComparer.Ordinal);
        if (theme.Theme != null) map["ui_theme"] = theme.Theme;
        if (theme.ThemeName != null) map["ui_theme_name"] = theme.ThemeName;
        if (theme.PendingThemeName != null) map["ui_theme_pending_name"] = theme.PendingThemeName;

        IClientAPI_Interface? api = null;
        try { api = DXP.GlobalVars.ClientAPI; } catch { }
        if (api == null)
        {
            warnings.Add("DXP.GlobalVars.ClientAPI is unavailable.");
            return map;
        }

        TryPut(map, "restore_open_documents", () => api.GetPrefRestoreOpenDocuments());
        TryPut(map, "suppress_startup_screen", () => api.GetPrefSuppressStartupScreen());
        TryPut(map, "save_tools_layout", () => api.GetPrefSaveToolsLayout());
        TryPut(map, "path_in_title_bar", () => api.GetPrefPathInTitleBar());
        TryPut(map, "reload_documents_modified_outside", () => api.GetReloadDocumentsModifiedOutside().ToString());
        TryPut(map, "use_system_locale_language", () => api.GetUseSystemLocaleLanguage());

        if (!summaryOnly)
        {
            TryPut(map, "animated_panels", () => api.GetPrefAnimatedPanels());
            TryPut(map, "auto_transparency", () => api.GetPrefAutoTransparency());
            TryPut(map, "enable_connectivity_insight", () => api.GetPrefEnableConnectivityInsight());
            TryPut(map, "enable_document_insight", () => api.GetPrefEnableDocumentInsight());
            TryPut(map, "enable_hyperlink_insight", () => api.GetPrefEnableHyperlinkInsight());
            TryPut(map, "enable_project_insight", () => api.GetPrefEnableProjectInsight());
            TryPut(map, "enable_supply_chain_insight", () => api.GetPrefEnableSupplyChainInsight());
            TryPut(map, "middle_click_closes_document_tab", () => api.GetMiddleClickClosesDocumentTab());
            TryPut(map, "use_external_web_browser", () => api.GetUseExternalWebBrowser());
            TryPut(map, "use_localized_dialogs", () => api.GetUseLocalizedDialogs());
            TryPut(map, "use_localized_resources", () => api.GetUseLocalizedResources());
            TryPut(map, "folder_application_data", () => api.SpecialFolder_AltiumApplicationData());
            TryPut(map, "folder_local_application_data", () => api.SpecialFolder_AltiumLocalApplicationData());
            TryPut(map, "folder_extensions", () => api.SpecialFolder_AltiumExtensions());
            TryPut(map, "folder_system", () => api.SpecialFolder_AltiumSystem());
            TryPut(map, "folder_library", () => api.SpecialFolder_AltiumLibrary());
            TryPut(map, "folder_design_templates", () => api.SpecialFolder_DesignTemplates());
            TryPut(map, "folder_export_preferences", () => api.SpecialFolder_ExportPreferences());
            TryPut(map, "folder_my_designs", () => api.SpecialFolder_MyDesigns());
            TryPut(map, "registry_key_dxp", () => api.SpecialKey_SoftwareAltiumAppDXP());

            foreach (KeyValuePair<string, object?> extra in AltiumSdkCompat.ReadSystemPreferencesExtra(api))
            {
                map[extra.Key] = extra.Value;
            }
        }

        return map;
    }

    private static Dictionary<string, object?> ReadWorkspaceTypedPreferences(bool summaryOnly, List<string> warnings)
    {
        var map = new Dictionary<string, object?>(StringComparer.Ordinal);
        IDXPWorkSpace? dxpWs = null;
        try { dxpWs = DXP.GlobalVars.DXPWorkSpace; } catch { }

        IDXPWorkspacePreferences? dxpPrefs = null;
        try { dxpPrefs = dxpWs?.DM_Preferences() ?? DXP.GlobalVars.DXPWorkspacePreferences; } catch { }

        IWorkspace? ws = dxpWs as IWorkspace;
        IWorkspacePreferences? wsPrefs = null;
        try { wsPrefs = ws?.DM_Preferences(); } catch { }

        if (dxpPrefs == null && wsPrefs == null)
        {
            warnings.Add("Workspace preferences are unavailable.");
            return map;
        }

        if (dxpPrefs != null)
        {
            TryPut(map, "default_document_path", () => dxpPrefs.GetDefaultDocumentPath());
            TryPut(map, "template_path", () => dxpPrefs.GetTemplatePath());
            TryPut(map, "file_ownership_enabled", () => dxpPrefs.GetFileOwnership_Enabled());
            if (!summaryOnly)
            {
                TryPut(map, "file_ownership_enabled_output_dir", () => dxpPrefs.GetFileOwnership_EnabledOutputDirectory());
                TryPut(map, "file_ownership_warning_open", () => dxpPrefs.GetFileOwnership_WarningLevelOpen().ToString());
                TryPut(map, "file_ownership_warning_save", () => dxpPrefs.GetFileOwnership_WarningLevelSave().ToString());
                TryPut(map, "releases_temporary_folder", () => dxpPrefs.GetReleasesTemporaryFolder());
                TryPut(map, "releases_temporary_folder_cleanup", () => dxpPrefs.GetReleasesTemporaryFolderCleanUp());
            }
        }

        if (ws != null)
        {
            TryPut(map, "recovery_enabled", () => ws.DM_GetRecoveryIsEnabled());
            TryPut(map, "recovery_interval_minutes", () => ws.DM_GetRecoveryInterval());
        }

        if (wsPrefs != null)
        {
            TryPut(map, "cross_select_mode", () => wsPrefs.GetCrossSelectMode());
            TryPut(map, "use_left_right_selection", () => wsPrefs.GetUseLeftRightSelection());
            if (!summaryOnly)
            {
                TryPut(map, "default_library_path", () => wsPrefs.GetDefaultLibraryPath());
                TryPut(map, "default_recovery_path", () => wsPrefs.GetDefaultRecoveryPath());
                TryPut(map, "cross_select_components", () => wsPrefs.GetCrossSelectComponents());
                TryPut(map, "cross_select_nets", () => wsPrefs.GetCrossSelectNets());
                TryPut(map, "cross_select_pins", () => wsPrefs.GetCrossSelectPins());
                TryPut(map, "cross_select_zooming", () => wsPrefs.GetCrossSelectZooming());
                TryPut(map, "cross_select_masking", () => wsPrefs.GetCrossSelectMasking());
                TryPut(map, "cross_select_focus_documents", () => wsPrefs.GetCrossSelectFocusDocuments());
                TryPut(map, "cross_select_reposition", () => wsPrefs.GetCrossSelectReposition());
                TryPut(map, "template_source", () => wsPrefs.GetTemplateSource().ToString());
            }
        }

        return map;
    }

    private static Dictionary<string, object?> ReadSchematicTypedPreferences(bool summaryOnly, List<string> warnings)
    {
        var map = new Dictionary<string, object?>(StringComparer.Ordinal);
        ISch_Preferences? prefs = null;
        try { prefs = SCH.GlobalVars.SchServer?.GetState_SchPreferences(); } catch { }

        if (prefs == null)
        {
            warnings.Add("Schematic preferences are unavailable (SCH server not loaded).");
            return map;
        }

        TryPut(map, "default_unit", () => prefs.Get_DefaultUnit().ToString());
        TryPut(map, "default_unit_system", () => prefs.Get_DefaultUnitSystem().ToString());
        TryPut(map, "default_sheet_style", () => prefs.Get_DefaultSheetStyle().ToString());
        TryPut(map, "snap_to_hot_spot", () => prefs.Get_SnapToHotSpot());
        TryPut(map, "snap_to_center", () => prefs.Get_SnapToCenter());
        TryPut(map, "components_cut_wires", () => prefs.Get_ComponentsCutWires());
        TryPut(map, "auto_backup_time", () => prefs.Get_AutoBackupTime());
        TryPut(map, "undo_redo_stack_size", () => prefs.Get_UndoRedoStackSize());

        if (!summaryOnly)
        {
            TryPut(map, "default_template_file_name", () => prefs.Get_DefaultTemplateFileName());
            TryPut(map, "default_power_gnd_name", () => prefs.Get_DefaultPowerGndName());
            TryPut(map, "default_signal_gnd_name", () => prefs.Get_DefaultSignalGndName());
            TryPut(map, "default_earth_name", () => prefs.Get_DefaultEarthName());
            TryPut(map, "auto_backup_file_count", () => prefs.Get_AutoBackupFileCount());
            TryPut(map, "auto_pan_style", () => prefs.Get_AutoPanStyle().ToString());
            TryPut(map, "auto_zoom", () => prefs.Get_AutoZoom());
            TryPut(map, "always_drag", () => prefs.Get_AlwaysDrag());
            TryPut(map, "click_clears_selection", () => prefs.Get_ClickClearsSelection());
            TryPut(map, "convert_special_strings", () => prefs.Get_ConvertSpecialStrings());
            TryPut(map, "double_click_runs_inspector", () => prefs.Get_DoubleClickRunsInspector());
            TryPut(map, "maintain_orthogonal", () => prefs.Get_MaintainOrthogonal());
            TryPut(map, "optimize_polylines", () => prefs.Get_OptimizePolylines());
            TryPut(map, "hot_spot_grid_distance", () => prefs.Get_HotSpotGridDistance());
            TryPut(map, "visible_grid_style", () => prefs.Get_VisibleGridStyle().ToString());
            TryPut(map, "visible_grid_color", () => PreferencesHelpers.FormatBgrHex(prefs.Get_VisibleGridColor()));
            TryPut(map, "selection_color", () => PreferencesHelpers.FormatBgrHex(prefs.Get_SelectionColor()));
            TryPut(map, "wire_auto_junctions_size", () => prefs.Get_WireAutoJunctionsSize().ToString());
            TryPut(map, "wire_auto_junctions_color", () => PreferencesHelpers.FormatBgrHex(prefs.Get_WireAutoJunctionsColor()));
            TryPut(map, "bus_auto_junctions_size", () => prefs.Get_BusAutoJunctionsSize().ToString());
            TryPut(map, "bus_auto_junctions_color", () => PreferencesHelpers.FormatBgrHex(prefs.Get_BusAutoJunctionsColor()));
            TryPut(map, "show_pin_direction", () => prefs.Get_ShowPinDirection());
            TryPut(map, "single_slash_negation", () => prefs.Get_SingleSlashNegation());
            TryPut(map, "allow_device_sheet_editing", () => prefs.Get_AllowDeviceSheetEditing());
            TryPut(map, "watermark_device_sheet", () => prefs.Get_WatermarkDeviceSheet());
            TryPut(map, "watermark_read_only_sheet", () => prefs.Get_WatermarkReadOnlySheet());
        }

        return map;
    }

    private static Dictionary<string, object?> ReadPcbTypedPreferences(bool summaryOnly, List<string> warnings)
    {
        var map = new Dictionary<string, object?>(StringComparer.Ordinal);
        IPCB_ServerInterface? pcbServer = null;
        try { pcbServer = PCB.GlobalVars.PCBServer; } catch { }

        IPCB_SystemOptions? sysOpts = null;
        try { sysOpts = pcbServer?.GetState_SystemOptions(); } catch { }

        if (sysOpts == null)
        {
            warnings.Add("PCB system options are unavailable (PCB server not loaded).");
            return map;
        }

        TryPut(map, "do_online_drc", () => sysOpts.GetState_DoOnlineDRC());
        TryPut(map, "auto_pan", () => sysOpts.GetState_AutoPan());
        TryPut(map, "auto_necking", () => sysOpts.GetState_AutoNecking());
        TryPut(map, "component_lock_primitives", () => sysOpts.GetState_ComponentLockPrimitives());
        TryPut(map, "protect_locked_primitives", () => sysOpts.GetState_ProtectLockedPrimitives());
        TryPut(map, "loop_removal", () => sysOpts.GetState_LoopRemoval());
        TryPut(map, "polygon_repour", () => sysOpts.GetState_PolygonRepour().ToString());
        TryPut(map, "interactive_route_mode", () => sysOpts.GetState_InteractiveRouteMode().ToString());
        TryPut(map, "snap_to_centre", () => sysOpts.GetState_SnapToCentre());

        if (!summaryOnly)
        {
            TryPut(map, "auto_pan_mode", () => sysOpts.GetState_AutoPanMode().ToString());
            TryPut(map, "auto_pan_speed", () => sysOpts.GetState_AutoPanSpeed());
            TryPut(map, "auto_via", () => sysOpts.GetState_AutoVia());
            TryPut(map, "lock_pre_routes", () => sysOpts.GetState_LockPreRoutes());
            TryPut(map, "plow_through_polygons", () => sysOpts.GetState_PlowThroughPolygons());
            TryPut(map, "hugging_style", () => sysOpts.GetState_HuggingStyle().ToString());
            TryPut(map, "drag_mode", () => sysOpts.GetState_DragMode().ToString());
            TryPut(map, "delete_dead_ends", () => sysOpts.GetState_DeleteDeadEnds());
            TryPut(map, "click_clears_selection", () => sysOpts.GetState_ClickClearsSelection());
            TryPut(map, "double_click_runs_inspector", () => sysOpts.GetState_DoubleClickRunsInspector());
            TryPut(map, "display_special_strings", () => sysOpts.GetState_DisplaySpecialStrings());
            TryPut(map, "duplicate_designators_allowed", () => sysOpts.GetState_DuplicateDesignatorsAllowed());
            TryPut(map, "only_select_visible", () => sysOpts.GetState_OnlySelectVisible());
            TryPut(map, "rotation_step", () => sysOpts.GetState_RotationStep());
            TryPut(map, "miter_size", () => sysOpts.GetState_MiterSize());
            TryPut(map, "minimum_arc_size", () => sysOpts.GetState_MinimumArcSize());
            TryPut(map, "undo_redo_stack_size", () => sysOpts.GetState_UndoRedoStackSize());
            TryPut(map, "default_tt_font", () => sysOpts.GetState_DefaultTTFont());
            TryPut(map, "layer_name_display_mode", () => sysOpts.GetState_LayerNameDisplayMode().ToString());
            TryPut(map, "plane_draw_mode", () => sysOpts.GetState_PlaneDrawMode().ToString());
            TryPut(map, "single_layer_mode", () => sysOpts.GetState_SingleLayerMode());
            TryPut(map, "show_pad_nets", () => sysOpts.GetState_ShowPadNets());
            TryPut(map, "show_pad_numbers", () => sysOpts.GetState_ShowPadNumbers());
            TryPut(map, "show_via_nets", () => sysOpts.GetState_ShowViaNets());
            TryPut(map, "show_via_span", () => sysOpts.GetState_ShowViaSpan());
            TryPut(map, "use_smart_track_ends", () => sysOpts.GetState_UseSmartTrackEnds());
            TryPut(map, "use_transparent", () => sysOpts.GetState_UseTransparent());
            TryPut(map, "validate_on_load", () => sysOpts.GetState_ValidateOnLoad());
            TryPut(map, "highlight_color", () => PreferencesHelpers.FormatBgrHex(sysOpts.GetState_HighlightColor()));
            TryPut(map, "board_area_color", () => PreferencesHelpers.FormatBgrHex(sysOpts.GetState_BoardAreaColor()));

            IPCB_InteractiveRoutingOptions? routeOpts = null;
            try { routeOpts = pcbServer?.GetState_InteractiveRoutingOptions(); } catch { }
            if (routeOpts != null)
            {
                TryPut(map, "interactive_place_track_mode", () => routeOpts.GetState_PlaceTrackMode().ToString());
            }
        }

        return map;
    }

    private static Dictionary<string, object?>? ReadBoardTypedPreferences(string? boardPath, bool explicitRequest, List<string> warnings)
    {
        IPCB_ServerInterface? pcbServer = null;
        try { pcbServer = PCB.GlobalVars.PCBServer; } catch { }
        if (pcbServer == null)
        {
            if (explicitRequest) warnings.Add("PCB server is not loaded; no active board options available.");
            return null;
        }

        IPCB_Board? board = null;
        if (!string.IsNullOrWhiteSpace(boardPath))
        {
            if (!ReadOperations.TryNormalizeAbsolutePath(boardPath, out string normPath))
            {
                throw OperationException.BadInput("board_path must be an absolute path to an open .PcbDoc.");
            }

            try { board = pcbServer.GetPCBBoardByPath(normPath); } catch { }
            if (board == null)
            {
                warnings.Add("PCB document is not open: " + normPath);
                return null;
            }
        }
        else
        {
            try { board = pcbServer.GetCurrentPCBBoard(); } catch { }
            if (board == null)
            {
                if (explicitRequest) warnings.Add("No active .PcbDoc board is open.");
                return null;
            }
        }

        var map = new Dictionary<string, object?>(StringComparer.Ordinal);
        TryPut(map, "file_name", () => board.GetState_FileName());
        TryPut(map, "display_unit", () => board.GetState_DisplayUnit().ToString());
        TryPut(map, "snap_grid_unit", () => board.GetState_SnapGridUnit().ToString());
        TryPut(map, "snap_grid_size", () => board.GetState_SnapGridSize());
        TryPut(map, "snap_grid_size_x", () => board.GetState_SnapGridSizeX());
        TryPut(map, "snap_grid_size_y", () => board.GetState_SnapGridSizeY());
        TryPut(map, "component_grid_size", () => board.GetState_ComponentGridSize());
        TryPut(map, "track_grid_size", () => board.GetState_TrackGridSize());
        TryPut(map, "via_grid_size", () => board.GetState_ViaGridSize());
        TryPut(map, "visible_grid_unit", () => board.GetState_VisibleGridUnit().ToString());
        TryPut(map, "visible_grid_size", () => (double)board.GetState_VisibleGridSize());
        TryPut(map, "big_visible_grid_unit", () => board.GetState_BigVisibleGridUnit().ToString());
        TryPut(map, "big_visible_grid_size", () => (double)board.GetState_BigVisibleGridSize());
        TryPut(map, "draw_dot_grid", () => board.GetState_DrawDotGrid());
        TryPut(map, "automatic_split_planes", () => board.GetState_AutomaticSplitPlanes());
        TryPut(map, "designator_display_mode", () => board.GetState_DesignatorDisplayMode().ToString());
        TryPut(map, "power_plane_connect_style", () => board.GetState_PowerPlaneConnectStyle().ToString());
        TryPut(map, "tear_drop", () => board.GetState_TearDrop());
        TryPut(map, "view_config_is_3d", () => board.GetState_ViewConfigIs3D());
        TryPut(map, "view_config_display_special_strings", () => board.GetState_ViewConfigDisplaySpecialStrings());

        IPCB_BoardRoutingOptions? routingOpts = null;
        try { routingOpts = board.GetState_RoutingOptions(); } catch { }
        if (routingOpts != null)
        {
            TryPut(map, "routing_show_signal_layers_only", () => routingOpts.GetState_ShowSignalLayersOnly());
        }

        IPCB_ECOOptions? ecoOpts = null;
        try { ecoOpts = board.GetState_ECOOptions(); } catch { }
        if (ecoOpts != null)
        {
            TryPut(map, "eco_is_active", () => ecoOpts.GetState_ECOIsActive());
            TryPut(map, "eco_file_name", () => ecoOpts.GetState_ECOFileName());
        }

        IPCB_AdvancedPlacerOptions? placerOpts = null;
        try { placerOpts = board.GetState_PlacerOptions(); } catch { }
        if (placerOpts != null)
        {
            TryPut(map, "placer_use_advanced_place", () => placerOpts.GetState_PlaceUseAdvancedPlace());
            TryPut(map, "placer_use_grouping", () => placerOpts.GetState_PlaceUseGrouping());
            TryPut(map, "placer_use_layer_swap", () => placerOpts.GetState_PlaceUseLayerSwap());
            TryPut(map, "placer_use_rotation", () => placerOpts.GetState_PlaceUseRotation());
            TryPut(map, "placer_bypass_net1", () => placerOpts.GetState_PlaceByPassNet1());
            TryPut(map, "placer_bypass_net2", () => placerOpts.GetState_PlaceByPassNet2());
        }

        return map;
    }

    // =========================================================================
    // Low-Level SDK Wrappers & JSON Writers
    // =========================================================================

    private static IOptionsManager? TryGetOptionsManager(IClient client)
    {
        try { return client.GetOptionsManager(); } catch { return null; }
    }

    private static IInternalOptions? TryGetInternalOptions(IClient client)
    {
        try { return client.GetInternalOptions() ?? DXP.GlobalVars.InternalOptions; } catch { return null; }
    }

    private static bool TryArePreferencesReadOnly(IClient client, string server)
    {
        try { return client.ArePreferencesReadOnly(server, string.Empty); } catch { return false; }
    }

    private static bool TryValueExists(IOptionsReader reader, string section, string key)
    {
        try { return reader.ValueExists(section, key); } catch { return false; }
    }

    private static bool TryInternalOptionExists(IInternalOptions opts, string key)
    {
        try { return opts.OptionExists(key); } catch { return false; }
    }

    private static string ReadTypedServerValue(IOptionsReader reader, string section, string key, string valueType)
    {
        try
        {
            return valueType switch
            {
                "bool" => reader.ReadBoolean(section, key, false) ? "true" : "false",
                "int" => reader.ReadInteger(section, key, 0).ToString(CultureInfo.InvariantCulture),
                "double" => reader.ReadDouble(section, key, 0.0).ToString("R", CultureInfo.InvariantCulture),
                _ => reader.ReadString(section, key, string.Empty) ?? string.Empty,
            };
        }
        catch
        {
            try { return reader.ReadString(section, key, string.Empty) ?? string.Empty; } catch { return string.Empty; }
        }
    }

    private static string ReadTypedInternalValue(IInternalOptions opts, string key, string valueType)
    {
        try
        {
            return valueType switch
            {
                "bool" => opts.ReadBoolean(key) ? "true" : "false",
                "int" => opts.ReadInteger(key).ToString(CultureInfo.InvariantCulture),
                "double" => opts.ReadDouble(key).ToString("R", CultureInfo.InvariantCulture),
                _ => opts.ReadString(key) ?? string.Empty,
            };
        }
        catch
        {
            try { return opts.ReadString(key) ?? string.Empty; } catch { return string.Empty; }
        }
    }

    private static (string Current, string Default) ReadInternalOptionValues(IInternalOptionsReader reader, string name, string optionType)
    {
        try
        {
            return optionType switch
            {
                "bool" => (
                    reader.ReadBoolean(name) ? "true" : "false",
                    reader.ReadDefaultBoolean(name) ? "true" : "false"),
                "int" => (
                    reader.ReadInteger(name).ToString(CultureInfo.InvariantCulture),
                    reader.ReadDefaultInteger(name).ToString(CultureInfo.InvariantCulture)),
                "double" => (
                    reader.ReadDouble(name).ToString("R", CultureInfo.InvariantCulture),
                    reader.ReadDefaultDouble(name).ToString("R", CultureInfo.InvariantCulture)),
                _ => (
                    reader.ReadString(name) ?? string.Empty,
                    reader.ReadDefaultString(name) ?? string.Empty),
            };
        }
        catch
        {
            string cur = string.Empty;
            string def = string.Empty;
            try { cur = reader.ReadString(name) ?? string.Empty; } catch { }
            try { def = reader.ReadDefaultString(name) ?? string.Empty; } catch { }
            return (cur, def);
        }
    }

    private static void WriteServerTypedValue(IOptionsWriter writer, string section, string key, string valueType, object value)
    {
        switch (valueType)
        {
            case "bool":
                writer.WriteBoolean(section, key, (bool)value);
                break;
            case "int":
                writer.WriteInteger(section, key, (int)value);
                break;
            case "double":
                writer.WriteDouble(section, key, (double)value);
                break;
            default:
                writer.WriteString(section, key, (string)value);
                break;
        }
    }

    private static void WriteInternalTypedValue(IInternalOptions opts, string key, string valueType, object value)
    {
        switch (valueType)
        {
            case "bool":
                opts.WriteBoolean(key, (bool)value);
                break;
            case "int":
                opts.WriteInteger(key, (int)value);
                break;
            case "double":
                opts.WriteDouble(key, (double)value);
                break;
            default:
                opts.WriteString(key, (string)value);
                break;
        }
    }

    private static void TryPut<T>(Dictionary<string, object?> map, string key, Func<T> getter)
    {
        try
        {
            T value = getter();
            if (value != null)
            {
                map[key] = value;
            }
        }
        catch
        {
            // Skip individual unreadable properties without failing the snapshot.
        }
    }

    private static void WriteHeader(Utf8JsonWriter writer, string scope, UiThemeInfo theme)
    {
        writer.WriteString("type", "agent_monkey.preferences");
        writer.WriteString("version", "a0");
        writer.WriteString("source", "live");
        writer.WriteString("scope", scope);
        if (theme.Theme != null) writer.WriteString("ui_theme", theme.Theme);
        if (theme.ThemeName != null) writer.WriteString("ui_theme_name", theme.ThemeName);
        if (theme.PendingThemeName != null) writer.WriteString("ui_theme_pending_name", theme.PendingThemeName);
    }

    private static void WriteServersArray(Utf8JsonWriter writer, List<ServerInventoryRow> servers)
    {
        writer.WriteStartArray("servers");
        foreach (ServerInventoryRow s in servers)
        {
            writer.WriteStartObject();
            writer.WriteString("name", s.Name);
            writer.WriteBoolean("exists", s.Exists);
            writer.WriteBoolean("read_only", s.ReadOnly);
            writer.WriteBoolean("blocked", s.Blocked);
            writer.WriteNumber("section_count", s.SectionCount);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
    }

    private static void WriteScalarMap(Utf8JsonWriter writer, string propertyName, Dictionary<string, object?> map)
    {
        writer.WritePropertyName(propertyName);
        writer.WriteStartObject();
        foreach (KeyValuePair<string, object?> kv in map.OrderBy(k => k.Key, StringComparer.Ordinal))
        {
            if (kv.Value == null) continue;
            switch (kv.Value)
            {
                case bool b:
                    writer.WriteBoolean(kv.Key, b);
                    break;
                case int i:
                    writer.WriteNumber(kv.Key, i);
                    break;
                case long l:
                    writer.WriteNumber(kv.Key, l);
                    break;
                case double d when !double.IsNaN(d) && !double.IsInfinity(d):
                    writer.WriteNumber(kv.Key, d);
                    break;
                case float f when !float.IsNaN(f) && !float.IsInfinity(f):
                    writer.WriteNumber(kv.Key, f);
                    break;
                default:
                    writer.WriteString(kv.Key, Convert.ToString(kv.Value, CultureInfo.InvariantCulture) ?? string.Empty);
                    break;
            }
        }

        writer.WriteEndObject();
    }

    private static void WriteWarnings(Utf8JsonWriter writer, List<string> warnings)
    {
        writer.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            writer.WriteStringValue(w);
        }

        writer.WriteEndArray();
    }

    private static int? ReadOptionalInt(JsonElement input, string name)
    {
        if (input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Number && el.TryGetInt32(out int v))
        {
            return v;
        }

        return null;
    }

    private static int ClampLimit(int? requested, int defaultLimit)
    {
        int value = requested ?? defaultLimit;
        if (value < 1) return 1;
        if (value > MaxLimit) return MaxLimit;
        return value;
    }

    private static List<string> ReadOptionalStringArray(JsonElement input, string name)
    {
        var result = new List<string>();
        if (input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in el.EnumerateArray())
            {
                if (item.ValueKind == JsonValueKind.String)
                {
                    string s = (item.GetString() ?? string.Empty).Trim();
                    if (s.Length > 0) result.Add(s);
                }
            }
        }

        return result;
    }

    private sealed record ServerInventoryRow(string Name, bool Exists, bool ReadOnly, bool Blocked, int SectionCount);

    private sealed record EntryRow(string Section, string Key, string Value, bool Redacted);

    private sealed record InternalOptionRow(
        string Name,
        string OptionType,
        string Value,
        string DefaultValue,
        bool IsModified,
        bool Visible,
        string Description,
        bool Redacted);

    private sealed record StagedUpdate(
        string? Server,
        string? Section,
        string Key,
        string ValueType,
        object ParsedValue,
        bool Existed,
        string PreviousValue,
        string NewValue,
        bool Changed,
        bool RestartRequired);
}
