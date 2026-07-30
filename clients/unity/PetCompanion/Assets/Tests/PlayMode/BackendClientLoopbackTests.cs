using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using System.Threading;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using PetCompanion.Runtime;
using UnityEngine;
using UnityEngine.TestTools;

namespace PetCompanion.Tests
{
    public sealed class BackendClientLoopbackTests
    {
        private const int MaximumResponseBytes = 64 * 1024;
        private const float RequestDeadlineSeconds = 5f;
        private const float TimeoutRequestDeadlineSeconds = 7f;
        private const float SupersededRequestDeadlineSeconds = 2f;

        private const string ActivePlanJson =
            "{\"schema_version\":\"1.0\","
            + "\"plan_id\":\"active-before-request\","
            + "\"source\":\"interactive\","
            + "\"steps\":["
            + "{\"action\":\"look_at\",\"duration_ms\":10000}"
            + "],"
            + "\"interrupt_policy\":\"at_safe_transition\","
            + "\"fallback_action\":\"idle_observe\"}";

        [UnityTest]
        public IEnumerator ValidChunkedUtf8ResponsePlaysPlan()
        {
            LoopbackHttpTestServer server = null;
            GameObject gameObject = null;

            try
            {
                server = new LoopbackHttpTestServer();
                var envelope = CreateEnvelope(
                    "chunked-猫-🐾",
                    "settle",
                    "{\"label\":\"猫🐾\"}"
                );
                server.Enqueue(
                    LoopbackHttpResponse.Chunked(
                        SplitInsideUtf8CodePoint(envelope)
                    )
                );
                var client = CreateClient(
                    "valid-chunked-client",
                    server,
                    out gameObject,
                    out var runtime
                );

                yield return RunRequestWithDeadline(
                    client,
                    "猫🐾",
                    RequestDeadlineSeconds
                );

                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("settle")
                );
                Assert.That(server.RequestCount, Is.EqualTo(1));
                var request = server.Requests[0];
                Assert.That(request.Method, Is.EqualTo("POST"));
                Assert.That(request.Path, Is.EqualTo("/v1/direct"));
                var requestJson = JObject.Parse(request.Body);
                Assert.That(requestJson.Count, Is.EqualTo(3));
                Assert.That(
                    (string)requestJson["user_input"],
                    Is.EqualTo("猫🐾")
                );
                Assert.That(
                    requestJson["available_props"],
                    Is.TypeOf<JArray>()
                );
                Assert.That(
                    requestJson["memories"],
                    Is.TypeOf<JArray>()
                );
                server.ThrowIfFaulted();
            }
            finally
            {
                DestroyImmediately(gameObject);
                server?.Dispose();
            }
        }

        [UnityTest]
        public IEnumerator InvalidAndMalformedResponsesUseOfflineFallback()
        {
            LoopbackHttpTestServer server = null;
            GameObject gameObject = null;

            try
            {
                server = new LoopbackHttpTestServer();
                server.Enqueue(
                    LoopbackHttpResponse.ContentLength(
                        CreateEnvelope(
                            "invalid-action",
                            "run_code",
                            "{}"
                        )
                    )
                );
                server.Enqueue(
                    LoopbackHttpResponse.ContentLength("{")
                );
                var client = CreateClient(
                    "invalid-response-client",
                    server,
                    out gameObject,
                    out var runtime
                );
                var observedActions = new List<string>();
                runtime.ActionChanged += observedActions.Add;

                for (var index = 0; index < 2; index++)
                {
                    runtime.PlayJson(ActivePlanJson);
                    Assert.That(
                        runtime.CurrentAction,
                        Is.EqualTo("look_at")
                    );

                    yield return RunRequestWithDeadline(
                        client,
                        "invalid response " + index,
                        RequestDeadlineSeconds
                    );

                    Assert.That(
                        runtime.CurrentAction,
                        Is.EqualTo("idle_observe")
                    );
                    Assert.That(
                        runtime.LastJsonInputWasRejected,
                        Is.False,
                        "BackendClient must pass a validated offline "
                            + "plan to the playback boundary."
                    );
                }

                Assert.That(
                    observedActions,
                    Does.Not.Contain("run_code")
                );
                Assert.That(server.RequestCount, Is.EqualTo(2));
                server.ThrowIfFaulted();
            }
            finally
            {
                DestroyImmediately(gameObject);
                server?.Dispose();
            }
        }

        [UnityTest]
        public IEnumerator OversizedDeclaredAndChunkedResponsesUseOfflineFallback()
        {
            LoopbackHttpTestServer server = null;
            GameObject gameObject = null;

            try
            {
                server = new LoopbackHttpTestServer();
                var oversizedEnvelope = CreateEnvelope(
                    "oversized-valid-utf8",
                    "settle",
                    "{\"padding\":\""
                        + new string('猫', 22000)
                        + "\"}"
                );
                var oversizedBytes =
                    Encoding.UTF8.GetBytes(oversizedEnvelope);
                Assert.That(
                    oversizedEnvelope.Length,
                    Is.LessThan(MaximumResponseBytes)
                );
                Assert.That(
                    oversizedBytes.Length,
                    Is.GreaterThan(MaximumResponseBytes)
                );
                server.Enqueue(
                    LoopbackHttpResponse
                        .DeclaredLengthAllowingClientDisconnect(
                        oversizedEnvelope
                    )
                );
                server.Enqueue(
                    LoopbackHttpResponse
                        .ChunkedAllowingClientDisconnect(
                        oversizedBytes
                    )
                );
                var client = CreateClient(
                    "oversized-response-client",
                    server,
                    out gameObject,
                    out var runtime
                );

                for (var index = 0; index < 2; index++)
                {
                    runtime.PlayJson(ActivePlanJson);
                    Assert.That(
                        runtime.CurrentAction,
                        Is.EqualTo("look_at")
                    );

                    yield return RunRequestWithDeadline(
                        client,
                        "oversized response " + index,
                        RequestDeadlineSeconds
                    );

                    Assert.That(
                        runtime.CurrentAction,
                        Is.EqualTo("idle_observe")
                    );
                }

                Assert.That(server.RequestCount, Is.EqualTo(2));
                server.ThrowIfFaulted();
            }
            finally
            {
                DestroyImmediately(gameObject);
                server?.Dispose();
            }
        }

        [UnityTest]
        public IEnumerator DisconnectAndTimeoutUseOfflineFallback()
        {
            LoopbackHttpTestServer server = null;
            GameObject gameObject = null;

            try
            {
                server = new LoopbackHttpTestServer();
                server.Enqueue(LoopbackHttpResponse.Disconnect());
                server.Enqueue(LoopbackHttpResponse.Stall());
                var client = CreateClient(
                    "offline-response-client",
                    server,
                    out gameObject,
                    out var runtime
                );

                runtime.PlayJson(ActivePlanJson);
                yield return RunRequestWithDeadline(
                    client,
                    "disconnect",
                    RequestDeadlineSeconds
                );
                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("idle_observe")
                );

                runtime.PlayJson(ActivePlanJson);
                var timeoutStartedAt = Time.realtimeSinceStartup;
                yield return RunRequestWithDeadline(
                    client,
                    "timeout",
                    TimeoutRequestDeadlineSeconds
                );
                Assert.That(
                    Time.realtimeSinceStartup - timeoutStartedAt,
                    Is.GreaterThan(2f)
                );
                Assert.That(
                    Time.realtimeSinceStartup - timeoutStartedAt,
                    Is.LessThan(TimeoutRequestDeadlineSeconds)
                );
                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("idle_observe")
                );
                Assert.That(server.RequestCount, Is.EqualTo(2));
                server.ThrowIfFaulted();
            }
            finally
            {
                DestroyImmediately(gameObject);
                server?.Dispose();
            }
        }

        [UnityTest]
        public IEnumerator RedirectDoesNotReachTrapEndpoint()
        {
            LoopbackHttpTestServer server = null;
            GameObject gameObject = null;

            try
            {
                server = new LoopbackHttpTestServer();
                server.Enqueue(
                    LoopbackHttpResponse.Redirect(
                        server.BaseUrl + "/trap"
                    )
                );
                server.Enqueue(
                    LoopbackHttpResponse.ContentLength(
                        CreateEnvelope(
                            "redirect-trap",
                            "settle",
                            "{}"
                        )
                    )
                );
                var client = CreateClient(
                    "redirect-client",
                    server,
                    out gameObject,
                    out var runtime
                );
                runtime.PlayJson(ActivePlanJson);

                yield return RunRequestWithDeadline(
                    client,
                    "redirect",
                    RequestDeadlineSeconds
                );

                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("idle_observe")
                );
                Assert.That(server.RequestCount, Is.EqualTo(1));
                Assert.That(
                    server.Requests[0].Path,
                    Is.EqualTo("/v1/direct")
                );
                var trapRequest = server.Requests.FirstOrDefault(
                    request => request.Path == "/trap"
                );
                Assert.That(trapRequest, Is.Null);
                server.ThrowIfFaulted();
            }
            finally
            {
                DestroyImmediately(gameObject);
                server?.Dispose();
            }
        }

        [UnityTest]
        public IEnumerator OverlappingRequestsUseLatestResponseAndFinishesFirstCoroutine()
        {
            LoopbackHttpTestServer server = null;
            ManualResetEventSlim firstResponseGate = null;
            GameObject gameObject = null;

            try
            {
                server = new LoopbackHttpTestServer();
                firstResponseGate = new ManualResetEventSlim(false);
                server.Enqueue(
                    LoopbackHttpResponse
                        .GateAllowingClientDisconnect(
                        firstResponseGate,
                        LoopbackHttpResponse.ContentLength(
                            CreateEnvelope(
                                "stale-first",
                                "play_ball",
                                "{}"
                            )
                        )
                    )
                );
                server.Enqueue(
                    LoopbackHttpResponse.ContentLength(
                        CreateEnvelope(
                            "latest-second",
                            "settle",
                            "{}"
                        )
                    )
                );
                var client = CreateClient(
                    "overlap-client",
                    server,
                    out gameObject,
                    out var runtime
                );
                var observedActions = new List<string>();
                runtime.ActionChanged += observedActions.Add;
                var firstFinished = false;
                var firstFinishedAt = 0f;
                client.StartCoroutine(
                    RunAndMark(
                        client.DirectForTest("first"),
                        () =>
                        {
                            firstFinishedAt =
                                Time.realtimeSinceStartup;
                            firstFinished = true;
                        }
                    )
                );

                yield return WaitUntilWithDeadline(
                    () => server.RequestCount >= 1,
                    RequestDeadlineSeconds,
                    "The first request did not reach the server."
                );
                var supersededAt = Time.realtimeSinceStartup;

                yield return RunRequestWithDeadline(
                    client,
                    "second",
                    RequestDeadlineSeconds
                );
                yield return WaitUntilWithDeadline(
                    () => firstFinished,
                    SupersededRequestDeadlineSeconds,
                    "The superseded request did not finish promptly."
                );

                Assert.That(firstFinished, Is.True);
                Assert.That(
                    firstFinishedAt - supersededAt,
                    Is.LessThan(SupersededRequestDeadlineSeconds)
                );
                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("settle")
                );
                Assert.That(
                    observedActions,
                    Does.Not.Contain("play_ball")
                );
                Assert.That(server.RequestCount, Is.EqualTo(2));

                firstResponseGate.Set();
                yield return null;
                yield return null;

                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("settle")
                );
                Assert.That(
                    observedActions,
                    Does.Not.Contain("play_ball")
                );
                server.ThrowIfFaulted();
            }
            finally
            {
                firstResponseGate?.Set();
                DestroyImmediately(gameObject);
                server?.Dispose();
                firstResponseGate?.Dispose();
            }
        }

        private static BackendClient CreateClient(
            string name,
            LoopbackHttpTestServer server,
            out GameObject gameObject,
            out ActionRuntime runtime
        )
        {
            gameObject = new GameObject(name);
            runtime = gameObject.AddComponent<ActionRuntime>();
            var client = gameObject.AddComponent<BackendClient>();
            client.Configure(server.BaseUrl, runtime);
            return client;
        }

        private static string CreateEnvelope(
            string planId,
            string action,
            string contextJson
        )
        {
            return "{\"plan\":{"
                + "\"schema_version\":\"1.0\","
                + "\"plan_id\":\""
                + planId
                + "\","
                + "\"source\":\"interactive\","
                + "\"steps\":[{"
                + "\"action\":\""
                + action
                + "\","
                + "\"duration_ms\":10000"
                + "}],"
                + "\"interrupt_policy\":\"at_safe_transition\","
                + "\"fallback_action\":\"idle_observe\""
                + "},"
                + "\"degraded\":false,"
                + "\"context\":"
                + contextJson
                + "}";
        }

        private static byte[][] SplitInsideUtf8CodePoint(string value)
        {
            var bytes = Encoding.UTF8.GetBytes(value);
            var splitIndex = -1;
            for (var index = 0; index < bytes.Length; index++)
            {
                if ((bytes[index] & 0x80) != 0)
                {
                    splitIndex = index + 1;
                    break;
                }
            }

            Assert.That(
                splitIndex,
                Is.GreaterThan(0),
                "The response must contain a multi-byte UTF-8 code point."
            );
            return new[]
            {
                Slice(bytes, 0, splitIndex),
                Slice(bytes, splitIndex, bytes.Length - splitIndex),
            };
        }

        private static byte[] Slice(
            byte[] source,
            int offset,
            int count
        )
        {
            var slice = new byte[count];
            Buffer.BlockCopy(source, offset, slice, 0, count);
            return slice;
        }

        private static IEnumerator RunRequestWithDeadline(
            BackendClient client,
            string userInput,
            float timeoutSeconds
        )
        {
            var finished = false;
            client.StartCoroutine(
                RunAndMark(
                    client.DirectForTest(userInput),
                    () => finished = true
                )
            );
            yield return WaitUntilWithDeadline(
                () => finished,
                timeoutSeconds,
                "The UnityWebRequest coroutine exceeded its deadline."
            );
        }

        private static IEnumerator RunAndMark(
            IEnumerator routine,
            Action onFinished
        )
        {
            try
            {
                while (routine.MoveNext())
                {
                    yield return routine.Current;
                }
            }
            finally
            {
                (routine as IDisposable)?.Dispose();
                onFinished();
            }
        }

        private static IEnumerator WaitUntilWithDeadline(
            Func<bool> predicate,
            float timeoutSeconds,
            string failureMessage
        )
        {
            var deadline =
                Time.realtimeSinceStartup + timeoutSeconds;
            while (!predicate())
            {
                if (Time.realtimeSinceStartup >= deadline)
                {
                    Assert.Fail(failureMessage);
                }

                yield return null;
            }
        }

        private static void DestroyImmediately(GameObject gameObject)
        {
            if (gameObject != null)
            {
                UnityEngine.Object.DestroyImmediate(gameObject);
            }
        }
    }
}
