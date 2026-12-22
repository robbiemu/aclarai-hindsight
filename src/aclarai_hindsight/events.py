"""Verify Hindsight's retry-stable completion hints. Never extract evidence here."""

import hashlib
import hmac
import json
import re
import time
from uuid import UUID


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate webhook field")
        result[key] = value
    return result


def verify_completion(
    body: bytes,
    signature: str,
    *,
    secret: bytes,
    bank: str,
    trigger: str = "consolidation.completed",
    pages: bool = False,
) -> str | None:
    """Return an opaque receipt for a signed completion in the selected bank.

    None means an authentic but unrelated event. Invalid signatures raise
    PermissionError. Reject malformed envelopes without using their contents
    in error messages. The sender signs each delivery attempt separately.
    """
    if trigger not in ("consolidation.completed", "retain.completed") or not bank:
        raise ValueError("invalid completion subscription")
    if not secret or not 0 < len(body) <= 65536:
        raise ValueError("invalid webhook input")
    match = re.fullmatch(r"t=([0-9]{1,12}),v1=([0-9a-f]{64})", signature)
    if not match or abs(time.time() - int(match[1])) > 300:
        raise PermissionError("missing or expired webhook signature")
    expected = hmac.new(secret, match[1].encode("ascii") + b"." + body, "sha256")
    if not hmac.compare_digest(expected.hexdigest(), match[2]):
        raise PermissionError("invalid webhook signature")

    try:
        event = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(event, dict) or any(
            not isinstance(event[k], str) or not event[k]
            for k in ("bank_id", "event", "status", "event_id")
        ):
            raise ValueError
        identity = UUID(event["event_id"])
    except (KeyError, ValueError, RecursionError):
        raise ValueError("malformed webhook envelope") from None
    if (
        event["bank_id"] != bank
        or event["status"] != "completed"
        or not (
            event["event"] == trigger
            or (pages and event["event"] == "mental_model.refreshed")
        )
    ):
        return None
    # A batch operation may have multiple documents. Each gets its own
    # event_id, shared across deliveries and retries, even after a restart.
    return hashlib.sha256(identity.bytes).hexdigest()
