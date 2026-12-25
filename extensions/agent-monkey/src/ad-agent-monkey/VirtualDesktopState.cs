#nullable enable

using System;
using System.Runtime.InteropServices;

namespace AgentMonkey.Altium;

/// <summary>
/// Read-only Windows Virtual Desktop visibility queries using the documented
/// COM <c>IVirtualDesktopManager</c> interface and <c>DWMWA_CLOAKED</c>.
/// Must be called on Altium's STA UI thread; degrades gracefully to <c>null</c>
/// when unavailable (for example RDP, Server SKUs, or after explorer restart).
/// </summary>
internal static class VirtualDesktopState
{
    private const int DwmwaCloaked = 14;
    private const uint DwmCloakedShell = 0x00000002;

    /// <summary>
    /// Returns <c>true</c> if <paramref name="hwnd"/> is on the currently active
    /// Windows virtual desktop, <c>false</c> if it is on an inactive virtual
    /// desktop (or shell-cloaked), or <c>null</c> if the query is unavailable.
    /// </summary>
    internal static bool? TryIsOnCurrentVirtualDesktop(IntPtr hwnd)
    {
        if (hwnd == IntPtr.Zero)
        {
            return null;
        }

        // Fast DWM check: Windows sets DWM_CLOAKED_SHELL on top-level windows belonging to an inactive virtual desktop.
        uint? cloaked = TryGetDwmCloaked(hwnd);
        if (cloaked.HasValue && (cloaked.Value & DwmCloakedShell) != 0)
        {
            return false;
        }

        object? comObj = null;
        try
        {
            comObj = new VirtualDesktopManagerComObject();
            var manager = (IVirtualDesktopManager)comObj;
            int hr = manager.IsWindowOnCurrentVirtualDesktop(hwnd, out bool onCurrent);
            if (hr == 0)
            {
                return onCurrent;
            }
        }
        catch
        {
            // Degrade cleanly on environments without IVirtualDesktopManager or during shell restarts.
        }
        finally
        {
            if (comObj != null && Marshal.IsComObject(comObj))
            {
                try
                {
                    Marshal.ReleaseComObject(comObj);
                }
                catch
                {
                }
            }
        }

        return null;
    }

    internal static uint? TryGetDwmCloaked(IntPtr hwnd)
    {
        if (hwnd == IntPtr.Zero)
        {
            return null;
        }

        try
        {
            int hr = DwmGetWindowAttribute(hwnd, DwmwaCloaked, out uint cloaked, sizeof(uint));
            return hr == 0 ? cloaked : null;
        }
        catch
        {
            return null;
        }
    }

    [ComImport]
    [Guid("AA509086-5CA9-4C25-8F95-589D3C07B48A")]
    private class VirtualDesktopManagerComObject
    {
    }

    [ComImport]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    [Guid("A5CD92FF-29BE-454C-8D04-D82879FB3F1B")]
    private interface IVirtualDesktopManager
    {
        [PreserveSig]
        int IsWindowOnCurrentVirtualDesktop(IntPtr topLevelWindow, [MarshalAs(UnmanagedType.Bool)] out bool onCurrentDesktop);

        [PreserveSig]
        int GetWindowDesktopId(IntPtr topLevelWindow, out Guid desktopId);

        [PreserveSig]
        int MoveWindowToDesktop(IntPtr topLevelWindow, ref Guid desktopId);
    }

    [DllImport("dwmapi.dll")]
    private static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out uint pvAttribute, int cbAttribute);
}
