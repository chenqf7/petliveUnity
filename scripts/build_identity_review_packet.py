"""Build a private blind-review packet from verified identity artifacts."""

from __future__ import annotations

import argparse
import csv
import ctypes
import errno
import json
import os
import random
import secrets
import shutil
import stat
import sys
import tempfile
from collections.abc import Sequence
from io import BytesIO, StringIO
from pathlib import Path

from PIL import Image, ImageDraw, UnidentifiedImageError

from pet_companion.identity.artifact_evidence import verify_identity_artifacts
from pet_companion.identity.evidence import SCORE_FIELDS, EvidenceError

LABELS = tuple("ABCDE")
BLIND_FIELDS = ("blind_id", *SCORE_FIELDS)
VIEW_NAMES = ("front", "three_quarter", "side")
PANEL_SIZE = 384
HEADER_HEIGHT = 48
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
_RENAME_EXCL = 0x00000004


def _raise_if_output_exists(output_dir: Path) -> None:
    try:
        output_dir.lstat()
    except FileNotFoundError:
        return
    raise FileExistsError(f"identity review packet already exists: {output_dir}")


def _prepare_safe_parent(output_dir: Path) -> None:
    if output_dir.name in {"", ".", ".."}:
        raise ValueError("identity review packet output is unsafe")
    try:
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        parent_metadata = output_dir.parent.lstat()
        if stat.S_ISLNK(parent_metadata.st_mode):
            raise ValueError("output parent must not use symlinks")
        if not stat.S_ISDIR(parent_metadata.st_mode):
            raise ValueError("output parent must be a directory")
        if output_dir.parent.resolve(strict=True) != Path(os.path.abspath(output_dir.parent)):
            raise ValueError("output parent must not use symlinks")
    except (FileExistsError, ValueError):
        raise
    except RuntimeError as error:
        raise ValueError("identity review packet output is unsafe") from error
    except OSError as error:
        raise ValueError("identity review packet output is unsafe") from error


def _raise_native_rename_error(error_number: int, target: Path) -> None:
    if error_number in {errno.EEXIST, errno.ENOTEMPTY}:
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), target)
    raise OSError(error_number, os.strerror(error_number), target)


def _publish_directory_no_replace(source: Path, target: Path) -> None:
    """Atomically rename one complete directory without replacing a competitor."""

    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        rename_exclusive = libc.renamex_np
        rename_exclusive.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        rename_exclusive.restype = ctypes.c_int
        ctypes.set_errno(0)
        if rename_exclusive(os.fsencode(source), os.fsencode(target), _RENAME_EXCL) != 0:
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
        if (
            rename_no_replace(
                _AT_FDCWD,
                os.fsencode(source),
                _AT_FDCWD,
                os.fsencode(target),
                _RENAME_NOREPLACE,
            )
            != 0
        ):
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
                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), target)
            raise ctypes.WinError(error_number)
        return

    raise OSError(
        errno.ENOTSUP,
        "atomic no-replace directory publication is unavailable",
        target,
    )


def _read_png(path: Path) -> Image.Image:
    try:
        image_bytes = path.read_bytes()
        with Image.open(BytesIO(image_bytes)) as opened:
            if opened.format != "PNG":
                raise EvidenceError("review packet inputs must be PNG images")
            opened.load()
            return opened.convert("RGB")
    except EvidenceError:
        raise
    except (OSError, UnidentifiedImageError, ValueError) as error:
        raise EvidenceError("review packet input is not a readable PNG image") from error


def _render_contact_sheet(source_path: Path, run_dir: Path, blind_label: str) -> Image.Image:
    paths = (source_path, *(run_dir / f"{name}.png" for name in VIEW_NAMES))
    sheet = Image.new(
        "RGB",
        (PANEL_SIZE * len(paths), HEADER_HEIGHT + PANEL_SIZE),
        color="white",
    )
    draw = ImageDraw.Draw(sheet)
    draw.text((16, 16), f"Candidate {blind_label}", fill="black")
    for index, path in enumerate(paths):
        with _read_png(path) as image:
            image.thumbnail((PANEL_SIZE, PANEL_SIZE), Image.Resampling.LANCZOS)
            left = index * PANEL_SIZE + (PANEL_SIZE - image.width) // 2
            top = HEADER_HEIGHT + (PANEL_SIZE - image.height) // 2
            sheet.paste(image, (left, top))
    return sheet


def _write_private_bytes(path: Path, payload: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.chmod(path, 0o600)


def _blank_template_bytes() -> bytes:
    output = StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(BLIND_FIELDS)
    for label in LABELS:
        writer.writerow((label, *("" for _ in SCORE_FIELDS)))
    return output.getvalue().encode("utf-8")


def _write_sheet(path: Path, sheet: Image.Image) -> None:
    output = BytesIO()
    sheet.save(output, format="PNG", optimize=True)
    _write_private_bytes(path, output.getvalue())


def build_review_packet(
    source_path: Path,
    artifacts_path: Path,
    output_dir: Path,
    seed: str,
) -> Path:
    """Build and atomically publish a five-candidate blind review packet."""

    if not isinstance(seed, str) or not seed:
        raise ValueError("review packet seed must be a non-empty string")
    evidence = verify_identity_artifacts(source_path, artifacts_path)
    _raise_if_output_exists(output_dir)
    _prepare_safe_parent(output_dir)
    _raise_if_output_exists(output_dir)

    shuffled = list(evidence.run_ids)
    random.Random(seed).shuffle(shuffled)
    blind_map = dict(zip(LABELS, shuffled, strict=True))
    staging_dir: Path | None = None
    try:
        staging_dir = Path(
            tempfile.mkdtemp(prefix=f".{output_dir.name}-staging-", dir=output_dir.parent)
        )
        os.chmod(staging_dir, 0o700)
        for label, run_id in blind_map.items():
            with _render_contact_sheet(source_path, artifacts_path / run_id, label) as sheet:
                _write_sheet(staging_dir / f"candidate-{label}.png", sheet)

        map_bytes = (json.dumps(blind_map, separators=(",", ":")) + "\n").encode("utf-8")
        _write_private_bytes(staging_dir / "blind-map.json", map_bytes)
        template_bytes = _blank_template_bytes()
        for reviewer_number in range(1, 4):
            _write_private_bytes(staging_dir / f"reviewer-{reviewer_number}.csv", template_bytes)

        _raise_if_output_exists(output_dir)
        _publish_directory_no_replace(staging_dir, output_dir)
        return output_dir
    finally:
        if staging_dir is not None and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a blind identity review packet")
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    seed = args.seed if args.seed is not None else secrets.token_hex(32)
    try:
        build_review_packet(args.source, args.artifacts, args.output, seed)
    except (EvidenceError, FileExistsError, OSError, ValueError) as error:
        print(f"review_packet=failed reason={error}", file=sys.stderr)
        return 2
    print("review_packet=created candidates=5 templates=3 human_review_provenance=not_collected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
