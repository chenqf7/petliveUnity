import csv
import hashlib
import json
import struct
import subprocess
import sys
import zlib
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).parents[1]
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify_identity_bakeoff.py"
FIELDS = [
    "run_id",
    "reviewer",
    "face_eyes",
    "ears",
    "coat_anchors",
    "body",
    "accessories",
    "cross_view",
    "total",
    "pass",
]
SCORE_FIELDS = FIELDS[2:8]
VIEW_NAMES = ("front", "three_quarter", "side")


def _png_bytes(width: int = 4, height: int = 3) -> bytes:
    with Image.new("RGB", (width, height), color=(120, 90, 60)) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _jpeg_bytes(width: int = 4, height: int = 3) -> bytes:
    with Image.new("RGB", (width, height), color=(120, 90, 60)) as image:
        output = BytesIO()
        image.save(output, format="JPEG")
    return output.getvalue()


def _png_header_bytes(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)

    header = struct.pack(
        ">IIBBBBB",
        width,
        height,
        8,
        2,
        0,
        0,
        0,
    )
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")


def _write_run(
    artifacts: Path,
    run_id: str,
    source_sha256: str,
) -> dict[str, object]:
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

    manifest: dict[str, object] = {
        "schema_version": "1.0",
        "source_sha256": source_sha256,
        "sheet_sha256": hashlib.sha256(f"sheet-{run_id}".encode()).hexdigest(),
        "mime_type": "image/png",
        "views": views,
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )
    return manifest


def _review_rows(
    run_ids: list[str],
    *,
    pass_count: int = 12,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    row_index = 0
    for run_id in run_ids:
        for reviewer in ("reviewer-a", "reviewer-b", "reviewer-c"):
            if row_index < pass_count:
                scores = [2, 2, 1, 2, 1, 1]
                passed = True
            else:
                scores = [2, 2, 0, 2, 2, 2]
                passed = False
            rows.append(
                {
                    "run_id": run_id,
                    "reviewer": reviewer,
                    **dict(
                        zip(
                            SCORE_FIELDS,
                            (str(score) for score in scores),
                            strict=True,
                        )
                    ),
                    "total": str(sum(scores)),
                    "pass": str(passed).lower(),
                }
            )
            row_index += 1
    return rows


def _write_scores(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def _write_parser_limit_manifest(artifacts: Path, shape: str) -> None:
    path = artifacts / "run-1" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    selected_field = "schema_version" if shape == "huge_integer" else "views"
    parser_limit_value = "9" * 5_000 if shape == "huge_integer" else "[" * 10_000 + "]" * 10_000
    members = [
        f"{json.dumps(field)}:"
        f"{parser_limit_value if field == selected_field else json.dumps(value)}"
        for field, value in manifest.items()
    ]
    path.write_text("{" + ",".join(members) + "}", encoding="utf-8")


def _replace_source(
    artifacts: Path,
    source: Path,
    image_bytes: bytes,
) -> str:
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(image_bytes)
    source_sha256 = hashlib.sha256(image_bytes).hexdigest()
    for run_dir in artifacts.iterdir():
        if not run_dir.is_dir():
            continue
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["source_sha256"] = source_sha256
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return source_sha256


def _complete_evidence(
    tmp_path: Path,
    *,
    pass_count: int = 12,
) -> tuple[Path, Path, list[str], str]:
    artifacts = tmp_path / "identity-bakeoff"
    artifacts.mkdir()
    run_ids = [f"run-{number}" for number in range(1, 6)]
    source_bytes = _png_bytes(width=6, height=4)
    (tmp_path / "source.png").write_bytes(source_bytes)
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    for run_id in run_ids:
        _write_run(artifacts, run_id, source_sha256)
    scores = tmp_path / "scores.csv"
    _write_scores(scores, _review_rows(run_ids, pass_count=pass_count))
    return artifacts, scores, run_ids, source_sha256


def _run_verify(
    artifacts: Path,
    scores: Path,
    *,
    source: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    selected_source = source or artifacts.parent / "source.png"
    return subprocess.run(
        [
            sys.executable,
            str(VERIFY_SCRIPT),
            "--source",
            str(selected_source),
            "--artifacts",
            str(artifacts),
            "--scores",
            str(scores),
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def _assert_invalid(
    result: subprocess.CompletedProcess[str],
    message: str,
) -> None:
    assert result.returncode == 2
    assert result.stdout == ""
    assert message in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_accepts_complete_matching_evidence(tmp_path: Path) -> None:
    artifacts, scores, _, source_sha256 = _complete_evidence(tmp_path)

    result = _run_verify(artifacts, scores)

    assert result.returncode == 0
    assert result.stdout == (
        "machine_checkable_evidence=passed runs=5 reviewers=3 rows=15 "
        f"passes=12 source_sha256={source_sha256} "
        "human_review_provenance=unverified\n"
    )
    assert result.stderr == ""


def test_cli_reports_actual_pass_count_above_threshold(tmp_path: Path) -> None:
    artifacts, scores, _, source_sha256 = _complete_evidence(
        tmp_path,
        pass_count=15,
    )

    result = _run_verify(artifacts, scores)

    assert result.returncode == 0
    assert result.stdout == (
        "machine_checkable_evidence=passed runs=5 reviewers=3 rows=15 "
        f"passes=15 source_sha256={source_sha256} "
        "human_review_provenance=unverified\n"
    )
    assert result.stderr == ""


def test_cli_uses_default_paths_without_arguments(tmp_path: Path) -> None:
    source = tmp_path / "tests" / "fixtures" / "identity" / "synthetic-cat-source.png"
    source_bytes = _png_bytes(width=6, height=4)
    source.parent.mkdir(parents=True)
    source.write_bytes(source_bytes)
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()

    artifacts = tmp_path / "artifacts" / "identity-bakeoff"
    artifacts.mkdir(parents=True)
    run_ids = [f"run-{number}" for number in range(1, 6)]
    for run_id in run_ids:
        _write_run(artifacts, run_id, source_sha256)
    scores = tmp_path / "docs" / "validation" / "identity-scores.csv"
    _write_scores(scores, _review_rows(run_ids))

    result = subprocess.run(
        [sys.executable, str(VERIFY_SCRIPT)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert result.stdout == (
        "machine_checkable_evidence=passed runs=5 reviewers=3 rows=15 "
        f"passes=12 source_sha256={source_sha256} "
        "human_review_provenance=unverified\n"
    )
    assert result.stderr == ""


def test_cli_help_describes_only_machine_checkable_evidence() -> None:
    result = subprocess.run(
        [sys.executable, str(VERIFY_SCRIPT), "--help"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "machine-checkable identity bake-off evidence" in result.stdout
    assert "complete Gate 1" not in result.stdout


def test_cli_supports_module_invocation() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.verify_identity_bakeoff",
            "--help",
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "machine-checkable identity bake-off evidence" in result.stdout
    assert result.stderr == ""


@pytest.mark.parametrize("run_count", [4, 6])
def test_cli_requires_exactly_five_artifact_runs(
    tmp_path: Path,
    run_count: int,
) -> None:
    artifacts, scores, run_ids, source_sha256 = _complete_evidence(tmp_path)
    if run_count == 4:
        run_to_remove = artifacts / run_ids[-1]
        for path in run_to_remove.iterdir():
            path.unlink()
        run_to_remove.rmdir()
    else:
        _write_run(artifacts, "run-6", source_sha256)

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, f"requires exactly 5 artifact runs; found {run_count}")


def test_cli_rejects_artifact_and_csv_run_id_mismatch(
    tmp_path: Path,
) -> None:
    artifacts, scores, run_ids, _ = _complete_evidence(tmp_path)
    rows = _review_rows([*run_ids[:-1], "different-run"])
    _write_scores(scores, rows)

    result = _run_verify(artifacts, scores)

    _assert_invalid(
        result,
        "run IDs differ: missing from CSV: run-5; missing from artifacts: different-run",
    )


def test_cli_rejects_missing_required_view(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    manifest_path = artifacts / "run-3" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["views"] = manifest["views"][:-1]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = _run_verify(artifacts, scores)

    _assert_invalid(
        result,
        "run run-3: views must be exactly front, three_quarter, side",
    )


def test_cli_rejects_unreadable_view_image(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    image_path = artifacts / "run-2" / "side.png"
    invalid = b"not a readable image"
    image_path.write_bytes(invalid)
    manifest_path = artifacts / "run-2" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["views"][2]["sha256"] = hashlib.sha256(invalid).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, "run run-2: side.png is not a readable image")


def test_cli_rejects_jpeg_view_disguised_as_png(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    image_path = artifacts / "run-2" / "side.png"
    jpeg = _jpeg_bytes()
    image_path.write_bytes(jpeg)
    manifest_path = artifacts / "run-2" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["views"][2]["sha256"] = hashlib.sha256(jpeg).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = _run_verify(artifacts, scores)

    _assert_invalid(
        result,
        "run run-2: side.png must be a PNG; detected JPEG",
    )


def test_cli_rejects_view_hash_mismatch(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    image_path = artifacts / "run-4" / "front.png"
    image_path.write_bytes(_png_bytes(width=5))

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, "run run-4: front.png sha256 does not match manifest")


def test_cli_rejects_view_dimensions_mismatch(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    manifest_path = artifacts / "run-1" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["views"][0]["width"] = 999
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = _run_verify(artifacts, scores)

    _assert_invalid(
        result,
        "run run-1: front.png dimensions 4x3 do not match manifest 999x3",
    )


def test_cli_rejects_source_hash_drift(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    manifest_path = artifacts / "run-5" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source_sha256"] = hashlib.sha256(b"different source").hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, "all 5 runs must use the same source_sha256")


def test_cli_rejects_source_fixture_hash_mismatch(tmp_path: Path) -> None:
    artifacts, scores, _, source_sha256 = _complete_evidence(tmp_path)
    source = tmp_path / "source.png"
    source.write_bytes(_png_bytes(width=7, height=4))

    result = _run_verify(artifacts, scores, source=source)

    _assert_invalid(
        result,
        f"source fixture sha256 does not match manifest source_sha256 {source_sha256}",
    )


def test_cli_rejects_unreadable_source_fixture(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    source = tmp_path / "source.png"
    _replace_source(artifacts, source, b"not a readable image")

    result = _run_verify(artifacts, scores, source=source)

    _assert_invalid(
        result,
        f"source fixture {source} is not a readable image",
    )


def test_cli_rejects_jpeg_source_disguised_as_png(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    source = tmp_path / "source.png"
    _replace_source(artifacts, source, _jpeg_bytes(width=6, height=4))

    result = _run_verify(artifacts, scores, source=source)

    _assert_invalid(
        result,
        f"source fixture {source} must be a PNG; detected JPEG",
    )


def test_cli_rejects_source_above_project_pixel_limit(
    tmp_path: Path,
) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    source = tmp_path / "source.png"
    _replace_source(
        artifacts,
        source,
        _png_header_bytes(5000, 5000),
    )

    result = _run_verify(artifacts, scores, source=source)

    _assert_invalid(result, "exceeds maximum pixel count")


def test_cli_maps_pillow_decompression_bomb_to_invalid_evidence(
    tmp_path: Path,
) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    source = tmp_path / "source.png"
    _replace_source(
        artifacts,
        source,
        _png_header_bytes(20000, 20000),
    )

    result = _run_verify(artifacts, scores, source=source)

    _assert_invalid(result, "exceeds safe image limits")


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("schema_version", "2.0", "schema_version must equal 1.0"),
        ("mime_type", "image/jpeg", "mime_type must equal image/png"),
        ("sheet_sha256", "not-a-hash", "sheet_sha256 must be a SHA-256 hex digest"),
    ],
)
def test_cli_rejects_invalid_manifest_metadata(
    tmp_path: Path,
    field: str,
    value: str,
    message: str,
) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    manifest_path = artifacts / "run-1" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest[field] = value
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, f"run run-1: {message}")


def test_cli_rejects_duplicate_view_names(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    manifest_path = artifacts / "run-4" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["views"][2] = manifest["views"][0].copy()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = _run_verify(artifacts, scores)

    _assert_invalid(
        result,
        "run run-4: views must be exactly front, three_quarter, side",
    )


def test_cli_rejects_missing_view_file(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    (artifacts / "run-3" / "three_quarter.png").unlink()

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, "run run-3: missing view file three_quarter.png")


def test_cli_rejects_missing_manifest_with_run_context(
    tmp_path: Path,
) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    (artifacts / "run-2" / "manifest.json").unlink()

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, "run run-2: missing manifest.json")


def test_cli_validates_artifacts_before_reading_scores(tmp_path: Path) -> None:
    artifacts, _, _, _ = _complete_evidence(tmp_path)
    (artifacts / "run-2" / "manifest.json").unlink()
    missing_scores = tmp_path / "missing-scores.csv"

    result = _run_verify(artifacts, missing_scores)

    _assert_invalid(result, "run run-2: missing manifest.json")


@pytest.mark.parametrize("shape", ["huge_integer", "deep_nesting"])
def test_cli_returns_two_for_manifest_parser_limits(tmp_path: Path, shape: str) -> None:
    artifacts, scores, _, _ = _complete_evidence(tmp_path)
    _write_parser_limit_manifest(artifacts, shape)

    result = _run_verify(artifacts, scores)

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == "error: run run-1: manifest.json exceeds JSON parser limits\n"
    assert "Traceback" not in result.stderr


def test_cli_rejects_duplicate_reviewer_run_pair(tmp_path: Path) -> None:
    artifacts, scores, run_ids, _ = _complete_evidence(tmp_path)
    rows = _review_rows(run_ids)
    rows[-1] = rows[0].copy()
    _write_scores(scores, rows)

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, "duplicate run_id and reviewer")


def test_cli_requires_same_three_reviewers_for_every_run(
    tmp_path: Path,
) -> None:
    artifacts, scores, run_ids, _ = _complete_evidence(tmp_path)
    rows = _review_rows(run_ids)
    rows[-1]["reviewer"] = "reviewer-d"
    _write_scores(scores, rows)

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, "all runs must use the same three reviewers")


def test_cli_rejects_incomplete_review_matrix(tmp_path: Path) -> None:
    artifacts, scores, run_ids, _ = _complete_evidence(tmp_path)
    _write_scores(scores, _review_rows(run_ids)[:-1])

    result = _run_verify(artifacts, scores)

    _assert_invalid(result, "requires exactly 15 review rows")


def test_cli_returns_one_below_twelve_passes(tmp_path: Path) -> None:
    artifacts, scores, _, _ = _complete_evidence(
        tmp_path,
        pass_count=11,
    )

    result = _run_verify(artifacts, scores)

    assert result.returncode == 1
    assert result.stdout == ""
    assert (
        result.stderr == "error: machine-checkable identity evidence requires at least "
        "12 passing reviews; "
        "found 11 of 15\n"
    )
