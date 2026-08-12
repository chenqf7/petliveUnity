"""Strict verification for generated identity artifacts without human scores."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import warnings
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from pet_companion.identity.evidence import EvidenceError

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


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise EvidenceError("identity manifest contains a duplicate field")
        value[key] = item
    return value


def _reject_constant(_value: str) -> object:
    raise EvidenceError("identity manifest contains a non-finite number")


@dataclass(frozen=True)
class ArtifactEvidence:
    """Verified identity artifact facts from one complete bake-off."""

    run_ids: tuple[str, ...]
    source_sha256: str
    view_count: int


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(path))


def _require_safe_path(
    path: Path,
    description: str,
    *,
    directory: bool,
    missing_message: str,
    expected_parent: Path | None = None,
) -> Path:
    try:
        metadata = path.lstat()
    except FileNotFoundError as error:
        raise EvidenceError(missing_message) from error
    except OSError as error:
        raise EvidenceError(f"cannot inspect {description}: {error}") from error

    if stat.S_ISLNK(metadata.st_mode):
        raise EvidenceError(f"{description} must not be a symlink")
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(metadata.st_mode):
        kind = "directory" if directory else "regular file"
        raise EvidenceError(f"{description} must be a {kind}")

    try:
        resolved_parent = path.parent.resolve(strict=True)
    except OSError as error:
        raise EvidenceError(f"cannot resolve {description} parent: {error}") from error
    if resolved_parent != _absolute(path.parent):
        raise EvidenceError(f"{description} parent must not use symlinks")
    if expected_parent is not None and resolved_parent != expected_parent:
        raise EvidenceError(f"{description} has an unsafe resolved parent")

    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise EvidenceError(f"cannot resolve {description}: {error}") from error
    if resolved.parent != resolved_parent or resolved.name != path.name:
        raise EvidenceError(f"{description} has an unsafe resolved path")
    return resolved


def _read_file_bytes(path: Path, description: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise EvidenceError(f"cannot read {description} {path}: {error}") from error


def _require_sha256(value: object, run_id: str, field: str) -> str:
    if not isinstance(value, str) or SHA256_PATTERN.fullmatch(value) is None:
        raise EvidenceError(f"run {run_id}: {field} must be a SHA-256 hex digest")
    return value


def _load_manifest(run_dir: Path, resolved_run_dir: Path) -> dict[str, object]:
    run_id = run_dir.name
    path = run_dir / "manifest.json"
    _require_safe_path(
        path,
        f"run {run_id}: manifest.json",
        directory=False,
        missing_message=f"run {run_id}: missing manifest.json",
        expected_parent=resolved_run_dir,
    )
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=_reject_constant,
        )
    except EvidenceError:
        raise
    except UnicodeError as error:
        raise EvidenceError(f"run {run_id}: manifest.json must be valid UTF-8") from error
    except json.JSONDecodeError as error:
        raise EvidenceError(f"run {run_id}: manifest.json is invalid JSON: {error.msg}") from error
    except (ValueError, RecursionError) as error:
        raise EvidenceError(f"run {run_id}: manifest.json exceeds JSON parser limits") from error
    except OSError as error:
        raise EvidenceError(f"run {run_id}: cannot read manifest.json: {error}") from error

    if not isinstance(value, dict):
        raise EvidenceError(f"run {run_id}: manifest.json must contain an object")
    if set(value) != MANIFEST_FIELDS:
        fields = ", ".join(sorted(MANIFEST_FIELDS))
        raise EvidenceError(f"run {run_id}: manifest fields must be exactly: {fields}")
    return value


def _read_png_size(image_bytes: bytes, description: str) -> tuple[int, int]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(image_bytes)) as opened:
                size = opened.size
                detected_format = opened.format
                if size[0] * size[1] > MAXIMUM_IMAGE_PIXELS:
                    raise EvidenceError(
                        f"{description} exceeds maximum pixel count of {MAXIMUM_IMAGE_PIXELS}"
                    )
                opened.verify()
            with Image.open(BytesIO(image_bytes)) as decoded:
                decoded.load()
    except EvidenceError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise EvidenceError(f"{description} exceeds safe image limits") from error
    except (UnidentifiedImageError, IndexError, OSError, ValueError) as error:
        raise EvidenceError(f"{description} is not a readable image") from error
    if detected_format != "PNG":
        raise EvidenceError(
            f"{description} must be a PNG; detected {detected_format or 'unknown format'}"
        )
    return size


def _validate_view(
    run_dir: Path,
    resolved_run_dir: Path,
    run_id: str,
    expected_name: str,
    value: object,
) -> None:
    if not isinstance(value, dict) or set(value) != VIEW_FIELDS:
        fields = ", ".join(sorted(VIEW_FIELDS))
        raise EvidenceError(f"run {run_id}: {expected_name} view fields must be exactly: {fields}")

    file_name = f"{expected_name}.png"
    if value.get("name") != expected_name or value.get("file") != file_name:
        raise EvidenceError(f"run {run_id}: {expected_name} view must reference {file_name}")
    expected_sha256 = _require_sha256(value.get("sha256"), run_id, f"{file_name} sha256")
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
        raise EvidenceError(f"run {run_id}: {file_name} width and height must be positive integers")

    path = run_dir / file_name
    _require_safe_path(
        path,
        f"run {run_id}: {file_name}",
        directory=False,
        missing_message=f"run {run_id}: missing view file {file_name}",
        expected_parent=resolved_run_dir,
    )
    try:
        image_bytes = path.read_bytes()
    except OSError as error:
        raise EvidenceError(f"run {run_id}: cannot read view file {file_name}: {error}") from error

    actual_sha256 = hashlib.sha256(image_bytes).hexdigest()
    if actual_sha256 != expected_sha256:
        raise EvidenceError(f"run {run_id}: {file_name} sha256 does not match manifest")
    actual_width, actual_height = _read_png_size(image_bytes, f"run {run_id}: {file_name}")
    if (actual_width, actual_height) != (width, height):
        raise EvidenceError(
            f"run {run_id}: {file_name} dimensions "
            f"{actual_width}x{actual_height} do not match manifest "
            f"{width}x{height}"
        )


def _validate_run(run_dir: Path, resolved_artifacts: Path) -> str:
    run_id = run_dir.name
    resolved_run_dir = _require_safe_path(
        run_dir,
        f"run {run_id} directory",
        directory=True,
        missing_message=f"run {run_id}: missing run directory",
        expected_parent=resolved_artifacts,
    )
    manifest = _load_manifest(run_dir, resolved_run_dir)
    if manifest.get("schema_version") != "1.0":
        raise EvidenceError(f"run {run_id}: schema_version must equal 1.0")
    if manifest.get("mime_type") != "image/png":
        raise EvidenceError(f"run {run_id}: mime_type must equal image/png")

    source_sha256 = _require_sha256(manifest.get("source_sha256"), run_id, "source_sha256")
    _require_sha256(manifest.get("sheet_sha256"), run_id, "sheet_sha256")

    views = manifest.get("views")
    if not isinstance(views, list) or [
        view.get("name") if isinstance(view, dict) else None for view in views
    ] != list(VIEW_NAMES):
        raise EvidenceError(f"run {run_id}: views must be exactly front, three_quarter, side")
    for expected_name, view in zip(VIEW_NAMES, views, strict=True):
        _validate_view(run_dir, resolved_run_dir, run_id, expected_name, view)
    return source_sha256


def verify_identity_artifacts(
    source_path: Path,
    artifacts_path: Path,
    *,
    expected_runs: int = 5,
) -> ArtifactEvidence:
    """Verify image manifests and source binding without evaluating Gate 1."""

    if not isinstance(expected_runs, int) or isinstance(expected_runs, bool) or expected_runs <= 0:
        raise EvidenceError("expected_runs must be a positive integer")

    resolved_artifacts = _require_safe_path(
        artifacts_path,
        "artifact directory",
        directory=True,
        missing_message=f"cannot read artifact directory {artifacts_path}: does not exist",
    )
    try:
        run_dirs = sorted(
            (path for path in artifacts_path.iterdir() if path.is_dir()),
            key=lambda path: path.name,
        )
    except OSError as error:
        raise EvidenceError(f"cannot read artifact directory {artifacts_path}: {error}") from error

    if len(run_dirs) != expected_runs:
        raise EvidenceError(
            f"identity bake-off requires exactly {expected_runs} artifact runs; "
            f"found {len(run_dirs)}"
        )

    run_ids = tuple(run_dir.name for run_dir in run_dirs)
    if len(set(run_ids)) != len(run_dirs):
        raise EvidenceError("artifact run IDs must be unique")

    source_hashes = {
        run_dir.name: _validate_run(run_dir, resolved_artifacts) for run_dir in run_dirs
    }
    if len(set(source_hashes.values())) != 1:
        details = ", ".join(f"{run_id}={source_hashes[run_id]}" for run_id in run_ids)
        raise EvidenceError(f"all {expected_runs} runs must use the same source_sha256; " + details)
    manifest_source_sha256 = next(iter(source_hashes.values()))

    _require_safe_path(
        source_path,
        "source fixture",
        directory=False,
        missing_message=f"cannot read source fixture {source_path}: does not exist",
    )
    source_bytes = _read_file_bytes(source_path, "source fixture")
    _read_png_size(source_bytes, f"source fixture {source_path}")
    fixture_source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    if fixture_source_sha256 != manifest_source_sha256:
        raise EvidenceError(
            "source fixture sha256 does not match manifest source_sha256 " + manifest_source_sha256
        )

    return ArtifactEvidence(
        run_ids=run_ids,
        source_sha256=manifest_source_sha256,
        view_count=len(run_ids) * len(VIEW_NAMES),
    )


def verify_identity_bundle(source_path: Path, bundle_dir: Path) -> ArtifactEvidence:
    """Verify one exact private three-view bundle against its real source image."""

    resolved_bundle = _require_safe_path(
        bundle_dir,
        "identity bundle directory",
        directory=True,
        missing_message=f"cannot read identity bundle {bundle_dir}: does not exist",
    )
    try:
        entries = tuple(sorted(path.name for path in bundle_dir.iterdir()))
    except OSError as error:
        raise EvidenceError(f"cannot read identity bundle {bundle_dir}: {error}") from error
    expected = ("front.png", "manifest.json", "side.png", "three_quarter.png")
    if entries != expected:
        raise EvidenceError(
            "identity bundle inventory must contain exactly manifest and three views"
        )
    source_sha256 = _validate_run(bundle_dir, resolved_bundle.parent)
    _require_safe_path(
        source_path,
        "private identity source",
        directory=False,
        missing_message=f"cannot read private identity source {source_path}: does not exist",
    )
    source_bytes = _read_file_bytes(source_path, "private identity source")
    _read_png_size(source_bytes, f"private identity source {source_path}")
    if hashlib.sha256(source_bytes).hexdigest() != source_sha256:
        raise EvidenceError("private identity source sha256 does not match bundle manifest")
    return ArtifactEvidence((bundle_dir.name,), source_sha256, len(VIEW_NAMES))


def verify_identity_artifact_bytes(
    source_bytes: bytes | None,
    run_files: dict[str, bytes],
    *,
    expected_runs: int = 5,
) -> ArtifactEvidence:
    """Verify an fd-anchored artifact snapshot without reopening paths."""

    run_ids = tuple(sorted({path.split("/", 1)[0] for path in run_files}))
    if len(run_ids) != expected_runs or any("/" not in path for path in run_files):
        raise EvidenceError(f"identity bake-off requires exactly {expected_runs} artifact runs")
    source_hashes: set[str] = set()
    for run_id in run_ids:
        expected_names = {"manifest.json", *(f"{name}.png" for name in VIEW_NAMES)}
        selected = {
            path.removeprefix(f"{run_id}/"): payload
            for path, payload in run_files.items()
            if path.startswith(f"{run_id}/")
        }
        if set(selected) != expected_names:
            raise EvidenceError(f"run {run_id}: artifact inventory is not exact")
        try:
            manifest = json.loads(
                selected["manifest.json"],
                object_pairs_hook=_strict_object,
                parse_constant=_reject_constant,
            )
        except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
            raise EvidenceError(f"run {run_id}: manifest.json is invalid") from error
        if not isinstance(manifest, dict) or set(manifest) != MANIFEST_FIELDS:
            raise EvidenceError(f"run {run_id}: manifest fields are invalid")
        if manifest.get("schema_version") != "1.0" or manifest.get("mime_type") != "image/png":
            raise EvidenceError(f"run {run_id}: manifest version or MIME type is invalid")
        source_hashes.add(_require_sha256(manifest.get("source_sha256"), run_id, "source_sha256"))
        _require_sha256(manifest.get("sheet_sha256"), run_id, "sheet_sha256")
        views = manifest.get("views")
        if not isinstance(views, list) or len(views) != len(VIEW_NAMES):
            raise EvidenceError(f"run {run_id}: views are invalid")
        for name, view in zip(VIEW_NAMES, views, strict=True):
            if not isinstance(view, dict) or set(view) != VIEW_FIELDS:
                raise EvidenceError(f"run {run_id}: {name} view is invalid")
            file_name = f"{name}.png"
            payload = selected[file_name]
            if view.get("name") != name or view.get("file") != file_name:
                raise EvidenceError(f"run {run_id}: {name} view reference is invalid")
            if hashlib.sha256(payload).hexdigest() != _require_sha256(
                view.get("sha256"), run_id, f"{file_name} sha256"
            ):
                raise EvidenceError(f"run {run_id}: {file_name} sha256 does not match manifest")
            if _read_png_size(payload, f"run {run_id}: {file_name}") != (
                view.get("width"),
                view.get("height"),
            ):
                raise EvidenceError(f"run {run_id}: {file_name} dimensions do not match manifest")
    if len(source_hashes) != 1:
        raise EvidenceError("all artifact runs must use the same source_sha256")
    manifest_source_sha256 = next(iter(source_hashes))
    if source_bytes is not None:
        source_sha256 = hashlib.sha256(source_bytes).hexdigest()
        _read_png_size(source_bytes, "source fixture")
        if source_sha256 != manifest_source_sha256:
            raise EvidenceError("source fixture sha256 does not match manifest source_sha256")
    else:
        source_sha256 = manifest_source_sha256
    return ArtifactEvidence(run_ids, source_sha256, len(run_ids) * len(VIEW_NAMES))


__all__ = [
    "ArtifactEvidence",
    "verify_identity_artifact_bytes",
    "verify_identity_artifacts",
    "verify_identity_bundle",
]
