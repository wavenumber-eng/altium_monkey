using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using AgentMonkey.Core.Operations;

namespace AgentMonkey.Core.Verification;

/// <summary>
/// Pure, host-free planning and normalization helpers for headless
/// Schematic-to-PCB ECO (<c>update_pcb</c>) and component linking
/// (<c>link_components</c>).
/// </summary>
public static class EcoPlanEngine
{
    public static readonly IReadOnlyCollection<string> CanonicalModificationKinds = new HashSet<string>(StringComparer.Ordinal)
    {
        "add_component",
        "remove_component",
        "change_component_designator",
        "change_component_comment",
        "change_component_footprint",
        "change_component_parameter",
        "add_component_parameter",
        "remove_component_parameter",
        "add_net",
        "remove_net",
        "rename_net",
        "change_pad_net",
        "add_pin_to_net",
        "remove_pin_from_net",
        "add_component_class",
        "remove_component_class",
        "add_component_class_member",
        "remove_component_class_member",
        "add_net_class",
        "remove_net_class",
        "add_net_class_member",
        "remove_net_class_member",
        "add_diff_pair",
        "remove_diff_pair",
        "add_room",
        "remove_room",
        "modify_room",
        "add_rule",
        "remove_rule",
        "modify_rule",
        "other",
    };

    /// <summary>
    /// Compiled schematic component snapshot. For multi-channel designs,
    /// <see cref="UniqueId"/> is the compiled flattened <c>DM_UniqueId()</c>
    /// and <see cref="Designator"/> is the physical designator.
    /// </summary>
    public sealed record SchComponentInfo(
        string Designator,
        string UniqueId,
        string HierarchicalPath,
        string Footprint,
        string DocumentPath,
        bool HasPcbPresence = true);

    public sealed record PcbComponentInfo(
        string Designator,
        string ObjectId,
        string Footprint,
        string SourceUniqueId);

    public sealed record ExplicitLinkSpec(
        string? SchUniqueId,
        string? Designator,
        string PcbId);

    public sealed record PlannedLink(
        string Designator,
        string SchUniqueId,
        string PcbId,
        string PreviousSourceUniqueId,
        string SourceHierarchicalPath,
        string MatchBasis);

    public sealed record AmbiguousLink(
        string Designator,
        IReadOnlyList<string> SchematicUniqueIds,
        IReadOnlyList<string> PcbIds,
        string Reason);

    public sealed record UnmatchedSchematic(
        string Designator,
        string SchUniqueId,
        string Footprint,
        string DocumentPath);

    public sealed record UnmatchedPcb(
        string Designator,
        string PcbId,
        string Footprint,
        string SourceUniqueId);

    public sealed record LinkPlan(
        IReadOnlyList<PlannedLink> PlannedLinks,
        int AlreadyLinkedCount,
        IReadOnlyList<AmbiguousLink> Ambiguous,
        IReadOnlyList<UnmatchedSchematic> UnmatchedSchematic,
        IReadOnlyList<UnmatchedPcb> UnmatchedPcb,
        IReadOnlyList<string> Warnings);

    public sealed record EcoModificationItem(
        int Index,
        string Kind,
        string? RawKind,
        string Verb,
        string ObjectDescriptor,
        string Details,
        bool Enabled,
        string Status,
        string? ErrorMessage = null);

    public sealed record EcoSummary(
        int AddedComponents,
        int RemovedComponents,
        int ModifiedComponents,
        int AddedNets,
        int RemovedNets,
        int ModifiedPadNets,
        int AddedClasses,
        int ModifiedClasses,
        int AddedRooms,
        int ModifiedRooms,
        int AddedRules,
        int ModifiedRules,
        int OtherModifications,
        int DisabledCount,
        int FailedCount);

    /// <summary>
    /// Returns sorted distinct designators containing '?' (including multi-part
    /// forms such as <c>U?A</c>), ignoring non-PCB/graphical components.
    /// </summary>
    public static IReadOnlyList<string> FindUnannotatedComponents(IReadOnlyList<SchComponentInfo> schematicComponents)
    {
        if (schematicComponents == null || schematicComponents.Count == 0)
        {
            return Array.Empty<string>();
        }

        return schematicComponents
            .Where(c => c.HasPcbPresence && !string.IsNullOrWhiteSpace(c.Designator) && c.Designator.IndexOf('?') >= 0)
            .Select(c => c.Designator.Trim())
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .OrderBy(d => d, StringComparer.OrdinalIgnoreCase)
            .ToList();
    }

    /// <summary>
    /// Deterministically plans schematic-to-PCB component links without
    /// mutating any design object:
    /// 1. Validates and resolves <paramref name="explicitLinks"/> (atomic: any
    ///    invalid or conflicting explicit link throws <see cref="OperationException"/>
    ///    with HTTP 400 <c>invalid_input</c>).
    /// 2. Preserves already-valid <c>SourceUniqueId</c> links among remaining
    ///    components.
    /// 3. When <paramref name="matchByDesignator"/> is true, matches remaining
    ///    unlinked PCB components (or all remaining PCB components when
    ///    <paramref name="overwriteExistingLinks"/> is true) by unambiguous
    ///    case-insensitive physical designator.
    /// 4. Reports ambiguous designators and remaining unmatched components.
    /// </summary>
    public static LinkPlan PlanComponentLinks(
        IReadOnlyList<SchComponentInfo> schematicComponents,
        IReadOnlyList<PcbComponentInfo> pcbComponents,
        bool matchByDesignator = true,
        bool overwriteExistingLinks = false,
        IReadOnlyList<ExplicitLinkSpec>? explicitLinks = null)
    {
        IReadOnlyList<ExplicitLinkSpec> explicits = explicitLinks ?? Array.Empty<ExplicitLinkSpec>();
        if (!matchByDesignator && explicits.Count == 0)
        {
            throw OperationException.BadInput(
                "link_components requires match_by_designator=true or at least one explicit_links entry.");
        }

        var warnings = new List<string>();
        var schEligible = new List<SchComponentInfo>();
        var schByUid = new Dictionary<string, SchComponentInfo>(StringComparer.OrdinalIgnoreCase);
        var schByDesignator = new Dictionary<string, List<SchComponentInfo>>(StringComparer.OrdinalIgnoreCase);

        foreach (SchComponentInfo sch in schematicComponents ?? Array.Empty<SchComponentInfo>())
        {
            if (!sch.HasPcbPresence)
            {
                continue;
            }

            string uid = TrimOrEmpty(sch.UniqueId);
            if (uid.Length == 0)
            {
                warnings.Add(
                    "Compiled schematic component " + QuoteOrEmpty(sch.Designator) +
                    " has an empty UniqueId and cannot be linked.");
                continue;
            }

            if (schByUid.ContainsKey(uid))
            {
                warnings.Add(
                    "Duplicate compiled schematic UniqueId '" + uid + "' encountered for " +
                    QuoteOrEmpty(sch.Designator) + "; keeping first entry.");
                continue;
            }

            schEligible.Add(sch);
            schByUid[uid] = sch;

            string des = TrimOrEmpty(sch.Designator);
            if (des.Length > 0)
            {
                if (!schByDesignator.TryGetValue(des, out List<SchComponentInfo>? list))
                {
                    list = new List<SchComponentInfo>();
                    schByDesignator[des] = list;
                }

                list.Add(sch);
            }
        }

        var pcbList = new List<PcbComponentInfo>();
        var pcbById = new Dictionary<string, PcbComponentInfo>(StringComparer.OrdinalIgnoreCase);
        foreach (PcbComponentInfo pcb in pcbComponents ?? Array.Empty<PcbComponentInfo>())
        {
            string id = TrimOrEmpty(pcb.ObjectId);
            if (id.Length == 0)
            {
                warnings.Add("PCB component " + QuoteOrEmpty(pcb.Designator) + " has an empty object id and was skipped.");
                continue;
            }

            if (!pcbById.ContainsKey(id))
            {
                pcbById[id] = pcb;
                pcbList.Add(pcb);
            }
        }

        var planned = new List<PlannedLink>();
        var usedSchUids = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var usedPcbIds = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        int alreadyLinkedCount = 0;

        // Phase 1: Validate and apply explicit_links.
        var seenExplicitPcbIds = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var seenExplicitSchUids = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        for (int i = 0; i < explicits.Count; i++)
        {
            ExplicitLinkSpec spec = explicits[i];
            string pcbId = TrimOrEmpty(spec.PcbId);
            string schUid = TrimOrEmpty(spec.SchUniqueId);
            string des = TrimOrEmpty(spec.Designator);

            if (pcbId.Length == 0)
            {
                throw OperationException.BadInput("explicit_links[" + i + "] requires a non-empty pcb_id.");
            }

            if (schUid.Length == 0 && des.Length == 0)
            {
                throw OperationException.BadInput(
                    "explicit_links[" + i + "] for pcb_id '" + pcbId + "' must specify sch_unique_id, designator, or both.");
            }

            if (!pcbById.TryGetValue(pcbId, out PcbComponentInfo? pcb))
            {
                throw OperationException.BadInput(
                    "explicit_links[" + i + "] references unknown pcb_id '" + pcbId + "'.");
            }

            string canonicalPcbId = TrimOrEmpty(pcb.ObjectId);
            if (!seenExplicitPcbIds.Add(canonicalPcbId))
            {
                throw OperationException.BadInput(
                    "explicit_links contains duplicate pcb_id '" + pcbId + "'.");
            }

            SchComponentInfo resolvedSch;
            if (schUid.Length > 0)
            {
                if (!schByUid.TryGetValue(schUid, out SchComponentInfo? byUid))
                {
                    throw OperationException.BadInput(
                        "explicit_links[" + i + "] references unknown sch_unique_id '" + schUid + "'.");
                }

                if (des.Length > 0 && !string.Equals(TrimOrEmpty(byUid.Designator), des, StringComparison.OrdinalIgnoreCase))
                {
                    throw OperationException.BadInput(
                        "explicit_links[" + i + "] for pcb_id '" + pcbId + "' specifies sch_unique_id '" + schUid +
                        "' (designator '" + TrimOrEmpty(byUid.Designator) + "') which does not match designator '" + des + "'.");
                }

                resolvedSch = byUid;
            }
            else
            {
                if (!schByDesignator.TryGetValue(des, out List<SchComponentInfo>? byDes) || byDes.Count == 0)
                {
                    throw OperationException.BadInput(
                        "explicit_links[" + i + "] references unknown schematic designator '" + des + "'.");
                }

                if (byDes.Count > 1)
                {
                    throw OperationException.BadInput(
                        "explicit_links[" + i + "] designator '" + des + "' matches " + byDes.Count +
                        " schematic components; specify sch_unique_id to disambiguate.");
                }

                resolvedSch = byDes[0];
            }

            string canonicalSchUid = TrimOrEmpty(resolvedSch.UniqueId);
            if (!seenExplicitSchUids.Add(canonicalSchUid))
            {
                throw OperationException.BadInput(
                    "explicit_links targets schematic component '" + TrimOrEmpty(resolvedSch.Designator) +
                    "' (" + canonicalSchUid + ") more than once.");
            }

            string prevUid = TrimOrEmpty(pcb.SourceUniqueId);
            if (string.Equals(prevUid, canonicalSchUid, StringComparison.OrdinalIgnoreCase))
            {
                alreadyLinkedCount++;
                usedSchUids.Add(canonicalSchUid);
                usedPcbIds.Add(canonicalPcbId);
                continue;
            }

            if (prevUid.Length > 0 && !overwriteExistingLinks)
            {
                throw OperationException.BadInput(
                    "PCB component '" + TrimOrEmpty(pcb.Designator) + "' (" + canonicalPcbId +
                    ") is already linked to '" + prevUid + "'; pass overwrite_existing_links=true to replace existing links.");
            }

            planned.Add(new PlannedLink(
                TrimOrEmpty(resolvedSch.Designator),
                canonicalSchUid,
                canonicalPcbId,
                prevUid,
                TrimOrEmpty(resolvedSch.HierarchicalPath),
                "explicit"));
            usedSchUids.Add(canonicalSchUid);
            usedPcbIds.Add(canonicalPcbId);
        }

        // Phase 2: Recognize already-valid existing SourceUniqueId links deterministically.
        foreach (PcbComponentInfo pcb in pcbList
            .OrderBy(c => TrimOrEmpty(c.Designator), StringComparer.OrdinalIgnoreCase)
            .ThenBy(c => TrimOrEmpty(c.ObjectId), StringComparer.OrdinalIgnoreCase))
        {
            string pcbId = TrimOrEmpty(pcb.ObjectId);
            if (usedPcbIds.Contains(pcbId))
            {
                continue;
            }

            string prevUid = TrimOrEmpty(pcb.SourceUniqueId);
            if (prevUid.Length == 0)
            {
                continue;
            }

            if (schByUid.TryGetValue(prevUid, out SchComponentInfo? matchedSch))
            {
                string schUid = TrimOrEmpty(matchedSch.UniqueId);
                if (!usedSchUids.Contains(schUid))
                {
                    alreadyLinkedCount++;
                    usedSchUids.Add(schUid);
                    usedPcbIds.Add(pcbId);
                }
                else
                {
                    warnings.Add(
                        "PCB component " + QuoteOrEmpty(pcb.Designator) + " (" + pcbId +
                        ") references schematic UniqueId '" + prevUid + "' which is already claimed by another PCB component.");
                }
            }
        }

        // Phase 3: Match remaining components by unambiguous case-insensitive physical designator.
        var ambiguous = new List<AmbiguousLink>();
        var ambiguousSchUids = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var ambiguousPcbIds = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        if (matchByDesignator)
        {
            var remSchByDes = new Dictionary<string, List<SchComponentInfo>>(StringComparer.OrdinalIgnoreCase);
            foreach (SchComponentInfo sch in schEligible)
            {
                string schUid = TrimOrEmpty(sch.UniqueId);
                string des = TrimOrEmpty(sch.Designator);
                if (usedSchUids.Contains(schUid) || des.Length == 0)
                {
                    continue;
                }

                if (!remSchByDes.TryGetValue(des, out List<SchComponentInfo>? list))
                {
                    list = new List<SchComponentInfo>();
                    remSchByDes[des] = list;
                }

                list.Add(sch);
            }

            var remPcbByDes = new Dictionary<string, List<PcbComponentInfo>>(StringComparer.OrdinalIgnoreCase);
            foreach (PcbComponentInfo pcb in pcbList)
            {
                string pcbId = TrimOrEmpty(pcb.ObjectId);
                string des = TrimOrEmpty(pcb.Designator);
                if (usedPcbIds.Contains(pcbId) || des.Length == 0)
                {
                    continue;
                }

                string prevUid = TrimOrEmpty(pcb.SourceUniqueId);
                if (prevUid.Length > 0 && !overwriteExistingLinks)
                {
                    continue;
                }

                if (!remPcbByDes.TryGetValue(des, out List<PcbComponentInfo>? list))
                {
                    list = new List<PcbComponentInfo>();
                    remPcbByDes[des] = list;
                }

                list.Add(pcb);
            }

            var designatorPlanned = new List<PlannedLink>();
            foreach (string des in remSchByDes.Keys.OrderBy(k => k, StringComparer.OrdinalIgnoreCase))
            {
                if (!remPcbByDes.TryGetValue(des, out List<PcbComponentInfo>? pcbGroup))
                {
                    continue;
                }

                List<SchComponentInfo> schGroup = remSchByDes[des];
                if (schGroup.Count == 1 && pcbGroup.Count == 1)
                {
                    SchComponentInfo sch = schGroup[0];
                    PcbComponentInfo pcb = pcbGroup[0];
                    string schUid = TrimOrEmpty(sch.UniqueId);
                    string pcbId = TrimOrEmpty(pcb.ObjectId);
                    designatorPlanned.Add(new PlannedLink(
                        TrimOrEmpty(sch.Designator),
                        schUid,
                        pcbId,
                        TrimOrEmpty(pcb.SourceUniqueId),
                        TrimOrEmpty(sch.HierarchicalPath),
                        "designator"));
                    usedSchUids.Add(schUid);
                    usedPcbIds.Add(pcbId);
                }
                else
                {
                    List<string> schUids = schGroup
                        .Select(s => TrimOrEmpty(s.UniqueId))
                        .OrderBy(u => u, StringComparer.OrdinalIgnoreCase)
                        .ToList();
                    List<string> pcbIds = pcbGroup
                        .Select(p => TrimOrEmpty(p.ObjectId))
                        .OrderBy(id => id, StringComparer.OrdinalIgnoreCase)
                        .ToList();
                    ambiguous.Add(new AmbiguousLink(
                        TrimOrEmpty(schGroup[0].Designator),
                        schUids,
                        pcbIds,
                        "Designator '" + TrimOrEmpty(schGroup[0].Designator) + "' matches " + schGroup.Count +
                        " schematic component(s) and " + pcbGroup.Count +
                        " PCB component(s); supply explicit_links to disambiguate."));
                    foreach (string u in schUids) ambiguousSchUids.Add(u);
                    foreach (string id in pcbIds) ambiguousPcbIds.Add(id);
                }
            }

            planned.AddRange(designatorPlanned);
        }

        // Phase 4: Collect unmatched schematic and PCB components.
        List<UnmatchedSchematic> unmatchedSch = schEligible
            .Where(s =>
            {
                string u = TrimOrEmpty(s.UniqueId);
                return !usedSchUids.Contains(u) && !ambiguousSchUids.Contains(u);
            })
            .OrderBy(s => TrimOrEmpty(s.Designator), StringComparer.OrdinalIgnoreCase)
            .ThenBy(s => TrimOrEmpty(s.UniqueId), StringComparer.OrdinalIgnoreCase)
            .Select(s => new UnmatchedSchematic(
                TrimOrEmpty(s.Designator),
                TrimOrEmpty(s.UniqueId),
                TrimOrEmpty(s.Footprint),
                TrimOrEmpty(s.DocumentPath)))
            .ToList();

        List<UnmatchedPcb> unmatchedPcb = pcbList
            .Where(p =>
            {
                string id = TrimOrEmpty(p.ObjectId);
                return !usedPcbIds.Contains(id) && !ambiguousPcbIds.Contains(id);
            })
            .OrderBy(p => TrimOrEmpty(p.Designator), StringComparer.OrdinalIgnoreCase)
            .ThenBy(p => TrimOrEmpty(p.ObjectId), StringComparer.OrdinalIgnoreCase)
            .Select(p => new UnmatchedPcb(
                TrimOrEmpty(p.Designator),
                TrimOrEmpty(p.ObjectId),
                TrimOrEmpty(p.Footprint),
                TrimOrEmpty(p.SourceUniqueId)))
            .ToList();

        if (!overwriteExistingLinks)
        {
            int staleCount = unmatchedPcb.Count(p => !string.IsNullOrEmpty(p.SourceUniqueId));
            if (staleCount > 0)
            {
                warnings.Add(
                    staleCount + " unmatched PCB component(s) have a non-empty SourceUniqueId that does not match any remaining schematic component; pass overwrite_existing_links=true to relink them.");
            }
        }

        return new LinkPlan(
            planned,
            alreadyLinkedCount,
            ambiguous,
            unmatchedSch,
            unmatchedPcb,
            warnings);
    }

    /// <summary>
    /// Exact case-insensitive lookup table for Altium <c>RT_Workspace.TModificationKind</c>
    /// enum member names to canonical <c>EcoModificationKind</c> tokens.
    /// </summary>
    private static readonly Dictionary<string, string> AltiumModificationKindMap = new(StringComparer.OrdinalIgnoreCase)
    {
        // Components & component properties/parameters
        ["eModification_AddComponent"] = "add_component",
        ["eModification_RemoveComponent"] = "remove_component",
        ["eModification_ChangeComponentDesignator"] = "change_component_designator",
        ["eModification_ChangeComponentComment"] = "change_component_comment",
        ["eModification_ChangeComponentFootPrint"] = "change_component_footprint",
        ["eModification_ChangePhysicalFootPrint"] = "change_component_footprint",
        ["eModification_AddParameter"] = "add_component_parameter",
        ["eModification_RemoveParameter"] = "remove_component_parameter",
        ["eModification_ChangeParameterName"] = "change_component_parameter",
        ["eModification_ChangeParameterValue"] = "change_component_parameter",
        ["eModification_ChangeParameterType"] = "change_component_parameter",
        ["eModification_ChangeComponentParameters"] = "change_component_parameter",
        ["eModification_ChangeComponentConfigurableParameters"] = "change_component_parameter",
        ["eModification_ChangeFootprintParameters"] = "change_component_parameter",

        // Nets & pin/pad net assignments
        ["eModification_AddNet"] = "add_net",
        ["eModification_RemoveNet"] = "remove_net",
        ["eModification_ChangeNetName"] = "rename_net",
        ["eModification_AddNode"] = "add_pin_to_net",
        ["eModification_RemoveNode"] = "remove_pin_from_net",
        ["eModification_AddSystemDesignPinToNet"] = "add_pin_to_net",
        ["eModification_RemoveSystemDesignPinFromNet"] = "remove_pin_from_net",
        ["eModification_ChangeSystemDesignPinNetName"] = "change_pad_net",

        // Component classes & members
        ["eModification_AddComponentClass"] = "add_component_class",
        ["eModification_RemoveComponentClass"] = "remove_component_class",
        ["eModification_AddComponentClassMember"] = "add_component_class_member",
        ["eModification_RemoveComponentClassMember"] = "remove_component_class_member",

        // Net classes & members
        ["eModification_AddNetClass"] = "add_net_class",
        ["eModification_RemoveNetClass"] = "remove_net_class",
        ["eModification_AddNetClassMember"] = "add_net_class_member",
        ["eModification_RemoveNetClassMember"] = "remove_net_class_member",

        // Differential pairs
        ["eModification_AddDifferentialPair"] = "add_diff_pair",
        ["eModification_RemoveDifferentialPair"] = "remove_diff_pair",

        // Rooms
        ["eModification_AddRoom"] = "add_room",
        ["eModification_RemoveRoom"] = "remove_room",
        ["eModification_ChangeRoom"] = "modify_room",

        // Design rules
        ["eModification_AddRule"] = "add_rule",
        ["eModification_RemoveRule"] = "remove_rule",
        ["eModification_ChangeRule"] = "modify_rule",
    };

    /// <summary>
    /// Normalizes an Altium ECO modification class name, verb, and detail text
    /// into one of the canonical <c>EcoModificationKind</c> tokens.
    /// </summary>
    public static string NormalizeModificationKind(string? rawTypeName, string? verb, string? details)
    {
        string trimmedRaw = TrimOrEmpty(rawTypeName);
        if (trimmedRaw.Length > 0 && AltiumModificationKindMap.TryGetValue(trimmedRaw, out string? mappedEnum))
        {
            return mappedEnum;
        }

        string directRaw = trimmedRaw.ToLowerInvariant();
        if (CanonicalModificationKinds.Contains(directRaw))
        {
            return directRaw;
        }

        string directVerb = TrimOrEmpty(verb).ToLowerInvariant();
        if (CanonicalModificationKinds.Contains(directVerb))
        {
            return directVerb;
        }

        string normalizedType = NormalizeToWords(rawTypeName);
        string? fromType = MatchNormalizedText(normalizedType);
        if (fromType != null)
        {
            return fromType;
        }

        string normalizedVerb = NormalizeToWords(verb);
        string? fromVerb = MatchNormalizedText(normalizedVerb);
        if (fromVerb != null)
        {
            return fromVerb;
        }

        string? fromCombined = MatchNormalizedText((normalizedType + " " + normalizedVerb).Trim());
        if (fromCombined != null)
        {
            return fromCombined;
        }

        string normalizedDetails = NormalizeToWords(details);
        string? fromDetails = MatchNormalizedText(normalizedDetails);
        if (fromDetails != null)
        {
            return fromDetails;
        }

        string? fromVerbDetails = MatchNormalizedText((normalizedVerb + " " + normalizedDetails).Trim());
        return fromVerbDetails ?? "other";
    }

    /// <summary>
    /// Aggregates ECO modification items into an <see cref="EcoSummary"/>.
    /// Category counts cover enabled modifications so the summary reflects the
    /// active ECO scope; disabled items are counted in <c>DisabledCount</c>,
    /// and items with status <c>"error"</c> are counted in <c>FailedCount</c>.
    /// </summary>
    public static EcoSummary SummarizeModifications(IReadOnlyList<EcoModificationItem>? items)
    {
        int addedComponents = 0;
        int removedComponents = 0;
        int modifiedComponents = 0;
        int addedNets = 0;
        int removedNets = 0;
        int modifiedPadNets = 0;
        int addedClasses = 0;
        int modifiedClasses = 0;
        int addedRooms = 0;
        int modifiedRooms = 0;
        int addedRules = 0;
        int modifiedRules = 0;
        int otherModifications = 0;
        int disabledCount = 0;
        int failedCount = 0;

        if (items != null)
        {
            foreach (EcoModificationItem item in items)
            {
                if (string.Equals(item.Status, "error", StringComparison.OrdinalIgnoreCase))
                {
                    failedCount++;
                }

                if (!item.Enabled)
                {
                    disabledCount++;
                    continue;
                }

                switch (TrimOrEmpty(item.Kind).ToLowerInvariant())
                {
                    case "add_component":
                        addedComponents++;
                        break;
                    case "remove_component":
                        removedComponents++;
                        break;
                    case "change_component_designator":
                    case "change_component_comment":
                    case "change_component_footprint":
                    case "change_component_parameter":
                    case "add_component_parameter":
                    case "remove_component_parameter":
                        modifiedComponents++;
                        break;
                    case "add_net":
                        addedNets++;
                        break;
                    case "remove_net":
                        removedNets++;
                        break;
                    case "rename_net":
                    case "change_pad_net":
                    case "add_pin_to_net":
                    case "remove_pin_from_net":
                        modifiedPadNets++;
                        break;
                    case "add_component_class":
                    case "add_net_class":
                    case "add_diff_pair":
                        addedClasses++;
                        break;
                    case "remove_component_class":
                    case "add_component_class_member":
                    case "remove_component_class_member":
                    case "remove_net_class":
                    case "add_net_class_member":
                    case "remove_net_class_member":
                    case "remove_diff_pair":
                        modifiedClasses++;
                        break;
                    case "add_room":
                        addedRooms++;
                        break;
                    case "remove_room":
                    case "modify_room":
                        modifiedRooms++;
                        break;
                    case "add_rule":
                        addedRules++;
                        break;
                    case "remove_rule":
                    case "modify_rule":
                        modifiedRules++;
                        break;
                    default:
                        otherModifications++;
                        break;
                }
            }
        }

        return new EcoSummary(
            addedComponents,
            removedComponents,
            modifiedComponents,
            addedNets,
            removedNets,
            modifiedPadNets,
            addedClasses,
            modifiedClasses,
            addedRooms,
            modifiedRooms,
            addedRules,
            modifiedRules,
            otherModifications,
            disabledCount,
            failedCount);
    }

    private static string? MatchNormalizedText(string text)
    {
        if (string.IsNullOrEmpty(text))
        {
            return null;
        }

        string padded = (" " + text + " ").Replace(" foot print ", " footprint ", StringComparison.Ordinal);
        bool hasAdd = ContainsWord(padded, "add") || ContainsWord(padded, "create");
        bool hasRemove = ContainsWord(padded, "remove") || ContainsWord(padded, "delete");
        bool hasChange = ContainsWord(padded, "change") || ContainsWord(padded, "modify") || ContainsWord(padded, "update") || ContainsWord(padded, "set");
        bool hasRename = ContainsWord(padded, "rename");

        // Rooms
        if (ContainsWord(padded, "room") || ContainsWord(padded, "rooms"))
        {
            if (hasAdd) return "add_room";
            if (hasRemove) return "remove_room";
            if (hasChange || hasRename) return "modify_room";
        }

        // Design rules
        if (ContainsWord(padded, "rule") || ContainsWord(padded, "rules"))
        {
            if (hasAdd) return "add_rule";
            if (hasRemove) return "remove_rule";
            if (hasChange || hasRename) return "modify_rule";
        }

        // Differential pairs
        if ((ContainsWord(padded, "differential") || ContainsWord(padded, "diff")) &&
            (ContainsWord(padded, "pair") || ContainsWord(padded, "pairs")))
        {
            if (hasAdd) return "add_diff_pair";
            if (hasRemove) return "remove_diff_pair";
        }

        // Component classes and members (must come before component checks)
        if (ContainsWord(padded, "component") && (ContainsWord(padded, "class") || ContainsWord(padded, "classes")))
        {
            bool hasMember = ContainsWord(padded, "member") || ContainsWord(padded, "members");
            if (hasMember)
            {
                if (hasAdd) return "add_component_class_member";
                if (hasRemove) return "remove_component_class_member";
            }

            if (hasAdd) return "add_component_class";
            if (hasRemove) return "remove_component_class";
        }

        // Net classes and members (must come before net checks)
        if ((ContainsWord(padded, "net") || ContainsWord(padded, "nets")) &&
            (ContainsWord(padded, "class") || ContainsWord(padded, "classes")))
        {
            bool hasMember = ContainsWord(padded, "member") || ContainsWord(padded, "members");
            if (hasMember)
            {
                if (hasAdd) return "add_net_class_member";
                if (hasRemove) return "remove_net_class_member";
            }

            if (hasAdd) return "add_net_class";
            if (hasRemove) return "remove_net_class";
        }

        // Pin / pad net assignments (must come before generic net add/remove)
        bool hasPinOrPad = ContainsWord(padded, "pin") || ContainsWord(padded, "pins") ||
                           ContainsWord(padded, "pad") || ContainsWord(padded, "pads");
        bool hasNet = ContainsWord(padded, "net") || ContainsWord(padded, "nets");
        if (hasPinOrPad && hasNet)
        {
            if (hasAdd) return "add_pin_to_net";
            if (hasRemove) return "remove_pin_from_net";
            if (hasChange) return "change_pad_net";
        }

        // Component properties / parameters (must come before generic component add/remove)
        if (ContainsWord(padded, "component") || ContainsWord(padded, "components"))
        {
            if (ContainsWord(padded, "parameter") || ContainsWord(padded, "parameters"))
            {
                if (hasAdd) return "add_component_parameter";
                if (hasRemove) return "remove_component_parameter";
                if (hasChange) return "change_component_parameter";
            }

            if (ContainsWord(padded, "designator")) return "change_component_designator";
            if (ContainsWord(padded, "comment")) return "change_component_comment";
            if (ContainsWord(padded, "footprint") || ContainsWord(padded, "pattern")) return "change_component_footprint";

            if (hasAdd) return "add_component";
            if (hasRemove) return "remove_component";
        }

        // Standalone component-property verbs without the word "component"
        // Check parameter(s) before footprint so "Change Footprint Parameters" maps to change_component_parameter.
        if (ContainsWord(padded, "parameter") || ContainsWord(padded, "parameters"))
        {
            if (hasAdd) return "add_component_parameter";
            if (hasRemove) return "remove_component_parameter";
            if (hasChange) return "change_component_parameter";
        }

        if (ContainsWord(padded, "footprint") && hasChange) return "change_component_footprint";
        if (ContainsWord(padded, "designator") && (hasChange || hasRename)) return "change_component_designator";
        if (ContainsWord(padded, "comment") && hasChange) return "change_component_comment";

        // Nets
        if (hasNet)
        {
            if (hasRename || (hasChange && ContainsWord(padded, "name"))) return "rename_net";
            if (hasAdd) return "add_net";
            if (hasRemove) return "remove_net";
        }

        return null;
    }

    private static bool ContainsWord(string padded, string word) =>
        padded.IndexOf(" " + word + " ", StringComparison.Ordinal) >= 0;

    private static string NormalizeToWords(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        string s = raw!.Trim();
        var sb = new StringBuilder(s.Length + 16);
        bool prevSep = true;
        bool prevLower = false;

        for (int i = 0; i < s.Length; i++)
        {
            char c = s[i];
            if (char.IsLetterOrDigit(c))
            {
                if (char.IsUpper(c) && prevLower && !prevSep)
                {
                    sb.Append(' ');
                }

                sb.Append(char.ToLowerInvariant(c));
                prevSep = false;
                prevLower = char.IsLower(c) || char.IsDigit(c);
            }
            else
            {
                if (!prevSep)
                {
                    sb.Append(' ');
                    prevSep = true;
                }

                prevLower = false;
            }
        }

        return sb.ToString().Trim();
    }

    private static string TrimOrEmpty(string? value) =>
        string.IsNullOrWhiteSpace(value) ? string.Empty : value!.Trim();

    private static string QuoteOrEmpty(string? value) =>
        string.IsNullOrWhiteSpace(value) ? "(unnamed)" : "'" + value!.Trim() + "'";
}
