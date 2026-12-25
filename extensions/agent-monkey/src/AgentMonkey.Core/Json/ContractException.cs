using System;

namespace AgentMonkey.Core.Json;

/// <summary>A payload that does not satisfy its contract.</summary>
public sealed class ContractException : Exception
{
    public ContractException(string code, string message)
        : base(message)
    {
        Code = code;
    }

    /// <summary>Stable machine-readable code, for example json_invalid.</summary>
    public string Code { get; }
}
