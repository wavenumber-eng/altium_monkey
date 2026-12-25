using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core.A365;

/// <summary>Structured comment anchor stored inside an A365 comment thread payload.</summary>
public sealed record CommentAnchorInfo(
    string? DocumentPath,
    string? DocumentName,
    string? ObjectId,
    string? Designator,
    double? X,
    double? Y,
    double? AreaX1,
    double? AreaY1,
    double? AreaX2,
    double? AreaY2,
    string? Units);

/// <summary>Parameter filter predicate for Altium 365 vault search.</summary>
public sealed record CloudParameterFilterSpec(
    string Name,
    string? EqualsValue,
    string? ContainsValue);

/// <summary>
/// Pure host-free helpers for Altium 365 / Enterprise Workspace operations:
/// GUID/date/status normalization, comment anchor encoding/decoding, downloaded
/// file classification, safe Windows path sanitization, and parametric search filtering.
/// </summary>
public static class A365Helpers
{
    public const string ZeroGuidNormalized = "00000000-0000-0000-0000-000000000000";

    private static readonly HashSet<string> ReservedWindowsNames = new(StringComparer.OrdinalIgnoreCase)
    {
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    };

    private static readonly char[] InvalidPathChars = Path.GetInvalidPathChars();
    private static readonly char[] InvalidSegmentChars = new[] { '*', '?', '"', '<', '>', '|', ':' };
    private static readonly System.Text.RegularExpressions.Regex EmbeddedUrlCredentialsRegex =
        new(@"\b([A-Za-z][A-Za-z0-9+.\-]*://)([^/\s@'""<>]+)@", System.Text.RegularExpressions.RegexOptions.Compiled);
    private static readonly System.Text.RegularExpressions.Regex AuthHeaderTokenRegex =
        new(@"(?i)\b(Authorization\s*:\s*)?(Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*", System.Text.RegularExpressions.RegexOptions.Compiled);
    private static readonly System.Text.RegularExpressions.Regex SensitiveQueryParamRegex =
        new(@"(?i)([?&](?:X-Amz-Signature|X-Amz-Credential|X-Amz-Security-Token|AWSAccessKeyId|Signature|sig|token|access_token|api_key|apikey|key|password|secret|sas|se|sp|sv)=)[^&\s'""<>]+", System.Text.RegularExpressions.RegexOptions.Compiled);
    private static readonly System.Text.RegularExpressions.Regex WordLtbRegex =
        new(@"(?i)\bltb\b", System.Text.RegularExpressions.RegexOptions.Compiled);

    /// <summary>Returns the first non-whitespace string in <paramref name="values"/>, or empty string.</summary>
    public static string FirstNonEmpty(params string?[] values)
    {
        if (values == null) return string.Empty;
        foreach (string? v in values)
        {
            if (!string.IsNullOrWhiteSpace(v))
            {
                return v!.Trim();
            }
        }

        return string.Empty;
    }

    /// <summary>
    /// Formats an Altium EDMS OLE Automation date (double, stored in UTC) as ISO-8601 UTC,
    /// without shifting by the host machine's local timezone offset.
    /// </summary>
    public static string FormatOleDateUtc(double oaDate)
    {
        if (double.IsNaN(oaDate) || double.IsInfinity(oaDate) || oaDate <= 1.0)
        {
            return string.Empty;
        }

        try
        {
            DateTime utc = DateTime.SpecifyKind(DateTime.FromOADate(oaDate), DateTimeKind.Utc);
            return utc.ToString("O", CultureInfo.InvariantCulture);
        }
        catch
        {
            return string.Empty;
        }
    }

    /// <summary>Normalizes a GUID string for case-insensitive equality (strips whitespace and outer braces).</summary>
    public static string NormalizeGuid(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        string trimmed = raw.Trim();
        if (trimmed.Length >= 2 && trimmed[0] == '{' && trimmed[^1] == '}')
        {
            trimmed = trimmed.Substring(1, trimmed.Length - 2).Trim();
        }

        return trimmed.ToUpperInvariant();
    }

    /// <summary>Returns true when <paramref name="raw"/> is empty, whitespace, or Delphi's all-zeros GUID_NULL.</summary>
    public static bool IsNullOrZeroGuid(string? raw)
    {
        string norm = NormalizeGuid(raw);
        return norm.Length == 0 || string.Equals(norm, ZeroGuidNormalized, StringComparison.Ordinal);
    }

    /// <summary>Returns true when <paramref name="raw"/> parses as a valid non-empty, non-zero GUID.</summary>
    public static bool IsValidNonZeroGuid(string? raw)
    {
        string norm = NormalizeGuid(raw);
        return norm.Length > 0 &&
            !string.Equals(norm, ZeroGuidNormalized, StringComparison.Ordinal) &&
            Guid.TryParse(norm, out Guid parsed) &&
            parsed != Guid.Empty;
    }

    /// <summary>Strips embedded URL credentials, Bearer/Basic tokens, and presigned URL secrets before surfacing server errors.</summary>
    public static string SanitizeServerError(string? raw, int maxLength = 1000)
    {
        if (string.IsNullOrWhiteSpace(raw)) return string.Empty;
        string cleaned = StripUrlCredentials(raw.Trim());
        cleaned = AuthHeaderTokenRegex.Replace(cleaned, "$1$2 [REDACTED]");
        cleaned = SensitiveQueryParamRegex.Replace(cleaned, "$1[REDACTED]");
        return Truncate(cleaned, maxLength) ?? string.Empty;
    }

    /// <summary>Compares two GUID strings ignoring whitespace, case, and optional outer braces.</summary>
    public static bool SameGuid(string? left, string? right)
    {
        string a = NormalizeGuid(left);
        string b = NormalizeGuid(right);
        return a.Length > 0 && string.Equals(a, b, StringComparison.Ordinal);
    }

    /// <summary>Maps Altium's numeric comment thread status to a canonical token.</summary>
    public static string CanonicalCommentStatus(int status) => status switch
    {
        0 => "open",
        1 => "resolved",
        _ => "status_" + status.ToString(CultureInfo.InvariantCulture),
    };

    /// <summary>Returns true when a comment thread status matches the requested filter ("all", "open", "resolved").</summary>
    public static bool MatchesCommentStatusFilter(string status, string? filter)
    {
        if (string.IsNullOrWhiteSpace(filter))
        {
            return true;
        }

        string f = filter.Trim().ToLowerInvariant();
        if (f is "all" or "*")
        {
            return true;
        }

        return string.Equals(status, f, StringComparison.OrdinalIgnoreCase);
    }

    /// <summary>
    /// Normalizes Altium's component revision status string (from <c>ISch_Component.GetState_RevisionStatus</c>)
    /// into a consistent token such as <c>up_to_date</c>, <c>out_of_date</c>, <c>not_found</c>, or <c>offline</c>.
    /// </summary>
    public static string NormalizeRevisionStatus(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return string.Empty;
        }

        string s = raw.Trim();
        string lower = s.ToLowerInvariant();
        if (lower.Contains("up to date") || lower.Contains("up_to_date") || lower == "uptodate" || lower == "latest")
        {
            return "up_to_date";
        }

        if (lower.Contains("out of date") || lower.Contains("out_of_date") || lower == "outofdate" || lower.Contains("newer"))
        {
            return "out_of_date";
        }

        if (lower.Contains("not found") || lower.Contains("missing") || lower.Contains("unlinked"))
        {
            return "not_found";
        }

        if (lower.Contains("offline") || lower.Contains("disconnected"))
        {
            return "offline";
        }

        return lower.Replace(' ', '_').Replace('-', '_');
    }

    /// <summary>Classifies a downloaded cloud item file path by Altium file extension.</summary>
    public static string ClassifyDownloadedFileKind(string filePath)
    {
        if (string.IsNullOrWhiteSpace(filePath))
        {
            return "other";
        }

        string ext = Path.GetExtension(filePath).Trim().ToLowerInvariant();
        return ext switch
        {
            ".schlib" or ".schsym" or ".schdoc" => "symbol",
            ".pcblib" or ".pcbdoc" or ".footprint" => "footprint",
            ".step" or ".stp" or ".iges" or ".igs" or ".par" or ".x_t" or ".x_b" => "model_3d",
            ".pdf" or ".htm" or ".html" or ".txt" or ".md" => "datasheet",
            ".cmplib" or ".cmp" or ".intlib" => "component",
            ".ckt" or ".mdl" or ".sub" or ".cir" or ".ibs" or ".spi" => "simulation",
            ".bomdoc" or ".csv" or ".xlsx" => "bom",
            ".png" or ".jpg" or ".jpeg" or ".svg" or ".bmp" => "image",
            ".xml" or ".sls" or ".layerstack" => "stackup",
            ".outjob" => "outjob",
            _ => "other",
        };
    }

    /// <summary>
    /// Sanitizes a single folder/file name segment for Windows paths: strips traversal,
    /// truncates to 80 chars BEFORE empty/reserved checks, and rejects Windows reserved
    /// device names both bare (<c>CON</c>) and dotted (<c>CON.txt</c>, <c>NUL.SchLib</c>).
    /// </summary>
    public static string SanitizePathSegment(string? raw, string fallback = "item")
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return fallback;
        }

        var sb = new StringBuilder(raw.Length);
        foreach (char c in raw.Trim())
        {
            if (char.IsLetterOrDigit(c) || c is '-' or '_' or '.')
            {
                sb.Append(c);
            }
            else if (char.IsWhiteSpace(c) || c is '/' or '\\' or ':' or '{' or '}')
            {
                if (sb.Length > 0 && sb[^1] != '_')
                {
                    sb.Append('_');
                }
            }
        }

        string cleaned = sb.ToString();
        while (cleaned.Contains("..", StringComparison.Ordinal))
        {
            cleaned = cleaned.Replace("..", "_", StringComparison.Ordinal);
        }

        cleaned = cleaned.Trim('.', '_', ' ');
        if (cleaned.Length > 80)
        {
            cleaned = cleaned.Substring(0, 80).TrimEnd('.', '_', ' ');
        }

        if (cleaned.Length == 0 || IsReservedWindowsDeviceName(cleaned))
        {
            return fallback;
        }

        return cleaned;
    }

    private static bool IsReservedWindowsDeviceName(string segment)
    {
        int dot = segment.IndexOf('.');
        string stem = (dot >= 0 ? segment.Substring(0, dot) : segment).Trim();
        return ReservedWindowsNames.Contains(stem);
    }

    /// <summary>
    /// Validates that a requested destination directory is a safe local Windows drive path
    /// (<c>[A-Za-z]:\...</c> or <c>[A-Za-z]:/...</c>), rejecting UNC shares (<c>\\host\share</c>),
    /// Win32 device paths (<c>\\?\...</c>, <c>\\.\...</c>), Alternate Data Streams (<c>:</c> after drive),
    /// invalid characters, and relative or trailing-dot traversal segments.
    /// </summary>
    public static bool IsSafeDestinationDirectory(string? path)
    {
        if (string.IsNullOrWhiteSpace(path))
        {
            return false;
        }

        string trimmed = path.Trim();
        if (trimmed.Length < 3)
        {
            return false;
        }

        // Reject UNC, device paths, and non-drive roots.
        if (trimmed.StartsWith("\\\\", StringComparison.Ordinal) ||
            trimmed.StartsWith("//", StringComparison.Ordinal))
        {
            return false;
        }

        if (!char.IsLetter(trimmed[0]) || trimmed[1] != ':' || (trimmed[2] != '\\' && trimmed[2] != '/'))
        {
            return false;
        }

        // Reject embedded colons (Windows Alternate Data Streams) and invalid path chars.
        if (trimmed.IndexOf(':', 2) >= 0)
        {
            return false;
        }

        if (trimmed.IndexOfAny(InvalidPathChars) >= 0)
        {
            return false;
        }

        string remainder = trimmed.Substring(3);
        string[] parts = remainder.Split(new[] { '\\', '/' }, StringSplitOptions.RemoveEmptyEntries);
        if (parts.Length == 0)
        {
            // Never allow bare drive roots like C:\ or E:/
            return false;
        }

        foreach (string rawPart in parts)
        {
            if (rawPart.EndsWith('.') || rawPart.EndsWith(' '))
            {
                return false;
            }

            string part = rawPart.Trim();
            if (part.Length == 0 ||
                part is "." or ".." ||
                part.TrimEnd('.', ' ').Length == 0 ||
                part.IndexOfAny(InvalidSegmentChars) >= 0 ||
                IsReservedWindowsDeviceName(part))
            {
                return false;
            }
        }

        return true;
    }

    /// <summary>
    /// Walks every existing directory/file segment from <paramref name="fullPath"/> up to
    /// <paramref name="stopAtRoot"/> (or the drive root) and returns true if any segment is a
    /// symlink, junction, or other NTFS reparse point.
    /// </summary>
    public static bool HasReparsePointInPath(string fullPath, string? stopAtRoot = null)
    {
        if (string.IsNullOrWhiteSpace(fullPath)) return false;
        try
        {
            string current = Path.GetFullPath(fullPath).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string? stop = string.IsNullOrWhiteSpace(stopAtRoot)
                ? null
                : Path.GetFullPath(stopAtRoot!).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);

            int guard = 0;
            while (!string.IsNullOrEmpty(current) && guard++ < 128)
            {
                if (File.Exists(current) || Directory.Exists(current))
                {
                    if ((File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0)
                    {
                        return true;
                    }
                }

                if (stop != null && string.Equals(current, stop, StringComparison.OrdinalIgnoreCase))
                {
                    break;
                }

                string? parent = Path.GetDirectoryName(current);
                if (string.IsNullOrEmpty(parent) || string.Equals(parent, current, StringComparison.OrdinalIgnoreCase))
                {
                    break;
                }

                current = parent.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            }

            return false;
        }
        catch
        {
            // Fail closed on unexpected filesystem inspection errors
            return true;
        }
    }

    /// <summary>Returns true when a path contains a VCS metadata directory segment (<c>.git</c> or <c>.svn</c>).</summary>
    public static bool ContainsVcsMetadataSegment(string? path)
    {
        if (string.IsNullOrWhiteSpace(path)) return false;
        foreach (string seg in path.Split(new[] { '\\', '/' }, StringSplitOptions.RemoveEmptyEntries))
        {
            if (string.Equals(seg, ".git", StringComparison.OrdinalIgnoreCase) ||
                string.Equals(seg, ".svn", StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
        }

        return false;
    }

    /// <summary>Returns true if <paramref name="text"/> contains NUL or disallowed control characters (other than CR/LF/TAB).</summary>
    public static bool ContainsDisallowedControlChar(string? text)
    {
        if (string.IsNullOrEmpty(text)) return false;
        foreach (char c in text)
        {
            if (c == '\0' || (char.IsControl(c) && c is not ('\r' or '\n' or '\t')))
            {
                return true;
            }
        }

        return false;
    }

    /// <summary>Returns true when <paramref name="candidatePath"/> resolves strictly inside <paramref name="rootDir"/>.</summary>
    public static bool IsPathUnderDirectory(string candidatePath, string rootDir)
    {
        try
        {
            string fullRoot = Path.GetFullPath(rootDir).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
                + Path.DirectorySeparatorChar;
            string fullCandidate = Path.GetFullPath(candidatePath);
            return fullCandidate.StartsWith(fullRoot, StringComparison.OrdinalIgnoreCase);
        }
        catch
        {
            return false;
        }
    }

    /// <summary>Returns true when two directories are identical or one is nested inside the other.</summary>
    public static bool PathsOverlap(string dirA, string dirB)
    {
        try
        {
            string a = Path.GetFullPath(dirA).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string b = Path.GetFullPath(dirB).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            if (string.Equals(a, b, StringComparison.OrdinalIgnoreCase)) return true;
            return a.StartsWith(b + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase) ||
                b.StartsWith(a + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);
        }
        catch
        {
            return false;
        }
    }

    /// <summary>
    /// Encodes a structured <see cref="CommentAnchorInfo"/> into a JSON thread-data payload.
    /// If <paramref name="rawThreadData"/> is explicitly supplied without a structured anchor,
    /// preserves <paramref name="rawThreadData"/> verbatim.
    /// </summary>
    public static string BuildCommentThreadData(CommentAnchorInfo? anchor, string? rawThreadData)
    {
        if (anchor == null)
        {
            return string.IsNullOrWhiteSpace(rawThreadData) ? "{}" : rawThreadData!.Trim();
        }

        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms))
        {
            w.WriteStartObject();
            w.WritePropertyName("agent_monkey_anchor");
            w.WriteStartObject();
            if (!string.IsNullOrWhiteSpace(anchor.DocumentPath))
            {
                string dp = Truncate(anchor.DocumentPath!.Trim(), 1024)!;
                w.WriteString("document_path", dp);
                string docName = !string.IsNullOrWhiteSpace(anchor.DocumentName)
                    ? anchor.DocumentName!.Trim()
                    : Path.GetFileName(dp);
                if (!string.IsNullOrWhiteSpace(docName))
                {
                    w.WriteString("document_name", Truncate(docName, 256)!);
                }
            }
            else if (!string.IsNullOrWhiteSpace(anchor.DocumentName))
            {
                w.WriteString("document_name", Truncate(anchor.DocumentName!.Trim(), 256)!);
            }

            if (!string.IsNullOrWhiteSpace(anchor.ObjectId)) w.WriteString("object_id", Truncate(anchor.ObjectId!.Trim(), 128)!);
            if (!string.IsNullOrWhiteSpace(anchor.Designator)) w.WriteString("designator", Truncate(anchor.Designator!.Trim(), 128)!);
            if (anchor.X.HasValue) w.WriteNumber("x", anchor.X.Value);
            if (anchor.Y.HasValue) w.WriteNumber("y", anchor.Y.Value);
            if (anchor.AreaX1.HasValue) w.WriteNumber("area_x1", anchor.AreaX1.Value);
            if (anchor.AreaY1.HasValue) w.WriteNumber("area_y1", anchor.AreaY1.Value);
            if (anchor.AreaX2.HasValue) w.WriteNumber("area_x2", anchor.AreaX2.Value);
            if (anchor.AreaY2.HasValue) w.WriteNumber("area_y2", anchor.AreaY2.Value);
            if (!string.IsNullOrWhiteSpace(anchor.Units)) w.WriteString("units", Truncate(anchor.Units!.Trim(), 16)!);
            w.WriteEndObject();

            if (!string.IsNullOrWhiteSpace(rawThreadData) && rawThreadData!.Trim() != "{}")
            {
                w.WriteString("raw", rawThreadData.Trim());
            }

            w.WriteEndObject();
        }

        return Encoding.UTF8.GetString(ms.ToArray());
    }

    /// <summary>
    /// Attempts to parse a structured <see cref="CommentAnchorInfo"/> from a thread's JSON data payload.
    /// Truncates parsed string fields to schema <c>maxLength</c> bounds so external A365 thread data
    /// can never trigger output schema validation errors.
    /// </summary>
    public static CommentAnchorInfo? TryParseCommentAnchor(string? threadData)
    {
        if (string.IsNullOrWhiteSpace(threadData))
        {
            return null;
        }

        string trimmed = threadData.Trim();
        if (!trimmed.StartsWith('{'))
        {
            return null;
        }

        try
        {
            using JsonDocument doc = JsonDocument.Parse(trimmed);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return null;
            }

            JsonElement src = root.TryGetProperty("agent_monkey_anchor", out JsonElement nested) && nested.ValueKind == JsonValueKind.Object
                ? nested
                : root;

            string? docPath = Truncate(ReadString(src, "document_path"), 1024);
            string? docName = Truncate(ReadString(src, "document_name") ?? ReadString(src, "documentName"), 256);
            string? objId = Truncate(ReadString(src, "object_id") ?? ReadString(src, "objectId") ?? ReadString(src, "uniqueId"), 128);
            string? designator = Truncate(ReadString(src, "designator"), 128);
            double? x = ReadDouble(src, "x");
            double? y = ReadDouble(src, "y");
            double? ax1 = ReadDouble(src, "area_x1");
            double? ay1 = ReadDouble(src, "area_y1");
            double? ax2 = ReadDouble(src, "area_x2");
            double? ay2 = ReadDouble(src, "area_y2");
            string? units = Truncate(ReadString(src, "units"), 16);

            if (docPath == null && docName == null && objId == null && designator == null && !x.HasValue && !ax1.HasValue)
            {
                return null;
            }

            return new CommentAnchorInfo(docPath, docName, objId, designator, x, y, ax1, ay1, ax2, ay2, units);
        }
        catch
        {
            return null;
        }
    }

    /// <summary>Evaluates case-insensitive parametric filters against an item's parameter list.</summary>
    public static bool MatchesParameterFilters(
        IReadOnlyList<(string Name, string Value)> parameters,
        IReadOnlyList<CloudParameterFilterSpec>? filters)
    {
        if (filters == null || filters.Count == 0)
        {
            return true;
        }

        foreach (CloudParameterFilterSpec filter in filters)
        {
            if (string.IsNullOrWhiteSpace(filter.Name))
            {
                continue;
            }

            bool matched = false;
            foreach ((string name, string value) in parameters)
            {
                if (!string.Equals(name, filter.Name, StringComparison.OrdinalIgnoreCase))
                {
                    continue;
                }

                bool eqOk = filter.EqualsValue == null ||
                    string.Equals(value.Trim(), filter.EqualsValue.Trim(), StringComparison.OrdinalIgnoreCase);
                bool containsOk = filter.ContainsValue == null ||
                    value.IndexOf(filter.ContainsValue, StringComparison.OrdinalIgnoreCase) >= 0;

                if (eqOk && containsOk)
                {
                    matched = true;
                    break;
                }
            }

            if (!matched)
            {
                return false;
            }
        }

        return true;
    }

    /// <summary>Maps an Altium object-class filter token ("item", "item_revision", "folder", "all") to canonical token.</summary>
    public static string CanonicalObjectClassFilter(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return "all";
        }

        return raw.Trim().ToLowerInvariant() switch
        {
            "item" or "items" or "component" or "components" or "eobjectclass_item" => "item",
            "item_revision" or "revision" or "revisions" or "eobjectclass_itemrevision" => "item_revision",
            "folder" or "folders" or "eobjectclass_folder" => "folder",
            "all" or "*" => "all",
            _ => string.Empty,
        };
    }

    /// <summary>Truncates a non-null string to <paramref name="maxLength"/> characters if longer.</summary>
    public static string? Truncate(string? value, int maxLength)
    {
        if (value == null) return null;
        return value.Length <= maxLength ? value : value.Substring(0, maxLength);
    }

    /// <summary>Maps Altium <c>TProviderType</c> enum names to canonical VCS provider tokens.</summary>
    public static string CanonicalVcsProvider(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "none";
        return raw.Trim().ToLowerInvariant() switch
        {
            "ptcloudvcs" or "cloudvcs" or "cloud_vcs" => "cloud_vcs",
            "ptgit" or "git" => "git",
            "ptsvn" or "ptsharpsvn" or "svn" => "svn",
            "ptcvs" or "cvs" => "cvs",
            "ptisr" or "isr" => "isr",
            "ptnone" or "none" => "none",
            var other => other.StartsWith("pt", StringComparison.Ordinal) && other.Length > 2 ? other.Substring(2) : other,
        };
    }

    /// <summary>Maps Altium <c>TVCSStatus</c> enum names to canonical lowercase status tokens.</summary>
    public static List<string> CanonicalVcsStatusTokens(IEnumerable<string>? rawNames)
    {
        var tokens = new List<string>();
        if (rawNames == null) return tokens;

        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (string raw in rawNames)
        {
            if (string.IsNullOrWhiteSpace(raw)) continue;
            string tok = raw.Trim().ToLowerInvariant() switch
            {
                "vcscontrolled" or "controlled" => "controlled",
                "vcslocked" or "locked" => "locked",
                "vcsbyme" or "locked_by_me" => "locked_by_me",
                "vcsnomultiple" or "no_multiple" => "no_multiple",
                "vcsoutofdate" or "out_of_date" => "out_of_date",
                "vcsmodified" or "modified" => "modified",
                "vcsmissing" or "missing" => "missing",
                "vcsadded" or "added" => "added",
                "vcsdeleted" or "deleted" => "deleted",
                "vcsinconsistent" or "inconsistent" => "inconsistent",
                "vcsrefreshing" or "refreshing" => "refreshing",
                "vcsupdated" or "updated" => "updated",
                "vcsrenamed" or "renamed" => "renamed",
                "vcsmerged" or "merged" => "merged",
                "vcsconflicting" or "conflicting" => "conflicting",
                var other => other.StartsWith("vcs", StringComparison.Ordinal) && other.Length > 3 ? other.Substring(3) : other,
            };
            if (seen.Add(tok)) tokens.Add(tok);
        }

        return tokens;
    }

    /// <summary>Returns true when a file extension is safe to diff as UTF-8/ASCII text.</summary>
    public static bool IsTextDiffableFile(string? filePath)
    {
        if (string.IsNullOrWhiteSpace(filePath)) return false;
        string ext = Path.GetExtension(filePath).Trim().ToLowerInvariant();
        return ext is ".prjpcb" or ".prjmbd" or ".prjlib" or ".prjscr" or ".outjob"
            or ".json" or ".jsonc" or ".xml" or ".csv" or ".txt" or ".md"
            or ".ini" or ".rul" or ".sls" or ".yaml" or ".yml" or ".drc" or ".erc" or ".net";
    }

    /// <summary>
    /// Validates that a local file path is a safe local Windows drive path (same rules as
    /// <see cref="IsSafeDestinationDirectory"/>, rejecting UNC, device, ADS, and traversal paths).
    /// </summary>
    public static bool IsSafeLocalFilePath(string? path) => IsSafeDestinationDirectory(path);

    /// <summary>Sanitizes a file extension (e.g. <c>.PrjPcb</c>) for safe temporary-file naming.</summary>
    public static string SanitizeFileExtension(string? filePath)
    {
        if (string.IsNullOrWhiteSpace(filePath)) return string.Empty;
        string ext = Path.GetExtension(filePath.Trim());
        if (string.IsNullOrEmpty(ext) || ext[0] != '.') return string.Empty;
        var sb = new StringBuilder(16);
        sb.Append('.');
        for (int i = 1; i < ext.Length && sb.Length < 16; i++)
        {
            char c = ext[i];
            if (char.IsLetterOrDigit(c) || c is '_' or '-') sb.Append(c);
            else break;
        }

        return sb.Length > 1 ? sb.ToString() : string.Empty;
    }

    /// <summary>
    /// Validates a VCS revision token (commit SHA, SVN revision number, tag/ref) against
    /// CLI option injection (leading '-'), whitespace/control chars, traversal ('..'), and shell metacharacters.
    /// </summary>
    public static bool IsValidVcsRevisionToken(string? revision)
    {
        if (string.IsNullOrWhiteSpace(revision)) return false;
        string s = revision.Trim();
        if (s.Length > 128 || s[0] == '-' || s.Contains("..", StringComparison.Ordinal)) return false;
        foreach (char c in s)
        {
            if (char.IsWhiteSpace(c) || char.IsControl(c)) return false;
            if (c is ';' or '&' or '|' or '`' or '$' or '>' or '<' or '"' or '\'' or '\\' or '*' or '?' or '!' or '(' or ')')
            {
                return false;
            }
        }

        return true;
    }

    /// <summary>
    /// Strips any embedded <c>user:password@</c> credentials from standalone HTTP/HTTPS/SVN/SSH URLs
    /// AND from URLs embedded inside multi-word error sentences while leaving local paths untouched.
    /// </summary>
    public static string StripUrlCredentials(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return string.Empty;
        string trimmed = raw.Trim();
        if (!trimmed.Contains("://", StringComparison.Ordinal)) return trimmed;
        if (Uri.TryCreate(trimmed, UriKind.Absolute, out Uri? uri) && !string.IsNullOrEmpty(uri.UserInfo))
        {
            try
            {
                var builder = new UriBuilder(uri) { UserName = string.Empty, Password = string.Empty };
                if (builder.Uri.IsDefaultPort) builder.Port = -1;
                return builder.Uri.AbsoluteUri;
            }
            catch
            {
                // Fall through to regex scrub below.
            }
        }

        return EmbeddedUrlCredentialsRegex.Replace(trimmed, "$1");
    }

    /// <summary>
    /// Computes a compact bounded line diff between two text snapshots without external dependencies.
    /// Interns unique lines to integer IDs before LCS (&lt;= 800 lines each) for O(1) inner-loop equality,
    /// and slices oversized single lines so truncated diffs are never silently empty.
    /// </summary>
    public static (int AddedLines, int RemovedLines, bool Truncated, string DiffText) ComputeCompactTextDiff(
        string baseText,
        string targetText,
        int maxChars = 16000)
    {
        maxChars = Math.Clamp(maxChars, 256, 65536);
        string[] a = SplitLines(baseText);
        string[] b = SplitLines(targetText);
        var ops = new List<(char Op, string Line)>();

        if (a.Length <= 800 && b.Length <= 800)
        {
            BuildLcsDiff(a, b, ops);
        }
        else
        {
            BuildSimpleLineDiff(a, b, ops);
        }

        int added = 0;
        int removed = 0;
        var sb = new StringBuilder();
        bool truncated = false;

        for (int i = 0; i < ops.Count; i++)
        {
            (char op, string line) = ops[i];
            if (op == '+') added++;
            else if (op == '-') removed++;

            if (op == ' ')
            {
                bool nearChange =
                    (i > 0 && ops[i - 1].Op != ' ') ||
                    (i + 1 < ops.Count && ops[i + 1].Op != ' ');
                if (!nearChange) continue;
            }

            if (!truncated)
            {
                int remaining = maxChars - sb.Length;
                int needed = line.Length + 2; // op + line + '\n'
                if (needed <= remaining)
                {
                    sb.Append(op).Append(line).Append('\n');
                }
                else
                {
                    truncated = true;
                    if (remaining >= 2)
                    {
                        sb.Append(op);
                        int copyLen = Math.Min(line.Length, remaining - 2);
                        if (copyLen > 0) sb.Append(line, 0, copyLen);
                        sb.Append('\n');
                    }
                }
            }
        }

        return (added, removed, truncated, sb.ToString());
    }

    /// <summary>Computes a lowercase SHA-256 hex digest of a local file, or empty string on error.</summary>
    public static string ComputeSha256Hex(string filePath)
    {
        try
        {
            using FileStream fs = File.OpenRead(filePath);
            using var sha = System.Security.Cryptography.SHA256.Create();
            byte[] hash = sha.ComputeHash(fs);
            var sb = new StringBuilder(hash.Length * 2);
            foreach (byte b in hash) sb.Append(b.ToString("x2", CultureInfo.InvariantCulture));
            return sb.ToString();
        }
        catch
        {
            return string.Empty;
        }
    }

    /// <summary>Maps Altium <c>TTaskType</c> enum names (including Delphi typo <c>ttLyfeCycleChangeRequest</c>) to canonical tokens.</summary>
    public static string CanonicalTaskType(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "unknown";
        return raw.Trim().ToLowerInvariant() switch
        {
            "ttlyfecyclechangerequest" or "ttlifecyclechangerequest" or "lifecycle" or "lifecycle_change_request" => "lifecycle",
            "ttpartrequest" or "part_request" or "partrequest" => "part_request",
            "ttunknow" or "ttunknown" or "unknown" => "unknown",
            var other => other.StartsWith("tt", StringComparison.Ordinal) && other.Length > 2 ? other.Substring(2) : other,
        };
    }

    /// <summary>Maps Altium <c>TTaskStateType</c> enum names to canonical lowercase state tokens.</summary>
    public static string CanonicalTaskState(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "unknown";
        return raw.Trim().ToLowerInvariant() switch
        {
            "stawating" or "stawaiting" or "awaiting" => "awaiting",
            "stinprogress" or "in_progress" or "inprogress" => "in_progress",
            "stapproved" or "approved" => "approved",
            "strejected" or "rejected" => "rejected",
            "stcancelled" or "stcanceled" or "cancelled" or "canceled" => "cancelled",
            "stcompleted" or "completed" => "completed",
            "stunknow" or "stunknown" or "unknown" => "unknown",
            var other => other.StartsWith("st", StringComparison.Ordinal) && other.Length > 2 ? other.Substring(2) : other,
        };
    }

    /// <summary>Maps Altium <c>TTaskUserActionType</c> enum names to canonical snake_case action tokens.</summary>
    public static string CanonicalTaskUserAction(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "unknown";
        return raw.Trim().ToLowerInvariant() switch
        {
            "uatdirectchangetransition" or "direct_change_transition" => "direct_change_transition",
            "uatcreatetask" or "create_task" => "create_task",
            "uatapproverejecttask" or "approve_reject_task" => "approve_reject_task",
            "uatcanceltask" or "cancel_task" => "cancel_task",
            "uatdeletetask" or "delete_task" => "delete_task",
            "uatnoactions" or "no_actions" => "no_actions",
            "uatremind" or "remind" => "remind",
            "uatunknow" or "uatunknown" or "unknown" => "unknown",
            var other => other.StartsWith("uat", StringComparison.Ordinal) && other.Length > 3 ? other.Substring(3) : other,
        };
    }

    /// <summary>Returns true when a <c>manage_a365_tasks</c> action is read-only.</summary>
    public static bool IsTaskReadAction(string? action) =>
        (action ?? string.Empty).Trim().ToLowerInvariant() is
            "list_lifecycle_tasks" or "list_part_requests" or "get_stream" or "get_possible_actions";

    /// <summary>Returns true when a <c>manage_cloud_lifecycle</c> action is read-only.</summary>
    public static bool IsLifecycleReadAction(string? action) =>
        string.Equals((action ?? string.Empty).Trim(), "list_transitions", StringComparison.OrdinalIgnoreCase);

    /// <summary>Returns true when a schematic <c>create_objects</c> component item targets an A365 cloud component.</summary>
    public static bool IsCloudComponentSource(string? sourceKind, string? itemGuid, string? revisionGuid, string? hrid)
    {
        if (string.Equals((sourceKind ?? string.Empty).Trim(), "cloud", StringComparison.OrdinalIgnoreCase))
        {
            return true;
        }

        if (string.Equals((sourceKind ?? string.Empty).Trim(), "local", StringComparison.OrdinalIgnoreCase))
        {
            return false;
        }

        return !string.IsNullOrWhiteSpace(itemGuid) ||
            !string.IsNullOrWhiteSpace(revisionGuid) ||
            !string.IsNullOrWhiteSpace(hrid);
    }

    /// <summary>Returns true when a <c>manage_vcs</c> action requires an explicit non-empty <c>file_paths</c> list.</summary>
    public static bool VcsWriteRequiresFiles(string? action) =>
        (action ?? string.Empty).Trim().ToLowerInvariant() is "commit" or "lock" or "unlock" or "revert";

    /// <summary>Returns true when a <c>manage_vcs</c> action operates on an open local <c>project_path</c>.</summary>
    public static bool VcsWriteRequiresProjectPath(string? action) =>
        (action ?? string.Empty).Trim().ToLowerInvariant() is "fetch" or "commit" or "push" or "lock" or "unlock" or "revert";

    /// <summary>Returns true when <paramref name="value"/> contains a line break (\r/\n) or disallowed control character.</summary>
    public static bool ContainsLineBreakOrControlChar(string? value)
    {
        if (string.IsNullOrEmpty(value)) return false;
        foreach (char c in value)
        {
            if (c == '\r' || c == '\n' || c == '\0' || (char.IsControl(c) && c != '\t'))
            {
                return true;
            }
        }

        return false;
    }

    /// <summary>
    /// Infers an Altium document kind token (<c>SCHLIB</c>, <c>PCBLIB</c>, <c>CMPLIB</c>) from
    /// <paramref name="documentPath"/> and optional <paramref name="explicitKind"/>.
    /// When <paramref name="documentPath"/> is supplied, its extension MUST be a supported library
    /// extension and agree with <paramref name="explicitKind"/> if also supplied.
    /// </summary>
    public static string InferLibraryDocumentKind(string? explicitKind, string? documentPath)
    {
        string raw = (explicitKind ?? string.Empty).Trim().ToUpperInvariant();
        if (raw.Length > 0 && raw is not ("SCHLIB" or "PCBLIB" or "CMPLIB"))
        {
            return string.Empty;
        }

        string trimmedPath = (documentPath ?? string.Empty).Trim();
        if (trimmedPath.Length == 0)
        {
            return raw;
        }

        string extKind = Path.GetExtension(trimmedPath).ToLowerInvariant() switch
        {
            ".schlib" => "SCHLIB",
            ".pcblib" => "PCBLIB",
            ".cmplib" => "CMPLIB",
            _ => string.Empty,
        };
        if (extKind.Length == 0)
        {
            return string.Empty;
        }

        if (raw.Length > 0 && !string.Equals(raw, extKind, StringComparison.Ordinal))
        {
            return string.Empty;
        }

        return extKind;
    }

    /// <summary>Returns true when an ActiveBOM part-choice lifecycle string indicates supply-chain risk (NRND, Obsolete, EOL, LTB, etc.).</summary>
    public static bool IsActiveBomLifecycleRisk(string? lifecycleStatus)
    {
        if (string.IsNullOrWhiteSpace(lifecycleStatus)) return false;
        string normalized = lifecycleStatus.Trim().ToLowerInvariant().Replace('-', ' ').Replace('_', ' ');
        return normalized.Contains("obsolete", StringComparison.Ordinal) ||
            normalized.Contains("nrnd", StringComparison.Ordinal) ||
            normalized.Contains("not recommended", StringComparison.Ordinal) ||
            normalized.Contains("end of life", StringComparison.Ordinal) ||
            normalized.Contains("eol", StringComparison.Ordinal) ||
            normalized.Contains("last time buy", StringComparison.Ordinal) ||
            WordLtbRegex.IsMatch(normalized) ||
            normalized.Contains("discontinued", StringComparison.Ordinal);
    }

    private static string[] SplitLines(string? text) =>
        string.IsNullOrEmpty(text)
            ? Array.Empty<string>()
            : text.Replace("\r\n", "\n", StringComparison.Ordinal).Replace('\r', '\n').Split('\n');

    private static void BuildLcsDiff(string[] a, string[] b, List<(char Op, string Line)> ops)
    {
        int n = a.Length;
        int m = b.Length;
        var intern = new Dictionary<string, int>(Math.Min(n + m, 2048), StringComparer.Ordinal);
        var aIds = new int[n];
        var bIds = new int[m];
        int nextId = 1;
        for (int i = 0; i < n; i++)
        {
            if (!intern.TryGetValue(a[i], out int id)) intern[a[i]] = id = nextId++;
            aIds[i] = id;
        }

        for (int j = 0; j < m; j++)
        {
            if (!intern.TryGetValue(b[j], out int id)) intern[b[j]] = id = nextId++;
            bIds[j] = id;
        }

        var dp = new int[n + 1, m + 1];
        for (int i = n - 1; i >= 0; i--)
        {
            for (int j = m - 1; j >= 0; j--)
            {
                dp[i, j] = aIds[i] == bIds[j]
                    ? dp[i + 1, j + 1] + 1
                    : Math.Max(dp[i + 1, j], dp[i, j + 1]);
            }
        }

        int x = 0, y = 0;
        while (x < n && y < m)
        {
            if (aIds[x] == bIds[y])
            {
                ops.Add((' ', a[x]));
                x++;
                y++;
            }
            else if (dp[x + 1, y] >= dp[x, y + 1])
            {
                ops.Add(('-', a[x]));
                x++;
            }
            else
            {
                ops.Add(('+', b[y]));
                y++;
            }
        }

        while (x < n) ops.Add(('-', a[x++]));
        while (y < m) ops.Add(('+', b[y++]));
    }

    private static void BuildSimpleLineDiff(string[] a, string[] b, List<(char Op, string Line)> ops)
    {
        int max = Math.Max(a.Length, b.Length);
        for (int i = 0; i < max; i++)
        {
            bool hasA = i < a.Length;
            bool hasB = i < b.Length;
            if (hasA && hasB && string.Equals(a[i], b[i], StringComparison.Ordinal))
            {
                ops.Add((' ', a[i]));
            }
            else
            {
                if (hasA) ops.Add(('-', a[i]));
                if (hasB) ops.Add(('+', b[i]));
            }
        }
    }

    private static string? ReadString(JsonElement obj, string prop)
    {
        if (obj.TryGetProperty(prop, out JsonElement el) && el.ValueKind == JsonValueKind.String)
        {
            string? s = el.GetString();
            return string.IsNullOrWhiteSpace(s) ? null : s.Trim();
        }

        return null;
    }

    private static double? ReadDouble(JsonElement obj, string prop)
    {
        if (obj.TryGetProperty(prop, out JsonElement el) && el.ValueKind == JsonValueKind.Number && el.TryGetDouble(out double v) && !double.IsNaN(v) && !double.IsInfinity(v))
        {
            return v;
        }

        return null;
    }
}
