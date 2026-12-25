#nullable enable

using System;
using System.Collections.Generic;

namespace AgentMonkey.Core.DesignObjects;

/// <summary>
/// Pure, host-free PCB geometry and stackup helpers shared between live board editing and unit tests.
/// </summary>
public static class PcbHelpers
{
    /// <summary>
    /// Twice the signed area of a closed polygon in Altium internal coordinates (shoelace formula).
    /// Zero indicates a degenerate or collinear polygon.
    /// </summary>
    public static long TwiceSignedArea(IReadOnlyList<(long X, long Y)> points)
    {
        if (points.Count < 3)
        {
            return 0;
        }

        // Shift by points[0] so large board-absolute coordinates never overflow long.
        long ox = points[0].X;
        long oy = points[0].Y;
        long sum = 0;
        for (int i = 0; i < points.Count; i++)
        {
            long ax = points[i].X - ox;
            long ay = points[i].Y - oy;
            var next = points[(i + 1) % points.Count];
            long bx = next.X - ox;
            long by = next.Y - oy;
            sum += (ax * by) - (bx * ay);
        }

        return sum;
    }

    /// <summary>
    /// Validates that a polygon or board outline has at least three points and non-zero enclosed area.
    /// </summary>
    public static bool HasNonZeroArea(IReadOnlyList<(long X, long Y)> points) =>
        points.Count >= 3 && TwiceSignedArea(points) != 0;

    /// <summary>
    /// Validates physical stackup layer edits (copper thickness, dielectric height, dielectric constant).
    /// Returns a list of human-readable problems (empty when valid).
    /// </summary>
    public static List<string> ValidateStackupValues(
        double? copperThickness,
        double? dielectricHeight,
        double? dielectricConstant)
    {
        var problems = new List<string>();
        if (copperThickness is double ct && (!double.IsFinite(ct) || ct <= 0))
        {
            problems.Add("copper_thickness must be a positive finite length.");
        }

        if (dielectricHeight is double dh && (!double.IsFinite(dh) || dh <= 0))
        {
            problems.Add("dielectric_height must be a positive finite length.");
        }

        if (dielectricConstant is double dk && (!double.IsFinite(dk) || dk <= 0 || dk > 100))
        {
            problems.Add("dielectric_constant must be a finite number in (0, 100].");
        }

        return problems;
    }

    /// <summary>
    /// Validates via geometry (diameter &gt; hole &gt; 0).
    /// </summary>
    public static List<string> ValidateViaGeometry(int diameterCoord, int holeCoord)
    {
        var problems = new List<string>();
        if (diameterCoord <= 0)
        {
            problems.Add("diameter must be positive.");
        }

        if (holeCoord <= 0)
        {
            problems.Add("hole must be positive.");
        }

        if (diameterCoord > 0 && holeCoord > 0 && holeCoord >= diameterCoord)
        {
            problems.Add("via diameter must be strictly larger than hole size.");
        }

        return problems;
    }

    /// <summary>
    /// Normalizes a rotation delta in degrees into (-180, 180] for minimal Altium component rotation.
    /// </summary>
    public static double NormalizeDeltaDegrees(double targetDegrees, double currentDegrees)
    {
        double delta = (targetDegrees - currentDegrees) % 360.0;
        if (delta > 180.0)
        {
            delta -= 360.0;
        }
        else if (delta <= -180.0)
        {
            delta += 360.0;
        }

        return delta;
    }

    /// <summary>
    /// Validates a mechanical_pair edit target on a mechanical layer.
    /// Empty string unpairs; non-empty must resolve to a different MECHANICAL1..1024 token.
    /// </summary>
    public static (string? NormalizedTarget, string? Problem) ValidateMechanicalPairTarget(
        string selfToken,
        string? rawTarget,
        Func<string, string?> resolveLayer)
    {
        string trimmed = (rawTarget ?? string.Empty).Trim();
        if (trimmed.Length == 0)
        {
            return (string.Empty, null);
        }

        string? resolved = resolveLayer(trimmed);
        if (string.IsNullOrEmpty(resolved) || !resolved.StartsWith("MECHANICAL", StringComparison.OrdinalIgnoreCase))
        {
            return (null, "mechanical_pair must be empty or a mechanical layer token (MECHANICAL1..MECHANICAL1024), not \"" + trimmed + "\".");
        }

        if (string.Equals(resolved, selfToken, StringComparison.OrdinalIgnoreCase))
        {
            return (null, "mechanical_pair cannot pair " + selfToken + " with itself.");
        }

        return (resolved, null);
    }

    /// <summary>
    /// Validates a key-level parameter patch and its optimistic-concurrency expect map.
    /// Keys absent from <paramref name="current"/> have an expected current value of empty string.
    /// </summary>
    public static List<string> ValidateParameterPatch(
        IReadOnlyDictionary<string, string> current,
        IReadOnlyDictionary<string, string> setPatch,
        IReadOnlyDictionary<string, string> expectPatch,
        string where)
    {
        var problems = new List<string>();
        if (setPatch.Count == 0)
        {
            problems.Add(where + ": parameters patch must contain at least one key.");
            return problems;
        }

        var setKeys = new HashSet<string>(setPatch.Keys, StringComparer.OrdinalIgnoreCase);
        var expKeys = new HashSet<string>(expectPatch.Keys, StringComparer.OrdinalIgnoreCase);
        if (!setKeys.SetEquals(expKeys))
        {
            problems.Add(where + ": expect.parameters must give the current value for exactly the keys in set.parameters (use \"\" when absent).");
            return problems;
        }

        foreach (KeyValuePair<string, string> kv in setPatch)
        {
            if (string.IsNullOrWhiteSpace(kv.Key))
            {
                problems.Add(where + ": parameter name must be non-empty.");
                continue;
            }

            if (HasControlChar(kv.Key) || HasControlChar(kv.Value))
            {
                problems.Add(where + ": parameter \"" + kv.Key + "\" name and value must not contain control characters.");
                continue;
            }

            string curVal = TryGetCaseInsensitive(current, kv.Key) ?? string.Empty;
            string expVal = TryGetCaseInsensitive(expectPatch, kv.Key) ?? string.Empty;
            if (!string.Equals(curVal, expVal, StringComparison.Ordinal))
            {
                problems.Add(where + ": parameter \"" + kv.Key + "\" is \"" + curVal + "\", not the expected \"" + expVal + "\".");
            }
        }

        return problems;
    }

    /// <summary>
    /// Validates a parameter removal list and its optimistic-concurrency expect list.
    /// </summary>
    public static List<string> ValidateRemoveParameters(
        IReadOnlyDictionary<string, string> current,
        IReadOnlyList<string> removeNames,
        IReadOnlyList<string> expectNames,
        string where)
    {
        var problems = new List<string>();
        if (removeNames.Count == 0)
        {
            problems.Add(where + ": remove_parameters must contain at least one parameter name.");
            return problems;
        }

        var remSet = new HashSet<string>(removeNames, StringComparer.OrdinalIgnoreCase);
        var expSet = new HashSet<string>(expectNames, StringComparer.OrdinalIgnoreCase);
        if (!remSet.SetEquals(expSet))
        {
            problems.Add(where + ": expect.remove_parameters must list the exact same parameter names as set.remove_parameters.");
            return problems;
        }

        foreach (string name in removeNames)
        {
            if (string.IsNullOrWhiteSpace(name))
            {
                problems.Add(where + ": remove_parameters entries must be non-empty.");
                continue;
            }

            if (TryGetCaseInsensitive(current, name) == null)
            {
                problems.Add(where + ": parameter \"" + name + "\" does not exist on this object.");
            }
        }

        return problems;
    }

    /// <summary>
    /// Applies a parameter patch and/or removals onto a case-insensitive copy of <paramref name="current"/>.
    /// </summary>
    public static Dictionary<string, string> MergeParameterPatch(
        IReadOnlyDictionary<string, string> current,
        IReadOnlyDictionary<string, string>? setPatch,
        IReadOnlyList<string>? removeNames)
    {
        var merged = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (KeyValuePair<string, string> kv in current)
        {
            merged[kv.Key] = kv.Value;
        }

        if (removeNames != null)
        {
            foreach (string name in removeNames)
            {
                merged.Remove(name);
            }
        }

        if (setPatch != null)
        {
            foreach (KeyValuePair<string, string> kv in setPatch)
            {
                merged[kv.Key] = kv.Value;
            }
        }

        return merged;
    }

    private static string? TryGetCaseInsensitive(IReadOnlyDictionary<string, string> map, string key)
    {
        if (map.TryGetValue(key, out string? exact))
        {
            return exact;
        }

        foreach (KeyValuePair<string, string> kv in map)
        {
            if (string.Equals(kv.Key, key, StringComparison.OrdinalIgnoreCase))
            {
                return kv.Value;
            }
        }

        return null;
    }

    private static bool HasControlChar(string s)
    {
        foreach (char c in s)
        {
            if (char.IsControl(c)) return true;
        }

        return false;
    }
}
