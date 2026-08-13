using System;
using System.Collections.Generic;
using UnityEngine;

namespace PetCompanion.Runtime
{
    public sealed class ValidationAvatarPlaceholder : MonoBehaviour
    {
        private const int TextureSize = 64;
        private const float PixelsPerUnit = 32f;

        [SerializeField] private SpriteRenderer front;
        [SerializeField] private SpriteRenderer threeQuarter;
        [SerializeField] private SpriteRenderer side;

        private readonly List<Sprite> _createdSprites =
            new List<Sprite>();
        private readonly List<Texture2D> _createdTextures =
            new List<Texture2D>();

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
            if (
                ReferenceEquals(
                    frontRenderer,
                    threeQuarterRenderer
                )
                || ReferenceEquals(frontRenderer, sideRenderer)
                || ReferenceEquals(
                    threeQuarterRenderer,
                    sideRenderer
                )
            )
            {
                throw new ArgumentException(
                    "Validation avatar renderers must be distinct."
                );
            }

            front = frontRenderer;
            threeQuarter = threeQuarterRenderer;
            side = sideRenderer;
        }

        private void Awake()
        {
            if (
                front == null
                || threeQuarter == null
                || side == null
            )
            {
                return;
            }

            CreatePlaceholderIfMissing(
                front,
                "Front",
                new Color32(205, 158, 112, 255),
                1f
            );
            CreatePlaceholderIfMissing(
                threeQuarter,
                "Three Quarter",
                new Color32(181, 139, 105, 255),
                0.82f
            );
            CreatePlaceholderIfMissing(
                side,
                "Side",
                new Color32(151, 116, 94, 255),
                0.64f
            );
        }

        private void CreatePlaceholderIfMissing(
            SpriteRenderer renderer,
            string angleName,
            Color32 color,
            float horizontalScale
        )
        {
            if (renderer.sprite != null)
            {
                return;
            }

            var texture = CreateTexture(
                angleName,
                color,
                horizontalScale
            );
            _createdTextures.Add(texture);

            var sprite = Sprite.Create(
                texture,
                new Rect(0f, 0f, TextureSize, TextureSize),
                new Vector2(0.5f, 0.08f),
                PixelsPerUnit
            );
            sprite.name =
                "Validation " + angleName + " Placeholder";
            sprite.hideFlags = HideFlags.DontSave;
            _createdSprites.Add(sprite);
            renderer.sprite = sprite;
        }

        private static Texture2D CreateTexture(
            string angleName,
            Color32 color,
            float horizontalScale
        )
        {
            var texture = new Texture2D(
                TextureSize,
                TextureSize,
                TextureFormat.RGBA32,
                false
            )
            {
                name = "Validation " + angleName + " Texture",
                filterMode = FilterMode.Point,
                wrapMode = TextureWrapMode.Clamp,
                hideFlags = HideFlags.DontSave,
            };
            var pixels = new Color32[TextureSize * TextureSize];
            for (var y = 0; y < TextureSize; y++)
            {
                for (var x = 0; x < TextureSize; x++)
                {
                    if (IsCatPixel(x, y, horizontalScale))
                    {
                        pixels[y * TextureSize + x] = color;
                    }
                }
            }

            texture.SetPixels32(pixels);
            texture.Apply(false, false);
            return texture;
        }

        private static bool IsCatPixel(
            int x,
            int y,
            float horizontalScale
        )
        {
            const float centerX = (TextureSize - 1) * 0.5f;
            var scaledX =
                (x - centerX) / horizontalScale + centerX;
            var head = IsInsideEllipse(
                scaledX,
                y,
                centerX,
                45f,
                14f,
                12f
            );
            var body = IsInsideEllipse(
                scaledX,
                y,
                centerX,
                24f,
                15f,
                19f
            );
            var leftPaw = IsInsideEllipse(
                scaledX,
                y,
                24f,
                8f,
                5f,
                6f
            );
            var rightPaw = IsInsideEllipse(
                scaledX,
                y,
                39f,
                8f,
                5f,
                6f
            );
            var leftEar = IsInsideEar(
                scaledX,
                y,
                23f
            );
            var rightEar = IsInsideEar(
                scaledX,
                y,
                41f
            );
            var tail =
                IsInsideEllipse(
                    scaledX,
                    y,
                    49f,
                    25f,
                    11f,
                    4f
                )
                || IsInsideEllipse(
                    scaledX,
                    y,
                    53f,
                    32f,
                    4f,
                    10f
                );
            return head
                || body
                || leftPaw
                || rightPaw
                || leftEar
                || rightEar
                || tail;
        }

        private static bool IsInsideEllipse(
            float x,
            float y,
            float centerX,
            float centerY,
            float radiusX,
            float radiusY
        )
        {
            var normalizedX = (x - centerX) / radiusX;
            var normalizedY = (y - centerY) / radiusY;
            return normalizedX * normalizedX
                + normalizedY * normalizedY
                <= 1f;
        }

        private static bool IsInsideEar(
            float x,
            float y,
            float centerX
        )
        {
            if (y < 48f || y > 62f)
            {
                return false;
            }

            var halfWidth = (62f - y) * 0.5f;
            return Mathf.Abs(x - centerX) <= halfWidth;
        }

        private void OnDestroy()
        {
            for (
                var index = _createdSprites.Count - 1;
                index >= 0;
                index--
            )
            {
                Release(_createdSprites[index]);
            }
            for (
                var index = _createdTextures.Count - 1;
                index >= 0;
                index--
            )
            {
                Release(_createdTextures[index]);
            }

            _createdSprites.Clear();
            _createdTextures.Clear();
        }

        private static void Release(UnityEngine.Object resource)
        {
            if (resource == null)
            {
                return;
            }

            if (Application.isPlaying)
            {
                Destroy(resource);
            }
            else
            {
                DestroyImmediate(resource);
            }
        }
    }
}
