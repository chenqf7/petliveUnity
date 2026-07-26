using System;
using System.Collections.Generic;
using NUnit.Framework;
using PetCompanion.Runtime;

namespace PetCompanion.Tests
{
    public sealed class UtilityActionSelectorTests
    {
        [Test]
        public void HighStimulationNeedSelectsPlayWhenNotPenalized()
        {
            var state = new LifeState(
                energy: 0.8f,
                stimulationNeed: 0.9f,
                comfort: 0.5f
            );
            var actions = new List<UtilityAction>
            {
                new UtilityAction("settle", 0.2f, 0f, 0.8f),
                new UtilityAction("play_ball", 0.1f, 0.9f, 0f)
            };

            var selected = UtilityActionSelector.Select(state, actions);

            Assert.That(selected.Id, Is.EqualTo("play_ball"));
        }

        [Test]
        public void RepeatPenaltyAllowsIdleObserveToWin()
        {
            var state = new LifeState(
                energy: 0.8f,
                stimulationNeed: 0.9f,
                comfort: 0.5f
            );
            var actions = new List<UtilityAction>
            {
                new UtilityAction("play_ball", 0.1f, 0.9f, 0.8f),
                new UtilityAction("idle_observe", 0.5f, 0.5f, 0f)
            };

            var selected = UtilityActionSelector.Select(state, actions);

            Assert.That(selected.Id, Is.EqualTo("idle_observe"));
        }

        [Test]
        public void EmptyActionListThrowsArgumentException()
        {
            var state = new LifeState(0.8f, 0.9f, 0.5f);
            var actions = new List<UtilityAction>();

            Assert.That(
                () => UtilityActionSelector.Select(state, actions),
                Throws.TypeOf<ArgumentException>()
                    .With.Property("ParamName").EqualTo("actions")
            );
        }

        [Test]
        public void NullActionListThrowsArgumentNullException()
        {
            var state = new LifeState(0.8f, 0.9f, 0.5f);

            Assert.That(
                () => UtilityActionSelector.Select(state, null),
                Throws.TypeOf<ArgumentNullException>()
                    .With.Property("ParamName").EqualTo("actions")
            );
        }

        [Test]
        public void EqualScoresKeepFirstAction()
        {
            var state = new LifeState(0.8f, 0.5f, 0.5f);
            var actions = new List<UtilityAction>
            {
                new UtilityAction("first", 0.2f, 0.4f, 0f),
                new UtilityAction("second", 0.4f, 0f, 0f)
            };

            var selected = UtilityActionSelector.Select(state, actions);

            Assert.That(selected.Id, Is.EqualTo("first"));
        }

        [Test]
        public void SelectionReturnsCandidateValueWithoutModifyingList()
        {
            var state = new LifeState(0.8f, 0.9f, 0.5f);
            var idle = new UtilityAction("idle_observe", 0.5f, 0.2f, 0f);
            var play = new UtilityAction("play_ball", 0.1f, 0.9f, 0f);
            var actions = new List<UtilityAction> { idle, play };

            var selected = UtilityActionSelector.Select(state, actions);

            Assert.Multiple(() =>
            {
                Assert.That(selected, Is.EqualTo(play));
                Assert.That(actions, Has.Count.EqualTo(2));
                Assert.That(actions[0], Is.EqualTo(idle));
                Assert.That(actions[1], Is.EqualTo(play));
            });
        }
    }
}
