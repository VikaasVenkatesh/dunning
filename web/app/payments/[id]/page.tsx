"use client";
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { api, money } from "@/lib/api";

export default function PaymentPage() {
  const { id } = useParams<{ id: string }>();
  const [p, setP] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api<Record<string, any>>(`/api/payments/${id}`).then(setP).catch((e) => setErr(String(e)));
  }, [id]);
  if (err) return <div className="err">{err}</div>;
  if (!p) return null;
  return (
    <>
      <h1>{p.id}</h1>
      <p className="sub">Received payment · {p.customer.name}</p>
      <table>
        <tbody>
          <tr className="hl"><td>Amount</td><td><b>{money(p.amount)}</b></td></tr>
          <tr><td>Date</td><td>{p.date}</td></tr>
          <tr className="hl"><td>Reference</td><td>{p.reference}</td></tr>
          <tr><td>Applied to</td><td>{p.applied_invoice ? <a href={`/invoices/${p.applied_invoice}?payment=${p.id}`}>{p.applied_invoice}</a> : <span className="badge b-warn">unapplied cash</span>}</td></tr>
        </tbody>
      </table>
    </>
  );
}
