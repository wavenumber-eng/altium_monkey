using System.Runtime.InteropServices;
using AgentMonkey.Altium;
using RT_ClientServerInterface;

// Altium's managed-plugin loader resolves the fixed type CSharpPlugin.PluginFactory.
// The namespace is a loader requirement, not the module identity.
namespace CSharpPlugin;

public interface IPluginFactory
{
    object InvokePluginFactory(IClient client);
}

[ComVisible(true)]
[ClassInterface(ClassInterfaceType.None)]
public sealed class PluginFactory : IPluginFactory
{
    public object InvokePluginFactory(IClient client)
    {
        return new AgentMonkeyServerModule(client);
    }
}
