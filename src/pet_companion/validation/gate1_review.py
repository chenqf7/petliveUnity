"""Build and independently verify private Gate 1 review sidecars."""

from __future__ import annotations

import base64
import ctypes
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal
from uuid import uuid4

from jsonschema import Draft202012Validator, ValidationError

from pet_companion.contracts import load_contract_schema
from pet_companion.identity.artifact_evidence import verify_identity_artifact_bytes
from pet_companion.identity.evidence import EvidenceError, read_score_evidence_bytes
from pet_companion.identity.review_packet import canonical_score_csv_bytes
from pet_companion.validation.p0_evidence import (
    EVIDENCE_FORMAT_CHECKER,
    RepositoryState,
    _read_only_git_environment,
    repository_state,
    verify_completed_session_snapshot,
)

SCHEMA_VERSION = "1.0"
MANIFEST_NAME = "manifest.json"
CANONICAL_PATH = "identity-scores.csv"
VERIFIER_OUTPUT_PATH = "final-verifier.txt"
RAW_PATHS = tuple(f"reviews/review-{number}.csv" for number in range(1, 4))
PASS_STATUS = "gate1_passed_provenance_unverified"
FAIL_STATUS = "gate1_failed"
_MAX_JSON_BYTES = 4 * 1024 * 1024
_MAX_REVIEW_BYTES = 1024 * 1024
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
_RENAME_EXCL = 0x00000004
_POST_ROOT_ANCHOR_HOOK: object | None = None
_POST_STAGING_CREATE_HOOK: object | None = None
_POST_MANIFEST_WRITE_HOOK: object | None = None
_POST_LEDGER_CAPTURE_HOOK: object | None = None
_POST_MANIFEST_PUBLISH_HOOK: object | None = None
_PRE_UNSEALED_LEDGER_HOOK: object | None = None
_PRE_INPUT_LEDGER_HOOK: object | None = None
_PRE_STAGING_LEDGER_HOOK: object | None = None
_PRE_RAW_LEDGER_HOOK: object | None = None


@dataclass(frozen=True)
class _FileSnapshot:
    device: int
    inode: int
    mode: int
    links: int
    size: int
    sha256: str


@dataclass(frozen=True)
class _TreeSnapshot:
    root: tuple[int, int, int]
    directories: tuple[tuple[str, int, int, int], ...]
    files: tuple[tuple[str, _FileSnapshot], ...]


@dataclass
class _DirectoryAnchor:
    path: Path
    descriptor: int
    device: int
    inode: int

    def verify(self) -> None:
        try:
            metadata = self.path.lstat()
            anchored = os.fstat(self.descriptor)
        except OSError as error:
            raise EvidenceError("anchored directory changed") from error
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISDIR(metadata.st_mode)
            or (metadata.st_dev, metadata.st_ino) != (self.device, self.inode)
            or (anchored.st_dev, anchored.st_ino) != (self.device, self.inode)
        ):
            raise EvidenceError("anchored directory changed")

    def close(self) -> None:
        descriptor = self.descriptor
        self.descriptor = -1
        if descriptor >= 0:
            os.close(descriptor)


@dataclass
class _TreeLedger:
    """One recursively anchored tree and the exact bytes read from those anchors."""

    root: _DirectoryAnchor
    directories: dict[str, tuple[int, int, int, int, tuple[str, ...]]]
    files: dict[str, tuple[bytes, _FileSnapshot]]

    @classmethod
    def capture(cls, root: _DirectoryAnchor, description: str) -> _TreeLedger:
        directories: dict[str, tuple[int, int, int, int, tuple[str, ...]]] = {}
        files: dict[str, tuple[bytes, _FileSnapshot]] = {}

        def visit(relative: str, descriptor: int) -> None:
            metadata = os.fstat(descriptor)
            names = tuple(sorted(os.listdir(descriptor)))
            directories[relative] = (
                descriptor,
                metadata.st_dev,
                metadata.st_ino,
                stat.S_IMODE(metadata.st_mode),
                names,
            )
            for name in names:
                if name in {"", ".", ".."} or "/" in name or "\\" in name:
                    raise EvidenceError(f"{description} contains an unsafe entry")
                child_relative = f"{relative}/{name}" if relative else name
                entry = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                if stat.S_ISDIR(entry.st_mode):
                    child = os.open(name, _directory_open_flags(), dir_fd=descriptor)
                    opened = os.fstat(child)
                    if (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino):
                        os.close(child)
                        raise EvidenceError(f"{description} directory changed while opening")
                    try:
                        visit(child_relative, child)
                    except BaseException:
                        os.close(child)
                        raise
                elif stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1:
                    payload, snapshot = _read_file_from_directory(
                        descriptor,
                        name,
                        f"{description} file",
                        _MAX_JSON_BYTES * 16,
                    )
                    files[child_relative] = (payload, snapshot)
                else:
                    raise EvidenceError(f"{description} contains an unsafe entry")

        root.verify()
        duplicate = os.dup(root.descriptor)
        try:
            visit("", duplicate)
        except BaseException:
            for descriptor, *_rest in directories.values():
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            raise
        root.verify()
        return cls(root, directories, files)

    def payload(self, relative: str) -> bytes:
        try:
            return self.files[relative][0]
        except KeyError as error:
            raise EvidenceError("anchored ledger file is missing") from error

    def revalidate(self, description: str) -> None:
        self.root.verify()
        for relative, (descriptor, device, inode, mode, names) in self.directories.items():
            current = os.fstat(descriptor)
            if (
                (current.st_dev, current.st_ino) != (device, inode)
                or stat.S_IMODE(current.st_mode) != mode
                or tuple(sorted(os.listdir(descriptor))) != names
            ):
                raise EvidenceError(f"{description} anchored directory changed")
            if relative:
                components = _relative_components(relative)
                parent_relative = "/".join(components[:-1])
                parent_descriptor = self.directories[parent_relative][0]
                public = os.stat(components[-1], dir_fd=parent_descriptor, follow_symlinks=False)
                if not stat.S_ISDIR(public.st_mode) or (public.st_dev, public.st_ino) != (
                    device,
                    inode,
                ):
                    raise EvidenceError(f"{description} directory binding changed")
            for name in names:
                child_relative = f"{relative}/{name}" if relative else name
                if child_relative not in self.files:
                    continue
                payload, expected = self.files[child_relative]
                actual_payload, actual = _read_file_from_directory(
                    descriptor,
                    name,
                    f"{description} file",
                    _MAX_JSON_BYTES * 16,
                )
                if actual != expected or actual_payload != payload:
                    raise EvidenceError(f"{description} anchored file changed")
        self.root.verify()

    def close(self) -> None:
        for descriptor, *_rest in self.directories.values():
            try:
                os.close(descriptor)
            except OSError:
                pass
        self.directories.clear()


def _read_file_from_directory(
    parent_descriptor: int,
    name: str,
    description: str,
    maximum: int,
) -> tuple[bytes, _FileSnapshot]:
    descriptor: int | None = None
    try:
        entry = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
        if stat.S_ISLNK(entry.st_mode) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise EvidenceError(f"{description} must be a single-link regular file")
        descriptor = os.open(
            name,
            os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent_descriptor,
        )
        before = os.fstat(descriptor)
        entry_state = (
            entry.st_dev,
            entry.st_ino,
            stat.S_IFMT(entry.st_mode),
            entry.st_nlink,
            stat.S_IMODE(entry.st_mode),
            entry.st_size,
            entry.st_ctime_ns,
        )
        before_state = (
            before.st_dev,
            before.st_ino,
            stat.S_IFMT(before.st_mode),
            before.st_nlink,
            stat.S_IMODE(before.st_mode),
            before.st_size,
            before.st_ctime_ns,
        )
        if before_state != entry_state:
            raise EvidenceError(f"{description} changed while opening")
        payload = bytearray()
        digest = hashlib.sha256()
        while True:
            chunk = os.read(descriptor, min(128 * 1024, maximum + 1 - len(payload)))
            if not chunk:
                break
            payload.extend(chunk)
            digest.update(chunk)
            if len(payload) > maximum:
                raise EvidenceError(f"{description} is too large")
        after = os.fstat(descriptor)
        public_after = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
        after_state = (
            after.st_dev,
            after.st_ino,
            stat.S_IFMT(after.st_mode),
            after.st_nlink,
            stat.S_IMODE(after.st_mode),
            after.st_size,
            after.st_ctime_ns,
        )
        public_after_state = (
            public_after.st_dev,
            public_after.st_ino,
            stat.S_IFMT(public_after.st_mode),
            public_after.st_nlink,
            stat.S_IMODE(public_after.st_mode),
            public_after.st_size,
            public_after.st_ctime_ns,
        )
        if (
            after_state != before_state
            or public_after_state != before_state
            or not stat.S_ISREG(after.st_mode)
            or not stat.S_ISREG(public_after.st_mode)
            or after.st_size != len(payload)
            or after.st_nlink != 1
            or public_after.st_nlink != 1
        ):
            raise EvidenceError(f"{description} changed while reading")
        return bytes(payload), _FileSnapshot(
            after.st_dev,
            after.st_ino,
            stat.S_IMODE(after.st_mode),
            after.st_nlink,
            after.st_size,
            digest.hexdigest(),
        )
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError(f"cannot read {description}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _invoke_hook(hook: object | None, *args: object) -> None:
    if hook is not None:
        hook(*args)  # type: ignore[operator]


def _utc_timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _strict_json_object(payload: bytes, description: str) -> dict[str, object]:
    if len(payload) > _MAX_JSON_BYTES:
        raise EvidenceError(f"{description} is too large")

    def object_hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise EvidenceError(f"{description} contains a duplicate field")
            result[key] = value
        return result

    def reject_constant(_value: str) -> object:
        raise EvidenceError(f"{description} contains a non-finite number")

    try:
        value = json.loads(payload, object_pairs_hook=object_hook, parse_constant=reject_constant)
    except EvidenceError:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
        raise EvidenceError(f"{description} is malformed") from error
    if not isinstance(value, dict):
        raise EvidenceError(f"{description} must contain an object")
    return value


def _safe_directory(path: Path, description: str) -> Path:
    try:
        absolute = Path(os.path.abspath(path.expanduser()))
        metadata = absolute.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise EvidenceError(f"{description} must be a non-symlink directory")
        if absolute.resolve(strict=True) != absolute:
            raise EvidenceError(f"{description} must not use symlinked parents")
        return absolute
    except EvidenceError:
        raise
    except (OSError, RuntimeError, RecursionError) as error:
        raise EvidenceError(f"cannot inspect {description}") from error


def _directory_open_flags() -> int:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory:
        raise EvidenceError("this platform cannot anchor directories safely")
    return os.O_RDONLY | os.O_CLOEXEC | nofollow | directory


def _open_existing_directory_anchor(path: Path, description: str) -> _DirectoryAnchor:
    absolute = Path(os.path.abspath(path.expanduser()))
    descriptor: int | None = None
    try:
        descriptor = os.open(os.path.sep, _directory_open_flags())
        for component in absolute.parts[1:]:
            metadata = os.stat(component, dir_fd=descriptor, follow_symlinks=False)
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise EvidenceError(f"{description} must not use symlinked components")
            child = os.open(component, _directory_open_flags(), dir_fd=descriptor)
            opened = os.fstat(child)
            if (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino):
                os.close(child)
                raise EvidenceError(f"{description} changed during traversal")
            os.close(descriptor)
            descriptor = child
        final = os.fstat(descriptor)
        public = absolute.lstat()
        if (
            stat.S_ISLNK(public.st_mode)
            or not stat.S_ISDIR(public.st_mode)
            or (public.st_dev, public.st_ino) != (final.st_dev, final.st_ino)
        ):
            raise EvidenceError(f"{description} binding changed")
        anchor = _DirectoryAnchor(absolute, descriptor, final.st_dev, final.st_ino)
        descriptor = None
        return anchor
    except EvidenceError:
        raise
    except (FileNotFoundError, NotADirectoryError) as error:
        raise EvidenceError(f"{description} must already exist") from error
    except (OSError, RuntimeError, RecursionError) as error:
        raise EvidenceError(f"cannot anchor {description}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _open_relative_directory(root_descriptor: int, components: Sequence[str]) -> int:
    descriptor = os.dup(root_descriptor)
    try:
        for component in components:
            if component in {"", ".", ".."} or "/" in component or "\\" in component:
                raise EvidenceError("anchored relative path is unsafe")
            child = os.open(component, _directory_open_flags(), dir_fd=descriptor)
            metadata = os.stat(component, dir_fd=descriptor, follow_symlinks=False)
            opened = os.fstat(child)
            if not stat.S_ISDIR(metadata.st_mode) or (metadata.st_dev, metadata.st_ino) != (
                opened.st_dev,
                opened.st_ino,
            ):
                os.close(child)
                raise EvidenceError("anchored directory component changed")
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _relative_components(relative: str) -> tuple[str, ...]:
    pure = PurePosixPath(relative)
    if (
        pure.is_absolute()
        or not pure.parts
        or any(part in {"", ".", ".."} for part in pure.parts)
        or "\\" in relative
    ):
        raise EvidenceError("anchored relative path is unsafe")
    return pure.parts


def _read_anchor_file(
    anchor: _DirectoryAnchor,
    relative: str,
    description: str,
    maximum: int,
) -> tuple[bytes, _FileSnapshot]:
    components = _relative_components(relative)
    parent_descriptor = _open_relative_directory(anchor.descriptor, components[:-1])
    descriptor: int | None = None
    try:
        entry = os.stat(components[-1], dir_fd=parent_descriptor, follow_symlinks=False)
        if stat.S_ISLNK(entry.st_mode) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise EvidenceError(f"{description} must be a single-link regular file")
        descriptor = os.open(
            components[-1],
            os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent_descriptor,
        )
        before = os.fstat(descriptor)
        if (before.st_dev, before.st_ino) != (entry.st_dev, entry.st_ino):
            raise EvidenceError(f"{description} changed while opening")
        payload = bytearray()
        digest = hashlib.sha256()
        while True:
            chunk = os.read(descriptor, min(128 * 1024, maximum + 1 - len(payload)))
            if not chunk:
                break
            payload.extend(chunk)
            digest.update(chunk)
            if len(payload) > maximum:
                raise EvidenceError(f"{description} is too large")
        after = os.fstat(descriptor)
        if (
            (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino)
            or after.st_size != len(payload)
            or after.st_nlink != 1
        ):
            raise EvidenceError(f"{description} changed while reading")
        anchor.verify()
        return bytes(payload), _FileSnapshot(
            after.st_dev,
            after.st_ino,
            stat.S_IMODE(after.st_mode),
            after.st_nlink,
            after.st_size,
            digest.hexdigest(),
        )
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError(f"cannot read {description}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent_descriptor)


def _open_anchor_file_descriptor(anchor: _DirectoryAnchor, relative: str, description: str) -> int:
    components = _relative_components(relative)
    parent = _open_relative_directory(anchor.descriptor, components[:-1])
    descriptor: int | None = None
    try:
        entry = os.stat(components[-1], dir_fd=parent, follow_symlinks=False)
        if stat.S_ISLNK(entry.st_mode) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise EvidenceError(f"{description} must be a single-link regular file")
        descriptor = os.open(
            components[-1],
            os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent,
        )
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino):
            raise EvidenceError(f"{description} changed while opening")
        anchor.verify()
        retained = descriptor
        descriptor = None
        return retained
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError(f"cannot open {description}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def _tree_snapshot_anchor(anchor: _DirectoryAnchor, description: str) -> _TreeSnapshot:
    anchor.verify()
    root_metadata = os.fstat(anchor.descriptor)
    directories: list[tuple[str, int, int, int]] = []
    files: list[tuple[str, _FileSnapshot]] = []
    try:
        for current, child_directories, child_files, directory_descriptor in os.fwalk(
            ".", topdown=True, follow_symlinks=False, dir_fd=anchor.descriptor
        ):
            child_directories.sort()
            child_files.sort()
            prefix = "" if current == "." else current.removeprefix("./")
            for name in child_directories:
                metadata = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
                if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                    raise EvidenceError(f"{description} contains an unsafe directory")
                relative = f"{prefix}/{name}" if prefix else name
                directories.append(
                    (
                        relative,
                        metadata.st_dev,
                        metadata.st_ino,
                        stat.S_IMODE(metadata.st_mode),
                    )
                )
            for name in child_files:
                relative = f"{prefix}/{name}" if prefix else name
                _payload, snapshot = _read_anchor_file(
                    anchor, relative, f"{description} file", _MAX_JSON_BYTES * 16
                )
                files.append((relative, snapshot))
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError(f"cannot inventory {description}") from error
    anchor.verify()
    return _TreeSnapshot(
        root=(root_metadata.st_dev, root_metadata.st_ino, stat.S_IMODE(root_metadata.st_mode)),
        directories=tuple(sorted(directories)),
        files=tuple(sorted(files)),
    )


def _repository_code_snapshot(
    repository: _DirectoryAnchor,
) -> tuple[tuple[str, _TreeSnapshot], ...]:
    snapshots: list[tuple[str, _TreeSnapshot]] = []
    for relative in ("src/pet_companion", "scripts", "contracts"):
        descriptor = _open_relative_directory(repository.descriptor, _relative_components(relative))
        metadata = os.fstat(descriptor)
        anchor = _DirectoryAnchor(
            repository.path / relative,
            descriptor,
            metadata.st_dev,
            metadata.st_ino,
        )
        try:
            snapshot = _tree_snapshot_anchor(anchor, f"repository {relative}")
            snapshots.append(
                (
                    relative,
                    _TreeSnapshot(
                        root=snapshot.root,
                        directories=tuple(
                            item
                            for item in snapshot.directories
                            if "__pycache__" not in PurePosixPath(item[0]).parts
                        ),
                        files=tuple(
                            item
                            for item in snapshot.files
                            if "__pycache__" not in PurePosixPath(item[0]).parts
                            and PurePosixPath(item[0]).suffix not in {".pyc", ".pyo"}
                            and (relative == "contracts" or PurePosixPath(item[0]).suffix == ".py")
                        ),
                    ),
                )
            )
        finally:
            anchor.close()
    repository.verify()
    return tuple(snapshots)


def _verify_runtime_sources(repository: _DirectoryAnchor, commit: str) -> None:
    relative_paths = (
        "src/pet_companion/validation/gate1_review.py",
        "src/pet_companion/identity/artifact_evidence.py",
        "src/pet_companion/identity/evidence.py",
        "src/pet_companion/identity/review_packet.py",
    )
    environment = _read_only_git_environment()
    for relative in relative_paths:
        retained, _snapshot = _read_anchor_file(
            repository, relative, "runtime source", _MAX_JSON_BYTES
        )
        try:
            committed = subprocess.run(
                ["git", "-C", os.fspath(repository.path), "show", f"{commit}:{relative}"],
                check=True,
                capture_output=True,
                timeout=10,
                cwd=repository.path,
                env=environment,
            ).stdout
        except (OSError, subprocess.SubprocessError) as error:
            raise EvidenceError("cannot verify runtime source provenance") from error
        if retained != committed:
            raise EvidenceError("runtime source differs from the selected clean commit")
    repository.verify()


def _git_worktree_root(repository_input: Path) -> Path:
    selected = _safe_directory(repository_input, "repository")
    environment = _read_only_git_environment()

    def resolve_once() -> Path:
        try:
            result = subprocess.run(
                ["git", "-C", os.fspath(selected), "rev-parse", "--show-toplevel"],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
                cwd=selected,
                env=environment,
            )
            output = result.stdout.strip()
            if not output:
                raise EvidenceError("repository must be inside a Git worktree")
            return _safe_directory(Path(output), "Git worktree root")
        except EvidenceError:
            raise
        except (OSError, subprocess.SubprocessError) as error:
            raise EvidenceError("repository must be inside a Git worktree") from error

    before = resolve_once()
    initial = repository_state(before)
    after = resolve_once()
    final = repository_state(after)
    if before != after or initial != final or final.dirty:
        raise EvidenceError("Git worktree changed during root resolution")
    return after


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _safe_output_parent(
    output_dir: Path, engineering: Path, repository: Path
) -> tuple[_DirectoryAnchor, str]:
    output = Path(os.path.abspath(output_dir.expanduser()))
    if output.name in {"", ".", ".."}:
        raise EvidenceError("Gate 1 output path is unsafe")
    if _is_within(output, engineering) or _is_within(output, repository):
        raise EvidenceError("Gate 1 output must be external to engineering evidence and Git")
    parent_path = Path(os.path.abspath(output.parent))
    if _is_within(parent_path, engineering) or _is_within(parent_path, repository):
        raise EvidenceError("Gate 1 output parent must be external")
    anchor = _open_existing_directory_anchor(parent_path, "Gate 1 output parent")
    try:
        anchor.verify()
        try:
            os.stat(output.name, dir_fd=anchor.descriptor, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError(f"Gate 1 output already exists: {output}")
        anchor.verify()
        return anchor, output.name
    except BaseException:
        anchor.close()
        raise


def _read_bound_file(path: Path, description: str, maximum: int) -> tuple[bytes, _FileSnapshot]:
    descriptor: int | None = None
    try:
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise EvidenceError(f"{description} must be a regular non-symlink file")
        if metadata.st_nlink != 1:
            raise EvidenceError(f"{description} must have exactly one hard link")
        if path.parent.resolve(strict=True) != Path(os.path.abspath(path.parent)):
            raise EvidenceError(f"{description} parent must not use symlinks")
        descriptor = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise EvidenceError(f"{description} binding is unsafe")
        if (before.st_dev, before.st_ino) != (metadata.st_dev, metadata.st_ino):
            raise EvidenceError(f"{description} changed while opening")
        chunks: list[bytes] = []
        size = 0
        digest = hashlib.sha256()
        while True:
            chunk = os.read(descriptor, min(128 * 1024, maximum + 1 - size))
            if not chunk:
                break
            size += len(chunk)
            if size > maximum:
                raise EvidenceError(f"{description} is too large")
            chunks.append(chunk)
            digest.update(chunk)
        after = os.fstat(descriptor)
        if (
            (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino)
            or after.st_size != size
            or after.st_nlink != 1
        ):
            raise EvidenceError(f"{description} changed while reading")
        snapshot = _FileSnapshot(
            device=after.st_dev,
            inode=after.st_ino,
            mode=stat.S_IMODE(after.st_mode),
            links=after.st_nlink,
            size=size,
            sha256=digest.hexdigest(),
        )
        return b"".join(chunks), snapshot
    except EvidenceError:
        raise
    except (OSError, RuntimeError, RecursionError) as error:
        raise EvidenceError(f"cannot read {description}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _mkdir_anchor(anchor: _DirectoryAnchor, relative: str, mode: int) -> None:
    components = _relative_components(relative)
    parent = _open_relative_directory(anchor.descriptor, components[:-1])
    try:
        os.mkdir(components[-1], mode, dir_fd=parent)
        descriptor = os.open(components[-1], _directory_open_flags(), dir_fd=parent)
        try:
            os.fchmod(descriptor, mode)
            metadata = os.fstat(descriptor)
            entry = os.stat(components[-1], dir_fd=parent, follow_symlinks=False)
            if (metadata.st_dev, metadata.st_ino) != (entry.st_dev, entry.st_ino):
                raise EvidenceError("created directory binding changed")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        anchor.verify()
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot create anchored directory") from error
    finally:
        os.close(parent)


def _write_anchor_file(anchor: _DirectoryAnchor, relative: str, payload: bytes) -> None:
    components = _relative_components(relative)
    parent = _open_relative_directory(anchor.descriptor, components[:-1])
    descriptor: int | None = None
    try:
        descriptor = os.open(
            components[-1],
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=parent,
        )
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fchmod(descriptor, 0o600)
        os.fsync(descriptor)
        metadata = os.fstat(descriptor)
        entry = os.stat(components[-1], dir_fd=parent, follow_symlinks=False)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or (metadata.st_dev, metadata.st_ino) != (entry.st_dev, entry.st_ino)
        ):
            raise EvidenceError("created file binding changed")
        os.fsync(parent)
        anchor.verify()
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot write anchored private file") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def _chmod_anchor_tree(anchor: _DirectoryAnchor) -> None:
    for _current, child_directories, child_files, descriptor in os.fwalk(
        ".", topdown=False, follow_symlinks=False, dir_fd=anchor.descriptor
    ):
        for name in child_files:
            metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise EvidenceError("staging contains an unsafe file")
            os.chmod(name, 0o400, dir_fd=descriptor, follow_symlinks=False)
        for name in child_directories:
            metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
                raise EvidenceError("staging contains an unsafe directory")
            os.chmod(name, 0o500, dir_fd=descriptor, follow_symlinks=False)
        os.fsync(descriptor)
    os.fchmod(anchor.descriptor, 0o700)
    os.fsync(anchor.descriptor)
    anchor.verify()


def _seal_known_ledger(
    ledger: _TreeLedger,
    expected_files: set[str],
    expected_directories: set[str],
) -> None:
    """Seal exactly the created staging entries through their retained fds."""

    if set(ledger.files) != expected_files or set(ledger.directories) != {
        "",
        *expected_directories,
    }:
        raise EvidenceError("Gate 1 staging inventory is not exact")
    ledger.revalidate("Gate 1 staging sidecar")
    for relative in sorted(ledger.files):
        components = _relative_components(relative)
        parent_relative = "/".join(components[:-1])
        parent = ledger.directories[parent_relative][0]
        os.chmod(components[-1], 0o400, dir_fd=parent, follow_symlinks=False)
        os.fsync(parent)
    for relative in sorted(expected_directories, key=lambda value: value.count("/"), reverse=True):
        descriptor = ledger.directories[relative][0]
        os.fchmod(descriptor, 0o500)
        os.fsync(descriptor)
    os.fchmod(ledger.root.descriptor, 0o700)
    os.fsync(ledger.root.descriptor)
    ledger.root.verify()


def _validate_staging_manifest_basis(
    ledger: _TreeLedger,
    artifacts: Sequence[dict[str, object]],
    provenance: _TreeLedger,
) -> None:
    expected_files = {*RAW_PATHS, CANONICAL_PATH, VERIFIER_OUTPUT_PATH}
    if set(ledger.files) != expected_files or set(ledger.directories) != {"", "reviews"}:
        raise EvidenceError("Gate 1 staging inventory differs from manifest basis")
    if ledger.directories[""][3] != 0o700 or ledger.directories["reviews"][3] != 0o500:
        raise EvidenceError("Gate 1 staging directory modes differ from manifest basis")
    artifact_map = {item["path"]: item for item in artifacts}
    if set(artifact_map) != expected_files or len(artifact_map) != len(expected_files):
        raise EvidenceError("Gate 1 manifest artifact inventory is not exact")
    for relative, (_payload, snapshot) in ledger.files.items():
        record = artifact_map[relative]
        provenance_snapshot = provenance.files[relative][1]
        if snapshot.mode != 0o400 or (snapshot.size, snapshot.sha256) != (
            record["bytes"],
            record["sha256"],
        ):
            raise EvidenceError("Gate 1 staging artifact differs from manifest basis")
        if (snapshot.device, snapshot.inode) != (
            provenance_snapshot.device,
            provenance_snapshot.inode,
        ):
            raise EvidenceError("Gate 1 staging artifact identity differs from provenance")
    for relative in ("", "reviews"):
        current = ledger.directories[relative]
        retained = provenance.directories[relative]
        if (current[1], current[2]) != (retained[1], retained[2]):
            raise EvidenceError("Gate 1 staging directory identity differs from provenance")


def _verify_owned_manifest_descriptor(
    root: _DirectoryAnchor,
    descriptor: int,
    expected: _FileSnapshot,
    payload: bytes,
    barrier: str,
) -> None:
    opened_before = os.fstat(descriptor)
    public_before = os.stat(MANIFEST_NAME, dir_fd=root.descriptor, follow_symlinks=False)
    retained = os.pread(descriptor, len(payload) + 1, 0)
    opened_after = os.fstat(descriptor)
    public_after = os.stat(MANIFEST_NAME, dir_fd=root.descriptor, follow_symlinks=False)
    if (
        retained != payload
        or not stat.S_ISREG(opened_after.st_mode)
        or not stat.S_ISREG(public_after.st_mode)
        or opened_after.st_nlink != 1
        or public_after.st_nlink != 1
        or stat.S_IMODE(opened_after.st_mode) != 0o400
        or stat.S_IMODE(public_after.st_mode) != 0o400
        or (opened_after.st_dev, opened_after.st_ino) != (expected.device, expected.inode)
        or (public_after.st_dev, public_after.st_ino) != (expected.device, expected.inode)
        or opened_after.st_size != len(payload)
        or public_after.st_size != len(payload)
        or (opened_before.st_dev, opened_before.st_ino, opened_before.st_ctime_ns)
        != (opened_after.st_dev, opened_after.st_ino, opened_after.st_ctime_ns)
        or (public_before.st_dev, public_before.st_ino, public_before.st_ctime_ns)
        != (public_after.st_dev, public_after.st_ino, public_after.st_ctime_ns)
    ):
        raise EvidenceError(f"published Gate 1 manifest changed after {barrier}")


def _publish_manifest_and_seal_root(
    root: _DirectoryAnchor,
    parent: _DirectoryAnchor,
    payload: bytes,
    artifact_ledger: _TreeLedger,
) -> None:
    temporary = f".manifest-{uuid4().hex}.tmp"
    descriptor: int | None = None
    writer_descriptor: int | None = None
    published_snapshot: _FileSnapshot | None = None
    durable = False
    try:
        artifact_ledger.revalidate("Gate 1 artifacts at publication")
        writer_descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            0o400,
            dir_fd=root.descriptor,
        )
        offset = 0
        while offset < len(payload):
            offset += os.write(writer_descriptor, payload[offset:])
        os.fchmod(writer_descriptor, 0o400)
        os.fsync(writer_descriptor)
        metadata = os.fstat(writer_descriptor)
        published_snapshot = _FileSnapshot(
            metadata.st_dev,
            metadata.st_ino,
            stat.S_IMODE(metadata.st_mode),
            metadata.st_nlink,
            metadata.st_size,
            hashlib.sha256(payload).hexdigest(),
        )
        descriptor = os.open(
            temporary,
            os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=root.descriptor,
        )
        retained = os.fstat(descriptor)
        if (retained.st_dev, retained.st_ino) != (metadata.st_dev, metadata.st_ino):
            raise EvidenceError("temporary Gate 1 manifest binding changed")
        closing_writer = writer_descriptor
        writer_descriptor = None
        os.close(closing_writer)
        _publish_directory_no_replace(root.descriptor, temporary, MANIFEST_NAME)
        published_payload, current = _read_anchor_file(
            root, MANIFEST_NAME, "published Gate 1 manifest", _MAX_JSON_BYTES
        )
        if current != published_snapshot or published_payload != payload:
            raise EvidenceError("published Gate 1 manifest binding changed")
        held = os.fstat(descriptor)
        held_snapshot = _FileSnapshot(
            held.st_dev,
            held.st_ino,
            stat.S_IMODE(held.st_mode),
            held.st_nlink,
            held.st_size,
            hashlib.sha256(payload).hexdigest(),
        )
        if held_snapshot != current:
            raise EvidenceError("published Gate 1 manifest read-only binding changed")
        published_snapshot = current
        root_binding = artifact_ledger.directories[""]
        artifact_ledger.directories[""] = (
            root_binding[0],
            root_binding[1],
            root_binding[2],
            root_binding[3],
            tuple(sorted((*root_binding[4], MANIFEST_NAME))),
        )
        # From publication onward, one ledger owns the complete evidence tree.
        # Its final traversal is the last controlled validation boundary, not
        # an atomic multi-file snapshot: 0700/0500 directories and 0400 files
        # exclude other UIDs, but hostile same-UID concurrent writes (including
        # after an earlier file was read) are outside the publisher guarantee.
        # The independent verifier must reject changes when evidence is consumed.
        artifact_ledger.files[MANIFEST_NAME] = (payload, published_snapshot)
        try:
            os.stat(temporary, dir_fd=root.descriptor, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise EvidenceError("temporary Gate 1 manifest name still exists")
        expected_names = {
            "reviews",
            CANONICAL_PATH,
            VERIFIER_OUTPUT_PATH,
            MANIFEST_NAME,
        }
        expected_files = {*RAW_PATHS, CANONICAL_PATH, VERIFIER_OUTPUT_PATH, MANIFEST_NAME}
        if set(artifact_ledger.files) != expected_files:
            raise EvidenceError("published Gate 1 ledger inventory is not exact")
        if set(os.listdir(root.descriptor)) != expected_names:
            raise EvidenceError("published Gate 1 root inventory is not exact")
        _invoke_hook(_POST_MANIFEST_PUBLISH_HOOK, root.path)
        artifact_ledger.revalidate("Gate 1 artifacts after manifest publication")
        os.fchmod(root.descriptor, 0o500)
        root_binding = artifact_ledger.directories[""]
        artifact_ledger.directories[""] = (
            root_binding[0],
            root_binding[1],
            root_binding[2],
            0o500,
            root_binding[4],
        )
        published_payload, current = _read_anchor_file(
            root, MANIFEST_NAME, "published Gate 1 manifest", _MAX_JSON_BYTES
        )
        if current != published_snapshot or published_payload != payload:
            raise EvidenceError("published Gate 1 manifest changed before durability barrier")
        os.fsync(root.descriptor)
        _verify_owned_manifest_descriptor(
            root, descriptor, published_snapshot, payload, "root durability barrier"
        )
        artifact_ledger.revalidate("Gate 1 artifacts after root durability barrier")
        if set(os.listdir(root.descriptor)) != expected_names:
            raise EvidenceError("published Gate 1 root changed before parent durability barrier")
        os.fsync(parent.descriptor)
        root.verify()
        parent.verify()
        _verify_owned_manifest_descriptor(
            root, descriptor, published_snapshot, payload, "parent durability barrier initial read"
        )
        _verify_owned_manifest_descriptor(
            root, descriptor, published_snapshot, payload, "final publication closure"
        )
        artifact_ledger.revalidate("Gate 1 complete publication during final closure")
        durable = True
    except BaseException:
        try:
            os.fchmod(root.descriptor, 0o700)
            if published_snapshot is not None:
                try:
                    current_metadata = os.stat(
                        MANIFEST_NAME,
                        dir_fd=root.descriptor,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    current_metadata = None
                if current_metadata is not None and (
                    current_metadata.st_dev,
                    current_metadata.st_ino,
                ) == (published_snapshot.device, published_snapshot.inode):
                    os.unlink(MANIFEST_NAME, dir_fd=root.descriptor)
                try:
                    temporary_payload, temporary_snapshot = _read_anchor_file(
                        root, temporary, "Gate 1 temporary manifest rollback", _MAX_JSON_BYTES
                    )
                except EvidenceError:
                    pass
                else:
                    if temporary_snapshot == published_snapshot and temporary_payload == payload:
                        os.unlink(temporary, dir_fd=root.descriptor)
            os.fsync(root.descriptor)
            os.fsync(parent.descriptor)
        except OSError:
            pass
        raise
    finally:
        if writer_descriptor is not None:
            os.close(writer_descriptor)
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                if not durable:
                    raise


@contextmanager
def _materialized_ledger(
    ledger: _TreeLedger,
    leaf: str,
    description: str,
) -> Iterator[tuple[Path, _DirectoryAnchor, _TreeLedger]]:
    """Copy a held-fd ledger into a verifier-owned private tree."""

    if Path(leaf).name != leaf or leaf in {"", ".", ".."}:
        raise EvidenceError(f"{description} session name is unsafe")
    with tempfile.TemporaryDirectory(prefix="gate1-verifier-") as temporary:
        base = Path(temporary).resolve(strict=True)
        os.chmod(base, 0o700)
        base_anchor = _open_existing_directory_anchor(base, "verifier-owned temporary root")
        child_anchor: _DirectoryAnchor | None = None
        try:
            os.mkdir(leaf, 0o700, dir_fd=base_anchor.descriptor)
            child_descriptor = os.open(leaf, _directory_open_flags(), dir_fd=base_anchor.descriptor)
            child_metadata = os.fstat(child_descriptor)
            child_anchor = _DirectoryAnchor(
                base / leaf,
                child_descriptor,
                child_metadata.st_dev,
                child_metadata.st_ino,
            )
            for relative, (_descriptor, _device, _inode, _mode, _names) in sorted(
                ledger.directories.items(), key=lambda item: (item[0].count("/"), item[0])
            ):
                if relative:
                    _mkdir_anchor(child_anchor, relative, 0o700)
            for relative, (payload, _snapshot) in sorted(ledger.files.items()):
                _write_anchor_file(child_anchor, relative, payload)
            for relative, (_payload, snapshot) in ledger.files.items():
                components = _relative_components(relative)
                parent = _open_relative_directory(child_anchor.descriptor, components[:-1])
                try:
                    os.chmod(
                        components[-1],
                        snapshot.mode,
                        dir_fd=parent,
                        follow_symlinks=False,
                    )
                finally:
                    os.close(parent)
            for relative, (_descriptor, _device, _inode, mode, _names) in sorted(
                ledger.directories.items(),
                key=lambda item: (item[0].count("/"), item[0]),
                reverse=True,
            ):
                if not relative:
                    continue
                components = _relative_components(relative)
                parent = _open_relative_directory(child_anchor.descriptor, components[:-1])
                try:
                    os.chmod(components[-1], mode, dir_fd=parent, follow_symlinks=False)
                finally:
                    os.close(parent)
            root_mode = ledger.directories[""][3]
            os.fchmod(child_anchor.descriptor, root_mode)
            child_anchor.verify()
            child_ledger = _TreeLedger.capture(child_anchor, f"materialized {description}")
            try:
                yield child_anchor.path, child_anchor, child_ledger  # type: ignore[misc]
            finally:
                child_ledger.close()
        finally:
            if child_anchor is not None:
                # TemporaryDirectory needs write permission to clean its owned tree.
                try:
                    for _current, directories, files, descriptor in os.fwalk(
                        ".", topdown=False, follow_symlinks=False, dir_fd=child_anchor.descriptor
                    ):
                        for name in files:
                            os.chmod(name, 0o600, dir_fd=descriptor, follow_symlinks=False)
                        for name in directories:
                            os.chmod(name, 0o700, dir_fd=descriptor, follow_symlinks=False)
                    os.fchmod(child_anchor.descriptor, 0o700)
                except OSError:
                    pass
                child_anchor.close()
            base_anchor.close()


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(
        path,
        os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_DIRECTORY", 0),
    )
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _record_anchor(anchor: _DirectoryAnchor, relative: str, kind: str) -> dict[str, object]:
    _payload, snapshot = _read_anchor_file(anchor, relative, kind, _MAX_JSON_BYTES * 16)
    return {
        "path": relative,
        "kind": kind,
        "bytes": snapshot.size,
        "sha256": snapshot.sha256,
    }


def _record_ledger(ledger: _TreeLedger, relative: str, kind: str) -> dict[str, object]:
    try:
        payload, snapshot = ledger.files[relative]
    except KeyError as error:
        raise EvidenceError(f"{kind} is missing from retained ledger") from error
    return {
        "path": relative,
        "kind": kind,
        "bytes": len(payload),
        "sha256": snapshot.sha256,
    }


def _validate_reviews(
    reviews: Sequence[tuple[str, Path]],
) -> tuple[tuple[str, Path, bytes, _FileSnapshot], ...]:
    if len(reviews) != 3:
        raise EvidenceError("exactly three review assignments are required")
    normalized: list[tuple[str, Path, bytes, _FileSnapshot]] = []
    identities: set[tuple[int, int]] = set()
    digests: set[str] = set()
    for stable_id, path in reviews:
        if (
            not isinstance(stable_id, str)
            or not stable_id
            or stable_id != stable_id.strip()
            or any(character in stable_id for character in "\r\n\x00")
        ):
            raise EvidenceError("reviewer IDs must be three distinct stable values")
        payload, snapshot = _read_bound_file(Path(path), "completed review", _MAX_REVIEW_BYTES)
        identity = (snapshot.device, snapshot.inode)
        digest = hashlib.sha256(stable_id.encode("utf-8")).hexdigest()
        if identity in identities or digest in digests:
            raise EvidenceError("reviews and reviewer IDs must be distinct")
        identities.add(identity)
        digests.add(digest)
        normalized.append((digest, Path(path), payload, snapshot))
    return tuple(normalized)


def _engineering_manifest_anchor(
    engineering: _DirectoryAnchor,
) -> tuple[dict[str, object], bytes]:
    payload, _snapshot = _read_anchor_file(
        engineering, MANIFEST_NAME, "engineering manifest", _MAX_JSON_BYTES
    )
    manifest = _strict_json_object(payload, "engineering manifest")
    try:
        session_id = manifest["session_id"]
        commit = manifest["repository"]["commit"]  # type: ignore[index]
        source = manifest["identity"]["source_artifact"]  # type: ignore[index]
        runs = manifest["identity"]["runs_root"]  # type: ignore[index]
    except (KeyError, TypeError) as error:
        raise EvidenceError("engineering manifest lacks Gate 1 bindings") from error
    if session_id != engineering.path.name:
        raise EvidenceError("engineering session ID does not match its directory")
    if (
        not isinstance(commit, str)
        or len(commit) != 40
        or any(character not in "0123456789abcdef" for character in commit)
    ):
        raise EvidenceError("engineering commit is invalid")
    for relative in (source, runs):
        if not isinstance(relative, str):
            raise EvidenceError("engineering identity path is invalid")
        _relative_components(relative)
    return manifest, payload


def _engineering_manifest_ledger(
    engineering: _TreeLedger,
) -> tuple[dict[str, object], bytes]:
    payload = engineering.payload(MANIFEST_NAME)
    manifest = _strict_json_object(payload, "engineering manifest")
    try:
        session_id = manifest["session_id"]
        commit = manifest["repository"]["commit"]  # type: ignore[index]
        source = manifest["identity"]["source_artifact"]  # type: ignore[index]
        runs = manifest["identity"]["runs_root"]  # type: ignore[index]
    except (KeyError, TypeError) as error:
        raise EvidenceError("engineering manifest lacks Gate 1 bindings") from error
    if session_id != engineering.root.path.name:
        raise EvidenceError("engineering session ID does not match its directory")
    if (
        not isinstance(commit, str)
        or len(commit) != 40
        or any(character not in "0123456789abcdef" for character in commit)
    ):
        raise EvidenceError("engineering commit is invalid")
    for relative in (source, runs):
        if not isinstance(relative, str):
            raise EvidenceError("engineering identity path is invalid")
        _relative_components(relative)
    return manifest, payload


def _canonical_from_ledgers(
    engineering: _TreeLedger,
    review: _TreeLedger,
    review_inputs: Sequence[dict[str, object]],
) -> bytes:
    blind_map = _strict_json_object(
        engineering.payload("identity/review-packet/blind-map.json"), "blind map"
    )
    retained_reviews: list[tuple[str, bytes]] = []
    for item in review_inputs:
        reviewer = item["reviewer_id_digest"]
        relative = item["path"]
        if not isinstance(reviewer, str) or not isinstance(relative, str):
            raise EvidenceError("review input binding is invalid")
        retained_reviews.append((reviewer, review.payload(relative)))
    return canonical_score_csv_bytes(blind_map, retained_reviews)  # type: ignore[arg-type]


def _canonical_from_anchors(
    engineering: _DirectoryAnchor,
    review: _DirectoryAnchor,
    review_inputs: Sequence[dict[str, object]],
) -> bytes:
    map_payload, _snapshot = _read_anchor_file(
        engineering,
        "identity/review-packet/blind-map.json",
        "blind map",
        _MAX_JSON_BYTES,
    )
    blind_map = _strict_json_object(map_payload, "blind map")
    reviews: list[tuple[str, bytes]] = []
    for item in review_inputs:
        reviewer = item["reviewer_id_digest"]
        relative = item["path"]
        if not isinstance(reviewer, str) or not isinstance(relative, str):
            raise EvidenceError("review input binding is invalid")
        payload, _review_snapshot = _read_anchor_file(
            review, relative, "raw review", _MAX_REVIEW_BYTES
        )
        reviews.append((reviewer, payload))
    return canonical_score_csv_bytes(blind_map, reviews)  # type: ignore[arg-type]


def _materialize_identity_snapshot(
    engineering: _DirectoryAnchor,
    manifest: dict[str, object],
    destination: Path,
) -> tuple[Path, Path]:
    identity = manifest["identity"]
    source_relative = identity["source_artifact"]  # type: ignore[index]
    runs_relative = identity["runs_root"]  # type: ignore[index]
    if not isinstance(source_relative, str) or not isinstance(runs_relative, str):
        raise EvidenceError("engineering identity paths are invalid")
    source_payload, _source_snapshot = _read_anchor_file(
        engineering, source_relative, "identity source", _MAX_JSON_BYTES * 16
    )
    source = destination / "source.png"
    source.write_bytes(source_payload)
    runs = destination / "runs"
    runs.mkdir()
    inventory = _tree_snapshot_anchor(engineering, "engineering session")
    prefix = f"{runs_relative}/"
    run_files = [
        (relative, snapshot)
        for relative, snapshot in inventory.files
        if relative.startswith(prefix)
    ]
    if not run_files:
        raise EvidenceError("engineering identity runs are missing")
    for relative, expected in run_files:
        suffix = relative.removeprefix(prefix)
        target = runs / PurePosixPath(suffix)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload, actual = _read_anchor_file(
            engineering, relative, "identity artifact", _MAX_JSON_BYTES * 16
        )
        if actual != expected:
            raise EvidenceError("engineering identity artifact changed during snapshot")
        target.write_bytes(payload)
    engineering.verify()
    return source, runs


def _final_verifier_prefix() -> tuple[list[str], tuple[int, ...], Path, list[str]]:
    marker = os.fspath(Path(__file__))
    parts = PurePosixPath(marker).parts
    if parts[:3] == ("/", "dev", "fd") and len(parts) > 4:
        try:
            archive_descriptor = int(parts[3])
        except ValueError as error:
            raise EvidenceError("verified runtime archive descriptor is invalid") from error
        archive_path = f"/dev/fd/{archive_descriptor}"
        return (
            [
                sys.executable,
                "-I",
                "-B",
                archive_path,
                "--identity-verifier-worker",
            ],
            (archive_descriptor,),
            Path("/"),
            ["$PYTHON", "-I", "-B", "$RUNTIME_ARCHIVE", "--identity-verifier-worker"],
        )
    runtime = Path(__file__).resolve().parents[3]
    verifier_script = runtime / "scripts/verify_identity_bakeoff.py"
    return (
        [sys.executable, "-I", "-B", os.fspath(verifier_script)],
        (),
        runtime,
        ["$PYTHON", "-I", "-B", "$RUNTIME/scripts/verify_identity_bakeoff.py"],
    )


def _run_final_verifier_anchored(
    engineering: _DirectoryAnchor,
    engineering_ledger: _TreeLedger,
    review: _DirectoryAnchor,
    engineering_manifest: dict[str, object],
    *,
    score_payload: bytes | None = None,
) -> tuple[dict[str, object], bytes]:
    if score_payload is None:
        score_payload, _score_snapshot = _read_anchor_file(
            review, CANONICAL_PATH, "canonical scores", _MAX_REVIEW_BYTES * 16
        )
    score_evidence = read_score_evidence_bytes(score_payload)
    identity = engineering_manifest["identity"]
    source_relative = identity["source_artifact"]  # type: ignore[index]
    runs_relative = identity["runs_root"]  # type: ignore[index]
    if not isinstance(source_relative, str) or not isinstance(runs_relative, str):
        raise EvidenceError("engineering identity paths are invalid")
    source_payload = engineering_ledger.payload(source_relative)
    prefix = f"{runs_relative}/"
    run_files = {
        relative.removeprefix(prefix): payload
        for relative, (payload, _snapshot) in engineering_ledger.files.items()
        if relative.startswith(prefix)
    }
    artifact_evidence = verify_identity_artifact_bytes(source_payload, run_files)
    engineering_ledger.revalidate("materialized engineering session")
    if score_evidence.run_ids != frozenset(artifact_evidence.run_ids):
        raise EvidenceError("canonical score run IDs do not match engineering artifacts")
    verifier_prefix, runtime_descriptors, verifier_cwd, recorded_prefix = _final_verifier_prefix()
    score_snapshot = tempfile.TemporaryFile()  # noqa: SIM115 - spans subprocess
    score_snapshot.write(score_payload)
    score_snapshot.flush()
    score_snapshot.seek(0)
    score_descriptor = score_snapshot.fileno()
    descriptor_path = Path("/dev/fd") / str(score_descriptor)
    if not descriptor_path.exists():
        score_snapshot.close()
        raise EvidenceError("this platform cannot pass anchored score evidence safely")
    bundle = tempfile.TemporaryFile()  # noqa: SIM115 - closed across subprocess finally
    bundle.write(
        json.dumps(
            {
                "source": base64.b64encode(source_payload).decode("ascii"),
                "files": {
                    name: base64.b64encode(payload).decode("ascii")
                    for name, payload in run_files.items()
                },
            },
            separators=(",", ":"),
        ).encode("ascii")
    )
    bundle.flush()
    bundle.seek(0)
    bundle_path = Path("/dev/fd") / str(bundle.fileno())
    argv = [
        *verifier_prefix,
        "--anchored-bundle",
        os.fspath(bundle_path),
        "--scores",
        os.fspath(descriptor_path),
    ]
    environment = {
        key: os.environ[key]
        for key in ("PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
        if key in os.environ
    }
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    started = _utc_timestamp()
    try:
        try:
            result = subprocess.run(
                argv,
                cwd=verifier_cwd,
                env=environment,
                capture_output=True,
                check=False,
                timeout=30,
                pass_fds=(*runtime_descriptors, score_descriptor, bundle.fileno()),
            )
        finally:
            score_snapshot.close()
            bundle.close()
    except (OSError, subprocess.SubprocessError) as error:
        raise EvidenceError("final identity verifier could not run") from error
    ended = _utc_timestamp()
    if len(result.stdout) > 64 * 1024 or len(result.stderr) > 64 * 1024:
        raise EvidenceError("final identity verifier output is too large")
    exit_code = result.returncode
    expected_pass = score_evidence.passes >= 12
    if exit_code == 0 and expected_pass:
        if result.stderr:
            raise EvidenceError("final identity verifier emitted unexpected stderr")
        match = re.fullmatch(
            rb"machine_checkable_evidence=passed runs=(\d+) reviewers=(\d+) rows=(\d+) "
            rb"passes=(\d+) source_sha256=([0-9a-f]{64}) "
            rb"human_review_provenance=unverified\n",
            result.stdout,
        )
        if match is None:
            raise EvidenceError("final identity verifier output is malformed")
        parsed = tuple(int(value) for value in match.groups()[:4])
        parsed_source = match.group(5).decode("ascii")
        if parsed != (5, 3, 15, score_evidence.passes) or parsed_source != (
            artifact_evidence.source_sha256
        ):
            raise EvidenceError("final identity verifier output is inconsistent")
        retained = result.stdout
    elif exit_code == 1 and not expected_pass:
        if result.stdout:
            raise EvidenceError("failed identity verifier emitted unexpected stdout")
        expected_error = (
            "error: machine-checkable identity evidence requires at least 12 passing reviews; "
            f"found {score_evidence.passes} of 15\n"
        ).encode("ascii")
        if result.stderr != expected_error:
            raise EvidenceError("failed identity verifier output is malformed")
        retained = result.stderr
    else:
        raise EvidenceError("final identity verifier returned an untrusted exit code")
    recorded_argv = [
        *recorded_prefix,
        "--anchored-bundle",
        "$ENGINEERING_SESSION/$ANCHORED_IDENTITY_BUNDLE",
        "--scores",
        f"$REVIEW_SESSION/{CANONICAL_PATH}",
    ]
    return (
        {
            "argv": recorded_argv,
            "started_at_utc": started,
            "ended_at_utc": ended,
            "exit_code": exit_code,
            "runs": len(artifact_evidence.run_ids),
            "reviewers": len(score_evidence.reviewers),
            "rows": score_evidence.row_count,
            "passes": score_evidence.passes,
            "source_sha256": artifact_evidence.source_sha256,
        },
        retained,
    )


def _validate_manifest_schema(manifest: dict[str, object]) -> None:
    try:
        Draft202012Validator(
            load_contract_schema("gate1-review-evidence.schema.json"),
            format_checker=EVIDENCE_FORMAT_CHECKER,
        ).validate(manifest)
    except ValidationError as error:
        raise EvidenceError("Gate 1 manifest violates its strict contract") from error
    verifier = manifest["final_verifier"]
    try:
        started = datetime.fromisoformat(verifier["started_at_utc"])  # type: ignore[arg-type,index]
        ended = datetime.fromisoformat(verifier["ended_at_utc"])  # type: ignore[arg-type,index]
        created = datetime.fromisoformat(manifest["created_at_utc"])  # type: ignore[arg-type]
    except (TypeError, ValueError) as error:
        raise EvidenceError("Gate 1 timestamps are invalid") from error
    if started > ended or ended > created:
        raise EvidenceError("Gate 1 timestamps are out of order")


def _manifest_bytes(manifest: dict[str, object]) -> bytes:
    _validate_manifest_schema(manifest)
    try:
        return (
            json.dumps(
                manifest, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise EvidenceError("Gate 1 manifest cannot be serialized") from error


def _raise_native_rename_error(error_number: int, target: Path) -> None:
    if error_number in {errno.EEXIST, errno.ENOTEMPTY}:
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), target)
    raise OSError(error_number, os.strerror(error_number), target)


def _publish_directory_no_replace(
    parent_descriptor: int,
    source_name: str,
    target_name: str,
) -> None:
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        rename_exclusive = libc.renameatx_np
        rename_exclusive.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        rename_exclusive.restype = ctypes.c_int
        ctypes.set_errno(0)
        if (
            rename_exclusive(
                parent_descriptor,
                os.fsencode(source_name),
                parent_descriptor,
                os.fsencode(target_name),
                _RENAME_EXCL,
            )
            != 0
        ):
            _raise_native_rename_error(ctypes.get_errno() or errno.EIO, Path(target_name))
        return
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            rename_no_replace = libc.renameat2
        except AttributeError as error:
            raise OSError(errno.ENOTSUP, "atomic publication unavailable", target_name) from error
        rename_no_replace.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        rename_no_replace.restype = ctypes.c_int
        ctypes.set_errno(0)
        if (
            rename_no_replace(
                parent_descriptor,
                os.fsencode(source_name),
                parent_descriptor,
                os.fsencode(target_name),
                _RENAME_NOREPLACE,
            )
            != 0
        ):
            _raise_native_rename_error(ctypes.get_errno() or errno.EIO, Path(target_name))
        return
    raise OSError(errno.ENOTSUP, "atomic no-replace publication unavailable", target_name)


def _create_staging_directory(
    parent: _DirectoryAnchor, output_leaf: str
) -> tuple[_DirectoryAnchor, str]:
    parent.verify()
    for _attempt in range(32):
        staging_name = f".{output_leaf}-staging-{uuid4().hex}"
        try:
            os.mkdir(staging_name, 0o700, dir_fd=parent.descriptor)
        except FileExistsError:
            continue
        descriptor: int | None = None
        try:
            descriptor = os.open(
                staging_name,
                _directory_open_flags(),
                dir_fd=parent.descriptor,
            )
            os.fchmod(descriptor, 0o700)
            metadata = os.fstat(descriptor)
            entry = os.stat(staging_name, dir_fd=parent.descriptor, follow_symlinks=False)
            if not stat.S_ISDIR(metadata.st_mode) or (metadata.st_dev, metadata.st_ino) != (
                entry.st_dev,
                entry.st_ino,
            ):
                raise EvidenceError("Gate 1 staging binding changed during creation")
            parent.verify()
            anchor = _DirectoryAnchor(
                parent.path / staging_name,
                descriptor,
                metadata.st_dev,
                metadata.st_ino,
            )
            descriptor = None
            return anchor, staging_name
        finally:
            if descriptor is not None:
                os.close(descriptor)
    raise EvidenceError("cannot allocate a fresh Gate 1 staging directory")


def _reserve_output_directory(parent: _DirectoryAnchor, leaf: str) -> _DirectoryAnchor:
    parent.verify()
    try:
        os.mkdir(leaf, 0o700, dir_fd=parent.descriptor)
    except FileExistsError as error:
        raise FileExistsError(f"Gate 1 output already exists: {parent.path / leaf}") from error
    descriptor = os.open(leaf, _directory_open_flags(), dir_fd=parent.descriptor)
    metadata = os.fstat(descriptor)
    entry = os.stat(leaf, dir_fd=parent.descriptor, follow_symlinks=False)
    if (metadata.st_dev, metadata.st_ino) != (entry.st_dev, entry.st_ino):
        os.close(descriptor)
        raise EvidenceError("reserved Gate 1 output binding changed")
    return _DirectoryAnchor(parent.path / leaf, descriptor, metadata.st_dev, metadata.st_ino)


def run_gate1_review(
    engineering_session: Path,
    output_dir: Path,
    reviews: Sequence[tuple[str, Path]],
    repository_root: Path,
) -> Path:
    """Seal three completed blind reviews without mutating engineering evidence."""

    repository = _git_worktree_root(repository_root)
    engineering = _safe_directory(engineering_session, "engineering session")
    if _is_within(engineering, repository):
        raise EvidenceError("engineering evidence must be external to Git")
    repository_anchor = _open_existing_directory_anchor(repository, "repository")
    engineering_anchor = _open_existing_directory_anchor(engineering, "engineering session")
    engineering_ledger: _TreeLedger | None = None
    materialized_context: object | None = None
    parent_anchor: _DirectoryAnchor | None = None
    staging_anchor: _DirectoryAnchor | None = None
    staging_reviews_anchor: _DirectoryAnchor | None = None
    raw_ledger: _TreeLedger | None = None
    input_ledger: _TreeLedger | None = None
    staging_ledger: _TreeLedger | None = None
    unsealed_ledger: _TreeLedger | None = None
    published = False
    try:
        engineering_ledger = _TreeLedger.capture(engineering_anchor, "engineering session")
        _invoke_hook(_POST_LEDGER_CAPTURE_HOOK, "engineering", engineering_ledger)
        materialized_context = _materialized_ledger(
            engineering_ledger, engineering.name, "engineering"
        )
        (
            _verified_engineering_path,
            _verified_engineering_anchor,
            verified_engineering_ledger,
        ) = materialized_context.__enter__()  # type: ignore[attr-defined]
        state = repository_state(repository)
        if state.dirty:
            raise EvidenceError("repository must be clean for Gate 1")
        repository_before = _repository_code_snapshot(repository_anchor)
        _verify_runtime_sources(repository_anchor, state.commit)
        verify_completed_session_snapshot(
            engineering,
            repository,
            {
                path: (payload, snapshot.mode)
                for path, (payload, snapshot) in engineering_ledger.files.items()
            },
            {
                path: mode
                for path, (_fd, _dev, _ino, mode, _names) in engineering_ledger.directories.items()
            },
        )
        verified_engineering_ledger.revalidate("materialized engineering session")
        engineering_ledger.revalidate("engineering session")
        repository_anchor.verify()
        engineering_manifest, engineering_manifest_payload = _engineering_manifest_ledger(
            engineering_ledger
        )
        if engineering_manifest["repository"]["commit"] != state.commit:  # type: ignore[index]
            raise EvidenceError("engineering evidence commit differs from repository HEAD")
        normalized_reviews = _validate_reviews(reviews)
        parent_anchor, leaf = _safe_output_parent(output_dir, engineering, repository)
        output = parent_anchor.path / leaf
        staging_anchor = _reserve_output_directory(parent_anchor, leaf)
        _invoke_hook(_POST_STAGING_CREATE_HOOK, staging_anchor.path)
        staging_anchor.verify()
        _mkdir_anchor(staging_anchor, "reviews", 0o700)
        reviews_descriptor = _open_relative_directory(staging_anchor.descriptor, ("reviews",))
        reviews_metadata = os.fstat(reviews_descriptor)
        staging_reviews_anchor = _DirectoryAnchor(
            staging_anchor.path / "reviews",
            reviews_descriptor,
            reviews_metadata.st_dev,
            reviews_metadata.st_ino,
        )
        review_digests: list[str] = []
        for (digest, source_path, payload, before), relative in zip(
            normalized_reviews, RAW_PATHS, strict=True
        ):
            _write_anchor_file(staging_reviews_anchor, PurePosixPath(relative).name, payload)
            _payload_after, after = _read_bound_file(
                source_path, "completed review", _MAX_REVIEW_BYTES
            )
            if before != after:
                raise EvidenceError("completed review changed while being copied")
            review_digests.append(digest)
        _invoke_hook(_PRE_RAW_LEDGER_HOOK, staging_anchor.path)
        raw_ledger = _TreeLedger.capture(staging_anchor, "Gate 1 retained raw reviews")
        for (_digest, _source, source_payload, _snapshot), relative in zip(
            normalized_reviews, RAW_PATHS, strict=True
        ):
            retained_payload, retained_snapshot = raw_ledger.files[relative]
            if retained_snapshot.mode != 0o600 or retained_payload != source_payload:
                raise EvidenceError("completed review copy differs from retained source bytes")
        raw_inputs = [
            {
                "reviewer_id_digest": digest,
                **{
                    key: value
                    for key, value in _record_ledger(raw_ledger, relative, "raw_review").items()
                    if key != "kind"
                },
            }
            for digest, relative in zip(review_digests, RAW_PATHS, strict=True)
        ]
        canonical_payload = _canonical_from_ledgers(engineering_ledger, raw_ledger, raw_inputs)
        _write_anchor_file(
            staging_anchor,
            CANONICAL_PATH,
            canonical_payload,
        )
        _invoke_hook(_PRE_INPUT_LEDGER_HOOK, staging_anchor.path)
        input_ledger = _TreeLedger.capture(staging_anchor, "Gate 1 retained verifier inputs")
        for relative in RAW_PATHS:
            if input_ledger.files[relative] != raw_ledger.files[relative]:
                raise EvidenceError("completed review provenance changed before verification")
        raw_ledger.close()
        raw_ledger = None
        review_inputs = [
            {
                "reviewer_id_digest": digest,
                **{
                    key: value
                    for key, value in _record_ledger(input_ledger, relative, "raw_review").items()
                    if key != "kind"
                },
            }
            for digest, relative in zip(review_digests, RAW_PATHS, strict=True)
        ]
        if (
            input_ledger.payload(CANONICAL_PATH) != canonical_payload
            or _canonical_from_ledgers(engineering_ledger, input_ledger, review_inputs)
            != canonical_payload
        ):
            raise EvidenceError("Gate 1 retained review inputs changed before verification")
        canonical_record = _record_ledger(input_ledger, CANONICAL_PATH, "canonical_scores")
        final_verifier, verifier_output = _run_final_verifier_anchored(
            engineering_anchor,
            engineering_ledger,
            staging_anchor,
            engineering_manifest,
            score_payload=input_ledger.payload(CANONICAL_PATH),
        )
        _write_anchor_file(staging_anchor, VERIFIER_OUTPUT_PATH, verifier_output)
        _invoke_hook(_PRE_UNSEALED_LEDGER_HOOK, staging_anchor.path)
        unsealed_ledger = _TreeLedger.capture(staging_anchor, "Gate 1 unsealed staging sidecar")
        for relative in (*RAW_PATHS, CANONICAL_PATH):
            if unsealed_ledger.files[relative] != input_ledger.files[relative]:
                raise EvidenceError("Gate 1 verifier inputs changed after retained snapshot")
        if unsealed_ledger.payload(VERIFIER_OUTPUT_PATH) != verifier_output:
            raise EvidenceError("Gate 1 verifier output changed before retained snapshot")
        verifier_record = _record_ledger(
            unsealed_ledger, VERIFIER_OUTPUT_PATH, "final_verifier_output"
        )
        artifacts = [
            *[
                {
                    "path": item["path"],
                    "kind": "raw_review",
                    "bytes": item["bytes"],
                    "sha256": item["sha256"],
                }
                for item in review_inputs
            ],
            canonical_record,
            verifier_record,
        ]
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "review_session_id": leaf,
            "phase_status": PASS_STATUS if final_verifier["exit_code"] == 0 else FAIL_STATUS,
            "created_at_utc": _utc_timestamp(),
            "engineering_evidence": {
                "session_id": engineering_manifest["session_id"],
                "commit": state.commit,
                "manifest_sha256": hashlib.sha256(engineering_manifest_payload).hexdigest(),
            },
            "review_inputs": review_inputs,
            "canonical_scores": canonical_record,
            "final_verifier": final_verifier,
            "artifacts": artifacts,
            "human_review_provenance": "unverified",
        }
        retained_manifest = _manifest_bytes(manifest)
        _invoke_hook(_POST_MANIFEST_WRITE_HOOK, staging_anchor.path)
        unsealed_ledger.revalidate("Gate 1 unsealed staging sidecar")
        staging_reviews_anchor.verify()
        reviews_binding = unsealed_ledger.directories.get("reviews")
        if reviews_binding is None or (reviews_binding[1], reviews_binding[2]) != (
            staging_reviews_anchor.device,
            staging_reviews_anchor.inode,
        ):
            raise EvidenceError("Gate 1 reviews directory binding changed")
        _seal_known_ledger(
            unsealed_ledger,
            {*RAW_PATHS, CANONICAL_PATH, VERIFIER_OUTPUT_PATH},
            {"reviews"},
        )
        input_ledger.close()
        input_ledger = None
        verify_completed_session_snapshot(
            engineering,
            repository,
            {
                path: (payload, snapshot.mode)
                for path, (payload, snapshot) in engineering_ledger.files.items()
            },
            {
                path: mode
                for path, (_fd, _dev, _ino, mode, _names) in engineering_ledger.directories.items()
            },
        )
        if repository_state(repository) != state:
            raise EvidenceError("repository state changed during Gate 1")
        if _repository_code_snapshot(repository_anchor) != repository_before:
            raise EvidenceError("repository Python sources changed during Gate 1")
        engineering_ledger.revalidate("engineering session")
        staging_anchor.verify()
        engineering_ledger.revalidate("engineering session")
        if (
            repository_state(repository) != state
            or _repository_code_snapshot(repository_anchor) != repository_before
        ):
            raise EvidenceError("repository changed during Gate 1 publication")
        _invoke_hook(_PRE_STAGING_LEDGER_HOOK, staging_anchor.path)
        staging_ledger = _TreeLedger.capture(staging_anchor, "Gate 1 staging sidecar")
        _validate_staging_manifest_basis(staging_ledger, artifacts, unsealed_ledger)
        unsealed_ledger.close()
        unsealed_ledger = None
        staging_ledger.revalidate("Gate 1 staging sidecar")
        parent_anchor.verify()
        # Manifest creation and the final root mode transition are the only
        # publication operations. Every semantic check is complete first.
        os.fsync(staging_anchor.descriptor)
        os.fsync(parent_anchor.descriptor)
        parent_anchor.verify()
        staging_ledger.revalidate("Gate 1 staging sidecar")
        _publish_manifest_and_seal_root(
            staging_anchor, parent_anchor, retained_manifest, staging_ledger
        )
        published = True
        return output
    finally:
        # Failed staging directories are intentionally retained under a neutral
        # hidden name. The runner never recursively mutates or deletes unknown entries.
        if staging_ledger is not None:
            try:
                staging_ledger.close()
            except OSError:
                if not published:
                    raise
        if input_ledger is not None:
            try:
                input_ledger.close()
            except OSError:
                if not published:
                    raise
        if raw_ledger is not None:
            try:
                raw_ledger.close()
            except OSError:
                if not published:
                    raise
        if unsealed_ledger is not None:
            try:
                unsealed_ledger.close()
            except OSError:
                if not published:
                    raise
        if staging_reviews_anchor is not None:
            try:
                staging_reviews_anchor.close()
            except OSError:
                if not published:
                    raise
        if staging_anchor is not None:
            try:
                staging_anchor.close()
            except OSError:
                if not published:
                    raise
        if parent_anchor is not None:
            try:
                parent_anchor.close()
            except OSError:
                if not published:
                    raise
        if materialized_context is not None:
            try:
                materialized_context.__exit__(None, None, None)  # type: ignore[attr-defined]
            except OSError:
                if not published:
                    raise
        if engineering_ledger is not None:
            try:
                engineering_ledger.close()
            except OSError:
                if not published:
                    raise
        for anchor in (engineering_anchor, repository_anchor):
            try:
                anchor.close()
            except OSError:
                if not published:
                    raise


def _expected_tokenized_argv(
    engineering: Path, review_session: Path, engineering_manifest: dict[str, object]
) -> list[str]:
    actual = [
        *_final_verifier_prefix()[3],
        "--anchored-bundle",
        "$ENGINEERING_SESSION/$ANCHORED_IDENTITY_BUNDLE",
        "--scores",
        os.fspath(review_session / CANONICAL_PATH),
    ]
    return [
        argument.replace(os.fspath(engineering), "$ENGINEERING_SESSION").replace(
            os.fspath(review_session), "$REVIEW_SESSION"
        )
        for argument in actual
    ]


def _verify_gate1_contents_anchored(
    review: _DirectoryAnchor,
    review_ledger: _TreeLedger,
    engineering: _DirectoryAnchor,
    engineering_ledger: _TreeLedger,
    repository: _DirectoryAnchor,
    state: RepositoryState,
    *,
    expected_session_id: str | None = None,
) -> Literal["passed", "failed"]:
    review_ledger.revalidate("materialized Gate 1 sidecar")
    engineering_ledger.revalidate("materialized engineering session")
    try:
        payload, manifest_snapshot = review_ledger.files[MANIFEST_NAME]
    except KeyError as error:
        raise EvidenceError("Gate 1 manifest is missing") from error
    if (
        manifest_snapshot.mode != 0o400
        or stat.S_IMODE(os.fstat(review.descriptor).st_mode) != 0o500
    ):
        raise EvidenceError("Gate 1 session or manifest permissions are invalid")
    manifest = _strict_json_object(payload, "Gate 1 manifest")
    _validate_manifest_schema(manifest)
    session_id = expected_session_id if expected_session_id is not None else review.path.name
    if manifest["review_session_id"] != session_id:
        raise EvidenceError("Gate 1 session ID does not match its directory")
    engineering_manifest, engineering_payload = _engineering_manifest_ledger(engineering_ledger)
    engineering_reference = manifest["engineering_evidence"]
    if engineering_reference != {
        "session_id": engineering_manifest["session_id"],
        "commit": engineering_manifest["repository"]["commit"],  # type: ignore[index]
        "manifest_sha256": hashlib.sha256(engineering_payload).hexdigest(),
    }:
        raise EvidenceError("Gate 1 engineering reference is invalid")
    current_state = repository_state(repository.path)
    if current_state != state or current_state.dirty:
        raise EvidenceError("repository does not match Gate 1 engineering evidence")
    expected_paths = {*RAW_PATHS, CANONICAL_PATH, VERIFIER_OUTPUT_PATH}
    artifacts = manifest["artifacts"]
    if not isinstance(artifacts, list):
        raise EvidenceError("Gate 1 artifact list is malformed")
    artifact_map = {item["path"]: item for item in artifacts}  # type: ignore[index]
    if set(artifact_map) != expected_paths or len(artifact_map) != 5:
        raise EvidenceError("Gate 1 artifact inventory is not exact")
    if set(review_ledger.files) != expected_paths | {MANIFEST_NAME}:
        raise EvidenceError("Gate 1 sidecar contains an unregistered file")
    directory_modes = {
        name: mode
        for name, (_fd, _device, _inode, mode, _names) in review_ledger.directories.items()
        if name
    }
    if directory_modes != {"reviews": 0o500} or review_ledger.directories[""][3] != 0o500:
        raise EvidenceError("Gate 1 sidecar directory permissions or layout are not exact")
    if any(snapshot.mode != 0o400 for _payload, snapshot in review_ledger.files.values()):
        raise EvidenceError("Gate 1 artifacts must be immutable")
    review_inputs = manifest["review_inputs"]
    if not isinstance(review_inputs, list) or [item["path"] for item in review_inputs] != list(
        RAW_PATHS
    ):
        raise EvidenceError("Gate 1 review input order is not exact")
    if len({item["reviewer_id_digest"] for item in review_inputs}) != 3:
        raise EvidenceError("Gate 1 reviewer digests must be distinct")
    for item in artifacts:
        relative = item["path"]
        if not isinstance(relative, str):
            raise EvidenceError("Gate 1 artifact path is invalid")
        _data, snapshot = review_ledger.files[relative]
        if (snapshot.size, snapshot.sha256) != (item["bytes"], item["sha256"]):
            raise EvidenceError("Gate 1 artifact metadata does not match retained bytes")
    for review_input in review_inputs:
        artifact = artifact_map[review_input["path"]]
        if artifact["kind"] != "raw_review" or {
            key: artifact[key] for key in ("path", "bytes", "sha256")
        } != {key: review_input[key] for key in ("path", "bytes", "sha256")}:
            raise EvidenceError("Gate 1 raw review records disagree")
    if manifest["canonical_scores"] != artifact_map[CANONICAL_PATH]:
        raise EvidenceError("Gate 1 canonical score records disagree")
    recomputed = _canonical_from_ledgers(engineering_ledger, review_ledger, review_inputs)
    canonical = review_ledger.payload(CANONICAL_PATH)
    if recomputed != canonical:
        raise EvidenceError("canonical scores do not match raw review snapshots")
    score_evidence = read_score_evidence_bytes(canonical)
    verifier = manifest["final_verifier"]
    expected_exit = 0 if score_evidence.passes >= 12 else 1
    if (
        verifier["argv"]
        != _expected_tokenized_argv(engineering.path, review.path, engineering_manifest)
        or verifier["exit_code"] != expected_exit
        or verifier["runs"] != 5
        or verifier["reviewers"] != 3
        or verifier["rows"] != 15
        or verifier["passes"] != score_evidence.passes
    ):
        raise EvidenceError("Gate 1 verifier summary is inconsistent")
    rechecked, expected_output = _run_final_verifier_anchored(
        engineering,
        engineering_ledger,
        review,
        engineering_manifest,
        score_payload=canonical,
    )
    if any(
        rechecked[field] != verifier[field]
        for field in ("exit_code", "runs", "reviewers", "rows", "passes", "source_sha256")
    ):
        raise EvidenceError("Gate 1 verifier result is not reproducible")
    retained = review_ledger.payload(VERIFIER_OUTPUT_PATH)
    if retained != expected_output:
        raise EvidenceError("Gate 1 verifier output is not exact")
    expected_status = PASS_STATUS if expected_exit == 0 else FAIL_STATUS
    if manifest["phase_status"] != expected_status:
        raise EvidenceError("Gate 1 phase status disagrees with verifier outcome")
    review.verify()
    engineering.verify()
    repository.verify()
    review_ledger.revalidate("materialized Gate 1 sidecar")
    engineering_ledger.revalidate("materialized engineering session")
    return "passed" if expected_exit == 0 else "failed"


def verify_gate1_session(
    review_session: Path,
    engineering_session: Path,
    repository_root: Path,
) -> Literal["passed", "failed"]:
    """Independently verify a sealed Gate 1 sidecar and its engineering parent."""

    repository = _git_worktree_root(repository_root)
    engineering = _safe_directory(engineering_session, "engineering session")
    review = _safe_directory(review_session, "Gate 1 sidecar")
    if (
        _is_within(engineering, repository)
        or _is_within(review, repository)
        or _is_within(review, engineering)
        or _is_within(engineering, review)
    ):
        raise EvidenceError("evidence sidecars must remain external and separate")
    repository_anchor = _open_existing_directory_anchor(repository, "repository")
    engineering_anchor = _open_existing_directory_anchor(engineering, "engineering session")
    review_anchor = _open_existing_directory_anchor(review, "Gate 1 sidecar")
    engineering_ledger: _TreeLedger | None = None
    review_ledger: _TreeLedger | None = None
    engineering_context: object | None = None
    review_context: object | None = None
    try:
        _invoke_hook(_POST_ROOT_ANCHOR_HOOK, "engineering", engineering_anchor)
        _invoke_hook(_POST_ROOT_ANCHOR_HOOK, "review", review_anchor)
        repository_anchor.verify()
        engineering_anchor.verify()
        review_anchor.verify()
        engineering_ledger = _TreeLedger.capture(engineering_anchor, "engineering session")
        review_ledger = _TreeLedger.capture(review_anchor, "Gate 1 sidecar")
        _invoke_hook(_POST_LEDGER_CAPTURE_HOOK, "engineering", engineering_ledger)
        _invoke_hook(_POST_LEDGER_CAPTURE_HOOK, "review", review_ledger)
        engineering_context = _materialized_ledger(
            engineering_ledger, engineering.name, "engineering"
        )
        (
            _verified_engineering,
            verified_engineering_anchor,
            verified_engineering_ledger,
        ) = engineering_context.__enter__()  # type: ignore[attr-defined]
        review_context = _materialized_ledger(review_ledger, review.name, "Gate 1 review")
        (
            _verified_review,
            verified_review_anchor,
            _verified_review_ledger,
        ) = review_context.__enter__()  # type: ignore[attr-defined]
        state_before = repository_state(repository)
        if state_before.dirty:
            raise EvidenceError("repository must be clean for Gate 1 verification")
        repository_before = _repository_code_snapshot(repository_anchor)
        _verify_runtime_sources(repository_anchor, state_before.commit)
        verify_completed_session_snapshot(
            engineering,
            repository,
            {
                path: (payload, snapshot.mode)
                for path, (payload, snapshot) in engineering_ledger.files.items()
            },
            {
                path: mode
                for path, (_fd, _dev, _ino, mode, _names) in engineering_ledger.directories.items()
            },
        )
        verified_engineering_ledger.revalidate("materialized engineering session")
        engineering_ledger.revalidate("engineering session")
        review_ledger.revalidate("Gate 1 sidecar")
        outcome = _verify_gate1_contents_anchored(
            verified_review_anchor,
            _verified_review_ledger,
            verified_engineering_anchor,
            verified_engineering_ledger,
            repository_anchor,
            state_before,
            expected_session_id=review.name,
        )
        verified_engineering_ledger.revalidate("materialized engineering session")
        _verified_review_ledger.revalidate("materialized Gate 1 sidecar")
        engineering_ledger.revalidate("engineering session")
        review_ledger.revalidate("Gate 1 sidecar")
        state_after = repository_state(repository)
        if (
            state_after != state_before
            or state_after.dirty
            or _repository_code_snapshot(repository_anchor) != repository_before
        ):
            raise EvidenceError("repository changed during Gate 1 verification")
        repository_anchor.verify()
        engineering_anchor.verify()
        review_anchor.verify()
        return outcome
    finally:
        if review_context is not None:
            review_context.__exit__(None, None, None)  # type: ignore[attr-defined]
        if engineering_context is not None:
            engineering_context.__exit__(None, None, None)  # type: ignore[attr-defined]
        if review_ledger is not None:
            review_ledger.close()
        if engineering_ledger is not None:
            engineering_ledger.close()
        review_anchor.close()
        engineering_anchor.close()
        repository_anchor.close()


def parse_review_assignment(value: str) -> tuple[str, Path]:
    reviewer_id, separator, raw_path = value.partition("=")
    if not separator or not raw_path:
        raise ValueError("reviews must use REVIEWER_ID=CSV_PATH")
    return reviewer_id, Path(raw_path)


__all__ = [
    "FAIL_STATUS",
    "PASS_STATUS",
    "parse_review_assignment",
    "run_gate1_review",
    "verify_gate1_session",
]
