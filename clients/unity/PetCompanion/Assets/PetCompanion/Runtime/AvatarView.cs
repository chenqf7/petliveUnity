using System;
using UnityEngine;

namespace PetCompanion.Runtime
{
    public sealed class AvatarView : MonoBehaviour
    {
        [SerializeField] private SpriteRenderer front;
        [SerializeField] private SpriteRenderer threeQuarter;
        [SerializeField] private SpriteRenderer side;

        public AvatarAngle CurrentAngle { get; private set; }

        public void Configure(
            SpriteRenderer frontRenderer,
            SpriteRenderer threeQuarterRenderer,
            SpriteRenderer sideRenderer
        )
        {
            if (frontRenderer == null)
            {
                throw new ArgumentNullException(nameof(frontRenderer));
            }
            if (threeQuarterRenderer == null)
            {
                throw new ArgumentNullException(
                    nameof(threeQuarterRenderer)
                );
            }
            if (sideRenderer == null)
            {
                throw new ArgumentNullException(nameof(sideRenderer));
            }
            if (HasDuplicateRenderers(
                frontRenderer,
                threeQuarterRenderer,
                sideRenderer
            ))
            {
                throw new ArgumentException(
                    "Avatar view renderers must be distinct."
                );
            }

            DisableCurrentRenderers();
            front = frontRenderer;
            threeQuarter = threeQuarterRenderer;
            side = sideRenderer;
            Show(AvatarAngle.Front);
        }

        public void SetHeading(float headingDegrees)
        {
            Show(AngleSelector.Select(headingDegrees));
        }

        public void Show(AvatarAngle angle)
        {
            if (!TryShow(angle))
            {
                throw new InvalidOperationException(
                    "Avatar view renderers are not configured."
                );
            }
        }

        public bool TryShow(AvatarAngle angle)
        {
            if (!IsConfigured())
            {
                return false;
            }

            front.enabled = angle == AvatarAngle.Front;
            threeQuarter.enabled = angle == AvatarAngle.ThreeQuarter;
            side.enabled = angle == AvatarAngle.Side;
            CurrentAngle = angle;
            return true;
        }

        private void Awake()
        {
            TryShow(CurrentAngle);
        }

        private static bool HasDuplicateRenderers(
            SpriteRenderer frontRenderer,
            SpriteRenderer threeQuarterRenderer,
            SpriteRenderer sideRenderer
        )
        {
            return ReferenceEquals(frontRenderer, threeQuarterRenderer)
                || ReferenceEquals(frontRenderer, sideRenderer)
                || ReferenceEquals(threeQuarterRenderer, sideRenderer);
        }

        private void DisableCurrentRenderers()
        {
            if (front != null)
            {
                front.enabled = false;
            }
            if (threeQuarter != null)
            {
                threeQuarter.enabled = false;
            }
            if (side != null)
            {
                side.enabled = false;
            }
        }

        private bool IsConfigured()
        {
            return front != null
                && threeQuarter != null
                && side != null;
        }
    }
}
