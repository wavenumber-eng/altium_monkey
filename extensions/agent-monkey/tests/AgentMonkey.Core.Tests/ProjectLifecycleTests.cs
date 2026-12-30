using System;
using System.Text.Json;
using System.Threading.Tasks;
using AgentMonkey.Core.Operations;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class ProjectLifecycleTests
{
    [Theory]
    [InlineData(null, "refuse")]
    [InlineData("", "refuse")]
    [InlineData("refuse", "refuse")]
    [InlineData("SAVE", "save")]
    [InlineData(" discard ", "discard")]
    public void ParseUnsavedChangesPolicy_normalizes_valid_tokens(string? raw, string expected)
    {
        Assert.Equal(expected, ProjectLifecycleHelpers.ParseUnsavedChangesPolicy(raw));
    }

    [Fact]
    public void ParseUnsavedChangesPolicy_rejects_unknown_token()
    {
        OperationException ex = Assert.Throws<OperationException>(() => ProjectLifecycleHelpers.ParseUnsavedChangesPolicy("force"));
        Assert.Equal(400, ex.Status);
        Assert.Equal("invalid_input", ex.Code);
    }

    [Fact]
    public void ValidateCloseProjectSelectors_requires_exactly_one_target_mode()
    {
        ProjectLifecycleHelpers.ValidateCloseProjectSelectors("C:\\work\\a.PrjPcb", false);
        ProjectLifecycleHelpers.ValidateCloseProjectSelectors(null, true);

        OperationException neither = Assert.Throws<OperationException>(() =>
            ProjectLifecycleHelpers.ValidateCloseProjectSelectors(null, false));
        Assert.Equal(400, neither.Status);

        OperationException both = Assert.Throws<OperationException>(() =>
            ProjectLifecycleHelpers.ValidateCloseProjectSelectors("C:\\work\\a.PrjPcb", true));
        Assert.Equal(400, both.Status);
    }

    [Fact]
    public void ValidateCloseDocumentsSelectors_requires_at_least_one_selector()
    {
        ProjectLifecycleHelpers.ValidateCloseDocumentsSelectors(true, false, false);
        ProjectLifecycleHelpers.ValidateCloseDocumentsSelectors(false, true, false);
        ProjectLifecycleHelpers.ValidateCloseDocumentsSelectors(false, false, true);
        ProjectLifecycleHelpers.ValidateCloseDocumentsSelectors(true, true, true);

        OperationException none = Assert.Throws<OperationException>(() =>
            ProjectLifecycleHelpers.ValidateCloseDocumentsSelectors(false, false, false));
        Assert.Equal(400, none.Status);
    }

    [Fact]
    public void ValidateSaveDocumentsSelectors_blocks_empty_and_mixed_all_open()
    {
        ProjectLifecycleHelpers.ValidateSaveDocumentsSelectors(true, false, false);
        ProjectLifecycleHelpers.ValidateSaveDocumentsSelectors(false, true, false);
        ProjectLifecycleHelpers.ValidateSaveDocumentsSelectors(true, true, false);
        ProjectLifecycleHelpers.ValidateSaveDocumentsSelectors(false, false, true);

        Assert.Throws<OperationException>(() => ProjectLifecycleHelpers.ValidateSaveDocumentsSelectors(false, false, false));
        Assert.Throws<OperationException>(() => ProjectLifecycleHelpers.ValidateSaveDocumentsSelectors(true, false, true));
        Assert.Throws<OperationException>(() => ProjectLifecycleHelpers.ValidateSaveDocumentsSelectors(false, true, true));
    }

    [Fact]
    public void PlanDirtyHandling_enforces_refuse_save_and_discard()
    {
        string[] dirty = { "C:\\work\\Sheet1.SchDoc", "C:\\work\\Board.PrjPcb", "c:\\work\\sheet1.schdoc" };

        OperationException refused = Assert.Throws<OperationException>(() =>
            ProjectLifecycleHelpers.PlanDirtyHandling(dirty, "refuse"));
        Assert.Equal(409, refused.Status);
        Assert.Equal("unsaved_documents", refused.Code);
        Assert.Contains("Sheet1.SchDoc", refused.Message, StringComparison.Ordinal);
        Assert.Contains("Board.PrjPcb", refused.Message, StringComparison.Ordinal);

        ProjectLifecycleHelpers.DirtyHandlingPlan savePlan = ProjectLifecycleHelpers.PlanDirtyHandling(dirty, "save");
        Assert.Equal(2, savePlan.ToSave.Count);
        Assert.Empty(savePlan.ToDiscard);

        ProjectLifecycleHelpers.DirtyHandlingPlan discardPlan = ProjectLifecycleHelpers.PlanDirtyHandling(dirty, "discard");
        Assert.Empty(discardPlan.ToSave);
        Assert.Equal(2, discardPlan.ToDiscard.Count);

        ProjectLifecycleHelpers.DirtyHandlingPlan cleanPlan = ProjectLifecycleHelpers.PlanDirtyHandling(Array.Empty<string>(), "refuse");
        Assert.Empty(cleanPlan.ToSave);
        Assert.Empty(cleanPlan.ToDiscard);
    }

    [Theory]
    [InlineData("C:\\work\\Board.PrjPcb", true)]
    [InlineData("C:\\work\\System.PrjMbd", true)]
    [InlineData("C:\\work\\Pkg.LibPkg", true)]
    [InlineData("C:\\work\\All.DsnWrk", true)]
    [InlineData("C:\\work\\Sheet1.SchDoc", false)]
    [InlineData("C:\\work\\Board.PcbDoc", false)]
    public void IsProjectFilePath_identifies_projects_and_workspaces(string path, bool expected)
    {
        Assert.Equal(expected, ProjectLifecycleHelpers.IsProjectFilePath(path));
    }

    [Theory]
    [InlineData("C:\\work\\Sheet1.SchDoc", "SCH")]
    [InlineData("C:\\work\\Board.PcbDoc", "PCB")]
    [InlineData("C:\\work\\Lib.SchLib", "SCHLIB")]
    [InlineData("C:\\work\\Lib.PcbLib", "PCBLIB")]
    [InlineData("C:\\work\\Sys.MbsDoc", "SdDoc")]
    [InlineData("C:\\work\\Asm.MbaDoc", "MultiBoardAssembly")]
    [InlineData("C:\\work\\Bom.BomDoc", "BOMDOC")]
    [InlineData("C:\\work\\Fab.OutJob", "OUTPUTJOB")]
    [InlineData("C:\\work\\Parts.IntLib", "INTLIB")]
    public void InferDocumentKindFromExtension_maps_known_altium_extensions(string path, string expected)
    {
        Assert.Equal(expected, ProjectLifecycleHelpers.InferDocumentKindFromExtension(path));
    }

    [Theory]
    [InlineData("eFatalError", false, true, false)]
    [InlineData("eError", false, true, false)]
    [InlineData("eWarning", false, false, true)]
    [InlineData("eNoReport", false, false, false)]
    [InlineData("eError", true, false, false)]
    public void ClassifyViolationLevel_counts_unsuppressed_errors_and_warnings(
        string level,
        bool suppressed,
        bool expectError,
        bool expectWarning)
    {
        (bool isError, bool isWarning) = ProjectLifecycleHelpers.ClassifyViolationLevel(level, suppressed);
        Assert.Equal(expectError, isError);
        Assert.Equal(expectWarning, isWarning);
    }

    [Fact]
    public async Task New_lifecycle_contracts_validate_inputs_and_outputs_over_http()
    {
        using var host = new TestServer(configure: ops =>
        {
            ops["close_project"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.close_project_result");
                w.WriteString("version", "a0");
                w.WriteBoolean("dry_run", true);
                w.WriteStartArray("closed_projects");
                w.WriteStringValue("C:\\work\\board.PrjPcb");
                w.WriteEndArray();
                w.WriteStartArray("closed_documents");
                w.WriteStringValue("C:\\work\\sheet.SchDoc");
                w.WriteEndArray();
                w.WriteStartArray("saved_documents");
                w.WriteEndArray();
                w.WriteStartArray("discarded_documents");
                w.WriteEndArray();
                w.WriteString("focused_project_path", string.Empty);
                w.WriteStartArray("warnings");
                w.WriteEndArray();
                w.WriteEndObject();
            };

            ops["close_documents"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.close_documents_result");
                w.WriteString("version", "a0");
                w.WriteBoolean("dry_run", false);
                w.WriteStartArray("closed_documents");
                w.WriteStringValue("C:\\work\\sheet.SchDoc");
                w.WriteEndArray();
                w.WriteStartArray("already_closed");
                w.WriteEndArray();
                w.WriteStartArray("saved_documents");
                w.WriteEndArray();
                w.WriteStartArray("discarded_documents");
                w.WriteEndArray();
                w.WriteStartArray("warnings");
                w.WriteEndArray();
                w.WriteEndObject();
            };

            ops["remove_document"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.remove_document_result");
                w.WriteString("version", "a0");
                w.WriteBoolean("dry_run", false);
                w.WriteString("project_path", "C:\\work\\board.PrjPcb");
                w.WriteString("document_path", "C:\\work\\sheet.SchDoc");
                w.WriteBoolean("was_open", true);
                w.WriteBoolean("closed_document", true);
                w.WriteBoolean("saved_document", false);
                w.WriteBoolean("discarded_changes", false);
                w.WriteBoolean("project_modified", true);
                w.WriteBoolean("file_deleted_on_disk", false);
                w.WriteStartArray("warnings");
                w.WriteEndArray();
                w.WriteEndObject();
            };

            ops["open_document"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.open_document_result");
                w.WriteString("version", "a0");
                w.WriteString("document_path", "C:\\work\\sheet.SchDoc");
                w.WriteString("kind", "SCH");
                w.WriteBoolean("was_already_open", false);
                w.WriteBoolean("focused", true);
                w.WriteString("state", "saved");
                w.WriteString("project_path", "C:\\work\\board.PrjPcb");
                w.WriteEndObject();
            };

            ops["compile_project"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.compile_project_result");
                w.WriteString("version", "a0");
                w.WriteString("project_path", "C:\\work\\board.PrjPcb");
                w.WriteBoolean("compiled", true);
                w.WriteBoolean("forced", true);
                w.WriteNumber("seconds", 0.125);
                w.WriteString("hierarchy_mode", "eHierarchyMode_Auto");
                w.WriteNumber("logical_document_count", 2);
                w.WriteNumber("physical_document_count", 2);
                w.WriteBoolean("flattened_available", true);
                w.WriteNumber("flattened_component_count", 10);
                w.WriteNumber("flattened_net_count", 5);
                w.WriteNumber("violation_count", 1);
                w.WriteNumber("error_count", 0);
                w.WriteNumber("warning_count", 1);
                w.WriteStartArray("violations");
                w.WriteStartObject();
                w.WriteString("level", "eWarning");
                w.WriteString("code", "eNetWithOnlyOnePin");
                w.WriteString("description", "Net NetR1_1 has only one pin");
                w.WriteString("document_path", "C:\\work\\sheet.SchDoc");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteBoolean("violations_truncated", false);
                w.WriteStartArray("warnings");
                w.WriteEndArray();
                w.WriteEndObject();
            };

            ops["focus_project"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.project_result");
                w.WriteString("version", "a0");
                w.WritePropertyName("project");
                w.WriteStartObject();
                w.WriteString("path", "C:\\work\\empty.PrjPcb");
                w.WriteString("name", "empty.PrjPcb");
                w.WriteBoolean("is_focused", true);
                w.WriteNumber("document_count", 0);
                w.WriteBoolean("is_modified", true);
                w.WriteBoolean("needs_compile", false);
                w.WriteNumber("open_document_count", 0);
                w.WriteNumber("modified_document_count", 0);
                w.WriteEndObject();
                w.WriteBoolean("was_open", true);
                w.WriteString("focused_document_path", string.Empty);
                w.WriteEndObject();
            };
        });

        (int s1, string b1) = await host.PostAsync("close_project", "{\"project_path\":\"C:\\\\work\\\\board.PrjPcb\",\"dry_run\":true}");
        Assert.Equal(200, s1);
        Assert.Contains("\"closed_projects\":[\"C:\\\\work\\\\board.PrjPcb\"]", b1);

        (int s2, _) = await host.PostAsync("close_documents", "{\"document_paths\":[\"C:\\\\work\\\\sheet.SchDoc\"]}");
        Assert.Equal(200, s2);

        (int s3, string b3) = await host.PostAsync("remove_document", "{\"project_path\":\"C:\\\\work\\\\board.PrjPcb\",\"document_path\":\"C:\\\\work\\\\sheet.SchDoc\"}");
        Assert.Equal(200, s3);
        Assert.Contains("\"file_deleted_on_disk\":false", b3);

        (int s4, _) = await host.PostAsync("open_document", "{\"document_path\":\"C:\\\\work\\\\sheet.SchDoc\",\"focus\":true}");
        Assert.Equal(200, s4);

        (int s5, string b5) = await host.PostAsync("compile_project", "{\"project_path\":\"C:\\\\work\\\\board.PrjPcb\",\"force\":true}");
        Assert.Equal(200, s5);
        Assert.Contains("\"warning_count\":1", b5);

        (int s6, string b6) = await host.PostAsync("focus_project", "{\"project_path\":\"C:\\\\work\\\\empty.PrjPcb\",\"open_document\":false}");
        Assert.Equal(200, s6);
        using (JsonDocument doc = JsonDocument.Parse(b6))
        {
            Assert.Equal(string.Empty, doc.RootElement.GetProperty("focused_document_path").GetString());
            Assert.True(doc.RootElement.GetProperty("project").GetProperty("is_modified").GetBoolean());
        }

        // Schema rejections happen before UI queue runs.
        int before = host.Invoker.Started;
        (int badPolicy, _) = await host.PostAsync("close_project", "{\"all\":true,\"unsaved_changes\":\"bogus\"}");
        Assert.Equal(400, badPolicy);
        (int badMaxViol, _) = await host.PostAsync("compile_project", "{\"project_path\":\"C:\\\\work\\\\board.PrjPcb\",\"max_violations\":5000}");
        Assert.Equal(400, badMaxViol);
        (int badFocusField, _) = await host.PostAsync("focus_project", "{\"project_path\":\"C:\\\\work\\\\board.PrjPcb\",\"extra\":1}");
        Assert.Equal(400, badFocusField);
        Assert.Equal(before, host.Invoker.Started);
    }
}
