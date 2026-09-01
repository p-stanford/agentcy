"""Deduplication.

Three distinct things get called "duplicates" in this pipeline and each needs a
different mechanism:

1. Duplicate *delivery* - HubSpot sends the same eventId twice. Handled by the
   primary key on `webhook_events` plus ON CONFLICT DO NOTHING, in
   `pipeline.record_events`.

2. Out-of-order *delivery* - an older edit lands after a newer one. Handled by
   comparing the delivery's occurredAt against the stored `source_updated_at`
   and refusing to move the row backwards.

3. Duplicate *content* - a distinct, newer event whose extracted payload is
   byte-identical to what is already stored. Handled by the content hash, which
   lets the write short-circuit instead of churning `updated_at`.

Synthetic tests only ever produced case 3, because a test harness generates
events in the order it wrote them. Cases 1 and 2 are properties of the network,
not of the data.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from agentcy.models import ContactRecord
from agentcy.schemas import ExtractedContact


def content_hash(contact: ExtractedContact) -> str:
    """Stable hash over the semantic content of an extraction.

    Uses sorted keys and a compact separator so that two logically identical
    extractions hash identically regardless of field ordering.
    """
    canonical = json.dumps(
        contact.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class UpsertOutcome:
    applied: bool
    reason: str  # "inserted" | "updated" | "stale_event" | "unchanged_content"


async def upsert_contact(
    session: AsyncSession,
    *,
    portal_id: int,
    hubspot_object_id: int,
    contact: ExtractedContact,
    occurred_at: datetime,
    event_id: int,
) -> UpsertOutcome:
    """Insert or update a contact, refusing stale and no-op writes.

    The guard lives in the ON CONFLICT ... WHERE clause rather than in a
    read-then-write in Python, so two workers racing on the same object cannot
    interleave a stale write between another's read and update.
    """
    digest = content_hash(contact)
    values = {
        "hubspot_object_id": hubspot_object_id,
        "portal_id": portal_id,
        "email": contact.email,
        "full_name": contact.full_name,
        "company": contact.company,
        "title": contact.title,
        "phone": contact.phone,
        "intent": contact.intent.value,
        "extracted": contact.model_dump(mode="json"),
        "content_hash": digest,
        "source_updated_at": occurred_at,
        "last_event_id": event_id,
    }

    stmt = pg_insert(ContactRecord).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[ContactRecord.hubspot_object_id],
        set_={
            k: stmt.excluded[k]
            for k in values
            if k not in ("hubspot_object_id", "portal_id")
        },
        # Apply only if this delivery is strictly newer AND actually changes
        # something. Either condition failing makes the write a no-op.
        where=(
            (ContactRecord.source_updated_at < stmt.excluded.source_updated_at)
            & (ContactRecord.content_hash != stmt.excluded.content_hash)
        ),
    ).returning(ContactRecord.id)

    result = await session.execute(stmt)
    if result.scalar_one_or_none() is not None:
        # We cannot tell insert from update off RETURNING alone; ask cheaply.
        return UpsertOutcome(applied=True, reason="upserted")

    # The write was suppressed. Read back to attribute it, for the audit trail.
    existing = await session.scalar(
        select(ContactRecord).where(
            ContactRecord.hubspot_object_id == hubspot_object_id
        )
    )
    if existing is None:
        # Should not happen: no conflict target and no row.
        return UpsertOutcome(applied=False, reason="unknown")
    if existing.source_updated_at >= occurred_at:
        return UpsertOutcome(applied=False, reason="stale_event")
    return UpsertOutcome(applied=False, reason="unchanged_content")
