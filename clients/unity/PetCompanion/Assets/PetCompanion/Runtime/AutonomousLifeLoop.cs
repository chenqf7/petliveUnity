using System;
using System.Collections.Generic;
using UnityEngine;

namespace PetCompanion.Runtime
{
    [RequireComponent(typeof(ActionRuntime))]
    public sealed class AutonomousLifeLoop : MonoBehaviour
    {
        [SerializeField]
        private float decisionIntervalSeconds = 6f;

        private readonly List<UtilityAction> _actions =
            new List<UtilityAction>
            {
                new UtilityAction("idle_observe", 0.5f, 0.2f, 0f),
                new UtilityAction("play_ball", 0.1f, 0.9f, 0f),
                new UtilityAction("settle", 0.3f, 0f, 0f)
            };

        private float _elapsed;
        private ActionRuntime _runtime;

        public event Action<string> ActionSelected;

        public void ConfigureDecisionIntervalForTest(float seconds)
        {
            decisionIntervalSeconds = seconds;
        }

        private void Awake()
        {
            _runtime = GetComponent<ActionRuntime>();
        }

        private void Update()
        {
            _elapsed += Time.deltaTime;
            if (_elapsed < decisionIntervalSeconds)
            {
                return;
            }

            _elapsed = 0f;
            var state = new LifeState(
                energy: 0.7f,
                stimulationNeed: 0.6f,
                comfort: 0.5f
            );
            var selected = UtilityActionSelector.Select(state, _actions);
            _runtime.PlayLocalAction(selected.Id);
            ActionSelected?.Invoke(selected.Id);
        }
    }
}
