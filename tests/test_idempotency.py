"""The three failure modes live traffic produced that synthetic tests did not.

A generated test stream is ordered and delivered once, because the harness
emits it that way. Real webhook delivery is neither. These tests reproduce what
the network actually does:

  - the same eventId delivered twice
  - a batch containing an internal duplicate
  - an older edit arriving after a newer one
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from agentcy.ingestion.dedup import upsert_contact
from agentcy.ingestion.pipeline import record_events
from agentcy.models import ContactRecord, IngestionJob, WebhookEvent
from agentcy.schemas import ExtractedContact, HubSpotEvent

BASE_TS = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def make_event(event_id: int, object_id: int = 900, *, offset_seconds: int = 0):
    return HubSpotEvent(
        eventId=event_id,
        subscriptionType="contact.propertyChange",
        objectId=object_id,
        portalId=42,
        occurredAt=BASE_TS + timedelta(seconds=offset_seconds),
    )


async def _count(session, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))


@pytest.mark.asyncio
async def test_redelivered_event_creates_no_second_job(session):
    """HubSpot retries on a slow ack. The retry must be a no-op, not a re-run."""
    first = await record_events(session, [make_event(1)])
    await session.commit()
    assert first.accepted == 1

    second = await record_events(session, [make_event(1)])
    await session.commit()

    assert second.accepted == 0
    assert second.duplicates == 1
    assert await _count(session, WebhookEvent) == 1
    assert await _count(session, IngestionJob) == 1


@pytest.mark.asyncio
async def test_duplicate_within_a_single_batch(session):
    """A batch can contain the same eventId twice. One row, one job."""
    summary = await record_events(session, [make_event(2), make_event(2)])
    await session.commit()

    assert summary.accepted == 1
    assert await _count(session, IngestionJob) == 1


@pytest.mark.asyncio
async def test_out_of_order_delivery_does_not_regress_the_record(session):
    """The older edit lands second. The newer contents must survive."""
    newer_ts = BASE_TS + timedelta(minutes=5)
    older_ts = BASE_TS

    applied = await upsert_contact(
        session,
        portal_id=42,
        hubspot_object_id=900,
        contact=ExtractedContact(email="new@example.com", title="Staff Engineer"),
        occurred_at=newer_ts,
        event_id=10,
    )
    await session.commit()
    assert applied.applied is True

    stale = await upsert_contact(
        session,
        portal_id=42,
        hubspot_object_id=900,
        contact=ExtractedContact(email="old@example.com", title="Engineer"),
        occurred_at=older_ts,
        event_id=11,
    )
    await session.commit()

    assert stale.applied is False
    assert stale.reason == "stale_event"

    row = await session.scalar(
        select(ContactRecord).where(ContactRecord.hubspot_object_id == 900)
    )
    assert row.email == "new@example.com"
    assert row.title == "Staff Engineer"
    assert row.last_event_id == 10


@pytest.mark.asyncio
async def test_newer_event_with_identical_content_is_a_noop(session):
    """A distinct, newer event whose payload is unchanged must not churn the row."""
    contact = ExtractedContact(email="same@example.com", company="Agentcy")

    await upsert_contact(
        session,
        portal_id=42,
        hubspot_object_id=901,
        contact=contact,
        occurred_at=BASE_TS,
        event_id=20,
    )
    await session.commit()
    before = await session.scalar(
        select(ContactRecord.updated_at).where(
            ContactRecord.hubspot_object_id == 901
        )
    )

    outcome = await upsert_contact(
        session,
        portal_id=42,
        hubspot_object_id=901,
        contact=contact,
        occurred_at=BASE_TS + timedelta(minutes=1),
        event_id=21,
    )
    await session.commit()

    assert outcome.applied is False
    assert outcome.reason == "unchanged_content"

    after = await session.scalar(
        select(ContactRecord.updated_at).where(
            ContactRecord.hubspot_object_id == 901
        )
    )
    assert after == before


@pytest.mark.asyncio
async def test_newer_event_with_changed_content_is_applied(session):
    """The control case: a genuine update must still go through."""
    await upsert_contact(
        session,
        portal_id=42,
        hubspot_object_id=902,
        contact=ExtractedContact(email="a@example.com", title="Engineer"),
        occurred_at=BASE_TS,
        event_id=30,
    )
    await session.commit()

    outcome = await upsert_contact(
        session,
        portal_id=42,
        hubspot_object_id=902,
        contact=ExtractedContact(email="a@example.com", title="Staff Engineer"),
        occurred_at=BASE_TS + timedelta(minutes=1),
        event_id=31,
    )
    await session.commit()

    assert outcome.applied is True
    row = await session.scalar(
        select(ContactRecord).where(ContactRecord.hubspot_object_id == 902)
    )
    assert row.title == "Staff Engineer"
    assert row.last_event_id == 31
