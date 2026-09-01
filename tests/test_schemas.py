"""Validation contract tests.

These pin the boundary that the '96% first-pass validation' figure is measured
against. If a constraint here is loosened, that number stops meaning what it
says, so the loosening should be deliberate and visible in review.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from agentcy.schemas import ExtractedContact, HubSpotEvent, Intent


def test_missing_fields_are_valid_nulls():
    contact = ExtractedContact()
    assert contact.email is None
    assert contact.company is None
    # An extraction with no signal must land on `unknown`, not `other`.
    assert contact.intent is Intent.unknown


def test_email_is_lowercased_and_checked():
    assert ExtractedContact(email="Ada@Example.COM").email == "ada@example.com"
    with pytest.raises(ValidationError):
        ExtractedContact(email="ada-at-example.com")


def test_phone_is_normalized_to_digits():
    contact = ExtractedContact(phone="+1 (415) 555-0134")
    assert contact.phone == "+14155550134"


def test_implausibly_short_phone_is_rejected():
    with pytest.raises(ValidationError):
        ExtractedContact(phone="555")


def test_empty_strings_collapse_to_none():
    contact = ExtractedContact(full_name="  ", company="")
    assert contact.full_name is None
    assert contact.company is None


def test_unknown_field_is_rejected():
    # extra="forbid": a hallucinated field is a validation failure, not a
    # silently-dropped one.
    with pytest.raises(ValidationError):
        ExtractedContact(email="a@b.co", linkedin_url="https://example.com")


def test_hubspot_event_parses_epoch_millis():
    event = HubSpotEvent.model_validate(
        {
            "eventId": 100,
            "subscriptionType": "contact.propertyChange",
            "objectId": 51,
            "portalId": 7,
            "occurredAt": 1_700_000_000_000,
        }
    )
    assert event.occurred_at == datetime.fromtimestamp(1_700_000_000, tz=UTC)
