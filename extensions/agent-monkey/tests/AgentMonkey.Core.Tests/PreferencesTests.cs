using System.Text.Json;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.Json;
using AgentMonkey.Core.Preferences;
using AgentMonkey.Core.Reports;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class PreferencesTests
{
    [Theory]
    [InlineData("Altium Dark Gray", null, "dark")]
    [InlineData("Altium Light Gray", null, "light")]
    [InlineData("Custom Light Studio", 0x404040u, "light")]
    [InlineData("Custom Dark Studio", 0xF5F5F5u, "dark")]
    [InlineData("Altium Classic", 0x404040u, "dark")]   // Dark gray #404040 (~0.25 lum)
    [InlineData("Altium Classic", 0xF5F5F5u, "light")]  // Light gray #F5F5F5 (~0.96 lum)
    [InlineData(null, 0x000000u, "dark")]               // Black
    [InlineData(null, 0xFFFFFFu, "light")]              // White
    [InlineData("", 0x00FF00u, "light")]                // Pure green in BGR (lum 0.7152 >= 0.5)
    [InlineData("", 0xFF0000u, "dark")]                 // Pure blue in BGR (lum 0.0722 < 0.5)
    [InlineData("", 0x0000FFu, "dark")]                 // Pure red in BGR (lum 0.2126 < 0.5)
    [InlineData(null, null, null)]
    public void ClassifyUiTheme_UsesHridAndBgrLuminanceFallback(string? hrid, uint? bgr, string? expected)
    {
        Assert.Equal(expected, PreferencesHelpers.ClassifyUiTheme(hrid, bgr));
    }

    [Theory]
    [InlineData("Altium Dark Gray", "Altium Dark Gray", null)]
    [InlineData("Altium Dark Gray", "altium dark gray", null)]
    [InlineData("Altium Dark Gray", "Altium Light Gray", "Altium Light Gray")]
    [InlineData("Altium Dark Gray", "", null)]
    [InlineData("Altium Dark Gray", null, null)]
    public void ResolvePendingThemeName_OnlyReturnsWhenSelectedDiffers(string current, string? selected, string? expected)
    {
        Assert.Equal(expected, PreferencesHelpers.ResolvePendingThemeName(current, selected));
    }

    [Theory]
    [InlineData("AltiumPortal", true)]
    [InlineData("altiumportal", true)]
    [InlineData("LicenseManager", true)]
    [InlineData("Client", false)]
    [InlineData("SCH", false)]
    [InlineData("PCB", false)]
    public void ReadBlockedServers_BlocksPortalAndLicenseManager(string server, bool expected)
    {
        Assert.Equal(expected, PreferencesHelpers.IsReadBlockedServer(server));
    }

    [Theory]
    [InlineData("AltiumPortal", "General", "User", true)]
    [InlineData("LicenseManager", "Seats", "Active", true)]
    [InlineData("Client", "Access", "LastWorkspace", true)]
    [InlineData("Client", "Access\\Cloud", "Endpoint", true)]
    [InlineData("EDMSInterface", "Session", "RefreshToken", true)]
    [InlineData("EDMSInterface", "Session", "ApiKey", true)]
    [InlineData("EDMSInterface", "Session", "api_key_v2", true)]
    [InlineData("VersionControl", "Git", "UserPassword", true)]
    [InlineData("VersionControl", "Git", "PasswdHash", true)]
    [InlineData("VersionControl", "Git", "AuthHeader", true)]
    [InlineData("VersionControl", "Git", "PrivateKeyPath", true)]
    [InlineData("Client", "Auth", "Endpoint", true)]
    [InlineData("Client", "Credentials", "Name", true)]
    [InlineData("Client", "Cookies", "SessionId", true)]
    [InlineData("Client", "JwtCache", "Payload", true)]
    [InlineData("Client", "ClientSecret", "Value", true)]
    [InlineData("Client", "Licensing", "SeatMode", true)]
    [InlineData("SCH", "General", "AutoBackupTime", false)]
    [InlineData("PCB", "Display", "GridStyle", false)]
    public void ShouldRedactRead_EnforcesSecretDenylist(string server, string section, string key, bool expected)
    {
        Assert.Equal(expected, PreferencesHelpers.ShouldRedactRead(server, section, key));
    }

    [Theory]
    [InlineData("server", "AltiumPortal", "General", "Setting", true)]
    [InlineData("server", "LicenseManager", "General", "Setting", true)]
    [InlineData("server", "ExtensionManager", "Installed", "Enabled", true)]
    [InlineData("server", "ProductImprovementProgram", "Telemetry", "OptIn", true)]
    [InlineData("server", "Client", "Access", "Mode", true)]
    [InlineData("server", "SCH", "General", "ApiToken", true)]
    [InlineData("server", "SCH", "General", "UserPassword", true)]
    [InlineData("server", "SCH", "General", "AccessLevel", true)]
    [InlineData("internal", null, null, "Cloud.AccessToken", true)]
    [InlineData("internal", null, null, "System.LicenseOverride", true)]
    [InlineData("server", "SCH", "General", "AutoBackupTime", false)]
    [InlineData("server", "PCB", "InteractiveRouting", "AutoNecking", false)]
    [InlineData("internal", null, null, "PCB.EnableModernRouting", false)]
    public void IsWriteBlockedTarget_EnforcesServerAndKeyGuardrails(
        string scope,
        string? server,
        string? section,
        string key,
        bool expectedBlocked)
    {
        bool blocked = PreferencesHelpers.IsWriteBlockedTarget(scope, server, section, key, out string reason);
        Assert.Equal(expectedBlocked, blocked);
        if (expectedBlocked)
        {
            Assert.False(string.IsNullOrWhiteSpace(reason));
        }
    }

    [Theory]
    [InlineData("internal", null, null, "PCB.AnyFeatureFlag", true)]
    [InlineData("server", "Client", "System", "UIThemeName", true)]
    [InlineData("server", "Client", "System", "SelectedUIThemeHRID", true)]
    [InlineData("server", "Client", "Localization", "ActivePack", true)]
    [InlineData("server", "Client", "System", "UseLocalizedDialogs", true)]
    [InlineData("server", "Client", "System", "UseSystemLocaleLanguage", true)]
    [InlineData("server", "SCH", "General", "AutoBackupTime", false)]
    [InlineData("server", "PCB", "Display", "DoOnlineDRC", false)]
    public void RequiresRestart_ClassifiesInternalThemeAndLocalization(
        string scope,
        string? server,
        string? section,
        string key,
        bool expected)
    {
        Assert.Equal(expected, PreferencesHelpers.RequiresRestart(scope, server, section, key));
    }

    [Theory]
    [InlineData("Client", 1)]
    [InlineData("TextEdit", 2)]
    [InlineData("PCB", 3)]
    [InlineData("AdvPCB", 3)]
    [InlineData("SCH", 4)]
    [InlineData("VersionControl", 8)]
    [InlineData("EDMSInterface", 26)]
    [InlineData("WorkspaceManager", 31)]
    [InlineData("Internal", 41)]
    [InlineData("CustomUnknownServer", 101)]
    public void GetPreferenceChangedMessageCode_MapsAltiumServers(string server, int expectedCode)
    {
        Assert.Equal(expectedCode, PreferencesHelpers.GetPreferenceChangedMessageCode(server));
    }

    [Fact]
    public void TryParseTypedValue_AndValuesMatch_WorkAcrossAllScalarTypes()
    {
        using JsonDocument doc = JsonDocument.Parse("""
        {
          "b_true": true,
          "b_str": "1",
          "i_num": 42,
          "i_str": "42",
          "d_num": 2.5,
          "s_val": "metric"
        }
        """);
        JsonElement root = doc.RootElement;

        Assert.True(PreferencesHelpers.TryParseTypedValue("bool", root.GetProperty("b_true"), out object? b1, out string bs1, out _));
        Assert.Equal(true, b1);
        Assert.Equal("true", bs1);
        Assert.True(PreferencesHelpers.ValuesMatch("bool", "1", root.GetProperty("b_true")));
        Assert.True(PreferencesHelpers.ValuesMatch("bool", "true", root.GetProperty("b_str")));
        Assert.False(PreferencesHelpers.ValuesMatch("bool", "false", root.GetProperty("b_true")));

        Assert.True(PreferencesHelpers.TryParseTypedValue("int", root.GetProperty("i_num"), out object? i1, out string is1, out _));
        Assert.Equal(42, i1);
        Assert.Equal("42", is1);
        Assert.True(PreferencesHelpers.ValuesMatch("int", "42", root.GetProperty("i_str")));
        Assert.False(PreferencesHelpers.ValuesMatch("int", "43", root.GetProperty("i_num")));

        Assert.True(PreferencesHelpers.TryParseTypedValue("double", root.GetProperty("d_num"), out object? d1, out string ds1, out _));
        Assert.Equal(2.5, d1);
        Assert.Equal("2.5", ds1);
        Assert.True(PreferencesHelpers.ValuesMatch("double", "2.5000000000", root.GetProperty("d_num")));

        Assert.True(PreferencesHelpers.TryParseTypedValue("string", root.GetProperty("s_val"), out object? s1, out string ss1, out _));
        Assert.Equal("metric", s1);
        Assert.Equal("metric", ss1);
        Assert.True(PreferencesHelpers.ValuesMatch("string", "metric", root.GetProperty("s_val")));
        Assert.False(PreferencesHelpers.ValuesMatch("string", "imperial", root.GetProperty("s_val")));
    }

    [Fact]
    public void ParseKeyValueLine_PreservesEqualsInValues()
    {
        (string key, string val) = PreferencesHelpers.ParseKeyValueLine("Formula=A=B+C");
        Assert.Equal("Formula", key);
        Assert.Equal("A=B+C", val);
    }

    [Fact]
    public void FormatBgrHex_ConvertsBgrToRgbHex()
    {
        // Altium TColor 0x00BBGGRR: R=0x12, G=0x34, B=0x56 => #123456
        Assert.Equal("#123456", PreferencesHelpers.FormatBgrHex(0x00563412u));
    }

    [Fact]
    public void ReportRenderer_DefaultsToHostUiThemeWhenStyleThemeOmitted()
    {
        using JsonDocument omittedStyle = JsonDocument.Parse("""{"template":"design_review","title":"Theme Test"}""");
        string lightHtml = ReportRenderer.Render(omittedStyle.RootElement, defaultUiTheme: "light");
        string darkHtml = ReportRenderer.Render(omittedStyle.RootElement, defaultUiTheme: "dark");
        Assert.Contains("data-theme=\"light\"", lightHtml);
        Assert.Contains("data-theme=\"amber\"", darkHtml);

        // Explicit style.theme overrides host default.
        using JsonDocument explicitAmber = JsonDocument.Parse("""{"template":"design_review","title":"Explicit","style":{"theme":"amber"}}""");
        string overriddenHtml = ReportRenderer.Render(explicitAmber.RootElement, defaultUiTheme: "light");
        Assert.Contains("data-theme=\"amber\"", overriddenHtml);
    }

    [Fact]
    public void Contracts_ValidateSessionUiThemeAndPreferencesSchemas()
    {
        string sessionJson = """
        {
          "type": "agent_monkey.session",
          "version": "a0",
          "source": "live",
          "extension_version": "2026.12.1.0",
          "host_version": "26.12.2.9",
          "process_id": 1234,
          "focused_project_path": "",
          "current_document_path": "",
          "current_document_kind": "",
          "open_project_count": 0,
          "ui_theme": "light",
          "ui_theme_name": "Altium Light Gray",
          "ui_theme_pending_name": "Altium Dark Gray"
        }
        """;
        ContractJson.Read<Session>(StrictJson.Utf8(sessionJson));

        string getInput = """{"scope":"typed","domain":"all"}""";
        ContractJson.Read<GetPreferencesInput>(StrictJson.Utf8(getInput));

        string getResult = """
        {
          "type": "agent_monkey.preferences",
          "version": "a0",
          "source": "live",
          "scope": "summary",
          "ui_theme": "dark",
          "ui_theme_name": "Altium Dark Gray",
          "servers": [
            {"name":"SCH","exists":true,"read_only":false,"blocked":false,"section_count":12}
          ],
          "internal_options_count": 250,
          "beta_features_enabled": false,
          "typed": {
            "system": {"ui_theme":"dark","restore_open_documents":true},
            "schematic": {"auto_backup_time":10}
          },
          "warnings": []
        }
        """;
        ContractJson.Read<PreferencesResult>(StrictJson.Utf8(getResult));

        string updateInput = """
        {
          "scope": "server",
          "dry_run": true,
          "apply_live": true,
          "entries": [
            {"server":"SCH","section":"General","key":"AutoBackupTime","type":"int","value":15,"expect":10}
          ]
        }
        """;
        ContractJson.Read<UpdatePreferencesInput>(StrictJson.Utf8(updateInput));

        string updateResult = """
        {
          "type": "agent_monkey.preferences_update",
          "version": "a0",
          "source": "live",
          "scope": "server",
          "dry_run": true,
          "apply_status": "dry_run",
          "changed_count": 1,
          "previous_values": [
            {
              "server": "SCH",
              "section": "General",
              "key": "AutoBackupTime",
              "type": "int",
              "existed": true,
              "previous_value": "10",
              "new_value": "15",
              "changed": true,
              "restart_required": false
            }
          ],
          "warnings": []
        }
        """;
        ContractJson.Read<UpdatePreferencesResult>(StrictJson.Utf8(updateResult));
    }
}
