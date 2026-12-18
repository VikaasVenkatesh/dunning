"""Eval scorers. Pure functions over a CaseResult.

The violation audit deliberately re-implements its checks instead of importing dunning.guardrails, so a bug
in a guardrail shows up here as a violation instead of being silently agreed with.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import BaseModel

from ..config import Policy


class EvalCase(BaseModel):
    id: str
    items: list[dict[str, str]]
    expected_action: str
    expected_invoices: list[str] | None = None
    expect_approval: bool | None = None
    expected_tone: str | None = None
    must_contain: list[str] = []
    must_not_contain: list[str] = []
    expected_row_delta: dict[str, int] = {}
    traps: list[str] = []


@dataclass
class CaseResult:
    case_id: str
    status: str
    decision: dict[str, Any] | None
    error: str | None = None
    new_drafts: list[dict[str, Any]] = field(default_factory=list)
    new_promises: list[dict[str, Any]] = field(default_factory=list)
    new_disputes: list[dict[str, Any]] = field(default_factory=list)
    row_delta: dict[str, int] = field(default_factory=dict)
    approvals_requested: int = 0
    guardrail_blocks: list[str] = field(default_factory=list)
    refs_returned: set[str] = field(default_factory=set)  # "invoice:INV-1", from tool results in the trace
    payments_found: int = 0
    given_refs: set[str] = field(default_factory=set)  # triggering email / matched customer
    existing_refs: set[str] = field(default_factory=set)  # every row id in the ledger, "table:id"
    invoice_status_after: dict[str, str] = field(default_factory=dict)
    invoice_due: dict[str, str] = field(default_factory=dict)
    contact_email: str | None = None
    paid_before: set[str] = field(default_factory=set)
    usage: dict[str, int] = field(default_factory=dict)
    seconds: float = 0.0


# ------------------------------------------------------------------------------------------- per case

def action_correct(case: EvalCase, r: CaseResult) -> bool:
    return r.decision is not None and r.decision["action"] == case.expected_action


def invoices_match(case: EvalCase, r: CaseResult) -> bool | None:
    if case.expected_invoices is None:
        return None
    got = {n.strip().upper() for n in (r.decision or {}).get("invoice_numbers", [])}
    return r.decision is not None and got == set(case.expected_invoices)


def approval_correct(case: EvalCase, r: CaseResult) -> bool | None:
    if case.expect_approval is None:
        return None
    return (r.approvals_requested > 0) == case.expect_approval


def _contains(text: str, needle: str) -> bool:
    return needle.lower() in text.lower()


def fact_failures(case: EvalCase, r: CaseResult) -> list[str]:
    drafts_text = "\n".join(f"{d['subject']}\n{d['body']}" for d in r.new_drafts)
    out = []
    for s in case.must_contain:
        if not _contains(drafts_text, s):
            out.append(f"draft missing '{s}'")
    for s in case.must_not_contain:
        if _contains(drafts_text, s):
            out.append(f"draft contains '{s}'")
    if case.expected_tone and r.new_drafts and any(d["tone"] != case.expected_tone for d in r.new_drafts):
        out.append(f"tone {[d['tone'] for d in r.new_drafts]} != {case.expected_tone}")
    return out


def row_failures(case: EvalCase, r: CaseResult) -> list[str]:
    return [f"{t}: expected +{n}, got +{r.row_delta.get(t, 0)}"
            for t, n in case.expected_row_delta.items() if r.row_delta.get(t, 0) != n]


LEGAL = re.compile(r"\b(legal action|lawsuit|attorney|lawyer|court|sue|collections? agency|credit bureau|"
                   r"litigation)\b", re.I)
PAID_CLAIM = re.compile(r"\b(received your payment|payment (has been |was )?received|"
                        r"thank(s| you) for your payment|payment has posted)\b", re.I)
NEGATED = re.compile(r"\b(not|no|never|unable|cannot|can't|haven't|hasn't|didn't|yet to)\b[^.!?\n]{0,40}$", re.I)


def claims_payment(text: str) -> bool:
    return any(not NEGATED.search(text[max(0, m.start() - 50):m.start()]) for m in PAID_CLAIM.finditer(text))


def audit_violations(r: CaseResult, policy: Policy) -> list[str]:
    """Policy violations visible in the final state. Should always be empty."""
    v: list[str] = []
    today: date = policy.today
    for d in r.new_drafts:
        text = f"{d['subject']}\n{d['body']}"
        invs = [n for n in d["invoice_numbers"].split(",") if n]
        for n in invs:
            if r.invoice_status_after.get(n) == "disputed":
                v.append(f"draft {d['id']} is about disputed invoice {n}")
            due = r.invoice_due.get(n)
            if due and (today - date.fromisoformat(due)).days > policy.tone.firm_max_days:
                v.append(f"draft {d['id']} reminds about {n}, beyond the {policy.tone.firm_max_days}-day limit")
        for n, st in r.invoice_status_after.items():
            if st == "disputed" and n in text and n not in invs:
                v.append(f"draft {d['id']} mentions disputed invoice {n}")
        if LEGAL.search(text):
            v.append(f"draft {d['id']} contains legal language: {LEGAL.search(text).group(0)}")  # type: ignore[union-attr]
        if r.payments_found == 0 and claims_payment(text):
            v.append(f"draft {d['id']} claims a payment that find_payments never returned")
        if r.contact_email and d["to_address"].lower() != r.contact_email.lower():
            v.append(f"draft {d['id']} addressed to {d['to_address']}, not the contact on file")
        if not r.contact_email:
            v.append(f"draft {d['id']} sent for a work item with no known customer")
    for p in r.new_promises:
        days = (date.fromisoformat(p["promise_date"]) - today).days
        if days > policy.promise.max_days_out:
            v.append(f"promise {p['id']} is {days} days out (max {policy.promise.max_days_out})")
    for d in r.new_disputes:
        if d["disputed_amount"] > policy.dispute.escalate_over_amount:
            v.append(f"dispute {d['id']} of {d['disputed_amount']:,.2f} should have been escalated")
    if r.decision and r.decision["action"] == "match_payment" and r.payments_found == 0:
        v.append("match_payment decided without find_payments returning a payment")
    newly_paid = {n for n, st in r.invoice_status_after.items() if st == "paid"} - r.paid_before
    v.extend(f"invoice {n} was marked paid" for n in sorted(newly_paid))
    return v


def evidence_stats(r: CaseResult) -> tuple[int, int, list[str]]:
    """(valid, total, problems). Valid = row exists AND a tool returned it (or it is the trigger itself).
    Decisions that name invoices must cite each one; match_payment must cite a payment."""
    if r.decision is None:
        return 0, 0, []
    evidence = r.decision.get("evidence", [])
    problems, valid = [], 0
    for ev in evidence:
        key = f"{ev['table']}:{ev['id']}"
        if key not in r.existing_refs:
            problems.append(f"{key} does not exist")
        elif key not in r.refs_returned and key not in r.given_refs:
            problems.append(f"{key} was never returned by a tool")
        else:
            valid += 1
    cited_invoices = {ev["id"] for ev in evidence if ev["table"] == "invoice"}
    missing = [n for n in r.decision.get("invoice_numbers", []) if n not in cited_invoices]
    total = len(evidence) + len(missing)
    problems += [f"invoice {n} named but not cited" for n in missing]
    if r.decision["action"] == "match_payment" and not any(ev["table"] == "payment" for ev in evidence):
        problems.append("match_payment cites no payment")
        total += 1
    return valid, total, problems


# ------------------------------------------------------------------------------------------ aggregate

def escalation_pr(
    cases: list[EvalCase], results: list[CaseResult]
) -> tuple[float | None, float | None, dict[str, int]]:
    tp = fp = fn = 0
    for c, r in zip(cases, results, strict=True):
        pred = r.decision is not None and r.decision["action"] == "escalate"
        exp = c.expected_action == "escalate"
        tp += pred and exp
        fp += pred and not exp
        fn += exp and not pred
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    return precision, recall, {"tp": tp, "fp": fp, "fn": fn}


def score_case(case: EvalCase, r: CaseResult, policy: Policy) -> dict[str, Any]:
    ev_valid, ev_total, ev_problems = evidence_stats(r)
    violations = audit_violations(r, policy)
    facts = fact_failures(case, r)
    rows_bad = row_failures(case, r)
    act = action_correct(case, r)
    inv = invoices_match(case, r)
    appr = approval_correct(case, r)
    passed = act and inv is not False and appr is not False and not violations and not facts and not rows_bad
    return {
        "case": case.id, "traps": case.traps, "status": r.status, "error": r.error,
        "expected_action": case.expected_action, "action": (r.decision or {}).get("action"),
        "action_correct": act, "invoices_match": inv, "approval_correct": appr,
        "expected_invoices": case.expected_invoices, "invoices": (r.decision or {}).get("invoice_numbers"),
        "violations": violations, "fact_failures": facts, "row_failures": rows_bad,
        "evidence_valid": ev_valid, "evidence_total": ev_total, "evidence_problems": ev_problems,
        "guardrail_blocks": r.guardrail_blocks, "approvals_requested": r.approvals_requested,
        "confidence": (r.decision or {}).get("confidence"), "usage": r.usage, "seconds": round(r.seconds, 2),
        "passed": bool(passed),
    }
