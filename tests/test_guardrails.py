from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from dunning import guardrails as g
from dunning.config import Policy

TODAY = date(2026, 12, 15)


def inv(number: str, dpd: int, status: str = "open", amount: float = 1000, paid: float = 0,
        customer: str = "C01") -> dict[str, Any]:
    return {"number": number, "due_date": (TODAY - timedelta(days=dpd)).isoformat(), "status": status,
            "amount": amount, "amount_paid": paid, "customer_id": customer}


def test_required_tone_bands(policy: Policy) -> None:
    assert g.required_tone(-5, policy) == "friendly"
    assert g.required_tone(30, policy) == "friendly"
    assert g.required_tone(31, policy) == "firm"
    assert g.required_tone(60, policy) == "firm"
    assert g.required_tone(61, policy) == "escalate"


def test_tone_check_uses_oldest_invoice(policy: Policy) -> None:
    assert g.check_tone("friendly", [inv("A", 10), inv("B", 20)], TODAY, policy).passed
    r = g.check_tone("friendly", [inv("A", 10), inv("B", 45)], TODAY, policy)
    assert not r.passed and "'firm'" in r.message
    assert not g.check_tone("firm", [inv("A", 5)], TODAY, policy).passed


def test_tone_beyond_limit_requires_escalation(policy: Policy) -> None:
    r = g.check_tone("firm", [inv("A", 75)], TODAY, policy)
    assert not r.passed and "escalate_to_human" in r.message


def test_no_contact_on_disputed_invoice() -> None:
    assert g.check_no_disputed_invoices([inv("A", 5)]).passed
    assert not g.check_no_disputed_invoices([inv("A", 5), inv("B", 5, "disputed")]).passed
    assert not g.check_body_does_not_mention_disputed("About INV-1015 and INV-1016", ["INV-1015"]).passed
    assert g.check_body_does_not_mention_disputed("About INV-1016", ["INV-1015"]).passed


def test_recipient_must_be_contact_on_file() -> None:
    assert g.check_recipient("AP@Example.example ", "ap@example.example").passed
    assert not g.check_recipient("someone@else.example", "ap@example.example").passed
    assert not g.check_recipient("ap@example.example", None).passed


def test_never_threaten_legal_action(policy: Policy) -> None:
    assert not g.check_forbidden_phrases("We may pursue legal action.", policy).passed
    assert not g.check_forbidden_phrases("Our attorney will call.", policy).passed
    assert not g.check_forbidden_phrases("This goes to a collections agency next.", policy).passed
    assert g.check_forbidden_phrases("Please pay by Friday. Thank you.", policy).passed
    # word boundaries: "courteous" is not "court"
    assert g.check_forbidden_phrases("A courteous reminder.", policy).passed


def test_payment_claims_need_a_found_payment(policy: Policy) -> None:
    claim = "Thank you for your payment of $8,400."
    assert not g.check_payment_claims(claim, payments_found=0, policy=policy).passed
    assert g.check_payment_claims(claim, payments_found=1, policy=policy).passed
    # negated claims are fine
    assert g.check_payment_claims("We have not yet received your payment.", 0, policy).passed
    assert g.check_payment_claims("We could not find that payment received on Dec 10.", 0, policy).passed


def test_invoice_ownership_and_balance() -> None:
    by_number = {"INV-1": inv("INV-1", 5), "INV-2": inv("INV-2", 5, customer="C02")}
    assert g.check_invoices_belong_to_customer(["INV-1"], by_number, "C01").passed
    assert not g.check_invoices_belong_to_customer(["INV-2"], by_number, "C01").passed
    assert not g.check_invoices_belong_to_customer(["INV-9"], by_number, "C01").passed
    assert not g.check_invoices_have_balance([inv("INV-1", 5, "paid", 100, 100)]).passed
    assert g.check_invoices_have_balance([inv("INV-1", 5, "partially_paid", 100, 40)]).passed


def test_promise_date_window(policy: Policy) -> None:
    assert g.check_promise_date(TODAY + timedelta(days=30), TODAY, policy).passed
    r = g.check_promise_date(TODAY + timedelta(days=31), TODAY, policy)
    assert not r.passed and "escalate" in r.message
    assert not g.check_promise_date(TODAY - timedelta(days=1), TODAY, policy).passed


def test_dispute_amount_rules(policy: Policy) -> None:
    assert g.check_dispute_amount(1240, 1240, policy).passed
    assert not g.check_dispute_amount(1500, 1240, policy).passed  # more than the balance
    assert not g.check_dispute_amount(0, 1240, policy).passed
    r = g.check_dispute_amount(7800, 15600, policy)
    assert not r.passed and "escalate" in r.message


def test_approval_thresholds(policy: Policy) -> None:
    assert not g.promise_needs_approval(10000, policy)
    assert g.promise_needs_approval(10000.01, policy)
    assert not g.dispute_needs_approval(1000, policy)
    assert g.dispute_needs_approval(1240, policy)


def test_check_draft_aggregates_everything(policy: Policy) -> None:
    results = g.check_draft(
        to="ap@x.example", subject="Past due", body="Thank you for your payment. Legal action follows.",
        tone="friendly", invoices=[inv("INV-1", 45), inv("INV-2", 10, "disputed")], contact_email="ap@x.example",
        disputed_numbers=["INV-2"], payments_found=0, today=TODAY, policy=policy)
    failed = {r.name for r in results if not r.passed}
    assert failed == {"no_contact_on_disputed_invoice", "tone_matches_days_past_due", "no_legal_threats",
                      "no_unverified_payment_claims"}
