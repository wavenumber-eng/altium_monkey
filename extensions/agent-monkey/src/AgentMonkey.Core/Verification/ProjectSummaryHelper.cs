using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.RegularExpressions;

namespace AgentMonkey.Core.Verification;

/// <summary>
/// Pure helpers for <c>get_project_summary</c> (designator prefix bucketing,
/// power/ground rail heuristics) and multi-instance <c>get_session</c> IDs.
/// </summary>
public static class ProjectSummaryHelper
{
    private static readonly Regex GroundRegex = new(
        @"^((A|D|P|S|C|E|SIG|PWR|ISO|HV|LV|RF|CHASSIS)_?)?(GND|VSS|AGND|DGND|PGND|SGND|GNDA|GNDD|GNDP|EARTH|CHASSIS|COM|0V)(_?\w+)?$",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.Compiled);

    private static readonly Regex PowerRegex = new(
        @"^(\+|-)?(\d+(\.\d+)?V\d*|\d+V\d+|[+-]?\d+(\.\d+)?V(_\w+)?|(VCC|VDD|AVDD|DVDD|PVDD|VDDA|VDDD|VDDIO|VCCIO|VDDQ|VCCA|VCCB|VIN|VOUT|VBAT|VBUS|VSW|VREG|VCORE|VDDCORE|VREF|VPP|VPWR|VSYS|PWR|RAIL|P\d+V\d+|N\d+V\d+)(\d+|_\w+)?)$",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.Compiled);

    public static string DesignatorPrefix(string? designator)
    {
        if (string.IsNullOrWhiteSpace(designator))
        {
            return "?";
        }

        string trimmed = designator!.Trim();
        int i = 0;
        while (i < trimmed.Length && char.IsLetter(trimmed[i]))
        {
            i++;
        }

        return i > 0 ? trimmed.Substring(0, i).ToUpperInvariant() : "?";
    }

    public static Dictionary<string, int> BucketDesignatorPrefixes(IEnumerable<string> designators)
    {
        var counts = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        foreach (string d in designators)
        {
            string prefix = DesignatorPrefix(d);
            counts[prefix] = counts.TryGetValue(prefix, out int c) ? c + 1 : 1;
        }

        return counts.OrderByDescending(kv => kv.Value)
            .ThenBy(kv => kv.Key, StringComparer.OrdinalIgnoreCase)
            .ToDictionary(kv => kv.Key, kv => kv.Value, StringComparer.OrdinalIgnoreCase);
    }

    public static bool IsGroundRail(string? netName)
    {
        string leaf = LeafNetName(netName);
        return leaf.Length > 0 && GroundRegex.IsMatch(leaf);
    }

    public static bool IsPowerRail(string? netName)
    {
        string leaf = LeafNetName(netName);
        if (leaf.Length == 0 || GroundRegex.IsMatch(leaf))
        {
            return false;
        }

        return PowerRegex.IsMatch(leaf);
    }

    public static string LeafNetName(string? netName)
    {
        if (string.IsNullOrWhiteSpace(netName))
        {
            return string.Empty;
        }

        string trimmed = netName!.Trim();
        int slash = trimmed.LastIndexOfAny(new[] { '/', '\\' });
        return slash >= 0 ? trimmed.Substring(slash + 1).Trim() : trimmed;
    }

    public static string FormatInstanceId(string hostVersion, uint processId, int port)
    {
        string ver = string.IsNullOrWhiteSpace(hostVersion) ? "unknown" : hostVersion.Trim().Replace(' ', '_');
        return string.Create(CultureInfo.InvariantCulture, $"ad-{ver}-pid{processId}-p{port}");
    }
}
