#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using Basic;
using PCBInterfaces;
using RT_ClientServerInterface;
using RT_PCB;

namespace AgentMonkey.Altium;

/// <summary>
/// PCB verification & design rule operations: manage_design_rules (full read/write across
/// all 69 TRuleKinds, priorities, per-layer overrides, clearance matrices, raw parameters,
/// and .RUL bulk import/export), manage_drc_options (Online/Batch DRC toggles),
/// run_drc (non-modal batch DRC), and get_unrouted (ratsnest airwires).
/// </summary>
internal static class PcbRulesAndDrc
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["manage_design_rules"] = (input, json) => ManageRules(client, input, json);
        operations["manage_drc_options"] = (input, json) => ManageDrcOptions(client, input, json);
        operations["run_drc"] = (input, json) => RunDrc(client, input, json);
        operations["get_unrouted"] = (input, json) => GetUnrouted(client, input, json);
    }

    // -----------------------------------------------------------------------
    // manage_design_rules
    // -----------------------------------------------------------------------

    private static void ManageRules(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        string action = ObjectEdits.Text(input, "action") ?? "list";
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units"));
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;
        bool includeRawParams = ObjectEdits.Flag(input, "include_raw_parameters") ?? false;

        LiveBoard live = LiveBoard.Require(client, path);
        var notes = new List<string>();
        List<IPCB_Rule> rules = ReadAllRules(live);

        if (action == "list")
        {
            HashSet<string>? kindsFilter = ReadStringSet(input, "rule_kinds", RuleNames.CanonicalRuleKind);
            bool enabledOnly = ObjectEdits.Flag(input, "enabled_only") ?? false;
            List<IPCB_Rule> filtered = rules
                .Where(r => (!enabledOnly || r.GetState_Enabled()) &&
                            (kindsFilter == null || kindsFilter.Contains(RuleNames.CanonicalRuleKind(r.GetState_RuleKind().ToString()))))
                .OrderBy(r => RuleNames.CanonicalRuleKind(r.GetState_RuleKind().ToString()), StringComparer.Ordinal)
                .ThenBy(r => r.Priority())
                .ToList();
            WriteRulesResult(json, live, action, dryRun, unit, filtered, notes, includeRawParams);
            return;
        }

        if (action == "export_rul")
        {
            string filePath = ReadOperations.RequireAbsolutePath(input, "file_path");
            List<IPCB_Rule> orderedExport = rules
                .OrderBy(r => RuleNames.CanonicalRuleKind(r.GetState_RuleKind().ToString()), StringComparer.Ordinal)
                .ThenBy(r => r.Priority())
                .ToList();
            if (dryRun)
            {
                notes.Add("Dry run: would export " + orderedExport.Count + " rules to " + SchEdit.Quote(filePath) + ".");
                WriteRulesResult(json, live, action, dryRun, unit, Array.Empty<IPCB_Rule>(), notes, includeRawParams, filePath);
                return;
            }

            string? dir = Path.GetDirectoryName(filePath);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            var lines = new List<string>(orderedExport.Count + 2)
            {
                "# Agent Monkey PCB Rules Bundle v1 (modal-free Altium pipe-parameter format)",
            };
            foreach (IPCB_Rule r in orderedExport)
            {
                string kindTok = RuleNames.CanonicalRuleKind(r.GetState_RuleKind().ToString());
                string raw = AltiumSdkCompat.TryExportRuleParameters(r) ?? string.Empty;
                Dictionary<string, string> map = RuleParameters.Parse(raw);
                map["AM_RULEKIND"] = kindTok;
                map["AM_PRIORITY"] = r.Priority().ToString(System.Globalization.CultureInfo.InvariantCulture);
                if (!map.ContainsKey("NAME") && !string.IsNullOrEmpty(r.GetState_Name()))
                {
                    map["NAME"] = r.GetState_Name()!;
                }

                lines.Add(RuleParameters.FormatBundleLine(map));
            }

            File.WriteAllLines(filePath, lines, System.Text.Encoding.UTF8);
            notes.Add("Exported " + orderedExport.Count + " rules to " + SchEdit.Quote(filePath) + " (modal-free UTF-8 bundle).");
            WriteRulesResult(json, live, action, dryRun, unit, Array.Empty<IPCB_Rule>(), notes, includeRawParams, filePath);
            return;
        }

        if (action == "import_rul")
        {
            string filePath = ReadOperations.RequireAbsolutePath(input, "file_path");
            if (!File.Exists(filePath))
            {
                throw OperationException.NotFound("file_not_found", "Rule file does not exist: " + SchEdit.Quote(filePath) + ".");
            }

            if (IsBinaryOleFile(filePath))
            {
                throw OperationException.BadInput("File " + SchEdit.Quote(filePath) + " is a binary OLE compound file (Altium GUI .RUL). import_rul reads Agent Monkey's modal-free UTF-8 |KEY=VALUE| rule bundle format produced by action=export_rul.");
            }

            string[] rawLines = File.ReadAllLines(filePath, System.Text.Encoding.UTF8);
            var parsedEntries = new List<(string Kind, string Name, string? Comment, string? Scope1, string? Scope2, int Priority, string CleanParams)>();
            var problems = new List<string>();
            int lineNo = 0;
            foreach (string rawLine in rawLines)
            {
                lineNo++;
                string trimmed = rawLine.Trim();
                if (trimmed.Length == 0 || trimmed.StartsWith('#')) continue;
                Dictionary<string, string> map = RuleParameters.ParseBundleLine(trimmed);
                string kindRaw = map.TryGetValue("AM_RULEKIND", out string? ak) ? ak : (map.TryGetValue("RULEKIND", out string? rk) ? rk : string.Empty);
                string kindCanonical = RuleNames.CanonicalRuleKind(kindRaw);
                if (kindCanonical.Length == 0 || !TryParseRuleKind(kindCanonical, out _))
                {
                    problems.Add("Line " + lineNo + ": unsupported or missing rule kind " + SchEdit.Quote(kindRaw) + ".");
                    continue;
                }

                string name = map.TryGetValue("NAME", out string? nm) ? nm.Trim() : string.Empty;
                string? comment = map.TryGetValue("COMMENT", out string? cm) ? cm : null;
                string? scope1 = map.TryGetValue("SCOPE1EXPRESSION", out string? s1) && (s1.IndexOf('\r') >= 0 || s1.IndexOf('\n') >= 0) ? s1 : null;
                string? scope2 = map.TryGetValue("SCOPE2EXPRESSION", out string? s2) && (s2.IndexOf('\r') >= 0 || s2.IndexOf('\n') >= 0) ? s2 : null;
                int prio = 0;
                if (map.TryGetValue("AM_PRIORITY", out string? ap) && int.TryParse(ap, out int p1) && p1 > 0) prio = p1;
                else if (map.TryGetValue("PRIORITY", out string? pp) && int.TryParse(pp, out int p2) && p2 > 0) prio = p2;

                var clean = new List<KeyValuePair<string, string>>();
                foreach (KeyValuePair<string, string> kv in map)
                {
                    if (kv.Key.Equals("AM_RULEKIND", StringComparison.OrdinalIgnoreCase) ||
                        kv.Key.Equals("AM_PRIORITY", StringComparison.OrdinalIgnoreCase) ||
                        kv.Key.Equals("UNIQUEID", StringComparison.OrdinalIgnoreCase) ||
                        kv.Key.Equals("SELECTION", StringComparison.OrdinalIgnoreCase) ||
                        kv.Key.Equals("INDEXFORSAVE", StringComparison.OrdinalIgnoreCase))
                    {
                        continue;
                    }

                    // Apply multi-line comments and scope expressions via direct setters so Import_FromParameters never sees raw CR/LF.
                    if ((kv.Key.Equals("COMMENT", StringComparison.OrdinalIgnoreCase) ||
                         kv.Key.Equals("SCOPE1EXPRESSION", StringComparison.OrdinalIgnoreCase) ||
                         kv.Key.Equals("SCOPE2EXPRESSION", StringComparison.OrdinalIgnoreCase)) &&
                        (kv.Value.IndexOf('\r') >= 0 || kv.Value.IndexOf('\n') >= 0))
                    {
                        continue;
                    }

                    clean.Add(kv);
                }

                parsedEntries.Add((kindCanonical, name, comment, scope1, scope2, prio, RuleParameters.Format(clean)));
            }

            if (problems.Count > 0) throw SchEdit.Refused(problems);
            if (parsedEntries.Count == 0)
            {
                throw OperationException.BadInput("Rule file " + SchEdit.Quote(filePath) + " contained no parseable rule entries.");
            }

            if (dryRun)
            {
                notes.Add("Dry run: would import " + parsedEntries.Count + " rules from " + SchEdit.Quote(filePath) + ".");
                WriteRulesResult(json, live, action, dryRun, unit, Array.Empty<IPCB_Rule>(), notes, includeRawParams, filePath);
                return;
            }

            int createdCount = 0;
            int updatedCount = 0;
            int failedCount = 0;
            live.Grouped(() =>
            {
                List<IPCB_Rule> currentRules = ReadAllRules(live);
                var importedByKind = new Dictionary<TRuleKind, Dictionary<IPCB_Rule, int>>();
                foreach (var entry in parsedEntries)
                {
                    TryParseRuleKind(entry.Kind, out TRuleKind kindEnum);
                    IPCB_Rule? existing = entry.Name.Length > 0
                        ? currentRules.FirstOrDefault(r => string.Equals(r.GetState_Name(), entry.Name, StringComparison.OrdinalIgnoreCase) && r.GetState_RuleKind() == kindEnum)
                        : null;
                    if (existing != null)
                    {
                        bool imported;
                        existing.BeginModify();
                        try
                        {
                            imported = AltiumSdkCompat.TryImportRuleParameters(existing, entry.CleanParams);
                            if (imported)
                            {
                                if (entry.Name.Length > 0) existing.SetState_Name(entry.Name);
                                if (entry.Comment != null) existing.SetState_Comment(entry.Comment);
                                if (entry.Scope1 != null) existing.SetState_Scope1Expression(entry.Scope1);
                                if (entry.Scope2 != null) existing.SetState_Scope2Expression(entry.Scope2);
                            }
                        }
                        finally
                        {
                            existing.EndModify();
                        }

                        if (!imported)
                        {
                            failedCount++;
                            notes.Add("Warning: Import_FromParameters failed for existing " + entry.Kind + " rule " + SchEdit.Quote(entry.Name) + ".");
                            continue;
                        }

                        updatedCount++;
                        if (!importedByKind.TryGetValue(kindEnum, out var mapByRule)) importedByKind[kindEnum] = mapByRule = new Dictionary<IPCB_Rule, int>();
                        mapByRule[existing] = entry.Priority;
                    }
                    else
                    {
                        IPCB_Rule createdRule = live.Server.PCBRuleFactory(kindEnum) ??
                            throw new OperationException(500, "create_failed", "Altium did not create a rule of kind " + kindEnum + ".");
                        live.Board.AddPCBObject(createdRule);
                        bool imported;
                        createdRule.BeginModify();
                        try
                        {
                            imported = AltiumSdkCompat.TryImportRuleParameters(createdRule, entry.CleanParams);
                            if (imported)
                            {
                                if (entry.Name.Length > 0) createdRule.SetState_Name(entry.Name);
                                if (entry.Comment != null) createdRule.SetState_Comment(entry.Comment);
                                if (entry.Scope1 != null) createdRule.SetState_Scope1Expression(entry.Scope1);
                                if (entry.Scope2 != null) createdRule.SetState_Scope2Expression(entry.Scope2);
                            }
                        }
                        finally
                        {
                            createdRule.EndModify();
                        }

                        if (!imported)
                        {
                            try
                            {
                                live.Board.RemovePCBObject(createdRule);
                                IPCB_Primitive obj = createdRule;
                                live.Server.DestroyPCBObject(ref obj);
                            }
                            catch
                            {
                            }

                            failedCount++;
                            notes.Add("Warning: Import_FromParameters failed for new " + entry.Kind + " rule " + SchEdit.Quote(entry.Name) + "; skipped.");
                            continue;
                        }

                        currentRules.Add(createdRule);
                        createdCount++;
                        if (!importedByKind.TryGetValue(kindEnum, out var mapByRule)) importedByKind[kindEnum] = mapByRule = new Dictionary<IPCB_Rule, int>();
                        mapByRule[createdRule] = entry.Priority;
                    }
                }

                foreach (KeyValuePair<TRuleKind, Dictionary<IPCB_Rule, int>> kv in importedByKind)
                {
                    List<IPCB_Rule> mergedOrder = MergeImportedPriorities(kv.Key, kv.Value, currentRules);
                    ApplyKindRuleOrder(live.Board, kv.Key, mergedOrder, currentRules);
                }
            });

            if (createdCount > 0 || updatedCount > 0)
            {
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
                notes.Add(OutsideUndoNote);
            }

            List<IPCB_Rule> after = ReadAllRules(live)
                .OrderBy(r => RuleNames.CanonicalRuleKind(r.GetState_RuleKind().ToString()), StringComparer.Ordinal)
                .ThenBy(r => r.Priority())
                .ToList();
            notes.Add("Imported rules from " + SchEdit.Quote(filePath) + " (created " + createdCount + ", updated " + updatedCount + (failedCount > 0 ? ", failed " + failedCount : string.Empty) + "; " + after.Count + " rules now on board).");
            WriteRulesResult(json, live, action, dryRun, unit, after, notes, includeRawParams, filePath);
            return;
        }

        if (action == "reorder")
        {
            string rkStr = RuleNames.CanonicalRuleKind(ObjectEdits.Text(input, "rule_kind"));
            if (rkStr.Length == 0 || !TryParseRuleKind(rkStr, out TRuleKind kindEnum))
            {
                throw OperationException.BadInput("rule_kind is required and must be a valid canonical rule kind when action=reorder.");
            }

            if (!input.TryGetProperty("rule_order", out JsonElement orderEl) || orderEl.ValueKind != JsonValueKind.Array || orderEl.GetArrayLength() == 0)
            {
                throw OperationException.BadInput("rule_order (non-empty array of rule names or ids) is required when action=reorder.");
            }

            List<IPCB_Rule> sameKind = rules
                .Where(r => r.GetState_RuleKind() == kindEnum)
                .OrderBy(r => r.Priority())
                .ToList();
            var ordered = new List<IPCB_Rule>();
            var seen = new HashSet<IPCB_Rule>();
            var problems = new List<string>();
            foreach (JsonElement item in orderEl.EnumerateArray())
            {
                string key = item.ValueKind == JsonValueKind.String ? (item.GetString() ?? string.Empty).Trim() : string.Empty;
                IPCB_Rule? match = FindRule(sameKind, key);
                if (match == null)
                {
                    problems.Add("No " + rkStr + " rule matches " + SchEdit.Quote(key) + ".");
                }
                else if (seen.Add(match))
                {
                    ordered.Add(match);
                }
            }

            if (problems.Count > 0)
            {
                throw SchEdit.Refused(problems);
            }

            // Append any remaining rules of the same kind in their existing relative order.
            foreach (IPCB_Rule r in sameKind)
            {
                if (seen.Add(r)) ordered.Add(r);
            }

            if (!dryRun)
            {
                live.Grouped(() => ApplyKindRuleOrder(live.Board, kindEnum, ordered, sameKind));
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
                notes.Add("Reordered " + ordered.Count + " " + rkStr + " rules.");
                notes.Add(OutsideUndoNote);
            }
            else
            {
                notes.Add("Dry run: would reorder " + ordered.Count + " " + rkStr + " rules.");
            }

            List<IPCB_Rule> refreshed = ReadAllRules(live)
                .Where(r => r.GetState_RuleKind() == kindEnum)
                .OrderBy(r => r.Priority())
                .ToList();
            WriteRulesResult(json, live, action, dryRun, unit, refreshed, notes, includeRawParams);
            return;
        }

        if (action == "delete")
        {
            string target = ObjectEdits.Text(input, "target") ?? string.Empty;
            if (target.Length == 0)
            {
                throw OperationException.BadInput("target (rule id or name) is required when action=delete.");
            }

            IPCB_Rule found = FindRule(rules, target) ??
                throw OperationException.NotFound("rule_not_found", "No PCB design rule matches " + SchEdit.Quote(target) + ".");
            string ruleName = found.GetState_Name() ?? string.Empty;
            // Snapshot rule data BEFORE removing from the board so we never read a destroyed COM object.
            var deleteNotes = new List<string>
            {
                dryRun
                    ? "Dry run: would delete rule " + SchEdit.Quote(ruleName) + "."
                    : "Deleted rule " + SchEdit.Quote(ruleName) + ".",
            };
            if (!dryRun)
            {
                deleteNotes.Add(OutsideUndoNote);
            }

            byte[] preDeletePayload = SnapshotRulesResult(live, action, dryRun, unit, new[] { found }, deleteNotes, includeRawParams);
            if (!dryRun)
            {
                live.Grouped(() => live.Board.RemovePCBObject(found));
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
            }

            json.WriteRawValue(preDeletePayload, skipInputValidation: true);
            return;
        }

        if (!input.TryGetProperty("rule", out JsonElement spec) || spec.ValueKind != JsonValueKind.Object)
        {
            throw OperationException.BadInput("rule object is required when action=" + action + ".");
        }

        IPCB_Rule? existingForUpdate = null;
        if (action == "update")
        {
            string lookup = ObjectEdits.Text(spec, "id") ?? ObjectEdits.Text(input, "target") ?? ObjectEdits.Text(spec, "name") ?? string.Empty;
            if (lookup.Length == 0)
            {
                throw OperationException.BadInput("Specify rule.id, target, or rule.name when action=update.");
            }

            existingForUpdate = FindRule(rules, lookup) ??
                throw OperationException.NotFound("rule_not_found", "No PCB design rule matches " + SchEdit.Quote(lookup) + ".");
        }

        var specProblems = new List<string>();
        ValidateRuleSpec(live, spec, action, rules, existingForUpdate, unit, specProblems);
        if (specProblems.Count > 0)
        {
            throw SchEdit.Refused(specProblems);
        }

        int? requestedPriority = ReadPriority(spec);

        if (action == "create")
        {
            string ruleKindStr = RuleNames.CanonicalRuleKind(ObjectEdits.Text(spec, "rule_kind"));
            if (!TryParseRuleKind(ruleKindStr, out TRuleKind kindEnum))
            {
                throw OperationException.BadInput("Unsupported rule_kind: " + SchEdit.Quote(ruleKindStr) + ".");
            }

            if (dryRun)
            {
                notes.Add("Dry run: would create " + ruleKindStr + " rule " + SchEdit.Quote(ObjectEdits.Text(spec, "name") ?? string.Empty) + ".");
                WriteRulesResult(json, live, action, dryRun, unit, Array.Empty<IPCB_Rule>(), notes, includeRawParams);
                return;
            }

            IPCB_Rule created = null!;
            live.Grouped(() =>
            {
                created = live.Server.PCBRuleFactory(kindEnum) ??
                    throw new OperationException(500, "create_failed", "Altium did not create a rule of kind " + kindEnum + ".");
                created.SetState_Board(live.Board);
                try
                {
                    PcbRuleCodecs.Apply(live, created, spec, unit, notes);
                }
                catch
                {
                    try
                    {
                        IPCB_Primitive obj = created;
                        live.Server.DestroyPCBObject(ref obj);
                    }
                    catch
                    {
                    }

                    throw;
                }

                live.Board.AddPCBObject(created);
                if (requestedPriority.HasValue)
                {
                    PlaceRuleAtPriority(live, created, requestedPriority.Value);
                }
                else
                {
                    AltiumSdkCompat.TrySortRulesByPriority(live.Board, kindEnum);
                }
            });
            live.Board.ViewManager_FullUpdate();
            client.GetDocumentByPath(live.Path)?.SetModified(true);
            notes.Add("Created rule " + SchEdit.Quote(created.GetState_Name() ?? string.Empty) + ".");
            notes.Add(OutsideUndoNote);
            WriteRulesResult(json, live, action, dryRun, unit, new[] { created }, notes, includeRawParams);
            return;
        }

        if (action == "update")
        {
            IPCB_Rule existing = existingForUpdate!;
            if (!dryRun)
            {
                live.Grouped(() =>
                {
                    existing.BeginModify();
                    try
                    {
                        PcbRuleCodecs.Apply(live, existing, spec, unit, notes);
                    }
                    finally
                    {
                        existing.EndModify();
                    }

                    if (requestedPriority.HasValue)
                    {
                        PlaceRuleAtPriority(live, existing, requestedPriority.Value);
                    }
                });
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
                notes.Add("Updated rule " + SchEdit.Quote(existing.GetState_Name() ?? string.Empty) + ".");
                notes.Add(OutsideUndoNote);
            }
            else
            {
                notes.Add("Dry run: would update rule " + SchEdit.Quote(existing.GetState_Name() ?? string.Empty) + ".");
            }

            WriteRulesResult(json, live, action, dryRun, unit, new[] { existing }, notes, includeRawParams);
            return;
        }

        throw OperationException.BadInput("Unknown action " + SchEdit.Quote(action) + "; use list, create, update, delete, reorder, export_rul, or import_rul.");
    }

    private const string OutsideUndoNote = "Altium PCB:Undo does not revert IPCB_Rule changes; use dry_run/export_rul before bulk edits or close without saving to discard.";

    private const string DrcOptionsOutsideUndoNote = "PCB DRC options are outside Altium PCB:Undo; close without saving to discard.";

    private static void ValidateRuleSpec(
        LiveBoard live,
        JsonElement spec,
        string action,
        List<IPCB_Rule> existingRules,
        IPCB_Rule? existing,
        LengthUnit unit,
        List<string> problems)
    {
        TRuleKind? targetKind = null;
        if (action == "create")
        {
            string name = ObjectEdits.Text(spec, "name") ?? string.Empty;
            if (string.IsNullOrWhiteSpace(name))
            {
                problems.Add("rule.name is required when creating a rule.");
            }
            else if (existingRules.Any(r => string.Equals(r.GetState_Name(), name, StringComparison.OrdinalIgnoreCase)))
            {
                problems.Add("A rule named " + SchEdit.Quote(name) + " already exists on this board.");
            }

            string rk = RuleNames.CanonicalRuleKind(ObjectEdits.Text(spec, "rule_kind"));
            if (rk.Length == 0 || !TryParseRuleKind(rk, out TRuleKind parsedKind))
            {
                problems.Add("rule.rule_kind is required and must be a supported canonical rule kind (e.g. CLEARANCE, WIDTH, ROUTING_VIA_STYLE, DIFFERENTIAL_PAIRS_ROUTING, POWER_PLANE_CLEARANCE).");
            }
            else
            {
                targetKind = parsedKind;
            }
        }
        else if (existing != null)
        {
            targetKind = existing.GetState_RuleKind();
            if (ObjectEdits.Text(spec, "rule_kind") is string rkRaw)
            {
                string rk = RuleNames.CanonicalRuleKind(rkRaw);
                if (rk.Length == 0 || !TryParseRuleKind(rk, out TRuleKind parsedKind))
                {
                    problems.Add("rule.rule_kind " + SchEdit.Quote(rkRaw) + " is not a supported canonical rule kind.");
                }
                else if (parsedKind != existing.GetState_RuleKind())
                {
                    problems.Add("Cannot change rule_kind of an existing rule from " + RuleNames.CanonicalRuleKind(existing.GetState_RuleKind().ToString()) + " to " + rk + "; delete and recreate instead.");
                }
            }

            if (ObjectEdits.Text(spec, "name") is string rawRenamed)
            {
                string renamed = rawRenamed.Trim();
                if (renamed.Length == 0)
                {
                    problems.Add("rule.name cannot be empty or whitespace.");
                }
                else if (existingRules.Any(r => !ReferenceEquals(r, existing) && string.Equals(r.GetState_Name(), renamed, StringComparison.OrdinalIgnoreCase)))
                {
                    problems.Add("Another rule is already named " + SchEdit.Quote(renamed) + ".");
                }
            }
        }

        if (ObjectEdits.Text(spec, "net_scope") is string ns && (string.IsNullOrWhiteSpace(ns) || !TryParseNetScope(ns, out _)))
        {
            problems.Add("rule.net_scope " + SchEdit.Quote(ns) + " is not valid; use DIFFERENT_NETS_ONLY, SAME_NET_ONLY, ANY_NET, DIFFERENT_DIFF_PAIRS_ONLY, or SAME_DIFF_PAIR_ONLY.");
        }

        if (ObjectEdits.Text(spec, "layer_kind") is string lk && (string.IsNullOrWhiteSpace(lk) || !PcbRuleCodecs.TryParseRuleLayerKind(lk, out _)))
        {
            problems.Add("rule.layer_kind " + SchEdit.Quote(lk) + " is not valid; use SAME_LAYER or ADJACENT_LAYER.");
        }

        if (spec.TryGetProperty("priority", out JsonElement prioEl) && prioEl.ValueKind == JsonValueKind.Number)
        {
            if (!prioEl.TryGetInt32(out int p) || p < 1 || p > ushort.MaxValue)
            {
                problems.Add("rule.priority must be an integer between 1 and 65535.");
            }
        }

        // Check raw_parameters NAME collision and scope expression validity when not overridden by explicit spec fields.
        Dictionary<string, string>? rawPatch = spec.TryGetProperty("raw_parameters", out JsonElement rpEl) && rpEl.ValueKind == JsonValueKind.Object
            ? PcbRuleCodecs.ReadRawParametersPatch(rpEl)
            : null;
        if (rawPatch != null && string.IsNullOrWhiteSpace(ObjectEdits.Text(spec, "name")) &&
            rawPatch.TryGetValue("NAME", out string? rawName) && !string.IsNullOrWhiteSpace(rawName))
        {
            if (existingRules.Any(r => !ReferenceEquals(r, existing) && string.Equals(r.GetState_Name(), rawName.Trim(), StringComparison.OrdinalIgnoreCase)))
            {
                problems.Add("raw_parameters NAME " + SchEdit.Quote(rawName) + " collides with an existing rule on this board.");
            }
        }

        // Validate scope1 / scope2 expressions using Altium's live query parser before mutating.
        IPCB_Rule? scopeChecker = existing ?? existingRules.FirstOrDefault();
        if (scopeChecker != null)
        {
            string? effectiveS1 = ObjectEdits.Text(spec, "scope1") ?? (rawPatch != null && rawPatch.TryGetValue("SCOPE1EXPRESSION", out string? rs1) ? rs1 : null);
            if (effectiveS1 is string s1 && !string.IsNullOrWhiteSpace(s1) &&
                AltiumSdkCompat.TryCheckRuleScopeExpression(scopeChecker, s1) == false)
            {
                problems.Add("rule.scope1 query expression is invalid according to Altium: " + SchEdit.Quote(s1) + ".");
            }

            string? effectiveS2 = ObjectEdits.Text(spec, "scope2") ?? (rawPatch != null && rawPatch.TryGetValue("SCOPE2EXPRESSION", out string? rs2) ? rs2 : null);
            if (effectiveS2 is string s2 && !string.IsNullOrWhiteSpace(s2) &&
                AltiumSdkCompat.TryCheckRuleScopeExpression(scopeChecker, s2) == false)
            {
                problems.Add("rule.scope2 query expression is invalid according to Altium: " + SchEdit.Quote(s2) + ".");
            }
        }

        if (ObjectEdits.Number(spec, "clearance") is double cl && (!double.IsFinite(cl) || cl < 0))
        {
            problems.Add("rule.clearance must be a non-negative finite number.");
        }

        problems.AddRange(RuleNames.ValidateOrderedBounds("width", ObjectEdits.Number(spec, "min_width"), ObjectEdits.Number(spec, "preferred_width"), ObjectEdits.Number(spec, "max_width")));
        problems.AddRange(RuleNames.ValidateOrderedBounds("hole", ObjectEdits.Number(spec, "min_hole"), ObjectEdits.Number(spec, "preferred_hole"), ObjectEdits.Number(spec, "max_hole")));
        problems.AddRange(RuleNames.ValidateOrderedBounds("diameter", ObjectEdits.Number(spec, "min_diameter"), ObjectEdits.Number(spec, "preferred_diameter"), ObjectEdits.Number(spec, "max_diameter")));
        problems.AddRange(RuleNames.ValidateOrderedBounds("gap", ObjectEdits.Number(spec, "min_gap"), ObjectEdits.Number(spec, "preferred_gap"), ObjectEdits.Number(spec, "max_gap")));

        PcbRuleCodecs.ValidateSpec(live, spec, targetKind, existing, unit, problems);
    }

    private static int? ReadPriority(JsonElement spec)
    {
        if (spec.TryGetProperty("priority", out JsonElement el) && el.ValueKind == JsonValueKind.Number && el.TryGetInt32(out int p))
        {
            return p;
        }

        return null;
    }

    private static bool IsBinaryOleFile(string filePath)
    {
        try
        {
            using FileStream fs = File.OpenRead(filePath);
            byte[] header = new byte[8];
            int read = fs.Read(header, 0, header.Length);
            return read >= 8 &&
                header[0] == 0xD0 && header[1] == 0xCF && header[2] == 0x11 && header[3] == 0xE0 &&
                header[4] == 0xA1 && header[5] == 0xB1 && header[6] == 0x1A && header[7] == 0xE1;
        }
        catch
        {
            return false;
        }
    }

    /// <summary>
    /// Merges imported rules with untouched existing board rules of the same kind without clobbering
    /// untouched priorities: imported rules with explicit priorities are inserted at their requested
    /// 1-based slots, while imported rules without a priority keep their position after existing rules.
    /// </summary>
    private static List<IPCB_Rule> MergeImportedPriorities(
        TRuleKind kind,
        Dictionary<IPCB_Rule, int> importedPriorities,
        List<IPCB_Rule> allRules)
    {
        List<IPCB_Rule> untouched = allRules
            .Where(r => r.GetState_RuleKind() == kind && !importedPriorities.ContainsKey(r))
            .OrderBy(r => r.Priority())
            .ToList();

        var withPriority = importedPriorities
            .Where(kv => kv.Value > 0)
            .OrderBy(kv => kv.Value)
            .ToList();
        var withoutPriority = importedPriorities
            .Where(kv => kv.Value <= 0)
            .Select(kv => kv.Key)
            .ToList();

        var merged = new List<IPCB_Rule>(untouched);
        int lastPriority = -1;
        int tieOffset = 0;
        foreach (KeyValuePair<IPCB_Rule, int> kv in withPriority)
        {
            if (kv.Value == lastPriority)
            {
                tieOffset++;
            }
            else
            {
                lastPriority = kv.Value;
                tieOffset = 0;
            }

            int idx = Math.Clamp((kv.Value - 1) + tieOffset, 0, merged.Count);
            merged.Insert(idx, kv.Key);
        }

        merged.AddRange(withoutPriority);
        return merged;
    }

    /// <summary>
    /// Places <paramref name="target"/> at 1-based <paramref name="requestedPriority"/> among all
    /// rules of its <see cref="TRuleKind"/> by assigning contiguous 1..N priorities across the kind
    /// before sorting, so tie-breaking never leaves an older rule ahead of a newly prioritized rule.
    /// </summary>
    private static void PlaceRuleAtPriority(LiveBoard live, IPCB_Rule target, int requestedPriority)
    {
        TRuleKind kind = target.GetState_RuleKind();
        string targetId = BoardObjects.IdOf(target);
        List<IPCB_Rule> sameKind = ReadAllRules(live)
            .Where(r => r.GetState_RuleKind() == kind &&
                        !ReferenceEquals(r, target) &&
                        (targetId.Length == 0 || !string.Equals(BoardObjects.IdOf(r), targetId, StringComparison.OrdinalIgnoreCase)))
            .OrderBy(r => r.Priority())
            .ToList();
        int insertAt = Math.Clamp(requestedPriority - 1, 0, sameKind.Count);
        sameKind.Insert(insertAt, target);
        ApplyKindRuleOrder(live.Board, kind, sameKind, sameKind);
    }

    private static void ApplyKindRuleOrder(IPCB_Board board, TRuleKind kind, List<IPCB_Rule> priorityOrdered, List<IPCB_Rule> allRules)
    {
        var seen = new HashSet<IPCB_Rule>();
        var full = new List<IPCB_Rule>();
        foreach (IPCB_Rule r in priorityOrdered)
        {
            if (seen.Add(r)) full.Add(r);
        }

        foreach (IPCB_Rule r in allRules.Where(r => r.GetState_RuleKind() == kind).OrderBy(r => r.Priority()))
        {
            if (seen.Add(r)) full.Add(r);
        }

        for (int i = 0; i < full.Count; i++)
        {
            IPCB_Rule r = full[i];
            r.BeginModify();
            try
            {
                AltiumSdkCompat.TrySetRulePriority(board, r, (ushort)(i + 1), sortAfter: false);
            }
            finally
            {
                r.EndModify();
            }
        }

        AltiumSdkCompat.TrySortRulesByPriority(board, kind);
    }

    private static byte[] SnapshotRulesResult(
        LiveBoard live,
        string action,
        bool dryRun,
        LengthUnit unit,
        IEnumerable<IPCB_Rule> rules,
        List<string> notes,
        bool includeRawParams)
    {
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms))
        {
            WriteRulesResult(w, live, action, dryRun, unit, rules, notes, includeRawParams);
        }

        return ms.ToArray();
    }

    private static void WriteRulesResult(
        Utf8JsonWriter json,
        LiveBoard live,
        string action,
        bool dryRun,
        LengthUnit unit,
        IEnumerable<IPCB_Rule> rules,
        List<string> notes,
        bool includeRawParams,
        string? filePath = null)
    {
        TV7_Layer topLayer = live.LayerFromToken("TOP");
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.design_rules");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", live.Path);
        json.WriteString("action", action);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteString("units", Lengths.Name(unit));
        if (!string.IsNullOrEmpty(filePath))
        {
            json.WriteString("file_path", filePath);
        }

        json.WriteStartArray("rules");
        foreach (IPCB_Rule rule in rules)
        {
            json.WriteStartObject();
            json.WriteString("id", BoardObjects.IdOf(rule));
            json.WriteString("name", rule.GetState_Name() ?? string.Empty);
            json.WriteString("rule_kind", RuleNames.CanonicalRuleKind(rule.GetState_RuleKind().ToString()));
            json.WriteString("scope1", rule.GetState_Scope1Expression() ?? string.Empty);
            json.WriteString("scope2", rule.GetState_Scope2Expression() ?? string.Empty);
            json.WriteNumber("priority", rule.Priority());
            json.WriteBoolean("enabled", rule.GetState_Enabled());
            json.WriteBoolean("drc_enabled", rule.GetState_DRCEnabled());
            json.WriteString("comment", rule.GetState_Comment() ?? string.Empty);
            json.WriteString("net_scope", RuleNames.CanonicalNetScope(rule.GetState_NetScope().ToString()));
            json.WriteString("layer_kind", RuleNames.CanonicalRuleLayerKind(rule.GetState_LayerKind().ToString()));
            json.WriteBoolean("defined_by_logical_document", rule.GetState_DefinedByLogicalDocument());
            json.WriteString("summary", rule.GetState_ShortDescriptorString() ?? rule.GetState_DescriptorString() ?? string.Empty);

            PcbRuleCodecs.WriteRuleFields(json, live, rule, topLayer, unit, includeRawParams);

            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteStartArray("notes");
        foreach (string n in notes) json.WriteStringValue(n);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // manage_drc_options
    // -----------------------------------------------------------------------

    private static void ManageDrcOptions(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        string action = ObjectEdits.Text(input, "action") ?? "get";
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        LiveBoard live = LiveBoard.Require(client, path);
        if (live.Board is not IPCB_Board2 board2)
        {
            throw new OperationException(501, "drc_options_unavailable", "This Altium build does not expose IPCB_Board2.GetState_DesignRuleCheckerOptions.");
        }

        IPCB_DesignRuleCheckerOptions opts = board2.GetState_DesignRuleCheckerOptions() ??
            throw new OperationException(500, "drc_options_null", "Altium returned null for DesignRuleCheckerOptions.");

        var notes = new List<string>();
        if (action == "get")
        {
            WriteDrcOptionsResult(json, live, action, dryRun, opts, notes);
            return;
        }

        if (action != "update")
        {
            throw OperationException.BadInput("Unknown action " + SchEdit.Quote(action) + "; use get or update.");
        }

        var problems = new List<string>();
        HashSet<TRuleKind>? batchReplace = ParseRuleKindArray(input, "batch_rules", problems);
        HashSet<TRuleKind>? batchEnable = ParseRuleKindArray(input, "enable_batch_rules", problems);
        HashSet<TRuleKind>? batchDisable = ParseRuleKindArray(input, "disable_batch_rules", problems);
        HashSet<TRuleKind>? onlineReplace = ParseRuleKindArray(input, "online_rules", problems);
        HashSet<TRuleKind>? onlineEnable = ParseRuleKindArray(input, "enable_online_rules", problems);
        HashSet<TRuleKind>? onlineDisable = ParseRuleKindArray(input, "disable_online_rules", problems);

        int? maxViolationCount = null;
        if (input.TryGetProperty("max_violation_count", out JsonElement mvcEl))
        {
            if (mvcEl.ValueKind != JsonValueKind.Number || !mvcEl.TryGetInt32(out int mvc) || mvc < 1)
            {
                problems.Add("max_violation_count must be an integer >= 1.");
            }
            else
            {
                maxViolationCount = mvc;
            }
        }

        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        bool? verifyShortingCopper = ObjectEdits.Flag(input, "verify_shorting_copper");
        bool? internalPlaneWarnings = ObjectEdits.Flag(input, "internal_plane_warnings");
        bool? doSubNetDetails = ObjectEdits.Flag(input, "do_sub_net_details");
        bool? includePcbHealth = ObjectEdits.Flag(input, "include_pcb_health");
        bool hasAnyChange = batchReplace != null || batchEnable != null || batchDisable != null ||
            onlineReplace != null || onlineEnable != null || onlineDisable != null ||
            maxViolationCount.HasValue || verifyShortingCopper.HasValue || internalPlaneWarnings.HasValue ||
            doSubNetDetails.HasValue || includePcbHealth.HasValue;

        if (!hasAnyChange)
        {
            notes.Add("No DRC option changes specified.");
        }
        else if (!dryRun)
        {
            if (batchReplace != null || batchEnable != null || batchDisable != null)
            {
                HashSet<TRuleKind> current = batchReplace ?? ReadRuleSet(opts.GetState_RuleSetToCheck());
                if (batchEnable != null) current.UnionWith(batchEnable);
                if (batchDisable != null) current.ExceptWith(batchDisable);
                TRuleSet nextBatch = BuildRuleSet(current);
                opts.SetState_RuleSetToCheck(ref nextBatch);
            }

            if (onlineReplace != null || onlineEnable != null || onlineDisable != null)
            {
                HashSet<TRuleKind> current = onlineReplace ?? ReadRuleSet(opts.GetState_OnLineRuleSetToCheck());
                if (onlineEnable != null) current.UnionWith(onlineEnable);
                if (onlineDisable != null) current.ExceptWith(onlineDisable);
                TRuleSet nextOnline = BuildRuleSet(current);
                opts.SetState_OnLineRuleSetToCheck(ref nextOnline);
            }

            if (maxViolationCount is int mvcVal) opts.SetState_MaxViolationCount(mvcVal);
            if (verifyShortingCopper is bool vsc) opts.SetState_VerifyShortingCopper(vsc);
            if (internalPlaneWarnings is bool ipw) opts.SetState_InternalPlaneWarnings(ipw);
            if (doSubNetDetails is bool dsnd) opts.SetState_DoSubNetDetails(dsnd);
            if (includePcbHealth is bool iph) opts.SetState_IncludePCBHealth(iph);

            client.GetDocumentByPath(live.Path)?.SetModified(true);
            notes.Add("Updated PCB Design Rule Checker options.");
            notes.Add(DrcOptionsOutsideUndoNote);
        }
        else
        {
            notes.Add("Dry run: would update PCB Design Rule Checker options.");
        }

        WriteDrcOptionsResult(json, live, action, dryRun, opts, notes);
    }

    private static void WriteDrcOptionsResult(
        Utf8JsonWriter json,
        LiveBoard live,
        string action,
        bool dryRun,
        IPCB_DesignRuleCheckerOptions opts,
        List<string> notes)
    {
        List<string> batch = ReadRuleSet(opts.GetState_RuleSetToCheck())
            .Select(r => RuleNames.CanonicalRuleKind(r.ToString()))
            .OrderBy(x => x, StringComparer.Ordinal)
            .ToList();
        List<string> online = ReadRuleSet(opts.GetState_OnLineRuleSetToCheck())
            .Select(r => RuleNames.CanonicalRuleKind(r.ToString()))
            .OrderBy(x => x, StringComparer.Ordinal)
            .ToList();

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.drc_options");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", live.Path);
        json.WriteString("action", action);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteStartObject("options");
        json.WriteStartArray("batch_rules");
        foreach (string rk in batch) json.WriteStringValue(rk);
        json.WriteEndArray();
        json.WriteStartArray("online_rules");
        foreach (string rk in online) json.WriteStringValue(rk);
        json.WriteEndArray();
        json.WriteNumber("max_violation_count", opts.GetState_MaxViolationCount());
        json.WriteBoolean("verify_shorting_copper", opts.GetState_VerifyShortingCopper());
        json.WriteBoolean("internal_plane_warnings", opts.GetState_InternalPlaneWarnings());
        json.WriteBoolean("do_sub_net_details", opts.GetState_DoSubNetDetails());
        json.WriteBoolean("include_pcb_health", opts.GetState_IncludePCBHealth());
        json.WriteBoolean("make_drc_file", opts.GetState_DoMakeDRCFile());
        json.WriteBoolean("make_drc_error_list", opts.GetState_DoMakeDRCErrorList());
        json.WriteEndObject();
        json.WriteStartArray("notes");
        foreach (string n in notes) json.WriteStringValue(n);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static HashSet<TRuleKind>? ParseRuleKindArray(JsonElement input, string field, List<string> problems)
    {
        if (!input.TryGetProperty(field, out JsonElement el) || el.ValueKind != JsonValueKind.Array)
        {
            return null;
        }

        var set = new HashSet<TRuleKind>();
        foreach (JsonElement item in el.EnumerateArray())
        {
            string raw = item.ValueKind == JsonValueKind.String ? (item.GetString() ?? string.Empty) : string.Empty;
            string canonical = RuleNames.CanonicalRuleKind(raw);
            if (!TryParseRuleKind(canonical, out TRuleKind rk))
            {
                problems.Add("Unknown rule kind in " + field + ": " + SchEdit.Quote(raw) + ".");
            }
            else
            {
                set.Add(rk);
            }
        }

        return set;
    }

    private static HashSet<TRuleKind> ReadRuleSet(TRuleSet rs)
    {
        var set = new HashSet<TRuleKind>();
        try
        {
            foreach (TRuleKind rk in rs.GetValues())
            {
                if (rk != TRuleKind.eRule_None) set.Add(rk);
            }
        }
        catch
        {
            // Fallback: probe every known TRuleKind via ContainsValue.
            foreach (string canonical in RuleNames.AllCanonicalRuleKinds)
            {
                if (TryParseRuleKind(canonical, out TRuleKind rk) && rs.ContainsValue(rk))
                {
                    set.Add(rk);
                }
            }
        }

        return set;
    }

    private static TRuleSet BuildRuleSet(IEnumerable<TRuleKind> kinds)
        => new TRuleSet(kinds.Where(rk => rk != TRuleKind.eRule_None).ToArray());

    // -----------------------------------------------------------------------
    // run_drc
    // -----------------------------------------------------------------------

    private static void RunDrc(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units"));
        bool includeWaived = ObjectEdits.Flag(input, "include_waived") ?? false;
        bool validateNets = ObjectEdits.Flag(input, "validate_nets") ?? true;
        bool deferIfHidden = ObjectEdits.Flag(input, "defer_if_hidden_desktop") ?? false;
        int limit = input.TryGetProperty("limit", out JsonElement limEl) && limEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(limEl.GetInt32(), 1, 2000)
            : 200;
        HashSet<string>? kindFilter = ReadStringSet(input, "rule_kinds", RuleNames.CanonicalRuleKind);

        LiveBoard live = LiveBoard.Require(client, path);
        IntPtr mainHwnd = AltiumModalState.MainWindow(client);
        bool? onCurrentDesktop = VirtualDesktopState.TryIsOnCurrentVirtualDesktop(mainHwnd);
        if (deferIfHidden && onCurrentDesktop == false)
        {
            throw new OperationException(
                409,
                "drc_deferred_hidden_desktop",
                "Altium is on an inactive virtual desktop and defer_if_hidden_desktop is true. Switch to Altium's desktop or call run_drc with defer_if_hidden_desktop=false before sign-off.");
        }

        var warnings = new List<string>();
        long validateNetsMs = 0;
        long clearMs = 0;
        long runRuleSetMs = 0;
        long fallbackBatchMs = 0;
        long iterateMs = 0;
        bool usedFallback = false;
        bool guardActive = false;
        int guardReowned = 0;
        int guardCloaked = 0;

        // Build exact TRuleSet for zero-file rule-scoped DRC execution.
        var ruleKindsToRun = new HashSet<TRuleKind>();
        if (kindFilter != null && kindFilter.Count > 0)
        {
            foreach (string canonical in kindFilter)
            {
                if (TryParseRuleKind(canonical, out TRuleKind rk))
                {
                    ruleKindsToRun.Add(rk);
                }
                else
                {
                    warnings.Add("Ignored unknown rule_kind in filter: " + canonical);
                }
            }
        }
        else
        {
            foreach (IPCB_Rule rule in ReadAllRules(live))
            {
                if (!rule.GetState_Enabled()) continue;
                TRuleKind rk = rule.GetState_RuleKind();
                if (rk != TRuleKind.eRule_None) ruleKindsToRun.Add(rk);
            }
        }

        TRuleSet ruleSet = BuildRuleSet(ruleKindsToRun);

        PanelFocusGuard.Preserve(() =>
        {
        using (HeadsUpDesktopGuard? headsUpGuard = HeadsUpDesktopGuard.TryAcquire(mainHwnd, onCurrentDesktop))
        {
            guardActive = headsUpGuard != null;

            if (validateNets &&
                (ruleKindsToRun.Count == 0 ||
                 ruleKindsToRun.Contains(TRuleKind.eRule_BrokenNets) ||
                 ruleKindsToRun.Contains(TRuleKind.eRule_ShortCircuit) ||
                 ruleKindsToRun.Contains(TRuleKind.eRule_Clearance)))
            {
                var valSw = System.Diagnostics.Stopwatch.StartNew();
                try
                {
                    live.Board.ConnectivelyValidateNets();
                }
                catch (Exception ex)
                {
                    warnings.Add("ConnectivelyValidateNets warning: " + ex.Message);
                }
                finally
                {
                    valSw.Stop();
                    validateNetsMs = valSw.ElapsedMilliseconds;
                }
            }

            if (live.Board is IPCB_Board2 board2 && ruleKindsToRun.Count > 0)
            {
                try
                {
                    var clrSw = System.Diagnostics.Stopwatch.StartNew();
                    try
                    {
                        board2.ClearViolationsForRuleSet(ref ruleSet);
                    }
                    finally
                    {
                        clrSw.Stop();
                        clearMs = clrSw.ElapsedMilliseconds;
                    }

                    int maxViolations = Math.Max(limit, 2000);
                    var runSw = System.Diagnostics.Stopwatch.StartNew();
                    try
                    {
                        board2.RunViolationReportForRuleSet(ref ruleSet, maxViolations);
                    }
                    finally
                    {
                        runSw.Stop();
                        runRuleSetMs = runSw.ElapsedMilliseconds;
                    }
                }
                catch (Exception ex)
                {
                    warnings.Add("Rule-scoped DRC failed (" + ex.Message + "); falling back to RunBatchDesignRuleCheck.");
                    usedFallback = true;
                    var fbSw = System.Diagnostics.Stopwatch.StartNew();
                    RunBatchDrcFallback(live, warnings);
                    fbSw.Stop();
                    fallbackBatchMs = fbSw.ElapsedMilliseconds;
                }
            }
            else if (ruleKindsToRun.Count > 0)
            {
                usedFallback = true;
                var fbSw = System.Diagnostics.Stopwatch.StartNew();
                RunBatchDrcFallback(live, warnings);
                fbSw.Stop();
                fallbackBatchMs = fbSw.ElapsedMilliseconds;
            }

            if (headsUpGuard != null)
            {
                guardReowned = headsUpGuard.ReownedCount;
                guardCloaked = headsUpGuard.CloakedCount;
            }
        }
        });

        var iterSw = System.Diagnostics.Stopwatch.StartNew();
        var allViolations = new List<IPCB_Violation>();
        IPCB_BoardIterator iterator = live.Board.BoardIterator_Create();
        if (iterator != null)
        {
            try
            {
                iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eViolationObject));
                iterator.AddFilter_AllLayers();
                for (IPCB_Primitive prim = iterator.FirstPCBObject(); prim != null; prim = iterator.NextPCBObject())
                {
                    if (prim is IPCB_Violation v)
                    {
                        if (!includeWaived && v.GetState_IsWaived()) continue;
                        string rKind = v.GetState_Rule() is IPCB_Rule r
                            ? RuleNames.CanonicalRuleKind(r.GetState_RuleKind().ToString())
                            : string.Empty;
                        if (kindFilter != null && !kindFilter.Contains(rKind)) continue;
                        allViolations.Add(v);
                    }
                }
            }
            finally
            {
                live.Board.BoardIterator_Destroy(ref iterator);
            }
        }

        iterSw.Stop();
        iterateMs = iterSw.ElapsedMilliseconds;

        int total = allViolations.Count;
        OperationTimingContext.AddNote(string.Format(
            System.Globalization.CultureInfo.InvariantCulture,
            "rules={0} viol={1} validate={2}ms clear={3}ms run={4}ms fallback={5}({6}ms) iter={7}ms desktop_cur={8} headsup_guard={9}(reowned={10},cloaked={11})",
            ruleKindsToRun.Count,
            total,
            validateNetsMs,
            clearMs,
            runRuleSetMs,
            usedFallback ? "true" : "false",
            fallbackBatchMs,
            iterateMs,
            onCurrentDesktop.HasValue ? (onCurrentDesktop.Value ? "true" : "false") : "unknown",
            guardActive ? "active" : "inactive",
            guardReowned,
            guardCloaked));
        bool truncated = total > limit;
        List<IPCB_Violation> shown = truncated ? allViolations.Take(limit).ToList() : allViolations;
        var writer = new ObjectWriter(json, unit, live.Board.GetState_XOrigin(), live.Board.GetState_YOrigin());

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.drc_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", live.Path);
        json.WriteString("units", Lengths.Name(unit));
        json.WriteNumber("total_violations", total);
        json.WriteNumber("returned", shown.Count);
        json.WriteBoolean("truncated", truncated);
        json.WriteStartArray("violations");
        foreach (IPCB_Violation v in shown)
        {
            IPCB_Rule? rule = v.GetState_Rule() as IPCB_Rule;
            TCoordRect rect = v.BoundingRectangle();
            CoordBox box = writer.Relative(rect.Left, rect.Bottom, rect.Right, rect.Top);
            json.WriteStartObject();
            json.WriteString("id", BoardObjects.IdOf(v));
            json.WriteString("rule_name", rule?.GetState_Name() ?? string.Empty);
            json.WriteString("rule_kind", rule == null ? string.Empty : RuleNames.CanonicalRuleKind(rule.GetState_RuleKind().ToString()));
            json.WriteString("description", v.GetState_DescriptorString() ?? v.GetState_Description() ?? string.Empty);
            json.WriteString("detail", v.GetState_DetailString() ?? string.Empty);
            json.WriteString("layer", live.LayerToken(v.GetState_V7Layer()));
            writer.Rect("bounds", box);
            json.WriteBoolean("waived", v.GetState_IsWaived());
            json.WriteStartArray("involved_ids");
            var involved = new HashSet<string>(StringComparer.Ordinal);
            if (v.GetState_Primitive1() is IPCB_Primitive p1 && BoardObjects.IdOf(p1) is string id1 && id1.Length > 0 && involved.Add(id1))
            {
                json.WriteStringValue(id1);
            }

            if (v.GetState_Primitive2() is IPCB_Primitive p2 && BoardObjects.IdOf(p2) is string id2 && id2.Length > 0 && involved.Add(id2))
            {
                json.WriteStringValue(id2);
            }

            foreach (IPCB_Primitive pi in AltiumSdkCompat.EnumerateExtraInvolvedPrimitives(v))
            {
                if (involved.Count >= 64) break;
                if (BoardObjects.IdOf(pi) is string idI && idI.Length > 0 && involved.Add(idI))
                {
                    json.WriteStringValue(idI);
                }
            }

            json.WriteEndArray();
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static void RunBatchDrcFallback(LiveBoard live, List<string> warnings)
    {
        string tempReport = Path.Combine(Path.GetTempPath(), "agent-monkey-drc-" + Guid.NewGuid().ToString("N") + ".txt");
        try
        {
            live.Board.RunBatchDesignRuleCheck(tempReport, TDRCReportFileFormat.eDRC_Text, false, false);
        }
        catch (Exception ex)
        {
            warnings.Add("Altium batch DRC reported an exception: " + ex.Message);
        }
        finally
        {
            try
            {
                if (File.Exists(tempReport)) File.Delete(tempReport);
            }
            catch
            {
                // Best-effort cleanup of temp report.
            }
        }
    }

    // -----------------------------------------------------------------------
    // get_unrouted
    // -----------------------------------------------------------------------

    private static void GetUnrouted(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units"));
        bool refresh = ObjectEdits.Flag(input, "refresh") ?? true;
        int limit = input.TryGetProperty("limit", out JsonElement limEl) && limEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(limEl.GetInt32(), 1, 2000)
            : 200;
        HashSet<string>? netFilter = ReadStringSet(input, "nets", s => s);

        LiveBoard live = LiveBoard.Require(client, path);
        var warnings = new List<string>();
        if (refresh)
        {
            try
            {
                live.Board.ConnectivelyValidateNets();
            }
            catch (Exception ex)
            {
                warnings.Add("ConnectivelyValidateNets warning: " + ex.Message);
            }
        }

        var all = new List<(string Net, int X1, int Y1, int X2, int Y2, string FromLayer, string ToLayer, double Length)>();
        var unroutedNets = new SortedSet<string>(StringComparer.OrdinalIgnoreCase);

        IPCB_BoardIterator iterator = live.Board.BoardIterator_Create();
        if (iterator != null)
        {
            try
            {
                iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eConnectionObject));
                iterator.AddFilter_AllLayers();
                for (IPCB_Primitive prim = iterator.FirstPCBObject(); prim != null; prim = iterator.NextPCBObject())
                {
                    if (prim is IPCB_Connection conn)
                    {
                        string net = conn.GetState_Net()?.GetState_Name() ?? string.Empty;
                        if (netFilter != null && !netFilter.Contains(net)) continue;
                        int x1 = conn.GetState_X1(), y1 = conn.GetState_Y1(), x2 = conn.GetState_X2(), y2 = conn.GetState_Y2();
                        double dx = Lengths.FromCoord((long)x2 - x1, unit);
                        double dy = Lengths.FromCoord((long)y2 - y1, unit);
                        double len = Math.Round(Math.Sqrt((dx * dx) + (dy * dy)), 4);
                        string fl = V6LayerToken(conn.GetState_Layer1());
                        string tl = V6LayerToken(conn.GetState_Layer2());
                        if (net.Length > 0) unroutedNets.Add(net);
                        all.Add((net, x1, y1, x2, y2, fl, tl, len));
                    }
                }
            }
            finally
            {
                live.Board.BoardIterator_Destroy(ref iterator);
            }
        }

        int total = all.Count;
        bool truncated = total > limit;
        var writer = new ObjectWriter(json, unit, live.Board.GetState_XOrigin(), live.Board.GetState_YOrigin());

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.unrouted_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", live.Path);
        json.WriteString("units", Lengths.Name(unit));
        json.WriteNumber("total_unrouted", total);
        json.WriteStartArray("unrouted_nets");
        foreach (string n in unroutedNets) json.WriteStringValue(n);
        json.WriteEndArray();
        json.WriteStartArray("connections");
        foreach (var c in all.Take(limit))
        {
            json.WriteStartObject();
            json.WriteString("net", c.Net);
            writer.Point("start", c.X1, c.Y1);
            writer.Point("end", c.X2, c.Y2);
            json.WriteString("from_layer", c.FromLayer);
            json.WriteString("to_layer", c.ToLayer);
            json.WriteNumber("length", c.Length);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteBoolean("truncated", truncated);
        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    private static List<IPCB_Rule> ReadAllRules(LiveBoard live)
    {
        var list = new List<IPCB_Rule>();
        IPCB_BoardIterator iterator = live.Board.BoardIterator_Create();
        if (iterator == null) return list;
        try
        {
            iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eRuleObject));
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive prim = iterator.FirstPCBObject(); prim != null; prim = iterator.NextPCBObject())
            {
                if (prim is IPCB_Rule rule)
                {
                    list.Add(rule);
                }
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref iterator);
        }

        return list;
    }

    private static IPCB_Rule? FindRule(List<IPCB_Rule> rules, string idOrName) =>
        rules.FirstOrDefault(r => string.Equals(BoardObjects.IdOf(r), idOrName, StringComparison.OrdinalIgnoreCase)) ??
        rules.FirstOrDefault(r => string.Equals(r.GetState_Name(), idOrName, StringComparison.OrdinalIgnoreCase));

    private static HashSet<string>? ReadStringSet(JsonElement input, string field, Func<string, string> normalize)
    {
        if (!input.TryGetProperty(field, out JsonElement el) || el.ValueKind != JsonValueKind.Array)
        {
            return null;
        }

        var set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (JsonElement item in el.EnumerateArray())
        {
            if (item.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(item.GetString()))
            {
                set.Add(normalize(item.GetString()!));
            }
        }

        return set.Count == 0 ? null : set;
    }

    internal static bool TryParseRuleKind(string canonical, out TRuleKind kind)
    {
        kind = TRuleKind.eRule_Clearance;
        switch (canonical)
        {
            case "CLEARANCE": kind = TRuleKind.eRule_Clearance; return true;
            case "PARALLEL_SEGMENT": kind = TRuleKind.eRule_ParallelSegment; return true;
            case "WIDTH": kind = TRuleKind.eRule_MaxMinWidth; return true;
            case "MAX_MIN_LENGTH": kind = TRuleKind.eRule_MaxMinLength; return true;
            case "MATCHED_LENGTHS": kind = TRuleKind.eRule_MatchedLengths; return true;
            case "DAISY_CHAIN_STUB_LENGTH": kind = TRuleKind.eRule_DaisyChainStubLength; return true;
            case "POWER_PLANE_CONNECT_STYLE": kind = TRuleKind.eRule_PowerPlaneConnectStyle; return true;
            case "ROUTING_TOPOLOGY": kind = TRuleKind.eRule_RoutingTopology; return true;
            case "ROUTING_PRIORITY": kind = TRuleKind.eRule_RoutingPriority; return true;
            case "ROUTING_LAYERS": kind = TRuleKind.eRule_RoutingLayers; return true;
            case "ROUTING_CORNER_STYLE": kind = TRuleKind.eRule_RoutingCornerStyle; return true;
            case "ROUTING_VIA_STYLE": kind = TRuleKind.eRule_RoutingViaStyle; return true;
            case "POWER_PLANE_CLEARANCE": kind = TRuleKind.eRule_PowerPlaneClearance; return true;
            case "SOLDER_MASK_EXPANSION": kind = TRuleKind.eRule_SolderMaskExpansion; return true;
            case "PASTE_MASK_EXPANSION": kind = TRuleKind.eRule_PasteMaskExpansion; return true;
            case "SHORT_CIRCUIT": kind = TRuleKind.eRule_ShortCircuit; return true;
            case "BROKEN_NETS": kind = TRuleKind.eRule_BrokenNets; return true;
            case "VIAS_UNDER_SMD": kind = TRuleKind.eRule_ViasUnderSMD; return true;
            case "MAXIMUM_VIA_COUNT": kind = TRuleKind.eRule_MaximumViaCount; return true;
            case "MINIMUM_ANNULAR_RING": kind = TRuleKind.eRule_MinimumAnnularRing; return true;
            case "POLYGON_CONNECT_STYLE": kind = TRuleKind.eRule_PolygonConnectStyle; return true;
            case "ACUTE_ANGLE": kind = TRuleKind.eRule_AcuteAngle; return true;
            case "CONFINEMENT_CONSTRAINT": kind = TRuleKind.eRule_ConfinementConstraint; return true;
            case "SMD_TO_CORNER": kind = TRuleKind.eRule_SMDToCorner; return true;
            case "COMPONENT_CLEARANCE": kind = TRuleKind.eRule_ComponentClearance; return true;
            case "COMPONENT_ROTATIONS": kind = TRuleKind.eRule_ComponentRotations; return true;
            case "PERMITTED_LAYERS": kind = TRuleKind.eRule_PermittedLayers; return true;
            case "NETS_TO_IGNORE": kind = TRuleKind.eRule_NetsToIgnore; return true;
            case "SIGNAL_STIMULUS": kind = TRuleKind.eRule_SignalStimulus; return true;
            case "OVERSHOOT_FALLING_EDGE": kind = TRuleKind.eRule_Overshoot_FallingEdge; return true;
            case "OVERSHOOT_RISING_EDGE": kind = TRuleKind.eRule_Overshoot_RisingEdge; return true;
            case "UNDERSHOOT_FALLING_EDGE": kind = TRuleKind.eRule_Undershoot_FallingEdge; return true;
            case "UNDERSHOOT_RISING_EDGE": kind = TRuleKind.eRule_Undershoot_RisingEdge; return true;
            case "MAX_MIN_IMPEDANCE": kind = TRuleKind.eRule_MaxMinImpedance; return true;
            case "SIGNAL_TOP_VALUE": kind = TRuleKind.eRule_SignalTopValue; return true;
            case "SIGNAL_BASE_VALUE": kind = TRuleKind.eRule_SignalBaseValue; return true;
            case "FLIGHT_TIME_RISING_EDGE": kind = TRuleKind.eRule_FlightTime_RisingEdge; return true;
            case "FLIGHT_TIME_FALLING_EDGE": kind = TRuleKind.eRule_FlightTime_FallingEdge; return true;
            case "LAYER_STACK": kind = TRuleKind.eRule_LayerStack; return true;
            case "MAX_SLOPE_RISING_EDGE": kind = TRuleKind.eRule_MaxSlope_RisingEdge; return true;
            case "MAX_SLOPE_FALLING_EDGE": kind = TRuleKind.eRule_MaxSlope_FallingEdge; return true;
            case "SUPPLY_NETS": kind = TRuleKind.eRule_SupplyNets; return true;
            case "MAX_MIN_HOLE_SIZE": kind = TRuleKind.eRule_MaxMinHoleSize; return true;
            case "TEST_POINT_STYLE": kind = TRuleKind.eRule_TestPointStyle; return true;
            case "TEST_POINT_USAGE": kind = TRuleKind.eRule_TestPointUsage; return true;
            case "UNCONNECTED_PIN": kind = TRuleKind.eRule_UnconnectedPin; return true;
            case "SMD_TO_PLANE": kind = TRuleKind.eRule_SMDToPlane; return true;
            case "SMD_NECK_DOWN": kind = TRuleKind.eRule_SMDNeckDown; return true;
            case "LAYER_PAIR": kind = TRuleKind.eRule_LayerPair; return true;
            case "FANOUT_CONTROL": kind = TRuleKind.eRule_FanoutControl; return true;
            case "MAX_MIN_HEIGHT": kind = TRuleKind.eRule_MaxMinHeight; return true;
            case "DIFFERENTIAL_PAIRS_ROUTING": kind = TRuleKind.eRule_DifferentialPairsRouting; return true;
            case "HOLE_TO_HOLE_CLEARANCE": kind = TRuleKind.eRule_HoleToHoleClearance; return true;
            case "MINIMUM_SOLDER_MASK_SLIVER": kind = TRuleKind.eRule_MinimumSolderMaskSliver; return true;
            case "SILK_TO_SOLDER_MASK_CLEARANCE": kind = TRuleKind.eRule_SilkToSolderMaskClearance; return true;
            case "SILK_TO_SILK_CLEARANCE": kind = TRuleKind.eRule_SilkToSilkClearance; return true;
            case "NET_ANTENNAE": kind = TRuleKind.eRule_NetAntennae; return true;
            case "ASSY_TEST_POINT_STYLE": kind = TRuleKind.eRule_AssyTestPointStyle; return true;
            case "ASSY_TEST_POINT_USAGE": kind = TRuleKind.eRule_AssyTestPointUsage; return true;
            case "SILK_TO_BOARD_REGION": kind = TRuleKind.eRule_SilkToBoardRegion; return true;
            case "SMD_PAD_ENTRY": kind = TRuleKind.eRule_SMDPADEntry; return true;
            case "MODIFIED_POLYGON": kind = TRuleKind.eRule_ModifiedPolygon; return true;
            case "BOARD_OUTLINE_CLEARANCE": kind = TRuleKind.eRule_BoardOutlineClearance; return true;
            case "BACK_DRILLING": kind = TRuleKind.eRule_BackDrilling; return true;
            case "CREEPAGE": kind = TRuleKind.eRule_Creepage; return true;
            case "RETURN_PATH": kind = TRuleKind.eRule_ReturnPath; return true;
            case "ROUTING_NECK_DOWN": kind = TRuleKind.eRule_RoutingNeckDown; return true;
            case "WIREBONDING": kind = TRuleKind.eRule_Wirebonding; return true;
            case "Z_AXIS_CLEARANCE": return AltiumSdkCompat.TryGetZAxisClearanceRuleKind(out kind);
            default: return false;
        }
    }

    private static string V6LayerToken(TV6_Layer layer)
    {
        string raw = AltiumNames.EnumText(layer.ToString());
        return LayerTokens.Parse(raw) ?? LayerTokens.Normalize(raw);
    }

    internal static bool TryParseNetScope(string raw, out TNetScope scope)
    {
        scope = TNetScope.eNetScope_DifferentNetsOnly;
        switch (RuleNames.CanonicalNetScope(raw))
        {
            case "DIFFERENT_NETS_ONLY": scope = TNetScope.eNetScope_DifferentNetsOnly; return true;
            case "SAME_NET_ONLY": scope = TNetScope.eNetScope_SameNetOnly; return true;
            case "ANY_NET": scope = TNetScope.eNetScope_AnyNet; return true;
            case "DIFFERENT_DIFF_PAIRS_ONLY": scope = TNetScope.eNetScope_DifferentDiffPairsOnly; return true;
            case "SAME_DIFF_PAIR_ONLY": scope = TNetScope.eNetScope_SameDiffPairOnly; return true;
            default: return false;
        }
    }
}
