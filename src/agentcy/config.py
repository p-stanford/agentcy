from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# libpq query parameters asyncpg does not understand. `sslmode` is translated
# to asyncpg's `ssl`; the rest are dropped rather than passed through, because
# asyncpg rejects unknown connect() keywords.
_LIBPQ_ONLY_PARAMS = {"channel_binding"}


def to_asyncpg_url(url: str) -> str:
    """Normalize a libpq-style Postgres URL into the SQLAlchemy asyncpg form.

    Hosted providers (Neon via the Vercel Marketplace) hand out
    `postgresql://...?sslmode=require&channel_binding=require`. The async engine
    needs the `postgresql+asyncpg` driver and asyncpg's own `ssl` parameter.
    """
    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme in ("postgres", "postgresql"):
        scheme = "postgresql+asyncpg"

    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key == "sslmode":
            query.append(("ssl", value))
        elif key not in _LIBPQ_ONLY_PARAMS:
            query.append((key, value))

    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTCY_", env_file=".env", extra="ignore"
    )

    # AGENTCY_DATABASE_URL wins when set. On Vercel the Neon integration
    # provides DATABASE_URL_UNPOOLED: the direct (non-PgBouncer) endpoint, since
    # asyncpg's prepared-statement cache breaks under transaction pooling.
    database_url: str = Field(
        default="postgresql+asyncpg://agentcy:agentcy@localhost:5432/agentcy",
        validation_alias=AliasChoices("AGENTCY_DATABASE_URL", "DATABASE_URL_UNPOOLED"),
    )

    @field_validator("database_url")
    @classmethod
    def _asyncpg_url(cls, v: str) -> str:
        return to_asyncpg_url(v)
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
