import json
import re
from pathlib import Path

PROJECT = (
    Path(__file__).resolve().parents[1]
    / "clients"
    / "unity"
    / "PetCompanion"
)


def test_unity_personal_state_is_ignored() -> None:
    ignore_rules = (PROJECT.parents[2] / ".gitignore").read_text(
        encoding="utf-8"
    ).splitlines()

    assert ".DS_Store" in ignore_rules
    assert "clients/unity/PetCompanion/UserSettings/" in ignore_rules


def test_unity_manifest_enables_web_request_module() -> None:
    path = PROJECT / "Packages" / "manifest.json"

    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["dependencies"]["com.unity.modules.unitywebrequest"] == (
        "1.0.0"
    )


def test_unity_direct_package_versions_match_the_lock_file() -> None:
    packages = PROJECT / "Packages"
    manifest = json.loads(
        (packages / "manifest.json").read_text(encoding="utf-8")
    )
    lock = json.loads(
        (packages / "packages-lock.json").read_text(encoding="utf-8")
    )

    for name, requested_version in manifest["dependencies"].items():
        locked = lock["dependencies"][name]
        assert locked["depth"] == 0
        assert locked["version"] == requested_version


def test_unity_assets_have_complete_unique_meta_files() -> None:
    assets = PROJECT / "Assets"
    expected_meta_files = []

    for path in assets.rglob("*"):
        if path.name.endswith(".meta"):
            continue
        meta_path = path.with_name(f"{path.name}.meta")
        assert meta_path.is_file(), f"missing Unity meta file for {path}"
        expected_meta_files.append(meta_path)

    guids = []
    for meta_path in expected_meta_files:
        match = re.search(
            r"^guid: ([0-9a-f]{32})$",
            meta_path.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        assert match is not None, f"invalid Unity GUID in {meta_path}"
        guids.append(match.group(1))

    assert len(guids) == len(set(guids))


def test_generated_validation_scene_is_retained() -> None:
    scene = PROJECT / "Assets" / "Scenes" / "Validation.unity"

    assert scene.is_file()
    assert scene.with_name("Validation.unity.meta").is_file()
    source = scene.read_text(encoding="utf-8")
    for name in ("Main Camera", "Pet", "Front", "ThreeQuarter", "Side"):
        assert f"m_Name: {name}" in source

    component_names = (
        "ActionRuntime",
        "BackendClient",
        "AutonomousLifeLoop",
        "AvatarView",
        "AvatarActionPresenter",
        "ValidationAvatarPlaceholder",
        "ValidationSceneController",
    )
    runtime = PROJECT / "Assets" / "PetCompanion" / "Runtime"
    for component_name in component_names:
        meta = (runtime / f"{component_name}.cs.meta").read_text(
            encoding="utf-8"
        )
        guid = re.search(r"^guid: ([0-9a-f]{32})$", meta, re.MULTILINE)
        assert guid is not None
        assert source.count(f"guid: {guid.group(1)}") == 1
        assert (
            "m_EditorClassIdentifier: "
            f"PetCompanion.Runtime::PetCompanion.Runtime.{component_name}"
        ) in source

    for renderer_field in ("front", "threeQuarter", "side"):
        references = re.findall(
            rf"^  {renderer_field}: \{{fileID: ([1-9][0-9]*)\}}$",
            source,
            flags=re.MULTILINE,
        )
        assert len(references) == 2
        assert len(set(references)) == 1

    for controller_field in ("runtime", "client", "view"):
        assert re.search(
            rf"^  {controller_field}: \{{fileID: [1-9][0-9]*\}}$",
            source,
            flags=re.MULTILINE,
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


def test_runtime_assembly_does_not_name_a_nonexistent_newtonsoft_asmdef() -> None:
    path = PROJECT / "Assets" / "PetCompanion.Runtime.asmdef"

    assembly = json.loads(path.read_text(encoding="utf-8"))
    assert assembly["references"] == []


def test_test_assemblies_reference_precompiled_dependencies() -> None:
    for mode in ("EditMode", "PlayMode"):
        path = (
            PROJECT
            / "Assets"
            / "Tests"
            / mode
            / f"PetCompanion.{mode}Tests.asmdef"
        )

        assembly = json.loads(path.read_text(encoding="utf-8"))
        assert assembly["references"] == ["PetCompanion.Runtime"]
        assert assembly["overrideReferences"] is True
        assert assembly["precompiledReferences"] == [
            "Newtonsoft.Json.dll",
            "nunit.framework.dll",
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
    compact_source = "".join(source.split())
    assert 'new GameObject("Main Camera")' in source
    assert "AddComponent<Camera>()" in source
    assert 'new GameObject("Pet")' in source
    assert "var runtime = pet.AddComponent<ActionRuntime>();" in source
    assert "var client = pet.AddComponent<BackendClient>();" in source
    assert "AddComponent<AutonomousLifeLoop>()" in source
    assert "var avatarView = pet.AddComponent<AvatarView>();" in source
    for view_name in ("Front", "ThreeQuarter", "Side"):
        assert f'"{view_name}"' in source
    assert "SetParent(pet.transform, false)" in source
    assert "AddComponent<SpriteRenderer>()" in source

    view_configuration = source.index(
        "avatarView.Configure(front, threeQuarter, side);"
    )
    presenter_creation = source.index(
        "pet.AddComponent<AvatarActionPresenter>();"
    )
    assert view_configuration < presenter_creation

    assert (
        "varplaceholder="
        "pet.AddComponent<ValidationAvatarPlaceholder>();"
    ) in compact_source
    assert "placeholder.Configure(front, threeQuarter, side);" in source
    assert (
        "varcontroller="
        "pet.AddComponent<ValidationSceneController>();"
    ) in compact_source
    assert "controller.Configure(runtime, client, avatarView);" in source
    assert "EditorSceneManager.SaveScene(" in source
    assert '"Assets/Scenes/Validation.unity"' in source


def test_backend_client_exposes_direct_runtime_trigger() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "BackendClient.cs"
    )

    source = path.read_text(encoding="utf-8")
    assert "public void Direct(string userInput)" in source
    assert (
        source.count(
            "StartCoroutine(DirectForTest(userInput));"
        )
        == 1
    )


def test_validation_placeholder_declares_owned_runtime_art() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "ValidationAvatarPlaceholder.cs"
    )

    assert path.is_file()
    source = path.read_text(encoding="utf-8")
    assert (
        "public sealed class ValidationAvatarPlaceholder : MonoBehaviour"
        in source
    )
    assert "public void Configure(" in source
    assert "private void Awake()" in source
    assert "new Texture2D(" in source
    assert "Sprite.Create(" in source
    assert "HideFlags.DontSave" in source
    assert "private void OnDestroy()" in source


def test_validation_controller_declares_demo_and_keyboard_controls() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "ValidationSceneController.cs"
    )

    assert path.is_file()
    source = path.read_text(encoding="utf-8")
    for required_component in (
        "typeof(ActionRuntime)",
        "typeof(BackendClient)",
        "typeof(AvatarView)",
    ):
        assert required_component in source
    assert "public void Configure(" in source
    assert "public void PlayDemo()" in source
    assert "public void RequestDirector()" in source
    assert "client.Direct(" in source
    assert '"go to your favorite bed and settle"' in source
    for action in (
        "look_at",
        "walk_to",
        "enter_bed",
        "turn_in_bed",
        "settle",
    ):
        assert f'\\"action\\":\\"{action}\\"' in source
    for key_code in (
        "KeyCode.Alpha1",
        "KeyCode.Alpha2",
        "KeyCode.Alpha3",
        "KeyCode.Space",
        "KeyCode.R",
    ):
        assert key_code in source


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


def test_action_runtime_drives_avatar_and_autonomous_actions() -> None:
    runtime = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "ActionRuntime.cs"
    ).read_text(encoding="utf-8")
    life_loop = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "AutonomousLifeLoop.cs"
    ).read_text(encoding="utf-8")
    presenter_path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "AvatarActionPresenter.cs"
    )
    runtime_tests = (
        PROJECT
        / "Assets"
        / "Tests"
        / "PlayMode"
        / "ActionRuntimeTests.cs"
    ).read_text(encoding="utf-8")

    assert "public event Action<string> ActionChanged;" in runtime
    assert (
        "internal bool LastJsonInputWasRejected { get; private set; }"
        in runtime
    )
    assert "LastInputWasRejected" not in runtime
    assert "public bool LastJsonInputWasRejected" not in runtime
    assert (
        "LastJsonInputWasRejected = playback.IsFallbackOnly;"
        in runtime
    )
    assert (
        "LocalActionPreservesLastJsonRejectionState" in runtime_tests
    )
    assert 'runtime.PlayLocalAction("settle");' in runtime_tests
    assert 'runtime.PlayLocalAction("not-allowed");' in runtime_tests
    assert "internal void PlayLocalAction(string action)" in runtime
    assert "private void SetCurrentAction(string action)" in runtime
    assert runtime.count("CurrentAction =") == 1
    assert "SetCurrentAction(playback.Frames[0].Action);" in runtime
    assert "SetCurrentAction(frame.Action);" in runtime

    assert "[RequireComponent(typeof(ActionRuntime))]" in life_loop
    assert "private ActionRuntime _runtime;" in life_loop
    assert "_runtime = GetComponent<ActionRuntime>();" in life_loop
    playback = life_loop.index(
        "_runtime.PlayLocalAction(selected.Id);"
    )
    notification = life_loop.index(
        "ActionSelected?.Invoke(selected.Id);"
    )
    assert playback < notification

    assert presenter_path.is_file()
    presenter = presenter_path.read_text(encoding="utf-8")
    assert (
        "[RequireComponent(typeof(ActionRuntime), typeof(AvatarView))]"
        in presenter
    )
    assert "_runtime.ActionChanged += Present;" in presenter
    assert "_runtime.ActionChanged -= Present;" in presenter


def test_avatar_presenter_uses_non_throwing_view_transition() -> None:
    view = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "AvatarView.cs"
    ).read_text(encoding="utf-8")
    presenter = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "AvatarActionPresenter.cs"
    ).read_text(encoding="utf-8")

    assert "public bool TryShow(AvatarAngle angle)" in view
    assert "if (!TryShow(angle))" in view
    assert "_view.TryShow(ResolveAngle(action));" in presenter
    assert "_view.Show(ResolveAngle(action));" not in presenter


def test_backend_client_loopback_suite_covers_native_http_boundaries() -> None:
    tests_directory = PROJECT / "Assets" / "Tests" / "PlayMode"
    server_path = tests_directory / "LoopbackHttpTestServer.cs"
    suite_path = tests_directory / "BackendClientLoopbackTests.cs"

    assert server_path.is_file()
    assert suite_path.is_file()

    server = server_path.read_text(encoding="utf-8")
    suite = suite_path.read_text(encoding="utf-8")
    compact_server = "".join(server.split())
    compact_suite = "".join(suite.split())

    assert "new TcpListener(IPAddress.Loopback, 0)" in server
    assert "new Thread(AcceptLoop)" in server
    assert "new Thread(() => HandleClient(client))" in server
    assert "Content-Length" in server
    assert "Transfer-Encoding: chunked" in server
    assert "307 Temporary Redirect" in server
    assert "Disconnect" in server
    assert "Gate" in server
    assert "Requests" in server
    assert "ThrowIfFaulted" in server
    assert "public void Dispose()" in server
    assert ".Join(" in server
    assert "Thread.Sleep" not in server
    assert "internal bool AllowsClientDisconnect { get; }" in server
    assert (
        "AllowsClientDisconnect = allowsClientDisconnect;" in server
    )
    assert "requestWasRecorded" not in server
    assert "requestWasRecorded ||" not in server
    assert (
        "response!=null&&response.AllowsClientDisconnect"
        in compact_server
    )
    assert "_shutdown.IsSet" in server

    expected_tests = (
        "ValidChunkedUtf8ResponsePlaysPlan",
        "InvalidAndMalformedResponsesUseOfflineFallback",
        "OversizedDeclaredAndChunkedResponsesUseOfflineFallback",
        "DisconnectAndTimeoutUseOfflineFallback",
        "RedirectDoesNotReachTrapEndpoint",
        "OverlappingRequestsUseLatestResponseAndFinishesFirstCoroutine",
    )
    assert suite.count("[UnityTest]") == len(expected_tests)
    for test_name in expected_tests:
        assert f"public IEnumerator {test_name}()" in suite

    for response_factory in (
        "LoopbackHttpResponse.DeclaredLengthAllowingClientDisconnect(",
        "LoopbackHttpResponse.Chunked(",
        "LoopbackHttpResponse.ChunkedAllowingClientDisconnect(",
        "LoopbackHttpResponse.Disconnect()",
        "LoopbackHttpResponse.Stall()",
        "LoopbackHttpResponse.Redirect(",
        "LoopbackHttpResponse.GateAllowingClientDisconnect(",
    ):
        assert response_factory in compact_suite

    assert 'Is.EqualTo("settle")' in suite
    assert 'Is.EqualTo("idle_observe")' in suite
    assert "oversizedEnvelope.Length" in suite
    assert "Is.LessThan(MaximumResponseBytes)" in suite
    assert "oversizedBytes.Length" in suite
    assert "Is.GreaterThan(MaximumResponseBytes)" in suite
    assert 'request.Path == "/trap"' in suite
    assert "Assert.That(trapRequest, Is.Null)" in suite
    assert "firstFinished, Is.True" in suite
    assert "varfirstFinishedAt=0f;" in compact_suite
    assert (
        "firstFinishedAt=Time.realtimeSinceStartup;"
        in compact_suite
    )
    assert "firstFinishedAt-supersededAt" in compact_suite
    assert (
        "Time.realtimeSinceStartup-supersededAt"
        not in compact_suite
    )
    assert "Time.realtimeSinceStartup" in suite
    assert "Thread.Sleep" not in suite
    assert suite.count("try") >= len(expected_tests)
    assert suite.count("finally") >= len(expected_tests)
