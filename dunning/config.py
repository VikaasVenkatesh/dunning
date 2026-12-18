"""Policy configuration, loaded from policy.yaml."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

DEFAULT_POLICY_PATH = Path(__file__).with_name("policy.yaml")


class ToneConfig(BaseModel):
    friendly_max_days: int = 30
    firm_max_days: int = 60


class PromiseConfig(BaseModel):
    max_days_out: int = 30


class DisputeConfig(BaseModel):
    escalate_over_amount: float = 5000


class ApprovalConfig(BaseModel):
    promise_total_over: float = 10000
    dispute_amount_over: float = 1000


class Policy(BaseModel):
    today: date
    tone: ToneConfig = Field(default_factory=ToneConfig)
    promise: PromiseConfig = Field(default_factory=PromiseConfig)
    dispute: DisputeConfig = Field(default_factory=DisputeConfig)
    approval: ApprovalConfig = Field(default_factory=ApprovalConfig)
    forbidden_phrases: list[str] = Field(default_factory=list)
    payment_claim_phrases: list[str] = Field(default_factory=list)


def load_policy(path: str | Path | None = None) -> Policy:
    path = Path(path or os.environ.get("DUNNING_POLICY", DEFAULT_POLICY_PATH))
    with open(path) as f:
        return Policy.model_validate(yaml.safe_load(f))


def db_path() -> Path:
    return Path(os.environ.get("DUNNING_DB", "data/dunning.db"))
