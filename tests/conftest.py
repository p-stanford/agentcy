from __future__ import annotations

import os

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from agentcy.models import Base

TEST_DATABASE_URL = os.environ.get(
    "AGENTCY_TEST_DATABASE_URL",
    "postgresql+asyncpg://agentcy:agentcy@localhost:5432/agentcy_test",
)


@pytest_asyncio.fixture(scope="function")
async def engine():
    """Per-test engine against a real Postgres.

    Skips rather than fails when no database is reachable, so the pure-logic
    tests still run on a bare checkout. The database-backed tests are the ones
    that actually prove idempotency, so treat a skipped run as an incomplete
    one - see README "Running the tests".
    """
    eng = create_async_engine(TEST_DATABASE_URL, poolclass=None)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    except Exception as exc:
        await eng.dispose()
        pytest.skip(f"no test database reachable at {TEST_DATABASE_URL}: {exc}")
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def session(engine):
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
