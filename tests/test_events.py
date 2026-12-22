"""Synthetic deliveries using the Hindsight V2 wire format."""

import hmac
import json
import time
from uuid import uuid4

import pytest

from aclarai_hindsight import verify_completion

KEY = b"isolated webhook test material only"
BANK = "greenhouse"
EVENT = {
    "event_id": str(uuid4()),
    "operation_id": "batch",
    "event": "consolidation.completed",
    "bank_id": BANK,
    "status": "completed",
    "timestamp": "2000-01-01T00:00:01Z",
    "data": {"observations_created": 3},
}


def sign(raw, offset=0, key=KEY):
    timestamp = int(time.time()) + offset
    mac = hmac.digest(key, str(timestamp).encode() + b"." + raw, "sha256")
    return f"t={timestamp},v1={mac.hex()}"


def verify(event, **options):
    body = json.dumps(event).encode()
    return verify_completion(body, sign(body), bank=BANK, secret=KEY, **options)


def test_logical_receipt_survives_delivery_time_and_json_order():
    receipt = verify(EVENT)
    assert receipt and len(receipt) == 64 and EVENT["event_id"] not in receipt
    raw = json.dumps(EVENT, sort_keys=True).encode()
    for offset in (-240, 240):
        assert (
            verify_completion(raw, sign(raw, offset), bank=BANK, secret=KEY) == receipt
        )
    assert verify({**EVENT, "event_id": str(uuid4())}) != receipt


def test_only_configured_bank_success_and_event_types():
    for changes in (
        {"bank_id": BANK.upper()},
        {"status": "failed"},
        {"event": "memory_defense.triggered"},
        {"event": "retain.completed"},
        {"event": "mental_model.refreshed"},
    ):
        assert verify({**EVENT, **changes}) is None
    assert verify({**EVENT, "event": "mental_model.refreshed"}, pages=True)
    assert verify(EVENT, trigger="retain.completed") is None
    retain = {**EVENT, "event": "retain.completed"}
    assert verify(retain, trigger="retain.completed")
    with pytest.raises(ValueError):
        verify(EVENT, trigger="memory_defense.triggered")


def test_requires_fresh_signed_raw_body():
    raw = json.dumps(EVENT).encode()
    for header in (
        "",
        sign(raw, -400),
        sign(raw, 400),
        sign(raw, key=b"wrong"),
        sign(raw + b" "),
        "sha256=" + hmac.digest(KEY, raw, "sha256").hex(),
        sign(raw) + "," + sign(raw),
    ):
        with pytest.raises(PermissionError):
            verify_completion(raw, header, bank=BANK, secret=KEY)


@pytest.mark.parametrize(
    "raw",
    [
        b" ",
        b"[]",
        b"{}",
        b'{"event_id": "private document text"}',
        b'{"bank_id":"other",' + json.dumps(EVENT).encode()[1:],
        json.dumps({**EVENT, "event_id": "invalid"}).encode(),
        json.dumps({**EVENT, "status": 1}).encode(),
        b"\xff",
        b"[" * 1500,
        b"x" * 65537,
    ],
)
def test_refuses_invalid_signed_envelopes(raw):
    with pytest.raises(ValueError) as err:
        verify_completion(raw, sign(raw), bank=BANK, secret=KEY)
    assert "private document text" not in str(err.value)
