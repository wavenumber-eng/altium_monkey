using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using AgentMonkey.Core.A365;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class A365HelpersTests
{
    [Fact]
    public void NormalizeGuid_SameGuid_and_IsNullOrZeroGuid_handle_braces_case_and_zero_guid()
    {
        Assert.Equal("A1B2C3D4-1111-2222-3333-444455556666", A365Helpers.NormalizeGuid(" {a1b2c3d4-1111-2222-3333-444455556666} "));
        Assert.True(A365Helpers.SameGuid("{a1b2c3d4-1111-2222-3333-444455556666}", "A1B2C3D4-1111-2222-3333-444455556666"));
        Assert.False(A365Helpers.SameGuid("", ""));
        Assert.False(A365Helpers.SameGuid("{aaa}", "{bbb}"));
        Assert.True(A365Helpers.IsNullOrZeroGuid(null));
        Assert.True(A365Helpers.IsNullOrZeroGuid("   "));
        Assert.True(A365Helpers.IsNullOrZeroGuid("{00000000-0000-0000-0000-000000000000}"));
        Assert.False(A365Helpers.IsNullOrZeroGuid("{11111111-0000-0000-0000-000000000000}"));
    }

    [Fact]
    public void FirstNonEmpty_skips_null_and_whitespace()
    {
        Assert.Equal("second", A365Helpers.FirstNonEmpty(null, "", "   ", " second ", "third"));
        Assert.Equal(string.Empty, A365Helpers.FirstNonEmpty(null, "", "  "));
    }

    [Theory]
    [InlineData(0, "open")]
    [InlineData(1, "resolved")]
    [InlineData(4, "status_4")]
    public void CanonicalCommentStatus_maps_known_and_unknown_values(int raw, string expected)
    {
        Assert.Equal(expected, A365Helpers.CanonicalCommentStatus(raw));
    }

    [Fact]
    public void MatchesCommentStatusFilter_handles_all_open_resolved()
    {
        Assert.True(A365Helpers.MatchesCommentStatusFilter("open", null));
        Assert.True(A365Helpers.MatchesCommentStatusFilter("resolved", "all"));
        Assert.True(A365Helpers.MatchesCommentStatusFilter("resolved", "*"));
        Assert.True(A365Helpers.MatchesCommentStatusFilter("open", "OPEN"));
        Assert.False(A365Helpers.MatchesCommentStatusFilter("resolved", "open"));
        Assert.True(A365Helpers.MatchesCommentStatusFilter("resolved", "resolved"));
    }

    [Theory]
    [InlineData("Up to date", "up_to_date")]
    [InlineData("Out of date", "out_of_date")]
    [InlineData("Newer revision available", "out_of_date")]
    [InlineData("Item not found", "not_found")]
    [InlineData("Offline", "offline")]
    [InlineData("Custom-Status", "custom_status")]
    [InlineData("", "")]
    public void NormalizeRevisionStatus_normalizes_altium_strings(string raw, string expected)
    {
        Assert.Equal(expected, A365Helpers.NormalizeRevisionStatus(raw));
    }

    [Theory]
    [InlineData("C:\\dl\\SYM-001.SchLib", "symbol")]
    [InlineData("C:\\dl\\FP-001.PcbLib", "footprint")]
    [InlineData("C:\\dl\\pkg.STEP", "model_3d")]
    [InlineData("C:\\dl\\pkg.stp", "model_3d")]
    [InlineData("C:\\dl\\datasheet.pdf", "datasheet")]
    [InlineData("C:\\dl\\part.CmpLib", "component")]
    [InlineData("C:\\dl\\model.ckt", "simulation")]
    [InlineData("C:\\dl\\stack.xml", "stackup")]
    [InlineData("C:\\dl\\bom.BomDoc", "bom")]
    [InlineData("C:\\dl\\preview.png", "image")]
    [InlineData("C:\\dl\\diagram.svg", "image")]
    [InlineData("C:\\dl\\fab.OutJob", "outjob")]
    [InlineData("C:\\dl\\unknown.bin", "other")]
    [InlineData("", "other")]
    public void ClassifyDownloadedFileKind_maps_extensions(string path, string expected)
    {
        Assert.Equal(expected, A365Helpers.ClassifyDownloadedFileKind(path));
    }

    [Theory]
    [InlineData("CMP-00123-1", "item", "CMP-00123-1")]
    [InlineData("..\\..\\evil/name:test", "item", "evil_name_test")]
    [InlineData("a..b", "item", "a_b")]
    [InlineData("{A1B2-C3D4}", "item", "A1B2-C3D4")]
    [InlineData("CON", "item", "item")]
    [InlineData("CON.txt", "item", "item")]
    [InlineData("NUL.SchLib", "item", "item")]
    [InlineData("COM1", "fallback", "fallback")]
    [InlineData("LPT9.dat", "fallback", "fallback")]
    [InlineData("   ", "custom", "custom")]
    [InlineData(null, "custom", "custom")]
    public void SanitizePathSegment_prevents_traversal_and_reserved_names(string? raw, string fallback, string expected)
    {
        Assert.Equal(expected, A365Helpers.SanitizePathSegment(raw, fallback));
    }

    [Fact]
    public void SanitizePathSegment_rechecks_reserved_names_after_truncation()
    {
        // 81+ chars that truncate down to "CON" after Trimming trailing underscores
        string tricky = "CON" + new string('_', 80) + "X";
        Assert.Equal("item", A365Helpers.SanitizePathSegment(tricky));

        string longValid = new string('A', 120);
        Assert.Equal(80, A365Helpers.SanitizePathSegment(longValid).Length);
    }

    [Theory]
    [InlineData("C:\\work\\downloads", true)]
    [InlineData("D:/work/downloads/sub", true)]
    [InlineData("C:\\work\\..\\escape", false)]
    [InlineData("C:\\work\\.\\sub", false)]
    [InlineData("C:/work/.. ", false)]
    [InlineData("\\\\server\\share\\exfil", false)]
    [InlineData("//server/share/exfil", false)]
    [InlineData("\\\\?\\C:\\work", false)]
    [InlineData("\\\\.\\C:\\work", false)]
    [InlineData("C:\\work\\dir:stream", false)]
    [InlineData("C:relative", false)]
    [InlineData("\\root-relative", false)]
    [InlineData("relative\\folder", false)]
    [InlineData("", false)]
    [InlineData(null, false)]
    public void IsSafeDestinationDirectory_enforces_local_drive_root_and_no_traversal(string? path, bool expected)
    {
        Assert.Equal(expected, A365Helpers.IsSafeDestinationDirectory(path));
    }

    [Fact]
    public void IsPathUnderDirectory_and_PathsOverlap_work_accurately()
    {
        Assert.True(A365Helpers.IsPathUnderDirectory(@"C:\work\out\sub\a.SchLib", @"C:\work\out"));
        Assert.False(A365Helpers.IsPathUnderDirectory(@"C:\work\out2\a.SchLib", @"C:\work\out"));
        Assert.False(A365Helpers.IsPathUnderDirectory(@"C:\work\out\..\other\a.SchLib", @"C:\work\out"));

        Assert.True(A365Helpers.PathsOverlap(@"C:\cache\vault", @"C:\cache\vault\sub"));
        Assert.True(A365Helpers.PathsOverlap(@"C:\cache\vault\sub", @"C:\cache\vault"));
        Assert.True(A365Helpers.PathsOverlap(@"C:\cache\vault", @"C:\cache\vault"));
        Assert.False(A365Helpers.PathsOverlap(@"C:\cache\vault", @"C:\cache\vault2"));
    }

    [Theory]
    [InlineData(null, "all")]
    [InlineData("", "all")]
    [InlineData("all", "all")]
    [InlineData("*", "all")]
    [InlineData("item", "item")]
    [InlineData("components", "item")]
    [InlineData("eObjectClass_Item", "item")]
    [InlineData("item_revision", "item_revision")]
    [InlineData("revision", "item_revision")]
    [InlineData("folder", "folder")]
    [InlineData("folders", "folder")]
    [InlineData("bogus_kind", "")]
    public void CanonicalObjectClassFilter_maps_supported_tokens(string? raw, string expected)
    {
        Assert.Equal(expected, A365Helpers.CanonicalObjectClassFilter(raw));
    }

    [Fact]
    public void CommentAnchor_roundtrips_point_area_external_camelCase_and_truncates_overlong_fields()
    {
        var anchor = new CommentAnchorInfo(
            DocumentPath: @"C:\work\Power.SchDoc",
            DocumentName: null,
            ObjectId: "UID123",
            Designator: "U1",
            X: 120.5,
            Y: 45.25,
            AreaX1: 10,
            AreaY1: 20,
            AreaX2: 30,
            AreaY2: 40,
            Units: "mil");

        string encoded = A365Helpers.BuildCommentThreadData(anchor, "extra-meta");
        Assert.Contains("\"raw\":\"extra-meta\"", encoded);
        CommentAnchorInfo? parsed = A365Helpers.TryParseCommentAnchor(encoded);

        Assert.NotNull(parsed);
        Assert.Equal(@"C:\work\Power.SchDoc", parsed!.DocumentPath);
        Assert.Equal("Power.SchDoc", parsed.DocumentName);
        Assert.Equal("UID123", parsed.ObjectId);
        Assert.Equal("U1", parsed.Designator);
        Assert.Equal(120.5, parsed.X);
        Assert.Equal(45.25, parsed.Y);
        Assert.Equal(10, parsed.AreaX1);
        Assert.Equal(40, parsed.AreaY2);
        Assert.Equal("mil", parsed.Units);

        // Null anchor preserves raw data or defaults to "{}"
        Assert.Equal("{}", A365Helpers.BuildCommentThreadData(null, null));
        Assert.Equal("{\"x\":1}", A365Helpers.BuildCommentThreadData(null, " {\"x\":1} "));

        // External Altium camelCase JSON & overlong fields truncate cleanly to schema limits
        string overlongUnits = new string('u', 40);
        string external = "{\"documentName\":\"Sheet1.SchDoc\",\"uniqueId\":\"ABC\",\"units\":\"" + overlongUnits + "\"}";
        CommentAnchorInfo? extParsed = A365Helpers.TryParseCommentAnchor(external);
        Assert.NotNull(extParsed);
        Assert.Equal("Sheet1.SchDoc", extParsed!.DocumentName);
        Assert.Equal("ABC", extParsed.ObjectId);
        Assert.Equal(16, extParsed.Units!.Length);

        Assert.Null(A365Helpers.TryParseCommentAnchor(null));
        Assert.Null(A365Helpers.TryParseCommentAnchor("not-json"));
        Assert.Null(A365Helpers.TryParseCommentAnchor("[1,2,3]"));
        Assert.Null(A365Helpers.TryParseCommentAnchor("{}"));
    }

    [Fact]
    public void MatchesParameterFilters_covers_all_combinations()
    {
        var parameters = new List<(string Name, string Value)>
        {
            ("Manufacturer", "Texas Instruments"),
            ("Package", "QFN-48"),
            ("Value", "10k"),
            ("Value", "10k 1%"),
        };

        Assert.True(A365Helpers.MatchesParameterFilters(parameters, null));
        Assert.True(A365Helpers.MatchesParameterFilters(parameters, new List<CloudParameterFilterSpec>()));
        Assert.True(A365Helpers.MatchesParameterFilters(parameters, new[]
        {
            new CloudParameterFilterSpec("manufacturer", null, "texas"),
            new CloudParameterFilterSpec("package", "qfn-48", null),
            new CloudParameterFilterSpec("value", null, null), // existence check
            new CloudParameterFilterSpec("   ", "ignored", null),
        }));
        Assert.True(A365Helpers.MatchesParameterFilters(parameters, new[]
        {
            new CloudParameterFilterSpec("value", "10k 1%", "1%"),
        }));
        Assert.False(A365Helpers.MatchesParameterFilters(parameters, new[]
        {
            new CloudParameterFilterSpec("package", "SOIC-8", null),
        }));
        Assert.False(A365Helpers.MatchesParameterFilters(parameters, new[]
        {
            new CloudParameterFilterSpec("MissingParam", null, null),
        }));
    }

    [Fact]
    public void FormatOleDateUtc_formats_exact_utc_without_local_timezone_shift()
    {
        Assert.Equal(string.Empty, A365Helpers.FormatOleDateUtc(0));
        Assert.Equal(string.Empty, A365Helpers.FormatOleDateUtc(double.NaN));
        Assert.Equal(string.Empty, A365Helpers.FormatOleDateUtc(double.PositiveInfinity));
        // 45658.5 in OLE Automation date = 2025-01-01T12:00:00.0000000Z exactly.
        Assert.Equal("2025-01-01T12:00:00.0000000Z", A365Helpers.FormatOleDateUtc(45658.5));
    }

    [Fact]
    public async Task Slice_A_cloud_tools_validate_input_boundaries_before_ui_queue()
    {
        using var host = new TestServer();

        string[] invalidGetCloudItem =
        {
            "{\"unknown_field\":true}",
            "{\"hrid\":\"CMP-1\",\"bom_max_levels\":0}",
            "{\"hrid\":\"CMP-1\",\"bom_max_levels\":9}",
            "{\"hrid\":\"CMP-1\",\"where_used_limit\":0}",
            "{\"hrid\":\"CMP-1\",\"where_used_limit\":201}",
        };
        foreach (string payload in invalidGetCloudItem)
        {
            (int status, string body) = await host.PostAsync("get_cloud_item", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidDownload =
        {
            "{\"hrid\":\"CMP-1\"}", // missing destination_dir
            "{\"hrid\":\"CMP-1\",\"destination_dir\":\"\"}",
            "{\"hrid\":\"CMP-1\",\"destination_dir\":\"C:\\\\dl\",\"file_types\":[\"bogus\"]}",
            "{\"hrid\":\"CMP-1\",\"destination_dir\":\"C:\\\\dl\",\"file_types\":[\"design\",\"released\",\"bom\",\"images\",\"extra\"]}",
            "{\"hrid\":\"CMP-1\",\"destination_dir\":\"C:\\\\dl\",\"unknown\":1}",
        };
        foreach (string payload in invalidDownload)
        {
            (int status, string body) = await host.PostAsync("download_cloud_item", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidBrowse =
        {
            "{}",
            "{\"action\":\"\"}",
            "{\"action\":\"folders\",\"page_index\":-1}",
            "{\"action\":\"folders\",\"page_index\":1001}",
            "{\"action\":\"folders\",\"limit\":0}",
            "{\"action\":\"folders\",\"limit\":201}",
        };
        foreach (string payload in invalidBrowse)
        {
            (int status, string body) = await host.PostAsync("browse_cloud_workspace", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidSearch =
        {
            "{\"query\":\"res\",\"page_index\":1001}",
            "{\"query\":\"res\",\"max_parameters\":0}",
            "{\"query\":\"res\",\"max_parameters\":201}",
            "{\"query\":\"res\",\"parameter_filters\":[{\"equals\":\"10k\"}]}",
        };
        foreach (string payload in invalidSearch)
        {
            (int status, string body) = await host.PostAsync("search_cloud_components", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        (int sAnchor, string bAnchor) = await host.PostAsync("manage_comments", "{\"project_path\":\"C:\\\\p.PrjPcb\",\"action\":\"create_thread\",\"text\":\"hi\",\"anchor\":{\"bogus\":1}}");
        Assert.Equal(400, sAnchor);
        Assert.Contains("invalid_input", bAnchor);
    }

    [Fact]
    public async Task Slice_A_output_schemas_accept_full_a365_payloads_including_design_object_and_download_sizes()
    {
        using var host = new TestServer(configure: handlers =>
        {
        handlers["query_objects"] = (_, w) =>
        {
            w.WriteStartObject();
            w.WriteString("type", "agent_monkey.objects");
            w.WriteString("version", "a0");
            w.WriteString("source", "live");
            w.WritePropertyName("document");
            w.WriteStartObject();
            w.WriteString("path", @"C:\work\Power.SchDoc");
            w.WriteString("kind", "sheet");
            w.WriteString("units", "mil");
            w.WriteString("origin", "sheet_corner");
            w.WritePropertyName("extent");
            w.WriteStartObject();
            w.WriteNumber("left", 0); w.WriteNumber("bottom", 0); w.WriteNumber("right", 1000); w.WriteNumber("top", 1000);
            w.WriteEndObject();
            w.WriteEndObject();
            w.WriteNumber("total", 1);
            w.WriteNumber("offset", 0);
            w.WriteBoolean("has_more", false);
            w.WriteStartArray("objects");
            w.WriteStartObject();
            w.WriteString("id", "U1_UID");
            w.WriteString("kind", "component");
            w.WriteString("parent", "");
            w.WriteString("designator", "U1");
            w.WriteString("vault_guid", "V-1");
            w.WriteString("item_guid", "I-1");
            w.WriteString("revision_guid", "R-1");
            w.WriteString("revision_hrid", "CMP-001-1");
            w.WriteString("revision_state", "Production");
            w.WriteString("revision_status", "up_to_date");
            w.WriteEndObject();
            w.WriteEndArray();
            w.WriteStartArray("warnings");
            w.WriteEndArray();
            w.WriteEndObject();
        };
        handlers["download_cloud_item"] = (_, w) =>
        {
            w.WriteStartObject();
            w.WriteString("type", "agent_monkey.cloud_download_result");
            w.WriteString("version", "a0");
            w.WriteString("source", "live");
            w.WriteBoolean("signed_in", true);
            w.WriteBoolean("connected", true);
            w.WriteBoolean("cached_only", false);
            w.WriteString("vault_guid", "V-1");
            w.WriteString("item_guid", "I-1");
            w.WriteString("revision_guid", "R-1");
            w.WriteString("hrid", "CMP-001-1");
            w.WriteString("destination_dir", @"C:\work\dl");
            w.WriteStartArray("files");
            w.WriteStartObject();
            w.WriteString("path", @"C:\work\dl\SYM-1\sym.SchLib");
            w.WriteString("file_name", "sym.SchLib");
            w.WriteString("kind", "symbol");
            w.WriteNumber("size_bytes", 123456L);
            w.WriteString("source_item_guid", "I-SYM");
            w.WriteString("source_revision_guid", "R-SYM");
            w.WriteString("source_hrid", "SYM-1");
            w.WriteString("relation", "linked_model");
            w.WriteBoolean("from_cache", true);
            w.WriteEndObject();
            w.WriteEndArray();
            w.WriteStartArray("warnings");
            w.WriteEndArray();
            w.WriteEndObject();
        };
        handlers["get_cloud_item"] = (_, w) =>
        {
            w.WriteStartObject();
            w.WriteString("type", "agent_monkey.cloud_item");
            w.WriteString("version", "a0");
            w.WriteString("source", "live");
            w.WriteBoolean("signed_in", true);
            w.WriteBoolean("connected", true);
            w.WriteBoolean("cached_only", false);
            w.WriteString("vault_guid", "V-1");
            w.WriteString("item_guid", "I-1");
            w.WriteString("hrid", "CMP-001");
            w.WriteString("description", "Buck Regulator");
            w.WriteString("content_type_guid", "CT-1");
            w.WriteString("folder_guid", "F-1");
            w.WriteString("lifecycle_definition_guid", "LD-1");
            w.WriteString("revision_naming_scheme_guid", "RN-1");
            w.WriteString("created_by", "Alice");
            w.WriteString("created_at", "2025-01-01T12:00:00.0000000Z");
            w.WriteString("modified_by", "Alice");
            w.WriteString("modified_at", "2025-01-01T12:00:00.0000000Z");
            w.WriteStartArray("revisions"); w.WriteEndArray();
            w.WriteStartArray("parameters"); w.WriteEndArray();
            w.WriteStartArray("links"); w.WriteEndArray();
            w.WriteStartArray("data_files"); w.WriteEndArray();
            w.WriteStartArray("state_history"); w.WriteEndArray();
            w.WriteStartArray("tags"); w.WriteEndArray();
            w.WriteStartArray("bom_nodes"); w.WriteEndArray();
            w.WriteNumber("where_used_total", 0);
            w.WriteStartArray("where_used"); w.WriteEndArray();
            w.WriteStartArray("warnings"); w.WriteEndArray();
            w.WriteEndObject();
        };
        handlers["browse_cloud_workspace"] = (_, w) =>
        {
            w.WriteStartObject();
            w.WriteString("type", "agent_monkey.cloud_workspace_browse");
            w.WriteString("version", "a0");
            w.WriteString("source", "live");
            w.WriteString("action", "folders");
            w.WriteBoolean("signed_in", true);
            w.WriteBoolean("connected", true);
            w.WriteBoolean("cached_only", false);
            w.WriteString("vault_guid", "V-1");
            w.WriteNumber("total_count", 1);
            w.WriteNumber("returned", 1);
            w.WriteBoolean("truncated", false);
            w.WriteStartArray("folders");
            w.WriteStartObject();
            w.WriteString("guid", "F-1");
            w.WriteString("parent_folder_guid", "");
            w.WriteString("hrid", "Components");
            w.WriteString("description", "");
            w.WriteString("folder_type_guid", "FT-1");
            w.WriteString("folder_type_hrid", "Components");
            w.WriteString("naming_scheme", "CMP-{00000}");
            w.WriteBoolean("can_read", true);
            w.WriteBoolean("can_create", true);
            w.WriteBoolean("can_update", true);
            w.WriteBoolean("can_delete", false);
            w.WriteBoolean("is_shared", false);
            w.WriteEndObject();
            w.WriteEndArray();
            w.WriteStartArray("warnings"); w.WriteEndArray();
            w.WriteEndObject();
        };
        });

        (int qStatus, string qBody) = await host.PostAsync("query_objects", "{\"document_path\":\"C:\\\\work\\\\Power.SchDoc\"}");
        Assert.Equal(200, qStatus);
        using (JsonDocument qDoc = JsonDocument.Parse(qBody))
        {
            Assert.Equal("up_to_date", qDoc.RootElement.GetProperty("objects")[0].GetProperty("revision_status").GetString());
        }

        (int dStatus, string dBody) = await host.PostAsync("download_cloud_item", "{\"hrid\":\"CMP-001\",\"destination_dir\":\"C:\\\\work\\\\dl\"}");
        Assert.Equal(200, dStatus);
        using (JsonDocument dDoc = JsonDocument.Parse(dBody))
        {
            Assert.Equal(123456L, dDoc.RootElement.GetProperty("files")[0].GetProperty("size_bytes").GetInt64());
        }

        (int gStatus, _) = await host.PostAsync("get_cloud_item", "{\"hrid\":\"CMP-001\"}");
        Assert.Equal(200, gStatus);

        (int bStatus, _) = await host.PostAsync("browse_cloud_workspace", "{\"action\":\"folders\"}");
        Assert.Equal(200, bStatus);
    }

    [Theory]
    [InlineData("ptCloudVCS", "cloud_vcs")]
    [InlineData("ptGit", "git")]
    [InlineData("ptSVN", "svn")]
    [InlineData("ptSharpSVN", "svn")]
    [InlineData("ptCVS", "cvs")]
    [InlineData("ptISR", "isr")]
    [InlineData("ptPerforce", "perforce")]
    [InlineData("ptNone", "none")]
    [InlineData("", "none")]
    public void CanonicalVcsProvider_maps_provider_enums(string raw, string expected)
    {
        Assert.Equal(expected, A365Helpers.CanonicalVcsProvider(raw));
    }

    [Fact]
    public void CanonicalVcsStatusTokens_maps_and_deduplicates_flags()
    {
        List<string> tokens = A365Helpers.CanonicalVcsStatusTokens(new[]
        {
            "vcsControlled", "vcsModified", "vcsByMe", "vcsModified", "vcsConflicting",
            "vcsLocked", "vcsAdded", "vcsDeleted", "vcsOutOfDate", "vcsMissing",
            "vcsUpdated", "vcsRenamed", "vcsMerged", "vcsCustomFlag", ""
        });
        Assert.Equal(
            new[]
            {
                "controlled", "modified", "locked_by_me", "conflicting",
                "locked", "added", "deleted", "out_of_date", "missing",
                "updated", "renamed", "merged", "customflag"
            },
            tokens);
    }

    [Theory]
    [InlineData("C:\\work\\Board.PrjPcb", true)]
    [InlineData("C:\\work\\Outputs.OutJob", true)]
    [InlineData("C:\\work\\data.json", true)]
    [InlineData("C:\\work\\Main.SchDoc", false)]
    [InlineData("C:\\work\\Main.PcbDoc", false)]
    public void IsTextDiffableFile_distinguishes_text_from_binary_cad_files(string path, bool expected)
    {
        Assert.Equal(expected, A365Helpers.IsTextDiffableFile(path));
    }

    [Theory]
    [InlineData("https://alice:secret@git.example.com/org/repo.git", "https://git.example.com/org/repo.git")]
    [InlineData("https://token@git.example.com:443/org/repo.git", "https://git.example.com/org/repo.git")]
    [InlineData("https://alice:pw@git.example.com:8443/org/repo.git", "https://git.example.com:8443/org/repo.git")]
    [InlineData("https://git.example.com/org/repo.git", "https://git.example.com/org/repo.git")]
    [InlineData(@"C:\work\Board.PrjPcb", @"C:\work\Board.PrjPcb")]
    [InlineData("", "")]
    public void StripUrlCredentials_removes_userinfo_without_altering_local_paths(string raw, string expected)
    {
        Assert.Equal(expected, A365Helpers.StripUrlCredentials(raw));
    }

    [Theory]
    [InlineData("abc123def456", true)]
    [InlineData("42", true)]
    [InlineData("HEAD~1", true)]
    [InlineData("refs/heads/main", true)]
    [InlineData("v1.2.3-rc1", true)]
    [InlineData("-flag", false)]
    [InlineData("--upload-pack=calc", false)]
    [InlineData("HEAD..main", false)]
    [InlineData("rev with space", false)]
    [InlineData("abc;whoami", false)]
    [InlineData("abc|cmd", false)]
    [InlineData("", false)]
    public void IsValidVcsRevisionToken_blocks_injection_and_accepts_normal_refs(string raw, bool expected)
    {
        Assert.Equal(expected, A365Helpers.IsValidVcsRevisionToken(raw));
    }

    [Theory]
    [InlineData(@"C:\work\Board.PrjPcb", true)]
    [InlineData(@"C:\", false)]
    [InlineData(@"C:/", false)]
    [InlineData(@"C:\work\CON", false)]
    [InlineData(@"C:\work\a*b.txt", false)]
    [InlineData(@"C:\work\foo.", false)]
    [InlineData(@"\\server\share\Board.PrjPcb", false)]
    [InlineData(@"\\?\C:\work\Board.PrjPcb", false)]
    [InlineData(@"C:\work\..\secret.txt", false)]
    [InlineData(@"C:\work\file.txt:ads", false)]
    [InlineData("Board.PrjPcb", false)]
    public void IsSafeLocalFilePath_enforces_local_drive_containment_rules(string path, bool expected)
    {
        Assert.Equal(expected, A365Helpers.IsSafeLocalFilePath(path));
    }

    [Theory]
    [InlineData(@"C:\work\Board.PrjPcb", ".PrjPcb")]
    [InlineData(@"C:\work\bad.txt:ads", ".txt")]
    [InlineData(@"C:\work\noext", "")]
    [InlineData(@"C:\work\long.12345678901234567890", ".123456789012345")]
    public void SanitizeFileExtension_cleans_extensions_safely(string path, string expected)
    {
        Assert.Equal(expected, A365Helpers.SanitizeFileExtension(path));
    }

    [Fact]
    public void ComputeSha256Hex_hashes_known_and_empty_files_and_handles_missing()
    {
        string tempDir = Path.Combine(Path.GetTempPath(), "agent-monkey-sha-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tempDir);
        try
        {
            string emptyFile = Path.Combine(tempDir, "empty.bin");
            File.WriteAllBytes(emptyFile, Array.Empty<byte>());
            Assert.Equal(
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                A365Helpers.ComputeSha256Hex(emptyFile));

            string abcFile = Path.Combine(tempDir, "abc.txt");
            File.WriteAllText(abcFile, "abc", System.Text.Encoding.ASCII);
            Assert.Equal(
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
                A365Helpers.ComputeSha256Hex(abcFile));

            Assert.Equal(string.Empty, A365Helpers.ComputeSha256Hex(Path.Combine(tempDir, "missing.bin")));
        }
        finally
        {
            Directory.Delete(tempDir, recursive: true);
        }
    }

    [Fact]
    public void ComputeCompactTextDiff_covers_lcs_fallback_crlf_empty_and_oversized_single_line()
    {
        (int add, int rem, bool trunc, string diff) = A365Helpers.ComputeCompactTextDiff(
            "line1\r\nline2\rline3\n",
            "line1\nline2_edited\nline3\nline4\n",
            maxChars: 1000);
        Assert.Equal(2, add);
        Assert.Equal(1, rem);
        Assert.False(trunc);
        Assert.Contains("-line2", diff);
        Assert.Contains("+line2_edited", diff);
        Assert.Contains("+line4", diff);

        // Identical / empty inputs
        (int a0, int r0, bool t0, string d0) = A365Helpers.ComputeCompactTextDiff("same\nline", "same\nline", maxChars: 1000);
        Assert.Equal(0, a0);
        Assert.Equal(0, r0);
        Assert.False(t0);
        Assert.Equal(string.Empty, d0);

        // maxChars < 256 clamp & oversized single line must still emit a non-empty prefix slice
        string hugeLine = new string('X', 5000);
        (int aHuge, int rHuge, bool tHuge, string dHuge) = A365Helpers.ComputeCompactTextDiff("", hugeLine, maxChars: 10);
        Assert.Equal(1, aHuge);
        Assert.Equal(0, rHuge);
        Assert.True(tHuge);
        Assert.NotEmpty(dHuge);
        Assert.StartsWith("+X", dHuge);
        Assert.True(dHuge.Length <= 256);

        // > 800 lines exercises BuildSimpleLineDiff fallback
        string bigBase = string.Join("\n", Enumerable.Range(1, 850).Select(i => "row_" + i));
        string bigTarget = string.Join("\n", Enumerable.Range(1, 850).Select(i => i == 420 ? "row_420_changed" : "row_" + i));
        (int aBig, int rBig, bool tBig, string dBig) = A365Helpers.ComputeCompactTextDiff(bigBase, bigTarget, maxChars: 4000);
        Assert.Equal(1, aBig);
        Assert.Equal(1, rBig);
        Assert.False(tBig);
        Assert.Contains("-row_420", dBig);
        Assert.Contains("+row_420_changed", dBig);
    }

    [Fact]
    public async Task Slice_B_managed_projects_and_vcs_schemas_validate_inputs_and_outputs()
    {
        using var host = new TestServer(configure: handlers =>
        {
            handlers["list_managed_projects"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.managed_projects");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteBoolean("signed_in", true);
                w.WriteBoolean("connected", true);
                w.WriteBoolean("cached_only", false);
                w.WriteNumber("page_index", 0);
                w.WriteNumber("total_count", 1);
                w.WriteNumber("returned", 1);
                w.WriteBoolean("truncated", false);
                w.WriteStartArray("projects");
                w.WriteStartObject();
                w.WriteString("guid", "P-1");
                w.WriteString("hrid", "PRJ-001");
                w.WriteString("name", "SensorBoard");
                w.WriteString("description", "Demo");
                w.WriteString("project_type", "PCB");
                w.WriteString("access_type", "private");
                w.WriteBoolean("can_download", true);
                w.WriteString("repository_guid", "R-1");
                w.WriteString("repository_path", "/projects/sensor");
                w.WriteString("source_project_guid", "");
                w.WriteString("project_url", "https://workspace.example/projects/P-1");
                w.WriteString("local_path", @"C:\work\SensorBoard");
                w.WriteString("created_by", "Alice");
                w.WriteString("created_by_guid", "U-1");
                w.WriteString("created_at", "2025-01-01T12:00:00.0000000Z");
                w.WriteString("modified_by", "Alice");
                w.WriteString("modified_by_guid", "U-1");
                w.WriteString("modified_at", "2025-01-01T12:00:00.0000000Z");
                w.WriteNumber("permissions", 7);
                w.WriteStartArray("parameters");
                w.WriteStartObject();
                w.WriteString("name", "Revision");
                w.WriteString("value", "A");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("items");
                w.WriteStartObject();
                w.WriteString("guid", "I-1");
                w.WriteString("hrid", "ITEM-001");
                w.WriteString("relative_path", "Board.PcbDoc");
                w.WriteNumber("status", 1);
                w.WriteString("revision", "abc123");
                w.WriteString("modified_at", "2025-01-01T12:00:00.0000000Z");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("sharing");
                w.WriteStartObject();
                w.WriteString("trustee_guid", "U-2");
                w.WriteString("trustee_name", "Bob");
                w.WriteNumber("trustee_type", 1);
                w.WriteNumber("access_rights", 3);
                w.WriteString("modified_at", "2025-01-01T12:00:00.0000000Z");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
            handlers["get_vcs_status"] = (req, w) =>
            {
                bool binaryDiff = req.TryGetProperty("document_path", out JsonElement dp) &&
                    (dp.GetString() ?? "").EndsWith(".PcbDoc", StringComparison.OrdinalIgnoreCase);
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.vcs_status");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("project_path", @"C:\work\Board.PrjPcb");
                w.WriteString("action", "diff");
                w.WriteBoolean("vcs_active", true);
                w.WriteBoolean("connected", true);
                w.WriteString("provider", "git");
                w.WriteString("project_name", "Board");
                w.WriteString("repository_root", "https://workspace.example/git/board");
                w.WriteString("working_copy_root", @"C:\work");
                w.WriteString("user_name", "alice");
                w.WriteString("current_revision", "abc123");
                w.WriteString("merge_base_revision", "abc120");
                w.WriteBoolean("working_copy_modified", true);
                w.WriteBoolean("needs_update", false);
                w.WriteNumber("ahead_count", 1);
                w.WriteNumber("behind_count", 0);
                w.WriteStartArray("documents");
                w.WriteStartObject();
                w.WriteString("path", @"C:\work\Board.PrjPcb");
                w.WriteString("name", "Board.PrjPcb");
                w.WriteString("kind", "PCB");
                w.WriteStartArray("statuses");
                w.WriteStringValue("controlled");
                w.WriteStringValue("modified");
                w.WriteEndArray();
                w.WriteString("revision", "abc123");
                w.WriteString("repository_location", "/Board.PrjPcb");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("revisions");
                w.WriteStartObject();
                w.WriteString("revision", "abc123");
                w.WriteString("author", "alice");
                w.WriteString("date", "2025-01-01T12:00:00.0000000Z");
                w.WriteString("comment", "Update power stage");
                w.WriteBoolean("checked_out", true);
                w.WriteString("lifecycle_phase", "Design");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WritePropertyName("diff");
                w.WriteStartObject();
                w.WriteString("document_path", binaryDiff ? @"C:\work\Board.PcbDoc" : @"C:\work\Board.PrjPcb");
                w.WriteString("base_revision", "abc120");
                w.WriteString("target_revision", "working_copy");
                w.WriteBoolean("is_binary", binaryDiff);
                w.WriteBoolean("changed", true);
                w.WriteNumber("base_size_bytes", 1024L);
                w.WriteNumber("target_size_bytes", 1040L);
                w.WriteString("base_sha256", "aaa");
                w.WriteString("target_sha256", "bbb");
                if (!binaryDiff)
                {
                    w.WriteNumber("added_lines", 1);
                    w.WriteNumber("removed_lines", 0);
                    w.WriteBoolean("truncated", false);
                    w.WriteString("diff_text", "+AddedLine\n");
                }
                w.WriteEndObject();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
        });

        // Negative boundary checks must reject before UI invocation
        string[] invalidManaged =
        {
            "{\"page_index\":-1}",
            "{\"page_index\":1001}",
            "{\"limit\":0}",
            "{\"limit\":201}",
            "{\"unknown\":true}",
        };
        foreach (string payload in invalidManaged)
        {
            (int status, string body) = await host.PostAsync("list_managed_projects", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidVcs =
        {
            "{\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"action\":\"bogus\"}",
            "{\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"action\":\"fetch\"}",
            "{\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"max_revisions\":0}",
            "{\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"max_revisions\":201}",
            "{\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"max_diff_chars\":255}",
            "{\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"max_diff_chars\":200001}",
            "{\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"extra\":1}",
        };
        foreach (string payload in invalidVcs)
        {
            (int status, string body) = await host.PostAsync("get_vcs_status", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        Assert.Equal(0, host.Invoker.Started);

        // Positive full round-trip checks
        (int s1, string b1) = await host.PostAsync("list_managed_projects", "{\"limit\":25,\"include_items\":true,\"include_sharing\":true}");
        Assert.Equal(200, s1);
        Assert.Contains("trustee_name", b1);

        (int s2, string b2) = await host.PostAsync("get_vcs_status", "{\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"action\":\"diff\",\"document_path\":\"C:\\\\work\\\\Board.PrjPcb\"}");
        Assert.Equal(200, s2);
        Assert.Contains("base_size_bytes", b2);
        Assert.Contains("working_copy_modified", b2);

        (int s3, string b3) = await host.PostAsync("get_vcs_status", "{\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"action\":\"diff\",\"document_path\":\"C:\\\\work\\\\Board.PcbDoc\"}");
        Assert.Equal(200, s3);
        Assert.Contains("\"is_binary\":true", b3);
    }

    [Theory]
    [InlineData("ttLyfeCycleChangeRequest", "lifecycle")]
    [InlineData("ttPartRequest", "part_request")]
    [InlineData("ttUnknow", "unknown")]
    [InlineData("ttCustom", "custom")]
    [InlineData("tt", "tt")]
    [InlineData("", "unknown")]
    [InlineData(null, "unknown")]
    public void CanonicalTaskType_handles_delphi_typo_and_tokens(string? raw, string expected)
    {
        Assert.Equal(expected, A365Helpers.CanonicalTaskType(raw));
    }

    [Theory]
    [InlineData("stAwaiting", "awaiting")]
    [InlineData("stAwating", "awaiting")]
    [InlineData("stInProgress", "in_progress")]
    [InlineData("stApproved", "approved")]
    [InlineData("stRejected", "rejected")]
    [InlineData("stCancelled", "cancelled")]
    [InlineData("stCanceled", "cancelled")]
    [InlineData("stCompleted", "completed")]
    [InlineData("stUnknow", "unknown")]
    [InlineData("stCustom", "custom")]
    [InlineData("st", "st")]
    [InlineData(null, "unknown")]
    public void CanonicalTaskState_maps_enum_names(string? raw, string expected)
    {
        Assert.Equal(expected, A365Helpers.CanonicalTaskState(raw));
    }

    [Theory]
    [InlineData("uatDirectChangeTransition", "direct_change_transition")]
    [InlineData("uatCreateTask", "create_task")]
    [InlineData("uatApproveRejectTask", "approve_reject_task")]
    [InlineData("uatCancelTask", "cancel_task")]
    [InlineData("uatDeleteTask", "delete_task")]
    [InlineData("uatNoActions", "no_actions")]
    [InlineData("uatRemind", "remind")]
    [InlineData("uatUnknow", "unknown")]
    [InlineData("uatCustom", "custom")]
    [InlineData("uat", "uat")]
    [InlineData(null, "unknown")]
    public void CanonicalTaskUserAction_maps_enum_names(string? raw, string expected)
    {
        Assert.Equal(expected, A365Helpers.CanonicalTaskUserAction(raw));
    }

    [Theory]
    [InlineData("{A1B2C3D4-1111-2222-3333-444455556666}", true)]
    [InlineData("a1b2c3d4-1111-2222-3333-444455556666", true)]
    [InlineData("00000000-0000-0000-0000-000000000000", false)]
    [InlineData("{00000000-0000-0000-0000-000000000000}", false)]
    [InlineData("CMP-00123", false)]
    [InlineData("", false)]
    [InlineData(null, false)]
    public void IsValidNonZeroGuid_enforces_real_non_zero_guids(string? raw, bool expected)
    {
        Assert.Equal(expected, A365Helpers.IsValidNonZeroGuid(raw));
    }

    [Fact]
    public void SanitizeServerError_strips_credentials_and_truncates()
    {
        Assert.Equal(
            "https://vault.example/api",
            A365Helpers.SanitizeServerError("https://user:pass@vault.example/api"));
        Assert.Equal(
            "fatal: unable to access 'https://git.altium365.com/org/proj.git/': 403",
            A365Helpers.SanitizeServerError("fatal: unable to access 'https://user:secret@git.altium365.com/org/proj.git/': 403"));
        Assert.DoesNotContain("eyJhbGciOi", A365Helpers.SanitizeServerError("HTTP 401 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig"));
        Assert.Contains("[REDACTED]", A365Helpers.SanitizeServerError("HTTP 401 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig"));
        Assert.DoesNotContain("TOPSECRET", A365Helpers.SanitizeServerError("GET https://s3.example/file.zip?X-Amz-Signature=TOPSECRET&sig=ABC123 failed"));
        Assert.DoesNotContain("ABC123", A365Helpers.SanitizeServerError("GET https://s3.example/file.zip?X-Amz-Signature=TOPSECRET&sig=ABC123 failed"));
        Assert.True(A365Helpers.ContainsLineBreakOrControlChar("CMP-1\nCMP-2"));
        Assert.False(A365Helpers.ContainsLineBreakOrControlChar("CMP-001"));
        string longErr = new string('E', 1500);
        Assert.Equal(1000, A365Helpers.SanitizeServerError(longErr).Length);
        Assert.Equal(string.Empty, A365Helpers.SanitizeServerError("   "));
    }

    [Fact]
    public void VcsPathAndControlCharGuards_block_metadata_and_control_chars()
    {
        Assert.True(A365Helpers.ContainsVcsMetadataSegment(@"C:\repo\.git\config"));
        Assert.True(A365Helpers.ContainsVcsMetadataSegment(@"C:\repo\.svn\wc.db"));
        Assert.False(A365Helpers.ContainsVcsMetadataSegment(@"C:\repo\Board.PrjPcb"));

        Assert.True(A365Helpers.ContainsDisallowedControlChar("hello\0world"));
        Assert.True(A365Helpers.ContainsDisallowedControlChar("bad\u0007bell"));
        Assert.False(A365Helpers.ContainsDisallowedControlChar("line1\r\nline2\tok"));
    }

    [Fact]
    public void ReadActionClassifiers_distinguish_read_from_write_actions()
    {
        Assert.True(A365Helpers.IsTaskReadAction("list_lifecycle_tasks"));
        Assert.True(A365Helpers.IsTaskReadAction("  LIST_PART_REQUESTS  "));
        Assert.True(A365Helpers.IsTaskReadAction("get_stream"));
        Assert.True(A365Helpers.IsTaskReadAction("get_possible_actions"));
        Assert.False(A365Helpers.IsTaskReadAction("approve"));
        Assert.False(A365Helpers.IsTaskReadAction("create"));
        Assert.False(A365Helpers.IsTaskReadAction("update"));
        Assert.False(A365Helpers.IsTaskReadAction("add_comment"));
        Assert.False(A365Helpers.IsTaskReadAction("reject"));
        Assert.False(A365Helpers.IsTaskReadAction("cancel"));
        Assert.False(A365Helpers.IsTaskReadAction(null));

        Assert.True(A365Helpers.IsLifecycleReadAction("list_transitions"));
        Assert.True(A365Helpers.IsLifecycleReadAction(" LIST_TRANSITIONS "));
        Assert.False(A365Helpers.IsLifecycleReadAction("transition_state"));
        Assert.False(A365Helpers.IsLifecycleReadAction("assign_tags"));
        Assert.False(A365Helpers.IsLifecycleReadAction("update_item_metadata"));
        Assert.False(A365Helpers.IsLifecycleReadAction(null));
    }

    [Fact]
    public async Task Slice_C_tasks_and_lifecycle_schemas_validate_inputs_and_outputs()
    {
        static void WriteSampleTask(Utf8JsonWriter w)
        {
            w.WriteStartObject();
            w.WriteString("guid", "A1B2C3D4-1111-2222-3333-444455556666");
            w.WriteString("hrid", "TSK-001");
            w.WriteString("task_type", "lifecycle");
            w.WriteString("state", "awaiting");
            w.WriteString("state_hrid", "Awaiting Approval");
            w.WriteNumber("state_id", 1);
            w.WriteString("description", "Promote to Production");
            w.WriteString("object_guid", "REV-1");
            w.WriteString("object_hrid", "CMP-001-1");
            w.WriteString("item_guid", "ITEM-1");
            w.WriteString("item_hrid", "CMP-001");
            w.WriteString("folder_guid", "FLD-1");
            w.WriteString("folder_hrid", "Components");
            w.WriteString("transition_guid", "TR-1");
            w.WriteString("transition_hrid", "To Production");
            w.WriteString("assignee", "Alice");
            w.WriteString("assignee_guid", "U-1");
            w.WriteBoolean("current_user_is_assignee", true);
            w.WriteString("completed_by", "");
            w.WriteString("completed_by_guid", "");
            w.WriteString("created_by", "Bob");
            w.WriteString("created_by_guid", "U-2");
            w.WriteString("created_at", "2025-01-01T12:00:00.0000000Z");
            w.WriteString("modified_by", "Bob");
            w.WriteString("modified_by_guid", "U-2");
            w.WriteString("modified_at", "2025-01-01T12:00:00.0000000Z");
            w.WriteStartArray("allowed_actions");
            w.WriteStringValue("approve_reject_task");
            w.WriteEndArray();
            w.WriteStartArray("parameters");
            w.WriteStartObject();
            w.WriteString("name", "Priority");
            w.WriteString("value", "High");
            w.WriteEndObject();
            w.WriteEndArray();
            w.WriteStartArray("stream");
            WriteSampleStreamItem(w);
            w.WriteEndArray();
            w.WriteEndObject();
        }

        static void WriteSampleStreamItem(Utf8JsonWriter w)
        {
            w.WriteStartObject();
            w.WriteString("guid", "S-1");
            w.WriteString("task_guid", "A1B2C3D4-1111-2222-3333-444455556666");
            w.WriteString("text", "Looks good");
            w.WriteString("created_by", "Alice");
            w.WriteString("created_by_guid", "U-1");
            w.WriteString("created_at", "2025-01-01T13:00:00.0000000Z");
            w.WriteStartArray("changes");
            w.WriteStartObject();
            w.WriteString("name", "State");
            w.WriteString("before", "New");
            w.WriteString("after", "Awaiting");
            w.WriteEndObject();
            w.WriteEndArray();
            w.WriteEndObject();
        }

        using var host = new TestServer(configure: handlers =>
        {
            handlers["manage_a365_tasks"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.a365_tasks");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("action", "list_lifecycle_tasks");
                w.WriteBoolean("signed_in", true);
                w.WriteBoolean("connected", true);
                w.WriteBoolean("cached_only", false);
                w.WriteBoolean("dry_run", false);
                w.WriteBoolean("mutated", false);
                w.WriteNumber("page_index", 0);
                w.WriteNumber("total_count", 1);
                w.WriteNumber("returned", 1);
                w.WriteBoolean("truncated", false);
                w.WriteStartArray("tasks");
                WriteSampleTask(w);
                w.WriteEndArray();
                w.WritePropertyName("task");
                WriteSampleTask(w);
                w.WriteStartArray("stream");
                WriteSampleStreamItem(w);
                w.WriteEndArray();
                w.WriteStartArray("attachments");
                w.WriteStartObject();
                w.WriteString("guid", "ATT-1");
                w.WriteString("name", "review.pdf");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("possible_actions");
                w.WriteStartObject();
                w.WriteString("action_type", "approve_reject_task");
                w.WriteString("object_guid", "REV-1");
                w.WriteStartArray("parameters"); w.WriteEndArray();
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("notes"); w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
            handlers["manage_cloud_lifecycle"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.cloud_lifecycle");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("action", "list_transitions");
                w.WriteBoolean("signed_in", true);
                w.WriteBoolean("connected", true);
                w.WriteBoolean("cached_only", false);
                w.WriteBoolean("dry_run", false);
                w.WriteBoolean("mutated", false);
                w.WriteString("vault_guid", "V-1");
                w.WriteString("item_guid", "I-1");
                w.WriteString("revision_guid", "R-1");
                w.WriteString("hrid", "CMP-001-1");
                w.WriteString("lifecycle_definition_guid", "LD-1");
                w.WriteString("current_state_guid", "ST-1");
                w.WriteString("current_state", "New From Design");
                w.WriteString("new_state_guid", "ST-2");
                w.WriteString("new_state", "Production");
                w.WriteString("state_change_guid", "SC-1");
                w.WriteStartArray("transitions");
                w.WriteStartObject();
                w.WriteString("transition_guid", "TR-1");
                w.WriteString("hrid", "To Production");
                w.WriteString("from_state_guid", "ST-1");
                w.WriteString("from_state", "New From Design");
                w.WriteString("to_state_guid", "ST-2");
                w.WriteString("to_state", "Production");
                w.WriteNumber("permission_type", 1);
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("possible_task_actions");
                w.WriteStringValue("direct_change_transition");
                w.WriteEndArray();
                w.WriteStartArray("tags");
                w.WriteStartObject();
                w.WriteString("tag_guid", "TAG-1");
                w.WriteString("hrid", "RoHS");
                w.WriteString("tag_family_guid", "TF-1");
                w.WriteString("parent_tag_guid", "");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("available_tags");
                w.WriteStartObject();
                w.WriteString("tag_guid", "TAG-1");
                w.WriteString("hrid", "RoHS");
                w.WriteString("tag_family_guid", "TF-1");
                w.WriteString("parent_tag_guid", "");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("notes"); w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
        });

        string tooManyStates = "[" + string.Join(",", Enumerable.Repeat("\"awaiting\"", 9)) + "]";
        string tooManyParams = "[" + string.Join(",", Enumerable.Repeat("{\"name\":\"k\",\"value\":\"v\"}", 101)) + "]";
        string tooManyTags = "[" + string.Join(",", Enumerable.Repeat("\"A1B2C3D4-1111-2222-3333-444455556666\"", 101)) + "]";

        string[] invalidTasks =
        {
            "{}",
            "{\"action\":\"bogus\"}",
            "{\"action\":\"list_lifecycle_tasks\",\"page_index\":-1}",
            "{\"action\":\"list_lifecycle_tasks\",\"page_index\":1001}",
            "{\"action\":\"list_lifecycle_tasks\",\"limit\":0}",
            "{\"action\":\"list_lifecycle_tasks\",\"limit\":201}",
            "{\"action\":\"list_lifecycle_tasks\",\"task_states\":[\"invalid_state\"]}",
            "{\"action\":\"list_lifecycle_tasks\",\"task_states\":" + tooManyStates + "}",
            "{\"action\":\"update\",\"task_state\":\"bogus\"}",
            "{\"action\":\"create\",\"task_type\":\"bogus\"}",
            "{\"action\":\"create\",\"parameters\":" + tooManyParams + "}",
            "{\"action\":\"list_lifecycle_tasks\",\"extra\":1}",
        };
        foreach (string payload in invalidTasks)
        {
            (int status, string body) = await host.PostAsync("manage_a365_tasks", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidLifecycle =
        {
            "{}",
            "{\"action\":\"bogus\"}",
            "{\"action\":\"update_item_metadata\",\"hrid\":\"CMP-1\",\"parameter_target\":\"invalid\"}",
            "{\"action\":\"assign_tags\",\"hrid\":\"CMP-1\",\"tag_guids\":" + tooManyTags + "}",
            "{\"action\":\"update_item_metadata\",\"hrid\":\"CMP-1\",\"parameters\":" + tooManyParams + "}",
            "{\"action\":\"list_transitions\",\"hrid\":\"CMP-1\",\"extra\":true}",
        };
        foreach (string payload in invalidLifecycle)
        {
            (int status, string body) = await host.PostAsync("manage_cloud_lifecycle", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        Assert.Equal(0, host.Invoker.Started);

        (int st1, string bt1) = await host.PostAsync("manage_a365_tasks", "{\"action\":\"list_lifecycle_tasks\",\"include_stream\":true}");
        Assert.Equal(200, st1);
        Assert.Contains("TSK-001", bt1);
        Assert.Contains("\"task\":{", bt1);
        Assert.Contains("\"stream\":[", bt1);

        (int st2, string bt2) = await host.PostAsync("manage_cloud_lifecycle", "{\"action\":\"list_transitions\",\"hrid\":\"CMP-001\",\"include_available_tags\":true}");
        Assert.Equal(200, st2);
        Assert.Contains("direct_change_transition", bt2);
    }

    [Theory]
    [InlineData("cloud", null, null, null, true)]
    [InlineData("local", null, null, "CMP-1", false)]
    [InlineData(null, "A1B2C3D4-1111-2222-3333-444455556666", null, null, true)]
    [InlineData(null, null, "A1B2C3D4-1111-2222-3333-444455556666", null, true)]
    [InlineData(null, null, null, "CMP-001", true)]
    [InlineData(null, null, null, null, false)]
    public void IsCloudComponentSource_classifies_component_source_mode(string? srcKind, string? itemGuid, string? revGuid, string? hrid, bool expected)
    {
        Assert.Equal(expected, A365Helpers.IsCloudComponentSource(srcKind, itemGuid, revGuid, hrid));
    }

    [Fact]
    public void VcsWriteClassifiers_distinguish_file_and_project_requirements()
    {
        Assert.True(A365Helpers.VcsWriteRequiresFiles("commit"));
        Assert.True(A365Helpers.VcsWriteRequiresFiles("lock"));
        Assert.True(A365Helpers.VcsWriteRequiresFiles("unlock"));
        Assert.True(A365Helpers.VcsWriteRequiresFiles("revert"));
        Assert.False(A365Helpers.VcsWriteRequiresFiles("fetch"));
        Assert.False(A365Helpers.VcsWriteRequiresFiles("push"));
        Assert.False(A365Helpers.VcsWriteRequiresFiles("checkout_project"));

        Assert.True(A365Helpers.VcsWriteRequiresProjectPath("fetch"));
        Assert.True(A365Helpers.VcsWriteRequiresProjectPath("commit"));
        Assert.True(A365Helpers.VcsWriteRequiresProjectPath("push"));
        Assert.True(A365Helpers.VcsWriteRequiresProjectPath("lock"));
        Assert.True(A365Helpers.VcsWriteRequiresProjectPath("unlock"));
        Assert.True(A365Helpers.VcsWriteRequiresProjectPath("revert"));
        Assert.False(A365Helpers.VcsWriteRequiresProjectPath("checkout_project"));
        Assert.False(A365Helpers.VcsWriteRequiresProjectPath(null));
        Assert.False(A365Helpers.VcsWriteRequiresProjectPath(""));
    }

    [Fact]
    public async Task Slice_D_cloud_placement_sync_and_vcs_write_schemas_validate_inputs_and_outputs()
    {
        using var host = new TestServer(configure: handlers =>
        {
            handlers["create_objects"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.edit_receipt");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WritePropertyName("document");
                w.WriteStartObject();
                w.WriteString("path", @"C:\work\Main.SchDoc");
                w.WriteString("kind", "sheet");
                w.WriteString("units", "mil");
                w.WriteString("origin", "sheet_corner");
                w.WritePropertyName("extent");
                w.WriteStartObject();
                w.WriteNumber("left", 0); w.WriteNumber("bottom", 0); w.WriteNumber("right", 1000); w.WriteNumber("top", 1000);
                w.WriteEndObject();
                w.WriteEndObject();
                w.WriteBoolean("dry_run", true);
                w.WriteStartArray("created");
                w.WriteStartObject();
                w.WriteString("id", "");
                w.WriteString("kind", "component");
                w.WriteString("parent", "");
                w.WritePropertyName("location");
                w.WriteStartObject(); w.WriteNumber("x", 1000); w.WriteNumber("y", 1000); w.WriteEndObject();
                w.WriteString("vault_guid", "A1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("item_guid", "B1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("revision_guid", "C1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("revision_hrid", "CMP-001");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("updated"); w.WriteEndArray();
                w.WriteStartArray("deleted"); w.WriteEndArray();
                w.WriteBoolean("document_modified", false);
                w.WriteStartArray("notes"); w.WriteEndArray();
                w.WriteEndObject();
            };
            handlers["sync_cloud_components"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.cloud_component_sync");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("action", "update_revisions");
                w.WriteBoolean("signed_in", true);
                w.WriteBoolean("connected", true);
                w.WriteBoolean("cached_only", false);
                w.WriteBoolean("dry_run", false);
                w.WriteBoolean("document_modified", true);
                w.WriteNumber("scanned_documents", 1);
                w.WriteNumber("total_cloud_components", 1);
                w.WriteNumber("out_of_date_count", 0);
                w.WriteNumber("updated_count", 1);
                w.WriteNumber("up_to_date_count", 0);
                w.WriteNumber("error_count", 0);
                w.WriteStartArray("components");
                w.WriteStartObject();
                w.WriteString("document_path", @"C:\work\Main.SchDoc");
                w.WriteString("object_id", "U1_UID");
                w.WriteString("designator", "U1");
                w.WriteString("comment", "LM2596");
                w.WriteString("vault_guid", "V-1");
                w.WriteString("item_guid", "I-1");
                w.WriteString("current_revision_guid", "R-2");
                w.WriteString("current_revision_hrid", "CMP-001-2");
                w.WriteString("current_state", "Production");
                w.WriteString("latest_revision_guid", "R-2");
                w.WriteString("latest_revision_hrid", "CMP-001-2");
                w.WriteString("latest_state", "Production");
                w.WriteString("revision_status", "up_to_date");
                w.WriteBoolean("needs_update", false);
                w.WriteBoolean("updated", true);
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("notes"); w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
            handlers["manage_vcs"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.vcs_write");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("action", "commit");
                w.WriteBoolean("dry_run", false);
                w.WriteBoolean("mutated", true);
                w.WriteBoolean("vcs_active", true);
                w.WriteBoolean("connected", true);
                w.WriteString("provider", "git");
                w.WriteString("project_path", @"C:\work\Board.PrjPcb");
                w.WriteString("project_guid", "A1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("destination_dir", @"C:\work");
                w.WriteString("current_revision", "abc123");
                w.WriteNumber("ahead_count", 1);
                w.WriteNumber("behind_count", 0);
                w.WriteBoolean("needs_update", false);
                w.WriteStartArray("affected_files");
                w.WriteStringValue(@"C:\work\Board.PrjPcb");
                w.WriteEndArray();
                w.WriteStartArray("notes"); w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
        });

        string[] invalidSync =
        {
            "{}",
            "{\"action\":\"bogus\"}",
            "{\"action\":\"check_status\",\"extra\":1}",
            "{\"action\":\"check_status\",\"designators\":[" + string.Join(",", Enumerable.Repeat("\"U1\"", 201)) + "]}",
            "{\"action\":\"check_status\",\"object_ids\":[" + string.Join(",", Enumerable.Repeat("\"ID1\"", 201)) + "]}",
        };
        foreach (string payload in invalidSync)
        {
            (int status, string body) = await host.PostAsync("sync_cloud_components", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidVcs =
        {
            "{}",
            "{\"action\":\"bogus\"}",
            "{\"action\":\"checkout_project\",\"revision_id\":-2}",
            "{\"action\":\"commit\",\"file_paths\":[" + string.Join(",", Enumerable.Repeat("\"C:\\\\work\\\\a.SchDoc\"", 201)) + "]}",
            "{\"action\":\"fetch\",\"extra\":true}",
        };
        foreach (string payload in invalidVcs)
        {
            (int status, string body) = await host.PostAsync("manage_vcs", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        // Invalid source_kind on create_objects rejected before UI queue
        (int badCreate, string badCreateBody) = await host.PostAsync(
            "create_objects",
            "{\"document_path\":\"C:\\\\work\\\\Main.SchDoc\",\"objects\":[{\"kind\":\"component\",\"location\":{\"x\":0,\"y\":0},\"source_kind\":\"bogus\"}]}");
        Assert.Equal(400, badCreate);
        Assert.Contains("invalid_input", badCreateBody);

        Assert.Equal(0, host.Invoker.Started);

        (int s1, string b1) = await host.PostAsync("sync_cloud_components", "{\"action\":\"update_revisions\",\"document_path\":\"C:\\\\work\\\\Main.SchDoc\"}");
        Assert.Equal(200, s1);
        Assert.Contains("\"updated\":true", b1);

        (int s2, string b2) = await host.PostAsync("manage_vcs", "{\"action\":\"commit\",\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"file_paths\":[\"C:\\\\work\\\\Board.PrjPcb\"],\"message\":\"Update\"}");
        Assert.Equal(200, s2);
        Assert.Contains("\"mutated\":true", b2);

        (int s3, string b3) = await host.PostAsync(
            "create_objects",
            "{\"document_path\":\"C:\\\\work\\\\Main.SchDoc\",\"dry_run\":true,\"objects\":[{\"kind\":\"component\",\"location\":{\"x\":1000,\"y\":1000},\"source_kind\":\"cloud\",\"vault_guid\":\"A1B2C3D4-1111-2222-3333-444455556666\",\"item_guid\":\"B1B2C3D4-1111-2222-3333-444455556666\",\"revision_guid\":\"C1B2C3D4-1111-2222-3333-444455556666\",\"hrid\":\"CMP-001\"}]}");
        Assert.Equal(200, s3);
        Assert.Contains("\"revision_hrid\":\"CMP-001\"", b3);
    }

    [Theory]
    [InlineData(null, @"C:\libs\Parts.SchLib", "SCHLIB")]
    [InlineData(null, @"C:\libs\Footprints.pcblib", "PCBLIB")]
    [InlineData(null, @"C:\libs\Catalog.CmpLib", "CMPLIB")]
    [InlineData("schlib", @"C:\libs\Parts.SchLib", "SCHLIB")]
    [InlineData("schlib", @"C:\libs\Any.bin", "")]
    [InlineData("pcblib", @"C:\libs\Parts.SchLib", "")]
    [InlineData("BOGUS", @"C:\libs\Parts.SchLib", "")]
    [InlineData(null, @"C:\libs\Board.PcbDoc", "")]
    [InlineData(null, "", "")]
    [InlineData(null, null, "")]
    public void InferLibraryDocumentKind_maps_supported_library_extensions(string? explicitKind, string? path, string expected)
    {
        Assert.Equal(expected, A365Helpers.InferLibraryDocumentKind(explicitKind, path));
    }

    [Theory]
    [InlineData("Obsolete", true)]
    [InlineData("NRND", true)]
    [InlineData("Not Recommended for New Designs", true)]
    [InlineData("End of Life", true)]
    [InlineData("End-of-Life", true)]
    [InlineData("EOL", true)]
    [InlineData("Discontinued", true)]
    [InlineData("Last Time Buy", true)]
    [InlineData("LTB", true)]
    [InlineData("LTB (2026)", true)]
    [InlineData("Status: LTB", true)]
    [InlineData("Production", false)]
    [InlineData("Active", false)]
    [InlineData("", false)]
    [InlineData(null, false)]
    public void IsActiveBomLifecycleRisk_flags_supply_chain_risk_states(string? status, bool expected)
    {
        Assert.Equal(expected, A365Helpers.IsActiveBomLifecycleRisk(status));
    }

    [Fact]
    public async Task Slice_E_cloud_authoring_releases_activebom_managed_project_and_cloud_stackup_validate()
    {
        using var host = new TestServer(configure: handlers =>
        {
            handlers["create_cloud_component"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.cloud_component_author");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("action", "create_component");
                w.WriteBoolean("signed_in", true);
                w.WriteBoolean("connected", true);
                w.WriteBoolean("dry_run", false);
                w.WriteBoolean("mutated", true);
                w.WriteString("vault_guid", "A1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("target_folder_guid", "B1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("item_guid", "C1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("revision_guid", "D1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("hrid", "CMP-00999");
                w.WriteStartArray("released_items");
                w.WriteStartObject();
                w.WriteString("item_guid", "C1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("revision_guid", "D1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("hrid", "CMP-00999");
                w.WriteString("description", "10k 0603 Resistor");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteNumber("part_choices_upserted", 1);
                w.WriteStartArray("notes"); w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
            handlers["manage_a365_releases"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.a365_releases");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("action", "get_release_readiness");
                w.WriteBoolean("signed_in", true);
                w.WriteBoolean("connected", true);
                w.WriteBoolean("cached_only", false);
                w.WriteBoolean("is_managed_project", true);
                w.WriteString("project_path", @"C:\work\Board.PrjPcb");
                w.WriteString("project_guid", "E1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("vault_guid", "A1B2C3D4-1111-2222-3333-444455556666");
                w.WriteBoolean("release_running", false);
                w.WriteString("releases_base_path", @"C:\work\Releases");
                w.WriteBoolean("supports_source", true);
                w.WriteBoolean("supports_fabrication", true);
                w.WriteBoolean("supports_assembly", true);
                w.WriteString("next_revision", "A.2");
                w.WriteStartArray("dirty_documents"); w.WriteEndArray();
                w.WriteStartArray("configurations");
                w.WriteStartObject();
                w.WriteString("category", "fabrication");
                w.WriteString("name", "Gerbers");
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("releases");
                w.WriteStartObject();
                w.WriteString("item_guid", "F1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("revision_guid", "F2B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("hrid", "FAB-001");
                w.WriteString("revision_id", "A.1");
                w.WriteString("description", "Fabrication Package");
                w.WriteString("comment", "EVT build");
                w.WriteString("lifecycle_state", "Released");
                w.WriteString("release_date", "2026-01-10T10:00:00.0000000Z");
                w.WriteString("created_by", "Alice");
                w.WriteNumber("data_file_count", 12);
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
            handlers["manage_activebom"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.activebom_manage");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("action", "get_health");
                w.WriteString("project_path", @"C:\work\Board.PrjPcb");
                w.WriteString("bom_document_path", @"C:\work\Board.BomDoc");
                w.WriteBoolean("activebom_available", true);
                w.WriteBoolean("dry_run", false);
                w.WriteBoolean("mutated", false);
                w.WriteBoolean("document_modified", false);
                w.WriteNumber("total_items", 2);
                w.WriteNumber("missing_solution_count", 1);
                w.WriteNumber("lifecycle_risk_count", 1);
                w.WriteNumber("out_of_stock_count", 0);
                w.WriteStartArray("diagnostics");
                w.WriteStartObject();
                w.WriteStartArray("designators");
                w.WriteStringValue("U1");
                w.WriteEndArray();
                w.WriteString("comment", "STM32");
                w.WriteString("description", "MCU");
                w.WriteString("mpn", "STM32F405RGT6");
                w.WriteString("manufacturer", "STMicroelectronics");
                w.WriteNumber("solution_count", 1);
                w.WriteNumber("min_unit_price", 4.25);
                w.WriteString("currency", "USD");
                w.WriteNumber("total_stock", 1500);
                w.WriteString("lifecycle_status", "NRND");
                w.WriteStartArray("issues");
                w.WriteStringValue("lifecycle_risk");
                w.WriteEndArray();
                w.WriteEndObject();
                w.WriteEndArray();
                w.WriteStartArray("notes"); w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
            handlers["manage_managed_project"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.managed_project_admin");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("action", "update_project");
                w.WriteBoolean("signed_in", true);
                w.WriteBoolean("connected", true);
                w.WriteBoolean("dry_run", true);
                w.WriteBoolean("mutated", false);
                w.WriteString("project_guid", "E1B2C3D4-1111-2222-3333-444455556666");
                w.WriteString("project_name", "SensorBoard");
                w.WriteNumber("permissions", 3);
                w.WriteStartArray("notes"); w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
            handlers["manage_layer_stack"] = (_, w) =>
            {
                w.WriteStartObject();
                w.WriteString("type", "agent_monkey.layer_stack_manage_result");
                w.WriteString("version", "a0");
                w.WriteString("source", "live");
                w.WriteString("document_path", @"C:\work\Board.PcbDoc");
                w.WriteString("action", "load_stackup");
                w.WriteString("units", "mm");
                w.WriteBoolean("dry_run", true);
                w.WriteBoolean("applied", false);
                w.WriteBoolean("document_modified", false);
                w.WriteStartArray("notes"); w.WriteEndArray();
                w.WriteStartArray("warnings"); w.WriteEndArray();
                w.WriteEndObject();
            };
        });

        string tooManyChoices = "[" + string.Join(",", Enumerable.Repeat("{\"manufacturer\":\"M\",\"mpn\":\"P\"}", 51)) + "]";
        string tooManyParams = "[" + string.Join(",", Enumerable.Repeat("{\"name\":\"k\",\"value\":\"v\"}", 101)) + "]";
        string tooManyLinks = "[" + string.Join(",", Enumerable.Repeat("\"A1B2C3D4-1111-2222-3333-444455556666\"", 65)) + "]";
        string tooManyRemove = "[" + string.Join(",", Enumerable.Repeat("\"P1\"", 101)) + "]";

        string[] invalidCreateCloud =
        {
            "{}",
            "{\"action\":\"bogus\"}",
            "{\"action\":\"upsert_part_choices\",\"part_choices\":[{\"action\":\"invalid\",\"manufacturer\":\"M\",\"mpn\":\"P\"}]}",
            "{\"action\":\"upsert_part_choices\",\"part_choices\":[{\"manufacturer\":\"\",\"mpn\":\"P\"}]}",
            "{\"action\":\"upsert_part_choices\",\"part_choices\":[{\"manufacturer\":\"M\"}]}",
            "{\"action\":\"upsert_part_choices\",\"part_choices\":" + tooManyChoices + "}",
            "{\"action\":\"create_component\",\"linked_revision_guids\":" + tooManyLinks + "}",
            "{\"action\":\"create_component\",\"parameters\":" + tooManyParams + "}",
            "{\"action\":\"create_component\",\"extra\":true}",
        };
        foreach (string payload in invalidCreateCloud)
        {
            (int status, string body) = await host.PostAsync("create_cloud_component", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidReleases =
        {
            "{}",
            "{\"action\":\"bogus\"}",
            "{\"action\":\"list_releases\",\"limit\":0}",
            "{\"action\":\"list_releases\",\"limit\":201}",
            "{\"action\":\"get_release_readiness\",\"revision_level\":\"major\"}",
            "{\"action\":\"list_releases\",\"extra\":1}",
        };
        foreach (string payload in invalidReleases)
        {
            (int status, string body) = await host.PostAsync("manage_a365_releases", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidActiveBom =
        {
            "{}",
            "{\"action\":\"get_health\"}",
            "{\"action\":\"get_health\",\"project_path\":\"\"}",
            "{\"action\":\"bogus\",\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\"}",
            "{\"action\":\"get_health\",\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"limit\":0}",
            "{\"action\":\"get_health\",\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"limit\":501}",
            "{\"action\":\"update_item\",\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"parameters\":" + tooManyParams + "}",
            "{\"action\":\"update_item\",\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"remove_parameters\":" + tooManyRemove + "}",
            "{\"action\":\"get_health\",\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"extra\":true}",
        };
        foreach (string payload in invalidActiveBom)
        {
            (int status, string body) = await host.PostAsync("manage_activebom", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string[] invalidManagedProject =
        {
            "{}",
            "{\"action\":\"update_project\"}",
            "{\"action\":\"update_project\",\"project_guid\":\"\"}",
            "{\"action\":\"bogus\",\"project_guid\":\"E1B2C3D4-1111-2222-3333-444455556666\"}",
            "{\"action\":\"add_sharing\",\"project_guid\":\"E1B2C3D4-1111-2222-3333-444455556666\",\"trustee_type\":-1}",
            "{\"action\":\"add_sharing\",\"project_guid\":\"E1B2C3D4-1111-2222-3333-444455556666\",\"trustee_type\":2}",
            "{\"action\":\"add_sharing\",\"project_guid\":\"E1B2C3D4-1111-2222-3333-444455556666\",\"access_rights\":0}",
            "{\"action\":\"add_sharing\",\"project_guid\":\"E1B2C3D4-1111-2222-3333-444455556666\",\"access_rights\":2000}",
            "{\"action\":\"set_parameters\",\"project_guid\":\"E1B2C3D4-1111-2222-3333-444455556666\",\"parameters\":" + tooManyParams + "}",
            "{\"action\":\"update_project\",\"project_guid\":\"E1B2C3D4-1111-2222-3333-444455556666\",\"extra\":1}",
        };
        foreach (string payload in invalidManagedProject)
        {
            (int status, string body) = await host.PostAsync("manage_managed_project", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        string over128 = new string('A', 129);
        string over256 = new string('H', 257);
        foreach (string payload in new[]
        {
            "{\"action\":\"load_stackup\",\"document_path\":\"C:\\\\work\\\\Board.PcbDoc\",\"vault_guid\":\"" + over128 + "\"}",
            "{\"action\":\"load_stackup\",\"document_path\":\"C:\\\\work\\\\Board.PcbDoc\",\"item_revision_guid\":\"" + over128 + "\"}",
            "{\"action\":\"load_stackup\",\"document_path\":\"C:\\\\work\\\\Board.PcbDoc\",\"template_hrid\":\"" + over256 + "\"}",
        })
        {
            (int status, string body) = await host.PostAsync("manage_layer_stack", payload);
            Assert.Equal(400, status);
            Assert.Contains("invalid_input", body);
        }

        Assert.Equal(0, host.Invoker.Started);

        (int s1, string b1) = await host.PostAsync(
            "create_cloud_component",
            "{\"action\":\"create_component\",\"target_folder_guid\":\"B1B2C3D4-1111-2222-3333-444455556666\",\"hrid\":\"CMP-00999\",\"part_choices\":[{\"manufacturer\":\"Yageo\",\"mpn\":\"RC0603FR-0710KL\"}]}");
        Assert.Equal(200, s1);
        Assert.Contains("CMP-00999", b1);
        Assert.Contains("\"part_choices_upserted\":1", b1);

        (int s2, string b2) = await host.PostAsync(
            "manage_a365_releases",
            "{\"action\":\"get_release_readiness\",\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"revision_level\":\"level1\"}");
        Assert.Equal(200, s2);
        Assert.Contains("\"next_revision\":\"A.2\"", b2);
        Assert.Contains("FAB-001", b2);

        (int s3, string b3) = await host.PostAsync(
            "manage_activebom",
            "{\"action\":\"get_health\",\"project_path\":\"C:\\\\work\\\\Board.PrjPcb\",\"limit\":100}");
        Assert.Equal(200, s3);
        Assert.Contains("lifecycle_risk", b3);

        (int s4, string b4) = await host.PostAsync(
            "manage_managed_project",
            "{\"action\":\"update_project\",\"project_guid\":\"E1B2C3D4-1111-2222-3333-444455556666\",\"description\":\"Updated\",\"dry_run\":true}");
        Assert.Equal(200, s4);
        Assert.Contains("SensorBoard", b4);

        (int s5, string b5) = await host.PostAsync(
            "manage_layer_stack",
            "{\"action\":\"load_stackup\",\"document_path\":\"C:\\\\work\\\\Board.PcbDoc\",\"template_hrid\":\"STK-4L-STD\",\"dry_run\":true}");
        Assert.Equal(200, s5);
        Assert.Contains("load_stackup", b5);

        (int s6, string b6) = await host.PostAsync(
            "manage_layer_stack",
            "{\"action\":\"load_stackup\",\"document_path\":\"C:\\\\work\\\\Board.PcbDoc\",\"vault_guid\":\"A1B2C3D4-1111-2222-3333-444455556666\",\"item_revision_guid\":\"B1B2C3D4-1111-2222-3333-444455556666\",\"dry_run\":true}");
        Assert.Equal(200, s6);
        Assert.Contains("load_stackup", b6);
    }
}
