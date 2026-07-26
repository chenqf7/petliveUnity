import json
from functools import lru_cache
from importlib import resources
from math import isfinite
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"


def _contract_text(*parts: str) -> str:
    if CONTRACTS.is_dir():
        return CONTRACTS.joinpath(*parts).read_text(encoding="utf-8")
    resource = resources.files("pet_companion").joinpath("_contracts", *parts)
    return resource.read_text(encoding="utf-8")


def _reject_non_finite_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number is not permitted: {value}")


def _ensure_finite(value: Any) -> None:
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("non-finite number is not permitted")
    if isinstance(value, dict):
        for key, nested in value.items():
            _ensure_finite(key)
            _ensure_finite(nested)
    elif isinstance(value, list):
        for nested in value:
            _ensure_finite(nested)


def _decode_json_object(text: str) -> dict[str, Any]:
    value = json.loads(text, parse_constant=_reject_non_finite_constant)
    if not isinstance(value, dict):
        raise TypeError("JSON root must be an object")
    _ensure_finite(value)
    return value


@lru_cache(maxsize=2)
def _validator(name: str) -> Draft202012Validator:
    schema = _decode_json_object(_contract_text(name))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate_behavior_intent(value: dict[str, Any]) -> None:
    try:
        _ensure_finite(value)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    _validator("behavior-intent.schema.json").validate(value)


def validate_action_plan(value: dict[str, Any]) -> None:
    try:
        _ensure_finite(value)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    _validator("action-plan.schema.json").validate(value)


def load_fixture(name: str) -> dict[str, Any]:
    if not name or Path(name).name != name or name in {".", ".."}:
        raise ValueError("fixture name must be a basename")
    return _decode_json_object(_contract_text("fixtures", name))
