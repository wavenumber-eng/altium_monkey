using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Threading;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;

namespace AgentMonkey.Altium;

/// <summary>
/// Runs queued work on Altium's UI thread through the Dispatcher captured when
/// the module was created, at normal priority.
/// </summary>
internal sealed class DispatcherUiInvoker : IUiInvoker
{
    private readonly Dispatcher dispatcher;

    internal DispatcherUiInvoker(Dispatcher dispatcher)
    {
        this.dispatcher = dispatcher;
    }

    public Task<T> InvokeAsync<T>(Func<T> work) => dispatcher.InvokeAsync(work, DispatcherPriority.Normal).Task;
}

/// <summary>
/// Detects a modal dialog. A modal disables the other visible top-level windows
/// of its thread, so a disabled Altium main window means one is open. Altium
/// reports more than one main-window handle, so every candidate on the UI
/// thread is checked. Call only on the UI thread.
/// </summary>
internal static class AltiumModalState
{
    private const uint WmClose = 0x0010;

    internal static bool MainWindowIsDisabled(IClient client) =>
        Candidates(client).Any(window => IsWindowVisible(window) && !IsWindowEnabled(window));

    /// <summary>One line per candidate window, for the log.</summary>
    internal static string Describe(IClient client) => string.Join("; ", Candidates(client).Select(window =>
    {
        var name = new StringBuilder(256);
        GetClassName(window, name, name.Capacity);
        uint thread = GetWindowThreadProcessId(window, out _);
        return "0x" + window.ToString("X") + " " + name + " visible=" + IsWindowVisible(window) +
            " enabled=" + IsWindowEnabled(window) + " thread=" + thread;
    })) + "; UI thread=" + GetCurrentThreadId();

    /// <summary>The first visible main-window candidate, for owning a dialog; zero when there is none.</summary>
    internal static IntPtr MainWindow(IClient client) => Candidates(client).FirstOrDefault(IsWindowVisible);

    /// <summary>Asks Altium to close its main window, as the user would.</summary>
    internal static bool PostClose(IClient client)
    {
        foreach (IntPtr window in Candidates(client))
        {
            if (IsWindowVisible(window) && PostMessage(window, WmClose, IntPtr.Zero, IntPtr.Zero))
            {
                return true;
            }
        }

        return false;
    }

    private static List<IntPtr> Candidates(IClient client)
    {
        var windows = new List<IntPtr>();
        void Add(Func<IntPtr> read)
        {
            try
            {
                // Process.MainWindowHandle can name another thread's helper window, such as an input indicator.
                IntPtr window = read();
                if (window != IntPtr.Zero && IsWindow(window) && !windows.Contains(window) &&
                    GetWindowThreadProcessId(window, out _) == GetCurrentThreadId())
                {
                    windows.Add(window);
                }
            }
            catch
            {
                // A candidate Altium cannot report is simply not checked.
            }
        }

        Add(() => client?.GetRealMainWindowHandle() ?? IntPtr.Zero);
        Add(() => client?.GetMainWindowHandle() ?? IntPtr.Zero);
        Add(() => Process.GetCurrentProcess().MainWindowHandle);
        return windows;
    }

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool IsWindow(IntPtr window);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool IsWindowEnabled(IntPtr window);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool IsWindowVisible(IntPtr window);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetClassName(IntPtr window, StringBuilder name, int capacity);

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);

    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool PostMessage(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);
}
