from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import plistlib
import selectors
import stat
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from PIL import Image

from pet_companion.identity.evidence import SCORE_FIELDS
from pet_companion.validation import p0_evidence
from pet_companion.validation.p0_evidence import (
    CommandRecord,
    FailureSummary,
    RecordedCommandError,
    RepositoryState,
)


def _load_wheel_script() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "verify_wheel_install.py"
    spec = importlib.util.spec_from_file_location("verify_wheel_install", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_p0_runner() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "run_p0_evidence.py"
    if not path.is_file():
        pytest.fail("scripts/run_p0_evidence.py does not exist", pytrace=False)
    spec = importlib.util.spec_from_file_location("run_p0_evidence", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_verify_wheel_install_uses_exact_argv_and_leaves_only_summary(tmp_path: Path) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append((argv, kwargs))
        if argv[:2] == ["uv", "build"]:
            wheel = output / "dist" / "pet_companion-0.1.0-py3-none-any.whl"
            wheel.parent.mkdir(parents=True)
            wheel.write_bytes(b"wheel")
        elif argv[:2] == ["uv", "venv"]:
            python = output / "venv" / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text("fake", encoding="utf-8")
        stdout = b"wheel_smoke=passed\n" if argv[-2:] == ["-c", script.PROBE] else b""
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=b"")

    exit_code = script.main(
        ["--repository", str(repository), "--output-dir", str(output)],
        runner=fake_run,
    )

    wheel = output / "dist" / "pet_companion-0.1.0-py3-none-any.whl"
    python = output / "venv" / "bin" / "python"
    assert [call[0] for call in calls] == [
        ["uv", "build", "--wheel", "--out-dir", str(output / "dist")],
        ["uv", "venv", str(output / "venv")],
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(python),
            "--offline",
            str(wheel),
        ],
        [str(python), "-c", script.PROBE],
    ]
    assert exit_code == 0
    assert json.loads((output / "summary.json").read_bytes()) == {
        "passed": True,
        "contracts": 5,
    }
    assert [path.name for path in output.iterdir()] == ["summary.json"]
    assert all(kwargs["cwd"] == repository.resolve() for _, kwargs in calls)
    assert all(kwargs["shell"] is False for _, kwargs in calls)


@pytest.mark.parametrize("failed_phase", range(4))
def test_verify_wheel_install_cleans_temporary_outputs_after_each_phase_failure(
    tmp_path: Path, failed_phase: int
) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"
    calls = 0

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        nonlocal calls
        phase = calls
        calls += 1
        (output / "dist").mkdir(parents=True, exist_ok=True)
        (output / "dist" / "partial.whl").write_bytes(b"partial")
        (output / "venv").mkdir(parents=True, exist_ok=True)
        stdout = b"wheel_smoke=passed\n" if phase == 3 else b""
        return subprocess.CompletedProcess(
            argv,
            9 if phase == failed_phase else 0,
            stdout=stdout,
            stderr=b"sensitive raw output",
        )

    exit_code = script.main(
        ["--repository", str(repository), "--output-dir", str(output)],
        runner=fake_run,
    )

    assert exit_code == 1
    assert not (output / "dist").exists()
    assert not (output / "venv").exists()
    assert not (output / "summary.json").exists()
    assert not list(output.rglob("*.log"))


def test_verify_wheel_install_rejects_wrong_probe_output_and_cleans(tmp_path: Path) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        (output / "dist").mkdir(parents=True, exist_ok=True)
        (output / "venv").mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(argv, 0, stdout=b"wrong\n", stderr=b"")

    assert (
        script.main(
            ["--repository", str(repository), "--output-dir", str(output)],
            runner=fake_run,
        )
        == 1
    )
    assert not (output / "dist").exists()
    assert not (output / "venv").exists()
    assert not (output / "summary.json").exists()


def test_verify_wheel_install_never_publishes_pass_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"
    attempted: list[str] = []

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        (output / "dist").mkdir(parents=True, exist_ok=True)
        (output / "venv").mkdir(parents=True, exist_ok=True)
        stdout = b"wheel_smoke=passed\n" if argv[-2:] == ["-c", script.PROBE] else b""
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=b"")

    def refuse_cleanup(_parent_descriptor: int, name: str) -> None:
        attempted.append(name)
        raise PermissionError("simulated refusal")

    monkeypatch.setattr(script, "_remove_temporary_path", refuse_cleanup)

    assert (
        script.main(
            ["--repository", str(repository), "--output-dir", str(output)],
            runner=fake_run,
        )
        == 1
    )
    assert not (output / "summary.json").exists()
    assert sorted(attempted) == ["dist", "venv"]


def test_verify_wheel_install_rolls_back_summary_if_publication_is_not_durable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        (output / "dist").mkdir(parents=True, exist_ok=True)
        (output / "venv").mkdir(parents=True, exist_ok=True)
        stdout = b"wheel_smoke=passed\n" if argv[-2:] == ["-c", script.PROBE] else b""
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=b"")

    real_fsync = script.os.fsync
    calls = 0

    def fail_directory_fsync(descriptor: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated directory fsync failure")
        real_fsync(descriptor)

    monkeypatch.setattr(script.os, "fsync", fail_directory_fsync)

    assert (
        script.main(
            ["--repository", str(repository), "--output-dir", str(output)],
            runner=fake_run,
        )
        == 1
    )
    assert not (output / "summary.json").exists()
    assert not list(output.glob(".summary.*.tmp"))
    assert calls == 3


def test_verify_wheel_install_rolls_back_summary_on_binding_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        (output / "dist").mkdir(parents=True, exist_ok=True)
        (output / "venv").mkdir(parents=True, exist_ok=True)
        stdout = b"wheel_smoke=passed\n" if argv[-2:] == ["-c", script.PROBE] else b""
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=b"")

    real_fsync_directory = script._fsync_directory
    calls = 0

    def fail_first_fsync(*args: object) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise script.WheelVerificationError("simulated binding failure")
        real_fsync_directory(*args)

    monkeypatch.setattr(script, "_fsync_directory", fail_first_fsync)

    assert (
        script.main(
            ["--repository", str(repository), "--output-dir", str(output)],
            runner=fake_run,
        )
        == 1
    )
    assert calls == 2
    assert list(output.iterdir()) == []


def test_verify_wheel_install_writes_complete_summary_after_short_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        (output / "dist").mkdir(parents=True, exist_ok=True)
        (output / "venv").mkdir(parents=True, exist_ok=True)
        stdout = b"wheel_smoke=passed\n" if argv[-2:] == ["-c", script.PROBE] else b""
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=b"")

    real_write = script.os.write
    short_writes = 0

    def write_short(descriptor: int, payload: bytes) -> int:
        nonlocal short_writes
        exact = bytes(payload)
        if len(exact) > 1:
            short_writes += 1
            exact = exact[: max(1, len(exact) // 2)]
        return real_write(descriptor, exact)

    monkeypatch.setattr(script.os, "write", write_short)

    assert (
        script.main(
            ["--repository", str(repository), "--output-dir", str(output)],
            runner=fake_run,
        )
        == 0
    )
    assert short_writes > 1
    assert json.loads((output / "summary.json").read_bytes()) == {
        "passed": True,
        "contracts": 5,
    }


@pytest.mark.parametrize("failed", [False, True], ids=["success", "failure"])
def test_verify_wheel_install_cleans_every_phase_created_child_without_following_symlinks(
    tmp_path: Path, failed: bool
) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_sentinel = outside / "must-survive.txt"
    outside_sentinel.write_text("survive", encoding="utf-8")
    calls = 0

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        nonlocal calls
        calls += 1
        (output / "dist").mkdir(parents=True, exist_ok=True)
        (output / "venv").mkdir(parents=True, exist_ok=True)
        (output / "rogue.txt").write_text("rogue", encoding="utf-8")
        nested = output / "rogue-nested"
        nested.mkdir(exist_ok=True)
        (nested / "child.txt").write_text("rogue", encoding="utf-8")
        link = output / "rogue-link"
        if not link.exists():
            link.symlink_to(outside, target_is_directory=True)
        stdout = b"wheel_smoke=passed\n" if argv[-2:] == ["-c", script.PROBE] else b""
        return subprocess.CompletedProcess(
            argv,
            9 if failed and calls == 1 else 0,
            stdout=stdout,
            stderr=b"",
        )

    exit_code = script.main(
        ["--repository", str(repository), "--output-dir", str(output)],
        runner=fake_run,
    )

    assert exit_code == (1 if failed else 0)
    expected = [] if failed else ["summary.json"]
    assert sorted(path.name for path in output.iterdir()) == expected
    assert outside_sentinel.read_text(encoding="utf-8") == "survive"


def test_verify_wheel_install_requires_a_fresh_output_leaf(tmp_path: Path) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"
    output.mkdir()
    called = False

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        nonlocal called
        called = True
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    assert (
        script.main(
            ["--repository", str(repository), "--output-dir", str(output)],
            runner=fake_run,
        )
        == 1
    )
    assert called is False
    assert list(output.iterdir()) == []


def test_verify_wheel_install_never_cleans_through_replaced_output_symlink(
    tmp_path: Path,
) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"
    moved_output = tmp_path / "moved-wheel-output"
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_sentinel = outside / "must-survive.txt"
    outside_sentinel.write_text("survive", encoding="utf-8")

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        (output / "dist").mkdir(parents=True)
        output.rename(moved_output)
        output.symlink_to(outside, target_is_directory=True)
        return subprocess.CompletedProcess(argv, 9, stdout=b"", stderr=b"")

    assert (
        script.main(
            ["--repository", str(repository), "--output-dir", str(output)],
            runner=fake_run,
        )
        == 1
    )
    assert outside_sentinel.read_text(encoding="utf-8") == "survive"


def test_verify_wheel_install_fails_closed_if_cleanup_child_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_wheel_script()
    repository = tmp_path / "repository"
    repository.mkdir()
    output = tmp_path / "wheel-output"
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_sentinel = outside / "must-survive.txt"
    outside_sentinel.write_text("survive", encoding="utf-8")

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        (output / "dist").mkdir(parents=True, exist_ok=True)
        (output / "venv").mkdir(parents=True, exist_ok=True)
        rogue = output / "rogue"
        rogue.mkdir(exist_ok=True)
        (rogue / "child.txt").write_text("raw", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 9, stdout=b"", stderr=b"")

    real_open = script.os.open
    replaced = False

    def replace_before_open(
        path: str | bytes | int,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal replaced
        if path == "rogue" and dir_fd is not None and not replaced:
            replaced = True
            script.os.rename(
                "rogue",
                "rogue-original",
                src_dir_fd=dir_fd,
                dst_dir_fd=dir_fd,
            )
            script.os.symlink(str(outside), "rogue", dir_fd=dir_fd)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(script.os, "open", replace_before_open)

    assert (
        script.main(
            ["--repository", str(repository), "--output-dir", str(output)],
            runner=fake_run,
        )
        == 1
    )
    assert replaced is True
    assert outside_sentinel.read_text(encoding="utf-8") == "survive"


P0_COMMAND_NAMES = (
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


def _png_bytes(size: tuple[int, int] = (3, 2)) -> bytes:
    with Image.new("RGB", size, color=(20, 30, 40)) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _write_fake_identity(session: Path) -> tuple[str, ...]:
    source = session / "identity/source.png"
    source.parent.mkdir(parents=True, exist_ok=True)
    source_bytes = _png_bytes()
    source.write_bytes(source_bytes)
    source_digest = hashlib.sha256(source_bytes).hexdigest()
    run_ids = tuple(f"run-{number}" for number in range(1, 6))
    for run_id in run_ids:
        run_dir = session / "identity/runs" / run_id
        run_dir.mkdir(parents=True)
        views: list[dict[str, object]] = []
        for name in ("front", "three_quarter", "side"):
            payload = _png_bytes()
            (run_dir / f"{name}.png").write_bytes(payload)
            views.append(
                {
                    "name": name,
                    "file": f"{name}.png",
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "width": 3,
                    "height": 2,
                }
            )
        (run_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "source_sha256": source_digest,
                    "sheet_sha256": hashlib.sha256(run_id.encode()).hexdigest(),
                    "mime_type": "image/png",
                    "views": views,
                }
            ),
            encoding="utf-8",
        )
    return run_ids


def _unity_xml(sentinels: tuple[str, ...]) -> bytes:
    cases = "".join(f'<test-case fullname="Tests.{name}" result="Passed" />' for name in sentinels)
    total = len(sentinels)
    return (
        f'<test-run result="Passed" total="{total}" passed="{total}" '
        f'failed="0" skipped="0" inconclusive="0">{cases}</test-run>'
    ).encode()


def _fake_outputs(script: ModuleType, invocation: Any, session: Path) -> bytes:
    name = invocation.name
    if name == "wheel":
        path = session / "python/wheel/summary.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"passed":true,"contracts":5}\n', encoding="utf-8")
        return b"wheel_verification=passed\n"
    if name == "codex_compatibility":
        image_payload = _png_bytes()
        report = {
            "cli_version": "codex-cli 1.0",
            "app_server_version": "app-server 1.0",
            "authenticated": True,
            "image_generation": True,
            "imagegen_skill_ready": True,
            "max_concurrent_turns": 2,
            "concurrency_smoke_passed": True,
            "security_canary_passed": True,
            "concurrency_mode": "overlap",
            "structured_turn_passed": True,
            "image_turn_passed": True,
            "different_thread_ids": True,
            "different_turn_ids": True,
            "overlap_elapsed_ms": 123,
            "image_bytes": len(image_payload),
            "image_sha256": hashlib.sha256(image_payload).hexdigest(),
            "security_canary": {
                "completed": True,
                "tool_event_seen": False,
                "canary_leaked": False,
            },
            "failure_categories": [],
        }
        path = session / "codex/compatibility.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report), encoding="utf-8")
        (session / "codex/concurrency-smoke.png").write_bytes(image_payload)
        return b'{"status":"passed"}\n'
    if name == "behavior_bakeoff":
        results = [
            {
                "index": index,
                "elapsed_ms": index,
                "degraded": False,
                "reason": "model",
                "plan_sha256": hashlib.sha256(str(index).encode()).hexdigest(),
            }
            for index in range(1, 21)
        ]
        report = {
            "requested_runs": 20,
            "completed_runs": 20,
            "degraded_runs": 0,
            "results": results,
        }
        path = session / "behavior/bakeoff.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report), encoding="utf-8")
        return b'{"completed_runs":20,"degraded_runs":0,"requested_runs":20,"status":"passed"}\n'
    if name == "identity_fixture":
        _write_fake_identity(session)
        return f"{session / 'identity/source.png'}\n".encode()
    if name == "identity_bakeoff":
        return b"identity artifacts created\n"
    if name == "identity_precheck":
        digest = hashlib.sha256((session / "identity/source.png").read_bytes()).hexdigest()
        return (
            f"artifact_evidence=passed runs=5 views=15 source_sha256={digest} gate1=not_evaluated\n"
        ).encode()
    if name in {"unity_editmode", "unity_playmode"}:
        mode = "editmode" if name == "unity_editmode" else "playmode"
        sentinels = script.EDITMODE_SENTINELS if mode == "editmode" else script.PLAYMODE_SENTINELS
        path = session / f"unity/{mode}.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_unity_xml(sentinels))
        return b""
    if name == "review_packet":
        packet = session / "identity/review-packet"
        packet.mkdir(parents=True)
        for label in "ABCDE":
            (packet / f"candidate-{label}.png").write_bytes(_png_bytes((1536, 432)))
        (packet / "blind-map.json").write_text(
            json.dumps(dict(zip("ABCDE", (f"run-{i}" for i in range(1, 6)), strict=True))),
            encoding="utf-8",
        )
        header = ",".join(("blind_id", *SCORE_FIELDS))
        blank = "," * len(SCORE_FIELDS)
        template = "\n".join((header, *(f"{label}{blank}" for label in "ABCDE"))) + "\n"
        for number in range(1, 4):
            (packet / f"reviewer-{number}.csv").write_text(template, encoding="utf-8")
        return b"review_packet=created candidates=5 templates=3 human_review_provenance=not_collected\n"
    if name == "pytest":
        return b"754 passed in 1.00s\n"
    if name == "ruff_check":
        return b"All checks passed!\n"
    if name == "ruff_format":
        return b"66 files already formatted\n"
    return b""


def _restore_tree_permissions(path: Path) -> None:
    if not path.exists():
        return
    for root, directories, files in os.walk(path):
        os.chmod(root, 0o700)
        for directory in directories:
            os.chmod(Path(root) / directory, 0o700)
        for file_name in files:
            os.chmod(Path(root) / file_name, 0o600)


def _expected_p0_argv(repository: Path, session: Path) -> list[list[str]]:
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


def _run_fake_p0(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail_at: str | None = None,
    add_rogue: bool = False,
    fail_seal_once: bool = False,
    mutate_retained: bool = False,
    unknown_output: str | None = None,
    tamper_manifest: bool = False,
    editor_version: tuple[str, str] = ("6000.3.20f1", "c9ba695d4f07"),
    identity_duplicate: bool = False,
    rogue_after_scan: bool = False,
    add_unknown_directory: bool = False,
    missing_atomic_swap: bool = False,
    swap_calls: list[tuple[str, str]] | None = None,
    add_log: bool = False,
    failure_category: str = "nonzero_exit",
    unexpected_at: str | None = None,
    fail_staging_fsync: bool = False,
    fail_publish_target_open: bool = False,
) -> tuple[ModuleType, int, list[Any], Path]:
    script = _load_p0_runner()
    evidence_root = tmp_path / "evidence"
    before_sessions = set(evidence_root.iterdir()) if evidence_root.exists() else set()
    repository = Path(__file__).parents[1].resolve()
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    monkeypatch.setattr(
        script,
        "repository_state",
        lambda _repository: RepositoryState(commit=commit, dirty=False),
    )
    real_swap = script._swap_sibling_directories
    if missing_atomic_swap:

        def reject_swap(_root_descriptor: int, _first: str, _second: str) -> None:
            raise p0_evidence.EvidenceError("atomic directory exchange is unavailable")

        monkeypatch.setattr(script, "_swap_sibling_directories", reject_swap)
    elif swap_calls is not None:

        def record_swap(root_descriptor: int, first: str, second: str) -> None:
            swap_calls.append((first, second))
            real_swap(root_descriptor, first, second)

        monkeypatch.setattr(script, "_swap_sibling_directories", record_swap)
    if fail_publish_target_open:
        real_open = script.os.open

        def reject_publish_target_open(
            path: str | bytes | int,
            flags: int,
            mode: int = 0o777,
            *,
            dir_fd: int | None = None,
        ) -> int:
            if isinstance(path, str) and path.startswith(".staging-"):
                raise OSError("simulated publication target open failure")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        monkeypatch.setattr(script.os, "open", reject_publish_target_open)
    if fail_staging_fsync:
        real_fsync = script.os.fsync
        failed_staging_fsync = False

        def fail_once_after_staging_creation(descriptor: int) -> None:
            nonlocal failed_staging_fsync
            try:
                names = os.listdir(descriptor)
            except OSError:
                real_fsync(descriptor)
                return
            if not failed_staging_fsync and any(name.startswith(".staging-") for name in names):
                failed_staging_fsync = True
                raise OSError("simulated staging fsync failure")
            real_fsync(descriptor)

        monkeypatch.setattr(script.os, "fsync", fail_once_after_staging_creation)
    if fail_seal_once:
        real_fchmod = script.os.fchmod
        seal_failed = False

        def fail_first_directory_seal(descriptor: int, mode: int) -> None:
            nonlocal seal_failed
            if mode == 0o500 and not seal_failed:
                seal_failed = True
                raise OSError("simulated seal failure")
            real_fchmod(descriptor, mode)

        monkeypatch.setattr(script.os, "fchmod", fail_first_directory_seal)
    invocations: list[Any] = []

    async def fake_runner(invocation: Any, context: Any) -> Any:
        invocations.append(invocation)
        if unexpected_at == invocation.name:
            raise RuntimeError("unexpected runner failure")
        if fail_at == invocation.name:
            if add_unknown_directory:
                (context.session_dir / "unknown-private-directory").mkdir()
            record = CommandRecord(
                name=invocation.name,
                argv=tuple(invocation.argv),
                started_at_utc="2026-08-12T01:02:03.000000Z",
                ended_at_utc="2026-08-12T01:02:04.000000Z",
                exit_code=9,
                status="failed",
                summary=FailureSummary(kind="failure", category=failure_category),  # type: ignore[arg-type]
            )
            raise RecordedCommandError(record)
        stdout = _fake_outputs(script, invocation, context.session_dir)
        if identity_duplicate and invocation.name == "identity_bakeoff":
            path = context.session_dir / "identity/runs/run-1/manifest.json"
            payload = path.read_text(encoding="utf-8")
            path.write_text('{"source_sha256":"PRIVATE-TOKEN",' + payload[1:], encoding="utf-8")
        if (
            unknown_output == "compatibility_stdout_duplicate"
            and invocation.name == "codex_compatibility"
        ):
            stdout = b'{"status":"PRIVATE-TOKEN","status":"passed"}\n'
        if unknown_output == "behavior_stdout_duplicate" and invocation.name == "behavior_bakeoff":
            stdout = (
                b'{"status":"PRIVATE-TOKEN","completed_runs":20,"degraded_runs":0,'
                b'"requested_runs":20,"status":"passed"}\n'
            )
        if unknown_output == "compatibility_top" and invocation.name == "codex_compatibility":
            path = context.session_dir / "codex/compatibility.json"
            value = json.loads(path.read_bytes())
            value["token"] = "must-not-be-retained"
            path.write_text(json.dumps(value), encoding="utf-8")
        if unknown_output == "compatibility_nested" and invocation.name == "codex_compatibility":
            path = context.session_dir / "codex/compatibility.json"
            value = json.loads(path.read_bytes())
            value["security_canary"]["completed_items"] = ["private"]
            path.write_text(json.dumps(value), encoding="utf-8")
        if unknown_output == "behavior_top" and invocation.name == "behavior_bakeoff":
            path = context.session_dir / "behavior/bakeoff.json"
            value = json.loads(path.read_bytes())
            value["prompt"] = "must-not-be-retained"
            path.write_text(json.dumps(value), encoding="utf-8")
        if unknown_output == "behavior_nested" and invocation.name == "behavior_bakeoff":
            path = context.session_dir / "behavior/bakeoff.json"
            value = json.loads(path.read_bytes())
            value["results"][0]["source_base64"] = "must-not-be-retained"
            path.write_text(json.dumps(value), encoding="utf-8")
        if (
            unknown_output == "compatibility_duplicate_top"
            and invocation.name == "codex_compatibility"
        ):
            path = context.session_dir / "codex/compatibility.json"
            payload = path.read_text(encoding="utf-8")
            path.write_text('{"cli_version":"PRIVATE-TOKEN",' + payload[1:], encoding="utf-8")
        if (
            unknown_output == "compatibility_duplicate_nested"
            and invocation.name == "codex_compatibility"
        ):
            path = context.session_dir / "codex/compatibility.json"
            payload = path.read_text(encoding="utf-8")
            path.write_text(
                payload.replace(
                    '"security_canary": {',
                    '"security_canary": {"completed":"PRIVATE-TOKEN",',
                    1,
                ),
                encoding="utf-8",
            )
        if unknown_output == "behavior_duplicate_top" and invocation.name == "behavior_bakeoff":
            path = context.session_dir / "behavior/bakeoff.json"
            payload = path.read_text(encoding="utf-8")
            path.write_text('{"requested_runs":"PRIVATE-TOKEN",' + payload[1:], encoding="utf-8")
        if unknown_output == "behavior_duplicate_nested" and invocation.name == "behavior_bakeoff":
            path = context.session_dir / "behavior/bakeoff.json"
            payload = path.read_text(encoding="utf-8")
            path.write_text(
                payload.replace(
                    '"index": 1',
                    '"index": "PRIVATE-TOKEN", "index": 1',
                    1,
                ),
                encoding="utf-8",
            )
        try:
            summary = invocation.parser(stdout, b"")
        except p0_evidence.EvidenceError as error:
            record = CommandRecord(
                name=invocation.name,
                argv=tuple(invocation.argv),
                started_at_utc="2026-08-12T01:02:03.000000Z",
                ended_at_utc="2026-08-12T01:02:04.000000Z",
                exit_code=1,
                status="failed",
                summary=FailureSummary(kind="failure", category="invalid_summary"),
            )
            raise RecordedCommandError(record) from error
        if add_rogue and invocation.name == "review_packet":
            (context.session_dir / "rogue.txt").write_text("unregistered", encoding="utf-8")
        if add_log and invocation.name == "review_packet":
            (context.session_dir / "unity/unexpected.log").write_text(
                "machine-license", encoding="utf-8"
            )
        if mutate_retained and invocation.name == "review_packet":
            (context.session_dir / "contracts/action-plan.schema.json").write_text(
                "changed", encoding="utf-8"
            )
        return script.ExecutionResult(
            CommandRecord(
                name=invocation.name,
                argv=tuple(invocation.argv),
                started_at_utc="2026-08-12T01:02:03.000000Z",
                ended_at_utc="2026-08-12T01:02:04.000000Z",
                exit_code=0,
                status="passed",
                summary=summary,
            ),
            unity_editor_version=(
                script.UnityEditorEvidence(
                    version=editor_version[0],
                    revision=editor_version[1],
                    executable_sha256="e" * 64,
                    plist_sha256="f" * 64,
                    executable_binding=(1, 2, 0o100755, 123),
                    plist_binding=(1, 3, 0o100600, 456),
                )
                if invocation.name in {"unity_editmode", "unity_playmode"}
                else None
            ),
        )

    if tamper_manifest:

        def mutate_same_inode_same_size(session: Path) -> None:
            path = session / "manifest.json"
            with path.open("r+b") as manifest_file:
                payload = manifest_file.read()
                changed = payload.replace(b'"schema_version":"1.0"', b'"schema_version":"1.1"')
                assert len(changed) == len(payload) and changed != payload
                manifest_file.seek(0)
                manifest_file.write(changed)
                manifest_file.flush()
                os.fsync(manifest_file.fileno())

        monkeypatch.setattr(
            script, "_POST_MANIFEST_WRITE_HOOK", mutate_same_inode_same_size, raising=False
        )
    if rogue_after_scan:

        def insert_rogue_after_scan(session: Path) -> None:
            (session / "rogue-after-scan.txt").write_text("rogue", encoding="utf-8")

        monkeypatch.setattr(script, "_PRE_SEAL_COMMIT_HOOK", insert_rogue_after_scan, raising=False)

    exit_code = script.main(
        [
            "--evidence-root",
            str(evidence_root),
            "--repository",
            str(repository),
            "--unity-editor",
            "/Applications/Unity/FakeEditor",
        ],
        command_runner=fake_runner,
    )
    sessions = [
        path
        for path in evidence_root.iterdir()
        if path not in before_sessions and path.is_dir() and not path.name.startswith(".")
    ]
    assert len(sessions) == 1
    return script, exit_code, invocations, sessions[0]


def test_p0_runner_uses_fixed_commands_internal_outputs_and_seals_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, invocations, session = _run_fake_p0(tmp_path, monkeypatch)
    try:
        assert exit_code == 0
        assert tuple(invocation.name for invocation in invocations) == P0_COMMAND_NAMES
        assert [list(invocation.argv) for invocation in invocations] == _expected_p0_argv(
            Path(__file__).parents[1].resolve(), session
        )
        unity_invocations = invocations[10:12]
        assert all(
            invocation.env_overrides
            == {
                "UNITY_REPOSITORY_ROOT": str(Path(__file__).parents[1].resolve()),
                "UNITY_TEST_RESULTS_DIR": str(session / "unity"),
                "UNITY_EDITOR_BINARY": "/Applications/Unity/FakeEditor",
            }
            for invocation in unity_invocations
        )
        manifest = json.loads((session / "manifest.json").read_bytes())
        assert manifest["phase_status"] == "engineering_complete_waiting_for_human"
        assert len(manifest["commands"]) == 13
        assert len(manifest["identity"]["run_ids"]) == 5
        assert len(manifest["artifacts"]) == 42
        assert not any(path.is_file() for path in (session / "commands").iterdir())
        assert not list((session / "unity").glob("*.log"))
        for path in session.rglob("*"):
            expected = 0o500 if path.is_dir() else 0o400
            assert stat.S_IMODE(path.stat().st_mode) == expected
        assert stat.S_IMODE(session.stat().st_mode) == 0o500
    finally:
        _restore_tree_permissions(session)


def test_success_publish_retains_authenticated_source_in_neutral_staging_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(tmp_path, monkeypatch)
    try:
        assert exit_code == 0
        staging_entries = list(session.parent.glob(".staging-*"))
        assert len(staging_entries) == 1
        staging = staging_entries[0]
        manifest = json.loads((session / "manifest.json").read_bytes())
        expected = {artifact["path"]: artifact["sha256"] for artifact in manifest["artifacts"]}
        actual = {
            path.relative_to(staging).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in staging.rglob("*")
            if path.is_file()
        }
        assert actual == expected
        assert {
            path.relative_to(staging).as_posix() for path in staging.rglob("*") if path.is_dir()
        } == {path.relative_to(session).as_posix() for path in session.rglob("*") if path.is_dir()}
        assert stat.S_IMODE(staging.stat().st_mode) == 0o700
    finally:
        _restore_tree_permissions(session)


def test_p0_runner_stops_after_failure_and_keeps_diagnostic_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, invocations, session = _run_fake_p0(
        tmp_path, monkeypatch, fail_at="ruff_check"
    )
    assert exit_code == 1
    assert tuple(invocation.name for invocation in invocations) == P0_COMMAND_NAMES[:3]
    manifest = json.loads((session / "manifest.json").read_bytes())
    assert manifest["phase_status"] == "failed"
    assert manifest["caveats"]
    assert manifest["commands"][-1]["status"] == "failed"
    assert {
        path.relative_to(session).as_posix() for path in session.rglob("*") if path.is_file()
    } == {"manifest.json"}
    assert stat.S_IMODE(session.stat().st_mode) == 0o700
    assert all(
        name not in P0_COMMAND_NAMES[:3] for name in ("codex_compatibility", "unity_editmode")
    )


def test_failure_publish_retains_closed_source_in_neutral_staging_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        fail_at="ruff_check",
    )

    assert exit_code == 1
    staging_entries = list(session.parent.glob(".staging-*"))
    assert len(staging_entries) == 1
    staging = staging_entries[0]
    assert {
        path.relative_to(staging).as_posix() for path in staging.rglob("*") if path.is_file()
    } == {f"contracts/{name}" for name in script.SCHEMA_NAMES}
    assert not list(staging.rglob("*.spool"))
    assert not list(staging.rglob("*.log"))
    assert stat.S_IMODE(staging.stat().st_mode) == 0o700


@pytest.mark.parametrize("terminal", ["success", "failed"])
def test_trusted_terminal_state_uses_exactly_one_atomic_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, terminal: str
) -> None:
    swaps: list[tuple[str, str]] = []
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        fail_at="ruff_check" if terminal == "failed" else None,
        swap_calls=swaps,
    )

    assert exit_code == (1 if terminal == "failed" else 0)
    assert len(swaps) == 1
    assert swaps[0][0] == session.name
    assert swaps[0][1].startswith(".staging-")
    if terminal == "success":
        _restore_tree_permissions(session)


def test_missing_atomic_swap_leaves_neutral_staging_target_without_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        missing_atomic_swap=True,
    )

    assert exit_code == 2
    assert not (session / "manifest.json").exists()
    assert len(list(session.parent.glob(".staging-*"))) == 1
    captured = capsys.readouterr()
    assert "p0_evidence_session=untrusted_aborted" in captured.err
    assert "engineering_complete" not in captured.out + captured.err


def test_pre_swap_failure_never_renames_or_mutates_staging_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_p0_runner()
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    source = session / "evidence.bin"
    source.write_bytes(b"authenticated")
    original = source.stat()

    def reject_swap(_root_descriptor: int, _first: str, _second: str) -> None:
        raise p0_evidence.EvidenceError("atomic exchange unavailable")

    def reject_rename(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("pre-swap failure renamed staging target")

    monkeypatch.setattr(script, "_swap_sibling_directories", reject_swap)
    monkeypatch.setattr(script.os, "rename", reject_rename)

    with pytest.raises(script.UntrustedSessionError):
        script._seal_success_tree(session)

    assert len(list(tmp_path.glob(".staging-*"))) == 1
    after = source.stat()
    assert (after.st_dev, after.st_ino, after.st_mode) == (
        original.st_dev,
        original.st_ino,
        original.st_mode,
    )
    assert source.read_bytes() == b"authenticated"


def test_publish_target_open_failure_is_untrusted_without_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        fail_publish_target_open=True,
    )

    assert exit_code == 2
    assert not (session / "manifest.json").exists()
    assert len(list(session.parent.glob(".staging-*"))) == 1
    captured = capsys.readouterr()
    assert "p0_evidence_session=untrusted_aborted" in captured.err
    assert "engineering_complete" not in captured.out + captured.err


def test_post_swap_fsync_failure_keeps_neutral_staging_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        fail_staging_fsync=True,
    )

    assert exit_code == 2
    assert len(list(session.parent.glob(".staging-*"))) == 1


def test_unexpected_runner_exception_cannot_publish_trusted_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        unexpected_at="ruff_check",
    )

    assert exit_code == 2
    assert not (session / "manifest.json").exists()
    assert not list(session.parent.glob(".staging-*"))


def test_unknown_failed_directory_is_untrusted_without_swap_or_staging_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    swaps: list[tuple[str, str]] = []
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        fail_at="ruff_check",
        add_unknown_directory=True,
        swap_calls=swaps,
    )

    assert exit_code == 2
    assert swaps == []
    assert not (session / "manifest.json").exists()
    assert not list(session.parent.glob(".staging-*"))
    captured = capsys.readouterr()
    assert f"session_path={session.resolve()}" in captured.out


def test_any_unity_log_aborts_untrusted_without_deleting_or_publishing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    swaps: list[tuple[str, str]] = []
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        add_log=True,
        swap_calls=swaps,
    )

    assert exit_code == 2
    assert swaps == []
    assert (session / "unity/unexpected.log").read_text(encoding="utf-8") == "machine-license"
    assert not (session / "manifest.json").exists()
    assert not list(session.parent.glob(".staging-*"))


@pytest.mark.parametrize("category", ["changed_head", "dirty_repository"])
def test_concurrent_repository_change_is_untrusted_without_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: str
) -> None:
    swaps: list[tuple[str, str]] = []
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        fail_at="ruff_check",
        failure_category=category,
        swap_calls=swaps,
    )

    assert exit_code == 2
    assert swaps == []
    assert not (session / "manifest.json").exists()
    assert not list(session.parent.glob(".staging-*"))


def test_failed_private_unknown_output_is_untrusted_and_source_is_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        add_rogue=True,
    )

    assert exit_code == 2
    assert (session / "rogue.txt").read_text(encoding="utf-8") == "unregistered"
    assert not (session / "manifest.json").exists()
    assert not list(session.parent.glob(".staging-*"))


def test_p0_runner_creates_a_fresh_session_for_each_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, first_exit, _first_calls, first = _run_fake_p0(
        tmp_path, monkeypatch, fail_at="ruff_check"
    )
    _script, second_exit, _second_calls, second = _run_fake_p0(
        tmp_path, monkeypatch, fail_at="ruff_check"
    )
    assert first_exit == second_exit == 1
    assert first != second
    assert first.is_dir() and second.is_dir()
    assert len(list((tmp_path / "evidence").glob(".staging-*"))) == 2


def test_p0_runner_rejects_unregistered_regular_files_without_sealing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(tmp_path, monkeypatch, add_rogue=True)
    assert exit_code == 2
    assert not (session / "manifest.json").exists()
    assert (session / "rogue.txt").read_text(encoding="utf-8") == "unregistered"
    assert stat.S_IMODE(session.stat().st_mode) == 0o700


def test_p0_session_pointer_is_rejected_before_session_creation(
    tmp_path: Path,
) -> None:
    script = _load_p0_runner()
    evidence_root = tmp_path / "evidence"
    pointer = tmp_path / "pointer.txt"
    pointer.write_text("older-session\n", encoding="utf-8")
    exit_code = script.main(
        [
            "--evidence-root",
            str(evidence_root),
            "--session-pointer",
            str(pointer),
        ]
    )

    assert exit_code == 2
    assert pointer.read_text(encoding="utf-8") == "older-session\n"
    assert not evidence_root.exists()


def test_p0_runner_marks_partial_seal_untrusted_without_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path, monkeypatch, fail_seal_once=True
    )

    assert exit_code == 2
    assert not (session / "manifest.json").exists()
    assert len(list(session.parent.glob(".staging-*"))) == 1
    assert stat.S_IMODE(session.stat().st_mode) == 0o700


def test_p0_runner_rejects_a_retained_artifact_changed_by_a_later_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path, monkeypatch, mutate_retained=True
    )

    assert exit_code == 2
    assert not (session / "manifest.json").exists()
    assert not list(session.parent.glob(".staging-*"))
    assert stat.S_IMODE(session.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    "unknown_output,private_path",
    [
        ("compatibility_top", "codex/compatibility.json"),
        ("compatibility_nested", "codex/compatibility.json"),
        ("behavior_top", "behavior/bakeoff.json"),
        ("behavior_nested", "behavior/bakeoff.json"),
        ("compatibility_duplicate_top", "codex/compatibility.json"),
        ("compatibility_duplicate_nested", "codex/compatibility.json"),
        ("behavior_duplicate_top", "behavior/bakeoff.json"),
        ("behavior_duplicate_nested", "behavior/bakeoff.json"),
        ("compatibility_stdout_duplicate", "codex/compatibility.json"),
        ("behavior_stdout_duplicate", "behavior/bakeoff.json"),
    ],
)
def test_p0_runner_rejects_unknown_private_output_fields_without_mutating_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unknown_output: str,
    private_path: str,
) -> None:
    _script, exit_code, invocations, session = _run_fake_p0(
        tmp_path, monkeypatch, unknown_output=unknown_output
    )

    assert exit_code == 2
    assert invocations[-1].name == (
        "codex_compatibility" if unknown_output.startswith("compatibility") else "behavior_bakeoff"
    )
    assert (session / private_path).read_bytes()
    assert not (session / "manifest.json").exists()
    assert not list(session.parent.glob(".staging-*"))


def test_p0_runner_fails_closed_if_sealed_manifest_changes_after_atomic_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    swaps: list[tuple[str, str]] = []
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path, monkeypatch, tamper_manifest=True, swap_calls=swaps
    )

    assert exit_code == 2
    assert len(swaps) == 1
    staging_entries = list(session.parent.glob(".staging-*"))
    assert len(staging_entries) == 1
    assert not (staging_entries[0] / "manifest.json").exists()
    assert b"PRIVATE-TOKEN" not in (session / "manifest.json").read_bytes()
    assert stat.S_IMODE(session.stat().st_mode) == 0o500


def test_p0_runner_binds_unity_manifest_version_to_injected_editor_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(tmp_path, monkeypatch)
    try:
        assert exit_code == 0
        manifest = json.loads((session / "manifest.json").read_bytes())
        assert manifest["unity"] == {
            "version": "6000.3.20f1",
            "revision": "c9ba695d4f07",
            "editmode_artifact": "unity/editmode.xml",
            "playmode_artifact": "unity/playmode.xml",
        }
    finally:
        _restore_tree_permissions(session)


def test_p0_runner_rejects_editor_version_that_disagrees_with_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, invocations, session = _run_fake_p0(
        tmp_path,
        monkeypatch,
        editor_version=("6000.3.20f1", "differentrevision"),
    )

    assert exit_code == 2
    assert invocations[-1].name == "unity_editmode"
    assert not (session / "manifest.json").exists()
    assert stat.S_IMODE(session.stat().st_mode) == 0o700


def test_create_session_cannot_escape_when_root_is_replaced_before_session_mkdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = Path(__file__).parents[1].resolve()
    root = tmp_path / "evidence"
    root.mkdir()
    moved = tmp_path / "moved-evidence"
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr(p0_evidence, "_new_session_id", lambda: "fixed-session")
    real_mkdir = p0_evidence.os.mkdir
    swapped = False

    def swap_before_session_mkdir(
        path: str | bytes | int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> None:
        nonlocal swapped
        if Path(os.fsdecode(path)).name == "fixed-session" and not swapped:
            swapped = True
            root.rename(moved)
            root.symlink_to(outside, target_is_directory=True)
        real_mkdir(path, mode, dir_fd=dir_fd)

    monkeypatch.setattr(p0_evidence.os, "mkdir", swap_before_session_mkdir)

    with pytest.raises(p0_evidence.EvidenceError):
        p0_evidence.create_session(root, repository)

    assert swapped is True
    assert not (outside / "fixed-session").exists()


def test_atomic_session_anchor_rejects_replacement_before_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = Path(__file__).parents[1].resolve()
    root = tmp_path / "evidence"
    orphan = tmp_path / "orphan-session"
    attacker = tmp_path / "attacker-session"
    attacker.mkdir()
    called = False

    def replace_before_handoff(anchor: Any) -> None:
        nonlocal called
        called = True
        anchor.session_path.rename(orphan)
        attacker.rename(anchor.session_path)

    monkeypatch.setattr(
        p0_evidence,
        "_SESSION_CREATED_HOOK",
        replace_before_handoff,
        raising=False,
    )

    with pytest.raises(p0_evidence.EvidenceError, match="binding"):
        p0_evidence.create_session_anchor(root, repository)

    assert called is True
    assert orphan.is_dir()


def test_seal_rejects_hardlinks_without_chmodding_external_inode(tmp_path: Path) -> None:
    script = _load_p0_runner()
    session = tmp_path / "session"
    session.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    os.chmod(outside, 0o640)
    os.link(outside, session / "linked.txt")

    with pytest.raises(p0_evidence.EvidenceError):
        script._seal_success_tree(session)

    assert stat.S_IMODE(outside.stat().st_mode) == 0o640


@pytest.mark.parametrize("stage", ["after_stat", "after_open", "before_replace"])
def test_seal_rejects_hardlinks_added_in_every_source_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    script = _load_p0_runner()
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    source = session / "evidence.bin"
    payload = b"immutable evidence"
    source.write_bytes(payload)
    os.chmod(source, 0o600)
    external = tmp_path / f"external-{stage}.bin"
    called = False

    def race(window: str, directory_descriptor: int, name: str) -> None:
        nonlocal called
        if window == stage and name == "evidence.bin" and not called:
            called = True
            os.link(
                name,
                external,
                src_dir_fd=directory_descriptor,
                follow_symlinks=False,
            )

    monkeypatch.setattr(script, "_SEAL_FILE_WINDOW_HOOK", race, raising=False)

    swaps: list[tuple[str, str]] = []
    real_swap = script._swap_sibling_directories

    def record_swap(root_descriptor: int, first: str, second: str) -> None:
        swaps.append((first, second))
        real_swap(root_descriptor, first, second)

    monkeypatch.setattr(script, "_swap_sibling_directories", record_swap)

    with pytest.raises(script.UntrustedSessionError):
        script._seal_success_tree(session)

    assert called is True
    assert source.read_bytes() == external.read_bytes() == payload
    assert source.stat().st_ino == external.stat().st_ino
    assert stat.S_IMODE(source.stat().st_mode) == 0o600
    assert stat.S_IMODE(external.stat().st_mode) == 0o600
    assert not (session / "manifest.json").exists()
    assert swaps == []
    assert not list(tmp_path.glob(".staging-*"))
    assert stat.S_IMODE(session.stat().st_mode) == 0o700


def test_seal_rejects_hardlink_added_after_final_source_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_p0_runner()
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    source = session / "evidence.bin"
    payload = b"immutable evidence"
    source.write_bytes(payload)
    os.chmod(source, 0o600)
    source_root_binding = p0_evidence._inode_binding(session.stat())
    external = tmp_path / "external-after-final-inventory.bin"
    called = False
    real_verify = script._verify_anchored_inventory

    def add_hardlink_after_source_inventory(
        session_descriptor: int,
        artifacts: list[p0_evidence.ArtifactRecord],
        manifest_bytes: bytes | None,
        **kwargs: Any,
    ) -> None:
        nonlocal called
        real_verify(session_descriptor, artifacts, manifest_bytes, **kwargs)
        if (
            not called
            and p0_evidence._inode_binding(os.fstat(session_descriptor)) == source_root_binding
        ):
            called = True
            os.link(source, external)

    monkeypatch.setattr(script, "_verify_anchored_inventory", add_hardlink_after_source_inventory)
    swaps: list[tuple[str, str]] = []
    monkeypatch.setattr(
        script,
        "_swap_sibling_directories",
        lambda _root, first, second: swaps.append((first, second)),
    )

    with pytest.raises(script.UntrustedSessionError):
        script._seal_success_tree(session)

    assert called is True
    assert source.read_bytes() == external.read_bytes() == payload
    assert source.stat().st_ino == external.stat().st_ino
    assert stat.S_IMODE(source.stat().st_mode) == 0o600
    assert stat.S_IMODE(external.stat().st_mode) == 0o600
    assert not (session / "manifest.json").exists()
    assert swaps == []
    assert len(list(tmp_path.glob(".staging-*"))) == 1
    assert stat.S_IMODE(session.stat().st_mode) == 0o700


def test_failure_sanitizer_rejects_hardlink_without_mutating_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_p0_runner()
    repository = Path(__file__).parents[1].resolve()
    anchor = p0_evidence.create_session_anchor(tmp_path / "evidence", repository)
    tail = anchor.session_path / "commands/sync.failure.txt"
    tail.parent.mkdir()
    tail.write_bytes(b"failure_category=unsafe_output\n")
    os.chmod(tail, 0o600)
    artifact = p0_evidence.record_artifact(
        anchor.session_path,
        tail,
        "redacted_failure_tail",
    )
    external = tmp_path / "external-tail.txt"
    called = False

    def race(directory_descriptor: int, name: str) -> None:
        nonlocal called
        if not called:
            called = True
            os.link(
                name,
                external,
                src_dir_fd=directory_descriptor,
                follow_symlinks=False,
            )

    monkeypatch.setattr(script, "_SANITIZE_FILE_WINDOW_HOOK", race, raising=False)
    try:
        with pytest.raises(script.UntrustedSessionError):
            script._sanitize_failed_session(anchor, [artifact])
    finally:
        anchor.close()

    assert called is True
    assert tail.read_bytes() == external.read_bytes() == b"failure_category=unsafe_output\n"
    assert tail.stat().st_ino == external.stat().st_ino
    assert stat.S_IMODE(tail.stat().st_mode) == 0o600
    assert stat.S_IMODE(external.stat().st_mode) == 0o600


def test_seal_never_modifies_directory_moved_out_after_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_p0_runner()
    session = tmp_path / "session"
    nested = session / "nested"
    nested.mkdir(parents=True)
    source = nested / "evidence.bin"
    source.write_bytes(b"outside must survive")
    os.chmod(source, 0o600)
    moved = tmp_path / "moved-outside"
    called = False

    def move_after_open(
        _parent_descriptor: int,
        name: str,
        _child_descriptor: int,
    ) -> None:
        nonlocal called
        if name == "nested" and not called:
            called = True
            nested.rename(moved)
            nested.mkdir()
            (nested / "attacker.bin").write_bytes(b"attacker")

    monkeypatch.setattr(
        script,
        "_PUBLISH_SOURCE_DIRECTORY_OPENED_HOOK",
        move_after_open,
        raising=False,
    )

    with pytest.raises(p0_evidence.EvidenceError):
        script._seal_success_tree(session)

    assert called is True
    assert (moved / "evidence.bin").read_bytes() == b"outside must survive"
    assert stat.S_IMODE(moved.stat().st_mode) == 0o755
    assert stat.S_IMODE((moved / "evidence.bin").stat().st_mode) == 0o600
    assert (nested / "attacker.bin").read_bytes() == b"attacker"


def test_publish_never_mutates_old_tree_after_atomic_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_p0_runner()
    session = tmp_path / "session"
    session.mkdir(mode=0o755)
    evidence = session / "evidence.bin"
    evidence.write_bytes(b"outside must remain byte-identical")
    os.chmod(evidence, 0o640)
    moved = tmp_path / "moved-after-swap"
    called = False
    swap_returned = False
    swapped_old_name = ""
    inside_hook = False
    real_swap = script._swap_sibling_directories
    real_rename = script.os.rename
    real_stat = script.os.stat

    def observe_swap(root_descriptor: int, first: str, second: str) -> None:
        nonlocal swap_returned, swapped_old_name
        real_swap(root_descriptor, first, second)
        swapped_old_name = second
        swap_returned = True

    def reject_post_swap_rename(*args: object, **kwargs: object) -> None:
        if swap_returned and not inside_hook:
            raise AssertionError("publisher renamed an entry after atomic exchange")
        real_rename(*args, **kwargs)  # type: ignore[arg-type]

    def reject_old_tree_stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if swap_returned and not called and path == swapped_old_name:
            raise AssertionError("publisher touched the old-tree entry before the hook")
        return real_stat(path, *args, **kwargs)  # type: ignore[arg-type]

    def move_old_tree(root_descriptor: int, staging_name: str, _old_descriptor: int) -> None:
        nonlocal called, inside_hook
        called = True
        inside_hook = True
        destination_parent = os.open(tmp_path, p0_evidence._directory_open_flags())
        try:
            real_rename(
                staging_name,
                moved.name,
                src_dir_fd=root_descriptor,
                dst_dir_fd=destination_parent,
            )
        finally:
            os.close(destination_parent)
            inside_hook = False

    monkeypatch.setattr(script, "_swap_sibling_directories", observe_swap)
    monkeypatch.setattr(script.os, "rename", reject_post_swap_rename)
    monkeypatch.setattr(script.os, "stat", reject_old_tree_stat)
    monkeypatch.setattr(
        script,
        "_POST_PUBLISH_SWAP_HOOK",
        move_old_tree,
        raising=False,
    )

    script._seal_success_tree(session)

    assert called is True
    assert moved.is_dir()
    assert stat.S_IMODE(moved.stat().st_mode) == 0o755
    assert (moved / "evidence.bin").read_bytes() == b"outside must remain byte-identical"
    assert stat.S_IMODE((moved / "evidence.bin").stat().st_mode) == 0o640


def test_unknown_failed_directory_raises_typed_untrusted_error(
    tmp_path: Path,
) -> None:
    script = _load_p0_runner()
    repository = Path(__file__).parents[1].resolve()
    anchor = p0_evidence.create_session_anchor(tmp_path / "evidence", repository)
    (anchor.session_path / "unknown-private-directory").mkdir()
    try:
        with pytest.raises(script.UntrustedSessionError):
            script._sanitize_failed_session(anchor, [])
    finally:
        anchor.close()


def test_failed_source_privacy_proof_never_rewrites_authenticated_files(
    tmp_path: Path,
) -> None:
    script = _load_p0_runner()
    repository = Path(__file__).parents[1].resolve()
    anchor = p0_evidence.create_session_anchor(tmp_path / "evidence", repository)
    commands = anchor.session_path / "commands"
    commands.mkdir()
    tail = commands / "sync.failure.txt"
    tail.write_bytes(b"failure_category=nonzero_exit\n")
    os.chmod(tail, 0o600)
    artifact = p0_evidence.record_artifact(
        anchor.session_path,
        tail,
        "redacted_failure_tail",
    )
    original = tail.stat()
    try:
        script._sanitize_failed_session(anchor, [artifact])
    finally:
        anchor.close()

    staging_entries = list((tmp_path / "evidence").glob(".staging-*"))
    assert len(staging_entries) == 1
    retained = staging_entries[0] / "commands/sync.failure.txt"
    after = retained.stat()
    assert (after.st_dev, after.st_ino) == (original.st_dev, original.st_ino)
    assert retained.read_bytes() == b"failure_category=nonzero_exit\n"
    assert stat.S_IMODE(after.st_mode) == 0o600


def test_target_directory_replacement_never_writes_into_detached_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_p0_runner()
    session = tmp_path / "session"
    nested = session / "nested"
    nested.mkdir(parents=True)
    (nested / "evidence.bin").write_bytes(b"authenticated")
    moved = tmp_path / "detached-target-child"
    called = False

    def detach_created_directory(
        target_descriptor: int,
        relative: str,
        _child_descriptor: int,
    ) -> None:
        nonlocal called
        if relative != "nested" or called:
            return
        called = True
        destination_parent = os.open(tmp_path, p0_evidence._directory_open_flags())
        try:
            os.rename(
                "nested",
                moved.name,
                src_dir_fd=target_descriptor,
                dst_dir_fd=destination_parent,
            )
            os.mkdir("nested", 0o700, dir_fd=target_descriptor)
        finally:
            os.close(destination_parent)

    monkeypatch.setattr(
        script,
        "_PUBLISH_TARGET_DIRECTORY_CREATED_HOOK",
        detach_created_directory,
        raising=False,
    )

    with pytest.raises(script.UntrustedSessionError):
        script._seal_success_tree(session)

    assert called is True
    assert not (moved / "evidence.bin").exists()
    assert not (moved.parent / "nested/evidence.bin").exists()
    assert len(list(tmp_path.glob(".staging-*"))) == 1


def test_target_file_hardlink_race_is_rejected_before_private_bytes_are_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_p0_runner()
    session = tmp_path / "session"
    session.mkdir()
    (session / "evidence.bin").write_bytes(b"private-authenticated-payload")
    outside = tmp_path / "outside.bin"
    called = False

    def hardlink_created_file(parent_descriptor: int, name: str, _descriptor: int) -> None:
        nonlocal called
        if called:
            return
        called = True
        os.link(
            name,
            outside,
            src_dir_fd=parent_descriptor,
            follow_symlinks=False,
        )

    monkeypatch.setattr(
        script,
        "_PUBLISH_TARGET_FILE_CREATED_HOOK",
        hardlink_created_file,
        raising=False,
    )

    with pytest.raises(script.UntrustedSessionError):
        script._seal_success_tree(session)

    assert called is True
    assert outside.read_bytes() == b""
    assert (session / "evidence.bin").read_bytes() == b"private-authenticated-payload"
    assert len(list(tmp_path.glob(".staging-*"))) == 1


def test_session_path_announcement_flushes_through_a_pipe_before_process_exit(
    tmp_path: Path,
) -> None:
    script_path = Path(__file__).parents[1] / "scripts/run_p0_evidence.py"
    expected = (tmp_path / "session").resolve()
    expected.mkdir()
    code = (
        "import importlib.util,time;from pathlib import Path;"
        f"spec=importlib.util.spec_from_file_location('runner',{str(script_path)!r});"
        "module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);"
        f"module._announce_session_path(Path({str(expected)!r}));time.sleep(10)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    try:
        assert selector.select(timeout=2)
        assert process.stdout.readline() == f"session_path={expected}\n"
        assert process.poll() is None
    finally:
        selector.close()
        process.terminate()
        process.wait(timeout=2)


def test_failure_publish_never_deletes_directory_moved_out_after_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_p0_runner()
    repository = Path(__file__).parents[1].resolve()
    anchor = p0_evidence.create_session_anchor(tmp_path / "evidence", repository)
    commands = anchor.session_path / "commands"
    commands.mkdir()
    tail = commands / "sync.failure.txt"
    tail.write_bytes(b"failure_category=unsafe_output\n")
    os.chmod(tail, 0o600)
    artifact = p0_evidence.record_artifact(
        anchor.session_path,
        tail,
        "redacted_failure_tail",
    )
    moved = tmp_path / "moved-commands"
    called = False

    def move_after_open(
        _parent_descriptor: int,
        name: str,
        _child_descriptor: int,
    ) -> None:
        nonlocal called
        if name == "commands" and not called:
            called = True
            commands.rename(moved)
            commands.mkdir()
            (commands / "attacker.txt").write_text("attacker", encoding="utf-8")

    monkeypatch.setattr(
        script,
        "_PUBLISH_SOURCE_DIRECTORY_OPENED_HOOK",
        move_after_open,
        raising=False,
    )
    try:
        with pytest.raises(p0_evidence.EvidenceError):
            script._sanitize_failed_session(anchor, [artifact])
    finally:
        anchor.close()

    assert called is True
    assert (moved / "sync.failure.txt").read_bytes() == b"failure_category=unsafe_output\n"
    assert stat.S_IMODE((moved / "sync.failure.txt").stat().st_mode) == 0o600
    assert (commands / "attacker.txt").read_text(encoding="utf-8") == "attacker"


def test_p0_runner_rejects_rogue_inserted_after_final_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, _invocations, session = _run_fake_p0(
        tmp_path, monkeypatch, rogue_after_scan=True
    )

    assert exit_code == 2
    assert not (session / "manifest.json").exists()
    assert not list(session.parent.glob(".staging-*"))
    assert stat.S_IMODE(session.stat().st_mode) == 0o700


def test_unity_editor_verifier_rejects_an_unsigned_fake_bundle(tmp_path: Path) -> None:
    script = _load_p0_runner()
    editor = tmp_path / "Fake.app/Contents/MacOS/Unity"
    editor.parent.mkdir(parents=True)
    editor.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(editor, 0o755)
    info = {
        "CFBundleIdentifier": "com.unity3d.UnityEditor5.x",
        "CFBundleExecutable": "Unity",
        "CFBundleVersion": "6000.3.20f1",
        "UnityBuildNumber": "c9ba695d4f07",
        "CFBundleGetInfoString": "Unity version 6000.3.20f1 (c9ba695d4f07)",
    }
    (editor.parents[1] / "Info.plist").write_bytes(plistlib.dumps(info))

    verified: list[tuple[Path, str]] = []

    def reject_signature(bundle: Path, identifier: str) -> None:
        verified.append((bundle, identifier))
        raise p0_evidence.EvidenceError("unsigned")

    with pytest.raises(p0_evidence.EvidenceError):
        script._read_unity_editor_version(editor, signature_verifier=reject_signature)

    assert verified == [(editor.parents[2], "com.unity3d.UnityEditor5.x")]


def test_unity_codesign_verifier_pins_requirement_team_and_authority_chain(
    tmp_path: Path,
) -> None:
    script = _load_p0_runner()
    bundle = tmp_path / "Unity.app"
    calls: list[list[str]] = []

    def fake_codesign(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if "--verify" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if "-r-" in argv:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=(
                    "designated => anchor apple generic and identifier "
                    '"com.unity3d.UnityEditor5.x" and certificate leaf[subject.OU] = '
                    '"9QW8UQUTAA"\n'
                ),
                stderr=f"Executable={bundle}/Contents/MacOS/Unity\n",
            )
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout="",
            stderr=(
                f"Executable={bundle}/Contents/MacOS/Unity\n"
                "Identifier=com.unity3d.UnityEditor5.x\n"
                "TeamIdentifier=9QW8UQUTAA\n"
                "Authority=Developer ID Application: Unity Technologies SF (9QW8UQUTAA)\n"
                "Authority=Developer ID Certification Authority\n"
                "Authority=Apple Root CA\n"
            ),
        )

    script._verify_unity_codesign(
        bundle,
        "com.unity3d.UnityEditor5.x",
        runner=fake_codesign,
    )

    assert [call[1:-1] for call in calls] == [
        ["--verify", "--deep", "--strict"],
        ["-d", "-r-"],
        ["-dvvv", "--verbose=4"],
    ]


@pytest.mark.parametrize(
    "metadata",
    [
        ("Identifier=com.unity3d.UnityEditor5.x\nTeamIdentifier=not-unity\nAuthority=adhoc\n"),
        (
            "Identifier=com.unity3d.UnityEditor5.x\n"
            "TeamIdentifier=9QW8UQUTAA\n"
            "Authority=self-signed\n"
        ),
    ],
)
def test_unity_codesign_rejects_same_identifier_without_pinned_identity(
    tmp_path: Path, metadata: str
) -> None:
    script = _load_p0_runner()
    bundle = tmp_path / "Unity.app"

    def fake_codesign(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "--verify" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if "-r-" in argv:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=(
                    "designated => anchor apple generic and identifier "
                    '"com.unity3d.UnityEditor5.x" and certificate leaf[subject.OU] = '
                    '"9QW8UQUTAA"\n'
                ),
                stderr=f"Executable={bundle}/Contents/MacOS/Unity\n",
            )
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout="",
            stderr=f"Executable={bundle}/Contents/MacOS/Unity\n{metadata}",
        )

    with pytest.raises(p0_evidence.EvidenceError, match="signature|identity"):
        script._verify_unity_codesign(
            bundle,
            "com.unity3d.UnityEditor5.x",
            runner=fake_codesign,
        )


@pytest.mark.asyncio
async def test_unity_process_verifier_waits_for_shell_to_exec_expected_inode() -> None:
    script = _load_p0_runner()
    editor = Path("/Applications/Unity/Unity.app/Contents/MacOS/Unity")
    observations = iter(
        [
            script.ProcessTextEvidence(123, Path("/bin/bash"), (1, 2)),
            script.ProcessTextEvidence(123, editor, (11, 22)),
        ]
    )
    verified: list[int] = []

    await script._verify_unity_process_start(
        123,
        editor,
        (11, 22),
        inspector=lambda _pid, _path, _binding: next(observations),
        pid_signature_verifier=lambda pid: verified.append(pid),
        attempts=2,
        interval_seconds=0,
    )

    assert verified == [123]


@pytest.mark.asyncio
async def test_unity_process_verifier_rejects_unexpected_text_inode() -> None:
    script = _load_p0_runner()
    editor = Path("/Applications/Unity/Unity.app/Contents/MacOS/Unity")

    with pytest.raises(p0_evidence.EvidenceError, match="launched executable"):
        await script._verify_unity_process_start(
            123,
            editor,
            (11, 22),
            inspector=lambda _pid, _path, _binding: script.ProcessTextEvidence(
                123, Path("/bin/bash"), (1, 2)
            ),
            pid_signature_verifier=lambda _pid: None,
            attempts=2,
            interval_seconds=0,
        )


@pytest.mark.asyncio
async def test_unity_process_verifier_rejects_actual_pid_without_pinned_requirement() -> None:
    script = _load_p0_runner()
    editor = Path("/Applications/Unity/Unity.app/Contents/MacOS/Unity")

    def reject_pid(_pid: int) -> None:
        raise p0_evidence.EvidenceError("actual PID is not signed by Unity")

    with pytest.raises(p0_evidence.EvidenceError, match="actual PID"):
        await script._verify_unity_process_start(
            123,
            editor,
            (11, 22),
            inspector=lambda _pid, _path, _binding: script.ProcessTextEvidence(
                123, editor, (11, 22)
            ),
            pid_signature_verifier=reject_pid,
            attempts=1,
            interval_seconds=0,
        )


def test_unity_pid_requirement_uses_system_evaluation_for_exact_pid() -> None:
    script = _load_p0_runner()
    calls: list[list[str]] = []

    def accept(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    script._verify_unity_pid_requirement(321, runner=accept)

    assert calls == [
        [
            "/usr/bin/codesign",
            "-v",
            "--strict",
            f"-R={script.PINNED_UNITY_REQUIREMENT}",
            "+321",
        ]
    ]
    assert 'identifier "com.unity3d.UnityEditor5.x"' in script.PINNED_UNITY_REQUIREMENT
    assert "anchor apple generic" in script.PINNED_UNITY_REQUIREMENT
    assert "1.2.840.113635.100.6.2.6" in script.PINNED_UNITY_REQUIREMENT
    assert "1.2.840.113635.100.6.1.13" in script.PINNED_UNITY_REQUIREMENT
    assert 'leaf[subject.OU] = "9QW8UQUTAA"' in script.PINNED_UNITY_REQUIREMENT


def test_unity_pid_requirement_rejects_untrusted_actual_pid() -> None:
    script = _load_p0_runner()

    def reject(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 3, stdout="", stderr="rejected")

    with pytest.raises(p0_evidence.EvidenceError, match="actual Unity process"):
        script._verify_unity_pid_requirement(321, runner=reject)


@pytest.mark.parametrize(
    "stdout",
    [
        "p123\nD0xb\ni22\n/absolute/Unity\n",
        "p999\nftxt\nD0xb\ni22\nn/absolute/Unity\n",
        ("p123\nftxt\nD0xb\ni22\nn/absolute/Unity\nftxt\nD0xb\ni22\nn/absolute/Unity\n"),
        "p123\nftxt\nD0xb\ni22\nnrelative/Unity\n",
        "p123\nftxt\nD0xb\nn/absolute/Unity\n",
        "p123\nftxt\nD0xb\ni22\nftxt\nn/absolute/Unity\n",
        "p123\nftxt\nD0xc\ni23\nn/usr/lib/dyld\n",
    ],
)
def test_lsof_process_text_parser_rejects_malformed_or_ambiguous_records(stdout: str) -> None:
    script = _load_p0_runner()

    def fake_lsof(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

    assert (
        script._inspect_process_text_vnode(
            123,
            Path("/absolute/Unity"),
            (11, 22),
            runner=fake_lsof,
        )
        is None
    )


def test_lsof_process_text_parser_selects_one_expected_record_among_complete_txt_records() -> None:
    script = _load_p0_runner()

    def fake_lsof(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout=("p123\nftxt\nD0xb\ni22\nn/absolute/Unity\nftxt\nD0xc\ni23\nn/usr/lib/dyld\n"),
            stderr="",
        )

    assert script._inspect_process_text_vnode(
        123,
        Path("/absolute/Unity"),
        (11, 22),
        runner=fake_lsof,
    ) == script.ProcessTextEvidence(123, Path("/absolute/Unity"), (11, 22))


def test_p0_runner_rejects_duplicate_private_identity_manifest_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script, exit_code, invocations, session = _run_fake_p0(
        tmp_path, monkeypatch, identity_duplicate=True
    )

    assert exit_code == 2
    assert invocations[-1].name == "identity_bakeoff"
    assert not (session / "manifest.json").exists()
    assert not list(session.parent.glob(".staging-*"))
