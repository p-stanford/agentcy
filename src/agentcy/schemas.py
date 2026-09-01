"""Pydantic contracts.

`ExtractedContact` is the schema the LLM is bound to. Everything downstream -
dedup hashing, the upsert, the API response - reads validated fields off this
model, so a malformed extraction fails at the boundary rather than half-writing
a row.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_STRIP_RE = re.compile(r"[^\d+]")


class Intent(StrEnum):
    demo_request = "demo_request"
    pricing = "pricing"
    support = "support"
    partnership = "partnership"
    hiring = "hiring"
    other = "other"
    unknown = "unknown"


class ExtractedContact(BaseModel):
    """Structured fields pulled out of a HubSpot record's free-text properties.

    Every field is optional: a contact note may legitimately mention no company
    and no title, and inventing one is worse than returning null. The validation
    rate we track is the share of extractions that pass this model without a
    repair pass, so the constraints here are deliberately the real ones - not
    loosened to flatter the metric.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: str | None = Field(default=None, max_length=320)
    full_name: str | None = Field(default=None, max_length=200)
    company: str | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=32)
    intent: Intent = Field(default=Intent.unknown)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        v = v.lower()
        if not _EMAIL_RE.match(v):
            raise ValueError(f"not a valid email address: {v!r}")
        return v

    @field_validator("phone")
    @classmethod
    def _normalize_phone(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        digits = _PHONE_STRIP_RE.sub("", v)
        if len(digits.lstrip("+")) < 7:
            raise ValueError(f"phone number too short to be real: {v!r}")
        return digits

    @field_validator("full_name", "company", "title", "notes")
    @classmethod
    def _empty_to_none(cls, v: str | None) -> str | None:
        return v or None


class HubSpotEvent(BaseModel):
    """One entry of a HubSpot webhook batch (v3 subscription payload)."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    event_id: int = Field(alias="eventId")
    subscription_type: str = Field(alias="subscriptionType")
    object_id: int = Field(alias="objectId")
    portal_id: int = Field(alias="portalId")
    occurred_at: datetime = Field(alias="occurredAt")

    @field_validator("occurred_at", mode="before")
    @classmethod
    def _epoch_millis(cls, v):
        # HubSpot sends occurredAt as epoch milliseconds.
        if isinstance(v, (int, float)):
            from datetime import UTC

            return datetime.fromtimestamp(v / 1000, tz=UTC)
        return v


class JobLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ts: datetime
    level: str
    stage: str
    message: str
    detail: dict | None = None


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int
    hubspot_object_id: int
    status: str
    attempt: int
    last_error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class JobDetailOut(JobOut):
    log_entries: list[JobLogOut] = Field(default_factory=list)
