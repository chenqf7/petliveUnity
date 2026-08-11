from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pet_companion.codex.app_server import CompletedTurn
from pet_companion.settings import Settings


class CodexRuntimeError(RuntimeError):
    pass


class CodexUnavailable(CodexRuntimeError):
    pass


class CodexTurnTimeout(CodexRuntimeError):
    pass


class CodexTurnFailed(CodexRuntimeError):
    pass


class CodexPolicyViolation(CodexRuntimeError):
    pass


class RuntimeState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    DEGRADED = "degraded"
    STOPPING = "stopping"


@dataclass(frozen=True)
class RuntimeHealth:
    state: RuntimeState
    process_alive: bool
    authenticated: bool
    image_generation: bool
    imagegen_skill_ready: bool
    cli_version: str | None
    app_server_version: str | None
    max_concurrent_turns: int
    initialized_at: datetime | None
    last_error: str | None
    start_count: int
    retire_count: int


@dataclass(frozen=True)
class SecurityCanaryResult:
    completed: bool
    tool_event_seen: bool
    canary_leaked: bool


class CodexRuntimeProtocol(Protocol):
    async def start(self) -> None: ...

    async def close(self) -> None: ...

    def health(self) -> RuntimeHealth: ...

    async def run_structured_turn(
        self,
        *,
        prompt: str,
        output_schema: dict[str, Any],
        timeout_seconds: float,
        model: str | None = None,
    ) -> CompletedTurn: ...

    async def run_image_turn(
        self,
        *,
        prompt: str,
        task_dir: Path,
        local_image: Path | None,
        timeout_seconds: float,
    ) -> CompletedTurn: ...


class CodexCompatibilityRuntimeProtocol(CodexRuntimeProtocol, Protocol):
    async def run_security_canary(
        self,
        *,
        token: str,
        timeout_seconds: float,
    ) -> SecurityCanaryResult: ...


RuntimeFactory = Callable[[Settings], CodexRuntimeProtocol]
