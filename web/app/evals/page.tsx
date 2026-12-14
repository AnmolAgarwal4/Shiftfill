"use client";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { usePoll } from "@/lib/use-poll";

const pct = (x: number | null | undefined) => (x == null ? "n/a" : `${(x * 100).toFixed(1)}%`);
const INTENTS = ["ACCEPT", "DECLINE", "COUNTER", "QUESTION", "UNCLEAR"];

export default function EvalsPage() {
  const { data, error } = usePoll(() => api.evals(), 30000);
  if (error)
    return (
      <Card>
        <CardHeader>
          <CardTitle>No eval report yet</CardTitle>
          <CardDescription>
            Run <code className="rounded bg-slate-100 px-1">python -m evals.run</code> with Ollama or Groq configured. ({error})
          </CardDescription>
        </CardHeader>
      </Card>
    );
  if (!data) return <p className="text-sm text-slate-400">Loading…</p>;
  const r = data.report;
  const tiles: [string, string, string][] = [
    ["Parser accuracy (clear cases)", pct(r.parser?.accuracy_clear), ""],
    ["Correct escalation (ambiguous)", pct(r.parser?.correct_escalation_rate), ""],
    ["False-confidence rate", pct(r.parser?.false_confidence_rate), "lower is better · the key safety metric"],
    ["Reply intent accuracy", pct(r.replies?.accuracy), ""],
    ["False-ACCEPT rate", pct(r.replies?.false_accept_rate), "lower is better"],
    ["Drafts passing rules first try", pct(r.drafts?.first_try_pass_rate), ""],
    ["Tokens per incident (est.)", r.tokens_per_incident ? r.tokens_per_incident.estimate.toLocaleString() : "n/a", ""],
  ];
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Evals</h1>
        <p className="text-sm text-slate-500">
          {data.file} · provider <b>{r.meta.provider}</b> · parser <code>{r.meta.models.parser}</code>, classifier{" "}
          <code>{r.meta.models.classifier}</code>, drafter <code>{r.meta.models.drafter}</code>
          {r.meta.dry_run && <span className="ml-2 font-medium text-rose-700">DRY RUN — not a real result</span>}
        </p>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {tiles.map(([label, value, hint]) => (
          <Card key={label}>
            <CardContent className="p-4">
              <div className="text-xs text-slate-500">{label}</div>
              <div className="mt-1 text-2xl font-semibold tabular-nums">{value}</div>
              {hint && <div className="text-[11px] text-slate-400">{hint}</div>}
            </CardContent>
          </Card>
        ))}
      </div>
      {r.replies && (
        <Card>
          <CardHeader>
            <CardTitle>Reply-intent confusion matrix</CardTitle>
            <CardDescription>Rows: expected · columns: predicted</CardDescription>
          </CardHeader>
          <CardContent>
            <table className="text-sm tabular-nums">
              <thead>
                <tr>
                  <th />
                  {INTENTS.map((i) => (
                    <th key={i} className="px-3 py-1 text-xs font-medium text-slate-500">
                      {i}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {INTENTS.map((e) => (
                  <tr key={e}>
                    <td className="pr-3 text-xs font-medium text-slate-500">{e}</td>
                    {INTENTS.map((g) => {
                      const n = r.replies!.confusion[e]?.[g] ?? 0;
                      return (
                        <td key={g} className={`px-3 py-1 text-center ${n ? (e === g ? "bg-emerald-100" : "bg-rose-100") : ""}`}>
                          {n}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}
      {data.markdown && (
        <Card>
          <CardHeader>
            <CardTitle>Full report</CardTitle>
          </CardHeader>
          <CardContent>
            <pre className="max-h-[600px] overflow-auto whitespace-pre-wrap text-xs text-slate-700">{data.markdown}</pre>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
