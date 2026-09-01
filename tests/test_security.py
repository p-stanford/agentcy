from __future__ import annotations

import pytest

from agentcy.config import get_settings
from agentcy.security import (
    SignatureError,
    compute_v3_signature,
    verify_hubspot_signature,
)

SECRET = "test-client-secret"
URI = "https://api.example.com/webhooks/hubspot"
BODY = '[{"eventId":1}]'
NOW_MS = 1_700_000_000_000


@pytest.fixture(autouse=True)
def _configure(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("AGENTCY_HUBSPOT_CLIENT_SECRET", SECRET)
    monkeypatch.setenv("AGENTCY_SIGNATURE_MAX_AGE_SECONDS", "300")
    yield
    get_settings.cache_clear()


def _sign(timestamp: str) -> str:
    return compute_v3_signature(
        client_secret=SECRET, method="POST", uri=URI, body=BODY, timestamp=timestamp
    )


def test_valid_signature_passes():
    ts = str(NOW_MS)
    verify_hubspot_signature(
        method="POST",
        uri=URI,
        body=BODY,
        timestamp_header=ts,
        signature_header=_sign(ts),
        now_ms=NOW_MS,
    )


def test_tampered_body_is_rejected():
    ts = str(NOW_MS)
    with pytest.raises(SignatureError, match="signature mismatch"):
        verify_hubspot_signature(
            method="POST",
            uri=URI,
            body='[{"eventId":2}]',
            timestamp_header=ts,
            signature_header=_sign(ts),
            now_ms=NOW_MS,
        )


def test_stale_timestamp_is_rejected():
    # A correctly-signed request captured six minutes ago must not replay.
    old = str(NOW_MS - 360_000)
    with pytest.raises(SignatureError, match="freshness window"):
        verify_hubspot_signature(
            method="POST",
            uri=URI,
            body=BODY,
            timestamp_header=old,
            signature_header=_sign(old),
            now_ms=NOW_MS,
        )


def test_missing_headers_are_rejected():
    with pytest.raises(SignatureError, match="missing X-HubSpot-Signature-V3"):
        verify_hubspot_signature(
            method="POST",
            uri=URI,
            body=BODY,
            timestamp_header=str(NOW_MS),
            signature_header=None,
            now_ms=NOW_MS,
        )
