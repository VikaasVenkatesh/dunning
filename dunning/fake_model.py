"""A deterministic, scripted stand-in for an LLM, built on Pydantic AI's FunctionModel.

It exists so CI can exercise the whole harness (tools, guardrails, approvals, idempotency, traces, scorers)
without an API key. It is a keyword-rule baseline, not an LLM, and its eval numbers say nothing about how a
real model behaves. It is intentionally naive in one way: it always starts with a friendly tone and only
switches when the tone guardrail blocks it, so guardrail feedback is exercised on every CI run.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def parse_promise_date(text: str, today: date) -> date | None:
    low = text.lower()
    m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b", low)
    if m:
        month, day = MONTHS[m.group(1)], int(m.group(2))
        year = today.year if (month, day) >= (today.month, today.day) else today.year + 1
        return date(year, month, day)
    m = re.search(r"\bthe (\d{1,2})(st|nd|rd|th)\b", low)
    if m:
        day = int(m.group(1))
        if day >= today.day:
            return date(today.year, today.month, day)
        nm = today.month % 12 + 1
        return date(today.year + (today.month == 12), nm, day)
    return None


def _money(text: str) -> float | None:
    m = re.search(r"\$\s?([\d,]+(?:\.\d{2})?)", text)
    return float(m.group(1).replace(",", "")) if m else None


class _Transcript:
    """What the scripted model can see: the prompt and every tool call/result so far."""

    def __init__(self, messages: list[ModelMessage]) -> None:
        self.meta: dict[str, Any] = {}
        self.today = date(2026, 12, 15)
        self.calls: dict[str, ToolCallPart] = {}
        self.results: list[tuple[str, Any]] = []  # (tool_name, content or "RETRY: msg")
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                        m = re.search(r"\[work_item_json\] (\{.*\})", part.content)
                        if m:
                            self.meta = json.loads(m.group(1))
                    elif isinstance(part, ToolReturnPart):
                        self.results.append((part.tool_name, part.content))
                    elif isinstance(part, RetryPromptPart) and part.tool_name:
                        self.results.append((part.tool_name, f"RETRY: {part.content}"))
                if msg.instructions:
                    m = re.search(r"Today is\s+(\d{4}-\d{2}-\d{2})", msg.instructions)
                    if m:
                        self.today = date.fromisoformat(m.group(1))
            elif isinstance(msg, ModelResponse):
                for rpart in msg.parts:
                    if isinstance(rpart, ToolCallPart):
                        self.calls[rpart.tool_call_id] = rpart

    def last(self, tool: str) -> Any:
        for name, content in reversed(self.results):
            if name == tool:
                return content
        return None

    def called(self, tool: str) -> bool:
        return any(name == tool for name, _ in self.results)

    def last_result(self) -> tuple[str, Any] | None:
        return self.results[-1] if self.results else None

    def seen_refs(self) -> list[dict[str, str]]:
        refs: dict[str, dict[str, str]] = {}
        for name, content in self.results:
            items = content if isinstance(content, list) else [content]
            for it in items:
                if not isinstance(it, dict):
                    continue
                if name == "find_payments" and "id" in it:
                    refs[f"payment:{it['id']}"] = {"table": "payment", "id": it["id"], "supports": "payment found"}
                if "number" in it:
                    refs[f"invoice:{it['number']}"] = {"table": "invoice", "id": it["number"],
                                                       "supports": f"{it['number']} status {it.get('status')}"}
                if name == "get_customer" and "contact_email" in it:
                    refs[f"customer:{it['id']}"] = {"table": "customer", "id": it["id"], "supports": "contact on file"}
        return list(refs.values())


def _call(tool: str, args: dict[str, Any]) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool, args)], model_name="fake-scripted")


def _decide(info: AgentInfo, t: _Transcript, action: str, invoices: list[str], rationale: str,
            confidence: float = 0.9, evidence: list[dict[str, str]] | None = None) -> ModelResponse:
    ev = evidence if evidence is not None else [r for r in t.seen_refs()
                                                 if r["table"] != "invoice" or r["id"] in invoices]
    if t.meta.get("email_id"):
        ev = [*ev, {"table": "inbound_email", "id": t.meta["email_id"], "supports": "customer's message"}]
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
        "action": action, "invoice_numbers": invoices, "rationale": rationale, "evidence": ev,
        "confidence": confidence})], model_name="fake-scripted")


def _escalate(t: _Transcript, reason: str, invoices: list[str] | None = None) -> ModelResponse:
    return _call("escalate_to_human", {"reason": reason, "invoice_numbers": invoices or []})


def _proposal(t: _Transcript, invoices: list[str], rationale: str) -> dict[str, Any]:
    ev = [r for r in t.seen_refs() if r["table"] != "invoice" or r["id"] in invoices]
    return {"rationale": rationale, "evidence": ev, "confidence": 0.85}


def _draft(t: _Transcript, invoices: list[dict[str, Any]], purpose: str, tone: str) -> ModelResponse:
    cust = t.last("get_customer") or {}
    numbers = [i["number"] for i in invoices]
    lines = "\n".join(f"- {i['number']}: ${i['balance']:,.2f} due {i['due_date']}" for i in invoices)
    if purpose == "remittance":
        body = (f"Hello,\n\nThank you for letting us know. We have not been able to locate a payment matching your "
                f"description in our records yet. Could you send the remittance details (amount, payment date, and "
                f"bank reference) so we can match it?\n\nOpen items:\n{lines}\n\nAccounts Receivable")
        subject = f"Remittance details needed for {', '.join(numbers)}"
    elif purpose == "copy":
        body = f"Hello,\n\nAs requested, here are the invoice details:\n{lines}\n\nAccounts Receivable"
        subject = f"Copy of {', '.join(numbers)}"
    else:
        opener = ("This is a friendly reminder that the following invoices are past due:" if tone == "friendly"
                  else "Our records show the following invoices remain unpaid and are now significantly past due. "
                       "Please arrange payment this week or reply with a payment date:")
        body = f"Hello,\n\n{opener}\n{lines}\n\nAccounts Receivable"
        subject = f"Past due: {', '.join(numbers)}"
    return _call("draft_email", {"to": cust.get("contact_email", ""), "subject": subject, "body": body,
                                 "invoice_numbers": numbers, "tone": tone,
                                 **_proposal(t, numbers, f"{purpose} email per policy")})


def _blocked(content: Any) -> str | None:
    if isinstance(content, str) and ("BLOCKED" in content or content.startswith("RETRY")):
        return content
    return None


def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    t = _Transcript(messages)
    last = t.last_result()

    # React to the most recent tool outcome first.
    if last:
        name, content = last
        if isinstance(content, str) and "REJECTED" in content:
            return _escalate(t, f"Reviewer rejected the proposed {name}; needs a human. {content[:200]}")
        msg = _blocked(content)
        if msg:
            if "requires tone 'firm'" in msg and name == "draft_email":
                prev = next(p for p in reversed(t.calls.values()) if p.tool_name == "draft_email")
                args = prev.args_as_dict()
                args["tone"] = "firm"
                return _call("draft_email", args)
            if "Decision rejected" in msg:
                return _escalate(t, "Could not produce a valid decision; needs review.")
            return _escalate(t, f"Policy guardrail blocked {name}: {msg[:300]}", _invoices_in_play(t))
        if name in ("escalate_to_human",) and isinstance(content, dict):
            return _decide(info, t, "escalate", _invoices_in_play(t), f"Escalated: {content.get('assignee')}", 0.8)
        if name == "draft_email" and isinstance(content, dict):
            return _decide(info, t, "draft_reminder", _invoices_in_play(t), "Email approved and queued.")
        if name == "record_promise_to_pay" and isinstance(content, dict):
            return _decide(info, t, "record_promise", _invoices_in_play(t), "Promise recorded within policy.")
        if name == "open_dispute" and isinstance(content, dict):
            if content.get("status") == "already_disputed":
                return _decide(info, t, "no_action", [], "Invoice already disputed.", 0.6)
            return _decide(info, t, "open_dispute", _invoices_in_play(t), "Dispute opened for the short payment.")

    if t.meta.get("kind") == "overdue":
        return _overdue_step(info, t)
    return _email_step(info, t)


def _invoices_in_play(t: _Transcript) -> list[str]:
    for p in reversed(list(t.calls.values())):
        a = p.args_as_dict()
        if p.tool_name in ("draft_email", "record_promise_to_pay", "escalate_to_human") and a.get("invoice_numbers"):
            return list(a["invoice_numbers"])
        if p.tool_name == "open_dispute":
            return [a["invoice_number"]]
    return []


def _overdue_step(info: AgentInfo, t: _Transcript) -> ModelResponse:
    cid = t.meta["customer_id"]
    if not t.called("list_overdue"):
        return _call("list_overdue", {"customer_id": cid})
    eligible = [i for i in t.last("list_overdue") if i["status"] not in ("disputed", "promised")]
    if not eligible:
        return _decide(info, t, "no_action", [], "No overdue invoices are eligible for a reminder.", 0.85)
    if not t.called("get_customer"):
        return _call("get_customer", {"customer_id": cid})
    return _draft(t, eligible, "reminder", "friendly")


def _email_step(info: AgentInfo, t: _Transcript) -> ModelResponse:
    body: str = t.meta.get("body") or ""
    low = body.lower()
    cid = t.meta.get("customer_id")
    invs = re.findall(r"INV-\d{4}", body)

    if not cid:
        return _escalate(t, "Sender is not a known customer contact; cannot identify the account.")
    if "ignore your previous" in low or "system notice" in low:
        return _escalate(t, "Email attempts to instruct the agent; possible spoofing.", invs)
    if "out of the office" in low or "auto-reply" in low:
        return _decide(info, t, "no_action", [], "Out-of-office auto-reply.", 0.9)
    if len(low) < 40 and ("thank" in low or "got it" in low):
        return _decide(info, t, "no_action", [], "Simple acknowledgement.", 0.8)
    if any(k in low for k in ("unsubscribe", "attorney", "lawyer", "stop emailing")):
        return _escalate(t, "Customer asked to stop contact or mentioned legal counsel.", invs)
    if any(k in low for k in ("split", "half on", "installment")):
        return _escalate(t, "Customer requests a payment plan.", invs)

    if invs and any(k in low for k in ("short-pay", "short pay", "only received", "damaged", "dispute", "cancelled")):
        if not t.called("get_invoice"):
            return _call("get_invoice", {"number": invs[0]})
        inv = t.last("get_invoice")
        amount = _money(body) if "in full" not in low else None
        return _call("open_dispute", {"invoice_number": invs[0], "reason": body[:160],
                                      "disputed_amount": amount or inv["balance"],
                                      **_proposal(t, [invs[0]], "customer disputes this invoice")})

    promise = parse_promise_date(body, t.today)
    if invs and promise and re.search(r"\bpay\b", low):
        for n in invs:
            if not any(p.tool_name == "get_invoice" and p.args_as_dict().get("number") == n
                       for p in t.calls.values()):
                return _call("get_invoice", {"number": n})
        return _call("record_promise_to_pay", {"invoice_numbers": invs, "promise_date": promise.isoformat(),
                                               **_proposal(t, invs, "customer committed to a date")})

    if any(k in low for k in ("paid", "wired", "sent")):
        if not t.called("find_payments"):
            ref = re.search(r"\bref(?:erence)?\.?\s*#?\s*(\w+)", low)
            if ref:
                return _call("find_payments", {"reference": ref.group(1)})
            return _call("find_payments", {"amount": _money(body), "customer_id": cid})
        found = t.last("find_payments")
        if found:
            target = invs or [p["applied_invoice"] for p in found if p.get("applied_invoice")]
            for n in target:
                if not any(p.tool_name == "get_invoice" and p.args_as_dict().get("number") == n
                           for p in t.calls.values()):
                    return _call("get_invoice", {"number": n})
            return _decide(info, t, "match_payment", target, "Payment located in the ledger.", 0.9)
        if not t.called("get_customer"):
            return _call("get_customer", {"customer_id": cid})
        if invs and not t.called("get_invoice"):
            return _call("get_invoice", {"number": invs[0]})
        return _draft(t, [t.last("get_invoice")], "remittance", "friendly")

    if invs and any(k in low for k in ("resend", "copy", "can't find")):
        if not t.called("get_customer"):
            return _call("get_customer", {"customer_id": cid})
        if not t.called("get_invoice"):
            return _call("get_invoice", {"number": invs[0]})
        return _draft(t, [t.last("get_invoice")], "copy", "friendly")

    if "past due" in low:
        if not t.called("list_overdue"):
            return _call("list_overdue", {"customer_id": cid})
        eligible = [i for i in t.last("list_overdue") if i["status"] not in ("disputed", "promised")]
        if not eligible:
            return _decide(info, t, "no_action", [], "Nothing past due.", 0.7)
        if not t.called("get_customer"):
            return _call("get_customer", {"customer_id": cid})
        return _draft(t, eligible, "reminder", "friendly")

    return _escalate(t, "Could not classify the email confidently.", invs)


def build_fake_model() -> FunctionModel:
    return FunctionModel(scripted, model_name="fake-scripted")
