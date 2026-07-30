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


def test_playmode_assembly_references_newtonsoft_json_directly() -> None:
    path = (
        PROJECT
        / "Assets"
        / "Tests"
        / "PlayMode"
        / "PetCompanion.PlayModeTests.asmdef"
    )

    assembly = json.loads(path.read_text(encoding="utf-8"))
    assert assembly["references"] == [
        "PetCompanion.Runtime",
        "Unity.Newtonsoft.Json",
    ]


def test_validation_scene_generator_declares_required_hierarchy() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Editor"
        / "BuildValidationScene.cs"
    )

    source = path.read_text(encoding="utf-8")
    assert 'new GameObject("Main Camera")' in source
    assert "AddComponent<Camera>()" in source
    assert 'new GameObject("Pet")' in source
    assert "AddComponent<ActionRuntime>()" in source
    assert "AddComponent<BackendClient>()" in source
    assert "AddComponent<AutonomousLifeLoop>()" in source
    for view_name in ("Front", "ThreeQuarter", "Side"):
        assert f'"{view_name}"' in source
    assert "SetParent(pet.transform, false)" in source
    assert "AddComponent<SpriteRenderer>()" in source
    assert "EditorSceneManager.SaveScene(" in source
    assert '"Assets/Scenes/Validation.unity"' in source


def test_backend_client_requires_action_runtime_component() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "BackendClient.cs"
    )

    source = path.read_text(encoding="utf-8")
    assert "[RequireComponent(typeof(ActionRuntime))]" in source


def test_backend_client_disables_http_redirects() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "BackendClient.cs"
    )

    source = path.read_text(encoding="utf-8")
    assert "redirectLimit = 0" in source


def test_backend_client_uses_bounded_download_handler() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "BackendClient.cs"
    )

    source = path.read_text(encoding="utf-8")
    assert "new BoundedDownloadHandler()" in source
    assert "DownloadHandlerBuffer" not in source


def test_runtime_exposes_internals_to_playmode_tests() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "AssemblyInfo.cs"
    )

    source = path.read_text(encoding="utf-8")
    assert (
        '[assembly: InternalsVisibleTo("PetCompanion.PlayModeTests")]'
        in source
    )


def test_avatar_view_owns_exactly_three_angle_renderers() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "AvatarView.cs"
    )

    assert path.is_file()
    source = path.read_text(encoding="utf-8")
    assert "public sealed class AvatarView : MonoBehaviour" in source
    assert source.count("[SerializeField]") == 3
    for field_name in ("front", "threeQuarter", "side"):
        declaration = (
            f"[SerializeField] private SpriteRenderer {field_name};"
        )
        assert declaration in source
    assert "Show(AngleSelector.Select(headingDegrees));" in source
    for assignment in (
        "front.enabled = angle == AvatarAngle.Front;",
        "threeQuarter.enabled = angle == AvatarAngle.ThreeQuarter;",
        "side.enabled = angle == AvatarAngle.Side;",
    ):
        assert assignment in source


def test_avatar_view_reconfiguration_is_atomic() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "AvatarView.cs"
    )

    source = path.read_text(encoding="utf-8")
    assert "private static bool HasDuplicateRenderers(" in source
    for comparison in (
        "ReferenceEquals(frontRenderer, threeQuarterRenderer)",
        "ReferenceEquals(frontRenderer, sideRenderer)",
        "ReferenceEquals(threeQuarterRenderer, sideRenderer)",
    ):
        assert comparison in source
    assert "private void DisableCurrentRenderers()" in source
    for field_name in ("front", "threeQuarter", "side"):
        guarded_assignment = (
            f"if ({field_name} != null)\n"
            "            {\n"
            f"                {field_name}.enabled = false;\n"
            "            }"
        )
        assert guarded_assignment in source

    duplicate_check = source.index("if (HasDuplicateRenderers(")
    unconditional_cleanup = source.index(
        "            DisableCurrentRenderers();\n"
        "            front = frontRenderer;"
    )
    assert duplicate_check < unconditional_cleanup


def test_backend_protocol_checks_size_before_whitespace_scan() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "BackendProtocol.cs"
    )

    source = path.read_text(encoding="utf-8")
    null_check = source.index("responseJson == null")
    empty_check = source.index("responseJson.Length == 0")
    limit_check = source.index(
        "responseJson.Length > MaximumResponseCharacters"
    )
    whitespace_check = source.index(
        "string.IsNullOrWhiteSpace(responseJson)"
    )
    assert null_check < empty_check < whitespace_check
    assert null_check < limit_check < whitespace_check


def test_backend_client_enforces_latest_request_lifecycle() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "BackendClient.cs"
    )

    source = path.read_text(encoding="utf-8")
    assert "RequestGenerationGate" in source
    assert "_generationGate.Begin()" in source
    assert source.count("_generationGate.Invalidate()") >= 3
    assert "request.Abort()" in source
    assert "private void OnDisable()" in source
    assert "private void OnDestroy()" in source
    assert "ReferenceEquals(_activeRequest, request)" in source


def test_backend_client_does_not_swallow_broad_exceptions() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "BackendClient.cs"
    )

    source = path.read_text(encoding="utf-8")
    assert "catch (Exception)" not in source
