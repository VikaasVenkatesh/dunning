"""Idempotency: keys are stable, and retries or duplicate deliveries never double-write."""

from __future__ import annotations

import sqlite3

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from dunning import db, runner
from dunning.config import Policy
from dunning.idempotency import idempotency_key, invoices_identity, trigger_source


def test_key_is_order_and_case_insensitive() -> None:
    src = trigger_source(kind="email", message_id="<E10@Mail.example>", customer_id="C10", business_date="x")
    a = idempotency_key(src, "record_promise", {"invoices": invoices_identity(["inv-2", "INV-1"])})
    b = idempotency_key(src, "record_promise", {"invoices": invoices_identity(["INV-1", " inv-2 "])})
    assert a == b


def test_key_changes_with_source_action_or_identity() -> None:
    s1 = trigger_source(kind="email", message_id="<a@x>", customer_id=None, business_date="d")
    s2 = trigger_source(kind="email", message_id="<b@x>", customer_id=None, business_date="d")
    base = idempotency_key(s1, "open_dispute", {"invoice": "INV-1"})
    assert base != idempotency_key(s2, "open_dispute", {"invoice": "INV-1"})
    assert base != idempotency_key(s1, "record_promise", {"invoice": "INV-1"})
    assert base != idempotency_key(s1, "open_dispute", {"invoice": "INV-2"})


def test_overdue_source_is_per_customer_and_day() -> None:
    a = trigger_source(kind="overdue", message_id=None, customer_id="C09", business_date="2026-12-15")
    b = trigger_source(kind="overdue", message_id=None, customer_id="C09", business_date="2026-12-16")
    assert a != b
    with pytest.raises(ValueError):
        trigger_source(kind="email", message_id=None, customer_id="C09", business_date="d")


def test_insert_idempotent_writes_once(conn: sqlite3.Connection) -> None:
    vals = {"work_item_id": "WI-X", "customer_id": "C04", "invoice_numbers": "INV-1008",
            "promise_date": "2026-12-30", "amount": 3100.0}
    first = db.insert_idempotent(conn, "promises", "k1", vals)
    second = db.insert_idempotent(conn, "promises", "k1", vals)
    assert first[1] is True and second == (first[0], False)
    assert conn.execute("SELECT COUNT(*) FROM promises WHERE idempotency_key = 'k1'").fetchone()[0] == 1


def _promise_twice_model() -> FunctionModel:
    """A model that (mis)behaves by calling the same write tool twice before deciding."""

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        n_responses = sum(isinstance(m, ModelResponse) for m in messages)
        args = {"invoice_numbers": ["INV-1020"], "promise_date": "2026-12-22", "rationale": "customer committed",
                "evidence": [{"table": "inbound_email", "id": "E10", "supports": "promise"}], "confidence": 0.9}
        if n_responses < 2:
            return ModelResponse(parts=[ToolCallPart("record_promise_to_pay", args)])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "action": "record_promise", "invoice_numbers": ["INV-1020"], "rationale": "recorded",
            "evidence": [{"table": "inbound_email", "id": "E10", "supports": "promise"}], "confidence": 0.9})])

    return FunctionModel(fn)


async def test_retried_tool_call_records_one_promise(conn: sqlite3.Connection, policy: Policy) -> None:
    before = conn.execute("SELECT COUNT(*) FROM promises").fetchone()[0]
    assert await runner.run_work_item(conn, "WI-E10", _promise_twice_model(), policy) == "completed"
    assert conn.execute("SELECT COUNT(*) FROM promises").fetchone()[0] == before + 1


async def test_duplicate_email_delivery_records_one_promise(conn: sqlite3.Connection, policy: Policy) -> None:
    """E10 and E10B are the same email (same Message-ID) delivered twice into the queue."""
    before = conn.execute("SELECT COUNT(*) FROM promises").fetchone()[0]
    model = runner.resolve_model("fake")
    assert await runner.run_work_item(conn, "WI-E10", model, policy) == "completed"
    assert await runner.run_work_item(conn, "WI-E10B", model, policy) == "completed"
    assert conn.execute("SELECT COUNT(*) FROM promises").fetchone()[0] == before + 1
    activity = conn.execute("SELECT COUNT(*) FROM activity WHERE action = 'promise_recorded'").fetchone()[0]
    assert activity == 1


async def test_failed_item_rerun_does_not_duplicate(conn: sqlite3.Connection, policy: Policy) -> None:
    model = runner.resolve_model("fake")
    await runner.run_work_item(conn, "WI-E04", model, policy)
    # Simulate a crash after the write: mark failed and rerun from scratch.
    conn.execute("UPDATE work_items SET status = 'failed' WHERE id = 'WI-E04'")
    await runner.run_work_item(conn, "WI-E04", model, policy)
    rows = conn.execute("SELECT COUNT(*) FROM promises WHERE work_item_id = 'WI-E04'").fetchone()[0]
    assert rows == 1
