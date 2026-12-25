using System;
using System.Collections.Generic;
using System.Net.WebSockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace AgentMonkey.Core.Http;

/// <summary>
/// Decision returned by a <see cref="LoopbackServer"/> WebSocket upgrade hook:
/// either reject with a normal HTTP response or accept and take over the upgraded socket.
/// </summary>
public sealed class WebSocketUpgradeDecision
{
    private WebSocketUpgradeDecision(
        HttpResponse? rejection,
        string? subProtocol,
        Func<WebSocket, CancellationToken, Task>? sessionHandler,
        Action? onUpgradeAborted)
    {
        Rejection = rejection;
        SubProtocol = subProtocol;
        SessionHandler = sessionHandler;
        OnUpgradeAborted = onUpgradeAborted;
    }

    public HttpResponse? Rejection { get; }

    public string? SubProtocol { get; }

    public Func<WebSocket, CancellationToken, Task>? SessionHandler { get; }

    public Action? OnUpgradeAborted { get; }

    public static WebSocketUpgradeDecision Reject(HttpResponse response) =>
        new(response ?? throw new ArgumentNullException(nameof(response)), null, null, null);

    public static WebSocketUpgradeDecision Accept(
        string? subProtocol,
        Func<WebSocket, CancellationToken, Task> sessionHandler,
        Action? onUpgradeAborted = null) =>
        new(null, subProtocol, sessionHandler ?? throw new ArgumentNullException(nameof(sessionHandler)), onUpgradeAborted);
}

/// <summary>RFC 6455 HTTP/1.1 WebSocket opening handshake helpers.</summary>
public static class WebSocketHandshake
{
    /// <summary>RFC 6455 §1.3 globally unique identifier appended to Sec-WebSocket-Key.</summary>
    public const string Rfc6455Guid = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

    public static bool IsUpgradeRequest(HttpRequest request)
    {
        if (!string.Equals(request.Method, "GET", StringComparison.Ordinal))
        {
            return false;
        }

        string? upgrade = request.Header("Upgrade");
        if (string.IsNullOrWhiteSpace(upgrade) ||
            !HeaderContainsToken(upgrade, "websocket"))
        {
            return false;
        }

        string? connection = request.Header("Connection");
        return !string.IsNullOrWhiteSpace(connection) &&
            HeaderContainsToken(connection, "upgrade");
    }

    public static bool IsValidKey(string? secWebSocketKey)
    {
        if (string.IsNullOrWhiteSpace(secWebSocketKey))
        {
            return false;
        }

        try
        {
            byte[] decoded = Convert.FromBase64String(secWebSocketKey.Trim());
            return decoded.Length == 16;
        }
        catch (FormatException)
        {
            return false;
        }
    }

    /// <summary>Computes the RFC 6455 §4.2.2 <c>Sec-WebSocket-Accept</c> header value.</summary>
    public static string ComputeAcceptKey(string secWebSocketKey)
    {
        if (string.IsNullOrWhiteSpace(secWebSocketKey))
        {
            throw new ArgumentException("Sec-WebSocket-Key must not be empty.", nameof(secWebSocketKey));
        }

        string combined = secWebSocketKey.Trim() + Rfc6455Guid;
        byte[] hash = SHA1.HashData(Encoding.ASCII.GetBytes(combined));
        return Convert.ToBase64String(hash);
    }

    public static IReadOnlyList<string> ParseSubProtocols(string? headerValue)
    {
        if (string.IsNullOrWhiteSpace(headerValue))
        {
            return Array.Empty<string>();
        }

        var result = new List<string>();
        foreach (string raw in headerValue.Split(','))
        {
            string trimmed = raw.Trim();
            if (trimmed.Length > 0)
            {
                result.Add(trimmed);
            }
        }

        return result;
    }

    public static byte[] BuildUpgradeResponse(string acceptKey, string? subProtocol)
    {
        var head = new StringBuilder();
        head.Append("HTTP/1.1 101 Switching Protocols\r\n");
        head.Append("Upgrade: websocket\r\n");
        head.Append("Connection: Upgrade\r\n");
        head.Append("Sec-WebSocket-Accept: ").Append(acceptKey).Append("\r\n");
        if (!string.IsNullOrWhiteSpace(subProtocol))
        {
            head.Append("Sec-WebSocket-Protocol: ").Append(subProtocol.Trim()).Append("\r\n");
        }

        head.Append("\r\n");
        return Encoding.ASCII.GetBytes(head.ToString());
    }

    private static bool HeaderContainsToken(string headerValue, string expectedToken)
    {
        foreach (string part in headerValue.Split(','))
        {
            if (string.Equals(part.Trim(), expectedToken, StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
        }

        return false;
    }
}
