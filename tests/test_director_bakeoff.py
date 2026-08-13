import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

from pet_companion.codex import CompletedTurn
from pet_companion.contracts import validate_action_plan
from pet_companion.settings import Settings


def _load_script() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "run_director_bakeoff.py"
    spec = importlib.util.spec_from_file_location("run_director_bakeoff", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run_director_bakeoff = _load_script()


def _intent() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "intent_id": "bakeoff-rest",
        "intent": "rest",
        "emotion": "sleepy",
        "intensity": 0.3,
        "target": {"kind": "prop", "id": "favorite_bed"},
        "reason_refs": ["habit:observe_first"],
        "caption_mode": "off",
    }


class FakeRuntime:
    def __init__(self, degraded_runs: int = 0) -> None:
        self.degraded_runs = degraded_runs
        self.start_calls = 0
        self.close_calls = 0
        self.turn_calls = 0
        self.active = 0
        self.max_active = 0
        self.prompts: list[str] = []

    async def start(self) -> None:
        self.start_calls += 1

    async def close(self) -> None:
        self.close_calls += 1

    async def run_structured_turn(self, **kwargs: object) -> CompletedTurn:
        assert self.start_calls == 1
        assert self.close_calls == 0
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.turn_calls += 1
        self.prompts.append(str(kwargs["prompt"]))
        try:
            text = "not-json" if self.turn_calls <= self.degraded_runs else json.dumps(_intent())
            return CompletedTurn(
                f"thread-{self.turn_calls}",
                f"turn-{self.turn_calls}",
                ({"type": "agentMessage", "phase": "final_answer", "text": text},),
            )
        finally:
            self.active -= 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("degraded_runs", "expected_exit"),
    [(0, 0), (1, 0), (2, 0), (3, 1)],
)
async def test_bakeoff_runs_twenty_sequential_validated_turns_and_reports(
    degraded_runs: int,
    expected_exit: int,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = FakeRuntime(degraded_runs)
    output = tmp_path / "results" / "bakeoff.json"
    settings = Settings(_env_file=None)
    validated: list[dict[str, object]] = []

    def validate_and_record(plan: dict[str, object]) -> None:
        validate_action_plan(plan)
        validated.append(plan)

    monkeypatch.setattr(
        run_director_bakeoff,
        "validate_action_plan",
        validate_and_record,
    )

    exit_code = await run_director_bakeoff.run_bakeoff(runtime, settings, output)

    assert exit_code == expected_exit
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1
    assert runtime.turn_calls == 20
    assert runtime.max_active == 1
    assert len(validated) == 20

    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["requested_runs"] == 20
    assert report["completed_runs"] == 20
    assert report["degraded_runs"] == degraded_runs
    assert len(report["results"]) == 20
    for expected_index, row in enumerate(report["results"], start=1):
        assert set(row) == {
            "index",
            "elapsed_ms",
            "degraded",
            "reason",
            "plan_sha256",
        }
        assert row["index"] == expected_index
        assert isinstance(row["elapsed_ms"], int)
        assert row["elapsed_ms"] >= 0
        assert row["reason"] in {"model", "model_error"}
        assert len(row["plan_sha256"]) == 64
        int(row["plan_sha256"], 16)

    stdout = capsys.readouterr().out
    summary = json.loads(stdout)
    assert summary == {
        "completed_runs": 20,
        "degraded_runs": degraded_runs,
        "requested_runs": 20,
        "status": "passed" if expected_exit == 0 else "failed",
    }
    serialized = output.read_text(encoding="utf-8") + stdout
    assert "user_input" not in serialized
    assert "去你最喜欢的窝里休息吧" not in serialized

    for prompt in runtime.prompts:
        assert "favorite_bed" in prompt


@pytest.mark.asyncio
async def test_bakeoff_refuses_existing_output_before_runtime_start(
    tmp_path: Path,
) -> None:
    output = tmp_path / "bakeoff.json"
    output.write_text("keep", encoding="utf-8")
    runtime = FakeRuntime()

    with pytest.raises(FileExistsError, match="behavior output already exists"):
        await run_director_bakeoff.run_bakeoff(
            runtime,
            Settings(_env_file=None),
            output,
        )

    assert runtime.start_calls == 0
    assert runtime.close_calls == 0
    assert output.read_text(encoding="utf-8") == "keep"


@pytest.mark.asyncio
async def test_bakeoff_refuses_non_directory_output_parent_before_runtime_start(
    tmp_path: Path,
) -> None:
    parent_file = tmp_path / "not-a-directory"
    parent_file.write_bytes(b"keep")
    runtime = FakeRuntime()

    with pytest.raises(
        ValueError,
        match="^behavior output path is unsafe$",
    ) as raised:
        await run_director_bakeoff.run_bakeoff(
            runtime,
            Settings(_env_file=None),
            parent_file / "bakeoff.json",
        )

    assert runtime.start_calls == 0
    assert runtime.close_calls == 0
    assert str(tmp_path) not in str(raised.value)
    assert parent_file.read_bytes() == b"keep"


@pytest.mark.asyncio
async def test_bakeoff_cli_rejects_unsafe_parent_before_settings_or_runtime_creation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    parent_file = tmp_path / "not-a-directory"
    parent_file.write_bytes(b"keep")

    def unexpected_settings() -> object:
        raise AssertionError("settings must not be created")

    def unexpected_runtime(_settings: object) -> object:
        raise AssertionError("runtime must not be created")

    monkeypatch.setattr(run_director_bakeoff, "Settings", unexpected_settings)
    monkeypatch.setattr(
        run_director_bakeoff,
        "create_codex_runtime",
        unexpected_runtime,
    )

    with pytest.raises(
        ValueError,
        match="^behavior output path is unsafe$",
    ):
        await run_director_bakeoff._run_cli(parent_file / "bakeoff.json")

    assert parent_file.read_bytes() == b"keep"


@pytest.mark.asyncio
async def test_bakeoff_cli_rejects_existing_canonical_leaf_before_settings_creation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    existing = tmp_path / "keep"
    existing.write_bytes(b"keep")
    output = tmp_path / "missing" / ".." / "keep"

    def unexpected_settings() -> object:
        raise AssertionError("settings must not be created")

    def unexpected_runtime(_settings: object) -> object:
        raise AssertionError("runtime must not be created")

    monkeypatch.setattr(run_director_bakeoff, "Settings", unexpected_settings)
    monkeypatch.setattr(
        run_director_bakeoff,
        "create_codex_runtime",
        unexpected_runtime,
    )

    with pytest.raises(
        FileExistsError,
        match="^behavior output already exists$",
    ) as raised:
        await run_director_bakeoff._run_cli(output)

    assert str(tmp_path) not in str(raised.value)
    assert existing.read_bytes() == b"keep"
    assert not output.parent.exists()


@pytest.mark.asyncio
async def test_bakeoff_preserves_dangling_leaf_symlink_rejection(
    tmp_path: Path,
) -> None:
    output = tmp_path / "dangling"
    output.symlink_to(tmp_path / "missing")
    runtime = FakeRuntime()

    with pytest.raises(
        FileExistsError,
        match="^behavior output already exists$",
    ):
        await run_director_bakeoff.run_bakeoff(
            runtime,
            Settings(_env_file=None),
            output,
        )

    assert runtime.start_calls == 0
    assert runtime.close_calls == 0
    assert output.is_symlink()


@pytest.mark.asyncio
async def test_bakeoff_failure_closes_runtime_without_partial_output(
    tmp_path: Path,
) -> None:
    class FailingRuntime(FakeRuntime):
        async def run_structured_turn(self, **kwargs: object) -> CompletedTurn:
            if self.turn_calls == 4:
                raise TypeError("private-prompt-token-/private/path")
            return await super().run_structured_turn(**kwargs)

    runtime = FailingRuntime()
    output = tmp_path / "bakeoff.json"

    with pytest.raises(TypeError):
        await run_director_bakeoff.run_bakeoff(
            runtime,
            Settings(_env_file=None),
            output,
        )

    assert runtime.start_calls == 1
    assert runtime.close_calls == 1
    assert not output.exists()
