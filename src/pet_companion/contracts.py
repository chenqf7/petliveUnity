import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"


@lru_cache(maxsize=2)
def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((CONTRACTS / name).read_text())
    return Draft202012Validator(schema)


def validate_behavior_intent(value: dict[str, Any]) -> None:
    _validator("behavior-intent.schema.json").validate(value)


def validate_action_plan(value: dict[str, Any]) -> None:
    _validator("action-plan.schema.json").validate(value)


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((CONTRACTS / "fixtures" / name).read_text())
