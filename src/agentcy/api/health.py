from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from agentcy.db import get_session
from agentcy.models import IngestionJob, JobStatus

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(session: AsyncSession = Depends(get_session)) -> dict:
    await session.execute(text("SELECT 1"))
    return {"status": "ready"}


@router.get("/stats")
async def stats(session: AsyncSession = Depends(get_session)) -> dict:
    """Queue depth by status - the number an operator actually watches."""
    rows = (
        await session.execute(
            select(IngestionJob.status, func.count()).group_by(IngestionJob.status)
        )
    ).all()
    counts = {s.value: 0 for s in JobStatus}
    for job_status, count in rows:
        counts[job_status.value] = count
    return {"jobs": counts}
