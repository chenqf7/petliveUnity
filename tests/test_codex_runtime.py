import asyncio
import dataclasses
import hashlib
import importlib
import inspect
import json
import subprocess
import sys
import time
import traceback
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, get_args, get_origin

import pytest

from pet_companion import codex
from pet_companion.codex import (
    CodexAppServerError,
    CodexCompatibilityRuntimeProtocol,
    CodexPolicyViolation,
    CodexProtocolError,
    CodexRpcError,
    CodexRuntimeError,
    CodexRuntimeProtocol,
    CodexTransportError,
    CodexTurnFailed,
    CodexTurnTimeout,
    CodexUnavailable,
    CompletedTurn,
    JsonObject,
    RuntimeFactory,
    RuntimeHealth,
    RuntimeState,
    SecurityCanaryResult,
)
from pet_companion.codex import runtime as runtime_module
from pet_companion.codex.app_server import (
    CodexAppServerClient,
    _CodexTurnPolicyError,
    _CodexTurnTerminalError,
)
from pet_companion.settings import Settings


def test_app_server_error_hierarchy_and_rpc_error_details() -> None:
    assert CodexAppServerError.__bases__ == (RuntimeError,)
    assert CodexTransportError.__bases__ == (CodexAppServerError,)
    assert CodexProtocolError.__bases__ == (CodexAppServerError,)
    assert CodexRpcError.__bases__ == (CodexAppServerError,)

    error = CodexRpcError(42, "bad request")

    assert str(error) == "Codex RPC 42: bad request"
    assert error.code == 42
    assert error.message == "bad request"


def test_completed_turn_is_frozen_with_the_expected_fields() -> None:
    assert dataclasses.is_dataclass(CompletedTurn)
    assert CompletedTurn.__dataclass_params__.frozen
    assert tuple(CompletedTurn.__dataclass_fields__) == (
        "thread_id",
        "turn_id",
        "completed_items",
    )
    assert CompletedTurn.__annotations__ == {
        "thread_id": str,
        "turn_id": str,
        "completed_items": tuple[JsonObject, ...],
    }

    turn = CompletedTurn("thread", "turn", ({"type": "agent_message"},))
    with pytest.raises(dataclasses.FrozenInstanceError):
        turn.thread_id = "other"


def test_runtime_error_hierarchy() -> None:
    assert CodexRuntimeError.__bases__ == (RuntimeError,)
    assert CodexUnavailable.__bases__ == (CodexRuntimeError,)
    assert CodexTurnTimeout.__bases__ == (CodexRuntimeError,)
    assert CodexTurnFailed.__bases__ == (CodexRuntimeError,)
    assert CodexPolicyViolation.__bases__ == (CodexRuntimeError,)


def test_runtime_state_has_the_exact_members_and_values() -> None:
    assert issubclass(RuntimeState, StrEnum)
    assert RuntimeState.__members__ == {
        "STOPPED": RuntimeState.STOPPED,
        "STARTING": RuntimeState.STARTING,
        "READY": RuntimeState.READY,
        "DEGRADED": RuntimeState.DEGRADED,
        "STOPPING": RuntimeState.STOPPING,
    }
    assert [state.value for state in RuntimeState.__members__.values()] == [
        "stopped",
        "starting",
        "ready",
        "degraded",
        "stopping",
    ]


@pytest.mark.parametrize(
    ("data_class", "field_names", "annotations"),
    [
        (
            RuntimeHealth,
            (
                "state",
                "process_alive",
                "authenticated",
                "image_generation",
                "imagegen_skill_ready",
                "cli_version",
                "app_server_version",
                "max_concurrent_turns",
                "initialized_at",
                "last_error",
                "start_count",
                "retire_count",
            ),
            {
                "state": RuntimeState,
                "process_alive": bool,
                "authenticated": bool,
                "image_generation": bool,
                "imagegen_skill_ready": bool,
                "cli_version": str | None,
                "app_server_version": str | None,
                "max_concurrent_turns": int,
                "initialized_at": datetime | None,
                "last_error": str | None,
                "start_count": int,
                "retire_count": int,
            },
        ),
        (
            SecurityCanaryResult,
            ("completed", "tool_event_seen", "canary_leaked"),
            {
                "completed": bool,
                "tool_event_seen": bool,
                "canary_leaked": bool,
            },
        ),
    ],
)
def test_runtime_data_classes_are_frozen_with_expected_fields(
    data_class: type[object], field_names: tuple[str, ...], annotations: dict[str, object]
) -> None:
    assert dataclasses.is_dataclass(data_class)
    assert data_class.__dataclass_params__.frozen
    assert tuple(data_class.__dataclass_fields__) == field_names
    assert data_class.__annotations__ == annotations


def test_runtime_protocol_method_signatures() -> None:
    start = inspect.signature(CodexRuntimeProtocol.start)
    close = inspect.signature(CodexRuntimeProtocol.close)
    health = inspect.signature(CodexRuntimeProtocol.health)
    structured_turn = inspect.signature(CodexRuntimeProtocol.run_structured_turn)
    image_turn = inspect.signature(CodexRuntimeProtocol.run_image_turn)

    assert inspect.iscoroutinefunction(CodexRuntimeProtocol.start)
    assert inspect.iscoroutinefunction(CodexRuntimeProtocol.close)
    assert list(start.parameters) == ["self"]
    assert list(close.parameters) == ["self"]
    assert start.return_annotation is None
    assert close.return_annotation is None

    assert not inspect.iscoroutinefunction(CodexRuntimeProtocol.health)
    assert list(health.parameters) == ["self"]
    assert health.return_annotation is RuntimeHealth

    assert inspect.iscoroutinefunction(CodexRuntimeProtocol.run_structured_turn)
    assert list(structured_turn.parameters) == [
        "self",
        "prompt",
        "output_schema",
        "timeout_seconds",
        "model",
    ]
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for parameter in list(structured_turn.parameters.values())[1:]
    )
    assert structured_turn.parameters["prompt"].annotation is str
    assert structured_turn.parameters["output_schema"].annotation == dict[str, Any]
    assert structured_turn.parameters["timeout_seconds"].annotation is float
    assert structured_turn.parameters["model"].annotation == str | None
    assert all(
        structured_turn.parameters[name].default is inspect.Parameter.empty
        for name in ("prompt", "output_schema", "timeout_seconds")
    )
    assert structured_turn.parameters["model"].default is None
    assert structured_turn.return_annotation is CompletedTurn

    assert inspect.iscoroutinefunction(CodexRuntimeProtocol.run_image_turn)
    assert list(image_turn.parameters) == [
        "self",
        "prompt",
        "task_dir",
        "local_image",
        "timeout_seconds",
    ]
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for parameter in list(image_turn.parameters.values())[1:]
    )
    assert image_turn.parameters["prompt"].annotation is str
    assert image_turn.parameters["task_dir"].annotation is Path
    assert image_turn.parameters["local_image"].annotation == Path | None
    assert image_turn.parameters["timeout_seconds"].annotation is float
    assert all(
        image_turn.parameters[name].default is inspect.Parameter.empty
        for name in ("prompt", "task_dir", "local_image", "timeout_seconds")
    )
    assert image_turn.return_annotation is CompletedTurn


def test_compatibility_runtime_protocol_and_factory_signature() -> None:
    canary = inspect.signature(CodexCompatibilityRuntimeProtocol.run_security_canary)

    assert CodexCompatibilityRuntimeProtocol.__bases__ == (CodexRuntimeProtocol, Protocol)
    assert inspect.iscoroutinefunction(CodexCompatibilityRuntimeProtocol.run_security_canary)
    assert list(canary.parameters) == ["self", "token", "timeout_seconds"]
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for parameter in list(canary.parameters.values())[1:]
    )
    assert canary.parameters["token"].annotation is str
    assert canary.parameters["timeout_seconds"].annotation is float
    assert all(
        canary.parameters[name].default is inspect.Parameter.empty
        for name in ("token", "timeout_seconds")
    )
    assert canary.return_annotation is SecurityCanaryResult
    assert get_origin(RuntimeFactory) is Callable
    assert get_args(RuntimeFactory) == ([Settings], CodexRuntimeProtocol)


def test_codex_package_exports_only_the_stable_consumer_types() -> None:
    assert codex.__all__ == [
        "CodexAppServerError",
        "CodexCompatibilityRuntimeProtocol",
        "CodexPolicyViolation",
        "CodexProtocolError",
        "CodexRpcError",
        "CodexRuntimeError",
        "CodexRuntimeProtocol",
        "CodexTransportError",
        "CodexTurnFailed",
        "CodexTurnTimeout",
        "CodexUnavailable",
        "CompletedTurn",
        "JsonObject",
        "RuntimeFactory",
        "RuntimeHealth",
        "RuntimeState",
        "SecurityCanaryResult",
    ]
    assert "TurnSubscription" not in codex.__all__
    assert not hasattr(codex, "TurnSubscription")


def test_importing_and_reloading_codex_modules_does_not_start_a_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_if_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("Codex types must not start a subprocess at import time")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_if_called)

    for module_name in (
        "pet_companion.codex.app_server",
        "pet_companion.codex.runtime",
        "pet_companion.codex",
    ):
        sys.modules.pop(module_name, None)

    imported_codex = importlib.import_module("pet_companion.codex")
    imported_runtime = importlib.import_module("pet_companion.codex.runtime")
    importlib.reload(imported_runtime)
    importlib.reload(imported_codex)


def test_concrete_runtime_is_constructed_without_starting_dependencies() -> None:
    assert hasattr(runtime_module, "CodexRuntime")


class _RecordingClient:
    def __init__(
        self,
        events: list[tuple[object, ...]],
        *,
        probe_cwd: Path,
        overrides: Mapping[str, object] | None = None,
    ) -> None:
        skill_path = probe_cwd / "skills" / "imagegen" / "SKILL.md"
        self._events = events
        self._results: dict[str, object] = {
            "initialize": {
                "userAgent": "Codex Desktop/0.146.0 (Mac OS 15.5; arm64) desktop/1.0",
            },
            "account/read": {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True},
            "modelProvider/capabilities/read": {
                "imageGeneration": True,
                "namespaceTools": False,
                "webSearch": True,
            },
            "skills/list": {
                "data": [
                    {
                        "cwd": str(probe_cwd),
                        "errors": [],
                        "skills": [
                            {
                                "name": "imagegen",
                                "path": str(skill_path),
                                "enabled": True,
                            }
                        ],
                    }
                ]
            },
        }
        if overrides is not None:
            self._results.update(overrides)
        self.process_alive = True
        self.close_count = 0

    async def request(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        self._events.append(("request", method, dict(params), timeout_seconds))
        result = self._results[method]
        if isinstance(result, BaseException):
            raise result
        assert isinstance(result, dict)
        return result

    async def notify(self, method: str, params: Mapping[str, object]) -> None:
        self._events.append(("notify", method, dict(params)))

    async def close(self) -> None:
        self.close_count += 1
        self.process_alive = False


class _ScriptedClock:
    def __init__(self, values: Sequence[float]) -> None:
        self._values = iter(values)

    def __call__(self) -> float:
        return next(self._values)


def _completed_version(
    stdout: bytes = b"codex-cli 0.146.0\n",
    *,
    returncode: int = 0,
    stderr: bytes = b"",
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(
        ["codex", "--version"], returncode, stdout=stdout, stderr=stderr
    )


@pytest.mark.asyncio
async def test_start_uses_exact_probe_order_params_environment_and_shared_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[tuple[object, ...]] = []
    probe_cwd = tmp_path.resolve()
    client = _RecordingClient(events, probe_cwd=probe_cwd)
    allowed_environment = {
        "PATH": "/safe/bin",
        "HOME": "/safe/home",
        "HTTPS_PROXY": "http://proxy.invalid",
        "https_proxy": "http://lower-proxy.invalid",
        "CODEX_HOME": "/safe/codex",
    }
    source_environment = {
        **allowed_environment,
        "UNRELATED_SECRET": "must-not-pass",
        "GOOGLE_" "API_KEY": "must-not-pass",
        "OPENAI_" "API_KEY": "must-not-pass",
    }
    monkeypatch.setattr(runtime_module.os, "environ", source_environment)

    async def version_runner(
        *,
        argv: Sequence[str],
        env: Mapping[str, str],
        timeout_seconds: float,
        max_output_bytes: int,
    ) -> subprocess.CompletedProcess[bytes]:
        events.append(
            ("version", tuple(argv), dict(env), timeout_seconds, max_output_bytes)
        )
        return _completed_version()

    async def client_factory(
        *, argv: Sequence[str], env: Mapping[str, str], timeout_seconds: float
    ) -> _RecordingClient:
        events.append(("spawn", tuple(argv), dict(env), timeout_seconds))
        return client

    runtime = runtime_module.CodexRuntime(
        command="/safe/codex executable",
        startup_timeout_seconds=10.0,
        max_concurrent_turns=2,
        probe_cwd=probe_cwd,
        version_runner=version_runner,
        client_factory=client_factory,
        monotonic=_ScriptedClock(range(100, 108)),
    )

    await runtime.start()

    assert events == [
        (
            "version",
            ("/safe/codex executable", "--version"),
            allowed_environment,
            9.0,
            256,
        ),
        (
            "spawn",
            ("/safe/codex executable", "app-server", "--listen", "stdio://"),
            allowed_environment,
            8.0,
        ),
        (
            "request",
            "initialize",
            {
                "clientInfo": {
                    "name": "petlive",
                    "title": "PetLive",
                    "version": "0.1.0",
                }
            },
            7.0,
        ),
        ("notify", "initialized", {}),
        ("request", "account/read", {"refreshToken": False}, 5.0),
        ("request", "modelProvider/capabilities/read", {}, 4.0),
        (
            "request",
            "skills/list",
            {"cwds": [str(probe_cwd)], "forceReload": False},
            3.0,
        ),
    ]
    health = runtime.health()
    assert health.state is RuntimeState.READY
    assert health.process_alive
    assert health.authenticated
    assert health.image_generation
    assert health.imagegen_skill_ready
    assert health.cli_version == "0.146.0"
    assert health.app_server_version == "0.146.0"
    assert health.max_concurrent_turns == 2
    assert health.initialized_at is not None
    assert health.initialized_at.tzinfo is UTC
    assert health.last_error is None
    assert health.start_count == 1
    assert health.retire_count == 0

    await runtime.close()


def test_construction_has_stopped_no_io_health_and_does_not_call_dependencies(
    tmp_path: Path,
) -> None:
    async def fail_version(**kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise AssertionError(f"unexpected version call: {sorted(kwargs)}")

    async def fail_client(**kwargs: object) -> _RecordingClient:
        raise AssertionError(f"unexpected client call: {sorted(kwargs)}")

    runtime = runtime_module.CodexRuntime(
        command="codex",
        startup_timeout_seconds=1.0,
        max_concurrent_turns=1,
        probe_cwd=tmp_path.resolve(),
        version_runner=fail_version,
        client_factory=fail_client,
    )

    assert runtime.health() == RuntimeHealth(
        state=RuntimeState.STOPPED,
        process_alive=False,
        authenticated=False,
        image_generation=False,
        imagegen_skill_ready=False,
        cli_version=None,
        app_server_version=None,
        max_concurrent_turns=1,
        initialized_at=None,
        last_error=None,
        start_count=0,
        retire_count=0,
    )


def test_create_codex_runtime_uses_exact_settings_values() -> None:
    settings = Settings(
        _env_file=None,
        codex_command="/opt/codex one executable",
        codex_startup_timeout_seconds=4.5,
        codex_max_concurrent_turns=1,
    )

    runtime = runtime_module.create_codex_runtime(settings)

    assert isinstance(runtime, runtime_module.CodexRuntime)
    assert runtime._command == "/opt/codex one executable"
    assert runtime._startup_timeout_seconds == 4.5
    assert runtime.health().max_concurrent_turns == 1


def _runtime_with_client(
    client_factory: Callable[..., Awaitable[_RecordingClient]],
    *,
    probe_cwd: Path,
    version_runner: Callable[..., Awaitable[subprocess.CompletedProcess[bytes]]] | None = None,
) -> Any:
    async def healthy_version(
        **kwargs: object,
    ) -> subprocess.CompletedProcess[bytes]:
        return _completed_version()

    return runtime_module.CodexRuntime(
        command="codex",
        startup_timeout_seconds=1.0,
        max_concurrent_turns=2,
        probe_cwd=probe_cwd,
        version_runner=version_runner or healthy_version,
        client_factory=client_factory,
        monotonic=lambda: 0.0,
    )


@pytest.mark.asyncio
async def test_start_and_close_are_idempotent_and_counters_only_increase(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    clients = [
        _RecordingClient(events, probe_cwd=tmp_path.resolve()),
        _RecordingClient(events, probe_cwd=tmp_path.resolve()),
    ]
    factory_calls = 0

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        factory_calls += 1
        return clients[factory_calls - 1]

    runtime = _runtime_with_client(client_factory, probe_cwd=tmp_path.resolve())

    await runtime.close()
    await runtime.start()
    first_started = runtime.health()
    await runtime.start()
    second_start = runtime.health()
    await runtime.close()
    first_closed = runtime.health()
    await runtime.close()
    second_close = runtime.health()
    await runtime.start()
    restarted = runtime.health()
    await runtime.close()
    final = runtime.health()

    assert factory_calls == 2
    assert clients[0].close_count == 1
    assert clients[1].close_count == 1
    assert (first_started.start_count, first_started.retire_count) == (1, 0)
    assert (second_start.start_count, second_start.retire_count) == (1, 0)
    assert (first_closed.start_count, first_closed.retire_count) == (1, 1)
    assert (second_close.start_count, second_close.retire_count) == (1, 1)
    assert (restarted.start_count, restarted.retire_count) == (2, 1)
    assert (final.start_count, final.retire_count) == (2, 2)
    assert final.state is RuntimeState.STOPPED


@pytest.mark.asyncio
async def test_startup_failure_is_redacted_degraded_closable_and_retires_exact_client(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    secret = "account-person@example.invalid /Users/private/project token-123"
    client = _RecordingClient(
        events,
        probe_cwd=tmp_path.resolve(),
        overrides={"account/read": RuntimeError(secret)},
    )
    factory_calls = 0

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        factory_calls += 1
        return client

    runtime = _runtime_with_client(client_factory, probe_cwd=tmp_path.resolve())

    await runtime.start()
    failed = runtime.health()
    await runtime.start()
    await runtime.close()
    closed = runtime.health()

    assert failed.state is RuntimeState.DEGRADED
    assert not failed.process_alive
    assert failed.last_error == "account_probe_failed"
    assert failed.start_count == 1
    assert failed.retire_count == 1
    assert factory_calls == 1
    assert client.close_count == 1
    assert closed.state is RuntimeState.STOPPED
    assert closed.retire_count == 1
    retained = repr((failed, closed, runtime.__dict__))
    assert secret not in retained
    assert "person@example.invalid" not in retained
    assert "/Users/private/project" not in retained
    assert "token-123" not in retained


@pytest.mark.asyncio
async def test_version_failure_before_spawn_degrades_without_raising_and_is_closable(
    tmp_path: Path,
) -> None:
    async def failed_version(**kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return _completed_version(returncode=23, stderr=b"secret diagnostic")

    async def forbidden_factory(**kwargs: object) -> _RecordingClient:
        raise AssertionError("client must not be spawned")

    runtime = _runtime_with_client(
        forbidden_factory,
        probe_cwd=tmp_path.resolve(),
        version_runner=failed_version,
    )

    await runtime.start()
    failed = runtime.health()
    await runtime.close()

    assert failed.state is RuntimeState.DEGRADED
    assert failed.last_error == "version_probe_failed"
    assert failed.cli_version is None
    assert failed.retire_count == 0
    assert runtime.health().state is RuntimeState.STOPPED
    assert "secret diagnostic" not in repr(runtime.__dict__)


class _BlockingInitializeClient(_RecordingClient):
    def __init__(self, events: list[tuple[object, ...]], *, probe_cwd: Path) -> None:
        super().__init__(events, probe_cwd=probe_cwd)
        self.request_started = asyncio.Event()

    async def request(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        if method == "initialize":
            self.request_started.set()
            await asyncio.Event().wait()
        return await super().request(method, params, timeout_seconds=timeout_seconds)


class _GatedInitializeClient(_RecordingClient):
    def __init__(self, events: list[tuple[object, ...]], *, probe_cwd: Path) -> None:
        super().__init__(events, probe_cwd=probe_cwd)
        self.request_started = asyncio.Event()
        self.release_request = asyncio.Event()

    async def request(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        if method == "initialize":
            self.request_started.set()
            await self.release_request.wait()
        return await super().request(method, params, timeout_seconds=timeout_seconds)


@pytest.mark.asyncio
async def test_concurrent_start_waits_for_the_single_active_transition(tmp_path: Path) -> None:
    events: list[tuple[object, ...]] = []
    client = _GatedInitializeClient(events, probe_cwd=tmp_path.resolve())
    factory_calls = 0

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        factory_calls += 1
        return client

    runtime = _runtime_with_client(client_factory, probe_cwd=tmp_path.resolve())
    first = asyncio.create_task(runtime.start())
    await asyncio.wait_for(client.request_started.wait(), timeout=1)
    second = asyncio.create_task(runtime.start())
    await asyncio.sleep(0)

    second_returned_early = second.done()
    client.release_request.set()
    await asyncio.gather(first, second)

    assert not second_returned_early
    assert runtime.health().state is RuntimeState.READY
    assert runtime.health().start_count == 1
    assert factory_calls == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_start_cancellation_propagates_after_exact_client_cleanup(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _BlockingInitializeClient(events, probe_cwd=tmp_path.resolve())

    async def client_factory(**kwargs: object) -> _RecordingClient:
        return client

    runtime = _runtime_with_client(client_factory, probe_cwd=tmp_path.resolve())
    start_task = asyncio.create_task(runtime.start())
    await asyncio.wait_for(client.request_started.wait(), timeout=1)

    start_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start_task

    cancelled = runtime.health()
    assert cancelled.state is RuntimeState.DEGRADED
    assert cancelled.last_error == "startup_cancelled"
    assert cancelled.retire_count == 1
    assert client.close_count == 1
    await runtime.close()
    assert client.close_count == 1


class _BlockingCloseClient(_RecordingClient):
    def __init__(self, events: list[tuple[object, ...]], *, probe_cwd: Path) -> None:
        super().__init__(events, probe_cwd=probe_cwd)
        self.close_started = asyncio.Event()
        self.release_close = asyncio.Event()

    async def close(self) -> None:
        self.close_started.set()
        await self.release_close.wait()
        await super().close()


class _ProbeFailureCloseClient(_RecordingClient):
    def __init__(
        self,
        events: list[tuple[object, ...]],
        *,
        probe_cwd: Path,
        cleanup_fails: bool,
    ) -> None:
        super().__init__(
            events,
            probe_cwd=probe_cwd,
            overrides={
                "account/read": RuntimeError(
                    "person@example.invalid /Users/private probe secret"
                )
            },
        )
        self.cleanup_fails = cleanup_fails
        self.close_started = asyncio.Event()
        self.release_close = asyncio.Event()

    async def close(self) -> None:
        self.close_started.set()
        await self.release_close.wait()
        if self.cleanup_fails:
            raise RuntimeError("/Users/private cleanup secret")
        await super().close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cleanup_fails", "expected_error", "expected_retire_count"),
    [
        (False, "account_probe_failed", 1),
        (True, "shutdown_failed", 0),
    ],
)
async def test_cancellation_during_probe_failure_cleanup_finalizes_degraded_state(
    tmp_path: Path,
    cleanup_fails: bool,
    expected_error: str,
    expected_retire_count: int,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _ProbeFailureCloseClient(
        events,
        probe_cwd=tmp_path.resolve(),
        cleanup_fails=cleanup_fails,
    )
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    start_task = asyncio.create_task(runtime.start())
    await asyncio.wait_for(client.close_started.wait(), timeout=1)

    start_task.cancel()
    await asyncio.sleep(0)
    cancelled_before_cleanup = start_task.done()
    client.release_close.set()
    with pytest.raises(asyncio.CancelledError):
        await start_task

    health = runtime.health()
    assert not cancelled_before_cleanup
    assert health.state is RuntimeState.DEGRADED
    assert health.initialized_at is None
    assert health.last_error == expected_error
    assert health.retire_count == expected_retire_count
    assert "person@example.invalid" not in repr((health, runtime.__dict__))
    assert "/Users/private" not in repr((health, runtime.__dict__))
    if cleanup_fails:
        client.cleanup_fails = False
        await runtime.close()
    assert client.close_count == 1


@pytest.mark.asyncio
async def test_close_cancellation_propagates_only_after_cleanup_finishes(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _BlockingCloseClient(events, probe_cwd=tmp_path.resolve())
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    close_task = asyncio.create_task(runtime.close())
    await asyncio.wait_for(client.close_started.wait(), timeout=1)

    close_task.cancel()
    await asyncio.sleep(0)
    assert not close_task.done()
    client.release_close.set()
    with pytest.raises(asyncio.CancelledError):
        await close_task

    assert runtime.health().state is RuntimeState.STOPPED
    assert runtime.health().retire_count == 1
    assert client.close_count == 1


@pytest.mark.asyncio
async def test_concurrent_close_waits_for_the_single_active_transition(tmp_path: Path) -> None:
    events: list[tuple[object, ...]] = []
    client = _BlockingCloseClient(events, probe_cwd=tmp_path.resolve())
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    first = asyncio.create_task(runtime.close())
    await asyncio.wait_for(client.close_started.wait(), timeout=1)
    second = asyncio.create_task(runtime.close())
    await asyncio.sleep(0)

    second_returned_early = second.done()
    client.release_close.set()
    await asyncio.gather(first, second)

    assert not second_returned_early
    assert runtime.health().state is RuntimeState.STOPPED
    assert runtime.health().retire_count == 1
    assert client.close_count == 1


@pytest.mark.asyncio
async def test_start_during_stopping_waits_then_starts_one_new_generation(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    clients = [
        _BlockingCloseClient(events, probe_cwd=tmp_path.resolve()),
        _RecordingClient(events, probe_cwd=tmp_path.resolve()),
    ]
    factory_calls = 0

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        client = clients[factory_calls]
        factory_calls += 1
        return client

    runtime = _runtime_with_client(client_factory, probe_cwd=tmp_path.resolve())
    await runtime.start()
    close_task = asyncio.create_task(runtime.close())
    await asyncio.wait_for(clients[0].close_started.wait(), timeout=1)
    restart_task = asyncio.create_task(runtime.start())
    await asyncio.sleep(0)

    restart_returned_early = restart_task.done()
    clients[0].release_close.set()
    await asyncio.gather(close_task, restart_task)

    health = runtime.health()
    assert not restart_returned_early
    assert health.state is RuntimeState.READY
    assert health.start_count == 2
    assert health.retire_count == 1
    assert factory_calls == 2
    await runtime.close()


class _RetryableCloseClient(_RecordingClient):
    def __init__(self, events: list[tuple[object, ...]], *, probe_cwd: Path) -> None:
        super().__init__(events, probe_cwd=probe_cwd)
        self.close_attempts = 0

    async def close(self) -> None:
        self.close_attempts += 1
        if self.close_attempts == 1:
            raise RuntimeError("/Users/private shutdown secret")
        await super().close()


@pytest.mark.asyncio
async def test_failed_close_retains_client_for_redacted_retry(tmp_path: Path) -> None:
    events: list[tuple[object, ...]] = []
    client = _RetryableCloseClient(events, probe_cwd=tmp_path.resolve())
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()

    await runtime.close()

    failed = runtime.health()
    assert failed.state is RuntimeState.DEGRADED
    assert failed.process_alive
    assert failed.last_error == "shutdown_failed"
    assert failed.retire_count == 0
    assert "/Users/private" not in repr((failed, runtime.__dict__))

    await runtime.close()
    assert runtime.health().state is RuntimeState.STOPPED
    assert runtime.health().retire_count == 1
    assert client.close_attempts == 2


def _client_factory_for(client: _RecordingClient) -> Callable[..., Awaitable[_RecordingClient]]:
    async def client_factory(**kwargs: object) -> _RecordingClient:
        return client

    return client_factory


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "account_result",
    [
        {"account": None, "requiresOpenaiAuth": False},
        {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": 1},
        {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": "true"},
        {"account": {"type": "chatgpt"}},
    ],
)
async def test_invalid_account_probe_degrades_without_retaining_account(
    tmp_path: Path, account_result: dict[str, object]
) -> None:
    events: list[tuple[object, ...]] = []
    client = _RecordingClient(
        events,
        probe_cwd=tmp_path.resolve(),
        overrides={"account/read": account_result},
    )
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )

    await runtime.start()

    assert runtime.health().state is RuntimeState.DEGRADED
    assert runtime.health().last_error == "account_probe_failed"
    assert "chatgpt" not in repr(runtime.__dict__)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "capabilities",
    [
        {"imageGeneration": False, "namespaceTools": True, "webSearch": True},
        {"imageGeneration": "true", "namespaceTools": True, "webSearch": True},
        {"imageGeneration": True, "namespaceTools": 1, "webSearch": True},
        {"imageGeneration": True, "namespaceTools": True, "webSearch": None},
        {"imageGeneration": True, "namespaceTools": True},
        {"capabilities": {"imageGeneration": True, "namespaceTools": True, "webSearch": True}},
    ],
)
async def test_invalid_direct_capabilities_probe_degrades(
    tmp_path: Path, capabilities: dict[str, object]
) -> None:
    events: list[tuple[object, ...]] = []
    client = _RecordingClient(
        events,
        probe_cwd=tmp_path.resolve(),
        overrides={"modelProvider/capabilities/read": capabilities},
    )
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )

    await runtime.start()

    health = runtime.health()
    assert health.state is RuntimeState.DEGRADED
    assert not health.image_generation
    assert health.last_error == "capabilities_probe_failed"


def _skill_result(probe_cwd: Path, skills: object, *, cwd: str | None = None) -> dict[str, object]:
    return {
        "data": [
            {
                "cwd": str(probe_cwd) if cwd is None else cwd,
                "errors": [],
                "skills": skills,
            }
        ]
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "skills_result_factory",
    [
        lambda cwd: _skill_result(
            cwd, [{"name": "imagegen", "path": str(cwd / "skill"), "enabled": False}]
        ),
        lambda cwd: _skill_result(cwd, []),
        lambda cwd: _skill_result(
            cwd,
            [
                {"name": "imagegen", "path": str(cwd / "one"), "enabled": True},
                {"name": "imagegen", "path": str(cwd / "two"), "enabled": True},
            ],
        ),
        lambda cwd: _skill_result(
            cwd, [{"name": "imagegen", "path": "relative/SKILL.md", "enabled": True}]
        ),
        lambda cwd: _skill_result(
            cwd,
            [{"name": "imagegen", "path": str(cwd / "skill"), "enabled": True}],
            cwd=str(cwd / "other"),
        ),
        lambda cwd: {
            "data": [
                {
                    "cwd": str(cwd),
                    "errors": [],
                    "skills": [
                        {"name": "imagegen", "path": str(cwd / "one"), "enabled": True}
                    ],
                },
                {
                    "cwd": str(cwd),
                    "errors": [],
                    "skills": [
                        {"name": "imagegen", "path": str(cwd / "two"), "enabled": True}
                    ],
                },
            ]
        },
        lambda cwd: {
            "data": [
                {
                    "cwd": str(cwd),
                    "errors": ["failed to load"],
                    "skills": [
                        {"name": "imagegen", "path": str(cwd / "skill"), "enabled": True}
                    ],
                }
            ]
        },
    ],
)
async def test_invalid_imagegen_skill_probe_degrades(
    tmp_path: Path,
    skills_result_factory: Callable[[Path], dict[str, object]],
) -> None:
    events: list[tuple[object, ...]] = []
    probe_cwd = tmp_path.resolve()
    client = _RecordingClient(
        events,
        probe_cwd=probe_cwd,
        overrides={"skills/list": skills_result_factory(probe_cwd)},
    )
    runtime = _runtime_with_client(_client_factory_for(client), probe_cwd=probe_cwd)

    await runtime.start()

    health = runtime.health()
    assert health.state is RuntimeState.DEGRADED
    assert not health.imagegen_skill_ready
    assert health.last_error == "skills_probe_failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("initialize_result", "expected_version"),
    [
        ({"userAgent": "codex-cli/0.146 Codex Desktop/2.3.4 extra"}, "2.3.4"),
        ({"userAgent": "Codex Desktop/"}, None),
        ({"userAgent": "prefixCodex Desktop/9.9.9"}, None),
        ({"userAgent": "Codex Desktop/account@example.invalid/Users/private"}, None),
        ({"userAgent": f"Codex Desktop/{'x' * 65}"}, None),
        ({"userAgent": 146}, None),
        ({}, None),
    ],
)
async def test_initialize_only_retains_desktop_version_token_without_degrading(
    tmp_path: Path,
    initialize_result: dict[str, object],
    expected_version: str | None,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _RecordingClient(
        events,
        probe_cwd=tmp_path.resolve(),
        overrides={"initialize": initialize_result},
    )
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )

    await runtime.start()

    health = runtime.health()
    assert health.state is RuntimeState.READY
    assert health.app_server_version == expected_version
    assert "userAgent" not in repr(runtime.__dict__)
    assert "codex-cli/0.146 Codex Desktop/2.3.4 extra" not in repr(runtime.__dict__)
    await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "version_result",
    [
        _completed_version(stdout=b"codex-cli 0.146.0\nextra\n"),
        _completed_version(stdout=b"codex 0.146.0\n"),
        _completed_version(stdout=b"codex-cli\n"),
        _completed_version(stdout=b"codex-cli /Users/private/token\n"),
        _completed_version(stdout=b"codex-cli account@example.invalid\n"),
        _completed_version(stdout=b"codex-cli " + b"x" * 65 + b"\n"),
        _completed_version(stdout=b"codex-cli 0.146.0 " + b"x" * 256),
        _completed_version(stderr=b"x" * 257),
        _completed_version(stdout=b"\xff\n"),
    ],
)
async def test_invalid_version_output_degrades_and_raw_output_is_not_retained(
    tmp_path: Path, version_result: subprocess.CompletedProcess[bytes]
) -> None:
    async def version_runner(**kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return version_result

    async def forbidden_factory(**kwargs: object) -> _RecordingClient:
        raise AssertionError("client must not be spawned")

    runtime = _runtime_with_client(
        forbidden_factory,
        probe_cwd=tmp_path.resolve(),
        version_runner=version_runner,
    )

    await runtime.start()

    health = runtime.health()
    assert health.state is RuntimeState.DEGRADED
    assert health.cli_version is None
    assert health.last_error == "version_probe_failed"
    retained = repr(runtime.__dict__)
    assert repr(version_result.stdout) not in retained
    assert repr(version_result.stderr) not in retained


@pytest.mark.asyncio
async def test_version_runner_timeout_degrades_without_spawning_client(tmp_path: Path) -> None:
    async def timed_out_version(**kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise TimeoutError("raw timeout secret")

    async def forbidden_factory(**kwargs: object) -> _RecordingClient:
        raise AssertionError("client must not be spawned")

    runtime = _runtime_with_client(
        forbidden_factory,
        probe_cwd=tmp_path.resolve(),
        version_runner=timed_out_version,
    )

    await runtime.start()

    assert runtime.health().state is RuntimeState.DEGRADED
    assert runtime.health().last_error == "version_probe_failed"
    assert "raw timeout secret" not in repr(runtime.__dict__)


@pytest.mark.asyncio
async def test_default_runner_and_fake_support_exact_long_lived_cli_contract(
    tmp_path: Path,
) -> None:
    fake_path = (Path("tests/fakes/codex_app_server.py")).resolve()
    command = tmp_path / "codex executable with spaces"
    command.write_text(
        f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(fake_path)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    command.chmod(0o700)
    runtime = runtime_module.CodexRuntime(
        command=str(command),
        startup_timeout_seconds=2.0,
        max_concurrent_turns=1,
        probe_cwd=Path.cwd().resolve(),
    )

    await runtime.start()

    health = runtime.health()
    assert health.state is RuntimeState.READY
    assert health.process_alive
    assert health.cli_version == "0.146.0"
    assert health.app_server_version == "0.146.0"
    assert health.imagegen_skill_ready
    await runtime.close()
    assert runtime.health().state is RuntimeState.STOPPED


class _FakeWaitProcess:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self._exited = asyncio.Event()

    async def wait(self) -> int:
        await self._exited.wait()
        assert self.returncode is not None
        return self.returncode

    def exit(self, returncode: int) -> None:
        self.returncode = returncode
        self._exited.set()


class _SupervisedClient(_RecordingClient):
    def __init__(self, events: list[tuple[object, ...]], *, probe_cwd: Path) -> None:
        super().__init__(events, probe_cwd=probe_cwd)
        del self.process_alive
        self._process = _FakeWaitProcess()


class _TransportSupervisedClient(_SupervisedClient):
    def __init__(self, events: list[tuple[object, ...]], *, probe_cwd: Path) -> None:
        super().__init__(events, probe_cwd=probe_cwd)
        self.transport_retired = asyncio.Event()
        self._stdout_task = asyncio.create_task(self.transport_retired.wait())

    async def close(self) -> None:
        if not self._stdout_task.done():
            self._stdout_task.cancel()
        await asyncio.gather(self._stdout_task, return_exceptions=True)
        await super().close()


@pytest.mark.asyncio
async def test_ready_runtime_supervises_unexpected_child_exit_and_retires_it(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _SupervisedClient(events, probe_cwd=tmp_path.resolve())
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    assert runtime.health().state is RuntimeState.READY

    client._process.exit(19)
    for _ in range(20):
        if runtime.health().state is RuntimeState.DEGRADED:
            break
        await asyncio.sleep(0)

    health = runtime.health()
    assert health.state is RuntimeState.DEGRADED
    assert not health.process_alive
    assert health.last_error == "app_server_exited"
    assert health.retire_count == 1
    assert client.close_count == 1
    await runtime.close()
    assert client.close_count == 1


@pytest.mark.asyncio
async def test_ready_runtime_supervises_transport_retirement_while_child_is_alive(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _TransportSupervisedClient(events, probe_cwd=tmp_path.resolve())
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    assert runtime.health().process_alive

    client.transport_retired.set()
    for _ in range(20):
        if runtime.health().retire_count == 1:
            break
        await asyncio.sleep(0)

    health = runtime.health()
    assert health.state is RuntimeState.DEGRADED
    assert not health.process_alive
    assert health.last_error == "app_server_transport_retired"
    assert health.retire_count == 1
    assert client._process.returncode is None


class _CancellationBlockingProcess:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.wait_started = asyncio.Event()
        self.cancellation_cleanup_started = asyncio.Event()
        self.release_cancellation_cleanup = asyncio.Event()

    async def wait(self) -> int:
        self.wait_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.cancellation_cleanup_started.set()
            await self.release_cancellation_cleanup.wait()
        return 0


class _CancellationBlockingSupervisedClient(_RecordingClient):
    def __init__(self, events: list[tuple[object, ...]], *, probe_cwd: Path) -> None:
        super().__init__(events, probe_cwd=probe_cwd)
        del self.process_alive
        self._process = _CancellationBlockingProcess()


@pytest.mark.asyncio
async def test_close_cancellation_waits_for_supervisor_and_client_cleanup(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _CancellationBlockingSupervisedClient(
        events, probe_cwd=tmp_path.resolve()
    )
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    await asyncio.wait_for(client._process.wait_started.wait(), timeout=1)
    supervisor = runtime._supervisor_task
    assert supervisor is not None
    close_task = asyncio.create_task(runtime.close())
    await asyncio.wait_for(
        client._process.cancellation_cleanup_started.wait(), timeout=1
    )

    close_task.cancel()
    await asyncio.sleep(0)
    returned_before_supervisor_cleanup = close_task.done()
    client._process.release_cancellation_cleanup.set()
    with pytest.raises(asyncio.CancelledError):
        await close_task

    health = runtime.health()
    assert not returned_before_supervisor_cleanup
    assert supervisor.done()
    assert runtime._supervisor_task is None
    assert health.state is RuntimeState.STOPPED
    assert not health.process_alive
    assert health.retire_count == 1
    assert client.close_count == 1


class _BlockingVersionStream:
    def __init__(self) -> None:
        self.read_started = asyncio.Event()

    async def read(self, size: int) -> bytes:
        self.read_started.set()
        await asyncio.Event().wait()
        return b""


class _CancellationBlockingVersionProcess:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stdout = _BlockingVersionStream()
        self.stderr = _BlockingVersionStream()
        self.initial_wait_started = asyncio.Event()
        self.reap_wait_started = asyncio.Event()
        self.release_reap = asyncio.Event()
        self.wait_count = 0
        self.terminate_count = 0
        self.kill_count = 0

    async def wait(self) -> int:
        self.wait_count += 1
        if self.wait_count == 1:
            self.initial_wait_started.set()
            await asyncio.Event().wait()
        self.reap_wait_started.set()
        await self.release_reap.wait()
        self.returncode = -15
        return self.returncode

    def terminate(self) -> None:
        self.terminate_count += 1

    def kill(self) -> None:
        self.kill_count += 1


@pytest.mark.asyncio
async def test_repeated_cancellation_drains_version_process_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _CancellationBlockingVersionProcess()

    async def create_process(*args: object, **kwargs: object) -> object:
        return process

    monkeypatch.setattr(runtime_module.asyncio, "create_subprocess_exec", create_process)
    runner = asyncio.create_task(
        runtime_module._run_version_command(
            argv=["codex", "--version"],
            env={"PATH": "/safe/bin"},
            timeout_seconds=5,
            max_output_bytes=256,
        )
    )
    await asyncio.wait_for(process.initial_wait_started.wait(), timeout=1)

    runner.cancel()
    await asyncio.wait_for(process.reap_wait_started.wait(), timeout=1)
    runner.cancel()
    runner.cancel()
    await asyncio.sleep(0)
    returned_before_reap = runner.done()
    process.release_reap.set()
    with pytest.raises(asyncio.CancelledError):
        await runner

    assert not returned_before_reap
    assert process.returncode == -15
    assert process.wait_count == 2
    assert process.terminate_count == 1
    assert process.kill_count == 0


class _OversizedVersionStream:
    async def read(self, size: int) -> bytes:
        return b"x" * size


@pytest.mark.asyncio
async def test_cancellation_during_failed_version_cleanup_takes_precedence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    process = _CancellationBlockingVersionProcess()
    process.stdout = _OversizedVersionStream()

    async def create_process(*args: object, **kwargs: object) -> object:
        return process

    async def forbidden_client(**kwargs: object) -> _RecordingClient:
        raise AssertionError("app-server must not spawn after a failed version probe")

    monkeypatch.setattr(runtime_module.asyncio, "create_subprocess_exec", create_process)
    runtime = runtime_module.CodexRuntime(
        command="codex",
        startup_timeout_seconds=5.0,
        max_concurrent_turns=1,
        probe_cwd=tmp_path.resolve(),
        client_factory=forbidden_client,
    )
    start_task = asyncio.create_task(runtime.start())
    await asyncio.wait_for(process.reap_wait_started.wait(), timeout=1)

    start_task.cancel()
    await asyncio.sleep(0)
    returned_before_reap = start_task.done()
    process.release_reap.set()
    with pytest.raises(asyncio.CancelledError):
        await start_task

    health = runtime.health()
    assert not returned_before_reap
    assert process.returncode == -15
    assert process.wait_count == 2
    assert health.state is RuntimeState.DEGRADED
    assert health.last_error == "startup_cancelled"
    assert health.initialized_at is None


class _FailingCleanupVersionProcess(_CancellationBlockingVersionProcess):
    async def wait(self) -> int:
        self.wait_count += 1
        if self.wait_count == 1:
            self.initial_wait_started.set()
            await asyncio.Event().wait()
        self.reap_wait_started.set()
        await self.release_reap.wait()
        self.returncode = -15
        raise RuntimeError("/Users/private cleanup wait secret")


@pytest.mark.asyncio
async def test_cancellation_wins_when_failed_version_cleanup_also_raises(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    process = _FailingCleanupVersionProcess()
    process.stdout = _OversizedVersionStream()

    async def create_process(*args: object, **kwargs: object) -> object:
        return process

    async def forbidden_client(**kwargs: object) -> _RecordingClient:
        raise AssertionError("app-server must not spawn after a failed version probe")

    monkeypatch.setattr(runtime_module.asyncio, "create_subprocess_exec", create_process)
    runtime = runtime_module.CodexRuntime(
        command="codex",
        startup_timeout_seconds=5.0,
        max_concurrent_turns=1,
        probe_cwd=tmp_path.resolve(),
        client_factory=forbidden_client,
    )
    start_task = asyncio.create_task(runtime.start())
    await asyncio.wait_for(process.reap_wait_started.wait(), timeout=1)

    start_task.cancel()
    process.release_reap.set()
    with pytest.raises(asyncio.CancelledError):
        await start_task

    health = runtime.health()
    assert process.returncode == -15
    assert process.wait_count == 2
    assert health.state is RuntimeState.DEGRADED
    assert health.last_error == "startup_cancelled"
    assert "/Users/private" not in repr((health, runtime.__dict__))


@pytest.mark.asyncio
async def test_cancelled_cleanup_task_returns_outcome_without_spinning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleanup = asyncio.create_task(asyncio.Event().wait())
    cleanup.cancel()
    await asyncio.gather(cleanup, return_exceptions=True)
    real_shield = runtime_module.asyncio.shield
    shield_calls = 0

    def guarded_shield(future: asyncio.Future[object]) -> asyncio.Future[object]:
        nonlocal shield_calls
        shield_calls += 1
        if shield_calls > 1:
            raise AssertionError("cleanup drain spun after its task was cancelled")
        return real_shield(future)

    monkeypatch.setattr(runtime_module.asyncio, "shield", guarded_shield)

    outcome = await runtime_module._drain_cleanup_task(cleanup)

    assert shield_calls <= 1
    assert outcome.caller_cancellation is None
    assert outcome.cleanup_cancelled
    assert outcome.cleanup_exception is None


class _SelfCancellingCloseClient(_RecordingClient):
    async def close(self) -> None:
        current = asyncio.current_task()
        assert current is not None
        current.cancel()
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_self_cancelled_client_close_fails_retirement_without_spinning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _SelfCancellingCloseClient(events, probe_cwd=tmp_path.resolve())
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    real_shield = runtime_module.asyncio.shield
    shield_calls = 0

    def guarded_shield(future: asyncio.Future[object]) -> asyncio.Future[object]:
        nonlocal shield_calls
        shield_calls += 1
        if shield_calls > 1:
            raise AssertionError("retirement spun after client.close() cancelled itself")
        return real_shield(future)

    monkeypatch.setattr(runtime_module.asyncio, "shield", guarded_shield)

    retired = await runtime._retire(client)

    assert not retired
    assert shield_calls == 1
    assert runtime._client is client
    assert runtime.health().retire_count == 0


class _ProcessLookupRaceProcess:
    def __init__(self, *, returncode: int | None) -> None:
        self.returncode = returncode
        self.wait_count = 0
        self.terminate_count = 0

    async def wait(self) -> int:
        self.wait_count += 1
        self.returncode = 0
        return 0

    def terminate(self) -> None:
        self.terminate_count += 1
        raise ProcessLookupError


@pytest.mark.asyncio
@pytest.mark.parametrize("returncode", [None, 0])
async def test_version_cleanup_always_reaps_exit_and_process_lookup_races(
    returncode: int | None,
) -> None:
    process = _ProcessLookupRaceProcess(returncode=returncode)

    await runtime_module._stop_version_process(process)

    assert process.wait_count == 1
    assert process.terminate_count == (1 if returncode is None else 0)


class _A5ManualClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


class _A5TurnScript:
    def __init__(
        self,
        *,
        outcome: str = "completed",
        delay: float = 0.02,
        thread_start_phase: str = "return",
        turn_start_phase: str = "return",
        terminal_on_interrupt: bool = False,
        request_advances: Mapping[str, float] | None = None,
        turn_response: object | None = None,
        turn_exception: BaseException | None = None,
    ) -> None:
        self.outcome = outcome
        self.delay = delay
        self.thread_start_phase = thread_start_phase
        self.turn_start_phase = turn_start_phase
        self.terminal_on_interrupt = terminal_on_interrupt
        self.request_advances = dict(request_advances or {})
        self.turn_response = turn_response
        self.turn_exception = turn_exception
        self.business_started = asyncio.Event()
        self.terminal_started = asyncio.Event()
        self.interrupt_seen = asyncio.Event()
        self.write_seen = asyncio.Event()
        self.release_after_write = asyncio.Event()
        self.terminal = asyncio.Event()


class _A5Subscription:
    def __init__(
        self,
        client: "_A5TurnClient",
        thread_id: str,
        kind: str,
    ) -> None:
        self.client = client
        self.thread_id = thread_id
        self.kind = kind
        self.turn_id: str | None = None
        self.script: _A5TurnScript | None = None
        self.closed = False

    def bind_turn_id(self, turn_id: str) -> None:
        self.client.events.append(("bind", self.thread_id, turn_id))
        self.turn_id = turn_id

    async def wait_completed(
        self,
        *,
        timeout_seconds: float,
        allowed_item_types: set[str] | frozenset[str],
    ) -> CompletedTurn:
        script = self.script
        assert script is not None
        assert self.turn_id is not None
        self.client.events.append(
            ("wait_completed", self.kind, timeout_seconds, frozenset(allowed_item_types))
        )
        script.business_started.set()
        self.client.active[self.kind] += 1
        self.client.max_active[self.kind] = max(
            self.client.max_active[self.kind], self.client.active[self.kind]
        )
        self.client.max_total_active = max(
            self.client.max_total_active, sum(self.client.active.values())
        )
        if all(self.client.active.values()):
            self.client.cross_lane_overlap.set()
        try:
            if script.outcome == "hang":
                await script.terminal.wait()
            else:
                await asyncio.sleep(script.delay)
            if script.outcome == "policy":
                raise _CodexTurnPolicyError("synthetic typed policy")
            if script.outcome == "failed":
                script.terminal.set()
                raise _CodexTurnTerminalError("synthetic typed terminal")
            script.terminal.set()
            item_type = "imageGeneration" if self.kind == "image" else "agentMessage"
            return CompletedTurn(
                self.thread_id,
                self.turn_id,
                ({"id": f"item-{self.turn_id}", "type": item_type},),
            )
        finally:
            self.client.active[self.kind] -= 1

    async def wait_terminal(self, *, timeout_seconds: float) -> dict[str, Any]:
        script = self.script
        assert script is not None
        assert self.turn_id is not None
        self.client.events.append(
            ("wait_terminal", self.kind, timeout_seconds, self.turn_id)
        )
        script.terminal_started.set()
        await asyncio.wait_for(
            asyncio.shield(script.terminal.wait()), timeout=timeout_seconds
        )
        return {
            "method": "turn/completed",
            "params": {
                "threadId": self.thread_id,
                "turnId": self.turn_id,
                "turn": {"status": "completed"},
            },
        }

    def close(self) -> None:
        self.closed = True
        self.client.events.append(("subscription_close", self.thread_id))


class _A5TurnClient(_RecordingClient):
    def __init__(
        self,
        events: list[tuple[object, ...]],
        *,
        probe_cwd: Path,
        scripts: Sequence[_A5TurnScript] = (),
        clock: _A5ManualClock | None = None,
        overrides: Mapping[str, object] | None = None,
        thread_response: object | None = None,
    ) -> None:
        super().__init__(events, probe_cwd=probe_cwd, overrides=overrides)
        self.events = events
        self.scripts = list(scripts)
        self.clock = clock
        self.thread_response = thread_response
        self.thread_count = 0
        self.turn_start_count = 0
        self.interrupt_count = 0
        self.terminate_count = 0
        self.subscriptions: dict[str, _A5Subscription] = {}
        self.thread_kinds: dict[str, str] = {}
        self.active = {"behavior": 0, "image": 0}
        self.max_active = {"behavior": 0, "image": 0}
        self.max_total_active = 0
        self.cross_lane_overlap = asyncio.Event()
        self.background: set[asyncio.Task[None]] = set()

    async def request(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        if method not in {"thread/start", "turn/interrupt"}:
            return await super().request(method, params, timeout_seconds=timeout_seconds)
        self.events.append(("request", method, dict(params), timeout_seconds))
        if method == "thread/start":
            self.thread_count += 1
            script = self.scripts[self.thread_count - 1]
            sandbox = params.get("sandbox")
            kind = "image" if sandbox == "workspace-write" else "behavior"
            thread_id = f"thread-{self.thread_count}-{kind}"
            self.thread_kinds[thread_id] = kind
            if self.clock is not None:
                self.clock.value += script.request_advances.get("thread/start", 0.0)
            if script.thread_start_phase == "hang":
                await asyncio.Event().wait()
            if self.thread_response is not None:
                assert isinstance(self.thread_response, dict)
                return self.thread_response
            return {"thread": {"id": thread_id}}

        self.interrupt_count += 1
        thread_id = params.get("threadId")
        turn_id = params.get("turnId")
        assert isinstance(thread_id, str)
        subscription = self.subscriptions[thread_id]
        assert subscription.turn_id == turn_id
        script = subscription.script
        assert script is not None
        script.interrupt_seen.set()
        if script.terminal_on_interrupt:
            task = asyncio.create_task(self._complete_after_interrupt(script))
            self.background.add(task)
            task.add_done_callback(self.background.discard)
        return {}

    async def _request_with_write_receipt(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float,
        write_receipt: asyncio.Event,
    ) -> dict[str, Any]:
        assert method == "turn/start"
        self.turn_start_count += 1
        self.events.append(("request", method, dict(params), timeout_seconds))
        script = self.scripts[self.turn_start_count - 1]
        thread_id = params.get("threadId")
        assert isinstance(thread_id, str)
        subscription = self.subscriptions[thread_id]
        subscription.script = script
        if self.clock is not None:
            self.clock.value += script.request_advances.get("turn/start", 0.0)
        if script.turn_start_phase == "before_write":
            await asyncio.Event().wait()
        if script.turn_start_phase == "before_write_error":
            assert script.turn_exception is not None
            raise script.turn_exception
        write_receipt.set()
        script.write_seen.set()
        if script.turn_start_phase == "after_write":
            await asyncio.Event().wait()
        if script.turn_start_phase == "after_write_gate":
            await script.release_after_write.wait()
        if script.turn_exception is not None:
            raise script.turn_exception
        if script.turn_response is not None:
            assert isinstance(script.turn_response, dict)
            return script.turn_response
        return {"turn": {"id": f"turn-{self.turn_start_count}"}}

    def register_turn(self, thread_id: str) -> _A5Subscription:
        kind = self.thread_kinds[thread_id]
        subscription = _A5Subscription(self, thread_id, kind)
        self.subscriptions[thread_id] = subscription
        self.events.append(("register", thread_id))
        return subscription

    async def _complete_after_interrupt(self, script: _A5TurnScript) -> None:
        await asyncio.sleep(script.delay)
        script.terminal.set()

    async def close(self) -> None:
        await super().close()
        for task in tuple(self.background):
            if not task.done():
                task.cancel()
        await asyncio.gather(*tuple(self.background), return_exceptions=True)

    async def terminate(self, *, grace_seconds: float) -> None:
        self.events.append(("terminate", grace_seconds))
        self.terminate_count += 1
        await self.close()


def _a5_runtime(
    client_factory: Callable[..., Awaitable[_RecordingClient]],
    *,
    probe_cwd: Path,
    max_concurrent_turns: int = 2,
    observation_sink: Callable[[object], None] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    interrupt_grace_seconds: float = 0.05,
) -> Any:
    async def healthy_version(
        **kwargs: object,
    ) -> subprocess.CompletedProcess[bytes]:
        return _completed_version()

    return runtime_module.CodexRuntime(
        command="codex",
        startup_timeout_seconds=1.0,
        max_concurrent_turns=max_concurrent_turns,
        probe_cwd=probe_cwd,
        version_runner=healthy_version,
        client_factory=client_factory,
        monotonic=monotonic,
        observation_sink=observation_sink,
        interrupt_grace_seconds=interrupt_grace_seconds,
    )


def test_deadline_uses_injected_monotonic_clock_and_clamps_at_zero() -> None:
    clock = _A5ManualClock()
    deadline = runtime_module.Deadline.after(7.5, now=clock)

    assert deadline.expires_at == 7.5
    assert deadline.remaining(now=clock) == 7.5
    clock.value = 2.25
    assert deadline.remaining(now=clock) == 5.25
    clock.value = 99
    assert deadline.remaining(now=clock) == 0


def test_turn_observation_is_frozen_with_the_exact_safe_contract() -> None:
    value = runtime_module.TurnObservation(
        request_id=7,
        task_kind="behavior",
        thread_id_digest="0123456789ab",
        turn_id_digest="abcdef012345",
        elapsed_ms=12.5,
        outcome="completed",
        error_category=None,
    )

    assert dataclasses.is_dataclass(value)
    assert value.__dataclass_params__.frozen
    assert tuple(value.__dataclass_fields__) == (
        "request_id",
        "task_kind",
        "thread_id_digest",
        "turn_id_digest",
        "elapsed_ms",
        "outcome",
        "error_category",
    )


@pytest.mark.asyncio
async def test_structured_turn_uses_exact_0146_shapes_shared_budget_and_caps(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    clock = _A5ManualClock()
    script = _A5TurnScript(
        request_advances={"thread/start": 4.0, "turn/start": 3.0}
    )
    client = _A5TurnClient(
        events, probe_cwd=tmp_path.resolve(), scripts=[script], clock=clock
    )
    observations: list[object] = []
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
        monotonic=clock,
    )
    await runtime.start()

    result = await runtime.run_structured_turn(
        prompt="return synthetic JSON",
        output_schema={"type": "object"},
        timeout_seconds=30,
        model="",
    )

    thread_request = next(
        event for event in events if event[:2] == ("request", "thread/start")
    )
    turn_request = next(
        event for event in events if event[:2] == ("request", "turn/start")
    )
    wait = next(event for event in events if event[0] == "wait_completed")
    thread_params = thread_request[2]
    assert isinstance(thread_params, dict)
    task_root = Path(thread_params["cwd"])
    assert thread_params == {
        "cwd": str(task_root),
        "ephemeral": True,
        "approvalPolicy": "never",
        "sandbox": "read-only",
        "dynamicTools": [],
        "environments": [],
        "runtimeWorkspaceRoots": [str(task_root)],
        "developerInstructions": (
            "Do not call tools, commands, files, URLs, MCP servers, subagents, "
            "or image generation. Return only the requested JSON object."
        ),
    }
    assert "model" not in thread_params
    assert thread_request[3] == 15
    assert turn_request[2] == {
        "threadId": result.thread_id,
        "input": [{"type": "text", "text": "return synthetic JSON"}],
        "outputSchema": {"type": "object"},
        "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
    }
    assert turn_request[3] == 10
    assert wait[2] == pytest.approx(23.05)
    assert wait[3] == frozenset({"userMessage", "agentMessage", "reasoning"})
    assert not task_root.exists()
    assert len(observations) == 1
    observation = observations[0]
    assert observation.outcome == "completed"
    assert observation.thread_id_digest == hashlib.sha256(
        result.thread_id.encode()
    ).hexdigest()[:12]
    assert observation.turn_id_digest == hashlib.sha256(
        result.turn_id.encode()
    ).hexdigest()[:12]
    assert result.thread_id not in repr(observation)
    assert result.turn_id not in repr(observation)
    await runtime.close()


@pytest.mark.asyncio
async def test_structured_nonempty_model_is_sent_and_response_ids_fail_closed(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    scripts = [_A5TurnScript(turn_response={"turn": {"id": ""}})]
    client = _A5TurnClient(events, probe_cwd=tmp_path.resolve(), scripts=scripts)
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()

    with pytest.raises(CodexTurnFailed):
        await runtime.run_structured_turn(
            prompt="bad ID",
            output_schema={},
            timeout_seconds=0.2,
            model="gpt-codex-local",
        )

    thread_params = next(
        event[2]
        for event in events
        if event[:2] == ("request", "thread/start")
    )
    assert thread_params["model"] == "gpt-codex-local"
    assert runtime.health().state is RuntimeState.DEGRADED
    assert client.terminate_count == 1
    assert client.turn_start_count == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_image_turn_uses_discovered_skill_and_exact_workspace_policy(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _A5TurnClient(
        events,
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript()],
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    task_dir = tmp_path / "image task"
    task_dir.mkdir()
    local_image = task_dir / "reference.png"
    local_image.write_bytes(b"synthetic")

    result = await runtime.run_image_turn(
        prompt="draw a synthetic pet",
        task_dir=task_dir,
        local_image=local_image,
        timeout_seconds=0.2,
    )

    thread_request = next(
        event for event in events if event[:2] == ("request", "thread/start")
    )
    turn_request = next(
        event for event in events if event[:2] == ("request", "turn/start")
    )
    resolved_root = task_dir.resolve()
    skill_path = tmp_path.resolve() / "skills" / "imagegen" / "SKILL.md"
    assert thread_request[2] == {
        "cwd": str(resolved_root),
        "ephemeral": True,
        "approvalPolicy": "never",
        "sandbox": "workspace-write",
        "dynamicTools": [],
        "environments": [],
        "runtimeWorkspaceRoots": [str(resolved_root)],
        "developerInstructions": (
            "Use only the selected native imagegen capability; do not run commands, "
            "change files through agent tools, access URLs/MCP, invoke dynamic tools "
            "or create subagents."
        ),
    }
    assert turn_request[2] == {
        "threadId": result.thread_id,
        "input": [
            {"type": "skill", "name": "imagegen", "path": str(skill_path)},
            {"type": "text", "text": "draw a synthetic pet"},
            {"type": "localImage", "path": str(local_image.resolve()), "detail": "original"},
        ],
        "sandboxPolicy": {
            "type": "workspaceWrite",
            "writableRoots": [str(resolved_root)],
            "networkAccess": False,
            "excludeSlashTmp": True,
            "excludeTmpdirEnvVar": True,
        },
    }
    wait = next(event for event in events if event[0] == "wait_completed")
    assert wait[3] == frozenset(
        {"userMessage", "agentMessage", "reasoning", "imageGeneration"}
    )
    await runtime.close()


async def _wait_for_runtime_state(
    runtime: Any, state: RuntimeState, *, timeout: float = 0.4
) -> None:
    async with asyncio.timeout(timeout):
        while runtime.health().state is not state:
            await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_behavior_deadline_returns_immediately_and_cleanup_owns_cwd_and_lane(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    scripts = [_A5TurnScript(outcome="hang"), _A5TurnScript()]
    client = _A5TurnClient(events, probe_cwd=tmp_path.resolve(), scripts=scripts)
    observations: list[object] = []
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
        interrupt_grace_seconds=0.08,
    )
    await runtime.start()

    started = time.monotonic()
    with pytest.raises(CodexTurnTimeout):
        await runtime.run_structured_turn(
            prompt="deadline secret prompt",
            output_schema={},
            timeout_seconds=0.02,
        )
    elapsed = time.monotonic() - started
    task_root = Path(
        next(
            event[2]["cwd"]
            for event in events
            if event[:2] == ("request", "thread/start")
        )
    )
    assert elapsed < 0.07
    assert task_root.exists()
    assert runtime._cleanup_tasks
    await asyncio.wait_for(scripts[0].interrupt_seen.wait(), timeout=0.05)
    assert client.interrupt_count == 1
    interrupt = next(
        event for event in events if event[:2] == ("request", "turn/interrupt")
    )
    assert interrupt[2] == {
        "threadId": "thread-1-behavior",
        "turnId": "turn-1",
    }

    with pytest.raises(CodexTurnTimeout):
        await runtime.run_structured_turn(
            prompt="must wait for same lane",
            output_schema={},
            timeout_seconds=0.02,
        )
    assert client.thread_count == 1

    await _wait_for_runtime_state(runtime, RuntimeState.DEGRADED)
    await asyncio.sleep(0)
    assert client.terminate_count == 1
    assert not task_root.exists()
    assert not runtime._cleanup_tasks
    assert len(observations) == 2
    assert [observation.request_id for observation in observations] == [1, 2]
    assert all(observation.outcome == "timeout" for observation in observations)
    assert all(
        observation.error_category == "deadline_exceeded"
        for observation in observations
    )
    assert "deadline secret prompt" not in repr(observations)
    await runtime.close()


@pytest.mark.asyncio
async def test_policy_interrupt_terminal_keeps_runtime_ready_and_releases_lane(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    scripts = [
        _A5TurnScript(
            outcome="policy", delay=0.02, terminal_on_interrupt=True
        ),
        _A5TurnScript(),
    ]
    client = _A5TurnClient(events, probe_cwd=tmp_path.resolve(), scripts=scripts)
    observations: list[object] = []
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
        interrupt_grace_seconds=0.08,
    )
    await runtime.start()

    with pytest.raises(CodexPolicyViolation):
        await runtime.run_structured_turn(
            prompt="forbidden",
            output_schema={},
            timeout_seconds=0.2,
    )
    await asyncio.wait_for(scripts[0].terminal.wait(), timeout=0.1)
    async with asyncio.timeout(0.05):
        while runtime._cleanup_tasks:
            await asyncio.sleep(0)
    assert runtime.health().state is RuntimeState.READY
    assert runtime.health().retire_count == 0
    assert len(observations) == 1
    assert observations[0].outcome == "policy_violation"
    assert observations[0].error_category == "policy_violation"

    completed = await runtime.run_structured_turn(
        prompt="next turn",
        output_schema={},
        timeout_seconds=0.2,
    )
    assert completed.turn_id == "turn-2"
    assert client.thread_count == 2
    assert len(observations) == 2
    await runtime.close()


@pytest.mark.asyncio
async def test_policy_without_terminal_retires_generation_after_grace(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    script = _A5TurnScript(outcome="policy", delay=0.02)
    client = _A5TurnClient(events, probe_cwd=tmp_path.resolve(), scripts=[script])
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        interrupt_grace_seconds=0.05,
    )
    await runtime.start()

    with pytest.raises(CodexPolicyViolation):
        await runtime.run_structured_turn(
            prompt="forbidden started only",
            output_schema={},
            timeout_seconds=0.2,
        )
    assert runtime.health().state is RuntimeState.READY
    await _wait_for_runtime_state(runtime, RuntimeState.DEGRADED)
    assert client.interrupt_count == 1
    assert client.terminate_count == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_turn_start_timeout_retires_only_when_jsonl_was_written(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    scripts = [
        _A5TurnScript(turn_start_phase="before_write"),
        _A5TurnScript(),
        _A5TurnScript(turn_start_phase="after_write"),
    ]
    client = _A5TurnClient(events, probe_cwd=tmp_path.resolve(), scripts=scripts)
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()

    with pytest.raises(CodexTurnTimeout):
        await runtime.run_structured_turn(
            prompt="pre-write timeout", output_schema={}, timeout_seconds=0.02
        )
    assert runtime.health().state is RuntimeState.READY
    assert client.terminate_count == 0

    completed = await runtime.run_structured_turn(
        prompt="still healthy", output_schema={}, timeout_seconds=0.2
    )
    assert completed.turn_id == "turn-2"

    with pytest.raises(CodexTurnTimeout):
        await runtime.run_structured_turn(
            prompt="post-write timeout", output_schema={}, timeout_seconds=0.02
        )
    assert runtime.health().state is RuntimeState.DEGRADED
    assert client.terminate_count == 1
    assert client.turn_start_count == 3
    await runtime.close()


@pytest.mark.asyncio
async def test_image_timeout_cleanup_never_depends_on_caller_owned_paths(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _A5TurnClient(
        events,
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript(outcome="hang")],
    )
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        interrupt_grace_seconds=0.05,
    )
    await runtime.start()
    task_dir = tmp_path / "caller-owned"
    task_dir.mkdir()
    local_image = task_dir / "input.png"
    local_image.write_bytes(b"x")

    with pytest.raises(CodexTurnTimeout):
        await runtime.run_image_turn(
            prompt="image timeout",
            task_dir=task_dir,
            local_image=local_image,
            timeout_seconds=0.02,
        )
    local_image.unlink()
    task_dir.rmdir()

    await _wait_for_runtime_state(runtime, RuntimeState.DEGRADED)
    assert not runtime._cleanup_tasks
    await runtime.close()


@pytest.mark.asyncio
async def test_behavior_and_image_lanes_overlap_but_same_lane_serializes(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    first_behavior = _A5TurnScript(outcome="hang")
    image = _A5TurnScript(outcome="hang")
    second_behavior = _A5TurnScript()
    client = _A5TurnClient(
        events,
        probe_cwd=tmp_path.resolve(),
        scripts=[first_behavior, image, second_behavior],
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    image_dir = tmp_path / "overlap-image"
    image_dir.mkdir()

    behavior_task = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="behavior one", output_schema={}, timeout_seconds=0.5
        )
    )
    await asyncio.wait_for(first_behavior.business_started.wait(), timeout=0.1)
    image_task = asyncio.create_task(
        runtime.run_image_turn(
            prompt="image one",
            task_dir=image_dir,
            local_image=None,
            timeout_seconds=0.5,
        )
    )
    await asyncio.wait_for(image.business_started.wait(), timeout=0.1)
    assert client.cross_lane_overlap.is_set()

    queued_behavior = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="behavior two", output_schema={}, timeout_seconds=0.5
        )
    )
    await asyncio.sleep(0.03)
    assert not second_behavior.business_started.is_set()
    assert client.thread_count == 2

    first_behavior.terminal.set()
    await behavior_task
    await asyncio.wait_for(second_behavior.business_started.wait(), timeout=0.1)
    image.terminal.set()
    await asyncio.gather(image_task, queued_behavior)

    assert client.max_active == {"behavior": 1, "image": 1}
    assert client.max_total_active == 2
    await runtime.close()


@pytest.mark.asyncio
async def test_global_compatibility_concurrency_one_serializes_both_lanes(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    behavior = _A5TurnScript(outcome="hang")
    image = _A5TurnScript()
    client = _A5TurnClient(
        events, probe_cwd=tmp_path.resolve(), scripts=[behavior, image]
    )
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        max_concurrent_turns=1,
    )
    await runtime.start()
    image_dir = tmp_path / "global-one"
    image_dir.mkdir()

    behavior_task = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="behavior", output_schema={}, timeout_seconds=0.5
        )
    )
    await asyncio.wait_for(behavior.business_started.wait(), timeout=0.1)
    image_task = asyncio.create_task(
        runtime.run_image_turn(
            prompt="image",
            task_dir=image_dir,
            local_image=None,
            timeout_seconds=0.5,
        )
    )
    await asyncio.sleep(0.03)
    assert not image.business_started.is_set()
    assert client.thread_count == 1

    behavior.terminal.set()
    await behavior_task
    await asyncio.wait_for(image.business_started.wait(), timeout=0.1)
    await image_task
    assert client.max_total_active == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_caller_cancellation_sends_interrupt_then_reraises_and_cleans_in_background(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    script = _A5TurnScript(
        outcome="hang", delay=0.02, terminal_on_interrupt=True
    )
    client = _A5TurnClient(events, probe_cwd=tmp_path.resolve(), scripts=[script])
    observations: list[object] = []
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
    )
    await runtime.start()
    turn = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="cancel secret", output_schema={}, timeout_seconds=0.5
        )
    )
    await asyncio.wait_for(script.business_started.wait(), timeout=0.1)

    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn

    await asyncio.wait_for(script.interrupt_seen.wait(), timeout=0.05)
    assert len(observations) == 1
    assert observations[0].outcome == "cancelled"
    await asyncio.wait_for(script.terminal.wait(), timeout=0.1)
    async with asyncio.timeout(0.05):
        while runtime._cleanup_tasks:
            await asyncio.sleep(0)
    assert runtime.health().state is RuntimeState.READY
    assert len(observations) == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_shutdown_interrupts_both_lanes_with_one_grace_and_no_pending_tasks(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    behavior = _A5TurnScript(outcome="hang")
    image = _A5TurnScript(outcome="hang")
    client = _A5TurnClient(
        events, probe_cwd=tmp_path.resolve(), scripts=[behavior, image]
    )
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        interrupt_grace_seconds=0.05,
    )
    await runtime.start()
    image_dir = tmp_path / "shutdown-image"
    image_dir.mkdir()
    tasks = [
        asyncio.create_task(
            runtime.run_structured_turn(
                prompt="behavior", output_schema={}, timeout_seconds=0.5
            )
        ),
        asyncio.create_task(
            runtime.run_image_turn(
                prompt="image",
                task_dir=image_dir,
                local_image=None,
                timeout_seconds=0.5,
            )
        ),
    ]
    await asyncio.gather(
        behavior.business_started.wait(), image.business_started.wait()
    )

    await runtime.close()
    results = await asyncio.gather(*tasks, return_exceptions=True)

    assert client.interrupt_count == 2
    assert client.terminate_count == 1
    assert all(isinstance(result, CodexUnavailable) for result in results)
    assert runtime.health().state is RuntimeState.STOPPED
    assert not runtime._active_turns
    assert not runtime._cleanup_tasks


@pytest.mark.asyncio
async def test_behavior_retirement_explicitly_fails_overlapping_image_generation(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    behavior = _A5TurnScript(outcome="hang")
    image = _A5TurnScript(outcome="hang")
    client = _A5TurnClient(
        events, probe_cwd=tmp_path.resolve(), scripts=[behavior, image]
    )
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        interrupt_grace_seconds=0.05,
    )
    await runtime.start()
    image_dir = tmp_path / "retire-image"
    image_dir.mkdir()
    behavior_task = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="will time out", output_schema={}, timeout_seconds=0.02
        )
    )
    image_task = asyncio.create_task(
        runtime.run_image_turn(
            prompt="must fail explicitly",
            task_dir=image_dir,
            local_image=None,
            timeout_seconds=0.5,
        )
    )
    await asyncio.wait_for(image.business_started.wait(), timeout=0.1)

    with pytest.raises(CodexTurnTimeout):
        await behavior_task
    with pytest.raises(CodexUnavailable):
        await image_task

    await _wait_for_runtime_state(runtime, RuntimeState.DEGRADED)
    assert runtime.health().state is RuntimeState.DEGRADED
    assert client.terminate_count == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_failed_automatic_recovery_is_consumed_once_and_operator_cycle_resets_it(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    first = _A5TurnClient(
        events,
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript(turn_start_phase="after_write")],
    )
    failed_recovery = _A5TurnClient(
        events,
        probe_cwd=tmp_path.resolve(),
        overrides={"account/read": RuntimeError("private recovery failure")},
    )
    operator_started = _A5TurnClient(
        events,
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript()],
    )
    clients = [first, failed_recovery, operator_started]
    factory_calls = 0
    observations: list[object] = []

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        client = clients[factory_calls]
        factory_calls += 1
        return client

    runtime = _a5_runtime(
        client_factory,
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
    )
    await runtime.start()
    with pytest.raises(CodexTurnTimeout):
        await runtime.run_structured_turn(
            prompt="unknown state", output_schema={}, timeout_seconds=0.02
        )
    assert first.turn_start_count == 1

    with pytest.raises(CodexUnavailable):
        await runtime.run_structured_turn(
            prompt="consume recovery", output_schema={}, timeout_seconds=0.2
        )
    for _ in range(2):
        with pytest.raises(CodexUnavailable):
            await runtime.run_structured_turn(
                prompt="fast fail", output_schema={}, timeout_seconds=0.2
            )
    await runtime.start()
    assert factory_calls == 2
    assert runtime.health().state is RuntimeState.DEGRADED
    assert [observation.outcome for observation in observations] == [
        "timeout",
        "transport_error",
        "transport_error",
        "transport_error",
    ]
    assert [observation.request_id for observation in observations] == [1, 2, 3, 4]
    assert all(
        observation.error_category
        in {"deadline_exceeded", "runtime_unavailable"}
        for observation in observations
    )

    await runtime.close()
    await runtime.start()
    completed = await runtime.run_structured_turn(
        prompt="operator reset", output_schema={}, timeout_seconds=0.2
    )
    assert completed.turn_id == "turn-1"
    assert factory_calls == 3
    await runtime.close()


@pytest.mark.asyncio
async def test_successful_recovery_rearms_only_after_recovered_generation_retires(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    clients = [
        _A5TurnClient(
            events,
            probe_cwd=tmp_path.resolve(),
            scripts=[_A5TurnScript(turn_start_phase="after_write")],
        ),
        _A5TurnClient(
            events,
            probe_cwd=tmp_path.resolve(),
            scripts=[
                _A5TurnScript(),
                _A5TurnScript(turn_start_phase="after_write"),
            ],
        ),
        _A5TurnClient(
            events,
            probe_cwd=tmp_path.resolve(),
            scripts=[_A5TurnScript()],
        ),
    ]
    factory_calls = 0

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        client = clients[factory_calls]
        factory_calls += 1
        return client

    runtime = _a5_runtime(client_factory, probe_cwd=tmp_path.resolve())
    await runtime.start()
    with pytest.raises(CodexTurnTimeout):
        await runtime.run_structured_turn(
            prompt="retire generation one", output_schema={}, timeout_seconds=0.02
        )

    recovered = await runtime.run_structured_turn(
        prompt="recover once", output_schema={}, timeout_seconds=0.2
    )
    assert recovered.turn_id == "turn-1"
    assert factory_calls == 2

    with pytest.raises(CodexTurnTimeout):
        await runtime.run_structured_turn(
            prompt="retire recovered generation", output_schema={}, timeout_seconds=0.02
        )
    final = await runtime.run_structured_turn(
        prompt="second armed recovery", output_schema={}, timeout_seconds=0.2
    )
    assert final.turn_id == "turn-1"
    assert factory_calls == 3
    await runtime.close()


class _FalseyCleanupError(RuntimeError):
    def __bool__(self) -> bool:
        return False


class _FalseyCleanupClient(_RecordingClient):
    async def close(self) -> None:
        raise _FalseyCleanupError("must still count as cleanup failure")


@pytest.mark.asyncio
async def test_falsey_cleanup_exception_is_never_treated_as_success(
    tmp_path: Path,
) -> None:
    client = _FalseyCleanupClient([], probe_cwd=tmp_path.resolve())
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()

    retired = await runtime._retire(client)

    assert not retired
    assert runtime._client is client
    assert runtime.health().retire_count == 0


@pytest.mark.asyncio
async def test_invalid_thread_id_fails_current_call_without_retiring_generation(
    tmp_path: Path,
) -> None:
    client = _A5TurnClient(
        [],
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript()],
        thread_response={"thread": {"id": ""}},
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()

    with pytest.raises(CodexTurnFailed):
        await runtime.run_structured_turn(
            prompt="invalid thread", output_schema={}, timeout_seconds=0.2
        )

    assert runtime.health().state is RuntimeState.READY
    assert client.turn_start_count == 0
    assert client.terminate_count == 0
    await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["before_write", "after_write"])
async def test_turn_start_cancellation_retires_iff_request_was_written(
    tmp_path: Path,
    phase: str,
) -> None:
    script = _A5TurnScript(turn_start_phase=phase)
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[script]
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    task = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="cancel turn start", output_schema={}, timeout_seconds=0.5
        )
    )
    if phase == "after_write":
        await asyncio.wait_for(script.write_seen.wait(), timeout=0.1)
    else:
        async with asyncio.timeout(0.1):
            while client.turn_start_count == 0:
                await asyncio.sleep(0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runtime.health().state is (
        RuntimeState.DEGRADED if phase == "after_write" else RuntimeState.READY
    )
    assert client.terminate_count == (1 if phase == "after_write" else 0)
    assert client.interrupt_count == 0
    await runtime.close()


@pytest.mark.asyncio
async def test_authoritative_failed_terminal_maps_to_turn_failed_without_retirement(
    tmp_path: Path,
) -> None:
    script = _A5TurnScript(outcome="failed")
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[script]
    )
    observations: list[object] = []
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
    )
    await runtime.start()

    with pytest.raises(CodexTurnFailed):
        await runtime.run_structured_turn(
            prompt="terminal secret status", output_schema={}, timeout_seconds=0.2
        )

    assert runtime.health().state is RuntimeState.READY
    assert client.interrupt_count == 0
    assert client.terminate_count == 0
    assert len(observations) == 1
    assert observations[0].outcome == "failed"
    assert observations[0].error_category == "turn_failed"
    assert "secret" not in repr(observations[0])
    await runtime.close()


@pytest.mark.asyncio
async def test_observation_sink_failure_never_overrides_completed_business_result(
    tmp_path: Path,
) -> None:
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[_A5TurnScript()]
    )
    sink_calls = 0

    def broken_sink(observation: object) -> None:
        nonlocal sink_calls
        sink_calls += 1
        raise RuntimeError("private sink failure")

    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        observation_sink=broken_sink,
    )
    await runtime.start()

    result = await runtime.run_structured_turn(
        prompt="sink failure must not matter",
        output_schema={},
        timeout_seconds=0.2,
    )

    assert result.turn_id == "turn-1"
    assert sink_calls == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_real_fake_forbidden_started_only_is_policy_violation_and_never_replayed(
    tmp_path: Path,
) -> None:
    capture = tmp_path / "runtime-capture.jsonl"

    async def client_factory(**kwargs: object) -> CodexAppServerClient:
        return await CodexAppServerClient.spawn(
            [
                sys.executable,
                "tests/fakes/codex_app_server.py",
                "--scenario",
                "runtime-forbidden-tool",
                "--capture",
                str(capture),
            ],
            env={},
        )

    runtime = _a5_runtime(
        client_factory,
        probe_cwd=tmp_path.resolve(),
        interrupt_grace_seconds=0.05,
    )
    await runtime.start()

    with pytest.raises(CodexPolicyViolation):
        await runtime.run_structured_turn(
            prompt="must never reach capture",
            output_schema={},
            timeout_seconds=0.2,
        )
    await _wait_for_runtime_state(runtime, RuntimeState.DEGRADED)

    records = [
        json.loads(line)
        for line in capture.read_text(encoding="utf-8").splitlines()
    ]
    methods = [record["method"] for record in records]
    assert methods.count("turn/start") == 1
    assert methods.count("turn/interrupt") == 1
    assert "must never reach capture" not in capture.read_text(encoding="utf-8")
    await runtime.close()


@pytest.mark.asyncio
async def test_two_image_turns_serialize_on_the_image_lane(tmp_path: Path) -> None:
    first = _A5TurnScript(outcome="hang")
    second = _A5TurnScript()
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[first, second]
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    first_dir = tmp_path / "image-first"
    second_dir = tmp_path / "image-second"
    first_dir.mkdir()
    second_dir.mkdir()
    first_task = asyncio.create_task(
        runtime.run_image_turn(
            prompt="first",
            task_dir=first_dir,
            local_image=None,
            timeout_seconds=0.5,
        )
    )
    await asyncio.wait_for(first.business_started.wait(), timeout=0.1)
    second_task = asyncio.create_task(
        runtime.run_image_turn(
            prompt="second",
            task_dir=second_dir,
            local_image=None,
            timeout_seconds=0.5,
        )
    )
    await asyncio.sleep(0.03)
    assert client.thread_count == 1
    assert not second.business_started.is_set()

    first.terminal.set()
    await first_task
    await asyncio.wait_for(second.business_started.wait(), timeout=0.1)
    await second_task
    assert client.max_active["image"] == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_thread_start_hang_uses_remaining_total_budget_and_never_starts_turn(
    tmp_path: Path,
) -> None:
    script = _A5TurnScript(thread_start_phase="hang")
    events: list[tuple[object, ...]] = []
    client = _A5TurnClient(
        events, probe_cwd=tmp_path.resolve(), scripts=[script]
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()

    with pytest.raises(CodexTurnTimeout):
        await runtime.run_structured_turn(
            prompt="thread hang", output_schema={}, timeout_seconds=0.02
        )

    request = next(
        event for event in events if event[:2] == ("request", "thread/start")
    )
    assert 0 < request[3] <= 0.02
    assert client.turn_start_count == 0
    assert client.terminate_count == 0
    assert runtime.health().state is RuntimeState.READY
    await runtime.close()


@pytest.mark.asyncio
async def test_initial_startup_failure_arms_one_atomic_concurrent_recovery(
    tmp_path: Path,
) -> None:
    failed = _A5TurnClient(
        [],
        probe_cwd=tmp_path.resolve(),
        overrides={"account/read": RuntimeError("initial private failure")},
    )
    recovered = _A5TurnClient(
        [],
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript(), _A5TurnScript()],
    )
    clients = [failed, recovered]
    factory_calls = 0

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        client = clients[factory_calls]
        factory_calls += 1
        return client

    runtime = _a5_runtime(client_factory, probe_cwd=tmp_path.resolve())
    await runtime.start()
    assert runtime.health().state is RuntimeState.DEGRADED

    results = await asyncio.gather(
        runtime.run_structured_turn(
            prompt="concurrent one", output_schema={}, timeout_seconds=0.3
        ),
        runtime.run_structured_turn(
            prompt="concurrent two", output_schema={}, timeout_seconds=0.3
        ),
    )

    assert [result.turn_id for result in results] == ["turn-1", "turn-2"]
    assert factory_calls == 2
    assert runtime.health().start_count == 2
    await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        {},
        {"thread": {}},
        {"thread": {"id": ""}},
        {"thread": {"id": 7}},
        {"thread": {"id": True}},
        {"id": "flat-thread"},
    ],
)
async def test_thread_start_accepts_only_exact_nonempty_nested_string_id(
    tmp_path: Path,
    response: dict[str, object],
) -> None:
    client = _A5TurnClient(
        [],
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript()],
        thread_response=response,
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    with pytest.raises(CodexTurnFailed):
        await runtime.run_structured_turn(
            prompt="bad thread ID", output_schema={}, timeout_seconds=0.2
        )
    assert runtime.health().state is RuntimeState.READY
    assert client.terminate_count == 0
    await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        {},
        {"turn": {}},
        {"turn": {"id": ""}},
        {"turn": {"id": 7}},
        {"turn": {"id": True}},
        {"id": "flat-turn"},
    ],
)
async def test_written_turn_start_invalid_id_retires_without_replay(
    tmp_path: Path,
    response: dict[str, object],
) -> None:
    client = _A5TurnClient(
        [],
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript(turn_response=response)],
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    with pytest.raises(CodexTurnFailed):
        await runtime.run_structured_turn(
            prompt="bad turn ID", output_schema={}, timeout_seconds=0.2
        )
    assert runtime.health().state is RuntimeState.DEGRADED
    assert client.terminate_count == 1
    assert client.turn_start_count == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_generation_retirement_outranks_simultaneous_business_completion(
    tmp_path: Path,
) -> None:
    script = _A5TurnScript(outcome="hang")
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[script]
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    task = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="race", output_schema={}, timeout_seconds=0.5
        )
    )
    await asyncio.wait_for(script.business_started.wait(), timeout=0.1)

    retirement = asyncio.create_task(
        runtime._retire_generation(
            client, runtime._generation, "synthetic_retirement"
        )
    )
    script.terminal.set()
    await retirement

    with pytest.raises(CodexUnavailable):
        await task
    assert runtime.health().state is RuntimeState.DEGRADED
    await runtime.close()


@pytest.mark.asyncio
async def test_deadline_exhausted_after_valid_turn_id_still_interrupts_authoritative_turn(
    tmp_path: Path,
) -> None:
    clock = _A5ManualClock()
    script = _A5TurnScript(
        outcome="hang",
        terminal_on_interrupt=True,
        request_advances={"turn/start": 0.02},
    )
    client = _A5TurnClient(
        [],
        probe_cwd=tmp_path.resolve(),
        scripts=[script],
        clock=clock,
    )
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        monotonic=clock,
    )
    await runtime.start()

    with pytest.raises(CodexTurnTimeout):
        await runtime.run_structured_turn(
            prompt="expires on response", output_schema={}, timeout_seconds=0.02
        )

    await asyncio.wait_for(script.interrupt_seen.wait(), timeout=0.05)
    await asyncio.wait_for(script.terminal.wait(), timeout=0.05)
    await asyncio.sleep(0)
    assert client.interrupt_count == 1
    assert runtime.health().state is RuntimeState.READY
    async with asyncio.timeout(0.05):
        while runtime._active_turns:
            await asyncio.sleep(0)
    assert not runtime._active_turns
    await runtime.close()


@pytest.mark.asyncio
async def test_lane_acquire_cancellation_same_tick_never_leaks_lock(
    tmp_path: Path,
) -> None:
    client = _A5TurnClient([], probe_cwd=tmp_path.resolve())
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    for _ in range(20):
        lock = asyncio.Lock()
        await lock.acquire()
        waiter = asyncio.create_task(
            runtime._acquire_lock(
                lock,
                deadline=runtime_module.Deadline.after(1, now=time.monotonic),
                abort=None,
            )
        )
        await asyncio.sleep(0)
        lock.release()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert not lock.locked()
        await asyncio.wait_for(lock.acquire(), timeout=0.05)
        lock.release()


@pytest.mark.asyncio
async def test_close_immediately_rejects_lane_queued_caller_before_grace_finishes(
    tmp_path: Path,
) -> None:
    first = _A5TurnScript(outcome="hang")
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[first]
    )
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        interrupt_grace_seconds=0.1,
    )
    await runtime.start()
    running = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="running", output_schema={}, timeout_seconds=0.5
        )
    )
    await asyncio.wait_for(first.business_started.wait(), timeout=0.1)
    queued = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="queued", output_schema={}, timeout_seconds=0.5
        )
    )
    await asyncio.sleep(0)

    closing = asyncio.create_task(runtime.close())
    with pytest.raises(CodexUnavailable):
        await asyncio.wait_for(queued, timeout=0.05)
    assert not closing.done()
    assert client.thread_count == 1

    await closing
    with pytest.raises(CodexUnavailable):
        await running
    assert runtime.health().state is RuntimeState.STOPPED


class _A5BlockingTerminateClient(_A5TurnClient):
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.terminate_started = asyncio.Event()
        self.release_terminate = asyncio.Event()

    async def terminate(self, *, grace_seconds: float) -> None:
        self.terminate_started.set()
        await self.release_terminate.wait()
        await super().terminate(grace_seconds=grace_seconds)


@pytest.mark.asyncio
async def test_repeated_cancellation_drains_post_write_generation_retirement(
    tmp_path: Path,
) -> None:
    script = _A5TurnScript(turn_start_phase="after_write")
    client = _A5BlockingTerminateClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[script]
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    task = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="repeat cancel", output_schema={}, timeout_seconds=0.5
        )
    )
    await asyncio.wait_for(script.write_seen.wait(), timeout=0.1)

    task.cancel()
    await asyncio.wait_for(client.terminate_started.wait(), timeout=0.1)
    task.cancel()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    client.release_terminate.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runtime.health().state is RuntimeState.DEGRADED
    assert not runtime.health().process_alive
    assert client.terminate_count == 1
    await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turn_error", "expected_state", "expected_terminate_count"),
    [
        (
            CodexProtocolError("malformed-person@example.invalid-/Users/private"),
            RuntimeState.DEGRADED,
            1,
        ),
        (
            CodexRpcError(-32042, "rejected-person@example.invalid-/Users/private"),
            RuntimeState.READY,
            0,
        ),
    ],
)
async def test_written_turn_protocol_failure_retires_but_rpc_rejection_is_authoritative(
    tmp_path: Path,
    turn_error: BaseException,
    expected_state: RuntimeState,
    expected_terminate_count: int,
) -> None:
    observations: list[object] = []
    client = _A5TurnClient(
        [],
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript(turn_exception=turn_error)],
    )
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
    )
    await runtime.start()

    with pytest.raises(CodexTurnFailed):
        await runtime.run_structured_turn(
            prompt="RPC message secret prompt",
            output_schema={},
            timeout_seconds=0.2,
        )

    assert runtime.health().state is expected_state
    assert client.terminate_count == expected_terminate_count
    assert len(observations) == 1
    assert observations[0].outcome == "failed"
    retained = repr((runtime.health(), observations))
    assert "person@example.invalid" not in retained
    assert "/Users/private" not in retained
    assert "RPC message secret prompt" not in retained
    await runtime.close()


@pytest.mark.asyncio
async def test_real_client_malformed_turn_result_retires_written_generation(
    tmp_path: Path,
) -> None:
    capture = tmp_path / "malformed-runtime-capture.jsonl"

    async def client_factory(**kwargs: object) -> CodexAppServerClient:
        return await CodexAppServerClient.spawn(
            [
                sys.executable,
                "tests/fakes/codex_app_server.py",
                "--scenario",
                "runtime-malformed-turn-result",
                "--capture",
                str(capture),
            ],
            env={},
        )

    runtime = _a5_runtime(client_factory, probe_cwd=tmp_path.resolve())
    await runtime.start()

    with pytest.raises(CodexTurnFailed):
        await runtime.run_structured_turn(
            prompt="not captured malformed prompt",
            output_schema={},
            timeout_seconds=0.2,
        )

    assert runtime.health().state is RuntimeState.DEGRADED
    assert runtime.health().retire_count == 1
    methods = [
        json.loads(line)["method"]
        for line in capture.read_text(encoding="utf-8").splitlines()
    ]
    assert methods.count("turn/start") == 1
    assert "not captured malformed prompt" not in capture.read_text(encoding="utf-8")
    await runtime.close()


@pytest.mark.asyncio
async def test_repeated_prewrite_cancellation_cannot_late_write_or_leak_lane(
    tmp_path: Path,
) -> None:
    first = _A5TurnScript(turn_start_phase="before_write")
    second = _A5TurnScript()
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[first, second]
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()
    task = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="prewrite repeat cancel", output_schema={}, timeout_seconds=0.5
        )
    )
    async with asyncio.timeout(0.1):
        while client.turn_start_count == 0:
            await asyncio.sleep(0)

    task.cancel()
    task.cancel()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.03)

    assert not first.write_seen.is_set()
    assert client.terminate_count == 0
    assert runtime.health().state is RuntimeState.READY
    completed = await runtime.run_structured_turn(
        prompt="lane remains usable", output_schema={}, timeout_seconds=0.2
    )
    assert completed.turn_id == "turn-2"
    await runtime.close()


@pytest.mark.asyncio
async def test_caller_cancellation_during_terminal_finalization_releases_owned_resources(
    tmp_path: Path,
) -> None:
    events: list[tuple[object, ...]] = []
    client = _A5TurnClient(
        events,
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript(), _A5TurnScript()],
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    original_finalize = runtime._complete_active_finalization
    finalize_started = asyncio.Event()
    release_finalize = asyncio.Event()

    async def gated_finalize(active: object) -> None:
        finalize_started.set()
        await release_finalize.wait()
        await original_finalize(active)

    runtime._complete_active_finalization = gated_finalize
    await runtime.start()
    caller = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="cancel finalization", output_schema={}, timeout_seconds=0.2
        )
    )
    await asyncio.wait_for(finalize_started.wait(), timeout=0.1)
    task_root = Path(
        next(
            event[2]["cwd"]
            for event in events
            if event[:2] == ("request", "thread/start")
        )
    )

    caller.cancel()
    caller.cancel()
    await asyncio.sleep(0)
    assert not caller.done()
    release_finalize.set()
    with pytest.raises(asyncio.CancelledError):
        await caller

    assert not task_root.exists()
    assert not runtime._active_turns
    completed = await runtime.run_structured_turn(
        prompt="after finalization", output_schema={}, timeout_seconds=0.2
    )
    assert completed.turn_id == "turn-2"
    await runtime.close()


@pytest.mark.asyncio
async def test_repeated_close_cancellation_with_active_turn_finishes_all_cleanup(
    tmp_path: Path,
) -> None:
    script = _A5TurnScript(outcome="hang")
    client = _A5BlockingTerminateClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[script]
    )
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        interrupt_grace_seconds=0.05,
    )
    await runtime.start()
    turn = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="active close cancel", output_schema={}, timeout_seconds=0.5
        )
    )
    await asyncio.wait_for(script.business_started.wait(), timeout=0.1)
    closing = asyncio.create_task(runtime.close())
    await asyncio.wait_for(client.terminate_started.wait(), timeout=0.1)

    closing.cancel()
    closing.cancel()
    await asyncio.sleep(0)
    assert not closing.done()
    client.release_terminate.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    with pytest.raises(CodexUnavailable):
        await turn

    assert runtime.health().state is RuntimeState.STOPPED
    assert not runtime._active_turns
    assert not runtime._cleanup_tasks
    assert client.terminate_count == 1


@pytest.mark.asyncio
async def test_close_during_blocked_success_finalization_aborts_old_caller_and_drains_tasks(
    tmp_path: Path,
) -> None:
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[_A5TurnScript()]
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    original_finalize = runtime._complete_active_finalization
    finalize_started = asyncio.Event()
    release_finalize = asyncio.Event()
    active_seen: list[object] = []

    async def gated_finalize(active: object) -> None:
        active_seen.append(active)
        finalize_started.set()
        await release_finalize.wait()
        await original_finalize(active)

    runtime._complete_active_finalization = gated_finalize
    await runtime.start()
    caller = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="close during success finalization",
            output_schema={},
            timeout_seconds=0.2,
        )
    )
    await asyncio.wait_for(finalize_started.wait(), timeout=0.1)
    active = active_seen[0]
    tracked_during_finalization = active in runtime._active_turns.values()

    closing = asyncio.create_task(runtime.close())
    async with asyncio.timeout(0.1):
        while client.terminate_count == 0:
            await asyncio.sleep(0)
    for _ in range(5):
        await asyncio.sleep(0)
    close_waited_for_finalization = not closing.done()
    release_finalize.set()
    await closing
    caller_outcome = (await asyncio.gather(caller, return_exceptions=True))[0]

    assert tracked_during_finalization
    assert close_waited_for_finalization
    assert isinstance(caller_outcome, CodexUnavailable)
    assert runtime.health().state is RuntimeState.STOPPED
    assert not runtime._active_turns
    assert not runtime._cleanup_tasks
    assert runtime._supervisor_task is None
    assert active.finalize_task is not None and active.finalize_task.done()
    assert active.business_task.done()
    assert active.terminal_task.done()
    assert active.interrupt_task is not None and active.interrupt_task.done()


@pytest.mark.asyncio
async def test_exact_retirement_during_blocked_success_finalization_aborts_old_caller(
    tmp_path: Path,
) -> None:
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[_A5TurnScript()]
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    original_finalize = runtime._complete_active_finalization
    finalize_started = asyncio.Event()
    release_finalize = asyncio.Event()
    active_seen: list[object] = []

    async def gated_finalize(active: object) -> None:
        active_seen.append(active)
        finalize_started.set()
        await release_finalize.wait()
        await original_finalize(active)

    runtime._complete_active_finalization = gated_finalize
    await runtime.start()
    caller = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="retire during success finalization",
            output_schema={},
            timeout_seconds=0.2,
        )
    )
    await asyncio.wait_for(finalize_started.wait(), timeout=0.1)
    active = active_seen[0]
    tracked_during_finalization = active in runtime._active_turns.values()

    await runtime._retire_generation(
        client, active.generation, "synthetic_exact_retirement"
    )
    release_finalize.set()
    caller_outcome = (await asyncio.gather(caller, return_exceptions=True))[0]

    assert tracked_during_finalization
    assert isinstance(caller_outcome, CodexUnavailable)
    assert runtime.health().state is RuntimeState.DEGRADED
    assert runtime.health().retire_count == 1
    assert runtime._client is None
    assert not runtime._active_turns
    assert active.finalize_task is not None and active.finalize_task.done()
    assert active.business_task.done()
    assert active.terminal_task.done()
    await runtime.close()


class _RetryableProbeCleanupClient(_RecordingClient):
    def __init__(self, events: list[tuple[object, ...]], *, probe_cwd: Path) -> None:
        super().__init__(
            events,
            probe_cwd=probe_cwd,
            overrides={"account/read": RuntimeError("private initial probe failure")},
        )
        self.close_attempts = 0

    async def close(self) -> None:
        self.close_attempts += 1
        if self.close_attempts == 1:
            raise RuntimeError("private initial cleanup failure")
        await super().close()


class _RetryablePostWriteTerminateClient(_A5TurnClient):
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.terminate_attempts = 0

    async def terminate(self, *, grace_seconds: float) -> None:
        self.events.append(("terminate", grace_seconds))
        self.terminate_attempts += 1
        self.terminate_count += 1
        if self.terminate_attempts == 1:
            raise RuntimeError("private post-write cleanup failure")
        await self.close()


class _RetryableTransportCleanupClient(_TransportSupervisedClient):
    def __init__(self, events: list[tuple[object, ...]], *, probe_cwd: Path) -> None:
        super().__init__(events, probe_cwd=probe_cwd)
        self.close_attempts = 0

    async def close(self) -> None:
        self.close_attempts += 1
        if self.close_attempts == 1:
            raise RuntimeError("private supervisor cleanup failure")
        await super().close()


@pytest.mark.asyncio
async def test_initial_probe_cleanup_failure_never_spawns_recovery_over_live_client(
    tmp_path: Path,
) -> None:
    failed = _RetryableProbeCleanupClient([], probe_cwd=tmp_path.resolve())
    recovered = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[_A5TurnScript()]
    )
    clients: list[_RecordingClient] = [failed, recovered]
    factory_calls = 0

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        client = clients[factory_calls]
        factory_calls += 1
        return client

    runtime = _a5_runtime(client_factory, probe_cwd=tmp_path.resolve())
    await runtime.start()
    try:
        await runtime.start()
        outcome = (
            await asyncio.gather(
                runtime.run_structured_turn(
                    prompt="must not overwrite failed startup client",
                    output_schema={},
                    timeout_seconds=0.2,
                ),
                return_exceptions=True,
            )
        )[0]

        assert isinstance(outcome, CodexUnavailable)
        assert factory_calls == 1
        assert runtime._client is failed
        assert failed.process_alive
        assert failed.close_attempts == 1
        assert runtime.health().state is RuntimeState.DEGRADED
        assert runtime.health().last_error == "shutdown_failed"
        assert not runtime._recovery_available
        assert runtime._recovery_exhausted

        await runtime.close()
        assert runtime.health().state is RuntimeState.STOPPED
        assert failed.close_attempts == 2
        await runtime.start()
        assert runtime.health().state is RuntimeState.READY
        assert factory_calls == 2
    finally:
        await runtime.close()
        if failed.process_alive:
            await failed.close()


@pytest.mark.asyncio
async def test_post_write_retirement_failure_never_spawns_over_retained_client(
    tmp_path: Path,
) -> None:
    failed = _RetryablePostWriteTerminateClient(
        [],
        probe_cwd=tmp_path.resolve(),
        scripts=[_A5TurnScript(turn_start_phase="after_write")],
    )
    recovered = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[_A5TurnScript()]
    )
    clients: list[_RecordingClient] = [failed, recovered]
    factory_calls = 0

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        client = clients[factory_calls]
        factory_calls += 1
        return client

    runtime = _a5_runtime(client_factory, probe_cwd=tmp_path.resolve())
    await runtime.start()
    try:
        with pytest.raises(CodexTurnTimeout):
            await runtime.run_structured_turn(
                prompt="post-write retirement must fail closed",
                output_schema={},
                timeout_seconds=0.02,
            )
        await runtime.start()
        outcome = (
            await asyncio.gather(
                runtime.run_structured_turn(
                    prompt="must not replace retained post-write client",
                    output_schema={},
                    timeout_seconds=0.2,
                ),
                return_exceptions=True,
            )
        )[0]

        assert isinstance(outcome, CodexUnavailable)
        assert factory_calls == 1
        assert runtime._client is failed
        assert failed.process_alive
        assert failed.terminate_attempts == 1
        assert runtime.health().state is RuntimeState.DEGRADED
        assert runtime.health().last_error == "shutdown_failed"
        assert not runtime._recovery_available
        assert runtime._recovery_exhausted

        await runtime.close()
        assert runtime.health().state is RuntimeState.STOPPED
        assert failed.terminate_attempts == 2
        await runtime.start()
        assert runtime.health().state is RuntimeState.READY
        assert factory_calls == 2
    finally:
        await runtime.close()
        if failed.process_alive:
            await failed.close()


@pytest.mark.asyncio
async def test_supervisor_retirement_failure_never_spawns_over_retained_client(
    tmp_path: Path,
) -> None:
    failed = _RetryableTransportCleanupClient([], probe_cwd=tmp_path.resolve())
    recovered = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[_A5TurnScript()]
    )
    clients: list[_RecordingClient] = [failed, recovered]
    factory_calls = 0

    async def client_factory(**kwargs: object) -> _RecordingClient:
        nonlocal factory_calls
        client = clients[factory_calls]
        factory_calls += 1
        return client

    runtime = _a5_runtime(client_factory, probe_cwd=tmp_path.resolve())
    await runtime.start()
    try:
        failed.transport_retired.set()
        await _wait_for_runtime_state(runtime, RuntimeState.DEGRADED)
        await runtime.start()
        outcome = (
            await asyncio.gather(
                runtime.run_structured_turn(
                    prompt="must not replace retained supervised client",
                    output_schema={},
                    timeout_seconds=0.2,
                ),
                return_exceptions=True,
            )
        )[0]

        assert isinstance(outcome, CodexUnavailable)
        assert factory_calls == 1
        assert runtime._client is failed
        assert runtime.health().process_alive
        assert failed.close_attempts == 1
        assert runtime.health().state is RuntimeState.DEGRADED
        assert runtime.health().last_error == "shutdown_failed"
        assert not runtime._recovery_available
        assert runtime._recovery_exhausted

        await runtime.close()
        assert runtime.health().state is RuntimeState.STOPPED
        assert failed.close_attempts == 2
        await runtime.start()
        assert runtime.health().state is RuntimeState.READY
        assert factory_calls == 2
    finally:
        await runtime.close()
        if runtime._client is not failed and runtime.health().process_alive:
            await failed.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("loop_argument", ["task_dir", "local_image"])
async def test_image_path_resolution_failure_is_observed_once_and_fully_redacted(
    tmp_path: Path,
    loop_argument: str,
) -> None:
    observations: list[object] = []

    async def forbidden_factory(**kwargs: object) -> _RecordingClient:
        raise AssertionError("path normalization must fail before client startup")

    runtime = _a5_runtime(
        forbidden_factory,
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
    )
    safe_task_dir = tmp_path / "safe-image-task"
    safe_task_dir.mkdir()
    secret_loop = tmp_path / "person@example.invalid-private-image-loop"
    secret_loop.symlink_to(secret_loop.name)
    task_dir = secret_loop if loop_argument == "task_dir" else safe_task_dir
    local_image = secret_loop if loop_argument == "local_image" else None

    outcome = (
        await asyncio.gather(
            runtime.run_image_turn(
                prompt="private image prompt",
                task_dir=task_dir,
                local_image=local_image,
                timeout_seconds=0.2,
            ),
            return_exceptions=True,
        )
    )[0]

    assert isinstance(outcome, CodexTurnFailed)
    assert outcome.__cause__ is None
    assert outcome.__context__ is None
    assert str(outcome) == "Codex turn failed"
    assert len(observations) == 1
    observation = observations[0]
    assert observation.request_id == 1
    assert observation.task_kind == "image"
    assert observation.thread_id_digest is None
    assert observation.turn_id_digest is None
    assert observation.outcome == "failed"
    assert observation.error_category == "turn_failed"
    retained = repr((outcome, observation))
    assert str(secret_loop) not in retained
    assert "person@example.invalid" not in retained
    assert "private image prompt" not in retained


def _exception_object_graph(error: BaseException) -> tuple[BaseException, ...]:
    pending = [error]
    seen: set[int] = set()
    result: list[BaseException] = []
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        result.append(current)
        for linked in (current.__cause__, current.__context__):
            if linked is not None:
                pending.append(linked)
    return tuple(result)


@pytest.mark.asyncio
async def test_turn_start_rpc_secret_is_absent_from_public_exception_object_graph(
    tmp_path: Path,
) -> None:
    secret = "person@example.invalid /Users/private/prompt-secret"
    observations: list[object] = []
    client = _A5TurnClient(
        [],
        probe_cwd=tmp_path.resolve(),
        scripts=[
            _A5TurnScript(
                turn_exception=CodexRpcError(-32042, secret),
            )
        ],
    )
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
    )
    await runtime.start()
    try:
        with pytest.raises(CodexTurnFailed) as caught:
            await runtime.run_structured_turn(
                prompt="private prompt must not enter public errors",
                output_schema={},
                timeout_seconds=0.2,
            )

        public_error = caught.value
        graph = _exception_object_graph(public_error)
        formatted = "".join(traceback.format_exception(public_error))
        retained = "\n".join(
            [str(public_error), repr(public_error), formatted]
            + [str(error) for error in graph]
            + [repr(error) for error in graph]
        )
        assert str(public_error) == "Codex turn start failed"
        assert public_error.__cause__ is None
        assert public_error.__context__ is None
        assert graph == (public_error,)
        assert secret not in retained
        assert "person@example.invalid" not in retained
        assert "/Users/private" not in retained
        assert len(observations) == 1
        assert observations[0].outcome == "failed"
        assert observations[0].error_category == "turn_failed"
        assert runtime.health().state is RuntimeState.READY
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "source_kind",
        "expected_type",
        "expected_message",
        "expected_outcome",
        "expected_category",
    ),
    [
        (
            "timeout",
            CodexTurnTimeout,
            "Codex turn timed out",
            "timeout",
            "deadline_exceeded",
        ),
        (
            "policy",
            CodexPolicyViolation,
            "Codex turn violated policy",
            "policy_violation",
            "policy_violation",
        ),
        (
            "unavailable",
            CodexUnavailable,
            "Codex generation retired",
            "transport_error",
            "runtime_unavailable",
        ),
        (
            "failed",
            CodexTurnFailed,
            "Codex turn protocol failed",
            "failed",
            "turn_failed",
        ),
        (
            "unexpected",
            CodexTurnFailed,
            "Codex turn failed",
            "failed",
            "turn_failed",
        ),
    ],
)
async def test_every_public_turn_error_exit_rebuilds_a_payload_free_exception(
    tmp_path: Path,
    source_kind: str,
    expected_type: type[CodexRuntimeError],
    expected_message: str,
    expected_outcome: str,
    expected_category: str,
) -> None:
    secret = "person@example.invalid /Users/private/arbitrary-low-level-payload"
    observations: list[object] = []

    async def forbidden_factory(**kwargs: object) -> _RecordingClient:
        raise AssertionError("injected public boundary failure must not start a client")

    runtime = _a5_runtime(
        forbidden_factory,
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
    )
    if source_kind == "unexpected":
        source_error: BaseException = RuntimeError(secret)
    else:
        public_sources: dict[str, CodexRuntimeError] = {
            "timeout": CodexTurnTimeout(expected_message),
            "policy": CodexPolicyViolation(expected_message),
            "unavailable": CodexUnavailable(expected_message),
            "failed": CodexTurnFailed(expected_message),
        }
        try:
            raise RuntimeError(secret)
        except RuntimeError as low_level:
            try:
                raise public_sources[source_kind] from low_level
            except CodexRuntimeError as chained:
                source_error = chained

    async def fail_turn(**kwargs: object) -> CompletedTurn:
        raise source_error

    runtime._run_turn = fail_turn
    outcome = (
        await asyncio.gather(
            runtime.run_structured_turn(
                prompt="public boundary payload test",
                output_schema={},
                timeout_seconds=0.2,
            ),
            return_exceptions=True,
        )
    )[0]

    assert type(outcome) is expected_type
    assert str(outcome) == expected_message
    assert outcome.__cause__ is None
    assert outcome.__context__ is None
    graph = _exception_object_graph(outcome)
    assert graph == (outcome,)
    formatted = "".join(traceback.format_exception(outcome))
    retained = repr((graph, formatted, observations))
    assert secret not in retained
    assert "person@example.invalid" not in retained
    assert "/Users/private" not in retained
    assert len(observations) == 1
    assert observations[0].outcome == expected_outcome
    assert observations[0].error_category == expected_category


@pytest.mark.asyncio
async def test_unknown_post_write_failure_retires_generation_and_aborts_overlap(
    tmp_path: Path,
) -> None:
    secret = "person@example.invalid /Users/private/post-write-drain-secret"
    behavior = _A5TurnScript(
        turn_start_phase="after_write_gate",
        turn_exception=RuntimeError(secret),
    )
    image = _A5TurnScript(delay=0.05)
    client = _A5TurnClient(
        [], probe_cwd=tmp_path.resolve(), scripts=[behavior, image]
    )
    observations: list[object] = []
    runtime = _a5_runtime(
        _client_factory_for(client),
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
    )
    await runtime.start()
    image_dir = tmp_path / "post-write-overlap-image"
    image_dir.mkdir()
    behavior_call = asyncio.create_task(
        runtime.run_structured_turn(
            prompt="post-write unknown failure",
            output_schema={},
            timeout_seconds=0.5,
        )
    )
    await asyncio.wait_for(behavior.write_seen.wait(), timeout=0.1)
    image_call = asyncio.create_task(
        runtime.run_image_turn(
            prompt="overlap must fail explicitly",
            task_dir=image_dir,
            local_image=None,
            timeout_seconds=0.5,
        )
    )
    await asyncio.wait_for(image.business_started.wait(), timeout=0.1)

    behavior.release_after_write.set()
    behavior_outcome, image_outcome = await asyncio.gather(
        behavior_call, image_call, return_exceptions=True
    )

    assert type(behavior_outcome) is CodexTurnFailed
    assert str(behavior_outcome) == "Codex turn start failed"
    assert _exception_object_graph(behavior_outcome) == (behavior_outcome,)
    assert type(image_outcome) is CodexUnavailable
    assert client.terminate_count == 1
    assert runtime.health().state is RuntimeState.DEGRADED
    assert runtime.health().retire_count == 1
    assert runtime._client is None
    assert len(observations) == 2
    assert sorted(observation.outcome for observation in observations) == [
        "failed",
        "transport_error",
    ]
    retained = repr((behavior_outcome, image_outcome, observations))
    assert secret not in retained
    assert "person@example.invalid" not in retained
    assert "/Users/private" not in retained
    await runtime.close()


@pytest.mark.asyncio
async def test_unknown_prewrite_failure_does_not_retire_healthy_generation(
    tmp_path: Path,
) -> None:
    client = _A5TurnClient(
        [],
        probe_cwd=tmp_path.resolve(),
        scripts=[
            _A5TurnScript(
                turn_start_phase="before_write_error",
                turn_exception=RuntimeError("private programmer failure"),
            ),
            _A5TurnScript(),
        ],
    )
    runtime = _a5_runtime(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    await runtime.start()

    with pytest.raises(CodexTurnFailed):
        await runtime.run_structured_turn(
            prompt="prewrite failure",
            output_schema={},
            timeout_seconds=0.2,
        )

    assert client.terminate_count == 0
    assert runtime.health().state is RuntimeState.READY
    completed = await runtime.run_structured_turn(
        prompt="generation remains reusable",
        output_schema={},
        timeout_seconds=0.2,
    )
    assert completed.turn_id == "turn-2"
    await runtime.close()


@pytest.mark.asyncio
async def test_start_cancellation_during_private_failure_cleanup_has_no_error_chain(
    tmp_path: Path,
) -> None:
    client = _ProbeFailureCloseClient(
        [], probe_cwd=tmp_path.resolve(), cleanup_fails=False
    )
    runtime = _runtime_with_client(
        _client_factory_for(client), probe_cwd=tmp_path.resolve()
    )
    start_call = asyncio.create_task(runtime.start())
    await asyncio.wait_for(client.close_started.wait(), timeout=0.1)

    start_call.cancel("caller-cancel")
    await asyncio.sleep(0)
    client.release_close.set()
    with pytest.raises(asyncio.CancelledError) as caught:
        await start_call

    cancellation = caught.value
    graph = _exception_object_graph(cancellation)
    formatted = "".join(traceback.format_exception(cancellation))
    retained = repr((graph, formatted, runtime.health()))
    assert str(cancellation) == "caller-cancel"
    assert cancellation.__cause__ is None
    assert cancellation.__context__ is None
    assert graph == (cancellation,)
    assert "person@example.invalid" not in retained
    assert "/Users/private" not in retained
    assert "probe secret" not in retained
    assert runtime.health().state is RuntimeState.DEGRADED
    assert runtime.health().last_error == "account_probe_failed"
    assert runtime.health().retire_count == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_turn_cancellation_during_private_failure_has_no_error_chain(
    tmp_path: Path,
) -> None:
    secret = "person@example.invalid /Users/private/cancel-context-secret"
    observations: list[object] = []

    async def forbidden_factory(**kwargs: object) -> _RecordingClient:
        raise AssertionError("injected cancellation must not start a client")

    runtime = _a5_runtime(
        forbidden_factory,
        probe_cwd=tmp_path.resolve(),
        observation_sink=observations.append,
    )

    async def cancel_from_private_failure(**kwargs: object) -> CompletedTurn:
        try:
            raise RuntimeError(secret)
        except RuntimeError:
            raise asyncio.CancelledError("caller-cancel")

    runtime._run_turn = cancel_from_private_failure
    with pytest.raises(asyncio.CancelledError) as caught:
        await runtime.run_structured_turn(
            prompt="cancelled public boundary",
            output_schema={},
            timeout_seconds=0.2,
        )

    cancellation = caught.value
    graph = _exception_object_graph(cancellation)
    formatted = "".join(traceback.format_exception(cancellation))
    retained = repr((graph, formatted, observations))
    assert str(cancellation) == "caller-cancel"
    assert cancellation.__cause__ is None
    assert cancellation.__context__ is None
    assert graph == (cancellation,)
    assert secret not in retained
    assert "person@example.invalid" not in retained
    assert "/Users/private" not in retained
    assert len(observations) == 1
    assert observations[0].outcome == "cancelled"
    assert observations[0].error_category == "caller_cancelled"
