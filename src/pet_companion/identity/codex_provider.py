from pet_companion.codex.image_generator import CodexImageGenerator

IDENTITY_SHEET_PROMPT = (
    "Create exactly one 21:9 landscape identity sheet with three equal panels in this "
    "left-to-right order: front, three-quarter, and right-side. Show exactly one cat—the "
    "same cat—in every panel with common scale, neutral standing pose, and consistent "
    "lighting. "
    "Preserve the reference cat's eyes, ears, coat markings, body proportions, collar, "
    "and any anomalies or unusual identity features. Use a premium realistic 2.5D "
    "game-character style on a plain warm-neutral background. No text, border, logo, "
    "watermark, props, or extra animals."
)


class CodexIdentityProvider:
    def __init__(self, image_generator: CodexImageGenerator) -> None:
        self._image_generator = image_generator

    async def generate_sheet(
        self,
        source: bytes,
        mime_type: str,
    ) -> bytes:
        return await self._image_generator.generate(
            IDENTITY_SHEET_PROMPT,
            source=source,
            mime_type=mime_type,
        )
