#nullable enable

using System;
using System.Collections.Generic;
using AgentMonkey.Core.Activity;

namespace AgentMonkey.Altium.Panel;

/// <summary>One line of a panel section: a label and the value shown beside it.</summary>
internal sealed class PanelField
{
    internal PanelField(string label, string value)
    {
        Label = label;
        Value = value;
    }

    internal string Label { get; }

    internal string Value { get; }
}

/// <summary>One clickable report item shown in the panel's Reports list.</summary>
internal sealed class PanelReportLink
{
    internal PanelReportLink(
        string title,
        string? filePath,
        string? url,
        string subtitle,
        DateTimeOffset timestampUtc = default,
        string? projectName = null,
        string? toolTip = null)
    {
        Title = title;
        FilePath = filePath;
        Url = url;
        Subtitle = subtitle;
        TimestampUtc = timestampUtc;
        ProjectName = projectName;
        ToolTip = toolTip;
    }

    internal string Title { get; }

    internal string? FilePath { get; }

    internal string? Url { get; }

    internal string Subtitle { get; }

    internal DateTimeOffset TimestampUtc { get; }

    internal string? ProjectName { get; }

    internal string? ToolTip { get; }
}

/// <summary>Callbacks invoked from buttons inside the Agent Monkey WPF panel.</summary>
internal sealed class PanelActions
{
    internal Func<string>? GetTerminalUrl { get; init; }

    internal Func<string>? GetNotServingReason { get; init; }

    internal Func<bool>? IsLightTheme { get; init; }

    internal Func<McpSettingsSnapshot>? GetMcpSettingsSnapshot { get; init; }

    internal Action? OnTokenRotated { get; init; }

    internal Action? RetryStartServer { get; init; }

    internal Action? OpenMcpSettings { get; init; }

    internal Action? OpenDocs { get; init; }

    internal Action? OpenDocsInBrowser { get; init; }

    internal Action<string, string>? OpenReportFile { get; init; }

    internal Action<string, string>? OpenReportUrl { get; init; }

    internal Action<string?, string?>? OpenReportInBrowser { get; init; }

    internal Action<string>? OpenFolder { get; init; }

    internal Action? OpenLog { get; init; }

    internal Action? ClearMessages { get; init; }

    internal Action<string, IReadOnlyList<string>?>? ShowInAltium { get; init; }
}

/// <summary>What the panel shows. The module builds it fresh on every refresh.</summary>
internal sealed class PanelContent
{
    internal PanelContent(
        IReadOnlyList<PanelField> status,
        IReadOnlyList<PanelField> config,
        IReadOnlyList<ActivityEntry>? messages = null,
        IReadOnlyList<PanelReportLink>? reports = null,
        string? reportsDirectory = null,
        string? focusedProjectName = null,
        int openProjectCount = 0,
        bool setupNeedsAttention = false,
        bool isServing = false,
        int activePort = 8770,
        int? fallbackFromPort = null,
        string? notServingReason = null)
    {
        Status = status;
        Config = config;
        Messages = messages ?? Array.Empty<ActivityEntry>();
        Reports = reports ?? Array.Empty<PanelReportLink>();
        ReportsDirectory = reportsDirectory;
        FocusedProjectName = focusedProjectName;
        OpenProjectCount = openProjectCount;
        SetupNeedsAttention = setupNeedsAttention;
        IsServing = isServing;
        ActivePort = activePort;
        FallbackFromPort = fallbackFromPort;
        NotServingReason = notServingReason;
    }

    internal IReadOnlyList<PanelField> Status { get; }

    internal IReadOnlyList<PanelField> Config { get; }

    internal IReadOnlyList<ActivityEntry> Messages { get; }

    internal IReadOnlyList<PanelReportLink> Reports { get; }

    internal string? ReportsDirectory { get; }

    internal string? FocusedProjectName { get; }

    internal int OpenProjectCount { get; }

    internal bool SetupNeedsAttention { get; }

    internal bool IsServing { get; }

    internal int ActivePort { get; }

    internal int? FallbackFromPort { get; }

    internal string? NotServingReason { get; }
}
