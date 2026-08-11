from dataclasses import dataclass
from typing import Any, Protocol

from jsonschema import ValidationError

from pet_companion.behavior.compiler import compile_intent
from pet_companion.contracts import validate_action_plan, validate_behavior_intent


class IntentModelError(Exception):
    pass


class IntentModel(Protocol):
    async def generate_intent(
        self,
        context: dict[str, object],
        available_props: set[str],
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class DirectorResult:
    plan: dict[str, Any]
    degraded: bool
    reason: str


def _fallback_intent() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "intent_id": "fallback_observe",
        "intent": "observe",
        "emotion": "calm",
        "intensity": 0.2,
        "target": {"kind": "none", "id": ""},
        "reason_refs": [],
        "caption_mode": "off",
    }


def _validate_intent_scope(
    intent: dict[str, Any],
    context: dict[str, object],
    available_props: set[str],
) -> None:
    memories = context["memories"]
    if not isinstance(memories, list):
        raise TypeError("context memories must be a list")
    confirmed_ids = {
        memory["id"]
        for memory in memories
        if isinstance(memory, dict)
        and memory.get("status") == "confirmed"
        and memory.get("source_kind") != "simulation"
        and isinstance(memory.get("id"), str)
    }
    if not set(intent["reason_refs"]).issubset(confirmed_ids):
        raise IntentModelError("behavior intent cited an unavailable memory")

    target = intent["target"]
    target_kind = target["kind"]
    target_id = target["id"]
    if target_kind == "prop" and target_id not in available_props:
        raise IntentModelError("behavior intent selected an unavailable prop")
    if target_kind in {"none", "user"} and target_id:
        raise IntentModelError("behavior intent selected an invalid target ID")
    if target_kind == "location":
        raise IntentModelError("behavior intent selected an unavailable location")


class Director:
    def __init__(self, model: IntentModel):
        self._model = model

    async def direct(
        self,
        context: dict[str, object],
        available_props: set[str],
    ) -> DirectorResult:
        try:
            intent = await self._model.generate_intent(context, available_props)
            validate_behavior_intent(intent)
            _validate_intent_scope(intent, context, available_props)
            plan = compile_intent(intent, available_props)
            validate_action_plan(plan)
            return DirectorResult(plan=plan, degraded=False, reason="model")
        except (ValidationError, IntentModelError):
            plan = compile_intent(_fallback_intent(), available_props)
            return DirectorResult(plan=plan, degraded=True, reason="model_error")
