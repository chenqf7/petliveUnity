import inspect
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

import pet_companion.api as api_module
from pet_companion.codex import (
    CodexRuntimeError,
    CodexUnavailable,
    CompletedTurn,
    RuntimeHealth,
    RuntimeState,
)
from pet_companion.contracts import validate_action_plan


def create_app(*args: Any, **kwargs: Any) -> Any:
    return api_module.create_app(*args, **kwargs)


def _settle_intent() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "intent_id": "api_settle",
        "intent": "approach_and_settle",
        "emotion": "cautious_affection",
        "intensity": 0.64,
        "target": {"kind": "prop", "id": "favorite_bed"},
        "reason_refs": ["habit:observe_first"],
        "caption_mode": "optional",
    }


def _observe_intent() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "intent_id": "api_observe",
        "intent": "observe",
        "emotion": "calm",
        "intensity": 0.2,
        "target": {"kind": "none", "id": ""},
        "reason_refs": [],
        "caption_mode": "off",
    }


class FakeRuntime:
    def __init__(
        self,
        *,
        intent: dict[str, object] | None = None,
        error: CodexRuntimeError | None = None,
    ) -> None:
        self.intent = intent or _settle_intent()
        self.error = error
        self.start_calls = 0
        self.close_calls = 0
        self.calls: list[dict[str, Any]] = []

    async def start(self) -> None:
        self.start_calls += 1

    async def close(self) -> None:
        self.close_calls += 1

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(
            state=RuntimeState.READY,
            process_alive=True,
            authenticated=True,
            image_generation=True,
            imagegen_skill_ready=True,
            cli_version="codex-cli 0.146.0",
            app_server_version="0.146.0-alpha.3.1",
            max_concurrent_turns=2,
            initialized_at=datetime(2026, 8, 1, tzinfo=UTC),
            last_error=None,
            start_count=self.start_calls,
            retire_count=self.close_calls,
        )

    async def run_structured_turn(self, **kwargs: Any) -> CompletedTurn:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        item = {
            "id": "agent-1",
            "type": "agentMessage",
            "phase": "final_answer",
            "text": json.dumps(self.intent),
        }
        return CompletedTurn("thread-1", "turn-1", (item,))

    async def run_image_turn(self, **kwargs: Any) -> CompletedTurn:
        raise AssertionError("direct API must not start an image turn")


def _memory(
    memory_id: str = "habit:observe_first",
    *,
    status: str = "confirmed",
    source_kind: str = "user",
    confidence: float = 1.0,
) -> dict[str, object]:
    return {
        "id": memory_id,
        "status": status,
        "source_kind": source_kind,
        "confidence": confidence,
    }


def _request_payload() -> dict[str, Any]:
    return {
        "user_input": "去你最喜欢的窝休息吧",
        "available_props": ["favorite_bed"],
        "memories": [_memory()],
    }


def test_direct_endpoint_awaits_runtime_and_returns_exact_safe_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = FakeRuntime()
    original_build_context = api_module.build_context
    original_validate_action_plan = api_module.validate_action_plan
    built_contexts: list[dict[str, object]] = []
    validated_plans: list[dict[str, object]] = []

    def recording_build_context(*args: Any, **kwargs: Any) -> dict[str, object]:
        context = original_build_context(*args, **kwargs)
        built_contexts.append(context)
        return context

    def recording_validate_action_plan(plan: dict[str, object]) -> None:
        validated_plans.append(plan)
        original_validate_action_plan(plan)

    monkeypatch.setattr(api_module, "build_context", recording_build_context)
    monkeypatch.setattr(
        api_module,
        "validate_action_plan",
        recording_validate_action_plan,
    )

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.post("/v1/direct", json=_request_payload())

    assert response.status_code == 200
    body = response.json()
    validate_action_plan(body["plan"])
    assert body["plan"]["steps"] == [
        {"action": "look_at", "duration_ms": 800},
        {"action": "walk_to", "speed": 0.58, "target": "favorite_bed"},
        {"action": "enter_bed", "variant": "open"},
        {"action": "turn_in_bed", "loops": 1},
        {"action": "settle", "tail_speed": 0.22},
    ]
    assert body["plan"]["fallback_action"] == "idle_observe"
    assert body["degraded"] is False
    assert body["context"]["memories"] == [_memory()]
    assert set(body) == {"plan", "degraded", "context"}
    assert len(built_contexts) == 1
    assert body["context"] == built_contexts[0]
    assert validated_plans == [body["plan"]]
    assert len(runtime.calls) == 1
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1


def test_direct_route_is_async_without_starting_the_runtime() -> None:
    runtime = FakeRuntime()
    application = create_app(lambda _settings: runtime)
    direct_route = next(
        route
        for route in application.routes
        if getattr(route, "path", None) == "/v1/direct"
    )

    assert inspect.iscoroutinefunction(direct_route.endpoint)
    assert runtime.start_calls == 0
    assert runtime.close_calls == 0
    assert runtime.calls == []


def test_runtime_failure_returns_http_200_degraded_safe_fallback() -> None:
    runtime = FakeRuntime(error=CodexUnavailable("private provider failure"))

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.post("/v1/direct", json=_request_payload())

    assert response.status_code == 200
    body = response.json()
    validate_action_plan(body["plan"])
    assert body["plan"]["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]
    assert body["degraded"] is True
    assert set(body) == {"plan", "degraded", "context"}
    assert len(runtime.calls) == 1
    assert "private provider failure" not in response.text
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1


def test_simulation_memory_is_removed_before_the_single_runtime_turn() -> None:
    runtime = FakeRuntime(intent=_observe_intent())
    payload = _request_payload()
    payload["memories"] = [_memory(source_kind="simulation")]

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.post("/v1/direct", json=payload)

    assert response.status_code == 200
    body = response.json()
    validate_action_plan(body["plan"])
    assert body["plan"]["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]
    assert body["context"]["memories"] == []
    assert body["degraded"] is False
    assert len(runtime.calls) == 1
    prompt = json.loads(runtime.calls[0]["prompt"])
    assert prompt["context"] == body["context"]
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1


def test_direct_endpoint_accepts_eight_available_props() -> None:
    runtime = FakeRuntime()
    payload = _request_payload()
    payload["available_props"] = [
        "favorite_bed",
        "toy_ball",
        "toy_mouse",
        "scratcher",
        "window",
        "food_bowl",
        "water_bowl",
        "cat_tree",
    ]

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.post("/v1/direct", json=payload)

    assert response.status_code == 200
    validate_action_plan(response.json()["plan"])
    assert len(runtime.calls) == 1
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1


@pytest.mark.parametrize(
    "confidence",
    [-0.01, 1.01, float("nan"), float("inf"), float("-inf"), True, "1.0"],
    ids=[
        "below-zero",
        "above-one",
        "nan",
        "positive-infinity",
        "negative-infinity",
        "boolean",
        "numeric-string",
    ],
)
def test_direct_endpoint_rejects_invalid_confidence_without_a_turn(
    confidence: object,
) -> None:
    runtime = FakeRuntime()
    payload = _request_payload()
    payload["memories"] = [_memory(confidence=confidence)]

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.post(
            "/v1/direct",
            content=json.dumps(payload, allow_nan=True),
            headers={"content-type": "application/json"},
        )

    assert response.status_code == 422
    assert set(response.json()) == {"detail"}
    assert runtime.calls == []
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("user_input", "x" * 501),
        ("available_props", [f"prop_{index}" for index in range(9)]),
        ("memories", [_memory(memory_id=f"habit:{index}") for index in range(51)]),
        ("available_props", ["x" * 81]),
        ("available_props", [""]),
        ("memories", [_memory(memory_id="x" * 121)]),
        ("memories", [_memory(memory_id="")]),
    ],
    ids=[
        "user-input-too-long",
        "too-many-props",
        "too-many-memories",
        "prop-id-too-long",
        "empty-prop-id",
        "memory-id-too-long",
        "empty-memory-id",
    ],
)
def test_direct_endpoint_rejects_request_bounds_without_a_turn(
    field: str,
    value: object,
) -> None:
    runtime = FakeRuntime()
    payload = _request_payload()
    payload[field] = value

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.post("/v1/direct", json=payload)

    assert response.status_code == 422
    assert set(response.json()) == {"detail"}
    assert runtime.calls == []
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1


@pytest.mark.parametrize("location", ["request", "memory"])
def test_direct_endpoint_rejects_extra_request_fields_without_a_turn(
    location: str,
) -> None:
    runtime = FakeRuntime()
    payload = _request_payload()
    if location == "request":
        payload["unexpected"] = "ignored fields can hide client mistakes"
    else:
        payload["memories"][0]["unexpected"] = "ignored fields can hide client mistakes"

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.post("/v1/direct", json=payload)

    assert response.status_code == 422
    expected_location: list[str | int] = ["body"]
    if location == "request":
        expected_location.append("unexpected")
    else:
        expected_location.extend(["memories", 0, "unexpected"])
    assert response.json() == {
        "detail": [
            {
                "type": "extra_forbidden",
                "loc": expected_location,
                "msg": "Extra inputs are not permitted",
            }
        ]
    }
    assert runtime.calls == []
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1
