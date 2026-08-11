import asyncio
import os
import re
import subprocess
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pet_companion.codex.app_server import CodexAppServerClient, CompletedTurn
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


_CONTROLLED_ENVIRONMENT_KEYS = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "CODEX_HOME",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)
_INITIALIZE_PARAMS = {
    "clientInfo": {"name": "petlive", "title": "PetLive", "version": "0.1.0"}
}
_VERSION_TOKEN_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}"


class _RuntimeClient(Protocol):
    async def request(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]: ...

    async def notify(self, method: str, params: Mapping[str, object]) -> None: ...

    async def close(self) -> None: ...


VersionRunner = Callable[
    ...,
    Awaitable[subprocess.CompletedProcess[bytes]],
]
ClientFactory = Callable[..., Awaitable[_RuntimeClient]]


@dataclass(frozen=True)
class _DiscoveredSkill:
    name: str
    path: str


class _StartupFailure(Exception):
    def __init__(self, category: str) -> None:
        super().__init__(category)
        self.category = category


class _VersionOutputTooLarge(Exception):
    pass


async def _read_bounded(
    stream: asyncio.StreamReader | None, *, max_output_bytes: int
) -> bytes:
    if stream is None:
        return b""
    output = bytearray()
    while True:
        chunk = await stream.read(max_output_bytes + 1 - len(output))
        if not chunk:
            return bytes(output)
        output.extend(chunk)
        if len(output) > max_output_bytes:
            raise _VersionOutputTooLarge


async def _stop_version_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        await process.wait()
        return
    try:
        process.terminate()
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.wait(), timeout=0.25)
    except TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()


@dataclass(frozen=True)
class _CleanupOutcome:
    caller_cancellation: asyncio.CancelledError | None
    cleanup_cancelled: bool
    cleanup_exception: BaseException | None


async def _drain_cleanup_task(cleanup: asyncio.Task[object]) -> _CleanupOutcome:
    caller_cancellation: asyncio.CancelledError | None = None
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError as exc:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                caller_cancellation = exc
                current.uncancel()
                continue
            break
        except Exception:  # noqa: BLE001 - outcome is inspected after task settlement
            break
    if cleanup.cancelled():
        return _CleanupOutcome(
            caller_cancellation=caller_cancellation,
            cleanup_cancelled=True,
            cleanup_exception=None,
        )
    return _CleanupOutcome(
        caller_cancellation=caller_cancellation,
        cleanup_cancelled=False,
        cleanup_exception=cleanup.exception(),
    )


async def _cleanup_version_command(
    process: asyncio.subprocess.Process | None,
    tasks: tuple[asyncio.Task[object], ...],
) -> None:
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    if process is not None:
        await _stop_version_process(process)


async def _run_version_command(
    *,
    argv: Sequence[str],
    env: Mapping[str, str],
    timeout_seconds: float,
    max_output_bytes: int,
) -> subprocess.CompletedProcess[bytes]:
    process: asyncio.subprocess.Process | None = None
    tasks: tuple[asyncio.Task[object], ...] = ()
    try:
        async with asyncio.timeout(timeout_seconds):
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=dict(env),
                limit=max_output_bytes + 1,
            )
            stdout_task = asyncio.create_task(
                _read_bounded(process.stdout, max_output_bytes=max_output_bytes)
            )
            stderr_task = asyncio.create_task(
                _read_bounded(process.stderr, max_output_bytes=max_output_bytes)
            )
            wait_task = asyncio.create_task(process.wait())
            tasks = (stdout_task, stderr_task, wait_task)
            stdout, stderr, returncode = await asyncio.gather(*tasks)
            assert isinstance(stdout, bytes)
            assert isinstance(stderr, bytes)
            assert isinstance(returncode, int)
            return subprocess.CompletedProcess(
                list(argv), returncode, stdout=stdout, stderr=stderr
            )
    except BaseException as original:
        cleanup = asyncio.create_task(_cleanup_version_command(process, tasks))
        cleanup_outcome = await _drain_cleanup_task(cleanup)
        if cleanup_outcome.caller_cancellation is not None and not isinstance(
            original, asyncio.CancelledError
        ):
            raise cleanup_outcome.caller_cancellation
        raise


async def _spawn_client(
    *, argv: Sequence[str], env: Mapping[str, str], timeout_seconds: float
) -> CodexAppServerClient:
    return await asyncio.wait_for(
        CodexAppServerClient.spawn(argv, env=env), timeout=timeout_seconds
    )


class CodexRuntime:
    def __init__(
        self,
        command: str,
        startup_timeout_seconds: float,
        max_concurrent_turns: int,
        *,
        probe_cwd: Path | None = None,
        version_runner: VersionRunner = _run_version_command,
        client_factory: ClientFactory = _spawn_client,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        if not command:
            raise ValueError("command must be non-empty")
        if not 0 < startup_timeout_seconds <= 10:
            raise ValueError("startup_timeout_seconds must be in (0, 10]")
        if max_concurrent_turns < 1:
            raise ValueError("max_concurrent_turns must be positive")
        self._command = command
        self._startup_timeout_seconds = startup_timeout_seconds
        self._max_concurrent_turns = max_concurrent_turns
        self._probe_cwd = (probe_cwd or Path.cwd()).resolve()
        self._version_runner = version_runner
        self._client_factory = client_factory
        self._monotonic = monotonic or time.monotonic
        self._lifecycle_lock = asyncio.Lock()
        self._generation = 0
        self._state = RuntimeState.STOPPED
        self._client: _RuntimeClient | None = None
        self._supervisor_task: asyncio.Task[None] | None = None
        self._imagegen_skill: _DiscoveredSkill | None = None
        self._authenticated = False
        self._image_generation = False
        self._cli_version: str | None = None
        self._app_server_version: str | None = None
        self._initialized_at: datetime | None = None
        self._last_error: str | None = None
        self._start_count = 0
        self._retire_count = 0

    async def start(self) -> None:
        if self._state in {RuntimeState.READY, RuntimeState.DEGRADED}:
            return
        async with self._lifecycle_lock:
            if self._state is not RuntimeState.STOPPED:
                return
            self._state = RuntimeState.STARTING
            self._generation += 1
            self._start_count += 1
            self._reset_probe_state()
            deadline = self._monotonic() + self._startup_timeout_seconds
            client: _RuntimeClient | None = None
            try:
                environment = self._controlled_environment()
                try:
                    version_result = await self._version_runner(
                        argv=[self._command, "--version"],
                        env=environment,
                        timeout_seconds=self._remaining(deadline),
                        max_output_bytes=256,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    raise _StartupFailure("version_probe_failed") from exc
                self._cli_version = self._parse_cli_version(version_result)

                try:
                    client = await self._client_factory(
                        argv=[self._command, "app-server", "--listen", "stdio://"],
                        env=environment,
                        timeout_seconds=self._remaining(deadline),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    raise _StartupFailure("app_server_spawn_failed") from exc
                self._client = client

                initialize = await self._request(
                    client,
                    "initialize",
                    _INITIALIZE_PARAMS,
                    deadline=deadline,
                    error_category="initialize_failed",
                )
                self._app_server_version = self._parse_app_server_version(initialize)
                try:
                    await asyncio.wait_for(
                        client.notify("initialized", {}),
                        timeout=self._remaining(deadline),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    raise _StartupFailure("initialize_failed") from exc

                account = await self._request(
                    client,
                    "account/read",
                    {"refreshToken": False},
                    deadline=deadline,
                    error_category="account_probe_failed",
                )
                self._authenticated = self._validate_account(account)

                capabilities = await self._request(
                    client,
                    "modelProvider/capabilities/read",
                    {},
                    deadline=deadline,
                    error_category="capabilities_probe_failed",
                )
                self._image_generation = self._validate_capabilities(capabilities)

                skills = await self._request(
                    client,
                    "skills/list",
                    {"cwds": [str(self._probe_cwd)], "forceReload": False},
                    deadline=deadline,
                    error_category="skills_probe_failed",
                )
                self._imagegen_skill = self._validate_imagegen_skill(skills)
            except asyncio.CancelledError as exc:
                cleanup_cancellation = await self._finalize_failed_start(
                    client, "startup_cancelled"
                )
                raise cleanup_cancellation or exc
            except _StartupFailure as exc:
                cleanup_cancellation = await self._finalize_failed_start(
                    client, exc.category
                )
                if cleanup_cancellation is not None:
                    raise cleanup_cancellation
                return
            except Exception:  # noqa: BLE001 - startup must degrade without leaking details
                cleanup_cancellation = await self._finalize_failed_start(
                    client, "startup_failed"
                )
                if cleanup_cancellation is not None:
                    raise cleanup_cancellation
                return

            self._state = RuntimeState.READY
            self._initialized_at = datetime.now(UTC)
            self._start_supervisor(client, self._generation)

    async def close(self) -> None:
        if self._state is RuntimeState.STOPPED:
            return
        async with self._lifecycle_lock:
            if self._state is RuntimeState.STOPPED:
                return
            self._state = RuntimeState.STOPPING
            self._generation += 1
            cleanup = asyncio.create_task(self._complete_close())
            cleanup_outcome = await _drain_cleanup_task(cleanup)
            if cleanup_outcome.cleanup_cancelled or cleanup_outcome.cleanup_exception:
                self._state = RuntimeState.DEGRADED
                self._initialized_at = None
                self._last_error = "shutdown_failed"
            if cleanup_outcome.caller_cancellation is not None:
                raise cleanup_outcome.caller_cancellation

    async def _complete_close(self) -> None:
        supervisor = self._supervisor_task
        self._supervisor_task = None
        if supervisor is not None and not supervisor.done():
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)
        client = self._client
        retired = await self._retire(client)
        self._state = RuntimeState.STOPPED if retired else RuntimeState.DEGRADED
        self._initialized_at = None
        if not retired:
            self._last_error = "shutdown_failed"

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(
            state=self._state,
            process_alive=self._client_is_alive(),
            authenticated=self._authenticated,
            image_generation=self._image_generation,
            imagegen_skill_ready=self._imagegen_skill is not None,
            cli_version=self._cli_version,
            app_server_version=self._app_server_version,
            max_concurrent_turns=self._max_concurrent_turns,
            initialized_at=self._initialized_at,
            last_error=self._last_error,
            start_count=self._start_count,
            retire_count=self._retire_count,
        )

    async def _request(
        self,
        client: _RuntimeClient,
        method: str,
        params: Mapping[str, object],
        *,
        deadline: float,
        error_category: str,
    ) -> dict[str, Any]:
        try:
            return await client.request(
                method,
                params,
                timeout_seconds=self._remaining(deadline),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise _StartupFailure(error_category) from exc

    async def _finalize_failed_start(
        self,
        client: _RuntimeClient | None,
        error_category: str,
    ) -> asyncio.CancelledError | None:
        cancellation: asyncio.CancelledError | None = None
        retired = False
        try:
            retired = await self._retire(client)
        except asyncio.CancelledError as exc:
            cancellation = exc
            retired = self._client is not client
        self._state = RuntimeState.DEGRADED
        self._initialized_at = None
        self._last_error = error_category if retired else "shutdown_failed"
        return cancellation

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            raise _StartupFailure("startup_timeout")
        return remaining

    @staticmethod
    def _controlled_environment() -> dict[str, str]:
        return {
            key: os.environ[key]
            for key in _CONTROLLED_ENVIRONMENT_KEYS
            if key in os.environ
        }

    @staticmethod
    def _parse_cli_version(
        result: subprocess.CompletedProcess[bytes],
    ) -> str:
        if result.returncode != 0:
            raise _StartupFailure("version_probe_failed")
        if len(result.stdout) > 256 or len(result.stderr) > 256:
            raise _StartupFailure("version_probe_failed")
        try:
            output = result.stdout.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _StartupFailure("version_probe_failed") from exc
        match = re.fullmatch(rf"codex-cli ({_VERSION_TOKEN_PATTERN})\n?", output)
        if match is None:
            raise _StartupFailure("version_probe_failed")
        return match.group(1)

    @staticmethod
    def _parse_app_server_version(initialize: Mapping[str, object]) -> str | None:
        user_agent = initialize.get("userAgent")
        if not isinstance(user_agent, str):
            return None
        match = re.search(
            rf"(?:^|\s)Codex Desktop/({_VERSION_TOKEN_PATTERN})(?=\s|$)",
            user_agent,
        )
        return match.group(1) if match is not None else None

    @staticmethod
    def _validate_account(account: Mapping[str, object]) -> bool:
        requires_auth = account.get("requiresOpenaiAuth")
        if account.get("account") is None or type(requires_auth) is not bool:
            raise _StartupFailure("account_probe_failed")
        return True

    @staticmethod
    def _validate_capabilities(capabilities: Mapping[str, object]) -> bool:
        values = tuple(
            capabilities.get(name)
            for name in ("imageGeneration", "namespaceTools", "webSearch")
        )
        if any(type(value) is not bool for value in values) or values[0] is not True:
            raise _StartupFailure("capabilities_probe_failed")
        return True

    def _validate_imagegen_skill(
        self, result: Mapping[str, object]
    ) -> _DiscoveredSkill:
        data = result.get("data")
        if not isinstance(data, list):
            raise _StartupFailure("skills_probe_failed")
        groups = [
            group
            for group in data
            if isinstance(group, dict) and group.get("cwd") == str(self._probe_cwd)
        ]
        if len(groups) != 1:
            raise _StartupFailure("skills_probe_failed")
        group = groups[0]
        if group.get("errors") != [] or not isinstance(group.get("skills"), list):
            raise _StartupFailure("skills_probe_failed")
        matches = [
            skill
            for skill in group["skills"]
            if isinstance(skill, dict) and skill.get("name") == "imagegen"
        ]
        if len(matches) != 1:
            raise _StartupFailure("skills_probe_failed")
        skill = matches[0]
        path = skill.get("path")
        if skill.get("enabled") is not True or not isinstance(path, str) or not Path(path).is_absolute():
            raise _StartupFailure("skills_probe_failed")
        return _DiscoveredSkill(name="imagegen", path=path)

    async def _retire(self, client: _RuntimeClient | None) -> bool:
        if client is None:
            return True
        cleanup = asyncio.create_task(client.close())
        cleanup_outcome = await _drain_cleanup_task(cleanup)
        succeeded = not (
            cleanup_outcome.cleanup_cancelled or cleanup_outcome.cleanup_exception
        )
        if succeeded and self._client is client:
            self._client = None
            self._imagegen_skill = None
            self._retire_count += 1
        if cleanup_outcome.caller_cancellation is not None:
            raise cleanup_outcome.caller_cancellation
        return succeeded

    def _start_supervisor(self, client: _RuntimeClient, generation: int) -> None:
        process = getattr(client, "_process", None)
        process_wait = getattr(process, "wait", None)
        transport_task = getattr(client, "_stdout_task", None)
        if not isinstance(transport_task, asyncio.Future):
            transport_task = None
        if callable(process_wait) or transport_task is not None:
            self._supervisor_task = asyncio.create_task(
                self._supervise(client, generation, process_wait, transport_task)
            )

    async def _supervise(
        self,
        client: _RuntimeClient,
        generation: int,
        process_wait: Callable[[], Awaitable[object]] | None,
        transport_task: asyncio.Future[object] | None,
    ) -> None:
        process_task: asyncio.Task[object] | None = None
        transport_wait: asyncio.Future[object] | None = None
        watchers: set[asyncio.Future[object]] = set()
        if process_wait is not None:
            process_task = asyncio.create_task(process_wait())
            watchers.add(process_task)
        if transport_task is not None:
            transport_wait = asyncio.shield(transport_task)
            watchers.add(transport_wait)
        exit_category = "app_server_watch_failed"
        try:
            done, _ = await asyncio.wait(watchers, return_when=asyncio.FIRST_COMPLETED)
            winner = (
                process_task
                if process_task is not None and process_task in done
                else transport_wait
            )
            assert winner is not None
            winner.result()
            exit_category = (
                "app_server_transport_retired"
                if winner is transport_wait
                else "app_server_exited"
            )
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001 - watcher failures also retire the runtime safely
            exit_category = "app_server_watch_failed"
        finally:
            if process_task is not None and not process_task.done():
                process_task.cancel()
                await asyncio.gather(process_task, return_exceptions=True)
            if transport_wait is not None and not transport_wait.done():
                transport_wait.cancel()
        async with self._lifecycle_lock:
            if (
                generation != self._generation
                or client is not self._client
                or self._state is not RuntimeState.READY
            ):
                return
            retired = await self._retire(client)
            self._state = RuntimeState.DEGRADED
            self._initialized_at = None
            self._last_error = exit_category if retired else "shutdown_failed"
            if asyncio.current_task() is self._supervisor_task:
                self._supervisor_task = None

    def _client_is_alive(self) -> bool:
        client = self._client
        if client is None:
            return False
        process_alive = getattr(client, "process_alive", None)
        if type(process_alive) is bool:
            return process_alive
        process = getattr(client, "_process", None)
        return process is not None and getattr(process, "returncode", None) is None

    def _reset_probe_state(self) -> None:
        self._authenticated = False
        self._image_generation = False
        self._imagegen_skill = None
        self._cli_version = None
        self._app_server_version = None
        self._initialized_at = None
        self._last_error = None


def create_codex_runtime(settings: Settings) -> CodexRuntime:
    return CodexRuntime(
        command=settings.codex_command,
        startup_timeout_seconds=settings.codex_startup_timeout_seconds,
        max_concurrent_turns=settings.codex_max_concurrent_turns,
    )
