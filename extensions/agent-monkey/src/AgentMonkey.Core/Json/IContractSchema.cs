namespace AgentMonkey.Core.Json;

/// <summary>
/// Marker implemented by generated contract structs pointing to their embedded
/// JSON Schema filename under <c>AgentMonkey.Core.Schemas.*</c>.
/// </summary>
public interface IContractSchema
{
    string SchemaFile { get; }
}
