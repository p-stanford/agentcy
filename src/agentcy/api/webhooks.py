from __future__ import annotations

import json

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from agentcy.config import get_settings
from agentcy.db import get_session
from agentcy.ingestion.pipeline import record_events
from agentcy.schemas import HubSpotEvent
from agentcy.security import SignatureError, verify_hubspot_signature

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
logger = structlog.get_logger(__name__)


@router.post("/hubspot", status_code=status.HTTP_202_ACCEPTED)
async def hubspot_webhook(
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_hubspot_signature_v3: str | None = Header(default=None),
    x_hubspot_request_timestamp: str | None = Header(default=None),
) -> dict:
    """Accept a HubSpot webhook batch.

    Returns 202 as soon as the batch is durably queued. Extraction happens in
    the worker: HubSpot's delivery timeout must not be coupled to model latency,
    and a slow LLM call must never cause a redelivery storm.
    """
    settings = get_settings()
    raw = await request.body()
    body = raw.decode("utf-8")

    try:
        verify_hubspot_signature(
            method=request.method,
            uri=f"{settings.webhook_base_url}{request.url.path}",
            body=body,
            timestamp_header=x_hubspot_request_timestamp,
            signature_header=x_hubspot_signature_v3,
        )
    except SignatureError as exc:
        logger.warning("webhook.signature_rejected", reason=str(exc))
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid signature") from exc

    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "body is not valid JSON") from exc

    if not isinstance(parsed, list):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "expected a JSON array of events")

    try:
        events = [HubSpotEvent.model_validate(item) for item in parsed]
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors()) from exc

    summary = await record_events(session, events)
    logger.info(
        "webhook.received",
        accepted=summary.accepted,
        duplicates=summary.duplicates,
        batch_size=len(events),
    )
    return {
        "accepted": summary.accepted,
        "duplicates": summary.duplicates,
        "batch_size": len(events),
    }
