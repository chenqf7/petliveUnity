from dataclasses import dataclass
from typing import Any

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


@dataclass(frozen=True)
class CompletedTurn:
    thread_id: str
    turn_id: str
    completed_items: tuple[JsonObject, ...]
