"""Orchestration: webhook -> queued job -> extraction -> validated row.

The webhook handler does the minimum needed to make the delivery durable and
idempotent, then returns. All the slow work (an LLM call per record) happens in
the worker, so HubSpot's delivery timeout is never coupled to model latency.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from agentcy.config import get_settings
from agentcy.ingestion.dedup import upsert_contact
from agentcy.ingestion.extraction import extract_contact
from agentcy.models import IngestionJob, JobLogEntry, JobStatus, WebhookEvent
from agentcy.schemas import HubSpotEvent


def _now() -> datetime:
    return datetime.now(tz=UTC)


async def log(
    session: AsyncSession,
    job_id: int,
    stage: str,
    message: str,
    *,
    level: str = "info",
    detail: dict | None = None,
) -> None:
    session.add(
        JobLogEntry(
            job_id=job_id, stage=stage, message=message, level=level, detail=detail
        )
    )


@dataclass(slots=True)
class IngestSummary:
    accepted: int
    duplicates: int


async def record_events(
    session: AsyncSession, events: list[HubSpotEvent]
) -> IngestSummary:
    """Persist a webhook batch idempotently and queue a job per new event.

    A redelivered eventId collides on the primary key and is dropped by
    ON CONFLICT DO NOTHING, so no job is created for it and the batch as a
    whole still succeeds. This is what makes a HubSpot retry safe.
    """
    if not events:
        return IngestSummary(accepted=0, duplicates=0)

    rows = [
        {
            "event_id": e.event_id,
            "subscription_type": e.subscription_type,
            "hubspot_object_id": e.object_id,
            "portal_id": e.portal_id,
            "occurred_at": e.occurred_at,
            "payload": e.model_dump(mode="json", by_alias=True),
        }
        for e in events
    ]

    stmt = (
        pg_insert(WebhookEvent)
        .values(rows)
        .on_conflict_do_nothing(index_elements=[WebhookEvent.event_id])
        .returning(WebhookEvent.event_id, WebhookEvent.hubspot_object_id)
    )
    inserted = (await session.execute(stmt)).all()

    for event_id, object_id in inserted:
        session.add(
            IngestionJob(
                event_id=event_id,
                hubspot_object_id=object_id,
                status=JobStatus.pending,
            )
        )

    return IngestSummary(
        accepted=len(inserted), duplicates=len(rows) - len(inserted)
    )


async def claim_jobs(session: AsyncSession, limit: int) -> list[IngestionJob]:
    """Atomically claim up to `limit` pending jobs for this worker.

    SKIP LOCKED lets several workers drain the same queue without contending on
    the same rows and without a separate lease table.
    """
    subq = (
        select(IngestionJob.id)
        .where(IngestionJob.status == JobStatus.pending)
        .order_by(IngestionJob.created_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    stmt = (
        update(IngestionJob)
        .where(IngestionJob.id.in_(subq))
        .values(
            status=JobStatus.running,
            started_at=_now(),
            attempt=IngestionJob.attempt + 1,
        )
        .returning(IngestionJob)
    )
    return list((await session.execute(stmt)).scalars().all())


async def process_job(session: AsyncSession, job: IngestionJob) -> JobStatus:
    """Run one job to a terminal state. Never raises; failures are recorded."""
    settings = get_settings()
    event = await session.get(WebhookEvent, job.event_id)
    if event is None:
        job.status = JobStatus.failed
        job.last_error = "webhook event row is missing"
        job.finished_at = _now()
        await log(session, job.id, "load", "event row missing", level="error")
        return job.status

    await log(
        session,
        job.id,
        "claim",
        f"claimed attempt {job.attempt} for object {job.hubspot_object_id}",
    )

    try:
        result = await extract_contact(event.payload)
    except Exception as exc:
        job.last_error = f"{type(exc).__name__}: {exc}"
        if job.attempt >= settings.max_attempts:
            job.status = JobStatus.failed
            job.finished_at = _now()
            await log(
                session, job.id, "extract", "extraction failed permanently",
                level="error", detail={"error": job.last_error},
            )
        else:
            job.status = JobStatus.pending
            await log(
                session, job.id, "extract", "extraction failed, will retry",
                level="warning", detail={"error": job.last_error},
            )
        return job.status

    await log(
        session,
        job.id,
        "extract",
        "extraction validated"
        if result.first_pass
        else "extraction validated after repair",
        detail={
            "first_pass": result.first_pass,
            "repair_error": result.repair_error,
            "intent": result.contact.intent.value,
        },
    )

    outcome = await upsert_contact(
        session,
        portal_id=event.portal_id,
        hubspot_object_id=event.hubspot_object_id,
        contact=result.contact,
        occurred_at=event.occurred_at,
        event_id=event.event_id,
    )

    await log(
        session,
        job.id,
        "persist",
        f"upsert {'applied' if outcome.applied else 'suppressed'}: {outcome.reason}",
        detail={"applied": outcome.applied, "reason": outcome.reason},
    )

    job.status = JobStatus.succeeded if outcome.applied else JobStatus.skipped
    job.last_error = None
    job.finished_at = _now()
    return job.status
