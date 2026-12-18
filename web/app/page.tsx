"use client";
import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api, money, type Approval, type WorkItem } from "@/lib/api";
import { ActionBadge, Confidence, Dpd } from "./badges";

export default function Queue() {
  const router = useRouter();
  const [approvals, setApprovals] = useState<Approval[] | null>(null);
  const [items, setItems] = useState<WorkItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [a, w] = await Promise.all([api<Approval[]>("/api/approvals"), api<WorkItem[]>("/api/work-items")]);
      setApprovals(a);
      setItems(w);
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const runQueue = async () => {
    setBusy(true);
    try {
      await api("/api/runs", { method: "POST", body: JSON.stringify({}) });
      await load();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const count = (s: string) => items.filter((i) => i.status === s).length;

  return (
    <>
      <div className="row">
        <div>
          <h1>Review queue</h1>
          <p className="sub">Actions the agent proposed that touch the outside world or exceed a threshold. Nothing happens until you decide.</p>
        </div>
        <span className="spacer" />
        <button className="btn primary" onClick={runQueue} disabled={busy || count("queued") === 0}>
          {busy ? "Agent working..." : `Run agent on inbound queue (${count("queued")})`}
        </button>
      </div>
      {error && <div className="err">{error}</div>}
      <div className="stats">
        <div className="stat"><b>{approvals?.length ?? "-"}</b><span>awaiting review</span></div>
        <div className="stat"><b>{count("queued")}</b><span>queued</span></div>
        <div className="stat"><b>{count("completed")}</b><span>completed</span></div>
        <div className="stat"><b>{count("failed")}</b><span>failed</span></div>
      </div>
      <table>
        <thead>
          <tr>
            <th>Customer</th>
            <th>Proposed action</th>
            <th>What the agent wants to do</th>
            <th className="num">Amount</th>
            <th>Days overdue</th>
            <th>Confidence</th>
            <th>Item</th>
          </tr>
        </thead>
        <tbody>
          {approvals?.length === 0 && (
            <tr><td colSpan={7} className="note">Nothing waiting. Run the agent on the queue to generate proposals.</td></tr>
          )}
          {approvals?.map((a) => (
            <tr key={a.id} className="click" onClick={() => router.push(`/items/${a.work_item_id}`)}>
              <td><b>{a.customer?.name ?? "Unknown sender"}</b><div className="note">{a.customer?.account_owner}</div></td>
              <td><ActionBadge action={a.action} /></td>
              <td>{a.summary}</td>
              <td className="num">{money(a.amount)}</td>
              <td><Dpd days={a.days_overdue} /></td>
              <td><Confidence value={a.confidence} /></td>
              <td><a href={`/items/${a.work_item_id}`}>{a.work_item_id}</a></td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
