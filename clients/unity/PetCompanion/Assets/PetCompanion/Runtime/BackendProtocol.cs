using System;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using PetCompanion.Contracts;

namespace PetCompanion.Runtime
{
    public static class BackendProtocol
    {
        public const int MaximumResponseCharacters = 64 * 1024;

        internal const int MaximumResponseBytes = 64 * 1024;

        public static string OfflinePlanJson { get; } =
            CreateOfflinePlanJson();

        public static string BuildDirectRequestJson(string userInput)
        {
            var request = new JObject
            {
                ["user_input"] = userInput == null
                    ? JValue.CreateNull()
                    : new JValue(userInput),
                ["available_props"] = new JArray("favorite_bed"),
                ["memories"] = new JArray(),
            };
            return request.ToString(Formatting.None);
        }

        public static bool IsValidUserInput(string userInput)
        {
            if (userInput == null)
            {
                return false;
            }

            var codePointCount = 0;
            for (var index = 0; index < userInput.Length; index++)
            {
                if (
                    char.IsHighSurrogate(userInput[index])
                    && index + 1 < userInput.Length
                    && char.IsLowSurrogate(userInput[index + 1])
                )
                {
                    index++;
                }
                codePointCount++;
                if (codePointCount > 500)
                {
                    return false;
                }
            }

            return codePointCount > 0;
        }

        public static bool TryCreateDirectEndpoint(
            string baseUrl,
            out string endpoint
        )
        {
            endpoint = string.Empty;
            if (
                string.IsNullOrWhiteSpace(baseUrl)
                || !Uri.TryCreate(
                    baseUrl,
                    UriKind.Absolute,
                    out var baseUri
                )
                || !string.IsNullOrEmpty(baseUri.UserInfo)
                || !string.IsNullOrEmpty(baseUri.Query)
                || !string.IsNullOrEmpty(baseUri.Fragment)
            )
            {
                return false;
            }

            var isHttps = string.Equals(
                baseUri.Scheme,
                Uri.UriSchemeHttps,
                StringComparison.OrdinalIgnoreCase
            );
            var isLoopbackHttp =
                string.Equals(
                    baseUri.Scheme,
                    Uri.UriSchemeHttp,
                    StringComparison.OrdinalIgnoreCase
                )
                && baseUri.IsLoopback;
            if (!isHttps && !isLoopbackHttp)
            {
                return false;
            }

            var normalizedBase = baseUri
                .GetLeftPart(UriPartial.Path)
                .TrimEnd('/');
            if (
                !Uri.TryCreate(
                    normalizedBase + "/v1/direct",
                    UriKind.Absolute,
                    out var directUri
                )
            )
            {
                return false;
            }

            endpoint = directUri.AbsoluteUri;
            return true;
        }

        public static string SelectPlanOrOffline(string responseJson)
        {
            if (responseJson == null)
            {
                return OfflinePlanJson;
            }

            if (
                responseJson.Length == 0
                || responseJson.Length > MaximumResponseCharacters
            )
            {
                return OfflinePlanJson;
            }

            if (
                string.IsNullOrWhiteSpace(responseJson)
                || !ActionPlanValidator.IsStrictJsonTransport(
                    responseJson,
                    out _
                )
            )
            {
                return OfflinePlanJson;
            }

            try
            {
                var token = JToken.Parse(
                    responseJson,
                    new JsonLoadSettings
                    {
                        CommentHandling = CommentHandling.Load,
                        DuplicatePropertyNameHandling =
                            DuplicatePropertyNameHandling.Error,
                        LineInfoHandling = LineInfoHandling.Ignore,
                    }
                );
                var envelope = token as JObject;
                if (!IsValidEnvelope(envelope))
                {
                    return OfflinePlanJson;
                }

                var planJson = envelope["plan"].ToString(
                    Formatting.None
                );
                return ActionPlanValidator.TryParse(
                    planJson,
                    out _,
                    out _
                )
                    ? planJson
                    : OfflinePlanJson;
            }
            catch (Exception exception)
                when (
                    exception is JsonException
                    || exception is ArgumentException
                    || exception is InvalidOperationException
                    || exception is OverflowException
                )
            {
                return OfflinePlanJson;
            }
        }

        private static bool IsValidEnvelope(JObject envelope)
        {
            if (envelope == null || envelope.Count != 3)
            {
                return false;
            }

            var plan = envelope["plan"];
            var degraded = envelope["degraded"];
            var context = envelope["context"];
            return plan != null
                && plan.Type == JTokenType.Object
                && degraded != null
                && degraded.Type == JTokenType.Boolean
                && context != null
                && context.Type == JTokenType.Object;
        }

        private static string CreateOfflinePlanJson()
        {
            var planJson = new JObject
            {
                ["schema_version"] = "1.0",
                ["plan_id"] = "offline-unavailable",
                ["source"] = "simulation",
                ["steps"] = new JArray
                {
                    new JObject
                    {
                        ["action"] = "idle_observe",
                        ["duration_ms"] = 1200,
                    },
                },
                ["interrupt_policy"] = "at_safe_transition",
                ["fallback_action"] = "idle_observe",
            }.ToString(Formatting.None);

            if (
                !ActionPlanValidator.TryParse(
                    planJson,
                    out _,
                    out var error
                )
            )
            {
                throw new InvalidOperationException(
                    "offline plan must satisfy ActionPlanValidator: "
                    + error
                );
            }

            return planJson;
        }
    }
}
