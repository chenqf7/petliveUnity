import pytest

from pet_companion.identity.codex_provider import (
    IDENTITY_SHEET_PROMPT,
    CodexIdentityProvider,
)


class FakeImageGenerator:
    def __init__(self, result: bytes = b"generated-sheet") -> None:
        self.result = result
        self.calls: list[tuple[str, bytes | None, str | None]] = []

    async def generate(
        self,
        prompt: str,
        *,
        source: bytes | None = None,
        mime_type: str | None = None,
    ) -> bytes:
        self.calls.append((prompt, source, mime_type))
        return self.result


@pytest.mark.asyncio
async def test_provider_forwards_reference_and_prompt_to_image_generator() -> None:
    generator = FakeImageGenerator()
    provider = CodexIdentityProvider(generator)

    result = await provider.generate_sheet(b"source-image", "image/webp")

    assert result == b"generated-sheet"
    assert generator.calls == [(IDENTITY_SHEET_PROMPT, b"source-image", "image/webp")]


def test_identity_prompt_contains_all_accepted_sheet_constraints() -> None:
    prompt = IDENTITY_SHEET_PROMPT.lower()

    assert "one 21:9" in prompt
    assert "three equal panels" in prompt
    assert prompt.index("front") < prompt.index("three-quarter") < prompt.index("right-side")
    assert "one cat" in prompt
    assert "same cat" in prompt
    for constraint in ("scale", "pose", "lighting"):
        assert constraint in prompt
    for identity_anchor in ("eyes", "ears", "coat", "body", "collar", "anomalies"):
        assert identity_anchor in prompt
    for forbidden in (
        "no text",
        "border",
        "logo",
        "watermark",
        "props",
        "extra animals",
    ):
        assert forbidden in prompt
