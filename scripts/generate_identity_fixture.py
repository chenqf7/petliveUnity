from pathlib import Path

from google import genai
from google.genai import types

from pet_companion.settings import Settings

FIXTURE_PROMPT = (
    "Generate one photorealistic full-body studio photo of an adult silver tabby cat. "
    "Identity anchors: white muzzle, chest and front paws; a small warm orange patch above "
    "the left eye; emerald-green eyes; a nick in the right ear; brick-red collar and round "
    "cobalt-blue tag. Neutral standing pose, warm-gray background, no text or watermark."
)


def _first_image(response: object) -> bytes | None:
    for candidate in getattr(response, "candidates", None) or []:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            inline_data = getattr(part, "inline_data", None)
            data = getattr(inline_data, "data", None)
            mime_type = getattr(inline_data, "mime_type", "")
            if data and isinstance(mime_type, str) and mime_type.startswith("image/"):
                return bytes(data)
    return None


def main() -> None:
    settings = Settings()
    api_key = settings.google_api_key.get_secret_value()
    if not api_key.strip():
        raise SystemExit("Set GOOGLE_API_KEY before generating the synthetic fixture")

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=settings.identity_model,
        contents=FIXTURE_PROMPT,
        config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
    )
    image_bytes = _first_image(response)
    if image_bytes is None:
        raise SystemExit("Fixture generation returned no image")

    output = Path("tests/fixtures/identity/synthetic-cat-source.png")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(image_bytes)
    print(output)


if __name__ == "__main__":
    main()
