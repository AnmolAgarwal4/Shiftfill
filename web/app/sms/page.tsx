"use client";

import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/textarea";
import { api } from "@/lib/api";
import { usePoll } from "@/lib/use-poll";
import { fmtTime } from "@/lib/utils";

const QUICK = ["yes", "no", "can do 10 instead?", "is there parking?", "sure np", "nahi ho payega"];

export default function SmsPage() {
  const { data: caregivers } = usePoll(() => api.caregivers(), 60000);
  const { data: messages, reload } = usePoll(() => api.messages(), 2000);
  const [phone, setPhone] = useState<string>("");
  const [body, setBody] = useState("");
  const [result, setResult] = useState<string | null>(null);

  const byPhone = useMemo(() => {
    const m = new Map<string, string>();
    (caregivers ?? []).forEach((c) => m.set(c.phone, c.name));
    return m;
  }, [caregivers]);

  // Caregivers with an offer text in the log first: those are the ones you'd reply as.
  const threads = useMemo(() => {
    const phones = new Set<string>();
    (messages ?? []).forEach((m) => phones.add(m.phone));
    return [...phones];
  }, [messages]);

  async function send(text: string) {
    if (!phone || !text.trim()) return;
    try {
      const r = await api.mockReply(phone, text);
      setResult(JSON.stringify(r));
      setBody("");
    } catch (e) {
      setResult(String(e));
    }
    reload();
  }

  const thread = (messages ?? []).filter((m) => m.phone === phone).slice().reverse();

  return (
    <div className="grid gap-6 lg:grid-cols-[280px_1fr]">
      <Card className="h-fit">
        <CardHeader>
          <CardTitle>Conversations</CardTitle>
          <CardDescription>Mock SMS mode: nothing leaves this machine.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-1">
          {threads.map((p) => (
            <button
              key={p}
              onClick={() => setPhone(p)}
              className={`block w-full rounded-md px-3 py-2 text-left text-sm ${phone === p ? "bg-slate-900 text-white" : "hover:bg-slate-100"}`}
            >
              <div className="font-medium">{byPhone.get(p) ?? "Unknown"}</div>
              <div className={`text-xs ${phone === p ? "text-slate-300" : "text-slate-500"}`}>{p}</div>
            </button>
          ))}
          {threads.length === 0 && <p className="text-sm text-slate-500">No texts yet. Approve an offer batch first.</p>}
          <div className="pt-3">
            <label className="text-xs text-slate-500">Or text as any caregiver</label>
            <select
              className="mt-1 w-full rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm"
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
            >
              <option value="">Choose…</option>
              {(caregivers ?? []).map((c) => (
                <option key={c.id} value={c.phone}>
                  {c.name}
                </option>
              ))}
            </select>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{phone ? `${byPhone.get(phone) ?? "Unknown"} · ${phone}` : "Pick a conversation"}</CardTitle>
          <CardDescription>Replies go through the same path as a real Twilio webhook.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex min-h-64 flex-col gap-2 rounded-lg bg-slate-50 p-4">
            {thread.map((m) => (
              <div key={m.id} className={`max-w-[80%] ${m.direction === "IN" ? "self-end" : "self-start"}`}>
                <div
                  className={`rounded-2xl px-3 py-2 text-sm ${m.direction === "IN" ? "bg-emerald-600 text-white" : "bg-white ring-1 ring-slate-200"}`}
                >
                  {m.body}
                </div>
                <div className={`mt-0.5 text-[11px] text-slate-400 ${m.direction === "IN" ? "text-right" : ""}`}>
                  {m.direction === "IN" ? "caregiver" : "agency"} · {fmtTime(m.created_at, false)}
                </div>
              </div>
            ))}
            {phone && thread.length === 0 && <p className="text-sm text-slate-400">No messages with this caregiver yet.</p>}
          </div>
          <div className="flex flex-wrap gap-1">
            {QUICK.map((q) => (
              <button
                key={q}
                disabled={!phone}
                onClick={() => send(q)}
                className="rounded-full bg-slate-100 px-3 py-1 text-xs text-slate-700 hover:bg-slate-200 disabled:opacity-40"
              >
                {q}
              </button>
            ))}
          </div>
          <form
            className="flex gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              send(body);
            }}
          >
            <Input value={body} onChange={(e) => setBody(e.target.value)} placeholder="Type a reply as the caregiver…" disabled={!phone} />
            <Button type="submit" disabled={!phone || !body.trim()}>
              Send
            </Button>
          </form>
          {result && <pre className="overflow-auto rounded bg-slate-900 p-2 text-xs text-slate-100">{result}</pre>}
        </CardContent>
      </Card>
    </div>
  );
}
