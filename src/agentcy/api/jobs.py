"""Job query endpoints - the latency-sensitive read path.

Each handler below is written to hit exactly one of the composite indexes
declared in `models.py`. The pairing is deliberate and is the thing the
benchmark in `bench/` measures:

  GET /jobs?status=      -> ix_jobs_status_created  (status, created_at)
  GET /jobs?object_id=   -> ix_jobs_object_created  (hubspot_object_id, created_at)
  GET /jobs/{id}         -> primary key, then ix_log_job_ts (job_id, ts)
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from agentcy.db import get_session
from agentcy.models import IngestionJob, JobStatus
from agentcy.schemas import JobDetailOut, JobOut

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("", response_model=list[JobOut])
async def list_jobs(
    session: AsyncSession = Depends(get_session),
    job_status: JobStatus | None = Query(default=None, alias="status"),
    object_id: int | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
) -> list[IngestionJob]:
    stmt = select(IngestionJob)
    # Filter on exactly one dimension so the planner can use the leading column
    # of a composite index; the ORDER BY then comes free off the same index.
    if object_id is not None:
        stmt = stmt.where(IngestionJob.hubspot_object_id == object_id)
    elif job_status is not None:
        stmt = stmt.where(IngestionJob.status == job_status)

    stmt = stmt.order_by(IngestionJob.created_at.desc()).limit(limit)
    return list((await session.execute(stmt)).scalars().all())


@router.get("/{job_id}", response_model=JobDetailOut)
async def get_job(
    job_id: int, session: AsyncSession = Depends(get_session)
) -> IngestionJob:
    stmt = (
        select(IngestionJob)
        .where(IngestionJob.id == job_id)
        .options(selectinload(IngestionJob.log_entries))
    )
    job = (await session.execute(stmt)).scalar_one_or_none()
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    job.log_entries.sort(key=lambda e: e.ts)
    return job
