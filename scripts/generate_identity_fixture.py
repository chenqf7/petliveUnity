import argparse
import asyncio
import os
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path

from pet_companion.codex.image_generator import CodexImageGenerator
from pet_companion.codex.runtime import create_codex_runtime
from pet_companion.settings import Settings

DEFAULT_OUTPUT = Path("tests/fixtures/identity/synthetic-cat-source.png")
FIXTURE_PROMPT = (
    "Generate exactly one photorealistic full-body studio image of one adult silver "
    "tabby cat. Identity anchors: white muzzle, chest, and front paws; a small warm "
    "orange patch above the left eye; emerald-green eyes; a nick in the right ear; "
    "brick-red collar and round cobalt-blue tag. Use a neutral standing pose and a "
    "plain warm-gray background. No text, border, logo, watermark, props, or extra animals."
)


def _raise_if_output_exists(output: Path) -> None:
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"identity fixture already exists: {output}")


async def generate_fixture(
    generator: CodexImageGenerator,
    output: Path,
) -> Path:
    _raise_if_output_exists(output)
    image_bytes = await generator.generate(FIXTURE_PROMPT)

    output.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(
            prefix=f".{output.name}-staging-",
            dir=output.parent,
        )
    )
    staging_file = staging_dir / output.name
    try:
        staging_file.write_bytes(image_bytes)
        _raise_if_output_exists(output)
        try:
            os.link(staging_file, output)
        except FileExistsError:
            _raise_if_output_exists(output)
            raise
        return output
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


async def _run_cli(output: Path) -> Path:
    _raise_if_output_exists(output)
    settings = Settings()
    runtime = create_codex_runtime(settings)
    generator = CodexImageGenerator(
        runtime,
        timeout_seconds=settings.codex_image_timeout_seconds,
    )
    try:
        await runtime.start()
        return await generate_fixture(generator, output)
    finally:
        await runtime.close()


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate a synthetic cat identity fixture")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = _parse_args(argv)
    try:
        output = asyncio.run(_run_cli(args.output))
    except (FileExistsError, ValueError) as error:
        raise SystemExit(str(error)) from None
    print(output)


if __name__ == "__main__":
    main()
