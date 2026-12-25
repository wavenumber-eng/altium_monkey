using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading.Tasks;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Generated;
using AgentMonkey.Core.Guides;
using AgentMonkey.Core.Json;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class RoutingHelpersTests
{
    [Fact]
    public void ComputeDiffPairMetrics_handles_positive_negative_and_exact_zero_skew()
    {
        DiffPairLengthMetrics posLonger = RoutingHelpers.ComputeDiffPairMetrics(100.1, 100.0);
        Assert.Equal(0.1, posLonger.LengthDelta);
        Assert.Equal(0.1, posLonger.AbsLengthDelta);
        Assert.Equal(100.05, posLonger.PairAverageLength);

        DiffPairLengthMetrics negLonger = RoutingHelpers.ComputeDiffPairMetrics(42.25, 45.75);
        Assert.Equal(-3.5, negLonger.LengthDelta);
        Assert.Equal(3.5, negLonger.AbsLengthDelta);
        Assert.Equal(44.0, negLonger.PairAverageLength);

        DiffPairLengthMetrics equal = RoutingHelpers.ComputeDiffPairMetrics(25.0, 25.0);
        Assert.Equal(0.0, equal.LengthDelta);
        Assert.False(double.IsNegative(equal.LengthDelta));
        Assert.Equal(0.0, equal.AbsLengthDelta);
        Assert.Equal(25.0, equal.PairAverageLength);

        DiffPairLengthMetrics zero = RoutingHelpers.ComputeDiffPairMetrics(-0.0, 0.0);
        Assert.Equal(0.0, zero.LengthDelta);
        Assert.False(double.IsNegative(zero.LengthDelta));
        Assert.False(double.IsNegative(zero.PairAverageLength));
    }

    [Fact]
    public void ComputeDiffPairMetrics_clamps_non_finite_inputs_to_zero()
    {
        DiffPairLengthMetrics metrics = RoutingHelpers.ComputeDiffPairMetrics(double.NaN, double.PositiveInfinity);
        Assert.Equal(0.0, metrics.LengthDelta);
        Assert.Equal(0.0, metrics.AbsLengthDelta);
        Assert.Equal(0.0, metrics.PairAverageLength);
    }

    [Theory]
    [InlineData("unroute", false, new[] { "GND" }, null, null, null, true)]
    [InlineData("gloss", false, null, new[] { "USB_D" }, null, null, true)]
    [InlineData("retrace", false, null, null, new[] { "U1" }, null, true)]
    [InlineData("gloss", false, null, null, null, new[] { "{11111111-1111-1111-1111-111111111111}" }, true)]
    [InlineData("retrace", true, null, null, null, null, true)]
    [InlineData("unroute", false, null, null, null, null, false)]
    [InlineData("gloss", false, new[] { "   " }, null, null, null, false)]
    [InlineData("gloss", true, new[] { "CLK" }, null, null, null, false)]
    [InlineData("retrace", true, null, new[] { "USB_D" }, null, null, false)]
    [InlineData("unroute", true, null, null, new[] { "U1" }, null, false)]
    [InlineData("gloss", true, null, null, null, new[] { "{11111111-1111-1111-1111-111111111111}" }, false)]
    [InlineData("auto_tune", false, new[] { "CLK" }, null, null, null, false)]
    [InlineData("active_route", false, new[] { "CLK" }, null, null, null, false)]
    public void ValidateRouteAssistScope_enforces_action_and_mutual_exclusion(
        string action,
        bool useCurrentSelection,
        string[]? nets,
        string[]? diffPairs,
        string[]? components,
        string[]? objectIds,
        bool expectedValid)
    {
        List<string> problems = RoutingHelpers.ValidateRouteAssistScope(
            action,
            useCurrentSelection,
            nets,
            diffPairs,
            components,
            objectIds);
        Assert.Equal(expectedValid, problems.Count == 0);
    }

    [Fact]
    public void CommandDescriptor_maps_only_non_modal_actions()
    {
        RouteAssistCommandInfo unroute = RoutingHelpers.CommandDescriptor("unroute");
        Assert.Equal("sdk:unroute", unroute.CommandName);
        Assert.Equal("sdk:unroute", unroute.DisplayLabel);

        RouteAssistCommandInfo gloss = RoutingHelpers.CommandDescriptor("gloss");
        Assert.Equal("PCB:Gloss", gloss.CommandName);
        Assert.Equal("Track=True", gloss.Parameters);
        Assert.Equal("PCB:Gloss (Track=True)", gloss.DisplayLabel);

        RouteAssistCommandInfo retrace = RoutingHelpers.CommandDescriptor("retrace");
        Assert.Equal("PCB:Retrace", retrace.CommandName);
        Assert.Equal("Track=True", retrace.Parameters);
        Assert.Equal("PCB:Retrace (Track=True)", retrace.DisplayLabel);

        Assert.Throws<ArgumentException>(() => RoutingHelpers.CommandDescriptor("auto_tune"));
    }

    [Theory]
    [InlineData("CLEARANCE", true)]
    [InlineData("WIDTH", true)]
    [InlineData("ROUTING_VIA_STYLE", true)]
    [InlineData("DIFFERENTIAL_PAIRS_ROUTING", true)]
    [InlineData("MATCHED_LENGTHS", true)]
    [InlineData("MAX_MIN_LENGTH", true)]
    [InlineData("SILK_TO_SILK_CLEARANCE", false)]
    [InlineData("", false)]
    [InlineData(null, false)]
    public void IsRoutingContextRuleKind_matches_expected_rule_kinds(string? kind, bool expected)
    {
        Assert.Equal(expected, RoutingHelpers.IsRoutingContextRuleKind(kind));
    }

    [Fact]
    public void SummarizeRouteAssistDelta_formats_dry_run_negative_positive_and_zero_deltas()
    {
        string dryNote = RoutingHelpers.SummarizeRouteAssistDelta(
            "gloss",
            dryRun: true,
            matchedCount: 14,
            beforeTracks: 12,
            afterTracks: 12,
            beforeArcs: 2,
            afterArcs: 2,
            beforeVias: 4,
            afterVias: 4,
            beforeUnrouted: 0,
            afterUnrouted: 0,
            beforeLength: 50.25,
            afterLength: 50.25,
            unitName: "mm");
        Assert.Contains("Dry run: would run gloss on 14 unlocked primitive(s)", dryNote);
        Assert.Contains("50.25 mm", dryNote);

        string negativeNote = RoutingHelpers.SummarizeRouteAssistDelta(
            "unroute",
            dryRun: false,
            matchedCount: 8,
            beforeTracks: 6,
            afterTracks: 0,
            beforeArcs: 0,
            afterArcs: 0,
            beforeVias: 2,
            afterVias: 0,
            beforeUnrouted: 0,
            afterUnrouted: 3,
            beforeLength: 12.5,
            afterLength: 0.0,
            unitName: "mm");
        Assert.Contains("tracks 6->0 (-6)", negativeNote);
        Assert.Contains("vias 2->0 (-2)", negativeNote);
        Assert.Contains("unrouted 0->3 (+3)", negativeNote);
        Assert.Contains("length 12.5->0 mm (-12.5)", negativeNote);

        string positiveNote = RoutingHelpers.SummarizeRouteAssistDelta(
            "retrace",
            dryRun: false,
            matchedCount: 4,
            beforeTracks: 4,
            afterTracks: 6,
            beforeArcs: 0,
            afterArcs: 2,
            beforeVias: 2,
            afterVias: 2,
            beforeUnrouted: 0,
            afterUnrouted: 0,
            beforeLength: 20.0,
            afterLength: 21.25,
            unitName: "mm");
        Assert.Contains("tracks 4->6 (+2)", positiveNote);
        Assert.Contains("arcs 0->2 (+2)", positiveNote);
        Assert.Contains("length 20->21.25 mm (+1.25)", positiveNote);

        string zeroNote = RoutingHelpers.SummarizeRouteAssistDelta(
            "gloss",
            dryRun: false,
            matchedCount: 4,
            beforeTracks: 4,
            afterTracks: 4,
            beforeArcs: 0,
            afterArcs: 0,
            beforeVias: 2,
            afterVias: 2,
            beforeUnrouted: 0,
            afterUnrouted: 0,
            beforeLength: 20.0,
            afterLength: 20.0,
            unitName: "mm");
        Assert.Contains("length 20->20 mm (0)", zeroNote);
    }

    [Fact]
    public void Routing_input_schemas_validate_valid_payloads_and_reject_invalid_inputs()
    {
        string validContextInput = "{\"document_path\":\"C:/work/board.PcbDoc\",\"units\":\"mm\",\"nets\":[\"CLK\"],\"diff_pairs\":[\"USB_D\"],\"diff_pairs_only\":false,\"unrouted_only\":false,\"include_rules\":true,\"connectivity_path\":{\"from_id\":\"{A}\",\"to_id\":\"{B}\"},\"refresh\":true,\"limit\":50}";
        JsonElement ctxIn = ContractJson.Read<GetRoutingContextInput>(StrictJson.Utf8(validContextInput));
        Assert.Equal("C:/work/board.PcbDoc", ctxIn.GetProperty("document_path").GetString());

        string validAssistInput = "{\"document_path\":\"C:/work/board.PcbDoc\",\"action\":\"retrace\",\"units\":\"mm\",\"diff_pairs\":[\"USB_D\"],\"layers\":[\"TOP\",\"MID1\"],\"include_vias\":false,\"use_current_selection\":false,\"dry_run\":true}";
        JsonElement assistIn = ContractJson.Read<RouteAssistInput>(StrictJson.Utf8(validAssistInput));
        Assert.Equal("retrace", assistIn.GetProperty("action").GetString());

        string[] badContextPayloads =
        {
            "{\"document_path\":\"\"}",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"limit\":0}",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"limit\":2001}",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"units\":\"inch\"}",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"extra\":1}",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"connectivity_path\":{\"from_id\":\"\",\"to_id\":\"{B}\"}}",
        };
        foreach (string bad in badContextPayloads)
        {
            ContractException ex = Assert.Throws<ContractException>(() => ContractJson.Read<GetRoutingContextInput>(StrictJson.Utf8(bad)));
            Assert.Equal("schema_invalid", ex.Code);
        }

        string badAction = "{\"document_path\":\"C:/work/board.PcbDoc\",\"action\":\"auto_tune\",\"nets\":[\"CLK\"]}";
        ContractException actionEx = Assert.Throws<ContractException>(() => ContractJson.Read<RouteAssistInput>(StrictJson.Utf8(badAction)));
        Assert.Equal("schema_invalid", actionEx.Code);

        string unknownField = "{\"document_path\":\"C:/work/board.PcbDoc\",\"action\":\"gloss\",\"nets\":[\"CLK\"],\"bogus\":1}";
        ContractException fieldEx = Assert.Throws<ContractException>(() => ContractJson.Read<RouteAssistInput>(StrictJson.Utf8(unknownField)));
        Assert.Equal("schema_invalid", fieldEx.Code);
    }

    [Fact]
    public void Routing_result_schemas_validate_full_context_rules_paths_and_assist_results()
    {
        string fullContextResult =
            "{\"type\":\"agent_monkey.routing_context\",\"version\":\"a0\",\"source\":\"live\"," +
            "\"document_path\":\"C:/work/board.PcbDoc\",\"units\":\"mm\"," +
            "\"total_nets\":2,\"returned_nets\":2,\"total_diff_pairs\":1,\"total_unrouted_connections\":1,\"truncated\":false," +
            "\"diff_pairs\":[{\"id\":\"{DP-1}\",\"name\":\"USB_D\",\"positive_net\":\"USB_DP\",\"negative_net\":\"USB_DN\"," +
            "\"positive_net_found\":true,\"negative_net_found\":true,\"positive_length\":30.2,\"negative_length\":30.0," +
            "\"length_delta\":0.2,\"abs_length_delta\":0.2,\"pair_average_length\":30.1," +
            "\"matching_rule_name\":\"USB_90R\",\"min_gap\":0.15,\"preferred_gap\":0.18,\"max_gap\":0.22," +
            "\"min_width\":0.18,\"preferred_width\":0.2,\"max_width\":0.25,\"max_uncoupled_length\":2.0}]," +
            "\"nets\":[{\"id\":\"{N-1}\",\"name\":\"USB_DP\",\"in_diff_pair\":true,\"diff_pair_name\":\"USB_D\"," +
            "\"net_classes\":[\"HS_USB\"],\"routed_length\":30.2,\"signal_length\":30.2,\"manhattan_length\":24.0," +
            "\"estimated_length\":25.0,\"target_length\":30.0,\"unrouted_count\":0,\"track_count\":12,\"via_count\":2,\"pad_count\":2}]," +
            "\"rules\":{" +
            "\"clearance\":[{\"id\":\"{R-1}\",\"name\":\"Clearance\",\"rule_kind\":\"CLEARANCE\",\"priority\":1,\"scope1\":\"All\",\"scope2\":\"All\",\"net_scope\":\"DIFFERENT_NETS_ONLY\",\"summary\":\"0.15mm\",\"clearance\":0.15}]," +
            "\"width\":[{\"id\":\"{R-2}\",\"name\":\"Width\",\"rule_kind\":\"WIDTH\",\"priority\":1,\"scope1\":\"All\",\"scope2\":\"All\",\"net_scope\":\"ANY_NET\",\"summary\":\"0.15-0.5mm\",\"min_width\":0.15,\"preferred_width\":0.2,\"max_width\":0.5}]," +
            "\"routing_via_style\":[{\"id\":\"{R-3}\",\"name\":\"Via\",\"rule_kind\":\"ROUTING_VIA_STYLE\",\"priority\":1,\"scope1\":\"All\",\"scope2\":\"All\",\"net_scope\":\"ANY_NET\",\"summary\":\"0.3/0.6mm\",\"min_hole\":0.2,\"preferred_hole\":0.3,\"max_hole\":0.5,\"min_diameter\":0.45,\"preferred_diameter\":0.6,\"max_diameter\":1.0}]," +
            "\"differential_pairs_routing\":[{\"id\":\"{R-4}\",\"name\":\"USB_90R\",\"rule_kind\":\"DIFFERENTIAL_PAIRS_ROUTING\",\"priority\":1,\"scope1\":\"InDifferentialPair('USB_D')\",\"scope2\":\"All\",\"net_scope\":\"SAME_DIFF_PAIR_ONLY\",\"summary\":\"90R\",\"min_gap\":0.15,\"preferred_gap\":0.18,\"max_gap\":0.22,\"min_width\":0.18,\"preferred_width\":0.2,\"max_width\":0.25,\"max_uncoupled_length\":2.0}]," +
            "\"matched_lengths\":[{\"id\":\"{R-5}\",\"name\":\"USB_Match\",\"rule_kind\":\"MATCHED_LENGTHS\",\"priority\":1,\"scope1\":\"InDifferentialPair('USB_D')\",\"scope2\":\"All\",\"net_scope\":\"SAME_DIFF_PAIR_ONLY\",\"summary\":\"0.25mm\",\"tolerance\":0.25}]," +
            "\"max_min_length\":[{\"id\":\"{R-6}\",\"name\":\"USB_Len\",\"rule_kind\":\"MAX_MIN_LENGTH\",\"priority\":1,\"scope1\":\"InNetClass('HS_USB')\",\"scope2\":\"All\",\"net_scope\":\"ANY_NET\",\"summary\":\"10-80mm\",\"min_length\":10.0,\"max_length\":80.0}]}," +
            "\"connectivity_path\":{\"supported\":true,\"found\":true,\"primitive_ids\":[\"{P-1}\",\"{T-1}\",\"{P-2}\"],\"length\":30.2}," +
            "\"warnings\":[]}";

        JsonElement parsedCtx = ContractJson.Read<RoutingContextResult>(StrictJson.Utf8(fullContextResult));
        Assert.Equal("agent_monkey.routing_context", parsedCtx.GetProperty("type").GetString());
        Assert.Equal(2, parsedCtx.GetProperty("total_nets").GetInt32());

        string unsupportedPath = fullContextResult.Replace(
            "\"connectivity_path\":{\"supported\":true,\"found\":true,\"primitive_ids\":[\"{P-1}\",\"{T-1}\",\"{P-2}\"],\"length\":30.2}",
            "\"connectivity_path\":{\"supported\":false,\"found\":false,\"primitive_ids\":[],\"note\":\"Not exposed on AD25\"}");
        JsonElement parsedUnsupported = ContractJson.Read<RoutingContextResult>(StrictJson.Utf8(unsupportedPath));
        Assert.False(parsedUnsupported.GetProperty("connectivity_path").GetProperty("supported").GetBoolean());

        string badNested = fullContextResult.Replace("\"length\":30.2}", "\"length\":30.2,\"bogus\":true}");
        ContractException nestedEx = Assert.Throws<ContractException>(() => ContractJson.Read<RoutingContextResult>(StrictJson.Utf8(badNested)));
        Assert.Equal("schema_invalid", nestedEx.Code);

        string validAssistResult =
            "{\"type\":\"agent_monkey.route_assist_result\",\"version\":\"a0\",\"source\":\"live\"," +
            "\"document_path\":\"C:/work/board.PcbDoc\",\"action\":\"gloss\",\"dry_run\":true,\"document_modified\":false," +
            "\"units\":\"mm\",\"resolved_nets\":[\"USB_DP\",\"USB_DN\"],\"matched_primitive_count\":6,\"skipped_locked_count\":1," +
            "\"command_invoked\":\"PCB:Gloss (Track=True)\"," +
            "\"before\":{\"track_count\":6,\"arc_count\":0,\"via_count\":2,\"unrouted_count\":0,\"total_routed_length\":42.5}," +
            "\"after\":{\"track_count\":6,\"arc_count\":0,\"via_count\":2,\"unrouted_count\":0,\"total_routed_length\":42.5}," +
            "\"notes\":[\"Dry run\"],\"warnings\":[]}";
        JsonElement parsedAssist = ContractJson.Read<RouteAssistResult>(StrictJson.Utf8(validAssistResult));
        Assert.Equal("agent_monkey.route_assist_result", parsedAssist.GetProperty("type").GetString());
        Assert.Equal(6, parsedAssist.GetProperty("matched_primitive_count").GetInt32());
    }

    [Fact]
    public void AgentGuideCatalog_pcb_section_documents_routing_tools()
    {
        IReadOnlyList<AgentGuideCatalog.Section> pcbSections = AgentGuideCatalog.GetSections("pcb");
        Assert.Single(pcbSections);
        string combined = string.Join(" ", pcbSections[0].Tips);
        Assert.Contains("get_routing_context", combined);
        Assert.Contains("route_assist", combined);
    }

    [Fact]
    public async Task Loopback_server_dispatches_get_routing_context_and_route_assist_with_schema_validation()
    {
        using var host = new TestServer(configure: ops =>
        {
            ops["get_routing_context"] = (input, writer) =>
            {
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.routing_context");
                writer.WriteString("version", "a0");
                writer.WriteString("source", "live");
                writer.WriteString("document_path", input.GetProperty("document_path").GetString());
                writer.WriteString("units", "mm");
                writer.WriteNumber("total_nets", 2);
                writer.WriteNumber("returned_nets", 2);
                writer.WriteNumber("total_diff_pairs", 1);
                writer.WriteNumber("total_unrouted_connections", 0);
                writer.WriteBoolean("truncated", false);
                writer.WriteStartArray("diff_pairs");
                writer.WriteStartObject();
                writer.WriteString("id", "{DP-1}");
                writer.WriteString("name", "USB_D");
                writer.WriteString("positive_net", "USB_DP");
                writer.WriteString("negative_net", "USB_DN");
                writer.WriteBoolean("positive_net_found", true);
                writer.WriteBoolean("negative_net_found", true);
                writer.WriteNumber("positive_length", 30.2);
                writer.WriteNumber("negative_length", 30.0);
                writer.WriteNumber("length_delta", 0.2);
                writer.WriteNumber("abs_length_delta", 0.2);
                writer.WriteNumber("pair_average_length", 30.1);
                writer.WriteEndObject();
                writer.WriteEndArray();
                writer.WriteStartArray("nets");
                writer.WriteEndArray();
                writer.WriteStartArray("warnings");
                writer.WriteEndArray();
                writer.WriteEndObject();
            };

            ops["route_assist"] = (input, writer) =>
            {
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.route_assist_result");
                writer.WriteString("version", "a0");
                writer.WriteString("source", "live");
                writer.WriteString("document_path", input.GetProperty("document_path").GetString());
                writer.WriteString("action", input.GetProperty("action").GetString());
                writer.WriteBoolean("dry_run", true);
                writer.WriteBoolean("document_modified", false);
                writer.WriteString("units", "mil");
                writer.WriteStartArray("resolved_nets");
                writer.WriteStringValue("USB_DP");
                writer.WriteEndArray();
                writer.WriteNumber("matched_primitive_count", 4);
                writer.WriteNumber("skipped_locked_count", 0);
                writer.WriteString("command_invoked", "PCB:Gloss (Track=True)");
                writer.WritePropertyName("before");
                writer.WriteStartObject();
                writer.WriteNumber("track_count", 4);
                writer.WriteNumber("arc_count", 0);
                writer.WriteNumber("via_count", 0);
                writer.WriteNumber("unrouted_count", 0);
                writer.WriteNumber("total_routed_length", 120.0);
                writer.WriteEndObject();
                writer.WritePropertyName("after");
                writer.WriteStartObject();
                writer.WriteNumber("track_count", 4);
                writer.WriteNumber("arc_count", 0);
                writer.WriteNumber("via_count", 0);
                writer.WriteNumber("unrouted_count", 0);
                writer.WriteNumber("total_routed_length", 120.0);
                writer.WriteEndObject();
                writer.WriteStartArray("notes");
                writer.WriteStringValue("Dry run");
                writer.WriteEndArray();
                writer.WriteStartArray("warnings");
                writer.WriteEndArray();
                writer.WriteEndObject();
            };
        });

        // HTTP API dispatch
        (int ctxStatus, string ctxBody) = await host.PostAsync(
            "get_routing_context",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"units\":\"mm\"}");
        Assert.Equal(200, ctxStatus);
        using (JsonDocument ctxDoc = JsonDocument.Parse(ctxBody))
        {
            Assert.Equal("agent_monkey.routing_context", ctxDoc.RootElement.GetProperty("type").GetString());
            Assert.Equal(1, ctxDoc.RootElement.GetProperty("total_diff_pairs").GetInt32());
        }

        (int assistStatus, string assistBody) = await host.PostAsync(
            "route_assist",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"action\":\"gloss\",\"nets\":[\"USB_DP\"],\"dry_run\":true}");
        Assert.Equal(200, assistStatus);
        using (JsonDocument assistDoc = JsonDocument.Parse(assistBody))
        {
            Assert.Equal("agent_monkey.route_assist_result", assistDoc.RootElement.GetProperty("type").GetString());
            Assert.Equal("PCB:Gloss (Track=True)", assistDoc.RootElement.GetProperty("command_invoked").GetString());
        }

        (int badStatus, string badBody) = await host.PostAsync(
            "route_assist",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"action\":\"active_route\",\"nets\":[\"USB_DP\"]}");
        Assert.Equal(400, badStatus);
        Assert.Equal("invalid_input", TestServer.Code(badBody));

        // MCP tools/call dispatch (positive + schema-rejected negative)
        int startedBeforeBadMcp = host.Invoker.Started;
        (int mcpCtxStatus, string mcpCtxBody) = await SendMcpCall(
            host,
            1,
            "get_routing_context",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"units\":\"mm\"}");
        Assert.Equal(200, mcpCtxStatus);
        using (JsonDocument mcpCtxDoc = JsonDocument.Parse(mcpCtxBody))
        {
            JsonElement res = mcpCtxDoc.RootElement.GetProperty("result");
            Assert.False(res.GetProperty("isError").GetBoolean());
            Assert.Equal("agent_monkey.routing_context", res.GetProperty("structuredContent").GetProperty("type").GetString());
        }

        (int mcpAssistStatus, string mcpAssistBody) = await SendMcpCall(
            host,
            2,
            "route_assist",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"action\":\"gloss\",\"nets\":[\"USB_DP\"],\"dry_run\":true}");
        Assert.Equal(200, mcpAssistStatus);
        using (JsonDocument mcpAssistDoc = JsonDocument.Parse(mcpAssistBody))
        {
            JsonElement res = mcpAssistDoc.RootElement.GetProperty("result");
            Assert.False(res.GetProperty("isError").GetBoolean());
            Assert.Equal("agent_monkey.route_assist_result", res.GetProperty("structuredContent").GetProperty("type").GetString());
        }

        int startedAfterValidMcp = host.Invoker.Started;
        Assert.Equal(startedBeforeBadMcp + 2, startedAfterValidMcp);

        (int mcpBadStatus, string mcpBadBody) = await SendMcpCall(
            host,
            3,
            "route_assist",
            "{\"document_path\":\"C:/work/board.PcbDoc\",\"action\":\"active_route\",\"nets\":[\"USB_DP\"]}");
        Assert.Equal(200, mcpBadStatus);
        using (JsonDocument mcpBadDoc = JsonDocument.Parse(mcpBadBody))
        {
            JsonElement res = mcpBadDoc.RootElement.GetProperty("result");
            Assert.True(res.GetProperty("isError").GetBoolean());
        }

        Assert.Equal(startedAfterValidMcp, host.Invoker.Started);
    }

    private static Task<(int Status, string Body)> SendMcpCall(TestServer host, int id, string toolName, string argumentsJson)
    {
        string body = "{\"jsonrpc\":\"2.0\",\"id\":" + id + ",\"method\":\"tools/call\",\"params\":{\"name\":\"" + toolName + "\",\"arguments\":" + argumentsJson + "}}";
        string request =
            "POST /mcp HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Accept: application/json\r\n" +
            "Content-Type: application/json\r\n" +
            "Authorization: Bearer " + TestServer.Token + "\r\n" +
            "MCP-Protocol-Version: 2025-11-25\r\n" +
            "Content-Length: " + Encoding.UTF8.GetByteCount(body) + "\r\n\r\n" +
            body;
        return host.SendAsync(request);
    }
}
