using System.Text;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.Json;
using AgentMonkey.Core.Libraries;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class LibraryHelpersTests
{
    [Theory]
    [InlineData("C:\\Libs\\Parts.SchLib", "schlib")]
    [InlineData("C:\\Libs\\Footprints.PcbLib", "pcblib")]
    [InlineData("C:\\Libs\\Misc.IntLib", "intlib")]
    [InlineData("C:\\Libs\\Catalog.DbLib", "dblib")]
    [InlineData("C:\\Libs\\Vault.SVNDbLib", "svndblib")]
    [InlineData("eLibIntegrated", "intlib")]
    [InlineData("eLibDatabase", "dblib")]
    [InlineData("C:\\Libs\\Readme.txt", "unknown")]
    public void CanonicalLibraryKind_NormalizesExtensionsAndAltiumTypeNames(string input, string expected)
    {
        Assert.Equal(expected, LibraryHelpers.CanonicalLibraryKind(input));
    }

    [Theory]
    [InlineData("C:\\Libs\\A.SchLib", true)]
    [InlineData("C:\\Libs\\A.PcbLib", true)]
    [InlineData("C:\\Libs\\A.IntLib", true)]
    [InlineData("C:\\Libs\\A.DbLib", true)]
    [InlineData("C:\\Libs\\A.SvnDbLib", true)]
    [InlineData("C:\\Libs\\A.SchDoc", false)]
    [InlineData("", false)]
    public void IsSupportedInstalledLibraryExtension_FiltersFileKinds(string path, bool expected)
    {
        Assert.Equal(expected, LibraryHelpers.IsSupportedInstalledLibraryExtension(path));
    }

    [Theory]
    [InlineData("install", "install")]
    [InlineData("ADD", "install")]
    [InlineData("uninstall", "uninstall")]
    [InlineData("remove", "uninstall")]
    [InlineData("activate", "activate")]
    [InlineData("enable", "activate")]
    [InlineData("deactivate", "deactivate")]
    [InlineData("disable", "deactivate")]
    [InlineData("bogus", "")]
    public void NormalizeManageAction_HandlesCanonicalAndAliases(string raw, string expected)
    {
        Assert.Equal(expected, LibraryHelpers.NormalizeManageAction(raw));
    }

    [Theory]
    [InlineData("symbol", "both", "symbol")]
    [InlineData("SCHLIB", "both", "symbol")]
    [InlineData("footprint", "symbol", "footprint")]
    [InlineData("pcblib", "symbol", "footprint")]
    [InlineData("both", "symbol", "both")]
    [InlineData("", "footprint", "footprint")]
    [InlineData("invalid", "symbol", "")]
    public void NormalizeSourceTarget_ResolvesExpectedTarget(string raw, string fallback, string expected)
    {
        Assert.Equal(expected, LibraryHelpers.NormalizeSourceTarget(raw, fallback));
    }

    [Fact]
    public void Session_ContractAcceptsAccountAndLicenseHealthFields()
    {
        string json = """
        {
          "type": "agent_monkey.session",
          "version": "a0",
          "source": "live",
          "extension_version": "2026.12.1.0",
          "host_version": "26.12.2.8",
          "process_id": 1234,
          "focused_project_path": "C:\\Work\\Board.PrjPcb",
          "current_document_path": "C:\\Work\\Main.SchDoc",
          "current_document_kind": "SCH",
          "open_project_count": 1,
          "is_licensed": true,
          "is_viewer_mode": false,
          "license_names": "Altium Designer Pro",
          "a365_signed_in": true,
          "workspace_connected": true,
          "workspace_name": "Demo Workspace",
          "a365_user": "Engineer"
        }
        """;

        System.Text.Json.JsonElement session = ContractJson.Read<Session>(Encoding.UTF8.GetBytes(json));
        Assert.True(session.GetProperty("is_licensed").GetBoolean());
        Assert.False(session.GetProperty("is_viewer_mode").GetBoolean());
        Assert.True(session.GetProperty("a365_signed_in").GetBoolean());
        Assert.True(session.GetProperty("workspace_connected").GetBoolean());
    }
}
