from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./data/auth.db"
    secret_key: str | None = None
    secret_file: str = "./data/.secret"
    internal_secret: str = "dev-internal-secret"
    session_days: int = 7
    allow_signup: bool = True
    comparison_service_url: str = ""
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:8080"]
    log_level: str = "INFO"


settings = Settings()
