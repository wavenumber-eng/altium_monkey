using System;
using System.IO;
using System.Text.Json;
using System.Threading;
using System.Windows.Threading;
using AgentMonkey.Core.Operations;
using AgentMonkeyWpf;
using DXP;
using RT_ClientServerInterface;

namespace AgentMonkey.Altium.Panel;

/// <summary>
/// Creates, shows and refreshes the Agent Monkey panel. Registration follows
/// Panel Monkey's parts panel: the view is added to the module and the client
/// at startup, and Altium docks it when the panel is opened.
/// </summary>
internal sealed class PanelHost
{
    private readonly IClient client;
    private readonly ServerModule module;
    private readonly Dispatcher dispatcher;
    private readonly Func<bool, PanelContent> content;
    private readonly PanelActions actions;
    private AgentMonkeyPanelView view;
    private int refreshQueued;
    private int pendingReportsScan;

    internal PanelHost(
        IClient client,
        ServerModule module,
        Dispatcher dispatcher,
        Func<bool, PanelContent> content,
        PanelActions actions = null)
    {
        this.client = client;
        this.module = module;
        this.dispatcher = dispatcher;
        this.content = content;
        this.actions = actions;
    }

    /// <summary>Returns the panel's view, creating and registering it once. UI thread only.</summary>
    internal AgentMonkeyPanelView EnsureView()
    {
        if (view != null && view.Form != null && !view.Form.IsDisposed)
        {
            PanelFocusGuard.RegisterAgentMonkeyPanel(view.Form);
            return view;
        }

        IServerView stale = view;
        view = null;
        IServerView registered = client?.GetServerViewFromName(AgentMonkeyPanelView.PanelName);
        if (registered is AgentMonkeyPanelView existing &&
            existing.Form != null &&
            !existing.Form.IsDisposed)
        {
            view = existing;
            PanelFocusGuard.RegisterAgentMonkeyPanel(view.Form);
            return view;
        }

        RemoveStaleView(stale);
        if (registered != null && !ReferenceEquals(registered, stale))
        {
            RemoveStaleView(registered);
        }

        view = new AgentMonkeyPanelView(new AgentMonkeyPanelForm(content, actions, client));
        PanelFocusGuard.RegisterAgentMonkeyPanel(view.Form);
        module.AddServerView(view);
        client?.AddServerView(view);
        return view;
    }

    private void RemoveStaleView(IServerView stale)
    {
        if (stale == null)
        {
            return;
        }

        try
        {
            client?.RemoveServerView(stale);
        }
        catch
        {
        }

        try
        {
            module.RemoveServerView(stale);
        }
        catch
        {
        }
    }

    /// <summary>Opens the panel in Altium's current window. UI thread only.</summary>
    internal void Show()
    {
        EnsureView();
        IGUIManager gui = client.GetGUIManager();
        gui.SetPanelVisibleInCurrentForm(AgentMonkeyPanelView.PanelName, true);
        try
        {
            gui.SetPanelActiveInCurrentForm(AgentMonkeyPanelView.PanelName);
        }
        catch
        {
        }

        RefreshNow(includeReports: true);
    }

    /// <summary>Opens the panel and switches to its embedded Terminal tab. UI thread safe.</summary>
    internal void ShowTerminal()
    {
        if (!dispatcher.CheckAccess())
        {
            dispatcher.BeginInvoke(new Action(ShowTerminal));
            return;
        }

        Show();
        EnsureView().Form.EnsureControl()?.SelectTerminalTab();
    }

    /// <summary>Opens the panel and switches to its Messages tab. UI thread safe.</summary>
    internal void ShowMessages()
    {
        if (!dispatcher.CheckAccess())
        {
            dispatcher.BeginInvoke(new Action(ShowMessages));
            return;
        }

        Show();
        EnsureView().Form.EnsureControl()?.SelectMessagesTab();
    }

    /// <summary>Opens the panel and switches to its Setup tab. UI thread safe.</summary>
    internal void ShowSetup()
    {
        if (!dispatcher.CheckAccess())
        {
            dispatcher.BeginInvoke(new Action(ShowSetup));
            return;
        }

        Show();
        EnsureView().Form.EnsureControl()?.SelectSetupTab();
    }

    /// <summary>Ensures the docked terminal browser is loaded and pointed at the active loopback server.</summary>
    internal void EnsureTerminalBrowserLoaded()
    {
        try
        {
            void Run()
            {
                if (view?.Form != null && !view.Form.IsDisposed)
                {
                    view.Form.Control?.EnsureTerminalBrowserLoaded(onlyIfVisible: true);
                }
            }

            if (dispatcher.CheckAccess())
            {
                Run();
            }
            else if (!dispatcher.HasShutdownStarted)
            {
                dispatcher.BeginInvoke(new Action(Run));
            }
        }
        catch (Exception exception)
        {
            ModuleLog.Info("panel terminal ensure-loaded failed: " + exception.Message);
        }
    }

    /// <summary>Checks whether the embedded terminal browser host HWND is still alive and recovers if needed.</summary>
    internal void VerifyTerminalBrowserAlive()
    {
        try
        {
            void Run()
            {
                if (view?.Form != null && !view.Form.IsDisposed)
                {
                    view.Form.Control?.VerifyTerminalBrowserAlive();
                }
            }

            if (dispatcher.CheckAccess())
            {
                Run();
            }
            else if (!dispatcher.HasShutdownStarted)
            {
                dispatcher.BeginInvoke(new Action(Run));
            }
        }
        catch (Exception exception)
        {
            ModuleLog.Info("panel terminal health check failed: " + exception.Message);
        }
    }

    /// <summary>Tears down the embedded terminal browser when Altium stops the loopback server.</summary>
    internal void ResetTerminalBrowser()
    {
        try
        {
            void Run()
            {
                if (view?.Form != null && !view.Form.IsDisposed)
                {
                    view.Form.Control?.ResetTerminalBrowser();
                }
            }

            if (dispatcher.CheckAccess())
            {
                Run();
            }
            else if (!dispatcher.HasShutdownStarted)
            {
                dispatcher.BeginInvoke(new Action(Run));
            }
        }
        catch (Exception exception)
        {
            ModuleLog.Info("panel terminal reset failed: " + exception.Message);
        }
    }

    /// <summary>Schedules a coalesced panel refresh on the UI thread, from any thread.</summary>
    internal void Refresh(bool includeReports = false)
    {
        if (dispatcher.HasShutdownStarted)
        {
            return;
        }

        if (includeReports)
        {
            Interlocked.Exchange(ref pendingReportsScan, 1);
        }

        if (Interlocked.Exchange(ref refreshQueued, 1) == 1)
        {
            return;
        }

        dispatcher.BeginInvoke(DispatcherPriority.Background, new Action(() =>
        {
            Interlocked.Exchange(ref refreshQueued, 0);
            bool rescanReports = Interlocked.Exchange(ref pendingReportsScan, 0) == 1;
            if (!dispatcher.HasShutdownStarted)
            {
                RefreshNow(rescanReports);
            }
        }));
    }

    private void RefreshNow(bool includeReports = false)
    {
        try
        {
            if (view?.Form != null && !view.Form.IsDisposed)
            {
                view.Form.Control?.Refresh(includeReports);
            }
        }
        catch (Exception exception)
        {
            ModuleLog.Info("panel refresh failed: " + exception.Message);
        }
    }

    /// <summary>Opens the panel and writes what it shows; host tests use it.</summary>
    internal void WriteState(JsonElement input, Utf8JsonWriter writer)
    {
        Show();
        PanelControl control = EnsureView().Form.EnsureControl() ??
            throw new OperationException(500, "panel_failed", "The Agent Monkey panel failed to load; see " + ModuleLog.Path + ".");
        control.UpdateLayout();
        bool imageWritten = false;
        if (input.ValueKind == JsonValueKind.Object && input.TryGetProperty("image_path", out JsonElement image))
        {
            string path = image.GetString();
            if (!Path.IsPathRooted(path))
            {
                throw OperationException.BadInput("image_path must be an absolute path.");
            }

            control.WriteImage(path);
            imageWritten = true;
        }

        writer.WriteStartObject();
        writer.WriteString("type", "agent_monkey.panel_state");
        writer.WriteString("version", "a0");
        writer.WriteBoolean("visible", client.GetGUIManager().IsPanelVisibleInCurrentForm(AgentMonkeyPanelView.PanelName));
        writer.WriteStartArray("tabs");
        foreach (string caption in control.TabCaptions)
        {
            writer.WriteStringValue(caption);
        }

        writer.WriteEndArray();
        WriteFields(writer, "status", control.StatusShown);
        WriteFields(writer, "config", control.ConfigShown);
        writer.WriteBoolean("image_written", imageWritten);
        writer.WriteEndObject();
    }

    private static void WriteFields(Utf8JsonWriter writer, string name, System.Collections.Generic.IReadOnlyList<PanelField> fields)
    {
        writer.WriteStartArray(name);
        foreach (PanelField field in fields)
        {
            writer.WriteStartObject();
            writer.WriteString("label", field.Label);
            writer.WriteString("value", field.Value);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
    }
}
