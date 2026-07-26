import asyncio

import pytest

from pet_companion.behavior.director import Director, DirectorResult


class FakeModel:
    def __init__(
        self,
        payload: dict[str, object] | None = None,
        error: Exception | None = None,
        delay_seconds: float = 0.0,
    ):
        self.payload = payload
        self.error = error
        self.delay_seconds = delay_seconds

    async def generate_intent(self, context: dict[str, object]) -> dict[str, object]:
        await asyncio.sleep(self.delay_seconds)
        if self.error is not None:
            raise self.error
        assert self.payload is not None
        return self.payload


@pytest.mark.asyncio
async def test_invalid_model_output_degrades_to_safe_plan() -> None:
    director = Director(FakeModel(payload={"intent": "run_code"}))

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert isinstance(result, DirectorResult)
    assert result.degraded is True
    assert result.plan["steps"][0]["action"] == "idle_observe"


@pytest.mark.asyncio
async def test_model_timeout_degrades_to_safe_plan() -> None:
    director = Director(
        FakeModel(payload={"unused": True}, delay_seconds=0.02),
        timeout_seconds=0.001,
    )

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert result.degraded is True
    assert result.reason == "model_error"
