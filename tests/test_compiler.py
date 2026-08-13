from pet_companion.behavior.compiler import compile_intent
from pet_companion.contracts import load_fixture, validate_action_plan


def test_approach_and_settle_compiles_to_bed_sequence() -> None:
    plan = compile_intent(
        load_fixture("behavior-intent.valid.json"), available_props={"favorite_bed"}
    )

    validate_action_plan(plan)
    assert plan["steps"] == [
        {"action": "look_at", "duration_ms": 800},
        {"action": "walk_to", "speed": 0.58, "target": "favorite_bed"},
        {"action": "enter_bed", "variant": "open"},
        {"action": "turn_in_bed", "loops": 1},
        {"action": "settle", "tail_speed": 0.22},
    ]


def test_missing_bed_degrades_to_observe() -> None:
    plan = compile_intent(load_fixture("behavior-intent.valid.json"), available_props=set())

    validate_action_plan(plan)
    assert plan["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]


def test_user_target_with_bed_id_degrades_to_observe() -> None:
    intent = load_fixture("behavior-intent.valid.json")
    intent["target"]["kind"] = "user"

    plan = compile_intent(intent, available_props={"favorite_bed"})

    validate_action_plan(plan)
    assert plan["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]


def test_available_non_bed_prop_degrades_to_observe() -> None:
    intent = load_fixture("behavior-intent.valid.json")
    intent["target"] = {"kind": "prop", "id": "toy_ball"}

    plan = compile_intent(intent, available_props={"toy_ball"})

    validate_action_plan(plan)
    assert plan["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]
