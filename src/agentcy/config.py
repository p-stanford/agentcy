from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTCY_", env_file=".env", extra="ignore"
    )

    database_url: str = "postgresql+asyncpg://agentcy:agentcy@localhost:5432/agentcy"
    db_pool_size: int = 10
    db_max_overflow: int = 5

    # HubSpot signs each webhook with the app's client secret (v3 scheme).
    hubspot_client_secret: str = ""
    webhook_base_url: str = "http://localhost:8000"
    # HubSpot rejects replays older than 5 minutes; we mirror that window.
    signature_max_age_seconds: int = 300

    # Extraction is provider-agnostic: the pipeline depends on the Pydantic
    # schema, not on a vendor SDK. Both values are required at runtime and are
    # supplied by the environment - see .env.example.
    extraction_provider: str = ""
    extraction_model: str = ""
    # Optional. When unset, the provider integration reads its own conventional
    # API-key environment variable.
    llm_api_key: str = ""
    extraction_timeout_seconds: float = 60.0

    worker_batch_size: int = 25
    worker_poll_seconds: float = 1.0
    max_attempts: int = 5


@lru_cache
def get_settings() -> Settings:
    return Settings()
