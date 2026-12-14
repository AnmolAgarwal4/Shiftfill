"use client";

import Link from "next/link";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import { api, type Incident } from "@/lib/api";
import { usePoll } from "@/lib/use-poll";
import { ago } from "@/lib/utils";

const FILTERS = ["ALL", "NEEDS_CONFIRMATION", "AWAITING_APPROVAL", "OFFERING", "ESCALATED", "FILLED"];
const EXAMPLES = [
  "cant make mrs rao 9am, fever",
  "Joy cant do Mrs Rao today, sick",
  "aaj Ramesh ji ke ghar nahi aa paunga, bukhar hai",
];

export default function IncidentsPage() {
  const [filter, setFilter] = useState("ALL");
  const { data, error, reload } = usePoll(() => api.incidents(filter === "ALL" ? undefined : filter), 3000, [filter]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  async function submit() {
    if (!text.trim()) return;
    setBusy(true);
    setMsg(null);
    try {
      const inc = await api.createIncident(text);
      setText("");
      setMsg(`Incident #${inc.id}: ${inc.status.replaceAll("_", " ").toLowerCase()}`);
      reload();
    } catch (e) {
      setMsg(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function monitor() {
    const r = await api.runMonitor();
    setMsg(r.incident_ids.length ? `No-show incidents created: ${r.incident_ids.join(", ")}` : "No missed clock-ins.");
    reload();
  }

  const attention = (data ?? []).filter((i) => i.needs_attention).length;

  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_340px]">
      <section className="space-y-4">
        <div className="flex items-end justify-between">
          <div>
            <h1 className="text-2xl font-semibold">Incidents</h1>
            <p className="text-sm text-slate-500">
              {attention > 0 ? `${attention} need your attention` : "Nothing waiting on you"}
            </p>
          </div>
          <div className="flex flex-wrap gap-1">
            {FILTERS.map((f) => (
              <button
                key={f}
                onClick={() => setFilter(f)}
                className={`rounded-full px-3 py-1 text-xs ${filter === f ? "bg-slate-900 text-white" : "bg-white text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50"}`}
              >
                {f.replaceAll("_", " ").toLowerCase()}
              </button>
            ))}
          </div>
        </div>
        {error && <p className="rounded-md bg-rose-50 p-3 text-sm text-rose-700">{error}</p>}
        <Card>
          <ul className="divide-y divide-slate-100">
            {(data ?? []).map((i) => (
              <IncidentRow key={i.id} inc={i} />
            ))}
            {data && data.length === 0 && <li className="p-6 text-center text-sm text-slate-500">No incidents.</li>}
            {!data && !error && <li className="p-6 text-center text-sm text-slate-400">Loading…</li>}
          </ul>
        </Card>
      </section>

      <aside className="space-y-4">
        <Card>
          <CardHeader>
            <CardTitle>Forward a call-off</CardTitle>
            <CardDescription>Paste the caregiver&apos;s message. The agent finds the visit and drafts offers.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <Textarea rows={3} value={text} onChange={(e) => setText(e.target.value)} placeholder="cant make mrs rao 9am, fever" />
            <div className="flex flex-wrap gap-1">
              {EXAMPLES.map((e) => (
                <button key={e} onClick={() => setText(e)} className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-600 hover:bg-slate-200">
                  {e.length > 28 ? e.slice(0, 28) + "…" : e}
                </button>
              ))}
            </div>
            <Button className="w-full" onClick={submit} disabled={busy || !text.trim()}>
              {busy ? "Agent working…" : "Create incident"}
            </Button>
            {msg && <p className="text-sm text-slate-600">{msg}</p>}
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>No-show monitor</CardTitle>
            <CardDescription>Runs every minute in the worker. Visits with no clock-in 15 min after start become incidents.</CardDescription>
          </CardHeader>
          <CardContent>
            <Button variant="outline" className="w-full" onClick={monitor}>
              Run check now
            </Button>
          </CardContent>
        </Card>
      </aside>
    </div>
  );
}

function IncidentRow({ inc }: { inc: Incident }) {
  return (
    <li>
      <Link href={`/incidents/${inc.id}`} className="flex items-start gap-4 p-4 hover:bg-slate-50">
        <div className="w-10 pt-0.5 text-sm text-slate-400">#{inc.id}</div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge>{inc.status}</Badge>
            <Badge tone="x" className="bg-white ring-1 ring-slate-200">
              {inc.type === "NO_SHOW" ? "no-show" : `call-off · ${inc.source.toLowerCase()}`}
            </Badge>
            {inc.needs_attention && <span className="text-xs font-medium text-amber-700">● needs you</span>}
            {inc.escalation_reason && <span className="text-xs text-rose-700">{inc.escalation_reason}</span>}
          </div>
          <p className="mt-1 truncate text-sm text-slate-700">{inc.raw_message}</p>
        </div>
        <div className="text-xs text-slate-400">{ago(inc.created_at)}</div>
      </Link>
    </li>
  );
}
