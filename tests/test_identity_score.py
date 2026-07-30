import csv
import importlib.util
import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import ModuleType

import pytest

from pet_companion.identity import evidence as identity_evidence

REPO_ROOT = Path(__file__).parents[1]
SCORE_SCRIPT = REPO_ROOT / "scripts" / "score_identity_bakeoff.py"
EVIDENCE_MODULE = (
    REPO_ROOT
    / "src"
    / "pet_companion"
    / "identity"
    / "evidence.py"
)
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
SCORE_FIELDS = [
    "face_eyes",
    "ears",
    "coat_anchors",
    "body",
    "accessories",
    "cross_view",
]


def _load_score_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("score_identity_bakeoff", SCORE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


score_identity_bakeoff = _load_score_script()


def test_public_identity_evidence_module_exists() -> None:
    assert EVIDENCE_MODULE.is_file()


def test_score_cli_reexports_public_evidence_api() -> None:
    assert (
        score_identity_bakeoff.EvidenceError
        is identity_evidence.EvidenceError
    )
    assert score_identity_bakeoff.score_row is identity_evidence.score_row
    assert (
        score_identity_bakeoff.ScoreEvidence
        is identity_evidence.ScoreEvidence
    )
    assert (
        score_identity_bakeoff.read_score_evidence
        is identity_evidence.read_score_evidence
    )


def test_score_row_requires_both_identity_anchors() -> None:
    result = score_identity_bakeoff.score_row([2, 2, 0, 2, 2, 2])

    assert result == {"total": 10, "pass": False}


def test_score_row_requires_cross_view_anchor() -> None:
    result = score_identity_bakeoff.score_row([2, 2, 2, 2, 2, 0])

    assert result == {"total": 10, "pass": False}


def test_score_row_uses_nine_point_threshold() -> None:
    assert score_identity_bakeoff.score_row([2, 2, 1, 2, 1, 1]) == {
        "total": 9,
        "pass": True,
    }
    assert score_identity_bakeoff.score_row([2, 2, 1, 1, 1, 1]) == {
        "total": 8,
        "pass": False,
    }


@pytest.mark.parametrize(
    "scores",
    [
        [],
        [2, 2, 2, 2, 2],
        [2, 2, 2, 2, 2, 2, 2],
        [2, 2, 2, 2, 2, True],
        [2, 2, 2, 2, 2, 1.0],
        [2, 2, 2, 2, 2, "1"],
        [2, 2, 2, 2, 2, -1],
        [2, 2, 2, 2, 2, 3],
    ],
)
def test_score_row_rejects_invalid_score_vectors(scores: list[object]) -> None:
    with pytest.raises(
        ValueError,
        match="^six integer scores in the range 0\\.\\.2 are required$",
    ):
        score_identity_bakeoff.score_row(scores)


def _review_rows(pass_count: int = 12) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    index = 0
    for run_number in range(1, 6):
        for reviewer in ("reviewer-a", "reviewer-b", "reviewer-c"):
            scores = [2, 2, 1, 2, 1, 1] if index < pass_count else [2, 2, 0, 2, 2, 2]
            computed = score_identity_bakeoff.score_row(scores)
            row = {
                "run_id": f"run-{run_number}",
                "reviewer": reviewer,
                **{
                    field: str(score)
                    for field, score in zip(SCORE_FIELDS, scores, strict=True)
                },
                "total": str(computed["total"]),
                "pass": str(computed["pass"]).lower(),
            }
            rows.append(row)
            index += 1
    return rows


def _write_scores(
    path: Path,
    rows: list[dict[str, str]],
    *,
    fields: list[str] | None = None,
) -> None:
    selected_fields = fields or FIELDS
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=selected_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def test_read_score_evidence_returns_one_frozen_file_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "scores.csv"
    _write_scores(path, _review_rows(pass_count=12))
    original_open = Path.open
    open_count = 0

    def counted_open(
        selected_path: Path,
        *args: object,
        **kwargs: object,
    ):
        nonlocal open_count
        if selected_path == path:
            open_count += 1
        return original_open(selected_path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted_open)
    read_score_evidence = getattr(
        identity_evidence,
        "read_score_evidence",
        None,
    )
    assert callable(read_score_evidence)

    evidence = read_score_evidence(path)

    assert open_count == 1
    assert evidence.passes == 12
    assert evidence.row_count == 15
    assert evidence.run_ids == frozenset(
        f"run-{number}" for number in range(1, 6)
    )
    assert evidence.reviewers == frozenset(
        {"reviewer-a", "reviewer-b", "reviewer-c"}
    )
    with pytest.raises(FrozenInstanceError):
        evidence.passes = 0


def _run_score(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCORE_SCRIPT), "--scores", str(path)],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def test_cli_accepts_complete_bakeoff_at_eighty_percent(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    _write_scores(path, _review_rows(pass_count=12))

    result = _run_score(path)

    assert result.returncode == 0
    assert result.stdout == "passes=12 rows=15 ratio=0.800\n"
    assert result.stderr == ""


def test_cli_returns_one_for_valid_bakeoff_below_threshold(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    _write_scores(path, _review_rows(pass_count=11))

    result = _run_score(path)

    assert result.returncode == 1
    assert result.stdout == "passes=11 rows=15 ratio=0.733\n"
    assert result.stderr == ""


def test_cli_rejects_header_only_evidence(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    _write_scores(path, [])

    result = _run_score(path)

    assert result.returncode == 2
    assert "no review rows" in result.stderr


def test_cli_rejects_non_utf8_evidence_cleanly(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    path.write_bytes(b"\xff")

    result = _run_score(path)

    assert result.returncode == 2
    assert "scores CSV must be valid UTF-8" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_rejects_incomplete_bakeoff(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    _write_scores(path, _review_rows()[:-3])

    result = _run_score(path)

    assert result.returncode == 2
    assert "exactly 15 review rows" in result.stderr


def test_cli_rejects_duplicate_run_and_reviewer(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    rows = _review_rows()
    rows[-1] = rows[0].copy()
    _write_scores(path, rows)

    result = _run_score(path)

    assert result.returncode == 2
    assert "duplicate run_id and reviewer" in result.stderr


@pytest.mark.parametrize(("column", "stale_value"), [("total", "12"), ("pass", "false")])
def test_cli_rejects_stale_computed_fields(
    tmp_path: Path,
    column: str,
    stale_value: str,
) -> None:
    path = tmp_path / "scores.csv"
    rows = _review_rows()
    rows[0][column] = stale_value
    _write_scores(path, rows)

    result = _run_score(path)

    assert result.returncode == 2
    assert f"stale {column}" in result.stderr


def test_cli_rejects_extra_field(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    rows = _review_rows()
    for row in rows:
        row["notes"] = ""
    _write_scores(path, rows, fields=[*FIELDS, "notes"])

    result = _run_score(path)

    assert result.returncode == 2
    assert "CSV fields must be exactly" in result.stderr


def test_cli_rejects_unexpected_trailing_cell(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    rows = _review_rows()
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(FIELDS)
        for index, row in enumerate(rows):
            values = [row[field] for field in FIELDS]
            writer.writerow([*values, "unexpected"] if index == 0 else values)

    result = _run_score(path)

    assert result.returncode == 2
    assert "unexpected extra value" in result.stderr


def test_cli_rejects_missing_field(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    _write_scores(path, _review_rows(), fields=[field for field in FIELDS if field != "ears"])

    result = _run_score(path)

    assert result.returncode == 2
    assert "CSV fields must be exactly" in result.stderr


@pytest.mark.parametrize(
    ("column", "value", "message"),
    [
        ("run_id", "  ", "run_id must not be empty"),
        ("reviewer", "", "reviewer must not be empty"),
        ("face_eyes", "one", "face_eyes must be an integer"),
        ("ears", "3", "six integer scores in the range 0..2 are required"),
    ],
)
def test_cli_rejects_invalid_raw_fields(
    tmp_path: Path,
    column: str,
    value: str,
    message: str,
) -> None:
    path = tmp_path / "scores.csv"
    rows = _review_rows()
    rows[0][column] = value
    _write_scores(path, rows)

    result = _run_score(path)

    assert result.returncode == 2
    assert message in result.stderr


def test_cli_rejects_reviewer_set_drift_between_runs(tmp_path: Path) -> None:
    path = tmp_path / "scores.csv"
    rows = _review_rows()
    rows[-1]["reviewer"] = "reviewer-d"
    _write_scores(path, rows)

    result = _run_score(path)

    assert result.returncode == 2
    assert "same three reviewers" in result.stderr
