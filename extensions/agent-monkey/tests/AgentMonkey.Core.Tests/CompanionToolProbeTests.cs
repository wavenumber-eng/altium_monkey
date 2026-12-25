using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.CompanionTools;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.Json;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class CompanionToolProbeTests
{
    [Fact]
    public void FindX3Executable_resolves_from_X3_EXE_extra_dirs_sibling_and_path()
    {
        var existingFiles = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            @"C:\Tools\x3\x3.exe",
            @"C:\Ext\other\bin\x3.exe",
            @"C:\PathDir\x3.exe",
        };
        var existingDirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            @"C:\Tools\x3",
            @"C:\Ext",
            @"C:\Ext\other",
            @"C:\Ext\other\bin",
            @"C:\PathDir",
        };

        // 1. Direct X3_EXE file wins
        string? fromEnvFile = CompanionToolProbe.FindX3Executable(
            currentPath: @"C:\PathDir",
            x3ExeEnv: @"C:\Tools\x3\x3.exe",
            extraPathEnv: null,
            assemblyDirectory: @"C:\Ext\agent-monkey",
            configuredExtraDirs: null,
            directoryExists: existingDirs.Contains,
            fileExists: existingFiles.Contains,
            getSubdirectories: d => string.Equals(d, @"C:\Ext", StringComparison.OrdinalIgnoreCase) ? new[] { @"C:\Ext\other" } : Array.Empty<string>(),
            localAppData: @"C:\LocalApp",
            userProfile: @"C:\Profile");
        Assert.Equal(@"C:\Tools\x3\x3.exe", fromEnvFile);

        // 2. X3_EXE directory resolves x3.exe inside it
        string? fromEnvDir = CompanionToolProbe.FindX3Executable(
            currentPath: null,
            x3ExeEnv: @"C:\Tools\x3",
            extraPathEnv: null,
            assemblyDirectory: null,
            configuredExtraDirs: null,
            directoryExists: existingDirs.Contains,
            fileExists: existingFiles.Contains,
            getSubdirectories: _ => Array.Empty<string>(),
            localAppData: @"C:\LocalApp",
            userProfile: @"C:\Profile");
        Assert.Equal(@"C:\Tools\x3\x3.exe", fromEnvDir);

        // 3. Sibling extension bin folder resolves when X3_EXE unset
        string? fromSibling = CompanionToolProbe.FindX3Executable(
            currentPath: @"C:\PathDir",
            x3ExeEnv: null,
            extraPathEnv: null,
            assemblyDirectory: @"C:\Ext\agent-monkey",
            configuredExtraDirs: null,
            directoryExists: existingDirs.Contains,
            fileExists: existingFiles.Contains,
            getSubdirectories: d => string.Equals(d, @"C:\Ext", StringComparison.OrdinalIgnoreCase) ? new[] { @"C:\Ext\other" } : Array.Empty<string>(),
            localAppData: @"C:\LocalApp",
            userProfile: @"C:\Profile");
        Assert.Equal(@"C:\Ext\other\bin\x3.exe", fromSibling);

        // 4. Not found returns null
        string? missing = CompanionToolProbe.FindX3Executable(
            currentPath: @"C:\Empty",
            x3ExeEnv: null,
            extraPathEnv: null,
            assemblyDirectory: null,
            configuredExtraDirs: null,
            directoryExists: _ => false,
            fileExists: _ => false,
            getSubdirectories: _ => Array.Empty<string>(),
            localAppData: @"C:\LocalApp",
            userProfile: @"C:\Profile");
        Assert.Null(missing);
    }

    [Fact]
    public void FindX3Executable_resolves_bundled_AgentMonkey_bin_standalone_x3_bin_and_path_fallback()
    {
        var bundledOnly = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            @"C:\LocalApp\AgentMonkey\bin\x3.exe",
            @"C:\PathDir\x3.exe",
        };

        // Bundled %LOCALAPPDATA%\AgentMonkey\bin\x3.exe wins over PATH when no higher-precedence install exists
        string? fromBundled = CompanionToolProbe.FindX3Executable(
            currentPath: @"C:\PathDir",
            x3ExeEnv: null,
            extraPathEnv: null,
            assemblyDirectory: @"C:\Ext\agent-monkey",
            configuredExtraDirs: null,
            directoryExists: _ => false,
            fileExists: bundledOnly.Contains,
            getSubdirectories: _ => Array.Empty<string>(),
            localAppData: @"C:\LocalApp",
            userProfile: @"C:\Profile");
        Assert.Equal(@"C:\LocalApp\AgentMonkey\bin\x3.exe", fromBundled);

        // Standalone %LOCALAPPDATA%\x3\bin\x3.exe takes precedence over bundled %LOCALAPPDATA%\AgentMonkey\bin\x3.exe
        var standaloneAndBundled = new HashSet<string>(bundledOnly, StringComparer.OrdinalIgnoreCase)
        {
            @"C:\LocalApp\x3\bin\x3.exe",
        };
        string? fromStandalone = CompanionToolProbe.FindX3Executable(
            currentPath: @"C:\PathDir",
            x3ExeEnv: null,
            extraPathEnv: null,
            assemblyDirectory: @"C:\Ext\agent-monkey",
            configuredExtraDirs: null,
            directoryExists: _ => false,
            fileExists: standaloneAndBundled.Contains,
            getSubdirectories: _ => Array.Empty<string>(),
            localAppData: @"C:\LocalApp",
            userProfile: @"C:\Profile");
        Assert.Equal(@"C:\LocalApp\x3\bin\x3.exe", fromStandalone);

        // Process PATH fallback when no user-local directory contains x3.exe
        var pathOnly = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            @"C:\PathDir\x3.exe",
        };
        string? fromPath = CompanionToolProbe.FindX3Executable(
            currentPath: @"C:\Empty;C:\PathDir",
            x3ExeEnv: null,
            extraPathEnv: null,
            assemblyDirectory: @"C:\Ext\agent-monkey",
            configuredExtraDirs: null,
            directoryExists: _ => false,
            fileExists: pathOnly.Contains,
            getSubdirectories: _ => Array.Empty<string>(),
            localAppData: @"C:\LocalApp",
            userProfile: @"C:\Profile");
        Assert.Equal(@"C:\PathDir\x3.exe", fromPath);
    }

    [Fact]
    public async Task GetSnapshot_is_lock_free_and_never_blocks_while_background_probe_runs()
    {
        using var gate = new ManualResetEventSlim(false);
        using var started = new ManualResetEventSlim(false);
        DateTimeOffset now = new DateTimeOffset(2026, 12, 24, 12, 0, 0, TimeSpan.Zero);

        using var probe = new CompanionToolProbe(
            findX3: () => @"C:\Tools\x3.exe",
            probeVersion: async (_, ct) =>
            {
                started.Set();
                await Task.Run(() => gate.Wait(ct), ct).ConfigureAwait(false);
                return "x3 2026.12.24";
            },
            utcNow: () => now,
            cacheTtl: TimeSpan.FromSeconds(60));

        // First GetSnapshot triggers background refresh and returns immediately (0 ms, never blocks).
        var sw = Stopwatch.StartNew();
        CompanionToolsSnapshot initial = probe.GetSnapshot();
        sw.Stop();
        Assert.False(initial.X3.Available);
        Assert.True(sw.ElapsedMilliseconds < 250, $"GetSnapshot blocked for {sw.ElapsedMilliseconds} ms.");
        Assert.True(started.Wait(TimeSpan.FromSeconds(3)), "Background probe should start asynchronously.");

        // Calling GetSnapshot again while refresh is in-flight still returns immediately.
        CompanionToolsSnapshot during = probe.GetSnapshot();
        Assert.False(during.X3.Available);

        gate.Set();

        // Wait briefly for the background refresh to publish the immutable snapshot.
        CompanionToolsSnapshot warmed = CompanionToolsSnapshot.Empty;
        for (int i = 0; i < 40; i++)
        {
            warmed = probe.GetSnapshot();
            if (warmed.X3.Available)
            {
                break;
            }

            await Task.Delay(25);
        }

        Assert.True(warmed.X3.Available);
        Assert.Equal(@"C:\Tools\x3.exe", warmed.X3.Path);
        Assert.Equal("x3 2026.12.24", warmed.X3.Version);
    }

    [Fact]
    public void Dispose_during_in_flight_refresh_cancels_cleanly_without_overwriting_snapshot()
    {
        using var started = new ManualResetEventSlim(false);
        using var cancelled = new ManualResetEventSlim(false);

        var probe = new CompanionToolProbe(
            findX3: () => @"C:\Tools\x3.exe",
            probeVersion: async (_, ct) =>
            {
                started.Set();
                try
                {
                    await Task.Delay(TimeSpan.FromSeconds(10), ct).ConfigureAwait(false);
                    return "should-not-publish";
                }
                catch (OperationCanceledException)
                {
                    cancelled.Set();
                    throw;
                }
            },
            utcNow: () => DateTimeOffset.UtcNow,
            cacheTtl: TimeSpan.FromSeconds(60));

        probe.StartWarmup();
        Assert.True(started.Wait(TimeSpan.FromSeconds(3)));
        probe.Dispose();
        Assert.True(cancelled.Wait(TimeSpan.FromSeconds(3)), "Dispose should cancel in-flight version probe.");
        // Subsequent GetSnapshot after Dispose returns immediately without scheduling work or throwing.
        Assert.False(probe.GetSnapshot().X3.Available);
    }

    [Fact]
    public async Task RefreshNowAsync_reports_unavailable_when_missing_and_kills_hanging_version_process()
    {
        using var missingProbe = new CompanionToolProbe(
            findX3: () => null,
            probeVersion: (_, _) => Task.FromResult<string?>("unused"),
            utcNow: () => DateTimeOffset.UtcNow,
            cacheTtl: TimeSpan.FromSeconds(60));
        CompanionToolsSnapshot missing = await missingProbe.RefreshNowAsync();
        Assert.False(missing.X3.Available);
        Assert.Null(missing.X3.Path);
        Assert.Null(missing.X3.Version);

        // Verify RunVersionCommandAsync kills a slow/hanging process on timeout without hanging.
        string powershell = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.System),
            "WindowsPowerShell",
            "v1.0",
            "powershell.exe");
        string tempCmd = Path.Combine(Path.GetTempPath(), "am-x3-hang-" + Guid.NewGuid().ToString("N") + ".cmd");
        File.WriteAllText(tempCmd, "@echo off\r\n\"" + powershell + "\" -NoProfile -Command \"Start-Sleep -Seconds 30\"\r\n");
        try
        {
            var sw = Stopwatch.StartNew();
            string? version = await CompanionToolProbe.RunVersionCommandAsync(tempCmd, TimeSpan.FromMilliseconds(250), CancellationToken.None);
            sw.Stop();
            Assert.Null(version);
            Assert.True(sw.Elapsed < TimeSpan.FromSeconds(5), $"Timeout kill took too long: {sw.Elapsed}.");
        }
        finally
        {
            try { File.Delete(tempCmd); } catch { }
        }
    }

    [Fact]
    public void Session_schema_accepts_companion_tools_payload()
    {
        string json = """
        {
          "type": "agent_monkey.session",
          "version": "a0",
          "source": "live",
          "extension_version": "2026.12.24.0",
          "host_version": "26.12.2.8",
          "process_id": 4242,
          "focused_project_path": "C:\\Work\\Board.PrjPcb",
          "current_document_path": "C:\\Work\\Board.PcbDoc",
          "current_document_kind": "PCB",
          "open_project_count": 1,
          "companion_tools": {
            "x3": {
              "available": true,
              "path": "C:\\Tools\\x3.exe",
              "version": "x3 2026.12.24"
            }
          }
        }
        """;

        JsonElement session = ContractJson.Read<Session>(Encoding.UTF8.GetBytes(json));
        JsonElement x3 = session.GetProperty("companion_tools").GetProperty("x3");
        Assert.True(x3.GetProperty("available").GetBoolean());
        Assert.Equal(@"C:\Tools\x3.exe", x3.GetProperty("path").GetString());
        Assert.Equal("x3 2026.12.24", x3.GetProperty("version").GetString());
    }
}
