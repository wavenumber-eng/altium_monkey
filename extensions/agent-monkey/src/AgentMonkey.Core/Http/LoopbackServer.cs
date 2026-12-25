using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Net.WebSockets;
using System.Threading;
using System.Threading.Tasks;

namespace AgentMonkey.Core.Http;

/// <summary>The requested port (or fallback range) is already bound by another process.</summary>
public sealed class PortInUseException : Exception
{
    public PortInUseException(int port, Exception inner)
        : base("Port " + port + " on 127.0.0.1 is already in use; Agent Monkey did not start its server.", inner)
    {
        Port = port;
        RangeEndPort = port;
    }

    public PortInUseException(int startPort, int endPort, Exception inner)
        : base("Ports " + startPort + "-" + endPort + " on 127.0.0.1 are all in use; Agent Monkey did not start its server.", inner)
    {
        Port = startPort;
        RangeEndPort = endPort;
    }

    public int Port { get; }

    public int RangeEndPort { get; }
}

/// <summary>
/// Loopback-only TCP listener. It binds 127.0.0.1 with exclusive address use,
/// reads one request per connection and caps concurrent connections.
/// </summary>
public sealed class LoopbackServer : IDisposable
{
    public const int MaximumConcurrentRequests = 32;
    /// <summary>How long a client has to send its request.</summary>
    private static readonly TimeSpan ReadTimeout = TimeSpan.FromSeconds(30);

    /// <summary>A cap on handling one request, above the UI-thread queue's own start and run limits.</summary>
    private static readonly TimeSpan HandlerTimeout = TimeSpan.FromSeconds(180);

    private static readonly TimeSpan WebSocketKeepAlive = TimeSpan.FromSeconds(20);

    private readonly Func<HttpRequest, CancellationToken, Task<HttpResponse>> handler;
    private readonly Func<int, string, string, HttpResponse> errorResponse;
    private readonly Action<string> log;
    private readonly Func<HttpRequest, CancellationToken, Task<WebSocketUpgradeDecision?>>? webSocketUpgradeHandler;
    private readonly SemaphoreSlim slots = new SemaphoreSlim(MaximumConcurrentRequests, MaximumConcurrentRequests);
    private readonly CancellationTokenSource stopping = new CancellationTokenSource();
    private TcpListener? listener;
    private Task? acceptLoop;

    public LoopbackServer(
        int port,
        Func<HttpRequest, CancellationToken, Task<HttpResponse>> handler,
        Func<int, string, string, HttpResponse> errorResponse,
        Action<string> log,
        Func<HttpRequest, CancellationToken, Task<WebSocketUpgradeDecision?>>? webSocketUpgradeHandler = null)
    {
        Port = port;
        this.handler = handler;
        this.errorResponse = errorResponse;
        this.log = log;
        this.webSocketUpgradeHandler = webSocketUpgradeHandler;
    }

    /// <summary>The bound port; differs from the requested port when 0 (ephemeral) or fallback scanning is used.</summary>
    public int Port { get; private set; }

    public void Start(int maxFallbackPort = 0)
    {
        int startPort = Port;
        int endPort = (startPort > 0 && maxFallbackPort > startPort) ? Math.Min(maxFallbackPort, 65535) : startPort;
        PortInUseException? firstFailure = null;

        for (int candidate = startPort; candidate <= endPort; candidate++)
        {
            var created = new TcpListener(IPAddress.Loopback, candidate) { ExclusiveAddressUse = true };
            try
            {
                created.Start();
                listener = created;
                Port = ((IPEndPoint)created.LocalEndpoint).Port;
                acceptLoop = Task.Run(() => AcceptLoopAsync(created, stopping.Token));
                return;
            }
            catch (SocketException exception) when (exception.SocketErrorCode is SocketError.AddressAlreadyInUse or SocketError.AccessDenied)
            {
                created.Stop();
                firstFailure ??= new PortInUseException(candidate, exception);
            }
        }

        if (endPort > startPort && firstFailure is not null)
        {
            throw new PortInUseException(startPort, endPort, firstFailure.InnerException!);
        }

        throw firstFailure!;
    }

    public void Dispose()
    {
        stopping.Cancel();
        listener?.Stop();
        try
        {
            acceptLoop?.Wait(TimeSpan.FromSeconds(2));
        }
        catch (AggregateException)
        {
        }

        stopping.Dispose();
        slots.Dispose();
    }

    private async Task AcceptLoopAsync(TcpListener active, CancellationToken cancellation)
    {
        while (!cancellation.IsCancellationRequested)
        {
            TcpClient client;
            try
            {
                client = await active.AcceptTcpClientAsync(cancellation).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (SocketException exception)
            {
                if (cancellation.IsCancellationRequested)
                {
                    break;
                }

                log("accept failed: " + exception.SocketErrorCode);
                continue;
            }

            _ = Task.Run(() => ServeAsync(client, cancellation));
        }
    }

    private async Task ServeAsync(TcpClient client, CancellationToken stoppingToken)
    {
        using (client)
        {
            client.NoDelay = true;
            NetworkStream stream = client.GetStream();
            if (!await slots.WaitAsync(0, stoppingToken).ConfigureAwait(false))
            {
                await SendAsync(stream, errorResponse(503, "busy", "Too many concurrent requests; retry shortly."), stoppingToken).ConfigureAwait(false);
                return;
            }

            bool slotReleased = false;
            try
            {
                HttpResponse response;
                HttpRequest? request = null;
                try
                {
                    using (var reading = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken))
                    {
                        reading.CancelAfter(ReadTimeout);
                        request = await HttpRequestReader.ReadAsync(stream, reading.Token).ConfigureAwait(false);
                    }

                    if (webSocketUpgradeHandler is not null && WebSocketHandshake.IsUpgradeRequest(request))
                    {
                        WebSocketUpgradeDecision? decision;
                        using (var upgrading = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken))
                        {
                            upgrading.CancelAfter(ReadTimeout);
                            decision = await webSocketUpgradeHandler(request, upgrading.Token).ConfigureAwait(false);
                        }

                        if (decision is not null)
                        {
                            if (decision.Rejection is not null)
                            {
                                await SendAsync(stream, decision.Rejection, stoppingToken).ConfigureAwait(false);
                                return;
                            }

                            if (decision.SessionHandler is not null)
                            {
                                bool sessionStarted = false;
                                try
                                {
                                    string? version = request.Header("Sec-WebSocket-Version")?.Trim();
                                    string? key = request.Header("Sec-WebSocket-Key")?.Trim();
                                    if (!string.Equals(version, "13", StringComparison.Ordinal) || !WebSocketHandshake.IsValidKey(key))
                                    {
                                        await SendAsync(
                                            stream,
                                            errorResponse(400, "invalid_websocket_upgrade", "WebSocket upgrade requires Sec-WebSocket-Version: 13 and a valid 16-byte Sec-WebSocket-Key."),
                                            stoppingToken).ConfigureAwait(false);
                                        return;
                                    }

                                    byte[] upgradeBytes = WebSocketHandshake.BuildUpgradeResponse(
                                        WebSocketHandshake.ComputeAcceptKey(key!),
                                        decision.SubProtocol);
                                    await stream.WriteAsync(upgradeBytes, stoppingToken).ConfigureAwait(false);
                                    await stream.FlushAsync(stoppingToken).ConfigureAwait(false);

                                    // Release the HTTP request slot before entering the long-lived WebSocket loop
                                    // so terminal connections never starve normal MCP/API traffic or hit HandlerTimeout.
                                    slots.Release();
                                    slotReleased = true;

                                    using WebSocket socket = WebSocket.CreateFromStream(
                                        stream,
                                        isServer: true,
                                        subProtocol: decision.SubProtocol,
                                        keepAliveInterval: WebSocketKeepAlive);
                                    sessionStarted = true;
                                    await decision.SessionHandler(socket, stoppingToken).ConfigureAwait(false);
                                    return;
                                }
                                finally
                                {
                                    if (!sessionStarted)
                                    {
                                        try
                                        {
                                            decision.OnUpgradeAborted?.Invoke();
                                        }
                                        catch
                                        {
                                        }
                                    }
                                }
                            }
                        }
                    }

                    using var handling = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken);
                    handling.CancelAfter(HandlerTimeout);
                    response = await handler(request, handling.Token).ConfigureAwait(false);
                }
                catch (HttpRequestException refused)
                {
                    response = errorResponse(refused.Status, refused.Code, refused.Message);
                }
                catch (OperationCanceledException) when (!stoppingToken.IsCancellationRequested)
                {
                    TimeSpan limit = request is null ? ReadTimeout : HandlerTimeout;
                    response = errorResponse(408, "timeout", "The request did not complete within " + limit.TotalSeconds + " seconds.");
                }

                await SendAsync(stream, response, stoppingToken).ConfigureAwait(false);
            }
            catch (Exception exception) when (exception is IOException or SocketException or WebSocketException or OperationCanceledException or ObjectDisposedException)
            {
                // The client went away or the server is stopping.
            }
            catch (Exception exception)
            {
                log("request failed: " + exception);
            }
            finally
            {
                if (!slotReleased)
                {
                    try
                    {
                        slots.Release();
                    }
                    catch (ObjectDisposedException)
                    {
                    }
                }
            }
        }
    }

    private static async Task SendAsync(NetworkStream stream, HttpResponse response, CancellationToken cancellation)
    {
        byte[] bytes = response.Serialize();
        await stream.WriteAsync(bytes, cancellation).ConfigureAwait(false);
        await stream.FlushAsync(cancellation).ConfigureAwait(false);
    }
}
