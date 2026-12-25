#nullable enable

using System;
using System.Collections.Generic;
using RT_ClientServerInterface;
using Rt_EDMS;
using DxpUtils = DXP.Utils;
using EdpUtils = EDP.Utils;

namespace AgentMonkey.Altium;

/// <summary>
/// Strictly non-modal snapshot of Altium Designer licensing/viewer state and
/// Altium 365 / Enterprise Workspace sign-in connectivity. Never invokes login,
/// license-acquisition, or workspace configuration UI dialogs, and never
/// reads or exposes session tokens, handles, or credentials.
/// </summary>
internal sealed record SessionAccountInfo(
    bool IsLicensed,
    bool IsViewerMode,
    string LicenseNames,
    bool A365SignedIn,
    bool WorkspaceConnected,
    string WorkspaceName,
    string A365User,
    string WorkspaceGuid = "",
    string WorkspaceUrl = "",
    string A365UserGuid = "",
    int? AvailableWorkspacesCount = null);

internal static class AccountAndLicenseProbe
{
    internal static SessionAccountInfo Read(IClient client)
    {
        bool isViewerMode = false;
        string licenseNames = string.Empty;
        bool isLicensed = false;

        try
        {
            isViewerMode = DxpUtils.IsAltiumViewer();
        }
        catch
        {
            // Keep default false if host does not expose viewer check.
        }

        try
        {
            ILicenseManager? licenseManager = client?.GetLicenseManager();
            if (licenseManager != null)
            {
                licenseManager.GetCurrentLicenseInfo(out string ids, out string names);
                licenseNames = (names ?? string.Empty).Trim();
                bool hasIds = !string.IsNullOrWhiteSpace(ids);
                bool hasNames = !string.IsNullOrWhiteSpace(licenseNames);
                isLicensed = (hasIds || hasNames) && !isViewerMode;
                if (!isLicensed && !hasIds && !hasNames)
                {
                    // Running without any active seat behaves as viewer/unlicensed mode.
                    isViewerMode = true;
                }
            }
        }
        catch
        {
            // Non-modal best-effort probe; never fail get_session.
        }

        bool a365SignedIn = false;
        bool workspaceConnected = false;
        string workspaceName = string.Empty;
        string workspaceGuid = string.Empty;
        string workspaceUrl = string.Empty;
        string a365User = string.Empty;
        string a365UserGuid = string.Empty;
        int? availableWorkspacesCount = null;

        try
        {
            IEDMS_DXPServerManager? dsm = EdpUtils.GetDXPServerManager();
            if (dsm != null)
            {
                try { a365SignedIn = dsm.IsLoggedInToCloud(); } catch { }
                try { workspaceConnected = dsm.IsConnected(); } catch { }

                try
                {
                    IEDMS_DXPServerUserInfo? userInfo = dsm.GetUserInfo();
                    if (userInfo != null)
                    {
                        string full = (userInfo.GetFullName() ?? string.Empty).Trim();
                        string user = (userInfo.GetUserName() ?? string.Empty).Trim();
                        a365User = full.Length > 0 ? full : user;
                        a365UserGuid = (userInfo.GetGUID() ?? string.Empty).Trim();
                    }
                }
                catch
                {
                    // Ignore when signed out.
                }

                try
                {
                    IEDMS_Vault? vault = dsm.GetEnterpriseVault();
                    if (vault != null)
                    {
                        string desc = (vault.GetDescription() ?? string.Empty).Trim();
                        string host = (vault.GetHostName() ?? string.Empty).Trim();
                        workspaceName = desc.Length > 0 ? desc : host;
                        workspaceGuid = (vault.GetVaultGUID() ?? string.Empty).Trim();
                        workspaceUrl = (vault.GetServiceURL() ?? string.Empty).Trim();
                        try
                        {
                            IEDMS_ConnectivityMonitor? mon = vault.GetConnectivityMonitor();
                            if (mon != null)
                            {
                                workspaceConnected = workspaceConnected || mon.GetIsConnected();
                            }
                        }
                        catch
                        {
                            // Keep dsm.IsConnected().
                        }
                    }
                }
                catch
                {
                    // Ignore when no workspace is connected.
                }
            }
        }
        catch
        {
            // Non-modal best-effort probe.
        }

        try
        {
            IEDMS_AFSManager? afs = EdpUtils.GetAFSManager();
            if (afs != null && afs.GetIsWorkspacesLoaded())
            {
                List<IEDMS_UserWorkspaceInfo> list = AltiumSdkCompat.ReadInterfaceList<IEDMS_UserWorkspaceInfo>(afs.GetWorkspaces());
                availableWorkspacesCount = list.Count;
            }
        }
        catch
        {
            // Ignore when AFS manager is unavailable or not loaded.
        }

        // On Altium Designer Develop (JWT/OAuth) and on-prem Enterprise Server / Concord Pro,
        // dsm.IsLoggedInToCloud() can return false even when the workspace is actively connected
        // with an authenticated user session. Treat an active connected workspace with user or
        // vault identity as signed in.
        if (!a365SignedIn &&
            workspaceConnected &&
            (!string.IsNullOrWhiteSpace(a365User) ||
             !string.IsNullOrWhiteSpace(a365UserGuid) ||
             !string.IsNullOrWhiteSpace(workspaceGuid)))
        {
            a365SignedIn = true;
        }

        return new SessionAccountInfo(
            isLicensed,
            isViewerMode,
            licenseNames,
            a365SignedIn,
            workspaceConnected,
            workspaceName,
            a365User,
            workspaceGuid,
            workspaceUrl,
            a365UserGuid,
            availableWorkspacesCount);
    }
}
