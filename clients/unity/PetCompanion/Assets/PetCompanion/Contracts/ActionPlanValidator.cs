using System;
using System.Collections.Generic;
using System.IO;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace PetCompanion.Contracts
{
    public static class ActionPlanValidator
    {
        private static readonly HashSet<string> AllowedRootProperties =
            new HashSet<string>
            {
                "schema_version",
                "plan_id",
                "source",
                "steps",
                "interrupt_policy",
                "fallback_action",
            };

        private static readonly HashSet<string> AllowedStepProperties =
            new HashSet<string>
            {
                "action",
                "duration_ms",
                "speed",
                "intensity",
                "tail_speed",
                "loops",
                "target",
                "variant",
            };

        private static readonly HashSet<string> AllowedActions =
            new HashSet<string>
            {
                "idle_observe",
                "look_at",
                "walk_to",
                "greet",
                "play_ball",
                "enter_bed",
                "turn_in_bed",
                "settle",
                "withdraw",
            };

        private static readonly HashSet<string> AllowedSources =
            new HashSet<string> { "interactive", "simulation" };

        private static readonly HashSet<string> AllowedVariants =
            new HashSet<string> { "default", "open", "closed" };

        public static bool TryParse(
            string json,
            out ActionPlanDto plan,
            out string error
        )
        {
            plan = null;
            error = string.Empty;

            if (json == null)
            {
                error = "$: JSON input must not be null";
                return false;
            }
            if (!IsStrictJsonTransport(json, out error))
            {
                return false;
            }

            JToken token;
            try
            {
                using (var textReader = new StringReader(json))
                using (
                    var jsonReader = new JsonTextReader(textReader)
                    {
                        DateParseHandling = DateParseHandling.None,
                        FloatParseHandling = FloatParseHandling.Double,
                    }
                )
                {
                    token = JToken.ReadFrom(
                        jsonReader,
                        new JsonLoadSettings
                        {
                            CommentHandling = CommentHandling.Ignore,
                            DuplicatePropertyNameHandling =
                                DuplicatePropertyNameHandling.Error,
                            LineInfoHandling = LineInfoHandling.Ignore,
                        }
                    );
                    if (jsonReader.Read())
                    {
                        error = "$: unexpected content after the root object";
                        return false;
                    }
                }
            }
            catch (JsonException exception)
            {
                error = "$: invalid JSON: " + exception.Message;
                return false;
            }

            var root = token as JObject;
            if (root == null)
            {
                error = "$: expected an object";
                return false;
            }

            if (!ValidateRoot(root, out error))
            {
                return false;
            }

            try
            {
                var parsed = root.ToObject<ActionPlanDto>();
                if (parsed == null)
                {
                    error = "$: could not deserialize validated action plan";
                    return false;
                }

                plan = parsed;
                error = string.Empty;
                return true;
            }
            catch (JsonException exception)
            {
                error = "$: could not deserialize validated action plan: "
                    + exception.Message;
                return false;
            }
        }

        internal static bool IsStrictJsonTransport(
            string json,
            out string error
        )
        {
            if (json == null)
            {
                error = "$: JSON input must not be null";
                return false;
            }

            var reader = new Rfc8259SyntaxReader(json);
            if (!reader.TryReadDocument())
            {
                error =
                    "$: invalid RFC 8259 JSON transport at character "
                    + reader.Position;
                return false;
            }

            error = string.Empty;
            return true;
        }

        private static bool ValidateRoot(JObject root, out string error)
        {
            if (
                !RejectAdditionalProperties(
                    root,
                    AllowedRootProperties,
                    "$",
                    out error
                )
            )
            {
                return false;
            }

            if (
                !RequireString(
                    root,
                    "schema_version",
                    "$.schema_version",
                    out var schemaVersion,
                    out error
                )
            )
            {
                return false;
            }
            if (schemaVersion != "1.0")
            {
                error = "$.schema_version: must equal \"1.0\"";
                return false;
            }

            if (
                !RequireString(
                    root,
                    "plan_id",
                    "$.plan_id",
                    out var planId,
                    out error
                )
            )
            {
                return false;
            }
            var planIdLength = CountUnicodeCodePoints(planId);
            if (planIdLength < 1 || planIdLength > 80)
            {
                error = "$.plan_id: length must be between 1 and 80";
                return false;
            }

            if (
                !RequireString(
                    root,
                    "source",
                    "$.source",
                    out var source,
                    out error
                )
            )
            {
                return false;
            }
            if (!AllowedSources.Contains(source))
            {
                error = "$.source: unsupported source \"" + source + "\"";
                return false;
            }

            if (!ValidateSteps(root, out error))
            {
                return false;
            }

            if (
                !RequireString(
                    root,
                    "interrupt_policy",
                    "$.interrupt_policy",
                    out var interruptPolicy,
                    out error
                )
            )
            {
                return false;
            }
            if (interruptPolicy != "at_safe_transition")
            {
                error =
                    "$.interrupt_policy: must equal \"at_safe_transition\"";
                return false;
            }

            if (
                !RequireString(
                    root,
                    "fallback_action",
                    "$.fallback_action",
                    out var fallbackAction,
                    out error
                )
            )
            {
                return false;
            }
            if (fallbackAction != "idle_observe")
            {
                error = "$.fallback_action: must equal \"idle_observe\"";
                return false;
            }

            error = string.Empty;
            return true;
        }

        private static bool ValidateSteps(JObject root, out string error)
        {
            var token = root["steps"];
            if (token == null)
            {
                error = "$.steps: property is required";
                return false;
            }
            if (token.Type != JTokenType.Array)
            {
                error = "$.steps: expected an array";
                return false;
            }

            var steps = (JArray)token;
            if (steps.Count < 1 || steps.Count > 8)
            {
                error = "$.steps: item count must be between 1 and 8";
                return false;
            }

            for (var index = 0; index < steps.Count; index++)
            {
                var path = "$.steps[" + index + "]";
                var step = steps[index] as JObject;
                if (step == null)
                {
                    error = path + ": expected an object";
                    return false;
                }
                if (!ValidateStep(step, path, out error))
                {
                    return false;
                }
            }

            error = string.Empty;
            return true;
        }

        private static bool ValidateStep(
            JObject step,
            string path,
            out string error
        )
        {
            if (
                !RejectAdditionalProperties(
                    step,
                    AllowedStepProperties,
                    path,
                    out error
                )
            )
            {
                return false;
            }

            if (
                !RequireString(
                    step,
                    "action",
                    path + ".action",
                    out var action,
                    out error
                )
            )
            {
                return false;
            }
            if (!AllowedActions.Contains(action))
            {
                error = path + ".action: unknown action \"" + action + "\"";
                return false;
            }

            if (
                !ValidateOptionalInteger(
                    step,
                    "duration_ms",
                    path + ".duration_ms",
                    100,
                    10000,
                    out error
                )
                || !ValidateOptionalNumber(
                    step,
                    "speed",
                    path + ".speed",
                    0.1,
                    1.0,
                    out error
                )
                || !ValidateOptionalNumber(
                    step,
                    "intensity",
                    path + ".intensity",
                    0.0,
                    1.0,
                    out error
                )
                || !ValidateOptionalNumber(
                    step,
                    "tail_speed",
                    path + ".tail_speed",
                    0.0,
                    1.0,
                    out error
                )
                || !ValidateOptionalInteger(
                    step,
                    "loops",
                    path + ".loops",
                    1,
                    3,
                    out error
                )
                || !ValidateOptionalStringLength(
                    step,
                    "target",
                    path + ".target",
                    80,
                    out error
                )
                || !ValidateOptionalVariant(step, path + ".variant", out error)
            )
            {
                return false;
            }

            error = string.Empty;
            return true;
        }

        private static bool RejectAdditionalProperties(
            JObject value,
            HashSet<string> allowed,
            string path,
            out string error
        )
        {
            foreach (var property in value.Properties())
            {
                if (!allowed.Contains(property.Name))
                {
                    error =
                        path
                        + "."
                        + property.Name
                        + ": additional property is not allowed";
                    return false;
                }
            }

            error = string.Empty;
            return true;
        }

        private static bool RequireString(
            JObject value,
            string property,
            string path,
            out string result,
            out string error
        )
        {
            result = string.Empty;
            var token = value[property];
            if (token == null)
            {
                error = path + ": property is required";
                return false;
            }
            if (token.Type != JTokenType.String)
            {
                error = path + ": expected a string";
                return false;
            }

            result = token.Value<string>();
            error = string.Empty;
            return true;
        }

        private static bool ValidateOptionalInteger(
            JObject value,
            string property,
            string path,
            long minimum,
            long maximum,
            out string error
        )
        {
            var token = value[property];
            if (token == null)
            {
                error = string.Empty;
                return true;
            }
            if (
                token.Type != JTokenType.Integer
                && token.Type != JTokenType.Float
            )
            {
                error = path + ": expected an integer";
                return false;
            }

            double number;
            try
            {
                number = token.Value<double>();
            }
            catch (Exception exception)
                when (
                    exception is OverflowException
                    || exception is FormatException
                    || exception is InvalidCastException
                )
            {
                error = path + ": integer is outside the supported range";
                return false;
            }

            if (double.IsNaN(number) || double.IsInfinity(number))
            {
                error = path + ": number must be finite";
                return false;
            }
            if (Math.Truncate(number) != number)
            {
                error = path + ": expected an integer";
                return false;
            }
            if (number < minimum || number > maximum)
            {
                error =
                    path
                    + ": must be between "
                    + minimum
                    + " and "
                    + maximum;
                return false;
            }

            error = string.Empty;
            return true;
        }

        private static bool ValidateOptionalNumber(
            JObject value,
            string property,
            string path,
            double minimum,
            double maximum,
            out string error
        )
        {
            var token = value[property];
            if (token == null)
            {
                error = string.Empty;
                return true;
            }
            if (
                token.Type != JTokenType.Integer
                && token.Type != JTokenType.Float
            )
            {
                error = path + ": expected a number";
                return false;
            }

            double number;
            try
            {
                number = token.Value<double>();
            }
            catch (Exception exception)
                when (
                    exception is OverflowException
                    || exception is FormatException
                    || exception is InvalidCastException
                )
            {
                error = path + ": number is outside the supported range";
                return false;
            }

            if (double.IsNaN(number) || double.IsInfinity(number))
            {
                error = path + ": number must be finite";
                return false;
            }
            if (number < minimum || number > maximum)
            {
                error =
                    path
                    + ": must be between "
                    + minimum
                    + " and "
                    + maximum;
                return false;
            }

            error = string.Empty;
            return true;
        }

        private static bool ValidateOptionalStringLength(
            JObject value,
            string property,
            string path,
            int maximumLength,
            out string error
        )
        {
            var token = value[property];
            if (token == null)
            {
                error = string.Empty;
                return true;
            }
            if (token.Type != JTokenType.String)
            {
                error = path + ": expected a string";
                return false;
            }

            var text = token.Value<string>();
            if (CountUnicodeCodePoints(text) > maximumLength)
            {
                error =
                    path + ": length must not exceed " + maximumLength;
                return false;
            }

            error = string.Empty;
            return true;
        }

        private static int CountUnicodeCodePoints(string value)
        {
            var count = 0;
            for (var index = 0; index < value.Length; index++)
            {
                if (
                    char.IsHighSurrogate(value[index])
                    && index + 1 < value.Length
                    && char.IsLowSurrogate(value[index + 1])
                )
                {
                    index++;
                }
                count++;
            }
            return count;
        }

        private static bool ValidateOptionalVariant(
            JObject value,
            string path,
            out string error
        )
        {
            var token = value["variant"];
            if (token == null)
            {
                error = string.Empty;
                return true;
            }
            if (token.Type != JTokenType.String)
            {
                error = path + ": expected a string";
                return false;
            }

            var variant = token.Value<string>();
            if (!AllowedVariants.Contains(variant))
            {
                error = path + ": unsupported variant \"" + variant + "\"";
                return false;
            }

            error = string.Empty;
            return true;
        }

        private sealed class Rfc8259SyntaxReader
        {
            // RFC 8259 permits parser depth limits; valid ActionPlans are
            // substantially shallower than this defensive boundary.
            private const int MaximumDepth = 64;

            private readonly string json;
            private int position;

            public Rfc8259SyntaxReader(string json)
            {
                this.json = json;
            }

            public int Position
            {
                get { return position; }
            }

            public bool TryReadDocument()
            {
                SkipWhitespace();
                if (!TryReadValue(0))
                {
                    return false;
                }

                SkipWhitespace();
                return position == json.Length;
            }

            private bool TryReadValue(int depth)
            {
                if (depth > MaximumDepth || position >= json.Length)
                {
                    return false;
                }

                switch (json[position])
                {
                    case '{':
                        return depth < MaximumDepth
                            && TryReadObject(depth);
                    case '[':
                        return depth < MaximumDepth
                            && TryReadArray(depth);
                    case '"':
                        return TryReadString();
                    case 't':
                        return TryReadLiteral("true");
                    case 'f':
                        return TryReadLiteral("false");
                    case 'n':
                        return TryReadLiteral("null");
                    default:
                        return TryReadNumber();
                }
            }

            private bool TryReadObject(int depth)
            {
                position++;
                SkipWhitespace();
                if (TryReadCharacter('}'))
                {
                    return true;
                }

                while (position < json.Length)
                {
                    if (!TryReadString())
                    {
                        return false;
                    }

                    SkipWhitespace();
                    if (!TryReadCharacter(':'))
                    {
                        return false;
                    }

                    SkipWhitespace();
                    if (!TryReadValue(depth + 1))
                    {
                        return false;
                    }

                    SkipWhitespace();
                    if (TryReadCharacter('}'))
                    {
                        return true;
                    }
                    if (!TryReadCharacter(','))
                    {
                        return false;
                    }

                    SkipWhitespace();
                }

                return false;
            }

            private bool TryReadArray(int depth)
            {
                position++;
                SkipWhitespace();
                if (TryReadCharacter(']'))
                {
                    return true;
                }

                while (position < json.Length)
                {
                    if (!TryReadValue(depth + 1))
                    {
                        return false;
                    }

                    SkipWhitespace();
                    if (TryReadCharacter(']'))
                    {
                        return true;
                    }
                    if (!TryReadCharacter(','))
                    {
                        return false;
                    }

                    SkipWhitespace();
                }

                return false;
            }

            private bool TryReadString()
            {
                if (!TryReadCharacter('"'))
                {
                    return false;
                }

                while (position < json.Length)
                {
                    var character = json[position++];
                    if (character == '"')
                    {
                        return true;
                    }
                    if (character < 0x20)
                    {
                        return false;
                    }
                    if (character != '\\')
                    {
                        continue;
                    }
                    if (position >= json.Length)
                    {
                        return false;
                    }

                    var escape = json[position++];
                    if (
                        escape == '"'
                        || escape == '\\'
                        || escape == '/'
                        || escape == 'b'
                        || escape == 'f'
                        || escape == 'n'
                        || escape == 'r'
                        || escape == 't'
                    )
                    {
                        continue;
                    }
                    if (escape != 'u' || !TryReadHexQuad())
                    {
                        return false;
                    }
                }

                return false;
            }

            private bool TryReadHexQuad()
            {
                if (json.Length - position < 4)
                {
                    return false;
                }

                for (var offset = 0; offset < 4; offset++)
                {
                    var character = json[position + offset];
                    if (
                        !(character >= '0' && character <= '9')
                        && !(character >= 'a' && character <= 'f')
                        && !(character >= 'A' && character <= 'F')
                    )
                    {
                        return false;
                    }
                }

                position += 4;
                return true;
            }

            private bool TryReadLiteral(string literal)
            {
                if (json.Length - position < literal.Length)
                {
                    return false;
                }

                for (var offset = 0; offset < literal.Length; offset++)
                {
                    if (json[position + offset] != literal[offset])
                    {
                        return false;
                    }
                }

                position += literal.Length;
                return true;
            }

            private bool TryReadNumber()
            {
                var start = position;
                TryReadCharacter('-');
                if (position >= json.Length)
                {
                    position = start;
                    return false;
                }

                if (TryReadCharacter('0'))
                {
                    if (
                        position < json.Length
                        && IsDigit(json[position])
                    )
                    {
                        return false;
                    }
                }
                else
                {
                    if (
                        position >= json.Length
                        || json[position] < '1'
                        || json[position] > '9'
                    )
                    {
                        position = start;
                        return false;
                    }

                    position++;
                    while (
                        position < json.Length
                        && IsDigit(json[position])
                    )
                    {
                        position++;
                    }
                }

                if (TryReadCharacter('.'))
                {
                    if (
                        position >= json.Length
                        || !IsDigit(json[position])
                    )
                    {
                        return false;
                    }
                    while (
                        position < json.Length
                        && IsDigit(json[position])
                    )
                    {
                        position++;
                    }
                }

                if (
                    position < json.Length
                    && (json[position] == 'e' || json[position] == 'E')
                )
                {
                    position++;
                    if (
                        position < json.Length
                        && (json[position] == '+' || json[position] == '-')
                    )
                    {
                        position++;
                    }
                    if (
                        position >= json.Length
                        || !IsDigit(json[position])
                    )
                    {
                        return false;
                    }
                    while (
                        position < json.Length
                        && IsDigit(json[position])
                    )
                    {
                        position++;
                    }
                }

                return true;
            }

            private bool TryReadCharacter(char expected)
            {
                if (
                    position >= json.Length
                    || json[position] != expected
                )
                {
                    return false;
                }

                position++;
                return true;
            }

            private void SkipWhitespace()
            {
                while (position < json.Length)
                {
                    var character = json[position];
                    if (
                        character != ' '
                        && character != '\t'
                        && character != '\n'
                        && character != '\r'
                    )
                    {
                        return;
                    }
                    position++;
                }
            }

            private static bool IsDigit(char character)
            {
                return character >= '0' && character <= '9';
            }
        }
    }
}
