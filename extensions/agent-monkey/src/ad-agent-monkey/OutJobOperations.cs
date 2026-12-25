#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.OutJobs;
using RT_ClientServerInterface;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// Programmatic OutJob creation (<c>create_outjob</c>) and non-modal synchronous
/// execution (<c>run_outjob</c>) over a sanitized staged <c>.OutJob</c> copy.
/// </summary>
internal static class OutJobOperations
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["create_outjob"] = (input, json) => CreateOutJob(client, input, json);
        operations["run_outjob"] = (input, json) => RunOutJob(client, input, json);
    }

    // -----------------------------------------------------------------------
    // create_outjob
    // -----------------------------------------------------------------------

    private static void CreateOutJob(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string rawFilePath = ReadOperations.RequireAbsolutePath(input, "file_path");
        if (!rawFilePath.EndsWith(".OutJob", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput("file_path must end with .OutJob.");
        }

        string filePath = Path.GetFullPath(rawFilePath);
        string? projectPath = ObjectEdits.Text(input, "project_path")?.Trim();
        string? preset = ObjectEdits.Text(input, "preset")?.Trim();
        string? pcbDoc = ObjectEdits.Text(input, "pcb_document")?.Trim();
        string? schDoc = ObjectEdits.Text(input, "schematic_document")?.Trim();
        string outputDir = ObjectEdits.Text(input, "output_dir")?.Trim() ?? "Outputs";
        string variantName = ObjectEdits.Text(input, "variant_name")?.Trim() ?? "[No Variations]";
        string units = ObjectEdits.Text(input, "units")?.Trim() ?? string.Empty;
        bool overwrite = ObjectEdits.Flag(input, "overwrite") ?? false;
        bool addToProject = ObjectEdits.Flag(input, "add_to_project") ?? false;
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        List<string>? explicitOutputs = null;
        if (input.TryGetProperty("outputs", out JsonElement outArr) && outArr.ValueKind == JsonValueKind.Array)
        {
            explicitOutputs = outArr.EnumerateArray()
                .Where(e => e.ValueKind == JsonValueKind.String)
                .Select(e => e.GetString() ?? string.Empty)
                .Where(s => !string.IsNullOrWhiteSpace(s))
                .ToList();
        }

        IReadOnlyList<string> resolvedOutputs;
        try
        {
            resolvedOutputs = OutJobBuilder.ResolveOutputs(preset, explicitOutputs);
        }
        catch (ArgumentException ex)
        {
            throw OperationException.BadInput(ex.Message);
        }

        if (File.Exists(filePath) && !overwrite)
        {
            throw SchEdit.Refused(new List<string>
            {
                "OutJob file already exists at " + filePath + ". Pass overwrite: true to replace it.",
            });
        }

        var warnings = new List<string>();
        IProject? project = null;
        if (!string.IsNullOrWhiteSpace(projectPath))
        {
            project = LiveDesign.FindOpenProject(projectPath);
            if (project == null)
            {
                if (addToProject)
                {
                    throw OperationException.NotFound("project_not_found", "Project is not open in Altium: " + projectPath);
                }

                warnings.Add("Project is not open in Altium; could not auto-discover board/schematic filenames.");
            }
            else if (string.IsNullOrWhiteSpace(pcbDoc))
            {
                foreach (IDocument doc in LiveDesign.LogicalDocuments(project))
                {
                    string docPath = doc.DM_FullPath() ?? string.Empty;
                    if (docPath.EndsWith(".PcbDoc", StringComparison.OrdinalIgnoreCase))
                    {
                        pcbDoc = Path.GetFileName(docPath);
                        break;
                    }
                }
            }
        }

        string ini = OutJobBuilder.BuildIni(new OutJobBuildOptions(
            Name: Path.GetFileNameWithoutExtension(filePath),
            Outputs: resolvedOutputs,
            PcbDocument: pcbDoc ?? string.Empty,
            SchematicDocument: string.IsNullOrWhiteSpace(schDoc) ? "[Project Physical Documents]" : schDoc,
            OutputDir: outputDir,
            VariantName: variantName,
            Units: units));

        bool addedToProject = false;
        if (!dryRun)
        {
            string? parentDir = Path.GetDirectoryName(filePath);
            if (!string.IsNullOrEmpty(parentDir))
            {
                Directory.CreateDirectory(parentDir);
            }

            File.WriteAllText(filePath, ini, Encoding.Latin1);

            if (addToProject && project != null)
            {
                bool alreadyAttached = LiveDesign.LogicalDocuments(project)
                    .Any(d => LiveDesign.SamePath(d.DM_FullPath() ?? string.Empty, filePath));
                if (!alreadyAttached)
                {
                    project.DM_AddSourceDocument(filePath);
                    IServerDocument? projDoc = project.DM_ServerDocument() ?? client.GetDocumentByPath(project.DM_ProjectFullPath());
                    projDoc?.SetModified(true);
                    addedToProject = true;
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.create_outjob_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("file_path", filePath);
        json.WriteStartArray("outputs_configured");
        foreach (string o in resolvedOutputs) json.WriteStringValue(o);
        json.WriteEndArray();
        json.WriteBoolean("added_to_project", addedToProject);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // run_outjob
    // -----------------------------------------------------------------------

    private static void RunOutJob(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string outjobPath = Path.GetFullPath(ReadOperations.RequireAbsolutePath(input, "outjob_path"));
        string outputDir = Path.GetFullPath(ReadOperations.RequireAbsolutePath(input, "output_dir"));
        string? variantOverride = ObjectEdits.Text(input, "variant_name")?.Trim();
        bool compileFirst = ObjectEdits.Flag(input, "compile_first") ?? true;
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        var filterTokens = new List<string>();
        if (input.TryGetProperty("outputs", out JsonElement outArr) && outArr.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in outArr.EnumerateArray())
            {
                string? t = item.GetString()?.Trim();
                if (!string.IsNullOrEmpty(t)) filterTokens.Add(t);
            }
        }

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();

        if (!File.Exists(outjobPath))
        {
            throw OperationException.NotFound("file_not_found", "OutJob file not found: " + outjobPath);
        }

        var warnings = new List<string>();
        var executed = new List<(string Name, string Generator, string Category, bool Succeeded, string Message)>();
        var generatedFiles = new List<(string FullPath, string RelativePath, long Bytes)>();

        if (!dryRun)
        {
            Directory.CreateDirectory(outputDir);
        }

        if (compileFirst)
        {
            try
            {
                PanelFocusGuard.Preserve(() => project.DM_Compile());
            }
            catch (Exception ex)
            {
                warnings.Add("Project compile warning before OutJob: " + ex.Message);
            }
        }

        // Snapshot existing files in outputDir before running so we report newly written/updated files accurately.
        var beforeSnapshot = SnapshotDirectory(outputDir);

        // Stage a sanitized temporary .OutJob copy so we never mutate the tracked .OutJob or pop viewers/modals.
        string stageDir = Path.Combine(Path.GetTempPath(), "agent-monkey-outjob-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(stageDir);
        string stagedPath = Path.Combine(stageDir, Path.GetFileName(outjobPath));
        IServerDocument? openedStageDoc = null;

        try
        {
            string rawIni = File.ReadAllText(outjobPath, Encoding.Latin1);
            string sanitizedIni = OutJobBuilder.SanitizeForNonModalRun(rawIni, outputDir);
            File.WriteAllText(stagedPath, sanitizedIni, Encoding.Latin1);

            IWSM_OutputJobDocument? outjobDoc = LiveDesign.Workspace.DM_GetOutputJobDocumentByPath(stagedPath);
            if (outjobDoc == null)
            {
                openedStageDoc = client.OpenDocument("OUTPUTJOB", stagedPath);
                outjobDoc = LiveDesign.Workspace.DM_GetOutputJobDocumentByPath(stagedPath);
            }

            if (outjobDoc == null)
            {
                throw new OperationException(500, "outjob_load_failed", "Altium did not expose IWSM_OutputJobDocument for " + outjobPath + ".");
            }

            if (!string.IsNullOrWhiteSpace(variantOverride))
            {
                try { outjobDoc.SetState_VariantName(variantOverride); } catch { }
            }

            int outputerCount = outjobDoc.GetState_OutputerCount();
            for (int i = 0; i < outputerCount; i++)
            {
                IOutputer? outputer = outjobDoc.GetState_Outputer(i);
                if (outputer == null) continue;

                string generator = outputer.DM_GeneratorName() ?? string.Empty;
                string viewName = outputer.DM_ViewName() ?? outputer.DM_GetViewName() ?? generator;
                string category = outputer.DM_GetOutputCategory().ToString();

                if (filterTokens.Count > 0 && !MatchesFilter(filterTokens, viewName, generator, category))
                {
                    continue;
                }

                if (dryRun)
                {
                    executed.Add((viewName, generator, category, true, "Dry run: would execute outputer."));
                    continue;
                }

                if (!string.IsNullOrWhiteSpace(variantOverride))
                {
                    try { outputer.DM_SetState_VariantName(variantOverride); } catch { }
                }

                string subDir = Path.Combine(outputDir, SanitizeSubfolder(viewName.Length > 0 ? viewName : generator));
                Directory.CreateDirectory(subDir);

                bool ok = false;
                string msg = string.Empty;
                try
                {
                    var overrides = new StringBuilder();
                    ok = outputer.DM_Generate_OutputFilesTo(subDir, overrides);
                    if (!ok)
                    {
                        string genFile = string.Empty;
                        string tplFile = string.Empty;
                        ok = outputer.DM_Generate_Report(ref genFile, ref tplFile);
                        if (ok && !string.IsNullOrWhiteSpace(genFile))
                        {
                            msg = "Generated report: " + genFile;
                        }
                    }

                    if (ok && msg.Length == 0)
                    {
                        msg = "Generated into " + subDir;
                    }
                    else if (!ok && msg.Length == 0)
                    {
                        msg = "Outputer returned false (may require a Publish medium or PCB document in project).";
                    }
                }
                catch (Exception ex)
                {
                    ok = false;
                    msg = "Exception: " + ex.Message;
                }

                executed.Add((viewName, generator, category, ok, msg));
            }

            // Also attempt Publish mediums if any exist and matched filter (late-bound Generate on IOutputMedium).
            if (!dryRun)
            {
                int mediumCount = outjobDoc.GetState_OutputMediumCount();
                for (int m = 0; m < mediumCount; m++)
                {
                    IOutputMedium? medium = outjobDoc.GetState_OutputMedium(m);
                    if (medium == null) continue;
                    string medName = medium.GetState_Name() ?? string.Empty;
                    int medOutCount = outjobDoc.GetState_MediumOutputersCount(medium);
                    if (medOutCount == 0) continue;

                    // Only invoke late-bound Generate if a Publish/PDF medium wasn't already satisfied via IOutputer.
                    bool hasPdfOutputer = false;
                    for (int k = 0; k < medOutCount; k++)
                    {
                        IOutputer? mo = outjobDoc.GetState_MediumOutputer(medium, k);
                        string gen = mo?.DM_GeneratorName() ?? string.Empty;
                        if (gen.IndexOf("Print", StringComparison.OrdinalIgnoreCase) >= 0 ||
                            gen.IndexOf("Drawing", StringComparison.OrdinalIgnoreCase) >= 0)
                        {
                            if (filterTokens.Count == 0 || MatchesFilter(filterTokens, medName, gen, "Documentation"))
                            {
                                hasPdfOutputer = true;
                                break;
                            }
                        }
                    }

                    if (!hasPdfOutputer) continue;
                    if (AltiumSdkCompat.TryInvokeOutputMediumGenerate(medium, out string? genErr) && genErr != null)
                    {
                        warnings.Add("Publish medium " + medName + " warning: " + genErr);
                    }
                }
            }

            if (!dryRun && Directory.Exists(outputDir))
            {
                foreach (string file in Directory.EnumerateFiles(outputDir, "*", SearchOption.AllDirectories))
                {
                    var info = new FileInfo(file);
                    bool isNewOrUpdated = !beforeSnapshot.TryGetValue(file, out DateTime prevUtc) || info.LastWriteTimeUtc > prevUtc;
                    if (isNewOrUpdated)
                    {
                        string rel = Path.GetRelativePath(outputDir, file);
                        generatedFiles.Add((file, rel, info.Length));
                    }
                }
            }
        }
        finally
        {
            if (openedStageDoc != null)
            {
                try { client.CloseDocument(openedStageDoc); } catch { }
            }

            try
            {
                if (Directory.Exists(stageDir)) Directory.Delete(stageDir, recursive: true);
            }
            catch
            {
                // Best-effort cleanup of temp staged OutJob.
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.run_outjob_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("outjob_path", outjobPath);
        json.WriteString("output_dir", outputDir);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteStartArray("executed");
        foreach (var e in executed)
        {
            json.WriteStartObject();
            json.WriteString("name", e.Name);
            json.WriteString("generator", e.Generator);
            json.WriteString("category", e.Category);
            json.WriteBoolean("succeeded", e.Succeeded);
            json.WriteString("message", e.Message);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteStartArray("generated_files");
        foreach (var f in generatedFiles.OrderBy(f => f.RelativePath, StringComparer.OrdinalIgnoreCase))
        {
            json.WriteStartObject();
            json.WriteString("path", f.FullPath);
            json.WriteString("relative_path", f.RelativePath);
            json.WriteNumber("bytes", f.Bytes);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static bool MatchesFilter(List<string> tokens, string name, string generator, string category)
    {
        foreach (string t in tokens)
        {
            if (name.IndexOf(t, StringComparison.OrdinalIgnoreCase) >= 0 ||
                generator.IndexOf(t, StringComparison.OrdinalIgnoreCase) >= 0 ||
                category.IndexOf(t, StringComparison.OrdinalIgnoreCase) >= 0)
            {
                return true;
            }
        }

        return false;
    }

    private static Dictionary<string, DateTime> SnapshotDirectory(string dir)
    {
        var map = new Dictionary<string, DateTime>(StringComparer.OrdinalIgnoreCase);
        if (!Directory.Exists(dir)) return map;
        try
        {
            foreach (string file in Directory.EnumerateFiles(dir, "*", SearchOption.AllDirectories))
            {
                map[file] = File.GetLastWriteTimeUtc(file);
            }
        }
        catch { }

        return map;
    }

    private static string SanitizeSubfolder(string raw)
    {
        var sb = new StringBuilder(raw.Length);
        foreach (char ch in raw.Trim())
        {
            if (char.IsLetterOrDigit(ch) || ch == '-' || ch == '_') sb.Append(char.ToLowerInvariant(ch));
            else if (ch == ' ') sb.Append('_');
        }

        return sb.Length > 0 ? sb.ToString() : "output";
    }
}
