"""HMAC verification for the layer's signed webhook requests."""

import hashlib
import hmac

SIGNATURE_PREFIX = "sha256="


def verify_signature(secret: str, raw_body: bytes, header: str | None) -> bool:
    """Return whether ``header`` authenticates these exact request bytes."""
    try:
        if not header or not header.startswith(SIGNATURE_PREFIX):
            return False
        digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        expected = f"{SIGNATURE_PREFIX}{digest}"
        return hmac.compare_digest(
            expected.encode("utf-8"), header.encode("utf-8", errors="replace")
        )
    except Exception:
        return False
