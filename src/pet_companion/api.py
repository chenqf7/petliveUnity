from contextlib import asynccontextmanager
from datetime import UTC
from typing import Annotated, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from pet_companion.behavior.codex_model import CodexIntentModel
from pet_companion.behavior.context import MemoryRecord, build_context
from pet_companion.behavior.director import Director
from pet_companion.codex import RuntimeFactory, RuntimeState
from pet_companion.codex.runtime import create_codex_runtime
from pet_companion.contracts import validate_action_plan
from pet_companion.settings import Settings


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


def create_app(runtime_factory: RuntimeFactory = create_codex_runtime) -> FastAPI:
    settings = Settings()
    runtime = runtime_factory(settings)
    director = Director(
        CodexIntentModel(
            runtime,
            model=settings.codex_behavior_model or None,
            timeout_seconds=settings.codex_director_timeout_seconds,
        )
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runtime.start()
        try:
            yield
        finally:
            await runtime.close()

    application = FastAPI(
        title="Pet Companion Risk Slice",
        lifespan=lifespan,
    )

    @application.exception_handler(RequestValidationError)
    async def request_validation_error(
        _request: Request,
        error: RequestValidationError,
    ) -> JSONResponse:
        detail = [
            {key: item[key] for key in ("type", "loc", "msg") if key in item}
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": detail})

    @application.get("/health")
    def health() -> dict[str, object]:
        runtime_health = runtime.health()
        initialized_at = runtime_health.initialized_at
        initialized_at_text = (
            initialized_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
            if initialized_at is not None
            else None
        )
        return {
            "status": (
                "ok" if runtime_health.state is RuntimeState.READY else "degraded"
            ),
            "runtime_state": runtime_health.state.value,
            "process_alive": runtime_health.process_alive,
            "authenticated": runtime_health.authenticated,
            "image_generation": runtime_health.image_generation,
            "imagegen_skill_ready": runtime_health.imagegen_skill_ready,
            "cli_version": runtime_health.cli_version,
            "app_server_version": runtime_health.app_server_version,
            "max_concurrent_turns": runtime_health.max_concurrent_turns,
            "initialized_at": initialized_at_text,
            "last_error": runtime_health.last_error,
            "start_count": runtime_health.start_count,
            "retire_count": runtime_health.retire_count,
            "hint": (
                None
                if runtime_health.state is RuntimeState.READY
                else "Run `codex login status`, then restart PetLive."
            ),
        }

    @application.post("/v1/direct", response_model=DirectResponse)
    async def direct(request: DirectRequest) -> DirectResponse:
        records = [MemoryRecord(**item.model_dump()) for item in request.memories]
        context = build_context(request.user_input, records)
        result = await director.direct(context, set(request.available_props))
        validate_action_plan(result.plan)
        return DirectResponse(
            plan=result.plan,
            degraded=result.degraded,
            context=context,
        )

    return application


app = create_app()
