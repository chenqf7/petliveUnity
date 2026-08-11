import argparse
import asyncio
import shutil
import tempfile
import warnings
from collections.abc import Sequence
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from pet_companion.codex.image_generator import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    CodexImageGenerator,
)
from pet_companion.codex.runtime import create_codex_runtime
from pet_companion.identity.codex_provider import CodexIdentityProvider
from pet_companion.identity.pipeline import generate_avatar_views
from pet_companion.identity.provider import IdentityProvider
from pet_companion.settings import Settings

DEFAULT_SOURCE = Path("tests/fixtures/identity/synthetic-cat-source.png")
DEFAULT_ARTIFACTS = Path("artifacts/identity-bakeoff")
RUN_COUNT = 5


def _raise_if_artifacts_exist(artifacts_dir: Path) -> None:
    if artifacts_dir.exists() or artifacts_dir.is_symlink():
        raise FileExistsError(f"identity artifact root already exists: {artifacts_dir}")


def _read_source_png(source_path: Path) -> bytes:
    if not source_path.exists() or not source_path.is_file():
        raise FileNotFoundError(f"identity source does not exist: {source_path}")
    if source_path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("identity source exceeds maximum byte size")
    try:
        source = source_path.read_bytes()
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(source)) as opened:
                if opened.format != "PNG":
                    raise ValueError("identity source must be a PNG image")
                if opened.width * opened.height > MAX_IMAGE_PIXELS:
                    raise ValueError("identity source exceeds maximum pixel count")
                opened.verify()
            with Image.open(BytesIO(source)) as reopened:
                if reopened.format != "PNG":
                    raise ValueError("identity source must be a PNG image")
                if reopened.width * reopened.height > MAX_IMAGE_PIXELS:
                    raise ValueError("identity source exceeds maximum pixel count")
                reopened.load()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise ValueError("identity source exceeds safe image limits") from error
    except (UnidentifiedImageError, OSError) as error:
        raise ValueError("identity source is not a readable PNG image") from error
    if not source:
        raise ValueError("identity source is not a readable PNG image")
    return source


async def run_bakeoff(
    *,
    provider: IdentityProvider,
    source_path: Path,
    artifacts_dir: Path,
) -> tuple[Path, ...]:
    _raise_if_artifacts_exist(artifacts_dir)
    source = _read_source_png(source_path)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")

    artifacts_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(
            prefix=f".{artifacts_dir.name}-staging-",
            dir=artifacts_dir.parent,
        )
    )
    try:
        run_names = tuple(f"{run_id}-{index:02d}" for index in range(1, RUN_COUNT + 1))
        for name in run_names:
            await generate_avatar_views(
                source=source,
                mime_type="image/png",
                provider=provider,
                output_dir=staging_dir / name,
            )
        _raise_if_artifacts_exist(artifacts_dir)
        staging_dir.rename(artifacts_dir)
        return tuple(artifacts_dir / name for name in run_names)
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir)


async def _run_cli(source_path: Path, artifacts_dir: Path) -> tuple[Path, ...]:
    _read_source_png(source_path)
    _raise_if_artifacts_exist(artifacts_dir)
    settings = Settings()
    runtime = create_codex_runtime(settings)
    generator = CodexImageGenerator(
        runtime,
        timeout_seconds=settings.codex_image_timeout_seconds,
    )
    provider = CodexIdentityProvider(generator)
    try:
        await runtime.start()
        return await run_bakeoff(
            provider=provider,
            source_path=source_path,
            artifacts_dir=artifacts_dir,
        )
    finally:
        await runtime.close()


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate five identity bake-off runs")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--artifacts", type=Path, default=DEFAULT_ARTIFACTS)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = _parse_args(argv)
    try:
        run_dirs = asyncio.run(_run_cli(args.source, args.artifacts))
    except (FileNotFoundError, FileExistsError, ValueError) as error:
        raise SystemExit(str(error)) from None
    for run_dir in run_dirs:
        print(run_dir / "manifest.json")


if __name__ == "__main__":
    main()
