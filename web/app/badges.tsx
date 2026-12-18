import { ACTION_LABEL } from "@/lib/api";

export function Confidence({ value }: { value: number | null | undefined }) {
  if (value == null) return <span className="badge b-neutral">n/a</span>;
  const pct = Math.round(value * 100);
  const cls = value >= 0.8 ? "b-ok" : value >= 0.6 ? "b-warn" : "b-bad";
  return <span className={`badge ${cls}`} title="Agent's self-reported confidence">{pct}%</span>;
}

export function ActionBadge({ action }: { action: string | null | undefined }) {
  if (!action) return null;
  const cls = action === "escalate" ? "b-warn" : action === "no_action" ? "b-neutral" : "b-blue";
  return <span className={`badge ${cls}`}>{ACTION_LABEL[action] ?? action}</span>;
}

export function StatusBadge({ status }: { status: string }) {
  const cls =
    status === "completed" ? "b-ok" : status === "pending_approval" ? "b-warn" : status === "failed" ? "b-bad" : "b-neutral";
  return <span className={`badge ${cls}`}>{status.replace("_", " ")}</span>;
}

export function Dpd({ days }: { days: number | null | undefined }) {
  if (days == null) return <span className="note">n/a</span>;
  if (days <= 0) return <span className="badge b-neutral">not yet due</span>;
  const cls = days > 60 ? "b-bad" : days > 30 ? "b-warn" : "b-neutral";
  return <span className={`badge ${cls}`}>{days} days</span>;
}
