from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./data/comparisons.db"
    redis_url: str = "redis://localhost:6379/0"
    use_celery: bool = False
    storage_dir: str = "./data/storage"
    s3_bucket: str | None = None
    s3_endpoint: str | None = None
    s3_region: str = "us-east-1"
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    internal_secret: str = "dev-internal-secret"
    auth_service_url: str = ""
    document_service_url: str = ""
    max_upload_mb: int = 30
    max_pages: int = 100
    max_batch: int = 20
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:8080"]
    log_level: str = "INFO"


settings = Settings()
