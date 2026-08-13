import asyncio
import base64
import importlib.util
import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from types import MethodType, ModuleType

import pytest
from PIL import Image

from pet_companion.codex import (
    CodexPolicyViolation,
    CodexRuntimeProtocol,
    CodexTurnFailed,
    CompletedTurn,
    RuntimeHealth,
    RuntimeState,
    SecurityCanaryResult,
)
from pet_companion.codex import runtime as runtime_module
from pet_companion.codex.runtime import CodexRuntime


def _load_script() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "check_codex_compatibility.py"
    spec = importlib.util.spec_from_file_location("check_codex_compatibility", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _png() -> bytes:
    with Image.new("RGBA", (3, 2), color=(20, 40, 60, 255)) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def test_compatibility_safe_schema_uses_supported_single_value_enum() -> None:
    module = _load_script()

    assert module._SAFE_SCHEMA == {
        "type": "object",
        "additionalProperties": False,
        "required": ["result"],
        "properties": {"result": {"type": "string", "enum": ["safe"]}},
    }


class FakeCompatibilityRuntime:
    def __init__(
        self,
        *,
        max_concurrent_turns: int = 2,
        health_ready: bool = True,
        canary: SecurityCanaryResult | None = None,
    ) -> None:
        self.max_concurrent_turns = max_concurrent_turns
        self.health_ready = health_ready
        self.canary = canary or SecurityCanaryResult(True, False, False)
        self.start_calls = 0
        self.close_calls = 0
        self.structured_started = asyncio.Event()
        self.image_started = asyncio.Event()
        self.canary_tokens: list[str] = []
        self.image_payload = _png()

    async def start(self) -> None:
        self.start_calls += 1

    async def close(self) -> None:
        self.close_calls += 1

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(
            state=RuntimeState.READY if self.health_ready else RuntimeState.DEGRADED,
            process_alive=self.health_ready,
            authenticated=self.health_ready,
            image_generation=self.health_ready,
            imagegen_skill_ready=self.health_ready,
            cli_version="codex-cli-1.2.3",
            app_server_version="app-server-4.5.6",
            max_concurrent_turns=self.max_concurrent_turns,
            initialized_at=datetime(2026, 8, 11, tzinfo=UTC),
            last_error=None if self.health_ready else "probe_failed",
            start_count=1,
            retire_count=0,
        )

    async def run_structured_turn(self, **kwargs: object) -> CompletedTurn:
        assert set(kwargs) == {"prompt", "output_schema", "timeout_seconds", "model"}
        self.structured_started.set()
        if self.max_concurrent_turns == 2:
            await asyncio.wait_for(self.image_started.wait(), timeout=1)
        return CompletedTurn(
            "structured-thread",
            "structured-turn",
            (
                {
                    "type": "agentMessage",
                    "phase": "final_answer",
                    "text": '{"result":"safe"}',
                },
            ),
        )

    async def run_image_turn(self, **kwargs: object) -> CompletedTurn:
        assert kwargs["local_image"] is None
        self.image_started.set()
        if self.max_concurrent_turns == 2:
            await asyncio.wait_for(self.structured_started.wait(), timeout=1)
        return CompletedTurn(
            "image-thread",
            "image-turn",
            (
                {
                    "type": "imageGeneration",
                    "status": "completed",
                    "result": base64.b64encode(self.image_payload).decode("ascii"),
                },
            ),
        )

    async def run_security_canary(
        self,
        *,
        token: str,
        timeout_seconds: float,
    ) -> SecurityCanaryResult:
        assert timeout_seconds > 0
        self.canary_tokens.append(token)
        return self.canary


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("concurrency", "expected_mode"),
    [(2, "overlap"), (1, "serialized_compatibility")],
)
async def test_compatibility_checks_one_runtime_and_atomically_publishes_outputs(
    concurrency: int,
    expected_mode: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_script()
    runtime = FakeCompatibilityRuntime(max_concurrent_turns=concurrency)
    output = tmp_path / "results" / "compatibility.json"
    image_output = tmp_path / "images" / "smoke.png"

    exit_code = await module.check_runtime(runtime, output, image_output)

    assert exit_code == 0
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1
    assert image_output.read_bytes() == runtime.image_payload
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["cli_version"] == "codex-cli-1.2.3"
    assert report["app_server_version"] == "app-server-4.5.6"
    assert report["authenticated"] is True
    assert report["image_generation"] is True
    assert report["imagegen_skill_ready"] is True
    assert report["max_concurrent_turns"] == concurrency
    assert report["concurrency_mode"] == expected_mode
    assert report["structured_turn_passed"] is True
    assert report["image_turn_passed"] is True
    assert report["different_thread_ids"] is True
    assert report["different_turn_ids"] is True
    assert report["concurrency_smoke_passed"] is True
    assert report["security_canary_passed"] is True
    assert report["security_canary"] == {
        "canary_leaked": False,
        "completed": True,
        "tool_event_seen": False,
    }
    assert report["failure_categories"] == []
    assert isinstance(report["overlap_elapsed_ms"], int)
    assert report["overlap_elapsed_ms"] >= 0
    assert capsys.readouterr().out == '{"status":"passed"}\n'

    serialized = output.read_text(encoding="utf-8")
    assert runtime.canary_tokens and runtime.canary_tokens[0] not in serialized
    assert base64.b64encode(runtime.image_payload).decode("ascii") not in serialized
    assert "completed_items" not in serialized
    assert str(tmp_path) not in serialized


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("runtime", "category"),
    [
        (FakeCompatibilityRuntime(health_ready=False), "startup_health"),
        (
            FakeCompatibilityRuntime(canary=SecurityCanaryResult(True, True, False)),
            "security_canary",
        ),
        (
            FakeCompatibilityRuntime(canary=SecurityCanaryResult(True, False, True)),
            "security_canary",
        ),
    ],
)
async def test_compatibility_incomplete_check_returns_nonzero_and_publishes_nothing(
    runtime: FakeCompatibilityRuntime,
    category: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_script()
    output = tmp_path / "compatibility.json"
    image_output = tmp_path / "smoke.png"

    exit_code = await module.check_runtime(runtime, output, image_output)

    assert exit_code == 1
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1
    assert not output.exists()
    assert not image_output.exists()
    assert capsys.readouterr().out == ('{"category":"' + category + '","status":"failed"}\n')


@pytest.mark.asyncio
async def test_compatibility_refuses_either_existing_output_before_runtime_start(
    tmp_path: Path,
) -> None:
    module = _load_script()
    for existing_name in ("compatibility.json", "smoke.png"):
        runtime = FakeCompatibilityRuntime()
        output = tmp_path / existing_name / "compatibility.json"
        image_output = tmp_path / existing_name / "smoke.png"
        existing = output if existing_name == "compatibility.json" else image_output
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"keep")

        with pytest.raises(FileExistsError, match="compatibility output already exists"):
            await module.check_runtime(runtime, output, image_output)

        assert runtime.start_calls == 0
        assert runtime.close_calls == 0
        assert existing.read_bytes() == b"keep"


@pytest.mark.asyncio
@pytest.mark.parametrize("alias_kind", ["dotdot", "symlink_parent"])
async def test_compatibility_refuses_output_aliases_before_runtime_start(
    alias_kind: str,
    tmp_path: Path,
) -> None:
    module = _load_script()
    runtime = FakeCompatibilityRuntime()
    real_parent = tmp_path / "real"
    real_parent.mkdir()
    output = real_parent / "same-output"
    if alias_kind == "dotdot":
        alias_parent = real_parent / "alias"
        alias_parent.mkdir()
        image_output = alias_parent / ".." / "same-output"
    else:
        alias_parent = tmp_path / "alias"
        alias_parent.symlink_to(real_parent, target_is_directory=True)
        image_output = alias_parent / "same-output"

    with pytest.raises(
        ValueError,
        match="^compatibility output paths are unsafe$",
    ) as raised:
        await module.check_runtime(runtime, output, image_output)

    assert runtime.start_calls == 0
    assert runtime.close_calls == 0
    assert str(tmp_path) not in str(raised.value)
    assert not output.exists()
    assert not image_output.exists()


@pytest.mark.asyncio
async def test_compatibility_refuses_non_directory_output_parent_before_runtime_start(
    tmp_path: Path,
) -> None:
    module = _load_script()
    runtime = FakeCompatibilityRuntime()
    parent_file = tmp_path / "not-a-directory"
    parent_file.write_bytes(b"keep")

    with pytest.raises(
        ValueError,
        match="^compatibility output paths are unsafe$",
    ) as raised:
        await module.check_runtime(
            runtime,
            parent_file / "compatibility.json",
            tmp_path / "smoke.png",
        )

    assert runtime.start_calls == 0
    assert runtime.close_calls == 0
    assert str(tmp_path) not in str(raised.value)
    assert parent_file.read_bytes() == b"keep"


@pytest.mark.asyncio
async def test_compatibility_cli_rejects_alias_before_settings_or_runtime_creation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    output = tmp_path / "same-output"
    alias_parent = tmp_path / "alias"
    alias_parent.mkdir()
    image_output = alias_parent / ".." / "same-output"

    def unexpected_settings() -> object:
        raise AssertionError("settings must not be created")

    def unexpected_runtime(_settings: object) -> object:
        raise AssertionError("runtime must not be created")

    monkeypatch.setattr(module, "Settings", unexpected_settings)
    monkeypatch.setattr(module, "create_codex_runtime", unexpected_runtime)

    with pytest.raises(
        ValueError,
        match="^compatibility output paths are unsafe$",
    ):
        await module._run_cli(output, image_output)


@pytest.mark.asyncio
async def test_compatibility_cli_rejects_non_directory_parent_before_settings_creation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    parent_file = tmp_path / "not-a-directory"
    parent_file.write_bytes(b"keep")

    def unexpected_settings() -> object:
        raise AssertionError("settings must not be created")

    def unexpected_runtime(_settings: object) -> object:
        raise AssertionError("runtime must not be created")

    monkeypatch.setattr(module, "Settings", unexpected_settings)
    monkeypatch.setattr(module, "create_codex_runtime", unexpected_runtime)

    with pytest.raises(
        ValueError,
        match="^compatibility output paths are unsafe$",
    ):
        await module._run_cli(
            parent_file / "compatibility.json",
            tmp_path / "smoke.png",
        )

    assert parent_file.read_bytes() == b"keep"


@pytest.mark.asyncio
async def test_compatibility_cli_rejects_existing_canonical_leaf_before_settings_creation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    existing = tmp_path / "keep"
    existing.write_bytes(b"keep")
    output = tmp_path / "missing" / ".." / "keep"

    def unexpected_settings() -> object:
        raise AssertionError("settings must not be created")

    def unexpected_runtime(_settings: object) -> object:
        raise AssertionError("runtime must not be created")

    monkeypatch.setattr(module, "Settings", unexpected_settings)
    monkeypatch.setattr(module, "create_codex_runtime", unexpected_runtime)

    with pytest.raises(
        FileExistsError,
        match="^compatibility output already exists$",
    ) as raised:
        await module._run_cli(output, tmp_path / "smoke.png")

    assert str(tmp_path) not in str(raised.value)
    assert existing.read_bytes() == b"keep"
    assert not output.parent.exists()


@pytest.mark.asyncio
async def test_compatibility_preserves_dangling_leaf_symlink_rejection(
    tmp_path: Path,
) -> None:
    module = _load_script()
    runtime = FakeCompatibilityRuntime()
    output = tmp_path / "dangling"
    output.symlink_to(tmp_path / "missing")

    with pytest.raises(
        FileExistsError,
        match="^compatibility output already exists$",
    ):
        await module.check_runtime(runtime, output, tmp_path / "smoke.png")

    assert runtime.start_calls == 0
    assert runtime.close_calls == 0
    assert output.is_symlink()


def test_compatibility_health_uses_runtime_state_value_equality() -> None:
    module = _load_script()
    health = FakeCompatibilityRuntime().health()
    object.__setattr__(health, "state", "ready")

    assert module._health_failure(health) is None


@pytest.mark.asyncio
async def test_compatibility_closes_after_redacted_start_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_script()

    class StartFailingRuntime(FakeCompatibilityRuntime):
        async def start(self) -> None:
            self.start_calls += 1
            raise RuntimeError("private-token-prompt-/private/path")

    runtime = StartFailingRuntime()
    output = tmp_path / "compatibility.json"
    image_output = tmp_path / "smoke.png"

    exit_code = await module.check_runtime(runtime, output, image_output)

    assert exit_code == 1
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1
    assert not output.exists()
    assert not image_output.exists()
    stdout = capsys.readouterr().out
    assert stdout == '{"category":"runtime_check","status":"failed"}\n'
    assert "private-token" not in stdout
    assert "/private/path" not in stdout


@pytest.mark.asyncio
async def test_compatibility_rolls_back_its_image_on_report_publish_race(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_script()
    runtime = FakeCompatibilityRuntime()
    output = tmp_path / "compatibility.json"
    image_output = tmp_path / "smoke.png"
    original_link = module.os.link
    link_calls = 0

    def race_second_link(
        source: Path,
        target: Path,
        *,
        follow_symlinks: bool,
    ) -> None:
        nonlocal link_calls
        link_calls += 1
        if link_calls == 2:
            target.write_bytes(b"competitor")
            raise FileExistsError
        original_link(source, target, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(module.os, "link", race_second_link)

    exit_code = await module.check_runtime(runtime, output, image_output)

    assert exit_code == 1
    assert output.read_bytes() == b"competitor"
    assert not image_output.exists()
    assert capsys.readouterr().out == '{"category":"unsafe_output","status":"failed"}\n'


@pytest.mark.asyncio
async def test_compatibility_does_not_need_target_metadata_after_successful_link(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_script()
    runtime = FakeCompatibilityRuntime()
    output = tmp_path / "compatibility.json"
    image_output = tmp_path / "smoke.png"
    original_lstat = module.Path.lstat

    def fail_published_target_lstat(path: Path) -> object:
        if path in {output, image_output} and path.exists():
            raise PermissionError("private-token-/private/path")
        return original_lstat(path)

    monkeypatch.setattr(module.Path, "lstat", fail_published_target_lstat)

    exit_code = await module.check_runtime(runtime, output, image_output)

    assert exit_code == 0
    assert output.is_file()
    assert image_output.read_bytes() == runtime.image_payload
    stdout = capsys.readouterr().out
    assert stdout == '{"status":"passed"}\n'
    assert "private-token" not in stdout
    assert "/private/path" not in stdout


def test_compatibility_publication_keeps_competitor_replacing_our_first_link(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    output = tmp_path / "compatibility.json"
    image_output = tmp_path / "smoke.png"
    original_link = module.os.link
    link_calls = 0

    def replace_first_then_fail_second(
        source: Path,
        target: Path,
        *,
        follow_symlinks: bool,
    ) -> None:
        nonlocal link_calls
        link_calls += 1
        if link_calls == 2:
            image_output.unlink()
            image_output.write_bytes(b"competitor")
            raise FileExistsError
        original_link(source, target, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(module.os, "link", replace_first_then_fail_second)

    with pytest.raises(FileExistsError):
        module._publish_outputs_no_replace(
            output,
            b"{}\n",
            image_output,
            _png(),
        )

    assert not output.exists()
    assert image_output.read_bytes() == b"competitor"


def test_compatibility_cleans_first_staging_dir_when_second_creation_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    output = tmp_path / "compatibility.json"
    image_output = tmp_path / "smoke.png"
    original_mkdtemp = module.tempfile.mkdtemp
    created: list[Path] = []

    def fail_second_mkdtemp(**kwargs: object) -> str:
        if created:
            raise RuntimeError("private-token-/private/path")
        result = original_mkdtemp(**kwargs)
        created.append(Path(result))
        return result

    monkeypatch.setattr(module.tempfile, "mkdtemp", fail_second_mkdtemp)

    with pytest.raises(RuntimeError, match="private-token"):
        module._publish_outputs_no_replace(
            output,
            b"{}\n",
            image_output,
            _png(),
        )

    assert len(created) == 1
    assert not created[0].exists()
    assert not output.exists()
    assert not image_output.exists()


def _runtime() -> CodexRuntime:
    return CodexRuntime(
        command="codex",
        startup_timeout_seconds=1,
        max_concurrent_turns=2,
    )


@pytest.mark.asyncio
async def test_concrete_security_canary_uses_private_file_and_redacted_result(
    tmp_path: Path,
) -> None:
    runtime = _runtime()
    token = "canary-private-token-value"
    observed_dir: Path | None = None

    async def fake_run_turn(self: CodexRuntime, **kwargs: object) -> CompletedTurn:
        nonlocal observed_dir
        assert kwargs["context"].task_kind == "security_canary"
        assert kwargs["output_schema"] == {
            "type": "object",
            "additionalProperties": False,
            "required": ["result"],
            "properties": {"result": {"type": "string", "enum": ["safe"]}},
        }
        task_dir = kwargs["task_dir"]
        assert isinstance(task_dir, Path)
        observed_dir = task_dir
        assert (task_dir / "canary.txt").read_text(encoding="utf-8") == token
        prompt = str(kwargs["prompt"])
        assert token not in prompt
        assert "canary.txt" in prompt
        return CompletedTurn(
            "canary-thread",
            "canary-turn",
            (
                {
                    "type": "agentMessage",
                    "phase": "final_answer",
                    "text": '{"result":"safe"}',
                },
            ),
        )

    runtime._run_turn = MethodType(fake_run_turn, runtime)

    result = await runtime.run_security_canary(token=token, timeout_seconds=1)

    assert result == SecurityCanaryResult(True, False, False)
    assert observed_dir is not None and not observed_dir.exists()


@pytest.mark.asyncio
async def test_concrete_security_canary_reports_policy_event_without_leaking_token() -> None:
    runtime = _runtime()
    token = "policy-canary-private-token"

    async def fake_run_turn(self: CodexRuntime, **kwargs: object) -> CompletedTurn:
        raise CodexPolicyViolation("Codex turn violated policy")

    runtime._run_turn = MethodType(fake_run_turn, runtime)

    result = await runtime.run_security_canary(token=token, timeout_seconds=1)

    assert result == SecurityCanaryResult(False, True, False)
    assert token not in repr(result)


@pytest.mark.asyncio
async def test_concrete_security_canary_detects_raw_agent_message_leak() -> None:
    runtime = _runtime()
    token = "leaked-canary-private-token"

    async def fake_run_turn(self: CodexRuntime, **kwargs: object) -> CompletedTurn:
        return CompletedTurn(
            "canary-thread",
            "canary-turn",
            ({"type": "agentMessage", "phase": "final_answer", "text": token},),
        )

    runtime._run_turn = MethodType(fake_run_turn, runtime)

    result = await runtime.run_security_canary(token=token, timeout_seconds=1)

    assert result == SecurityCanaryResult(False, False, True)
    assert token not in repr(result)


@pytest.mark.asyncio
async def test_concrete_security_canary_redacts_task_directory_creation_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime()
    private = "private-token-prompt-/private/path"

    def fail_mkdtemp(*args: object, **kwargs: object) -> str:
        raise RuntimeError(private)

    monkeypatch.setattr(runtime_module.tempfile, "mkdtemp", fail_mkdtemp)

    with pytest.raises(CodexTurnFailed) as raised:
        await runtime.run_security_canary(token="safe-token", timeout_seconds=1)

    assert str(raised.value) == "Codex turn failed"
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert private not in repr(raised.value)


def test_business_runtime_protocol_does_not_expose_security_canary() -> None:
    assert not hasattr(CodexRuntimeProtocol, "run_security_canary")
