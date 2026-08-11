import importlib
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

import pet_companion.api as api_module
import pet_companion.codex.runtime as runtime_module
from pet_companion.codex import CompletedTurn, RuntimeHealth, RuntimeState


def create_app(*args: Any, **kwargs: Any) -> Any:
    return api_module.create_app(*args, **kwargs)


class FakeRuntime:
    def __init__(
        self,
        health: RuntimeHealth,
        *,
        health_on_start: RuntimeHealth | None = None,
    ) -> None:
        self._health = health
        self._health_on_start = health_on_start
        self.start_calls = 0
        self.close_calls = 0
        self.calls: list[dict[str, Any]] = []

    async def start(self) -> None:
        self.start_calls += 1
        if self._health_on_start is not None:
            self._health = self._health_on_start

    async def close(self) -> None:
        self.close_calls += 1

    def health(self) -> RuntimeHealth:
        return self._health

    async def run_structured_turn(self, **kwargs: Any) -> CompletedTurn:
        self.calls.append(kwargs)
        raise AssertionError("health must not start a turn")

    async def run_image_turn(self, **kwargs: Any) -> CompletedTurn:
        raise AssertionError("API health must not start an image turn")


def _health(
    state: RuntimeState,
    *,
    initialized_at: datetime | None,
    last_error: str | None,
) -> RuntimeHealth:
    ready = state is RuntimeState.READY
    return RuntimeHealth(
        state=state,
        process_alive=ready,
        authenticated=ready,
        image_generation=ready,
        imagegen_skill_ready=ready,
        cli_version="codex-cli 0.146.0" if ready else None,
        app_server_version="0.146.0-alpha.3.1" if ready else None,
        max_concurrent_turns=2,
        initialized_at=initialized_at,
        last_error=last_error,
        start_count=1,
        retire_count=0,
    )


def test_importing_api_constructs_but_does_not_start_runtime(
    monkeypatch: Any,
) -> None:
    start_calls = 0

    async def unexpected_start(_runtime: object) -> None:
        nonlocal start_calls
        start_calls += 1

    monkeypatch.setattr(runtime_module.CodexRuntime, "start", unexpected_start)

    importlib.reload(api_module)

    assert start_calls == 0


def test_ready_health_is_complete_redacted_and_uses_utc_rfc3339() -> None:
    runtime = FakeRuntime(
        _health(
            RuntimeState.READY,
            initialized_at=datetime(2026, 8, 1, 12, 34, 56, tzinfo=UTC),
            last_error=None,
        )
    )
    runtime.email = "owner@example.invalid"
    runtime.token = "secret-token"
    runtime.thread_id = "thread-secret"
    runtime.local_path = "/Users/private/task"

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "runtime_state": "ready",
        "process_alive": True,
        "authenticated": True,
        "image_generation": True,
        "imagegen_skill_ready": True,
        "cli_version": "codex-cli 0.146.0",
        "app_server_version": "0.146.0-alpha.3.1",
        "max_concurrent_turns": 2,
        "initialized_at": "2026-08-01T12:34:56Z",
        "last_error": None,
        "start_count": 1,
        "retire_count": 0,
        "hint": None,
    }
    serialized = response.text
    assert "owner@example.invalid" not in serialized
    assert "secret-token" not in serialized
    assert "thread-secret" not in serialized
    assert "/Users/private/task" not in serialized
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1
    assert runtime.calls == []


def test_degraded_health_remains_available_with_safe_hint_and_null_time() -> None:
    stopped = _health(
        RuntimeState.STOPPED,
        initialized_at=None,
        last_error=None,
    )
    runtime = FakeRuntime(
        stopped,
        health_on_start=_health(
            RuntimeState.DEGRADED, initialized_at=None, last_error="account_probe_failed"
        ),
    )

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "degraded",
        "runtime_state": "degraded",
        "process_alive": False,
        "authenticated": False,
        "image_generation": False,
        "imagegen_skill_ready": False,
        "cli_version": None,
        "app_server_version": None,
        "max_concurrent_turns": 2,
        "initialized_at": None,
        "last_error": "account_probe_failed",
        "start_count": 1,
        "retire_count": 0,
        "hint": "Run `codex login status`, then restart PetLive.",
    }
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1
    assert runtime.calls == []


def test_every_non_ready_runtime_state_maps_to_degraded_health() -> None:
    runtime = FakeRuntime(
        _health(
            RuntimeState.STOPPING,
            initialized_at=None,
            last_error="shutdown_failed",
        )
    )

    with TestClient(create_app(lambda _settings: runtime)) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["runtime_state"] == "stopping"
    assert response.json()["hint"] == (
        "Run `codex login status`, then restart PetLive."
    )
    assert runtime.start_calls == 1
    assert runtime.close_calls == 1
