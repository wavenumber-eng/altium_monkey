using System;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.Json;
using AgentMonkey.Core.Operations;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class OperationTests
{
    [Fact]
    public async Task An_operation_returns_its_validated_result()
    {
        using var host = new TestServer();
        (int status, string body) = await host.PostAsync("get_session", "{}");

        Assert.Equal(200, status);
        JsonElement session = ContractJson.Read<Session>(Encoding.UTF8.GetBytes(body));
        Assert.Equal("C:/work/board.PrjPcb", session.GetProperty("focused_project_path").GetString());
    }

    [Fact]
    public async Task An_empty_body_means_no_arguments()
    {
        using var host = new TestServer();
        (int status, _) = await host.PostAsync("get_session", string.Empty);
        Assert.Equal(200, status);
    }

    [Theory]
    [InlineData(null)]
    [InlineData("wrong")]
    [InlineData(TestServer.Token + "0")]
    public async Task Operations_need_the_token(string? token)
    {
        using var host = new TestServer();
        (int status, string body) = await host.PostAsync("get_session", "{}", token);
        Assert.Equal(401, status);
        Assert.Equal("unauthorized", TestServer.Code(body));
        Assert.Equal(0, host.Invoker.Started);
    }

    [Fact]
    public async Task Without_an_installed_token_every_operation_is_refused()
    {
        using var host = new TestServer { CurrentToken = null };
        (int status, string body) = await host.PostAsync("get_session", "{}");
        Assert.Equal(401, status);
        Assert.Contains("install.ps1", body, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData("{\"unexpected\":1}")]
    [InlineData("[]")]
    [InlineData("{\"project_path\":\"\"}")]
    [InlineData("{\"project_path\":\"a\",\"project_path\":\"b\"}")]
    public async Task Invalid_input_is_refused_before_Altium_runs(string body)
    {
        using var host = new TestServer();
        string operation = body.Contains("project_path", StringComparison.Ordinal) ? "open_project" : "get_session";
        (int status, string response) = await host.PostAsync(operation, body);
        Assert.Equal(400, status);
        Assert.Equal("invalid_input", TestServer.Code(response));
        Assert.Equal(0, host.Invoker.Started);
    }

    [Fact]
    public async Task Object_query_limits_are_enforced_by_the_contract()
    {
        using var host = new TestServer();
        (int status, _) = await host.PostAsync("query_objects", "{\"document_path\":\"a.SchDoc\",\"limit\":501}");
        Assert.Equal(400, status);
        (int kinds, _) = await host.PostAsync("query_objects", "{\"document_path\":\"a.SchDoc\",\"filter\":{\"kinds\":[\"no_such_kind\"]}}");
        Assert.Equal(400, kinds);
        (int unknown, _) = await host.PostAsync("query_objects", "{\"document_path\":\"a.SchDoc\",\"filter\":{\"colour\":\"red\"}}");
        Assert.Equal(400, unknown);
        (int units, _) = await host.PostAsync("query_objects", "{\"document_path\":\"a.SchDoc\",\"units\":\"inch\"}");
        Assert.Equal(400, units);
        Assert.Equal(0, host.Invoker.Started);
    }

    [Fact]
    public async Task Operation_errors_keep_their_status_and_code()
    {
        using var host = new TestServer();
        (int status, string body) = await host.PostAsync("list_projects", "{}");
        Assert.Equal(404, status);
        Assert.Equal("document_not_found", TestServer.Code(body));
    }

    [Fact]
    public async Task A_result_that_breaks_its_contract_is_not_sent()
    {
        using var host = new TestServer(configure: operations =>
            operations["list_projects"] = (_, writer) =>
            {
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.project_list");
                writer.WriteEndObject();
            });
        (int status, string body) = await host.PostAsync("list_projects", "{}");
        Assert.Equal(500, status);
        Assert.Equal("contract_violation", TestServer.Code(body));
    }

    [Fact]
    public async Task Unexpected_exceptions_become_internal_errors()
    {
        using var host = new TestServer(configure: operations =>
            operations["list_projects"] = (_, _) => throw new InvalidCastException("COM went away"));
        (int status, string body) = await host.PostAsync("list_projects", "{}");
        Assert.Equal(500, status);
        Assert.Equal("internal_error", TestServer.Code(body));
        Assert.Contains("COM went away", body, StringComparison.Ordinal);
    }

    [Fact]
    public async Task A_busy_host_refuses_queued_work()
    {
        using var host = new TestServer { Busy = true };
        (int status, string body) = await host.PostAsync("get_session", "{}");
        Assert.Equal(503, status);
        Assert.Equal("altium_busy", TestServer.Code(body));
    }

    [Fact]
    public async Task A_stuck_UI_thread_times_out_and_abandoned_work_never_runs()
    {
        int ran = 0;
        using var host = new TestServer(TimeSpan.FromMilliseconds(200), operations =>
            operations["list_projects"] = (_, writer) =>
            {
                Interlocked.Increment(ref ran);
                writer.WriteStartObject();
                writer.WriteEndObject();
            });
        host.Invoker.Hold();
        (int status, string body) = await host.PostAsync("list_projects", "{}");
        Assert.Equal(504, status);
        Assert.Equal("altium_timeout", TestServer.Code(body));

        host.Invoker.Release();
        await Task.Delay(200);
        Assert.Equal(0, Volatile.Read(ref ran));
    }

    [Fact]
    public async Task Started_work_may_run_past_the_start_limit()
    {
        using var host = new TestServer(TimeSpan.FromMilliseconds(200), operations =>
            operations["get_session"] = (_, writer) =>
            {
                Thread.Sleep(600);
                TestServer.WriteSession(writer, "C:/work/board.PrjPcb");
            });
        (int status, string body) = await host.PostAsync("get_session", "{}");
        Assert.True(status == 200, body);
    }

    [Fact]
    public async Task Started_work_that_runs_too_long_is_reported_and_its_result_discarded()
    {
        using var finish = new ManualResetEventSlim(false);
        using var host = new TestServer(TimeSpan.FromSeconds(5), operations =>
            operations["list_projects"] = (_, writer) =>
            {
                finish.Wait(TimeSpan.FromSeconds(10));
                writer.WriteStartObject();
                writer.WriteEndObject();
            }, runTimeout: TimeSpan.FromMilliseconds(300));
        (int status, string body) = await host.PostAsync("list_projects", "{}");
        finish.Set();
        Assert.Equal(504, status);
        Assert.Equal("altium_timeout", TestServer.Code(body));
        Assert.Contains("still working", body, StringComparison.Ordinal);
    }

    [Fact]
    public async Task The_queue_is_bounded()
    {
        var invoker = new FakeUiInvoker();
        var queue = new UiWorkQueue(invoker, () => false, TimeSpan.FromSeconds(5));
        invoker.Hold();
        Task<int>[] waiting = Enumerable.Range(0, UiWorkQueue.MaximumPending).Select(i => queue.RunAsync(() => i, CancellationToken.None)).ToArray();

        OperationException full = await Assert.ThrowsAsync<OperationException>(() => queue.RunAsync(() => -1, CancellationToken.None));
        Assert.Equal("queue_full", full.Code);

        invoker.Release();
        Assert.Equal(Enumerable.Range(0, UiWorkQueue.MaximumPending), await Task.WhenAll(waiting));
        Assert.Equal(7, await queue.RunAsync(() => 7, CancellationToken.None));
    }

    [Fact]
    public async Task UiWorkQueue_serializes_execution_even_when_invoker_is_concurrent()
    {
        var invoker = new ConcurrentFakeUiInvoker();
        var queue = new UiWorkQueue(invoker, () => false, TimeSpan.FromSeconds(5), TimeSpan.FromSeconds(5), TimeSpan.FromSeconds(5));
        using var firstEntered = new ManualResetEventSlim(false);
        using var releaseFirst = new ManualResetEventSlim(false);
        int active = 0;
        int maxActive = 0;

        Task<int> first = queue.RunAsync(() =>
        {
            int cur = Interlocked.Increment(ref active);
            RecordMax(ref maxActive, cur);
            firstEntered.Set();
            releaseFirst.Wait(TimeSpan.FromSeconds(5));
            Interlocked.Decrement(ref active);
            return 1;
        }, CancellationToken.None);

        Assert.True(firstEntered.Wait(TimeSpan.FromSeconds(5)));

        Task<int> second = queue.RunAsync(() =>
        {
            int cur = Interlocked.Increment(ref active);
            RecordMax(ref maxActive, cur);
            Interlocked.Decrement(ref active);
            return 2;
        }, CancellationToken.None);

        await Task.Delay(100);
        Assert.False(second.IsCompleted, "Second operation must not re-enter while first operation is active.");

        releaseFirst.Set();
        Assert.Equal(1, await first);
        Assert.Equal(2, await second);
        Assert.Equal(1, Volatile.Read(ref maxActive));
    }

    [Fact]
    public async Task UiWorkQueue_allows_waiting_behind_active_operation_longer_than_start_timeout()
    {
        var invoker = new ConcurrentFakeUiInvoker();
        var queue = new UiWorkQueue(
            invoker,
            () => false,
            startTimeout: TimeSpan.FromMilliseconds(200),
            runTimeout: TimeSpan.FromSeconds(5),
            queueWaitTimeout: TimeSpan.FromSeconds(3));
        using var firstEntered = new ManualResetEventSlim(false);

        Task<int> first = queue.RunAsync(() =>
        {
            firstEntered.Set();
            Thread.Sleep(450);
            return 10;
        }, CancellationToken.None);

        Assert.True(firstEntered.Wait(TimeSpan.FromSeconds(2)));
        Task<UiWorkOutcome<int>> second = queue.RunWithTimingAsync(() => 20, CancellationToken.None);

        Assert.Equal(10, await first);
        UiWorkOutcome<int> secondOutcome = await second;
        Assert.Equal(20, secondOutcome.Value);
        Assert.True(secondOutcome.QueueWaitMs >= 200, "Expected recorded queue wait >= 200 ms.");
    }

    [Fact]
    public async Task UiWorkQueue_queue_wait_timeout_and_cancellation_restore_slots_cleanly()
    {
        var invoker = new ConcurrentFakeUiInvoker();
        var queue = new UiWorkQueue(
            invoker,
            () => false,
            startTimeout: TimeSpan.FromSeconds(2),
            runTimeout: TimeSpan.FromSeconds(5),
            queueWaitTimeout: TimeSpan.FromMilliseconds(150));
        using var firstEntered = new ManualResetEventSlim(false);
        using var releaseFirst = new ManualResetEventSlim(false);

        Task<int> first = queue.RunAsync(() =>
        {
            firstEntered.Set();
            releaseFirst.Wait(TimeSpan.FromSeconds(5));
            return 1;
        }, CancellationToken.None);
        Assert.True(firstEntered.Wait(TimeSpan.FromSeconds(2)));

        OperationException timedOut = await Assert.ThrowsAsync<OperationException>(() => queue.RunAsync(() => 2, CancellationToken.None));
        Assert.Equal(504, timedOut.Status);
        Assert.Equal("altium_timeout", timedOut.Code);

        using var cts = new CancellationTokenSource(80);
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => queue.RunAsync(() => 3, cts.Token));

        releaseFirst.Set();
        Assert.Equal(1, await first);
        Assert.Equal(4, await queue.RunAsync(() => 4, CancellationToken.None));
    }

    [Fact]
    public async Task UiWorkQueue_disposes_IDisposable_result_when_caller_times_out()
    {
        var invoker = new ConcurrentFakeUiInvoker();
        var queue = new UiWorkQueue(
            invoker,
            () => false,
            startTimeout: TimeSpan.FromSeconds(2),
            runTimeout: TimeSpan.FromMilliseconds(120),
            queueWaitTimeout: TimeSpan.FromSeconds(2));
        using var finishWork = new ManualResetEventSlim(false);
        using var disposedSignal = new ManualResetEventSlim(false);
        var resource = new DisposableProbe(() => disposedSignal.Set());

        OperationException ex = await Assert.ThrowsAsync<OperationException>(() =>
            queue.RunAsync(() =>
            {
                finishWork.Wait(TimeSpan.FromSeconds(5));
                return resource;
            }, CancellationToken.None));
        Assert.Equal(504, ex.Status);
        Assert.Equal("altium_timeout", ex.Code);

        finishWork.Set();
        Assert.True(disposedSignal.Wait(TimeSpan.FromSeconds(3)), "Abandoned IDisposable result should be disposed when UI task completes.");
        Assert.Equal(1, resource.DisposeCount);
        Assert.Equal(9, await queue.RunAsync(() => 9, CancellationToken.None));
    }

    [Fact]
    public async Task OperationTimingContext_propagates_across_invoker_and_isolates_concurrent_calls()
    {
        var invoker = new ConcurrentFakeUiInvoker();
        var queue = new UiWorkQueue(invoker, () => false);
        var logs = new System.Collections.Concurrent.ConcurrentBag<string>();
        var ops = new System.Collections.Generic.Dictionary<string, HostOperation>(StringComparer.Ordinal)
        {
            ["get_session"] = (_, writer) =>
            {
                OperationTimingContext.AddNote("phase=ok");
                TestServer.WriteSession(writer, "C:/work/board.PrjPcb");
            },
        };
        var runner = new OperationRunner(ops, queue, msg => logs.Add(msg));
        var getSessionOp = AgentMonkey.Core.Generated.GeneratedOperations.All.Single(o => o.Name == "get_session");

        OperationOutcome outcome = await runner.RunAsync(getSessionOp, Encoding.UTF8.GetBytes("{}"), CancellationToken.None);
        Assert.Equal(200, outcome.Status);
        string completion = logs.Single(line => line.Contains("op get_session -> 200", StringComparison.Ordinal));
        Assert.Contains("queue=", completion, StringComparison.Ordinal);
        Assert.Contains("ui=", completion, StringComparison.Ordinal);
        Assert.Contains("phase=ok", completion, StringComparison.Ordinal);
    }

    [Fact]
    public async Task CaptureViewInput_rejects_null_object_ids_RunDrcInput_and_Session_contracts_validate()
    {
        using var host = new TestServer(configure: operations =>
        {
            operations["run_drc"] = (_, writer) =>
            {
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.drc_result");
                writer.WriteString("version", "a0");
                writer.WriteString("source", "live");
                writer.WriteString("document_path", "C:\\a.PcbDoc");
                writer.WriteString("units", "mm");
                writer.WriteNumber("total_violations", 0);
                writer.WriteNumber("returned", 0);
                writer.WriteBoolean("truncated", false);
                writer.WriteStartArray("violations");
                writer.WriteEndArray();
                writer.WriteStartArray("warnings");
                writer.WriteEndArray();
                writer.WriteEndObject();
            };
            operations["get_session"] = (_, writer) =>
            {
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.session");
                writer.WriteString("version", "a0");
                writer.WriteString("source", "live");
                writer.WriteString("extension_version", "2026.12.12.0");
                writer.WriteString("host_version", "26.12.2.8");
                writer.WriteNumber("process_id", 4242);
                writer.WriteString("focused_project_path", "C:/work/board.PrjPcb");
                writer.WriteString("current_document_path", "C:/work/board.PcbDoc");
                writer.WriteString("current_document_kind", "PCB");
                writer.WriteNumber("open_project_count", 1);
                writer.WriteBoolean("on_current_virtual_desktop", false);
                writer.WriteEndObject();
            };
        });

        (int badStatus, string badBody) = await host.PostAsync("capture_view", "{\"document_path\":\"C:\\\\a.PcbDoc\",\"object_ids\":null}");
        Assert.Equal(400, badStatus);
        Assert.Equal("invalid_input", TestServer.Code(badBody));

        (int drcStatus, string drcBody) = await host.PostAsync("run_drc", "{\"document_path\":\"C:\\\\a.PcbDoc\",\"defer_if_hidden_desktop\":true}");
        Assert.Equal(200, drcStatus);
        Assert.Contains("agent_monkey.drc_result", drcBody, StringComparison.Ordinal);

        (int sessStatus, string sessBody) = await host.PostAsync("get_session", "{}");
        Assert.Equal(200, sessStatus);
        Assert.Contains("\"on_current_virtual_desktop\":false", sessBody, StringComparison.Ordinal);
    }

    [Fact]
    public async Task OffUiOperations_dispatches_async_handler_and_rejects_duplicate_registration()
    {
        var identity = new ServerIdentity("1.0", "26.12", 1, DateTimeOffset.UtcNow);
        var queue = new UiWorkQueue(new FakeUiInvoker(), () => false);
        var ops = new System.Collections.Generic.Dictionary<string, HostOperation>(StringComparer.Ordinal);
        foreach (var op in AgentMonkey.Core.Generated.GeneratedOperations.All)
        {
            if (op.Name != AgentMonkeyServer.HealthOperation && op.Name != "get_webview_responses")
            {
                ops[op.Name] = (_, _) => { };
            }
        }

        var dupOffUi = new System.Collections.Generic.Dictionary<string, AsyncOffUiOperation>(StringComparer.Ordinal)
        {
            ["capture_view"] = (_, _, _) => Task.CompletedTask,
        };

        Assert.Throws<InvalidOperationException>(() =>
            new AgentMonkeyServer(new AgentMonkeyServerOptions(identity, ops, queue, () => TestServer.Token, _ => { })
            {
                Port = 0,
                OffUiOperations = dupOffUi,
            }));

        ops.Remove("capture_view");
        bool asyncRan = false;
        var validOffUi = new System.Collections.Generic.Dictionary<string, AsyncOffUiOperation>(StringComparer.Ordinal)
        {
            ["capture_view"] = async (_, writer, ct) =>
            {
                await Task.Yield();
                asyncRan = true;
                writer.WriteStartObject();
                writer.WriteString("type", "agent_monkey.capture_result");
                writer.WriteString("version", "a0");
                writer.WriteString("source", "live");
                writer.WriteString("document_path", "C:\\a.PcbDoc");
                writer.WriteString("document_kind", "board");
                writer.WriteString("capture_method", "vector_render");
                writer.WriteString("mime_type", "image/png");
                writer.WriteNumber("width", 64);
                writer.WriteNumber("height", 64);
                writer.WriteNumber("bytes", 32);
                writer.WriteStartArray("warnings");
                writer.WriteEndArray();
                writer.WriteEndObject();
            },
        };

        using var server = new AgentMonkeyServer(new AgentMonkeyServerOptions(identity, ops, queue, () => TestServer.Token, _ => { })
        {
            Port = 0,
            OffUiOperations = validOffUi,
        });
        server.Start();
        using var http = new System.Net.Http.HttpClient();
        using var req = new System.Net.Http.HttpRequestMessage(System.Net.Http.HttpMethod.Post, server.BaseUrl + "/api/v1/ops/capture_view")
        {
            Content = new System.Net.Http.StringContent("{\"document_path\":\"C:\\\\a.PcbDoc\",\"include_base64\":false}", Encoding.UTF8, "application/json"),
        };
        req.Headers.Add("Authorization", "Bearer " + TestServer.Token);
        using System.Net.Http.HttpResponseMessage resp = await http.SendAsync(req);
        Assert.Equal(System.Net.HttpStatusCode.OK, resp.StatusCode);
        Assert.True(asyncRan);
    }

    private static void RecordMax(ref int target, int candidate)
    {
        int current = Volatile.Read(ref target);
        while (candidate > current)
        {
            int previous = Interlocked.CompareExchange(ref target, candidate, current);
            if (previous == current) return;
            current = previous;
        }
    }

    private sealed class DisposableProbe : IDisposable
    {
        private readonly Action onDispose;
        public int DisposeCount;

        public DisposableProbe(Action onDispose) => this.onDispose = onDispose;

        public void Dispose()
        {
            Interlocked.Increment(ref DisposeCount);
            onDispose();
        }
    }

    private sealed class ConcurrentFakeUiInvoker : IUiInvoker
    {
        public Task<T> InvokeAsync<T>(Func<T> work) => Task.Run(work);
    }

    [Fact]
    public void Tokens_compare_exactly_and_require_minimum_length()
    {
        const string valid = "0123456789abcdef0123456789abcdef";
        const string almost = "0123456789abcdef0123456789abcde0";
        Assert.True(AccessToken.Matches("Bearer " + valid, valid));
        Assert.True(AccessToken.Matches("bearer " + valid + " ", valid));
        Assert.False(AccessToken.Matches("Bearer " + almost, valid));
        Assert.False(AccessToken.Matches("Basic " + valid, valid));
        Assert.False(AccessToken.Matches(null, valid));
        Assert.False(AccessToken.Matches("Bearer abc", "abc"));
    }

    [Fact]
    public void A_missing_or_short_token_file_reads_as_null()
    {
        Assert.Null(AccessToken.ReadFile(System.IO.Path.Combine(System.IO.Path.GetTempPath(), Guid.NewGuid().ToString("N"))));
        string path = System.IO.Path.GetTempFileName();
        try
        {
            System.IO.File.WriteAllText(path, "  too-short\r\n");
            Assert.Null(AccessToken.ReadFile(path));

            const string valid = "0123456789abcdef0123456789abcdef";
            System.IO.File.WriteAllText(path, "  " + valid + "\r\n");
            Assert.Equal(valid, AccessToken.ReadFile(path));
        }
        finally
        {
            System.IO.File.Delete(path);
        }
    }

    [Fact]
    public void Every_tool_has_a_description_and_both_schemas()
    {
        using var stream = typeof(AgentMonkeyServer).Assembly.GetManifestResourceStream("AgentMonkey.Core.tools.json");
        Assert.NotNull(stream);
        using JsonDocument tools = JsonDocument.Parse(stream!);
        var names = tools.RootElement.GetProperty("tools").EnumerateArray().Select(tool =>
        {
            Assert.False(string.IsNullOrWhiteSpace(tool.GetProperty("description").GetString()));
            Assert.Equal(JsonValueKind.Object, tool.GetProperty("inputSchema").ValueKind);
            Assert.Equal(JsonValueKind.Object, tool.GetProperty("outputSchema").ValueKind);
            return tool.GetProperty("name").GetString();
        }).ToArray();
        Assert.Equal(
            new[] { "add_document", "annotate_schematics", "browse_cloud_workspace", "capture_view", "close_documents", "close_project", "compare_sch_pcb", "compile_project", "create_cloud_component", "create_document", "create_objects", "create_outjob", "create_project", "delete_objects", "download_cloud_item", "evaluate_impedance", "focus_project", "get_agent_guide", "get_bom", "get_cloud_item", "get_harness", "get_layer_stack", "get_multiboard_system", "get_netlist", "get_preferences", "get_project_summary", "get_routing_context", "get_selection", "get_session", "get_unrouted", "get_vcs_status", "get_webview_responses", "link_components", "list_cloud_libraries", "list_installed_libraries", "list_managed_projects", "list_project_documents", "list_projects", "manage_a365_releases", "manage_a365_tasks", "manage_activebom", "manage_cloud_lifecycle", "manage_comments", "manage_design_rules", "manage_drc_options", "manage_installed_libraries", "manage_layer_stack", "manage_managed_project", "manage_multiboard_assembly", "manage_pcb_classes", "manage_project_parameters", "manage_project_variants", "manage_vcs", "open_component_source", "open_document", "open_project", "open_report", "open_webview", "post_message", "query_objects", "refactor_net", "remove_document", "repour_polygons", "resolve_component_source", "review_live_design", "route_assist", "run_drc", "run_outjob", "save_documents", "search_cloud_components", "search_library_components", "show_objects", "sync_cloud_components", "update_objects", "update_pcb", "update_preferences" },
            names);
    }

    [Fact]
    public async Task Evaluate_impedance_and_manage_layer_stack_reject_unknown_fields_and_bad_actions_before_ui_queue()
    {
        using var host = new TestServer();

        string[] invalidEvaluatePayloads =
        {
            "{\"layer\":\"TOP\",\"unknown_field\":1}",
            "{\"mode\":\"forward\"}", // missing required layer
            "{\"layer\":\"TOP\",\"roughness\":{\"model\":\"BOGUS\"}}",
            "{\"layer\":\"TOP\",\"batch_sweeps\":[" + string.Join(",", Enumerable.Repeat("{\"trace_width\":0.15}", 65)) + "]}",
        };
        foreach (string payload in invalidEvaluatePayloads)
        {
            (int status, string body) = await host.PostAsync("evaluate_impedance", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidManagePayloads =
        {
            "{\"action\":\"not_a_real_action\"}",
            "{\"action\":\"render_diagram\",\"width\":32}",
            "{\"action\":\"render_diagram\",\"width\":4096}",
            "{\"action\":\"export_stackup\",\"export_format\":\"pdf\"}",
            "{\"action\":\"add_layer\",\"layer_type\":\"BOGUS\"}",
            "{\"action\":\"create_via_span\",\"via_type\":\"LASER_MAGIC\"}",
        };
        foreach (string payload in invalidManagePayloads)
        {
            (int status, string body) = await host.PostAsync("manage_layer_stack", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        Assert.Equal(0, host.Invoker.Started);
    }
}
