"""Pure rendering primitives shared by review-packet creation and verification."""

from __future__ import annotations

from io import BytesIO
from typing import Final

from PIL import Image, ImageDraw, UnidentifiedImageError

from pet_companion.identity.evidence import EvidenceError

PANEL_SIZE: Final = 384
HEADER_HEIGHT: Final = 48
CONTACT_SHEET_SIZE: Final = (1536, 432)


def _decode_rgb_png(payload: bytes) -> Image.Image:
    try:
        with Image.open(BytesIO(payload)) as opened:
            if opened.format != "PNG" or dict(opened.info):
                raise EvidenceError("review packet inputs must be metadata-free PNG images")
            opened.load()
            return opened.convert("RGB")
    except EvidenceError:
        raise
    except (OSError, UnidentifiedImageError, ValueError) as error:
        raise EvidenceError("review packet input is not a readable PNG image") from error


def render_contact_sheet_bytes(
    source: bytes,
    views: tuple[bytes, bytes, bytes],
    blind_label: str,
) -> bytes:
    """Render the canonical metadata-free 1536x432 blind contact sheet."""

    if blind_label not in "ABCDE" or len(blind_label) != 1:
        raise EvidenceError("blind contact sheet label is invalid")
    sheet = Image.new("RGB", CONTACT_SHEET_SIZE, color="white")
    draw = ImageDraw.Draw(sheet)
    draw.text((16, 16), f"Candidate {blind_label}", fill="black")
    for index, payload in enumerate((source, *views)):
        with _decode_rgb_png(payload) as image:
            image.thumbnail((PANEL_SIZE, PANEL_SIZE), Image.Resampling.LANCZOS)
            left = index * PANEL_SIZE + (PANEL_SIZE - image.width) // 2
            top = HEADER_HEIGHT + (PANEL_SIZE - image.height) // 2
            sheet.paste(image, (left, top))
    output = BytesIO()
    sheet.save(output, format="PNG", optimize=True)
    return output.getvalue()


__all__ = ["CONTACT_SHEET_SIZE", "render_contact_sheet_bytes"]
