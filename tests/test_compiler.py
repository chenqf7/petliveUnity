from pet_companion.behavior.compiler import compile_intent
from pet_companion.contracts import load_fixture, validate_action_plan


def test_approach_and_settle_compiles_to_bed_sequence() -> None:
    plan = compile_intent(load_fixture("behavior-intent.valid.json"), available_props={"favorite_bed"})

    validate_action_plan(plan)
    assert [step["action"] for step in plan["steps"]] == [
        "look_at",
        "walk_to",
        "enter_bed",
        "turn_in_bed",
        "settle",
    ]


def test_missing_bed_degrades_to_observe() -> None:
    plan = compile_intent(load_fixture("behavior-intent.valid.json"), available_props=set())

    assert plan["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]
