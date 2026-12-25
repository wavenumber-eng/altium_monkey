using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Threading;
using System.Threading.Tasks;

namespace AgentMonkey.Core.CompanionTools;

/// <summary>Availability and version metadata for one optional external companion CLI.</summary>
public sealed record CompanionToolInfo(
    bool Available,
    string? Path = null,
    string? Version = null);

/// <summary>Point-in-time snapshot of optional companion tools discovered off the UI thread.</summary>
public sealed record CompanionToolsSnapshot(
    CompanionToolInfo X3)
{
    public static readonly CompanionToolsSnapshot Empty = new(new CompanionToolInfo(Available: false));
}

/// <summary>
/// Discovers optional companion CLIs (such as <c>x3</c> for offline DRC/timing) strictly
/// on a background thread so live host handlers like <c>get_session</c> only read a
/// lock-free cached snapshot (<c>0 ms</c> on Altium's UI thread).
/// </summary>
public sealed class CompanionToolProbe : IDisposable
{
    public static readonly TimeSpan DefaultCacheTtl = TimeSpan.FromSeconds(60);
    public static readonly TimeSpan DefaultVersionTimeout = TimeSpan.FromMilliseconds(1500);

    private readonly Func<string?> findX3;
    private readonly Func<string, CancellationToken, Task<string?>> probeVersion;
    private readonly Func<DateTimeOffset> utcNow;
    private readonly TimeSpan cacheTtl;
    private readonly Action<string> log;
    private readonly CancellationTokenSource disposeCts = new();
    private readonly object disposeGate = new();

    private volatile CompanionToolsSnapshot snapshot = CompanionToolsSnapshot.Empty;
    private long lastProbeTicks;
    private int refreshInFlight;
    private int disposed;

    public CompanionToolProbe(
        Func<IReadOnlyList<string>?>? extraPathDirsProvider = null,
        Action<string>? log = null,
        TimeSpan? cacheTtl = null,
        TimeSpan? versionTimeout = null)
        : this(
            findX3: () => FindX3Executable(
                Environment.GetEnvironmentVariable("PATH"),
                Environment.GetEnvironmentVariable("X3_EXE"),
                Environment.GetEnvironmentVariable("AGENT_MONKEY_EXTRA_PATH"),
                GetAssemblyDirectory(),
                extraPathDirsProvider?.Invoke()),
            probeVersion: (exe, ct) => RunVersionCommandAsync(exe, versionTimeout ?? DefaultVersionTimeout, ct),
            utcNow: () => DateTimeOffset.UtcNow,
            cacheTtl: cacheTtl ?? DefaultCacheTtl,
            log: log)
    {
    }

    internal CompanionToolProbe(
        Func<string?> findX3,
        Func<string, CancellationToken, Task<string?>> probeVersion,
        Func<DateTimeOffset> utcNow,
        TimeSpan cacheTtl,
        Action<string>? log = null)
    {
        this.findX3 = findX3 ?? throw new ArgumentNullException(nameof(findX3));
        this.probeVersion = probeVersion ?? throw new ArgumentNullException(nameof(probeVersion));
        this.utcNow = utcNow ?? throw new ArgumentNullException(nameof(utcNow));
        this.cacheTtl = cacheTtl > TimeSpan.Zero ? cacheTtl : DefaultCacheTtl;
        this.log = log ?? (_ => { });
    }

    /// <summary>
    /// Returns the latest cached snapshot immediately without blocking or doing I/O.
    /// If the cache is stale (or has not warmed yet), schedules an asynchronous background refresh.
    /// </summary>
    public CompanionToolsSnapshot GetSnapshot()
    {
        if (Volatile.Read(ref disposed) == 0 && IsStale())
        {
            TriggerBackgroundRefresh();
        }

        return snapshot;
    }

    /// <summary>Triggers an asynchronous background discovery warmup without blocking the caller.</summary>
    public void StartWarmup()
    {
        if (Volatile.Read(ref disposed) == 0)
        {
            TriggerBackgroundRefresh();
        }
    }

    /// <summary>Awaits one discovery pass directly (intended for tests).</summary>
    internal Task<CompanionToolsSnapshot> RefreshNowAsync(CancellationToken cancellation = default) =>
        RunRefreshAsync(cancellation);

    /// <summary>
    /// Locates <c>x3.exe</c> across <c>X3_EXE</c>, configured extra path directories,
    /// sibling Altium extension folders, standard user-local CLI folders, and <c>PATH</c>.
    /// </summary>
    internal static string? FindX3Executable(
        string? currentPath,
        string? x3ExeEnv,
        string? extraPathEnv,
        string? assemblyDirectory,
        IReadOnlyList<string>? configuredExtraDirs,
        Func<string, bool>? directoryExists = null,
        Func<string, bool>? fileExists = null,
        Func<string, IEnumerable<string>>? getSubdirectories = null,
        string? localAppData = null,
        string? userProfile = null)
    {
        Func<string, bool> dirExists = directoryExists ?? Directory.Exists;
        Func<string, bool> existsFile = fileExists ?? File.Exists;
        Func<string, IEnumerable<string>> subDirs = getSubdirectories ?? (d =>
        {
            try
            {
                return Directory.Exists(d) ? Directory.EnumerateDirectories(d) : Array.Empty<string>();
            }
            catch (IOException)
            {
                return Array.Empty<string>();
            }
            catch (UnauthorizedAccessException)
            {
                return Array.Empty<string>();
            }
        });

        // 1. Explicit X3_EXE env var (either direct file path or directory containing x3.exe)
        if (!string.IsNullOrWhiteSpace(x3ExeEnv))
        {
            string cleaned = x3ExeEnv!.Trim().Trim('"');
            if (existsFile(cleaned))
            {
                return cleaned;
            }

            if (dirExists(cleaned))
            {
                string inDir = Path.Combine(cleaned, "x3.exe");
                if (existsFile(inDir))
                {
                    return inDir;
                }
            }
        }

        string? CheckDir(string? rawDir)
        {
            string candidate = (rawDir ?? string.Empty).Trim().Trim('"');
            if (candidate.Length == 0)
            {
                return null;
            }

            try
            {
                string exe = Path.Combine(candidate, "x3.exe");
                if (existsFile(exe))
                {
                    return exe;
                }
            }
            catch (ArgumentException)
            {
            }

            return null;
        }

        // 2. Configured extra_path_dirs and AGENT_MONKEY_EXTRA_PATH
        if (configuredExtraDirs is not null)
        {
            foreach (string dir in configuredExtraDirs)
            {
                string? hit = CheckDir(dir);
                if (hit is not null)
                {
                    return hit;
                }
            }
        }

        if (!string.IsNullOrWhiteSpace(extraPathEnv))
        {
            foreach (string dir in extraPathEnv!.Split(';', StringSplitOptions.RemoveEmptyEntries))
            {
                string? hit = CheckDir(dir);
                if (hit is not null)
                {
                    return hit;
                }
            }
        }

        // 3. Sibling installed Altium extension folders (<ext>\x3.exe or <ext>\bin\x3.exe)
        if (!string.IsNullOrWhiteSpace(assemblyDirectory))
        {
            string? extensionsRoot = Path.GetDirectoryName(assemblyDirectory!.TrimEnd('\\', '/'));
            if (!string.IsNullOrWhiteSpace(extensionsRoot) && dirExists(extensionsRoot!))
            {
                foreach (string sibling in subDirs(extensionsRoot!))
                {
                    string? hit = CheckDir(sibling) ?? CheckDir(Path.Combine(sibling, "bin"));
                    if (hit is not null)
                    {
                        return hit;
                    }
                }
            }
        }

        // 4. Standard per-user CLI folders
        string local = localAppData ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string profile = userProfile ?? Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        if (!string.IsNullOrWhiteSpace(local))
        {
            string? hit = CheckDir(Path.Combine(local, "x3", "bin")) ??
                          CheckDir(Path.Combine(local, "AgentMonkey", "bin"));
            if (hit is not null)
            {
                return hit;
            }
        }

        if (!string.IsNullOrWhiteSpace(profile))
        {
            string? hit = CheckDir(Path.Combine(profile, ".local", "bin")) ??
                          CheckDir(Path.Combine(profile, ".cargo", "bin"));
            if (hit is not null)
            {
                return hit;
            }
        }

        // 5. Process PATH
        if (!string.IsNullOrWhiteSpace(currentPath))
        {
            foreach (string dir in currentPath!.Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries))
            {
                string? hit = CheckDir(dir);
                if (hit is not null)
                {
                    return hit;
                }
            }
        }

        return null;
    }

    internal static async Task<string?> RunVersionCommandAsync(string executablePath, TimeSpan timeout, CancellationToken cancellation)
    {
        cancellation.ThrowIfCancellationRequested();

        var psi = new ProcessStartInfo
        {
            FileName = executablePath,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        psi.ArgumentList.Add("--version");

        using var process = new Process { StartInfo = psi };
        try
        {
            if (!process.Start())
            {
                return null;
            }
        }
        catch (System.ComponentModel.Win32Exception)
        {
            return null;
        }
        catch (InvalidOperationException)
        {
            return null;
        }

        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        timeoutCts.CancelAfter(timeout);

        Task<string> stdoutTask = process.StandardOutput.ReadToEndAsync();
        Task<string> stderrTask = process.StandardError.ReadToEndAsync();
        // Ensure background stream reads never become unobserved task exceptions if process is killed/disposed early.
        _ = stdoutTask.ContinueWith(static t => _ = t.Exception, TaskContinuationOptions.OnlyOnFaulted);
        _ = stderrTask.ContinueWith(static t => _ = t.Exception, TaskContinuationOptions.OnlyOnFaulted);

        try
        {
            await process.WaitForExitAsync(timeoutCts.Token).ConfigureAwait(false);
            if (process.ExitCode != 0)
            {
                return null;
            }

            string stdout = (await stdoutTask.WaitAsync(timeoutCts.Token).ConfigureAwait(false)).Trim();
            if (stdout.Length > 0)
            {
                return FirstLine(stdout);
            }

            string stderr = (await stderrTask.WaitAsync(timeoutCts.Token).ConfigureAwait(false)).Trim();
            return stderr.Length > 0 ? FirstLine(stderr) : null;
        }
        catch (OperationCanceledException)
        {
            TryKillProcessTree(process);
            if (cancellation.IsCancellationRequested)
            {
                throw;
            }

            return null;
        }
    }

    public void Dispose()
    {
        lock (disposeGate)
        {
            if (Interlocked.Exchange(ref disposed, 1) != 0)
            {
                return;
            }

            try
            {
                disposeCts.Cancel();
            }
            catch (ObjectDisposedException)
            {
            }

            disposeCts.Dispose();
        }
    }

    private bool IsStale()
    {
        long lastTicks = Interlocked.Read(ref lastProbeTicks);
        if (lastTicks == 0)
        {
            return true;
        }

        return (utcNow().UtcTicks - lastTicks) >= cacheTtl.Ticks;
    }

    private void TriggerBackgroundRefresh()
    {
        CancellationToken token;
        lock (disposeGate)
        {
            if (Volatile.Read(ref disposed) != 0)
            {
                return;
            }

            token = disposeCts.Token;
        }

        if (Interlocked.CompareExchange(ref refreshInFlight, 1, 0) != 0)
        {
            return;
        }

        _ = Task.Run(async () =>
        {
            try
            {
                await RunRefreshAsync(token).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
            }
            catch (ObjectDisposedException)
            {
            }
#pragma warning disable CA1031 // Background refresh boundary must never leak unobserved exceptions or spin tightly.
            catch (Exception ex)
            {
                log("companion tool probe failed: " + ex.Message);
                Interlocked.Exchange(ref lastProbeTicks, utcNow().UtcTicks);
            }
#pragma warning restore CA1031
            finally
            {
                Interlocked.Exchange(ref refreshInFlight, 0);
            }
        });
    }

    private async Task<CompanionToolsSnapshot> RunRefreshAsync(CancellationToken cancellation)
    {
        cancellation.ThrowIfCancellationRequested();
        string? exePath = findX3();
        cancellation.ThrowIfCancellationRequested();

        CompanionToolInfo x3Info;
        if (string.IsNullOrWhiteSpace(exePath))
        {
            x3Info = new CompanionToolInfo(Available: false);
        }
        else
        {
            string? version = await probeVersion(exePath!, cancellation).ConfigureAwait(false);
            cancellation.ThrowIfCancellationRequested();
            x3Info = new CompanionToolInfo(Available: true, Path: exePath, Version: version);
        }

        var next = new CompanionToolsSnapshot(x3Info);
        snapshot = next;
        Interlocked.Exchange(ref lastProbeTicks, utcNow().UtcTicks);
        return next;
    }

    private static void TryKillProcessTree(Process process)
    {
        try
        {
            if (!process.HasExited)
            {
                process.Kill(entireProcessTree: true);
            }
        }
        catch (InvalidOperationException)
        {
        }
        catch (System.ComponentModel.Win32Exception)
        {
        }
    }

    private static string FirstLine(string value)
    {
        int nl = value.IndexOfAny(new[] { '\r', '\n' });
        string line = nl >= 0 ? value.Substring(0, nl).Trim() : value.Trim();
        return line.Length > 120 ? line.Substring(0, 120) : line;
    }

    private static string? GetAssemblyDirectory()
    {
        try
        {
            string location = typeof(CompanionToolProbe).Assembly.Location;
            return string.IsNullOrWhiteSpace(location) ? null : Path.GetDirectoryName(location);
        }
        catch (NotSupportedException)
        {
            return null;
        }
    }
}
