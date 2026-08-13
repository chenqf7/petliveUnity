using System;
using System.Collections;
using System.Text;
using UnityEngine;
using UnityEngine.Networking;

namespace PetCompanion.Runtime
{
    [RequireComponent(typeof(ActionRuntime))]
    public sealed class BackendClient : MonoBehaviour
    {
        private const string DefaultBaseUrl =
            "http://127.0.0.1:8080";

        private readonly RequestGenerationGate _generationGate =
            new RequestGenerationGate();
        private string _baseUrl = DefaultBaseUrl;
        private ActionRuntime _runtime;
        private UnityWebRequest _activeRequest;

        private void Awake()
        {
            if (_runtime == null)
            {
                _runtime = GetComponent<ActionRuntime>();
            }
        }

        public void Configure(
            string baseUrl,
            ActionRuntime runtime
        )
        {
            _generationGate.Invalidate();
            AbortActiveRequest();
            _baseUrl = baseUrl;
            _runtime = runtime;
        }

        public void Direct(string userInput)
        {
            StartCoroutine(DirectForTest(userInput));
        }

        public IEnumerator DirectForTest(string userInput)
        {
            var generation = _generationGate.Begin();
            AbortActiveRequest();
            var runtime = EnsureRuntime();

            if (
                runtime == null
                || !BackendProtocol.IsValidUserInput(userInput)
            )
            {
                PlayOfflineIfCurrent(generation, runtime);
                yield break;
            }
            if (
                !BackendProtocol.TryCreateDirectEndpoint(
                    _baseUrl,
                    out var endpoint
                )
            )
            {
                PlayOfflineIfCurrent(generation, runtime);
                yield break;
            }

            var request = CreateRequest(
                endpoint,
                userInput,
                out var responseHandler
            );

            _activeRequest = request;
            try
            {
                var operation = request.SendWebRequest();

                if (operation == null)
                {
                    throw new InvalidOperationException(
                        "UnityWebRequest returned no async operation"
                    );
                }

                yield return operation;

                if (!_generationGate.IsCurrent(generation))
                {
                    yield break;
                }

                var planJson =
                    request.result
                        == UnityWebRequest.Result.Success
                    && responseHandler.TryGetUtf8(
                        out var responseText
                    )
                    ? BackendProtocol.SelectPlanOrOffline(
                        responseText
                    )
                    : BackendProtocol.OfflinePlanJson;
                PlayIfCurrent(generation, runtime, planJson);
            }
            finally
            {
                if (ReferenceEquals(_activeRequest, request))
                {
                    _activeRequest = null;
                }

                request.Dispose();
            }
        }

        private static UnityWebRequest CreateRequest(
            string endpoint,
            string userInput,
            out BoundedDownloadHandler responseHandler
        )
        {
            var body =
                BackendProtocol.BuildDirectRequestJson(userInput);
            responseHandler = new BoundedDownloadHandler();
            var request = new UnityWebRequest(
                endpoint,
                UnityWebRequest.kHttpVerbPOST
            )
            {
                uploadHandler = new UploadHandlerRaw(
                    Encoding.UTF8.GetBytes(body)
                ),
                downloadHandler = responseHandler,
                redirectLimit = 0,
                timeout = 3,
            };
            var isConfigured = false;
            try
            {
                request.SetRequestHeader(
                    "Content-Type",
                    "application/json"
                );
                isConfigured = true;
                return request;
            }
            finally
            {
                if (!isConfigured)
                {
                    request.Dispose();
                }
            }
        }

        private ActionRuntime EnsureRuntime()
        {
            if (_runtime == null)
            {
                _runtime = GetComponent<ActionRuntime>();
            }

            return _runtime;
        }

        private void PlayOfflineIfCurrent(
            ulong generation,
            ActionRuntime runtime
        )
        {
            PlayIfCurrent(
                generation,
                runtime,
                BackendProtocol.OfflinePlanJson
            );
        }

        private void PlayIfCurrent(
            ulong generation,
            ActionRuntime runtime,
            string planJson
        )
        {
            if (
                !_generationGate.IsCurrent(generation)
                || runtime == null
            )
            {
                return;
            }

            runtime.PlayJson(planJson);
        }

        private void AbortActiveRequest()
        {
            var request = _activeRequest;
            _activeRequest = null;
            if (request == null)
            {
                return;
            }

            request.Abort();
        }

        private void OnDisable()
        {
            _generationGate.Invalidate();
            AbortActiveRequest();
        }

        private void OnDestroy()
        {
            _generationGate.Invalidate();
            AbortActiveRequest();
        }
    }
}
