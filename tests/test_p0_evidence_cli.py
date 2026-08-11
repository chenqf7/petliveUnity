from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


def _load_wheel_script() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "verify_wheel_install.py"
    spec = importlib.util.spec_from_file_location("verify_wheel_install", path)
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
