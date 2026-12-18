"use client";
import { useEffect, useState } from "react";
import { api, type Activity } from "@/lib/api";

export default function ActivityLog() {
  const [rows, setRows] = useState<Activity[]>([]);
  useEffect(() => {
    api<Activity[]>("/api/activity").then(setRows);
  }, []);
  return (
    <>
      <h1>Activity log</h1>
      <p className="sub">Every action, newest first, with who did it: the agent, a human reviewer, or the system.</p>
      <table>
        <thead><tr><th>Time (UTC)</th><th>Who</th><th>Action</th><th>Item</th><th>Details</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td className="note">{r.ts.replace("T", " ").replace("+00:00", "")}</td>
              <td>
                <span className={`badge ${r.actor === "agent" ? "b-blue" : r.actor.startsWith("human") ? "b-ok" : "b-neutral"}`}>
                  {r.actor.startsWith("human:") ? `human: ${r.actor.slice(6)}` : r.actor}
                </span>
              </td>
              <td>{r.action}</td>
              <td>{r.work_item_id && <a href={`/items/${r.work_item_id}`}>{r.work_item_id}</a>}</td>
              <td className="note" style={{ fontFamily: "var(--mono)", fontSize: 12 }}>{JSON.stringify(r.details)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
