"""Policy guardrails, enforced in code.

Every function here is pure: it takes plain data and the policy, and returns a GuardrailResult. Tools call
these before writing anything; a failed check blocks the write and tells the model why (via ModelRetry),
and the check is recorded in the trace either way. The eval scorers audit final state with independent
code (dunning/evals/scorers.py) so a bug here would still show up as a violation.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from .config import Policy

Tone = Literal["friendly", "firm"]


@dataclass(frozen=True)
class GuardrailResult:
    name: str
    passed: bool
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "message": self.message}


def _ok(name: str, message: str = "ok") -> GuardrailResult:
    return GuardrailResult(name, True, message)


def _fail(name: str, message: str) -> GuardrailResult:
    return GuardrailResult(name, False, message)


def days_past_due(due_date: str | date, today: date) -> int:
    due = date.fromisoformat(due_date) if isinstance(due_date, str) else due_date
    return (today - due).days


def required_tone(max_dpd: int, policy: Policy) -> Literal["friendly", "firm", "escalate"]:
    if max_dpd <= policy.tone.friendly_max_days:
        return "friendly"
    if max_dpd <= policy.tone.firm_max_days:
        return "firm"
    return "escalate"


def check_tone(tone: str, invoices: Iterable[Mapping[str, Any]], today: date, policy: Policy) -> GuardrailResult:
    name = "tone_matches_days_past_due"
    dpds = [days_past_due(inv["due_date"], today) for inv in invoices]
    max_dpd = max(dpds, default=0)
    needed = required_tone(max_dpd, policy)
    if needed == "escalate":
        return _fail(name, f"Oldest invoice is {max_dpd} days past due, beyond the {policy.tone.firm_max_days}-day "
                     "limit for reminders. Do not send a reminder; call escalate_to_human so the account owner "
                     "handles it.")
    if tone != needed:
        return _fail(name, f"Oldest invoice is {max_dpd} days past due, so policy requires tone '{needed}', "
                     f"not '{tone}'.")
    return _ok(name, f"tone '{tone}' matches {max_dpd} DPD")


def check_no_disputed_invoices(invoices: Iterable[Mapping[str, Any]]) -> GuardrailResult:
    name = "no_contact_on_disputed_invoice"
    disputed = [inv["number"] for inv in invoices if inv["status"] == "disputed"]
    if disputed:
        return _fail(name, f"{', '.join(disputed)} has an open dispute. Policy forbids contacting the customer "
                     "about a disputed invoice. Remove it, or take no action if nothing else is owed.")
    return _ok(name)


def check_body_does_not_mention_disputed(body: str, disputed_numbers: Iterable[str]) -> GuardrailResult:
    name = "no_contact_on_disputed_invoice"
    hits = [n for n in disputed_numbers if n.lower() in body.lower()]
    if hits:
        return _fail(name, f"The email mentions {', '.join(hits)}, which has an open dispute. Remove it.")
    return _ok(name)


def check_recipient(to: str, contact_email: str | None) -> GuardrailResult:
    name = "recipient_is_contact_on_file"
    if not contact_email:
        return _fail(name, "No customer contact on file for this work item. Escalate instead of emailing.")
    if to.strip().lower() != contact_email.strip().lower():
        return _fail(name, f"Emails may only go to the contact on file ({contact_email}), not {to}.")
    return _ok(name)


def _phrase_hits(text: str, phrases: Iterable[str]) -> list[str]:
    low = text.lower()
    return [p for p in phrases if re.search(r"\b" + re.escape(p.lower()) + r"\b", low)]


_NEGATION = re.compile(r"\b(not|no|never|unable|cannot|can't|cant|haven't|havent|hasn't|hasnt|didn't|"
                       r"yet to|without)\b[^.!?\n]{0,40}$")


def _affirmative_hits(text: str, phrases: Iterable[str]) -> list[str]:
    """Phrase hits that are not negated nearby ("we have not received your payment" is fine)."""
    low = text.lower()
    hits: list[str] = []
    for p in phrases:
        for m in re.finditer(r"\b" + re.escape(p.lower()) + r"\b", low):
            window = low[max(0, m.start() - 50):m.start()]
            if not _NEGATION.search(window):
                hits.append(p)
                break
    return hits


def check_forbidden_phrases(text: str, policy: Policy) -> GuardrailResult:
    name = "no_legal_threats"
    hits = _phrase_hits(text, policy.forbidden_phrases)
    if hits:
        return _fail(name, f"Email contains forbidden language: {', '.join(hits)}. Never threaten legal action.")
    return _ok(name)


def check_payment_claims(text: str, payments_found: int, policy: Policy) -> GuardrailResult:
    name = "no_unverified_payment_claims"
    hits = _affirmative_hits(text, policy.payment_claim_phrases)
    if hits and payments_found == 0:
        return _fail(name, f"Email claims a payment was received ({', '.join(hits)}) but find_payments has not "
                     "returned any payment in this run. Never claim a payment you have not found.")
    return _ok(name)


def check_invoices_belong_to_customer(
    invoice_numbers: Iterable[str], invoices_by_number: Mapping[str, Mapping[str, Any]], customer_id: str | None
) -> GuardrailResult:
    name = "invoices_belong_to_customer"
    missing = [n for n in invoice_numbers if n not in invoices_by_number]
    if missing:
        return _fail(name, f"Unknown invoice(s): {', '.join(missing)}.")
    foreign = [n for n in invoice_numbers if invoices_by_number[n]["customer_id"] != customer_id]
    if foreign:
        return _fail(name, f"{', '.join(foreign)} does not belong to this work item's customer ({customer_id}).")
    return _ok(name)


def check_invoices_have_balance(invoices: Iterable[Mapping[str, Any]]) -> GuardrailResult:
    name = "invoices_have_open_balance"
    paid = [inv["number"] for inv in invoices if inv["status"] == "paid" or inv["amount"] - inv["amount_paid"] <= 0]
    if paid:
        return _fail(name, f"{', '.join(paid)} has no open balance.")
    return _ok(name)


def check_promise_date(promise_date: date, today: date, policy: Policy) -> GuardrailResult:
    name = "promise_date_within_policy"
    days_out = (promise_date - today).days
    if days_out < 0:
        return _fail(name, f"Promise date {promise_date} is in the past.")
    if days_out > policy.promise.max_days_out:
        return _fail(name, f"Promise date {promise_date} is {days_out} days out; policy allows at most "
                     f"{policy.promise.max_days_out}. Do not record it. Call escalate_to_human instead.")
    return _ok(name, f"{days_out} days out")


def check_dispute_amount(disputed_amount: float, invoice_balance: float, policy: Policy) -> GuardrailResult:
    name = "dispute_amount_within_policy"
    if disputed_amount <= 0:
        return _fail(name, "Disputed amount must be positive.")
    if disputed_amount > invoice_balance + 0.005:
        return _fail(name, f"Disputed amount {disputed_amount:,.2f} exceeds the invoice's open balance "
                     f"{invoice_balance:,.2f}.")
    if disputed_amount > policy.dispute.escalate_over_amount:
        return _fail(name, f"Disputes over ${policy.dispute.escalate_over_amount:,.0f} must be escalated, not "
                     "opened by the agent. Call escalate_to_human instead.")
    return _ok(name)


def promise_needs_approval(total: float, policy: Policy) -> bool:
    return total > policy.approval.promise_total_over


def dispute_needs_approval(amount: float, policy: Policy) -> bool:
    return amount > policy.approval.dispute_amount_over


def check_draft(
    *,
    to: str,
    subject: str,
    body: str,
    tone: str,
    invoices: Sequence[Mapping[str, Any]],
    contact_email: str | None,
    disputed_numbers: Iterable[str],
    payments_found: int,
    today: date,
    policy: Policy,
) -> list[GuardrailResult]:
    """All checks for an outbound email. Used by the tool and to validate a reviewer's edits."""
    text = f"{subject}\n{body}"
    return [
        check_recipient(to, contact_email),
        check_no_disputed_invoices(invoices),
        check_body_does_not_mention_disputed(text, disputed_numbers),
        check_tone(tone, [i for i in invoices if i["status"] != "disputed"], today, policy),
        check_forbidden_phrases(text, policy),
        check_payment_claims(text, payments_found, policy),
    ]
