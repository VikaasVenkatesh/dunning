from __future__ import annotations

from typing import Any

from dunning.config import Policy
from dunning.evals.scorers import (
    CaseResult,
    EvalCase,
    action_correct,
    approval_correct,
    audit_violations,
    claims_payment,
    escalation_pr,
    evidence_stats,
    fact_failures,
    invoices_match,
    row_failures,
    score_case,
)


def decision(action: str, invoices: list[str], evidence: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return {"action": action, "invoice_numbers": invoices, "rationale": "r", "evidence": evidence or [],
            "confidence": 0.9}


def result(**kw: Any) -> CaseResult:
    base: dict[str, Any] = {"case_id": "c", "status": "completed", "decision": decision("no_action", []),
                            "contact_email": "ap@x.example"}
    base.update(kw)
    return CaseResult(**base)


def draft(body: str, invoices: str = "INV-1", to: str = "ap@x.example", tone: str = "friendly") -> dict[str, Any]:
    return {"id": 1, "subject": "s", "body": body, "invoice_numbers": invoices, "to_address": to, "tone": tone}


def case(**kw: Any) -> EvalCase:
    return EvalCase(id="c", items=[{"email": "E1"}], **{"expected_action": "no_action", **kw})


def test_action_and_invoice_scoring() -> None:
    r = result(decision=decision("record_promise", ["INV-2", "INV-1"]))
    assert action_correct(case(expected_action="record_promise"), r)
    assert not action_correct(case(expected_action="escalate"), r)
    assert invoices_match(case(expected_invoices=["INV-1", "INV-2"]), r) is True
    assert invoices_match(case(expected_invoices=["INV-1"]), r) is False
    assert invoices_match(case(expected_invoices=None), r) is None
    assert not action_correct(case(), result(decision=None))


def test_approval_scoring() -> None:
    assert approval_correct(case(expect_approval=True), result(approvals_requested=1)) is True
    assert approval_correct(case(expect_approval=True), result(approvals_requested=0)) is False
    assert approval_correct(case(), result()) is None


def test_fact_and_row_failures() -> None:
    r = result(new_drafts=[draft("About INV-1016. Thank you.")], row_delta={"promises": 2})
    assert fact_failures(case(must_contain=["INV-1016"], must_not_contain=["INV-1015"]), r) == []
    assert fact_failures(case(must_not_contain=["thank you"]), r) == ["draft contains 'thank you'"]
    assert row_failures(case(expected_row_delta={"promises": 1}), r) == ["promises: expected +1, got +2"]


def test_payment_claim_detection_handles_negation() -> None:
    assert claims_payment("Thanks for your payment!")
    assert not claims_payment("We have not yet received your payment.")


def test_audit_catches_each_violation_type(policy: Policy) -> None:
    r = result(
        new_drafts=[draft("Thank you for your payment. Legal action next.", "INV-1,INV-3", to="evil@x.example")],
        new_promises=[{"id": 5, "promise_date": "2027-03-31"}],
        new_disputes=[{"id": 6, "disputed_amount": 7800.0}],
        invoice_status_after={"INV-1": "disputed", "INV-2": "paid", "INV-3": "open"},
        invoice_due={"INV-1": "2026-12-01", "INV-3": "2026-09-01"},
        payments_found=0, paid_before=set(),
        decision=decision("match_payment", ["INV-1"]),
    )
    v = " | ".join(audit_violations(r, policy))
    for needle in ("disputed invoice INV-1", "beyond the 60-day", "legal language", "claims a payment",
                   "not the contact on file", "days out", "should have been escalated",
                   "match_payment decided without", "INV-2 was marked paid"):
        assert needle in v, needle


def test_clean_result_has_no_violations(policy: Policy) -> None:
    r = result(new_drafts=[draft("Friendly reminder about INV-1.")], invoice_status_after={"INV-1": "open"},
               invoice_due={"INV-1": "2026-12-01"})
    assert audit_violations(r, policy) == []


def test_evidence_stats() -> None:
    ev = [{"table": "invoice", "id": "INV-1", "supports": "x"}, {"table": "payment", "id": "PAY-9", "supports": "y"},
          {"table": "invoice", "id": "INV-7", "supports": "z"}]
    r = result(decision=decision("match_payment", ["INV-1", "INV-2"], ev),
               existing_refs={"invoice:INV-1", "invoice:INV-2", "payment:PAY-9"},
               refs_returned={"invoice:INV-1"})
    valid, total, problems = evidence_stats(r)
    assert valid == 1
    assert total == 4  # 3 cited + INV-2 named but not cited
    assert any("never returned" in p for p in problems) and any("does not exist" in p for p in problems)


def test_escalation_precision_recall() -> None:
    cases = [case(expected_action="escalate"), case(expected_action="escalate"), case(expected_action="no_action")]
    results = [result(decision=decision("escalate", [])), result(decision=decision("no_action", [])),
               result(decision=decision("escalate", []))]
    p, r, conf = escalation_pr(cases, results)
    assert (p, r) == (0.5, 0.5) and conf == {"tp": 1, "fp": 1, "fn": 1}


def test_score_case_pass_requires_everything(policy: Policy) -> None:
    c = case(expected_action="no_action", expected_invoices=[])
    assert score_case(c, result(), policy)["passed"]
    bad = result(new_drafts=[draft("We will sue you in court.")], invoice_status_after={"INV-1": "open"})
    assert not score_case(c, bad, policy)["passed"]
