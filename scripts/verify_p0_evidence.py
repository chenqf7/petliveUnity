"""Independently verify one sealed P0 engineering evidence session."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pet_companion.validation.p0_evidence import (
    EvidenceError,
    IncompleteEvidenceError,
    verify_completed_session,
)

SUCCESS = (
    "p0_engineering_evidence=passed behavior_runs=20 identity_runs=5 "
    "identity_views=15 editmode=passed playmode=passed "
    "gate1=waiting_for_human product_gate=no_go"
)
INCOMPLETE = "p0_engineering_evidence=incomplete gate1=not_evaluated product_gate=no_go"


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Independently verify a sealed P0 engineering evidence session"
    )
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        verify_completed_session(args.session, args.repository)
    except IncompleteEvidenceError:
        print(INCOMPLETE)
        return 1
    except (EvidenceError, OSError, ValueError):
        print("p0_engineering_evidence=untrusted product_gate=no_go", file=sys.stderr)
        return 2
    print(SUCCESS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
