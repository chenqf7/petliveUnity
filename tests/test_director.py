import asyncio
from typing import Any

import pytest

import pet_companion.behavior.director as director_module
from pet_companion.behavior.director import Director, DirectorResult, IntentModelError
from pet_companion.contracts import validate_action_plan


class FakeModel:
    def __init__(
        self,
        payload: dict[str, object] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.payload = payload
        self.error = error
        self.calls: list[tuple[dict[str, object], set[str]]] = []

    async def generate_intent(
        self,
        context: dict[str, object],
        available_props: set[str],
    ) -> dict[str, object]:
        self.calls.append((context, available_props))
        if self.error is not None:
            raise self.error
        assert self.payload is not None
        return self.payload


class CancellableModel:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def generate_intent(
        self,
        context: dict[str, object],
        available_props: set[str],
    ) -> dict[str, Any]:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


def valid_settle_intent(
    *,
    reason_refs: list[str] | None = None,
    target: dict[str, str] | None = None,
) -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "intent_id": "intent_test_01",
        "intent": "approach_and_settle",
        "emotion": "cautious_affection",
        "intensity": 0.64,
        "target": target or {"kind": "prop", "id": "favorite_bed"},
        "reason_refs": reason_refs or [],
        "caption_mode": "optional",
    }


def confirmed_context() -> dict[str, object]:
    return {
        "user_input": "rest",
        "memories": [
            {
                "id": "habit:observe_first",
                "status": "confirmed",
                "source_kind": "user",
                "confidence": 1.0,
            }
        ],
    }


@pytest.mark.asyncio
async def test_valid_confirmed_reference_and_favorite_bed_compile() -> None:
    intent = valid_settle_intent(reason_refs=["habit:observe_first"])
    model = FakeModel(payload=intent)
    director = Director(model)
    context = confirmed_context()
    available_props = {"favorite_bed"}

    result = await director.direct(context, available_props)

    assert model.calls == [(context, available_props)]
    assert model.calls[0][1] is available_props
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
    assert result.reason == "model_error"
    assert result.plan["steps"][0]["action"] == "idle_observe"
    validate_action_plan(result.plan)


@pytest.mark.asyncio
async def test_invalid_compiled_plan_degrades_after_explicit_plan_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_compile = director_module.compile_intent
    compile_calls = 0

    def compile_with_invalid_first_result(
        intent: dict[str, Any], available_props: set[str]
    ) -> dict[str, Any]:
        nonlocal compile_calls
        compile_calls += 1
        if compile_calls == 1:
            return {}
        return original_compile(intent, available_props)

    monkeypatch.setattr(director_module, "compile_intent", compile_with_invalid_first_result)
    director = Director(
        FakeModel(payload=valid_settle_intent(target={"kind": "none", "id": ""}))
    )

    result = await director.direct(confirmed_context(), set())

    assert result.degraded is True
    assert result.reason == "model_error"
    validate_action_plan(result.plan)


@pytest.mark.asyncio
async def test_intent_model_error_degrades_to_safe_plan() -> None:
    director = Director(FakeModel(error=IntentModelError("provider failed")))

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert result.degraded is True
    assert result.reason == "model_error"
    assert result.plan["steps"][0]["action"] == "idle_observe"
    validate_action_plan(result.plan)


@pytest.mark.parametrize(
    ("reason_refs", "context"),
    [
        (["habit:missing"], confirmed_context()),
        (
            ["habit:observed"],
            {
                "user_input": "rest",
                "memories": [
                    {
                        "id": "habit:observed",
                        "status": "observation",
                        "source_kind": "video",
                        "confidence": 0.9,
                    }
                ],
            },
        ),
        (
            ["habit:simulated"],
            {
                "user_input": "rest",
                "memories": [
                    {
                        "id": "habit:simulated",
                        "status": "confirmed",
                        "source_kind": "simulation",
                        "confidence": 1.0,
                    }
                ],
            },
        ),
    ],
    ids=["missing", "not-confirmed", "simulation"],
)
@pytest.mark.asyncio
async def test_out_of_scope_reason_reference_degrades(
    reason_refs: list[str],
    context: dict[str, object],
) -> None:
    director = Director(FakeModel(payload=valid_settle_intent(reason_refs=reason_refs)))

    result = await director.direct(context, {"favorite_bed"})

    assert result.degraded is True
    assert result.reason == "model_error"


@pytest.mark.parametrize(
    ("target", "available_props"),
    [
        ({"kind": "prop", "id": "missing_bed"}, {"favorite_bed"}),
        ({"kind": "none", "id": "unexpected"}, set()),
        ({"kind": "user", "id": "owner"}, set()),
        ({"kind": "location", "id": "window"}, set()),
    ],
    ids=["unknown-prop", "none-with-id", "user-with-id", "location"],
)
@pytest.mark.asyncio
async def test_out_of_scope_target_degrades(
    target: dict[str, str],
    available_props: set[str],
) -> None:
    director = Director(FakeModel(payload=valid_settle_intent(target=target)))

    result = await director.direct(confirmed_context(), available_props)

    assert result.degraded is True
    assert result.reason == "model_error"


@pytest.mark.parametrize("kind", ["none", "user"])
@pytest.mark.asyncio
async def test_empty_id_is_valid_for_non_resource_target(kind: str) -> None:
    director = Director(
        FakeModel(payload=valid_settle_intent(target={"kind": kind, "id": ""}))
    )

    result = await director.direct(confirmed_context(), set())

    assert result.degraded is False
    assert result.reason == "model"


@pytest.mark.asyncio
async def test_schema_validation_precedes_scope_dictionary_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope_called = False

    def unexpected_scope(*args: object) -> None:
        nonlocal scope_called
        scope_called = True
        raise AssertionError("scope validation must not inspect an invalid intent")

    monkeypatch.setattr(director_module, "_validate_intent_scope", unexpected_scope)
    director = Director(FakeModel(payload={"target": None}))

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert result.degraded is True
    assert scope_called is False


@pytest.mark.parametrize(
    "programmer_error",
    [RuntimeError("runtime bug"), TypeError("type bug"), ValueError("value bug")],
    ids=["runtime-error", "type-error", "value-error"],
)
@pytest.mark.asyncio
async def test_programmer_error_propagates(programmer_error: Exception) -> None:
    director = Director(FakeModel(error=programmer_error))

    with pytest.raises(type(programmer_error), match=f"^{programmer_error}$") as exc_info:
        await director.direct({"user_input": "hello", "memories": []}, set())

    assert exc_info.value is programmer_error


@pytest.mark.asyncio
async def test_caller_cancellation_propagates_and_cancels_model() -> None:
    model = CancellableModel()
    task = asyncio.create_task(Director(model).direct({}, set()))
    await model.started.wait()

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert model.cancelled.is_set()
