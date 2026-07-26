using System.Collections;
using System.Collections.Generic;
using PetCompanion.Contracts;
using UnityEngine;

namespace PetCompanion.Runtime
{
    public readonly struct ActionPlaybackFrame
    {
        internal ActionPlaybackFrame(
            string action,
            float durationSeconds
        )
        {
            Action = action;
            DurationSeconds = durationSeconds;
        }

        public string Action { get; }

        public float DurationSeconds { get; }
    }

    public sealed class ActionPlaybackPlan
    {
        private const string IdleAction = "idle_observe";
        private const int DefaultDurationMilliseconds = 100;

        private ActionPlaybackPlan(
            IReadOnlyList<ActionPlaybackFrame> frames,
            bool isFallbackOnly
        )
        {
            Frames = frames;
            IsFallbackOnly = isFallbackOnly;
        }

        public IReadOnlyList<ActionPlaybackFrame> Frames { get; }

        public bool IsFallbackOnly { get; }

        public static ActionPlaybackPlan FromJson(string json)
        {
            if (
                !ActionPlanValidator.TryParse(
                    json,
                    out var plan,
                    out _
                )
            )
            {
                return CreateFallback();
            }

            var frames = new List<ActionPlaybackFrame>(
                plan.Steps.Count + 1
            );
            foreach (var step in plan.Steps)
            {
                frames.Add(
                    new ActionPlaybackFrame(
                        step.Action,
                        (step.DurationMs
                            ?? DefaultDurationMilliseconds) / 1000f
                    )
                );
            }
            frames.Add(
                new ActionPlaybackFrame(plan.FallbackAction, 0f)
            );
            return new ActionPlaybackPlan(
                frames.AsReadOnly(),
                isFallbackOnly: false
            );
        }

        private static ActionPlaybackPlan CreateFallback()
        {
            var frames = new List<ActionPlaybackFrame>
            {
                new ActionPlaybackFrame(IdleAction, 0f)
            };
            return new ActionPlaybackPlan(
                frames.AsReadOnly(),
                isFallbackOnly: true
            );
        }
    }

    public sealed class ActionRuntime : MonoBehaviour
    {
        public string CurrentAction { get; private set; } = "idle_observe";

        public void PlayJson(string json)
        {
            StopAllCoroutines();
            var playback = ActionPlaybackPlan.FromJson(json);
            if (playback.IsFallbackOnly)
            {
                CurrentAction = playback.Frames[0].Action;
                return;
            }

            StartCoroutine(Play(playback));
        }

        private IEnumerator Play(ActionPlaybackPlan playback)
        {
            foreach (var frame in playback.Frames)
            {
                CurrentAction = frame.Action;
                if (frame.DurationSeconds > 0f)
                {
                    yield return new WaitForSeconds(
                        frame.DurationSeconds
                    );
                }
            }
        }
    }
}
