from __future__ import annotations

from agentcy.ingestion.dedup import content_hash
from agentcy.schemas import ExtractedContact


def test_hash_is_stable_across_field_order():
    a = ExtractedContact(email="a@b.co", full_name="Ada", company="Analytical Engines")
    b = ExtractedContact(company="Analytical Engines", full_name="Ada", email="a@b.co")
    assert content_hash(a) == content_hash(b)


def test_hash_changes_when_content_changes():
    a = ExtractedContact(email="a@b.co", title="Engineer")
    b = ExtractedContact(email="a@b.co", title="Senior Engineer")
    assert content_hash(a) != content_hash(b)


def test_hash_distinguishes_null_from_empty_semantics():
    # Both collapse to None by the validator, so they must hash identically -
    # otherwise a whitespace-only edit would look like a real change and churn
    # the row on every delivery.
    a = ExtractedContact(company=None)
    b = ExtractedContact(company="   ")
    assert content_hash(a) == content_hash(b)


def test_hash_is_hex_sha256():
    digest = content_hash(ExtractedContact(email="a@b.co"))
    assert len(digest) == 64
    assert set(digest) <= set("0123456789abcdef")
