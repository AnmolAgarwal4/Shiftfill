"use client";

import Link from "next/link";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/textarea";
import { api } from "@/lib/api";
import { usePoll } from "@/lib/use-poll";
import { fmtTime } from "@/lib/utils";

export default function SchedulePage() {
  const [date, setDate] = useState("");
  const { data, error } = usePoll(() => api.visits(date || undefined), 5000, [date]);
  return (
    <div className="space-y-4">
      <div className="flex items-end justify-between">
        <div>
          <h1 className="text-2xl font-semibold">Schedule</h1>
          <p className="text-sm text-slate-500">{data ? `${data.length} visits` : " "}</p>
        </div>
        <Input type="date" className="w-44" value={date} onChange={(e) => setDate(e.target.value)} />
      </div>
      {error && <p className="rounded-md bg-rose-50 p-3 text-sm text-rose-700">{error}</p>}
      <Card>
        <table className="w-full text-sm">
          <thead className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
            <tr>
              <th className="p-3">Time</th>
              <th className="p-3">Client</th>
              <th className="p-3">Caregiver</th>
              <th className="p-3">Status</th>
              <th className="p-3">Clock-in</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {(data ?? []).map((v) => (
              <tr key={v.id} className={v.status === "OPEN" ? "bg-rose-50/50" : ""}>
                <td className="p-3 tabular-nums">
                  {fmtTime(v.start_at, false)} – {fmtTime(v.end_at, false)}
                </td>
                <td className="p-3 font-medium">{v.client_name}</td>
                <td className="p-3">{v.caregiver_name ?? <span className="text-rose-700">unfilled</span>}</td>
                <td className="p-3">
                  <Badge>{v.status}</Badge>
                </td>
                <td className="p-3 text-slate-500">{v.clock_in_at ? fmtTime(v.clock_in_at, false) : "—"}</td>
              </tr>
            ))}
            {data && data.length === 0 && (
              <tr>
                <td colSpan={5} className="p-6 text-center text-slate-500">
                  No visits on this day. <Link className="underline" href="/">Back to incidents</Link>
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Card>
    </div>
  );
}
