import json
from pathlib import Path

import pytest
from jsonschema import ValidationError

from pet_companion.contracts import load_fixture, validate_action_plan, validate_behavior_intent


def test_valid_fixtures_match_contracts() -> None:
    validate_behavior_intent(load_fixture("behavior-intent.valid.json"))
    validate_action_plan(load_fixture("action-plan.valid.json"))


def test_invalid_action_plan_is_rejected() -> None:
    with pytest.raises(ValidationError):
        validate_action_plan(load_fixture("action-plan.invalid.json"))


def test_fixture_files_are_json() -> None:
    for path in Path("contracts/fixtures").glob("*.json"):
        assert isinstance(json.loads(path.read_text()), dict)
