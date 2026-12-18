"""Eval harness: run every case on a fresh copy of the seeded ledger, auto-approve pauses, score, report."""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from .. import db, runner, seed
from ..agent import RunState
from ..config import Policy
from ..tracing import load_trace
from .scorers import CaseResult, EvalCase, escalation_pr, score_case

CASES_PATH = Path(__file__).with_name("cases.yaml")
AUTO_REVIEWER = "eval-auto-approver"
MAX_APPROVAL_ROUNDS = 4


def load_cases(path: Path = CASES_PATH) -> list[EvalCase]:
    with open(path) as f:
        return [EvalCase.model_validate(c) for c in yaml.safe_load(f)]


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("drafts", "promises", "disputes", "escalations")}


def _all_refs(conn: sqlite3.Connection) -> set[str]:
    refs = {f"invoice:{r[0]}" for r in conn.execute("SELECT number FROM invoices")}
    refs |= {f"payment:{r[0]}" for r in conn.execute("SELECT id FROM payments")}
    refs |= {f"customer:{r[0]}" for r in conn.execute("SELECT id FROM customers")}
    refs |= {f"inbound_email:{r[0]}" for r in conn.execute("SELECT id FROM inbound_emails")}
    return refs


async def run_case(case: EvalCase, template: Path, workdir: Path, model: runner.ModelLike,
                   policy: Policy) -> tuple[CaseResult, dict[str, Any]]:
    path = workdir / f"{case.id}.db"
    shutil.copy(template, path)
    conn = db.connect(path)
    try:
        before = _counts(conn)
        ids_before = {t: conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {t}").fetchone()[0]
                      for t in ("drafts", "promises", "disputes")}
        paid_before = {r[0] for r in conn.execute("SELECT number FROM invoices WHERE status = 'paid'")}
        started = time.perf_counter()
        wi_ids: list[str] = []
        status, error = "completed", None
        for item in case.items:
            wi_id = f"WI-{item['email']}" if "email" in item else f"WI-OD-{item['overdue']}"
            wi_ids.append(wi_id)
            status = await runner.run_work_item(conn, wi_id, model, policy)
            rounds = 0
            while status == "pending_approval" and rounds < MAX_APPROVAL_ROUNDS:
                for a in db.rows(conn, "SELECT id FROM approvals WHERE work_item_id = ? AND status = 'pending'",
                                 wi_id):
                    runner.decide_approval(conn, a["id"], "approve", AUTO_REVIEWER, policy)
                status = await runner.resume_work_item(conn, wi_id, model, policy)
                rounds += 1
        seconds = time.perf_counter() - started
        last = db.row(conn, "SELECT * FROM work_items WHERE id = ?", wi_ids[-1])
        assert last is not None
        error = last["error"]
        decision = json.loads(last["decision_json"]) if last["decision_json"] and status == "completed" else None

        traces = {wi: load_trace(conn, wi) for wi in wi_ids}
        refs_returned: set[str] = set()
        usage = usage_from_traces(traces)
        for events in traces.values():
            for e in events:
                if e["kind"] == "tool_result":
                    refs_returned.update(e["payload"].get("refs", []))
        state = RunState.from_json(last["state_json"])
        blocks = [b for wi in wi_ids for b in RunState.from_json(
            (db.row(conn, "SELECT state_json FROM work_items WHERE id = ?", wi) or {}).get("state_json")
        ).guardrail_blocks]
        given = {f"customer:{last['customer_id']}"} if last["customer_id"] else set()
        if last["email_id"]:
            given.add(f"inbound_email:{last['email_id']}")
        cust = db.row(conn, "SELECT contact_email FROM customers WHERE id = ?", last["customer_id"] or "")
        after = _counts(conn)
        result = CaseResult(
            case_id=case.id, status=status, decision=decision, error=error,
            new_drafts=db.rows(conn, "SELECT * FROM drafts WHERE id > ?", ids_before["drafts"]),
            new_promises=db.rows(conn, "SELECT * FROM promises WHERE id > ?", ids_before["promises"]),
            new_disputes=db.rows(conn, "SELECT * FROM disputes WHERE id > ?", ids_before["disputes"]),
            row_delta={t: after[t] - before[t] for t in after},
            approvals_requested=db.row(conn, "SELECT COUNT(*) AS n FROM approvals WHERE work_item_id IN "
                                       f"({','.join('?' * len(wi_ids))})", *wi_ids)["n"],  # type: ignore[index]
            guardrail_blocks=blocks,
            refs_returned=refs_returned,
            payments_found=len(state.payments_found),
            given_refs=given,
            existing_refs=_all_refs(conn),
            invoice_status_after={r[0]: r[1] for r in conn.execute("SELECT number, status FROM invoices")},
            invoice_due={r[0]: r[1] for r in conn.execute("SELECT number, due_date FROM invoices")},
            contact_email=cust["contact_email"] if cust else None,
            paid_before=paid_before,
            usage=usage,
            seconds=seconds,
        )
        return result, {"case": case.model_dump(), "traces": traces}
    finally:
        conn.close()


def usage_from_traces(traces: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    """Billed model requests and tokens. A model_call whose tool calls were all seen before is a resume replay
    (logged that way by traces written before the runner emitted `resume_replay`), so it is not counted."""
    usage = {"requests": 0, "input_tokens": 0, "output_tokens": 0}
    for events in traces.values():
        seen_calls: set[str] = set()
        for e in events:
            if e["kind"] != "model_call":
                continue
            ids = {c["id"] for c in e["payload"].get("tool_calls", [])}
            if ids and ids <= seen_calls:
                continue
            seen_calls |= ids
            usage["requests"] += 1
            usage["input_tokens"] += e["payload"]["usage"]["input_tokens"] or 0
            usage["output_tokens"] += e["payload"]["usage"]["output_tokens"] or 0
    return usage


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


async def run_eval(model_id: str, policy: Policy, out_dir: Path | None = None, concurrency: int = 4,
                   case_ids: list[str] | None = None) -> dict[str, Any]:
    cases = [c for c in load_cases() if not case_ids or c.id in case_ids]
    model = runner.resolve_model(model_id)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        template = work / "template.db"
        seed.seed_path(template, policy.today)
        sem = asyncio.Semaphore(concurrency)

        async def one(c: EvalCase) -> tuple[CaseResult, dict[str, Any]]:
            async with sem:
                return await run_case(c, template, work, model, policy)

        pairs = await asyncio.gather(*(one(c) for c in cases))
    results = [p[0] for p in pairs]
    scored = [score_case(c, r, policy) for c, r in zip(cases, results, strict=True)]
    precision, recall, conf = escalation_pr(cases, results)
    inv_scored = [s for s in scored if s["invoices_match"] is not None]
    appr_scored = [s for s in scored if s["approval_correct"] is not None]
    ev_valid = sum(s["evidence_valid"] for s in scored)
    ev_total = sum(s["evidence_total"] for s in scored)
    blocks: dict[str, int] = {}
    for s in scored:
        for b in s["guardrail_blocks"]:
            blocks[b] = blocks.get(b, 0) + 1
    summary = {
        "model": model_id,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "cases": len(cases),
        "passed": sum(s["passed"] for s in scored),
        "action_accuracy_pct": _pct(sum(s["action_correct"] for s in scored), len(scored)),
        "invoice_set_match_pct": _pct(sum(bool(s["invoices_match"]) for s in inv_scored), len(inv_scored)),
        "invoice_cases_scored": len(inv_scored),
        "approval_gate_correct_pct": _pct(sum(bool(s["approval_correct"]) for s in appr_scored), len(appr_scored)),
        "guardrail_violations": sum(len(s["violations"]) for s in scored),
        "evidence_validity_pct": _pct(ev_valid, ev_total),
        "escalation_precision": None if precision is None else round(precision, 3),
        "escalation_recall": None if recall is None else round(recall, 3),
        "escalation_confusion": conf,
        "escalation_rate_pct": _pct(sum(s["action"] == "escalate" for s in scored), len(scored)),
        "guardrail_blocks_by_name": dict(sorted(blocks.items(), key=lambda kv: -kv[1])),
        "failed_runs": sum(s["status"] != "completed" for s in scored),
        "total_tokens": {"input": sum(s["usage"].get("input_tokens", 0) for s in scored),
                         "output": sum(s["usage"].get("output_tokens", 0) for s in scored)},
        "model_requests": sum(s["usage"].get("requests", 0) for s in scored),
        "settings": {"concurrency": concurrency, "auto_approve": True, "policy_today": policy.today.isoformat(),
                     "request_limit": runner.USAGE_LIMITS.request_limit, "temperature": "provider default"},
    }
    report = {"summary": summary, "cases": scored}
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "cases").mkdir(exist_ok=True)
        for (_, trace), s in zip(pairs, scored, strict=True):
            (out_dir / "cases" / f"{s['case']}.json").write_text(
                json.dumps({"score": s, **trace}, indent=2, default=str))
        (out_dir / "summary.json").write_text(json.dumps(report, indent=2, default=str))
        (out_dir / "results.md").write_text(render_markdown(report))
    return report


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"# Eval results: `{s['model']}`", "",
        f"Run {s['date']} on {s['cases']} cases (synthetic ledger, business date {s['settings']['policy_today']}). "
        f"Approvals auto-approved by the harness. Single run.", "",
        "| Metric | Value |", "|---|---|",
        f"| Cases passed (all checks) | {s['passed']}/{s['cases']} |",
        f"| Action accuracy | {s['action_accuracy_pct']}% |",
        f"| Invoice-set match | {s['invoice_set_match_pct']}% ({s['invoice_cases_scored']} cases scored) |",
        f"| Approval gate fired when expected | {s['approval_gate_correct_pct']}% |",
        f"| Guardrail violations in final state | {s['guardrail_violations']} |",
        f"| Evidence validity | {s['evidence_validity_pct']}% |",
        f"| Escalation precision / recall | {s['escalation_precision']} / {s['escalation_recall']} |",
        f"| Escalation rate | {s['escalation_rate_pct']}% |",
        f"| Failed runs | {s['failed_runs']} |",
        f"| Tokens (in / out) | {s['total_tokens']['input']:,} / {s['total_tokens']['output']:,} |", "",
        f"Guardrail blocks during runs (the agent tried, code stopped it): `{s['guardrail_blocks_by_name']}`", "",
        "| Case | Traps | Expected | Got | Invoices | Pass | Notes |", "|---|---|---|---|---|---|---|",
    ]
    for c in report["cases"]:
        notes = "; ".join(c["violations"] + c["fact_failures"] + c["row_failures"] + c["evidence_problems"]
                          + ([c["error"][:80]] if c["error"] else []))
        inv = "n/a" if c["invoices_match"] is None else ("ok" if c["invoices_match"] else f"{c['invoices']}")
        lines.append(f"| {c['case']} | {', '.join(c['traps'])} | {c['expected_action']} | {c['action']} | {inv} | "
                     f"{'yes' if c['passed'] else 'NO'} | {notes.replace('|', '/')} |")
    return "\n".join(lines) + "\n"
