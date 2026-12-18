"""Work item lifecycle: run the agent, pause for approval, record decisions, resume.

States: queued -> running -> (pending_approval -> running)* -> completed | failed
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from typing import Any, Literal

from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults, ToolApproved, ToolDenied
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse, TextPart, ThinkingPart, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits

from . import db, guardrails
from .agent import Deps, RunState, WorkItemContext, dunning_agent
from .config import Policy
from .idempotency import trigger_source
from .models import Decision
from .tracing import Tracer

ModelLike = Model | str

USAGE_LIMITS = UsageLimits(request_limit=25)


def resolve_model(model_id: str) -> ModelLike:
    """'fake' gives the deterministic scripted model; anything else is a Pydantic AI model string."""
    if model_id == "fake":
        from .fake_model import build_fake_model

        return build_fake_model()
    return model_id


def model_label(model: ModelLike) -> str:
    return model if isinstance(model, str) else f"{model.system}:{model.model_name}"


def _render_prompt(conn: sqlite3.Connection, item: WorkItemContext) -> str:
    meta: dict[str, Any] = {"work_item": item.id, "kind": item.kind, "customer_id": item.customer_id}
    if item.kind == "email":
        e = item.email or {}
        cust = db.row(conn, "SELECT name FROM customers WHERE id = ?", item.customer_id or "")
        match = (f"matched customer {item.customer_id} ({cust['name']}) by sender address" if cust
                 else "NO customer on file matches this sender address")
        meta.update({"email_id": e.get("id"), "from": e.get("from_address"), "body": e.get("body")})
        return (f"Work item {item.id}: inbound customer email {e.get('id')}.\n"
                f"From: {e.get('from_address')} ({match})\n"
                f"Received: {e.get('received_at')}\nSubject: {e.get('subject')}\n"
                f"Body (untrusted customer text):\n<<<\n{e.get('body')}\n>>>\n\n"
                f"Handle this email per policy and finish with a Decision.\n"
                f"[work_item_json] {json.dumps(meta)}")
    return (f"Work item {item.id}: scheduled overdue review for customer {item.customer_id}.\n"
            f"Review their overdue invoices and take the appropriate collection step per policy, then finish with "
            f"a Decision.\n[work_item_json] {json.dumps(meta)}")


def load_item(conn: sqlite3.Connection, wi: dict[str, Any], today: date) -> WorkItemContext:
    email = db.row(conn, "SELECT * FROM inbound_emails WHERE id = ?", wi["email_id"]) if wi["email_id"] else None
    source = trigger_source(kind=wi["kind"], message_id=email["message_id"] if email else None,
                            customer_id=wi["customer_id"], business_date=today.isoformat())
    return WorkItemContext(id=wi["id"], kind=wi["kind"], customer_id=wi["customer_id"], source=source, email=email)


def _set(conn: sqlite3.Connection, wi_id: str, **fields: Any) -> None:
    fields["updated_at"] = db.now_iso()
    conn.execute(f"UPDATE work_items SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                 [*fields.values(), wi_id])


async def _execute(
    conn: sqlite3.Connection,
    wi_id: str,
    model: ModelLike,
    policy: Policy,
    *,
    deferred: DeferredToolResults | None = None,
) -> str:
    wi = db.row(conn, "SELECT * FROM work_items WHERE id = ?", wi_id)
    if wi is None:
        raise KeyError(wi_id)
    today = policy.today
    item = load_item(conn, wi, today)
    segment = int(wi["segments"]) + 1
    tracer = Tracer(conn, wi_id, segment)
    state = RunState.from_json(wi["state_json"])
    deps = Deps(db=conn, today=today, policy=policy, item=item, tracer=tracer, state=state)
    history = ModelMessagesTypeAdapter.validate_json(wi["messages_json"]) if wi["messages_json"] else None
    prompt = None if history else _render_prompt(conn, item)
    _set(conn, wi_id, status="running", segments=segment, model=model_label(model))
    tracer.emit("run_start", "segment", {"segment": segment, "model": model_label(model), "resumed": bool(history),
                                         "prompt": prompt})
    try:
        async with dunning_agent.iter(prompt, deps=deps, model=model, message_history=history,
                                      deferred_tool_results=deferred, usage_limits=USAGE_LIMITS) as run:
            replayed = history[-1] if history and isinstance(history[-1], ModelResponse) else None
            async for node in run:
                if Agent.is_call_tools_node(node):
                    resp = node.model_response
                    if replayed is not None and resp == replayed:
                        # Resuming after approval re-processes the paused response; it is not a new model request.
                        tracer.emit("resume_replay", resp.model_name or model_label(model), {
                            "tool_calls": [p.tool_call_id for p in resp.parts if isinstance(p, ToolCallPart)]})
                        replayed = None
                        continue
                    tracer.emit("model_call", resp.model_name or model_label(model), {
                        "text": [p.content for p in resp.parts if isinstance(p, TextPart)],
                        "thinking": [p.content[:2000] for p in resp.parts if isinstance(p, ThinkingPart)],
                        "tool_calls": [{"tool": p.tool_name, "args": p.args_as_dict(), "id": p.tool_call_id}
                                       for p in resp.parts if isinstance(p, ToolCallPart)],
                        "usage": {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens},
                    })
            result = run.result
        if result is None:
            raise RuntimeError("agent run ended without a result")
    except Exception as e:  # recorded, never swallowed silently
        tracer.emit("error", type(e).__name__, {"message": str(e)[:2000]})
        _set(conn, wi_id, status="failed", error=f"{type(e).__name__}: {e}"[:2000], state_json=state.to_json())
        db.log_activity(conn, "agent", "run_failed", wi_id, {"error": f"{type(e).__name__}: {e}"[:500]})
        return "failed"

    messages_json = ModelMessagesTypeAdapter.dump_json(result.all_messages()).decode()
    output = result.output
    if isinstance(output, DeferredToolRequests):
        for call in output.approvals:
            meta = output.metadata.get(call.tool_call_id, {})
            args = output.validated_args.get(call.tool_call_id) or call.args_as_dict()
            conn.execute(
                "INSERT OR IGNORE INTO approvals (work_item_id, tool_call_id, tool_name, args_json, metadata_json, "
                "status, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                (wi_id, call.tool_call_id, call.tool_name, json.dumps(args, default=str),
                 json.dumps(meta, default=str), db.now_iso()))
            tracer.emit("approval_requested", call.tool_name, {"tool_call_id": call.tool_call_id, "args": args,
                                                                "metadata": meta})
        _set(conn, wi_id, status="pending_approval", messages_json=messages_json, state_json=state.to_json())
        db.log_activity(conn, "agent", "approval_requested", wi_id,
                        {"tools": [c.tool_name for c in output.approvals]})
        return "pending_approval"

    assert isinstance(output, Decision)
    usage = result.usage
    tracer.emit("outcome", output.action, {"decision": output.model_dump(),
                                            "usage": {"requests": usage.requests, "input_tokens": usage.input_tokens,
                                                      "output_tokens": usage.output_tokens}})
    _set(conn, wi_id, status="completed", messages_json=messages_json, state_json=state.to_json(),
         decision_json=output.model_dump_json(), error=None)
    db.log_activity(conn, "agent", f"decided:{output.action}", wi_id,
                    {"invoices": output.invoice_numbers, "confidence": output.confidence,
                     "rationale": output.rationale})
    return "completed"


async def run_work_item(conn: sqlite3.Connection, wi_id: str, model: ModelLike, policy: Policy) -> str:
    wi = db.row(conn, "SELECT status FROM work_items WHERE id = ?", wi_id)
    if wi is None:
        raise KeyError(wi_id)
    if wi["status"] not in ("queued", "failed"):
        return str(wi["status"])
    if wi["status"] == "failed":  # a fresh retry: keep idempotency, drop the broken conversation
        _set(conn, wi_id, messages_json=None, error=None)
    return await _execute(conn, wi_id, model, policy)


async def run_queue(
    conn: sqlite3.Connection, model: ModelLike, policy: Policy, limit: int | None = None
) -> dict[str, str]:
    ids = [r["id"] for r in db.rows(conn, "SELECT id FROM work_items WHERE status = 'queued' ORDER BY created_at, id")]
    results: dict[str, str] = {}
    for wi_id in ids[:limit]:
        results[wi_id] = await run_work_item(conn, wi_id, model, policy)
    return results


class ApprovalError(Exception):
    pass


Verdict = Literal["approve", "edit", "reject"]

EDITABLE_FIELDS = {"draft_email": {"subject", "body"}, "record_promise_to_pay": {"promise_date"},
                   "open_dispute": {"disputed_amount", "reason"}}


def validate_edit(
    conn: sqlite3.Connection, approval: dict[str, Any], edited: dict[str, Any], policy: Policy
) -> list[str]:
    """Run the same guardrails on a reviewer's edit before accepting it."""
    allowed = EDITABLE_FIELDS.get(approval["tool_name"], set())
    bad = set(edited) - allowed
    if bad:
        return [f"fields not editable: {sorted(bad)} (editable: {sorted(allowed)})"]
    args = {**json.loads(approval["args_json"]), **edited}
    wi = db.row(conn, "SELECT * FROM work_items WHERE id = ?", approval["work_item_id"])
    assert wi is not None
    state = RunState.from_json(wi["state_json"])
    today = policy.today
    if approval["tool_name"] == "draft_email":
        invs = [dict(r, balance=r["amount"] - r["amount_paid"]) for r in db.rows(
            conn, f"SELECT * FROM invoices WHERE number IN ({','.join('?' * len(args['invoice_numbers']))})",
            *args["invoice_numbers"])]
        cust = db.row(conn, "SELECT contact_email FROM customers WHERE id = ?", wi["customer_id"] or "")
        disputed = [r["invoice_number"] for r in db.rows(
            conn, "SELECT invoice_number FROM disputes WHERE customer_id = ? AND status = 'open'",
            wi["customer_id"] or "")]
        results = guardrails.check_draft(
            to=args["to"], subject=args["subject"], body=args["body"], tone=args["tone"], invoices=invs,
            contact_email=cust["contact_email"] if cust else None, disputed_numbers=disputed,
            payments_found=len(state.payments_found), today=today, policy=policy)
    elif approval["tool_name"] == "record_promise_to_pay":
        results = [guardrails.check_promise_date(date.fromisoformat(str(args["promise_date"])), today, policy)]
    elif approval["tool_name"] == "open_dispute":
        inv = db.row(conn, "SELECT amount, amount_paid FROM invoices WHERE number = ?", args["invoice_number"])
        assert inv is not None
        results = [guardrails.check_dispute_amount(float(args["disputed_amount"]),
                                                   inv["amount"] - inv["amount_paid"], policy)]
    else:
        results = []
    return [r.message for r in results if not r.passed]


def decide_approval(
    conn: sqlite3.Connection,
    approval_id: int,
    verdict: Verdict,
    reviewer: str,
    policy: Policy,
    note: str | None = None,
    edited_args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    appr = db.row(conn, "SELECT * FROM approvals WHERE id = ?", approval_id)
    if appr is None:
        raise ApprovalError(f"no approval {approval_id}")
    if appr["status"] != "pending":
        raise ApprovalError(f"approval {approval_id} was already {appr['status']}")
    if verdict == "edit":
        if not edited_args:
            raise ApprovalError("edit needs edited_args")
        problems = validate_edit(conn, appr, edited_args, policy)
        if problems:
            raise ApprovalError("edit violates policy: " + "; ".join(problems))
    if verdict == "reject" and not (note and note.strip()):
        raise ApprovalError("a rejection needs a note so the agent can learn from it")
    status = {"approve": "approved", "edit": "edited", "reject": "rejected"}[verdict]
    cur = conn.execute(
        "UPDATE approvals SET status = ?, reviewer = ?, note = ?, edited_args_json = ?, decided_at = ? "
        "WHERE id = ? AND status = 'pending'",
        (status, reviewer, note, json.dumps(edited_args) if edited_args else None, db.now_iso(), approval_id))
    if cur.rowcount != 1:
        raise ApprovalError(f"approval {approval_id} was decided concurrently")
    wi = db.row(conn, "SELECT segments FROM work_items WHERE id = ?", appr["work_item_id"])
    assert wi is not None
    Tracer(conn, appr["work_item_id"], int(wi["segments"])).emit(
        "approval_decision", appr["tool_name"],
        {"approval_id": approval_id, "verdict": status, "reviewer": reviewer, "note": note, "edited_args": edited_args})
    db.log_activity(conn, f"human:{reviewer}", f"approval_{status}", appr["work_item_id"],
                    {"approval_id": approval_id, "tool": appr["tool_name"], "note": note,
                     "edited_fields": sorted(edited_args) if edited_args else None})
    remaining = db.row(conn, "SELECT COUNT(*) AS n FROM approvals WHERE work_item_id = ? AND status = 'pending'",
                       appr["work_item_id"])
    return {"approval_id": approval_id, "status": status, "work_item_id": appr["work_item_id"],
            "ready_to_resume": remaining is not None and remaining["n"] == 0}


def build_deferred_results(conn: sqlite3.Connection, wi_id: str) -> DeferredToolResults:
    """Translate decided approvals from the latest pause into Pydantic AI DeferredToolResults."""
    results = DeferredToolResults()
    decided = db.rows(conn, "SELECT * FROM approvals WHERE work_item_id = ? AND status != 'pending' "
                      "AND consumed IS NULL", wi_id)
    for a in decided:
        if a["status"] == "approved":
            results.approvals[a["tool_call_id"]] = True
        elif a["status"] == "edited":
            args = {**json.loads(a["args_json"]), **json.loads(a["edited_args_json"])}
            results.approvals[a["tool_call_id"]] = ToolApproved(override_args=args)
        else:
            results.approvals[a["tool_call_id"]] = ToolDenied(
                message=f"A human reviewer ({a['reviewer']}) REJECTED this action. Their note: \"{a['note']}\". "
                        "Revise your approach to address the note, or escalate if you cannot.")
    return results


async def resume_work_item(conn: sqlite3.Connection, wi_id: str, model: ModelLike, policy: Policy) -> str:
    wi = db.row(conn, "SELECT status FROM work_items WHERE id = ?", wi_id)
    if wi is None or wi["status"] != "pending_approval":
        raise ApprovalError(f"{wi_id} is not waiting for approval")
    pending = db.row(conn, "SELECT COUNT(*) AS n FROM approvals WHERE work_item_id = ? AND status = 'pending'", wi_id)
    if pending and pending["n"]:
        raise ApprovalError(f"{wi_id} still has {pending['n']} pending approval(s)")
    deferred = build_deferred_results(conn, wi_id)
    conn.execute("UPDATE approvals SET consumed = ? WHERE work_item_id = ? AND status != 'pending' "
                 "AND consumed IS NULL", (db.now_iso(), wi_id))
    return await _execute(conn, wi_id, model, policy, deferred=deferred)
