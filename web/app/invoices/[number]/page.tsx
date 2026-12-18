"use client";
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { api, money } from "@/lib/api";
import { Dpd } from "../../badges";

type Inv = Record<string, any>;

export default function InvoicePage() {
  const { number } = useParams<{ number: string }>();
  const [hlPayment, setHl] = useState<string | null>(null);
  useEffect(() => setHl(new URLSearchParams(window.location.search).get("payment")), []);
  const [inv, setInv] = useState<Inv | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api<Inv>(`/api/invoices/${number}`).then(setInv).catch((e) => setErr(String(e)));
  }, [number]);
  if (err) return <div className="err">{err}</div>;
  if (!inv) return null;
  return (
    <>
      <h1>{inv.number}</h1>
      <p className="sub">{inv.customer.name} ({inv.customer.id}) · {inv.customer.payment_terms}</p>
      <table>
        <thead><tr><th>Field</th><th>Value</th></tr></thead>
        <tbody>
          <tr className="hl"><td>Status</td><td><b>{inv.status}</b></td></tr>
          <tr><td>Amount</td><td>{money(inv.amount)}</td></tr>
          <tr><td>Paid</td><td>{money(inv.amount_paid)}</td></tr>
          <tr className="hl"><td>Balance</td><td><b>{money(inv.balance)}</b></td></tr>
          <tr><td>Issued / due</td><td>{inv.issue_date} / {inv.due_date}</td></tr>
          <tr><td>Days past due</td><td><Dpd days={inv.days_past_due} /></td></tr>
        </tbody>
      </table>
      <h2 style={{ marginTop: 20 }}>Payments applied</h2>
      <table>
        <thead><tr><th>Payment</th><th>Date</th><th className="num">Amount</th><th>Reference</th></tr></thead>
        <tbody>
          {inv.payments.length === 0 && <tr><td colSpan={4} className="note">No payments applied to this invoice.</td></tr>}
          {inv.payments.map((p: Inv) => (
            <tr key={p.id} className={p.id === hlPayment ? "hl" : ""}>
              <td><a href={`/payments/${p.id}`}>{p.id}</a></td><td>{p.date}</td><td className="num">{money(p.amount)}</td><td>{p.reference}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {inv.disputes.length > 0 && (
        <>
          <h2 style={{ marginTop: 20 }}>Disputes</h2>
          <table><tbody>{inv.disputes.map((d: Inv) => (
            <tr key={d.id}><td>#{d.id}</td><td>{d.status}</td><td className="num">{money(d.disputed_amount)}</td><td>{d.reason}</td></tr>
          ))}</tbody></table>
        </>
      )}
      {inv.promises.length > 0 && (
        <>
          <h2 style={{ marginTop: 20 }}>Promises to pay</h2>
          <table><tbody>{inv.promises.map((p: Inv) => (
            <tr key={p.id}><td>#{p.id}</td><td>{p.promise_date}</td><td className="num">{money(p.amount)}</td><td>{p.invoice_numbers}</td></tr>
          ))}</tbody></table>
        </>
      )}
    </>
  );
}
