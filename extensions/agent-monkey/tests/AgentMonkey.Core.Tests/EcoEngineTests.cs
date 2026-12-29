using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.Json;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Reports;
using AgentMonkey.Core.Verification;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class EcoEngineTests
{
    // -----------------------------------------------------------------------
    // SchPcbDiffEngine: unlinked_on_pcb & HTML report findings
    // -----------------------------------------------------------------------

    [Fact]
    public void SchPcbDiff_DetectsUnlinkedOnPcb_MarksOutOfSync_AndRendersReportFindings()
    {
        var schComps = new[]
        {
            new SchPcbDiffEngine.SchComponentSnapshot("R1", "0603", "10k", "SCH-UID-1", @"C:\Work\Main.SchDoc"),
            new SchPcbDiffEngine.SchComponentSnapshot("C1", "0402", "100nF", "SCH-UID-2", @"C:\Work\Main.SchDoc"),
            new SchPcbDiffEngine.SchComponentSnapshot("LOGO1", string.Empty, "Graphic", "SCH-UID-3", @"C:\Work\Main.SchDoc", Fitted: true, HasPcbPresence: false),
        };
        var pcbComps = new[]
        {
            new SchPcbDiffEngine.PcbComponentSnapshot("R1", "0603", "10k", string.Empty, "{PCB-R1}"),
            new SchPcbDiffEngine.PcbComponentSnapshot("C1", "0402", "100nF", "SCH-UID-2", "{PCB-C1}"),
        };

        SchPcbDiffEngine.DiffResult result = SchPcbDiffEngine.Compare(
            schComps,
            pcbComps,
            Array.Empty<string>(),
            Array.Empty<string>(),
            Array.Empty<SchPcbDiffEngine.SchPinNetBinding>(),
            Array.Empty<SchPcbDiffEngine.PcbPadNetBinding>());

        Assert.False(result.IsInSync);
        Assert.Empty(result.ComponentDiffs);
        SchPcbDiffEngine.UnlinkedComponent unlinked = Assert.Single(result.UnlinkedOnPcb);
        Assert.Equal("R1", unlinked.Designator);
        Assert.Equal("SCH-UID-1", unlinked.SchematicUniqueId);
        Assert.Equal("{PCB-R1}", unlinked.PcbObjectId);
        Assert.Equal(@"C:\Work\Main.SchDoc", unlinked.SchematicDocument);
        Assert.Contains("link_components", unlinked.Details, StringComparison.Ordinal);

        string payloadJson = SchPcbDiffEngine.BuildReportPayloadJson(@"C:\Work\Board.PrjPcb", @"C:\Work\Board.PcbDoc", string.Empty, result);
        using JsonDocument doc = JsonDocument.Parse(payloadJson);
        JsonElement root = doc.RootElement;
        Assert.Contains("1 unlinked PCB component", root.GetProperty("summary").GetString(), StringComparison.Ordinal);

        JsonElement finding = Assert.Single(root.GetProperty("findings").EnumerateArray());
        Assert.Equal("unlinked_on_pcb", finding.GetProperty("category").GetString());
        Assert.Equal("warning", finding.GetProperty("severity").GetString());
        Assert.Equal("{PCB-R1}", finding.GetProperty("object_ids")[0].GetString());

        string html = ReportRenderer.Render(root);
        Assert.Contains("OUT OF SYNC", html, StringComparison.Ordinal);
        Assert.DoesNotContain(">IN SYNC<", html, StringComparison.Ordinal);
        Assert.Contains("R1 — unlinked on PCB", html, StringComparison.Ordinal);
    }

    // -----------------------------------------------------------------------
    // EcoPlanEngine: FindUnannotatedComponents
    // -----------------------------------------------------------------------

    [Fact]
    public void FindUnannotatedComponents_CatchesSingleAndMultiPartQuestionMarks_SkipsGraphical()
    {
        var schComps = new[]
        {
            new EcoPlanEngine.SchComponentInfo("R1", "U1", string.Empty, "0603", @"C:\Work\A.SchDoc"),
            new EcoPlanEngine.SchComponentInfo("U?A", "U2", string.Empty, "SOIC-8", @"C:\Work\A.SchDoc"),
            new EcoPlanEngine.SchComponentInfo("R?", "U3", string.Empty, "0603", @"C:\Work\A.SchDoc"),
            new EcoPlanEngine.SchComponentInfo("r?", "U4", string.Empty, "0603", @"C:\Work\A.SchDoc"),
            new EcoPlanEngine.SchComponentInfo("LOGO?", "U5", string.Empty, string.Empty, @"C:\Work\A.SchDoc", HasPcbPresence: false),
        };

        IReadOnlyList<string> unannotated = EcoPlanEngine.FindUnannotatedComponents(schComps);
        Assert.Equal(new[] { "R?", "U?A" }, unannotated);
    }

    // -----------------------------------------------------------------------
    // EcoPlanEngine: PlanComponentLinks
    // -----------------------------------------------------------------------

    [Fact]
    public void PlanComponentLinks_MatchesByDesignator_SkipsAlreadyLinked_AndReportsUnmatched()
    {
        var sch = new[]
        {
            new EcoPlanEngine.SchComponentInfo("R1", "UID-R1", @"\Top", "0603", @"C:\Work\Top.SchDoc"),
            new EcoPlanEngine.SchComponentInfo("C1", "UID-C1", @"\Top", "0402", @"C:\Work\Top.SchDoc"),
            new EcoPlanEngine.SchComponentInfo("U1", "UID-U1", @"\Top", "QFN-16", @"C:\Work\Top.SchDoc"),
        };
        var pcb = new[]
        {
            new EcoPlanEngine.PcbComponentInfo("r1", "{PCB-R1}", "0603", string.Empty),
            new EcoPlanEngine.PcbComponentInfo("C1", "{PCB-C1}", "0402", "UID-C1"),
            new EcoPlanEngine.PcbComponentInfo("TP1", "{PCB-TP1}", "TP", string.Empty),
        };

        EcoPlanEngine.LinkPlan plan = EcoPlanEngine.PlanComponentLinks(sch, pcb);

        Assert.Equal(1, plan.AlreadyLinkedCount);
        EcoPlanEngine.PlannedLink link = Assert.Single(plan.PlannedLinks);
        Assert.Equal("R1", link.Designator);
        Assert.Equal("UID-R1", link.SchUniqueId);
        Assert.Equal("{PCB-R1}", link.PcbId);
        Assert.Equal(string.Empty, link.PreviousSourceUniqueId);
        Assert.Equal(@"\Top", link.SourceHierarchicalPath);
        Assert.Equal("designator", link.MatchBasis);

        Assert.Empty(plan.Ambiguous);
        Assert.Equal("U1", Assert.Single(plan.UnmatchedSchematic).Designator);
        Assert.Equal("TP1", Assert.Single(plan.UnmatchedPcb).Designator);
    }

    [Fact]
    public void PlanComponentLinks_ExplicitLinkOverridesAndAllowsOverwriteWhenRequested()
    {
        var sch = new[]
        {
            new EcoPlanEngine.SchComponentInfo("R1", "UID-R1", @"\Ch1", "0603", @"C:\Work\Ch.SchDoc"),
            new EcoPlanEngine.SchComponentInfo("R2", "UID-R2", @"\Ch2", "0603", @"C:\Work\Ch.SchDoc"),
        };
        var pcb = new[]
        {
            new EcoPlanEngine.PcbComponentInfo("R_OLD", "{PCB-1}", "0603", "STALE-UID"),
            new EcoPlanEngine.PcbComponentInfo("R2", "{PCB-2}", "0603", string.Empty),
        };

        // Without overwriteExistingLinks, overwriting a non-empty SourceUniqueId is refused.
        OperationException refused = Assert.Throws<OperationException>(() =>
            EcoPlanEngine.PlanComponentLinks(
                sch,
                pcb,
                matchByDesignator: true,
                overwriteExistingLinks: false,
                explicitLinks: new[] { new EcoPlanEngine.ExplicitLinkSpec("UID-R1", "R1", "{PCB-1}") }));
        Assert.Equal(400, refused.Status);
        Assert.Equal("invalid_input", refused.Code);

        // With overwriteExistingLinks=true, explicit override succeeds and remaining R2 links by designator.
        EcoPlanEngine.LinkPlan plan = EcoPlanEngine.PlanComponentLinks(
            sch,
            pcb,
            matchByDesignator: true,
            overwriteExistingLinks: true,
            explicitLinks: new[] { new EcoPlanEngine.ExplicitLinkSpec("UID-R1", "R1", "{PCB-1}") });

        Assert.Equal(2, plan.PlannedLinks.Count);
        Assert.Equal("explicit", plan.PlannedLinks[0].MatchBasis);
        Assert.Equal("STALE-UID", plan.PlannedLinks[0].PreviousSourceUniqueId);
        Assert.Equal("UID-R1", plan.PlannedLinks[0].SchUniqueId);
        Assert.Equal("designator", plan.PlannedLinks[1].MatchBasis);
        Assert.Equal("UID-R2", plan.PlannedLinks[1].SchUniqueId);
        Assert.Empty(plan.UnmatchedSchematic);
        Assert.Empty(plan.UnmatchedPcb);
    }

    [Fact]
    public void PlanComponentLinks_ReportsAmbiguityWithoutGuessing()
    {
        var sch = new[]
        {
            new EcoPlanEngine.SchComponentInfo("R1", "UID-A", @"\S1", "0603", @"C:\Work\S1.SchDoc"),
            new EcoPlanEngine.SchComponentInfo("R1", "UID-B", @"\S2", "0603", @"C:\Work\S2.SchDoc"),
        };
        var pcb = new[]
        {
            new EcoPlanEngine.PcbComponentInfo("R1", "{PCB-1}", "0603", string.Empty),
            new EcoPlanEngine.PcbComponentInfo("R1", "{PCB-2}", "0603", string.Empty),
        };

        EcoPlanEngine.LinkPlan plan = EcoPlanEngine.PlanComponentLinks(sch, pcb);

        Assert.Empty(plan.PlannedLinks);
        EcoPlanEngine.AmbiguousLink amb = Assert.Single(plan.Ambiguous);
        Assert.Equal("R1", amb.Designator);
        Assert.Equal(new[] { "UID-A", "UID-B" }, amb.SchematicUniqueIds);
        Assert.Equal(new[] { "{PCB-1}", "{PCB-2}" }, amb.PcbIds);
        Assert.Empty(plan.UnmatchedSchematic);
        Assert.Empty(plan.UnmatchedPcb);
    }

    [Fact]
    public void PlanComponentLinks_RefusesInvalidExplicitSpecsAndEmptyMode()
    {
        var sch = new[]
        {
            new EcoPlanEngine.SchComponentInfo("R1", "UID-R1", string.Empty, "0603", @"C:\Work\Top.SchDoc"),
            new EcoPlanEngine.SchComponentInfo("R2", "UID-R2", string.Empty, "0603", @"C:\Work\Top.SchDoc"),
        };
        var pcb = new[]
        {
            new EcoPlanEngine.PcbComponentInfo("R1", "{PCB-1}", "0603", string.Empty),
            new EcoPlanEngine.PcbComponentInfo("R2", "{PCB-2}", "0603", string.Empty),
        };

        // match_by_designator: false with empty explicit_links
        OperationException noMode = Assert.Throws<OperationException>(() =>
            EcoPlanEngine.PlanComponentLinks(sch, pcb, matchByDesignator: false, explicitLinks: Array.Empty<EcoPlanEngine.ExplicitLinkSpec>()));
        Assert.Equal(400, noMode.Status);
        Assert.Equal("invalid_input", noMode.Code);

        // Missing both sch_unique_id and designator
        OperationException missingTarget = Assert.Throws<OperationException>(() =>
            EcoPlanEngine.PlanComponentLinks(sch, pcb, explicitLinks: new[] { new EcoPlanEngine.ExplicitLinkSpec(null, null, "{PCB-1}") }));
        Assert.Equal("invalid_input", missingTarget.Code);

        // Mismatched sch_unique_id and designator
        OperationException mismatch = Assert.Throws<OperationException>(() =>
            EcoPlanEngine.PlanComponentLinks(sch, pcb, explicitLinks: new[] { new EcoPlanEngine.ExplicitLinkSpec("UID-R1", "R2", "{PCB-1}") }));
        Assert.Equal("invalid_input", mismatch.Code);

        // Duplicate pcb_id
        OperationException dupPcb = Assert.Throws<OperationException>(() =>
            EcoPlanEngine.PlanComponentLinks(sch, pcb, explicitLinks: new[]
            {
                new EcoPlanEngine.ExplicitLinkSpec("UID-R1", null, "{PCB-1}"),
                new EcoPlanEngine.ExplicitLinkSpec("UID-R2", null, "{PCB-1}"),
            }));
        Assert.Equal("invalid_input", dupPcb.Code);

        // Duplicate schematic target
        OperationException dupSch = Assert.Throws<OperationException>(() =>
            EcoPlanEngine.PlanComponentLinks(sch, pcb, explicitLinks: new[]
            {
                new EcoPlanEngine.ExplicitLinkSpec("UID-R1", null, "{PCB-1}"),
                new EcoPlanEngine.ExplicitLinkSpec(null, "R1", "{PCB-2}"),
            }));
        Assert.Equal("invalid_input", dupSch.Code);

        // Unknown pcb_id
        OperationException unknownPcb = Assert.Throws<OperationException>(() =>
            EcoPlanEngine.PlanComponentLinks(sch, pcb, explicitLinks: new[] { new EcoPlanEngine.ExplicitLinkSpec("UID-R1", null, "{PCB-999}") }));
        Assert.Equal("invalid_input", unknownPcb.Code);

        // Unknown schematic target
        OperationException unknownSch = Assert.Throws<OperationException>(() =>
            EcoPlanEngine.PlanComponentLinks(sch, pcb, explicitLinks: new[] { new EcoPlanEngine.ExplicitLinkSpec("UID-999", null, "{PCB-1}") }));
        Assert.Equal("invalid_input", unknownSch.Code);
    }

    // -----------------------------------------------------------------------
    // EcoPlanEngine: NormalizeModificationKind & SummarizeModifications
    // -----------------------------------------------------------------------

    [Theory]
    [InlineData("Modification_AddComponent", "Add Component", "", "add_component")]
    [InlineData("Modification_RemoveComponent", "Remove Component", "", "remove_component")]
    [InlineData("Modification_ChangeComponentFootprint", "Change Component Footprint", "", "change_component_footprint")]
    [InlineData("Modification_AddComponentParameter", "Add Component Parameter", "", "add_component_parameter")]
    [InlineData("Modification_AddComponentClassMember", "Add Component Class Member", "", "add_component_class_member")]
    [InlineData("Modification_AddComponentClass", "Add Component Class", "", "add_component_class")]
    [InlineData("Modification_AddNetClassMember", "Add Net Class Member", "", "add_net_class_member")]
    [InlineData("Modification_AddNetClass", "Add Net Class", "", "add_net_class")]
    [InlineData("Modification_AddNet", "Add Net", "", "add_net")]
    [InlineData("Modification_ChangeNetName", "Rename Net", "", "rename_net")]
    [InlineData("Modification_AddPinToNet", "Add Pins To Nets", "", "add_pin_to_net")]
    [InlineData("Modification_RemovePinFromNet", "Remove Pins From Nets", "", "remove_pin_from_net")]
    [InlineData("Modification_ChangePadNet", "Change Pad Net", "", "change_pad_net")]
    [InlineData("Modification_AddDifferentialPair", "Add Differential Pair", "", "add_diff_pair")]
    [InlineData("Modification_AddRoom", "Add Room", "", "add_room")]
    [InlineData("Modification_ModifyRule", "Change Design Rule", "", "modify_rule")]
    [InlineData("eModification_AddComponent", "Add", "R1 (0603)", "add_component")]
    [InlineData("eModification_RemoveComponent", "Remove", "R1", "remove_component")]
    [InlineData("eModification_ChangeComponentDesignator", "Modify", "R1 -> R2", "change_component_designator")]
    [InlineData("eModification_ChangeComponentComment", "Modify", "10k -> 4.7k [R1]", "change_component_comment")]
    [InlineData("eModification_ChangeComponentFootPrint", "Modify", "0603 -> 0402 [R1]", "change_component_footprint")]
    [InlineData("eModification_ChangePhysicalFootPrint", "Modify", "0603 -> 0402 [R1]", "change_component_footprint")]
    [InlineData("eModification_AddParameter", "Add", "MPN=RC0603 [R1]", "add_component_parameter")]
    [InlineData("eModification_RemoveParameter", "Remove", "MPN [R1]", "remove_component_parameter")]
    [InlineData("eModification_ChangeParameterName", "Modify", "Tol -> Tolerance [R1]", "change_component_parameter")]
    [InlineData("eModification_ChangeParameterValue", "Modify", "1% -> 0.1% [R1]", "change_component_parameter")]
    [InlineData("eModification_ChangeParameterType", "Modify", "String [R1]", "change_component_parameter")]
    [InlineData("eModification_ChangeComponentParameters", "Modify", "R1 parameters", "change_component_parameter")]
    [InlineData("eModification_ChangeComponentConfigurableParameters", "Modify", "R1 configurable parameters", "change_component_parameter")]
    [InlineData("eModification_ChangeFootprintParameters", "Modify", "0603 parameters [R1]", "change_component_parameter")]
    [InlineData("eModification_AddNet", "Add", "Net VCC", "add_net")]
    [InlineData("eModification_RemoveNet", "Remove", "Net OLD_NET", "remove_net")]
    [InlineData("eModification_ChangeNetName", "Modify", "Net N1 -> VCC", "rename_net")]
    [InlineData("eModification_AddNode", "Add", "Pin R1-1 to Net VCC in Board.PcbDoc", "add_pin_to_net")]
    [InlineData("eModification_RemoveNode", "Remove", "Pin R1-1 from Net VCC in Board.PcbDoc", "remove_pin_from_net")]
    [InlineData("eModification_AddComponentClass", "Add", "Component Class Power", "add_component_class")]
    [InlineData("eModification_RemoveComponentClass", "Remove", "Component Class Power", "remove_component_class")]
    [InlineData("eModification_AddComponentClassMember", "Add", "R1 to Component Class Power", "add_component_class_member")]
    [InlineData("eModification_RemoveComponentClassMember", "Remove", "R1 from Component Class Power", "remove_component_class_member")]
    [InlineData("eModification_AddNetClass", "Add", "Net Class HighSpeed", "add_net_class")]
    [InlineData("eModification_RemoveNetClass", "Remove", "Net Class HighSpeed", "remove_net_class")]
    [InlineData("eModification_AddNetClassMember", "Add", "CLK to Net Class HighSpeed", "add_net_class_member")]
    [InlineData("eModification_RemoveNetClassMember", "Remove", "CLK from Net Class HighSpeed", "remove_net_class_member")]
    [InlineData("eModification_AddDifferentialPair", "Add", "Differential Pair USB_D", "add_diff_pair")]
    [InlineData("eModification_RemoveDifferentialPair", "Remove", "Differential Pair USB_D", "remove_diff_pair")]
    [InlineData("eModification_AddRoom", "Add", "Room Sheet1", "add_room")]
    [InlineData("eModification_RemoveRoom", "Remove", "Room Sheet1", "remove_room")]
    [InlineData("eModification_ChangeRoom", "Modify", "Room Sheet1", "modify_room")]
    [InlineData("eModification_AddRule", "Add", "Rule Clearance_1", "add_rule")]
    [InlineData("eModification_RemoveRule", "Remove", "Rule Clearance_1", "remove_rule")]
    [InlineData("eModification_ChangeRule", "Modify", "Rule Clearance_1", "modify_rule")]
    [InlineData("", "Change Foot Print", "0603 -> 0402 [R1]", "change_component_footprint")]
    [InlineData("", "Change Footprint Parameters", "0603 [R1]", "change_component_parameter")]
    [InlineData("", "Add", "Pin R1-1 to Net VCC in Board.PcbDoc", "add_pin_to_net")]
    [InlineData("add_room", "", "", "add_room")]
    [InlineData("UnknownThing", "Custom Action", "Something else", "other")]
    public void NormalizeModificationKind_MapsAltiumTypesAndVerbsToCanonicalTokens(
        string rawType,
        string verb,
        string details,
        string expected)
    {
        Assert.Equal(expected, EcoPlanEngine.NormalizeModificationKind(rawType, verb, details));
    }

    [Fact]
    public void SummarizeModifications_PartitionsEnabledDisabledAndFailedCounts()
    {
        var items = new[]
        {
            new EcoPlanEngine.EcoModificationItem(0, "add_component", "Modification_AddComponent", "Add Component", "R1", "0603", true, "ok"),
            new EcoPlanEngine.EcoModificationItem(1, "change_component_footprint", "Modification_ChangeComponentFootprint", "Change Component Footprint", "C1", "0402", true, "ok"),
            new EcoPlanEngine.EcoModificationItem(2, "add_net", "Modification_AddNet", "Add Net", "VCC", string.Empty, true, "ok"),
            new EcoPlanEngine.EcoModificationItem(3, "add_pin_to_net", "Modification_AddPinToNet", "Add Pin To Net", "R1-1", "VCC", true, "error", "Pad missing"),
            new EcoPlanEngine.EcoModificationItem(4, "add_room", "Modification_AddRoom", "Add Room", "Sheet1", string.Empty, false, "skipped"),
            new EcoPlanEngine.EcoModificationItem(5, "add_rule", "Modification_AddRule", "Add Rule", "Clearance", string.Empty, true, "ok"),
            new EcoPlanEngine.EcoModificationItem(6, "add_component_class", "Modification_AddComponentClass", "Add Component Class", "Power", string.Empty, true, "ok"),
        };

        EcoPlanEngine.EcoSummary summary = EcoPlanEngine.SummarizeModifications(items);

        Assert.Equal(1, summary.AddedComponents);
        Assert.Equal(1, summary.ModifiedComponents);
        Assert.Equal(1, summary.AddedNets);
        Assert.Equal(1, summary.ModifiedPadNets);
        Assert.Equal(1, summary.AddedClasses);
        Assert.Equal(0, summary.AddedRooms); // disabled room is counted in DisabledCount, not AddedRooms
        Assert.Equal(1, summary.AddedRules);
        Assert.Equal(1, summary.DisabledCount);
        Assert.Equal(1, summary.FailedCount);
    }

    // -----------------------------------------------------------------------
    // Contract Schema Validation & tools.json Record<T> Sealing
    // -----------------------------------------------------------------------

    [Fact]
    public void UpdatePcb_LinkComponents_CompareSchPcb_And_CreateObjects_ContractsValidate()
    {
        // UpdatePcbInput valid + invalid (unknown exclude token, disallowed flag)
        ContractJson.Validate<UpdatePcbInput>(StrictJson.Utf8("""
        {
          "project_path": "C:\\Work\\Board.PrjPcb",
          "dry_run": true,
          "include_rooms": false,
          "exclude_modification_kinds": ["add_room", "modify_rule"]
        }
        """));

        Assert.Throws<ContractException>(() => ContractJson.Validate<UpdatePcbInput>(StrictJson.Utf8("""
        {
          "project_path": "C:\\Work\\Board.PrjPcb",
          "exclude_modification_kinds": ["not_a_valid_kind"]
        }
        """)));

        Assert.Throws<ContractException>(() => ContractJson.Validate<UpdatePcbInput>(StrictJson.Utf8("""
        {
          "project_path": "C:\\Work\\Board.PrjPcb",
          "save_unsaved_new_documents": true
        }
        """)));

        // UpdatePcbResult valid
        ContractJson.Validate<UpdatePcbResult>(StrictJson.Utf8("""
        {
          "type": "agent_monkey.update_pcb_result",
          "version": "a0",
          "source": "live",
          "project_path": "C:\\Work\\Board.PrjPcb",
          "pcb_path": "C:\\Work\\Board.PcbDoc",
          "dry_run": true,
          "document_modified": false,
          "compiled_schematic_ok": true,
          "compiled_pcb_ok": true,
          "auto_linked_count": 0,
          "difference_count": 1,
          "modification_count": 1,
          "enabled_modification_count": 1,
          "validated_ok": true,
          "executed_ok": false,
          "summary": {
            "added_components": 1,
            "removed_components": 0,
            "modified_components": 0,
            "added_nets": 0,
            "removed_nets": 0,
            "modified_pad_nets": 0,
            "added_classes": 0,
            "modified_classes": 0,
            "added_rooms": 0,
            "modified_rooms": 0,
            "added_rules": 0,
            "modified_rules": 0,
            "other_modifications": 0,
            "disabled_count": 0,
            "failed_count": 0
          },
          "modifications": [
            {
              "index": 0,
              "kind": "add_component",
              "raw_kind": "Modification_AddComponent",
              "verb": "Add Component",
              "object_descriptor": "R1",
              "details": "Add footprint 0603",
              "enabled": true,
              "status": "ok"
            }
          ],
          "warnings": [],
          "notes": []
        }
        """));

        // LinkComponentsInput + LinkComponentsResult valid
        ContractJson.Validate<LinkComponentsInput>(StrictJson.Utf8("""
        {
          "project_path": "C:\\Work\\Board.PrjPcb",
          "dry_run": true,
          "match_by_designator": true,
          "overwrite_existing_links": false,
          "explicit_links": [
            { "sch_unique_id": "UID-1", "designator": "R1", "pcb_id": "{PCB-1}" }
          ]
        }
        """));

        ContractJson.Validate<LinkComponentsResult>(StrictJson.Utf8("""
        {
          "type": "agent_monkey.link_components_result",
          "version": "a0",
          "source": "live",
          "project_path": "C:\\Work\\Board.PrjPcb",
          "pcb_path": "C:\\Work\\Board.PcbDoc",
          "dry_run": true,
          "document_modified": false,
          "linked": [
            {
              "designator": "R1",
              "sch_unique_id": "UID-1",
              "pcb_id": "{PCB-1}",
              "previous_source_unique_id": "",
              "source_hierarchical_path": "\\Top",
              "match_basis": "explicit"
            }
          ],
          "already_linked_count": 0,
          "ambiguous": [],
          "unmatched_schematic": [],
          "unmatched_pcb": [],
          "warnings": [],
          "notes": []
        }
        """));

        // CompareSchPcbResult with unlinked_on_pcb valid
        ContractJson.Validate<CompareSchPcbResult>(StrictJson.Utf8("""
        {
          "type": "agent_monkey.sch_pcb_diff",
          "version": "a0",
          "source": "live",
          "project_path": "C:\\Work\\Board.PrjPcb",
          "pcb_path": "C:\\Work\\Board.PcbDoc",
          "variant": "",
          "is_in_sync": false,
          "schematic_component_count": 1,
          "pcb_component_count": 1,
          "schematic_net_count": 0,
          "pcb_net_count": 0,
          "component_diffs": [],
          "missing_nets_on_pcb": [],
          "extra_nets_on_pcb": [],
          "pin_net_diffs": [],
          "unlinked_on_pcb": [
            {
              "designator": "R1",
              "schematic_unique_id": "UID-1",
              "pcb_object_id": "{PCB-1}",
              "schematic_document": "C:\\Work\\Main.SchDoc",
              "details": "Blank SourceUniqueId"
            }
          ],
          "warnings": []
        }
        """));

        // CreateObjectsInput with PCB ECO metadata, parameters, and pad_nets valid
        ContractJson.Validate<CreateObjectsInput>(StrictJson.Utf8("""
        {
          "document_path": "C:\\Work\\Board.PcbDoc",
          "objects": [
            {
              "kind": "component",
              "designator": "R1",
              "footprint": "0603",
              "source_unique_id": "UID-1",
              "source_hierarchical_path": "\\Top",
              "source_component_library": "Parts.SchLib",
              "source_lib_reference": "RES_0603",
              "source_footprint_library": "Footprints.PcbLib",
              "description": "10k Resistor",
              "parameters": { "MPN": "RC0603FR-0710KL", "Tolerance": "1%" },
              "pad_nets": { "1": "VCC", "2": "GND" }
            }
          ]
        }
        """));
    }

    [Fact]
    public void Embedded_tools_json_never_seals_Record_maps_with_additionalProperties_false()
    {
        using Stream? stream = typeof(AgentMonkeyServer).Assembly.GetManifestResourceStream("AgentMonkey.Core.tools.json");
        Assert.NotNull(stream);
        using JsonDocument doc = JsonDocument.Parse(stream!);

        var conflictingPaths = new List<string>();
        void Walk(JsonElement node, string path)
        {
            if (node.ValueKind == JsonValueKind.Object)
            {
                bool hasUneval = node.TryGetProperty("unevaluatedProperties", out _);
                bool hasAddFalse = node.TryGetProperty("additionalProperties", out JsonElement addProp) &&
                                   addProp.ValueKind == JsonValueKind.False;
                if (hasUneval && hasAddFalse)
                {
                    conflictingPaths.Add(path);
                }

                foreach (JsonProperty prop in node.EnumerateObject())
                {
                    Walk(prop.Value, path + "." + prop.Name);
                }
            }
            else if (node.ValueKind == JsonValueKind.Array)
            {
                int i = 0;
                foreach (JsonElement item in node.EnumerateArray())
                {
                    Walk(item, path + "[" + i++ + "]");
                }
            }
        }

        Walk(doc.RootElement, "$");
        Assert.Empty(conflictingPaths);

        // Verify ObjectInput.parameters and ObjectInput.pad_nets expose open string maps via additionalProperties.
        JsonElement createObjects = doc.RootElement.GetProperty("tools")
            .EnumerateArray()
            .Single(t => t.GetProperty("name").GetString() == "create_objects");
        JsonElement objectInputProps = createObjects
            .GetProperty("inputSchema")
            .GetProperty("$defs")
            .GetProperty("ObjectInput")
            .GetProperty("properties");

        foreach (string mapField in new[] { "parameters", "pad_nets" })
        {
            JsonElement fieldSchema = objectInputProps.GetProperty(mapField);
            Assert.Equal("object", fieldSchema.GetProperty("type").GetString());
            Assert.False(fieldSchema.TryGetProperty("unevaluatedProperties", out _));
            Assert.Equal("string", fieldSchema.GetProperty("additionalProperties").GetProperty("type").GetString());
        }
    }

    [Fact]
    public void In_core_guides_and_system_prompt_document_headless_eco_and_stay_within_budget()
    {
        Assert.True(
            AgentMonkey.Core.Terminal.TerminalCliCatalog.DefaultSystemPrompt.Length <= 3200,
            "DefaultSystemPrompt exceeded 3200 chars: " + AgentMonkey.Core.Terminal.TerminalCliCatalog.DefaultSystemPrompt.Length);
        Assert.Contains("update_pcb", AgentMonkey.Core.Terminal.TerminalCliCatalog.DefaultSystemPrompt);
        Assert.Contains("link_components", AgentMonkey.Core.Terminal.TerminalCliCatalog.DefaultSystemPrompt);
        Assert.Contains("unlinked_on_pcb", AgentMonkey.Core.Terminal.TerminalCliCatalog.DefaultSystemPrompt);

        var rulesSection = Assert.Single(AgentMonkey.Core.Guides.AgentGuideCatalog.GetSections("rules"));
        string rulesBlob = string.Join("\n", rulesSection.Tips);
        Assert.Contains("update_pcb", rulesBlob);
        Assert.Contains("link_components", rulesBlob);
        Assert.Contains("unlinked_on_pcb", rulesBlob);

        var pcbSection = Assert.Single(AgentMonkey.Core.Guides.AgentGuideCatalog.GetSections("pcb"));
        string pcbBlob = string.Join("\n", pcbSection.Tips);
        Assert.Contains("pad_nets", pcbBlob);
        Assert.Contains("source_component_library", pcbBlob);
    }
}
