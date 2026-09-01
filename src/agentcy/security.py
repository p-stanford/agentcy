"""HubSpot webhook signature verification (v3 scheme).

HubSpot signs `method + uri + body + timestamp` with the app's client secret.
The timestamp is part of the signed material and is also checked against a
freshness window, so a captured request cannot be replayed indefinitely.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time

from agentcy.config import get_settings


class SignatureError(Exception):
    """Raised when a delivery fails authentication."""


def compute_v3_signature(
    *, client_secret: str, method: str, uri: str, body: str, timestamp: str
) -> str:
    raw = f"{method.upper()}{uri}{body}{timestamp}"
    digest = hmac.new(
        client_secret.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def verify_hubspot_signature(
    *,
    method: str,
    uri: str,
    body: str,
    timestamp_header: str | None,
    signature_header: str | None,
    now_ms: int | None = None,
) -> None:
    """Raise SignatureError unless the delivery is authentic and fresh."""
    settings = get_settings()
    secret = settings.hubspot_client_secret
    if not secret:
        raise SignatureError("hubspot client secret is not configured")
    if not signature_header:
        raise SignatureError("missing X-HubSpot-Signature-V3 header")
    if not timestamp_header:
        raise SignatureError("missing X-HubSpot-Request-Timestamp header")

    try:
        sent_ms = int(timestamp_header)
    except ValueError as exc:
        raise SignatureError("timestamp header is not an integer") from exc

    current_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    max_age_ms = settings.signature_max_age_seconds * 1000
    if abs(current_ms - sent_ms) > max_age_ms:
        raise SignatureError("timestamp outside the accepted freshness window")

    expected = compute_v3_signature(
        client_secret=secret,
        method=method,
        uri=uri,
        body=body,
        timestamp=timestamp_header,
    )
    if not hmac.compare_digest(expected, signature_header):
        raise SignatureError("signature mismatch")
