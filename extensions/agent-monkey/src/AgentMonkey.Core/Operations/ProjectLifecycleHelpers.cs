#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace AgentMonkey.Core.Operations;

/// <summary>
/// Pure host-free validation, dirty-state policy planning, and classification
/// helpers for project and document lifecycle operations.
/// </summary>
public static class ProjectLifecycleHelpers
{
    public const string PolicyRefuse = "refuse";
    public const string PolicySave = "save";
    public const string PolicyDiscard = "discard";

    public sealed record DirtyHandlingPlan(
        IReadOnlyList<string> ToSave,
        IReadOnlyList<string> ToDiscard);

    /// <summary>Validates and normalizes an <c>unsaved_changes</c> policy token.</summary>
    public static string ParseUnsavedChangesPolicy(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return PolicyRefuse;
        }

        string trimmed = raw!.Trim().ToLowerInvariant();
        return trimmed switch
        {
            PolicyRefuse => PolicyRefuse,
            PolicySave => PolicySave,
            PolicyDiscard => PolicyDiscard,
            _ => throw OperationException.BadInput(
                "unsaved_changes must be \"refuse\", \"save\", or \"discard\", got \"" + raw + "\"."),
        };
    }

    /// <summary>Validates mutually exclusive <c>project_path</c> vs <c>all</c> selectors for <c>close_project</c>.</summary>
    public static void ValidateCloseProjectSelectors(string? projectPath, bool all)
    {
        bool hasProject = !string.IsNullOrWhiteSpace(projectPath);
        if (hasProject && all)
        {
            throw OperationException.BadInput(
                "Provide either project_path or all: true for close_project, not both.");
        }

        if (!hasProject && !all)
        {
            throw OperationException.BadInput(
                "Provide project_path or set all: true for close_project.");
        }
    }

    /// <summary>Validates that <c>close_documents</c> specifies at least one target selector.</summary>
    public static void ValidateCloseDocumentsSelectors(bool hasDocumentPaths, bool hasProjectPath, bool allFreeDocuments)
    {
        if (!hasDocumentPaths && !hasProjectPath && !allFreeDocuments)
        {
            throw OperationException.BadInput(
                "Provide at least one target selector for close_documents: document_paths, project_path, or all_free_documents: true.");
        }
    }

    /// <summary>Validates <c>save_documents</c> selectors, ensuring <c>all_open</c> is not combined with narrow selectors.</summary>
    public static void ValidateSaveDocumentsSelectors(bool hasDocumentPaths, bool hasProjectPath, bool allOpen)
    {
        if (allOpen && (hasDocumentPaths || hasProjectPath))
        {
            throw OperationException.BadInput(
                "all_open: true cannot be combined with document_paths or project_path.");
        }

        if (!allOpen && !hasDocumentPaths && !hasProjectPath)
        {
            throw OperationException.BadInput(
                "Provide document_paths, project_path, or all_open: true to save.");
        }
    }

    /// <summary>Evaluates dirty paths against the requested policy, throwing HTTP 409 <c>unsaved_documents</c> on <c>refuse</c>.</summary>
    public static DirtyHandlingPlan PlanDirtyHandling(IReadOnlyList<string> dirtyPaths, string policy)
    {
        string normalizedPolicy = ParseUnsavedChangesPolicy(policy);
        var distinct = dirtyPaths
            .Where(p => !string.IsNullOrWhiteSpace(p))
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToList();

        if (distinct.Count == 0)
        {
            return new DirtyHandlingPlan(Array.Empty<string>(), Array.Empty<string>());
        }

        return normalizedPolicy switch
        {
            PolicyRefuse => throw new OperationException(409, "unsaved_documents", FormatUnsavedDocumentsMessage(distinct)),
            PolicySave => new DirtyHandlingPlan(distinct, Array.Empty<string>()),
            PolicyDiscard => new DirtyHandlingPlan(Array.Empty<string>(), distinct),
            _ => throw OperationException.BadInput("Unsupported unsaved_changes policy: " + normalizedPolicy),
        };
    }

    /// <summary>Formats a clear, deterministic HTTP 409 message naming every unsaved document.</summary>
    public static string FormatUnsavedDocumentsMessage(IReadOnlyList<string> dirtyPaths)
    {
        string listed = string.Join("; ", dirtyPaths);
        return "Refused because " + dirtyPaths.Count +
            (dirtyPaths.Count == 1 ? " document has" : " documents have") +
            " unsaved changes: " + listed +
            ". Save first with save_documents, or retry with unsaved_changes: \"save\" or \"discard\".";
    }

    /// <summary>True when a path refers to an Altium project or workspace file rather than a design document.</summary>
    public static bool IsProjectFilePath(string? path)
    {
        if (string.IsNullOrWhiteSpace(path))
        {
            return false;
        }

        string ext = Path.GetExtension(path!.Trim());
        return ext.StartsWith(".Prj", StringComparison.OrdinalIgnoreCase) ||
            ext.Equals(".LibPkg", StringComparison.OrdinalIgnoreCase) ||
            ext.Equals(".DsnWrk", StringComparison.OrdinalIgnoreCase);
    }

    /// <summary>True when a path refers to a compiled integrated library (<c>.IntLib</c>).</summary>
    public static bool IsIntLibPath(string? path) =>
        !string.IsNullOrWhiteSpace(path) &&
        Path.GetExtension(path!.Trim()).Equals(".IntLib", StringComparison.OrdinalIgnoreCase);

    /// <summary>True when a path refers to a 3D Multi-Board Assembly (<c>.MbaDoc</c>).</summary>
    public static bool IsMbaDocPath(string? path) =>
        !string.IsNullOrWhiteSpace(path) &&
        Path.GetExtension(path!.Trim()).Equals(".MbaDoc", StringComparison.OrdinalIgnoreCase);

    /// <summary>Best-effort fallback mapping from file extension to Altium server document kind.</summary>
    public static string InferDocumentKindFromExtension(string? path)
    {
        if (string.IsNullOrWhiteSpace(path))
        {
            return string.Empty;
        }

        return Path.GetExtension(path!.Trim()).ToUpperInvariant() switch
        {
            ".SCHDOC" => "SCH",
            ".PCBDOC" => "PCB",
            ".SCHLIB" => "SCHLIB",
            ".PCBLIB" => "PCBLIB",
            ".MBSDOC" => "SdDoc",
            ".MBADOC" => "MultiBoardAssembly",
            ".BOMDOC" => "BOMDOC",
            ".OUTJOB" => "OUTPUTJOB",
            ".HARDOC" => "Harness",
            ".LDRDOC" => "LayoutDrawing",
            ".DBLIB" => "DBLIB",
            ".SVNDBLIB" => "SVNDBLIB",
            ".INTLIB" => "INTLIB",
            ".TXT" or ".JSON" or ".CSV" or ".XML" or ".MD" or ".INI" => "TEXT",
            _ => string.Empty,
        };
    }

    /// <summary>Classifies an Altium <c>TErrorLevel</c> string as error vs warning.</summary>
    public static (bool IsError, bool IsWarning) ClassifyViolationLevel(string? rawLevel, bool isSuppressed = false)
    {
        if (isSuppressed || string.IsNullOrWhiteSpace(rawLevel))
        {
            return (false, false);
        }

        string level = rawLevel!.Trim();
        if (level.Equals("eNoReport", StringComparison.OrdinalIgnoreCase))
        {
            return (false, false);
        }

        if (level.IndexOf("Error", StringComparison.OrdinalIgnoreCase) >= 0)
        {
            return (true, false);
        }

        if (level.IndexOf("Warning", StringComparison.OrdinalIgnoreCase) >= 0)
        {
            return (false, true);
        }

        return (false, false);
    }
}
