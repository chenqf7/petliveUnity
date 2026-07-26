using NUnit.Framework;
using PetCompanion.Runtime;

namespace PetCompanion.Tests
{
    public sealed class AngleSelectorTests
    {
        [TestCase(0f, AvatarAngle.Front)]
        [TestCase(35f, AvatarAngle.ThreeQuarter)]
        [TestCase(90f, AvatarAngle.Side)]
        public void SelectsExpectedAngle(
            float heading,
            AvatarAngle expected
        )
        {
            Assert.That(
                AngleSelector.Select(heading),
                Is.EqualTo(expected)
            );
        }

        [TestCase(24.999f, AvatarAngle.Front)]
        [TestCase(25f, AvatarAngle.ThreeQuarter)]
        [TestCase(64.999f, AvatarAngle.ThreeQuarter)]
        [TestCase(65f, AvatarAngle.Side)]
        [TestCase(-24.999f, AvatarAngle.Front)]
        [TestCase(-25f, AvatarAngle.ThreeQuarter)]
        [TestCase(-65f, AvatarAngle.Side)]
        public void UsesAbsoluteHeadingWithInclusiveBandTransitions(
            float heading,
            AvatarAngle expected
        )
        {
            Assert.That(
                AngleSelector.Select(heading),
                Is.EqualTo(expected)
            );
        }

        [TestCase(360f, AvatarAngle.Front)]
        [TestCase(325f, AvatarAngle.ThreeQuarter)]
        [TestCase(295f, AvatarAngle.Side)]
        [TestCase(385f, AvatarAngle.ThreeQuarter)]
        [TestCase(-360f, AvatarAngle.Front)]
        [TestCase(-325f, AvatarAngle.ThreeQuarter)]
        [TestCase(180f, AvatarAngle.Side)]
        [TestCase(384.999f, AvatarAngle.Front)]
        [TestCase(424.999f, AvatarAngle.ThreeQuarter)]
        [TestCase(425f, AvatarAngle.Side)]
        public void NormalizesToShortestCircularHeading(
            float heading,
            AvatarAngle expected
        )
        {
            Assert.That(
                AngleSelector.Select(heading),
                Is.EqualTo(expected)
            );
        }

        [TestCase(float.NaN)]
        [TestCase(float.PositiveInfinity)]
        [TestCase(float.NegativeInfinity)]
        public void NonFiniteHeadingFallsBackToFront(float heading)
        {
            Assert.That(
                AngleSelector.Select(heading),
                Is.EqualTo(AvatarAngle.Front)
            );
        }
    }
}
