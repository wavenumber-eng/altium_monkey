#nullable enable

using System;
using System.Runtime.InteropServices;
using System.Windows.Threading;
using AgentMonkey.Altium.Panel;
using DXP;
using RT_ClientServerInterface;

namespace AgentMonkey.Altium;

/// <summary>
/// Preserves the active/visible docked panel (especially the Agent Monkey / Agent Terminal panel)
/// across Altium compile, ERC, and DRC calls that automatically bring Altium's native
/// <c>Messages</c> (ERC report) panel to the front of its docked panel group.
/// </summary>
internal static class PanelFocusGuard
{
    private const string MessagesPanelName = "Messages";

    private static WeakReference<AgentMonkeyPanelForm>? agentPanelRef;
    private static int nestingDepth;

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool IsWindowVisible(IntPtr hWnd);

    /// <summary>
    /// Registers the live docked <see cref="AgentMonkeyPanelForm"/> so the guard can verify
    /// actual Win32 visibility rather than relying solely on <c>IGUIManager.IsPanelVisibleInCurrentForm</c>,
    /// which can still return <c>true</c> while another tab in the same dock group covers the panel.
    /// </summary>
    internal static void RegisterAgentMonkeyPanel(AgentMonkeyPanelForm? form)
    {
        agentPanelRef = form != null ? new WeakReference<AgentMonkeyPanelForm>(form) : null;
    }

    internal static T Preserve<T>(Func<T> work)
    {
        if (nestingDepth > 0)
        {
            return work();
        }

        IGUIManager? gui = SafeCall(() => GlobalVars.Client?.GetGUIManager());
        bool agentPanelWasShown = IsAgentMonkeyPanelActuallyVisible(gui);
        bool messagesWasVisible = gui != null && SafeCall(() => gui.IsPanelVisibleInCurrentForm(MessagesPanelName));
        string? previousFocusedPanel = CaptureFocusedNonCompilePanel(gui);

        nestingDepth++;
        try
        {
            return work();
        }
        finally
        {
            nestingDepth--;
            if (gui != null && (agentPanelWasShown || !string.IsNullOrWhiteSpace(previousFocusedPanel)))
            {
                RestoreIfStolen(gui, agentPanelWasShown, messagesWasVisible, previousFocusedPanel);
                ScheduleDeferredRestores(gui, agentPanelWasShown, messagesWasVisible, previousFocusedPanel);
            }
        }
    }

    internal static void Preserve(Action work) =>
        Preserve<object?>(() =>
        {
            work();
            return null;
        });

    private static bool IsAgentMonkeyPanelActuallyVisible(IGUIManager? gui)
    {
        if (agentPanelRef != null &&
            agentPanelRef.TryGetTarget(out AgentMonkeyPanelForm? form) &&
            !form.IsDisposed)
        {
            try
            {
                if (form.IsHandleCreated)
                {
                    if (IsWindowVisible(form.Handle))
                    {
                        return true;
                    }

                    // Handle exists and Win32 reports hidden: covered by another tab in the dock group or closed.
                    return false;
                }

                if (form.Control is { IsVisible: true })
                {
                    return true;
                }
            }
            catch
            {
            }
        }

        // Fallback before the panel HWND exists.
        return gui != null && SafeCall(() => gui.IsPanelVisibleInCurrentForm(AgentMonkeyPanelView.PanelName));
    }

    private static string? CaptureFocusedNonCompilePanel(IGUIManager? gui)
    {
        if (gui == null)
        {
            return null;
        }

        string? focused = SafeCall(() => gui.GetFocusedPanelName());
        if (!string.IsNullOrWhiteSpace(focused) && !IsCompileReportPanel(focused))
        {
            return focused;
        }

        return null;
    }

    private static bool IsCompileReportPanel(string? panelName) =>
        !string.IsNullOrWhiteSpace(panelName) &&
        (string.Equals(panelName, MessagesPanelName, StringComparison.OrdinalIgnoreCase) ||
         string.Equals(panelName, "Validation", StringComparison.OrdinalIgnoreCase) ||
         string.Equals(panelName, "PCB Rules And Violations", StringComparison.OrdinalIgnoreCase));

    private static void RestoreIfStolen(
        IGUIManager gui,
        bool agentPanelWasShown,
        bool messagesWasVisible,
        string? previousFocusedPanel)
    {
        try
        {
            string? currentFocused = SafeCall(() => gui.GetFocusedPanelName());
            bool compilePanelFocused = IsCompileReportPanel(currentFocused);

            if (agentPanelWasShown)
            {
                bool agentStillVisible = IsAgentMonkeyPanelActuallyVisible(gui);
                bool messagesPoppedOpen = !messagesWasVisible && SafeCall(() => gui.IsPanelVisibleInCurrentForm(MessagesPanelName));
                if (!agentStillVisible || compilePanelFocused || messagesPoppedOpen)
                {
                    ActivatePanel(gui, AgentMonkeyPanelView.PanelName);
                    return;
                }
            }

            if (!string.IsNullOrWhiteSpace(previousFocusedPanel))
            {
                bool targetStillVisible = SafeCall(() => gui.IsPanelVisibleInCurrentForm(previousFocusedPanel!));
                if (compilePanelFocused || !targetStillVisible)
                {
                    ActivatePanel(gui, previousFocusedPanel!);
                }
            }
        }
        catch
        {
        }
    }

    private static void ActivatePanel(IGUIManager gui, string panelName)
    {
        try
        {
            gui.SetPanelVisibleInCurrentForm(panelName, true);
        }
        catch
        {
        }

        try
        {
            gui.SetPanelActiveInCurrentForm(panelName);
        }
        catch
        {
        }
    }

    private static void ScheduleDeferredRestores(
        IGUIManager gui,
        bool agentPanelWasShown,
        bool messagesWasVisible,
        string? previousFocusedPanel)
    {
        try
        {
            Dispatcher dispatcher = Dispatcher.CurrentDispatcher;
            dispatcher.BeginInvoke(
                DispatcherPriority.ApplicationIdle,
                new Action(() => RestoreIfStolen(gui, agentPanelWasShown, messagesWasVisible, previousFocusedPanel)));

            // Altium's Delphi VCL message pump can switch the docked tab to Messages
            // asynchronously after DM_Compile returns. Re-check twice on a short timer
            // (150 ms and 400 ms) and stop immediately once settled.
            int remainingChecks = 2;
            var timer = new DispatcherTimer(DispatcherPriority.Background, dispatcher)
            {
                Interval = TimeSpan.FromMilliseconds(150),
            };
            timer.Tick += (_, _) =>
            {
                remainingChecks--;
                try
                {
                    bool messagesPresent = SafeCall(() => gui.IsPanelVisibleInCurrentForm(MessagesPanelName)) ||
                        IsCompileReportPanel(SafeCall(() => gui.GetFocusedPanelName()));
                    if (messagesPresent)
                    {
                        RestoreIfStolen(gui, agentPanelWasShown, messagesWasVisible, previousFocusedPanel);
                    }
                }
                catch
                {
                }

                if (remainingChecks <= 0)
                {
                    timer.Stop();
                }
                else
                {
                    timer.Interval = TimeSpan.FromMilliseconds(250);
                }
            };
            timer.Start();
        }
        catch
        {
        }
    }

    private static T SafeCall<T>(Func<T> call)
    {
        try
        {
            return call();
        }
        catch
        {
            return default!;
        }
    }
}
