"""Trace store: every model call, tool call, guardrail check, approval, and outcome, in order."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import db


class Tracer:
    def __init__(self, conn: sqlite3.Connection, work_item_id: str, segment: int) -> None:
        self.conn = conn
        self.work_item_id = work_item_id
        self.segment = segment
        last = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS s FROM trace_events WHERE work_item_id = ?", (work_item_id,)
        ).fetchone()
        self.seq = int(last["s"])

    def emit(self, kind: str, name: str, payload: dict[str, Any]) -> None:
        self.seq += 1
        self.conn.execute(
            "INSERT INTO trace_events (work_item_id, segment, seq, ts, kind, name, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (self.work_item_id, self.segment, self.seq, db.now_iso(), kind, name,
             json.dumps(payload, default=str)),
        )


def load_trace(conn: sqlite3.Connection, work_item_id: str) -> list[dict[str, Any]]:
    out = []
    for r in db.rows(conn, "SELECT * FROM trace_events WHERE work_item_id = ? ORDER BY seq", work_item_id):
        r["payload"] = json.loads(r["payload"])
        out.append(r)
    return out
