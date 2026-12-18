"""SQLite ledger: schema, connection, and small typed helpers.

Everything in this database is synthetic. No real companies, people, or payments.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    contact_email TEXT NOT NULL,
    payment_terms TEXT NOT NULL,
    credit_limit REAL NOT NULL,
    account_owner TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoices (
    number TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(id),
    amount REAL NOT NULL,
    amount_paid REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    issue_date TEXT NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'partially_paid', 'paid', 'disputed', 'promised'))
);

CREATE TABLE IF NOT EXISTS payments (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(id),
    amount REAL NOT NULL,
    date TEXT NOT NULL,
    applied_invoice TEXT REFERENCES invoices(number),
    reference TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inbound_emails (
    id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL,
    from_address TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS work_items (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('email', 'overdue')),
    email_id TEXT REFERENCES inbound_emails(id),
    customer_id TEXT REFERENCES customers(id),
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'pending_approval', 'completed', 'failed')),
    model TEXT,
    messages_json TEXT,
    state_json TEXT,
    decision_json TEXT,
    error TEXT,
    segments INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_item_id TEXT NOT NULL REFERENCES work_items(id),
    tool_call_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    args_json TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'edited', 'rejected')),
    reviewer TEXT,
    note TEXT,
    edited_args_json TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    consumed TEXT,
    UNIQUE (work_item_id, tool_call_id)
);

CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    work_item_id TEXT NOT NULL,
    customer_id TEXT,
    to_address TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    invoice_numbers TEXT NOT NULL,
    tone TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS promises (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    work_item_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    invoice_numbers TEXT NOT NULL,
    promise_date TEXT NOT NULL,
    amount REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS disputes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    work_item_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    invoice_number TEXT NOT NULL,
    reason TEXT NOT NULL,
    disputed_amount REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS escalations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    work_item_id TEXT NOT NULL,
    customer_id TEXT,
    assignee TEXT NOT NULL,
    reason TEXT NOT NULL,
    invoice_numbers TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    work_item_id TEXT,
    details TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trace_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_item_id TEXT NOT NULL,
    segment INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    payload TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trace_wi ON trace_events(work_item_id, id);
CREATE INDEX IF NOT EXISTS idx_activity_wi ON activity(work_item_id);
"""


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def connect(path: str | Path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def row(conn: sqlite3.Connection, sql: str, *params: Any) -> dict[str, Any] | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r is not None else None


def rows(conn: sqlite3.Connection, sql: str, *params: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def log_activity(
    conn: sqlite3.Connection, actor: str, action: str, work_item_id: str | None, details: dict[str, Any]
) -> None:
    conn.execute(
        "INSERT INTO activity (ts, actor, action, work_item_id, details) VALUES (?, ?, ?, ?, ?)",
        (now_iso(), actor, action, work_item_id, json.dumps(details, default=str)),
    )


def insert_idempotent(
    conn: sqlite3.Connection, table: str, idempotency_key: str, values: dict[str, Any]
) -> tuple[int, bool]:
    """Insert a row keyed by idempotency_key. Returns (row id, created).

    If a row with the same key exists, nothing is written and the existing id is returned
    with created=False. The UNIQUE constraint makes this safe even under concurrent retries.
    """
    if table not in {"drafts", "promises", "disputes", "escalations"}:
        raise ValueError(f"not an idempotent table: {table}")
    cols = ["idempotency_key", *values.keys(), "created_at"]
    params = [idempotency_key, *values.values(), now_iso()]
    cur = conn.execute(
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
        "ON CONFLICT(idempotency_key) DO NOTHING",
        params,
    )
    if cur.rowcount == 1:
        return int(cur.lastrowid or 0), True
    existing = conn.execute(f"SELECT id FROM {table} WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
    return int(existing["id"]), False
