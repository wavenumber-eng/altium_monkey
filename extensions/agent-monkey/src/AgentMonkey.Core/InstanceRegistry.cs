using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core;

/// <summary>Snapshot of one running Agent Monkey server instance recorded on disk.</summary>
public sealed record InstanceRegistration(
    int Pid,
    int Port,
    string AltiumVersion,
    string ExtensionVersion,
    DateTimeOffset StartedAtUtc,
    string McpUrl);

/// <summary>
/// Tracks live Agent Monkey instances under <c>%LOCALAPPDATA%\AgentMonkey\instances\&lt;pid&gt;.json</c>.
/// Writes atomically on server start, deletes on server stop/exit, and prunes stale files whose PIDs
/// are no longer running.
/// </summary>
public sealed class InstanceRegistry
{
    private readonly string directory;
    private readonly Func<int, bool> isProcessAlive;

    public InstanceRegistry(string? directory = null, Func<int, bool>? isProcessAlive = null)
    {
        this.directory = string.IsNullOrWhiteSpace(directory) ? DefaultInstancesDirectory() : directory!;
        this.isProcessAlive = isProcessAlive ?? DefaultIsProcessAlive;
    }

    public string DirectoryPath => directory;

    public static string DefaultInstancesDirectory() =>
        Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "AgentMonkey",
            "instances");

    /// <summary>Writes <c>&lt;pid&gt;.json</c> atomically and prunes stale dead-PID entries.</summary>
    public string Register(ServerIdentity identity, int port)
    {
        if (identity is null)
        {
            throw new ArgumentNullException(nameof(identity));
        }

        string mcpUrl = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + "/mcp";
        var registration = new InstanceRegistration(
            identity.ProcessId,
            port,
            identity.HostVersion ?? string.Empty,
            identity.ExtensionVersion ?? string.Empty,
            identity.StartedAtUtc.ToUniversalTime(),
            mcpUrl);
        return Register(registration);
    }

    /// <summary>Writes <c>&lt;pid&gt;.json</c> atomically and prunes stale dead-PID entries.</summary>
    public string Register(InstanceRegistration registration)
    {
        if (registration is null)
        {
            throw new ArgumentNullException(nameof(registration));
        }

        Directory.CreateDirectory(directory);
        PruneStale();

        string finalPath = PathForPid(registration.Pid);
        string tempPath = Path.Combine(
            directory,
            registration.Pid.ToString(CultureInfo.InvariantCulture) + "." + Guid.NewGuid().ToString("N") + ".tmp");

        byte[] bytes = Serialize(registration);
        try
        {
            File.WriteAllBytes(tempPath, bytes);
            File.Move(tempPath, finalPath, overwrite: true);
            return finalPath;
        }
        catch
        {
            TryDeleteFile(tempPath);
            throw;
        }
    }

    /// <summary>Deletes the instance file for <paramref name="pid"/> if present.</summary>
    public void Unregister(int pid)
    {
        if (pid <= 0)
        {
            return;
        }

        TryDeleteFile(PathForPid(pid));
    }

    /// <summary>Removes malformed files and entries whose PID is no longer running.</summary>
    public int PruneStale()
    {
        if (!Directory.Exists(directory))
        {
            return 0;
        }

        int removed = 0;
        foreach (string file in EnumerateRegistryFiles())
        {
            InstanceRegistration? parsed = TryReadFile(file);
            if (parsed is null || parsed.Pid <= 0 || !SafeIsAlive(parsed.Pid))
            {
                if (TryDeleteFile(file))
                {
                    removed++;
                }
            }
        }

        return removed;
    }

    /// <summary>Lists all live instances sorted by port ascending, then PID ascending.</summary>
    public IReadOnlyList<InstanceRegistration> ListActive(bool pruneStale = true)
    {
        if (!Directory.Exists(directory))
        {
            return Array.Empty<InstanceRegistration>();
        }

        var active = new List<InstanceRegistration>();
        foreach (string file in EnumerateRegistryFiles())
        {
            InstanceRegistration? parsed = TryReadFile(file);
            if (parsed is null || parsed.Pid <= 0 || !SafeIsAlive(parsed.Pid))
            {
                if (pruneStale)
                {
                    TryDeleteFile(file);
                }

                continue;
            }

            active.Add(parsed);
        }

        active.Sort((a, b) =>
        {
            int byPort = a.Port.CompareTo(b.Port);
            return byPort != 0 ? byPort : a.Pid.CompareTo(b.Pid);
        });
        return active;
    }

    public string PathForPid(int pid) =>
        Path.Combine(directory, pid.ToString(CultureInfo.InvariantCulture) + ".json");

    private IEnumerable<string> EnumerateRegistryFiles()
    {
        try
        {
            return Directory.GetFiles(directory, "*.json");
        }
        catch
        {
            return Array.Empty<string>();
        }
    }

    private bool SafeIsAlive(int pid)
    {
        try
        {
            return isProcessAlive(pid);
        }
        catch
        {
            return false;
        }
    }

    internal static bool DefaultIsProcessAlive(int pid)
    {
        if (pid <= 0)
        {
            return false;
        }

        try
        {
            using Process process = Process.GetProcessById(pid);
            return !process.HasExited;
        }
        catch (ArgumentException)
        {
            return false;
        }
        catch (InvalidOperationException)
        {
            return false;
        }
        catch (Win32Exception)
        {
            // Access denied querying another process's exit state implies the process exists.
            return true;
        }
    }

    private static byte[] Serialize(InstanceRegistration registration)
    {
        using var stream = new MemoryStream();
        using (var writer = new Utf8JsonWriter(stream, new JsonWriterOptions { Indented = true }))
        {
            writer.WriteStartObject();
            writer.WriteNumber("pid", registration.Pid);
            writer.WriteNumber("port", registration.Port);
            writer.WriteString("altium_version", registration.AltiumVersion ?? string.Empty);
            writer.WriteString("extension_version", registration.ExtensionVersion ?? string.Empty);
            writer.WriteString(
                "started_at_utc",
                registration.StartedAtUtc.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", CultureInfo.InvariantCulture));
            writer.WriteString("mcp_url", registration.McpUrl ?? string.Empty);
            writer.WriteEndObject();
        }

        return stream.ToArray();
    }

    private static InstanceRegistration? TryReadFile(string path)
    {
        try
        {
            byte[] bytes = File.ReadAllBytes(path);
            using JsonDocument doc = JsonDocument.Parse(bytes);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return null;
            }

            if (!root.TryGetProperty("pid", out JsonElement pidEl) || !pidEl.TryGetInt32(out int pid) || pid <= 0)
            {
                return null;
            }

            if (!root.TryGetProperty("port", out JsonElement portEl) || !portEl.TryGetInt32(out int port) ||
                port < AgentMonkeyServer.MinimumPort || port > AgentMonkeyServer.MaximumPort)
            {
                return null;
            }

            string altiumVersion = root.TryGetProperty("altium_version", out JsonElement avEl) && avEl.ValueKind == JsonValueKind.String
                ? avEl.GetString() ?? string.Empty
                : string.Empty;
            string extensionVersion = root.TryGetProperty("extension_version", out JsonElement evEl) && evEl.ValueKind == JsonValueKind.String
                ? evEl.GetString() ?? string.Empty
                : string.Empty;
            DateTimeOffset startedAt = DateTimeOffset.MinValue;
            if (root.TryGetProperty("started_at_utc", out JsonElement stEl) && stEl.ValueKind == JsonValueKind.String)
            {
                DateTimeOffset.TryParse(
                    stEl.GetString(),
                    CultureInfo.InvariantCulture,
                    DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal,
                    out startedAt);
            }

            string mcpUrl = root.TryGetProperty("mcp_url", out JsonElement urlEl) && urlEl.ValueKind == JsonValueKind.String
                ? urlEl.GetString() ?? string.Empty
                : "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + "/mcp";

            return new InstanceRegistration(pid, port, altiumVersion, extensionVersion, startedAt, mcpUrl);
        }
        catch
        {
            return null;
        }
    }

    private static bool TryDeleteFile(string path)
    {
        try
        {
            if (File.Exists(path))
            {
                File.Delete(path);
                return true;
            }
        }
        catch
        {
        }

        return false;
    }
}
