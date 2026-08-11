import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from pet_companion.settings import Settings


def test_settings_model_config_uses_dotenv_and_ignores_extra_values() -> None:
    relevant_config = {key: Settings.model_config[key] for key in ("env_file", "extra")}

    assert relevant_config == {"env_file": ".env", "extra": "ignore"}


def test_env_example_contains_only_the_required_codex_settings() -> None:
    env_example = Path(__file__).parents[1] / ".env.example"

    assert env_example.read_text().splitlines() == [
        "CODEX_COMMAND=codex",
        "CODEX_BEHAVIOR_MODEL=",
        "CODEX_STARTUP_TIMEOUT_SECONDS=10",
        "CODEX_DIRECTOR_TIMEOUT_SECONDS=30",
        "CODEX_IMAGE_TIMEOUT_SECONDS=300",
        "CODEX_MAX_CONCURRENT_TURNS=2",
    ]


@pytest.fixture(autouse=True)
def clear_codex_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "CODEX_COMMAND",
        "CODEX_BEHAVIOR_MODEL",
        "CODEX_STARTUP_TIMEOUT_SECONDS",
        "CODEX_DIRECTOR_TIMEOUT_SECONDS",
        "CODEX_IMAGE_TIMEOUT_SECONDS",
        "CODEX_MAX_CONCURRENT_TURNS",
        "GOOGLE" + "_API_KEY",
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
    field: str,
    value: float,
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
    assert (
        Settings(_env_file=None, codex_max_concurrent_turns=value).codex_max_concurrent_turns
        == value
    )


@pytest.mark.parametrize("value", [0, 3])
def test_codex_max_concurrent_turns_rejects_outside_one_or_two(value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, codex_max_concurrent_turns=value)


def test_legacy_google_api_key_environment_variable_is_ignored_and_not_exposed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy_key = "GOOGLE" + "_API_KEY"
    monkeypatch.setenv(legacy_key, "legacy-key")

    settings = Settings(_env_file=None)

    assert not hasattr(settings, legacy_key.lower())
    assert legacy_key.lower() not in settings.model_dump()
