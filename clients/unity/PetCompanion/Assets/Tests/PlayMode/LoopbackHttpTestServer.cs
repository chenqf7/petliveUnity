using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;

namespace PetCompanion.Tests
{
    internal sealed class LoopbackHttpRequest
    {
        public LoopbackHttpRequest(
            string method,
            string path,
            IReadOnlyDictionary<string, string> headers,
            string body
        )
        {
            Method = method;
            Path = path;
            Headers = headers;
            Body = body;
        }

        public string Method { get; }

        public string Path { get; }

        public IReadOnlyDictionary<string, string> Headers { get; }

        public string Body { get; }
    }

    internal enum LoopbackHttpResponseKind
    {
        ContentLength,
        Chunked,
        DeclaredLength,
        Redirect,
        Disconnect,
        Gate,
        Stall,
    }

    internal sealed class LoopbackHttpResponse
    {
        private LoopbackHttpResponse(
            LoopbackHttpResponseKind kind,
            bool allowsClientDisconnect,
            byte[] body = null,
            IReadOnlyList<byte[]> chunks = null,
            long declaredLength = 0,
            string location = null,
            ManualResetEventSlim gate = null,
            LoopbackHttpResponse gatedResponse = null
        )
        {
            Kind = kind;
            AllowsClientDisconnect = allowsClientDisconnect;
            Body = body;
            Chunks = chunks;
            DeclaredContentLength = declaredLength;
            Location = location;
            GateSignal = gate;
            GatedResponse = gatedResponse;
        }

        internal LoopbackHttpResponseKind Kind { get; }

        internal bool AllowsClientDisconnect { get; }

        internal byte[] Body { get; }

        internal IReadOnlyList<byte[]> Chunks { get; }

        internal long DeclaredContentLength { get; }

        internal string Location { get; }

        internal ManualResetEventSlim GateSignal { get; }

        internal LoopbackHttpResponse GatedResponse { get; }

        public static LoopbackHttpResponse ContentLength(string body)
        {
            if (body == null)
            {
                throw new ArgumentNullException(nameof(body));
            }

            return new LoopbackHttpResponse(
                LoopbackHttpResponseKind.ContentLength,
                allowsClientDisconnect: false,
                body: Encoding.UTF8.GetBytes(body)
            );
        }

        public static LoopbackHttpResponse Chunked(
            params byte[][] chunks
        )
        {
            return CreateChunked(
                chunks,
                allowsClientDisconnect: false
            );
        }

        public static LoopbackHttpResponse
            ChunkedAllowingClientDisconnect(
                params byte[][] chunks
            )
        {
            return CreateChunked(
                chunks,
                allowsClientDisconnect: true
            );
        }

        private static LoopbackHttpResponse CreateChunked(
            byte[][] chunks,
            bool allowsClientDisconnect
        )
        {
            if (chunks == null || chunks.Length == 0)
            {
                throw new ArgumentException(
                    "At least one chunk is required.",
                    nameof(chunks)
                );
            }

            var copies = new List<byte[]>(chunks.Length);
            foreach (var chunk in chunks)
            {
                if (chunk == null)
                {
                    throw new ArgumentException(
                        "Chunks must not contain null.",
                        nameof(chunks)
                    );
                }

                var copy = new byte[chunk.Length];
                Buffer.BlockCopy(chunk, 0, copy, 0, chunk.Length);
                copies.Add(copy);
            }

            return new LoopbackHttpResponse(
                LoopbackHttpResponseKind.Chunked,
                allowsClientDisconnect,
                chunks: copies.AsReadOnly()
            );
        }

        public static LoopbackHttpResponse
            DeclaredLengthAllowingClientDisconnect(string body)
        {
            if (body == null)
            {
                throw new ArgumentNullException(nameof(body));
            }

            var bodyBytes = Encoding.UTF8.GetBytes(body);

            return new LoopbackHttpResponse(
                LoopbackHttpResponseKind.DeclaredLength,
                allowsClientDisconnect: true,
                body: bodyBytes,
                declaredLength: bodyBytes.LongLength
            );
        }

        public static LoopbackHttpResponse Redirect(string location)
        {
            if (string.IsNullOrWhiteSpace(location))
            {
                throw new ArgumentException(
                    "A redirect location is required.",
                    nameof(location)
                );
            }

            return new LoopbackHttpResponse(
                LoopbackHttpResponseKind.Redirect,
                allowsClientDisconnect: false,
                location: location
            );
        }

        public static LoopbackHttpResponse Disconnect()
        {
            return new LoopbackHttpResponse(
                LoopbackHttpResponseKind.Disconnect,
                allowsClientDisconnect: false
            );
        }

        public static LoopbackHttpResponse
            GateAllowingClientDisconnect(
                ManualResetEventSlim gate,
                LoopbackHttpResponse response
            )
        {
            if (gate == null)
            {
                throw new ArgumentNullException(nameof(gate));
            }
            if (response == null)
            {
                throw new ArgumentNullException(nameof(response));
            }

            return new LoopbackHttpResponse(
                LoopbackHttpResponseKind.Gate,
                allowsClientDisconnect: true,
                gate: gate,
                gatedResponse: response
            );
        }

        public static LoopbackHttpResponse Stall()
        {
            return new LoopbackHttpResponse(
                LoopbackHttpResponseKind.Stall,
                allowsClientDisconnect: false
            );
        }
    }

    internal sealed class LoopbackHttpTestServer : IDisposable
    {
        private const int HeaderLimitBytes = 32 * 1024;
        private const int RequestBodyLimitBytes = 128 * 1024;
        private const int NetworkTimeoutMilliseconds = 5000;
        private const int ScriptWaitMilliseconds = 10000;
        private const int JoinTimeoutMilliseconds = 2000;

        private static readonly UTF8Encoding StrictUtf8 =
            new UTF8Encoding(
                encoderShouldEmitUTF8Identifier: false,
                throwOnInvalidBytes: true
            );

        private readonly object _sync = new object();
        private readonly TcpListener _listener;
        private readonly Thread _acceptThread;
        private readonly ManualResetEventSlim _shutdown =
            new ManualResetEventSlim(false);
        private readonly Queue<LoopbackHttpResponse> _responses =
            new Queue<LoopbackHttpResponse>();
        private readonly List<LoopbackHttpRequest> _requests =
            new List<LoopbackHttpRequest>();
        private readonly List<TcpClient> _activeClients =
            new List<TcpClient>();
        private readonly List<Thread> _clientThreads =
            new List<Thread>();
        private readonly List<Exception> _faults =
            new List<Exception>();

        private bool _disposed;

        public LoopbackHttpTestServer()
        {
            _listener = new TcpListener(IPAddress.Loopback, 0);
            _listener.Start();
            var endpoint = (IPEndPoint)_listener.LocalEndpoint;
            BaseUrl = "http://127.0.0.1:"
                + endpoint.Port.ToString(CultureInfo.InvariantCulture);

            _acceptThread = new Thread(AcceptLoop)
            {
                IsBackground = true,
                Name = "PetCompanion loopback HTTP accept",
            };
            _acceptThread.Start();
        }

        public string BaseUrl { get; }

        public int RequestCount
        {
            get
            {
                lock (_sync)
                {
                    return _requests.Count;
                }
            }
        }

        public IReadOnlyList<LoopbackHttpRequest> Requests
        {
            get
            {
                lock (_sync)
                {
                    return new List<LoopbackHttpRequest>(
                        _requests
                    ).AsReadOnly();
                }
            }
        }

        public void Enqueue(LoopbackHttpResponse response)
        {
            if (response == null)
            {
                throw new ArgumentNullException(nameof(response));
            }

            lock (_sync)
            {
                ThrowIfDisposed();
                _responses.Enqueue(response);
            }
        }

        public void ThrowIfFaulted()
        {
            Exception[] faults;
            lock (_sync)
            {
                faults = _faults.ToArray();
            }

            if (faults.Length > 0)
            {
                throw new AggregateException(
                    "The loopback HTTP server failed.",
                    faults
                );
            }
        }

        public void Dispose()
        {
            List<TcpClient> clients;
            List<Thread> clientThreads;

            lock (_sync)
            {
                if (_disposed)
                {
                    return;
                }

                _disposed = true;
                _shutdown.Set();
                clients = new List<TcpClient>(_activeClients);
                clientThreads = new List<Thread>(_clientThreads);
            }

            _listener.Stop();
            foreach (var client in clients)
            {
                client.Close();
            }

            JoinOrRecordFault(_acceptThread, "accept");
            foreach (var clientThread in clientThreads)
            {
                JoinOrRecordFault(clientThread, "client");
            }

            _shutdown.Dispose();
            ThrowIfFaulted();
        }

        private void AcceptLoop()
        {
            try
            {
                while (!_shutdown.IsSet)
                {
                    var client = _listener.AcceptTcpClient();
                    lock (_sync)
                    {
                        if (_disposed)
                        {
                            client.Close();
                            return;
                        }

                        _activeClients.Add(client);
                        var clientThread =
                            new Thread(() => HandleClient(client))
                            {
                                IsBackground = true,
                                Name =
                                    "PetCompanion loopback HTTP client",
                            };
                        _clientThreads.Add(clientThread);
                        clientThread.Start();
                    }
                }
            }
            catch (ObjectDisposedException)
            {
            }
            catch (SocketException exception)
            {
                if (!_shutdown.IsSet)
                {
                    RecordFault(exception);
                }
            }
            catch (Exception exception)
            {
                RecordFault(exception);
            }
        }

        private void HandleClient(TcpClient client)
        {
            LoopbackHttpResponse response = null;
            try
            {
                client.NoDelay = true;
                using (client)
                using (var stream = client.GetStream())
                {
                    stream.ReadTimeout = NetworkTimeoutMilliseconds;
                    stream.WriteTimeout = NetworkTimeoutMilliseconds;

                    var request = ReadRequest(stream);
                    lock (_sync)
                    {
                        _requests.Add(request);
                        if (_responses.Count == 0)
                        {
                            throw new InvalidOperationException(
                                "No response was scripted for request "
                                + request.Path
                            );
                        }

                        response = _responses.Dequeue();
                    }

                    WriteResponse(stream, response);
                }
            }
            catch (Exception exception)
                when (
                    IsExpectedNetworkTermination(
                        exception,
                        response
                    )
                )
            {
            }
            catch (Exception exception)
            {
                RecordFault(exception);
            }
            finally
            {
                lock (_sync)
                {
                    _activeClients.Remove(client);
                }
            }
        }

        private LoopbackHttpRequest ReadRequest(NetworkStream stream)
        {
            var headerBytes = ReadHeaders(stream);
            var headerText = Encoding.ASCII.GetString(
                headerBytes,
                0,
                headerBytes.Length - 4
            );
            var lines = headerText.Split(
                new[] { "\r\n" },
                StringSplitOptions.None
            );
            var requestLine = lines[0].Split(
                new[] { ' ' },
                3,
                StringSplitOptions.RemoveEmptyEntries
            );
            if (requestLine.Length != 3)
            {
                throw new InvalidDataException(
                    "Malformed HTTP request line."
                );
            }

            var headers = new Dictionary<string, string>(
                StringComparer.OrdinalIgnoreCase
            );
            for (var index = 1; index < lines.Length; index++)
            {
                var separator = lines[index].IndexOf(':');
                if (separator <= 0)
                {
                    throw new InvalidDataException(
                        "Malformed HTTP request header."
                    );
                }

                var name = lines[index]
                    .Substring(0, separator)
                    .Trim();
                var value = lines[index]
                    .Substring(separator + 1)
                    .Trim();
                headers[name] = value;
            }

            if (
                headers.TryGetValue("Expect", out var expectation)
                && expectation.IndexOf(
                    "100-continue",
                    StringComparison.OrdinalIgnoreCase
                ) >= 0
            )
            {
                WriteAscii(
                    stream,
                    "HTTP/1.1 100 Continue\r\n\r\n"
                );
                stream.Flush();
            }

            var bodyLength = 0;
            if (
                headers.TryGetValue(
                    "Content-Length",
                    out var contentLength
                )
                && (
                    !int.TryParse(
                        contentLength,
                        NumberStyles.None,
                        CultureInfo.InvariantCulture,
                        out bodyLength
                    )
                    || bodyLength < 0
                    || bodyLength > RequestBodyLimitBytes
                )
            )
            {
                throw new InvalidDataException(
                    "Invalid HTTP request Content-Length."
                );
            }

            var bodyBytes = ReadExact(stream, bodyLength);
            var path = NormalizePath(requestLine[1]);
            return new LoopbackHttpRequest(
                requestLine[0],
                path,
                new Dictionary<string, string>(
                    headers,
                    StringComparer.OrdinalIgnoreCase
                ),
                StrictUtf8.GetString(bodyBytes)
            );
        }

        private static byte[] ReadHeaders(NetworkStream stream)
        {
            var bytes = new List<byte>();
            while (bytes.Count < HeaderLimitBytes)
            {
                var next = stream.ReadByte();
                if (next < 0)
                {
                    throw new EndOfStreamException(
                        "Connection closed before HTTP headers."
                    );
                }

                bytes.Add((byte)next);
                var count = bytes.Count;
                if (
                    count >= 4
                    && bytes[count - 4] == '\r'
                    && bytes[count - 3] == '\n'
                    && bytes[count - 2] == '\r'
                    && bytes[count - 1] == '\n'
                )
                {
                    return bytes.ToArray();
                }
            }

            throw new InvalidDataException(
                "HTTP request headers exceeded the test limit."
            );
        }

        private static byte[] ReadExact(
            NetworkStream stream,
            int length
        )
        {
            var bytes = new byte[length];
            var offset = 0;
            while (offset < length)
            {
                var read = stream.Read(
                    bytes,
                    offset,
                    length - offset
                );
                if (read == 0)
                {
                    throw new EndOfStreamException(
                        "Connection closed before the request body."
                    );
                }

                offset += read;
            }

            return bytes;
        }

        private void WriteResponse(
            NetworkStream stream,
            LoopbackHttpResponse response
        )
        {
            switch (response.Kind)
            {
                case LoopbackHttpResponseKind.ContentLength:
                    WriteContentLength(stream, response.Body);
                    return;
                case LoopbackHttpResponseKind.Chunked:
                    WriteChunked(stream, response.Chunks);
                    return;
                case LoopbackHttpResponseKind.DeclaredLength:
                    WriteDeclaredLength(
                        stream,
                        response.DeclaredContentLength,
                        response.Body
                    );
                    return;
                case LoopbackHttpResponseKind.Redirect:
                    WriteRedirect(stream, response.Location);
                    return;
                case LoopbackHttpResponseKind.Disconnect:
                    return;
                case LoopbackHttpResponseKind.Gate:
                    WaitForGate(response);
                    if (!_shutdown.IsSet)
                    {
                        WriteResponse(
                            stream,
                            response.GatedResponse
                        );
                    }
                    return;
                case LoopbackHttpResponseKind.Stall:
                    WaitHandle.WaitAny(
                        new[] { _shutdown.WaitHandle },
                        ScriptWaitMilliseconds
                    );
                    return;
                default:
                    throw new InvalidOperationException(
                        "Unsupported loopback response kind."
                    );
            }
        }

        private void WaitForGate(LoopbackHttpResponse response)
        {
            var signaled = WaitHandle.WaitAny(
                new[]
                {
                    response.GateSignal.WaitHandle,
                    _shutdown.WaitHandle,
                },
                ScriptWaitMilliseconds
            );
            if (signaled == WaitHandle.WaitTimeout)
            {
                throw new TimeoutException(
                    "A scripted loopback response gate timed out."
                );
            }
        }

        private static void WriteContentLength(
            NetworkStream stream,
            byte[] body
        )
        {
            WriteDeclaredLength(stream, body.Length, body);
        }

        private static void WriteDeclaredLength(
            NetworkStream stream,
            long declaredLength,
            byte[] body
        )
        {
            WriteAscii(
                stream,
                "HTTP/1.1 200 OK\r\n"
                    + "Content-Type: application/json; charset=utf-8\r\n"
                    + "Content-Length: "
                    + declaredLength.ToString(
                        CultureInfo.InvariantCulture
                    )
                    + "\r\n"
                    + "Connection: close\r\n"
                    + "\r\n"
            );
            if (body.Length > 0)
            {
                stream.Write(body, 0, body.Length);
            }
            stream.Flush();
        }

        private static void WriteChunked(
            NetworkStream stream,
            IReadOnlyList<byte[]> chunks
        )
        {
            WriteAscii(
                stream,
                "HTTP/1.1 200 OK\r\n"
                    + "Content-Type: application/json; charset=utf-8\r\n"
                    + "Transfer-Encoding: chunked\r\n"
                    + "Connection: close\r\n"
                    + "\r\n"
            );
            foreach (var chunk in chunks)
            {
                WriteAscii(
                    stream,
                    chunk.Length.ToString(
                        "X",
                        CultureInfo.InvariantCulture
                    )
                        + "\r\n"
                );
                if (chunk.Length > 0)
                {
                    stream.Write(chunk, 0, chunk.Length);
                }
                WriteAscii(stream, "\r\n");
            }
            WriteAscii(stream, "0\r\n\r\n");
            stream.Flush();
        }

        private static void WriteRedirect(
            NetworkStream stream,
            string location
        )
        {
            WriteAscii(
                stream,
                "HTTP/1.1 307 Temporary Redirect\r\n"
                    + "Location: "
                    + location
                    + "\r\n"
                    + "Content-Length: 0\r\n"
                    + "Connection: close\r\n"
                    + "\r\n"
            );
            stream.Flush();
        }

        private static void WriteAscii(
            NetworkStream stream,
            string text
        )
        {
            var bytes = Encoding.ASCII.GetBytes(text);
            stream.Write(bytes, 0, bytes.Length);
        }

        private static string NormalizePath(string requestTarget)
        {
            if (
                Uri.TryCreate(
                    requestTarget,
                    UriKind.Absolute,
                    out var absoluteUri
                )
            )
            {
                return absoluteUri.PathAndQuery;
            }

            return requestTarget;
        }

        private bool IsExpectedNetworkTermination(
            Exception exception,
            LoopbackHttpResponse response
        )
        {
            var isNetworkException = exception is IOException
                || exception is SocketException
                || exception is ObjectDisposedException;
            return isNetworkException
                && (
                    _shutdown.IsSet
                    || (
                        response != null
                        && response.AllowsClientDisconnect
                    )
                );
        }

        private void JoinOrRecordFault(
            Thread thread,
            string role
        )
        {
            if (
                thread == null
                || !thread.IsAlive
                || ReferenceEquals(thread, Thread.CurrentThread)
            )
            {
                return;
            }

            if (!thread.Join(JoinTimeoutMilliseconds))
            {
                RecordFault(
                    new TimeoutException(
                        "The loopback HTTP "
                            + role
                            + " thread did not stop."
                    )
                );
            }
        }

        private void RecordFault(Exception exception)
        {
            lock (_sync)
            {
                _faults.Add(exception);
            }
        }

        private void ThrowIfDisposed()
        {
            if (_disposed)
            {
                throw new ObjectDisposedException(
                    nameof(LoopbackHttpTestServer)
                );
            }
        }
    }
}
