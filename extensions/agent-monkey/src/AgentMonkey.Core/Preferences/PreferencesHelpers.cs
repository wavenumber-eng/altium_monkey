using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace AgentMonkey.Core.Preferences;

/// <summary>
/// Host-free helpers for Altium UI theme classification, secret redaction,
/// write guardrails, value parsing/matching, and restart-required / message-code
/// classification for <c>get_session</c>, <c>get_preferences</c>, and
/// <c>update_preferences</c>.
/// </summary>
public static class PreferencesHelpers
{
    public const string RedactedPlaceholder = "[REDACTED]";

    public static readonly IReadOnlyList<string> WellKnownServers = new[]
    {
        "Client",
        "SCH",
        "PCB",
        "AdvPCB",
        "WorkspaceManager",
        "TextEdit",
        "VersionControl",
        "LayerStackManager",
        "MultiBoardAssembly",
        "UnifiedComponents",
    };

    private static readonly HashSet<string> ReadBlockedServers = new(StringComparer.OrdinalIgnoreCase)
    {
        "AltiumPortal",
        "LicenseManager",
    };

    private static readonly HashSet<string> WriteBlockedServers = new(StringComparer.OrdinalIgnoreCase)
    {
        "AltiumPortal",
        "LicenseManager",
        "ExtensionManager",
        "ProductImprovementProgram",
    };

    private static readonly Regex ReadSensitivePattern = new(
        @"(password|passwd|token|secret|apikey|api_key|auth|cookie|credential|jwt|refresh|privatekey|licens)",
        RegexOptions.IgnoreCase | RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex WriteSensitivePattern = new(
        @"(password|passwd|token|secret|apikey|api_key|auth|cookie|credential|jwt|refresh|privatekey|licens|access)",
        RegexOptions.IgnoreCase | RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex RestartRequiredKeyPattern = new(
        @"(^UIThemeName$|^SelectedUITheme|ThemeName|Localiz|Language|UseSystemLocaleLanguage|UseLocalized)",
        RegexOptions.IgnoreCase | RegexOptions.Compiled | RegexOptions.CultureInvariant);

    /// <summary>
    /// Classifies an Altium UI theme as <c>"light"</c> or <c>"dark"</c> using
    /// the theme HRID first (never <c>GetLayoutId()</c>, because Altium marks
    /// both Light Gray and Dark Gray with <c>layout="Dark"</c>), falling back to
    /// relative luminance of <c>PanelBackgroundColor</c> (BGR uint32).
    /// Returns <c>null</c> only when neither HRID nor color is available.
    /// </summary>
    public static string? ClassifyUiTheme(string? hrid, uint? panelBackgroundBgr = null)
    {
        string trimmed = (hrid ?? string.Empty).Trim();
        if (trimmed.Length > 0)
        {
            if (trimmed.IndexOf("Light", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                return "light";
            }

            if (trimmed.IndexOf("Dark", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                return "dark";
            }
        }

        if (panelBackgroundBgr.HasValue)
        {
            return ClassifyUiThemeFromBgr(panelBackgroundBgr.Value);
        }

        return null;
    }

    /// <summary>
    /// Computes relative luminance from an Altium BGR <c>TColor</c> (<c>0x00BBGGRR</c>)
    /// and returns <c>"light"</c> when luminance &gt;= 0.5, otherwise <c>"dark"</c>.
    /// </summary>
    public static string ClassifyUiThemeFromBgr(uint bgr)
    {
        double r = (bgr & 0xFF) / 255.0;
        double g = ((bgr >> 8) & 0xFF) / 255.0;
        double b = ((bgr >> 16) & 0xFF) / 255.0;
        double lum = (0.2126 * r) + (0.7152 * g) + (0.0722 * b);
        return lum >= 0.5 ? "light" : "dark";
    }

    /// <summary>
    /// Formats an Altium BGR <c>TColor</c> (<c>0x00BBGGRR</c>) as <c>#RRGGBB</c>.
    /// </summary>
    public static string FormatBgrHex(uint bgr)
    {
        int r = (int)(bgr & 0xFF);
        int g = (int)((bgr >> 8) & 0xFF);
        int b = (int)((bgr >> 16) & 0xFF);
        return string.Format(CultureInfo.InvariantCulture, "#{0:X2}{1:X2}{2:X2}", r, g, b);
    }

    /// <summary>
    /// Returns the pending UI theme HRID only when the selected HRID is non-empty
    /// and differs from the currently rendered HRID (meaning restart is pending).
    /// </summary>
    public static string? ResolvePendingThemeName(string? currentHrid, string? selectedHrid)
    {
        string current = (currentHrid ?? string.Empty).Trim();
        string selected = (selectedHrid ?? string.Empty).Trim();
        if (selected.Length == 0)
        {
            return null;
        }

        return string.Equals(current, selected, StringComparison.OrdinalIgnoreCase) ? null : selected;
    }

    /// <summary>True when reading this preference server root is blocked for security.</summary>
    public static bool IsReadBlockedServer(string? server)
    {
        string name = (server ?? string.Empty).Trim();
        return name.Length > 0 && ReadBlockedServers.Contains(name);
    }

    /// <summary>True when writing to this preference server root is hard-blocked.</summary>
    public static bool IsWriteBlockedServer(string? server)
    {
        string name = (server ?? string.Empty).Trim();
        return name.Length > 0 && WriteBlockedServers.Contains(name);
    }

    /// <summary>True when a section or key name matches the secret/credential read redaction denylist.</summary>
    public static bool IsSensitiveNameForRead(string? name)
    {
        string text = (name ?? string.Empty).Trim();
        return text.Length > 0 && ReadSensitivePattern.IsMatch(text);
    }

    /// <summary>True when a section/key must be redacted on read.</summary>
    public static bool ShouldRedactRead(string? server, string? section, string? key)
    {
        if (IsReadBlockedServer(server))
        {
            return true;
        }

        if (IsSensitiveNameForRead(section) || IsSensitiveNameForRead(key))
        {
            return true;
        }

        // Altium stores account/cloud access metadata under Client\Access.
        if (string.Equals((server ?? string.Empty).Trim(), "Client", StringComparison.OrdinalIgnoreCase) &&
            (section ?? string.Empty).IndexOf("Access", StringComparison.OrdinalIgnoreCase) >= 0)
        {
            return true;
        }

        return false;
    }

    /// <summary>True when a write target (server/section/key) is hard-blocked for security.</summary>
    public static bool IsWriteBlockedTarget(string scope, string? server, string? section, string? key, out string reason)
    {
        if (string.Equals(scope, "server", StringComparison.OrdinalIgnoreCase))
        {
            if (IsWriteBlockedServer(server))
            {
                reason = "Writes to preference server '" + (server ?? string.Empty).Trim() + "' are blocked for security.";
                return true;
            }
        }

        if (ShouldRedactRead(server, section, key))
        {
            reason = "Writes to sensitive preference '" + FormatTarget(scope, server, section, key) + "' are blocked for security.";
            return true;
        }

        if ((!string.IsNullOrWhiteSpace(section) && WriteSensitivePattern.IsMatch(section!)) ||
            (!string.IsNullOrWhiteSpace(key) && WriteSensitivePattern.IsMatch(key!)))
        {
            reason = "Writes to sensitive preference '" + FormatTarget(scope, server, section, key) + "' are blocked by the security denylist.";
            return true;
        }

        reason = string.Empty;
        return false;
    }

    /// <summary>Splits an <c>IOptionsReader.ReadAllValues</c> <c>Key=Value</c> line at the first <c>=</c>.</summary>
    public static (string Key, string Value) ParseKeyValueLine(string? line)
    {
        if (string.IsNullOrEmpty(line))
        {
            return (string.Empty, string.Empty);
        }

        int eq = line.IndexOf('=');
        if (eq < 0)
        {
            return (line.Trim(), string.Empty);
        }

        return (line.Substring(0, eq).Trim(), line.Substring(eq + 1));
    }

    /// <summary>Normalizes Altium's <c>IInternalOptionsReader.GetOptionType</c> string to <c>bool</c>, <c>int</c>, <c>double</c>, or <c>string</c>.</summary>
    public static string NormalizeInternalOptionType(string? rawType)
    {
        string text = (rawType ?? string.Empty).Trim();
        if (text.StartsWith("bool", StringComparison.OrdinalIgnoreCase))
        {
            return "bool";
        }

        if (text.StartsWith("int", StringComparison.OrdinalIgnoreCase))
        {
            return "int";
        }

        if (text.StartsWith("double", StringComparison.OrdinalIgnoreCase) ||
            text.StartsWith("float", StringComparison.OrdinalIgnoreCase) ||
            text.StartsWith("single", StringComparison.OrdinalIgnoreCase) ||
            text.StartsWith("real", StringComparison.OrdinalIgnoreCase) ||
            text.StartsWith("ext", StringComparison.OrdinalIgnoreCase))
        {
            return "double";
        }

        return "string";
    }

    /// <summary>Parses a JSON scalar into the requested preference type and canonical string representation.</summary>
    public static bool TryParseTypedValue(
        string valueType,
        JsonElement element,
        out object? parsed,
        out string formatted,
        out string? error)
    {
        parsed = null;
        formatted = string.Empty;
        error = null;

        switch (valueType)
        {
            case "bool":
                if (TryParseBool(element, out bool b))
                {
                    parsed = b;
                    formatted = b ? "true" : "false";
                    return true;
                }

                error = "Expected a boolean value (true/false) for type 'bool'.";
                return false;

            case "int":
                if (TryParseInt(element, out int iv))
                {
                    parsed = iv;
                    formatted = iv.ToString(CultureInfo.InvariantCulture);
                    return true;
                }

                error = "Expected a 32-bit integer value for type 'int'.";
                return false;

            case "double":
                if (TryParseDouble(element, out double dv))
                {
                    parsed = dv;
                    formatted = dv.ToString("R", CultureInfo.InvariantCulture);
                    return true;
                }

                error = "Expected a finite numeric value for type 'double'.";
                return false;

            case "string":
                string s = element.ValueKind switch
                {
                    JsonValueKind.String => element.GetString() ?? string.Empty,
                    JsonValueKind.True => "true",
                    JsonValueKind.False => "false",
                    JsonValueKind.Number => element.GetRawText(),
                    _ => string.Empty,
                };
                if (element.ValueKind is JsonValueKind.String or JsonValueKind.True or JsonValueKind.False or JsonValueKind.Number)
                {
                    parsed = s;
                    formatted = s;
                    return true;
                }

                error = "Expected a string or scalar value for type 'string'.";
                return false;

            default:
                error = "Unsupported preference type '" + valueType + "'. Expected bool, int, double, or string.";
                return false;
        }
    }

    /// <summary>Checks whether a live preference string matches an optimistic <c>expect</c> JSON value.</summary>
    public static bool ValuesMatch(string valueType, string liveValue, JsonElement expectElement)
    {
        if (!TryParseTypedValue(valueType, expectElement, out object? expectedObj, out string expectedStr, out _))
        {
            return false;
        }

        switch (valueType)
        {
            case "bool":
                return TryParseBoolString(liveValue, out bool liveBool) && expectedObj is bool eb && liveBool == eb;

            case "int":
                return int.TryParse(liveValue.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out int liveInt) &&
                    expectedObj is int ei && liveInt == ei;

            case "double":
                return double.TryParse(liveValue.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out double liveDbl) &&
                    expectedObj is double ed && Math.Abs(liveDbl - ed) <= 1e-9;

            default:
                return string.Equals(liveValue, expectedStr, StringComparison.Ordinal);
        }
    }

    /// <summary>Checks whether two formatted values of the same preference type are equivalent.</summary>
    public static bool FormattedValuesEqual(string valueType, string left, string right)
    {
        switch (valueType)
        {
            case "bool":
                return TryParseBoolString(left, out bool lb) && TryParseBoolString(right, out bool rb) && lb == rb;

            case "int":
                return int.TryParse(left.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out int li) &&
                    int.TryParse(right.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out int ri) &&
                    li == ri;

            case "double":
                return double.TryParse(left.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out double ld) &&
                    double.TryParse(right.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out double rd) &&
                    Math.Abs(ld - rd) <= 1e-9;

            default:
                return string.Equals(left, right, StringComparison.Ordinal);
        }
    }

    /// <summary>
    /// Returns true when changing the target preference requires restarting Altium
    /// Designer to fully take effect (UI theme, localization/language, and
    /// internal/advanced options).
    /// </summary>
    public static bool RequiresRestart(string scope, string? server, string? section, string key)
    {
        if (string.Equals(scope, "internal", StringComparison.OrdinalIgnoreCase))
        {
            return true;
        }

        if (RestartRequiredKeyPattern.IsMatch(key ?? string.Empty))
        {
            return true;
        }

        if (!string.IsNullOrWhiteSpace(section) &&
            (section!.IndexOf("Localization", StringComparison.OrdinalIgnoreCase) >= 0 ||
             section.IndexOf("UITheme", StringComparison.OrdinalIgnoreCase) >= 0))
        {
            return true;
        }

        return false;
    }

    /// <summary>
    /// Maps an Altium preference server name to the matching
    /// <c>RT_ClientServerInterface.Consts.c*PreferencesChanged</c> listener code.
    /// </summary>
    public static int GetPreferenceChangedMessageCode(string? server)
    {
        string name = (server ?? string.Empty).Trim();
        if (name.Equals("Client", StringComparison.OrdinalIgnoreCase) ||
            name.Equals("System", StringComparison.OrdinalIgnoreCase) ||
            name.Equals("DXP", StringComparison.OrdinalIgnoreCase))
        {
            return 1; // cSystemPreferencesChanged
        }

        if (name.Equals("TextEdit", StringComparison.OrdinalIgnoreCase))
        {
            return 2; // cTextEditPreferencesChanged
        }

        if (name.Equals("PCB", StringComparison.OrdinalIgnoreCase) ||
            name.Equals("AdvPCB", StringComparison.OrdinalIgnoreCase) ||
            name.Equals("LayerStackManager", StringComparison.OrdinalIgnoreCase))
        {
            return 3; // cPCBPreferencesChanged
        }

        if (name.Equals("SCH", StringComparison.OrdinalIgnoreCase) ||
            name.Equals("AdvSch", StringComparison.OrdinalIgnoreCase))
        {
            return 4; // cSchPreferencesChanged
        }

        if (name.Equals("Camtastic", StringComparison.OrdinalIgnoreCase))
        {
            return 6; // cCamtasticPreferencesChanged
        }

        if (name.Equals("VersionControl", StringComparison.OrdinalIgnoreCase))
        {
            return 8; // cVersionControlPreferencesChanged
        }

        if (name.Equals("Embedded", StringComparison.OrdinalIgnoreCase))
        {
            return 12; // cEmbeddedPreferencesChanged
        }

        if (name.Equals("Scripting", StringComparison.OrdinalIgnoreCase))
        {
            return 14; // cScriptingPreferencesChanged
        }

        if (name.Equals("FPGA", StringComparison.OrdinalIgnoreCase))
        {
            return 15; // cFPGAPreferencesChanged
        }

        if (name.Equals("EDMS", StringComparison.OrdinalIgnoreCase) ||
            name.Equals("EDMSInterface", StringComparison.OrdinalIgnoreCase) ||
            name.Equals("UnifiedComponents", StringComparison.OrdinalIgnoreCase))
        {
            return 26; // cEDMSPreferencesChanged
        }

        if (name.Equals("WorkspaceManager", StringComparison.OrdinalIgnoreCase))
        {
            return 31; // cDXPServerPreferencesChanged
        }

        if (name.Equals("Internal", StringComparison.OrdinalIgnoreCase))
        {
            return 41; // cInternalOptionsChanged
        }

        return 101; // cPreferencesChangedAndSaved
    }

    public static bool TryParseBoolString(string? text, out bool value)
    {
        string trimmed = (text ?? string.Empty).Trim();
        if (trimmed.Equals("true", StringComparison.OrdinalIgnoreCase) || trimmed == "1")
        {
            value = true;
            return true;
        }

        if (trimmed.Equals("false", StringComparison.OrdinalIgnoreCase) || trimmed == "0")
        {
            value = false;
            return true;
        }

        value = false;
        return false;
    }

    private static bool TryParseBool(JsonElement element, out bool value)
    {
        if (element.ValueKind == JsonValueKind.True)
        {
            value = true;
            return true;
        }

        if (element.ValueKind == JsonValueKind.False)
        {
            value = false;
            return true;
        }

        if (element.ValueKind == JsonValueKind.String)
        {
            return TryParseBoolString(element.GetString(), out value);
        }

        if (element.ValueKind == JsonValueKind.Number && element.TryGetInt32(out int num) && (num == 0 || num == 1))
        {
            value = num == 1;
            return true;
        }

        value = false;
        return false;
    }

    private static bool TryParseInt(JsonElement element, out int value)
    {
        if (element.ValueKind == JsonValueKind.Number)
        {
            if (element.TryGetInt32(out value))
            {
                return true;
            }

            if (element.TryGetDouble(out double d) && !double.IsNaN(d) && !double.IsInfinity(d) &&
                d >= int.MinValue && d <= int.MaxValue && Math.Abs(d - Math.Truncate(d)) < 1e-12)
            {
                value = (int)Math.Truncate(d);
                return true;
            }
        }

        if (element.ValueKind == JsonValueKind.String &&
            int.TryParse((element.GetString() ?? string.Empty).Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out value))
        {
            return true;
        }

        value = 0;
        return false;
    }

    private static bool TryParseDouble(JsonElement element, out double value)
    {
        if (element.ValueKind == JsonValueKind.Number && element.TryGetDouble(out value) &&
            !double.IsNaN(value) && !double.IsInfinity(value))
        {
            return true;
        }

        if (element.ValueKind == JsonValueKind.String &&
            double.TryParse((element.GetString() ?? string.Empty).Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out value) &&
            !double.IsNaN(value) && !double.IsInfinity(value))
        {
            return true;
        }

        value = 0;
        return false;
    }

    private static string FormatTarget(string scope, string? server, string? section, string? key)
    {
        if (string.Equals(scope, "internal", StringComparison.OrdinalIgnoreCase))
        {
            return "internal:" + (key ?? string.Empty);
        }

        return (server ?? string.Empty) + "/" + (section ?? string.Empty) + "/" + (key ?? string.Empty);
    }
}
