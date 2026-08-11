import argparse
import asyncio
import ctypes
import errno
import os
import shutil
import stat
import sys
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
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
_RENAME_EXCL = 0x00000004


def _raise_if_artifacts_exist(artifacts_dir: Path) -> None:
    if artifacts_dir.exists() or artifacts_dir.is_symlink():
        raise FileExistsError(f"identity artifact root already exists: {artifacts_dir}")


def _read_bounded_source(source_path: Path) -> bytes:
    descriptor: int | None = None
    try:
        try:
            descriptor = os.open(
                source_path,
                os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0),
            )
        except FileNotFoundError:
            raise FileNotFoundError(f"identity source does not exist: {source_path}") from None
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("identity source is not a readable PNG image")
        if opened.st_size > MAX_IMAGE_BYTES:
            raise ValueError("identity source exceeds maximum byte size")

        chunks: list[bytes] = []
        consumed = 0
        while consumed <= MAX_IMAGE_BYTES:
            chunk = os.read(
                descriptor,
                min(64 * 1024, MAX_IMAGE_BYTES + 1 - consumed),
            )
            if not chunk:
                break
            chunks.append(chunk)
            consumed += len(chunk)
        final = os.fstat(descriptor)
    except (FileNotFoundError, ValueError):
        raise
    except OSError as error:
        raise ValueError("identity source is not a readable PNG image") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)

    if consumed > MAX_IMAGE_BYTES or final.st_size > MAX_IMAGE_BYTES:
        raise ValueError("identity source exceeds maximum byte size")
    if (
        opened.st_dev != final.st_dev
        or opened.st_ino != final.st_ino
        or opened.st_mode != final.st_mode
        or opened.st_size != final.st_size
        or opened.st_mtime_ns != final.st_mtime_ns
        or opened.st_ctime_ns != final.st_ctime_ns
        or consumed != final.st_size
    ):
        raise ValueError("identity source changed while it was being read")
    return b"".join(chunks)


def _read_source_png(source_path: Path) -> bytes:
    source = _read_bounded_source(source_path)
    try:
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


def _raise_native_rename_error(error_number: int, target: Path) -> None:
    if error_number in {errno.EEXIST, errno.ENOTEMPTY}:
        raise FileExistsError(
            errno.EEXIST,
            os.strerror(errno.EEXIST),
            target,
        )
    raise OSError(error_number, os.strerror(error_number), target)


def _publish_directory_no_replace(source: Path, target: Path) -> None:
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        rename_exclusive = libc.renamex_np
        rename_exclusive.argtypes = (
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        rename_exclusive.restype = ctypes.c_int
        ctypes.set_errno(0)
        result = rename_exclusive(
            os.fsencode(source),
            os.fsencode(target),
            _RENAME_EXCL,
        )
        if result != 0:
            _raise_native_rename_error(ctypes.get_errno() or errno.EIO, target)
        return

    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            rename_no_replace = libc.renameat2
        except AttributeError as error:
            raise OSError(
                errno.ENOTSUP,
                "atomic no-replace directory publication is unavailable",
                target,
            ) from error
        rename_no_replace.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        rename_no_replace.restype = ctypes.c_int
        ctypes.set_errno(0)
        result = rename_no_replace(
            _AT_FDCWD,
            os.fsencode(source),
            _AT_FDCWD,
            os.fsencode(target),
            _RENAME_NOREPLACE,
        )
        if result != 0:
            _raise_native_rename_error(ctypes.get_errno() or errno.EIO, target)
        return

    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        move_no_replace = kernel32.MoveFileExW
        move_no_replace.argtypes = (
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_uint32,
        )
        move_no_replace.restype = ctypes.c_int
        ctypes.set_last_error(0)
        if not move_no_replace(str(source), str(target), 0):
            error_number = ctypes.get_last_error()
            if error_number in {80, 183}:
                raise FileExistsError(
                    errno.EEXIST,
                    os.strerror(errno.EEXIST),
                    target,
                )
            raise ctypes.WinError(error_number)
        return

    raise OSError(
        errno.ENOTSUP,
        "atomic no-replace directory publication is unavailable",
        target,
    )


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
        _publish_directory_no_replace(staging_dir, artifacts_dir)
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
