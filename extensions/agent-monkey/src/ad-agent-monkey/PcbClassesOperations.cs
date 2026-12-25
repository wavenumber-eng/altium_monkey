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
/// Live PCB object-class and differential-pair management (<c>manage_pcb_classes</c>):
/// full CRUD for Net, Component, Differential Pair, Pad, Layer, Polygon, FromTo, and
/// Design Channel classes plus PCB Differential Pair objects.
/// </summary>
internal static class PcbClassesOperations
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["manage_pcb_classes"] = (input, json) => ManageClasses(client, input, json);
    }

    private static void ManageClasses(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        string action = ObjectEdits.Text(input, "action") ?? "list";
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;
        bool includeSuper = ObjectEdits.Flag(input, "include_super_classes") ?? false;

        LiveBoard live = LiveBoard.Require(client, path);
        var notes = new List<string>();
        List<IPCB_ObjectClass> allClasses = ReadAllClasses(live);
        List<IPCB_DifferentialPair> allDiffPairs = ReadAllDiffPairs(live);

        if (action == "list")
        {
            HashSet<string>? kindFilter = ReadStringSet(input, "member_kinds", RuleNames.CanonicalClassMemberKind);
            List<IPCB_ObjectClass> shownClasses = allClasses
                .Where(c => (includeSuper || !c.GetState_SuperClass()) &&
                            (kindFilter == null || kindFilter.Contains(RuleNames.CanonicalClassMemberKind(c.GetState_MemberKind().ToString()))))
                .OrderBy(c => RuleNames.CanonicalClassMemberKind(c.GetState_MemberKind().ToString()), StringComparer.Ordinal)
                .ThenBy(c => c.GetState_Name() ?? string.Empty, StringComparer.OrdinalIgnoreCase)
                .ToList();
            List<IPCB_DifferentialPair> shownPairs = allDiffPairs
                .OrderBy(dp => dp.GetState_Name() ?? string.Empty, StringComparer.OrdinalIgnoreCase)
                .ToList();
            WriteResult(json, live, action, dryRun, shownClasses, shownPairs, allClasses, notes);
            return;
        }

        if (action is "create_class" or "update_class")
        {
            if (!input.TryGetProperty("pcb_class", out JsonElement spec) || spec.ValueKind != JsonValueKind.Object)
            {
                throw OperationException.BadInput("pcb_class object is required when action=" + action + ".");
            }

            if (action == "create_class")
            {
                string name = (ObjectEdits.Text(spec, "name") ?? string.Empty).Trim();
                string kindStr = RuleNames.CanonicalClassMemberKind(ObjectEdits.Text(spec, "member_kind"));
                var problems = new List<string>();
                if (name.Length == 0) problems.Add("pcb_class.name is required when creating a class.");
                if (kindStr.Length == 0 || !TryParseClassMemberKind(kindStr, out TClassMemberKind memberKind))
                {
                    memberKind = TClassMemberKind.eClassMemberKind_Net;
                    problems.Add("pcb_class.member_kind is required and must be a valid class member kind (NET, COMPONENT, DIFFERENTIAL_PAIR, PAD, LAYER, POLYGON, FROM_TO, DESIGN_CHANNEL, SPLIT_PLANE, OBJECT_CLASS, SIGNAL, XNET, or XNET_CLASS).");
                }
                else if (name.Length > 0 && allClasses.Any(c => c.GetState_MemberKind() == memberKind && string.Equals(c.GetState_Name(), name, StringComparison.OrdinalIgnoreCase)))
                {
                    problems.Add("A " + kindStr + " class named " + SchEdit.Quote(name) + " already exists on this board.");
                }

                List<string> initialMembers = DedupeStrings(ReadStringList(spec, "members").Concat(ReadStringList(spec, "add_members")));
                ValidateLayerMembers(live, kindStr, initialMembers, problems);

                if (problems.Count > 0) throw SchEdit.Refused(problems);

                if (dryRun)
                {
                    notes.Add("Dry run: would create " + kindStr + " class " + SchEdit.Quote(name) + " with " + initialMembers.Count + " members.");
                    WriteResult(json, live, action, dryRun, Array.Empty<IPCB_ObjectClass>(), Array.Empty<IPCB_DifferentialPair>(), allClasses, notes);
                    return;
                }

                IPCB_ObjectClass created = null!;
                live.Grouped(() =>
                {
                    created = live.Server.PCBClassFactoryByClassMember(memberKind) ??
                        throw new OperationException(500, "create_failed", "Altium did not create an object class of kind " + memberKind + ".");
                    created.SetState_Name(name);
                    AddMembersToClass(live, created, initialMembers);
                    live.Board.AddPCBObject(created);
                    AltiumSdkCompat.TryCacheClassesIntoNetsAndComponents(live.Board);
                });
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
                notes.Add("Created " + kindStr + " class " + SchEdit.Quote(created.GetState_Name() ?? name) + ".");
                WriteResult(json, live, action, dryRun, new[] { created }, Array.Empty<IPCB_DifferentialPair>(), ReadAllClasses(live), notes);
                return;
            }
            else
            {
                string lookup = ObjectEdits.Text(spec, "id") ?? ObjectEdits.Text(input, "target") ?? ObjectEdits.Text(spec, "name") ?? string.Empty;
                string? rawKindFilter = ObjectEdits.Text(spec, "member_kind");
                string kindFilterStr = ParseOptionalKindFilter(rawKindFilter);
                if (lookup.Length == 0)
                {
                    throw OperationException.BadInput("Specify pcb_class.id, target, or pcb_class.name when action=update_class.");
                }

                IPCB_ObjectClass existing = FindClass(allClasses, lookup, kindFilterStr) ??
                    throw OperationException.NotFound("class_not_found", "No PCB class matches " + SchEdit.Quote(lookup) + ".");

                var problems = new List<string>();
                if (existing.GetState_SuperClass())
                {
                    problems.Add("Built-in super-class " + SchEdit.Quote(existing.GetState_Name() ?? lookup) + " cannot be modified.");
                }

                string kindStr = RuleNames.CanonicalClassMemberKind(existing.GetState_MemberKind().ToString());
                string? newName = ObjectEdits.Text(spec, "new_name")?.Trim();
                if (!string.IsNullOrEmpty(newName) &&
                    allClasses.Any(c => !ReferenceEquals(c, existing) && c.GetState_MemberKind() == existing.GetState_MemberKind() &&
                                        string.Equals(c.GetState_Name(), newName, StringComparison.OrdinalIgnoreCase)))
                {
                    problems.Add("Another " + kindStr + " class is already named " + SchEdit.Quote(newName) + ".");
                }

                bool hasReplace = spec.TryGetProperty("members", out JsonElement repEl) && repEl.ValueKind == JsonValueKind.Array;
                List<string> replaceList = hasReplace ? DedupeStrings(ReadStringList(spec, "members")) : new List<string>();
                List<string> addList = DedupeStrings(ReadStringList(spec, "add_members"));
                List<string> removeList = DedupeStrings(ReadStringList(spec, "remove_members"));
                ValidateLayerMembers(live, kindStr, replaceList, problems);
                ValidateLayerMembers(live, kindStr, addList, problems);
                ValidateLayerMembers(live, kindStr, removeList, problems);

                if (problems.Count > 0) throw SchEdit.Refused(problems);

                if (!dryRun)
                {
                    live.Grouped(() =>
                    {
                        existing.BeginModify();
                        try
                        {
                            if (!string.IsNullOrEmpty(newName))
                            {
                                existing.SetState_Name(newName);
                            }

                            bool isLayerClass = existing.GetState_MemberKind() == TClassMemberKind.eClassMemberKind_Layer;
                            if (isLayerClass)
                            {
                                if (hasReplace)
                                {
                                    var desired = new HashSet<TV6_Layer>();
                                    foreach (string m in replaceList.Concat(addList))
                                    {
                                        if (ResolveV6Layer(live, m) is TV6_Layer v6) desired.Add(v6);
                                    }

                                    foreach (string m in removeList)
                                    {
                                        if (ResolveV6Layer(live, m) is TV6_Layer v6) desired.Remove(v6);
                                    }

                                    existing.RemoveAllMembers();
                                    IPCB_LayerStack_V7 stack = live.Board.GetState_LayerStack_V7();
                                    for (IPCB_LayerObject_V7? l = stack.FirstLayer(); l != null; l = stack.NextLayer(l))
                                    {
                                        TV6_Layer v6 = l.V6_LayerID();
                                        if (existing.IsLayerMember(v6) && !desired.Contains(v6))
                                        {
                                            existing.RemoveLayerMember(v6);
                                        }
                                    }

                                    foreach (TV6_Layer v6 in desired)
                                    {
                                        if (!existing.IsLayerMember(v6)) existing.AddLayerMember(v6);
                                    }
                                }
                                else
                                {
                                    foreach (string m in addList)
                                    {
                                        if (ResolveV6Layer(live, m) is TV6_Layer v6 && !existing.IsLayerMember(v6)) existing.AddLayerMember(v6);
                                    }

                                    foreach (string m in removeList)
                                    {
                                        if (ResolveV6Layer(live, m) is TV6_Layer v6 && existing.IsLayerMember(v6)) existing.RemoveLayerMember(v6);
                                    }
                                }
                            }
                            else if (hasReplace || removeList.Count > 0)
                            {
                                List<string> targetMembers = hasReplace ? new List<string>(replaceList) : ReadClassMembers(live, existing);
                                if (addList.Count > 0)
                                {
                                    foreach (string a in addList)
                                    {
                                        if (!targetMembers.Contains(a, StringComparer.OrdinalIgnoreCase)) targetMembers.Add(a);
                                    }
                                }

                                if (removeList.Count > 0)
                                {
                                    var remSet = new HashSet<string>(removeList, StringComparer.OrdinalIgnoreCase);
                                    targetMembers = targetMembers.Where(m => !remSet.Contains(m)).ToList();
                                }

                                existing.RemoveAllMembers();
                                AddMembersToClass(live, existing, targetMembers);
                            }
                            else if (addList.Count > 0)
                            {
                                var currentSet = new HashSet<string>(ReadClassMembers(live, existing), StringComparer.OrdinalIgnoreCase);
                                List<string> toAdd = addList.Where(m => currentSet.Add(m)).ToList();
                                AddMembersToClass(live, existing, toAdd);
                            }
                        }
                        finally
                        {
                            existing.EndModify();
                        }

                        AltiumSdkCompat.TryCacheClassesIntoNetsAndComponents(live.Board);
                    });
                    live.Board.ViewManager_FullUpdate();
                    client.GetDocumentByPath(live.Path)?.SetModified(true);
                    notes.Add("Updated " + kindStr + " class " + SchEdit.Quote(existing.GetState_Name() ?? string.Empty) + ".");
                }
                else
                {
                    notes.Add("Dry run: would update " + kindStr + " class " + SchEdit.Quote(existing.GetState_Name() ?? string.Empty) + ".");
                }

                WriteResult(json, live, action, dryRun, new[] { existing }, Array.Empty<IPCB_DifferentialPair>(), ReadAllClasses(live), notes);
                return;
            }
        }

        if (action == "delete_class")
        {
            string target = ObjectEdits.Text(input, "target") ?? string.Empty;
            if (target.Length == 0)
            {
                throw OperationException.BadInput("target (class id or name) is required when action=delete_class.");
            }

            string? rawKindFilter = input.TryGetProperty("pcb_class", out JsonElement spec) && spec.ValueKind == JsonValueKind.Object
                ? ObjectEdits.Text(spec, "member_kind")
                : null;
            string kindFilterStr = ParseOptionalKindFilter(rawKindFilter);
            IPCB_ObjectClass found = FindClass(allClasses, target, kindFilterStr) ??
                throw OperationException.NotFound("class_not_found", "No PCB class matches " + SchEdit.Quote(target) + ".");
            if (found.GetState_SuperClass())
            {
                throw SchEdit.Refused(new List<string> { "Built-in super-class " + SchEdit.Quote(found.GetState_Name() ?? target) + " cannot be deleted." });
            }

            string clsName = found.GetState_Name() ?? string.Empty;
            byte[] preDelete = SnapshotResult(live, action, dryRun, new[] { found }, Array.Empty<IPCB_DifferentialPair>(), allClasses, new List<string>
            {
                dryRun ? "Dry run: would delete class " + SchEdit.Quote(clsName) + "." : "Deleted class " + SchEdit.Quote(clsName) + ".",
            });
            if (!dryRun)
            {
                live.Grouped(() =>
                {
                    live.Board.RemovePCBObject(found);
                    AltiumSdkCompat.TryCacheClassesIntoNetsAndComponents(live.Board);
                });
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
            }

            json.WriteRawValue(preDelete, skipInputValidation: true);
            return;
        }

        if (action is "create_diff_pair" or "update_diff_pair")
        {
            if (!input.TryGetProperty("diff_pair", out JsonElement spec) || spec.ValueKind != JsonValueKind.Object)
            {
                throw OperationException.BadInput("diff_pair object is required when action=" + action + ".");
            }

            Dictionary<string, IPCB_Net> netsByName = ReadAllNetsByName(live);

            if (action == "create_diff_pair")
            {
                string name = (ObjectEdits.Text(spec, "name") ?? string.Empty).Trim();
                string posName = (ObjectEdits.Text(spec, "positive_net") ?? string.Empty).Trim();
                string negName = (ObjectEdits.Text(spec, "negative_net") ?? string.Empty).Trim();

                var problems = new List<string>();
                if (name.Length == 0) problems.Add("diff_pair.name is required.");
                else if (allDiffPairs.Any(d => string.Equals(d.GetState_Name(), name, StringComparison.OrdinalIgnoreCase)))
                {
                    problems.Add("A differential pair named " + SchEdit.Quote(name) + " already exists on this board.");
                }

                IPCB_Net? posNet = null;
                IPCB_Net? negNet = null;
                if (posName.Length == 0 || !netsByName.TryGetValue(posName, out posNet))
                {
                    problems.Add("diff_pair.positive_net " + SchEdit.Quote(posName) + " was not found on this board.");
                }

                if (negName.Length == 0 || !netsByName.TryGetValue(negName, out negNet))
                {
                    problems.Add("diff_pair.negative_net " + SchEdit.Quote(negName) + " was not found on this board.");
                }

                if (posName.Length > 0 && string.Equals(posName, negName, StringComparison.OrdinalIgnoreCase))
                {
                    problems.Add("diff_pair.positive_net and negative_net must be distinct nets.");
                }

                CheckDiffPairNetConflicts(allDiffPairs, exclude: null, posName, negName, problems);

                if (problems.Count > 0) throw SchEdit.Refused(problems);

                if (dryRun)
                {
                    notes.Add("Dry run: would create differential pair " + SchEdit.Quote(name) + " (" + posName + " / " + negName + ").");
                    WriteResult(json, live, action, dryRun, Array.Empty<IPCB_ObjectClass>(), Array.Empty<IPCB_DifferentialPair>(), allClasses, notes);
                    return;
                }

                IPCB_DifferentialPair created = null!;
                live.Grouped(() =>
                {
                    IPCB_Primitive prim = live.Server.PCBObjectFactory(TObjectId.eDifferentialPairObject, TDimensionKind.eNoDimension, TObjectCreationMode.eCreate_Default);
                    created = prim as IPCB_DifferentialPair ??
                        throw new OperationException(500, "create_failed", "Altium did not create an IPCB_DifferentialPair object.");
                    created.SetState_Name(name);
                    created.SetState_PositiveNet(posNet!);
                    created.SetState_NegativeNet(negNet!);
                    live.Board.AddPCBObject(created);
                    AltiumSdkCompat.TryCacheClassesIntoNetsAndComponents(live.Board);
                });
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
                notes.Add("Created differential pair " + SchEdit.Quote(created.GetState_Name() ?? name) + ".");
                WriteResult(json, live, action, dryRun, Array.Empty<IPCB_ObjectClass>(), new[] { created }, ReadAllClasses(live), notes);
                return;
            }
            else
            {
                string lookup = ObjectEdits.Text(spec, "id") ?? ObjectEdits.Text(input, "target") ?? ObjectEdits.Text(spec, "name") ?? string.Empty;
                if (lookup.Length == 0)
                {
                    throw OperationException.BadInput("Specify diff_pair.id, target, or diff_pair.name when action=update_diff_pair.");
                }

                IPCB_DifferentialPair existing = FindDiffPair(allDiffPairs, lookup) ??
                    throw OperationException.NotFound("diff_pair_not_found", "No PCB differential pair matches " + SchEdit.Quote(lookup) + ".");

                var problems = new List<string>();
                string? newName = ObjectEdits.Text(spec, "new_name")?.Trim();
                if (!string.IsNullOrEmpty(newName) &&
                    allDiffPairs.Any(d => !ReferenceEquals(d, existing) && string.Equals(d.GetState_Name(), newName, StringComparison.OrdinalIgnoreCase)))
                {
                    problems.Add("Another differential pair is already named " + SchEdit.Quote(newName) + ".");
                }

                IPCB_Net? posNet = existing.GetState_PositiveNet();
                IPCB_Net? negNet = existing.GetState_NegativeNet();
                if (ObjectEdits.Text(spec, "positive_net") is string pn && pn.Trim().Length > 0)
                {
                    if (!netsByName.TryGetValue(pn.Trim(), out posNet)) problems.Add("diff_pair.positive_net " + SchEdit.Quote(pn) + " was not found on this board.");
                }

                if (ObjectEdits.Text(spec, "negative_net") is string nn && nn.Trim().Length > 0)
                {
                    if (!netsByName.TryGetValue(nn.Trim(), out negNet)) problems.Add("diff_pair.negative_net " + SchEdit.Quote(nn) + " was not found on this board.");
                }

                if (posNet != null && negNet != null && string.Equals(posNet.GetState_Name(), negNet.GetState_Name(), StringComparison.OrdinalIgnoreCase))
                {
                    problems.Add("diff_pair.positive_net and negative_net must be distinct nets.");
                }

                CheckDiffPairNetConflicts(allDiffPairs, exclude: existing, posNet?.GetState_Name() ?? string.Empty, negNet?.GetState_Name() ?? string.Empty, problems);

                if (problems.Count > 0) throw SchEdit.Refused(problems);

                if (!dryRun)
                {
                    live.Grouped(() =>
                    {
                        existing.BeginModify();
                        try
                        {
                            if (!string.IsNullOrEmpty(newName)) existing.SetState_Name(newName);
                            if (posNet != null) existing.SetState_PositiveNet(posNet);
                            if (negNet != null) existing.SetState_NegativeNet(negNet);
                        }
                        finally
                        {
                            existing.EndModify();
                        }

                        AltiumSdkCompat.TryCacheClassesIntoNetsAndComponents(live.Board);
                    });
                    live.Board.ViewManager_FullUpdate();
                    client.GetDocumentByPath(live.Path)?.SetModified(true);
                    notes.Add("Updated differential pair " + SchEdit.Quote(existing.GetState_Name() ?? string.Empty) + ".");
                }
                else
                {
                    notes.Add("Dry run: would update differential pair " + SchEdit.Quote(existing.GetState_Name() ?? string.Empty) + ".");
                }

                WriteResult(json, live, action, dryRun, Array.Empty<IPCB_ObjectClass>(), new[] { existing }, ReadAllClasses(live), notes);
                return;
            }
        }

        if (action == "delete_diff_pair")
        {
            string target = ObjectEdits.Text(input, "target") ?? string.Empty;
            if (target.Length == 0)
            {
                throw OperationException.BadInput("target (differential pair id or name) is required when action=delete_diff_pair.");
            }

            IPCB_DifferentialPair found = FindDiffPair(allDiffPairs, target) ??
                throw OperationException.NotFound("diff_pair_not_found", "No PCB differential pair matches " + SchEdit.Quote(target) + ".");
            string dpName = found.GetState_Name() ?? string.Empty;
            byte[] preDelete = SnapshotResult(live, action, dryRun, Array.Empty<IPCB_ObjectClass>(), new[] { found }, allClasses, new List<string>
            {
                dryRun ? "Dry run: would delete differential pair " + SchEdit.Quote(dpName) + "." : "Deleted differential pair " + SchEdit.Quote(dpName) + ".",
            });
            if (!dryRun)
            {
                live.Grouped(() =>
                {
                    live.Board.RemovePCBObject(found);
                    AltiumSdkCompat.TryCacheClassesIntoNetsAndComponents(live.Board);
                });
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
            }

            json.WriteRawValue(preDelete, skipInputValidation: true);
            return;
        }

        throw OperationException.BadInput("Unknown action " + SchEdit.Quote(action) + "; use list, create_class, update_class, delete_class, create_diff_pair, update_diff_pair, or delete_diff_pair.");
    }

    // -----------------------------------------------------------------------
    // Serialization & Helpers
    // -----------------------------------------------------------------------

    private static byte[] SnapshotResult(
        LiveBoard live,
        string action,
        bool dryRun,
        IEnumerable<IPCB_ObjectClass> classes,
        IEnumerable<IPCB_DifferentialPair> diffPairs,
        List<IPCB_ObjectClass> allClasses,
        List<string> notes)
    {
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms))
        {
            WriteResult(w, live, action, dryRun, classes, diffPairs, allClasses, notes);
        }

        return ms.ToArray();
    }

    private static void WriteResult(
        Utf8JsonWriter json,
        LiveBoard live,
        string action,
        bool dryRun,
        IEnumerable<IPCB_ObjectClass> classes,
        IEnumerable<IPCB_DifferentialPair> diffPairs,
        List<IPCB_ObjectClass> allClasses,
        List<string> notes)
    {
        var dpClassesByPair = new Dictionary<string, List<string>>(StringComparer.OrdinalIgnoreCase);
        foreach (IPCB_ObjectClass cls in allClasses)
        {
            if (cls.GetState_MemberKind() != TClassMemberKind.eClassMemberKind_DifferentialPair || cls.GetState_SuperClass())
            {
                continue;
            }

            string cName = cls.GetState_Name() ?? string.Empty;
            if (cName.Length == 0) continue;
            foreach (string m in ReadClassMembers(live, cls))
            {
                if (!dpClassesByPair.TryGetValue(m, out List<string>? list))
                {
                    list = new List<string>();
                    dpClassesByPair[m] = list;
                }

                if (!list.Contains(cName, StringComparer.OrdinalIgnoreCase)) list.Add(cName);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.pcb_classes");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", live.Path);
        json.WriteString("action", action);
        json.WriteBoolean("dry_run", dryRun);

        json.WriteStartArray("classes");
        foreach (IPCB_ObjectClass cls in classes)
        {
            List<string> members = ReadClassMembers(live, cls);
            json.WriteStartObject();
            json.WriteString("id", BoardObjects.IdOf(cls));
            json.WriteString("name", cls.GetState_Name() ?? string.Empty);
            json.WriteString("member_kind", RuleNames.CanonicalClassMemberKind(cls.GetState_MemberKind().ToString()));
            json.WriteBoolean("super_class", cls.GetState_SuperClass());
            json.WriteNumber("member_count", members.Count);
            json.WriteStartArray("members");
            foreach (string m in members) json.WriteStringValue(m);
            json.WriteEndArray();
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("diff_pairs");
        foreach (IPCB_DifferentialPair dp in diffPairs)
        {
            string dpName = dp.GetState_Name() ?? string.Empty;
            json.WriteStartObject();
            json.WriteString("id", BoardObjects.IdOf(dp));
            json.WriteString("name", dpName);
            json.WriteString("positive_net", dp.GetState_PositiveNet()?.GetState_Name() ?? string.Empty);
            json.WriteString("negative_net", dp.GetState_NegativeNet()?.GetState_Name() ?? string.Empty);
            json.WriteStartArray("classes");
            if (dpClassesByPair.TryGetValue(dpName, out List<string>? cList))
            {
                foreach (string cn in cList) json.WriteStringValue(cn);
            }

            json.WriteEndArray();
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("notes");
        foreach (string n in notes) json.WriteStringValue(n);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static List<IPCB_ObjectClass> ReadAllClasses(LiveBoard live)
    {
        var list = new List<IPCB_ObjectClass>();
        IPCB_BoardIterator it = live.Board.BoardIterator_Create();
        if (it == null) return list;
        try
        {
            it.AddFilter_ObjectSet(new TObjectSet(TObjectId.eClassObject));
            it.AddFilter_AllLayers();
            for (IPCB_Primitive prim = it.FirstPCBObject(); prim != null; prim = it.NextPCBObject())
            {
                if (prim is IPCB_ObjectClass cls) list.Add(cls);
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref it);
        }

        return list;
    }

    private static List<IPCB_DifferentialPair> ReadAllDiffPairs(LiveBoard live)
    {
        var list = new List<IPCB_DifferentialPair>();
        IPCB_BoardIterator it = live.Board.BoardIterator_Create();
        if (it == null) return list;
        try
        {
            it.AddFilter_ObjectSet(new TObjectSet(TObjectId.eDifferentialPairObject));
            it.AddFilter_AllLayers();
            for (IPCB_Primitive prim = it.FirstPCBObject(); prim != null; prim = it.NextPCBObject())
            {
                if (prim is IPCB_DifferentialPair dp) list.Add(dp);
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref it);
        }

        return list;
    }

    private static Dictionary<string, IPCB_Net> ReadAllNetsByName(LiveBoard live)
    {
        var map = new Dictionary<string, IPCB_Net>(StringComparer.OrdinalIgnoreCase);
        IPCB_BoardIterator it = live.Board.BoardIterator_Create();
        if (it == null) return map;
        try
        {
            it.AddFilter_ObjectSet(new TObjectSet(TObjectId.eNetObject));
            it.AddFilter_AllLayers();
            for (IPCB_Primitive prim = it.FirstPCBObject(); prim != null; prim = it.NextPCBObject())
            {
                if (prim is IPCB_Net net && net.GetState_Name() is string n && n.Length > 0)
                {
                    map[n] = net;
                }
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref it);
        }

        return map;
    }

    private static List<string> ReadClassMembers(LiveBoard live, IPCB_ObjectClass cls)
    {
        var members = new List<string>();
        if (cls.GetState_MemberKind() == TClassMemberKind.eClassMemberKind_Layer)
        {
            IPCB_LayerStack_V7 stack = live.Board.GetState_LayerStack_V7();
            for (IPCB_LayerObject_V7? l = stack.FirstLayer(); l != null; l = stack.NextLayer(l))
            {
                TV6_Layer v6 = l.V6_LayerID();
                if (cls.IsLayerMember(v6))
                {
                    string tok = live.LayerToken(l.V7_LayerID());
                    if (tok.Length > 0 && !members.Contains(tok, StringComparer.OrdinalIgnoreCase)) members.Add(tok);
                }
            }

            return members;
        }

        if (cls is IPCB_ObjectClass2 cls2)
        {
            int count = cls2.GetState_MembersCount();
            for (int i = 0; i < count; i++)
            {
                string m = cls2.GetState_MemberName(i) ?? string.Empty;
                if (m.Length > 0) members.Add(m);
            }

            return members;
        }

        for (int i = 0; i < 4096; i++)
        {
            string m = cls.GetState_MemberName(i) ?? string.Empty;
            if (m.Length == 0) break;
            members.Add(m);
        }

        return members;
    }

    private static void AddMembersToClass(LiveBoard live, IPCB_ObjectClass cls, IEnumerable<string> members)
    {
        bool isLayer = cls.GetState_MemberKind() == TClassMemberKind.eClassMemberKind_Layer;
        foreach (string raw in members)
        {
            string m = raw.Trim();
            if (m.Length == 0) continue;
            if (isLayer)
            {
                if (ResolveV6Layer(live, m) is TV6_Layer v6) cls.AddLayerMember(v6);
            }
            else
            {
                cls.AddMemberByName(m);
            }
        }
    }

    private static void ValidateLayerMembers(LiveBoard live, string kindStr, List<string> members, List<string> problems)
    {
        if (kindStr != "LAYER") return;
        foreach (string m in members)
        {
            if (ResolveV6Layer(live, m) == null)
            {
                problems.Add("Layer " + SchEdit.Quote(m) + " is not an active copper layer on this board.");
            }
        }
    }

    private static TV6_Layer? ResolveV6Layer(LiveBoard live, string token)
    {
        string normalized = LayerTokens.Parse(token) ?? LayerTokens.Normalize(token);
        IPCB_LayerStack_V7 stack = live.Board.GetState_LayerStack_V7();
        for (IPCB_LayerObject_V7? l = stack.FirstLayer(); l != null; l = stack.NextLayer(l))
        {
            string tok = live.LayerToken(l.V7_LayerID());
            if (string.Equals(tok, normalized, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(tok, token.Trim(), StringComparison.OrdinalIgnoreCase))
            {
                return l.V6_LayerID();
            }
        }

        return null;
    }

    private static string ParseOptionalKindFilter(string? rawKindFilter)
    {
        if (rawKindFilter == null) return string.Empty;
        string canonical = RuleNames.CanonicalClassMemberKind(rawKindFilter);
        if (canonical.Length == 0 || !TryParseClassMemberKind(canonical, out _))
        {
            throw OperationException.BadInput("Invalid pcb_class.member_kind " + SchEdit.Quote(rawKindFilter) + "; use NET, COMPONENT, DIFFERENTIAL_PAIR, PAD, LAYER, POLYGON, FROM_TO, DESIGN_CHANNEL, SPLIT_PLANE, OBJECT_CLASS, SIGNAL, XNET, or XNET_CLASS.");
        }

        return canonical;
    }

    private static List<string> DedupeStrings(IEnumerable<string> items)
    {
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var result = new List<string>();
        foreach (string item in items)
        {
            string trimmed = item.Trim();
            if (trimmed.Length > 0 && seen.Add(trimmed))
            {
                result.Add(trimmed);
            }
        }

        return result;
    }

    private static void CheckDiffPairNetConflicts(
        List<IPCB_DifferentialPair> allDiffPairs,
        IPCB_DifferentialPair? exclude,
        string posName,
        string negName,
        List<string> problems)
    {
        foreach (IPCB_DifferentialPair dp in allDiffPairs)
        {
            if (exclude != null && ReferenceEquals(dp, exclude)) continue;
            string existingName = dp.GetState_Name() ?? "(unnamed)";
            string dpPos = dp.GetState_PositiveNet()?.GetState_Name() ?? string.Empty;
            string dpNeg = dp.GetState_NegativeNet()?.GetState_Name() ?? string.Empty;
            if (posName.Length > 0 && (string.Equals(posName, dpPos, StringComparison.OrdinalIgnoreCase) || string.Equals(posName, dpNeg, StringComparison.OrdinalIgnoreCase)))
            {
                problems.Add("Net " + SchEdit.Quote(posName) + " already belongs to differential pair " + SchEdit.Quote(existingName) + ".");
            }

            if (negName.Length > 0 && !string.Equals(negName, posName, StringComparison.OrdinalIgnoreCase) &&
                (string.Equals(negName, dpPos, StringComparison.OrdinalIgnoreCase) || string.Equals(negName, dpNeg, StringComparison.OrdinalIgnoreCase)))
            {
                problems.Add("Net " + SchEdit.Quote(negName) + " already belongs to differential pair " + SchEdit.Quote(existingName) + ".");
            }
        }
    }

    private static IPCB_ObjectClass? FindClass(List<IPCB_ObjectClass> classes, string idOrName, string kindFilter)
    {
        List<IPCB_ObjectClass> scope = (string.IsNullOrEmpty(kindFilter)
            ? classes
            : classes.Where(c => string.Equals(RuleNames.CanonicalClassMemberKind(c.GetState_MemberKind().ToString()), kindFilter, StringComparison.OrdinalIgnoreCase)))
            .ToList();

        IPCB_ObjectClass? byId = scope.FirstOrDefault(c => string.Equals(BoardObjects.IdOf(c), idOrName, StringComparison.OrdinalIgnoreCase));
        if (byId != null) return byId;

        List<IPCB_ObjectClass> nonSuperMatches = scope
            .Where(c => !c.GetState_SuperClass() && string.Equals(c.GetState_Name(), idOrName, StringComparison.OrdinalIgnoreCase))
            .ToList();
        if (nonSuperMatches.Count == 1) return nonSuperMatches[0];
        if (nonSuperMatches.Count > 1)
        {
            string kinds = string.Join(", ", nonSuperMatches.Select(c => RuleNames.CanonicalClassMemberKind(c.GetState_MemberKind().ToString())).Distinct(StringComparer.Ordinal));
            throw OperationException.BadInput("Multiple PCB classes are named " + SchEdit.Quote(idOrName) + " (kinds: " + kinds + "). Specify pcb_class.member_kind or pcb_class.id to disambiguate.");
        }

        List<IPCB_ObjectClass> anyMatches = scope
            .Where(c => string.Equals(c.GetState_Name(), idOrName, StringComparison.OrdinalIgnoreCase))
            .ToList();
        if (anyMatches.Count == 1) return anyMatches[0];
        if (anyMatches.Count > 1)
        {
            string kinds = string.Join(", ", anyMatches.Select(c => RuleNames.CanonicalClassMemberKind(c.GetState_MemberKind().ToString())).Distinct(StringComparer.Ordinal));
            throw OperationException.BadInput("Multiple PCB classes are named " + SchEdit.Quote(idOrName) + " (kinds: " + kinds + "). Specify pcb_class.member_kind or pcb_class.id to disambiguate.");
        }

        return null;
    }

    private static IPCB_DifferentialPair? FindDiffPair(List<IPCB_DifferentialPair> pairs, string idOrName) =>
        pairs.FirstOrDefault(d => string.Equals(BoardObjects.IdOf(d), idOrName, StringComparison.OrdinalIgnoreCase)) ??
        pairs.FirstOrDefault(d => string.Equals(d.GetState_Name(), idOrName, StringComparison.OrdinalIgnoreCase));

    private static List<string> ReadStringList(JsonElement obj, string field)
    {
        var list = new List<string>();
        if (!obj.TryGetProperty(field, out JsonElement el) || el.ValueKind != JsonValueKind.Array) return list;
        foreach (JsonElement item in el.EnumerateArray())
        {
            if (item.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(item.GetString()))
            {
                list.Add(item.GetString()!.Trim());
            }
        }

        return list;
    }

    private static HashSet<string>? ReadStringSet(JsonElement obj, string field, Func<string, string> normalize)
    {
        List<string> list = ReadStringList(obj, field);
        if (list.Count == 0) return null;
        return new HashSet<string>(list.Select(normalize), StringComparer.OrdinalIgnoreCase);
    }

    private static bool TryParseClassMemberKind(string canonical, out TClassMemberKind kind)
    {
        kind = TClassMemberKind.eClassMemberKind_Net;
        switch (canonical)
        {
            case "NET": kind = TClassMemberKind.eClassMemberKind_Net; return true;
            case "COMPONENT": kind = TClassMemberKind.eClassMemberKind_Component; return true;
            case "FROM_TO": kind = TClassMemberKind.eClassMemberKind_FromTo; return true;
            case "PAD": kind = TClassMemberKind.eClassMemberKind_Pad; return true;
            case "LAYER": kind = TClassMemberKind.eClassMemberKind_Layer; return true;
            case "DESIGN_CHANNEL": kind = TClassMemberKind.eClassMemberKind_DesignChannel; return true;
            case "DIFFERENTIAL_PAIR": kind = TClassMemberKind.eClassMemberKind_DifferentialPair; return true;
            case "POLYGON": kind = TClassMemberKind.eClassMemberKind_Polygon; return true;
            case "SPLIT_PLANE": kind = TClassMemberKind.eClassMemberKind_SplitPlane; return true;
            case "OBJECT_CLASS": kind = TClassMemberKind.eClassMemberKind_ObjectClass; return true;
            case "SIGNAL": kind = TClassMemberKind.eClassMemberKind_Signal; return true;
            case "XNET": kind = TClassMemberKind.eClassMemberKind_xNet; return true;
            case "XNET_CLASS": kind = TClassMemberKind.eClassMemberKind_xNetClass; return true;
            default: return false;
        }
    }
}
