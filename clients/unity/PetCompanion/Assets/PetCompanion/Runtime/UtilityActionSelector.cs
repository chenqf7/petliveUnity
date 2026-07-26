using System;
using System.Collections.Generic;

namespace PetCompanion.Runtime
{
    public readonly struct LifeState
    {
        public LifeState(float energy, float stimulationNeed, float comfort)
        {
            Energy = energy;
            StimulationNeed = stimulationNeed;
            Comfort = comfort;
        }

        public float Energy { get; }

        public float StimulationNeed { get; }

        public float Comfort { get; }
    }

    public readonly struct UtilityAction
    {
        public UtilityAction(
            string id,
            float basePreference,
            float stimulationWeight,
            float repeatPenalty
        )
        {
            Id = id;
            BasePreference = basePreference;
            StimulationWeight = stimulationWeight;
            RepeatPenalty = repeatPenalty;
        }

        public string Id { get; }

        public float BasePreference { get; }

        public float StimulationWeight { get; }

        public float RepeatPenalty { get; }
    }

    public static class UtilityActionSelector
    {
        public static UtilityAction Select(
            LifeState state,
            IReadOnlyList<UtilityAction> actions
        )
        {
            if (actions == null)
            {
                throw new ArgumentNullException(nameof(actions));
            }
            if (actions.Count == 0)
            {
                throw new ArgumentException(
                    "at least one action is required",
                    nameof(actions)
                );
            }

            var best = actions[0];
            var bestScore = Score(state, best);
            for (var index = 1; index < actions.Count; index++)
            {
                var score = Score(state, actions[index]);
                if (score > bestScore)
                {
                    best = actions[index];
                    bestScore = score;
                }
            }
            return best;
        }

        private static float Score(LifeState state, UtilityAction action)
        {
            // Energy and Comfort remain in the state contract until actions define
            // meaningful, action-specific weights for them.
            return action.BasePreference
                + state.StimulationNeed * action.StimulationWeight
                - action.RepeatPenalty;
        }
    }
}
