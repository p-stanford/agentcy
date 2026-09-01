"""Measure the job-query read path, with and without the composite indexes.

Runs each hot query N times against the seeded table, reports p50/p95/p99 of
the measured server-side execution time, and prints the plan Postgres chose so
the number is attributable to an index rather than to cache warmth.

    python -m bench.bench_queries --iterations 200

`--drop-indexes` re-runs the same queries with the 0002 indexes removed, which
is how the before/after pair is produced. It drops and rebuilds real indexes,
so point it at a scratch database, never a live one.

Whatever this prints is the number to quote. Do not round it into a nicer one.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time

from sqlalchemy import text

from agentcy.db import dispose_engine, get_engine

INDEXES = {
    "ix_jobs_pending_created": (
        "CREATE INDEX ix_jobs_pending_created ON ingestion_jobs (created_at) "
        "WHERE status = 'pending'"
    ),
    "ix_jobs_object_created": (
        "CREATE INDEX ix_jobs_object_created ON ingestion_jobs "
        "(hubspot_object_id, created_at)"
    ),
    "ix_jobs_status_created": (
        "CREATE INDEX ix_jobs_status_created ON ingestion_jobs (status, created_at)"
    ),
    "ix_log_job_ts": "CREATE INDEX ix_log_job_ts ON job_log_entries (job_id, ts)",
}

QUERIES = {
    "queue_poll": (
        "SELECT id FROM ingestion_jobs WHERE status = 'pending' "
        "ORDER BY created_at LIMIT 25"
    ),
    "object_history": (
        "SELECT id, status, created_at FROM ingestion_jobs "
        "WHERE hubspot_object_id = :object_id ORDER BY created_at DESC LIMIT 50"
    ),
    "status_dashboard": (
        "SELECT id, hubspot_object_id, created_at FROM ingestion_jobs "
        "WHERE status = 'failed' ORDER BY created_at DESC LIMIT 50"
    ),
    "job_audit_trail": (
        "SELECT ts, stage, message FROM job_log_entries "
        "WHERE job_id = :job_id ORDER BY ts"
    ),
}


async def _sample_object_and_job(conn) -> dict:
    object_id = (
        await conn.execute(
            text(
                "SELECT hubspot_object_id FROM ingestion_jobs "
                "GROUP BY hubspot_object_id ORDER BY count(*) DESC LIMIT 1"
            )
        )
    ).scalar()
    job_id = (
        await conn.execute(text("SELECT id FROM ingestion_jobs LIMIT 1"))
    ).scalar()
    return {"object_id": object_id, "job_id": job_id}


async def _explain(conn, sql: str, params: dict) -> str:
    rows = (
        await conn.execute(text(f"EXPLAIN (ANALYZE, BUFFERS) {sql}"), params)
    ).all()
    return "\n".join(f"      {r[0]}" for r in rows)


async def run_suite(iterations: int, label: str) -> dict[str, dict[str, float]]:
    engine = get_engine()
    results: dict[str, dict[str, float]] = {}

    async with engine.connect() as conn:
        params = await _sample_object_and_job(conn)
        print(f"\n=== {label} ===")

        for name, sql in QUERIES.items():
            stmt = text(sql)
            # Warm the buffer cache so we measure the plan, not the first read.
            for _ in range(5):
                await conn.execute(stmt, params)

            samples: list[float] = []
            for _ in range(iterations):
                started = time.perf_counter()
                await conn.execute(stmt, params)
                samples.append((time.perf_counter() - started) * 1000)

            samples.sort()
            stats = {
                "p50": statistics.median(samples),
                "p95": samples[int(len(samples) * 0.95) - 1],
                "p99": samples[int(len(samples) * 0.99) - 1],
                "mean": statistics.fmean(samples),
            }
            results[name] = stats
            print(
                f"  {name:<18} p50={stats['p50']:7.3f}ms  "
                f"p95={stats['p95']:7.3f}ms  p99={stats['p99']:7.3f}ms"
            )
            print(await _explain(conn, sql, params))

    return results


async def set_indexes(present: bool) -> None:
    engine = get_engine()
    async with engine.begin() as conn:
        for name, create_sql in INDEXES.items():
            if present:
                idempotent = create_sql.replace(
                    "CREATE INDEX", "CREATE INDEX IF NOT EXISTS", 1
                )
                await conn.execute(text(idempotent))
            else:
                await conn.execute(text(f"DROP INDEX IF EXISTS {name}"))
        await conn.execute(text("ANALYZE ingestion_jobs, job_log_entries"))


async def main_async(args) -> None:
    if args.drop_indexes:
        await set_indexes(present=False)
        before = await run_suite(args.iterations, "WITHOUT composite indexes")
        await set_indexes(present=True)
        after = await run_suite(args.iterations, "WITH composite indexes")

        print("\n=== p95 comparison ===")
        for name in QUERIES:
            b, a = before[name]["p95"], after[name]["p95"]
            speedup = f"{b / a:.1f}x" if a > 0 else "n/a"
            print(f"  {name:<18} {b:8.3f}ms -> {a:8.3f}ms   ({speedup})")
    else:
        await set_indexes(present=True)
        await run_suite(args.iterations, "current schema")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=200)
    parser.add_argument(
        "--drop-indexes",
        action="store_true",
        help="measure without indexes first, then with (scratch DB only)",
    )
    args = parser.parse_args()

    async def run() -> None:
        try:
            await main_async(args)
        finally:
            await dispose_engine()

    asyncio.run(run())


if __name__ == "__main__":
    main()
