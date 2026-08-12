"""Deterministic JSONL fake for Codex app-server transport tests."""

import argparse
import json
import signal
import sys
import time
from pathlib import Path
from typing import Any

SCENARIOS = (
    "healthy-lifecycle",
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
    "runtime-forbidden-tool",
    "runtime-malformed-turn-result",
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
    return str(params.get("threadId", "thread-fixture")), str(params.get("turnId", "turn-fixture"))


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
        sys.stdout.buffer.write(
            prefix + b"A" * (line_bytes - len(prefix) - len(suffix)) + suffix + b"\n"
        )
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
                "turn": {"id": turn_id, "items": [], "status": "completed"},
            },
        }
    )
    _result(message, {"turn": {"id": turn_id}})


def _handle_lifecycle(message: dict[str, Any]) -> None:
    method = message.get("method")
    if method == "initialize":
        _result(
            message,
            {"userAgent": "Codex Desktop/0.146.0 (Mac OS 15.5; arm64) desktop/1.0"},
        )
    elif method == "account/read":
        _result(message, {"account": {}, "requiresOpenaiAuth": True})
    elif method == "modelProvider/capabilities/read":
        _result(
            message,
            {"imageGeneration": True, "namespaceTools": False, "webSearch": True},
        )
    elif method == "skills/list":
        params = message.get("params")
        cwds = params.get("cwds") if isinstance(params, dict) else None
        data = []
        if isinstance(cwds, list):
            for cwd in cwds:
                if not isinstance(cwd, str):
                    continue
                data.append(
                    {
                        "cwd": cwd,
                        "errors": [],
                        "skills": [
                            {
                                "name": "imagegen",
                                "path": str(
                                    Path(cwd) / ".codex" / "skills" / "imagegen" / "SKILL.md"
                                ),
                                "enabled": True,
                            }
                        ],
                    }
                )
        _result(message, {"data": data})


def _handle_turn_scenario(scenario: str, message: dict[str, Any]) -> bool:
    method = message.get("method")
    if not isinstance(method, str):
        return True
    thread_id, turn_id = _turn_ids(message)
    event_thread = "thread-mismatch" if scenario == "mismatched-turn" else thread_id
    if method == "thread/start":
        if scenario == "hang-thread-start":
            return True
        _result(message, {"thread": {"id": "thread-fixture"}})
        return True
    if method == "turn/interrupt":
        if scenario != "ignore-interrupt":
            _result(message, {})
        return True
    if method != "turn/start":
        return True
    if scenario == "hang-turn-start":
        return True
    if scenario == "hang-turn":
        params = message.get("params")
        if not isinstance(params, dict) or "threadId" not in params:
            return True
        _result(message, {"turn": {"id": turn_id}})
        return True
    if scenario == "ignore-interrupt":
        _result(message, {"turn": {"id": turn_id}})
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
        completion = {
            "id": turn_id,
            "items": [],
            "status": "failed" if scenario == "failed-turn" else "completed",
        }
        if scenario == "failed-turn":
            completion["error"] = "synthetic failure"
        _emit(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": event_thread,
                    "turn": completion,
                },
            }
        )
    _result(message, {"turn": {"id": turn_id}})
    return True


def main() -> int:
    cli_args = sys.argv[1:]
    if cli_args == ["--version"]:
        sys.stdout.write("codex-cli 0.146.0\n")
        return 0
    if cli_args == ["app-server", "--listen", "stdio://"]:
        scenario = "healthy-lifecycle"
        capture = None
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument("--scenario", choices=SCENARIOS, required=True)
        parser.add_argument("--capture", type=Path)
        args = parser.parse_args()
        scenario = args.scenario
        capture = args.capture
    pending: list[dict[str, Any]] = []
    trigger_id: int | None = None
    fixture_messages: list[dict[str, Any]] | None = None

    if scenario.startswith("fixture-"):
        fixture_name = scenario.removeprefix("fixture-") + "-turn.jsonl"
        fixture_path = Path(__file__).parents[1] / "fixtures" / "codex_app_server" / fixture_name
        fixture_messages = [
            json.loads(line) for line in fixture_path.read_text(encoding="utf-8").splitlines()
        ]

    if scenario == "ignore-interrupt":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)

    for raw_line in sys.stdin.buffer:
        message = json.loads(raw_line)
        _capture(capture, message)

        if fixture_messages is not None:
            if message.get("method") == "thread/start":
                _emit(fixture_messages[1])
            elif message.get("method") == "turn/start":
                for fixture_message in fixture_messages[3:]:
                    _emit(fixture_message)
            continue

        if scenario.startswith("server-request-"):
            method = message.get("method")
            if method == "trigger":
                trigger_id = message["id"]
                if scenario == "server-request-policy":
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
                }[scenario]
                _emit({"id": 70_000, "method": request_method, "params": {}})
                if scenario in {"server-request-slow", "server-request-hang"}:
                    _emit({"id": trigger_id, "result": {"triggered": True}})
            elif scenario == "server-request-nested" and method == "nested/echo":
                _result(message, {"nested": True})
            elif method is None and message.get("id") == 70_000 and trigger_id is not None:
                if scenario == "server-request-nested":
                    _emit({"id": trigger_id, "result": {"handlerResult": message.get("result")}})
                elif scenario in {"server-request-error", "server-request-policy"}:
                    _emit({"id": trigger_id, "result": {"handlerResponse": message}})
            continue

        if scenario == "ignore-interrupt" and message.get("method") == "trigger-handler":
            _emit({"id": 70_000, "method": "policy/hang", "params": {}})
            continue

        if scenario == "stdout-eof":
            return 0
        if scenario == "malformed-jsonl":
            for malformed in (b"not-json\n", b"{]\n", b"null trailing\n"):
                sys.stdout.buffer.write(malformed)
                sys.stdout.buffer.flush()
            continue
        if scenario == "response-out-of-order":
            if "id" in message:
                pending.append(message)
            if len(pending) == 2:
                for request in reversed(pending):
                    _result(request, {"sequence": request.get("params", {}).get("sequence")})
                pending.clear()
            continue
        if scenario == "healthy-lifecycle":
            _handle_lifecycle(message)
            continue
        if scenario == "runtime-forbidden-tool":
            if message.get("method") in {
                "initialize",
                "account/read",
                "modelProvider/capabilities/read",
                "skills/list",
            }:
                _handle_lifecycle(message)
            elif not _handle_turn_scenario("forbidden-tool", message):
                return 23
            continue
        if scenario == "runtime-malformed-turn-result":
            method = message.get("method")
            if method in {
                "initialize",
                "account/read",
                "modelProvider/capabilities/read",
                "skills/list",
            }:
                _handle_lifecycle(message)
            elif method == "turn/start" and "id" in message:
                _emit({"id": message["id"], "result": []})
            elif not _handle_turn_scenario("hang-turn", message):
                return 23
            continue
        if scenario == "healthy-structured":
            _handle_healthy(message)
            continue
        if scenario == "healthy-image":
            _handle_image(message)
            continue
        if not _handle_turn_scenario(scenario, message):
            return 23

    if scenario in {"hang-thread-start", "hang-turn-start", "hang-turn", "ignore-interrupt"}:
        time.sleep(60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
