using System;

namespace AgentMonkey.Core.Operations;

/// <summary>
/// An operation refused or failed for a reason the caller can act on. The
/// server returns it as an error result with this status and code.
/// </summary>
public sealed class OperationException : Exception
{
    public OperationException(int status, string code, string message)
        : base(message)
    {
        Status = status;
        Code = code;
    }

    public int Status { get; }

    /// <summary>Stable machine-readable code, for example document_not_found.</summary>
    public string Code { get; }

    public static OperationException BadInput(string message) => new OperationException(400, "invalid_input", message);

    public static OperationException NotFound(string code, string message) => new OperationException(404, code, message);
}
