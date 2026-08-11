from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from types import ModuleType

import pytest
from PIL import Image, ImageDraw

from pet_companion.identity.evidence import FIELDS, SCORE_FIELDS, EvidenceError, score_row

REPO_ROOT = Path(__file__).parents[1]
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build_identity_review_packet.py"
FINALIZE_SCRIPT = REPO_ROOT / "scripts" / "finalize_identity_reviews.py"
BLIND_FIELDS = ("blind_id", *SCORE_FIELDS)
LABELS = tuple("ABCDE")


def _module(name: str) -> ModuleType:
    path = REPO_ROOT / "scripts" / f"{name}.py"
    if not path.is_file():
        pytest.fail(f"scripts/{name}.py does not exist", pytrace=False)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _png_bytes(color: tuple[int, int, int], size: tuple[int, int]) -> bytes:
    with Image.new("RGB", size, color=color) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _complete_artifacts(tmp_path: Path) -> tuple[Path, Path, tuple[str, ...]]:
    source = tmp_path / "source.png"
    source_bytes = _png_bytes((220, 210, 200), (19, 11))
    source.write_bytes(source_bytes)
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    run_ids = tuple(f"private-run-{number}" for number in range(1, 6))
    for run_number, run_id in enumerate(run_ids, start=1):
        run_dir = artifacts / run_id
        run_dir.mkdir()
        views: list[dict[str, object]] = []
        for view_number, name in enumerate(("front", "three_quarter", "side"), start=1):
            image_bytes = _png_bytes(
                (20 * run_number, 30 * view_number, 80),
                (7 + run_number, 6 + view_number),
            )
            (run_dir / f"{name}.png").write_bytes(image_bytes)
            with Image.open(BytesIO(image_bytes)) as opened:
                width, height = opened.size
            views.append(
                {
                    "name": name,
                    "file": f"{name}.png",
                    "sha256": hashlib.sha256(image_bytes).hexdigest(),
                    "width": width,
                    "height": height,
                }
            )
        manifest = {
            "schema_version": "1.0",
            "source_sha256": source_sha256,
            "sheet_sha256": hashlib.sha256(run_id.encode()).hexdigest(),
            "mime_type": "image/png",
            "views": views,
        }
        (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return source, artifacts, run_ids


def _read_map(packet: Path) -> dict[str, str]:
    value = json.loads((packet / "blind-map.json").read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _write_completed_review(
    path: Path,
    *,
    scores: tuple[int, ...] = (2, 2, 1, 2, 1, 1),
    labels: tuple[str, ...] = LABELS,
    fields: tuple[str, ...] = BLIND_FIELDS,
) -> None:
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for label in labels:
            writer.writerow(
                {
                    "blind_id": label,
                    **{
                        field: str(value) for field, value in zip(SCORE_FIELDS, scores, strict=True)
                    },
                }
            )


def _completed_reviews(packet: Path) -> list[tuple[str, Path]]:
    reviews: list[tuple[str, Path]] = []
    for number in range(1, 4):
        path = packet / f"completed-{number}.csv"
        _write_completed_review(path)
        reviews.append((f"human-{number}", path))
    return reviews


def test_build_requires_artifact_verification_before_any_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    output = tmp_path / "packet"
    module = _module("build_identity_review_packet")

    def reject(*args: object, **kwargs: object) -> None:
        raise EvidenceError("artifact verification failed")

    monkeypatch.setattr(module, "verify_identity_artifacts", reject)

    with pytest.raises(EvidenceError, match="artifact verification failed"):
        module.build_review_packet(source, artifacts, output, "fixed-seed")

    assert not output.exists()
    assert not list(tmp_path.glob(".packet-staging-*"))


def test_build_packet_is_deterministic_blind_private_and_bounded(tmp_path: Path) -> None:
    source, artifacts, run_ids = _complete_artifacts(tmp_path)
    module = _module("build_identity_review_packet")
    first = tmp_path / "packet-one"
    second = tmp_path / "packet-two"

    assert module.build_review_packet(source, artifacts, first, "fixed-seed") == first
    assert module.build_review_packet(source, artifacts, second, "fixed-seed") == second

    first_map = _read_map(first)
    assert first_map == _read_map(second)
    assert tuple(first_map) == LABELS
    assert set(first_map.values()) == set(run_ids)
    assert (first / "blind-map.json").stat().st_mode & 0o777 == 0o600
    assert first.stat().st_mode & 0o777 == 0o700
    assert sorted(path.name for path in first.glob("candidate-*.png")) == [
        f"candidate-{label}.png" for label in LABELS
    ]

    for label in LABELS:
        path = first / f"candidate-{label}.png"
        assert path.stat().st_mode & 0o777 == 0o600
        assert all(run_id not in path.name for run_id in run_ids)
        with Image.open(path) as sheet:
            assert sheet.format == "PNG"
            assert sheet.width <= 2048
            assert sheet.height <= 640
            assert sheet.info == {}

    packet_bytes = b"".join(path.read_bytes() for path in sorted(first.iterdir()))
    assert b"fixed-seed" not in packet_bytes
    for run_id in run_ids:
        assert run_id.encode() not in b"".join(
            path.read_bytes() for path in sorted(first.glob("candidate-*.png"))
        )


def test_contact_sheet_renders_only_blind_candidate_label(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    module = _module("build_identity_review_packet")
    rendered: list[str] = []
    original_text = ImageDraw.ImageDraw.text

    def record_text(
        self: ImageDraw.ImageDraw, xy: object, text: str, *args: object, **kwargs: object
    ):
        rendered.append(text)
        return original_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)

    module.build_review_packet(source, artifacts, tmp_path / "packet", "fixed-seed")

    assert rendered == [f"Candidate {label}" for label in LABELS]


def test_build_writes_three_identical_exact_blank_templates(tmp_path: Path) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )

    templates = [(packet / f"reviewer-{number}.csv").read_bytes() for number in range(1, 4)]
    assert templates[0] == templates[1] == templates[2]
    with (packet / "reviewer-1.csv").open(encoding="utf-8", newline="") as input_file:
        rows = list(csv.reader(input_file))
    assert rows == [
        list(BLIND_FIELDS),
        *[[label, "", "", "", "", "", ""] for label in LABELS],
    ]


def test_build_refuses_existing_or_symlink_output(tmp_path: Path) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    module = _module("build_identity_review_packet")
    existing = tmp_path / "existing"
    existing.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)

    with pytest.raises(FileExistsError):
        module.build_review_packet(source, artifacts, existing, "fixed-seed")
    with pytest.raises(FileExistsError):
        module.build_review_packet(source, artifacts, link, "fixed-seed")


def test_build_rejects_symlinked_output_parent(tmp_path: Path) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)

    with pytest.raises(ValueError, match="output parent must not use symlinks"):
        _module("build_identity_review_packet").build_review_packet(
            source, artifacts, alias / "packet", "fixed-seed"
        )

    assert not (real / "packet").exists()


def test_build_publication_race_keeps_competitor_and_cleans_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    output = tmp_path / "packet"
    module = _module("build_identity_review_packet")

    def race(source_path: Path, target: Path) -> None:
        del source_path
        target.mkdir()
        (target / "competitor").write_text("keep", encoding="utf-8")
        raise FileExistsError("race")

    monkeypatch.setattr(module, "_publish_directory_no_replace", race)

    with pytest.raises(FileExistsError, match="race"):
        module.build_review_packet(source, artifacts, output, "fixed-seed")

    assert (output / "competitor").read_text(encoding="utf-8") == "keep"
    assert not list(tmp_path.glob(".packet-staging-*"))


def test_build_chmod_failure_cleans_staging_without_removing_competitor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    output = tmp_path / "packet"
    module = _module("build_identity_review_packet")
    original_chmod = module.os.chmod

    def fail_staging_chmod(path: Path, mode: int) -> None:
        if Path(path).name.startswith(".packet-staging-") and mode == 0o700:
            output.mkdir()
            (output / "competitor").write_text("keep", encoding="utf-8")
            raise PermissionError("injected chmod failure")
        original_chmod(path, mode)

    monkeypatch.setattr(module.os, "chmod", fail_staging_chmod)

    with pytest.raises(PermissionError, match="injected chmod failure"):
        module.build_review_packet(source, artifacts, output, "fixed-seed")

    assert (output / "competitor").read_text(encoding="utf-8") == "keep"
    assert not list(tmp_path.glob(".packet-staging-*"))


def test_build_cli_omitted_seed_uses_unrecorded_cryptographic_seed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    output = tmp_path / "packet"
    module = _module("build_identity_review_packet")
    generated_seed = "secret-seed-that-must-not-be-printed-or-stored"
    monkeypatch.setattr(
        module.secrets, "token_hex", lambda count: generated_seed if count == 32 else ""
    )

    assert (
        module.main(
            ["--source", str(source), "--artifacts", str(artifacts), "--output", str(output)]
        )
        == 0
    )

    captured = capsys.readouterr()
    assert generated_seed not in captured.out + captured.err
    assert generated_seed.encode() not in b"".join(path.read_bytes() for path in output.iterdir())


def test_finalize_maps_only_human_scores_and_validates_snapshot_before_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    reviews = _completed_reviews(packet)
    output = tmp_path / "canonical.csv"
    module = _module("finalize_identity_reviews")
    events: list[str] = []
    original_read = module.read_score_evidence
    original_publish = module._publish_file_no_replace

    def read(path: Path):
        assert path != output
        events.append("validate")
        return original_read(path)

    def publish(source_path: Path, target: Path) -> None:
        events.append("publish")
        original_publish(source_path, target)

    monkeypatch.setattr(module, "read_score_evidence", read)
    monkeypatch.setattr(module, "_publish_file_no_replace", publish)

    assert module.finalize_reviews(packet, reviews, output) == output

    assert events == ["validate", "publish"]
    with output.open(encoding="utf-8", newline="") as input_file:
        reader = csv.DictReader(input_file)
        rows = list(reader)
    assert tuple(reader.fieldnames or ()) == FIELDS
    assert len(rows) == 15
    assert {row["reviewer"] for row in rows} == {reviewer for reviewer, _ in reviews}
    assert {row["run_id"] for row in rows} == set(_read_map(packet).values())
    expected = score_row([2, 2, 1, 2, 1, 1])
    assert {row["total"] for row in rows} == {str(expected["total"])}
    assert {row["pass"] for row in rows} == {str(expected["pass"]).lower()}
    assert output.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "reviews",
    [
        [("human-1", Path("one")), ("human-2", Path("two"))],
        [
            ("human-1", Path("one")),
            ("human-1", Path("two")),
            ("human-3", Path("three")),
        ],
        [
            ("", Path("one")),
            ("human-2", Path("two")),
            ("human-3", Path("three")),
        ],
    ],
)
def test_finalize_requires_exactly_three_distinct_external_reviewer_ids(
    tmp_path: Path,
    reviews: list[tuple[str, Path]],
) -> None:
    packet = tmp_path / "packet"
    packet.mkdir()

    with pytest.raises(EvidenceError, match="exactly three distinct reviewer IDs"):
        _module("finalize_identity_reviews").finalize_reviews(
            packet, reviews, tmp_path / "canonical.csv"
        )


def test_finalize_rejects_reusing_one_completed_file_for_multiple_reviewers(
    tmp_path: Path,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    review_path = packet / "completed.csv"
    _write_completed_review(review_path)

    with pytest.raises(EvidenceError, match="three distinct completed review files"):
        _module("finalize_identity_reviews").finalize_reviews(
            packet,
            [("human-1", review_path), ("human-2", review_path), ("human-3", review_path)],
            tmp_path / "canonical.csv",
        )


@pytest.mark.parametrize(
    ("labels", "message"),
    [
        (("A", "A", "C", "D", "E"), "duplicate blind_id"),
        (("A", "B", "C", "D"), "exactly once"),
        (("A", "B", "C", "D", "E", "F"), "exactly once"),
        (("A", "B", "C", "D", "F"), "exactly once"),
    ],
)
def test_finalize_rejects_duplicate_missing_or_extra_blind_candidates(
    tmp_path: Path,
    labels: tuple[str, ...],
    message: str,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    reviews = _completed_reviews(packet)
    _write_completed_review(reviews[0][1], labels=labels)

    with pytest.raises(EvidenceError, match=message):
        _module("finalize_identity_reviews").finalize_reviews(
            packet, reviews, tmp_path / "canonical.csv"
        )


@pytest.mark.parametrize("bad_value", ("", "-1", "3", "one", "1.0"))
def test_finalize_rejects_non_integer_or_out_of_range_human_score(
    tmp_path: Path,
    bad_value: str,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    reviews = _completed_reviews(packet)
    with reviews[0][1].open("r+", encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
        rows[0]["face_eyes"] = bad_value
        file.seek(0)
        file.truncate()
        writer = csv.DictWriter(file, fieldnames=BLIND_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    with pytest.raises(EvidenceError, match="six integer scores in the range 0..2"):
        _module("finalize_identity_reviews").finalize_reviews(
            packet, reviews, tmp_path / "canonical.csv"
        )


@pytest.mark.parametrize("kind", ("map", "review"))
def test_finalize_rejects_symlinked_input(tmp_path: Path, kind: str) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    reviews = _completed_reviews(packet)
    path = packet / "blind-map.json" if kind == "map" else reviews[0][1]
    target = tmp_path / f"real-{path.name}"
    path.rename(target)
    path.symlink_to(target)

    with pytest.raises(EvidenceError, match="must not be a symlink"):
        _module("finalize_identity_reviews").finalize_reviews(
            packet, reviews, tmp_path / "canonical.csv"
        )


def test_finalize_refuses_existing_output_without_changing_it(tmp_path: Path) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    output = tmp_path / "canonical.csv"
    output.write_text("competitor", encoding="utf-8")

    with pytest.raises(FileExistsError):
        _module("finalize_identity_reviews").finalize_reviews(
            packet, _completed_reviews(packet), output
        )

    assert output.read_text(encoding="utf-8") == "competitor"


def test_finalize_publication_race_keeps_competitor_and_cleans_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    output = tmp_path / "canonical.csv"
    module = _module("finalize_identity_reviews")

    def race(source_path: Path, target: Path) -> None:
        del source_path
        target.write_text("competitor", encoding="utf-8")
        raise FileExistsError("race")

    monkeypatch.setattr(module, "_publish_file_no_replace", race)

    with pytest.raises(FileExistsError, match="race"):
        module.finalize_reviews(packet, _completed_reviews(packet), output)

    assert output.read_text(encoding="utf-8") == "competitor"
    assert not list(tmp_path.glob(".canonical.csv-staging-*"))


def test_finalize_chmod_failure_cleans_staging_without_removing_competitor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    output = tmp_path / "canonical.csv"
    module = _module("finalize_identity_reviews")
    original_chmod = module.os.chmod

    def fail_staging_chmod(path: Path, mode: int) -> None:
        if Path(path).name.startswith(".canonical.csv-staging-") and mode == 0o700:
            output.write_text("competitor", encoding="utf-8")
            raise PermissionError("injected chmod failure")
        original_chmod(path, mode)

    monkeypatch.setattr(module.os, "chmod", fail_staging_chmod)

    with pytest.raises(PermissionError, match="injected chmod failure"):
        module.finalize_reviews(packet, _completed_reviews(packet), output)

    assert output.read_text(encoding="utf-8") == "competitor"
    assert not list(tmp_path.glob(".canonical.csv-staging-*"))


def test_finalize_cli_handles_circular_symlink_without_traceback_or_output(
    tmp_path: Path,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    reviews = _completed_reviews(packet)
    loop = tmp_path / "loop"
    try:
        loop.symlink_to(loop, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("circular symlinks are unavailable on this platform")
    reviews[2] = (reviews[2][0], loop / "review.csv")
    output = tmp_path / "canonical.csv"

    result = subprocess.run(
        [
            sys.executable,
            str(FINALIZE_SCRIPT),
            "--packet",
            str(packet),
            "--output",
            str(output),
            *[
                argument
                for reviewer, path in reviews
                for argument in ("--review", f"{reviewer}={path}")
            ],
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith("scores=failed reason=")
    assert "Traceback" not in result.stderr
    assert not output.exists()


def test_finalize_cli_requires_exactly_three_repeated_assignments_and_prints_provenance(
    tmp_path: Path,
) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    packet = tmp_path / "packet"
    _module("build_identity_review_packet").build_review_packet(
        source, artifacts, packet, "fixed-seed"
    )
    reviews = _completed_reviews(packet)
    output = tmp_path / "canonical.csv"
    result = subprocess.run(
        [
            sys.executable,
            str(FINALIZE_SCRIPT),
            "--packet",
            str(packet),
            "--output",
            str(output),
            *[
                argument
                for reviewer, path in reviews
                for argument in ("--review", f"{reviewer}={path}")
            ],
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert result.stdout == (
        "scores=normalized rows=15 reviewers=3 runs=5 human_review_provenance=unverified\n"
    )
    assert result.stderr == ""
    assert output.is_file()


def test_build_cli_exists_and_accepts_optional_seed(tmp_path: Path) -> None:
    source, artifacts, _ = _complete_artifacts(tmp_path)
    output = tmp_path / "packet"
    result = subprocess.run(
        [
            sys.executable,
            str(BUILD_SCRIPT),
            "--source",
            str(source),
            "--artifacts",
            str(artifacts),
            "--output",
            str(output),
            "--seed",
            "fixed-seed",
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "fixed-seed" not in result.stdout + result.stderr
    assert output.is_dir()
