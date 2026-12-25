using System;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading.Tasks;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.Guides;
using AgentMonkey.Core.Json;
using AgentMonkey.Core.Mcp;
using AgentMonkey.Core.MultiBoard;
using AgentMonkey.Core.Terminal;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class MultiBoardPreflightTests : IDisposable
{
    private readonly string tempDir;

    public MultiBoardPreflightTests()
    {
        tempDir = Path.Combine(Path.GetTempPath(), "am-mb-preflight-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tempDir);
    }

    public void Dispose()
    {
        try
        {
            if (Directory.Exists(tempDir))
            {
                Directory.Delete(tempDir, recursive: true);
            }
        }
        catch
        {
        }
    }

    [Fact]
    public void Non_prjmbd_and_missing_files_fail_safe_to_empty()
    {
        Assert.Same(MultiBoardPreflightResult.Empty, MultiBoardPreflight.InspectProject(null, x3Available: true));
        Assert.Same(MultiBoardPreflightResult.Empty, MultiBoardPreflight.InspectProject(Path.Combine(tempDir, "Board.PrjPcb"), x3Available: true));
        Assert.Same(MultiBoardPreflightResult.Empty, MultiBoardPreflight.InspectProject(Path.Combine(tempDir, "Missing.PrjMbd"), x3Available: true));
        Assert.Null(MultiBoardPreflight.InspectMbaArchive(Path.Combine(tempDir, "Missing.MbaDoc")));

        string corruptMba = Path.Combine(tempDir, "Corrupt.MbaDoc");
        File.WriteAllText(corruptMba, "not a zip archive at all");
        Assert.Null(MultiBoardPreflight.InspectMbaArchive(corruptMba));

        string prjPath = WritePrjMbd("Corrupt.PrjMbd", "Corrupt.MbaDoc");
        MultiBoardPreflightResult result = MultiBoardPreflight.InspectProject(prjPath, x3Available: true);
        Assert.Empty(result.Assemblies);
        Assert.Empty(result.Warnings);
    }

    [Fact]
    public void Small_mba_with_valid_xbf_and_c3d_caches_is_not_heavy()
    {
        string mbaPath = Path.Combine(tempDir, "Small.MbaDoc");
        CreateSyntheticMba(mbaPath, zip =>
        {
            // 15 OCC-cached + 15 C3D-cached STEP files = 30 total STEP files, 0 uncached!
            for (int i = 0; i < 15; i++)
            {
                AddEntry(zip, $"Parts/SlotA/U{i}.stp", 1024);
                AddEntry(zip, $"Parts\\SlotA\\u{i}.XBF", 256);
            }

            for (int i = 0; i < 15; i++)
            {
                AddEntry(zip, $"Parts/SlotB/J{i}.STEP", 1024);
                AddEntry(zip, $"Parts/SlotB/j{i}.c3d", 256);
            }
        });

        MbaArchiveStats? stats = MultiBoardPreflight.InspectMbaArchive(mbaPath);
        Assert.NotNull(stats);
        Assert.Equal(60, stats!.EntryCount);
        Assert.Equal(30, stats.StepCount);
        Assert.Equal(30, stats.CachedStepCount);
        Assert.Equal(0, stats.UncachedStepCount);
        Assert.Equal(0, stats.UncachedStepBytes);
        Assert.False(stats.IsHeavy);

        string prjPath = WritePrjMbd("Small.PrjMbd", "System.MbsDoc", "Small.MbaDoc");
        MultiBoardPreflightResult result = MultiBoardPreflight.InspectProject(prjPath, x3Available: true);
        Assert.Single(result.Assemblies);
        Assert.Empty(result.Warnings);
    }

    [Fact]
    public void Zero_byte_cache_placeholders_and_folder_mismatches_trigger_occ_cache_cliff()
    {
        string mbaPath = Path.Combine(tempDir, "CacheCliff.MbaDoc");
        CreateSyntheticMba(mbaPath, zip =>
        {
            // 15 entries with 0-byte .xbf placeholders (must NOT count as cached)
            for (int i = 0; i < 15; i++)
            {
                AddEntry(zip, $"Parts\\Slot1\\U{i}.stp", 2048);
                AddEntry(zip, $"Parts\\Slot1\\U{i}.xbf", 0);
            }

            // 10 entries where .xbf is in a different folder (must NOT match across folders)
            for (int i = 0; i < 10; i++)
            {
                AddEntry(zip, $"Parts/Slot2/C{i}.stp", 2048);
                AddEntry(zip, $"Parts/Slot1/C{i}.xbf", 512);
            }

            // 2 properly cached entries
            for (int i = 0; i < 2; i++)
            {
                AddEntry(zip, $"Parts/Slot3/R{i}.stp", 2048);
                AddEntry(zip, $"Parts\\Slot3\\r{i}.xbf", 512);
            }
        });

        MbaArchiveStats? stats = MultiBoardPreflight.InspectMbaArchive(mbaPath);
        Assert.NotNull(stats);
        Assert.Equal(27, stats!.StepCount);
        Assert.Equal(2, stats.CachedStepCount);
        Assert.Equal(25, stats.UncachedStepCount);
        Assert.Equal(25 * 2048, stats.UncachedStepBytes);
        Assert.True(stats.IsHeavy);

        string prjPath = WritePrjMbd("Cliff.PrjMbd", "CacheCliff.MbaDoc");

        MultiBoardPreflightResult withX3 = MultiBoardPreflight.InspectProject(prjPath, x3Available: true);
        string warningWithX3 = Assert.Single(withX3.Warnings);
        Assert.Contains("CacheCliff.MbaDoc", warningWithX3);
        Assert.Contains("25 uncached STEP", warningWithX3);
        Assert.Contains("Headless `x3` is available", warningWithX3);
        Assert.Contains("x3 inspect mba", warningWithX3);
        Assert.Contains("x3 compile", warningWithX3);
        Assert.Contains("x3 inspect system-nets", warningWithX3);

        MultiBoardPreflightResult withoutX3 = MultiBoardPreflight.InspectProject(prjPath, x3Available: false);
        string warningWithoutX3 = Assert.Single(withoutX3.Warnings);
        Assert.Contains("not currently detected in get_session.companion_tools.x3", warningWithoutX3);
        Assert.Contains("x3 inspect mba", warningWithoutX3);
    }

    [Fact]
    public void Heavy_by_uncompressed_total_or_uncached_step_bytes_flags_heavy()
    {
        // Case 1: >= 25 MiB uncompressed non-STEP payload (zero STEP files)
        string largeTotalPath = Path.Combine(tempDir, "LargeTotal.MbaDoc");
        CreateSyntheticMba(largeTotalPath, zip =>
        {
            AddEntry(zip, "data/blob.bin", MultiBoardPreflight.HeavyUncompressedBytesThreshold);
        });

        MbaArchiveStats? largeTotal = MultiBoardPreflight.InspectMbaArchive(largeTotalPath);
        Assert.NotNull(largeTotal);
        Assert.Equal(0, largeTotal!.StepCount);
        Assert.True(largeTotal.ArchiveUncompressedBytes >= MultiBoardPreflight.HeavyUncompressedBytesThreshold);
        Assert.True(largeTotal.IsHeavy);

        // Case 2: Single 20 MiB uncached STEP (< 25 MiB total uncompressed, < 25 STEP entries)
        string largeStepPath = Path.Combine(tempDir, "LargeStep.MbaDoc");
        CreateSyntheticMba(largeStepPath, zip =>
        {
            AddEntry(zip, "Parts/Enclosure.step", MultiBoardPreflight.HeavyUncachedStepBytesThreshold);
        });

        MbaArchiveStats? largeStep = MultiBoardPreflight.InspectMbaArchive(largeStepPath);
        Assert.NotNull(largeStep);
        Assert.Equal(1, largeStep!.UncachedStepCount);
        Assert.Equal(MultiBoardPreflight.HeavyUncachedStepBytesThreshold, largeStep.UncachedStepBytes);
        Assert.True(largeStep.ArchiveUncompressedBytes < MultiBoardPreflight.HeavyUncompressedBytesThreshold);
        Assert.True(largeStep.IsHeavy);
    }

    [Fact]
    public void PrjMbd_ini_parser_resolves_relative_quoted_and_deduplicated_mba_paths()
    {
        string projDir = Path.Combine(tempDir, "Sys", "Project");
        string asmDir = Path.Combine(tempDir, "Sys", "Assemblies");
        Directory.CreateDirectory(projDir);
        Directory.CreateDirectory(asmDir);

        string mbaA = Path.Combine(projDir, "Sub", "Main.MbaDoc");
        Directory.CreateDirectory(Path.GetDirectoryName(mbaA)!);
        string mbaB = Path.Combine(asmDir, "Alt.MbaDoc");

        string prjPath = Path.Combine(projDir, "System.PrjMbd");
        File.WriteAllText(prjPath, string.Join("\r\n", new[]
        {
            "[Design]",
            "Version=1.0",
            "; comment line",
            "[Document1]",
            "DocumentPath=System.MbsDoc",
            "[Document2]",
            "DocumentPath = \"Sub/Main.MbaDoc\"",
            "[Document3]",
            "documentpath=..\\Assemblies\\Alt.MbaDoc",
            "[Document4]",
            "DocumentPath=Sub\\Main.MbaDoc",
        }), Encoding.UTF8);

        var paths = MultiBoardPreflight.FindAssemblyPaths(prjPath);
        Assert.Equal(2, paths.Count);
        Assert.Equal(Path.GetFullPath(mbaA), paths[0], ignoreCase: true);
        Assert.Equal(Path.GetFullPath(mbaB), paths[1], ignoreCase: true);
    }

    [Fact]
    public async Task Mcp_instructions_guide_external_clients_to_x3_and_multiboard_safety()
    {
        Assert.Contains("get_session.companion_tools.x3.available", McpEndpoint.Instructions);
        Assert.Contains("x3 drc", McpEndpoint.Instructions);
        Assert.Contains("x3 timing", McpEndpoint.Instructions);
        Assert.Contains("x3 impedance", McpEndpoint.Instructions);
        Assert.Contains("x3 compile <project.PrjMbd>", McpEndpoint.Instructions);
        Assert.Contains("x3 inspect projects|system-nets|mba", McpEndpoint.Instructions);
        Assert.Contains("never auto-open closed .MbaDoc", McpEndpoint.Instructions, StringComparison.OrdinalIgnoreCase);
        Assert.Contains("get_multiboard_system", McpEndpoint.Instructions);

        using var host = new TestServer();
        string initBody = "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{\"protocolVersion\":\"2025-11-25\",\"capabilities\":{},\"clientInfo\":{\"name\":\"test\",\"version\":\"1\"}}}";
        (int status, string resp) = await host.SendAsync(
            "POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nContent-Type: application/json\r\n" +
            "Authorization: Bearer " + TestServer.Token + "\r\nContent-Length: " + Encoding.UTF8.GetByteCount(initBody) + "\r\n\r\n" + initBody);
        Assert.Equal(200, status);
        using JsonDocument doc = JsonDocument.Parse(resp);
        string instructions = doc.RootElement.GetProperty("result").GetProperty("instructions").GetString()!;
        Assert.Equal(McpEndpoint.Instructions, instructions);
    }

    [Fact]
    public void Terminal_default_prompt_quick_prompts_and_agent_guide_cover_multiboard_x3_workflow()
    {
        // DefaultSystemPrompt checks
        Assert.True(TerminalCliCatalog.DefaultSystemPrompt.Length <= 3200,
            "DefaultSystemPrompt length exceeded 3200: " + TerminalCliCatalog.DefaultSystemPrompt.Length);
        Assert.Contains("x3 impedance", TerminalCliCatalog.DefaultSystemPrompt);
        Assert.Contains("x3 compile <project.PrjMbd>", TerminalCliCatalog.DefaultSystemPrompt);
        Assert.Contains("x3 inspect projects|system-nets|mba", TerminalCliCatalog.DefaultSystemPrompt);
        Assert.Contains("Never auto-open closed .MbaDoc", TerminalCliCatalog.DefaultSystemPrompt);

        // BuiltInQuickPrompts checks (12 prompts including Multi-Board System Audit)
        Assert.Equal(12, TerminalPromptStore.BuiltInQuickPrompts.Count);
        QuickPromptItem mbPrompt = Assert.Single(
            TerminalPromptStore.BuiltInQuickPrompts,
            p => string.Equals(p.Title, "Multi-Board System Audit", StringComparison.Ordinal));
        Assert.True(mbPrompt.IsBuiltIn);
        Assert.True(mbPrompt.Prompt.Length <= 1100);
        Assert.Contains("x3 inspect mba", mbPrompt.Prompt);
        Assert.Contains("x3 compile", mbPrompt.Prompt);
        Assert.Contains("x3 inspect system-nets", mbPrompt.Prompt);
        Assert.Contains("get_multiboard_system", mbPrompt.Prompt);

        // AgentGuideCatalog checks
        AgentGuideCatalog.Section mbSection = Assert.Single(AgentGuideCatalog.GetSections("multiboard"));
        string mbText = string.Join(" ", mbSection.Tips);
        Assert.Contains("x3 compile <project.PrjMbd>", mbText);
        Assert.Contains("x3 inspect system-nets", mbText);
        Assert.Contains("x3 inspect mba", mbText);
        Assert.Contains(".xbf", mbText);
        Assert.Contains("409 mba_not_open", mbText);
        Assert.Contains("truncated: true", mbText);

        AgentGuideCatalog.Section amSection = Assert.Single(AgentGuideCatalog.GetSections("altium_monkey"));
        string amText = string.Join(" ", amSection.Tips);
        Assert.Contains("x3 compile <project.PrjMbd>", amText);
        Assert.Contains("x3 inspect projects", amText);
        Assert.Contains("x3 inspect system-nets", amText);
        Assert.Contains("x3 inspect mba", amText);
    }

    [Fact]
    public void Contract_schemas_accept_optional_project_warnings_and_mba_truncated()
    {
        string projectJson = """
        {
          "type": "agent_monkey.project_result",
          "version": "a0",
          "project": {
            "path": "C:\\Designs\\System\\System.PrjMbd",
            "name": "System.PrjMbd",
            "is_focused": true,
            "document_count": 2
          },
          "was_open": false,
          "warnings": ["Multi-Board pre-flight warning"]
        }
        """;
        ContractJson.Validate<ProjectResult>(StrictJson.Utf8(projectJson));

        string mbaJson = """
        {
          "type": "agent_monkey.mba_action_result",
          "version": "a0",
          "source": "live",
          "document_path": "C:\\Designs\\System\\Assembly.MbaDoc",
          "action": "measure_clearance",
          "dry_run": false,
          "part_count": 12,
          "clearance_mm": 1.25,
          "truncated": true,
          "notes": ["Measured clearance"],
          "warnings": ["Reached 30-second budget"]
        }
        """;
        ContractJson.Validate<ManageMultiBoardAssemblyResult>(StrictJson.Utf8(mbaJson));
    }

    private string WritePrjMbd(string fileName, params string[] documentPaths)
    {
        string path = Path.Combine(tempDir, fileName);
        var sb = new StringBuilder();
        sb.AppendLine("[Design]");
        sb.AppendLine("Version=1.0");
        for (int i = 0; i < documentPaths.Length; i++)
        {
            sb.AppendLine("[Document" + (i + 1) + "]");
            sb.AppendLine("DocumentPath=" + documentPaths[i]);
        }

        File.WriteAllText(path, sb.ToString(), Encoding.UTF8);
        return path;
    }

    private static void CreateSyntheticMba(string path, Action<ZipArchive> populate)
    {
        using var fs = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.None);
        using var zip = new ZipArchive(fs, ZipArchiveMode.Create, leaveOpen: false);
        populate(zip);
    }

    private static void AddEntry(ZipArchive zip, string fullName, long byteCount)
    {
        ZipArchiveEntry entry = zip.CreateEntry(fullName, CompressionLevel.Fastest);
        if (byteCount <= 0)
        {
            return;
        }

        using Stream s = entry.Open();
        byte[] chunk = new byte[Math.Min(65536, byteCount)];
        long remaining = byteCount;
        while (remaining > 0)
        {
            int toWrite = (int)Math.Min(chunk.Length, remaining);
            s.Write(chunk, 0, toWrite);
            remaining -= toWrite;
        }
    }
}
