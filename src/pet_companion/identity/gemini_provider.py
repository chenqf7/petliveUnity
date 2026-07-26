from google import genai
from google.genai import types

IDENTITY_SHEET_PROMPT = (
    "Create exactly one landscape identity sheet with three equal panels and no borders. "
    "Show the same cat full-body in neutral standing pose: front view, three-quarter view, "
    "and right-side profile. Preserve coat markings, eye color, ear shape, body proportions, "
    "collar, and unusual identity features from the reference. Use a premium realistic 2.5D "
    "game-character style, plain warm-neutral background, consistent scale and lighting. "
    "No text, labels, logos, watermark, props, or extra animals."
)


class GeminiIdentityProvider:
    def __init__(self, api_key: str, model: str):
        if not api_key.strip():
            raise ValueError("GOOGLE_API_KEY is required for live identity generation")
        self._client = genai.Client(api_key=api_key)
        self._model = model

    def generate_sheet(self, source: bytes, mime_type: str) -> bytes:
        response = self._client.models.generate_content(
            model=self._model,
            contents=[
                types.Part.from_bytes(data=source, mime_type=mime_type),
                IDENTITY_SHEET_PROMPT,
            ],
            config=types.GenerateContentConfig(
                response_modalities=["IMAGE"],
                image_config=types.ImageConfig(
                    aspect_ratio="21:9",
                    image_size="1K",
                ),
            ),
        )
        for candidate in getattr(response, "candidates", None) or []:
            content = getattr(candidate, "content", None)
            for part in getattr(content, "parts", None) or []:
                inline_data = getattr(part, "inline_data", None)
                data = getattr(inline_data, "data", None)
                mime_type = getattr(inline_data, "mime_type", "")
                if data and isinstance(mime_type, str) and mime_type.startswith("image/"):
                    return bytes(data)
        raise ValueError("identity provider returned no image")
