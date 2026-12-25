using DXP;

namespace AgentMonkey.Altium.Panel;

/// <summary>Registers the panel form with Altium under the panel name the .ins declares.</summary>
public sealed class AgentMonkeyPanelView : ServerPanelView
{
    /// <summary>The panel name; it matches PanelInfo in the .ins.</summary>
    internal const string PanelName = "ad-agent-monkey";

    internal AgentMonkeyPanelView(AgentMonkeyPanelForm form)
        : base(form, PanelName, AgentMonkeyPanelForm.Title)
    {
        Form = form;
    }

    internal AgentMonkeyPanelForm Form { get; }
}
