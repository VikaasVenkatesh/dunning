"use client";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api, type WorkItem } from "@/lib/api";
import { ActionBadge, Confidence, StatusBadge } from "../badges";

export default function Items() {
  const router = useRouter();
  const [items, setItems] = useState<WorkItem[]>([]);
  useEffect(() => {
    api<WorkItem[]>("/api/work-items").then(setItems);
  }, []);
  return (
    <>
      <h1>All work items</h1>
      <p className="sub">Inbound emails and scheduled overdue reviews, with the agent's final decision.</p>
      <table>
        <thead>
          <tr><th>Item</th><th>Source</th><th>Customer</th><th>Status</th><th>Decision</th><th>Invoices</th><th>Confidence</th></tr>
        </thead>
        <tbody>
          {items.map((w) => (
            <tr key={w.id} className="click" onClick={() => router.push(`/items/${w.id}`)}>
              <td><a href={`/items/${w.id}`}>{w.id}</a></td>
              <td>{w.kind === "email" ? w.email?.subject : "Scheduled overdue review"}</td>
              <td>{w.customer?.name ?? <span className="note">unknown sender</span>}</td>
              <td><StatusBadge status={w.status} /></td>
              <td><ActionBadge action={w.decision?.action} /></td>
              <td className="note">{w.decision?.invoice_numbers.join(", ")}</td>
              <td>{w.decision && <Confidence value={w.decision.confidence} />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
