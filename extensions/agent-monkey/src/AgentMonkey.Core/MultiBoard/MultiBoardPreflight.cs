using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;

namespace AgentMonkey.Core.MultiBoard;

/// <summary>
/// Central-directory summary of a single <c>.MbaDoc</c> ZIP archive computed
/// without decompressing entry payloads or parsing CAD JSON.
/// </summary>
public sealed record MbaArchiveStats(
    string Path,
    long ArchiveCompressedBytes,
    long ArchiveUncompressedBytes,
    int EntryCount,
    int StepCount,
    long StepBytes,
    int CachedStepCount,
    int UncachedStepCount,
    long UncachedStepBytes,
    bool IsHeavy);

/// <summary>Result of lightweight off-UI Multi-Board pre-flight inspection.</summary>
public sealed record MultiBoardPreflightResult(
    IReadOnlyList<MbaArchiveStats> Assemblies,
    IReadOnlyList<string> Warnings)
{
    public static readonly MultiBoardPreflightResult Empty = new(
        Array.Empty<MbaArchiveStats>(),
        Array.Empty<string>());
}

/// <summary>
/// Lightweight off-UI pre-flight inspector for Multi-Board projects (<c>.PrjMbd</c>)
/// and 3D Multi-Board Assemblies (<c>.MbaDoc</c>). Uses only <c>.PrjMbd</c> INI
/// <c>DocumentPath=</c> scanning and built-in <see cref="ZipArchive"/> central-directory
/// metadata (<c>FullName</c>, <c>Length</c>, <c>CompressedLength</c>) — zero CAD/JSON
/// parser duplication, zero entry decompression, and fail-safe on missing or corrupt files.
/// </summary>
public static class MultiBoardPreflight
{
    public const long HeavyUncompressedBytesThreshold = 25L * 1024 * 1024;
    public const int HeavyUncachedStepCountThreshold = 25;
    public const long HeavyUncachedStepBytesThreshold = 20L * 1024 * 1024;

    private const double BytesPerMiB = 1024.0 * 1024.0;

    /// <summary>
    /// Inspects a project path off-UI. Returns <see cref="MultiBoardPreflightResult.Empty"/>
    /// immediately for non-<c>.PrjMbd</c> projects or unreadable files.
    /// </summary>
    public static MultiBoardPreflightResult InspectProject(string? projectPath, bool x3Available)
    {
        if (string.IsNullOrWhiteSpace(projectPath) ||
            !projectPath!.Trim().EndsWith(".PrjMbd", StringComparison.OrdinalIgnoreCase))
        {
            return MultiBoardPreflightResult.Empty;
        }

        string trimmedProject = projectPath.Trim();
        IReadOnlyList<string> mbaPaths = FindAssemblyPaths(trimmedProject);
        if (mbaPaths.Count == 0)
        {
            return MultiBoardPreflightResult.Empty;
        }

        var assemblies = new List<MbaArchiveStats>(mbaPaths.Count);
        var warnings = new List<string>();
        foreach (string mbaPath in mbaPaths)
        {
            MbaArchiveStats? stats = InspectMbaArchive(mbaPath);
            if (stats is null)
            {
                continue;
            }

            assemblies.Add(stats);
            if (stats.IsHeavy)
            {
                warnings.Add(FormatHeavyAssemblyWarning(trimmedProject, stats, x3Available));
            }
        }

        return assemblies.Count == 0 && warnings.Count == 0
            ? MultiBoardPreflightResult.Empty
            : new MultiBoardPreflightResult(assemblies, warnings);
    }

    /// <summary>
    /// Parses <c>DocumentPath=</c> lines from a <c>.PrjMbd</c> INI file and resolves
    /// any referenced <c>.MbaDoc</c> paths relative to the project folder. Fail-safe.
    /// </summary>
    public static IReadOnlyList<string> FindAssemblyPaths(string? prjMbdPath)
    {
        if (string.IsNullOrWhiteSpace(prjMbdPath))
        {
            return Array.Empty<string>();
        }

        string fullProjectPath;
        try
        {
            fullProjectPath = Path.GetFullPath(prjMbdPath!.Trim());
            if (!File.Exists(fullProjectPath))
            {
                return Array.Empty<string>();
            }
        }
        catch
        {
            return Array.Empty<string>();
        }

        string projectDir = Path.GetDirectoryName(fullProjectPath) ?? string.Empty;
        var results = new List<string>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        try
        {
            using var stream = new FileStream(fullProjectPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            using var reader = new StreamReader(stream);
            string? line;
            while ((line = reader.ReadLine()) is not null)
            {
                string trimmed = line.Trim();
                if (trimmed.Length == 0 || trimmed[0] == '[' || trimmed[0] == ';' || trimmed[0] == '#')
                {
                    continue;
                }

                int eq = trimmed.IndexOf('=');
                if (eq <= 0)
                {
                    continue;
                }

                string key = trimmed.Substring(0, eq).Trim();
                if (!string.Equals(key, "DocumentPath", StringComparison.OrdinalIgnoreCase))
                {
                    continue;
                }

                string rawVal = trimmed.Substring(eq + 1).Trim().Trim('"');
                if (rawVal.Length == 0 || !rawVal.EndsWith(".MbaDoc", StringComparison.OrdinalIgnoreCase))
                {
                    continue;
                }

                try
                {
                    string normalized = rawVal.Replace('/', '\\');
                    string resolved = Path.IsPathRooted(normalized)
                        ? Path.GetFullPath(normalized)
                        : Path.GetFullPath(Path.Combine(projectDir, normalized));
                    if (seen.Add(resolved))
                    {
                        results.Add(resolved);
                    }
                }
                catch
                {
                    // Skip malformed path entries without failing pre-flight.
                }
            }
        }
        catch
        {
            return Array.Empty<string>();
        }

        return results;
    }

    /// <summary>
    /// Reads only the ZIP central directory of a <c>.MbaDoc</c> archive and computes
    /// uncompressed size and uncached STEP payload metrics. Fail-safe: returns <c>null</c>
    /// if the file is missing, unreadable, or not a valid ZIP archive.
    /// </summary>
    public static MbaArchiveStats? InspectMbaArchive(string? mbaPath)
    {
        if (string.IsNullOrWhiteSpace(mbaPath))
        {
            return null;
        }

        string fullPath;
        try
        {
            fullPath = Path.GetFullPath(mbaPath!.Trim());
            if (!File.Exists(fullPath))
            {
                return null;
            }
        }
        catch
        {
            return null;
        }

        try
        {
            using var stream = new FileStream(fullPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            using var archive = new ZipArchive(stream, ZipArchiveMode.Read, leaveOpen: false);

            long compressedBytes = 0;
            long uncompressedBytes = 0;
            int entryCount = 0;
            var cachedKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var stepEntries = new List<(string Key, long UncompressedLength)>();

            foreach (ZipArchiveEntry entry in archive.Entries)
            {
                entryCount++;
                long compLen = entry.CompressedLength > 0 ? entry.CompressedLength : 0;
                long uncompLen = entry.Length > 0 ? entry.Length : 0;
                checked
                {
                    compressedBytes += compLen;
                    uncompressedBytes += uncompLen;
                }

                if (!TryParseNormalizedFolderStemAndExt(entry.FullName, out string cacheKey, out string ext))
                {
                    continue;
                }

                if (string.Equals(ext, ".xbf", StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(ext, ".c3d", StringComparison.OrdinalIgnoreCase))
                {
                    if (uncompLen > 0)
                    {
                        cachedKeys.Add(cacheKey);
                    }
                }
                else if (string.Equals(ext, ".stp", StringComparison.OrdinalIgnoreCase) ||
                         string.Equals(ext, ".step", StringComparison.OrdinalIgnoreCase))
                {
                    stepEntries.Add((cacheKey, uncompLen));
                }
            }

            long stepBytes = 0;
            int cachedStepCount = 0;
            int uncachedStepCount = 0;
            long uncachedStepBytes = 0;

            foreach ((string key, long len) in stepEntries)
            {
                checked
                {
                    stepBytes += len;
                }

                if (cachedKeys.Contains(key))
                {
                    cachedStepCount++;
                }
                else
                {
                    uncachedStepCount++;
                    checked
                    {
                        uncachedStepBytes += len;
                    }
                }
            }

            bool isHeavy =
                uncompressedBytes >= HeavyUncompressedBytesThreshold ||
                uncachedStepCount >= HeavyUncachedStepCountThreshold ||
                uncachedStepBytes >= HeavyUncachedStepBytesThreshold;

            return new MbaArchiveStats(
                fullPath,
                compressedBytes,
                uncompressedBytes,
                entryCount,
                stepEntries.Count,
                stepBytes,
                cachedStepCount,
                uncachedStepCount,
                uncachedStepBytes,
                isHeavy);
        }
        catch
        {
            return null;
        }
    }

    private static bool TryParseNormalizedFolderStemAndExt(string? rawFullName, out string cacheKey, out string ext)
    {
        cacheKey = string.Empty;
        ext = string.Empty;
        if (string.IsNullOrWhiteSpace(rawFullName))
        {
            return false;
        }

        string norm = rawFullName!.Replace('/', '\\').TrimStart('\\');
        if (norm.Length == 0 || norm[norm.Length - 1] == '\\')
        {
            return false;
        }

        int lastSlash = norm.LastIndexOf('\\');
        string folder = lastSlash >= 0 ? norm.Substring(0, lastSlash) : string.Empty;
        string fileName = lastSlash >= 0 ? norm.Substring(lastSlash + 1) : norm;

        int lastDot = fileName.LastIndexOf('.');
        if (lastDot <= 0 || lastDot >= fileName.Length - 1)
        {
            return false;
        }

        string stem = fileName.Substring(0, lastDot);
        ext = fileName.Substring(lastDot);
        cacheKey = folder + "|" + stem;
        return true;
    }

    private static string FormatHeavyAssemblyWarning(string projectPath, MbaArchiveStats stats, bool x3Available)
    {
        string mbaName = Path.GetFileName(stats.Path);
        string totalMiB = (stats.ArchiveUncompressedBytes / BytesPerMiB).ToString("0.0", CultureInfo.InvariantCulture);
        string uncachedMiB = (stats.UncachedStepBytes / BytesPerMiB).ToString("0.0", CultureInfo.InvariantCulture);

        string metrics = stats.UncachedStepCount > 0
            ? totalMiB + " MiB uncompressed, " +
              stats.UncachedStepCount.ToString(CultureInfo.InvariantCulture) + " uncached STEP entry/entries (" + uncachedMiB + " MiB)"
            : totalMiB + " MiB uncompressed";

        string prefix =
            "Multi-Board pre-flight: '" + mbaName + "' is a heavy 3D assembly (" + metrics + "). " +
            "Opening this .MbaDoc in Altium triggers sequential 3D STEP tessellation on Altium's UI thread and can stall Altium for minutes; " +
            "Agent Monkey will not auto-open it. Use get_multiboard_system for live .MbsDoc review. ";

        if (x3Available)
        {
            return prefix +
                "Headless `x3` is available: run `x3 inspect mba \"" + stats.Path + "\" --json`, `x3 compile \"" +
                projectPath + "\"`, or `x3 inspect system-nets \"" + projectPath + "\" --json` without stalling Altium.";
        }

        return prefix +
            "For headless offline Multi-Board inspection (`x3 inspect mba \"" + stats.Path + "\" --json`, `x3 compile \"" +
            projectPath + "\"`, `x3 inspect system-nets \"" + projectPath + "\" --json`), install the optional `x3` CLI " +
            "(not currently detected in get_session.companion_tools.x3; see https://github.com/wavenumber-eng/altium_monkey/releases).";
    }
}
