"""Normalize three human-completed blind reviews into canonical score evidence."""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Sequence
from io import StringIO
from pathlib import Path

from pet_companion.identity.evidence import (
    FIELDS,
    SCORE_FIELDS,
    EvidenceError,
    read_score_evidence,
    score_row,
)

LABELS = tuple("ABCDE")
BLIND_FIELDS = ("blind_id", *SCORE_FIELDS)


def _require_safe_regular_file(path: Path, description: str) -> bytes:
    try:
        metadata = path.lstat()
    except FileNotFoundError as error:
        raise EvidenceError(f"{description} does not exist") from error
    except OSError as error:
        raise EvidenceError(f"cannot inspect {description}") from error
    if stat.S_ISLNK(metadata.st_mode):
        raise EvidenceError(f"{description} must not be a symlink")
    if not stat.S_ISREG(metadata.st_mode):
        raise EvidenceError(f"{description} must be a regular file")
    try:
        if path.parent.resolve(strict=True) != Path(os.path.abspath(path.parent)):
            raise EvidenceError(f"{description} parent must not use symlinks")
        return path.read_bytes()
    except EvidenceError:
        raise
    except RuntimeError as error:
        raise EvidenceError(f"{description} parent must not use symlinks") from error
    except OSError as error:
        raise EvidenceError(f"cannot read {description}") from error


def _require_safe_packet(packet_dir: Path) -> None:
    try:
        metadata = packet_dir.lstat()
    except FileNotFoundError as error:
        raise EvidenceError("review packet does not exist") from error
    except OSError as error:
        raise EvidenceError("cannot inspect review packet") from error
    if stat.S_ISLNK(metadata.st_mode):
        raise EvidenceError("review packet must not be a symlink")
    if not stat.S_ISDIR(metadata.st_mode):
        raise EvidenceError("review packet must be a directory")
    try:
        if packet_dir.parent.resolve(strict=True) != Path(os.path.abspath(packet_dir.parent)):
            raise EvidenceError("review packet parent must not use symlinks")
    except (OSError, RuntimeError) as error:
        raise EvidenceError("cannot inspect review packet parent") from error


def _load_blind_map(packet_dir: Path) -> dict[str, str]:
    _require_safe_packet(packet_dir)
    map_path = packet_dir / "blind-map.json"
    map_bytes = _require_safe_regular_file(map_path, "blind map")
    if map_path.stat().st_mode & 0o777 != 0o600:
        raise EvidenceError("blind map must have mode 0600")
    try:
        value = json.loads(map_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
        raise EvidenceError("blind map must be valid UTF-8 JSON") from error
    if not isinstance(value, dict) or tuple(value) != LABELS:
        raise EvidenceError("blind map must contain exactly A through E in order")
    run_ids = list(value.values())
    if any(
        not isinstance(run_id, str) or not run_id or run_id != run_id.strip() for run_id in run_ids
    ) or len(set(run_ids)) != len(LABELS):
        raise EvidenceError("blind map must contain five distinct non-empty run IDs")
    return value


def _validate_reviewer_ids(reviews: Sequence[tuple[str, Path]]) -> None:
    if len(reviews) != 3:
        raise EvidenceError("exactly three distinct reviewer IDs are required")
    reviewer_ids = [reviewer_id for reviewer_id, _ in reviews]
    if (
        any(
            not isinstance(reviewer_id, str)
            or not reviewer_id
            or reviewer_id != reviewer_id.strip()
            or any(character in reviewer_id for character in "\r\n\x00")
            for reviewer_id in reviewer_ids
        )
        or len(set(reviewer_ids)) != 3
    ):
        raise EvidenceError("exactly three distinct reviewer IDs are required")


def _require_distinct_review_files(reviews: Sequence[tuple[str, Path]]) -> None:
    try:
        canonical_paths = [path.resolve(strict=False) for _, path in reviews]
    except RuntimeError as error:
        raise EvidenceError("completed review path must not use circular symlinks") from error
    if len(set(canonical_paths)) != 3:
        raise EvidenceError("exactly three distinct completed review files are required")
    identities: list[tuple[int, int]] = []
    for _, path in reviews:
        try:
            metadata = path.lstat()
        except OSError:
            continue
        if stat.S_ISREG(metadata.st_mode):
            identities.append((metadata.st_dev, metadata.st_ino))
    if len(set(identities)) != len(identities):
        raise EvidenceError("exactly three distinct completed review files are required")


def _read_completed_review(path: Path, reviewer_id: str) -> dict[str, list[int]]:
    review_bytes = _require_safe_regular_file(path, f"review for {reviewer_id}")
    try:
        review_text = review_bytes.decode("utf-8")
    except UnicodeError as error:
        raise EvidenceError(f"review for {reviewer_id} must be valid UTF-8") from error
    try:
        with StringIO(review_text, newline="") as input_file:
            reader = csv.DictReader(input_file, strict=True)
            if tuple(reader.fieldnames or ()) != BLIND_FIELDS:
                raise EvidenceError("review CSV fields must be exactly: " + ",".join(BLIND_FIELDS))
            rows = list(reader)
    except csv.Error as error:
        raise EvidenceError(f"review for {reviewer_id} is invalid CSV") from error

    by_label: dict[str, list[int]] = {}
    for row_number, row in enumerate(rows, start=2):
        if None in row:
            raise EvidenceError(
                f"review for {reviewer_id} row {row_number}: unexpected extra value"
            )
        blind_id = row.get("blind_id") or ""
        if blind_id in by_label:
            raise EvidenceError(f"review for {reviewer_id}: duplicate blind_id {blind_id}")
        raw_scores = [row.get(field) for field in SCORE_FIELDS]
        if any(value not in {"0", "1", "2"} for value in raw_scores):
            raise EvidenceError(
                f"review for {reviewer_id} row {row_number}: "
                "six integer scores in the range 0..2 are required"
            )
        scores = [int(value) for value in raw_scores if value is not None]
        try:
            score_row(scores)
        except ValueError as error:
            raise EvidenceError(f"review for {reviewer_id} row {row_number}: {error}") from error
        by_label[blind_id] = scores

    if set(by_label) != set(LABELS) or len(rows) != len(LABELS):
        raise EvidenceError(f"review for {reviewer_id} must score A through E exactly once")
    return by_label


def _canonical_csv_bytes(
    blind_map: dict[str, str],
    reviews: Sequence[tuple[str, Path]],
) -> bytes:
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    for reviewer_id, review_path in reviews:
        scores_by_label = _read_completed_review(review_path, reviewer_id)
        for label in LABELS:
            scores = scores_by_label[label]
            computed = score_row(scores)
            writer.writerow(
                {
                    "run_id": blind_map[label],
                    "reviewer": reviewer_id,
                    **dict(zip(SCORE_FIELDS, scores, strict=True)),
                    "total": computed["total"],
                    "pass": str(computed["pass"]).lower(),
                }
            )
    return output.getvalue().encode("utf-8")


def _prepare_output_parent(output_path: Path) -> None:
    if output_path.name in {"", ".", ".."}:
        raise ValueError("canonical score output is unsafe")
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        metadata = output_path.parent.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise ValueError("output parent must not use symlinks")
        if not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("output parent must be a directory")
        if output_path.parent.resolve(strict=True) != Path(os.path.abspath(output_path.parent)):
            raise ValueError("output parent must not use symlinks")
    except (FileExistsError, ValueError):
        raise
    except RuntimeError as error:
        raise ValueError("canonical score output is unsafe") from error
    except OSError as error:
        raise ValueError("canonical score output is unsafe") from error


def _raise_if_output_exists(output_path: Path) -> None:
    try:
        output_path.lstat()
    except FileNotFoundError:
        return
    raise FileExistsError(f"canonical score output already exists: {output_path}")


def _write_private_bytes(path: Path, payload: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.chmod(path, 0o600)


def _publish_file_no_replace(source: Path, target: Path) -> None:
    os.link(source, target, follow_symlinks=False)


def finalize_reviews(
    packet_dir: Path,
    reviews: Sequence[tuple[str, Path]],
    output_path: Path,
) -> Path:
    """Validate three human review snapshots and atomically publish canonical rows."""

    _validate_reviewer_ids(reviews)
    blind_map = _load_blind_map(packet_dir)
    _require_distinct_review_files(reviews)
    canonical_bytes = _canonical_csv_bytes(blind_map, reviews)
    _raise_if_output_exists(output_path)
    _prepare_output_parent(output_path)
    _raise_if_output_exists(output_path)

    staging_dir: Path | None = None
    try:
        staging_dir = Path(
            tempfile.mkdtemp(prefix=f".{output_path.name}-staging-", dir=output_path.parent)
        )
        os.chmod(staging_dir, 0o700)
        staging_file = staging_dir / output_path.name
        _write_private_bytes(staging_file, canonical_bytes)
        evidence = read_score_evidence(staging_file)
        if (
            evidence.row_count != 15
            or evidence.run_ids != frozenset(blind_map.values())
            or evidence.reviewers != frozenset(reviewer for reviewer, _ in reviews)
        ):
            raise EvidenceError("normalized score evidence does not match supplied reviews")
        _raise_if_output_exists(output_path)
        _publish_file_no_replace(staging_file, output_path)
        return output_path
    finally:
        if staging_dir is not None:
            shutil.rmtree(staging_dir, ignore_errors=True)


def _parse_review(value: str) -> tuple[str, Path]:
    reviewer_id, separator, raw_path = value.partition("=")
    if not separator or not raw_path:
        raise argparse.ArgumentTypeError("reviews must use REVIEWER_ID=CSV_PATH")
    return reviewer_id, Path(raw_path)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Normalize three blind identity reviews")
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--review", type=_parse_review, action="append", required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        finalize_reviews(args.packet, args.review, args.output)
    except (EvidenceError, FileExistsError, OSError, ValueError) as error:
        print(f"scores=failed reason={error}", file=sys.stderr)
        return 2
    print("scores=normalized rows=15 reviewers=3 runs=5 human_review_provenance=unverified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
