import hashlib
import json
import shutil
import tempfile
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from pet_companion.identity.provider import IdentityProvider

VIEW_NAMES = ("front", "three_quarter", "side")


def _raise_if_output_exists(output_dir: Path) -> None:
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"identity output directory already exists: {output_dir}")


def _split_sheet(sheet_bytes: bytes) -> list[tuple[str, bytes, int, int]]:
    try:
        with Image.open(BytesIO(sheet_bytes)) as opened, opened.convert("RGBA") as sheet:
            if sheet.width < len(VIEW_NAMES):
                raise ValueError("identity sheet must be at least three pixels wide")

            boundaries = tuple(
                index * sheet.width // len(VIEW_NAMES) for index in range(len(VIEW_NAMES) + 1)
            )
            panels: list[tuple[str, bytes, int, int]] = []
            for index, name in enumerate(VIEW_NAMES):
                box = (
                    boundaries[index],
                    0,
                    boundaries[index + 1],
                    sheet.height,
                )
                with sheet.crop(box) as panel:
                    output = BytesIO()
                    panel.save(output, format="PNG")
                    panels.append((name, output.getvalue(), panel.width, panel.height))
    except (UnidentifiedImageError, OSError) as error:
        raise ValueError("identity provider returned invalid image") from error

    return panels


async def generate_avatar_views(
    source: bytes,
    mime_type: str,
    provider: IdentityProvider,
    output_dir: Path,
) -> dict[str, object]:
    _raise_if_output_exists(output_dir)
    sheet_bytes = await provider.generate_sheet(source, mime_type)
    panels = _split_sheet(sheet_bytes)

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(
            prefix=f".{output_dir.name}-staging-",
            dir=output_dir.parent,
        )
    )
    try:
        views: list[dict[str, object]] = []
        for name, panel_bytes, width, height in panels:
            file_name = f"{name}.png"
            path = staging_dir / file_name
            path.write_bytes(panel_bytes)
            written_bytes = path.read_bytes()
            views.append(
                {
                    "name": name,
                    "file": file_name,
                    "sha256": hashlib.sha256(written_bytes).hexdigest(),
                    "width": width,
                    "height": height,
                }
            )

        manifest: dict[str, object] = {
            "schema_version": "1.0",
            "source_sha256": hashlib.sha256(source).hexdigest(),
            "sheet_sha256": hashlib.sha256(sheet_bytes).hexdigest(),
            "mime_type": mime_type,
            "views": views,
        }
        manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        (staging_dir / "manifest.json").write_text(
            manifest_text,
            encoding="utf-8",
        )
        _raise_if_output_exists(output_dir)
        staging_dir.rename(output_dir)
        return manifest
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
