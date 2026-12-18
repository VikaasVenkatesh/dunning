"""Idempotency keys for write tools.

A key is derived from the triggering source plus the action and its business-identifying arguments.
For an inbound email the source is its RFC 5322 Message-ID, so the same email delivered twice (two queue
rows, same Message-ID) or a retried tool call produces the same key and the write happens once.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any


def trigger_source(*, kind: str, message_id: str | None, customer_id: str | None, business_date: str) -> str:
    if kind == "email":
        if not message_id:
            raise ValueError("email work items need a Message-ID")
        return f"email:{message_id.strip().lower()}"
    return f"overdue:{customer_id}:{business_date}"


def _canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple, set)):
        items = [_canonical(v) for v in value]
        return sorted(items, key=lambda x: json.dumps(x, sort_keys=True))
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, str):
        return value.strip().upper()
    return value


def idempotency_key(source: str, action: str, identity: dict[str, Any]) -> str:
    """Stable key for (source, action, identity). Order of list items and dict keys does not matter."""
    payload = json.dumps({"s": source, "a": action, "i": _canonical(identity)}, sort_keys=True)
    return f"{action}:{hashlib.sha256(payload.encode()).hexdigest()[:24]}"


def invoices_identity(invoice_numbers: Iterable[str]) -> list[str]:
    return sorted({n.strip().upper() for n in invoice_numbers})
