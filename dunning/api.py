"""FastAPI backend for the review UI."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from . import db, runner, seed
from .config import Policy, db_path, load_policy
from .guardrails import days_past_due
from .tracing import load_trace

_policy = load_policy()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    conn = db.connect(db_path())
    try:
        db.init_schema(conn)
        if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0:
            seed.seed(conn, _policy.today)
    finally:
        conn.close()
    yield


app = FastAPI(title="Dunning API", version="0.1.0", lifespan=lifespan,
              description="Collections agent with human approval. All data is synthetic.")
app.add_middleware(CORSMiddleware, allow_origins=os.environ.get("DUNNING_CORS", "http://localhost:3000").split(","),
                   allow_methods=["*"], allow_headers=["*"])

def get_policy() -> Policy:
    return _policy


def get_conn() -> Iterator[sqlite3.Connection]:
    conn = db.connect(db_path())
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[sqlite3.Connection, Depends(get_conn)]
Pol = Annotated[Policy, Depends(get_policy)]


def _model_id(requested: str | None) -> str:
    return requested or os.environ.get("DUNNING_MODEL", "fake")


# ----------------------------------------------------------------------------------------------- reads

@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "model": _model_id(None), "business_date": _policy.today.isoformat()}


def _wi_summary(conn: sqlite3.Connection, wi: dict[str, Any], today: date) -> dict[str, Any]:
    cust = db.row(conn, "SELECT id, name FROM customers WHERE id = ?", wi["customer_id"] or "")
    email = db.row(conn, "SELECT id, subject, from_address FROM inbound_emails WHERE id = ?", wi["email_id"] or "")
    decision = json.loads(wi["decision_json"]) if wi["decision_json"] else None
    return {"id": wi["id"], "kind": wi["kind"], "status": wi["status"], "customer": cust, "email": email,
            "decision": decision, "model": wi["model"], "error": wi["error"], "updated_at": wi["updated_at"]}


@app.get("/api/work-items")
def list_work_items(conn: Conn, policy: Pol, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM work_items" + (" WHERE status = ?" if status else "") + " ORDER BY id"
    return [_wi_summary(conn, wi, policy.today) for wi in db.rows(conn, sql, *([status] if status else []))]


def _approval_view(conn: sqlite3.Connection, a: dict[str, Any], today: date) -> dict[str, Any]:
    meta = json.loads(a["metadata_json"])
    args = json.loads(a["args_json"])
    wi = db.row(conn, "SELECT customer_id FROM work_items WHERE id = ?", a["work_item_id"])
    cid = (wi or {}).get("customer_id") or ""
    cust = db.row(conn, "SELECT id, name, account_owner FROM customers WHERE id = ?", cid)
    return {
        "id": a["id"], "work_item_id": a["work_item_id"], "tool": a["tool_name"], "status": a["status"],
        "action": meta.get("action"), "summary": meta.get("summary"), "amount": meta.get("amount"),
        "days_overdue": meta.get("max_days_past_due"), "confidence": meta.get("confidence"),
        "rationale": meta.get("rationale"), "evidence": meta.get("evidence", []), "args": args,
        "customer": cust, "reviewer": a["reviewer"], "note": a["note"],
        "edited_args": json.loads(a["edited_args_json"]) if a["edited_args_json"] else None,
        "created_at": a["created_at"], "decided_at": a["decided_at"],
    }


@app.get("/api/approvals")
def list_approvals(conn: Conn, policy: Pol, status: str = "pending") -> list[dict[str, Any]]:
    return [_approval_view(conn, a, policy.today)
            for a in db.rows(conn, "SELECT * FROM approvals WHERE status = ? ORDER BY id", status)]


@app.get("/api/work-items/{wi_id}")
def get_work_item(wi_id: str, conn: Conn, policy: Pol) -> dict[str, Any]:
    wi = db.row(conn, "SELECT * FROM work_items WHERE id = ?", wi_id)
    if wi is None:
        raise HTTPException(404, "no such work item")
    out = _wi_summary(conn, wi, policy.today)
    out["email"] = db.row(conn, "SELECT * FROM inbound_emails WHERE id = ?", wi["email_id"] or "")
    out["approvals"] = [_approval_view(conn, a, policy.today) for a in
                        db.rows(conn, "SELECT * FROM approvals WHERE work_item_id = ? ORDER BY id", wi_id)]
    out["trace"] = load_trace(conn, wi_id)
    out["activity"] = _activity(conn, wi_id)
    out["drafts"] = db.rows(conn, "SELECT * FROM drafts WHERE work_item_id = ?", wi_id)
    return out


@app.get("/api/work-items/{wi_id}/trace")
def get_trace(wi_id: str, conn: Conn) -> list[dict[str, Any]]:
    return load_trace(conn, wi_id)


def _activity(conn: sqlite3.Connection, wi_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    sql = "SELECT * FROM activity" + (" WHERE work_item_id = ?" if wi_id else "") + " ORDER BY id DESC LIMIT ?"
    out = db.rows(conn, sql, *([wi_id] if wi_id else []), limit)
    for r in out:
        r["details"] = json.loads(r["details"])
    return out


@app.get("/api/activity")
def activity(conn: Conn, limit: int = 500) -> list[dict[str, Any]]:
    return _activity(conn, None, limit)


@app.get("/api/invoices/{number}")
def get_invoice(number: str, conn: Conn, policy: Pol) -> dict[str, Any]:
    inv = db.row(conn, "SELECT * FROM invoices WHERE number = ?", number)
    if inv is None:
        raise HTTPException(404, "no such invoice")
    inv["balance"] = round(inv["amount"] - inv["amount_paid"], 2)
    inv["days_past_due"] = days_past_due(inv["due_date"], policy.today)
    inv["customer"] = db.row(conn, "SELECT * FROM customers WHERE id = ?", inv["customer_id"])
    inv["payments"] = db.rows(conn, "SELECT * FROM payments WHERE applied_invoice = ?", number)
    inv["disputes"] = db.rows(conn, "SELECT * FROM disputes WHERE invoice_number = ?", number)
    inv["promises"] = db.rows(conn, "SELECT * FROM promises WHERE ',' || invoice_numbers || ',' LIKE ?",
                              f"%,{number},%")
    return inv


@app.get("/api/payments/{pid}")
def get_payment(pid: str, conn: Conn) -> dict[str, Any]:
    p = db.row(conn, "SELECT * FROM payments WHERE id = ?", pid)
    if p is None:
        raise HTTPException(404, "no such payment")
    p["customer"] = db.row(conn, "SELECT * FROM customers WHERE id = ?", p["customer_id"])
    return p


@app.get("/api/customers/{cid}")
def get_customer(cid: str, conn: Conn, policy: Pol) -> dict[str, Any]:
    c = db.row(conn, "SELECT * FROM customers WHERE id = ?", cid)
    if c is None:
        raise HTTPException(404, "no such customer")
    c["invoices"] = db.rows(conn, "SELECT * FROM invoices WHERE customer_id = ? ORDER BY due_date DESC", cid)
    return c


# ---------------------------------------------------------------------------------------------- writes

class RunRequest(BaseModel):
    model: str | None = None
    limit: int | None = None
    work_item_id: str | None = None


@app.post("/api/runs")
async def run_agent(req: RunRequest, conn: Conn, policy: Pol) -> dict[str, Any]:
    model = runner.resolve_model(_model_id(req.model))
    if req.work_item_id:
        return {"results": {req.work_item_id: await runner.run_work_item(conn, req.work_item_id, model, policy)}}
    return {"results": await runner.run_queue(conn, model, policy, req.limit)}


class Verdict(BaseModel):
    reviewer: str
    note: str | None = None
    edited_args: dict[str, Any] | None = None
    resume: bool = True
    model: str | None = None


async def _decide(approval_id: int, verdict: Literal["approve", "edit", "reject"], body: Verdict,
                  conn: sqlite3.Connection, policy: Policy) -> dict[str, Any]:
    try:
        out = runner.decide_approval(conn, approval_id, verdict, body.reviewer, policy, body.note, body.edited_args)
    except runner.ApprovalError as e:
        raise HTTPException(409 if "already" in str(e) or "concurrently" in str(e) else 422, str(e)) from e
    if body.resume and out["ready_to_resume"]:
        out["work_item_status"] = await runner.resume_work_item(
            conn, out["work_item_id"], runner.resolve_model(_model_id(body.model)), policy)
    return out


@app.post("/api/approvals/{approval_id}/approve")
async def approve(approval_id: int, body: Verdict, conn: Conn, policy: Pol) -> dict[str, Any]:
    return await _decide(approval_id, "approve", body, conn, policy)


@app.post("/api/approvals/{approval_id}/edit")
async def edit(approval_id: int, body: Verdict, conn: Conn, policy: Pol) -> dict[str, Any]:
    return await _decide(approval_id, "edit", body, conn, policy)


@app.post("/api/approvals/{approval_id}/reject")
async def reject(approval_id: int, body: Verdict, conn: Conn, policy: Pol) -> dict[str, Any]:
    return await _decide(approval_id, "reject", body, conn, policy)


@app.post("/api/reset")
def reset(conn: Conn, policy: Pol) -> dict[str, Any]:
    """Re-seed the demo ledger (synthetic data)."""
    seed.seed(conn, policy.today)
    return {"ok": True}
