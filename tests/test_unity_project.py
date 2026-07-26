import json
from pathlib import Path

PROJECT = (
    Path(__file__).resolve().parents[1]
    / "clients"
    / "unity"
    / "PetCompanion"
)


def test_editor_directory_has_nested_editor_only_assembly() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Editor"
        / "PetCompanion.Editor.asmdef"
    )

    assert path.is_file()
    assembly = json.loads(path.read_text(encoding="utf-8"))
    assert assembly["name"] == "PetCompanion.Editor"
    assert assembly["rootNamespace"] == "PetCompanion.EditorTools"
    assert assembly["references"] == ["PetCompanion.Runtime"]
    assert assembly["includePlatforms"] == ["Editor"]
    assert assembly["autoReferenced"] is False
