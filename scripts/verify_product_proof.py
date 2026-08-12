"""Independently verify one sealed private product-proof sidecar."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pet_companion.identity.evidence import EvidenceError
from pet_companion.validation.product_proof import verify_product_proof_session

COMPLETE = "product_proof=complete owner_confirmation=required product_gate=no_go"
WAITING = "product_proof=waiting owner_confirmation=not_ready product_gate=no_go"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verify private product-proof evidence")
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--engineering-session", type=Path, required=True)
    parser.add_argument("--gate1-session", type=Path)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as error:
        return int(error.code) if isinstance(error.code, int) else 2
    try:
        outcome = verify_product_proof_session(
            args.session,
            args.engineering_session,
            args.repository,
            gate1_session=args.gate1_session,
        )
    except (EvidenceError, OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if outcome == "complete":
        print(COMPLETE)
        return 0
    if outcome == "waiting":
        print(WAITING)
        return 1
    print("error: product-proof verifier returned an invalid outcome", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
