using System.Collections;
using NUnit.Framework;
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

            runtime.PlayJson(
                "{\"schema_version\":\"1.0\","
                    + "\"steps\":[{\"action\":\"bad\"}]}"
            );
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );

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

            yield return new WaitForSeconds(0.3f);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Object.Destroy(gameObject);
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
    }
}
