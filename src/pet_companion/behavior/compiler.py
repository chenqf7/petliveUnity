from collections.abc import Set as AbstractSet
from typing import Any
from uuid import uuid4

from pet_companion.contracts import validate_action_plan, validate_behavior_intent


def _idle_plan() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "plan_id": f"plan_{uuid4().hex}",
        "source": "interactive",
        "steps": [{"action": "idle_observe", "duration_ms": 1200}],
        "interrupt_policy": "at_safe_transition",
        "fallback_action": "idle_observe",
    }


def compile_intent(intent: dict[str, Any], available_props: AbstractSet[str]) -> dict[str, Any]:
    validate_behavior_intent(intent)
    target_id = intent["target"]["id"]

    if (
        intent["intent"] == "approach_and_settle"
        and intent["target"]["kind"] == "prop"
        and target_id == "favorite_bed"
        and "favorite_bed" in available_props
    ):
        plan = {
            "schema_version": "1.0",
            "plan_id": f"plan_{uuid4().hex}",
            "source": "interactive",
            "steps": [
                {"action": "look_at", "duration_ms": 800},
                {"action": "walk_to", "speed": 0.58, "target": target_id},
                {"action": "enter_bed", "variant": "open"},
                {"action": "turn_in_bed", "loops": 1},
                {"action": "settle", "tail_speed": 0.22},
            ],
            "interrupt_policy": "at_safe_transition",
            "fallback_action": "idle_observe",
        }
    else:
        plan = _idle_plan()

    validate_action_plan(plan)
    return plan
