"""Pure rendering primitives shared by review-packet creation and verification."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from io import BytesIO, StringIO
from typing import Final

from PIL import Image, ImageDraw, UnidentifiedImageError

from pet_companion.identity.evidence import FIELDS, SCORE_FIELDS, EvidenceError, score_row

PANEL_SIZE: Final = 384
HEADER_HEIGHT: Final = 48
CONTACT_SHEET_SIZE: Final = (1536, 432)
BLIND_LABELS: Final = tuple("ABCDE")
BLIND_FIELDS: Final = ("blind_id", *SCORE_FIELDS)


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


def _completed_review_rows(payload: bytes, description: str) -> dict[str, list[int]]:
    try:
        text = payload.decode("utf-8")
        with StringIO(text, newline="") as input_file:
            reader = csv.DictReader(input_file, strict=True)
            if tuple(reader.fieldnames or ()) != BLIND_FIELDS:
                raise EvidenceError("review CSV fields must be exactly: " + ",".join(BLIND_FIELDS))
            rows = list(reader)
    except EvidenceError:
        raise
    except (UnicodeError, csv.Error) as error:
        raise EvidenceError(f"{description} is not valid UTF-8 CSV") from error
    by_label: dict[str, list[int]] = {}
    for row_number, row in enumerate(rows, start=2):
        if None in row:
            raise EvidenceError(f"{description} row {row_number}: unexpected extra value")
        label = row.get("blind_id") or ""
        if label in by_label:
            raise EvidenceError(f"{description}: duplicate blind_id {label}")
        raw_scores = [row.get(field) for field in SCORE_FIELDS]
        if any(value not in {"0", "1", "2"} for value in raw_scores):
            raise EvidenceError(
                f"{description} row {row_number}: six integer scores in the range 0..2 are required"
            )
        scores = [int(value) for value in raw_scores if value is not None]
        score_row(scores)
        by_label[label] = scores
    if tuple(sorted(by_label)) != BLIND_LABELS or len(rows) != len(BLIND_LABELS):
        raise EvidenceError(f"{description} must score A through E exactly once")
    return by_label


def canonical_score_csv_bytes(
    blind_map: dict[str, str],
    reviews: Sequence[tuple[str, bytes]],
) -> bytes:
    """Normalize three immutable blind-review byte snapshots."""

    if tuple(blind_map) != BLIND_LABELS or len(set(blind_map.values())) != 5:
        raise EvidenceError("blind map must contain exactly A through E with distinct runs")
    if len(reviews) != 3 or len({reviewer for reviewer, _payload in reviews}) != 3:
        raise EvidenceError("exactly three distinct reviewer IDs are required")
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    for reviewer_id, payload in reviews:
        scores_by_label = _completed_review_rows(payload, f"review for {reviewer_id}")
        for label in BLIND_LABELS:
            scores = scores_by_label[label]
            computed = score_row(scores)
            writer.writerow(
                {
                    "run_id": blind_map[label],
                    "reviewer": reviewer_id,
                    **dict(zip(SCORE_FIELDS, scores, strict=True)),
                    "total": computed["total"],
                    "pass": str(computed["pass"]).lower(),
                }
            )
    return output.getvalue().encode("utf-8")


__all__ = ["CONTACT_SHEET_SIZE", "canonical_score_csv_bytes", "render_contact_sheet_bytes"]
