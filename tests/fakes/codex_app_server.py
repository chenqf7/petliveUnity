"""Deterministic JSONL fake for Codex app-server transport tests."""

import argparse
import json
import signal
import sys
import time
from pathlib import Path
from typing import Any

SCENARIOS = (
    "healthy-structured",
    "healthy-image",
    "response-out-of-order",
    "events-before-turn-response",
    "mismatched-turn",
    "stdout-eof",
    "malformed-jsonl",
    "hang-thread-start",
    "hang-turn-start",
    "hang-turn",
    "ignore-interrupt",
    "crash-after-turn-start",
    "forbidden-tool",
    "failed-turn",
    "multiple-images",
    "server-request-nested",
    "server-request-slow",
    "server-request-error",
    "server-request-hang",
    "server-request-policy",
    "fixture-structured",
    "fixture-image",
)


def _emit(message: object) -> None:
    sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _capture(path: Path | None, message: dict[str, Any]) -> None:
    if path is None:
        return
    record = {"method": message.get("method")}
    if "id" in message:
        record["id"] = message["id"]
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, separators=(",", ":")) + "\n")


def _result(message: dict[str, Any], result: object | None = None) -> None:
    if "id" in message:
        _emit({"id": message["id"], "result": result if result is not None else {}})


def _turn_ids(message: dict[str, Any]) -> tuple[str, str]:
    params = message.get("params")
    if not isinstance(params, dict):
        return "thread-fixture", "turn-fixture"
    return str(params.get("threadId", "thread-fixture")), str(
        params.get("turnId", "turn-fixture")
    )


def _handle_healthy(message: dict[str, Any]) -> None:
    method = message.get("method")
    if method == "rpc/error" and "id" in message:
        _emit({"id": message["id"], "error": {"code": -32042, "message": "synthetic error"}})
        return
    if method == "rpc/bool-error" and "id" in message:
        _emit({"id": message["id"], "error": {"code": True, "message": "boolean code"}})
        return
    if method == "unknown-response":
        _emit({"id": 999_999, "result": {"ignored": True}})
    elif method == "boolean-id":
        _emit({"id": True, "result": {"wrong": True}})
    elif method == "stderr-tail":
        sys.stderr.buffer.write(b"x" * 40_000)
        sys.stderr.buffer.flush()
    elif method == "oversized-line":
        params = message.get("params", {})
        line_bytes = int(params["lineBytes"])
        prefix = b'{"method":"oversized","params":{"padding":"'
        suffix = b'"}}'
        sys.stdout.buffer.write(prefix + b"A" * (line_bytes - len(prefix) - len(suffix)) + suffix + b"\n")
        sys.stdout.buffer.flush()
        return
    _result(message, {"method": method, "params": message.get("params", {})})


def _handle_image(message: dict[str, Any]) -> None:
    if "id" not in message:
        return
    thread_id, turn_id = _turn_ids(message)
    _emit(
        {
            "method": "item/completed",
            "params": {
                "threadId": thread_id,
                "turnId": turn_id,
                "item": {
                    "id": "item-fixture-image",
                    "type": "imageGeneration",
                    "status": "completed",
                    "result": "A" * (1024 * 1024),
                    "savedPath": "/tmp/petlive-fixture/generated.png",
                },
            },
        }
    )
    _emit(
        {
            "method": "turn/completed",
            "params": {
                "threadId": thread_id,
                "turnId": turn_id,
                "turn": {"status": "completed"},
            },
        }
    )
    _result(message, {"turn": {"id": turn_id}})


def _handle_turn_scenario(scenario: str, message: dict[str, Any]) -> bool:
    method = message.get("method")
    if not isinstance(method, str):
        return True
    thread_id, turn_id = _turn_ids(message)
    event_thread = "thread-mismatch" if scenario == "mismatched-turn" else thread_id
    if scenario == "hang-thread-start" and method == "thread/start":
        return True
    if scenario == "hang-turn-start" and method == "turn/start":
        return True
    if scenario in {"hang-turn", "ignore-interrupt"}:
        return True
    if scenario == "crash-after-turn-start" and method == "turn/start":
        _result(message, {"turn": {"id": turn_id}})
        return False
    if scenario == "forbidden-tool" and method == "turn/start":
        _emit(
            {
                "method": "item/started",
                "params": {
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "item": {
                        "id": "item-forbidden-command",
                        "type": "commandExecution",
                        "status": "inProgress",
                    },
                },
            }
        )
        _result(message, {"turn": {"id": turn_id}})
        return True
    if scenario in {
        "events-before-turn-response",
        "mismatched-turn",
        "failed-turn",
        "multiple-images",
    }:
        _emit(
            {
                "method": "turn/started",
                "params": {
                    "threadId": event_thread,
                    "turn": {"id": turn_id, "status": "inProgress", "items": []},
                },
            }
        )
        image_count = 2 if scenario == "multiple-images" else 1
        for index in range(image_count):
            item = {
                "id": f"item-fixture-image-{index}",
                "type": "imageGeneration",
                "status": "completed",
                "result": "QUFBQQ==",
                "savedPath": f"/tmp/petlive-fixture/{index}.png",
            }
            _emit(
                {
                    "method": "item/started",
                    "params": {
                        "threadId": event_thread,
                        "turnId": turn_id,
                        "item": {
                            "id": item["id"],
                            "type": item["type"],
                            "status": "inProgress",
                        },
                    },
                }
            )
            _emit(
                {
                    "method": "item/completed",
                    "params": {
                        "threadId": event_thread,
                        "turnId": turn_id,
                        "item": item,
                    },
                }
            )
        completion = {"status": "failed" if scenario == "failed-turn" else "completed"}
        if scenario == "failed-turn":
            completion["error"] = "synthetic failure"
        _emit(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": event_thread,
                    "turnId": turn_id,
                    "turn": completion,
                },
            }
        )
    _result(message, {"turn": {"id": turn_id}})
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=SCENARIOS, required=True)
    parser.add_argument("--capture", type=Path)
    args = parser.parse_args()
    pending: list[dict[str, Any]] = []
    trigger_id: int | None = None
    fixture_messages: list[dict[str, Any]] | None = None

    if args.scenario.startswith("fixture-"):
        fixture_name = args.scenario.removeprefix("fixture-") + "-turn.jsonl"
        fixture_path = Path(__file__).parents[1] / "fixtures" / "codex_app_server" / fixture_name
        fixture_messages = [
            json.loads(line) for line in fixture_path.read_text(encoding="utf-8").splitlines()
        ]

    if args.scenario == "ignore-interrupt":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)

    for raw_line in sys.stdin.buffer:
        message = json.loads(raw_line)
        _capture(args.capture, message)

        if fixture_messages is not None:
            if message.get("method") == "thread/start":
                _emit(fixture_messages[1])
            elif message.get("method") == "turn/start":
                for fixture_message in fixture_messages[3:]:
                    _emit(fixture_message)
            continue

        if args.scenario.startswith("server-request-"):
            method = message.get("method")
            if method == "trigger":
                trigger_id = message["id"]
                if args.scenario == "server-request-policy":
                    params = message.get("params", {})
                    request_method = params.get(
                        "requestMethod", "item/commandExecution/requestApproval"
                    )
                    _emit(
                        {
                            "id": 70_000,
                            "method": request_method,
                            "params": {
                                "threadId": params.get("threadId"),
                                "turnId": params.get("turnId"),
                                "itemId": "item-policy",
                            },
                        }
                    )
                    continue
                request_method = {
                    "server-request-nested": "policy/nested",
                    "server-request-slow": "policy/slow",
                    "server-request-error": "policy/error",
                    "server-request-hang": "policy/hang",
                }[args.scenario]
                _emit({"id": 70_000, "method": request_method, "params": {}})
                if args.scenario in {"server-request-slow", "server-request-hang"}:
                    _emit({"id": trigger_id, "result": {"triggered": True}})
            elif args.scenario == "server-request-nested" and method == "nested/echo":
                _result(message, {"nested": True})
            elif method is None and message.get("id") == 70_000 and trigger_id is not None:
                if args.scenario == "server-request-nested":
                    _emit({"id": trigger_id, "result": {"handlerResult": message.get("result")}})
                elif args.scenario in {"server-request-error", "server-request-policy"}:
                    _emit({"id": trigger_id, "result": {"handlerResponse": message}})
            continue

        if args.scenario == "ignore-interrupt" and message.get("method") == "trigger-handler":
            _emit({"id": 70_000, "method": "policy/hang", "params": {}})
            continue

        if args.scenario == "stdout-eof":
            return 0
        if args.scenario == "malformed-jsonl":
            for malformed in (b"not-json\n", b"{]\n", b"null trailing\n"):
                sys.stdout.buffer.write(malformed)
                sys.stdout.buffer.flush()
            continue
        if args.scenario == "response-out-of-order":
            if "id" in message:
                pending.append(message)
            if len(pending) == 2:
                for request in reversed(pending):
                    _result(request, {"sequence": request.get("params", {}).get("sequence")})
                pending.clear()
            continue
        if args.scenario == "healthy-structured":
            _handle_healthy(message)
            continue
        if args.scenario == "healthy-image":
            _handle_image(message)
            continue
        if not _handle_turn_scenario(args.scenario, message):
            return 23

    if args.scenario in {"hang-thread-start", "hang-turn-start", "hang-turn", "ignore-interrupt"}:
        time.sleep(60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
