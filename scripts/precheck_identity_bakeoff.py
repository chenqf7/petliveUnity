from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pet_companion.identity.artifact_evidence import verify_identity_artifacts
from pet_companion.identity.evidence import EvidenceError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate identity artifacts without evaluating human-review Gate 1"
    )
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        evidence = verify_identity_artifacts(args.source, args.artifacts)
    except EvidenceError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    print(
        "artifact_evidence=passed runs=5 views=15 "
        f"source_sha256={evidence.source_sha256} gate1=not_evaluated"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
