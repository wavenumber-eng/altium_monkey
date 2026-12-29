#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_Workspace;
using rt_basic;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>
/// annotate_schematics: non-modal deterministic designator annotation across
/// schematic sheets of an open project, inside one SCH process Undo step.
/// </summary>
internal static class AnnotateOperation
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client) =>
        operations["annotate_schematics"] = (input, json) => Annotate(client, input, json);

    private static void Annotate(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        bool resetExisting = input.TryGetProperty("reset_existing", out JsonElement resetEl) && resetEl.GetBoolean();
        bool dryRun = input.TryGetProperty("dry_run", out JsonElement dryEl) && dryEl.GetBoolean();
        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();

        List<string> sheetPaths = LiveDesign.ProjectDocuments(client, project)
            .Where(d => string.Equals(d.DM_DocumentKind(), "SCH", StringComparison.OrdinalIgnoreCase))
            .Select(d => d.DM_FullPath())
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToList();

        if (input.TryGetProperty("sheets", out JsonElement requestedSheets) && requestedSheets.ValueKind == JsonValueKind.Array)
        {
            var wanted = requestedSheets.EnumerateArray()
                .Select(s => ReadOperations.LongPath(s.GetString() ?? string.Empty))
                .Where(s => s.Length > 0)
                .ToList();
            sheetPaths = sheetPaths.Where(sp => wanted.Any(w => LiveDesign.SamePath(sp, w))).ToList();
        }

        var warnings = new List<string>();
        var candidates = new List<SchematicHelpers.AnnotationCandidate>();
        var componentLookup = new Dictionary<(string Sheet, string Id), ISch_Component>();

        foreach (string sheetPath in sheetPaths)
        {
            ISch_Document sheet = LiveDesign.RequireSchematic(sheetPath, load: true);
            LiveDesign.Iterate(sheet, TIterationDepth.eIterateFirstLevel, item =>
            {
                if (item is ISch_Component comp)
                {
                    string id = comp.GetState_UniqueId() ?? string.Empty;
                    string des = comp.GetState_SchDesignator()?.GetState_Text() ?? string.Empty;
                    string libRef = comp.GetState_LibReference() ?? string.Empty;
                    TLocation loc = comp.GetState_Location();
                    candidates.Add(new SchematicHelpers.AnnotationCandidate(sheetPath, id, des, libRef, loc.X, loc.Y));
                    if (id.Length > 0)
                    {
                        componentLookup[(sheetPath, id)] = comp;
                    }
                }

                return true;
            });
        }

        var (assigned, duplicates) = SchematicHelpers.PlanDesignatorAnnotations(candidates, resetExisting);
        var modifiedSheets = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        if (!dryRun && assigned.Count > 0)
        {
            // Open client documents for each sheet being modified so edits live in the active editor memory.
            var bySheet = assigned.GroupBy(a => a.DocumentPath, StringComparer.OrdinalIgnoreCase).ToList();
            var servers = new Dictionary<string, IServerDocument>(StringComparer.OrdinalIgnoreCase);
            var sheets = new Dictionary<string, ISch_Document>(StringComparer.OrdinalIgnoreCase);
            foreach (var group in bySheet)
            {
                IServerDocument server = SchEdit.OpenClientDocument(client, group.Key);
                ISch_Document sheet = LiveDesign.RequireSchematic(group.Key, load: false);
                servers[group.Key] = server;
                sheets[group.Key] = sheet;
                LiveDesign.Iterate(sheet, TIterationDepth.eIterateFirstLevel, item =>
                {
                    if (item is ISch_Component comp)
                    {
                        string id = comp.GetState_UniqueId() ?? string.Empty;
                        if (id.Length > 0)
                        {
                            componentLookup[(group.Key, id)] = comp;
                        }
                    }

                    return true;
                });
            }

            ISch_RobotManager robots = LiveDesign.SchServer.GetState_RobotManager();
            var reverts = new Stack<Action>();
            SchEdit.InProcess(client, () =>
            {
                try
                {
                    foreach (SchematicHelpers.PlannedAnnotation plan in assigned)
                    {
                        if (!componentLookup.TryGetValue((plan.DocumentPath, plan.Id), out ISch_Component? comp))
                        {
                            warnings.Add("Component " + plan.Id + " on " + plan.DocumentPath + " disappeared before annotation.");
                            continue;
                        }

                        ISch_Designator? des = comp.GetState_SchDesignator();
                        if (des == null)
                        {
                            warnings.Add("Component " + plan.Id + " has no designator object.");
                            continue;
                        }

                        string oldText = des.GetState_Text() ?? string.Empty;
                        robots.SendMessage(des, null, SchEdit.BeginModify, null);
                        try
                        {
                            des.SetState_Text(plan.NewDesignator);
                        }
                        finally
                        {
                            robots.SendMessage(des, null, SchEdit.EndModify, null);
                        }

                        reverts.Push(() =>
                        {
                            robots.SendMessage(des, null, SchEdit.BeginModify, null);
                            try
                            {
                                des.SetState_Text(oldText);
                            }
                            finally
                            {
                                robots.SendMessage(des, null, SchEdit.EndModify, null);
                            }
                        });
                        modifiedSheets.Add(plan.DocumentPath);
                    }
                }
                catch (Exception exception)
                {
                    throw SchEdit.Reverted(new OperationException(500, "annotate_failed", "Annotation failed: " + exception.Message), SchEdit.Revert(reverts, "annotate_schematics"));
                }
                finally
                {
                    foreach (ISch_Document sheet in sheets.Values)
                    {
                        sheet.GraphicallyInvalidate();
                    }
                }
            });

            foreach (string modPath in modifiedSheets)
            {
                if (servers.TryGetValue(modPath, out IServerDocument? srv))
                {
                    srv.SetModified(true);
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.annotate_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteStartArray("assigned");
        foreach (SchematicHelpers.PlannedAnnotation a in assigned)
        {
            json.WriteStartObject();
            json.WriteString("document_path", a.DocumentPath);
            json.WriteString("id", a.Id);
            json.WriteString("old_designator", a.OldDesignator);
            json.WriteString("new_designator", a.NewDesignator);
            json.WriteString("lib_reference", a.LibReference);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteStartArray("duplicates");
        foreach (string dup in duplicates)
        {
            json.WriteStringValue(dup);
        }

        json.WriteEndArray();
        json.WriteStartArray("modified_documents");
        foreach (string mod in modifiedSheets.OrderBy(p => p, StringComparer.OrdinalIgnoreCase))
        {
            json.WriteStringValue(mod);
        }

        json.WriteEndArray();
        json.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            json.WriteStringValue(w);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }
}
