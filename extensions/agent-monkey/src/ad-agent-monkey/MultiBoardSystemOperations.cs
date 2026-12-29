#nullable enable

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.MultiBoard;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Reports;
using RT_ClientServerInterface;
using RT_MBA2.SDK;
using RT_Workspace;
using Rt_Schematic;
using Rt_SystemDesign.Interfaces;

namespace AgentMonkey.Altium;

/// <summary>
/// Implements <c>get_multiboard_system</c>, <c>refactor_net</c>, and
/// <c>manage_multiboard_assembly</c> for Multi-Board Systems (.PrjMbd, .MbsDoc, .MbaDoc).
/// </summary>
internal static class MultiBoardSystemOperations
{
    internal static void Register(
        IDictionary<string, HostOperation> operations,
        IClient client,
        Func<AgentMonkeyServer?> getServer,
        Func<string, string, bool> openInWebView,
        Action refreshPanel)
    {
        operations["get_multiboard_system"] = (input, json) => GetMultiBoardSystem(client, input, json, getServer, openInWebView, refreshPanel);
        operations["refactor_net"] = (input, json) => RefactorNet(client, input, json);
        operations["manage_multiboard_assembly"] = (input, json) => ManageMultiBoardAssembly(client, input, json);
    }

    // -----------------------------------------------------------------------
    // get_multiboard_system
    // -----------------------------------------------------------------------

    private static void GetMultiBoardSystem(
        IClient client,
        JsonElement input,
        Utf8JsonWriter json,
        Func<AgentMonkeyServer?> getServer,
        Func<string, string, bool> openInWebView,
        Action refreshPanel)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        bool runSystemErc = ObjectEdits.Flag(input, "run_system_erc") ?? true;
        bool openReport = ObjectEdits.Flag(input, "open_report") ?? false;
        string? reportFileName = ObjectEdits.Text(input, "report_file_name")?.Trim();

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();

        var warnings = new List<string>();
        IDocument? mbsLogicalDoc = LiveDesign.LogicalDocuments(project)
            .FirstOrDefault(d => MultiBoardObjects.IsMbsKind(d.DM_DocumentKind(), d.DM_FullPath() ?? string.Empty));
        string mbsPath = mbsLogicalDoc?.DM_FullPath() ?? string.Empty;

        // Pin ISdDocument strongly BEFORE compiling to prevent WeakReference GC drop.
        ISdDocument? pinnedSdDoc = mbsPath.Length > 0 ? MultiBoardObjects.TryPinSdDocument(client, mbsPath, project) : null;

        // Compile ONLY the .MbsDoc document via IDocument.DM_Compile() (never project.DM_CompileEx / DM_Compile,
        // which would also compile .MbaDoc 3D assemblies and stall Altium's UI thread).
        if (mbsLogicalDoc != null)
        {
            try
            {
                bool compiled = PanelFocusGuard.Preserve(() => mbsLogicalDoc.DM_Compile());
                if (!compiled)
                {
                    warnings.Add("IDocument.DM_Compile() returned false for " + Path.GetFileName(mbsPath) + "; system connectivity may reflect cached .MbsDoc state.");
                }
            }
            catch (Exception ex)
            {
                warnings.Add("IDocument.DM_Compile warning: " + ex.Message);
            }
        }

        if (pinnedSdDoc == null && mbsPath.Length > 0)
        {
            pinnedSdDoc = MultiBoardObjects.TryPinSdDocument(client, mbsPath, project);
        }

        if (pinnedSdDoc == null)
        {
            warnings.Add(mbsPath.Length > 0
                ? "Could not obtain ISdDocument for " + mbsPath + " (ensure the .MbsDoc is populated/saved in Altium)."
                : "Project " + Path.GetFileName(projectPath) + " contains no .MbsDoc schematic document.");
        }

        // Run late-bound WS_Interfaces.IErcPerformer System ERC if supported on this Altium runtime.
        var systemErc = new List<(string Severity, string Kind, string Description, string DocPath)>();
        if (runSystemErc && mbsLogicalDoc != null)
        {
            RunLateBoundSystemErc(project, mbsLogicalDoc, systemErc, warnings);
        }

        (List<SystemModuleNode> modules, List<SystemConnectionEdge> connections, List<SdConflictRecord> conflicts) =
            pinnedSdDoc != null
                ? ReadSdGraph(pinnedSdDoc, Path.GetDirectoryName(projectPath) ?? string.Empty, warnings)
                : (new List<SystemModuleNode>(), new List<SystemConnectionEdge>(), new List<SdConflictRecord>());

        SystemGraphAnalysis analysis = SystemNetlistGraph.Analyze(modules, connections);

        // Optional: immediately render & open the interactive multiboard_system WebView report!
        string? reportUrl = null;
        string? reportSavedPath = null;
        if (openReport)
        {
            try
            {
                string title = Path.GetFileNameWithoutExtension(projectPath) + " — Multi-Board System";
                string payloadJson = BuildMultiboardReportPayload(title, projectPath, analysis, connections, conflicts, systemErc);
                using JsonDocument reportDoc = JsonDocument.Parse(payloadJson);
                string html = ReportRenderer.Render(reportDoc.RootElement, defaultUiTheme: UiThemeDetector.Read().Theme);
                reportSavedPath = ProjectReportsStore.SaveHtmlReport(projectPath, reportFileName, title, html);
                AgentMonkeyServer? server = getServer();
                if (server != null)
                {
                    string rel = server.Views.RegisterFile(reportSavedPath, title, enableProbe: true);
                    reportUrl = server.BaseUrl + rel;
                }
                else
                {
                    reportUrl = new Uri(reportSavedPath).AbsoluteUri;
                }

                openInWebView(reportUrl, title);
                refreshPanel();
            }
            catch (Exception ex)
            {
                warnings.Add("Could not open multiboard_system report: " + ex.Message);
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.multiboard_system");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("mbs_document_path", mbsPath);

        json.WriteStartArray("modules");
        foreach (SystemModuleNode m in analysis.Modules)
        {
            json.WriteStartObject();
            json.WriteString("designator", m.Designator);
            json.WriteString("title", m.Title);
            json.WriteString("source_project_path", m.SourceProjectPath);
            json.WriteString("board_file_name", m.BoardFileName);
            if (analysis.ModuleSharedGroupByDesignator.TryGetValue(m.Designator, out string? grp))
            {
                json.WriteString("shared_source_group", grp);
            }

            json.WriteNumber("entry_count", m.EntryCount);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("connections");
        foreach (SystemConnectionEdge c in connections)
        {
            json.WriteStartObject();
            json.WriteString("id", c.Id);
            json.WriteString("designator", c.Designator);
            json.WriteString("connection_kind", c.ConnectionKind);
            json.WriteString("from_module", c.FromModule);
            json.WriteString("from_entry", c.FromEntry);
            json.WriteString("to_module", c.ToModule);
            json.WriteString("to_entry", c.ToEntry);
            json.WriteNumber("pin_pair_count", c.PinLinks.Count);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("system_nets");
        foreach (SystemResolvedNet n in analysis.SystemNets)
        {
            json.WriteStartObject();
            json.WriteString("system_net", n.SystemNet);
            WriteStringArray(json, "board_aliases", n.BoardAliases);
            WriteStringArray(json, "module_endpoints", n.ModuleEndpoints);
            json.WriteBoolean("has_alias_mismatch", n.HasAliasMismatch);
            json.WriteBoolean("repeated_board_fanout", n.RepeatedBoardFanout);
            json.WriteString("notes", n.Notes);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("c0_shared_groups");
        foreach (SystemC0Group g in analysis.C0Groups)
        {
            json.WriteStartObject();
            json.WriteString("group_id", g.GroupId);
            json.WriteString("source_project_path", g.SourceProjectPath);
            WriteStringArray(json, "modules", g.Modules);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("conflicts");
        foreach (SdConflictRecord cf in conflicts)
        {
            json.WriteStartObject();
            json.WriteString("id", cf.Id);
            json.WriteString("kind", cf.Kind);
            json.WriteString("path", cf.Path);
            json.WriteString("old_value", cf.OldValue);
            json.WriteString("current_value", cf.CurrentValue);
            json.WriteBoolean("is_resolved", cf.IsResolved);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("system_erc");
        foreach (var e in systemErc)
        {
            json.WriteStartObject();
            json.WriteString("severity", e.Severity);
            json.WriteString("kind", e.Kind);
            json.WriteString("description", e.Description);
            json.WriteString("document_path", e.DocPath);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        WriteStringArray(json, "hazards", analysis.Hazards);
        if (reportUrl != null) json.WriteString("report_url", reportUrl);
        if (reportSavedPath != null) json.WriteString("report_saved_path", reportSavedPath);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();

        // Keep pinnedSdDoc alive until after reading finishes!
        GC.KeepAlive(pinnedSdDoc);
    }

    // -----------------------------------------------------------------------
    // refactor_net (5-stage fail-closed cross-board / single-board net rename)
    // -----------------------------------------------------------------------

    private static void RefactorNet(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string oldName = (ObjectEdits.Text(input, "old_name") ?? string.Empty).Trim();
        string newName = (ObjectEdits.Text(input, "new_name") ?? string.Empty).Trim();
        bool allowC0Fanout = ObjectEdits.Flag(input, "allow_c0_fanout") ?? false;
        bool allowNetCollision = ObjectEdits.Flag(input, "allow_net_collision") ?? false;
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? true;

        if (oldName.Length == 0 || newName.Length == 0)
        {
            throw OperationException.BadInput("old_name and new_name must both be non-empty.");
        }

        if (string.Equals(oldName, newName, StringComparison.Ordinal))
        {
            throw OperationException.BadInput("old_name and new_name are identical.");
        }

        var explicitTargets = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (input.TryGetProperty("target_projects", out JsonElement tpEl) && tpEl.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in tpEl.EnumerateArray())
            {
                string raw = item.GetString() ?? string.Empty;
                if (ReadOperations.TryNormalizeAbsolutePath(raw, out string norm))
                {
                    explicitTargets.Add(norm);
                }
            }
        }

        IProject rootProject = LiveDesign.RequireOpenProject(projectPath);
        projectPath = rootProject.DM_ProjectFullPath();
        bool isMultiBoard = projectPath.EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase);

        var warnings = new List<string>();
        var hazards = new List<string>();
        var targetProjects = new List<IProject>();
        var c0SharedProjectPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        // Stage 1: Discover target child .PrjPcb projects and C0 shared-board groups.
        if (isMultiBoard)
        {
            IDocument? mbsDoc = LiveDesign.LogicalDocuments(rootProject)
                .FirstOrDefault(d => MultiBoardObjects.IsMbsKind(d.DM_DocumentKind(), d.DM_FullPath() ?? string.Empty));
            string mbsPath = mbsDoc?.DM_FullPath() ?? string.Empty;
            ISdDocument? pinnedSd = mbsPath.Length > 0 ? MultiBoardObjects.TryPinSdDocument(client, mbsPath, rootProject) : null;
            if (pinnedSd != null)
            {
                (List<SystemModuleNode> mods, List<SystemConnectionEdge> conns, _) =
                    ReadSdGraph(pinnedSd, Path.GetDirectoryName(projectPath) ?? string.Empty, warnings);
                SystemGraphAnalysis analysis = SystemNetlistGraph.Analyze(mods, conns);

                foreach (SystemC0Group g in analysis.C0Groups)
                {
                    c0SharedProjectPaths.Add(Path.GetFullPath(g.SourceProjectPath));
                }

                var candidatePaths = mods
                    .Select(m => m.SourceProjectPath)
                    .Where(p => !string.IsNullOrWhiteSpace(p))
                    .Distinct(StringComparer.OrdinalIgnoreCase)
                    .ToList();

                foreach (string cp in candidatePaths)
                {
                    string full = Path.GetFullPath(cp);
                    if (explicitTargets.Count > 0 && !explicitTargets.Contains(full)) continue;
                    IProject? openChild = LiveDesign.FindOpenProject(full);
                    if (openChild != null)
                    {
                        targetProjects.Add(openChild);
                    }
                    else
                    {
                        warnings.Add("Child project is not open in Altium (open it with open_project to include it in refactor_net): " + full);
                    }
                }

                GC.KeepAlive(pinnedSd);
            }
            else
            {
                warnings.Add("Could not read .MbsDoc ISdDocument; pass open child .PrjPcb paths in target_projects or open them first.");
                foreach (string ep in explicitTargets)
                {
                    IProject? openChild = LiveDesign.FindOpenProject(ep);
                    if (openChild != null) targetProjects.Add(openChild);
                }
            }
        }
        else
        {
            targetProjects.Add(rootProject);
        }

        // Stage 2: Hazard checks (C0 repeated-board fanout + target-net collision) & Stage 3: collect exact per-sheet edits.
        var plannedEdits = new List<PlannedNetEdit>();
        bool c0HazardHit = false;
        bool collisionHazardHit = false;
        bool powerPortTouched = false;

        foreach (IProject proj in targetProjects)
        {
            string pPath = Path.GetFullPath(proj.DM_ProjectFullPath());

            // Compile child project to check existing net names for collision hazards.
            try
            {
                PanelFocusGuard.Preserve(() => proj.DM_Compile());
                IDocument? flat = proj.DM_DocumentFlattened();
                if (flat != null)
                {
                    int netCount = flat.DM_NetCount();
                    for (int ni = 0; ni < netCount; ni++)
                    {
                        string existingNet = flat.DM_Nets(ni)?.DM_NetName() ?? string.Empty;
                        if (string.Equals(existingNet, newName, StringComparison.OrdinalIgnoreCase))
                        {
                            collisionHazardHit = true;
                            hazards.Add("Net collision hazard: " + SchEdit.Quote(newName) + " already exists on " + Path.GetFileName(pPath) + " (renaming would short/merge nets). Pass allow_net_collision: true to override.");
                            break;
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not compile " + Path.GetFileName(pPath) + " for net collision check: " + ex.Message);
            }

            int editsInThisProject = 0;
            foreach (IDocument doc in LiveDesign.ProjectDocuments(client, proj))
            {
                if (!string.Equals(doc.DM_DocumentKind(), "SCH", StringComparison.OrdinalIgnoreCase)) continue;
                string sheetPath = doc.DM_FullPath() ?? string.Empty;
                if (sheetPath.Length == 0) continue;

                ISch_Document sheet = LiveDesign.RequireSchematic(sheetPath, load: true);
                LiveDesign.Iterate(sheet, TIterationDepth.eIterateAllLevels, item =>
                {
                    if (item is ISch_NetLabel nl && string.Equals(nl.GetState_Text()?.Trim(), oldName, StringComparison.OrdinalIgnoreCase))
                    {
                        plannedEdits.Add(new PlannedNetEdit(pPath, sheetPath, item.GetState_UniqueId() ?? string.Empty, "net_label", nl.GetState_Text() ?? string.Empty, item));
                        editsInThisProject++;
                    }
                    else if (item is ISch_CrossSheetConnector osc && string.Equals(osc.GetState_Text()?.Trim(), oldName, StringComparison.OrdinalIgnoreCase))
                    {
                        plannedEdits.Add(new PlannedNetEdit(pPath, sheetPath, item.GetState_UniqueId() ?? string.Empty, "off_sheet_connector", osc.GetState_Text() ?? string.Empty, item));
                        editsInThisProject++;
                    }
                    else if (item is ISch_Port port && string.Equals((port.GetState_Name() ?? port.GetState_Text())?.Trim(), oldName, StringComparison.OrdinalIgnoreCase))
                    {
                        string cur = port.GetState_Name() ?? port.GetState_Text() ?? string.Empty;
                        plannedEdits.Add(new PlannedNetEdit(pPath, sheetPath, item.GetState_UniqueId() ?? string.Empty, "port", cur, item));
                        editsInThisProject++;
                    }
                    else if (item is ISch_SheetEntry se && string.Equals((se.GetState_Name() ?? se.GetState_Text())?.Trim(), oldName, StringComparison.OrdinalIgnoreCase))
                    {
                        string cur = se.GetState_Name() ?? se.GetState_Text() ?? string.Empty;
                        plannedEdits.Add(new PlannedNetEdit(pPath, sheetPath, item.GetState_UniqueId() ?? string.Empty, "sheet_entry", cur, item));
                        editsInThisProject++;
                    }
                    else if (item is ISch_HarnessEntry he && string.Equals((he.GetState_Name() ?? he.GetState_Text())?.Trim(), oldName, StringComparison.OrdinalIgnoreCase))
                    {
                        string cur = he.GetState_Name() ?? he.GetState_Text() ?? string.Empty;
                        plannedEdits.Add(new PlannedNetEdit(pPath, sheetPath, item.GetState_UniqueId() ?? string.Empty, "harness_entry", cur, item));
                        editsInThisProject++;
                    }
                    else if (item is ISch_PowerObject pwr && string.Equals(pwr.GetState_Text()?.Trim(), oldName, StringComparison.OrdinalIgnoreCase))
                    {
                        powerPortTouched = true;
                        plannedEdits.Add(new PlannedNetEdit(pPath, sheetPath, item.GetState_UniqueId() ?? string.Empty, "power_port", pwr.GetState_Text() ?? string.Empty, item));
                        editsInThisProject++;
                    }
                    else if (item is ISch_Pin pin && pin.GetState_IsHidden() &&
                             string.Equals(pin.GetState_HiddenNetName()?.Trim(), oldName, StringComparison.OrdinalIgnoreCase))
                    {
                        plannedEdits.Add(new PlannedNetEdit(pPath, sheetPath, item.GetState_UniqueId() ?? string.Empty, "pin", pin.GetState_HiddenNetName() ?? string.Empty, item));
                        editsInThisProject++;
                    }

                    return true;
                });
            }

            if (editsInThisProject > 0 && c0SharedProjectPaths.Contains(pPath))
            {
                c0HazardHit = true;
                hazards.Add("C0 repeated-board fanout hazard: " + Path.GetFileName(pPath) + " is instantiated by multiple modules in " + Path.GetFileName(projectPath) + ". Renaming affects every instance. Pass allow_c0_fanout: true to override.");
            }
        }

        if (powerPortTouched)
        {
            warnings.Add("One or more global power_port objects matched " + SchEdit.Quote(oldName) + " — verify power-rail scope carefully.");
        }

        bool refused = (c0HazardHit && !allowC0Fanout) || (collisionHazardHit && !allowNetCollision);
        var modifiedDocs = new List<string>();

        // Stage 4: Apply per sheet in one Ctrl+Z Undo bracket when dry_run=false and not refused.
        if (!dryRun && !refused && plannedEdits.Count > 0)
        {
            var touchedProjects = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (IGrouping<string, PlannedNetEdit> bySheet in plannedEdits.GroupBy(e => e.DocumentPath, StringComparer.OrdinalIgnoreCase))
            {
                string sheetPath = bySheet.Key;
                IServerDocument serverDoc = SchEdit.OpenClientDocument(client, sheetPath);
                ISch_Document sheet = LiveDesign.RequireSchematic(sheetPath, load: true);
                var robot = LiveDesign.SchServer.GetState_RobotManager();
                SchEdit.InProcess(client, () =>
                {
                    foreach (PlannedNetEdit edit in bySheet)
                    {
                        robot.SendMessage(edit.Object, null, SchEdit.BeginModify, null);

                        switch (edit.Object)
                        {
                            case ISch_NetLabel nl:
                                nl.SetState_Text(newName);
                                break;
                            case ISch_CrossSheetConnector osc:
                                osc.SetState_Text(newName);
                                break;
                            case ISch_Port port:
                                port.SetState_Name(newName);
                                port.SetState_Text(newName);
                                break;
                            case ISch_SheetEntry se:
                                se.SetState_Name(newName);
                                se.SetState_Text(newName);
                                break;
                            case ISch_HarnessEntry he:
                                he.SetState_Name(newName);
                                he.SetState_Text(newName);
                                break;
                            case ISch_PowerObject pwr:
                                pwr.SetState_Text(newName);
                                break;
                            case ISch_Pin pin:
                                pin.SetState_HiddenNetName(newName);
                                break;
                        }

                        robot.SendMessage(edit.Object, null, SchEdit.EndModify, null);
                        edit.Applied = true;
                        touchedProjects.Add(edit.ProjectPath);
                    }
                });

                sheet.GraphicallyInvalidate();
                serverDoc.SetModified(true);
                modifiedDocs.Add(sheetPath);
            }

            // Stage 5: Post-compile child projects so live netlists reflect the rename immediately.
            foreach (IProject proj in targetProjects)
            {
                if (touchedProjects.Contains(Path.GetFullPath(proj.DM_ProjectFullPath())))
                {
                    try { PanelFocusGuard.Preserve(() => proj.DM_Compile()); } catch (Exception ex) { warnings.Add("Post-refactor compile warning: " + ex.Message); }
                }
            }

            if (isMultiBoard)
            {
                warnings.Add("Child schematics were updated in memory (unsaved; 1 Ctrl+Z Undo per sheet). Run Update Child Projects / compile on the .MbsDoc to sync system net names.");
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.refactor_net_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("old_name", oldName);
        json.WriteString("new_name", newName);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("refused", refused);
        WriteStringArray(json, "hazards", hazards);
        json.WriteStartArray("edits");
        foreach (PlannedNetEdit e in plannedEdits)
        {
            json.WriteStartObject();
            json.WriteString("project_path", e.ProjectPath);
            json.WriteString("document_path", e.DocumentPath);
            json.WriteString("object_id", e.ObjectId);
            json.WriteString("kind", e.Kind);
            json.WriteString("old_text", e.OldText);
            json.WriteString("new_text", newName);
            json.WriteBoolean("applied", e.Applied);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        WriteStringArray(json, "modified_documents", modifiedDocs);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // manage_multiboard_assembly (UpdateAllParts, UpdatePart, Export3DStep, MeasureClearance)
    // -----------------------------------------------------------------------

    private static void ManageMultiBoardAssembly(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        string? partName = ObjectEdits.Text(input, "part_name")?.Trim();
        string? partNameB = ObjectEdits.Text(input, "part_name_b")?.Trim();
        string? outputPath = ObjectEdits.Text(input, "output_path")?.Trim();
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        if (action is not ("update_all_parts" or "update_part" or "export_step" or "measure_clearance"))
        {
            throw OperationException.BadInput("Unsupported action " + SchEdit.Quote(action) + "; use update_all_parts, update_part, export_step, or measure_clearance.");
        }

        IMBA2_SDK_Document mba = MultiBoardObjects.RequireMba(client, docPath);
        int partCount = mba.GetPartCount();
        var notes = new List<string>();
        var warnings = new List<string>();
        double? clearanceMm = null;
        string? writtenOutputPath = null;
        bool truncated = false;

        if (action == "update_all_parts")
        {
            if (dryRun)
            {
                notes.Add("Dry run: would call UpdateAllParts() across " + partCount.ToString(CultureInfo.InvariantCulture) + " assembly part(s).");
            }
            else
            {
                mba.UpdateAllParts();
                notes.Add("Synced all " + partCount.ToString(CultureInfo.InvariantCulture) + " assembly part(s) from child PCBs.");
            }
        }
        else if (action == "update_part")
        {
            if (string.IsNullOrWhiteSpace(partName))
            {
                throw OperationException.BadInput("part_name is required when action=update_part.");
            }

            IMBA2_SDK_Part part = FindMbaPart(mba, partName) ?? throw OperationException.NotFound(
                "part_not_found", "No assembly part matching " + SchEdit.Quote(partName) + " was found.");
            if (dryRun)
            {
                notes.Add("Dry run: would update assembly part " + SchEdit.Quote(part.GetName() ?? partName) + ".");
            }
            else
            {
                mba.UpdatePart(part);
                notes.Add("Updated assembly part " + SchEdit.Quote(part.GetName() ?? partName) + ".");
            }
        }
        else if (action == "export_step")
        {
            if (string.IsNullOrWhiteSpace(outputPath) || !Path.IsPathRooted(outputPath))
            {
                throw OperationException.BadInput("output_path (absolute .step/.stp file path) is required when action=export_step.");
            }

            string fullOut = Path.GetFullPath(outputPath);
            if (!fullOut.EndsWith(".step", StringComparison.OrdinalIgnoreCase) &&
                !fullOut.EndsWith(".stp", StringComparison.OrdinalIgnoreCase))
            {
                throw OperationException.BadInput("output_path must end with .step or .stp.");
            }

            writtenOutputPath = fullOut;
            if (dryRun)
            {
                notes.Add("Dry run: would export 3D STEP assembly to " + fullOut + ".");
            }
            else
            {
                string? parent = Path.GetDirectoryName(fullOut);
                if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(parent);
                mba.Export3DStep(fullOut, string.Empty);
                notes.Add("Exported 3D multi-board STEP assembly to " + fullOut + ".");
            }
        }
        else if (action == "measure_clearance")
        {
            if (string.IsNullOrWhiteSpace(partName) || string.IsNullOrWhiteSpace(partNameB))
            {
                throw OperationException.BadInput("part_name and part_name_b are required when action=measure_clearance.");
            }

            IMBA2_SDK_Part partA = FindMbaPart(mba, partName) ?? throw OperationException.NotFound("part_not_found", "Part A not found: " + partName);
            IMBA2_SDK_Part partB = FindMbaPart(mba, partNameB) ?? throw OperationException.NotFound("part_not_found", "Part B not found: " + partNameB);

            List<IMBA2_SDK_Component> compsA = CollectPartComponents(partA);
            List<IMBA2_SDK_Component> compsB = CollectPartComponents(partB);
            if (compsA.Count == 0 || compsB.Count == 0)
            {
                warnings.Add("One or both parts expose no sub-components for MeasureDistanceComponentToComponent (origin-to-origin distance fallback reported).");
                MultiBoardMath.Pose3D pa = MultiBoardObjects.ToPose(partA.GetTransform());
                MultiBoardMath.Pose3D pb = MultiBoardObjects.ToPose(partB.GetTransform());
                double dx = pa.X - pb.X, dy = pa.Y - pb.Y, dz = pa.Z - pb.Z;
                clearanceMm = Math.Round(Math.Sqrt(dx * dx + dy * dy + dz * dz), 4);
                notes.Add("Origin-to-origin distance between " + (partA.GetName() ?? partName) + " and " + (partB.GetName() ?? partNameB) + " is " + clearanceMm.Value.ToString(CultureInfo.InvariantCulture) + " mm.");
            }
            else
            {
                const double clearanceBudgetSeconds = 30.0;
                Stopwatch budget = Stopwatch.StartNew();
                double minDist = double.PositiveInfinity;
                int pairsChecked = 0;
                foreach (IMBA2_SDK_Component ca in compsA.Take(40))
                {
                    foreach (IMBA2_SDK_Component cb in compsB.Take(40))
                    {
                        if (budget.Elapsed.TotalSeconds >= clearanceBudgetSeconds)
                        {
                            truncated = true;
                            break;
                        }

                        try
                        {
                            double d = mba.MeasureDistanceComponentToComponent(ca, cb);
                            if (!double.IsNaN(d) && !double.IsInfinity(d) && d < minDist)
                            {
                                minDist = d;
                            }

                            pairsChecked++;
                        }
                        catch { }
                    }

                    if (truncated)
                    {
                        break;
                    }
                }

                if (truncated)
                {
                    warnings.Add(
                        "measure_clearance reached the 30-second UI-thread wall-clock budget after " +
                        pairsChecked.ToString(CultureInfo.InvariantCulture) +
                        " component pair(s); reporting best clearance measured so far.");
                }

                if (!double.IsInfinity(minDist))
                {
                    clearanceMm = Math.Round(minDist, 4);
                    notes.Add(
                        "Measured minimum 3D clearance across " + pairsChecked.ToString(CultureInfo.InvariantCulture) +
                        " component pair(s): " + clearanceMm.Value.ToString(CultureInfo.InvariantCulture) + " mm" +
                        (truncated ? " (truncated at 30 s wall-clock budget)." : "."));
                }
                else
                {
                    warnings.Add("Altium MeasureDistanceComponentToComponent did not return a finite distance.");
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.mba_action_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", docPath);
        json.WriteString("action", action);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteNumber("part_count", mba.GetPartCount());
        if (writtenOutputPath != null) json.WriteString("output_path", writtenOutputPath);
        if (clearanceMm.HasValue) json.WriteNumber("clearance_mm", clearanceMm.Value);
        if (truncated) json.WriteBoolean("truncated", true);
        WriteStringArray(json, "notes", notes);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    private const int c_BroadCast = 0;
    private const int SCHM_BeginModify = 1;
    private const int SCHM_EndModify = 2;
    private const int c_NoEventData = 0;

    private sealed record SdConflictRecord(string Id, string Kind, string Path, string OldValue, string CurrentValue, bool IsResolved);

    private sealed class PlannedNetEdit
    {
        internal PlannedNetEdit(string projectPath, string documentPath, string objectId, string kind, string oldText, ISch_BasicContainer obj)
        {
            ProjectPath = projectPath;
            DocumentPath = documentPath;
            ObjectId = objectId;
            Kind = kind;
            OldText = oldText;
            Object = obj;
        }

        internal string ProjectPath { get; }
        internal string DocumentPath { get; }
        internal string ObjectId { get; }
        internal string Kind { get; }
        internal string OldText { get; }
        internal ISch_BasicContainer Object { get; }
        internal bool Applied { get; set; }
    }

    private static (List<SystemModuleNode> Modules, List<SystemConnectionEdge> Connections, List<SdConflictRecord> Conflicts) ReadSdGraph(
        ISdDocument sdDoc,
        string projectDir,
        List<string> warnings)
    {
        var modules = new List<SystemModuleNode>();
        var entryToModule = new Dictionary<string, (string ModuleDes, string EntryDes)>(StringComparer.OrdinalIgnoreCase);

        int modCount = sdDoc.GetModuleCount();
        for (int i = 0; i < modCount; i++)
        {
            ISdModule? mod = sdDoc.GetModule(i);
            if (mod == null) continue;
            string des = mod.GetDesignator() ?? ("MOD" + (i + 1));
            string title = mod.GetTitle() ?? des;
            string rawSource = mod.GetSource() ?? string.Empty;
            string resolvedSource = ResolveRelativeTo(rawSource, projectDir);
            string boardFile = mod.GetBoardFileName() ?? string.Empty;
            int entryCount = mod.GetEntryCount();

            modules.Add(new SystemModuleNode(des, title, resolvedSource, boardFile, entryCount));
            for (int ei = 0; ei < entryCount; ei++)
            {
                ISdModuleEntry? entry = mod.GetEntry(ei);
                if (entry == null) continue;
                string eid = entry.GetId() ?? string.Empty;
                string edes = entry.GetDesignator() ?? ("E" + (ei + 1));
                if (eid.Length > 0) entryToModule[eid] = (des, edes);
            }
        }

        var connections = new List<SystemConnectionEdge>();
        int connCount = sdDoc.GetConnectionCount();
        for (int ci = 0; ci < connCount; ci++)
        {
            ISdConnection? conn = sdDoc.GetConnection(ci);
            if (conn == null) continue;
            string cid = conn.GetId() ?? ("conn:" + ci);
            string cdes = conn.GetDesignator() ?? cid;
            string cKind = AltiumNames.EnumText(conn.GetConnectionType().ToString());
            string fromMod = string.Empty, fromEnt = string.Empty, toMod = string.Empty, toEnt = string.Empty;
            var pinLinks = new List<SystemPinLink>();

            int physCount = conn.GetPhysicalConnectionCount();
            for (int pi = 0; pi < physCount; pi++)
            {
                ISdPhysicalConnection? phys = conn.GetPhysicalConnection(pi);
                if (phys == null) continue;
                ISdEntry? e1 = phys.GetEntry1();
                ISdEntry? e2 = phys.GetEntry2();
                string definedNet = phys.GetNet()?.GetDefinedName() ?? phys.GetNet()?.GetName() ?? string.Empty;

                (string m1, string en1) = ResolveEntryOwner(e1, entryToModule);
                (string m2, string en2) = ResolveEntryOwner(e2, entryToModule);
                if (fromMod.Length == 0 && m1.Length > 0) { fromMod = m1; fromEnt = en1; }
                if (toMod.Length == 0 && m2.Length > 0) { toMod = m2; toEnt = en2; }

                ISdPinList? pins1 = e1?.GetPins();
                if (pins1 != null)
                {
                    int pCount = pins1.GetCount();
                    for (int k = 0; k < pCount; k++)
                    {
                        ISdPin? pinA = pins1.Get(k);
                        if (pinA == null) continue;
                        ISdPin? pinB = pinA.GetMatedPin();
                        string netA = pinA.GetNet()?.GetName() ?? pinA.GetNet()?.GetDefinedName() ?? string.Empty;
                        string netB = pinB?.GetNet()?.GetName() ?? pinB?.GetNet()?.GetDefinedName() ?? string.Empty;
                        string sysNet = definedNet.Length > 0 ? definedNet : (pinA.GetNet()?.GetDefinedName() ?? string.Empty);

                        pinLinks.Add(new SystemPinLink(
                            m1,
                            en1,
                            pinA.GetNumber() ?? pinA.GetName() ?? string.Empty,
                            netA,
                            m2,
                            en2,
                            pinB?.GetNumber() ?? pinB?.GetName() ?? string.Empty,
                            netB,
                            sysNet));
                    }
                }
            }

            connections.Add(new SystemConnectionEdge(cid, cdes, cKind, fromMod, fromEnt, toMod, toEnt, pinLinks));
        }

        var conflicts = new List<SdConflictRecord>();
        try
        {
            int conflictCount = sdDoc.GetConflictCount();
            for (int i = 0; i < conflictCount; i++)
            {
                ISdConflict? cf = sdDoc.GetConflict(i);
                if (cf == null) continue;
                string oldVal = string.Empty, curVal = string.Empty;
                if (cf is ISdPinNetNameConflict pnc)
                {
                    oldVal = pnc.GetOldValue() ?? string.Empty;
                    curVal = pnc.GetCurrentValue() ?? string.Empty;
                }

                conflicts.Add(new SdConflictRecord(
                    cf.GetId() ?? ("conflict:" + i),
                    cf.GetConflictKind().ToString(),
                    cf.GetPath() ?? string.Empty,
                    oldVal,
                    curVal,
                    cf.GetIsResolved()));
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not read .MbsDoc conflicts: " + ex.Message);
        }

        return (modules, connections, conflicts);
    }

    private static (string ModuleDes, string EntryDes) ResolveEntryOwner(
        ISdEntry? entry,
        Dictionary<string, (string ModuleDes, string EntryDes)> entryToModule)
    {
        if (entry == null) return (string.Empty, string.Empty);
        string id = entry.GetId() ?? string.Empty;
        if (id.Length > 0 && entryToModule.TryGetValue(id, out var hit))
        {
            return hit;
        }

        ISdEntry? mated = entry.GetMatedEntry();
        string matedId = mated?.GetId() ?? string.Empty;
        if (matedId.Length > 0 && entryToModule.TryGetValue(matedId, out var matedHit))
        {
            return matedHit;
        }

        return (string.Empty, entry.GetDesignator() ?? string.Empty);
    }

    private static void RunLateBoundSystemErc(
        IProject project,
        IDocument mbsLogicalDoc,
        List<(string Severity, string Kind, string Description, string DocPath)> results,
        List<string> warnings)
    {
        try
        {
            if (!AltiumSdkCompat.TryRunMultiBoardSystemErc(mbsLogicalDoc))
            {
                warnings.Add("WS_Interfaces.IErcPerformer is not exposed on this Altium runtime; returning any existing project DM_Violations only.");
            }

            int vCount = project.DM_ViolationCount();
            for (int i = 0; i < vCount; i++)
            {
                IViolation? v = project.DM_Violations(i);
                if (v == null) continue;
                string kind = v.DM_ErrorKind().ToString();
                string sev = v.DM_ErrorLevel().ToString();
                string desc = v.DM_DescriptorString() ?? v.DM_DetailString() ?? string.Empty;
                string docPath = v.DM_OwnerDocumentFullPath() ?? string.Empty;
                results.Add((sev, kind, desc, docPath));
            }
        }
        catch (Exception ex)
        {
            warnings.Add("System ERC warning: " + ex.Message);
        }
    }

    private static string BuildMultiboardReportPayload(
        string title,
        string projectPath,
        SystemGraphAnalysis analysis,
        List<SystemConnectionEdge> connections,
        List<SdConflictRecord> conflicts,
        List<(string Severity, string Kind, string Description, string DocPath)> erc)
    {
        var findings = new List<object>();
        foreach (SdConflictRecord cf in conflicts.Where(c => !c.IsResolved))
        {
            findings.Add(new
            {
                id = cf.Id,
                severity = "warning",
                category = "MBS Conflict",
                title = cf.Kind + ": " + cf.Path,
                notes = "Old: " + cf.OldValue + " -> Current: " + cf.CurrentValue,
            });
        }

        foreach (var e in erc)
        {
            findings.Add(new
            {
                severity = e.Severity.Contains("Error", StringComparison.OrdinalIgnoreCase) ? "error" : "warning",
                category = "System ERC",
                title = e.Kind,
                notes = e.Description,
                document_path = e.DocPath,
            });
        }

        var payload = new
        {
            template = "multiboard_system",
            title,
            subtitle = projectPath,
            summary = "Live Multi-Board System Oracle snapshot: " +
                analysis.Modules.Count.ToString(CultureInfo.InvariantCulture) + " modules, " +
                connections.Count.ToString(CultureInfo.InvariantCulture) + " connections, " +
                analysis.SystemNets.Count.ToString(CultureInfo.InvariantCulture) + " system nets, " +
                analysis.C0Groups.Count.ToString(CultureInfo.InvariantCulture) + " C0 shared board group(s).",
            kpis = new[]
            {
                new { label = "Modules", value = analysis.Modules.Count.ToString(CultureInfo.InvariantCulture), tone = "info" },
                new { label = "System Nets", value = analysis.SystemNets.Count.ToString(CultureInfo.InvariantCulture), tone = "neutral" },
                new { label = "C0 Groups", value = analysis.C0Groups.Count.ToString(CultureInfo.InvariantCulture), tone = analysis.C0Groups.Count > 0 ? "warn" : "ok" },
                new { label = "Alias Diffs", value = analysis.SystemNets.Count(n => n.HasAliasMismatch).ToString(CultureInfo.InvariantCulture), tone = analysis.SystemNets.Any(n => n.HasAliasMismatch) ? "warn" : "ok" },
            },
            multiboard = new
            {
                modules = analysis.Modules.Select(m => new
                {
                    designator = m.Designator,
                    title = m.Title,
                    project_path = m.SourceProjectPath,
                    shared_source_group = analysis.ModuleSharedGroupByDesignator.TryGetValue(m.Designator, out string? g) ? g : null,
                }),
                connections = connections.Select(c => new
                {
                    from_module = c.FromModule,
                    from_connector = c.FromEntry,
                    to_module = c.ToModule,
                    to_connector = c.ToEntry,
                    connection_kind = c.ConnectionKind,
                    label = c.Designator,
                }),
                system_nets = analysis.SystemNets.Select(n => new
                {
                    system_net = n.SystemNet,
                    board_aliases = n.BoardAliases,
                    has_alias_mismatch = n.HasAliasMismatch,
                    repeated_board_fanout = n.RepeatedBoardFanout,
                    notes = n.Notes,
                }),
                hazards = analysis.Hazards,
            },
            findings,
        };

        return JsonSerializer.Serialize(payload);
    }

    private static IMBA2_SDK_Part? FindMbaPart(IMBA2_SDK_Document mba, string key)
    {
        int count = mba.GetPartCount();
        for (int i = 0; i < count; i++)
        {
            IMBA2_SDK_Part? part = mba.GetPart(i);
            if (part == null) continue;
            string id = "part:" + part.GetPartId();
            string name = part.GetName() ?? string.Empty;
            if (string.Equals(id, key, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(name, key, StringComparison.OrdinalIgnoreCase))
            {
                return part;
            }
        }

        return null;
    }

    private static List<IMBA2_SDK_Component> CollectPartComponents(IMBA2_SDK_Part part)
        => AltiumSdkCompat.CollectMultiBoardPartComponents(part);

    private static string ResolveRelativeTo(string path, string baseDir)
    {
        if (string.IsNullOrWhiteSpace(path)) return string.Empty;
        string trimmed = path.Trim();
        if (Path.IsPathRooted(trimmed) || string.IsNullOrEmpty(baseDir)) return trimmed;
        try { return Path.GetFullPath(Path.Combine(baseDir, trimmed)); }
        catch { return trimmed; }
    }

    private static void WriteStringArray(Utf8JsonWriter json, string name, IEnumerable<string> values)
    {
        json.WriteStartArray(name);
        foreach (string v in values) json.WriteStringValue(v);
        json.WriteEndArray();
    }
}
