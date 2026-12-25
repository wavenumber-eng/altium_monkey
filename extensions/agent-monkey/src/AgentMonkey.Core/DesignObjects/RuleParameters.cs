#nullable enable

using System;
using System.Collections.Generic;
using System.Text;

namespace AgentMonkey.Core.DesignObjects;

/// <summary>
/// Pure host-free parser, serializer, and safe patch merger for Altium's native
/// pipe-delimited rule parameter strings (<c>|KEY=VALUE|KEY2=VALUE2|</c>).
/// </summary>
public static class RuleParameters
{
    /// <summary>
    /// Internal identity/bookkeeping keys that must never be clobbered via raw_parameters patches.
    /// </summary>
    private static readonly HashSet<string> ProtectedKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
    {
        "UNIQUEID",
        "SELECTION",
        "RECORD",
        "INDEXFORSAVE",
        "RULEKIND",
    };

    /// <summary>Parses an Altium pipe-delimited parameter string into an ordered case-insensitive dictionary.</summary>
    public static Dictionary<string, string> Parse(string? raw)
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (string.IsNullOrEmpty(raw))
        {
            return result;
        }

        int i = 0;
        int len = raw.Length;
        while (i < len)
        {
            while (i < len && raw[i] == '|')
            {
                i++;
            }

            if (i >= len)
            {
                break;
            }

            int nextPipe = raw.IndexOf('|', i);
            int end = nextPipe < 0 ? len : nextPipe;
            int eq = raw.IndexOf('=', i, end - i);
            if (eq > i)
            {
                string key = raw.Substring(i, eq - i).Trim();
                string value = raw.Substring(eq + 1, end - eq - 1);
                if (key.Length > 0)
                {
                    result[key] = value;
                }
            }

            i = end + 1;
        }

        return result;
    }

    /// <summary>Serializes ordered key-value pairs into Altium's <c>|KEY=VALUE|...|</c> parameter format.</summary>
    public static string Format(IEnumerable<KeyValuePair<string, string>> entries)
    {
        var sb = new StringBuilder();
        foreach (KeyValuePair<string, string> kv in entries)
        {
            if (string.IsNullOrWhiteSpace(kv.Key))
            {
                continue;
            }

            sb.Append('|').Append(kv.Key).Append('=').Append(kv.Value);
        }

        if (sb.Length > 0)
        {
            sb.Append('|');
        }

        return sb.ToString();
    }

    /// <summary>Validates a raw_parameters patch dictionary before applying it to a live rule.</summary>
    public static List<string> ValidatePatch(IReadOnlyDictionary<string, string> patch)
    {
        var problems = new List<string>();
        foreach (KeyValuePair<string, string> kv in patch)
        {
            string key = kv.Key?.Trim() ?? string.Empty;
            if (key.Length == 0)
            {
                problems.Add("raw_parameters keys cannot be empty.");
                continue;
            }

            if (ProtectedKeys.Contains(key))
            {
                problems.Add("raw_parameters cannot override protected Altium key '" + key + "'.");
            }

            if (ContainsDelimiter(key) || key.IndexOf('=') >= 0)
            {
                problems.Add("raw_parameters key '" + key + "' contains an invalid character ('|', '=', CR, LF, or NUL).");
            }

            string val = kv.Value ?? string.Empty;
            if (ContainsDelimiter(val))
            {
                problems.Add("raw_parameters value for '" + key + "' contains an invalid character ('|', CR, LF, or NUL).");
            }
        }

        return problems;
    }

    /// <summary>
    /// Merges <paramref name="patch"/> into <paramref name="existingRaw"/>, preserving original key casing
    /// and order for existing entries and appending new keys cleanly.
    /// </summary>
    public static string Merge(string? existingRaw, IReadOnlyDictionary<string, string> patch, out List<string> problems)
    {
        problems = ValidatePatch(patch);
        if (problems.Count > 0)
        {
            return existingRaw ?? string.Empty;
        }

        var ordered = new List<KeyValuePair<string, string>>();
        var indexByKey = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        foreach (KeyValuePair<string, string> kv in Parse(existingRaw))
        {
            indexByKey[kv.Key] = ordered.Count;
            ordered.Add(kv);
        }

        foreach (KeyValuePair<string, string> kv in patch)
        {
            string key = kv.Key.Trim();
            string val = kv.Value ?? string.Empty;
            if (indexByKey.TryGetValue(key, out int idx))
            {
                ordered[idx] = new KeyValuePair<string, string>(ordered[idx].Key, val);
            }
            else
            {
                indexByKey[key] = ordered.Count;
                ordered.Add(new KeyValuePair<string, string>(key, val));
            }
        }

        return Format(ordered);
    }

    /// <summary>
    /// Formats a rule parameter map as a single line for an Agent Monkey UTF-8 rules bundle,
    /// escaping backslashes, CR, and LF inside values so multi-line comments or scope expressions
    /// never split a rule across lines.
    /// </summary>
    public static string FormatBundleLine(IEnumerable<KeyValuePair<string, string>> entries)
    {
        var escaped = new List<KeyValuePair<string, string>>();
        foreach (KeyValuePair<string, string> kv in entries)
        {
            if (string.IsNullOrWhiteSpace(kv.Key))
            {
                continue;
            }

            escaped.Add(new KeyValuePair<string, string>(kv.Key, EscapeBundleValue(kv.Value ?? string.Empty)));
        }

        return Format(escaped);
    }

    /// <summary>
    /// Parses a single line from an Agent Monkey UTF-8 rules bundle, reversing <see cref="FormatBundleLine"/>
    /// escapes (<c>\r</c>, <c>\n</c>, <c>\\</c>) while leaving literal Windows paths or legacy unescaped
    /// values intact when not using escape sequences.
    /// </summary>
    public static Dictionary<string, string> ParseBundleLine(string? line)
    {
        Dictionary<string, string> parsed = Parse(line);
        var keys = new List<string>(parsed.Keys);
        foreach (string key in keys)
        {
            parsed[key] = UnescapeBundleValue(parsed[key]);
        }

        return parsed;
    }

    private static string EscapeBundleValue(string value)
    {
        if (value.IndexOf('\\') < 0 && value.IndexOf('\r') < 0 && value.IndexOf('\n') < 0)
        {
            return value;
        }

        var sb = new StringBuilder(value.Length + 8);
        for (int i = 0; i < value.Length; i++)
        {
            char c = value[i];
            switch (c)
            {
                case '\\': sb.Append("\\\\"); break;
                case '\r': sb.Append("\\r"); break;
                case '\n': sb.Append("\\n"); break;
                default: sb.Append(c); break;
            }
        }

        return sb.ToString();
    }

    private static string UnescapeBundleValue(string value)
    {
        if (value.IndexOf('\\') < 0)
        {
            return value;
        }

        var sb = new StringBuilder(value.Length);
        for (int i = 0; i < value.Length; i++)
        {
            char c = value[i];
            if (c == '\\' && i + 1 < value.Length)
            {
                char next = value[i + 1];
                if (next == '\\')
                {
                    sb.Append('\\');
                    i++;
                    continue;
                }

                if (next == 'r')
                {
                    sb.Append('\r');
                    i++;
                    continue;
                }

                if (next == 'n')
                {
                    sb.Append('\n');
                    i++;
                    continue;
                }
            }

            sb.Append(c);
        }

        return sb.ToString();
    }

    private static bool ContainsDelimiter(string text)
    {
        for (int i = 0; i < text.Length; i++)
        {
            char c = text[i];
            if (c == '|' || c == '\r' || c == '\n' || c == '\0')
            {
                return true;
            }
        }

        return false;
    }
}
