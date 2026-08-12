import asyncio
import inspect
import json
import os
import sys
from pathlib import Path

import pytest

from pet_companion.codex.app_server import (
    CodexAppServerClient,
    CodexProtocolError,
    CodexRpcError,
    CodexTransportError,
    _CodexTurnPolicyError,
    _CodexTurnTerminalError,
)

FAKE = Path("tests/fakes/codex_app_server.py")
MIB = 1024 * 1024


async def spawn_fake(
    scenario: str,
    *,
    capture: Path | None = None,
    stderr_tail_bytes: int = 32_768,
    max_json_line_bytes: int = 48 * MIB,
) -> CodexAppServerClient:
    argv = [sys.executable, str(FAKE), "--scenario", scenario]
    if capture is not None:
        argv.extend(("--capture", str(capture)))
    return await CodexAppServerClient.spawn(
        argv,
        env=os.environ,
        stderr_tail_bytes=stderr_tail_bytes,
        max_json_line_bytes=max_json_line_bytes,
    )


@pytest.mark.asyncio
async def test_concurrent_requests_receive_out_of_order_responses_by_id() -> None:
    client = await spawn_fake("response-out-of-order")
    try:
        first, second = await asyncio.gather(
            client.request("echo", {"sequence": 1}, timeout_seconds=1),
            client.request("echo", {"sequence": 2}, timeout_seconds=1),
        )
        assert first == {"sequence": 1}
        assert second == {"sequence": 2}
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_rpc_error_preserves_code_and_message() -> None:
    client = await spawn_fake("healthy-structured")
    try:
        with pytest.raises(CodexRpcError) as caught:
            await client.request("rpc/error", {}, timeout_seconds=1)
        assert caught.value.code == -32042
        assert caught.value.message == "synthetic error"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_boolean_rpc_code_is_rejected_as_malformed() -> None:
    client = await spawn_fake("healthy-structured")
    try:
        with pytest.raises(CodexProtocolError, match="Malformed"):
            await client.request("rpc/bool-error", {}, timeout_seconds=1)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_boolean_response_id_cannot_resolve_integer_request_one() -> None:
    client = await spawn_fake("healthy-structured")
    try:
        result = await client.request("boolean-id", {}, timeout_seconds=1)
        assert result["method"] == "boolean-id"
        assert client.unknown_response_count == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_notify_omits_request_id(tmp_path: Path) -> None:
    capture = tmp_path / "capture.jsonl"
    client = await spawn_fake("healthy-structured", capture=capture)
    try:
        await client.notify("client/ready", {"prompt": "must not be captured"})
        barrier = await client.request("capture/barrier", {}, timeout_seconds=2)
    finally:
        await client.close()

    records = [json.loads(line) for line in capture.read_text().splitlines()]
    assert barrier == {"method": "capture/barrier", "params": {}}
    assert records[:-1] == [{"method": "client/ready"}]
    assert records[-1] == {"method": "capture/barrier", "id": 1}
    assert "prompt" not in capture.read_text()


@pytest.mark.asyncio
async def test_unknown_response_is_ignored_and_counted() -> None:
    client = await spawn_fake("healthy-structured")
    try:
        result = await client.request("unknown-response", {}, timeout_seconds=1)
        assert result["method"] == "unknown-response"
        assert client.unknown_response_count == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_concurrent_writes_remain_complete_json_lines(tmp_path: Path) -> None:
    capture = tmp_path / "capture.jsonl"
    client = await spawn_fake("healthy-structured", capture=capture)
    try:
        await asyncio.gather(
            *(client.notify(f"notify/{index}", {"payload": "x" * 65_536}) for index in range(24))
        )
        barrier = await client.request("capture/barrier", {}, timeout_seconds=2)
    finally:
        await client.close()

    records = [json.loads(line) for line in capture.read_text().splitlines()]
    assert barrier == {"method": "capture/barrier", "params": {}}
    assert len(records) == 25
    assert {record["method"] for record in records[:-1]} == {
        f"notify/{index}" for index in range(24)
    }
    assert all(set(record) == {"method"} for record in records[:-1])
    assert records[-1] == {"method": "capture/barrier", "id": 1}


@pytest.mark.asyncio
async def test_close_fails_every_pending_request_once() -> None:
    client = await spawn_fake("hang-turn")
    requests = [
        asyncio.create_task(client.request("turn/start", {"turn": index}, timeout_seconds=10))
        for index in range(3)
    ]
    await asyncio.sleep(0.05)

    await asyncio.gather(client.close(), client.close())
    results = await asyncio.gather(*requests, return_exceptions=True)

    assert all(isinstance(result, CodexTransportError) for result in results)
    assert len({str(result) for result in results}) == 1


@pytest.mark.asyncio
async def test_nested_request_from_server_handler_does_not_deadlock_reader() -> None:
    client = await spawn_fake("server-request-nested")

    async def nested_handler(message: dict[str, object]) -> dict[str, object]:
        assert message["method"] == "policy/nested"
        return await client.request("nested/echo", {}, timeout_seconds=0.5)

    client.register_server_request_handler("policy/nested", nested_handler)
    try:
        result = await client.request("trigger", {}, timeout_seconds=1)
        assert result == {"handlerResult": {"nested": True}}
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_slow_server_handler_does_not_block_other_response() -> None:
    client = await spawn_fake("server-request-slow")
    release_handler = asyncio.Event()
    handler_finished = asyncio.Event()

    async def slow_handler(message: dict[str, object]) -> dict[str, object]:
        assert message["method"] == "policy/slow"
        await release_handler.wait()
        handler_finished.set()
        return {"allowed": True}

    client.register_server_request_handler("policy/slow", slow_handler)
    try:
        assert await client.request("trigger", {}, timeout_seconds=0.5) == {"triggered": True}
        assert not handler_finished.is_set()
        release_handler.set()
        await asyncio.wait_for(handler_finished.wait(), timeout=0.5)
    finally:
        release_handler.set()
        await client.close()


@pytest.mark.asyncio
async def test_server_handler_exception_returns_sanitized_internal_error() -> None:
    client = await spawn_fake("server-request-error")

    async def failing_handler(message: dict[str, object]) -> dict[str, object]:
        raise RuntimeError("TOP-SECRET handler detail")

    client.register_server_request_handler("policy/error", failing_handler)
    try:
        result = await client.request("trigger", {}, timeout_seconds=1)
        handler_response = result["handlerResponse"]
        assert handler_response["error"] == {"code": -32603, "message": "Internal error"}
        assert "TOP-SECRET" not in json.dumps(handler_response)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_close_cancels_and_gathers_server_handler_tasks() -> None:
    client = await spawn_fake("server-request-hang")
    handler_started = asyncio.Event()
    handler_cleaned_up = asyncio.Event()

    async def hanging_handler(message: dict[str, object]) -> dict[str, object]:
        handler_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            handler_cleaned_up.set()

    client.register_server_request_handler("policy/hang", hanging_handler)
    assert await client.request("trigger", {}, timeout_seconds=1) == {"triggered": True}
    await asyncio.wait_for(handler_started.wait(), timeout=0.5)

    await client.close()

    assert handler_cleaned_up.is_set()
    assert not client._server_request_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["close", "terminate"])
async def test_cancelled_shutdown_still_finishes_child_and_tasks(operation: str) -> None:
    client = await spawn_fake("ignore-interrupt")
    handler_started = asyncio.Event()
    handler_cleaned_up = asyncio.Event()

    async def hanging_handler(message: dict[str, object]) -> dict[str, object]:
        handler_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            handler_cleaned_up.set()

    client.register_server_request_handler("policy/hang", hanging_handler)
    await client.notify("trigger-handler", {})
    await asyncio.wait_for(handler_started.wait(), timeout=0.5)
    if operation == "close":
        shutdown = asyncio.create_task(client.close())
    else:
        shutdown = asyncio.create_task(client.terminate(grace_seconds=0.2))
    await asyncio.sleep(0.02)
    shutdown.cancel()

    try:
        with pytest.raises(asyncio.CancelledError):
            await shutdown
        assert client._process.returncode is not None
        assert handler_cleaned_up.is_set()
        assert not client._server_request_tasks
        assert all(
            task.done() for task in (client._stdout_task, client._stderr_task, client._process_task)
        )
    finally:
        await client.terminate(grace_seconds=0)


@pytest.mark.asyncio
async def test_write_retirement_race_consumes_pending_future_exception() -> None:
    client = await spawn_fake("hang-turn")
    loop = asyncio.get_running_loop()
    original_handler = loop.get_exception_handler()
    unhandled: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    await client._write_lock.acquire()
    request = asyncio.create_task(client.request("blocked/write", {}, timeout_seconds=1))
    while not client._pending:
        await asyncio.sleep(0)
    pending_future = next(iter(client._pending.values()))
    shutdown = asyncio.create_task(client.close())
    while client._transport_error is None:
        await asyncio.sleep(0)
    client._write_lock.release()

    try:
        try:
            await request
        except CodexTransportError:
            pass
        else:
            raise AssertionError("blocked request must fail when the client closes")
        del request
        await shutdown
        assert not pending_future._log_traceback
        assert not [
            context
            for context in unhandled
            if context.get("message") == "Future exception was never retrieved"
        ]
    finally:
        if pending_future._log_traceback:
            pending_future.exception()
        if client._write_lock.locked():
            client._write_lock.release()
        loop.set_exception_handler(original_handler)
        await client.terminate(grace_seconds=0)


@pytest.mark.asyncio
async def test_stderr_tail_is_bounded_in_bytes() -> None:
    client = await spawn_fake("healthy-structured", stderr_tail_bytes=32_768)
    try:
        await client.request("stderr-tail", {}, timeout_seconds=1)
        for _ in range(20):
            if len(client.stderr_tail) == 32_768:
                break
            await asyncio.sleep(0.01)
        assert isinstance(client.stderr_tail, bytes)
        assert len(client.stderr_tail) == 32_768
        assert client.stderr_tail == b"x" * 32_768
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_one_mib_base64_notification_crosses_reader_intact() -> None:
    client = await spawn_fake("healthy-image")
    subscription = client.register_turn("thread-image")
    try:
        response = await client.request(
            "turn/start",
            {"threadId": "thread-image", "turnId": "turn-image"},
            timeout_seconds=2,
        )
        subscription.bind_turn_id(response["turn"]["id"])
        completed = await subscription.wait_completed(
            timeout_seconds=1, allowed_item_types={"imageGeneration"}
        )
        assert response == {"turn": {"id": "turn-image"}}
        assert completed.thread_id == "thread-image"
        assert completed.turn_id == "turn-image"
        assert len(completed.completed_items) == 1
        item = completed.completed_items[0]
        assert item["id"] == "item-fixture-image"
        assert item["type"] == "imageGeneration"
        assert item["status"] == "completed"
        assert item["result"] == "A" * MIB
        assert len(item["result"]) == MIB
        assert item["savedPath"] == "/tmp/petlive-fixture/generated.png"
        assert "image" not in item
    finally:
        subscription.close()
        await client.close()


def item_event(
    method: str,
    *,
    thread_id: str = "thread-route",
    turn_id: str = "turn-route",
    item_id: str = "item-route",
    item_type: object = "agentMessage",
) -> dict[str, object]:
    return {
        "method": method,
        "params": {
            "threadId": thread_id,
            "turnId": turn_id,
            "item": {"id": item_id, "type": item_type, "text": "done"},
        },
    }


def terminal_event(
    *,
    thread_id: object = "thread-route",
    turn_id: object = "turn-route",
    status: object = "completed",
    items: object = None,
    legacy_turn_id: bool = True,
) -> dict[str, object]:
    turn: dict[str, object] = {"id": turn_id, "status": status}
    turn["items"] = [] if items is None else items
    params: dict[str, object] = {"threadId": thread_id, "turn": turn}
    if legacy_turn_id:
        params["turnId"] = turn_id
    return {
        "method": "turn/completed",
        "params": params,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "thread_id", "turn_id", "allowed_type", "expected_item_id"),
    [
        (
            "fixture-structured",
            "thread-fixture-structured",
            "turn-fixture-structured",
            "agentMessage",
            "item-fixture-structured",
        ),
        (
            "fixture-image",
            "thread-fixture-image",
            "turn-fixture-image",
            "imageGeneration",
            "item-fixture-image",
        ),
    ],
)
async def test_cli_0146_fixture_replay_routes_authoritative_terminal(
    scenario: str,
    thread_id: str,
    turn_id: str,
    allowed_type: str,
    expected_item_id: str,
) -> None:
    client = await spawn_fake(scenario)
    try:
        thread_response = await client.request("thread/start", {}, timeout_seconds=0.5)
        assert thread_response == {"thread": {"id": thread_id}}
        subscription = client.register_turn(thread_id)
        try:
            turn_response = await client.request("turn/start", {}, timeout_seconds=0.5)
            assert turn_response == {"turn": {"id": turn_id}}
            subscription.bind_turn_id(turn_response["turn"]["id"])

            completed = await subscription.wait_completed(
                timeout_seconds=0.5, allowed_item_types={allowed_type}
            )
            assert completed.thread_id == thread_id
            assert completed.turn_id == turn_id
            assert [item["id"] for item in completed.completed_items] == [expected_item_id]
        finally:
            subscription.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_events_before_turn_start_response_are_retained_until_binding() -> None:
    client = await spawn_fake("events-before-turn-response")
    subscription = client.register_turn("thread-early")
    try:
        response = await client.request(
            "turn/start",
            {"threadId": "thread-early", "turnId": "turn-early"},
            timeout_seconds=1,
        )
        subscription.bind_turn_id(response["turn"]["id"])

        completed = await subscription.wait_completed(
            timeout_seconds=0.5, allowed_item_types={"imageGeneration"}
        )

        assert completed.thread_id == "thread-early"
        assert completed.turn_id == "turn-early"
        assert [item["id"] for item in completed.completed_items] == ["item-fixture-image-0"]
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_wrong_thread_and_turn_events_never_cross_subscription() -> None:
    client = await spawn_fake("hang-turn")
    first = client.register_turn("thread-route")
    second = client.register_turn("thread-other")
    first.bind_turn_id("turn-route")
    second.bind_turn_id("turn-other")
    try:
        client._route_message(
            item_event("item/completed", thread_id="thread-other", turn_id="turn-route")
        )
        client._route_message(
            item_event("item/completed", thread_id="thread-route", turn_id="turn-wrong")
        )
        client._route_message(item_event("item/completed", item_id="item-first"))
        client._route_message(terminal_event())
        client._route_message(
            item_event(
                "item/completed",
                thread_id="thread-other",
                turn_id="turn-other",
                item_id="item-second",
            )
        )
        client._route_message(terminal_event(thread_id="thread-other", turn_id="turn-other"))

        completed_first, completed_second = await asyncio.gather(
            first.wait_completed(timeout_seconds=0.5, allowed_item_types={"agentMessage"}),
            second.wait_completed(timeout_seconds=0.5, allowed_item_types={"agentMessage"}),
        )
        assert [item["id"] for item in completed_first.completed_items] == ["item-first"]
        assert [item["id"] for item in completed_second.completed_items] == ["item-second"]
    finally:
        first.close()
        second.close()
        await client.close()


@pytest.mark.asyncio
async def test_binding_discards_queued_events_for_other_turns() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-route")
    try:
        client._route_message(item_event("item/completed", turn_id="turn-old", item_id="item-old"))
        client._route_message(item_event("item/completed", item_id="item-current"))
        client._route_message(terminal_event())
        subscription.bind_turn_id("turn-route")

        completed = await subscription.wait_completed(
            timeout_seconds=0.5, allowed_item_types={"agentMessage"}
        )
        assert [item["id"] for item in completed.completed_items] == ["item-current"]
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_0146_terminal_uses_nested_turn_id_without_legacy_top_level() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-route")
    subscription.bind_turn_id("turn-route")
    event = terminal_event(legacy_turn_id=False)
    terminal_wait = asyncio.create_task(subscription.wait_terminal(timeout_seconds=0.5))
    try:
        client._route_message(event)

        completed = await subscription.wait_completed(
            timeout_seconds=0.5,
            allowed_item_types={"agentMessage"},
        )
        assert completed.turn_id == "turn-route"
        assert await terminal_wait == event
    finally:
        if not terminal_wait.done():
            terminal_wait.cancel()
            await asyncio.gather(terminal_wait, return_exceptions=True)
        subscription.close()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_turn_id", [7, "", "turn-conflict"])
async def test_optional_legacy_terminal_turn_id_must_match_nested_and_bound(
    legacy_turn_id: object,
) -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-route")
    subscription.bind_turn_id("turn-route")
    try:
        event = terminal_event()
        event["params"]["turnId"] = legacy_turn_id  # type: ignore[index]
        client._route_message(event)

        with pytest.raises(CodexProtocolError, match="turn ID"):
            await subscription.wait_completed(
                timeout_seconds=0.5,
                allowed_item_types={"agentMessage"},
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_routes_item_started_and_completed_but_never_queues_deltas() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-route")
    subscription.bind_turn_id("turn-route")
    try:
        for index in range(300):
            client._route_message(
                {
                    "method": "item/agentMessage/delta",
                    "params": {
                        "threadId": "thread-route",
                        "turnId": "turn-route",
                        "itemId": "item-route",
                        "delta": str(index),
                    },
                }
            )
        client._route_message(item_event("item/started"))
        client._route_message(item_event("item/completed"))
        client._route_message(terminal_event())

        completed = await subscription.wait_completed(
            timeout_seconds=0.5, allowed_item_types={"agentMessage"}
        )
        assert completed.completed_items == (
            {"id": "item-route", "type": "agentMessage", "text": "done"},
        )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "item_type",
    [
        "commandExecution",
        "fileChange",
        "mcpToolCall",
        "dynamicToolCall",
        "collabAgentToolCall",
        "webSearch",
        "imageGeneration",
        "futureBehavior",
    ],
)
async def test_forbidden_started_item_fails_immediately_without_completion(
    item_type: str,
) -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-route")
    subscription.bind_turn_id("turn-route")
    try:
        client._route_message(item_event("item/started", item_type=item_type))

        with pytest.raises(CodexProtocolError, match="^Codex turn item type is not allowed$"):
            await subscription.wait_completed(
                timeout_seconds=0.1, allowed_item_types={"agentMessage"}
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_subscription_overflow_fails_instead_of_dropping_completion() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-route")
    subscription.bind_turn_id("turn-route")
    try:
        for index in range(256):
            client._route_message(item_event("item/started", item_id=f"item-{index}"))
        client._route_message(terminal_event())

        with pytest.raises(CodexProtocolError, match="256"):
            await subscription.wait_completed(
                timeout_seconds=0.1, allowed_item_types={"agentMessage"}
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["failed", "interrupted", None, 7])
async def test_only_completed_terminal_status_is_business_success(status: object) -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-route")
    subscription.bind_turn_id("turn-route")
    try:
        event = terminal_event(status=status)
        if status is None:
            del event["params"]["turn"]["status"]
        client._route_message(event)

        expected_error = (
            _CodexTurnTerminalError if status in {"failed", "interrupted"} else CodexProtocolError
        )
        with pytest.raises(expected_error):
            await subscription.wait_completed(
                timeout_seconds=0.1, allowed_item_types={"agentMessage"}
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [
        {"method": "turn/completed", "params": {"threadId": "thread-route"}},
        {
            "method": "turn/completed",
            "params": {"threadId": "thread-route", "turn": {"status": "completed", "items": []}},
        },
        terminal_event(turn_id=7),
        terminal_event(items={}),
        terminal_event(items=[{"id": "item-no-type"}]),
    ],
)
async def test_malformed_terminal_event_fails_closed(event: dict[str, object]) -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-route")
    subscription.bind_turn_id("turn-route")
    try:
        client._route_message(event)

        with pytest.raises(CodexProtocolError):
            await subscription.wait_completed(
                timeout_seconds=0.1, allowed_item_types={"agentMessage"}
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_terminal_embedded_item_is_validated_against_allowlist() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-route")
    subscription.bind_turn_id("turn-route")
    try:
        client._route_message(
            terminal_event(items=[{"id": "item-hidden", "type": "commandExecution"}])
        )

        with pytest.raises(CodexProtocolError, match="^Codex turn item type is not allowed$"):
            await subscription.wait_completed(
                timeout_seconds=0.1, allowed_item_types={"agentMessage"}
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_optional_terminal_turn_id_must_match_params_and_binding() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-optional-turn-id")
    subscription.bind_turn_id("turn-optional-turn-id")
    try:
        client._route_message(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "thread-optional-turn-id",
                    "turnId": "turn-optional-turn-id",
                    "turn": {
                        "id": "turn-conflicting-id",
                        "status": "completed",
                    },
                },
            }
        )

        with pytest.raises(CodexProtocolError, match="wrong turn ID"):
            await subscription.wait_completed(
                timeout_seconds=0.5, allowed_item_types={"agentMessage"}
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_eof_fails_wait_without_returning_partial_items() -> None:
    client = await spawn_fake("stdout-eof")
    subscription = client.register_turn("thread-route")
    subscription.bind_turn_id("turn-route")
    client._route_message(item_event("item/completed", item_id="item-partial"))
    waiter = asyncio.create_task(
        subscription.wait_completed(timeout_seconds=0.5, allowed_item_types={"agentMessage"})
    )
    try:
        with pytest.raises(CodexTransportError):
            await client.request("trigger", {}, timeout_seconds=0.5)
        with pytest.raises(CodexTransportError):
            await waiter
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_method",
    [
        "item/commandExecution/requestApproval",
        "item/tool/requestUserInput",
    ],
)
async def test_matching_server_request_marks_policy_before_default_reply(
    request_method: str,
) -> None:
    client = await spawn_fake("server-request-policy")
    subscription = client.register_turn("thread-policy")
    subscription.bind_turn_id("turn-policy")
    try:
        response, policy_failure = await asyncio.gather(
            client.request(
                "trigger",
                {
                    "threadId": "thread-policy",
                    "turnId": "turn-policy",
                    "requestMethod": request_method,
                },
                timeout_seconds=0.5,
            ),
            subscription.wait_completed(timeout_seconds=0.5, allowed_item_types={"agentMessage"}),
            return_exceptions=True,
        )
        assert isinstance(policy_failure, CodexProtocolError)
        assert str(policy_failure) == "Codex turn emitted a server policy request"
        assert response == {
            "handlerResponse": {
                "id": 70_000,
                "error": {
                    "code": -32601,
                    "message": f"Method not found: {request_method}",
                },
            }
        }
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_policy_request_failure_outranks_already_queued_terminal() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-policy-priority")
    subscription.bind_turn_id("turn-policy-priority")
    try:
        client._route_message(
            terminal_event(
                thread_id="thread-policy-priority",
                turn_id="turn-policy-priority",
            )
        )
        client._route_message(
            {
                "id": 70_001,
                "method": "item/commandExecution/requestApproval",
                "params": {
                    "threadId": "thread-policy-priority",
                    "turnId": "turn-policy-priority",
                },
            }
        )

        with pytest.raises(
            CodexProtocolError,
            match="^Codex turn emitted a server policy request$",
        ):
            await subscription.wait_completed(
                timeout_seconds=0.5, allowed_item_types={"agentMessage"}
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_wrong_turn_server_request_does_not_poison_subscription() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-policy-isolated")
    subscription.bind_turn_id("turn-policy-isolated")
    try:
        client._route_message(
            {
                "id": 70_002,
                "method": "item/tool/requestUserInput",
                "params": {
                    "threadId": "thread-policy-isolated",
                    "turnId": "turn-other",
                },
            }
        )
        client._route_message(
            terminal_event(
                thread_id="thread-policy-isolated",
                turn_id="turn-policy-isolated",
            )
        )

        completed = await subscription.wait_completed(
            timeout_seconds=0.5, allowed_item_types={"agentMessage"}
        )
        assert completed.turn_id == "turn-policy-isolated"
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_unroutable_malformed_lifecycle_events_poison_no_subscription() -> None:
    client = await spawn_fake("hang-turn")
    first = client.register_turn("thread-malformed-first")
    second = client.register_turn("thread-malformed-second")
    first.bind_turn_id("turn-malformed-first")
    second.bind_turn_id("turn-malformed-second")
    try:
        client._route_message({"method": "turn/completed", "params": []})
        client._route_message({"method": "turn/completed", "params": {"threadId": 7, "turn": {}}})
        client._route_message(
            terminal_event(
                thread_id="thread-malformed-first",
                turn_id="turn-malformed-first",
            )
        )
        client._route_message(
            terminal_event(
                thread_id="thread-malformed-second",
                turn_id="turn-malformed-second",
            )
        )

        completed_first, completed_second = await asyncio.gather(
            first.wait_completed(timeout_seconds=0.5, allowed_item_types={"agentMessage"}),
            second.wait_completed(timeout_seconds=0.5, allowed_item_types={"agentMessage"}),
        )
        assert completed_first.turn_id == "turn-malformed-first"
        assert completed_second.turn_id == "turn-malformed-second"
    finally:
        first.close()
        second.close()
        await client.close()


@pytest.mark.asyncio
async def test_routable_malformed_event_fails_only_target_subscription() -> None:
    client = await spawn_fake("hang-turn")
    target = client.register_turn("thread-malformed-target")
    other = client.register_turn("thread-malformed-other")
    target.bind_turn_id("turn-malformed-target")
    other.bind_turn_id("turn-malformed-other")
    try:
        client._route_message(
            {
                "method": "turn/completed",
                "params": {"threadId": "thread-malformed-target"},
            }
        )
        client._route_message(
            terminal_event(
                thread_id="thread-malformed-other",
                turn_id="turn-malformed-other",
            )
        )

        target_result, other_result = await asyncio.gather(
            target.wait_completed(timeout_seconds=0.5, allowed_item_types={"agentMessage"}),
            other.wait_completed(timeout_seconds=0.5, allowed_item_types={"agentMessage"}),
            return_exceptions=True,
        )
        assert isinstance(target_result, CodexProtocolError)
        assert other_result.turn_id == "turn-malformed-other"
    finally:
        target.close()
        other.close()
        await client.close()


@pytest.mark.asyncio
async def test_concurrent_and_sequential_duplicate_waits_are_rejected() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-single-consumer")
    subscription.bind_turn_id("turn-single-consumer")
    first_wait = asyncio.create_task(
        subscription.wait_completed(timeout_seconds=0.5, allowed_item_types={"agentMessage"})
    )
    await asyncio.sleep(0)
    try:
        with pytest.raises(CodexProtocolError, match="already been claimed"):
            await asyncio.wait_for(
                subscription.wait_completed(
                    timeout_seconds=0.5, allowed_item_types={"agentMessage"}
                ),
                timeout=0.1,
            )
        client._route_message(
            item_event(
                "item/completed",
                thread_id="thread-single-consumer",
                turn_id="turn-single-consumer",
                item_id="item-first",
            )
        )
        client._route_message(
            item_event(
                "item/completed",
                thread_id="thread-single-consumer",
                turn_id="turn-single-consumer",
                item_id="item-second",
            )
        )
        client._route_message(
            terminal_event(
                thread_id="thread-single-consumer",
                turn_id="turn-single-consumer",
            )
        )
        completed = await first_wait
        assert [item["id"] for item in completed.completed_items] == [
            "item-first",
            "item-second",
        ]

        with pytest.raises(CodexProtocolError, match="already been claimed"):
            await subscription.wait_completed(
                timeout_seconds=0.1, allowed_item_types={"agentMessage"}
            )
    finally:
        if not first_wait.done():
            first_wait.cancel()
            await asyncio.gather(first_wait, return_exceptions=True)
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_wait_remains_claimed_after_timeout() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-timeout-claimed")
    subscription.bind_turn_id("turn-timeout-claimed")
    try:
        with pytest.raises(TimeoutError):
            await subscription.wait_completed(
                timeout_seconds=0.01, allowed_item_types={"agentMessage"}
            )
        with pytest.raises(CodexProtocolError, match="already been claimed"):
            await subscription.wait_completed(
                timeout_seconds=0.1, allowed_item_types={"agentMessage"}
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_wait_remains_claimed_after_cancellation() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-cancelled-claimed")
    subscription.bind_turn_id("turn-cancelled-claimed")
    first_wait = asyncio.create_task(
        subscription.wait_completed(timeout_seconds=1, allowed_item_types={"agentMessage"})
    )
    await asyncio.sleep(0)
    first_wait.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await first_wait
        with pytest.raises(CodexProtocolError, match="already been claimed"):
            await subscription.wait_completed(
                timeout_seconds=0.1, allowed_item_types={"agentMessage"}
            )
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_prebind_policy_turn_tracking_is_bounded() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-policy-bound")
    try:
        for index in range(257):
            client._route_message(
                {
                    "id": 80_000 + index,
                    "method": "item/commandExecution/requestApproval",
                    "params": {
                        "threadId": "thread-policy-bound",
                        "turnId": f"turn-untrusted-{index}",
                    },
                }
            )
        subscription.bind_turn_id("turn-policy-bound")

        with pytest.raises(CodexProtocolError, match="256"):
            await subscription.wait_completed(
                timeout_seconds=0.5, allowed_item_types={"agentMessage"}
            )
        assert len(subscription._pending_policy_turn_ids) <= 256
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_close_is_idempotent_unregisters_and_reregister_is_fresh() -> None:
    client = await spawn_fake("hang-turn")
    original = client.register_turn("thread-route")
    original.bind_turn_id("turn-route")
    original.close()
    original.close()

    fresh = client.register_turn("thread-route")
    try:
        assert fresh is not original
        assert client._subscriptions == {"thread-route": fresh}
        fresh.bind_turn_id("turn-fresh")
        client._route_message(
            item_event("item/completed", turn_id="turn-fresh", item_id="item-fresh")
        )
        client._route_message(terminal_event(turn_id="turn-fresh"))
        completed = await fresh.wait_completed(
            timeout_seconds=0.5, allowed_item_types={"agentMessage"}
        )
        assert [item["id"] for item in completed.completed_items] == ["item-fresh"]
    finally:
        fresh.close()
        await client.close()


@pytest.mark.asyncio
async def test_line_one_byte_over_injected_limit_is_protocol_error() -> None:
    max_bytes = 256
    client = await spawn_fake("healthy-structured", max_json_line_bytes=max_bytes)
    try:
        with pytest.raises(CodexProtocolError, match="256"):
            await client.request("oversized-line", {"lineBytes": max_bytes + 1}, timeout_seconds=1)
    finally:
        await client.close()


def test_spawn_default_json_line_limit_is_exactly_48_mib() -> None:
    parameter = inspect.signature(CodexAppServerClient.spawn).parameters["max_json_line_bytes"]
    assert parameter.default == 48 * MIB


def test_wire_fixtures_are_jsonl_without_machine_specific_paths() -> None:
    fixture_dir = Path("tests/fixtures/codex_app_server")
    for fixture in (fixture_dir / "structured-turn.jsonl", fixture_dir / "image-turn.jsonl"):
        text = fixture.read_text()
        assert text.endswith("\n")
        assert all(isinstance(json.loads(line), dict) for line in text.splitlines())
        assert "/tmp/petlive-fixture" in text
        assert "/Users/" not in text


def test_structured_fixture_uses_cli_0146_agent_message_shape() -> None:
    messages = [
        json.loads(line)
        for line in Path("tests/fixtures/codex_app_server/structured-turn.jsonl")
        .read_text()
        .splitlines()
    ]
    item = next(message for message in messages if message.get("method") == "item/completed")[
        "params"
    ]["item"]

    assert item == {
        "id": "item-fixture-structured",
        "type": "agentMessage",
        "text": '{"ok":true}',
        "phase": "final_answer",
    }


def test_image_fixture_uses_cli_0146_image_generation_shape() -> None:
    messages = [
        json.loads(line)
        for line in Path("tests/fixtures/codex_app_server/image-turn.jsonl")
        .read_text()
        .splitlines()
    ]
    item = next(message for message in messages if message.get("method") == "item/completed")[
        "params"
    ]["item"]

    assert item["id"] == "item-fixture-image"
    assert item["type"] == "imageGeneration"
    assert item["status"] == "completed"
    assert item["result"] == "QUFBQQ=="
    assert item["savedPath"] == "/tmp/petlive-fixture/generated.png"
    assert "path" not in item


@pytest.mark.asyncio
async def test_terminal_authority_wait_survives_policy_failure_without_consuming_events() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-terminal-authority")
    subscription.bind_turn_id("turn-terminal-authority")
    terminal_wait = asyncio.create_task(subscription.wait_terminal(timeout_seconds=0.5))
    try:
        client._route_message(
            {
                "id": 91_001,
                "method": "item/commandExecution/requestApproval",
                "params": {
                    "threadId": "thread-terminal-authority",
                    "turnId": "turn-terminal-authority",
                },
            }
        )
        with pytest.raises(CodexProtocolError, match="server policy request"):
            await subscription.wait_completed(
                timeout_seconds=0.1,
                allowed_item_types={"agentMessage"},
            )

        event = terminal_event(
            thread_id="thread-terminal-authority",
            turn_id="turn-terminal-authority",
        )
        client._route_message(event)

        assert await terminal_wait == event
    finally:
        if not terminal_wait.done():
            terminal_wait.cancel()
            await asyncio.gather(terminal_wait, return_exceptions=True)
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_terminal_authority_wait_is_failed_by_transport_retirement() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-terminal-transport")
    subscription.bind_turn_id("turn-terminal-transport")
    terminal_wait = asyncio.create_task(subscription.wait_terminal(timeout_seconds=1))
    await asyncio.sleep(0)

    await client.close()

    with pytest.raises(CodexTransportError):
        await terminal_wait
    subscription.close()


@pytest.mark.asyncio
async def test_internal_write_receipt_distinguishes_before_and_after_jsonl_write() -> None:
    client = await spawn_fake("hang-turn-start")
    before_write = asyncio.Event()
    after_write = asyncio.Event()
    await client._write_lock.acquire()
    blocked = asyncio.create_task(
        client._request_with_write_receipt(
            "turn/start",
            {"threadId": "thread-before-write"},
            timeout_seconds=1,
            write_receipt=before_write,
        )
    )
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(blocked, timeout=0.02)
        assert not before_write.is_set()
    finally:
        client._write_lock.release()

    written = asyncio.create_task(
        client._request_with_write_receipt(
            "turn/start",
            {"threadId": "thread-after-write"},
            timeout_seconds=0.02,
            write_receipt=after_write,
        )
    )
    try:
        with pytest.raises(TimeoutError):
            await written
        assert after_write.is_set()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_kind", ["oserror", "runtime_error"])
async def test_post_write_drain_failure_is_a_fixed_payload_free_transport_error(
    monkeypatch: pytest.MonkeyPatch,
    failure_kind: str,
) -> None:
    secret = "person@example.invalid /Users/private/drain-secret"
    client = await spawn_fake("hang-turn-start")
    stdin = client._process.stdin
    assert stdin is not None
    receipt = asyncio.Event()
    drain_started = asyncio.Event()
    release_drain = asyncio.Event()
    loop = asyncio.get_running_loop()
    original_handler = loop.get_exception_handler()
    unhandled: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))

    async def failed_drain() -> None:
        drain_started.set()
        await release_drain.wait()
        if failure_kind == "oserror":
            raise OSError(5, secret)
        raise RuntimeError(secret)

    monkeypatch.setattr(stdin, "drain", failed_drain)
    request = asyncio.create_task(
        client._request_with_write_receipt(
            "turn/start",
            {"threadId": "thread-post-write-failure"},
            timeout_seconds=0.2,
            write_receipt=receipt,
        )
    )
    try:
        await asyncio.wait_for(drain_started.wait(), timeout=0.1)
        pending_future = next(iter(client._pending.values()))
        release_drain.set()
        with pytest.raises(CodexTransportError) as caught:
            await request

        error = caught.value
        assert receipt.is_set()
        assert str(error) == "Codex app-server stdin write failed"
        assert error.__cause__ is None
        assert error.__context__ is None
        assert client._transport_error is error
        retained = repr((error, error.__cause__, error.__context__))
        assert secret not in retained
        assert "person@example.invalid" not in retained
        assert "/Users/private" not in retained
        assert client._pending == {}
        assert not pending_future._log_traceback
        await asyncio.sleep(0)
        assert not [
            context
            for context in unhandled
            if context.get("message") == "Future exception was never retrieved"
        ]
    finally:
        if not request.done():
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
        loop.set_exception_handler(original_handler)
        await client.close()


@pytest.mark.asyncio
async def test_terminal_authority_prebind_filters_mismatched_turn() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-terminal-prebind")
    wrong = terminal_event(thread_id="thread-terminal-prebind", turn_id="turn-wrong")
    target = terminal_event(thread_id="thread-terminal-prebind", turn_id="turn-target")
    client._route_message(wrong)
    client._route_message(target)
    subscription.bind_turn_id("turn-target")
    try:
        assert await subscription.wait_terminal(timeout_seconds=0.1) == target
    finally:
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_terminal_authority_ignores_mismatched_nested_turn_id() -> None:
    client = await spawn_fake("hang-turn")
    subscription = client.register_turn("thread-terminal-nested")
    subscription.bind_turn_id("turn-terminal-nested")
    wrong = terminal_event(thread_id="thread-terminal-nested", turn_id="turn-terminal-nested")
    wrong["params"]["turn"]["id"] = "turn-nested-wrong"
    target = terminal_event(thread_id="thread-terminal-nested", turn_id="turn-terminal-nested")
    terminal_wait = asyncio.create_task(subscription.wait_terminal(timeout_seconds=0.2))
    try:
        client._route_message(wrong)
        await asyncio.sleep(0)
        assert not terminal_wait.done()
        client._route_message(target)
        assert await terminal_wait == target
    finally:
        if not terminal_wait.done():
            terminal_wait.cancel()
            await asyncio.gather(terminal_wait, return_exceptions=True)
        subscription.close()
        await client.close()


@pytest.mark.asyncio
async def test_turn_policy_and_unsuccessful_terminal_have_typed_internal_reasons() -> None:
    client = await spawn_fake("hang-turn")
    policy = client.register_turn("thread-typed-policy")
    policy.bind_turn_id("turn-typed-policy")
    terminal = client.register_turn("thread-typed-terminal")
    terminal.bind_turn_id("turn-typed-terminal")
    try:
        client._route_message(
            item_event(
                "item/started",
                thread_id="thread-typed-policy",
                turn_id="turn-typed-policy",
                item_type="commandExecution",
            )
        )
        with pytest.raises(_CodexTurnPolicyError):
            await policy.wait_completed(timeout_seconds=0.1, allowed_item_types={"agentMessage"})

        failed = terminal_event(
            thread_id="thread-typed-terminal",
            turn_id="turn-typed-terminal",
            status="failed",
        )
        client._route_message(failed)
        with pytest.raises(_CodexTurnTerminalError):
            await terminal.wait_completed(timeout_seconds=0.1, allowed_item_types={"agentMessage"})
    finally:
        policy.close()
        terminal.close()
        await client.close()


@pytest.mark.asyncio
async def test_typed_turn_failure_messages_never_echo_untrusted_type_or_status() -> None:
    client = await spawn_fake("hang-turn")
    policy = client.register_turn("thread-redacted-policy")
    policy.bind_turn_id("turn-redacted-policy")
    terminal = client.register_turn("thread-redacted-terminal")
    terminal.bind_turn_id("turn-redacted-terminal")
    policy_secret = "commandExecution-person@example.invalid-/Users/private"
    status_secret = "failed-person@example.invalid-/Users/private"
    try:
        client._route_message(
            item_event(
                "item/started",
                thread_id="thread-redacted-policy",
                turn_id="turn-redacted-policy",
                item_type=policy_secret,
            )
        )
        with pytest.raises(_CodexTurnPolicyError) as policy_error:
            await policy.wait_completed(timeout_seconds=0.1, allowed_item_types={"agentMessage"})
        client._route_message(
            terminal_event(
                thread_id="thread-redacted-terminal",
                turn_id="turn-redacted-terminal",
                status=status_secret,
            )
        )
        with pytest.raises(_CodexTurnTerminalError) as terminal_error:
            await terminal.wait_completed(timeout_seconds=0.1, allowed_item_types={"agentMessage"})

        retained = repr((policy_error.value, terminal_error.value))
        assert policy_secret not in retained
        assert status_secret not in retained
        assert "/Users/private" not in retained
    finally:
        policy.close()
        terminal.close()
        await client.close()
