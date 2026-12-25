using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace AgentMonkey.Core.Http;

/// <summary>One parsed HTTP/1.1 request. Header names are case-insensitive.</summary>
public sealed class HttpRequest
{
    public HttpRequest(
        string method,
        string path,
        IReadOnlyDictionary<string, string> headers,
        byte[] body,
        string query = "")
    {
        Method = method;
        Path = path;
        Headers = headers;
        Body = body;
        Query = query ?? string.Empty;
    }

    public string Method { get; }
    public string Path { get; }
    public string Query { get; }
    public IReadOnlyDictionary<string, string> Headers { get; }
    public byte[] Body { get; }

    public string? Header(string name) => Headers.TryGetValue(name, out string? value) ? value : null;
}

/// <summary>An HTTP response; the server always closes the connection after sending it.</summary>
public sealed class HttpResponse
{
    public HttpResponse(int status, byte[] body, string contentType = "application/json; charset=utf-8")
    {
        Status = status;
        Body = body;
        ContentType = contentType;
    }

    public int Status { get; }
    public byte[] Body { get; }
    public string ContentType { get; }
    public IDictionary<string, string> ExtraHeaders { get; } = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

    public byte[] Serialize()
    {
        var head = new StringBuilder();
        head.Append("HTTP/1.1 ").Append(Status.ToString(CultureInfo.InvariantCulture)).Append(' ').Append(Reason(Status)).Append("\r\n");
        if (Body.Length > 0)
        {
            head.Append("Content-Type: ").Append(ContentType).Append("\r\n");
        }

        head.Append("Content-Length: ").Append(Body.Length.ToString(CultureInfo.InvariantCulture)).Append("\r\n");
        head.Append("Cache-Control: no-store\r\n");
        head.Append("X-Content-Type-Options: nosniff\r\n");
        head.Append("Connection: close\r\n");
        foreach (KeyValuePair<string, string> header in ExtraHeaders)
        {
            head.Append(header.Key).Append(": ").Append(header.Value).Append("\r\n");
        }

        head.Append("\r\n");
        byte[] headBytes = Encoding.ASCII.GetBytes(head.ToString());
        var result = new byte[headBytes.Length + Body.Length];
        Buffer.BlockCopy(headBytes, 0, result, 0, headBytes.Length);
        Buffer.BlockCopy(Body, 0, result, headBytes.Length, Body.Length);
        return result;
    }

    private static string Reason(int status) => status switch
    {
        101 => "Switching Protocols",
        200 => "OK",
        202 => "Accepted",
        302 => "Found",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        409 => "Conflict",
        411 => "Length Required",
        413 => "Content Too Large",
        429 => "Too Many Requests",
        431 => "Request Header Fields Too Large",
        500 => "Internal Server Error",
        501 => "Not Implemented",
        503 => "Service Unavailable",
        504 => "Gateway Timeout",
        _ => "Status",
    };
}
