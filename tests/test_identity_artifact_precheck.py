from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import struct
import subprocess
import sys
import zlib
from dataclasses import FrozenInstanceError
from io import BytesIO
from pathlib import Path
from types import ModuleType

import pytest
from PIL import Image

from pet_companion.identity.evidence import EvidenceError

REPO_ROOT = Path(__file__).parents[1]
PRECHECK_SCRIPT = REPO_ROOT / "scripts" / "precheck_identity_bakeoff.py"
VIEW_NAMES = ("front", "three_quarter", "side")


def _artifact_module() -> ModuleType:
    try:
        return importlib.import_module("pet_companion.identity.artifact_evidence")
    except ModuleNotFoundError:
        pytest.fail("public artifact evidence module does not exist", pytrace=False)


def _png_bytes(width: int = 4, height: int = 3) -> bytes:
    with Image.new("RGB", (width, height), color=(120, 90, 60)) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _png_header_bytes(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")


def _write_run(artifacts: Path, run_id: str, source_sha256: str) -> None:
    run_dir = artifacts / run_id
    run_dir.mkdir(parents=True)
    views: list[dict[str, object]] = []
    for name in VIEW_NAMES:
        image_bytes = _png_bytes()
        file_name = f"{name}.png"
        (run_dir / file_name).write_bytes(image_bytes)
        views.append(
            {
                "name": name,
                "file": file_name,
                "sha256": hashlib.sha256(image_bytes).hexdigest(),
                "width": 4,
                "height": 3,
            }
        )
    manifest = {
        "schema_version": "1.0",
        "source_sha256": source_sha256,
        "sheet_sha256": hashlib.sha256(f"sheet-{run_id}".encode()).hexdigest(),
        "mime_type": "image/png",
        "views": views,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _complete_artifacts(
    tmp_path: Path,
    *,
    run_count: int = 5,
) -> tuple[Path, Path, list[str], str]:
    source = tmp_path / "source.png"
    source_bytes = _png_bytes(width=6, height=4)
    source.write_bytes(source_bytes)
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    artifacts = tmp_path / "identity-bakeoff"
    artifacts.mkdir()
    run_ids = [f"run-{number}" for number in range(1, run_count + 1)]
    for run_id in run_ids:
        _write_run(artifacts, run_id, source_sha256)
    return source, artifacts, run_ids, source_sha256


def _verify(source: Path, artifacts: Path, *, expected_runs: int = 5) -> object:
    return _artifact_module().verify_identity_artifacts(
        source,
        artifacts,
        expected_runs=expected_runs,
    )


def _manifest(artifacts: Path, run_id: str) -> tuple[Path, dict[str, object]]:
    path = artifacts / run_id / "manifest.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def _write_manifest(path: Path, manifest: dict[str, object]) -> None:
    path.write_text(json.dumps(manifest), encoding="utf-8")


def _write_parser_limit_manifest(artifacts: Path, shape: str) -> None:
    path, manifest = _manifest(artifacts, "run-1")
    selected_field = "schema_version" if shape == "huge_integer" else "views"
    parser_limit_value = "9" * 5_000 if shape == "huge_integer" else "[" * 10_000 + "]" * 10_000
    members = [
        f"{json.dumps(field)}:"
        f"{parser_limit_value if field == selected_field else json.dumps(value)}"
        for field, value in manifest.items()
    ]
    path.write_text("{" + ",".join(members) + "}", encoding="utf-8")


def _run_precheck(
    source: Path,
    artifacts: Path,
    *extra: str,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(PRECHECK_SCRIPT),
            "--source",
            str(source),
            "--artifacts",
            str(artifacts),
            *extra,
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def test_public_api_returns_frozen_sorted_artifact_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, artifacts, run_ids, source_sha256 = _complete_artifacts(tmp_path)
    module = _artifact_module()
    original_iterdir = Path.iterdir
    delivered_run_ids: tuple[str, ...] = ()

    def reverse_artifact_iterdir(path: Path):
        nonlocal delivered_run_ids
        entries = list(original_iterdir(path))
        if path == artifacts:
            entries.sort(key=lambda entry: entry.name, reverse=True)
            delivered_run_ids = tuple(entry.name for entry in entries)
        return iter(entries)

    monkeypatch.setattr(Path, "iterdir", reverse_artifact_iterdir)

    signature = inspect.signature(module.verify_identity_artifacts)
    assert list(signature.parameters) == ["source_path", "artifacts_path", "expected_runs"]
    assert signature.parameters["expected_runs"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["expected_runs"].default == 5

    evidence = module.verify_identity_artifacts(source, artifacts)

    assert delivered_run_ids == tuple(sorted(run_ids, reverse=True))
    assert evidence.run_ids == tuple(sorted(run_ids))
    assert evidence.source_sha256 == source_sha256
    assert evidence.view_count == 15
    with pytest.raises(FrozenInstanceError):
        evidence.view_count = 0


def test_public_api_honors_expected_run_count(tmp_path: Path) -> None:
    source, artifacts, run_ids, source_sha256 = _complete_artifacts(tmp_path, run_count=2)

    evidence = _verify(source, artifacts, expected_runs=2)

    assert evidence.run_ids == tuple(run_ids)
    assert evidence.source_sha256 == source_sha256
    assert evidence.view_count == 6


@pytest.mark.parametrize("expected_runs", [0, -1, True, False])
def test_public_api_requires_positive_integer_expected_runs(
    tmp_path: Path,
    expected_runs: object,
) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path, run_count=1)

    with pytest.raises(EvidenceError, match="expected_runs must be a positive integer"):
        _artifact_module().verify_identity_artifacts(
            source,
            artifacts,
            expected_runs=expected_runs,
        )


@pytest.mark.parametrize("run_count", [4, 6])
def test_public_api_rejects_wrong_run_count(tmp_path: Path, run_count: int) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path, run_count=run_count)

    with pytest.raises(
        EvidenceError,
        match=rf"requires exactly 5 artifact runs; found {run_count}",
    ):
        _verify(source, artifacts)


@pytest.mark.parametrize("mutation", ["missing", "extra"])
def test_public_api_rejects_non_exact_manifest_fields(tmp_path: Path, mutation: str) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    path, manifest = _manifest(artifacts, "run-1")
    if mutation == "missing":
        del manifest["sheet_sha256"]
    else:
        manifest["prompt"] = "must not be accepted"
    _write_manifest(path, manifest)

    with pytest.raises(EvidenceError, match="manifest fields must be exactly"):
        _verify(source, artifacts)


def test_public_api_rejects_wrong_view_order(tmp_path: Path) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    path, manifest = _manifest(artifacts, "run-2")
    views = manifest["views"]
    assert isinstance(views, list)
    views.reverse()
    _write_manifest(path, manifest)

    with pytest.raises(EvidenceError, match="views must be exactly front, three_quarter, side"):
        _verify(source, artifacts)


def test_public_api_rejects_png_over_pixel_limit(tmp_path: Path) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    image_path = artifacts / "run-3" / "front.png"
    image_bytes = _png_header_bytes(4097, 4097)
    image_path.write_bytes(image_bytes)
    path, manifest = _manifest(artifacts, "run-3")
    views = manifest["views"]
    assert isinstance(views, list) and isinstance(views[0], dict)
    views[0]["sha256"] = hashlib.sha256(image_bytes).hexdigest()
    views[0]["width"] = 4097
    views[0]["height"] = 4097
    _write_manifest(path, manifest)

    with pytest.raises(EvidenceError, match="exceeds maximum pixel count of 16777216"):
        _verify(source, artifacts)


def test_public_api_rejects_wrong_view_dimensions(tmp_path: Path) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    path, manifest = _manifest(artifacts, "run-4")
    views = manifest["views"]
    assert isinstance(views, list) and isinstance(views[1], dict)
    views[1]["width"] = 999
    _write_manifest(path, manifest)

    with pytest.raises(EvidenceError, match="dimensions 4x3 do not match manifest 999x3"):
        _verify(source, artifacts)


def test_public_api_rejects_wrong_view_hash(tmp_path: Path) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    (artifacts / "run-4" / "side.png").write_bytes(_png_bytes(width=5))

    with pytest.raises(EvidenceError, match="side.png sha256 does not match manifest"):
        _verify(source, artifacts)


def test_public_api_rejects_wrong_source_hash(tmp_path: Path) -> None:
    source, artifacts, _, source_sha256 = _complete_artifacts(tmp_path)
    source.write_bytes(_png_bytes(width=7, height=4))

    with pytest.raises(
        EvidenceError,
        match=rf"source fixture sha256 does not match manifest source_sha256 {source_sha256}",
    ):
        _verify(source, artifacts)


def test_public_api_rejects_inconsistent_manifest_sources(tmp_path: Path) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    path, manifest = _manifest(artifacts, "run-5")
    manifest["source_sha256"] = hashlib.sha256(b"different").hexdigest()
    _write_manifest(path, manifest)

    with pytest.raises(EvidenceError, match="all 5 runs must use the same source_sha256"):
        _verify(source, artifacts)


@pytest.mark.parametrize("shape", ["huge_integer", "deep_nesting"])
def test_public_api_maps_manifest_parser_limits_to_evidence_error(
    tmp_path: Path,
    shape: str,
) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    _write_parser_limit_manifest(artifacts, shape)

    with pytest.raises(EvidenceError) as captured:
        _verify(source, artifacts)

    assert str(captured.value) == "run run-1: manifest.json exceeds JSON parser limits"


@pytest.mark.parametrize("kind", ["source", "run", "manifest", "view"])
def test_public_api_rejects_symlinked_evidence_path(tmp_path: Path, kind: str) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    if kind == "source":
        target = tmp_path / "real-source.png"
        source.rename(target)
        source.symlink_to(target)
    elif kind == "run":
        run_dir = artifacts / "run-2"
        target = tmp_path / "real-run-2"
        run_dir.rename(target)
        run_dir.symlink_to(target, target_is_directory=True)
    elif kind == "manifest":
        manifest_path = artifacts / "run-2" / "manifest.json"
        target = tmp_path / "real-manifest.json"
        manifest_path.rename(target)
        manifest_path.symlink_to(target)
    else:
        view_path = artifacts / "run-2" / "side.png"
        target = tmp_path / "real-side.png"
        view_path.rename(target)
        view_path.symlink_to(target)

    with pytest.raises(EvidenceError, match="must not be a symlink"):
        _verify(source, artifacts)


def test_public_api_rejects_source_through_symlinked_parent(tmp_path: Path) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    aliased_parent = tmp_path / "aliased-parent"
    aliased_parent.symlink_to(real_parent, target_is_directory=True)
    aliased_source = aliased_parent / "source.png"
    source.rename(real_parent / "source.png")

    with pytest.raises(EvidenceError, match="source fixture parent must not use symlinks"):
        _verify(aliased_source, artifacts)


def test_precheck_cli_prints_exact_non_gate_success(tmp_path: Path) -> None:
    source, artifacts, _, source_sha256 = _complete_artifacts(tmp_path)

    result = _run_precheck(source, artifacts)

    assert result.returncode == 0
    assert result.stdout == (
        "artifact_evidence=passed runs=5 views=15 "
        f"source_sha256={source_sha256} gate1=not_evaluated\n"
    )
    assert "gate1=passed" not in result.stdout
    assert result.stderr == ""


def test_precheck_cli_returns_two_for_malformed_artifacts(tmp_path: Path) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path, run_count=4)

    result = _run_precheck(source, artifacts)

    assert result.returncode == 2
    assert result.stdout == ""
    assert "requires exactly 5 artifact runs; found 4" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("shape", ["huge_integer", "deep_nesting"])
def test_precheck_cli_returns_two_for_manifest_parser_limits(
    tmp_path: Path,
    shape: str,
) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    _write_parser_limit_manifest(artifacts, shape)

    result = _run_precheck(source, artifacts)

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == "error: run run-1: manifest.json exceeds JSON parser limits\n"
    assert "Traceback" not in result.stderr


def test_precheck_cli_does_not_accept_scores(tmp_path: Path) -> None:
    source, artifacts, _, _ = _complete_artifacts(tmp_path)
    scores = tmp_path / "scores.csv"
    scores.write_text("untrusted", encoding="utf-8")

    result = _run_precheck(source, artifacts, "--scores", str(scores))

    assert result.returncode == 2
    assert result.stdout == ""
    assert "unrecognized arguments: --scores" in result.stderr
    assert "gate1=passed" not in result.stderr
