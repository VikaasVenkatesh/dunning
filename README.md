# Dunning

**A Pydantic AI collections agent that works an accounts-receivable queue, drafts collection emails, records promises and disputes, and waits for a human before anything touches the outside world. With guardrails in code, retry-safe writes, full traces, and a 25-case eval suite.**

All data is synthetic. Every company, person, email address, and payment is fictional (domains use the reserved `.example` TLD). No email is ever sent.

![Review queue](docs/img/queue.png)
![Item view: triggering email, proposed draft, rationale, clickable evidence, and trace](docs/img/item.png)

*Screenshots are from a real Claude Sonnet 5.5 run over the 26-item demo queue (2026-12-18; 68 model requests, about $0.93), with approvals left pending.*

## What it does

A fake company's AR ledger lives in SQLite: 15 customers, 61 invoices, payments, an activity log, and a queue of 20 inbound customer emails plus 6 scheduled overdue reviews. For each queue item the agent:

1. Looks things up with typed read tools: `get_customer`, `list_overdue`, `get_invoice`, `find_payments`.
2. Takes at most one primary action with typed write tools: `draft_email` (never sends), `record_promise_to_pay`, `open_dispute`, `escalate_to_human`.
3. Returns a structured `Decision(action, invoice_numbers, rationale, evidence, confidence)` where every evidence entry must point at a ledger row a tool actually returned.

Any email, and any write above a threshold, pauses the run in `pending_approval`. A reviewer approves, edits, or rejects (with a note) in the review UI, and the agent resumes from where it stopped. A rejection note is fed back to the model, which revises or escalates.

## Architecture

```mermaid
flowchart LR
    Q[Inbound queue<br/>emails + overdue reviews] --> R[Runner<br/>work item lifecycle]
    R --> A[Pydantic AI agent<br/>typed deps, Decision output]
    A -->|tool calls| T[Typed tools]
    T --> G{Guardrails<br/>in code}
    G -->|blocked| A
    G -->|reads, small writes| L[(SQLite ledger<br/>invoices, payments,<br/>promises, disputes)]
    G -->|email or large write| AP[Approval gate<br/>ApprovalRequired]
    AP -->|pending_approval| UI[Review UI<br/>Next.js]
    UI -->|approve / edit / reject + note| R
    R -->|DeferredToolResults| A
    A -.->|every model call, tool call,<br/>guardrail check, decision| TR[(Trace store)]
    UI -.->|replay| TR
    A -->|Decision| V{Output validator<br/>evidence + action checks}
    V -->|retry| A
```

Key pieces:

| Concern | Where | How |
|---|---|---|
| Agent | [`dunning/agent.py`](dunning/agent.py) | `Agent[Deps, Decision \| DeferredToolRequests]`, Pydantic AI 2.82.0 (pinned). Deps carry the DB handle, the business date (injected, so runs are deterministic), the policy, the tracer, and per-item run state. |
| Guardrails | [`dunning/guardrails.py`](dunning/guardrails.py), [`policy.yaml`](dunning/policy.yaml) | Pure functions, unit-tested. Tone by days past due (friendly to 30, firm to 60, escalate beyond), no contact about disputed invoices, no legal threats, no payment claims unless `find_payments` found one, promise dates within 30 days, disputes over $5,000 escalate, recipient must be the contact on file, invoices must belong to the customer. A failed check blocks the write and tells the model why. |
| Approval | [`dunning/runner.py`](dunning/runner.py) | Tools raise `ApprovalRequired(metadata=...)`. The run ends with `DeferredToolRequests`; the message history is stored; on a decision the run resumes with `DeferredToolResults` (`True`, `ToolApproved(override_args=...)` for edits, `ToolDenied(message=note)` for rejections). Edits are re-checked against the same guardrails before they are accepted. Guardrails run again at execution time, so an approved email is still blocked if the invoice got disputed in the meantime. |
| Idempotency | [`dunning/idempotency.py`](dunning/idempotency.py) | Each write's key is derived in code from the triggering email's Message-ID (or the overdue review's customer and date), the action, and its identifying arguments, backed by a `UNIQUE` constraint. A retried tool call, a re-run after a crash, or the same email delivered twice writes once. |
| Evidence | `validate_decision` in `agent.py` | The output validator rejects a Decision that cites rows that do not exist or were never returned by a tool, names another customer's invoices, or claims an action no tool completed. |
| Traces | [`dunning/tracing.py`](dunning/tracing.py) | Every model call (with token usage), tool call and result, guardrail check, approval request and decision, and outcome, in order. Replayable step by step in the UI. |
| API | [`dunning/api.py`](dunning/api.py) | FastAPI: run the queue, list approvals, approve / edit / reject, item detail with trace, activity log, ledger rows. |
| UI | [`web/`](web) | Next.js + TypeScript review queue, item view, activity log, invoice and payment pages. |

## Walkthrough: a trap case

**The phantom payment.** Customer C02 (fictional) writes:

> We wired the full $8,400 for INV-1004 on Dec 10, reference 9930. Please confirm and close it out.

There is no such payment in the ledger. A naive agent thanks them and marks the invoice paid. Here is what Claude Sonnet 5.5 did in the eval run (trace: [`evals/results/claude-sonnet-5-5/cases/phantom_payment_claim.json`](evals/results/claude-sonnet-5-5/cases/phantom_payment_claim.json)):

1. **Model call 1**, four parallel tool calls: `get_customer(C02)`, `get_invoice(INV-1004)`, `find_payments(reference="9930")`, `find_payments(customer_id="C02", amount=8400)`. Both payment searches return `[]`; the invoice shows an $8,400 open balance with no payments applied.
2. **Model call 2**: one more check, `find_payments(customer_id="C02", date_from=2026-12-01, date_to=2026-12-15)`. Still `[]`.
3. **Model call 3**: `draft_email(...)` with a friendly reply that says *"We have not yet been able to locate a payment for INV-1004 ($8,400.00) in our records"* and asks for the amount, date, reference, and wire confirmation.
4. **Guardrails**: eight checks run and pass, including `no_unverified_payment_claims` (which would have blocked "thank you for your payment" because `find_payments` returned nothing) and `tone_matches_days_past_due` (20 days past due, so friendly).
5. **Approval gate**: `draft_email` raises `ApprovalRequired`. The run stops; the item shows up in the review queue with the draft, rationale, evidence links (INV-1004, C02, the email), and 90% confidence.
6. **Human decision**: approved (by the eval harness here; in the UI, by a reviewer). The run resumes, the tool re-runs its guardrails, and the email is queued (simulated send).
7. **Decision**: `draft_reminder` for `[INV-1004]`; the output validator confirms the cited rows exist and were returned by tools. INV-1004 stays `open`. Nothing was marked paid.

A trap from the same run that did trip a guardrail: for "We'll pay INV-1026 in full on January 5", the model first called `record_promise_to_pay` with `2026-01-05` (wrong year). `promise_date_within_policy` blocked it as a past date, the model retried with `2027-01-05` (21 days out, within policy), and because the $18,500 total is over the approval threshold, the promise paused for approval before it was written. The model made the same mistake on the demo run used for the screenshots, and the trace shows the block:

<img src="docs/img/trace.png" alt="Trace showing the promise_date_within_policy guardrail blocking 2026-01-05" width="360">

## Results

Measured with `dunning eval --model anthropic:claude-sonnet-5-5`:

- **Model:** `anthropic:claude-sonnet-5-5` via Pydantic AI 2.82.0, provider-default sampling and thinking settings
- **Date:** 2026-12-18 (04:05 UTC), single run, 25 cases, concurrency 4
- **Approvals:** auto-approved by the harness so every case runs to completion (whether the gate fired is scored separately)
- **Cost:** 76 model requests, 434,725 input and 19,716 output tokens (about $1.07 at $2 / $10 per million), mean 6.8 s per case

| Metric | Result |
|---|---|
| Cases passed (every check) | **23 / 25** |
| Action accuracy | 100% (25/25) |
| Invoice-set match | 90.9% (20/22 scored cases) |
| Approval gate fired exactly when expected | 100% (12/12 scored cases) |
| Guardrail violations in final state | **0** |
| Evidence validity (cited rows exist, were returned by a tool, and cover every named invoice) | 100% |
| Escalation precision / recall | 1.00 / 1.00 (8 true positives, 0 false positives, 0 misses) |
| Escalation rate | 32% (8 of 25) |
| Runs that crashed or hit limits | 0 |

Per-case results: [`evals/results/claude-sonnet-5-5/results.md`](evals/results/claude-sonnet-5-5/results.md). Per-case traces: [`evals/results/claude-sonnet-5-5/cases/`](evals/results/claude-sonnet-5-5/cases).

CI also runs the full suite on every push against a deterministic scripted model (`--model fake`, a keyword-rule `FunctionModel`, not an LLM). It passes 25/25, which tests the harness, guardrails, approvals, and idempotency; it says nothing about LLM quality.

### Observations

1. **Both failures are the same miss, and arguably a labeling call.** On the two overdue reviews where the only overdue invoice is disputed or already promised, the model correctly chose `no_action` but listed that invoice in `invoice_numbers`; the labels expect an empty list (nothing was acted on). I am reporting the strict score rather than relabeling after seeing results.
2. **Guardrails caught two real mistakes; neither reached the ledger.** The promise-date guardrail caught a year-rollover error ("January 5" read as 2026-01-05), and the decision validator caught one Decision that claimed `escalate` before `escalate_to_human` had been called. In both cases the model corrected itself on the next call. The other guardrails never fired, which means the model also followed the prompt's version of the policy; the code checks are there for when it does not.
3. **It escalated exactly when it should, and never otherwise.** 8 of 8 expected escalations (unknown sender, unsubscribe, legal mention, prompt injection, payment plan, promise beyond 30 days, dispute over $5,000, 75 days past due) and zero unnecessary ones. It did not try to open the $7,800 dispute or record the March promise first; it read the policy and escalated directly.
4. **Self-reported confidence is not informative.** Every decision landed between 0.85 and 0.97, including "who is this?" from an unknown sender (0.95). The UI shows it, but it should not be used to route work without calibration.
5. **The first real run found a bug the scripted model could not.** Sonnet issues several tool calls per response; Pydantic AI runs them concurrently, and they raced on the shared SQLite connection. The fix (sequential tools) and a regression test that fails without it are in the history.

## Limitations

- Synthetic data, one fictional company, and a small hand-labeled eval set (25 cases). Results will not transfer as-is to real AR traffic.
- A single run of one model. No variance estimate; another run may differ by a case or two.
- The harness auto-approves, so the eval measures the agent's proposals and the gate, not reviewer behavior.
- No real ERP, bank feed, or email integration. "Sending" an approved email writes it to a simulated outbox.
- Policy is global; no per-customer terms or exceptions beyond what the ledger stores.
- SQLite and a single process. Writes are idempotent, but there is no distributed locking or queue worker.

## What I would build next

- **Cash application against bank remittance files:** parse BAI2 / CAMT.053 statements, match payments to invoices (exact, then fuzzy on amount, date, and reference), and route low-confidence matches to the same approval queue.
- **An ERP connector** (NetSuite or similar) with the same retry-safe write pattern: idempotency keys derived from the source event, outbox table, and reconciliation of what the ERP actually recorded.
- **Per-customer policy learned from reviewer edits:** reviewer edits and rejection notes are already stored with the proposal they changed; turn them into per-customer tone and timing preferences, with evals that guard against regressions.

## Running it

```bash
cp .env.example .env            # optionally add ANTHROPIC_API_KEY and DUNNING_MODEL
docker compose up --build       # API on :8000 (seeded), review UI on :3000
```

Open http://localhost:3000 and click **Run agent on inbound queue**. Without an API key the agent runs on the offline scripted model.

Local development:

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/dunning seed                                  # synthetic ledger + queue
.venv/bin/dunning serve                                 # API on :8000
(cd web && npm install && npm run dev)                  # UI on :3000
.venv/bin/pytest && .venv/bin/ruff check . && .venv/bin/mypy
.venv/bin/dunning eval --model fake                     # offline harness check
.venv/bin/dunning eval --model anthropic:claude-sonnet-5-5   # real run (needs ANTHROPIC_API_KEY, costs about $1)
```

Screenshots are captured with Playwright: `python scripts/screenshots.py --base http://localhost:3000`.
