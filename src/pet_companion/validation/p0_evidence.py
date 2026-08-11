"""Strict P0 evidence records and safe local session primitives."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal, get_args
from uuid import uuid4

from jsonschema import Draft202012Validator, FormatChecker, ValidationError

from pet_companion.contracts import load_contract_schema

EVIDENCE_FORMAT_CHECKER = FormatChecker()


@EVIDENCE_FORMAT_CHECKER.checks("date-time")
def _is_calendar_date_time(value: object) -> bool:
    if not isinstance(value, str):
        return True
    normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return False
    return parsed.tzinfo is not None


type ArtifactKind = Literal[
    "schema",
    "wheel_summary",
    "compatibility_summary",
    "compatibility_image",
    "behavior_summary",
    "identity_source",
    "identity_view",
    "identity_manifest",
    "identity_precheck",
    "review_contact_sheet",
    "review_map",
    "review_template",
    "unity_xml",
    "redacted_failure_tail",
]
type CommandName = Literal[
    "sync",
    "pytest",
    "ruff_check",
    "ruff_format",
    "wheel",
    "codex_compatibility",
    "behavior_bakeoff",
    "identity_fixture",
    "identity_bakeoff",
    "identity_precheck",
    "unity_editmode",
    "unity_playmode",
    "review_packet",
]
type CommandStatus = Literal["passed", "failed", "timed_out"]

ARTIFACT_KINDS = frozenset(get_args(ArtifactKind.__value__))
COMMAND_ORDER: tuple[CommandName, ...] = (
    "sync",
    "pytest",
    "ruff_check",
    "ruff_format",
    "wheel",
    "codex_compatibility",
    "behavior_bakeoff",
    "identity_fixture",
    "identity_bakeoff",
    "identity_precheck",
    "unity_editmode",
    "unity_playmode",
    "review_packet",
)
_SUMMARY_KIND_BY_COMMAND: dict[CommandName, str] = {
    "sync": "dependency_sync",
    "pytest": "pytest",
    "ruff_check": "ruff",
    "ruff_format": "ruff",
    "wheel": "wheel",
    "codex_compatibility": "codex_compatibility",
    "behavior_bakeoff": "behavior_bakeoff",
    "identity_fixture": "identity_fixture",
    "identity_bakeoff": "identity_bakeoff",
    "identity_precheck": "identity_precheck",
    "unity_editmode": "unity",
    "unity_playmode": "unity",
    "review_packet": "review_packet",
}


class EvidenceError(ValueError):
    """Raised when evidence is malformed or an evidence path is unsafe."""


@dataclass(frozen=True)
class ArtifactRecord:
    path: str
    kind: ArtifactKind
    bytes: int
    sha256: str


@dataclass(frozen=True)
class DependencySyncSummary:
    kind: Literal["dependency_sync"]
    passed: bool


@dataclass(frozen=True)
class PytestSummary:
    kind: Literal["pytest"]
    passed: bool
    tests: int


@dataclass(frozen=True)
class RuffSummary:
    kind: Literal["ruff"]
    passed: bool
    mode: Literal["check", "format"]


@dataclass(frozen=True)
class WheelSummary:
    kind: Literal["wheel"]
    passed: bool
    contracts: Literal[5]


@dataclass(frozen=True)
class CodexCompatibilitySummary:
    kind: Literal["codex_compatibility"]
    passed: bool
    cli_version: str
    app_server_version: str
    max_concurrent_turns: int
    authenticated: bool
    image_generation: bool
    imagegen_skill_ready: bool
    concurrency_smoke_passed: bool
    security_canary_passed: bool


@dataclass(frozen=True)
class BehaviorBakeoffSummary:
    kind: Literal["behavior_bakeoff"]
    requested_runs: int
    completed_runs: int
    degraded_runs: int
    max_latency_ms: int


@dataclass(frozen=True)
class IdentityFixtureSummary:
    kind: Literal["identity_fixture"]
    bytes: int
    sha256: str


@dataclass(frozen=True)
class IdentityBakeoffSummary:
    kind: Literal["identity_bakeoff"]
    runs: int
    views: int


@dataclass(frozen=True)
class IdentityPrecheckSummary:
    kind: Literal["identity_precheck"]
    runs: int
    views: int
    source_sha256: str
    gate1: Literal["not_evaluated"]


@dataclass(frozen=True)
class UnitySummary:
    kind: Literal["unity"]
    mode: Literal["editmode", "playmode"]
    total: int
    passed: int
    failed: int
    skipped: int
    inconclusive: int


@dataclass(frozen=True)
class ReviewPacketSummary:
    kind: Literal["review_packet"]
    candidates: int
    templates: int


@dataclass(frozen=True)
class FailureSummary:
    kind: Literal["failure"]
    category: Literal[
        "nonzero_exit",
        "timeout",
        "dirty_repository",
        "changed_head",
        "unsafe_output",
        "invalid_summary",
    ]


type CommandSummary = (
    DependencySyncSummary
    | PytestSummary
    | RuffSummary
    | WheelSummary
    | CodexCompatibilitySummary
    | BehaviorBakeoffSummary
    | IdentityFixtureSummary
    | IdentityBakeoffSummary
    | IdentityPrecheckSummary
    | UnitySummary
    | ReviewPacketSummary
    | FailureSummary
)


@dataclass(frozen=True)
class CommandRecord:
    name: CommandName
    argv: tuple[str, ...]
    started_at_utc: str
    ended_at_utc: str
    exit_code: int
    status: CommandStatus
    summary: CommandSummary


def _new_session_id() -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    return f"{timestamp}-{uuid4().hex}"


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _git_worktree_root(repository_root: Path) -> Path:
    try:
        result = subprocess.run(
            ["git", "-C", os.fspath(repository_root), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise EvidenceError("repository root must be inside a Git worktree") from error
    output = result.stdout.strip()
    if not output:
        raise EvidenceError("repository root must be inside a Git worktree")
    return Path(output).resolve(strict=True)


def _reject_symlink_components(path: Path) -> None:
    absolute = path.absolute()
    components = list(reversed(absolute.parents)) + [absolute]
    for component in components:
        try:
            metadata = component.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise EvidenceError("cannot inspect evidence root") from error
        if stat.S_ISLNK(metadata.st_mode):
            raise EvidenceError("evidence root and its ancestors must not be symlinks")


def create_session(evidence_root: Path, repository_root: Path) -> Path:
    """Create a fresh private evidence session outside the selected Git worktree."""

    repository = repository_root.resolve(strict=True)
    worktree = _git_worktree_root(repository)
    root_input = evidence_root.expanduser().absolute()
    _reject_symlink_components(root_input)
    root = root_input.resolve(strict=False)
    if root == worktree or _is_relative_to(root, worktree):
        raise EvidenceError("evidence root must be outside Git worktree")

    parent = worktree.parent
    try:
        _git_worktree_root(parent)
    except EvidenceError:
        pass
    else:
        if root == parent:
            raise EvidenceError("evidence root must be outside Git worktree parent")

    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as error:
        raise EvidenceError("cannot create evidence root") from error
    if not root.is_dir():
        raise EvidenceError("evidence root must be a directory")

    session = root / _new_session_id()
    try:
        session.mkdir(mode=0o700)
    except FileExistsError as error:
        raise EvidenceError("evidence session already exists") from error
    except OSError as error:
        raise EvidenceError("cannot create evidence session") from error
    return session


def _directory_open_flags() -> int:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory:
        raise EvidenceError("this platform cannot anchor evidence directories safely")
    return os.O_RDONLY | nofollow | directory | getattr(os, "O_CLOEXEC", 0)


def _open_session_directory(session_dir: Path) -> tuple[int, Path, os.stat_result]:
    try:
        session_input = session_dir.expanduser().absolute()
        input_metadata = session_input.lstat()
        if stat.S_ISLNK(input_metadata.st_mode) or not stat.S_ISDIR(input_metadata.st_mode):
            raise EvidenceError("session directory must be a real directory")
        canonical = session_input.resolve(strict=True)
        canonical_metadata = canonical.lstat()
        if (
            stat.S_ISLNK(canonical_metadata.st_mode)
            or not stat.S_ISDIR(canonical_metadata.st_mode)
            or (input_metadata.st_dev, input_metadata.st_ino)
            != (canonical_metadata.st_dev, canonical_metadata.st_ino)
        ):
            raise EvidenceError("session directory must resolve to the same real directory")
        descriptor = os.open(canonical, _directory_open_flags())
    except EvidenceError:
        raise
    except (FileNotFoundError, OSError) as error:
        raise EvidenceError("cannot open session directory safely") from error

    try:
        opened = os.fstat(descriptor)
    except OSError as error:
        os.close(descriptor)
        raise EvidenceError("cannot inspect session directory") from error
    if not stat.S_ISDIR(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
        canonical_metadata.st_dev,
        canonical_metadata.st_ino,
    ):
        os.close(descriptor)
        raise EvidenceError("session directory changed while being opened")
    return descriptor, canonical, opened


def _artifact_relative_components(session_dir: Path, path: Path) -> tuple[str, ...]:
    session_input = session_dir.expanduser().absolute()
    artifact_input = path.expanduser().absolute()
    try:
        relative = artifact_input.relative_to(session_input)
    except ValueError as error:
        raise EvidenceError("evidence artifact must be below the session directory") from error
    components = relative.parts
    if not components or any(component in {"", ".", ".."} for component in components):
        raise EvidenceError("evidence artifact must have a safe relative path")
    return components


def _open_artifact_below_session(session_descriptor: int, components: tuple[str, ...]) -> int:
    try:
        parent_descriptor = os.dup(session_descriptor)
    except OSError as error:
        raise EvidenceError("cannot anchor evidence artifact traversal") from error
    try:
        for component in components[:-1]:
            child_descriptor = os.open(
                component,
                _directory_open_flags(),
                dir_fd=parent_descriptor,
            )
            try:
                child_metadata = os.fstat(child_descriptor)
                if not stat.S_ISDIR(child_metadata.st_mode):
                    raise EvidenceError("evidence artifact parent must be a directory")
            except BaseException:
                os.close(child_descriptor)
                raise
            os.close(parent_descriptor)
            parent_descriptor = child_descriptor

        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        return os.open(components[-1], flags, dir_fd=parent_descriptor)
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot open evidence artifact safely") from error
    finally:
        os.close(parent_descriptor)


def _hash_open_regular_file(descriptor: int) -> tuple[int, str, os.stat_result]:
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise EvidenceError("evidence artifact must be a regular file")
        digest = hashlib.sha256()
        byte_count = 0
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            byte_count += len(chunk)
        after = os.fstat(descriptor)
    except OSError as error:
        raise EvidenceError("cannot read evidence artifact") from error

    identity_before = (before.st_dev, before.st_ino, before.st_size)
    identity_after = (after.st_dev, after.st_ino, after.st_size)
    if identity_before != identity_after or byte_count != after.st_size:
        raise EvidenceError("evidence artifact changed while being read")
    return byte_count, digest.hexdigest(), after


def _file_binding(metadata: os.stat_result) -> tuple[int, int, int, int]:
    return (metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_size)


def record_artifact(session_dir: Path, path: Path, kind: ArtifactKind) -> ArtifactRecord:
    """Hash one regular artifact from one stable byte snapshot."""

    if kind not in ARTIFACT_KINDS:
        raise EvidenceError("unknown artifact kind")
    components = _artifact_relative_components(session_dir, path)
    session_descriptor: int | None = None
    artifact_descriptor: int | None = None
    verification_descriptor: int | None = None
    try:
        session_descriptor, _, session_metadata = _open_session_directory(session_dir)
        artifact_descriptor = _open_artifact_below_session(session_descriptor, components)
        byte_count, digest, artifact_metadata = _hash_open_regular_file(artifact_descriptor)
        if not _session_path_matches_descriptor(session_dir, session_metadata):
            raise EvidenceError("session directory changed while recording artifact")
        verification_descriptor = _open_artifact_below_session(session_descriptor, components)
        verification_metadata = os.fstat(verification_descriptor)
        if not stat.S_ISREG(verification_metadata.st_mode) or _file_binding(
            verification_metadata
        ) != _file_binding(artifact_metadata):
            raise EvidenceError("evidence artifact binding changed while being recorded")
        if not _session_path_matches_descriptor(session_dir, session_metadata):
            raise EvidenceError("session directory changed while recording artifact")
    except OSError as error:
        raise EvidenceError("cannot revalidate evidence artifact binding") from error
    finally:
        if verification_descriptor is not None:
            os.close(verification_descriptor)
        if artifact_descriptor is not None:
            os.close(artifact_descriptor)
        if session_descriptor is not None:
            os.close(session_descriptor)

    return ArtifactRecord(
        path="/".join(components),
        kind=kind,
        bytes=byte_count,
        sha256=digest,
    )


@lru_cache(maxsize=1)
def _manifest_validator() -> Draft202012Validator:
    return Draft202012Validator(
        load_contract_schema("p0-evidence.schema.json"),
        format_checker=EVIDENCE_FORMAT_CHECKER,
    )


def _validate_command_semantics(manifest: dict[str, object]) -> None:
    commands = manifest["commands"]
    if not isinstance(commands, list):
        raise EvidenceError("commands must be an array")
    names = tuple(command["name"] for command in commands)
    expected_prefix = COMMAND_ORDER[: len(names)]
    if names != expected_prefix:
        raise EvidenceError("commands must be unique and follow the required runner order")

    phase = manifest["phase_status"]
    if phase == "engineering_complete_waiting_for_human" and names != COMMAND_ORDER:
        raise EvidenceError("complete evidence requires every command exactly once")

    saw_failure = False
    for index, command in enumerate(commands):
        name = command["name"]
        status = command["status"]
        exit_code = command["exit_code"]
        summary = command["summary"]
        summary_kind = summary["kind"]
        if status == "passed":
            if exit_code != 0:
                raise EvidenceError("passed command must have exit code zero")
            if summary_kind != _SUMMARY_KIND_BY_COMMAND[name]:
                raise EvidenceError("passed command has the wrong summary kind")
            if (
                summary_kind
                in {
                    "dependency_sync",
                    "pytest",
                    "ruff",
                    "wheel",
                    "codex_compatibility",
                }
                and summary["passed"] is not True
            ):
                raise EvidenceError("passed command summary must report passed")
            if summary_kind == "ruff":
                expected_mode = "check" if name == "ruff_check" else "format"
                if summary["mode"] != expected_mode:
                    raise EvidenceError("ruff command has the wrong summary mode")
            if summary_kind == "unity":
                expected_mode = "editmode" if name == "unity_editmode" else "playmode"
                if summary["mode"] != expected_mode:
                    raise EvidenceError("Unity command has the wrong summary mode")
        else:
            if summary_kind != "failure":
                raise EvidenceError("failed command must use a failure summary")
            if exit_code == 0:
                raise EvidenceError("failed command must have a nonzero exit code")
            if index != len(commands) - 1:
                raise EvidenceError("no commands may follow a failed command")
            saw_failure = True

    if phase == "running" and saw_failure:
        raise EvidenceError("running evidence cannot contain a failed command")
    if phase == "failed" and not saw_failure and not manifest["caveats"]:
        raise EvidenceError("failed evidence requires a command failure or caveat")
    if phase == "engineering_complete_waiting_for_human":
        _validate_complete_summary_semantics(manifest, commands)


def _validate_complete_summary_semantics(
    manifest: dict[str, object], commands: list[dict[str, object]]
) -> None:
    summaries = {command["name"]: command["summary"] for command in commands}
    artifacts = manifest["artifacts"]

    def require_artifact(path: str, kind: str, label: str) -> dict[str, object]:
        matches = [artifact for artifact in artifacts if artifact["path"] == path]
        if len(matches) != 1 or matches[0]["kind"] != kind:
            raise EvidenceError(f"{label} must reference exactly one {kind} artifact")
        return matches[0]

    codex = manifest["codex"]
    codex_summary = summaries["codex_compatibility"]
    codex_fields = (
        "cli_version",
        "app_server_version",
        "max_concurrent_turns",
        "authenticated",
        "image_generation",
        "imagegen_skill_ready",
        "concurrency_smoke_passed",
        "security_canary_passed",
    )
    if codex_summary["passed"] is not True or any(
        codex_summary[field] != codex[field] for field in codex_fields
    ):
        raise EvidenceError("Codex command summary must match the completed component")
    capability_fields = (
        "authenticated",
        "image_generation",
        "imagegen_skill_ready",
        "concurrency_smoke_passed",
        "security_canary_passed",
    )
    if any(codex_summary[field] is not True for field in capability_fields):
        raise EvidenceError("Codex command summary must report every capability passed")

    behavior = manifest["behavior"]
    behavior_summary = summaries["behavior_bakeoff"]
    behavior_fields = ("requested_runs", "completed_runs", "degraded_runs")
    if tuple(behavior_summary[field] for field in behavior_fields) != (
        20,
        20,
        behavior["degraded_runs"],
    ) or any(behavior_summary[field] != behavior[field] for field in behavior_fields):
        raise EvidenceError("behavior command summary must be exact and match the component")
    if not 0 <= behavior_summary["degraded_runs"] <= 2:
        raise EvidenceError("behavior command summary has an invalid degraded count")
    require_artifact(
        behavior["results_artifact"],
        "behavior_summary",
        "behavior results_artifact",
    )

    fixture_summary = summaries["identity_fixture"]
    if fixture_summary["bytes"] <= 0:
        raise EvidenceError("identity fixture command summary must report positive bytes")
    bakeoff_summary = summaries["identity_bakeoff"]
    if (bakeoff_summary["runs"], bakeoff_summary["views"]) != (5, 15):
        raise EvidenceError("identity bake-off command summary must report 5 runs and 15 views")
    precheck_summary = summaries["identity_precheck"]
    if (
        precheck_summary["runs"],
        precheck_summary["views"],
        precheck_summary["gate1"],
    ) != (5, 15, "not_evaluated"):
        raise EvidenceError("identity precheck command summary must report exact pending counts")
    if precheck_summary["source_sha256"] != fixture_summary["sha256"]:
        raise EvidenceError("identity command summaries must agree on the source digest")

    identity = manifest["identity"]
    source_artifact = require_artifact(
        identity["source_artifact"],
        "identity_source",
        "identity source_artifact",
    )
    if (
        source_artifact["bytes"] != fixture_summary["bytes"]
        or source_artifact["sha256"] != fixture_summary["sha256"]
        or source_artifact["sha256"] != precheck_summary["source_sha256"]
    ):
        raise EvidenceError("identity source artifact must match command summaries")

    unity = manifest["unity"]
    if unity["editmode_artifact"] == unity["playmode_artifact"]:
        raise EvidenceError("Unity artifacts must use distinct paths")
    require_artifact(unity["editmode_artifact"], "unity_xml", "Unity editmode_artifact")
    require_artifact(unity["playmode_artifact"], "unity_xml", "Unity playmode_artifact")

    for name in ("unity_editmode", "unity_playmode"):
        unity_summary = summaries[name]
        if (
            unity_summary["total"] <= 0
            or unity_summary["passed"] != unity_summary["total"]
            or unity_summary["failed"] != 0
            or unity_summary["skipped"] != 0
            or unity_summary["inconclusive"] != 0
        ):
            raise EvidenceError("Unity command summary must report a nonempty clean pass")

    review_summary = summaries["review_packet"]
    if (review_summary["candidates"], review_summary["templates"]) != (5, 3):
        raise EvidenceError(
            "review packet command summary must report 5 candidates and 3 templates"
        )


def validate_manifest(manifest: dict[str, object]) -> None:
    """Validate the strict P0 schema and cross-record phase semantics."""

    if not isinstance(manifest, dict):
        raise EvidenceError("P0 evidence manifest must be an object")
    try:
        _manifest_validator().validate(manifest)
    except ValidationError as error:
        raise EvidenceError("P0 evidence manifest does not match its schema") from error

    artifacts = manifest["artifacts"]
    paths = [artifact["path"] for artifact in artifacts]
    if len(paths) != len(set(paths)):
        raise EvidenceError("artifact paths must be unique")
    _validate_command_semantics(manifest)


def _new_manifest_temp_name() -> str:
    return f".manifest.json.{uuid4().hex}.tmp"


def _session_path_matches_descriptor(session_dir: Path, expected: os.stat_result) -> bool:
    descriptor: int | None = None
    try:
        descriptor, _, actual = _open_session_directory(session_dir)
        return (actual.st_dev, actual.st_ino) == (expected.st_dev, expected.st_ino)
    except EvidenceError:
        return False
    finally:
        if descriptor is not None:
            os.close(descriptor)


def write_manifest_atomic(session_dir: Path, manifest: dict[str, object]) -> Path:
    """Validate and atomically publish a mode-0600 P0 manifest."""

    try:
        encoded = (
            json.dumps(
                manifest,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise EvidenceError("cannot serialize P0 evidence manifest") from error
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise EvidenceError("P0 evidence manifest must serialize to an object")
    validate_manifest(decoded)

    session_descriptor: int | None = None
    session: Path | None = None
    session_metadata: os.stat_result | None = None
    temporary_metadata: os.stat_result | None = None
    temporary_name: str | None = None
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor: int | None = None
    temporary_created = False
    try:
        session_descriptor, session, session_metadata = _open_session_directory(session_dir)
        temporary_name = _new_manifest_temp_name()
        descriptor = os.open(
            temporary_name,
            flags,
            0o600,
            dir_fd=session_descriptor,
        )
        temporary_created = True
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as handle:
            descriptor = None
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
            temporary_metadata = os.fstat(handle.fileno())
            if not stat.S_ISREG(temporary_metadata.st_mode) or temporary_metadata.st_size != len(
                encoded
            ):
                raise EvidenceError("temporary manifest changed while being written")
        if not _session_path_matches_descriptor(session_dir, session_metadata):
            raise EvidenceError("session directory changed during manifest publication")
        os.replace(
            temporary_name,
            "manifest.json",
            src_dir_fd=session_descriptor,
            dst_dir_fd=session_descriptor,
        )
        temporary_created = False
        os.fsync(session_descriptor)
        if not _session_path_matches_descriptor(session_dir, session_metadata):
            raise EvidenceError("session directory binding changed after manifest publication")
        manifest_descriptor = os.open(
            "manifest.json",
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=session_descriptor,
        )
        try:
            manifest_metadata = os.fstat(manifest_descriptor)
        finally:
            os.close(manifest_descriptor)
        if (
            temporary_metadata is None
            or not stat.S_ISREG(manifest_metadata.st_mode)
            or _file_binding(manifest_metadata) != _file_binding(temporary_metadata)
        ):
            raise EvidenceError("published manifest binding does not match the written file")
        if not _session_path_matches_descriptor(session_dir, session_metadata):
            raise EvidenceError("session directory binding changed after manifest publication")
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot publish P0 evidence manifest") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temporary_created and temporary_name is not None and session_descriptor is not None:
            try:
                os.unlink(temporary_name, dir_fd=session_descriptor)
            except FileNotFoundError:
                pass
            except OSError:
                pass
        if session_descriptor is not None:
            os.close(session_descriptor)
    if session is None:
        raise EvidenceError("session directory could not be opened")
    return session / "manifest.json"
