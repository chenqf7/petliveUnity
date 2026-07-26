from dataclasses import asdict, dataclass
from typing import Literal


@dataclass(frozen=True)
class MemoryRecord:
    id: str
    status: Literal["observation", "candidate", "confirmed"]
    source_kind: Literal["user", "video", "interaction", "simulation"]
    confidence: float


def build_context(
    user_input: str,
    memories: list[MemoryRecord],
    max_memories: int = 5,
) -> dict[str, object]:
    eligible = [record for record in memories if record.source_kind != "simulation"]
    eligible.sort(
        key=lambda record: (record.status == "confirmed", record.confidence),
        reverse=True,
    )
    return {
        "user_input": user_input,
        "memories": [asdict(record) for record in eligible[:max_memories]],
    }
