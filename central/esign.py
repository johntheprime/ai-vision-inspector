"""HMAC-SHA256 electronic signatures binding signer, meaning, timestamp and record."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone

ALGORITHM = "HMAC-SHA256"


def canonical(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def signature_input(record: object, signer: str, meaning: str, signed_at: str) -> str:
    return canonical({
        "algorithm": ALGORITHM,
        "record": record,
        "signer": signer,
        "meaning": meaning,
        "signed_at": signed_at,
    })


def sign(record: object, signer: str, meaning: str, key: str,
         signed_at: str | None = None) -> dict:
    """Create an e-signature object for `record`.

    The signature binds the canonical record, signer identity, meaning and
    timestamp (§9: signature binds user, meaning, timestamp).
    """
    if not signer:
        raise ValueError("signer is required")
    if not meaning:
        raise ValueError("meaning is required")
    if not key:
        raise ValueError("signing key is required")
    stamp = signed_at or utc_now()
    payload = signature_input(record, signer, meaning, stamp)
    digest = hmac.new(key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "algorithm": ALGORITHM,
        "signer": signer,
        "meaning": meaning,
        "signed_at": stamp,
        "signature": digest,
    }


def verify(record: object, esign: dict | None, key: str) -> bool:
    if not isinstance(esign, dict) or not key:
        return False
    required = ("algorithm", "signer", "meaning", "signed_at", "signature")
    if any(not esign.get(field) for field in required):
        return False
    if esign["algorithm"] != ALGORITHM:
        return False
    payload = signature_input(record, esign["signer"], esign["meaning"], esign["signed_at"])
    expected = hmac.new(key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(esign["signature"]))
