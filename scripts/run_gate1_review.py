"""Seal three completed blind reviews in a private Gate 1 sidecar.

The executable entry point deliberately imports only the standard library until
it has exported a clean, committed copy of the runtime.  Project imports happen
only in the isolated worker process.
"""

from __future__ import annotations

import argparse
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import BinaryIO

# Test seams remain inert during public startup; the isolated worker replaces
# them with imports from its verified runtime snapshot.
run_gate1_review = None
parse_review_assignment = None
EvidenceError = RuntimeError

_ARCHIVE_BOOTSTRAP = (
    b"import runpy,sys\n"
    b"identity=sys.argv[1:2]==['--identity-verifier-worker']\n"
    b"identity and sys.argv.pop(1)\n"
    b"runpy.run_module('identity_verifier' if identity else 'gate_worker', run_name='__main__')\n"
)


def _parser(*, worker: bool) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Seal private Gate 1 review evidence")
    parser.add_argument("--engineering-session", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--review", action="append", required=True)
    if worker:
        parser.add_argument("--repository", type=Path, required=True)
        parser.add_argument("--runtime-commit")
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


def _export_runtime(repository: Path, commit: str, destination: Path) -> None:
    archive = _git(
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
    assert isinstance(archive, bytes)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
        members = source.getmembers()
        for member in members:
            path = PurePosixPath(member.name)
            if (
                path.is_absolute()
                or any(part in {"", ".", ".."} for part in path.parts)
                or not path.parts
                or path.parts[0] not in {"scripts", "src", "contracts"}
                or not (member.isdir() or member.isreg())
            ):
                raise RuntimeError("unsafe committed runtime archive")
            target = destination.joinpath(*path.parts)
            if member.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
                continue
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            extracted = source.extractfile(member)
            if extracted is None:
                raise RuntimeError("missing committed runtime member")
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(descriptor, "wb", closefd=False) as output:
                    shutil.copyfileobj(extracted, output)
                    output.flush()
                    os.fsync(output.fileno())
            finally:
                os.close(descriptor)
    for current, directories, files in os.walk(destination, topdown=False):
        if any(name == "__pycache__" or name.endswith(".pyc") for name in (*directories, *files)):
            raise RuntimeError("committed runtime contains bytecode")
        os.chmod(current, 0o700)


def _validate_isolated_runtime(runtime: Path, repository: Path, commit: str) -> None:
    root, current = _clean_repository(repository)
    if current != commit or Path.cwd().resolve(strict=True) != runtime:
        raise RuntimeError("isolated runtime binding is invalid")
    archive = _git(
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
    assert isinstance(archive, bytes)
    expected: dict[str, bytes | None] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
        for member in source.getmembers():
            if not (member.isdir() or member.isreg()):
                raise RuntimeError("isolated runtime archive is unsafe")
            if member.isdir():
                expected[member.name.rstrip("/")] = None
            else:
                extracted = source.extractfile(member)
                if extracted is None:
                    raise RuntimeError("isolated runtime member is missing")
                expected[member.name] = extracted.read()
    actual: set[str] = set()
    for current_path, directories, files in os.walk(runtime):
        current_directory = Path(current_path)
        if os.stat(current_directory).st_mode & 0o777 != 0o700:
            raise RuntimeError("isolated runtime directory permissions are invalid")
        for name in directories:
            actual.add((current_directory / name).relative_to(runtime).as_posix())
        for name in files:
            target = current_directory / name
            relative = target.relative_to(runtime).as_posix()
            if target.stat().st_mode & 0o777 != 0o600 or target.read_bytes() != expected.get(
                relative
            ):
                raise RuntimeError("isolated runtime file differs from clean commit")
            actual.add(relative)
    if actual != set(expected):
        raise RuntimeError("isolated runtime inventory differs from clean commit")


def _isolated_argv(args: argparse.Namespace, repository: Path) -> list[str]:
    values = [
        sys.executable,
        "-I",
        "-B",
        "scripts/run_gate1_review.py",
        "--isolated-worker",
        "--repository",
        os.fspath(repository),
        "--runtime-commit",
        args.runtime_commit,
        "--engineering-session",
        os.path.abspath(args.engineering_session),
        "--output-dir",
        os.path.abspath(args.output_dir),
    ]
    for review in args.review:
        reviewer, separator, raw_path = review.partition("=")
        if not separator or not reviewer or not raw_path:
            raise ValueError("reviews must use REVIEWER_ID=CSV_PATH")
        values.extend(("--review", f"{reviewer}={os.path.abspath(raw_path)}"))
    return values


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
    worker = committed["scripts/run_gate1_review.py"]
    identity = committed["scripts/verify_identity_bakeoff.py"]
    expected = {
        path.removeprefix("src/") if path.startswith("src/") else path: payload
        for path, payload in committed.items()
        if (
            (path.startswith("src/pet_companion/") and path.endswith(".py"))
            or path.startswith("contracts/")
            or (
                path.startswith("scripts/")
                and path.endswith(".py")
                and len(PurePosixPath(path).parts) == 2
            )
        )
    }
    return {
        "__main__.py": _ARCHIVE_BOOTSTRAP,
        "gate_worker.py": worker,
        "identity_verifier.py": identity,
        **expected,
    }


def _runtime_archive(committed_archive: bytes) -> BinaryIO:
    expected = _expected_runtime_archive(committed_archive)
    archive = tempfile.TemporaryFile()  # noqa: SIM115 - returned to caller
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
    if not marker.startswith("/dev/fd/") or "/gate_worker.py" not in marker:
        raise RuntimeError("archive worker is not executing from an inherited fd")
    archive_path = marker.split("/gate_worker.py", 1)[0]
    root, current = _clean_repository(repository)
    if current != commit:
        raise RuntimeError("archive worker commit differs from clean repository")
    committed = _git(root, "archive", "--format=tar", commit, text=False)
    assert isinstance(committed, bytes)
    expected: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(committed), mode="r:") as source:
        for member in source.getmembers():
            if not member.isreg():
                continue
            path = PurePosixPath(member.name)
            if not (
                (path.parts[:2] == ("src", "pet_companion") and path.suffix == ".py")
                or (path.parts[:1] == ("scripts",) and path.suffix == ".py")
                or path.parts[:1] == ("contracts",)
            ):
                continue
            extracted = source.extractfile(member)
            if extracted is not None:
                name = (
                    path.relative_to("src").as_posix()
                    if path.parts[0] == "src"
                    else path.as_posix()
                )
                expected[name] = extracted.read()
    expected_archive = {
        "__main__.py": _ARCHIVE_BOOTSTRAP,
        "gate_worker.py": expected["scripts/run_gate1_review.py"],
        "identity_verifier.py": expected["scripts/verify_identity_bakeoff.py"],
        **expected,
    }
    _validate_archive_bytes(archive_path, expected_archive)


def _validate_archive_bytes(archive_path: str | Path, expected_archive: dict[str, bytes]) -> None:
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
        if set(names) != set(expected_archive):
            raise RuntimeError("archive worker inventory differs from clean commit")
        actual = {name: archive.read(name) for name in names}
        if actual != expected_archive:
            raise RuntimeError("archive worker bytes differ from clean commit")


def _public_main(argv: Sequence[str] | None = None) -> int:
    outer = argparse.ArgumentParser(add_help=False)
    outer.add_argument("--isolated-worker", action="store_true")
    outer.add_argument("--archive-worker", action="store_true")
    known, remaining = outer.parse_known_args(argv)
    if known.isolated_worker:
        return _worker_main(remaining, enforce_runtime=True)
    if known.archive_worker:
        return _worker_main(remaining, enforce_runtime=False, enforce_archive=True)
    args = _parser(worker=False).parse_args(remaining)
    try:
        repository, commit = _clean_repository(Path.cwd())
        with tempfile.TemporaryDirectory(prefix="gate1-runtime-") as temporary:
            runtime = Path(temporary)
            os.chmod(runtime, 0o700)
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
            args.runtime_commit = commit
            archive = _runtime_archive(committed)
            worker_argv = _isolated_argv(args, repository)
            worker_argv[3:5] = [f"/dev/fd/{archive.fileno()}", "--archive-worker"]
            try:
                result = subprocess.run(
                    worker_argv,
                    cwd=runtime,
                    env=_git_environment(),
                    check=False,
                    pass_fds=(archive.fileno(),),
                )
            finally:
                archive.close()
            return result.returncode
    except (OSError, RuntimeError, subprocess.SubprocessError, tarfile.TarError):
        print(
            "gate1_sidecar=untrusted human_review_provenance=unverified product_gate=no_go",
            file=sys.stderr,
        )
        return 2


def _worker_main(
    argv: Sequence[str] | None = None,
    *,
    enforce_runtime: bool = False,
    enforce_archive: bool = False,
) -> int:
    runtime = Path(__file__).resolve().parents[1]
    args = _parser(worker="--repository" in (argv or ())).parse_args(argv)
    repository = args.repository if hasattr(args, "repository") else Path.cwd()
    if enforce_runtime:
        try:
            if args.runtime_commit is None:
                raise RuntimeError("isolated runtime commit is missing")
            _validate_isolated_runtime(runtime, repository, args.runtime_commit)
        except (OSError, RuntimeError, subprocess.SubprocessError, tarfile.TarError):
            print(
                "gate1_sidecar=untrusted human_review_provenance=unverified product_gate=no_go",
                file=sys.stderr,
            )
            return 2
    if enforce_archive:
        try:
            if args.runtime_commit is None:
                raise RuntimeError("archive worker commit is missing")
            _validate_archive_worker(repository, args.runtime_commit)
        except (
            OSError,
            RuntimeError,
            subprocess.SubprocessError,
            tarfile.TarError,
            zipfile.BadZipFile,
        ):
            print(
                "gate1_sidecar=untrusted human_review_provenance=unverified product_gate=no_go",
                file=sys.stderr,
            )
            return 2
    sys.path.insert(0, os.fspath(runtime / "src"))
    global EvidenceError, parse_review_assignment, run_gate1_review
    if run_gate1_review is None or parse_review_assignment is None:
        from pet_companion.identity.evidence import EvidenceError as ImportedEvidenceError
        from pet_companion.validation.gate1_review import (
            parse_review_assignment as imported_parse,
        )
        from pet_companion.validation.gate1_review import run_gate1_review as imported_run

        EvidenceError = ImportedEvidenceError
        parse_review_assignment = imported_parse
        run_gate1_review = imported_run
    try:
        reviews = [parse_review_assignment(value) for value in args.review]
        output = run_gate1_review(
            args.engineering_session,
            args.output_dir,
            reviews,
            repository,
        )
    except (EvidenceError, FileExistsError, OSError, ValueError):
        print(
            "gate1_sidecar=untrusted human_review_provenance=unverified product_gate=no_go",
            file=sys.stderr,
        )
        return 2
    print(
        f"gate1_sidecar=sealed session={output.name} "
        "human_review_provenance=unverified product_gate=no_go"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """In-process worker entry retained for unit-level callers."""

    return _worker_main(argv)


if __name__ == "__main__":
    raise SystemExit(_public_main())
