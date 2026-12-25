#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;

namespace AgentMonkey.Core.DesignObjects;

/// <summary>Computed length skew and average metrics for a PCB differential pair.</summary>
public readonly record struct DiffPairLengthMetrics(
    double LengthDelta,
    double AbsLengthDelta,
    double PairAverageLength);

/// <summary>Target command descriptor for a route_assist action.</summary>
public readonly record struct RouteAssistCommandInfo(
    string CommandName,
    string Parameters,
    string DisplayLabel);

/// <summary>Host-free helpers shared by get_routing_context and route_assist.</summary>
public static class RoutingHelpers
{
    public const string ActionUnroute = "unroute";
    public const string ActionGloss = "gloss";
    public const string ActionRetrace = "retrace";

    private static readonly HashSet<string> ValidActions = new HashSet<string>(StringComparer.Ordinal)
    {
        ActionUnroute,
        ActionGloss,
        ActionRetrace,
    };

    private static readonly HashSet<string> RoutingRuleKinds = new HashSet<string>(StringComparer.Ordinal)
    {
        "CLEARANCE",
        "WIDTH",
        "ROUTING_VIA_STYLE",
        "DIFFERENTIAL_PAIRS_ROUTING",
        "MATCHED_LENGTHS",
        "MAX_MIN_LENGTH",
    };

    /// <summary>
    /// Computes signed skew (<c>positiveLength - negativeLength</c>), absolute skew,
    /// and pair average length using decimal arithmetic so binary floating-point subtraction
    /// dust and <c>-0.0</c> never appear in JSON results.
    /// </summary>
    public static DiffPairLengthMetrics ComputeDiffPairMetrics(double positiveLength, double negativeLength)
    {
        if (!double.IsFinite(positiveLength))
        {
            positiveLength = 0.0;
        }

        if (!double.IsFinite(negativeLength))
        {
            negativeLength = 0.0;
        }

        decimal pos = (decimal)positiveLength;
        decimal neg = (decimal)negativeLength;
        decimal delta = pos - neg;
        decimal absDelta = Math.Abs(delta);
        decimal avg = (pos + neg) / 2m;

        double deltaDouble = NormalizeZero((double)delta);
        double absDouble = NormalizeZero((double)absDelta);
        double avgDouble = NormalizeZero((double)avg);
        return new DiffPairLengthMetrics(deltaDouble, absDouble, avgDouble);
    }

    /// <summary>
    /// Validates action and target-scope rules for <c>route_assist</c>.
    /// Returns an empty list when valid, or plain-English error messages otherwise.
    /// </summary>
    public static List<string> ValidateRouteAssistScope(
        string? action,
        bool useCurrentSelection,
        IReadOnlyCollection<string>? nets,
        IReadOnlyCollection<string>? diffPairs,
        IReadOnlyCollection<string>? components,
        IReadOnlyCollection<string>? objectIds)
    {
        var problems = new List<string>();
        string normalizedAction = (action ?? string.Empty).Trim();
        if (!ValidActions.Contains(normalizedAction))
        {
            problems.Add("action must be one of: unroute, gloss, retrace.");
        }

        bool hasExplicitTargets =
            HasNonBlankEntries(nets) ||
            HasNonBlankEntries(diffPairs) ||
            HasNonBlankEntries(components) ||
            HasNonBlankEntries(objectIds);

        if (useCurrentSelection && hasExplicitTargets)
        {
            problems.Add("use_current_selection cannot be combined with nets, diff_pairs, components, or object_ids.");
        }
        else if (!useCurrentSelection && !hasExplicitTargets)
        {
            problems.Add("Specify at least one target scope: nets, diff_pairs, components, object_ids, or use_current_selection: true.");
        }

        return problems;
    }

    /// <summary>Returns the Altium command descriptor invoked for a validated route_assist action.</summary>
    public static RouteAssistCommandInfo CommandDescriptor(string action) => action switch
    {
        ActionUnroute => new RouteAssistCommandInfo("sdk:unroute", string.Empty, "sdk:unroute"),
        ActionGloss => new RouteAssistCommandInfo("PCB:Gloss", "Track=True", "PCB:Gloss (Track=True)"),
        ActionRetrace => new RouteAssistCommandInfo("PCB:Retrace", "Track=True", "PCB:Retrace (Track=True)"),
        _ => throw new ArgumentException("Unsupported route_assist action: " + action, nameof(action)),
    };

    /// <summary>Returns true if a routing rule kind belongs in get_routing_context.rules.</summary>
    public static bool IsRoutingContextRuleKind(string? ruleKind) =>
        !string.IsNullOrWhiteSpace(ruleKind) && RoutingRuleKinds.Contains(ruleKind.Trim());

    /// <summary>Builds a concise summary note describing the before/after effect of route_assist.</summary>
    public static string SummarizeRouteAssistDelta(
        string action,
        bool dryRun,
        int matchedCount,
        int beforeTracks,
        int afterTracks,
        int beforeArcs,
        int afterArcs,
        int beforeVias,
        int afterVias,
        int beforeUnrouted,
        int afterUnrouted,
        double beforeLength,
        double afterLength,
        string unitName)
    {
        if (dryRun)
        {
            return string.Format(
                CultureInfo.InvariantCulture,
                "Dry run: would run {0} on {1} unlocked primitive(s) (currently {2} tracks, {3} arcs, {4} vias, {5} unrouted, {6:0.####} {7}).",
                action,
                matchedCount,
                beforeTracks,
                beforeArcs,
                beforeVias,
                beforeUnrouted,
                beforeLength,
                unitName);
        }

        int dTracks = afterTracks - beforeTracks;
        int dArcs = afterArcs - beforeArcs;
        int dVias = afterVias - beforeVias;
        int dUnrouted = afterUnrouted - beforeUnrouted;
        double dLen = NormalizeZero((double)((decimal)afterLength - (decimal)beforeLength));

        return string.Format(
            CultureInfo.InvariantCulture,
            "Ran {0} on {1} unlocked primitive(s): tracks {2}->{3} ({4:+#;-#;0}), arcs {5}->{6} ({7:+#;-#;0}), vias {8}->{9} ({10:+#;-#;0}), unrouted {11}->{12} ({13:+#;-#;0}), length {14:0.####}->{15:0.####} {16} ({17:+0.####;-0.####;0}).",
            action,
            matchedCount,
            beforeTracks,
            afterTracks,
            dTracks,
            beforeArcs,
            afterArcs,
            dArcs,
            beforeVias,
            afterVias,
            dVias,
            beforeUnrouted,
            afterUnrouted,
            dUnrouted,
            beforeLength,
            afterLength,
            unitName,
            dLen);
    }

    private static bool HasNonBlankEntries(IReadOnlyCollection<string>? items) =>
        items != null && items.Any(item => !string.IsNullOrWhiteSpace(item));

    private static double NormalizeZero(double value) => value == 0.0 ? 0.0 : value;
}
