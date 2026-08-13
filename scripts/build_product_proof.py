"""Build a private product-proof sidecar from a clean committed runtime."""

from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import BinaryIO

build_product_proof = None
EvidenceError = RuntimeError
_ARCHIVE_BOOTSTRAP = b"import runpy\nrunpy.run_module('product_worker',run_name='__main__')\n"
_UNTRUSTED = "product_proof=untrusted owner_confirmation=not_ready product_gate=no_go"


def _parser(*, worker: bool = False) -> argparse.ArgumentParser:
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
    if worker:
        parser.add_argument("--repository", type=Path, required=True)
        parser.add_argument("--runtime-commit", required=True)
    return parser


def _git_environment() -> dict[str, str]:
    allowed = ("PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
    environment = {key: os.environ[key] for key in allowed if key in os.environ}
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    environment["GIT_CONFIG_GLOBAL"] = os.devnull
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def _git(repository: Path, *arguments: str, text: bool = True) -> str | bytes:
    result = subprocess.run(
        ["git", "-C", os.fspath(repository), *arguments],
        check=True,
        capture_output=True,
        text=text,
        timeout=30,
        env=_git_environment(),
    )
    return result.stdout


def _clean_repository(candidate: Path) -> tuple[Path, str]:
    root = Path(str(_git(candidate, "rev-parse", "--show-toplevel")).strip()).resolve(strict=True)
    before = str(_git(root, "rev-parse", "HEAD")).strip()
    if _git(root, "status", "--porcelain", "--untracked-files=all"):
        raise RuntimeError("repository is dirty")
    after = str(_git(root, "rev-parse", "HEAD")).strip()
    if before != after or len(after) != 40:
        raise RuntimeError("repository changed")
    return root, after


def _runtime_files(committed_archive: bytes) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(committed_archive), mode="r:") as source:
        for member in source.getmembers():
            path = PurePosixPath(member.name)
            if (
                path.is_absolute()
                or not path.parts
                or any(part in {"", ".", ".."} for part in path.parts)
                or path.parts[0] not in {"scripts", "src", "contracts"}
                or not (member.isdir() or member.isreg())
            ):
                raise RuntimeError("unsafe committed runtime archive")
            if not member.isreg():
                continue
            extracted = source.extractfile(member)
            if extracted is None or member.name in files:
                raise RuntimeError("invalid committed runtime member")
            files[member.name] = extracted.read()
    return files


def _expected_runtime_archive(committed_archive: bytes) -> dict[str, bytes]:
    committed = _runtime_files(committed_archive)
    expected = {
        path.removeprefix("src/") if path.startswith("src/") else path: payload
        for path, payload in committed.items()
        if (
            (path.startswith("src/pet_companion/") and path.endswith(".py"))
            or path.startswith("contracts/")
        )
    }
    return {
        "__main__.py": _ARCHIVE_BOOTSTRAP,
        "product_worker.py": committed["scripts/build_product_proof.py"],
        **expected,
    }


def _validate_archive_bytes(archive_path: str | Path, expected: dict[str, bytes]) -> None:
    with zipfile.ZipFile(archive_path, "r") as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise RuntimeError("archive worker contains duplicate members")
        for name in names:
            path = PurePosixPath(name)
            if (
                path.is_absolute()
                or not path.parts
                or any(part in {"", ".", ".."} for part in path.parts)
            ):
                raise RuntimeError("archive worker contains an unsafe member")
        if set(names) != set(expected):
            raise RuntimeError("archive worker inventory differs from clean commit")
        if {name: archive.read(name) for name in names} != expected:
            raise RuntimeError("archive worker bytes differ from clean commit")


def _runtime_archive(committed_archive: bytes) -> BinaryIO:
    expected = _expected_runtime_archive(committed_archive)
    archive = tempfile.TemporaryFile()  # noqa: SIM115
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as output:
        for name, payload in expected.items():
            output.writestr(name, payload)
    archive.flush()
    os.fsync(archive.fileno())
    archive.seek(0)
    _validate_archive_bytes(f"/dev/fd/{archive.fileno()}", expected)
    os.fchmod(archive.fileno(), 0o400)
    read_only = os.open(f"/dev/fd/{archive.fileno()}", os.O_RDONLY)
    archive.close()
    return os.fdopen(read_only, "rb")


def _validate_archive_worker(repository: Path, commit: str) -> None:
    marker = os.fspath(Path(__file__))
    if not marker.startswith("/dev/fd/") or "/product_worker.py" not in marker:
        raise RuntimeError("archive worker is not executing from an inherited fd")
    archive_path = marker.split("/product_worker.py", 1)[0]
    root, current = _clean_repository(repository)
    if current != commit:
        raise RuntimeError("archive worker commit differs from clean repository")
    committed = _git(
        root,
        "archive",
        "--format=tar",
        commit,
        "--",
        "scripts",
        "src/pet_companion",
        "contracts",
        text=False,
    )
    assert isinstance(committed, bytes)
    _validate_archive_bytes(archive_path, _expected_runtime_archive(committed))


def _worker_argv(args: argparse.Namespace, repository: Path, commit: str) -> list[str]:
    values = [
        sys.executable,
        "-I",
        "-B",
        "runtime.zip",
        "--archive-worker",
        "--repository",
        os.fspath(repository),
        "--runtime-commit",
        commit,
    ]
    for field, option in (
        ("engineering_session", "--engineering-session"),
        ("gate1_session", "--gate1-session"),
        ("authorization_record", "--authorization-record"),
        ("owner_review_record", "--owner-review-record"),
        ("source", "--source"),
        ("bundle_dir", "--bundle-dir"),
        ("playmode_xml", "--playmode-xml"),
        ("recording", "--recording"),
        ("checklist", "--checklist"),
        ("output_dir", "--output-dir"),
    ):
        value = getattr(args, field)
        if value is not None:
            values.extend((option, os.path.abspath(value)))
    return values


def _public_main(argv: Sequence[str] | None = None) -> int:
    outer = argparse.ArgumentParser(add_help=False)
    outer.add_argument("--archive-worker", action="store_true")
    known, remaining = outer.parse_known_args(argv)
    if known.archive_worker:
        return _worker_main(remaining, enforce_archive=True)
    try:
        args = _parser().parse_args(remaining)
        repository, commit = _clean_repository(Path.cwd())
        committed = _git(
            repository,
            "archive",
            "--format=tar",
            commit,
            "--",
            "scripts",
            "src/pet_companion",
            "contracts",
            text=False,
        )
        assert isinstance(committed, bytes)
        archive = _runtime_archive(committed)
        worker = _worker_argv(args, repository, commit)
        worker[3] = f"/dev/fd/{archive.fileno()}"
        try:
            result = subprocess.run(
                worker,
                cwd=repository,
                env=_git_environment(),
                check=False,
                pass_fds=(archive.fileno(),),
                capture_output=True,
            )
        finally:
            archive.close()
        if result.returncode == 0 and result.stdout == result.stderr == b"":
            return 0
        if (
            result.returncode == 2
            and result.stdout == b""
            and result.stderr == f"{_UNTRUSTED}\n".encode()
        ):
            print(_UNTRUSTED, file=sys.stderr)
            return 2
        raise RuntimeError("archive worker violated its output contract")
    except Exception:  # noqa: BLE001
        print(_UNTRUSTED, file=sys.stderr)
        return 2


def _worker_main(
    argv: Sequence[str] | None = None,
    *,
    enforce_archive: bool = False,
) -> int:
    args = _parser(worker=enforce_archive).parse_args(argv)
    repository = args.repository if enforce_archive else Path.cwd()
    try:
        if enforce_archive:
            _validate_archive_worker(repository, args.runtime_commit)
        runtime = Path(__file__).resolve().parents[1]
        sys.path.insert(0, os.fspath(runtime))
        global EvidenceError, build_product_proof
        if build_product_proof is None:
            from pet_companion.identity.evidence import EvidenceError as ImportedEvidenceError
            from pet_companion.validation.product_proof import (
                build_product_proof as imported_build,
            )

            EvidenceError = ImportedEvidenceError
            build_product_proof = imported_build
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
            repository_root=repository,
        )
    except Exception:  # noqa: BLE001
        print(_UNTRUSTED, file=sys.stderr)
        return 2
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """In-process worker entry retained for unit tests."""

    try:
        return _worker_main(argv)
    except SystemExit as error:
        return int(error.code) if isinstance(error.code, int) else 2


if __name__ == "__main__":
    raise SystemExit(_public_main())
