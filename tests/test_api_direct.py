import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pet_companion.api import app
from pet_companion.contracts import validate_action_plan

client = TestClient(app)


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


def test_direct_endpoint_returns_safe_bed_action_plan() -> None:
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


def test_simulation_memory_does_not_trigger_confirmed_habit() -> None:
    payload = _request_payload()
    payload["memories"] = [_memory(source_kind="simulation")]

    response = client.post("/v1/direct", json=payload)

    assert response.status_code == 200
    body = response.json()
    validate_action_plan(body["plan"])
    assert body["plan"]["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]
    assert body["context"]["memories"] == []


def test_missing_favorite_bed_returns_safe_idle_plan() -> None:
    payload = _request_payload()
    payload["available_props"] = []

    response = client.post("/v1/direct", json=payload)

    assert response.status_code == 200
    body = response.json()
    validate_action_plan(body["plan"])
    assert body["plan"]["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]


@pytest.mark.parametrize(
    "memories",
    [[], [_memory(status="candidate")]],
    ids=["habit-absent", "habit-not-confirmed"],
)
def test_unconfirmed_or_absent_habit_returns_safe_idle_plan(
    memories: list[dict[str, object]],
) -> None:
    payload = _request_payload()
    payload["memories"] = memories

    response = client.post("/v1/direct", json=payload)

    assert response.status_code == 200
    body = response.json()
    validate_action_plan(body["plan"])
    assert body["plan"]["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]
    assert body["degraded"] is False


def test_direct_endpoint_accepts_eight_available_props() -> None:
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

    response = client.post("/v1/direct", json=payload)

    assert response.status_code == 200
    validate_action_plan(response.json()["plan"])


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
def test_direct_endpoint_rejects_invalid_confidence(confidence: object) -> None:
    payload = _request_payload()
    payload["memories"] = [_memory(confidence=confidence)]

    response = client.post(
        "/v1/direct",
        content=json.dumps(payload, allow_nan=True),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "field,value",
    [
        ("user_input", "x" * 501),
        ("available_props", [f"prop_{index}" for index in range(9)]),
        (
            "memories",
            [_memory(memory_id=f"habit:{index}") for index in range(51)],
        ),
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
def test_direct_endpoint_rejects_request_bounds(field: str, value: object) -> None:
    payload = _request_payload()
    payload[field] = value

    response = client.post("/v1/direct", json=payload)

    assert response.status_code == 422


@pytest.mark.parametrize("location", ["request", "memory"])
def test_direct_endpoint_rejects_extra_request_fields(location: str) -> None:
    payload = _request_payload()
    if location == "request":
        payload["unexpected"] = "ignored fields can hide client mistakes"
    else:
        payload["memories"][0]["unexpected"] = "ignored fields can hide client mistakes"

    response = client.post("/v1/direct", json=payload)

    assert response.status_code == 422


def test_health_endpoint_remains_available() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
