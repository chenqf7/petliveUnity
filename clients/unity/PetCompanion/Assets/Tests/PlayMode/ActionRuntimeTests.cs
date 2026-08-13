using System.Collections;
using System.Collections.Generic;
using System.Text;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using PetCompanion.Contracts;
using PetCompanion.Runtime;
using UnityEngine;
using UnityEngine.TestTools;

namespace PetCompanion.Tests
{
    public sealed class ActionRuntimeTests
    {
        private const string TwoStepPlanJson =
            "{\"schema_version\":\"1.0\","
            + "\"plan_id\":\"playback-order\","
            + "\"source\":\"interactive\","
            + "\"steps\":["
            + "{\"action\":\"look_at\"},"
            + "{\"action\":\"settle\",\"duration_ms\":250}"
            + "],"
            + "\"interrupt_policy\":\"at_safe_transition\","
            + "\"fallback_action\":\"idle_observe\"}";

        private const string LongActionPlanJson =
            "{\"schema_version\":\"1.0\","
            + "\"plan_id\":\"long-active-action\","
            + "\"source\":\"interactive\","
            + "\"steps\":["
            + "{\"action\":\"look_at\",\"duration_ms\":10000}"
            + "],"
            + "\"interrupt_policy\":\"at_safe_transition\","
            + "\"fallback_action\":\"idle_observe\"}";

        [Test]
        public void AvatarViewShowsOnlyRequestedThreeQuarterRenderer()
        {
            var gameObject = new GameObject("avatar-view");

            try
            {
                var front = CreateChildRenderer(gameObject, "front");
                var threeQuarter = CreateChildRenderer(
                    gameObject,
                    "three-quarter"
                );
                var side = CreateChildRenderer(gameObject, "side");
                var view = gameObject.AddComponent<AvatarView>();

                view.Configure(front, threeQuarter, side);
                view.Show(AvatarAngle.ThreeQuarter);

                Assert.That(
                    view.CurrentAngle,
                    Is.EqualTo(AvatarAngle.ThreeQuarter)
                );
                Assert.That(front.enabled, Is.False);
                Assert.That(threeQuarter.enabled, Is.True);
                Assert.That(side.enabled, Is.False);
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [Test]
        public void AvatarViewSelectsSideRendererForNinetyDegreeHeading()
        {
            var gameObject = new GameObject("heading-avatar-view");

            try
            {
                var front = CreateChildRenderer(gameObject, "front");
                var threeQuarter = CreateChildRenderer(
                    gameObject,
                    "three-quarter"
                );
                var side = CreateChildRenderer(gameObject, "side");
                var view = gameObject.AddComponent<AvatarView>();

                view.Configure(front, threeQuarter, side);
                view.SetHeading(90f);

                Assert.That(
                    view.CurrentAngle,
                    Is.EqualTo(AvatarAngle.Side)
                );
                Assert.That(front.enabled, Is.False);
                Assert.That(threeQuarter.enabled, Is.False);
                Assert.That(side.enabled, Is.True);
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [Test]
        public void AvatarViewReconfigurationDisablesOldRenderers()
        {
            var gameObject = new GameObject("reconfigured-avatar-view");

            try
            {
                var oldFront = CreateChildRenderer(
                    gameObject,
                    "old-front"
                );
                var oldThreeQuarter = CreateChildRenderer(
                    gameObject,
                    "old-three-quarter"
                );
                var oldSide = CreateChildRenderer(
                    gameObject,
                    "old-side"
                );
                var newFront = CreateChildRenderer(
                    gameObject,
                    "new-front"
                );
                var newThreeQuarter = CreateChildRenderer(
                    gameObject,
                    "new-three-quarter"
                );
                var newSide = CreateChildRenderer(
                    gameObject,
                    "new-side"
                );
                var view = gameObject.AddComponent<AvatarView>();

                view.Configure(oldFront, oldThreeQuarter, oldSide);
                view.Show(AvatarAngle.Side);
                view.Configure(newFront, newThreeQuarter, newSide);

                Assert.That(oldFront.enabled, Is.False);
                Assert.That(oldThreeQuarter.enabled, Is.False);
                Assert.That(oldSide.enabled, Is.False);
                Assert.That(newFront.enabled, Is.True);
                Assert.That(newThreeQuarter.enabled, Is.False);
                Assert.That(newSide.enabled, Is.False);
                Assert.That(
                    view.CurrentAngle,
                    Is.EqualTo(AvatarAngle.Front)
                );
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [Test]
        public void AvatarViewReconfigurationDisablesSurvivingOldRenderers()
        {
            var gameObject = new GameObject(
                "destroyed-renderer-avatar-view"
            );

            try
            {
                var oldFront = CreateChildRenderer(
                    gameObject,
                    "old-front"
                );
                var oldThreeQuarter = CreateChildRenderer(
                    gameObject,
                    "old-three-quarter"
                );
                var oldSide = CreateChildRenderer(
                    gameObject,
                    "old-side"
                );
                var newFront = CreateChildRenderer(
                    gameObject,
                    "new-front"
                );
                var newThreeQuarter = CreateChildRenderer(
                    gameObject,
                    "new-three-quarter"
                );
                var newSide = CreateChildRenderer(
                    gameObject,
                    "new-side"
                );
                var view = gameObject.AddComponent<AvatarView>();
                view.Configure(oldFront, oldThreeQuarter, oldSide);
                view.Show(AvatarAngle.Side);

                Object.DestroyImmediate(oldThreeQuarter.gameObject);
                view.Configure(newFront, newThreeQuarter, newSide);

                Assert.That(oldFront.enabled, Is.False);
                Assert.That(oldSide.enabled, Is.False);
                Assert.That(newFront.enabled, Is.True);
                Assert.That(newThreeQuarter.enabled, Is.False);
                Assert.That(newSide.enabled, Is.False);
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [Test]
        public void AvatarViewRejectsDuplicateRenderersAtomically()
        {
            var gameObject = new GameObject("duplicate-avatar-view");

            try
            {
                var oldFront = CreateChildRenderer(
                    gameObject,
                    "old-front"
                );
                var oldThreeQuarter = CreateChildRenderer(
                    gameObject,
                    "old-three-quarter"
                );
                var oldSide = CreateChildRenderer(
                    gameObject,
                    "old-side"
                );
                var duplicate = CreateChildRenderer(
                    gameObject,
                    "duplicate"
                );
                var candidateSide = CreateChildRenderer(
                    gameObject,
                    "candidate-side"
                );
                duplicate.enabled = false;
                candidateSide.enabled = false;
                var view = gameObject.AddComponent<AvatarView>();
                view.Configure(oldFront, oldThreeQuarter, oldSide);
                view.Show(AvatarAngle.Side);

                Assert.Throws<System.ArgumentException>(
                    () => view.Configure(
                        duplicate,
                        duplicate,
                        candidateSide
                    )
                );

                Assert.That(
                    view.CurrentAngle,
                    Is.EqualTo(AvatarAngle.Side)
                );
                Assert.That(oldFront.enabled, Is.False);
                Assert.That(oldThreeQuarter.enabled, Is.False);
                Assert.That(oldSide.enabled, Is.True);
                Assert.That(duplicate.enabled, Is.False);
                Assert.That(candidateSide.enabled, Is.False);

                view.Show(AvatarAngle.Front);

                Assert.That(oldFront.enabled, Is.True);
                Assert.That(oldThreeQuarter.enabled, Is.False);
                Assert.That(oldSide.enabled, Is.False);
                Assert.That(duplicate.enabled, Is.False);
                Assert.That(candidateSide.enabled, Is.False);
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [UnityTest]
        public IEnumerator ValidationPlaceholderCreatesThreeAngleSprites()
        {
            var gameObject = new GameObject(
                "validation-placeholder"
            );
            gameObject.SetActive(false);

            try
            {
                var front = CreateChildRenderer(
                    gameObject,
                    "front"
                );
                var threeQuarter = CreateChildRenderer(
                    gameObject,
                    "three-quarter"
                );
                var side = CreateChildRenderer(gameObject, "side");
                var view = gameObject.AddComponent<AvatarView>();
                var placeholder =
                    gameObject
                        .AddComponent<ValidationAvatarPlaceholder>();

                view.Configure(front, threeQuarter, side);
                placeholder.Configure(
                    front,
                    threeQuarter,
                    side
                );
                gameObject.SetActive(true);

                yield return null;

                Assert.That(front.sprite, Is.Not.Null);
                Assert.That(threeQuarter.sprite, Is.Not.Null);
                Assert.That(side.sprite, Is.Not.Null);
                Assert.That(front.enabled, Is.True);
                Assert.That(threeQuarter.enabled, Is.False);
                Assert.That(side.enabled, Is.False);
            }
            finally
            {
                Object.Destroy(gameObject);
            }
        }

        [UnityTest]
        public IEnumerator ValidationPlaceholderReconfigurationIsAtomic()
        {
            var gameObject = new GameObject(
                "atomic-validation-placeholder"
            );
            gameObject.SetActive(false);

            try
            {
                var oldFront = CreateChildRenderer(
                    gameObject,
                    "old-front"
                );
                var oldThreeQuarter = CreateChildRenderer(
                    gameObject,
                    "old-three-quarter"
                );
                var oldSide = CreateChildRenderer(
                    gameObject,
                    "old-side"
                );
                var duplicate = CreateChildRenderer(
                    gameObject,
                    "duplicate"
                );
                var candidateSide = CreateChildRenderer(
                    gameObject,
                    "candidate-side"
                );
                var placeholder =
                    gameObject
                        .AddComponent<ValidationAvatarPlaceholder>();
                placeholder.Configure(
                    oldFront,
                    oldThreeQuarter,
                    oldSide
                );

                Assert.Throws<System.ArgumentNullException>(
                    () => placeholder.Configure(
                        null,
                        duplicate,
                        candidateSide
                    )
                );
                Assert.Throws<System.ArgumentException>(
                    () => placeholder.Configure(
                        duplicate,
                        duplicate,
                        candidateSide
                    )
                );

                gameObject.SetActive(true);
                yield return null;

                Assert.That(oldFront.sprite, Is.Not.Null);
                Assert.That(oldThreeQuarter.sprite, Is.Not.Null);
                Assert.That(oldSide.sprite, Is.Not.Null);
                Assert.That(duplicate.sprite, Is.Null);
                Assert.That(candidateSide.sprite, Is.Null);
            }
            finally
            {
                Object.Destroy(gameObject);
            }
        }

        [UnityTest]
        public IEnumerator ValidationPlaceholderPreservesExistingSprite()
        {
            var gameObject = new GameObject(
                "preserving-validation-placeholder"
            );
            gameObject.SetActive(false);
            var texture = new Texture2D(1, 1);
            var existingSprite = Sprite.Create(
                texture,
                new Rect(0f, 0f, 1f, 1f),
                new Vector2(0.5f, 0.5f),
                1f
            );

            try
            {
                var front = CreateChildRenderer(
                    gameObject,
                    "front"
                );
                var threeQuarter = CreateChildRenderer(
                    gameObject,
                    "three-quarter"
                );
                var side = CreateChildRenderer(gameObject, "side");
                front.sprite = existingSprite;
                var placeholder =
                    gameObject
                        .AddComponent<ValidationAvatarPlaceholder>();
                placeholder.Configure(
                    front,
                    threeQuarter,
                    side
                );

                gameObject.SetActive(true);
                yield return null;

                Assert.That(front.sprite, Is.SameAs(existingSprite));
                Assert.That(threeQuarter.sprite, Is.Not.Null);
                Assert.That(side.sprite, Is.Not.Null);
            }
            finally
            {
                Object.Destroy(gameObject);
                Object.Destroy(existingSprite);
                Object.Destroy(texture);
            }
        }

        [Test]
        public void ValidationDemoStartsWithValidatedLookAtAction()
        {
            var gameObject = new GameObject("validation-demo");
            gameObject.SetActive(false);

            try
            {
                var runtime =
                    gameObject.AddComponent<ActionRuntime>();
                var client =
                    gameObject.AddComponent<BackendClient>();
                var front = CreateChildRenderer(
                    gameObject,
                    "front"
                );
                var threeQuarter = CreateChildRenderer(
                    gameObject,
                    "three-quarter"
                );
                var side = CreateChildRenderer(gameObject, "side");
                var view = gameObject.AddComponent<AvatarView>();
                view.Configure(front, threeQuarter, side);
                var controller =
                    gameObject
                        .AddComponent<ValidationSceneController>();
                controller.Configure(runtime, client, view);
                gameObject.SetActive(true);

                controller.PlayDemo();

                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("look_at")
                );
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [UnityTest]
        public IEnumerator DirectWithNullInputQuicklyUsesSafeIdle()
        {
            var gameObject = new GameObject(
                "invalid-input-direct-client"
            );

            try
            {
                var runtime =
                    gameObject.AddComponent<ActionRuntime>();
                var client =
                    gameObject.AddComponent<BackendClient>();
                runtime.PlayJson(LongActionPlanJson);
                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("look_at")
                );
                var idleTransitions = 0;
                runtime.ActionChanged += action =>
                {
                    if (action == "idle_observe")
                    {
                        idleTransitions++;
                    }
                };

                Assert.DoesNotThrow(() => client.Direct(null));
                yield return null;

                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("idle_observe")
                );
                Assert.That(idleTransitions, Is.EqualTo(1));
            }
            finally
            {
                Object.Destroy(gameObject);
            }
        }

        [TestCase("\"quoted\"")]
        [TestCase(@"C:\pet\favorite_bed")]
        [TestCase("line one\nline two")]
        [TestCase("猫🐾")]
        public void DirectRequestJsonRoundTripsSpecialUserInput(
            string userInput
        )
        {
            var requestJson = BackendProtocol.BuildDirectRequestJson(
                userInput
            );

            var request = JObject.Parse(requestJson);
            Assert.That(
                request.Value<string>("user_input"),
                Is.EqualTo(userInput)
            );
            Assert.That(request.Count, Is.EqualTo(3));
            Assert.That(
                request["available_props"],
                Has.Count.EqualTo(1)
            );
            Assert.That(
                request["available_props"][0].Value<string>(),
                Is.EqualTo("favorite_bed")
            );
            Assert.That(request["memories"], Has.Count.Zero);
        }

        [Test]
        public void DirectRequestJsonEscapesEveryControlCharacter()
        {
            var userInput = new StringBuilder();
            for (var value = 0; value < 0x20; value++)
            {
                userInput.Append((char)value);
            }
            userInput.Append("\"\\猫🐾");

            var requestJson = BackendProtocol.BuildDirectRequestJson(
                userInput.ToString()
            );

            var request = JObject.Parse(requestJson);
            Assert.That(
                request.Value<string>("user_input"),
                Is.EqualTo(userInput.ToString())
            );
        }

        [Test]
        public void DirectRequestJsonSerializesNullAsJsonNull()
        {
            var requestJson =
                BackendProtocol.BuildDirectRequestJson(null);

            var request = JObject.Parse(requestJson);
            Assert.That(
                request["user_input"].Type,
                Is.EqualTo(JTokenType.Null)
            );
        }

        [TestCase(null, false)]
        [TestCase("", false)]
        [TestCase(" ", true)]
        [TestCase("\t", true)]
        [TestCase("hello", true)]
        public void DirectUserInputMatchesApiPresenceBounds(
            string userInput,
            bool expected
        )
        {
            Assert.That(
                BackendProtocol.IsValidUserInput(userInput),
                Is.EqualTo(expected)
            );
        }

        [Test]
        public void DirectUserInputLengthCountsUnicodeCodePoints()
        {
            var userInput = new StringBuilder();
            for (var index = 0; index < 500; index++)
            {
                userInput.Append("🐾");
            }

            Assert.That(
                BackendProtocol.IsValidUserInput(
                    userInput.ToString()
                ),
                Is.True
            );
            userInput.Append("🐾");
            Assert.That(
                BackendProtocol.IsValidUserInput(
                    userInput.ToString()
                ),
                Is.False
            );
        }

        [TestCase(
            "https://director.example",
            "https://director.example/v1/direct"
        )]
        [TestCase(
            "https://director.example/",
            "https://director.example/v1/direct"
        )]
        [TestCase(
            "http://127.0.0.1:8080",
            "http://127.0.0.1:8080/v1/direct"
        )]
        [TestCase(
            "http://localhost:8080/api/",
            "http://localhost:8080/api/v1/direct"
        )]
        public void DirectEndpointAcceptsHttpsOrLoopbackHttp(
            string baseUrl,
            string expected
        )
        {
            var accepted = BackendProtocol.TryCreateDirectEndpoint(
                baseUrl,
                out var endpoint
            );

            Assert.That(accepted, Is.True);
            Assert.That(endpoint, Is.EqualTo(expected));
        }

        [TestCase(null)]
        [TestCase("")]
        [TestCase(" \t")]
        [TestCase("/relative")]
        [TestCase("ftp://127.0.0.1")]
        [TestCase("http://director.example")]
        [TestCase("https://director.example?token=secret")]
        [TestCase("https://user@director.example")]
        [TestCase("https://director.example#fragment")]
        [TestCase("not a URL")]
        public void DirectEndpointRejectsUnsafeOrInvalidBaseUrl(
            string baseUrl
        )
        {
            var accepted = BackendProtocol.TryCreateDirectEndpoint(
                baseUrl,
                out var endpoint
            );

            Assert.That(accepted, Is.False);
            Assert.That(endpoint, Is.EqualTo(string.Empty));
        }

        [Test]
        public void SuccessfulEnvelopeSelectsValidatedPlan()
        {
            var envelope = new JObject
            {
                ["plan"] = JObject.Parse(TwoStepPlanJson),
                ["degraded"] = false,
                ["context"] = new JObject(),
            }.ToString();

            var selected =
                BackendProtocol.SelectPlanOrOffline(envelope);

            Assert.That(
                selected,
                Is.Not.EqualTo(BackendProtocol.OfflinePlanJson)
            );
            Assert.That(
                ActionPlanValidator.TryParse(
                    selected,
                    out var plan,
                    out _
                ),
                Is.True
            );
            Assert.That(plan.PlanId, Is.EqualTo("playback-order"));
        }

        [TestCase(null)]
        [TestCase("")]
        [TestCase(" \t")]
        [TestCase("{")]
        [TestCase("null")]
        [TestCase("[]")]
        [TestCase("\"not an object\"")]
        [TestCase("{}")]
        [TestCase("{\"degraded\":false}")]
        [TestCase("{\"plan\":null}")]
        [TestCase("{\"plan\":[]}")]
        [TestCase("{\"plan\":\"{}\"}")]
        [TestCase("{\"plan\":{}}")]
        public void InvalidResponseSelectsStrictOfflineIdlePlan(
            string responseJson
        )
        {
            var selected =
                BackendProtocol.SelectPlanOrOffline(responseJson);

            Assert.That(
                selected,
                Is.EqualTo(BackendProtocol.OfflinePlanJson)
            );
            Assert.That(
                ActionPlanValidator.TryParse(
                    selected,
                    out var plan,
                    out _
                ),
                Is.True
            );
            Assert.That(plan.Source, Is.EqualTo("simulation"));
            Assert.That(plan.Steps, Has.Count.EqualTo(1));
            Assert.That(
                plan.Steps[0].Action,
                Is.EqualTo("idle_observe")
            );
        }

        [Test]
        public void InvalidPlanInSuccessEnvelopeSelectsOfflineIdlePlan()
        {
            var invalidPlan = JObject.Parse(TwoStepPlanJson);
            invalidPlan["steps"][0]["action"] =
                "execute_arbitrary_code";
            var envelope = new JObject
            {
                ["plan"] = invalidPlan,
                ["degraded"] = false,
                ["context"] = new JObject(),
            }.ToString();

            var selected =
                BackendProtocol.SelectPlanOrOffline(envelope);

            Assert.That(
                selected,
                Is.EqualTo(BackendProtocol.OfflinePlanJson)
            );
        }

        [Test]
        public void InvalidEnvelopeShapeSelectsOfflineIdlePlan()
        {
            var plan = JObject.Parse(TwoStepPlanJson);
            var invalidEnvelopes = new[]
            {
                new JObject
                {
                    ["plan"] = plan.DeepClone(),
                    ["context"] = new JObject(),
                },
                new JObject
                {
                    ["plan"] = plan.DeepClone(),
                    ["degraded"] = false,
                },
                new JObject
                {
                    ["plan"] = plan.DeepClone(),
                    ["degraded"] = "false",
                    ["context"] = new JObject(),
                },
                new JObject
                {
                    ["plan"] = plan.DeepClone(),
                    ["degraded"] = false,
                    ["context"] = new JArray(),
                },
                new JObject
                {
                    ["plan"] = plan.DeepClone(),
                    ["degraded"] = false,
                    ["context"] = new JObject(),
                    ["unexpected"] = true,
                },
            };

            foreach (var envelope in invalidEnvelopes)
            {
                var selected =
                    BackendProtocol.SelectPlanOrOffline(
                        envelope.ToString()
                    );

                Assert.That(
                    selected,
                    Is.EqualTo(BackendProtocol.OfflinePlanJson)
                );
            }
        }

        [Test]
        public void DuplicatePlanPropertiesSelectOfflineIdlePlan()
        {
            var envelope =
                "{\"plan\":" + TwoStepPlanJson
                + ",\"plan\":" + TwoStepPlanJson
                + ",\"degraded\":false,\"context\":{}}";

            var selected =
                BackendProtocol.SelectPlanOrOffline(envelope);

            Assert.That(
                selected,
                Is.EqualTo(BackendProtocol.OfflinePlanJson)
            );
        }

        [Test]
        public void NonRfc8259EnvelopeSelectsOfflineIdlePlan()
        {
            var invalidEnvelopes = new[]
            {
                "{\"plan\":" + TwoStepPlanJson
                    + ",\"degraded\":false,\"context\":{}} trailing",
                "{\"plan\":" + TwoStepPlanJson
                    + ",\"degraded\":false,\"context\":{},}",
                "{/*comment*/\"plan\":" + TwoStepPlanJson
                    + ",\"degraded\":false,\"context\":{}}",
            };

            foreach (var envelope in invalidEnvelopes)
            {
                var selected =
                    BackendProtocol.SelectPlanOrOffline(envelope);

                Assert.That(
                    selected,
                    Is.EqualTo(BackendProtocol.OfflinePlanJson)
                );
            }
        }

        [Test]
        public void OversizedResponseSelectsOfflineIdlePlan()
        {
            var response = new string(
                ' ',
                BackendProtocol.MaximumResponseCharacters + 1
            );

            var selected =
                BackendProtocol.SelectPlanOrOffline(response);

            Assert.That(
                selected,
                Is.EqualTo(BackendProtocol.OfflinePlanJson)
            );
        }

        [Test]
        public void PlaybackPlanPreservesStepThenFallbackOrder()
        {
            var playback = ActionPlaybackPlan.FromJson(
                TwoStepPlanJson
            );

            Assert.That(playback.IsFallbackOnly, Is.False);
            Assert.That(playback.Frames, Has.Count.EqualTo(3));
            Assert.That(
                playback.Frames[0].Action,
                Is.EqualTo("look_at")
            );
            Assert.That(
                playback.Frames[0].DurationSeconds,
                Is.EqualTo(0.1f).Within(0.0001f)
            );
            Assert.That(
                playback.Frames[1].Action,
                Is.EqualTo("settle")
            );
            Assert.That(
                playback.Frames[1].DurationSeconds,
                Is.EqualTo(0.25f).Within(0.0001f)
            );
            Assert.That(
                playback.Frames[2].Action,
                Is.EqualTo("idle_observe")
            );
            Assert.That(
                playback.Frames[2].DurationSeconds,
                Is.Zero
            );
        }

        [TestCase(null)]
        [TestCase("")]
        [TestCase("{")]
        [TestCase(
            "{\"schema_version\":\"1.0\","
                + "\"steps\":[{\"action\":\"bad\"}]}"
        )]
        public void InvalidJsonCreatesIdleOnlyFallback(string json)
        {
            var playback = ActionPlaybackPlan.FromJson(json);

            Assert.That(playback.IsFallbackOnly, Is.True);
            Assert.That(playback.Frames, Has.Count.EqualTo(1));
            Assert.That(
                playback.Frames[0].Action,
                Is.EqualTo("idle_observe")
            );
            Assert.That(
                playback.Frames[0].DurationSeconds,
                Is.Zero
            );
        }

        [TestCase("walk_to", AvatarAngle.Side)]
        [TestCase("withdraw", AvatarAngle.Side)]
        [TestCase("play_ball", AvatarAngle.Side)]
        [TestCase("look_at", AvatarAngle.ThreeQuarter)]
        [TestCase("enter_bed", AvatarAngle.ThreeQuarter)]
        [TestCase("turn_in_bed", AvatarAngle.ThreeQuarter)]
        [TestCase("idle_observe", AvatarAngle.Front)]
        [TestCase("greet", AvatarAngle.Front)]
        [TestCase("settle", AvatarAngle.Front)]
        [TestCase("unexpected", AvatarAngle.Front)]
        [TestCase(null, AvatarAngle.Front)]
        public void AvatarActionPresenterResolvesExpectedAngle(
            string action,
            AvatarAngle expected
        )
        {
            Assert.That(
                AvatarActionPresenter.ResolveAngle(action),
                Is.EqualTo(expected)
            );
        }

        [Test]
        public void PresenterToleratesUnconfiguredAvatarView()
        {
            var gameObject = new GameObject("unconfigured-presenter");

            try
            {
                var runtime = gameObject.AddComponent<ActionRuntime>();

                Assert.DoesNotThrow(
                    () =>
                        gameObject
                            .AddComponent<AvatarActionPresenter>()
                );
                var view = gameObject.GetComponent<AvatarView>();
                Assert.That(view, Is.Not.Null);

                Assert.DoesNotThrow(
                    () => runtime.PlayLocalAction("play_ball")
                );
                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("play_ball")
                );

                var front = CreateChildRenderer(gameObject, "front");
                var threeQuarter = CreateChildRenderer(
                    gameObject,
                    "three-quarter"
                );
                var side = CreateChildRenderer(gameObject, "side");
                view.Configure(front, threeQuarter, side);

                Assert.DoesNotThrow(
                    () => runtime.PlayLocalAction("play_ball")
                );
                Assert.That(
                    view.CurrentAngle,
                    Is.EqualTo(AvatarAngle.Side)
                );
                Assert.That(front.enabled, Is.False);
                Assert.That(threeQuarter.enabled, Is.False);
                Assert.That(side.enabled, Is.True);
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [Test]
        public void PresenterShowsOnlySideRendererForLocalPlayBall()
        {
            var gameObject = new GameObject("presented-avatar");

            try
            {
                var front = CreateChildRenderer(gameObject, "front");
                var threeQuarter = CreateChildRenderer(
                    gameObject,
                    "three-quarter"
                );
                var side = CreateChildRenderer(gameObject, "side");
                var runtime = gameObject.AddComponent<ActionRuntime>();
                var view = gameObject.AddComponent<AvatarView>();
                view.Configure(front, threeQuarter, side);
                gameObject.AddComponent<AvatarActionPresenter>();

                runtime.PlayLocalAction("play_ball");

                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("play_ball")
                );
                Assert.That(
                    view.CurrentAngle,
                    Is.EqualTo(AvatarAngle.Side)
                );
                Assert.That(front.enabled, Is.False);
                Assert.That(threeQuarter.enabled, Is.False);
                Assert.That(side.enabled, Is.True);
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [Test]
        public void UnknownLocalActionFallsBackToIdleAndFront()
        {
            var gameObject = new GameObject("fallback-avatar");

            try
            {
                var front = CreateChildRenderer(gameObject, "front");
                var threeQuarter = CreateChildRenderer(
                    gameObject,
                    "three-quarter"
                );
                var side = CreateChildRenderer(gameObject, "side");
                var runtime = gameObject.AddComponent<ActionRuntime>();
                var view = gameObject.AddComponent<AvatarView>();
                view.Configure(front, threeQuarter, side);
                gameObject.AddComponent<AvatarActionPresenter>();
                runtime.PlayLocalAction("play_ball");

                runtime.PlayLocalAction("walk_to");

                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("idle_observe")
                );
                Assert.That(
                    view.CurrentAngle,
                    Is.EqualTo(AvatarAngle.Front)
                );
                Assert.That(front.enabled, Is.True);
                Assert.That(threeQuarter.enabled, Is.False);
                Assert.That(side.enabled, Is.False);
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [UnityTest]
        public IEnumerator PlaybackPublishesEveryActionInOrder()
        {
            var gameObject = new GameObject("runtime-events");
            var runtime = gameObject.AddComponent<ActionRuntime>();
            var actions = new List<string>();
            runtime.ActionChanged += actions.Add;

            runtime.PlayJson(TwoStepPlanJson);
            yield return new WaitForSeconds(0.15f);
            yield return new WaitForSeconds(0.3f);

            CollectionAssert.AreEqual(
                new[] { "look_at", "settle", "idle_observe" },
                actions
            );
            Object.Destroy(gameObject);
        }

        [UnityTest]
        public IEnumerator InvalidPlanFallsBackToIdle()
        {
            var gameObject = new GameObject("runtime");
            var runtime = gameObject.AddComponent<ActionRuntime>();
            runtime.PlayJson(TwoStepPlanJson);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("look_at")
            );
            Assert.That(runtime.LastJsonInputWasRejected, Is.False);

            runtime.PlayJson(
                "{\"schema_version\":\"1.0\","
                    + "\"steps\":[{\"action\":\"bad\"}]}"
            );
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Assert.That(runtime.LastJsonInputWasRejected, Is.True);

            yield return new WaitForSeconds(0.3f);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Object.Destroy(gameObject);
        }

        [UnityTest]
        public IEnumerator ValidPlanAdvancesThroughStepsThenFallback()
        {
            var gameObject = new GameObject("runtime-order");
            var runtime = gameObject.AddComponent<ActionRuntime>();

            runtime.PlayJson(TwoStepPlanJson);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("look_at")
            );
            Assert.That(runtime.LastJsonInputWasRejected, Is.False);

            yield return new WaitForSeconds(0.15f);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("settle")
            );

            yield return new WaitForSeconds(0.3f);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Object.Destroy(gameObject);
        }

        [UnityTest]
        public IEnumerator InvalidPlanStopsPriorPlayback()
        {
            var gameObject = new GameObject("runtime-interruption");
            var runtime = gameObject.AddComponent<ActionRuntime>();
            runtime.PlayJson(TwoStepPlanJson);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("look_at")
            );

            runtime.PlayJson(null);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Assert.That(runtime.LastJsonInputWasRejected, Is.True);

            yield return new WaitForSeconds(0.3f);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Object.Destroy(gameObject);
        }

        [Test]
        public void LocalActionPreservesLastJsonRejectionState()
        {
            var gameObject = new GameObject(
                "runtime-json-rejection-state"
            );

            try
            {
                var runtime =
                    gameObject.AddComponent<ActionRuntime>();

                runtime.PlayJson("{");
                Assert.That(
                    runtime.LastJsonInputWasRejected,
                    Is.True
                );

                runtime.PlayLocalAction("settle");
                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("settle")
                );
                Assert.That(
                    runtime.LastJsonInputWasRejected,
                    Is.True
                );

                runtime.PlayJson(TwoStepPlanJson);
                Assert.That(
                    runtime.LastJsonInputWasRejected,
                    Is.False
                );

                runtime.PlayLocalAction("not-allowed");
                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("idle_observe")
                );
                Assert.That(
                    runtime.LastJsonInputWasRejected,
                    Is.False
                );
            }
            finally
            {
                Object.DestroyImmediate(gameObject);
            }
        }

        [UnityTest]
        public IEnumerator AutonomousLoopEmitsAValidActionWithoutServer()
        {
            var gameObject = new GameObject("life-loop");
            var lifeLoop = gameObject.AddComponent<AutonomousLifeLoop>();
            lifeLoop.ConfigureDecisionIntervalForTest(0f);
            string selected = null;
            lifeLoop.ActionSelected += action => selected = action;

            yield return null;

            Assert.That(
                selected == "idle_observe"
                    || selected == "play_ball"
                    || selected == "settle",
                Is.True
            );
            Object.Destroy(gameObject);
        }

        [UnityTest]
        public IEnumerator AutonomousLoopRoutesSelectionThroughRuntime()
        {
            var gameObject = new GameObject("routed-life-loop");
            var runtime = gameObject.AddComponent<ActionRuntime>();
            var lifeLoop = gameObject.AddComponent<AutonomousLifeLoop>();
            lifeLoop.ConfigureDecisionIntervalForTest(0f);
            string selected = null;
            lifeLoop.ActionSelected += action => selected = action;

            yield return null;

            Assert.That(selected, Is.Not.Null);
            Assert.That(runtime.CurrentAction, Is.EqualTo(selected));
            Object.Destroy(gameObject);
        }

        [UnityTest]
        public IEnumerator MissingServerReplacesActiveActionWithOfflineIdle()
        {
            var gameObject = new GameObject("missing-server-client");
            var runtime = gameObject.AddComponent<ActionRuntime>();
            var client = gameObject.AddComponent<BackendClient>();
            runtime.PlayJson(LongActionPlanJson);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("look_at")
            );
            client.Configure("http://127.0.0.1:1", runtime);

            yield return client.DirectForTest("hello");

            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Object.Destroy(gameObject);
        }

        [UnityTest]
        public IEnumerator InvalidServerConfigurationUsesOfflineIdle()
        {
            var gameObject = new GameObject("invalid-server-client");
            var runtime = gameObject.AddComponent<ActionRuntime>();
            var client = gameObject.AddComponent<BackendClient>();

            foreach (var baseUrl in new string[] { null, "", " \t" })
            {
                runtime.PlayJson(LongActionPlanJson);
                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("look_at")
                );
                client.Configure(baseUrl, runtime);

                yield return client.DirectForTest("hello");

                Assert.That(
                    runtime.CurrentAction,
                    Is.EqualTo("idle_observe")
                );
            }

            Object.Destroy(gameObject);
        }

        private static SpriteRenderer CreateChildRenderer(
            GameObject parent,
            string name
        )
        {
            var child = new GameObject(name);
            child.transform.SetParent(parent.transform, false);
            return child.AddComponent<SpriteRenderer>();
        }
    }
}
