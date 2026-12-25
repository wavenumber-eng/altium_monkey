using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Threading;

namespace AgentMonkey.Core.Activity;

/// <summary>
/// One entry displayed in the Agent Monkey panel's Messages tab: either an
/// automatic live MCP/API operation trace or an explicit message posted via
/// <c>post_message</c>.
/// </summary>
public sealed record ActivityEntry(
    string Id,
    DateTimeOffset TimestampUtc,
    string Kind,
    string Level,
    string Title,
    string Body,
    string Source,
    string? Operation = null,
    long? DurationMs = null,
    string? Status = null,
    string? ReportPath = null,
    string? ReportUrl = null,
    string? DocumentPath = null,
    IReadOnlyList<string>? ObjectIds = null);

/// <summary>
/// Thread-safe bounded ring buffer of live MCP/API activity and explicit agent
/// messages shown in the Agent Monkey GUI panel.
/// </summary>
public sealed class ActivityLogStore
{
    public const int DefaultCapacity = 500;

    private readonly object gate = new();
    private readonly LinkedList<ActivityEntry> entries = new();
    private readonly int capacity;
    private long nextSequence;

    public ActivityLogStore(int capacity = DefaultCapacity)
    {
        if (capacity < 1)
        {
            throw new ArgumentOutOfRangeException(nameof(capacity), "Capacity must be at least 1.");
        }

        this.capacity = capacity;
    }

    /// <summary>Raised on the caller's thread whenever an entry is added or the log is cleared.</summary>
    public event Action? Changed;

    public int Count
    {
        get
        {
            lock (gate)
            {
                return entries.Count;
            }
        }
    }

    public ActivityEntry AddMessage(
        string level,
        string title,
        string? body = null,
        string? source = null,
        string? reportPath = null,
        string? reportUrl = null,
        string? documentPath = null,
        IReadOnlyList<string>? objectIds = null)
    {
        string normalizedLevel = NormalizeLevel(level);
        string id = NextId();
        var entry = new ActivityEntry(
            Id: id,
            TimestampUtc: DateTimeOffset.UtcNow,
            Kind: "message",
            Level: normalizedLevel,
            Title: (title ?? string.Empty).Trim(),
            Body: (body ?? string.Empty).Trim(),
            Source: string.IsNullOrWhiteSpace(source) ? "agent" : source.Trim(),
            ReportPath: string.IsNullOrWhiteSpace(reportPath) ? null : reportPath.Trim(),
            ReportUrl: string.IsNullOrWhiteSpace(reportUrl) ? null : reportUrl.Trim(),
            DocumentPath: string.IsNullOrWhiteSpace(documentPath) ? null : documentPath.Trim(),
            ObjectIds: objectIds is { Count: > 0 } ? objectIds.ToArray() : null);

        Append(entry);
        return entry;
    }

    public ActivityEntry RecordOperation(
        string operationName,
        long durationMs,
        int httpStatus,
        string? errorCode = null,
        string? errorMessage = null,
        string? summary = null)
    {
        bool ok = httpStatus >= 200 && httpStatus < 300;
        bool refused = !ok && httpStatus >= 400 && httpStatus < 500;
        string level = ok ? "info" : refused ? "warning" : "error";
        string status = ok ? "ok" : refused ? "refused" : "error";
        string title = operationName + " (" + durationMs.ToString(CultureInfo.InvariantCulture) + " ms)";
        string body = ok
            ? (string.IsNullOrWhiteSpace(summary) ? "Completed." : summary.Trim())
            : ((string.IsNullOrWhiteSpace(errorCode) ? "error" : errorCode) +
               (string.IsNullOrWhiteSpace(errorMessage) ? string.Empty : ": " + errorMessage.Trim()));

        var entry = new ActivityEntry(
            Id: NextId(),
            TimestampUtc: DateTimeOffset.UtcNow,
            Kind: "activity",
            Level: level,
            Title: title,
            Body: body,
            Source: "mcp",
            Operation: operationName,
            DurationMs: durationMs,
            Status: status);

        Append(entry);
        return entry;
    }

    /// <summary>Returns entries newest-first.</summary>
    public IReadOnlyList<ActivityEntry> Snapshot(int? maxCount = null)
    {
        lock (gate)
        {
            int limit = maxCount.HasValue && maxCount.Value > 0 ? Math.Min(maxCount.Value, entries.Count) : entries.Count;
            var result = new List<ActivityEntry>(limit);
            LinkedListNode<ActivityEntry>? node = entries.Last;
            while (node is not null && result.Count < limit)
            {
                result.Add(node.Value);
                node = node.Previous;
            }

            return result;
        }
    }

    public void Clear()
    {
        lock (gate)
        {
            if (entries.Count == 0)
            {
                return;
            }

            entries.Clear();
        }

        Changed?.Invoke();
    }

    private void Append(ActivityEntry entry)
    {
        lock (gate)
        {
            entries.AddLast(entry);
            while (entries.Count > capacity)
            {
                entries.RemoveFirst();
            }
        }

        Changed?.Invoke();
    }

    private string NextId()
    {
        long seq = Interlocked.Increment(ref nextSequence);
        return "msg-" + seq.ToString(CultureInfo.InvariantCulture);
    }

    public static string NormalizeLevel(string? level)
    {
        return (level ?? string.Empty).Trim().ToLowerInvariant() switch
        {
            "success" => "success",
            "warning" or "warn" => "warning",
            "error" or "err" => "error",
            _ => "info",
        };
    }
}
