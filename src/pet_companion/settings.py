from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    codex_command: str = "codex"
    codex_behavior_model: str = ""
    codex_startup_timeout_seconds: float = Field(
        default=10.0, gt=0, le=10.0, allow_inf_nan=False
    )
    codex_director_timeout_seconds: float = Field(
        default=30.0, gt=0, le=30.0, allow_inf_nan=False
    )
    codex_image_timeout_seconds: float = Field(
        default=300.0, gt=0, le=300.0, allow_inf_nan=False
    )
    codex_max_concurrent_turns: int = Field(default=2, ge=1, le=2)

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
