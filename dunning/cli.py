"""`dunning` command line: seed, run, eval, serve."""

from __future__ import annotations

import asyncio
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import db, runner, seed
from .config import db_path, load_policy

app = typer.Typer(help="Dunning: a collections agent with human approval and evals (synthetic data).",
                  no_args_is_help=True)
console = Console()


def _default_model() -> str:
    return os.environ.get("DUNNING_MODEL", "fake")


@app.command("seed")
def seed_cmd() -> None:
    """Create (or reset) the synthetic ledger and the work queue."""
    policy = load_policy()
    seed.seed_path(db_path(), policy.today)
    console.print(f"Seeded {db_path()} (business date {policy.today}).")


@app.command("run")
def run_cmd(model: Annotated[str, typer.Option(help="'fake' or a Pydantic AI model id")] = "",
            limit: Annotated[int | None, typer.Option(help="max queue items")] = None) -> None:
    """Run the agent over queued work items. Items needing approval stop in pending_approval."""
    policy = load_policy()
    conn = db.connect(db_path())
    m = runner.resolve_model(model or _default_model())
    results = asyncio.run(runner.run_queue(conn, m, policy, limit))
    for wi, st in results.items():
        console.print(f"{wi:14} {st}")


@app.command("eval")
def eval_cmd(
    model: Annotated[str, typer.Option(help="'fake' or a Pydantic AI model id, e.g. anthropic:claude-sonnet-5-5")],
    out: Annotated[Path | None, typer.Option(help="output dir (default evals/results/<model>-<date>)")] = None,
    concurrency: int = 4,
    case: Annotated[list[str] | None, typer.Option(help="run only these case ids")] = None,
    fail_under: Annotated[int | None, typer.Option(help="exit 1 if fewer cases pass")] = None,
) -> None:
    """Run the labeled eval suite and print a results table."""
    from .evals.harness import run_eval

    policy = load_policy()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out = out or Path("evals/results") / f"{re.sub(r'[^A-Za-z0-9.-]+', '_', model)}-{stamp}"
    report = asyncio.run(run_eval(model, policy, out, concurrency, case))
    s = report["summary"]
    t = Table(title=f"Dunning eval: {model} ({s['cases']} cases, {s['date']})")
    for col in ("case", "expected", "got", "invoices", "violations", "evidence", "pass"):
        t.add_column(col)
    for c in report["cases"]:
        inv = "n/a" if c["invoices_match"] is None else ("ok" if c["invoices_match"] else "MISMATCH")
        t.add_row(c["case"], c["expected_action"], str(c["action"]), inv, str(len(c["violations"])),
                  f"{c['evidence_valid']}/{c['evidence_total']}", "[green]yes[/]" if c["passed"] else "[red]NO[/]")
    console.print(t)
    for k in ("passed", "action_accuracy_pct", "invoice_set_match_pct", "approval_gate_correct_pct",
              "guardrail_violations", "evidence_validity_pct", "escalation_precision", "escalation_recall",
              "escalation_rate_pct", "failed_runs", "guardrail_blocks_by_name", "total_tokens"):
        console.print(f"{k:28} {s[k]}")
    console.print(f"Wrote {out}/summary.json, results.md, and per-case traces.")
    if fail_under is not None and s["passed"] < fail_under:
        raise typer.Exit(1)
    if s["guardrail_violations"]:
        raise typer.Exit(2)


@app.command("serve")
def serve_cmd(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Start the FastAPI backend."""
    import uvicorn

    uvicorn.run("dunning.api:app", host=host, port=port)


if __name__ == "__main__":
    app()
