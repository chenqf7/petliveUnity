import hashlib
import json
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from pet_companion.identity.pipeline import _split_sheet, generate_avatar_views

PANEL_COLORS = ((210, 30, 20), (20, 190, 40), (30, 60, 220))


def _source_png() -> bytes:
    with Image.new("RGB", (3, 2), color=(100, 100, 100)) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _sheet_png(width: int = 12, height: int = 4) -> bytes:
    with Image.new("RGB", (width, height), color=PANEL_COLORS[0]) as image:
        if width % 3 == 0:
            panel_width = width // 3
            for index, color in enumerate(PANEL_COLORS):
                image.paste(
                    color,
                    (index * panel_width, 0, (index + 1) * panel_width, height),
                )
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _striped_sheet_png(width: int, height: int = 3) -> bytes:
    with Image.new("RGBA", (width, height)) as image:
        image.putdata(
            [
                (column % 256, (column // 256) % 256, row, 255)
                for row in range(height)
                for column in range(width)
            ]
        )
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


class FakeIdentityProvider:
    def __init__(self, sheet: bytes | None = None):
        self.sheet = sheet if sheet is not None else _sheet_png()
        self.calls: list[tuple[bytes, str]] = []

    async def generate_sheet(self, source: bytes, mime_type: str) -> bytes:
        self.calls.append((source, mime_type))
        return self.sheet


async def _generate(
    tmp_path: Path,
    *,
    provider: FakeIdentityProvider | None = None,
) -> tuple[dict[str, object], FakeIdentityProvider, Path, bytes]:
    source = _source_png()
    selected_provider = provider or FakeIdentityProvider()
    output_dir = tmp_path / "avatar"
    manifest = await generate_avatar_views(
        source=source,
        mime_type="image/png",
        provider=selected_provider,
        output_dir=output_dir,
    )
    return manifest, selected_provider, output_dir, source


@pytest.mark.asyncio
async def test_pipeline_forwards_source_and_mime_and_records_provenance(
    tmp_path: Path,
) -> None:
    manifest, provider, _, source = await _generate(tmp_path)

    assert provider.calls == [(source, "image/png")]
    assert manifest["source_sha256"] == hashlib.sha256(source).hexdigest()
    assert manifest["sheet_sha256"] == hashlib.sha256(provider.sheet).hexdigest()
    assert manifest["mime_type"] == "image/png"


@pytest.mark.asyncio
async def test_pipeline_splits_three_ordered_equal_views(tmp_path: Path) -> None:
    manifest, _, output_dir, _ = await _generate(tmp_path)

    views = manifest["views"]
    assert isinstance(views, list)
    assert [view["name"] for view in views] == ["front", "three_quarter", "side"]
    assert [(view["width"], view["height"]) for view in views] == [(4, 4)] * 3
    for view, expected_color in zip(views, PANEL_COLORS, strict=True):
        with Image.open(output_dir / view["file"]) as image:
            assert image.size == (4, 4)
            with image.convert("RGBA") as rgba:
                assert rgba.getpixel((2, 2)) == (*expected_color, 255)


@pytest.mark.parametrize(
    ("width", "expected_widths"),
    [
        (6, (2, 2, 2)),
        (7, (2, 2, 3)),
        (8, (2, 3, 3)),
        (1915, (638, 638, 639)),
    ],
    ids=["mod-0", "mod-1", "mod-2", "observed-image2-width"],
)
def test_split_sheet_preserves_every_pixel_in_order(
    width: int,
    expected_widths: tuple[int, int, int],
) -> None:
    height = 3
    sheet_bytes = _striped_sheet_png(width, height)

    panels = _split_sheet(sheet_bytes)

    assert [name for name, *_ in panels] == ["front", "three_quarter", "side"]
    widths = tuple(panel_width for _, _, panel_width, _ in panels)
    assert widths == expected_widths
    assert sum(widths) == width
    assert max(widths) - min(widths) <= 1
    assert [panel_height for _, _, _, panel_height in panels] == [height] * 3

    with (
        Image.open(BytesIO(sheet_bytes)) as source,
        Image.new("RGBA", (width, height)) as reconstructed,
    ):
        expected_pixels = source.convert("RGBA").tobytes()
        left = 0
        for _, panel_bytes, panel_width, panel_height in panels:
            with Image.open(BytesIO(panel_bytes)) as panel:
                assert panel.size == (panel_width, panel_height)
                with panel.convert("RGBA") as rgba:
                    reconstructed.paste(rgba, (left, 0))
            left += panel_width

        assert left == width
        assert reconstructed.tobytes() == expected_pixels


@pytest.mark.asyncio
async def test_manifest_on_disk_matches_return_value_and_view_hashes(
    tmp_path: Path,
) -> None:
    manifest, _, output_dir, _ = await _generate(tmp_path)

    persisted = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    assert persisted == manifest
    views = manifest["views"]
    assert isinstance(views, list)
    for view in views:
        image_bytes = (output_dir / view["file"]).read_bytes()
        assert view["sha256"] == hashlib.sha256(image_bytes).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize("width", [1, 2])
async def test_too_narrow_sheet_fails_before_writing_outputs(
    tmp_path: Path,
    width: int,
) -> None:
    output_dir = tmp_path / "avatar"

    with pytest.raises(
        ValueError,
        match="^identity sheet must be at least three pixels wide$",
    ):
        await generate_avatar_views(
            source=_source_png(),
            mime_type="image/png",
            provider=FakeIdentityProvider(_sheet_png(width=width)),
            output_dir=output_dir,
        )

    assert not output_dir.exists() or list(output_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_invalid_sheet_fails_before_writing_outputs(tmp_path: Path) -> None:
    output_dir = tmp_path / "avatar"

    with pytest.raises(
        ValueError,
        match="^identity provider returned invalid image$",
    ):
        await generate_avatar_views(
            source=_source_png(),
            mime_type="image/png",
            provider=FakeIdentityProvider(b"not an image"),
            output_dir=output_dir,
        )

    assert not output_dir.exists() or list(output_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_write_failure_leaves_no_bundle_or_staging_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "avatar"
    original_write_bytes = Path.write_bytes

    def fail_on_second_panel(path: Path, data: bytes) -> int:
        if path.name == "three_quarter.png":
            raise OSError("simulated disk failure")
        return original_write_bytes(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail_on_second_panel)

    with pytest.raises(OSError, match="^simulated disk failure$"):
        await generate_avatar_views(
            source=_source_png(),
            mime_type="image/png",
            provider=FakeIdentityProvider(),
            output_dir=output_dir,
        )

    assert not output_dir.exists()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_existing_bundle_is_not_overwritten_or_sent_to_provider(
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "avatar"
    output_dir.mkdir()
    sentinel = output_dir / "keep.txt"
    sentinel.write_text("existing bundle", encoding="utf-8")
    provider = FakeIdentityProvider()

    with pytest.raises(
        FileExistsError,
        match=r"^identity output directory already exists: .+/avatar$",
    ):
        await generate_avatar_views(
            source=_source_png(),
            mime_type="image/png",
            provider=provider,
            output_dir=output_dir,
        )

    assert provider.calls == []
    assert sentinel.read_text(encoding="utf-8") == "existing bundle"
    assert list(output_dir.iterdir()) == [sentinel]
