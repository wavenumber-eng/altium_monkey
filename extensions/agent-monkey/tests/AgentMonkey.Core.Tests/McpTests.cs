using System;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading.Tasks;
using AgentMonkey.Core.Mcp;
using AgentMonkey.Core.Operations;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class McpTests
{
    private const string Version = McpEndpoint.ProtocolVersion;

    private static string Meta(string version = Version) =>
        "\"_meta\":{\"io.modelcontextprotocol/protocolVersion\":\"" + version + "\"," +
        "\"io.modelcontextprotocol/clientInfo\":{\"name\":\"test\",\"version\":\"1\"}," +
        "\"io.modelcontextprotocol/clientCapabilities\":{}}";

    private static string Request(string method, string extraParams = "", object? id = null) =>
        "{\"jsonrpc\":\"2.0\",\"id\":" + JsonSerializer.Serialize(id ?? 1) + ",\"method\":\"" + method + "\",\"params\":{" +
        (extraParams.Length > 0 ? extraParams + "," : string.Empty) + Meta() + "}}";

    private static string CallTool(string name, string arguments = "{}") =>
        Request("tools/call", "\"name\":\"" + name + "\",\"arguments\":" + arguments);

    private static Task<(int Status, string Body)> Send(
        TestServer host,
        string body,
        string? method = null,
        string? name = null,
        string? version = Version,
        string? token = TestServer.Token,
        string httpMethod = "POST")
    {
        if (method is null && body.Length > 0)
        {
            using JsonDocument document = JsonDocument.Parse(body);
            if (document.RootElement.ValueKind == JsonValueKind.Object && document.RootElement.TryGetProperty("method", out JsonElement value))
            {
                method = value.GetString();
            }
        }

        var headers = new StringBuilder();
        headers.Append(httpMethod).Append(" /mcp HTTP/1.1\r\nHost: 127.0.0.1:").Append(host.Port).Append("\r\n");
        headers.Append("Accept: application/json, text/event-stream\r\nContent-Type: application/json\r\n");
        if (token is not null)
        {
            headers.Append("Authorization: Bearer ").Append(token).Append("\r\n");
        }

        if (version is not null)
        {
            headers.Append("MCP-Protocol-Version: ").Append(version).Append("\r\n");
        }

        if (method is not null)
        {
            headers.Append("Mcp-Method: ").Append(method).Append("\r\n");
        }

        if (name is not null)
        {
            headers.Append("Mcp-Name: ").Append(name).Append("\r\n");
        }

        headers.Append("Content-Length: ").Append(Encoding.UTF8.GetByteCount(body)).Append("\r\n\r\n").Append(body);
        return host.SendAsync(headers.ToString());
    }

    private static JsonElement Result(string body)
    {
        using JsonDocument document = JsonDocument.Parse(body);
        Assert.Equal("2.0", document.RootElement.GetProperty("jsonrpc").GetString());
        JsonElement result = document.RootElement.GetProperty("result").Clone();
        Assert.Equal("complete", result.GetProperty("resultType").GetString());
        Assert.Equal("agent-monkey", result.GetProperty("_meta").GetProperty("io.modelcontextprotocol/serverInfo").GetProperty("name").GetString());
        return result;
    }

    private static int ErrorCode(string body)
    {
        using JsonDocument document = JsonDocument.Parse(body);
        return document.RootElement.GetProperty("error").GetProperty("code").GetInt32();
    }

    [Fact]
    public async Task Discover_names_the_one_supported_version_and_the_tools_capability()
    {
        using var host = new TestServer();
        (int status, string body) = await Send(host, Request("server/discover", id: "discover-1"));

        Assert.Equal(200, status);
        Assert.Contains("\"id\":\"discover-1\"", body, StringComparison.Ordinal);
        JsonElement result = Result(body);
        Assert.Equal(new[] { Version }, result.GetProperty("supportedVersions").EnumerateArray().Select(item => item.GetString()));
        Assert.Equal(JsonValueKind.Object, result.GetProperty("capabilities").GetProperty("tools").ValueKind);
        Assert.False(result.GetProperty("capabilities").TryGetProperty("resources", out _));
        Assert.True(result.GetProperty("ttlMs").GetInt32() >= 0);
        Assert.Equal("private", result.GetProperty("cacheScope").GetString());
        Assert.Equal("2026.11.13.0", result.GetProperty("_meta").GetProperty("io.modelcontextprotocol/serverInfo").GetProperty("version").GetString());
        Assert.Equal(0, host.Invoker.Started);
    }

    [Fact]
    public async Task Tools_list_is_the_generated_list_in_a_fixed_order()
    {
        using var host = new TestServer();
        (int status, string body) = await Send(host, Request("tools/list"));

        Assert.Equal(200, status);
        JsonElement tools = Result(body).GetProperty("tools");
        Assert.Equal(
            new[] { "add_document", "annotate_schematics", "browse_cloud_workspace", "capture_view", "close_documents", "close_project", "compare_sch_pcb", "compile_project", "create_cloud_component", "create_document", "create_objects", "create_outjob", "create_project", "delete_objects", "download_cloud_item", "evaluate_impedance", "focus_project", "get_agent_guide", "get_bom", "get_cloud_item", "get_harness", "get_layer_stack", "get_multiboard_system", "get_netlist", "get_preferences", "get_project_summary", "get_routing_context", "get_selection", "get_session", "get_unrouted", "get_vcs_status", "get_webview_responses", "link_components", "list_cloud_libraries", "list_installed_libraries", "list_managed_projects", "list_project_documents", "list_projects", "manage_a365_releases", "manage_a365_tasks", "manage_activebom", "manage_cloud_lifecycle", "manage_comments", "manage_design_rules", "manage_drc_options", "manage_installed_libraries", "manage_layer_stack", "manage_managed_project", "manage_multiboard_assembly", "manage_pcb_classes", "manage_project_parameters", "manage_project_variants", "manage_vcs", "open_component_source", "open_document", "open_project", "open_report", "open_webview", "post_message", "query_objects", "refactor_net", "remove_document", "repour_polygons", "resolve_component_source", "review_live_design", "route_assist", "run_drc", "run_outjob", "save_documents", "search_cloud_components", "search_library_components", "show_objects", "sync_cloud_components", "update_objects", "update_pcb", "update_preferences" },
            tools.EnumerateArray().Select(tool => tool.GetProperty("name").GetString()));
        foreach (JsonElement tool in tools.EnumerateArray())
        {
            Assert.False(tool.GetProperty("inputSchema").GetProperty("additionalProperties").GetBoolean());
            JsonElement annotations = tool.GetProperty("annotations");
            Assert.False(annotations.GetProperty("openWorldHint").GetBoolean());
            bool readOnly = annotations.GetProperty("readOnlyHint").GetBoolean();
            string? name = tool.GetProperty("name").GetString();
            bool overwrites = name is "update_objects" or "update_pcb" or "link_components" or "delete_objects" or "annotate_schematics" or "repour_polygons" or "route_assist" or "create_cloud_component" or "manage_a365_tasks" or "manage_activebom" or "manage_cloud_lifecycle" or "manage_comments" or "manage_design_rules" or "manage_drc_options" or "manage_installed_libraries" or "manage_layer_stack" or "manage_managed_project" or "manage_multiboard_assembly" or "manage_pcb_classes" or "manage_project_parameters" or "manage_project_variants" or "manage_vcs" or "refactor_net" or "save_documents" or "sync_cloud_components" or "close_project" or "close_documents" or "remove_document";
            Assert.Equal(readOnly, !annotations.TryGetProperty("destructiveHint", out JsonElement destructive));
            Assert.Equal(overwrites, !readOnly && destructive.GetBoolean());
            Assert.Equal(name == "create_objects", !readOnly && !annotations.GetProperty("idempotentHint").GetBoolean());
            Assert.Equal("object", tool.GetProperty("outputSchema").GetProperty("type").GetString());
        }

        (int again, string second) = await Send(host, Request("tools/list", id: 2));
        Assert.Equal(200, again);
        Assert.Equal(tools.GetRawText(), Result(second).GetProperty("tools").GetRawText());
    }

    [Fact]
    public async Task A_tool_call_returns_structured_content_and_the_same_text()
    {
        using var host = new TestServer();
        (int status, string body) = await Send(host, CallTool("get_session"), name: "get_session");

        Assert.Equal(200, status);
        JsonElement result = Result(body);
        Assert.False(result.GetProperty("isError").GetBoolean());
        JsonElement structured = result.GetProperty("structuredContent");
        Assert.Equal("agent_monkey.session", structured.GetProperty("type").GetString());
        string text = result.GetProperty("content")[0].GetProperty("text").GetString()!;
        using JsonDocument parsed = JsonDocument.Parse(text);
        Assert.Equal("C:/work/board.PrjPcb", parsed.RootElement.GetProperty("focused_project_path").GetString());
    }

    [Fact]
    public async Task Omitted_arguments_mean_no_arguments()
    {
        using var host = new TestServer();
        string body = Request("tools/call", "\"name\":\"get_session\"");
        (int status, string response) = await Send(host, body, name: "get_session");
        Assert.Equal(200, status);
        Assert.False(Result(response).GetProperty("isError").GetBoolean());
    }

    [Theory]
    [InlineData("{\"unexpected\":1}")]
    [InlineData("{\"project_path\":\"\"}")]
    public async Task Invalid_arguments_are_a_tool_error_and_Altium_never_runs(string arguments)
    {
        using var host = new TestServer();
        string tool = arguments.Contains("project_path", StringComparison.Ordinal) ? "open_project" : "get_session";
        (int status, string body) = await Send(host, CallTool(tool, arguments), name: tool);

        Assert.Equal(200, status);
        JsonElement result = Result(body);
        Assert.True(result.GetProperty("isError").GetBoolean());
        Assert.False(result.TryGetProperty("structuredContent", out _));
        Assert.Equal("invalid_input", TestServer.Code(result.GetProperty("content")[0].GetProperty("text").GetString()!));
        Assert.Equal(0, host.Invoker.Started);
    }

    [Fact]
    public async Task Host_refusals_are_tool_errors_the_agent_can_read()
    {
        using var host = new TestServer { Busy = true };
        (int status, string body) = await Send(host, CallTool("get_session"), name: "get_session");

        Assert.Equal(200, status);
        JsonElement result = Result(body);
        Assert.True(result.GetProperty("isError").GetBoolean());
        Assert.Equal("altium_busy", TestServer.Code(result.GetProperty("content")[0].GetProperty("text").GetString()!));
    }

    [Theory]
    [InlineData("host_test_quit")]
    [InlineData("health")]
    [InlineData("no_such_tool")]
    public async Task Only_generated_tools_can_be_called(string name)
    {
        using var host = new TestServer();
        (int status, string body) = await Send(host, CallTool(name), name: name);
        Assert.Equal(200, status);
        Assert.Equal(McpEndpoint.InvalidParams, ErrorCode(body));
        Assert.Contains("Unknown tool", body, StringComparison.Ordinal);
        Assert.Equal(0, host.Invoker.Started);
    }

    [Fact]
    public async Task Mcp_name_must_match_the_tool_and_may_be_base64()
    {
        using var host = new TestServer();
        (int missing, string missingBody) = await Send(host, CallTool("get_session"));
        Assert.Equal(400, missing);
        Assert.Equal(McpEndpoint.HeaderMismatch, ErrorCode(missingBody));

        (int wrong, string wrongBody) = await Send(host, CallTool("get_session"), name: "list_projects");
        Assert.Equal(400, wrong);
        Assert.Equal(McpEndpoint.HeaderMismatch, ErrorCode(wrongBody));

        string encoded = "=?base64?" + Convert.ToBase64String(Encoding.UTF8.GetBytes("get_session")) + "?=";
        (int ok, _) = await Send(host, CallTool("get_session"), name: encoded);
        Assert.Equal(200, ok);
        Assert.Equal(1, host.Invoker.Started);
    }

    [Theory]
    [InlineData(null, "tools/list")]
    [InlineData(Version, null)]
    [InlineData(Version, "tools/call")]
    [InlineData("2025-11-25", "tools/list")]
    public async Task Request_headers_must_be_present_and_match_the_body(string? version, string? method)
    {
        using var host = new TestServer();
        string body = Request("tools/list");
        var send = method is null
            ? SendWithoutMethodHeader(host, body, version)
            : Send(host, body, method: method, version: version);
        (int status, string response) = await send;
        Assert.Equal(400, status);
        Assert.Equal(McpEndpoint.HeaderMismatch, ErrorCode(response));
    }

    private static Task<(int Status, string Body)> SendWithoutMethodHeader(TestServer host, string body, string? version) =>
        host.SendAsync(
            "POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nAuthorization: Bearer " + TestServer.Token + "\r\n" +
            (version is null ? string.Empty : "MCP-Protocol-Version: " + version + "\r\n") +
            "Content-Length: " + Encoding.UTF8.GetByteCount(body) + "\r\n\r\n" + body);

    [Fact]
    public async Task Another_protocol_version_is_refused_with_the_supported_list()
    {
        using var host = new TestServer();
        string body = "{\"jsonrpc\":\"2.0\",\"id\":7,\"method\":\"tools/list\",\"params\":{" + Meta("2027-01-01") + "}}";
        (int status, string response) = await Send(host, body, version: "2027-01-01");

        Assert.Equal(400, status);
        using JsonDocument document = JsonDocument.Parse(response);
        JsonElement error = document.RootElement.GetProperty("error");
        Assert.Equal(McpEndpoint.UnsupportedProtocolVersion, error.GetProperty("code").GetInt32());
        Assert.Equal(Version, error.GetProperty("data").GetProperty("supported")[0].GetString());
        Assert.Equal("2027-01-01", error.GetProperty("data").GetProperty("requested").GetString());
        Assert.Equal(7, document.RootElement.GetProperty("id").GetInt32());
    }

    private static string Initialize(string version) =>
        "{\"jsonrpc\":\"2.0\",\"id\":0,\"method\":\"initialize\",\"params\":{\"protocolVersion\":\"" + version +
        "\",\"capabilities\":{\"elicitation\":{}},\"clientInfo\":{\"name\":\"codex-mcp-client\",\"version\":\"0.167.0\"}}}";

    private static Task<(int Status, string Body)> SendLegacy(TestServer host, string body, string version = "2025-06-18", string? token = TestServer.Token) =>
        host.SendAsync(
            "POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nAccept: text/event-stream, application/json\r\nContent-Type: application/json\r\n" +
            (token is null ? string.Empty : "Authorization: Bearer " + token + "\r\n") +
            (body.Contains("\"initialize\"", StringComparison.Ordinal) ? string.Empty : "MCP-Protocol-Version: " + version + "\r\n") +
            "Content-Length: " + Encoding.UTF8.GetByteCount(body) + "\r\n\r\n" + body);

    private static JsonElement LegacyResult(string body)
    {
        using JsonDocument document = JsonDocument.Parse(body);
        JsonElement result = document.RootElement.GetProperty("result").Clone();
        Assert.False(result.TryGetProperty("resultType", out _));
        Assert.False(result.TryGetProperty("_meta", out _));
        return result;
    }

    [Theory]
    [InlineData("2025-03-26", "2025-03-26")]
    [InlineData("2025-06-18", "2025-06-18")]
    [InlineData("2025-11-25", "2025-11-25")]
    [InlineData("2024-11-05", "2025-11-25")]
    public async Task Legacy_initialize_negotiates_an_initialization_based_version(string requested, string chosen)
    {
        using var host = new TestServer();
        (int status, string body) = await SendLegacy(host, Initialize(requested));

        Assert.Equal(200, status);
        JsonElement result = LegacyResult(body);
        Assert.Equal(chosen, result.GetProperty("protocolVersion").GetString());
        Assert.Equal(JsonValueKind.Object, result.GetProperty("capabilities").GetProperty("tools").ValueKind);
        Assert.Equal("agent-monkey", result.GetProperty("serverInfo").GetProperty("name").GetString());
        Assert.False(body.Contains("Mcp-Session-Id", StringComparison.OrdinalIgnoreCase));
    }

    [Fact]
    public async Task Legacy_clients_list_and_call_tools_after_initialize()
    {
        using var host = new TestServer();
        (int notified, _) = await SendLegacy(host, "{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}");
        Assert.Equal(202, notified);

        (int listed, string list) = await SendLegacy(host, "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\",\"params\":{}}");
        Assert.Equal(200, listed);
        JsonElement tools = LegacyResult(list).GetProperty("tools");
        Assert.Equal(76, tools.GetArrayLength());

        (int called, string call) = await SendLegacy(host, "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"get_session\",\"arguments\":{}}}");
        Assert.Equal(200, called);
        JsonElement result = LegacyResult(call);
        Assert.False(result.GetProperty("isError").GetBoolean());
        Assert.Equal("agent_monkey.session", result.GetProperty("structuredContent").GetProperty("type").GetString());

        (int pinged, string ping) = await SendLegacy(host, "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"ping\"}");
        Assert.Equal(200, pinged);
        Assert.Empty(LegacyResult(ping).EnumerateObject());
    }

    [Fact]
    public async Task Legacy_errors_stay_in_a_200_response()
    {
        using var host = new TestServer();
        (int status, string body) = await SendLegacy(host, "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"resources/list\",\"params\":{}}");
        Assert.Equal(200, status);
        Assert.Equal(McpEndpoint.MethodNotFound, ErrorCode(body));

        (int unknown, string tool) = await SendLegacy(host, "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"host_test_quit\"}}");
        Assert.Equal(200, unknown);
        Assert.Equal(McpEndpoint.InvalidParams, ErrorCode(tool));
        Assert.Equal(0, host.Invoker.Started);
    }

    [Fact]
    public async Task Legacy_requests_need_the_token_too()
    {
        using var host = new TestServer();
        (int status, _) = await SendLegacy(host, Initialize("2025-06-18"), token: null);
        Assert.Equal(401, status);
    }

    [Fact]
    public async Task Headerless_2025_03_26_legacy_requests_are_served()
    {
        using var host = new TestServer();
        string listBody = "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\",\"params\":{}}";
        (int listed, string list) = await host.SendAsync(
            "POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nAccept: application/json, text/event-stream\r\nContent-Type: application/json\r\n" +
            "Authorization: Bearer " + TestServer.Token + "\r\nContent-Length: " + Encoding.UTF8.GetByteCount(listBody) + "\r\n\r\n" + listBody);
        Assert.Equal(200, listed);
        Assert.Equal(76, LegacyResult(list).GetProperty("tools").GetArrayLength());

        string callBody = "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"get_session\",\"arguments\":{}}}";
        (int called, string call) = await host.SendAsync(
            "POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nAccept: application/json, text/event-stream\r\nContent-Type: application/json\r\n" +
            "Authorization: Bearer " + TestServer.Token + "\r\nContent-Length: " + Encoding.UTF8.GetByteCount(callBody) + "\r\n\r\n" + callBody);
        Assert.Equal(200, called);
        Assert.False(LegacyResult(call).GetProperty("isError").GetBoolean());
    }

    [Fact]
    public async Task Antigravity_2026_07_28_meta_extensions_and_roots_notifications_work()
    {
        using var host = new TestServer();
        (int notified, string notifyBody) = await Send(
            host,
            "{\"jsonrpc\":\"2.0\",\"method\":\"notifications/roots/list_changed\",\"params\":{}}",
            method: "notifications/roots/list_changed");
        Assert.Equal(202, notified);
        Assert.Equal(string.Empty, notifyBody);

        string callBody =
            "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"get_session\",\"arguments\":{}," +
            "\"_meta\":{\"antigravity.google/conversation_id\":\"conv-1\",\"io.modelcontextprotocol/protocolVersion\":\"" + Version + "\"," +
            "\"io.modelcontextprotocol/clientInfo\":{\"name\":\"antigravity-client\",\"version\":\"v1.0.0\"}," +
            "\"io.modelcontextprotocol/clientCapabilities\":{\"roots\":{\"listChanged\":true}}}}}";
        (int status, string response) = await Send(host, callBody, method: "tools/call", name: "get_session");
        Assert.Equal(200, status);
        Assert.False(Result(response).GetProperty("isError").GetBoolean());
    }

    [Fact]
    public async Task An_unknown_legacy_version_header_is_not_served()
    {
        using var host = new TestServer();
        (int status, string body) = await SendLegacy(host, "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}", version: "2024-11-05");
        Assert.Equal(400, status);
        Assert.Equal(McpEndpoint.HeaderMismatch, ErrorCode(body));
    }

    [Theory]
    [InlineData("io.modelcontextprotocol/protocolVersion")]
    [InlineData("io.modelcontextprotocol/clientCapabilities")]
    public async Task Required_meta_fields_are_enforced(string missing)
    {
        using var host = new TestServer();
        string meta = Meta();
        int start = meta.IndexOf("\"" + missing + "\"", StringComparison.Ordinal);
        string trimmed = missing.EndsWith("protocolVersion", StringComparison.Ordinal)
            ? meta.Remove(start, ("\"" + missing + "\":\"" + Version + "\",").Length)
            : meta.Remove(start - 1, (",\"" + missing + "\":{}").Length);
        string body = "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\",\"params\":{" + trimmed + "}}";
        (int status, string response) = await Send(host, body);
        Assert.Equal(400, status);
        Assert.Equal(McpEndpoint.InvalidParams, ErrorCode(response));
    }

    [Theory]
    [InlineData("subscriptions/listen")]
    [InlineData("resources/list")]
    [InlineData("prompts/list")]
    public async Task Unknown_methods_are_method_not_found(string method)
    {
        using var host = new TestServer();
        (int status, string body) = await Send(host, Request(method));
        Assert.Equal(404, status);
        Assert.Equal(McpEndpoint.MethodNotFound, ErrorCode(body));
    }

    [Theory]
    [InlineData("", McpEndpoint.ParseError)]
    [InlineData("{", McpEndpoint.ParseError)]
    [InlineData("{\"jsonrpc\":\"2.0\",\"id\":1,\"id\":2,\"method\":\"tools/list\"}", McpEndpoint.ParseError)]
    [InlineData("[{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}]", McpEndpoint.InvalidRequest)]
    [InlineData("{\"jsonrpc\":\"1.0\",\"id\":1,\"method\":\"tools/list\"}", McpEndpoint.InvalidRequest)]
    [InlineData("{\"jsonrpc\":\"2.0\",\"id\":null,\"method\":\"tools/list\"}", McpEndpoint.InvalidRequest)]
    [InlineData("{\"jsonrpc\":\"2.0\",\"id\":1.5,\"method\":\"tools/list\"}", McpEndpoint.InvalidRequest)]
    [InlineData("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\",\"params\":[]}", McpEndpoint.InvalidRequest)]
    public async Task Malformed_messages_are_refused(string body, int code)
    {
        using var host = new TestServer();
        (int status, string response) = await Send(host, body, method: "tools/list");
        Assert.Equal(400, status);
        Assert.Equal(code, ErrorCode(response));
    }

    [Fact]
    public async Task Notifications_are_accepted_without_a_body()
    {
        using var host = new TestServer();
        (int status, string body) = await Send(host, "{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}");
        Assert.Equal(202, status);
        Assert.Equal(string.Empty, body);
    }

    [Theory]
    [InlineData("GET")]
    [InlineData("DELETE")]
    public async Task Only_post_is_served(string httpMethod)
    {
        using var host = new TestServer();
        (int status, _) = await Send(host, string.Empty, method: "tools/list", httpMethod: httpMethod);
        Assert.Equal(405, status);
    }

    [Fact]
    public async Task Mcp_needs_the_token()
    {
        using var host = new TestServer();
        (int status, string body) = await Send(host, CallTool("get_session"), name: "get_session", token: "wrong");
        Assert.Equal(401, status);
        Assert.Equal("unauthorized", TestServer.Code(body));
        Assert.Equal(0, host.Invoker.Started);
    }

    [Fact]
    public async Task Browser_origins_are_refused()
    {
        using var host = new TestServer();
        string body = Request("tools/list");
        (int status, _) = await host.SendAsync(
            "POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nOrigin: http://evil.example\r\nAuthorization: Bearer " + TestServer.Token +
            "\r\nMCP-Protocol-Version: " + Version + "\r\nMcp-Method: tools/list\r\nContent-Length: " + Encoding.UTF8.GetByteCount(body) + "\r\n\r\n" + body);
        Assert.Equal(403, status);
    }

    [Fact]
    public void Header_values_decode_only_the_base64_sentinel_form()
    {
        Assert.Equal("plain", McpEndpoint.DecodeHeaderValue("plain"));
        Assert.Equal("Hello, 世界", McpEndpoint.DecodeHeaderValue("=?base64?SGVsbG8sIOS4lueVjA==?="));
        Assert.Null(McpEndpoint.DecodeHeaderValue("=?base64?not base64!?="));
        Assert.Null(McpEndpoint.DecodeHeaderValue(null));
    }

    [Fact]
    public async Task Capture_view_returns_mcp_image_content_block()
    {
        const string sampleBase64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
        using var host = new TestServer(configure: ops =>
        {
            ops["capture_view"] = (_, writer) =>
            {
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.capture_result");
                writer.WriteString("version", "a0");
                writer.WriteString("source", "live");
                writer.WriteString("document_path", "C:\\Demo\\Board.PcbDoc");
                writer.WriteString("document_kind", "board");
                writer.WriteString("capture_method", "vector_render");
                writer.WriteString("mime_type", "image/png");
                writer.WriteNumber("width", 1);
                writer.WriteNumber("height", 1);
                writer.WriteNumber("bytes", 68);
                writer.WriteString("image_base64", sampleBase64);
                writer.WriteStartArray("warnings");
                writer.WriteEndArray();
                writer.WriteEndObject();
            };
        });
        (int status, string body) = await Send(
            host,
            CallTool("capture_view", "{\"document_path\":\"C:\\\\Demo\\\\Board.PcbDoc\"}"),
            name: "capture_view");
        Assert.Equal(200, status);
        JsonElement result = Result(body);
        Assert.False(result.GetProperty("isError").GetBoolean());
        JsonElement content = result.GetProperty("content");
        Assert.Equal(2, content.GetArrayLength());
        Assert.Equal("image", content[0].GetProperty("type").GetString());
        Assert.Equal("image/png", content[0].GetProperty("mimeType").GetString());
        Assert.Equal(sampleBase64, content[0].GetProperty("data").GetString());
        Assert.Equal("text", content[1].GetProperty("type").GetString());
        Assert.DoesNotContain(sampleBase64, content[1].GetProperty("text").GetString()!);
        Assert.False(result.GetProperty("structuredContent").TryGetProperty("image_base64", out _));
    }

    [Fact]
    public async Task Manage_layer_stack_render_diagram_returns_mcp_image_content_block()
    {
        const string sampleBase64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
        using var host = new TestServer(configure: ops =>
        {
            ops["manage_layer_stack"] = (_, writer) =>
            {
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.layer_stack_manage_result");
                writer.WriteString("version", "a0");
                writer.WriteString("source", "live");
                writer.WriteString("document_path", "C:\\Demo\\Board.PcbDoc");
                writer.WriteString("action", "render_diagram");
                writer.WriteString("units", "mm");
                writer.WriteBoolean("dry_run", false);
                writer.WriteBoolean("applied", false);
                writer.WriteBoolean("document_modified", false);
                writer.WriteString("mime_type", "image/png");
                writer.WriteString("image_base64", sampleBase64);
                writer.WriteNumber("image_width", 640);
                writer.WriteNumber("image_height", 420);
                writer.WriteNumber("image_bytes", 68);
                writer.WriteStartArray("notes");
                writer.WriteStringValue("Rendered diagram.");
                writer.WriteEndArray();
                writer.WriteStartArray("warnings");
                writer.WriteEndArray();
                writer.WriteEndObject();
            };
        });

        string args = "{\"document_path\":\"C:\\\\Demo\\\\Board.PcbDoc\",\"action\":\"render_diagram\",\"diagram_kind\":\"board_stackup\",\"units\":\"mm\"}";
        (int status, string body) = await Send(host, CallTool("manage_layer_stack", args), name: "manage_layer_stack");
        Assert.Equal(200, status);
        JsonElement result = Result(body);
        Assert.False(result.GetProperty("isError").GetBoolean());
        JsonElement content = result.GetProperty("content");
        Assert.Equal(2, content.GetArrayLength());
        Assert.Equal("image", content[0].GetProperty("type").GetString());
        Assert.Equal("image/png", content[0].GetProperty("mimeType").GetString());
        Assert.Equal(sampleBase64, content[0].GetProperty("data").GetString());
        Assert.Equal("text", content[1].GetProperty("type").GetString());
        Assert.DoesNotContain(sampleBase64, content[1].GetProperty("text").GetString()!);
        Assert.False(result.GetProperty("structuredContent").TryGetProperty("image_base64", out _));
        Assert.Equal(640, result.GetProperty("structuredContent").GetProperty("image_width").GetInt32());

        // Also verify HTTP returns the full JSON including image_base64.
        (int httpStatus, string httpBody) = await host.PostAsync("manage_layer_stack", args);
        Assert.Equal(200, httpStatus);
        using JsonDocument httpDoc = JsonDocument.Parse(httpBody);
        Assert.Equal(sampleBase64, httpDoc.RootElement.GetProperty("image_base64").GetString());
    }

    [Fact]
    public async Task Manage_layer_stack_non_image_action_returns_single_text_content_block()
    {
        using var host = new TestServer(configure: ops =>
        {
            ops["manage_layer_stack"] = (_, writer) =>
            {
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.layer_stack_manage_result");
                writer.WriteString("version", "a0");
                writer.WriteString("source", "live");
                writer.WriteString("document_path", "C:\\Demo\\Board.PcbDoc");
                writer.WriteString("action", "compute_impedance");
                writer.WriteString("units", "mm");
                writer.WriteBoolean("dry_run", false);
                writer.WriteBoolean("applied", true);
                writer.WriteBoolean("document_modified", true);
                writer.WriteStartArray("notes");
                writer.WriteStringValue("Recomputed profiles.");
                writer.WriteEndArray();
                writer.WriteStartArray("warnings");
                writer.WriteEndArray();
                writer.WriteEndObject();
            };
        });

        string args = "{\"document_path\":\"C:\\\\Demo\\\\Board.PcbDoc\",\"action\":\"compute_impedance\"}";
        (int status, string body) = await Send(host, CallTool("manage_layer_stack", args), name: "manage_layer_stack");
        Assert.Equal(200, status);
        JsonElement result = Result(body);
        Assert.False(result.GetProperty("isError").GetBoolean());
        JsonElement content = result.GetProperty("content");
        Assert.Equal(1, content.GetArrayLength());
        Assert.Equal("text", content[0].GetProperty("type").GetString());
    }

    [Fact]
    public async Task Evaluate_impedance_works_over_http_and_mcp()
    {
        using var host = new TestServer(configure: ops =>
        {
            ops["evaluate_impedance"] = (_, writer) =>
            {
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.impedance_evaluation");
                writer.WriteString("version", "a0");
                writer.WriteString("source", "live");
                writer.WriteString("units", "mm");
                writer.WriteString("mode", "forward");
                writer.WriteBoolean("supported", true);
                writer.WriteString("topology", "Edge-Coupled Differential Coated Microstrip");
                writer.WritePropertyName("solved");
                writer.WriteStartObject();
                writer.WriteNumber("trace_width", 0.15);
                writer.WriteNumber("diff_pair_gap", 0.127);
                writer.WriteNumber("etch_factor", 0);
                writer.WriteNumber("z_ohm", 90.02);
                writer.WriteNumber("z_diff_ohm", 90.02);
                writer.WriteNumber("z_common_ohm", 27.5);
                writer.WriteNumber("ze_ohm", 55.0);
                writer.WriteNumber("zo_ohm", 45.01);
                writer.WriteNumber("propagation_delay_ns_per_m", 6.12);
                writer.WriteNumber("propagation_speed_m_per_s", 163398692.81);
                writer.WriteNumber("inductance_nh_per_m", 550.9);
                writer.WriteNumber("capacitance_pf_per_m", 68.0);
                writer.WriteEndObject();
                writer.WriteStartArray("effective_stackup");
                writer.WriteEndArray();
                writer.WritePropertyName("effective_roughness");
                writer.WriteStartObject();
                writer.WriteString("model", "NONE");
                writer.WriteEndObject();
                writer.WriteStartArray("warnings");
                writer.WriteEndArray();
                writer.WriteEndObject();
            };
        });

        string args = "{\"mode\":\"forward\",\"units\":\"mm\",\"layer\":\"TOP\",\"is_diff_pair\":true,\"trace_width\":0.15,\"diff_pair_gap\":0.127,\"custom_stackup\":[{\"kind\":\"signal\",\"name\":\"TOP\",\"thickness\":0.035},{\"kind\":\"dielectric\",\"name\":\"Prepreg\",\"thickness\":0.1,\"dielectric_constant\":4.2},{\"kind\":\"plane\",\"name\":\"GND\",\"thickness\":0.035}]}";
        (int mcpStatus, string mcpBody) = await Send(host, CallTool("evaluate_impedance", args), name: "evaluate_impedance");
        Assert.Equal(200, mcpStatus);
        JsonElement res = Result(mcpBody);
        Assert.False(res.GetProperty("isError").GetBoolean());
        Assert.Equal(90.02, res.GetProperty("structuredContent").GetProperty("solved").GetProperty("z_diff_ohm").GetDouble());

        (int httpStatus, string httpBody) = await host.PostAsync("evaluate_impedance", args);
        Assert.Equal(200, httpStatus);
        using JsonDocument httpDoc = JsonDocument.Parse(httpBody);
        Assert.Equal(90.02, httpDoc.RootElement.GetProperty("solved").GetProperty("z_ohm").GetDouble());
    }
}
