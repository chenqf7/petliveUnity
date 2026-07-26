from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    google_api_key: SecretStr = SecretStr("")
    identity_model: str = "gemini-3.1-flash-image"
    director_model: str = "gemini-2.5-flash"
    director_timeout_seconds: float = 2.5

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
