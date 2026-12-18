export type EvidenceRef = { table: "invoice" | "payment" | "customer" | "inbound_email"; id: string; supports: string };

export type Decision = {
  action: string;
  invoice_numbers: string[];
  rationale: string;
  evidence: EvidenceRef[];
  confidence: number;
};

export type Approval = {
  id: number;
  work_item_id: string;
  tool: string;
  status: "pending" | "approved" | "edited" | "rejected";
  action: string | null;
  summary: string | null;
  amount: number | null;
  days_overdue: number | null;
  confidence: number | null;
  rationale: string | null;
  evidence: EvidenceRef[];
  args: Record<string, unknown>;
  customer: { id: string; name: string; account_owner: string } | null;
  reviewer: string | null;
  note: string | null;
  edited_args: Record<string, unknown> | null;
  created_at: string;
  decided_at: string | null;
};

export type TraceEvent = {
  id: number;
  segment: number;
  seq: number;
  ts: string;
  kind: string;
  name: string;
  payload: Record<string, any>;
};

export type Activity = {
  id: number;
  ts: string;
  actor: string;
  action: string;
  work_item_id: string | null;
  details: Record<string, unknown>;
};

export type WorkItem = {
  id: string;
  kind: "email" | "overdue";
  status: string;
  customer: { id: string; name: string } | null;
  email: { id: string; subject: string; from_address: string; body?: string; received_at?: string; message_id?: string } | null;
  decision: Decision | null;
  model: string | null;
  error: string | null;
  updated_at: string;
};

export type WorkItemDetail = WorkItem & {
  approvals: Approval[];
  trace: TraceEvent[];
  activity: Activity[];
  drafts: { id: number; subject: string; body: string; to_address: string; status: string; tone: string }[];
};

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {}
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json() as Promise<T>;
}

export const money = (n: number | null | undefined) =>
  n == null ? "" : n.toLocaleString("en-US", { style: "currency", currency: "USD" });

export const ACTION_LABEL: Record<string, string> = {
  draft_reminder: "Send email",
  record_promise: "Record promise",
  open_dispute: "Open dispute",
  match_payment: "Match payment",
  escalate: "Escalate",
  no_action: "No action",
};
