from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import FrozenInstanceError, asdict, fields, is_dataclass
from importlib import resources
from pathlib import Path
from typing import get_args

import pytest
from jsonschema import Draft202012Validator, ValidationError

from pet_companion import contracts
from pet_companion.contracts import load_contract_schema
from pet_companion.validation import p0_evidence
from pet_companion.validation.p0_evidence import (
    EDITMODE_SENTINELS,
    EVIDENCE_FORMAT_CHECKER,
    PLAYMODE_SENTINELS,
    ArtifactRecord,
    BehaviorBakeoffSummary,
    CodexCompatibilitySummary,
    CommandRecord,
    CommandSummary,
    DependencySyncSummary,
    EvidenceError,
    FailureSummary,
    IdentityBakeoffSummary,
    IdentityFixtureSummary,
    IdentityPrecheckSummary,
    PytestSummary,
    RecordedCommandError,
    ReviewPacketSummary,
    RuffSummary,
    UnitySummary,
    WheelSummary,
    create_session,
    record_artifact,
    run_recorded_command,
    run_unity_command,
    validate_manifest,
    verify_unity_xml,
    write_manifest_atomic,
)

UTC = "2026-08-11T12:34:56.123456Z"
SHA = "a" * 64
COMMIT = "b" * 40
COMMAND_NAMES = (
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


def _summaries() -> tuple[dict[str, object], ...]:
    return (
        {"kind": "dependency_sync", "passed": True},
        {"kind": "pytest", "passed": True, "tests": 543},
        {"kind": "ruff", "passed": True, "mode": "check"},
        {"kind": "ruff", "passed": True, "mode": "format"},
        {"kind": "wheel", "passed": True, "contracts": 5},
        {
            "kind": "codex_compatibility",
            "passed": True,
            "cli_version": "codex-cli 1.0",
            "app_server_version": "app-server 1.0",
            "max_concurrent_turns": 2,
            "authenticated": True,
            "image_generation": True,
            "imagegen_skill_ready": True,
            "concurrency_smoke_passed": True,
            "security_canary_passed": True,
        },
        {
            "kind": "behavior_bakeoff",
            "requested_runs": 20,
            "completed_runs": 20,
            "degraded_runs": 0,
            "max_latency_ms": 1000,
        },
        {"kind": "identity_fixture", "bytes": 128, "sha256": SHA},
        {"kind": "identity_bakeoff", "runs": 5, "views": 15},
        {
            "kind": "identity_precheck",
            "runs": 5,
            "views": 15,
            "source_sha256": SHA,
            "gate1": "not_evaluated",
        },
        {
            "kind": "unity",
            "mode": "editmode",
            "total": 8,
            "passed": 8,
            "failed": 0,
            "skipped": 0,
            "inconclusive": 0,
        },
        {
            "kind": "unity",
            "mode": "playmode",
            "total": 4,
            "passed": 4,
            "failed": 0,
            "skipped": 0,
            "inconclusive": 0,
        },
        {"kind": "review_packet", "candidates": 5, "templates": 3},
    )


def _commands() -> list[dict[str, object]]:
    return [
        {
            "name": name,
            "argv": ["uv", "run", name],
            "started_at_utc": UTC,
            "ended_at_utc": UTC,
            "exit_code": 0,
            "status": "passed",
            "summary": summary,
        }
        for name, summary in zip(COMMAND_NAMES, _summaries(), strict=True)
    ]


def _artifact(path: str, kind: str, *, size: int = 1, digest: str = SHA) -> dict[str, object]:
    return {"path": path, "kind": kind, "bytes": size, "sha256": digest}


def _complete_manifest() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "session_id": "20260811T123456.123456Z-0123456789abcdef0123456789abcdef",
        "phase_status": "engineering_complete_waiting_for_human",
        "started_at_utc": UTC,
        "ended_at_utc": UTC,
        "repository": {"commit": COMMIT, "dirty": False},
        "codex": {
            "cli_version": "codex-cli 1.0",
            "app_server_version": "app-server 1.0",
            "authenticated": True,
            "image_generation": True,
            "imagegen_skill_ready": True,
            "max_concurrent_turns": 2,
            "concurrency_smoke_passed": True,
            "security_canary_passed": True,
        },
        "unity": {
            "version": "6000.3.20f1",
            "revision": "abcdef",
            "editmode_artifact": "unity/editmode.xml",
            "playmode_artifact": "unity/playmode.xml",
        },
        "commands": _commands(),
        "behavior": {
            "requested_runs": 20,
            "completed_runs": 20,
            "degraded_runs": 0,
            "results_artifact": "behavior/bakeoff.json",
        },
        "identity": {
            "run_ids": [f"run-{index}" for index in range(5)],
            "source_artifact": "identity/source.png",
            "runs_root": "identity/runs",
            "artifact_precheck_exit_code": 0,
            "human_review_status": "pending",
            "final_verifier_exit_code": None,
        },
        "artifacts": [
            _artifact("behavior/bakeoff.json", "behavior_summary"),
            _artifact("identity/source.png", "identity_source", size=128),
            _artifact("unity/editmode.xml", "unity_xml"),
            _artifact("unity/playmode.xml", "unity_xml", digest="c" * 64),
        ],
        "caveats": ["Human Gate 1 review has not been performed."],
    }


def _running_manifest() -> dict[str, object]:
    value = _complete_manifest()
    value.update(
        {
            "phase_status": "running",
            "ended_at_utc": None,
            "codex": None,
            "unity": None,
            "commands": [],
            "behavior": None,
            "identity": None,
            "artifacts": [],
            "caveats": [],
        }
    )
    return value


def _gate1_manifest() -> dict[str, object]:
    raw = [
        {
            "reviewer_id_digest": str(index) * 64,
            "path": f"raw/reviewer-{index}.csv",
            "bytes": 10,
            "sha256": str(index) * 64,
        }
        for index in range(1, 4)
    ]
    canonical = _artifact("identity-scores.csv", "canonical_scores", size=100)
    return {
        "schema_version": "1.0",
        "review_session_id": "review-1",
        "phase_status": "gate1_passed_provenance_unverified",
        "created_at_utc": UTC,
        "engineering_evidence": {
            "session_id": "engineering-1",
            "commit": COMMIT,
            "manifest_sha256": SHA,
        },
        "review_inputs": raw,
        "canonical_scores": canonical,
        "final_verifier": {
            "argv": [
                "uv",
                "run",
                "python",
                "$ENGINEERING_SESSION/verify.py",
                "$REVIEW_SESSION/identity-scores.csv",
            ],
            "started_at_utc": UTC,
            "ended_at_utc": UTC,
            "exit_code": 0,
            "runs": 5,
            "reviewers": 3,
            "rows": 15,
            "passes": 12,
            "source_sha256": SHA,
        },
        "artifacts": [
            *(
                _artifact(item["path"], "raw_review", size=item["bytes"], digest=item["sha256"])
                for item in raw
            ),
            canonical,
            _artifact("final-verifier.txt", "final_verifier_output"),
        ],
        "human_review_provenance": "unverified",
    }


def _product_manifest(*, complete: bool) -> dict[str, object]:
    kinds_and_paths = (
        ("authorization_record", "authorization.json"),
        ("owner_review_record", "owner-review.json"),
        ("real_cat_source", "identity/source.png"),
        ("identity_manifest", "identity/manifest.json"),
        ("identity_front", "identity/front.png"),
        ("identity_three_quarter", "identity/three-quarter.png"),
        ("identity_side", "identity/side.png"),
        ("unity_playmode_xml", "unity/playmode.xml"),
        ("recording", "recording/demo.mov"),
        ("recording_checklist", "recording/checklist.json"),
    )
    artifacts = [
        _artifact(path, kind, size=index + 1) for index, (kind, path) in enumerate(kinds_and_paths)
    ]
    manifest: dict[str, object] = {
        "schema_version": "1.0",
        "proof_session_id": "proof-1",
        "phase_status": (
            "complete_waiting_for_owner_confirmation" if complete else "waiting_for_owner_media"
        ),
        "created_at_utc": UTC,
        "engineering_evidence": {
            "session_id": "engineering-1",
            "commit": COMMIT,
            "manifest_sha256": SHA,
        },
        "gate1_evidence": {
            "review_session_id": "review-1",
            "manifest_sha256": SHA,
            "machine_outcome": "passed",
        },
        "authorization": {
            "record_artifact": "authorization.json",
            "recorded_at_utc": UTC,
            "source_use_authorized": True,
        },
        "owner_review": {
            "record_artifact": "owner-review.json",
            "reviewed_at_utc": UTC,
            "likeness_accepted": True,
        },
        "private_identity": {
            "source_artifact": "identity/source.png",
            "bundle_manifest_artifact": "identity/manifest.json",
            "source_sha256": SHA,
            "views": [
                {
                    "view": view,
                    "artifact": path,
                    "width": 1024,
                    "height": 1024,
                    "sha256": SHA,
                }
                for view, path in (
                    ("front", "identity/front.png"),
                    ("three_quarter", "identity/three-quarter.png"),
                    ("side", "identity/side.png"),
                )
            ],
        },
        "unity": {
            "playmode_xml_artifact": "unity/playmode.xml",
            "unity_version": "6000.3.20f1",
            "tests": 4,
            "failures": 0,
            "skipped": 0,
            "inconclusive": 0,
            "sentinels": [
                "LoadsExternalIdentityBundle",
                "ValidationOverlayShowsAngleActionAndSource",
                "OfflineFallbackSourceIsVisible",
                "AutonomousSourceIsVisible",
            ],
        },
        "recording": {
            "video_artifact": "recording/demo.mov",
            "checklist_artifact": "recording/checklist.json",
            "container": "iso-bmff-or-quicktime",
            "bytes": 9,
            "sha256": SHA,
            "checklist": {
                "front": True,
                "three_quarter": True,
                "side": True,
                "server_source": True,
                "offline_source": True,
                "autonomous_source": True,
                "current_action": True,
                "source_authorization": True,
            },
        },
        "artifacts": artifacts,
        "owner_final_confirmation": False,
    }
    if not complete:
        manifest.update(
            {
                "gate1_evidence": None,
                "authorization": None,
                "owner_review": None,
                "private_identity": None,
                "unity": None,
                "recording": None,
                "artifacts": [],
            }
        )
    return manifest


@pytest.mark.parametrize(
    "name",
    [
        "p0-evidence.schema.json",
        "gate1-review-evidence.schema.json",
        "product-proof-evidence.schema.json",
    ],
)
def test_new_contracts_load_from_source(name: str) -> None:
    schema = load_contract_schema(name)

    assert schema["type"] == "object"
    Draft202012Validator.check_schema(schema)


def test_all_five_contracts_load_from_packaged_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package_root = tmp_path / "package"
    shutil.copytree(Path("contracts"), package_root / "_contracts")
    real_files = resources.files

    def package_files(anchor: str) -> resources.abc.Traversable:
        if anchor == "pet_companion":
            return package_root
        return real_files(anchor)

    monkeypatch.setattr(contracts, "CONTRACTS", tmp_path / "missing")
    monkeypatch.setattr(resources, "files", package_files)
    contracts._validator.cache_clear()

    try:
        names = (
            "behavior-intent.schema.json",
            "action-plan.schema.json",
            "p0-evidence.schema.json",
            "gate1-review-evidence.schema.json",
            "product-proof-evidence.schema.json",
        )
        assert all(load_contract_schema(name)["type"] == "object" for name in names)
    finally:
        contracts._validator.cache_clear()


def test_p0_schema_accepts_all_three_phases() -> None:
    schema = load_contract_schema("p0-evidence.schema.json")
    Draft202012Validator(schema).validate(_running_manifest())
    Draft202012Validator(schema).validate(_complete_manifest())
    failed = _running_manifest()
    failed.update(
        {
            "phase_status": "failed",
            "ended_at_utc": UTC,
            "caveats": ["dependency sync failed"],
        }
    )
    Draft202012Validator(schema).validate(failed)


@pytest.mark.parametrize(
    ("location", "extra"),
    [
        ((), {"unexpected": True}),
        (("repository",), {"branch": "main"}),
        (("codex",), {"account": "secret"}),
        (("commands", 0), {"stdout": "secret"}),
        (("commands", 0, "summary"), {"detail": "secret"}),
        (("artifacts", 0), {"absolute_path": "/private/file"}),
    ],
)
def test_p0_schema_rejects_unknown_fields(
    location: tuple[str | int, ...], extra: dict[str, object]
) -> None:
    with pytest.raises(ValidationError):
        Draft202012Validator(load_contract_schema("p0-evidence.schema.json")).validate(
            _manifest_with_extra(location, extra)
        )


def _manifest_with_extra(
    location: tuple[str | int, ...], extra: dict[str, object]
) -> dict[str, object]:
    manifest = _complete_manifest()
    value: object = manifest
    for part in location:
        value = value[part]  # type: ignore[index]
    assert isinstance(value, dict)
    value.update(extra)
    return manifest


def _set_nested(value: object, path: tuple[str | int, ...], replacement: object) -> None:
    current = value
    for part in path[:-1]:
        current = current[part]  # type: ignore[index]
    current[path[-1]] = replacement  # type: ignore[index]


@pytest.mark.parametrize(
    "path",
    ["", "/absolute", "../escape", "a/../escape", "a/./file", "a//file", "a\\file", "file/"],
)
def test_p0_schema_rejects_non_normal_relative_posix_artifact_paths(path: str) -> None:
    manifest = _complete_manifest()
    manifest["artifacts"][0]["path"] = path  # type: ignore[index]

    with pytest.raises(ValidationError):
        Draft202012Validator(load_contract_schema("p0-evidence.schema.json")).validate(manifest)


def test_p0_schema_rejects_invalid_summary_discriminator_and_count() -> None:
    manifest = _complete_manifest()
    manifest["commands"][4]["summary"]["contracts"] = 4  # type: ignore[index]

    with pytest.raises(ValidationError):
        Draft202012Validator(load_contract_schema("p0-evidence.schema.json")).validate(manifest)


def test_gate1_schema_has_complete_exact_field_contract() -> None:
    schema = load_contract_schema("gate1-review-evidence.schema.json")
    manifest = _gate1_manifest()
    Draft202012Validator(schema).validate(manifest)

    manifest["final_verifier"]["stdout"] = "not permitted"  # type: ignore[index]
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate(manifest)


def test_product_schema_accepts_waiting_and_complete_exact_contracts() -> None:
    schema = load_contract_schema("product-proof-evidence.schema.json")
    Draft202012Validator(schema).validate(_product_manifest(complete=False))
    Draft202012Validator(schema).validate(_product_manifest(complete=True))


def test_product_schema_rejects_complete_package_mislabeled_waiting() -> None:
    manifest = _product_manifest(complete=True)
    manifest["phase_status"] = "waiting_for_owner_media"

    with pytest.raises(ValidationError):
        Draft202012Validator(load_contract_schema("product-proof-evidence.schema.json")).validate(
            manifest
        )


def test_product_schema_rejects_unknown_nested_field() -> None:
    manifest = _product_manifest(complete=True)
    manifest["recording"]["checklist"]["owner_said_go"] = True  # type: ignore[index]

    with pytest.raises(ValidationError):
        Draft202012Validator(load_contract_schema("product-proof-evidence.schema.json")).validate(
            manifest
        )


@pytest.mark.parametrize(
    ("name", "manifest", "timestamp_field"),
    [
        ("p0-evidence.schema.json", _running_manifest(), "started_at_utc"),
        ("gate1-review-evidence.schema.json", _gate1_manifest(), "created_at_utc"),
        (
            "product-proof-evidence.schema.json",
            _product_manifest(complete=False),
            "created_at_utc",
        ),
    ],
)
def test_evidence_contracts_reject_impossible_utc_calendar_dates(
    name: str, manifest: dict[str, object], timestamp_field: str
) -> None:
    manifest[timestamp_field] = "2026-02-31T12:34:56Z"
    # Task 7/8 production validators must also supply a FormatChecker; declaring
    # `format` in a schema alone is intentionally not assertion-enforcing.
    validator = Draft202012Validator(
        load_contract_schema(name),
        format_checker=EVIDENCE_FORMAT_CHECKER,
    )

    with pytest.raises(ValidationError):
        validator.validate(manifest)


def test_p0_application_validation_checks_calendar_dates() -> None:
    manifest = _running_manifest()
    manifest["started_at_utc"] = "2026-02-31T12:34:56Z"

    with pytest.raises(EvidenceError):
        validate_manifest(manifest)


def test_all_command_summary_types_are_frozen_dataclasses() -> None:
    summary_types = get_args(CommandSummary.__value__)

    assert summary_types == (
        DependencySyncSummary,
        PytestSummary,
        RuffSummary,
        WheelSummary,
        CodexCompatibilitySummary,
        BehaviorBakeoffSummary,
        IdentityFixtureSummary,
        IdentityBakeoffSummary,
        IdentityPrecheckSummary,
        UnitySummary,
        ReviewPacketSummary,
        FailureSummary,
    )
    assert all(is_dataclass(summary_type) for summary_type in summary_types)
    assert all(summary_type.__dataclass_params__.frozen for summary_type in summary_types)


def test_evidence_records_have_exact_fields_and_are_frozen() -> None:
    artifact = ArtifactRecord("result.json", "behavior_summary", 2, SHA)
    command = CommandRecord(
        name="sync",
        argv=("uv", "sync", "--locked"),
        started_at_utc=UTC,
        ended_at_utc=UTC,
        exit_code=0,
        status="passed",
        summary=DependencySyncSummary(kind="dependency_sync", passed=True),
    )

    assert tuple(field.name for field in fields(artifact)) == ("path", "kind", "bytes", "sha256")
    assert tuple(field.name for field in fields(command)) == (
        "name",
        "argv",
        "started_at_utc",
        "ended_at_utc",
        "exit_code",
        "status",
        "summary",
    )
    with pytest.raises(FrozenInstanceError):
        artifact.bytes = 3  # type: ignore[misc]


def test_create_session_is_fresh_private_and_has_expected_id(tmp_path: Path) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())

    assert session.parent == tmp_path / "evidence"
    assert stat.S_IMODE(session.stat().st_mode) == 0o700
    timestamp, suffix = session.name.rsplit("-", 1)
    assert timestamp.endswith("Z")
    assert len(suffix) == 32
    int(suffix, 16)


@pytest.mark.parametrize("relative", [".", "inside", "inside/deeper"])
def test_create_session_rejects_git_worktree_or_descendant(relative: str) -> None:
    repository = Path.cwd()
    evidence_root = repository if relative == "." else repository / relative

    with pytest.raises(EvidenceError, match="outside Git worktree"):
        create_session(evidence_root, repository)


def test_create_session_rejects_git_worktree_when_repository_argument_is_nested() -> None:
    repository = Path.cwd()

    with pytest.raises(EvidenceError, match="outside Git worktree"):
        create_session(repository, repository / "src")


def test_create_session_rejects_selected_worktree_parent_inside_another_worktree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = Path.cwd()
    parent = repository.parent
    parent_probe = subprocess.run(
        ["git", "-C", str(parent), "rev-parse", "--is-inside-work-tree"],
        check=True,
        capture_output=True,
        text=True,
    )
    if parent_probe.stdout.strip() != "true":
        pytest.skip("test checkout is not nested inside another Git worktree")

    def forbid_creation(*args: object, **kwargs: object) -> None:
        raise AssertionError("unsafe worktree-parent root reached filesystem creation")

    monkeypatch.setattr(Path, "mkdir", forbid_creation)

    with pytest.raises(EvidenceError, match="worktree parent"):
        create_session(parent, repository)


@pytest.mark.parametrize("root_is_link", [True, False], ids=["root", "ancestor"])
def test_create_session_rejects_symlink_root_or_ancestor(
    tmp_path: Path, root_is_link: bool
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    evidence_root = link if root_is_link else link / "nested"

    with pytest.raises(EvidenceError, match="symlink"):
        create_session(evidence_root, Path.cwd())


def test_create_session_never_reuses_existing_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence_root = tmp_path / "evidence"
    evidence_root.mkdir()
    existing = evidence_root / "fixed-session"
    existing.mkdir()
    monkeypatch.setattr(p0_evidence, "_new_session_id", lambda: "fixed-session")

    with pytest.raises(EvidenceError, match="already exists"):
        create_session(evidence_root, Path.cwd())


def test_record_artifact_hashes_one_regular_file_snapshot(tmp_path: Path) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    artifact_path = session / "nested" / "result.json"
    artifact_path.parent.mkdir()
    payload = b'{"passed":true}\n'
    artifact_path.write_bytes(payload)

    record = record_artifact(session, artifact_path, "behavior_summary")

    assert record == ArtifactRecord(
        path="nested/result.json",
        kind="behavior_summary",
        bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
    )


@pytest.mark.parametrize("case", ["outside", "symlink", "directory"])
def test_record_artifact_rejects_unsafe_inputs(tmp_path: Path, case: str) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    if case == "outside":
        path = outside
    elif case == "symlink":
        path = session / "link.txt"
        path.symlink_to(outside)
    else:
        path = session / "directory"
        path.mkdir()

    with pytest.raises(EvidenceError):
        record_artifact(session, path, "behavior_summary")


def test_record_artifact_rechecks_file_identity_and_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    artifact_path = session / "result.json"
    artifact_path.write_text("stable")
    real_fstat = os.fstat
    regular_calls = 0

    def changing_fstat(descriptor: int) -> os.stat_result:
        nonlocal regular_calls
        result = real_fstat(descriptor)
        if stat.S_ISREG(result.st_mode):
            regular_calls += 1
        if stat.S_ISREG(result.st_mode) and regular_calls == 2:
            values = list(result)
            values[6] += 1
            return os.stat_result(values)
        return result

    monkeypatch.setattr(p0_evidence.os, "fstat", changing_fstat)

    with pytest.raises(EvidenceError, match="changed while being read"):
        record_artifact(session, artifact_path, "behavior_summary")


def test_record_artifact_uses_open_parent_descriptor_across_rename_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    nested = session / "nested"
    nested.mkdir()
    artifact_path = nested / "result.bin"
    original = b"anchored-original"
    artifact_path.write_bytes(original)
    moved = session / "nested-moved"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "result.bin").write_bytes(b"outside-replacement")
    real_open = os.open
    raced = False

    def racing_open(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal raced
        if not raced and Path(os.fsdecode(path)).name == "result.bin":
            raced = True
            nested.rename(moved)
            nested.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(p0_evidence.os, "open", racing_open)

    with pytest.raises(EvidenceError, match="changed|safely"):
        record_artifact(session, artifact_path, "behavior_summary")

    assert raced is True


@pytest.mark.parametrize("swap", ["file", "parent", "session"])
def test_record_artifact_rejects_public_binding_swap_after_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: str
) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    nested = session / "nested"
    nested.mkdir()
    artifact_path = nested / "result.bin"
    artifact_path.write_bytes(b"anchored-original")
    outside = tmp_path / "outside"
    outside.mkdir()
    real_read = os.read
    raced = False

    def racing_read(descriptor: int, size: int) -> bytes:
        nonlocal raced
        chunk = real_read(descriptor, size)
        if not chunk and not raced:
            raced = True
            if swap == "file":
                original = nested / "result-original.bin"
                artifact_path.rename(original)
                artifact_path.write_bytes(b"replacement-file")
            elif swap == "parent":
                moved = session / "nested-moved"
                nested.rename(moved)
                (outside / "result.bin").write_bytes(b"outside-parent")
                nested.symlink_to(outside, target_is_directory=True)
            else:
                moved = session.with_name(f"{session.name}-moved")
                outside_nested = outside / "nested"
                outside_nested.mkdir()
                (outside_nested / "result.bin").write_bytes(b"outside-session")
                session.rename(moved)
                session.symlink_to(outside, target_is_directory=True)
        return chunk

    monkeypatch.setattr(p0_evidence.os, "read", racing_read)

    with pytest.raises(EvidenceError, match="changed|safely"):
        record_artifact(session, artifact_path, "behavior_summary")

    assert raced is True


def test_record_artifact_rejects_symlinked_parent_even_when_target_is_inside_session(
    tmp_path: Path,
) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    target = session / "target"
    target.mkdir()
    (target / "result.bin").write_bytes(b"inside")
    link = session / "link"
    link.symlink_to(target, target_is_directory=True)

    with pytest.raises(EvidenceError, match="safely"):
        record_artifact(session, link / "result.bin", "behavior_summary")


def test_write_manifest_is_atomic_private_and_fsyncs_file_and_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    real_fsync = os.fsync
    real_replace = os.replace
    fsynced: list[int] = []
    replaced: list[tuple[object, object, int | None, int | None]] = []

    def observing_fsync(descriptor: int) -> None:
        fsynced.append(descriptor)
        real_fsync(descriptor)

    def observing_replace(
        source: object,
        target: object,
        *,
        src_dir_fd: int | None = None,
        dst_dir_fd: int | None = None,
    ) -> None:
        replaced.append((source, target, src_dir_fd, dst_dir_fd))
        real_replace(source, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(p0_evidence.os, "fsync", observing_fsync)
    monkeypatch.setattr(p0_evidence.os, "replace", observing_replace)

    manifest_path = write_manifest_atomic(session, _running_manifest())

    assert manifest_path == session / "manifest.json"
    assert json.loads(manifest_path.read_bytes()) == _running_manifest()
    assert stat.S_IMODE(manifest_path.stat().st_mode) == 0o600
    assert len(fsynced) == 2
    assert len(replaced) == 1
    source, target, source_fd, target_fd = replaced[0]
    assert isinstance(source, str) and source.startswith(".manifest.json.")
    assert source.endswith(".tmp")
    assert target == "manifest.json"
    assert isinstance(source_fd, int) and source_fd == target_fd
    assert not list(session.glob(".manifest.json.*.tmp"))


def test_serialization_failure_preserves_previous_manifest(tmp_path: Path) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    manifest_path = write_manifest_atomic(session, _running_manifest())
    previous = manifest_path.read_bytes()
    invalid = _running_manifest()
    invalid["caveats"] = [{"not-json-serializable"}]

    with pytest.raises(EvidenceError, match="serialize"):
        write_manifest_atomic(session, invalid)

    assert manifest_path.read_bytes() == previous
    assert not list(session.glob(".manifest.json.*.tmp"))


def test_manifest_temp_collision_never_deletes_another_writers_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    previous_path = write_manifest_atomic(session, _running_manifest())
    previous = previous_path.read_bytes()
    winner_name = ".manifest.json.concurrent-winner.tmp"
    winner_path = session / winner_name
    winner_bytes = b"winner-owned-temp"
    winner_path.write_bytes(winner_bytes)
    monkeypatch.setattr(
        p0_evidence,
        "_new_manifest_temp_name",
        lambda: winner_name,
        raising=False,
    )

    with pytest.raises(EvidenceError, match="publish"):
        write_manifest_atomic(session, _running_manifest())

    assert winner_path.read_bytes() == winner_bytes
    assert previous_path.read_bytes() == previous


def test_manifest_write_does_not_follow_session_replacement_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    moved = session.with_name(f"{session.name}-moved")
    outside = tmp_path / "outside"
    outside.mkdir()
    real_open = os.open
    raced = False

    def racing_open(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal raced
        if not raced and Path(os.fsdecode(path)).name.startswith(".manifest.json."):
            raced = True
            session.rename(moved)
            session.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(p0_evidence.os, "open", racing_open)

    with pytest.raises(EvidenceError, match="session|publish"):
        write_manifest_atomic(session, _running_manifest())

    assert raced is True
    assert not (outside / "manifest.json").exists()
    assert not (moved / "manifest.json").exists()
    assert not list(moved.glob(".manifest.json.*.tmp"))


def test_manifest_write_rejects_session_swap_at_replace_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    moved = session.with_name(f"{session.name}-moved")
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_manifest = outside / "manifest.json"
    outside_manifest.write_bytes(b"outside-sentinel")
    real_replace = os.replace
    raced = False

    def racing_replace(
        source: object,
        target: object,
        *,
        src_dir_fd: int | None = None,
        dst_dir_fd: int | None = None,
    ) -> None:
        nonlocal raced
        raced = True
        session.rename(moved)
        session.symlink_to(outside, target_is_directory=True)
        real_replace(source, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(p0_evidence.os, "replace", racing_replace)

    with pytest.raises(EvidenceError, match="session|binding"):
        write_manifest_atomic(session, _running_manifest())

    assert raced is True
    assert outside_manifest.read_bytes() == b"outside-sentinel"
    assert (moved / "manifest.json").is_file()


def test_manifest_write_rejects_replaced_final_inode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    real_replace = os.replace

    def replacing_final(
        source: object,
        target: object,
        *,
        src_dir_fd: int | None = None,
        dst_dir_fd: int | None = None,
    ) -> None:
        real_replace(source, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        assert dst_dir_fd is not None
        os.unlink(target, dir_fd=dst_dir_fd)
        competitor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            dir_fd=dst_dir_fd,
        )
        try:
            os.write(competitor, b"competitor")
        finally:
            os.close(competitor)

    monkeypatch.setattr(p0_evidence.os, "replace", replacing_final)

    with pytest.raises(EvidenceError, match="manifest|binding"):
        write_manifest_atomic(session, _running_manifest())

    assert (session / "manifest.json").read_bytes() == b"competitor"


def test_write_manifest_validates_asdict_command_record_as_json_array(tmp_path: Path) -> None:
    session = create_session(tmp_path / "evidence", Path.cwd())
    manifest = _running_manifest()
    command = CommandRecord(
        name="sync",
        argv=("uv", "sync", "--locked"),
        started_at_utc=UTC,
        ended_at_utc=UTC,
        exit_code=0,
        status="passed",
        summary=DependencySyncSummary(kind="dependency_sync", passed=True),
    )
    manifest["commands"] = [asdict(command)]

    manifest_path = write_manifest_atomic(session, manifest)

    assert json.loads(manifest_path.read_bytes())["commands"][0]["argv"] == [
        "uv",
        "sync",
        "--locked",
    ]


def test_validate_manifest_accepts_complete_runner_order() -> None:
    validate_manifest(_complete_manifest())


@pytest.mark.parametrize("mutation", ["swap", "duplicate", "wrong-summary"])
def test_validate_manifest_rejects_command_order_duplicates_and_summary_mismatch(
    mutation: str,
) -> None:
    manifest = _complete_manifest()
    commands = manifest["commands"]
    assert isinstance(commands, list)
    if mutation == "swap":
        commands[0], commands[1] = commands[1], commands[0]
    elif mutation == "duplicate":
        commands[1]["name"] = "sync"
    else:
        commands[0]["summary"] = {"kind": "pytest", "passed": True, "tests": 1}

    with pytest.raises(EvidenceError, match="command"):
        validate_manifest(manifest)


def test_validate_manifest_rejects_duplicate_artifact_paths() -> None:
    manifest = _complete_manifest()
    manifest["artifacts"].append(copy.deepcopy(manifest["artifacts"][0]))  # type: ignore[union-attr,index]

    with pytest.raises(EvidenceError, match="artifact path"):
        validate_manifest(manifest)


def test_validate_manifest_rejects_passed_command_with_false_summary() -> None:
    manifest = _complete_manifest()
    manifest["commands"][0]["summary"]["passed"] = False  # type: ignore[index]

    with pytest.raises(EvidenceError, match="summary"):
        validate_manifest(manifest)


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        (("commands", 5, "summary", "passed"), False),
        (("commands", 5, "summary", "authenticated"), False),
        (("commands", 5, "summary", "image_generation"), False),
        (("commands", 5, "summary", "imagegen_skill_ready"), False),
        (("commands", 5, "summary", "concurrency_smoke_passed"), False),
        (("commands", 5, "summary", "security_canary_passed"), False),
        (("commands", 5, "summary", "cli_version"), "other-cli"),
        (("commands", 5, "summary", "app_server_version"), "other-server"),
        (("commands", 5, "summary", "max_concurrent_turns"), 1),
        (("commands", 6, "summary", "requested_runs"), 19),
        (("commands", 6, "summary", "completed_runs"), 19),
        (("commands", 6, "summary", "degraded_runs"), 3),
        (("commands", 6, "summary", "degraded_runs"), 1),
        (("commands", 7, "summary", "bytes"), 0),
        (("commands", 8, "summary", "runs"), 4),
        (("commands", 8, "summary", "views"), 14),
        (("commands", 9, "summary", "runs"), 4),
        (("commands", 9, "summary", "views"), 14),
        (("commands", 9, "summary", "source_sha256"), "c" * 64),
        (("commands", 10, "summary", "total"), 0),
        (("commands", 10, "summary", "passed"), 7),
        (("commands", 10, "summary", "failed"), 1),
        (("commands", 10, "summary", "skipped"), 1),
        (("commands", 10, "summary", "inconclusive"), 1),
        (("commands", 12, "summary", "candidates"), 4),
        (("commands", 12, "summary", "templates"), 2),
        (("artifacts", 1, "bytes"), 127),
        (("artifacts", 1, "sha256"), "d" * 64),
    ],
    ids=[
        "codex-passed",
        "codex-authenticated",
        "codex-image",
        "codex-skill",
        "codex-concurrency-smoke",
        "codex-canary",
        "codex-cli-version",
        "codex-server-version",
        "codex-concurrency",
        "behavior-requested",
        "behavior-completed",
        "behavior-degraded-range",
        "behavior-degraded-component-match",
        "identity-fixture-bytes-positive",
        "identity-runs",
        "identity-views",
        "precheck-runs",
        "precheck-views",
        "precheck-source",
        "unity-total-positive",
        "unity-passed-total",
        "unity-failed-zero",
        "unity-skipped-zero",
        "unity-inconclusive-zero",
        "review-candidates",
        "review-templates",
        "fixture-source-bytes",
        "fixture-source-sha",
    ],
)
def test_complete_manifest_rejects_inexact_command_summary_semantics(
    path: tuple[str | int, ...], replacement: object
) -> None:
    manifest = _complete_manifest()
    _set_nested(manifest, path, replacement)

    with pytest.raises(EvidenceError):
        validate_manifest(manifest)


def test_complete_manifest_rejects_changed_identity_precheck_gate() -> None:
    manifest = _complete_manifest()
    manifest["commands"][9]["summary"]["gate1"] = "evaluated"  # type: ignore[index]

    with pytest.raises(EvidenceError):
        validate_manifest(manifest)


@pytest.mark.parametrize(
    "case",
    [
        "behavior-missing",
        "behavior-wrong-kind",
        "identity-missing",
        "identity-wrong-kind",
        "unity-missing",
        "unity-wrong-kind",
        "unity-paths-not-distinct",
    ],
)
def test_complete_manifest_requires_component_artifact_links(case: str) -> None:
    manifest = _complete_manifest()
    artifacts = manifest["artifacts"]
    assert isinstance(artifacts, list)
    if case == "behavior-missing":
        artifacts.pop(0)
    elif case == "behavior-wrong-kind":
        artifacts[0]["kind"] = "compatibility_summary"
    elif case == "identity-missing":
        artifacts.pop(1)
    elif case == "identity-wrong-kind":
        artifacts[1]["kind"] = "identity_view"
    elif case == "unity-missing":
        artifacts.pop(3)
    elif case == "unity-wrong-kind":
        artifacts[3]["kind"] = "redacted_failure_tail"
    else:
        manifest["unity"]["playmode_artifact"] = "unity/editmode.xml"  # type: ignore[index]

    with pytest.raises(EvidenceError, match="artifact"):
        validate_manifest(manifest)


def _git_repository(path: Path) -> tuple[Path, str]:
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(
        ["git", "-C", str(path), "config", "user.email", "test@example.invalid"], check=True
    )
    subprocess.run(["git", "-C", str(path), "config", "user.name", "P0 Test"], check=True)
    (path / ".gitignore").write_text("Library/\n", encoding="utf-8")
    (path / "tracked.txt").write_text("clean\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "initial"], check=True)
    head = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return path, head


@pytest.mark.asyncio
async def test_run_recorded_command_records_exact_process_and_merges_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    records: list[CommandRecord] = []
    monkeypatch.setenv("P0_INHERITED_MARKER", "inherited")

    def parse(stdout: bytes, stderr: bytes) -> DependencySyncSummary:
        assert stdout == b"inherited:override\n"
        assert stderr == b""
        return DependencySyncSummary(kind="dependency_sync", passed=True)

    argv = (
        sys.executable,
        "-c",
        "import os; print(os.environ['P0_INHERITED_MARKER'] + ':' + os.environ['P0_OVERRIDE'])",
    )
    record = await run_recorded_command(
        "sync",
        argv,
        repository_root=repository,
        session_dir=session,
        parser=parse,
        records=records,
        expected_head=head,
        env_overrides={"P0_OVERRIDE": "override"},
        timeout_seconds=5,
    )

    assert record is records[0]
    assert record.argv == argv
    assert record.exit_code == 0
    assert record.status == "passed"
    assert record.started_at_utc.endswith("Z")
    assert record.ended_at_utc.endswith("Z")
    assert not list(session.rglob("*.spool"))


@pytest.mark.asyncio
async def test_run_recorded_command_verifies_started_process_before_waiting(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    verified_pids: list[int] = []

    async def verify_process(pid: int) -> None:
        assert pid > 0
        verified_pids.append(pid)

    await run_recorded_command(
        "sync",
        (sys.executable, "-c", "print('ok')"),
        repository_root=repository,
        session_dir=session,
        parser=lambda _stdout, _stderr: DependencySyncSummary(kind="dependency_sync", passed=True),
        records=[],
        expected_head=head,
        process_start_verifier=verify_process,
    )

    assert len(verified_pids) == 1


@pytest.mark.asyncio
async def test_run_recorded_command_fails_closed_when_process_verifier_rejects(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    records: list[CommandRecord] = []

    async def reject_process(_pid: int) -> None:
        raise EvidenceError("unexpected executable")

    with pytest.raises(p0_evidence.UntrustedCommandError) as raised:
        await run_recorded_command(
            "sync",
            (sys.executable, "-c", "import time; time.sleep(5)"),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=records,
            expected_head=head,
            process_start_verifier=reject_process,
        )

    assert raised.value.record.summary == FailureSummary(
        kind="failure",
        category="unsafe_output",
    )


@pytest.mark.asyncio
async def test_run_recorded_command_bounds_inherited_pipe_eof_wait(tmp_path: Path) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    code = (
        "import subprocess,sys;"
        "subprocess.Popen([sys.executable,'-c','import time;time.sleep(2)'],"
        "stdout=sys.stdout,stderr=sys.stderr)"
    )

    with pytest.raises(RecordedCommandError) as raised:
        await asyncio.wait_for(
            run_recorded_command(
                "sync",
                (sys.executable, "-c", code),
                repository_root=repository,
                session_dir=session,
                parser=lambda _stdout, _stderr: DependencySyncSummary(
                    kind="dependency_sync", passed=True
                ),
                records=[],
                expected_head=head,
                timeout_seconds=0.1,
            ),
            timeout=0.75,
        )

    assert raised.value.record.summary == FailureSummary(kind="failure", category="timeout")
    assert list((session / "commands").iterdir()) == []


@pytest.mark.asyncio
async def test_run_recorded_command_rejects_symlinked_session_directory(tmp_path: Path) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    real_session = tmp_path / "real-session"
    real_session.mkdir(mode=0o700)
    linked_session = tmp_path / "linked-session"
    linked_session.symlink_to(real_session, target_is_directory=True)

    with pytest.raises(EvidenceError, match="session"):
        await run_recorded_command(
            "sync",
            (sys.executable, "-c", "raise SystemExit(0)"),
            repository_root=repository,
            session_dir=linked_session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=[],
            expected_head=head,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "overflow"),
    [
        (p0_evidence.MAX_COMMAND_OUTPUT_BYTES - 1, False),
        (p0_evidence.MAX_COMMAND_OUTPUT_BYTES, False),
        (p0_evidence.MAX_COMMAND_OUTPUT_BYTES + 1, True),
    ],
)
async def test_run_recorded_command_bounds_pipe_without_disk_spool(
    tmp_path: Path, size: int, overflow: bool
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    parsed: list[bytes] = []

    def parser(stdout: bytes, stderr: bytes) -> DependencySyncSummary:
        parsed.append(stdout)
        assert stderr == b""
        return DependencySyncSummary(kind="dependency_sync", passed=True)

    run = run_recorded_command(
        "sync",
        (sys.executable, "-c", f"import sys;sys.stdout.buffer.write(b'x'*{size})"),
        repository_root=repository,
        session_dir=session,
        parser=parser,
        records=[],
        expected_head=head,
        timeout_seconds=5,
    )
    if overflow:
        with pytest.raises(RecordedCommandError) as raised:
            await run
        assert type(raised.value) is RecordedCommandError
        assert raised.value.record.summary == FailureSummary(
            kind="failure", category="unsafe_output"
        )
        assert parsed == []
    else:
        await run
        assert parsed == [b"x" * size]
    assert list((session / "commands").iterdir()) == []


@pytest.mark.asyncio
async def test_run_recorded_command_types_command_directory_tamper_as_untrusted(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    moved = session / "commands-moved"
    code = (
        "from pathlib import Path;"
        f"session=Path({str(session)!r});"
        f"(session/'commands').rename(Path({str(moved)!r}));"
        "(session/'commands').mkdir();print('ok')"
    )
    artifacts: list[ArtifactRecord] = []

    with pytest.raises(p0_evidence.UntrustedCommandError) as raised:
        await run_recorded_command(
            "sync",
            (sys.executable, "-c", code),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=[],
            artifacts=artifacts,
            expected_head=head,
            timeout_seconds=5,
            retain_failure_tail=True,
        )

    assert raised.value.record.summary == FailureSummary(kind="failure", category="unsafe_output")
    assert artifacts == []
    assert list((session / "commands").iterdir()) == []


@pytest.mark.asyncio
async def test_run_recorded_command_drains_huge_stdout_and_stderr_without_deadlock(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    size = p0_evidence.MAX_COMMAND_OUTPUT_BYTES * 16
    parsed = False

    def parser(_stdout: bytes, _stderr: bytes) -> DependencySyncSummary:
        nonlocal parsed
        parsed = True
        return DependencySyncSummary(kind="dependency_sync", passed=True)

    with pytest.raises(RecordedCommandError) as raised:
        await run_recorded_command(
            "sync",
            (
                sys.executable,
                "-c",
                (
                    f"import sys;sys.stdout.buffer.write(b'o'*{size});"
                    f"sys.stderr.buffer.write(b'e'*{size})"
                ),
            ),
            repository_root=repository,
            session_dir=session,
            parser=parser,
            records=[],
            expected_head=head,
            timeout_seconds=5,
        )

    assert raised.value.record.summary == FailureSummary(kind="failure", category="unsafe_output")
    assert parsed is False
    assert list((session / "commands").iterdir()) == []


@pytest.mark.asyncio
async def test_run_recorded_command_cancellation_leaves_no_raw_output_file(tmp_path: Path) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    task = asyncio.create_task(
        run_recorded_command(
            "sync",
            (
                sys.executable,
                "-c",
                "import sys,time;sys.stdout.write('secret');sys.stdout.flush();time.sleep(10)",
            ),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=[],
            expected_head=head,
            timeout_seconds=20,
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list((session / "commands").iterdir()) == []


@pytest.mark.asyncio
async def test_run_recorded_command_cancellation_during_descendant_pipe_drain_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    descriptor_count = len(os.listdir("/dev/fd"))
    entered_drain = asyncio.Event()
    real_collect = p0_evidence._collect_pipe_drains

    async def observe_drain(*args: object, **kwargs: object) -> object:
        entered_drain.set()
        return await real_collect(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(p0_evidence, "_collect_pipe_drains", observe_drain)
    code = (
        "import subprocess,sys;"
        "subprocess.Popen([sys.executable,'-c','import time;time.sleep(10)'],"
        "stdout=sys.stdout,stderr=sys.stderr)"
    )
    task = asyncio.create_task(
        run_recorded_command(
            "sync",
            (sys.executable, "-c", code),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=[],
            expected_head=head,
            timeout_seconds=20,
        )
    )
    await asyncio.wait_for(entered_drain.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=0.75)
    await asyncio.sleep(0)

    leaked_drains = [
        pending
        for pending in asyncio.all_tasks()
        if pending is not asyncio.current_task()
        and "_drain_bounded_pipe" in pending.get_coro().__qualname__
    ]
    assert leaked_drains == []
    assert len(os.listdir("/dev/fd")) <= descriptor_count
    assert list((session / "commands").iterdir()) == []


@pytest.mark.asyncio
async def test_run_recorded_command_records_nonzero_before_raising_and_removes_raw_spools(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    records: list[CommandRecord] = []
    artifacts: list[ArtifactRecord] = []
    secret = (
        f"account=test@example.invalid repository={repository} home={Path.home()} prompt=secret"
    )

    with pytest.raises(RecordedCommandError) as raised:
        await run_recorded_command(
            "sync",
            (
                sys.executable,
                "-c",
                f"import sys; sys.stderr.write({secret!r}); raise SystemExit(7)",
            ),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=records,
            artifacts=artifacts,
            expected_head=head,
            retain_failure_tail=True,
            timeout_seconds=5,
        )

    assert raised.value.record is records[0]
    assert records[0].exit_code == 7
    assert records[0].status == "failed"
    assert records[0].summary == FailureSummary(kind="failure", category="nonzero_exit")
    assert len(artifacts) == 1 and artifacts[0].kind == "redacted_failure_tail"
    retained = (session / artifacts[0].path).read_text(encoding="utf-8")
    assert retained == "failure_category=nonzero_exit\n"
    assert secret not in retained
    assert str(repository) not in retained
    assert str(Path.home()) not in retained
    assert not list(session.rglob("*.spool"))


@pytest.mark.asyncio
async def test_run_recorded_command_never_persists_non_utf8_unframed_stream_bytes(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    artifacts: list[ArtifactRecord] = []
    code = (
        "import sys;"
        "sys.stdout.buffer.write(b'\\xffPRIVATE-OUT');"
        "sys.stderr.buffer.write(b'\\x00PRIVATE-ERR');"
        "raise SystemExit(7)"
    )

    with pytest.raises(RecordedCommandError):
        await run_recorded_command(
            "sync",
            (sys.executable, "-c", code),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=[],
            artifacts=artifacts,
            expected_head=head,
            retain_failure_tail=True,
            timeout_seconds=5,
        )

    assert len(artifacts) == 1
    retained = (session / artifacts[0].path).read_bytes()
    assert retained == b"failure_category=nonzero_exit\n"
    assert b"PRIVATE-OUT" not in retained and b"PRIVATE-ERR" not in retained
    assert all(b"PRIVATE" not in path.read_bytes() for path in session.rglob("*") if path.is_file())


@pytest.mark.asyncio
async def test_run_recorded_command_writes_complete_failure_tail_after_short_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    artifacts: list[ArtifactRecord] = []
    expected = b"failure_category=nonzero_exit\n"
    real_write = os.write
    short_writes = 0

    def write_short(descriptor: int, payload: bytes) -> int:
        nonlocal short_writes
        exact = bytes(payload)
        if len(exact) > 1 and expected.endswith(exact):
            short_writes += 1
            exact = exact[: max(1, len(exact) // 2)]
        return real_write(descriptor, exact)

    monkeypatch.setattr(p0_evidence.os, "write", write_short)

    with pytest.raises(RecordedCommandError):
        await run_recorded_command(
            "sync",
            (sys.executable, "-c", "raise SystemExit(7)"),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=[],
            artifacts=artifacts,
            expected_head=head,
            retain_failure_tail=True,
            timeout_seconds=5,
        )

    assert short_writes > 1
    assert len(artifacts) == 1
    assert (session / artifacts[0].path).read_bytes() == expected


@pytest.mark.asyncio
async def test_run_recorded_command_timeout_terminates_child_and_records_timeout(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    marker = tmp_path / "child-finished"
    records: list[CommandRecord] = []

    with pytest.raises(RecordedCommandError) as raised:
        await run_recorded_command(
            "sync",
            (
                sys.executable,
                "-c",
                f"import pathlib,time; time.sleep(1); pathlib.Path({str(marker)!r}).write_text('bad')",
            ),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=records,
            expected_head=head,
            timeout_seconds=0.05,
        )

    assert raised.value.record is records[0]
    assert records[0].status == "timed_out"
    assert records[0].summary == FailureSummary(kind="failure", category="timeout")
    await asyncio.sleep(1.05)
    assert not marker.exists()
    assert not list(session.rglob("*.spool"))


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["tracked", "untracked", "head"])
async def test_run_recorded_command_fails_if_repository_changes(
    tmp_path: Path, change: str
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    records: list[CommandRecord] = []
    if change == "tracked":
        code = "from pathlib import Path; Path('tracked.txt').write_text('changed')"
    elif change == "untracked":
        code = "from pathlib import Path; Path('new.txt').write_text('new')"
    else:
        code = "import subprocess; subprocess.run(['git','commit','--allow-empty','-qm','changed'],check=True)"

    with pytest.raises(RecordedCommandError) as raised:
        await run_recorded_command(
            "sync",
            (sys.executable, "-c", code),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: DependencySyncSummary(
                kind="dependency_sync", passed=True
            ),
            records=records,
            expected_head=head,
            timeout_seconds=5,
        )

    expected = "changed_head" if change == "head" else "dirty_repository"
    assert raised.value.record is records[0]
    assert records[0].summary == FailureSummary(kind="failure", category=expected)


@pytest.mark.asyncio
async def test_run_recorded_command_allows_ignored_unity_cache(tmp_path: Path) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    records: list[CommandRecord] = []

    await run_recorded_command(
        "sync",
        (
            sys.executable,
            "-c",
            "from pathlib import Path; Path('Library').mkdir(); Path('Library/cache').write_text('ok')",
        ),
        repository_root=repository,
        session_dir=session,
        parser=lambda _stdout, _stderr: DependencySyncSummary(kind="dependency_sync", passed=True),
        records=records,
        expected_head=head,
        timeout_seconds=5,
    )

    assert records[0].status == "passed"


@pytest.mark.asyncio
async def test_run_recorded_command_rejects_summary_with_forged_kind_and_extra_fields(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    records: list[CommandRecord] = []

    with pytest.raises(RecordedCommandError) as raised:
        await run_recorded_command(
            "sync",
            (sys.executable, "-c", "raise SystemExit(0)"),
            repository_root=repository,
            session_dir=session,
            parser=lambda _stdout, _stderr: PytestSummary(  # type: ignore[arg-type]
                kind="dependency_sync",
                passed=True,
                tests=999,
            ),
            records=records,
            expected_head=head,
        )

    assert raised.value.record.summary == FailureSummary(kind="failure", category="invalid_summary")
    assert list((session / "commands").iterdir()) == []


def _unity_xml(required: tuple[str, ...], **overrides: str) -> bytes:
    total = str(len(required))
    attributes = {
        "result": "Passed",
        "total": total,
        "passed": total,
        "failed": "0",
        "skipped": "0",
        "inconclusive": "0",
        **overrides,
    }
    root_attributes = " ".join(f'{key}="{value}"' for key, value in attributes.items())
    cases = "".join(
        f'<test-case fullname="PetCompanion.Tests.{name}" result="Passed" />' for name in required
    )
    return f"<test-run {root_attributes}>{cases}</test-run>".encode()


def _nested_unity_xml(required: tuple[str, ...]) -> bytes:
    total = len(required)
    split = 2

    def case(name: str) -> str:
        return f'<test-case fullname="PetCompanion.Tests.{name}" result="Passed" />'

    inner_cases = "".join(case(name) for name in required[:split])
    outer_cases = "".join(case(name) for name in required[split:])
    counts = 'result="Passed" total="{}" passed="{}" failed="0" skipped="0" inconclusive="0"'
    return (
        f"<test-run {counts.format(total, total)}>"
        f'<test-suite name="outer" {counts.format(total, total)}>'
        f'<test-suite name="inner" {counts.format(split, split)}>{inner_cases}</test-suite>'
        f"{outer_cases}</test-suite></test-run>"
    ).encode()


def test_verify_unity_xml_accepts_fresh_exact_nunit_sentinels(tmp_path: Path) -> None:
    result = tmp_path / "editmode.xml"
    not_before_ns = time.time_ns()
    result.write_bytes(_unity_xml(EDITMODE_SENTINELS))

    counts = verify_unity_xml(result, EDITMODE_SENTINELS, not_before_ns=not_before_ns)

    assert counts.total == len(EDITMODE_SENTINELS)
    assert counts.passed == counts.total
    assert counts.failed == counts.skipped == counts.inconclusive == 0


def test_verify_unity_xml_accepts_consistent_nested_suite_counts(tmp_path: Path) -> None:
    result = tmp_path / "editmode.xml"
    result.write_bytes(_nested_unity_xml(EDITMODE_SENTINELS))

    counts = verify_unity_xml(result, EDITMODE_SENTINELS)

    assert counts.total == len(EDITMODE_SENTINELS)


def test_verify_unity_xml_accepts_parameterized_nunit_sentinel_method(tmp_path: Path) -> None:
    result = tmp_path / "editmode.xml"
    parameterized = EDITMODE_SENTINELS[3]
    cases = [
        *(
            f'<test-case fullname="PetCompanion.Tests.{name}" result="Passed" />'
            for name in EDITMODE_SENTINELS
            if name != parameterized
        ),
        *(
            f'<test-case name="{parameterized}(&quot;{argument}&quot;)" '
            'fullname="PetCompanion.Tests.ActionPlanValidatorTests.'
            f'{parameterized}(&quot;{argument}&quot;)" methodname="{parameterized}" '
            'classname="PetCompanion.Tests.ActionPlanValidatorTests" result="Passed" />'
            for argument in ("NaN", "Infinity", "-Infinity")
        ),
    ]
    total = len(cases)
    result.write_text(
        f'<test-run result="Passed" total="{total}" passed="{total}" failed="0" '
        f'skipped="0" inconclusive="0">{"".join(cases)}</test-run>'
    )

    counts = verify_unity_xml(result, EDITMODE_SENTINELS)

    assert counts.total == total


@pytest.mark.parametrize("mutation", ["mismatched-class", "duplicate-parameter"])
def test_verify_unity_xml_rejects_ambiguous_parameterized_sentinel_metadata(
    tmp_path: Path, mutation: str
) -> None:
    result = tmp_path / "editmode.xml"
    sentinel = EDITMODE_SENTINELS[0]
    classname = "PetCompanion.Tests.ActionPlanValidatorTests"
    fullname = f"{classname}.{sentinel}(&quot;one&quot;)"
    if mutation == "mismatched-class":
        fullname = f"Other.Tests.{sentinel}(&quot;one&quot;)"
    cases = [
        (
            f'<test-case name="{sentinel}(&quot;one&quot;)" fullname="{fullname}" '
            f'methodname="{sentinel}" classname="{classname}" result="Passed" />'
        )
    ]
    if mutation == "duplicate-parameter":
        cases.append(cases[0])
    cases.extend(
        f'<test-case fullname="PetCompanion.Tests.{name}" result="Passed" />'
        for name in EDITMODE_SENTINELS[1:]
    )
    total = len(cases)
    result.write_text(
        f'<test-run result="Passed" total="{total}" passed="{total}" failed="0" '
        f'skipped="0" inconclusive="0">{"".join(cases)}</test-run>'
    )

    with pytest.raises(EvidenceError, match="metadata|sentinel"):
        verify_unity_xml(result, EDITMODE_SENTINELS)


@pytest.mark.parametrize(
    ("mutation", "match"),
    [
        ("stale", "stale"),
        ("duplicate", "exactly once"),
        ("zero", "nonempty"),
        ("skipped", "clean pass"),
        ("inconclusive", "clean pass"),
        ("malformed", "count"),
        ("failed-child", "child"),
        ("failed-suite", "child"),
        ("malformed-xml", "malformed"),
    ],
)
def test_verify_unity_xml_rejects_invalid_or_stale_evidence(
    tmp_path: Path, mutation: str, match: str
) -> None:
    result = tmp_path / "editmode.xml"
    required = EDITMODE_SENTINELS
    xml = _unity_xml(required)
    threshold = time.time_ns()
    if mutation == "duplicate":
        duplicate = f'<test-case fullname="Other.Tests.{required[0]}" result="Passed" />'.encode()
        xml = xml.replace(b"</test-run>", duplicate + b"</test-run>")
    elif mutation == "zero":
        xml = b'<test-run result="Passed" total="0" passed="0" failed="0" skipped="0" inconclusive="0" />'
    elif mutation == "skipped":
        xml = _unity_xml(required, passed=str(len(required) - 1), skipped="1")
    elif mutation == "inconclusive":
        xml = _unity_xml(required, passed=str(len(required) - 1), inconclusive="1")
    elif mutation == "malformed":
        xml = _unity_xml(required, total="1.0")
    elif mutation == "failed-child":
        xml = xml.replace(b'result="Passed" />', b'result="Failed" />', 1)
    elif mutation == "failed-suite":
        xml = xml.replace(
            b">",
            b'><test-suite fullname="PetCompanion.Tests" result="Failed">',
            1,
        ).replace(b"</test-run>", b"</test-suite></test-run>")
    elif mutation == "malformed-xml":
        xml = b"<test-run"
    result.write_bytes(xml)
    if mutation == "stale":
        old = (threshold - 5_000_000_000) / 1_000_000_000
        os.utime(result, (old, old))
    else:
        threshold = result.stat().st_mtime_ns

    with pytest.raises(EvidenceError, match=match):
        verify_unity_xml(
            result, required, not_before_ns=threshold + (1 if mutation == "stale" else 0)
        )


def test_verify_unity_xml_rejects_missing_and_symlinked_results(tmp_path: Path) -> None:
    target = tmp_path / "real.xml"
    target.write_bytes(_unity_xml(PLAYMODE_SENTINELS))
    link = tmp_path / "playmode.xml"
    link.symlink_to(target)

    with pytest.raises(EvidenceError, match="symlink"):
        verify_unity_xml(link, PLAYMODE_SENTINELS)
    with pytest.raises(EvidenceError, match="missing"):
        verify_unity_xml(tmp_path / "missing.xml", PLAYMODE_SENTINELS)


@pytest.mark.parametrize(
    ("mutation", "match"),
    [
        ("malformed", "count"),
        ("negative", "count"),
        ("nonclean", "clean pass"),
        ("count-mismatch", "count"),
    ],
)
def test_verify_unity_xml_rejects_invalid_nested_suite_summaries(
    tmp_path: Path, mutation: str, match: str
) -> None:
    result = tmp_path / "editmode.xml"
    xml = _nested_unity_xml(EDITMODE_SENTINELS)
    if mutation == "malformed":
        xml = xml.replace(b'total="2"', b'total="banana"', 1)
    elif mutation == "negative":
        xml = xml.replace(b'total="2"', b'total="-1"', 1)
    elif mutation == "nonclean":
        xml = xml.replace(
            b'name="inner" result="Passed" total="2" passed="2" failed="0"',
            b'name="inner" result="Passed" total="2" passed="2" failed="1"',
            1,
        )
    else:
        xml = xml.replace(b'total="2"', b'total="3"', 1).replace(b'passed="2"', b'passed="3"', 1)
    result.write_bytes(xml)

    with pytest.raises(EvidenceError, match=match):
        verify_unity_xml(result, EDITMODE_SENTINELS)


@pytest.mark.asyncio
async def test_run_unity_command_preserves_verified_xml_without_creating_log(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    unity_dir = session / "unity"
    unity_dir.mkdir(parents=True, mode=0o700)
    xml_path = unity_dir / "editmode.xml"
    payload = _unity_xml(EDITMODE_SENTINELS)
    code = f"import pathlib; pathlib.Path({str(xml_path)!r}).write_bytes({payload!r})"
    records: list[CommandRecord] = []
    artifacts: list[ArtifactRecord] = []

    result = await run_unity_command(
        "editmode",
        (sys.executable, "-c", code),
        repository_root=repository,
        session_dir=session,
        result_path=xml_path,
        records=records,
        artifacts=artifacts,
        expected_head=head,
        timeout_seconds=5,
    )

    assert result.summary.total == len(EDITMODE_SENTINELS)
    assert artifacts == [record_artifact(session, xml_path, "unity_xml")]
    assert xml_path.read_bytes() == payload
    assert list(session.rglob("*.log")) == []


@pytest.mark.asyncio
async def test_run_unity_command_treats_any_session_log_as_untrusted_without_unlinking(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    unity_dir = session / "unity"
    unity_dir.mkdir(parents=True, mode=0o700)
    xml_path = unity_dir / "editmode.xml"
    log_path = unity_dir / "unexpected.log"
    code = (
        "import pathlib; "
        f"pathlib.Path({str(xml_path)!r}).write_bytes({_unity_xml(EDITMODE_SENTINELS)!r}); "
        f"pathlib.Path({str(log_path)!r}).write_bytes(b'machine-license')"
    )

    with pytest.raises(EvidenceError, match="log"):
        await run_unity_command(
            "editmode",
            (sys.executable, "-c", code),
            repository_root=repository,
            session_dir=session,
            result_path=xml_path,
            records=[],
            artifacts=[],
            expected_head=head,
            timeout_seconds=5,
        )

    assert log_path.read_bytes() == b"machine-license"
    assert xml_path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["invalid-xml", "nonzero-with-xml"])
async def test_run_unity_command_rejects_untrusted_xml_without_deleting_it(
    tmp_path: Path, outcome: str
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    unity_dir = session / "unity"
    unity_dir.mkdir(parents=True, mode=0o700)
    xml_path = unity_dir / "editmode.xml"
    payload = b"<broken"
    exit_code = 3 if outcome == "nonzero-with-xml" else 0
    code = (
        "import pathlib; "
        f"pathlib.Path({str(xml_path)!r}).write_bytes({payload!r}); "
        f"raise SystemExit({exit_code})"
    )

    with pytest.raises(EvidenceError, match="Unity XML"):
        await run_unity_command(
            "editmode",
            (sys.executable, "-c", code),
            repository_root=repository,
            session_dir=session,
            result_path=xml_path,
            records=[],
            artifacts=[],
            expected_head=head,
            timeout_seconds=5,
        )

    assert xml_path.read_bytes() == payload


@pytest.mark.asyncio
async def test_run_unity_command_nonzero_without_xml_is_ordinary_failure(tmp_path: Path) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)

    with pytest.raises(RecordedCommandError) as raised:
        await run_unity_command(
            "editmode",
            (sys.executable, "-c", "raise SystemExit(3)"),
            repository_root=repository,
            session_dir=session,
            result_path=session / "unity/editmode.xml",
            records=[],
            artifacts=[],
            expected_head=head,
            timeout_seconds=5,
        )

    assert raised.value.record.summary == FailureSummary(kind="failure", category="nonzero_exit")


@pytest.mark.asyncio
async def test_run_unity_command_rejects_symlinked_parent_without_unlinking_outside(
    tmp_path: Path,
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    outside = tmp_path / "outside"
    outside.mkdir()
    xml_path = outside / "editmode.xml"
    xml_path.write_bytes(b"outside-xml")
    (session / "unity").symlink_to(outside, target_is_directory=True)
    marker = tmp_path / "launched"

    with pytest.raises(EvidenceError):
        await run_unity_command(
            "editmode",
            (sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"),
            repository_root=repository,
            session_dir=session,
            result_path=session / "unity" / "editmode.xml",
            records=[],
            artifacts=[],
            expected_head=head,
        )

    assert xml_path.read_bytes() == b"outside-xml"
    assert not marker.exists()


@pytest.mark.asyncio
async def test_run_unity_command_cancellation_does_not_unlink_partial_xml(tmp_path: Path) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    unity_dir = session / "unity"
    unity_dir.mkdir(parents=True, mode=0o700)
    xml_path = unity_dir / "editmode.xml"
    code = (
        "import pathlib,time; "
        f"pathlib.Path({str(xml_path)!r}).write_bytes(b'partial-xml'); "
        "time.sleep(10)"
    )
    task = asyncio.create_task(
        run_unity_command(
            "editmode",
            (sys.executable, "-c", code),
            repository_root=repository,
            session_dir=session,
            result_path=xml_path,
            records=[],
            artifacts=[],
            expected_head=head,
            timeout_seconds=20,
        )
    )
    for _ in range(100):
        if xml_path.exists():
            break
        await asyncio.sleep(0.01)
    assert xml_path.exists()

    task.cancel()
    with pytest.raises(p0_evidence.UntrustedEvidenceError, match="partial Unity XML"):
        await task

    assert xml_path.read_bytes() == b"partial-xml"


@pytest.mark.asyncio
async def test_run_unity_command_rejects_public_parent_replacement_after_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, head = _git_repository(tmp_path / "repository")
    session = tmp_path / "session"
    unity_dir = session / "unity"
    unity_dir.mkdir(parents=True, mode=0o700)
    original_dir = session / "unity-original"
    xml_path = unity_dir / "editmode.xml"
    original_xml = _unity_xml(EDITMODE_SENTINELS)
    replacement_xml = _unity_xml((*EDITMODE_SENTINELS, "ReplacementSentinel"))
    code = f"import pathlib; pathlib.Path({str(xml_path)!r}).write_bytes({original_xml!r})"
    records: list[CommandRecord] = []
    artifacts: list[ArtifactRecord] = []
    real_run = p0_evidence.run_recorded_command
    replaced = False

    async def replace_parent_after_validation(*args: object, **kwargs: object) -> CommandRecord:
        nonlocal replaced
        record = await real_run(*args, **kwargs)  # type: ignore[arg-type]
        unity_dir.rename(original_dir)
        unity_dir.mkdir(mode=0o700)
        xml_path.write_bytes(replacement_xml)
        replaced = True
        return record

    monkeypatch.setattr(p0_evidence, "run_recorded_command", replace_parent_after_validation)

    with pytest.raises(EvidenceError, match="binding"):
        await run_unity_command(
            "editmode",
            (sys.executable, "-c", code),
            repository_root=repository,
            session_dir=session,
            result_path=xml_path,
            records=records,
            artifacts=artifacts,
            expected_head=head,
            timeout_seconds=5,
        )

    assert replaced is True
    assert artifacts == []
    assert xml_path.read_bytes() == replacement_xml
    assert (original_dir / "editmode.xml").read_bytes() == original_xml


def test_independent_completed_session_verifier_is_public() -> None:
    assert callable(getattr(p0_evidence, "verify_completed_session", None))
    assert p0_evidence.INCOMPLETE_ENGINEERING_PHASES == frozenset({"failed"})


@pytest.mark.parametrize(
    ("payload", "mode", "maximum", "expected_mode"),
    [(b"too large", 0o400, 1, 0o400), (b"ok", 0o600, 1024, 0o400)],
)
def test_snapshot_registered_bytes_enforces_size_and_mode_parity(
    payload: bytes, mode: int, maximum: int, expected_mode: int
) -> None:
    record = ArtifactRecord(
        "artifact.bin", "test", len(payload), hashlib.sha256(payload).hexdigest()
    )
    token = p0_evidence._SNAPSHOT_BYTES.set({"artifact.bin": (payload, mode)})
    try:
        with pytest.raises(EvidenceError, match="required retained snapshot artifact changed"):
            p0_evidence._registered_bytes(
                -1,
                {"artifact.bin": record},
                "artifact.bin",
                maximum=maximum,
                file_mode=expected_mode,
            )
    finally:
        p0_evidence._SNAPSHOT_BYTES.reset(token)
