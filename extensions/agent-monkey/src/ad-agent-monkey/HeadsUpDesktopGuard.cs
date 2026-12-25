#nullable enable

using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

namespace AgentMonkey.Altium;

/// <summary>
/// Narrowly scoped UI-thread Win32 guard used during <c>run_drc</c> when Altium's
/// main window is on an inactive Windows virtual desktop at the start of the check.
/// Targets ONLY Altium's native non-activating DRC progress overlay classes
/// (<c>TForm_HeadsUpInfoTranslucent</c> and <c>TForm_HeadsUpStatusTransparent</c>)
/// belonging to the current process and UI thread:
/// <list type="bullet">
/// <item>Re-owns unowned overlay forms to Altium's main window (<c>GWLP_HWNDPARENT</c>).</item>
/// <item>Strips <c>WS_EX_TOPMOST</c> when shown/positioned so they cannot float above unrelated desktops/windows.</item>
/// <item>Cloaks them via documented <c>DwmSetWindowAttribute(DWMWA_CLOAK)</c> while Altium remains shell-cloaked on an inactive virtual desktop (and uncloaks them immediately if the user switches onto Altium's desktop or when the guard disposes).</item>
/// </list>
/// Never invokes COM inside <c>WH_CALLWNDPROC</c>, never allocates on unmatched messages,
/// and never touches modal dialogs, confirmation prompts, or any other window class.
/// Must be created and disposed on Altium's STA UI thread.
/// </summary>
internal sealed class HeadsUpDesktopGuard : IDisposable
{
    private const int WhCallWndProc = 4;
    private const uint WmCreate = 0x0001;
    private const uint WmActivate = 0x0006;
    private const uint WmPaint = 0x000F;
    private const uint WmShowWindow = 0x0018;
    private const uint WmActivateApp = 0x001C;
    private const uint WmWindowPosChanging = 0x0046;
    private const uint WmWindowPosChanged = 0x0047;
    private const uint WmNcDestroy = 0x0082;

    private const int GwlStyle = -16;
    private const int GwlExStyle = -20;
    private const int GwlpHwndParent = -8;
    private const uint GwOwner = 4;
    private const long WsChild = 0x40000000L;
    private const long WsExTopMost = 0x00000008L;

    private static readonly IntPtr HwndNoTopMost = new IntPtr(-2);
    private const uint SwpNoSize = 0x0001;
    private const uint SwpNoMove = 0x0002;
    private const uint SwpNoActivate = 0x0010;
    private const uint SwpNoOwnerZOrder = 0x0200;
    private const uint SwpNoSendChanging = 0x0400;

    private const int DwmwaCloak = 13;
    private const uint DwmCloakedShell = 0x00000002;

    private const string HeadsUpInfoClass = "TForm_HeadsUpInfoTranslucent";
    private const string HeadsUpStatusClass = "TForm_HeadsUpStatusTransparent";

    private static readonly int WParamOffset = Marshal.OffsetOf<CWPSTRUCT>(nameof(CWPSTRUCT.wParam)).ToInt32();
    private static readonly int MessageOffset = Marshal.OffsetOf<CWPSTRUCT>(nameof(CWPSTRUCT.message)).ToInt32();
    private static readonly int HwndOffset = Marshal.OffsetOf<CWPSTRUCT>(nameof(CWPSTRUCT.hwnd)).ToInt32();

    private readonly IntPtr mainHwnd;
    private readonly uint processId;
    private readonly uint threadId;
    private readonly bool initiallyShellCloaked;
    private readonly HookProc callback;
    private readonly char[] classNameBuffer = new char[128];
    private readonly HashSet<IntPtr> cloakedWindows = new HashSet<IntPtr>();
    private readonly HashSet<IntPtr> countedReowned = new HashSet<IntPtr>();
    private readonly HashSet<IntPtr> countedCloaked = new HashSet<IntPtr>();
    private IntPtr hookHandle;
    private bool inCallback;
    private bool disposed;

    private HeadsUpDesktopGuard(IntPtr mainHwnd, bool initiallyShellCloaked)
    {
        this.mainHwnd = mainHwnd;
        this.initiallyShellCloaked = initiallyShellCloaked;
        processId = GetCurrentProcessId();
        threadId = GetCurrentThreadId();
        callback = OnCallWndProc;
        hookHandle = SetWindowsHookEx(WhCallWndProc, callback, IntPtr.Zero, threadId);
    }

    internal bool IsActive => hookHandle != IntPtr.Zero;

    internal int ReownedCount => countedReowned.Count;

    internal int CloakedCount => countedCloaked.Count;

    /// <summary>
    /// Installs the UI-thread guard when <paramref name="onCurrentDesktop"/> is <c>false</c>
    /// and <paramref name="mainHwnd"/> is a valid window. Returns <c>null</c> (no-op) when
    /// Altium is on the active virtual desktop or desktop state is unknown.
    /// </summary>
    internal static HeadsUpDesktopGuard? TryAcquire(IntPtr mainHwnd, bool? onCurrentDesktop)
    {
        if (mainHwnd == IntPtr.Zero || onCurrentDesktop != false || !IsWindow(mainHwnd))
        {
            return null;
        }

        // Capture initial DWM shell-cloak state outside WH_CALLWNDPROC so the hook
        // itself never invokes STA COM (IVirtualDesktopManager) during SendMessage.
        uint? cloaked = VirtualDesktopState.TryGetDwmCloaked(mainHwnd);
        bool shellCloaked = cloaked.HasValue && (cloaked.Value & DwmCloakedShell) != 0;

        var guard = new HeadsUpDesktopGuard(mainHwnd, shellCloaked);
        if (!guard.IsActive)
        {
            guard.Dispose();
            return null;
        }

        return guard;
    }

    public void Dispose()
    {
        if (disposed)
        {
            return;
        }

        disposed = true;
        try
        {
            if (hookHandle != IntPtr.Zero)
            {
                UnhookWindowsHookEx(hookHandle);
                hookHandle = IntPtr.Zero;
            }

            UncloakAllTrackedWindows();
        }
        catch
        {
            // Cleanup must never throw across Altium's UI thread.
        }
        finally
        {
            GC.KeepAlive(callback);
        }
    }

    private IntPtr OnCallWndProc(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode >= 0 && !inCallback && lParam != IntPtr.Zero)
        {
            uint message = unchecked((uint)Marshal.ReadInt32(lParam, MessageOffset));
            if (IsWatchedMessage(message))
            {
                inCallback = true;
                try
                {
                    IntPtr hwnd = Marshal.ReadIntPtr(lParam, HwndOffset);
                    if (hwnd == IntPtr.Zero)
                    {
                        // Ignore null-window messages.
                    }
                    else if (hwnd == mainHwnd)
                    {
                        // If the user switches onto Altium's desktop mid-DRC while overlays are stationary,
                        // mainHwnd loses DWM_CLOAKED_SHELL and receives activation/paint/position messages.
                        if (cloakedWindows.Count > 0 &&
                            initiallyShellCloaked &&
                            (message == WmActivate ||
                             message == WmActivateApp ||
                             message == WmWindowPosChanged ||
                             message == WmPaint) &&
                            IsMainWindowUncloakedByShell())
                        {
                            UncloakAllTrackedWindows();
                        }
                    }
                    else if (message == WmNcDestroy)
                    {
                        cloakedWindows.Remove(hwnd);
                    }
                    else if (message == WmCreate ||
                             message == WmWindowPosChanging ||
                             message == WmWindowPosChanged ||
                             (message == WmShowWindow && Marshal.ReadIntPtr(lParam, WParamOffset) != IntPtr.Zero))
                    {
                        HandleCandidateWindow(hwnd, allowSetWindowPos: message == WmShowWindow || message == WmWindowPosChanged);
                    }
                }
                catch
                {
                    // Never allow managed exceptions to unwind across native Win32/Delphi frames.
                }
                finally
                {
                    inCallback = false;
                }
            }
        }

        return CallNextHookEx(hookHandle, nCode, wParam, lParam);
    }

    private bool IsWatchedMessage(uint message) =>
        message == WmCreate ||
        message == WmShowWindow ||
        message == WmWindowPosChanging ||
        message == WmWindowPosChanged ||
        message == WmNcDestroy ||
        (cloakedWindows.Count > 0 &&
         initiallyShellCloaked &&
         (message == WmActivate || message == WmActivateApp || message == WmPaint));

    private bool IsMainWindowUncloakedByShell()
    {
        if (!initiallyShellCloaked || !IsWindow(mainHwnd))
        {
            return false;
        }

        uint? cloaked = VirtualDesktopState.TryGetDwmCloaked(mainHwnd);
        return cloaked.HasValue && (cloaked.Value & DwmCloakedShell) == 0;
    }

    private void UncloakAllTrackedWindows()
    {
        foreach (IntPtr hwnd in cloakedWindows)
        {
            // Verify class/ownership before uncloaking to avoid touching a recycled HWND.
            if (IsAllowedHeadsUpWindow(hwnd))
            {
                uint uncloak = 0;
                _ = DwmSetWindowAttribute(hwnd, DwmwaCloak, ref uncloak, sizeof(uint));
            }
        }

        cloakedWindows.Clear();
    }

    private void HandleCandidateWindow(IntPtr hwnd, bool allowSetWindowPos)
    {
        if (!IsAllowedHeadsUpWindow(hwnd))
        {
            return;
        }

        // Pure Win32 non-blocking check (never COM inside WH_CALLWNDPROC): if the user switched
        // onto Altium's desktop mid-DRC, uncloak all tracked overlays immediately.
        if (IsMainWindowUncloakedByShell())
        {
            UncloakAllTrackedWindows();
            return;
        }

        if (!IsWindow(mainHwnd))
        {
            return;
        }

        // 1. Re-own unowned top-level popup to Altium's main window on the hidden desktop.
        if (GetWindow(hwnd, GwOwner) == IntPtr.Zero)
        {
            _ = SetWindowLongPtrCompat(hwnd, GwlpHwndParent, mainHwnd);
            if (GetWindow(hwnd, GwOwner) == mainHwnd)
            {
                countedReowned.Add(hwnd);
            }
        }

        // 2. Remove WS_EX_TOPMOST once shown/positioned (not during half-constructed WM_CREATE).
        if (allowSetWindowPos)
        {
            long exStyle = GetWindowLongPtrCompat(hwnd, GwlExStyle).ToInt64();
            if ((exStyle & WsExTopMost) != 0)
            {
                _ = SetWindowPos(
                    hwnd,
                    HwndNoTopMost,
                    0,
                    0,
                    0,
                    0,
                    SwpNoMove | SwpNoSize | SwpNoActivate | SwpNoOwnerZOrder | SwpNoSendChanging);
            }
        }

        // 3. Cloak via DWM so Windows never paints this overlay onto the user's active desktop.
        uint cloak = 1;
        if (DwmSetWindowAttribute(hwnd, DwmwaCloak, ref cloak, sizeof(uint)) == 0)
        {
            cloakedWindows.Add(hwnd);
            countedCloaked.Add(hwnd);
        }
    }

    private bool IsAllowedHeadsUpWindow(IntPtr hwnd)
    {
        if (!IsWindow(hwnd))
        {
            return false;
        }

        uint tid = GetWindowThreadProcessId(hwnd, out uint pid);
        if (pid != processId || tid != threadId)
        {
            return false;
        }

        long style = GetWindowLongPtrCompat(hwnd, GwlStyle).ToInt64();
        if ((style & WsChild) != 0)
        {
            return false;
        }

        int len = GetClassName(hwnd, classNameBuffer, classNameBuffer.Length);
        if (len <= 0 || len > classNameBuffer.Length)
        {
            return false;
        }

        ReadOnlySpan<char> cls = classNameBuffer.AsSpan(0, len);
        return cls.Equals(HeadsUpInfoClass.AsSpan(), StringComparison.Ordinal) ||
            cls.Equals(HeadsUpStatusClass.AsSpan(), StringComparison.Ordinal);
    }

    private static IntPtr GetWindowLongPtrCompat(IntPtr hwnd, int index) =>
        IntPtr.Size == 8 ? GetWindowLongPtr64(hwnd, index) : new IntPtr(GetWindowLong32(hwnd, index));

    private static IntPtr SetWindowLongPtrCompat(IntPtr hwnd, int index, IntPtr value) =>
        IntPtr.Size == 8
            ? SetWindowLongPtr64(hwnd, index, value)
            : new IntPtr(SetWindowLong32(hwnd, index, value.ToInt32()));

    private delegate IntPtr HookProc(int nCode, IntPtr wParam, IntPtr lParam);

    [StructLayout(LayoutKind.Sequential)]
    private struct CWPSTRUCT
    {
        public IntPtr lParam;
        public IntPtr wParam;
        public uint message;
        public IntPtr hwnd;
    }

    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentProcessId();

    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr SetWindowsHookEx(int idHook, HookProc lpfn, IntPtr hMod, uint dwThreadId);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool UnhookWindowsHookEx(IntPtr hhk);

    [DllImport("user32.dll")]
    private static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool IsWindow(IntPtr hwnd);

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint processId);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetClassName(IntPtr hwnd, [Out] char[] name, int capacity);

    [DllImport("user32.dll")]
    private static extern IntPtr GetWindow(IntPtr hwnd, uint cmd);

    [DllImport("user32.dll", EntryPoint = "GetWindowLong", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern int GetWindowLong32(IntPtr hwnd, int nIndex);

    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtr", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr GetWindowLongPtr64(IntPtr hwnd, int nIndex);

    [DllImport("user32.dll", EntryPoint = "SetWindowLong", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern int SetWindowLong32(IntPtr hwnd, int nIndex, int dwNewLong);

    [DllImport("user32.dll", EntryPoint = "SetWindowLongPtr", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr SetWindowLongPtr64(IntPtr hwnd, int nIndex, IntPtr dwNewLong);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetWindowPos(
        IntPtr hwnd,
        IntPtr hwndInsertAfter,
        int x,
        int y,
        int cx,
        int cy,
        uint flags);

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int dwAttribute, ref uint pvAttribute, int cbAttribute);
}
