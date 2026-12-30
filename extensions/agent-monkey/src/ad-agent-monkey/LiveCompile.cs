#nullable enable

using System;
using RT_Workspace;

namespace AgentMonkey.Altium;

/// <summary>
/// Ways to compile an open project. Adapted from the Altium interop plugin's
/// schematic compile preparation; none of them saves a document.
/// </summary>
internal static class LiveCompile
{
    internal static bool Run(IProject project, string strategy, ReadWarnings warnings) =>
        PanelFocusGuard.Preserve(() => RunCore(project, strategy, warnings));

    private static bool RunCore(IProject project, string strategy, ReadWarnings warnings)
    {
        switch (strategy)
        {
            case "dm_compile":
                return warnings.Try(() => project.DM_Compile(), false, "IProject.DM_Compile");
            case "compile_ex_all":
                return warnings.Try(
                    () =>
                    {
                        bool cancelled = false;
                        bool compiled = project.DM_CompileEx(true, ref cancelled);
                        return compiled && !cancelled;
                    },
                    false,
                    "IProject.DM_CompileEx(all)");
            case "main_compile_smart":
                return warnings.Try(() => project.DM_MainCompile(TCompileMode.eCompile_Smart, null, false, true), false, "IProject.DM_MainCompile(smart)");
            case "compile_smart_quiet":
                return warnings.Try(() => project.DM_MainCompile(TCompileMode.eCompile_Smart, null, false, false), false, "IProject.DM_MainCompile(smart_quiet)");
            case "main_compile_all":
                return warnings.Try(() => project.DM_MainCompile(TCompileMode.eCompile_All, null, false, true), false, "IProject.DM_MainCompile(all)");
            case "force_compile_all":
                return warnings.Try(() => project.DM_MainCompile(TCompileMode.eCompile_All, null, true, false), false, "IProject.DM_MainCompile(force_all)");
            case "project_or_document":
                return CompileProjectOrDocument(project, warnings);
            case "load_all_dm_compile":
                return warnings.Try(
                    () =>
                    {
                        project.DM_LoadAllLogicalDocuments();
                        return true;
                    },
                    false,
                    "IProject.DM_LoadAllLogicalDocuments") &&
                    warnings.Try(() => project.DM_Compile(), false, "IProject.DM_Compile");
            case "load_scrap_project_or_document":
                return LoadAndScrapCompile(project, warnings) && CompileProjectOrDocument(project, warnings);
            case "crossrefs_project_or_document":
                return AddMissingAutoCrossRefs(project, warnings) && CompileProjectOrDocument(project, warnings);
            case "load_scrap_crossrefs":
                return LoadAndScrapCompile(project, warnings) && AddMissingAutoCrossRefs(project, warnings) && CompileProjectOrDocument(project, warnings);
            case "scrap_true_dm_compile":
                foreach (IDocument document in LiveDesign.LogicalDocuments(project))
                {
                    if (IsSchematic(document))
                    {
                        warnings.Try(() => document.DM_ScrapCompile(true), false, "IDocument.DM_ScrapCompile(true) " + document.DM_FullPath());
                    }
                }

                return warnings.Try(() => project.DM_Compile(), false, "IProject.DM_Compile");
            case "workspace_compile":
                // What Altium's Project > Compile does: the compile command on the focused project.
                return warnings.Try(
                    () =>
                    {
                        DXP.Utils.RunCommand("WorkspaceManager:Compile", "ObjectKind=Project");
                        return true;
                    },
                    false,
                    "WorkspaceManager:Compile");
            default:
                throw new ArgumentOutOfRangeException(nameof(strategy), strategy, "Unknown compile strategy.");
        }
    }

    internal static bool IsSchematic(IDocument document) =>
        string.Equals(document.DM_DocumentKind(), "SCH", StringComparison.OrdinalIgnoreCase);

    private static bool CompileProjectOrDocument(IProject project, ReadWarnings warnings) =>
        warnings.Try(() => project.DM_CompileProjectOrDocument(null), false, "IProject.DM_CompileProjectOrDocument");

    private static bool AddMissingAutoCrossRefs(IProject project, ReadWarnings warnings) =>
        warnings.Try(
            () =>
            {
                project.DM_AddMissingAutoCrossRefs();
                return true;
            },
            false,
            "IProject.DM_AddMissingAutoCrossRefs");

    /// <summary>Loads each schematic of the project if needed, then compiles and scrap-compiles it.</summary>
    private static bool LoadAndScrapCompile(IProject project, ReadWarnings warnings)
    {
        bool ok = true;
        foreach (IDocument document in LiveDesign.LogicalDocuments(project))
        {
            if (!IsSchematic(document))
            {
                continue;
            }

            string path = document.DM_FullPath() ?? string.Empty;
            bool loaded = warnings.Try(() => document.DM_DocumentIsLoaded(), false, "IDocument.DM_DocumentIsLoaded " + path) ||
                warnings.Try(() => document.DM_LoadDocument(), false, "IDocument.DM_LoadDocument " + path);
            if (!loaded)
            {
                warnings.Add("could not load " + path);
                ok = false;
                continue;
            }

            ok &= warnings.Try(() => document.DM_Compile(), false, "IDocument.DM_Compile " + path);
            ok &= warnings.Try(() => document.DM_ScrapCompile(false), false, "IDocument.DM_ScrapCompile " + path);
        }

        return ok;
    }
}
