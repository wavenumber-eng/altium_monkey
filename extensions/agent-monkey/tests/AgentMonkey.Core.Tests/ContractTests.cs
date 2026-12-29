using System.Linq;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.Generated;
using AgentMonkey.Core.Json;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class ContractTests
{
    [Theory]
    [InlineData("{\"a\":1,\"a\":2}", "json_duplicate_key")]
    [InlineData("{\"a\":1} trailing", "json_invalid")]
    [InlineData("{\"a\":1,}", "json_invalid")]
    [InlineData("﻿{}", "json_invalid")]
    public void Strict_json_rejects_unsafe_payloads(string json, string code)
    {
        ContractException exception = Assert.Throws<ContractException>(() => StrictJson.Validate(StrictJson.Utf8(json)));
        Assert.Equal(code, exception.Code);
    }

    [Theory]
    [InlineData(new byte[] { 0x7B, 0x22, 0x61, 0x22, 0x3A, 0x22, 0xC3, 0x28, 0x22, 0x7D })]
    [InlineData(new byte[] { 0x7B, 0x22, 0xFF, 0x22, 0x3A, 0x31, 0x7D })]
    public void Strict_json_rejects_invalid_utf8(byte[] payload)
    {
        ContractException exception = Assert.Throws<ContractException>(() => StrictJson.Validate(payload));
        Assert.Equal("json_invalid", exception.Code);
    }

    [Fact]
    public void Strict_json_rejects_deep_nesting()
    {
        string json = new string('[', StrictJson.MaximumDepth + 1) + new string(']', StrictJson.MaximumDepth + 1);
        Assert.Throws<ContractException>(() => StrictJson.Validate(StrictJson.Utf8(json)));
    }

    [Fact]
    public void Duplicate_keys_in_nested_objects_are_scoped()
    {
        StrictJson.Validate(StrictJson.Utf8("{\"a\":{\"x\":1},\"b\":{\"x\":2},\"c\":[{\"x\":1},{\"x\":2}]}"));
    }

    [Fact]
    public void Generated_schema_rejects_unknown_fields()
    {
        string json = "{\"type\":\"agent_monkey.error\",\"version\":\"a0\",\"code\":\"x\",\"message\":\"y\",\"extra\":1}";
        ContractException exception = Assert.Throws<ContractException>(() => ContractJson.Read<ErrorResult>(StrictJson.Utf8(json)));
        Assert.Equal("schema_invalid", exception.Code);
    }

    [Fact]
    public void Every_generated_operation_has_a_handler()
    {
        AgentMonkeyServer.RequireHandlerForEveryOperation(GeneratedOperations.All.Select(operation => operation.Name));
        Assert.Throws<System.InvalidOperationException>(() => AgentMonkeyServer.RequireHandlerForEveryOperation(new[] { "not_an_operation" }));
    }

    [Fact]
    public void Embedded_tools_catalog_stays_within_size_budget()
    {
        using System.IO.Stream? stream = typeof(AgentMonkeyServer).Assembly.GetManifestResourceStream("AgentMonkey.Core.tools.json");
        Assert.NotNull(stream);
        Assert.True(stream!.Length > 0, "tools.json should not be empty.");
        Assert.True(stream.Length <= 480_000, $"tools.json is {stream.Length} bytes, exceeding the 480 KB budget.");
    }

    [Fact]
    public void Core_assembly_stays_within_size_budget_and_compiles_all_embedded_schemas()
    {
        var assemblyFile = new System.IO.FileInfo(typeof(AgentMonkeyServer).Assembly.Location);
        Assert.True(assemblyFile.Exists, "AgentMonkey.Core.dll should exist on disk.");
        Assert.True(
            assemblyFile.Length <= 5 * 1024 * 1024,
            $"AgentMonkey.Core.dll is {assemblyFile.Length} bytes, exceeding the 5 MiB budget.");

        ContractSchemaRegistry registry = ContractSchemaRegistry.Default;
        Assert.True(registry.DocumentCount >= 150, $"Expected >= 150 embedded schemas, found {registry.DocumentCount}.");
    }

    [Fact]
    public void Schema_validator_handles_unevaluatedProperties_anyOf_and_urn_refs()
    {
        // Arbitrary value subschema in unevaluatedProperties (PreferencesResult -> TypedPreferencesSnapshot -> RecordPreferenceScalar -> #/$defs/PreferenceScalar)
        string validPrefs = """
        {
          "type": "agent_monkey.preferences",
          "version": "a0",
          "source": "live",
          "scope": "typed",
          "typed": {
            "system": {
              "autosave": true,
              "interval": 15,
              "folder": "C:\\Work"
            }
          },
          "warnings": []
        }
        """;
        ContractJson.Validate<PreferencesResult>(StrictJson.Utf8(validPrefs));

        // Nested object violates PreferenceScalar (only boolean | number | string allowed)
        string badPrefs = validPrefs.Replace("\"folder\": \"C:\\\\Work\"", "\"folder\": {\"nested\": 1}");
        ContractException ex = Assert.Throws<ContractException>(() => ContractJson.Validate<PreferencesResult>(StrictJson.Utf8(badPrefs)));
        Assert.Equal("schema_invalid", ex.Code);

        // Non-short-circuiting anyOf + unevaluatedProperties: when two anyOf branches match,
        // properties evaluated by BOTH branches must be accepted by unevaluatedProperties: false.
        var schemas = new System.Collections.Generic.Dictionary<string, string>
        {
            ["Root.json"] = """
            {
              "$id": "urn:test:root",
              "type": "object",
              "anyOf": [
                { "$ref": "urn:test:a" },
                { "properties": { "b": { "type": "string" } } }
              ],
              "unevaluatedProperties": false
            }
            """,
            ["A.json"] = """
            {
              "$id": "urn:test:a",
              "properties": { "a": { "$ref": "#/$defs/LocalInt" } },
              "$defs": { "LocalInt": { "type": "integer", "minimum": 1 } }
            }
            """,
        };
        ContractSchemaRegistry reg = ContractSchemaRegistry.CompileFromRaw(schemas);
        CompiledSchemaNode root = reg.GetRootSchema("Root.json");
        using (var okDoc = System.Text.Json.JsonDocument.Parse("{\"a\":2,\"b\":\"hi\"}"))
        {
            Assert.True(ContractSchemaValidator.Validate(root, okDoc.RootElement, out _, out _));
        }

        using (var badDoc = System.Text.Json.JsonDocument.Parse("{\"a\":2,\"b\":\"hi\",\"c\":3}"))
        {
            Assert.False(ContractSchemaValidator.Validate(root, badDoc.RootElement, out _, out _));
        }

        // Invalid branch's properties must NOT leak as evaluated into unevaluatedProperties
        using (var leakDoc = System.Text.Json.JsonDocument.Parse("{\"a\":0,\"b\":\"hi\"}"))
        {
            Assert.False(ContractSchemaValidator.Validate(root, leakDoc.RootElement, out _, out _));
        }
    }

    [Theory]
    [InlineData("4294967295", true)]
    [InlineData("4294967296", false)]
    [InlineData("1", true)]
    [InlineData("1.0", true)]
    [InlineData("1e2", true)]
    [InlineData("0e-30", true)]
    [InlineData("1.5", false)]
    [InlineData("1e-30", false)]
    public void Schema_validator_enforces_exact_integer_and_uint32_bounds(string processIdLiteral, bool expectedValid)
    {
        string json = "{" +
            "\"type\":\"agent_monkey.server_info\"," +
            "\"version\":\"a0\"," +
            "\"application\":\"agent-monkey\"," +
            "\"extension_version\":\"2026.12.24.0\"," +
            "\"host_version\":\"26.12.2.8\"," +
            "\"base_url\":\"http://127.0.0.1:8770\"," +
            "\"port\":8770," +
            "\"process_id\":" + processIdLiteral + "," +
            "\"started_at_utc\":\"2026-12-24T12:00:00.123456789Z\"" +
            "}";
        if (expectedValid)
        {
            ContractJson.Validate<ServerInfo>(StrictJson.Utf8(json));
        }
        else
        {
            ContractException ex = Assert.Throws<ContractException>(() => ContractJson.Validate<ServerInfo>(StrictJson.Utf8(json)));
            Assert.Equal("schema_invalid", ex.Code);
        }
    }

    [Theory]
    [InlineData("2026-12-24T12:00:00Z", true)]
    [InlineData("2026-12-24t12:00:00.123456789z", true)]
    [InlineData("2024-02-29T23:59:59+05:30", true)]
    [InlineData("2025-02-29T00:00:00Z", false)]
    [InlineData("2026-12-24", false)]
    [InlineData("2026-12-24 12:00:00Z", false)]
    [InlineData("2026-12-24T12:00:00", false)]
    [InlineData("2026-12-24T12:00:00.Z", false)]
    public void Schema_validator_enforces_strict_rfc3339_date_time(string timestamp, bool expectedValid)
    {
        Assert.Equal(expectedValid, ContractSchemaValidator.IsValidRfc3339DateTime(timestamp));
    }

    [Fact]
    public void Schema_validator_counts_unicode_codepoints_for_minLength_and_maxLength()
    {
        var schemas = new System.Collections.Generic.Dictionary<string, string>
        {
            ["Str.json"] = "{\"type\":\"string\",\"minLength\":1,\"maxLength\":1}",
        };
        CompiledSchemaNode root = ContractSchemaRegistry.CompileFromRaw(schemas).GetRootSchema("Str.json");

        // Single non-BMP emoji (2 UTF-16 code units, 1 Unicode scalar codepoint)
        using (var oneRune = System.Text.Json.JsonDocument.Parse("\"\\uD83D\\uDE00\""))
        {
            Assert.True(ContractSchemaValidator.Validate(root, oneRune.RootElement, out _, out _));
        }

        using (var twoRunes = System.Text.Json.JsonDocument.Parse("\"\\uD83D\\uDE00a\""))
        {
            Assert.False(ContractSchemaValidator.Validate(root, twoRunes.RootElement, out _, out _));
        }
    }

    [Fact]
    public void Schema_compiler_fails_closed_on_unknown_keyword()
    {
        var schemas = new System.Collections.Generic.Dictionary<string, string>
        {
            ["Bad.json"] = "{\"type\":\"string\",\"pattern\":\"^[a-z]+$\"}",
        };
        Assert.Throws<System.InvalidOperationException>(() => ContractSchemaRegistry.CompileFromRaw(schemas));
    }

    [Fact]
    public void Schema_compiler_and_validator_handle_cycles_nested_id_empty_type_percent_refs_and_combinators()
    {
        // Direct $ref cycle fails closed
        Assert.Throws<System.InvalidOperationException>(() => ContractSchemaRegistry.CompileFromRaw(
            new System.Collections.Generic.Dictionary<string, string>
            {
                ["Cycle.json"] = "{\"$ref\":\"#/$defs/A\",\"$defs\":{\"A\":{\"$ref\":\"#/$defs/B\"},\"B\":{\"$ref\":\"#/$defs/A\"}}}",
            }));

        // Nested $id fails closed
        Assert.Throws<System.InvalidOperationException>(() => ContractSchemaRegistry.CompileFromRaw(
            new System.Collections.Generic.Dictionary<string, string>
            {
                ["NestedId.json"] = "{\"type\":\"object\",\"properties\":{\"x\":{\"$id\":\"urn:nested\",\"type\":\"string\"}}}",
            }));

        // Empty type array fails closed
        Assert.Throws<System.InvalidOperationException>(() => ContractSchemaRegistry.CompileFromRaw(
            new System.Collections.Generic.Dictionary<string, string>
            {
                ["EmptyType.json"] = "{\"type\":[]}",
            }));

        // Percent-encoded JSON Pointer fragment + on-demand nested $ref + oneOf/allOf/not/enum/const
        ContractSchemaRegistry onDemandReg = ContractSchemaRegistry.CompileFromRaw(
            new System.Collections.Generic.Dictionary<string, string>
            {
                ["Root.json"] = """
                {
                  "$ref": "#/$defs/My%20Type",
                  "$defs": {
                    "My Type": {
                      "allOf": [
                        { "$ref": "urn:test:helper" },
                        { "not": { "const": "forbidden" } }
                      ]
                    }
                  }
                }
                """,
                ["Helper.json"] = """
                {
                  "$id": "urn:test:helper",
                  "oneOf": [
                    { "enum": ["ok", "forbidden"] },
                    { "type": "integer", "minimum": -10, "maximum": 10 }
                  ]
                }
                """,
            });
        CompiledSchemaNode root = onDemandReg.GetRootSchema("Root.json");
        using (var okStr = System.Text.Json.JsonDocument.Parse("\"ok\""))
        {
            Assert.True(ContractSchemaValidator.Validate(root, okStr.RootElement, out _, out _));
        }

        using (var badStr = System.Text.Json.JsonDocument.Parse("\"forbidden\""))
        {
            Assert.False(ContractSchemaValidator.Validate(root, badStr.RootElement, out _, out _));
        }

        using (var okInt = System.Text.Json.JsonDocument.Parse("-5"))
        {
            Assert.True(ContractSchemaValidator.Validate(root, okInt.RootElement, out _, out _));
        }

        // Leap-second RFC 3339 cases
        Assert.True(ContractSchemaValidator.IsValidRfc3339DateTime("1990-12-31T23:59:60Z"));
        Assert.True(ContractSchemaValidator.IsValidRfc3339DateTime("1990-12-31T15:59:60-08:00"));
        Assert.False(ContractSchemaValidator.IsValidRfc3339DateTime("1990-12-31T23:58:60Z"));

        // JsonNumber edge cases: -0 == 0, 1e+2 == 100, huge exponent monotonic ordering
        Assert.Equal(0, JsonNumber.Parse("-0.0").CompareTo(JsonNumber.Parse("0")));
        Assert.Equal(0, JsonNumber.Parse("1e+2").CompareTo(JsonNumber.Parse("100")));
        Assert.True(JsonNumber.Parse("1e10000000000000000").CompareTo(JsonNumber.Parse("1e2000000000000000")) > 0);
    }

    [Fact]
    public void Altium_sdk_reflection_shims_stay_centralized_in_AltiumSdkCompat()
    {
        string? dir = System.AppContext.BaseDirectory;
        string? extRoot = null;
        while (!string.IsNullOrEmpty(dir))
        {
            if (System.IO.File.Exists(System.IO.Path.Combine(dir, "identity.json")))
            {
                extRoot = dir;
                break;
            }

            dir = System.IO.Path.GetDirectoryName(dir);
        }

        Assert.NotNull(extRoot);
        string moduleDir = System.IO.Path.Combine(extRoot!, "src", "ad-agent-monkey");
        Assert.True(System.IO.Directory.Exists(moduleDir), "Expected src/ad-agent-monkey directory.");

        var offenders = new System.Collections.Generic.List<string>();
        foreach (string file in System.IO.Directory.EnumerateFiles(moduleDir, "*.cs", System.IO.SearchOption.AllDirectories))
        {
            string name = System.IO.Path.GetFileName(file);
            if (string.Equals(name, "AltiumSdkCompat.cs", System.StringComparison.OrdinalIgnoreCase)) continue;

            string text = System.IO.File.ReadAllText(file);
            if (text.Contains(".GetMethod(", System.StringComparison.Ordinal) ||
                text.Contains(".InvokeMember(", System.StringComparison.Ordinal))
            {
                offenders.Add(System.IO.Path.GetRelativePath(moduleDir, file));
            }
        }

        Assert.True(
            offenders.Count == 0,
            "All Altium SDK late-bound reflection shims must live in AltiumSdkCompat.cs and be traced in docs/sdk-compatibility.md. Found raw reflection in: " +
            string.Join(", ", offenders));
    }

    [Fact]
    public void Ad24_absent_sdk_members_remain_gated_inside_AltiumSdkCompat()
    {
        string extRoot = FindExtensionRoot();
        string moduleDir = System.IO.Path.Combine(extRoot, "src", "ad-agent-monkey");
        (string Label, System.Text.RegularExpressions.Regex Pattern)[] forbiddenOutsideCompat =
        {
            ("DM_VaultHRID(", new System.Text.RegularExpressions.Regex(@"\bDM_VaultHRID\s*\(", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IPCB_UnionList", new System.Text.RegularExpressions.Regex(@"\bIPCB_UnionList\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            (".GetAllUnions( / ?.GetAllUnions(", new System.Text.RegularExpressions.Regex(@"(?:\.|\?\.)\s*GetAllUnions\s*\(", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            (".GetAllObjectsInUnion( / ?.GetAllObjectsInUnion(", new System.Text.RegularExpressions.Regex(@"(?:\.|\?\.)\s*GetAllObjectsInUnion\s*\(", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IPCB_ZAxisClearanceRule", new System.Text.RegularExpressions.Regex(@"\bIPCB_ZAxisClearanceRule\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("eRule_ZAxisClearance", new System.Text.RegularExpressions.Regex(@"\beRule_ZAxisClearance\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            (".CheckExpression( / ?.CheckExpression(", new System.Text.RegularExpressions.Regex(@"(?:\.|\?\.)\s*CheckExpression\s*\(", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            (".GetLocalRepoNeedsUpdate( / ?.GetLocalRepoNeedsUpdate(", new System.Text.RegularExpressions.Regex(@"(?:\.|\?\.)\s*GetLocalRepoNeedsUpdate\s*\(", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IActiveBomManagerFactory", new System.Text.RegularExpressions.Regex(@"\bIActiveBomManagerFactory\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            (".LoadDocument( / ?.LoadDocument(", new System.Text.RegularExpressions.Regex(@"(?:\.|\?\.)\s*LoadDocument\s*\(", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IComparisonManager", new System.Text.RegularExpressions.Regex(@"\bIComparisonManager\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IDifferenceService", new System.Text.RegularExpressions.Regex(@"\bIDifferenceService\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IDifferenceManager2", new System.Text.RegularExpressions.Regex(@"\bIDifferenceManager2\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IChangeService", new System.Text.RegularExpressions.Regex(@"\bIChangeService\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IChangeManager2", new System.Text.RegularExpressions.Regex(@"\bIChangeManager2\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IModification2", new System.Text.RegularExpressions.Regex(@"\bIModification2\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("IWSM_Document", new System.Text.RegularExpressions.Regex(@"\bIWSM_Document\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("ContinuousCompilationSuspendGuard", new System.Text.RegularExpressions.Regex(@"\bContinuousCompilationSuspendGuard\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("ComparisonManagerFactory", new System.Text.RegularExpressions.Regex(@"\bComparisonManagerFactory\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("DifferenceServiceFactory", new System.Text.RegularExpressions.Regex(@"\bDifferenceServiceFactory\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
            ("ChangeServiceFactory", new System.Text.RegularExpressions.Regex(@"\bChangeServiceFactory\b", System.Text.RegularExpressions.RegexOptions.CultureInvariant)),
        };

        var offenders = new System.Collections.Generic.List<string>();
        foreach (string file in System.IO.Directory.EnumerateFiles(moduleDir, "*.cs", System.IO.SearchOption.AllDirectories))
        {
            string name = System.IO.Path.GetFileName(file);
            if (string.Equals(name, "AltiumSdkCompat.cs", System.StringComparison.OrdinalIgnoreCase)) continue;

            string text = System.IO.File.ReadAllText(file);
            foreach ((string label, System.Text.RegularExpressions.Regex pattern) in forbiddenOutsideCompat)
            {
                if (pattern.IsMatch(text))
                {
                    offenders.Add($"{System.IO.Path.GetRelativePath(moduleDir, file)} ({label})");
                }
            }
        }

        Assert.True(
            offenders.Count == 0,
            "AD24.10.1-absent SDK symbols must stay shimmed inside AltiumSdkCompat.cs. Found direct references in: " +
            string.Join(", ", offenders));
    }

    [Fact]
    public void Identity_and_release_table_pin_net6_package_to_ad24_floor()
    {
        string extRoot = FindExtensionRoot();
        using var idDoc = System.Text.Json.JsonDocument.Parse(
            System.IO.File.ReadAllText(System.IO.Path.Combine(extRoot, "identity.json")));
        using var relDoc = System.Text.Json.JsonDocument.Parse(
            System.IO.File.ReadAllText(System.IO.Path.Combine(extRoot, "altium-releases.json")));

        var releasesByVersion = new System.Collections.Generic.Dictionary<string, string>(System.StringComparer.Ordinal);
        foreach (System.Text.Json.JsonElement rel in relDoc.RootElement.GetProperty("releases").EnumerateArray())
        {
            string version = rel.GetProperty("version").GetString() ?? string.Empty;
            string dotnet = rel.GetProperty("dotnet").GetString() ?? string.Empty;
            releasesByVersion[version] = dotnet;
        }

        Assert.True(releasesByVersion.TryGetValue("24.10.1", out string? ad24Dotnet), "altium-releases.json must list 24.10.1.");
        Assert.StartsWith("6.0.", ad24Dotnet, System.StringComparison.Ordinal);

        string? net6BuildHost = null;
        foreach (System.Text.Json.JsonElement pkg in idDoc.RootElement.GetProperty("packages").EnumerateArray())
        {
            string name = pkg.GetProperty("name").GetString() ?? string.Empty;
            string runtime = pkg.GetProperty("runtime").GetString() ?? string.Empty;
            string buildHost = pkg.GetProperty("build_host").GetString() ?? string.Empty;

            Assert.True(
                releasesByVersion.TryGetValue(buildHost, out string? hostDotnet),
                $"identity.json package '{name}' build_host '{buildHost}' must exist in altium-releases.json.");
            string major = hostDotnet!.Split('.')[0];
            Assert.Equal($"net{major}.0", runtime);

            if (name == "net6.0")
            {
                net6BuildHost = buildHost;
            }
        }

        Assert.Equal("24.10.1", net6BuildHost);
    }

    private static string FindExtensionRoot()
    {
        string? dir = System.AppContext.BaseDirectory;
        while (!string.IsNullOrEmpty(dir))
        {
            if (System.IO.File.Exists(System.IO.Path.Combine(dir, "identity.json")))
            {
                return dir;
            }

            dir = System.IO.Path.GetDirectoryName(dir);
        }

        throw new System.InvalidOperationException("Could not locate identity.json from test output directory.");
    }
}
