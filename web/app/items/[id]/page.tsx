"use client";
import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { useParams } from "next/navigation";
import { api, money, type Approval, type EvidenceRef, type TraceEvent, type WorkItemDetail } from "@/lib/api";
import { ActionBadge, Confidence, Dpd, StatusBadge } from "../../badges";

function EvidenceDrawer({ ev, onClose }: { ev: EvidenceRef; onClose: () => void }) {
  const [row, setRow] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const path =
      ev.table === "invoice" ? `/api/invoices/${ev.id}` : ev.table === "payment" ? `/api/payments/${ev.id}` : ev.table === "customer" ? `/api/customers/${ev.id}` : null;
    if (!path) return;
    api<Record<string, any>>(path).then(setRow).catch((e) => setErr(String(e)));
  }, [ev]);
  const full = ev.table === "invoice" ? `/invoices/${ev.id}` : ev.table === "payment" ? `/payments/${ev.id}` : null;
  const skip = new Set(["customer", "invoices", "payments", "disputes", "promises"]);
  return (
    <div className="drawer">
      <div className="row">
        <h2 style={{ margin: 0 }}>{ev.table}: {ev.id}</h2>
        <span className="spacer" />
        <button className="btn" onClick={onClose}>Close</button>
      </div>
      <p className="note">Cited for: {ev.supports}</p>
      {err && <div className="err">{err}</div>}
      {ev.table === "inbound_email" && <p className="note">The triggering email is shown on the left of the item view.</p>}
      {row && (
        <table>
          <tbody>
            {Object.entries(row)
              .filter(([k]) => !skip.has(k))
              .map(([k, v]) => (
                <tr key={k} className={["status", "balance", "amount", "reference", "applied_invoice"].includes(k) ? "hl" : ""}>
                  <td className="note">{k}</td>
                  <td style={{ fontFamily: "var(--mono)", fontSize: 12.5 }}>{typeof v === "number" && k !== "days_past_due" && k !== "credit_limit" ? money(v) : String(v ?? "")}</td>
                </tr>
              ))}
            {row.payments?.map((p: any) => (
              <tr key={p.id}><td className="note">payment</td><td>{p.id} {money(p.amount)} on {p.date} ({p.reference})</td></tr>
            ))}
          </tbody>
        </table>
      )}
      {full && <p><a href={full}>Open full ledger record</a></p>}
    </div>
  );
}

function EvidenceList({ evidence, onOpen }: { evidence: EvidenceRef[]; onOpen: (e: EvidenceRef) => void }) {
  if (!evidence.length) return <p className="note">No evidence cited.</p>;
  return (
    <ul className="evidence">
      {evidence.map((e, i) => (
        <li key={i}>
          <button className="link" onClick={() => onOpen(e)}>{e.table}:{e.id}</button> <span className="note">{e.supports}</span>
        </li>
      ))}
    </ul>
  );
}

function ApprovalCard({ a, onDone, onOpen }: { a: Approval; onDone: () => void; onOpen: (e: EvidenceRef) => void }) {
  const isEmail = a.tool === "draft_email";
  const [reviewer, setReviewer] = useState("Jordan (reviewer)");
  const [subject, setSubject] = useState(String(a.args.subject ?? ""));
  const [body, setBody] = useState(String(a.args.body ?? ""));
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const edited = isEmail && (subject !== a.args.subject || body !== a.args.body);

  const decide = async (verdict: "approve" | "edit" | "reject") => {
    setBusy(verdict);
    setErr(null);
    try {
      const payload: Record<string, unknown> = { reviewer, note: note || null };
      if (verdict === "edit") payload.edited_args = { subject, body };
      await api(`/api/approvals/${a.id}/${verdict}`, { method: "POST", body: JSON.stringify(payload) });
      onDone();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(null);
    }
  };

  const pending = a.status === "pending";
  return (
    <div className="panel" style={{ borderColor: pending ? "#f5c26b" : undefined }}>
      <div className="row">
        <ActionBadge action={a.action} />
        <b>{a.summary}</b>
        <span className="spacer" />
        <Confidence value={a.confidence} />
        {!pending && <span className={`badge ${a.status === "rejected" ? "b-bad" : "b-ok"}`}>{a.status} by {a.reviewer}</span>}
      </div>
      <dl className="kv" style={{ marginTop: 12 }}>
        <dt>Amount</dt><dd>{money(a.amount)}</dd>
        <dt>Days overdue</dt><dd><Dpd days={a.days_overdue} /></dd>
        {isEmail && <><dt>To</dt><dd>{String(a.args.to)}</dd><dt>Tone</dt><dd>{String(a.args.tone)}</dd></>}
        {!isEmail && Object.entries(a.args).filter(([k]) => !["rationale", "evidence", "confidence"].includes(k)).map(([k, v]) => (
          <Fragment key={k}><dt>{k}</dt><dd>{Array.isArray(v) ? v.join(", ") : String(v)}</dd></Fragment>
        ))}
      </dl>
      <label>Agent rationale</label>
      <div>{a.rationale}</div>
      <label>Evidence (click to inspect the ledger row)</label>
      <EvidenceList evidence={a.evidence} onOpen={onOpen} />
      {isEmail && (
        <>
          <label>Subject</label>
          <input value={subject} onChange={(e) => setSubject(e.target.value)} disabled={!pending} />
          <label>Draft email {pending && <span className="note">(editable; edits are re-checked against policy)</span>}</label>
          <textarea value={body} onChange={(e) => setBody(e.target.value)} disabled={!pending} />
        </>
      )}
      {a.note && <p className="note">Reviewer note: {a.note}</p>}
      {pending && (
        <>
          <div className="grid cols-2">
            <div>
              <label>Reviewer</label>
              <input value={reviewer} onChange={(e) => setReviewer(e.target.value)} />
            </div>
            <div>
              <label>Note (required to reject; sent back to the agent)</label>
              <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. Mention the PO number" />
            </div>
          </div>
          {err && <div className="err">{err}</div>}
          <div className="row" style={{ marginTop: 12 }}>
            {edited ? (
              <button className="btn ok" disabled={!!busy} onClick={() => decide("edit")}>{busy === "edit" ? "Saving..." : "Approve with edits"}</button>
            ) : (
              <button className="btn ok" disabled={!!busy} onClick={() => decide("approve")}>{busy === "approve" ? "Approving..." : "Approve"}</button>
            )}
            <button className="btn bad" disabled={!!busy || !note.trim()} onClick={() => decide("reject")}>{busy === "reject" ? "Rejecting..." : "Reject with note"}</button>
            <span className="note">The agent resumes from where it paused after you decide.</span>
          </div>
        </>
      )}
    </div>
  );
}

function describe(e: TraceEvent): string {
  const p = e.payload;
  switch (e.kind) {
    case "run_start": return p.resumed ? `Resumed run (segment ${p.segment}) with ${p.model}` : `Started run with ${p.model}`;
    case "model_call": {
      const calls = (p.tool_calls ?? []).map((c: any) => c.tool).join(", ");
      return `Model call (${e.name}) -> ${calls || "text"} · ${p.usage?.input_tokens ?? 0} in / ${p.usage?.output_tokens ?? 0} out tokens`;
    }
    case "tool_call": return `Tool call: ${e.name}`;
    case "tool_result": return `Tool result: ${e.name} -> ${p.status}`;
    case "guardrail": return `Guardrail ${p.passed ? "passed" : "BLOCKED"}: ${e.name}`;
    case "approval_requested": return `Paused for human approval: ${e.name}`;
    case "approval_decision": return `Human ${p.verdict}: ${p.reviewer}${p.note ? ` ("${p.note}")` : ""}`;
    case "outcome": return `Outcome: ${e.name}`;
    case "error": return `Error: ${e.name}`;
    default: return `${e.kind}: ${e.name}`;
  }
}

function Trace({ events }: { events: TraceEvent[] }) {
  const [cursor, setCursor] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  useEffect(() => {
    if (!playing) return;
    const t = setInterval(() => {
      setCursor((c) => {
        const next = (c ?? -1) + 1;
        if (next >= events.length - 1) setPlaying(false);
        return Math.min(next, events.length - 1);
      });
    }, 450);
    return () => clearInterval(t);
  }, [playing, events.length]);
  const blocks = events.filter((e) => e.kind === "guardrail" && !e.payload.passed).length;
  return (
    <div className="panel">
      <div className="row">
        <h2 style={{ margin: 0 }}>Trace</h2>
        <span className="note">{events.length} events · {blocks} guardrail blocks</span>
        <span className="spacer" />
        <button className="btn" onClick={() => { setCursor(-1); setPlaying(true); }}>Replay</button>
        <button className="btn" onClick={() => setCursor((c) => Math.max((c ?? 0) - 1, 0))}>Back</button>
        <button className="btn" onClick={() => setCursor((c) => Math.min((c ?? -1) + 1, events.length - 1))}>Step</button>
        <button className="btn" onClick={() => { setPlaying(false); setCursor(null); }}>Show all</button>
      </div>
      <ul className="trace" style={{ marginTop: 10 }}>
        {events.map((e, i) => {
          const cls = [`k-${e.kind}`, e.kind === "guardrail" ? (e.payload.passed ? "pass" : "fail") : "", cursor != null && i > cursor ? "future" : "", cursor === i ? "current" : ""].join(" ");
          const body = e.kind === "tool_call" ? e.payload.args : e.kind === "tool_result" ? (e.payload.result ?? e.payload.message ?? e.payload.metadata) : e.kind === "model_call" ? { text: e.payload.text, tool_calls: e.payload.tool_calls } : e.payload;
          return (
            <li key={e.id} className={cls}>
              <div className="row"><b>{describe(e)}</b><span className="spacer" /><span className="note">#{e.seq} · seg {e.segment}</span></div>
              {(cursor == null || i <= cursor) && e.kind !== "run_start" && <pre>{JSON.stringify(body, null, 1)}</pre>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export default function ItemPage() {
  const { id } = useParams<{ id: string }>();
  const [item, setItem] = useState<WorkItemDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [drawer, setDrawer] = useState<EvidenceRef | null>(null);
  const load = useCallback(() => {
    api<WorkItemDetail>(`/api/work-items/${id}`).then(setItem).catch((e) => setErr(String(e)));
  }, [id]);
  useEffect(load, [load]);

  const pending = useMemo(() => item?.approvals.filter((a) => a.status === "pending") ?? [], [item]);
  const decided = useMemo(() => item?.approvals.filter((a) => a.status !== "pending") ?? [], [item]);

  if (err) return <div className="err">{err}</div>;
  if (!item) return null;

  return (
    <>
      <div className="row">
        <div>
          <h1>{item.id} <StatusBadge status={item.status} /></h1>
          <p className="sub">
            {item.customer ? <>{item.customer.name} ({item.customer.id})</> : "Unknown sender"} ·{" "}
            {item.kind === "email" ? "Inbound email" : "Scheduled overdue review"}
            {item.model && <> · model {item.model}</>}
          </p>
        </div>
        <span className="spacer" />
        <a className="btn" href="/">Back to queue</a>
      </div>
      {item.error && <div className="err">{item.error}</div>}
      <div className="grid cols-3">
        <div className="grid" style={{ alignContent: "start" }}>
          <div className="panel">
            <h2>Trigger</h2>
            {item.email ? (
              <>
                <dl className="kv">
                  <dt>From</dt><dd>{item.email.from_address}</dd>
                  <dt>Subject</dt><dd>{item.email.subject}</dd>
                  <dt>Received</dt><dd>{item.email.received_at}</dd>
                  <dt>Message-ID</dt><dd style={{ fontFamily: "var(--mono)", fontSize: 12 }}>{item.email.message_id}</dd>
                </dl>
                <div className="email" style={{ marginTop: 10 }}>{item.email.body}</div>
              </>
            ) : (
              <p>Scheduled review of overdue invoices for {item.customer?.name}.</p>
            )}
          </div>
          {item.decision && (
            <div className="panel">
              <div className="row"><h2 style={{ margin: 0 }}>Final decision</h2><span className="spacer" /><Confidence value={item.decision.confidence} /></div>
              <p><ActionBadge action={item.decision.action} /> {item.decision.invoice_numbers.join(", ")}</p>
              <p>{item.decision.rationale}</p>
              <label>Evidence</label>
              <EvidenceList evidence={item.decision.evidence} onOpen={setDrawer} />
            </div>
          )}
        </div>
        <div className="grid" style={{ alignContent: "start" }}>
          {pending.map((a) => <ApprovalCard key={a.id} a={a} onDone={load} onOpen={setDrawer} />)}
          {item.drafts.map((d) => (
            <div className="panel" key={d.id}>
              <h2>Approved email (queued, simulated send)</h2>
              <dl className="kv"><dt>To</dt><dd>{d.to_address}</dd><dt>Subject</dt><dd>{d.subject}</dd><dt>Tone</dt><dd>{d.tone}</dd></dl>
              <div className="email" style={{ marginTop: 10 }}>{d.body}</div>
            </div>
          ))}
          {decided.map((a) => <ApprovalCard key={a.id} a={a} onDone={load} onOpen={setDrawer} />)}
          {!pending.length && !decided.length && !item.drafts.length && (
            <div className="panel note">No approvals were needed for this item.</div>
          )}
        </div>
        <Trace events={item.trace} />
      </div>
      {drawer && <EvidenceDrawer ev={drawer} onClose={() => setDrawer(null)} />}
    </>
  );
}
