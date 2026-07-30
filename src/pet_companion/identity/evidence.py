"""Public identity bake-off evidence primitives."""

from __future__ import annotations

import csv
from collections import defaultdict
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

FIELDS = (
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
)
SCORE_FIELDS = FIELDS[2:8]


class EvidenceError(ValueError):
    """Raised when identity evidence is malformed or incomplete."""


@dataclass(frozen=True)
class ScoreEvidence:
    """Validated scoring evidence from one immutable file snapshot."""

    passes: int
    row_count: int
    run_ids: frozenset[str]
    reviewers: frozenset[str]


def score_row(scores: list[int]) -> dict[str, int | bool]:
    if len(scores) != 6 or any(
        not isinstance(score, int)
        or isinstance(score, bool)
        or score < 0
        or score > 2
        for score in scores
    ):
        raise ValueError("six integer scores in the range 0..2 are required")

    total = sum(scores)
    return {
        "total": total,
        "pass": total >= 9 and scores[2] > 0 and scores[5] > 0,
    }


def _parse_integer(value: str | None, field: str, row_number: int) -> int:
    try:
        return int(value.strip()) if value is not None else int("")
    except ValueError as error:
        raise EvidenceError(
            f"row {row_number}: {field} must be an integer"
        ) from error


def _validate_rows(
    rows: list[dict[str, str | None]],
) -> ScoreEvidence:
    if not rows:
        raise EvidenceError("identity-scores.csv has no review rows")
    if len(rows) != 15:
        raise EvidenceError(
            "identity bake-off requires exactly 15 review rows"
        )

    seen: set[tuple[str, str]] = set()
    reviewers_by_run: defaultdict[str, set[str]] = defaultdict(set)
    pass_count = 0

    for row_number, row in enumerate(rows, start=2):
        if None in row:
            raise EvidenceError(
                f"row {row_number}: unexpected extra value"
            )

        run_id = (row.get("run_id") or "").strip()
        reviewer = (row.get("reviewer") or "").strip()
        if not run_id:
            raise EvidenceError(
                f"row {row_number}: run_id must not be empty"
            )
        if not reviewer:
            raise EvidenceError(
                f"row {row_number}: reviewer must not be empty"
            )

        key = (run_id, reviewer)
        if key in seen:
            raise EvidenceError(
                f"row {row_number}: duplicate run_id and reviewer: "
                f"{run_id}, {reviewer}"
            )
        seen.add(key)
        reviewers_by_run[run_id].add(reviewer)

        raw_scores = [
            _parse_integer(row.get(field), field, row_number)
            for field in SCORE_FIELDS
        ]
        try:
            computed = score_row(raw_scores)
        except ValueError as error:
            raise EvidenceError(f"row {row_number}: {error}") from error

        supplied_total = _parse_integer(
            row.get("total"),
            "total",
            row_number,
        )
        if supplied_total != computed["total"]:
            raise EvidenceError(
                f"row {row_number}: stale total; "
                f"expected {computed['total']}"
            )

        raw_pass = (row.get("pass") or "").strip().lower()
        if raw_pass not in {"true", "false"}:
            raise EvidenceError(
                f"row {row_number}: pass must be true or false"
            )
        supplied_pass = raw_pass == "true"
        if supplied_pass is not computed["pass"]:
            expected = str(computed["pass"]).lower()
            raise EvidenceError(
                f"row {row_number}: stale pass; expected {expected}"
            )
        pass_count += int(bool(computed["pass"]))

    if len(reviewers_by_run) != 5:
        raise EvidenceError("identity bake-off requires exactly 5 runs")

    reviewer_sets = list(reviewers_by_run.values())
    if any(len(reviewers) != 3 for reviewers in reviewer_sets):
        raise EvidenceError(
            "each run requires exactly 3 distinct reviewers"
        )
    expected_reviewers = reviewer_sets[0]
    if any(
        reviewers != expected_reviewers
        for reviewers in reviewer_sets[1:]
    ):
        raise EvidenceError(
            "all runs must use the same three reviewers"
        )

    return ScoreEvidence(
        passes=pass_count,
        row_count=len(rows),
        run_ids=frozenset(reviewers_by_run),
        reviewers=frozenset(expected_reviewers),
    )


def read_score_evidence(path: Path) -> ScoreEvidence:
    """Read and validate a score CSV from exactly one byte snapshot."""

    try:
        score_bytes = path.read_bytes()
    except OSError as error:
        raise EvidenceError(
            f"cannot read scores file {path}: {error}"
        ) from error

    try:
        score_text = score_bytes.decode("utf-8")
    except UnicodeError as error:
        raise EvidenceError(
            "scores CSV must be valid UTF-8"
        ) from error

    try:
        with StringIO(score_text, newline="") as input_file:
            reader = csv.DictReader(input_file, strict=True)
            if tuple(reader.fieldnames or ()) != FIELDS:
                raise EvidenceError(
                    f"CSV fields must be exactly: {','.join(FIELDS)}"
                )
            rows = list(reader)
    except csv.Error as error:
        raise EvidenceError(f"invalid scores CSV: {error}") from error

    return _validate_rows(rows)
