import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Self

JsonObject = dict[str, Any]


@dataclass(frozen=True)
class CompletedTurn:
    thread_id: str
    turn_id: str
    completed_items: tuple[JsonObject, ...]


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


class _CodexTurnPolicyError(CodexProtocolError):
    """Internal typed reason for a turn-level policy rejection."""


class _CodexTurnTerminalError(CodexProtocolError):
    """Internal typed reason for an authoritative unsuccessful terminal turn."""


_SubscriptionEntry = JsonObject | CodexAppServerError


class TurnSubscription:
    """Fail-closed lifecycle stream for one thread and, once known, one turn."""

    def __init__(
        self,
        thread_id: str,
        unregister: Callable[[str, Self], None],
    ) -> None:
        self._thread_id = thread_id
        self._unregister = unregister
        self._turn_id: str | None = None
        self._events: asyncio.Queue[_SubscriptionEntry] = asyncio.Queue(maxsize=256)
        self._failure: CodexAppServerError | None = None
        self._pending_policy_turn_ids: set[str | None] = set()
        self._terminal_event: JsonObject | None = None
        self._terminal_error: CodexAppServerError | None = None
        self._terminal_waiters: set[asyncio.Future[JsonObject]] = set()
        self._wait_claimed = False
        self._closed = False

    def bind_turn_id(self, turn_id: str) -> None:
        if not isinstance(turn_id, str):
            raise CodexProtocolError("Codex turn ID must be a string")
        if self._turn_id is not None:
            if self._turn_id != turn_id:
                self._fail(
                    CodexProtocolError("Codex subscription was rebound to another turn"),
                    terminal=True,
                )
            return
        self._turn_id = turn_id

        retained: list[_SubscriptionEntry] = []
        while not self._events.empty():
            entry = self._events.get_nowait()
            if isinstance(entry, CodexAppServerError):
                retained.append(entry)
                continue
            if self._targets_bound_turn(entry, turn_id):
                retained.append(entry)
        for entry in retained:
            self._events.put_nowait(entry)
            if isinstance(entry, dict):
                self._publish_terminal(entry)
        if None in self._pending_policy_turn_ids or turn_id in self._pending_policy_turn_ids:
            self._fail(_CodexTurnPolicyError("Codex turn emitted a server policy request"))
        self._pending_policy_turn_ids.clear()

    async def wait_terminal(self, *, timeout_seconds: float) -> JsonObject:
        """Wait for the bound terminal event independently of business validation."""
        if self._turn_id is None:
            raise CodexProtocolError("Codex turn subscription is not bound")
        if self._terminal_event is not None:
            return self._terminal_event
        if self._terminal_error is not None:
            raise self._terminal_error
        future: asyncio.Future[JsonObject] = asyncio.get_running_loop().create_future()
        self._terminal_waiters.add(future)
        try:
            return await asyncio.wait_for(asyncio.shield(future), timeout=max(0.0, timeout_seconds))
        finally:
            self._terminal_waiters.discard(future)
            if not future.done():
                future.cancel()

    async def wait_completed(
        self,
        *,
        timeout_seconds: float,
        allowed_item_types: AbstractSet[str],
    ) -> CompletedTurn:
        if self._turn_id is None:
            raise CodexProtocolError("Codex turn subscription is not bound")
        if self._wait_claimed:
            raise CodexProtocolError("Codex turn subscription wait has already been claimed")
        self._wait_claimed = True

        completed_items: list[JsonObject] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        while True:
            entry = await self._next_entry(timeout_seconds=max(0.0, deadline - loop.time()))
            method = entry.get("method")
            if method not in {
                "turn/started",
                "item/started",
                "item/completed",
                "turn/completed",
            }:
                raise CodexProtocolError("Codex turn emitted a server policy request")

            params = entry.get("params")
            if not isinstance(params, dict) or params.get("threadId") != self._thread_id:
                raise CodexProtocolError("Malformed Codex turn event thread")

            if method == "turn/started":
                self._validate_turn_id(params.get("turn"))
                continue
            if method in {"item/started", "item/completed"}:
                if params.get("turnId") != self._turn_id:
                    raise CodexProtocolError("Malformed Codex item event turn ID")
                item = self._validate_item(params.get("item"), allowed_item_types)
                if method == "item/completed":
                    completed_items.append(item)
                continue

            turn = params.get("turn")
            if not isinstance(turn, dict):
                raise CodexProtocolError("Malformed Codex completed turn")
            turn_id = turn.get("id")
            if not isinstance(turn_id, str) or not turn_id:
                raise CodexProtocolError("Codex completed turn ID must be a non-empty string")
            if turn_id != self._turn_id:
                raise CodexProtocolError("Codex completed event has the wrong turn ID")
            if "turnId" in params:
                legacy_turn_id = params["turnId"]
                if not isinstance(legacy_turn_id, str):
                    raise CodexProtocolError("Codex legacy turn ID must be a string")
                if legacy_turn_id != turn_id:
                    raise CodexProtocolError("Codex completed turn has the wrong turn ID")
            status = turn.get("status")
            if not isinstance(status, str):
                raise CodexProtocolError("Codex completed turn status must be a string")
            embedded_items = turn.get("items")
            if not isinstance(embedded_items, list):
                raise CodexProtocolError("Codex completed turn items must be an array")
            for embedded_item in embedded_items:
                self._validate_item(embedded_item, allowed_item_types)
            if status != "completed":
                raise _CodexTurnTerminalError("Codex turn ended without business success")
            return CompletedTurn(
                thread_id=self._thread_id,
                turn_id=turn_id,
                completed_items=tuple(completed_items),
            )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._unregister(self._thread_id, self)
        self._fail(CodexProtocolError("Codex turn subscription closed"), terminal=True)

    async def _next_entry(self, *, timeout_seconds: float) -> JsonObject:
        if self._failure is not None:
            raise self._failure
        entry = await asyncio.wait_for(self._events.get(), timeout=timeout_seconds)
        if self._failure is not None:
            raise self._failure
        if isinstance(entry, CodexAppServerError):
            raise entry
        return entry

    def _validate_turn_id(self, value: object) -> str:
        if not isinstance(value, dict):
            raise CodexProtocolError("Codex turn must be a JSON object")
        turn_id = value.get("id")
        if not isinstance(turn_id, str):
            raise CodexProtocolError("Codex turn ID must be a string")
        if turn_id != self._turn_id:
            raise CodexProtocolError("Codex event has the wrong turn ID")
        return turn_id

    @staticmethod
    def _validate_item(
        value: object,
        allowed_item_types: AbstractSet[str],
    ) -> JsonObject:
        if not isinstance(value, dict):
            raise CodexProtocolError("Codex turn item must be a JSON object")
        item_id = value.get("id")
        item_type = value.get("type")
        if not isinstance(item_id, str) or not isinstance(item_type, str):
            raise CodexProtocolError("Codex turn item ID and type must be strings")
        if item_type not in allowed_item_types:
            raise _CodexTurnPolicyError("Codex turn item type is not allowed")
        return value

    @staticmethod
    def _event_turn_id(event: JsonObject) -> str | None:
        params = event.get("params")
        if not isinstance(params, dict):
            return None
        method = event.get("method")
        if method in {"turn/started", "turn/completed"}:
            turn = params.get("turn")
            if not isinstance(turn, dict):
                return None
            turn_id = turn.get("id")
        else:
            turn_id = params.get("turnId")
        return turn_id if isinstance(turn_id, str) else None

    @classmethod
    def _targets_bound_turn(cls, event: JsonObject, bound_turn_id: str) -> bool:
        if event.get("method") != "turn/completed":
            event_turn_id = cls._event_turn_id(event)
            return event_turn_id is None or event_turn_id == bound_turn_id
        params = event.get("params")
        if not isinstance(params, dict):
            return True
        candidates: list[str] = []
        turn = params.get("turn")
        if isinstance(turn, dict):
            nested_turn_id = turn.get("id")
            if isinstance(nested_turn_id, str) and nested_turn_id:
                candidates.append(nested_turn_id)
        legacy_turn_id = params.get("turnId")
        if isinstance(legacy_turn_id, str) and legacy_turn_id:
            candidates.append(legacy_turn_id)
        return not candidates or bound_turn_id in candidates

    def _publish(self, event: JsonObject) -> None:
        if self._closed:
            return
        if self._turn_id is not None and not self._targets_bound_turn(event, self._turn_id):
            return
        self._publish_terminal(event)
        if self._failure is not None:
            return
        if self._events.full():
            self._fail(CodexProtocolError("Codex turn exceeded 256 queued lifecycle events"))
            return
        self._events.put_nowait(event)

    def _publish_server_request(self, request: JsonObject) -> None:
        if self._failure is not None or self._closed:
            return
        turn_id = self._event_turn_id(request)
        if self._turn_id is None:
            if turn_id in self._pending_policy_turn_ids:
                return
            if len(self._pending_policy_turn_ids) >= 256:
                self._fail(
                    CodexProtocolError("Codex turn exceeded 256 pending server policy requests")
                )
                return
            self._pending_policy_turn_ids.add(turn_id)
            return
        if turn_id is not None and turn_id != self._turn_id:
            return
        self._fail(_CodexTurnPolicyError("Codex turn emitted a server policy request"))

    def _publish_terminal(self, event: JsonObject) -> None:
        if self._turn_id is None or event.get("method") != "turn/completed":
            return
        params = event.get("params")
        if not isinstance(params, dict) or params.get("threadId") != self._thread_id:
            return
        turn = params.get("turn")
        if not isinstance(turn, dict):
            return
        nested_turn_id = turn.get("id")
        if (
            not isinstance(nested_turn_id, str)
            or not nested_turn_id
            or nested_turn_id != self._turn_id
            or not isinstance(turn.get("status"), str)
            or not isinstance(turn.get("items"), list)
        ):
            return
        if "turnId" in params:
            legacy_turn_id = params["turnId"]
            if not isinstance(legacy_turn_id, str) or legacy_turn_id != nested_turn_id:
                return
        if self._terminal_event is not None or self._terminal_error is not None:
            return
        self._terminal_event = event
        waiters = tuple(self._terminal_waiters)
        self._terminal_waiters.clear()
        for future in waiters:
            if not future.done():
                future.set_result(event)

    def _fail(self, error: CodexAppServerError, *, terminal: bool = False) -> None:
        if self._failure is None:
            self._failure = error
            if not self._events.full():
                self._events.put_nowait(error)
        if terminal and self._terminal_event is None and self._terminal_error is None:
            self._terminal_error = error
            waiters = tuple(self._terminal_waiters)
            self._terminal_waiters.clear()
            for future in waiters:
                if not future.done():
                    future.set_exception(error)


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
        self._server_request_tasks: set[asyncio.Task[None]] = set()
        self._unknown_response_count = 0
        self._malformed_line_count = 0
        self._write_lock = asyncio.Lock()
        self._retire_lock = asyncio.Lock()
        self._transport_error: CodexAppServerError | None = None
        self._shutdown_task: asyncio.Task[None] | None = None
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
        return await self._request(
            method,
            params,
            timeout_seconds=timeout_seconds,
            write_receipt=None,
        )

    async def _request_with_write_receipt(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float,
        write_receipt: asyncio.Event,
    ) -> JsonObject:
        return await self._request(
            method,
            params,
            timeout_seconds=timeout_seconds,
            write_receipt=write_receipt,
        )

    async def _request(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float,
        write_receipt: asyncio.Event | None,
    ) -> JsonObject:
        if self._transport_error is not None:
            raise self._transport_error
        request_id = self._next_id
        self._next_id += 1
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._send(
                {"id": request_id, "method": method, "params": dict(params)},
                write_receipt=write_receipt,
            )
            return await asyncio.wait_for(asyncio.shield(future), timeout=timeout_seconds)
        except BaseException:
            if self._pending.pop(request_id, None) is future and not future.done():
                future.cancel()
            elif future.done() and not future.cancelled():
                future.exception()
            raise

    async def notify(self, method: str, params: Mapping[str, object]) -> None:
        if self._transport_error is not None:
            raise self._transport_error
        await self._send({"method": method, "params": dict(params)})

    def register_turn(self, thread_id: str) -> TurnSubscription:
        if thread_id in self._subscriptions:
            return self._subscriptions[thread_id]
        subscription = TurnSubscription(thread_id, self._unregister_turn)
        self._subscriptions[thread_id] = subscription
        if self._transport_error is not None:
            subscription._fail(self._transport_error, terminal=True)
        return subscription

    def _unregister_turn(self, thread_id: str, subscription: TurnSubscription) -> None:
        if self._subscriptions.get(thread_id) is subscription:
            del self._subscriptions[thread_id]

    def register_server_request_handler(self, method: str, handler: ServerRequestHandler) -> None:
        self._server_request_handlers[method] = handler

    async def close(self) -> None:
        shutdown = self._ensure_shutdown(
            CodexTransportError("Codex app-server client closed"),
            grace_seconds=0.25,
            close_stdin=True,
        )
        await self._await_shutdown(shutdown)

    async def terminate(self, *, grace_seconds: float) -> None:
        shutdown = self._ensure_shutdown(
            CodexTransportError("Codex app-server process terminated"),
            grace_seconds=grace_seconds,
            close_stdin=False,
        )
        await self._await_shutdown(shutdown)

    async def _send(
        self,
        message: JsonObject,
        *,
        write_receipt: asyncio.Event | None = None,
    ) -> None:
        payload = (
            json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        )
        async with self._write_lock:
            if self._transport_error is not None:
                raise self._transport_error
            stdin = self._process.stdin
            if stdin is None or stdin.is_closing():
                error = CodexTransportError("Codex app-server stdin is unavailable")
                await self._retire(error)
                raise error
            write_failed = False
            try:
                stdin.write(payload)
                if write_receipt is not None:
                    write_receipt.set()
                await stdin.drain()
            except Exception:  # noqa: BLE001 - write/drain failures retire transport
                write_failed = True
            if write_failed:
                error = CodexTransportError("Codex app-server stdin write failed")
                await self._retire(error)
                raise error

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
                            f"Codex app-server JSON line exceeds {self._max_json_line_bytes} bytes"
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
                self._route_message(decoded)
        except asyncio.CancelledError:
            raise
        except (ValueError, asyncio.LimitOverrunError):
            await self._retire(
                CodexProtocolError(
                    f"Codex app-server JSON line exceeds {self._max_json_line_bytes} bytes"
                )
            )
        except Exception:  # noqa: BLE001 - reader failures must retire the transport
            await self._retire(CodexTransportError("Codex app-server stdout reader failed"))

    def _route_message(self, message: JsonObject) -> None:
        has_id = "id" in message
        has_method = isinstance(message.get("method"), str)
        if has_id and has_method:
            self._dispatch_server_request(message)
        elif has_id:
            self._handle_response(message)
        elif has_method:
            self._handle_notification(message)

    def _handle_response(self, message: JsonObject) -> None:
        request_id = message.get("id")
        if type(request_id) is not int:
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
            if type(code) is int and isinstance(rpc_message, str):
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
        method = message.get("method")
        if method not in {
            "turn/started",
            "item/started",
            "item/completed",
            "turn/completed",
        }:
            return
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
            except Exception:  # noqa: BLE001 - handler details must not cross the RPC boundary
                response = {
                    "id": message["id"],
                    "error": {"code": -32603, "message": "Internal error"},
                }
        await self._send(response)

    def _dispatch_server_request(self, message: JsonObject) -> None:
        if self._transport_error is not None:
            return
        params = message.get("params")
        if isinstance(params, dict):
            thread_id = params.get("threadId")
            if isinstance(thread_id, str):
                subscription = self._subscriptions.get(thread_id)
                if subscription is not None:
                    subscription._publish_server_request(message)
        task = asyncio.create_task(self._handle_server_request(message))
        self._server_request_tasks.add(task)
        task.add_done_callback(self._server_request_done)

    def _server_request_done(self, task: asyncio.Task[None]) -> None:
        self._server_request_tasks.discard(task)
        if not task.cancelled():
            task.exception()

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
        except Exception:  # noqa: BLE001 - reader failures must retire the transport
            await self._retire(CodexTransportError("Codex app-server stderr reader failed"))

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
                subscription._fail(error, terminal=True)

    async def _stop_process(self, *, grace_seconds: float) -> None:
        if self._process.returncode is not None:
            return
        try:
            self._process.terminate()
        except ProcessLookupError:
            await self._process.wait()
            return
        try:
            await asyncio.wait_for(self._process.wait(), timeout=max(0.0, grace_seconds))
        except TimeoutError:
            try:
                self._process.kill()
            except ProcessLookupError:
                pass
            await self._process.wait()

    def _ensure_shutdown(
        self,
        error: CodexTransportError,
        *,
        grace_seconds: float,
        close_stdin: bool,
    ) -> asyncio.Task[None]:
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(
                self._shutdown(
                    error,
                    grace_seconds=grace_seconds,
                    close_stdin=close_stdin,
                )
            )
        return self._shutdown_task

    async def _await_shutdown(self, shutdown: asyncio.Task[None]) -> None:
        cancellation: asyncio.CancelledError | None = None
        while True:
            try:
                await asyncio.shield(shutdown)
                break
            except asyncio.CancelledError as exc:
                cancellation = exc
                current = asyncio.current_task()
                if current is not None:
                    current.uncancel()
        if cancellation is not None:
            raise cancellation

    async def _shutdown(
        self,
        error: CodexTransportError,
        *,
        grace_seconds: float,
        close_stdin: bool,
    ) -> None:
        await self._retire(error)
        if close_stdin and self._process.stdin is not None and not self._process.stdin.is_closing():
            self._process.stdin.close()
        if not self._stdout_task.done():
            self._stdout_task.cancel()
        await asyncio.gather(self._stdout_task, return_exceptions=True)
        await self._finish_server_request_tasks()
        await self._stop_process(grace_seconds=grace_seconds)
        await self._finish_background_tasks()

    async def _finish_server_request_tasks(self) -> None:
        tasks = tuple(self._server_request_tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._server_request_tasks.difference_update(tasks)

    async def _finish_background_tasks(self) -> None:
        tasks = (self._stdout_task, self._stderr_task, self._process_task)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
