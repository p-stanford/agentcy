"""Background worker: drains the ingestion queue.

Runs independently of the API process. Several instances can run against the
same database - `claim_jobs` uses SELECT ... FOR UPDATE SKIP LOCKED, so workers
partition the queue between themselves without coordination.
"""

from __future__ import annotations

import asyncio
import signal

import structlog

from agentcy.config import get_settings
from agentcy.db import dispose_engine, session_scope
from agentcy.ingestion.pipeline import claim_jobs, process_job
from agentcy.main import configure_logging

logger = structlog.get_logger(__name__)


async def run_once() -> int:
    """Claim and process one batch. Returns the number of jobs handled."""
    settings = get_settings()

    async with session_scope() as session:
        jobs = await claim_jobs(session, settings.worker_batch_size)

    if not jobs:
        return 0

    # One transaction per job: a poison record fails alone instead of rolling
    # back the whole batch and re-queuing work that already succeeded.
    for job in jobs:
        async with session_scope() as session:
            merged = await session.merge(job)
            outcome = await process_job(session, merged)
        logger.info(
            "worker.job_finished",
            job_id=job.id,
            object_id=job.hubspot_object_id,
            status=outcome.value,
            attempt=job.attempt,
        )

    return len(jobs)


async def run_forever(stop: asyncio.Event) -> None:
    settings = get_settings()
    logger.info("worker.started", batch_size=settings.worker_batch_size)
    while not stop.is_set():
        try:
            handled = await run_once()
        except Exception:  # a worker must not die on one bad batch
            logger.exception("worker.batch_failed")
            handled = 0
        if handled == 0:
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
            except TimeoutError:
                pass
    logger.info("worker.stopped")


async def main() -> None:
    configure_logging()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        await run_forever(stop)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
