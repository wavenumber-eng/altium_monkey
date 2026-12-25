using System;
using System.Windows.Forms;
using System.Windows.Forms.Integration;
using AgentMonkeyWpf;
using DXP;
using RT_ClientServerInterface;

namespace AgentMonkey.Altium.Panel;

/// <summary>
/// The form Altium docks as the Agent Monkey panel. It hosts the WPF panel in
/// an ElementHost, as Panel Monkey's parts panel does.
/// </summary>
public sealed class AgentMonkeyPanelForm : ServerPanelForm
{
    internal const string Title = "Agent Monkey";

    private readonly IClient client;
    private readonly Func<bool, PanelContent> content;
    private readonly PanelActions actions;

    internal AgentMonkeyPanelForm(Func<bool, PanelContent> content, PanelActions actions = null, IClient client = null)
    {
        this.client = client;
        this.content = content;
        this.actions = actions;
        AutoScaleMode = AutoScaleMode.Font;
        ClientSize = new System.Drawing.Size(480, 620);
        Text = Title;
    }

    /// <summary>The WPF panel, or null when it failed to load.</summary>
    internal PanelControl Control { get; private set; }

    protected override void OnLoad(EventArgs e)
    {
        base.OnLoad(e);
        EnsureControl();
    }

    protected override void OnFormClosed(FormClosedEventArgs e)
    {
        // Reset the embedded WebView2 host when hidden/closed, without setting controlDisposed,
        // so Altium reusing a non-disposed ServerPanelForm cleanly re-initializes the terminal.
        Control?.ResetTerminalBrowser();
        base.OnFormClosed(e);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            Control?.DisposeControl();
        }

        base.Dispose(disposing);
    }

    /// <summary>Creates the WPF panel once; a failure shows a line of text, never a dialog.</summary>
    internal PanelControl EnsureControl()
    {
        if (Control != null || Controls.Count > 0)
        {
            return Control;
        }

        try
        {
            var created = new PanelControl(content, actions, client);
            Controls.Add(new ElementHost { Dock = DockStyle.Fill, Child = created });
            Control = created;
        }
        catch (Exception exception)
        {
            ModuleLog.Info("panel failed to load: " + exception);
            Controls.Add(new Label
            {
                Dock = DockStyle.Fill,
                AutoSize = false,
                Text = "The Agent Monkey panel failed to load. See " + ModuleLog.Path,
            });
        }

        return Control;
    }
}
