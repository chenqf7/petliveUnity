import math

import pytest
from pydantic import ValidationError

from pet_companion.settings import Settings


@pytest.fixture(autouse=True)
def clear_codex_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "CODEX_COMMAND",
        "CODEX_BEHAVIOR_MODEL",
        "CODEX_STARTUP_TIMEOUT_SECONDS",
        "CODEX_DIRECTOR_TIMEOUT_SECONDS",
        "CODEX_IMAGE_TIMEOUT_SECONDS",
        "CODEX_MAX_CONCURRENT_TURNS",
        ("GOOGLE_" "API_KEY"),
    ):
        monkeypatch.delenv(key, raising=False)


def test_codex_settings_defaults() -> None:
    settings = Settings(_env_file=None)

    assert settings.codex_command == "codex"
    assert settings.codex_behavior_model == ""
    assert settings.codex_startup_timeout_seconds == 10.0
    assert settings.codex_director_timeout_seconds == 30.0
    assert settings.codex_image_timeout_seconds == 300.0
    assert settings.codex_max_concurrent_turns == 2


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("codex_startup_timeout_seconds", 0),
        ("codex_startup_timeout_seconds", -1),
        ("codex_startup_timeout_seconds", math.nan),
        ("codex_startup_timeout_seconds", math.inf),
        ("codex_startup_timeout_seconds", -math.inf),
        ("codex_director_timeout_seconds", 0),
        ("codex_director_timeout_seconds", -1),
        ("codex_director_timeout_seconds", math.nan),
        ("codex_director_timeout_seconds", math.inf),
        ("codex_director_timeout_seconds", -math.inf),
        ("codex_image_timeout_seconds", 0),
        ("codex_image_timeout_seconds", -1),
        ("codex_image_timeout_seconds", math.nan),
        ("codex_image_timeout_seconds", math.inf),
        ("codex_image_timeout_seconds", -math.inf),
    ],
)
def test_codex_timeouts_reject_non_positive_and_non_finite_values(
    field: str, value: float,
) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("codex_startup_timeout_seconds", 10.1),
        ("codex_director_timeout_seconds", 30.1),
        ("codex_image_timeout_seconds", 300.1),
    ],
)
def test_codex_timeouts_reject_values_above_their_limits(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


@pytest.mark.parametrize("value", [1, 2])
def test_codex_max_concurrent_turns_accepts_one_or_two(value: int) -> None:
    assert Settings(_env_file=None, codex_max_concurrent_turns=value).codex_max_concurrent_turns == value


@pytest.mark.parametrize("value", [0, 3])
def test_codex_max_concurrent_turns_rejects_outside_one_or_two(value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, codex_max_concurrent_turns=value)


def test_legacy_google_api_key_environment_variable_is_ignored_and_not_exposed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy_key = "GOOGLE_" "API_KEY"
    monkeypatch.setenv(legacy_key, "legacy-key")

    settings = Settings(_env_file=None)

    assert not hasattr(settings, legacy_key.lower())
    assert legacy_key.lower() not in settings.model_dump()
