import asyncio
import dataclasses
import importlib
import inspect
import sys
from collections.abc import Callable
from datetime import datetime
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
