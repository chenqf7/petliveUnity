using System;

namespace PetCompanion.Runtime
{
    public enum AvatarAngle
    {
        Front,
        ThreeQuarter,
        Side
    }

    public static class AngleSelector
    {
        public static AvatarAngle Select(float headingDegrees)
        {
            if (
                float.IsNaN(headingDegrees)
                || float.IsInfinity(headingDegrees)
            )
            {
                return AvatarAngle.Front;
            }

            var normalizedHeading = headingDegrees % 360f;
            if (normalizedHeading > 180f)
            {
                normalizedHeading -= 360f;
            }
            else if (normalizedHeading < -180f)
            {
                normalizedHeading += 360f;
            }

            var heading = Math.Abs(normalizedHeading);
            if (heading < 25f)
            {
                return AvatarAngle.Front;
            }
            if (heading < 65f)
            {
                return AvatarAngle.ThreeQuarter;
            }
            return AvatarAngle.Side;
        }
    }
}
