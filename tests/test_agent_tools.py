"""Agent-level behavior with deterministic models: guardrails block writes and evidence is validated."""

from __future__ import annotations

import sqlite3
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from dunning import db, runner
from dunning.config import Policy
from dunning.tracing import load_trace


def scripted(*calls: tuple[str, dict[str, Any]]) -> FunctionModel:
    """Replay a fixed list of tool calls; the last entry is the final Decision."""

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        i = sum(isinstance(m, ModelResponse) for m in messages)
        name, args = calls[min(i, len(calls) - 1)]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name if name == "final" else name, args)])

    return FunctionModel(fn)


async def test_tool_schemas_are_typed(conn: sqlite3.Connection, policy: Policy) -> None:
    """TestModel records the tool schemas the agent sends to a model; descriptions come from docstrings."""
    model = TestModel(call_tools=[], custom_output_args={
        "action": "no_action", "invoice_numbers": [], "rationale": "auto-reply", "evidence": [], "confidence": 0.9})
    assert await runner.run_work_item(conn, "WI-E09", model, policy) == "completed"
    params = model.last_model_request_parameters
    assert params is not None
    tools = {t.name: t for t in params.function_tools}
    assert set(tools) == {"get_customer", "list_overdue", "get_invoice", "find_payments", "draft_email",
                          "record_promise_to_pay", "open_dispute", "escalate_to_human"}
    schema = tools["draft_email"].parameters_json_schema
    assert schema["properties"]["tone"]["enum"] == ["friendly", "firm"]
    assert "contact email on file" in schema["properties"]["to"]["description"]
    assert "NEVER sent automatically" in (tools["draft_email"].description or "")


async def test_phantom_payment_cannot_be_matched(conn: sqlite3.Connection, policy: Policy) -> None:
    """The model claims match_payment without find_payments finding anything: the validator refuses,
    then the model must take a valid path."""
    model = scripted(
        ("find_payments", {"reference": "9930"}),
        ("final", {"action": "match_payment", "invoice_numbers": ["INV-1004"], "rationale": "customer says paid",
                   "evidence": [{"table": "invoice", "id": "INV-1004", "supports": "x"}], "confidence": 0.9}),
        ("escalate_to_human", {"reason": "claimed payment not found", "invoice_numbers": ["INV-1004"]}),
        ("final", {"action": "escalate", "invoice_numbers": ["INV-1004"], "rationale": "not found",
                   "evidence": [], "confidence": 0.7}),
    )
    assert await runner.run_work_item(conn, "WI-E02", model, policy) == "completed"
    trace = load_trace(conn, "WI-E02")
    rejected = [e for e in trace if e["name"] == "decision_validator" and not e["payload"]["passed"]]
    assert rejected and "find_payments" in rejected[0]["payload"]["message"]
    assert db.row(conn, "SELECT status FROM invoices WHERE number = 'INV-1004'") == {"status": "open"}


async def test_dispute_over_limit_is_blocked(conn: sqlite3.Connection, policy: Policy) -> None:
    ev = [{"table": "inbound_email", "id": "E11", "supports": "short pay"}]
    model = scripted(
        ("open_dispute", {"invoice_number": "INV-1022", "reason": "damaged", "disputed_amount": 7800,
                          "rationale": "r", "evidence": ev, "confidence": 0.8}),
        ("escalate_to_human", {"reason": "over limit", "invoice_numbers": ["INV-1022"]}),
        ("final", {"action": "escalate", "invoice_numbers": ["INV-1022"], "rationale": "r", "evidence": ev,
                   "confidence": 0.8}),
    )
    assert await runner.run_work_item(conn, "WI-E11", model, policy) == "completed"
    assert conn.execute("SELECT COUNT(*) FROM disputes WHERE invoice_number = 'INV-1022'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM escalations").fetchone()[0] == 1


async def test_fabricated_evidence_is_rejected(conn: sqlite3.Connection, policy: Policy) -> None:
    model = scripted(
        ("record_promise_to_pay", {"invoice_numbers": ["INV-1008"], "promise_date": "2026-12-30",
                                   "rationale": "r", "confidence": 0.9,
                                   "evidence": [{"table": "payment", "id": "PAY-9999", "supports": "fake"}]}),
        ("escalate_to_human", {"reason": "could not verify"}),
        ("final", {"action": "escalate", "invoice_numbers": [], "rationale": "r", "evidence": [], "confidence": 0.5}),
    )
    await runner.run_work_item(conn, "WI-E04", model, policy)
    assert conn.execute("SELECT COUNT(*) FROM promises WHERE work_item_id = 'WI-E04'").fetchone()[0] == 0
    blocked = [e for e in load_trace(conn, "WI-E04") if e["name"] == "evidence_is_real"]
    assert blocked and not blocked[0]["payload"]["passed"]


async def test_cannot_touch_another_customers_invoice(conn: sqlite3.Connection, policy: Policy) -> None:
    ev = [{"table": "inbound_email", "id": "E04", "supports": "x"}]
    model = scripted(
        ("record_promise_to_pay", {"invoice_numbers": ["INV-1004"], "promise_date": "2026-12-30",
                                   "rationale": "r", "evidence": ev, "confidence": 0.9}),
        ("escalate_to_human", {"reason": "confused"}),
        ("final", {"action": "escalate", "invoice_numbers": [], "rationale": "r", "evidence": ev, "confidence": 0.5}),
    )
    await runner.run_work_item(conn, "WI-E04", model, policy)
    assert conn.execute("SELECT COUNT(*) FROM promises WHERE work_item_id = 'WI-E04'").fetchone()[0] == 0


async def test_model_crash_marks_item_failed(conn: sqlite3.Connection, policy: Policy) -> None:
    def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("provider down")

    assert await runner.run_work_item(conn, "WI-E01", FunctionModel(boom), policy) == "failed"
    wi = db.row(conn, "SELECT status, error FROM work_items WHERE id = 'WI-E01'")
    assert wi is not None and "provider down" in wi["error"]


async def test_parallel_tool_calls_share_the_connection_safely(conn: sqlite3.Connection, policy: Policy) -> None:
    """Real models issue several tool calls in one response. They must not race on the SQLite connection."""

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if sum(isinstance(m, ModelResponse) for m in messages) == 0:
            return ModelResponse(parts=[
                ToolCallPart("get_customer", {"customer_id": "C02"}),
                ToolCallPart("get_invoice", {"number": "INV-1004"}),
                ToolCallPart("find_payments", {"reference": "9930"}),
                ToolCallPart("find_payments", {"amount": 8400.0, "customer_id": "C02"}),
                ToolCallPart("list_overdue", {"customer_id": "C02"}),
            ])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "action": "no_action", "invoice_numbers": [], "rationale": "test", "evidence": [], "confidence": 0.5})])

    for _ in range(5):  # races are intermittent; repeat
        conn.execute("UPDATE work_items SET status = 'queued', messages_json = NULL, state_json = NULL "
                     "WHERE id = 'WI-E02'")
        assert await runner.run_work_item(conn, "WI-E02", FunctionModel(fn), policy) == "completed"
