from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pet_companion.identity.evidence import (
    FIELDS,
    SCORE_FIELDS,
    EvidenceError,
    ScoreEvidence,
    read_score_evidence,
    score_row,
)

DEFAULT_SCORES_PATH = Path("docs/validation/identity-scores.csv")

__all__ = [
    "FIELDS",
    "SCORE_FIELDS",
    "EvidenceError",
    "ScoreEvidence",
    "read_score_evidence",
    "score_row",
]


def _score_file(path: Path) -> tuple[int, int]:
    """Compatibility wrapper for earlier callers."""

    evidence = read_score_evidence(path)
    return evidence.passes, evidence.row_count


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate and score the identity bake-off")
    parser.add_argument("--scores", type=Path, default=DEFAULT_SCORES_PATH)
    args = parser.parse_args(argv)

    try:
        evidence = read_score_evidence(args.scores)
    except EvidenceError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    ratio = evidence.passes / evidence.row_count
    print(
        f"passes={evidence.passes} rows={evidence.row_count} "
        f"ratio={ratio:.3f}"
    )
    return 0 if ratio >= 0.8 else 1


if __name__ == "__main__":
    raise SystemExit(main())
