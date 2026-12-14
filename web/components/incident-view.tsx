"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Textarea } from "@/components/ui/textarea";
import { api, type AgentEvent, type IncidentDetail, type Offer, type Visit } from "@/lib/api";
import { usePoll } from "@/lib/use-poll";
import { fmtTime } from "@/lib/utils";

const SCORE_PARTS: { key: string; label: string; max: number; color: string }[] = [
  { key: "distance", label: "distance", max: 40, color: "bg-sky-500" },
  { key: "history", label: "worked here before", max: 30, color: "bg-emerald-500" },
  { key: "language", label: "language", max: 15, color: "bg-violet-500" },
  { key: "hours_remaining", label: "hours left", max: 10, color: "bg-amber-500" },
];

export function IncidentView() {
  const { id } = useParams<{ id: string }>();
  const { data: inc, error, reload } = usePoll(() => api.incident(id), 2500, [id]);
  const [flash, setFlash] = useState<string | null>(null);

  async function act(fn: () => Promise<unknown>, ok: string) {
    setFlash(null);
    try {
      await fn();
      setFlash(ok);
    } catch (e) {
      setFlash(String(e));
    }
    reload();
  }

  if (error) return <p className="rounded-md bg-rose-50 p-3 text-sm text-rose-700">{error}</p>;
  if (!inc) return <p className="text-sm text-slate-400">Loading…</p>;

  const batches = [...new Set(inc.offers.map((o) => o.batch))].sort((a, b) => b - a);

  return (
    <div className="space-y-6">
      <div>
        <Link href="/" className="text-sm text-slate-500 hover:underline">
          ← Incidents
        </Link>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-semibold">Incident #{inc.id}</h1>
          <Badge>{inc.status}</Badge>
          <span className="text-sm text-slate-500">
            {inc.type === "NO_SHOW" ? "No-show (detected by monitor)" : `Call-off via ${inc.source.toLowerCase()}`}
          </span>
          {inc.escalation_reason && (
            <span className="rounded bg-rose-50 px-2 py-0.5 text-xs font-medium text-rose-700">
              escalated: {inc.escalation_reason}
            </span>
          )}
        </div>
        {flash && <p className="mt-2 text-sm text-slate-600">{flash}</p>}
      </div>

      <div className="grid gap-6 lg:grid-cols-[1fr_380px]">
        <div className="space-y-6">
          <MessageAndParse inc={inc} onConfirm={(vid) => act(() => api.confirm(inc.id, vid), "Confirmed. Searching…")} />
          {batches.map((b) => (
            <BatchCard
              key={b}
              inc={inc}
              batch={b}
              offers={inc.offers.filter((o) => o.batch === b)}
              onApprove={(edits) => act(() => api.approve(inc.id, edits), "Approved. Offers are being sent.")}
              onResolve={(oid, accept) =>
                act(() => api.resolveCounter(oid, accept), accept ? "Counter accepted." : "Counter rejected.")
              }
              onExpire={() => act(() => api.expireNow(inc.id), "Expired pending offers.")}
            />
          ))}
        </div>
        <Timeline inc={inc} />
      </div>
    </div>
  );
}

function MessageAndParse({ inc, onConfirm }: { inc: IncidentDetail; onConfirm: (visitId: number) => void }) {
  const p = inc.parsed_json;
  const takeover = inc.status === "ESCALATED" && !inc.visit;
  const needsConfirm = inc.status === "NEEDS_CONFIRMATION" || takeover;
  return (
    <Card className={needsConfirm ? "ring-2 ring-amber-300" : ""}>
      <CardHeader>
        <CardTitle>What happened</CardTitle>
        <CardDescription>
          {inc.from_phone
            ? `SMS from ${inc.from_phone}`
            : inc.type === "NO_SHOW"
              ? "Detected by the clock-in monitor"
              : "Forwarded by a coordinator"}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <blockquote className="rounded-md bg-slate-50 p-3 text-sm italic text-slate-700">“{inc.raw_message}”</blockquote>
        {p && (
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm sm:grid-cols-4">
            <dt className="text-slate-500">Reason</dt>
            <dd>{p.reason ?? "—"}</dd>
            <dt className="text-slate-500">Confidence</dt>
            <dd>{inc.confidence != null ? `${Math.round(inc.confidence * 100)}%` : "—"}</dd>
          </dl>
        )}
        {inc.visit && (
          <div className="rounded-md border border-slate-200 p-3 text-sm">
            <div className="flex items-center gap-2">
              <span className="font-medium">{inc.visit.client_name}</span>
              <Badge>{inc.visit.status}</Badge>
            </div>
            <div className="text-slate-600">
              {fmtTime(inc.visit.start_at)} – {fmtTime(inc.visit.end_at, false)}
              {inc.visit.caregiver_name && <> · now with <b>{inc.visit.caregiver_name}</b></>}
            </div>
          </div>
        )}
        {needsConfirm && (
          <div className="space-y-2">
            <p className="text-sm font-medium text-amber-800">
              {takeover ? "The agent couldn't finish this one. You can take over:" : "The agent isn't sure. Why:"}
            </p>
            <ul className="list-inside list-disc text-sm text-amber-900">
              {(p?.review_reasons ?? []).map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
            <p className="text-sm text-slate-600">Pick the visit this is about:</p>
            {(p?.candidates ?? []).length === 0 && <p className="text-sm text-slate-500">No matching visits were found.</p>}
            <ul className="space-y-2">
              {(p?.candidates ?? []).map((c) => (
                <li key={c.visit_id} className="flex items-center justify-between rounded-md border border-slate-200 p-2 text-sm">
                  <span>
                    <b>{c.client_name}</b> · {c.start}–{c.end} · {c.caregiver_name ?? "unassigned"}
                  </span>
                  <Button size="sm" onClick={() => onConfirm(c.visit_id)}>
                    This one
                  </Button>
                </li>
              ))}
            </ul>
            <SchedulePicker onPick={onConfirm} />
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/** Lets the coordinator pick any visit from the schedule when the agent's candidates don't fit. */
function SchedulePicker({ onPick }: { onPick: (visitId: number) => void }) {
  const [date, setDate] = useState("");
  const [visits, setVisits] = useState<Visit[] | null>(null);
  async function load(d: string) {
    setDate(d);
    setVisits(await api.visits(d || undefined));
  }
  return (
    <details className="rounded-md border border-dashed border-slate-300 p-2 text-sm">
      <summary className="cursor-pointer text-slate-600" onClick={() => visits === null && load("")}>
        Find it in the schedule
      </summary>
      <div className="mt-2 space-y-2">
        <Input type="date" className="w-44" value={date} onChange={(e) => load(e.target.value)} />
        <ul className="max-h-64 space-y-1 overflow-auto">
          {(visits ?? [])
            .filter((v) => v.status === "SCHEDULED" || v.status === "FILLED")
            .map((v) => (
              <li key={v.id} className="flex items-center justify-between gap-2 rounded px-2 py-1 hover:bg-slate-50">
                <span>
                  {fmtTime(v.start_at, false)} · <b>{v.client_name}</b> · {v.caregiver_name ?? "unassigned"}
                </span>
                <Button size="sm" variant="outline" onClick={() => onPick(v.id)}>
                  This one
                </Button>
              </li>
            ))}
        </ul>
      </div>
    </details>
  );
}

function BatchCard(props: {
  inc: IncidentDetail;
  batch: number;
  offers: Offer[];
  onApprove: (edits: Record<number, string>) => void;
  onResolve: (offerId: number, accept: boolean) => void;
  onExpire: () => void;
}) {
  const { inc, batch, offers } = props;
  const drafts = offers.filter((o) => o.status === "DRAFT");
  // Each batch renders its own BatchCard (key={batch}), so edits reset naturally.
  const [edits, setEdits] = useState<Record<number, string>>({});
  const awaiting = inc.status === "AWAITING_APPROVAL" && drafts.length > 0;
  const anySent = offers.some((o) => o.status === "SENT");

  return (
    <Card className={awaiting ? "ring-2 ring-violet-300" : ""}>
      <CardHeader className="flex-row items-center justify-between">
        <div>
          <CardTitle>Batch {batch}</CardTitle>
          <CardDescription>
            Ranked by plain code (skills, overlap, overtime and gender are hard filters). The LLM only wrote the texts.
          </CardDescription>
        </div>
        {anySent && (
          <Button size="sm" variant="ghost" onClick={props.onExpire} title="Demo: don't wait for the timeout">
            Expire now
          </Button>
        )}
      </CardHeader>
      <CardContent className="space-y-3">
        {offers.map((o) => (
          <div key={o.id} className="rounded-lg border border-slate-200 p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-slate-400">#{o.rank}</span>
              <span className="font-medium">{o.caregiver_name}</span>
              <Badge>{o.status}</Badge>
              {o.needs_review && <span className="text-xs font-medium text-amber-700">● needs you</span>}
              <span className="ml-auto text-sm tabular-nums text-slate-600">score {o.score.toFixed(1)}</span>
            </div>
            <ScoreBar o={o} />
            {o.status === "DRAFT" && awaiting ? (
              <Textarea
                className="mt-2"
                rows={3}
                value={edits[o.id] ?? o.draft_text}
                onChange={(e) => setEdits({ ...edits, [o.id]: e.target.value })}
              />
            ) : (
              <p className="mt-2 rounded bg-slate-50 p-2 text-sm text-slate-700">{o.draft_text}</p>
            )}
            {o.reply_summary && (
              <p className="mt-2 text-sm">
                <span className="text-slate-500">Reply:</span> {o.reply_summary}
                {o.counter_time && <span className="ml-1 font-medium text-amber-800">(proposes {o.counter_time})</span>}
              </p>
            )}
            {o.needs_review && (o.status === "COUNTERED" || o.status === "SENT") && (
              <div className="mt-2 flex gap-2">
                {o.status === "COUNTERED" && (
                  <Button size="sm" variant="primary" onClick={() => props.onResolve(o.id, true)}>
                    Accept counter
                  </Button>
                )}
                <Button size="sm" variant="outline" onClick={() => props.onResolve(o.id, false)}>
                  {o.status === "COUNTERED" ? "Reject" : "Dismiss"}
                </Button>
              </div>
            )}
            {o.expires_at && o.status === "SENT" && (
              <p className="mt-1 text-xs text-slate-400">expires {fmtTime(o.expires_at, false)}</p>
            )}
          </div>
        ))}
        {awaiting && (
          <Button variant="primary" className="w-full" onClick={() => props.onApprove(edits)}>
            Approve &amp; send {drafts.length} offer{drafts.length > 1 ? "s" : ""}
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

function ScoreBar({ o }: { o: Offer }) {
  const b = o.score_breakdown_json;
  return (
    <div className="mt-2">
      <div className="flex h-2 overflow-hidden rounded-full bg-slate-100">
        {SCORE_PARTS.map((p) => (
          <div key={p.key} className={p.color} style={{ width: `${((b[p.key] ?? 0) / 95) * 100}%` }} />
        ))}
      </div>
      <div className="mt-1 flex flex-wrap gap-x-3 text-xs text-slate-500">
        {SCORE_PARTS.map((p) => (
          <span key={p.key}>
            <span className={`mr-1 inline-block h-2 w-2 rounded-full ${p.color}`} />
            {p.label} {(b[p.key] ?? 0).toFixed(1)}
          </span>
        ))}
        {b.distance_km != null && <span>· {b.distance_km} km</span>}
        {b.hours_this_week != null && <span>· {b.hours_this_week}h this week</span>}
      </div>
    </div>
  );
}

function Timeline({ inc }: { inc: IncidentDetail }) {
  const totalMs = inc.events.reduce((s, e) => s + e.latency_ms, 0);
  const cost = inc.events.reduce((s, e) => s + e.est_cost_usd, 0);
  return (
    <Card className="h-fit">
      <CardHeader>
        <CardTitle>Agent timeline</CardTitle>
        <CardDescription>
          {inc.llm_calls} LLM calls · {inc.tokens_total.toLocaleString()} tokens · {(totalMs / 1000).toFixed(1)}s model time · $
          {cost.toFixed(4)}
        </CardDescription>
      </CardHeader>
      <CardContent>
        <ol className="relative space-y-3 border-l border-slate-200 pl-4">
          {inc.events.map((e) => (
            <TimelineItem key={e.id} e={e} />
          ))}
        </ol>
      </CardContent>
    </Card>
  );
}

function TimelineItem({ e }: { e: AgentEvent }) {
  const [open, setOpen] = useState(false);
  const isLLM = !!e.model;
  const bad = /retry|error|fallback|escalated|invalid|rejected|failed|llm_down/.test(e.step);
  return (
    <li className="relative">
      <span
        className={`absolute -left-[21px] top-1.5 h-2.5 w-2.5 rounded-full ${bad ? "bg-rose-500" : isLLM ? "bg-violet-500" : "bg-slate-400"}`}
      />
      <button onClick={() => setOpen(!open)} className="w-full text-left">
        <div className="flex items-baseline justify-between gap-2">
          <span className="font-mono text-xs font-medium text-slate-800">{e.step}</span>
          <span className="text-[11px] text-slate-400">{fmtTime(e.created_at, false)}</span>
        </div>
        {isLLM && (
          <div className="text-[11px] text-slate-500">
            {e.model} · {e.tokens_in}+{e.tokens_out} tok · {e.latency_ms} ms
          </div>
        )}
      </button>
      {open && (
        <pre className="mt-1 max-h-64 overflow-auto rounded bg-slate-900 p-2 text-[11px] text-slate-100">
          {JSON.stringify({ input: e.input_json, output: e.output_json }, null, 2)}
        </pre>
      )}
    </li>
  );
}
