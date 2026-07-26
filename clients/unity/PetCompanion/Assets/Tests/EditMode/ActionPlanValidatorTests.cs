using System;
using System.IO;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using PetCompanion.Contracts;
using UnityEngine;

namespace PetCompanion.Tests
{
    public sealed class ActionPlanValidatorTests
    {
        [Test]
        public void AcceptsSharedValidFixture()
        {
            var accepted = ActionPlanValidator.TryParse(
                ReadFixture("action-plan.valid.json"),
                out var plan,
                out var error
            );

            Assert.Multiple(() =>
            {
                Assert.That(accepted, Is.True, error);
                Assert.That(error, Is.Empty);
                Assert.That(plan, Is.Not.Null);
                Assert.That(plan.Steps, Has.Count.EqualTo(5));
                Assert.That(plan.Steps[1].Action, Is.EqualTo("walk_to"));
                Assert.That(plan.Steps[1].Speed, Is.EqualTo(0.58f).Within(0.0001f));
                Assert.That(plan.Steps[1].Target, Is.EqualTo("favorite_bed"));
            });
        }

        [Test]
        public void RejectsSharedInvalidFixture()
        {
            AssertRejected(
                ReadFixture("action-plan.invalid.json"),
                "$.steps[0].action"
            );
        }

        [Test]
        public void RejectsUnknownAction()
        {
            var plan = ValidPlan();
            FirstStep(plan)["action"] = "run_code";

            AssertRejected(plan, "$.steps[0].action");
        }

        [Test]
        public void RejectsOutOfRangeSpeed()
        {
            var plan = ValidPlan();
            FirstStep(plan)["speed"] = 5.0;

            AssertRejected(plan, "$.steps[0].speed");
        }

        [Test]
        public void RejectsTopLevelAdditionalProperty()
        {
            var plan = ValidPlan();
            plan["unexpected"] = true;

            AssertRejected(plan, "$.unexpected");
        }

        [Test]
        public void RejectsStepAdditionalProperty()
        {
            var plan = ValidPlan();
            FirstStep(plan)["unexpected"] = true;

            AssertRejected(plan, "$.steps[0].unexpected");
        }

        [TestCase("missing")]
        [TestCase("null")]
        [TestCase("string")]
        public void RejectsMissingNullOrWrongTypeSteps(string shape)
        {
            var plan = ValidPlan();
            switch (shape)
            {
                case "missing":
                    plan.Property("steps").Remove();
                    break;
                case "null":
                    plan["steps"] = JValue.CreateNull();
                    break;
                default:
                    plan["steps"] = "not-an-array";
                    break;
            }

            AssertRejected(plan, "$.steps");
        }

        [TestCase("null")]
        [TestCase("string")]
        public void RejectsNullOrWrongTypeStepItems(string shape)
        {
            var plan = ValidPlan();
            var steps = (JArray)plan["steps"];
            steps[0] = shape == "null" ? JValue.CreateNull() : new JValue("not-an-object");

            AssertRejected(plan, "$.steps[0]");
        }

        [TestCase("missing")]
        [TestCase("null")]
        [TestCase("integer")]
        public void RejectsMissingNullOrWrongTypeAction(string shape)
        {
            var plan = ValidPlan();
            var step = FirstStep(plan);
            switch (shape)
            {
                case "missing":
                    step.Property("action").Remove();
                    break;
                case "null":
                    step["action"] = JValue.CreateNull();
                    break;
                default:
                    step["action"] = 42;
                    break;
            }

            AssertRejected(plan, "$.steps[0].action");
        }

        [TestCase(0)]
        [TestCase(9)]
        public void RejectsStepCountsOutsideSchemaBounds(int count)
        {
            var plan = ValidPlan();
            var original = FirstStep(plan);
            var steps = new JArray();
            for (var index = 0; index < count; index++)
            {
                steps.Add(original.DeepClone());
            }
            plan["steps"] = steps;

            AssertRejected(plan, "$.steps");
        }

        [TestCase("duration_ms", "99")]
        [TestCase("duration_ms", "10001")]
        [TestCase("speed", "0.09")]
        [TestCase("speed", "1.01")]
        [TestCase("intensity", "-0.01")]
        [TestCase("intensity", "1.01")]
        [TestCase("tail_speed", "-0.01")]
        [TestCase("tail_speed", "1.01")]
        [TestCase("loops", "0")]
        [TestCase("loops", "4")]
        public void RejectsNumericValuesOutsideSchemaBounds(
            string property,
            string jsonValue
        )
        {
            var plan = ValidPlan();
            FirstStep(plan)[property] = JToken.Parse(jsonValue);

            AssertRejected(plan, $"$.steps[0].{property}");
        }

        [TestCase("duration_ms", "100.5")]
        [TestCase("speed", "\"fast\"")]
        [TestCase("intensity", "null")]
        [TestCase("tail_speed", "true")]
        [TestCase("loops", "1.5")]
        public void RejectsWrongOrNonIntegralNumericPropertyTypes(
            string property,
            string jsonValue
        )
        {
            var plan = ValidPlan();
            FirstStep(plan)[property] = JToken.Parse(jsonValue);

            AssertRejected(plan, $"$.steps[0].{property}");
        }

        [Test]
        public void AcceptsMathematicallyIntegralJsonNumbersForIntegerFields()
        {
            var value = ValidPlan();
            FirstStep(value)["duration_ms"] = JToken.Parse("100.0");
            FirstStep(value)["loops"] = JToken.Parse("1.0");

            var accepted = ActionPlanValidator.TryParse(
                value.ToString(Formatting.None),
                out var plan,
                out var error
            );

            Assert.That(accepted, Is.True, error);
            Assert.That(plan, Is.Not.Null);
            Assert.Multiple(() =>
            {
                Assert.That(plan.Steps[0].DurationMs, Is.EqualTo(100));
                Assert.That(plan.Steps[0].Loops, Is.EqualTo(1));
                Assert.That(error, Is.Empty);
            });
        }

        [Test]
        public void AcceptsInclusiveNumericBoundaries()
        {
            var plan = ValidPlan();
            var minimum = FirstStep(plan);
            minimum["duration_ms"] = 100;
            minimum["speed"] = 0.1;
            minimum["intensity"] = 0.0;
            minimum["tail_speed"] = 0.0;
            minimum["loops"] = 1;
            var maximum = (JObject)minimum.DeepClone();
            maximum["duration_ms"] = 10000;
            maximum["speed"] = 1.0;
            maximum["intensity"] = 1.0;
            maximum["tail_speed"] = 1.0;
            maximum["loops"] = 3;
            plan["steps"] = new JArray(minimum, maximum);

            AssertAccepted(plan);
        }

        [TestCase("interactive")]
        [TestCase("simulation")]
        public void AcceptsAllSourceValues(string source)
        {
            var plan = ValidPlan();
            plan["source"] = source;

            AssertAccepted(plan);
        }

        [TestCase("idle_observe")]
        [TestCase("look_at")]
        [TestCase("walk_to")]
        [TestCase("greet")]
        [TestCase("play_ball")]
        [TestCase("enter_bed")]
        [TestCase("turn_in_bed")]
        [TestCase("settle")]
        [TestCase("withdraw")]
        public void AcceptsAllActionValues(string action)
        {
            var plan = ValidPlan();
            FirstStep(plan)["action"] = action;

            AssertAccepted(plan);
        }

        [TestCase("default")]
        [TestCase("open")]
        [TestCase("closed")]
        public void AcceptsAllVariantValues(string variant)
        {
            var plan = ValidPlan();
            FirstStep(plan)["variant"] = variant;

            AssertAccepted(plan);
        }

        [Test]
        public void AcceptsEightStepUpperBound()
        {
            var plan = ValidPlan();
            var original = FirstStep(plan);
            var steps = new JArray();
            for (var index = 0; index < 8; index++)
            {
                steps.Add(original.DeepClone());
            }
            plan["steps"] = steps;

            AssertAccepted(plan);
        }

        [TestCase("NaN")]
        [TestCase("Infinity")]
        [TestCase("-Infinity")]
        public void RejectsNonFiniteNumbersAtTransportBoundary(string literal)
        {
            var json = MinimalPlanJson(
                $"{{\"action\":\"walk_to\",\"speed\":{literal}}}"
            );

            AssertRejected(json, "$");
        }

        [TestCase(0)]
        [TestCase(81)]
        public void RejectsPlanIdLengthsOutsideSchemaBounds(int length)
        {
            var plan = ValidPlan();
            plan["plan_id"] = new string('p', length);

            AssertRejected(plan, "$.plan_id");
        }

        [Test]
        public void RejectsTargetLongerThanSchemaMaximum()
        {
            var plan = ValidPlan();
            FirstStep(plan)["target"] = new string('t', 81);

            AssertRejected(plan, "$.steps[0].target");
        }

        [Test]
        public void AcceptsMaximumPlanIdAndTargetLengths()
        {
            var plan = ValidPlan();
            plan["plan_id"] = new string('p', 80);
            FirstStep(plan)["target"] = new string('t', 80);

            AssertAccepted(plan);
        }

        [Test]
        public void AcceptsEightyAstralUnicodeCodePointsForBoundedStrings()
        {
            var plan = ValidPlan();
            var value = Repeat(char.ConvertFromUtf32(0x1F431), 80);
            plan["plan_id"] = value;
            FirstStep(plan)["target"] = value;

            AssertAccepted(plan);
        }

        [Test]
        public void RejectsEightyOneAstralUnicodeCodePointsForBoundedStrings()
        {
            var value = Repeat(char.ConvertFromUtf32(0x1F431), 81);
            var plan = ValidPlan();
            plan["plan_id"] = value;
            AssertRejected(plan, "$.plan_id");

            plan = ValidPlan();
            FirstStep(plan)["target"] = value;
            AssertRejected(plan, "$.steps[0].target");
        }

        [Test]
        public void AcceptsWhitespacePlanIdBecauseSchemaUsesStringLength()
        {
            var plan = ValidPlan();
            plan["plan_id"] = " ";

            AssertAccepted(plan);
        }

        [TestCase("schema_version", "2.0")]
        [TestCase("source", "remote")]
        [TestCase("interrupt_policy", "immediate")]
        [TestCase("fallback_action", "none")]
        public void RejectsInvalidHeaderConstants(string property, string value)
        {
            var plan = ValidPlan();
            plan[property] = value;

            AssertRejected(plan, $"$.{property}");
        }

        [TestCase("schema_version")]
        [TestCase("plan_id")]
        [TestCase("source")]
        [TestCase("interrupt_policy")]
        [TestCase("fallback_action")]
        public void RejectsMissingRequiredHeaderProperties(string property)
        {
            var plan = ValidPlan();
            plan.Property(property).Remove();

            AssertRejected(plan, $"$.{property}");
        }

        [TestCase("plan_id")]
        [TestCase("source")]
        [TestCase("interrupt_policy")]
        [TestCase("fallback_action")]
        public void RejectsWrongHeaderPropertyTypes(string property)
        {
            var plan = ValidPlan();
            plan[property] = 42;

            AssertRejected(plan, $"$.{property}");
        }

        [TestCase("invalid")]
        [TestCase(42)]
        public void RejectsInvalidVariant(object value)
        {
            var plan = ValidPlan();
            FirstStep(plan)["variant"] = JToken.FromObject(value);

            AssertRejected(plan, "$.steps[0].variant");
        }

        [TestCase(null)]
        [TestCase("")]
        [TestCase("null")]
        [TestCase("[]")]
        [TestCase("{}")]
        [TestCase("{}{}")]
        public void RejectsNullMalformedOrNonObjectInputWithoutThrowing(string json)
        {
            AssertRejected(json, "$");
        }

        [Test]
        public void AllowsMaximumJsonContainerDepthToReachRootValidation()
        {
            var json = Repeat("[", 64) + Repeat("]", 64);

            AssertRejected(json, "expected an object");
        }

        [Test]
        public void RejectsJsonContainerDepthBeyondDefensiveLimit()
        {
            var json = Repeat("[", 65) + Repeat("]", 65);

            AssertRejected(json, "RFC 8259");
        }

        [Test]
        public void RejectsDuplicateProperties()
        {
            var json = MinimalPlanJson("{\"action\":\"idle_observe\"}")
                .Replace(
                    "\"plan_id\":\"plan_minimal\"",
                    "\"plan_id\":\"first\",\"plan_id\":\"second\""
                );

            AssertRejected(json, "plan_id");
        }

        [TestCase("block-comment")]
        [TestCase("line-comment")]
        [TestCase("root-trailing-comma")]
        [TestCase("step-trailing-comma")]
        [TestCase("array-trailing-comma")]
        [TestCase("single-quoted-property")]
        [TestCase("single-quoted-value")]
        [TestCase("hex-number")]
        [TestCase("octal-number")]
        [TestCase("leading-zero-number")]
        [TestCase("leading-decimal-point")]
        [TestCase("trailing-decimal-point")]
        [TestCase("non-rfc-nbsp-whitespace")]
        [TestCase("non-rfc-vertical-tab-whitespace")]
        [TestCase("unescaped-string-newline")]
        [TestCase("unescaped-string-nul")]
        [TestCase("invalid-string-escape")]
        public void RejectsNonStandardJsonTransportSyntax(string syntax)
        {
            AssertRejected(NonStandardTransportJson(syntax), "$");
        }

        [Test]
        public void AcceptsRfcWhitespaceEscapesStringPunctuationAndStandardExponent()
        {
            var json =
                " \t\r\n"
                + MinimalPlanJson(
                    "{\n\t\"action\" : \"walk_to\",\r\n"
                        + " \"speed\" : 5e-1,\n"
                        + " \"target\" : "
                        + "\"literal // /* */ ' ,} ] \\\\ \\\" \\/ "
                        + "\\b \\f \\n \\r \\t \\u0041\"\n}"
                )
                + "\n\r\t ";

            AssertAccepted(json);
        }

        private static JObject ValidPlan()
        {
            return JObject.Parse(ReadFixture("action-plan.valid.json"));
        }

        private static JObject FirstStep(JObject plan)
        {
            return (JObject)((JArray)plan["steps"])[0];
        }

        private static string ReadFixture(string name)
        {
            var directory = new DirectoryInfo(Application.dataPath);
            for (var depth = 0; depth < 4; depth++)
            {
                directory = directory.Parent
                    ?? throw new InvalidOperationException(
                        "could not locate repository root from Application.dataPath"
                    );
            }
            return File.ReadAllText(
                Path.Combine(
                    directory.FullName,
                    "contracts",
                    "fixtures",
                    name
                )
            );
        }

        private static string MinimalPlanJson(string stepJson)
        {
            return
                "{\"schema_version\":\"1.0\",\"plan_id\":\"plan_minimal\","
                + "\"source\":\"interactive\",\"steps\":["
                + stepJson
                + "],\"interrupt_policy\":\"at_safe_transition\","
                + "\"fallback_action\":\"idle_observe\"}";
        }

        private static string NonStandardTransportJson(string syntax)
        {
            var json = MinimalPlanJson("{\"action\":\"idle_observe\"}");
            switch (syntax)
            {
                case "block-comment":
                    return json.Replace(
                        "\"source\"",
                        "/* comment */\"source\""
                    );
                case "line-comment":
                    return json.Replace(
                        "\"source\"",
                        "// comment\n\"source\""
                    );
                case "root-trailing-comma":
                    return json.Substring(0, json.Length - 1) + ",}";
                case "step-trailing-comma":
                    return MinimalPlanJson(
                        "{\"action\":\"idle_observe\",}"
                    );
                case "array-trailing-comma":
                    return json.Replace(
                        "}],\"interrupt_policy\"",
                        "},],\"interrupt_policy\""
                    );
                case "single-quoted-property":
                    return json.Replace("\"plan_id\"", "'plan_id'");
                case "single-quoted-value":
                    return json.Replace(
                        "\"plan_minimal\"",
                        "'plan_minimal'"
                    );
                case "hex-number":
                    return MinimalPlanJson(
                        "{\"action\":\"idle_observe\",\"duration_ms\":0x64}"
                    );
                case "octal-number":
                    return MinimalPlanJson(
                        "{\"action\":\"idle_observe\",\"duration_ms\":0144}"
                    );
                case "leading-zero-number":
                    return MinimalPlanJson(
                        "{\"action\":\"idle_observe\",\"duration_ms\":00144}"
                    );
                case "leading-decimal-point":
                    return MinimalPlanJson(
                        "{\"action\":\"walk_to\",\"speed\":.5}"
                    );
                case "trailing-decimal-point":
                    return MinimalPlanJson(
                        "{\"action\":\"walk_to\",\"speed\":1.}"
                    );
                case "non-rfc-nbsp-whitespace":
                    return json.Replace(
                        "\"source\"",
                        "\u00A0\"source\""
                    );
                case "non-rfc-vertical-tab-whitespace":
                    return json.Replace(
                        "\"source\"",
                        "\u000B\"source\""
                    );
                case "unescaped-string-newline":
                    return json.Replace(
                        "plan_minimal",
                        "plan\nminimal"
                    );
                case "unescaped-string-nul":
                    return json.Replace(
                        "plan_minimal",
                        "plan\0minimal"
                    );
                case "invalid-string-escape":
                    return json.Replace(
                        "plan_minimal",
                        "plan\\x41minimal"
                    );
                default:
                    throw new ArgumentOutOfRangeException(
                        nameof(syntax),
                        syntax,
                        "unknown transport syntax case"
                    );
            }
        }

        private static string Repeat(string value, int count)
        {
            var builder = new StringBuilder(value.Length * count);
            for (var index = 0; index < count; index++)
            {
                builder.Append(value);
            }
            return builder.ToString();
        }

        private static void AssertAccepted(JObject value)
        {
            AssertAccepted(value.ToString(Formatting.None));
        }

        private static void AssertAccepted(string json)
        {
            var accepted = ActionPlanValidator.TryParse(
                json,
                out var plan,
                out var error
            );

            Assert.Multiple(() =>
            {
                Assert.That(accepted, Is.True, error);
                Assert.That(plan, Is.Not.Null);
                Assert.That(error, Is.Empty);
            });
        }

        private static void AssertRejected(JObject value, string expectedPath)
        {
            AssertRejected(value.ToString(Formatting.None), expectedPath);
        }

        private static void AssertRejected(string json, string expectedPath)
        {
            var accepted = ActionPlanValidator.TryParse(
                json,
                out var plan,
                out var error
            );

            Assert.Multiple(() =>
            {
                Assert.That(accepted, Is.False);
                Assert.That(plan, Is.Null);
                Assert.That(error, Is.Not.Empty);
                Assert.That(error, Does.Contain(expectedPath));
            });
        }
    }
}
