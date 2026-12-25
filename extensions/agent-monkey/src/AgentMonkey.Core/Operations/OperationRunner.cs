using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.Activity;
using AgentMonkey.Core.Generated;
using AgentMonkey.Core.Json;

namespace AgentMonkey.Core.Operations;

/// <summary>An operation's validated result, or the error that replaced it.</summary>
public sealed class OperationOutcome
{
    private OperationOutcome(byte[]? payload, int status, string code, string message)
    {
        Payload = payload;
        Status = status;
        Code = code;
        Message = message;
    }

    /// <summary>The result object, validated against the operation's output contract; null on failure.</summary>
    public byte[]? Payload { get; }

    /// <summary>The HTTP status the JSON API answers with.</summary>
    public int Status { get; }

    public string Code { get; }
    public string Message { get; }

    public static OperationOutcome Success(byte[] payload) => new(payload, 200, string.Empty, string.Empty);

    public static OperationOutcome Failure(int status, string code, string message) => new(null, status, code, message);
}

/// <summary>An async operation that runs off Altium's UI thread (e.g. WebView response long-polling or off-UI image encoding).</summary>
public delegate Task AsyncOffUiOperation(JsonElement input, Utf8JsonWriter output, CancellationToken cancellation);

/// <summary>
/// Lightweight in-memory timing accumulator scoped to one operation call via
/// <see cref="AsyncLocal{T}"/>. Handlers record sub-phase timings without doing
/// file I/O on Altium's UI thread; <see cref="OperationRunner"/> emits one
/// consolidated log line off-UI after the operation finishes.
/// </summary>
public static class OperationTimingContext
{
    private sealed class Holder
    {
        public readonly object Gate = new object();
        public readonly List<string> Notes = new List<string>(4);
        public long QueueWaitMs;
        public long UiExecMs;
        public bool HasQueueTiming;
    }

    private static readonly AsyncLocal<Holder?> Current = new AsyncLocal<Holder?>();

    internal static IDisposable BeginScope()
    {
        Holder? previous = Current.Value;
        Current.Value = new Holder();
        return new Scope(previous);
    }

    public static void RecordUiTiming(long queueWaitMs, long uiExecMs)
    {
        Holder? holder = Current.Value;
        if (holder is null)
        {
            return;
        }

        lock (holder.Gate)
        {
            holder.QueueWaitMs += queueWaitMs;
            holder.UiExecMs += uiExecMs;
            holder.HasQueueTiming = true;
        }
    }

    public static void AddNote(string note)
    {
        if (string.IsNullOrWhiteSpace(note))
        {
            return;
        }

        Holder? holder = Current.Value;
        if (holder is null)
        {
            return;
        }

        lock (holder.Gate)
        {
            holder.Notes.Add(note.Trim());
        }
    }

    internal static string FormatSuffix(long totalElapsedMs)
    {
        Holder? holder = Current.Value;
        if (holder is null)
        {
            return string.Empty;
        }

        lock (holder.Gate)
        {
            if (!holder.HasQueueTiming && holder.Notes.Count == 0)
            {
                return string.Empty;
            }

            var parts = new List<string>(holder.Notes.Count + 3);
            if (holder.HasQueueTiming)
            {
                parts.Add("queue=" + holder.QueueWaitMs.ToString(CultureInfo.InvariantCulture) + "ms");
                parts.Add("ui=" + holder.UiExecMs.ToString(CultureInfo.InvariantCulture) + "ms");
                long offUi = Math.Max(0, totalElapsedMs - holder.QueueWaitMs - holder.UiExecMs);
                if (offUi > 0)
                {
                    parts.Add("off_ui=" + offUi.ToString(CultureInfo.InvariantCulture) + "ms");
                }
            }

            foreach (string n in holder.Notes)
            {
                parts.Add(n);
            }

            return "; " + string.Join(" ", parts);
        }
    }

    private sealed class Scope : IDisposable
    {
        private readonly Holder? previous;

        public Scope(Holder? previous)
        {
            this.previous = previous;
        }

        public void Dispose()
        {
            Current.Value = previous;
        }
    }
}

/// <summary>
/// Runs one generated operation for either door, the JSON API or MCP: input
/// validated before the host runs, host work on the UI-thread queue (or off-UI
/// for explicitly registered async operations), output validated before it leaves.
/// </summary>
public sealed class OperationRunner
{
    private readonly IReadOnlyDictionary<string, HostOperation> operations;
    private readonly IReadOnlyDictionary<string, AsyncOffUiOperation>? offUiOperations;
    private readonly UiWorkQueue queue;
    private readonly Action<string> log;
    private readonly ActivityLogStore? activity;

    public OperationRunner(
        IReadOnlyDictionary<string, HostOperation> operations,
        UiWorkQueue queue,
        Action<string> log,
        ActivityLogStore? activity = null,
        IReadOnlyDictionary<string, AsyncOffUiOperation>? offUiOperations = null)
    {
        this.operations = operations;
        this.offUiOperations = offUiOperations;
        this.queue = queue;
        this.log = log;
        this.activity = activity;
    }

    public async Task<OperationOutcome> RunAsync(GeneratedOperation operation, byte[] input, CancellationToken cancellation)
    {
        bool logCall = !string.Equals(operation.Name, "get_webview_responses", StringComparison.Ordinal);
        if (logCall)
        {
            string summary = SummarizeInputForLog(input);
            log(summary.Length > 0
                ? "op " + operation.Name + " started (" + summary + ")"
                : "op " + operation.Name + " started");
        }

        using IDisposable timingScope = OperationTimingContext.BeginScope();
        Stopwatch sw = Stopwatch.StartNew();
        OperationOutcome outcome = await ExecuteCoreAsync(operation, input, cancellation).ConfigureAwait(false);
        sw.Stop();

        if (logCall)
        {
            string timingDetail = OperationTimingContext.FormatSuffix(sw.ElapsedMilliseconds);
            string suffix = string.Empty;
            if (!string.IsNullOrWhiteSpace(outcome.Code))
            {
                suffix = " [" + outcome.Code + "]";
                if (!string.IsNullOrWhiteSpace(outcome.Message))
                {
                    string msg = outcome.Message.Replace("\r", " ").Replace("\n", " ").Trim();
                    if (msg.Length > 140)
                    {
                        msg = msg.Substring(0, 137) + "...";
                    }

                    suffix += " " + msg;
                }
            }

            log("op " + operation.Name + " -> " + outcome.Status + " (" + sw.ElapsedMilliseconds + " ms" + timingDetail + ")" + suffix);
        }

        if (activity is not null && !string.Equals(operation.Name, "post_message", StringComparison.Ordinal))
        {
            activity.RecordOperation(
                operation.Name,
                sw.ElapsedMilliseconds,
                outcome.Status,
                outcome.Code,
                outcome.Message);
        }

        return outcome;
    }

    internal static string SummarizeInputForLog(byte[] input)
    {
        if (input is null || input.Length == 0)
        {
            return string.Empty;
        }

        try
        {
            using JsonDocument doc = JsonDocument.Parse(input);
            if (doc.RootElement.ValueKind != JsonValueKind.Object)
            {
                return string.Empty;
            }

            var parts = new List<string>(6);
            AppendPathSummary(doc.RootElement, "project_path", parts);
            AppendPathSummary(doc.RootElement, "document_path", parts);
            AppendScalarSummary(doc.RootElement, "action", parts);
            AppendScalarSummary(doc.RootElement, "kind", parts);
            AppendScalarSummary(doc.RootElement, "mode", parts);
            AppendScalarSummary(doc.RootElement, "dry_run", parts);
            AppendScalarSummary(doc.RootElement, "limit", parts);
            AppendPathSummary(doc.RootElement, "output_path", parts);
            if (doc.RootElement.TryGetProperty("objects", out JsonElement objs) && objs.ValueKind == JsonValueKind.Array)
            {
                parts.Add("objects=" + objs.GetArrayLength());
            }

            return string.Join(", ", parts);
        }
        catch
        {
            return string.Empty;
        }
    }

    private static void AppendPathSummary(JsonElement root, string name, List<string> parts)
    {
        if (!root.TryGetProperty(name, out JsonElement el) || el.ValueKind != JsonValueKind.String)
        {
            return;
        }

        string? raw = el.GetString();
        if (string.IsNullOrWhiteSpace(raw))
        {
            return;
        }

        string fileName = System.IO.Path.GetFileName(raw.Trim());
        parts.Add(name + "=" + (string.IsNullOrWhiteSpace(fileName) ? raw.Trim() : fileName));
    }

    private static void AppendScalarSummary(JsonElement root, string name, List<string> parts)
    {
        if (!root.TryGetProperty(name, out JsonElement el))
        {
            return;
        }

        string? val = el.ValueKind switch
        {
            JsonValueKind.String => el.GetString()?.Trim(),
            JsonValueKind.True => "true",
            JsonValueKind.False => "false",
            JsonValueKind.Number => el.GetRawText(),
            _ => null,
        };
        if (!string.IsNullOrWhiteSpace(val))
        {
            if (val.Length > 48)
            {
                val = val.Substring(0, 45) + "...";
            }

            parts.Add(name + "=" + val);
        }
    }

    private async Task<OperationOutcome> ExecuteCoreAsync(GeneratedOperation operation, byte[] input, CancellationToken cancellation)
    {
        try
        {
            operation.ValidateInput?.Invoke(input);
        }
        catch (ContractException invalid)
        {
            return OperationOutcome.Failure(400, "invalid_input", invalid.Message);
        }

        byte[] payload;
        try
        {
            using JsonDocument document = JsonDocument.Parse(input);
            JsonElement root = document.RootElement;
            if (offUiOperations is not null && offUiOperations.TryGetValue(operation.Name, out AsyncOffUiOperation? asyncHandler))
            {
                using var ms = new System.IO.MemoryStream();
                using (var writer = new Utf8JsonWriter(ms))
                {
                    await asyncHandler(root, writer, cancellation).ConfigureAwait(false);
                }

                payload = ms.ToArray();
            }
            else
            {
                HostOperation handler = operations[operation.Name];
                UiWorkOutcome<byte[]> work = await queue.RunWithTimingAsync(
                    () => ContractJson.Write(writer => handler(root, writer)),
                    cancellation).ConfigureAwait(false);
                OperationTimingContext.RecordUiTiming(work.QueueWaitMs, work.UiExecMs);
                payload = work.Value;
            }
        }
        catch (OperationException refused)
        {
            return OperationOutcome.Failure(refused.Status, refused.Code, refused.Message);
        }
        catch (OperationCanceledException)
        {
            throw;
        }
        catch (Exception exception)
        {
            log(operation.Name + " failed: " + exception);
            return OperationOutcome.Failure(500, "internal_error", operation.Name + " failed: " + exception.Message);
        }

        try
        {
            operation.ValidateOutput(payload);
        }
        catch (ContractException violation)
        {
            log(operation.Name + " produced a result that breaks its contract: " + violation.Message);
            return OperationOutcome.Failure(500, "contract_violation", operation.Name + " produced an invalid result: " + violation.Message);
        }

        return OperationOutcome.Success(payload);
    }
}
