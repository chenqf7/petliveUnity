import os
import shlex
import subprocess
from pathlib import Path


def test_unity_script_defaults_to_project_editor_version() -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    script = script_path.read_text(encoding="utf-8")

    assert "6000.3.20f1/Unity.app/Contents/MacOS/Unity" in script
    assert "6000.3.7f1" not in script


def test_unity_test_command_waits_for_editmode_results(tmp_path: Path) -> None:
    fake_editor = tmp_path / "fake-unity"
    fake_editor.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n")
    fake_editor.chmod(0o755)

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    environment = os.environ | {
        "UNITY_DRY_RUN": "0",
        "UNITY_EDITOR_BINARY": str(fake_editor),
        "UNITY_REPOSITORY_ROOT": str(tmp_path),
    }
    completed = subprocess.run(
        [script_path, "test", "editmode"],
        cwd=tmp_path,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )

    project_path = tmp_path / "clients" / "unity" / "PetCompanion"
    results_path = project_path / "TestResults"
    assert completed.stdout.splitlines() == [
        "-batchmode",
        "-nographics",
        "-projectPath",
        str(project_path),
        "-runTests",
        "-testPlatform",
        "editmode",
        "-testResults",
        str(results_path / "editmode.xml"),
        "-logFile",
        "-",
    ]
    assert results_path.is_dir()


def test_unity_script_execs_editor_into_the_wrapper_pid(tmp_path: Path) -> None:
    fake_editor = tmp_path / "fake-unity"
    fake_editor.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$$\"\n")
    fake_editor.chmod(0o755)
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    environment = os.environ | {
        "UNITY_DRY_RUN": "0",
        "UNITY_EDITOR_BINARY": str(fake_editor),
        "UNITY_REPOSITORY_ROOT": str(tmp_path),
    }

    process = subprocess.Popen(
        [script_path, "test", "editmode"],
        cwd=tmp_path,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout, stderr = process.communicate(timeout=5)

    assert process.returncode == 0, stderr
    assert int(stdout.strip()) == process.pid


def test_unity_script_rejects_unknown_command(tmp_path: Path) -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    completed = subprocess.run(
        ["bash", script_path, "unknown"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 64
    assert "usage: scripts/unity.sh test <editmode|playmode>" in completed.stderr


def test_unity_script_rejects_extra_arguments(tmp_path: Path) -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    completed = subprocess.run(
        ["bash", script_path, "test", "editmode", "unexpected"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 64
    assert "usage: scripts/unity.sh test <editmode|playmode>" in completed.stderr


def test_unity_script_rejects_unknown_test_platform(tmp_path: Path) -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    completed = subprocess.run(
        ["bash", script_path, "test", "unitmode"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 64
    assert "usage: scripts/unity.sh test <editmode|playmode>" in completed.stderr


def test_unity_script_missing_editor_exits_without_creating_results(
    tmp_path: Path,
) -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    missing_editor = tmp_path / "missing-Unity"
    environment = os.environ | {
        "UNITY_DRY_RUN": "0",
        "UNITY_EDITOR_BINARY": str(missing_editor),
        "UNITY_REPOSITORY_ROOT": str(tmp_path),
    }

    completed = subprocess.run(
        ["bash", script_path, "test", "editmode"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 69
    assert f"Unity editor not found: {missing_editor}" in completed.stderr
    assert not (tmp_path / "clients").exists()


def test_unity_script_dry_run_prints_complete_editmode_command(
    tmp_path: Path,
) -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    missing_editor = tmp_path / "missing editor" / "Unity"
    environment = os.environ | {
        "UNITY_DRY_RUN": "1",
        "UNITY_EDITOR_BINARY": str(missing_editor),
        "UNITY_REPOSITORY_ROOT": str(tmp_path),
    }

    completed = subprocess.run(
        ["bash", script_path, "test", "editmode"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0
    project_path = tmp_path / "clients" / "unity" / "PetCompanion"
    results_path = project_path / "TestResults"
    assert shlex.split(completed.stdout) == [
        str(missing_editor),
        "-batchmode",
        "-nographics",
        "-projectPath",
        str(project_path),
        "-runTests",
        "-testPlatform",
        "editmode",
        "-testResults",
        str(results_path / "editmode.xml"),
        "-logFile",
        "-",
    ]
    assert "-quit" not in completed.stdout
    assert completed.stdout.count("\n") == 1
    assert not (tmp_path / "clients").exists()


def test_unity_script_dry_run_prints_complete_playmode_command(
    tmp_path: Path,
) -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    missing_editor = tmp_path / "missing editor" / "Unity"
    environment = os.environ | {
        "UNITY_DRY_RUN": "1",
        "UNITY_EDITOR_BINARY": str(missing_editor),
        "UNITY_REPOSITORY_ROOT": str(tmp_path),
    }

    completed = subprocess.run(
        ["bash", script_path, "test", "playmode"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0
    command = shlex.split(completed.stdout)
    project_path = tmp_path / "clients" / "unity" / "PetCompanion"
    results_path = project_path / "TestResults"
    assert command[0] == str(missing_editor)
    assert command[command.index("-projectPath") + 1] == str(project_path)
    assert command[command.index("-testPlatform") + 1] == "playmode"
    assert command[command.index("-testResults") + 1] == str(results_path / "playmode.xml")
    assert command[command.index("-logFile") + 1] == "-"
    assert "-quit" not in command
