from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import warnings
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from pet_companion.identity.evidence import (
    EvidenceError,
    read_score_evidence,
)

DEFAULT_SOURCE_PATH = Path("tests/fixtures/identity/synthetic-cat-source.png")
DEFAULT_ARTIFACTS_PATH = Path("artifacts/identity-bakeoff")
DEFAULT_SCORES_PATH = Path("docs/validation/identity-scores.csv")
VIEW_NAMES = ("front", "three_quarter", "side")
MANIFEST_FIELDS = {
    "schema_version",
    "source_sha256",
    "sheet_sha256",
    "mime_type",
    "views",
}
VIEW_FIELDS = {"name", "file", "sha256", "width", "height"}
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MAXIMUM_IMAGE_PIXELS = 16 * 1024 * 1024


class GateFailure(EvidenceError):
    pass


def _read_file_bytes(path: Path, description: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise EvidenceError(f"cannot read {description} {path}: {error}") from error


def _require_sha256(value: object, run_id: str, field: str) -> str:
    if not isinstance(value, str) or SHA256_PATTERN.fullmatch(value) is None:
        raise EvidenceError(
            f"run {run_id}: {field} must be a SHA-256 hex digest"
        )
    return value


def _load_manifest(run_dir: Path) -> dict[str, object]:
    run_id = run_dir.name
    path = run_dir / "manifest.json"
    if not path.is_file():
        raise EvidenceError(f"run {run_id}: missing manifest.json")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeError as error:
        raise EvidenceError(
            f"run {run_id}: manifest.json must be valid UTF-8"
        ) from error
    except json.JSONDecodeError as error:
        raise EvidenceError(
            f"run {run_id}: manifest.json is invalid JSON: {error.msg}"
        ) from error
    except OSError as error:
        raise EvidenceError(
            f"run {run_id}: cannot read manifest.json: {error}"
        ) from error

    if not isinstance(value, dict):
        raise EvidenceError(f"run {run_id}: manifest.json must contain an object")
    if set(value) != MANIFEST_FIELDS:
        fields = ", ".join(sorted(MANIFEST_FIELDS))
        raise EvidenceError(
            f"run {run_id}: manifest fields must be exactly: {fields}"
        )
    return value


def _read_png_size(
    image_bytes: bytes,
    description: str,
) -> tuple[int, int]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter(
                "error",
                Image.DecompressionBombWarning,
            )
            with Image.open(BytesIO(image_bytes)) as opened:
                size = opened.size
                detected_format = opened.format
                if size[0] * size[1] > MAXIMUM_IMAGE_PIXELS:
                    raise EvidenceError(
                        f"{description} exceeds maximum pixel count "
                        f"of {MAXIMUM_IMAGE_PIXELS}"
                    )
                opened.verify()
            with Image.open(BytesIO(image_bytes)) as decoded:
                decoded.load()
    except EvidenceError:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as error:
        raise EvidenceError(
            f"{description} exceeds safe image limits"
        ) from error
    except (
        UnidentifiedImageError,
        IndexError,
        OSError,
        ValueError,
    ) as error:
        raise EvidenceError(f"{description} is not a readable image") from error
    if detected_format != "PNG":
        raise EvidenceError(
            f"{description} must be a PNG; detected "
            f"{detected_format or 'unknown format'}"
        )
    return size


def _validate_view(
    run_dir: Path,
    run_id: str,
    expected_name: str,
    value: object,
) -> None:
    if not isinstance(value, dict) or set(value) != VIEW_FIELDS:
        fields = ", ".join(sorted(VIEW_FIELDS))
        raise EvidenceError(
            f"run {run_id}: {expected_name} view fields must be exactly: {fields}"
        )

    file_name = f"{expected_name}.png"
    if value.get("name") != expected_name or value.get("file") != file_name:
        raise EvidenceError(
            f"run {run_id}: {expected_name} view must reference {file_name}"
        )
    expected_sha256 = _require_sha256(
        value.get("sha256"),
        run_id,
        f"{file_name} sha256",
    )
    width = value.get("width")
    height = value.get("height")
    if (
        not isinstance(width, int)
        or isinstance(width, bool)
        or width <= 0
        or not isinstance(height, int)
        or isinstance(height, bool)
        or height <= 0
    ):
        raise EvidenceError(
            f"run {run_id}: {file_name} width and height must be positive integers"
        )

    path = run_dir / file_name
    if not path.is_file():
        raise EvidenceError(f"run {run_id}: missing view file {file_name}")
    try:
        image_bytes = path.read_bytes()
    except OSError as error:
        raise EvidenceError(
            f"run {run_id}: cannot read view file {file_name}: {error}"
        ) from error

    actual_sha256 = hashlib.sha256(image_bytes).hexdigest()
    if actual_sha256 != expected_sha256:
        raise EvidenceError(
            f"run {run_id}: {file_name} sha256 does not match manifest"
        )
    actual_width, actual_height = _read_png_size(
        image_bytes,
        f"run {run_id}: {file_name}",
    )
    if (actual_width, actual_height) != (width, height):
        raise EvidenceError(
            f"run {run_id}: {file_name} dimensions "
            f"{actual_width}x{actual_height} do not match manifest "
            f"{width}x{height}"
        )


def _validate_run(run_dir: Path) -> str:
    run_id = run_dir.name
    manifest = _load_manifest(run_dir)
    if manifest.get("schema_version") != "1.0":
        raise EvidenceError(f"run {run_id}: schema_version must equal 1.0")
    if manifest.get("mime_type") != "image/png":
        raise EvidenceError(f"run {run_id}: mime_type must equal image/png")

    source_sha256 = _require_sha256(
        manifest.get("source_sha256"),
        run_id,
        "source_sha256",
    )
    _require_sha256(
        manifest.get("sheet_sha256"),
        run_id,
        "sheet_sha256",
    )

    views = manifest.get("views")
    if not isinstance(views, list) or [
        view.get("name") if isinstance(view, dict) else None for view in views
    ] != list(VIEW_NAMES):
        raise EvidenceError(
            f"run {run_id}: views must be exactly "
            "front, three_quarter, side"
        )
    for expected_name, view in zip(VIEW_NAMES, views, strict=True):
        _validate_view(run_dir, run_id, expected_name, view)
    return source_sha256


def _validate_artifacts(artifacts_path: Path) -> tuple[set[str], str]:
    try:
        run_dirs = sorted(
            (path for path in artifacts_path.iterdir() if path.is_dir()),
            key=lambda path: path.name,
        )
    except OSError as error:
        raise EvidenceError(
            f"cannot read artifact directory {artifacts_path}: {error}"
        ) from error

    if len(run_dirs) != 5:
        raise EvidenceError(
            "identity bake-off requires exactly 5 artifact runs; "
            f"found {len(run_dirs)}"
        )

    run_ids = {run_dir.name for run_dir in run_dirs}
    if len(run_ids) != len(run_dirs):
        raise EvidenceError("artifact run IDs must be unique")

    source_hashes = {
        run_dir.name: _validate_run(run_dir) for run_dir in run_dirs
    }
    if len(set(source_hashes.values())) != 1:
        details = ", ".join(
            f"{run_id}={source_hashes[run_id]}" for run_id in sorted(run_ids)
        )
        raise EvidenceError(
            "all 5 runs must use the same source_sha256; " + details
        )
    return run_ids, next(iter(source_hashes.values()))


def _format_run_id_mismatch(
    artifact_run_ids: set[str],
    score_run_ids: set[str],
) -> str:
    missing_from_csv = ", ".join(sorted(artifact_run_ids - score_run_ids))
    missing_from_artifacts = ", ".join(sorted(score_run_ids - artifact_run_ids))
    return (
        "run IDs differ: missing from CSV: "
        f"{missing_from_csv or 'none'}; missing from artifacts: "
        f"{missing_from_artifacts or 'none'}"
    )


def verify(
    source_path: Path,
    artifacts_path: Path,
    scores_path: Path,
) -> tuple[int, int, int, int, str]:
    artifact_run_ids, manifest_source_sha256 = _validate_artifacts(
        artifacts_path
    )
    source_bytes = _read_file_bytes(source_path, "source fixture")
    _read_png_size(source_bytes, f"source fixture {source_path}")
    fixture_source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    if fixture_source_sha256 != manifest_source_sha256:
        raise EvidenceError(
            "source fixture sha256 does not match manifest source_sha256 "
            + manifest_source_sha256
        )

    score_evidence = read_score_evidence(scores_path)
    if score_evidence.run_ids != artifact_run_ids:
        raise EvidenceError(
            _format_run_id_mismatch(
                artifact_run_ids,
                set(score_evidence.run_ids),
            )
        )
    if score_evidence.passes < 12:
        raise GateFailure(
            "machine-checkable identity evidence requires at least "
            "12 passing reviews; "
            f"found {score_evidence.passes} of "
            f"{score_evidence.row_count}"
        )
    return (
        len(artifact_run_ids),
        len(score_evidence.reviewers),
        score_evidence.row_count,
        score_evidence.passes,
        manifest_source_sha256,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Validate machine-checkable identity bake-off evidence; "
            "human-review provenance remains unverified"
        )
    )
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE_PATH)
    parser.add_argument(
        "--artifacts",
        type=Path,
        default=DEFAULT_ARTIFACTS_PATH,
    )
    parser.add_argument("--scores", type=Path, default=DEFAULT_SCORES_PATH)
    args = parser.parse_args(argv)

    try:
        run_count, reviewer_count, row_count, passes, source_sha256 = verify(
            args.source,
            args.artifacts,
            args.scores,
        )
    except GateFailure as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except EvidenceError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    print(
        f"machine_checkable_evidence=passed runs={run_count} "
        f"reviewers={reviewer_count} rows={row_count} passes={passes} "
        f"source_sha256={source_sha256} "
        "human_review_provenance=unverified"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
