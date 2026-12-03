from agentcy.config import Settings, to_asyncpg_url


def test_neon_url_is_normalized_for_asyncpg():
    url = (
        "postgresql://user:pw@ep-x.us-east-1.aws.neon.tech/neondb"
        "?sslmode=require&channel_binding=require"
    )
    assert to_asyncpg_url(url) == (
        "postgresql+asyncpg://user:pw@ep-x.us-east-1.aws.neon.tech/neondb?ssl=require"
    )


def test_postgres_scheme_alias_and_plain_url():
    assert to_asyncpg_url("postgres://u:p@h:5432/db") == "postgresql+asyncpg://u:p@h:5432/db"


def test_asyncpg_url_passes_through_unchanged():
    url = "postgresql+asyncpg://agentcy:agentcy@localhost:5432/agentcy"
    assert to_asyncpg_url(url) == url


def test_agentcy_url_takes_precedence(monkeypatch):
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", "postgresql://a:b@neon/db?sslmode=require")
    monkeypatch.setenv("AGENTCY_DATABASE_URL", "postgresql://x:y@local/db")
    assert Settings().database_url == "postgresql+asyncpg://x:y@local/db"


def test_falls_back_to_vercel_neon_url(monkeypatch):
    monkeypatch.delenv("AGENTCY_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", "postgresql://a:b@neon/db?sslmode=require")
    assert Settings().database_url == "postgresql+asyncpg://a:b@neon/db?ssl=require"
