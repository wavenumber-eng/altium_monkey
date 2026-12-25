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

namespace AgentMonkey.Altium;

/// <summary>
/// Project-level parameter and assembly variant operations on an open .PrjPcb:
/// manage_project_parameters and manage_project_variants.
/// </summary>
internal static class ProjectMetadataOperations
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["manage_project_parameters"] = (input, json) => ManageParameters(client, input, json);
        operations["manage_project_variants"] = (input, json) => ManageVariants(client, input, json);
    }

    // -----------------------------------------------------------------------
    // manage_project_parameters
    // -----------------------------------------------------------------------

    private static void ManageParameters(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string action = ObjectEdits.Text(input, "action") ?? "list";
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();
        var notes = new List<string>();

        if (action == "set")
        {
            if (!input.TryGetProperty("parameters", out JsonElement arr) || arr.ValueKind != JsonValueKind.Array || arr.GetArrayLength() == 0)
            {
                throw OperationException.BadInput("parameters (non-empty array of {name, value}) is required when action=set.");
            }

            var pairs = new List<(string Name, string Value)>();
            foreach (JsonElement item in arr.EnumerateArray())
            {
                string name = ObjectEdits.Text(item, "name") ?? string.Empty;
                string value = ObjectEdits.Text(item, "value") ?? string.Empty;
                if (string.IsNullOrWhiteSpace(name))
                {
                    throw OperationException.BadInput("Each parameter must have a non-empty name.");
                }

                pairs.Add((name.Trim(), value));
            }

            if (!dryRun)
            {
                foreach (var (name, value) in pairs)
                {
                    IParameter? existing = project.DM_GetParameterByName(name);
                    if (existing != null)
                    {
                        existing.DM_SetValue(value);
                    }
                    else
                    {
                        project.DM_AddParameter(name, value);
                    }
                }

                MarkProjectModified(client, project, projectPath);
                notes.Add("Set " + pairs.Count + " project parameter" + (pairs.Count == 1 ? string.Empty : "s") + ". Project metadata edits are outside document Undo and remain unsaved until you save the .PrjPcb.");
            }
            else
            {
                notes.Add("Dry run: would set " + pairs.Count + " project parameter" + (pairs.Count == 1 ? string.Empty : "s") + ".");
            }
        }
        else if (action == "remove")
        {
            if (!input.TryGetProperty("names", out JsonElement namesEl) || namesEl.ValueKind != JsonValueKind.Array || namesEl.GetArrayLength() == 0)
            {
                throw OperationException.BadInput("names (non-empty array of parameter names) is required when action=remove.");
            }

            List<string> names = namesEl.EnumerateArray().Select(e => e.GetString() ?? string.Empty).Where(s => s.Length > 0).ToList();
            if (!dryRun)
            {
                int removed = 0;
                foreach (string name in names)
                {
                    if (project.DM_GetParameterByName(name) != null)
                    {
                        project.DM_RemoveParameterByName(name);
                        removed++;
                    }
                }

                if (removed > 0) MarkProjectModified(client, project, projectPath);
                notes.Add("Removed " + removed + " project parameter" + (removed == 1 ? string.Empty : "s") + ".");
            }
            else
            {
                notes.Add("Dry run: would remove up to " + names.Count + " project parameter(s).");
            }
        }
        else if (action != "list")
        {
            throw OperationException.BadInput("Unknown action " + SchEdit.Quote(action) + "; use list, set, or remove.");
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.project_parameters");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("action", action);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("project_modified", IsProjectModified(client, project, projectPath));
        json.WriteStartArray("parameters");
        int count = project.DM_ParameterCount();
        for (int i = 0; i < count; i++)
        {
            IParameter? p = project.DM_Parameters(i);
            if (p == null) continue;
            json.WriteStartObject();
            json.WriteString("name", p.DM_Name() ?? string.Empty);
            json.WriteString("value", p.DM_Value() ?? string.Empty);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteStartArray("notes");
        foreach (string n in notes) json.WriteStringValue(n);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // manage_project_variants
    // -----------------------------------------------------------------------

    private static void ManageVariants(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string action = ObjectEdits.Text(input, "action") ?? "list";
        string variantName = ObjectEdits.Text(input, "variant_name") ?? string.Empty;
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();
        var notes = new List<string>();

        if (action == "create_variant")
        {
            if (string.IsNullOrWhiteSpace(variantName))
            {
                throw OperationException.BadInput("variant_name is required when action=create_variant.");
            }

            if (FindVariantIndex(project, variantName) >= 0)
            {
                throw SchEdit.Refused(new List<string> { "A project variant named " + SchEdit.Quote(variantName) + " already exists." });
            }

            if (!dryRun)
            {
                IProjectVariant created = project.DM_AddProjectVariant() ??
                    throw new OperationException(500, "create_failed", "Altium did not create a project variant.");
                created.DM_SetDescription(variantName);
                created.DM_SetName(variantName);
                project.DM_ProjectVariantChanged();
                MarkProjectModified(client, project, projectPath);
                notes.Add("Created project variant " + SchEdit.Quote(variantName) + ".");
            }
            else
            {
                notes.Add("Dry run: would create project variant " + SchEdit.Quote(variantName) + ".");
            }
        }
        else if (action == "delete_variant")
        {
            if (string.IsNullOrWhiteSpace(variantName))
            {
                throw OperationException.BadInput("variant_name is required when action=delete_variant.");
            }

            int idx = FindVariantIndex(project, variantName);
            if (idx < 0)
            {
                throw OperationException.NotFound("variant_not_found", "No project variant named " + SchEdit.Quote(variantName) + ".");
            }

            if (!dryRun)
            {
                project.DM_RemoveProjectVariant(idx);
                project.DM_ProjectVariantChanged();
                MarkProjectModified(client, project, projectPath);
                notes.Add("Deleted project variant " + SchEdit.Quote(variantName) + ".");
            }
            else
            {
                notes.Add("Dry run: would delete project variant " + SchEdit.Quote(variantName) + ".");
            }
        }
        else if (action == "set_component")
        {
            if (string.IsNullOrWhiteSpace(variantName))
            {
                throw OperationException.BadInput("variant_name is required when action=set_component.");
            }

            string designator = ObjectEdits.Text(input, "designator") ?? string.Empty;
            if (string.IsNullOrWhiteSpace(designator))
            {
                throw OperationException.BadInput("designator is required when action=set_component.");
            }

            string rawKind = ObjectEdits.Text(input, "variation_kind") ?? string.Empty;
            string kindCanonical = RuleNames.CanonicalVariationKind(rawKind);
            if (kindCanonical.Length == 0)
            {
                throw OperationException.BadInput("variation_kind is required and must be FITTED, NOT_FITTED, or ALTERNATE.");
            }

            int idx = FindVariantIndex(project, variantName);
            if (idx < 0)
            {
                throw OperationException.NotFound("variant_not_found", "No project variant named " + SchEdit.Quote(variantName) + ".");
            }

            string? altPart = ObjectEdits.Text(input, "alternate_part");
            var paramOverrides = new List<(string Name, string Value)>();
            if (input.TryGetProperty("parameters", out JsonElement pArr) && pArr.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement p in pArr.EnumerateArray())
                {
                    string pn = ObjectEdits.Text(p, "name") ?? string.Empty;
                    string pv = ObjectEdits.Text(p, "value") ?? string.Empty;
                    if (string.IsNullOrWhiteSpace(pn)) throw OperationException.BadInput("Variant parameter override requires a non-empty name.");
                    paramOverrides.Add((pn.Trim(), pv));
                }
            }

            var removeParamNames = new List<string>();
            if (input.TryGetProperty("remove_parameters", out JsonElement remArr) && remArr.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement rp in remArr.EnumerateArray())
                {
                    string? name = rp.GetString()?.Trim();
                    if (!string.IsNullOrEmpty(name)) removeParamNames.Add(name);
                }
            }

            if (!dryRun)
            {
                IProjectVariant variant = project.DM_ProjectVariants(idx);
                IComponentVariation? compVar = variant.DM_FindComponentVariationByDesignator(designator);
                if (compVar == null)
                {
                    compVar = variant.DM_AddComponentVariation() ??
                        throw new OperationException(500, "create_failed", "Altium did not add a component variation for " + designator + ".");
                    compVar.DM_SetPhysicalDesignator(designator);
                }

                // Ensure UniqueId is bound from the compiled design so Variant Manager & save/reopen preserve it.
                if (string.IsNullOrWhiteSpace(compVar.DM_UniqueId()))
                {
                    string? resolvedUid = TryFindComponentUniqueId(project, designator);
                    if (!string.IsNullOrWhiteSpace(resolvedUid))
                    {
                        compVar.DM_SetUniqueId(resolvedUid);
                    }
                }

                TVariationKind vk = kindCanonical switch
                {
                    "NOT_FITTED" => TVariationKind.eVariation_NotFitted,
                    "ALTERNATE" => TVariationKind.eVariation_Alternate,
                    _ => TVariationKind.eVariation_None,
                };
                compVar.DM_SetVariationKind(vk);
                if (altPart != null)
                {
                    compVar.DM_SetAlternatePart(altPart);
                }

                foreach (string remName in removeParamNames)
                {
                    try
                    {
                        if (compVar.DM_FindParameterVariation(remName) != null)
                        {
                            compVar.DM_RemoveParameterVariationByName(remName);
                        }
                    }
                    catch
                    {
                        // Ignore if not present.
                    }
                }

                foreach (var (pn, pv) in paramOverrides)
                {
                    IParameterVariation? existingPv = compVar.DM_FindParameterVariation(pn);
                    if (existingPv == null)
                    {
                        existingPv = compVar.DM_AddParameterVariation() ??
                            throw new OperationException(500, "create_failed", "Altium did not add parameter variation " + SchEdit.Quote(pn) + " on " + designator + ".");
                        existingPv.DM_SetParameterName(pn);
                    }

                    existingPv.DM_SetVariedValue(pv);
                }

                project.DM_ProjectVariantChanged();
                MarkProjectModified(client, project, projectPath);
                notes.Add("Updated " + designator + " in variant " + SchEdit.Quote(variantName) + " to " + kindCanonical + ". Project variant edits are outside document Undo and remain unsaved until you save the .PrjPcb.");
            }
            else
            {
                notes.Add("Dry run: would set " + designator + " in variant " + SchEdit.Quote(variantName) + " to " + kindCanonical + ".");
            }
        }
        else if (action == "clear_component")
        {
            if (string.IsNullOrWhiteSpace(variantName))
            {
                throw OperationException.BadInput("variant_name is required when action=clear_component.");
            }

            string designator = ObjectEdits.Text(input, "designator") ?? string.Empty;
            if (string.IsNullOrWhiteSpace(designator))
            {
                throw OperationException.BadInput("designator is required when action=clear_component.");
            }

            int idx = FindVariantIndex(project, variantName);
            if (idx < 0)
            {
                throw OperationException.NotFound("variant_not_found", "No project variant named " + SchEdit.Quote(variantName) + ".");
            }

            IProjectVariant variant = project.DM_ProjectVariants(idx);
            int varIdx = FindComponentVariationIndex(variant, designator);
            if (varIdx < 0)
            {
                notes.Add(designator + " has no variation override in " + SchEdit.Quote(variantName) + ".");
            }
            else if (!dryRun)
            {
                variant.DM_RemoveComponentVariation(varIdx);
                project.DM_ProjectVariantChanged();
                MarkProjectModified(client, project, projectPath);
                notes.Add("Cleared variation override for " + designator + " in variant " + SchEdit.Quote(variantName) + ".");
            }
            else
            {
                notes.Add("Dry run: would clear variation override for " + designator + " in variant " + SchEdit.Quote(variantName) + ".");
            }
        }
        else if (action != "list")
        {
            throw OperationException.BadInput("Unknown action " + SchEdit.Quote(action) + "; use list, create_variant, delete_variant, set_component, or clear_component.");
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.project_variants");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("action", action);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("project_modified", IsProjectModified(client, project, projectPath));
        json.WriteStartArray("variants");
        int vCount = project.DM_ProjectVariantCount();
        for (int i = 0; i < vCount; i++)
        {
            IProjectVariant? variant = project.DM_ProjectVariants(i);
            if (variant == null) continue;
            string rawDesc = variant.DM_Description() ?? string.Empty;
            string rawName = variant.DM_Name() ?? string.Empty;
            string effectiveName = rawName.Length > 0 ? rawName : rawDesc;
            string effectiveDesc = rawDesc.Length > 0 ? rawDesc : rawName;
            if (action == "list" && variantName.Length > 0 &&
                !string.Equals(rawDesc, variantName, StringComparison.OrdinalIgnoreCase) &&
                !string.Equals(rawName, variantName, StringComparison.OrdinalIgnoreCase))
            {
                continue;
            }

            json.WriteStartObject();
            json.WriteString("name", effectiveName);
            json.WriteString("description", effectiveDesc);
            json.WriteBoolean("allow_variation_past_mask", variant.DM_AllowVariationPastMask());
            json.WriteStartArray("variations");
            int cCount = variant.DM_VariationCount();
            for (int c = 0; c < cCount; c++)
            {
                IComponentVariation? cv = variant.DM_Variations(c);
                if (cv == null) continue;
                string mappedKind = RuleNames.CanonicalVariationKind(cv.DM_VariationKind().ToString());
                if (mappedKind.Length == 0) mappedKind = "FITTED";
                json.WriteStartObject();
                json.WriteString("designator", cv.DM_PhysicalDesignator() ?? string.Empty);
                json.WriteString("unique_id", cv.DM_UniqueId() ?? string.Empty);
                json.WriteString("variation_kind", mappedKind);
                json.WriteString("alternate_part", cv.DM_AlternatePart() ?? string.Empty);
                json.WriteStartArray("parameters");
                int pCount = cv.DM_ParameterCount();
                for (int p = 0; p < pCount; p++)
                {
                    IParameter? param = cv.DM_Parameters(p);
                    if (param == null) continue;
                    string pName = param.DM_Name() ?? string.Empty;
                    IParameterVariation? pv = pName.Length > 0 ? cv.DM_FindParameterVariation(pName) : null;
                    json.WriteStartObject();
                    json.WriteString("name", pName);
                    json.WriteString("value", pv?.DM_VariedValue() ?? param.DM_Value() ?? string.Empty);
                    json.WriteEndObject();
                }

                json.WriteEndArray();
                json.WriteEndObject();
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

    private static int FindVariantIndex(IProject project, string name)
    {
        int count = project.DM_ProjectVariantCount();
        for (int i = 0; i < count; i++)
        {
            IProjectVariant? v = project.DM_ProjectVariants(i);
            if (v != null &&
                (string.Equals(v.DM_Description(), name, StringComparison.OrdinalIgnoreCase) ||
                 string.Equals(v.DM_Name(), name, StringComparison.OrdinalIgnoreCase)))
            {
                return i;
            }
        }

        return -1;
    }

    private static int FindComponentVariationIndex(IProjectVariant variant, string designator)
    {
        int count = variant.DM_VariationCount();
        for (int i = 0; i < count; i++)
        {
            IComponentVariation? cv = variant.DM_Variations(i);
            if (cv != null && string.Equals(cv.DM_PhysicalDesignator(), designator, StringComparison.OrdinalIgnoreCase))
            {
                return i;
            }
        }

        return -1;
    }

    private static string? TryFindComponentUniqueId(IProject project, string designator)
    {
        try
        {
            IDocument? flat = project.DM_DocumentFlattened();
            if (flat == null)
            {
                PanelFocusGuard.Preserve(() => project.DM_Compile());
                flat = project.DM_DocumentFlattened();
            }

            if (flat != null)
            {
                int count = flat.DM_ComponentCount();
                for (int i = 0; i < count; i++)
                {
                    IComponent? comp = flat.DM_Components(i);
                    if (comp == null) continue;
                    string des = comp.DM_PhysicalDesignator() ?? comp.DM_LogicalDesignator() ?? string.Empty;
                    if (string.Equals(des, designator, StringComparison.OrdinalIgnoreCase))
                    {
                        string uid = comp.DM_UniqueId() ?? string.Empty;
                        if (uid.Length > 0) return uid;
                    }
                }
            }
        }
        catch
        {
            // Non-fatal; physical designator is still set on IComponentVariation.
        }

        return null;
    }

    private static void MarkProjectModified(IClient client, IProject project, string projectPath)
    {
        IServerDocument? doc = project.DM_ServerDocument() ?? client.GetDocumentByPath(projectPath);
        doc?.SetModified(true);
    }

    private static bool IsProjectModified(IClient client, IProject project, string projectPath) =>
        project.DM_ServerDocument()?.GetModified() ?? client.GetDocumentByPath(projectPath)?.GetModified() ?? false;
}
