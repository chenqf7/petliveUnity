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
        await asyncio.sleep(0.05)
    finally:
        await client.close()

    records = [json.loads(line) for line in capture.read_text().splitlines()]
    assert records == [{"method": "client/ready"}]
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
        await asyncio.sleep(0.05)
    finally:
        await client.close()

    records = [json.loads(line) for line in capture.read_text().splitlines()]
    assert {record["method"] for record in records} == {f"notify/{index}" for index in range(24)}
    assert all(set(record) == {"method"} for record in records)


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
            task.done()
            for task in (client._stdout_task, client._stderr_task, client._process_task)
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
        event = await subscription.next_event(timeout_seconds=1)
        assert response == {"turn": {"id": "turn-image"}}
        assert event["method"] == "item/completed"
        item = event["params"]["item"]
        assert item["id"] == "item-fixture-image"
        assert item["type"] == "imageGeneration"
        assert item["status"] == "completed"
        assert item["result"] == "A" * MIB
        assert len(item["result"]) == MIB
        assert item["savedPath"] == "/tmp/petlive-fixture/generated.png"
        assert "image" not in item
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_line_one_byte_over_injected_limit_is_protocol_error() -> None:
    max_bytes = 256
    client = await spawn_fake("healthy-structured", max_json_line_bytes=max_bytes)
    try:
        with pytest.raises(CodexProtocolError, match="256"):
            await client.request(
                "oversized-line", {"lineBytes": max_bytes + 1}, timeout_seconds=1
            )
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
        for line in Path("tests/fixtures/codex_app_server/image-turn.jsonl").read_text().splitlines()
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
