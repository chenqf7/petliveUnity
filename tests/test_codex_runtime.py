import asyncio
import dataclasses
import importlib
import inspect
import subprocess
import sys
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
