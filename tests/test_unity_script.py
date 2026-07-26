import os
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
    environment = os.environ | {"UNITY_EDITOR_BINARY": str(fake_editor)}
    completed = subprocess.run(
        [script_path, "test", "editmode"],
        cwd=tmp_path,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )

    assert completed.stdout.splitlines() == [
        "-batchmode",
        "-nographics",
        "-projectPath",
        "clients/unity/PetCompanion",
        "-runTests",
        "-testPlatform",
        "editmode",
        "-testResults",
        "clients/unity/PetCompanion/TestResults/editmode.xml",
        "-logFile",
        "clients/unity/PetCompanion/TestResults/editmode.log",
    ]
