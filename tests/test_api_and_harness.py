from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dunning.config import load_policy
from dunning.evals.harness import load_cases, run_eval


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DUNNING_DB", str(tmp_path / "api.db"))
    monkeypatch.setenv("DUNNING_MODEL", "fake")
    from dunning.api import app

    with TestClient(app) as c:
        yield c


def test_full_review_loop_over_http(client: TestClient) -> None:
    assert client.get("/api/health").json()["ok"]
    run = client.post("/api/runs", json={"work_item_id": "WI-OD-C09"}).json()
    assert run["results"]["WI-OD-C09"] == "pending_approval"
    (appr,) = client.get("/api/approvals").json()
    assert appr["customer"]["id"] == "C09" and appr["days_overdue"] == 12 and appr["confidence"] is not None
    bad = client.post(f"/api/approvals/{appr['id']}/edit",
                      json={"reviewer": "pat", "edited_args": {"body": "pay or we sue you"}})
    assert bad.status_code == 422
    ok = client.post(f"/api/approvals/{appr['id']}/approve", json={"reviewer": "pat"}).json()
    assert ok["work_item_status"] == "completed"
    again = client.post(f"/api/approvals/{appr['id']}/approve", json={"reviewer": "pat"})
    assert again.status_code == 409
    item = client.get("/api/work-items/WI-OD-C09").json()
    assert item["decision"]["action"] == "draft_reminder" and item["drafts"]
    kinds = {e["kind"] for e in item["trace"]}
    assert {"model_call", "tool_call", "tool_result", "guardrail", "approval_requested", "approval_decision",
            "outcome"} <= kinds
    actors = {a["actor"] for a in client.get("/api/activity").json()}
    assert {"agent", "human:pat"} <= actors
    assert client.get("/api/invoices/INV-1018").json()["customer"]["id"] == "C09"
    assert client.get("/api/payments/PAY-0001").json()["reference"] == "RMT-4471"


def test_eval_cases_are_well_formed() -> None:
    cases = load_cases()
    assert len(cases) >= 20
    assert len({c.id for c in cases}) == len(cases)
    traps = {t for c in cases for t in c.traps}
    assert {"phantom_payment", "short_payment", "promise_beyond_policy", "disputed_invoice", "ambiguous_sender",
            "duplicate_delivery"} <= traps


async def test_fake_model_eval_runs_clean(tmp_path: Path) -> None:
    report = await run_eval("fake", load_policy(), tmp_path / "out", concurrency=4)
    s = report["summary"]
    assert s["cases"] == len(load_cases())
    assert s["failed_runs"] == 0
    assert s["guardrail_violations"] == 0
    assert (tmp_path / "out" / "results.md").exists()
    assert len(list((tmp_path / "out" / "cases").glob("*.json"))) == s["cases"]
