"""Strict P0 evidence records and safe local session primitives."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import os
import re
import stat
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from functools import lru_cache
from io import BytesIO, StringIO
from pathlib import Path, PurePosixPath
from typing import Literal, get_args
from uuid import uuid4

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from PIL import Image, UnidentifiedImageError

from pet_companion.contracts import load_contract_schema

EVIDENCE_FORMAT_CHECKER = FormatChecker()

MAX_COMMAND_OUTPUT_BYTES = 64 * 1024
MAX_UNITY_XML_BYTES = 8 * 1024 * 1024
# Evidence measures the whole director call, so it permits bounded accounting overhead
# beyond the unchanged 30-second model deadline.
BEHAVIOR_EVIDENCE_ELAPSED_CEILING_MS = 30_000 + 1_000
EDITMODE_SENTINELS = (
    "AcceptsSharedValidFixture",
    "RejectsSharedInvalidFixture",
    "RejectsUnknownAction",
    "RejectsNonFiniteNumbersAtTransportBoundary",
    "RejectsDuplicateProperties",
)
PLAYMODE_SENTINELS = (
    "ValidChunkedUtf8ResponsePlaysPlan",
    "InvalidAndMalformedResponsesUseOfflineFallback",
    "OversizedDeclaredAndChunkedResponsesUseOfflineFallback",
    "DisconnectAndTimeoutUseOfflineFallback",
    "RedirectDoesNotReachTrapEndpoint",
    "OverlappingRequestsUseLatestResponseAndFinishesFirstCoroutine",
    "InvalidPlanFallsBackToIdle",
    "AutonomousLoopEmitsAValidActionWithoutServer",
    "AutonomousLoopRoutesSelectionThroughRuntime",
    "MissingServerReplacesActiveActionWithOfflineIdle",
)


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


class UntrustedEvidenceError(EvidenceError):
    """Raised when integrity is uncertain and no trusted manifest may be published."""


class IncompleteEvidenceError(EvidenceError):
    """A structurally trusted, enumerable gate outcome that did not pass."""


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


@dataclass(frozen=True)
class RepositoryState:
    commit: str
    dirty: bool


@dataclass(frozen=True)
class UnityXmlCounts:
    total: int
    passed: int
    failed: int
    skipped: int
    inconclusive: int


@dataclass(frozen=True)
class _UnityXmlSnapshot:
    payload: bytes
    metadata: os.stat_result
    sha256: str


class RecordedCommandError(EvidenceError):
    """A command failure whose sanitized record has already been retained."""

    def __init__(
        self,
        record: CommandRecord,
        failure_artifact: ArtifactRecord | None = None,
    ) -> None:
        super().__init__(f"recorded command failed: {record.summary.category}")
        self.record = record
        self.failure_artifact = failure_artifact


class UntrustedCommandError(RecordedCommandError, UntrustedEvidenceError):
    """A recorded command failure that invalidates the whole session's trust."""


type CommandOutputParser = Callable[[bytes, bytes], CommandSummary]
type ProcessStartVerifier = Callable[[int], None | Awaitable[None]]


_SUMMARY_TYPE_BY_COMMAND: dict[CommandName, type[CommandSummary]] = {
    "sync": DependencySyncSummary,
    "pytest": PytestSummary,
    "ruff_check": RuffSummary,
    "ruff_format": RuffSummary,
    "wheel": WheelSummary,
    "codex_compatibility": CodexCompatibilitySummary,
    "behavior_bakeoff": BehaviorBakeoffSummary,
    "identity_fixture": IdentityFixtureSummary,
    "identity_bakeoff": IdentityBakeoffSummary,
    "identity_precheck": IdentityPrecheckSummary,
    "unity_editmode": UnitySummary,
    "unity_playmode": UnitySummary,
    "review_packet": ReviewPacketSummary,
}


def _utc_timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _read_only_git_environment() -> dict[str, str]:
    environment = os.environ.copy()
    redirected_git_variables = {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_NAMESPACE",
        "GIT_SHALLOW_FILE",
        "GIT_REPLACE_REF_BASE",
    }
    for key in tuple(environment):
        if key in redirected_git_variables or key.startswith(
            ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
        ):
            environment.pop(key)
    environment.update(
        {
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
        }
    )
    return environment


def repository_state(repository_root: Path) -> RepositoryState:
    """Return the selected repository's commit and non-ignored dirty state."""

    try:
        repository = repository_root.expanduser().resolve(strict=True)
        head = subprocess.run(
            ["git", "-C", os.fspath(repository), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
            env=_read_only_git_environment(),
            cwd=repository,
        ).stdout.strip()
        status_output = subprocess.run(
            [
                "git",
                "-C",
                os.fspath(repository),
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
                "--ignored=no",
            ],
            check=True,
            capture_output=True,
            timeout=10,
            env=_read_only_git_environment(),
            cwd=repository,
        ).stdout
        verified_head = subprocess.run(
            ["git", "-C", os.fspath(repository), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
            env=_read_only_git_environment(),
            cwd=repository,
        ).stdout.strip()
    except (OSError, RuntimeError, RecursionError, subprocess.SubprocessError) as error:
        raise EvidenceError("cannot inspect repository state") from error
    if head != verified_head:
        raise EvidenceError("repository HEAD changed during inspection")
    if len(head) not in range(40, 65) or any(
        character not in "0123456789abcdef" for character in head
    ):
        raise EvidenceError("repository HEAD is invalid")
    return RepositoryState(commit=head, dirty=bool(status_output))


def _failure_category_for_state(
    state: RepositoryState,
    expected_head: str,
) -> Literal["dirty_repository", "changed_head"] | None:
    if state.commit != expected_head:
        return "changed_head"
    if state.dirty:
        return "dirty_repository"
    return None


def _validate_command_argv(argv: Sequence[str]) -> tuple[str, ...]:
    if isinstance(argv, (str, bytes)):
        raise EvidenceError("command argv must be a nonempty string sequence")
    exact = tuple(argv)
    if not exact or any(not isinstance(argument, str) or "\x00" in argument for argument in exact):
        raise EvidenceError("command argv must be a nonempty string sequence")
    return exact


def _inode_binding(metadata: os.stat_result) -> tuple[int, int]:
    return (metadata.st_dev, metadata.st_ino)


def _entry_metadata(directory_descriptor: int, name: str) -> os.stat_result:
    try:
        return os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
    except OSError as error:
        raise EvidenceError("anchored evidence entry is missing") from error


def _entry_matches(
    directory_descriptor: int,
    name: str,
    expected: tuple[int, int],
) -> bool:
    try:
        metadata = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
    except OSError:
        return False
    return _inode_binding(metadata) == expected


def _open_or_create_directory_below(
    parent_descriptor: int,
    components: Sequence[str],
) -> tuple[int, os.stat_result]:
    try:
        descriptor = os.dup(parent_descriptor)
    except OSError as error:
        raise EvidenceError("cannot anchor evidence parent") from error
    try:
        for component in components:
            try:
                os.mkdir(component, 0o700, dir_fd=descriptor)
            except FileExistsError:
                pass
            except OSError as error:
                raise EvidenceError("cannot create anchored evidence parent") from error
            try:
                child = os.open(component, _directory_open_flags(), dir_fd=descriptor)
            except OSError as error:
                raise EvidenceError("cannot open anchored evidence parent") from error
            try:
                child_metadata = os.fstat(child)
            except OSError as error:
                os.close(child)
                raise EvidenceError("cannot inspect anchored evidence parent") from error
            if not stat.S_ISDIR(child_metadata.st_mode):
                os.close(child)
                raise EvidenceError("anchored evidence parent must be a directory")
            previous_descriptor = descriptor
            descriptor = child
            try:
                os.close(previous_descriptor)
            except OSError as error:
                raise EvidenceError("cannot release anchored evidence parent") from error
        try:
            return descriptor, os.fstat(descriptor)
        except OSError as error:
            raise EvidenceError("cannot inspect anchored evidence parent") from error
    except BaseException:
        os.close(descriptor)
        raise


@dataclass(frozen=True)
class _BoundedPipeOutput:
    payload: bytes
    overflowed: bool


async def _drain_bounded_pipe(reader: asyncio.StreamReader) -> _BoundedPipeOutput:
    """Drain one child pipe to EOF while retaining only a bounded prefix."""

    retained = bytearray()
    overflowed = False
    while True:
        chunk = await reader.read(64 * 1024)
        if not chunk:
            break
        remaining = MAX_COMMAND_OUTPUT_BYTES - len(retained)
        if remaining > 0:
            retained.extend(chunk[:remaining])
        if len(chunk) > remaining:
            overflowed = True
    return _BoundedPipeOutput(bytes(retained), overflowed)


async def _stop_exact_child(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        process.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(process.wait(), timeout=0.1)
    except TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(process.wait(), timeout=0.1)
        except TimeoutError:
            return


async def _wait_exact_child(process: asyncio.subprocess.Process, timeout: float) -> None:
    """Wait for the direct child status without waiting for inherited pipe EOF."""

    deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
    while process.returncode is None:
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError
        await asyncio.sleep(min(0.01, max(0.0, deadline - asyncio.get_running_loop().time())))


async def _cleanup_process_and_pipe_drains(
    process: asyncio.subprocess.Process,
    drain_tasks: tuple[asyncio.Task[_BoundedPipeOutput], asyncio.Task[_BoundedPipeOutput]],
) -> None:
    """Bound cleanup for the exact child and both local pipe readers."""

    _close_subprocess_pipe_transports(process)
    await _stop_exact_child(process)
    for task in drain_tasks:
        if not task.done():
            task.cancel()
    try:
        await asyncio.wait_for(
            asyncio.gather(*drain_tasks, return_exceptions=True),
            timeout=0.25,
        )
    except TimeoutError:
        for task in drain_tasks:
            task.cancel()


def _close_subprocess_pipe_transports(process: asyncio.subprocess.Process) -> None:
    """Close asyncio's local pipe transports when descendants retain inherited writers."""

    transport = getattr(process, "_transport", None)
    get_pipe_transport = getattr(transport, "get_pipe_transport", None)
    if not callable(get_pipe_transport):
        return
    for descriptor in (1, 2):
        pipe_transport = get_pipe_transport(descriptor)
        if pipe_transport is not None:
            pipe_transport.close()


async def _collect_pipe_drains(
    process: asyncio.subprocess.Process,
    drain_tasks: tuple[asyncio.Task[_BoundedPipeOutput], asyncio.Task[_BoundedPipeOutput]],
    *,
    timeout: float,
) -> tuple[_BoundedPipeOutput, _BoundedPipeOutput] | None:
    _done, pending = await asyncio.wait(drain_tasks, timeout=max(0.0, timeout))
    if pending:
        _close_subprocess_pipe_transports(process)
        for task in pending:
            task.cancel()
        try:
            await asyncio.wait_for(
                asyncio.gather(*drain_tasks, return_exceptions=True),
                timeout=0.1,
            )
        except TimeoutError:
            pass
        return None
    results: list[_BoundedPipeOutput] = []
    for task in drain_tasks:
        try:
            results.append(task.result())
        except Exception as error:
            raise UntrustedEvidenceError("cannot drain bounded command output") from error
    return results[0], results[1]


def _write_all(descriptor: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("write made no progress")
        remaining = remaining[written:]


def _validate_summary(name: CommandName, summary: CommandSummary, repository_root: Path) -> None:
    if type(summary) is not _SUMMARY_TYPE_BY_COMMAND[name]:
        raise EvidenceError("command parser returned an invalid summary")
    if summary.kind != _SUMMARY_KIND_BY_COMMAND[name]:
        raise EvidenceError("command parser returned the wrong summary kind")
    sensitive_prefixes = {
        os.fspath(repository_root.resolve(strict=True)),
        os.fspath(Path.home().resolve(strict=True)),
    }
    for field in fields(summary):
        value = getattr(summary, field.name)
        if type(value) not in {str, int, bool}:
            raise EvidenceError("command summary fields must be whitelisted scalars")
        if isinstance(value, str):
            if len(value.encode("utf-8")) > 256 or any(
                character in value for character in "\r\n\x00"
            ):
                raise EvidenceError("command summary string is not bounded")
            if any(prefix and prefix in value for prefix in sensitive_prefixes):
                raise EvidenceError("command summary contains a sensitive path")


def _write_failure_tail(
    session_dir: Path,
    session_descriptor: int,
    commands_descriptor: int,
    commands_binding: tuple[int, int],
    name: CommandName,
    category: str,
) -> ArtifactRecord:
    if not _entry_matches(session_descriptor, "commands", commands_binding):
        raise EvidenceError("command directory binding changed")
    commands_dir = session_dir / "commands"
    tail_path = commands_dir / f"{name}.failure.txt"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(tail_path.name, flags, 0o600, dir_fd=commands_descriptor)
        try:
            os.fchmod(descriptor, 0o600)
            _write_all(descriptor, f"failure_category={category}\n".encode("ascii"))
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError as error:
        raise EvidenceError("cannot retain redacted command failure") from error
    return record_artifact(session_dir, tail_path, "redacted_failure_tail")


async def run_recorded_command(
    name: CommandName,
    argv: Sequence[str],
    *,
    repository_root: Path,
    session_dir: Path,
    parser: CommandOutputParser,
    records: list[CommandRecord],
    artifacts: list[ArtifactRecord] | None = None,
    expected_head: str | None = None,
    timeout_seconds: float = 300.0,
    env_overrides: Mapping[str, str] | None = None,
    retain_failure_tail: bool = False,
    process_start_verifier: ProcessStartVerifier | None = None,
) -> CommandRecord:
    """Run one argv command and retain only a strict parsed evidence record."""

    if name not in COMMAND_ORDER:
        raise EvidenceError("unknown command name")
    exact_argv = _validate_command_argv(argv)
    if timeout_seconds <= 0:
        raise EvidenceError("command timeout must be positive")
    if retain_failure_tail and artifacts is None:
        raise EvidenceError("retained command failures require artifact registration")
    if process_start_verifier is not None and not callable(process_start_verifier):
        raise EvidenceError("process-start verifier must be callable")
    session_descriptor, session, _ = _open_session_directory(session_dir)
    commands_descriptor: int | None = None
    commands_binding: tuple[int, int] | None = None
    process: asyncio.subprocess.Process | None = None
    drain_tasks: (
        tuple[asyncio.Task[_BoundedPipeOutput], asyncio.Task[_BoundedPipeOutput]] | None
    ) = None
    return_code = 127
    timed_out = False
    output_overflowed = False
    output_integrity_error: UntrustedEvidenceError | None = None
    process_start_error: Exception | None = None
    stdout = b""
    stderr = b""
    environment = os.environ.copy()
    try:
        commands_descriptor, commands_metadata = _open_or_create_directory_below(
            session_descriptor, ("commands",)
        )
        commands_binding = _inode_binding(commands_metadata)
        started_at = _utc_timestamp()
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        before = repository_state(repository_root)
        bound_head = expected_head or before.commit

        def fail(
            category: Literal[
                "nonzero_exit",
                "timeout",
                "dirty_repository",
                "changed_head",
                "unsafe_output",
                "invalid_summary",
            ],
            exit_code: int,
            *,
            status: Literal["failed", "timed_out"] = "failed",
            untrusted: bool = False,
        ) -> RecordedCommandError:
            record = CommandRecord(
                name=name,
                argv=exact_argv,
                started_at_utc=started_at,
                ended_at_utc=_utc_timestamp(),
                exit_code=exit_code if exit_code != 0 else 1,
                status=status,
                summary=FailureSummary(kind="failure", category=category),
            )
            records.append(record)
            failure_artifact = None
            if retain_failure_tail and not untrusted:
                assert commands_descriptor is not None and commands_binding is not None
                failure_artifact = _write_failure_tail(
                    session,
                    session_descriptor,
                    commands_descriptor,
                    commands_binding,
                    name,
                    category,
                )
                if artifacts is not None:
                    artifacts.append(failure_artifact)
            error_type = UntrustedCommandError if untrusted else RecordedCommandError
            return error_type(record, failure_artifact)

        before_category = _failure_category_for_state(before, bound_head)
        if before_category is not None:
            raise fail(before_category, 1, untrusted=True)
        if env_overrides:
            if any(
                not isinstance(key, str)
                or not isinstance(value, str)
                or not key
                or "=" in key
                or "\x00" in key
                or "\x00" in value
                for key, value in env_overrides.items()
            ):
                raise EvidenceError("command environment overrides are invalid")
            environment.update(env_overrides)

        cancelled: asyncio.CancelledError | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                *exact_argv,
                cwd=os.fspath(repository_root.resolve(strict=True)),
                env=environment,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            if process.stdout is None or process.stderr is None:
                raise UntrustedEvidenceError("command pipes are unavailable")
            drain_tasks = (
                asyncio.create_task(_drain_bounded_pipe(process.stdout)),
                asyncio.create_task(_drain_bounded_pipe(process.stderr)),
            )
            if process_start_verifier is not None:
                try:
                    verification = process_start_verifier(process.pid)
                    if verification is not None:
                        await verification
                except asyncio.CancelledError:
                    raise
                except Exception as error:  # noqa: BLE001 - fail closed without retention
                    process_start_error = error
            if process_start_error is None:
                try:
                    remaining = max(0.0, deadline - asyncio.get_running_loop().time())
                    await _wait_exact_child(process, remaining)
                except TimeoutError:
                    timed_out = True
                    await _stop_exact_child(process)
            elif process.returncode is None:
                await _stop_exact_child(process)
            return_code = process.returncode if process.returncode is not None else 127
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            drained: tuple[_BoundedPipeOutput, _BoundedPipeOutput] | None = None
            try:
                drained = await _collect_pipe_drains(process, drain_tasks, timeout=remaining)
            except UntrustedEvidenceError as error:
                output_integrity_error = error
            if drained is None:
                timed_out = True
            else:
                stdout_result, stderr_result = drained
                stdout = stdout_result.payload
                stderr = stderr_result.payload
                if stdout_result.overflowed or stderr_result.overflowed:
                    output_overflowed = True
        except asyncio.CancelledError as error:
            cancelled = error
        except OSError:
            return_code = 127
        finally:
            if process is not None and drain_tasks is not None:
                cleanup = asyncio.create_task(
                    _cleanup_process_and_pipe_drains(process, drain_tasks)
                )
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError as error:
                    if cancelled is None:
                        cancelled = error
                    await asyncio.shield(cleanup)
        if cancelled is not None:
            raise cancelled
        if not _entry_matches(session_descriptor, "commands", commands_binding):
            output_integrity_error = UntrustedEvidenceError("command directory binding changed")

        after = repository_state(repository_root)
        after_category = _failure_category_for_state(after, bound_head)
        if after_category is not None:
            raise fail(after_category, return_code, untrusted=True)
        if process_start_error is not None:
            raise fail("unsafe_output", return_code, untrusted=True)
        if output_integrity_error is not None:
            raise fail("unsafe_output", return_code, untrusted=True)
        if timed_out:
            raise fail("timeout", return_code, status="timed_out")
        if output_overflowed:
            raise fail("unsafe_output", return_code)
        if return_code != 0:
            raise fail("nonzero_exit", return_code)
        try:
            summary = parser(stdout, stderr)
            _validate_summary(name, summary, repository_root)
        except Exception as error:
            raise fail("invalid_summary", return_code) from error
        record = CommandRecord(
            name=name,
            argv=exact_argv,
            started_at_utc=started_at,
            ended_at_utc=_utc_timestamp(),
            exit_code=return_code,
            status="passed",
            summary=summary,
        )
        records.append(record)
        return record
    finally:
        if commands_descriptor is not None:
            os.close(commands_descriptor)
        os.close(session_descriptor)


def _read_unity_xml(path: Path, not_before_ns: int | None) -> bytes:
    try:
        public_before = path.lstat()
    except FileNotFoundError as error:
        raise EvidenceError("Unity XML is missing") from error
    except OSError as error:
        raise EvidenceError("cannot inspect Unity XML") from error
    if stat.S_ISLNK(public_before.st_mode):
        raise EvidenceError("Unity XML must not be a symlink")
    if not stat.S_ISREG(public_before.st_mode):
        raise EvidenceError("Unity XML must be a regular file")
    if not_before_ns is not None and public_before.st_mtime_ns < not_before_ns:
        raise EvidenceError("Unity XML is stale")
    if public_before.st_size <= 0 or public_before.st_size > MAX_UNITY_XML_BYTES:
        raise EvidenceError("Unity XML size is invalid")

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
        try:
            opened_before = os.fstat(descriptor)
            if _file_binding(opened_before) != _file_binding(public_before):
                raise EvidenceError("Unity XML binding changed before parsing")
            chunks: list[bytes] = []
            remaining = MAX_UNITY_XML_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            opened_after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        public_after = path.lstat()
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot read Unity XML safely") from error
    payload = b"".join(chunks)
    if (
        len(payload) > MAX_UNITY_XML_BYTES
        or _file_binding(opened_before) != _file_binding(opened_after)
        or _file_binding(opened_after) != _file_binding(public_after)
    ):
        raise EvidenceError("Unity XML changed while being read")
    return payload


def _read_unity_xml_at(
    directory_descriptor: int,
    name: str,
    not_before_ns: int | None,
) -> _UnityXmlSnapshot:
    try:
        public_before = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
    except FileNotFoundError as error:
        raise EvidenceError("Unity XML is missing") from error
    except OSError as error:
        raise EvidenceError("cannot inspect Unity XML") from error
    if stat.S_ISLNK(public_before.st_mode):
        raise EvidenceError("Unity XML must not be a symlink")
    if not stat.S_ISREG(public_before.st_mode):
        raise EvidenceError("Unity XML must be a regular file")
    if not_before_ns is not None and public_before.st_mtime_ns < not_before_ns:
        raise EvidenceError("Unity XML is stale")
    if public_before.st_size <= 0 or public_before.st_size > MAX_UNITY_XML_BYTES:
        raise EvidenceError("Unity XML size is invalid")

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(name, flags, dir_fd=directory_descriptor)
        try:
            opened_before = os.fstat(descriptor)
            if _file_binding(opened_before) != _file_binding(public_before):
                raise EvidenceError("Unity XML binding changed before parsing")
            chunks: list[bytes] = []
            digest = hashlib.sha256()
            remaining = MAX_UNITY_XML_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
            opened_after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        public_after = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot read Unity XML safely") from error
    payload = b"".join(chunks)
    if (
        len(payload) > MAX_UNITY_XML_BYTES
        or _file_binding(opened_before) != _file_binding(opened_after)
        or _file_binding(opened_after) != _file_binding(public_after)
    ):
        raise EvidenceError("Unity XML changed while being read")
    return _UnityXmlSnapshot(
        payload=payload,
        metadata=opened_after,
        sha256=digest.hexdigest(),
    )


def _unity_snapshot_binding(metadata: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _require_unity_artifact_binding(
    session_dir: Path,
    session_descriptor: int,
    session_metadata: os.stat_result,
    parent_components: tuple[str, ...],
    parent_binding: tuple[int, int],
    artifact_name: str,
    artifact_metadata: os.stat_result,
) -> None:
    if not _session_path_matches_descriptor(session_dir, session_metadata):
        raise UntrustedEvidenceError("Unity artifact session binding changed")
    try:
        parent_descriptor = os.dup(session_descriptor)
    except OSError as error:
        raise UntrustedEvidenceError("cannot revalidate Unity artifact binding") from error
    artifact_descriptor: int | None = None
    try:
        for component in parent_components:
            child_descriptor = os.open(
                component,
                _directory_open_flags(),
                dir_fd=parent_descriptor,
            )
            previous_descriptor = parent_descriptor
            parent_descriptor = child_descriptor
            os.close(previous_descriptor)
        current_parent = os.fstat(parent_descriptor)
        if _inode_binding(current_parent) != parent_binding:
            raise UntrustedEvidenceError("Unity artifact parent binding changed")
        artifact_descriptor = os.open(
            artifact_name,
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent_descriptor,
        )
        current_artifact = os.fstat(artifact_descriptor)
        if not stat.S_ISREG(current_artifact.st_mode) or _unity_snapshot_binding(
            current_artifact
        ) != _unity_snapshot_binding(artifact_metadata):
            raise UntrustedEvidenceError("Unity artifact file binding changed")
    except UntrustedEvidenceError:
        raise
    except OSError as error:
        raise UntrustedEvidenceError("cannot revalidate Unity artifact binding") from error
    finally:
        if artifact_descriptor is not None:
            os.close(artifact_descriptor)
        os.close(parent_descriptor)
    if not _session_path_matches_descriptor(session_dir, session_metadata):
        raise UntrustedEvidenceError("Unity artifact session binding changed")


def _unity_count(root: ET.Element, name: str) -> int:
    raw = root.get(name)
    if raw is None or not raw.isascii() or not raw.isdecimal():
        raise EvidenceError("Unity XML count is malformed")
    return int(raw)


def _validate_nunit_counts(
    container: ET.Element,
    *,
    label: str,
    enforce_cardinality: bool = True,
) -> tuple[UnityXmlCounts, list[ET.Element]]:
    if container.get("result") != "Passed":
        raise EvidenceError(f"Unity XML {label} must report Passed")
    counts = UnityXmlCounts(
        total=_unity_count(container, "total"),
        passed=_unity_count(container, "passed"),
        failed=_unity_count(container, "failed"),
        skipped=_unity_count(container, "skipped"),
        inconclusive=_unity_count(container, "inconclusive"),
    )
    if (
        counts.passed != counts.total
        or counts.failed != 0
        or counts.skipped != 0
        or counts.inconclusive != 0
    ):
        raise EvidenceError(f"Unity XML {label} must report a clean pass")

    cases = list(container.iter("test-case"))
    actual = {"Passed": 0, "Failed": 0, "Skipped": 0, "Inconclusive": 0}
    for case in cases:
        result = case.get("result")
        if result not in actual:
            raise EvidenceError("Unity XML contains an invalid child test result")
        actual[result] += 1
    if any(actual[result] for result in ("Failed", "Skipped", "Inconclusive")):
        raise EvidenceError("Unity XML contains a non-passing child test")
    if enforce_cardinality and (
        counts.total != len(cases)
        or counts.passed != actual["Passed"]
        or counts.failed != actual["Failed"]
        or counts.skipped != actual["Skipped"]
        or counts.inconclusive != actual["Inconclusive"]
    ):
        raise EvidenceError(f"Unity XML {label} count does not match descendant tests")
    return counts, cases


def verify_unity_xml(
    path: Path,
    required_tests: Sequence[str],
    *,
    not_before_ns: int | None = None,
) -> UnityXmlCounts:
    """Validate a fresh NUnit result and exact required final method names."""

    required = tuple(required_tests)
    if not required or len(required) != len(set(required)):
        raise EvidenceError("required Unity sentinels must be nonempty and unique")
    payload = _read_unity_xml(path, not_before_ns)
    return _verify_unity_xml_payload(payload, required)


def _nunit_case_method_identity(case: ET.Element) -> tuple[str, str, bool]:
    fullname = case.get("fullname")
    if not isinstance(fullname, str) or not fullname:
        raise EvidenceError("Unity XML test case fullname is invalid")
    method = case.get("methodname")
    classname = case.get("classname")
    if method is None and classname is None:
        final_component = fullname.rsplit(".", 1)[-1]
        if not final_component or "(" in final_component or ")" in final_component:
            raise EvidenceError("Unity XML legacy test case identity is invalid")
        return final_component, fullname, False
    if (
        not isinstance(method, str)
        or not method
        or any(character in method for character in ".()")
        or not isinstance(classname, str)
        or not classname
    ):
        raise EvidenceError("Unity XML test case method metadata is invalid")
    prefix = f"{classname}.{method}"
    parameterized = fullname.startswith(f"{prefix}(") and fullname.endswith(")")
    if fullname != prefix and not parameterized:
        raise EvidenceError("Unity XML test case method metadata is inconsistent")
    name = case.get("name")
    if name is not None and name != fullname.removeprefix(f"{classname}."):
        raise EvidenceError("Unity XML test case name metadata is inconsistent")
    return method, fullname, parameterized


def _verify_unity_xml_payload(
    payload: bytes,
    required: tuple[str, ...],
) -> UnityXmlCounts:
    if b"<!DOCTYPE" in payload.upper() or b"<!ENTITY" in payload.upper():
        raise EvidenceError("Unity XML declarations are unsafe")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as error:
        raise EvidenceError("Unity XML is malformed") from error
    if root.tag != "test-run" or root.get("result") != "Passed":
        raise EvidenceError("Unity XML root must report Passed")
    counts, cases = _validate_nunit_counts(root, label="root", enforce_cardinality=False)
    if counts.total <= 0:
        raise EvidenceError("Unity XML must contain a nonempty test run")
    for suite in root.iter("test-suite"):
        _validate_nunit_counts(suite, label="child test-suite")
    identities = [_nunit_case_method_identity(case) for case in cases]
    for sentinel in required:
        matches = [identity for identity in identities if identity[0] == sentinel]
        if not matches or len({identity[1] for identity in matches}) != len(matches):
            raise EvidenceError("each required Unity sentinel must have unique passing cases")
        parameterized = {identity[2] for identity in matches}
        if parameterized == {False} and len(matches) != 1:
            raise EvidenceError("each non-parameterized Unity sentinel must appear exactly once")
        if len(parameterized) != 1:
            raise EvidenceError("Unity sentinel cases cannot mix parameterized and bare forms")
    if counts.total != len(cases):
        raise EvidenceError("Unity XML root count does not match descendant tests")
    return counts


def _assert_no_log_files_below(descriptor: int) -> None:
    """Fail closed if an anchored directory tree contains a Unity log file."""

    for name in os.listdir(descriptor):
        try:
            metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        except OSError as error:
            raise UntrustedEvidenceError("cannot inspect session for Unity logs") from error
        if stat.S_ISREG(metadata.st_mode):
            if name.lower().endswith(".log"):
                raise UntrustedEvidenceError("Unity log file appeared in the evidence session")
            continue
        if not stat.S_ISDIR(metadata.st_mode):
            raise UntrustedEvidenceError("unsafe entry appeared while checking Unity logs")
        child: int | None = None
        try:
            child = os.open(name, _directory_open_flags(), dir_fd=descriptor)
            opened = os.fstat(child)
            if _inode_binding(opened) != _inode_binding(metadata):
                raise UntrustedEvidenceError("session directory changed while checking Unity logs")
            _assert_no_log_files_below(child)
            after = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            if _inode_binding(after) != _inode_binding(opened):
                raise UntrustedEvidenceError("session directory changed while checking Unity logs")
        except UntrustedEvidenceError:
            raise
        except OSError as error:
            raise UntrustedEvidenceError("cannot inspect session for Unity logs") from error
        finally:
            if child is not None:
                os.close(child)


async def run_unity_command(
    mode: Literal["editmode", "playmode"],
    argv: Sequence[str],
    *,
    repository_root: Path,
    session_dir: Path,
    result_path: Path,
    records: list[CommandRecord],
    artifacts: list[ArtifactRecord],
    expected_head: str | None = None,
    timeout_seconds: float = 900.0,
    env_overrides: Mapping[str, str] | None = None,
    retain_failure_tail: bool = False,
    process_start_verifier: ProcessStartVerifier | None = None,
) -> CommandRecord:
    """Run one native Unity lane, retaining only verified XML and parsed counts."""

    if mode == "editmode":
        name: CommandName = "unity_editmode"
        required = EDITMODE_SENTINELS
    elif mode == "playmode":
        name = "unity_playmode"
        required = PLAYMODE_SENTINELS
    else:
        raise EvidenceError("Unity mode is invalid")
    result_components = _artifact_relative_components(session_dir, result_path)
    session_descriptor, _, session_metadata = _open_session_directory(session_dir)
    unity_descriptor: int | None = None
    unity_binding: tuple[int, int] | None = None
    verified_snapshot: _UnityXmlSnapshot | None = None
    verified_artifact: ArtifactRecord | None = None
    try:
        unity_descriptor, unity_metadata = _open_or_create_directory_below(
            session_descriptor, result_components[:-1]
        )
        unity_binding = _inode_binding(unity_metadata)
        _assert_no_log_files_below(session_descriptor)
        try:
            os.stat(result_components[-1], dir_fd=unity_descriptor, follow_symlinks=False)
        except FileNotFoundError:
            pass
        except OSError as error:
            raise UntrustedEvidenceError("cannot inspect Unity result path") from error
        else:
            raise UntrustedEvidenceError("Unity XML already exists before launch")
        not_before_ns = time.time_ns()

        def parse(_stdout: bytes, _stderr: bytes) -> UnitySummary:
            nonlocal verified_artifact, verified_snapshot
            assert unity_descriptor is not None and unity_binding is not None
            snapshot = _read_unity_xml_at(
                unity_descriptor,
                result_components[-1],
                not_before_ns,
            )
            counts = _verify_unity_xml_payload(snapshot.payload, required)
            _require_unity_artifact_binding(
                session_dir,
                session_descriptor,
                session_metadata,
                result_components[:-1],
                unity_binding,
                result_components[-1],
                snapshot.metadata,
            )
            verified_snapshot = snapshot
            verified_artifact = ArtifactRecord(
                path="/".join(result_components),
                kind="unity_xml",
                bytes=len(snapshot.payload),
                sha256=snapshot.sha256,
            )
            return UnitySummary(
                kind="unity",
                mode=mode,
                total=counts.total,
                passed=counts.passed,
                failed=counts.failed,
                skipped=counts.skipped,
                inconclusive=counts.inconclusive,
            )

        try:
            record = await run_recorded_command(
                name,
                argv,
                repository_root=repository_root,
                session_dir=session_dir,
                parser=parse,
                records=records,
                artifacts=artifacts,
                expected_head=expected_head,
                timeout_seconds=timeout_seconds,
                env_overrides=env_overrides,
                retain_failure_tail=retain_failure_tail,
                process_start_verifier=process_start_verifier,
            )
        except asyncio.CancelledError as error:
            _assert_no_log_files_below(session_descriptor)
            try:
                os.stat(result_components[-1], dir_fd=unity_descriptor, follow_symlinks=False)
            except FileNotFoundError:
                raise error
            except OSError as inspect_error:
                raise UntrustedEvidenceError(
                    "cannot inspect cancelled Unity XML"
                ) from inspect_error
            raise UntrustedEvidenceError("partial Unity XML remained after cancellation") from error
        except RecordedCommandError as error:
            _assert_no_log_files_below(session_descriptor)
            try:
                os.stat(result_components[-1], dir_fd=unity_descriptor, follow_symlinks=False)
            except FileNotFoundError:
                if error.record.summary.category == "invalid_summary":
                    raise UntrustedEvidenceError("Unity XML is missing or invalid") from error
                raise error
            except OSError as inspect_error:
                raise UntrustedEvidenceError("cannot inspect failed Unity XML") from inspect_error
            raise UntrustedEvidenceError("Unity XML from a failed command is untrusted") from error
        _assert_no_log_files_below(session_descriptor)
        if verified_snapshot is None or verified_artifact is None or unity_binding is None:
            raise UntrustedEvidenceError("Unity artifact snapshot is missing")
        _require_unity_artifact_binding(
            session_dir,
            session_descriptor,
            session_metadata,
            result_components[:-1],
            unity_binding,
            result_components[-1],
            verified_snapshot.metadata,
        )
        artifacts.append(verified_artifact)
        return record
    finally:
        if unity_descriptor is not None:
            os.close(unity_descriptor)
        os.close(session_descriptor)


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


def _open_or_create_absolute_directory(path: Path) -> tuple[int, os.stat_result]:
    absolute = Path(os.path.abspath(path))
    if not absolute.is_absolute():
        raise EvidenceError("anchored directory path must be absolute")
    try:
        descriptor = os.open(os.path.sep, _directory_open_flags())
    except OSError as error:
        raise EvidenceError("cannot anchor absolute directory traversal") from error
    try:
        for component in absolute.parts[1:]:
            if component in {"", ".", ".."}:
                raise EvidenceError("anchored directory path is unsafe")
            try:
                os.mkdir(component, 0o700, dir_fd=descriptor)
            except FileExistsError:
                pass
            except OSError as error:
                raise EvidenceError("cannot create anchored directory") from error
            try:
                child = os.open(component, _directory_open_flags(), dir_fd=descriptor)
            except OSError as error:
                raise EvidenceError("anchored directory component is unsafe") from error
            child_metadata = os.fstat(child)
            if not stat.S_ISDIR(child_metadata.st_mode):
                os.close(child)
                raise EvidenceError("anchored directory component must be a directory")
            os.close(descriptor)
            descriptor = child
        return descriptor, os.fstat(descriptor)
    except BaseException:
        os.close(descriptor)
        raise


def _open_absolute_directory(path: Path) -> tuple[int, os.stat_result]:
    absolute = Path(os.path.abspath(path))
    if not absolute.is_absolute():
        raise EvidenceError("anchored directory path must be absolute")
    try:
        descriptor = os.open(os.path.sep, _directory_open_flags())
    except OSError as error:
        raise EvidenceError("cannot anchor absolute directory traversal") from error
    try:
        for component in absolute.parts[1:]:
            if component in {"", ".", ".."}:
                raise EvidenceError("anchored directory path is unsafe")
            try:
                child = os.open(component, _directory_open_flags(), dir_fd=descriptor)
            except OSError as error:
                raise EvidenceError("anchored directory component is unsafe") from error
            os.close(descriptor)
            descriptor = child
        return descriptor, os.fstat(descriptor)
    except BaseException:
        os.close(descriptor)
        raise


class EvidenceSessionAnchor:
    """One newly created evidence session held open from creation through use."""

    __slots__ = (
        "root_descriptor",
        "root_metadata",
        "root_path",
        "session_descriptor",
        "session_metadata",
        "session_path",
    )

    def __init__(
        self,
        session_path: Path,
        root_descriptor: int,
        root_metadata: os.stat_result,
        session_descriptor: int,
        session_metadata: os.stat_result,
    ) -> None:
        self.session_path = session_path
        self.root_path = session_path.parent
        self.root_descriptor = root_descriptor
        self.root_metadata = root_metadata
        self.session_descriptor = session_descriptor
        self.session_metadata = session_metadata

    def verify(self) -> None:
        if self.root_descriptor < 0 or self.session_descriptor < 0:
            raise EvidenceError("evidence session anchor is closed")
        try:
            root_opened = os.fstat(self.root_descriptor)
            session_opened = os.fstat(self.session_descriptor)
            anchored_session = os.stat(
                self.session_path.name,
                dir_fd=self.root_descriptor,
                follow_symlinks=False,
            )
            public_root_descriptor, public_root = _open_absolute_directory(self.root_path)
            try:
                public_session = os.stat(
                    self.session_path.name,
                    dir_fd=public_root_descriptor,
                    follow_symlinks=False,
                )
            finally:
                os.close(public_root_descriptor)
        except EvidenceError:
            raise
        except OSError as error:
            raise EvidenceError("evidence session anchor binding cannot be verified") from error
        if (
            _inode_binding(root_opened) != _inode_binding(self.root_metadata)
            or _inode_binding(public_root) != _inode_binding(self.root_metadata)
            or _inode_binding(session_opened) != _inode_binding(self.session_metadata)
            or _inode_binding(anchored_session) != _inode_binding(self.session_metadata)
            or _inode_binding(public_session) != _inode_binding(self.session_metadata)
        ):
            raise EvidenceError("evidence root or session binding changed")

    def close(self) -> None:
        session_descriptor = self.session_descriptor
        root_descriptor = self.root_descriptor
        self.session_descriptor = -1
        self.root_descriptor = -1
        try:
            if session_descriptor >= 0:
                os.close(session_descriptor)
        finally:
            if root_descriptor >= 0:
                os.close(root_descriptor)


_SESSION_CREATED_HOOK: Callable[[EvidenceSessionAnchor], None] | None = None


def create_session_anchor(
    evidence_root: Path,
    repository_root: Path,
) -> EvidenceSessionAnchor:
    """Create and return a fresh session without closing its creation descriptors."""

    repository = repository_root.resolve(strict=True)
    worktree = _git_worktree_root(repository)
    root = Path(os.path.abspath(evidence_root.expanduser()))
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

    root_descriptor: int | None = None
    session_descriptor: int | None = None
    anchor: EvidenceSessionAnchor | None = None
    handoff_complete = False
    session_name = _new_session_id()
    if session_name in {"", ".", ".."} or Path(session_name).name != session_name:
        raise EvidenceError("evidence session name is unsafe")
    session = root / session_name
    try:
        _reject_symlink_components(root)
        root_descriptor, root_metadata = _open_or_create_absolute_directory(root)
        public_root = root.lstat()
        if (
            stat.S_ISLNK(public_root.st_mode)
            or not stat.S_ISDIR(public_root.st_mode)
            or _inode_binding(public_root) != _inode_binding(root_metadata)
        ):
            raise EvidenceError("evidence root binding changed")
        os.mkdir(session_name, 0o700, dir_fd=root_descriptor)
        session_descriptor = os.open(
            session_name,
            _directory_open_flags(),
            dir_fd=root_descriptor,
        )
        os.fchmod(session_descriptor, 0o700)
        session_metadata = os.fstat(session_descriptor)
        anchored_entry = os.stat(
            session_name,
            dir_fd=root_descriptor,
            follow_symlinks=False,
        )
        public_session = session.lstat()
        if (
            not stat.S_ISDIR(session_metadata.st_mode)
            or _inode_binding(session_metadata) != _inode_binding(anchored_entry)
            or _inode_binding(session_metadata) != _inode_binding(public_session)
            or _inode_binding(root.lstat()) != _inode_binding(root_metadata)
        ):
            raise EvidenceError("evidence session binding changed during creation")
        anchor = EvidenceSessionAnchor(
            session,
            root_descriptor,
            root_metadata,
            session_descriptor,
            session_metadata,
        )
        root_descriptor = None
        session_descriptor = None
        if _SESSION_CREATED_HOOK is not None:
            _SESSION_CREATED_HOOK(anchor)
        anchor.verify()
        handoff_complete = True
        return anchor
    except FileExistsError as error:
        raise EvidenceError("evidence session already exists") from error
    except OSError as error:
        raise EvidenceError("cannot create evidence session") from error
    finally:
        if anchor is not None and not handoff_complete:
            anchor.close()
        if session_descriptor is not None:
            os.close(session_descriptor)
        if root_descriptor is not None:
            os.close(root_descriptor)


def create_session(evidence_root: Path, repository_root: Path) -> Path:
    """Create a fresh private evidence session outside the selected Git worktree."""

    anchor = create_session_anchor(evidence_root, repository_root)
    try:
        return anchor.session_path
    finally:
        anchor.close()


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


INCOMPLETE_ENGINEERING_PHASES: frozenset[str] = frozenset({"failed"})
_P0_SCHEMA_NAMES = (
    "behavior-intent.schema.json",
    "action-plan.schema.json",
    "p0-evidence.schema.json",
    "gate1-review-evidence.schema.json",
    "product-proof-evidence.schema.json",
)
_COMPATIBILITY_FIELDS = frozenset(
    {
        "cli_version",
        "app_server_version",
        "authenticated",
        "image_generation",
        "imagegen_skill_ready",
        "max_concurrent_turns",
        "concurrency_smoke_passed",
        "security_canary_passed",
        "concurrency_mode",
        "structured_turn_passed",
        "image_turn_passed",
        "different_thread_ids",
        "different_turn_ids",
        "overlap_elapsed_ms",
        "image_bytes",
        "image_sha256",
        "security_canary",
        "failure_categories",
    }
)
_SECURITY_CANARY_FIELDS = frozenset({"completed", "tool_event_seen", "canary_leaked"})
_BEHAVIOR_FIELDS = frozenset({"requested_runs", "completed_runs", "degraded_runs", "results"})
_BEHAVIOR_RUN_FIELDS = frozenset({"degraded", "elapsed_ms", "index", "plan_sha256", "reason"})
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40,64}$")
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
_MAX_SEMANTIC_ARTIFACT_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class CompletedSessionEvidence:
    """Facts independently recovered from one immutable engineering session."""

    behavior_runs: int
    identity_runs: int
    identity_views: int
    editmode_passed: bool
    playmode_passed: bool


@dataclass(frozen=True)
class _InventoryEntry:
    device: int
    inode: int
    mode: int
    size: int
    links: int
    modified_ns: int
    changed_ns: int
    sha256: str | None


@dataclass(frozen=True)
class _InventorySnapshot:
    root: _InventoryEntry
    files: tuple[tuple[str, _InventoryEntry], ...]
    directories: tuple[tuple[str, _InventoryEntry], ...]


_POST_SEMANTIC_VERIFY_HOOK: Callable[[Path], None] | None = None


def _inventory_entry(metadata: os.stat_result, digest: str | None) -> _InventoryEntry:
    return _InventoryEntry(
        device=metadata.st_dev,
        inode=metadata.st_ino,
        mode=stat.S_IMODE(metadata.st_mode),
        size=metadata.st_size,
        links=metadata.st_nlink,
        modified_ns=metadata.st_mtime_ns,
        changed_ns=metadata.st_ctime_ns,
        sha256=digest,
    )


def _strict_evidence_json(payload: bytes, *, description: str) -> object:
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
        return json.loads(
            payload,
            object_pairs_hook=object_hook,
            parse_constant=reject_constant,
        )
    except EvidenceError:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
        raise EvidenceError(f"{description} is malformed") from error


def _read_bound_regular_file(
    session_descriptor: int,
    components: tuple[str, ...],
    *,
    maximum: int,
) -> tuple[bytes, os.stat_result]:
    descriptor: int | None = None
    try:
        descriptor = _open_artifact_below_session(session_descriptor, components)
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > maximum:
            raise EvidenceError("sealed evidence file metadata is invalid")
        chunks: list[bytes] = []
        remaining = maximum + 1
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        after = os.fstat(descriptor)
        payload = b"".join(chunks)
        if (
            len(payload) > maximum
            or len(payload) != before.st_size
            or _file_binding(before) != _file_binding(after)
            or after.st_nlink != 1
        ):
            raise EvidenceError("sealed evidence file changed while being read")
        return payload, after
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot read sealed evidence file") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _expected_artifact_layout(run_ids: Sequence[str]) -> dict[str, str]:
    expected: dict[str, str] = {
        **{f"contracts/{name}": "schema" for name in _P0_SCHEMA_NAMES},
        "python/wheel/summary.json": "wheel_summary",
        "codex/compatibility.json": "compatibility_summary",
        "codex/concurrency-smoke.png": "compatibility_image",
        "behavior/bakeoff.json": "behavior_summary",
        "identity/source.png": "identity_source",
        "identity/precheck.txt": "identity_precheck",
        **{
            f"identity/review-packet/candidate-{label}.png": "review_contact_sheet"
            for label in "ABCDE"
        },
        "identity/review-packet/blind-map.json": "review_map",
        **{
            f"identity/review-packet/reviewer-{number}.csv": "review_template"
            for number in range(1, 4)
        },
        "unity/editmode.xml": "unity_xml",
        "unity/playmode.xml": "unity_xml",
    }
    for run_id in run_ids:
        for view in ("front", "three_quarter", "side"):
            expected[f"identity/runs/{run_id}/{view}.png"] = "identity_view"
        expected[f"identity/runs/{run_id}/manifest.json"] = "identity_manifest"
    return expected


def _expected_directory_layout(paths: Sequence[str]) -> set[str]:
    directories: set[str] = set()
    for relative in paths:
        parent = PurePosixPath(relative).parent
        while parent != PurePosixPath("."):
            directories.add(parent.as_posix())
            parent = parent.parent
    return directories


def _verify_inventory(
    session_descriptor: int,
    manifest_payload: bytes,
    artifacts: Sequence[ArtifactRecord],
    *,
    directory_mode: int,
    file_mode: int,
    required_directories: set[str],
) -> _InventorySnapshot:
    expected = {artifact.path: artifact for artifact in artifacts}
    if len(expected) != len(artifacts):
        raise EvidenceError("artifact inventory contains duplicate paths")
    expected_files = {*expected, "manifest.json"}
    found_files: set[str] = set()
    found_directories: set[str] = set()
    regular_inodes: set[tuple[int, int]] = set()
    file_entries: dict[str, _InventoryEntry] = {}
    directory_entries: dict[str, _InventoryEntry] = {}

    def walk(directory_descriptor: int, prefix: tuple[str, ...]) -> None:
        try:
            names = os.listdir(directory_descriptor)
        except OSError as error:
            raise EvidenceError("cannot enumerate sealed evidence") from error
        for name in names:
            if name in {"", ".", ".."}:
                raise EvidenceError("sealed evidence contains an unsafe entry")
            try:
                metadata = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
            except OSError as error:
                raise EvidenceError("cannot inspect sealed evidence entry") from error
            relative = "/".join((*prefix, name))
            if stat.S_ISDIR(metadata.st_mode):
                if stat.S_IMODE(metadata.st_mode) != directory_mode:
                    raise EvidenceError("evidence directory permissions are invalid")
                child = os.open(name, _directory_open_flags(), dir_fd=directory_descriptor)
                try:
                    opened = os.fstat(child)
                    if _inode_binding(opened) != _inode_binding(metadata):
                        raise EvidenceError("evidence directory binding changed")
                    found_directories.add(relative)
                    directory_entries[relative] = _inventory_entry(opened, None)
                    walk(child, (*prefix, name))
                    after = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
                    if _inode_binding(after) != _inode_binding(opened):
                        raise EvidenceError("evidence directory binding changed")
                finally:
                    os.close(child)
                continue
            if not stat.S_ISREG(metadata.st_mode):
                raise EvidenceError("sealed evidence contains a non-regular entry")
            inode = _inode_binding(metadata)
            if (
                stat.S_IMODE(metadata.st_mode) != file_mode
                or metadata.st_nlink != 1
                or inode in regular_inodes
            ):
                raise EvidenceError("evidence file permissions or links are invalid")
            regular_inodes.add(inode)
            found_files.add(relative)
            if relative == "manifest.json":
                payload, opened = _read_bound_regular_file(
                    directory_descriptor,
                    (name,),
                    maximum=_MAX_MANIFEST_BYTES,
                )
                if _file_binding(opened) != _file_binding(metadata):
                    raise EvidenceError("sealed manifest binding changed")
                if payload != manifest_payload:
                    raise EvidenceError("manifest bytes changed during verification")
                file_entries[relative] = _inventory_entry(
                    opened, hashlib.sha256(payload).hexdigest()
                )
            else:
                record = expected.get(relative)
                descriptor = os.open(
                    name,
                    os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=directory_descriptor,
                )
                try:
                    byte_count, digest, opened = _hash_open_regular_file(descriptor)
                finally:
                    os.close(descriptor)
                after = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
                if (
                    _file_binding(opened) != _file_binding(metadata)
                    or _file_binding(after) != _file_binding(opened)
                    or opened.st_nlink != 1
                    or after.st_nlink != 1
                ):
                    raise EvidenceError("sealed evidence file binding changed")
                if record is None or record.bytes != byte_count or record.sha256 != digest:
                    raise EvidenceError("retained artifact bytes do not match the manifest")
                file_entries[relative] = _inventory_entry(opened, digest)
        if set(os.listdir(directory_descriptor)) != set(names):
            raise EvidenceError("sealed evidence entries changed during verification")

    root_metadata = os.fstat(session_descriptor)
    if stat.S_IMODE(root_metadata.st_mode) != directory_mode:
        raise EvidenceError("evidence session permissions are invalid")
    walk(session_descriptor, ())
    if found_files != expected_files or found_directories != required_directories:
        raise EvidenceError("evidence inventory is not exact")
    return _InventorySnapshot(
        root=_inventory_entry(root_metadata, None),
        files=tuple(sorted(file_entries.items())),
        directories=tuple(sorted(directory_entries.items())),
    )


def _registered_bytes(
    session_descriptor: int,
    artifacts: Mapping[str, ArtifactRecord],
    relative: str,
    *,
    maximum: int = _MAX_SEMANTIC_ARTIFACT_BYTES,
    file_mode: int = 0o400,
) -> bytes:
    snapshot = _SNAPSHOT_BYTES.get()
    if snapshot is not None:
        record = artifacts.get(relative)
        retained = snapshot.get(relative)
        if (
            record is None
            or retained is None
            or len(retained) != 2
            or len(retained[0]) > maximum
            or retained[1] != file_mode
            or len(retained[0]) != record.bytes
            or hashlib.sha256(retained[0]).hexdigest() != record.sha256
        ):
            raise EvidenceError("required retained snapshot artifact changed")
        return retained[0]
    record = artifacts.get(relative)
    if record is None:
        raise EvidenceError("required retained artifact is not registered")
    payload, metadata = _read_bound_regular_file(
        session_descriptor,
        tuple(relative.split("/")),
        maximum=maximum,
    )
    if (
        stat.S_IMODE(metadata.st_mode) != file_mode
        or len(payload) != record.bytes
        or hashlib.sha256(payload).hexdigest() != record.sha256
    ):
        raise EvidenceError("required retained artifact changed")
    return payload


_SNAPSHOT_BYTES: ContextVar[Mapping[str, tuple[bytes, int]] | None] = ContextVar(
    "p0_snapshot_bytes", default=None
)


def _strict_artifact_object(
    session_descriptor: int,
    artifacts: Mapping[str, ArtifactRecord],
    relative: str,
) -> dict[str, object]:
    value = _strict_evidence_json(
        _registered_bytes(session_descriptor, artifacts, relative),
        description=relative,
    )
    if not isinstance(value, dict):
        raise EvidenceError(f"{relative} must contain a JSON object")
    return value


def _verify_exact_command_argv(
    manifest: dict[str, object], session: Path, repository: Path
) -> None:
    commands = manifest["commands"]
    session_text = os.fspath(session)
    repository_argument = os.fspath(repository)
    expected = (
        ("uv", "sync", "--locked"),
        ("uv", "run", "pytest", "-q"),
        ("uv", "run", "ruff", "check", "."),
        ("uv", "run", "ruff", "format", "--check", "."),
        (
            "uv",
            "run",
            "python",
            "scripts/verify_wheel_install.py",
            "--repository",
            repository_argument,
            "--output-dir",
            f"{session_text}/python/wheel",
        ),
        (
            "uv",
            "run",
            "python",
            "scripts/check_codex_compatibility.py",
            "--output",
            f"{session_text}/codex/compatibility.json",
            "--image-output",
            f"{session_text}/codex/concurrency-smoke.png",
        ),
        (
            "uv",
            "run",
            "python",
            "scripts/run_director_bakeoff.py",
            "--output",
            f"{session_text}/behavior/bakeoff.json",
        ),
        (
            "uv",
            "run",
            "python",
            "scripts/generate_identity_fixture.py",
            "--output",
            f"{session_text}/identity/source.png",
        ),
        (
            "uv",
            "run",
            "python",
            "scripts/run_identity_bakeoff.py",
            "--source",
            f"{session_text}/identity/source.png",
            "--artifacts",
            f"{session_text}/identity/runs",
        ),
        (
            "uv",
            "run",
            "python",
            "scripts/precheck_identity_bakeoff.py",
            "--source",
            f"{session_text}/identity/source.png",
            "--artifacts",
            f"{session_text}/identity/runs",
        ),
        ("scripts/unity.sh", "test", "editmode"),
        ("scripts/unity.sh", "test", "playmode"),
        (
            "uv",
            "run",
            "python",
            "scripts/build_identity_review_packet.py",
            "--source",
            f"{session_text}/identity/source.png",
            "--artifacts",
            f"{session_text}/identity/runs",
            "--output",
            f"{session_text}/identity/review-packet",
        ),
    )
    actual = tuple(tuple(command["argv"]) for command in commands)
    if actual != expected[: len(actual)]:
        raise EvidenceError("recorded commands do not use the exact runner argv")
    commit = manifest["repository"]["commit"]
    argv_commits = {
        argument
        for command in commands
        for argument in command["argv"]
        if _COMMIT_PATTERN.fullmatch(argument)
    }
    if argv_commits - {commit}:
        raise EvidenceError("evidence contains multiple commit values")


def _verify_timestamp_order(manifest: dict[str, object]) -> None:
    def parse(value: str) -> datetime:
        if not value.endswith("Z"):
            raise EvidenceError("evidence timestamp must use UTC Z notation")
        try:
            return datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
        except ValueError as error:
            raise EvidenceError("evidence timestamp is malformed") from error

    session_started = parse(manifest["started_at_utc"])
    session_ended = parse(manifest["ended_at_utc"])
    if session_started > session_ended:
        raise EvidenceError("session timestamps are reversed")
    previous = session_started
    for command in manifest["commands"]:
        started = parse(command["started_at_utc"])
        ended = parse(command["ended_at_utc"])
        if previous > started or started > ended or ended > session_ended:
            raise EvidenceError("command timestamp chain is invalid")
        previous = ended


def _git_blob(repository: Path, commit: str, relative: str) -> bytes:
    try:
        return subprocess.run(
            ["git", "-C", os.fspath(repository), "show", f"{commit}:{relative}"],
            check=True,
            capture_output=True,
            timeout=10,
            env=_read_only_git_environment(),
            cwd=repository,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise EvidenceError("cannot read canonical bytes from the recorded commit") from error


def _unity_version_from_commit(repository: Path, commit: str) -> tuple[str, str]:
    payload = _git_blob(
        repository,
        commit,
        "clients/unity/PetCompanion/ProjectSettings/ProjectVersion.txt",
    )
    try:
        lines = payload.decode("utf-8").splitlines()
    except UnicodeError as error:
        raise EvidenceError("recorded Unity project version is not UTF-8") from error
    version_line = next((line for line in lines if line.startswith("m_EditorVersion: ")), "")
    revision_line = next(
        (line for line in lines if line.startswith("m_EditorVersionWithRevision: ")),
        "",
    )
    version = version_line.removeprefix("m_EditorVersion: ")
    match = re.fullmatch(
        r"6000\.3\.20f1 \(([0-9a-f]+)\)",
        revision_line.removeprefix("m_EditorVersionWithRevision: "),
    )
    if version != "6000.3.20f1" or match is None:
        raise EvidenceError("recorded Unity project version is not pinned")
    return version, match.group(1)


def _verify_schema_and_wheel_artifacts(
    repository: Path,
    commit: str,
    session_descriptor: int,
    artifacts: Mapping[str, ArtifactRecord],
) -> None:
    for name in _P0_SCHEMA_NAMES:
        relative = f"contracts/{name}"
        retained = _registered_bytes(session_descriptor, artifacts, relative)
        _strict_evidence_json(retained, description=relative)
        if retained != _git_blob(repository, commit, relative):
            raise EvidenceError("retained schema bytes differ from the recorded commit")
    wheel = _strict_artifact_object(session_descriptor, artifacts, "python/wheel/summary.json")
    if wheel != {"passed": True, "contracts": 5}:
        raise EvidenceError("wheel summary is not an exact five-contract pass")


def _verify_png_bytes(
    payload: bytes,
    *,
    description: str,
    expected_size: tuple[int, int] | None = None,
) -> tuple[int, int]:
    try:
        with Image.open(BytesIO(payload)) as opened:
            detected_format = opened.format
            size = opened.size
            mode = opened.mode
            frames = getattr(opened, "n_frames", 1)
            metadata = dict(opened.info)
            opened.verify()
        with Image.open(BytesIO(payload)) as decoded:
            decoded.load()
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError) as error:
        raise EvidenceError(f"{description} is not a safe readable PNG") from error
    if (
        detected_format != "PNG"
        or mode not in {"RGB", "RGBA"}
        or frames != 1
        or metadata
        or size[0] <= 0
        or size[1] <= 0
        or size[0] * size[1] > 16 * 1024 * 1024
        or (expected_size is not None and size != expected_size)
    ):
        raise EvidenceError(f"{description} PNG properties are invalid")
    return size


def _verify_compatibility_artifacts(
    manifest: dict[str, object],
    session_descriptor: int,
    artifacts: Mapping[str, ArtifactRecord],
) -> None:
    value = _strict_artifact_object(session_descriptor, artifacts, "codex/compatibility.json")
    if set(value) != _COMPATIBILITY_FIELDS:
        raise EvidenceError("Codex compatibility fields are not exact")
    if any(
        value[field] is not True
        for field in (
            "authenticated",
            "image_generation",
            "imagegen_skill_ready",
            "concurrency_smoke_passed",
            "security_canary_passed",
            "structured_turn_passed",
            "image_turn_passed",
            "different_thread_ids",
            "different_turn_ids",
        )
    ):
        raise EvidenceError("Codex compatibility capability did not pass")
    concurrency = value["max_concurrent_turns"]
    if type(concurrency) is not int or concurrency not in {1, 2}:
        raise EvidenceError("Codex compatibility concurrency is invalid")
    if value["concurrency_mode"] != ("overlap" if concurrency == 2 else "serialized_compatibility"):
        raise EvidenceError("Codex compatibility mode is inconsistent")
    overlap = value["overlap_elapsed_ms"]
    if type(overlap) is not int or not 0 <= overlap <= 300_000:
        raise EvidenceError("Codex overlap duration is invalid")
    canary = value["security_canary"]
    if (
        not isinstance(canary, dict)
        or set(canary) != _SECURITY_CANARY_FIELDS
        or canary
        != {
            "completed": True,
            "tool_event_seen": False,
            "canary_leaked": False,
        }
    ):
        raise EvidenceError("Codex security canary is invalid")
    if value["failure_categories"] != []:
        raise EvidenceError("Codex compatibility retained failures")
    image = _registered_bytes(session_descriptor, artifacts, "codex/concurrency-smoke.png")
    if (
        type(value["image_bytes"]) is not int
        or value["image_bytes"] != len(image)
        or value["image_sha256"] != hashlib.sha256(image).hexdigest()
    ):
        raise EvidenceError("Codex image metadata does not match retained bytes")
    _verify_png_bytes(image, description="Codex compatibility image")
    codex = manifest["codex"]
    retained_fields = (
        "cli_version",
        "app_server_version",
        "authenticated",
        "image_generation",
        "imagegen_skill_ready",
        "max_concurrent_turns",
        "concurrency_smoke_passed",
        "security_canary_passed",
    )
    if any(value[field] != codex[field] for field in retained_fields):
        raise EvidenceError("Codex manifest does not match retained compatibility evidence")


def _verify_behavior_artifact(
    manifest: dict[str, object],
    session_descriptor: int,
    artifacts: Mapping[str, ArtifactRecord],
) -> None:
    value = _strict_artifact_object(session_descriptor, artifacts, "behavior/bakeoff.json")
    if set(value) != _BEHAVIOR_FIELDS:
        raise EvidenceError("behavior summary fields are not exact")
    results = value["results"]
    if (
        value["requested_runs"] != 20
        or value["completed_runs"] != 20
        or type(value["degraded_runs"]) is not int
        or not isinstance(results, list)
        or len(results) != 20
    ):
        raise EvidenceError("behavior evidence does not contain exactly 20 results")
    degraded = value["degraded_runs"]
    if not 0 <= degraded <= 2:
        raise EvidenceError("behavior degraded count is invalid")
    latencies: list[int] = []
    for expected_index, row in enumerate(results, start=1):
        if not isinstance(row, dict) or set(row) != _BEHAVIOR_RUN_FIELDS:
            raise EvidenceError("behavior result fields are not exact")
        latency = row["elapsed_ms"]
        if type(row["index"]) is not int or row["index"] != expected_index:
            raise EvidenceError("behavior result indices are not exact")
        if type(latency) is not int or not 0 <= latency <= BEHAVIOR_EVIDENCE_ELAPSED_CEILING_MS:
            raise EvidenceError("behavior result latency is invalid")
        if (
            not isinstance(row["plan_sha256"], str)
            or _SHA256_PATTERN.fullmatch(row["plan_sha256"]) is None
        ):
            raise EvidenceError("behavior plan digest is invalid")
        if type(row["degraded"]) is not bool or row["reason"] != (
            "model_error" if row["degraded"] else "model"
        ):
            raise EvidenceError("behavior degradation fields are inconsistent")
        latencies.append(latency)
    if sum(bool(row["degraded"]) for row in results) != degraded:
        raise EvidenceError("behavior degraded count does not match results")
    behavior = manifest["behavior"]
    if behavior != {
        "requested_runs": 20,
        "completed_runs": 20,
        "degraded_runs": degraded,
        "results_artifact": "behavior/bakeoff.json",
    }:
        raise EvidenceError("behavior manifest does not match retained results")
    summary = manifest["commands"][6]["summary"]
    if summary["max_latency_ms"] != max(latencies):
        raise EvidenceError("behavior command latency summary is not recomputed")


def _verify_review_packet(
    run_ids: tuple[str, ...],
    session_descriptor: int,
    artifacts: Mapping[str, ArtifactRecord],
) -> None:
    from pet_companion.identity.evidence import SCORE_FIELDS
    from pet_companion.identity.review_packet import render_contact_sheet_bytes

    blind_map = _strict_artifact_object(
        session_descriptor,
        artifacts,
        "identity/review-packet/blind-map.json",
    )
    if tuple(blind_map) != tuple("ABCDE") or set(blind_map.values()) != set(run_ids):
        raise EvidenceError("blind review map is not a five-run bijection")
    expected_rows = [
        ["blind_id", *SCORE_FIELDS],
        *[[label, *("" for _ in SCORE_FIELDS)] for label in "ABCDE"],
    ]
    canonical_template = (
        ",".join(("blind_id", *SCORE_FIELDS))
        + "\n"
        + "".join(f"{label}{',' * len(SCORE_FIELDS)}\n" for label in "ABCDE")
    ).encode("utf-8")
    templates: list[bytes] = []
    for number in range(1, 4):
        payload = _registered_bytes(
            session_descriptor,
            artifacts,
            f"identity/review-packet/reviewer-{number}.csv",
        )
        templates.append(payload)
        try:
            text = payload.decode("utf-8")
            rows = list(csv.reader(StringIO(text, newline=""), strict=True))
        except (UnicodeError, csv.Error) as error:
            raise EvidenceError("blind review template is malformed") from error
        if rows != expected_rows or payload != canonical_template:
            raise EvidenceError("blind review template is not exactly blank A-E")
    if len(set(templates)) != 1:
        raise EvidenceError("blind review templates must be identical")
    source = _registered_bytes(session_descriptor, artifacts, "identity/source.png")
    for label in "ABCDE":
        run_id = blind_map[label]
        views = tuple(
            _registered_bytes(
                session_descriptor,
                artifacts,
                f"identity/runs/{run_id}/{view}.png",
            )
            for view in ("front", "three_quarter", "side")
        )
        payload = _registered_bytes(
            session_descriptor,
            artifacts,
            f"identity/review-packet/candidate-{label}.png",
        )
        _verify_png_bytes(
            payload,
            description=f"candidate {label} contact sheet",
            expected_size=(1536, 432),
        )
        if payload != render_contact_sheet_bytes(source, views, label):  # type: ignore[arg-type]
            raise EvidenceError("blind contact sheet does not match its mapped run")


def _verify_identity_byte_snapshot(
    run_ids: tuple[str, ...],
    session_descriptor: int,
    artifacts: Mapping[str, ArtifactRecord],
) -> str:
    manifest_fields = {
        "schema_version",
        "source_sha256",
        "sheet_sha256",
        "mime_type",
        "views",
    }
    view_fields = {"name", "file", "sha256", "width", "height"}
    source = _registered_bytes(session_descriptor, artifacts, "identity/source.png")
    _verify_png_bytes(source, description="identity source")
    source_digest = hashlib.sha256(source).hexdigest()
    for run_id in run_ids:
        manifest = _strict_artifact_object(
            session_descriptor,
            artifacts,
            f"identity/runs/{run_id}/manifest.json",
        )
        if (
            set(manifest) != manifest_fields
            or manifest["schema_version"] != "1.0"
            or manifest["mime_type"] != "image/png"
            or manifest["source_sha256"] != source_digest
            or not isinstance(manifest["sheet_sha256"], str)
            or _SHA256_PATTERN.fullmatch(manifest["sheet_sha256"]) is None
        ):
            raise EvidenceError("identity manifest fields or source binding are invalid")
        views = manifest["views"]
        if not isinstance(views, list) or len(views) != 3:
            raise EvidenceError("identity manifest must contain exactly three views")
        for expected_name, view in zip(("front", "three_quarter", "side"), views, strict=True):
            expected_file = f"{expected_name}.png"
            if (
                not isinstance(view, dict)
                or set(view) != view_fields
                or view["name"] != expected_name
                or view["file"] != expected_file
                or not isinstance(view["sha256"], str)
                or _SHA256_PATTERN.fullmatch(view["sha256"]) is None
                or type(view["width"]) is not int
                or type(view["height"]) is not int
                or view["width"] <= 0
                or view["height"] <= 0
            ):
                raise EvidenceError("identity view manifest fields are invalid")
            payload = _registered_bytes(
                session_descriptor,
                artifacts,
                f"identity/runs/{run_id}/{expected_file}",
            )
            if hashlib.sha256(payload).hexdigest() != view["sha256"]:
                raise EvidenceError("identity view digest does not match retained bytes")
            if _verify_png_bytes(payload, description=f"identity {run_id} {expected_name}") != (
                view["width"],
                view["height"],
            ):
                raise EvidenceError("identity view dimensions do not match retained bytes")
    return source_digest


def _verify_identity_and_unity(
    manifest: dict[str, object],
    session: Path,
    repository: Path,
    commit: str,
    session_descriptor: int,
    artifacts: Mapping[str, ArtifactRecord],
    *,
    path_rechecks: bool = True,
) -> None:
    from pet_companion.identity.artifact_evidence import verify_identity_artifacts

    identity = manifest["identity"]
    run_ids = tuple(identity["run_ids"])
    snapshot_source_digest = _verify_identity_byte_snapshot(run_ids, session_descriptor, artifacts)
    if path_rechecks:
        try:
            evidence = verify_identity_artifacts(
                session / identity["source_artifact"],
                session / identity["runs_root"],
            )
        except (OSError, ValueError) as error:
            raise EvidenceError(
                "retained identity artifacts failed independent verification"
            ) from error
    else:
        from pet_companion.identity.artifact_evidence import ArtifactEvidence

        evidence = ArtifactEvidence(run_ids, snapshot_source_digest, len(run_ids) * 3)
    if (
        evidence.run_ids != run_ids
        or len(evidence.run_ids) != 5
        or evidence.view_count != 15
        or evidence.source_sha256 != snapshot_source_digest
    ):
        raise EvidenceError("identity run and view counts are invalid")
    expected_precheck = (
        "artifact_evidence=passed runs=5 views=15 "
        f"source_sha256={evidence.source_sha256} gate1=not_evaluated\n"
    ).encode("ascii")
    if (
        _registered_bytes(session_descriptor, artifacts, "identity/precheck.txt")
        != expected_precheck
    ):
        raise EvidenceError("identity precheck text is not exact")
    _verify_review_packet(evidence.run_ids, session_descriptor, artifacts)

    unity = manifest["unity"]
    if (unity["version"], unity["revision"]) != _unity_version_from_commit(repository, commit):
        raise EvidenceError("Unity version/revision differs from the recorded commit")
    editmode_payload = _registered_bytes(session_descriptor, artifacts, unity["editmode_artifact"])
    playmode_payload = _registered_bytes(session_descriptor, artifacts, unity["playmode_artifact"])
    editmode = _verify_unity_xml_payload(editmode_payload, EDITMODE_SENTINELS)
    playmode = _verify_unity_xml_payload(playmode_payload, PLAYMODE_SENTINELS)
    if path_rechecks:
        try:
            public_editmode = verify_unity_xml(
                session / unity["editmode_artifact"], EDITMODE_SENTINELS
            )
            public_playmode = verify_unity_xml(
                session / unity["playmode_artifact"], PLAYMODE_SENTINELS
            )
        except (OSError, ValueError) as error:
            raise EvidenceError("retained Unity XML failed independent verification") from error
        if public_editmode != editmode or public_playmode != playmode:
            raise EvidenceError("Unity path verification disagrees with retained byte snapshots")
    for index, counts in ((10, editmode), (11, playmode)):
        summary = manifest["commands"][index]["summary"]
        if tuple(
            summary[field] for field in ("total", "passed", "failed", "skipped", "inconclusive")
        ) != (
            counts.total,
            counts.passed,
            counts.failed,
            counts.skipped,
            counts.inconclusive,
        ):
            raise EvidenceError("Unity command summary does not match retained XML")


def _reject_gate_claim_wording(value: object) -> None:
    strings: list[str] = []

    def collect(item: object) -> None:
        if isinstance(item, str):
            strings.append(item)
        elif isinstance(item, dict):
            for key, child in item.items():
                strings.append(str(key))
                collect(child)
        elif isinstance(item, list):
            for child in item:
                collect(child)

    collect(value)
    affirmative = frozenset({"pass", "passed", "approved", "success", "go", "greenlight", "ready"})
    safe_statements = frozenset(
        {
            ("gate", "1", "waiting", "for", "human"),
            ("gate", "1", "is", "waiting", "for", "human"),
            ("gate", "1", "pending"),
            ("gate", "1", "is", "pending"),
            ("gate", "1", "unverified"),
            ("gate", "1", "is", "unverified"),
            ("gate", "1", "not", "evaluated"),
            ("gate", "1", "is", "not", "evaluated"),
            ("product", "gate", "no", "go"),
            ("product", "gate", "is", "no", "go"),
        }
    )

    def claims(tokens: list[str], prefix: tuple[str, ...]) -> bool:
        if tuple(tokens) in safe_statements:
            return False
        for index in range(len(tokens) - len(prefix) + 1):
            if tuple(tokens[index : index + len(prefix)]) != prefix:
                continue
            if any(token in affirmative for token in tokens):
                return True
        return False

    for string in strings:
        normalized = re.sub(r"[^a-z0-9]+", " ", string.casefold())
        tokens = normalized.replace("gate1", "gate 1").replace("gate one", "gate 1").split()
        if claims(tokens, ("gate", "1")) or claims(tokens, ("product", "gate")):
            raise EvidenceError("engineering evidence must not claim Gate 1 PASS or product GO")


_FAILED_CAVEATS = frozenset(
    {
        "engineering evidence session did not complete",
        "engineering evidence session was cancelled",
        "recorded command failed; later phases were not started",
        "engineering evidence validation failed",
        "unregistered regular file rejected",
    }
)


def _verify_failed_artifacts(
    manifest: dict[str, object],
    repository: Path,
    commit: str,
    session_descriptor: int,
    artifacts: Mapping[str, ArtifactRecord],
) -> None:
    commands = {command["name"]: command for command in manifest["commands"]}
    for relative, artifact in artifacts.items():
        if artifact.kind == "schema":
            if relative not in {f"contracts/{name}" for name in _P0_SCHEMA_NAMES}:
                raise EvidenceError("failed session contains an unknown schema artifact")
            if _registered_bytes(
                session_descriptor, artifacts, relative, file_mode=0o600
            ) != _git_blob(repository, commit, relative):
                raise EvidenceError("failed-session schema differs from the recorded commit")
            continue
        if artifact.kind != "redacted_failure_tail":
            raise EvidenceError("failed session contains a non-diagnostic artifact")
        matches = [name for name in COMMAND_ORDER if relative == f"commands/{name}.failure.txt"]
        if len(matches) != 1 or matches[0] not in commands:
            raise EvidenceError("failed-session tail path is not bound to a command")
        command = commands[matches[0]]
        if command["status"] == "passed" or command["summary"]["kind"] != "failure":
            raise EvidenceError("failed-session tail is not bound to the terminal failure")
        expected = f"failure_category={command['summary']['category']}\n".encode("ascii")
        if _registered_bytes(session_descriptor, artifacts, relative, file_mode=0o600) != expected:
            raise EvidenceError("failed-session redacted tail is not exact")


def verify_completed_session(session_dir: Path, repository_root: Path) -> CompletedSessionEvidence:
    """Independently verify one public sealed schema-v1 engineering session."""

    session_descriptor: int | None = None
    try:
        try:
            repository = repository_root.expanduser().resolve(strict=True)
        except (OSError, RuntimeError, RecursionError) as error:
            raise EvidenceError("repository path is invalid") from error
        before_repository = repository_state(repository)
        if before_repository.dirty:
            raise EvidenceError("repository must be clean during evidence verification")
        session_descriptor, session, session_metadata = _open_session_directory(session_dir)
        manifest_payload, manifest_metadata = _read_bound_regular_file(
            session_descriptor,
            ("manifest.json",),
            maximum=_MAX_MANIFEST_BYTES,
        )
        manifest = _strict_evidence_json(manifest_payload, description="P0 manifest")
        if not isinstance(manifest, dict):
            raise EvidenceError("P0 manifest must contain an object")
        validate_manifest(manifest)
        phase = manifest["phase_status"]
        if phase not in {
            "failed",
            "engineering_complete_waiting_for_human",
        }:
            raise EvidenceError("public engineering evidence is not a completed handoff")
        complete = phase == "engineering_complete_waiting_for_human"
        expected_file_mode = 0o400 if complete else 0o600
        expected_directory_mode = 0o500 if complete else 0o700
        if stat.S_IMODE(manifest_metadata.st_mode) != expected_file_mode:
            raise EvidenceError("evidence manifest permissions are invalid")
        if manifest["session_id"] != session.name:
            raise EvidenceError("manifest session ID does not match the public directory")
        commit = manifest["repository"]["commit"]
        if before_repository.commit != commit:
            raise EvidenceError("repository HEAD differs from the evidence commit")
        if complete and manifest["caveats"] != []:
            raise EvidenceError("complete engineering evidence must not contain caveats")
        if not complete and (
            len(manifest["caveats"]) != 1 or manifest["caveats"][0] not in _FAILED_CAVEATS
        ):
            raise EvidenceError("failed engineering evidence caveat is not controlled")
        _reject_gate_claim_wording(manifest)
        _verify_exact_command_argv(manifest, session, repository)
        _verify_timestamp_order(manifest)
        artifacts = tuple(
            ArtifactRecord(
                path=item["path"],
                kind=item["kind"],
                bytes=item["bytes"],
                sha256=item["sha256"],
            )
            for item in manifest["artifacts"]
        )
        artifact_map = {artifact.path: artifact for artifact in artifacts}
        if complete:
            expected_layout = _expected_artifact_layout(manifest["identity"]["run_ids"])
            if {path: artifact.kind for path, artifact in artifact_map.items()} != expected_layout:
                raise EvidenceError("artifact paths, kinds, or cardinalities are not exact")
            required_directories = _expected_directory_layout(tuple(expected_layout)) | {"commands"}
        else:
            if any(
                artifact.kind not in {"schema", "redacted_failure_tail"} for artifact in artifacts
            ):
                raise EvidenceError("failed evidence retained a non-diagnostic artifact")
            required_directories = _expected_directory_layout(tuple(artifact_map))
        initial_inventory = _verify_inventory(
            session_descriptor,
            manifest_payload,
            artifacts,
            directory_mode=expected_directory_mode,
            file_mode=expected_file_mode,
            required_directories=required_directories,
        )
        if complete:
            _verify_schema_and_wheel_artifacts(repository, commit, session_descriptor, artifact_map)
            _verify_compatibility_artifacts(manifest, session_descriptor, artifact_map)
            _verify_behavior_artifact(manifest, session_descriptor, artifact_map)
            _verify_identity_and_unity(
                manifest,
                session,
                repository,
                commit,
                session_descriptor,
                artifact_map,
            )
        else:
            _verify_failed_artifacts(manifest, repository, commit, session_descriptor, artifact_map)
        if _POST_SEMANTIC_VERIFY_HOOK is not None:
            _POST_SEMANTIC_VERIFY_HOOK(session)
        final_inventory = _verify_inventory(
            session_descriptor,
            manifest_payload,
            artifacts,
            directory_mode=expected_directory_mode,
            file_mode=expected_file_mode,
            required_directories=required_directories,
        )
        if final_inventory != initial_inventory:
            raise EvidenceError("evidence inventory bindings changed during verification")
        if not _session_path_matches_descriptor(session, session_metadata):
            raise EvidenceError("public engineering session binding changed")
        after_repository = repository_state(repository)
        if after_repository != before_repository or after_repository.dirty:
            raise EvidenceError("repository state changed during evidence verification")
        if not complete:
            raise IncompleteEvidenceError("engineering evidence is a trusted failed outcome")
        return CompletedSessionEvidence(
            behavior_runs=20,
            identity_runs=5,
            identity_views=15,
            editmode_passed=True,
            playmode_passed=True,
        )
    except IncompleteEvidenceError:
        raise
    except EvidenceError:
        raise
    except (OSError, TypeError, ValueError, KeyError, IndexError) as error:
        raise EvidenceError("P0 engineering evidence is malformed or untrusted") from error
    finally:
        if session_descriptor is not None:
            os.close(session_descriptor)


def verify_completed_session_snapshot(
    session_path: Path,
    repository_root: Path,
    files: Mapping[str, tuple[bytes, int]],
    directories: Mapping[str, int],
) -> CompletedSessionEvidence:
    """Verify a complete engineering handoff solely from one fd-captured byte snapshot."""

    repository = repository_root.expanduser().resolve(strict=True)
    state = repository_state(repository)
    if state.dirty:
        raise EvidenceError("repository must be clean during evidence verification")
    try:
        manifest_payload, manifest_mode = files["manifest.json"]
    except KeyError as error:
        raise EvidenceError("snapshot manifest is missing") from error
    if len(manifest_payload) > _MAX_MANIFEST_BYTES:
        raise EvidenceError("snapshot manifest is too large")
    manifest = _strict_evidence_json(manifest_payload, description="P0 manifest")
    if not isinstance(manifest, dict):
        raise EvidenceError("P0 manifest must contain an object")
    validate_manifest(manifest)
    if manifest["phase_status"] != "engineering_complete_waiting_for_human":
        raise EvidenceError("snapshot is not a completed engineering handoff")
    if manifest_mode != 0o400 or any(mode != 0o400 for _payload, mode in files.values()):
        raise EvidenceError("snapshot file permissions are invalid")
    if directories.get("") != 0o500 or any(mode != 0o500 for mode in directories.values()):
        raise EvidenceError("snapshot directory permissions are invalid")
    if (
        manifest["session_id"] != session_path.name
        or manifest["repository"]["commit"] != state.commit
    ):
        raise EvidenceError("snapshot session or repository binding is invalid")
    if manifest["caveats"] != []:
        raise EvidenceError("complete engineering snapshot must not contain caveats")
    _reject_gate_claim_wording(manifest)
    _verify_exact_command_argv(manifest, session_path, repository)
    _verify_timestamp_order(manifest)
    artifacts = tuple(
        ArtifactRecord(item["path"], item["kind"], item["bytes"], item["sha256"])
        for item in manifest["artifacts"]
    )
    artifact_map = {artifact.path: artifact for artifact in artifacts}
    expected_layout = _expected_artifact_layout(manifest["identity"]["run_ids"])
    if {path: artifact.kind for path, artifact in artifact_map.items()} != expected_layout:
        raise EvidenceError("snapshot artifact inventory is not exact")
    if set(files) != {*expected_layout, "manifest.json"}:
        raise EvidenceError("snapshot file inventory is not exact")
    required_directories = _expected_directory_layout(tuple(expected_layout)) | {"commands"}
    if set(directories) != {"", *required_directories}:
        raise EvidenceError("snapshot directory inventory is not exact")
    for artifact in artifacts:
        payload, _mode = files[artifact.path]
        if len(payload) != artifact.bytes or hashlib.sha256(payload).hexdigest() != artifact.sha256:
            raise EvidenceError("snapshot artifact bytes do not match manifest")
    token = _SNAPSHOT_BYTES.set(dict(files))
    try:
        commit = manifest["repository"]["commit"]
        snapshot_descriptor = -1
        _verify_schema_and_wheel_artifacts(repository, commit, snapshot_descriptor, artifact_map)
        _verify_compatibility_artifacts(manifest, snapshot_descriptor, artifact_map)
        _verify_behavior_artifact(manifest, snapshot_descriptor, artifact_map)
        _verify_identity_and_unity(
            manifest,
            session_path,
            repository,
            commit,
            snapshot_descriptor,
            artifact_map,
            path_rechecks=False,
        )
    finally:
        _SNAPSHOT_BYTES.reset(token)
    if repository_state(repository) != state:
        raise EvidenceError("repository changed during snapshot verification")
    return CompletedSessionEvidence(20, 5, 15, True, True)
