import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Self

JsonObject = dict[str, Any]


class CodexAppServerError(RuntimeError):
    pass


class CodexTransportError(CodexAppServerError):
    pass


class CodexProtocolError(CodexAppServerError):
    pass


class CodexRpcError(CodexAppServerError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"Codex RPC {code}: {message}")
        self.code = code
        self.message = message


_SubscriptionEntry = JsonObject | CodexAppServerError


class TurnSubscription:
    """Minimal per-thread notification stream used by the transport router."""

    def __init__(self) -> None:
        self._events: asyncio.Queue[_SubscriptionEntry] = asyncio.Queue()
        self._failure: CodexAppServerError | None = None

    async def next_event(self, *, timeout_seconds: float) -> JsonObject:
        if self._failure is not None and self._events.empty():
            raise self._failure
        entry = await asyncio.wait_for(self._events.get(), timeout=timeout_seconds)
        if isinstance(entry, CodexAppServerError):
            raise entry
        return entry

    def _publish(self, event: JsonObject) -> None:
        if self._failure is None:
            self._events.put_nowait(event)

    def _fail(self, error: CodexAppServerError) -> None:
        if self._failure is None:
            self._failure = error
            self._events.put_nowait(error)


ServerRequestHandler = Callable[[JsonObject], Awaitable[JsonObject]]


class CodexAppServerClient:
    """Async JSONL RPC client for a Codex app-server subprocess."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        stderr_tail_bytes: int,
        max_json_line_bytes: int,
    ) -> None:
        self._process = process
        self._stderr_tail_bytes = stderr_tail_bytes
        self._max_json_line_bytes = max_json_line_bytes
        self._stderr_tail = bytearray()
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[JsonObject]] = {}
        self._subscriptions: dict[str, TurnSubscription] = {}
        self._server_request_handlers: dict[str, ServerRequestHandler] = {}
        self._unknown_response_count = 0
        self._malformed_line_count = 0
        self._write_lock = asyncio.Lock()
        self._retire_lock = asyncio.Lock()
        self._shutdown_lock = asyncio.Lock()
        self._transport_error: CodexAppServerError | None = None
        self._stdout_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())
        self._process_task = asyncio.create_task(self._watch_process())

    @classmethod
    async def spawn(
        cls,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        stderr_tail_bytes: int = 32768,
        max_json_line_bytes: int = 48 * 1024 * 1024,
    ) -> Self:
        if stderr_tail_bytes < 0:
            raise ValueError("stderr_tail_bytes must be non-negative")
        if max_json_line_bytes <= 0:
            raise ValueError("max_json_line_bytes must be positive")
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=dict(env),
            limit=max_json_line_bytes + 1,
        )
        return cls(
            process,
            stderr_tail_bytes=stderr_tail_bytes,
            max_json_line_bytes=max_json_line_bytes,
        )

    @property
    def unknown_response_count(self) -> int:
        return self._unknown_response_count

    @property
    def stderr_tail(self) -> bytes:
        return bytes(self._stderr_tail)

    async def request(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float,
    ) -> JsonObject:
        if self._transport_error is not None:
            raise self._transport_error
        request_id = self._next_id
        self._next_id += 1
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._send({"id": request_id, "method": method, "params": dict(params)})
            return await asyncio.wait_for(asyncio.shield(future), timeout=timeout_seconds)
        except BaseException:
            if self._pending.pop(request_id, None) is future and not future.done():
                future.cancel()
            raise

    async def notify(self, method: str, params: Mapping[str, object]) -> None:
        if self._transport_error is not None:
            raise self._transport_error
        await self._send({"method": method, "params": dict(params)})

    def register_turn(self, thread_id: str) -> TurnSubscription:
        if thread_id in self._subscriptions:
            return self._subscriptions[thread_id]
        subscription = TurnSubscription()
        self._subscriptions[thread_id] = subscription
        if self._transport_error is not None:
            subscription._fail(self._transport_error)
        return subscription

    def register_server_request_handler(
        self, method: str, handler: ServerRequestHandler
    ) -> None:
        self._server_request_handlers[method] = handler

    async def close(self) -> None:
        async with self._shutdown_lock:
            await self._retire(CodexTransportError("Codex app-server client closed"))
            if self._process.stdin is not None and not self._process.stdin.is_closing():
                self._process.stdin.close()
            await self._stop_process(grace_seconds=0.25)
            await self._finish_background_tasks()

    async def terminate(self, *, grace_seconds: float) -> None:
        async with self._shutdown_lock:
            await self._retire(CodexTransportError("Codex app-server process terminated"))
            await self._stop_process(grace_seconds=grace_seconds)
            await self._finish_background_tasks()

    async def _send(self, message: JsonObject) -> None:
        payload = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        async with self._write_lock:
            if self._transport_error is not None:
                raise self._transport_error
            stdin = self._process.stdin
            if stdin is None or stdin.is_closing():
                error = CodexTransportError("Codex app-server stdin is unavailable")
                await self._retire(error)
                raise error
            try:
                stdin.write(payload)
                await stdin.drain()
            except (BrokenPipeError, ConnectionError) as exc:
                error = CodexTransportError("Codex app-server stdin write failed")
                await self._retire(error)
                raise error from exc

    async def _read_stdout(self) -> None:
        stdout = self._process.stdout
        if stdout is None:
            await self._retire(CodexTransportError("Codex app-server stdout is unavailable"))
            return
        try:
            while True:
                line = await stdout.readline()
                if not line:
                    await self._retire(CodexTransportError("Codex app-server stdout reached EOF"))
                    return
                content = line[:-1] if line.endswith(b"\n") else line
                if content.endswith(b"\r"):
                    content = content[:-1]
                if len(content) > self._max_json_line_bytes:
                    await self._retire(
                        CodexProtocolError(
                            "Codex app-server JSON line exceeds "
                            f"{self._max_json_line_bytes} bytes"
                        )
                    )
                    return
                try:
                    decoded = json.loads(content)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._malformed_line_count += 1
                    if self._malformed_line_count >= 3:
                        await self._retire(
                            CodexProtocolError(
                                "Codex app-server emitted three consecutive malformed JSON lines"
                            )
                        )
                        return
                    continue
                self._malformed_line_count = 0
                if not isinstance(decoded, dict):
                    continue
                await self._route_message(decoded)
        except asyncio.CancelledError:
            raise
        except (ValueError, asyncio.LimitOverrunError):
            await self._retire(
                CodexProtocolError(
                    f"Codex app-server JSON line exceeds {self._max_json_line_bytes} bytes"
                )
            )
        except Exception as exc:  # noqa: BLE001 - reader failures must retire the transport
            await self._retire(CodexTransportError(f"Codex app-server stdout reader failed: {exc}"))

    async def _route_message(self, message: JsonObject) -> None:
        has_id = "id" in message
        has_method = isinstance(message.get("method"), str)
        if has_id and has_method:
            await self._handle_server_request(message)
        elif has_id:
            self._handle_response(message)
        elif has_method:
            self._handle_notification(message)

    def _handle_response(self, message: JsonObject) -> None:
        request_id = message.get("id")
        if not isinstance(request_id, int):
            self._unknown_response_count += 1
            return
        future = self._pending.pop(request_id, None)
        if future is None or future.done():
            self._unknown_response_count += 1
            return
        error = message.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            rpc_message = error.get("message")
            if isinstance(code, int) and isinstance(rpc_message, str):
                future.set_exception(CodexRpcError(code, rpc_message))
            else:
                future.set_exception(CodexProtocolError("Malformed Codex RPC error response"))
            return
        result = message.get("result")
        if isinstance(result, dict):
            future.set_result(result)
        else:
            future.set_exception(CodexProtocolError("Codex RPC result must be a JSON object"))

    def _handle_notification(self, message: JsonObject) -> None:
        params = message.get("params")
        if not isinstance(params, dict):
            return
        thread_id = params.get("threadId")
        if isinstance(thread_id, str):
            subscription = self._subscriptions.get(thread_id)
            if subscription is not None:
                subscription._publish(message)

    async def _handle_server_request(self, message: JsonObject) -> None:
        method = message["method"]
        handler = self._server_request_handlers.get(method)
        if handler is None:
            response: JsonObject = {
                "id": message["id"],
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        else:
            try:
                response = {"id": message["id"], "result": await handler(message)}
            except CodexRpcError as exc:
                response = {
                    "id": message["id"],
                    "error": {"code": exc.code, "message": exc.message},
                }
        await self._send(response)

    async def _read_stderr(self) -> None:
        stderr = self._process.stderr
        if stderr is None:
            return
        try:
            while chunk := await stderr.read(8192):
                if self._stderr_tail_bytes == 0:
                    continue
                self._stderr_tail.extend(chunk)
                excess = len(self._stderr_tail) - self._stderr_tail_bytes
                if excess > 0:
                    del self._stderr_tail[:excess]
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reader failures must retire the transport
            await self._retire(CodexTransportError(f"Codex app-server stderr reader failed: {exc}"))

    async def _watch_process(self) -> None:
        return_code = await self._process.wait()
        await self._retire(
            CodexTransportError(f"Codex app-server process exited with status {return_code}")
        )

    async def _retire(self, error: CodexAppServerError) -> None:
        async with self._retire_lock:
            if self._transport_error is not None:
                return
            self._transport_error = error
            pending = tuple(self._pending.values())
            self._pending.clear()
            subscriptions = tuple(self._subscriptions.values())
            for future in pending:
                if not future.done():
                    future.set_exception(error)
            for subscription in subscriptions:
                subscription._fail(error)

    async def _stop_process(self, *, grace_seconds: float) -> None:
        if self._process.returncode is not None:
            return
        self._process.terminate()
        try:
            await asyncio.wait_for(self._process.wait(), timeout=max(0.0, grace_seconds))
        except TimeoutError:
            self._process.kill()
            await self._process.wait()

    async def _finish_background_tasks(self) -> None:
        tasks = (self._stdout_task, self._stderr_task, self._process_task)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@dataclass(frozen=True)
class CompletedTurn:
    thread_id: str
    turn_id: str
    completed_items: tuple[JsonObject, ...]
