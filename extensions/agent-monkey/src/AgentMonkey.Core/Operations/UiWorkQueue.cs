using System;
using System.Diagnostics;
using System.Threading;
using System.Threading.Tasks;

namespace AgentMonkey.Core.Operations;

/// <summary>Runs work on the host's UI thread.</summary>
public interface IUiInvoker
{
    /// <summary>Queues <paramref name="work"/> on the UI thread and completes with its result.</summary>
    Task<T> InvokeAsync<T>(Func<T> work);
}

/// <summary>Result and timing breakdown for one UI-thread work item.</summary>
public readonly struct UiWorkOutcome<T>
{
    public UiWorkOutcome(T value, long queueWaitMs, long uiExecMs)
    {
        Value = value;
        QueueWaitMs = queueWaitMs;
        UiExecMs = uiExecMs;
    }

    public T Value { get; }

    public long QueueWaitMs { get; }

    public long UiExecMs { get; }
}

/// <summary>
/// The one path from request threads to the host's UI thread. It bounds how
/// many items may wait, strictly serializes UI-thread dispatch so host message
/// pumps (for example during long non-modal DRC runs) cannot re-enter a second
/// operation, refuses work while the host shows a modal dialog, and gives up
/// waiting for an item that does not start in time (it then never runs) or that
/// runs too long (it then still finishes, unanswered, disposing any
/// <see cref="IDisposable"/> result).
/// </summary>
public sealed class UiWorkQueue
{
    public const int MaximumPending = 4;

    /// <summary>How long the active head item may wait for Altium's UI thread to pick it up before failing fast.</summary>
    public static readonly TimeSpan DefaultStartTimeout = TimeSpan.FromSeconds(20);

    /// <summary>
    /// How long a queued caller may wait behind an actively executing Agent Monkey
    /// operation (such as a 15-25 s full PCB DRC) before giving up. Kept strictly
    /// bounded so QueueWait (35 s) + StartTimeout (20 s) + RunTimeout (120 s) = 175 s
    /// stays below LoopbackServer.HandlerTimeout (180 s).
    /// </summary>
    public static readonly TimeSpan DefaultQueueWaitTimeout = TimeSpan.FromSeconds(35);

    /// <summary>Opening or compiling a large project can take a while once it has started.</summary>
    public static readonly TimeSpan DefaultRunTimeout = TimeSpan.FromSeconds(120);

    private readonly IUiInvoker invoker;
    private readonly Func<bool> hostIsBusy;
    private readonly TimeSpan startTimeout;
    private readonly TimeSpan queueWaitTimeout;
    private readonly TimeSpan runTimeout;
    private readonly SemaphoreSlim executionGate = new SemaphoreSlim(1, 1);
    private int pending;

    /// <param name="invoker">Runs work on the UI thread.</param>
    /// <param name="hostIsBusy">
    /// Evaluated on the UI thread when an item starts. UI-thread work can run
    /// inside a modal dialog's message loop, so each item checks this first.
    /// </param>
    /// <param name="startTimeout">How long the head item may wait for the UI thread to begin running it.</param>
    /// <param name="runTimeout">How long a request waits for a started item to finish.</param>
    /// <param name="queueWaitTimeout">
    /// How long a caller may wait for earlier in-flight operations to finish before entering the UI thread.
    /// Defaults to <see cref="DefaultQueueWaitTimeout"/> (or <paramref name="startTimeout"/> when a shorter
    /// custom <paramref name="startTimeout"/> is supplied without an explicit <paramref name="queueWaitTimeout"/>).
    /// </param>
    public UiWorkQueue(
        IUiInvoker invoker,
        Func<bool> hostIsBusy,
        TimeSpan? startTimeout = null,
        TimeSpan? runTimeout = null,
        TimeSpan? queueWaitTimeout = null)
    {
        this.invoker = invoker;
        this.hostIsBusy = hostIsBusy;
        this.startTimeout = startTimeout ?? DefaultStartTimeout;
        this.runTimeout = runTimeout ?? DefaultRunTimeout;
        this.queueWaitTimeout = queueWaitTimeout ?? (startTimeout.HasValue && startTimeout.Value < DefaultQueueWaitTimeout
            ? startTimeout.Value
            : DefaultQueueWaitTimeout);
    }

    public async Task<T> RunAsync<T>(Func<T> work, CancellationToken cancellation)
    {
        UiWorkOutcome<T> outcome = await RunWithTimingAsync(work, cancellation).ConfigureAwait(false);
        return outcome.Value;
    }

    public async Task<UiWorkOutcome<T>> RunWithTimingAsync<T>(Func<T> work, CancellationToken cancellation)
    {
        if (Interlocked.Increment(ref pending) > MaximumPending)
        {
            Interlocked.Decrement(ref pending);
            throw new OperationException(503, "queue_full", "Altium already has " + MaximumPending + " requests waiting; retry shortly.");
        }

        Stopwatch waitWatch = Stopwatch.StartNew();
        bool gateAcquired = false;
        bool completionOwnsCleanup = false;
        // Ownership for IDisposable results: 0=pending, 1=caller_claimed, 2=caller_abandoned, 3=disposed.
        int resultState = 0;
        Task<T>? item = null;
        try
        {
            gateAcquired = await executionGate.WaitAsync(queueWaitTimeout, cancellation).ConfigureAwait(false);
            if (!gateAcquired)
            {
                throw new OperationException(
                    504,
                    "altium_timeout",
                    "Another Altium operation remained active for over " + queueWaitTimeout.TotalSeconds + " seconds, so this request did not start; retry shortly.");
            }

            // 0 waiting, 1 started, 2 abandoned. An abandoned item must not start later:
            // the caller has already been told it will not run.
            int state = 0;
            long queueWaitMs = 0;
            long uiExecMs = 0;
            item = invoker.InvokeAsync(() =>
            {
                if (Interlocked.CompareExchange(ref state, 1, 0) != 0)
                {
                    throw new OperationException(504, "altium_timeout", "The request was abandoned before Altium ran it.");
                }

                waitWatch.Stop();
                Volatile.Write(ref queueWaitMs, waitWatch.ElapsedMilliseconds);

                Stopwatch execWatch = Stopwatch.StartNew();
                try
                {
                    if (hostIsBusy())
                    {
                        throw new OperationException(503, "altium_busy", "Altium is showing a modal dialog or is busy; close it and retry.");
                    }

                    return work();
                }
                finally
                {
                    execWatch.Stop();
                    Volatile.Write(ref uiExecMs, execWatch.ElapsedMilliseconds);
                }
            });

            // Hold both the pending slot and the execution gate until the dispatched UI
            // delegate truly finishes, preventing re-entrant dispatch, observing any
            // exception, and disposing any IDisposable result if the caller abandoned it.
            completionOwnsCleanup = true;
            _ = item.ContinueWith(
                completed =>
                {
                    _ = completed.Exception;
                    if (completed.Status == TaskStatus.RanToCompletion &&
                        Interlocked.CompareExchange(ref resultState, 3, 2) == 2 &&
                        completed.Result is IDisposable disposable)
                    {
                        try
                        {
                            disposable.Dispose();
                        }
                        catch
                        {
                        }
                    }

                    executionGate.Release();
                    Interlocked.Decrement(ref pending);
                },
                CancellationToken.None,
                TaskContinuationOptions.ExecuteSynchronously,
                TaskScheduler.Default);

            if (!await WaitForTaskAsync(item, startTimeout, cancellation).ConfigureAwait(false) &&
                Interlocked.CompareExchange(ref state, 2, 0) == 0)
            {
                cancellation.ThrowIfCancellationRequested();
                throw new OperationException(
                    504,
                    "altium_timeout",
                    "Altium's UI thread did not take the request within " + startTimeout.TotalSeconds + " seconds, so it will not run; retry shortly.");
            }

            // Started: wait for it to finish, up to the run limit counted from now.
            if (!item.IsCompleted && !await WaitForTaskAsync(item, runTimeout, cancellation).ConfigureAwait(false))
            {
                cancellation.ThrowIfCancellationRequested();
                throw new OperationException(
                    504,
                    "altium_timeout",
                    "Altium is still working on the request after " + runTimeout.TotalSeconds + " seconds. It may still finish and change the design, so check before retrying.");
            }

            T result = await item.ConfigureAwait(false);
            Interlocked.CompareExchange(ref resultState, 1, 0);
            return new UiWorkOutcome<T>(result, Volatile.Read(ref queueWaitMs), Volatile.Read(ref uiExecMs));
        }
        finally
        {
            if (item is not null && Interlocked.CompareExchange(ref resultState, 2, 0) == 0)
            {
                if (item.Status == TaskStatus.RanToCompletion &&
                    Interlocked.CompareExchange(ref resultState, 3, 2) == 2 &&
                    item.Result is IDisposable disposable)
                {
                    try
                    {
                        disposable.Dispose();
                    }
                    catch
                    {
                    }
                }
            }

            if (!completionOwnsCleanup)
            {
                if (gateAcquired)
                {
                    executionGate.Release();
                }

                Interlocked.Decrement(ref pending);
            }
        }
    }

    private static async Task<bool> WaitForTaskAsync(Task task, TimeSpan timeout, CancellationToken cancellation)
    {
        if (task.IsCompleted)
        {
            return true;
        }

        using var delayCts = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        Task delay = Task.Delay(timeout, delayCts.Token);
        Task finished = await Task.WhenAny(task, delay).ConfigureAwait(false);
        delayCts.Cancel();
        return ReferenceEquals(finished, task);
    }
}
