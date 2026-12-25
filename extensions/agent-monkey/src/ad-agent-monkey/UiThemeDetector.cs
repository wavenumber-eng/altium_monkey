#nullable enable

using System;
using AgentMonkey.Core.Preferences;
using RT_UIThemes;

namespace AgentMonkey.Altium;

/// <summary>
/// Snapshot of Altium Designer's currently rendered UI theme and any pending
/// restart-required theme switch.
/// </summary>
internal sealed record UiThemeInfo(
    string? Theme,
    string? ThemeName,
    string? PendingThemeName);

/// <summary>
/// Non-modal UI theme detector identical across AD25, Altium 26.1, and Altium 26.12.
/// Never reads <c>GetLayoutId()</c> (Altium declares <c>layout="Dark"</c> for
/// both Dark Gray and Light Gray in <c>EDP Themes.xml</c>); uses
/// <c>CurrentUITheme().GetHRID()</c> with a <c>PanelBackgroundColor</c>
/// relative-luminance fallback.
/// </summary>
internal static class UiThemeDetector
{
    internal static UiThemeInfo Read()
    {
        try
        {
            IUIThemeManager? manager = DXP.GlobalVars.UIThemeManager;
            if (manager == null)
            {
                return new UiThemeInfo(null, null, null);
            }

            IUITheme? current = null;
            try
            {
                current = manager.CurrentUITheme();
            }
            catch
            {
                // Ignore if theme manager has not initialized yet.
            }

            string? currentHrid = null;
            if (current != null)
            {
                try
                {
                    string? raw = current.GetHRID();
                    if (!string.IsNullOrWhiteSpace(raw))
                    {
                        currentHrid = raw.Trim();
                    }
                }
                catch
                {
                    // Fall through to PanelBackgroundColor luminance check.
                }
            }

            uint? panelBgBgr = null;
            if (current != null)
            {
                try
                {
                    if (current.GetThemeColor("PanelBackgroundColor", out uint bgr))
                    {
                        panelBgBgr = bgr;
                    }
                }
                catch
                {
                    // Keep null if color query fails.
                }
            }

            string? selectedHrid = null;
            try
            {
                string? rawSelected = manager.GetSelectedUIThemeHRID();
                if (!string.IsNullOrWhiteSpace(rawSelected))
                {
                    selectedHrid = rawSelected.Trim();
                }
            }
            catch
            {
                // Keep null if selected HRID cannot be queried.
            }

            string? theme = PreferencesHelpers.ClassifyUiTheme(currentHrid, panelBgBgr);
            string? pending = PreferencesHelpers.ResolvePendingThemeName(currentHrid, selectedHrid);
            return new UiThemeInfo(theme, currentHrid, pending);
        }
        catch
        {
            return new UiThemeInfo(null, null, null);
        }
    }
}
