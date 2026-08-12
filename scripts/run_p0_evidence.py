#!/usr/bin/env python3
"""Run one private, all-or-nothing P0 engineering evidence session."""

from __future__ import annotations

import argparse
import asyncio
import csv
import ctypes
import errno
import hashlib
import inspect
import json
import os
import plistlib
import re
import stat
import subprocess
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any, Literal, NamedTuple
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from pet_companion.codex.image_generator import MAX_IMAGE_BYTES
from pet_companion.identity.artifact_evidence import verify_identity_artifacts
from pet_companion.identity.evidence import SCORE_FIELDS
from pet_companion.validation import p0_evidence
from pet_companion.validation.p0_evidence import (
    BEHAVIOR_EVIDENCE_ELAPSED_CEILING_MS,
    EDITMODE_SENTINELS,
    PLAYMODE_SENTINELS,
    ArtifactKind,
    ArtifactRecord,
    BehaviorBakeoffSummary,
    CodexCompatibilitySummary,
    CommandName,
    CommandOutputParser,
    CommandRecord,
    DependencySyncSummary,
    EvidenceError,
    EvidenceSessionAnchor,
    IdentityBakeoffSummary,
    IdentityFixtureSummary,
    IdentityPrecheckSummary,
    PytestSummary,
    RecordedCommandError,
    RepositoryState,
    ReviewPacketSummary,
    RuffSummary,
    UnitySummary,
    UntrustedEvidenceError,
    WheelSummary,
    create_session_anchor,
    record_artifact,
    repository_state,
    run_recorded_command,
    run_unity_command,
    validate_manifest,
    verify_unity_xml,
)

SCHEMA_NAMES = (
    "action-plan.schema.json",
    "behavior-intent.schema.json",
    "p0-evidence.schema.json",
    "gate1-review-evidence.schema.json",
    "product-proof-evidence.schema.json",
)
MAX_JSON_ARTIFACT_BYTES = 8 * 1024 * 1024
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PRECHECK_RE = re.compile(
    rb"artifact_evidence=passed runs=5 views=15 "
    rb"source_sha256=([0-9a-f]{64}) gate1=not_evaluated\n?"
)
REVIEW_PACKET_OUTPUT = (
    b"review_packet=created candidates=5 templates=3 human_review_provenance=not_collected\n"
)
COMMAND_TIMEOUT_SECONDS: dict[CommandName, float] = {
    "sync": 300.0,
    "pytest": 300.0,
    "ruff_check": 300.0,
    "ruff_format": 300.0,
    "wheel": 300.0,
    "codex_compatibility": 300.0,
    "behavior_bakeoff": 300.0,
    "identity_fixture": 300.0,
    "identity_bakeoff": 1_800.0,
    "identity_precheck": 300.0,
    "unity_editmode": 900.0,
    "unity_playmode": 900.0,
    "review_packet": 300.0,
}
COMPATIBILITY_FIELDS = frozenset(
    {
        "app_server_version",
        "authenticated",
        "cli_version",
        "concurrency_mode",
        "concurrency_smoke_passed",
        "different_thread_ids",
        "different_turn_ids",
        "failure_categories",
        "image_bytes",
        "image_generation",
        "image_sha256",
        "image_turn_passed",
        "imagegen_skill_ready",
        "max_concurrent_turns",
        "overlap_elapsed_ms",
        "security_canary",
        "security_canary_passed",
        "structured_turn_passed",
    }
)
SECURITY_CANARY_FIELDS = frozenset({"canary_leaked", "completed", "tool_event_seen"})
BEHAVIOR_FIELDS = frozenset({"completed_runs", "degraded_runs", "requested_runs", "results"})
BEHAVIOR_RUN_FIELDS = frozenset({"degraded", "elapsed_ms", "index", "plan_sha256", "reason"})
_POST_MANIFEST_WRITE_HOOK: Callable[[Path], None] | None = None
_PRE_SEAL_COMMIT_HOOK: Callable[[Path], None] | None = None
_SEAL_FILE_WINDOW_HOOK: Callable[[str, int, str], None] | None = None
_SANITIZE_FILE_WINDOW_HOOK: Callable[[int, str], None] | None = None
_PUBLISH_SOURCE_DIRECTORY_OPENED_HOOK: Callable[[int, str, int], None] | None = None
_PUBLISH_TARGET_DIRECTORY_CREATED_HOOK: Callable[[int, str, int], None] | None = None
_PUBLISH_TARGET_FILE_CREATED_HOOK: Callable[[int, str, int], None] | None = None
_POST_PUBLISH_SWAP_HOOK: Callable[[int, str, int], None] | None = None

# Neutral staging entries intentionally remain on disk: publication never mutates or recursively
# deletes them after creation or exchange. Their name makes no trust claim; operators must inspect
# and archive/remove `.staging-*` entries under an explicit retention policy.
STAGING_RETENTION_NOTICE = "staging entries accumulate until an operator removes them"

type SourceFileBinding = tuple[int, int, int, int, int, int, int]


class UntrustedSessionError(UntrustedEvidenceError):
    """Raised when no trusted terminal manifest may be claimed."""


class TrustedValidationError(EvidenceError):
    """An explicitly classified validation failure safe for privacy closure."""


ORDINARY_COMMAND_FAILURES = frozenset(
    {"nonzero_exit", "timeout", "unsafe_output", "invalid_summary"}
)


class CommandInvocation:
    """One exact command plus its strict output parser."""

    __slots__ = ("argv", "env_overrides", "name", "parser", "timeout_seconds")

    def __init__(
        self,
        name: CommandName,
        argv: Sequence[str],
        parser: CommandOutputParser,
        *,
        env_overrides: Mapping[str, str] | None = None,
        timeout_seconds: float = 300.0,
    ) -> None:
        self.name = name
        self.argv = tuple(argv)
        self.parser = parser
        self.env_overrides = dict(env_overrides or {})
        self.timeout_seconds = timeout_seconds


class ExecutionContext:
    """Immutable command-runner inputs exposed to injected test runners."""

    __slots__ = (
        "expected_head",
        "project_unity_version",
        "repository_root",
        "session_dir",
        "unity_editor",
    )

    def __init__(
        self,
        repository_root: Path,
        session_dir: Path,
        expected_head: str,
        unity_editor: Path,
        project_unity_version: tuple[str, str],
    ) -> None:
        self.repository_root = repository_root
        self.session_dir = session_dir
        self.expected_head = expected_head
        self.unity_editor = unity_editor
        self.project_unity_version = project_unity_version


class ExecutionResult:
    """Sanitized command evidence returned by a command runner."""

    __slots__ = ("artifacts", "record", "unity_editor_version")

    def __init__(
        self,
        record: CommandRecord,
        artifacts: Sequence[ArtifactRecord] = (),
        *,
        unity_editor_version: UnityEditorEvidence | None = None,
    ) -> None:
        self.record = record
        self.artifacts = tuple(artifacts)
        self.unity_editor_version = unity_editor_version


class UnityEditorEvidence(NamedTuple):
    version: str
    revision: str
    executable_sha256: str
    plist_sha256: str
    executable_binding: tuple[int, int, int, int]
    plist_binding: tuple[int, int, int, int]


class ProcessTextEvidence(NamedTuple):
    pid: int
    path: Path
    binding: tuple[int, int]


type ProcessTextInspector = Callable[[int, Path, tuple[int, int]], ProcessTextEvidence | None]
type ProcessRequirementVerifier = Callable[[int], None]
type LocalCommandRunner = Callable[..., subprocess.CompletedProcess[str]]

PINNED_UNITY_REQUIREMENT = (
    'anchor apple generic and identifier "com.unity3d.UnityEditor5.x" '
    "and certificate 1[field.1.2.840.113635.100.6.2.6] exists "
    "and certificate leaf[field.1.2.840.113635.100.6.1.13] exists "
    'and certificate leaf[subject.OU] = "9QW8UQUTAA"'
)


def _inspect_process_text_vnode(
    pid: int,
    expected_path: Path,
    expected_binding: tuple[int, int],
    *,
    runner: LocalCommandRunner = subprocess.run,
) -> ProcessTextEvidence | None:
    try:
        result = runner(
            ["/usr/sbin/lsof", "-a", "-p", str(pid), "-d", "txt", "-F", "pfDin"],
            check=False,
            capture_output=True,
            text=True,
            timeout=1,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or result.stderr:
        return None
    lines = result.stdout.splitlines()
    if not lines or lines[0] != f"p{pid}" or any(line.startswith("p") for line in lines[1:]):
        return None
    records: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    try:
        for line in lines[1:]:
            if line.startswith("f"):
                if current is not None:
                    records.append(current)
                if line != "ftxt":
                    return None
                current = {}
                continue
            if current is None or not line or line[0] not in {"D", "i", "n"}:
                return None
            field = line[0]
            if field in current or not line[1:]:
                return None
            current[field] = line[1:]
        if current is not None:
            records.append(current)
        if not records or any(set(record) != {"D", "i", "n"} for record in records):
            return None
        evidence: list[ProcessTextEvidence] = []
        for record in records:
            raw_device = record["D"]
            device = int(raw_device, 16 if raw_device.lower().startswith("0x") else 10)
            inode = int(record["i"], 10)
            path = Path(record["n"])
            if (
                device < 0
                or inode < 0
                or not path.is_absolute()
                or Path(os.path.normpath(path)) != path
            ):
                return None
            evidence.append(ProcessTextEvidence(pid, path, (device, inode)))
    except ValueError:
        return None
    expected = ProcessTextEvidence(pid, expected_path, expected_binding)
    matches = [record for record in evidence if record == expected]
    if len(matches) != 1:
        return None
    return matches[0]


def _verify_unity_pid_requirement(
    pid: int,
    *,
    runner: LocalCommandRunner = subprocess.run,
) -> None:
    if pid <= 0:
        raise EvidenceError("actual Unity process identifier is invalid")
    try:
        result = runner(
            [
                "/usr/bin/codesign",
                "-v",
                "--strict",
                f"-R={PINNED_UNITY_REQUIREMENT}",
                f"+{pid}",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise EvidenceError("cannot verify the actual Unity process signature") from error
    if result.returncode != 0:
        raise EvidenceError("actual Unity process does not satisfy the pinned requirement")


async def _verify_unity_process_start(
    pid: int,
    expected_path: Path,
    expected_binding: tuple[int, int],
    *,
    inspector: ProcessTextInspector = _inspect_process_text_vnode,
    pid_signature_verifier: ProcessRequirementVerifier = _verify_unity_pid_requirement,
    attempts: int = 50,
    interval_seconds: float = 0.02,
) -> None:
    if pid <= 0 or attempts <= 0 or interval_seconds < 0:
        raise EvidenceError("Unity process verifier configuration is invalid")
    for attempt in range(attempts):
        try:
            observed = inspector(pid, expected_path, expected_binding)
        except Exception as error:
            raise EvidenceError("cannot inspect launched Unity executable") from error
        if observed == ProcessTextEvidence(pid, expected_path, expected_binding):
            pid_signature_verifier(pid)
            return
        if attempt + 1 < attempts:
            await asyncio.sleep(interval_seconds)
    raise EvidenceError("launched executable does not match the verified Unity editor")


type CommandRunner = Callable[
    [CommandInvocation, ExecutionContext], ExecutionResult | Awaitable[ExecutionResult]
]


def _utc_timestamp() -> str:
    return p0_evidence._utc_timestamp()


def _write_all(descriptor: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("write made no progress")
        remaining = remaining[written:]


def _write_session_file_exclusive(session: Path, relative: str, payload: bytes) -> Path:
    components = tuple(Path(relative).parts)
    if not components or any(component in {"", ".", ".."} for component in components):
        raise EvidenceError("session output path is unsafe")
    session_descriptor: int | None = None
    parent_descriptor: int | None = None
    file_descriptor: int | None = None
    written_metadata: os.stat_result | None = None
    try:
        session_descriptor, canonical, session_metadata = p0_evidence._open_session_directory(
            session
        )
        parent_descriptor, _ = p0_evidence._open_or_create_directory_below(
            session_descriptor, components[:-1]
        )
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        file_descriptor = os.open(components[-1], flags, 0o600, dir_fd=parent_descriptor)
        os.fchmod(file_descriptor, 0o600)
        _write_all(file_descriptor, payload)
        os.fsync(file_descriptor)
        written_metadata = os.fstat(file_descriptor)
        if not stat.S_ISREG(written_metadata.st_mode) or written_metadata.st_size != len(payload):
            raise EvidenceError("session output changed while being written")
        public_metadata = os.stat(components[-1], dir_fd=parent_descriptor, follow_symlinks=False)
        if p0_evidence._file_binding(public_metadata) != p0_evidence._file_binding(
            written_metadata
        ):
            raise EvidenceError("session output binding changed")
        os.fsync(parent_descriptor)
        if not p0_evidence._session_path_matches_descriptor(session, session_metadata):
            raise EvidenceError("session directory binding changed")
        return canonical.joinpath(*components)
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot write private session output") from error
    finally:
        if file_descriptor is not None:
            os.close(file_descriptor)
        if parent_descriptor is not None:
            os.close(parent_descriptor)
        if session_descriptor is not None:
            os.close(session_descriptor)


def _read_session_bytes(session: Path, path: Path, *, maximum: int) -> bytes:
    components = p0_evidence._artifact_relative_components(session, path)
    session_descriptor: int | None = None
    descriptor: int | None = None
    try:
        session_descriptor, _, session_metadata = p0_evidence._open_session_directory(session)
        descriptor = p0_evidence._open_artifact_below_session(session_descriptor, components)
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
            raise EvidenceError("session output size is invalid")
        chunks: list[bytes] = []
        remaining = maximum + 1
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        after = os.fstat(descriptor)
        if p0_evidence._file_binding(before) != p0_evidence._file_binding(after):
            raise EvidenceError("session output changed while being read")
        if not p0_evidence._session_path_matches_descriptor(session, session_metadata):
            raise EvidenceError("session directory binding changed")
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot read session output safely") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if session_descriptor is not None:
            os.close(session_descriptor)
    payload = b"".join(chunks)
    if len(payload) > maximum or len(payload) != after.st_size:
        raise EvidenceError("session output size is invalid")
    return payload


def _validate_png_output(
    session: Path,
    path: Path,
    description: str,
    *,
    expected_size: tuple[int, int] | None = None,
) -> None:
    payload = _read_session_bytes(session, path, maximum=MAX_IMAGE_BYTES)
    try:
        with Image.open(BytesIO(payload)) as opened:
            detected_format = opened.format
            size = opened.size
            mode = opened.mode
            frame_count = getattr(opened, "n_frames", 1)
            metadata = dict(opened.info)
            if size[0] <= 0 or size[1] <= 0 or size[0] * size[1] > 16 * 1024 * 1024:
                raise EvidenceError(f"{description} dimensions are invalid")
            opened.verify()
        with Image.open(BytesIO(payload)) as decoded:
            decoded.load()
    except EvidenceError:
        raise
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError) as error:
        raise EvidenceError(f"{description} is not a readable PNG") from error
    if detected_format != "PNG" or mode not in {"RGB", "RGBA"} or frame_count != 1:
        raise EvidenceError(f"{description} PNG encoding is invalid")
    if metadata:
        raise EvidenceError(f"{description} must not retain PNG metadata")
    if expected_size is not None and size != expected_size:
        raise EvidenceError(f"{description} dimensions are invalid")


def _strict_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise EvidenceError("JSON object contains a duplicate field")
        value[key] = item
    return value


def _reject_json_constant(_value: str) -> object:
    raise EvidenceError("JSON contains a non-finite number")


def _strict_json_loads(payload: str | bytes, *, description: str) -> object:
    try:
        return json.loads(
            payload,
            object_pairs_hook=_strict_json_object,
            parse_constant=_reject_json_constant,
        )
    except EvidenceError:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
        raise EvidenceError(f"{description} is malformed") from error


def _read_json_object(session: Path, path: Path) -> dict[str, object]:
    payload = _read_session_bytes(session, path, maximum=MAX_JSON_ARTIFACT_BYTES)
    value = _strict_json_loads(payload, description="session JSON output")
    if not isinstance(value, dict):
        raise EvidenceError("session JSON output must be an object")
    return value


def _parse_compatibility_output(
    session: Path,
    stdout: bytes,
) -> CodexCompatibilitySummary:
    report_path = session / "codex/compatibility.json"
    image_path = session / "codex/concurrency-smoke.png"
    try:
        stdout_value = _strict_json_loads(stdout, description="Codex compatibility stdout")
        if stdout_value != {"status": "passed"}:
            raise EvidenceError("Codex compatibility stdout is invalid")
        _require_exact_success_line(stdout, b'{"status":"passed"}\n')
        value = _read_json_object(session, report_path)
        if set(value) != COMPATIBILITY_FIELDS:
            raise EvidenceError("Codex compatibility fields are not exact")
        string_fields = ("cli_version", "app_server_version")
        boolean_fields = (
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
        if any(not isinstance(value[field], str) or not value[field] for field in string_fields):
            raise EvidenceError("Codex compatibility summary is malformed")
        if any(value[field] is not True for field in boolean_fields):
            raise EvidenceError("Codex compatibility summary is incomplete")
        concurrency = value["max_concurrent_turns"]
        if type(concurrency) is not int or concurrency not in {1, 2}:
            raise EvidenceError("Codex concurrency is invalid")
        expected_mode = "overlap" if concurrency == 2 else "serialized_compatibility"
        if value["concurrency_mode"] != expected_mode:
            raise EvidenceError("Codex concurrency mode is invalid")
        overlap = value["overlap_elapsed_ms"]
        image_bytes = value["image_bytes"]
        image_sha256 = value["image_sha256"]
        if type(overlap) is not int or not 0 <= overlap <= 300_000:
            raise EvidenceError("Codex overlap duration is invalid")
        if type(image_bytes) is not int or not 0 < image_bytes <= MAX_IMAGE_BYTES:
            raise EvidenceError("Codex image byte count is invalid")
        if not isinstance(image_sha256, str) or SHA256_RE.fullmatch(image_sha256) is None:
            raise EvidenceError("Codex image digest is invalid")
        canary = value["security_canary"]
        if not isinstance(canary, dict) or set(canary) != SECURITY_CANARY_FIELDS:
            raise EvidenceError("Codex security canary fields are not exact")
        if canary != {
            "completed": True,
            "tool_event_seen": False,
            "canary_leaked": False,
        }:
            raise EvidenceError("Codex security canary result is invalid")
        if value["failure_categories"] != []:
            raise EvidenceError("Codex compatibility reported a failure category")
        image = record_artifact(session, image_path, "compatibility_image")
        if image.bytes != image_bytes or image.sha256 != image_sha256:
            raise EvidenceError("Codex image metadata does not match retained bytes")
        _validate_png_output(session, image_path, "Codex compatibility image")
    except EvidenceError as error:
        raise EvidenceError("Codex compatibility output is invalid") from error
    return CodexCompatibilitySummary(
        kind="codex_compatibility",
        passed=True,
        cli_version=str(value["cli_version"]),
        app_server_version=str(value["app_server_version"]),
        max_concurrent_turns=concurrency,
        authenticated=True,
        image_generation=True,
        imagegen_skill_ready=True,
        concurrency_smoke_passed=True,
        security_canary_passed=True,
    )


def _parse_behavior_output(session: Path, stdout: bytes) -> BehaviorBakeoffSummary:
    output_path = session / "behavior/bakeoff.json"
    try:
        expected_stdout = {
            "completed_runs": 20,
            "degraded_runs": 0,
            "requested_runs": 20,
            "status": "passed",
        }
        stdout_value = _strict_json_loads(stdout, description="behavior stdout")
        value = _read_json_object(session, output_path)
        if set(value) != BEHAVIOR_FIELDS:
            raise EvidenceError("behavior summary fields are not exact")
        results = value["results"]
        if (
            value["requested_runs"] != 20
            or value["completed_runs"] != 20
            or type(value["degraded_runs"]) is not int
            or not isinstance(results, list)
            or len(results) != 20
        ):
            raise EvidenceError("behavior summary is incomplete")
        degraded = value["degraded_runs"]
        if not 0 <= degraded <= 2:
            raise EvidenceError("behavior degraded count is invalid")
        expected_stdout["degraded_runs"] = degraded
        if stdout_value != expected_stdout:
            raise EvidenceError("behavior stdout does not match retained output")
        latencies: list[int] = []
        for index, row in enumerate(results, start=1):
            if not isinstance(row, dict) or set(row) != BEHAVIOR_RUN_FIELDS:
                raise EvidenceError("behavior run fields are not exact")
            if type(row["index"]) is not int or row["index"] != index:
                raise EvidenceError("behavior run indices are invalid")
            latency = row["elapsed_ms"]
            digest = row["plan_sha256"]
            degraded_run = row["degraded"]
            reason = row["reason"]
            if (
                type(latency) is not int
                or latency < 0
                or latency > BEHAVIOR_EVIDENCE_ELAPSED_CEILING_MS
            ):
                raise EvidenceError("behavior latency is invalid")
            if not isinstance(digest, str) or SHA256_RE.fullmatch(digest) is None:
                raise EvidenceError("behavior plan digest is invalid")
            if type(degraded_run) is not bool:
                raise EvidenceError("behavior degraded flag is invalid")
            expected_reason = "model_error" if degraded_run else "model"
            if reason != expected_reason:
                raise EvidenceError("behavior reason is invalid")
            latencies.append(latency)
        if sum(bool(row["degraded"]) for row in results) != degraded:
            raise EvidenceError("behavior degraded count does not match runs")
    except EvidenceError as error:
        raise EvidenceError("behavior output is invalid") from error
    return BehaviorBakeoffSummary(
        kind="behavior_bakeoff",
        requested_runs=20,
        completed_runs=20,
        degraded_runs=degraded,
        max_latency_ms=max(latencies),
    )


def _require_exact_success_line(stdout: bytes, expected: bytes) -> None:
    if stdout != expected:
        raise EvidenceError("command success output is malformed")


def _command_argv(repository: Path, session: Path) -> list[list[str]]:
    return [
        ["uv", "sync", "--locked"],
        ["uv", "run", "pytest", "-q"],
        ["uv", "run", "ruff", "check", "."],
        ["uv", "run", "ruff", "format", "--check", "."],
        [
            "uv",
            "run",
            "python",
            "scripts/verify_wheel_install.py",
            "--repository",
            str(repository),
            "--output-dir",
            str(session / "python/wheel"),
        ],
        [
            "uv",
            "run",
            "python",
            "scripts/check_codex_compatibility.py",
            "--output",
            str(session / "codex/compatibility.json"),
            "--image-output",
            str(session / "codex/concurrency-smoke.png"),
        ],
        [
            "uv",
            "run",
            "python",
            "scripts/run_director_bakeoff.py",
            "--output",
            str(session / "behavior/bakeoff.json"),
        ],
        [
            "uv",
            "run",
            "python",
            "scripts/generate_identity_fixture.py",
            "--output",
            str(session / "identity/source.png"),
        ],
        [
            "uv",
            "run",
            "python",
            "scripts/run_identity_bakeoff.py",
            "--source",
            str(session / "identity/source.png"),
            "--artifacts",
            str(session / "identity/runs"),
        ],
        [
            "uv",
            "run",
            "python",
            "scripts/precheck_identity_bakeoff.py",
            "--source",
            str(session / "identity/source.png"),
            "--artifacts",
            str(session / "identity/runs"),
        ],
        ["scripts/unity.sh", "test", "editmode"],
        ["scripts/unity.sh", "test", "playmode"],
        [
            "uv",
            "run",
            "python",
            "scripts/build_identity_review_packet.py",
            "--source",
            str(session / "identity/source.png"),
            "--artifacts",
            str(session / "identity/runs"),
            "--output",
            str(session / "identity/review-packet"),
        ],
    ]


def _build_invocations(
    repository: Path,
    session: Path,
    unity_editor: Path,
) -> tuple[CommandInvocation, ...]:
    if tuple(COMMAND_TIMEOUT_SECONDS) != p0_evidence.COMMAND_ORDER:
        raise RuntimeError("command timeout policy does not match command order")
    argv = _command_argv(repository, session)

    def sync_parser(_stdout: bytes, _stderr: bytes) -> DependencySyncSummary:
        return DependencySyncSummary(kind="dependency_sync", passed=True)

    def pytest_parser(stdout: bytes, _stderr: bytes) -> PytestSummary:
        match = re.search(rb"(?:^|\s)([0-9]+) passed(?:[ ,]| in )", stdout)
        if match is None:
            raise EvidenceError("pytest summary is malformed")
        return PytestSummary(kind="pytest", passed=True, tests=int(match.group(1)))

    def ruff_check_parser(stdout: bytes, _stderr: bytes) -> RuffSummary:
        _require_exact_success_line(stdout, b"All checks passed!\n")
        return RuffSummary(kind="ruff", passed=True, mode="check")

    def ruff_format_parser(stdout: bytes, _stderr: bytes) -> RuffSummary:
        if re.fullmatch(rb"[0-9]+ files? already formatted\n", stdout) is None:
            raise EvidenceError("ruff format summary is malformed")
        return RuffSummary(kind="ruff", passed=True, mode="format")

    def wheel_parser(stdout: bytes, _stderr: bytes) -> WheelSummary:
        _require_exact_success_line(stdout, b"wheel_verification=passed\n")
        value = _read_json_object(session, session / "python/wheel/summary.json")
        if value != {"passed": True, "contracts": 5}:
            raise EvidenceError("wheel summary is malformed")
        return WheelSummary(kind="wheel", passed=True, contracts=5)

    def compatibility_parser(stdout: bytes, _stderr: bytes) -> CodexCompatibilitySummary:
        return _parse_compatibility_output(session, stdout)

    def behavior_parser(stdout: bytes, _stderr: bytes) -> BehaviorBakeoffSummary:
        return _parse_behavior_output(session, stdout)

    def fixture_parser(_stdout: bytes, _stderr: bytes) -> IdentityFixtureSummary:
        path = session / "identity/source.png"
        _validate_png_output(session, path, "identity source")
        artifact = record_artifact(session, path, "identity_source")
        if artifact.bytes <= 0:
            raise EvidenceError("identity source is empty")
        return IdentityFixtureSummary(
            kind="identity_fixture", bytes=artifact.bytes, sha256=artifact.sha256
        )

    def bakeoff_parser(_stdout: bytes, _stderr: bytes) -> IdentityBakeoffSummary:
        evidence = verify_identity_artifacts(
            session / "identity/source.png", session / "identity/runs"
        )
        for run_id in evidence.run_ids:
            for view in ("front", "three_quarter", "side"):
                _validate_png_output(
                    session,
                    session / "identity/runs" / run_id / f"{view}.png",
                    f"identity {run_id} {view} view",
                )
        return IdentityBakeoffSummary(
            kind="identity_bakeoff", runs=len(evidence.run_ids), views=evidence.view_count
        )

    def precheck_parser(stdout: bytes, _stderr: bytes) -> IdentityPrecheckSummary:
        match = PRECHECK_RE.fullmatch(stdout)
        if match is None:
            raise EvidenceError("identity precheck summary is malformed")
        _write_session_file_exclusive(session, "identity/precheck.txt", stdout)
        return IdentityPrecheckSummary(
            kind="identity_precheck",
            runs=5,
            views=15,
            source_sha256=match.group(1).decode("ascii"),
            gate1="not_evaluated",
        )

    def unity_parser(mode: Literal["editmode", "playmode"]) -> CommandOutputParser:
        def parse(_stdout: bytes, _stderr: bytes) -> UnitySummary:
            required = EDITMODE_SENTINELS if mode == "editmode" else PLAYMODE_SENTINELS
            counts = verify_unity_xml(session / f"unity/{mode}.xml", required)
            return UnitySummary(
                kind="unity",
                mode=mode,
                total=counts.total,
                passed=counts.passed,
                failed=counts.failed,
                skipped=counts.skipped,
                inconclusive=counts.inconclusive,
            )

        return parse

    def review_parser(stdout: bytes, _stderr: bytes) -> ReviewPacketSummary:
        _require_exact_success_line(stdout, REVIEW_PACKET_OUTPUT)
        packet = session / "identity/review-packet"
        expected = {
            *(f"candidate-{label}.png" for label in "ABCDE"),
            "blind-map.json",
            *(f"reviewer-{number}.csv" for number in range(1, 4)),
        }
        try:
            actual = {path.name for path in packet.iterdir()}
        except OSError as error:
            raise EvidenceError("review packet is missing") from error
        if actual != expected:
            raise EvidenceError("review packet files are incomplete")
        identity_evidence = verify_identity_artifacts(
            session / "identity/source.png", session / "identity/runs"
        )
        map_value = _strict_json_loads(
            _read_session_bytes(
                session,
                packet / "blind-map.json",
                maximum=MAX_JSON_ARTIFACT_BYTES,
            ),
            description="review blind map",
        )
        if (
            not isinstance(map_value, dict)
            or tuple(map_value) != tuple("ABCDE")
            or any(not isinstance(value, str) for value in map_value.values())
            or set(map_value.values()) != set(identity_evidence.run_ids)
        ):
            raise EvidenceError("review blind map is malformed")
        expected_rows = [
            ["blind_id", *SCORE_FIELDS],
            *[[label, *("" for _ in SCORE_FIELDS)] for label in "ABCDE"],
        ]
        for number in range(1, 4):
            payload = _read_session_bytes(
                session,
                packet / f"reviewer-{number}.csv",
                maximum=MAX_JSON_ARTIFACT_BYTES,
            )
            try:
                text = payload.decode("utf-8")
                rows = list(csv.reader(StringIO(text, newline=""), strict=True))
            except (UnicodeError, csv.Error) as error:
                raise EvidenceError("review template is malformed") from error
            if rows != expected_rows:
                raise EvidenceError("review template is not an exact blank template")
        for label in "ABCDE":
            _validate_png_output(
                session,
                packet / f"candidate-{label}.png",
                f"review candidate {label}",
                expected_size=(1536, 432),
            )
        return ReviewPacketSummary(kind="review_packet", candidates=5, templates=3)

    unity_environment = {
        "UNITY_REPOSITORY_ROOT": str(repository),
        "UNITY_TEST_RESULTS_DIR": str(session / "unity"),
        "UNITY_EDITOR_BINARY": str(unity_editor),
    }
    parsers: tuple[CommandOutputParser, ...] = (
        sync_parser,
        pytest_parser,
        ruff_check_parser,
        ruff_format_parser,
        wheel_parser,
        compatibility_parser,
        behavior_parser,
        fixture_parser,
        bakeoff_parser,
        precheck_parser,
        unity_parser("editmode"),
        unity_parser("playmode"),
        review_parser,
    )
    names = p0_evidence.COMMAND_ORDER
    return tuple(
        CommandInvocation(
            name,
            exact_argv,
            parser,
            env_overrides=unity_environment if name.startswith("unity_") else None,
            timeout_seconds=COMMAND_TIMEOUT_SECONDS[name],
        )
        for name, exact_argv, parser in zip(names, argv, parsers, strict=True)
    )


async def _default_runner(
    invocation: CommandInvocation,
    context: ExecutionContext,
) -> ExecutionResult:
    records: list[CommandRecord] = []
    artifacts: list[ArtifactRecord] = []
    unity_editor_version: UnityEditorEvidence | None = None
    if invocation.name in {"unity_editmode", "unity_playmode"}:
        unity_editor_version = _read_unity_editor_version(context.unity_editor)
        if (
            unity_editor_version.version,
            unity_editor_version.revision,
        ) != context.project_unity_version:
            raise EvidenceError("selected Unity editor does not match the clean project")
        mode: Literal["editmode", "playmode"] = (
            "editmode" if invocation.name == "unity_editmode" else "playmode"
        )
        record = await run_unity_command(
            mode,
            invocation.argv,
            repository_root=context.repository_root,
            session_dir=context.session_dir,
            result_path=context.session_dir / f"unity/{mode}.xml",
            records=records,
            artifacts=artifacts,
            expected_head=context.expected_head,
            timeout_seconds=invocation.timeout_seconds,
            env_overrides=invocation.env_overrides,
            retain_failure_tail=True,
            process_start_verifier=lambda pid: _verify_unity_process_start(
                pid,
                Path(os.path.abspath(context.unity_editor)),
                unity_editor_version.executable_binding[:2],
            ),
        )
        if _read_unity_editor_version(context.unity_editor) != unity_editor_version:
            raise EvidenceError("selected Unity editor changed during test execution")
    else:
        record = await run_recorded_command(
            invocation.name,
            invocation.argv,
            repository_root=context.repository_root,
            session_dir=context.session_dir,
            parser=invocation.parser,
            records=records,
            artifacts=artifacts,
            expected_head=context.expected_head,
            timeout_seconds=invocation.timeout_seconds,
            env_overrides=invocation.env_overrides,
            retain_failure_tail=True,
        )
    if records != [record]:
        raise EvidenceError("command recorder returned an inconsistent record")
    return ExecutionResult(
        record,
        artifacts,
        unity_editor_version=unity_editor_version,
    )


async def _invoke_runner(
    runner: CommandRunner,
    invocation: CommandInvocation,
    context: ExecutionContext,
) -> ExecutionResult:
    result = runner(invocation, context)
    if inspect.isawaitable(result):
        result = await result
    if not isinstance(result, ExecutionResult) or not isinstance(result.record, CommandRecord):
        raise EvidenceError("command runner returned invalid evidence")
    if result.record.name != invocation.name or result.record.argv != invocation.argv:
        raise EvidenceError("command runner changed the exact command identity")
    if invocation.name in {"unity_editmode", "unity_playmode"}:
        evidence = result.unity_editor_version
        if not isinstance(evidence, UnityEditorEvidence) or any(
            not isinstance(value, str) or not value
            for value in (evidence.version, evidence.revision)
        ):
            raise EvidenceError("Unity command runner did not verify the selected editor")
        if not SHA256_RE.fullmatch(evidence.executable_sha256) or not SHA256_RE.fullmatch(
            evidence.plist_sha256
        ):
            raise EvidenceError("Unity command runner returned invalid editor digests")
        for binding in (evidence.executable_binding, evidence.plist_binding):
            if (
                not isinstance(binding, tuple)
                or len(binding) != 4
                or any(not isinstance(part, int) or part < 0 for part in binding)
            ):
                raise EvidenceError("Unity command runner returned invalid editor bindings")
    elif result.unity_editor_version is not None:
        raise EvidenceError("non-Unity command returned Unity editor evidence")
    return result


def _copy_schemas(repository: Path, session: Path, commit: str) -> list[ArtifactRecord]:
    artifacts: list[ArtifactRecord] = []
    for name in SCHEMA_NAMES:
        try:
            result = subprocess.run(
                ["git", "-C", str(repository), "show", f"{commit}:contracts/{name}"],
                check=True,
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise EvidenceError("cannot read canonical schema from clean commit") from error
        path = _write_session_file_exclusive(session, f"contracts/{name}", result.stdout)
        artifacts.append(record_artifact(session, path, "schema"))
    return artifacts


def _artifact_plan(session: Path) -> tuple[tuple[Path, ArtifactKind], ...]:
    planned: list[tuple[Path, ArtifactKind]] = [
        *((session / "contracts" / name, "schema") for name in SCHEMA_NAMES),
        (session / "python/wheel/summary.json", "wheel_summary"),
        (session / "codex/compatibility.json", "compatibility_summary"),
        (session / "codex/concurrency-smoke.png", "compatibility_image"),
        (session / "behavior/bakeoff.json", "behavior_summary"),
        (session / "identity/source.png", "identity_source"),
    ]
    for run_id in verify_identity_artifacts(
        session / "identity/source.png", session / "identity/runs"
    ).run_ids:
        run = session / "identity/runs" / run_id
        planned.extend(
            (run / f"{view}.png", "identity_view") for view in ("front", "three_quarter", "side")
        )
        planned.append((run / "manifest.json", "identity_manifest"))
    planned.append((session / "identity/precheck.txt", "identity_precheck"))
    packet = session / "identity/review-packet"
    planned.extend((packet / f"candidate-{label}.png", "review_contact_sheet") for label in "ABCDE")
    planned.append((packet / "blind-map.json", "review_map"))
    planned.extend((packet / f"reviewer-{number}.csv", "review_template") for number in range(1, 4))
    planned.extend(
        (
            (session / "unity/editmode.xml", "unity_xml"),
            (session / "unity/playmode.xml", "unity_xml"),
        )
    )
    return tuple(planned)


def _collect_success_artifacts(session: Path) -> list[ArtifactRecord]:
    return [record_artifact(session, path, kind) for path, kind in _artifact_plan(session)]


def _record_stage_artifacts(name: CommandName, session: Path) -> list[ArtifactRecord]:
    planned: list[tuple[Path, ArtifactKind]] = []
    if name == "wheel":
        planned.append((session / "python/wheel/summary.json", "wheel_summary"))
    elif name == "codex_compatibility":
        planned.extend(
            (
                (session / "codex/compatibility.json", "compatibility_summary"),
                (session / "codex/concurrency-smoke.png", "compatibility_image"),
            )
        )
    elif name == "behavior_bakeoff":
        planned.append((session / "behavior/bakeoff.json", "behavior_summary"))
    elif name == "identity_fixture":
        planned.append((session / "identity/source.png", "identity_source"))
    elif name == "identity_bakeoff":
        evidence = verify_identity_artifacts(
            session / "identity/source.png", session / "identity/runs"
        )
        for run_id in evidence.run_ids:
            run = session / "identity/runs" / run_id
            planned.extend(
                (run / f"{view}.png", "identity_view")
                for view in ("front", "three_quarter", "side")
            )
            planned.append((run / "manifest.json", "identity_manifest"))
    elif name == "identity_precheck":
        planned.append((session / "identity/precheck.txt", "identity_precheck"))
    elif name in {"unity_editmode", "unity_playmode"}:
        mode = name.removeprefix("unity_")
        planned.append((session / f"unity/{mode}.xml", "unity_xml"))
    elif name == "review_packet":
        packet = session / "identity/review-packet"
        planned.extend(
            (packet / f"candidate-{label}.png", "review_contact_sheet") for label in "ABCDE"
        )
        planned.append((packet / "blind-map.json", "review_map"))
        planned.extend(
            (packet / f"reviewer-{number}.csv", "review_template") for number in range(1, 4)
        )
    return [record_artifact(session, path, kind) for path, kind in planned]


def _merge_artifacts(
    retained: list[ArtifactRecord],
    additions: Sequence[ArtifactRecord],
) -> None:
    by_path = {artifact.path: artifact for artifact in retained}
    for artifact in additions:
        previous = by_path.get(artifact.path)
        if previous is not None and previous != artifact:
            raise EvidenceError("retained artifact changed between evidence stages")
        if previous is None:
            retained.append(artifact)
            by_path[artifact.path] = artifact


def _walk_regular_files(session: Path) -> set[str]:
    session_descriptor, _, session_metadata = p0_evidence._open_session_directory(session)
    found: set[str] = set()

    def walk(directory_descriptor: int, prefix: tuple[str, ...]) -> None:
        try:
            names = os.listdir(directory_descriptor)
        except OSError as error:
            raise EvidenceError("cannot enumerate evidence session") from error
        for name in names:
            if name in {"", ".", ".."}:
                raise EvidenceError("session contains an unsafe entry")
            try:
                metadata = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
            except OSError as error:
                raise EvidenceError("cannot inspect evidence session entry") from error
            components = (*prefix, name)
            if stat.S_ISREG(metadata.st_mode):
                found.add("/".join(components))
            elif stat.S_ISDIR(metadata.st_mode):
                child = os.open(
                    name, p0_evidence._directory_open_flags(), dir_fd=directory_descriptor
                )
                try:
                    if p0_evidence._inode_binding(os.fstat(child)) != p0_evidence._inode_binding(
                        metadata
                    ):
                        raise EvidenceError("session directory entry changed")
                    walk(child, components)
                finally:
                    os.close(child)
            else:
                raise EvidenceError("session contains an unsafe non-regular entry")

    try:
        walk(session_descriptor, ())
        if not p0_evidence._session_path_matches_descriptor(session, session_metadata):
            raise EvidenceError("session directory binding changed")
        return found
    finally:
        os.close(session_descriptor)


def _reject_unregistered_files(
    session: Path,
    artifacts: Sequence[ArtifactRecord],
    *,
    manifest_allowed: bool,
) -> None:
    expected = {artifact.path for artifact in artifacts}
    if manifest_allowed:
        expected.add("manifest.json")
    actual = _walk_regular_files(session)
    if actual != expected:
        raise TrustedValidationError("session contains an unregistered regular file")


def _verify_anchored_inventory(
    session_descriptor: int,
    artifacts: Sequence[ArtifactRecord],
    manifest_bytes: bytes | None,
    *,
    sealed: bool = False,
    expected_directories: set[str] | None = None,
) -> None:
    expected = {artifact.path: artifact for artifact in artifacts}
    if len(expected) != len(artifacts):
        raise EvidenceError("artifact inventory contains duplicate paths")
    expected_paths = set(expected)
    if manifest_bytes is not None:
        expected_paths.add("manifest.json")
    found: set[str] = set()
    found_directories: set[str] = set()
    regular_inodes: set[tuple[int, int]] = set()

    def walk(directory_descriptor: int, prefix: tuple[str, ...]) -> None:
        names = os.listdir(directory_descriptor)
        for name in names:
            if name in {"", ".", ".."}:
                raise EvidenceError("session contains an unsafe entry")
            metadata = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
            components = (*prefix, name)
            relative = "/".join(components)
            if stat.S_ISDIR(metadata.st_mode):
                found_directories.add(relative)
                child = os.open(
                    name, p0_evidence._directory_open_flags(), dir_fd=directory_descriptor
                )
                try:
                    opened = os.fstat(child)
                    if p0_evidence._inode_binding(opened) != p0_evidence._inode_binding(metadata):
                        raise EvidenceError("session directory entry changed")
                    if sealed and stat.S_IMODE(opened.st_mode) != 0o500:
                        raise EvidenceError("sealed directory permissions are invalid")
                    walk(child, components)
                    after = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
                    if p0_evidence._inode_binding(after) != p0_evidence._inode_binding(opened):
                        raise EvidenceError("session directory entry changed")
                finally:
                    os.close(child)
            elif stat.S_ISREG(metadata.st_mode):
                inode = p0_evidence._inode_binding(metadata)
                if metadata.st_nlink != 1 or inode in regular_inodes:
                    raise EvidenceError("session contains a hard-linked regular file")
                regular_inodes.add(inode)
                descriptor = os.open(
                    name,
                    os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=directory_descriptor,
                )
                try:
                    byte_count, digest, opened = p0_evidence._hash_open_regular_file(descriptor)
                    after = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
                    if (
                        p0_evidence._file_binding(opened) != p0_evidence._file_binding(metadata)
                        or p0_evidence._file_binding(after) != p0_evidence._file_binding(opened)
                        or opened.st_nlink != 1
                        or after.st_nlink != 1
                    ):
                        raise EvidenceError("session file changed during inventory")
                    if sealed and stat.S_IMODE(opened.st_mode) != 0o400:
                        raise EvidenceError("sealed file permissions are invalid")
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    payload = b""
                    if relative == "manifest.json" and manifest_bytes is not None:
                        chunks: list[bytes] = []
                        while True:
                            chunk = os.read(descriptor, 64 * 1024)
                            if not chunk:
                                break
                            chunks.append(chunk)
                        payload = b"".join(chunks)
                finally:
                    os.close(descriptor)
                found.add(relative)
                if relative == "manifest.json" and manifest_bytes is not None:
                    if payload != manifest_bytes:
                        raise EvidenceError("published manifest bytes changed")
                else:
                    expected_artifact = expected.get(relative)
                    if expected_artifact is None or (
                        byte_count != expected_artifact.bytes or digest != expected_artifact.sha256
                    ):
                        raise EvidenceError("retained artifact changed during inventory")
            else:
                raise EvidenceError("session contains an unsafe non-regular entry")
        if set(os.listdir(directory_descriptor)) != set(names):
            raise EvidenceError("session entries changed during inventory")

    walk(session_descriptor, ())
    if found != expected_paths:
        raise EvidenceError("session contains an unregistered regular file")
    if expected_directories is not None and found_directories != expected_directories:
        raise EvidenceError("session directory inventory changed")
    if sealed and stat.S_IMODE(os.fstat(session_descriptor).st_mode) != 0o500:
        raise EvidenceError("sealed session permissions are invalid")


def _snapshot_regular_artifacts(
    session_descriptor: int,
    *,
    require_single_link: bool,
    directory_paths: list[str] | None = None,
) -> list[ArtifactRecord]:
    artifacts: list[ArtifactRecord] = []
    regular_inodes: set[tuple[int, int]] = set()

    def walk(directory_descriptor: int, prefix: tuple[str, ...]) -> None:
        try:
            names = os.listdir(directory_descriptor)
        except OSError as error:
            raise EvidenceError("cannot inventory source evidence tree") from error
        for name in names:
            if name in {"", ".", ".."} or "/" in name:
                raise EvidenceError("source evidence tree contains an unsafe entry")
            try:
                entry = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
            except OSError as error:
                raise EvidenceError("source evidence entry changed") from error
            components = (*prefix, name)
            relative = "/".join(components)
            if stat.S_ISDIR(entry.st_mode):
                if directory_paths is not None:
                    directory_paths.append(relative)
                child: int | None = None
                try:
                    child = os.open(
                        name,
                        p0_evidence._directory_open_flags(),
                        dir_fd=directory_descriptor,
                    )
                    opened = os.fstat(child)
                    if _PUBLISH_SOURCE_DIRECTORY_OPENED_HOOK is not None:
                        _PUBLISH_SOURCE_DIRECTORY_OPENED_HOOK(
                            directory_descriptor,
                            name,
                            child,
                        )
                    current = os.stat(
                        name,
                        dir_fd=directory_descriptor,
                        follow_symlinks=False,
                    )
                    if p0_evidence._inode_binding(opened) != p0_evidence._inode_binding(
                        entry
                    ) or p0_evidence._inode_binding(current) != p0_evidence._inode_binding(opened):
                        raise EvidenceError("source evidence directory binding changed")
                    walk(child, components)
                    after = os.stat(
                        name,
                        dir_fd=directory_descriptor,
                        follow_symlinks=False,
                    )
                    if p0_evidence._inode_binding(after) != p0_evidence._inode_binding(opened):
                        raise EvidenceError("source evidence directory binding changed")
                except EvidenceError:
                    raise
                except OSError as error:
                    raise EvidenceError("source evidence directory changed") from error
                finally:
                    if child is not None:
                        os.close(child)
            elif stat.S_ISREG(entry.st_mode):
                descriptor: int | None = None
                try:
                    descriptor = os.open(
                        name,
                        os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
                        dir_fd=directory_descriptor,
                    )
                    byte_count, digest, opened = p0_evidence._hash_open_regular_file(descriptor)
                    current = os.stat(
                        name,
                        dir_fd=directory_descriptor,
                        follow_symlinks=False,
                    )
                except EvidenceError:
                    raise
                except OSError as error:
                    raise EvidenceError("source evidence file changed") from error
                finally:
                    if descriptor is not None:
                        os.close(descriptor)
                inode = p0_evidence._inode_binding(opened)
                if (
                    p0_evidence._file_binding(opened) != p0_evidence._file_binding(entry)
                    or p0_evidence._file_binding(current) != p0_evidence._file_binding(opened)
                    or (
                        require_single_link
                        and (entry.st_nlink != 1 or opened.st_nlink != 1 or current.st_nlink != 1)
                    )
                    or inode in regular_inodes
                ):
                    raise EvidenceError("source evidence file binding changed")
                regular_inodes.add(inode)
                artifacts.append(
                    ArtifactRecord(
                        path=relative,
                        kind="schema",
                        bytes=byte_count,
                        sha256=digest,
                    )
                )
            else:
                raise EvidenceError("source evidence tree contains a non-regular entry")
        try:
            if set(os.listdir(directory_descriptor)) != set(names):
                raise EvidenceError("source evidence directory changed during inventory")
        except OSError as error:
            raise EvidenceError("source evidence directory changed during inventory") from error

    walk(session_descriptor, ())
    return artifacts


def _artifact_components(path: str) -> tuple[str, ...]:
    components = tuple(path.split("/"))
    if (
        not components
        or any(component in {"", ".", ".."} for component in components)
        or path.startswith("/")
    ):
        raise EvidenceError("artifact inventory contains an unsafe path")
    return components


def _open_source_parent(
    session_descriptor: int,
    components: tuple[str, ...],
) -> int:
    parent = os.dup(session_descriptor)
    try:
        for component in components[:-1]:
            before = os.stat(component, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(before.st_mode):
                raise EvidenceError("artifact source parent is not a directory")
            child = os.open(
                component,
                p0_evidence._directory_open_flags(),
                dir_fd=parent,
            )
            try:
                opened = os.fstat(child)
                if _PUBLISH_SOURCE_DIRECTORY_OPENED_HOOK is not None:
                    _PUBLISH_SOURCE_DIRECTORY_OPENED_HOOK(parent, component, child)
                current = os.stat(component, dir_fd=parent, follow_symlinks=False)
                if p0_evidence._inode_binding(opened) != p0_evidence._inode_binding(
                    before
                ) or p0_evidence._inode_binding(current) != p0_evidence._inode_binding(opened):
                    raise EvidenceError("artifact source directory binding changed")
            except BaseException:
                os.close(child)
                raise
            os.close(parent)
            parent = child
        return parent
    except EvidenceError:
        os.close(parent)
        raise
    except OSError as error:
        os.close(parent)
        raise EvidenceError("cannot traverse artifact source safely") from error


def _read_source_artifact(
    anchor: EvidenceSessionAnchor,
    artifact: ArtifactRecord,
) -> tuple[bytes, SourceFileBinding]:
    components = _artifact_components(artifact.path)
    parent: int | None = None
    descriptor: int | None = None
    verification_parent: int | None = None
    verification_descriptor: int | None = None
    try:
        parent = _open_source_parent(anchor.session_descriptor, components)
        name = components[-1]
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise EvidenceError("artifact source must be a single-link regular file")
        expected_binding = _source_file_binding(before)
        if _SEAL_FILE_WINDOW_HOOK is not None:
            _SEAL_FILE_WINDOW_HOOK("after_stat", parent, name)
        descriptor = os.open(
            name,
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent,
        )
        if _SEAL_FILE_WINDOW_HOOK is not None:
            _SEAL_FILE_WINDOW_HOOK("after_open", parent, name)
        if _SANITIZE_FILE_WINDOW_HOOK is not None and artifact.kind == "redacted_failure_tail":
            _SANITIZE_FILE_WINDOW_HOOK(parent, name)
        chunks: list[bytes] = []
        digest = hashlib.sha256()
        byte_count = 0
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            digest.update(chunk)
            byte_count += len(chunk)
        opened = os.fstat(descriptor)
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or current.st_nlink != 1
            or _source_file_binding(opened) != expected_binding
            or _source_file_binding(current) != expected_binding
            or byte_count != artifact.bytes
            or digest.hexdigest() != artifact.sha256
        ):
            raise EvidenceError("artifact source changed during private copy")
        if _SEAL_FILE_WINDOW_HOOK is not None:
            _SEAL_FILE_WINDOW_HOOK("before_replace", parent, name)
        verification_parent = _open_source_parent(anchor.session_descriptor, components)
        verification_descriptor = os.open(
            name,
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=verification_parent,
        )
        verified = os.fstat(verification_descriptor)
        verification_entry = os.stat(
            name,
            dir_fd=verification_parent,
            follow_symlinks=False,
        )
        if (
            verified.st_nlink != 1
            or verification_entry.st_nlink != 1
            or _source_file_binding(verified) != expected_binding
            or _source_file_binding(verification_entry) != expected_binding
        ):
            raise EvidenceError("artifact source binding changed during private copy")
        return b"".join(chunks), expected_binding
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot copy artifact source safely") from error
    finally:
        for open_descriptor in (
            verification_descriptor,
            verification_parent,
            descriptor,
            parent,
        ):
            if open_descriptor is not None:
                os.close(open_descriptor)


def _source_file_binding(metadata: os.stat_result) -> SourceFileBinding:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_size,
        metadata.st_nlink,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _write_owned_file(
    target_descriptor: int,
    components: tuple[str, ...],
    payload: bytes,
    *,
    mode: int,
    directory_bindings: Mapping[str, tuple[int, int]],
    file_bindings: dict[str, tuple[int, int, int, int]],
) -> None:
    parent = _open_bound_target_directory(
        target_descriptor,
        components[:-1],
        directory_bindings,
    )
    descriptor: int | None = None
    try:
        _verify_created_target_bindings(
            target_descriptor,
            directory_bindings,
            file_bindings,
        )
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(components[-1], flags, mode, dir_fd=parent)
        os.fchmod(descriptor, mode)
        relative = "/".join(components)
        created = os.fstat(descriptor)
        entry = os.stat(components[-1], dir_fd=parent, follow_symlinks=False)
        if (
            not stat.S_ISREG(created.st_mode)
            or created.st_nlink != 1
            or created.st_size != 0
            or stat.S_IMODE(created.st_mode) != mode
            or p0_evidence._file_binding(entry) != p0_evidence._file_binding(created)
        ):
            raise EvidenceError("private publication file creation is untrusted")
        file_bindings[relative] = p0_evidence._file_binding(created)
        if _PUBLISH_TARGET_FILE_CREATED_HOOK is not None:
            _PUBLISH_TARGET_FILE_CREATED_HOOK(parent, components[-1], descriptor)
        after_hook = os.fstat(descriptor)
        after_hook_entry = os.stat(
            components[-1],
            dir_fd=parent,
            follow_symlinks=False,
        )
        if (
            after_hook.st_nlink != 1
            or p0_evidence._file_binding(after_hook) != file_bindings[relative]
            or p0_evidence._file_binding(after_hook_entry) != file_bindings[relative]
        ):
            raise EvidenceError("private publication file changed before write")
        _verify_created_target_bindings(
            target_descriptor,
            directory_bindings,
            file_bindings,
        )
        _write_all(descriptor, payload)
        os.fsync(descriptor)
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or metadata.st_size != len(payload)
            or stat.S_IMODE(metadata.st_mode) != mode
        ):
            raise EvidenceError("private publication file changed")
        entry = os.stat(components[-1], dir_fd=parent, follow_symlinks=False)
        if p0_evidence._file_binding(entry) != p0_evidence._file_binding(metadata):
            raise EvidenceError("private publication file binding changed")
        file_bindings[relative] = p0_evidence._file_binding(metadata)
        os.fsync(parent)
        _verify_created_target_bindings(
            target_descriptor,
            directory_bindings,
            file_bindings,
        )
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot build private publication tree") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def _create_owned_directory(
    target_descriptor: int,
    components: tuple[str, ...],
    directory_bindings: dict[str, tuple[int, int]],
    file_bindings: Mapping[str, tuple[int, int, int, int]],
) -> None:
    parent = os.dup(target_descriptor)
    try:
        for index, component in enumerate(components):
            relative = "/".join(components[: index + 1])
            _verify_created_target_bindings(
                target_descriptor,
                directory_bindings,
                file_bindings,
            )
            if relative not in directory_bindings:
                os.mkdir(component, 0o700, dir_fd=parent)
            child = os.open(
                component,
                p0_evidence._directory_open_flags(),
                dir_fd=parent,
            )
            opened = os.fstat(child)
            entry = os.stat(component, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(opened.st_mode) or p0_evidence._inode_binding(
                entry
            ) != p0_evidence._inode_binding(opened):
                os.close(child)
                raise EvidenceError("private publication parent is not a directory")
            binding = p0_evidence._inode_binding(opened)
            expected = directory_bindings.get(relative)
            if expected is not None and expected != binding:
                os.close(child)
                raise EvidenceError("private publication directory binding changed")
            directory_bindings[relative] = binding
            if expected is None and _PUBLISH_TARGET_DIRECTORY_CREATED_HOOK is not None:
                _PUBLISH_TARGET_DIRECTORY_CREATED_HOOK(
                    target_descriptor,
                    relative,
                    child,
                )
            _verify_created_target_bindings(
                target_descriptor,
                directory_bindings,
                file_bindings,
            )
            os.close(parent)
            parent = child
        os.fsync(parent)
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot build private publication directory") from error
    finally:
        os.close(parent)


def _open_bound_target_directory(
    target_descriptor: int,
    components: tuple[str, ...],
    directory_bindings: Mapping[str, tuple[int, int]],
) -> int:
    parent = os.dup(target_descriptor)
    try:
        root_expected = directory_bindings.get("")
        if root_expected is None or p0_evidence._inode_binding(os.fstat(parent)) != root_expected:
            raise EvidenceError("private publication root binding changed")
        for index, component in enumerate(components):
            relative = "/".join(components[: index + 1])
            expected = directory_bindings.get(relative)
            if expected is None:
                raise EvidenceError("private publication directory was not created by runner")
            entry = os.stat(component, dir_fd=parent, follow_symlinks=False)
            child = os.open(
                component,
                p0_evidence._directory_open_flags(),
                dir_fd=parent,
            )
            opened = os.fstat(child)
            if (
                p0_evidence._inode_binding(entry) != expected
                or p0_evidence._inode_binding(opened) != expected
            ):
                os.close(child)
                raise EvidenceError("private publication directory binding changed")
            os.close(parent)
            parent = child
        return parent
    except BaseException:
        os.close(parent)
        raise


def _verify_created_target_bindings(
    target_descriptor: int,
    directory_bindings: Mapping[str, tuple[int, int]],
    file_bindings: Mapping[str, tuple[int, int, int, int]],
) -> None:
    root_expected = directory_bindings.get("")
    if (
        root_expected is None
        or p0_evidence._inode_binding(os.fstat(target_descriptor)) != root_expected
    ):
        raise EvidenceError("private publication root binding changed")
    for relative in sorted(
        (path for path in directory_bindings if path),
        key=lambda path: (path.count("/"), path),
    ):
        descriptor = _open_bound_target_directory(
            target_descriptor,
            _artifact_components(relative),
            directory_bindings,
        )
        os.close(descriptor)
    for relative, expected in file_bindings.items():
        components = _artifact_components(relative)
        parent = _open_bound_target_directory(
            target_descriptor,
            components[:-1],
            directory_bindings,
        )
        descriptor: int | None = None
        try:
            entry = os.stat(components[-1], dir_fd=parent, follow_symlinks=False)
            descriptor = os.open(
                components[-1],
                os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=parent,
            )
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(entry.st_mode)
                or entry.st_nlink != 1
                or p0_evidence._file_binding(entry) != expected
                or opened.st_nlink != 1
                or p0_evidence._file_binding(opened) != expected
            ):
                raise EvidenceError("private publication file binding changed")
        finally:
            if descriptor is not None:
                os.close(descriptor)
            os.close(parent)


def _source_artifact_map(
    artifacts: Sequence[ArtifactRecord],
) -> dict[str, tuple[int, str]]:
    result = {artifact.path: (artifact.bytes, artifact.sha256) for artifact in artifacts}
    if len(result) != len(artifacts):
        raise EvidenceError("artifact inventory contains duplicate paths")
    return result


def _required_artifact_directories(
    artifacts: Sequence[ArtifactRecord],
) -> set[str]:
    directories: set[str] = set()
    for artifact in artifacts:
        components = _artifact_components(artifact.path)
        for index in range(1, len(components)):
            directories.add("/".join(components[:index]))
    return directories


def _close_failed_source_privacy_untyped(
    anchor: EvidenceSessionAnchor,
    artifacts: Sequence[ArtifactRecord],
    manifest_bytes: bytes | None,
) -> tuple[list[ArtifactRecord], bytes | None, set[str]]:
    candidates = list(artifacts)
    _source_artifact_map(candidates)
    for artifact in candidates:
        payload, _binding = _read_source_artifact(anchor, artifact)
        if (
            artifact.kind == "redacted_failure_tail"
            and re.fullmatch(
                rb"failure_category=(?:nonzero_exit|timeout|dirty_repository|changed_head|unsafe_output|invalid_summary)\n",
                payload,
            )
            is None
        ):
            raise EvidenceError("failure diagnostic contains unapproved bytes")
    allowed_directories = _required_artifact_directories(candidates)
    if candidates:
        allowed_directories.add("commands")
    _verify_anchored_inventory(
        anchor.session_descriptor,
        candidates,
        manifest_bytes,
        expected_directories=allowed_directories,
    )
    if stat.S_IMODE(os.fstat(anchor.session_descriptor).st_mode) != 0o700:
        raise EvidenceError("failed source root permissions are not private")
    return candidates, manifest_bytes, allowed_directories


def _close_failed_source_privacy(
    anchor: EvidenceSessionAnchor,
    artifacts: Sequence[ArtifactRecord],
    manifest_bytes: bytes | None,
) -> tuple[list[ArtifactRecord], bytes | None, set[str]]:
    try:
        return _close_failed_source_privacy_untyped(anchor, artifacts, manifest_bytes)
    except UntrustedSessionError:
        raise
    except (EvidenceError, OSError) as error:
        raise UntrustedSessionError("failed source privacy closure is untrusted") from error


def _revalidate_source_bindings(
    anchor: EvidenceSessionAnchor,
    bindings: Mapping[str, SourceFileBinding],
) -> None:
    for path, expected in bindings.items():
        components = _artifact_components(path)
        parent: int | None = None
        descriptor: int | None = None
        try:
            parent = _open_source_parent(anchor.session_descriptor, components)
            descriptor = os.open(
                components[-1],
                os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=parent,
            )
            opened = os.fstat(descriptor)
            current = os.stat(
                components[-1],
                dir_fd=parent,
                follow_symlinks=False,
            )
            if (
                opened.st_nlink != 1
                or current.st_nlink != 1
                or _source_file_binding(opened) != expected
                or _source_file_binding(current) != expected
            ):
                raise EvidenceError("artifact source binding changed before publication")
        except EvidenceError:
            raise
        except OSError as error:
            raise EvidenceError("artifact source binding changed before publication") from error
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if parent is not None:
                os.close(parent)


def _set_owned_directory_modes(
    target_descriptor: int,
    mode: int,
    directory_bindings: Mapping[str, tuple[int, int]],
) -> None:
    for relative in sorted(
        directory_bindings,
        key=lambda path: (path.count("/"), path),
        reverse=True,
    ):
        components = () if relative == "" else _artifact_components(relative)
        descriptor = _open_bound_target_directory(
            target_descriptor,
            components,
            directory_bindings,
        )
        try:
            os.fchmod(descriptor, mode)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _verify_owned_tree_modes(
    directory_descriptor: int,
    *,
    directory_mode: int,
    file_mode: int,
) -> None:
    if stat.S_IMODE(os.fstat(directory_descriptor).st_mode) != directory_mode:
        raise EvidenceError("private publication directory permissions are invalid")
    for name in os.listdir(directory_descriptor):
        metadata = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
        if stat.S_ISDIR(metadata.st_mode):
            child = os.open(
                name,
                p0_evidence._directory_open_flags(),
                dir_fd=directory_descriptor,
            )
            try:
                if p0_evidence._inode_binding(os.fstat(child)) != p0_evidence._inode_binding(
                    metadata
                ):
                    raise EvidenceError("private publication directory binding changed")
                _verify_owned_tree_modes(
                    child,
                    directory_mode=directory_mode,
                    file_mode=file_mode,
                )
            finally:
                os.close(child)
        elif stat.S_ISREG(metadata.st_mode):
            if metadata.st_nlink != 1 or stat.S_IMODE(metadata.st_mode) != file_mode:
                raise EvidenceError("private publication file permissions are invalid")
        else:
            raise EvidenceError("private publication tree contains an unsafe entry")


def _swap_sibling_directories(
    root_descriptor: int,
    first: str,
    second: str,
) -> None:
    library = ctypes.CDLL(None, use_errno=True)
    encoded_first = os.fsencode(first)
    encoded_second = os.fsencode(second)
    function: Any | None
    if sys.platform == "darwin":
        function = getattr(library, "renameatx_np", None)
    else:
        function = getattr(library, "renameat2", None)
    if function is None:
        raise EvidenceError("atomic directory exchange is unavailable")
    function.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    function.restype = ctypes.c_int
    ctypes.set_errno(0)
    if (
        function(
            root_descriptor,
            encoded_first,
            root_descriptor,
            encoded_second,
            2,
        )
        != 0
    ):
        error_number = ctypes.get_errno() or errno.EIO
        raise EvidenceError("cannot atomically publish private evidence tree") from OSError(
            error_number,
            os.strerror(error_number),
        )


def _publish_private_tree(
    anchor: EvidenceSessionAnchor,
    artifacts: Sequence[ArtifactRecord],
    manifest_bytes: bytes | None,
    *,
    directory_mode: int,
    file_mode: int,
    require_exact_source: bool,
    authenticated_source_artifacts: Sequence[ArtifactRecord] | None = None,
    authenticated_source_manifest_bytes: bytes | None = None,
    authenticated_source_directories: set[str] | None = None,
    preserve_source_directories: bool = True,
) -> str:
    anchor.verify()
    source_artifacts = list(authenticated_source_artifacts or artifacts)
    expected_source = _source_artifact_map(source_artifacts)
    source_directories: list[str] = []
    if require_exact_source:
        if authenticated_source_directories is None:
            initial = _snapshot_regular_artifacts(
                anchor.session_descriptor,
                require_single_link=True,
                directory_paths=source_directories,
            )
            if _source_artifact_map(initial) != expected_source:
                raise EvidenceError("source evidence tree does not match artifact inventory")
        else:
            source_directories.extend(sorted(authenticated_source_directories))
            _verify_anchored_inventory(
                anchor.session_descriptor,
                source_artifacts,
                authenticated_source_manifest_bytes,
                expected_directories=set(source_directories),
            )
    expected_target_directories = (
        set(source_directories)
        if require_exact_source and preserve_source_directories
        else _required_artifact_directories(artifacts)
    )

    staging_name = f".staging-{anchor.session_path.name}-{uuid4().hex}"
    target_name = staging_name
    target_descriptor: int | None = None
    target_binding: tuple[int, int] | None = None
    old_descriptor: int | None = None
    transferred = False
    source_bindings: dict[str, SourceFileBinding] = {}
    target_directory_bindings: dict[str, tuple[int, int]] = {}
    target_file_bindings: dict[str, tuple[int, int, int, int]] = {}
    try:
        source_binding_artifacts = list(source_artifacts)
        if authenticated_source_manifest_bytes is not None:
            source_binding_artifacts.append(
                ArtifactRecord(
                    path="manifest.json",
                    kind="schema",
                    bytes=len(authenticated_source_manifest_bytes),
                    sha256=hashlib.sha256(authenticated_source_manifest_bytes).hexdigest(),
                )
            )
        for source_artifact in source_binding_artifacts:
            _payload, source_binding = _read_source_artifact(anchor, source_artifact)
            source_bindings[source_artifact.path] = source_binding

        os.mkdir(target_name, 0o700, dir_fd=anchor.root_descriptor)
        target_entry = os.stat(
            target_name,
            dir_fd=anchor.root_descriptor,
            follow_symlinks=False,
        )
        if not stat.S_ISDIR(target_entry.st_mode):
            raise EvidenceError("private publication target is not a directory")
        target_binding = p0_evidence._inode_binding(target_entry)
        target_descriptor = os.open(
            target_name,
            p0_evidence._directory_open_flags(),
            dir_fd=anchor.root_descriptor,
        )
        target_metadata = os.fstat(target_descriptor)
        if (
            not stat.S_ISDIR(target_metadata.st_mode)
            or p0_evidence._inode_binding(target_metadata) != target_binding
        ):
            raise EvidenceError("private publication directory binding changed")
        target_directory_bindings[""] = target_binding

        for directory_path in sorted(
            expected_target_directories,
            key=lambda path: (path.count("/"), path),
        ):
            _create_owned_directory(
                target_descriptor,
                _artifact_components(directory_path),
                target_directory_bindings,
                target_file_bindings,
            )
        for artifact in artifacts:
            payload, binding = _read_source_artifact(anchor, artifact)
            if source_bindings.get(artifact.path) != binding:
                raise EvidenceError("artifact source binding changed before target write")
            _write_owned_file(
                target_descriptor,
                _artifact_components(artifact.path),
                payload,
                mode=file_mode,
                directory_bindings=target_directory_bindings,
                file_bindings=target_file_bindings,
            )
        if manifest_bytes is not None:
            _write_owned_file(
                target_descriptor,
                ("manifest.json",),
                manifest_bytes,
                mode=file_mode,
                directory_bindings=target_directory_bindings,
                file_bindings=target_file_bindings,
            )

        _verify_created_target_bindings(
            target_descriptor,
            target_directory_bindings,
            target_file_bindings,
        )
        _verify_anchored_inventory(
            target_descriptor,
            artifacts,
            manifest_bytes,
            expected_directories=expected_target_directories,
        )
        _revalidate_source_bindings(anchor, source_bindings)
        if require_exact_source:
            if authenticated_source_directories is None:
                final_directories: list[str] = []
                final = _snapshot_regular_artifacts(
                    anchor.session_descriptor,
                    require_single_link=True,
                    directory_paths=final_directories,
                )
                if _source_artifact_map(final) != expected_source or set(final_directories) != set(
                    source_directories
                ):
                    raise EvidenceError("source evidence tree changed before publication")
            else:
                _verify_anchored_inventory(
                    anchor.session_descriptor,
                    source_artifacts,
                    authenticated_source_manifest_bytes,
                    expected_directories=set(source_directories),
                )
        _set_owned_directory_modes(
            target_descriptor,
            directory_mode,
            target_directory_bindings,
        )
        _verify_created_target_bindings(
            target_descriptor,
            target_directory_bindings,
            target_file_bindings,
        )
        _verify_owned_tree_modes(
            target_descriptor,
            directory_mode=directory_mode,
            file_mode=file_mode,
        )
        _verify_anchored_inventory(
            target_descriptor,
            artifacts,
            manifest_bytes,
            expected_directories=expected_target_directories,
        )
        anchor.verify()
        _verify_created_target_bindings(
            target_descriptor,
            target_directory_bindings,
            target_file_bindings,
        )
        _revalidate_source_bindings(anchor, source_bindings)
        _verify_anchored_inventory(
            anchor.session_descriptor,
            source_artifacts,
            authenticated_source_manifest_bytes,
            expected_directories=set(source_directories),
        )
        _revalidate_source_bindings(anchor, source_bindings)

        source_descriptor = anchor.session_descriptor
        _swap_sibling_directories(
            anchor.root_descriptor,
            anchor.session_path.name,
            target_name,
        )
        anchor.session_descriptor = target_descriptor
        anchor.session_metadata = target_metadata
        target_descriptor = None
        transferred = True
        old_descriptor = source_descriptor
        if _POST_PUBLISH_SWAP_HOOK is not None:
            _POST_PUBLISH_SWAP_HOOK(anchor.root_descriptor, staging_name, old_descriptor)
        public_entry = os.stat(
            anchor.session_path.name,
            dir_fd=anchor.root_descriptor,
            follow_symlinks=False,
        )
        if p0_evidence._inode_binding(public_entry) != p0_evidence._inode_binding(target_metadata):
            raise EvidenceError("atomic evidence publication binding changed")
        os.fsync(anchor.root_descriptor)
        os.close(old_descriptor)
        old_descriptor = None
        anchor.verify()
        _verify_anchored_inventory(
            anchor.session_descriptor,
            artifacts,
            manifest_bytes,
            expected_directories=expected_target_directories,
        )
        _verify_owned_tree_modes(
            anchor.session_descriptor,
            directory_mode=directory_mode,
            file_mode=file_mode,
        )
        return staging_name
    except EvidenceError as error:
        if isinstance(error, UntrustedSessionError):
            raise
        raise UntrustedSessionError("private evidence publication is untrusted") from error
    except OSError as error:
        raise UntrustedSessionError("cannot publish private evidence tree") from error
    finally:
        if old_descriptor is not None:
            os.close(old_descriptor)
        if target_descriptor is not None:
            os.close(target_descriptor)
        if not transferred:
            anchor.verify()


def _seal_success_tree(session: Path, *, session_descriptor: int | None = None) -> None:
    opened_descriptor: int | None = None
    root_descriptor: int | None = None
    anchor: EvidenceSessionAnchor | None = None
    try:
        opened_descriptor, canonical, session_metadata = p0_evidence._open_session_directory(
            session
        )
        if session_descriptor is not None:
            supplied = os.fstat(session_descriptor)
            if p0_evidence._inode_binding(supplied) != p0_evidence._inode_binding(session_metadata):
                raise EvidenceError("supplied session descriptor binding changed")
        root_descriptor = os.open(
            canonical.parent,
            p0_evidence._directory_open_flags(),
        )
        root_metadata = os.fstat(root_descriptor)
        root_entry = os.stat(
            canonical.name,
            dir_fd=root_descriptor,
            follow_symlinks=False,
        )
        if p0_evidence._inode_binding(root_entry) != p0_evidence._inode_binding(session_metadata):
            raise EvidenceError("session binding changed before sealing")
        anchor = EvidenceSessionAnchor(
            canonical,
            root_descriptor,
            root_metadata,
            opened_descriptor,
            session_metadata,
        )
        root_descriptor = None
        opened_descriptor = None
        artifacts = _snapshot_regular_artifacts(
            anchor.session_descriptor,
            require_single_link=True,
        )
        _publish_private_tree(
            anchor,
            artifacts,
            None,
            directory_mode=0o500,
            file_mode=0o400,
            require_exact_source=True,
        )
    finally:
        if anchor is not None:
            anchor.close()
        else:
            if opened_descriptor is not None:
                os.close(opened_descriptor)
            if root_descriptor is not None:
                os.close(root_descriptor)


def _stable_metadata(metadata: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _read_anchored_absolute_file(
    path: Path,
    *,
    maximum: int | None,
    retain_bytes: bool,
) -> tuple[bytes, str, tuple[int, int, int, int]]:
    absolute = Path(os.path.abspath(path))
    parent_descriptor: int | None = None
    descriptor: int | None = None
    try:
        parent_descriptor, parent_metadata = p0_evidence._open_absolute_directory(absolute.parent)
        public_before = os.stat(
            absolute.name,
            dir_fd=parent_descriptor,
            follow_symlinks=False,
        )
        if (
            not stat.S_ISREG(public_before.st_mode)
            or public_before.st_nlink != 1
            or (maximum is not None and public_before.st_size > maximum)
        ):
            raise EvidenceError("anchored file metadata is invalid")
        descriptor = os.open(
            absolute.name,
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent_descriptor,
        )
        opened_before = os.fstat(descriptor)
        if _stable_metadata(opened_before) != _stable_metadata(public_before):
            raise EvidenceError("anchored file binding changed")
        chunks: list[bytes] = []
        digest = hashlib.sha256()
        byte_count = 0
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            byte_count += len(chunk)
            if maximum is not None and byte_count > maximum:
                raise EvidenceError("anchored file exceeds size limit")
            if retain_bytes:
                chunks.append(chunk)
        opened_after = os.fstat(descriptor)
        public_after = os.stat(
            absolute.name,
            dir_fd=parent_descriptor,
            follow_symlinks=False,
        )
        current_parent_descriptor, current_parent = p0_evidence._open_absolute_directory(
            absolute.parent
        )
        os.close(current_parent_descriptor)
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot read anchored file") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if parent_descriptor is not None:
            os.close(parent_descriptor)
    if (
        byte_count != opened_after.st_size
        or _stable_metadata(public_before) != _stable_metadata(opened_before)
        or _stable_metadata(opened_before) != _stable_metadata(opened_after)
        or _stable_metadata(opened_after) != _stable_metadata(public_after)
        or p0_evidence._inode_binding(parent_metadata) != p0_evidence._inode_binding(current_parent)
    ):
        raise EvidenceError("anchored file changed while being read")
    return (
        b"".join(chunks),
        digest.hexdigest(),
        p0_evidence._file_binding(opened_after),
    )


type UnitySignatureVerifier = Callable[[Path, str], None]
type CodesignRunner = Callable[..., subprocess.CompletedProcess[str]]

UNITY_TEAM_IDENTIFIER = "9QW8UQUTAA"
UNITY_AUTHORITIES = (
    "Developer ID Application: Unity Technologies SF (9QW8UQUTAA)",
    "Developer ID Certification Authority",
    "Apple Root CA",
)


def _verify_unity_codesign(
    bundle: Path,
    identifier: str,
    *,
    runner: CodesignRunner = subprocess.run,
) -> None:
    executable_line = f"Executable={bundle}/Contents/MacOS/Unity"
    try:
        verification = runner(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(bundle)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        requirement_result = runner(
            ["/usr/bin/codesign", "-d", "-r-", str(bundle)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        details_result = runner(
            ["/usr/bin/codesign", "-dvvv", "--verbose=4", str(bundle)],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise EvidenceError("Unity editor signature verification failed") from error
    if any(result.returncode != 0 for result in (verification, requirement_result, details_result)):
        raise EvidenceError("Unity editor signature verification failed")
    requirement = requirement_result.stdout.strip()
    if requirement_result.stderr.strip() != executable_line:
        raise EvidenceError("Unity editor designated requirement output is invalid")
    if (
        "\n" in requirement
        or not requirement.startswith("designated =>")
        or "anchor apple generic" not in requirement
        or f'identifier "{identifier}"' not in requirement
        or re.search(
            rf"certificate leaf\[subject\.OU\]\s*=\s*\"?{UNITY_TEAM_IDENTIFIER}\"?",
            requirement,
        )
        is None
    ):
        raise EvidenceError("Unity editor designated requirement is invalid")
    if details_result.stdout:
        raise EvidenceError("Unity editor signature details used an unexpected output stream")
    details = details_result.stderr.splitlines()
    identifiers = [
        line.removeprefix("Identifier=") for line in details if line.startswith("Identifier=")
    ]
    teams = [
        line.removeprefix("TeamIdentifier=")
        for line in details
        if line.startswith("TeamIdentifier=")
    ]
    authorities = [
        line.removeprefix("Authority=") for line in details if line.startswith("Authority=")
    ]
    executables = [line for line in details if line.startswith("Executable=")]
    if (
        identifiers != [identifier]
        or teams != [UNITY_TEAM_IDENTIFIER]
        or authorities != list(UNITY_AUTHORITIES)
        or executables != [executable_line]
    ):
        raise EvidenceError("Unity editor signing identity is invalid")


def _read_unity_editor_version(
    unity_editor: Path,
    *,
    signature_verifier: UnitySignatureVerifier = _verify_unity_codesign,
) -> UnityEditorEvidence:
    editor = Path(os.path.abspath(unity_editor.expanduser()))
    if (
        editor.name != "Unity"
        or editor.parent.name != "MacOS"
        or editor.parent.parent.name != "Contents"
        or editor.parents[2].suffix != ".app"
    ):
        raise EvidenceError("Unity editor bundle path is invalid")
    info_path = editor.parents[1] / "Info.plist"
    editor_bytes, editor_digest, editor_binding = _read_anchored_absolute_file(
        editor,
        maximum=None,
        retain_bytes=False,
    )
    del editor_bytes
    info_bytes, info_digest, info_binding = _read_anchored_absolute_file(
        info_path,
        maximum=1024 * 1024,
        retain_bytes=True,
    )
    if not editor_binding[2] & 0o111:
        raise EvidenceError("Unity editor must be executable")
    try:
        value = plistlib.loads(info_bytes)
    except (plistlib.InvalidFileException, ValueError) as error:
        raise EvidenceError("Unity editor metadata is malformed") from error
    if not isinstance(value, dict):
        raise EvidenceError("Unity editor metadata is malformed")
    version = value.get("CFBundleVersion")
    revision = value.get("UnityBuildNumber")
    description = value.get("CFBundleGetInfoString")
    identifier = value.get("CFBundleIdentifier")
    executable = value.get("CFBundleExecutable")
    if (
        not isinstance(version, str)
        or not isinstance(revision, str)
        or re.fullmatch(r"[0-9a-f]+", revision) is None
        or not isinstance(description, str)
        or f"Unity version {version} ({revision})" not in description
        or identifier != "com.unity3d.UnityEditor5.x"
        or executable != "Unity"
    ):
        raise EvidenceError("Unity editor version metadata is invalid")
    signature_verifier(editor.parents[2], identifier)
    _, final_editor_digest, final_editor_binding = _read_anchored_absolute_file(
        editor,
        maximum=None,
        retain_bytes=False,
    )
    _, final_info_digest, final_info_binding = _read_anchored_absolute_file(
        info_path,
        maximum=1024 * 1024,
        retain_bytes=False,
    )
    if (
        final_editor_digest != editor_digest
        or final_editor_binding != editor_binding
        or final_info_digest != info_digest
        or final_info_binding != info_binding
    ):
        raise EvidenceError("Unity editor bundle changed during signature verification")
    return UnityEditorEvidence(
        version=version,
        revision=revision,
        executable_sha256=editor_digest,
        plist_sha256=info_digest,
        executable_binding=editor_binding,
        plist_binding=info_binding,
    )


def _project_unity_version(repository: Path, commit: str) -> tuple[str, str]:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(repository),
                "show",
                f"{commit}:clients/unity/PetCompanion/ProjectSettings/ProjectVersion.txt",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise EvidenceError("cannot read Unity project version from clean commit") from error
    lines = result.stdout.splitlines()
    version_line = next((line for line in lines if line.startswith("m_EditorVersion: ")), "")
    revision_line = next(
        (line for line in lines if line.startswith("m_EditorVersionWithRevision: ")), ""
    )
    version = version_line.removeprefix("m_EditorVersion: ")
    match = re.fullmatch(
        r"6000\.3\.20f1 \(([0-9a-f]+)\)",
        revision_line.removeprefix("m_EditorVersionWithRevision: "),
    )
    if version != "6000.3.20f1" or match is None:
        raise EvidenceError("Unity project version is not the pinned editor")
    return version, match.group(1)


def _manifest_bytes(manifest: dict[str, object]) -> bytes:
    try:
        return (
            json.dumps(
                manifest,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode()
    except (TypeError, ValueError) as error:
        raise EvidenceError("cannot serialize expected P0 manifest") from error


def _validated_manifest_snapshot(manifest: dict[str, object]) -> bytes:
    encoded = _manifest_bytes(manifest)
    decoded = _strict_json_loads(encoded, description="P0 manifest")
    if not isinstance(decoded, dict):
        raise EvidenceError("P0 evidence manifest must serialize to an object")
    validate_manifest(decoded)
    return encoded


def _sanitize_failed_session(
    anchor: EvidenceSessionAnchor,
    artifacts: Sequence[ArtifactRecord],
) -> list[ArtifactRecord]:
    retained = [artifact for artifact in artifacts if artifact.kind == "redacted_failure_tail"]
    _source_artifact_map(retained)
    source_artifacts, source_manifest, source_directories = _close_failed_source_privacy(
        anchor,
        artifacts,
        None,
    )
    retained = [
        artifact for artifact in source_artifacts if artifact.kind == "redacted_failure_tail"
    ]
    _publish_private_tree(
        anchor,
        retained,
        None,
        directory_mode=0o700,
        file_mode=0o600,
        require_exact_source=True,
        authenticated_source_artifacts=source_artifacts,
        authenticated_source_manifest_bytes=source_manifest,
        authenticated_source_directories=source_directories,
        preserve_source_directories=False,
    )
    return retained


def _verify_published_manifest(session: Path, manifest: dict[str, object]) -> None:
    if _POST_MANIFEST_WRITE_HOOK is not None:
        _POST_MANIFEST_WRITE_HOOK(session)
    expected = _manifest_bytes(manifest)
    expected_digest = hashlib.sha256(expected).hexdigest()
    session_descriptor: int | None = None
    descriptor: int | None = None
    try:
        session_descriptor, canonical, session_metadata = p0_evidence._open_session_directory(
            session
        )
        public_before = (canonical / "manifest.json").lstat()
        if not stat.S_ISREG(public_before.st_mode):
            raise EvidenceError("published manifest must be a regular file")
        descriptor = p0_evidence._open_artifact_below_session(
            session_descriptor, ("manifest.json",)
        )
        opened_before = os.fstat(descriptor)
        if _stable_metadata(opened_before) != _stable_metadata(public_before):
            raise EvidenceError("published manifest binding changed")
        chunks: list[bytes] = []
        remaining = len(expected) + 1
        while remaining:
            chunk = os.read(descriptor, min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        opened_after = os.fstat(descriptor)
        public_after = (canonical / "manifest.json").lstat()
        if (
            _stable_metadata(opened_before) != _stable_metadata(opened_after)
            or _stable_metadata(opened_after) != _stable_metadata(public_after)
            or not p0_evidence._session_path_matches_descriptor(session, session_metadata)
        ):
            raise EvidenceError("published manifest changed while being verified")
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot verify published manifest safely") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if session_descriptor is not None:
            os.close(session_descriptor)
    payload = b"".join(chunks)
    if (
        len(payload) != len(expected)
        or hashlib.sha256(payload).hexdigest() != expected_digest
        or payload != expected
    ):
        raise EvidenceError("published manifest bytes do not match the validated snapshot")
    decoded = _strict_json_loads(payload, description="published manifest")
    if not isinstance(decoded, dict):
        raise EvidenceError("published manifest must be an object")
    validate_manifest(decoded)


def _summary(records: Sequence[CommandRecord], name: CommandName) -> Any:
    matches = [
        record.summary for record in records if record.name == name and record.status == "passed"
    ]
    if len(matches) != 1:
        raise EvidenceError("required command summary is missing")
    return matches[0]


def _manifest(
    *,
    session: Path,
    started_at: str,
    repository: RepositoryState,
    records: Sequence[CommandRecord],
    artifacts: Sequence[ArtifactRecord],
    phase_status: Literal["failed", "engineering_complete_waiting_for_human"],
    caveats: Sequence[str],
    repository_root: Path,
    unity_editor_version: UnityEditorEvidence | None,
) -> dict[str, object]:
    codex: dict[str, object] | None = None
    behavior: dict[str, object] | None = None
    identity: dict[str, object] | None = None
    unity: dict[str, object] | None = None
    if phase_status == "engineering_complete_waiting_for_human":
        codex_summary = _summary(records, "codex_compatibility")
        behavior_summary = _summary(records, "behavior_bakeoff")
        identity_summary = _summary(records, "identity_precheck")
        identity_evidence = verify_identity_artifacts(
            session / "identity/source.png", session / "identity/runs"
        )
        project_version = _project_unity_version(repository_root, repository.commit)
        if (
            unity_editor_version is None
            or (
                unity_editor_version.version,
                unity_editor_version.revision,
            )
            != project_version
        ):
            raise EvidenceError("selected Unity editor does not match the project version")
        version = unity_editor_version.version
        revision = unity_editor_version.revision
        codex = {
            field: getattr(codex_summary, field)
            for field in (
                "cli_version",
                "app_server_version",
                "authenticated",
                "image_generation",
                "imagegen_skill_ready",
                "max_concurrent_turns",
                "concurrency_smoke_passed",
                "security_canary_passed",
            )
        }
        behavior = {
            "requested_runs": behavior_summary.requested_runs,
            "completed_runs": behavior_summary.completed_runs,
            "degraded_runs": behavior_summary.degraded_runs,
            "results_artifact": "behavior/bakeoff.json",
        }
        identity = {
            "run_ids": list(identity_evidence.run_ids),
            "source_artifact": "identity/source.png",
            "runs_root": "identity/runs",
            "artifact_precheck_exit_code": 0,
            "human_review_status": "pending",
            "final_verifier_exit_code": None,
        }
        if identity_summary.source_sha256 != identity_evidence.source_sha256:
            raise EvidenceError("identity precheck source digest changed")
        unity = {
            "version": version,
            "revision": revision,
            "editmode_artifact": "unity/editmode.xml",
            "playmode_artifact": "unity/playmode.xml",
        }
    return {
        "schema_version": "1.0",
        "session_id": session.name,
        "phase_status": phase_status,
        "started_at_utc": started_at,
        "ended_at_utc": _utc_timestamp(),
        "repository": {"commit": repository.commit, "dirty": False},
        "codex": codex,
        "unity": unity,
        "commands": [asdict(record) for record in records],
        "behavior": behavior,
        "identity": identity,
        "artifacts": [asdict(artifact) for artifact in artifacts],
        "caveats": list(caveats),
    }


def _announce_session_path(session: Path) -> None:
    print(f"session_path={session.resolve(strict=True)}", flush=True)


async def run_session(
    *,
    evidence_root: Path,
    repository_root: Path,
    unity_editor: Path,
    session_pointer: Path | None,
    command_runner: CommandRunner = _default_runner,
) -> tuple[int, Path]:
    if session_pointer is not None:
        raise UntrustedSessionError("--session-pointer is unsupported")
    repository = repository_root.expanduser().resolve(strict=True)
    started_at = _utc_timestamp()
    anchor = create_session_anchor(evidence_root, repository)
    session = anchor.session_path
    _announce_session_path(session)
    records: list[CommandRecord] = []
    artifacts: list[ArtifactRecord] = []
    initial: RepositoryState | None = None
    caveat = "engineering evidence session did not complete"
    cancelled: BaseException | None = None
    unity_editor_versions: list[UnityEditorEvidence] = []
    source_manifest_for_failure: bytes | None = None
    try:
        anchor.verify()
        initial = repository_state(repository)
        if initial.dirty:
            raise TrustedValidationError("repository is not clean at session start")
        artifacts.extend(_copy_schemas(repository, session, initial.commit))
        (session / "commands").mkdir(mode=0o700)
        anchor.verify()
        try:
            project_unity_version = _project_unity_version(repository, initial.commit)
        except EvidenceError as error:
            raise TrustedValidationError("project Unity version is invalid") from error
        context = ExecutionContext(
            repository,
            session,
            initial.commit,
            unity_editor,
            project_unity_version,
        )
        for invocation in _build_invocations(repository, session, unity_editor):
            anchor.verify()
            result = await _invoke_runner(command_runner, invocation, context)
            anchor.verify()
            p0_evidence._assert_no_log_files_below(anchor.session_descriptor)
            records.append(result.record)
            _merge_artifacts(artifacts, result.artifacts)
            if result.record.status != "passed" or result.record.exit_code != 0:
                raise RecordedCommandError(result.record)
            if result.unity_editor_version is not None:
                if (
                    result.unity_editor_version.version,
                    result.unity_editor_version.revision,
                ) != project_unity_version:
                    raise TrustedValidationError(
                        "selected Unity editor does not match the clean project"
                    )
                unity_editor_versions.append(result.unity_editor_version)
            _merge_artifacts(artifacts, _record_stage_artifacts(invocation.name, session))
            anchor.verify()
        final = repository_state(repository)
        anchor.verify()
        if final.commit != initial.commit:
            raise UntrustedSessionError("repository HEAD changed before manifest publication")
        if final.dirty:
            raise UntrustedSessionError("repository became dirty before manifest publication")
        final_artifacts = _collect_success_artifacts(session)
        if {artifact.path: artifact for artifact in final_artifacts} != {
            artifact.path: artifact for artifact in artifacts
        }:
            raise UntrustedSessionError("retained artifact changed before manifest publication")
        artifacts = final_artifacts
        if len(unity_editor_versions) != 2 or unity_editor_versions[0] != unity_editor_versions[1]:
            raise TrustedValidationError("Unity lanes did not verify one consistent editor")
        _reject_unregistered_files(session, artifacts, manifest_allowed=False)
        manifest = _manifest(
            session=session,
            started_at=started_at,
            repository=initial,
            records=records,
            artifacts=artifacts,
            phase_status="engineering_complete_waiting_for_human",
            caveats=(),
            repository_root=repository,
            unity_editor_version=unity_editor_versions[0],
        )
        manifest_snapshot = _validated_manifest_snapshot(manifest)
        if stat.S_IMODE(os.fstat(anchor.session_descriptor).st_mode) != 0o700:
            raise EvidenceError("success source root permissions are not private")
        if _PRE_SEAL_COMMIT_HOOK is not None:
            _PRE_SEAL_COMMIT_HOOK(session)
        _publish_private_tree(
            anchor,
            artifacts,
            manifest_snapshot,
            directory_mode=0o500,
            file_mode=0o400,
            require_exact_source=True,
        )
        source_manifest_for_failure = manifest_snapshot
        try:
            if _POST_MANIFEST_WRITE_HOOK is not None:
                _POST_MANIFEST_WRITE_HOOK(session)
            _verify_anchored_inventory(
                anchor.session_descriptor,
                artifacts,
                manifest_snapshot,
                sealed=True,
            )
            anchor.verify()
        except (EvidenceError, OSError) as error:
            raise UntrustedSessionError("sealed success publication became untrusted") from error
        anchor.close()
        return 0, session
    except UntrustedSessionError:
        anchor.close()
        raise
    except UntrustedEvidenceError as error:
        anchor.close()
        raise UntrustedSessionError("evidence integrity became untrusted") from error
    except asyncio.CancelledError as error:
        cancelled = error
        caveat = "engineering evidence session was cancelled"
    except RecordedCommandError as error:
        if error.record.summary.category not in ORDINARY_COMMAND_FAILURES:
            anchor.close()
            raise UntrustedSessionError("non-ordinary command failure is untrusted") from error
        if not records or records[-1] is not error.record:
            records.append(error.record)
        if error.failure_artifact is not None:
            artifacts.append(error.failure_artifact)
        caveat = "recorded command failed; later phases were not started"
    except TrustedValidationError as error:
        caveat = (
            "unregistered regular file rejected"
            if "unregistered regular file" in str(error)
            else "engineering evidence validation failed"
        )
    except Exception as error:
        anchor.close()
        raise UntrustedSessionError("unexpected evidence session failure") from error

    if initial is None:
        try:
            inspected = repository_state(repository)
            initial = RepositoryState(commit=inspected.commit, dirty=False)
        except EvidenceError:
            initial = RepositoryState(commit="0" * 40, dirty=False)
    try:
        source_artifacts, source_manifest_for_failure, source_directories = (
            _close_failed_source_privacy(
                anchor,
                artifacts,
                source_manifest_for_failure,
            )
        )
        artifacts = [
            artifact for artifact in source_artifacts if artifact.kind == "redacted_failure_tail"
        ]
        _source_artifact_map(artifacts)
        failed_manifest = _manifest(
            session=session,
            started_at=started_at,
            repository=initial,
            records=records,
            artifacts=artifacts,
            phase_status="failed",
            caveats=(caveat,),
            repository_root=repository,
            unity_editor_version=None,
        )
        failed_snapshot = _validated_manifest_snapshot(failed_manifest)
        _publish_private_tree(
            anchor,
            artifacts,
            failed_snapshot,
            directory_mode=0o700,
            file_mode=0o600,
            require_exact_source=True,
            authenticated_source_artifacts=source_artifacts,
            authenticated_source_manifest_bytes=source_manifest_for_failure,
            authenticated_source_directories=source_directories,
            preserve_source_directories=False,
        )
        try:
            _verify_anchored_inventory(anchor.session_descriptor, artifacts, failed_snapshot)
        except (EvidenceError, OSError) as error:
            raise UntrustedSessionError("sealed failed publication became untrusted") from error
    finally:
        anchor.close()
    if cancelled is not None:
        raise cancelled
    return 1, session


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run one private P0 engineering evidence session")
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument(
        "--unity-editor",
        type=Path,
        default=Path("/Applications/Unity/Hub/Editor/6000.3.20f1/Unity.app/Contents/MacOS/Unity"),
    )
    parser.add_argument("--session-pointer", type=Path)
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    command_runner: CommandRunner = _default_runner,
) -> int:
    args = _parse_args(argv)
    if args.session_pointer is not None:
        print("p0_evidence_session=untrusted_aborted", file=sys.stderr)
        return 2
    try:
        exit_code, _session = asyncio.run(
            run_session(
                evidence_root=args.evidence_root,
                repository_root=args.repository,
                unity_editor=args.unity_editor,
                session_pointer=None,
                command_runner=command_runner,
            )
        )
    except (EvidenceError, OSError, ValueError):
        print("p0_evidence_session=untrusted_aborted", file=sys.stderr)
        return 2
    if exit_code == 0:
        print("p0_evidence_session=engineering_complete_waiting_for_human")
    else:
        print("p0_evidence_session=failed", file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
