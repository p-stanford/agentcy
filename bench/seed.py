"""Seed the jobs table with synthetic volume for benchmarking.

Generates jobs across many HubSpot object ids and a realistic status mix, plus
a few log entries per job. The distribution matters: if every row were pending,
the partial index would cover the whole table and the benchmark would flatter
itself.

    python -m bench.seed --rows 60000
"""

from __future__ import annotations

import argparse
import asyncio
import random
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from agentcy.db import dispose_engine, get_engine

STATUS_MIX = (
    ["succeeded"] * 78 + ["skipped"] * 12 + ["failed"] * 5 + ["pending"] * 5
)


async def seed(rows: int, objects: int, seed_value: int) -> None:
    rng = random.Random(seed_value)
    engine = get_engine()
    start = datetime.now(tz=UTC) - timedelta(days=90)

    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE webhook_events CASCADE"))

        batch: list[dict] = []
        for i in range(rows):
            occurred = start + timedelta(seconds=i * 3)
            batch.append(
                {
                    "event_id": 1_000_000 + i,
                    "object_id": 500_000 + rng.randrange(objects),
                    "occurred": occurred,
                    "status": rng.choice(STATUS_MIX),
                }
            )
            if len(batch) == 5000:
                await _flush(conn, batch)
                batch.clear()
                print(f"  seeded {i + 1}/{rows}")
        if batch:
            await _flush(conn, batch)

        print("  ANALYZE ...")
        await conn.execute(text("ANALYZE webhook_events, ingestion_jobs, job_log_entries"))

    async with engine.connect() as conn:
        total = (await conn.execute(text("SELECT count(*) FROM ingestion_jobs"))).scalar()
        logs = (await conn.execute(text("SELECT count(*) FROM job_log_entries"))).scalar()
    print(f"done: {total} jobs, {logs} log entries")


async def _flush(conn, batch: list[dict]) -> None:
    await conn.execute(
        text(
            """
            INSERT INTO webhook_events
                (event_id, subscription_type, hubspot_object_id, portal_id,
                 occurred_at, received_at, payload)
            VALUES
                (:event_id, 'contact.propertyChange', :object_id, 42,
                 :occurred, :occurred, '{}'::jsonb)
            """
        ),
        batch,
    )
    await conn.execute(
        text(
            """
            INSERT INTO ingestion_jobs
                (event_id, hubspot_object_id, status, attempt, created_at, updated_at)
            VALUES
                (:event_id, :object_id, CAST(:status AS job_status), 1,
                 :occurred, :occurred)
            """
        ),
        batch,
    )
    # Three log entries per job: claim, extract, persist.
    await conn.execute(
        text(
            """
            INSERT INTO job_log_entries (job_id, ts, level, stage, message)
            SELECT j.id,
                   j.created_at + (s.n * interval '40 milliseconds'),
                   'info',
                   (ARRAY['claim','extract','persist'])[s.n],
                   'seeded'
            FROM ingestion_jobs j
            CROSS JOIN generate_series(1, 3) AS s(n)
            WHERE j.event_id = ANY(:ids)
            """
        ),
        {"ids": [row["event_id"] for row in batch]},
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=60_000)
    parser.add_argument("--objects", type=int, default=8_000)
    parser.add_argument("--seed", type=int, default=1234)
    args = parser.parse_args()

    async def run() -> None:
        try:
            await seed(args.rows, args.objects, args.seed)
        finally:
            await dispose_engine()

    asyncio.run(run())


if __name__ == "__main__":
    main()
