#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using Basic;
using RT_ClientServerInterface;
using RT_PCB;

namespace AgentMonkey.Altium;

/// <summary>
/// Live PCB routing context (<c>get_routing_context</c>) and non-modal,
/// target-scoped routing assist (<c>route_assist</c>: unroute, gloss, retrace).
/// </summary>
internal static class RoutingOperations
{
    private const int DefaultNetLimit = 200;
    private const int MaxNetLimit = 2000;

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["get_routing_context"] = (input, json) => GetRoutingContext(client, input, json);
        operations["route_assist"] = (input, json) => RouteAssist(client, input, json);
    }

    // -----------------------------------------------------------------------
    // get_routing_context
    // -----------------------------------------------------------------------

    private static void GetRoutingContext(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units"));
        HashSet<string>? netFilter = ReadStringSet(input, "nets");
        HashSet<string>? diffPairFilter = ReadStringSet(input, "diff_pairs");
        bool diffPairsOnly = ObjectEdits.Flag(input, "diff_pairs_only") ?? false;
        bool unroutedOnly = ObjectEdits.Flag(input, "unrouted_only") ?? false;
        bool includeRules = ObjectEdits.Flag(input, "include_rules") ?? true;
        bool refresh = ObjectEdits.Flag(input, "refresh") ?? true;
        int limit = input.TryGetProperty("limit", out JsonElement limEl) && limEl.ValueKind == JsonValueKind.Number
            ? Math.Clamp(limEl.GetInt32(), 1, MaxNetLimit)
            : DefaultNetLimit;

        bool hasPathQuery = input.TryGetProperty("connectivity_path", out JsonElement pathQueryEl) &&
            pathQueryEl.ValueKind == JsonValueKind.Object;
        string pathFromId = hasPathQuery ? (ObjectEdits.Text(pathQueryEl, "from_id") ?? string.Empty).Trim() : string.Empty;
        string pathToId = hasPathQuery ? (ObjectEdits.Text(pathQueryEl, "to_id") ?? string.Empty).Trim() : string.Empty;

        LiveBoard live = LiveBoard.Require(client, path);
        var warnings = new List<string>();
        if (refresh)
        {
            try
            {
                live.Board.ConnectivelyValidateNets();
            }
            catch (Exception ex)
            {
                warnings.Add("ConnectivelyValidateNets warning: " + ex.Message);
            }
        }

        Dictionary<string, IPCB_Net> netsByName = ReadAllNets(live);
        List<IPCB_DifferentialPair> allDiffPairs = ReadAllDiffPairs(live);
        Dictionary<string, SortedSet<string>> netClassesByNet = ReadNetClasses(live);
        Dictionary<string, int> unroutedByNet = CountUnroutedByNet(live);
        List<IPCB_Rule> enabledRules = ReadEnabledRules(live);
        List<IPCB_DifferentialPairsRoutingRule> enabledDiffRules = enabledRules
            .OfType<IPCB_DifferentialPairsRoutingRule>()
            .OrderBy(r => r.Priority())
            .ThenBy(r => r.GetState_Name() ?? string.Empty, StringComparer.OrdinalIgnoreCase)
            .ToList();

        // Single board walk for per-net track/via/pad counts and optional connectivity-path lookup.
        var trackCounts = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        var viaCounts = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        var padCounts = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        IPCB_Primitive? pathFromPrim = null;
        IPCB_Primitive? pathToPrim = null;

        live.Walk(componentObjects: true, (primitive, owner) =>
        {
            if (hasPathQuery && (pathFromPrim == null || pathToPrim == null))
            {
                string id = BoardObjects.IdOf(primitive);
                if (pathFromPrim == null && string.Equals(id, pathFromId, StringComparison.OrdinalIgnoreCase))
                {
                    pathFromPrim = primitive;
                }

                if (pathToPrim == null && string.Equals(id, pathToId, StringComparison.OrdinalIgnoreCase))
                {
                    pathToPrim = primitive;
                }
            }

            string netName = primitive.GetState_Net()?.GetState_Name() ?? string.Empty;
            if (netName.Length == 0)
            {
                return;
            }

            if (primitive is IPCB_Pad)
            {
                Increment(padCounts, netName);
            }
            else if (owner == null)
            {
                if (IsCopperRoutingTrackOrArc(live, primitive))
                {
                    Increment(trackCounts, netName);
                }
                else if (IsCopperRoutingVia(primitive))
                {
                    Increment(viaCounts, netName);
                }
            }
        });

        // Map every net belonging to a differential pair (case-insensitive).
        var netToDiffPair = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (IPCB_DifferentialPair dp in allDiffPairs)
        {
            string dpName = dp.GetState_Name() ?? string.Empty;
            if (dpName.Length == 0)
            {
                continue;
            }

            string posName = dp.GetState_PositiveNet()?.GetState_Name() ?? string.Empty;
            string negName = dp.GetState_NegativeNet()?.GetState_Name() ?? string.Empty;
            if (posName.Length > 0)
            {
                netToDiffPair[posName] = dpName;
            }

            if (negName.Length > 0)
            {
                netToDiffPair[negName] = dpName;
            }
        }

        // Filter differential pairs if diff_pairs was supplied; also collect their P/N nets.
        var matchedDiffPairNets = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var matchedDiffPairNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        List<IPCB_DifferentialPair> selectedDiffPairs = allDiffPairs
            .Where(dp =>
            {
                string dpName = dp.GetState_Name() ?? string.Empty;
                if (diffPairFilter != null)
                {
                    return diffPairFilter.Contains(dpName);
                }

                if (netFilter != null)
                {
                    string posName = dp.GetState_PositiveNet()?.GetState_Name() ?? string.Empty;
                    string negName = dp.GetState_NegativeNet()?.GetState_Name() ?? string.Empty;
                    return netFilter.Contains(posName) || netFilter.Contains(negName);
                }

                return true;
            })
            .OrderBy(dp => dp.GetState_Name() ?? string.Empty, StringComparer.OrdinalIgnoreCase)
            .ToList();

        foreach (IPCB_DifferentialPair dp in selectedDiffPairs)
        {
            string dpName = dp.GetState_Name() ?? string.Empty;
            if (dpName.Length > 0)
            {
                matchedDiffPairNames.Add(dpName);
            }

            string posName = dp.GetState_PositiveNet()?.GetState_Name() ?? string.Empty;
            string negName = dp.GetState_NegativeNet()?.GetState_Name() ?? string.Empty;
            if (posName.Length > 0)
            {
                matchedDiffPairNets.Add(posName);
            }

            if (negName.Length > 0)
            {
                matchedDiffPairNets.Add(negName);
            }
        }

        if (diffPairFilter != null)
        {
            List<string> missingPairs = diffPairFilter.Where(n => !matchedDiffPairNames.Contains(n)).OrderBy(n => n, StringComparer.OrdinalIgnoreCase).ToList();
            if (missingPairs.Count > 0)
            {
                warnings.Add("Differential pair(s) not found on board: " + string.Join(", ", missingPairs) + ".");
            }
        }

        // Build effective net filter.
        HashSet<string>? effectiveNetFilter = null;
        if (netFilter != null && diffPairFilter != null)
        {
            effectiveNetFilter = new HashSet<string>(netFilter, StringComparer.OrdinalIgnoreCase);
            effectiveNetFilter.UnionWith(matchedDiffPairNets);
        }
        else if (diffPairFilter != null)
        {
            effectiveNetFilter = matchedDiffPairNets;
        }
        else if (netFilter != null)
        {
            effectiveNetFilter = netFilter;
        }

        if (netFilter != null)
        {
            List<string> missingNets = netFilter.Where(n => !netsByName.ContainsKey(n)).OrderBy(n => n, StringComparer.OrdinalIgnoreCase).ToList();
            if (missingNets.Count > 0)
            {
                warnings.Add("Net(s) not found on board: " + string.Join(", ", missingNets) + ".");
            }
        }

        // Filter nets.
        List<IPCB_Net> matchedNets = netsByName.Values
            .Where(net =>
            {
                string name = net.GetState_Name() ?? string.Empty;
                if (name.Length == 0)
                {
                    return false;
                }

                if (effectiveNetFilter != null && !effectiveNetFilter.Contains(name))
                {
                    return false;
                }

                bool inPair = netToDiffPair.ContainsKey(name) || net.GetState_InDifferentialPair();
                if (diffPairsOnly && !inPair)
                {
                    return false;
                }

                int unrouted = unroutedByNet.TryGetValue(name, out int uc) ? uc : 0;
                if (unroutedOnly && unrouted <= 0)
                {
                    return false;
                }

                return true;
            })
            .OrderBy(net => net.GetState_Name() ?? string.Empty, StringComparer.OrdinalIgnoreCase)
            .ToList();

        int totalUnrouted = matchedNets.Sum(n => unroutedByNet.TryGetValue(n.GetState_Name() ?? string.Empty, out int uc) ? uc : 0);
        bool truncated = matchedNets.Count > limit;
        List<IPCB_Net> shownNets = truncated ? matchedNets.Take(limit).ToList() : matchedNets;
        TV7_Layer topLayer = live.LayerFromToken("TOP");

        // Write JSON response.
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.routing_context");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", live.Path);
        json.WriteString("units", Lengths.Name(unit));
        json.WriteNumber("total_nets", matchedNets.Count);
        json.WriteNumber("returned_nets", shownNets.Count);
        json.WriteNumber("total_diff_pairs", selectedDiffPairs.Count);
        json.WriteNumber("total_unrouted_connections", totalUnrouted);
        json.WriteBoolean("truncated", truncated);

        json.WriteStartArray("diff_pairs");
        foreach (IPCB_DifferentialPair dp in selectedDiffPairs)
        {
            WriteDiffPair(json, dp, enabledDiffRules, topLayer, unit);
        }

        json.WriteEndArray();

        json.WriteStartArray("nets");
        foreach (IPCB_Net net in shownNets)
        {
            WriteNetInfo(json, net, netToDiffPair, netClassesByNet, unroutedByNet, trackCounts, viaCounts, padCounts, unit);
        }

        json.WriteEndArray();

        if (includeRules)
        {
            WriteRoutingRulesContext(json, enabledRules, topLayer, unit);
        }

        if (hasPathQuery)
        {
            WriteConnectivityPath(json, live, pathFromId, pathToId, pathFromPrim, pathToPrim, unit);
        }

        json.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            json.WriteStringValue(w);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static void WriteDiffPair(
        Utf8JsonWriter json,
        IPCB_DifferentialPair dp,
        List<IPCB_DifferentialPairsRoutingRule> enabledDiffRules,
        TV7_Layer topLayer,
        LengthUnit unit)
    {
        IPCB_Net? posNet = dp.GetState_PositiveNet();
        IPCB_Net? negNet = dp.GetState_NegativeNet();
        string posName = posNet?.GetState_Name() ?? string.Empty;
        string negName = negNet?.GetState_Name() ?? string.Empty;
        bool posFound = posNet != null && posName.Length > 0;
        bool negFound = negNet != null && negName.Length > 0;

        double posLen = posNet != null ? Lengths.FromCoord(AltiumSdkCompat.GetNetRoutedLength64(posNet), unit) : 0.0;
        double negLen = negNet != null ? Lengths.FromCoord(AltiumSdkCompat.GetNetRoutedLength64(negNet), unit) : 0.0;
        DiffPairLengthMetrics metrics = RoutingHelpers.ComputeDiffPairMetrics(posLen, negLen);

        IPCB_DifferentialPairsRoutingRule? matchingRule = FindMatchingDiffPairRule(dp, posNet, negNet, enabledDiffRules);

        json.WriteStartObject();
        json.WriteString("id", BoardObjects.IdOf(dp));
        json.WriteString("name", dp.GetState_Name() ?? string.Empty);
        json.WriteString("positive_net", posName);
        json.WriteString("negative_net", negName);
        json.WriteBoolean("positive_net_found", posFound);
        json.WriteBoolean("negative_net_found", negFound);
        json.WriteNumber("positive_length", posLen);
        json.WriteNumber("negative_length", negLen);
        json.WriteNumber("length_delta", metrics.LengthDelta);
        json.WriteNumber("abs_length_delta", metrics.AbsLengthDelta);
        json.WriteNumber("pair_average_length", metrics.PairAverageLength);

        if (matchingRule != null)
        {
            string ruleName = matchingRule.GetState_Name() ?? string.Empty;
            if (ruleName.Length > 0)
            {
                json.WriteString("matching_rule_name", ruleName);
            }

            json.WriteNumber("min_gap", Lengths.FromCoord(matchingRule.GetState_MinGap(topLayer), unit));
            json.WriteNumber("preferred_gap", Lengths.FromCoord(matchingRule.GetState_PreferedGap(topLayer), unit));
            json.WriteNumber("max_gap", Lengths.FromCoord(matchingRule.GetState_MaxGap(topLayer), unit));
            json.WriteNumber("min_width", Lengths.FromCoord(matchingRule.GetState_MinWidth(topLayer), unit));
            json.WriteNumber("preferred_width", Lengths.FromCoord(matchingRule.GetState_PreferedWidth(topLayer), unit));
            json.WriteNumber("max_width", Lengths.FromCoord(matchingRule.GetState_MaxWidth(topLayer), unit));
            json.WriteNumber("max_uncoupled_length", Lengths.FromCoord(matchingRule.GetState_MaxUncoupledLength(), unit));
        }

        json.WriteEndObject();
    }

    private static IPCB_DifferentialPairsRoutingRule? FindMatchingDiffPairRule(
        IPCB_DifferentialPair dp,
        IPCB_Net? posNet,
        IPCB_Net? negNet,
        List<IPCB_DifferentialPairsRoutingRule> enabledDiffRules)
    {
        foreach (IPCB_DifferentialPairsRoutingRule rule in enabledDiffRules)
        {
            try
            {
                if (rule.Scope1Includes(dp))
                {
                    return rule;
                }

                if (posNet != null && negNet != null && rule.Scope1Includes(posNet) && rule.Scope1Includes(negNet))
                {
                    return rule;
                }
            }
            catch
            {
                // Ignore expression evaluator quirks on custom rules and keep checking lower-priority rules.
            }
        }

        // Fallback: an explicit "All" rule if Scope1Includes rejected IPCB_DifferentialPair directly.
        return enabledDiffRules.FirstOrDefault(r =>
            string.Equals((r.GetState_Scope1Expression() ?? string.Empty).Trim(), "All", StringComparison.OrdinalIgnoreCase));
    }

    private static void WriteNetInfo(
        Utf8JsonWriter json,
        IPCB_Net net,
        Dictionary<string, string> netToDiffPair,
        Dictionary<string, SortedSet<string>> netClassesByNet,
        Dictionary<string, int> unroutedByNet,
        Dictionary<string, int> trackCounts,
        Dictionary<string, int> viaCounts,
        Dictionary<string, int> padCounts,
        LengthUnit unit)
    {
        string name = net.GetState_Name() ?? string.Empty;
        string? dpName = netToDiffPair.TryGetValue(name, out string? mappedDp)
            ? mappedDp
            : AltiumSdkCompat.TryGetNetDifferentialPairName(net);
        bool inDiffPair = !string.IsNullOrEmpty(dpName) || net.GetState_InDifferentialPair();

        long routedCoord = AltiumSdkCompat.GetNetRoutedLength64(net);
        long signalCoord = 0L;
        long manhattanCoord = 0L;
        long estimatedCoord = 0L;
        if (net is IPCB_Net2 net2)
        {
            try
            {
                signalCoord = net2.GetState_SignalLength();
            }
            catch
            {
                signalCoord = 0L;
            }

            try
            {
                manhattanCoord = net2.GetState_ManhattanLength();
            }
            catch
            {
                manhattanCoord = 0L;
            }

            try
            {
                estimatedCoord = net2.GetState_EstimatedLength();
            }
            catch
            {
                estimatedCoord = 0L;
            }
        }

        int? targetCoord = AltiumSdkCompat.TryGetNetTargetLength(net);

        json.WriteStartObject();
        json.WriteString("id", BoardObjects.IdOf(net));
        json.WriteString("name", name);
        json.WriteBoolean("in_diff_pair", inDiffPair);
        if (!string.IsNullOrEmpty(dpName))
        {
            json.WriteString("diff_pair_name", dpName);
        }

        json.WriteStartArray("net_classes");
        if (netClassesByNet.TryGetValue(name, out SortedSet<string>? classes))
        {
            foreach (string cls in classes)
            {
                json.WriteStringValue(cls);
            }
        }

        json.WriteEndArray();
        json.WriteNumber("routed_length", Lengths.FromCoord(routedCoord, unit));
        json.WriteNumber("signal_length", Lengths.FromCoord(signalCoord, unit));
        json.WriteNumber("manhattan_length", Lengths.FromCoord(manhattanCoord, unit));
        json.WriteNumber("estimated_length", Lengths.FromCoord(estimatedCoord, unit));
        if (targetCoord is int tc)
        {
            json.WriteNumber("target_length", Lengths.FromCoord(tc, unit));
        }

        json.WriteNumber("unrouted_count", unroutedByNet.TryGetValue(name, out int uc) ? uc : 0);
        json.WriteNumber("track_count", trackCounts.TryGetValue(name, out int tcCount) ? tcCount : 0);
        json.WriteNumber("via_count", viaCounts.TryGetValue(name, out int vc) ? vc : 0);
        json.WriteNumber("pad_count", padCounts.TryGetValue(name, out int pc) ? pc : 0);
        json.WriteEndObject();
    }

    private static void WriteRoutingRulesContext(
        Utf8JsonWriter json,
        List<IPCB_Rule> enabledRules,
        TV7_Layer topLayer,
        LengthUnit unit)
    {
        var buckets = new Dictionary<string, List<IPCB_Rule>>(StringComparer.Ordinal)
        {
            ["CLEARANCE"] = new List<IPCB_Rule>(),
            ["WIDTH"] = new List<IPCB_Rule>(),
            ["ROUTING_VIA_STYLE"] = new List<IPCB_Rule>(),
            ["DIFFERENTIAL_PAIRS_ROUTING"] = new List<IPCB_Rule>(),
            ["MATCHED_LENGTHS"] = new List<IPCB_Rule>(),
            ["MAX_MIN_LENGTH"] = new List<IPCB_Rule>(),
        };

        foreach (IPCB_Rule rule in enabledRules
            .OrderBy(r => r.Priority())
            .ThenBy(r => r.GetState_Name() ?? string.Empty, StringComparer.OrdinalIgnoreCase))
        {
            string kind = RuleNames.CanonicalRuleKind(rule.GetState_RuleKind().ToString());
            if (RoutingHelpers.IsRoutingContextRuleKind(kind) && buckets.TryGetValue(kind, out List<IPCB_Rule>? list))
            {
                list.Add(rule);
            }
        }

        json.WritePropertyName("rules");
        json.WriteStartObject();
        WriteRuleBucket(json, "clearance", buckets["CLEARANCE"], topLayer, unit);
        WriteRuleBucket(json, "width", buckets["WIDTH"], topLayer, unit);
        WriteRuleBucket(json, "routing_via_style", buckets["ROUTING_VIA_STYLE"], topLayer, unit);
        WriteRuleBucket(json, "differential_pairs_routing", buckets["DIFFERENTIAL_PAIRS_ROUTING"], topLayer, unit);
        WriteRuleBucket(json, "matched_lengths", buckets["MATCHED_LENGTHS"], topLayer, unit);
        WriteRuleBucket(json, "max_min_length", buckets["MAX_MIN_LENGTH"], topLayer, unit);
        json.WriteEndObject();
    }

    private static void WriteRuleBucket(
        Utf8JsonWriter json,
        string propertyName,
        List<IPCB_Rule> rules,
        TV7_Layer topLayer,
        LengthUnit unit)
    {
        json.WriteStartArray(propertyName);
        foreach (IPCB_Rule rule in rules)
        {
            json.WriteStartObject();
            json.WriteString("id", BoardObjects.IdOf(rule));
            json.WriteString("name", rule.GetState_Name() ?? string.Empty);
            json.WriteString("rule_kind", RuleNames.CanonicalRuleKind(rule.GetState_RuleKind().ToString()));
            json.WriteNumber("priority", rule.Priority());
            json.WriteString("scope1", rule.GetState_Scope1Expression() ?? string.Empty);
            json.WriteString("scope2", rule.GetState_Scope2Expression() ?? string.Empty);
            json.WriteString("net_scope", RuleNames.CanonicalNetScope(rule.GetState_NetScope().ToString()));
            json.WriteString("summary", rule.GetState_ShortDescriptorString() ?? rule.GetState_DescriptorString() ?? string.Empty);

            if (rule is IPCB_ClearanceConstraint cl)
            {
                json.WriteNumber("clearance", Lengths.FromCoord(cl.GetState_Gap(), unit));
            }

            if (rule is IPCB_MaxMinWidthConstraint w)
            {
                json.WriteNumber("min_width", Lengths.FromCoord(AltiumSdkCompat.GetWidthMinLimit(w, topLayer), unit));
                json.WriteNumber("preferred_width", Lengths.FromCoord(AltiumSdkCompat.GetWidthPreferredLimit(w, topLayer), unit));
                json.WriteNumber("max_width", Lengths.FromCoord(AltiumSdkCompat.GetWidthMaxLimit(w, topLayer), unit));
            }

            if (rule is IPCB_DifferentialPairsRoutingRule dp)
            {
                json.WriteNumber("min_gap", Lengths.FromCoord(dp.GetState_MinGap(topLayer), unit));
                json.WriteNumber("preferred_gap", Lengths.FromCoord(dp.GetState_PreferedGap(topLayer), unit));
                json.WriteNumber("max_gap", Lengths.FromCoord(dp.GetState_MaxGap(topLayer), unit));
                json.WriteNumber("min_width", Lengths.FromCoord(dp.GetState_MinWidth(topLayer), unit));
                json.WriteNumber("preferred_width", Lengths.FromCoord(dp.GetState_PreferedWidth(topLayer), unit));
                json.WriteNumber("max_width", Lengths.FromCoord(dp.GetState_MaxWidth(topLayer), unit));
                json.WriteNumber("max_uncoupled_length", Lengths.FromCoord(dp.GetState_MaxUncoupledLength(), unit));
            }

            if (rule is IPCB_RoutingViaStyleRule v)
            {
                json.WriteNumber("min_hole", Lengths.FromCoord(v.GetState_MinHoleWidth(), unit));
                json.WriteNumber("preferred_hole", Lengths.FromCoord(v.GetState_PreferedHoleWidth(), unit));
                json.WriteNumber("max_hole", Lengths.FromCoord(v.GetState_MaxHoleWidth(), unit));
                json.WriteNumber("min_diameter", Lengths.FromCoord(v.GetState_MinWidth(), unit));
                json.WriteNumber("preferred_diameter", Lengths.FromCoord(v.GetState_PreferedWidth(), unit));
                json.WriteNumber("max_diameter", Lengths.FromCoord(v.GetState_MaxWidth(), unit));
            }

            if (rule is IPCB_MatchedNetLengthsConstraint ml && !ml.GetState_UseDelayUnits())
            {
                json.WriteNumber("tolerance", Lengths.FromCoord(ml.GetState_Tolerance(), unit));
            }

            if (rule is IPCB_MaxMinLengthConstraint mm && !mm.GetState_UseDelayUnits())
            {
                json.WriteNumber("min_length", Lengths.FromCoord(mm.GetState_MinLimit(), unit));
                json.WriteNumber("max_length", Lengths.FromCoord(mm.GetState_MaxLimit(), unit));
            }

            json.WriteEndObject();
        }

        json.WriteEndArray();
    }

    private static void WriteConnectivityPath(
        Utf8JsonWriter json,
        LiveBoard live,
        string fromId,
        string toId,
        IPCB_Primitive? fromPrim,
        IPCB_Primitive? toPrim,
        LengthUnit unit)
    {
        json.WritePropertyName("connectivity_path");
        json.WriteStartObject();

        IPCB_ConnectivityGraph? graph = AltiumSdkCompat.TryGetConnectivityGraph(live.Board);
        if (graph == null)
        {
            json.WriteBoolean("supported", false);
            json.WriteBoolean("found", false);
            json.WriteStartArray("primitive_ids");
            json.WriteEndArray();
            json.WriteString("note", "Altium's live connectivity graph interface is not exposed on this Altium version.");
            json.WriteEndObject();
            return;
        }

        if (fromPrim == null || toPrim == null)
        {
            var missing = new List<string>();
            if (fromPrim == null) missing.Add("from_id=" + fromId);
            if (toPrim == null) missing.Add("to_id=" + toId);
            json.WriteBoolean("supported", true);
            json.WriteBoolean("found", false);
            json.WriteStartArray("primitive_ids");
            json.WriteEndArray();
            json.WriteString("note", "Primitive not found on this board: " + string.Join(", ", missing) + ".");
            json.WriteEndObject();
            return;
        }

        string fromNet = fromPrim.GetState_Net()?.GetState_Name() ?? string.Empty;
        string toNet = toPrim.GetState_Net()?.GetState_Name() ?? string.Empty;
        if (fromNet.Length == 0 || !string.Equals(fromNet, toNet, StringComparison.OrdinalIgnoreCase))
        {
            json.WriteBoolean("supported", true);
            json.WriteBoolean("found", false);
            json.WriteStartArray("primitive_ids");
            json.WriteEndArray();
            json.WriteString("note", "from_id and to_id do not share a live net on this board.");
            json.WriteEndObject();
            return;
        }

        try
        {
            IPCB_PrimitiveList? pathList = graph.FindShortestPath(fromPrim, toPrim);
            int count = pathList?.GetCount() ?? 0;
            var ids = new List<string>(count);
            double totalLength = 0.0;
            for (int i = 0; i < count; i++)
            {
                IPCB_Primitive? item = pathList!.Get(i);
                if (item == null)
                {
                    continue;
                }

                string id = BoardObjects.IdOf(item);
                if (id.Length > 0)
                {
                    ids.Add(id);
                }

                totalLength += MeasurePrimitiveLength(item, unit);
            }

            bool found = ids.Count > 0;
            json.WriteBoolean("supported", true);
            json.WriteBoolean("found", found);
            json.WriteStartArray("primitive_ids");
            foreach (string id in ids)
            {
                json.WriteStringValue(id);
            }

            json.WriteEndArray();
            if (found)
            {
                json.WriteNumber("length", Math.Round(totalLength, 4));
            }
            else
            {
                json.WriteString("note", "No routed copper path connects from_id and to_id on net " + fromNet + ".");
            }
        }
        catch (Exception ex)
        {
            json.WriteBoolean("supported", true);
            json.WriteBoolean("found", false);
            json.WriteStartArray("primitive_ids");
            json.WriteEndArray();
            json.WriteString("note", "Connectivity graph query failed: " + ex.Message);
        }

        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // route_assist
    // -----------------------------------------------------------------------

    private sealed record AssistSnapshot(
        int TrackCount,
        int ArcCount,
        int ViaCount,
        int UnroutedCount,
        double TotalRoutedLength);

    private static void RouteAssist(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string path = ReadOperations.RequireAbsolutePath(input, "document_path");
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim();
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units"));
        bool useCurrentSelection = ObjectEdits.Flag(input, "use_current_selection") ?? false;
        bool includeVias = ObjectEdits.Flag(input, "include_vias") ?? true;
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        List<string>? requestedNets = ReadStringList(input, "nets");
        List<string>? requestedDiffPairs = ReadStringList(input, "diff_pairs");
        List<string>? requestedComponents = ReadStringList(input, "components");
        List<string>? requestedObjectIds = ReadStringList(input, "object_ids");
        List<string>? requestedLayers = ReadStringList(input, "layers");

        List<string> scopeProblems = RoutingHelpers.ValidateRouteAssistScope(
            action,
            useCurrentSelection,
            requestedNets,
            requestedDiffPairs,
            requestedComponents,
            requestedObjectIds);
        if (scopeProblems.Count > 0)
        {
            throw OperationException.BadInput(string.Join(" ", scopeProblems));
        }

        RouteAssistCommandInfo cmd = RoutingHelpers.CommandDescriptor(action);
        LiveBoard live = LiveBoard.Require(client, path);

        if (!dryRun)
        {
            if (AltiumSdkCompat.IsBoardReadOnlyOrLocked(live.Board))
            {
                throw new OperationException(409, "board_read_only", "The board is read-only or locked; unlock it before running route_assist.");
            }

            if (AltiumSdkCompat.HasRunningInteractiveProcess(client))
            {
                throw new OperationException(409, "interactive_process_active", "An interactive Altium command is currently active; cancel it before running route_assist.");
            }
        }

        // Validate optional layer filter.
        HashSet<string>? allowedLayers = null;
        if (requestedLayers is { Count: > 0 })
        {
            allowedLayers = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string rawLayer in requestedLayers)
            {
                string? token = live.ResolveLayer(rawLayer);
                if (string.IsNullOrEmpty(token))
                {
                    throw OperationException.BadInput("Unknown layer in layers filter: " + SchEdit.Quote(rawLayer) + ".");
                }

                allowedLayers.Add(token);
            }
        }

        var warnings = new List<string>();
        Dictionary<string, IPCB_Net> netsByName = ReadAllNets(live);
        var targetNetNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var targetObjectIds = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        if (useCurrentSelection)
        {
            int selCount = live.Board.GetState_SelectecObjectCount();
            for (int i = 0; i < selCount; i++)
            {
                if (live.Board.GetState_SelectecObject(i) is IPCB_Primitive prim)
                {
                    string id = BoardObjects.IdOf(prim);
                    if (id.Length > 0)
                    {
                        targetObjectIds.Add(id);
                    }
                }
            }

            if (targetObjectIds.Count == 0)
            {
                throw OperationException.BadInput("use_current_selection is true, but no objects are currently selected on this board.");
            }
        }
        else
        {
            if (requestedNets is { Count: > 0 })
            {
                var missing = new List<string>();
                foreach (string name in requestedNets)
                {
                    if (netsByName.TryGetValue(name, out IPCB_Net? found))
                    {
                        targetNetNames.Add(found.GetState_Name() ?? name);
                    }
                    else
                    {
                        missing.Add(name);
                    }
                }

                if (missing.Count > 0)
                {
                    throw OperationException.NotFound("net_not_found", "Net(s) not found on board: " + string.Join(", ", missing) + ".");
                }
            }

            if (requestedDiffPairs is { Count: > 0 })
            {
                Dictionary<string, IPCB_DifferentialPair> pairsByName = ReadAllDiffPairs(live)
                    .Where(p => !string.IsNullOrEmpty(p.GetState_Name()))
                    .GroupBy(p => p.GetState_Name()!, StringComparer.OrdinalIgnoreCase)
                    .ToDictionary(g => g.Key, g => g.First(), StringComparer.OrdinalIgnoreCase);

                var missing = new List<string>();
                foreach (string dpName in requestedDiffPairs)
                {
                    if (!pairsByName.TryGetValue(dpName, out IPCB_DifferentialPair? dp))
                    {
                        missing.Add(dpName);
                        continue;
                    }

                    string posName = dp.GetState_PositiveNet()?.GetState_Name() ?? string.Empty;
                    string negName = dp.GetState_NegativeNet()?.GetState_Name() ?? string.Empty;
                    if (posName.Length > 0) targetNetNames.Add(posName);
                    if (negName.Length > 0) targetNetNames.Add(negName);
                }

                if (missing.Count > 0)
                {
                    throw OperationException.NotFound("diff_pair_not_found", "Differential pair(s) not found on board: " + string.Join(", ", missing) + ".");
                }
            }

            if (requestedComponents is { Count: > 0 })
            {
                var wantedComps = new HashSet<string>(requestedComponents, StringComparer.OrdinalIgnoreCase);
                var matchedComps = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

                live.Walk(componentObjects: true, (primitive, owner) =>
                {
                    if (owner == null && primitive is IPCB_Component comp)
                    {
                        string des = LiveBoard.Designator(comp);
                        if (wantedComps.Contains(des))
                        {
                            matchedComps.Add(des);
                        }
                    }
                    else if (owner != null && primitive is IPCB_Pad pad)
                    {
                        string des = LiveBoard.Designator(owner);
                        if (wantedComps.Contains(des))
                        {
                            matchedComps.Add(des);
                            string padNet = pad.GetState_Net()?.GetState_Name() ?? string.Empty;
                            if (padNet.Length > 0)
                            {
                                targetNetNames.Add(padNet);
                            }
                        }
                    }
                });

                List<string> missingComps = wantedComps.Where(c => !matchedComps.Contains(c)).OrderBy(c => c, StringComparer.OrdinalIgnoreCase).ToList();
                if (missingComps.Count > 0)
                {
                    throw OperationException.NotFound("component_not_found", "Component(s) not found on board: " + string.Join(", ", missingComps) + ".");
                }
            }

            if (requestedObjectIds is { Count: > 0 })
            {
                var freeById = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                live.Walk(componentObjects: false, (primitive, _) =>
                {
                    string id = BoardObjects.IdOf(primitive);
                    if (id.Length > 0)
                    {
                        freeById.Add(id);
                    }
                });

                var missingIds = new List<string>();
                foreach (string id in requestedObjectIds)
                {
                    if (freeById.Contains(id))
                    {
                        targetObjectIds.Add(id);
                    }
                    else
                    {
                        missingIds.Add(id);
                    }
                }

                if (missingIds.Count > 0)
                {
                    throw OperationException.NotFound("object_not_found", "Free board object(s) not found for object_ids: " + string.Join(", ", missingIds) + ".");
                }
            }
        }

        // Collect strictly unlocked free copper signal-layer routing primitives matching scope + layer filter.
        var matchedPrimitives = new List<IPCB_Primitive>();
        var resolvedNetSet = new HashSet<string>(targetNetNames, StringComparer.OrdinalIgnoreCase);
        int skippedLockedCount = 0;
        int skippedIneligibleCount = 0;
        bool hasUnionMembers = false;
        bool isUnroute = action == RoutingHelpers.ActionUnroute;

        live.Walk(componentObjects: false, (primitive, _) =>
        {
            string id = BoardObjects.IdOf(primitive);
            string netName = primitive.GetState_Net()?.GetState_Name() ?? string.Empty;

            bool matchesById = targetObjectIds.Contains(id);
            bool matchesTarget = useCurrentSelection
                ? matchesById
                : matchesById || (netName.Length > 0 && targetNetNames.Contains(netName));
            if (!matchesTarget)
            {
                return;
            }

            if (!IsEligibleForAction(live, primitive, isUnroute, includeVias))
            {
                if (matchesById)
                {
                    skippedIneligibleCount++;
                }

                return;
            }

            if (allowedLayers != null && !MatchesLayerFilter(live, primitive, allowedLayers))
            {
                return;
            }

            if (!primitive.GetState_Moveable())
            {
                skippedLockedCount++;
                return;
            }

            if (netName.Length > 0)
            {
                resolvedNetSet.Add(netName);
            }

            if (primitive.GetState_UnionIndex() > 0)
            {
                hasUnionMembers = true;
            }

            matchedPrimitives.Add(primitive);
        });

        List<string> resolvedNets = resolvedNetSet.OrderBy(n => n, StringComparer.OrdinalIgnoreCase).ToList();

        if (skippedIneligibleCount > 0)
        {
            warnings.Add("Skipped " + skippedIneligibleCount + " non-routing or non-copper object(s) (such as pads, components, polygons, keepouts, silkscreen, or vias excluded by this action).");
        }

        if (skippedLockedCount > 0)
        {
            warnings.Add("Skipped " + skippedLockedCount + " locked primitive(s); locked tracks, arcs, and vias are never modified by route_assist.");
        }

        if (hasUnionMembers)
        {
            warnings.Add("One or more matched primitives belong to a union (such as length-tuning accordions); verify tuned lengths after editing.");
        }

        if (live.Polygons().Count > 0)
        {
            warnings.Add("This board contains polygon pours; run repour_polygons after routing changes to refresh copper clearances.");
        }

        // Fail fast before running native PCB:Gloss / PCB:Retrace on an empty selection (prevents interactive pick prompts!).
        if (!isUnroute && matchedPrimitives.Count == 0)
        {
            if (!dryRun)
            {
                throw new OperationException(
                    400,
                    "no_routed_tracks",
                    "No unlocked free copper tracks or arcs matched the requested target scope for " + action + ".");
            }

            warnings.Add("No unlocked free copper tracks or arcs matched; executing without dry_run will return no_routed_tracks.");
        }

        // Refresh net connectivity before taking the baseline snapshot so unrouted_count and lengths are accurate.
        try
        {
            live.Board.ConnectivelyValidateNets();
        }
        catch (Exception ex)
        {
            warnings.Add("Pre-check ConnectivelyValidateNets warning: " + ex.Message);
        }

        AssistSnapshot before = MeasureSnapshot(live, resolvedNetSet, allowedLayers, netsByName, unit);
        bool documentModified = false;

        if (!dryRun && matchedPrimitives.Count > 0)
        {
            if (isUnroute)
            {
                live.Grouped(() =>
                {
                    foreach (IPCB_Primitive prim in matchedPrimitives)
                    {
                        live.Board.RemovePCBObject(prim);
                    }
                });

                RefreshTouchedNets(live, resolvedNets, netsByName, warnings);
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
                documentModified = true;
            }
            else
            {
                ExecuteNativeRoutingCommand(
                    client,
                    live,
                    cmd,
                    matchedPrimitives,
                    restorePriorSelection: !useCurrentSelection,
                    warnings);

                // Re-read nets map in case Altium updated internal net state, then analyze & refresh.
                netsByName = ReadAllNets(live);
                RefreshTouchedNets(live, resolvedNets, netsByName, warnings);
                live.Board.ViewManager_FullUpdate();
                client.GetDocumentByPath(live.Path)?.SetModified(true);
                documentModified = true;
            }
        }

        // Note: never touch matchedPrimitives COM pointers after PCB:Gloss / PCB:Retrace (they may be replaced!).
        AssistSnapshot after = dryRun || !documentModified
            ? before
            : MeasureSnapshot(live, resolvedNetSet, allowedLayers, netsByName, unit);

        var notes = new List<string>
        {
            RoutingHelpers.SummarizeRouteAssistDelta(
                action,
                dryRun,
                matchedPrimitives.Count,
                before.TrackCount,
                after.TrackCount,
                before.ArcCount,
                after.ArcCount,
                before.ViaCount,
                after.ViaCount,
                before.UnroutedCount,
                after.UnroutedCount,
                before.TotalRoutedLength,
                after.TotalRoutedLength,
                Lengths.Name(unit)),
        };

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.route_assist_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", live.Path);
        json.WriteString("action", action);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("document_modified", documentModified);
        json.WriteString("units", Lengths.Name(unit));

        json.WriteStartArray("resolved_nets");
        foreach (string netName in resolvedNets)
        {
            json.WriteStringValue(netName);
        }

        json.WriteEndArray();
        json.WriteNumber("matched_primitive_count", matchedPrimitives.Count);
        json.WriteNumber("skipped_locked_count", skippedLockedCount);
        json.WriteString("command_invoked", cmd.DisplayLabel);

        WriteSnapshot(json, "before", before);
        WriteSnapshot(json, "after", after);

        json.WriteStartArray("notes");
        foreach (string n in notes)
        {
            json.WriteStringValue(n);
        }

        json.WriteEndArray();
        json.WriteStartArray("warnings");
        foreach (string w in warnings)
        {
            json.WriteStringValue(w);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    /// <summary>
    /// Runs Altium's native <c>PCB:Gloss</c> or <c>PCB:Retrace</c> command OUTSIDE <c>live.Grouped()</c>
    /// so Altium's own internal Undo transaction is never nested. Saves prior selection strictly by
    /// string object IDs (never raw COM pointers, which Gloss/Retrace can destroy and replace).
    /// </summary>
    private static void ExecuteNativeRoutingCommand(
        IClient client,
        LiveBoard live,
        RouteAssistCommandInfo cmd,
        List<IPCB_Primitive> targets,
        bool restorePriorSelection,
        List<string> warnings)
    {
        IServerDocument serverDoc = client.GetDocumentByPath(live.Path) ??
            throw new OperationException(500, "document_not_open", "Altium does not have an open server document for " + live.Path + ".");

        client.ShowDocument(serverDoc);
        string activePath = client.GetCurrentView()?.GetOwnerDocument()?.GetFileName() ?? string.Empty;
        if (activePath.Length == 0 || !PathsMatch(activePath, live.Path))
        {
            throw new OperationException(
                409,
                "document_not_active",
                "Could not activate " + live.Path + " before running " + cmd.CommandName + " (active document is " +
                (activePath.Length == 0 ? "<none>" : activePath) + ").");
        }

        // Capture prior selection unconditionally so we also restore it if the command aborts partway.
        var priorSelectedIds = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        int count = live.Board.GetState_SelectecObjectCount();
        for (int i = 0; i < count; i++)
        {
            if (live.Board.GetState_SelectecObject(i) is IPCB_Primitive p)
            {
                string id = BoardObjects.IdOf(p);
                if (id.Length > 0)
                {
                    priorSelectedIds.Add(id);
                }
            }
        }

        bool? prevFilterDisabled = AltiumSdkCompat.TryGetSelectionFilterDisabled(live.Board);
        bool succeeded = false;
        try
        {
            AltiumSdkCompat.TrySetSelectionFilterDisabled(live.Board, true);
            ClearBoardSelection(live);

            foreach (IPCB_Primitive prim in targets)
            {
                prim.SetState_Selected(true);
            }

            if (live.Board.GetState_SelectecObjectCount() <= 0)
            {
                throw new OperationException(
                    400,
                    "no_routed_tracks",
                    "Selection was empty after targeting unlocked copper tracks/arcs; aborted before invoking " + cmd.CommandName + ".");
            }

            PanelFocusGuard.Preserve(() => DXP.Utils.RunCommand(cmd.CommandName, cmd.Parameters, null));
            succeeded = true;
        }
        finally
        {
            try
            {
                if (restorePriorSelection || !succeeded)
                {
                    ClearBoardSelection(live);
                    if (priorSelectedIds.Count > 0)
                    {
                        live.Walk(componentObjects: true, (primitive, _) =>
                        {
                            string id = BoardObjects.IdOf(primitive);
                            if (id.Length > 0 && priorSelectedIds.Contains(id))
                            {
                                primitive.SetState_Selected(true);
                            }
                        });
                    }
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Could not fully restore prior selection after " + cmd.CommandName + ": " + ex.Message);
            }

            if (prevFilterDisabled is bool prev)
            {
                AltiumSdkCompat.TrySetSelectionFilterDisabled(live.Board, prev);
            }
        }
    }

    private static void ClearBoardSelection(LiveBoard live)
    {
        int count = live.Board.GetState_SelectecObjectCount();
        if (count <= 0)
        {
            return;
        }

        // Snapshot first because clearing selection mutates Altium's selection list in place.
        var selected = new List<IPCB_Primitive>(count);
        for (int i = 0; i < count; i++)
        {
            if (live.Board.GetState_SelectecObject(i) is IPCB_Primitive prim)
            {
                selected.Add(prim);
            }
        }

        foreach (IPCB_Primitive prim in selected)
        {
            prim.SetState_Selected(false);
        }
    }

    private static AssistSnapshot MeasureSnapshot(
        LiveBoard live,
        HashSet<string> resolvedNetSet,
        HashSet<string>? allowedLayers,
        Dictionary<string, IPCB_Net> netsByName,
        LengthUnit unit)
    {
        int tracks = 0;
        int arcs = 0;
        int vias = 0;
        double netlessLength = 0.0;

        if (resolvedNetSet.Count > 0)
        {
            live.Walk(componentObjects: false, (primitive, _) =>
            {
                string netName = primitive.GetState_Net()?.GetState_Name() ?? string.Empty;
                if (netName.Length == 0 || !resolvedNetSet.Contains(netName))
                {
                    return;
                }

                if (IsCopperRoutingTrackOrArc(live, primitive))
                {
                    if (primitive is IPCB_Track) tracks++;
                    else if (primitive is IPCB_Arc) arcs++;
                }
                else if (IsCopperRoutingVia(primitive))
                {
                    vias++;
                }
            });

            Dictionary<string, int> unroutedByNet = CountUnroutedByNet(live);
            int unrouted = 0;
            long totalCoord = 0L;
            foreach (string netName in resolvedNetSet)
            {
                if (unroutedByNet.TryGetValue(netName, out int u))
                {
                    unrouted += u;
                }

                if (netsByName.TryGetValue(netName, out IPCB_Net? net))
                {
                    totalCoord += AltiumSdkCompat.GetNetRoutedLength64(net);
                }
            }

            return new AssistSnapshot(tracks, arcs, vias, unrouted, Lengths.FromCoord(totalCoord, unit));
        }

        // Netless copper scope (e.g. object_ids or selection on unassigned copper tracks):
        // walk fresh on both before and after so deltas stay apples-to-apples without retaining COM pointers.
        live.Walk(componentObjects: false, (primitive, _) =>
        {
            string netName = primitive.GetState_Net()?.GetState_Name() ?? string.Empty;
            if (netName.Length > 0)
            {
                return;
            }

            if (allowedLayers != null && !MatchesLayerFilter(live, primitive, allowedLayers))
            {
                return;
            }

            if (IsCopperRoutingTrackOrArc(live, primitive))
            {
                if (primitive is IPCB_Track) tracks++;
                else if (primitive is IPCB_Arc) arcs++;
                netlessLength += MeasurePrimitiveLength(primitive, unit);
            }
            else if (IsCopperRoutingVia(primitive))
            {
                vias++;
            }
        });

        return new AssistSnapshot(tracks, arcs, vias, 0, Math.Round(netlessLength, 4));
    }

    private static void WriteSnapshot(Utf8JsonWriter json, string name, AssistSnapshot snapshot)
    {
        json.WritePropertyName(name);
        json.WriteStartObject();
        json.WriteNumber("track_count", snapshot.TrackCount);
        json.WriteNumber("arc_count", snapshot.ArcCount);
        json.WriteNumber("via_count", snapshot.ViaCount);
        json.WriteNumber("unrouted_count", snapshot.UnroutedCount);
        json.WriteNumber("total_routed_length", snapshot.TotalRoutedLength);
        json.WriteEndObject();
    }

    private static void RefreshTouchedNets(
        LiveBoard live,
        List<string> resolvedNets,
        Dictionary<string, IPCB_Net> netsByName,
        List<string> warnings)
    {
        try
        {
            foreach (string netName in resolvedNets)
            {
                if (netsByName.TryGetValue(netName, out IPCB_Net? net))
                {
                    live.Board.AnalyzeNet(net);
                }
            }

            live.Board.ConnectivelyValidateNets();
        }
        catch (Exception ex)
        {
            warnings.Add("Post-edit net validation warning: " + ex.Message);
        }
    }

    private static bool IsCopperRoutingTrackOrArc(LiveBoard live, IPCB_Primitive primitive) =>
        (primitive is IPCB_Track || primitive is IPCB_Arc) &&
        !primitive.GetState_IsKeepout() &&
        live.Utils.IsSignalLayer(primitive.GetState_V7Layer());

    private static bool IsCopperRoutingVia(IPCB_Primitive primitive) =>
        primitive is IPCB_Via && !primitive.GetState_IsKeepout();

    private static bool IsEligibleForAction(LiveBoard live, IPCB_Primitive primitive, bool isUnroute, bool includeVias)
    {
        if (IsCopperRoutingTrackOrArc(live, primitive))
        {
            return true;
        }

        return isUnroute && includeVias && IsCopperRoutingVia(primitive);
    }

    private static bool MatchesLayerFilter(LiveBoard live, IPCB_Primitive primitive, HashSet<string> allowedLayers)
    {
        string primLayer = live.LayerToken(primitive.GetState_V7Layer());
        if (allowedLayers.Contains(primLayer))
        {
            return true;
        }

        if (primitive is IPCB_Via via)
        {
            string high = live.LayerToken(via.GetState_HighLayer());
            string low = live.LayerToken(via.GetState_LowLayer());
            return allowedLayers.Contains(high) || allowedLayers.Contains(low);
        }

        return false;
    }

    // -----------------------------------------------------------------------
    // Board readers & utilities
    // -----------------------------------------------------------------------

    private static Dictionary<string, IPCB_Net> ReadAllNets(LiveBoard live)
    {
        var result = new Dictionary<string, IPCB_Net>(StringComparer.OrdinalIgnoreCase);
        IPCB_BoardIterator iterator = live.Board.BoardIterator_Create();
        if (iterator == null)
        {
            return result;
        }

        try
        {
            iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eNetObject));
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive prim = iterator.FirstPCBObject(); prim != null; prim = iterator.NextPCBObject())
            {
                if (prim is IPCB_Net net)
                {
                    string name = net.GetState_Name() ?? string.Empty;
                    if (name.Length > 0 && !result.ContainsKey(name))
                    {
                        result[name] = net;
                    }
                }
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref iterator);
        }

        return result;
    }

    private static List<IPCB_DifferentialPair> ReadAllDiffPairs(LiveBoard live)
    {
        var result = new List<IPCB_DifferentialPair>();
        IPCB_BoardIterator iterator = live.Board.BoardIterator_Create();
        if (iterator == null)
        {
            return result;
        }

        try
        {
            iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eDifferentialPairObject));
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive prim = iterator.FirstPCBObject(); prim != null; prim = iterator.NextPCBObject())
            {
                if (prim is IPCB_DifferentialPair dp)
                {
                    result.Add(dp);
                }
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref iterator);
        }

        return result;
    }

    private static Dictionary<string, SortedSet<string>> ReadNetClasses(LiveBoard live)
    {
        var result = new Dictionary<string, SortedSet<string>>(StringComparer.OrdinalIgnoreCase);
        IPCB_BoardIterator iterator = live.Board.BoardIterator_Create();
        if (iterator == null)
        {
            return result;
        }

        try
        {
            iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eClassObject));
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive prim = iterator.FirstPCBObject(); prim != null; prim = iterator.NextPCBObject())
            {
                if (prim is not IPCB_ObjectClass cls)
                {
                    continue;
                }

                if (cls.GetState_MemberKind() != TClassMemberKind.eClassMemberKind_Net || cls.GetState_SuperClass())
                {
                    continue;
                }

                string className = cls.GetState_Name() ?? string.Empty;
                if (className.Length == 0 || string.Equals(className, "All Nets", StringComparison.OrdinalIgnoreCase))
                {
                    continue;
                }

                if (cls is IPCB_ObjectClass2 cls2)
                {
                    int memberCount = cls2.GetState_MembersCount();
                    for (int i = 0; i < memberCount; i++)
                    {
                        string member = cls2.GetState_MemberName(i) ?? string.Empty;
                        if (member.Length == 0)
                        {
                            continue;
                        }

                        if (!result.TryGetValue(member, out SortedSet<string>? set))
                        {
                            set = new SortedSet<string>(StringComparer.OrdinalIgnoreCase);
                            result[member] = set;
                        }

                        set.Add(className);
                    }
                }
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref iterator);
        }

        return result;
    }

    private static Dictionary<string, int> CountUnroutedByNet(LiveBoard live)
    {
        var counts = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        IPCB_BoardIterator iterator = live.Board.BoardIterator_Create();
        if (iterator == null)
        {
            return counts;
        }

        try
        {
            iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eConnectionObject));
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive prim = iterator.FirstPCBObject(); prim != null; prim = iterator.NextPCBObject())
            {
                if (prim is IPCB_Connection conn)
                {
                    string netName = conn.GetState_Net()?.GetState_Name() ?? string.Empty;
                    if (netName.Length > 0)
                    {
                        Increment(counts, netName);
                    }
                }
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref iterator);
        }

        return counts;
    }

    private static List<IPCB_Rule> ReadEnabledRules(LiveBoard live)
    {
        var result = new List<IPCB_Rule>();
        IPCB_BoardIterator iterator = live.Board.BoardIterator_Create();
        if (iterator == null)
        {
            return result;
        }

        try
        {
            iterator.AddFilter_ObjectSet(new TObjectSet(TObjectId.eRuleObject));
            iterator.AddFilter_AllLayers();
            for (IPCB_Primitive prim = iterator.FirstPCBObject(); prim != null; prim = iterator.NextPCBObject())
            {
                if (prim is IPCB_Rule rule && rule.GetState_Enabled())
                {
                    result.Add(rule);
                }
            }
        }
        finally
        {
            live.Board.BoardIterator_Destroy(ref iterator);
        }

        return result;
    }

    private static double MeasurePrimitiveLength(IPCB_Primitive prim, LengthUnit unit)
    {
        if (prim is IPCB_Track track)
        {
            double dx = Lengths.FromCoord((long)track.GetState_X2() - track.GetState_X1(), unit);
            double dy = Lengths.FromCoord((long)track.GetState_Y2() - track.GetState_Y1(), unit);
            return Math.Sqrt((dx * dx) + (dy * dy));
        }

        if (prim is IPCB_Arc arc)
        {
            double radius = Lengths.FromCoord(arc.GetState_Radius(), unit);
            double start = arc.GetState_StartAngle();
            double end = arc.GetState_EndAngle();
            double sweepDeg = end - start;
            while (sweepDeg <= 0)
            {
                sweepDeg += 360.0;
            }

            return radius * (sweepDeg * Math.PI / 180.0);
        }

        return 0.0;
    }

    private static HashSet<string>? ReadStringSet(JsonElement input, string field)
    {
        List<string>? list = ReadStringList(input, field);
        return list == null ? null : new HashSet<string>(list, StringComparer.OrdinalIgnoreCase);
    }

    private static List<string>? ReadStringList(JsonElement input, string field)
    {
        if (!input.TryGetProperty(field, out JsonElement el) || el.ValueKind != JsonValueKind.Array)
        {
            return null;
        }

        var result = new List<string>();
        foreach (JsonElement item in el.EnumerateArray())
        {
            if (item.ValueKind == JsonValueKind.String)
            {
                string trimmed = (item.GetString() ?? string.Empty).Trim();
                if (trimmed.Length > 0)
                {
                    result.Add(trimmed);
                }
            }
        }

        return result.Count == 0 ? null : result;
    }

    private static void Increment(Dictionary<string, int> map, string key) =>
        map[key] = map.TryGetValue(key, out int count) ? count + 1 : 1;

    private static bool PathsMatch(string left, string right)
    {
        try
        {
            return string.Equals(Path.GetFullPath(left), Path.GetFullPath(right), StringComparison.OrdinalIgnoreCase);
        }
        catch
        {
            return string.Equals(left, right, StringComparison.OrdinalIgnoreCase);
        }
    }
}
