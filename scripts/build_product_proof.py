"""Build one private product-proof sidecar from supplied owner media."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pet_companion.identity.evidence import EvidenceError
from pet_companion.validation.product_proof import build_product_proof


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build private product-proof evidence")
    parser.add_argument("--engineering-session", type=Path, required=True)
    parser.add_argument("--gate1-session", type=Path)
    parser.add_argument("--authorization-record", type=Path)
    parser.add_argument("--owner-review-record", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--bundle-dir", type=Path)
    parser.add_argument("--playmode-xml", type=Path)
    parser.add_argument("--recording", type=Path)
    parser.add_argument("--checklist", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as error:
        return int(error.code) if isinstance(error.code, int) else 2
    try:
        build_product_proof(
            engineering_session=args.engineering_session,
            gate1_session=args.gate1_session,
            authorization_record=args.authorization_record,
            owner_review_record=args.owner_review_record,
            source=args.source,
            bundle_dir=args.bundle_dir,
            playmode_xml=args.playmode_xml,
            recording=args.recording,
            checklist=args.checklist,
            output_dir=args.output_dir,
            repository_root=Path.cwd(),
        )
    except (EvidenceError, OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
