from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pet_companion.identity.artifact_evidence import verify_identity_artifacts
from pet_companion.identity.evidence import (
    EvidenceError,
    read_score_evidence,
)

DEFAULT_SOURCE_PATH = Path("tests/fixtures/identity/synthetic-cat-source.png")
DEFAULT_ARTIFACTS_PATH = Path("artifacts/identity-bakeoff")
DEFAULT_SCORES_PATH = Path("docs/validation/identity-scores.csv")


class GateFailure(EvidenceError):
    pass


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
    artifact_evidence = verify_identity_artifacts(source_path, artifacts_path)
    artifact_run_ids = set(artifact_evidence.run_ids)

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
        artifact_evidence.source_sha256,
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
