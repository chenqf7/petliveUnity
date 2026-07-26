import asyncio
from typing import Any

import httpx
import pytest
from google.genai import errors

import pet_companion.behavior.director as director_module
from pet_companion.behavior.director import (
    Director,
    DirectorResult,
    GeminiIntentModel,
    IntentModelError,
)
from pet_companion.contracts import validate_action_plan


class FakeModel:
    def __init__(
        self,
        payload: dict[str, object] | None = None,
        error: Exception | None = None,
        delay_seconds: float = 0.0,
    ):
        self.payload = payload
        self.error = error
        self.delay_seconds = delay_seconds

    async def generate_intent(self, context: dict[str, object]) -> dict[str, object]:
        await asyncio.sleep(self.delay_seconds)
        if self.error is not None:
            raise self.error
        assert self.payload is not None
        return self.payload


class FakeResponse:
    def __init__(self, text: str | None):
        self.text = text


class FakeModels:
    def __init__(
        self,
        response_text: str | None = None,
        error: Exception | None = None,
    ):
        self.response_text = response_text
        self.error = error

    async def generate_content(self, **kwargs: object) -> FakeResponse:
        if self.error is not None:
            raise self.error
        return FakeResponse(self.response_text)


class FakeAio:
    def __init__(self, models: FakeModels):
        self.models = models


class FakeGenAIClient:
    def __init__(
        self,
        response_text: str | None = None,
        error: Exception | None = None,
    ):
        self.aio = FakeAio(FakeModels(response_text=response_text, error=error))


class CancellableModel:
    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def generate_intent(self, context: dict[str, object]) -> dict[str, Any]:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


def valid_settle_intent() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "intent_id": "intent_test_01",
        "intent": "approach_and_settle",
        "emotion": "cautious_affection",
        "intensity": 0.64,
        "target": {"kind": "prop", "id": "favorite_bed"},
        "reason_refs": ["habit:observe_first"],
        "caption_mode": "optional",
    }


@pytest.mark.asyncio
async def test_valid_model_output_compiles_favorite_bed_sequence() -> None:
    director = Director(FakeModel(payload=valid_settle_intent()))

    result = await director.direct(
        {"user_input": "rest", "memories": []},
        {"favorite_bed"},
    )

    assert result.degraded is False
    assert result.reason == "model"
    assert [step["action"] for step in result.plan["steps"]] == [
        "look_at",
        "walk_to",
        "enter_bed",
        "turn_in_bed",
        "settle",
    ]
    validate_action_plan(result.plan)


@pytest.mark.asyncio
async def test_invalid_model_output_degrades_to_safe_plan() -> None:
    director = Director(FakeModel(payload={"intent": "run_code"}))

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert isinstance(result, DirectorResult)
    assert result.degraded is True
    assert result.plan["steps"][0]["action"] == "idle_observe"


@pytest.mark.asyncio
async def test_model_timeout_degrades_to_safe_plan() -> None:
    director = Director(
        FakeModel(payload={"unused": True}, delay_seconds=0.02),
        timeout_seconds=0.001,
    )

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert result.degraded is True
    assert result.reason == "model_error"


@pytest.mark.parametrize(
    "provider_error",
    [
        errors.ServerError(503, {"message": "down"}),
        httpx.ReadTimeout("timed out"),
    ],
    ids=["google-server-error", "httpx-read-timeout"],
)
@pytest.mark.asyncio
async def test_provider_failure_degrades_to_safe_plan(
    monkeypatch: pytest.MonkeyPatch,
    provider_error: Exception,
) -> None:
    fake_client = FakeGenAIClient(error=provider_error)
    monkeypatch.setattr(director_module.genai, "Client", lambda api_key: fake_client)
    model = GeminiIntentModel("test-key", "test-model")

    result = await Director(model).direct(
        {"user_input": "hello", "memories": []},
        set(),
    )

    assert result.degraded is True
    assert result.reason == "model_error"
    assert result.plan["steps"][0]["action"] == "idle_observe"
    validate_action_plan(result.plan)


def test_gemini_model_loads_canonical_behavior_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested: list[str] = []
    expected_schema = {"type": "object"}
    fake_client = FakeGenAIClient(response_text="{}")

    def fake_load_contract_schema(name: str) -> dict[str, Any]:
        requested.append(name)
        return expected_schema

    monkeypatch.setattr(director_module.genai, "Client", lambda api_key: fake_client)
    monkeypatch.setattr(
        director_module,
        "load_contract_schema",
        fake_load_contract_schema,
        raising=False,
    )

    model = GeminiIntentModel("test-key", "test-model")

    assert requested == ["behavior-intent.schema.json"]
    assert model._schema is expected_schema


@pytest.mark.parametrize(
    "response_text",
    [
        "",
        "[]",
        '{"intent": NaN}',
        "{",
    ],
    ids=["empty", "array", "non-finite", "malformed"],
)
@pytest.mark.asyncio
async def test_gemini_model_rejects_invalid_response_as_domain_error(
    monkeypatch: pytest.MonkeyPatch,
    response_text: str,
) -> None:
    fake_client = FakeGenAIClient(response_text=response_text)
    monkeypatch.setattr(director_module.genai, "Client", lambda api_key: fake_client)
    model = GeminiIntentModel("test-key", "test-model")

    with pytest.raises(
        IntentModelError,
        match="^behavior provider returned invalid JSON$",
    ):
        await model.generate_intent({"user_input": "hello", "memories": []})


@pytest.mark.asyncio
async def test_caller_cancellation_propagates_and_cancels_model() -> None:
    model = CancellableModel()
    task = asyncio.create_task(Director(model).direct({}, set()))
    await model.started.wait()

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert model.cancelled.is_set()
