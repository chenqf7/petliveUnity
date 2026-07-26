from typing import Annotated, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from pet_companion.behavior.compiler import compile_intent
from pet_companion.behavior.context import MemoryRecord, build_context
from pet_companion.contracts import validate_action_plan

app = FastAPI(title="Pet Companion Risk Slice")


@app.exception_handler(RequestValidationError)
async def request_validation_error(
    _request: Request,
    error: RequestValidationError,
) -> JSONResponse:
    detail = [
        {key: item[key] for key in ("type", "loc", "msg") if key in item} for item in error.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": detail})


class MemoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=120)
    status: Literal["observation", "candidate", "confirmed"]
    source_kind: Literal["user", "video", "interaction", "simulation"]
    confidence: float = Field(
        strict=True,
        allow_inf_nan=False,
        ge=0.0,
        le=1.0,
    )


PropId = Annotated[str, Field(min_length=1, max_length=80)]


class DirectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_input: str = Field(min_length=1, max_length=500)
    available_props: list[PropId] = Field(default_factory=list, max_length=8)
    memories: list[MemoryInput] = Field(default_factory=list, max_length=50)


class DirectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: dict[str, object]
    degraded: bool
    context: dict[str, object]


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/direct", response_model=DirectResponse)
def direct(request: DirectRequest) -> DirectResponse:
    records = [MemoryRecord(**item.model_dump()) for item in request.memories]
    context = build_context(request.user_input, records)
    confirmed_ids = {item["id"] for item in context["memories"] if item["status"] == "confirmed"}
    intent = {
        "schema_version": "1.0",
        "intent_id": "prototype_director",
        "intent": ("approach_and_settle" if "habit:observe_first" in confirmed_ids else "observe"),
        "emotion": "cautious_affection",
        "intensity": 0.64,
        "target": {"kind": "prop", "id": "favorite_bed"},
        "reason_refs": sorted(confirmed_ids),
        "caption_mode": "optional",
    }
    plan = compile_intent(intent, set(request.available_props))
    validate_action_plan(plan)
    return DirectResponse(plan=plan, degraded=False, context=context)
