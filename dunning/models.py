"""Typed structures shared by the agent, API, and evals."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Action = Literal["draft_reminder", "record_promise", "open_dispute", "match_payment", "escalate", "no_action"]
EvidenceTable = Literal["invoice", "payment", "customer", "inbound_email"]


class EvidenceRef(BaseModel):
    """A pointer to a ledger row that a tool returned during this run."""

    table: EvidenceTable = Field(description="Which table the row is in.")
    id: str = Field(description="Row id: invoice number (INV-...), payment id (PAY-...), customer id (C..), "
                    "or inbound email id (E..).")
    supports: str = Field(description="The specific fact this row supports, in a few words.")


class Decision(BaseModel):
    """The final outcome for one work item."""

    action: Action = Field(description="What was done for this work item.")
    invoice_numbers: list[str] = Field(description="Invoices this decision is about. Empty if none apply.")
    rationale: str = Field(description="One to three sentences explaining why, citing ledger facts.")
    evidence: list[EvidenceRef] = Field(description="Rows returned by tools in this run that support the "
                                        "decision. Never cite a row you did not look up.")
    confidence: float = Field(ge=0, le=1, description="0 to 1. Use below 0.6 when the situation is ambiguous.")
