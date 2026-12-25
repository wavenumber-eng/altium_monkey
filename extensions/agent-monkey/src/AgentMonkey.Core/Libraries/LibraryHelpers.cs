using System;
using System.IO;

namespace AgentMonkey.Core.Libraries;

/// <summary>
/// Pure host-free helpers for normalizing Altium library paths, kinds, and
/// non-modal library management actions.
/// </summary>
public static class LibraryHelpers
{
    public static string CanonicalLibraryKind(string? pathOrType)
    {
        if (string.IsNullOrWhiteSpace(pathOrType))
        {
            return "unknown";
        }

        string trimmed = pathOrType.Trim();
        string ext = Path.GetExtension(trimmed).ToLowerInvariant();
        if (ext.Length > 0)
        {
            return ext switch
            {
                ".schlib" => "schlib",
                ".pcblib" => "pcblib",
                ".intlib" => "intlib",
                ".dblib" => "dblib",
                ".svndblib" => "svndblib",
                ".cmplib" => "cmplib",
                _ => "unknown",
            };
        }

        string lower = trimmed.ToLowerInvariant();
        if (lower.Contains("svndb", StringComparison.Ordinal)) return "svndblib";
        if (lower.Contains("dblib", StringComparison.Ordinal) || lower.Contains("database", StringComparison.Ordinal)) return "dblib";
        if (lower.Contains("intlib", StringComparison.Ordinal) || lower.Contains("integrated", StringComparison.Ordinal)) return "intlib";
        if (lower.Contains("pcblib", StringComparison.Ordinal) || lower.Contains("footprint", StringComparison.Ordinal)) return "pcblib";
        if (lower.Contains("schlib", StringComparison.Ordinal) || lower.Contains("schematic", StringComparison.Ordinal)) return "schlib";
        return "unknown";
    }

    public static bool IsSupportedInstalledLibraryExtension(string? filePath)
    {
        if (string.IsNullOrWhiteSpace(filePath))
        {
            return false;
        }

        string kind = CanonicalLibraryKind(filePath);
        return kind is "schlib" or "pcblib" or "intlib" or "dblib" or "svndblib";
    }

    public static string NormalizeManageAction(string? action)
    {
        return (action ?? string.Empty).Trim().ToLowerInvariant() switch
        {
            "install" or "add" => "install",
            "uninstall" or "remove" => "uninstall",
            "activate" or "enable" => "activate",
            "deactivate" or "disable" => "deactivate",
            _ => string.Empty,
        };
    }

    public static string NormalizeSourceTarget(string? target, string defaultTarget)
    {
        string raw = (target ?? string.Empty).Trim().ToLowerInvariant();
        if (raw.Length == 0)
        {
            return defaultTarget;
        }

        return raw switch
        {
            "symbol" or "schlib" => "symbol",
            "footprint" or "pcblib" => "footprint",
            "both" or "all" => "both",
            _ => string.Empty,
        };
    }

    public static bool IsEditableSourceKind(string? kind) =>
        string.Equals(kind, "schlib", StringComparison.OrdinalIgnoreCase) ||
        string.Equals(kind, "pcblib", StringComparison.OrdinalIgnoreCase);
}
