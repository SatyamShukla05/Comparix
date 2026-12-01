from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    redis_url: str = "redis://localhost:6379/0"
    comparison_service_url: str = "http://comparison-service:8003"
    internal_secret: str = "dev-internal-secret"
    storage_dir: str = "./data/storage"
    s3_bucket: str | None = None
    s3_endpoint: str | None = None
    s3_region: str = "us-east-1"
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    log_level: str = "INFO"


settings = Settings()
