import asyncio
import json
from dataclasses import dataclass
from typing import Any, Protocol

from google import genai
from google.genai import types
from jsonschema import ValidationError

from pet_companion.behavior.compiler import compile_intent
from pet_companion.contracts import decode_json_object, load_contract_schema


class IntentModelError(Exception):
    pass


class IntentModel(Protocol):
    async def generate_intent(self, context: dict[str, object]) -> dict[str, Any]:
        raise NotImplementedError


class GeminiIntentModel:
    def __init__(self, api_key: str, model: str):
        if not api_key:
            raise ValueError("GOOGLE_API_KEY is required for live behavior direction")
        self._client = genai.Client(api_key=api_key)
        self._model = model
        self._schema = load_contract_schema("behavior-intent.schema.json")

    async def generate_intent(self, context: dict[str, object]) -> dict[str, Any]:
        prompt = (
            "You are a cat behavior director. Return one JSON object matching the supplied schema. "
            "Use only enum values from the schema. Never emit code, URLs, animation names, or "
            "claims unsupported by reason_refs. Context: " + json.dumps(context, ensure_ascii=False)
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=self._model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_json_schema=self._schema,
                ),
            )
        except Exception as error:
            raise IntentModelError("behavior provider request failed") from error
        if not response.text:
            raise IntentModelError("behavior provider returned invalid JSON")
        try:
            return decode_json_object(response.text)
        except (TypeError, ValueError) as error:
            raise IntentModelError("behavior provider returned invalid JSON") from error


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


class Director:
    def __init__(self, model: IntentModel, timeout_seconds: float = 2.5):
        self._model = model
        self._timeout_seconds = timeout_seconds

    async def direct(
        self,
        context: dict[str, object],
        available_props: set[str],
    ) -> DirectorResult:
        try:
            intent = await asyncio.wait_for(
                self._model.generate_intent(context),
                timeout=self._timeout_seconds,
            )
            plan = compile_intent(intent, available_props)
            return DirectorResult(plan=plan, degraded=False, reason="model")
        except (ValidationError, TimeoutError, IntentModelError):
            plan = compile_intent(_fallback_intent(), available_props)
            return DirectorResult(plan=plan, degraded=True, reason="model_error")
