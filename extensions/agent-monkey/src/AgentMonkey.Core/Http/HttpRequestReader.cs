using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace AgentMonkey.Core.Http;

/// <summary>A request the reader refuses before any handler runs.</summary>
public sealed class HttpRequestException : Exception
{
    public HttpRequestException(int status, string code, string message)
        : base(message)
    {
        Status = status;
        Code = code;
    }

    public int Status { get; }
    public string Code { get; }
}

/// <summary>
/// Minimal HTTP/1.1 request reader for a loopback API: one request per
/// connection, origin-form targets, Content-Length bodies only, hard limits.
/// </summary>
public static class HttpRequestReader
{
    public const int MaximumHeaderBytes = 16 * 1024;
    public const int MaximumBodyBytes = 1024 * 1024;

    public static async Task<HttpRequest> ReadAsync(Stream stream, CancellationToken cancellation)
    {
        byte[] buffer = new byte[MaximumHeaderBytes];
        int filled = 0;
        int headerEnd = -1;
        while (headerEnd < 0)
        {
            if (filled == buffer.Length)
            {
                throw new HttpRequestException(431, "headers_too_large", "Request headers exceed " + MaximumHeaderBytes + " bytes.");
            }

            int read = await stream.ReadAsync(buffer.AsMemory(filled), cancellation).ConfigureAwait(false);
            if (read == 0)
            {
                throw new HttpRequestException(400, "bad_request", "Connection closed before the request headers ended.");
            }

            filled += read;
            headerEnd = IndexOfHeaderEnd(buffer, filled);
        }

        string head = Encoding.ASCII.GetString(buffer, 0, headerEnd);
        string[] lines = head.Split("\r\n");
        string[] requestLine = lines[0].Split(' ');
        if (requestLine.Length != 3 || requestLine[2] != "HTTP/1.1")
        {
            throw new HttpRequestException(400, "bad_request", "Expected an HTTP/1.1 request line.");
        }

        string method = requestLine[0];
        string target = requestLine[1];
        if (method.Length == 0 || !target.StartsWith('/'))
        {
            throw new HttpRequestException(400, "bad_request", "Expected an origin-form request target.");
        }

        var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        for (int i = 1; i < lines.Length; i++)
        {
            int colon = lines[i].IndexOf(':');
            if (colon <= 0)
            {
                throw new HttpRequestException(400, "bad_request", "Malformed header line.");
            }

            string name = lines[i].Substring(0, colon).Trim();
            string value = lines[i].Substring(colon + 1).Trim();
            if (!headers.TryAdd(name, value))
            {
                if (string.Equals(name, "Sec-WebSocket-Protocol", StringComparison.OrdinalIgnoreCase))
                {
                    headers[name] = headers[name] + ", " + value;
                }
                else
                {
                    throw new HttpRequestException(400, "bad_request", "Duplicate header '" + name + "'.");
                }
            }
        }

        byte[] body;
        int bodyStart = headerEnd + 4;
        if (headers.TryGetValue("Transfer-Encoding", out string? transferEncoding))
        {
            if (!string.Equals(transferEncoding, "chunked", StringComparison.OrdinalIgnoreCase))
            {
                throw new HttpRequestException(501, "unsupported_transfer_encoding", "Only Content-Length and chunked transfer encoding are supported.");
            }

            if (headers.ContainsKey("Content-Length"))
            {
                throw new HttpRequestException(400, "bad_request", "Send either Content-Length or Transfer-Encoding, not both.");
            }

            body = await ReadChunkedBodyAsync(stream, buffer, bodyStart, filled - bodyStart, cancellation).ConfigureAwait(false);
        }
        else
        {
            int length = 0;
            if (headers.TryGetValue("Content-Length", out string? lengthText))
            {
                if (!int.TryParse(lengthText, NumberStyles.None, CultureInfo.InvariantCulture, out length))
                {
                    throw new HttpRequestException(400, "bad_request", "Invalid Content-Length.");
                }

                if (length > MaximumBodyBytes)
                {
                    throw new HttpRequestException(413, "payload_too_large", "Request body exceeds " + MaximumBodyBytes + " bytes.");
                }
            }

            body = new byte[length];
            int alreadyRead = Math.Min(length, filled - bodyStart);
            Buffer.BlockCopy(buffer, bodyStart, body, 0, alreadyRead);
            int offset = alreadyRead;
            while (offset < length)
            {
                int read = await stream.ReadAsync(body.AsMemory(offset), cancellation).ConfigureAwait(false);
                if (read == 0)
                {
                    throw new HttpRequestException(400, "bad_request", "Connection closed before the request body ended.");
                }

                offset += read;
            }
        }

        int queryIndex = target.IndexOf('?');
        string path = queryIndex < 0 ? target : target.Substring(0, queryIndex);
        string query = queryIndex < 0 ? string.Empty : target.Substring(queryIndex + 1);
        return new HttpRequest(method, path, headers, body, query);
    }

    private static async Task<byte[]> ReadChunkedBodyAsync(
        Stream stream,
        byte[] initialBuffer,
        int initialOffset,
        int initialCount,
        CancellationToken cancellation)
    {
        var reader = new ChunkStreamReader(stream, initialBuffer, initialOffset, initialCount);
        using var output = new MemoryStream();
        while (true)
        {
            string sizeLine = await reader.ReadLineAsync(cancellation).ConfigureAwait(false);
            int semicolon = sizeLine.IndexOf(';');
            string sizeToken = (semicolon < 0 ? sizeLine : sizeLine.Substring(0, semicolon)).Trim();
            if (sizeToken.Length == 0 || !int.TryParse(sizeToken, NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out int chunkSize) || chunkSize < 0)
            {
                throw new HttpRequestException(400, "bad_request", "Invalid chunk size.");
            }

            if (chunkSize == 0)
            {
                // Drain optional trailer lines until the terminating empty line.
                while ((await reader.ReadLineAsync(cancellation).ConfigureAwait(false)).Length > 0)
                {
                }

                return output.ToArray();
            }

            if (output.Length + chunkSize > MaximumBodyBytes)
            {
                throw new HttpRequestException(413, "payload_too_large", "Request body exceeds " + MaximumBodyBytes + " bytes.");
            }

            byte[] chunk = await reader.ReadExactAsync(chunkSize, cancellation).ConfigureAwait(false);
            output.Write(chunk, 0, chunk.Length);
            string crlf = await reader.ReadLineAsync(cancellation).ConfigureAwait(false);
            if (crlf.Length != 0)
            {
                throw new HttpRequestException(400, "bad_request", "Expected CRLF after chunk data.");
            }
        }
    }

    private sealed class ChunkStreamReader
    {
        private readonly Stream stream;
        private readonly byte[] buffer = new byte[4096];
        private int position;
        private int count;

        public ChunkStreamReader(Stream stream, byte[] initialBuffer, int initialOffset, int initialCount)
        {
            this.stream = stream;
            if (initialCount > 0)
            {
                if (initialCount > buffer.Length)
                {
                    buffer = new byte[initialCount];
                }

                Buffer.BlockCopy(initialBuffer, initialOffset, buffer, 0, initialCount);
                count = initialCount;
            }
        }

        public async Task<string> ReadLineAsync(CancellationToken cancellation)
        {
            using var line = new MemoryStream();
            while (true)
            {
                byte next = await ReadByteAsync(cancellation).ConfigureAwait(false);
                if (next == '\r')
                {
                    byte lf = await ReadByteAsync(cancellation).ConfigureAwait(false);
                    if (lf != '\n')
                    {
                        throw new HttpRequestException(400, "bad_request", "Expected LF after CR in chunk framing.");
                    }

                    return Encoding.ASCII.GetString(line.ToArray());
                }

                if (line.Length >= 1024)
                {
                    throw new HttpRequestException(400, "bad_request", "Chunk framing line is too long.");
                }

                line.WriteByte(next);
            }
        }

        public async Task<byte[]> ReadExactAsync(int length, CancellationToken cancellation)
        {
            byte[] data = new byte[length];
            int filled = 0;
            while (filled < length)
            {
                if (position < count)
                {
                    int take = Math.Min(length - filled, count - position);
                    Buffer.BlockCopy(buffer, position, data, filled, take);
                    position += take;
                    filled += take;
                    continue;
                }

                await RefillAsync(cancellation).ConfigureAwait(false);
            }

            return data;
        }

        private async Task<byte> ReadByteAsync(CancellationToken cancellation)
        {
            if (position >= count)
            {
                await RefillAsync(cancellation).ConfigureAwait(false);
            }

            return buffer[position++];
        }

        private async Task RefillAsync(CancellationToken cancellation)
        {
            position = 0;
            count = await stream.ReadAsync(buffer.AsMemory(0, buffer.Length), cancellation).ConfigureAwait(false);
            if (count == 0)
            {
                throw new HttpRequestException(400, "bad_request", "Connection closed before the chunked request body ended.");
            }
        }
    }

    private static int IndexOfHeaderEnd(byte[] buffer, int length)
    {
        for (int i = 3; i < length; i++)
        {
            if (buffer[i - 3] == '\r' && buffer[i - 2] == '\n' && buffer[i - 1] == '\r' && buffer[i] == '\n')
            {
                return i - 3;
            }
        }

        return -1;
    }
}
