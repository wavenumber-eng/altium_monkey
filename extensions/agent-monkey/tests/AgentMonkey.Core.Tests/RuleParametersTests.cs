#nullable enable

using System.Collections.Generic;
using AgentMonkey.Core.DesignObjects;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class RuleParametersTests
{
    [Fact]
    public void Parse_reads_pipe_delimited_key_values_and_preserves_equals_in_values()
    {
        string raw = "|NAME=Clearance|GAP=6mil|SCOPE1EXPRESSION=InNet('GND') AND (Layer = 'Top')|EMPTY=|";
        Dictionary<string, string> parsed = RuleParameters.Parse(raw);

        Assert.Equal(4, parsed.Count);
        Assert.Equal("Clearance", parsed["name"]);
        Assert.Equal("6mil", parsed["GAP"]);
        Assert.Equal("InNet('GND') AND (Layer = 'Top')", parsed["SCOPE1EXPRESSION"]);
        Assert.Equal(string.Empty, parsed["EMPTY"]);
    }

    [Fact]
    public void Merge_updates_existing_keys_in_place_and_appends_new_keys()
    {
        string existing = "|UNIQUEID=ABC123|NAME=ViaCount|LIMIT=4|ENABLED=TRUE|";
        var patch = new Dictionary<string, string>
        {
            ["limit"] = "8",
            ["COMMENT"] = "Updated via raw_parameters",
        };

        string merged = RuleParameters.Merge(existing, patch, out List<string> problems);

        Assert.Empty(problems);
        Assert.Equal("|UNIQUEID=ABC123|NAME=ViaCount|LIMIT=8|ENABLED=TRUE|COMMENT=Updated via raw_parameters|", merged);
    }

    [Fact]
    public void Merge_rejects_protected_keys_and_delimiter_injection()
    {
        string existing = "|UNIQUEID=ABC123|NAME=Test|";
        var bad = new Dictionary<string, string>
        {
            ["UNIQUEID"] = "HACKED",
            ["GAP"] = "6mil|ENABLED=FALSE",
            ["BAD=KEY"] = "1",
        };

        string merged = RuleParameters.Merge(existing, bad, out List<string> problems);

        Assert.Equal(3, problems.Count);
        Assert.Equal(existing, merged);
    }

    [Fact]
    public void FormatBundleLine_and_ParseBundleLine_preserve_newlines_and_backslashes()
    {
        var input = new Dictionary<string, string>
        {
            ["NAME"] = "AM_MultiLine",
            ["COMMENT"] = "Line 1\r\nLine 2\nPath C:\\work\\new_dir",
            ["AM_RULEKIND"] = "CLEARANCE",
        };

        string line = RuleParameters.FormatBundleLine(input);
        Assert.DoesNotContain("\r", line);
        Assert.DoesNotContain("\n", line);

        Dictionary<string, string> parsed = RuleParameters.ParseBundleLine(line);
        Assert.Equal("AM_MultiLine", parsed["NAME"]);
        Assert.Equal("Line 1\r\nLine 2\nPath C:\\work\\new_dir", parsed["COMMENT"]);
        Assert.Equal("CLEARANCE", parsed["AM_RULEKIND"]);
    }
}
