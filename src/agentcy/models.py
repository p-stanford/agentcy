"""Pipeline state and job-log schema.

Two design constraints drove this layout:

1. Every ingestion action must leave an auditable trail. `ingestion_jobs` holds
   the state machine; `job_log_entries` holds the append-only narrative of what
   happened inside each job, so a record can always be traced back from the
   final row to the webhook delivery that produced it.

2. The read paths are known and narrow. Three queries account for effectively
   all traffic, so each gets a composite index whose leading column matches the
   query's equality predicate and whose trailing column matches its sort:
     - worker queue poll     -> (status, created_at)
     - per-object history    -> (hubspot_object_id, created_at DESC)
     - per-job audit trail   -> (job_id, ts)
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class JobStatus(enum.StrEnum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    # Terminal, non-error outcome: the delivery was a duplicate or arrived out
    # of order and carried nothing newer than what we already stored.
    skipped = "skipped"


job_status_enum = Enum(JobStatus, name="job_status", native_enum=True)


class WebhookEvent(Base):
    """One row per HubSpot delivery, keyed by HubSpot's own event id.

    This table is the idempotency boundary. The primary key is the source
    system's event id, so a redelivery collides on insert and is discarded
    before any work is scheduled.
    """

    __tablename__ = "webhook_events"

    event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    subscription_type: Mapped[str] = mapped_column(String(64), nullable=False)
    hubspot_object_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    portal_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # HubSpot's occurredAt. Authoritative ordering signal - wall-clock receipt
    # order is not trustworthy because deliveries can arrive out of order.
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)

    job: Mapped[IngestionJob | None] = relationship(back_populates="event", uselist=False)

    __table_args__ = (
        Index("ix_webhook_events_object_occurred", "hubspot_object_id", "occurred_at"),
    )


class IngestionJob(Base):
    """State machine for processing one webhook event."""

    __tablename__ = "ingestion_jobs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("webhook_events.event_id", ondelete="CASCADE"),
        nullable=False, unique=True,
    )
    hubspot_object_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        job_status_enum, nullable=False, default=JobStatus.pending
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    event: Mapped[WebhookEvent] = relationship(back_populates="job")
    log_entries: Mapped[list[JobLogEntry]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("attempt >= 0", name="ck_ingestion_jobs_attempt_nonneg"),
        # Worker queue poll: WHERE status = 'pending' ORDER BY created_at.
        # Partial, because the pending slice stays small while the table grows -
        # the index size tracks the backlog, not the history.
        Index(
            "ix_jobs_pending_created",
            "created_at",
            postgresql_where=text("status = 'pending'"),
        ),
        # Operator/API read path: "show me this record's ingestion history".
        Index("ix_jobs_object_created", "hubspot_object_id", "created_at"),
        # Dashboard read path: "recent jobs filtered by status".
        Index("ix_jobs_status_created", "status", "created_at"),
    )


class JobLogEntry(Base):
    """Append-only audit trail. One row per meaningful step inside a job."""

    __tablename__ = "job_log_entries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ingestion_jobs.id", ondelete="CASCADE"), nullable=False
    )
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="info")
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    job: Mapped[IngestionJob] = relationship(back_populates="log_entries")

    __table_args__ = (
        # The only way this table is ever read: one job's trail, in order.
        Index("ix_log_job_ts", "job_id", "ts"),
    )


class ContactRecord(Base):
    """The validated, deduplicated output of the pipeline."""

    __tablename__ = "contact_records"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    hubspot_object_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    portal_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    full_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    company: Mapped[str | None] = mapped_column(String(200), nullable=True)
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    intent: Mapped[str | None] = mapped_column(String(32), nullable=True)
    extracted: Mapped[dict] = mapped_column(JSONB, nullable=False)

    # sha256 over the normalized extracted payload. Lets an update that carries
    # no semantic change short-circuit before it touches the row.
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # occurred_at of the delivery that produced the current contents. An older
    # delivery arriving later compares unfavourably here and is discarded.
    source_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_event_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("ix_contacts_email", "email"),
        Index("ix_contacts_portal_updated", "portal_id", "updated_at"),
    )
