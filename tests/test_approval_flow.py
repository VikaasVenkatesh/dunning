"""Human-in-the-loop: pause, approve, edit, reject-with-note, and resume from where the run stopped."""

from __future__ import annotations

import json
import sqlite3

import pytest
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from dunning import db, runner
from dunning.config import Policy
from dunning.tracing import load_trace


def pending(conn: sqlite3.Connection, wi: str) -> list[dict[str, object]]:
    return db.rows(conn, "SELECT * FROM approvals WHERE work_item_id = ? AND status = 'pending'", wi)


async def test_email_pauses_then_sends_after_approval(conn: sqlite3.Connection, policy: Policy) -> None:
    model = runner.resolve_model("fake")
    assert await runner.run_work_item(conn, "WI-OD-C09", model, policy) == "pending_approval"
    assert conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0] == 0  # nothing written while paused
    (appr,) = pending(conn, "WI-OD-C09")
    meta = json.loads(str(appr["metadata_json"]))
    assert meta["action"] == "draft_reminder" and meta["rationale"] and meta["evidence"]
    out = runner.decide_approval(conn, int(str(appr["id"])), "approve", "pat", policy)
    assert out["ready_to_resume"]
    assert await runner.resume_work_item(conn, "WI-OD-C09", model, policy) == "completed"
    (draft,) = db.rows(conn, "SELECT * FROM drafts")
    assert draft["status"] == "approved_queued" and draft["invoice_numbers"] == "INV-1018,INV-1019"
    kinds = [e["kind"] for e in load_trace(conn, "WI-OD-C09")]
    assert kinds.index("approval_requested") < kinds.index("approval_decision") < kinds.index("outcome")


async def test_edit_overrides_args_and_is_guardrailed(conn: sqlite3.Connection, policy: Policy) -> None:
    model = runner.resolve_model("fake")
    await runner.run_work_item(conn, "WI-OD-C09", model, policy)
    (appr,) = pending(conn, "WI-OD-C09")
    aid = int(str(appr["id"]))
    with pytest.raises(runner.ApprovalError, match="legal"):
        runner.decide_approval(conn, aid, "edit", "pat", policy, edited_args={"body": "Pay now or face legal action."})
    with pytest.raises(runner.ApprovalError, match="not editable"):
        runner.decide_approval(conn, aid, "edit", "pat", policy, edited_args={"to": "other@x.example"})
    runner.decide_approval(conn, aid, "edit", "pat", policy,
                           edited_args={"body": "Hi, a gentle nudge on INV-1018 and INV-1019. Accounts Receivable"})
    assert await runner.resume_work_item(conn, "WI-OD-C09", model, policy) == "completed"
    (draft,) = db.rows(conn, "SELECT * FROM drafts")
    assert draft["body"].startswith("Hi, a gentle nudge")


async def test_double_decision_is_rejected(conn: sqlite3.Connection, policy: Policy) -> None:
    await runner.run_work_item(conn, "WI-OD-C09", runner.resolve_model("fake"), policy)
    (appr,) = pending(conn, "WI-OD-C09")
    runner.decide_approval(conn, int(str(appr["id"])), "approve", "pat", policy)
    with pytest.raises(runner.ApprovalError, match="already"):
        runner.decide_approval(conn, int(str(appr["id"])), "reject", "sam", policy, note="no")


async def test_reject_requires_note(conn: sqlite3.Connection, policy: Policy) -> None:
    await runner.run_work_item(conn, "WI-OD-C09", runner.resolve_model("fake"), policy)
    (appr,) = pending(conn, "WI-OD-C09")
    with pytest.raises(runner.ApprovalError, match="note"):
        runner.decide_approval(conn, int(str(appr["id"])), "reject", "pat", policy, note=" ")


def _revising_model(seen_notes: list[str]) -> FunctionModel:
    """Drafts an email; if a reviewer rejects it, redrafts using the note; then decides."""

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        returns = [p for m in messages if isinstance(m, ModelRequest) for p in m.parts if isinstance(p, ToolReturnPart)]
        drafts = [r for r in returns if r.tool_name == "draft_email"]
        names = [r.tool_name for r in returns]
        ev = [{"table": "invoice", "id": "INV-1018", "supports": "12 DPD"},
              {"table": "invoice", "id": "INV-1019", "supports": "6 DPD"}]
        if "list_overdue" not in names:
            return ModelResponse(parts=[ToolCallPart("list_overdue", {"customer_id": "C09"})])
        draft_args = {"to": "office@ironwoodprint.example", "subject": "Past due", "invoice_numbers":
                      ["INV-1018", "INV-1019"], "tone": "friendly", "rationale": "reminder", "evidence": ev,
                      "confidence": 0.8}
        if not drafts:
            return ModelResponse(parts=[ToolCallPart("draft_email", {**draft_args, "body": "Please pay."})])
        last = drafts[-1]
        if isinstance(last.content, str) and "REJECTED" in last.content:
            seen_notes.append(last.content)
            return ModelResponse(parts=[ToolCallPart("draft_email", {
                **draft_args, "body": "Hello, INV-1018 ($2,200) and INV-1019 ($1,150) are past due. Accounts "
                                      "Receivable"})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "action": "draft_reminder", "invoice_numbers": ["INV-1018", "INV-1019"], "rationale": "sent",
            "evidence": ev, "confidence": 0.8})])

    return FunctionModel(fn)


async def test_reject_note_feeds_back_into_next_attempt(conn: sqlite3.Connection, policy: Policy) -> None:
    notes: list[str] = []
    model = _revising_model(notes)
    assert await runner.run_work_item(conn, "WI-OD-C09", model, policy) == "pending_approval"
    (first,) = pending(conn, "WI-OD-C09")
    runner.decide_approval(conn, int(str(first["id"])), "reject", "pat", policy,
                           note="List each invoice with its amount.")
    assert await runner.resume_work_item(conn, "WI-OD-C09", model, policy) == "pending_approval"
    assert notes and "List each invoice with its amount." in notes[0]
    (second,) = pending(conn, "WI-OD-C09")
    assert "$2,200" in json.loads(str(second["args_json"]))["body"]
    runner.decide_approval(conn, int(str(second["id"])), "approve", "pat", policy)
    assert await runner.resume_work_item(conn, "WI-OD-C09", model, policy) == "completed"
    assert conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0] == 1


async def test_guardrail_rechecked_at_execution_time(conn: sqlite3.Connection, policy: Policy) -> None:
    """Approved, but the invoice got disputed before execution: the send must still be blocked."""
    model = runner.resolve_model("fake")
    await runner.run_work_item(conn, "WI-OD-C14", model, policy)
    (appr,) = pending(conn, "WI-OD-C14")
    conn.execute("UPDATE invoices SET status = 'disputed' WHERE number = 'INV-1029'")
    db.insert_idempotent(conn, "disputes", "test", {"work_item_id": "t", "customer_id": "C14",
                                                    "invoice_number": "INV-1029", "reason": "x",
                                                    "disputed_amount": 2300, "status": "open"})
    runner.decide_approval(conn, int(str(appr["id"])), "approve", "pat", policy)
    await runner.resume_work_item(conn, "WI-OD-C14", model, policy)
    assert conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0] == 0
    blocked = [e for e in load_trace(conn, "WI-OD-C14") if e["kind"] == "guardrail" and not e["payload"]["passed"]]
    assert any(e["name"] == "no_contact_on_disputed_invoice" for e in blocked)


async def test_resume_replay_is_not_counted_as_a_model_call(conn: sqlite3.Connection, policy: Policy) -> None:
    from dunning.evals.harness import usage_from_traces

    model = runner.resolve_model("fake")
    await runner.run_work_item(conn, "WI-OD-C09", model, policy)
    (appr,) = pending(conn, "WI-OD-C09")
    runner.decide_approval(conn, int(str(appr["id"])), "approve", "pat", policy)
    await runner.resume_work_item(conn, "WI-OD-C09", model, policy)
    trace = load_trace(conn, "WI-OD-C09")
    assert [e["kind"] for e in trace].count("resume_replay") == 1
    calls = [e for e in trace if e["kind"] == "model_call"]
    ids = [c["id"] for e in calls for c in e["payload"]["tool_calls"]]
    assert len(ids) == len(set(ids))  # no tool call is logged as a model call twice
    assert usage_from_traces({"WI-OD-C09": trace})["requests"] == len(calls)
