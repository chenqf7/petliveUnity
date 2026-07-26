import asyncio

from pet_companion.behavior.director import Director, GeminiIntentModel
from pet_companion.contracts import validate_action_plan
from pet_companion.settings import Settings


async def main() -> None:
    settings = Settings()
    director = Director(
        GeminiIntentModel(
            settings.google_api_key.get_secret_value(),
            settings.director_model,
        ),
        timeout_seconds=settings.director_timeout_seconds,
    )
    context = {
        "user_input": "去你最喜欢的窝里休息吧",
        "memories": [
            {
                "id": "habit:observe_first",
                "status": "confirmed",
                "source_kind": "user",
                "confidence": 1.0,
            }
        ],
    }
    degraded = 0
    for _ in range(20):
        result = await director.direct(context, {"favorite_bed"})
        validate_action_plan(result.plan)
        degraded += int(result.degraded)
    print(f"runs=20 degraded={degraded}")
    raise SystemExit(0 if degraded <= 2 else 1)


if __name__ == "__main__":
    asyncio.run(main())
